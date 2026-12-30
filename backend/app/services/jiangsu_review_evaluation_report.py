"""江苏专项评测。离线重评分只从当前管理员的冻结集读取判据。"""
import asyncio
import statistics
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.agent.evaluation import CaseScore, EvaluationTarget, EvaluatorVersion, RunManifest, compare_runs, run_evaluation
from app.agent.evaluation.runner import read_case_scores
from app.services import jiangsu_review_evaluation_checks as checks

PROJECT = 'jiangsu-ops'
PURPOSE = 'jiangsu_smart_event_checks'
RUBRIC = 'event-review-1'


def scope(store):
    if store.project_id != PROJECT or not store.owner_id.strip():
        raise ValueError('评测范围无效')


def freeze(store, rows, window=None, dispatch_gaps=None):
    """冻结扫描结果。window 是 history.scan_window 给出的范围，随数据集保存，重评分时沿用；
    dispatch_gaps 是同一窗口的分发缺口（触发盲区），同样冻结以便离线重读。"""
    scope(store)
    unique = {}
    feedback = {}
    for row in rows:
        cid = row['id']
        case = {k: v for k, v in row.items() if k != 'feedback'}
        if cid in unique and unique[cid] != case:
            raise ValueError('研判版本关联不唯一')
        unique[cid] = case
        for signal in row.get('feedback', []):
            feedback[checks.digest([cid, signal])] = dict(case_id=cid, **signal)
    if not unique:
        raise ValueError('所选时间范围内没有已完成的历史执行，无法生成评测')
    cases = [unique[k] for k in sorted(unique)]
    snapshot = store.put('snapshot', dict(purpose=PURPOSE, version=checks.VERSION, digest=checks.digest(cases)))
    key = store.put('dataset', dict(purpose=PURPOSE, cases=cases, snapshot_id=snapshot, window=window,
                                    dispatch_gaps=dispatch_gaps))
    for signal in feedback.values():
        store.put('js_event_feedback', dict(dataset_id=key, **signal))
    return key


def dataset(store, key):
    scope(store)
    data = store.get('dataset', key)
    if data.get('purpose') != PURPOSE:
        raise ValueError('专项数据集不匹配')
    snap = store.get('snapshot', data['snapshot_id'])
    if snap != dict(purpose=PURPOSE, version=checks.VERSION, digest=checks.digest(data['cases'])):
        raise ValueError('冻结版本不匹配')
    return data


def summarize(records):
    counts = Counter(r['status'] for r in records.values())
    names = sorted({name for r in records.values() for name in r['details'].get('checks', {})})
    coverage = {}
    for name in names:
        states = Counter(r['details'].get('checks', {}).get(name) for r in records.values())
        n = states['pass'] + states['fail']
        coverage[name] = dict(passed=states['pass'], fail=states['fail'], unknown=states['unknown'],
                              unobserved=states[None], denominator=n, coverage=n/len(records))

    def has_fail(record):
        # 整层记 unknown 的案例里也有确定失败（其余检查项缺埋点或缺派发快照），只看 counts 会漏掉
        return any(state == 'fail' and name not in checks.DETAIL_CHECKS
                   for name, state in record['details'].get('checks', {}).items())

    return dict(counts={s:counts[s] for s in ('scored','unknown','unsupported','failed')},
                coverage=counts['scored']/len(records), checks=coverage,
                definite_fail=sum(map(has_fail, records.values())),
                all_pass=sum(r['status'] == 'scored' and not has_fail(r) for r in records.values()))


def feedback_summary(store, key, cases):
    by_id = {c['id']:c['refs'].get('event') for c in cases}
    covered = set()
    strengths = {}
    refs = []
    for ref in store.list_ids('js_event_feedback'):
        signal = store.get('js_event_feedback', ref)
        if signal['dataset_id'] == key and signal['case_id'] in by_id:
            refs.append(ref)
            covered.add(signal['case_id'])
            strengths.setdefault(signal['strength'], set()).add(signal['case_id'])
    return dict(snapshot_id=store.put('js_event_signals', {'refs':refs}),
                versions=len(covered), denominator=len(cases), coverage=len(covered)/len(cases),
                events=len({by_id[k] for k in covered if by_id[k]}),
                by_strength={k:len(v) for k,v in strengths.items()})


def run(store, key, baseline=None):
    data = dataset(store, key)
    cases = data['cases']
    snapshot = data['snapshot_id']
    prior = report(store, baseline) if baseline else None
    if prior and prior['dataset_id'] != key:
        raise ValueError('只能配对同一冻结集')
    layers = {}
    for layer in checks.LAYERS:
        manifest = RunManifest(EvaluationTarget('task_result', snapshot),
                               EvaluatorVersion(PURPOSE, checks.VERSION), layer,
                               dict(schema=checks.VERSION, source='historical', historical_build='unknown'))

        def execute(case, snap):
            return case.get('observations', {}).get(layer)

        def evaluate(case, observation):
            if case.get('error'):
                return CaseScore(status='failed', details={'error_type':case['error'], 'stage':'projection'})
            return checks.score(layer, *observation, case['refs'])

        rid = asyncio.run(run_evaluation(store, key, snapshot, execute, evaluate, manifest=manifest,
                                         continue_on_case_error=True))
        records = read_case_scores(store, store.get('run', rid), {c['id'] for c in cases})
        layers[layer] = dict(run_id=rid, **summarize(records))
        if prior:
            diff = compare_runs(store, prior['layers'][layer]['run_id'], rid)
            layers[layer]['comparison'] = asdict(diff)
    events = {c['refs']['event'] for c in cases if c['refs'].get('event')}
    processes = [c['observations']['process'][1] for c in cases if 'observations' in c]
    deliveries = [p.get('delivery') or {} for p in processes]
    observed = [p for p in processes if p.get('read_only_no_submit') is not None]
    # 事件快照来源（认领 claim / 派发存档 archive / 缺失 missing、archive_missing）决定输入层能否评分，单列。
    sources = Counter((c['observations']['input'][1].get('event_source') or 'unobserved')
                      for c in cases if 'observations' in c)

    def reread_share(group):
        # 重读已读路径的调用占带路径读取的比例；页键认不出换窗口重读，按路径计才不失真。
        values = [p['repeated_read_paths'] / (p['repeated_read_paths'] + p['distinct_read_paths'])
                  for p in group if p.get('distinct_read_paths')]
        return statistics.median(values) if values else None

    # v5 触发与取证盲区（12-29 评测发现）：翻仓库/包外读取只计数不判分；分发缺口随数据集冻结。
    scope = dict(out_of_scope_reads=sum(p.get('out_of_scope_reads', 0) for p in processes),
                 cases_with_out_of_scope_reads=sum(bool(p.get('out_of_scope_reads')) for p in processes),
                 python_repo_walks=sum(p.get('python_repo_walks', 0) for p in processes),
                 cases_with_repo_walk=sum(bool(p.get('python_repo_walks')) for p in processes),
                 python_source_reads=sum(p.get('python_source_reads', 0) for p in processes),
                 onsite_rejections=sum(p.get('onsite_rejections', 0) for p in processes),
                 type_rewritten_after_onsite_rejection=sum(bool(p.get('type_rewritten_after_onsite_rejection'))
                                                           for p in processes),
                 cannot_explain_unverified=sum(bool(d.get('cannot_explain_unverified_note')) for d in deliveries))

    return store.put('js_event_report', dict(dataset_id=key, version=checks.VERSION, layers=layers,
        read_diagnostics=dict(complete_traces=len(observed),
                              read_only_no_submit=sum(p['read_only_no_submit'] for p in observed),
                              repeated_pages_no_submit=sum(bool(p['repeated_read_pages'] and p['no_submit'])
                                                           for p in observed),
                              # 早于路径级字段的冻结集没有这两个值，记 None。
                              repeated_paths_no_submit=sum(bool(p.get('repeated_read_paths') and p['no_submit'])
                                                           for p in observed),
                              reread_share_median=reread_share(observed),
                              reread_share_submitted_median=reread_share([p for p in observed if not p['no_submit']]),
                              reread_share_no_submit_median=reread_share([p for p in observed if p['no_submit']]),
                              unchanged_results=sum(p['unchanged_read_results'] for p in observed)),
        scope_diagnostics=scope, dispatch_gaps=data.get('dispatch_gaps'),
        layer_codes={'input':'L1', 'process':'L2'}, snapshot_sources=dict(sources),
        total=len(cases), distinct_events=len(events), window=data.get('window'),
        feedback=prior['feedback'] if prior else feedback_summary(store, key, cases),
        created_at=datetime.now(timezone.utc).isoformat(),
        deviation_alarm_count=sum(c.get('observations', {}).get('input', [{},{}])[1].get('deviation_alarm', False)
                                  for c in cases)))


def report(store, rid):
    scope(store)
    data = store.get('js_event_report', rid)
    if data['version'] != checks.VERSION:
        raise ValueError('报告版本不匹配')
    return data


def bundles(store, rid, offset, limit):
    info = report(store, rid)
    key = info['dataset_id']
    data = dataset(store, key)
    cases = data['cases'][offset:offset+limit]
    feedback = {c['id']:[] for c in cases}
    for ref in store.get('js_event_signals', info['feedback']['snapshot_id'])['refs']:
        item = store.get('js_event_feedback', ref)
        if item['dataset_id'] == key and item['case_id'] in feedback:
            feedback[item['case_id']].append(item)
    scores = {}
    for layer, summary in info['layers'].items():
        record = store.get('run', summary['run_id'])
        if record['dataset_id'] != key or record['snapshot_id'] != data['snapshot_id']:
            raise ValueError('评分版本不匹配')
        scores[layer] = {c['id']:store.get('score', record['score_ids'][c['id']]) for c in cases}
    result = []
    for case in cases:
        cid = case['id']
        payload = dict(project=PROJECT, schema=checks.VERSION, rubric_version=RUBRIC,
            report_id=rid, case_id=cid, refs=case['refs'],
            posterior_feedback=sorted(feedback[cid], key=lambda item: item['at']),
            layers={k:dict(status=v[cid]['status'], **v[cid]['details'], run_id=info['layers'][k]['run_id'])
                    for k,v in scores.items()})
        result.append(dict(bundle_id=store.put('js_event_bundle', payload), **payload))
    return result


State = Literal['pass','fail','unknown','unsupported']


class Layers(BaseModel):
    model_config = ConfigDict(extra='forbid')
    input: State
    process: State
    result: State


class Verdict(BaseModel):
    model_config = ConfigDict(extra='forbid')
    review_id: str = Field(pattern=r'^[\w.-]{1,100}$')
    bundle_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    reviewer_id: str = Field(pattern=r'^[\w.-]{1,100}$')
    model_id: str = Field(pattern=r'^[\w./:-]{1,100}$')
    rubric_version: str
    reviewed_at: AwareDatetime
    status: Literal['scored','unknown','unsupported','failed']
    checks: Layers
    first_failure_stage: Literal['input','evidence','process','result','delivery','unknown','none']
    evidence_refs: list[str] = Field(max_length=40)
    counter_refs: list[str] = Field(max_length=40)
    conflicts_with_checks: bool
    conflicts_with_feedback: bool
    recommendation: Literal['review','collect_evidence','no_action']


def import_verdict(store, verdict):
    scope(store)
    bundle = store.get('js_event_bundle', verdict.bundle_id)
    if (bundle['project'] != PROJECT or bundle['schema'] != checks.VERSION
            or verdict.rubric_version != RUBRIC or bundle['rubric_version'] != RUBRIC):
        raise ValueError('外部复核版本不匹配')
    allowed = {k for layer in bundle['layers'].values() for k in layer.get('checks', {})}
    allowed.update(k for k,v in bundle['refs'].items() if v)
    if not set(verdict.evidence_refs + verdict.counter_refs) <= allowed:
        raise ValueError('依据引用不属于本轮')
    states = verdict.checks.model_dump()
    metrics = {}
    if verdict.status == 'scored':
        if not verdict.evidence_refs or not set(states.values()) <= {'pass','fail'}:
            raise ValueError('可评分复核需要完整检查和依据')
        metrics = {k:float(v == 'pass') for k,v in states.items()}
        if ('fail' in states.values()) != (verdict.first_failure_stage not in ('none', 'unknown')):
            raise ValueError('逐层检查与首个失败阶段不一致')
    score = CaseScore(metrics=metrics, status=verdict.status, details=verdict.model_dump(mode='json'))
    evaluator = EvaluatorVersion(verdict.reviewer_id, RUBRIC, 'agent')
    return store.put('js_event_verdict', dict(case_id=bundle['case_id'], evaluator=asdict(evaluator),
                                              score=asdict(score)))


def verdict_record(store, vid):
    scope(store)
    return store.get('js_event_verdict', vid)
