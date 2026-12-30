"""管理员只读扫描。只返回脱敏判据，原始消息和包内容不进入评测存储。"""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from app.services import jiangsu_review_evaluation_checks as checks
from app.services.jiangsu_review_evaluation_context import context_quality
from app.services.jiangsu_review_evaluation_sources import _TASK
from app.services.jiangsu_smart_event_store import JiangsuEventPackages, encoded, read_dispatch, source_file_name
from app.utils.path_config import get_data_registry, resolve_agent_path

# scheduled_task_executions.completed_at 存的是不带时区的北京时间
_BEIJING = timezone(timedelta(hours=8))


def scan_window(since=None, until=None):
    """评分范围按执行完成时间取闭区间，返回北京时间（naive）的 ISO 文本。

    默认自本口径适用起点扫起：更早的执行走旧提交入口，按现行契约评分只会得到假失败。
    """
    bounds = []
    for label, value in (('开始时间', since), ('结束时间', until)):
        if value is None:
            bounds.append(None)
            continue
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError(f'{label}须为带时区的时间，例如 2026-12-26T00:00:00+08:00')
        bounds.append(value.astimezone(_BEIJING).replace(tzinfo=None))
    start, end = bounds
    start = start or checks.SUPPORTED_SINCE
    if start < checks.SUPPORTED_SINCE:
        raise ValueError(f'现行评测口径自 {checks.SUPPORTED_SINCE:%Y-%m-%d} 起适用，之前的执行走旧提交入口')
    if end is not None and end < start:
        raise ValueError('结束时间早于开始时间')
    return dict(since=start.isoformat(), until=None if end is None else end.isoformat())


async def dispatch_gaps(window):
    """窗口内新建事件的分发缺口：评测只扫已完成执行，照不到「建了事件但从没进研判」的触发盲区
    （2026-12-29 当日 4 个事件 0 张卡全是闸门判定，报告里完全不可见）。

    只做计数与闸门原因分列，随数据集冻结、进报告单列。事件编号保留原文便于值班排查——
    评测存储仅管理员可见，与判据材料的脱敏是两回事。judged=窗口内有已完成研判执行；
    card_unjudged=有卡但没有执行；no_card=连卡都没有，原因取 alarm_push_state 对其报警类
    线索的逐告警判定（repeat/maintenance/queued 等）。
    """
    from sqlalchemy import select
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB, SmartEventTaskDB
    from app.db.models.scheduled_task_execution_db import ScheduledTaskExecutionDB as E
    from app.db.sync_bridge import bridge_session, session_db_session

    start = datetime.fromisoformat(window['since'])
    end = datetime.fromisoformat(window['until']) if window.get('until') else None
    async with bridge_session() as db:
        conditions = [SmartEventDB.created_at >= start, SmartEventDB.event_id != '__automation__']
        if end:
            conditions.append(SmartEventDB.created_at <= end)
        events = {}
        for eid, data in (await db.execute(
                select(SmartEventDB.event_id, SmartEventDB.data).where(*conditions))).all():
            if isinstance(data, dict):
                events[eid] = data
        card_conditions = [SmartEventTaskDB.created_at >= start]
        if end:
            card_conditions.append(SmartEventTaskDB.created_at <= end)
        cards = defaultdict(list)
        for eid, status in (await db.execute(select(SmartEventTaskDB.event_id, SmartEventTaskDB.status)
                                             .where(*card_conditions))).all():
            if eid:
                cards[eid].append(status)
        state = await db.get(SmartEventStateDB, 'alarm_push_state')
    notices = (state.value or {}).get('alarm_notifications') if state and isinstance(state.value, dict) else None
    async with session_db_session() as db:
        conditions = [E.task_id == _TASK['event'], E.completed_at.is_not(None), E.completed_at >= start]
        if end:
            conditions.append(E.completed_at <= end)
        judged = {eid for (eid,) in (await db.execute(select(E.event_id).where(*conditions))).all() if eid}

    result = dict(events_created=len(events), judged=0, card_unjudged=0, no_card=0,
                  card_unjudged_by_status=Counter(), no_card_by_reason=Counter(),
                  card_unjudged_events=[], no_card_events=[])
    for eid, data in sorted(events.items()):
        if eid in judged:
            result['judged'] += 1
            continue
        statuses = sorted({str(status) for status in cards.get(eid, []) if status})
        if statuses:
            result['card_unjudged'] += 1
            for status in set(statuses):
                result['card_unjudged_by_status'][status] += 1
            if len(result['card_unjudged_events']) < 20:
                result['card_unjudged_events'].append(dict(event_id=eid, status='/'.join(statuses)))
            continue
        counts = Counter()
        for tag in data.get('clue_tags') or []:
            if not isinstance(tag, dict) or tag.get('tag_category') == '合规' or tag.get('tag_source') == '合规记录':
                continue
            entry = notices.get(str(tag.get('tag_id'))) if isinstance(notices, dict) else None
            reason = (entry.get('reason') or entry.get('status')) if isinstance(entry, dict) else None
            counts[reason or 'no_gate_entry'] += 1
        primary = counts.most_common(1)[0][0] if counts else 'unknown'
        result['no_card'] += 1
        result['no_card_by_reason'][primary] += 1
        if len(result['no_card_events']) < 20:
            result['no_card_events'].append(dict(event_id=eid, reasons=dict(counts)))
    result['card_unjudged_by_status'] = dict(result['card_unjudged_by_status'])
    result['no_card_by_reason'] = dict(result['no_card_by_reason'])
    return result


def _db_mode():
    from app.services.jiangsu_smart_event_db import smart_event_db_enabled
    return smart_event_db_enabled()


def package_for(root, event_id, attrs, payload, card):
    binding = {}
    ref = attrs.get('evidence_package_path')
    if not ref or not event_id:
        return {}, binding, None
    try:
        index = resolve_agent_path(ref).resolve()
        folder = root / 'events' / sha256(event_id.encode()).hexdigest()[:24]
        if (index.name != 'index.json' or index.parent.parent != folder
                or not index.parent.name.startswith('evidence-')
                or (payload.get('evidence_package_path') and
                    resolve_agent_path(payload['evidence_package_path']).resolve() != index)):
            return {}, {'bound': False, 'references': False, 'error': 'path'}, None
        package = json.loads(index.read_text(encoding='utf-8'))
        if not isinstance(package, dict) or package.get('event_id') != event_id:
            return {}, {'bound': False, 'references': False, 'error': 'identity'}, None
        for name, source in (package.get('sources') or {}).items():
            path = (index.parent / 'sources' / source_file_name(name)).resolve()
            if path.parent != index.parent / 'sources':
                return {}, {'references': False, 'error': 'source_path'}, None
            if path.exists():
                data = json.loads(path.read_text(encoding='utf-8'))
                if data.get('event_id') != event_id or data.get('source') != name:
                    return {}, {'references': False, 'error': 'source_identity'}, None
                source['data'] = data['data']
        guide = package.pop('digest', None)
        package.pop('persisted_path', None)
        fingerprint = sha256(encoded(package)).hexdigest()
        if index.parent.name != 'evidence-' + fingerprint:
            # 目录名是写盘时的包摘要；不一致说明包被改动或外置来源缺失
            return {}, {'stable': False, 'bound': False, 'references': False, 'error': 'digest'}, None
        binding.update(references=True, stable=True, digest=fingerprint)
        binding['bound'] = checks.match(attrs.get('evidence_package_id'), package.get('collected_at'))
        entry = None
        if guide:
            candidate = resolve_agent_path(guide[0]['path']).resolve()
            if candidate.parent == index.parent and candidate.name == 'digest-00-index.txt' and candidate.is_file():
                entry = candidate
        return package, binding, entry
    except FileNotFoundError:
        return {}, {'bound': False, 'references': False, 'error': 'missing'}, None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}, {'bound': False, 'references': False, 'error': 'json'}, None
    except ValueError:
        return {}, {'bound': False, 'references': False, 'error': 'path'}, None
    except (OSError, KeyError, IndexError, TypeError, AttributeError) as exc:
        # 结构假设不成立是评测器无法解析，不是被测失败
        return {}, {'bound': None, 'references': None, 'error': type(exc).__name__}, None


def trace(messages):
    """从 session_messages 的结构化 data 还原工具调用；content 列只是展示文本，不参与解析。"""
    calls = {}
    gap = False
    for message in messages:
        kind = message.get('msg_type')
        if kind not in ('tool_use', 'tool_result'):
            continue
        data = message.get('data')
        if not isinstance(data, dict):
            gap = True
            continue
        if kind == 'tool_use':
            key = data.get('tool_use_id')
            if not key or key in calls:
                gap = True
                continue
            calls[key] = dict(name=data.get('tool_name'), args=data.get('input') if isinstance(data.get('input'), dict) else {},
                              result={}, ref=checks.digest(key), timestamp=message.get('timestamp'),
                              iteration=data.get('iteration'))
            continue
        call = calls.get(data.get('tool_use_id'))
        if not call or call['result']:
            gap = True
            continue
        value = data.get('result')
        if not isinstance(value, dict) or not value:
            if call['name'] == checks.SUBMIT:
                gap = True
            value = {'status': 'error' if data.get('is_error') else 'opaque'}
        if call['name'] == checks.SUBMIT and type(value.get('success')) is not bool:
            gap = True
        call['result'] = value
    return list(calls.values()), bool(calls) and not gap and all(c['result'] for c in calls.values())


def feedback_for(review, card, outcomes, row):
    """只有明确指向本次任务卡的后续工单可进入后验反馈。"""
    signals = []
    if not review.get('version') or review.get('subject_id') != row['event_id']:
        return signals
    for item in review.get('operations') or [review.get('human_decision') or {}]:
        action = item.get('action')
        if action not in ('confirm', 'reject', 'archive') or not item.get('occurred_at'):
            continue
        signal = dict(action=action, at=datetime.fromisoformat(item['occurred_at']).isoformat(),
                      strength='acceptance' if action != 'reject' else 'rejection')
        if action == 'confirm' and 'data_impact' in item and item['data_impact'] != review.get('data_impact'):
            signal.update(strength='interval_revision', intervals=[
                dict(pollutant_ref=checks.digest(v.get('pollutant')),
                     start=datetime.fromisoformat(v['start']).isoformat() if v.get('start') else None,
                     end=datetime.fromisoformat(v['end']).isoformat() if v.get('end') else None)
                for v in item['data_impact'] or []])
        signals.append(signal)
    if card.get('execution_id') == row['execution_id'] and card.get('event_id') == row['event_id']:
        for item in outcomes:
            stamp = datetime.fromisoformat(item['submitted_at'])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone(timedelta(hours=8)))
            if row.get('completed_at') and checks.hour(stamp) > checks.hour(row['completed_at']):
                signals.append(dict(action='order_completed', at=stamp.isoformat(), strength='outcome',
                                    order_ref=checks.digest(item['work_order_code'])))
    return signals


def station_day_signals(event, row, review):
    """同站同日仅是弱关联。只在事后反馈中保留引用，排除已知或未核实的结果。"""
    if (not event or event.get("event_id") != row.get("event_id") or not review.get("version")
            or review.get("subject_id") != row["event_id"] or not row.get("completed_at")):
        return []
    from app.services.jiangsu_smart_event_automation import parse_time
    completed = parse_time(row["completed_at"])
    signals = []
    for code, link in (event.get("app_fault_orders") or {}).items():
        created = parse_time(link.get("createTime"))
        if (link.get("match") not in {"station_day", "station_day_device", "device_unknown"} or link.get("orderStatus") == "Invalid"
                or not completed or not created or created <= completed):
            continue
        signal = dict(action="fault_order_created", strength="station_day",
                      at=created.isoformat(), order_ref=checks.digest(code))
        if link.get("forms") and not link.get("error"):
            # 对外评测包不输出人名、自由文本、工单编号。原始处理说明在事件详情按单核对。
            signal.update(form_count=len(link["forms"]), form_ref=checks.digest(link["forms"]))
        signals.append(signal)
    return signals


def _submitted(review):
    """审核记录 version 会随人工确认/退回 +1；按提交时的版本核对回执，身份不随反馈变化。"""
    if not review:
        return {}
    version = review.get('version')
    operations = [op for op in (review.get('operations') or []) if isinstance(op, dict)]
    if type(version) is int and version > len(operations):
        return {**review, 'submitted_version': version - len(operations)}
    return review


def observe(row, cards, reviews, messages, root, outcomes=(), *, claim=None, event=None):
    execution = row['data']
    attrs = execution.get('event_attributes') or {}
    token = attrs.get('smart_event_dispatch_token')
    card = cards.get((attrs.get('smart_event_task_id'), token), {}) if token else {}
    snapshot = None
    if (claim and claim.execution_id == row['execution_id']
            and (claim.event_snapshot or {}).get('event_id') == row['event_id']):
        snapshot = claim.event_snapshot
    payload = (snapshot or {}).get('payload') or {}
    dispatched = payload.get('smart_event') if isinstance(payload.get('smart_event'), dict) else None
    source = 'claim' if dispatched else 'missing'
    if attrs.get('dispatch_snapshot_sha256'):
        try:
            archive = read_dispatch(root, row['event_id'], attrs)
        except FileNotFoundError:
            source = 'claim' if dispatched else 'archive_missing'
        else:
            card = {**card, **archive['card']}
            payload = archive['payload']
            dispatched = payload['smart_event']
            source = 'archive'
    # 事件表的新线索只用于提示存在后续版本，不能代表派发时的输入。
    event_ctx = dispatched or {}
    review = _submitted(reviews[0] if len(reviews) == 1 else {})
    event_id = row['event_id']
    package, binding, entry = package_for(root, event_id, attrs, payload, card)
    calls, complete = trace(messages)
    refs = {k: checks.digest(v) for k, v in dict(event=event_id, execution=row['execution_id'],
            session=row['session_id'], dispatch=token, review=review.get('review_id'),
            task=attrs.get('smart_event_task_id'), signature=card.get('input_evidence_signature')).items() if v}
    refs.update(version=review.get('submitted_version', review.get('version')), package=binding.get('digest'))
    if row.get('completed_at'):
        refs['completed_at'] = row['completed_at'].isoformat()
    # 线索挂靠按桶的自然日查记录。桶键锚定最早报警、不随合并变化，当前事件的键即派发时的键。
    from app.services.jiangsu_smart_event import _bucket_key
    bucket = _bucket_key(event) if event else None
    inp, facts, hours = checks.inputs(attrs, event_ctx, card, package, review, binding, {'raw_event': event_id},
                                      collected_at=package.get('collected_at'),
                                      attach_day=bucket[1] if bucket else None)
    context_checks, context = context_quality(row['session_id'], calls)
    inp.update(context_checks)
    facts.update(context=context, event_source=source, current_event_available=bool(event),
                 card_bound=bool(card), entry_found=entry is not None)
    proc, diagnostic, final = checks.process(calls, complete, {**execution, 'status': row['status']}, review, entry)
    diagnostic['execution_status'] = row['status'] if row['status'] in (
        'success', 'failed', 'timeout', 'cancelled', 'partial') else 'unknown'
    if type(row.get('duration_seconds')) in (int, float) and row['duration_seconds'] >= 0:
        diagnostic['duration_seconds'] = row['duration_seconds']
    diagnostic['usage'] = context.get('usage')
    delivery, output = checks.delivery(final, review, event_ctx, package, hours,
                                       payload.get('continuity_context'), event_ctx.get('system_data_impact'))
    proc.update(delivery)
    diagnostic['delivery'] = output
    feedback = feedback_for(review, card, outcomes, row)
    feedback.extend(station_day_signals(event, row, review))
    return dict(id=checks.digest([refs.get('review'), refs['version']] if refs.get('review') and refs['version']
                                 else ['execution', row['execution_id']]), refs=refs, feedback=feedback,
                observations=dict(input=[inp, facts], process=[proc, diagnostic]))


async def _page(after, limit, window):
    from sqlalchemy import select
    from app.db.models.scheduled_task_execution_db import ScheduledTaskExecutionDB as E
    from app.db.models.jiangsu_task_review_db import TaskReviewDB as R
    from app.db.models_session import SessionMessageDB as M
    from app.db.sync_bridge import bridge_session, session_db_session

    task = _TASK['event']
    conditions = [E.task_id == task, E.completed_at.is_not(None), E.execution_id > after,
                  E.completed_at >= datetime.fromisoformat(window['since'])]
    if window.get('until'):
        conditions.append(E.completed_at <= datetime.fromisoformat(window['until']))
    stmt = select(E.execution_id, E.event_id, E.session_id, E.status, E.data, E.completed_at,
                  E.duration_seconds).where(*conditions)
    async with session_db_session() as db:
        rows = [dict(r) for r in (await db.execute(stmt.order_by(E.execution_id).limit(limit))).mappings()]
        if not rows:
            return [], {}, {}, {}, {}
        sessions = [r['session_id'] for r in rows if r['session_id']]
        messages = defaultdict(list)
        from sqlalchemy import func
        unique = select(E.session_id).where(E.session_id.in_(sessions)).group_by(E.session_id).having(func.count() == 1)
        query = select(M.session_id, M.msg_type, M.content, M.data, M.timestamp).where(M.session_id.in_(unique)).order_by(
            M.session_id, M.sequence_number, M.id)
        for m in (await db.execute(query)).mappings():
            messages[m['session_id']].append(dict(m))
    reviews = defaultdict(list)
    cards, events = {}, {}
    async with bridge_session() as db:
        query = select(R.review_id, R.version, R.execution_id, R.event_id, R.subject_id, R.submission,
                       R.operations, R.human_decision, R.history, R.data_impact).where(
            R.task_id == task, R.event_id.in_([r['event_id'] for r in rows]))
        for review in (await db.execute(query)).mappings():
            for version in [dict(review), *(review['history'] or [])]:
                reviews[version.get('execution_id')].append(version)
        if _db_mode():
            from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventTaskDB
            event_ids = sorted({r['event_id'] for r in rows if r['event_id']})
            task_q = select(SmartEventTaskDB.data).where(SmartEventTaskDB.event_id.in_(event_ids))
            for (data,) in (await db.execute(task_q)).all():
                card = dict(data) if isinstance(data, dict) else {}
                cards[(card.get('task_id'), card.get('dispatch_token'))] = card
            event_q = select(SmartEventDB.event_id, SmartEventDB.data).where(SmartEventDB.event_id.in_(event_ids))
            for event_id, data in (await db.execute(event_q)).all():
                if isinstance(data, dict):
                    events[event_id] = dict(data)
    return rows, reviews, messages, cards, events


def history(window=None):
    """扫已完成执行生成评测案例。window 取 scan_window 的结果；缺省即本口径适用起点以来的全部。"""
    from app.db.sync_bridge import run_db
    from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage
    root = (get_data_registry() / 'jiangsu_smart_events').resolve()
    db_mode = _db_mode()
    window = window or scan_window()
    file_cards = {}
    if not db_mode:
        manifest = JiangsuEventPackages(root / 'store.json').read_manifest()
        file_cards = {(c.get('task_id'), c.get('dispatch_token')): c
                      for c in manifest.get('tasks', []) if isinstance(c, dict)}
    claims = EventClaimStorage()
    after = ''
    while True:
        rows, reviews, messages, cards, events = run_db(_page(after, 25, window))
        if not rows:
            break
        if not db_mode:
            cards = file_cards
            try:
                for item in JiangsuEventPackages(root / 'store.json').load(
                        event_ids={r['event_id'] for r in rows if r['event_id']}).get('events', []):
                    if isinstance(item, dict) and item.get('event_id'):
                        events[item['event_id']] = item
            except (OSError, ValueError, KeyError, TypeError):
                pass
        outcomes = defaultdict(list)
        for card in cards.values():
            continuity = card.get('continuity') or {}
            item = continuity.get('feedback') or {}
            if (continuity.get('base_task_id') and item.get('source') == 'platform_sync'
                    and item.get('work_order_code') and item.get('submitted_at')):
                outcomes[card.get('event_id'), continuity['base_task_id']].append(item)
        for row in rows:
            after = row['execution_id']
            try:
                claim = claims.get(_TASK['event'], row['event_id']) if row['event_id'] else None
            except Exception:
                claim = None
            try:
                task = (row['data'].get('event_attributes') or {}).get('smart_event_task_id')
                yield observe(row, cards, reviews.get(after, []), messages.get(row['session_id'], []), root,
                              outcomes.get((row['event_id'], task), ()),
                              claim=claim, event=events.get(row['event_id']))
            except Exception as exc:
                yield dict(id=checks.digest(['execution', after]), refs={'execution': checks.digest(after)},
                           feedback=[], error=type(exc).__name__)
