"""Cross-check source: the CNEMC national publication platform (air.cnemc.cn:18007).

The platform serves what its public pages call: two JSON endpoints, no account, no
documentation, no SLA. Everything here is written to fail safely — a response is only
trusted once the hour it carries matches the hour that was asked for, and nothing
fetched here ever becomes offline evidence (see runtime.verify_national_entries).
"""
from __future__ import annotations

import re
import time
from datetime import datetime

import requests

from .core import TZ, hour_key, local_time

LIVE_PATH = '/HourChangesPublish/GetAllAQIPublishLive'
# Whole-network snapshot for one hour label. An hour the platform does not hold
# answers as an empty list (2026-12-23 probe: 12-22 04:00, asked at 10:30 the next
# day, came back []), and an earlier probe saw its newest snapshot relabelled
# instead (2026-12-22: a 12-21 10:00 request labelled 12-22 20:00). Neither shape is
# a platform failure: both mean "this hour is not verifiable", so a snapshot is
# only used when its rows carry the hour that was asked for.
HISTORY_PATH = '/HourChangesPublish/GetAQIHistoryByConditionHis'
HEADERS = {'Accept': 'application/json, text/javascript, */*; q=0.01',
           'X-Requested-With': 'XMLHttpRequest',
           'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                         '(KHTML, like Gecko) Chrome/119.0 Safari/537.36'}
# Platform record fields, mapped onto the provincial record shape so core.normalize()
# judges presence and validity by the same rule as the provincial source ('NA' and
# '/' are what the platform prints for a missing value; both parse to no value).
FIELD_MAP = {'SO2': 'sO2', 'NO2': 'nO2', 'PM10': 'pM10', 'CO': 'co', 'O3': 'o3', 'PM2_5': 'pM2_5'}
GUANGDONG_CITY_CODE = '44'
_ASPNET_DATE = re.compile(r'/Date\((\d+)')
_HOUR_LABEL = re.compile(r'\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})时\s*')


class NationalPublishError(RuntimeError):
    """The platform could not be reached or answered something unusable.

    `kind` is all a caller may persist: exception text can carry URL details.
    """

    def __init__(self, kind):
        super().__init__(f'national publication platform unavailable: {kind}')
        self.kind = kind


def platform_hour(record):
    """Hour-ending label of one platform row, or None when it carries no usable time."""
    match = _HOUR_LABEL.fullmatch(str(record.get('TimePointStr') or ''))
    if match:
        try:
            year, month, day, hour = map(int, match.groups())
            return hour_key(datetime(year, month, day, hour, tzinfo=TZ))
        except ValueError:
            return None
    stamp = _ASPNET_DATE.search(str(record.get('TimePoint') or ''))
    if stamp:
        return hour_key(datetime.fromtimestamp(int(stamp.group(1)) / 1000, TZ))
    return None


def to_record(row, code):
    """Platform row in the provincial record shape, keyed by the roster code."""
    return {'code': code, 'timePoint': platform_hour(row),
            **{target: row.get(source) for source, target in FIELD_MAP.items()}}


def resolve_codes(rows, stations):
    """Roster code -> platform StationCode, by station name inside Guangdong.

    The two platforms number stations independently: roster 1001A is 广州广雅中学,
    on the platform 1001A is 北京万寿西宫, and 57 roster codes collide with stations
    in other provinces. A name is only paired when it is unique inside the province
    (live rows carry CityCode; history rows only Area).
    """
    areas = {station['city'] + '市' for station in stations}
    by_name = {}
    for row in rows:
        if str(row.get('CityCode') or '').startswith(GUANGDONG_CITY_CODE) or row.get('Area') in areas:
            by_name.setdefault(str(row.get('PositionName')), set()).add(str(row.get('StationCode')))
    mapping = {}
    for station in stations:
        codes = by_name.get(station['name'], set())
        if len(codes) == 1:
            mapping[station['code']] = next(iter(codes))
    return mapping


class NationalPublishSource:
    """The two platform calls behind the same protocol as StationHourHTTPSource."""

    def __init__(self, config, session=None):
        self.config = config
        self.base_url = config['base_url'].rstrip('/')
        self.session = session or requests.Session()
        self.timeout = float(config.get('timeout_seconds', 20))
        self.interval = float(config.get('request_interval_seconds', 0.5))
        self.origin = config.get('origin') or self.base_url
        self._last_request = 0.0
        self._snapshots = {}

    def _post(self, path, *, empty_means_none=False, **kwargs):
        # Pace every call: an undocumented endpoint gets no burst traffic from us.
        wait = self._last_request + self.interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        headers = {**HEADERS, 'Origin': self.origin, 'Referer': self.origin + '/'}
        try:
            response = self.session.post(self.base_url + path, headers=headers,
                                         timeout=self.timeout, **kwargs)
            response.raise_for_status()
            rows = response.json()
        except requests.RequestException as exc:
            raise NationalPublishError(type(exc).__name__) from exc
        except ValueError as exc:
            raise NationalPublishError('bad_response') from exc
        finally:
            self._last_request = time.monotonic()
        if not isinstance(rows, list):
            raise NationalPublishError('bad_response')
        if not rows:
            # The history endpoint says "no snapshot for that hour" with an empty
            # list; the live endpoint has no such answer, so an empty one is broken.
            if empty_means_none:
                return []
            raise NationalPublishError('bad_response')
        if all(platform_hour(row) is None for row in rows):
            raise NationalPublishError('bad_response')
        return rows

    def live(self):
        """Newest whole-network snapshot; the only response that carries CityCode."""
        return self._post(LIVE_PATH)

    def snapshot(self, hour):
        """Whole-network rows for one hour label, or None when the platform has none.

        None covers both an hour past the retention horizon and one the platform has
        not published yet; callers read it as "not verifiable", never as "missing".
        """
        key = hour_key(hour)
        if key not in self._snapshots:
            rows = self._post(HISTORY_PATH, empty_means_none=True,
                              data={'date': local_time(hour).strftime('%Y-%m-%d %H:%M')})
            matching = [row for row in rows if platform_hour(row) == key]
            self._snapshots[key] = matching or None
        return self._snapshots[key]

    def close(self):
        if hasattr(self.session, 'close'):
            self.session.close()
