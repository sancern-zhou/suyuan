# 广东平台查询工具开发与验收方案

适用于广东项目，继承[查询工具规范](../../../backend/docs/query-tool-development.md)与[工具开发规范](../../../backend/docs/tool-development.md)。平台依据为 develop-v5.4.0.0 的 321f91407。源码证明的是该版本的行为，线上版本、授权、数据覆盖与正式评价政策须分别核对。

## 从问题到查询

模型判断用途、对象、时间粒度、指标和可比性。工具校验枚举、授权范围、数据源和必要参数，禁止根据关键词改变口径。明确要求审核时不能补原始。歧义影响结论时说明候选与差异。已成功执行同一请求后，只有条件或证据变化才重查。

|用途|入口和限制|验收基准|
|---|---|---|
|过程与空间分析|城市和站点日、小时、区县日与区县小时。Agent 工具不暴露 response_format/分页参数，默认 structured 数值 DTO 并内部完整翻页；display 仅保留内部页面对照诊断通道|对象、时间、浓度单位与精度、标记、扣沙、发布分支与内部翻页完整性都要一致|
|正式评价与排名|Report Filter。指定精度时显式请求 PM2_5_Decimal，保留统计有效性与修约条件|与平台同范围报表逐项比对，缺参评对象禁止全域排名|
|同口径同比|Compare Filter 两期共享 NsType，分别记录两期范围。历史执行标准不同则分别查，披露不可比项|核对两期分母、有效性、同比值和排名范围|
|页面核对|Display 字段可能为带括号标记的字符串|保留标记，不把解析失败解释为缺测原因|

## 执行边界

1. 工具入口记录用户要求和已解析对象。未解析项逐个披露。区分 requested、sent、verified，发送参数不构成生效证明。禁止记录凭证和带鉴权的 URL。
2. 客户端按端点编码。List 和 Filter 不依赖 skip/max，PagedList 才按 items、totalCount 处理；分页适配由工具内部固定页长自动翻页并校验总数与页间一致性，不向模型 schema 暴露 skip_count/max_result_count/response_format 等页面参数。每个分段记录起止和数据类型，异常段不能消失。同步请求通过线程隔离。非幂等操作不得套用查询重试。
3. 广东适配层先从原始对象保留编码、时间、DataType 和质量标记，再结合通用标准化结果生成 measurements。仅对有来源的字段赋值。真实零保留，缺测和解析失败均为空且原因分开。不得以缺项补零重算 AQI。全空行不能推断为平台补齐。
4. 质量校验使用完整结果。先按对象、时点和口径检查重复及冲突，再按活跃期和接口粒度计算预期对象及时段。分页未遍历完不判定权限缺失。分指标报告有效、缺测和解析失败。汇总报表按统计周期校验，不能套用逐日预期。无法推断预期时明确未知。
5. 统一 UDF 五字段。合法零行为 empty，统计零为 success，确认范围缺失且有可用结果为 partial，无法解释响应或无成功分段为 failed。全部观测无效时保留行数，明确无可用浓度和原因未知。摘要须包含限制，预览采样不改变状态。完整数据按 owner 登记，验收覆盖资源重读和压缩后的模型上下文。

## 平台证据与实施顺序

- 第一批先处理五类观测入口的缺测、标记、身份、请求透传、异常结构和有效性反馈。DATCityAutoMapperProfile.cs 第87行起拼接标记。城市日、城市小时、区县日服务的 catch 会返回空集合，空响应不能证明现场没有观测。以模拟 DTO 和请求捕获回归。
- 第二批逐端点验证授权和业务等价性。DATCityDayAppService.cs 第252至316行按服务端日期切换近期来源、按2021年分规划期。7/8 按记录补位、AppMixedSrc 按时间切分、报表 99 转审核并启用 AppMixedSrc，三者不可互换。发布14有专用分支。TableHelper.cs 按 NsType 选表，GBA 的2026边界不可推广。核对2020/2021、2025/2026、近期边界及跨段失败。
- 第三批验证 ReportDataQueryService.cs 第93、556、702、892行的字段投影、对比、混合规则。只返回名称时需用目录消歧。对照全字段与指定字段、整数与小数、21城与部分对象、区县真分页和重复页。真实响应仅在授权环境留存。
- 发布前以冻结样例复查请求、原始响应、登记数据、右侧轨迹、模型收到的摘要及最终回答。缺测当零、错误成功、混用审核与原始、错误全域排名任一出现即不通过。无真实样本的场景标为未验证。

## 第一阶段实现边界（历史记录）

|模块|已实现|仍需验证或补齐|
|---|---|---|
|观测适配 observations.py、numeric_value.py|五类观测的数值、标记、编码、DataType、缺测统计与重复键提示，保留平台 AQI|质量标记业务释义、数值单位和历史精度对照，重复冲突处理|
|覆盖校验|非分页城市和站点按请求编码核对，城市日按日期计缺口。区县日保留真实分页|站点启停与小时网格、区县跨页、报表参评集合、完全未出现的目标指标|
|gd_suncere_api_client.py 与查询工具|城市日透传 ns_type 和 cal_area_type。多段响应保留成功范围和失败段，成功零行与结构错误分开|已移除 2025/2026 新国标自动边界及遗留旧标准/兼容报表工具；`ns_type` 显式指定，默认2|
|报表|主城市和站点报表显式选 PM2.5 时追加小数字段。区县 Filter 按完整列表单次取数|未收到小数字段时的旧回退、同比派生字段、历史规则与生产权限需另验|

离线回归入口为 backend/tests 下的 test_guangdong_suncere_contract.py、test_guangdong_suncere_result_status.py、test_guangdong_suncere_wrapper_result_status.py、test_guangdong_standard_report_result_status.py、test_guangdong_standard_comparison.py 和 project_config/test_guangdong_standard_reports.py。固定区县目录只用于测试，不能证明部署目录已配置。

## 第二阶段实施与验收（2026-12-31）

适用范围为五个常规观测工具。客户端从固定名单选择路由；Agent 工具 schema 不再暴露 response_format，默认走 structured 数值 DTO，display 仅保留内部页面对照/诊断参数。区县日/小时等 Paged 接口由工具内部固定页长自动翻页并核对总数与覆盖，满额或部分页不再交给模型翻页。任一入口失败均不更换接口、账号或口径。外部 Token 对新接口的授权尚未验证。

|查询对象|结构化入口|平台服务依据（321f91407）|
|---|---|---|
|城市小时|GET GetDATCityHourListAsync|DATCityHourAppService.cs 79、233–237，按时间、编码和 DataType 筛选。常规路径未按 CalAreaType 过滤|
|城市日|GET GetDATCityDayListAsync|DATCityDayAppService.cs 82、278–313，规划期按日期选表|
|站点小时|POST GetDATStationHourListAsync|DATStationHourAppService.cs 54、197–245，先核对角色可见站点|
|站点日|POST GetDATStationDayListAsync|DATStationDayAppService.cs 294–327，区分普通来源与混合来源|
|区县日|GET GetDATDistrictDayPagedListAsync|DATDistrictDayAppService.cs 178–185，返回 items 与 totalCount|

### 口径选择

- data_type 明确指定时只查该口径。0 为原始实况，1 为审核实况，2 为原始标况，3 为审核标况。发布 14、混合 7/8/99、回算 15 留给独立业务契约；城市发布统一使用独立城市发布工具，不在常规观测工具暴露 dataType=14。
- 城市和站点日未指定时，按运行机本地日历分段，今天及此前三个自然日取原始，更早取审核。小时未指定时按结束日期选择，structured 跨分界须明确指定或拆分。区县日默认审核。自动选择属于客户端约定，不证明当日已审核。
- ns_type 默认为 2，可显式传 1。城市日 cal_area_type 支持 0、2、3、4、5，区县日支持 0、1、2。扣沙仅开放 0、1。平台未回显的参数只记作请求，不能宣称平台已核实。正式评价及同比继续走报表工具。
- 例如对单日城市审核数据进行分析，调用 query_gd_suncere_city_day，参数可写为

~~~json
{"cities":["广州"],"start_date":"2026-12-01","end_date":"2026-12-01","data_type":1,"ns_type":2,"sand_type":1,"cal_area_type":0}
~~~

### 完整性与停止条件

结构化结果在登记前逐行验证对象、时间边界、DataType 及浓度类型。超范围、来源冲突、缺少关键身份、错误结构均失败。数值 -99 按平台 AirCityConst.InvalidValueOptions 记缺测，真实零保留。Mark 单独存储，不推断标记的业务含义。自动补行可能使时段齐全，仍需检查 quality.by_field 和 no_valid_concentration。

完整批次按去重编码及闭区间时间槽计算 quality.coverage。小时使用无时区的本地整点，日按日期归并。expected_slots 为请求对象数乘时段数，observed_slots 只计唯一时槽。确认缺口、重复、解析异常或全无有效浓度时标记 partial。个别合法缺测随质量信息披露，保留其他可用指标。它衡量请求覆盖，未扣减停运时段，不可称为考核有效率。区县 Paged 接口由工具内部翻页取全量后计算完整覆盖；分页提前为空或总数矛盾时失败。成功空列表仍为 empty，原因未知。

### 验收证据与上线前检查

新增 test_guangdong_suncere_structured.py，沿用第一阶段六组回归。七个文件合计 126 项通过，12 条 Pydantic 相关警告。模拟传输层，验证五个 wrapper 的请求、响应与模拟保存，另测会话投影、分段失败、权限拒绝、错误口径和无降级。没有连接生产账号。

1. 用同一授权测试账号，在五个入口按相同对象、时间、国标、数据源和扣沙条件逐项比对 List 与 Display。核对编码、时间格式、时区、单位、数值精度、标记、补齐及权限过滤。确认 JSON 数值类型和本地时间约定。
2. 核对近期分界、历史规划期、站点启停、区县跨页及真实目录覆盖。若一端无权限，记录失败，不放宽权限或自动替换。
3. 回放完整会话，对照右侧轨迹、模型实际输入、登记资源重读和最终答案。权限、数据等价性和真实会话均通过后再评估切换默认入口。

## 第三阶段正式报表

[源码依据与真实数据对照步骤](guangdong-report-acceptance.md)涵盖单期及比较排名、改善率、有效天数与独立名单核验。默认视图仅展示复核通过的名次。实数和会话尚待验收。

## 第四阶段查询入口与验收

范围限广东项目已注册监测工具。保留各插件开关和项目禁用项。未注册的历史实现不参与接入。

| 能力 | 监测问数主模式 | 固定流程 | 助手监测分析 | 助手综合 |
|---|---|---|---|---|
| 城市小时、日均、历史、正式报表及同比，区县日均、报表，区域对比，全国省级 | 直接 | 城市、混合 | 默认 | 默认 |
| 站点小时、日均、正式报表及同比 | 直接 | 站点、混合 | 默认 | 默认 |
| 城市排名分析 | 直接 | 报告主模式核算 | 默认 | 默认 |
| 站点五分钟 | 直接 | 站点、混合 | 默认 | 可选 |
| 九项组分查询 | 直接 | 组分 | 默认 | 可选 |

默认指插件默认启用，仍可按需加载工具定义。区域对比用于城市小时输送分析。正式统计优先使用对应层级的标准报表及同比工具；旧国标需显式传 `ns_type=1`，不按日期自动切换或拆段。固定流程同时检查模式白名单与取数阶段许可，按对象选择专用流程，混合流程用于跨层级任务。

回归见 backend/tests/project_config/test_guangdong_modes.py 中 test_monitoring_query_access_across_modes_and_plugin_switches 及 test_guangdong_plugins.py。实机会话另核站点小时、区县日均、区域输送、同比、五分钟与组分问题，记录入口、插件偏好、检索与调用轨迹、模型实际输入、最终引用和数据口径。逐项关闭插件并复测下一轮，检查直调权限是否消失。实数验收沿用第三阶段方案。

## 第五阶段补充能力（2026-12-31）

补充区县小时、城市发布数据、官方城市排名与 DataCenter 发布数据四类能力。它们归入 `guangdong_monitoring_extras` 扩展包（默认不装载，监测分析入口默认启用、综合入口按需开启），不加入默认 `air_monitoring` 初始 schema；同时加入监测问数主模式、运维问数与监测固定问数流程（`query_monitoring`、`query_monitoring_city`）白名单。

| 工具 | 接口与返回口径 | 边界与校验 |
|---|---|---|
| `query_gd_suncere_district_hour` | `DATDistrictHour` 分页结构/展示接口，按9位区县编码查询，支持区县名或按城市展开；工具内部固定页长自动翻页取全量；平台按请求区县×小时补齐占位行 | 平台无 sandType；缺测占位（-99/—）按 null 保留，quality.by_field 与 no_valid_concentration 披露；不把补齐行当有效观测；schema 不暴露分页/response_format |
| `query_gd_suncere_city_publish` | `DATCityPublishHour/Day/Month/Year`，官方城市发布口径；时/日工具内部自动翻页并以 Codes 服务端筛选，月/年接口无 Codes，先取全量再按请求城市本地筛选 | 不接收 data_type/ns_type；schema 不暴露分页；缺失/占位保留 null；保留等级、首要污染物、AQI/AQCI、达标天数、发布原值与 pollutant_levels/pollutant_per/ranks；月/年成功空列表记 empty，原因未确认 |
| `query_gd_suncere_city_rank` | `CityRank/GetCityAQIRank`（hourly/daily，返回短期浓度与排名）、`GetCityAQCIRank`（monthly/quarterly/yearly，返回 AQCI/达标天数与排名）、`GetCityAnyRangRank`（any_range） | 默认 area_code=440000 广东21市，000001 全国（实测338城）、000002 全国168重点城市（实测小时/日排名168城）；保留平台返回顺序与 ranks 原值，不做本地重算；校验 totalCount 与 items 一致、排序键枚举；ColumnKey 只开放平台能反射的字段（StandardDaysR 因平台 ToUpper 反射缺陷未开放） |
| `query_gd_suncere_data_center_publish` | `DataCenter/GetCityPublishHourly/Daily/Monthly/Quarterly/YearlyAirQualityAsync` 与 `GetCityPublishAnyTimeRangeAirQuality` | 解析平台外层 `success` 与内层 `result.status/message/data`；内层 status=false 按 failed 返回错误信息，内层成功但 data 空记 empty；发布口径，非原始/审核观测 |

### 实机接口核对（2026-12-31，VPN 关闭）

- 区县小时：`DATDistrictHour/GetDATDistrictHourListAsync` 与 `DisplayListAsync` 可达；示例区县×3小时返回3行，所有值 -99/— 的占位行按缺测处理，未折算0。
- 城市发布：`DATCityPublishHour`、`DATCityPublishDay` 可返回广州实际发布行，字段 camelCase 变体（如 `sO2`、`pM25`、`o3_8H`、`aqir`）已映射到 `measurements` 与 `ranks`；当前部署 `DATCityPublishMonth`、`DATCityPublishYear` 在测试月份/年份返回空列表，记 empty，不用本地报表冒充发布数据。
- 官方排名：`CityRank/GetCityAQIRank` 在 `DateType=1`、`AreaCode=440000` 返回21城、`000001` 返回338城（含 `aqir` 名次）；`GetCityAnyRangRank` 在 `2026-12-01~2026-12-25` 返回21/338城与 `aqci/aqcir`；当前部署月/季/年排名接口在测试时点返回空列表，原因未确认。`NewCityRank` 为前端本地表路径，不作为智能体入口。
- DataCenter：`GetCityPublishHourlyAirQualityAsync` 与 `GetCityPublishDailyAirQualityAsync` 可达（440000 返回21城、000001 或空返回338城）；`GetCityPublishAnyTimeRangeAirQuality` 区间返回长期字段（`aqci/standardDays/aqcir`）；当前部署月/季/年接口在测试时点返回空 data，按 empty 处理。
- 离线回归新增 `backend/tests/test_guangdong_publish_rank.py`，覆盖端点编码、请求参数、时间校验、缺测不补零、发布/排名规范化、空列表与 status=false 分支，以及四个 wrapper 到传输层的契约；`test_guangdong_modes.py` 增加扩展工具在模式/固定流程/扩展包开关中的可见性守卫。
- 2026-12-31 参考数据修复：实机确认平台基础接口 `/api/airprovinceproduct/AirCityProductBase/GetBSDRegionAsync`、`GetAllEnabledBSDStationAsync`、`GetBSDCityAsync` 在当前 Token 下可达；从 `GetBSDRegionAsync` 取得广东省 142 条区县级（level=3、9位代码）记录并写入 `backend/config/geo_mappings.json` 的 `districts` 映射。实机验证 `白云区`→`440100001`、`广州`→11个区县、`广东`→142个区县；区县接口按名称与按城市展开可用。基础字典/站点目录仍按治理方向后续做参考表同步，不在问答时逐次调用。
- 2026-12-31 Token 失败处理：`gd_suncere_api_client.get_token` 现在拒绝非 ASCII、含空白或不可打印字符的 `result`（平台凭据错误时返回“账号或密码错误！”等文案），不缓存伪 token，并在最终异常中保留上游文案；ASCII token 正常缓存。已补回归 `test_get_token_rejects_error_text_and_does_not_cache`。
- 2026-12-31 空接口标注：城市发布月/年、CityRank 月/季/年、DataCenter 发布月/季/年当前部署实测返回空，已在对应工具 schema 描述、空结果 summary 与 `metadata.availability_note` 中标明“当前部署实测返回空（原因未确认），请勿反复重试”，避免模型误以为参数错误而反复换参探测；小时/日（及 CityRank/DataCenter 任意时段）仍为可用优先入口。
- 2026-12-31 schema 清理：按[查询类工具开发规范](../../../backend/docs/query-tool-development.md)前端页面参数边界，移除数据工具 schema 中的 `skip_count`、`max_result_count`、`response_format`、排名 `keywords`、报表 `plan_type`/`revise_type`/旧兼容时段对象与固定 `area_type`；五个常规观测工具与区县小时/日 wrapper 统一强制 structured 输出，区县与城市发布 Paged 接口改为内部固定页长自动翻页、校验 totalCount/页间一致性与完整覆盖（超 20000 行上限明确失败提示缩小范围）。
- 2026-12-31 基础参考数据本地建设：新增 `data-ops/sync/reference_datasets.yaml`、`reference_schema.sql`、`sync_reference_data.py` 与 `semantic/reference_registry.yaml`、`validate_reference_registry.py`，覆盖 `ref_gd_region`（170条广东区域节点，含142区县与片区虚拟区域）、`ref_gd_city`（141条去重后广东行政区划字典）、`ref_gd_station`（621条广东平台站点，含启停与类型原值）三张受控同步表。本地实机 dry-run 已通过（原始行 173/3598/627 → 归一化 170/141/621）；真实数据库建表写入、首轮全量同步与定时任务待远端真实环境执行。语义注册已校验通过并记录编码口径限制（平台9位区县码≠行政6位码、片区非行政区、站点城市字段来源语义、含停用站点等）。


### 发布与官方排名完整性复核

- 城市发布按对象编码和业务周期去重并核对覆盖。小时须整点，日/月/季/年按自然周期，任意区间核对两端。时间越界或无法识别请求对象时失败且不登记该批数据。CityRank 任意区间核对 TimeFmt。DataCenter 的 AirQualityLongTerm 没有此字段，按请求起止日期注明口径，不把缺少回显判为缺页。
- 模型侧不再暴露分页参数；内部翻页由适配层固定页长取全量并核对 totalCount 与页间一致性。分页提前为空、总数前后不一致或超过 20000 行安全上限时任务失败，不误报 empty/success。完整取回后仅展示前 24 行不算缺页。
- 广东省 CityRank、DataCenter 使用独立 21 市编码集合。关键词筛选、缺员、重复、无独立名单的区域（含全国）不声明完整排名。官方排名核对所选列对应的正整数名次，短期默认 AQIR，长期默认 AQCIR。只使用平台原名次，不按列表顺序补排。确认缺员、重复、筛选或所排名指标无效时，排名工具在预览和保存数据中隐藏 ranks。无独立名单时保留有效平台名次，roster_check 为 unknown，完整性为 null。
- 复验应同时检查 status、summary、metadata.quality、保存数据和模型实际收到的内容。离线用例见 test_guangdong_publish_rank.py 和 test_guangdong_reference_sync.py。真实接口与数据库事务仍须在授权环境核实。

## 第六阶段站点统计、排名与站房告警（2026-12-31）

新增三类运维/考核补充工具，归入默认不装载、监测分析入口默认启用的 `guangdong_monitoring_extras`，并加入运维问数主模式（`gd_query`）、通用监测问数主模式（`query`）、专家分析（`expert`）与监测固定问数叶子流程（`query_monitoring`、`query_monitoring_station`、`query_monitoring_city`）白名单；助手综合入口与运维管理入口按需开启 `guangdong_monitoring_extras` 插件即可调用（监测分析入口默认开启）。它们与常规观测、正式报表、官方城市排名分开使用：常规观测和正式报表回答“浓度/评价/达标”，本组工具回答“站点传输/有效率、接收率、实时状态位、平台内相对排序、超标天和站房告警”。运维风险分析的 `gd_ops_data_*` 叶子节点仍只面向本地运维宽表/台账域，不混入本组平台监测接口工具。

| 工具 | 接口与返回口径 | 边界与校验 |
|---|---|---|
| `query_station_data_statistics` | `StationDataStatisticQueryService` 的传输率、有效率、接收率、实时状态接口。传输/有效率返回站点×污染物小时百分比，接收率返回站点×污染物/总接收率日百分比；实时状态返回指定整点的站点当前值、均值与平台状态位 | 站点范围支持直接给站点名称/编码（stations），也支持只给城市（cities，名称/6位编码）、区县（districts，名称/9位编码）或站点类型（station_type），由本地站点目录自动解析；不暴露分页/显示格式。比率接口内部固定页长自动翻页，并把平台附带、不计入 totalCount 的“站点平均值”行单独放入 `metadata.platform_average`；平台为每个请求编码返回占位行，缺少站点编码/名称的行剔除且不按 0 处理。`rank=99999` 置空，`NaN`/“—"/-99 均保留 null 并计数。接收率接口平台忽略 SandType 并固定不扣沙，工具不暴露扣沙开关。实时接口同市请求会附加“全市”行，但其当前值取首条站点记录、均值范围不明确，工具剔除该行并声明，不将其作为城市汇总。平台 `*_State` 是 IAQI/浓度阈值状态位而非数据有效性或超标结论 |
| `query_station_ranking_statistics` | `GetStationOverDayStatisticsAsync`（平台仅实现 PM2_5/O3_8h 超标天）、`GetStationO3RankStatisticsAsync`、`GetStationRankStatisticsAsync`、`GetDistrictRankStatisticsAsync`、`GetCityRankStatisticsAsync`。按请求站点/区县/城市与日期范围（平台 TimeType=AnyRange）统计 | 站点类统计支持站点名称/编码或城市/区县/站点类型经本地目录解析；district_rank 支持区县名称/编码或给城市展开下辖区县；city_rank 支持城市名称/编码与 广东/全省。**排名只在本次请求对象集合内计算，不是全省/全市官方排名**；服务源码对输入编码集合内部两两比较。排名各指标与同比组分别排序后按行号拼回同一 DTO 行，不能把同一行的各指标当成同一对象；工具按 metric/comparison 拆成独立记录，臭氧排名按 `ranking_type` 拆为 O3 值与超标天两组。`same_compare` 是当前值/去年同期×100，不是变化率。当前部署区县排名接口未回显区县名称/编码：单区县按唯一请求对象编码归属；多区县存在数值但无对象名称时直接 failed，不臆测归属。超标天接口使用平台固定不扣沙 |
| `query_station_alarm_logs` | `StationIntegrateAppService.GetAlarmLogListAsync`（区间告警日志）与 `GetSummaryAlarmInfo`（平台当日智能站点告警态势） | 日志必须提供时段且单次不超过31天，支持站点、城市、区县、站点类型与处理状态（未处理/已处理/已消缺）过滤；只给城市/区县/站点类型时由本地站点目录解析为站点编码；全部省略时平台按智能站点列表过滤，不是全省全部站点，结果可能包含资源监视、运行状况、安全监控等站房事件。`summary` 固定当日、智能站点范围且不接受筛选。`GetAlarmLogsAsync` 无 stationCode 时返回500且按站点调用实测为空结构，不作为工具入口 |

### 地理编码与站点目录解析（2026-12-31 补充）

- 新工具全部复用 `GeoMappingResolver`：城市名称/6位编码、区县名称/9位编码、站点名称/编码与站点类型均按仓库 `backend/config/geo_mappings.json` 和 `backend/config/station_district_results_with_type_id.json` 目录解析，不依赖当前工作目录。此前四类扩展也已核对：区县小时支持区县名/9位编码及按城市展开；城市发布支持城市名/6位编码与广东全省别名；官方城市排名与 DataCenter 发布使用区域代码及广东/全国/168城市别名，不涉及站点名录。
- 站点统计、站点排名与告警日志的站点集合语义：`stations` 显式点名，可与 `cities`/`districts`/`station_type` 合并去重；省略 `stations` 时按城市/区县/站点类型过滤本地目录得到站点编码。城市与区县按 AND 收窄，站点类型叠加过滤。单次解析站点数上限 200；超过时要求缩小范围或指定站点类型/名单。
- 城市过滤在目录 `城市名称` 遇到错配时优先用6位行政区划代码前4位判定所属市，避免跨市误纳入；区县属性缺失或站点类型为空的目录记录不会被城市/区县/类型过滤误命中，可改用显式站点名称/编码补充。未匹配的城市/区县会保留在 `metadata.station_scope_resolution.unmatched_*` 并使结果标为 `partial`（全部未匹配则 `failed`，不查询）。
- 实机验收（2026-12-31，VPN 关闭）：`transfer_rate` 按 `cities=["广州"] + station_type="国控"` 解析 20 站并返回有效百分比；`effective_rate` 按 `cities=["广州"] + districts=["白云区"] + station_type="国控"` 解析 3 站（麓湖、白云嘉禾、白云竹料）；`receive_rate` 仅按 `districts=["白云区"]` 解析 9 站；`station_over_day` 同样按城市+区县+类型解析 3 站并成功；`query_station_alarm_logs` 按广州+国控解析 20 站查询 0 条；`district_rank` 按区县名 `白云区` 解析并返回单区县 16 条记录（多区县仍受平台不回显名称限制）。

### 实机接口核对（2026-12-31，VPN 关闭）

- 传输率/有效率/接收率：`GetStationTransferRateQueryDataPage`、`GetStationEffectiveRateQueryDataPage`、`GetStationReceiveRateQueryDataPage` 对 `1001A`、`1002A` 在 `2026-12-25` 返回真实百分比（传输率均100；有效率如91.67/95.83；接收率返回字符串百分比且 `1002A` 的 CO 为 null）。三个接口都在 `totalCount` 之外附加一条 `uniqueCode=站点平均值` 行；分页时每页都会附加，工具已分离。`2026-12-31` 当日测试传输率为0（真实零），保留为0。
- 实时状态：`GetStationRealTimeDataStatisticsAsync` 在 `2026-12-25 10:00` 返回两站当前值、均值和 `*_State`（如 PM2.5=4/6，状态 true）；同市两站请求额外返回一行 `stationName=全市`，源码中该行当前值取 `data.FirstOrDefault` 未按站过滤，工具不把它当城市汇总。`2026-12-31 10:00` 两站均为“—”、状态 false，工具保留 null 并提示全部无有效值，不能当作0。
- 排名/超标天：`GetStationOverDayStatisticsAsync`（`PollutantCode=PM2_5`）、`GetStationO3RankStatisticsAsync`、`GetStationRankStatisticsAsync`、`GetCityRankStatisticsAsync` 对示例站点/城市返回真实数值与名次，数值为字符串，缺失为“—”；指标各自排序后用同一行号组装 DTO（实机两站 PM2.5 第1为广雅中学而 PM10 行内站点为市五中），工具已拆行避免误读。`GetDistrictRankStatisticsAsync` 可返回数值与名次，但当前部署区县名称/城市名称字段均为 null；单区县工具以请求编码归属，多区县因无法归属按 failed 返回。
- 排名范围：源码 `GetStationRankStatisticsAsync`/`GetDistrictRankStatisticsAsync`/`GetCityRankStatisticsAsync` 仅对输入编码列表计算名次，没有全省/全市榜单枚举；因此接口名次仅适合所请求对象内部的相对比较，不能替代 `query_gd_suncere_city_rank` 官方城市排名或正式报表排名。
- 站房告警：`GetAlarmLogListAsync` 在 `2026-12-31` 全范围（智能站点）返回 231 条（资源监视/安全监控等，含 `9175A` 等站）；`9175A` 当日 69 条；`1001A` 12 月为空列表（empty）。`GetSummaryAlarmInfo` 当日返回 203 条 `AlarmNotice`、5 类 `AlarmStatistics`（仪器状态30、动力环境30、水浸0、火警0、采样0）与站点状态（在线7、离线0、一般0、严重3）。`GetStationTransferRateQueryDataPage` 等统计接口之外的 `GetCityTownStationNetworkingListAsync/PagedListAsync` 对所有测试站点类型（1/2/5/7/9/13/15）返回 `totalCount=0, onlineCount=0, offlineCount=0, rate="NaN"`，当前部署无可用联网统计，不开放工具入口，避免误导。
- 离线回归新增 `backend/tests/test_guangdong_station_statistics.py`（11 项），覆盖端点白名单、分页平均值分离、NaN/—/-99/0、占位行剔除、实时“全市”行剔除、排名独立分组、区县身份缺失失败/单对象归属、臭氧排序说明、告警日志/态势与31天上限、外部化保存和 schema 无分页/展示参数；`test_guangdong_modes.py` 增加 gd_query/query 白名单、监测助手扩展包开关及综合入口默认不装载的可见性守卫。



### 校验范围复审（新平台 321f91407）

| 源码定位 | 正常行为与工具决定 |
|---|---|
| DATDistrictHourAppService.cs 137 行起 | 区县小时可能补齐占位行。分开记录应有时点、实际记录和有效浓度。单项缺测仍给出质量提示，不能当零；整批无可用浓度、失败分段、确认缺时点仍降级。 |
| CityRankAppService.cs 135–172、205–265 行 | 短期保留上游名次，返回总数反映当前集合。任意时段逐项按更优值数量加一，必须同时检查所排名的数值有效，避免空值排第一。全国城市数不硬编码为固定参评名单。 |
| DataCenterAppService.cs 39–45 行及 AirQualityLongTerm.cs | 请求传起止日期，响应仅有 Time；TimeFmt 位于排名子类。区间依据写入 period_evidence。 |
| ReportHelper.cs 554–561、1232、1318 行起 | 正式报表保留名单及资格复核，分母为零不生成改善率。某一变化值不可用不影响其他已复核的名次。 |
| StationDataStatisticQueryService.cs 624–653、979–1092、1333 行起 | 服务端按站点取整点并回显请求时间，逐编码生成统计后按指标独立排序。站名相同不直接判重复。缺测无名次，状态位不能单独解释为超标。 |
| StationIntegrateAppService.cs 113–144 行 | 站点、时间、处理状态由服务端过滤。保留参数映射测试，不新增一轮同条件过滤。 |
| sync_reference_data.py | 参考表写入有持久影响。保留主键、防旧版本覆盖、三表事务和备份，历史样本数量仅作基线，不能证明名单完整。 |

## 监测问数评测

[广东监测问数评测方法](monitoring-query-evaluation.md)区分工具反馈、最终回答与真实入口业务验收，包含冻结案例、离线复跑和版本比较方法。
