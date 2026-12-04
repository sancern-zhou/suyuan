# 广东 Web 助手能力包（2026-12-03）

试点目标：用户只进 **Web 助手** 一个入口，就能完成监测取数、运维问数、规程溯源、图表交付，以及由专业子 Agent 承接的工单审核与故障诊断、由助手直接编排的跨域风险核验。平台「智能体平台 → 选模式」的原有用法不变。

## 1. 工具与插件如何并存

- **工具只实现和注册一次**（`global_tool_registry`）。平台专业模式继续用自己的白名单引用同一批工具；助手不复制实现。
- **助手一轮工具集 = 基础集 ∪ 当前用户已启用插件的工具**。同一工具在助手工具集中只出现一次；它要么属基础集，要么属某一个插件（加载期 I1/I2 强制划分，与基础集重叠或跨插件重复都会被拒绝）。
- **插件声明能力边界，不做新权限系统**：清单写工具、依赖、风险级与方法技能；数据范围、资源归属与操作权限仍由工具运行时的既有校验承担。用户开关只控制助手直载，下一轮对话生效。
- **发现机制**：高频工具常驻完整 schema，低频工具以存根常驻、`tool_search` 取回参数契约；方法技能由运行时在每轮首次模型调用前注入会话目录（一行一条"技能名：描述"，只追加、按指纹去重），模型按描述匹配后 `view_skill` 读正文，正文不常驻。技能与工具多对多：同一技能可被多个插件声明，目录按技能去重，属当前入口的已启用插件才出现。

## 2. 能力清单

默认启用六包（`backend.plugins.default_enabled`），普通登录用户开箱即用；受控选项需用户在「插件设置」显式开启。

| 插件 ID | 作用与副作用 | 工具（常驻 / 按需） | 默认 | 方法技能 |
| --- | --- | --- | --- | --- |
| `guangdong_monitoring_stations`（项目） | 监测平台站点名称/编码/城市区县/类型/坐标；超站组分能力与站点清单。只读，无副作用 | `monitoring_station_catalog`、`component_station_catalog` | 开 | `guangdong-station-lookup` |
| `air_monitoring`（项目清单替换共享） | 城市/区县/站点空气质量正式报表、同比、日均与小时取数、排名核算。只读外部接口 | 常驻：`query_city_standard_report`、`query_city_standard_yoy_report`、`query_gd_suncere_city_day`、`query_gd_suncere_station_day_new`、`query_station_standard_report`、`query_national_province_air_quality`；按需：`query_gd_suncere_city_hour`、`query_gd_suncere_station_hour_new`、`query_gd_suncere_district_day`、`query_gd_suncere_district_report`、`query_gd_suncere_regional_comparison`、`query_gd_suncere_report_compare`、`query_station_standard_yoy_report`、`query_xcai_city_history`、`analyze_city_pollutant_rankings` | 开 | `guangdong-air-monitoring-answers` |
| `meteorology`（项目清单替换共享） | 广东 21 地市 NMC 观测、ERA5 历史网格、Open-Meteo 预报、站点级气象与风廓线。只读 | 常驻：`get_current_weather`、`get_weather_forecast`、`get_weather_data`；按需：`get_universal_meteorology`、`get_platform_weather_image` | 开 | `guangdong-meteorology-lookup` |
| `guangdong_ops_metrics`（项目） | 工单、告警、巡检、设备、绩效的**聚合**指标，口径唯一，带数据时点与质量状态；写 `guangdong_sync.query_audit` 审计 | `query_guangdong_ops_metrics` | 开 | `guangdong-ops-metrics-answers`、`operations-risk-prevention-report` |
| `knowledge_base`（共享） | 检索当前账号可读知识库、读原文并登记会话资源；图谱只读检索 | 常驻：`knowledge_qa_workflow`、`knowledge_document_reader`；按需：`knowledge_graph_query` | 开 | `knowledge-evidence-answering` |
| `charts`（共享） | 结构化数据生成趋势/对比/堆积/占比图与专用业务图型，**写会话资源**，不外发 | `create_data_chart`、`create_business_chart` | 开 | `data-chart-delivery` |
| `office_reader`（项目） | 读取 Word/PPT 并回答、摘录与整理，轻量阅读不委派 | `read_docx`、`read_pptx` | 开 | `office-document-reading` |
| `compute`（共享） | 通用 Python 与文件操作、自定义 ECharts。Windows 部署为普通子进程，无独立低权限沙箱 | `execute_python`、`write_file`、`list_directory`、`search_files`；按需 `execute_echarts_python`、`grep` | **关**（受控） | — |
| `report_package`（共享） | 报告包文件生成，写会话沙箱 | `create_report_package`，依赖 `compute`、`charts` | **关**（受控） | `analysis_report_workflow` |
| `report_publish`（共享） | 对外发布到智能报告中心，**每次调用需用户确认** | `publish_report`，依赖 `report_package` | **关**（受控） | — |
| `gis_spatial`（共享） | 地图交互依赖问数工作区的渲染与回执链 | — | **不开放** | — |

配套说明：

- **5 分钟级精细取数**不进助手插件，由 `query_monitoring_station` 固定问数工作者承接；**超站组分批量取数**由 `query_component` 承接；**轨迹与输送研判**由专家工作者承接。
- **工单审核**委派 `ops`（规则筛查 + 人工复核链路不变）；**站点故障诊断**委派 `station_fault_diagnosis`；**运维操作风险分析**由助手直接编排：用 `gd_ops_data_*` 叶节点与 `gd_ops_risk_analysis` 组 DAG（并发 3、节点 12、重试 3、补图 2、总时长 1800 秒）并自行整合，不整体委派 `operations_analysis`（2026-12-03 调整：它是纯编排父模式，助手拥有同一套 DAG 权限，整体委派等于两层编排、两次整合）。编排前读技能 `operations-risk-prevention-report`；正式的风险防范报告交回平台「运维操作风险分析」模式，用户开启报告包插件后才在对话内生成。
- **方法技能目录**：综合入口 8 条、监测入口 6 条、运维入口 6 条（开启计算+报告包+发布后 7 条），整份约 0.6–0.8K 字符，独立于 65K 工具 schema 预算。运维风险分析技能随 `guangdong_ops_metrics` 进入，报告成稿方法随 `report_package` 进入（两者都是启用插件的技能，不做全局常驻）。
- **PPT、画板**沿工作空间升级；**办公材料**：轻量阅读与摘录直做（`office_reader`），格式化制作与批量加工走 DAG 的 `office` 节点；**正式报告**交回平台「报告」模式与复核入口。

## 3. 路由决策（助手如何判断执行方式）

1. 正式报告先整理材料、口径与待确认问题，再引导到平台「报告」模式。`query`/`expert`/`report` 主模式不能作为子 Agent。
2. **轻任务直接做**：办公文档阅读与整理、监测与运维取数、知识问答、专家分析、报告正文都在对话内完成（取数 → 核算 → 图表 → 资源交付）。轻任务单次委派的固定开销（子 Agent 冷启动 + 父 Agent 两轮整合）远大于任务本身。
3. **只有重任务才单次委派**（`assistant_sub_agent_modes` 硬约束）：`ops` 工单审核、`station_fault_diagnosis` 站点故障诊断。其它目标（含 `operations_analysis`）在 `call_sub_agent` 的 schema 枚举里就不出现，盲调也会被拒绝并给出替代路径。
4. **需要并行证据分支或先后依赖时用 DAG**：叶节点仍可使用 `query_monitoring_*`、`query_component`、`expert_*`、`office` 与 `gd_ops_*`——办公的格式化制作与批量加工、组分批量取数、专题分析都走这里，而不是单次委派。
5. 没有可执行路径时说明缺什么能力或输入，不虚构结果。

数据边界：插件未开放的明细、人员字段或对外写操作，不通过委派、脚本或网页检索绕过；只有该专业路径本身对当前用户开放时才委派，并保留其审核与交付约束。

## 4. 入口预设（综合 + 聚焦）

入口是**同一助手运行时的一组能力默认集合**，不是新模式：提示词主体、权限校验、发布确认全部共享，只换默认启用的插件和一段不超过 1000 字的场景说明。

| 入口 | 可用插件 | 默认装载 | 初始 schema 实测 |
| --- | --- | --- | --- |
| 综合（默认，`general`） | 项目开放的全部 9 个 | 六包 | 60,600（余量 4,400） |
| 监测分析（`monitoring`） | 站点、空气、气象、知识、图表 | 同上五包 | 约 58,800 |
| 运维管理（`operations`） | 站点、运维指标、知识、图表、计算、报告包、发布 | 前四包 | 约 40,000；连同计算+报告包+发布约 49.3K |

- 拆分的主要收益在**运维入口**（省约 21K 字符）和**重型能力的归属**：报告包/发布/计算在综合入口全开会超预算，在运维入口内不会。监测入口只省约 2K，因为运维指标包本身很小。
- 入口内仍可用插件开关调整；不属于当前入口的插件在设置页标为「该能力属于其他入口」。选错入口时助手提示切换，入口本身不是权限边界。
- **切换方式**：对话输入区的分段选择器（综合 / 监测分析 / 运维管理），样式为胶囊分段；选择写入用户偏好 `assistant_entry`，从下一轮对话生效，请求体带 `entry_id`。未声明或未知入口返回 400。
- **未来噪声监测**：新增一组噪声插件 + 在 `entries` 里加一个预设即可，框架不动。

## 5. 权限与预算

**运维指标允许名单**（`backend/app/tools/query/guangdong_ops_metrics/tool.py`）同时约束目录、度量、分组、时间维度、过滤、排序与结果投影；投影在模型可见结果和会话落盘之前生效。排除三类：人员姓名（`createUserName`、`currentUserName`、`managerName`）、金额（`avgExpense`、绩效核减/扣款/实发）、高基数标识（`deviceCode`、`orderRef`、无字典的 `regionId`）。目录新增成员默认不开放，`tests/test_guangdong_ops_metrics_tool.py` 会把未评审的新成员打成红测。平台 `guangdong_query_metrics` 与 SQL 工具的成员范围不变。

**知识库**：Web 助手入口由服务端写入认证账号 ID，三个知识入口按「存储范围可见 + 公开或本人所有」校验；被排除的库在结果中列出，不会退化为全库检索。图谱在其它带上下文的入口也补上存储范围过滤。

**发布确认**：`risk: publish` 的工具在无人值守、子 Agent、App 入口一律拒绝；Web 交互中先生成确认卡，同意后在 Redis 原子消费一次性授权，参数变化、过期、并发重复消费都不会执行。

**初始 schema 预算实测**（`PROJECT=guangdong`，含存根与 `tool_search`）：

| 项 | 字符 |
| --- | --- |
| 助手基础集（19 工具，Web 去掉 `spawn`，单次委派枚举收敛后） | 27,295 |
| 默认七包（18 常驻 + 12 按需存根 + `tool_search`） | 33,305 |
| **合计 / 上限** | **60,600 / 65,000（余量 4,400）** |

入口实测：监测分析 58,767（余量 6,233）、运维管理 39,855（余量 25,145）。单次委派白名单还带来额外节省：`call_sub_agent` 的目标描述从全量子模式契约缩到 2 个重任务，基础集少约 2.3K。

受控账号同时开启 `compute` + `report_package` + `report_publish` 会超出 65K，运行时按依赖顺序从后向前丢弃并记录 `over_budget`。**验证发布链路时先关闭气象包（约 7.6K）腾预算**，确认设置页里 `report_publish` 处于已启用且未被预算丢弃。

## 6. 部署与验收

1. 更新工作树后重启 `suyuan-web` 与 `suyuan-worker`（注册表、清单与提示词都在进程内装配）；前端按 `frontend/` 的 `PROJECT=guangdong npm run build:standalone` 构建发布。
2. 设置 → 插件：确认七个默认包为开，逐项关闭再开启验证下一轮生效；`gis_spatial` 显示未开放原因；开启 `report_publish` 而没开依赖时能看到依赖提示。
3. 输入区切换「监测分析 / 运维管理 / 综合」：设置页应显示当前入口；监测入口问运维指标、运维入口问空气质量时，应提示切换入口而不是编造能力；运维入口内开启计算 + 报告包 + 发布不应再触发预算丢弃。
4. 固定题验收（记录右侧面板调用轨迹）：

| 提问 | 期望路径 |
| --- | --- |
| 广州今年 PM2.5 同比怎么样，并画趋势 | 直做：`query_city_standard_yoy_report` + `query_gd_suncere_city_day` → `create_data_chart`，答案带时段、口径与单位 |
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
  tests/test_create_data_chart.py tests/test_assistant_knowledge_permissions.py \
  tests/test_guangdong_station_geo_tools.py tests/test_assistant_office_roles.py \
  tests/test_primary_mode_delegation.py tests/test_agent_mode_context_budget.py \
  tests/test_ops_mode_exposure.py tests/core/test_async_no_blocking_calls.py -q
cd ../frontend && PROJECT=guangdong npm run build:standalone
```

已知既有测试债（非本次引入）：`app/tools/utility/execute_echarts_python_schema_spec.py` 的「只在右侧面板展示交互图」断言在 main 上同样失败；该目录单独运行还受 Windows `fcntl` 限制。
