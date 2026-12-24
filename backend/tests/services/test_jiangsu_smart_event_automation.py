from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.models import TaskEvent
from app.scheduled_tasks.service import EventDispatchResult
from app.scheduled_tasks.storage.event_claim_storage import EventClaimStorage
from app.services.jiangsu_smart_event import JiangsuSmartEventService, normalize_alarm_event, _event_fingerprint
from app.services.jiangsu_smart_event_automation import (
    JiangsuSmartEventAutomation, _PROCESS_BOOT_ID, evidence_signature,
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
    async def scan(**kwargs):
        scans.append(kwargs)
        service._upsert_events([normalize_alarm_event({'id': 3, 'code': 'A', 'alarmtime': '2026-09-10 19:00:00'})])
        return {'stored_event_count': 2}
    async def compliance(**kwargs):
        days.append(kwargs['date'])
        return {'status': 'synced'}
    monkeypatch.setattr(service, 'sync_alarm_events', scan)
    monkeypatch.setattr(service, 'sync_compliance_clues', compliance)
    evidence.calls.clear()
    now = datetime.fromisoformat('2026-09-11T00:05:00+08:00')
    automation = JiangsuSmartEventAutomation(service)
    await automation.tick(now=now)
    assert scans[0]['start_time'] == '2026-09-10T00:05:00+08:00'
    assert scans[0]['end_time'] == now.isoformat()
    assert days == ['2026-09-10', '2026-09-11']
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


# ---------- 自动派单（有数据影响 P1 事件免人工派单） ----------


def _seed_ready_event(service, *, event_id='alarm:9', site='9A', site_name='示范九站',
                      level='P1', impact='有数据影响', event_type='疑似仪器故障',
                      dispatched=False, busy_card=False,
                      judged_at='2026-09-10 09:30:00+08:00'):
    """造一条已研判（有审核记录）待复核的事件；可额外带历史派单/进行中增量卡。"""
    from app.services.task_review import submit_review

    record = submit_review({
        'subject_id': event_id, 'event_id': event_id, 'category': '智能事件',
        'title': site_name + '测试研判', 'summary': '研判结论。', 'decision': 'needs_action',
        'comment': '核查仪器状态',
        'checks': [{'name': '证据一致性', 'status': 'pass', 'basis': '设备日志'}],
        'sections': [{'title': '结论', 'fields': [{'key': 'event_type', 'label': '事件类型',
                                                   'value': event_type}]}],
    }, {'task_id': 'jiangsu_smart_event_ai_judgment', 'task_name': '江苏智能事件AI研判',
        'execution_id': 'exec:' + event_id, 'allow_archived_review_reopen': False})
    store = service._load_store()
    state = store.setdefault('automation', {})
    state.update({'ai_auto_start_at': '2026-09-10T07:00:00+08:00', 'ai_auto_task_enabled': True,
                  'ai_auto_boot_id': _PROCESS_BOOT_ID})
    event = {
        'event_id': event_id, 'site_id': site, 'site_name': site_name,
        'event_status': '待复核', 'archived': False,
        'event_type': event_type, 'ai_event_type': event_type,
        'ai_data_impact': impact, 'ai_suggested_level': level,
        'event_start_time': '2026-09-10 08:00:00',
        'latest_occurrence_time': '2026-09-10 08:00:00',
        'review_id': record['review_id'],
        'clue_tags': [],
        'ai_task_priority': 'normal',
        'ai_judgment': {'completed_at': judged_at},
        'evidence_package': {'sources': {'monitoring': {'status': 'success',
            'data': {'station_hour': {'success': True, 'status': 'success',
                     'data': [{'timePoint': '2026-09-10 08:00:00', 'PM10': 10}]}}}}},
        'ai_structured_judgment': {'work_order_content': '现场核查采样流量并反馈。'},
    }
    if dispatched:
        event['operation_records'] = [{'action': 'dispatch_order', 'summary': '已派'}]
        event['platform_order_code'] = 'FA-OLD'
    store['events'].append(event)
    if busy_card:
        store.setdefault('tasks', []).append({
            'task_id': 'task:' + event_id, 'event_id': event_id, 'task_type': 'ai_judgment',
            'status': '执行中',
        })
    service._save_store(store)
    return event


def _patch_auto_dispatch(monkeypatch, tmp_path, *, work_order_code='FA9', assignee='张三（建议）'):
    from app.scenarios.jiangsu_wechat_push import dispatch_routing
    from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue
    from app.tools.jiangsu import platform_workflow

    monkeypatch.setattr(queue, 'get_data_registry', lambda: tmp_path)

    async def fake_resolve(site_id, *, root=None, pg_dsn=None):
        return {'ok': True, 'unit_name': '江苏苏力', 'group_name': '江苏苏力'}

    async def fake_create(**kwargs):
        return {'status': 'synced', 'work_order_code': work_order_code,
                'order_type': 'InstrumentFault'}

    async def fake_suggested(site_id):
        return assignee

    monkeypatch.setattr(dispatch_routing, 'resolve_station_group', fake_resolve)
    monkeypatch.setattr(platform_workflow, 'create_smart_event_dispatch_order', fake_create)
    monkeypatch.setattr('app.services.jiangsu_station_assignee.suggested_assignee_for', fake_suggested)


def queue_pending(service):
    from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue

    return queue.list_pending_messages(root=queue.get_data_registry())


# 固定"当前时刻"：启用水位线拨到它，种子事件的研判完成时间（09:30）在它之后
_AUTO_NOW = datetime.fromisoformat('2026-09-10T09:00:00+08:00')


@pytest.mark.asyncio
async def test_auto_dispatch_orders_dispatches_p1_impact_event(setup, tmp_path, monkeypatch):
    service, _, _ = setup
    _seed_ready_event(service)
    service.save_config({'auto_dispatch_enabled': True})
    _patch_auto_dispatch(monkeypatch, tmp_path)

    result = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert result['candidates'] == 1 and result['dispatched'] == 1
    assert result['stock_blocked'] == 0

    store = service._load_store()
    event = store['events'][0]
    assert event['event_status'] == '待反馈'
    assert event['platform_order_code'] == 'FA9'
    actions = [item['action'] for item in event['operation_records']]
    assert actions == ['dispatch_order', 'platform_dispatch']
    dispatch_record = event['operation_records'][0]
    assert dispatch_record['details']['assignee'] == '张三（建议）'
    assert dispatch_record['actor'] == {'user_id': 'system', 'username': 'auto-dispatch'}

    pending = queue_pending(service)
    assert len(pending) == 1
    assert pending[0]['target_group'] == '江苏苏力'
    assert '6.处置人员：张三（建议）' in pending[0]['text']
    assert '现场核查采样流量并反馈。' in pending[0]['text']

    # 已派过单的事件不再重复自动派单
    again = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert again['candidates'] == 0 and again['dispatched'] == 0


@pytest.mark.asyncio
async def test_auto_dispatch_orders_filters_non_matching_candidates(setup, tmp_path, monkeypatch):
    service, _, _ = setup
    _seed_ready_event(service, event_id='alarm:11', site='11A', site_name='低级别站',
                      level='P2')
    _seed_ready_event(service, event_id='alarm:12', site='12A', site_name='无影响站',
                      impact='无数据影响')
    _seed_ready_event(service, event_id='alarm:13', site='13A', site_name='合规站',
                      event_type='合规运维核查')
    _seed_ready_event(service, event_id='alarm:14', site='14A', site_name='已派站',
                      dispatched=True)
    _seed_ready_event(service, event_id='alarm:15', site='15A', site_name='增量中站',
                      busy_card=True)
    _patch_auto_dispatch(monkeypatch, tmp_path)

    result = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert result['candidates'] == 0 and result['dispatched'] == 0
    assert queue_pending(service) == []


@pytest.mark.asyncio
async def test_auto_dispatch_orders_caps_per_tick(setup, tmp_path, monkeypatch):
    service, _, _ = setup
    _seed_ready_event(service, event_id='alarm:21', site='21A', site_name='站甲')
    _seed_ready_event(service, event_id='alarm:22', site='22A', site_name='站乙')
    _seed_ready_event(service, event_id='alarm:23', site='23A', site_name='站丙')
    _patch_auto_dispatch(monkeypatch, tmp_path)

    result = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert result['candidates'] == 3 and result['dispatched'] == 2
    again = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert again['dispatched'] == 1
    assert queue_pending(service)


def test_save_config_validates_auto_dispatch_flag(setup):
    service, _, _ = setup
    assert service.save_config({'auto_dispatch_enabled': True})['auto_dispatch_enabled'] is True
    with pytest.raises(ValueError):
        service.save_config({'auto_dispatch_enabled': 'yes'})


@pytest.mark.asyncio
async def test_auto_dispatch_orders_ignores_backlog_before_enablement(setup, tmp_path, monkeypatch):
    """启用水位线之前的存量研判不自动派单（避免开开关批量建单/刷群）。"""
    service, _, _ = setup
    _seed_ready_event(service, event_id='alarm:31', site='31A', site_name='存量站',
                      judged_at='2026-09-10 08:30:00+08:00')
    _patch_auto_dispatch(monkeypatch, tmp_path)

    first = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert first['candidates'] == 0 and first['dispatched'] == 0
    assert first['stock_blocked'] == 1
    assert queue_pending(service) == []

    # 启用后完成研判的事件正常派单
    _seed_ready_event(service, event_id='alarm:32', site='32A', site_name='新站',
                      judged_at='2026-09-10 09:30:00+08:00')
    second = await JiangsuSmartEventAutomation(service).auto_dispatch_orders(now=_AUTO_NOW)
    assert second['candidates'] == 1 and second['dispatched'] == 1
    # 存量事件仍每轮被水位线拦下计数，但不会被派单
    assert second['stock_blocked'] == 1
