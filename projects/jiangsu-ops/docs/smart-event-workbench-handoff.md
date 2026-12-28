# 江苏智能事件工作台开发交接

2026-12-15 · `project/jiangsu-ops` · 工作台 `jiangsu-smart-event-review`

## 一期范围

从智能事件队列点击「详情」。左侧按工单处置过程阅读，右侧对照告警与监测曲线。派单和归档仍从队列发起。2026-12-16 起移除人工「事件反馈」入口（队列操作列、研判中心按钮弹窗）与 `POST /api/jiangsu/smart-events/{event_id}/feedback` 接口（含 worker 代理）：平台告警单完结与同设备 APP 工单现场填报均可触发增量研判，人工核实结论写在归档的审核意见里；平台工单作废时事件回到「待复核」，可重新派单或归档。详情复用 `GET /api/jiangsu/smart-events/{event_id}/workbench`。

### 处置完成条件

运维填报后可重研。每张有效关联 APP 单均须收到省中心审核通过回执且平台状态为 Finish，才允许确认归档。平台告警单按其独立流程核对完结回执。工单退回时撤销对应的待研判反馈。工作台只列出本轮类型、影响、等级中实际变化的项，不展开取证过程。

### 左侧工单与反馈

入口位于 `frontend/src/components/management/JiangsuSmartEventReviewPanel.vue`。详情中的 `event` 提供以下数据。

| 场景 | 数据来源与展示规则 |
| --- | --- |
| 未派单 | 显示站点、时段、类型和数据影响。仅当最终事件类型对应平台三类告警工单（设备故障类、疑似雾炮喷淋、疑似人员进入采样区干扰操作）、允许派单、未归档、没有未作废的关联故障单且 `dispatch_draft` 有标题或内容时显示预填草稿；其他事件类型不生成待派发工单。 |
| 关联故障单 | `event.app_fault_orders` 中同设备且未作废、未排除的工单收起派单入口。设备缺失、冲突或模型判为不同故障的单仅供核对。左栏列出「关联故障工单」并注明非本系统派发；带 `view`（回查落盘的完整视图）的单用 `JiangsuFaultWorkOrderFullView.vue` 完整展示——与故障审核页左栏同一组件、同一版式（步骤条 → 工单类型 → 工单信息 → 故障设备 → 步骤处理与附件 → 日志表），派生逻辑在 `services/jiangsuFaultWorkOrderView.js`。没有 `view` 时退回摘要（标题、内容、已提交的处理表单）。附件文件经 `GET /api/jiangsu/smart-events/{event_id}/app-fault-orders/{code}/attachments/{index}` 取，视图里不带本机路径。单号可折叠。 |
| 已派单 | 有 `platform_order_code` 或 `dispatch_order` 记录即进入已派单视图。平台号未回写时显示「回查中」。派单时间、人员取记录时间和操作人，标题、内容、指派人员等取派单快照 `details`。历史缺失字段不从新草稿补写。 |
| 平台回执 | `operation_records` 按时间正序展示。首条派单记录已用于派单信息，后续 `platform_dispatch` 和 `platform_order_sync` 在流转列表各显示一次。 |
| 反馈 | `event_feedback` 中 `details.source=platform_sync` 标为平台工单反馈，其余（存量人工反馈、审核退回反馈）为事件反馈。读取 `details.feedback`，缺失时展示记录摘要。`details.attachments` 仅展示文件名。平台工单完结时现从 `AlarmOrder/GetWorkingOrderInfo` 详单解析现场填报与审核字段写入 `details.feedback` 并回传附件文件名；详单读取失败保留待重试，不落通用完成文案。 |
| 事件复核 | `review.human_decision` 对应事件确认归档或退回重研。平台工单审核结果须另行核实。 |

左栏事件信息显示 AI 数据影响结论；系统初判与冲突提示已移除。当前流转时间取 `created_at`，平台同步时间可能晚于 App 操作时间。旧事件只有工单号时，不据此推断反馈人、审核人或状态。

### 右侧事件脉络

`JiangsuSmartEventTimeline.vue` 负责展示和曲线联动，`jiangsuSmartEventTimeline.js` 负责节点、告警及图标映射，文件均位于上述组件目录。

- 告警原文区展示时间、类型及正文。悬停预览，点击固定证据，Esc 关闭。无有效时间的原文仍可读，不生成虚假时间点。
- 关键节点展示实际时间及标题。告警、AI 研判、派单、反馈、归档沿用一套线性 SVG 图标。辅助证据通过「更多事件」查看。
- 同刻的异常开始解读可能合并到告警节点。核验时打开对应节点查看 AI 解读。保留时段外提示、同区对比、气象曲线及完整意见。

## 开发环境续接

先用测试站点的一张报警工单贯穿派单、App 反馈和平台回查，记录脱敏后的事件 ID、平台工单号、操作时间和各环节状态。开发环境需要核实运维平台服务端、App 表单及实际工作流配置。当前服务器找到的是部署包和接口文档，尚未验证 App 与审核全流程。

1. **核对派单类型**。从 `backend/app/tools/jiangsu/platform_workflow.py` 的创建分支和 `alarm_order_types.py` 的线索组装入手。报警工单走 `operation/AlarmOrder/CreateAsync`，对照请求里的 `orderType`、`stationCode`、`orderTitle`、`orderContent`、`urgencyType`、`issuedType` 及可选 `clueJson`。检查 App 能否关联到同一组线索。
2. **确认 App 反馈表单**。查 `AlarmOrderAppService`、App 接单及提交入口。对照 `operation/AlarmOrder/GetWorkingOrderInfo` 的 `wo`、`details[]`、`workFlowInfo` 与 App 实际提交结果。检查 `alarmJudgments`、`alarmHandlingMethod`、`isRecommendDeleteData`、`suggestedDeleteData` 和 `needInterferenceReview` 的枚举、适用类型及空值含义。接口模型有字段不代表当前流程必填或启用。
3. **确认反馈回流时机**。检查 `backend/app/services/jiangsu_smart_event.py` 中 `record_platform_dispatch`、`platform_order_sync`、`platform_sync` 及反馈增量研判逻辑。分别在 App 提交后和平台完结后核对事件详情。确认回流内容、重复同步、退回重填及附件授权。仅有文件名时维持文本展示。

   2026-12-16 已按本地平台前端契约补齐：`platform_workflow.fetch_alarm_order_detail` 读取 `AlarmOrder/GetWorkingOrderInfo`；`alarm_order_feedback.summarize_alarm_order_feedback` 解析 `workFlowInfo.stepList` 的处理/审核/归档字段与 `commonFile` 文件名；`record_platform_order_sync` 支持写入真实反馈与附件并幂等；回流抓取器跟踪所有未归档且有平台工单号的事件，包含审核退回反馈后的「已反馈」状态，平台完结后写入 `platform_sync` 反馈（待执行卡上已有退回反馈时保留双方正文与附件）；平台工单作废（`Invalid`）时事件回到「待复核」，该工单不再跟踪。平台工单详单失败时本轮不标记完成，下轮重试。平台前端节点字段确认见 `AlarmStepList.vue` 的 `PersonIntrusionProcess`/`FogCannonProcess`/`InstrumentFaultProcess`、`PersonIntrusionVideoReview`、`*InterferenceReview`、`*Archive`；本地平台仓库未找到 AlarmOrder 服务端源码，真实环境仍需核对 `GetWorkingOrderInfo` 实际返回与 App 表单值。
4. **确认审核分支**。从平台 `workFlowInfo.stepList` 和真实工单处理明细核对是否需要审核、角色、通过与退回条件、再提交路径和最终状态。分开记录平台工单状态与智能事件归档状态。若流程可直接完结，页面无需增加虚拟审核步骤。
5. **补齐映射和测试**。对照已有 `operation_records` 找出确实缺失的字段，再决定是否扩展江苏后端同步和详情。保留旧单可读性，补充多次反馈、退回和直接完结的脱敏测试样例。

## 本地回归

在仓库 `frontend/` 下执行，以下为 Windows cmd 命令。页面测试使用模拟接口及本机 Chrome，不会验证真实平台写入。

```bat
set "PROJECT=jiangsu-ops"
node --test src/components/management/jiangsuSmartEventTimeline.test.js
node_modules\.bin\playwright.cmd test -c playwright.chrome.config.mjs e2e/jiangsu-smart-event-detail.spec.mjs e2e/jiangsu-workbench.spec.mjs -g "详情两栏|已派单事件|完整意见展示|平台工单反馈与" --reporter=line
```

一期验证通过 12 项时间线单测和 5 项页面测试。开发环境联调重点检查真实反馈能否完整回显，告警原文与曲线时间是否一致，历史工单是否误用新草稿，平台审核与事件复核是否混淆。

2026-12-16 平台工单反馈回流补充单测：
`tests/test_jiangsu_alarm_order_feedback.py`（详单字段与附件名解析）、`tests/services/test_jiangsu_smart_event_platform_feedback.py`（真实反馈写入、幂等、退回反馈合并、已反馈状态跟踪、作废回到待复核并停止跟踪、详单失败重试）。
