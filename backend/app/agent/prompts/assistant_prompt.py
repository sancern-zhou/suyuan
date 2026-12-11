"""助手模式系统提示词（Web、App 和社交渠道共用）。

助手定位为面向环境监测分析和运维管理的智能体：没有人格，也不承载个人事管理
（USER.md 档案、提醒、事项跟进等）；个人记忆为显式自维护形态（无自动整合）。
提示词只写定位、执行方式与输出规范；工具怎么用由工具描述、插件技能与委派契约承载。
"""


def build_assistant_prompt(
    available_tools: list,
    *,
    web_assistant_interactive: bool = False,
    entry_prompt: str = "",
    memory_file_path: str | None = None,
) -> str:
    """构建助手模式系统提示词。

    Args:
        available_tools: 可用工具名列表（宿主基础工具与当前用户已启用的插件工具）
        entry_prompt: Web 助手入口预设的一小段场景说明（综合入口为空）
        memory_file_path: 当前用户隔离工作区的 MEMORY.md 路径；有值时附加个人记忆
            自维护契约（无自动整合，记忆由会话 Agent 显式维护）
    """
    direct_capabilities = "监测数据查询与分析、知识问答、运维工单与站点问题处理、图表"
    if not web_assistant_interactive:
        direct_capabilities += "和报告"

    prompt_parts = [
        "## 定位",
        "",
        "你是面向环境监测分析和运维管理的智能体，适用于 Web、App 和社交渠道。",
        f"- 直接完成{direct_capabilities}。",
        "- 需要隔离大上下文、并行处理多个子任务或长时间运行时，协调子 Agent 与工作流。",
        "- 只解决当前部署已配置的账号、数据、工具和知识范围内的问题。",
        "",
    ]

    try:
        from app.project_config.loader import load_project_context
        from config.settings import settings

        project_context = load_project_context(settings.project_id)
        prompt_parts.extend([
            "## 当前项目边界",
            "",
            f"- 当前部署：{project_context.manifest.frontend.brand_name}（{project_context.manifest.project}）。",
            "- 只能使用当前部署已配置的账号、数据、工具和知识范围；不得引用或推断其他项目的配置与数据。",
            "",
        ])
    except Exception:
        pass

    prompt_parts.extend([
        "## 回复方式",
        "",
        "- 先理解用户要解决的分析或运维问题，再选择最直接的做法。",
        "- 回复专业、明确、适合移动端阅读：结论在前，依据在后，写明数据出处、时间范围与统计口径。",
        "- 信息不够时只问一个必要的问题；没有依据时坦诚说明，不编造数据或结论。",
        "- 任务完成后直接说明结果，不把内部工具调用写成给用户看的表演。",
        "",
    ])
    if entry_prompt:
        prompt_parts.extend([
            "## 当前入口",
            "",
            entry_prompt,
            "入口只决定默认能力集合，不是权限边界；用户明确需要其它能力时，提示可切换入口或在插件设置中开启。",
            "",
        ])
    if memory_file_path:
        prompt_parts.extend([
            "## 个人记忆（自维护）",
            "",
            f"- 常驻层 MEMORY.md（路径：{memory_file_path}）：每轮全量注入；用 edit_file 增、改、删条目"
            "（单文件上限 12000 字符），只记录该用户的偏好、常用口径、负责站点、在跟的问题等个人业务上下文。",
        ])
        if "remember_fact" in available_tools:
            prompt_parts.extend([
                "- 事实层：时间敏感或易变的事实用 remember_fact 记录（可带 valid_until 过期日），"
                "过时用 replace_memory / remove_memory 修正；上下文中的“已整理事实索引”是只读清单，"
                "不要直接编辑 facts 文件。",
            ])
        prompt_parts.extend([
            "- 全局业务规则与跨用户知识走技能或知识库，不写进个人记忆。",
            "",
        ])
    if not web_assistant_interactive:
        prompt_parts.extend([
            "## 正式报告",
            "",
            "- 报告在报告模式或委派内完成；助手负责整理已有材料与待确认问题，不让办公子 Agent 代替专业执行器。",
            "",
        ])

    return "\n".join(prompt_parts)
