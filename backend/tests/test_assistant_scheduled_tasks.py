"""助手可管理平台定时任务（环境监测分析与运维管理定位下的新增能力）。

要点：
1. 创建、管理、查结果三个工具进助手白名单；个人事管理（个人提醒/事项跟进）仍不在。
2. 任务归属由服务端按会话目录解析，模型传什么身份都不生效。
3. 执行模式交给模型按任务性质选，不做参数形态硬拒绝；assistant 是被接受的执行模式。
4. 创建成功不等于已执行——提示词与工具描述都要求事后查执行记录。
"""

import inspect
import json

import pytest

from app.agent.prompts.assistant_role_contract import ASSISTANT_ROLE_CONTRACT
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.tool_adapter import get_tool_schemas
from app.tools.scheduled_tasks.manage_scheduled_tasks import manage_scheduled_tasks_tool
from app.tools.scheduled_tasks.session_identity import resolve_task_user
from config.settings import settings

SCHEDULING_TOOLS = {"create_scheduled_task", "manage_scheduled_tasks", "query_scheduled_task_results"}
# 个人事管理：即使有了定时任务能力，也不应回到助手工具集。
PERSONAL_AFFAIRS_TOOLS = {
    "manage_assistant_memory",
    "manage_assistant_schedule",
    "send_notification",
    "manage_assistant_tasks",
    "manage_assistant_coaching",
}


@pytest.mark.parametrize("project", ["default", "guangdong", "jiangxi"])
def test_assistant_exposes_platform_scheduling_tools(monkeypatch, project):
    monkeypatch.setattr(settings, "project_id", project)

    tools = set(get_tools_by_mode("assistant"))

    assert SCHEDULING_TOOLS <= tools
    assert tools.isdisjoint(PERSONAL_AFFAIRS_TOOLS)


def test_scheduling_tools_are_registered_on_main():
    from app.tools import global_tool_registry

    registered = set(global_tool_registry.list_tools())
    assert SCHEDULING_TOOLS <= registered


def test_scheduling_tool_schemas_stay_within_the_assistant_budget():
    names = list(get_tools_by_mode("assistant"))
    schemas = {schema["name"]: schema for schema in get_tool_schemas(mode="assistant", allowed_tool_names=names)}

    sizes = {name: len(json.dumps(schemas[name], ensure_ascii=False)) for name in SCHEDULING_TOOLS}
    # 单工具不超过 10K 的通用上限；三个工具合计保持在常驻预算内
    assert all(size <= 10_000 for size in sizes.values()), sizes
    assert sum(sizes.values()) <= 7_000, sizes


def _create_schema():
    names = ["create_scheduled_task"]
    return {schema["name"]: schema for schema in get_tool_schemas(mode="assistant", allowed_tool_names=names)}[
        "create_scheduled_task"
    ]


def test_execution_mode_is_a_model_choice_not_a_fixed_value():
    """执行模式由模型按任务性质选，不给用户身份参数留位置。"""
    properties = _create_schema()["parameters"]["properties"]

    assert "execution_mode" in properties
    # 模型不能自己填归属：归属只从服务端会话目录解析
    assert not {"owner_user_id", "owner", "user_id", "recipient"} & set(properties)


async def test_task_ownership_never_comes_from_model_input():
    """没有已编目会话就拒绝创建，不退化为 system 归属。"""

    class Context:
        session_id = None

    with pytest.raises(ValueError, match="无法确认当前登录用户"):
        await resolve_task_user(Context())

    source = inspect.getsource(resolve_task_user)
    assert "get_conversation_catalog" in source
    assert "owner_user_id" in source


def test_assistant_is_an_accepted_scheduled_execution_mode():
    from app.api import scheduled_task_routes as routes

    field = routes.CreateTaskRequest.model_fields["execution_mode"]

    assert field.default == "expert"
    assert "assistant" in (field.description or "")


def test_assistant_prompt_treats_scheduling_as_recurring_not_one_off():
    text = ASSISTANT_ROLE_CONTRACT

    assert "create_scheduled_task" in text
    assert '不是"现在执行一次"' in text
    # 创建成功只表示登记，结果要查执行记录
    assert "创建成功只表示登记成功、尚未执行" in text
    assert "query_scheduled_task_results" in text
    # 破坏性操作要有明确授权
    assert "没明确要求不要自行删除或执行" in text
    # 提示词不点名项目专属模式（部分项目未开放 ops）
    assert "ops" not in text


def test_manage_tool_covers_the_full_task_lifecycle():
    actions = manage_scheduled_tasks_tool.function_schema["parameters"]["properties"]["action"]["enum"]

    assert {"list", "get", "update", "enable", "disable", "delete", "execute"} <= set(actions)
    # 结果与历史都在同一个工具里，助手不必再多一个入口
    assert {"history", "results"} <= set(actions)
