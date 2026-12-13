"""广东运维源库的表单类型目录（2026-12-08 运维语义治理）。

运维记录大多是"工单里的表单"：表单类型以 RuleItemTag 标识，302 种表单类型里只有 97 种
有同名物理表，其余集中存在通用宽表（Sup_RF_Common）里按 RuleItemTag 区分。模型按业务词
找记录时，缺的是"业务词 → 表单类型 → 承载表 → 过滤条件 → 列语义"这一段；此前它只能
逐表 describe 试探（12-07 莲花山管路清洗查询：46 次 describe、45 条 SQL）。

名称来源与优先级（人工确认优先）：
  1. rf_form_names.py（审核报告用的人工字典；带 * 的为待业务确认）；
  2. sup_form_profiles.yaml 的 display_name（组分网表单档案，同时提供列标签）；
  3. 源库字典 RF_RULEITEM / Sup_RF_RULEITEM（平台自维护，不在任何人工文件里）。
承载关系以源库实时数据为准（进程内缓存）：通用宽表与周期计划表的 RuleItemTag 分布。
字典/承载关系加载失败会显式写进 describe 结果与日志，不静默降级为"查不到"。

模型侧对工具结果有体积投影（session_memory：单字符串 8K、列表 24 项、单结果 24K 原文，
超出退回压缩形式），因此目录一律打包成文本块，宽表 describe 把题目项列折叠成一行。
"""

from __future__ import annotations

import difflib
import re
import threading
import time
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import structlog

from app.tools.query.execute_sql_query.tool import BaseSQLQueryTool, OpsSQLContract

logger = structlog.get_logger()

FORM_INDEX_KEYWORDS = frozenset({"forms", "表单", "表单类型", "表单目录", "表单清单"})

# 通用宽表：没有同名物理表的表单类型，数据集中在这里按 RuleItemTag 区分（一行 = 一次提交）。
DATA_CARRIERS = ("Sup_RF_Common",)
# 周期计划表：一行 = 一台设备/一个站点对一个表单类型的周期计划，PrevOrderCode/PrevDate 即"上一次"。
PLAN_CARRIERS = ("Sup_RF_RuleItemTask", "RF_RuleItemTask")
CARRIER_ROLES = {
    "Sup_RF_Common": "数据·通用宽表（按 RuleItemTag 区分表单类型）",
    "Sup_RF_RuleItemTask": "周期计划·设备级（DeviceId + RuleItemTag）",
    "RF_RuleItemTask": "周期计划·站点级（StationId + RuleItemTag）",
}
# 专用分表的三种形态（承载表判定以源库实际列与数据分布为准，见 _load_live / _carriers_of）
ROLE_PHYSICAL = "数据·专用分表"
ROLE_BY_POLLUTANT = "数据·专用分表（按监测项目拆分）"
ROLE_SHARED = "数据·共用分表（多个表单类型共用，按 RuleItemTag 区分）"
ROLE_BY_FORMTYPE = "数据·共用分表（多个表单类型共用，按 FormType 区分周期）"
ROLE_SHARED_UNTAGGED = "数据·共用分表（无 RuleItemTag 列，各周期变体的表单共用）"
FORMTYPE_COLUMN = "FormType"
# 周期计划表的收窄列：一行 = 一个站点/设备对一个表单类型的周期计划，
# CurrentOrderCode/CurrentDate 为本周期工单，PrevOrderCode/PrevDate 为上一周期工单，NextDate 为下次计划日期。
PLAN_NARROW_COLUMN = {"Sup_RF_RuleItemTask": "DeviceId", "RF_RuleItemTask": "StationId"}
PLAN_NOTE = (
    "计划表一行 = 一个站点/设备对该表单类型的周期计划：CurrentOrderCode/CurrentDate 为本周期工单，"
    "PrevOrderCode/PrevDate 为上一周期工单，NextDate 为下次计划日期"
)
WIDE_NOTE = (
    "通用宽表的题目项列是 StringN/Bool_N/TimeN/RemarkN 这类通用名，含义随表单类型变化，"
    "列语义见 column_labels_confirmed / column_labels_unconfirmed"
)
SHARED_NOTE = "这张专用分表由多个表单类型共用，查询必须带 RuleItemTag 过滤。"
FORMTYPE_NOTE = "这张分表没有 RuleItemTag 列：周期变体记在 FormType 列（取值如 Week/Month/Quarter/HalfYear/Year），查询按它过滤。"
SHARED_UNTAGGED_NOTE = (
    "这张分表没有 RuleItemTag 列：各周期变体（周/月/季/半年/年）的表单都存在同一张表里，不能按标签过滤。"
)
NO_CARRIER_NOTE = (
    "目录未发现它的数据承载表（同名表、共用分表、通用宽表、周期计划里都没有）：可能是历史类型或已停用，"
    "可在字典表核对标签。"
)
SHARED_GROUP_TITLE = "共用分表｜多个表单类型共用一张专用表，按 RuleItemTag 区分（括号内为所在表）"
NARROW_NOTE = "数据量大，务必再加 DeviceId / StationId / WorkingOrderCode 等条件收窄后再查。"
TAG_COLUMN = "RuleItemTag"
CATALOG_TTL_SECONDS = 6 * 3600
_LOAD_RETRY_SECONDS = 60
_BLOCK_CHARS = 6000
_MAX_CANDIDATES = 6
_MAX_LABELS = 60

CYCLE_LABELS = {
    "week": "每周", "biweek": "每两周", "month": "每月", "quarter": "每季度",
    "halfyear": "每半年", "half_year": "每半年", "year": "每年", "day": "每日",
}
# 通用宽表与计划表表头列的中文（取自档案的全局 column_labels，缺失则不输出）。
_HEADER_LABEL_KEYS = (
    "ruleitemtag", "pollutanttype", "devicebrand", "devicemodel", "devicecode", "devicenameno",
    "prevordercode", "currentordercode", "prevdate", "nextdate", "currentdate", "diffdays",
    "hmtimes", "isover",
)
_NUMBERED_COLUMN = re.compile(r"^(.*?[^\d])(\d+)$")
_TRAILING_PARENTHETICAL = re.compile(r"[（(][^（）()]*[）)]$")
_CJK = re.compile(r"[\u4e00-\u9fff]")
# 同一前缀带这么多个序号列即视为通用题目项列（Sup_RF_Common：String1..150、Remark1..50、
# Bool_1..50、Time1..30）。业务表的普通列不会成组到这个规模。
_GENERIC_GROUP_MIN_MEMBERS = 10


def _strip_pending(raw: str) -> Tuple[str, bool]:
    """rf_form_names.py 约定：名称尾部 * 表示缩写含义待业务确认。"""
    name = str(raw or "").strip()
    if name.endswith("*"):
        return name[:-1].rstrip() + "（待业务确认）", True
    return name, False


def _name_aliases(name: str) -> List[str]:
    """中文名及其去尾注别名："X（说明）" 同时可按 "X" 命中。"""
    base = re.sub(r"（待业务确认）$", "", str(name or "")).strip()
    bare = _TRAILING_PARENTHETICAL.sub("", base).strip()
    return list(dict.fromkeys([base] + ([bare] if len(bare) >= 2 else [])))


def _cell(row: Mapping[str, Any], name: str) -> Any:
    """按列名取值（大小写不敏感）。"""
    if name in row:
        return row[name]
    lowered = name.lower()
    for key, value in row.items():
        if str(key).lower() == lowered:
            return value
    return None


def _profile_labels(profile: Optional[Dict[str, Any]]) -> Dict[str, Tuple[str, bool]]:
    """从表单档案的各类列规则抽出 列名 -> (中文标签, 是否已确认)。"""
    labels: Dict[str, Tuple[str, bool]] = {}

    def put(column: Any, label: Any, confirmed: Any) -> None:
        column = str(column or "").strip().lower()
        text = str(label or "").strip()
        if column and text and column not in labels:
            labels[column] = (text, bool(confirmed))

    for item in (profile or {}).get("range_columns") or []:
        if isinstance(item, dict):
            put(item.get("column"), item.get("label"), item.get("confirmed"))
    for item in (profile or {}).get("date_columns") or []:
        if isinstance(item, dict):
            for key in ("start", "end"):
                put(item.get(key), item.get("label"), item.get("confirmed"))
    for item in (profile or {}).get("abnormal_columns") or []:
        if isinstance(item, dict):
            put(item.get("column"), item.get("label"), item.get("confirmed"))
    for item in (profile or {}).get("required_value_columns") or []:
        if isinstance(item, dict):
            put(item.get("column"), item.get("label"), False)
    for item in (profile or {}).get("formula_columns") or []:
        if isinstance(item, dict):
            put(item.get("target"), item.get("label"), item.get("confirmed"))
    return labels


def _split_blocks(title: str, lines: List[str]) -> List[Dict[str, Any]]:
    """按字符预算把目录行打包成若干文本块（模型侧对单个字符串字段做 8K 截断）。"""
    blocks: List[Dict[str, Any]] = []
    chunk: List[str] = []
    used = 0
    for line in lines:
        if chunk and used + len(line) + 1 > _BLOCK_CHARS:
            blocks.append({"group": f"{title}（{len(blocks) + 1}）", "count": len(chunk), "items": "\n".join(chunk)})
            chunk, used = [], 0
        chunk.append(line)
        used += len(line) + 1
    if chunk:
        suffix = f"（{len(blocks) + 1}）" if blocks else ""
        blocks.append({"group": title + suffix, "count": len(chunk), "items": "\n".join(chunk)})
    return blocks


def _generic_column_groups(columns: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """通用宽表的题目项列分组：前缀 -> 列名列表（保持列顺序）。"""
    groups: Dict[str, List[str]] = {}
    for col in columns:
        match = _NUMBERED_COLUMN.match(str(col.get("COLUMN_NAME") or ""))
        if match:
            groups.setdefault(match.group(1), []).append(str(col.get("COLUMN_NAME")))
    return {prefix: names for prefix, names in groups.items() if len(names) >= _GENERIC_GROUP_MIN_MEMBERS}


def _rank_by_coverage(text: str, keys: List[str], min_ratio: float = 0.6) -> List[str]:
    """中文名候选：匹配字符覆盖入参六成以上，且有一段至少 3 字的连续公共子串。

    中文名没有分词，编辑距离会把"仪器""维护"这类碎片相同的无关名称也算作相近。覆盖率允许
    不连续（"…分析仪维护记录" 能对上 "…分析仪半年维护记录"），连续子串的下限挡住只共享
    零散字的无关名称（"站点设备清洁" 不会对上 "…维护记录表"）。入参被完整包含的名称优先，
    此时只丢弃覆盖率低于九成的（"站点设备清洁" 不再带出 "站点设备维护记录表"）；但
    "…分析仪维护" 同时近似命中"年度维护检定记录"与"半年维护记录"，两者都保留交给调用方选择。
    """
    floor = 0.9 * len(text)
    scored = []
    matcher = SequenceMatcher(None, text, autojunk=False)
    for key in keys:
        matcher.set_seq2(key)
        blocks = matcher.get_matching_blocks()
        matched = sum(block.size for block in blocks)
        longest = max((block.size for block in blocks), default=0)
        if matched >= 2 and matched >= min_ratio * len(text) and longest >= min(3, len(text)):
            scored.append((-matched, abs(len(key) - len(text)), key))
    scored.sort()
    if scored and scored[0][0] == -len(text):
        scored = [item for item in scored if -item[0] >= floor]
    return [key for _, _, key in scored]


class _Live:
    """源库事实快照：表单类型字典 + 各承载表的 RuleItemTag 分布。"""

    def __init__(self) -> None:
        # 小写 tag -> {"tag": 登记大小写, "names": {中文名: {监测项目}}, "pollutants": {监测项目}}。
        # 字典里同一标签按监测项目有多行（Sup_RF_PDLIYearCheck 一个标签对应几十种仪器）。
        self.dictionary: Dict[str, Dict[str, Any]] = {}
        # 承载表（通用宽表/计划表） -> 小写 tag -> {"tag": 源库原始大小写, "rows": 行数, "last": 最近检查日期}
        self.carriers: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # 多套表单共用、表内按 RuleItemTag 区分的专用分表 -> 小写 tag -> {"tag", "rows"}
        self.shared: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # 白名单里确有 RuleItemTag 列的表（小写表名）
        self.tagged: set = set()
        # 没有 RuleItemTag 列、周期变体记在 FormType 的共用分表 -> {FormType 取值: 行数}
        self.form_types: Dict[str, Dict[str, int]] = {}
        self.loaded_at = time.time()


class OpsSourceCatalog:
    """表单类型目录：把 describe_table 传入的 RuleItemTag / 中文名解析成承载表与过滤条件。

    同步类：所有方法都可能访问源库，async 调用方须经 asyncio.to_thread 调度。
    """

    def __init__(
        self,
        contract: OpsSQLContract,
        run_query: Callable[[str], List[Any]],
        *,
        ttl_seconds: int = CATALOG_TTL_SECONDS,
    ) -> None:
        self._run_query = run_query
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._live: Optional[_Live] = None
        self._live_error: Optional[str] = None
        self._live_ok_at = float("-inf")
        self._last_attempt_at = float("-inf")
        self._allowed_lower: Dict[str, str] = {name.lower(): name for name in contract.allowed_tables}
        self._table_names: Dict[str, str] = {
            table.lower(): name for table, name in contract.table_guides.items() if name
        }
        self._carrier_names = {name.lower(): name for name in DATA_CARRIERS + PLAN_CARRIERS}
        self._curated, self._global_labels = self._load_curated()

    # ------------------------------------------------------------ 人工策展
    @staticmethod
    def _load_curated() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
        from app.services.ops_audit.rf_form_names import SUP_FORM_NAMES

        profiles: Dict[str, Any] = {}
        global_labels: Dict[str, str] = {}
        try:
            from app.services.ops_audit.config import load_sup_form_profiles

            document = load_sup_form_profiles() or {}
            profiles = document.get("form_profiles") or {}
            global_labels = {str(k).lower(): str(v) for k, v in (document.get("column_labels") or {}).items()}
        except Exception as exc:  # noqa: BLE001 — 档案缺失只影响列标签与周期，不阻断目录
            logger.warning("ops_source_catalog_profiles_unavailable", error=str(exc))

        def entry(tag: str, name: str, pending: bool, source: str, profile: Any) -> Dict[str, Any]:
            profile = profile if isinstance(profile, dict) else {}
            return {
                "tag": tag,
                "name": name,
                "pending": pending,
                "source": source,
                "cycle": profile.get("cycle"),
                "labels": _profile_labels(profile),
            }

        curated: Dict[str, Dict[str, Any]] = {}
        for tag, raw in SUP_FORM_NAMES.items():
            name, pending = _strip_pending(raw)
            curated[tag.lower()] = entry(tag, name, pending, "rf_form_names", profiles.get(tag))
        for tag, profile in profiles.items():
            # 档案里有、人工字典没有的表单类型
            if tag.lower() not in curated and isinstance(profile, dict) and profile.get("display_name"):
                curated[tag.lower()] = entry(tag, str(profile["display_name"]).strip(), False, "表单档案", profile)
        return curated, global_labels

    # ------------------------------------------------------------ 源库事实
    def _load_live(self) -> _Live:
        live = _Live()
        for table in ("RF_RULEITEM", "Sup_RF_RULEITEM"):
            for row in self._run_query(f"SELECT RULEITEMTAG, RULEITEMNAME, POLLUTANTTYPE FROM dbo.[{table}]"):
                tag = str(_cell(row, "RULEITEMTAG") or "").strip()
                if not tag:
                    continue
                item = live.dictionary.setdefault(tag.lower(), {"tag": tag, "names": {}, "pollutants": set()})
                name = str(_cell(row, "RULEITEMNAME") or "").strip()
                pollutant = str(_cell(row, "POLLUTANTTYPE") or "").strip()
                if name:
                    item["names"].setdefault(name, set())
                    if pollutant:
                        item["names"][name].add(pollutant)
                if pollutant:
                    item["pollutants"].add(pollutant)
        for table in DATA_CARRIERS + PLAN_CARRIERS:
            extra = ", MAX(CheckDate) AS last_dt" if table in DATA_CARRIERS else ""
            rows = self._run_query(
                f"SELECT {TAG_COLUMN}, COUNT(*) AS n{extra} FROM dbo.[{table}] GROUP BY {TAG_COLUMN}"
            )
            tags: Dict[str, Dict[str, Any]] = {}
            for row in rows:
                tag = str(_cell(row, TAG_COLUMN) or "").strip()
                if not tag:
                    continue
                last = _cell(row, "last_dt") if extra else None
                tags[tag.lower()] = {
                    "tag": tag,
                    "rows": int(_cell(row, "n") or 0),
                    "last": str(last)[:10] if last else None,
                }
            live.carriers[table] = tags
        # 多套表单共用一张专用分表、表内按 RuleItemTag 区分（如 Sup_RF_MonitorInspection 存周/月/季
        # 三种表单类型）。候选 = 白名单里确有 RuleItemTag 列、且是某个字典标签前缀的表；是否真共用、
        # 各有多少行以表内分布为准。
        live.tagged = self._column_tables(TAG_COLUMN)
        for table_lower in sorted(live.tagged):
            if not any(tag.startswith(table_lower + "_") for tag in live.dictionary):
                continue
            table = self._allowed_lower[table_lower]
            rows = self._run_query(
                f"SELECT {TAG_COLUMN}, COUNT(*) AS n FROM dbo.[{table}] GROUP BY {TAG_COLUMN}"
            )
            live.shared[table] = {
                str(_cell(row, TAG_COLUMN) or "").strip().lower(): {
                    "tag": str(_cell(row, TAG_COLUMN) or "").strip(),
                    "rows": int(_cell(row, "n") or 0),
                }
                for row in rows if str(_cell(row, TAG_COLUMN) or "").strip()
            }
        # 标签同样是"表名 + 周期后缀"、但表里没有 RuleItemTag 列的分表（主网 RF_BCMonitorInspection 等）：
        # 周期变体记在 FormType 列，取值与标签后缀一致（Week/Month/Quarter/HalfYear/Year）。
        formtype_column = "FormType"
        for table_lower in sorted(self._column_tables(formtype_column) - live.tagged):
            if not any(tag.startswith(table_lower + "_") for tag in live.dictionary):
                continue
            table = self._allowed_lower[table_lower]
            rows = self._run_query(
                f"SELECT {formtype_column}, COUNT(*) AS n FROM dbo.[{table}] GROUP BY {formtype_column}"
            )
            live.form_types[table] = {
                str(_cell(row, formtype_column) or "").strip(): int(_cell(row, "n") or 0) for row in rows
            }
        return live

    def _column_tables(self, column: str) -> set:
        """白名单里带某一列的表（小写表名），以源库 INFORMATION_SCHEMA 为准。"""
        rows = self._run_query(
            f"SELECT TABLE_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE COLUMN_NAME = '{column}'"
        )
        return {str(_cell(row, "TABLE_NAME") or "").lower() for row in rows} & set(self._allowed_lower)

    def _ensure_live(self) -> Optional[_Live]:
        """取源库事实快照；失败保留上一份（可能为 None），60 秒后才重试。"""
        with self._lock:
            now = time.monotonic()
            if self._live is not None and now - self._live_ok_at < self._ttl:
                return self._live
            if now - self._last_attempt_at < _LOAD_RETRY_SECONDS:
                return self._live
            self._last_attempt_at = now
            try:
                self._live = self._load_live()
                self._live_ok_at = now
                self._live_error = None
            except Exception as exc:  # noqa: BLE001 — 失败显式上报，不静默降级为"查不到"
                self._live_error = f"{type(exc).__name__}: {exc}"[:300]
                logger.error("ops_source_catalog_load_failed", error=self._live_error)
            return self._live

    def live_status(self) -> Dict[str, Any]:
        """目录新鲜度；不触发加载。"""
        live = self._live
        return {
            "loaded": live is not None,
            "loaded_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(live.loaded_at)) if live else None,
            "stale": live is not None and (time.monotonic() - self._live_ok_at) >= self._ttl,
            "error": self._live_error,
        }

    def _status_note(self) -> str:
        status = self.live_status()
        if not status["error"]:
            return ""
        if status["loaded"]:
            return f"目录数据截至 {status['loaded_at']}，本次刷新失败、可能不完整（{status['error']}）。"
        return f"源库字典/承载关系暂不可用（{status['error']}）。"

    # ------------------------------------------------------------ 解析
    def resolve(self, raw: str) -> Tuple[str, Any]:
        """把 describe_table 的入参解析为：物理表名 / 表单类型 / 表单目录 / 候选 / 透传。

        返回 (kind, payload)：table -> 登记大小写的表名；form -> (RuleItemTag, "tag"|"name")；
        forms -> None；candidates -> {"tables": [表名], "form_types": [RuleItemTag]}。
        """
        text = str(raw or "").strip().strip("`'\"")
        if not text:
            return ("passthrough", None)
        low = text.split(".")[-1].strip().strip("[]").lower()
        if low in self._allowed_lower:
            return ("table", self._allowed_lower[low])
        if low in FORM_INDEX_KEYWORDS:
            return ("forms", None)
        if low in BaseSQLQueryTool.TABLE_INDEX_KEYWORDS:
            return ("passthrough", None)  # 全量表目录由共享层返回，不触发源库加载
        live = self._ensure_live()
        tag = self._canonical_tag(low, live)
        if tag:
            return ("form", (tag, "tag"))
        hits = self._name_candidates(text, live)
        if not hits:
            return ("passthrough", None)
        if len(hits["tables"]) + len(hits["form_types"]) == 1 and (text.isascii() or len(text) >= 3):
            # 中文名/标签片段只命中一个：直接路由，省一次往返。两字以内的中文词（"清洗"）
            # 只命中一个也先列候选——它常常是上位词，唯一命中未必是用户要的那张表。
            # 表单类型只有在按标签/标识符命中时才直路由；中文短语命中唯一表单时仍列候选，
            # 因为同一仪器的"半年维护/年度维护/周巡检"名称高度相似，替用户选容易选错。
            if hits["tables"]:
                return ("table", hits["tables"][0])
            if text.isascii():
                return ("form", (hits["form_types"][0], "name"))
        return ("candidates", hits)

    def _canonical_tag(self, low: str, live: Optional[_Live]) -> Optional[str]:
        if low in self._curated:
            return self._curated[low]["tag"]
        if live:
            if low in live.dictionary:
                return live.dictionary[low]["tag"]
            for tags in live.carriers.values():
                if low in tags:
                    return tags[low]["tag"]
        return None

    def _form_names(self) -> Dict[str, str]:
        """表单中文名或标签（含别名，统一小写） -> RuleItemTag；不访问源库。"""
        forms: Dict[str, str] = {}
        for item in self._curated.values():
            forms.setdefault(item["tag"].lower(), item["tag"])
            for alias in _name_aliases(item["name"]):
                forms.setdefault(alias.lower(), item["tag"])
        live = self._live
        if live:
            for item in live.dictionary.values():
                for name in item["names"]:
                    for alias in _name_aliases(name):
                        forms.setdefault(alias.lower(), item["tag"])
            for tags in live.carriers.values():
                for item in tags.values():
                    forms.setdefault(item["tag"].lower(), item["tag"])
        return forms

    def _name_candidates(self, text: str, live: Optional[_Live]) -> Optional[Dict[str, List[str]]]:
        tables: Dict[str, str] = {}  # 表名或中文名（含去尾注别名，统一小写） -> 登记大小写的表名
        for table_lower, name in self._table_names.items():
            tables.setdefault(table_lower, self._allowed_lower[table_lower])
            for alias in _name_aliases(name):
                tables.setdefault(alias.lower(), self._allowed_lower[table_lower])
        forms = self._form_names()

        def pick(keys: List[str]) -> List[str]:
            """精确 → 表名/标签按子串包含（无命中再按编辑距离找拼写误差）→ 中文名按字符覆盖率。"""
            low = text.lower()
            if low in keys:
                return [low]
            if not _CJK.search(low):
                contained = sorted(
                    (key for key in keys if len(low) >= 3 and low in key), key=lambda key: len(key)
                )
                return contained or difflib.get_close_matches(low, keys, n=3, cutoff=0.75)
            return _rank_by_coverage(low, keys)

        table_hits = list(dict.fromkeys(tables[key] for key in pick(list(tables))))[:_MAX_CANDIDATES]
        form_keys = [key for key in forms if key not in tables]
        form_hits: List[str] = []
        for key in pick(form_keys):
            tag = forms[key]
            if tag.lower() in {table.lower() for table in table_hits}:
                continue  # 有同名物理表且已在表候选里，不再重复列标签
            if tag not in form_hits:
                form_hits.append(tag)
            if len(form_hits) >= _MAX_CANDIDATES:
                break
        if not _CJK.search(text.lower()):
            # 表名/标签：有子串包含命中时丢掉另一侧的编辑距离候选（拼写误差的猜测不与确定命中混排）
            contained = [name for name in table_hits + form_hits if text.lower() in name.lower()]
            if contained:
                table_hits = [name for name in table_hits if name in contained]
                form_hits = [name for name in form_hits if name in contained]
        if not table_hits and not form_hits:
            return None
        return {"tables": table_hits, "form_types": form_hits}

    def close_forms(self, text: str, limit: int = 3) -> List[str]:
        """与入参相近的表单类型（按标签与中文名），返回 'tag=中文名' 展示串；不访问源库。"""
        forms = self._form_names()
        tags: List[str] = []
        for key in difflib.get_close_matches(text.lower(), list(forms), n=limit * 2, cutoff=0.6):
            tag = forms[key]
            if tag not in tags:
                tags.append(tag)
            if len(tags) >= limit:
                break
        return [f"{tag}={self._form_info(tag, self._live)[0]['name']}" for tag in tags]

    def candidate_result(self, text: str, hits: Dict[str, List[str]]) -> Dict[str, Any]:
        """中文名命中多个表/表单类型时的候选清单（不访问源库）。"""
        table_lines = [f"{table}={self._table_names.get(table.lower(), '')}" for table in hits["tables"]]
        form_lines = [
            f"{tag}={self._form_info(tag, self._live)[0]['name']}" for tag in hits["form_types"]
        ]
        return {
            "status": "failed",
            "success": False,
            "mode": "name_candidates",
            "data": {"input": text, "tables": table_lines, "form_types": form_lines},
            "summary": (
                f"『{text}』不是白名单表名，按中文名/标签找到多个候选，请先确认要查哪一个"
                "（每行：等号左侧可直接作为 describe_table 的入参）。"
                + ("表：" + "、".join(table_lines) + "。" if table_lines else "")
                + ("表单类型：" + "、".join(form_lines) + "。" if form_lines else "")
                + self.keyword_search_hint()
            ),
        }

    @staticmethod
    def keyword_search_hint() -> str:
        return (
            "业务词找不到对应的表/表单类型时：① 换同义词或上位词再找；"
            "② 用 SQL 在字典表按中文名检索：SELECT RULEITEMTAG, RULEITEMNAME, POLLUTANTTYPE FROM "
            "dbo.[Sup_RF_RULEITEM] WHERE RULEITEMNAME LIKE N'%关键词%'（主网表单换 dbo.[RF_RULEITEM]）；"
            "③ describe_table='forms' / 'tables' 按仪器或业务含义浏览目录（表单类型标签里带仪器名，如 NMHC、CO2、O3）。"
            "不要逐表试探。工单类型/状态、设备类型等代码值的中文在 dbo.[SYS_DATADICTIONARY] + "
            "dbo.[SYS_DATADICTIONARYITEMS]，不要凭记忆翻译。"
        )

    # ------------------------------------------------------------ 表单路由
    def _form_info(self, tag: str, live: Optional[_Live]) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
        """(表单类型信息, 该类型在各承载表的命中 {承载表: {"tag","rows","last"}})。"""
        low = tag.lower()
        curated = self._curated.get(low)
        dictionary = live.dictionary.get(low) if live else None
        # 字典中文名按监测项目成对：{中文名: {监测项目}}
        by_name: Dict[str, set] = dict((dictionary or {}).get("names") or {})
        if curated:
            name, source, pending = curated["name"], curated["source"], curated["pending"]
        elif by_name:
            names = sorted(by_name)
            name = "；".join(names[:3]) + (f" 等 {len(names)} 种（同一标签按监测项目区分）" if len(names) > 3 else "")
            source, pending = "源库字典", False
        else:
            name, source, pending = "（未命名表单类型）", "无", True
        hits: Dict[str, Dict[str, Any]] = {}
        for carrier, tags in (live.carriers if live else {}).items():
            if low in tags:
                hits[carrier] = tags[low]
        for table, tags in (live.shared if live else {}).items():
            if low in tags:
                hits[table] = tags[low]
        cycle = (curated or {}).get("cycle")
        by_pollutant: Dict[str, List[str]] = {}
        for form_name, pollutants in by_name.items():
            for pollutant in sorted(pollutants) or [""]:
                by_pollutant.setdefault(pollutant, []).append(form_name)
        info = {
            "tag": tag,
            "name": name,
            "name_source": source,
            "pending_confirmation": pending,
            "network": "组分网" if low.startswith("sup_") else "主网",
            "cycle": CYCLE_LABELS.get(str(cycle).lower(), cycle) if cycle else None,
            "pollutants": sorted((dictionary or {}).get("pollutants") or ()),
            "names_by_pollutant": by_pollutant,
            "labels": dict((curated or {}).get("labels") or {}),
        }
        return info, hits

    def _carriers_of(self, tag: str, hits: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """承载表：同名物理表 → 按监测项目分表（<标签>_<项目>）→ 通用宽表/计划表 → 共用专用分表。"""
        low = tag.lower()
        live = self._live
        carriers: List[Dict[str, Any]] = []
        if low in self._allowed_lower:
            carriers.append({"table": self._allowed_lower[low], "role": ROLE_PHYSICAL, "filter": None})
        # 按白名单实际表名匹配，不依赖字典里监测项目的取值
        prefix = low + "_"
        for name in sorted(self._allowed_lower):
            if name.startswith(prefix):
                carriers.append({
                    "table": self._allowed_lower[name], "role": ROLE_BY_POLLUTANT, "filter": None,
                })
        for carrier in DATA_CARRIERS + PLAN_CARRIERS:
            hit = hits.get(carrier)
            if hit:
                carriers.append({
                    "table": carrier, "role": CARRIER_ROLES[carrier],
                    "filter": f"{TAG_COLUMN}='{hit['tag']}'",
                    "rows": hit["rows"], "last_record_date": hit.get("last"),
                })
        for table in sorted(hits):
            if table in DATA_CARRIERS or table in PLAN_CARRIERS:
                continue
            carriers.append({
                "table": table, "role": ROLE_SHARED,
                "filter": f"{TAG_COLUMN}='{hits[table]['tag']}'", "rows": hits[table]["rows"],
            })
        if not any(c["role"].startswith("数据") for c in carriers) and live is not None:
            # 标签 = 白名单表名 + 周期后缀，而该表没有 RuleItemTag 列：各变体的表单共用这张表
            for table_lower in sorted(self._allowed_lower):
                if not low.startswith(table_lower + "_") or table_lower in live.tagged:
                    continue
                table = self._allowed_lower[table_lower]
                variant = tag[len(table_lower):].lstrip("_")
                rows = live.form_types.get(table, {}).get(variant)
                if rows is not None:
                    carriers.append({
                        "table": table, "role": ROLE_BY_FORMTYPE,
                        "filter": f"{FORMTYPE_COLUMN}='{variant}'", "rows": rows,
                    })
                else:
                    carriers.append({"table": table, "role": ROLE_SHARED_UNTAGGED, "filter": None})
        return carriers

    @staticmethod
    def _sql_examples(carriers: List[Dict[str, Any]]) -> Dict[str, str]:
        """可直接执行的查询模板（不含 SQL 注释：校验器禁止注释；收窄列另见 narrow_by）。"""
        examples: Dict[str, str] = {}
        for carrier in carriers:
            table = carrier["table"]
            if not carrier["filter"]:
                continue
            if table in DATA_CARRIERS:
                examples[table] = (
                    f"SELECT TOP 50 * FROM dbo.[{table}] WHERE {carrier['filter']} ORDER BY CheckDate DESC"
                )
            else:
                examples[table] = f"SELECT TOP 50 * FROM dbo.[{table}] WHERE {carrier['filter']}"
        for carrier in [c for c in carriers if not c["filter"]][:3]:
            examples[carrier["table"]] = f"SELECT TOP 50 * FROM dbo.[{carrier['table']}]"
        return examples

    def form_route(self, tag: str, matched_text: Optional[str] = None) -> Dict[str, Any]:
        """『表单类型标签』的承载表、过滤条件与可直接执行的 SQL。"""
        live = self._ensure_live()
        info, hits = self._form_info(tag, live)
        carriers = self._carriers_of(tag, hits)
        confirmed = {col: text for col, (text, ok) in info["labels"].items() if ok}
        unconfirmed = {col: text for col, (text, ok) in info["labels"].items() if not ok}
        labels: Dict[str, Any] = {"column_labels_confirmed": confirmed}
        if len(unconfirmed) > _MAX_LABELS:
            labels["column_labels_unconfirmed"] = dict(list(unconfirmed.items())[:_MAX_LABELS])
            labels["column_labels_unconfirmed_omitted"] = len(unconfirmed) - _MAX_LABELS
        else:
            labels["column_labels_unconfirmed"] = unconfirmed
        labels["header_column_labels"] = {
            key: self._global_labels[key] for key in _HEADER_LABEL_KEYS if key in self._global_labels
        }
        status = self.live_status()
        narrow_by = {
            carrier["table"]: [PLAN_NARROW_COLUMN[carrier["table"]]]
            if carrier["table"] in PLAN_CARRIERS
            else [TAG_COLUMN, "DeviceId", "StationId", "WorkingOrderCode"]
            for carrier in carriers if carrier["filter"]
        }
        physical = [c["table"] for c in carriers if not c["filter"]]
        data = {
            "rule_item_tag": info["tag"],
            "name_cn": info["name"],
            "name_source": info["name_source"],
            "pending_confirmation": info["pending_confirmation"],
            "network": info["network"],
            "cycle": info["cycle"],
            "pollutant_types": info["pollutants"],
            "names_by_pollutant": info["names_by_pollutant"],
            "carriers": carriers,
            "sql_examples": self._sql_examples(carriers),
            "narrow_by": narrow_by,
            **labels,
            "catalog_status": status,
        }
        if len(physical) > 3:
            data["other_data_tables"] = physical[3:]
        return {
            "status": "success",
            "success": True,
            "mode": "form_route",
            "data": data,
            "summary": self._form_summary(info, carriers, matched_text),
        }

    def _form_summary(
        self, info: Dict[str, Any], carriers: List[Dict[str, Any]], matched_text: Optional[str]
    ) -> str:
        where = "；".join(
            f"{c['table']}（{c['role']}"
            f"{'，' + format(c['rows'], ',') + ' 行' if c.get('rows') else ''}"
            f"{'，最近 ' + c['last_record_date'] if c.get('last_record_date') else ''}）"
            for c in carriers
        )
        data_on_wide = any(c["table"] in DATA_CARRIERS for c in carriers)
        has_plan = any(c["table"] in PLAN_CARRIERS for c in carriers)
        notes = []
        if not carriers:
            notes.append(NO_CARRIER_NOTE)
        if info["pending_confirmation"]:
            notes.append("中文名待业务确认。")
        if data_on_wide and not info["labels"]:
            notes.append("该表单类型尚无人工确认的列语义，题目项列的含义以 sql_examples 的返回值为准。")
        if any(c["role"] == ROLE_SHARED for c in carriers):
            notes.append(SHARED_NOTE)
        if any(c["role"] == ROLE_BY_FORMTYPE for c in carriers):
            notes.append(FORMTYPE_NOTE)
        if any(c["role"] == ROLE_SHARED_UNTAGGED for c in carriers):
            notes.append(SHARED_UNTAGGED_NOTE)
        if any(c["filter"] for c in carriers):
            notes.append(NARROW_NOTE)
        status_note = self._status_note()
        if status_note:
            notes.append(status_note)
        return (
            f"『{info['tag']}』是表单类型标签（RuleItemTag），不是物理表"
            f"{'（按入参『' + matched_text + '』匹配）' if matched_text else ''}。"
            f"中文名：{info['name']}（{info['name_source']}）；{info['network']}"
            f"{'，' + info['cycle'] if info['cycle'] else ''}"
            f"{'，监测项目 ' + '/'.join(info['pollutants'][:8]) + (' 等' if len(info['pollutants']) > 8 else '') if info['pollutants'] else ''}。"
            f"承载表：{where or '无'}。"
            + (WIDE_NOTE + "。" if data_on_wide else "")
            + (PLAN_NOTE + "。" if has_plan else "")
            + "".join(notes)
        )

    def sql_form_hint(self, tag: str) -> str:
        """SQL 里把表单类型标签当表名时的纠错提示（可直接照抄改写）。"""
        live = self._ensure_live()
        info, hits = self._form_info(tag, live)
        carriers = self._carriers_of(tag, hits)
        parts = [f"『{tag}』是表单类型标签（RuleItemTag），不是物理表（中文名：{info['name']}）"]
        for carrier in carriers:
            table = carrier["table"]
            if not carrier["filter"]:
                detail = "无需按 RuleItemTag 过滤" if carrier["role"] == ROLE_PHYSICAL else SHARED_UNTAGGED_NOTE
                parts.append(f"数据在分表 {table}（{detail}）")
            elif table in DATA_CARRIERS:
                parts.append(
                    f"数据在通用宽表 {table}，必须带 {carrier['filter']} 过滤，例如 "
                    f"SELECT TOP 50 * FROM dbo.[{table}] WHERE {carrier['filter']} ORDER BY CheckDate DESC"
                )
            elif table in PLAN_CARRIERS:
                parts.append(
                    f"周期计划在 {table}（按 {PLAN_NARROW_COLUMN[table]} + {carrier['filter']} 查），{PLAN_NOTE}"
                )
            else:
                parts.append(
                    f"数据在共用分表 {table}，必须带 {carrier['filter']} 过滤，例如 "
                    f"SELECT TOP 50 * FROM dbo.[{table}] WHERE {carrier['filter']}"
                )
        if not carriers:
            parts.append(NO_CARRIER_NOTE + " describe_table='forms' 可查在用表单类型")
        if any(c["filter"] for c in carriers):
            parts.append(NARROW_NOTE.rstrip("。"))
        parts.append("请把 SQL 里的表名换成上述承载表")
        return "；".join(parts) + "。" + self._status_note()

    def describe_param_hint(self) -> str:
        return (
            "；也可传表单类型标签（RuleItemTag）或中文表单名，返回中文名、承载表、过滤条件与可直接执行的 SQL；"
            "传 'forms' 列出没有同名物理表的全部表单类型"
        )

    # ------------------------------------------------------------ 目录
    def forms_index(self) -> Dict[str, Any]:
        """在用表单类型目录：有同名物理表的见 describe_table='tables'，这里只列需要路由的。"""
        live = self._ensure_live()
        blocks: List[Dict[str, Any]] = []
        listed: set = set()
        wide_lines: List[str] = []
        shared_lines: List[str] = []
        plan_lines: Dict[str, List[str]] = {table: [] for table in PLAN_CARRIERS}
        if live is not None:
            # 同一标签可能同时出现在宽表/共用分表与计划表里：只列一次，全部承载表用 describe_table='<标签>' 取
            for table in DATA_CARRIERS:
                for low in sorted(live.carriers.get(table) or {}):
                    if low not in self._allowed_lower and low not in listed:
                        listed.add(low)
                        wide_lines.append(self._form_line(live.carriers[table][low], live))
            for table in sorted(live.shared):
                for low in sorted(live.shared[table]):
                    if low in self._allowed_lower or low in listed:
                        continue
                    listed.add(low)
                    hit = live.shared[table][low]
                    info, _ = self._form_info(hit["tag"], live)
                    shared_lines.append(f"{hit['tag']}={info['name']}（{table}，{hit['rows']:,} 行）")
            for table in PLAN_CARRIERS:
                for low in sorted(live.carriers.get(table) or {}):
                    if low not in self._allowed_lower and low not in listed:
                        listed.add(low)
                        plan_lines[table].append(self._form_line(live.carriers[table][low], live))
        for title, lines in [(f"{DATA_CARRIERS[0]}｜{CARRIER_ROLES[DATA_CARRIERS[0]]}", wide_lines), (SHARED_GROUP_TITLE, shared_lines)] + [
            (f"{table}｜{CARRIER_ROLES[table]}", plan_lines[table]) for table in PLAN_CARRIERS
        ]:
            if lines:
                blocks.extend(_split_blocks(title, lines))
        return {
            "status": "success",
            "success": True,
            "mode": "form_index",
            "data": {"total": len(listed), "groups": blocks},
            "summary": (
                f"共 {len(listed)} 种表单类型没有同名物理表，数据在上列宽表/共用分表/计划表里按 RuleItemTag 区分；"
                "每行：RuleItemTag=中文名（行数，最近日期）。"
                "取某种表单的全部承载表、过滤条件与列语义：describe_table='<RuleItemTag>'；"
                "有同名物理表的表单类型见 describe_table='tables'。" + self._status_note()
            ),
        }

    def _form_line(self, hit: Dict[str, Any], live: Optional[_Live]) -> str:
        info, _ = self._form_info(hit["tag"], live)
        recent = f"，最近 {hit['last']}" if hit.get("last") else ""
        return f"{hit['tag']}={info['name']}（{hit['rows']:,} 行{recent}）"

    def _carrier_lines(self, table: str) -> List[str]:
        """通用宽表里实际存在的表单类型清单（宽表 describe 的附加段）。"""
        live = self._ensure_live()
        if live is None:
            return []
        hits = live.carriers.get(table) or {}
        return [self._form_line(hits[low], live) for low in sorted(hits)]

    def augment_table_describe(self, table: str, result: Dict[str, Any]) -> Dict[str, Any]:
        """物理表 describe 结果的表单语义增补。

        - 通用宽表：表头列保留、题目项列折叠成一行，并附表单类型清单（原始 describe 约 68K
          字符，模型侧会被截成只剩 StringN 列表，业务说明全部丢失）；
        - 共用分表：附表内各表单类型清单（按 RuleItemTag 区分；无该列的说明不能按标签过滤）；
        - 同名物理表：提示该表单类型在通用宽表、计划表里的相关记录。
        """
        if not result.get("success") or not isinstance(result.get("data"), dict):
            return result
        low = table.split(".")[-1].strip().strip("[]").lower()
        live = self._ensure_live()
        canonical = self._carrier_names.get(low)
        if canonical in DATA_CARRIERS:
            return self._compact_wide_table(result, canonical, live)
        if live is not None:
            shared = {name.lower(): name for name in live.shared}
            formtype = {name.lower(): name for name in live.form_types}
            if low in shared:
                tags = live.shared[shared[low]]
                lines = [self._form_line(tags[key], live) for key in sorted(tags)]
                pointer = (
                    f"【先看这里】本表由 {len(lines)} 个表单类型共用，按 RuleItemTag 区分；"
                    "查询必须带 RuleItemTag 过滤。表单类型（RuleItemTag=中文名）见 data.form_types：\n"
                    + "\n".join(lines)
                )
                return {
                    **result,
                    "summary": pointer + "\n\n" + str(result.get("summary") or ""),
                    "data": {**result["data"], "form_types": "\n".join(lines)},
                }
            if low in formtype:
                table_name = formtype[low]
                counts = live.form_types[table_name]
                distribution = "、".join(
                    f"{value} {rows:,} 行" for value, rows in sorted(counts.items(), key=lambda item: -item[1])
                )
                pointer = (
                    f"【先看这里】本表是多个表单类型共用的分表（标签 = 本表名 + 周期后缀，如 {table_name}_Week、"
                    f"{table_name}_Month），没有 RuleItemTag 列：周期变体记在 FormType 列（{distribution}），"
                    "查询按 FormType 过滤。"
                )
                return {
                    **result,
                    "summary": pointer + "\n\n" + str(result.get("summary") or ""),
                    "data": {**result["data"], "form_type_distribution": counts},
                }
        related = [
            {"table": carrier, "role": CARRIER_ROLES[carrier],
             "filter": f"{TAG_COLUMN}='{tags[low]['tag']}'", "rows": tags[low]["rows"]}
            for carrier, tags in (live.carriers if live else {}).items()
            if low in tags and carrier != low
        ]
        lead = ""
        if not related and live is not None and "_" in low:
            # 按监测项目拆分的分表（RF_W_GASEOUSCHECK_CO）：表单类型标签是不带后缀的基名
            base = low.rsplit("_", 1)[0]
            related = [
                {"table": carrier, "role": CARRIER_ROLES[carrier], "base_tag": tags[base]["tag"],
                 "filter": f"{TAG_COLUMN}='{tags[base]['tag']}'", "rows": tags[base]["rows"]}
                for carrier, tags in live.carriers.items()
                if base in tags
            ]
            if related:
                lead = f"本表是表单类型 {related[0]['base_tag']} 按监测项目拆分的一个分表；"
        if not related:
            return result
        pointer = "【相关记录】" + lead
        generic = [c for c in related if c["table"] in DATA_CARRIERS]
        plans = [c for c in related if c["table"] in PLAN_CARRIERS]
        for carrier in generic:
            pointer += (
                f"表单类型 {carrier['filter']} 另有 {carrier['rows']:,} 行在通用宽表 {carrier['table']}，"
                "本表不是它的全部记录；"
            )
        if plans:
            pointer += (
                "周期计划见 " + "、".join(
                    f"{c['table']}（按 {PLAN_NARROW_COLUMN[c['table']]} + {c['filter']} 查）" for c in plans
                ) + "：" + PLAN_NOTE + "。"
            )
        return {
            **result,
            "summary": pointer + "\n\n" + str(result.get("summary") or ""),
            "data": {**result["data"], "related_carriers": related},
        }

    def _compact_wide_table(self, result: Dict[str, Any], table: str, live: Optional[_Live]) -> Dict[str, Any]:
        columns: List[Dict[str, Any]] = list(result["data"].get("columns") or [])
        groups = _generic_column_groups(columns)
        item_names = {name for names in groups.values() for name in names}
        keep = [col for col in columns if col.get("COLUMN_NAME") not in item_names]
        lines = [self._form_line(hit, live) for hit in (
            sorted((live.carriers.get(table) or {}).values(), key=lambda item: item["tag"].lower()) if live else []
        )]
        pointer = (
            f"【先看这里】本表是通用宽表：按 RuleItemTag 存放 {len(lines) or '若干'} 种表单类型的表单"
            "（一行 = 一次表单提交）。查询必须带 RuleItemTag 过滤，再按 DeviceId/StationId 或 "
            "WorkingOrderCode 收窄。"
            + (
                "题目项列（" + "、".join(groups) + " + 序号）是通用命名，含义随表单类型变化，"
                "不要凭列名猜题目内容。"
                if groups else ""
            )
            + "表单类型清单（RuleItemTag=中文名）见 data.form_types；某类表单的过滤条件与列语义用 "
            "describe_table='<RuleItemTag>'，全部清单用 describe_table='forms'。"
            + self._status_note()
        )
        data = dict(result["data"])
        sample = data.get("sample_data")
        if isinstance(sample, dict):
            data["sample_data"] = {key: value for key, value in sample.items() if key not in item_names}
        data["columns"] = keep
        data["item_column_groups"] = [
            {
                "prefix": prefix,
                "count": len(names),
                "first": names[0],
                "last": names[-1],
                "data_type": next((col.get("DATA_TYPE") for col in columns if col.get("COLUMN_NAME") == names[0]), None),
            }
            for prefix, names in groups.items()
        ]
        if lines:
            data["form_types"] = "\n".join(lines)
        return {
            **result,
            "data": data,
            "summary": pointer + "\n\n" + self._rebuild_wide_summary(str(result.get("summary") or ""), columns, keep, groups),
        }

    @staticmethod
    def _rebuild_wide_summary(
        summary: str,
        columns: List[Dict[str, Any]],
        keep: List[Dict[str, Any]],
        groups: Dict[str, List[str]],
    ) -> str:
        """把共享 describe 文本里的字段列表/样例中的题目项列折叠成一行；格式不符时原样返回。"""
        head, sep, rest = summary.partition("字段列表:\n")
        if not sep:
            return summary
        fields_text, sep, tail = rest.partition("\n\n字段总数: ")
        if not sep:
            return summary
        field_lines = fields_text.split("\n")
        if len(field_lines) != len(columns):
            return summary
        # tail 以旧的字段总数开头（"306\n…"），下面重写
        old_total = str(len(columns))
        if tail.startswith(old_total):
            tail = tail[len(old_total):]
        kept_lines = [line for line, col in zip(field_lines, columns) if col in keep]
        item_count = len(columns) - len(keep)
        items_line = (
            "题目项列（通用命名，含义随表单类型变化；列语义用 describe_table='<RuleItemTag>' 查）："
            + "、".join(f"{prefix}{names[0][len(prefix):]}..{names[-1][len(prefix):]}" for prefix, names in groups.items())
        )
        item_names = {name for names in groups.values() for name in names}
        tail_lines = [
            line for line in tail.split("\n")
            if not (line.startswith("  ") and line.split(":", 1)[0].strip() in item_names)
        ]
        return (
            f"{head}字段列表（表头列）:\n" + "\n".join(kept_lines) + "\n" + items_line
            + f"\n\n字段总数: {len(columns)}（表头 {len(keep)} + 题目项 {item_count}）\n"
            + "\n".join(tail_lines)
        )
