# SHARP5030i 采样流量越限｜专业知识与江苏经验融合样例

**只保留型号、设备两级。** 来源另标为厂家手册、本地运行记录、本地工单。项目是隔离边界，因子是匹配条件，都不是层级。通用行业知识直接沿用 Skill 和规范文档。以下为离线候选审核，不进入在线判断。

- [型号包](../models/sharp5030i_pm10.json)可单独移交其他项目，不含江苏站点、工单或运行统计。
- [本地依据](../local/sharp5030i_pm10.json)只在江苏使用。来源为[江苏取证表](sharp5030i_pm10_flow_knowledge.md)。现有 K1、K2 仅为待复核的观察草稿。S5 仅留待核清单，未挂图。新增依据须遵守[远端建设边界](../local/README.md)。
- [审核代码](../../../../backend/app/services/jiangsu_fault_reason_graph/knowledge_review.py)按关系 ID 合并，输出每条依据的层级、来源、定位、状态和说明。未改变原有 PM10 图谱与生产检索。

实线为本次实现的候选路径，虚线为来源。箭头表示核查方向，不能当作现场事实。

```mermaid
flowchart TD
    P["PM10 采样流量越限"] --> S["自动换斑期间短时停泵"]
    P --> T["流量测量或反馈调节异常"]
    T --> U["核报警组、差压测点、比例阀反馈和外部流量核查记录"]
    U --> D
    P --> F["采样泵或气路异常"]
    S --> Q["查换斑记录、触发条件、恢复时序"]
    F --> R["查独立流量实测、泵与管路"]
    M["厂家手册 1-6"] -.-> S
    K["江苏 K1 单点骤降与恢复"] -.-> Q
    H["江苏 K2 持续零值"] -.-> R
    N["厂家手册 6-7"] -.-> R
    Q --> D["本次证据核对后分别判断成因、影响与动作"]
    R --> D
```

## 一张图的合并规则

- 共用 `phenomenon.pm.flow_alarm`和 `cause.flow.pump_path`。将自动换斑另建候选 `cause.flow.spot_change`，不与旧图的走纸机构故障合并。专业关系按因子 PM10 和设备型号 TE-SHARP5030i 限定，先核实档案、版本和配置。其他型号不继承。
- 关系以起点、类型、终点和适用条件共同辨识。语义和条件相同只展示一次，保留各自来源。仅某台仪器成立的关联用项目内唯一设备键挂在相同节点下，不扩大通用关系范围。证据冲突保留双方，标记待核，不按数量投票。
- 现有每条边只有一个 `source_ref`。试点沿用原边，另按关系 ID 登记多份依据，审核时逐条核对来源类型、定位、版本、适用范围、证据方向与审核状态。撤回一条依据时只重审相关关系，无有效依据则停止交付。来源登记表不参与在线计算，不把手册冒充工单或专家记录。
- 把同一候选的多个检查项挂在该候选下。历史案例用于解释为什么优先查某个参数。当前事件读数、最终判断和历史案例分开保存。只有独立核实且经审核的经验才可更新图谱。

## 样例来源登记表

| 关系或拟增关系 | 来源与范围 | 能支持什么 | 不能推出什么 |
| --- | --- | --- | --- |
| `e.pmflow.spot_change` | M1 厂家手册 1-6，型号级 | 换斑过程包括暂停和重启泵、调零，可能解释短时流量异常 | 江苏某次报警确实换斑 |
| `e.spot_change.check_log` | M1，型号级 | 核对配置时刻、累积质量、换斑前流量下降及设备记录 | 午夜发生就一定属于定时换斑 |
| 同上 | L1 江苏取证表 K1，归纳样本 | 单点骤降恢复时可对齐压差与斑点质量复位，提示查日志 | 缺少复位读数等于没有换斑，或允许免派单 |
| `e.sharp.pump_path` | L2 江苏取证表 S5，待核未挂图 | 已有管路处置案例，提示核查连接与形变 | 当前设备存在相同问题 |
| `e.sharp.check_zero` | L3 江苏取证表 K2，参数观察 | 持续零值需进一步取证，排查泵、气路及其他解释 | 单凭平台零值确认泵损坏或管路断开 |

M1 为 Thermo Fisher Scientific [Model 5030i SHARP Instruction Manual，108148-00，2014-03-25，印刷页 1-6](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=34)。本地已核对原文，部署版本适配待核。L1～L3 均为候选，现场关联及专家复核未完成。

## 双方交付与一次联合查询

本地按厂家版本提交型号适用范围、机理、可区分原因的检查项和手册定位。远端按同一关系 ID 回填本地字段、时区、采样周期、绑定条件、正反例、工单与现场核实状态。原始记录留在授权环境。先找有直接换斑记录的样本，再找相似曲线但没有换斑且另有已核实原因的反例，日志缺失单列。归纳与独立验证来源隔离。

例如本案只有单点掉零、下一点恢复。联合查询先给出换斑与泵气路异常两种待核解释。远端优先查设备动作日志，按时间对齐换斑前后流量、压差及斑点累积质量。确认换斑后仍要区分定时触发、负载触发与流量下降触发，多条件同时满足时保留不确定性。无直接记录时只写“短时流量异常已恢复，换斑原因待核”。不据此自动免派单或认定监测数据有效。

## 远端按设备补充本地知识

1. 用设备台账核实品牌、型号、项目内稳定设备键及事发时安装关系。站名、因子、同站同型号均不能单独代替设备键。没有可靠绑定的工单留在待核清单，不得自动提升为型号经验。
2. 在授权环境维护独立的本地文件，结构参照上面的本地依据。设备键、原始工单和人员信息不入库。以下仅演示格式，不能当作真实样本。

```json
{"edge_id":"e.sharp.check_zero","level":"device","device_id":"demo-a","kind":"work_order_batch","ref":"fixture-01","status":"draft","text":"合成示例，仅用于测试设备匹配。"}
```

3. 远端只提交获准的脱敏归纳和反例。每条建议同时记录可取参数与缺口、核实时间、处理前后对照、独立复核人和撤回依据。型号汇总须单独审核，不能删除设备键直接改级别。
4. 广东等项目复用时只带型号包。核对设备型号、手册版本及参数语义后，在当地独立建立本地文件。型号包内容摘要变化时先复核关系绑定。不同项目相同设备编号不互通。审核函数接受受信任务提供的项目和设备身份，不是对外授权接口。
5. 低流量与无流量分开查阅[手册第 6-7 页](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=199)。手册资料只支持设备行为与核查方向，江苏 午夜后首个五分钟槽、平台小时聚合及派单标准均不能作为厂家规则。K1、K2 是观察分类，不作已证实根因。

## 0.2.0 新增鉴别路径

以下为手册机理和据此设计的审核问题。仅在已有记录中核对，缺项记未知。离线视图并列展示候选，不能根据平台报警名称自动选定分支。

| 型号依据 | 审核时如何使用 |
| --- | --- |
| [报警表 PDF 199](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=199) | 先查仪器原始报警组。Pressure/Vacuum Alarms 下的 Flow 对应测压管路、电缆、传感器和差压阀。Flow Alarms 下的 Flow 再按低流量和无流量分别查。只有平台名称时不能区分。 |
| [测量原理 PDF 36](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=36)、[流量传感器 PDF 280](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=280) | 确认平台“压差”测点。若为计算流量所用的孔板差压，K2 两者同时接近零仍可能是同一信号链。滤带下真空、孔板差压和大气压不能混用。 |
| [比例阀 PDF 276](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=276) | 比例阀响应流量反馈。看到调节动作不能证明阀先失效。缺少控制记录时保留未知。 |
| [单点流量核查 PDF 47](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=47) | 对齐同次核查的仪器与外部标准器，比较实际体积流量各三次均值。同期外部正常而仪器偏低时优先查示值与测量链。两者均低时继续查实际气路，仍不能定位泵。事后正常不排除先前短时异常。 |

**待厂家澄清**　PDF 47 检漏段同时出现 0.80 L/min 和 80 mL/min，前者换算为 800 mL/min。两值矛盾，均不作为判定阈值，也不套用单点流量核查容差。

本版核对了 K1 对应的换斑日志关系及 K2 对应的无流量关系，原关系和条件均未变，故更新本地包摘要。两项仍为观察草稿，未增加江苏事实。

## 0.3.0 厂家报警鉴别

本版增加六个独立入口。仅用于型号包离线审核，江苏远端仍只核验采样流量越限。原 K1、K2 所挂关系与适用条件未变，已复核引用并同步摘要，未扩展到新报警。0.2.0 为本地中间稿，版本继承以已提交的 0.1.0 为准。

下表入口均带 `phenomenon.pm.` 前缀。仅当原始告警组、通道和表中条件明确时，才在下方示例中替换 `flow_alarm`。平台统称、普通浓度高值和缺测不作映射。检查项来自手册，候选原因是对检查方向的归纳，现场未核实。

| 入口后缀 | 适用条件与检查顺序 | 需避免的误判 |
| --- | --- | --- |
| tape_counter | Filter Tape Counter 先对照[计数上限](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=129)，再核卷盘固定、断带和光电中断器线缆 | 超限也会报警，不能凭报警判定断带 |
| tape_change | Filter Tape Change 核卷盘、断带，再查走带电机与测量接口板连接 | 正常自动换斑不触发此审核路径 |
| bench | Bench 需区分电机未动作和电机转但凸轮不动，后者核联轴器固定 | 不能等同于走带电机失效 |
| vacuum | Vacuum 先看[真空上下限](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=139)，再核真空管路、电缆和传感器 | 不套用同组 Flow 的差压阀检查 |
| pm_negative | PM 通道报警且读数为负，核加热、β 计数与设置 | 报警设置不能解释读数为何为负 |
| avg_sharp_negative | AVG SHARP 报警且读数为负，核零点记录和[平均浓度限值](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=143) | 不用瞬时通道替代，不自动调零 |

对照厂家故障排查表的[仪器报警](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=197)与[真空、浓度报警](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=199)。多个报警同时出现可分别审核，不能因共享卷盘检查项就将其合并为同一次故障。

## 0.4.0 检测与温湿度报警

仅按仪器通道审核，下表沿用 `phenomenon.pm.` 前缀。新增入口不挂江苏经验。已核对 K1、K2 原关系与适用范围不变，未改变现场任务。

| 入口后缀 | 优先核对 | 需要保留的区别 |
| --- | --- | --- |
| beta | β 计数趋势、线缆、报警上下限 | 单点低值不能证明计数持续趋零，PM 负值也不能证明 Beta 报警 |
| neph_cal | 校验时流量和光散射零点记录 | 无流量和零点异常分别核实，缺测记未知 |
| led_current | 光源电流配置、底座及光学板连接 | 设定偏低与连接异常分开，不自动调参 |
| neph_rh | 光散射湿度校准与传感器复测 | 不引用样气加热器检查结果替代校准 |
| ambient_rh | 后面板外接线和内接线 | 环境湿度不等于样气湿度 |
| sample_rh | 加热模式、目标值和加热器连接 | OFF、TEMP、RH 分别为关闭、恒温和湿度控制，不能套用统一湿度阈值 |
| flow_temp | 测量接口板连接、温度测点和体积流量变化 | 温度参与补偿，不能仅凭流量同时变化认定泵故障 |

依据为[β 探测器报警](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=197)、[光散射和温湿度报警](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=198)、[温度补偿机理](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=36)和[样气加热模式](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=37)。目前仅做离线通道鉴别，未验证现场字段映射、实际配置或诊断增益。

## 0.5.0 取证摘要

本轮按[建设规范](../知识图谱建设规范.md)重新整理关系说明。K1、K2 保持原观察范围及引用，派单由原业务流程决定。下例改用候选摘要，完整来源仍在 rows。流量入口按换斑、泵与气路、测量与反馈并列展示。现场只知平台越限时先查原始报警组和采集完整性，缺少映射则记录缺口。

## 本地离线查看

在仓库 backend 目录运行下例。对照其他项目时省略 local 参数，仅检查厂家关系。输出仅供审核。

```python
import json
from app.utils.path_config import PROJECT_ROOT
from app.services.jiangsu_fault_reason_graph import graph_from_dict
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup
from app.services.jiangsu_fault_reason_graph.knowledge_review import review_overview, review_relations

root = PROJECT_ROOT / "projects/jiangsu-ops/fault_reason_graph"
def read(folder):
    return json.loads((root / folder / "sharp5030i_pm10.json").read_text(encoding="utf-8"))

group = ClueGroup(("phenomenon.pm.flow_alarm",), factor="PM10", device_model="TE-SHARP5030i")
rows = review_relations(graph_from_dict(read("models")), group, project="jiangsu-ops", local=read("local"))
for card in review_overview(rows):
    print(card["candidate"], card["manual"]["text"], card["local"], card["checks"])
# 按需展开其中一项，保留所有来源及状态
print([row for row in rows if row["id"] == "e.spot_change.check_log"])
```
