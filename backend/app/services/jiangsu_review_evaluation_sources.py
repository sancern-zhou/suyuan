"""只读评测源：只取当前审核，证据必须来自同轮不可变引用。"""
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


# 仅投影结构化事实；不传递自由文本、任意字典键、人员信息或模型派生字段。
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
            groups = {k: pack[k] for k in pack if k in _ORDER}
        else:
            prediction, = [f['value'] for section in sub['sections'] for f in section['fields']
                           if f.get('key') == 'data_impact']
            if prediction not in ('有数据影响', '无数据影响', '待确认'):
                raise ValueError
            package = _event_pack(row)
            sources = package['sources']
            groups = {k: {'status': s.get('status'), 'data': s.get('data')}
                      for k, s in sources.items() if k in _EVENT and isinstance(s, dict)}
        evidence = {k: facts for k, group in groups.items() if (facts := _facts(group))}
        origin = sources if scene == 'event' else groups
        statuses = {k: v['status'] for k, v in origin.items() if k in groups and isinstance(v, dict)
                    and v.get('status') in ('success', 'empty', 'partial', 'failed', 'unavailable', 'skipped')}
        if statuses and evidence:
            evidence['source_status'] = statuses
        if scene == 'event' and evidence:
            windows = _facts(_windows) if (_windows := package.get('time_windows')) else None
            if windows:
                evidence['time_windows'] = windows
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        raise ValueError('无法核实本轮预测或证据快照，不能用于评测') from None
    if not evidence or set(evidence) == {'evidence_time_window'}:
        raise ValueError('本轮证据脱敏后无可用事实')
    return dict(result, evidence=evidence, **({'prediction': prediction} if include_prediction else {}))
