from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Shanghai')
POLLUTANTS = ('sO2', 'nO2', 'pM10', 'co', 'o3', 'pM2_5')
# Healthy hours between problem runs merge episodes only up to this many
# consecutive hours: a brief bounce-back reads as one flapping incident, a
# longer healthy stretch reads as a genuine recovery and starts a new episode.
MAX_MERGE_GAP_HOURS = 3
# Flags the platform attaches to values its own QC rejects. Inside an outage a
# station can keep sending all-zero or negative values flagged this way: 清城银盏
# 2026-12-15 15:00-17:00 did so between two offline runs, read as a recovery, and
# a 94-hour outage went out as 26 + 65 hours. H and Re remain valid values (they
# do not block recovery); PM is the particulate-channel flag paired with TSL/SC,
# not a fault mark. Extend this set only on values confirmed invalid.
INVALID_MARKS = frozenset({'PS', 'PZ', 'PF'})
# Disclosed until a cross-check source for 国控 stations is configured; runtime swaps
# it for the verification note when one is (see runtime.verify_national_entries).
SINGLE_NATIONAL_SOURCE_NOTE = '国控目前仅接入省控小时接口，独立发布源未接入。'


def merge_hour_spans(items):
    """Merge per-station spans (same city/source) into re-fetch windows."""
    merged = []
    for item in sorted(items, key=lambda i: local_time(i['start'])):
        start, end = local_time(item['start']), local_time(item['end'])
        if merged and local_time(merged[-1]['end']) >= start - timedelta(hours=1):
            if end > local_time(merged[-1]['end']):
                merged[-1]['end'] = item['end']
        else:
            merged.append({'start': item['start'], 'end': item['end']})
    return merged


def local_time(value=None):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    value = value or datetime.now(TZ)
    return value.replace(tzinfo=TZ) if value.tzinfo is None else value.astimezone(TZ)


def hour_key(value):
    return local_time(value).replace(minute=0, second=0, microsecond=0).isoformat()


def hours(start, end):
    """Hour-ending labels: (start, end], never 25 labels for a daily window."""
    current = local_time(start).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while current <= local_time(end):
        yield hour_key(current)
        current += timedelta(hours=1)


def parse_value(value):
    """Keep numeric availability separate from quality flags and invalid sentinels."""
    match = re.fullmatch(r'\s*([+-]?\d+(?:\.\d+)?)(?:\(([^)]*)\))?\s*', str(value))
    if not match:
        return None, None
    number = float(match[1])
    return (number if math.isfinite(number) and number >= 0 else None), match[2]


def normalize(record):
    code = str(record.get('code') or record.get('station_code') or '').strip()
    stamp = record.get('timePoint') or record.get('timestamp')
    if not code or not stamp:
        raise ValueError('station code and hourly timestamp are required')
    timestamp = local_time(stamp)
    if timestamp.minute or timestamp.second or timestamp.microsecond:
        raise ValueError('non-hourly timestamp')
    values, marks, valid = {}, {}, {}
    for field in POLLUTANTS:
        values[field], embedded = parse_value(record.get(field))
        mark_field = 'cO_Mark' if field == 'co' else field + '_Mark'
        marks[field] = record.get(mark_field) or embedded
        valid[field] = (values[field] is not None
                        and str(marks[field] or '').strip().upper() not in INVALID_MARKS)
    # The station uploaded when some parameter carries a value that is not
    # fault-flagged; one valid factor is still an upload.
    present = any(valid.values())
    return {
        'code': code, 'hour': hour_key(timestamp), 'values': values, 'marks': marks,
        'present': present,
        'data_complete': present and all(v is not None for v in values.values()),
        'quality_complete': all(v is not None and not marks[k] for k, v in values.items()),
        'raw': record,
    }


def _missing_fields(raw_text):
    """Parameter fields absent in one raw hourly record; a NULL record means all absent."""
    if raw_text is None:
        return set(POLLUTANTS)
    cell = normalize(json.loads(raw_text))
    if not cell['present']:
        # Nothing but fault-flagged values: no parameter carried data.
        return set(POLLUTANTS)
    return {field for field in POLLUTANTS if cell['values'][field] is None}


def _seen_back(cell):
    """When the hour was first seen back; None while it has not come back."""
    if not cell['present']:
        return None
    return local_time(cell['recovered_at'] or cell['observed_at'])


def _longest_simultaneous(cells):
    """Longest run of adjacent hours observed missing at one and the same time.

    An hour is missing from the moment it was first seen absent until the
    moment it was first seen back. Hours that were never down together — a
    late hour beside a three-hour gap (西马 2026-12-16), or single hours spread
    over a day (南沙大稳 2026-12-17) — do not add up to an outage, however
    they accumulate.
    """
    best = run = 0
    first = back = previous = None
    for cell in cells:
        hour = local_time(cell['hour'])
        seen_first = local_time(cell['first_missing_at'] or cell['observed_at'])
        seen_back = _seen_back(cell)
        until = seen_back if back is None else back if seen_back is None else min(back, seen_back)
        if run and hour - previous == timedelta(hours=1) and (until is None or max(first, seen_first) < until):
            run, first, back = run + 1, max(first, seen_first), until
        else:
            run, first, back = 1, seen_first, seen_back
        best = max(best, run)
        previous = hour
    return best


def _consecutive_groups(cells):
    """Split hour-ending labels into runs of adjacent hours."""
    groups = []
    for cell in cells:
        if groups and local_time(cell['hour']) - local_time(groups[-1][-1]['hour']) == timedelta(hours=1):
            groups[-1].append(cell)
        else:
            groups.append([cell])
    return groups


class MonitorStore:
    """SQLite transactions serialize collector/report calls without losing first observations."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS stations (
                  code TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL,
                  type TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0,
                  confirmed INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS cells (
                  code TEXT NOT NULL, source TEXT NOT NULL, hour TEXT NOT NULL,
                  present INTEGER NOT NULL, data_complete INTEGER NOT NULL, quality_complete INTEGER NOT NULL,
                  observed_at TEXT NOT NULL, first_missing_at TEXT,
                  recovered_at TEXT, first_present_at TEXT, completed_at TEXT, raw TEXT,
                  PRIMARY KEY(code, source, hour));
                CREATE TABLE IF NOT EXISTS runs (
                  id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL,
                  source TEXT NOT NULL, city TEXT NOT NULL, start TEXT NOT NULL,
                  end TEXT NOT NULL, success INTEGER NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS unpublished (
                  source TEXT NOT NULL, city TEXT NOT NULL, hour TEXT NOT NULL,
                  first_seen_at TEXT NOT NULL, PRIMARY KEY(source, city, hour));
                CREATE TABLE IF NOT EXISTS city_baseline (
                  source TEXT NOT NULL, city TEXT NOT NULL, day TEXT NOT NULL,
                  stations INTEGER NOT NULL, PRIMARY KEY(source, city, day));
                CREATE INDEX IF NOT EXISTS cells_missing ON cells(first_missing_at, present);
                CREATE TABLE IF NOT EXISTS verification_cells (
                  code TEXT NOT NULL, source TEXT NOT NULL, hour TEXT NOT NULL,
                  present INTEGER NOT NULL, data_complete INTEGER NOT NULL,
                  observed_at TEXT NOT NULL, raw TEXT NOT NULL,
                  PRIMARY KEY(code, source, hour));
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(cells)')}
            if 'first_missing_raw' not in columns:
                db.execute('ALTER TABLE cells ADD COLUMN first_missing_raw TEXT')
            if db.execute('PRAGMA user_version').fetchone()[0] < 1:
                # Hours stored as uploads before INVALID_MARKS existed were
                # judged on numeric presence alone: re-judge them once.
                self._rejudge_flagged_uploads(db)
                db.execute('PRAGMA user_version=1')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=60)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _rejudge_flagged_uploads(db):
        """Turn stored uploads that carry nothing but fault-flagged values into
        missing hours, dated from when each record first arrived."""
        if not INVALID_MARKS:
            return
        marks = sorted(INVALID_MARKS)
        rows = db.execute('SELECT code,source,hour,raw FROM cells WHERE present=1 AND ('
                          + ' OR '.join(['raw LIKE ?'] * len(marks)) + ')',
                          [f'%{mark}%' for mark in marks]).fetchall()
        for row in rows:
            if normalize(json.loads(row['raw']))['present']:
                continue
            db.execute('''UPDATE cells SET present=0,data_complete=0,quality_complete=0,
                first_missing_at=COALESCE(first_missing_at,first_present_at,observed_at),
                first_missing_raw=COALESCE(first_missing_raw,raw)
                WHERE code=? AND source=? AND hour=?''', (row['code'],row['source'],row['hour']))

    def seed(self, stations):
        with self.connect() as db:
            for station in stations:
                if station['type'] not in ('国控', '省控'):
                    raise ValueError('unsupported station type')
                db.execute('''INSERT INTO stations(code,name,city,type,active,confirmed)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,city=excluded.city,type=excluded.type,
                    confirmed=excluded.confirmed,
                    active=CASE WHEN excluded.confirmed=1 THEN excluded.active ELSE stations.active END''',
                    (station['code'], station['name'], station['city'], station['type'],
                     int(station.get('active', False)), int(station.get('confirmed', False))))
            # The roster table mirrors the configuration exactly: a station dropped
            # from the configured scope must leave the monitored set, otherwise it
            # keeps inflating counts and the unverified-candidate list forever.
            keep = {station['code'] for station in stations}
            removed = [row['code'] for row in db.execute('SELECT code FROM stations')
                       if row['code'] not in keep]
            db.executemany('DELETE FROM stations WHERE code=?', [(code,) for code in removed])
            return removed

    def stations(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM stations ORDER BY type,city,code')]

    def expected_stations(self, source, city, *, now=None, days=14):
        """How many stations this city/source normally returns.

        Taken from the largest credible response seen over the recent past rather
        than from the configured roster: a city can legitimately hold codes that
        never report (2026-10 肇庆 reported 11 of 21 configured), and only history
        tells the two apart. Returns None when there is no history yet, so the first
        runs cannot reject a healthy city.
        """
        reference = local_time(now)
        since = (reference - timedelta(days=days)).date().isoformat()
        with self.connect() as db:
            row = db.execute('SELECT MAX(stations) FROM city_baseline WHERE source=? AND city=? AND day>=?',
                             (source, city, since)).fetchone()
        return row[0] if row and row[0] else None

    def backfill_baseline(self, *, now=None, days=14):
        """Seed `city_baseline` from the cells already stored.

        A freshly deployed database has no baseline rows, so the "is this hour thin"
        check would be toothless for its first day. The stored cells carry the same
        history (every station-hour that ever arrived), so the widest already-observed
        hour per city/source/day is the number the collector would have written.
        Only days inside the same `days` window `expected_stations` reads are seeded,
        and each day contributes its own widest hour, so one truncated day cannot
        lower the bar for the days around it.
        """
        since = local_time(now).replace(hour=0, minute=0, second=0, microsecond=0)
        since = hour_key(since - timedelta(days=days))
        with self.connect() as db:
            db.execute('''INSERT INTO city_baseline(source,city,day,stations)
                SELECT src,city,day,MAX(stations) FROM (
                    SELECT c.source src, s.city city, substr(c.hour,1,10) day,
                           COUNT(DISTINCT c.code) stations
                    FROM cells c JOIN stations s ON s.code=c.code
                    WHERE c.present=1 AND c.hour>=?
                    GROUP BY c.source, s.city, substr(c.hour,1,10))
                GROUP BY src,city,day
                ON CONFLICT(source,city,day) DO UPDATE SET
                  stations=MAX(city_baseline.stations, excluded.stations)''', (since,))
            return db.execute('SELECT COUNT(*) FROM city_baseline').fetchone()[0]

    def baseline_missing(self):
        """True when no baseline has been seeded yet, so collect backfills it once."""
        with self.connect() as db:
            return db.execute('SELECT 1 FROM city_baseline LIMIT 1').fetchone() is None

    def record_baseline(self, source, city, stations, observed_at):
        """Remember how many stations this city returned in one full hour.

        Only called for slices the completeness check accepted in full: recording a
        truncated response as the norm would raise the bar and start rejecting the
        healthy city.
        """
        if not stations:
            return
        with self.connect() as db:
            self._record_baseline(db, source, city, int(stations),
                                  local_time(observed_at).isoformat())

    def _record_baseline(self, db, source, city, observed, observed_at):
        """Keep the widest single-hour station count seen today as this city's size."""
        day = observed_at[:10]
        current = db.execute('SELECT stations FROM city_baseline WHERE source=? AND city=? AND day=?',
                             (source, city, day)).fetchone()
        if current is not None and current['stations'] >= observed:
            return
        db.execute('''INSERT INTO city_baseline(source,city,day,stations) VALUES(?,?,?,?)
            ON CONFLICT(source,city,day) DO UPDATE SET stations=excluded.stations''',
                   (source, city, day, observed))

    def ingest(self, *, source, city, start, end, records, observed_at, success=True, detail='',
               station_types=('国控', '省控'), published_through=None, defer_hours=()):
        """Persist one slice.

        `published_through` and `defer_hours` both describe hours the source
        had not published when the slice was taken (a lagging tail, or an hour that
        came back with only a fraction of the city's stations). Such hours are an
        API state, not station behaviour: their cells stay untouched and they are
        queued for a later re-query instead of being read as station silence.
        """
        observed_at = local_time(observed_at).isoformat()
        start, end = local_time(start), local_time(end)
        if end > local_time(observed_at):
            raise ValueError('cannot observe future hourly labels')
        grid = set(hours(start, end))
        normalized = {}
        try:
            for record in records:
                cell = normalize(record)
                if cell['hour'] in grid:
                    key = (cell['code'], cell['hour'])
                    if key in normalized and normalized[key]['raw'] != cell['raw']:
                        raise ValueError('conflicting duplicate station/hour rows')
                    normalized[key] = cell
        except (ValueError, TypeError):
            success, detail = False, '返回记录格式错误或存在冲突，未用于离线判定'
        published = local_time(published_through) if published_through else None
        # Hours the source still owes us: everything past the published tail, plus
        # whatever the caller already determined came back under-covered.
        unpublished = ({hour for hour in grid if published is not None and local_time(hour) > published}
                       | {hour for hour in defer_hours if hour in grid})
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO runs(observed_at,source,city,start,end,success,detail) VALUES(?,?,?,?,?,?,?)',
                       (observed_at, source, city, start.isoformat(), end.isoformat(), int(success), detail))
            # Unpublished hours are queued whether or not this slice could be used:
            # a slice we had to reject still tells us those hours were not delivered,
            # so later runs must ask again instead of forgetting them.
            for hour in sorted(unpublished):
                db.execute('INSERT OR IGNORE INTO unpublished(source,city,hour,first_seen_at) VALUES(?,?,?,?)',
                           (source, city, hour, observed_at))
            if not success:
                return False
            if published is not None:
                # Only the hours this slice actually covered stop being pending; a
                # narrow recent slice must not clear older unpublished markers it
                # never fetched.
                db.execute('DELETE FROM unpublished WHERE source=? AND city=? AND hour>=? AND hour<=?',
                           (source, city, hour_key(start), published.isoformat()))

            roster = [row for row in db.execute('SELECT * FROM stations WHERE city=?', (city,)) if row['type'] in station_types]
            known = {row['code'] for row in roster}
            if any(code not in known for code, _ in normalized):
                raise ValueError('response includes unexpected station codes')
            # Bootstrap membership only from stations actually observed. Never turn old,
            # never-seen candidate stations into offline incidents.
            seen = {code for code, _ in normalized}
            for row in roster:
                if row['code'] in seen and not row['confirmed']:
                    db.execute('UPDATE stations SET active=1 WHERE code=?', (row['code'],))
                if not row['active'] and row['code'] not in seen:
                    continue
                for hour in sorted(grid):
                    if hour in unpublished:
                        continue
                    cell = normalized.get((row['code'], hour))
                    present = bool(cell and cell['present'])
                    # Offline tracking starts only when an hour carries no valid
                    # data at all; single-parameter gaps stay in raw evidence.
                    first_missing = None if present else observed_at
                    raw = json.dumps(cell['raw'], ensure_ascii=False) if cell else None
                    db.execute('''INSERT INTO cells(code,source,hour,present,data_complete,quality_complete,
                        observed_at,first_missing_at,recovered_at,first_present_at,completed_at,raw,first_missing_raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(code,source,hour) DO UPDATE SET
                        first_missing_at=COALESCE(cells.first_missing_at,excluded.first_missing_at),
                        first_missing_raw=CASE WHEN cells.first_missing_at IS NULL THEN excluded.first_missing_raw ELSE cells.first_missing_raw END,
                        recovered_at=CASE WHEN excluded.present=1 AND cells.first_missing_at IS NOT NULL
                          THEN COALESCE(cells.recovered_at,excluded.observed_at) ELSE cells.recovered_at END,
                        first_present_at=COALESCE(cells.first_present_at,excluded.first_present_at),
                        completed_at=CASE WHEN excluded.data_complete=1 AND cells.data_complete=0
                          THEN excluded.observed_at ELSE cells.completed_at END,
                        present=excluded.present,data_complete=excluded.data_complete,quality_complete=excluded.quality_complete,
                        observed_at=excluded.observed_at,raw=excluded.raw
                        WHERE excluded.observed_at >= cells.observed_at''',
                        (row['code'], source, hour, int(present), int(bool(cell and cell['data_complete'])), int(bool(cell and cell['quality_complete'])),
                         observed_at, first_missing, None, observed_at if present else None,
                         observed_at if cell and cell['data_complete'] else None, raw, raw if first_missing else None))

        return True

    def pending_hours(self, *, before):
        """Still-missing hours worth re-checking, as spans per city/source/station.

        Two kinds stay queued and nothing else does:
          * a recent hour (`before` <= hour) whose row never arrived on time.
            The platform may still backfill it, and until someone asks again
            the report can only keep saying 待回补 for it (南沙大稳 2026-12-17
            16:00 was backfilled only after it had left the lookback window).
          * an hour of a trailing outage, whatever its age: no later hour
            proves the station is back, so it is re-asked until data shows up.
        An hour that has arrived again is never queued, and one past `before`
        with later data has left the rotation.
        """
        with self.connect() as db:
            rows = list(db.execute('''SELECT DISTINCT s.city,c.source,c.code,c.hour
                FROM cells c JOIN stations s ON s.code=c.code
                WHERE c.first_missing_at IS NOT NULL AND c.present=0 AND s.active=1
                  AND (c.hour>=? OR NOT EXISTS (
                        SELECT 1 FROM cells c2 WHERE c2.code=c.code AND c2.source=c.source
                          AND c2.hour>c.hour AND c2.present=1))
                ORDER BY s.city,c.source,c.code,c.hour''', (local_time(before).isoformat(),)))
        intervals = []
        for row in rows:
            if (intervals and intervals[-1]['city'] == row['city']
                and intervals[-1]['source'] == row['source']
                and intervals[-1]['code'] == row['code']
                and local_time(row['hour']) - local_time(intervals[-1]['end']) == timedelta(hours=1)):
                intervals[-1]['end'] = row['hour']
            else:
                intervals.append({'city':row['city'], 'source':row['source'], 'code':row['code'],
                                  'start':row['hour'], 'end':row['hour']})
        return intervals

    def unpublished_hours(self):
        """Hours the source had not published yet, as re-fetch spans per city/source.

        These are not offline evidence — they simply were never available when the
        slice was taken, so a later collect keeps asking until the source catches up
        (or the hours age out of the lookback window)."""
        with self.connect() as db:
            rows = list(db.execute('''SELECT city,source,hour FROM unpublished
                ORDER BY city,source,hour'''))
        spans = []
        for row in rows:
            if (spans and spans[-1]['city'] == row['city'] and spans[-1]['source'] == row['source']
                    and local_time(row['hour']) - local_time(spans[-1]['end']) == timedelta(hours=1)):
                spans[-1]['end'] = row['hour']
            else:
                spans.append({'city': row['city'], 'source': row['source'],
                              'start': row['hour'], 'end': row['hour']})
        return spans

    def prune_unpublished(self, before):
        """Stop re-asking for hours so old the upstream will never publish them.

        Without a horizon a never-published hour would be re-fetched every run for
        ever; these hours simply stay unobserved (the report says so) instead."""
        with self.connect() as db:
            return db.execute('DELETE FROM unpublished WHERE hour<?',
                              (local_time(before).isoformat(),)).rowcount

    def open_gaps(self, code, *, include_backfilled=False):
        """Merged observed-missing spans per source for one station.

        Still-missing hours (present=0) are the ongoing-tracking view. Feedback
        matching also needs spans the platform already backfilled: their sticky
        first_missing_at evidence keeps those episodes matchable after recovery.
        """
        with self.connect() as db:
            sql = '''SELECT source,hour FROM cells
                WHERE code=? AND first_missing_at IS NOT NULL'''
            if not include_backfilled:
                sql += ' AND present=0'
            rows = list(db.execute(sql + ' ORDER BY source,hour', (code,)))
        spans = []
        for row in rows:
            if (spans and spans[-1]['source'] == row['source']
                and local_time(row['hour']) - local_time(spans[-1]['end']) == timedelta(hours=1)):
                spans[-1]['end'] = row['hour']
            else:
                spans.append({'source': row['source'], 'start': row['hour'], 'end': row['hour']})
        return spans

    def save_verification(self, source, records, observed_at):
        """Keep rows a cross-check source returned for an already-listed episode.

        Stored apart from `cells` on purpose: a cross-check must never start an
        episode, enter the re-check rotation, or count as a failed collection run —
        it only annotates what the provincial source already established.
        """
        observed_at = local_time(observed_at).isoformat()
        cells = [normalize(record) for record in records]
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('''INSERT INTO verification_cells(code,source,hour,present,data_complete,observed_at,raw)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(code,source,hour) DO UPDATE SET
                present=excluded.present,data_complete=excluded.data_complete,
                observed_at=excluded.observed_at,raw=excluded.raw
                WHERE excluded.observed_at>=verification_cells.observed_at''',
                [(cell['code'], source, cell['hour'], int(cell['present']), int(cell['data_complete']),
                  observed_at, json.dumps(cell['raw'], ensure_ascii=False)) for cell in cells])

    def verification_cells(self, code, source, start, end):
        """Cross-check rows kept for one station between two hour labels, inclusive."""
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT * FROM verification_cells
                WHERE code=? AND source=? AND hour>=? AND hour<=? ORDER BY hour''',
                (code, source, hour_key(start), hour_key(end)))]

    def report(self, end, *, national_sources, provincial_source, min_missing_hours=4):
        end = local_time(end)
        start = end - timedelta(days=1)
        entries, unknown, errors = [], [], []
        with self.connect() as db:
            roster = list(db.execute('SELECT * FROM stations ORDER BY type,city,code'))
            for station in roster:
                if not station['active']:
                    if not station['confirmed']:
                        unknown.append(dict(station))
                    continue
                sources = national_sources if station['type'] == '国控' else [provincial_source]
                main_source = sources[0]
                # Hour classification:
                #   offline  — no parameter with an unflagged or validly flagged
                #              value (absent, '—' or a fault mark) at some observation
                #   impaired — data arrived but a factor is missing or flagged
                #   healthy  — complete, unflagged data
                # Episodes are built from offline hours only (all-parameter rule).
                # Impaired hours prove the station resumed uploading, so they are
                # not offline hours: they neither bound an episode, nor count into
                # its duration, nor bridge it to the 4-hour floor. An episode that
                # never sees a complete hour afterwards stays unresolved (备注
                # names the factor still down) and keeps being tracked.
                # Offline is judged on observation history (first_missing_at is
                # sticky), so a platform backfill before report time does not erase
                # the episode — a healed outage is listed inside the 24h window as
                # recovered/已回补 and only leaves via the window rule below.
                # Hours with any uploaded data (healthy or impaired) no longer
                # split episodes outright: intermittent runs inside the 24h window
                # merge into one cumulative episode (see below); only a gap
                # reaching beyond the window splits.
                cells_all = list(db.execute('''SELECT * FROM cells WHERE code=? AND source=?
                    AND hour<=? ORDER BY hour''',
                    (station['code'], main_source, end.isoformat())))

                def _status(cell):
                    if cell['first_missing_at'] is not None or not cell['present']:
                        return 'offline'
                    if not cell['data_complete']:
                        return 'impaired'
                    return 'healthy'

                runs = []
                for cell in cells_all:
                    if _status(cell) != 'offline':
                        continue
                    if runs and local_time(cell['hour']) - local_time(runs[-1][-1]['hour']) == timedelta(hours=1):
                        runs[-1].append(cell)
                    elif runs and db.execute('''SELECT 1 FROM cells WHERE code=? AND source=?
                            AND hour>? AND hour<? LIMIT 1''',
                            (station['code'], main_source,
                             runs[-1][-1]['hour'], cell['hour'])).fetchone() is None:
                        # Only an unobserved blind window (no rows at all) sits
                        # between the two offline runs: it cannot prove the
                        # station was up, so they stay one episode.
                        runs[-1].append(cell)
                    else:
                        runs.append([cell])

                # Intermittent outages separated by uploaded hours merge into one
                # cumulative episode when the whole gap sits inside the report
                # window and stays within MAX_MERGE_GAP_HOURS: rows between two
                # runs all carry uploaded data (healthy or impaired — offline
                # rows would have formed a run of their own), a gap reaching
                # before the window keeps an earlier healed episode separate
                # instead of chaining it onto today's outage, and a long
                # uploaded stretch counts as a real recovery rather than a
                # flapping break. Uploaded gap hours prove the station was up
                # and stay out of the counted duration.
                episodes = []
                for run in runs:
                    gap_hours = None
                    if episodes:
                        cursor = local_time(episodes[-1][0][-1]['hour']) + timedelta(hours=1)
                        boundary = local_time(run[0]['hour'])
                        while (cursor < boundary and cursor > start
                               and (gap_hours or 0) < MAX_MERGE_GAP_HOURS):
                            gap_hours = (gap_hours or 0) + 1
                            cursor += timedelta(hours=1)
                        if cursor < boundary:
                            gap_hours = None
                    if gap_hours is None:
                        episodes.append((run, 0))
                    else:
                        episodes[-1] = (episodes[-1][0] + run, episodes[-1][1] + gap_hours)
                for group, healthy_gap_hours in episodes:
                    # Only episodes containing a genuine station-offline hour qualify:
                    # single-factor impairment without an outage never initiates one.
                    offline_hours = [c for c in group if _status(c) == 'offline']
                    if not offline_hours:
                        continue
                    event_start = local_time(group[0]['hour']) - timedelta(hours=1)
                    event_end = local_time(group[-1]['hour'])
                    span_hours = int((event_end - event_start).total_seconds() // 3600)
                    # Duration counts offline hours: observed uploaded breaks
                    # (healthy or impaired) inside the window are subtracted,
                    # while unobserved blind spans still count against the
                    # episode (they cannot prove the station was up). The
                    # threshold judges this counted duration.
                    counted_hours = span_hours - healthy_gap_hours
                    if counted_hours < min_missing_hours:
                        continue
                    # The threshold is reached by min_missing_hours adjacent hours
                    # missing at one and the same observation, nothing less:
                    # merged hours that were never down together shape the
                    # duration of a listed episode but cannot start one.
                    if _longest_simultaneous(offline_hours) < min_missing_hours:
                        continue
                    window_affected_hours = sum(
                        start < local_time(hour_key(event_start + timedelta(hours=offset))) <= end
                        for offset in range(1, span_hours + 1)) - healthy_gap_hours
                    complete_sources, remaining = [], {}
                    for source in sources:
                        holes = []
                        for cell in group:
                            latest = db.execute('SELECT data_complete FROM cells WHERE code=? AND source=? AND hour=?',
                                                (station['code'], source, cell['hour'])).fetchone()
                            if latest is None or not latest['data_complete']:
                                holes.append(cell['hour'])
                        remaining[source] = holes
                        if not holes:
                            complete_sources.append(source)
                    backfilled = bool(complete_sources)
                    # Parameters absent at any hour of the episode. Backfilled hours
                    # carry the refill in `raw`, so the first-seen raw from while the
                    # hour was missing is the evidence that matters; a NULL record
                    # means the station uploaded nothing at all.
                    missing_parameters = sorted({field for cell in group
                        for field in _missing_fields(
                            cell['first_missing_raw'] if cell['first_missing_at'] is not None
                            else cell['raw'])})
                    latest = db.execute('''SELECT hour,present,quality_complete,data_complete,
                        first_missing_at,first_missing_raw FROM cells
                        WHERE code=? AND source=? AND hour<=? ORDER BY hour DESC LIMIT 1''',
                        (station['code'], main_source, end.isoformat())).fetchone()
                    # Recovery means the station delivered complete data again at some
                    # point after the episode. Quality/repair flags (H, Re) do not
                    # block recovery — they are valid values; only absent or '—'
                    # factors keep an episode unresolved.
                    recovery = db.execute('''SELECT hour FROM cells WHERE code=? AND source=?
                        AND hour>? AND hour<=? AND present=1 AND data_complete=1 ORDER BY hour LIMIT 1''',
                        (station['code'], main_source, event_end.isoformat(), end.isoformat())).fetchone()
                    # Hour labels at which the episode was first seen healed, by either
                    # proof: a complete hour after it, or the last offline hour fully
                    # backfilled (the platform restored the whole gap).
                    healed = [local_time(recovery['hour'])] if recovery is not None else []
                    last_offline = offline_hours[-1]
                    if last_offline['present'] and last_offline['data_complete']:
                        healed.append(local_time(hour_key(
                            last_offline['completed_at'] or last_offline['observed_at'])))
                    recovered = bool(healed)
                    # A report whose window ends before the earliest proof could only
                    # list the episode as unrecovered (持续跟进), so the window that
                    # contains it owes the entry its closure.
                    recovered_in = min(healed) if healed else None
                    # An episode fully inside the past drops out once healed before
                    # this window; one that never healed stays tracked without a term
                    # limit. One whose healing this window saw is listed once more as
                    # recovered: the day before read 持续跟进, and a silent exit left
                    # readers without the outcome (高明杨和 2026-12-20, offline until
                    # 10:00, complete again at 11:00, absent from the next report).
                    if event_end <= start and recovered and not start < recovered_in <= end:
                        continue
                    if recovered:
                        evidence_kind = (f'整站小时数据无数据达到{min_missing_hours}小时，'
                                         '设备离线原因待核实')
                    else:
                        evidence_kind = (f'整站小时数据无数据达到{min_missing_hours}小时，其后未完全恢复'
                                         '（仍有因子无数据），设备离线原因待核实')
                    # Remark evidence for the attachment table: every all-parameter
                    # outage sub-window, plus which factors still carry no value.
                    offline_runs = []
                    for cell in offline_hours:
                        if (offline_runs and local_time(cell['hour'])
                                - local_time(offline_runs[-1][-1]['hour']) == timedelta(hours=1)):
                            offline_runs[-1].append(cell)
                        else:
                            offline_runs.append([cell])
                    offline_spans = [
                        {'start': (local_time(run[0]['hour']) - timedelta(hours=1)).isoformat(),
                         'end': max(c['hour'] for c in run)}
                        for run in offline_runs
                    ]
                    # Judge what is still unresolved from the latest hour after
                    # the episode that actually carries data: an impaired tail
                    # proves the station uploads again and shows which factor is
                    # still down; with no data at all after the episode, every
                    # factor stays missing.
                    unresolved_factors = None
                    if not recovered:
                        tail = db.execute('''SELECT raw FROM cells WHERE code=? AND source=?
                            AND hour>? AND hour<=? AND present=1 ORDER BY hour DESC LIMIT 1''',
                            (station['code'], main_source, event_end.isoformat(), end.isoformat())).fetchone()
                        if tail is None:
                            unresolved_factors = {'missing': sorted(POLLUTANTS)}
                        else:
                            parsed_tail = normalize(json.loads(tail['raw']))
                            unresolved_factors = {
                                'missing': [f for f in POLLUTANTS if parsed_tail['values'][f] is None]
                            }
                    entries.append({
                        **dict(station), 'source': main_source,
                        'offline_start': event_start.isoformat(), 'offline_end': event_end.isoformat(),
                        'affected_hours': counted_hours,
                        'window_affected_hours': window_affected_hours,
                        'observed_missing_hours': len(offline_hours),
                        'offline_spans': offline_spans,
                        'unresolved_factors': unresolved_factors,
                        'first_observed_at': min(c['first_missing_at'] or c['observed_at'] for c in group),
                        'recovered': recovered, 'status_as_of': latest['hour'] if latest else None,
                        'backfill_status': '已回补' if backfilled else '待回补',
                        'backfill_sources': complete_sources, 'remaining_hours': remaining,
                        'carry_over': event_start < start,
                        'evidence_kind': evidence_kind,
                        'missing_parameters': missing_parameters,
                    })
                # A successful collect must cover the end hour; stale or failed collection
                # makes the result incomplete, never a blanket "all normal" conclusion.
                # An end hour still unpublished upstream is reported as such: the window
                # is equally uncovered, but the reason must not be blamed on the station.
                latest = db.execute('SELECT observed_at FROM cells WHERE code=? AND source=? AND hour=?',
                                    (station['code'], main_source, end.isoformat())).fetchone()
                if latest is None or local_time(latest['observed_at']) < end:
                    pending_publish = db.execute(
                        'SELECT 1 FROM unpublished WHERE source=? AND city=? AND hour=?',
                        (main_source, station['city'], end.isoformat())).fetchone()
                    errors.append({
                        'code': station['code'], 'city': station['city'],
                        'reason': '截止小时上游尚未发布' if pending_publish else '截止小时取数未完成',
                    })
            recent_runs = list(db.execute('SELECT * FROM runs WHERE observed_at>? ORDER BY id', (start.isoformat(),)))
            # The last attempt for each city/source determines query health; earlier transient
            # errors resolved by a later successful request should not block the report.
            last = {}
            for run in recent_runs:
                last[(run['city'], run['source'])] = run
            errors.extend({'city': r['city'], 'source': r['source'], 'reason': r['detail']}
                          for r in last.values() if not r['success'])
            # Report the configured monitoring scope, not the subset that happened
            # to return data this run: a station with no uploads is still in scope.
            counts = {kind: sum(s['type'] == kind for s in roster) for kind in ('国控', '省控')}
        # Reading order follows the outage timeline: earliest offline start first,
        # so both the JSON contract and the Word sections (which filter this list
        # by type) list incidents chronologically instead of by city/code.
        entries.sort(key=lambda e: (local_time(e['offline_start']), local_time(e['offline_end']),
                                    e['city'], e['code']))
        return {
            'schema_version': 'station_operation_daily/v2', 'window_start': start.isoformat(),
            'window_end': end.isoformat(), 'generated_at': local_time().isoformat(),
            'entries': entries, 'station_counts': counts, 'unverified_stations': unknown,
            'membership_confirmed': all(s['confirmed'] for s in roster),
            'collection_errors': errors, 'report_ready': not errors,
            'national_sources': national_sources, 'provincial_source': provincial_source,
            'limitations': [
                f'站点离线指全部参数无数据、为"—"或全部为带故障标记（PS、PZ、PF）的无效值；同一时刻连续{min_missing_hours}小时整站无数据即列入日报，先后缺失但从未同时缺到{min_missing_hours}小时的不列入。单因子缺失（未发生整站离线）不计入离线，保留在原始快照中，不单独列入日报。',
                '离线时长只按整站无数据小时累计（无法证明恢复的盲区按起止跨度计入）；数据恢复上传后的部分缺失小时是站点已恢复上传的证据，不再计入离线时长、也不延长离线起止；若其后一直未出现六参数齐全的小时，事件仍未恢复，备注注明仍有因子无数据并持续跟进；质控标记（如H、Re）属有效数值，不阻断恢复判定。',
                '已完全恢复的事件在缺失时段或恢复时刻落在过去24小时窗口内时展示，前一日标注持续跟进的事件在恢复当期列明已恢复及回补状态，两者均出窗后不再跟进；未完全恢复的事件持续跟进，不设期数上限；平台回补不抹掉事件，缺失时段被整段补回的当期仍会列出并标注数据已回补；原始证据保留。',
                '小时数据缺失用于运行监控，不能直接证明设备离线或无法回补。',
                '首次采集前已回补的历史缺口无法还原；离线起止时间为已观察缺失时段。',
            ] + ([] if len(national_sources) > 1 else [SINGLE_NATIONAL_SOURCE_NOTE])
              + ([] if all(s['confirmed'] for s in roster) else ['在运名单尚未人工确认，无记录候选站点单列待核实。']),
        }
