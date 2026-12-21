"""只读评测源：只取当前审核，证据必须来自同轮不可变引用。

盲标证据只投影结构化事实，按显式字段清单挑选：台帐主数据（站名、设备型号）、平台系统生成的
枚举/时间/数值，以及采集器按确定性规则算出的对比标记。不传递人工自由文本（工单标题与内容、
填报备注）、人员姓名、内部标识与文件路径、任意字典键，也不传模型或人工的结论字段——证据包
在研判前采集，本身不含 AI 结论；这里的约束保证评测副本里同样不会混进人与模型的文字。
"""
import hashlib
import json
import math
import re

_TASK = {'order': 'jiangsu_fault_work_order_review', 'event': 'jiangsu_smart_event_ai_judgment'}
_ORDER = {'work_order', 'quality_control', 'monitoring', 'station_alarm_logs',
          'station_environment_history', 'door', 'video', 'same_city_monitoring',
          'city_weather', 'transmission_evidence', 'evidence_time_window'}
_EVENT = {'station_alarm', 'monitoring', 'acquisition_alarm', 'instrument_status',
          'environment', 'compliance', 'qc_history', 'comparison', 'weather', 'door', 'video'}


def _task(scene):
    if scene not in _TASK:
        raise ValueError('不支持的评测场景')
    return _TASK[scene]


async def _query(task, limit, offset, review_id=None, version=None):
    from sqlalchemy import select
    from app.db.models.jiangsu_task_review_db import TaskReviewDB as R
    from app.db.sync_bridge import bridge_session

    cols = [R.review_id, R.subject_id, R.version, R.updated_at, R.status,
            R.human_decision, R.submission]
    if review_id is not None:
        cols.extend([R.event_id, R.execution_id, R.submission])
    # PostgreSQL DISTINCT ON 先选每个对象当前行，再按时间分页或校验版本。
    current = (select(*cols).where(R.task_id == task, R.subject_id != '')
               .distinct(R.subject_id).order_by(R.subject_id, R.updated_at.desc().nulls_last(),
                                                R.version.desc(), R.review_id).subquery())
    stmt = select(current).where(
        current.c.status == 'archived', current.c.human_decision.is_not(None),
        current.c.submission.is_not(None),
    )
    if review_id is not None:
        stmt = stmt.where(current.c.review_id == review_id, current.c.version == version)
    stmt = stmt.order_by(current.c.updated_at.desc().nulls_last(), current.c.review_id)
    async with bridge_session() as session:
        return [dict(row) for row in (await session.execute(stmt.limit(limit).offset(offset))).mappings()]


async def _execution(row):
    from sqlalchemy import select
    from app.db.models.scheduled_task_execution_db import ScheduledTaskExecutionDB as E
    from app.db.sync_bridge import session_db_session

    stmt = select(E.data).where(E.execution_id == row['execution_id'], E.task_id == _TASK['event'],
                                E.event_id == row['event_id'])
    async with session_db_session() as session:
        data = (await session.execute(stmt)).scalar_one()
    if not isinstance(data, dict) or data.get('status') != 'success':
        raise ValueError('研判执行未成功，不能作为评分样本')
    return data


def _run(coro):
    from app.db.sync_bridge import run_db
    return run_db(coro)


def _metadata(row):
    stamp = row['updated_at']
    return {'review_id': row['review_id'], 'subject_id': row['subject_id'],
            'version': int(row['version']), 'updated_at': stamp.isoformat() if stamp else ''}


def list_sources(scene: str, limit: int = 50, offset: int = 0) -> list[dict]:
    if type(limit) is not int or limit < 1 or type(offset) is not int or offset < 0:
        raise ValueError('分页参数无效')
    rows = _run(_query(_task(scene), limit, offset))
    result = []
    for row in rows:
        decision = row.get('human_decision') or {}
        action = decision.get('action')
        if action not in ('confirm', 'reject'):
            continue
        meta = _metadata(row)
        result.append(meta)
    return result


def _order_pack(row):
    from app.utils.path_config import get_data_registry, resolve_agent_path

    sub = row['submission']
    ref, = sub['evidence']
    path = resolve_agent_path(ref['path']).resolve()
    root = (get_data_registry() / 'work_order_review_events').resolve()
    if not path.is_relative_to(root) or path.name != 'review_evidence_pack.json':
        raise ValueError
    pack = json.loads(path.read_text(encoding='utf-8'))
    event_id = row['event_id']
    if pack['event_id'] != event_id:
        # 反馈重跑复用原始包；仅接受重跑事件快照明确指向的同一文件。
        from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage
        snapshot = EventClaimStorage().get(_TASK['order'], event_id).event_snapshot
        payload = snapshot['payload']
        if (snapshot['event_id'] != event_id or payload['source_event_id'] != pack['event_id']
                or payload['work_order_code'] != row['subject_id']
                or resolve_agent_path(payload['evidence_pack_path']).resolve() != path):
            raise ValueError
    if (not pack['event_id'] or pack['work_order_code'] != row['subject_id']
            or not re.fullmatch(r'SOP-\d{2}', pack['sop_id']) or pack['sop_id'] not in sub['review_basis']):
        raise ValueError
    return pack


def _event_pack(row):
    from app.services.jiangsu_smart_event_store import JiangsuEventPackages, encoded
    from app.utils.path_config import get_data_registry, resolve_agent_path

    execution = _run(_execution(row))
    attrs = execution['event_attributes']
    payload = execution.get('event_snapshot', {}).get('payload', {})
    from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage
    claim = EventClaimStorage().get(_TASK['event'], row['event_id'])
    if (not claim or claim.status != 'succeeded' or claim.execution_id != row['execution_id']
            or claim.event_snapshot.get('event_id') != row['event_id']
            or not attrs.get('smart_event_dispatch_token') or not payload.get('evidence_event_id')
            or payload.get('evidence_event_id') != row['event_id']):
        raise ValueError
    subject = row['subject_id']
    if attrs['smart_event_id'] != subject or row['event_id'] != subject:
        raise ValueError
    ref = payload.get('evidence_package_path') or payload.get('evidence_entry_path') or attrs['evidence_package_path']
    path = resolve_agent_path(ref).resolve()
    store = JiangsuEventPackages(get_data_registry() / 'jiangsu_smart_events' / 'store.json')
    package = store.read_evidence_package(ref, subject)
    package.pop('persisted_path', None)
    package.pop('digest', None)
    digest = hashlib.sha256(encoded(package)).hexdigest()
    if (path.name != 'index.json' or path.parent.name != 'evidence-' + digest
            or (attrs.get('evidence_package_id') and attrs['evidence_package_id'] != package.get('collected_at'))):
        raise ValueError
    return package


# ---- 结构化事实投影 ----
# 监测序列沿用按键名的通用投影（只留时间、数值与污染物列）；其余分组按显式清单 {输出键: 源键} 挑选。

_GROUPS = set('stationhour stationhourraw station5minuteraw wo details event day station5minute '
              'data rows list items records detail listitem order history taskstatuses runlogs monitoringcurves '
              'taskdetails series values points abnormal abnormalseries pollutants hourly hour minute fiveminute '
              'minutes alarms logs measurements parameters results devices windows statistics'.split())
_FIELDS = set('t v m n p param unit time timepoint start end starttime endtime createtime updatetime lauchtime '
              'resumetime faulttime recoverytime firstt lastt lifecyclestart lifecycleend pollutant pollutantname '
              'pollutantcode factor factorcode status mark value monitervalue monitorvalue count recordcount '
              'temperature humidity pressure windspeed winddirection flow voltage power online abnormalcount '
              'pm25 pm10 o3 no2 so2 co no nox aqi'.split())
_SAFE = re.compile(r'(?:-?\d{1,9}(?:\.\d+)?|\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?'
                   r'|PM2\.?5|PM10|O3|SO2|NO2?|NOX|CO|AQI|[A-Z]|正常|异常|离线|在线|停电|恢复|温度|湿度|流量|气压|风速|风向|开|关)', re.I)


def _facts(value, scalar=False):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = key.lower().replace('_', '').replace('.', '')
            if name in _GROUPS or name in _FIELDS:
                clean = _facts(item, name in _FIELDS or name in {'values', 'points'})
                if clean is not None:
                    out[key] = clean
        return out or None
    if isinstance(value, list):
        return [v for item in value if (v := _facts(item, scalar)) is not None] or None
    if scalar:
        if isinstance(value, (int, float)) and abs(value) < 1e9 and math.isfinite(value):
            return value
        if isinstance(value, str) and _SAFE.fullmatch(value):
            return value
    return None


_TEXT_LIMIT = 60


def _scalar(value):
    """结构化标量：有限数值、布尔，或 60 字以内、不含反斜杠的单行短文本；长文本、对象与路径不收。"""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) and abs(value) < 1e9 else None
    if isinstance(value, str):
        text = value.strip()
        if 0 < len(text) <= _TEXT_LIMIT and '\n' not in text and '\\' not in text:
            return text
    return None


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and abs(number) < 1e9 else None


def _fields(record, mapping):
    """按显式清单从一条记录取字段；空值不输出。"""
    out = {}
    for target, source in mapping.items():
        value = _scalar(record.get(source)) if isinstance(record, dict) else None
        if value is not None and value != '':
            out[target] = value
    return out


def _rows(records, mapping, limit=None):
    """记录列表投影成清单里的行；整条都取不到字段的行丢弃。"""
    if not isinstance(records, list):
        return None
    rows = [row for row in (_fields(item, mapping) for item in records[:limit]) if row]
    return rows or None


_MONITORING = {'wind_direction': 'windDirect', 'quality': 'qualityType', 'primary_pollutant': 'primaryPollutant'}
_ORDER_ITEM = {'order_type': 'orderTypeStr', 'create_type': 'orderCreateTypeStr', 'urgency': 'urgencyTypeStr',
               'order_status': 'orderStatusStr', 'flow_status': 'workFlowStatusStr',
               'current_point': 'currentPointName', 'is_makeup': 'isMakeup'}
_PROCESS = {'step': 'processStepName', 'start': 'processSdtTime', 'end': 'processEdtTime',
            'submitted': 'isSubmit', 'passed': 'processStatus'}
_FAULT_DEVICE = {'type': 'deviceTypeName', 'brand': 'deviceBrand', 'model': 'deviceModel'}
_WINDOW = {'start': 'start', 'end': 'end', 'lifecycle_start': 'lifecycle_start', 'lifecycle_end': 'lifecycle_end'}
_ANCHOR = {'time': 'time', 'field': 'field', 'step': 'step_name'}
_QC_RECORD = {'pollutant': 'poll', 'type': 'qcType', 'result': 'qcResult', 'start': 'rStart', 'end': 'endTime',
              'standard': 'rValue', 'measured': 'tValue', 'error': 'relativeError', 'status': 'tStatusStr'}
_QC_TASK = {'pollutant': 'poll', 'type': 'qc_type', 'name': 'task_type_name', 'result': 'qc_result',
            'status': 'task_status_label', 'start': 'start_time', 'end': 'end_time',
            'inaccuracy': 'inaccuracy', 'relevant_value': 'relevant_value'}
_QC_STEP = {'index': 'index', 'label': 'label', 'status': 'status', 'time': 'time', 'phase': 'phase'}
_STATION_ALARM = {'time': 'alarmTime', 'grade': 'alarmGrade', 'status': 'alarmStatus', 'description': 'description'}
_ACQUISITION_ALARM = {'start': 'lauchTime', 'end': 'resumeTime', 'type': 'typeStr', 'level': 'criticalLevelStr',
                      'source': 'source', 'description': 'descriptionDE',
                      'process_status': 'processStatusStr', 'warning_status': 'warningStatus'}
_DOOR = {'time': 'eventTime', 'event': 'eventName', 'direction': 'inAndOutType', 'door': 'doorName'}
_VIDEO = {'time': 'captured_at', 'type': 'event_type_label', 'camera_type': 'camera_type', 'image': 'image_available'}
_ENVIRONMENT = {'time': 'timepoint', 'factor': 'pollutantCode', 'value': 'monValue', 'mark': 'mark'}
_SAME_CITY_STATION = {'name': 'station_name', 'type': 'station_type', 'distance_km': 'distance_km', 'nearest': 'is_nearest'}
_NOTABLE = {'time': 'time', 'pollutant': 'pollutant', 'classification': 'classification',
            'delta': 'delta_from_same_city_median'}
_INSTRUMENT = {'param': 'param', 'unit': 'unit'}
_COMPLIANCE = {'created_at': 'createTime', 'updated_at': 'updateTime', 'type': 'orderTypeStr',
               'create_type': 'orderCreateTypeStr', 'urgency': 'urgencyTypeStr', 'status': 'orderStatusStr',
               'flow_status': 'workFlowStatusStr', 'current_point': 'currentPointName',
               'device': 'deviceInfo', 'station': 'stationName'}
_EVENT_CONTEXT = {'station_name': 'site_name', 'station_code': 'site_id', 'clue_tag': 'primary_clue_tag'}
_STATUSES = ('success', 'empty', 'partial', 'failed', 'unavailable', 'skipped')


def _list(value):
    return value if isinstance(value, list) else []


def _nested(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _put(evidence, name, value):
    if value:
        evidence[name] = value


def _records_group(records, **extra):
    """{records: 行} 形态的分组；没有行时整体为空，不输出空分组。"""
    out = {}
    _put(out, 'records', records)
    out.update({key: value for key, value in extra.items() if value})
    return out or None


def _series(rows, extra=None):
    """监测序列：通用投影保留时间与数值列，再补风速风向、空气质量等系统枚举列。"""
    out = []
    for row in _list(rows):
        facts, extra_fields = _facts(row), _fields(row, extra or {})
        if isinstance(row, dict) and (facts or extra_fields):
            out.append({**(facts or {}), **extra_fields})
    return out or None


def _blocks(group, names, extra=None):
    """按块取序列：{块名: {record_count, data: 行}}，没有可用行的块不输出。"""
    out = {}
    for name in names:
        block = group.get(name) if isinstance(group, dict) else None
        data = _series(block.get('data'), extra) if isinstance(block, dict) else None
        if data:
            out[name] = {'record_count': block.get('record_count'), 'data': data}
    return out or None


def _station_alarm(group):
    out = {}
    logs, stats = [], []
    for station in _list(group.get('data') if isinstance(group, dict) else None):
        result = _nested(station, 'result')
        logs.extend(_list(_nested(result, 'alarmLogs')))
        stats.extend(_list(_nested(result, 'alarmStatistics')))
    _put(out, 'records', _rows(logs, _STATION_ALARM))
    _put(out, 'statistics', _rows(stats, {'name': 'name', 'count': 'count'}))
    return out or None


def _quality_control(group):
    if not isinstance(group, dict):
        return None
    out = {}
    _put(out, 'records', _rows(_nested(group, 'history', 'data'), _QC_RECORD))
    tasks, steps = [], []
    for entry in _list(group.get('task_details')):
        status = _nested(entry, 'status', 'data') if isinstance(entry, dict) else None
        task = _fields(status.get('task') if isinstance(status, dict) else None, _QC_TASK)
        if not task:
            continue
        tasks.append(task)
        name = f"{task.get('pollutant') or ''} {task.get('type') or ''}".strip()
        # 步骤明细取带文字状态与时间的快照；另一份只有数字状态码，读不出是哪一步没过。
        steps.extend({'task': name, **step} for step in _rows(_nested(entry, 'status_detail', 'steps'), _QC_STEP) or [])
    _put(out, 'tasks', tasks or None)
    _put(out, 'steps', steps or None)
    return out or None


def _environment(group):
    rows = []
    for item in _list(_nested(group, 'data', 'tableData')):
        row = _fields(item, _ENVIRONMENT)
        # 同一记录的值有数值列与字符串列两种写法，取得到哪个用哪个。
        if 'value' not in row and (number := _number(item.get('monvalue'))) is not None:
            row['value'] = number
        if row:
            rows.append(row)
    return {'records': rows} if rows else None


def _notable(hour):
    row = _fields(hour, _NOTABLE)
    row.update(_fields(_nested(hour, 'same_city'), {'city_median': 'median', 'city_min': 'min', 'city_max': 'max'}))
    row.update(_fields(_nested(hour, 'target'), {'target': 'value'}))
    return row or None


def _same_city(group):
    if not isinstance(group, dict):
        return None
    out = _fields(group, {'scope': 'comparison_scope', 'station_type': 'station_type'})
    _put(out, 'stations', _rows(group.get('comparison_stations'), _SAME_CITY_STATION))
    notable = [row for summary in _list(_nested(group, 'station_hour_raw', 'pollutant_summaries'))
               for hour in _list(_nested(summary, 'notable_hours')) if (row := _notable(hour))]
    _put(out, 'notable', notable[:60] or None)
    return out or None


def _instrument_status(data):
    """仪器状态：各参数的异常点序列，补上通用投影不认的参数名与单位。"""
    out = {}
    for name in ('hour', 'five_minute'):
        block = data.get(name) if isinstance(data, dict) else None
        series = []
        for item in _list(_nested(block, 'series')):
            row = {**(_facts(item) or {}), **_fields(item, _INSTRUMENT)}
            if row:
                series.append(row)
        if series and isinstance(block, dict):
            out[name] = {**_fields(block, {'abnormal_count': 'abnormal_count', 'points': 'points'}), 'series': series}
    return out or None


def _statuses(groups):
    return {k: v['status'] for k, v in groups.items() if isinstance(v, dict) and v.get('status') in _STATUSES}


def _order_evidence(pack):
    """故障工单证据包 → (盲标证据分组, 站点名)。"""
    evidence, overview = {}, {}
    work_order = pack.get('work_order') if isinstance(pack.get('work_order'), dict) else {}
    item = work_order.get('list_item') if isinstance(work_order.get('list_item'), dict) else {}
    records = _list(_nested(work_order, 'detail', 'data'))
    head = records[0] if records and isinstance(records[0], dict) else {}
    overview.update(_fields(pack.get('station'), {'station_name': 'station_name', 'station_code': 'station_code'}))
    overview.update(_fields(item, {'station_name': 'stationName', 'device_info': 'deviceInfo'}))
    overview.update(_fields(pack.get('device'), {'device_info': 'device_info'}))
    overview.update(_fields(pack, {'review_type': 'review_type'}))
    overview.update(_fields(item, _ORDER_ITEM | {'created_at': 'createTime', 'updated_at': 'updateTime'}))
    if device := _fields(head.get('faultDevice'), _FAULT_DEVICE):
        overview['fault_device'] = device
    if process := _rows(head.get('details'), _PROCESS):
        overview['process'] = process
    _put(evidence, 'overview', overview)
    window = pack.get('evidence_time_window') if isinstance(pack.get('evidence_time_window'), dict) else {}
    windows = _fields(window, _WINDOW)
    for target, source in (('fault_start', 'fault_start_anchor'), ('processing_end', 'processing_end_anchor')):
        _put(windows, target, _fields(window.get(source), _ANCHOR))
    _put(evidence, 'time_windows', windows)
    groups = {k: pack[k] for k in pack if k in _ORDER}
    _put(evidence, 'monitoring', _blocks(groups.get('monitoring'), ('station_hour_raw', 'station_5minute_raw'), _MONITORING))
    _put(evidence, 'quality_control', _quality_control(groups.get('quality_control')))
    _put(evidence, 'station_alarm_logs', _station_alarm(groups.get('station_alarm_logs')))
    _put(evidence, 'door', _records_group(_rows(_nested(groups.get('door'), 'data', 'list'), _DOOR)))
    video = groups.get('video') if isinstance(groups.get('video'), dict) else {}
    counts = _nested(video, 'metadata', 'event_type_counts')
    _put(evidence, 'video', _records_group(
        _rows(video.get('data'), _VIDEO),
        type_counts=_rows([{'name': key, 'count': value} for key, value in counts.items()] if isinstance(counts, dict) else None,
                          {'name': 'name', 'count': 'count'})))
    _put(evidence, 'station_environment_history', _environment(groups.get('station_environment_history')))
    _put(evidence, 'same_city_monitoring', _same_city(groups.get('same_city_monitoring')))
    _put(evidence, 'city_weather', _facts(groups.get('city_weather')))
    _put(evidence, 'transmission_evidence', _facts(groups.get('transmission_evidence')))
    _put(evidence, 'source_status', _statuses(groups))
    return evidence, str(overview.get('station_name') or '')


def _event_evidence(package):
    """智能事件证据包 → (盲标证据分组, 站点名)。"""
    evidence = {}
    sources = package['sources']
    groups = {k: s for k, s in sources.items() if k in _EVENT and isinstance(s, dict)}

    def data_of(name):
        return groups[name].get('data') if name in groups else None

    overview = _fields(package.get('event_context'), _EVENT_CONTEXT)
    _put(evidence, 'overview', overview)
    _put(evidence, 'time_windows', _facts(package.get('time_windows')))
    _put(evidence, 'monitoring', _blocks(data_of('monitoring'), ('station_hour',), _MONITORING))
    comparison = [{'stationName': row.get('stationName') or row.get('name'), **row}
                  for row in _list(data_of('comparison')) if isinstance(row, dict)]
    _put(evidence, 'comparison', _records_group(_series(comparison, {'station': 'stationName', **_MONITORING})))
    alarms = []
    for item in _list(data_of('acquisition_alarm')):
        row = _fields(item, _ACQUISITION_ALARM)
        # 未恢复的告警把恢复时间写成 1900-01-01，不是事实，不输出。
        if str(row.get('end', '')).startswith('1900-01-01'):
            row.pop('end')
        if row:
            alarms.append(row)
    _put(evidence, 'acquisition_alarm', _records_group(alarms))
    _put(evidence, 'instrument_status', _instrument_status(data_of('instrument_status')))
    _put(evidence, 'qc_history', _records_group(_rows(data_of('qc_history'), _QC_RECORD)))
    _put(evidence, 'station_alarm', _station_alarm(groups.get('station_alarm')))
    _put(evidence, 'door', _records_group(_rows(_nested(groups.get('door'), 'data', 'list'), _DOOR)))
    _put(evidence, 'compliance', _records_group(_rows(data_of('compliance'), _COMPLIANCE)))
    _put(evidence, 'weather', _facts(groups.get('weather')))
    _put(evidence, 'environment', _environment(groups.get('environment')))
    _put(evidence, 'source_status', _statuses(groups))
    return evidence, str(overview.get('station_name') or '')


def load_source(scene: str, review_id: str, version: int, *, include_prediction: bool = False) -> dict:
    task = _task(scene)
    if not review_id or type(version) is not int or version < 1:
        raise ValueError('审核编号或版本无效')
    rows = _run(_query(task, 1, 0, review_id, version))
    if not rows:
        raise ValueError('审核不存在或已更新，请重新选择当前版本')
    row = rows[0]
    result = _metadata(row)
    try:
        sub = row['submission']
        if not row['event_id'] or sub['subject_id'] != row['subject_id'] or sub['event_id'] != row['event_id']:
            raise ValueError
        if row['status'] != 'archived':
            raise ValueError
        if scene == 'order':
            prediction = sub['decision']
            if prediction not in ('approve', 'reject'):
                raise ValueError
            pack = _order_pack(row)
            result['sop_id'] = pack['sop_id']
            evidence, station = _order_evidence(pack)
        else:
            prediction, = [f['value'] for section in sub['sections'] for f in section['fields']
                           if f.get('key') == 'data_impact']
            if prediction not in ('有数据影响', '无数据影响', '待确认'):
                raise ValueError
            package = _event_pack(row)
            evidence, station = _event_evidence(package)
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        raise ValueError('无法核实本轮预测或证据快照，不能用于评测') from None
    # 概况与时间窗只是背景；没有任何证据组留下事实的案例不能用于盲标。
    if set(evidence) <= {'overview', 'time_windows', 'source_status'}:
        raise ValueError('本轮证据脱敏后无可用事实')
    result['station'] = station
    return dict(result, evidence=evidence, **({'prediction': prediction} if include_prediction else {}))
