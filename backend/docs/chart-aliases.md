# 会话正文图表引用（唯一协议定义）

静态图与交互图共用一套引用协议。**图中只有两种身份，两个转换点，禁止第三套写法。**

## 0. 实施状态

本文件既定义目标契约，也标注落地进度。除 `/api/image` 路由下线（待观察无流量）外，其余条目均已生效；新增行为前请先对照本表。

| 条目 | 状态 |
|---|---|
| 两种身份分工（§1–§3） | 已确立 |
| 路径→ID（写入前） | 已实现（`finalizer`） |
| **ID→路径（喂模型前）** | **已实现**：`session_memory.chart_path_by_resource_id` + `project_chart_ids_to_paths`，发布时与目录加载时回填 |
| **合法资源 ID 校验透传** | **已实现**：`normalize_chart_placeholders` 按归属 + `inline_chart` 校验后保留 |
| 目录投影不泄漏图表资源 ID | **已实现**：`resource_map.CHART_RESOURCE_KEYS`，chart-spec/chart-image 行不再输出裸 ID |
| 工具停止回填 `/api/image` | 已实现（`create_business_chart` / `execute_python` / `aqi_calendar`），有守门测试 |
| 提示词中的 `/api/image` 指引 | **已清理**：`ops_prompt`、`report_prompt` 改为复制路径标记 |
| `prompt_builder` 的"或使用会话资源 ID"歧义 | **已收敛**：拆成文件交付用 file_path、图表内联用标记两句 |
| `/api/image` 路由下线 | 待观察 7 天无流量后执行 |

## 1. 两种身份

| 身份 | 形态 | 谁持有 | 谁使用 |
|---|---|---|---|
| 文件路径 | `backend/backend_data_registry_guangdong/sessions/resource_content/chart_snapshots/<32位>/<12位>.<ext>` | 工具产出、资源快照 | 模型、报告包、DAG 交接、微信推送 |
| 资源 ID | 32 位十六进制哈希 | 资源目录发布（`session_resources.resource_id`） | DB、Web、App、分享页、鉴权内容接口 |

路径是产物自带的身份，发布和跨会话重发布时可能变化；资源 ID 是目录主键，按"会话 + 资源组 + 版本 + 资源键"生成，跨会话重新发布会重新计算。因此：**路径不作主键，ID 不作模型可见引用。**

## 2. 角色分工

- **模型只认路径**。模型看得见、写得出的图表引用只有 `[[chart:<项目相对文件路径>]]` 一种形态。模型不得见、不得写任何 ID（32 位资源 ID、`image_id`、短别名 `chart_N`）。
- **存储只认资源 ID**。落库、下发、分享均为 `[[chart:<resource_id>]]`。路径只作为资源的 locator 保留在目录里。
- **转换只发生在后端两处**：
  1. 写入前"路径 → ID"：`app/agent/runtime/finalizer.py` 调 `normalize_chart_placeholders`。
  2. 读历史喂模型时"ID → 路径"：`app/agent/memory/session_memory.py` 投影层（历史里存的是 ID，模型看到的是路径）。

## 3. 全链路形态表

| 环节 | 形态 | 实现位置 |
|---|---|---|
| 工具结果 / 提示词 / 工具手册 | 路径标记 | 执行器 `_append_chart_markers`、各绘图工具 `tool_hint` |
| 会话历史（DB） | 资源 ID | `finalizer.complete` 规范化后落库 |
| 会话历史（喂 LLM） | 路径标记 | `session_memory` 投影，ID 反查路径 |
| Web 前端 | 资源 ID | `inlineChartResources.js` 按 `resource_id` 建索引 |
| Android | 资源 ID | `InlineChart.kt` 正则 `\[\[chart:([0-9a-f]{32})\]\]` |
| 分享页 / App 回复 | 资源 ID | `shared_conversation_routes.py`、`social_app_routes.py` |
| 报告包 / DAG / 微信 | 路径 | `report_package`、`resource_handoff`、`send_notification` |

## 4. 什么算可内联的图

单一判定函数：`app/agent/resources/resource_service.py::select_inline_chart_member`。

- `chart-spec`（`renderer=chart` 且 `interactive is not False`）优先；
- 否则取 `renderer=image` 且（`relation=primary` 或 `resource_key=chart-image`）的成员。

静态图的标记指向图片资源；交互图的标记指向 ECharts 配置，同组 PNG 仅作预览。模型不需要区分两者，前端按 `kind` 分流渲染（`InlineChartCard.vue`）。

## 5. 静态图与交互图一致

两者都用路径标记，**不为交互图单设写法**。`chart-spec` 也是磁盘上的 `.json`，模型照抄同一形态即可。前端/App 拿到资源 ID 后自然分流渲染。

## 6. 发布与解析规则

- 发布时保存独立快照（`chart_snapshots/<32位>/`），同名出图仍能从新对话历史取回原图。DAG 父会话沿用快照，使用父会话目录的资源 ID。
- 定稿按当前会话目录**精确匹配路径**；同一路径有多条记录视为歧义。
- 路径缺失、有歧义或标记形态非法时，正文显示 `【图表不可用】`，并记录 `chart_reference_unresolved`。
- 草稿流式阶段暂缓交付图表，完成事件以定稿正文替换草稿（`ChartDraftFilter`）。
- 已是本会话有效资源 ID 的标记（历史数据、跨轮引用）按资源归属 + `inline_chart` 能力校验后保留，不再二次判死。
- 旧视觉 ID（`visual_id`）与短别名（`chart_N`）退出支持范围，历史数据保留原样、不再解析。

## 7. `/api/image/{image_id}` 已废弃

该通道是早期"图片缓存 + 前端按 ID 取图"的遗留协议，与资源目录并存造成两套 ID 语义。现行规则：

- **不得在最终答复中输出** `![](/api/image/...)`、`image_url` 或缓存 `image_id`；
- 绘图工具不再回填 `image_url`/`url`，只返回 `local_path`（供 `resources_for_visuals` 登记 `chart-image` 资源）与发布后的 `[[chart:<路径>]]` 标记；
- `image_cache` 仅作为图片落地目录（`local_path` 来源）保留，对外 URL 不再作为交付通道；
- 路由 `/api/image/{image_id}` 保留一个版本周期用于旧答复兜底，日志计数为 0 后下线。

报告素材一律使用报告包内相对路径（如 `assets/charts/chart_01.png`），不使用 `/api/image/...`，也不使用缓存 ID 推断文件名。

## 8. 发布协调

发布时需协调后端 web 与 worker、Web 前端及 Android 的协议版本；切换前排空运行中的旧版任务。报告包与微信群媒体仍使用各自的交付格式（路径）。

历史背景与改造前的生产数据见[策略讨论稿](chart-reference-path-strategy.md)。
