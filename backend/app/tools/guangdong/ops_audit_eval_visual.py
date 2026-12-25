"""图片识别阶段的评测：生产口径枚举、分层抽样、图片封存、回放与盲评预标。

案例单位是（工单, 规则, 附件）。每个案例的预测：

- ``issue``：规则命中、识别证据达到晋升门槛、附件语义复核确认；
- ``no_issue``：规则未命中，或命中后被复核撤销；
- ``unsupported``：不确定转人工、识别失败、照片不适用、证据不足、规则未启用。

回放与生产走同一条规则代码，只在三处显式注入：图片用封存内容（不再访问附件源）、
每次真实调用模型前经过限额通知点、候选的参数/提示词/启用清单按上下文覆盖。
调用量超过限额时整次实验作废，不把部分结果当完整实验。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import shutil
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from app.agent.evaluation.jobs import EvaluationRequestError
from app.services.ops_audit import vision_store
from app.services.ops_audit.rules import attachment_ocr_rules
from app.services.ops_audit.rules.multipoint_curve_visual_rules import (
    DATE_TASK as MULTIPOINT_DATE_TASK,
    WATERMARK_RULE_ID as MULTIPOINT_WATERMARK_RULE,
)
from app.services.ops_audit.rules.sup_watermark_rules import WATERMARK_RULE_ID as SUP_WATERMARK_RULE
from app.services.ops_audit.semantic import ocr_adapter
from .ops_audit_eval_cases import VISUAL_SCOPE, VISUAL_STAGE, make_case
from .ops_audit_eval_replay_runner import _flatten

REVIEW_STAGE = "attachment_semantic_review"
MANUAL_REVIEW_STAGE = "manual_visual_review"
CLEANING_RULE = attachment_ocr_rules.CLEANING_PHOTO_TIME_RULE_ID
HALFYEAR_RULE = attachment_ocr_rules.HALFYEAR_STATION_PHOTO_DATE_RULE_ID
FLOW_RULE_IDS = sorted({rule_id for rules in attachment_ocr_rules.FLOW_VISUAL_RULES_BY_TABLE.values() for rule_id in rules})
ALL_VISUAL_RULE_IDS = (
    *FLOW_RULE_IDS,
    CLEANING_RULE,
    HALFYEAR_RULE,
    MULTIPOINT_WATERMARK_RULE,
    SUP_WATERMARK_RULE,
)
# 不进入图片识别评测的任务：参考流量计证书走文档 OCR，不属于现场照片规则。
EXCLUDED_TASK_TYPES = frozenset({"reference_flowmeter_certificate"})

# 盲评预标与标注页共用的"规则问题"：只描述要判断什么，不含任何自动审核结论。
RULE_QUESTIONS = {
    "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH": "颗粒物流量校准照片上的流量读数，与RF表单填写的校准前/校准后流量是否一致？",
    "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH": "气体流量检查照片上仪器面板显示的流量值，与RF表单填写的示值流量是否一致？",
    "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH": "气体流量检查照片上外接流量计的测量值，与RF表单填写的实测流量是否一致？",
    attachment_ocr_rules.FLOW_PHOTO_WATERMARK_TIME_RULE_ID: "流量/校准照片的水印日期与时间，是否与RF表单的检查日期及运维时分窗口一致？",
    CLEANING_RULE: "两周清洗照片的水印打卡日期，是否与清洗表单填写的检查日期在同一天？",
    HALFYEAR_RULE: "站点设备半年维护照片的水印日期，是否落在流程记录的维护日期范围内？",
    attachment_ocr_rules.O3_TRANSFER_SIX_POINT_RULE_ID: "臭氧量值传递记录中，初始浓度更新后，六次传递结果是否仍有旧日期或旧批次未重填？",
    MULTIPOINT_WATERMARK_RULE: "多点校准曲线照片的水印拍摄日期，是否与RF表单检查日期一致？",
    "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH": "颗粒物校准膜检查照片上的MASS系数/校准膜读数，与RF表单填写的检查值是否一致？",
    "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH": "颗粒物温度压力检查照片上的温度、气压读数，与RF表单填写值是否一致？",
    SUP_WATERMARK_RULE: "组分站现场照片水印的站点、坐标或时间，是否与工单站点和检查日期一致？",
}
assert set(RULE_QUESTIONS) == set(ALL_VISUAL_RULE_IDS)

# 多点校准没有曲线截图时，标注页对这条案例的说明。规则这时没有读任何图，直接以"资料不足"
# 转人工；页面给标注人看的是这张表单下实际上传的图片，不是规则本来要读的曲线图。
NO_CURVE_LABEL = "未上传曲线截图"
# 与"要判断的问题"互补：问题卡已说明没有曲线截图、为何转人工，这里只说下面这些照片是什么。
NO_CURVE_NOTICE = "下面是这张表单下实际上传的照片，不是曲线图；自动审核没有读取它们。"

SEAL_SCHEMA_VERSION = 1
PRELABEL_SCHEMA_VERSION = 1
DEFAULT_RARE_FLOOR = 3
DEFAULT_MAX_VISION_CALLS = 1000
MAX_REPEAT = 3
# 待标注清单里三类抽样的上限：命中待判不抽样（全部列出）。
WORKLIST_SAMPLE_LIMITS = {"visual_cleared_sample": 20, "visual_manual_review": 20, "visual_miss_sample": 30}
OUTPUT_REASONS = (
    "rule_disabled", "task_error", "not_applicable", "image_unavailable", "recognition_failed", "no_hit",
    "evidence_below_gate", "manual_review", "confirmed_by_review", "cleared_by_review", "pending_review",
)

PRELABEL_PROMPT = (
    "你是运维工单审核员。只根据这张现场照片回答下面的问题，不要参考、也不要猜测任何自动审核结论。\n"
    "附件文件名：{filename}\n"
    "要判断的问题：{question}\n"
    "表单填写值（供比对）：{form_values}\n"
    '只输出JSON：{{"label":"issue|no_issue|uncertain","confidence":0到1,"reason":"一句话依据，写出照片中看到的数值或文字"}}\n'
    "issue＝照片证据表明问题存在；no_issue＝照片证据表明问题不存在；"
    "uncertain＝照片看不清、不是对应类型的照片或无法判断。"
)


class VisionBudgetExceeded(Exception):
    """视觉调用超过限额：整次实验作废。"""


class VisualReplayCancelled(Exception):
    """作业已取消：不再发起模型调用。"""


class VisualReplayError(EvaluationRequestError):
    """视觉回放无法完成（链路预检失败、封存缺失等），结果不可用。"""


# 封存失败的来源在映射里的占位：不是一个合法的内容哈希，取图必然失败并报"封存图片缺失"。
_UNSEALED = "unsealed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(value: Any, limit: int = 300) -> Any:
    return value[:limit] + "…" if isinstance(value, str) and len(value) > limit else value


def _code(task: dict) -> str:
    return str(task.get("working_order_code") or "")


def _item_source(item: dict | None) -> str:
    return str((item or {}).get("source_path") or "")


# ---- 枚举：生产口径的视觉任务与案例 ----


@dataclass(frozen=True)
class Target:
    """一条案例对应的识别对象：某张（或某一组）附件上的某条规则。"""

    rule_id: str
    table: str | None
    attachment: str
    filename: str | None
    recognition_task: str | None
    sources: tuple[str, ...] = ()


def task_targets(task: dict) -> list[Target]:
    """一个视觉任务覆盖的（规则, 表单, 附件）组合，与识别分派同口径。"""
    task_type = task.get("task_type")
    item = task.get("item") or {}
    source = _item_source(item)
    filename = item.get("filename")
    if task_type == "flow_visual":
        return [
            Target(rule_id, table, source, filename,
                   attachment_ocr_rules.flow_visual_recognition_task(rule_id, table), (source,))
            for table, rules in attachment_ocr_rules.flow_visual_rule_targets(task)
            for rule_id in rules
        ]
    if task_type == "two_week_cleaning_photo_time":
        return [Target(CLEANING_RULE, "RF_TW_CleanCuttingHead", source, filename, "two_week_cleaning_photo_time", (source,))]
    if task_type == "halfyear_station_photo_date":
        return [Target(HALFYEAR_RULE, "RF_HY_STATIONDEVICEMAINTAIN", source, filename, "halfyear_station_photo_date", (source,))]
    if task_type == "multipoint_curve_visual":
        table = str(task.get("table") or "")
        sources = tuple(sorted(_item_source(candidate) for candidate in task.get("candidate_items") or []))
        # 一个任务的多张曲线图是一组证据：案例身份取整组，不拆到单张图。
        attachment = f"{table}:{'|'.join(sources)}" if sources else f"{table}:(无曲线图片)"
        # 会议口径不做曲线梯度识别：只剩水印日期一项，读日期走在线 OCR。
        return [Target(MULTIPOINT_WATERMARK_RULE, table, attachment, None, MULTIPOINT_DATE_TASK, sources)]
    if task_type == "sup_watermark":
        return [Target(SUP_WATERMARK_RULE, None, source, filename, "sup_watermark", (source,))]
    return []


def case_for_target(code: str, target: Target) -> dict:
    return make_case(VISUAL_STAGE, code, VISUAL_SCOPE, rule_id=target.rule_id,
                     table=target.table, attachment=target.attachment)


def build_visual_cases(tasks: list[dict]) -> list[dict]:
    """视觉案例 = 任务覆盖的全部（工单, 规则, 附件）。

    包含未启用的规则：它们在基线里是 unsupported(rule_disabled)，候选启用后才有
    判定，"启用某条规则"这一候选的影响因此可以比较。案例上不带识别侧信息：
    身份只由（阶段, 工单, 范围, 规则, 表单, 附件）决定，标注页按标识重建案例时才能对上。
    """
    cases, seen = [], set()
    for task in tasks:
        for target in task_targets(task):
            case = case_for_target(_code(task), target)
            if case["id"] in seen or not case["order_code"]:
                continue
            seen.add(case["id"])
            cases.append(case)
    return cases


def plan_visual_tasks(dataset: dict, order_codes: list[str] | None = None) -> list[dict]:
    """用生产口径枚举视觉任务，不调模型。枚举时按全部规则启用取任务超集。"""
    from app.services import ops_work_order_audit_engine as audit_engine
    from app.services.ops_audit.visual_config import use_visual_overrides

    placeholder = Path(tempfile.gettempdir()) / "ops_audit_eval_visual_plan"
    with use_visual_overrides(enabled_rule_ids=sorted(ALL_VISUAL_RULE_IDS)):
        plan = audit_engine.audit_dataset(
            _flatten(dataset, order_codes), enable_visual=True, enable_non_visual=True,
            visual_evidence_dir=placeholder, visual_plan_only=True,
        )
    return [task for task in plan.get("visual_tasks", []) if task.get("task_type") not in EXCLUDED_TASK_TYPES]


def visual_strata(tasks: list[dict]) -> dict[str, list[str]]:
    """按候选表单分层：一个工单属于哪一层，由它会触发哪些表单的视觉规则决定。"""
    strata: dict[str, set[str]] = defaultdict(set)
    for task in tasks:
        tables = sorted({target.table or "组分站水印" for target in task_targets(task)})
        if tables and _code(task):
            strata[",".join(tables)].add(_code(task))
    return {key: sorted(codes) for key, codes in sorted(strata.items())}


def stratified_sample(strata: dict[str, list[str]], *, sample_size: int, rare_floor: int = DEFAULT_RARE_FLOOR,
                      seed: int | None = None) -> dict:
    """分层抽样：稀有表单保底，其余按层大小比例分配；同一输入与种子结果可复现。"""
    if sample_size < 1 or rare_floor < 1:
        raise ValueError("sample_size 与 rare_floor 须为正整数")
    sizes = {key: len(codes) for key, codes in strata.items()}
    total = sum(sizes.values())
    if total <= sample_size:
        return {"order_codes": sorted(code for codes in strata.values() for code in codes),
                "strata": [{"stratum": key, "orders": sizes[key], "selected": sizes[key]} for key in sorted(strata)],
                "seed": seed, "candidate_orders": total, "sample_size": total}
    floors = {key: min(rare_floor, size) for key, size in sizes.items()}
    if sum(floors.values()) >= sample_size:
        # 保底已超预算：每层至少一单，余量按层大小分配。
        allocation = {key: 1 for key in sizes}
        weights = dict(sizes)
    else:
        allocation = dict(floors)
        weights = {key: size - floors[key] for key, size in sizes.items()}
    if sum(weights.values()) == 0:
        weights = dict(sizes)
    remaining = sample_size - sum(allocation.values())
    weight_total = sum(weights.values())
    shares = {key: remaining * value / weight_total for key, value in weights.items()}
    # 最大余数法：先按比例取整（不超过层大小），再按小数部分从大到小补齐。
    for key in sizes:
        allocation[key] += min(int(shares[key]), sizes[key] - allocation[key])
    left = sample_size - sum(allocation.values())
    for key in sorted(sizes, key=lambda key: (-(shares[key] - int(shares[key])), -sizes[key], key)):
        if left <= 0:
            break
        if allocation[key] < sizes[key]:
            allocation[key] += 1
            left -= 1
    rng = random.Random(seed)
    chosen, rows = [], []
    for key in sorted(strata):
        codes = list(strata[key])
        rng.shuffle(codes)
        picked = sorted(codes[: allocation[key]])
        chosen.extend(picked)
        rows.append({"stratum": key, "orders": sizes[key], "selected": len(picked)})
    return {"order_codes": sorted(chosen), "strata": rows, "seed": seed,
            "candidate_orders": total, "sample_size": len(chosen)}


def sample_seed(dataset: dict, sample_size: int, rare_floor: int, seed: int | None = None) -> int:
    """种子默认取数据集摘要：同一数据集、同样参数的抽样可复现。"""
    if seed is not None:
        return int(seed)
    material = f'{dataset.get("dataset_key") or dataset.get("snapshot_id")}|{sample_size}|{rare_floor}'
    return int.from_bytes(hashlib.sha256(material.encode("utf-8")).digest()[:8], "big")


# ---- 封存：回放输入与冻结时的图片内容一致 ----


def _scope_digest(order_codes: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(order_codes)).encode("utf-8")).hexdigest()


def seal_images(sources: dict[str, str | None], *, on_progress: Callable[[int, int], None] | None = None,
                should_stop: Callable[[], bool] | None = None, workers: int = 4) -> tuple[dict, dict]:
    """取回每张附件图片并写入内容寻址存储。返回（成功：来源 → 身份，失败：来源 → 原因）。

    只取图和落盘，不调模型。取消后不再取新的图片，本次封存作废。
    """
    images, failed = {}, {}
    ordered = sorted(sources)

    def seal(source: str) -> tuple[str, dict]:
        if should_stop is not None and should_stop():
            raise VisualReplayCancelled("封存已取消")
        return source, ocr_adapter.seal_image(source)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ordered) or 1))) as pool:
        futures = [pool.submit(seal, source) for source in ordered]
        try:
            for done, future in enumerate(as_completed(futures), start=1):
                source, identity = future.result()
                if identity.get("status") == "success":
                    images[source] = {"sha256": identity["sha256"], "media_type": identity["media_type"],
                                      "bytes": identity["bytes"], "filename": sources[source]}
                else:
                    failed[source] = {"failure_type": identity.get("failure_type") or "seal_failed",
                                      "error": str(identity.get("error") or "封存失败")[:300],
                                      "filename": sources[source]}
                if on_progress is not None and (done % 20 == 0 or done == len(ordered)):
                    on_progress(done, len(ordered))
        finally:
            for pending in futures:
                pending.cancel()
    return images, failed


def save_seal(store, snapshot_id: str, order_codes: list[str], images: dict, failed: dict) -> tuple[str, dict]:
    record = {"schema_version": SEAL_SCHEMA_VERSION, "snapshot_id": snapshot_id, "scope": _scope_digest(order_codes),
              "order_count": len(order_codes), "images": images, "failed": failed, "sealed_at": _now()}
    return store.put("visual_seal", record), record


def find_seal(store, snapshot_id: str, order_codes: list[str]) -> tuple[str, dict] | None:
    """同一冻结快照、同一工单范围的封存记录；取最新一条。"""
    scope = _scope_digest(order_codes)
    found = []
    for artifact_id in store.list_ids("visual_seal"):
        record = store.get("visual_seal", artifact_id)
        if (isinstance(record, dict) and record.get("schema_version") == SEAL_SCHEMA_VERSION
                and record.get("snapshot_id") == snapshot_id and record.get("scope") == scope):
            found.append((artifact_id, record))
    if not found:
        return None
    return max(found, key=lambda pair: pair[1].get("sealed_at") or "")


# ---- 配置：基线取部署现状，候选按路径打补丁 ----


def deployment_visual_config() -> dict:
    """部署当前生效的视觉配置。评测基线据此冻结，不冒充"审核当期配置"。"""
    from app.services.ops_audit import config as config_module
    from app.services.ops_audit import visual_config

    configured = config_module.load_semantic_review_profiles().get("flow_visual_enabled_rule_ids")
    if isinstance(configured, list):
        enabled = sorted({str(rule_id) for rule_id in configured if str(rule_id).strip()})
    else:
        # 与规则代码的回退一致：没有配置清单时，规则模块自身的规则号全部启用。
        enabled = sorted(set(attachment_ocr_rules.OCR_RULE_IDS) | set(ALL_VISUAL_RULE_IDS))
    return {
        "profile": visual_config.load_visual_profile(),
        "prompts": visual_config.load_visual_prompts(),
        "enabled_rule_ids": enabled,
        "vision_target": ocr_adapter.vision_target_summary(),
    }


def candidate_visual_config(baseline: dict, changes: list) -> tuple[dict, list]:
    """在基线副本上按路径打补丁；返回（候选配置, 声明的路径）。"""
    if not isinstance(changes, list) or not changes:
        raise ValueError("候选实验须提供 visual_changes（path 数组 + value）")
    candidate = json.loads(json.dumps(baseline, ensure_ascii=False))
    declared = []
    for change in changes:
        path = change.get("path") if isinstance(change, dict) else None
        if not isinstance(path, list) or not path or "value" not in change:
            raise ValueError("配置修改需要 path 数组与 value")
        node: Any = candidate
        try:
            for key in path[:-1]:
                if isinstance(node, list):
                    node = node[int(key)]
                else:
                    node = node[key]
            last = path[-1]
            if isinstance(node, list):
                node[int(last)] = change["value"]
            elif isinstance(node, dict) and str(last) in node:
                node[str(last)] = change["value"]
            else:
                raise KeyError(last)
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            raise ValueError(f"视觉配置路径无效：{'/'.join(map(str, path))}") from exc
        declared.append([str(part) for part in path])
    _validate_visual_config(candidate, reference=baseline.get("prompts"))
    return candidate, declared


def _validate_visual_config(config: dict, *, reference: dict | None = None) -> None:
    """校验候选配置。占位符以基线提示词为准：候选只能沿用该提示词已声明的占位符集合。"""
    from app.services.ops_audit import visual_config

    profile, prompts = config.get("profile"), config.get("prompts")
    if not isinstance(profile, dict) or set(profile) != set(visual_config.DEFAULT_VISUAL_PROFILE):
        raise ValueError("候选 profile 必须包含且只包含既有的视觉参数键")
    for key, default in visual_config.DEFAULT_VISUAL_PROFILE.items():
        try:
            visual_config._coerce(key, default, str(profile[key]))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"视觉参数不是合法数值：profile.{key}") from exc
    if not isinstance(prompts, dict) or not prompts:
        raise ValueError("候选 prompts 必须是非空对象")
    if reference is None:
        reference = visual_config.load_visual_prompts()
    placeholders = lambda text: set(re.findall(r"\{\{\s*([a-z_]+)\s*\}\}", str(text)))  # noqa: E731
    for key, text in prompts.items():
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"识别提示词不能为空：prompts.{key}")
        # 占位符由规则代码在调用时替换；候选只能沿用基线已有的占位符集合。
        if placeholders(text) - placeholders(str((reference or {}).get(str(key), ""))):
            raise ValueError(f"候选提示词新增了未声明的占位符：prompts.{key}")
    enabled = config.get("enabled_rule_ids")
    if (not isinstance(enabled, list) or len(set(map(str, enabled))) != len(enabled)
            or not set(map(str, enabled)) <= set(ALL_VISUAL_RULE_IDS)):
        raise ValueError("enabled_rule_ids 必须是已知视觉规则号的列表")
    target = config.get("vision_target") or {}
    if not isinstance(target, dict) or set(target) - {"provider", "model", "api_mode"}:
        raise ValueError("vision_target 只接受 provider / model / api_mode")
    if target:
        from app.services.llm_service import llm_service

        # 未知通道会被模型服务静默换成默认通道：候选说换了模型、实际没换，结果无法归因。
        provider, model = str(target.get("provider") or ""), str(target.get("model") or "")
        if (provider and provider not in llm_service.PROVIDER_CONFIG) or bool(provider) != bool(model):
            raise ValueError("vision_target 须同时给出已配置的 provider 与 model")


def flat_changes(baseline: Any, candidate: Any, prefix: tuple = ()) -> list[dict]:
    """基线与候选配置的扁平差异（路径、旧值、新值）。"""
    if isinstance(baseline, dict) and isinstance(candidate, dict):
        return [row for key in sorted(set(baseline) | set(candidate), key=str)
                for row in flat_changes(baseline.get(key), candidate.get(key), (*prefix, str(key)))]
    if isinstance(baseline, list) and isinstance(candidate, list):
        return [row for index in range(max(len(baseline), len(candidate)))
                for row in flat_changes(baseline[index] if index < len(baseline) else None,
                                        candidate[index] if index < len(candidate) else None, (*prefix, index))]
    return [] if baseline == candidate else [{"path": [str(part) for part in prefix],
                                              "baseline": baseline, "candidate": candidate}]


@contextmanager
def _pinned_target(config: dict) -> Iterator[dict[str, str]]:
    """按配置里记录的调用目标解析通道；没有记录时用当前对话模型链路。"""
    from app.services.llm_service import llm_service

    # 与引擎给任务加 llm_target 同一做法：use_provider_model 是请求级上下文，不改全局通道。
    target = config.get("vision_target") or {}
    if target.get("provider") and target.get("model"):
        with llm_service.use_provider_model(target["provider"], target["model"]):
            yield ocr_adapter._effective_target()
    else:
        yield ocr_adapter._effective_target()


# ---- 限额与用量 ----


@dataclass
class CallBudget:
    """真实调用模型前的限额：超限或取消后，所有后续调用立即失败。"""

    limit: int | None
    should_stop: Callable[[], bool] | None = None
    used: int = 0
    exceeded: bool = False
    cancelled: bool = False
    by_task: Counter = field(default_factory=Counter)
    by_model: Counter = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def before_call(self, info: dict) -> None:
        with self._lock:
            if self.exceeded:
                raise VisionBudgetExceeded(f"视觉调用已超过限额 {self.limit}，本次实验作废")
            if self.cancelled or (self.should_stop is not None and self.should_stop()):
                self.cancelled = True
                raise VisualReplayCancelled("视觉回放已取消")
            if self.limit is not None and self.used >= self.limit:
                self.exceeded = True
                raise VisionBudgetExceeded(
                    f"视觉调用超过限额 {self.limit}，本次实验作废；请确认调用量后提高 max_vision_calls"
                )
            self.used += 1
            self.by_task[str(info.get("task") or "")] += 1
            self.by_model[f'{info.get("provider")}/{info.get("model")}'] += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {"limit": self.limit, "used": self.used, "exceeded": self.exceeded,
                    "by_task": dict(self.by_task), "by_model": dict(self.by_model)}


class _RecognitionLog:
    """线程安全的识别输出记录：每个（图片内容, 任务, 提示词）的模型原文，缓存命中同样记录。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.rows: list[dict] = []

    def __call__(self, info: dict) -> None:
        with self._lock:
            self.rows.append({key: info.get(key) for key in
                              ("image_sha256", "task", "prompt", "source", "mode", "text", "cache")})

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.rows)

    def by_image_task(self) -> dict[tuple[str, str], dict]:
        return {(str(row["image_sha256"]), str(row["task"])): row for row in self.snapshot()}


def merge_stats(snapshots: list[dict]) -> dict:
    """多次调用统计的合计。实际调用量 = 请求数 - 缓存命中数。"""
    outcomes, cache_hits, by_task, failed_by_task, tokens = (Counter() for _ in range(5))
    for snapshot in snapshots:
        outcomes.update(snapshot.get("outcomes") or {})
        cache_hits.update(snapshot.get("cache_hits") or {})
        by_task.update(snapshot.get("by_task") or {})
        failed_by_task.update(snapshot.get("failed_by_task") or {})
        tokens.update(snapshot.get("tokens") or {})
    calls = sum(outcomes.values())
    hits = sum(cache_hits.values())
    return {"calls": calls, "success": int(outcomes.get("success", 0)), "outcomes": dict(outcomes),
            "cache_hits": dict(cache_hits), "cache_hit_count": hits, "by_task": dict(by_task),
            "failed_by_task": dict(failed_by_task), "tokens": dict(tokens),
            "failed": calls - int(outcomes.get("success", 0)), "model_calls": calls - hits,
            "errors": [dict(row) for snapshot in snapshots for row in snapshot.get("errors") or []][:20]}


# ---- 回放 ----


def _brief(value: Any, depth: int = 0) -> Any:
    """识别结果与证据的可读摘要：保留标量与短列表，过深或过长的原样截断。"""
    if isinstance(value, dict):
        if depth >= 3 or len(value) > 40:
            return _clip(json.dumps(value, ensure_ascii=False, default=str), 400)
        return {str(key): _brief(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [_brief(item, depth + 1) for item in value[:12]] + ([f"…共 {len(value)} 项"] if len(value) > 12 else [])
    return _clip(value) if isinstance(value, str) else value


def _evidence(issue: dict) -> dict:
    raw = issue.get("evidence")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _recognition_brief(rows: list[dict], snapshot: dict, name: str) -> dict | list | None:
    """规则从这张（组）图读到了什么；没看图或识别失败时说明原因。"""
    if rows:
        outputs = []
        for row in rows:
            try:
                data = json.loads(str(row.get("text") or ""))
            except (TypeError, ValueError):
                data = None
            outputs.append({"status": "success", "data": _brief(data) if isinstance(data, dict) else _clip(row.get("text")),
                            "image_sha256": row.get("image_sha256"), "cache": row.get("cache")})
        return outputs[0] if len(outputs) == 1 else outputs
    if name in snapshot.get("failed_by_task", {}):
        error = next((row["error"] for row in snapshot.get("errors", []) if row.get("task") == name), "")
        return {"status": "failed", "error": _clip(error)}
    if name in snapshot.get("by_task", {}):
        return {"status": "no_output"}
    return {"status": "not_attempted"}


def replay_visual(dataset: dict, tasks: list[dict], cases: list[dict], *, config: dict, sealed: dict,
                  budget: CallBudget, repeat: int = 1, concurrency: int = 8, unsealed: dict | None = None,
                  on_progress: Callable[[int, int], None] | None = None) -> dict:
    """在封存图片上重放视觉规则：识别 → 读数比对/水印判定 → 附件语义复核。

    封存失败的来源也进映射（指向一个不存在的哈希）：回放宁可判为"图片不可用"，
    也不回到附件源重新取图，否则回放输入会悄悄变化。
    """
    from app.services import ops_work_order_audit_engine as audit_engine
    from app.services.ops_audit.config import review_stage_for_rule
    from app.services.ops_audit.final_issue_list import _gated_visual_reason

    enabled = set(config.get("enabled_rule_ids") or [])
    overrides = {"profile": config["profile"], "prompts": config["prompts"], "enabled_rule_ids": sorted(enabled)}
    target = config.get("vision_target") or {}
    llm_target = ({"provider": target["provider"], "model": target["model"]}
                  if target.get("provider") and target.get("model") else None)
    image_map = {**{source: _UNSEALED for source in (unsealed or {})},
                 **{source: image["sha256"] for source, image in sealed.items()}}
    log = _RecognitionLog()
    # 提交线程里的注入客户端（离线回放、测试）要显式带进线程池任务，否则任务会去调真实模型。
    injected = ocr_adapter.current_vision_client()

    # 预检按本次实验的调用目标探测（候选换了模型时探测的就是新模型）；失败则一次模型调用都不发。
    with _pinned_target(config):
        preflight = ocr_adapter.preflight_vision_target()
    if preflight.get("status") == "failed":
        raise VisualReplayError(
            f"视觉链路预检失败（{preflight.get('failure_type')}）：{preflight.get('error')}；本次实验未执行"
        )

    case_ids = {case["id"] for case in cases}
    evidence_root = Path(tempfile.mkdtemp(prefix="ops-audit-visual-replay-"))
    plan: list[tuple[dict, list[Target], Any]] = []
    planned_ids = set()
    for original in tasks:
        targets = task_targets(original)
        if not any(target.rule_id in enabled for target in targets):
            continue
        task = dict(original)
        if task.get("task_type") == "multipoint_curve_visual":
            task["evidence_dir"] = evidence_root / re.sub(r"[^0-9A-Za-z_\-.]", "_", _code(task))
        if llm_target:
            task["llm_target"] = llm_target
        stats = ocr_adapter.VisionStats()
        task.update({"stats": stats, "image_map": image_map, "call_guard": budget.before_call,
                     "observer": log, "visual_overrides": overrides})
        if injected is not None:
            task["client"] = injected
        planned_ids.add(id(original))
        plan.append((task, targets, stats))

    results: dict[int, tuple[list[dict], str | None]] = {}
    aborted: Exception | None = None
    try:
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            futures = {pool.submit(audit_engine._run_one_flow_visual_task, task): index
                       for index, (task, _targets, _stats) in enumerate(plan)}
            for done, future in enumerate(as_completed(futures), start=1):
                index = futures[future]
                try:
                    results[index] = ([asdict(issue) for issue in future.result()], None)
                except (VisionBudgetExceeded, VisualReplayCancelled) as exc:
                    aborted = exc  # 超限或取消：整次实验作废，不再等待其余任务
                    for pending in futures:
                        pending.cancel()
                    break
                except Exception as exc:  # 单任务失败只记该任务，不让一条坏数据毁掉整批
                    results[index] = ([], f"{type(exc).__name__}: {exc}"[:200])
                if on_progress is not None:
                    on_progress(done, len(plan))
    finally:
        shutil.rmtree(evidence_root, ignore_errors=True)
    if aborted is not None:
        raise aborted

    recognized = log.by_image_task()
    outputs: dict[str, dict] = {}
    details: dict[str, dict] = {}
    review_jobs: list[tuple[dict, Target, dict]] = []

    def classify(target: Target, hits: list[dict], error: str | None, snapshot: dict) -> tuple[str, str]:
        if target.rule_id not in enabled:
            return "unsupported", "rule_disabled"
        if error:
            return "unsupported", "task_error"
        if hits:
            if _gated_visual_reason(hits[0]) is not None:
                return "unsupported", "evidence_below_gate"
            stage = review_stage_for_rule(target.rule_id)
            return ("unsupported", "manual_review") if stage == MANUAL_REVIEW_STAGE else ("issue", "pending_review")
        name = target.recognition_task
        if name and name not in snapshot.get("by_task", {}):
            return "unsupported", "not_applicable"
        if name and name in snapshot.get("failed_by_task", {}):
            if snapshot.get("outcomes", {}).get("sealed_image_unavailable"):
                return "unsupported", "image_unavailable"
            return "unsupported", "recognition_failed"
        return "no_issue", "no_hit"

    for index, (task, targets, stats) in enumerate(plan):
        issues, error = results.get(index, ([], "not_executed"))
        snapshot = stats.snapshot()
        for target in targets:
            case = case_for_target(_code(task), target)
            if case["id"] not in case_ids:
                continue
            hits = [issue for issue in issues if issue.get("rule_id") == target.rule_id]
            prediction, reason = classify(target, hits, error, snapshot)
            rows = [recognized[(image_map[source], str(target.recognition_task))]
                    for source in target.sources if target.recognition_task and source in sealed
                    and (image_map[source], target.recognition_task) in recognized]
            evidence = _evidence(hits[0]) if hits else {}
            image_shas = [image_map[source] for source in target.sources if source in sealed]
            details[case["id"]] = {
                "task_type": task.get("task_type"), "table": target.table, "rule_id": target.rule_id,
                "attachment": {"identity": target.attachment, "filename": target.filename,
                               "sources": list(target.sources), "image_sha256": image_shas},
                "recognition": _recognition_brief(rows, snapshot, str(target.recognition_task)) if target.recognition_task else None,
                "hit": ({"message": _clip(hits[0].get("message")), "evidence": _brief({
                    key: value for key, value in evidence.items()
                    if key not in {"working_order_code", "vision_data", "evidence_images"}})} if hits else None),
                "prediction": prediction, "reason": reason,
                **({"error": error} if error else {}),
            }
            outputs[case["id"]] = {"prediction": prediction, "reason": reason}
            if prediction == "issue":
                review_jobs.extend((case, target, hit) for hit in hits)

    # 规则全部未启用的任务不执行：其案例一律记为规则未启用。
    for task in tasks:
        if id(task) in planned_ids:
            continue
        for target in task_targets(task):
            case = case_for_target(_code(task), target)
            if case["id"] in case_ids:
                outputs[case["id"]] = {"prediction": "unsupported", "reason": "rule_disabled"}
                details[case["id"]] = {
                    "task_type": task.get("task_type"), "table": target.table, "rule_id": target.rule_id,
                    "attachment": {"identity": target.attachment, "filename": target.filename,
                                   "sources": list(target.sources),
                                   "image_sha256": [image_map[source] for source in target.sources if source in sealed]},
                    "recognition": None, "hit": None, "prediction": "unsupported", "reason": "rule_disabled",
                }

    judge_usage = {"calls": 0, "failed": 0, "latency_ms": []}
    if review_jobs:
        _apply_review(dataset, review_jobs, outputs, details, judge_usage)

    # 重复识别接在主回放之后：进度沿用同一分子分母，不回退。
    stability = _stability_passes(log, config, budget, repeat,
                                  (lambda done, total: on_progress(len(plan) + done, len(plan) + total))
                                  if on_progress is not None else None)

    stats_objects = [stats for (_task, _targets, stats) in plan]
    usage = merge_stats([stats.snapshot() for stats in stats_objects])
    if usage["calls"] and not usage["success"]:
        first_error = next((row.get("error") for stats in stats_objects for row in stats.snapshot().get("errors", [])), "")
        raise VisualReplayError(
            f"视觉识别全部失败（{usage['failed']} 次请求，无一次成功）：{first_error or '原因未知'}；本次实验未产出结果"
        )
    usage["latency_ms"] = ocr_adapter._latency_summary(sorted(value for stats in stats_objects for value in stats.latencies))
    usage["judge"] = {"calls": judge_usage["calls"], "failed": judge_usage["failed"],
                      "latency_ms": ocr_adapter._latency_summary(sorted(judge_usage["latency_ms"]))}
    usage["budget"] = budget.snapshot()
    return {"outputs": outputs, "details": details, "usage": usage, "funnel": rule_funnel(cases, outputs, details),
            "stability": stability, "preflight": preflight}


def _apply_review(dataset: dict, review_jobs: list, outputs: dict, details: dict, judge_usage: dict) -> None:
    """命中项交附件语义复核（与生产同一批复核函数）；同一案例多处命中时以最严重结论为准。"""
    from app.services.ops_audit.semantic import reviewer

    records_by_code: dict[str, dict] = {}
    issue_to_cases: dict[int, list[tuple[dict, dict]]] = defaultdict(list)
    for case, target, hit in review_jobs:
        code = case["order_code"]
        record = records_by_code.setdefault(code, {
            "working_order_code": code, "station_id": None, "order_type": None, "maintenance_type": None,
            "finish_time": None, "audit_level": "需语义复核", "attachment_count": 1,
            "attachment_review_required": True, "attachment_review_rules": [], "workflow_steps": [],
            "rf_tables": [], "scoring_issues": [],
        })
        record["scoring_issues"].append(hit)
        issue_to_cases[id(hit)].append((case, target))
        if hit.get("rule_id") not in record["attachment_review_rules"]:
            record["attachment_review_rules"].append(hit.get("rule_id"))
    tasks = [task for task in reviewer.build_semantic_review_tasks({"records": list(records_by_code.values())}).get("tasks", [])
             if task.get("review_kind") == "attachment_issue_semantic"]
    orders = {str(row.get("WORKINGORDERCODE") or ""): row for row in dataset.get("orders", [])}
    details_by_code = reviewer._group_details_by_order_code(dataset.get("details", []))
    forms_by_code = reviewer._group_rf_forms_by_order_code(dataset.get("rf_forms", {}))

    def llm_json(prompt, text, *, context=None):
        judge_usage["calls"] += 1
        started = time.monotonic()
        raw = reviewer._call_semantic_llm_json(prompt, text, context=context)
        judge_usage["latency_ms"].append((time.monotonic() - started) * 1000)
        if not isinstance(raw, dict):
            judge_usage["failed"] += 1
        return raw

    results = reviewer._review_attachment_issue_tasks_batch(
        tasks, records_by_code, orders, details_by_code, forms_by_code, llm_json=llm_json,
    )
    verdicts: dict[str, list[dict]] = defaultdict(list)
    rank = {"confirmed_issue": 2, "needs_followup": 1, "cleared": 0}
    for result in results.values():
        for case, _target in issue_to_cases.get(id(result.get("source_issue")), []):
            verdicts[case["id"]].append(result)
    for case_id, rows in verdicts.items():
        best = max(rows, key=lambda row: rank.get(str(row.get("judgment")), 1))
        judgment = str(best.get("judgment") or "needs_followup")
        prediction, reason = {"confirmed_issue": ("issue", "confirmed_by_review"),
                              "cleared": ("no_issue", "cleared_by_review")}.get(judgment, ("unsupported", "pending_review"))
        outputs[case_id] = {"prediction": prediction, "reason": reason}
        details[case_id].update({"prediction": prediction, "reason": reason, "review": {
            "judgment": judgment, "verdict": (best.get("attachment_issue_review") or {}).get("verdict"),
            "confidence": best.get("confidence"),
            "reason": _clip((best.get("attachment_issue_review") or {}).get("reason")),
            "conclusion": _clip(best.get("conclusion")), "hit_count": len(rows),
        }})


def _stability_passes(log: _RecognitionLog, config: dict, budget: CallBudget, repeat: int,
                      on_progress: Callable[[int, int], None] | None) -> dict:
    """重复识别：对本次用到的每个（图片, 任务, 提示词）再识别 repeat-1 遍（绕过缓存），比较输出是否一致。"""
    unique: dict[tuple, dict] = {}
    for row in log.snapshot():
        unique.setdefault((str(row.get("image_sha256")), str(row.get("task")), str(row.get("prompt"))), row)
    if repeat <= 1 or not unique:
        return {"passes": 1, "requests": len(unique), "identical": len(unique),
                "identical_rate": 1.0 if unique else None, "unstable": [], "unstable_count": 0}
    variants = {key: {str(row.get("text"))} for key, row in unique.items()}
    from app.services.ops_audit.visual_config import use_visual_overrides

    with _pinned_target(config) as target:
        for _pass in range(2, repeat + 1):
            for done, (key, row) in enumerate(unique.items(), start=1):
                source = str(row.get("source"))
                digest = str(row.get("image_sha256"))
                stats = ocr_adapter.VisionStats()
                with ocr_adapter.use_vision_stats(stats), ocr_adapter.use_vision_image_map({source: digest}), \
                        ocr_adapter.use_vision_call_guard(budget.before_call), ocr_adapter.use_vision_cache_bypass(), \
                        use_visual_overrides(profile=config["profile"], prompts=config["prompts"],
                                             enabled_rule_ids=sorted(config.get("enabled_rule_ids") or [])):
                    result = ocr_adapter._call_vision_model(
                        source, target=target, mode=str(row.get("mode") or "flow_visual"),
                        prompt=str(row.get("prompt")), task=str(row.get("task")),
                    )
                if result.get("status") == "success":
                    variants[key].add(str(result.get("text")))
                if on_progress is not None:
                    on_progress(done, len(unique))
    unstable = [{"image_sha256": key[0], "task": key[1], "variants": len(values)}
                for key, values in variants.items() if len(values) > 1]
    return {"passes": repeat, "requests": len(variants), "identical": len(variants) - len(unstable),
            "identical_rate": (len(variants) - len(unstable)) / len(variants) if variants else None,
            "unstable": unstable[:50], "unstable_count": len(unstable)}


def rule_funnel(cases: list[dict], outputs: dict, details: dict) -> dict:
    """每条规则的漏斗：案例数 → 各类去向。命中的案例按复核后的最终去向计数。"""
    funnel: dict[str, Counter] = defaultdict(Counter)
    for case in cases:
        row = funnel[str(case.get("rule_id") or "")]
        row["cases"] += 1
        reason = str((outputs.get(case["id"]) or {}).get("reason") or "missing")
        row[reason] += 1
        if (outputs.get(case["id"]) or {}).get("prediction") == "issue":
            row["predicted_issue"] += 1
    return {rule_id: {"rule_id": rule_id, "cases": int(row["cases"]),
                      "predicted_issue": int(row["predicted_issue"]),
                      **{reason: int(row[reason]) for reason in OUTPUT_REASONS},
                      "unclassified": int(sum(count for key, count in row.items()
                                              if key not in {"cases", "predicted_issue", *OUTPUT_REASONS}))}
            for rule_id, row in sorted(funnel.items())}


# ---- 盲评预标 ----


def prelabel_prompt(filename: str | None, question: str, form_values: dict) -> str:
    return PRELABEL_PROMPT.format(filename=str(filename or "（未命名）"), question=question,
                                  form_values=json.dumps(form_values, ensure_ascii=False, default=str))


def target_form_values(task: dict, target: Target) -> dict:
    """预标与标注页看到的表单值：规则要比对的列排在最前，其后是同一张表单的其余列。

    只含表单填写的内容，不包含任何识别或审核结论。
    """
    task_type = task.get("task_type")
    values: dict[str, Any] = {}
    if task_type == "flow_visual":
        focus = focus_form_fields(task, target)
        for table, form in task.get("forms") or []:
            if table == target.table and isinstance(form, dict):
                prefix = f"{table}."
                # 要比对的列即使没填也列出来：比对列空着本身就是判断依据。
                values.update({f"{prefix}{name}": _form_value(form.get(name)) for name, _ in focus})
                values.update(_scalar_fields(form, prefix=prefix))
    elif task_type == "two_week_cleaning_photo_time":
        # 参照是清洗表单填写的检查日期（按污染物对应），不是流程时段。
        values["check_dates"] = list(task.get("check_dates") or [])
        if task.get("pollutant"):
            values["pollutant"] = task.get("pollutant")
    elif task_type == "halfyear_station_photo_date":
        values["maintenance_windows"] = [f"{start} ~ {end}" for start, end in (task.get("windows") or [])][:6]
        values["check_step"] = "CheckOrder"
    elif task_type == "multipoint_curve_visual":
        values.update({"pollutant": task.get("pollutant"), "unit": task.get("unit"),
                       "form_concentrations": list(task.get("form_concentrations") or [])})
        values.update(_scalar_fields(task.get("form") or {}))
    elif task_type == "sup_watermark":
        values.update({"checkdate": task.get("checkdate"), "watermark_check": _brief(task.get("watermark_check") or {})})
    return values


def _form_value(value: Any) -> Any:
    return None if value in (None, "") else _clip(str(value), 60)


# 值比对规则会拿去与照片比对的表单列：列随规则的比对分支，说法取自规则问题里的用词。
GAS_DISPLAY_RULE = "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH"
GAS_MEASURED_RULE = "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH"
PM_FLOW_RULE = "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH"
PM_MEMBRANE_RULE = "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"
PM_TEMP_PRESSURE_RULE = "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH"
# 季度气表的量程点：规则从文件名解析点位，解析不出时列出全部点位（清单取规则里的同一份）。
QUARTERLY_FLOW_POINTS = attachment_ocr_rules._QUARTERLY_FLOW_POINTS
MONTHLY_FLOW_GASES = ("SO2", "NO2", "CO", "O3")
# 流量/校准照片水印规则读的检查日期列，以及给出运维时分窗口的列。窗口列直接取规则里的同一份清单：
# 规则补了列而这里没跟上时，标注页就看不到规则实际在读的列。CREATEDATE 是没有检查日期列时的日期参照。
FLOW_PHOTO_DATE_FIELDS = ("CHECKDATE", *attachment_ocr_rules._FLOW_PHOTO_WINDOW_START_FIELDS,
                          *attachment_ocr_rules._FLOW_PHOTO_WINDOW_END_FIELDS, "CREATEDATE")


def focus_form_fields(task: dict, target: Target) -> list[tuple[str, str]]:
    """这条案例的规则要比对的表单列 ``[(列名, 说法)]``，按比对顺序；规则不比对表单值时为空。

    列与规则同源：量程点、角色、污染物都调用规则自己的解析函数，规则改了这里跟着变
    （测试用真实规则函数核对）。说法取自规则问题里的用词，不从列名缩写猜含义；
    字典里已有名字的列说法留空，由显示名补上。
    """
    rules = attachment_ocr_rules
    rule_id = target.rule_id
    if task.get("task_type") != "flow_visual":
        return []
    table, item = target.table, task.get("item") or {}
    form = next((row for name, row in task.get("forms") or []
                 if name == table and isinstance(row, dict)), {})
    if rule_id == rules.FLOW_PHOTO_WATERMARK_TIME_RULE_ID:
        # 水印规则按检查日期与运维时分窗口判断：窗口取自表单的开始/结束列（见 _flow_photo_reference_windows）。
        return [(name, "") for name in FLOW_PHOTO_DATE_FIELDS if form.get(name) not in (None, "")]
    if table == "RF_Q_GaseousFlowCheck" and rule_id in (GAS_DISPLAY_RULE, GAS_MEASURED_RULE):
        # 季度气表：示值 = 仪器显示（DF），测值 = 流量计测量（RF）；照片点位的角色与本规则不同时列出全部点位，
        # 没辨出点位（``实测8.5L``）时同样列出全部点位。文件名没写角色（``8500流量``）的照片：
        # 两条规则都对示值、测值两个槽位比对。
        role = "display" if rule_id == GAS_DISPLAY_RULE else "measured"
        own = ("DF", "示值流量") if role == "display" else ("RF", "实测流量")
        found = rules._quarterly_flow_point_role(item)
        photo_point, photo_role = found if found else (None, None)
        if photo_role is None and photo_point:
            slots = [("DF", "示值流量"), ("RF", "实测流量")]
        else:
            slots = [own]
        # 照片点位的角色与本规则不同、或没辨出点位（``实测8.5L``）时列出全部点位。
        points = (photo_point,) if photo_point and photo_role in (None, role) else QUARTERLY_FLOW_POINTS
        return [(f"{prefix}_Valuve_{point}", f"{name} · {point}% 点") for prefix, name in slots for point in points]
    if table == "RF_M_GASEOUSFLOWCHECK" and rule_id in (GAS_DISPLAY_RULE, GAS_MEASURED_RULE):
        # 月度气表：只比对型号在视觉范围内、且文件名点到的污染物；照片角色与本规则相反时没有可比的列。
        role = "display" if rule_id == GAS_DISPLAY_RULE else "measured"
        photo_role = rules._gas_flow_photo_value_role(item)
        allowed = rules._monthly_flow_allowed_gases(form)
        named = rules._gas_flow_filename_pollutants(item)
        if photo_role not in (None, role):
            return []
        prefix = "DISPLAYVALUE" if role == "display" else "MEASUREDVALUE"
        return [(f"{prefix}{gas}", "") for gas in MONTHLY_FLOW_GASES
                if gas in allowed and (not named or gas in named)]
    if table == "RF_TW_PmFlowCalibrate" and rule_id == PM_FLOW_RULE:
        return [(name, f"校准{'前' if name.startswith('Prev') else '后'}流量 · {name[-1]}")
                for name in rules._pm_flow_calibration_comparison_fields(item)]
    if table in rules.PM_MEMBRANE_VISUAL_RULE_TABLES and rule_id == PM_MEMBRANE_RULE:
        profile = rules._pm_membrane_profile(table) or {}
        return [(profile[key], "") for key in ("original_field", "check_field") if profile.get(key)]
    if table in rules.PM_TEMP_PRESSURE_VISUAL_RULE_TABLES and rule_id == PM_TEMP_PRESSURE_RULE:
        profile = rules._pm_temp_pressure_filename_profile(item)
        return [(f"{pollutant}CHECK{'TEMP' if metric == 'temperature' else 'PRES'}{slot}VALUE", "")
                for pollutant in profile["pollutants"] for metric in ("temperature", "pressure")
                if profile[metric] for slot in ("1", "2")]
    return []


def _scalar_fields(form: dict, *, prefix: str = "", limit: int = 40) -> dict:
    values = {}
    for key in sorted(form):
        value = form[key]
        if str(key).startswith("_") or value in (None, "", [], {}):
            continue
        if isinstance(value, (str, int, float, bool)):
            values[f"{prefix}{key}"] = _clip(str(value), 60)
        if len(values) >= limit:
            break
    return values


def prelabel_cases(tasks: list[dict], cases: list[dict], *, config: dict, sealed: dict, budget: CallBudget,
                   rule_ids: Iterable[str] | None = None, concurrency: int = 1,
                   on_progress: Callable[[int, int], None] | None = None) -> dict:
    """盲评预标：模型只看照片、规则问题与表单值，不看规则的命中与复核结论。

    识别调用与回放同一延迟量级（推理型模型单次可达分钟级），并发数与回放共用
    视觉配置；预算闸口与统计都按调用粒度收集，进度在完成线程里汇总上报。
    """
    image_map = {source: image["sha256"] for source, image in sealed.items()}
    wanted = {str(rule_id) for rule_id in rule_ids or []}
    case_ids = {case["id"] for case in cases}
    pending: list[tuple[dict, dict, Target]] = []
    for task in tasks:
        for target in task_targets(task):
            case = case_for_target(_code(task), target)
            if case["id"] in case_ids and (not wanted or target.rule_id in wanted):
                pending.append((case, task, target))

    def run_one(case: dict, task: dict, target: Target) -> tuple[str, dict, Any]:
        # 线程池工作线程不继承提交线程的上下文（Python 3.11）：注入的评测客户端与
        # 候选钉住的模型通道不显式带进线程，就会绕过注入照常调真实模型、或用错通道
        # ——与引擎给任务带上下文同一处理。
        with _pinned_target(config), ocr_adapter.enter_vision_context(captured):
            sealed_sources = [source for source in target.sources if source in image_map]
            if not target.sources or not sealed_sources:
                # 没有曲线截图的多点案例本来就没有图可读，与"照片未封存"是两回事，原因要写准。
                reason = "没有曲线截图，规则未读图，未预标" if _without_curve_image(task) else "照片未封存"
                return case["id"], {"label": "uncertain", "confidence": None, "reason": reason}, None
            if len(target.sources) > 1:
                # 多张曲线图是一组证据，单张图回答不了规则问题：不预标，留给人工判定。
                return case["id"], {"label": "uncertain", "confidence": None,
                                    "reason": "多图组合未预标，需人工判定",
                                    "image_sha256": [image_map[source] for source in sealed_sources]}, None
            source = sealed_sources[0]
            prompt = prelabel_prompt(target.filename, RULE_QUESTIONS.get(target.rule_id, target.rule_id),
                                     target_form_values(task, target))
            stats = ocr_adapter.VisionStats()
            with ocr_adapter.use_vision_stats(stats), ocr_adapter.use_vision_image_map({source: image_map[source]}), \
                    ocr_adapter.use_vision_call_guard(budget.before_call):
                result = ocr_adapter.extract_attachment_json(
                    source, prompt=prompt, task=f"prelabel:{target.rule_id}", provider="flow_visual",
                )
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        label = str(data.get("label") or "").strip().lower()
        if result.get("status") != "success" or label not in {"issue", "no_issue", "uncertain"}:
            # 预标没有给出有效判定时记 uncertain 并保留原因：不猜测，也不中断整批。
            return case["id"], {"label": "uncertain", "confidence": None,
                                "reason": _clip(str(result.get("error") or "模型未给出有效判定")),
                                "status": result.get("status")}, stats
        confidence = data.get("confidence")
        try:
            confidence = min(1.0, max(0.0, float(confidence))) if confidence is not None else None
        except (TypeError, ValueError):
            confidence = None
        return case["id"], {"label": label, "confidence": confidence,
                            "reason": _clip(str(data.get("reason") or "")),
                            "image_sha256": image_map[source]}, stats

    records: dict[str, dict] = {}
    stats_objects: list[Any] = []
    captured = ocr_adapter.vision_context()
    with _pinned_target(config) as target_info:
        # 与回放同一道预检：链路读不了图时整批预标作废，不拿一次次的失败结果去凑"不确定"。
        preflight = ocr_adapter.preflight_vision_target()
        if preflight.get("status") == "failed":
            raise VisualReplayError(
                f"视觉链路预检失败（{preflight.get('failure_type')}）：{preflight.get('error')}；预标未执行"
            )
        workers = max(1, min(int(concurrency or 1), len(pending) or 1))
        if workers == 1:
            for done, (case, task, target) in enumerate(pending, start=1):
                case_id, record, stats = run_one(case, task, target)
                records[case_id] = record
                if stats is not None:
                    stats_objects.append(stats)
                if on_progress is not None and (done % 10 == 0 or done == len(pending)):
                    on_progress(done, len(pending))
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(run_one, case, task, target) for case, task, target in pending]
                try:
                    for done, future in enumerate(as_completed(futures), start=1):
                        case_id, record, stats = future.result()
                        records[case_id] = record
                        if stats is not None:
                            stats_objects.append(stats)
                        if on_progress is not None and (done % 10 == 0 or done == len(pending)):
                            on_progress(done, len(pending))
                finally:
                    for pending_future in futures:
                        pending_future.cancel()
    usage = merge_stats([stats.snapshot() for stats in stats_objects])
    usage["latency_ms"] = ocr_adapter._latency_summary(sorted(value for stats in stats_objects for value in stats.latencies))
    usage["budget"] = budget.snapshot()
    return {"cases": records, "model": {key: target_info.get(key) for key in ("provider", "model", "api_mode")},
            "prompt_sha256": hashlib.sha256(PRELABEL_PROMPT.encode("utf-8")).hexdigest(), "usage": usage}


def save_prelabel(store, dataset_id: str, dataset_key: str, record: dict, usage: dict) -> str:
    """预标按数据集族（dataset_key）登记：人工标注会产生新版本，预标结论不应随版本失效。"""
    return store.put("visual_prelabel", {
        "schema_version": PRELABEL_SCHEMA_VERSION, "dataset_id": dataset_id, "dataset_key": dataset_key,
        "created_at": _now(), "prompt_sha256": record["prompt_sha256"], "model": record["model"],
        "cases": record["cases"], "usage": usage, "case_count": len(record["cases"]),
    })


def latest_prelabel(store, dataset_key: str) -> tuple[str, dict] | None:
    found = []
    for artifact_id in store.list_ids("visual_prelabel"):
        record = store.get("visual_prelabel", artifact_id)
        if (isinstance(record, dict) and record.get("dataset_key") == dataset_key
                and record.get("schema_version") == PRELABEL_SCHEMA_VERSION):
            found.append((artifact_id, record))
    return max(found, key=lambda pair: pair[1].get("created_at") or "") if found else None


def prelabel_agreement(cases: list[dict], prelabel: dict | None) -> dict:
    """人工标签与预标的一致率。预标不是真值：这个数只说明人工抽检与预标是否一致。"""
    rows: dict[str, Counter] = defaultdict(Counter)
    predictions = (prelabel or {}).get("cases") or {}
    for case in cases:
        row = rows[str(case.get("rule_id") or "")]
        row["cases"] += 1
        label = (case.get("label") or {}).get("label")
        if label not in {"issue", "no_issue"}:
            row["unlabeled"] += 1
            continue
        prediction = (predictions.get(case["id"]) or {}).get("label")
        if prediction not in {"issue", "no_issue"}:
            row["prelabel_uncertain"] += 1
            continue
        row["compared"] += 1
        row["agree" if prediction == label else "disagree"] += 1

    def finish(row: Counter) -> dict:
        compared = int(row["compared"])
        return {**{key: int(row[key]) for key in ("cases", "unlabeled", "prelabel_uncertain", "compared", "agree", "disagree")},
                "agreement": int(row["agree"]) / compared if compared else None}

    overall = Counter()
    for row in rows.values():
        overall.update(row)
    return {"overall": finish(overall), "by_rule": {rule_id: finish(row) for rule_id, row in sorted(rows.items())}}


# ---- 待标注清单（四类） ----


VISUAL_WORKLIST_SCHEMA_VERSION = 1
VISUAL_WORKLIST_KINDS = ("visual_hit_pending", "visual_cleared_sample", "visual_manual_review", "visual_miss_sample")
# 输出去向 → 清单类别。命中待判取复核确认与复核未定的两类；证据不足被门槛挡下的
# 命中与"只给待人工复核"的规则一样，需要有人去看。
_REASON_KIND = {"confirmed_by_review": "visual_hit_pending", "pending_review": "visual_hit_pending",
                "cleared_by_review": "visual_cleared_sample",
                "manual_review": "visual_manual_review", "evidence_below_gate": "visual_manual_review",
                "no_hit": "visual_miss_sample"}
# （类别, 优先级, 抽样上限键或 None, 标题, 说明）。命中待判不抽样：报出的问题全部要有人判。
_WORKLIST_SPECS = (
    ("visual_hit_pending", 1, None, "命中待判",
     "规则报出问题并进入清单或待核验，需确认是否确为问题"),
    ("visual_cleared_sample", 2, "visual_cleared_sample", "复核撤销抽样",
     "规则报出后被复核清除；清除错了就是漏报，需确认清除是否正确"),
    ("visual_manual_review", 3, "visual_manual_review", "转人工抽样",
     "规则只给出待人工复核，需确认是问题、不是问题，还是照片无法判断"),
    ("visual_miss_sample", 4, "visual_miss_sample", "未命中抽样",
     "规则未报问题；若其中有真问题，说明规则漏报"),
)


def visual_worklist_items(cases: list[dict], outputs: dict, rng: random.Random) -> list[dict]:
    """按输出去向分四类。清单只带案例 ID：识别值、命中详情、复核结论和预标都不进清单，
    抽检页提交判定后才揭晓（见 reveal）。"""
    groups: dict[str, list[str]] = defaultdict(list)
    for case in cases:
        output = outputs.get(case["id"]) or {}
        kind = _REASON_KIND.get(str(output.get("reason") or ""))
        if kind is not None:
            groups[kind].append(case["id"])
    items = []
    for kind, priority, limit_key, title, reason in _WORKLIST_SPECS:
        ids = sorted(groups.get(kind, []))
        if limit_key is not None and len(ids) > WORKLIST_SAMPLE_LIMITS[limit_key]:
            ids = sorted(rng.sample(ids, WORKLIST_SAMPLE_LIMITS[limit_key]))
        if ids:
            items.append({"kind": kind, "priority": priority, "rule_id": None,
                          "title": f"{title}：共 {len(ids)} 条", "reason": reason, "case_ids": ids})
    return items


def case_targets(snapshot: dict, order_codes: list[str]) -> dict[str, tuple[dict, Target]]:
    """案例 ID →（任务, 识别对象）：标注页据此取规则问题、表单值与照片。只枚举，不调模型。"""
    return {case_for_target(_code(task), target)["id"]: (task, target)
            for task in plan_visual_tasks(snapshot["dataset"], order_codes) for target in task_targets(task)}


def find_sealed_images(store, sources: Iterable[str]) -> dict[str, dict]:
    """按来源找封存身份（内容哈希、文件名）。封存记录按数据集范围保存，这里跨记录查，
    标注页因此不必知道当初是按哪个工单范围封存的。"""
    wanted, found = set(sources), {}
    if not wanted:
        return found
    for artifact_id in store.list_ids("visual_seal"):
        record = store.get("visual_seal", artifact_id)
        for source, image in (record.get("images") or {}).items():
            if source in wanted and source not in found:
                found[source] = image
        if len(found) == len(wanted):
            break
    return found


def _without_curve_image(task: dict) -> bool:
    """多点校准任务没有任何曲线图候选：规则不读图，直接以"资料不足"转人工。"""
    return task.get("task_type") == "multipoint_curve_visual" and not task.get("candidate_items")


def table_image_attachments(order: dict, table: str) -> list[dict]:
    """工单归在这张表单下的图片附件，按文件名排序。与生产规则找曲线图用的是同一份附件清单、同一套匹配。"""
    from app.services.ops_audit.rules.multipoint_curve_visual_rules import (
        IMAGE_EXTENSIONS, _attachment_items, _attachment_matches_table,
    )

    items = _attachment_items(order.get("attachments") or [], order.get("wo_commonfile") or [])
    filed = [item for item in items if _attachment_matches_table(item, table)
             and Path(str(item.get("filename") or "")).suffix.lower() in IMAGE_EXTENSIONS]
    return sorted(filed, key=lambda item: (str(item.get("filename") or ""), _item_source(item)))


def evidence_attachments(snapshot: dict, code: str, task: dict) -> list[dict]:
    """标注页给人看的补充照片，只有"多点校准没有曲线截图"一种情形。

    这时规则什么图都没读，案例没有照片来源；而要判断这张工单的多点校准资料是否完整，
    能看的只有该表单下实际传了的图片（各浓度点的校准仪读数、分析仪测值等）。
    """
    if not _without_curve_image(task) or not code or not task.get("table"):
        return []
    return table_image_attachments((snapshot.get("orders") or {}).get(code) or {}, task["table"])


def evidence_sources(snapshot: dict, tasks: list[dict]) -> dict[str, str | None]:
    """封存范围里的补充照片（来源 → 文件名）：没有曲线截图的多点任务，其表单下实际传了的全部图片。"""
    sources: dict[str, str | None] = {}
    for task in tasks:
        for item in evidence_attachments(snapshot, _code(task), task):
            sources.setdefault(_item_source(item), item.get("filename"))
    return sources


def target_rule_question(task: dict, target: Target) -> str:
    """标注页"要判断的问题"。多点校准没有曲线截图时，规则自己的问题（曲线与表单是否一致）
    没有图可对；改问这张工单的多点校准资料是否完整——这正是规则转人工要人确认的事。"""
    if not _without_curve_image(task):
        return RULE_QUESTIONS.get(target.rule_id)
    points = "、".join(f"{value:g}" for value in task.get("form_concentrations") or [])
    listed = (points + f" {task.get('unit') or ''}".rstrip()) if points else "未填写"
    return (
        f"这张工单的{task.get('pollutant') or ''}多点校准没有上传曲线截图，自动审核无法核对曲线，转人工。"
        f"表单填写的多点校准浓度点：{listed}。"
        "请对照这些浓度点查看下面的照片：每个浓度点是否都有读数，分析仪测值是否随浓度点相应变化。"
        "各点齐全、读数对应选「非问题」；缺浓度点、缺读数照片或测值对不上选「问题」。")


def visual_case_evidence(snapshot: dict, case: dict, task: dict, target: Target, images: dict) -> dict:
    """抽检页看到的全部内容：照片、规则问题、表单填写值。不含任何自动审核结论。"""
    from .ops_audit_eval_diagnostics import case_evidence

    base = case_evidence(snapshot, case)
    # 照片 = 规则读的图；没有曲线截图的多点案例没有这种图，改给该表单下实际上传的图片。
    extra = evidence_attachments(snapshot, case["order_code"], task)
    sources = [*target.sources, *(_item_source(item) for item in extra)]
    table = target.table or ""
    return {
        "case": base["case"], "order": base["order"],
        "rule_question": target_rule_question(task, target),
        "form_values": target_form_values(task, target),
        # 规则要比对的表单列（键与 form_values 一致，排在其最前）：标注页把它们单列成组。
        "form_focus": [{"key": f"{table}.{name}", "label": label}
                       for name, label in focus_form_fields(task, target)],
        "attachment": {"identity": target.attachment, "filename": target.filename,
                       "label": NO_CURVE_LABEL if extra else "", "notice": NO_CURVE_NOTICE if extra else ""},
        "images": [{"sha256": images[source]["sha256"], "filename": images[source].get("filename")}
                   for source in sources if source in images],
        "image_missing_count": sum(source not in images for source in sources),
    }


# 运行工件内容寻址、发布后不可变：按（项目, 所有者, 工件 id）记住"属于哪个阶段与数据集、何时完成"。
# 清单、进度、单例证据与揭晓每次都要找版本族里最近的回放，没有这份小结就得把全部运行工件
# （单个可达数 MB）读出来解析，是标注页每次请求固定慢近一秒的原因。
_RUN_BRIEFS: dict[tuple[str, str, str], tuple[Any, Any, str]] = {}
_RUN_BRIEF_LIMIT = 512


def run_brief(store, artifact_id: str) -> tuple[Any, Any, str]:
    """（输出阶段, 数据集 id, 完成时间）：首次读取运行工件后记住，之后不再整份读取。"""
    key = (store.project_id, store.owner_id, artifact_id)
    brief = _RUN_BRIEFS.get(key)
    if brief is None:
        run = store.get("run", artifact_id)
        manifest = run.get("manifest") or {}
        brief = (manifest.get("output_stage"), run.get("dataset_id"), str(run.get("finished_at") or ""))
        if len(_RUN_BRIEFS) >= _RUN_BRIEF_LIMIT:
            _RUN_BRIEFS.clear()
        _RUN_BRIEFS[key] = brief
    return brief


def latest_visual_run_id(store, dataset: dict) -> str | None:
    """版本族里最近一次完成的图片识别回放的编号：只读小结，不加载运行工件本体。"""
    family = dataset.get("dataset_key")
    views = set()
    for artifact_id in store.list_ids("dataset_index"):
        entry = store.get("dataset_index", artifact_id)
        if entry.get("dataset_key") == family:
            views.add(entry.get("dataset_id"))
    found = []
    for artifact_id in store.list_ids("run"):
        stage, dataset_id, finished_at = run_brief(store, artifact_id)
        if stage != VISUAL_STAGE or dataset_id not in views:
            continue
        found.append((finished_at, artifact_id))
    return max(found, key=lambda row: row[0])[1] if found else None


def latest_visual_run(store, dataset: dict) -> tuple[str, dict] | None:
    """数据集版本族里最近一次完成的图片识别回放（编号与运行工件本体）。

    运行工件只在整次回放成功结束后才发布（``run_evaluation`` 的发布步骤），
    所以"存在运行工件"本身就是完成证明，不必再回查作业队列。
    只要编号时用 ``latest_visual_run_id``：运行工件可达数 MB。
    """
    run_id = latest_visual_run_id(store, dataset)
    return (run_id, store.get("run", run_id)) if run_id else None


def build_visual_worklist(dataset: dict, run_id: str | None, outputs: dict | None) -> dict:
    """图片识别的待标注清单，按（数据集族, 回放）缓存。

    只按输出去向分组、只带案例 ID 与附件名：识别值、命中详情、复核结论和预标都要
    等人工判定提交后由 ``visual_case_evidence`` 现算，不进清单工件。
    """
    visual_cases = [case for case in dataset["cases"] if case.get("stage") == VISUAL_STAGE]
    attachment_names = {case["id"]: case.get("attachment") for case in visual_cases}
    rng = random.Random(f"{dataset.get('dataset_key')}|{run_id or 'no_run'}")
    items = visual_worklist_items(visual_cases, outputs or {}, rng) if run_id else []
    for item in items:
        item["members"] = [
            {"case_id": case_id, "order_code": next(
                (case["order_code"] for case in visual_cases if case["id"] == case_id), ""),
             "station_name": None, "summary": attachment_names.get(case_id) or ""}
            for case_id in item["case_ids"]]
    return {"schema_version": VISUAL_WORKLIST_SCHEMA_VERSION, "run_id": run_id,
            "dataset_key": dataset.get("dataset_key"), "snapshot_id": dataset["snapshot_id"],
            "items": items,
            "totals": {"items": len(items), "cases": sum(len(item["case_ids"]) for item in items)}}


def visual_case_evidence_for(store, snapshot: dict, dataset: dict, case: dict) -> dict:
    """按需算一条视觉案例的抽检证据：只枚举该工单的视觉任务，并按来源取封存照片身份。"""
    targets = case_targets(snapshot, [case["order_code"]])
    found = targets.get(case["id"])
    if found is None:
        raise ValueError("案例不在该数据集的图片识别案例中")
    task, target = found
    sources = [*target.sources, *(_item_source(item) for item in evidence_attachments(snapshot, case["order_code"], task))]
    return visual_case_evidence(snapshot, case, task, target, find_sealed_images(store, sources))


def store_visual_worklist(store, record: dict) -> str:
    return store.put("visual_worklist", record)


def find_visual_worklist(store, dataset_key: str | None, run_id: str | None) -> dict | None:
    for artifact_id in store.list_ids("visual_worklist"):
        record = store.get("visual_worklist", artifact_id)
        if (isinstance(record, dict) and record.get("schema_version") == VISUAL_WORKLIST_SCHEMA_VERSION
                and record.get("dataset_key") == dataset_key and record.get("run_id") == run_id):
            return record
    return None


# ---- 单例证据缓存 ----

# 证据只随冻结快照与封存内容变化：按（快照, 数据集家族, 案例）缓存，省去每次打开案例
# 都整份读取并解析几十 MB 的冻结快照。人工标签与回放编号在缓存外实时叠加，不进缓存。
# 版本 2：没有曲线截图的多点案例改为带该表单下上传的照片。封存补齐前指纹不会变，靠版本号让旧缓存失效。
# 版本 3：表单值改为规则要比对的列在前，并带 form_focus；旧证据按字母序截前 40 列，比对列被截掉。
VISUAL_CASE_EVIDENCE_SCHEMA_VERSION = 3


def sealed_images_fingerprint(store) -> str:
    """全部封存记录的（来源 → 内容哈希、文件名）指纹：重新封存会改变它，缓存的证据随之失效。"""
    images: dict[str, dict] = {}
    for artifact_id in store.list_ids("visual_seal"):
        record = store.get("visual_seal", artifact_id)
        for source, image in (record.get("images") or {}).items():
            images.setdefault(source, image)
    content = json.dumps(sorted((source, image.get("sha256"), image.get("filename") or "")
                                for source, image in images.items()), separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def find_visual_case_evidence(store, dataset_key: str | None, snapshot_id: str,
                              case_id: str, fingerprint: str) -> dict | None:
    for artifact_id in store.list_ids("visual_case_evidence"):
        record = store.get("visual_case_evidence", artifact_id)
        if (isinstance(record, dict) and record.get("schema_version") == VISUAL_CASE_EVIDENCE_SCHEMA_VERSION
                and record.get("snapshot_id") == snapshot_id and record.get("dataset_key") == dataset_key
                and record.get("case_id") == case_id and record.get("sealed_fingerprint") == fingerprint):
            return record
    return None


def store_visual_case_evidence(store, record: dict) -> str:
    return store.put("visual_case_evidence", record)


# ---- 上线门槛 ----


# 逐条规则达标才上线：人工抽检数量、与预标一致率、复核后查准率、不确定率、调用成功率。
GO_LIVE_GATES = {"min_human_checks": 30, "prelabel_agreement": 0.90, "precision": 0.80,
                 "uncertain_rate": 0.20, "call_success_rate": 0.95}
# 比率类门槛的最小样本数：不足时结论是"样本不足"，不等于达标。
MIN_RATE_SAMPLES = 10
# 进入人工队列的"不确定"：复核未定、转人工，以及识别失败、图片不可用、任务出错。
UNCERTAIN_REASONS = ("pending_review", "manual_review", "recognition_failed", "image_unavailable", "task_error")


def gate_summary(cases: list[dict], outputs: dict, details: dict, usage: dict, prelabel: dict | None) -> dict:
    """逐条规则对照上线门槛。只统计本次实验启用的规则；比率样本不足时结论为 None（样本不足）。"""
    agreement = prelabel_agreement(cases, prelabel)["by_rule"]
    rows: dict[str, Counter] = defaultdict(Counter)
    for case in cases:
        output = outputs.get(case["id"]) or {}
        reason = str(output.get("reason") or "missing")
        if reason == "rule_disabled":
            continue
        row = rows[str(case.get("rule_id") or "")]
        row["cases"] += 1
        label = (case.get("label") or {}).get("label")
        if label in {"issue", "no_issue"}:
            row["human_labeled"] += 1
            if output.get("prediction") == "issue":
                row["predicted_issue_labeled"] += 1
                row["true_positive"] += label == "issue"
        if reason in UNCERTAIN_REASONS:
            row["uncertain"] += 1
        if reason == "not_applicable":
            row["not_applicable"] += 1
        recognition = (details.get(case["id"]) or {}).get("recognition")
        status = recognition.get("status") if isinstance(recognition, dict) else None
        if status in {"success", "failed"}:
            row["recognition"] += 1
            row["recognition_failed"] += status == "failed"
    run_calls = int(usage.get("calls") or 0)
    run_success = int(usage.get("success") or 0)

    def finish(rule_id: str, row: Counter) -> dict:
        total = int(row["cases"])
        labeled, issued = int(row["human_labeled"]), int(row["predicted_issue_labeled"])
        compared = int((agreement.get(rule_id) or {}).get("compared") or 0)
        agree = (agreement.get(rule_id) or {}).get("agreement")
        precision = int(row["true_positive"]) / issued if issued else None
        uncertain_rate = int(row["uncertain"]) / total if total else None
        # 调用成功率按规则的识别请求算；这条规则一次识别都没发生时取本次实验的合计。
        success_rate = ((1 - int(row["recognition_failed"]) / int(row["recognition"])) if row["recognition"]
                        else (run_success / run_calls if run_calls else None))
        required = min(GO_LIVE_GATES["min_human_checks"], total)

        def rate(value: Any, samples: int, threshold: float, *, at_most: bool = False) -> bool | None:
            if value is None or samples < MIN_RATE_SAMPLES:
                return None
            return value <= threshold if at_most else value >= threshold

        checks = {"human_checks": labeled >= required,
                  "prelabel_agreement": rate(agree, compared, GO_LIVE_GATES["prelabel_agreement"]),
                  "precision": rate(precision, issued, GO_LIVE_GATES["precision"]),
                  "uncertain_rate": rate(uncertain_rate, total, GO_LIVE_GATES["uncertain_rate"], at_most=True),
                  "call_success_rate": rate(success_rate, max(int(row["recognition"]), run_calls),
                                            GO_LIVE_GATES["call_success_rate"])}
        return {"rule_id": rule_id, "cases": total, "human_labeled": labeled, "human_checks_required": required,
                "predicted_issue_labeled": issued, "precision": precision,
                "prelabel_compared": compared, "prelabel_agreement": agree,
                "uncertain": int(row["uncertain"]), "uncertain_rate": uncertain_rate,
                "not_applicable": int(row["not_applicable"]),
                "recognition": int(row["recognition"]), "recognition_failed": int(row["recognition_failed"]),
                "call_success_rate": success_rate, "checks": checks,
                "passed": all(value is True for value in checks.values())}

    by_rule = {rule_id: finish(rule_id, row) for rule_id, row in sorted(rows.items())}
    return {"gates": GO_LIVE_GATES, "min_rate_samples": MIN_RATE_SAMPLES, "by_rule": by_rule,
            "passed": sorted(rule_id for rule_id, row in by_rule.items() if row["passed"]),
            "not_passed": {rule_id: sorted(name for name, value in row["checks"].items() if value is not True)
                           for rule_id, row in by_rule.items() if not row["passed"]},
            "call_success_rate": run_success / run_calls if run_calls else None}


__all__ = [
    "ALL_VISUAL_RULE_IDS", "CallBudget", "GO_LIVE_GATES", "OUTPUT_REASONS", "PRELABEL_PROMPT", "RULE_QUESTIONS",
    "UNCERTAIN_REASONS", "VISUAL_WORKLIST_KINDS", "VisionBudgetExceeded", "VisualReplayCancelled",
    "VisualReplayError", "WORKLIST_SAMPLE_LIMITS", "build_visual_cases", "build_visual_worklist",
    "candidate_visual_config", "case_for_target", "case_targets", "deployment_visual_config", "evidence_sources",
    "find_seal", "find_sealed_images", "find_visual_worklist", "flat_changes", "focus_form_fields", "gate_summary",
    "latest_prelabel",
    "latest_visual_run", "merge_stats",
    "plan_visual_tasks", "prelabel_agreement", "prelabel_cases", "prelabel_prompt", "replay_visual",
    "rule_funnel", "sample_seed", "save_prelabel", "save_seal", "seal_images", "store_visual_worklist",
    "stratified_sample", "table_image_attachments", "target_rule_question", "task_targets", "target_form_values",
    "visual_case_evidence",
    "visual_case_evidence_for", "visual_strata", "visual_worklist_items",
]
