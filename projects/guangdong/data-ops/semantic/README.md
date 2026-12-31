# 广东运维语义注册中心

`registry.yaml` 是 Agent 解释指标结果的业务语义来源，登记数据集、粒度、适用范围、时间窗口、质量限制和关键指标的分子/分母。

不同工具按场景选择最小充分结果结构，规则见 `result_contract.yaml`。Cube 指标查询需要
`semantic_context`；不得为了字段统一返回空数组或重复的 `summary`。

- Cube schema 负责执行查询（`../cube/schema/*.js`），**同时是查询成员（measures/dimensions）
  的唯一真相源**——成员不进 schema 查询必失败，新增/改名成员必须改 schema；
- dbt 和 `../sync/datasets/*.yaml` 负责数据实现与字段契约；
- `gen_semantic_artifacts.py` 把 schema 成员与 `registry.yaml` 业务语义 join 成
  `backend/app/tools/query/guangdong_cube_metrics/catalog.generated.json`，
  `guangdong_query_metrics` 运行时 fail-closed 加载该产物（缺失/损坏拒绝启动），
  成员白名单、`describe_cube` 与 `semantic_context` 全部来自它；
- 修改指标口径后运行 `python validate_registry.py`，并同步更新对应 Cube、dbt 和数据集契约；
- AI 编程维护或提交前运行 `python gen_semantic_artifacts.py --check`，检查
  `catalog.generated.json` 与 Cube 目录、注册表是否漂移（dq_check 每日亦核对）；
  需要更新时先运行不带 `--check` 的命令，再审阅生成差异；
- 业务限制、分子/分母和适用范围仍以 `registry.yaml` 人工维护内容为准（精选登记，
  未登记成员的说明以 schema title 为准）；backend 不再持有手工成员目录
  （2026-10-31 起，旧 `catalog.generated.yaml` 审查索引废弃，审查走 git diff JSON 产物）。

DQ 状态来源：`../sync/dq_check.py` 每日写入 `guangdong_sync.dq_results`；
`guangdong_query_metrics` 按表读取最新检查生成 `quality_status`
（FAIL→blocked / WARN→degraded / 全 OK→ok / 无记录→unknown）。

当 DQ 状态为 `blocked` 或 `degraded` 时，Agent 应在结论中明确说明质量影响；
分母为零时应回答"不可评估"，不能转换成 0%（如部分工单类型无计划完成时间时，超期率不可评估）。

## 平台基础参考数据语义注册

`reference_registry.yaml` 是与业务指标 `registry.yaml` 分开的参考数据语义注册，登记平台基础同步表
`ref_gd_region` / `ref_gd_city` / `ref_gd_station` 的粒度、来源、刷新 SLO、连接键、字段语义与限制：
- 结构/字段契约在 `../sync/reference_datasets.yaml` + `../sync/reference_schema.sql`；
- 语义注册校验：`python validate_reference_registry.py`（同时核对契约、DDL 与语义注册一致）；
- 参考数据语义不进入 Cube 指标 catalog（无需重生成 `catalog.generated.json`），但运行时引用这些表的
  工具/语义回答必须遵守其中的编码口径限制：平台区县 9 位码 ≠ 行政区划 6 位码、片区节点不是行政区、
  站点目录含停用记录且不等同于三套站点体系、参考快照不代表账号权限或实时监测数据。
