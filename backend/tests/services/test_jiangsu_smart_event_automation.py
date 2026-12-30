import json
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.models import TaskEvent
from app.scheduled_tasks.service import EventDispatchResult
from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage
from app.services.jiangsu_smart_event import JiangsuSmartEventService, normalize_alarm_event, _event_fingerprint
from app.services.jiangsu_smart_event_automation import (
    JiangsuSmartEventAutomation, _PROCESS_BOOT_ID, auto_dispatch_eligible, evidence_signature,
    parse_time, update_task_priority,
)


class Evidence:
    def __init__(self):
        self.rows = {}
        self.calls = []

    async def fetch(self, event, **kwargs):
        self.calls.append(event['event_id'])
        row = {'timePoint': '2026-09-10 08:00:00', 'SO2': 10, 'NO2': 20, 'CO': 1,
               'O3': 30, 'PM10': 40, 'PM2.5': 20}
        row.update(self.rows.get(event['site_id'], {}))
        return {'status': 'success', 'sources': {'monitoring': {'status': 'success',
            'data': {'station_hour': {'success': True, 'status': 'success', 'data': [row]}}}}}


class Scheduler:
    def __init__(self, root):
        self.task = SimpleNamespace(task_id='jiangsu_smart_event_ai_judgment', enabled=True, timeout_seconds=1200)
        self.claim_storage = EventClaimStorage(root / 'claims')
        self.events = []
        self.executions = {}
        self._event_tasks = set()
        self.fail = False

    def get_task(self, task_id):
        return self.task

    def get_execution(self, execution_id):
        return self.executions.get(execution_id)

    async def publish_event(self, event, *, wait=False, force_retry=False):
        if self.fail:
            raise RuntimeError('dispatch transport failed')
        previous = self.claim_storage.get(self.task.task_id, event.event_id)
        if previous and previous.status in {'claimed', 'running'}:
            return EventDispatchResult(matched_task_ids=[self.task.task_id], duplicate_task_ids=[self.task.task_id])
        if previous:
            assert force_retry
            self.claim_storage.reopen(self.task.task_id, event.event_id)
        else:
            self.claim_storage.try_claim(self.task.task_id, event)
        self.events.append(event)
        return EventDispatchResult(matched_task_ids=[self.task.task_id], accepted_task_ids=[self.task.task_id])


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr('app.services.task_review.get_data_registry', lambda: tmp_path)
    evidence = Evidence()
    service = JiangsuSmartEventService(data_root=tmp_path, evidence_fetcher=evidence)
    scheduler = Scheduler(tmp_path)
    monkeypatch.setattr('app.scheduled_tasks.get_scheduled_task_service', lambda: scheduler)
    return service, evidence, scheduler


async def seed(service, rows):
    store = service._load_store()
    # 任务先于事件启动：水位线早于种子事件发生时间，入库/派发守卫均可走通
    state = store.setdefault('automation', {})
    state.update({'ai_auto_start_at': '2026-09-10T07:00:00+08:00', 'ai_auto_task_enabled': True,
                  'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    store, *_ = service._upsert_events([normalize_alarm_event({'id': identity, 'code': site,
         'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '仪器报警'}) for identity, site in rows])
    await service._collect_event_evidence(store, store['events'])


def test_task_priority_does_not_confuse_exceedance_or_treat_failures_as_impact():
    event = {'clue_tags': [{'tag_id': 'exceed', 'tag_category': '超限', 'tag_name': '小时超限'}],
             'ai_data_impact': '有数据影响'}
    package = {'sources': {'monitoring': {'data': {'station_hour': {'success': True, 'data': [{'PM10': 300}]}}}}}
    update_task_priority(event, package)
    assert event['ai_task_priority'] == 'normal'
    assert 'system_data_impact' not in event
    assert 'data_impact' not in event
    assert 'data_impact_conflict' not in event
    assert event['ai_data_impact'] == '有数据影响'
    update_task_priority(event, {'sources': {}})
    assert event['ai_task_priority'] == 'normal'
    event['clue_tags'].append({'tag_id': 'missing', 'tag_name': '断数报警'})
    update_task_priority(event, {'sources': {}})
    assert event['ai_task_priority'] == 'urgent'
    negative = {'clue_tags': []}
    update_task_priority(negative, {'sources': {'monitoring': {
        'data': {'station_hour': {'success': True, 'data': [{'PM10': -1}]}}}}})
    assert negative['ai_task_priority'] == 'urgent'


def test_evidence_signature_ignores_collection_metadata_but_detects_new_records():
    package = {'sources': {'monitoring': {'status': 'success', 'data': {
        'station_hour': {'data': [{'PM10': 1}], 'metadata': {'queried_at': 'old'}, 'summary': 'old'}}}}}
    changed = deepcopy(package)
    changed['sources']['monitoring']['data']['station_hour'].update(metadata={'queried_at': 'new'}, summary='new')
    assert evidence_signature(changed) == evidence_signature(package)
    changed['sources']['monitoring']['data']['station_hour']['data'][0]['PM10'] = 2
    assert evidence_signature(changed) != evidence_signature(package)


@pytest.mark.asyncio
async def test_queue_prioritizes_impact_respects_capacity_and_persists_across_instances(setup):
    service, evidence, scheduler = setup
    evidence.rows['urgent'] = {'PM10': -1}
    await seed(service, [(1, 'normal'), (2, 'urgent'), (3, 'normal2')])
    service.save_config({'ai_max_concurrency': 1})
    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['dispatched'] == 1
    assert [event.event_id for event in scheduler.events] == ['alarm:2']
    assert scheduler.events[0].attributes['ai_task_priority'] == 'urgent'
    assert scheduler.events[0].payload['smart_event']['ai_task_priority'] == 'urgent'
    assert 'system_data_impact' not in scheduler.events[0].payload['smart_event']
    restarted = JiangsuSmartEventService(data_root=service.store_path.parent.parent, evidence_fetcher=evidence)
    assert (await JiangsuSmartEventAutomation(restarted).dispatch_queue(now=now))['dispatched'] == 0
    cards = restarted.list_tasks()
    assert sum(card['status'] == '执行中' for card in cards) == 1
    assert sum(card['status'] == '待执行' for card in cards) == 2


@pytest.mark.asyncio
async def test_transport_failure_retries_with_backoff_and_stops_at_limit(setup):
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    service.save_config({'ai_max_retries': 1})
    scheduler.fail = True
    queue = JiangsuSmartEventAutomation(service)
    now = datetime.now().astimezone()
    await queue.dispatch_queue(now=now)
    card = service.list_tasks()[0]
    assert card['status'] == '执行失败'
    assert card['automatic_attempts'] == 1
    due = datetime.fromisoformat(card['next_retry_at'])
    assert (await queue.dispatch_queue(now=due - timedelta(seconds=1)))['dispatched'] == 0
    await queue.dispatch_queue(now=due + timedelta(seconds=1))
    card = service.list_tasks()[0]
    assert card['automatic_attempts'] == 2
    assert card['retry_exhausted'] is True
    assert card['next_retry_at'] is None
    assert (await queue.dispatch_queue(now=due + timedelta(days=1)))['dispatched'] == 0
    assert service._load_store()['events'][0]['event_status'] == '未研判'


@pytest.mark.asyncio
async def test_execution_failure_callback_schedules_retry_and_recovery_finds_missed_callback(setup):
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    now = datetime.now().astimezone()
    queue = JiangsuSmartEventAutomation(service)
    await queue.dispatch_queue(now=now)
    event = scheduler.events[0]
    execution = SimpleNamespace(execution_id='failure', event_attributes=event.attributes, status='failed',
                                completed_at=now, error_message='worker interrupted')
    scheduler.executions['failure'] = execution
    claim = scheduler.claim_storage.get(scheduler.task.task_id, event.event_id)
    scheduler.claim_storage.mark_status(claim.claim_id, 'failed', execution_id='failure')
    # A restarted scheduler reconciles the terminal claim without needing the original callback.
    await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    card = service.list_tasks()[0]
    assert card['status'] == '执行失败'
    assert card['last_error'] == 'worker interrupted'
    due = datetime.fromisoformat(card['next_retry_at'])
    await queue.dispatch_queue(now=due + timedelta(seconds=1))
    assert len(scheduler.events) == 2
    assert service.list_tasks()[0]['automatic_attempts'] == 2


@pytest.mark.asyncio
async def test_recovery_applies_resumed_execution_with_stale_dispatch_token(setup):
    """重启恢复的执行携带旧 claim 快照 token 时，终态补偿仍应回填结果。"""
    from app.services.task_review import submit_review
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    now = datetime.now().astimezone()
    queue = JiangsuSmartEventAutomation(service)
    await queue.dispatch_queue(now=now)
    event = scheduler.events[0]
    card = service.list_tasks()[0]
    submit_review({'subject_id': 'alarm:1', 'event_id': 'alarm:1', 'category': '智能事件',
        'title': '恢复执行', 'summary': '重启后恢复执行的结论', 'decision': 'needs_action', 'comment': '待核查',
        'checks': [{'name': '核验', 'status': 'pass', 'basis': '日志'}],
        'sections': [{'title': '结论', 'fields': [{'key': 'event_type', 'label': '类型', 'value': '疑似仪器故障'}]}]},
        {'task_id': scheduler.task.task_id, 'execution_id': 'resumed'})
    execution = SimpleNamespace(execution_id='resumed', event_attributes={
        'smart_event_task_id': card['task_id'],
        'smart_event_dispatch_token': 'stale-token-from-first-attempt',
    }, status='success', completed_at=now + timedelta(seconds=30), started_at=now + timedelta(seconds=30))
    scheduler.executions['resumed'] = execution
    claim = scheduler.claim_storage.get(scheduler.task.task_id, event.event_id)
    scheduler.claim_storage.mark_status(claim.claim_id, 'succeeded', execution_id='resumed')

    await queue.dispatch_queue(now=now + timedelta(minutes=1))

    updated = service.list_tasks()[0]
    assert updated['status'] == '已完成'
    judged = service._load_store()['events'][0]['ai_judgment']
    assert judged['execution_id'] == 'resumed'
    assert judged['final_response'] == '重启后恢复执行的结论'


@pytest.mark.asyncio
async def test_late_clues_are_not_consumed_by_old_ai_execution(setup):
    from app.services.task_review import submit_review
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    now = datetime.now().astimezone()
    queue = JiangsuSmartEventAutomation(service)
    await queue.dispatch_queue(now=now)
    sent = scheduler.events[0]
    service._upsert_events([normalize_alarm_event({'id': 2, 'code': 'A', 'alarmtime': '2026-09-10 18:00:00', 'ddRuleType': '供电报警'})])
    submit_review({'subject_id': 'alarm:1', 'event_id': 'alarm:1', 'category': '智能事件',
        'title': '第一轮', 'summary': '原始证据结论', 'decision': 'needs_action', 'comment': '待核查',
        'checks': [{'name': '核验', 'status': 'pass', 'basis': '日志'}],
        'sections': [{'title': '结论', 'fields': [{'key': 'event_type', 'label': '类型', 'value': '疑似仪器故障'}]}]},
        {'task_id': scheduler.task.task_id, 'execution_id': 'success'})
    execution = SimpleNamespace(execution_id='success', event_attributes=sent.attributes, status='success', completed_at=now)
    service.apply_task_execution('alarm:1', scheduler.task, execution)
    event = service._load_store()['events'][0]
    assert event['judged_clue_ids'] == ['alarm:1:alarm']
    assert event['pending_delta']['clue_ids'] == ['alarm:2:alarm']
    claim = scheduler.claim_storage.get(scheduler.task.task_id, 'alarm:1')
    scheduler.claim_storage.mark_status(claim.claim_id, 'succeeded', execution_id='success')
    await service.collect_event_evidence('alarm:1')
    assert (await queue.dispatch_queue(now=now))['deferred'] == 1
    assert len(scheduler.events) == 1
    assert not service.list_tasks()[-1].get('automatic_attempts')
    await queue.dispatch_queue(now=now + timedelta(minutes=21))
    assert len(scheduler.events) == 2
    assert scheduler.events[-1].payload['continuity_context']['new_clue_count'] == 1


@pytest.mark.asyncio
async def test_scan_recovers_yesterday_clues_and_refreshes_unchanged_open_evidence(setup, monkeypatch):
    service, evidence, _ = setup
    service.save_config({'auto_ai_enabled': False})
    await seed(service, [(1, 'A'), (2, 'archived')])
    store = service._load_store()
    store['events'][1]['archived'] = True
    store['events'][1]['event_status'] = '已归档'
    store['events'][0].pop('evidence_checked_at', None)
    service._save_store(store)
    scans, days = [], []
    rules = []
    async def scan(**kwargs):
        scans.append(kwargs)
        service._upsert_events([normalize_alarm_event({'id': 3, 'code': 'A', 'alarmtime': '2026-09-10 19:00:00'})])
        return {'stored_event_count': 2}
    async def compliance(**kwargs):
        days.append(kwargs['date'])
        return {'status': 'synced'}
    async def rule_clues(**kwargs):
        rules.append(kwargs)
        return {'status': 'success', 'errors': []}
    monkeypatch.setattr(service, 'sync_alarm_events', scan)
    monkeypatch.setattr(service, 'sync_compliance_clues', compliance)
    monkeypatch.setattr(service, 'sync_rule_clue_events', rule_clues)
    evidence.calls.clear()
    now = datetime.fromisoformat('2026-09-11T00:05:00+08:00')
    automation = JiangsuSmartEventAutomation(service)
    await automation.tick(now=now)
    assert scans[0]['start_time'] == '2026-09-10T00:05:00+08:00'
    assert scans[0]['end_time'] == now.isoformat()
    assert days == ['2026-09-10', '2026-09-11']
    assert rules and rules[0]['lookback_hours'] == 24
    assert evidence.calls == ['alarm:1']
    await automation.tick(now=now + timedelta(minutes=1))
    assert len(scans) == 1
    assert service._load_store()['events'][0]['clue_count'] == 2


@pytest.mark.asyncio
async def test_auto_disabled_and_archived_events_never_dispatch(setup):
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    service.save_config({'auto_ai_enabled': False})
    queue = JiangsuSmartEventAutomation(service)
    now = datetime.now().astimezone()
    assert (await queue.dispatch_queue(now=now))['status'] == 'disabled'
    service.save_config({'auto_ai_enabled': True})
    store = service._load_store()
    store['events'][0]['archived'] = True
    store['events'][0]['event_status'] = '已归档'
    service._save_store(store)
    assert (await queue.dispatch_queue(now=now))['dispatched'] == 0
    assert scheduler.events == []


@pytest.mark.asyncio
async def test_review_reject_rerun_dispatches_even_when_auto_ai_disabled(setup):
    service, evidence, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    event = store['events'][0]
    event['ai_event_type'] = '数据异常待研判'
    event['event_status'] = '待复核'
    for card in store.get('tasks', []):
        if card.get('event_id') == event['event_id']:
            card['status'] = '已完成'
    service._save_store(store)

    service.save_config({'auto_ai_enabled': False})
    card = service.queue_review_reject_feedback(
        event['event_id'], feedback='真实外界环境污染',
        actor={'user_id': '1', 'username': 'tester'},
        human_decision={'action': 'reject', 'comment': '真实外界环境污染'},
    )
    assert card is not None
    assert card['continuity']['feedback']['source'] == 'review_reject'

    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['status'] != 'disabled'
    assert result['dispatched'] == 1
    assert [item.event_id for item in scheduler.events] == [event['event_id']]


@pytest.mark.asyncio
async def test_frozen_alarm_sync_dispatches_human_rerun_without_fetching(setup, monkeypatch):
    service, evidence, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    event = store['events'][0]
    event['ai_event_type'] = '数据异常待研判'
    event['event_status'] = '待复核'
    for card in store.get('tasks', []):
        if card.get('event_id') == event['event_id']:
            card['status'] = '已完成'
    service._save_store(store)
    service.save_config({'auto_ai_enabled': False})
    service.queue_review_reject_feedback(
        event['event_id'], feedback='真实外界环境污染',
        actor={'user_id': '1', 'username': 'tester'},
        human_decision={'action': 'reject', 'comment': '真实外界环境污染'},
    )
    fetched_before = list(evidence.calls)
    monkeypatch.setenv('JIANGSU_DEMO_FREEZE_DATE', '2026-09-10')
    from app.fetchers.jiangsu_smart_event_alarm_sync import JiangsuSmartEventAlarmSyncFetcher

    result = await JiangsuSmartEventAlarmSyncFetcher(service=service).fetch_and_store()
    assert result.get('demo_freeze') is True
    assert [item.event_id for item in scheduler.events] == [event['event_id']]
    assert evidence.calls == fetched_before  # 冻结期间不抓新数据


@pytest.mark.parametrize('values', [{'ai_max_retries': -1}, {'ai_max_concurrency': 0},
    {'rescan_lookback_hours': 1000}, {'auto_ai_enabled': 'false'}])
def test_invalid_automation_config_is_rejected(setup, values):
    with pytest.raises(ValueError):
        setup[0].save_config(values)


@pytest.mark.asyncio
async def test_late_callback_from_previous_attempt_cannot_fail_current_attempt(setup):
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    queue = JiangsuSmartEventAutomation(service)
    now = datetime.now().astimezone()
    await queue.dispatch_queue(now=now)
    previous = scheduler.events[0]
    failure = SimpleNamespace(execution_id='first-failure', event_attributes=previous.attributes,
                              status='failed', completed_at=now, error_message='first failed')
    service.apply_task_execution('alarm:1', scheduler.task, failure)
    due = datetime.fromisoformat(service.list_tasks()[0]['next_retry_at'])
    claim = scheduler.claim_storage.get(scheduler.task.task_id, 'alarm:1')
    scheduler.claim_storage.mark_status(claim.claim_id, 'failed')
    await queue.dispatch_queue(now=due + timedelta(seconds=1))
    before = service.store_path.read_bytes()
    service.apply_task_execution('alarm:1', scheduler.task, SimpleNamespace(
        execution_id='old-delayed-callback', event_attributes=previous.attributes,
        status='failed', completed_at=now, error_message='stale'))
    assert service.store_path.read_bytes() == before
    assert service.list_tasks()[0]['status'] == '执行中'
    assert service.list_tasks()[0]['automatic_attempts'] == 2


@pytest.mark.asyncio
async def test_automation_lock_skips_overlapping_worker_tick(setup):
    import fcntl
    service, _, _ = setup
    service.store_path.parent.mkdir(parents=True, exist_ok=True)
    with (service.store_path.parent / '.automation.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert (await JiangsuSmartEventAutomation(service).tick())['status'] == 'already_running'


@pytest.mark.asyncio
async def test_watermark_blocks_history_but_dispatches_new_events(setup):
    """任务启动水位线之前发生的历史事件不自动研判，之后的事件照常派发。"""
    service, _, scheduler = setup
    store = service._load_store()
    store.setdefault('automation', {}).update({'ai_auto_start_at': '2026-09-15T00:00:00+08:00',
                                               'ai_auto_task_enabled': True, 'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    service._upsert_events([
        normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '仪器报警'}),
        normalize_alarm_event({'id': 2, 'code': 'B', 'alarmtime': '2026-09-20 08:00:00', 'ddRuleType': '仪器报警'}),
    ])
    store = service._load_store()
    await service._collect_event_evidence(store, store['events'])
    # 水位线之前的事件入库时不建卡；已有的历史卡（如之前积压）保持待执行、不被派发
    store = service._load_store()
    store['tasks'].append(service._create_ai_task(store['events'][0]))
    service._save_store(store)
    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert [event.event_id for event in scheduler.events] == ['alarm:2']
    assert result['stock_blocked'] == 1
    statuses = {card['event_id']: card['status'] for card in service.list_tasks()}
    assert statuses['alarm:1'] == '待执行'
    assert statuses['alarm:2'] == '执行中'


@pytest.mark.asyncio
async def test_watermark_skips_card_creation_for_history_events(setup):
    """历史事件入库时不再自动建卡（告警回扫补录不产生幽灵待执行卡）。"""
    service, _, scheduler = setup
    store = service._load_store()
    store.setdefault('automation', {}).update({'ai_auto_start_at': '2026-09-15T00:00:00+08:00',
                                               'ai_auto_task_enabled': True, 'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '仪器报警'})])
    store = service._load_store()
    await service._collect_event_evidence(store, store['events'])
    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['dispatched'] == 0
    assert scheduler.events == []
    assert service.list_tasks() == []


def test_watermark_lets_buckets_created_after_restart_through():
    """重启后才建桶的告警不算历史：只放宽从未研判、且告警仍落在回扫窗口内的新桶。"""
    watermark = datetime.fromisoformat('2026-12-27T01:35:00+08:00')

    def bucket(**fields):
        # 告警 01:00 发生、01:35 重启、02:01 整点扫描才建桶
        return {'event_id': 'alarm:1', 'event_status': '未研判', 'event_start_time': '2026-12-27T01:00:00+08:00',
                'created_at': '2026-12-27T02:01:00+08:00', **fields}

    assert auto_dispatch_eligible(bucket(), watermark) is True
    # 回扫窗口之外的补录仍是历史；窗口取配置
    assert auto_dispatch_eligible(bucket(event_start_time='2026-12-25T01:00:00+08:00'), watermark) is False
    assert auto_dispatch_eligible(bucket(event_start_time='2026-12-26T22:00:00+08:00'), watermark,
                                  lookback_hours=2) is False
    # 已研判的桶不走这条放宽，仍按同日增量的口径
    judged = bucket(ai_judgment={'final_response': '已有结论', 'execution_id': 'e'})
    assert auto_dispatch_eligible(judged, watermark) is False
    # 重启前就存在的桶、没有建桶时间的桶：口径不变
    assert auto_dispatch_eligible(bucket(created_at='2026-12-27T01:00:00+08:00'), watermark) is False
    assert auto_dispatch_eligible({'event_id': 'alarm:1', 'event_start_time': '2026-12-27T01:00:00+08:00'},
                                  watermark) is False
    assert auto_dispatch_eligible(bucket(), None) is True


def test_watermark_lets_new_alarms_on_unjudged_buckets_through():
    """重启前就在、尚未研判的事件在重启后才并入新的平台告警：仍是在办事件（2026-12-27 溧水党校 alarm:193484）。"""
    watermark = datetime.fromisoformat('2026-12-27T13:38:03+08:00')

    def bucket(alarms, **fields):
        return {'event_id': 'alarm:193484', 'event_status': '未研判',
                'event_start_time': '2026-12-27T00:00:00+08:00', 'created_at': '2026-12-27T01:00:29+08:00',
                'clue_tags': [{'tag_id': f'alarm:{number}:alarm', 'tag_source': '子站报警',
                               'tag_name': '仪器状态超上下限报警', 'tag_start_time': f'2026-12-27T{hour:02d}:00:00+08:00'}
                              for number, hour in alarms], **fields}

    mixed = bucket([(1, 13), (2, 5), (3, 0)])
    mixed["clue_tags"][1]["tag_start_time"] = None
    mixed["clue_tags"][2]["tag_start_time"] = "invalid"
    assert auto_dispatch_eligible(mixed, watermark) is True
    mixed["clue_tags"].pop(0)
    assert auto_dispatch_eligible(mixed, watermark) is False
    # 只有重启前一小时以外的告警：仍是历史存量
    assert auto_dispatch_eligible(bucket([(193484, 0), (193532, 5)]), watermark) is False
    # 重启前 13:00 的告警到重启后的扫描才并入：在办
    assert auto_dispatch_eligible(bucket([(193484, 0), (193604, 13)]), watermark) is True
    # 晚于水位线的告警自然也算
    assert auto_dispatch_eligible(bucket([(193484, 0), (193700, 14)]), watermark) is True
    # 质控等派生线索不算平台告警
    qc = {'tag_id': 'alarm:qc-x:alarm', 'tag_source': '质控检查', 'tag_name': '质控不合格',
          'tag_start_time': '2026-12-27T14:00:00+08:00'}
    assert auto_dispatch_eligible(bucket([(193484, 0)], clue_tags=[qc]), watermark) is False
    # 已研判的事件不走这条，仍按同日增量的口径
    judged = bucket([(193484, 0), (193604, 13)], ai_judgment={'final_response': '已有结论', 'execution_id': 'e'})
    assert auto_dispatch_eligible(judged, watermark) is False


@pytest.mark.asyncio
async def test_watermark_still_dispatches_human_feedback_cards(setup):
    """历史事件的人工反馈/审核退回增量卡不受水位线限制。"""
    service, _, scheduler = setup
    store = service._load_store()
    store.setdefault('automation', {}).update({'ai_auto_start_at': '2026-09-15T00:00:00+08:00',
                                               'ai_auto_task_enabled': True, 'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A', 'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '仪器报警'})])
    store = service._load_store()
    await service._collect_event_evidence(store, store['events'])
    event = store['events'][0]
    event['ai_event_type'] = '数据异常待研判'
    event['event_status'] = '待复核'
    # 审核退回发生在已研判事件上：补一张历史已完成卡作为增量基线
    done = service._create_ai_task(event)
    done['status'] = '已完成'
    store['tasks'].append(done)
    service._save_store(store)
    service.queue_review_reject_feedback(
        event['event_id'], feedback='真实外界环境污染',
        actor={'user_id': '1', 'username': 'tester'},
        human_decision={'action': 'reject', 'comment': '真实外界环境污染'},
    )
    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['dispatched'] == 1
    assert [item.event_id for item in scheduler.events] == [event['event_id']]


@pytest.mark.asyncio
async def test_enabling_task_rebaselines_watermark_to_now(setup):
    """停用转启用视为一次启动：水位线重置为当前时刻，此前事件转为历史。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    state = store['automation']
    state.pop('ai_auto_start_at', None)
    state['ai_auto_task_enabled'] = False
    service._save_store(store)
    now = datetime.now().astimezone()
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    state = service._load_store()['automation']
    assert state['ai_auto_task_enabled'] is True
    assert parse_time(state['ai_auto_start_at']) >= now - timedelta(seconds=5)
    assert scheduler.events == []
    assert result['stock_blocked'] == 1
    cards = service.list_tasks()
    assert len(cards) == 1 and cards[0]['status'] == '待执行'


@pytest.mark.asyncio
async def test_worker_restart_rebaselines_watermark(setup):
    """Worker 重启（boot_id 变化）视为一次启动，重启前未研判的事件转为历史。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    store['automation']['ai_auto_boot_id'] = 'dead-boot-from-previous-process'
    service._save_store(store)
    now = datetime.now().astimezone()
    await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    state = service._load_store()['automation']
    assert state['ai_auto_boot_id'] == _PROCESS_BOOT_ID
    assert parse_time(state['ai_auto_start_at']) >= now - timedelta(seconds=5)
    assert scheduler.events == []
    cards = service.list_tasks()
    assert len(cards) == 1 and cards[0]['status'] == '待执行'


@pytest.mark.asyncio
async def test_worker_restart_keeps_retrying_failed_automatic_cards(setup):
    """已尝试失败、尚有重试次数的自动卡不因重启水位线被永久拦截。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    store['automation']['ai_auto_boot_id'] = 'dead-boot-from-previous-process'
    card = store['tasks'][0]
    now = datetime.now().astimezone()
    card.update({
        'automatic_attempts': 2, 'status': '执行失败', 'last_error': 'AI 未成功提交有效研判结果',
        'last_attempt_at': (now - timedelta(minutes=5)).isoformat(),
        'next_retry_at': (now - timedelta(minutes=1)).isoformat(),
    })
    service._save_store(store)
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['stock_blocked'] == 0
    assert [event.event_id for event in scheduler.events] == ['alarm:1']
    assert result['dispatched'] == 1
    updated = service.list_tasks()[0]
    assert updated['status'] == '执行中' and updated['automatic_attempts'] == 3
    sent = scheduler.events[0]
    assert sent.payload['judgment_attempt'] == 3
    assert 'file_unchanged' in sent.payload['retry_instruction']
    from app.services.jiangsu_smart_event_store import read_dispatch
    frozen = read_dispatch(service.packages.root, sent.event_id, sent.attributes)
    assert frozen['card']['dispatch_token'] == updated['dispatch_token']
    assert frozen['card']['input_clue_ids'] == updated['input_clue_ids']


@pytest.mark.asyncio
async def test_worker_restart_does_not_revive_stale_failed_history_cards(setup):
    """数周前遗留的失败卡即使未耗尽重试，也不因重启被重新派发。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    store['automation']['ai_auto_boot_id'] = 'dead-boot-from-previous-process'
    card = store['tasks'][0]
    now = datetime.now().astimezone()
    card.update({
        'automatic_attempts': 2, 'status': '执行失败', 'retry_exhausted': False,
        'last_attempt_at': (now - timedelta(days=7)).isoformat(),
        'next_retry_at': (now - timedelta(days=7) + timedelta(minutes=10)).isoformat(),
    })
    service._save_store(store)
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['stock_blocked'] == 1
    assert scheduler.events == []


@pytest.mark.asyncio
async def test_worker_restart_still_blocks_never_attempted_history_cards(setup):
    """从未尝试过的历史待执行卡仍按存量拦截，不受重试续跑规则影响。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    store = service._load_store()
    store['automation']['ai_auto_boot_id'] = 'dead-boot-from-previous-process'
    service._save_store(store)
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=datetime.now().astimezone())
    assert result['stock_blocked'] == 1
    assert scheduler.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize('alarm_push', [False, True])
async def test_worker_restart_still_judges_alarms_scanned_in_after_restart(setup, alarm_push):
    """重启前发生、重启后才被整点扫描建出的新桶照常建卡研判（2026-12-27 江宁九龙湖 alarm:193491）。

    告警通知开启后建卡推迟到派发前的告警判定，两种口径都要能建出卡。
    """
    service, _, scheduler = setup
    if alarm_push:
        service.save_config({'alarm_push_enabled': True})
    now = datetime.now().astimezone()
    alarm = now - timedelta(hours=4)
    store = service._load_store()
    # 重启把水位线拨到告警之后；整点扫描随后才建桶
    store.setdefault('automation', {}).update({'ai_auto_start_at': (now - timedelta(hours=3)).isoformat(),
                                               'ai_auto_task_enabled': True, 'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    service._upsert_events([normalize_alarm_event({'id': 1, 'code': 'A',
        'alarmtime': alarm.strftime('%Y-%m-%d %H:%M:%S'), 'ddRuleType': '仪器报警'})])
    store = service._load_store()
    await service._collect_event_evidence(store, store['events'])
    if alarm_push:
        store = service._load_store()
        store['alarm_push_state'] = {'alarm_notifications': {
            'alarm:1:alarm': {'status': 'pending', 'at': alarm.isoformat(), 'wait_from': now.isoformat()}}}
        service._save_store(store)
    result = await JiangsuSmartEventAutomation(service).dispatch_queue(now=now)
    assert result['stock_blocked'] == 0
    assert [event.event_id for event in scheduler.events] == ['alarm:1']
    assert [card['status'] for card in service.list_tasks()] == ['执行中']



@pytest.mark.asyncio
async def test_alarm_notice_maintenance_and_repeat(monkeypatch, tmp_path):
    """研判与推送同一口径：静默/重复的告警不推送也不触发研判，其余告警等研判出结果再推送。"""
    from datetime import datetime, timedelta
    from app.services import jiangsu_smart_event_notifications as n

    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    store = {"events": [], "tasks": []}

    class Service:
        async def aload_store(self):
            return store

        async def asave_store(self, value):
            assert value is store

        def _needs_event_evidence(self, event):
            return False

    async def resolve(site):
        return {"ok": True, "group_name": "测试组"}

    monkeypatch.setattr(n.dispatch_routing, "resolve_station_group", resolve)
    queue = n.wechat_push_queue
    enqueue = queue.enqueue_wechat_message
    monkeypatch.setattr(queue, "enqueue_wechat_message", lambda *a, **kw: enqueue(*a, **kw, root=tmp_path))
    cfg = {"auto_dispatch_enabled": True, "rescan_lookback_hours": 24,
           "alarm_push_start": (now - timedelta(days=1)).isoformat()}
    assert (await n.classify_alarms(Service(), now, cfg))["status"] == "disabled"
    assert (await n.notify(Service(), now, cfg))["status"] == "disabled"
    cfg["alarm_push_enabled"] = True
    rows = [{"timePoint": now.isoformat(), "code": "A", "sO2_Mark": "M",
             "o3_Mark": "Lsp", "StationTemp_Mark": "D"}]
    from app.services.jiangsu_smart_event_marks import maintenance_index
    marks = maintenance_index({"sources": {"monitoring": {"data": {
        "station_hour": {"success": True, "data": rows}}}}}, "A")
    tags = []
    event = {"event_id": "ev", "site_id": "A", "evidence_checked_at": now.isoformat(),
             "operation_marks": marks, "clue_tags": tags, "ai_data_impact": "无数据影响"}
    store["events"].append(event)
    # 覆盖这些告警的研判在途
    store["tasks"].append({"task_id": "t", "event_id": "ev", "task_type": "ai_judgment", "status": "执行中"})

    def add(idx, obj, rule=n.INSTRUMENT, minute=0):
        tags.append({"tag_id": str(idx), "tag_source": "子站报警", "tag_category": "报警",
                     "tag_name": rule, "tag_display_text": f"报警：{rule}（{obj}-采样流量的值为{idx}）",
                     "tag_start_time": (now + timedelta(minutes=minute)).isoformat()})

    add(1, "SO2")
    add(2, "O3")
    add(3, "O3")
    add(4, "SO2、O3", "断数报警")
    add(8, "SO2", "断数报警")
    add(5, "CO", "偏差报警")
    result = await n.classify_alarms(Service(), now, cfg)
    assert result["classified"] == {"maintenance": 2, "repeat": 0, "pending": 3}
    history = store["alarm_push_state"]["alarm_notifications"]
    assert history["1"]["status"] == history["8"]["status"] == "maintenance"
    assert history["1"]["reason"] == "maintenance"
    assert [tag_id for tag_id, entry in history.items() if entry["status"] == "pending"] == ["2", "3", "4"]
    assert "5" not in history
    # 闸门：只有静默告警的事件不研判；已研判事件的待消化线索去掉静默/重复告警后再判断
    history["9"] = {"status": "repeat", "reason": "repeat", "at": now.isoformat()}
    gate = n.AlarmGate(store)
    silent, audible = [tags[0], tags[4]], [tags[1]]
    assert not gate.wants({"event_id": "ev", "clue_tags": silent})
    assert gate.wants({"event_id": "ev", "clue_tags": silent + audible})
    judged = {"event_id": "ev", "clue_tags": tags, "ai_judgment": {"final_response": "结论"}}
    assert not gate.normalize(judged)
    judged["pending_delta"] = {"clue_ids": ["1", "9"], "marked_at": now.isoformat()}
    assert gate.normalize(judged) and "pending_delta" not in judged
    judged["pending_delta"] = {"clue_ids": ["1", "9", "2"], "evidence_changed": True}
    assert gate.normalize(judged) and judged["pending_delta"] == {"clue_ids": ["2"], "evidence_changed": True}
    judged["pending_delta"] = {"clue_ids": ["1"], "evidence_changed": True}
    assert gate.normalize(judged) and judged["pending_delta"] == {"clue_ids": [], "evidence_changed": True}
    assert gate.wants(judged)
    # 研判未出结果：不发
    assert not (await n.notify(Service(), now, cfg))["outcomes"]
    assert not queue.list_pending_messages(root=tmp_path)
    # 覆盖 2、3、4 的那一轮研判完成：一个事件一条消息，正文是研判结论
    event.update({"judged_clue_ids": ["2", "3", "4"], "ai_judgment": {"execution_id": "e"},
                  "ai_structured_judgment": {"work_order_content": "O3 采样流量异常，小时数据受影响，疑似采样泵故障。"}})
    store["tasks"].clear()
    result = await n.notify(Service(), now, cfg)
    assert len(result["outcomes"]) == 1 and result["outcomes"][0]["judgment"] == "success"
    assert history["2"]["message_id"] == history["3"]["message_id"] == history["4"]["message_id"]
    # 推送节点需要的记账：目标群、合并条数、入队时间；群消息里的时间用 月-日 时:分
    assert history["2"]["group"] == "测试组" and history["2"]["count"] == 3 and history["2"]["queued_at"]
    message, = queue.list_pending_messages(root=tmp_path)
    assert message["text"].splitlines() == [
        "【智能事件告警】A", f"{now:%m-%d %H:%M} · 本次合并 3 条",
        "O3 采样流量异常，小时数据受影响，疑似采样泵故障。"]
    add(6, "O3", minute=1)
    add(7, "SO2", minute=60)
    await n.classify_alarms(Service(), now + timedelta(hours=1), cfg)
    assert history["6"]["status"] == history["6"]["reason"] == "repeat"
    assert history["7"]["status"] == "pending"
    # 7 没被任何一轮研判覆盖、也没有研判卡在排队：先发告警原文并在消息里注明
    result = await n.notify(Service(), now + timedelta(hours=1), cfg)
    assert result["outcomes"][0]["judgment"] == "unavailable"
    fallback, = [item["text"] for item in queue.list_pending_messages(root=tmp_path) if "尚未研判" in item["text"]]
    assert fallback.splitlines() == [
        "【智能事件告警】A", f"{now + timedelta(hours=1):%m-%d %H:%M} · 本次合并 1 条",
        "尚未研判，以下为告警原文", "报警：仪器状态超上下限报警（SO2-采样流量的值为7）"]
    assert history["7"]["status"] == "queued"
    # 已入队的不再重发
    assert not (await n.notify(Service(), now + timedelta(hours=1), cfg))["outcomes"]
    assert len(queue.list_pending_messages(root=tmp_path)) == 2
    assert "event_status" not in event


@pytest.mark.asyncio
async def test_late_judgment_follows_up_fallback_push(monkeypatch, tmp_path):
    """告警先按兜底口径处理（发过原文、质控线因无研判被过滤），研判随后才完成：补发一次结论。"""
    from app.services import jiangsu_smart_event_notifications as n

    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    tags = [
        {"tag_id": "7", "tag_source": "子站报警", "tag_category": "报警", "tag_name": n.INSTRUMENT,
         "tag_display_text": f"报警：{n.INSTRUMENT}（SO2-采样流量的值为7）", "tag_start_time": now.isoformat()},
        {"tag_id": "q", "tag_source": "子站报警", "tag_category": "报警", "tag_name": n.QC_RULE_LABEL,
         "tag_display_text": "报警：质控不合格（O3 跨度检查）", "tag_start_time": now.isoformat()},
    ]
    event = {"event_id": "ev", "site_id": "A", "clue_tags": tags, "judged_clue_ids": ["7", "q"],
             "ai_judgment": {"final_response": "结论", "completed_at": now.isoformat()},
             "ai_structured_judgment": {"work_order_content": "SO2 采样泵故障，小时数据不受影响。"},
             "ai_data_impact": "无数据影响", "ai_suggested_level": "P2"}
    history = {"7": {"status": "queued", "judgment": "unavailable", "at": now.isoformat(), "message_id": "wx-old"},
               "q": {"status": "filtered", "reason": "qc_judgment_unavailable", "at": now.isoformat()}}
    store = {"events": [event], "tasks": [], "alarm_push_state": {"alarm_notifications": history}}

    class Service:
        async def aload_store(self):
            return store

        async def asave_store(self, value):
            assert value is store

    async def resolve(site):
        return {"ok": True, "group_name": "测试组"}

    monkeypatch.setattr(n.dispatch_routing, "resolve_station_group", resolve)
    queue = n.wechat_push_queue
    enqueue = queue.enqueue_wechat_message
    monkeypatch.setattr(queue, "enqueue_wechat_message", lambda *a, **kw: enqueue(*a, **kw, root=tmp_path))
    cfg = {"alarm_push_enabled": True, "rescan_lookback_hours": 24}

    # 质控线没到 P1/有数据影响的门槛：改记口径、不补发；仪器线补发结论并在消息里注明
    result = await n.notify(Service(), now, cfg)
    assert len(result["outcomes"]) == 1 and result["outcomes"][0]["judgment"] == "success"
    assert result["outcomes"][0]["count"] == 1
    assert history["q"]["status"] == "filtered" and history["q"]["reason"] == "qc_not_p1_or_impact"
    message, = queue.list_pending_messages(root=tmp_path)
    assert message["text"].splitlines() == [
        "【智能事件告警】A", f"{now:%m-%d %H:%M} · 本次合并 1 条 · 研判结论（补充前条告警原文）",
        "SO2 采样泵故障，小时数据不受影响。"]
    assert history["7"]["status"] == "queued" and history["7"]["judgment"] == "success"
    assert history["7"]["follow_up"] == "sent" and history["7"]["reason"] is None
    # 补发过的不再重复
    assert not (await n.notify(Service(), now, cfg))["outcomes"]

    # 原文已发过的质控线未达门槛：保留那条消息的记账，只记一笔，之后不再重试
    history["q"] = {"status": "queued", "judgment": "unavailable", "at": now.isoformat(), "message_id": "wx-q"}
    assert not (await n.notify(Service(), now, cfg))["outcomes"]
    assert history["q"]["status"] == "queued" and history["q"]["message_id"] == "wx-q"
    assert history["q"]["follow_up"] == "qc_not_p1_or_impact"
    assert not (await n.notify(Service(), now, cfg))["outcomes"]

    # 当时被过滤、研判结论是 P1：质控线连同补发
    event["ai_suggested_level"] = "P1"
    history["q"] = {"status": "filtered", "reason": "qc_judgment_unavailable", "at": now.isoformat()}
    result = await n.notify(Service(), now, cfg)
    assert result["outcomes"][0]["judgment"] == "success" and result["outcomes"][0]["count"] == 1
    assert history["q"]["judgment"] == "success"

    # 研判不是回扫窗口内完成的（存量）：不回填
    event["ai_judgment"] = {"final_response": "结论", "completed_at": (now - timedelta(days=2)).isoformat()}
    history["7"] = {"status": "queued", "judgment": "unavailable", "at": now.isoformat(), "message_id": "wx-old"}
    assert not (await n.notify(Service(), now, cfg))["outcomes"]


def test_alarm_push_falls_back_when_judgment_fails_or_stalls():
    """研判重试用尽发告警原文并注明；研判卡住超过等待上限同样先发，不让告警在群里缺席。"""
    from datetime import datetime, timedelta
    from app.services import jiangsu_smart_event_notifications as n

    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    entries = {"t1": {"at": now.isoformat(), "wait_from": now.isoformat(), "status": "pending"}}
    event = {"event_id": "ev", "clue_tags": [{"tag_id": "t1"}]}
    card = {"task_id": "t", "event_id": "ev", "task_type": "ai_judgment", "status": "执行失败",
            "retry_exhausted": True, "next_retry_at": None}
    assert n.readiness(event, [card], entries, now) == "failed"
    # 还会重试：继续等；等超过上限先发
    card.update({"retry_exhausted": False, "next_retry_at": (now + timedelta(minutes=5)).isoformat()})
    assert n.readiness(event, [card], entries, now) is None
    assert n.readiness(event, [card], entries, now + n.JUDGMENT_WAIT) is None
    assert n.readiness(event, [card], entries, now + n.JUDGMENT_WAIT + timedelta(minutes=1)) == "timeout"
    card["status"] = "执行中"
    assert n.readiness(event, [card], entries, now) is None
    # 自动研判没排上队（如水位线前的存量事件）：不空等
    assert n.readiness(event, [], entries, now) == "unavailable"
    # 覆盖它的研判已完成：发结论，不受仍在排队的下一轮影响
    event["judged_clue_ids"] = ["t1"]
    assert n.readiness(event, [card], entries, now) == "success"
    event["pending_delta"] = {"clue_ids": ["t1"]}
    assert n.readiness(event, [card], entries, now) is None


def test_alarm_digest_folds_repeated_rules():
    """没有研判结论时：一条告警给原文，多条按规则归并计数并附最新一条，不堆重复文字。"""
    from app.services.jiangsu_smart_event_notifications import alarm_digest

    def tag(idx, rule, minute):
        return {"tag_id": str(idx), "tag_name": rule, "tag_display_text": f"报警：{rule}（PM10 采样流量 {minute}）",
                "tag_start_time": minute}

    one = tag(1, "断数报警", "10:00")
    assert alarm_digest([one]) == "报警：断数报警（PM10 采样流量 10:00）"
    many = [tag(idx, "仪器状态超上下限报警", f"1{idx}:00") for idx in range(5)] + [tag(9, "断数报警", "16:00")]
    assert alarm_digest(many) == (
        "仪器状态超上下限报警×5、断数报警，最新一条：报警：断数报警（PM10 采样流量 16:00）")


def test_alarm_message_body_prefers_work_order_content():
    from app.services.jiangsu_smart_event_notifications import message_body

    fallback = "报警：仪器状态超上下限报警（采样流量低）"
    judged = {"ai_structured_judgment": {"work_order_content": "采样流量异常，小时数据受影响，疑似采样泵故障。"},
              "ai_judgment": {"execution_id": "e"}}
    assert message_body(judged, fallback) == "采样流量异常，小时数据受影响，疑似采样泵故障。"
    noted = {"ai_judgment": {"execution_id": "e"}, "ai_diagnosis_note": "判疑似仪器故障、无数据影响"}
    assert message_body(noted, fallback) == "判疑似仪器故障、无数据影响"
    assert message_body({"ai_structured_judgment": {}, "ai_diagnosis_note": "无研判"}, fallback) == fallback
    # 推送只在覆盖这批告警的研判完成后发生：后来别的线索待消化，不影响这一轮的结论作正文
    later = {"ai_structured_judgment": {"work_order_content": "本轮结论"}, "pending_delta": {"clue_ids": ["t2"]}}
    assert message_body(later, fallback) == "本轮结论"


@pytest.mark.asyncio
async def test_suppressed_alarms_do_not_trigger_judgment(setup):
    """告警通知开启后：同步不再当场建卡，静默/重复的告警不建卡、不派发；人工建的卡不受影响。"""
    service, evidence, scheduler = setup
    service.save_config({'alarm_push_enabled': True})
    await seed(service, [(1, 'quiet'), (2, 'loud'), (3, 'later')])
    # 是否触发研判要等证据刷新后的告警判定：同步时只落事件与线索
    assert service.list_tasks() == []
    store = service._load_store()
    events = {event['site_id']: event for event in store['events']}
    quiet, loud, later = (events[name]['clue_tags'][0]['tag_id'] for name in ('quiet', 'loud', 'later'))
    store['alarm_push_state'] = {'alarm_notifications': {
        quiet: {'status': 'maintenance', 'reason': 'maintenance', 'at': '2026-09-10T08:00:00+08:00'},
        later: {'status': 'repeat', 'reason': 'repeat', 'at': '2026-09-10T08:00:00+08:00'},
        loud: {'status': 'pending', 'at': '2026-09-10T08:00:00+08:00', 'wait_from': '2026-09-10T09:00:00+08:00'},
    }}
    service._save_store(store)
    now = datetime.now().astimezone()
    automation = JiangsuSmartEventAutomation(service)
    result = await automation.dispatch_queue(now=now)
    assert result['dispatched'] == 1
    assert [event.event_id for event in scheduler.events] == ['alarm:2']
    assert [card['event_id'] for card in service.list_tasks()] == ['alarm:2']

    # 通知开启前留下的待执行卡：告警已静默就取消，不再执行
    ghost = service._create_ai_task(events['quiet'])
    store = service._load_store()
    store['tasks'].append(ghost)
    service._save_store(store)
    await automation.dispatch_queue(now=now)
    assert [event.event_id for event in scheduler.events] == ['alarm:2']
    cancelled, = [card for card in service.list_tasks() if card['task_id'] == ghost['task_id']]
    assert cancelled['status'] == '已取消' and cancelled['cancel_reason'] == 'alarm_suppressed'

    # 人工动作（手动重判）建的卡不经过告警闸门
    manual = service._create_ai_task(events['quiet'], actor={'user_id': 'reviewer', 'username': '审核员'})
    store = service._load_store()
    store['tasks'].append(manual)
    service._save_store(store)
    await automation.dispatch_queue(now=now)
    assert [event.event_id for event in scheduler.events] == ['alarm:2', 'alarm:1']

    # 已研判事件：待消化线索只有重复告警时不补判；混有未抑制告警时只按后者建增量卡
    store = service._load_store()
    target = next(event for event in store['events'] if event['event_id'] == 'alarm:3')
    target['ai_judgment'] = {'final_response': '已有结论', 'execution_id': 'e', 'completed_at': '2026-09-10T09:00:00+08:00'}
    target['judged_clue_ids'] = [later]
    target['pending_delta'] = {'clue_ids': [later], 'marked_at': now.isoformat(), 'updated_at': now.isoformat()}
    done = service._create_ai_task(target)
    done['status'] = '已完成'
    store['tasks'].append(done)
    service._save_store(store)
    result = await automation.dispatch_queue(now=now)
    assert result['dispatched'] == 0
    assert 'pending_delta' not in next(event for event in service._load_store()['events'] if event['event_id'] == 'alarm:3')
    assert len(service.list_tasks()) == 4
    store = service._load_store()
    target = next(event for event in store['events'] if event['event_id'] == 'alarm:3')
    store['alarm_push_state']['alarm_notifications']['alarm:3:new'] = {'status': 'pending', 'at': now.isoformat()}
    target['pending_delta'] = {'clue_ids': [later, 'alarm:3:new'], 'marked_at': now.isoformat(), 'updated_at': now.isoformat()}
    service._save_store(store)
    result = await automation.dispatch_queue(now=now)
    assert result['dispatched'] == 0 and result['deferred'] == 1
    stored = next(event for event in service._load_store()['events'] if event['event_id'] == 'alarm:3')
    assert stored['pending_delta']['clue_ids'] == ['alarm:3:new']
    incremental, = [card for card in service.list_tasks() if card['event_id'] == 'alarm:3' and card['status'] == '待执行']
    assert incremental['continuity'] == {'mode': 'incremental', 'base_task_id': done['task_id'], 'reason': 'merged_new_clues'}
    assert incremental['context']['pending_delta']['clue_ids'] == ['alarm:3:new']


@pytest.mark.asyncio
async def test_tick_classifies_before_dispatch_and_holds_push_when_queue_failed(setup, monkeypatch):
    """告警判定先于派发研判；研判队列阶段异常时这一轮不推送，下一轮恢复。"""
    service, _, _ = setup
    service.save_config({'alarm_push_enabled': True})

    async def nothing(**kwargs):
        return {}

    monkeypatch.setattr(service, 'sync_alarm_events', nothing)
    monkeypatch.setattr(service, 'sync_compliance_clues', nothing)
    monkeypatch.setattr(service, 'sync_rule_clue_events', nothing)
    calls = []

    def phase(name, effect):
        async def run(*args, **kwargs):
            calls.append(name)
            return effect()
        return run

    from app.services import jiangsu_smart_event_notifications as n
    monkeypatch.setattr(n, 'classify_alarms', phase('classify', lambda: {'status': 'success'}))
    monkeypatch.setattr(n, 'notify', phase('notify', lambda: {'status': 'success'}))
    broken = phase('queue', lambda: (_ for _ in ()).throw(RuntimeError('queue down')))
    monkeypatch.setattr(JiangsuSmartEventAutomation, 'dispatch_queue', broken)
    result = await JiangsuSmartEventAutomation(service).tick()
    assert calls == ['classify', 'queue']
    assert result['alarm_push'] == {'status': 'deferred', 'reason': 'ai_queue_failed'}
    assert result['status'] == 'partial'
    monkeypatch.setattr(JiangsuSmartEventAutomation, 'dispatch_queue', phase('queue', lambda: {'status': 'success'}))
    result = await JiangsuSmartEventAutomation(service).tick()
    assert calls == ['classify', 'queue', 'classify', 'queue', 'notify']
    assert result['alarm_push'] == {'status': 'success'} and result['status'] == 'success'


def test_push_shots_fail_open(monkeypatch, tmp_path):
    import asyncio
    from app.services import jiangsu_smart_event_push_shots as shots

    class Packages:
        def read_evidence_package(self, reference, event_id):
            return {"event_id": event_id, "sources": {}}

    class Service:
        packages = Packages()

        def _evidence_package_path(self, event_id):
            return tmp_path / "events" / "pkg.json"

    event = {"event_id": "alarm:1"}
    monkeypatch.setattr(shots, "_render_sync", lambda payload, out_dir, stem: (_ for _ in ()).throw(RuntimeError("chrome missing")))
    assert asyncio.run(shots.render_push_shots(Service(), event, "wx-alarm-" + "a" * 32)) == []

    def fake_render(payload, out_dir, stem):
        assert payload["event"]["event_id"] == "alarm:1" and payload["evidencePackage"]["event_id"] == "alarm:1"
        out_dir.mkdir(parents=True, exist_ok=True)
        first, second = out_dir / f"{stem}-timeline.png", out_dir / f"{stem}-series.png"
        first.write_bytes(b"png")
        second.write_bytes(b"png")
        return [first, second]

    monkeypatch.setattr(shots, "_render_sync", fake_render)
    paths = asyncio.run(shots.render_push_shots(Service(), event, "wx-alarm-" + "a" * 32))
    assert len(paths) == 2 and all(str(path).endswith(".png") for path in paths)


def test_push_view_groups_messages_and_reports_delivery(tmp_path):
    from app.services import jiangsu_smart_event_notifications as n
    from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue

    sent = queue.enqueue_wechat_message("smart_event_alarm", "x", message_id="wx-alarm-" + "a" * 32,
                                        target_group="测试组", root=tmp_path)
    queue.ack_message(sent["id"], "sent", root=tmp_path)
    pending = queue.enqueue_wechat_message("smart_event_alarm", "y", target_group="测试组", root=tmp_path)
    assert queue.message_status(sent["id"], root=tmp_path) == "sent"
    assert queue.message_status(pending["id"], root=tmp_path) == "pending"
    assert queue.message_status("wx-missing", root=tmp_path) is None

    event = {"clue_tags": [{"tag_id": f"t{index}"} for index in range(1, 7)]}
    state = {"alarm_notifications": {
        "t1": {"status": "queued", "message_id": sent["id"], "group": "测试组", "count": 2,
               "queued_at": "2026-12-25T01:10:00+08:00", "at": "2026-12-25T01:00:00+08:00"},
        "t2": {"status": "queued", "message_id": sent["id"], "group": "测试组", "count": 2,
               "queued_at": "2026-12-25T01:10:00+08:00", "at": "2026-12-25T01:00:00+08:00"},
        "t3": {"at": "2026-12-25T01:00:00+08:00", "key": "k", "reason": "maintenance",
               "evidence": {"source": "five", "time": "2026-12-25 01:00", "marks": {"SO2": ["M"]}}},
        "t4": {"at": "2026-12-25T01:05:00+08:00", "key": "k", "reason": "repeat"},
        "t5": {"status": "pending", "at": "2026-12-25T01:05:00+08:00", "wait_from": "2026-12-25T01:15:00+08:00"},
        "t6": {"status": "queued", "message_id": "wx-alarm-" + "c" * 32, "group": "测试组", "count": 1,
               "judgment": "failed", "queued_at": "2026-12-25T01:30:00+08:00", "at": "2026-12-25T01:00:00+08:00"},
    }}
    view = n.push_view(event, state, lambda mid: queue.message_status(mid, root=tmp_path))
    push = view["alarm_pushes"][0]
    assert push["message_id"] == sent["id"] and push["tag_ids"] == ["t1", "t2"] and push["count"] == 2
    assert push["delivery"] == "sent" and push["group"] == "测试组" and push["judgment"] == "success"
    assert push["queued_at"] == "2026-12-25T01:10:00+08:00"
    assert view["alarm_notices"]["t1"]["status"] == "queued"
    assert view["alarm_notices"]["t3"]["status"] == "maintenance"
    assert view["alarm_notices"]["t3"]["evidence"]["marks"] == {"SO2": ["M"]}
    assert view["alarm_notices"]["t4"]["status"] == "repeat"
    # 待研判的告警只标状态、不成推送节点；研判没成功时推送节点带出标记
    assert view["alarm_notices"]["t5"]["status"] == "pending" and "message_id" not in view["alarm_notices"]["t5"]
    fallback = view["alarm_pushes"][1]
    assert fallback["tag_ids"] == ["t6"] and fallback["judgment"] == "failed" and fallback["delivery"] == "unknown"
    unknown = n.push_view(event, {"alarm_notifications": {
        "t1": {"status": "queued", "message_id": "wx-alarm-" + "b" * 32}}},
        lambda mid: queue.message_status(mid, root=tmp_path))
    assert unknown["alarm_pushes"][0]["delivery"] == "unknown" and unknown["alarm_pushes"][0]["count"] == 1
    assert n.push_view({"clue_tags": []}, {}) == {"alarm_pushes": [], "alarm_notices": {}}
    # text_of 注入推送正文（详情接口按 message_id 从推送队列取回）；查不到消息时不写 content
    with_text = n.push_view(event, state, lambda mid: queue.message_status(mid, root=tmp_path),
                            lambda mid: (queue.find_message(mid, root=tmp_path) or {}).get("text"))
    assert with_text["alarm_pushes"][0]["content"] == "x"
    assert "content" not in with_text["alarm_pushes"][1]


def test_alarm_push_flag_and_old_config(setup):
    service, _, _ = setup
    assert service.load_config()["alarm_push_enabled"] is False
    cfg = service.save_config({"auto_dispatch_enabled": True})
    assert "auto_dispatch_enabled" not in cfg and not cfg["alarm_push_enabled"]
    cfg = service.save_config({"alarm_push_enabled": True})
    assert cfg["alarm_push_start"]
    with pytest.raises(ValueError):
        service.save_config({"alarm_push_enabled": "yes"})


# ---------- 诊断图谱阶段 B：影子预检索只记录、不注入 ----------

def _frozen(service, sent):
    from app.services.jiangsu_smart_event_store import read_dispatch
    return read_dispatch(service.packages.root, sent.event_id, sent.attributes)


def _assert_model_side_untouched(sent):
    assert 'diagnostic_guidance' not in sent.payload
    assert not any('guidance' in key or 'fault_reason' in key for key in sent.attributes)


@pytest.mark.asyncio
async def test_shadow_guidance_is_off_by_default_and_leaves_the_dispatch_unchanged(setup, monkeypatch):
    from app.services.jiangsu_fault_reason_graph import shadow

    service, _, scheduler = setup
    await seed(service, [(1, 'A')])

    def boom(*args, **kwargs):
        raise AssertionError('开关关闭时不应执行影子预检索')

    monkeypatch.setattr(shadow, 'run_shadow_sync', boom)
    assert service.load_config()['fault_reason_graph_shadow_enabled'] is False
    await JiangsuSmartEventAutomation(service).dispatch_queue(now=datetime.now().astimezone())
    sent = scheduler.events[0]
    _assert_model_side_untouched(sent)
    frozen = _frozen(service, sent)
    assert set(frozen['payload']) == {'smart_event', 'evidence_package_path', 'evidence_entry_path', 'continuity_context'}
    assert not (service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').exists()


@pytest.mark.asyncio
async def test_shadow_guidance_only_goes_into_the_dispatch_snapshot(setup):
    """开关开启：模型请求（payload 与属性）原样，影子结果只在快照的独立块和影子目录里。"""
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    service.save_config({'fault_reason_graph_shadow_enabled': True,
                         'fault_reason_graph_asset': 'synthetic_pm_high.json',
                         'fault_reason_graph_shadow_allow_unreleased': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    _assert_model_side_untouched(sent)
    frozen = _frozen(service, sent)
    guidance = frozen['payload']['diagnostic_guidance']
    assert guidance['mode'] == 'shadow' and guidance['error'] is None
    assert guidance['event_id'] == sent.event_id
    assert guidance['task_id'] == frozen['card']['task_id']
    assert guidance['dispatch_token'] == frozen['card']['dispatch_token']
    # 合成样例是未发布的草稿：记录里明示，不能被当成已发布知识
    assert guidance['asset']['released'] is False and guidance['asset']['synthetic_edges'] > 0
    # 测试种子用的规则「仪器报警」没有登记现象：显式空结果，不是失败，也不编造候选
    assert guidance['retrieval']['status'] == 'empty' and guidance['retrieval']['paths'] == []
    assert [note['status'] for note in guidance['grouping']['notes']] == ['unmapped']
    files = list((service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').glob('*/*.json'))
    assert len(files) == 1 and json.loads(files[0].read_text(encoding='utf-8'))['event_id'] == sent.event_id


@pytest.mark.asyncio
async def test_shadow_records_a_full_hit_from_the_dispatch_hook(setup):
    """平台给了结构化因子的实时报警：从派发钩子一路到命中路径，全部只落在快照与影子目录。"""
    from app.services.jiangsu_smart_event_store import read_dispatch

    service, _, scheduler = setup
    store = service._load_store()
    state = store.setdefault('automation', {})
    state.update({'ai_auto_start_at': '2026-09-10T07:00:00+08:00', 'ai_auto_task_enabled': True,
                  'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)
    store, *_ = service._upsert_events([normalize_alarm_event({
        'id': 7, 'code': 'A', 'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '监测数据实时报警',
        'callType': 'RealTimeAlarm', 'pollutant': 'PM10'})])
    await service._collect_event_evidence(store, store['events'])
    service.save_config({'fault_reason_graph_shadow_enabled': True,
                         'fault_reason_graph_asset': 'synthetic_pm_high.json',
                         'fault_reason_graph_shadow_allow_unreleased': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    _assert_model_side_untouched(sent)
    frozen = read_dispatch(service.packages.root, sent.event_id, sent.attributes)
    guidance = frozen['payload']['diagnostic_guidance']
    (group,) = guidance['grouping']['groups']
    assert group['phenomena'] == ['phenomenon.pm.high'] and group['factor'] == 'PM10' and group['scope'] == 'single_factor'
    # 原线索引用就是快照白名单里的线索 ID，评审时可以逐条对回
    assert set(group['refs']) <= set(frozen['card']['input_clue_ids'])
    assert guidance['retrieval']['status'] == 'success' and guidance['retrieval']['path_count'] == 3
    assert sorted(path['cause_id'] for path in guidance['retrieval']['paths']) == [
        'cause.env_change', 'cause.instrument.or_transport', 'cause.sampling.foreign']
    assert guidance['retrieval']['paths'][0]['group_refs'] == group['refs']
    assert guidance['summary'].startswith('待核假设，不能作证：') and guidance['budget']['class'] == 'single'
    assert guidance['budget']['summary_chars'] == len(guidance['summary']) and guidance['budget']['truncated'] is False
    assert guidance['timing']['total_ms'] >= 0 and guidance['asset']['released'] is False
    files = list((service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').glob('*/*.json'))
    assert len(files) == 1 and json.loads(files[0].read_text(encoding='utf-8'))['retrieval'] == guidance['retrieval']


@pytest.mark.asyncio
@pytest.mark.parametrize('breaks', ['asset', 'write', 'runner'])
async def test_shadow_failures_are_recorded_and_never_block_dispatch(setup, monkeypatch, breaks):
    from app.services.jiangsu_fault_reason_graph import shadow

    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    settings = {'fault_reason_graph_shadow_enabled': True, 'fault_reason_graph_shadow_allow_unreleased': True}
    if breaks == 'asset':
        settings['fault_reason_graph_asset'] = 'missing_asset.json'   # 资产不存在
    else:
        settings['fault_reason_graph_asset'] = 'synthetic_pm_high.json'
    service.save_config(settings)
    if breaks == 'write':
        monkeypatch.setattr(shadow, 'write_record', lambda root, record: (_ for _ in ()).throw(OSError('disk full')))
    if breaks == 'runner':
        async def boom(*args, **kwargs):
            raise RuntimeError('影子内部错误')
        monkeypatch.setattr(shadow, 'run_shadow', boom)
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    assert service.list_tasks()[0]['status'] == '执行中'
    sent = scheduler.events[0]
    _assert_model_side_untouched(sent)
    frozen = _frozen(service, sent)
    if breaks == 'runner':
        # 影子整体失败：没有块，派发与关闭时完全一样
        assert 'diagnostic_guidance' not in frozen['payload']
    elif breaks == 'write':
        # 检索算出来了但写不下影子文件：块照常进快照，写盘错误单独记下
        guidance = frozen['payload']['diagnostic_guidance']
        assert guidance['retrieval']['status'] in {'empty', 'success'} and guidance['error'] is None
        assert guidance['write_error'].startswith('OSError')
        assert not (service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').exists()
    else:
        guidance = frozen['payload']['diagnostic_guidance']
        assert guidance['retrieval']['status'] == 'failed' and guidance['retrieval']['paths'] == []
        assert guidance['error'] and guidance['summary'] == '' and guidance['budget'] is None
        assert '知识资产不存在' in guidance['error']['message']


def test_shadow_settings_are_validated_on_save(setup):
    service, _, _ = setup
    config = service.load_config()
    assert config['fault_reason_graph_shadow_enabled'] is False and config['fault_reason_graph_asset'] == ''
    assert config['fault_reason_graph_shadow_allow_unreleased'] is False
    for bad in ({'fault_reason_graph_shadow_enabled': 'true'},
                {'fault_reason_graph_asset': '../synthetic_pm_high.json'},
                {'fault_reason_graph_asset': 'C:/kg.json'},
                {'fault_reason_graph_shadow_allow_unreleased': True}):
        with pytest.raises(ValueError):
            service.save_config(bad)
    saved = service.save_config({'fault_reason_graph_shadow_enabled': True, 'fault_reason_graph_asset': 'synthetic_pm_high.json',
                                 'fault_reason_graph_shadow_allow_unreleased': True})
    assert saved['fault_reason_graph_asset'] == 'synthetic_pm_high.json'
    assert service.load_config()['fault_reason_graph_shadow_enabled'] is True

# ---------- 诊断图谱阶段 C：直接注入、详细文件、查询工具 ----------

# 交付通道只接受已发布资产（评审 10.1 P0）：合成样例是草稿，测试用 _released 夹具把它当作
# 已发布加载；真正的发布闸门拒绝路径由 test_unreleased_asset_is_never_delivered_... 覆盖。
_PM10_SETTINGS = {'fault_reason_graph_shadow_enabled': True,
                  'fault_reason_graph_asset': 'synthetic_pm_high.json'}


def _released(monkeypatch):
    """测试夹具：把合成样例当作已发布资产加载（只影响 load_asset 的 released 标记）。"""
    from dataclasses import replace as _replace
    from app.services.jiangsu_fault_reason_graph import shadow as _shadow

    real = _shadow.load_asset

    def fake(ref, *, allow_unreleased=False, project_root=_shadow.PROJECT_ROOT):
        return _replace(real(ref, allow_unreleased=True, project_root=project_root), released=True, release_notes=())

    monkeypatch.setattr(_shadow, 'load_asset', fake)


def _auto_enable(service):
    store = service._load_store()
    store.setdefault('automation', {}).update({
        'ai_auto_start_at': '2026-09-10T07:00:00+08:00', 'ai_auto_task_enabled': True,
        'ai_auto_boot_id': _PROCESS_BOOT_ID})
    service._save_store(store)


def _seed_realtime_pm10(service):
    """平台给了结构化因子的实时报警：图谱有一条命中路径，能产出区块与详细文件。"""
    _auto_enable(service)
    store, *_ = service._upsert_events([normalize_alarm_event({
        'id': 7, 'code': 'A', 'alarmtime': '2026-09-10 08:00:00', 'ddRuleType': '监测数据实时报警',
        'callType': 'RealTimeAlarm', 'pollutant': 'PM10'})])
    return service._collect_event_evidence(store, store['events'])


@pytest.mark.asyncio
async def test_direct_inject_puts_the_block_into_the_first_request_payload(setup, monkeypatch):
    """C1 开启：区块文本只经 payload 的 trusted_guidance 进首轮请求；记录本身仍只在快照里。"""
    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    frozen = _frozen(service, sent)
    block = frozen['payload']['diagnostic_guidance']['block']
    assert sent.payload['trusted_guidance'] == block['text']
    assert block['fits'] is True and block['degraded'] == [] and block['limit'] == 350
    assert len(block['included_causes']) == 3 and block['omitted_causes'] == []
    # 记录本身（含 detail）不进 payload；属性不受影响
    assert 'diagnostic_guidance' not in sent.payload and 'diagnostic_guidance_path' not in sent.payload
    assert not any('guidance' in key and key != 'trusted_guidance' for key in sent.payload)
    _assert_model_side_untouched(sent)


@pytest.mark.asyncio
async def test_detail_file_is_written_and_registered_in_snapshot_and_payload(setup, monkeypatch):
    """C2 开启：命中时按事件和轮次落只读文件，引用进 payload 与冻结快照，注册表内可读。"""
    from app.utils.path_config import is_agent_readable_path, resolve_agent_path

    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_detail_file_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    entry = sent.payload['diagnostic_guidance_path']
    path = resolve_agent_path(entry)
    record = json.loads(path.read_text(encoding='utf-8'))
    assert record['event_id'] == sent.event_id and record['block']['text']
    detail_paths = record['detail']['paths']
    assert sorted(item['cause_id'] for item in detail_paths) == [
        'cause.env_change', 'cause.instrument.or_transport', 'cause.sampling.foreign']
    assert all(item['checks'] and item['may_explain_edge_id'] for item in detail_paths)
    assert any(item['applicability'].startswith('（限PM10、PM2.5') for item in detail_paths)
    # 与影子记录同内容（本轮固定版本）；快照与 payload 登记同一入口
    shadow_files = list((service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').glob('*/*.json'))
    assert json.loads(shadow_files[0].read_text(encoding='utf-8'))['detail'] == record['detail']
    assert _frozen(service, sent)['payload']['diagnostic_guidance_path'] == entry
    # 生产环境 data_root 就是数据注册表，注册表内文件天然可读；测试里用服务根目录验证同一成员关系
    assert is_agent_readable_path(path, roots=[service.data_root])
    assert 'trusted_guidance' not in sent.payload   # C1 未开
    # 与证据包互不混入：证据包里没有指引内容
    package = json.loads(resolve_agent_path(sent.payload['evidence_package_path']).read_text(encoding='utf-8'))
    assert 'diagnostic_guidance' not in json.dumps(package)


@pytest.mark.asyncio
async def test_detail_file_requires_an_actual_hit(setup, monkeypatch):
    """未命中（规则没登记现象）：不开空文件，不注入空指引。"""
    _released(monkeypatch)
    service, _, scheduler = setup
    await seed(service, [(1, 'A')])
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_detail_file_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    assert 'trusted_guidance' not in sent.payload and 'diagnostic_guidance_path' not in sent.payload
    assert not (service.data_root / 'jiangsu_smart_events' / 'diagnostic_guidance').exists()


@pytest.mark.asyncio
async def test_stage_c_failures_never_block_dispatch(setup, monkeypatch):
    """详细文件写不下：注入照常，入口缺省，派发与原来一样完成。"""
    from app.services.jiangsu_fault_reason_graph import shadow

    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_detail_file_enabled': True})
    monkeypatch.setattr(shadow, 'write_detail_file',
                        lambda *args, **kwargs: (_ for _ in ()).throw(OSError('disk full')))
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    assert sent.payload['trusted_guidance']
    assert 'diagnostic_guidance_path' not in sent.payload
    assert 'diagnostic_guidance_path' not in _frozen(service, sent)['payload']


def test_stage_c_settings_are_validated_on_save(setup):
    service, _, _ = setup
    config = service.load_config()
    assert config['fault_reason_graph_direct_inject_enabled'] is False
    assert config['fault_reason_graph_detail_file_enabled'] is False
    assert config['fault_reason_graph_query_tool_enabled'] is False
    for bad in ({'fault_reason_graph_direct_inject_enabled': 'yes'},
                {'fault_reason_graph_detail_file_enabled': 1},
                {'fault_reason_graph_query_tool_enabled': 'x'}):
        with pytest.raises(ValueError):
            service.save_config(bad)
    # 注入与详细文件要求先开启影子（预检索是内容来源）；查询工具可独立开启
    with pytest.raises(ValueError):
        service.save_config({'fault_reason_graph_direct_inject_enabled': True})
    with pytest.raises(ValueError):
        service.save_config({'fault_reason_graph_detail_file_enabled': True})
    saved = service.save_config({'fault_reason_graph_query_tool_enabled': True})
    assert saved['fault_reason_graph_query_tool_enabled'] is True
    # 发布隔离（评审 10.1 P0）：允许未发布资产的隔离影子模式不得与任何正式交付通道同时开启
    service.save_config({'fault_reason_graph_query_tool_enabled': False})
    base = {'fault_reason_graph_shadow_enabled': True, 'fault_reason_graph_asset': 'synthetic_pm_high.json',
            'fault_reason_graph_shadow_allow_unreleased': True}
    for combo in ({'fault_reason_graph_direct_inject_enabled': True},
                  {'fault_reason_graph_detail_file_enabled': True},
                  {'fault_reason_graph_query_tool_enabled': True}):
        with pytest.raises(ValueError, match='只允许隔离影子'):
            service.save_config({**base, **combo})


def _write_raw_config(service, **overrides):
    """绕过 save_config 直接写配置：模拟整改前落盘的旧配置（运行时必须同样拦住）。"""
    cfg = {**service.load_config(), **overrides}
    service.config_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')


@pytest.mark.asyncio
async def test_unreleased_asset_is_never_delivered(setup):
    """合成样例是草稿：加载即失败（生产闸门），不产出区块也不交付，派发照常。"""
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_detail_file_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    assert 'trusted_guidance' not in sent.payload and 'diagnostic_guidance_path' not in sent.payload
    frozen = _frozen(service, sent)
    assert frozen['payload']['diagnostic_guidance']['delivery_blocked'] == 'unreleased_asset'
    assert 'block' not in frozen['payload']['diagnostic_guidance']
    card = service.list_tasks()[0]
    assert card['guidance_delivery_blocked'] == 'unreleased_asset'
    assert not (service.data_root / 'jiangsu_smart_events' / 'diagnostic_guidance').exists()


@pytest.mark.asyncio
async def test_old_config_mixing_unreleased_shadow_with_injection_is_blocked_at_runtime(setup, monkeypatch):
    """旧配置（绕过保存校验直接落盘）与配置切换：记录已发布也不交付，原因写明。"""
    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    _write_raw_config(service, fault_reason_graph_shadow_enabled=True,
                      fault_reason_graph_asset='synthetic_pm_high.json',
                      fault_reason_graph_shadow_allow_unreleased=True,
                      fault_reason_graph_direct_inject_enabled=True,
                      fault_reason_graph_detail_file_enabled=True)
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    assert 'trusted_guidance' not in sent.payload and 'diagnostic_guidance_path' not in sent.payload
    frozen = _frozen(service, sent)
    assert frozen['payload']['diagnostic_guidance']['delivery_blocked'] == 'unreleased_asset'
    assert service.list_tasks()[0]['guidance_delivery_blocked'] == 'unreleased_asset'


@pytest.mark.asyncio
async def test_history_learning_conflict_blocks_delivery(setup, monkeypatch):
    """§4.4 配置冲突：执行记忆与图谱同时启用时，图谱不交付，原证据链路照常。"""
    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    monkeypatch.setattr(JiangsuSmartEventService, '_graph_config_conflict',
                        lambda self: 'history_learning_enabled')
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    sent = scheduler.events[0]
    assert 'trusted_guidance' not in sent.payload
    frozen = _frozen(service, sent)
    assert frozen['payload']['diagnostic_guidance']['delivery_blocked'] == 'history_learning_enabled'
    assert service.list_tasks()[0]['guidance_delivery_blocked'] == 'history_learning_enabled'


def _retry_same_card(scheduler, service, card, event_id):
    """模拟自动重试：上一笔执行失败（claim failed）、同卡回到待调度，attempt 加一，重新派发（新令牌、新快照）。"""
    claim = scheduler.claim_storage.get(scheduler.task.task_id, event_id)
    scheduler.claim_storage.mark_status(claim.claim_id, 'failed')
    store = service._load_store()
    for item in store['tasks']:
        if item['task_id'] == card['task_id']:
            item['status'] = '待调度'
            item['automatic_attempts'] = int(item.get('automatic_attempts') or 1) + 1
            item['last_attempt_at'] = datetime.now().astimezone().isoformat()
    service._save_store(store)


@pytest.mark.asyncio
async def test_same_card_retry_reuses_the_frozen_guidance(setup, monkeypatch):
    """同轮（同卡）重试复用冻结记录：不重新检索、不写新影子文件；区块与首试一致。"""
    _released(monkeypatch)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_PM10_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True})
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    frozen_first = _frozen(service, first)['payload']['diagnostic_guidance']
    card = next(c for c in service.list_tasks() if c['task_id'] == first.attributes['smart_event_task_id'])
    assert card.get('guidance_freeze') and card['guidance_freeze']['record_ref']
    shadow_files = list((service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').glob('*/*.json'))
    assert len(shadow_files) == 1
    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await JiangsuSmartEventAutomation(service).dispatch_queue(
        now=datetime.now().astimezone()))['dispatched'] == 1
    second = scheduler.events[1]
    assert second.attributes['smart_event_dispatch_token'] != first.attributes['smart_event_dispatch_token']
    frozen_second = _frozen(service, second)['payload']['diagnostic_guidance']
    assert frozen_second.get('frozen_reuse') is True
    assert frozen_second['block'] == frozen_first['block']
    assert second.payload['trusted_guidance'] == first.payload['trusted_guidance']
    # 复用不写新影子文件（记录仍只有首试一份）
    assert len(list((service.data_root / 'jiangsu_smart_events' / 'shadow_guidance').glob('*/*.json'))) == 1


# ---------- 评审 12.1 整改：已冻结的记录不可用时停止引用（真实资产加载 + 派发快照） ----------

# 这里不用 _released 夹具：资产是真实的已发布临时资产，run_shadow / production_asset_digest 的项目根指到临时目录。
_REAL_SETTINGS = {'fault_reason_graph_shadow_enabled': True, 'fault_reason_graph_asset': 'kg.json'}


def _real_asset(monkeypatch, tmp_path_factory):
    """把一份已发布的合成资产写进临时项目根并真实加载；返回"换成已发布 V2"的函数。"""
    from app.services.jiangsu_fault_reason_graph import shadow
    from tests.services.fault_reason_asset import publish_v2, write_asset

    asset_root = tmp_path_factory.mktemp('kg')
    write_asset(asset_root, released=True)
    real_run, real_digest = shadow.run_shadow, shadow.production_asset_digest

    async def run_shadow(config, event, card, package, *, root, factor_hint=None, project_root=None):
        return await real_run(config, event, card, package, root=root, factor_hint=factor_hint,
                              project_root=asset_root)

    monkeypatch.setattr(shadow, 'run_shadow', run_shadow)
    monkeypatch.setattr(shadow, 'production_asset_digest',
                        lambda ref, **kwargs: real_digest(ref, project_root=asset_root))
    return lambda: publish_v2(asset_root)


def _card_of(service, sent):
    return next(c for c in service.list_tasks() if c['task_id'] == sent.attributes['smart_event_task_id'])


@pytest.mark.asyncio
async def test_unusable_frozen_record_delivers_nothing_and_keeps_the_evidence_entries(setup, monkeypatch, tmp_path_factory):
    """评审 12.1 反例（派发链）：同卡重试时冻结文件不可用 → C1 无指引、C2 无详情入口、C3 不返回路径且不报空命中；
    原证据入口保留、研判照常、原冻结保留在卡上。"""
    from app.scheduled_tasks.models.execution import ExecutionStatus
    from app.services.jiangsu_fault_reason_graph import detail_access
    from app.tools.jiangsu import fault_reason_paths
    from app.tools.jiangsu.fault_reason_paths import JiangsuQueryFaultReasonPathsTool
    from app.utils import path_config

    to_v2 = _real_asset(monkeypatch, tmp_path_factory)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_REAL_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_detail_file_enabled': True, 'fault_reason_graph_query_tool_enabled': True})
    monkeypatch.setattr(fault_reason_paths, '_smart_event_service', lambda: service)
    path_config.register_read_guard(service.data_root / detail_access.DETAIL_DIRNAME, detail_access.detail_read_guard)
    automation = JiangsuSmartEventAutomation(service)
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    card = _card_of(service, first)
    assert first.payload['trusted_guidance'] and first.payload['diagnostic_guidance_path']
    freeze = dict(card['guidance_freeze'])
    first_detail = path_config.resolve_agent_path(first.payload['diagnostic_guidance_path'])
    v1_block = _frozen(service, first)['payload']['diagnostic_guidance']['block']

    # 同卡重试：冻结文件被删，资产同时换成已发布 V2（若实现重新检索，就会静默交付 V2）
    path_config.resolve_agent_path(freeze['record_ref']).unlink()
    to_v2()
    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    second = scheduler.events[1]
    assert second.attributes['smart_event_dispatch_token'] != first.attributes['smart_event_dispatch_token']
    # 三条通道都不交付；原证据入口原样保留
    assert 'trusted_guidance' not in second.payload and 'diagnostic_guidance_path' not in second.payload
    assert second.payload['evidence_event_id'] == first.event_id == 'alarm:7'
    for key in ('evidence_package_path', 'evidence_entry_path', 'evidence_instruction', 'continuity_context'):
        assert second.payload[key] == first.payload[key]
    assert second.payload['trusted_entries'] == ['evidence_event_id', 'evidence_package_path', 'evidence_entry_path']
    assert 'diagnostic_guidance' not in json.dumps(second.payload)   # 记录本身仍只在快照里
    frozen = _frozen(service, second)['payload']
    guidance = frozen['diagnostic_guidance']
    assert guidance['retrieval']['status'] == 'failed' and guidance['error']['code'] == 'frozen_record_unavailable'
    assert '不可读' in guidance['error']['message'] and '版本已变化' in guidance['error']['message']
    assert 'block' not in guidance and 'diagnostic_guidance_path' not in frozen
    latest = _card_of(service, second)
    assert latest['status'] == '执行中'                          # 研判照常进行
    assert latest['guidance_freeze'] == freeze                  # 原冻结原样保留
    assert latest['guidance_delivery_blocked'] == 'frozen_record_unavailable'
    assert v1_block   # 首试的区块只留在首试快照里，本轮没有再交付任何版本

    # C3：本轮不返回路径，也不报空命中
    scheduler.executions['exec:B'] = SimpleNamespace(
        status=ExecutionStatus.RUNNING, task_id=scheduler.task.task_id, session_id='session:B',
        event_id=second.event_id, trigger_type='event', event_attributes=dict(second.attributes))
    context_b = SimpleNamespace(session_id='session:B', scheduled_task_context={
        'task_id': scheduler.task.task_id, 'execution_id': 'exec:B'})
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context_b)
    assert result['status'] == 'failed' and result['data'] is None
    assert '不可读' in result['summary'] and '不表示已排除任何故障' in result['summary']
    assert result['metadata']['reason'] == 'frozen_record_unavailable'
    # C2 通用读取入口：本轮快照没有登记详情入口，首试留下的详情文件在本轮读不到
    token = path_config.set_current_execution_context(context_b)
    try:
        assert path_config.is_agent_readable_path(first_detail, roots=[service.data_root]) is False
    finally:
        path_config.reset_current_execution_context(token)


@pytest.mark.asyncio
async def test_new_card_may_retrieve_the_approved_v2_while_the_frozen_card_stops(setup, monkeypatch, tmp_path_factory):
    """评审 12.1 正例二（派发链）：换版后已冻结的卡停止引用；人工重新研判建的新卡允许检索获准的 V2 并照常交付。"""
    to_v2 = _real_asset(monkeypatch, tmp_path_factory)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_REAL_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True})
    automation = JiangsuSmartEventAutomation(service)
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    card = _card_of(service, first)
    v2 = to_v2()

    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    stopped = _frozen(service, scheduler.events[1])['payload']['diagnostic_guidance']
    assert stopped['error']['code'] == 'asset_changed' and 'block' not in stopped

    # 新的业务轮次（人工重新研判）：新卡没有冻结，允许检索获准的 V2
    store = service._load_store()
    for item in store['tasks']:
        if item['task_id'] == card['task_id']:
            item['status'] = '已完成'
    service._save_store(store)
    scheduler.claim_storage.mark_status(                      # 上一轮执行已结束，事件可再次派发
        scheduler.claim_storage.get(scheduler.task.task_id, 'alarm:7').claim_id, 'failed')
    await service.run_ai_judgment('alarm:7', actor={'user_id': '1', 'username': 'tester'})
    fresh = scheduler.events[2]
    new_card = _card_of(service, fresh)
    assert new_card['task_id'] != card['task_id']
    guidance = _frozen(service, fresh)['payload']['diagnostic_guidance']
    assert guidance['error'] is None and guidance['retrieval']['status'] == 'success'
    assert guidance['asset']['content_digest'] == v2 and guidance.get('frozen_reuse') is not True
    assert '仪器异常（新版）' in json.dumps(guidance['block'], ensure_ascii=False)
    assert fresh.payload['trusted_guidance'] == guidance['block']['text']
    assert new_card['guidance_freeze']['asset']['content_digest'] == v2


@pytest.mark.asyncio
async def test_frozen_record_restored_delivers_the_original_block_again(setup, monkeypatch, tmp_path_factory):
    """评审 12.1 正例一（派发链）：冻结文件短暂不可用后恢复，同卡重试复用原记录并照常交付，拦截标记清除。"""
    from app.utils import path_config

    _real_asset(monkeypatch, tmp_path_factory)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_REAL_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True, 'ai_max_retries': 5})
    automation = JiangsuSmartEventAutomation(service)
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    card = _card_of(service, first)
    freeze = dict(card['guidance_freeze'])
    frozen_path = path_config.resolve_agent_path(freeze['record_ref'])
    original = frozen_path.read_bytes()
    frozen_path.unlink()
    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    assert 'trusted_guidance' not in scheduler.events[1].payload
    blocked = _card_of(service, scheduler.events[1])
    assert blocked['guidance_delivery_blocked'] == 'frozen_record_unavailable'

    frozen_path.write_bytes(original)                       # 文件恢复，字节不变
    _retry_same_card(scheduler, service, blocked, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    third = scheduler.events[2]
    assert third.payload['trusted_guidance'] == first.payload['trusted_guidance']
    guidance = _frozen(service, third)['payload']['diagnostic_guidance']
    assert guidance.get('frozen_reuse') is True and guidance['error'] is None
    latest = _card_of(service, third)
    assert 'guidance_delivery_blocked' not in latest and latest['guidance_freeze'] == freeze


# ---------- 评审 14.1 整改：冻结登记损坏与交付明细缺失（派发链集成） ----------

@pytest.mark.asyncio
async def test_damaged_freeze_registration_stops_delivery_and_keeps_the_registration(setup, monkeypatch, tmp_path_factory):
    """评审 14.1 P1（派发链）：卡上 guidance_freeze 被改成 {} → 不得当成从未冻结重新检索并交付 V2；
    原登记原样保留，证据入口保留、研判照常；C3 返回 failed 且不报空命中。"""
    from app.scheduled_tasks.models.execution import ExecutionStatus
    from app.tools.jiangsu import fault_reason_paths
    from app.tools.jiangsu.fault_reason_paths import JiangsuQueryFaultReasonPathsTool

    to_v2 = _real_asset(monkeypatch, tmp_path_factory)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_REAL_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_query_tool_enabled': True})
    monkeypatch.setattr(fault_reason_paths, '_smart_event_service', lambda: service)
    automation = JiangsuSmartEventAutomation(service)
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    card = _card_of(service, first)

    store = service._load_store()                        # 模拟登记损坏：卡上的冻结登记被改成空对象
    for item in store['tasks']:
        if item['task_id'] == card['task_id']:
            item['guidance_freeze'] = {}
    service._save_store(store)
    to_v2()                                              # 资产同时换成已发布 V2
    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    second = scheduler.events[1]
    assert 'trusted_guidance' not in second.payload and 'diagnostic_guidance_path' not in second.payload
    assert second.payload['trusted_entries'] == ['evidence_event_id', 'evidence_package_path', 'evidence_entry_path']
    for key in ('evidence_event_id', 'evidence_package_path', 'evidence_entry_path', 'evidence_instruction'):
        assert second.payload[key] == first.payload[key]
    guidance = _frozen(service, second)['payload']['diagnostic_guidance']
    assert guidance['retrieval']['status'] == 'failed' and guidance['error']['code'] == 'frozen_record_unavailable'
    assert '冻结登记损坏' in guidance['error']['message'] and 'block' not in guidance
    latest = _card_of(service, second)
    assert latest['status'] == '执行中' and latest['guidance_freeze'] == {}   # 原登记不被覆盖
    assert latest['guidance_delivery_blocked'] == 'frozen_record_unavailable'

    scheduler.executions['exec:B'] = SimpleNamespace(
        status=ExecutionStatus.RUNNING, task_id=scheduler.task.task_id, session_id='session:B',
        event_id=second.event_id, trigger_type='event', event_attributes=dict(second.attributes))
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=SimpleNamespace(
        session_id='session:B', scheduled_task_context={'task_id': scheduler.task.task_id, 'execution_id': 'exec:B'}))
    assert result['status'] == 'failed' and result['data'] is None
    assert '冻结登记损坏' in result['summary'] and '不表示已排除任何故障' in result['summary']


@pytest.mark.asyncio
async def test_frozen_record_without_detail_stops_delivery(setup, monkeypatch, tmp_path_factory):
    """评审 14.1 P2（派发链）：保留合法 JSON/任务/事件/资产摘要、只删冻结记录的 detail →
    重试不得复用成功；C1 无区块、C2 无详情入口、C3 failed 不报空命中，首试详情文件本轮读不到。"""
    from app.scheduled_tasks.models.execution import ExecutionStatus
    from app.services.jiangsu_fault_reason_graph import detail_access
    from app.tools.jiangsu import fault_reason_paths
    from app.tools.jiangsu.fault_reason_paths import JiangsuQueryFaultReasonPathsTool
    from app.utils import path_config

    _real_asset(monkeypatch, tmp_path_factory)
    service, _, scheduler = setup
    await _seed_realtime_pm10(service)
    service.save_config({**_REAL_SETTINGS, 'fault_reason_graph_direct_inject_enabled': True,
                         'fault_reason_graph_detail_file_enabled': True, 'fault_reason_graph_query_tool_enabled': True})
    monkeypatch.setattr(fault_reason_paths, '_smart_event_service', lambda: service)
    path_config.register_read_guard(service.data_root / detail_access.DETAIL_DIRNAME, detail_access.detail_read_guard)
    automation = JiangsuSmartEventAutomation(service)
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    first = scheduler.events[0]
    card = _card_of(service, first)
    assert first.payload['trusted_guidance'] and first.payload['diagnostic_guidance_path']
    freeze = dict(card['guidance_freeze'])
    frozen_path = path_config.resolve_agent_path(freeze['record_ref'])
    data = json.loads(frozen_path.read_text(encoding='utf-8'))
    data.pop('detail')                                   # 只删交付明细，其余合法
    frozen_path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    _retry_same_card(scheduler, service, card, 'alarm:7')
    assert (await automation.dispatch_queue(now=datetime.now().astimezone()))['dispatched'] == 1
    second = scheduler.events[1]
    assert 'trusted_guidance' not in second.payload and 'diagnostic_guidance_path' not in second.payload
    assert second.payload['trusted_entries'] == ['evidence_event_id', 'evidence_package_path', 'evidence_entry_path']
    guidance = _frozen(service, second)['payload']['diagnostic_guidance']
    assert guidance['retrieval']['status'] == 'failed' and guidance['error']['code'] == 'frozen_record_unavailable'
    assert '缺少交付明细' in guidance['error']['message'] and 'block' not in guidance
    latest = _card_of(service, second)
    assert latest['status'] == '执行中' and latest['guidance_freeze'] == freeze
    assert latest['guidance_delivery_blocked'] == 'frozen_record_unavailable'

    scheduler.executions['exec:B'] = SimpleNamespace(
        status=ExecutionStatus.RUNNING, task_id=scheduler.task.task_id, session_id='session:B',
        event_id=second.event_id, trigger_type='event', event_attributes=dict(second.attributes))
    context_b = SimpleNamespace(session_id='session:B', scheduled_task_context={
        'task_id': scheduler.task.task_id, 'execution_id': 'exec:B'})
    result = await JiangsuQueryFaultReasonPathsTool().execute(context=context_b)
    assert result['status'] == 'failed' and result['data'] is None and '缺少交付明细' in result['summary']
    first_detail = path_config.resolve_agent_path(first.payload['diagnostic_guidance_path'])
    token = path_config.set_current_execution_context(context_b)
    try:
        assert path_config.is_agent_readable_path(first_detail, roots=[service.data_root]) is False
    finally:
        path_config.reset_current_execution_context(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
async def test_fixed_alarm_cooldown_across_scans(batch):
    from app.services import jiangsu_smart_event_notifications as n

    start = datetime.fromisoformat("2026-12-26T20:00:00+08:00")
    cfg = {"alarm_push_enabled": True, "rescan_lookback_hours": 24,
           "alarm_push_start": (start - timedelta(days=1)).isoformat()}
    store = {"events": []}

    class Service:
        async def aload_store(self):
            return deepcopy(store)

        async def asave_store(self, value):
            store.update(deepcopy(value))

        def _needs_event_evidence(self, event):
            return False

    for minute in sorted([*range(0, 1440, 60), 359]):
        now = start + timedelta(minutes=minute)
        day = now.date().isoformat()
        if not store["events"] or store["events"][-1]["event_id"] != day:
            store["events"].append({"event_id": day, "site_id": "A",
                                    "evidence_checked_at": now.isoformat(), "clue_tags": []})
        store["events"][-1]["clue_tags"].append({
            "tag_id": str(minute), "tag_source": "子站报警", "tag_category": "报警",
            "tag_name": n.INSTRUMENT, "tag_display_text": f"报警：{n.INSTRUMENT}（SO2-采样流量的值为1）",
            "tag_start_time": now.isoformat(),
        })
        if batch and minute < 180:
            continue
        await n.classify_alarms(Service(), now, cfg)
        history = store["alarm_push_state"]["alarm_notifications"]
        allowed = minute % 360 == 0 or (batch and minute < 240)
        assert history[str(minute)]["status"] == ("pending" if allowed else "repeat"), minute
    assert sum(x["status"] == "pending" for x in history.values()) == (7 if batch else 4)
    assert not any((await n.classify_alarms(Service(), now, cfg))["classified"].values())


@pytest.mark.asyncio
async def test_archived_maintenance_evidence_survives_history_cleanup():
    """归档后保留有标识证据的静默记录。"""
    from app.services import jiangsu_smart_event_notifications as n

    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    old_at = now - timedelta(hours=40)

    def alarm(tag_id, when, value):
        return {"tag_id": tag_id, "tag_source": "子站报警", "tag_category": "报警",
                "tag_name": n.INSTRUMENT,
                "tag_display_text": f"报警：{n.INSTRUMENT}（SO2-采样流量的值为{value}）",
                "tag_start_time": when.isoformat()}

    new_tag = alarm("new", now, 4)
    open_event = {"event_id": "open", "site_id": "A", "evidence_checked_at": now.isoformat(),
                  "clue_tags": [new_tag]}
    closed_event = {"event_id": "closed", "site_id": "B", "archived": True,
                    "clue_tags": [alarm("closed", old_at, 5), alarm("saved", old_at, 6)]}
    history = {
        "closed": {"status": "maintenance", "reason": "maintenance", "at": old_at.isoformat()},
        "saved": {"status": "maintenance", "at": old_at.isoformat(),
                  "evidence": {"marks": {"CO": ["PZ", "PS"], "PM25": ["PF"]}}},
    }
    store = {"events": [open_event, closed_event], "tasks": [],
             "alarm_push_state": {"alarm_notifications": history}}

    class Service:
        async def aload_store(self):
            return store

        async def asave_store(self, value):
            assert value is store

        def _needs_event_evidence(self, event):
            return False

    cfg = {"alarm_push_enabled": True, "rescan_lookback_hours": 24,
           "alarm_push_start": (now - timedelta(days=3)).isoformat()}
    result = await n.classify_alarms(Service(), now, cfg)
    assert result["classified"] == {"maintenance": 0, "repeat": 0, "pending": 1}
    assert "closed" not in history
    saved = n.push_view(closed_event, store["alarm_push_state"])["alarm_notices"]["saved"]
    assert saved["mark_labels"] == ["CO PZ（零点检查）", "CO PS（跨度检查）", "PM25 PF（流量检查）"]
