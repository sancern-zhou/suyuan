"""Synthetic tests for immutable, redacted evaluation sources."""
import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from app.services import jiangsu_review_evaluation_sources as src


@pytest.fixture
def sample(monkeypatch, tmp_path):
    row = dict(review_id='r', subject_id='s', version=3, updated_at=datetime(2026, 1, 1),
               event_id='s', execution_id='x', status='archived', human_decision={'action': 'confirm'},
               submission=dict(subject_id='s', event_id='s', decision='reject', review_basis=['SOP-02'],
                               evidence=[], sections=[{'fields': [{'key': 'data_impact', 'value': '无数据影响'}]}]))
    async def query(task, limit, offset, review_id=None, version=None):
        if review_id and version == 2:
            return []
        return [row] if task in ('jiangsu_fault_work_order_review', 'jiangsu_smart_event_ai_judgment') else []
    monkeypatch.setattr(src, '_query', query)
    monkeypatch.setattr(src, '_run', asyncio.run)
    monkeypatch.setitem(sys.modules, 'app.utils.path_config', SimpleNamespace(
        get_data_registry=lambda: tmp_path, resolve_agent_path=Path))
    return row


def test_listing_and_stale_version(sample):
    assert src.list_sources('order') == [dict(review_id='r', subject_id='s', version=3,
        updated_at='2026-01-01T00:00:00')]
    with pytest.raises(ValueError, match='已更新'):
        src.load_source('event', 'r', 2)
    with pytest.raises(ValueError):
        src.list_sources('other')


def test_order_snapshot_redacts_sensitive_and_model_fields(sample, tmp_path):
    path = tmp_path / 'work_order_review_events' / 's' / 'review_evidence_pack.json'
    path.parent.mkdir(parents=True)
    sample['submission']['evidence'] = [{'path': str(path)}]
    pack = dict(event_id='s', work_order_code='s', sop_id='SOP-02',
                work_order={'list_item': {'updateTime': '2026-01-01', 'name': '张三'}},
                monitoring={'station_hour_raw': {'data': [{'value': 0, 'mark': 'N', 'phone': '13800000000',
                                                           'path': str(path), 'summary': 'reject', 'ai': {'value': 77}}]}})
    path.write_text(json.dumps(pack))
    result = src.load_source('order', 'r', 3)
    # 默认是盲标视图：只给证据，不给 AI 预测。
    assert 'prediction' not in result
    assert result['sop_id'] == 'SOP-02'
    assert result['evidence']['monitoring']['station_hour_raw']['data'] == [{'value': 0, 'mark': 'N'}]
    assert src.load_source('order', 'r', 3, include_prediction=True)['prediction'] == 'reject'
    path.write_text(json.dumps(dict(pack, work_order_code='different')))
    with pytest.raises(ValueError) as exc:
        src.load_source('order', 'r', 3)
    assert str(tmp_path) not in str(exc.value)


def test_unreviewed_source_is_not_listed(sample):
    sample['human_decision'] = None
    assert src.list_sources('order') == []


@pytest.mark.parametrize('prediction', ['待确认', '有数据影响', '无数据影响'])
def test_event_dispatch_snapshot_hash_binding(sample, tmp_path, monkeypatch, prediction):
    sample['submission']['sections'][0]['fields'][0]['value'] = prediction
    package = dict(event_id='s', collected_at='date', sources={
        'monitoring': {'status': 'success', 'data': {'station_hour': {'data': [{'pm25': 11, 'phone': '13800000000'}]}}},
        'ai_judgment': {'data': {'value': 777}}})
    def encoded(obj):
        return json.dumps(obj, sort_keys=True).encode()
    path = tmp_path / ('evidence-' + hashlib.sha256(encoded(package)).hexdigest()) / 'index.json'
    attrs = dict(smart_event_id='s', smart_event_dispatch_token='token', evidence_package_id='date',
                 evidence_package_path=str(path))
    claim = SimpleNamespace(status='succeeded', execution_id='x', event_snapshot={'event_id': 's'})
    async def execution(row):
        return {'execution_id': 'x', 'event_attributes': attrs,
                'event_snapshot': {'event_id': 's', 'payload': {'evidence_event_id': 's',
                    'evidence_package_path': str(path)}}}
    class Claims:
        def __init__(self): pass
        def get(self, task, event_id):
            assert task == src._TASK['event'] and event_id == 's'
            return claim
    class Store:
        def __init__(self, manifest): pass
        def read_evidence_package(self, ref, subject):
            assert ref == str(path) and subject == 's'
            return dict(package)
    monkeypatch.setattr(src, '_execution', execution)
    monkeypatch.setitem(sys.modules, 'app.scheduled_tasks.storage.event_claim_storage',
                        SimpleNamespace(EventClaimStorage=Claims))
    monkeypatch.setitem(sys.modules, 'app.services.jiangsu_smart_event_store',
                        SimpleNamespace(JiangsuEventPackages=Store, encoded=encoded))
    result = src.load_source('event', 'r', 3, include_prediction=True)
    assert result['prediction'] == prediction
    # 事件证据带来源状态，帮助专家区分无记录与查询失败。
    assert result['evidence']['monitoring']['data']['station_hour']['data'] == [{'pm25': 11}]
    assert result['evidence']['source_status'] == {'monitoring': 'success'}
    assert 'ai_judgment' not in result['evidence']
    package['sources']['monitoring']['data']['station_hour']['data'][0]['pm25'] = 999
    with pytest.raises(ValueError):
        src.load_source('event', 'r', 3, include_prediction=True)
    claim.status = 'failed'
    with pytest.raises(ValueError):
        src.load_source('event', 'r', 3, include_prediction=True)
