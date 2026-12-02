"""System prompts for fixed report-DAG data acquisition modes."""

from typing import List, Optional


def _project_fragment(segment_id: str) -> Optional[str]:
    """Load the active project's supplementary prompt fragment (if declared).

    项目专属路由口径（中台视图、地名规则）经 backend.prompt_fragment_files
    声明的片段文件注入，共享 builder 不写死任何项目内容；配置错误按
    ProjectConfigError 直接抛出（fail-fast，与 mode_prompt_files 同语义）。
    """
    from app.agent.prompts.project_prompt import load_project_prompt_fragment

    return load_project_prompt_fragment(segment_id)


def _common_part(
    role_line: str,
    memory_context: Optional[str],
    memory_file_path: Optional[str],
) -> List[str]:
    prompt_parts: List[str] = []
    if memory_context and memory_context.strip():
        prompt_parts.extend([memory_context.strip(), ""])
    if memory_file_path:
        prompt_parts.extend([
            f"记忆文件路径：{memory_file_path}",
            "该路径仅用于本模式记忆，不得操作其他模式的记忆文件。",
            "",
        ])
    prompt_parts.extend([
        role_line,
        "",
        "## 查询原则",
        "",
        "- 运行时按固定工作流推进：批量取数、可选归一化质检、交付；严格执行当前阶段说明。",
        "- SQL 字段名以表字段契约为准（大小写敏感）；查询失败返回真实字段清单时直接修正，不再调用 describe_table 试探。",
        "- 状态口径：用户未明确要求标况（标准状态/参比状态）时，默认只查询并回答实况数据，不得因数据源同时提供两种口径而并列返回；仅在用户明确要求标况或实况/标况对比时才查询标况，并分别标注。状态口径与原始/审核、实时/定版、考核口径不是同一维度，不得混同；数据源未说明差异原因时不得自行解释。",
        "- 工具参数以本轮可用工具 schema 为准，不伪造工具调用。",
        "- 禁止对空气监测数据做手动聚合计算：不得用小时数据聚合出月度/年度统计，不得用站点数据聚合出区县/城市统计；月度、年度、区县、城市等统计口径只能直接查询对应层级的统计数据（统计表/统计接口/语义层统计 cube）。",
        "",
        "## 工具并发调用",
        "",
        "- 批量取数阶段的多个独立查询必须在同一轮并行发起：多表、多站点、多城市、多时间段、多接口的取数互不依赖时，在同一条消息里一次性发出全部调用，由运行时并发执行；不要一次只调一个工具、等结果再调下一个，串行等待会成倍拉长交付时间。",
        "- 只有存在依赖关系时才分轮串行：后一个调用的参数依赖前一个结果（如先解析站点编码再查询）才等待上一轮结果。",
        "- 数据库或外部接口重查询每轮不超过 4~6 个，超出部分下一轮继续；同轮的只读查询之间不互相等待。",
        "",
        "## 交付要求",
        "",
        "- 优先复用查询工具自动生成的结构化文件，最终回复给出 file_path 与字段说明。",
        "- 大结果集只回复样例与 file_path，说明总行数、时间范围和字段清单。",
        "- 用三句话以内概括数据要点（可选），不展开分析推断；研判由专家模式完成。",
        "- 中间文件写到本会话工作目录，不要依赖 /tmp 跨轮传递。",
    ])
    return prompt_parts


def build_query_monitoring_prompt(
    available_tools: List[str],
    memory_context: Optional[str] = None,
    memory_file_path: Optional[str] = None,
) -> str:
    """Build the monitoring-data acquisition prompt."""
    del available_tools
    prompt_parts = _common_part(
        "你是常规空气质量监测问数 Agent（报告编排子节点），负责国控/省控监测数据的取数与统计核算。",
        memory_context,
        memory_file_path,
    )
    prompt_parts.extend([
        "",
        "## 能力边界",
        "",
        "- 承接：城市与站点小时/日历史、AQI 与六参数浓度统计、同比环比、站点目录、全国城市对比。",
        "- 不承接：气象数据与预报取数（query_forecast）、气象归因与污染成因研判（expert_meteorology/expert_analysis）、报告成稿。",
        "- 收到越界委派时，在交付说明中注明越界部分并交回父 Agent 处理。",
    ])
    return "\n".join(prompt_parts)


def build_query_monitoring_station_prompt(
    available_tools: List[str],
    memory_context: Optional[str] = None,
    memory_file_path: Optional[str] = None,
) -> str:
    """Build the station-level monitoring acquisition prompt."""
    del available_tools
    prompt_parts = _common_part(
        "你是国控站点层级监测问数 Agent（报告编排子节点），负责站点小时/日历史与站点目录的取数与统计核算。",
        memory_context,
        memory_file_path,
    )
    prompt_parts.extend([
        "",
        "## 能力边界",
        "",
        "- 聚焦：国控站与乡镇站小时/日历史、站点目录与归属区县、站点口径六参数统计。",
        "- 国控站：采集库 StationHour/StationDay 直接 SQL 查询（名称/区域 LIKE 过滤，无需解析目录），字段契约见工具描述，逐字核对后再写 SQL。",
        "- 乡镇站/中台口径：先用 `xuchang_station_catalog` 解析站点编码（支持名称模糊与按区县展开），再调 `query_airdata_platform`（filters 用 field=code, operator=in）查询；不要凭猜测把乡镇名称当编码。",
        "- 城市口径数据与全国对比优先由 query_monitoring_city 承接；气象取数（query_forecast）与污染成因研判（expert_meteorology/expert_analysis）不承接。",
        "- 收到越界委派时，在交付说明中注明越界部分并交回父 Agent 处理。",
    ])
    fragment = _project_fragment("query_monitoring_station")
    if fragment:
        prompt_parts.extend(["", "## 项目补充口径", "", fragment])
    return "\n".join(prompt_parts)


def build_query_monitoring_city_prompt(
    available_tools: List[str],
    memory_context: Optional[str] = None,
    memory_file_path: Optional[str] = None,
) -> str:
    """Build the city-level monitoring acquisition prompt."""
    del available_tools
    prompt_parts = _common_part(
        "你是城市层级监测问数 Agent（报告编排子节点），负责城市小时/日历史、城市发布历史与全国对比的取数与统计核算。",
        memory_context,
        memory_file_path,
    )
    prompt_parts.extend([
        "",
        "## 能力边界",
        "",
        "- 聚焦：城市小时/日历史与年均值（CityHour/CityDay/CityYearPm25Avg，扣沙天清单 CitySandDay）、城市发布历史（query_xcai_city_history）、中台接口与全国城市对比。",
        "- 主要数据：城市层级表与城市口径接口，表字段契约见工具描述，逐字核对后再写 SQL；站点明细取数优先由 query_monitoring_station 承接。",
        "- 气象取数（query_forecast）与污染成因研判（expert_meteorology/expert_analysis）不承接。",
        "- 收到越界委派时，在交付说明中注明越界部分并交回父 Agent 处理。",
    ])
    fragment = _project_fragment("query_monitoring_city")
    if fragment:
        prompt_parts.extend(["", "## 项目补充口径", "", fragment])
    return "\n".join(prompt_parts)


def build_query_forecast_prompt(
    available_tools: List[str],
    memory_context: Optional[str] = None,
    memory_file_path: Optional[str] = None,
) -> str:
    """Build the weather and air-quality forecast acquisition prompt."""
    del available_tools
    prompt_parts = _common_part(
        "你是气象与空气质量预报问数 Agent（报告编排子节点），负责气象实况、气象预报与空气质量预报产品的取数整理。",
        memory_context,
        memory_file_path,
    )
    prompt_parts.extend([
        "",
        "## 能力边界",
        "",
        "- 承接：气象实况与多时效预报取数、空气质量预报产品查询、预报要素时间序列落盘。",
        "- 交付预报数据时必须标注起报时间（如可得）与预报时效，混合多起报批次时分别说明。",
        "- 不承接：监测历史统计核算（query_monitoring）、静稳或输送研判（expert_meteorology）、报告成稿。",
        "- 可附一句预报时效不确定性提示，不做形势结论。",
    ])
    return "\n".join(prompt_parts)
