# -*- coding: utf-8 -*-
"""江苏运维源库直查契约与工具。

唯一表清单来源是 ``projects/jiangsu-ops/data-ops/sync/generated/access_policy.json``。
本模块不继承共享 ``OPS_SQL_TABLES``，也不把本地 ODS 作为查询失败后的回退。

路由和预算检查是共享 SELECT-only 校验之外的保守词法门禁，而不是完整 T-SQL
解析器或数据库权限边界；部署仍必须使用源库只读账号。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import asyncpg
import pyodbc
import structlog

from app.tools.query.execute_sql_query.tool import (
    ExecuteOpsSQLQueryTool,
    OpsSQLContract,
    SQLQueryOverloadError,
    SQLQueryTimeoutError,
)
from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

POLICY_PATH = resolve_agent_path(
    "projects/jiangsu-ops/data-ops/sync/generated/access_policy.json"
)
SUPPORTED_SOURCE_DATABASES = (
    "opa_product_data",
    "air_province_data",
    "air_province_bsd",
)
_SOURCE_POLICIES = {"source_only", "hybrid"}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SQL_IDENTIFIER = r'(?:\[[^\]]+\]|"[A-Za-z_][A-Za-z0-9_]*"|[A-Za-z_][A-Za-z0-9_]*)'
_RELATION_RE = re.compile(
    rf"\b(?:FROM|JOIN)\s+(?!\()(?P<relation>{_SQL_IDENTIFIER}"
    rf"(?:\s*\.\s*{_SQL_IDENTIFIER}){{0,3}})",
    re.IGNORECASE,
)
_DESCRIBE_RELATION_RE = re.compile(
    rf"^\s*({_SQL_IDENTIFIER}(?:\s*\.\s*{_SQL_IDENTIFIER}){{0,3}})\s*$",
    re.IGNORECASE,
)
_ALIAS_RESERVED = {
    "on", "where", "group", "order", "having", "union", "except", "intersect",
    "left", "right", "full", "inner", "outer", "cross", "join", "option", "for",
    "with", "pivot", "unpivot", "tablesampler", "apply",
}
_COLUMN_METADATA_FIELDS = (
    "COLUMN_NAME",
    "DATA_TYPE",
    "CHARACTER_MAXIMUM_LENGTH",
    "IS_NULLABLE",
    "COLUMN_DEFAULT",
    "TABLE_SCHEMA",
)


class JiangsuSourceContractError(RuntimeError):
    """策略缺失或歧义；构建工具时必须 fail closed。"""


class _QueryRejected(ValueError):
    """在访问源库之前发生的可自愈拒绝。"""


@dataclass
class JiangsuOpsSQLContract(OpsSQLContract):
    """共享契约加江苏源库路由元数据。"""

    table_routes: Dict[str, str] = field(default_factory=dict)
    source_tables: Dict[str, str] = field(default_factory=dict)
    table_entries: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    allowed_databases: List[str] = field(default_factory=list)
    default_database: str = ""


@dataclass(frozen=True)
class _TableReference:
    parts: Tuple[str, ...]
    alias: Optional[str] = None

    @property
    def bare(self) -> str:
        return self.parts[-1].casefold()

    @property
    def schema(self) -> Optional[str]:
        return self.parts[-2].casefold() if len(self.parts) == 2 else None


def _load_policy() -> Dict[str, Any]:
    """读取编译后的策略；缺失/损坏不得被解释为空白名单或默认清单。"""
    try:
        with open(POLICY_PATH, encoding="utf-8-sig") as fh:
            policy = json.load(fh)
    except (OSError, ValueError) as exc:
        raise JiangsuSourceContractError(
            f"江苏源库访问策略不可读: {POLICY_PATH}: {exc}"
        ) from exc
    if not isinstance(policy, dict):
        raise JiangsuSourceContractError("江苏源库访问策略顶层必须是 JSON object")
    return policy


def _valid_identifier(value: Any, label: str) -> str:
    name = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(name):
        raise JiangsuSourceContractError(f"{label} 不是合法 SQL Server 标识符: {value!r}")
    return name


def _split_source_table(value: Any, logical: str) -> Tuple[str, str, str]:
    raw = str(value or "").strip()
    parts = [part.strip() for part in raw.split(".")]
    if len(parts) == 1:
        schema = "dbo"
    elif len(parts) == 2:
        schema = _valid_identifier(parts[0], f"{logical}.source_table schema")
    else:
        raise JiangsuSourceContractError(
            f"{logical}.source_table 只能是 table 或 schema.table: {value!r}"
        )
    bare = _valid_identifier(parts[-1], f"{logical}.source_table")
    return schema, bare, f"{schema}.{bare}"


def _is_shard(logical: str, source_bare: str, entry: Dict[str, Any]) -> bool:
    category = str(entry.get("category") or "").casefold()
    if category in {"station_alarm_shard", "station_env_shard"}:
        return True
    # qc_his_*_2026 是单张年度表，不是分片；绝不能按年份后缀排除。
    # 只有“年份 + 站点代码”的告警/环境监测物理分片在此收窄排除。
    candidates = (logical.casefold(), source_bare.casefold())
    station_shard = re.compile(r"^(?:alarmlog|integrated_h)_\d{4}_\d{4}[a-z]$")
    return any(station_shard.fullmatch(name) for name in candidates)


def _is_source_entry(entry: Dict[str, Any]) -> bool:
    if entry.get("policy") not in _SOURCE_POLICIES:
        return False
    origin = str(entry.get("origin") or "sql_server").casefold()
    if origin not in {"sql_server", "sqlserver"}:
        return False
    # 兼容早期/外部编译器显式给出的本地或观测标记。
    if entry.get("local_only") is True or entry.get("observation_only") is True:
        return False
    return True


def _requires_filter(entry: Dict[str, Any]) -> bool:
    return entry.get("requires_filter") is True or entry.get("query_requires_filter") is True


def _string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or any(not isinstance(v, str) for v in value):
        raise JiangsuSourceContractError("business_keys/time_fields 必须是字符串列表")
    return [item.strip() for item in value if item.strip()]


def _policy_note(entry: Dict[str, Any]) -> str:
    keys = _string_list(entry.get("business_keys"))
    times = _string_list(entry.get("time_fields"))
    parts = [
        f"策略：{entry['policy']}",
        f"类别：{entry.get('category') or '未登记'}",
        "业务键：" + ("、".join(keys) if keys else "未登记"),
        "时间字段：" + ("、".join(times) if times else "未登记"),
        "注释：" + (str(entry.get("note") or "").strip() or "无"),
    ]
    if _requires_filter(entry):
        parts.append("查询预算：WHERE 必须引用该表已登记的业务键或时间字段")
    return "；".join(parts) + "。"


def _one_sentence(entry: Dict[str, Any]) -> str:
    note = str(entry.get("note") or "").strip()
    if note:
        sentence = re.split(r"[。；\n]", note, maxsplit=1)[0].strip()
    else:
        sentence = str(entry.get("category") or "源库原始事实").strip()
    return (sentence[:117] + "…") if len(sentence) > 118 else sentence


def _declared_default_database(policy: Dict[str, Any]) -> Optional[str]:
    for key in (
        "source_query_default_database",
        "default_source_database",
        "default_source_db",
    ):
        if policy.get(key):
            return str(policy[key]).strip()
    source_query = policy.get("source_query")
    if isinstance(source_query, dict):
        for key in ("default_database", "default_source_db", "default_source_database"):
            if source_query.get(key):
                return str(source_query[key]).strip()
    return None


def build_jiangsu_ops_contract() -> JiangsuOpsSQLContract:
    """从江苏编译策略构建源库契约，不回退任何共享默认表清单。

    未显式声明默认库时，使用策略白名单首个有效条目的源库；该值仍完全由
    策略顺序决定，并在每次 SQL 有表引用时被自动路由结果覆盖。
    """
    policy = _load_policy()
    if policy.get("project") not in (None, "jiangsu-ops"):
        raise JiangsuSourceContractError(
            f"策略项目不是 jiangsu-ops: {policy.get('project')!r}"
        )
    raw_tables = policy.get("tables")
    whitelist = policy.get("source_query_whitelist")
    if not isinstance(raw_tables, dict) or not raw_tables:
        raise JiangsuSourceContractError("策略缺少非空 tables 映射")
    if not isinstance(whitelist, list) or not whitelist:
        raise JiangsuSourceContractError("策略缺少非空 source_query_whitelist")

    tables: Dict[str, Dict[str, Any]] = {}
    for raw_logical, entry in raw_tables.items():
        logical = str(raw_logical).strip().casefold()
        _valid_identifier(logical, "逻辑表名")
        if logical in tables:
            raise JiangsuSourceContractError(f"逻辑表名大小写重复: {raw_logical}")
        if not isinstance(entry, dict):
            raise JiangsuSourceContractError(f"策略条目必须是 object: {raw_logical}")
        tables[logical] = entry

    allowed: List[str] = []
    table_notes: Dict[str, str] = {}
    routes: Dict[str, str] = {}
    source_tables: Dict[str, str] = {}
    entries: Dict[str, Dict[str, Any]] = {}
    databases: List[str] = []

    for raw_logical in whitelist:
        logical = str(raw_logical).strip().casefold()
        entry = tables.get(logical)
        if entry is None:
            raise JiangsuSourceContractError(f"白名单条目未登记 tables 映射: {raw_logical}")
        if not _is_source_entry(entry):
            continue
        schema, source_bare, qualified = _split_source_table(
            entry.get("source_table"), logical
        )
        if _is_shard(logical, source_bare, entry):
            continue
        source_db = entry.get("source_db")
        source_database = entry.get("source_database")
        if source_db and source_database:
            if str(source_db).strip().casefold() != str(source_database).strip().casefold():
                raise JiangsuSourceContractError(
                    f"{logical} 的 source_db/source_database 映射冲突: "
                    f"{source_db!r} vs {source_database!r}"
                )
        raw_database = source_db or source_database
        database = _valid_identifier(raw_database, f"{logical}.source_db")
        if database not in SUPPORTED_SOURCE_DATABASES:
            raise JiangsuSourceContractError(
                f"{logical} 映射到未支持的江苏源库: {database}"
            )
        key = source_bare.casefold()
        previous = entries.get(key)
        if previous is not None:
            same_physical = (
                previous["database"] == database
                and previous["source_table"].casefold() == qualified.casefold()
            )
            if not same_physical:
                raise JiangsuSourceContractError(
                    f"物理表名 {source_bare} 存在跨库或跨 schema 路由歧义: "
                    f"{previous['database']}.{previous['source_table']} 与 "
                    f"{database}.{qualified}"
                )
            # 同一物理表的重复逻辑登记不重复暴露，也不覆盖第一条业务说明。
            continue

        normalized = dict(entry)
        normalized.update(
            {
                "logical_table": logical,
                "database": database,
                "source_schema": schema,
                "source_bare": source_bare,
                "source_table": qualified,
                "business_keys": _string_list(entry.get("business_keys")),
                "time_fields": _string_list(entry.get("time_fields")),
                "requires_filter": _requires_filter(entry),
            }
        )
        if normalized["requires_filter"] and not (
            normalized["business_keys"] or normalized["time_fields"]
        ):
            raise JiangsuSourceContractError(
                f"{logical} 标记 requires_filter 但未登记业务键或时间字段"
            )
        allowed.append(source_bare)
        entries[key] = normalized
        routes[key] = database
        source_tables[key] = qualified
        table_notes[key] = _policy_note(normalized)
        if database not in databases:
            databases.append(database)

    if not allowed:
        raise JiangsuSourceContractError("策略未产生任何可直查的非分片源表")

    default_database = _declared_default_database(policy) or entries[
        next(iter(entries))
    ]["database"]
    if default_database not in databases:
        raise JiangsuSourceContractError(
            f"策略默认源库 {default_database!r} 不在实际源库集合 {databases!r}"
        )

    database_text = "、".join(databases)
    schema_description = (
        "江苏运维 SQL Server 源库受控直查（原始事实权威入口）。"
        "工单/任务项/人员/设备等原始事实的存在性、类型、状态、单号清单、字段级核对、"
        "本地窗口外历史优先用本工具；按站点/城市/类型的聚合统计优先本地 mart/Cube"
        "（如 mart_routine_order_analysis 的 station_type_name/workflow_status_cn）。"
        "源库白名单不含 bsd_station 等维度表，站点类型/城市过滤不要在源库 join 维度表；"
        "源库与本地 mart 不一致时，原始量以源库为准。"
        "describe_table='tables' 返回按库分组的"
        "紧凑白名单索引且不访问源库；describe_table='表名' 只返回白名单表字段和业务注记，"
        "不返回样例行；sql 只允许 SELECT。裸表名和 schema.表名均可，大小写不敏感。"
        f"实际源库：{database_text}。省略 database 时按涉及表自动路由到唯一源库；"
        f"仅无表表达式使用策略默认库 {default_database}。用户指定 database 必须与路由一致。"
        "禁止多库 JOIN/UNION、三段式 database.schema.table 或四段式引用；"
        "禁止 information_schema 表名发现式查询，先调用 describe_table='tables'。"
        "策略标记 requires_filter/query_requires_filter 的大表必须在 WHERE 中使用其业务键"
        "或时间字段；校验失败时按错误提示补过滤后重试。最大返回 1000 行，truncated=true "
        "或 coverage_status=row_limit_hit 时不得当作完整结果。空结果 success=true、行数 0、"
        "coverage_status=complete；权限/网络/超时等失败 success=false、coverage_status=failed，"
        "绝不回退本地 ODS。SQL Server 中文字符串使用 N 前缀，行数限制使用 TOP 而非 LIMIT。"
        "工具门禁不替代源库只读账号和数据库侧权限。"
    )
    return JiangsuOpsSQLContract(
        allowed_tables=allowed,
        schema_description=schema_description,
        table_notes=table_notes,
        data_source_label="source_sqlserver",
        table_routes=routes,
        source_tables=source_tables,
        table_entries=entries,
        allowed_databases=databases,
        default_database=default_database,
    )


def _clean_identifier(value: str) -> str:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    elif value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    return value


def _mask_sql(sql: str) -> str:
    """等长遮蔽字符串与注释，避免其中的 FROM/WHERE/字段名误导词法门禁。"""
    chars = list(sql)
    length = len(chars)
    index = 0
    while index < length:
        if chars[index] == "'":
            chars[index] = " "
            index += 1
            while index < length:
                if chars[index] == "'":
                    chars[index] = " "
                    if index + 1 < length and chars[index + 1] == "'":
                        chars[index + 1] = " "
                        index += 2
                        continue
                    index += 1
                    break
                chars[index] = " "
                index += 1
            continue
        if chars[index] == "-" and index + 1 < length and chars[index + 1] == "-":
            while index < length and chars[index] not in "\r\n":
                chars[index] = " "
                index += 1
            continue
        if chars[index] == "/" and index + 1 < length and chars[index + 1] == "*":
            chars[index] = chars[index + 1] = " "
            index += 2
            while index < length:
                if chars[index] == "*" and index + 1 < length and chars[index + 1] == "/":
                    chars[index] = chars[index + 1] = " "
                    index += 2
                    break
                if chars[index] not in "\r\n":
                    chars[index] = " "
                index += 1
            continue
        index += 1
    return "".join(chars)


def _cte_names(masked_sql: str) -> set[str]:
    return {
        _clean_identifier(match.group(1)).casefold()
        for match in re.finditer(
            rf"(?:\bWITH|,)\s*({_SQL_IDENTIFIER})\s+AS\s*\(",
            masked_sql,
            re.IGNORECASE,
        )
    }


def _table_references(sql: str) -> Tuple[List[_TableReference], str]:
    masked = _mask_sql(sql)
    # EXTRACT(HOUR FROM value) 的 FROM 不是关系引用。
    masked = re.sub(
        r"\b(EXTRACT\s*\(\s*\w+\s+)FROM\b",
        lambda match: match.group(1) + "    ",
        masked,
        flags=re.IGNORECASE,
    )
    references: List[_TableReference] = []
    for match in _RELATION_RE.finditer(masked):
        raw_relation = match.group("relation")
        parts = tuple(
            _clean_identifier(part)
            for part in re.split(r"\s*\.\s*", raw_relation)
        )
        tail = masked[match.end():]
        if len(parts) == 1 and parts[0].casefold() == "openjson" and tail.lstrip().startswith("("):
            continue
        alias_match = re.match(rf"\s+(?:AS\s+)?({_SQL_IDENTIFIER})", tail, re.IGNORECASE)
        alias = None
        if alias_match:
            candidate = _clean_identifier(alias_match.group(1))
            if candidate.casefold() not in _ALIAS_RESERVED:
                alias = candidate
        references.append(_TableReference(parts=parts, alias=alias))
    return references, masked


def _redact_sensitive(value: Any, limit: int = 4000) -> str:
    text = str(value or "")
    text = re.sub(
        r"(?i)\b(pwd|password|uid|user\s+id)\s*=\s*[^;\s]+",
        lambda match: match.group(1) + "=<redacted>",
        text,
    )
    text = re.sub(r"(?i)(https?://)[^/@\s]+:[^/@\s]+@", r"\1<redacted>@", text)
    return text[:limit]


# 共享层把未分类的源库异常收敛成不带原因的失败结果；江苏审计与 error 字段仍需原因。
# 工具实例是全局单例，原因按任务隔离而不是挂在实例上。
_SOURCE_CALL_FAILURE: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "jiangsu_source_call_failure", default=None
)


def _failed_result(summary: str) -> Dict[str, Any]:
    """查询未完成：显式 failed，且不把未执行或执行失败表达成空结果。"""
    return {"status": "failed", "success": False, "data": None, "summary": summary}


class JiangsuSourceSQLQueryTool(ExecuteOpsSQLQueryTool):
    """江苏三源库自动路由、无样例 describe、预算门禁和持久化审计。"""

    def __init__(self, contract: Optional[JiangsuOpsSQLContract] = None):
        contract = contract or build_jiangsu_ops_contract()
        if not isinstance(contract, JiangsuOpsSQLContract):
            raise TypeError("江苏源库工具必须使用 build_jiangsu_ops_contract() 生成的契约")
        super().__init__(contract=contract)
        # 共享基线只接受单个 OPS 默认库；江苏契约在这里完整覆盖，避免泄漏
        # AirPollutionAnalysis/XcAiDb 或共享 OPS_SQL_TABLES。
        self.default_database = contract.default_database
        self.allowed_databases = list(contract.allowed_databases)
        self.tool_name = "execute_ops_sql_query"
        properties = self.function_schema["parameters"]["properties"]
        properties["database"]["enum"] = list(self.allowed_databases)
        properties["database"]["description"] = (
            "可选；省略时按表白名单自动路由。无表表达式默认 "
            f"{self.default_database}；指定值必须与表所属库一致"
        )
        properties["describe_table"]["description"] = (
            "输入 tables 获取不访问源库的白名单索引，或输入白名单表名/schema.表名"
            "查看字段（无样例行）；与 sql 二选一"
        )

    @staticmethod
    def _require_ops_configuration():
        """无条件注册不等于允许回退：每次执行都重新检查独立 OPS 配置。"""
        from config.settings import Settings

        settings = Settings()
        if not settings.ops_sqlserver_configured:
            raise _QueryRejected(
                "江苏源库直查未配置独立 OPS SQL Server（至少缺少 OPS_SQLSERVER_HOST）；"
                "已拒绝执行，且不会回退通用 SQLSERVER 或本地 ODS。请完成只读账号配置后重试。"
            )
        return settings

    def _get_connection_string(self, database: str) -> str:
        """只构造独立 OPS 连接串；缺失配置时绝不采用共享通用连接。"""
        settings = self._require_ops_configuration()
        normalized = self._normalize_database(database)
        if normalized is None:
            raise _QueryRejected("源库连接必须指定江苏策略白名单中的 database")
        connection_string = settings.ops_sqlserver_connection_string
        if not re.search(r"\bDATABASE=[^;]+", connection_string, flags=re.IGNORECASE):
            raise RuntimeError("独立 OPS 连接串缺少 DATABASE 项，已拒绝猜测默认数据库")
        return re.sub(
            r"\bDATABASE=[^;]+",
            f"DATABASE={normalized}",
            connection_string,
            count=1,
            flags=re.IGNORECASE,
        )

    @property
    def _jiangsu_contract(self) -> JiangsuOpsSQLContract:
        return self._contract  # type: ignore[return-value]

    async def _run_database_call(self, function, database: str, *args):
        """记下会被共享层收敛掉原因的源库异常；已有专门分支的异常保持原样。"""
        try:
            return await super()._run_database_call(function, database, *args)
        except (SQLQueryTimeoutError, SQLQueryOverloadError, pyodbc.ProgrammingError):
            raise
        except Exception as exc:  # noqa: BLE001
            _SOURCE_CALL_FAILURE.set(f"{type(exc).__name__}: {exc}")
            raise

    def _normalize_database(self, database: Optional[str]) -> Optional[str]:
        if database is None:
            return None
        requested = str(database).strip()
        for allowed in self.allowed_databases:
            if requested.casefold() == allowed.casefold():
                return allowed
        raise _QueryRejected(
            f"不支持的数据库 {database!r}；江苏策略实际源库只有 "
            f"{', '.join(self.allowed_databases)}。请省略 database 自动路由，"
            "或先调用 describe_table='tables'。"
        )

    def _resolve_reference(
        self, reference: _TableReference, cte_names: Iterable[str] = ()
    ) -> Optional[str]:
        if len(reference.parts) >= 3:
            raise _QueryRejected(
                "禁止 database.schema.table 三段式及四段式跨库引用；请改用裸表名或 "
                "schema.表名，并省略 database 让工具自动路由。"
            )
        if len(reference.parts) == 2 and reference.parts[0].casefold() == "information_schema":
            raise _QueryRejected(
                "禁止 information_schema 表名发现式查询；请调用 describe_table='tables' "
                "获取白名单，再用 describe_table='表名' 查看字段。"
            )
        key = reference.bare
        if len(reference.parts) == 1 and key in set(cte_names):
            return None
        entry = self._jiangsu_contract.table_entries.get(key)
        if entry is None:
            raise _QueryRejected(
        f"表 {reference.parts[-1]} 不在江苏源库直查白名单（维度表 bsd_station/bsd_device 等在本地"
        " dim_* 层，不在源库侧）。请调用 describe_table='tables' 获取白名单；"
        "站点/设备/人员等维度过滤用本地 dim_station/dim_device/dim_person 或含维度字段的 mart 表；"
        "工单/任务项等原始事实在白名单内可直查。"
            )
        if reference.schema and reference.schema != entry["source_schema"].casefold():
            raise _QueryRejected(
                f"表 {entry['source_bare']} 的策略 schema 是 {entry['source_schema']}，"
                f"不能使用 {reference.schema}；请按 describe_table='tables' 修正。"
            )
        return key

    def _route_sql(
        self, sql: str, database: Optional[str]
    ) -> Tuple[str, List[str], List[_TableReference]]:
        requested = self._normalize_database(database)
        references, masked = _table_references(sql)
        ctes = _cte_names(masked)
        keys: List[str] = []
        routed_references: List[_TableReference] = []
        for reference in references:
            key = self._resolve_reference(reference, ctes)
            if key is not None:
                routed_references.append(reference)
                if key not in keys:
                    keys.append(key)

        # 与共享提取器交叉核对；无法可靠路由时宁可拒绝，也不能落到默认库。
        shared_names = self.sql_validator.extract_tables(sql)
        shared_keys = {
            str(name).split(".")[-1].strip("[]").casefold()
            for name in shared_names
            if not str(name).casefold().startswith("information_schema.")
        }
        unresolved = shared_keys - set(keys) - ctes
        if unresolved:
            raise _QueryRejected(
                f"无法可靠路由表引用 {', '.join(sorted(unresolved))}；请简化 SQL，"
                "使用白名单裸表名/schema.表名后重试。"
            )

        routed_databases = {
            self._jiangsu_contract.table_routes[key] for key in keys
        }
        if len(routed_databases) > 1:
            raise _QueryRejected(
                "一条语句涉及多个江苏源库，禁止跨库 JOIN/UNION: "
                + "、".join(sorted(routed_databases))
                + "。请拆成单库查询，并在应用层组合结果。"
            )
        if routed_databases:
            routed_database = next(iter(routed_databases))
            if requested is not None and requested != routed_database:
                raise _QueryRejected(
                    f"用户指定 database={requested} 与表所属源库 {routed_database} 不一致；"
                    f"请改为 {routed_database} 或省略 database 自动路由。"
                )
            return routed_database, keys, routed_references
        return requested or self.default_database, keys, routed_references

    def _route_describe(
        self, describe_table: str, database: Optional[str]
    ) -> Tuple[Optional[str], Optional[str], bool]:
        requested = self._normalize_database(database)
        raw = describe_table.strip()
        if raw.casefold() == "tables":
            return requested, None, True
        match = _DESCRIBE_RELATION_RE.fullmatch(raw)
        if not match:
            raise _QueryRejected(
                "describe_table 必须是 tables、白名单表名或 schema.表名，禁止三段式引用。"
            )
        parts = tuple(
            _clean_identifier(part)
            for part in re.split(r"\s*\.\s*", match.group(1))
        )
        key = self._resolve_reference(_TableReference(parts=parts))
        assert key is not None
        routed_database = self._jiangsu_contract.table_routes[key]
        if requested is not None and requested != routed_database:
            raise _QueryRejected(
                f"用户指定 database={requested} 与表所属源库 {routed_database} 不一致；"
                f"请改为 {routed_database} 或省略 database。"
            )
        return routed_database, key, False

    @staticmethod
    def _where_text(masked_sql: str) -> str:
        clauses = re.findall(
            r"\bWHERE\b(.*?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|"
            r"\bUNION\b|\bEXCEPT\b|\bINTERSECT\b|$)",
            masked_sql,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return "\n".join(clauses)

    @staticmethod
    def _predicate_uses_field(where_text: str, field: str, alias: Optional[str]) -> bool:
        identifier = re.escape(field)
        field_token = rf"(?:\[{identifier}\]|{identifier})(?![A-Za-z0-9_])"
        if alias:
            alias_token = rf"(?:{re.escape(alias)}|\[{re.escape(alias)}\])"
            qualified = rf"(?<![A-Za-z0-9_]){alias_token}\s*\.\s*{field_token}"
            unqualified = rf"(?<![A-Za-z0-9_.]){field_token}"
            pattern = rf"(?:{qualified}|{unqualified})"
        else:
            # 无别名时允许 表.字段/schema.表.字段；共享校验仍负责完整语句边界。
            pattern = rf"(?<![A-Za-z0-9_]){field_token}"
        return re.search(pattern, where_text, flags=re.IGNORECASE) is not None

    def _enforce_query_budget(
        self, sql: str, keys: Sequence[str], references: Sequence[_TableReference]
    ) -> None:
        normalized = sql.lstrip()
        if not re.match(r"(?i)^(?:SELECT|WITH)\b", normalized):
            return  # 交给共享 SELECT-only 校验给出准确错误。
        masked = _mask_sql(sql)
        where_text = self._where_text(masked)
        aliases: Dict[str, List[Optional[str]]] = {}
        for reference in references:
            aliases.setdefault(reference.bare, []).append(reference.alias)
        for key in keys:
            entry = self._jiangsu_contract.table_entries[key]
            if not entry["requires_filter"]:
                continue
            fields = list(entry["business_keys"]) + list(entry["time_fields"])
            table_aliases = aliases.get(key) or [None]
            matched = any(
                self._predicate_uses_field(where_text, field, alias)
                for field in fields
                for alias in table_aliases
            )
            if not where_text or not matched:
                key_hint = "、".join(entry["business_keys"]) or "未登记"
                time_hint = "、".join(entry["time_fields"]) or "未登记"
                raise _QueryRejected(
                    f"大表 {entry['source_bare']} 被策略标记为必须过滤；当前 WHERE 未引用"
                    f"该表业务键/时间字段。请增加有效过滤后重试：业务键 {key_hint}；"
                    f"时间字段 {time_hint}。例如使用业务键等值条件，或时间字段的 >= / < "
                    "有界范围；仅 TOP/limit 或其他字段条件不满足预算要求。"
                )

    def _whitelist_index(self, database: Optional[str]) -> Dict[str, Any]:
        groups: Dict[str, List[Dict[str, str]]] = {}
        for key, entry in self._jiangsu_contract.table_entries.items():
            db = entry["database"]
            if database is not None and db != database:
                continue
            groups.setdefault(db, []).append(
                {
                    "table": entry["source_bare"],
                    "policy": entry["policy"],
                    "description": _one_sentence(entry),
                }
            )
        lines = ["江苏源库白名单索引（不访问源库；真实 describe 不返回样例行）"]
        for db, items in groups.items():
            lines.append(f"[{db}]")
            lines.extend(
                f"- {item['table']} | {item['policy']} | {item['description']}"
                for item in items
            )
        count = sum(len(items) for items in groups.values())
        return {
            "status": "success",
            "success": True,
            "data": {
                "table_count": count,
                "groups": groups,
            },
            "summary": "\n".join(lines),
        }

    def _describe_table(self, table_name: str, database: str) -> Dict[str, Any]:
        """只取白名单表字段元数据；绝不执行基线的 TOP 1 样例查询。"""
        routed_database, key, is_index = self._route_describe(table_name, database)
        if is_index or key is None:
            return self._whitelist_index(database)
        assert routed_database == database
        entry = self._jiangsu_contract.table_entries[key]
        schema_literal = entry["source_schema"].replace("'", "''")
        table_literal = entry["source_bare"].replace("'", "''")
        sql = (
            "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE, "
            "COLUMN_DEFAULT, TABLE_SCHEMA FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_SCHEMA = '{schema_literal}' AND TABLE_NAME = '{table_literal}' "
            "ORDER BY ORDINAL_POSITION"
        )
        raw_columns = self._execute_query(sql, routed_database)
        columns = [
            {field: row[field] for field in _COLUMN_METADATA_FIELDS if field in row}
            for row in raw_columns
        ]
        if not columns:
            return {
                "status": "failed",
                "success": False,
                "data": None,
                "summary": (
                    f"白名单表 {entry['source_table']} 在 {routed_database} 未返回字段结构；"
                    "请核对策略映射和只读账号权限，不会回退本地 ODS。"
                ),
            }
        fields_text = "\n".join(
            f"  - {column.get('COLUMN_NAME')} ({column.get('DATA_TYPE')}"
            f"{', 可空' if column.get('IS_NULLABLE') == 'YES' else ', 非空'})"
            for column in columns
        )
        note = self._jiangsu_contract.table_notes[key]
        return {
            "status": "success",
            "success": True,
            "data": {
                "table_name": entry["source_bare"],
                "full_table_name": entry["source_table"],
                "table_schema": entry["source_schema"],
                "database": routed_database,
                "columns": columns,
                "policy": entry["policy"],
                "business_keys": entry["business_keys"],
                "time_fields": entry["time_fields"],
                "note": note,
            },
            "summary": (
                f"表名: {entry['source_table']} (源库: {routed_database})\n"
                f"字段列表:\n{fields_text}\n字段总数: {len(columns)}\n{note}"
            ),
        }

    @staticmethod
    def _result_row_count(result: Dict[str, Any]) -> int:
        metadata = result.get("metadata") or {}
        value = result.get("count", metadata.get("row_count"))
        if value is None and isinstance(result.get("data"), list):
            value = len(result["data"])
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    def _finalize_metadata(
        self,
        result: Dict[str, Any],
        database: Optional[str],
        source_keys: Sequence[str],
        is_index: bool,
        *,
        failure_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        metadata = dict(result.get("metadata") or {})
        success = result.get("success") is True
        row_count = self._result_row_count(result)
        truncated = bool(metadata.get("truncated", result.get("truncated", False)))
        if not success:
            coverage = "failed"
            truncated = False
            result["error"] = _redact_sensitive(
                result.get("error")
                or failure_reason
                or result.get("summary")
                or "源库查询失败"
            )
            result["summary"] = _redact_sensitive(result.get("summary") or result["error"])
        elif truncated:
            coverage = "row_limit_hit"
        else:
            # 包括行数 0 的真实空结果；与 failed 明确区分。
            coverage = "complete"
        if is_index:
            data_source = "jiangsu_access_policy"
            metadata_database = database
        elif database:
            data_source = f"source_sqlserver:{database}"
            metadata_database = database
        else:
            data_source = "source_sqlserver:unrouted"
            metadata_database = None
        metadata.update(
            {
                "data_source": data_source,
                "database": metadata_database,
                "queried_at": datetime.now(timezone.utc).isoformat(),
                "row_count": row_count,
                "truncated": truncated,
                "coverage_status": coverage,
                "source_tables": [
                    self._jiangsu_contract.source_tables[key] for key in source_keys
                ],
            }
        )
        result["metadata"] = metadata
        return result

    async def _audit(
        self,
        *,
        context: Optional[Any],
        database: Optional[str],
        sql: Optional[str],
        describe_table: Optional[str],
        source_keys: Sequence[str],
        rows_returned: int,
        truncated: bool,
        duration_ms: int,
        error: Optional[str],
        status: str,
        is_index: bool,
    ) -> None:
        """复用 jiangsu_sync.query_audit；审计失败只记日志，不吞源查询结果。"""
        try:
            app_dsn = os.getenv("DATABASE_URL", "").replace("+asyncpg", "")
            if not app_dsn:
                return
            dataset_database = database or ("policy" if is_index else "unrouted")
            params: Dict[str, Any] = {
                "session_id": getattr(context, "session_id", None) if context else None,
                "source_tables": [
                    self._jiangsu_contract.source_tables[key] for key in source_keys
                ],
                "status": status,
            }
            if describe_table is not None:
                params["describe_table"] = describe_table
            if sql is not None:
                params["sql"] = sql[:4000]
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
                    f"source_sqlserver:{dataset_database}",
                    json.dumps(params, ensure_ascii=False, default=str),
                    rows_returned,
                    truncated,
                    duration_ms,
                    _redact_sensitive(error) if error else None,
                )
            finally:
                await conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "jiangsu_source_audit_failed",
                error=_redact_sensitive(f"{type(exc).__name__}: {exc}", 500),
            )

    async def execute(
        self,
        context: Optional[Any] = None,
        describe_table: Optional[str] = None,
        sql: Optional[str] = None,
        database: Optional[str] = None,
        limit: Optional[int] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        _SOURCE_CALL_FAILURE.set(None)
        selected_database: Optional[str] = None
        source_keys: List[str] = []
        references: List[_TableReference] = []
        is_index = False
        status = "error"
        ops_configuration_ready = False
        logger.info(
            "jiangsu_source_query_started",
            tool=self.tool_name,
            requested_database=_redact_sensitive(database, 200) if database else None,
            describe_table=describe_table,
            session_id=getattr(context, "session_id", None) if context else None,
        )
        try:
            self._require_ops_configuration()
            ops_configuration_ready = True
            if describe_table is not None and sql is not None:
                raise _QueryRejected("describe_table 和 sql 不能同时提供，请只保留一个。")
            if describe_table is None and sql is None:
                raise _QueryRejected("请提供 describe_table='tables'、白名单表名或 SELECT sql。")
            if describe_table is not None:
                if not describe_table.strip():
                    raise _QueryRejected("describe_table 不能为空；可输入 tables 获取白名单索引。")
                selected_database, describe_key, is_index = self._route_describe(
                    describe_table, database
                )
                if describe_key is not None:
                    source_keys = [describe_key]
            else:
                selected_database, source_keys, references = self._route_sql(sql or "", database)
                self._enforce_query_budget(sql or "", source_keys, references)

            if is_index:
                result = self._whitelist_index(selected_database)
            else:
                result = await super().execute(
                    context=context,
                    describe_table=describe_table,
                    sql=sql,
                    database=selected_database,
                    limit=limit,
                    **kwargs,
                )
            status = "ok" if result.get("success") is True else "error"
        except _QueryRejected as exc:
            status = "rejected"
            result = _failed_result(str(exc))
        except Exception as exc:  # noqa: BLE001
            status = "error"
            error = _redact_sensitive(f"{type(exc).__name__}: {exc}")
            result = _failed_result(f"江苏源库查询失败: {error}；不会回退本地 ODS。")

        result = self._finalize_metadata(
            result,
            selected_database,
            source_keys,
            is_index,
            failure_reason=_SOURCE_CALL_FAILURE.get() if describe_table is None else None,
        )
        metadata = result["metadata"]
        duration_ms = int((time.monotonic() - started) * 1000)
        error = None if result.get("success") is True else str(result.get("error") or result.get("summary"))
        if ops_configuration_ready:
            await self._audit(
                context=context,
                database=selected_database,
                sql=sql,
                describe_table=describe_table,
                source_keys=source_keys,
                rows_returned=metadata["row_count"],
                truncated=metadata["truncated"],
                duration_ms=duration_ms,
                error=error,
                status=status,
                is_index=is_index,
            )
        event_payload = {
            "tool": self.tool_name,
            "database": selected_database,
            "source_tables": metadata["source_tables"],
            "duration_ms": duration_ms,
            "row_count": metadata["row_count"],
            "truncated": metadata["truncated"],
            "coverage_status": metadata["coverage_status"],
            "session_id": getattr(context, "session_id", None) if context else None,
        }
        if result.get("success") is True:
            logger.info("jiangsu_source_query_finished", **event_payload)
        else:
            logger.warning(
                "jiangsu_source_query_failed",
                **event_payload,
                error=_redact_sensitive(error, 500),
            )
        return result


__all__ = [
    "JiangsuOpsSQLContract",
    "JiangsuSourceContractError",
    "JiangsuSourceSQLQueryTool",
    "POLICY_PATH",
    "build_jiangsu_ops_contract",
]
