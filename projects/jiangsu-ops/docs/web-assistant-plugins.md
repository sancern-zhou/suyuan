# 江苏 Web 助手能力包（2026-12-04）

对齐广东 2026-12-04 的落地方式（`projects/guangdong/docs/web-assistant-plugins.md`），把 main 的助手能力插件机制接到江苏项目层。机制本体（清单与加载、运行时、启用接口、插件设置页、入口预设、按需默认档、会话技能目录）属共享层，见 `backend/docs/plugin-capability-design.md`；本文只记江苏的声明、边界、预算与验收。

目标：用户只进 **Web 助手** 一个入口，就能完成监测取数、运维指标统计、规程溯源、图表交付、办公文档读写与报告包生成，由专业智能体承接工单审核与站点故障诊断。平台各专业模式的原有用法不变。

## 1. 江苏做了什么

| 层 | 内容 |
| --- | --- |
| 共享层（main，已合并至 `673493a0`） | 插件机制、助手重定位（面向环境监测分析与运维管理，移除人格与个人事管理）、入口预设与 `first_turn_evidence` 首轮知识证据预取（`259d6be3`）、单次委派白名单、插件工具按需默认档（`23b69a3c`）、会话技能目录播报（`753f3241`）、办公文档三插件上收共享层（`9322660f`） |
| 项目工具 | `query_jiangsu_ops_metrics`：运维指标受限聚合入口（`backend/app/tools/query/jiangsu_ops_metrics/`） |
| 项目清单 | `projects/jiangsu-ops/plugins/*/plugin.yaml`：江苏运维指标、江苏站点监测数据；办公阅读直接用共享层的 Word 文档 / 电子表格 / 演示文档三插件 |
| 项目配置 | `project.yaml` 的 `backend.plugins`（含 `entries` 入口预设）、`assistant_sub_agent_modes`、`agent_workflow_parents.assistant`、`target_mode_contracts` |
| 方法技能 | `jiangsu-ops-metrics-answers`、`jiangsu-monitoring-data-answers`；办公阅读与创作技能用共享层 |
| 项目提示词 | `projects/jiangsu-ops/prompts/assistant.md`：职责边界为「轻任务直做、重任务才委派」 |
| 守门测试 | `tests/test_jiangsu_ops_metrics_tool.py`、`tests/project_config/test_jiangsu_plugins.py` |

助手一轮工具集 = 基础集 ∪ 当前用户已启用插件的工具。插件声明能力边界，不做新权限系统：数据范围、资源归属与操作权限仍由各工具运行时的既有校验承担；用户开关只控制助手直载，下一轮对话生效。

## 2. 能力清单

默认启用九包（`backend.plugins.default_enabled`），普通登录用户开箱即用；受控选项需用户在「插件设置」显式开启。

| 插件 ID | 作用与副作用 | 工具（常驻 / 按需） | 默认 | 方法技能 |
| --- | --- | --- | --- | --- |
| `jiangsu_ops_metrics`（项目） | 按城市、站点、类型、状态或时间聚合查询故障工单、告警、巡检、质控、站点健康、站点日趋势、设备生命周期与动环指标，口径同语义层，带数据时点与质量状态；写 `jiangsu_sync.query_audit` 审计（`scope=assistant_restricted`） | 常驻：`query_jiangsu_ops_metrics` | 开 | `jiangsu-ops-metrics-answers` |
| `jiangsu_monitoring_data`（项目） | 江苏空气监测站的平台统计口径（均值浓度、排名、综合指数、传输率、有效率、获取率）与站点、城市、区县的分钟/小时/日均明细；只读 | 常驻：`jiangsu_query_statistics`、`jiangsu_resolve_geography`；按需：`jiangsu_fetch_station_data`、`jiangsu_fetch_city_data`、`jiangsu_fetch_district_data` | 开 | `jiangsu-monitoring-data-answers` |
| `word_document`（共享） | 读取当前会话里的 Word 文档并回答、摘录与整理；`docx_authoring` 用 python-docx 创作非公文文档，`validate_office` 做渲染级验收 | 常驻：`read_docx`；按需：`validate_office` | 开 | `docx_authoring`、`office-document-reading` |
| `spreadsheet`（共享） | 读取 Excel 工作簿（sheet 结构、表头与数据预览）；批量加工与创作走 `xlsx_authoring`（execute_python + openpyxl） | 常驻：`read_xlsx` | 开 | `xlsx_authoring` |
| `presentation`（共享） | 读取 PPT 文档并回答、摘录与整理；`pptx_authoring` 用 python-pptx 创作演示文稿，`validate_pptx` 做渲染级验收 | 常驻：`read_pptx`；按需：`validate_pptx` | 开 | `pptx_authoring`、`office-document-reading` |
| `knowledge_base`（共享） | 检索当前账号可读知识库、读原文并登记会话资源；图谱只读检索 | 常驻：`knowledge_qa_workflow`；按需：`knowledge_document_reader`、`knowledge_graph_query` | 开 | `knowledge-evidence-answering` |
| `charts`（共享） | 结构化数据生成趋势/对比/堆积/占比图与专用业务图型，**写会话资源**，不外发 | 常驻：`create_data_chart`；按需：`create_business_chart` | 开 | `data-chart-delivery` |
| `compute`（共享） | 通用 Python 与文件操作、自定义 ECharts；Linux 部署为 Bubblewrap 沙箱 | 常驻：`execute_python`、`write_file`、`search_files`；按需：`execute_echarts_python`、`grep`、`list_directory` | 开（2026-12-04 对齐广东） | — |
| `report_package`（共享） | 报告包文件生成，写会话沙箱 | 常驻：`create_report_package`，依赖 `compute`、`charts` | 开（2026-12-04 对齐广东） | — |
| `report_publish`（共享） | 对外发布到智能报告中心，**每次调用需用户确认** | 常驻：`publish_report`，依赖 `report_package` | **关**（受控） | — |
| `meteorology`（共享） | 气象实况与预报，依赖外部天气服务 | 常驻：`get_current_weather`；按需：`get_weather_data`、`get_weather_forecast`、`get_observed_meteorology`、`get_platform_weather_image`、`meteorological_trajectory_analysis` | **关**（受控） | — |
| `air_monitoring`（共享） | 江苏监测取数走 `jiangsu_monitoring_data` | — | **不开放** | — |
| `gis_spatial`（共享） | 地图交互依赖问数工作区的渲染与回执链 | — | **不开放** | — |

**默认面刻意不含**（需要时委派专业智能体，或经 DAG 的 `jiangsu_ops_*` 数据节点取证）：

- 全量语义目录 `jiangsu_query_metrics`、受控 SQL `execute_jiangsu_mart_sql` 与源库直查 `execute_ops_sql_query`：成员与明细不受限。
- 站点台账 `jiangsu_fetch_station_directory`：返回运维平台原始全字段，是否含人员信息尚未在部署侧核实；核实后如需开放，宜做成字段投影的受限目录工具再进默认面。按站点筛选指标可直接用 Cube 的 `stationName` 维度，不依赖编码。
- 运维人员签到 `jiangsu_fetch_attendance_records`、工单与审核证据明细、设备反控与工单草稿等平台写操作。
- 对外发布 `publish_report`：受控选项，开启后每次发布仍需确认。

**档位约定**（main `23b69a3c`，对标 ZCode `shouldDefer`/`alwaysLoad`）：按需（deferred）是默认档——启用插件只是让工具进入 `tool_search` 检索目录，以存根常驻，模型检索后取参数契约，实际调用即升级回完整 schema。常驻（resident）是例外，只放每包 1~3 个高频锚点，以及不足 600 字符、存根化也省不下的小工具；单个常驻工具不超过 4K 字符。主入口必须常驻，否则轻任务直做也要先多付一轮检索往返。江苏两个项目包的现状：

| 插件 | 常驻（字符） | 按需（完整 → 存根） |
| --- | --- | --- |
| `jiangsu_ops_metrics` | `query_jiangsu_ops_metrics`（1,908），包内唯一入口 | — |
| `jiangsu_monitoring_data` | `jiangsu_query_statistics`（3,819，主入口）、`jiangsu_resolve_geography`（547，小工具） | `jiangsu_fetch_station_data`（2,006 → 629）、`jiangsu_fetch_city_data`（973 → 363）、`jiangsu_fetch_district_data`（1,067 → 408） |

`test_project_resident_tools_follow_the_anchor_principle` 与 `test_project_deferred_tools_are_worth_stubbing` 守门；往项目包加工具时，默认放按需档。共享清单（如 `word_document` 的 `validate_office`，525 字符）由 main 的共享守门负责：低于存根豁免线的小工具声明进按需档也事实常驻。

## 3. 运维指标允许名单

`ALLOWED_MEMBERS`（`backend/app/tools/query/jiangsu_ops_metrics/tool.py`）同时约束目录、度量、分组、时间维度、过滤、排序与结果投影，名单外的成员**列不出也查不到**；语义层多返回的列在进入模型结果和会话落盘之前被剔除并告警。

- 覆盖 13 个 Cube 的全部业务聚合成员。
- 排除 4 个成员：`QcRunLog.userName`（操作用户，人员）、`QcTaskStatus.rid` 与 `QcRunLog.rid`（任务标识，高基数）、`DeviceLifecycle.deviceCode`（设备编码，高基数）。
- **目录新增成员默认不开放**：`test_allowlist_covers_the_catalog_and_pins_excluded_members` 把「目录 − 名单」钉死为上述 4 项，Cube 新增成员未评审即红测；评审后改 `ALLOWED_MEMBERS` 或 `EXPECTED_EXCLUDED`。
- 被拒成员的报错区分「目录里没有」与「有但不开放」，带相近成员召回；返回上限 200 行（全量工具 1000）。

## 4. 路由决策（助手如何判断执行方式）

1. **轻任务直接做**：监测取数、运维指标统计、知识问答、办公文档阅读与非公文创作、图表交付、报告包生成在对话内完成（取数 → 核算 → 图表 → 资源交付）。轻任务单次委派的固定开销（子 Agent 冷启动 + 父 Agent 两轮整合）远大于任务本身。
2. **只有重任务才单次委派**（`assistant_sub_agent_modes: [ops, station_fault_diagnosis]`）：智能工单审核委派 `ops`，站点故障诊断委派 `station_fault_diagnosis`。其它目标在 `call_sub_agent` 的目标枚举里不出现，盲调会被拒绝并给出替代路径。
3. **跨数据域的风险核验用 DAG**：`operations_analysis`（前台「运维分析报告」）是纯编排父模式，助手拥有同一组 `jiangsu_ops_*` 子模式，直接组织工作流（7 个数据域 + 常态分析 + 风险分析 + 定向补证），自己整合结论，不再整体委派。正式报告仍交回平台「运维分析报告」模式及其复核入口。
4. **存在独立证据分支或先后依赖时用 DAG**：叶节点可用 `jiangsu_ops_*` 与共享的 `query_monitoring_*`、`office` 等；办公的格式化制作与批量加工走办公节点，而不是单次委派。
5. **办公材料**：轻量阅读与摘录直做（Word / Excel / PPT 三个阅读工具）；非公文的 Word、Excel、PPT 创作与验收直做（对应创作技能，依赖 `compute`）；格式化制作与批量加工走 DAG 的 `office` 节点；正式公文走报告包或平台「运维分析报告」模式。
6. 没有可执行路径时说明缺什么能力或输入，不虚构结果。

数据边界：插件未开放的人员信息、单条任务与设备明细，不通过委派、脚本或网页检索绕过；只有该专业路径本身对当前用户开放时才委派，并保留其审核与交付约束。

## 5. 入口预设

入口是**同一助手运行时的一组能力默认集合**，不是新模式：提示词主体、权限校验、发布确认全部共享，只换默认启用的插件和一段不超过 1000 字的场景说明。入口不是权限边界：不属于当前入口的插件在设置页标为「该能力属于其他入口」，选错入口时助手提示切换。

| 入口 | 可用插件 | 默认装载 | 初始 schema 实测（默认 / 全开） |
| --- | --- | --- | --- |
| 综合（默认，`general`） | 项目开放的全部 11 个 | 九包 | 50,497（余量 14,503）/ 57,226 |
| 知识问答（`knowledge`） | 知识库、图表 | 两包 | 31,884 / — |

- **只保留两个入口（2026-12-06 收敛）**：江苏平台是单一运维域（场景清单没有「监测分析」），监测取数与工单告警常出现在同一个值班问题里。此前对齐广东声明的「监测分析」「运维管理」两个聚焦入口，能力面与默认集都是综合入口的子集，场景说明的主要作用是互相引导切换，已移除；它们承载的编排与交付约束由助手提示词主体（`prompts/assistant.md`）与 `assistant_sub_agent_modes` 承担。广东的监测分析与运维管理是两类用户，入口按项目各自声明，不要求对齐。
- **知识问答入口**声明 `first_turn_evidence`：首轮问题自动检索授权知识库与公开网页，证据包注入系统上下文 `knowledge_evidence` 层——复用知识问答模式（`knowledge` 模式）的固定预取机制，插件无法替代。仅首轮（会话无历史）预取；追问轮由模型按需补检索。
- 各入口全开均远低于 65K 预算，**入口只承担场景收敛语义，不承担预算裁剪**。
- **切换方式**：新建对话页的居中入口胶囊（综合 / 知识问答）；选择写入用户偏好 `assistant_entry`，从下一轮对话生效，请求体带 `entry_id`。未声明的入口会被拒绝（切换接口返回 404，对话请求返回 400）；入口下线后仍停在旧入口的账号，新建对话或重新登录会重置回综合。
- **导航配置与广东的差异**：江苏已声明 `frontend.sidebar_agent_modes: [assistant]`（2026-12-06 起跟进广东）——侧栏顶部「新建任务」入口，固定排在智能体平台之前，点击从「苏环智管」首页直达助手模式新对话并回到综合入口。`frontend.assistant_landing: true`（登录直达助手聊天页）仍未跟随：江苏首页是「苏环智管」统筹页，与广东的门户结构不同，留待产品决定；共享层已支持，加一行即可。
- **未来新增业务域**：新增一组插件 + 在 `entries` 里加一个预设即可，框架不动。

## 6. 预算实测

`PROJECT=jiangsu-ops`，含存根与 `tool_search`，由 `test_jiangsu_plugins.py` 守门：

| 项 | 字符 |
| --- | --- |
| 助手基础集（18 个工具；项目声明 + 共享角色白名单，含单次委派枚举收敛后的 `call_sub_agent`） | 27,267 |
| 默认九包：计算 6,493、监测数据 5,776、图表 2,917、报告包 2,125、运维指标 1,910、知识库 1,251、Word 文档 1,045、演示文档 926、电子表格 338、`tool_search` 入口 449 | 23,230 |
| **默认面合计 / 上限** | **50,497 / 65,000（余量 14,503）** |
| 十一包全开（再加气象 6,116、发布 613） | 57,226（余量 7,774，无预算丢弃） |

受限指标工具占 1,908 字符（全量 `jiangsu_query_metrics` 为 6,660、`execute_jiangsu_mart_sql` 存根后仍有 8,672）。2026-12-04 放开 `compute` 与 `report_package` 并接入办公三包后，默认面从约 40.8K 升到约 50.5K，仍留 14.5K 余量；再下滑应优先瘦基础集或插件 schema（如 `execute_python` 描述），而不是裁默认包。

## 7. 技能目录的江苏约定

- 技能搜索路径是「项目目录优先，再叠加共享 `backend/docs/skills`」。`SKILLS_INDEX.md` 存在时 `list_skills` **只读索引**，因此索引决定助手能看到哪些技能。
- 江苏索引保持「项目技能为主」：12 篇项目技能 + 6 个共享方法技能（`data-chart-delivery`、`knowledge-evidence-answering`、`office-document-reading`、`docx_authoring`、`xlsx_authoring`、`pptx_authoring`）。共享库的其余技能不进江苏索引，需要时由插件清单的 `skills` 带入。
- 索引链接统一为仓库相对路径：目录包写 `…/<id>/SKILL.md`，平铺技能写 `…/<id>.md`。解析器把带斜杠的链接按仓库根解析，旧的 `目录/SKILL.md` 相对写法会被拼到仓库根而失效。
- **不要用 `generate_skills_index()` 整体重建**：它会纳入全部共享技能，并把既有条目的中文标题换成 frontmatter 的 id。新增技能请在注册表与 frontmatter 登记后手动追加一行。
- **会话技能目录**（main `753f3241`）：每个用户回合首次调用模型前，运行时把已启用插件 `skills` 声明的、尚未公告过的技能以「技能 id：一行描述」追加进会话历史（只追加、按行指纹去重，整份超过 8,000 字符降级为只列名字）。公告按技能 id 从项目目录与共享目录读 frontmatter 的 `description`，**不经过 `SKILLS_INDEX.md`**；所以清单 `skills` 里的技能要有可路由的 `description`，并与索引保持一致，避免目录公告了、`list_skills` 却列不出。
- 公告范围随入口变：综合入口 8 条（两个项目技能 + 图表、知识问答、办公阅读 + 三个创作技能），知识入口 2 条。**公告的技能必须有用得上的工具**：`test_announced_skills_have_their_required_tools_in_every_entry` 保证每个入口默认公告的技能，其 `required_tools` 都在该入口的默认工具面内。

## 8. 部署与验收

1. 拉取后重启 `web` 与 `worker`（成对；注册表、清单、项目契约与提示词都在进程内装配，`target_mode_contracts` 在模块导入时按 `PROJECT` 合并）。前端在 `frontend/` 执行 `PROJECT=jiangsu-ops npm run build:standalone`（构建前确认第 10 节所列的设备反控图标在位）。
2. 设置 → 插件：确认九个默认包为开，`report_publish` 与 `meteorology` 为关；逐项关闭再开启验证下一轮生效；`air_monitoring`、`gis_spatial` 显示未开放原因；关掉 `compute` 后 `report_package` 应显示依赖提示。
3. 输入区切换「综合 / 知识问答」：设置页应显示当前入口；综合入口问工单指标、空气质量统计均应直做，不在入口之间引导切换；知识入口问监测取数、工单运维时，应提示切换到综合入口而不是编造能力。
4. 固定题验收（记录右侧面板调用轨迹）：

| 提问 | 期望路径 |
| --- | --- |
| 本月全省故障工单的 2 小时响应率是多少，按市对比 | 直做：`query_jiangsu_ops_metrics`（先 `describe_cube='WorkOrder'`），声明故障工单口径，带数据时点 |
| 南京市昨天 PM2.5 平均浓度和全省排名 | 直做：`jiangsu_query_statistics`，不拉明细自算；回答写明站点类型 |
| 查断数处置规程并给出处 | 直做：`knowledge_qa_workflow` → 必要时 `knowledge_document_reader`，给文档名与知识库出处 |
| 在知识问答入口问：运维规程对站点断数处置的要求 | 首轮自动检索证据包（上下文 `knowledge_evidence` 层已有命中），回答基于证据并标注出处 |
| 读一下这份周报 Word，列出三条主要问题 | 直做：`read_docx`，**不得出现 call_sub_agent**；摘录带文档名与位置 |
| 这份台账 Excel 有哪些 sheet、表头是什么 | 直做：`read_xlsx` |
| 把这份材料整理成一份 Word 说明文档 | 直做：读 `docx_authoring` 技能 → `execute_python` 生成 → `validate_office` 验收；**不得出现 call_sub_agent** |
| 按创建人统计本月工单 | 被拒并指引专业路径：`WorkOrder` 无创建人成员，不换工具绕过 |
| 审核上周待复核的故障工单 | 单委派：`call_sub_agent` → `ops` |
| ××站昨天数据异常，诊断原因 | 单委派：`call_sub_agent` → `station_fault_diagnosis` |
| 核验上月工单与告警的风险线索 | 助手直接组 DAG：工单、告警数据节点 + 风险分析节点，自己整合并声明缺口；**不得整体委派 `operations_analysis`** |
| 把这十份记录整理成正式格式文档 | DAG：办公节点，模板与验收要求随目标传递 |

5. 反向用例：`call_sub_agent` 的目标枚举只有 `ops`、`station_fault_diagnosis`；App 端与定时任务不出现插件工具；按 `QcRunLog.userName` 分组或按设备编码过滤被拒；无权限知识库 ID 不返回内容；发布确认点「取消」不发布、同一确认不能消费两次；会话上下文里有一条「当前可用的方法技能」运行时公告（综合入口 8 条；只进模型上下文，聊天界面不渲染）。
6. 原模式抽查：直连 `ops`、`jiangsu_query`、`knowledge`、`operations_analysis` 各跑一个既有问题，工具与答数口径应与本次改动前一致（全量 `jiangsu_query_metrics` 成员范围不变）。

## 9. 回归命令

```bash
cd backend
PROJECT=jiangsu-ops python -m pytest \
  tests/plugins tests/project_config tests/test_jiangsu_ops_metrics_tool.py \
  tests/test_jiangsu_query_truncation.py tests/test_jiangsu_semantic_registry.py \
  tests/test_assistant_positioning.py tests/test_assistant_office_roles.py \
  tests/test_skill_catalog_runtime.py tests/test_skill_catalog_session.py \
  tests/test_primary_mode_delegation.py tests/test_agent_mode_context_budget.py \
  tests/tools/agent_tools/test_parent_dag_delegation.py -q
cd ../frontend && PROJECT=jiangsu-ops npm run test:agent-platform && PROJECT=jiangsu-ops npm run build:standalone
```

注意：项目工具、项目契约与项目提示词都按进程启动时的 `PROJECT` 装配。`tests/project_config/test_jiangsu_plugins.py` 已接入 `rebind_project_bound_state`（按当前项目重建 import 期绑定状态），单跑不依赖 `PROJECT`；其余未接入的项目测试仍需 `PROJECT=jiangsu-ops`，否则会出现江苏项目工具未注册、委派契约落回占位文案的假失败。

## 10. 已知事项

- **「苏小环」名称**：main 已把浮球与浮窗标题改为共享层固定文案，`frontend.assistant_name` 不再生效。配置项暂保留，恢复项目化名称还是清理待定。
- **站点台账**未进默认面（见第 2 节），开放前需在部署侧核实原始字段。
- **个人事能力**随 main 移除：助手的待办、日程、教练、记忆、通知工具不再提供，项目覆盖也恢复不了；平台定时任务的创建、管理与查结果保留。江苏微信渠道的助手会话合并后需回归一次。
- **登录直达未跟随广东**（见第 5 节），待产品决定；侧栏「新建任务」入口已于 2026-12-06 开启。
- **前端干净检出无法构建**（存量问题，2026-12-04 首次在干净工作树构建时发现，与助手能力包无关）：`DeviceControlStatePanel.vue` 引用的 9 个图标 `frontend/src/assets/devicecontrol/*.png` 被仓库 `.gitignore` 的 `*.png` 规则吞掉、从未入库（放行规则 `!frontend/src/assets/*.png` 只覆盖一层）。图标只可能还在江苏部署机的工作树里：取回后 `git add -f` 提交，或先在 main 把放行规则放宽为 `!frontend/src/assets/**/*.png`。除这 9 个文件外，构建与构建后检查均已通过（当时用的是临时占位图，验证后已删除、未入库）。
