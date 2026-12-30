# SHARP5030i 采样流量越限｜专业知识与江苏经验融合样例

**只保留型号、设备两级。** 来源另标为厂家手册、本地运行记录、本地工单。项目是隔离边界，因子是匹配条件，都不是层级。通用行业知识直接沿用 Skill 和规范文档。以下为离线候选审核，不进入在线判断。

- [型号包](../models/sharp5030i_pm10.json)可单独移交其他项目，不含江苏站点、工单或运行统计。
- [本地依据](../local/sharp5030i_pm10.json)只在江苏使用。来源为[江苏取证表](sharp5030i_pm10_flow_knowledge.md)。现有 K1、K2 仅为待复核的观察草稿。S5 仅留待核清单，未挂图。新增依据须遵守[远端建设边界](../local/README.md)。
- [审核代码](../../../../backend/app/services/jiangsu_fault_reason_graph/knowledge_review.py)按关系 ID 合并，输出每条依据的层级、来源、定位、状态和说明。未改变原有 PM10 图谱与生产检索。

实线为本次实现的候选路径，虚线为来源。箭头表示核查方向，不能当作现场事实。

```mermaid
flowchart TD
    P["PM10 采样流量越限"] --> S["自动换斑期间短时停泵"]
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
5. 低流量与无流量分开查阅[手册第 6-7 页](https://documents.thermofisher.com/TFS-Assets/LSG/Package-Inserts/EPM-manual-5030i.pdf#page=199)。手册资料只支持设备行为与核查方向，江苏 00:05、平台小时聚合及派单标准均不能作为厂家规则。K1、K2 是观察分类，不作已证实根因。

## 本地离线查看

在仓库 backend 目录运行下例。对照其他项目时省略 local 参数，仅检查厂家关系。输出仅供审核。

```python
import json
from app.utils.path_config import PROJECT_ROOT
from app.services.jiangsu_fault_reason_graph import graph_from_dict
from app.services.jiangsu_fault_reason_graph.retrieve import ClueGroup
from app.services.jiangsu_fault_reason_graph.knowledge_review import review_relations

root = PROJECT_ROOT / "projects/jiangsu-ops/fault_reason_graph"
def read(folder):
    return json.loads((root / folder / "sharp5030i_pm10.json").read_text(encoding="utf-8"))

group = ClueGroup(("phenomenon.pm.flow_alarm",), factor="PM10", device_model="TE-SHARP5030i")
rows = review_relations(graph_from_dict(read("models")), group, project="jiangsu-ops", local=read("local"))
for row in rows:
    for item in row["sources"]:
        print(row["id"], item["level"], item["origin"], item["status"], item["text"], item["ref"])
```
