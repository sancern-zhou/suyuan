# 技能索引

此文件由技能管理服务自动生成，请勿手动编辑。

- [分析报告通用工作流](backend/docs/skills/analysis_report_workflow.md) - 面向生态环境管理用户的分析报告通用方法：明确任务边界、拆解问题结构、数据获取、校验与清洗、分析、提炼结论、成稿与可视化、质检、交付九步全流程，配套工作原则（不编数字、可回溯、区分事实与判断、量化优先、先结论后论证）。正式报告走全程，快问快答可裁剪为"拆解+分析"；流程可并行迭代，不是严格瀑布。
- [架构图绘制技能](backend/docs/skills/archify.md) - 为 suyuan 项目助手模式生成和校验架构、工作流、序列、数据流和生命周期图；优先使用已安装的 Archify 包完成 JSON authoring、验证、交付和预览。
- [Word 文档创作技能](backend/docs/skills/docx_authoring.md) - 用 execute_python 编写 python-docx 代码自由创作高质量可交付 Word 文档（技术方案/数据说明/纪要/信函等非公文文档）：标题层级、表格图片、页码目录规范，配合 validate_office 渲染验收闭环。
- [交互式 HTML 报告成稿](backend/docs/skills/interactive_html_report.md) - 报告模式生成展示型交互 HTML 页面时使用。规定沙箱 iframe 运行环境的硬约束（数据全内联、禁外链、禁 fetch）、高度与布局规则（宿主自动注入高度运行时，页面禁 vh/fixed/内部滚动容器）、麒麟 FF ESR 78 兼容上限（ES2017），以及 create_html_artifact 一次交付与迭代方式。
- [工单审核自我迭代复盘技能](backend/docs/skills/ops_audit_retrospective.md) - 工单审核反馈闭环：清单对账（通道2）的编排与全量/部分声明口径、月度复盘（通道3 回库分诊 + 只读复盘报告）的报告契约。用于用户提交核对清单的对账落账，以及月度复盘定时任务的统计消费与报告撰写；普通工单查询与审核执行不使用本技能。
- [运维工单审核分析技能](backend/docs/skills/ops_work_order_audit.md) - 审核运维工单并生成可追溯的最终问题清单或正式审核报告，正式报告仅输出审核范围和问题工单明细。用于指定时间或范围内工单的规则筛查、抽样复核、语义复核、命中解释、问题清单整理和审核报告生成；普通工单查询不使用本技能。
- [PPT 设计与生成技能](backend/docs/skills/pptx_authoring.md) - 用 execute_python 编写 python-pptx 代码自由创作高质量可交付 PPTX：版式系统、字号阶梯、环保主题配色与图表规范，配合 validate_pptx 渲染验收闭环（生成→检查→修复）。
- [常规监测分析](backend/docs/skills/routine_monitoring_analysis_expert.md) - 用于空气质量分析中的常规监测事实梳理、AQI 口径判断、污染物变化分析、区域同步性分析和风险提示。该 skill 专注于业务知识和分析逻辑，不绑定具体城市、文件名、报告模板或子 Agent 返回格式。
- [Excel 表格设计技能](backend/docs/skills/xlsx_authoring.md) - 用 execute_python + openpyxl 设计高质量可交付 Excel（台账/汇总表/附表）：sheet 组织、表头样式、列宽与数字格式规范，继承 data_manual Excel 规则，配合 validate_office 读回校验闭环。
- [生态环境招投标市场分析](backend/docs/skills/生态环境招投标市场分析.md) - 面向广东旭诚科技有限公司市场分析人员和大气环境产品经理的可追溯分析报告工作流，覆盖招投标市场研究、数据分析、洞察提炼和 Word/PPT/HTML/Excel 交付。
- [数据图表交付](backend/docs/skills/data-chart-delivery/SKILL.md) - 把已取到的结构化数据整理成趋势、对比、堆积或占比图：选图型、整理分类与数值序列、处理缺数，并按会话资源标记交付图表。
- [知识证据问答](backend/docs/skills/knowledge-evidence-answering/SKILL.md) - 用授权知识库回答制度、标准与业务规程问题：构造检索词、按命中位置精读原文、给出可核对的出处，并区分证据不足与无此规定。
- [office-document-reading](backend/docs/skills/office-document-reading/SKILL.md) - 在对话里直接读取 Word 与 PPT 文档并回答、摘录或整理，区分轻量阅读与需要 DAG 办公节点的格式化制作和批量加工。
- [技能写作与落盘](backend/docs/skills/skill-authoring/SKILL.md) - 用户要求把一套流程沉淀成技能，或要求新建/修改技能时使用：规定 SKILL.md 的 frontmatter 字段、包目录与平铺两种布局、写入哪个技能目录、写完如何校验能被 list_skills 与 view_skill 检索到，以及哪些内容不该写成技能。
- [气象来源选择与时段合并](backend/docs/skills/weather-data-routing/SKILL.md) - 气象问题先按时段和数据类型选来源再合并：站点逐小时观测、历史网格、模式预报三者口径不同，混称会让结论失去依据。问"今天/未来""边界层高度""历史气象""有没有实测"时使用；单纯查一个时段的数值不需要本技能。
