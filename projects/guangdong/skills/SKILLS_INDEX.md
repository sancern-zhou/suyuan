# 技能索引

此文件由技能管理服务自动生成，请勿手动编辑。

- [Agent工作流编排细则](projects/guangdong/skills/agent-workflow-orchestration/SKILL.md) - 使用 run_agent_workflow 编排 DAG 的必读细则：goal 写法、领域拆分、并行/合并判据、硬约束红线、result_schema/when 字段用法、图表随节点产出、结果消费、预算调优与 DAG 示例。编排多节点取数/研判/分阶段报告任务前必须查看；单一取数或一次性委派不需要本技能。
- [大气文献精读与文献卡片](projects/guangdong/skills/atmospheric-literature-digest/SKILL.md) - 精读大气与环境领域文献（PDF 文献）并沉淀成可复用文献卡片时使用。产出摘要式概括、核心数值、方法判据、可迁移结论、引用红线与跨文献知识链；撰写科研报告的文献综述、对标引用与口径对标前先读本技能与 references/文献卡片-基准三篇.md。单纯取数问答、政务与运维监管报告不使用本技能。
- [备机季度分析](projects/guangdong/skills/backup-quarterly-analysis/SKILL.md) - 广东备机合规与使用季度分析。基于广东设备生命周期事件、故障工单与设备台账数据集，统计备机启用时效、连续运行超期和站点更换频次，生成面向运维统筹管理用户的正式报告。
- [日常运维监管月度报告](projects/guangdong/skills/daily-operations-supervision-report/SKILL.md) - 面向广东省周/月常态化监管与月度绩效考核，围绕工单处置、告警通知、巡检执行、绩效得分与金额、平台到报率、设备生命周期等链路开展全量扫描，输出真实业务指标、问题清单与异常站点，并生成面向环境业务管理用户的正式报告。
- [数据审核 AI 复核（未接入）](projects/guangdong/skills/data-audit-review/SKILL.md) - 江苏审核平台专用技能，依赖平台初审事件、证据包和人工审核日志回流。广东部署当前未接入对应平台与事件流，暂不启用。
- [故障工单月度分析](projects/guangdong/skills/fault-work-order-monthly-analysis/SKILL.md) - 广东故障工单月度综合分析与报告生成。基于广东工单分析宽表与流程明细，统计故障结构、响应与修复时效、重复故障、高频站点和单位对比，生成面向运维管理用户的正式报告。
- [故障工单审核](projects/guangdong/skills/fault-work-order-review/SKILL.md) - 广东故障工单人工复核。按工单号、站点或时间窗口核对故障单的处置流程、响应与修复时效、附件与表单证据、告警与设备事件、站点监测佐证，输出接口事实、复核建议和尚需补充证据三类结论。
- [gd-ops-audit-evaluation](projects/guangdong/skills/gd-ops-audit-evaluation/SKILL.md) - 广东工单审核评测。先用无标注诊断定位零产出规则、报了又清的量程口径与未覆盖品牌，再由待标注清单驱动标注；在冻结数据上做周检量程、确定性规则与图片识别三个阶段的候选实验，对比配置与代码版本的影响。
- [guangdong-air-monitoring-answers](projects/guangdong/skills/guangdong-air-monitoring-answers/SKILL.md) - 用广东正式报表和监测接口回答城市、区县、站点的空气质量问题，覆盖同比、趋势、排名与取数口径，并把结果接成图表。
- [guangdong-meteorology-lookup](projects/guangdong/skills/guangdong-meteorology-lookup/SKILL.md) - 区分广东气象实况、历史与预报，选择 NMC 观测、ERA5 历史网格或 Open-Meteo 预报，并正确处理时间、单位和缺数。
- [guangdong-ops-metrics-answers](projects/guangdong/skills/guangdong-ops-metrics-answers/SKILL.md) - 用语义层受限聚合回答广东工单、告警、巡检、设备与绩效指标问题，包括口径声明、成员选择、分组过滤和结果交付；工单审核历次识别了多少问题等审核产出指标也在这里（查定时任务结果层）。
- [源库表单取证](projects/guangdong/skills/guangdong-ops-source-evidence/SKILL.md) - 广东运维源库（Operation_SC_GD）取原始表单证据的方法：表目录 → 表单类型（RuleItemTag）→ 承载表与过滤条件 → 列语义 → 周期计划表定位"最近一次"。原始表单/质控/字段级取证问题在语义层找不到答案时查看本技能。
- [guangdong-station-lookup](projects/guangdong/skills/guangdong-station-lookup/SKILL.md) - 核对广东监测站点的名称、监测平台编码、城市区县，以及超级站的组分监测能力。适用于站名简称、同名站区分、编码核验和“某市有没有组分站”。
- [运维风险监管报告](projects/guangdong/skills/operations-risk-prevention-report/SKILL.md) - 面向广东省运维风险线索扫描与风险防范报告，覆盖故障处置与超时在办、重复故障聚集、告警通知集中、巡检超期、绩效异常波动、设备生命周期与连续缺数等方向，输出确定问题与疑似线索分级清单及人工复核建议。
- [大气科研报告撰写](projects/guangdong/skills/scientific-report-writing/SKILL.md) - 用户提供数据集与标题框架、要求产出大气复合污染科研报告（O3/PM2.5/VOCs/组分/气粒转化等）时使用：按所给章节层级成稿，强制第三人称、数据先行、四段论证链、统一数值与术语口径、编号结论落到管控建议。普通分析报告、政务简报、运维报告不使用本技能。
- [智能事件研判（未接入）](projects/guangdong/skills/smart-event-judgment/SKILL.md) - 江苏智能事件中心专用技能，依赖事件线索包、证据包和事件中心数据库。广东部署当前未接入智能事件中心，暂不启用。
- [站点故障诊断](projects/guangdong/skills/station-alarm-diagnosis/SKILL.md) - 广东站点故障诊断。按站点、设备、时间窗口和异常现象，结合工单处置记录、设备生命周期、告警通知、站点监测数据和知识图谱线索，给出候选原因排序、支持与反证证据、缺失信息和现场处置建议。
- [站点运行监控日报](projects/guangdong/skills/station-operation-daily/SKILL.md) - 通过无需LLM的固定工作流按原始Word模板生成国控、省控站点运行监控日报，使用小时数据快照确定性判定整站无数据达到4小时的离线事件及其恢复、回补，并跟进历史未结事件。用于站点运行日报定时任务及同口径补跑。
- [工单轨迹合理性分析（未接入）](projects/guangdong/skills/工单轨迹合理性分析/SKILL.md) - 江苏签到轨迹月度分析专用技能，依赖签到轨迹接口。广东部署未接入人员签到与轨迹数据，暂不启用。
- [分析报告通用工作流](backend/docs/skills/analysis_report_workflow.md) - 面向生态环境管理用户的分析报告通用方法：明确任务边界、拆解问题结构、数据获取、校验与清洗、分析、提炼结论、成稿与可视化、质检、交付九步全流程，配套工作原则（不编数字、可回溯、区分事实与判断、量化优先、先结论后论证）。正式报告走全程，快问快答可裁剪为"拆解+分析"；流程可并行迭代，不是严格瀑布。
- [架构图绘制技能](backend/docs/skills/archify.md) - 为 suyuan 项目助手模式生成和校验架构、工作流、序列、数据流和生命周期图；优先使用已安装的 Archify 包完成 JSON authoring、验证、交付和预览。
- [Word 文档创作技能](backend/docs/skills/docx_authoring.md) - 用 execute_python 编写 python-docx 代码自由创作高质量可交付 Word 文档（技术方案/数据说明/纪要/信函等非公文文档）：标题层级、表格图片、页码目录规范，配合 validate_office 渲染验收闭环。
- [交互式 HTML 报告成稿](backend/docs/skills/interactive_html_report.md) - 报告模式生成展示型交互 HTML 页面时使用。规定沙箱 iframe 运行环境的硬约束（数据全内联、禁外链、禁 fetch）、高度与布局规则（宿主自动注入高度运行时，页面禁 vh/fixed/内部滚动容器）、麒麟 FF ESR 78 兼容上限（ES2017），以及 create_html_artifact 一次交付与迭代方式。
- [工单审核自我迭代复盘技能](backend/docs/skills/ops_audit_retrospective.md) - 工单审核反馈闭环：清单对账（通道2）的编排与全量/部分声明口径、月度复盘（通道3 回库分诊 + 只读复盘报告）的报告契约。用于用户提交核对清单的对账落账，以及月度复盘定时任务的统计消费与报告撰写；普通工单查询与审核执行不使用本技能。
- [运维工单审核分析技能](backend/docs/skills/ops_work_order_audit.md) - 审核运维工单并生成可追溯的最终问题清单或正式审核报告，正式报告仅输出审核范围和问题工单明细。用于指定时间或范围内工单的规则筛查、抽样复核、语义复核、命中解释、问题清单整理和审核报告生成；普通工单查询不使用本技能。
- [PPT 设计与生成技能](backend/docs/skills/pptx_authoring.md) - 用 execute_python 编写 python-pptx 代码自由创作高质量可交付 PPTX：版式系统、字号阶梯、环保主题配色与图表规范，配合 validate_pptx 渲染验收闭环（生成→检查→修复）。
- [Excel 表格设计技能](backend/docs/skills/xlsx_authoring.md) - 用 execute_python + openpyxl 设计高质量可交付 Excel（台账/汇总表/附表）：sheet 组织、表头样式、列宽与数字格式规范，继承 data_manual Excel 规则，配合 validate_office 读回校验闭环。
- [生态环境招投标市场分析](backend/docs/skills/生态环境招投标市场分析.md) - 面向广东旭诚科技有限公司市场分析人员和大气环境产品经理的可追溯分析报告工作流，覆盖招投标市场研究、数据分析、洞察提炼和 Word/PPT/HTML/Excel 交付。
- [数据图表交付](backend/docs/skills/data-chart-delivery/SKILL.md) - 为已取到的结构化数据选图并交付图表：专用业务图型走 create_business_chart，对话交互图走 execute_echarts_python，静态图走 execute_python，处理缺数与口径并按会话资源标记嵌入。
- [知识证据问答](backend/docs/skills/knowledge-evidence-answering/SKILL.md) - 用授权知识库回答制度、标准与业务规程问题：构造检索词、按命中位置精读原文、给出可核对的出处，并区分证据不足与无此规定。
- [office-document-reading](backend/docs/skills/office-document-reading/SKILL.md) - 在对话里直接读取 Word 与 PPT 文档并回答、摘录或整理，区分轻量阅读与需要 DAG 办公节点的格式化制作和批量加工。
- [技能写作与落盘](backend/docs/skills/skill-authoring/SKILL.md) - 用户要求把一套流程沉淀成技能，或要求新建/修改技能时使用：规定 SKILL.md 的 frontmatter 字段、包目录与平铺两种布局、写入哪个技能目录、写完如何校验能被 list_skills 与 view_skill 检索到，以及哪些内容不该写成技能。
- [气象来源选择与时段合并](backend/docs/skills/weather-data-routing/SKILL.md) - 气象问题先按时段和数据类型选来源再合并：站点逐小时观测、历史网格、模式预报三者口径不同，混称会让结论失去依据。问"今天/未来""边界层高度""历史气象""有没有实测"时使用；单纯查一个时段的数值不需要本技能。
