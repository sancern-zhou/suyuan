"""江苏历史研判评测：标注只生成评测版本，不写业务审核记录。"""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256

from app.agent.evaluation import CaseScore, EvaluationTarget, EvaluatorVersion, RunManifest, run_evaluation
from app.agent.evaluation.runner import read_case_scores
from app.agent.evaluation.store import _canonical_json
from app.services import jiangsu_review_evaluation_sources as sources

ANSWERS = {'order': ('approve', 'reject'), 'event': ('有数据影响', '无数据影响', '待确认')}
JOB_KIND = 'jiangsu_review_evaluation'
PURPOSE = 'jiangsu_review_v1'


def _now():
    return datetime.now(timezone.utc).isoformat()


def _save(store, data):
    data['created_at'] = _now()
    dataset_id = store.put('dataset', data)
    summary = {k: data[k] for k in ('name', 'scene', 'created_at', 'parent_id')}
    summary.update(dataset_id=dataset_id, total=len(data['cases']),
                   labeled=sum(c.get('reviewer') is not None for c in data['cases']),
                   ineligible=sum(bool(c['error']) for c in data['cases']),
                   scored=_is_scored(store, dataset_id))
    store.put('js_review_index', summary)
    return detail(store, dataset_id)


def catalog(store, scene):
    """只列每个批次链的最新版本：每次标注生成新版本（parent_id 指向上一版），旧版本不再单列。"""
    entries = [entry for entry in (store.get('js_review_index', key) for key in store.list_ids('js_review_index'))
               if entry['scene'] == scene]
    by_id = {entry['dataset_id']: entry for entry in entries}
    superseded = {entry.get('parent_id') for entry in entries}
    leaves = [entry for entry in entries if entry['dataset_id'] not in superseded]
    for entry in leaves:
        depth, current = 1, entry
        while (current := by_id.get(current.get('parent_id'))):
            depth += 1
        entry['version_count'] = depth
    return sorted(leaves, key=lambda entry: entry['created_at'], reverse=True)


def freeze(store, scene, name, items):
    if scene not in ANSWERS or not 1 <= len(items) <= 20 or len({i['review_id'] for i in items}) != len(items):
        raise ValueError('请选择 1 到 20 个不同对象')
    cases, outputs = [], {}
    for item in items:
        key = sha256(_canonical_json([scene, item])).hexdigest()
        case = dict(item, id=key, expected=None, note='', error=None, evidence_id=None, station='')
        try:
            source = sources.load_source(scene, **item, include_prediction=True)
        except ValueError as exc:
            # 不可用案例的展示编号与成功案例保持同一形态（来源主题），避免结果表两种样式。
            case.update(subject_id=f"（不可用）{item['review_id'][:16]}…", error=str(exc))
            outputs[key] = None
        else:
            case.update(subject_id=source['subject_id'], sop_id=source.get('sop_id'),
                        station=source.get('station', ''),
                        evidence_id=store.put('js_review_evidence', source['evidence']))
            outputs[key] = source['prediction']
        cases.append(case)
    snapshot = store.put('snapshot', {'scene': scene, 'outputs': outputs})
    return _save(store, dict(name=name, scene=scene, purpose=PURPOSE, parent_id=None,
                             cases=cases, snapshot_id=snapshot))


def _dataset(store, key):
    data = store.get('dataset', key)
    if data.get('purpose') != PURPOSE:
        raise FileNotFoundError
    return data


def detail(store, key):
    data = _dataset(store, key)
    # cases 本身不含 AI 预测（预测只存于 snapshot，评分后经 result 揭示）；
    # 专家自己的标注字段回显给本人，不构成泄题。
    return dict(dataset_id=key, name=data['name'], scene=data['scene'],
                created_at=data['created_at'], parent_id=data.get('parent_id'),
                cases=data['cases'], total=len(data['cases']),
                labeled=sum(c.get('reviewer') is not None for c in data['cases']),
                ineligible=sum(bool(c['error']) for c in data['cases']), scored=_is_scored(store, key))


def _case(data, cid):
    for c in data['cases']:
        if c['id'] == cid:
            return c
    raise FileNotFoundError


def evidence(store, key, cid):
    data = _dataset(store, key)
    case = _case(data, cid)
    # 盲标期间随时可看未标注案例的脱敏证据；AI 预测不在证据里，不构成泄题。
    if not case.get('evidence_id'):
        raise FileNotFoundError
    return {'evidence': store.get('js_review_evidence', case['evidence_id'])}


def label(store, key, case_id, expected, note):
    """记录专家标注，生成新的评测版本。判定说明选填：评测对照的是结论，说明只供回看。"""
    data = _dataset(store, key)
    case = _case(data, case_id)
    if _is_scored(store, key):
        raise ValueError('此盲标批次已评分锁定；如需修订结论，请重新冻结新批次')
    if (case.get('reviewer') or case['error'] or case.get('evidence_id') is None
            or expected not in ANSWERS[data['scene']]):
        raise ValueError('请核实证据并选择有效结论；已标注或证据不可用的案例不能重复标注')
    cases = [dict(c) for c in data['cases']]
    target = next(c for c in cases if c['id'] == case_id)
    target.update(expected=expected, note=note.strip(), reviewer=store.owner_id, labeled_at=_now())
    return _save(store, dict(data, cases=cases, parent_id=key))


def _mark_scored(store, key):
    store.put('js_review_scored', {'dataset_id': key, 'scored_at': _now()})


def _is_scored(store, key):
    return any(store.get('js_review_scored', ref).get('dataset_id') == key
               for ref in store.list_ids('js_review_scored'))


def _evaluate(case, prediction):
    if case['error']:
        return CaseScore(status='unsupported')
    if case['expected'] is None:
        return CaseScore(status='unknown')
    return CaseScore(metrics={'correct': float(case['expected'] == prediction)})


def _score_sync(store, key):
    data = _dataset(store, key)
    if _is_scored(store, key):
        raise ValueError('此盲标批次已揭示评分；如需复测，请重新冻结新批次')
    if any(not c.get('reviewer') for c in data['cases'] if not c.get('error')):
        raise ValueError('仍有待盲标样本，不能揭示评分结果')
    snapshot = store.get('snapshot', data['snapshot_id'])
    if snapshot.get('scene') != data['scene'] or set(snapshot.get('outputs', {})) != {c['id'] for c in data['cases']}:
        raise ValueError('冻结样本与评测快照不匹配')
    manifest = RunManifest(EvaluationTarget('task_result', data['snapshot_id']),
                           EvaluatorVersion(PURPOSE, '1', 'code'), data['scene'],
                           {'source': 'historical', 'dataset_digest': sha256(_canonical_json(data['cases'])).hexdigest()})
    rid = asyncio.run(run_evaluation(store, key, data['snapshot_id'],
                                     lambda c, snap: snap['outputs'][c['id']], _evaluate,
                                     manifest=manifest, continue_on_case_error=True))
    store.put('js_review_result', {'dataset_id': key, 'run_id': rid, 'at': _now()})
    _mark_scored(store, key)
    return result(store, key, rid)


async def run_evaluation_job(job, progress):
    from app.agent.evaluation.jobs import EvaluationRequestError
    from app.utils.path_config import get_data_registry
    from app.agent.evaluation import EvaluationStore

    store = await asyncio.to_thread(lambda: EvaluationStore(get_data_registry() / 'evaluations', job.project_id, job.owner_id))
    key = job.request.get('dataset_id')
    await progress(10)
    if job.request.get('operation') == 'event_checks':
        from app.services import jiangsu_review_evaluation_history as scanning
        from app.services import jiangsu_review_evaluation_report as reports
        reports.scope(store)
        baseline = job.request.get('baseline')
        if baseline:
            key = (await asyncio.to_thread(reports.report, store, baseline))['dataset_id']
        else:
            window = job.request.get('window') or scanning.scan_window()
            try:
                gaps = await asyncio.to_thread(lambda: asyncio.run(scanning.dispatch_gaps(window)))
            except Exception as exc:  # noqa: BLE001  分发缺口是诊断增强：失败不拖垮报告，错误本身进报告可见
                gaps = {'error': type(exc).__name__}
            key = await asyncio.to_thread(reports.freeze, store, scanning.history(window), window, gaps)
        await progress(50)
        rid = await asyncio.to_thread(reports.run, store, key, baseline)
        await progress(100)
        return {'dataset_id': key, 'report_id': rid}
    data = await asyncio.to_thread(_dataset, store, key)
    if data['scene'] != job.request.get('scene'):
        raise EvaluationRequestError('场景与数据集不一致')
    await progress(30)
    output = await asyncio.to_thread(_score_sync, store, key)
    await progress(100)
    return {'dataset_id': key, 'run_id': output['run_id']}


def submit_checks(store, baseline=None, since=None, until=None):
    """提交扫描作业。时间窗在入队前校验并换算成北京时间，随作业请求保存。"""
    from app.agent.evaluation.jobs import get_evaluation_jobs
    from app.services import jiangsu_review_evaluation_history as scanning
    from app.services import jiangsu_review_evaluation_report as reports
    reports.scope(store)
    request = {'operation': 'event_checks', 'baseline': baseline}
    if baseline:
        if since or until:
            raise ValueError('按基线报告重新评分沿用它的冻结范围，不能再指定时间窗')
        reports.report(store, baseline)
    else:
        request['window'] = scanning.scan_window(since, until)
    job = get_evaluation_jobs().submit(store.project_id, store.owner_id, JOB_KIND,
                                       request, max_attempts=1)
    return {'job_id': job.job_id, 'status': job.status}


def submit_score(store, key):
    from app.agent.evaluation.jobs import get_evaluation_jobs
    data = _dataset(store, key)
    if _is_scored(store, key):
        raise ValueError('此盲标批次已揭示评分；如需复测，请重新冻结新批次')
    if any(not c.get('reviewer') for c in data['cases'] if not c.get('error')):
        raise ValueError('仍有待盲标样本，不能揭示评分结果')
    job = get_evaluation_jobs().submit(store.project_id, store.owner_id, JOB_KIND,
                                       {'dataset_id': key, 'scene': data['scene']}, max_attempts=1)
    return {'job_id': job.job_id, 'status': job.status}


def job_status(store, job_id):
    from app.agent.evaluation.jobs import get_evaluation_jobs
    job = get_evaluation_jobs().get(job_id, store.project_id, store.owner_id)
    if not job or job.kind != JOB_KIND:
        raise FileNotFoundError
    return {'job_id': job.job_id, 'status': job.status, 'progress': job.progress,
            'result': job.result, 'error': job.error}


def result(store, key, rid=None):
    data = _dataset(store, key)
    if not rid and not _is_scored(store, key):
        return {'run_id': None}
    if not rid:
        entries = (store.get('js_review_result', ref) for ref in store.list_ids('js_review_result'))
        last = max((e for e in entries if e['dataset_id'] == key), key=lambda e: e['at'], default=None)
        if not last:
            return {'run_id': None}
        rid = last['run_id']
    run = store.get('run', rid)
    if run['dataset_id'] != key or run['snapshot_id'] != data['snapshot_id']:
        raise ValueError('评分版本不一致')
    scores = read_case_scores(store, run, {c['id'] for c in data['cases']})
    positive = 'reject' if data['scene'] == 'order' else '有数据影响'
    missed = 'approve' if data['scene'] == 'order' else '无数据影响'
    rows = []
    for case in data['cases']:
        cid = case['id']
        record = scores[cid]
        scored = record['status'] == 'scored'
        prediction = run['outputs'][cid] if scored else None
        rows.append({**case, 'note': case.get('note', ''), 'status': record['status'], 'prediction': prediction,
                     'correct': bool(record['metrics']['correct']) if scored else None,
                     'risk': bool(case['expected'] == positive and prediction == missed) if scored else False})
    paired = [r for r in rows if r['status'] == 'scored']
    risk_rows = [r for r in paired if r['expected'] == positive]
    return dict(run_id=rid, rows=rows,
                accuracy=dict(numerator=sum(r['correct'] for r in paired), denominator=len(paired)),
                risk=dict(numerator=sum(r['risk'] for r in risk_rows), denominator=len(risk_rows)))
