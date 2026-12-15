# 许昌工具整改与验收

适用分支 `xuchang`。2026-12-15 交接。项目真实环境尚未执行。先按 backend/docs/project-ownership.md 同步 main，核对当前分支、解释器、项目清单和本项目数据目录。遵循 backend/docs/tool-development.md、query-tool-development.md 和 deployment-rules.md。

## P1 中台截断与文件完整性

已在 009085bec 用模拟客户端复现。检查 backend/app/tools/xuchang/airdata_platform/tool.py 的 _describe_result、query_airdata_platform 和 airdata_calc_report_summary 两条调用路径，以及 client.py 的 query_all。固定一个已知超过 500 行的授权查询，设置 max_rows=500，再与源端同条件总量对照。模拟总量 3000 时 save_data 只收到 500 行，摘要却称完整数据已保存。

- 分别记录源端总量、实际取得、预览和写入行数。已知缺失请求范围时返回 partial，显式请求单页时只说明该页。命中上限且无总数时仅提示可能还有记录。无文件时不能宣称已全部返回，除非确实全部展示。
- 对照零行、恰好 500、超过 500、后续页失败。下载并重读资源核对行数和首尾主键。未返回总数时检查 client.py 是否误将未知总数置零并提前停止分页。

## P2 Cube 与日志

backend/app/tools/query/xuchang_cube_metrics/tool.py 超过 24 行仅展示首尾各 12 行。对照 24、25、50 行，摘要写明实际行数、展示行数、读取引用，保留命中上限提示。确认 execute_crawler_sql_query 省略 limit 与显式 50 的有效值。中台启动日志去掉完整 filters，只留必要计数和耗时。

## 注册与环境

运行 backend/tests/test_xuchang_airdata_platform.py。此前跨项目用例依赖缺失的江西清单，应换成独立测试夹具；query 顺序用例显式绑定许昌配置并同时验证禁用。合并后复测 grep 非法正则，不在项目分支重复修复共享实现。许昌部署机先查 free -m，低于 2G 停止重命令，按部署规范串行限内存执行。

## 验收记录

同步共享层后核对 todo_read、todo_write 在授权模式各出现一次，旧白名单及禁用配置仍生效。grep 使用 context_lines，委派使用 context_str。项目工具核查注册、插件启停和实际入口，关闭时不可调用。

每个案例记录分支提交、脱敏对象、固定时间窗、原始问题、源端证据、调用次数。沿同一调用对照原始结果、适配、会话投影、下一轮模型请求、右侧轨迹与最终回答。已执行零行为 empty，统计零值为 success，部分范围失败为 partial，未执行或全部失败为 failed。用隔离测试模拟异常。仅修复证据支持的偏差，补回归测试，未验证项单列。

| 案例 | 源端事实 | 修复前后状态及摘要 | 模型与交付核对 | 调用次数 | 结论 |
|---|---|---|---|---|---|
| 中台 >500 行截断与落盘 | 127.0.0.1:5287 `v_s_d_app_145`，2025-01-01~2025-12-31，源端 total=2147；全量重取 2147 行末条 id=1462 | 前：max_rows=500 时 save_data 仅 500 行，摘要称"完整数据已保存"。后：status=partial、truncated=true、possible_more=false；source_total=2147、fetched=500、preview=24、written=500；摘要"源端共 2147 条…因行数上限截断，缺少 1647 条…已保存实际取得的 500 条数据…完整数据未取得"；落盘首尾主键 9250/8499，重读 500 行一致 | 工具实跑摘要、metadata、file_path 与落盘重读核对；单测覆盖适配层 status=partial 保留 | 工具 1 次（内部 5 页）；客户端对照 1+5+22 页，只读 | 通过（真实环境） |
| 中台零行/恰好 500/后续页失败/未知总数 | 隔离模拟 total=0、500、3000、3000 第 2 页 500、total 缺失或恒 0 | 零行 empty；恰好 500 成功且不再误报"可能还有记录"；超限 partial 并报缺失数；后续页失败 partial+failed_page；未知总数不提前停页，命中上限仅 possible_more | 新增回归：exact max rows、unknown total、0 尾页、partial、无 context 不称全量 | 隔离单测（httpx 模拟） | 通过（隔离） |
| _describe_result 复核缺陷 | total=500 且 max_rows=500 时旧逻辑 possible_more 误报"源端总数未知"；尾页 total=0 覆盖已取 100 行总量；possible_more 命中上限落盘却称"完整数据已保存" | 已修：possible_more 仅在 total is None 时成立；未知 0 占位不覆盖已取行；truncated/partial/possible_more 任一成立落盘均称"完整数据未取得" | 回归测试覆盖，123 项许昌工具测试全过 | 隔离单测 | 已修复 |
| 中台报表空结果/无文件预览 | 隔离模拟空 data 与 30 行无 context | empty 补 source_total/fetched/preview/written 计数；无 context 预览截断明确"完整 N 条未落盘"，不称"已全部返回" | 回归测试通过 | 隔离单测 | 通过 |
| Cube 24/25/50 行与 crawler limit | 隔离模拟 24/25/50 行；`execute_crawler_sql_query` 省略/显式 limit | ≤24 全显；>24 首尾各 12 共 24 行，摘要含实际行数、展示行数、落盘路径/read_file 引用，无 context 标明未落盘，保留命中上限提示；limit 省略与 50 均解析为 50 并补 LIMIT 50 | 参数化回归用例通过 | 隔离单测 | 通过（隔离） |
| 中台日志 | 真实工具实跑日志 | 启动日志仅 `filter_count/selected_field_count/sort_count/max_rows`，无完整 filters；完成日志含 `elapsed_ms/pages_fetched/source_total` | 实跑日志核对 | 真实调用 1 次 | 通过（真实环境） |
| 共享工具面与插件 | main `be1add44` 更名/隔离；xuchang 插件清单 | todo_read/todo_write 授权五模式各一次、专业模式不可见；grep 用 context_lines、委派用 context_str；禁用配置及旧名 TodoWrite 仍生效；关闭 air_monitoring 后其 resident/deferred 工具移出可调用面 | 新增 tests/project_config/test_xuchang_shared_tool_surface.py 5 项；grep 15 项、共享合规 104 项、工作区相关 79 项通过 | 静态注册面/隔离单测 | 通过 |
| 分支与测试环境 | — | 已合并 origin/main `e7e0a0d12`、`069565b84`（merge commit `c1bd2065f`，冲突文件按共享层取 main）；跨项目用例改独立夹具，query 顺序用例绑定许昌并验证禁用；free -m 可用 >2G，pytest 串行 `MemoryMax=2G` | 项目层整改改动位于当前工作区（未提交） | — | 通过 |

未验证项（需后续真实对话/环境）：

- 模型侧完整链路（原始结果→适配层→会话记忆投影→下一轮模型请求→右侧轨迹→最终回答）未沿真实对话逐层核对。
- 真实中台的零行、恰好 500、后续页失败与未知总数场景未构造上游异常；本轮以隔离测试覆盖，真实环境已验 >500 截断与落盘。
- Cube 24/25/50 行为为隔离测试，未在真实 Cube 服务上重放。
- 部署主机 PATH 未安装 ripgrep，本轮临时加载容器 rg 完成 grep 15 项测试；若生产需启用 grep 工具需在主机安装 ripgrep。

## 2026-12-15 第二轮全量工具复核

同期再次合并 origin/main（`5a5f6662e` async 阻塞守门与会话资源/观测气象修复）至 `899f2ff1a`，按 `backend/docs/query-tool-development.md` 逐项复核许昌分支注册的工具（airdata 2 个、station_catalog、cube_metrics、crawler SQL、bigdata SQL、emission_inventory、traffic_status、upwind_permit_sources），发现并整改以下偏差：

- **query_airdata_platform**：过滤字段不再"非法即静默忽略"，未知字段返回 failed 并列出当前接口可过滤字段与相近字段；data 视图 selected_fields 未知字段返回可用字段；max_rows 硬校验 1~5000；失败/分页失败错误脱敏后再进模型可见摘要；schema 补 max_rows 边界。
- **airdata_platform client / airdata_calc_report_summary**：接口编码、过滤谓词错误列出合法值；`area_type=1`（区县市不支持）从调用与 schema enum 移除并明确报错；报表必填参数缺失直接 failed；跨口径同比补查失败/对比期无数据或未匹配时保留当期数据返回 `partial` 并在摘要说明未回填原因；空结果补齐计数 metadata。
- **xuchang_cube_metrics**：limit 硬校验 1~1000（schema 边界），granularity 枚举、order 成员/方向、filters 结构与取值校验并给合法值与成员速查；非字符串成员不再抛异常；语义层错误脱敏。
- **execute_crawler_sql_query**：按实际 SQL LIMIT 记录 row_limit（不再固定用默认值），命中 LIMIT 时摘要提示"可能还有更多记录"并写 metadata；完整结果落盘摘要在模型可见摘要中给出 data_id 与 load_data 读取指引；落盘失败显式披露；limit 硬校验 1~5000；表结构/查询错误脱敏。
- **execute_bigdata_sql_query**：项目子类补 limit 1~1000 硬校验与 schema 边界。
- **xuchang_station_catalog**：action/station_type 非法不再静默回退，返回合法值清单；列表参数类型归一/校验；空站点查询补相近站点/编码候选；河南目录过滤零行回显过滤条件、相近项与提示；异常脱敏。
- **query_xuchang_emission_inventory**： pollutant 非法不再静默当作缺省，返回合法枚举与相近项；top_n、坐标成对/范围、radius_km、min_emission_tonnes 硬校验；未知扇区返回可用扇区候选；空清单 list_sectors 返回 empty；源清单读取移出事件循环并脱敏失败原因；failed 输出保留 error/error_code；修正"资产不可用"测试期望为 failed。
- **query_xuchang_traffic_status**：query_type/coord_type/radius/road_grade/经纬度均硬校验并给合法值，非法 coord_type 不再静默按 wgs84 执行；参数校验前移，非法参数不消耗百度共享配额；客户端错误脱敏（含 URL/AK 查询串）。
- **analyze_xuchang_upwind_permit_sources**：越轨状态 `insufficient_meteorology` 改为 `failed`（error_code 保留在 metadata）；参数失败给出合法值/范围中文摘要；top_n 校验；数据源异常捕获并脱敏为 failed；请求排放清单但资产 unavailable 时返回 partial 并在摘要说明候选可能缺失；清单文件读取移入线程；仓库状态原因脱敏。
- **共享层回归**：`query_national_air_quality` wrapper 的零行语义此前在许昌分支 `eebf7b604` 已修，本轮合并 main 时被覆盖，已恢复 province/city 空结果 empty+metadata 并对 city 失败脱敏（此项属共享路径，需回合 main）。`test_query_result_status_contract` 中天气图片未命中期望已对齐 main 的 `failed+CHART_NOT_CACHED` 四态语义。

验证：

- 许昌工具/项目配置测试：233 项全部通过（含新增参数校验、脱敏、partial、命中上限、落盘引用回归）。
- 共享合规与状态契约测试：`test_tool_spec_compliance_20261215*.py`、`test_query_result_status_contract.py` 等 76 项通过；`test_async_no_blocking_calls.py` 6 项通过。
- 已知环境敏感项（非本轮改动）：`test_assistant_positioning.py` 3 项因 `.env PROJECT=xuchang` 加载许昌定制提示词、`test_postgres_sql_query_tool` 1 项默认基线断言在许昌配置下不成立；属共享测试未隔离项目上下文，需在 main 侧补 monkeypatch。

## 2026-12-15 参考江苏/广东分支更新

本轮 fetch：`origin/main` 无新增（HEAD 已含 `5a5f6662e`）；`origin/project/jiangsu-ops` 更新至 `48280ef87`，`origin/project/guangdong` 更新至 `2fc74d2d4`。阅读江苏 `721a07a98`、`19e1f50c5` 与广东借鉴提交 `e035bc387`，筛选对许昌有参考价值的部分：

已采纳落地：

- **工具契约守门（借鉴江苏 `test_jiangsu_tool_contract_review` / 广东）**：新增 `backend/tests/project_config/test_xuchang_tool_contract_review.py`——扫描许昌注册工具，凡调用 `context.save_data/get_raw_data` 必须声明 `requires_context=True` 且 `execute` 首参为 context（当前 0 违规）；同时校验许昌专属工具全部参数 schema 都带 description（本轮补齐 upwind 的 pollutant/candidate_radius_km/top_n 说明）。
- **Cube 未知成员错误分级（借鉴广东 `_unknown_member_error` / 江苏）**：`xuchang_cube_metrics` 现在对漏写 Cube 前缀跨 Cube 召回并提示 `'Cube.成员'` 写法、Cube 名拼错给相近/可用 Cube 清单、维度/度量用反直接给正确参数名；原成员拼错仍保留同 Cube 相近成员与成员速查。
- **SQL 失败错误分级（借鉴江苏 `_visible_error` / 广东）**：`execute_crawler_sql_query` 区分列错误（保留真实字段候选+列修复指引）、语句被拒（语法/表名类保留标识符并指向 describe_table）、数据格式错误（指向列类型核对）、连接/超时/未知（只给 `describe_query_failure` 类别并明说"与表结构无关，无需改写 SQL"），不再对连接失败误附"请先调用 describe_table"；error_code 入 metadata。

有参考价值但本轮未采纳：

- 江苏把语义目录/逐表契约整块移出长描述的收敛做法（`721a07a98`）：许昌 cube 描述 2460 字符已达标；airdata 报表 3895、airdata 查询 2795、crawler 2994 字符较长，但当前上下文预算守门通过，契约内容多为查询红线与时间窗口约束，迁移需同步调整 prompt/契约入口与回归，列为后续优化项。
- 江苏 `48280ef87` 的智能事件工作台前端交互、广东真实环境验证文档格式属各自项目业务资产，不适用于许昌。

补充验证：新增回归后许昌工具/项目配置/状态契约测试 248 项通过（含新增契约守门、Cube 错误分级、crawler 错误分级）；共享合规与异步守门测试继续通过。
