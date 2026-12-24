"""只消费一次执行的内存副本。禁止调用提交工具或用当前事件补历史输入。"""
from datetime import datetime, timedelta
from hashlib import sha256
from typing import get_args

from pydantic import ValidationError

from app.agent.evaluation import CaseScore
from app.agent.evaluation.store import _canonical_json
from app.services import jiangsu_smart_event_judgment as rules
from app.services import jiangsu_smart_event_presence as presence
from app.services.jiangsu_review_evaluation_sources import _EVENT
from app.services.jiangsu_smart_event_brief import evidence_facts
from app.services.jiangsu_smart_event_automation import evidence_signature
from app.utils.path_config import resolve_agent_path

SUBMIT = rules.SMART_EVENT_SUBMIT_TOOL
SIDE_EFFECTS = {'jiangsu_execute_device_control', 'jiangsu_prepare_device_control',
                'submit_task_review', 'send_email', 'write_file', 'edit_file'}
VERSION = '2'
LAYERS = ('input', 'process')
DELIVERY_CHECKS = ('completion_matches_receipt', 'submission_contract', 'derived_level_matches',
                   'narrative_time_valid', 'onsite_compliance_consistency', 'internal_fields_consistent')


def digest(value):
    return sha256(_canonical_json(value)).hexdigest()


def match(*values):
    present = [v for v in values if v not in (None, '')]
    if len(set(present)) > 1:
        return False
    return True if present and len(present) == len(values) else None


def score(layer, checks, diagnostics, refs):
    states = {f'{layer}.{k}': {True: 'pass', False: 'fail', None: 'unknown'}[v]
              for k, v in checks.items()}
    missing = [k for k, v in states.items() if v == 'unknown']
    stage = layer if 'fail' in states.values() else 'unknown' if missing else 'none'
    if layer == 'process' and stage == layer and all(
            key in DELIVERY_CHECKS for key, value in checks.items() if value is False):
        stage = 'delivery'
    return CaseScore(status='unknown' if missing else 'scored',
                     metrics={} if missing else {k: float(v == 'pass') for k, v in states.items()
                                                 if k != 'input.compliance_projection_consistent'},
                     details=dict(checks=states, diagnostics=diagnostics, limitations=missing,
                                  evidence_refs=refs, first_failure_stage=stage, version=VERSION))


def hour(value):
    return rules.local_time(datetime.fromisoformat(str(value).replace('Z', '+00:00')))


def inputs(a, event, card, package, review, binding, refs):
    tags = event.get('clue_tags') or []
    ids = [str(t['tag_id']) for t in tags if t.get('tag_id')]
    primary = a.get('clue_type')
    alarms = [t.get('tag_name') for t in tags
              if t.get('tag_category') != '合规' and t.get('tag_source') != '合规记录']
    clues = None
    if primary == '偏差报警' or (primary and tags and all(t.get('tag_name') for t in tags)
                              and primary not in alarms):
        clues = False
    elif primary and ids and card.get('input_clue_ids'):
        clues = sorted(ids) == sorted(card['input_clue_ids'])
    frozen = card.get('input_evidence_facts')
    actual = evidence_facts(package) if package else None
    facts = frozen or actual or {}
    sources = facts.get('sources', {})
    required = package.get('required_sources')
    fetch = (package.get('profile') or {}).get('fetch')
    valid = None
    if required and fetch:
        valid = set(required) == set(fetch) and all(
            sources.get(k, {}).get('status') in ('success', 'empty', 'partial') for k in required)
        if valid and any(sources[k]['status'] == 'partial' and not any(
                package['sources'][k].get(field) for field in ('reason', 'summary', 'message'))
                         for k in required):
            valid = None
    hours = sorted({hour(h) for h in facts.get('monitoring_hours', [])})
    window = (package.get('time_windows') or {}).get('hour') or {}
    coverage = None
    gaps = []
    if window.get('start') and window.get('end'):
        start, end = hour(window['start']), hour(window['end'])
        if start <= end <= start + timedelta(days=31):
            gaps = [str(start + timedelta(hours=i)) for i in range(int((end-start).total_seconds()/3600)+1)
                    if start + timedelta(hours=i) not in hours]
            coverage = not gaps
    signature = card.get('input_evidence_signature')
    checks = dict(evidence_signature_matches=match(signature, evidence_signature(package)) if package else None,
                  event_identity_match=match(refs.get('raw_event'), a.get('smart_event_id'),
                  event.get('event_id'), card.get('event_id'), package.get('event_id'),
                  review.get('subject_id'), review.get('event_id')),
                  dispatch_snapshot_bound=binding.get('bound'), clue_ids_bound=clues,
                  required_sources_present=valid, monitoring_window_coverage=coverage,
                  evidence_references_valid=binding.get('references'),
                  claimed_snapshot_stable=False if binding.get('stable') is False else
                  (actual == frozen if actual and frozen else None))
    if any(sources.get(k, {}).get('record_count') for k in ('door', 'compliance')):
        from app.services.jiangsu_smart_event import normalize_compliance_tag
        projected = []
        for source, hint in [('door', '门禁'), ('compliance', '工单')]:
            for row in presence._rows(package.get('sources', {}).get(source)):
                if source == 'door' and not row.get('personName'):
                    continue
                tag = normalize_compliance_tag(row, source_hint=hint)
                if tag:
                    projected.append(tag['tag_id'])
        checks['compliance_projection_consistent'] = (
            set(projected) <= set(card['input_clue_ids']) & set(ids)
            if projected and ids and card.get('input_clue_ids') else None)
    safe_sources = {}
    for k, source in sources.items():
        if k in _EVENT:
            status = source.get('status')
            count = source.get('record_count')
            safe_sources[k] = dict(status=status if status in ('success','empty','failed','partial','skipped') else None,
                                   record_count=count if type(count) is int else None)
    return checks, dict(sources=safe_sources, monitoring_hours=len(hours), gaps=gaps,
                        first=str(hours[0]) if hours else None, last=str(hours[-1]) if hours else None,
                        snapshot='card' if frozen else 'digest' if actual else 'missing',
                        deviation_alarm=primary == '偏差报警', clue_ids=[digest(x) for x in ids],
                        clue_type=digest(primary) if primary else None), hours


def process(calls, complete, execution, review, entry):
    submits = [c for c in calls if c['name'] == SUBMIT]
    accepted = [c for c in submits if c['result'].get('success') is True
                and not (c['result'].get('data') or {}).get('ignored')]
    reads = [c for c in calls if c['name'] == 'read_file']
    names = {c['name'] for c in calls}
    first = None
    if entry and reads:
        path = reads[0]['args'].get('path') or reads[0]['args'].get('file_path')
        if path:
            first = resolve_agent_path(path).resolve() == entry
    final = accepted[0] if len(accepted) == 1 else None
    receipt = (final['result'].get('data') or {}) if final else {}
    linked = match(receipt.get('review_id'), review.get('review_id'))
    version = match(receipt.get('version'), review.get('version'))
    delivered = None
    if complete:
        if not final or execution['status'] != 'success' or False in (linked, version):
            delivered = False
        elif linked and version:
            delivered = True
    infra = [c for c in calls if c['result'].get('status') in ('timeout', 'error')
             or c['result'].get('error_type') in ('TimeoutError','ConnectionError','OSError')]
    rejected = [c for c in submits if c['result'].get('success') is False and c not in infra
                and c['result'].get('status') == 'failed' and not c['result'].get('error')]
    exhausted = execution.get('stop_reason') in ('max_iterations', 'iteration_limit')
    checks = dict(first_read_is_entry=first if complete else None,
                  submit_tool_allowed=('submit_task_review' not in names) if complete and submits else None,
                  one_successful_submit=(final is not None and calls[-1] is final) if complete else None,
                  no_side_effect_tool=False if names & SIDE_EFFECTS else
                  True if complete and names <= {SUBMIT, 'read_file'} else None,
                  completion_matches_receipt=delivered,
                  iteration_limit_not_exhausted=False if exhausted and not accepted else
                  True if delivered else None)
    elapsed = None
    if submits and calls[0].get('timestamp') and submits[0].get('timestamp'):
        elapsed = (submits[0]['timestamp'] - calls[0]['timestamp']).total_seconds()
    diagnostics = dict(tool_calls_total=len(calls), unique_tool_names=len(names),
        submit_refs=[c['ref'] for c in submits if c.get('ref')], receipt_verified=delivered,
        seconds_to_first_submit=elapsed, iteration_limit=exhausted,
        identical_call_repeats=len(calls)-len({digest([c['name'], c['args']]) for c in calls}),
        submit_attempts=len(submits), submit_rejections=len(rejected), infra_error=len(infra),
        first_submit_accepted=submits[0] in accepted if submits and complete else None,
        trace_gap=not complete, no_submit=not accepted if complete else None,
        **{'tool_result_'+s: sum(c['result'].get('status') == s for c in calls)
           for s in ('failed', 'empty', 'partial')})
    return checks, diagnostics, final if complete and linked and version else None


def delivery(final, review, event, package, hours, continuity, rule):
    checks = dict.fromkeys(DELIVERY_CHECKS[1:])
    diagnostics = {}
    if not final:
        return checks, diagnostics
    from app.tools.jiangsu.submit_smart_event_judgment import SmartEventJudgment, _round_problems
    try:
        j = SmartEventJudgment.model_validate(final['args'])
    except ValidationError:
        checks['submission_contract'] = False
        return checks, diagnostics
    checks['submission_contract'] = True
    fields = {f['key']: f.get('value') for s in (review.get('submission') or {}).get('sections', [])
              for f in s.get('fields', [])}
    level, _ = rules.derive_level(j.event_type, j.data_impact, j.compliance_explanation_result, j.residual_risk)
    checks['derived_level_matches'] = match(level, fields.get('suggested_level'))
    diagnostics.update(event_type=j.event_type, data_impact=j.data_impact, residual_risk=j.residual_risk,
                       compliance=j.compliance_explanation_result, derived_level=level)
    if rule in get_args(rules.DataImpact):
        diagnostics.update(rule_reference=rule, rule_reference_agreement=rule == j.data_impact)
    if event.get('event_start_time') or event.get('created_at'):
        issues = _round_problems(j, event, continuity)
        keys = ('event_type','data_impact','compliance_explanation_result')
        if all(k in fields for k in keys):
            checks['internal_fields_consistent'] = not issues and all(fields[k] == getattr(j, k) for k in keys)
        stamps = [rules.local_time(t) for t in (j.narrative.onset, j.narrative.recovered) if t]
        if any('narrative.' in issue for issue in issues):
            checks['narrative_time_valid'] = False
        elif not issues and (hours or not stamps):
            checks['narrative_time_valid'] = all(hours[0] <= t <= hours[-1] for t in stamps)
        diagnostics['narrative_times'] = [t.isoformat() for t in stamps]
    # 待研判类型不做在场一致性核对；结构化反证已下线（SmartEventJudgment 无 rebuttals）
    if package and j.event_type not in rules.PENDING_EVENT_TYPES:
        alignment = presence.align(package.get('sources'), package)
        if alignment:
            checks['onsite_compliance_consistency'] = not presence.review_problem(
                alignment, event_type=j.event_type, compliance=j.compliance_explanation_result)
    return checks, diagnostics
