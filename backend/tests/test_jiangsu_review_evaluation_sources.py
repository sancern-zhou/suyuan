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


def write_order_pack(sample, tmp_path, pack):
    path = tmp_path / 'work_order_review_events' / 's' / 'review_evidence_pack.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    sample['submission']['evidence'] = [{'path': str(path)}]
    path.write_text(json.dumps(pack, ensure_ascii=False), encoding='utf-8')
    return path


def bind_event_package(monkeypatch, tmp_path, package):
    """按线上同样的摘要绑定把事件证据包落到目录里，并替换执行记录、认领与包读取。"""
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
    return claim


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
    assert '张三' not in json.dumps(result['evidence'], ensure_ascii=False)
    assert src.load_source('order', 'r', 3, include_prediction=True)['prediction'] == 'reject'
    path.write_text(json.dumps(dict(pack, work_order_code='different')))
    with pytest.raises(ValueError) as exc:
        src.load_source('order', 'r', 3)
    assert str(tmp_path) not in str(exc.value)


def test_order_projection_keeps_system_facts_and_drops_people_and_free_text(sample, tmp_path):
    hour_row = {'timePoint': '2026-12-16T13:00:00', 'pM2_5': '38', 'windDirect': '312.4', 'qualityType': '良',
                'stationName': '站名不出现在序列里', 'filePath': r'C:\secret\x.csv'}
    pack = dict(
        event_id='s', work_order_code='s', sop_id='SOP-02', review_type='fault_work_order_env_sop02',
        station={'station_name': '示例站', 'station_code': '3020A'},
        device={'device_info': 'PM2.5分析仪（TH-2000PM）'},
        evidence_time_window={'start': '2026-12-15 00:00:00', 'end': '2026-12-16 23:59:59',
                              'lifecycle_start': '2026-12-16 14:39:40', 'lifecycle_end': '2026-12-17 09:16:27',
                              'fault_start_anchor': {'time': '2026-12-16 14:39:40', 'field': 'createTime',
                                                     'source': 'work_order.list_item.createTime'}},
        work_order={
            'list_item': {'stationName': '示例站', 'orderTypeStr': '故障单', 'orderCreateTypeStr': '计划外',
                          'urgencyTypeStr': '紧急', 'orderStatusStr': '处理中', 'workFlowStatusStr': '待分配',
                          'currentPointName': '省中心审核', 'isMakeup': False, 'createTime': '2026-12-16T14:39:40',
                          'updateTime': '2026-12-17T22:59:12', 'orderTitle': '自由文本标题', 'orderContent': '自由文本内容'},
            'detail': {'data': [{
                'faultDevice': {'deviceTypeName': 'PM2.5分析仪', 'deviceBrand': 'TH', 'deviceModel': '2000PM'},
                'wo': {'createUserName': '李四'},
                'details': [{'processStepName': '故障处理', 'processSdtTime': '2026-12-17T09:08:41',
                             'processEdtTime': '2026-12-17T09:16:27', 'isSubmit': True, 'processStatus': True,
                             'processUserName': '王五', 'submitRemark': '自由文本备注'}]}]}},
        quality_control={
            'history': {'data': [{'poll': 'O3', 'qcType': '跨度检查', 'qcResult': '合格', 'rStart': '2026-12-17 01:45:01',
                                  'endTime': '2026-12-17 02:08:36', 'rValue': '401.3', 'tValue': '400.0',
                                  'relativeError': '0.32', 'tStatusStr': '执行完成', 'syncErrMsg': '自由文本'}]},
            'task_details': [{'status': {'data': {'task': {'poll': 'O3', 'qc_type': '跨度检查', 'qc_result': '合格'}}},
                              'status_detail': {'steps': [{'index': 1, 'label': '通标气', 'status': '成功',
                                                           'time': '2026-12-17 01:50:00'}]}}]},
        monitoring={'station_hour_raw': {'record_count': 1, 'data': [hour_row]}},
        station_alarm_logs={'status': 'success', 'data': [{'result': {
            'alarmLogs': [{'alarmTime': '2026-12-16 13:05:35', 'alarmGrade': '严重告警', 'alarmStatus': '1',
                           'alarmType': '5', 'description': 'PM2.5污染物浓度值突变'}],
            'alarmStatistics': [{'name': '严重告警', 'count': 1}]}}]},
        door={'status': 'success', 'data': {'list': [{'eventTime': '2026-12-16T12:27:46', 'eventName': '刷卡开门',
                                                      'inAndOutType': 1, 'doorName': '站房门', 'personName': '赵六'}]}},
        video={'status': 'success', 'data': [{'captured_at': '2026-12-16 13:23:20', 'event_type_label': '人脸抓拍告警',
                                              'image_available': True, 'image_path': r'D:\secret\a.jpg',
                                              'process_user_name': '赵六'}],
               'metadata': {'event_type_counts': {'人脸抓拍告警': 1}}},
        city_weather={'status': 'skipped'},
    )
    write_order_pack(sample, tmp_path, pack)
    result = src.load_source('order', 'r', 3)
    evidence = result['evidence']
    assert result['station'] == '示例站'
    # 概况：台帐主数据与平台枚举进，人工自由文本不进。
    assert evidence['overview']['station_name'] == '示例站' and evidence['overview']['order_type'] == '故障单'
    assert evidence['overview']['is_makeup'] is False
    assert evidence['overview']['fault_device'] == {'type': 'PM2.5分析仪', 'brand': 'TH', 'model': '2000PM'}
    assert evidence['overview']['process'] == [{'step': '故障处理', 'start': '2026-12-17T09:08:41',
                                               'end': '2026-12-17T09:16:27', 'submitted': True, 'passed': True}]
    assert evidence['time_windows']['fault_start'] == {'time': '2026-12-16 14:39:40', 'field': 'createTime'}
    assert evidence['time_windows']['lifecycle_end'] == '2026-12-17 09:16:27'
    # 系统生成的质控结果、告警、门禁时间与安防类型是判定依据，必须保留。
    assert evidence['quality_control']['records'][0] == {
        'pollutant': 'O3', 'type': '跨度检查', 'result': '合格', 'start': '2026-12-17 01:45:01',
        'end': '2026-12-17 02:08:36', 'standard': '401.3', 'measured': '400.0', 'error': '0.32', 'status': '执行完成'}
    assert evidence['quality_control']['steps'] == [{'task': 'O3 跨度检查', 'index': 1, 'label': '通标气',
                                                     'status': '成功', 'time': '2026-12-17 01:50:00'}]
    assert evidence['station_alarm_logs']['records'] == [{'time': '2026-12-16 13:05:35', 'grade': '严重告警',
                                                          'status': '1', 'description': 'PM2.5污染物浓度值突变'}]
    assert evidence['door']['records'] == [{'time': '2026-12-16T12:27:46', 'event': '刷卡开门', 'direction': 1, 'door': '站房门'}]
    assert evidence['video']['records'] == [{'time': '2026-12-16 13:23:20', 'type': '人脸抓拍告警', 'image': True}]
    assert evidence['monitoring']['station_hour_raw']['data'] == [
        {'timePoint': '2026-12-16T13:00:00', 'pM2_5': '38', 'wind_direction': '312.4', 'quality': '良'}]
    assert evidence['source_status']['city_weather'] == 'skipped'
    dumped = json.dumps(evidence, ensure_ascii=False)
    for leaked in ('张三', '李四', '王五', '赵六', '自由文本', 'secret', 'stationName', '13800000000'):
        assert leaked not in dumped, leaked


def test_order_without_facts_is_not_usable(sample, tmp_path):
    # 只有概况与时间窗、没有任何证据组留下事实的案例不能用于盲标。
    write_order_pack(sample, tmp_path, dict(
        event_id='s', work_order_code='s', sop_id='SOP-02', station={'station_name': '示例站'},
        evidence_time_window={'start': '2026-12-15 00:00:00', 'end': '2026-12-16 23:59:59'},
        monitoring={'station_hour_raw': {'data': [{'stationName': '示例站'}]}}))
    with pytest.raises(ValueError, match='无可用事实'):
        src.load_source('order', 'r', 3)


def test_unreviewed_source_is_not_listed(sample):
    sample['human_decision'] = None
    assert src.list_sources('order') == []


@pytest.mark.parametrize('prediction', ['待确认', '有数据影响', '无数据影响'])
def test_event_dispatch_snapshot_hash_binding(sample, tmp_path, monkeypatch, prediction):
    sample['submission']['sections'][0]['fields'][0]['value'] = prediction
    package = dict(event_id='s', collected_at='date', sources={
        'monitoring': {'status': 'success', 'data': {'station_hour': {'data': [{'pm25': 11, 'phone': '13800000000'}]}}},
        'ai_judgment': {'data': {'value': 777}}})
    claim = bind_event_package(monkeypatch, tmp_path, package)
    result = src.load_source('event', 'r', 3, include_prediction=True)
    assert result['prediction'] == prediction
    # 事件证据带来源状态，帮助专家区分无记录与查询失败。
    assert result['evidence']['monitoring']['station_hour']['data'] == [{'pm25': 11}]
    assert result['evidence']['source_status'] == {'monitoring': 'success'}
    assert 'ai_judgment' not in result['evidence']
    package['sources']['monitoring']['data']['station_hour']['data'][0]['pm25'] = 999
    with pytest.raises(ValueError):
        src.load_source('event', 'r', 3, include_prediction=True)
    claim.status = 'failed'
    with pytest.raises(ValueError):
        src.load_source('event', 'r', 3, include_prediction=True)


def test_event_projection_keeps_system_facts_and_drops_conclusions(sample, tmp_path, monkeypatch):
    package = dict(event_id='s', collected_at='date',
                   event_context={'event_type': '上一轮模型给的事件类型', 'primary_clue_tag': '偏差报警',
                                  'site_id': '3100A', 'site_name': '示例站'},
                   time_windows={'day': {'start': '2026-12-18 00:00:00', 'end': '2026-12-18 23:59:59'},
                                 'event': {'start': '2026-12-18 16:00:00', 'end': '2026-12-18 18:00:00'},
                                 'hour': {'start': '2026-12-18 16:00:00', 'end': '2026-12-18 18:59:59'}},
                   sources={
        'monitoring': {'status': 'success', 'data': {'station_hour': {'record_count': 1, 'data': [
            {'timePoint': '2026-12-18T16:00:00', 'o3': '12', 'windDirect': '88.0', 'qualityType': '优'}]}}},
        'comparison': {'status': 'success', 'data': [{'stationName': '对照站', 'timePoint': '2026-12-18T16:00:00',
                                                      'o3': '30', 'cityName': '自由文本'}]},
        'acquisition_alarm': {'status': 'success', 'data': [
            {'lauchTime': '2026-12-18T16:11:41', 'resumeTime': '1900-01-01T00:00:00', 'typeStr': '警报',
             'criticalLevelStr': '严重的', 'source': '监测数据', 'descriptionDE': '其他监测设备离线'},
            {'lauchTime': '2026-12-18T10:11:41', 'resumeTime': '2026-12-18T10:36:11', 'typeStr': '警报'}]},
        'instrument_status': {'status': 'success', 'data': {'hour': {'abnormal_count': 1, 'points': 24, 'series': [
            {'p': 'NO2', 'n': 1, 'first_t': '2026-12-18T16:00:00', 'last_t': '2026-12-18T16:00:00',
             'param': '转换炉温度', 'unit': '℃', 'station_name': '示例站',
             'abnormal': [{'t': '2026-12-18T16:00:00', 'v': '99.9', 'm': 'H'}]}]}}},
        'qc_history': {'status': 'success', 'data': [{'poll': 'O3', 'qcType': '跨度检查', 'qcResult': '不合格，相对误差超警告限',
                                                     'rStart': '2026-12-18T09:21:50', 'stationName': '示例站'}]},
        'compliance': {'status': 'success', 'data': [{'createTime': '2026-12-18T19:51:14', 'orderTypeStr': '故障单',
                                                     'orderCreateTypeStr': '计划', 'orderStatusStr': '处理中',
                                                     'stationName': '示例站', 'orderTitle': '自由文本标题',
                                                     'orderContent': '自由文本内容'}]},
        'station_alarm': {'status': 'success', 'data': [{'result': {'alarmStatistics': [{'name': '一般告警', 'count': 7}]}}]},
        'environment': {'status': 'skipped', 'data': {'tableData': [], 'record_count': 0}},
        'video': {'status': 'empty', 'data': []},
        'ai_judgment': {'data': {'value': 777}},
    })
    bind_event_package(monkeypatch, tmp_path, package)
    result = src.load_source('event', 'r', 3)
    evidence = result['evidence']
    assert result['station'] == '示例站'
    # 事件包里的事件类型可能是上一轮模型的结论，不进盲标证据；触发线索是采集器给的输入事实。
    assert evidence['overview'] == {'station_name': '示例站', 'station_code': '3100A', 'clue_tag': '偏差报警'}
    assert evidence['time_windows']['event'] == {'start': '2026-12-18 16:00:00', 'end': '2026-12-18 18:00:00'}
    assert evidence['monitoring']['station_hour']['data'] == [
        {'timePoint': '2026-12-18T16:00:00', 'o3': '12', 'wind_direction': '88.0', 'quality': '优'}]
    assert evidence['comparison']['records'] == [{'station': '对照站', 'timePoint': '2026-12-18T16:00:00', 'o3': '30'}]
    # 未恢复的告警恢复时间是 1900 占位，不是事实。
    assert evidence['acquisition_alarm']['records'] == [
        {'start': '2026-12-18T16:11:41', 'type': '警报', 'level': '严重的', 'source': '监测数据',
         'description': '其他监测设备离线'},
        {'start': '2026-12-18T10:11:41', 'end': '2026-12-18T10:36:11', 'type': '警报'}]
    series = evidence['instrument_status']['hour']['series'][0]
    assert series['param'] == '转换炉温度' and series['unit'] == '℃'
    assert series['abnormal'] == [{'t': '2026-12-18T16:00:00', 'v': '99.9', 'm': 'H'}]
    assert 'station_name' not in series
    assert evidence['qc_history']['records'][0]['result'] == '不合格，相对误差超警告限'
    assert evidence['compliance']['records'] == [{'created_at': '2026-12-18T19:51:14', 'type': '故障单',
                                                  'create_type': '计划', 'status': '处理中', 'station': '示例站'}]
    assert evidence['station_alarm'] == {'statistics': [{'name': '一般告警', 'count': 7}]}
    # 空来源不输出空分组，来源状态照常给出。
    assert 'video' not in evidence and 'environment' not in evidence, sorted(evidence)
    assert evidence['source_status']['environment'] == 'skipped' and evidence['source_status']['video'] == 'empty'
    dumped = json.dumps(evidence, ensure_ascii=False)
    for leaked in ('上一轮模型', '自由文本', '13800000000'):
        assert leaked not in dumped, leaked
