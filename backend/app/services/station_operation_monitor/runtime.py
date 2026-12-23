"""Configured HTTP collection and deterministic report artifacts; no project defaults."""
from __future__ import annotations

import gzip
import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.utils.path_config import format_agent_path, get_data_registry, resolve_agent_path
from .core import (SINGLE_NATIONAL_SOURCE_NOTE, MonitorStore, hour_key, hours as hour_labels, local_time,
                   merge_hour_spans, normalize)
from .feedback import closed_unrecoverable, load_feedback, match_feedback
from .national_publish import (NationalPublishError, NationalPublishSource, platform_hour, resolve_codes,
                               to_record)

# Transient upstream failures (5xx, resets, read timeouts) are retried inside the
# HTTP adapter. The station API is read-only, so replaying GET/POST is safe; a
# single 500 from the token endpoint previously discarded an entire daily run.
RETRY_STATUS_CODES = (500, 502, 503, 504)

# A 200/success response is not enough. Two observed shapes produced phantom
# outages: (a) 2026-12-10 15:30 — 4 rows returned for a six-hour, 84-station-hour
# slice; (b) 2026-12-09 18:00-23:00 — every hour present but only a fraction of
# the city's stations in each one. Both are upstream publish/read problems, so an
# hour whose station coverage falls below this share is treated as not published
# yet: it is excluded from offline judgement and re-queried on later runs.
# Genuine outages touch a handful of stations in a city: the worst city-hour on this
# deployment since 2026-11-20 still had 12 of 16 stations reporting (0.75), so 0.6
# leaves room for real trouble while catching the halved-publication shape.
MIN_HOUR_COVERAGE = 0.6
# ... and an hour is also suspect when it carries noticeably fewer stations than the
# fullest hour of the same response (uneven publication within one slice).
MIN_WIDEST_SHARE = 0.75


class IncompleteSlice(RuntimeError):
    """Upstream returned no hour complete enough to judge station state."""

    def __init__(self, actual, expected, withheld=()):
        super().__init__(f'incomplete slice response: {actual}/{expected} station-hours')
        self.actual, self.expected = actual, expected
        # Hours the source still owes us: even a rejected slice proves they were not
        # delivered, so they must stay queued for a later re-query.
        self.withheld = tuple(withheld)


def published_through(records):
    """Latest hour label a response actually carries, or None if it carries none."""
    latest = None
    for record in records:
        stamp = record.get('timePoint') or record.get('timestamp')
        if not stamp:
            continue
        try:
            label = local_time(stamp)
        except (TypeError, ValueError):
            continue
        latest = label if latest is None or label > latest else latest
    return latest


def hour_coverage(records, codes, start, published):
    """Distinct stations reporting at each hour label up to `published`."""
    counts = {label: 0 for label in hour_labels(start, published)}
    if not counts:
        return counts
    seen = {label: set() for label in counts}
    for record in records:
        code = str(record.get('code') or record.get('station_code') or '').strip()
        stamp = record.get('timePoint') or record.get('timestamp')
        if not code or not stamp or code not in codes:
            continue
        try:
            label = hour_key(stamp)
        except (TypeError, ValueError):
            continue
        if label in seen:
            seen[label].add(code)
    return {label: len(stations) for label, stations in seen.items()}


def split_published(counts, expected_stations=None, *, min_coverage=MIN_HOUR_COVERAGE,
                    widest_share=MIN_WIDEST_SHARE):
    """(hours published with complete coverage, hours still owed by the upstream).

    An hour is treated as not-yet-published when it carries markedly fewer stations
    than the city normally reports, or markedly fewer than the fullest hour of the
    same response. Both observed phantom-outage shapes are caught this way:
      * uniformly thin — 2026-12-10 15:30 returned 4 rows for six hours across 84
        station-hours;
      * uneven publication — 2026-12-09 had a full 17:00 hour and only half of the
        city in 18:00-23:00.
    `expected_stations` must be how many stations the city normally returns, not how
    many are configured: the roster legitimately holds codes that never report (in
    2026-10 肇庆 reported 11 of 21 configured), and dividing by those rejected whole
    healthy cities. When no history exists yet only the uneven-publication term
    applies, so a first run can never reject a healthy city.
    Real outages shrink an hour by a few stations at most — the worst city-hour
    measured on this deployment since 2026-11-20 had 4 of 16 absent — and they shrink
    it uniformly across hours, so the widest-hour term never hides them. A city where
    most of the roster really is down for the whole window would read as "not
    published" and be re-queried instead of reported: that is the deliberate
    trade-off — an outage that large is a platform-level event needing verification,
    not a station row.
    """
    if not counts:
        return set(), set()
    widest = max(counts.values())
    floor = widest * widest_share
    if expected_stations:
        floor = max(floor, expected_stations * min_coverage)
    published = {hour for hour, n in counts.items() if n >= floor}
    return published, set(counts) - published


def retrying_session(*, attempts=3, backoff_seconds=0.5):
    """Session whose adapter retries transient failures with exponential backoff."""
    session = requests.Session()
    retry = Retry(
        total=attempts,
        connect=attempts,
        read=attempts,
        status=attempts,
        backoff_factor=backoff_seconds,
        status_forcelist=RETRY_STATUS_CODES,
        allowed_methods=frozenset({'GET', 'POST'}),
        # Return the last response so raise_for_status() reports the real status
        # instead of an opaque retry wrapper error.
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def config_path():
    return get_data_registry() / 'station_operation_monitor' / 'config.json'


def load_config(path=None):
    path = resolve_agent_path(path) if path else config_path()
    config = json.loads(path.read_text(encoding='utf-8'))
    if not config.get('stations') or not config.get('sources'):
        raise ValueError('station monitor requires an explicit station roster and sources')
    codes = [s['code'] for s in config['stations']]
    if len(set(codes)) != len(codes):
        raise ValueError('duplicate station codes in monitor configuration')
    names = [s['name'] for s in config['sources']]
    if len(set(names)) != len(names):
        raise ValueError('duplicate source names')
    if not set(config['national_sources'] + [config['provincial_source']]) <= set(names):
        raise ValueError('unknown configured source')
    for source in config['sources']:
        # collection sources feed the hourly collect and the offline judgement; a
        # verification source is only asked about episodes the report already lists.
        if source.get('role', 'collection') not in ('collection', 'verification'):
            raise ValueError(f'unsupported source role: {source["name"]}')
        if source.get('role') == 'verification' and not source.get('base_url'):
            raise ValueError(f'verification source requires base_url: {source["name"]}')
    return config


class StationHourHTTPSource:
    """The existing station-hour API protocol, with endpoints and credentials supplied by config."""

    def __init__(self, config):
        self.config = config
        self.session = retrying_session(
            attempts=int(config.get('retry_attempts', 3)),
            backoff_seconds=float(config.get('retry_backoff_seconds', 0.5)),
        )
        self.token = None

    def authenticate(self):
        config = self.config
        username = os.environ.get(config['username_env'], '')
        password = os.environ.get(config['password_env'], '')
        if not username or not password:
            raise RuntimeError('station API credentials not configured')
        params = {'UserName': username, 'Pwd': password}
        url = config['base_url'].rstrip('/') + config['token_endpoint']
        response = self.session.get(url, params=params, headers=config.get('headers', {}), timeout=15)
        response.raise_for_status()
        body = response.json()
        if not body.get('success') or not isinstance(body.get('result'), str):
            raise RuntimeError('station API authentication failed')
        self.token = body['result']

    def fetch(self, codes, start, end):
        if self.token is None:
            self.authenticate()
        url = self.config['base_url'].rstrip('/') + self.config['hour_endpoint']
        body = {'codes': codes, 'timePoint': [local_time(start).strftime('%Y-%m-%d %H:%M:%S'),
                local_time(end).strftime('%Y-%m-%d %H:%M:%S')],
                'dataType': self.config.get('data_type', 0), 'nsType': self.config.get('ns_type', 2),
                'skipCount': 0, 'maxResultCount': 1000}
        headers = {**self.config.get('headers', {}), 'Authorization': 'Bearer ' + self.token}
        response = self.session.post(url, json=body, headers=headers, timeout=45)
        if response.status_code == 401:
            self.authenticate()
            headers['Authorization'] = 'Bearer ' + self.token
            response = self.session.post(url, json=body, headers=headers, timeout=45)
        response.raise_for_status()
        result = response.json()
        if not result.get('success') or not isinstance(result.get('result'), list):
            raise RuntimeError('station hourly query failed')
        records = result['result']
        # Pagination was ignored by the tested endpoint. Bound requests to <= 800
        # expected rows and reject responses at the advertised cap instead.
        if len(records) >= 1000:
            raise RuntimeError('possible truncated response; smaller slice required')
        if not records:
            raise RuntimeError('empty city/source response; station states not updated')
        return records


def _fetch_slice(source, codes, start, end, *, expected_stations=None):
    """Fetch one slice and split published hours from hours the source owes us.

    Returns (records, published, withheld). `published` is the newest hour label the
    response carries; `withheld` holds hour labels that came back with markedly fewer
    stations than the city normally reports (or past the published tail). Those hours
    are an upstream state, not station silence: the caller queues them for a later
    re-query instead of writing offline cells.
    """
    records = source.fetch(codes, start, end)
    published = published_through(records)
    if published is None:
        # No usable timestamp at all: we cannot tell what the source published, so
        # we must not write a single offline cell from it.
        raise IncompleteSlice(0, len(set(codes)) * len(set(hour_labels(start, end))))
    counts = hour_coverage(records, set(codes), start, published)
    served, withheld = split_published(counts, expected_stations)
    if not served:
        raise IncompleteSlice(sum(counts.values()),
                              (expected_stations or len(set(codes))) * len(counts), withheld)
    return records, published, withheld


def _record_slice(store, *, source, city, cursor, next_end, records, published, withheld,
                  success, detail, observed_at, station_types, raw_root, tally):
    """Persist one slice plus its raw snapshot; returns the envelope outcome."""
    if success:
        try:
            stored = store.ingest(source=source, city=city, start=cursor, end=next_end,
                                  records=records, observed_at=observed_at, success=True,
                                  station_types=station_types, published_through=published,
                                  defer_hours=withheld)
            if not stored:
                success, detail = False, '返回数据格式错误，状态待核实'
        except (ValueError, TypeError):
            success, detail = False, '站点编码或数据格式异常，状态待核实'
            published, withheld = None, ()
    if not success:
        store.ingest(source=source, city=city, start=cursor, end=next_end, records=[],
                     observed_at=observed_at, success=False, detail=detail,
                     station_types=station_types, defer_hours=withheld)
    envelope = {'source': source, 'city': city, 'observed_at': observed_at.isoformat(),
                'start': cursor.isoformat(), 'end': next_end.isoformat(),
                'published_through': published.isoformat() if published else None,
                'withheld_hours': sorted(withheld),
                'success': success, 'detail': detail}
    path = raw_root / f'{tally[0]:04d}.json.gz'
    tally[0] += 1
    with gzip.open(path, 'wt', encoding='utf-8') as handle:
        json.dump({**envelope, 'records': records}, handle, ensure_ascii=False)
    return envelope


def collect(config=None, *, now=None, end=None, source_factory=StationHourHTTPSource, root=None):
    config = config or load_config()
    now = local_time(now)
    eligible_end = local_time(hour_key(now - timedelta(minutes=config.get('arrival_grace_minutes', 20))))
    end = local_time(end) if end else eligible_end
    if end > eligible_end:
        raise ValueError('hour data has not passed its arrival grace period')
    root = Path(root) if root else get_data_registry() / 'station_operation_monitor'
    store = MonitorStore(root / 'monitor.sqlite3')
    store.seed(config['stations'])
    bootstrap = not (root / 'initialized.json').exists()
    lookback = config.get('bootstrap_hours', 48) if bootstrap else config.get('lookback_hours', 6)
    start = end - timedelta(hours=lookback)
    run_id = now.strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8]
    raw_root = root / 'snapshots' / run_id
    raw_root.mkdir(parents=True, exist_ok=True)
    # Hours the source did not deliver are re-asked for this long, whether the
    # whole hour was unpublished (see MIN_HOUR_COVERAGE / published_through) or
    # only one station's row was absent (see MonitorStore.pending_hours). Beyond
    # it they will not show up any more, so stop asking.
    retention = timedelta(hours=int(config.get('unpublished_retention_hours', 72)))
    store.prune_unpublished(now - retention)
    pending = store.pending_hours(before=now - retention)
    # User-confirmed unrecoverable spans leave the re-check rotation entirely.
    closed = closed_unrecoverable(root)
    def _still_tracked(item):
        start_span, end_span = local_time(item['start']), local_time(item['end'])
        return not any(fs <= start_span and fe >= end_span for fs, fe in closed.get(item['code'], []))
    pending = [item for item in pending if _still_tracked(item)]
    pending += store.unpublished_hours()
    # The "is this hour thin" check needs a baseline, and a fresh database has none:
    # without this the very first runs are protected only by the uneven-publication
    # rule, leaving the thin-slice shape undetected until a good slice lands.
    if store.baseline_missing():
        store.backfill_baseline(now=now)
    successes, failures = [], []
    tally = [0]
    for source_config in config['sources']:
        if source_config.get('role') == 'verification':
            continue
        source = source_factory(source_config)
        try:
            cities = sorted({s['city'] for s in config['stations'] if s['type'] in source_config.get('station_types', ['国控','省控'])})
            for city in cities:
                stations = [s for s in config['stations'] if s['city'] == city and s['type'] in source_config.get('station_types', ['国控','省控'])]
                codes = [s['code'] for s in stations if not s.get('confirmed') or s.get('active')]
                if not codes:
                    continue
                windows = [(start, end)]
                for span in merge_hour_spans(item for item in pending
                        if item['city'] == city and item['source'] == source_config['name']
                        and local_time(item['start']) <= start):
                    windows.append((local_time(span['start']) - timedelta(hours=1),
                                    min(local_time(span['end']), start)))
                # Query recent intervals after old intervals so end-hour health reflects the
                # final attempt. Each slice has at most 800 expected station/hour rows.
                windows.sort()
                slice_hours = max(1, min(24, 800 // len(codes) - 1))
                station_types = source_config.get('station_types', ['国控', '省控'])
                # Baseline for "did the upstream publish this hour": how many stations
                # this city normally returns, from recent history.
                expected = store.expected_stations(source_config['name'], city, now=now)
                for window_start, window_end in windows:
                    cursor = window_start
                    while cursor < window_end:
                        next_end = min(cursor + timedelta(hours=slice_hours), window_end)
                        published, withheld = None, ()
                        try:
                            records, published, withheld = _fetch_slice(
                                source, codes, cursor, next_end, expected_stations=expected)
                            success, detail = True, ''
                        except Exception as exc:
                            # A rejected slice still reports which hours it never got:
                            # keep them queued for the next run, but never turn them
                            # into offline evidence.
                            withheld = getattr(exc, 'withheld', ())
                            # Never persist an HTTP exception string: it can include auth query parameters.
                            records, success, detail = [], False, f'取数失败（{type(exc).__name__}），状态待核实'
                        else:
                            # A fully published slice is the only safe evidence of how
                            # big this city is; recording a truncated one would raise
                            # the bar and start rejecting the healthy city.
                            if not withheld:
                                store.record_baseline(
                                    source_config['name'], city,
                                    max(hour_coverage(records, set(codes), cursor, published).values()),
                                    now)
                        envelope = _record_slice(
                            store, source=source_config['name'], city=city, cursor=cursor,
                            next_end=next_end, records=records, published=published,
                            withheld=withheld, success=success, detail=detail, observed_at=now,
                            station_types=station_types, raw_root=raw_root, tally=tally)
                        (successes if envelope['success'] else failures).append(
                            {k: v for k, v in envelope.items() if k != 'records'})
                        cursor = next_end
        finally:
            if hasattr(source, 'session'):
                source.session.close()
    # Second line of defence: the adapter handles per-request transients, but a
    # longer upstream wobble can still fail a whole slice. Re-fetch failed slices
    # once more so a city is not silently dropped from the daily scope.
    if failures:
        failures = _retry_failed_slices(config, failures, successes, store, now, raw_root,
                                        source_factory=source_factory, tally=tally)
    if not failures:
        (root / 'initialized.json').write_text(json.dumps({'initialized_at': now.isoformat()}))
    return {'success': not failures, 'run_id': run_id, 'end': end.isoformat(),
            'successful_slices': len(successes), 'failed_slices': failures,
            'snapshot_path': format_agent_path(raw_root), 'state_path': format_agent_path(store.path)}


def _retry_failed_slices(config, failures, successes, store, now, raw_root, *, source_factory, tally):
    """Re-attempt each failed slice once; drop slices that now succeed."""
    still_failed = []
    source_by_name = {item['name']: item for item in config['sources']}
    sources = {}
    try:
        for failed in failures:
            source_config = source_by_name.get(failed['source'])
            if source_config is None:
                still_failed.append(failed)
                continue
            if failed['source'] not in sources:
                sources[failed['source']] = source_factory(source_config)
            source = sources[failed['source']]
            codes = [s['code'] for s in config['stations']
                     if s['city'] == failed['city']
                     and s['type'] in source_config.get('station_types', ['国控', '省控'])
                     and (not s.get('confirmed') or s.get('active'))]
            expected = store.expected_stations(failed['source'], failed['city'], now=now)
            published, withheld = None, ()
            try:
                records, published, withheld = _fetch_slice(source, codes,
                                                            local_time(failed['start']),
                                                            local_time(failed['end']),
                                                            expected_stations=expected)
                success, detail = True, ''
            except Exception as exc:
                withheld = getattr(exc, 'withheld', ())
                records, success, detail = [], False, f'取数失败（{type(exc).__name__}），状态待核实'
            envelope = _record_slice(
                store, source=failed['source'], city=failed['city'],
                cursor=local_time(failed['start']), next_end=local_time(failed['end']),
                records=records, published=published, withheld=withheld, success=success,
                detail=detail, observed_at=now,
                station_types=source_config.get('station_types', ['国控', '省控']),
                raw_root=raw_root, tally=tally)
            if envelope['success']:
                successes.append(envelope)
            else:
                still_failed.append(envelope)
    finally:
        for source in sources.values():
            if hasattr(source, 'session'):
                source.session.close()
    return still_failed


def _drop_muted_entries(entries, muted_stations, now):
    """Remove events of stations muted for maintenance.

    A mute entry accepts either a bare station code (muted indefinitely) or an
    object with code/start/end/reason. Only events fully inside the announced
    maintenance window are suppressed, so unrelated outages still surface.
    """
    if not muted_stations:
        return entries
    windows = {}
    for item in muted_stations:
        if isinstance(item, str):
            windows.setdefault(item, []).append((None, None))
            continue
        code = item.get('code')
        if not code:
            continue
        start = local_time(item['start']) if item.get('start') else None
        end = local_time(item['end']) if item.get('end') else None
        if end is not None and now > end:
            continue
        windows.setdefault(code, []).append((start, end))
    if not windows:
        return entries
    kept = []
    for entry in entries:
        spans = windows.get(entry['code'])
        if not spans:
            kept.append(entry)
            continue
        start, end = local_time(entry['offline_start']), local_time(entry['offline_end'])
        muted = any((ws is None or ws <= start) and (we is None or we >= end) for ws, we in spans)
        if not muted:
            kept.append(entry)
    return kept


VERIFICATION_NOTE = ('国控离线事件出报前经中国环境监测总站全国发布平台逐小时核实：离线小时数仍以省平台观察为准；'
                     '总站六参数齐全的小时用于判定已恢复，缺失时段在总站整段齐全的标注数据已回补；'
                     '总站未发布或超出保留期的小时不参与核实，核实失败不影响出报。')
# The platform's whole-network history serves roughly the last day of hour labels
# (2026-12-23 probes: 12-22 12:00 answered at 12:55, 11:00 already empty). Asking
# about older hours wastes a request each and answers nothing, so the cross-check
# only asks inside this horizon and reads what earlier reports kept beyond it.
PLATFORM_HOLD_HOURS = 26


def verification_source_config(config):
    return next((source for source in config['sources'] if source.get('role') == 'verification'), None)


def verification_clause(verification):
    """One line the tool summary and the task reply can quote as is."""
    if not verification:
        return ''
    return '总站平台核实：' + '、'.join(f"{item['name']}{item['status']}" for item in verification) + '。'


def _platform_row(snapshot, platform_code):
    return next((row for row in snapshot or () if str(row.get('StationCode')) == platform_code), None)


def _platform_state(row):
    """missing / partial / data for one platform row; None when the hour has no row.

    A station absent from an hour's whole-network snapshot proves nothing, so it is
    unverified rather than read as missing — the same rule as an hour the platform
    does not hold.
    """
    if row is None:
        return None
    cell = normalize(to_record(row, 'platform'))
    if not cell['present']:
        return 'missing'
    return 'data' if cell['data_complete'] else 'partial'


def _stored_state(cell):
    """Same three states for a cross-check row an earlier report kept."""
    if cell is None:
        return None
    if not cell['present']:
        return 'missing'
    return 'data' if cell['data_complete'] else 'partial'


def verify_national_entries(store, config, data, *, now, snapshot_path=None, source_factory=None):
    """Cross-check listed 国控 episodes against the national publication platform.

    The platform never edits what the provincial source observed: offline hours,
    spans and counted duration stay as recorded. On its evidence only recovery and
    backfill may be upgraded, and only upwards — a six-parameter hour after the
    episode proves recovery, a six-parameter value for every offline hour proves the
    platform holds the whole gap. A platform hour that is unavailable is never read
    as missing, a confirmation of "无法回补" is never overridden, and any failure
    leaves entries untouched, adds one limitation line and never touches report_ready.
    """
    source_config = verification_source_config(config)
    data['national_verification'] = []
    if source_config is None:
        return data
    data['limitations'] = [line for line in data['limitations'] if line != SINGLE_NATIONAL_SOURCE_NOTE]
    data['limitations'].append(VERIFICATION_NOTE)
    name = source_config['name']
    types = tuple(source_config.get('station_types', ['国控']))
    targets = [entry for entry in data['entries'] if entry['type'] in types]
    if not targets:
        return data
    source = (source_factory(source_config) if source_factory
              else NationalPublishSource(source_config, session=retrying_session(attempts=2)))
    window_end = local_time(data['window_end'])
    newest_held = local_time(now)
    oldest_held = newest_held - timedelta(hours=PLATFORM_HOLD_HOURS)

    def held(hour):
        """Whether the platform can still be asked about this hour label."""
        return oldest_held <= local_time(hour) <= newest_held

    summaries, records, evidence = [], [], {'code_mapping': {}, 'snapshots': {}}
    # A platform that never answers is a failed cross-check; an hour it cannot answer
    # is only that hour unverified. The two are told apart per entry.
    failures = []

    def _summary(entry, code, status, **detail):
        summaries.append({'code': entry['code'], 'name': entry['name'], 'city': entry['city'],
                          'platform_code': code, 'status': status, **detail})

    try:
        live = source.live()
        mapping = {**resolve_codes(live, [s for s in config['stations'] if s['type'] in types]),
                   **(source_config.get('code_overrides') or {})}
        evidence['latest_platform_hour'] = max(filter(None, map(platform_hour, live)), default=None)
        for entry in targets:
            answers = {'answered': 0, 'kind': None}
            code = mapping.get(entry['code'])
            evidence['code_mapping'][entry['code']] = code
            if code is None:
                entry['verification'] = {'source': name, 'status': '平台无此站'}
                _summary(entry, None, '平台无此站')
                continue
            offline = sorted({hour for span in entry['offline_spans']
                              for hour in hour_labels(span['start'], span['end'])})
            stored = {cell['hour']: cell for cell in
                      store.verification_cells(entry['code'], name, offline[0], window_end)}

            def _state(hour, code=code, entry=entry, stored=stored):
                # Fresh answer first; otherwise what an earlier report kept. Hours past
                # the platform's ~24h retention cannot be asked again, and without the
                # stored answer a recovery it showed yesterday would read as unverified
                # today and the entry flip back to 持续跟进.
                if not held(hour):
                    return _stored_state(stored.get(hour))
                try:
                    snapshot = source.snapshot(hour)
                except NationalPublishError as exc:
                    # An hour the platform cannot answer stays unverified; the rest of
                    # the episode and the other entries are still checked.
                    answers['kind'] = answers['kind'] or exc.kind
                    return _stored_state(stored.get(hour))
                answers['answered'] += 1
                if snapshot is None:
                    return _stored_state(stored.get(hour))
                row = _platform_row(snapshot, code)
                evidence['snapshots'][hour] = {'rows': len(snapshot), 'stations': {code: row}}
                if row is not None:
                    records.append(to_record(row, entry['code']))
                return _platform_state(row)

            states = {hour: _state(hour) for hour in offline}
            if not answers['answered'] and answers['kind']:
                # Not one snapshot came back for this episode: the platform, not an
                # individual hour, is unavailable. Leave the entry exactly as the
                # provincial source established it.
                entry['verification'] = {'source': name, 'status': '核实失败', 'kind': answers['kind']}
                _summary(entry, code, '核实失败')
                failures.append(answers['kind'])
                continue
            # After the episode only the first complete hour matters, and nothing
            # past the platform's newest published hour can be judged.
            first_complete = None
            if not entry['recovered']:
                for hour in hour_labels(entry['offline_end'], window_end):
                    state = _state(hour)
                    if state is None:
                        break
                    if state == 'data':
                        first_complete = hour
                        break
            covered = [hour for hour in offline if states.get(hour) is not None]
            missing = [hour for hour in covered if states[hour] == 'missing']
            data_hours = [hour for hour in covered if states[hour] == 'data']
            partial = [hour for hour in covered if states[hour] == 'partial']
            status = ('未覆盖' if not covered else '总站已有数据' if data_hours
                      else '总站部分有数据' if partial else '一致')
            if entry['backfill_status'] == '待回补' and offline and len(data_hours) == len(offline):
                entry['backfill_status'], entry['backfill_sources'] = '已回补', [name]
                entry['recovered'], entry['recovered_by'], entry['unresolved_factors'] = True, name, None
            elif first_complete:
                entry['recovered'], entry['recovered_by'], entry['unresolved_factors'] = True, name, None
            entry.setdefault('remaining_hours', {})[name] = [hour for hour in offline if states.get(hour) != 'data']
            entry['verification'] = {'source': name, 'status': status,
                                     'confirmed_offline_hours': missing, 'platform_data_hours': data_hours,
                                     'platform_partial_hours': partial,
                                     'unverified_hours': [hour for hour in offline if states.get(hour) is None],
                                     'first_complete_hour': first_complete}
            _summary(entry, code, status, confirmed_offline_hours=len(missing),
                     platform_data_hours=len(data_hours), platform_partial_hours=len(partial),
                     unverified_hours=len(offline) - len(covered), recovered_on_platform=bool(
                         first_complete or (entry.get('recovered_by') == name)))
        if failures:
            data['limitations'].append(f'总站全国发布平台核实未完成（{failures[0]}），国控离线结论仅基于省平台数据。')
    except Exception as exc:
        # Only the class name is kept: platform and session exceptions can carry URL
        # details. Everything not yet cross-checked degrades to the provincial verdict.
        kind = exc.kind if isinstance(exc, NationalPublishError) else type(exc).__name__
        done = {item['code'] for item in summaries}
        for entry in targets:
            if entry['code'] not in done:
                entry['verification'] = {'source': name, 'status': '核实失败', 'kind': kind}
                _summary(entry, evidence['code_mapping'].get(entry['code']), '核实失败')
        data['limitations'].append(f'总站全国发布平台核实未完成（{kind}），国控离线结论仅基于省平台数据。')
    finally:
        if source_factory is None:
            source.close()
    if records:
        store.save_verification(name, records, now)
    if snapshot_path is not None:
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(snapshot_path, 'wt', encoding='utf-8') as handle:
            json.dump({'source': name, 'observed_at': local_time(now).isoformat(), **evidence,
                       'summary': summaries}, handle, ensure_ascii=False)
    data['national_verification'] = summaries
    return data


def generate_report(config=None, *, date=None, now=None, root=None, refresh=True, national_factory=None):
    config = config or load_config()
    now = local_time(now)
    end = local_time(date).replace(hour=10, minute=0, second=0, microsecond=0) if date else now.replace(hour=10, minute=0, second=0, microsecond=0)
    if now < end + timedelta(minutes=config.get('arrival_grace_minutes', 20)):
        raise ValueError('daily report cutoff has not arrived')
    root = Path(root) if root else get_data_registry() / 'station_operation_monitor'
    collection = collect(config, now=now, end=end, root=root) if refresh else None
    store = MonitorStore(root / 'monitor.sqlite3')
    data = store.report(end, national_sources=config['national_sources'],
                        provincial_source=config['provincial_source'],
                        min_missing_hours=config.get('min_missing_hours', 4))
    # "Unable to backfill" is an explicit, attributable confirmation, never a
    # duration-based guess. A completed backfill overrides an obsolete confirmation.
    for entry in data['entries']:
        if entry['type'] != '省控' or entry['backfill_status'] != '待回补':
            continue
        for confirmation in config.get('unrecoverable_confirmations', []):
            if (confirmation.get('code') == entry['code']
                and confirmation.get('reason') and confirmation.get('evidence')
                and confirmation.get('confirmed_by') and confirmation.get('confirmed_at')
                and local_time(confirmation['confirmed_at']) <= now
                and local_time(confirmation['start']) <= local_time(entry['offline_start'])
                and local_time(confirmation['end']) >= local_time(entry['offline_end'])):
                entry['backfill_status'] = '无法回补'
                entry['unrecoverable_confirmation'] = confirmation
                break
    # Conversation feedback attributes a reason and closes tracking. Feedback
    # recorded on the report day stays visible once, earlier closures drop out.
    feedbacks = load_feedback(root)
    kept_entries = []
    for entry in data['entries']:
        feedback = match_feedback(feedbacks, entry['code'], entry['offline_start'], entry['offline_end'])
        if feedback is not None:
            if local_time(feedback['feedback_at']).date() < end.date():
                continue
            entry['issue_reason'] = feedback['reason']
            entry['feedback'] = feedback
            if feedback.get('unrecoverable'):
                entry['backfill_status'] = '无法回补'
        kept_entries.append(entry)
    data['entries'] = kept_entries
    # Stations under confirmed maintenance are still collected and counted, but
    # their outage events stay out of the report until the mute window ends.
    data['entries'] = _drop_muted_entries(data['entries'], config.get('muted_stations') or [], now)
    data['collection'] = collection
    if collection and not collection['success']:
        data['report_ready'] = False
    # Immutable report runs: rerunning one day must not overwrite a delivered report.
    output = root / 'reports' / (end.strftime('%Y%m%d') + '_' + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=True)
    # Runs after feedback and mute filtering, so the platform is only asked about
    # episodes this report actually lists; both the scheduled workflow and the
    # conversational tool pass through here.
    data = verify_national_entries(store, config, data, now=now,
                                   snapshot_path=output / 'national_publish.json.gz',
                                   source_factory=national_factory)
    report_input = output / 'report_input.json'
    report_input.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    from .word import write_word
    word_path = write_word(data, config, output / '站点运行监控日报.docx')
    format_validation = word_path.with_suffix('.format.json') if config.get('template_path') else None
    return {'success': True, 'report_ready': data['report_ready'],
            'format_validation_path': format_agent_path(format_validation) if format_validation else None,
            'report_input_path': format_agent_path(report_input), 'word_path': format_agent_path(word_path),
            'station_counts': data['station_counts'], 'incident_count': len(data['entries']),
            'unverified_station_count': len(data['unverified_stations']),
            'collection_errors': data['collection_errors'], 'limitations': data['limitations'],
            'national_verification': data['national_verification']}
