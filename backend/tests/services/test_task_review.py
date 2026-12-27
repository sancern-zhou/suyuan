from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest
from app.services import task_review as service
from app.tools.task_management.submit_task_review import SubmitTaskReviewTool


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(service, 'get_data_registry', lambda: tmp_path)
    monkeypatch.setattr('app.tools.resource_declarations.get_data_registry', lambda: tmp_path)
    # 项目域钩子（写执行会话/反馈队列/证据包同步/退回重跑）在独立模块测试，
    # 这里清空注册表保持决策单测纯净。
    monkeypatch.setattr('app.services.task_review_hooks._decision_listeners', [])
    monkeypatch.setattr('app.services.task_review_hooks._submission_validators', [])


def payload(**changes):
    return dict(subject_id='event-1', category='工单审核', title='待确认结果', summary='结论摘要',
                decision='approve', comment='依据充分', checks=[dict(name='事实一致性', status='pass', basis='已核实')], **changes)


def source(execution='exec-1'):
    return dict(task_id='task-1', execution_id=execution, task_name='审核任务')


def human(record, **changes):
    return dict(version=record['version'], action='confirm', decision='approve', comment='人工已核验', data_impact=[], **changes)


def test_submission_validated_and_idempotent():
    with pytest.raises(ValueError):
        service.submit_review({**payload(), 'checks': []}, source())
    with pytest.raises(ValueError):
        service.submit_review(payload(), {})
    record = service.submit_review(payload(), source())
    assert service.submit_review(payload(), source()) == record
    assert len(service.list_reviews()) == 1
    with pytest.raises(ValueError):
        service.submit_review({**payload(), 'summary': '偷偷覆盖'}, source())


def test_submission_without_decision_is_accepted_and_session_message_skips_ai_line():
    """智能事件等不再输出 AI 建议：decision 缺省可提交，会话消息不虚构 AI 原结论。"""
    record = service.submit_review({**payload(), 'decision': None, 'category': '智能事件'}, source())
    assert record['decision'] is None
    message = service._review_session_message(record, dict(action='confirm', comment='人工已核验'),
                                              {'username': '审核员'})
    text = message['content']
    assert 'AI 原结论' not in text and '审核意见：人工已核验' in text
    assert '存在分歧' not in text
    # 工单审核仍带 decision：消息照常写 AI 原结论；非 approve 结论保留分歧提示
    order_record = service.submit_review(payload(), source(execution='exec-2'))
    kept = service._review_session_message(order_record, dict(action='reject', comment='依据不足'),
                                           {'username': '审核员'})
    assert 'AI 原结论：建议通过' in kept['content'] and '存在分歧' in kept['content']


@pytest.mark.asyncio
async def test_submit_tool_conversational_context_creates_review():
    from app.tools.task_management.submit_task_review import CONVERSATIONAL_REVIEW_TASK_ID

    tool = SubmitTaskReviewTool()
    submission = payload()
    submission.update(subject_id='daily-ops-check', category='运维值守')
    result = await tool.execute(context=SimpleNamespace(session_id='ops_session_1'), **submission)
    assert result['success'] is True
    review = service.load_review(result['data']['review_id'])
    assert review['status'] == 'pending_review'
    assert review['task_id'] == CONVERSATIONAL_REVIEW_TASK_ID
    assert review['execution_id'].startswith('chat-ops_session_1-')

    # 同一会话的下一轮提交递增版本，允许复审更新结论
    resubmit = {**submission, 'summary': '复审结论'}
    again = await tool.execute(context=SimpleNamespace(session_id='ops_session_1'), **resubmit)
    assert again['success'] is True
    assert again['data']['review_id'] == result['data']['review_id']
    assert service.load_review(again['data']['review_id'])['version'] >= 2


@pytest.mark.asyncio
async def test_review_conversation_resolver_reuses_execution_mapping_and_checks_session(monkeypatch):
    queries = []
    async def scheduled_session(execution_id):
        queries.append(execution_id)
        return 'scheduled-session'
    async def existing_session(self, session_id):
        return SimpleNamespace(session_id=session_id)
    from app.db.session_repository import SessionRepository

    from app.db import sync_bridge
    bridge_calls = []
    async def bridge_query(coro):
        bridge_calls.append(True)
        return await coro

    monkeypatch.setenv('SESSION_DATABASE_URL', 'postgresql://test')
    monkeypatch.setattr(service, '_use_db', lambda: False)
    monkeypatch.setattr(service, '_db_review_execution_session_id', scheduled_session)
    monkeypatch.setattr(sync_bridge, 'run_db_async', bridge_query)
    monkeypatch.setattr(SessionRepository, 'get_session', existing_session)

    assert await service.resolve_review_conversation_session_id({'execution_id': 'exec-target'}) == 'scheduled-session'
    assert await service.resolve_review_conversation_session_id({'execution_id': 'chat-ops-session-a1b2c3d4e5f6'}) == 'ops-session'
    assert queries == ['exec-target']
    assert bridge_calls == [True]


@pytest.mark.asyncio
async def test_review_conversation_resolver_hides_missing_session(monkeypatch):
    async def missing_session(self, session_id):
        return None
    from app.db.session_repository import SessionRepository

    monkeypatch.setenv('SESSION_DATABASE_URL', 'postgresql://test')
    monkeypatch.setattr(SessionRepository, 'get_session', missing_session)

    assert await service.resolve_review_conversation_session_id({'execution_id': 'chat-gone-a1b2c3d4e5f6'}) is None
    assert await service.resolve_review_conversation_session_id({'execution_id': 'chat-invalid'}) is None


@pytest.mark.asyncio
async def test_conversational_submit_writes_work_order_review_judgment(tmp_path, monkeypatch):
    from config.settings import settings
    from app.services import task_review_hooks as hooks_mod
    from app.services.jiangsu_task_review_hooks import _sync_evidence_listener
    from app.services.jiangsu_work_order_review import get_order, save_evidence

    # 保留旧记录的同步行为测试。江苏部署的新提交会改走专用工具。
    monkeypatch.setattr(settings, 'project_id', 'default')
    monkeypatch.setattr(hooks_mod, "_decision_listeners", [_sync_evidence_listener])
    monkeypatch.setattr(settings, 'data_registry_dir', str(tmp_path))
    save_evidence({
        'working_order_code': 'FA260914178938611578927',
        'title': '站点PM10偏高', 'site_name': '阜宁滨湖高级中学', 'pollutant': 'PM10',
        'window': {'start_time': '2026-09-13 19:41:00', 'end_time': '2026-09-16 19:41:00'},
        'sources': {'station_hour': {'status': 'success', 'record_count': 1,
                                     'data': {'points': [{'time': '2026-09-14 11:00:00', 'value': 105}]}}},
    })

    tool = SubmitTaskReviewTool()
    submission = payload()
    submission['subject_id'] = 'FA260914178938611578927'
    result = await tool.execute(context=SimpleNamespace(session_id='ops_session_2'), **submission)
    assert result['success'] is True

    detail = get_order('FA260914178938611578927')
    assert detail['index']['judgment']['decision'] == 'approve'
    assert detail['index']['judgment']['comment'] == '依据充分'
    assert detail['entry']['status'] == '待归档'
    assert detail['entry']['review_id'] == result['data']['review_id']


@pytest.mark.asyncio
async def test_submit_tool_blocks_approve_when_declaration_says_no_removal(tmp_path, monkeypatch):
    """工单申报"无异常数据剔除"而结论建议剔除：approve 被硬校验拒绝，须改 reject 重报。"""
    from config.settings import settings
    from app.services import task_review_hooks as hooks_mod
    from app.services.jiangsu_task_review_hooks import _removal_declaration_validator
    from app.services.jiangsu_work_order_review import save_evidence

    # 单独验证兼容提交适配器在注册项目校验器时的行为。
    monkeypatch.setattr(settings, 'project_id', 'default')
    monkeypatch.setattr(hooks_mod, "_submission_validators", [_removal_declaration_validator])
    monkeypatch.setattr(settings, 'data_registry_dir', str(tmp_path))
    save_evidence({
        'working_order_code': 'FA260914178938611578927',
        'title': '站点CO偏低', 'site_name': '沛县汉源宾馆', 'pollutant': 'CO',
        'window': {'start_time': '2026-10-23 00:00:00', 'end_time': '2026-10-24 23:59:59'},
        'sources': {'work_order': {'status': 'success', 'record_count': 1,
                                   'data': {'details': [{'submitRemark': '数据已恢复正常，无异常数据剔除'}]}}},
    })

    tool = SubmitTaskReviewTool()
    impact = dict(pollutant='CO', decision='partial_exclude', basis='零点漂移致系统性偏低',
                  start='2026-10-23T15:00:00+08:00', end='2026-10-24T11:00:00+08:00',
                  boundary_sources=['小时原始序列'], reasonableness_status='pass',
                  reasonableness_basis='校准后恢复稳定')
    submission = payload(data_impact=[impact])
    submission['subject_id'] = 'FA260914178938611578927'
    result = await tool.execute(context=SimpleNamespace(session_id='ops_session_3'), **submission)
    assert result['success'] is False
    assert 'reject' in result['summary']

    # 改为建议退回后可正常提交（工单打回运维修正剔除申报）
    submission['decision'] = 'reject'
    ok = await tool.execute(context=SimpleNamespace(session_id='ops_session_3'), **submission)
    assert ok['success'] is True


def test_confirm_then_new_execution_reopens_without_losing_history():
    record = service.submit_review(payload(), source())
    result = service.decide_review(record['review_id'], human(record), {'username': 'operator'})
    assert result['status'] == 'archived'
    assert service.list_reviews() == []
    assert service.submit_review(payload(), source())['status'] == 'archived'
    reopened = service.submit_review(payload(), source('exec-2'))
    assert reopened['status'] == 'pending_review'
    assert reopened['history'][0]['human_decision']['comment'] == '人工已核验'
    with pytest.raises(ValueError):
        service.decide_review(reopened['review_id'], human(record), {})


def test_concurrent_submit_produces_one_record():
    with ThreadPoolExecutor(4) as pool:
        records = list(pool.map(lambda _: service.submit_review(payload(), source()), range(8)))
    assert len({record['review_id'] for record in records}) == 1
    assert len(service.list_reviews()) == 1


def test_decision_actions_collapsed_to_confirm_reject():
    record = service.submit_review(payload(), source())
    # 转入处置已下线
    with pytest.raises(ValueError, match='转入处置'):
        service.decide_review(record['review_id'],
                              {**human(record), 'action': 'start_disposal', 'decision': 'needs_action'}, {})
    # 退回必须说明原因
    with pytest.raises(ValueError, match='退回工单必须'):
        service.decide_review(record['review_id'],
                              {**human(record), 'action': 'reject', 'comment': '   '}, {})
    rejected = service.decide_review(record['review_id'],
                                     {**human(record), 'action': 'reject', 'comment': '证据不足退回'}, {})
    assert rejected['status'] == 'rejected'
    # 结论轴由动作推导，与前端传入值无关
    assert rejected['human_decision']['decision'] == 'reject'
    assert not service.list_reviews(category='智能事件')


def test_legacy_complete_alias_confirms_and_feedback_written_for_confirm():
    record = service.submit_review(payload(), source())
    # complete 是旧别名，归一化为 confirm（确认归档）
    record = service.decide_review(record['review_id'],
                                   {**human(record), 'action': 'complete', 'decision': 'needs_action'}, {})
    assert record['status'] == 'archived'
    assert record['human_decision']['action'] == 'confirm'
    assert record['human_decision']['decision'] == 'approve'
    # 确认归档同样写入人工反馈（供案例库/记忆学习）
    assert record['human_feedback']['status'] == 'pending'
    assert not service.list_reviews()


def test_data_exclusion_validation_and_confirmation():
    impact = dict(pollutant='SO2', decision='exclude', basis='仪器故障', start='2026-09-10T01:00:00+08:00', end='2026-09-10T03:00:00+08:00')
    with pytest.raises(ValueError):
        service.submit_review(payload(data_impact=[impact]), source())
    impact.update(boundary_sources=['设备日志'], reasonableness_status='pass', reasonableness_basis='恢复后正常')
    record = service.submit_review(payload(data_impact=[impact]), source())
    decision = {**human(record), 'data_impact': record['data_impact']}
    with pytest.raises(ValueError):
        service.decide_review(record['review_id'], decision, {})
    decision['intervals_confirmed'] = True
    assert service.decide_review(record['review_id'], decision, {})['status'] == 'archived'


@pytest.mark.asyncio
async def test_tool_failure_has_no_card_and_success_has_generic_resource():
    tool = SubmitTaskReviewTool()
    # 对话式会话（无计划任务上下文）同样可以提交人工确认卡片
    conversational = await tool.execute(context=SimpleNamespace(session_id='ops_session_x'), **payload())
    assert conversational['success']
    assert conversational['visuals'][0]['type'] == 'task_review'
    result = await tool.execute(context=SimpleNamespace(scheduled_task_context=source()), **payload())
    assert result['success']


@pytest.mark.asyncio
async def test_tool_uses_summary_when_model_omits_comment():
    tool = SubmitTaskReviewTool()
    submission = payload()
    submission.pop('comment')
    result = await tool.execute(context=SimpleNamespace(scheduled_task_context=source()), **submission)
    assert result['success'], result
    assert service.list_reviews()[0]['submission']['comment'] == '结论摘要'
    assert result['visuals'][0]['type'] == 'task_review'
    assert result['resources']


@pytest.mark.asyncio
async def test_historical_feedback_is_consumed_without_overwriting_new_result(tmp_path, monkeypatch):
    from app.services import task_review_learning
    from app.scheduled_tasks.storage.task_case_storage import TaskCaseStorage
    record = service.submit_review(payload(), source())
    record = service.decide_review(record['review_id'], human(record), {})
    feedback_id = record['human_feedback']['feedback_id']
    reopened = service.submit_review(payload(), source('exec-2'))
    async def distill(task, memory, review):
        return {'case_brief': '人工核验完成', 'findings': []}, '# 任务记忆\n人工核验经验'
    monkeypatch.setattr(task_review_learning, '_distill', distill)
    task = SimpleNamespace(task_id='task-1', history_learning=SimpleNamespace(consolidation_timeout_seconds=5, memory_char_budget=1000))
    storage = TaskCaseStorage('task-1', base_dir=tmp_path / 'learning')
    await task_review_learning.consume_feedback(record['review_id'], task, storage, feedback_id=feedback_id)
    latest = service.load_review(record['review_id'])
    assert latest['execution_id'] == 'exec-2'
    assert latest['status'] == 'pending_review'
    assert latest['history'][0]['human_feedback']['status'] == 'completed'
    await task_review_learning.consume_feedback(record['review_id'], task, storage, feedback_id=feedback_id)
    assert len(storage.read_cases()) == 1


@pytest.mark.asyncio
async def test_feedback_of_task_without_history_learning_is_closed_as_skipped(monkeypatch):
    """任务关闭历史学习或已删除时反馈不会被消费：记成终态，不再占着待学习窗口。"""
    from app.services import task_review_learning

    class Storage:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, task_id):
            return SimpleNamespace(task_id=task_id, history_learning=SimpleNamespace(enabled=False))

    monkeypatch.setattr('app.scheduled_tasks.storage.TaskStorage', Storage)
    record = service.submit_review(payload(), source())
    record = service.decide_review(record['review_id'], human(record), {})
    assert record['human_feedback']['status'] == 'pending'
    await task_review_learning.consume_pending_feedback()
    latest = service.load_review(record['review_id'])
    assert latest['human_feedback']['status'] == 'skipped'
    assert latest['human_feedback']['reason'] == 'history_learning_disabled'
    closed = dict(latest['human_feedback'])
    await task_review_learning.consume_pending_feedback()
    assert service.load_review(record['review_id'])['human_feedback'] == closed


def test_single_timestamp_impact_is_valid_but_reversed_range_is_rejected():
    impact = dict(pollutant='SO2', decision='keep', basis='单小时记录', start='2026-09-10T01:00:00+08:00', end='2026-09-10T01:00:00+08:00')
    assert service.DataImpact.model_validate(impact).start == service.DataImpact.model_validate(impact).end
    with pytest.raises(ValueError):
        service.DataImpact.model_validate({**impact, 'end': '2026-09-10T00:00:00+08:00'})


@pytest.mark.asyncio
async def test_configured_requirements_block_cards_and_allow_corrected_submission(tmp_path):
    requirements = [dict(field='sections.event_type', label='事件类型', required=True, allowed_values=['仪器故障']),
                    dict(field='sections.suggested_level', label='等级', required=True, allowed_values=['P0', 'P1'])]
    context = SimpleNamespace(scheduled_task_context={**source(), 'result_requirements': requirements})
    tool = SubmitTaskReviewTool()
    invalid = await tool.execute(context=context, **payload())
    assert invalid['success'] is False
    assert '事件类型' in invalid['summary'] and '等级' in invalid['summary']
    assert not list(tmp_path.rglob('*.json'))
    sections = [dict(title='事件结论', fields=[dict(key='event_type', label='类型', value='仪器故障'),
                                            dict(key='suggested_level', label='等级', value='P9')])]
    invalid = await tool.execute(context=context, **payload(sections=sections))
    assert invalid['success'] is False and 'P0' in invalid['summary']
    assert not list(tmp_path.rglob('*.json'))
    sections[0]['fields'][1]['value'] = 'P1'
    valid = await tool.execute(context=context, **payload(sections=sections))
    assert valid['success'] is True
    assert len(service.list_reviews()) == 1


def test_duplicate_result_keys_rejected_before_write(tmp_path):
    sections = [dict(title='结论', fields=[dict(key='event_type', label='类型', value=value)])
                for value in ['仪器故障', '正常']]
    with pytest.raises(ValueError, match='结果字段重复'):
        service.submit_review(payload(sections=sections), source())
    assert not list(tmp_path.rglob('*.json'))


def test_optional_requirement_still_rejects_invalid_provided_value():
    rules = [dict(field='sections.level', label='等级', required=False, allowed_values=['P1'])]
    service.submit_review(payload(), {**source(), 'result_requirements': rules})
    with pytest.raises(ValueError, match='等级'):
        service.submit_review(payload(sections=[dict(title='结论', fields=[dict(key='level', label='等级', value='P9')])]),
                              {**source('exec-2'), 'result_requirements': rules})
    assert service.list_reviews()[0]['execution_id'] == 'exec-1'


@pytest.mark.parametrize("legacy_record", [False, True])
def test_archived_review_reopen_policy_is_enforced_under_review_lock(legacy_record):
    locked_source = {**source(), "allow_archived_review_reopen": False}
    record = service.submit_review(payload(), source() if legacy_record else locked_source)
    archived = service.decide_review(record["review_id"], human(record), {})
    assert service.submit_review(payload(), locked_source) == archived
    with pytest.raises(ValueError, match="已归档"):
        service.submit_review(payload(), {**source("exec-2"), "allow_archived_review_reopen": False})
    assert service.load_review(record["review_id"]) == archived
    if not legacy_record:
        # A previously locked record cannot be unlocked by a later caller.
        with pytest.raises(ValueError, match="已归档"):
            service.submit_review(payload(), source("exec-3"))


@pytest.mark.parametrize("subject,event", [("wrong", "event-1"), ("event-1", "wrong"), ("event-1", None)])
def test_bound_subject_rejects_wrong_identity_without_creating_card(subject, event):
    bound = {**source(), "review_subject_bound": True, "expected_subject_id": "event-1"}
    with pytest.raises(ValueError, match="业务编号"):
        service.submit_review({**payload(), "subject_id": subject, "event_id": event}, bound)
    assert service.list_reviews() == []
    assert service.submit_review(payload(event_id="event-1"), bound)["subject_id"] == "event-1"


def test_conditional_analysis_required_only_for_impact():
    rules = [{"field": "sections.analysis", "label": "分析", "required_when": {"sections.impact": "yes"}}]
    src = {**source(), "result_requirements": rules}
    def fields(impact, analysis=None):
        result = [{"key": "impact", "label": "影响", "value": impact}]
        if analysis:
            result.append({"key": "analysis", "label": "分析", "value": analysis})
        return [{"title": "结论", "fields": result}]
    with pytest.raises(ValueError, match="分析"):
        service.submit_review(payload(sections=fields("yes")), src)
    assert service.list_reviews() == []
    assert service.submit_review(payload(sections=fields("no")), src)
    assert service.submit_review(payload(sections=fields("yes", "实测依据")), {**src, "execution_id": "exec-2"})


@pytest.mark.asyncio
async def test_adapter_runtime_dependency_is_not_a_review_field(monkeypatch):
    from app.agent import tool_adapter
    tool = SubmitTaskReviewTool()
    monkeypatch.setattr(tool_adapter.global_tool_registry, "get_tool", lambda name: tool)
    monkeypatch.setattr(tool_adapter.global_tool_registry, "get_tool_data", lambda name: {"tool": tool, "requires_context": True})
    context = SimpleNamespace(scheduled_task_context=source(), data_manager=object())
    result = await tool_adapter.call_llm_tool("submit_task_review", context, **payload())
    assert result["success"] is True, result
    assert len(service.list_reviews()) == 1
    # Repeating the same call remains idempotent, even with explicit runtime injection.
    repeated = await tool_adapter.call_llm_tool("submit_task_review", context, data_context_manager=object(), **payload())
    assert repeated["success"] is True
    assert len(service.list_reviews()) == 1
    assert "data_context_manager" not in service.list_reviews()[0]["submission"]
    invalid = await tool_adapter.call_llm_tool("submit_task_review", context, unexpected_business_field="bad", **payload())
    assert invalid["success"] is False
    assert "unexpected_business_field" in invalid["summary"]
