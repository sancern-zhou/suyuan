# 广东平台接口接入一致性核查说明

> 2026-12-31 补充：原盘点中缺失的四类能力已按独立业务契约接入——区县小时（`query_gd_suncere_district_hour`）、城市发布数据（`query_gd_suncere_city_publish`）、官方城市排名（`query_gd_suncere_city_rank`，平台 `CityRank`）与数据中心发布数据（`query_gd_suncere_data_center_publish`）；实现边界、真实接口探测结果与验收见[第五阶段补充能力](guangdong-query-contract.md#第五阶段补充能力2026-12-31)。原审计正文保留作为整改前基线。
>
> 2026-12-31 后续：实机确认基础数据路由 `AirCityProductBase/GetBSDRegionAsync`、`GetAllEnabledBSDStationAsync`、`GetBSDCityAsync` 在当前外部 Token 下可达；已用 `GetBSDRegionAsync` 权威数据补齐 `geo_mappings.json` 的 142 条广东省区县映射（按名称/按城市展开恢复）。Token 伪文案缓存风险已在 `gd_suncere_api_client.get_token` 修复。基础字典/站点目录的受控同步表和语义注册仍待建设。

> 2026-12-31 进度：五个非 Display 入口已按显式选择接入，默认入口保留。离线验收与真实环境待核项见[第二阶段方案](guangdong-query-contract.md#第二阶段实施与验收2026-12-31)。

> **源码复核与实施方案（2026-12-30）**　原文保留整改前现场。开发与验收以[广东平台查询工具开发与验收方案](guangdong-query-contract.md)为准。平台基线 develop-v5.4.0.0 @ 321f91407，智能体审计基线 b6067af06。以下区分已查明的源码行为与待联调事项。
>
> 1. 提升至 P0 的还包括口径虚标、缺对象却声称全域、分段失败被吞、展示数值带质量标记、报表投影丢失小数精度。平台底层异常也可能被转为空集，不能据空行判断现场无污染或无权访问。
> 2. 修正第三节 P1-3。国标参数选择物理表，大湾区按 2026 切换不能证明所有业务均按此切换。同比两期共用 NsType。常规城市日服务按 2021 切规划期，不能把传入 PlanType 当成选表证据。
> 3. 补充第二节。报表 DataSource=99 映射为审核加 AppMixedSrc，和 7/8 的缺记录补位不同。城市日也有发布 14 专用路径。报表底层日查询补齐、报表汇总补齐和镇街分支需分别判断。
> 4. 修正第五节。先修正当前 Display 和 Filter 的取数契约，再按授权、标记、修约、扣沙及同条件数值比对评估非 Display。历史国标、权限、可用数据源和上线状态仍须实证。全空不等于已确认补齐，样例不能替代真实回放。

- 核查日期：2026-12-30
- 平台仓库：`D:\guang-dong-suncere-air-product-integration-province-xc-20230085`，核查分支 `develop-v5.4.0.0`
  - `master` 停在 2024-10-30，且没有智能体现网使用的 `ReportDataQuery/*FilterAsync` 路由；v5.4 分支才与智能体当前调用一致，因此以 v5.4 为准。
- 智能体仓库：`D:\溯源-guangdong`，分支 `project/guangdong`
- 核查范围：当前智能体已经接入并在插件/工具中使用或保留的 8 个平台接口（1 个 Token 接口 + 5 个监测数据展示查询 + 2 个报表 Filter 查询）。
- 核查方法：平台 v5.4 源码 DTO/服务实现与智能体客户端/工具/标准器逐项对照，并在本地用平台 DTO 形状的样例调用 `data_standardizer` 验证实际输出。
- 限制：本机无法访问平台现网 `113.108.142.147:20161`，本次未做线上请求/响应回放，结论基于源码静态核对与本地处理实测。

## 一、总体结论

1. **协议层基本一致**：路由、HTTP 方法、核心请求字段名与平台 DTO 能对上；`dataType/dataSource`、`planType`、`nsType`、`calAreaType`、`sandType`、`AreaType`、`TimeType` 的枚举数值也与平台定义一致。
2. **但“已接入”不等于“完整且准确”**：存在 3 类 P0 级问题会产生错误数据，分别是缺测/补齐行被写成 0、`NO2` 被错误归入 `components`、站点日站点名称被清空。
3. **请求参数存在“声明了但未生效”的情况**：城市日丢弃 `ns_type/cal_area_type/skip/max`；多个接口的 `skipCount/maxResultCount` 平台实际忽略，但工具仍会提示“达到上限、可翻页”；区县报表和遗留旧标准工具对分页响应结构作了错误假设。
4. **口径定义存在不一致**：新旧国标分界（平台 2026-01-01 vs 智能体 2025-01-01）、默认 `ns_type`、`PlanType` 历史分段、`SandType` 第 2 个取值与 `SubstitutionType`、`DataType` 可取值范围，都存在未覆盖或互相矛盾。
5. **能力覆盖不完整**：平台提供的能力智能体只用了很小一部分，且部分工具 schema 比平台 DTO 窄（缺参数、缺枚举值、缺显式 `data_type` 等），详见第二节与第三节。

---

## 二、在用接口逐项核对矩阵

| 平台接口 | 平台侧能力要点 | 智能体现状 | 核对结论 |
|---|---|---|---|
| `AirCityBaseCommon/GetExternalApiToken` | 校验配置密码 `ExternalApi:ExternalPwd`，代理外部鉴权服务返回 token；失败时以字符串返回提示 | 先用 GET query，失败再 POST form；解析 `success/result`；按 30 分钟缓存 | 基本一致；错误返回为字符串而非异常，存在被当 token 缓存的潜在风险 |
| `DATCityHour/GetDATCityHourDisplayListAsync` | `codes/timePoint/dataType/nsType/calAreaType`；缺测小时**自动补齐**；`dataType=14` 走发布数据分支；按角色过滤城市；返回完整的展示 DTO（含气象/IAQI/AQI/Mark） | 以 `dataType` 根据结束时间自动选 0/1；未暴露 `data_type`、`calAreaType`；发送的 `skipCount/maxResultCount` 平台 DTO 无此字段被忽略；`include_weather` 删除列表与实际字段名不匹配 | 协议一致，**请求能力不完整、返回清洗错误、分页无效** |
| `DATCityDay/GetDATCityDayDisplayListAsync` | `codes/timePoint/dataType/nsType/calAreaType/planType/sandType`（0/1/2）、`substitutionType`；`IsFillData` 默认 `true`；缺测日**自动补齐** | 工具 schema 声明 `ns_type/cal_area_type/skip_count/max_result_count`，调用时只传 `data_type/sand_type`，其余 4 个被丢弃；metadata 仍记录请求的 `ns_type/cal_area_type` | **参数无效且 metadata 误导** |
| `DATStationHour/GetDATStationHourDisplayListAsync` | `codes/timePoint/dataType/nsType/isFillData/IsCalcCountryAvg/CODecimalDigits/IsMark`；按角色过滤站点；返回站点扩展字段、气象字段 | 传 `codes/timePoint/dataType/nsType` 与无效 `skip/max`；未暴露 `isFillData/CODecimalDigits/IsCalcCountryAvg`；返回后处理存在 NO2/0 值/O3_8h 伪字段 | 请求核心字段一致，**能力覆盖不全、返回清洗错误** |
| `DATStationDay/GetDATStationDayDisplayListAsync` | `codes/timePoint/dataType/nsType/sandType`（0/1/2）、`substitutionType/CODecimalDigits/AppMixedSrc/IsFillData/IsMark`；`SubstitutionType` 为必填枚举（默认 0 不替代） | 传 `codes/timePoint/dataType/nsType/sandType/planType`；`planType` 平台无该属性被忽略；`SubstitutionType` 未传；`sandType` 仅暴露 0/1；站点元数据回填用错字段导致名称被清空，AQI 用 0 值重算 | **请求字段部分无效、返回加工错误，影响数据正确性** |
| `DATDistrictDay/GetDATDistrictDayDisplayPagedListAsync` | `codes/timePoint/dataType/nsType/sandType/calAreaType/CalcDistrictDataType/SubstitutionType/AppMixedSrc/IsFillData` + 分页；按角色过滤区县；`IsFillData` 默认 `true`；按区县统计类型取数 | 请求参数与分页基本匹配；未暴露 `CalcDistrictDataType/SubstitutionType/IsFillData`；返回记录 `NO2` 被放进 `components`，`DataType` 被丢弃；补齐空行计入 `totalCount` | 协议一致，**返回字段映射不一致** |
| `ReportDataQuery/GetReportForRangeListFilterAsync` | 支持 `ReportDataInput` 全字段；按 `AreaType` 支持站点/区县/城市/镇街；`PollutantCode` 非空时按**字段名精确匹配**过滤；忽略分页；内部 `IsFillData=true`；按角色过滤区域 | 城市/站点报表仅覆盖部分字段；分页 schema 无效；城市报表有 2025-01-01 自动分段，站点报表与同比工具默认 `nsType=2` 不按日期切分；`pollutant_codes` 过滤后 reporting 字段口径不一致 | **部分覆盖，标准口径存在风险** |
| `ReportDataQuery/GetReportForRangeCompareListFilterAsync` | 同上，额外使用 `ContrastTime` | 城市同比传 `contrastTime`（大小写不敏感可绑定），站点同比传 `ContrastTime`；均默认 `nsType=2`；分页无效；遗留 `query_gd_suncere_report_compare` 未传 `nsType/sandType` 等，默认与标准报表工具不同 | 协议一致，**默认口径不一致** |

---

## 三、问题详情

### P0-1 缺测值与平台补齐行被转成 0，且补齐行被当作有效记录

**平台侧证据**

- 城市小时 `GetDATCityHourListAsync`：对请求范围内每个城市、每个小时循环，缺少数据时追加 `InitDATCityHour` 补齐行；没有 `IsFillData` 开关（`DATCityHourAppService.cs:123-149`）。
- 城市日：`GetDATCityDayDto.IsFillData` 默认 `true`，缺测日期追加 `InitDATCityDay` 占位行（`DATCityDayAppService.cs:138-155`）。
- 区县日分页：`GetDATDistrictDayPagedListDto.IsFillData` 默认 `true`，缺测日期同样补齐（`DATDistrictDayAppService.cs:131-148`）。
- 站点小时/站点日：`GetDATStationBaseDto.IsFillData` 默认 `false`，不补齐；但报表服务 `GetDayDatas` 内部固定 `IsFillData = true`。
- 占位行的污染物值为 `-99` / `-99m`，展示 DTO 映射为 `—`；平台无效值常量为 `DEFAULT_STRING = "—"`、`INT = -99`、`DECIMAL = -99m`（`AirCityConst.cs:146-170`）。

**智能体侧证据**

- `data_standardizer.py` 将 `—`、`-`、`-99`、`-99.000` 等归入 `null_values`/`invalid_markers`，转换后为 `None`（`data_standardizer.py:1020-1023, 1090-1123`）。
- 四个函数又用 `safe_float(value, default=0.0)` 把 `None`/`''`/`'-'` 统一变成 `0.0`，并**无条件写回**六项污染物字段：
  - 城市日：`tool.py:1181-1217`
  - 站点日：`tool.py:1816-1846`
  - 城市小时：`tool.py:2212-2246`
  - 站点小时：`tool.py:2506-2539`
- 站点日在 `ns_type == 2` 时进一步用上述结果重算 IAQI/AQI/首要污染物（`tool.py:1848-1900`）。

**影响**

- 城市小时接口由于平台始终补齐，几乎不会返回空结果；无数据时段会返回“浓度=0”的伪有效序列，而不是 `empty`。
- 城市日无数据时，平台补齐行经标准器后仅有名称和时间，再被写回六个 0，查询状态被当成 `success`，记录数不为 0。
- 区县日不执行写回 0 的循环，但补齐行仍计入 `totalCount`/返回条数，记录中缺少污染物字段。
- 站点日重算 AQI 时把缺测当 0，会直接产生错误的 AQI、首要污染物和达标结论。

**建议**

- 保留缺测为 `None`/`null`，禁止用 `0` 兜底；如需数值转换失败，应记录无效而非 0。
- 明确占位行识别规则（全部污染物均缺失且无有效值）并将其从有效数据中排除，或显式标注 `is_filled=true`。
- 对城市小时/日、区县日调用时，先确认是否传 `isFillData=false` 更符合智能体需求（注意城市小时当前没有该开关）。
- 站点日 AQI 重算只对有效污染物进行，有缺测时按平台口径处理或不重算。

---

### P0-2 `NO2` 被映射进 `components`，导致 `measurements.NO2` 变成 0 或缺失

**平台侧证据**

- 平台城市/站点/区县展示 DTO 均正常返回 `NO2`（例如 `DATCityDayDisplayDto`、`DATStationDayDisplayDto`、`DATDistrictDayDisplayDto` 均含 `string NO2`）。

**智能体侧证据**

- `data_standardizer.py` 的 `pm_component_field_mapping` 中包含亚硝酸根相关映射，其目标值也是 `"NO2"`（约 `data_standardizer.py:655-663`）；
- `_standardize_record` 先判断 `field_name in pm_keys or field_name in pm_standard_names`，后判断常规污染物映射（`data_standardizer.py:1285-1296`）；
- 因此平台字段 `NO2` 命中组分映射的 `pm_standard_names`，被写入 `components`，而不是 `measurements`；
- 后续修约循环读取 `measurements.get("NO2")` 得到 `None`，再写入 `measurements['NO2'] = 0`（城市日/城市小时/站点小时/站点日四处的写回循环）。
- 本地用平台 DTO 样例实测：输入 `NO2=30` 时输出 `components.NO2=30`，`measurements` 中无 `NO2`；再经写回循环后 `measurements.NO2=0`。
- 区县日没有写回循环，结果直接表现为 `measurements` 缺少 `NO2`、`components` 里出现 `NO2`。

**影响**

- 所有城市/站点/区县日、小时查询返回的 `NO2` 都不在 `measurements` 约定位置；
- 下游统计、AQI 计算、排名分析读到错误的 0 或缺失值；
- 如果下游消费 `components`，会把环境 `NO2` 误当作颗粒物化学组分。

**建议**

- 移除组分映射中与常规气体 `NO2` 冲突的键/值，或调整判定顺序，常规六参数优先按 `pollutant_field_mapping`；
- 增加回归测试：`NO2` 必须在 `measurements`，`components` 不含环境 `NO2`；同时覆盖 `SO2/PM2_5/PM10/O3/O3_8H/CO`。

---

### P0-3 站点日数据因 `station_code` 缺失导致站点名称被清空、站点类型变“未知”

**平台侧证据**

- 站点展示 DTO 字段为 `Name`（站点名称）和 `Code`（站点编号，如 `1001A`），不存在 `StationCode` 字段。
- 本地站点快照中的 `唯一编码`（如 `1001A`）实际对应平台的 `StationCode`，站点接口 `Codes` 也按 `StationCode` 匹配（`DATStationHourAppService.cs:56-60`、`DATStationDayAppService.cs:296-300`）。

**智能体侧证据**

- `data_standardizer.py` 最终把 `Name` 映射为顶层 `name`（`Name: name` 的映射覆盖了早期 `Name: city`，见 `data_standardizer.py:97-100, 983-985`）；
- 平台 `Code` 字段因标识符白名单保留为 `"Code": "1001A"`，没有变成 `station_code`（实测标准器输出确认）。
- `query_station_day_data` 后处理执行：
  - `code = record.get("station_code", "")` → 空字符串（`tool.py:1795-1814`）
  - `get_station_meta("")` 无结果
  - `resolve_station_name("")` 返回 `""`
  - `record["name"] = ""`，`record["station_type"] = "未知"`
- 结果：平台返回的站点名称被覆盖为空，站点类型全部变“未知”，且站点元数据未附加。

**影响**

- 站点日工具输出站点名称丢失，用户/模型无法按站点名称核对结果；
- 站点类型信息丢失，按国控/省控分类的分析无法进行；
- 城市小时/站点小时虽然未清空名称，但同样缺少 `station_name`/`station_code` 标准字段。

**建议**

- 为站点接口（或按上下文）补充 `Code -> station_code`、`Name -> station_name` 的映射；
- 后处理读取真实来源字段（兼容 `Code`/`station_code`），找不到元数据时保留平台返回的非空站点名，禁止用空值覆盖；
- 回归测试断言站点日输出的名称、编码、城市、站点类型与本地目录/平台一致。

---

### P1-1 请求参数实际未生效，但工具 metadata/摘要仍宣称生效

#### 1. 城市日丢弃 4 个参数

- 工具 schema 暴露：`ns_type`、`cal_area_type`、`skip_count`、`max_result_count`（`tool_wrapper.py` `QueryGDSuncereCityDayTool`）。
- 调用链：`execute_query_gd_suncere_city_day` → `query_city_day_data` → `api_client.query_city_day_data` 时只传：
  `city_codes/start_date/end_date/data_type/sand_type`（`tool.py:1108-1114`），缺少 `ns_type/cal_area_type/skip_count/max_result_count`。
- metadata 仍写入请求的 `ns_type`、`cal_area_type`（`tool.py:1226-1235`），并据此标注 `HJ 633-2026` / `HJ 633-2013`。
- 结果：传入 `ns_type=1` 或 `cal_area_type=3/4/5` 时，实际仍按客户端默认 `nsType=2`、`calAreaType=0` 查询，数据与标注不一致。

#### 2. `skipCount/maxResultCount` 在多个主接口无效

- `GetDATCityHourDto`、`GetDATCityDayDto`、`GetDATStationHourDto`、`GetDATStationDayDto` 均不继承分页基类，`DisplayList` 返回全量结果，平台绑定会忽略这两个参数；
- `GetReportForRangeListFilterAsync` / `CompareListFilterAsync` 内部调用不分页的 `GetReportForRangeListAsync`，同样不处理分页（`ReportDataQueryService.cs:93-123, 701-729`）；
- 真正分页的是 `GetDATCityHourDisplayPagedListAsync`、`GetDATCityDayDisplayPagedListAsync`、`GetDATStationHourDisplayPagedListAsync`、`GetDATStationDayDisplayPagedListAsync`、`GetDATDistrictDayDisplayPagedListAsync` 以及报表服务的 `GetReportForRangePagedListAsync` / `ComparePagedListAsync`。
- 但智能体仍对无分页生效的接口做上限判断并输出“返回条数达到上限 N，可能还有记录（可用 skip_count 翻页）”类提示：
  - `tool.py:1936`（站点日）
  - `tool.py:2277`（城市小时）
  - `tool.py:3310`（站点小时）
  - `city_standard_report/tool.py:943-946`
  - `station_standard_report/tool.py:286-290`
  - `tool.py:3968`（区县报表）
- `query_city_hour_data`、`query_station_hour_real`、`query_station_day_data` 等还把 `skipCount/maxResultCount` 放进 DisplayList 请求，但平台未消费，属于静默无效参数。

#### 3. 区县报表/遗留工具对 Filter 返回结构的分页假设错误

- `query_gd_suncere_district_report` 的 `return_all` 分支按 `{items,totalCount}` 循环分页（`tool.py:3781-3854`），但 Filter 实际返回列表且忽略 `skipCount/maxResultCount`；当前因区县数量通常不足其 500 页大小，单次即结束，但语义不对；
- 单页分支对 `max_result_count=20` 的过滤同样无效，平台返回全量区县行；`_limit_hint` 仍可能报“达到上限 20”；
- 遗留 `execute_query_city_day_old_standard` 按 `result.items` / `totalCount` 解析列表响应（`tool_city_day_old_standard.py:123-137`），并对列表调用 `.get`，非空数据时存在抛错风险；
- 其底层 `GDSuncereAPIClient.query_city_day_old_standard` 请求体写入 `"codes": city_codes`（`gd_suncere_api_client.py:865-878`），而平台 `ReportDataInput` 只有 `StationCode`，城市过滤条件会被丢弃（若该遗留工具仍在启用）。

**建议**

- 城市日将 `ns_type/cal_area_type` 正确透传到客户端；若平台不支持或无需要，删除 schema 中虚假参数并修正 metadata；
- 对 DisplayList/Filter 接口删除分页参数和翻页提示，或在智能体侧实现本地分页；需要真分页时改用平台对应 Paged 接口；
- 修复区县报表对 Filter 列表响应的解析（单页/全量分开处理）；
- 核实并修复/下线遗留旧标准工具。

---

### P1-2 `include_weather` 实际无效，气象字段命名与工具描述不符

- 城市小时与站点小时的 `include_weather=False` 移除字段列表是：
  `wind_speed_10m, wind_direction_10m, temperature_2m, relative_humidity_2m, surface_pressure, wind_gusts_10m, precipitation, cloud_cover, visibility`（`tool.py:2191-2210, 2483-2503`）。
- 平台展示 DTO 返回 `WindSpeed, WindDirect, Pressure, Temperature, Humidity, RainFall, Visibility, Precipitation` 等。
- 标准器实际映射结果：
  - `Temperature/Humidity/Pressure/Visibility/Precipitation` 部分映射为小写 `temperature/humidity/pressure/visibility/precipitation`；
  - `WindSpeed/WindDirect/RainFall` 因映射表键大小写（`windSpeed/windDirect/rainFall`）与实际 PascalCase 不完全匹配，保留为顶层原键；
- 因此：
  - `include_weather=False` 只可能移除 `precipitation/visibility`，无法移除温度、湿度、气压、风速、风向、降雨等其余字段；
  - 工具 docstring 给出的字段名（`wind_speed_10m`、`temperature_2m` 等）与实际返回字段名不一致，容易误导模型引用不存在字段。

**建议**

- 统一气象字段映射与删除列表，按实际平台字段名处理；
- 若保留 `include_weather`，修正为按实际字段名过滤并从顶层/measurements 同时移除；
- 更新工具说明与字段描述，使之与平台 DTO 一致（平台字段是当前小时/日气象，不是 `_2m/_10m` 模型命名）。

---

### P1-3 新旧国标、规划期、扣沙及数据类型口径不一致

#### 1. 新旧国标分界

- 平台枚举：`NsOne = 国标一，2012~2025`，`NsTwo = 国标二，2026~2030`（`CommonEnum.cs:260-266`）。
- 平台大湾区接口以 `2026-01-01` 切换 `NsTwo`（`GBAReportService.cs:63-67`）。
- 智能体 `query_city_standard_report` 以 `2025-01-01` 作为新旧国标切分点，并写入工具描述与分段逻辑（`city_standard_report/tool.py:26-27, 75-118, 1307-1310, 1345-1348`）。
- 风险：2025 年时段不传 `ns_type` 时会默认 `nsType=2`，与平台官方口径分界相差一年；跨段查询会按错误边界切分。平台后台会分别计算新旧标准表（`_ns` 后缀表），需要业务确认 2025 年报表应使用哪套标准，并统一工具默认值和说明。

#### 2. 各工具默认 `ns_type` 不统一

- `query_city_standard_report`：按 2025-01-01 自动选/拆；
- `query_city_standard_yoy_report`：默认 `ns_type=2`；
- `query_station_standard_report` / `query_station_standard_yoy_report`：默认 `ns_type=2`，不按日期切换（`station_standard_report/tool.py:173-176, 187-236`）；
- 查询 2025 年及以前数据时，站点/同比工具不传 `ns_type` 容易查到空结果或新标准结果，与城市标准报表行为不一致。

#### 3. `PlanType` 历史分段不一致

- 城市/站点日数据客户端会按 2021-01-01 自动拆 `planType=135`（十三五）与 `planType=0`（十四五/十五五）（`gd_suncere_api_client.py:720-769`）；
- 报表工具默认 `plan_type=0`，没有对 2021 年前历史数据自动补 `135`；报表服务按 `PlanType` 映射到 `dat_city_day` / `dat_city_day135` 表，查询 2020 年及以前数据时若未显式传 `plan_type=135` 可能查空。
- 站点日报工具会发送 `planType`，但平台 `GetDATStationBaseDto` 无该属性，实际被忽略（仅日期分段无副作用，但字段无效）。

#### 4. 扣沙类型与替代类型

- 平台：`SandType` 有 `0=不扣沙/不替代`、`1=扣沙不替代`、`2=扣沙替代`；另有独立的 `SubstitutionBackEnum`（不替代/替代）（`CommonEnum.cs:71-92, 268-274`）。
- 智能体各展示工具 schema：
  - `sand_type` 仅允许 `[0,1]`，描述“0不扣沙，1扣沙”，没有 `2=扣沙替代`；
  - 没有暴露 `SubstitutionType`（平台 `GetDATStationDayDto` / `GetDATDistrictDayDto` 均含该字段；站点日 DTO 标为 `[Required]`，默认枚举 0）；
  - `sand_type=1` 在平台语义是“扣沙不替代”，工具描述仅写“扣沙”，容易被理解为包含替代。
- 兼容遗留工具 `query_gd_suncere_report_compare` 未传 `sandType`，平台默认 `0`（不扣沙），而 `query_city_standard_report` / `query_station_standard_report` 默认 `sand_type=1`（扣沙不替代）；同类问题不同工具扣沙口径不同。

#### 5. `DataType` 能力仅覆盖 0–3

- 平台 `AirDetailVerityState` 还支持 `7=混合实况`、`8=混合标况`、`14=发布`、`15=替代回算`（`CommonEnum.cs:46-69`）。
- 城市小时/日 `DisplayList` 在 `dataType=14` 时会走发布数据分支（`DATCityHourAppService.cs:52-55`, `DATCityDayAppService.cs:55-58`），返回发布口径数据。
- 智能体大部分工具 schema 的 `data_type` 只允许 `0~3`，`query_gd_suncere_city_hour` 甚至没有显式 `data_type` 参数（仅根据结束时间自动选择 0/1），无法表达标况、混合、发布、替代回算口径。

**建议**

- 与平台确认 2025 年新国标适用范围后统一边界和默认值；
- 统一所有报表工具的 `ns_type` 默认策略（建议显式传参优先，不传按平台规则自动或报错提示）；
- 报表工具补充 `PlanType` 说明并在历史年份自动/显式处理 `135`；
- 补全或明确说明 `sand_type` 与 `substitution_type` 的关系，统一各工具默认值；
- 评估是否需要开放 `dataType=14` 发布数据读取能力。

---

### P2-1 标准器字段映射与平台 DTO 不一致（非 0/NO2 类）

本地实测平台 DTO 样例后的额外发现：

1. **`Name`/`Code` 语义**：平台城市/站点展示 DTO 的 `Name` 被映射为顶层 `name`，城市查询没有 `city` 字段，站点查询没有 `station_name`/`station_code`；`Code` 保留为 `Code`。下游按统一 UDF 字段（`city`、`station_name`、`station_code`）读取会拿不到。
2. **`DataType` 被丢弃**：`data_standardizer.py` 的 `vocs_metadata_fields` 包含 `DataType`，但在标准器映射表中没有 DTO 风格大写 `DataType`，进入该分支后被 `continue` 跳过；输出记录缺少 `data_type`。当工具按“近三天原始、其余审核”自动分段合并时，单条记录无法区分实际口径。
3. **`QualityType` / 气象字段大小写映射不完整**：`QualityType` 未按 `qualityType` 映射为 `air_quality_level`；`WindSpeed/WindDirect/RainFall` 保留顶层原键，与同批次 `temperature/humidity` 等小写字段命名不一致。
4. **编号类型漂移**：`DistrictCode`、`UniqueCode` 在样例中被转成浮点数（如 `440103.0`、`1001001.0`）；虽有前导零风险，且编码应以字符串保持。
5. **小时数据凭空生成 `O3_8h`**：平台城市小时/站点小时 DTO 只有 `O3`，没有 `O3_8H`；但小时修约循环仍执行 `measurements['O3_8h'] = safe_float(None)=0`，给每条小时记录增加一个不存在的 `O3_8h=0`。

**建议**

- 用平台实际 DTO 字段做标准器映射回归测试，明确城市/站点/区县的字段映射目标；
- 标识符字段（`Code`、`UniqueCode`、`DistrictCode`、`CityCode` 等）统一保持字符串；
- 按接口粒度区分小时与日字段集合，小时数据不要写入 `O3_8h`；
- 决定是否统一原始字段名与 UDF 标准字段名，避免两套字段并存。

---

### P2-2 Filter 接口的字段过滤语义与工具说明不一致

- 平台 `GetReportForRangeListFilterAsync` 在 `PollutantCode` 非空时，只保留：
  `CityName/DistrictName/StationName/TimePoint` + **与请求字符串忽略大小写完全相等**的 DTO 字段（`ReportDataQueryService.cs:93-123`）。
- 例如传 `["PM2.5"]` 经 `_normalize_pollutant_codes` 变为 `pm2_5`，只匹配字段 `PM2_5`，不会带出 `PM2_5_Decimal`、`PM2_5_Max`、`PM2_5_SingleIndex` 等派生字段。
- `query_city_standard_report` 的描述写明“PM2.5 已按信息公开规范取 `pM2_5_Decimal` 并保留1位小数”，但一旦调用方传 `pollutant_codes=["PM2.5"]`，`_pm25_reporting_value` 找不到 `pM2_5_Decimal` 只能退回 `PM2_5`（整数修约值），与该描述不一致。
- 遗留工具污染物代码映射产生 `pM2_5_`、`pM10_` 等带尾下划线的 key（`tool.py:3486-3495, 4104-4115`），与 DTO 字段名不匹配；传 `pollutant_codes` 时 Filter 会只剩名称和时间字段，数值字段全部丢失。

**建议**

- 工具描述说明 Filter 只做“精确字段名过滤”，派生字段需显式请求；
- 若要保留 reporting 口径，过滤参数至少映射到 `PM2_5_Decimal` 或统一不向 LLM 暴露字段过滤；
- 修复遗留工具污染物映射 key。

---

### P2-3 兼容/遗留工具与现行插件清单的关系

以下工具代码仍引用平台 Filter 接口，但建议核实是否在现行插件/模式中启用：

- `query_gd_suncere_report`：`tool.py:3472-3500` 构造 payload 时未带 `nsType/sandType/ReviseType/planType`，平台默认 `nsType=2`、`sandType=0`、`ReviseType=0`、`planType=0`，与标准报表工具默认扣沙（`sand_type=1`）不一致；
- `query_gd_suncere_report_compare`：同样缺省口径参数；在 `air_monitoring` 插件中作为 deferred 工具出现（其余多为兼容保留）；
- `query_gd_suncere_city_day_old_standard`：底层请求字段 `codes` 不正确、非空结果按分页对象解析，存在查询范围错误和异常风险；
- `query_old_standard_report` / `query_new_standard_report` / `query_standard_comparison`：使用城市日数据做本地计算，同样受 P0-1 的缺测转 0 和 P0-2 的 NO2 映射问题影响。

---

### P2-4 权限静默过滤、本地配置与 Token 健壮性

1. **平台按 Token 账号权限静默过滤请求对象**
   - 城市小时/日：`input.Codes` 先与 `GetRoleEnabledRegionAsync()` 的交集过滤（`DATCityHourAppService.cs:83-87`、`DATCityDayAppService.cs:86-90`）；
   - 站点小时/日：按 `GetRoleEnabledStationAsync()` 过滤 `StationCode`（`DATStationHourAppService.cs:56-60`、`DATStationDayAppService.cs:296-302`）；
   - 区县日：按 `GetRoleEnabledDistrictAsync()` 过滤（`DATDistrictDayAppService.cs:79-85`）；
   - 报表：城市/区县按角色区域过滤（`ReportDataQueryService.cs:218-242`）。
   - 智能体只判断“解析到的本地编码是否为空”和响应是否非空，**没有校验返回 `Code` 是否覆盖请求集合**；Token 账号权限不全时，工具会返回 `success` 但缺少对象，无法被模型发现。

2. **区县名称映射配置缺失风险**
   - `GeoMappingResolver` 加载 `geo_mappings.json` 的 `districts` 字段（`tool.py:274-328`）；
   - 当前工作树 `backend/config/geo_mappings.json` 的 `districts` 为空（0 条）；
   - 结果是只有直接传 9 位区县编码能通过 `resolve_district_codes_with_unmatched`；按区县名称、按城市展开（`resolve_district_codes_by_city_with_unmatched`）均会未匹配；
   - 且 `_get_geo_mappings_path` 从文件向上查找时先命中 `backend/config/geo_mappings.json`，若只在仓库根 `config/` 维护版本，可能不会优先读取（需确认部署机实际文件）。

3. **站点目录依赖本地快照**
   - 智能体使用 `station_district_results_with_type_id.json` / 本地站点元数据；平台已有 `GetAllEnabledBSDStationAsync`、`GetBSDStationListAsync`、`GetBSDStationByCodeAsync` 等基础接口，但未接入（见接口盘点）；
   - 平台站点启停、编码、类型变更不会自动同步到本地快照，可能导致站点解析失败或类型口径漂移。

4. **Token 错误处理**
   - 平台 `GetExternalApiToken` 在密码不匹配/异常时返回错误文案字符串而不是抛异常（`AirCityBaseCommonService.cs:230-262`）；
   - 智能体 `get_token` 只检查 `success` 和 `result` 非空并缓存 30 分钟；若外层包装 `success=true` 且 `result` 为“账号或密码错误！”，会把错误文本当 token 缓存，导致后续请求持续 401/编码异常。
   - 另外接口参数 `UserName/Pwd` 在平台按配置 `ExternalApi:ExternalPwd` 校验后转发外部鉴权，需确保部署配置和智能体环境变量同步维护。

---

## 四、需要核查确认的问题清单

1. **新旧国标边界**：业务上 2025-01-01 还是 2026-01-01 启用新国标？平台枚举和 `GBAReportService` 指向 2026-01-01，智能体工具描述和分段逻辑使用 2025-01-01，需要平台/业务确认并统一。
2. **2025 年报表口径**：2025 年按旧国标还是新国标？若 2025 年跨新旧标准，是需要按自然年切换还是按工具当前分段？
3. **`DataType` 是否需要扩展**：是否需要接入 `7/8`（混合）、`14`（发布）、`15`（替代回算）数据？特别是 `dataType=14` 的发布数据查询能力当前完全不可用。
4. **扣沙/替代口径**：是否需要开放 `SandType=2`（扣沙替代）与 `SubstitutionType`？当前工具只暴露 0/1，且旧对比工具默认 0 与标准报表默认 1 不一致。
5. **分页需求**：智能体是否需要真正的 `skip_count/max_result_count` 分页？若需要，应切换平台 Paged 接口；若不需要，应从 schema/摘要移除无效参数和翻页提示。
6. **权限返回校验**：当前外部 Token 账号在平台是否拥有全省/全部站点/全部区县权限？若否，需要接受部分返回并显式披露，或改为权限校验报 failed/partial。
7. **区县映射配置**：部署机 `geo_mappings.json` 是否包含 `districts` 映射？当前工作树为空，需确认部署文件及加载优先级（`backend/config` vs 仓库根 `config`）。
8. **遗留工具处置**：`query_gd_suncere_report`、`query_gd_suncere_report_compare`、`query_gd_suncere_city_day_old_standard`、`query_new_standard_report`、`query_old_standard_report`、`query_standard_comparison` 是否仍在现行模式/插件启用？建议仅保留标准报表工具并修复/下线遗留路径。

---

## 五、建议修复顺序

1. **P0 数据正确性**
   - 标准器保留缺测为 `None`，禁止写 0；
   - 识别/排除平台补齐占位行；
   - 修复 `NO2` 组分映射冲突；
   - 修复站点日 `station_code` 映射与站点名覆盖；
   - 删除小时数据的 `O3_8h=0` 伪字段。
2. **P1 请求透传与口径统一**
   - 修复 `query_gd_suncere_city_day` 的 `ns_type/cal_area_type` 透传（以及分页参数处理）；
   - 对所有无分页接口移除/纠正分页与上限提示；
   - 统一 `ns_type` 边界、默认值、`PlanType` 历史分段、`SandType/SubstitutionType` 说明；
   - 修复 `include_weather` 字段列表与气象字段命名。
3. **P2 字段规范与健壮性**
   - 补齐/统一 UDF 标准字段（`city/station_name/station_code/data_type` 等）；
   - 修复 Filter 字段过滤和 reporting 字段的差异说明；
   - 增加返回 `Code` 集合与请求集合的覆盖校验；
   - 校验 Token 返回值格式，非预期格式不缓存；
   - 确认并补齐区县 `districts` 映射配置。
4. **回归与联调**
   - 增加“平台 DTO 样例 → standardizer/工具输出”的契约测试：断言缺测不为 0、`NO2` 在 `measurements`、站点名保留、`DataType` 保留、小时数据无 `O3_8h`；
   - 增加请求 payload 捕获测试，断言参数透传与平台 DTO 匹配；
   - 待内网可达时，用平台真实接口对 2~3 个城市/站点/区县（含缺测日、2024/2025 跨年、跨 2021 年）做一次真实回放并比对上述结论。

---

## 六、本地验证样例摘要

使用 `D:\conda\envs\backend_py311\python.exe` 在 `D:\溯源-guangdong\backend` 运行 `get_data_standardizer().standardize()`，输入为按平台 DTO 字段构造的样例（含 `NO2="30"`、`PM2_5`、`O3_8H`/`O3`、`DataType`、`Name`、`Code`、`CityName` 等）：

- `NO2` 输出到 `components`，`measurements` 无 `NO2`；
- 城市记录输出 `name`（城市名），没有 `city`；
- 站点记录输出 `name` + `Code`，没有 `station_name`/`station_code`；
- `DataType` 字段未出现在输出中；
- `DistrictCode`、`UniqueCode` 出现 `float` 形式；
- `Temperature` 等部分气象字段变成小写 measurement，`WindSpeed`/`WindDirect`/`RainFall` 保留顶层原键；
- 缺测值（`—`/`-`/`-99`）经标准化变为 `None` 后，后续 `safe_float` 会写回 `0`。

以上样例与平台 v5.4 DTO 字段一致，可作为后续回归测试的基线输入。

## 第三阶段正式报表

[源码依据与真实数据对照步骤](guangdong-report-acceptance.md)涵盖单期及比较排名、改善率、有效天数与独立名单核验。默认视图仅展示复核通过的名次。实数和会话尚待验收。
