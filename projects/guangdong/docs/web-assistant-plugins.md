# 广东 Web 助手能力包（2026-12-03）

试点目标：用户只进 **Web 助手** 一个入口，就能完成监测取数、运维问数、规程溯源、图表交付，以及由专业子 Agent 承接的工单审核与故障诊断、由助手直接编排的跨域风险核验。平台「智能体平台 → 选模式」的原有用法不变。

## 1. 工具与插件如何并存

- **工具只实现和注册一次**（`global_tool_registry`）。平台专业模式继续用自己的白名单引用同一批工具；助手不复制实现。
- **助手一轮工具集 = 基础集 ∪ 当前用户已启用插件的工具**。同一工具在助手工具集中只出现一次；它要么属基础集，要么属某一个插件（加载期 I1/I2 强制划分，与基础集重叠或跨插件重复都会被拒绝）。
- **插件声明能力边界，不做新权限系统**：清单写工具、依赖、风险级与方法技能；数据范围、资源归属与操作权限仍由工具运行时的既有校验承担。用户开关只控制助手直载，下一轮对话生效。
- **发现机制（2026-12-04 deferred 默认档，对标 ZCode shouldDefer/alwaysLoad）**：启用插件即进 `tool_search` 检索目录——工具以薄存根常驻（名字 + 路由描述，参数契约不注入），模型经 `tool_search` 取回完整契约后调用，调用过的工具下一轮自动升级回全 schema。resident（完整 schema 常驻）是显式逃生舱，每个插件只留 1~2 个高频锚点；≤600 字符的小工具存根豁免、事实常驻。方法技能由运行时在每轮首次模型调用前注入会话目录（一行一条"技能名：描述"，只追加、按指纹去重），模型按描述匹配后 `view_skill` 读正文，正文不常驻。技能与工具多对多：同一技能可被多个插件声明，目录按技能去重，属当前入口的已启用插件才出现。

## 2. 能力清单

默认启用十一包（`backend.plugins.default_enabled`，2026-12-04 放开 `compute` 与 `report_package`，并把 `office_reader` 拆分为 Word 文档/电子表格/演示文档三插件，对标 ZCode documents/spreadsheets/presentations），普通登录用户开箱即用；`report_publish` 需用户在「插件设置」显式开启。

| 插件 ID | 作用与副作用 | 工具（常驻锚点 / 按需存根） | 默认 | 方法技能 |
| --- | --- | --- | --- | --- |
| `guangdong_monitoring_stations`（项目） | 监测平台站点名称/编码/城市区县/类型/坐标；超站组分能力与站点清单。只读，无副作用 | 常驻：`monitoring_station_catalog`、`component_station_catalog` | 开 | `guangdong-station-lookup` |
| `air_monitoring`（项目清单替换共享） | 城市/区县/站点空气质量正式报表、同比、日均与小时取数、排名核算。只读外部接口 | 常驻锚点：`query_city_standard_report`、`query_gd_suncere_city_day`；按需：同比/站点序列/小时粒度/区县/报表对比/排名中台等 13 个 | 开 | `guangdong-air-monitoring-answers` |
| `meteorology`（项目清单替换共享） | 广东 21 地市 NMC 观测、ERA5 历史网格、Open-Meteo 预报、站点级气象与风廓线。只读 | 常驻锚点：`get_current_weather`；按需：`get_weather_data`、`get_weather_forecast`、`get_universal_meteorology`、`get_platform_weather_image` | 开 | `guangdong-meteorology-lookup` |
| `guangdong_ops_metrics`（项目） | 工单、告警、巡检、设备、绩效的**聚合**指标，口径唯一，带数据时点与质量状态；写 `guangdong_sync.query_audit` 审计 | 常驻锚点：`query_guangdong_ops_metrics` | 开 | `guangdong-ops-metrics-answers`、`operations-risk-prevention-report` |
| `knowledge_base`（共享） | 检索当前账号可读知识库、读原文并登记会话资源；图谱只读检索 | 常驻锚点：`knowledge_qa_workflow`；按需：`knowledge_document_reader`、`knowledge_graph_query` | 开 | `knowledge-evidence-answering` |
| `charts`（共享） | 风玫瑰、污染日历、气象时序、行政区地图等专用业务图型，**写会话资源**，不外发 | 按需：`create_business_chart` | 开 | `data-chart-delivery` |
| `word_document`（项目，2026-12-04 由 office_reader 拆出） | 读取 Word 文档并回答、摘录与整理；docx_authoring 创作（python-docx，非公文）+ validate_office 渲染级验收 | 常驻锚点：`read_docx`；按需：`validate_office` | 开 | `docx_authoring`、`office-document-reading` |
| `spreadsheet`（项目，2026-12-04 由 office_reader 拆出） | 读取 Excel 工作簿（sheet 清单、表头与数据预览，新增 `read_xlsx`）；批量加工与创作走 xlsx_authoring 技能 | 常驻锚点：`read_xlsx` | 开 | `xlsx_authoring` |
| `presentation`（项目，2026-12-04 由 office_reader 拆出） | 读取 PPT 文档并回答、摘录与整理；pptx_authoring 创作（python-pptx）+ validate_pptx 渲染级验收 | 常驻锚点：`read_pptx`；按需：`validate_pptx` | 开 | `pptx_authoring`、`office-document-reading` |
| `compute`（共享） | 通用 Python 与文件操作、自定义 ECharts。Windows 部署为普通子进程，无独立低权限沙箱。validate_office/validate_pptx 已移入 Word/演示插件，不再由 compute 承载 | 常驻锚点：`execute_python`、`write_file`、`search_files`；按需：`execute_echarts_python`、`grep`、`list_directory` | 开（2026-12-04） | — |
| `report_package`（共享） | 报告包文件生成，写会话沙箱 | 常驻锚点：`create_report_package`，依赖 `compute`、`charts` | 开（2026-12-04） | `analysis_report_workflow` |
| `report_publish`（共享） | 对外发布到智能报告中心，**每次调用需用户确认** | 常驻锚点：`publish_report`，依赖 `report_package` | **关**（受控） | — |
| `gis_spatial`（共享） | 地图交互依赖问数工作区的渲染与回执链 | — | **不开放** | — |

配套说明：

- **监测扩展取数**由 `guangdong_monitoring_extras` 提供：站点 5 分钟、区县小时、城市官方发布、官方城市排名、数据中心发布数据、站点数据质量统计（传输率/有效率/接收率/实时状态）、站点/区县/城市排名与站房告警。站点固定流程也可调用五分钟数；监测分析入口默认开启扩展与组分插件，综合入口按需开启；**超站组分批量取数**由 `query_component` 承接；**轨迹与输送研判**由专家工作者承接。
- **工单审核**委派 `ops`（规则筛查 + 人工复核链路不变）；**站点故障诊断**委派 `station_fault_diagnosis`；**运维操作风险分析**由助手直接编排：用 `gd_ops_data_*` 叶节点与 `gd_ops_risk_analysis` 组 DAG（并发 3、节点 12、重试 3、补图 2、总时长 1800 秒）并自行整合，不整体委派 `operations_analysis`（2026-12-03 调整：它是纯编排父模式，助手拥有同一套 DAG 权限，整体委派等于两层编排、两次整合）。编排前读技能 `operations-risk-prevention-report`；正式的风险防范报告交回平台「运维操作风险分析」模式，报告包插件默认装载后对话内也可按技能的报告交付流程生成。
- **方法技能目录**：综合入口 12 条（2026-12-04 办公三插件各带创作技能 +3）、监测入口 9 条、运维入口 10 条（开启发布后仍 10 条），整份约 0.9–1.1K 字符，独立于 65K 工具 schema 预算。运维风险分析技能随 `guangdong_ops_metrics` 进入，报告成稿方法随 `report_package` 进入，创作方法随 Word/电子表格/演示插件进入（都是启用插件的技能，不做全局常驻）。
- **PPT、画板**沿工作空间升级；**办公材料**：轻量阅读与摘录直做（Word 文档/演示插件），非公文创作与验收直做（对应创作技能），格式化制作与批量加工同样由助手直做（compute 插件 `execute_python` + 创作技能 + `validate_office` 验收）；**正式报告**交回平台「报告」模式与复核入口。

## 3. 路由决策（助手如何判断执行方式）

1. 正式报告先整理材料、口径与待确认问题，再引导到平台「报告」模式。`query`/`expert`/`report` 主模式不能作为子 Agent。
2. **轻任务直接做**：办公文档阅读与整理、监测与运维取数、知识问答、专家分析、报告正文都在对话内完成（取数 → 核算 → 图表 → 资源交付）。轻任务单次委派的固定开销（子 Agent 冷启动 + 父 Agent 两轮整合）远大于任务本身。
3. **单次委派只有两个场景**（`assistant_sub_agent_modes` 硬约束）：`ops` 工单审核、`station_fault_diagnosis` 站点故障诊断——都是助手自身没有执行链路的专业场景，任务量大、耗时不构成委派理由。其它目标（含 `operations_analysis`）在 `call_sub_agent` 的 schema 枚举里就不出现，盲调也会被拒绝并给出替代路径。
4. **需要并行证据分支或先后依赖时用 DAG**：DAG 只编排叶子 Agent（2026-12-18 收敛）——`query_monitoring_*`、`query_component`、`expert_*` 与 `gd_ops_*` 项目子模式；`office`/`knowledge`/`ppt`/`board`/`ops` 不入 DAG（`run_agent_workflow` 枚举与 workflow 通道校验同步收紧）。组分批量取数、运维风险专题分析走 DAG；办公的格式化制作与批量加工由助手直做。
5. 没有可执行路径时说明缺什么能力或输入，不虚构结果。

数据边界：插件未开放的明细、人员字段或对外写操作，不通过委派、脚本或网页检索绕过；只有该专业路径本身对当前用户开放时才委派，并保留其审核与交付约束。

## 4. 入口预设（综合 + 聚焦）

入口是**同一助手运行时的一组能力默认集合**，不是新模式：提示词主体、权限校验、发布确认全部共享，只换默认启用的插件和一段不超过 1000 字的场景说明。

| 入口 | 可用插件 | 默认装载 | 初始 schema 实测（2026-12-04 deferred 默认档后） |
| --- | --- | --- | --- |
| 综合（默认，`general`） | 项目开放的全部 12 个 | 十一包 | 63,717（余量 1,283）；全开 12 包 64,330，均不触发预算丢弃 |
| 监测分析（`monitoring`） | 站点、空气、气象、知识、图表、Word 文档、电子表格、演示文档、计算 | 前述九包加五分钟、组分 | 见入口预算回归测试 |
| 运维管理（`operations`） | 站点、运维指标、知识、图表、Word 文档、电子表格、演示文档、计算、报告包、发布 | 除发布外九包 | 47,127（余量 17,873） |
| 知识问答（`knowledge`，2026-12-04 新增） | 知识库、图表 | 两包 | 31,940（余量 33,060） |

- 2026-12-04 办公创作闭环：`validate_office` 归 Word 文档插件、`validate_pptx` 归演示文档插件（均 deferred 档），电子表格插件新增 `read_xlsx` 阅读工具（项目级注册）；三个创作技能的 `required_tools` 在三个入口默认集全部补齐。综合入口余量 1,283，预算守护线降为 1,100（`test_guangdong_plugins.py::test_default_initial_schema_budget_keeps_headroom`，演进：原 2000 → 验收工具 1621 → read_xlsx 1283），再下滑应优先瘦基础/插件 schema（如 `execute_python` 描述）。

- deferred 默认档改造后，各入口的默认集与全开集都远离 65K 预算，**入口只承担场景收敛语义，不再承担预算裁剪**；此前"综合入口全开超预算、需关气象包腾位"的限制已消失。
- 2026-12-04 新增**知识问答**入口：声明 `first_turn_evidence` 后，首轮问题自动检索授权知识库与公开网页，把证据包注入系统上下文 `knowledge_evidence` 层——复用知识问答模式（`knowledge` 模式）的固定预取机制（`agent_runtime` 门控 + 入口声明开关），插件无法替代该机制。仅首轮（会话无历史）预取；追问轮由模型按需补检索（`knowledge_qa_workflow` 经知识库插件可用）。插件集合最小化（知识库 + 图表），监测/运维取数类需求提示切换入口。
- 入口内仍可用插件开关调整；不属于当前入口的插件在设置页标为「该能力属于其他入口」。选错入口时助手提示切换，入口本身不是权限边界。
- **切换方式**：对话输入区的分段选择器（综合 / 监测分析 / 运维管理 / 知识问答），样式为胶囊分段；选择写入用户偏好 `assistant_entry`，从下一轮对话生效，请求体带 `entry_id`。未声明或未知入口返回 400。
- **未来噪声监测**：新增一组噪声插件 + 在 `entries` 里加一个预设即可，框架不动。

## 5. 权限与预算

**运维指标允许名单**（`backend/app/tools/query/guangdong_ops_metrics/tool.py`）同时约束目录、度量、分组、时间维度、过滤、排序与结果投影；投影在模型可见结果和会话落盘之前生效。排除三类：人员姓名（`createUserName`、`currentUserName`、`managerName`）、金额（`avgExpense`、绩效核减/扣款/实发）、高基数标识（`deviceCode`、`orderRef`、无字典的 `regionId`）。目录新增成员默认不开放，`tests/test_guangdong_ops_metrics_tool.py` 会把未评审的新成员打成红测。平台 `guangdong_query_metrics` 与 SQL 工具的成员范围不变。

**知识库**：Web 助手入口由服务端写入认证账号 ID，三个知识入口按「存储范围可见 + 公开或本人所有」校验；被排除的库在结果中列出，不会退化为全库检索。图谱在其它带上下文的入口也补上存储范围过滤。

**发布确认**：`risk: publish` 的工具在无人值守、子 Agent、App 入口一律拒绝；Web 交互中先生成确认卡，同意后在 Redis 原子消费一次性授权，参数变化、过期、并发重复消费都不会执行。

**初始 schema 预算实测**（`PROJECT=guangdong`，含存根与 `tool_search`，2026-12-04 deferred 默认档后）：

| 项 | 字符 |
| --- | --- |
| 助手基础集（18 工具，Web 去掉 `spawn`） | 27,323 |
| 默认九包（14 常驻锚点 + 23 按需存根 + `tool_search`） | 35,121 |
| **合计 / 上限** | **62,444 / 65,000（余量 2,556）** |

入口实测：监测分析 52,150（余量 12,850）、运维管理 45,854（余量 19,146）、知识问答 31,940（余量 33,060）。deferred 默认档把 23 个低频重参数工具压成存根（净省约 8K），代价只是用到时的 `tool_search` 检索往返——调用过的工具当轮即升级回全 schema，跨轮次由会话历史派生持久。

`report_publish` 默认关闭；开启后三个入口均不再触发预算丢弃（此前"全开需先关气象包腾预算"的限制随 deferred 默认档消失）。

## 6. 部署与验收

1. 更新工作树后重启 `suyuan-web` 与 `suyuan-worker`（注册表、清单与提示词都在进程内装配）；前端按 `frontend/` 的 `PROJECT=guangdong npm run build:standalone` 构建发布。
2. 设置 → 插件：确认九个默认包为开（`report_publish` 仍默认关），逐项关闭再开启验证下一轮生效；`gis_spatial` 显示未开放原因；开启 `report_publish`（依赖已默认启用）应直接生效并保留逐次发布确认。
3. 输入区切换「监测分析 / 运维管理 / 综合」：设置页应显示当前入口；监测入口问运维指标、运维入口问空气质量时，应提示切换入口而不是编造能力。
4. 固定题验收（记录右侧面板调用轨迹）：

| 提问 | 期望路径 |
| --- | --- |
| 广州今年 PM2.5 同比怎么样，并画趋势 | 直做：`query_city_standard_yoy_report`（存根工具，轨迹里先 `tool_search` 取契约，属预期）+ `query_gd_suncere_city_day` → `execute_echarts_python`（对话趋势图；静态报告图则用 `execute_python`），答案带时段、口径与单位 |
| 按市对比今年故障工单完成率 | 直做：`query_guangdong_ops_metrics`（先 `describe_cube='WorkOrder'`），过滤 `orderType in Fault/SupFault`，声明完成率分母含作废 |
| 查断数处置规程并给出处 | 直做：`knowledge_qa_workflow` → 必要时 `knowledge_document_reader`，给文档名与知识库出处 |
| 读一下这份周报 Word，列出三条主要问题 | 直做：`read_docx`，**不得出现 call_sub_agent**；摘录带文档名与位置 |
| 审核上周例行工单 | 单委派：`call_sub_agent` → `ops`，规则清单与人工复核结论回传 |
| ××站昨天数据异常，诊断原因 | 单委派：`call_sub_agent` → `station_fault_diagnosis`，候选原因与证据回传 |
| 核验上月工单与告警的风险线索 | 直做（DAG）：工单与告警独立取数节点 + `gd_ops_risk_analysis` 风险分析节点，助手合并并声明缺口；**不得出现 call_sub_agent** |
| 把这十份记录整理成正式格式文档 | DAG：`run_agent_workflow` 的 `office` 节点，模板与验收要求随 goal 传递 |

**轻任务不委派**：上述直做用例的执行轨迹里不应出现 `call_sub_agent`；`call_sub_agent` 的 `target_mode` 枚举只有 `ops`、`station_fault_diagnosis`，手动指定 `office`/`knowledge`/`operations_analysis` 等会被拒绝并提示直做或 DAG。

4. 反向用例：要求「按工单创建人统计」应被拒并指引专业路径；App 端与定时任务不出现插件工具；无权限知识库 ID 不返回内容；发布确认点「取消」不发布、同一确认不能消费两次。
5. 原模式抽查：直连 `gd_query`、`ops`、`query`、`report` 各跑一个既有问题，工具与答数口径应与本次改动前一致。
## 7. 回归命令

```bash
cd backend
PROJECT=guangdong PYTHONPATH=D:/suyuan-assistant-test-deps /d/conda/envs/backend_py311/python.exe -m pytest \
  tests/plugins tests/project_config tests/test_guangdong_ops_metrics_tool.py \
  tests/test_assistant_knowledge_permissions.py \
  tests/test_guangdong_station_geo_tools.py tests/test_assistant_office_roles.py \
  tests/test_primary_mode_delegation.py tests/test_agent_mode_context_budget.py \
  tests/test_ops_mode_exposure.py tests/core/test_async_no_blocking_calls.py -q
cd ../frontend && PROJECT=guangdong npm run build:standalone
```

已知既有测试债（非本次引入）：`app/tools/utility/execute_echarts_python_schema_spec.py` 的「只在右侧面板展示交互图」断言在 main 上同样失败；该目录单独运行还受 Windows `fcntl` 限制。
