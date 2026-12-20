import pytest
from pydantic import ValidationError
from app.scheduled_tasks.models import ScheduledTask
from app.api.scheduled_task_routes import CreateTaskRequest, UpdateTaskRequest


@pytest.mark.parametrize('tier', ['auto', 'flash', 'pro'])
def test_model_tier_round_trip(tier):
    request = CreateTaskRequest(name='test', description='test', prompt='test', schedule_type='daily_8am', model_tier=tier)
    task = ScheduledTask(task_id='tier_test', **request.model_dump(exclude_none=True))
    assert ScheduledTask.model_validate_json(task.model_dump_json()).model_tier == tier
    assert UpdateTaskRequest(model_tier=tier).model_dump(exclude_unset=True) == {'model_tier': tier}


def test_legacy_task_defaults_to_flash():
    task = ScheduledTask(task_id='legacy', name='test', description='test', prompt='test', schedule_type='daily_8am')
    assert task.model_tier == 'flash'
    assert 'model_tier' not in UpdateTaskRequest(name='renamed').model_dump(exclude_unset=True)


@pytest.mark.parametrize('model', [ScheduledTask, CreateTaskRequest, UpdateTaskRequest])
def test_invalid_tier_rejected(model):
    with pytest.raises(ValidationError):
        model(task_id='invalid', name='test', description='test', prompt='test', schedule_type='daily_8am', model_tier='invalid')


def _task(**fields):
    return ScheduledTask(task_id='scoped', name='test', description='test', prompt='test', schedule_type='daily_8am', **fields)


def test_task_model_scope_selects_task_provider_and_model():
    from app.scheduled_tasks.executor.task_executor import task_model_scope
    from app.services.llm_service import LLMService, _llm_request_state

    task = ScheduledTask.model_validate_json(
        _task(llm_provider='SCNET', llm_model='GLM-5.3-Flash').model_dump_json())
    assert (task.llm_provider, task.llm_model) == ('SCNET', 'GLM-5.3-Flash')
    with task_model_scope(task):
        # 工具在任务执行中新建的服务实例也必须沿用任务指定的通道与模型
        service = LLMService()
        assert (service.provider, service.model) == ('scnet', 'GLM-5.3-Flash')
        assert _llm_request_state.get() is not None
        assert (LLMService().provider, LLMService().model) == ('scnet', 'GLM-5.3-Flash')
    assert _llm_request_state.get() is None


def test_task_model_scope_keeps_provider_default_model_when_blank():
    from app.scheduled_tasks.executor.task_executor import task_model_scope
    from app.services.llm_service import LLMService

    with task_model_scope(_task(llm_provider='scnet', llm_model='  ')):
        assert LLMService().provider == 'scnet'


def test_task_model_scope_does_not_touch_global_chain_when_unset():
    from app.scheduled_tasks.executor.task_executor import task_model_scope
    from app.services.llm_service import LLMService, _llm_request_state

    before = (LLMService().provider, LLMService().model)
    with task_model_scope(_task()):
        assert _llm_request_state.get() is None
        assert (LLMService().provider, LLMService().model) == before


def test_provider_chain_still_resets_new_services_unless_asked():
    """默认行为不变：一次性显式选通道的作用域里，新建实例仍重置回全局默认通道。"""
    from app.services.llm_service import LLMService, llm_service

    default = (LLMService().provider, LLMService().model)
    with llm_service.use_provider_chain('scnet', 'GLM-5.3-Flash'):
        assert (llm_service.provider, llm_service.model) == ('scnet', 'GLM-5.3-Flash')
        assert (LLMService().provider, LLMService().model) == default
    with llm_service.use_provider_chain('scnet', 'GLM-5.3-Flash', keep_on_init=True):
        assert (LLMService().provider, LLMService().model) == ('scnet', 'GLM-5.3-Flash')
    assert (LLMService().provider, LLMService().model) == default
