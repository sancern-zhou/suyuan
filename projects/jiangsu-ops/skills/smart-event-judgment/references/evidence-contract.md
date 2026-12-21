# 智能事件证据包契约

证据仅限任务上下文给出的证据包。任务上下文没有 `evidence_entry_path`、或该文件不存在时，按 [旧版证据契约](projects/jiangsu-ops/skills/smart-event-judgment/references/legacy-evidence-contract.md) 从 `index.json` 读起；旧证据格式不表示旧提交部署。

## 阅读顺序

1. 先读 `evidence_entry_path` 指向的证据导读（证据包目录下的 `digest-00-index.txt`，2000 字符以内）：事件上下文与时间窗、「在场与工单对齐」（代码给出的六小时窗口、记录相对线索时刻、同站工单及先后）、来源与摘要文件表（状态、记录数、原因、摘要页）及缺口。多线索窗口的具体判定以技能正文“在场与工单”为准。
2. 按来源表只读与本次类型相关的摘要分片（均为 `.txt`，每页不超过 6000 字符）：本站小时监测、区域对比与逐小时对齐、仪器状态量程与异常点、数采诊断告警、站房设备告警、城市气象、动环历史、合规工单、质控记录、门禁、视频线索。过长的来源拆成 `-a`、`-b` 等续页，每页开头的“原始数据”行标明原文路径；采集口径说明单独一页（含未采集来源的判定条件），需要知道某来源为何被跳过时再读。摘要里的表：`—` 表示空值或未提供；每行取值都相同的列不占表宽，折成表前的一句说明（如“站码=3103A（各行相同）”）；本站气象与污染物在同一张小时表里。
3. 摘要页和本轮简报（`round_brief_path`）每页一次读完：正文在读取结果的 `data.content` 里是完整的。结果里“因上下文预算仅展示前 N 行、请续读”的提示对它们不适用，不要按提示重复读取同一页。
4. 摘要不够时再读原始来源。`index.json` 与 `sources/<name>.json` 是 JSON，用 `execute_python` 解析（路径以仓库根为基准）；导读缺失的旧包是单行 JSON，`read_file` 只返回预览。
5. `evidence_package_path`/`persisted_path` 指向 `index.json`，用于核对事件编号与站点。不要一次读取全部来源，也不要把单个来源的部分内容当成整包。

摘要是原始来源的可读视图，不是新的证据：两者不一致时以 `index.json` 与来源文件为准。证据包里没有的数据记为缺口，不另行取数。

## 时间窗与版本边界

在场规则由代码按线索时刻提供；六小时窗口只用于判断相关在场线索，不等于异常影响时段。区域比较的前后各三小时窗口、事件自然日和各来源实际查询范围各有用途，不得互相替代，也不把未来尚未发生时段说成已查无记录。新旧提交协议按任务部署版本选择；旧版证据包读取兼容独立保留，不由证据格式推断提交工具或部署身份。

## 字段

- 站房告警按 `time_windows.station_alarm` 的滚动 24 小时取发生记录，数采按 `time_windows.day` 取数（凌晨可跨日）。分别核对来源状态、实际起止、记录时刻和恢复证据。两个来源不能互相替代或直接相加。旧包可能只有站房分类统计，未保留明细不能当作零告警。重叠计数按取证小时计算，只提示时间关系，不能证明同因；1900 年恢复时间不证明仍在报警。

- `event_id`、`event_context`：事件、站点、主线索和原始告警标识。
- `profile`：按主线索选择的取证范围；它描述采集策略，不是最终事件类型。
- `time_windows.event`、`time_windows.hour`、`time_windows.day`：事件窗口、前后扩展查询窗口和自然日合规窗口。
- `sources`：各来源检查 `success`、`status`、`summary`、`record_count`、`metadata` 和 `data`。`gaps`：未接入、接口不可用、空结果或其他证据缺口；`empty`、`failed`、`unavailable` 不得混为一谈。
- `sources.comparison`：`data` 是本站与同区周边站点的逐小时六项污染物原始记录，图表也读这份原始行；`regional_deltas`（事件窗口均值差、`event_hourly_alignment` 事件窗口前后各 3 小时的逐小时对齐序列、`event_trend_comparison`、`trend_comparison`）在 `index.json` 的 `sources.comparison.regional_deltas` 下，`sources/comparison.json` 里只有 `data/event_id/source`。同区邻站数量以 `nearby_stations.station_count` 为准。
- `sources.video`：安防告警记录，按事件自然日从运维源库 `opa_product_data.dbo.VDO_Alarm` 抓取（站点编码+AlarmTime）。每条含 `id/alarm_id`、`event_type`（`FaceStrange` 人脸抓拍 / `BehavioralAnalysis` 行为分析）、`event_type_real`、`captured_at`、`camera_index_code`、`camera_name`（来自 `VDO_Equipment`）、`process_result`、`process_user_name`、`image_available`、`image_path`。`AlarmEndTime` 全空、无处理状态列，处理字段仅少量行有值；城市/区县/运维单位不在本表中，不要臆造。`image_path` 指向已缓存的抓拍图片（项目相对路径），用 `read_file` 读取即可直接查看画面；其余有图记录（`image_available=true` 但无 `image_path`）可由页面按 `alarm_id` 按需取图。安防告警类型不是雾炮喷淋/人员进入采样区等视频行为标签，也不能把 `FaceStrange`/`BehavioralAnalysis` 直接当成人为干扰结论；画面内容需结合图片核验，无图或失败时记为非阻断性缺口。导读可列出人员在场时段、线索前后最近的进站/抓拍、异常标记时段及当日同站工单。以触发告警为准，逐条核对设备、时刻与数据影响。事件窗口取的是线索时刻，不等同于异常开始。未触发事件的缺数、异常标记或停评只作背景；除非有连续异常、同一故障机理或现场记录证明同因，不得据此提前异常开始、推定触发原因或计入本次数据影响。
- `sources.door`：门禁进出记录（事件自然日）：每行含人员姓名 `personName`、门禁点 `doorName`/设备 `devName`、事件时间 `eventTime`、事件类型 `eventName`/`eventType`（如合法卡比对通过、按钮开门）以及 `inAndOutType` 等。门禁是离散开门事件，人员姓名可能为空（按钮开门、未登记卡、接口字段缺失）；`inAndOutType` 方向口径尚未确认，不直接按 1/-1 解读进出。无记录、失败或空姓名不得写成“无人进站”。安防告警（`sources.video`）的抓拍图片与门禁人员姓名在同一时间窗内可相互印证，作为判断运维人员是否进入站房的依据（门禁提供姓名、安防告警提供人脸照片）；仍需结合在场时段与作业证据判断是否属于合规运维，计划工单、故障单常为事后补录，缺失不否定在场记录，安防告警本身不给出人员身份或违规结论。来源页仍单独列出线索前后 6 小时内的门禁与安防告警（每条注明相对线索的时刻），按触发线索逐条核对，不以首末记录推断持续在场。
- `ai_judgment`：任务完成后由系统回写的研判结果，不作为本次研判的先验事实。

## 文件的物理布局

```
evidence-<digest>/
  digest-00-index.txt          # 证据导读：事件上下文、来源与摘要文件表、缺口
  digest-01-monitoring.txt     # 各来源摘要，超过 6000 字符时拆续页；最后一页是采集口径说明
  ...
  index.json                  # 事件上下文、profile、time_windows、gaps、source_status
  sources/                    # sources/<name>.json：{"event_id","source","data"}，逐记录一行
    monitoring.json
    instrument_status.json
    comparison.json
    ...
```

详情接口在服务端会把 index 与各来源重组成完整 `sources`，前端仍按完整包展示。

## 大接口的映射投影

对一次返回大量逐行记录的接口，证据包内联的是**映射投影**，不是原始行；不要按逐行字段去读，也不要因看不到原始行而判定证据缺失。目前：

- `instrument_status.data` 为 `instrument_status_series/v1`：原始为「污染物×仪器参数×时间点」长表；按分辨率（`five_minute`、`hour`）投影，每个分辨率含 `station_*` 站点头部、`pollutants` 污染物品牌/序列和 `series`。每条 `series` 含 `p`（污染物）、`param`（参数）、`unit`、`n`、时间跨度、`min/max/mean/first/last`，仅在 `mark` 非 `N` 时附带 `abnormal`（`t` 时间、`v` 原始值、`m` 标记）。判断仪器是否异常时看各参数量程与 `abnormal`，不要要求逐行原始值；`metadata.projection` 与 `metadata.raw_record_count` 记录投影类型和原始行数。
- `monitoring` 宽表已剔除 `id`、`createTime`、`modifyTime` 及 `*_IAQI` 派生列；被剔除的列名记在来源文件 `sources/monitoring.json` 的 `data.station_hour.dropped_fields`，摘要不列。污染物序列字段与 `timePoint` 保持原样，时间序列口径不变。浓度单位：CO 为 mg/m³，其余表列污染物为 μg/m³。

先核对事件上下文与证据包事件编号和站点编码，再解释业务时间。`metadata.time_range` 是查询范围，不能直接当作故障发生时间。没有小时/五分钟数据时可以分析报警，但必须把数据影响标为“待确认”；气象为空或失败时不能写成“没有气象影响”。

证据按采集时刻生成：`time_windows.day` 与各来源 `metadata.time_range` 的结束时间可能晚于实际采集时刻（`collected_at`）。采集时刻之后尚未发生的时段在证据中为空，**不算缺测、不算数据中断，也不纳入事件影响区间**；`event_hourly_alignment` 只生成到采集时刻，不包含之后的未来空行。

事件起止时间取全部线索的最早、最晚时间；`latest_occurrence_time` 只是最新发生时间的展示字段，不可替代事件起点。查询窗口可以扩展到小时或自然日，按实际 `time_windows` 和各来源 `metadata.time_range` 使用，不把整个查询范围当作影响区间。

## 来源可得性与必需证据

按来源实际返回的状态区分：`success` 且有有效记录作为可用证据；`empty` 表示本次窗口没有该来源记录，不代表相关事实不存在；`failed`、`unavailable` 或未接入表示采集缺口，不得臆造结果。

只有成功取得的证据才构成当前事件的约束。空、失败、不可用、未接入的来源不属于本次研判的必需证据集合，也不能作为排除某个类型的依据。若其他可用证据已形成支持某一类型的事实链，直接完成分类；在结论中列出未获取来源和剩余不确定性。仅当可用证据之间互相矛盾，或可用证据本身不足以支持任何类型时，才使用“数据异常待研判”或“其他待人工复核”。

人员进站/门禁在当前平台可能为空或无法获取，保持为非必需证据。有记录时用于核对人员活动时段，无记录、失败或不可用时只登记非阻断性缺口，不得因此否定人员活动，也不得阻止其他证据已经支持的定类。

合规工单覆盖事件站点自然日内的全部工单类型，不得只看故障单；重点核对巡检/例行运维、现场检查、进站申请、停电、质控、质量保证、校准、数据补录等记录。按创建方式区分：`orderCreateTypeStr=计划`（`orderCreateType=Plan`）的计划工单是作业前新建的，站点、创建时间与进站/作业时段吻合时属于正常合规依据；计划工单处于运维填写/处理中/待分配/运维复核或内容仅为“计划任务单”均不影响其作为合规依据；已完成工单的处理内容多为运维事后填报，不能反过来否定事前计划工单，也不能因计划工单待分配、运维复核或内容仅为“计划任务单”就判无合规记录。工单存在本身不是结论，仍需核对工单站点、创建时间、对象与任务类型是否与事件线索吻合。

数采报警进入证据包前只保留可支持数据链路判断的告警：数据重发堆积、数据上报失败、网络/通讯失败、监测设备离线、采样与质控链路、供电和站房环境等。主机 CPU/内存/网络流量阈值、软件内存/线程/句柄/错误日志、数据库打开/空间/CPU/IO、泛化的数据库超时或语句错误、软件自动更新失败属于软件自监控噪声，不得作为数据受影响或公共系统异常的证据，也不因其存在选择“数据异常待研判”。

工单附件是证明具体维修、校准、现场操作或报备内容的补充材料，不是智能事件默认必需证据。工单清单和正文已经足以支持判断时，不要为获取附件阻塞研判。
