# 站点运行监控日报

共用实现：`backend/app/services/station_operation_monitor/`。部署配置和项目站点名单由对应项目分支维护，运行状态始终存储到显式配置的 `DATA_REGISTRY_DIR/station_operation_monitor`。

## 配置与运行

将项目配置部署为 registry 下的 `station_operation_monitor/config.json`。配置字段：
- `stations`：去重后的 `code/name/city/type`；`type` 为国控或省控。`confirmed=true` 时 `active` 为经确认的在运状态；未确认候选站只在实际取得记录后纳入监控，无记录者单列待核实。
- `sources`：来源名称、`base_url/token_endpoint/hour_endpoint`、`username_env/password_env`、可选headers与`station_types`。凭据仅从环境变量读取，不能写入配置或快照。带 `role: "verification"` 的条目是核实源（当前为中国环境监测总站全国发布平台，`base_url` 加 `station_types`/`timeout_seconds`/`request_interval_seconds`，无需凭据）：小时采集不调用它，只在出报时对当期列出的国控离线事件逐小时核实。
- `national_sources`：国控回补核查来源列表；必须有一个来源完整补齐全部缺失小时的六参数，才算已回补；不能拼接两个不完整来源冒充单源完成。
- `provincial_source`：省控唯一回补核查来源。
- `collection_cron`：默认北京时间每小时25分；`arrival_grace_minutes` 默认20分钟。`bootstrap_hours`默认48，后续`lookback_hours`默认6，同时复查持续未恢复上传的历史区间。
- `report_title/organization`：报告抬头；未提供期号时标为待人工确认；编制许凡、校核张涛、主送省生态环境厅监测处、抄送各驻市站直接保留批准模板原文，不接受人员配置覆盖。

工具 `station_operation_daily(action="report")` 会刷新至当日10时，计算昨日10时到今日10时的24个小时结束标签，并生成不可覆盖的JSON和Word产物。定时任务使用workflow模式绑定 `station_operation_daily_report`，安排每天10:30开始，确定性计算并填充固定模板，不调用LLM。取数不完整仍可生成明确标注“待核实”的报告，但不得声称全部运行正常。

CLI：从项目根运行 `python backend/scripts/station_operation_monitor.py --env-file backend/.env collect` 或 `report`。显式路径统一通过`resolve_agent_path`解析；工具结果路径通过`format_agent_path`格式化。

小时采集由既有worker的FetcherScheduler执行。默认fetcher配置下，只有上述部署配置存在才自动加入`station_operation_monitor`；项目采用显式fetcher列表时须将该名称加入allowlist。不要另起使用不同registry的web/worker。启用新工具及fetcher需要重启对应部署的worker。

## 判定与边界

- 连续整站小时数据缺失任意时长纳入事件，正常0值不属于缺失。带括号质量标记的数值应分别保存数值和标记，不将其解析失败视作离线。
- 有任一六参数数值表示数据传输已有返回；六参数全部数值补齐表示数据完整回补；质量标记是否影响有效性另行核实，不能等同于离线。
- SQLite保留首次缺失时间，即使后来回补也不删除原事件证据。采集原文保存在不可覆盖gzip快照中。失败查询、格式异常、空城市响应与疑似截断响应不改变站点缺数状态。
- 恢复与回补分别计算。已恢复上传的事件在缺失时段或恢复时刻落在过去24小时窗口内时展示：前一期写持续跟进、出报后恢复的事件，下一期列明已恢复与回补状态一次；两者都早于窗口后不再跟踪，窗口外不因待回补或晚到回补继续跟踪。持续未恢复上传的事件继续跟踪，不设3天或3期上限。
- 此处“离线”为小时数据缺失的运行监控口径，无法据此证明设备物理离线。无法回补需要额外确认依据，当前脚本不会因持续缺数直接给出无法回补。
- 城市聚合小时数据不能推断具体站点状态；未配置核实源时，报告必须披露国控单源限制（`SINGLE_NATIONAL_SOURCE_NOTE`），配置后换成核实口径说明。
- 国控离线事件的核实（`runtime.verify_national_entries`）不改变省平台观察到的离线小时、起止和时长，只允许上调：事件后总站出现六参数齐全的小时判已恢复，缺失时段在总站整段齐全标数据已回补；人工确认的无法回补不被覆盖。总站按整点返回全网快照（`GetAQIHistoryByConditionHis`，保留约24小时），超出保留期或未发布的小时回空数组（2026-12-23 实测）或回退成最新一小时（2026-12-22 实测），两种形态都只判该小时不可核实：不算缺数，也不会让整轮核实失败；仅当一个条目的快照全部问不到时才记核实失败。客户端必须校验返回小时标签，此前报告存下的核实结果（`verification_cells` 表）在平台数据过期后继续作为依据。核实数据不写 `cells/runs/unpublished`，因此不会开事件、不进回查轮转、也不会让 `report_ready` 变假；任何失败只在 limitations 追加一行。两套平台的站点编码各自独立（名录 1001A 是广雅中学，总站 1001A 是万寿西宫），按“站名在广东省内唯一”自动配对，配不上的记为平台无此站。
- 部署顺序：核实源加入 registry 配置必须与加载新代码的重启一起做。旧代码会把核实源当成采集源，导致全部切片取数失败。
- 首次运行无法还原此前已经回补的缺口；未确认名单不能声称代表全省正式在运总数。

测试：`python -m pytest backend/tests/station_operation_monitor -q`。覆盖窗口边界、质量标记、查询失败、名录、跨日未结跟进、双源完整回补、部分回补、乱序重查和Word输出；`test_national_publish.py` 用假平台覆盖总站核实的六种结论、小时标签校验、编码配对和失败隔离。

## 模板用语

正式模板正文不含污染物缺失清单、接口名称或反馈流程记录；表格未知核实项填 `/`，备注使用恢复/回补业务表述，技术证据保存在核查JSON中。
