"""江苏运维主题数据集受控 SQL 查询工具（PostgreSQL / agent_reader）。

DEPLOYMENT ADDITION (2026-09-21): serves the jiangsu-ops mart semantic layer
(jiangsu_mart schema, local PostgreSQL). Follows the guarded-SQL decision:
one tool, SELECT-only, table whitelist, row cap, statement timeout and forced
read-only are enforced by the agent_reader database role; every query is
audited into jiangsu_sync.query_audit via the application database user.

The dataset field contracts embedded below mirror sync/datasets/*.yaml on the
deployment server (single governance source; keep both in sync).
"""

import re
import time
from difflib import get_close_matches
from pathlib import Path
from typing import Any, Dict, List, Optional, TYPE_CHECKING

import asyncpg
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.sql_validator import SQLValidator
from app.tools.query.query_failure import describe_query_failure
from app.tools.query.jiangsu_cube_metrics.semantic_registry import dataset_metadata
from app.tools.query.jiangsu_cube_metrics.result_contract import validate_result
from app.tools.query.jiangsu_cube_metrics.quality_policy import quality_guidance

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger()


def _load_contract_file(path: Path, label: str) -> tuple:
    """Load a generated dataset contract (TABLES line + GUIDE block)."""
    text = path.read_text(encoding="utf-8")
    tables: List[str] = []
    guide_lines: List[str] = []
    in_guide = False
    for line in text.splitlines():
        if line.startswith("TABLES:"):
            tables = [t.strip() for t in line.split(":", 1)[1].split(",") if t.strip()]
        elif line.strip() == "GUIDE_START":
            in_guide = True
        elif line.strip() == "GUIDE_END":
            in_guide = False
        elif in_guide:
            guide_lines.append(line)
    if not tables or not guide_lines:
        raise RuntimeError(
            f"{label} invalid (missing TABLES or GUIDE block) — "
            "regenerate with sync/gen_*contract.py"
        )
    return tables, "\n".join(guide_lines)


def _load_contract() -> tuple:
    """Load the dataset contract generated from sync/datasets/*.yaml (single source).

    contract.txt is produced by sync/gen_tool_contract.py (E:\\Tools\\suyuan-jiangsu);
    drift between the yaml sources and this file is checked daily by dq_check.py.
    """
    return _load_contract_file(Path(__file__).with_name("contract.txt"), "contract.txt")


def _load_ods_contract() -> tuple:
    """Load the ODS fallback whitelist generated from sync_config.json.

    ods_contract.txt is produced by sync/gen_ods_fallback_contract.py: every synced
    ODS table that no mart/dim contract covers stays queryable here, so no synced
    data is unreachable to the agent (low-frequency raw fallback).
    """
    path = Path(__file__).with_name("ods_contract.txt")
    if not path.exists():
        logger.warning(
            "jiangsu_ods_contract_missing",
            path=str(path),
            hint="run sync/gen_ods_fallback_contract.py to restore the ODS fallback channel",
        )
        return [], ""
    return _load_contract_file(path, "ods_contract.txt")


MART_TABLES, MART_SCHEMA_GUIDE = _load_contract()
ODS_TABLES, ODS_SCHEMA_GUIDE = _load_ods_contract()
ODS_TABLE_SET = set(ODS_TABLES)
MART_TABLE_SET = set(MART_TABLES)

# describe_table 取全量表目录的关键词（对齐共享 execute_sql_query 的表目录机制）
TABLE_INDEX_KEYWORDS = frozenset({"tables", "all", "index", "目录", "全部", "表目录", "表清单"})

# GUIDE 块表名速查行：mart 为「- 表名（说明）」，ODS 为「- 表名：说明」
_BULLET_LABEL_RE = re.compile(r"^-\s*\*?([a-zA-Z_]\w*)\s*[:：（(]\s*(.*)$")


def _parse_table_guides(guide_text: str) -> Dict[str, str]:
    """从契约 GUIDE 块解析 表名→中文速查（'tables' 目录与未知表纠错提示用）。"""
    guides: Dict[str, str] = {}
    for line in guide_text.splitlines():
        match = _BULLET_LABEL_RE.match(line.strip())
        if not match:
            continue
        table = match.group(1).lower()
        label = re.split(r"[）)：:；;，,。]", match.group(2))[0].strip()
        if label:
            guides[table] = label[:48]
    return guides


def _parse_table_contracts(guide_text: str) -> Dict[str, str]:
    """从契约 GUIDE 块解析 表名→该表完整契约行（口径/注意事项/实体分层）。

    契约不再整块内联进工具描述：describe_table='<表名>' 按表返回本段，模型按需读取。
    """
    contracts: Dict[str, str] = {}
    for line in guide_text.splitlines():
        match = _BULLET_LABEL_RE.match(line.strip())
        if not match:
            continue
        table = match.group(1).lower()
        if table not in contracts:
            contracts[table] = line.strip()
    return contracts


TABLE_GUIDES = {**_parse_table_guides(MART_SCHEMA_GUIDE), **_parse_table_guides(ODS_SCHEMA_GUIDE)}
TABLE_CONTRACTS = {
    **_parse_table_contracts(MART_SCHEMA_GUIDE),
    **_parse_table_contracts(ODS_SCHEMA_GUIDE),
}
DESCRIBE_BATCH_MAX = 5
_KNOWN_TABLE_NAMES = set(MART_TABLES) | set(ODS_TABLES)


def _parse_global_rules(guide_text: str) -> str:
    """从契约 GUIDE 块提取全局规则（非表级段落：总则/路由边界/SQL 方言）。

    与 _parse_table_contracts 互补：表级 bullet 进 TABLE_CONTRACTS，其余行按序保留，
    describe_table 时随契约一起返回（模型不必 read_file 全文也能拿到方言与通用规则）。
    """
    rules: List[str] = []
    for line in guide_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _BULLET_LABEL_RE.match(stripped)
        if match and match.group(1).lower() in _KNOWN_TABLE_NAMES:
            continue
        rules.append(stripped)
    return "\n".join(rules)


CONTRACT_RULES = _parse_global_rules(MART_SCHEMA_GUIDE)
ODS_CONTRACT_RULES = _parse_global_rules(ODS_SCHEMA_GUIDE)


def _trim_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


# 工具描述保留的高频表速查（字段细节仍以 describe_table 返回的契约为准）。
_HOT_TABLE_CHEATSHEET = (
    "\n【高频速查】\n"
    "- mart_work_order_analysis 一行=一张故障工单（仅 Fault）：city_name/station_type_name/order_status_cn + "
    "response_minutes/is_response_within_2h/recovery_hours/is_recover_within_4h/is_repeat_fault；"
    "工单量/时效结论须注明故障单口径，超期/超期率不适用\n"
    "- mart_routine_order_analysis 一行=一张例行单（巡检/校准/质控等，非 Fault）：order_type_cn/order_status_cn/"
    "workflow_status_cn/is_overdue；按站点/城市/类型聚合直接查本表\n"
    "- mart_inspection_analysis 一行=一条巡检任务项：is_finished/is_overdue/has_linked_order；"
    "巡检完成率/超期率查本表\n"
    "- mart_alarm_event_analysis 一行=一条站点告警：alarm_state_cn(未处理/已解除)/alarm_level_cn/"
    "alarm_time/remove_time\n"
    "- dim_station 站点目录（只算 status=true 启用站；省控口径用 is_active_provincial）："
    "station_type_name/city_name/uniquecode\n"
    "- mart_qc_execution_analysis 一行=一条质控任务执行结果：is_qualified/result_cn/task_type/pollutant"
    "（仅启用省控站口径）"
)

class ExecuteJiangsuOpsSQLQueryTool(LLMTool):
    """对 jiangsu_mart 主题数据集执行受控 SELECT 查询。"""

    DEFAULT_LIMIT = 50

    def __init__(self):
        self.tool_name = "execute_jiangsu_mart_sql"
        self.sql_validator = SQLValidator(
            max_limit=1000,
            allowed_tables=MART_TABLES + ODS_TABLES + ["information_schema.columns"],
        )
        function_schema = {
            "name": self.tool_name,
            "description": (
                "查询江苏运维主题数据集（本地同步派生层，不是原始工单/任务项全集）。"
                "只允许 SELECT（表名白名单）；返回数据截至时间、语义上下文和质量状态。"
                "【路由】原始事实（工单/任务项的存在性、类型、状态、原始建单量/清单）用 execute_ops_sql_query "
                "直查源库；本工具用于派生指标、统一维度和跨表聚合，两者不一致时原始量以源库为准；"
                "字段级取证用本工具，官方指标计算优先 jiangsu_query_metrics。"
                "【用法】写 SQL 前先用 describe_table='tables' 取全量白名单表目录（表名+中文速查，"
                "带 * 的低频表只给用途），再 describe_table='<表名>'（支持逗号分隔批量，一次最多 5 张）"
                "读取该表列结构、语义限制与该表完整契约说明；需要整份契约时用 read_file 读取 "
                "backend/app/tools/query/jiangsu_ops_sql_query/contract.txt。"
                "不要凭记忆猜表名/列名；写错时错误信息会给出相近表名、可用列结构或目录入口。"
                + _HOT_TABLE_CHEATSHEET +
                "\n【SQL方言】PostgreSQL：LIMIT 不用 TOP；日期截断 date_trunc('day', col)；布尔列 IS TRUE；"
                "聚合统计优先 GROUP BY 城市/站点返回小结果集，查询务必带 LIMIT（上限 1000）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "describe_table": {
                        "type": "string",
                        "description": (
                            "查看数据集字段契约（与sql二选一）。"
                            "传 'tables' 一次返回全量白名单表目录（表名+中文速查）；"
                            "传具体表名返回按序的『列名:类型』列表、该表完整契约说明与全局规则；"
                            "支持逗号分隔批量（如 'mart_work_order_analysis,dim_station'，一次最多 5 张）"
                        ),
                    },
                    "sql": {
                        "type": "string",
                        "description": "PostgreSQL SELECT查询语句（与describe_table二选一）",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回记录数上限（默认50，最大1000）",
                        "default": 50,
                    },
                },
            },
        }
        super().__init__(
            name=self.tool_name,
            description="查询江苏运维主题数据集（工单/告警/站点健康/日概况宽表，受控只读SQL）",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        describe_table: Optional[str] = None,
        sql: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        if describe_table and sql:
            # 规范（query-tool-development §1）：意图明确时按查询执行，describe_table
            # 视为附带参数忽略并在结果 summary 轻注（硬拒绝曾致真实对话多轮弹回）。
            logger.warning("jiangsu_mart_sql_mixed_params_ignored_describe", describe_table=describe_table)
        if not describe_table and not sql:
            return self._failed("参数校验", "请提供 sql 或 describe_table 参数，二者必选其一")

        if describe_table is not None and not sql:
            return await self._describe_tables(context, describe_table)

        if limit is None:
            limit = self.DEFAULT_LIMIT
        limit = min(limit, self.sql_validator.max_limit)
        result = await self._execute_sql(sql, limit, context)
        if describe_table and isinstance(result, dict) and result.get("summary"):
            result["summary"] = (
                f"{result['summary']}（附注：describe_table 参数与 sql 同时传入，已按查询执行并忽略）"
            )
        return result

    async def _describe_tables(self, context, raw: str) -> Dict[str, Any]:
        """describe_table 入口：'tables' 目录，或逗号/空格分隔的 1..N 张表契约（批量）。"""
        request = (raw or "").strip()
        if request.lower() in TABLE_INDEX_KEYWORDS or request in TABLE_INDEX_KEYWORDS:
            return await self._table_catalog(context)
        names = [n for n in re.split(r"[,，;；、\s]+", request) if n]
        if not names:
            return self._failed("参数校验", "describe_table 参数为空；输入表名或 'tables' 查看全部表名。")
        if len(names) > DESCRIBE_BATCH_MAX:
            return self._failed("参数校验", f"一次最多 describe {DESCRIBE_BATCH_MAX} 张表，请分批调用。")
        resolved: List[tuple] = []
        unknown: List[str] = []
        for name in names:
            table = name.strip().split(".")[-1].strip().lower()
            schema = self._schema_of(table)
            if schema is None:
                unknown.append(table)
            else:
                resolved.append((table, schema))
        started = time.monotonic()
        if unknown:
            summary = self._unknown_table_summary(unknown[0])
            await self._audit(
                context, None, 0, "rejected", summary, False,
                int((time.monotonic() - started) * 1000),
                describe_table=request[:120], dataset="unknown",
            )
            return self._failed("参数校验", summary, describe_table=request[:200])
        try:
            payloads = [await self._describe_table(table, schema) for table, schema in resolved]
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            logger.warning("jiangsu_describe_table_failed", table=resolved[0][0], error=error)
            await self._audit(
                context, None, 0, "error", error, False,
                int((time.monotonic() - started) * 1000),
                describe_table=request[:120], dataset=resolved[0][1],
            )
            return self._failed(
                "describe_table",
                f"describe_table 失败：{self._visible_error(exc)}，本次未获得数据。",
                describe_table=request[:200],
            )
        await self._audit(
            context, None, sum(p.get("column_count", 0) for p in payloads), "ok", None, False,
            int((time.monotonic() - started) * 1000),
            describe_table=request[:120], dataset=resolved[0][1],
        )
        if len(payloads) == 1:
            return payloads[0]
        entries = [{
            "table": p["table"], "schema": p["schema"], "column_count": p["column_count"],
            "columns": p["columns"], "contract": p["contract"],
        } for p in payloads]
        no_columns = [p["table"] for p in payloads if not p.get("columns")]
        missing_note = (
            f"；表 {', '.join(no_columns)} 在白名单中但库中未查到列结构"
            "（可能尚未同步或已下线，本次无法提供其字段契约）"
            if no_columns else "")
        all_missing = len(no_columns) == len(payloads)
        return {
            "status": "failed" if all_missing else "partial" if no_columns else "success",
            "success": not all_missing,
            "mode": "table_contract",
            "tables": entries,
            "contract_rules": payloads[0].get("contract_rules", ""),
            "metadata": {
                "tool_name": self.tool_name,
                "operation": "describe_table",
                "tables": [t for t, _ in resolved],
                "missing_structure_tables": no_columns,
            },
            "summary": "已读取表契约：" + "；".join(
                f"{p['table']} {p['column_count']} 列" for p in payloads) + missing_note,
        }

    def _failed(self, stage: str, summary: str, **meta: Any) -> Dict[str, Any]:
        """UDF 失败结果：未获得数据用 data=None，不与合法零行([])混淆。

        不回显模型刚提交的 SQL（它自己有）；审计仍走各调用点自己的 _audit，
        审计列沿用 ok/rejected/error，这里只管模型可见面。
        """
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "metadata": {"tool_name": self.tool_name, "failed_stage": stage, **meta},
            "summary": summary,
        }

    @staticmethod
    def _visible_error(exc: Exception) -> str:
        """模型可见的失败原因：只保留纠错所需的信息，连接信息与凭据一律不进结果。

        语句被服务端拒绝（SQLSTATE 42 语法/名称解析、22 数据格式）时消息只含 SQL 标识符
        与原因，是模型自愈所需，保留；认证、连接、资源、内部错误只给类别；完整异常只进日志。
        """
        sqlstate = str(getattr(exc, "sqlstate", "") or "")
        if sqlstate[:2] in {"42", "22"}:
            return f"{type(exc).__name__}: {exc}"[:300]
        if isinstance(exc, RuntimeError) and str(exc).startswith("OPS_MART_DATABASE_URL"):
            return "数据源连接未配置（OPS_MART_DATABASE_URL 缺失），查询未执行"
        return describe_query_failure(exc)

    def _mart_dsn(self) -> str:
        import os
        dsn = os.getenv("OPS_MART_DATABASE_URL", "")
        if not dsn:
            raise RuntimeError("OPS_MART_DATABASE_URL 未配置（agent_reader 只读连接）")
        return dsn

    @staticmethod
    def _schema_of(table: str) -> Optional[str]:
        """Resolve which schema a whitelisted table lives in (None = not allowed)."""
        if table in MART_TABLE_SET:
            return "jiangsu_mart"
        if table in ODS_TABLE_SET:
            return "jiangsu_ods"
        return None

    async def _connect(self):
        """Read-only connection; search_path exposes mart and ODS fallback tables."""
        return await asyncpg.connect(
            self._mart_dsn(),
            server_settings={"search_path": "jiangsu_mart,jiangsu_ods"},
        )

    async def _table_catalog(self, context: Optional["ExecutionContext"]) -> Dict[str, Any]:
        """describe_table='tables'：一次返回全量白名单目录（表名+中文速查），错误即目录的前置入口。"""
        started = time.monotonic()

        def _block(names: List[str]) -> str:
            return "\n".join(
                f"- {name}（{TABLE_GUIDES[name]}）" if name in TABLE_GUIDES else f"- {name}"
                for name in names
            )

        payload = {
            "status": "success",
            "success": True,
            "metadata": {
                "tool_name": self.tool_name,
                "operation": "catalog",
                "table_count": len(MART_TABLES) + len(ODS_TABLES),
            },
            "data": {
                "jiangsu_mart": {
                    "count": len(MART_TABLES),
                    "tables": _block(MART_TABLES),
                },
                "jiangsu_ods": {
                    "count": len(ODS_TABLES),
                    "tables": _block(ODS_TABLES),
                },
            },
            "summary": (
                f"白名单共 {len(MART_TABLES) + len(ODS_TABLES)} 张表："
                f"jiangsu_mart 派生契约层 {len(MART_TABLES)} 张、"
                f"jiangsu_ods 兜底层 {len(ODS_TABLES)} 张（表名+中文速查）；"
                "列结构与该表完整契约说明用 describe_table='表名' 按需取；"
                "带 * 的低频表只给用途，用前先 describe_table 取列结构；"
                "整份契约可用 read_file 读同目录 contract.txt。"
            ),
        }
        await self._audit(
            context, None, 0, "ok", None, False,
            int((time.monotonic() - started) * 1000),
            describe_table="tables", dataset="catalog",
        )
        return payload

    @staticmethod
    def _unknown_table_summary(name: str) -> str:
        """未知表的错误即目录：给相近表名并指向 'tables' 目录，不倾倒整份白名单。"""
        close = get_close_matches(name.lower(), MART_TABLES + ODS_TABLES, n=3, cutoff=0.4)
        hints = [f"相近表名: {', '.join(close)}"] if close else []
        hints.append("describe_table='tables' 返回全部白名单表目录（表名+中文速查）")
        return f"表 {name} 不在白名单中。" + "；".join(hints) + "。"

    def _disallowed_table_hint(self, sql: str) -> str:
        """SQL 引用了非白名单表时给相近表名与目录入口，让模型同一轮自纠。失败静默。"""
        try:
            disallowed = self.sql_validator.disallowed_tables(sql)
        except Exception:  # noqa: BLE001
            return ""
        if not disallowed:
            return ""
        close: List[str] = []
        for name in disallowed:
            close.extend(get_close_matches(name.lower(), MART_TABLES + ODS_TABLES, n=2, cutoff=0.4))
        hint = f"非白名单表: {', '.join(disallowed)}。"
        if close:
            hint += f" 相近表名: {', '.join(sorted(set(close)))}；"
        return f" {hint} describe_table='tables' 可取全量目录。"

    async def _describe_table(self, table: str, schema: str = "jiangsu_mart") -> Dict[str, Any]:
        conn = await self._connect()
        try:
            rows = await conn.fetch(
                """SELECT column_name, data_type
                   FROM information_schema.columns
                   WHERE table_schema=$2 AND table_name=$1
                   ORDER BY ordinal_position""",
                table, schema,
            )
            columns = [
                {"name": r["column_name"], "type": r["data_type"]}
                for r in rows
                # ODS 同步内部列（_src_incremental/_sync_batch/_synced_at）不是业务字段，
                # 且 _synced_at 只在首插时写入，露出来会误导"数据新鲜度"判断。
                if not r["column_name"].startswith("_")
            ]
            semantic = dataset_metadata(table) or {}
            # 只带非空语义字段：结果契约明确禁止"为统一而返回空字段"
            semantic_context = {
                "query_role": "schema_introspection",
                "official_metric_calculation": False,
                "layer": "mart" if schema == "jiangsu_mart" else "ods_fallback",
            }
            for key in ("dataset", "cube", "grain", "applicability",
                        "source_window", "limitations", "registry_version"):
                value = semantic.get(key)
                if value:
                    semantic_context[key] = value
            payload = {
                "status": "success",
                "success": True,
                "table": table,
                "schema": schema,
                "column_count": len(columns),
                # 结构查询按结果契约不返回行数据（schema_introspection）。
                "metadata": {
                    "tool_name": self.tool_name,
                    "operation": "describe_table",
                    "table": table,
                    "schema": schema,
                    "column_count": len(columns),
                },
                # 紧凑格式 "列名:类型"，一列一条；比 {name,type} 对象省约一半体积
                "columns": [f"{c['name']}:{c['type']}" for c in columns],
                # 该表完整契约说明（口径/注意事项/实体分层），按表返回，不再整块内联进工具描述。
                "contract": TABLE_CONTRACTS.get(table, ""),
                # 契约全局规则（总则/路由边界/SQL 方言），随契约返回，模型不必 read_file 全文。
                "contract_rules": _trim_text(
                    CONTRACT_RULES + ("\n" + ODS_CONTRACT_RULES if ODS_CONTRACT_RULES else ""),
                    1600,
                ),
                "semantic_context": semantic_context,
                "summary": f"{table} 共 {len(columns)} 列，按 {schema} 引用（含该表契约说明与语义限制）。",
            }
            contract_errors = validate_result("schema_introspection", payload)
            if contract_errors:
                logger.warning("jiangsu_schema_result_contract_violation", errors=contract_errors)
            return payload
        finally:
            await conn.close()

    async def _execute_sql(
        self, sql: str, limit: int, context: Optional["ExecutionContext"]
    ) -> Dict[str, Any]:
        started = time.monotonic()
        conn = None
        status = "ok"
        error = None
        row_count = 0
        truncated = False
        data_as_of = None
        try:
            sql = self.sql_validator.normalize_sql(sql)
            is_valid, error_msg = self.sql_validator.validate(sql)
            if not is_valid:
                status = "rejected"
                error = error_msg
                # 被拒绝的语句没有执行：data 用 null，不能让空列表被读成“查到了 0 行”。
                return self._failed(
                    "参数校验",
                    f"SQL验证失败: {error_msg}{self._disallowed_table_hint(sql)}；查询未执行",
                )

            # 行数上限用外层包裹强制，不依赖LLM写LIMIT；多取一行用于判定是否被截断
            safe_sql = f"SELECT * FROM ({sql.rstrip('; ')}) AS _mart_query LIMIT {limit + 1}"

            conn = await self._connect()
            rows = await conn.fetch(safe_sql)
            truncated = len(rows) > limit
            results = [dict(r) for r in rows[:limit]]
            row_count = len(results)
            datasets = self._datasets_from_sql(sql)
            ods_tables = self._ods_tables_from_sql(sql)
            semantic_entries = [dataset_metadata(table) for table in datasets]
            primary_semantic = semantic_entries[0] if semantic_entries else {}
            time_column = self._freshness_column(datasets[0]) if datasets else None
            if time_column:
                data_as_of = await conn.fetchval(
                    f"SELECT max({time_column})::text FROM jiangsu_mart.{datasets[0]}"
                )
            elif ods_tables:
                data_as_of = await self._ods_data_as_of(conn, ods_tables)
            quality_checks = await self._quality_checks(conn, datasets + ods_tables)
            quality_status = self._quality_status_from_checks(quality_checks)

            sample_data = results
            file_path = None
            if context and len(results) > 24:
                columns = list(results[0].keys()) if results else []
                file_path = context.save_data(
                    data=results,
                    schema="sql_query_result",
                    metadata={"database": "jiangsu_mart", "sql": sql,
                              "row_count": len(results), "columns": columns,
                              "semantic_registry_version": primary_semantic.get("registry_version", 0),
                              "quality_status": quality_status},
                )
                sample_data = results[:12] + results[-12:]

            payload = {
                # 显式状态：零行是执行完成后的合法结果（empty）；统计零值仍是有行的 success。
                "status": "empty" if not results else "success",
                "success": True,
                "data": sample_data,
                "metadata": {
                    "tool_name": self.tool_name,
                    "row_count": len(results),
                    "sample_count": len(sample_data),
                    "truncated": truncated,
                    "limit": limit,
                    "quality_status": quality_status,
                    "data_as_of": data_as_of,
                },
                "file_path": file_path,
                "count": len(results),
                "sample_count": len(sample_data),
                "limit": limit,
                "truncated": truncated,
                "data_as_of": data_as_of,
                "quality_status": quality_status,
                "semantic_context": {
                    "query_role": "field_evidence",
                    "official_metric_calculation": False,
                    "datasets": datasets,
                    "ods_tables": ods_tables,
                    "layer": "ods_fallback" if ods_tables and not datasets else "mart",
                    "dataset": primary_semantic.get("dataset"),
                    "cube": primary_semantic.get("cube"),
                    "grain": primary_semantic.get("grain"),
                    "applicability": primary_semantic.get("applicability"),
                    "source_window": primary_semantic.get("source_window"),
                    "data_as_of": data_as_of,
                    "limitations": primary_semantic.get("limitations", []),
                    "registry_version": primary_semantic.get("registry_version", 0),
                    "quality_checks": quality_checks,
                    "quality_guidance": quality_guidance(quality_status),
                    "interpretation": (
                        "此结果用于字段级取证；官方汇总指标应优先使用 jiangsu_query_metrics。"
                        if not (ods_tables and not datasets)
                        else "此结果为 ODS 原始层兜底查询，字段为平台原值、无业务口径加工；"
                             "汇总口径问题请优先用 mart/dim 表或 jiangsu_query_metrics。"
                    ),
                },
                "summary": (
                    ("查询完成，当前条件匹配 0 行" if not results else f"返回 {len(results)} 行")
                    + f"（数据截至 {data_as_of or '未知'}，质量状态：{quality_status}）"
                    + (f"；已达返回上限 {limit} 行，结果被截断，匹配行数更多" if truncated else "")
                    + (f"；完整结果已保存为会话资源（见 file_path），此处仅展示首尾 {len(sample_data)} 条样本"
                       if file_path else "")
                ),
            }
            contract_errors = validate_result("evidence_sql", payload)
            if contract_errors:
                logger.warning("jiangsu_sql_result_contract_violation", errors=contract_errors)
            return payload
        except Exception as exc:  # noqa: BLE001
            status = "error"
            error = f"{type(exc).__name__}: {exc}"
            logger.warning("jiangsu_mart_sql_failed", error=error)
            reason = self._visible_error(exc)
            hint = await self._schema_hint_for_error(exc, sql)
            return self._failed(
                "sql_execution",
                f"查询失败：{reason}，本次未获得数据。{hint}",
                reason=reason,
            )
        finally:
            if conn is not None:
                await conn.close()
            await self._audit(
                context, sql, row_count, status, error, truncated,
                int((time.monotonic() - started) * 1000),
            )

    @staticmethod
    def _referenced_tables(sql: str) -> List[str]:
        """Table names referenced after FROM/JOIN, schema qualifier stripped."""
        found: List[str] = []
        for match in re.finditer(
            r"(?:from|join)\s+(?:jiangsu_(?:mart|ods)\s*\.\s*)?\"?([a-zA-Z_][\w]*)\"?",
            sql,
            re.IGNORECASE,
        ):
            table = match.group(1).lower()
            if table in {"jiangsu_mart", "jiangsu_ods"}:
                continue
            if table not in found:
                found.append(table)
        return found

    @classmethod
    def _datasets_from_sql(cls, sql: str) -> List[str]:
        return [t for t in cls._referenced_tables(sql) if t in MART_TABLE_SET]

    @classmethod
    def _ods_tables_from_sql(cls, sql: str) -> List[str]:
        return [t for t in cls._referenced_tables(sql) if t in ODS_TABLE_SET]

    @staticmethod
    async def _ods_data_as_of(conn, tables: List[str]) -> Optional[str]:
        """ODS 兜底表的数据时点 = 最近一次成功同步完成时间。

        ODS 表的 _synced_at 只在首次 INSERT 写入、upsert 冲突不刷新，不能用来判断新鲜度；
        心跳表 sync_watermark.updated_at 才是每轮同步刷新的时间。
        """
        try:
            ts = await conn.fetchval(
                """SELECT max(updated_at)::text FROM jiangsu_sync.sync_watermark
                   WHERE table_name = ANY($1::text[]) AND last_status = 'ok'""",
                tables,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("jiangsu_ods_data_as_of_unavailable", error=str(exc))
            return None
        return ts

    @staticmethod
    def _freshness_column(table: str) -> Optional[str]:
        if table in {"mart_work_order_analysis", "mart_routine_order_analysis",
                     "mart_alarm_event_analysis",
                     "mart_station_device_health", "mart_station_daily_profile"}:
            return "refreshed_at"
        return "synced_at"

    @staticmethod
    async def _quality_checks(conn, datasets: List[str]) -> List[Dict[str, str]]:
        if not datasets:
            return []
        try:
            rows = await conn.fetch(
                """
                SELECT DISTINCT ON (table_name, check_name) table_name, check_name, status, detail
                FROM jiangsu_sync.dq_results
                WHERE table_name = ANY($1::text[])
                ORDER BY table_name, check_name, checked_at DESC
                """,
                datasets,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("jiangsu_mart_quality_checks_unavailable", error=str(exc))
            return []
        return [
            {"table": row["table_name"], "check": row["check_name"],
             "status": row["status"], "detail": row["detail"]}
            for row in rows
        ]

    @staticmethod
    def _quality_status_from_checks(checks: List[Dict[str, str]]) -> str:
        if not checks:
            return "unknown"
        statuses = {item["status"] for item in checks}
        if "FAIL" in statuses:
            return "blocked"
        if "WARN" in statuses:
            return "degraded"
        return "ok"

    async def _schema_hint_for_error(self, exc: Exception, sql: str) -> str:
        """列/表不存在时附上相关白名单表的实际列结构，让模型在同一轮自纠，
        避免再花一轮迭代调 describe_table。失败静默，不影响原始错误返回。"""
        try:
            import asyncpg.exceptions as _pgexc
            if not isinstance(exc, (_pgexc.UndefinedColumnError, _pgexc.UndefinedTableError)):
                return ""
            candidates: List[str] = [
                t for t in self._referenced_tables(sql) if self._schema_of(t)
            ]
            if not candidates:
                if isinstance(exc, _pgexc.UndefinedTableError):
                    return f" 提示: 表不在白名单。允许: {', '.join(MART_TABLES + ODS_TABLES)}"
                return ""
            conn = await self._connect()
            try:
                hints = []
                for table in candidates[:3]:
                    rows = await conn.fetch(
                        """SELECT column_name, data_type FROM information_schema.columns
                           WHERE table_schema=$2 AND table_name=$1
                           ORDER BY ordinal_position""",
                        table, self._schema_of(table),
                    )
                    cols = ", ".join(f"{r['column_name']} {r['data_type']}" for r in rows)
                    hints.append(f"{table}({cols})")
                text = " | ".join(hints)
                return " 可用列结构: " + (text[:1500] + "…" if len(text) > 1500 else text)
            finally:
                await conn.close()
        except Exception as exc:  # noqa: BLE001
            # 提示取不到不影响原始错误返回，但留一条日志，便于排查"为什么没给出可用列结构"。
            logger.info("jiangsu_mart_schema_hint_failed", error_type=type(exc).__name__)
            return ""

    async def _audit(self, context, sql, row_count, status, error, truncated, duration_ms,
                     describe_table: Optional[str] = None,
                     dataset: Optional[str] = None) -> None:
        """Best-effort 审计；失败只记日志不影响查询。

        describe_table 调用同样入库（params 记表名而非 SQL），否则"按需取列结构"
        这条路径的调用频率无从统计。
        """
        try:
            import json
            import os
            app_dsn = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
            if not app_dsn:
                return
            session_id = getattr(context, "session_id", None) if context else None
            if dataset is None:
                dataset = (
                    "jiangsu_mart"
                    if self._datasets_from_sql(sql or "")
                    or not self._ods_tables_from_sql(sql or "")
                    else "jiangsu_ods"
                )
            params = (
                {"describe_table": describe_table, "status": status}
                if describe_table
                else {"sql": (sql or "")[:4000], "status": status}
            )
            conn = await asyncpg.connect(app_dsn)
            try:
                await conn.execute(
                    """INSERT INTO jiangsu_sync.query_audit
                       (user_id, agent_mode, tool, dataset, params, rows_returned,
                        truncated, duration_ms, error)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
                    str(getattr(context, "user_id", "") or "") if context else "",
                    str(getattr(context, "agent_mode", "") or "") if context else "",
                    self.tool_name,
                    dataset,
                    json.dumps(params, ensure_ascii=False),
                    row_count,
                    truncated,
                    duration_ms,
                    error,
                )
                _ = session_id
            finally:
                await conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("jiangsu_mart_audit_failed", error=str(exc))
