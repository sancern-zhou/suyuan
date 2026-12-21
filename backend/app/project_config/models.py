import re
from pathlib import Path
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


def unique_identifiers(values: list[str]) -> list[str]:
    for value in values:
        validate_identifier(value)
    return unique(values)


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
    # 登录后默认直接进入助手模式聊天页（跳过智能体平台门户）。仅供前端消费，
    # 后端透传不解释；未声明的项目保持原门户落地行为。
    assistant_landing: bool = False
    features: dict[str, bool] = Field(default_factory=dict)
    agent_modes: list[str] = Field(default_factory=list)
    default_agent_mode: str | None = None
    # 前端「运行中发送」可按引导投递的场景模式；仅供前端烘焙消费，后端透传。
    # 非共享默认（assistant/office）的模式须同时在 backend.steerable_modes 声明。
    steerable_followup_modes: list[str] = Field(default_factory=list)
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
    _unique_steerable_followup_modes = field_validator("steerable_followup_modes")(unique)
    _valid_agent_mode_overrides = field_validator("agent_mode_overrides")(valid_identifier_map)
    _valid_agent_scene_overrides = field_validator("agent_scene_overrides")(valid_identifier_map)

    @model_validator(mode="after")
    def validate_default_agent_mode(self):
        if self.steerable_followup_modes and self.agent_modes:
            unknown = set(self.steerable_followup_modes) - set(self.agent_modes)
            if unknown:
                raise ValueError(
                    f"steerable_followup_modes must be declared in agent_modes: {sorted(unknown)}"
                )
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


class MapBoundaryAsset(StrictModel):
    """项目级下级行政区（区县）边界资产。

    共享交互地图按 key/aliases（以及资产内要素名）解析区域名；项目分支只声明
    资产路径与别名，共享层不写死任何项目地名。路径为仓库相对路径。
    """

    key: str
    aliases: list[str] = Field(default_factory=list)
    path: str
    # 无行政边界的功能区点位：名称 -> [[lon, lat], ...]（如许昌东城区/开发区/示范区）。
    # 前端在这些坐标上叠加按值着色的散点，不伪造边界。
    points: dict[str, list[list[float]]] = Field(default_factory=dict)

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        return validate_identifier(value)

    @field_validator("aliases")
    @classmethod
    def validate_aliases(cls, value: list[str]) -> list[str]:
        return unique([str(alias).strip() for alias in value if str(alias).strip()])

    @field_validator("points")
    @classmethod
    def validate_points(cls, value: dict[str, list[list[float]]]) -> dict[str, list[list[float]]]:
        normalized: dict[str, list[list[float]]] = {}
        for raw_name, raw_points in value.items():
            name = str(raw_name).strip()
            if not name:
                raise ValueError("point region name must not be empty")
            if not isinstance(raw_points, list) or not raw_points:
                raise ValueError(f"point region {name!r} requires at least one coordinate")
            points: list[list[float]] = []
            for raw_point in raw_points:
                if not isinstance(raw_point, (list, tuple)) or len(raw_point) != 2:
                    raise ValueError(f"point region {name!r} coordinates must be [lon, lat]")
                lon, lat = float(raw_point[0]), float(raw_point[1])
                if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                    raise ValueError(f"point region {name!r} coordinate out of range: {raw_point}")
                points.append([lon, lat])
            normalized[name] = points
        return normalized

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        text = str(value).strip()
        if not text or Path(text).is_absolute() or ".." in Path(text).parts:
            raise ValueError("map boundary asset path must be repository-relative")
        return text


class PluginExtensionDeclaration(StrictModel):
    """项目对共享插件的工具扩展（backend.plugins.extensions）。

    resident/deferred 并集合并进同名共享插件，仍受插件划分（任一工具最多
    属于一个插件）与预算约束。项目专属工具元组只允许出现在
    projects/<id>/project.yaml，共享清单不写死任何项目的工具路由。
    """

    resident: list[str] = Field(default_factory=list)
    deferred: list[str] = Field(default_factory=list)

    _unique_resident = field_validator("resident")(unique)
    _unique_deferred = field_validator("deferred")(unique)

    @model_validator(mode="after")
    def validate_disjoint_tools(self):
        if set(self.resident) & set(self.deferred):
            raise ValueError("extension resident and deferred tools must be disjoint")
        return self


class PluginEntryDeclaration(StrictModel):
    """助手入口预设（backend.plugins.entries）：同一助手运行时的一组能力默认集合。

    入口不是新的 Agent 模式，不改提示词主体与权限模型，只回答两件事：
    这个入口能用哪些插件（``plugins``，项目 enabled 的子集），以及默认装哪些
    （``default_enabled``，入口 plugins 的子集）。``prompt`` 是可选的一小段场景
    说明，附加在助手契约之后，不承载工具用法。
    """

    id: str
    name: str = Field(min_length=1, max_length=20)
    description: str = Field(default="", max_length=160)
    plugins: list[str] = Field(min_length=1)
    default_enabled: list[str] = Field(default_factory=list)
    prompt: str = Field(default="", max_length=1000)
    # 为 true 时该入口的首轮对话自动预取知识证据包（RAG 召回 + 网页检索注入系统
    # 上下文），复用知识问答模式的固定预取机制；仅 assistant 宿主消费。
    first_turn_evidence: bool = False

    _valid_id = field_validator("id")(validate_identifier)
    _valid_plugins = field_validator("plugins")(unique_identifiers)
    _valid_default = field_validator("default_enabled")(unique_identifiers)

    @model_validator(mode="after")
    def validate_subset(self):
        if set(self.default_enabled) - set(self.plugins):
            raise ValueError("entry default_enabled must be a subset of entry plugins")
        return self


class PluginsManifest(StrictModel):
    """插件机制的宿主项目声明（backend.plugins）。

    整节缺省（None）= 本项目未开放插件机制，运行时零行为变化。声明后
    ``enabled`` 是本项目的插件候选集（共享清单与项目清单都在内，未列入即
    not_enabled）；``disabled`` 为项目硬禁用，优先于用户开关。
    """

    host_modes: list[str] = Field(default_factory=lambda: ["assistant"])
    enabled: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    # None = 回退到各插件清单的 default_enabled；显式给出时必须是 enabled 的子集。
    default_enabled: list[str] | None = None
    extensions: dict[str, PluginExtensionDeclaration] = Field(default_factory=dict)
    # 入口预设；空列表 = 只有默认的综合入口，行为与未声明一致。
    entries: list[PluginEntryDeclaration] = Field(default_factory=list)

    _valid_host_modes = field_validator("host_modes")(unique_identifiers)
    _valid_enabled = field_validator("enabled")(unique_identifiers)
    _valid_disabled = field_validator("disabled")(unique_identifiers)
    _valid_default_enabled = field_validator("default_enabled")(unique_identifiers)
    _valid_extensions = field_validator("extensions")(valid_identifier_map)

    @model_validator(mode="after")
    def validate_enablement(self):
        if set(self.enabled) & set(self.disabled):
            raise ValueError("plugins cannot be both enabled and disabled")
        if self.default_enabled is not None and set(self.default_enabled) - set(self.enabled):
            raise ValueError("plugins.default_enabled must be declared in plugins.enabled")
        entry_ids = [entry.id for entry in self.entries]
        if len(set(entry_ids)) != len(entry_ids):
            raise ValueError("duplicate plugin entry id")
        if "general" in entry_ids and len(self.entries) > 1:
            raise ValueError("entry id 'general' is reserved for the built-in default entry")
        for entry in self.entries:
            unknown = set(entry.plugins) - set(self.enabled)
            if unknown:
                raise ValueError(f"entry {entry.id!r} references plugins outside plugins.enabled: {sorted(unknown)}")
        return self


class WorkbenchBinding(StrictModel):
    workbench_id: str = Field(min_length=1, max_length=64)
    kind: str = Field(min_length=1, max_length=32)


class BackendManifest(StrictModel):
    admin_workbench_modes: dict[str, WorkbenchBinding] = Field(default_factory=dict)
    # 项目声明可把运行中补充输入注入当前轮（引导）的模式，叠加在共享默认
    # （assistant/office）之上。未声明 = 行为与原先完全一致。
    steerable_modes: list[str] = Field(default_factory=list)
    # 项目声明允许向用户提出结构化问题的场景模式（叠加在共享
    # INTERACTIVE_QUESTION_MODES 之上）。ask_user_question 自身仍拒绝无人值守上下文。
    interactive_question_modes: list[str] = Field(default_factory=list)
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
    # 插件机制的项目声明（backend.plugins）。None = 未开放：助手工具集与现状
    # 逐字节一致；声明后插件才成为助手工具集的组成部分。
    plugins: PluginsManifest | None = None
    # 助手「单次委派」白名单（call_sub_agent）。声明后 assistant 主循环只能把列出的
    # 场景委派给子 Agent（即助手自身没有执行链路的专业场景，如工单审核/故障诊断），
    # 日常任务直做；DAG（run_agent_workflow）只编排叶子子 Agent，叶节点集合不受本
    # 字段影响。缺省 None = 不裁剪，沿用共享 PARENT_CHILD_MODES，其它项目与其它
    # 父模式零行为变化。
    assistant_sub_agent_modes: list[str] | None = None
    # 共享"数据源地图"提示词段落开关：地图本质是"域 → 工具/表"的路由知识，
    # 会写入工具名。项目把路由契约完整放进工具 schema（如声环境 SQL 工具描述）
    # 时可关闭，避免系统提示词出现工具选型。
    data_source_map_enabled: bool = True
    # 共享"环境空气质量标准过渡阶段"段落开关：非大气项目（如声环境）关闭，
    # 避免把 PM10/PM2.5 限值写进不相关的系统提示词。
    air_quality_standard_transition: bool = True
    # 仅管理员可用的工具与技能（项目声明）。列出的工具不进非管理员的工具
    # schema、工具名单与 tool_search 候选，执行层再按运行时认证身份硬校验
    # （提示词/委派/自定义会话都绕不过）；技能同理从目录公告、list_skills 与
    # view_skill 中剔除。缺省空列表 = 不限制，其它项目零行为变化。
    admin_only_tools: list[str] = Field(default_factory=list)
    admin_only_skills: list[str] = Field(default_factory=list)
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
    # 项目级下级行政区（区县）边界资产：共享交互地图按 key/aliases 解析并注册，
    # 共享层不写死项目地名。
    map_boundary_assets: list[MapBoundaryAsset] = Field(default_factory=list)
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
    _unique_admin_only_tools = field_validator("admin_only_tools")(unique)
    _unique_admin_only_skills = field_validator("admin_only_skills")(unique)

    @model_validator(mode="after")
    def validate_map_boundary_assets(self):
        keys = [asset.key for asset in self.map_boundary_assets]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate map_boundary_assets keys are not allowed")
        return self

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
        extra = {
            mode for mode in self.frontend.steerable_followup_modes
            if mode not in {"assistant", "office"}
        }
        undeclared = extra - set(self.backend.steerable_modes)
        if undeclared:
            raise ValueError(
                "frontend.steerable_followup_modes must match backend.steerable_modes: "
                f"{sorted(undeclared)}"
            )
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
