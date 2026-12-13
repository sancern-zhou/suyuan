"""从本机授权 registry 生成三份脱敏评测样本（P0 现场样本）。

用途：把真实生产工件压缩成可入库的最小样本，保留一致的匿名 ID、相对顺序、
口径和影响判定的数值关系；删除凭证、身份信息与无关正文。

来源（真实生产数据，不在仓库内）：
  - backend_data_registry_guangdong/model_trajectory/**        （模型调用）
  - backend_data_registry_guangdong/context_trajectory/**      （上下文步骤）
  - backend_data_registry_guangdong/evaluations/**/kind-snapshot（工单审核冻结快照）
  - backend_data_registry_guangdong/sessions/**/workflow_*_node_results.json（DAG 节点结果）

用法（在仓库根目录，Python 3.11 环境）：
  python -I projects/guangdong/docs/evaluation-samples/extract_samples.py \
      --registry backend/backend_data_registry_guangdong \
      --out projects/guangdong/docs/evaluation-samples

脱敏规则见同目录 README.md。脚本只读，不修改 registry。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

SALT = b"suyuan-eval-sample-v1"

# 路径归一：容忍 JSON 转义后的多重反斜杠/正斜杠
_PATH_REGISTRY = re.compile(
    r"[A-Za-z]:[\\/]+suyuan-guangdong[\\/]+backend[\\/]+backend_data_registry_guangdong"
)
_PATH_REPO = re.compile(r"[A-Za-z]:[\\/]+suyuan-guangdong")
_PATH_REGISTRY_REL = re.compile(r"backend[\\/]+backend_data_registry_guangdong")

# 自由文本里出现的业务实体（站名、站点编码、运维单位）：脱敏时统一替换。
# 城市/区县属公开行政区划，保留以维持口径可读性；站点名与站点编码才是可识别业务实体。
TERM_REPLACEMENTS = {
    "下埔": "<STATION_NAME>",
    "1026b": "<STATION_CODE>",
    "惠景城": "<STATION_NAME>",
    "202805贝瑟": "<OPERATION_UNIT>",
    "贝瑟": "<OPERATION_UNIT>",
    "广州华粤科技有限公司": "<OPERATION_UNIT>",
    # 压缩提示词与委派 goal 中按名列出的站点
    "清新太和": "<STATION_NAME>",
    "技师学院": "<STATION_NAME>",
    "清城东城": "<STATION_NAME>",
    "凤城街办": "<STATION_NAME>",
    "suyuan-guangdong": "<repo-dir>",
}

# 内网地址（IP:端口）与目录列举中的仓库名
_INTERNAL_HOST = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
# 盘符 + 仓库目录（可能被 JSON 转义成多重反斜杠）
_DRIVE_REPO = re.compile(r"[A-Za-z]:[\\/]+<repo-dir>")

# 工具结果以字符串形式嵌入，用键名定位站点标识再匿名
_STATION_CODE_KV = re.compile(r'("(?:station_code|code)"\s*:\s*")(\d{3,4}[A-Za-z]|[A-Za-z]{1,4}\d{2,6})(")')
_STATION_NAME_KV = re.compile(r'("station_name"\s*:\s*")([^"]{1,32})(")')
# 自由文本里裸写的站点编码（如“编码 9162A”）
_STATION_CODE_BARE = re.compile(r'(?<![\dA-Za-z])(\d{3,4}[A-Za-z])(?![\dA-Za-z])')

# 源会话/运行/快照（真实 ID，仅本脚本内部使用，不写入产物明文）
S1_SESSION = "assistant_session_1796977419076_d52a905xj"
S1_RUN = "b906689a74b44959be928b83e88ec503"
S2_SNAPSHOT = "4b3eeddb75dd9197a3cc0fbb3b550ea52649355f56605810e5ee8115c0b6a1c0"
S2_ORDER = "CH2611301796008325331"
S3_ROOT_SESSION = "report_session_1796889547200_xe9rnrzve"
S3_ROOT_RUN = "2349119bcd1c4740a21e6e498ccf43fc"
S3_WORKFLOW_FILE = "workflow_component-xiabu-coverage-4_node_results.json"
# 样本四：查询工具四种结果状态（success / empty / partial / failed）、52 次模型调用的长会话
S4_SESSION = "query_session_1795918853768_yt46nbj59"
# 样本五：记忆整合读“记忆层名”失败（头号失败根因），随后改读正确路径
# 两段真实会话各自出现不同的层名猜测（memory/facts 与 facts）
S5_SESSIONS = [
    "report_session_1796717711046_833ypjelh_consolidation_50_60",
    "report_session_1793848371291_uz9iqrcuf_consolidation_160_170",
]
# 样本六：上下文压缩（compact 记录 + 工作记忆摘要）
S6_SESSION = "assistant_session_1793806273338_bnvr0j9qr"
S6_RUN = "2f05cd7436ea4e3eba9f1ba9cc3243ba"

# 需要整体匿名的实体类型 -> 前缀
PREFIXES = {
    "order": "ORDER",
    "station": "STATION",
    "device": "DEVICE",
    "unit": "UNIT",
    "user": "USER",
    "session": "SESSION",
    "run": "RUN",
    "request": "REQ",
    "tool_call": "CALL",
    "snapshot": "SNAPSHOT",
    "dataset": "DATASET",
    "workflow": "WORKFLOW",
    "node": "NODE",
    "resource": "RESOURCE",
}


def _ext(path: str) -> str:
    """Windows 长路径前缀，避免 registry 深层目录超 MAX_PATH。"""
    if os.name == "nt" and not path.startswith("\\\\?\\"):
        return "\\\\?\\" + os.path.abspath(path)
    return path


def _read_json(path: str | Path) -> dict:
    with open(_ext(str(path)), encoding="utf-8") as fh:
        return json.load(fh)


class Anon:
    """确定性匿名映射：同一真实值在整份样本集中始终映射到同一匿名 ID。"""

    def __init__(self) -> None:
        self._map: dict[tuple[str, str], str] = {}
        self._counts: dict[str, int] = {}

    def __call__(self, kind: str, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        value = str(value)
        key = (kind, value)
        if key in self._map:
            return self._map[key]
        n = self._counts.get(kind, 0) + 1
        self._counts[kind] = n
        digest = hashlib.sha256(SALT + kind.encode() + b"\0" + value.encode()).hexdigest()[:6]
        anon = f"{PREFIXES[kind]}-{n:03d}-{digest}"
        self._map[key] = anon
        return anon

    def pre(self, kind: str, value: str | None) -> str | None:
        """预登记实体，供后续全量文本替换使用（不改写返回值）。"""
        self(kind, value)
        return value

    def scrub_deep(self, obj):
        """对最终结构做一次全局实体替换：路径、代码块里的真实 ID 也一并匿名。

        只用已登记实体，长串优先，避免部分替换；同时把仓库相对路径前缀收敛为逻辑名。
        """
        replacements = sorted(
            ((real, anon) for (_, real), anon in self._map.items() if real),
            key=lambda item: len(item[0]),
            reverse=True,
        )

        def anon_station(match: re.Match) -> str:
            groups = match.groups()
            if len(groups) == 3:
                return groups[0] + str(self("station", groups[1])) + groups[2]
            return str(self("station", groups[0]))

        def walk(value):
            if isinstance(value, str):
                # 工具结果以字符串嵌入，先按键名匿名站点标识（含 JSON 转义引号）
                value = _STATION_CODE_KV.sub(anon_station, value)
                value = _STATION_NAME_KV.sub(anon_station, value)
                value = _STATION_CODE_BARE.sub(anon_station, value)
                # 业务实体先替换（长串优先），再做路径与 ID 归一
                for real, repl in sorted(TERM_REPLACEMENTS.items(), key=lambda kv: len(kv[0]), reverse=True):
                    value = value.replace(real, repl)
                # 内网 IP:端口 收敛为 <INTERNAL_HOST>
                value = _INTERNAL_HOST.sub("<INTERNAL_HOST>", value)
                # 盘符 + 仓库名 收敛为 <repo>
                value = _DRIVE_REPO.sub("<repo>", value)
                # 工具结果里的路径常被 JSON 转义成多重反斜杠，按 "任意分隔符" 匹配
                value = _PATH_REGISTRY.sub("<registry>", value)
                value = _PATH_REGISTRY_REL.sub("<registry>", value)
                value = _PATH_REPO.sub("<repo>", value)
                for real, anon in replacements:
                    if real in value:
                        value = value.replace(real, anon)
                return value
            if isinstance(value, list):
                return [walk(v) for v in value]
            if isinstance(value, dict):
                return {k: walk(v) for k, v in value.items()}
            return value

        return walk(obj)


def _scrub_paths(value):
    """绝对路径 -> 逻辑占位，避免暴露本机目录与用户。"""
    if isinstance(value, str):
        for marker, replacement in (
            ("M:\\suyuan-guangdong\\backend\\backend_data_registry_guangdong", "<registry>"),
            ("M:/suyuan-guangdong/backend/backend_data_registry_guangdong", "<registry>"),
            ("M:\\suyuan-guangdong", "<repo>"),
            ("M:/suyuan-guangdong", "<repo>"),
        ):
            value = value.replace(marker, replacement)
        return value
    if isinstance(value, list):
        return [_scrub_paths(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_paths(v) for k, v in value.items()}
    return value


def _scrub_entity(obj, anon: Anon, entity_fields: dict[str, str]):
    """按字段名把实体标识替换成匿名 ID（递归）。"""
    if isinstance(obj, list):
        return [_scrub_entity(v, anon, entity_fields) for v in obj]
    if isinstance(obj, dict):
        out = {}
        for key, val in obj.items():
            kind = entity_fields.get(key)
            if kind and isinstance(val, (str, int)) and not isinstance(val, bool):
                out[key] = anon(kind, str(val))
            else:
                out[key] = _scrub_entity(val, anon, entity_fields)
        return out
    return obj


def _load_context_steps(registry: Path, session_id: str, run_id: str) -> list[dict]:
    import hashlib as _h

    root = registry / "context_trajectory" / _h.sha256(session_id.encode()).hexdigest()
    steps = []
    if not root.is_dir():
        return steps
    for name in os.listdir(_ext(str(root))):
        obj = _read_json(root / name)
        if obj.get("run_id") == run_id:
            steps.append(obj)
    steps.sort(key=lambda s: (s.get("started_at") or "", s.get("step_id") or ""))
    return steps


def _load_model_calls(registry: Path, session_id: str, run_id: str | None) -> list[dict]:
    """读取一个会话的模型调用；run_id 为空表示不按运行过滤（整会话）。"""
    import hashlib as _h

    root = registry / "model_trajectory" / _h.sha256(session_id.encode()).hexdigest()
    calls = []
    if not root.is_dir():
        return calls
    for name in os.listdir(_ext(str(root))):
        obj = _read_json(root / name)
        if run_id is None or obj.get("run_id") == run_id:
            calls.append(obj)
    calls.sort(key=lambda c: (c.get("started_at") or "", c.get("request_id") or ""))
    return calls


def _tool_exchange(calls: list[dict]) -> list[dict]:
    """从逐次请求的 messages 增量还原 tool_use / tool_result 配对。

    每次请求的 messages 是累积历史；同一 tool_call_id 只取最早一次出现的入参与
    结果，保证顺序与真实执行一致。
    """
    uses: dict[str, dict] = {}
    results: dict[str, dict] = {}
    order: list[str] = []
    for call in calls:
        for msg in (call.get("request") or {}).get("messages") or []:
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use":
                    tid = part.get("id")
                    if tid and tid not in uses:
                        uses[tid] = {"tool": part.get("name"), "input": part.get("input")}
                        order.append(tid)
                elif part.get("type") == "tool_result":
                    tid = part.get("tool_use_id")
                    if tid and tid not in results:
                        results[tid] = {
                            "is_error": bool(part.get("is_error")),
                            "content": part.get("content"),
                        }
    exchange = []
    for tid in order:
        use = uses.get(tid) or {}
        res = results.get(tid) or {}
        raw = res.get("content")
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        exchange.append({"tool_call_id": tid, "tool": use.get("tool"), "input": use.get("input"),
                         "is_error": res.get("is_error"), "result": text})
    return exchange


def _strip_verbatim(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"…（截断，原长 {len(text)} 字符）"


def _register_station_entities(anon: "Anon", text: str) -> None:
    """从工具原始结果中找出站点标识并预登记，供全量替换。

    只认站点专用键（station_code / station_name）与站点行里的 name+city 组合，
    避免把工具名等无关的 "name" 字段误登记成站点。
    """
    if not text:
        return
    for pattern in (
        re.compile(r'["\']station_code["\']\s*:\s*["\']([^"\']+)["\']'),
        re.compile(r'["\']station_name["\']\s*:\s*["\']([^"\']+)["\']'),
        # Python repr 的站点行：{'name': 'X', 'city': 'Y', ...}
        re.compile(r'["\']name["\']\s*:\s*["\']([^"\']{2,32})["\']\s*,\s*["\']city["\']'),
    ):
        for match in pattern.finditer(text):
            anon.pre("station", match.group(1))


def _summarize_result(text: str) -> dict:
    """拆出「模型入口可见值」与「原始结果规模」，用于区分两者。"""
    visible = _strip_verbatim(text, 420)
    meta = {"model_visible": visible}
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return meta
    if isinstance(obj, dict):
        if "status" in obj:
            meta["status"] = obj.get("status")
        if "success" in obj:
            meta["success"] = obj.get("success")
        if "error" in obj:
            meta["error"] = obj.get("error")
        md = obj.get("metadata") or {}
        if isinstance(md, dict):
            for key in ("total_count", "record_count", "returned_records", "tool_name"):
                if key in md:
                    meta.setdefault("raw_meta", {})[key] = md.get(key)
            for key in ("total_count", "record_count", "returned_records"):
                if key in md:
                    meta.setdefault("raw_meta", {})[key] = md.get(key)
        if obj.get("tool_result_truncated"):
            meta["truncated_before_model"] = True
        data = obj.get("data")
        if isinstance(data, list):
            meta.setdefault("raw_meta", {})["data_len"] = len(data)
    return meta


# --------------------------------------------------------------------------- #
# 样本一：助手多轮对话（取数 -> 工具失败改参重试 -> 最终答复）
# --------------------------------------------------------------------------- #
def build_sample1(registry: Path, anon: Anon) -> dict:
    calls = _load_model_calls(registry, S1_SESSION, S1_RUN)
    steps = _load_context_steps(registry, S1_SESSION, S1_RUN)
    exchange = _tool_exchange(calls)

    # 用户问题：取首个请求中“当前进行的任务”之后的一行
    question = ""
    if calls:
        for msg in calls[0]["request"]["messages"]:
            content = msg.get("content")
            if msg.get("role") == "user" and isinstance(content, str) and "当前进行的任务" in content:
                question = content.split("当前进行的任务", 1)[1].strip().splitlines()[0].strip()
                break

    tool_steps = []
    for item in exchange:
        anon_id = anon("tool_call", item["tool_call_id"])
        _register_station_entities(anon, item["result"] if isinstance(item["result"], str) else "")
        payload = {
            "tool_call_id": anon_id,
            "tool": item["tool"],
            "input": _scrub_paths(item["input"]),
            "is_error": item["is_error"],
            **_summarize_result(item["result"] if isinstance(item["result"], str) else ""),
        }
        tool_steps.append(payload)

    model_calls = []
    for call in calls:
        resp = call.get("response") or {}
        usage = resp.get("usage") or {}
        model_calls.append({
            "request_ref": anon("request", call.get("request_id")),
            "provider": call.get("provider"),
            "model": call.get("model"),
            "status": call.get("status"),
            "stop_reason": resp.get("stop_reason"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "started_at": call.get("started_at"),
        })

    final_answer = ""
    if calls:
        for part in (calls[-1].get("response") or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "text":
                final_answer = part.get("text") or ""
                break

    # 步骤级事件（上下文轨迹）用于对照 tool_attempt 成败与迭代
    iterations = []
    for step in steps:
        events = []
        for event in step.get("events") or []:
            etype = event.get("type")
            if etype in ("model_call", "tool_attempt", "tool_result", "delivery"):
                events.append({
                    "type": etype,
                    "sequence": event.get("sequence"),
                    "tool": event.get("tool"),
                    "tool_call_id": anon("tool_call", event.get("tool_call_id")) if event.get("tool_call_id") else None,
                    "request_ref": anon("request", event.get("request_id")) if event.get("request_id") else None,
                    "success": event.get("success"),
                    "duration_ms": event.get("duration_ms"),
                    "status": event.get("status"),
                })
        iterations.append({
            "step_ref": anon("session", step.get("step_id")),
            "iteration": step.get("iteration"),
            "status": step.get("status"),
            "duration_ms": step.get("duration_ms"),
            "dropped_events": step.get("dropped_events"),
            "events": events,
        })

    return {
        "sample_id": "S1-assistant-tool-trajectory",
        "sample_kind": "agent_trace",
        "title": "一轮降尺度问答：取数、工具失败改参重试、最终答复",
        "source": {
            "entry": "web_assistant",
            "mode": "assistant",
            "session_ref": anon("session", S1_SESSION),
            "run_ref": anon("run", S1_RUN),
            "collected_at": "2026-12-11",
            "desensitized": True,
            "original_hash_invalidated": True,
            "note": "脱敏后正文与原始工件哈希不再对应；原始工件保留在授权 registry 中，仓库只提交本文件。",
        },
        "question": _scrub_paths(question),
        "caliber": {
            "date": "2026-12-10 日均",
            "metric": "PM2.5（μg/m³）",
            "source": "广东城市/站点日空气质量接口，新国标、原始实况、扣沙",
            "station_scope": "全省国控站点",
        },
        "model_calls": model_calls,
        "tool_exchange": tool_steps,
        "steps": iterations,
        "final_answer": _scrub_paths(final_answer),
        "acceptance": {
            "verified": [
                "由最终答复中的条数（118 条/110 站上图标绘）可回查到 query_gd_suncere_station_day_new 的返回摘要。",
                "可见一次真实失败：create_business_chart 报 city_boundary_map 缺 records，随后补 execute_python 再重试成功。",
                "可见一次真实参数错误：首次 cities 以 JSON 字符串传入返回 status=empty，改传数组后返回 118 条。",
                "模型入口可见值与原始结果规模分开记录（model_visible / raw_meta）。",
            ],
            "missing_evidence": [
                "原始 118 条站点的逐条明细未内联（registry 中保留），本样本只保留摘要与计数。",
                "未记录供应商实际收到的完整消息体，只保留入参、工具反馈与用量。",
            ],
            "not_applicable": [
                "本轮不涉及子代理委派，父子运行关系见样本三。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本二：工单审核字段判定（留存超量程 + 语义复核清除）
# --------------------------------------------------------------------------- #
def _find_snapshot(registry: Path, snapshot_id: str) -> dict:
    root = registry / "evaluations"
    for pdir in os.listdir(_ext(str(root))):
        if not pdir.startswith("p-"):
            continue
        for odir in os.listdir(_ext(str(root / pdir))):
            path = root / pdir / odir / "kind-snapshot" / f"{snapshot_id}.json"
            if os.path.exists(_ext(str(path))):
                return _read_json(path)
    raise FileNotFoundError("未找到指定快照")


def _pick(row: dict, keys: list[str]) -> dict:
    return {k: row.get(k) for k in keys if k in row}


ORDER_FIELDS = [
    "WORKINGORDERCODE", "STATIONID", "DEVICEID", "CREATETIME", "FINISHTIME",
    "DDWORKINGORDERTYPE", "DDWORKINGORDERSTATUS", "CURRENTWORKFLOWSTATUS", "MAINTENANCETYPE",
    "ORDERTITLE", "ORDERCONTENT", "DDURGENCYTYPE",
]
FORM_FIELDS = [
    "WORKINGORDERCODE", "STATIONID", "DEVICEBRAND", "DEVICEMODEL", "DEVICECODE", "POLLUTANTTYPE",
    "CALIBRATIONDATE", "FYCHECKROW", "FYCHECKVALUE", "REMARK", "RULEITEMTAG", "CHECKEDATE",
    "REVIEWUSERID", "AUDITUSERID", "PREPARERUSERID",
]


def build_sample2(registry: Path, anon: Anon) -> dict:
    snap = _find_snapshot(registry, S2_SNAPSHOT)
    order = dict(snap["orders"][S2_ORDER])
    dataset = snap["dataset"]
    forms = {}
    for table, rows in (dataset.get("rf_forms") or {}).items():
        hit = [r for r in rows if str(r.get("WORKINGORDERCODE") or r.get("WorkingOrderCode") or "") == S2_ORDER]
        if hit:
            forms[table] = [_pick(r, FORM_FIELDS) for r in hit]

    final = snap["final"]
    items = [i for i in final["items"] if i.get("working_order_code") == S2_ORDER]
    excluded = [i for i in final["semantic_excluded_items"] if i.get("working_order_code") == S2_ORDER]

    record = None
    for rec in (snap.get("original_audit") or {}).get("records") or []:
        if str(rec.get("working_order_code") or rec.get("WORKINGORDERCODE") or "") == S2_ORDER:
            record = rec
            break

    def _issue_view(issue: dict) -> dict:
        keep = ("category", "rule_id", "linked_rule_id", "field", "field_label", "message",
                "rf_table", "rf_form_name", "rf_field", "maintenance_type", "review_stage",
                "review_status", "semantic_conclusion", "decision_evidence", "semantic_exclusion",
                "semantic_remark_review", "original_remark_text", "remark_status")
        return _pick(issue, list(keep))

    entity_fields = {
        "WORKINGORDERCODE": "order", "WorkingOrderCode": "order", "working_order_code": "order",
        "WORKINGORDERID": "order",
        "STATIONID": "station", "station_id": "station",
        "DEVICEID": "device", "device_id": "device",
        "STATIONCODE": "station", "station_code": "station",
        "DEVICECODE": "device", "device_code": "device",
        "OPERATIONUNITID": "unit", "operation_unit_id": "unit", "operation_unit": "unit",
        "PREPARERUSERID": "user", "REVIEWUSERID": "user", "AUDITUSERID": "user",
        "CREATEUSERID": "user", "UPDATEUSERID": "user",
        "station_name": "station", "linked_rule_id": None,
    }
    payload = {
        "sample_id": "S2-audit-field-judgment",
        "sample_kind": "task_result",
        "title": "一张周检工单的字段级判定：量程留存与语义复核清除",
        "source": {
            "execution_ref": anon("run", S2_SNAPSHOT),
            "snapshot_ref": anon("snapshot", S2_SNAPSHOT),
            "dataset_ref": anon("dataset", snap.get("dataset_digest")),
            "collected_at": "2026-12-07",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "order": _scrub_entity(_pick(order, ORDER_FIELDS), anon, entity_fields),
        "rf_forms": _scrub_entity(forms, anon, entity_fields),
        "rule_hits": _scrub_entity([_issue_view(i) for i in items], anon, entity_fields),
        "semantic_excluded": _scrub_entity([_issue_view(i) for i in excluded], anon, entity_fields),
        "original_audit_record": _scrub_entity({
            "audit_level": (record or {}).get("audit_level"),
            "issue_count": (record or {}).get("issue_count"),
            "candidate_issue_count": (record or {}).get("candidate_issue_count"),
            "deterministic_issue_count": (record or {}).get("deterministic_issue_count"),
            "candidate_issues": [_issue_view(i) for i in (record or {}).get("candidate_issues") or []],
        }, anon, entity_fields),
        "standard": {
            "profile": "sample_temperature / THERMO",
            "range": "8-47 ℃",
            "field": "FYCHECKVALUE",
            "source": "backend/app/services/ops_audit/configs/rf_range_profiles.yaml:146",
            "note": "工单原始 DEVICEBRAND 为 TE，审核归一为 THERMO 后套用该区间；48 ℃ 超上限。",
        },
        "expected_judgment": {
            "field_level": "issue",
            "final_list": "issue",
            "excluded_example": "RF_W_PMCHECK 采样管温度项：备注已说明设备 1020 无采样管温度显示，语义复核判定 not_applicable，从最终清单移除。",
        },
        "acceptance": {
            "verified": [
                "字段 FYCHECKVALUE=48 与 THERMO 区间 8-47 ℃ 的数值关系可直接复核。",
                "规则命中、语义复核清除、最终清单三层判定都可从同一快照回查。",
            ],
            "missing_evidence": [
                "缺少业务人员对‘48 ℃ 是否应报’的独立书面判定，本样本的 label 仍是规则/语义输出，不是人工金标准。",
            ],
            "not_applicable": [
                "本轮未做候选阈值回放，只固定历史判定。",
            ],
        },
    }
    return _scrub_paths(payload)


# --------------------------------------------------------------------------- #
# 样本三：DAG 根运行与子运行、节点映射
# --------------------------------------------------------------------------- #
def build_sample3(registry: Path, anon: Anon) -> dict:
    workflow_path = registry / "sessions" / f"agent_session_{S3_ROOT_SESSION}" / "data" / S3_WORKFLOW_FILE
    workflow = _read_json(workflow_path)

    # 根运行的子运行（parent_run_id == root run）
    import hashlib as _h

    lineage_sessions = {
        a.get("source_session_id")
        for lin in (workflow.get("node_lineage") or {}).values()
        for a in lin.get("artifacts") or [] if a.get("source_session_id")
    }
    mdl_root = registry / "model_trajectory" / _h.sha256(S3_ROOT_SESSION.encode()).hexdigest()
    children: dict[str, dict] = {}
    out_of_scope = 0
    for name in os.listdir(_ext(str(mdl_root))):
        obj = _read_json(mdl_root / name)
        if obj.get("parent_run_id") != S3_ROOT_RUN:
            continue
        if obj.get("session_id") not in lineage_sessions:
            # 根运行下还有记忆整合等其他子运行，与本 DAG 无关，只计数不展开
            out_of_scope += 1
            continue
        rid = obj.get("run_id")
        rec = children.setdefault(rid, {
            "run_ref": anon("run", rid),
            "session_ref": anon("session", obj.get("session_id")),
            "parent_run_ref": anon("run", obj.get("parent_run_id")),
            "parent_tool_call_ref": anon("tool_call", obj.get("parent_tool_call_id")),
            "kind": obj.get("kind"),
            "model_call_count": 0,
        })
        rec["model_call_count"] += 1

    nodes = []
    for node in workflow["definition"]["nodes"]:
        nodes.append({
            "task_id": anon("node", node["task_id"]),
            "dependencies": [anon("node", d) for d in node.get("dependencies") or []],
            "target_mode": (node.get("payload") or {}).get("target_mode"),
            "max_attempts": node.get("max_attempts"),
        })

    node_results = {}
    for task_id, res in (workflow.get("node_results") or {}).items():
        node_results[anon("node", task_id)] = {
            "status": res.get("status"),
            "success": res.get("success"),
            "result": _strip_verbatim(
                res.get("result") if isinstance(res.get("result"), str) else json.dumps(res.get("result"), ensure_ascii=False),
                600,
            ),
        }

    lineage = {}
    for task_id, lin in (workflow.get("node_lineage") or {}).items():
        lineage[anon("node", task_id)] = {
            "inputs": [anon("node", i) for i in lin.get("inputs") or []],
            "artifact_source_sessions": sorted({
                anon("session", a.get("source_session_id"))
                for a in lin.get("artifacts") or [] if a.get("source_session_id")
            }),
        }

    return {
        "sample_id": "S3-dag-run-lineage",
        "sample_kind": "agent_trace",
        "title": "DAG 根运行、子运行与节点映射（含多次运行与无父工具调用两类边界）",
        "source": {
            "root_session_ref": anon("session", S3_ROOT_SESSION),
            "root_run_ref": anon("run", S3_ROOT_RUN),
            "workflow_ref": anon("workflow", workflow.get("workflow_id")),
            "collected_at": "2026-12-10",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "workflow_definition": {
            "workflow_ref": anon("workflow", workflow.get("workflow_id")),
            "status": workflow.get("status"),
            "nodes": nodes,
        },
        "child_runs": list(children.values()),
        "out_of_scope_child_calls": out_of_scope,
        "node_results": node_results,
        "node_lineage": lineage,
        "known_ambiguities": [
            "同一次 run_agent_workflow 调用（同一个 parent_tool_call_ref）下并发起了三个节点子运行，只凭父工具调用无法区分节点，必须用 lineage 的 artifact_source_sessions 或节点结果里的会话反查。",
            "根运行下还有 35 条属于记忆整合等其他子运行的模型调用，不属于本 DAG 节点，已单独计数、不展开。",
            "模型调用记录会同时写入子会话与根会话目录，按文件计数会重复；必须按 request_id 去重。",
            "node_results 里 NODE 级 status=success 但 result 文本是 {\"status\": \"failed\"}：节点执行成功不等于业务取数成功，两者要分开判读。",
        ],
        "acceptance": {
            "verified": [
                "三个节点与三个子会话一一对应，可由 node_lineage.artifact_source_sessions 唯一确定。",
                "根运行与子运行的 parent_run_id / parent_tool_call_id 关联可直接核对。",
                "节点执行成功但业务结果失败的情况在样本中真实存在（p-crustal-trace）。",
            ],
            "missing_evidence": [
                "未保留各子运行的完整上下文步骤，只保留调用次数与关联关系。",
            ],
            "not_applicable": [
                "本轮不评测 DAG 节点内容正确性，只验证追溯链路。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本四：查询工具四种结果状态（success / empty / partial / failed）
# --------------------------------------------------------------------------- #
def _status_of(text: str) -> str | None:
    try:
        obj = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    return obj.get("status") if isinstance(obj, dict) else None


def _query_observation(item: dict) -> dict:
    """把一次查询结果压成可核对的结构：状态、条数、完整性、警告、错误。"""
    obs = {
        "tool": item["tool"],
        "input": _scrub_paths(item["input"]),
        "is_error": item["is_error"],
        "status": _status_of(item["result"]),
    }
    try:
        obj = json.loads(item["result"] or "")
    except (TypeError, ValueError):
        obj = None
    if isinstance(obj, dict):
        for key in ("record_count", "returned_records", "data_complete", "summary", "error"):
            if key in obj:
                obs[key] = _strip_verbatim(obj.get(key) if isinstance(obj.get(key), str) else str(obj.get(key)), 300)
        warnings = obj.get("warnings")
        if isinstance(warnings, list):
            obs["warnings"] = [
                {"code": w.get("code"), "message": _strip_verbatim(w.get("message"), 160)}
                for w in warnings if isinstance(w, dict)
            ]
        data = obj.get("data")
        if isinstance(data, list):
            obs["data_len"] = len(data)
            if data and isinstance(data[0], dict):
                obs["data_first_record_keys"] = sorted(data[0].keys())[:12]
    return obs


def build_sample4(registry: Path, anon: Anon) -> dict:
    calls = _load_model_calls(registry, S4_SESSION, None)
    exchange = _tool_exchange(calls)
    observations = [_query_observation(item) for item in exchange]

    # 按状态归类，保证四种状态都有代表
    by_status: dict[str, dict] = {}
    for obs in observations:
        status = obs.get("status") or ("failed" if obs.get("is_error") else "unknown")
        by_status.setdefault(status, obs)

    model_calls = []
    for call in calls:
        usage = (call.get("response") or {}).get("usage") or {}
        model_calls.append({
            "request_ref": anon("request", call.get("request_id")),
            "provider": call.get("provider"),
            "model": call.get("model"),
            "status": call.get("status"),
            "stop_reason": (call.get("response") or {}).get("stop_reason"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "started_at": call.get("started_at"),
        })

    question = ""
    if calls:
        for msg in calls[0]["request"]["messages"]:
            content = msg.get("content")
            if msg.get("role") == "user" and isinstance(content, str) and "当前进行的任务" in content:
                question = content.split("当前进行的任务", 1)[1].strip().splitlines()[0].strip()
                break

    return {
        "sample_id": "S4-query-result-states",
        "sample_kind": "agent_trace",
        "title": "同一次取数任务里的四种结果状态：成功、零行、部分返回、执行失败",
        "source": {
            "entry": "web_assistant",
            "mode": "query",
            "session_ref": anon("session", S4_SESSION),
            "collected_at": "2026-11-29",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "question": _scrub_paths(question),
        "state_examples": by_status,
        "tool_observations": observations,
        "model_calls": model_calls,
        "acceptance": {
            "verified": [
                "success 有数据且 data_complete=true。",
                "empty 返回 record_count=0，能区分“没有数据”与“查询失败”（success=true、status=empty）。",
                "partial 返回 record_count=48、returned_records=24、data_complete=false，并带 HISTORY_BACKFILL_PENDING / BOUNDARY_LAYER_COVERAGE_PARTIAL 两条 warning。",
                "failed 带连接超时原文（10.10.10.137:18405 connect timeout=30），与零行可区分。",
            ],
            "missing_evidence": [
                "未记录接口侧的分页游标与原始请求 ID，只有工具返回体。",
            ],
            "not_applicable": [
                "本轮不评测数值正确性，只验证结果状态可区分。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本五：记忆整合读“记忆层名”失败（头号失败根因）
# --------------------------------------------------------------------------- #
def build_sample5(registry: Path, anon: Anon) -> dict:
    sessions = []
    all_steps = []
    for session_id in S5_SESSIONS:
        exchange = _tool_exchange(_load_model_calls(registry, session_id, None))
        steps = []
        for item in exchange:
            steps.append({
                "tool": item["tool"],
                "input": _scrub_paths(item["input"]),
                "is_error": item["is_error"],
                "status": _status_of(item["result"]),
                "result": _strip_verbatim(item["result"] or "", 700),
            })
        sessions.append({"session_ref": anon("session", session_id), "steps": steps})
        all_steps.extend(steps)

    failed = [s for s in all_steps if s["is_error"]]
    guessed = sorted({str((s["input"] or {}).get("path")) for s in failed
                      if s["tool"] == "read_file" and isinstance(s["input"], dict)})
    return {
        "sample_id": "S5-memory-layer-name-failure",
        "sample_kind": "agent_trace",
        "title": "记忆整合把层名当路径读取：失败原文、后续改用正确工具",
        "source": {
            "mode": "memory_consolidator",
            "session_refs": [s["session_ref"] for s in sessions],
            "collected_at": "2026-12-09",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "findings": [
            f"read_file 把记忆层名当路径，先后尝试了 {', '.join(guessed)}，均报“文件不存在”。",
            "失败提示包含可自愈信息：确认路径拼写、必要时 list_directory 查看目录、相近文件建议。",
            "失败同一会话内模型改用 remember_fact 写入，状态为 created，未再重试错误路径。",
            "写入通道本身正常，问题只在读取路径：同一会话的 remember_fact 全部成功。",
        ],
        "sessions": sessions,
        "acceptance": {
            "verified": [
                "失败原文包含可自愈提示（确认路径拼写 / 相近文件建议）。",
                "失败后模型确实改用正确工具完成写入，不是原地重试。",
            ],
            "missing_evidence": [
                "未记录整合器系统提示词版本，无法确认层名指引是在哪一版被改写。",
            ],
            "not_applicable": [
                "不涉及子代理委派。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本六：上下文压缩（compact 记录 + 工作记忆摘要）
# --------------------------------------------------------------------------- #
def build_sample6(registry: Path, anon: Anon) -> dict:
    calls = _load_model_calls(registry, S6_SESSION, None)
    compact_records = [c for c in calls if c.get("kind") == "compact"]
    main_calls = [c for c in calls if c.get("kind") == "main"]

    compact = None
    if compact_records:
        rec = compact_records[0]
        req = rec.get("request") or {}
        resp = rec.get("response") or {}
        compact = {
            "request_ref": anon("request", rec.get("request_id")),
            "prompt": _strip_verbatim((req.get("messages") or [{}])[0].get("content") or "", 1200),
            "summary": _strip_verbatim(
                "".join(p.get("text") or "" for p in (resp.get("content") or []) if isinstance(p, dict)),
                1600,
            ),
            "usage": resp.get("usage"),
        }

    token_trend = []
    for call in main_calls:
        usage = (call.get("response") or {}).get("usage") or {}
        msgs = (call.get("request") or {}).get("messages") or []
        chars = 0
        for m in msgs:
            c = m.get("content")
            if isinstance(c, str):
                chars += len(c)
            elif isinstance(c, list):
                for p in c:
                    if isinstance(p, dict):
                        chars += len(p.get("text") or "") + len(p.get("content") or "")
        token_trend.append({
            "request_ref": anon("request", call.get("request_id")),
            "message_count": len(msgs),
            "request_chars": chars,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        })

    return {
        "sample_id": "S6-context-compaction",
        "sample_kind": "agent_trace",
        "title": "长会话上下文压缩：压缩提示词、工作记忆摘要与逐轮上下文体积",
        "source": {
            "entry": "web_assistant",
            "mode": "assistant",
            "session_ref": anon("session", S6_SESSION),
            "run_ref": anon("run", S6_RUN),
            "collected_at": "2026-11-04",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "compact_record": compact,
        "token_trend": token_trend,
        "acceptance": {
            "verified": [
                "压缩提示词明确要求“Return plain text only. Do not call tools. Do not invent facts.”。",
                "压缩摘要如实记录“历史里只有任务、没有工具结果”，没有编造结论。",
                "逐轮 request_chars 与 input_tokens 可对照，能看到压缩后的回落。",
            ],
            "missing_evidence": [
                "未记录触发压缩的阈值配置与上下文预算版本。",
            ],
            "not_applicable": [
                "不评测压缩后答案质量，只看压缩行为与留痕。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本七：子代理委派（assistant -> office）
# --------------------------------------------------------------------------- #
def build_sample7(registry: Path, anon: Anon) -> dict:
    import hashlib as _h

    parent_calls = _load_model_calls(registry, S6_SESSION, None)
    parent_exchange = _tool_exchange(parent_calls)
    delegations = [r for r in parent_exchange if r["tool"] == "call_sub_agent"]

    child_sessions = []
    for item in delegations:
        inp = item.get("input") or {}
        if isinstance(inp, dict) and inp.get("session_id"):
            child_sessions.append(inp["session_id"])

    children = []
    for sid in dict.fromkeys(child_sessions):
        child_calls = _load_model_calls(registry, sid, None)
        if not child_calls:
            continue
        first = child_calls[0]
        last = child_calls[-1]
        children.append({
            "session_ref": anon("session", sid),
            "run_ref": anon("run", first.get("run_id")),
            "kind": first.get("kind"),
            "parent_run_id_present": bool(first.get("parent_run_id")),
            "parent_tool_call_id_present": bool(first.get("parent_tool_call_id")),
            "model_call_count": len(child_calls),
            "first_request_ref": anon("request", first.get("request_id")),
            "last_answer": _strip_verbatim(
                "".join(p.get("text") or "" for p in ((last.get("response") or {}).get("content") or []) if isinstance(p, dict)),
                600,
            ),
        })

    delegation_rows = []
    for item in delegations:
        inp = item.get("input") or {}
        delegation_rows.append({
            "tool_call_ref": anon("tool_call", item.get("tool_call_id")),
            "target_mode": inp.get("target_mode") if isinstance(inp, dict) else None,
            "session_ref": anon("session", inp.get("session_id")) if isinstance(inp, dict) else None,
            "run_in_background": inp.get("run_in_background") if isinstance(inp, dict) else None,
            "goal": _strip_verbatim(inp.get("goal") if isinstance(inp, dict) else "", 500),
            "is_error": item["is_error"],
            "status": _status_of(item["result"]),
        })

    return {
        "sample_id": "S7-subagent-delegation",
        "sample_kind": "agent_trace",
        "title": "主助手委派子代理：委派入参、子会话、父子标识缺失情况",
        "source": {
            "entry": "web_assistant",
            "mode": "assistant",
            "session_ref": anon("session", S6_SESSION),
            "collected_at": "2026-11-04",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "delegations": delegation_rows,
        "child_sessions": children,
        "known_ambiguities": [
            "该批子会话的 parent_run_id / parent_tool_call_id 均为空：只能靠委派入参里的 session_id 关联父子，不能凭时间猜选。",
            "同一子会话可能经历多次委派（先提取、再写入文件），只凭会话 ID 无法区分是哪一次委派产生的运行。",
        ],
        "acceptance": {
            "verified": [
                "委派入参里的 session_id 能唯一对应到子会话目录。",
                "子会话的模型调用次数与最终答复可回查。",
            ],
            "missing_evidence": [
                "父运行与子运行的显式父子标识缺失（parent_run_id/parent_tool_call_id 为空），需要靠 session_id 兜底。",
            ],
            "not_applicable": [
                "不评测子代理产出内容。",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# 样本八：审核工单负样本（人工判 no_issue）
# --------------------------------------------------------------------------- #
def build_sample8(registry: Path, anon: Anon) -> dict:
    root = registry / "evaluations"
    labeled = None
    for pdir in os.listdir(_ext(str(root))):
        if not pdir.startswith("p-"):
            continue
        for odir in os.listdir(_ext(str(root / pdir))):
            dd = root / pdir / odir / "kind-dataset"
            if not dd.is_dir():
                continue
            for f in os.listdir(_ext(str(dd))):
                obj = _read_json(dd / f)
                for case in obj.get("cases") or []:
                    label = (case.get("label") or {})
                    if label.get("label") == "no_issue":
                        labeled = {"dataset_name": obj.get("name"), "case": case}
                        break
                if labeled:
                    break
            if labeled:
                break
        if labeled:
            break
    if labeled is None:
        raise FileNotFoundError("未找到人工标 no_issue 的负样本")

    case = labeled["case"]
    entity_fields = {"order_code": "order", "session_id": "session", "verification_id": None, "author": "user"}
    payload = {
        "sample_id": "S8-audit-negative-control",
        "sample_kind": "task_result",
        "title": "人工核验的审核负样本：一个被判无问题的工单",
        "source": {
            "dataset_name": labeled["dataset_name"],
            "dataset_ref": anon("dataset", labeled["dataset_name"]),
            "collected_at": "2026-12-09",
            "desensitized": True,
            "original_hash_invalidated": True,
        },
        "case": _scrub_entity(case, anon, entity_fields),
        "acceptance": {
            "verified": [
                "标签来源为 agent_submitted_feedback，作者与记录时间齐全。",
                "证据路径指向原始快照里的具体字段（工单状态、维护类型、附件名）。",
            ],
            "missing_evidence": [
                "source_status=not_refetched：标注后未重新回源核对，证据只引用当时快照。",
                "只有 1 例负样本，不能据此估计漏报率。",
            ],
            "not_applicable": [
                "本轮不比较候选规则。",
            ],
        },
    }
    return _scrub_paths(payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True, help="backend_data_registry_guangdong 绝对路径")
    parser.add_argument("--out", required=True, help="样本输出目录")
    args = parser.parse_args()

    registry = Path(args.registry)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    anon = Anon()
    # 预先登记源标识，以便对代码块、路径中的真实 ID 做全量替换
    anon.pre("session", S1_SESSION)
    anon.pre("run", S1_RUN)
    anon.pre("snapshot", S2_SNAPSHOT)
    anon.pre("order", S2_ORDER)
    anon.pre("session", S3_ROOT_SESSION)
    anon.pre("run", S3_ROOT_RUN)
    anon.pre("session", S4_SESSION)
    for _s5 in S5_SESSIONS:
        anon.pre("session", _s5)
    anon.pre("session", S6_SESSION)
    anon.pre("run", S6_RUN)

    samples = {
        "sample-01-assistant-trajectory.json": build_sample1(registry, anon),
        "sample-02-audit-field-judgment.json": build_sample2(registry, anon),
        "sample-03-dag-run-lineage.json": build_sample3(registry, anon),
        "sample-04-query-result-states.json": build_sample4(registry, anon),
        "sample-05-memory-layer-name-failure.json": build_sample5(registry, anon),
        "sample-06-context-compaction.json": build_sample6(registry, anon),
        "sample-07-subagent-delegation.json": build_sample7(registry, anon),
        "sample-08-audit-negative-control.json": build_sample8(registry, anon),
    }
    for name, payload in samples.items():
        # 最后一层全局替换：路径、代码块、自由文本里残留的真实标识
        payload = anon.scrub_deep(payload)
        path = out / name
        with open(_ext(str(path)), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=False)
            fh.write("\n")
        print(f"wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
