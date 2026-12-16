# 技能索引

此文件由技能管理服务自动生成，请勿手动编辑。

- [备机季度分析](projects/jiangsu-ops/skills/backup-quarterly-analysis/SKILL.md) - 江苏备机合规与使用季度分析。
- [日常运维监管月度报告](projects/jiangsu-ops/skills/daily-operations-supervision-report/SKILL.md) - 面向江苏省周/月常态化监管与月度绩效考核，围绕计划、人员、站点设备三条链路开展全量扫描，输出核心考核指标、确定违规清单与考核指标异常站点，并生成面向环境业务管理用户的正式报告。
- [江苏数据审核 AI 复核](projects/jiangsu-ops/skills/data-audit-review/SKILL.md) - 复核江苏省审核平台已完成初审的站点-审核日数据准确性。从平台证据包读取初审结果、恒值、离群值三页签审核记录及其监测、仪器、设备、质控、工单、门禁、动环、气象证据链，判断平台初审操作是否有证据支撑，生成可人工确认的 AI 审核结论；平台人工审核日志回流后按人工口径增量修正。
- [故障工单月度分析](projects/jiangsu-ops/skills/fault-work-order-monthly-analysis/SKILL.md) - 江苏故障工单月度综合分析与报告生成。
- [江苏故障工单审核](projects/jiangsu-ops/skills/fault-work-order-review/SKILL.md) - 审核江苏省中心故障工单事件。用于从审核事件证据包读取工单详单、质控、5 分钟宽表原始监测、小时原始数据、动环、告警、同区确定性摘要、传输缺失和附件线索，按证据包 sop_id 渐近读取对应 SOP 手册，生成可人工确认归档的结构化审核结论。
- [运维风险监管报告](projects/jiangsu-ops/skills/operations-risk-prevention-report/SKILL.md) - 面向重污染窗口期、专项督查与飞行检查线索支撑，扫描现场作业真实性、高值窗口期、备机与特殊业务、多源证据矛盾等高风险方向，输出确定违规与疑似风险线索聚合清单，并生成面向环境业务管理用户的正式报告。
- [江苏例行运维工单审核](projects/jiangsu-ops/skills/ops-work-order-audit/SKILL.md) - 例行工单审核、例行运维工单审核、巡检工单审核。审核江苏运维平台非故障例行工单（巡检/现场检查/校准/质控/质量保证/数据录入）并生成可追溯的问题清单与审核报告。用于指定时间、状态或工单范围的规则筛查、命中解释和报告生成；普通工单查询不使用本技能，故障工单审核请使用 fault-work-order-review。
- [江苏智能事件研判](projects/jiangsu-ops/skills/smart-event-judgment/SKILL.md) - Analyze Jiangsu smart-event clue bundles and evidence packages, define the final event type and name after evidence review, assess data impact and level, and produce a human-confirmable judgment. Use for the unified Jiangsu smart-event AI task; do not use for direct station-fault diagnosis or work-order review.
- [江苏站点告警诊断](projects/jiangsu-ops/skills/station-alarm-diagnosis/SKILL.md) - Analyze Jiangsu air-monitoring station platform alarms, device alarms, monitoring-data anomalies, quality-control faults, communication faults, and environment/power faults from an event evidence package. Use when a station fault event needs evidence-based diagnosis, remediation steps, verification criteria, and a review-ready work-order draft.
- [工单轨迹合理性分析 SOP](projects/jiangsu-ops/skills/工单轨迹合理性分析/SKILL.md) - 江苏运维签到轨迹月度分析，生成正式报告并创建人工复核待办。
- [jiangsu-monitoring-data-answers](projects/jiangsu-ops/skills/jiangsu-monitoring-data-answers/SKILL.md) - 回答江苏空气监测站的均值浓度、排名、综合指数、传输率与有效率等统计问题，以及站点、城市、区县的分钟、小时、日均明细取数，包括口径选择与区域编码解析。
- [jiangsu-ops-data-answers](projects/jiangsu-ops/skills/jiangsu-ops-data-answers/SKILL.md) - 回答江苏运维数据问题：语义层全量指标、mart 与源库只读 SQL、工单/巡检/质控/告警/台账明细取数，包括入口选择、口径声明、明细数据边界与结果交付。
- [办公文档阅读技能](backend/docs/skills/office-document-reading/SKILL.md) - 在对话里直接读取 Word 与 PPT 文档并回答、摘录或整理，区分轻量阅读与需要 DAG 办公节点的格式化制作和批量加工。
- [Word 文档创作技能](backend/docs/skills/docx_authoring.md) - 用 execute_python 编写 python-docx 代码自由创作高质量可交付 Word 文档（技术方案/数据说明/纪要/信函等非公文文档）：标题层级、表格图片、页码目录规范，配合 validate_office 渲染验收闭环。
- [Excel 表格设计技能](backend/docs/skills/xlsx_authoring.md) - 用 execute_python + openpyxl 设计高质量可交付 Excel（台账/汇总表/附表）：sheet 组织、表头样式、列宽与数字格式规范，继承 data_manual Excel 规则，配合 validate_office 读回校验闭环。
- [PPT 设计与生成技能](backend/docs/skills/pptx_authoring.md) - 用 execute_python 编写 python-pptx 代码自由创作高质量可交付 PPTX：版式系统、字号阶梯、环保主题配色与图表规范，配合 validate_pptx 渲染验收闭环（生成→检查→修复）。
- [数据图表交付](backend/docs/skills/data-chart-delivery/SKILL.md) - 把已取到的结构化数据整理成趋势、对比、堆积或占比图：选图型、整理分类与数值序列、处理缺数，并按会话资源标记交付图表。
- [知识证据问答](backend/docs/skills/knowledge-evidence-answering/SKILL.md) - 用授权知识库回答制度、标准与业务规程问题：构造检索词、按命中位置精读原文、给出可核对的出处，并区分证据不足与无此规定。
