# 智能体开发规范

适用于新增场景、改造现有模式和评审编排方案。先写一个真实请求、预期交付物和不能越过的业务边界。分别判断缺少什么能力、用户如何进入、任务如何执行。三者可以组合。

## 先选最小改动

| 需求 | 首选 | 判断依据 |
| --- | --- | --- |
| 已有工具可取数，只缺分析方法或写作步骤 | Skill | 方法可复用，变化时无需改执行代码 |
| 缺数据访问、计算、制图或文件操作 | [Tool](tool-development.md) | 能定义清楚的输入、结果与失败条件，先查现有注册表 |
| 多个能力需要按项目开放、由用户开关 | [Plugin](plugin-development.md) | 复用工具和技能，声明依赖与默认状态 |
| 相同助手需要不同默认能力组合 | Entry | 在 backend.plugins.entries 配置，入口只调整默认集合和场景说明 |
| 已有模式能交付，仅需新增领域 | 优先组合现有插件、技能和入口 | 缺少独立能力包时才新建插件 |
| 用户需要持续监督任务、共同操作业务对象并验收 | [工作台](workbench-development.md) | 复用已有模式和插件，接入业务视图、任务与回执 |
| 必须长期维持独立角色、上下文或执行流程 | 评估新增 Agent Mode | 说明现有助手、入口及固定流程无法满足的具体约束 |

例如，给噪声监测加一个常用入口，先配置已有监测插件。缺少夜间分析方法就补技能，缺少等效声级数据再补取数工具。入口切换不授予数据权限。若需要强制复核的正式报告，沿用平台报告入口。

## 再选执行方式

1. **固定流程**。各阶段和顺序事先确定时，用代码表达依赖与失败条件。例行日报可配置定时任务 `execution_mode=workflow`，由 [任务执行器](../app/scheduled_tasks/executor/task_executor.py) 直接执行 handler。明确失败后是否允许重跑，避免重复推送。
2. **单助手循环**。需要根据中间证据决定下一步，且当前能力足够时直接完成。查询、比较、绘图即使有多步，也可在一个会话内完成。
3. **单次委派**。一个边界清楚的专业子任务需要独立上下文时，用 `call_sub_agent`。先核对[项目委派范围](../app/agent/workflow/delegation.py)与用户权限。项目设置 `backend.assistant_sub_agent_modes` 后按声明限制单次委派。
4. **动态 DAG**。拆分随输入变化，有可独立执行的分支且收益足以覆盖调度开销时，用 `run_agent_workflow`。例如运维风险分析按实际证据并行核查工单与站点异常，再合并结论。单次委派名单不决定 DAG 叶节点集合，按[工作流工具](../app/tools/agent_tools/run_agent_workflow.py)的父子模式限制执行。

委派时给出目标、数据范围、共享资源路径、交付格式和完成条件。叶节点禁止再次委派或编排。父 Agent 跟踪完成状态、核对证据、合并结果。遇到超时、取消或部分失败，说明缺失范围和对结论的影响。无法核实时停止推断。禁止通过委派、脚本或检索绕过授权和复核。

## 新增模式时逐项核对

- 写明现有模式失败的具体例子，说明新模式的职责、何时退出、需要哪些独立状态。单纯改名称、提示词语气或菜单位置时复用原模式。
- 沿[助手职责](../app/agent/prompts/assistant_role_contract.py)、[工具白名单](../app/agent/prompts/tool_registry.py)、[上下文构建](../app/agent/context/context_builder.py)检查接入点。系统提示词只写定位、流程和输出要求。工具按最小权限开放。
- 确认记忆范围、资源归属、能否委派及能否作为叶节点。用户私有数据缺身份时拒绝执行。按需接入前端，保留专属工作空间的编辑和复核流程。
- 通用机制先落 main，项目资产归项目分支。参考[插件设计](plugin-capability-design.md)与[上下文规范](agent-context-rules.md)。

## 如何验收

判断改动是否改善业务效果时，按[评测规范](agent-evaluation.md)冻结样本并配对比较。

用真实业务问题或脱敏样例回放，保留输入、预期、实际轨迹及差异。按改动选择检查项。

| 场景 | 在轨迹和最终交付中检查 |
| --- | --- |
| 正常请求 | 入口、可用工具、技能正文读取时机、模型收到的结果和交付物一致 |
| 相邻场景 | 原有流程仍可用，简单请求没有多余委派或上下文开销 |
| 插件关闭或用户切换 | 下一轮能力符合配置，无越权、跨用户资源或记忆泄漏 |
| 数据缺失、超时或取消 | 明确未完成部分，无无效循环、虚构结论或重复副作用 |

插件改动可从 `backend/tests/plugins/` 选测，上下文改动核对 `backend/tests/test_agent_mode_context_budget.py`。涉及查询遵循[查询规范](query-tool-development.md)。记录未执行项及原因。

## 设计依据

[OpenAI 实践指南](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/)建议先扩展单智能体能力。[Anthropic 的架构实践](https://www.anthropic.com/research/building-effective-agents)强调按效果与成本逐步增加复杂度。[LangGraph 工作流说明](https://docs.langchain.com/oss/python/langgraph/workflows-agents)区分预定路径与动态决策。上面的入口、权限和委派约束来自溯源代码。
