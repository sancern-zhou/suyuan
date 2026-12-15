"""后台委派终态唤醒：完成即触发源会话整合回复（对齐 ZCode task-notification）。

设计契约见 backend/docs/assistant-delegation-wakeup-plan.md，要点：

- 完成即入账本（委派记录 wake_state）、唤醒走统一 drain 门；模型不再负责轮询，
  ``manage_assistant_runs`` 保留为人工查询通道。
- 活跃回合让路：drain 经 ``cancellation_registry.register(supersede=False)`` 排队
  在跑回合之后、绝不打断它；在跑回合多会在交付边界/工具轮次边界就地吸收结果并
  标记 ``absorbed_in_turn``，唤醒回合排到之后重判一次即跳过。被新用户消息顶掉的
  唤醒回合按尝试上限重排，用户主动 Stop 则丢弃——通知不静默丢失。
- 返回=投递（D5）：通知只带摘要卡 + 缺口 + 产物指针，完整结果仍按需读取；
  合成失败时降级直写摘要卡，结果不滞留；投递失败按退避重试、连续失败封顶收口。
- 后台事件不能代用户授权：唤醒回合不带 assistant request 上下文，不能续委派。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import structlog

from config.settings import settings

logger = structlog.get_logger()

# 被用户消息连续顶掉的重试上限；超过后降级为 discarded（可经 manage_assistant_runs 查询）。
WAKE_MAX_ATTEMPTS = 3
# 唤醒回合是单轮有界合成而非开放执行，迭代上界收紧（对齐定时回灌 _synthesize_reply）。
WAKE_SYNTHESIS_MAX_ITERATIONS = 6
# 投递失败（落库/会话锁等基础设施异常）后的重试退避：指数增长、封顶；连续失败
# 达到上限收口 discarded 留痕。绝不原地重试——退出沿的"见 pending 即续排"遇
# 持续失败会变成每毫秒一轮的死循环（2026-12-07：4 小时 380 万次失败）。
WAKE_RETRY_BASE_SECONDS = 1.0
WAKE_RETRY_MAX_SECONDS = 60.0
WAKE_DELIVERY_MAX_FAILURES = 5

# 唤醒账本终态：已认领（同回合吸收）、已投递、已丢弃，三者都不再投递。
_WAKE_SETTLED = frozenset({"absorbed_in_turn", "promoted", "discarded"})

# 会话 → 待唤醒委派记录（进程内登记，持有 record 引用；吸收方就地改 wake_state
# 后 drain 侧即时可见）。进程崩溃后磁盘残留 pending 不自动补投（与上游 ZCode
# resume 收口 discarded 的"不静默重放"同语义），由后续 drain/人工查询收口。
_PENDING_WAKES: dict[str, list] = {}
_DRAINING: set[str] = set()
_DRAIN_TASKS: set[asyncio.Task] = set()
# 会话 → 连续投递失败次数（投递成功即清零）。
_DELIVERY_FAILURES: dict[str, int] = {}

_TERMINAL_WAKEABLE = {"succeeded", "failed", "partial"}


def request_delegation_wakeup(record: dict) -> None:
    """委派终态回调入口：入账本并调度 drain（等价 ZCode enqueueRuntimeCommand）。"""
    if not settings.assistant_delegation_wakeup_enabled:
        return
    session_id = str(record.get("source_session_id") or "")
    if not session_id:
        return
    _PENDING_WAKES.setdefault(session_id, []).append(record)
    _schedule_drain(session_id)


def pending_wakeup_count(session_id: str) -> int:
    return len(_PENDING_WAKES.get(session_id) or ())


def _schedule_drain(session_id: str, *, retry_delay: float = 0.0) -> None:
    if session_id in _DRAINING:
        return
    task = asyncio.ensure_future(_drain_session(session_id, retry_delay=retry_delay))
    _DRAIN_TASKS.add(task)
    task.add_done_callback(_DRAIN_TASKS.discard)


async def _drain_session(session_id: str, *, retry_delay: float = 0.0) -> None:
    # 单飞 drain gate：同会话串行；退出沿发现新 pending 再续排（对齐 ZCode
    # drainRuntimeCommandQueue 的 finally 重查语义）。
    if session_id in _DRAINING:
        return
    _DRAINING.add(session_id)
    next_delay = 0.0
    try:
        if retry_delay > 0:
            # 退避期间保持 draining：新到的唤醒不再并发起 drain，退避结束后一并带走。
            await asyncio.sleep(retry_delay)
        while True:
            batch = _take_pending_batch(session_id)
            if not batch:
                _DELIVERY_FAILURES.pop(session_id, None)
                return
            try:
                await _run_wake_turn(session_id, batch)
            except asyncio.CancelledError:
                raise
            except Exception:
                # 投递失败（落库/会话锁等异常）：记录留在队首按退避重试；连续
                # 失败达上限则收口 discarded 留痕，绝不原地重试。
                logger.exception("delegation_wake_turn_failed", session_id=session_id)
                failures = _DELIVERY_FAILURES.get(session_id, 0) + 1
                if failures >= WAKE_DELIVERY_MAX_FAILURES:
                    for record in reversed(batch):
                        _set_wake_state(record, "discarded", reason="wake_delivery_failed")
                    _DELIVERY_FAILURES.pop(session_id, None)
                    logger.error(
                        "delegation_wake_delivery_abandoned",
                        session_id=session_id,
                        failures=failures,
                    )
                    return
                _DELIVERY_FAILURES[session_id] = failures
                for record in reversed(batch):
                    _requeue_front(session_id, record)
                next_delay = min(
                    WAKE_RETRY_MAX_SECONDS, WAKE_RETRY_BASE_SECONDS * (2 ** (failures - 1))
                )
                return
    finally:
        _DRAINING.discard(session_id)
        if _PENDING_WAKES.get(session_id):
            _schedule_drain(session_id, retry_delay=next_delay)


def _take_pending_batch(session_id: str) -> list:
    records = _PENDING_WAKES.get(session_id) or []
    batch = list(records)
    records.clear()
    return batch


def _requeue_front(session_id: str, record: dict) -> None:
    _PENDING_WAKES.setdefault(session_id, []).insert(0, record)


def _needs_wake(record: dict) -> bool:
    """记录是否仍待唤醒：已认领、已投递、已丢弃或委派已取消的不再投递。"""
    return record.get("wake_state") not in _WAKE_SETTLED and record.get("status") != "cancelled"


async def _run_wake_turn(session_id: str, records: list) -> None:
    from app.agent.runtime.cancellation import AgentRunCancelled, cancellation_registry
    from app.agent.runtime.session_advisory_lock import SessionRunConflict, session_advisory_lock

    eligible: list[dict] = []
    for record in records:
        if record.get("wake_state") in _WAKE_SETTLED:
            continue
        if record.get("status") == "cancelled":
            _set_wake_state(record, "discarded", reason="delegation_cancelled")
            continue
        eligible.append(record)
    if not eligible:
        return

    wake_id = "wake_" + uuid4().hex
    logger.info(
        "delegation_wake_turn_started",
        session_id=session_id,
        wake_id=wake_id,
        runs=[record.get("run_id") for record in eligible],
    )
    owner = await _resolve_owner(session_id, eligible[0])
    if not owner:
        # 身份解不出来（旧记录且会话目录缺失）：无法构造助手上下文，丢弃留痕。
        for record in eligible:
            _set_wake_state(record, "discarded", reason="owner_unresolved")
        return
    # 活跃回合让路：同会话有在跑回合时排队等它自然收尾，绝不打断它（顶替
    # 取消是新用户回合的语义）。在跑回合多已在交付边界/工具轮次边界就地吸收
    # 了这些结果（置 absorbed_in_turn），所以排到之后重判一次，只投递仍待唤醒
    # 的——同回合之外不再补发一份重复摘要。
    cancel_event = await cancellation_registry.register(session_id, supersede=False)
    try:
        eligible = [record for record in eligible if _needs_wake(record)]
        if not eligible:
            logger.info(
                "delegation_wake_skipped_absorbed_in_turn",
                session_id=session_id,
                wake_id=wake_id,
            )
            return
        try:
            # 会话咨询锁补齐跨 worker 互斥（3 uvicorn worker 下用户回合可能
            # 落在其他进程）；等待上限与交付边界对齐，超时收口 discarded。
            async with session_advisory_lock(
                session_id, wait_timeout=float(settings.assistant_delegation_wait_seconds)
            ):
                try:
                    answer = await _synthesize_wake_reply(session_id, owner, eligible, cancel_event)
                except AgentRunCancelled:
                    raise
                except Exception:
                    # 合成失败降级直写摘要卡（D5：返回即投递，结果不滞留）。
                    logger.exception(
                        "delegation_wake_synthesis_failed", session_id=session_id, wake_id=wake_id
                    )
                    answer = ""
        except SessionRunConflict:
            for record in eligible:
                _set_wake_state(record, "discarded", reason="session_lock_timeout")
            logger.info("delegation_wake_turn_lock_timeout", session_id=session_id)
            return
    except asyncio.CancelledError:
        await _handle_wake_cancellation(session_id, cancel_event, eligible)
        raise
    except AgentRunCancelled:
        # 运行时取消检查点抛出的是 AgentRunCancelled（任务本身未被 cancel）：
        # 同走顶掉/丢弃判定，重排记录交由 drain 循环的 register 排队续投。
        await _handle_wake_cancellation(session_id, cancel_event, eligible)
        return
    finally:
        await cancellation_registry.unregister(session_id, cancel_event)

    if not answer:
        logger.warning(
            "delegation_wake_synthesis_empty",
            session_id=session_id,
            wake_id=wake_id,
        )
        answer = _fallback_digest(eligible)
    message_id = await _append_wake_reply(session_id, answer, eligible, wake_id)
    if message_id is None:
        # 源会话已不存在：无处投递，收口 discarded。
        for record in eligible:
            _set_wake_state(record, "discarded", reason="session_missing")
        return
    for record in eligible:
        record["wake_state"] = "promoted"
        record["wake_message_id"] = message_id
        _persist_record(record)
    logger.info(
        "delegation_wake_turn_completed",
        session_id=session_id,
        wake_id=wake_id,
        answer_chars=len(answer),
    )


async def _handle_wake_cancellation(
    session_id: str, cancel_event: asyncio.Event, eligible: list[dict]
) -> None:
    """被顶掉（新用户消息）按尝试上限重排；用户主动 Stop 丢弃。

    句柄此刻尚未注销（except 先于 finally unregister 执行），且唤醒回合不绑定
    run_id，pause_reason 直接返回本地原因。
    """
    from app.agent.runtime.cancellation import cancellation_registry

    try:
        reason = await cancellation_registry.pause_reason(session_id, cancel_event)
    except Exception:
        reason = None
    superseded = reason in {None, "superseded_by_new_run"}
    discarded: list[dict] = []
    for record in eligible:
        attempts = int(record.get("wake_attempts") or 0) + 1
        record["wake_attempts"] = attempts
        if not superseded or attempts >= WAKE_MAX_ATTEMPTS:
            _set_wake_state(
                record, "discarded", reason=f"wake_cancelled:{reason or 'unknown'}"
            )
            discarded.append(record)
            continue
        record["wake_state"] = "pending"
        _persist_record(record)
        _requeue_front(session_id, record)
    if discarded:
        # 丢弃即静默曾让用户既拿不到结果也拿不到失败说明。收口前必须留一句
        # 可读说明，把"哪些委派已结束、状态如何"如实告诉用户。
        await _append_discarded_notice(session_id, discarded, reason)
    logger.info(
        "delegation_wake_turn_cancelled",
        session_id=session_id,
        reason=reason,
        superseded=superseded,
        discarded=len(discarded),
    )


async def _append_discarded_notice(
    session_id: str, discarded: list[dict], reason: str | None
) -> None:
    """为被丢弃的委派通知补一条用户可见说明（fail-soft，不影响唤醒主流程）。"""
    try:
        lines = ["后台委派已结束，但本次结果通知未能整理成回复："]
        for record in discarded:
            status = str(record.get("status") or "unknown")
            goal = str(record.get("goal") or record.get("description") or "").strip()
            lines.append(f"- {goal[:120] or '（未提供任务描述）'}：{status}")
        lines.append(
            "可用 manage_assistant_runs 查询该委派的状态与完整结果；"
            f"原因：{reason or 'wake_turn_cancelled'}。"
        )
        await _append_wake_reply(session_id, "\n".join(lines), discarded, "notice_" + uuid4().hex)
    except Exception:
        logger.exception("delegation_wake_discard_notice_failed", session_id=session_id)


async def _synthesize_wake_reply(
    session_id: str, owner: str, records: list[dict], cancel_event: asyncio.Event
) -> str:
    from app.agent.react_agent import create_react_agent
    from app.agent.runtime.cancellation import cancellation_registry
    from app.auth.models import CurrentUser
    from app.social.web_assistant import web_assistant_context

    task = asyncio.current_task()
    if task is not None:
        await cancellation_registry.attach_run_task(session_id, task)
        await cancellation_registry.arm_run_task(session_id, cancel_event)

    # 与定时回灌 _synthesize_reply 同形：唤醒不带用户资料，仅以 owner 绑定个人
    # 上下文。CurrentUser 的 username/display_name 是必填字符串，传 None 会在
    # 构造处抛 ValidationError——唤醒合成因此从未成功过（2026-12-07 排查）。
    user = CurrentUser(id=owner, username="", display_name="")
    prompt = build_wake_prompt(records)
    answer = ""
    completion_answer = ""
    agent = create_react_agent(max_iterations=WAKE_SYNTHESIS_MAX_ITERATIONS)
    async for event in agent.analyze(
        prompt,
        session_id=session_id,
        manual_mode="assistant",
        max_iterations=WAKE_SYNTHESIS_MAX_ITERATIONS,
        cancel_event=cancel_event,
        **web_assistant_context(user),
    ):
        event_type = event.get("type")
        if event_type == "agent_finish":
            payload = event.get("data") if isinstance(event.get("data"), dict) else {}
            candidate = payload.get("answer") or payload.get("final_message") or ""
            if candidate:
                answer = str(candidate)
            continue
        if event_type == "complete":
            # 预算/超时终局只发 complete（无 agent_finish），这里必须同样取正文，
            # 否则本轮明明给了收尾文案却被丢弃，用户什么也收不到。
            payload = event.get("data") if isinstance(event.get("data"), dict) else {}
            candidate = payload.get("answer") or payload.get("response") or ""
            if candidate:
                completion_answer = str(candidate)
    return (answer or completion_answer).strip()


async def _resolve_owner(session_id: str, record: dict) -> str | None:
    owner = record.get("owner_user_id")
    if owner:
        return str(owner)
    # 旧记录（升级前落盘）没有 owner_user_id：从会话目录表回查。
    try:
        from sqlalchemy import select

        from app.conversations.models import ConversationCatalogDB as Catalog
        from app.db.session_database import session_async_session

        async with session_async_session() as session:
            row = (
                await session.execute(
                    select(Catalog.owner_user_id).where(Catalog.session_id == session_id)
                )
            ).scalar_one_or_none()
        return str(row) if row else None
    except Exception:
        logger.warning("delegation_wake_owner_lookup_failed", session_id=session_id)
        return None


def build_wake_prompt(records: list[dict]) -> str:
    """把终态委派渲染成 <task-notification> 契约块（对齐 ZCode 通知 XML）。"""
    from app.social.assistant_runs import build_delegation_result_card

    parts = ["后台委派任务已执行完成，请以助手身份向用户汇报整合结论。"]
    for record in records:
        raw = record.get("result")
        serialized = json.dumps(raw, ensure_ascii=False, default=str) if raw else ""
        card = build_delegation_result_card(
            {"run_id": record.get("run_id"), "result": raw}, serialized
        )
        lines = [
            "<task-notification>",
            f"  <run-id>{record.get('run_id')}</run-id>",
            f"  <target-mode>{record.get('target_mode') or 'unknown'}</target-mode>",
            f"  <status>{record.get('status')}</status>",
            f"  <goal>{str(record.get('goal') or '')[:500]}</goal>",
        ]
        if card.get("content"):
            lines.append(f"  <summary>{card['content']}</summary>")
        gaps = card.get("data_gaps") or []
        if gaps:
            lines.append(f"  <data-gaps>{'; '.join(str(gap) for gap in gaps)}</data-gaps>")
        artifacts = card.get("artifacts") or []
        if artifacts:
            rendered = "; ".join(
                f"{item.get('kind')}:{item.get('path') or item.get('url') or item.get('resource_id')}"
                for item in artifacts
            )
            lines.append(f"  <artifacts>{rendered}</artifacts>")
        if card.get("full_result_pointer"):
            lines.append(f"  <full-result-pointer>{card['full_result_pointer']}</full-result-pointer>")
        lines.append("</task-notification>")
        parts.append("\n".join(lines))
    parts.append(
        "要求：逐条核对通知结果与数据缺口；向用户输出整合后的汇报（关键结论、口径、"
        "产物引用、异常与建议），缺口必须如实声明，不得当作零；不要复述本提示；"
        "不要重启或伪造已受理的委派；最终回复直接面向用户。"
    )
    return "\n\n".join(parts)


def _fallback_digest(records: list[dict]) -> str:
    from app.social.assistant_runs import build_delegation_result_card

    lines = ["后台委派已返回结果："]
    for record in records:
        raw = record.get("result")
        serialized = json.dumps(raw, ensure_ascii=False, default=str) if raw else ""
        card = build_delegation_result_card(
            {"run_id": record.get("run_id"), "result": raw}, serialized
        )
        summary = card.get("content") or "（无结果摘要，可经 manage_assistant_runs 读取完整结果）"
        lines.append(f"- [{record.get('status')}] {str(record.get('goal') or '')[:120]}：{summary}")
        for gap in card.get("data_gaps") or []:
            lines.append(f"  缺口：{gap}")
    return "\n".join(lines)


async def _append_wake_reply(
    session_id: str, answer: str, records: list[dict], wake_id: str
) -> str | None:
    """把整合回复幂等追加进源会话 transcript（对齐定时回落的 notification_id 语义）。

    返回 None 表示源会话已不存在（调用方收口 discarded）；数据库异常向上抛出，
    由 drain 重排等下一次触发重试。
    """
    from sqlalchemy import func, select

    from app.db.models_session import SessionDB, SessionMessageDB
    from app.db.session_database import session_async_session

    run_ids = [str(record.get("run_id") or "") for record in records]
    async with session_async_session() as session:
        source = (
            await session.execute(
                select(SessionDB).where(SessionDB.session_id == session_id).with_for_update()
            )
        ).scalar_one_or_none()
        if source is None:
            logger.warning("delegation_wake_session_missing", session_id=session_id)
            return None
        existing = (
            await session.execute(
                select(SessionMessageDB.id).where(
                    SessionMessageDB.session_id == session_id,
                    SessionMessageDB.data["wake_id"].as_string() == wake_id,
                )
            )
        ).scalar_one_or_none()
        if existing:
            return f"msg_{existing}"
        sequence = (
            await session.execute(
                select(func.max(SessionMessageDB.sequence_number)).where(
                    SessionMessageDB.session_id == session_id
                )
            )
        ).scalar_one()
        now = datetime.now(UTC).replace(tzinfo=None)
        message = SessionMessageDB(
            session_id=session_id,
            role="assistant",
            msg_type="final",
            content=answer,
            data={
                "answer": answer,
                "wake_id": wake_id,
                "source": "delegation_wakeup",
                "delegation_run_ids": run_ids,
            },
            sequence_number=(sequence if sequence is not None else -1) + 1,
            timestamp=now,
            created_at=now,
        )
        session.add(message)
        await session.flush()
        source.updated_at = now
        await session.commit()
        return f"msg_{message.id}"


def _set_wake_state(record: dict, state: str, *, reason: str = "") -> None:
    record["wake_state"] = state
    if reason:
        record["wake_state_reason"] = reason
    _persist_record(record)


def _persist_record(record: dict) -> None:
    try:
        from config.settings import settings

        from app.social.assistant_runs import AssistantRunService

        owner = record.get("owner_user_id")
        if not owner:
            return
        AssistantRunService()._save(settings.project_id, str(owner), record)
    except Exception:
        logger.warning(
            "delegation_wake_state_persist_failed",
            run_id=record.get("run_id"),
            exc_info=True,
        )
