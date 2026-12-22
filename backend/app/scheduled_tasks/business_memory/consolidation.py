"""后台整合：定期检查启用任务，数据有变化才从原始案例重算并发布候选快照。

日常整合、纠错和重建走同一条路径：读取完整来源清单 → 形成输入指纹 → 指纹未变
且已有成功快照则不调模型 → 归纳与程序校验 → 提交前重新核验租约、任务配置和来源
版本 → 原子发布一个版本化候选。失败只记录尝试状态，不推进成功指纹。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import structlog

from ..models.task import BusinessMemoryMode
from .contracts import BusinessCase, BusinessCaseSource, DuplicateCase, dedupe_cases, digest_of, sort_cases, utc_now_iso
from .eligibility import KNOWN_EXPERIENCE_TYPES
from .induction import INDUCTION_PROMPT_VERSION, InductionRejected, InputOverBudget, induce_experiences
from .registry import resolve_task_source
from .storage import BusinessMemoryStorage, LeaseLost

logger = structlog.get_logger()

TaskLoader = Callable[[], Any | None]

STATUS_DISABLED = "disabled"
STATUS_SOURCE_UNREGISTERED = "source_unregistered"
STATUS_STORAGE_UNAVAILABLE = "storage_unavailable"
STATUS_LEASE_BUSY = "lease_busy"
STATUS_SOURCE_INCOMPLETE = "source_incomplete"
STATUS_SOURCE_READ_FAILED = "source_read_failed"
STATUS_INSUFFICIENT_SAMPLES = "insufficient_samples"
STATUS_UNCHANGED = "unchanged"
STATUS_INDUCTION_TIMEOUT = "induction_timeout"
STATUS_INDUCTION_FAILED = "induction_failed"
STATUS_TASK_CHANGED = "task_changed"
STATUS_LEASE_LOST = "lease_lost"
STATUS_SOURCE_CHANGED = "source_changed"
STATUS_CANDIDATE_PUBLISHED = "candidate_published"

# 这些状态不代表整合出错，不计入连续失败。
_SETTLED = frozenset({STATUS_DISABLED, STATUS_UNCHANGED, STATUS_INSUFFICIENT_SAMPLES, STATUS_LEASE_BUSY})


def source_version_of(cases: list[BusinessCase]) -> str:
    """来源版本：有序案例 ID 与版本的摘要，覆盖更正、删除与失去资格的记录。"""
    return digest_of([[case.case_id, case.version] for case in cases])


def config_digest(config: Any) -> str:
    """归纳相关配置的摘要；mode 切换不改变经验内容，不计入。"""
    return digest_of({key: value for key, value in config.model_dump(mode="json").items() if key != "mode"})


def input_fingerprint(cases: list[BusinessCase], config: Any, source_key: str) -> str:
    """有序案例 ID、版本、资格、内容摘要及配置与提示版本共同构成的输入指纹。"""
    return digest_of(
        source_key,
        INDUCTION_PROMPT_VERSION,
        config_digest(config),
        [[case.case_id, case.version, case.content_digest, case.archived, case.field_conclusion, case.disputed]
         if isinstance(case, BusinessCase) else [case.case_id, case.version, "period"]
         for case in cases],
    )


@dataclass
class ConsolidationResult:
    task_id: str
    run_id: str
    mode: str
    status: str
    reason: str | None = None
    case_count: int = 0
    excluded: dict[str, int] = field(default_factory=dict)
    candidate_version: int | None = None
    input_fingerprint: str | None = None
    source_version: str | None = None
    entries: int = 0
    review_only: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    duration_seconds: float = 0.0

    @property
    def failed(self) -> bool:
        return self.status not in _SETTLED and self.status != STATUS_CANDIDATE_PUBLISHED

    def to_log(self) -> dict[str, Any]:
        """可写入日志的字段：只有标识、计数与原因，不含案例内容或证据。"""
        return {
            "task_id": self.task_id, "run_id": self.run_id, "mode": self.mode, "status": self.status,
            "reason": self.reason, "case_count": self.case_count, "excluded": dict(self.excluded),
            "candidate_version": self.candidate_version, "input_fingerprint": self.input_fingerprint,
            "source_version": self.source_version, "entries": self.entries, "review_only": self.review_only,
            "rejected": dict(self.rejected), "duration_seconds": round(self.duration_seconds, 2),
        }


def _brief(error: BaseException) -> str:
    return f"{type(error).__name__}: {str(error)[:200]}"


def _record(store: BusinessMemoryStorage | None, result: ConsolidationResult) -> None:
    """同步落状态，供 to_thread 调用：失败只记录尝试，不推进成功指纹。"""
    if store is None or result.status == STATUS_LEASE_BUSY:
        return
    fields: dict[str, Any] = {"last_attempt": {**result.to_log(), "at": utc_now_iso()}}
    if result.failed:
        fields["consecutive_failures"] = int(store.read_state().get("consecutive_failures") or 0) + 1
    elif result.status == STATUS_CANDIDATE_PUBLISHED:
        fields["consecutive_failures"] = 0
    store.update_state(**fields)


async def consolidate_task(
    task: Any,
    *,
    force: bool = False,
    task_loader: TaskLoader | None = None,
    storage: BusinessMemoryStorage | None = None,
    source: BusinessCaseSource | None = None,
    model_call=None,
    lease_seconds: float | None = None,
) -> ConsolidationResult:
    """对一个任务执行一次整合检查。文件读写与来源读取都移出事件循环。"""
    config = task.business_memory
    run_id = uuid.uuid4().hex[:12]
    started = time.monotonic()
    holder: dict[str, Any] = {"store": None, "token": None}

    async def finish(status: str, reason: str | None = None, **extra: Any) -> ConsolidationResult:
        result = ConsolidationResult(
            task_id=task.task_id, run_id=run_id, mode=str(config.mode.value), status=status, reason=reason,
            duration_seconds=time.monotonic() - started, **extra,
        )
        if holder["store"] is not None:
            await asyncio.to_thread(_record, holder["store"], result)
        log = logger.info if not result.failed else logger.warning
        log("scheduled_task_business_memory_consolidated", **result.to_log())
        return result

    async def abandon(status: str, reason: str | None, **extra: Any) -> ConsolidationResult:
        token, holder["token"] = holder["token"], None
        if token is not None:
            await asyncio.to_thread(store.release_lease, token)
        return await finish(status, reason, **extra)

    if config.mode == BusinessMemoryMode.OFF:
        return await finish(STATUS_DISABLED)
    try:
        store = storage or BusinessMemoryStorage(task)
    except ValueError as error:
        return await finish(STATUS_STORAGE_UNAVAILABLE, _brief(error))
    holder["store"] = store
    source = source or resolve_task_source(task)
    if source is None:
        return await finish(STATUS_SOURCE_UNREGISTERED, str(config.source))
    loader: TaskLoader = task_loader or (lambda: task)
    lease_seconds = lease_seconds or (float(config.consolidation_timeout_seconds) + 120.0)
    # 模型调用期间不持有数据库事务或文件写锁：只保留一个有期限的跨进程租约。
    token = await asyncio.to_thread(store.acquire_lease, lease_seconds, holder=run_id)
    if token is None:
        return await finish(STATUS_LEASE_BUSY)
    holder["token"] = token
    enabled_at_start = bool(getattr(task, "enabled", True))

    async def read_source(current_task) -> Any:
        # 来源读取（数据库或文件）与模型调用一样受超时约束，卡住时不拖住整轮检查。
        return await asyncio.wait_for(
            asyncio.to_thread(source.list_cases, current_task),
            timeout=float(config.consolidation_timeout_seconds),
        )

    try:
        try:
            snapshot = await read_source(task)
        except asyncio.TimeoutError:
            return await abandon(STATUS_SOURCE_READ_FAILED, f"source read timeout {config.consolidation_timeout_seconds}s")
        except Exception as error:  # noqa: BLE001 - 读取失败必须显式记录，不能当作零例
            return await abandon(STATUS_SOURCE_READ_FAILED, _brief(error))
        if not snapshot.is_ok:
            return await abandon(STATUS_SOURCE_INCOMPLETE, snapshot.error)
        try:
            cases = sort_cases(dedupe_cases(snapshot.cases))
        except DuplicateCase as error:
            return await abandon(STATUS_SOURCE_INCOMPLETE, _brief(error))
        selected = cases[-int(config.max_cases):]
        current_version = source_version_of(selected)
        common: dict[str, Any] = {
            "case_count": len(selected), "excluded": dict(snapshot.excluded), "source_version": current_version,
        }
        if 0 < len(selected) < int(config.min_cases):
            return await abandon(
                STATUS_INSUFFICIENT_SAMPLES, f"{len(selected)} cases, need {config.min_cases}", **common
            )
        fingerprint = input_fingerprint(selected, config, source.key) if selected else None
        state = await asyncio.to_thread(store.read_state)
        success = state.get("last_success") or {}
        published_version = success.get("candidate_version")
        if (
            not force
            and fingerprint
            and success.get("input_fingerprint") == fingerprint
            and published_version is not None
            and await asyncio.to_thread(store.read_candidate, published_version) is not None
        ):
            return await abandon(
                STATUS_UNCHANGED, None, input_fingerprint=fingerprint, candidate_version=published_version, **common
            )
        if selected:
            try:
                outcome = await asyncio.wait_for(
                    induce_experiences(task, source, selected, model_call=model_call),
                    timeout=float(config.consolidation_timeout_seconds),
                )
            except asyncio.TimeoutError:
                return await abandon(STATUS_INDUCTION_TIMEOUT, f"timeout {config.consolidation_timeout_seconds}s", **common)
            except (InductionRejected, InputOverBudget) as error:
                return await abandon(STATUS_INDUCTION_FAILED, _brief(error), **common)
            except Exception as error:  # noqa: BLE001 - 模型故障只记录，不发布部分结果
                return await abandon(STATUS_INDUCTION_FAILED, _brief(error), **common)
            entries, review_only, rejected = outcome.entries, outcome.review_only, dict(outcome.rejected)
        else:
            # 确认零例：发布空候选。已发布条目由读取时的引用核验立即停止引用。
            entries, review_only, rejected = [], [], {}

        # 提交前重新核验租约、任务配置和来源版本；任一变化即丢弃结果，下个周期重试。
        latest = await asyncio.to_thread(loader)
        if latest is None or str(getattr(latest, "task_id", "")) != task.task_id:
            return await abandon(STATUS_TASK_CHANGED, "task deleted", **common)
        if bool(getattr(latest, "enabled", True)) != enabled_at_start:
            return await abandon(STATUS_TASK_CHANGED, "task enabled flag changed", **common)
        if (latest.business_memory.mode != config.mode
                or config_digest(latest.business_memory) != config_digest(config)):
            return await abandon(STATUS_TASK_CHANGED, "business memory config changed", **common)
        if not await asyncio.to_thread(store.lease_valid, token):
            return await abandon(STATUS_LEASE_LOST, "lease expired or taken over", **common)
        try:
            recheck = await read_source(latest)
        except Exception as error:  # noqa: BLE001
            return await abandon(STATUS_SOURCE_CHANGED, _brief(error), **common)
        if not recheck.is_ok:
            return await abandon(STATUS_SOURCE_CHANGED, "source incomplete at commit", **common)
        try:
            latest_cases = sort_cases(dedupe_cases(recheck.cases))[-int(config.max_cases):]
        except DuplicateCase as error:
            return await abandon(STATUS_SOURCE_CHANGED, _brief(error), **common)
        if source_version_of(latest_cases) != current_version:
            return await abandon(STATUS_SOURCE_CHANGED, "source version changed during induction", **common)

        document = {
            "task_id": task.task_id,
            "source": source.key,
            "source_version": current_version,
            "input_fingerprint": fingerprint,
            "generated_at": utc_now_iso(),
            "prompt_version": INDUCTION_PROMPT_VERSION,
            "config_digest": config_digest(config),
            "model_tier": str(task.model_tier),
            "case_count": len(selected),
            "excluded": dict(snapshot.excluded),
            "case_refs": [case.reference() for case in selected],
            "allowed_types": [item for item in KNOWN_EXPERIENCE_TYPES if item in source.experience_types],
            "entries": entries,
            "review_only": review_only,
            "rejected": rejected,
        }
        try:
            version = await asyncio.to_thread(store.publish_candidate, document, lease_token=token)
        except LeaseLost as error:
            return await abandon(STATUS_LEASE_LOST, _brief(error), **common)
        await asyncio.to_thread(
            store.update_state,
            last_success={
                "input_fingerprint": fingerprint, "source_version": current_version,
                "candidate_version": version, "at": utc_now_iso(), "entries": len(entries),
            },
        )
        return await abandon(
            STATUS_CANDIDATE_PUBLISHED, None, candidate_version=version, input_fingerprint=fingerprint,
            entries=len(entries), review_only=len(review_only), rejected=rejected, **common,
        )
    finally:
        leftover, holder["token"] = holder["token"], None
        if leftover is not None:
            try:
                await asyncio.to_thread(store.release_lease, leftover)
            except Exception:  # noqa: BLE001 - 释放失败由租约期限兜底
                logger.warning("scheduled_task_business_memory_lease_release_failed", task_id=task.task_id)
