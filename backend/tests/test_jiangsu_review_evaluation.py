"""江苏历史研判评测服务测试：盲标流程、指标口径、版本与用户隔离。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.agent.evaluation import EvaluationStore
from app.services import jiangsu_review_evaluation as ev


def rid(index):
    return f'review_{index:032x}'


@pytest.fixture
def store(tmp_path, monkeypatch):
    # 作业 handler 经 get_data_registry() 自建 store；测试统一指向 tmp_path/evaluations。
    monkeypatch.setattr('app.utils.path_config.get_data_registry', lambda: tmp_path)
    return EvaluationStore(tmp_path / 'evaluations', 'jiangsu-ops', 'expert')


def patch_sources(monkeypatch, predictions):
    def load(scene, review_id, version, include_prediction=False):
        if review_id not in predictions:
            raise ValueError('无法核实本轮预测或证据快照，不能用于评测')
        payload = {'review_id': review_id, 'subject_id': 'S' + review_id[-3:], 'version': version,
                   'updated_at': '2026-12-16T00:00:00', 'sop_id': 'SOP-02', 'station': '示例站',
                   'evidence': {'monitoring': {'value': 1}}}
        if include_prediction:
            payload['prediction'] = predictions[review_id]
        return payload
    monkeypatch.setattr(ev.sources, 'load_source', load)


def test_order_blind_flow_and_metrics(store, monkeypatch):
    # AI：r0 approve / r1 approve / r2 reject / r3 reject / r4 approve
    patch_sources(monkeypatch, {rid(i): p for i, p in enumerate(
        ['approve', 'approve', 'reject', 'reject', 'approve'])})
    items = [{'review_id': rid(i), 'version': 1} for i in range(5)]
    batch = ev.freeze(store, 'order', '工单批次', items)
    key = batch['dataset_id']
    assert batch['labeled'] == 0 and batch['scored'] is False and batch['ineligible'] == 0
    # 案例带站点名，标注队列不必读证据就能认出是哪个站。
    assert {case['station'] for case in batch['cases']} == {'示例站'}
    # 详情与目录不泄露 AI 预测
    assert all('prediction' not in case for case in ev.detail(store, key)['cases'])
    assert all('ai_prediction' not in entry for entry in ev.catalog(store, 'order'))
    assert ev.result(store, key) == {'run_id': None}
    # 盲标期间可看未标注证据
    evidence = ev.evidence(store, key, batch['cases'][0]['id'])
    assert evidence['evidence'] == {'monitoring': {'value': 1}}
    # 专家预期：r0 通过 / r1 不通过 / r2 不通过 / r3 通过 / r4 通过
    # 每次标注生成新版本（parent 链），后续标注都在最新版本上继续。
    expert = ['approve', 'reject', 'reject', 'approve', 'approve']
    for case, expected in zip(batch['cases'], expert):
        previous = batch['dataset_id']
        batch = ev.label(store, batch['dataset_id'], case['id'], expected, '依据' + expected)
        assert batch['parent_id'] == previous and batch['dataset_id'] != previous
    assert batch['labeled'] == 5
    # 目录只列批次链的最新版本，并给出链长；旧版本不再逐个列出。
    catalog = ev.catalog(store, 'order')
    assert [entry['dataset_id'] for entry in catalog] == [batch['dataset_id']]
    assert catalog[0]['version_count'] == 6 and catalog[0]['labeled'] == 5
    # 标注完成后、评分前 result 不泄露任何预测
    assert ev.result(store, batch['dataset_id']) == {'run_id': None}
    # 错误放行 = 专家 reject 且 AI approve：仅 r1；一致率 3/5
    summary = ev._score_sync(store, batch['dataset_id'])
    assert summary['accuracy'] == {'numerator': 3, 'denominator': 5}
    assert summary['risk'] == {'numerator': 1, 'denominator': 2}
    risk_rows = [row for row in summary['rows'] if row['risk']]
    assert [row['subject_id'] for row in risk_rows] == ['S' + rid(1)[-3:]]
    # 已评分批次锁定：不可改标、不可重复评分
    with pytest.raises(ValueError, match='已评分锁定'):
        ev.label(store, batch['dataset_id'], batch['cases'][0]['id'], 'reject', '改判')
    with pytest.raises(ValueError, match='已揭示评分'):
        ev._score_sync(store, batch['dataset_id'])


def test_event_three_state_and_ineligible(store, monkeypatch):
    patch_sources(monkeypatch, {rid(0): '有数据影响', rid(1): '无数据影响', rid(2): '待确认'})
    # rid(3) 证据不可用 → ineligible
    items = [{'review_id': rid(i), 'version': 1} for i in range(4)]
    batch = ev.freeze(store, 'event', '事件批次', items)
    original_key = batch['dataset_id']
    assert batch['ineligible'] == 1
    assert batch['cases'][3]['error'] and batch['cases'][3]['expected'] is None
    # 专家：r0 有影响（AI 有，对）、r1 有影响（AI 无 → 影响漏判）、r2 有影响（AI 待确认 → 判错非漏判）
    expert = ['有数据影响', '有数据影响', '有数据影响']
    for case, expected in zip([c for c in batch['cases'] if not c['error']], expert):
        batch = ev.label(store, batch['dataset_id'], case['id'], expected, '依据')
    assert batch['labeled'] == 3
    # 原始版本（0 标注）不允许评分；最新版本（3 标注）可以。
    with pytest.raises(ValueError, match='待盲标'):
        ev._score_sync(store, original_key)
    summary = ev._score_sync(store, batch['dataset_id'])
    # 待确认与专家不一致计入判错：一致率 1/3；漏判分母=专家有影响 3，分子=AI 无影响 1
    assert summary['accuracy'] == {'numerator': 1, 'denominator': 3}
    assert summary['risk'] == {'numerator': 1, 'denominator': 3}
    statuses = {row['subject_id']: row['status'] for row in summary['rows']}
    ineligible = next(row for row in summary['rows'] if row['error'])
    assert ineligible['status'] == 'unsupported' and ineligible['prediction'] is None


def test_zero_denominator_and_invalid_labels(store, monkeypatch):
    patch_sources(monkeypatch, {rid(0): 'approve'})
    batch = ev.freeze(store, 'order', '单例', [{'review_id': rid(0), 'version': 1}])
    case = batch['cases'][0]
    with pytest.raises(ValueError):
        ev.label(store, batch['dataset_id'], case['id'], 'needs_evidence', '非法选项')
    # 判定说明选填：只给结论也能记录标注，已标注的案例不能重复标注。
    labeled = ev.label(store, batch['dataset_id'], case['id'], 'approve', '  ')
    assert labeled['cases'][0]['note'] == '' and labeled['labeled'] == 1
    with pytest.raises(ValueError, match='不能重复标注'):
        ev.label(store, labeled['dataset_id'], case['id'], 'reject', '改判')
    summary = ev._score_sync(store, labeled['dataset_id'])
    # 专家全 approve：错误放行分母为 0
    assert summary['risk'] == {'numerator': 0, 'denominator': 0}
    assert summary['accuracy'] == {'numerator': 1, 'denominator': 1}


def test_owner_isolation(store, monkeypatch):
    patch_sources(monkeypatch, {rid(0): 'approve'})
    batch = ev.freeze(store, 'order', 'A 的批次', [{'review_id': rid(0), 'version': 1}])
    other = EvaluationStore(store.root, store.project_id, 'someone-else')
    assert ev.catalog(other, 'order') == []
    with pytest.raises(FileNotFoundError):
        ev.detail(other, batch['dataset_id'])


def test_job_handler_runs_scoring(store, monkeypatch):
    patch_sources(monkeypatch, {rid(0): 'reject'})
    batch = ev.freeze(store, 'order', '作业批次', [{'review_id': rid(0), 'version': 1}])
    key = ev.label(store, batch['dataset_id'], batch['cases'][0]['id'], 'reject', '一致退回')['dataset_id']
    job = SimpleNamespace(project_id=store.project_id, owner_id=store.owner_id,
                          kind=ev.JOB_KIND, request={'dataset_id': key, 'scene': 'order'})
    progress = []

    async def report(percent):
        progress.append(percent)

    output = asyncio.run(ev.run_evaluation_job(job, report))
    assert output['run_id'] and progress[-1] == 100
    summary = ev.result(store, key)
    assert summary['accuracy'] == {'numerator': 1, 'denominator': 1}
    # 场景不一致的作业请求要拒绝
    bad = SimpleNamespace(project_id=store.project_id, owner_id=store.owner_id,
                          kind=ev.JOB_KIND, request={'dataset_id': key, 'scene': 'event'})
    with pytest.raises(Exception):
        asyncio.run(ev.run_evaluation_job(bad, report))
