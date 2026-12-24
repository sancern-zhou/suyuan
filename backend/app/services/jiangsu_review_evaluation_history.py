"""管理员只读扫描。只返回脱敏判据，原始消息和包内容不进入评测存储。"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from app.services import jiangsu_review_evaluation_checks as checks
from app.services.jiangsu_review_evaluation_context import context_quality
from app.services.jiangsu_review_evaluation_sources import _TASK
from app.services.jiangsu_smart_event_store import JiangsuEventPackages, encoded, source_file_name
from app.utils.path_config import get_data_registry, resolve_agent_path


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
            return {}, {'bound': False}, None
        package = json.loads(index.read_text(encoding='utf-8'))
        if package.get('event_id') != event_id:
            return {}, {'bound': False, 'references': False}, None
        for name, source in package['sources'].items():
            path = (index.parent / 'sources' / source_file_name(name)).resolve()
            if path.parent != index.parent / 'sources':
                return {}, {'references': False}, None
            if path.exists():
                data = json.loads(path.read_text(encoding='utf-8'))
                if data.get('event_id') != event_id or data.get('source') != name:
                    return {}, {'references': False}, None
                source['data'] = data['data']
        guide = package.pop('digest', None)
        package.pop('persisted_path', None)
        fingerprint = sha256(encoded(package)).hexdigest()
        if index.parent.name != 'evidence-' + fingerprint:
            return {}, {'stable': False, 'bound': False}, None
        binding.update(references=True, stable=True, digest=fingerprint)
        if card and attrs.get('smart_event_dispatch_token'):
            binding['bound'] = checks.match(attrs.get('evidence_package_id'), package.get('collected_at'))
        entry = None
        if guide:
            candidate = resolve_agent_path(guide[0]['path']).resolve()
            if candidate.parent == index.parent and candidate.name == 'digest-00-index.txt' and candidate.is_file():
                entry = candidate
        return package, binding, entry
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {}, {'references': False}, None


def trace(messages):
    calls = {}
    gap = False
    for message in messages:
        blocks = message['content']
        if not isinstance(blocks, list):
            blocks = [blocks] if isinstance(blocks, dict) else []
        if message.get('msg_type') in ('tool_use','tool_result','action','observation') and not blocks:
            gap = True
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use':
                key = block.get('id')
                if not key or key in calls:
                    gap = True
                    continue
                calls[key] = dict(name=block.get('name'), args=block.get('input') or {}, result={},
                                  ref=checks.digest(key), timestamp=message.get('timestamp'))
            if block.get('type') == 'tool_result':
                call = calls.get(block.get('tool_use_id'))
                if not call or call['result']:
                    gap = True
                    continue
                value = block.get('content')
                call['content_ref'] = checks.digest(value)
                if isinstance(value, list) and value:
                    value = value[0].get('text')
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        value = None
                if not isinstance(value, dict) or not value:
                    if call['name'] == checks.SUBMIT:
                        gap = True
                    value = {'status': 'error' if block.get('is_error') else 'opaque'}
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


def observe(row, cards, reviews, messages, root, outcomes=()):
    execution = row['data']
    attrs = execution.get('event_attributes') or {}
    payload = (execution.get('event_snapshot') or {}).get('payload') or {}
    event = payload.get('smart_event') or {}
    token = attrs.get('smart_event_dispatch_token')
    card = cards.get((attrs.get('smart_event_task_id'), token), {}) if token else {}
    review = reviews[0] if len(reviews) == 1 else {}
    event_id = row['event_id']
    package, binding, entry = package_for(root, event_id, attrs, payload, card)
    calls, complete = trace(messages)
    refs = {k: checks.digest(v) for k, v in dict(event=event_id, execution=row['execution_id'],
            session=row['session_id'], dispatch=token, review=review.get('review_id'),
            task=attrs.get('smart_event_task_id'), signature=card.get('input_evidence_signature')).items() if v}
    refs.update(version=review.get('version'), package=binding.get('digest'))
    if row.get('completed_at'):
        refs['completed_at'] = row['completed_at'].isoformat()
    inp, facts, hours = checks.inputs(attrs, event, card, package, review, binding, {'raw_event':event_id})
    context_checks, context = context_quality(row['session_id'], calls)
    inp.update(context_checks)
    facts['context'] = context
    proc, diagnostic, final = checks.process(calls, complete, {**execution, 'status':row['status']}, review, entry)
    diagnostic['execution_status'] = row['status'] if row['status'] in (
        'success', 'failed', 'timeout', 'cancelled', 'partial') else 'unknown'
    if type(row.get('duration_seconds')) in (int, float) and row['duration_seconds'] >= 0:
        diagnostic['duration_seconds'] = row['duration_seconds']
    diagnostic['usage'] = context.get('usage')
    delivery, output = checks.delivery(final, review, event, package, hours, payload.get('continuity_context'),
                                       event.get('system_data_impact'))
    proc.update(delivery)
    diagnostic['delivery'] = output
    feedback = feedback_for(review, card, outcomes, row)
    return dict(id=checks.digest([refs.get('review'), refs['version']] if refs.get('review') and refs['version']
                                 else ['execution', row['execution_id']]), refs=refs, feedback=feedback,
                observations=dict(input=[inp, facts], process=[proc, diagnostic]))


async def _page(after, limit):
    from sqlalchemy import select
    from app.db.models.scheduled_task_execution_db import ScheduledTaskExecutionDB as E
    from app.db.models.jiangsu_task_review_db import TaskReviewDB as R
    from app.db.models_session import SessionMessageDB as M
    from app.db.sync_bridge import bridge_session, session_db_session

    task = _TASK['event']
    stmt = select(E.execution_id, E.event_id, E.session_id, E.status, E.data, E.completed_at,
                  E.duration_seconds).where(
        E.task_id == task, E.completed_at.is_not(None), E.execution_id > after)
    async with session_db_session() as db:
        rows = (await db.execute(stmt.order_by(E.execution_id).limit(limit))).mappings().all()
        if not rows:
            return [], {}, {}
        sessions = [r['session_id'] for r in rows if r['session_id']]
        messages = defaultdict(list)
        from sqlalchemy import func
        unique = select(E.session_id).where(E.session_id.in_(sessions)).group_by(E.session_id).having(func.count() == 1)
        query = select(M.session_id, M.msg_type, M.content, M.timestamp).where(M.session_id.in_(unique)).order_by(
            M.session_id, M.sequence_number, M.id)
        for m in (await db.execute(query)).mappings():
            messages[m['session_id']].append(m)
    reviews = defaultdict(list)
    async with bridge_session() as db:
        query = select(R.review_id, R.version, R.execution_id, R.event_id, R.subject_id, R.submission,
                       R.operations, R.human_decision, R.history, R.data_impact).where(
            R.task_id == task, R.event_id.in_([r['event_id'] for r in rows]))
        for review in (await db.execute(query)).mappings():
            for version in [review, *(review['history'] or [])]:
                reviews[version.get('execution_id')].append(version)
    return rows, reviews, messages


def history():
    from app.db.sync_bridge import run_db
    root = (get_data_registry() / 'jiangsu_smart_events').resolve()
    manifest = JiangsuEventPackages(root / 'store.json').read_manifest()
    cards = {(c.get('task_id'), c.get('dispatch_token')):c for c in manifest.get('tasks', [])}
    outcomes = defaultdict(list)
    for card in manifest.get('tasks', []):
        continuity = card.get('continuity') or {}
        item = continuity.get('feedback') or {}
        if (continuity.get('base_task_id') and item.get('source') == 'platform_sync'
                and item.get('work_order_code') and item.get('submitted_at')):
            outcomes[card.get('event_id'), continuity['base_task_id']].append(item)
    after = ''
    while True:
        rows, reviews, messages = run_db(_page(after, 25))
        if not rows:
            break
        for row in rows:
            after = row['execution_id']
            try:
                task = (row['data'].get('event_attributes') or {}).get('smart_event_task_id')
                yield observe(row, cards, reviews.get(after, []), messages.get(row['session_id'], []), root,
                              outcomes.get((row['event_id'], task), ()))
            except Exception as exc:
                yield dict(id=checks.digest(['execution', after]), refs={'execution':checks.digest(after)},
                           feedback=[], error=type(exc).__name__)
