"""从现有上下文步骤与模型请求提取可核对的事实，不导出消息或记忆原文。"""
import json
import re

from app.services.context_trajectory import ContextTrajectoryStore
from app.services.model_trajectory import ModelTrajectoryStore
from app.services.jiangsu_review_evaluation_checks import digest

# context_compressor 对超长文本的截断标记（追加在序列化结果末尾）
_TRUNCATED = re.compile(r'\.\.\. \[已截断，原始长度: \d+ 字符\]\s*$')


def _results(request):
    """请求消息里每个 tool_result 的 (调用摘要, 原始 content)。兼容 Anthropic 块与 OpenAI 角色消息。"""
    for message in request.get('messages') or []:
        content = message.get('content')
        if message.get('role') == 'tool' and message.get('tool_call_id'):
            yield digest(message['tool_call_id']), content
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id'):
                    yield digest(block['tool_use_id']), block.get('content')


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(block.get('text', '') for block in value
                         if isinstance(block, dict) and isinstance(block.get('text'), str))
    return None


def _normalized(result):
    if not isinstance(result, dict):
        return result
    out = {k: v for k, v in result.items() if k not in ('note', 'tool_result_truncated')}
    metadata = out.get('metadata')
    if isinstance(metadata, dict) and isinstance(metadata.get('read_state'), dict):
        out['metadata'] = {**metadata, 'read_state': {
            k: v for k, v in metadata['read_state'].items()
            if k not in ('content', 'content_stripped_for_llm')}}
    return out


def _same_result(sent, stored):
    """发送给模型的结果与会话存储的是否同一份。

    适配器发送前只剥离 metadata.read_state.content（同一份正文已在 data.content 里），
    超长结果会被换成带 tool_result_truncated 的摘要或截断文本（... [已截断，原始长度: N 字符]）；
    其余字段逐项相等才算一致，截断单独标记。
    """
    if isinstance(sent, (str, list)):
        text = _text(sent)
        if text is None:
            return 'diff'
        if _TRUNCATED.search(text):
            return 'truncated'
        try:
            sent = json.loads(text)
        except ValueError:
            return 'diff'
    if isinstance(sent, dict) and sent.get('tool_result_truncated') is True:
        return 'truncated'
    return 'match' if isinstance(sent, dict) and _normalized(sent) == _normalized(stored) else 'diff'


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
    reads = {k:c for k,c in refs.items() if c['name'] == 'read_file'}
    seen, sent, memory, requests = {}, {}, set(), set()
    truncated = set()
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
                    state = _same_result(content, reads[ref]['result'])
                    seen[ref] = state != 'diff'
                    if state == 'truncated':
                        truncated.add(ref)
                    sent[ref] = _sent(model, ref)
    if linked != set(refs):
        return checks, {'status':'partial'}
    if not partial:
        checks['tool_result_at_send'] = _all([sent.get(k) for k in reads])
        checks['tool_result_matches_session'] = _all([seen.get(k) for k in reads])
    info.update(status='partial' if partial or not requests or None in checks.values() else 'available',
                run_ref=digest(run), request_count=len(requests), read_results=len(reads),
                observed_results=len(seen), changed_refs=sorted(k for k,v in seen.items() if not v),
                truncated_refs=sorted(truncated),
                missing_at_send=sorted(k for k,v in sent.items() if v is False),
                compactions=compactions, memory_layer_refs=sorted(memory),
                usage=dict(**usage, reported_requests=reported) if reported else None)
    return checks, info
