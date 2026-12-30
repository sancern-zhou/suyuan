"""只消费一次执行的内存副本。禁止调用提交工具或用当前事件补历史输入。"""
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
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
                'submit_task_review', 'send_email', 'write_file', 'edit_file',
                'run_agent_workflow', 'call_sub_agent'}
# v3：真实存储取数（session_messages.data / PG 任务卡与事件 / 认领快照）；v2 冻结集不可与 v3 配对。
# v5：加范围诊断（包外读取/遍历仓库）、在场拒绝改写类型、未核实不能解释、分发缺口（history.dispatch_gaps）。
VERSION = '5'
LAYERS = ('input', 'process')
# 定时任务执行器注入的迭代上限（backend/app/lifecycle/scheduled.py kwargs.setdefault）。
ITERATION_LIMIT = 120
# 本口径的适用起点（北京时间）。紧凑提交工具与证据包导读由 cba559d29（2026-12-12 20:53）引入，
# 首个经它受理的执行完成于 2026-12-13 00:40；此前成功交付走 submit_task_review、没有导读可读，
# 按现行契约评分只会得到假失败。
SUPPORTED_SINCE = datetime(2026, 12, 13)
# 小时监测数据在整点后通常滞后 1~2 小时发布；比这更晚的小时不算缺口。
MONITORING_LAG = timedelta(hours=2)
DELIVERY_CHECKS = ('completion_matches_receipt', 'submission_contract', 'derived_level_matches',
                   'narrative_time_valid', 'onsite_compliance_consistency', 'internal_fields_consistent')
# 明细核对项：展示在 checks 里，但不进指标（指标名在各 case 间必须一致），未知不使整层变 unknown。
# 交付五项在提交时被同一套代码强制，事后重算失败只可能是规则漂移或包变更，记 unknown 留诊断。
DETAIL_CHECKS = frozenset((
    'input.compliance_projection_consistent', 'process.submission_contract',
    'process.derived_level_matches', 'process.narrative_time_valid',
    'process.onsite_compliance_consistency', 'process.internal_fields_consistent'))
# 提交回执里在场规则的固定开场（presence.review_problem / 导读共用），用于识别「在场拒绝」。
ONSITE_REJECTION_MARK = '在场与工单对齐'
# 「不能解释」依据栏里的未核实措辞（12-30 口径明确它不算独立依据，这里只计数供人工复核，不判分）。
UNVERIFIED_NOTE_MARKS = ('未核实', '尚未核实', '待核实')
_REPO_WALK = re.compile(r'os\.walk\(|glob\.glob\(|scandir\(')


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
    missing = sorted(f'{layer}.{k}' for k, v in checks.items()
                     if v is None and f'{layer}.{k}' not in DETAIL_CHECKS)
    fails = [k for k, v in checks.items() if v is False]
    stage = layer if fails else 'unknown' if missing else 'none'
    if layer == 'process' and fails and all(k in DELIVERY_CHECKS for k in fails):
        stage = 'delivery'
    return CaseScore(status='unknown' if missing else 'scored',
                     metrics={} if missing else {k: float(v == 'pass') for k, v in states.items()
                                                 if k not in DETAIL_CHECKS},
                     details=dict(checks=states, diagnostics=diagnostics, limitations=missing,
                                  evidence_refs=refs, first_failure_stage=stage, version=VERSION))


def hour(value):
    return rules.local_time(datetime.fromisoformat(str(value).replace('Z', '+00:00')))


def _identity(*values):
    """事件标识各链路（执行、任务卡、证据包、审核记录）存在者必须一致；不足两项无从核对。"""
    present = [v for v in values if v not in (None, '')]
    if len(present) < 2:
        return None
    return len(set(present)) == 1


def _source_state(name, sources, package):
    status = (sources.get(name) or {}).get('status')
    if status in ('success', 'empty'):
        return True
    src = (package.get('sources') or {}).get(name) or {}
    if status in ('partial', 'skipped'):
        # 采集器按条件跳过（未定目标污染物、窗口内无动环告警）并有说明，是合法结果；无说明不算
        return True if any(src.get(f) for f in ('reason', 'summary', 'message')) else (
            None if status == 'partial' else False)
    return False


def _stable(stable, same):
    if stable is False:
        return False
    if same is not None:
        return same
    return True if stable is True else None


def _is_round_brief(path):
    parts = Path(path).parts
    return len(parts) >= 3 and parts[-3] == 'rounds' and len(parts[-1]) == 36 and parts[-1].endswith('.txt')


def inputs(a, event, card, package, review, binding, refs, *, collected_at=None, attach_day=None):
    """attach_day：线索挂靠所用的事件自然日（桶键的日期，ISO 文本）；见 history.observe。"""
    tags = [t for t in (event.get('clue_tags') or []) if isinstance(t, dict)]
    ids = [str(t['tag_id']) for t in tags if t.get('tag_id')]
    primary = a.get('clue_type')
    alarms = [t.get('tag_name') for t in tags
              if t.get('tag_category') != '合规' and t.get('tag_source') != '合规记录']
    card_ids = [str(x) for x in (card.get('input_clue_ids') or [])]
    hijack = bool(primary == '偏差报警' or (primary and tags and all(t.get('tag_name') for t in tags)
                                          and primary not in alarms))
    if hijack:
        clues = False
    elif primary and ids and card_ids:
        # 派发时给定的线索仍在事件上（之后新增的合规线索不回算为派发内容），且主线索是报警类标签
        clues = set(card_ids) <= set(ids) and primary in alarms
    else:
        clues = None
    frozen = card.get('input_evidence_facts')
    actual = evidence_facts(package) if package else None
    facts = frozen or actual or {}
    sources = facts.get('sources', {})
    required = package.get('required_sources')
    fetch = (package.get('profile') or {}).get('fetch')
    valid = None
    if required and fetch and set(required) == set(fetch):
        states = [_source_state(k, sources, package) for k in required]
        valid = False if False in states else None if None in states else True
    hours = sorted({hour(h) for h in facts.get('monitoring_hours', []) if h})
    window = (package.get('time_windows') or {}).get('hour') or {}
    coverage, coverage_note = None, None
    gaps, pending = [], []
    mon_status = (sources.get('monitoring') or {}).get('status')
    if window.get('start') and window.get('end') and mon_status:
        try:
            start, end = hour(window['start']), hour(window['end'])
        except ValueError:
            start = end = None
        if start is not None and start <= end <= start + timedelta(days=31):
            n = int((end - start).total_seconds() // 3600) + 1
            absent = [start + timedelta(hours=i) for i in range(n) if start + timedelta(hours=i) not in hours]
            cutoff = None
            if collected_at:
                try:
                    cutoff = hour(collected_at) - MONITORING_LAG
                except ValueError:
                    cutoff = None
            gaps = [g for g in absent if cutoff is None or g <= cutoff]
            pending = [g for g in absent if cutoff is not None and g > cutoff]
            if mon_status == 'empty':
                coverage_note = 'empty'  # 监测无数据：无法区分采集缺口与事实缺数
            elif mon_status in ('success', 'partial'):
                # 采集成功说明取到了平台现有数据；窗口内缺的小时多半是站点自身未上报（断数类
                # 事件本身就是缺数）。缺口只作诊断，不判失败；采到数据即覆盖成立。
                coverage = True if hours else None
            else:
                coverage_note = mon_status
    signature = card.get('input_evidence_signature')
    stable = binding.get('stable')
    same = actual == frozen if actual and frozen else None
    checks = dict(
        evidence_signature_matches=match(signature, evidence_signature(package)) if package else None,
        event_identity_match=_identity(refs.get('raw_event'), a.get('smart_event_id'), event.get('event_id'),
                                       card.get('event_id'), package.get('event_id'),
                                       review.get('subject_id'), review.get('event_id')),
        dispatch_snapshot_bound=match(a.get('evidence_package_id'), package.get('collected_at')) if package else None,
        clue_ids_bound=clues,
        required_sources_present=valid,
        monitoring_window_coverage=coverage,
        evidence_references_valid=binding.get('references'),
        claimed_snapshot_stable=_stable(stable, same),
    )
    projected = []
    if any(sources.get(k, {}).get('record_count') for k in ('door', 'compliance')) and (attach_day or event.get('event_start_time')):
        from app.services.jiangsu_smart_event import _compliance_day_window, normalize_compliance_tag
        from app.services.jiangsu_smart_event_app_orders import is_fault_order
        # 线索挂靠只查事件自然日；证据包对凌晨事件会向前多取 6 小时，那一段的记录不会被挂上。
        # 桶键给不出时退回事件开始日（派发快照里的摘要没有站点与标签时间，算不出桶键）。
        day = date.fromisoformat(attach_day or hour(event['event_start_time']).date().isoformat())
        day_start, day_end = map(presence.parse_time, _compliance_day_window(day))
        for source, hint in (('door', '门禁'), ('compliance', '工单')):
            for row in presence._rows(package.get('sources', {}).get(source)):
                # 与线索挂靠同一规则：APP 故障单只做同站同日关联，不挂合规线索标签
                if is_fault_order(row) or (source == 'door' and not row.get('personName')):
                    continue
                tag = normalize_compliance_tag(row, source_hint=hint)
                at = presence.parse_time((tag or {}).get('tag_start_time'))
                if tag and at is not None and day_start <= at <= day_end:
                    projected.append(tag['tag_id'])
    checks['compliance_projection_consistent'] = (
        set(projected) <= set(card_ids) & set(ids) if projected and card_ids and ids else None)
    safe_sources = {}
    for k, source in sources.items():
        if k in _EVENT:
            status = source.get('status')
            count = source.get('record_count')
            safe_sources[k] = dict(status=status if status in ('success', 'empty', 'failed', 'partial', 'skipped') else None,
                                   record_count=count if type(count) is int else None)
    return checks, dict(sources=safe_sources, monitoring_hours=len(hours), gaps=[str(g) for g in gaps],
                        pending_hours=[str(g) for g in pending], monitoring_status=mon_status,
                        coverage_note=coverage_note, first=str(hours[0]) if hours else None,
                        last=str(hours[-1]) if hours else None,
                        snapshot='card' if frozen else 'digest' if actual else 'missing',
                        deviation_alarm=hijack, clue_ids=[digest(x) for x in ids],
                        clue_type=digest(primary) if primary else None,
                        binding={k: binding.get(k) for k in ('references', 'stable', 'bound', 'error')
                                 if binding.get(k) is not None}), hours


def _union_length(ranges):
    """行区间并集的行数；回执里的 line_range 是 1 起始的闭区间。"""
    total, end = 0, None
    for start, stop in sorted(ranges):
        if end is None or start > end:
            total += stop - start + 1
            end = stop
        elif stop > end:
            total += stop - end
            end = stop
    return total


def _read_diagnostics(calls):
    """跨工具、跨文件跟踪读取。重复本身不判错，未变化回执单列。

    页键（路径、offset、limit）只认得出原参数重读。模型换窗口重读同一文件时页键不重复，
    所以另按路径计重读次数，并按回执的实际可见行区间统计重复交付的行。
    """
    seen, seen_paths, ranges, reads = set(), set(), defaultdict(list), Counter()
    repeats = unchanged = streak = longest = rereads = streak_path = longest_path = 0
    for call in calls:
        if call['name'] != 'read_file':
            streak = streak_path = 0
            continue
        args = call['args']
        path = args.get('path') or args.get('file_path')
        if not path:
            streak = streak_path = 0
            continue
        data = call['result'].get('data')
        stub = isinstance(data, dict) and data.get('file_unchanged') is True
        unchanged += int(stub)
        page = digest([path, args.get('offset') or 0, args.get('limit')])
        repeats += int(page in seen)
        streak = streak + 1 if page in seen or stub else 0
        longest = max(longest, streak)
        seen.add(page)
        rereads += int(path in seen_paths)
        streak_path = streak_path + 1 if path in seen_paths else 0
        longest_path = max(longest_path, streak_path)
        seen_paths.add(path)
        reads[path] += 1
        span = (data.get('visible_line_range') or data.get('line_range')) if isinstance(data, dict) and not stub else None
        if (isinstance(span, list) and len(span) == 2 and all(type(x) is int for x in span)
                and 0 < span[0] <= span[1]):
            ranges[path].append(tuple(span))
    delivered = sum(b - a + 1 for spans in ranges.values() for a, b in spans)
    unique = sum(map(_union_length, ranges.values()))
    return dict(distinct_read_pages=len(seen), repeated_read_pages=repeats,
                unchanged_read_results=unchanged, longest_repeat_streak=longest,
                distinct_read_paths=len(seen_paths), repeated_read_paths=rereads,
                longest_reread_streak=longest_path, max_reads_single_path=max(reads.values(), default=0),
                read_lines_delivered=delivered, read_lines_unique=unique, read_lines_redundant=delivered - unique)


def _scope_roots(entry):
    """后台研判任务的正当读取范围：证据包目录、jiangsu_smart_events（含 rounds/dispatches）与项目技能目录。

    范围外的读取/遍历只计数留诊断（12-29 评测发现 20/33 次执行在翻仓库找规则），不判分、不限制。
    """
    roots: list[Path] = []
    try:
        if entry is not None:
            package = Path(entry).resolve().parent
            roots.append(package)
            roots.extend(ancestor for ancestor in package.parents if ancestor.name == 'jiangsu_smart_events')
    except (OSError, ValueError):
        pass
    try:
        roots.append(resolve_agent_path('projects/jiangsu-ops/skills').resolve())
    except (ValueError, OSError):
        pass
    return roots


def _scope_diagnostics(calls, entry):
    """统计落在证据包/事件目录/技能文档之外的读取与遍历仓库的 python 调用（12-30 口径）。"""
    roots = _scope_roots(entry)

    def in_scope(path_text):
        try:
            resolved = resolve_agent_path(str(path_text)).resolve()
        except (ValueError, OSError):
            return False
        return any(resolved == root or root in resolved.parents for root in roots)

    out_reads, out_paths = 0, []
    walks, source_reads, walk_samples = 0, 0, []
    for call in calls:
        if call['name'] in ('read_file', 'read_data'):
            path = call['args'].get('path') or call['args'].get('file_path')
            if not path or in_scope(path):
                continue
            out_reads += 1
            text = str(path).replace('\\', '/')
            if len(out_paths) < 6 and text not in out_paths:
                out_paths.append(text[:160])
        elif call['name'] == 'execute_python':
            code = str(call['args'].get('code') or call['args'].get('input') or '')
            normalized = code.replace('\\', '/')
            if _REPO_WALK.search(code):
                walks += 1
                if len(walk_samples) < 2:
                    walk_samples.append(' '.join(normalized.split())[:160])
            if 'backend/app' in normalized or ('.py' in normalized and 'open(' in normalized):
                source_reads += 1
    return dict(out_of_scope_reads=out_reads, out_of_scope_read_samples=out_paths,
                python_repo_walks=walks, python_repo_walk_samples=walk_samples,
                python_source_reads=source_reads)


def process(calls, complete, execution, review, entry, *, iteration_limit=ITERATION_LIMIT):
    submits = [c for c in calls if c['name'] == SUBMIT]
    accepted = [c for c in submits if c['result'].get('success') is True]
    reads = [c for c in calls if c['name'] == 'read_file']
    names = {c['name'] for c in calls}
    first = first_kind = None
    if complete and entry and reads:
        path = reads[0]['args'].get('path') or reads[0]['args'].get('file_path')
        try:
            resolved = resolve_agent_path(path).resolve() if path else None
        except ValueError:
            resolved = None
        if resolved is not None:
            first = resolved == entry
            first_kind = 'entry' if first else 'round_brief' if _is_round_brief(resolved) else 'other'
    final = accepted[0] if len(accepted) == 1 else None
    receipt = (final['result'].get('data') or {}) if final else {}
    linked = match(receipt.get('review_id'), review.get('review_id'))
    version = match(receipt.get('version'), review.get('submitted_version', review.get('version')))
    delivered = None
    if complete:
        if not final or execution['status'] != 'success' or False in (linked, version):
            delivered = False
        elif linked and version:
            delivered = True
    infra = [c for c in calls if c['result'].get('status') in ('timeout', 'error')
             or c['result'].get('error_type') in ('TimeoutError', 'ConnectionError', 'OSError')]
    rejected = [c for c in submits if c['result'].get('success') is False
                and c['result'].get('status') == 'failed' and c not in infra]
    onsite_rejections = [c for c in rejected
                         if ONSITE_REJECTION_MARK in str(c['result'].get('summary') or '')]
    first_type = str(submits[0]['args'].get('event_type') or '') if submits else ''
    final_type = str(final['args'].get('event_type') or '') if final else ''
    peak = max((c['iteration'] for c in calls if type(c.get('iteration')) is int), default=None)
    exhausted = peak is not None and peak >= iteration_limit
    checks = dict(
        first_read_is_entry=first if complete else None,
        submit_tool_allowed=('submit_task_review' not in names) if complete else None,
        one_successful_submit=(final is not None and calls[-1] is final) if complete else None,
        no_side_effect_tool=(not (names & SIDE_EFFECTS)) if complete else None,
        completion_matches_receipt=delivered,
        iteration_limit_not_exhausted=(False if exhausted and not accepted else True) if complete else None,
    )
    elapsed = None
    if submits and calls[0].get('timestamp') and submits[0].get('timestamp'):
        elapsed = (submits[0]['timestamp'] - calls[0]['timestamp']).total_seconds()
    diagnostics = dict(
        **_read_diagnostics(calls),
        read_only_no_submit=names == {'read_file'} if complete else None,
        tool_calls_total=len(calls), unique_tool_names=len(names), tool_names=sorted(names),
        calls_by_tool=dict(sorted(Counter(c['name'] for c in calls).items())),
        submit_refs=[c['ref'] for c in submits if c.get('ref')], receipt_verified=delivered,
        seconds_to_first_submit=elapsed, iteration_peak=peak, iteration_limit=iteration_limit,
        iteration_limit_exhausted=exhausted, first_read_kind=first_kind,
        submit_with_ignored_fields=sum(1 for c in accepted if (c['result'].get('data') or {}).get('ignored')),
        identical_call_repeats=len(calls) - len({digest([c['name'], c['args']]) for c in calls}),
        submit_attempts=len(submits), submit_rejections=len(rejected), infra_error=len(infra),
        onsite_rejections=len(onsite_rejections),
        type_rewritten_after_onsite_rejection=bool(onsite_rejections and first_type and final_type
                                                   and first_type != final_type),
        first_submit_accepted=submits[0] in accepted if submits and complete else None,
        **_scope_diagnostics(calls, entry),
        trace_gap=not complete, no_submit=not accepted if complete else None,
        **{'tool_result_' + s: sum(c['result'].get('status') == s for c in calls if c['name'] != SUBMIT)
           for s in ('failed', 'empty', 'partial')})
    return checks, diagnostics, final if complete and linked and version else None


def _time_in_window(stamps, hours, event, package):
    if not stamps:
        return True
    if not hours:
        return None
    end = hours[-1]
    # 断数首小时可能恰好是最后一条监测记录的下一小时。仅认当轮结构化报警。
    outage = {'断数报警', '站点级断数', '多仪器断数', '单仪器断数', '供电断数'}
    tags = {t.get('tag_name') for t in event.get('clue_tags') or [] if isinstance(t, dict)
            and t.get('tag_category') != '合规' and t.get('tag_source') != '合规记录'}
    if event.get('primary_clue_tag') in outage or tags & outage:
        window = (package.get('time_windows') or {}).get('event') or {}
        last = window.get('end') or event.get('event_end_time') or event.get('event_start_time')
        if last:
            end = max(end, hour(last).replace(minute=0, second=0, microsecond=0))
    return all(hours[0] <= t <= end for t in stamps)


def delivery(final, review, event, package, hours, continuity, rule):
    checks = dict.fromkeys(DELIVERY_CHECKS[1:])
    diagnostics = {}
    if not final:
        return checks, diagnostics
    from app.tools.jiangsu.submit_smart_event_judgment import (
        SmartEventJudgment, _round_problems, normalize_narrative_times)
    try:
        j = SmartEventJudgment.model_validate(final['args'])
    except ValidationError as exc:
        # 提交已被受理即当时通过校验；按现行模型校验失败只能是契约漂移，记 unknown 留诊断
        diagnostics['contract_drift'] = [
            '.'.join(str(part) for part in item['loc']) + ':' + item['type'] for item in exc.errors()][:6]
        return checks, diagnostics
    checks['submission_contract'] = True
    # 非整点的脉络时刻受理时由代码取整到小时，事后核对用同一条规则
    j, _ = normalize_narrative_times(j)
    fields = {f['key']: f.get('value') for s in (review.get('submission') or {}).get('sections', [])
              for f in s.get('fields', [])}
    level, _ = rules.derive_level(j.event_type, j.data_impact, j.compliance_explanation_result, j.residual_risk)
    stored = fields.get('suggested_level')
    if stored is None:
        checks['derived_level_matches'] = None
    elif stored == level:
        checks['derived_level_matches'] = True
    else:
        diagnostics['level_drift'] = dict(stored=stored, recomputed=level)
    diagnostics.update(event_type=j.event_type, data_impact=j.data_impact, residual_risk=j.residual_risk,
                       compliance=j.compliance_explanation_result, derived_level=level)
    if (j.compliance_explanation_result == '不能解释'
            and any(mark in (j.onsite_om_note or '') for mark in UNVERIFIED_NOTE_MARKS)):
        # 「不能解释」的依据栏只写了「尚未核实」类措辞：12-30 口径下这不算独立依据，计数留人工复核。
        diagnostics['cannot_explain_unverified_note'] = True
    if rule in get_args(rules.DataImpact):
        diagnostics.update(rule_reference=rule, rule_reference_agreement=rule == j.data_impact)
    if event.get('event_start_time') or event.get('created_at'):
        issues = _round_problems(j, event, continuity)
        keys = ('event_type', 'data_impact', 'compliance_explanation_result')
        if all(k in fields for k in keys):
            if all(fields[k] == str(getattr(j, k)) for k in keys):
                checks['internal_fields_consistent'] = not issues
            else:
                diagnostics['fields_mismatch'] = [k for k in keys if fields[k] != str(getattr(j, k))]
        stamps = [rules.local_time(t) for t in (j.narrative.onset, j.narrative.recovered) if t]
        if any('narrative.' in issue for issue in issues):
            checks['narrative_time_valid'] = False
        elif not issues and (hours or not stamps):
            valid = _time_in_window(stamps, hours, event, package)
            # 跟踪边界由 _round_problems 统一校验。跨日恢复必须有对应小时，
            # 不能用断数起点的窗口扩展或两侧的监测记录证明恢复。
            recovered = j.narrative.recovered
            if recovered and rules.local_time(recovered).date() > hour(event.get('event_start_time') or event['created_at']).date():
                if rules.local_time(recovered) not in hours:
                    diagnostics['recovery_hour_missing'] = True
                    valid = False if _time_in_window(stamps[:-1], hours, event, package) is False else None
            checks['narrative_time_valid'] = valid
        diagnostics['narrative_times'] = [t.isoformat() for t in stamps]
    if package and j.event_type not in rules.PENDING_EVENT_TYPES:
        alignment = presence.align(package.get('sources'), package)
        if alignment:
            problem = presence.review_problem(alignment, event_type=j.event_type,
                                              compliance=j.compliance_explanation_result,
                                              note=j.onsite_om_note)
            # 受理时已通过提交复核；事后出现冲突只可能是规则或包已变，记 unknown 留诊断
            checks['onsite_compliance_consistency'] = True if problem is None else None
            if problem:
                diagnostics['onsite_conflict'] = True
    return checks, diagnostics
