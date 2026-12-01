import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IDENTIFIER_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")


def validate_identifier(value: str) -> str:
    if not IDENTIFIER_PATTERN.fullmatch(value):
        raise ValueError(f"invalid project identifier: {value!r}")
    return value


def unique(values: list[str]) -> list[str]:
    if len(values) != len(set(values)):
        raise ValueError("duplicate entries are not allowed")
    return values


def valid_identifier_map(value: dict[str, Any]) -> dict[str, Any]:
    for key in value:
        validate_identifier(key)
    return value


def unique_string_lists(value: dict[str, list[str]]) -> dict[str, list[str]]:
    for key, values in value.items():
        validate_identifier(key)
        unique(values)
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CoordinatorQuickPrompt(StrictModel):
    label: str
    prompt: str
    mode: str | None = None


class CoordinatorRoute(StrictModel):
    mode: str
    keywords: list[str] = Field(default_factory=list)

    _unique_keywords = field_validator("keywords")(unique)


class CoordinatorAction(StrictModel):
    label: str
    kind: Literal["ask", "open-agent", "open-task"] = "ask"
    prompt: str | None = None
    mode: str | None = None
    task_id: str | None = None


class CoordinatorAttentionItem(StrictModel):
    id: str
    title: str
    summary: str = ""
    severity: Literal["critical", "high", "medium", "low", "info"] = "info"
    status: str = "new"
    station: str | None = None
    occurred_at: str | None = None
    diagnosis: str | None = None
    confidence: Literal["high", "medium", "low"] | None = None
    evidence: list[str] = Field(default_factory=list)
    actions: list[CoordinatorAction] = Field(default_factory=list)


class CoordinatorWorkspaceBlock(StrictModel):
    id: str
    type: Literal["metric-grid", "briefing", "attention-list", "activity"]
    title: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)


class CoordinatorManifest(StrictModel):
    name: str = "智能助手"
    role: str = "统筹助手"
    greeting: str = "今天需要我协助处理什么？"
    description: str = "理解需求、组织专业能力并跟踪任务进展。"
    placeholder: str = "输入问题、业务对象或任务……"
    station_image_url: str | None = None
    default_mode: str | None = None
    quick_prompts: list[CoordinatorQuickPrompt] = Field(default_factory=list)
    attention_task_ids: list[str] = Field(default_factory=list)
    routes: list[CoordinatorRoute] = Field(default_factory=list)
    workspace_blocks: list[CoordinatorWorkspaceBlock] = Field(default_factory=list)
    demo_attention_items: list[CoordinatorAttentionItem] = Field(default_factory=list)

    _unique_attention_task_ids = field_validator("attention_task_ids")(unique)


class FrontendManifest(StrictModel):
    theme: str = "default"
    brand_name: str = "风清气智"
    # 品牌点击跳转链接（如上级平台选择页），仅供前端构建脚本消费，后端透传不解释。
    brand_link: str | None = None
    # 助手浮窗人设名（如「苏小环」），仅供前端浮球/面板文案消费，后端透传不解释。
    assistant_name: str | None = None
    # 默认模型档位（如 auto/flash），仅供前端发送兜底消费，后端透传不解释。
    default_model_tier: str | None = None
    features: dict[str, bool] = Field(default_factory=dict)
    agent_modes: list[str] = Field(default_factory=list)
    default_agent_mode: str | None = None
    agent_mode_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    agent_platform_layout: Literal["scenes", "environment-grid", "coordinator"] = "scenes"
    coordinator: CoordinatorManifest | None = None
    agent_scenes: list[str] = Field(default_factory=list)
    agent_scene_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    sidebar_agent_modes: list[str] = Field(default_factory=list)
    # 平台使用说明面板内容，仅供前端构建脚本（frontend/scripts/projectManifest.mjs
    # 的 normalizePlatformGuide）消费并烘焙进构建产物；后端不做结构解释，保持透传。
    platform_guide: dict[str, Any] | None = None

    _unique_agent_modes = field_validator("agent_modes")(unique)
    _unique_agent_scenes = field_validator("agent_scenes")(unique)
    _unique_sidebar_agent_modes = field_validator("sidebar_agent_modes")(unique)
    _valid_agent_mode_overrides = field_validator("agent_mode_overrides")(valid_identifier_map)
    _valid_agent_scene_overrides = field_validator("agent_scene_overrides")(valid_identifier_map)

    @model_validator(mode="after")
    def validate_default_agent_mode(self):
        if self.default_agent_mode is not None:
            validate_identifier(self.default_agent_mode)
            if self.agent_modes and self.default_agent_mode not in self.agent_modes:
                raise ValueError("default_agent_mode must be declared in agent_modes")
        if self.coordinator is not None:
            declared_modes = set(self.agent_modes)
            referenced_modes = {
                entry.mode
                for entry in [*self.coordinator.quick_prompts, *self.coordinator.routes]
                if entry.mode is not None
            }
            referenced_modes.update(
                action.mode
                for item in self.coordinator.demo_attention_items
                for action in item.actions
                if action.mode is not None
            )
            if self.coordinator.default_mode is not None:
                referenced_modes.add(self.coordinator.default_mode)
            unknown_modes = sorted(referenced_modes - declared_modes)
            if unknown_modes:
                raise ValueError(
                    "coordinator modes must be declared in agent_modes: "
                    + ", ".join(unknown_modes)
                )
        return self


class WeatherHistoryPoint(StrictModel):
    city: str = Field(min_length=1)
    province: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class WeatherHistoryConfig(StrictModel):
    points: list[WeatherHistoryPoint] = Field(min_length=1, max_length=100)
    bootstrap_days: int = Field(default=90, ge=1, le=366)
    lookback_days: int = Field(default=7, ge=1, le=31)
    online_enabled: bool = True

    @model_validator(mode="after")
    def validate_points(self):
        unique([point.city.removesuffix("市") for point in self.points])
        return self


class WorkflowModeManifest(StrictModel):
    positioning: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    boundary: str = Field(min_length=1)
    outputs: str = Field(min_length=1)
    # None = 不设步数上限（靠上下文压缩续跑 + 无进展熔断停机，对齐共享子模式语义）
    max_iterations: int | None = Field(default=None, ge=1, le=120)
    # None = 不设项目级墙钟硬顶（2026-12-01 项目级预算退役：节点墙钟交系统
    # time_budget 接管，见 run_agent_workflow _FREE_NODE_*；prepare_node 对 None
    # 不注入不钳制，coordinator 重试扩容只受系统 1 小时封顶）。
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    require_counter_evidence: bool = False


class WorkflowParentManifest(StrictModel):
    child_modes: list[str] = Field(min_length=1)
    max_concurrency: int = Field(default=3, ge=1, le=8)
    max_nodes: int = Field(default=12, ge=1, le=32)
    max_retries: int = Field(default=3, ge=0, le=16)
    max_extensions: int = Field(default=2, ge=0, le=3)
    timeout_seconds: int = Field(default=900, ge=1, le=3600)

    _valid_child_modes = field_validator("child_modes")(unique)


class FixedQueryWorkflowToolsDeclaration(StrictModel):
    """固定问数工作流的项目声明（backend.fixed_query_workflow_tools）。

    id 已存在于共享目录：tools 并集合并进该工作流（title/scope_line 忽略）。
    id 未注册：按 tools+title 注册新的问数工作流（scope_line/contract_tables
    可选，注入 acquire 阶段描述与表契约块）。项目专属工具元组只允许出现在
    projects/<id>/project.yaml，共享层不写死任何项目的工具路由。
    """
    tools: list[str] = Field(default_factory=list)
    title: str | None = None
    scope_line: str | None = None
    contract_tables: list[str] = Field(default_factory=list)


class BackendManifest(StrictModel):
    tools: list[str] = Field(default_factory=list)
    disabled_tools: list[str] = Field(default_factory=list)
    # ``None`` preserves the shared legacy directories/registrations.  An
    # explicitly empty list is meaningful: the project owns an empty surface.
    skills_dir: str | None = None
    fetchers: list[str] | None = None
    fetchers_enabled: bool = True
    weather_history: WeatherHistoryConfig | None = None
    gis_tools_enabled: bool = True
    mode_prompt_files: dict[str, str] = Field(default_factory=dict)
    # 项目受众契约文件（相对仓库根）：平台提示词的"用户面向与表达约定"段落
    # 按项目提供。未声明时使用共享中性默认——共享层不得写死任何项目地名。
    audience_contract_file: str | None = None
    # 项目提示词片段文件（相对仓库根），key=共享 builder 的片段锚点 id（如
    # query_monitoring_station/query_monitoring_city）：共享 prompt builder 在
    # 固定锚点追加"项目补充口径"段落。未声明的锚点不追加——共享层不得写死
    # 任何项目地名/中台视图。
    prompt_fragment_files: dict[str, str] = Field(default_factory=dict)
    # 项目专属"报告最终自动复核"提示词文件（相对仓库根）。报告模式的自动复核轮
    # 会把该文本当作下一轮用户输入注入；共享默认版本含大气排名与新标准字段，
    # 非大气项目必须在项目内提供自己的复核要点，避免把无关语义带进会话。
    report_final_review_prompt_file: str | None = None
    agent_mode_tools: dict[str, list[str]] = Field(default_factory=dict)
    # Project-scoped tools appended to a shared mode whitelist.  Unlike
    # ``agent_mode_tools`` (full replacement), these are unioned on top of the
    # shared list so projects can enable their own tools per mode without
    # re-declaring the shared baseline.
    agent_mode_extra_tools: dict[str, list[str]] = Field(default_factory=dict)
    # Deferred tools opt-in per mode: key presence enables the tool_search
    # on-demand schema mechanism for that mode; the value lists tools whose
    # full schemas stay resident ("always_on").  Project declarations take
    # precedence over the shared DEFERRED_TOOL_MODES table.
    agent_mode_deferred_tools: dict[str, list[str]] = Field(default_factory=dict)
    # 共享"数据源地图"提示词段落开关：地图本质是"域 → 工具/表"的路由知识，
    # 会写入工具名。项目把路由契约完整放进工具 schema（如声环境 SQL 工具描述）
    # 时可关闭，避免系统提示词出现工具选型。
    data_source_map_enabled: bool = True
    # 共享"环境空气质量标准过渡阶段"段落开关：非大气项目（如声环境）关闭，
    # 避免把 PM10/PM2.5 限值写进不相关的系统提示词。
    air_quality_standard_transition: bool = True
    agent_workflow_modes: dict[str, WorkflowModeManifest] = Field(default_factory=dict)
    agent_workflow_parents: dict[str, WorkflowParentManifest] = Field(default_factory=dict)
    # Per-tool project options for shared tools (e.g. execute_sql_query
    # allowed_tables/exclude_tables/schema_description/alternate_table_hints,
    # query_xcai_city_history blocked-city rules).  Shared tool code reads these
    # instead of hardcoding project names; absent config keeps the shared
    # default behavior.
    tool_options: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # 固定问数工作流的项目声明：id 已注册时 tools 并集合并，未注册时按声明
    # 注册新工作流。项目专属工具元组只允许出现在 projects/<id>/project.yaml。
    fixed_query_workflow_tools: dict[str, FixedQueryWorkflowToolsDeclaration] = Field(
        default_factory=dict
    )
    # target_mode 子代理契约的项目声明：已有契约按字段覆盖，新 mode id 直接
    # 注册（如广东组分问数/组分专家）。共享契约不写死任何项目子模式。
    target_mode_contracts: dict[str, dict[str, str]] = Field(default_factory=dict)

    _valid_workflow_modes = field_validator("agent_workflow_modes")(valid_identifier_map)
    _valid_workflow_parents = field_validator("agent_workflow_parents")(valid_identifier_map)

    @model_validator(mode="after")
    def validate_workflow_modes(self):
        children = set(self.agent_workflow_modes)
        if children & set(self.agent_workflow_parents):
            raise ValueError("workflow child modes cannot be parents")
        for mode in children:
            if not self.agent_mode_tools.get(mode) or mode not in self.mode_prompt_files:
                raise ValueError(f"workflow child {mode} requires explicit tools and prompt")
            if {"call_sub_agent", "run_agent_workflow"} & set(self.agent_mode_tools[mode]):
                raise ValueError(f"workflow child {mode} cannot delegate")
        for mode, policy in self.agent_workflow_parents.items():
            if set(policy.child_modes) - children:
                raise ValueError(f"workflow parent {mode} references undeclared child modes")
            if "run_agent_workflow" not in self.agent_mode_tools.get(mode, []):
                raise ValueError(f"workflow parent {mode} requires run_agent_workflow")
        return self

    _unique_tools = field_validator("tools")(unique)
    _unique_disabled_tools = field_validator("disabled_tools")(unique)
    _unique_fetchers = field_validator("fetchers")(unique)
    _valid_mode_prompt_files = field_validator("mode_prompt_files")(valid_identifier_map)
    _unique_agent_mode_tools = field_validator("agent_mode_tools")(unique_string_lists)
    _unique_agent_mode_extra_tools = field_validator("agent_mode_extra_tools")(unique_string_lists)
    _unique_agent_mode_deferred_tools = field_validator("agent_mode_deferred_tools")(unique_string_lists)

    @model_validator(mode="after")
    def validate_weather_history_worker(self):
        if self.weather_history is not None and self.fetchers is not None and "city_weather_history" not in self.fetchers:
            raise ValueError("weather_history requires the city_weather_history fetcher")
        return self


class KnowledgeManifest(StrictModel):
    collections: list[str] = Field(default_factory=list)
    # Logical bindings used by project-owned workflows. Values may be a
    # knowledge-base id or an exact knowledge-base name; runtime resolution
    # validates that the target is active and graph-enabled.
    bindings: dict[str, str] = Field(default_factory=dict)
    # Agent modes whose entry context gets deterministic graph entity-linking
    # (agent/context/graph_entry_context.py). Empty by default: no project is
    # affected until it opts in and binds a graph-enabled knowledge base.
    graph_entry_modes: list[str] = Field(default_factory=list)

    _unique_collections = field_validator("collections")(unique)
    _unique_graph_entry_modes = field_validator("graph_entry_modes")(unique)

    @field_validator("bindings")
    @classmethod
    def validate_bindings(cls, value: dict[str, str]) -> dict[str, str]:
        valid_identifier_map(value)
        normalized: dict[str, str] = {}
        for key, target in value.items():
            target = str(target).strip()
            if not target:
                raise ValueError(f"knowledge binding {key!r} must not be empty")
            normalized[key] = target
        return normalized


class ProjectManifest(StrictModel):
    schema_version: Literal[1]
    project: str
    modules: list[str] = Field(default_factory=list)
    frontend: FrontendManifest = Field(default_factory=FrontendManifest)
    backend: BackendManifest = Field(default_factory=BackendManifest)
    knowledge: KnowledgeManifest = Field(default_factory=KnowledgeManifest)
    scheduled_tasks_enabled: bool = True
    scheduled_tasks: list[str] = Field(default_factory=list)

    _valid_project = field_validator("project")(validate_identifier)
    _unique_modules = field_validator("modules")(unique)
    _unique_tasks = field_validator("scheduled_tasks")(unique)

    @model_validator(mode="after")
    def validate_internal_workflow_modes(self):
        if set(self.frontend.agent_modes) & set(self.backend.agent_workflow_modes):
            raise ValueError("internal workflow children cannot be frontend modes")
        return self


class ModuleManifest(StrictModel):
    schema_version: Literal[1]
    module: str
    dependencies: list[str] = Field(default_factory=list)

    _valid_module = field_validator("module")(validate_identifier)
    _unique_dependencies = field_validator("dependencies")(unique)


class ProjectContext(StrictModel):
    manifest: ProjectManifest
    module_manifests: dict[str, ModuleManifest]
    enabled_modules: frozenset[str]
