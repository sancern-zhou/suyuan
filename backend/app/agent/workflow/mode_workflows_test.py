from app.agent.workflow.catalog import workflow_catalog
from app.agent.workflow.mode_workflows import (
    allowed_tools,
    can_complete,
    current_phase,
    get_mode_workflow,
    observe_tool_results,
    render_phase_prompt,
)
from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.runtime.types import RunState
from types import SimpleNamespace


def test_query_modes_are_registered_as_fixed_agent_workflows():
    monitoring = get_mode_workflow("query_monitoring")
    forecast = get_mode_workflow("query_forecast")

    assert monitoring is workflow_catalog.get("agent_mode", "query_monitoring")
    assert forecast is workflow_catalog.get("agent_mode", "query_forecast")
    assert monitoring.max_iterations == 20
    assert [phase.name for phase in monitoring.phases] == [
        "acquire",
        "normalize",
        "deliver",
    ]


def test_station_and_city_query_modes_split_by_table_level():
    station = get_mode_workflow("query_monitoring_station")
    city = get_mode_workflow("query_monitoring_city")
    progress = {}

    assert station is not None and city is not None
    # 站点模式：中台国控站表 SQL（execute_sql_query）+ 采集库目录/乡镇链路 + 5 分钟工具
    assert allowed_tools(station, progress) == {
        "execute_crawler_sql_query",
        "execute_sql_query",
        "xuchang_station_catalog",
        "query_airdata_platform",
        "get_5min_data",
    }
    assert "query_xcai_city_history" in allowed_tools(city, progress)
    assert "xuchang_station_catalog" not in allowed_tools(city, progress)

    station_acquire = current_phase(station, progress).description
    city_acquire = current_phase(city, progress).description
    # 停更镜像表 StationHour/StationDay 已下架不再注入契约；站点层级保留 Station 目录契约
    assert "**StationHour**" not in station_acquire and "**StationDay**" not in station_acquire
    assert "**Station**" in station_acquire
    assert "CityHour" in city_acquire and "CityYearPm25Avg" in city_acquire
    # 城市契约只注入城市表字段；站点独有字段（如 UniqueCode）不出现
    assert "UniqueCode" not in city_acquire
    # 层级拆分是功能聚焦而非硬禁止
    assert "禁止查询" not in station_acquire and "禁止查询" not in city_acquire
    # 会话资源工具不再进入 acquire 阶段
    assert "list_session_resources" not in allowed_tools(station, progress)
    assert "read_session_resource" not in allowed_tools(city, progress)


def test_query_workflow_advances_after_successful_batch():
    definition = get_mode_workflow("query_monitoring")
    progress = {}

    assert current_phase(definition, progress).name == "acquire"
    assert "execute_sql_query" in allowed_tools(definition, progress)
    assert "execute_python" not in allowed_tools(definition, progress)
    assert can_complete(definition, progress) is False

    observe_tool_results(definition, progress, [{
        "tool_name": "execute_sql_query",
        "result": {"success": True, "file_path": "/data/result.json"},
    }])

    assert current_phase(definition, progress).name == "normalize"
    assert "execute_python" in allowed_tools(definition, progress)
    assert "execute_sql_query" not in allowed_tools(definition, progress)
    assert can_complete(definition, progress) is True


def test_empty_result_is_delivered_as_no_data_not_failure():
    definition = get_mode_workflow("query_monitoring_station")
    progress = {}

    # 0 行是无数据而非查询失败：不触发修复轮，正常推进阶段
    observe_tool_results(definition, progress, [{
        "tool_name": "execute_crawler_sql_query",
        "result": {"success": True, "count": 0, "data": []},
    }])

    assert current_phase(definition, progress).name == "normalize"
    assert "0 行" in definition.phases[0].description


def test_session_input_tools_do_not_consume_acquisition_attempts():
    definition = get_mode_workflow("query_monitoring")
    progress = {}

    observe_tool_results(definition, progress, [{
        "tool_name": "read_file",
        "result": {"success": True, "content": "query scope"},
    }])

    assert current_phase(definition, progress).name == "acquire"
    assert progress == {}


def test_acquisition_ignores_support_tool_failures_in_mixed_batch():
    definition = get_mode_workflow("query_monitoring")
    progress = {}

    observe_tool_results(definition, progress, [
        {
            "tool_name": "execute_sql_query",
            "result": {"success": True, "file_path": "/data/result.json"},
        },
        {
            "tool_name": "read_file",
            "result": {"success": False, "error": "missing optional input"},
        },
    ])

    assert current_phase(definition, progress).name == "normalize"


def test_query_workflow_allows_bounded_failed_batch_repairs():
    definition = get_mode_workflow("query_forecast")
    progress = {}
    failed = [{
        "tool_name": "get_weather_forecast",
        "result": {"success": False, "error": "temporary"},
    }]

    observe_tool_results(definition, progress, failed)
    assert current_phase(definition, progress).name == "acquire"
    assert progress["phase_attempt"] == 1
    assert progress["last_failed_tools"] == ["get_weather_forecast"]

    observe_tool_results(definition, progress, failed)
    assert current_phase(definition, progress).name == "acquire"
    assert progress["phase_attempt"] == 2

    observe_tool_results(definition, progress, failed)
    observe_tool_results(definition, progress, failed)
    assert current_phase(definition, progress).name == "normalize"
    assert progress["phase_attempt"] == 0


def test_normalization_tool_turn_forces_delivery_without_tools():
    definition = get_mode_workflow("query_monitoring")
    progress = {"phase_index": 1}

    observe_tool_results(definition, progress, [{
        "tool_name": "execute_python",
        "result": {"success": True},
    }])

    assert current_phase(definition, progress).name == "deliver"
    assert allowed_tools(definition, progress) == set()
    assert "停止调用分析类工具" in render_phase_prompt(definition, progress)


def test_normalization_failure_gets_repair_turn_before_delivery():
    """汇总脚本失败不得直接进入交付：留在 normalize 修复，成功后才推进。"""
    definition = get_mode_workflow("query_forecast")
    progress = {"phase_index": 1}
    failed = [{
        "tool_name": "execute_python",
        "result": {"success": False, "error": "KeyError: 'temperature'"},
    }]

    observe_tool_results(definition, progress, failed)
    assert current_phase(definition, progress).name == "normalize"
    assert "execute_python" in allowed_tools(definition, progress)
    assert progress["phase_attempt"] == 1
    assert progress["last_failed_tools"] == ["execute_python"]

    observe_tool_results(definition, progress, [{
        "tool_name": "execute_python",
        "result": {"success": True},
    }])
    assert current_phase(definition, progress).name == "deliver"
    assert progress["phase_attempt"] == 0


def test_normalization_advances_after_repair_budget_exhausted():
    """修复轮有预算上限：连续失败耗尽 max_attempts 后放行交付，避免死循环。"""
    definition = get_mode_workflow("query_forecast")
    progress = {"phase_index": 1}
    failed = [{
        "tool_name": "execute_python",
        "result": {"success": False, "error": "boom"},
    }]

    max_attempts = current_phase(definition, progress).max_attempts
    for _ in range(max_attempts):
        observe_tool_results(definition, progress, failed)

    assert current_phase(definition, progress).name == "deliver"
    assert progress["phase_attempt"] == 0


def test_agent_runtime_filters_tools_by_fixed_workflow_phase():
    runtime = object.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(extra_tool_names=None)
    # _allowed_tool_names_for_state 末尾会做管理员工具裁剪，需要 executor 存在。
    runtime.executor = SimpleNamespace(tool_registry={})
    state = RunState(session_id="session", user_query="query", mode="query_monitoring")

    acquire_tools = runtime._allowed_tool_names_for_state(state)
    assert "execute_sql_query" in acquire_tools
    assert "execute_python" not in acquire_tools

    state.fixed_workflow_progress = {"phase_index": 1}
    normalize_tools = runtime._allowed_tool_names_for_state(state)
    assert "execute_sql_query" not in normalize_tools
    assert "execute_python" in normalize_tools

    state.fixed_workflow_progress = {"phase_index": 2}
    assert runtime._allowed_tool_names_for_state(state) == []


def test_fixed_workflow_whitelist_keeps_submit_result_visible():
    """submit_result 是交付边界工具：任何阶段不得被阶段白名单过滤或拦截。"""
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(extra_tool_names=None)
    # 模拟 call_sub_agent 给带 result_schema 的子会话注入交付工具
    runtime.executor = SimpleNamespace(
        tool_registry={"submit_result": object(), "execute_sql_query": object()}
    )
    state = RunState(session_id="fw-test", user_query="取数", mode="query_monitoring")
    state.fixed_workflow_progress = {}

    # acquire 阶段：取数工具可见，submit_result 虽不在 phase_tools 但必须保留
    names = runtime._allowed_tool_names_for_state(state)
    assert names is not None
    assert "execute_sql_query" in names
    assert "submit_result" in names
    assert "execute_python" not in names

    # 推进到 deliver 阶段（工具空集）：submit_result 仍然可见
    definition = get_mode_workflow("query_monitoring")
    state.fixed_workflow_progress = {"phase_index": len(definition.phases) - 1}
    names = runtime._allowed_tool_names_for_state(state)
    assert names == ["submit_result"]

    # 阶段拦截观察器同样放行 submit_result
    action = {"type": "TOOL_CALL", "tool": "submit_result", "args": {"result": {}}}
    observation = runtime._fixed_workflow_blocked_observation(state, action)
    assert observation is None

    blocked_action = {"type": "TOOL_CALL", "tool": "execute_sql_query", "args": {"sql": "SELECT 1"}}
    blocked = runtime._fixed_workflow_blocked_observation(state, blocked_action)
    assert blocked is not None
    assert "execute_sql_query" in blocked["data"]["blocked_tools"]


def test_deliver_prompt_mentions_submit_result_when_injected():
    definition = get_mode_workflow("query_monitoring_city")
    deliver = {"phase_index": len(definition.phases) - 1}

    with_submit = render_phase_prompt(definition, deliver, has_submit_result=True)
    assert "submit_result" in with_submit
    assert "tools 为空" not in with_submit

    without_submit = render_phase_prompt(definition, deliver, has_submit_result=False)
    assert "tools 为空" in without_submit


def test_normalize_rolls_back_to_acquire_for_workflow_query_tools():
    """归一化阶段请求本工作流取数工具时回退到 acquire，而不是永久拦截。

    历史事故：acquire 每轮全成功即推进，而通用提示词要求"重查询每轮 4~6 个、
    超出下一轮继续"，多站点×多时段取数必然跨轮。2026-12-15 实测一个运行在
    normalize 阶段被拦 57 次，紫马岭整站数据缺失。
    """
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(extra_tool_names=None)
    state = RunState(session_id="s", user_query="取数", mode="query_monitoring")
    state.fixed_workflow_progress = {"phase_index": 1}  # normalize
    action = {"type": "TOOL_CALL", "tool": "execute_sql_query", "args": {"sql": "SELECT 1"}}

    # 回退放行：不再产生拦截观察，阶段回到 acquire 并获得新的修复预算。
    assert runtime._fixed_workflow_blocked_observation(state, action) is None
    assert state.fixed_workflow_progress["phase_index"] == 0
    assert state.fixed_workflow_progress["acquire_rollbacks"] == 1

    # 回退次数有上限：超出后按原语义拦截并声明缺口。
    for _ in range(AgentRuntime.MAX_ACQUIRE_ROLLBACKS - 1):
        state.fixed_workflow_progress["phase_index"] = 1
        runtime._fixed_workflow_blocked_observation(state, action)
    state.fixed_workflow_progress["phase_index"] = 1
    observation = runtime._fixed_workflow_blocked_observation(state, action)
    assert observation is not None
    assert "normalize" in observation["summary"]


def test_normalize_still_blocks_non_workflow_tools():
    """回退只认本工作流的取数工具；无关工具照旧拦截。"""
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(extra_tool_names=None)
    state = RunState(session_id="s", user_query="取数", mode="query_monitoring")
    state.fixed_workflow_progress = {"phase_index": 1}
    action = {"type": "TOOL_CALL", "tool": "create_data_chart", "args": {}}

    observation = runtime._fixed_workflow_blocked_observation(state, action)

    assert observation is not None
    assert "create_data_chart" in observation["summary"]


def test_blocked_observation_names_available_tools_and_how_to_report_gaps():
    """阶段拦截必须可自愈：列出本阶段可用工具，并说明取数缺口该怎么交代。

    历史事故：某运行在 normalize 阶段想补取数，只收到"请使用本阶段可见工具
    继续"，同一阶段被拦下 59 次，首批 4 个子代理整批没有产出。
    """
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.config = SimpleNamespace(extra_tool_names=None)
    state = RunState(session_id="s", user_query="取数", mode="query_monitoring")
    state.fixed_workflow_progress = {"phase_index": 1}  # normalize
    # 用非本工作流取数工具触发拦截（本工作流取数工具已改为回退 acquire）。
    action = {"type": "TOOL_CALL", "tool": "create_data_chart", "args": {}}

    observation = runtime._fixed_workflow_blocked_observation(state, action)

    assert observation is not None
    summary = observation["summary"]
    assert "normalize" in summary
    assert "execute_python" in summary  # 本阶段可用工具被列出
    assert "data_gaps" in summary  # 取数缺口的正确交代方式
    assert observation["data"]["allowed_tools"]
