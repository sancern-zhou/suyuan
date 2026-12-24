"""从现有上下文步骤与模型请求提取可核对的事实，不导出消息或记忆原文。"""
import re

from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.services.jiangsu_review_evaluation_checks import digest


def _results(request):
    for message in request.get('messages') or []:
        content = message.get('content')
        if message.get('role') == 'tool' and message.get('tool_call_id'):
            yield digest(message['tool_call_id']), digest(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id'):
                    yield digest(block['tool_use_id']), digest(block.get('content'))


def _sent(model, ref):
    # 适配器只记录最后 64 个 ID。仅在完整记录能证明缺失时给出否定。
    attempts = model.get('provider_requests')
    if (not attempts or model.get('provider_request_missing') or model.get('provider_requests_truncated')
            or model.get('status') != 'completed'):
        return None
    last = attempts[-1]
    ids = last.get('recent_tool_result_ids') or []
    if ref in {digest(value) for value in ids}:
        return True
    return False if last.get('tool_result_count') == len(ids) else None


def _all(states):
    if False in states:
        return False
    return True if states and all(states) else None


def context_quality(session, calls, *, steps=None, models=None):
    checks = dict.fromkeys(('tool_result_at_send', 'tool_result_matches_session'))
    info = {'status':'unknown'}
    refs = {c['ref']:c for c in calls if c.get('ref')}
    if not session or not refs:
        return checks, info
    page = (steps or ContextTrajectoryStore()).read(session, limit=512, scan_limit=512)
    if page['has_more'] or page['unreadable_records']:
        return checks, {'status':'partial'}
    records = page['records']
    runs = {s.get('run_id') for s in records for e in s['events']
            if e.get('type') == 'tool_use' and e.get('tool_call_id')
            and digest(e['tool_call_id']) in refs}
    if len(runs) != 1 or None in runs:
        return checks, info
    run = runs.pop()
    models = models or ModelTrajectoryStore()
    reads = {k:c for k,c in refs.items() if c['name'] == 'read_file' and c.get('content_ref')}
    seen, sent, memory, requests = {}, {}, set(), set()
    usage = {'input_tokens':0, 'output_tokens':0}
    reported = compactions = 0
    partial = False
    linked = set()
    for step in records:
        if step.get('run_id') != run or step.get('session_id') != session:
            continue
        partial |= bool(step.get('dropped_events'))
        for event in step['events']:
            kind = event.get('type')
            if kind == 'tool_use' and event.get('tool_call_id'):
                linked.add(digest(event['tool_call_id']))
            if kind == 'compaction_finished':
                compactions += 1
            if kind == 'assembly':
                for layer in event.get('layers') or []:
                    fingerprint = layer.get('content_sha256')
                    if layer.get('name') == 'long_term_memory' and re.fullmatch('[0-9a-f]{64}', fingerprint or ''):
                        memory.add(fingerprint)
            if kind != 'model_call' or event.get('source') != 'main':
                continue
            key = event.get('request_id')
            if not key or key in requests:
                partial = True
                continue
            model = models.read_request(session, key)
            if not model or (model.get('session_id'), model.get('run_id'), model.get('context_step_id'),
                             model.get('source')) != (session, run, step['step_id'], 'main'):
                partial = True
                continue
            requests.add(key)
            tokens = (model.get('response') or {}).get('usage') or {}
            if all(type(tokens.get(k)) is int and tokens[k] >= 0 for k in usage):
                for k in usage:
                    usage[k] += tokens[k]
                reported += 1
            if model.get('status') != 'completed':
                continue
            for ref, content in _results(model.get('request') or {}):
                if ref in reads and ref not in seen:
                    seen[ref] = content == reads[ref]['content_ref']
                    sent[ref] = _sent(model, ref)
    if linked != set(refs):
        return checks, {'status':'partial'}
    if not partial:
        checks['tool_result_at_send'] = _all([sent.get(k) for k in reads])
        checks['tool_result_matches_session'] = _all([seen.get(k) for k in reads])
    info.update(status='partial' if partial or not requests or None in checks.values() else 'available',
                run_ref=digest(run), request_count=len(requests), read_results=len(reads),
                observed_results=len(seen), changed_refs=sorted(k for k,v in seen.items() if not v),
                missing_at_send=sorted(k for k,v in sent.items() if v is False),
                compactions=compactions, memory_layer_refs=sorted(memory),
                usage=dict(**usage, reported_requests=reported) if reported else None)
    return checks, info
