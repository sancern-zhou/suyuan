# 广东工具整改与验收

适用分支 `project/guangdong`。2026-12-15 交接；2026-12-15 完成共享层同步与隔离回归（见文末验收记录），真实环境上游取数验证仍未执行。规范依据以仓库实际存在的文档为准：分支归属与部署规范见根目录 `AGENTS.md`（「分支与更新归属规范」「构建与部署规范」），查询工具规范见 `backend/docs/query-tool-development.md`，本机部署细节见 `deploy-local/README.md`。（交接稿所引 backend/docs/project-ownership.md、tool-development.md、deployment-rules.md 与 commit ca7ac0ccd 在仓库任何分支均不存在，已按实际文档与提交修正。）

## 组分查询回归基线

基线修正：交接稿引用的 ca7ac0ccd 不存在；`backend/app/tools/guangdong/component_query/get_pm25_crustal/tool.py` 的实际近基线为本分支 a2dd7c369（查询工具空结果与失败区分落地）。核查结论：elements 为 None 时使用 Al、Si、Fe、Ca、Ti、Mn，与 schema 声明 default 一致（tool.py 内 `elements is None` 分支与 function_schema 同值），未发现默认值缺陷；六项经 `component_semantics.resolve_element_codes` 全部可解析（Al=a20002、Si=a20119、Fe=a20111、Ca=a20029、Ti=a20095、Mn=a20055）。注意客户端 `get_heavy_metal_analysis` 自身的 detection_item_codes=None 兜底是旧六项（末位 K=a20068），工具路径永远显式传已解析编码、兜底不触发——该差异已由回归测试钉住。

已完成（隔离测试，`backend/tests/test_guangdong_component_result_status.py`，固定输入 + 假客户端，不访问超站接口）：

- 省略 elements 与显式六项：客户端请求参数逐项相同（因子编码含 Mn、时间端点、date_type=1/data_type=0），同一假上游返回的记录与摘要一致（`test_crustal_omitted_elements_match_explicit_six_request`）。
- 无效元素：全无效 → failed + 元素目录、查询未执行（既有）；混合 Fe+Xx → 请求只带 Fe 编码、Xx 进 unresolved_elements 可见，不扩大范围（`test_crustal_mixed_elements_query_valid_only`）。

## 真实环境待验

2026-12-15 已完成的首批源端实测（广东工作树，直连超站接口，固定窗口 2026-12-14 08:00~12:00、莲花山 1011b、审核口径小时粒度、六元素编码）：

- 取数成功：返回 5 行，TimePoint 端点与请求窗口一一对应（08:00~12:00 共 5 个整点）。
- **缺测不填零（源端证据）**：30 个数据值 = 15 占位符（—/空）+ 15 数值 + 0 个零值；`app/utils/data_standardizer.py` 亦无 fillna/补零逻辑。
- **发现并修复伪 token 缺陷**：凭据错误时上游 GetExternalApiToken 仍返回 success=true、result 为中文错误文案（"账号或密码错误！"），TokenManager 原样缓存后，后续请求在 Authorization 头编码处以 `latin-1 codec can't encode` 报错炸出、远离根因。已修复：非 ASCII 候选一律不缓存、继续备用通道、根因文案进最终报错（`particulate_token_manager.py`，2 个回归测试，真实环境复验通过）。

以下项目仍需真实环境执行：

- get_pm25_ionic、get_pm25_carbon、get_vocs_data 同链路同类返回的源端实测（与 crustal 共用 TokenManager/客户端底座，但各自端点未实测）；多站部分超时按单站并行调用设计，编排层表现待验。
- 对照已知有数的长窗口：保存成功时能重读并保持精度；站点与城市标准报表的审核口径比对，不替换为原始值。
- 只使用广东工作树和数据目录。若需重启按部署规范使用 `deploy-local/restart-backend.bat`，核对单代校验。

## 验收记录

共享层同步（merge main be1add449 → 441de5146；grep_tool.py 冲突取 main 侧同步 `_search` + UTF-8 解码，保留 execute 整体 to_thread，事件循环守门测试通过）后核对：

- todo_read、todo_write 在授权模式（assistant + deliberation_meteorology/monitoring/chemistry/reviewer，PROJECT=guangdong 运行时实测）各出现一次；旧名 TodoRead/TodoWrite 经 tool_registry 别名归一仍生效，残留旧名为 0。
- 项目禁用配置（send_notification、execute_crawler_sql_query、get_observed_meteorology）在全部 24 个模式为 0，禁用仍生效。
- grep 使用 context_lines/context_lines_before/context_lines_after，委派 call_sub_agent 使用 context_str（be1add449 已改，`tests/test_grep_tool.py`、`tests/test_shared_tool_schema_defaults.py` 过）。
- 项目工具注册与插件启停：发现并修复 workbench_view 孤儿注册（main 1c99da5df 新增宿主框架工具未入广东插件归属测试的宿主保留集，已补入 `tests/project_config/test_guangdong_plugins.py` reserved）；`tests/project_config/test_guangdong_plugins.py` 24/24、插件运行时/路由/模式测试 100/100 过，插件关闭不可调用由运行时测试覆盖。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| crustal elements 默认 vs 显式六项（隔离） | 假客户端捕获请求参数 | 修复前无测试；补回归后请求编码/时间端点/记录逐项一致（23/23 过） | 声明 default == 代码缺省 == 解析编码 | 2 | 一致，无缺陷 |
| crustal 无效元素 Fe+Xx（隔离） | 假客户端 | 修复前仅验 metadata；补验请求只带 a20111 | unresolved 可见、不扩大范围 | 1 | 通过 |
| crustal 落盘失败摘要（隔离） | save_data 抛 OSError | 全量 30 条内联兜底，摘要"全部 30 条内联返回"，无文件承诺 | file_path=None、externalized=False | 1 | 行为正确，已钉住 |
| crustal 上游空响应（隔离） | success + api_response={} | failed（非 empty），"API返回空响应" | status/success/data 三态一致 | 1 | 通过 |
| crustal 站名未匹配（隔离） | "天河区"（城市名） | failed + 清单指引，客户端未调用 | 查询未执行可见 | 0 | 通过 |
| grep / todo / 委派参数更名（共享层） | main be1add449 | 合并落地，49 测试过 | 运行时各授权模式各一次 | - | 通过 |
| workbench_view 孤儿注册 | main 1c99da5df | 插件归属测试失败暴露；补宿主保留集后 24/24 过 | 宿主框架工具不入插件目录 | - | 已修复 |
| 组件四态源端实测 / 长窗口精度 / 审核口径 | 未执行 | - | - | - | 待真实环境 |
| crustal 真实环境取数（莲花山 1011b，12-14 08~12 时审核口径） | 超站接口实测 | 5 行、时间端点与请求一致 | 缺测=占位符（15/30），无零值填充 | 2（含复验） | 通过 |
| TokenManager 伪 token（真实环境发现） | 凭据错误 → success=true + 中文文案 | 修复前错误文案被缓存、latin-1 远端炸出；修复后不缓存、根因入报错 | 2 回归测试 + 真实复验 5 行 | 3 | 已修复 |


## 附录：分支全量工具合规审查（2026-12-15 第二轮）

对照 `backend/docs/query-tool-development.md` 审查分支注册的 132 个工具中约 45 个数据类工具（绘图/报告/写入类不套行数规则），按数据域分 6 组并行通读全部 return 路径。修复分两层：共享层（main e7e0a0d12，已回合本分支 677627cbc）与项目层（本次提交）。

### 已修复（证据支持，均有回归测试）

- **P0×5**：calculate_carbon/calculate_crustal 成功返回缺 summary 触发适配层转换丢弃 statistics（模型收不到计算结论）；calculate_trace 三个"无法分析"出口 success+缺 summary，及无 function_schema；aggregate_data 条件解析失败静默回退全量数据充当请求口径结果、无污染物列时 AQI/综合指数/IAQI 填 0；calculate_reconstruction 缺组分输入 crustal/trace 整列填 0；get_universal_meteorology 主路径必崩（save_data 返回 str 却取下标，每次成功查询误报 failed）+ ERA5 失败用经验公式虚构整条风廓线。
- **P1**：get_weather_data 批量逐城/逐站异常隔离；get_weather_forecast daily 数据丢弃误报 empty；全国空气质量空响应误报 failed；knowledge_qa_workflow 检索未执行报 empty（应 failed，测试同步更新）；knowledge_document_reader chunk 索引全越界报 success；sql_validator 逗号多表绕过白名单（实测 `FROM 白名单表, 机密表`）与 `SELECT setval()` 绕过只读（均实测复现后修复）、字符串字面量分号误拒；report_compare 未匹配城市静默混入已查询范围（P0，项目层）；4 个标准报表零行+未解析误报 empty → partial、站点报表命中上限无截断提示、异常脱敏；execute_guangdong_mart_sql describe+sql 混传硬拒绝 → 按查询执行+轻注（对齐 2026-11-27 定版）；cube 200 缺 data 键误报零行 → failed；station_operation_daily 部分切片失败误报 failed → partial、collect 摘要歧义文案。
- **P2**：错误信息脱敏（weather_image 内网 URL、xcai pyodbc 连接串、知识三件套 raw str(e)——提炼共享 `app/utils/error_sanitizer.py`）；monitoring/component 目录零匹配补相近候选、component 条件回显补全；trace 参考列回退披露与截断标记；xcai 样本量声明；get_5min_data 站名未匹配给目录候选。

### 遗留项处理结果（2026-12-15 第二轮，全部已整改或说明）

共享层（main `069565b84`，已回合本分支 `3785e9d70`）：

- 分析计算组 8 个工具全部落地：pm_pmf（碳组分缺失 partial、0 源 empty、截断声明；并修复显式指定 nimfa_rank 时 summary 取 None.confidence 导致工具崩溃的原有缺陷）、vocs_pmf（calculate 异常工具内捕获）、soluble（SOR/NOR 不可用内联表述，不再"None + 警告"自相矛盾）、crustal（缺测不再 fillna(0) 计入总量）、trace（Taylor 未完成 partial）、trajectory 轨迹（时间解析失败 failed 不再静默替换、空端点 failed、完整性按实际层数）、analyze_trajectory_sources（部分失败 partial 点名、analysis_period 用 runner 实际窗口、重试统计可见）、predict_air_quality（预测基准改为输入序列末端、删除未实现的置信区间承诺、回退与多步误差披露）。
- 气象/全国：current_weather（缺测 null、quality_score 按实际要素占比）、weather_data（21 处 NaN→null）、weather_image（not_found→failed+error_code、download=false 不再登记不存在的文件）、national 空气质量（两路径补齐 metadata、空响应=零行）、city_rankings（零行 empty、未知污染物列合法值、广东过滤入 rule_note）。
- 运维审计/明细：fetch_dataset（上限提示、RF 抽查失败点名、脱敏）、run_rules（latest 别名回退声明实际数据集）、inspect（脱敏）、zhiliao_tender_detail（失败 data=null、区分可重试与永久失败、非业务异常只给类别）。
- cube_client.flatten_rows（200 缺 data 键 → failed）：上一轮误改在项目分支，本轮已在 main 同步，共享路径以 main 为准。

项目层（本分支）：

- guangdong_query_metrics：未知成员 difflib 候选（含漏写 Cube 前缀）、操作符错误列合法值、describe+取数混传按查询执行并轻注、summary 补执行范围（Cube/度量/维度/时间/过滤）。
- guangdong_ops_metrics：操作符合法值、order 校验在混传时同样生效。
- execute_guangdong_mart_sql："数据截至"区分表级新鲜度与同步源整体水位（metadata.data_as_of_basis）、补语句级超时 5 分钟（与仓内其他 PG 连接一致，修正 docstring 失实）、describe 分支显式给 metadata。
- query_gd_suncere_report_compare 描述瘦身；city_hour/station_hour 口径回退（结束时间解析失败）写进 summary。
- tool_city_day_old_standard_report（休眠工具）：分段失败不再吞成零行，全部失败 failed、部分失败 partial 点名。
- gd_ops_audit_evaluation：信封 summary 带结果事实（核验失败/覆盖不完整/一致/变化分别表述），失败 data=null。
- sanitize_error_text 改为转出共享实现（app/utils/error_sanitizer.py），项目侧只保留 close_candidates。

### 真实环境验证记录（2026-12-15 21:00-22:00，生产凭据直连上游）

固定条件：组分站点 莲花山（1011b）、小时窗 2026-12-14 08:00~12:00；未打印任何业务明细值与凭据。

| 工具 | 结果 | 关键证据 |
|---|---|---|
| get_pm25_ionic | success 5 行 | 审核口径该窗 0 条 → empty（正确，上游审核数据未覆盖该日）；原始口径 5 行 = 5 个数值 + 70 个占位符 + **0 个零值** |
| get_pm25_carbon | success 5 行 | 5 数值 + 15 占位符，无零填充；摘要写"审核口径小时粒度" |
| get_vocs_data | success 5 行 | 45 数值 + 5 字符串；唯一 `0` 来自元数据字段 `data_type`，**无测量值被填零** |
| get_pm25_crustal | success 5 行 | 15 数值 + 15 占位符，与此前一致（缺测=占位符） |
| guangdong_query_metrics（未知成员） | failed | 摘要给出目录相近成员 `WorkOrder.overdueCount / InspectionTask.overdueCount / WorkOrder.overdueRate`（含漏写前缀场景） |
| guangdong_query_metrics（取数） | success 1 行 | 摘要含 Cube/度量/时间范围/数据截至/质量状态；`data_as_of` 经核对 = `mart_work_order_analysis.refreshed_at` 真实值（非 now()） |
| guangdong_query_metrics（describe+取数混传） | success 1 行 | 按查询执行，摘要附"已按查询执行并忽略"轻注，不再硬拒绝 |
| execute_guangdong_mart_sql（正常） | success 5 行 | `data_as_of_basis=table`，摘要"数据截至 <refreshed_at>"；达上限时给出截断提示 |
| 同上（非白名单表） | failed | "SQL校验失败，查询未执行: 表名不在白名单中: query_audit" |
| 同上（逗号多表绕过） | failed | **修复生效**：`SELECT * FROM dim_station, guangdong_sync.query_audit` 被白名单拦下（修复前可通过） |
| 同上（字符串内分号） | empty | **修复生效**：`LIKE '%;%'` 不再误报"不能执行多条SQL语句" |
| query_gd_suncere_city_hour | success 48 条 | 摘要写"原始实况口径"+ 时间范围 + 条数 + 外部化说明 |
| 同上（城市名错别字"广洲"） | failed | 摘要"城市 广洲（相近名称：广州）未匹配到城市编码，查询未执行"，metadata 带 `name_candidates` |
| get_current_weather（广州） | success | 12/12 要素齐全 → `quality_score=1.0`（按实际非空占比计算，非硬编码 0.9）；**无 NaN**；适配层投影后 status=success |

结论：改造点在真实上游上行为符合规范；两处安全修复（白名单逗号绕过、分号误拒）已实证生效；缺测一律以占位符/null 表达，未发现零填充。

仍未验证：

- 长窗口（跨日/跨月）落盘精度与重读、站点与城市标准报表的审核口径比对（需业务认可的样本）。
- predict_air_quality 时间基准改动对既有历史分析结论的影响，需用真实序列回归。
- tool_city_day_old_standard_report 仍为休眠工具（未注册），启用前建议补一条集成测试。
- 正面标杆：execute_guangdong_mart_sql（describe_table 契约+截断实证+脱敏）、三个站点目录工具、query_gd_suncere 站点级工具与 tool_wrapper（四态+外部化声明有模型侧回归）。
