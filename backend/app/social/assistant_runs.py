"""Personal delegation records; execution and cancellation reuse workflow runtime."""

import asyncio
import json
import os
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import structlog

from app.agent.workflow.registry import active_workflow_registry
from app.social.assistant_request import require_assistant_request
from app.tools.scheduled_tasks.session_identity import resolve_task_user
from app.utils.argument_coercion import coerce_bool_flag, coerce_json_object
from app.utils.path_config import get_data_registry, resolve_agent_path

_LIVE_TASKS = set()
# 进程内登记：源会话 → 后台委派 task。用于会话运行时在交付边界等待
# 委派完成并把结果作为工具观察注入（参考 _LIVE_TASKS 的进程内语义：
# 进程重启后登记丢失，等待自然退化为"无待完成委派"）。
_PENDING_BY_SESSION: dict[str, set] = {}
# (session_id, run_id) → 连续无进展 get 次数；用于反轮询软提示（见 _polling_hint）。
_GET_POLL_COUNTS: dict[tuple[str, str], int] = {}
managed_delegation = ContextVar("managed_assistant_delegation", default=None)
TERMINAL = {"succeeded", "failed", "cancelled", "partial"}

logger = structlog.get_logger()


def _now():
    return datetime.now(UTC).isoformat()


def background_runs_view(session_id: str) -> list[dict]:
    """源会话在跑的后台委派概览（不含结果），供会话快照/状态卡使用。"""
    view = []
    for task in _PENDING_BY_SESSION.get(session_id) or ():
        record = getattr(task, "_assistant_run_record", None) or {}
        view.append(
            {
                "run_id": record.get("run_id"),
                "kind": record.get("kind"),
                "status": record.get("status"),
                "goal": record.get("goal"),
                "target_mode": record.get("target_mode"),
            }
        )
    return view


def build_delegation_result_card(item: dict, serialized: str) -> dict:
    """大结果降为摘要卡：≤600 字摘要 + 产物指针 + 完整结果读取方式。

    对齐"返回=投递不是代理"（方案 D5）：assistant 上下文只吸收摘要与
    产物位置，完整结果留在委派记录里按需读取（manage_assistant_runs
    action=result）。
    """
    raw = item.get("result")
    summary = ""
    artifacts: list = []
    data_gaps: list = []
    if isinstance(raw, dict):
        data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        envelope = (
            data.get("result_envelope")
            if isinstance(data.get("result_envelope"), dict)
            else {}
        )
        summary = str(envelope.get("summary") or raw.get("summary") or "").strip()[:600]
        # 缺口声明随卡透出（C4）：父模型只看卡时也必须看到缺口，不得当作零。
        outputs = (
            envelope.get("outputs") if isinstance(envelope.get("outputs"), dict) else {}
        )
        for gap in (outputs.get("data_gaps") or [])[:5]:
            data_gaps.append(str(gap)[:120])
        for path in (data.get("file_paths") or [])[:10]:
            artifacts.append({"kind": "file", "path": str(path)})
        for url in (data.get("chart_urls") or [])[:10]:
            artifacts.append({"kind": "chart", "url": str(url)})
        for ref in (data.get("resource_refs") or [])[:10]:
            if isinstance(ref, dict) and ref.get("resource_id"):
                artifacts.append(
                    {
                        "kind": "resource",
                        "resource_id": str(ref["resource_id"]),
                        "name": ref.get("label"),
                    }
                )
    return {
        "content": summary,
        "total_chars": len(serialized),
        "truncated": True,
        "artifacts": artifacts,
        "data_gaps": data_gaps,
        "full_result_pointer": (
            f"manage_assistant_runs action=result run_id={item.get('run_id')}"
        ),
    }


def apply_inline_or_spill(results: list, inline_chars: int) -> None:
    """交付边界吸收的内联/溢出策略：小结果整体内联，大结果降为摘要卡。"""
    for item in results:
        raw = item.get("result")
        serialized = (
            json.dumps(raw, ensure_ascii=False, default=str) if raw is not None else ""
        )
        if len(serialized) <= inline_chars:
            continue
        item["result"] = build_delegation_result_card(item, serialized)


class AssistantRunService:
    def __init__(self, root=None, registry=None):
        self.root = (
            resolve_agent_path(root) if root is not None else get_data_registry() / "assistant_runs"
        )
        self.registry = registry or active_workflow_registry

    def _directory(self, project, owner):
        return self.root / sha256(f"{project}\0{owner}".encode()).hexdigest()

    def _path(self, project, owner, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"delegation_[0-9a-f]{32}", run_id):
            raise ValueError("无效的委派运行 ID")
        return self._directory(project, owner) / f"{run_id}.json"

    def get(self, project, owner, run_id):
        path = self._path(project, owner, run_id)
        if not path.is_file():
            raise ValueError("未找到本人的委派运行")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, project, owner, record):
        path = self._path(project, owner, record["run_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f".{uuid4().hex}.tmp"
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    async def inspect(self, project, owner, record):
        view = {key: value for key, value in record.items() if key != "result"}
        if record["status"] not in TERMINAL:
            active = await self.registry.is_active(record["run_id"])
            if not active:
                view["status"] = "unknown"
                view["notice"] = "没有可确认的活动执行器；不能据此判定完成，未自动重跑"
        return view

    def pending_background_count(self, session_id: str) -> int:
        """源会话当前仍在运行的后台委派数（进程内登记）。"""
        return len(_PENDING_BY_SESSION.get(session_id) or ())

    @staticmethod
    def _result_from_task(task) -> dict:
        record = getattr(task, "_assistant_run_record", None) or {}
        return {
            "run_id": record.get("run_id"),
            "kind": record.get("kind"),
            "status": record.get("status"),
            "target_mode": record.get("target_mode"),
            "goal": record.get("goal"),
            "result": record.get("result"),
        }

    def _pending_task(self, session_id: str, run_id: str):
        for task in _PENDING_BY_SESSION.get(session_id) or ():
            record = getattr(task, "_assistant_run_record", None) or {}
            if record.get("run_id") == run_id:
                return task
        return None

    async def collect_completed_runs(self, session_id: str) -> tuple[list[dict], int]:
        """非阻塞收割本会话已完成的后台委派，返回 (结果列表, 仍在运行数)。

        供会话运行时在工具轮次边界注入"完成通知"观察（轮询风暴修复）：
        委派一完成下一轮即可看到结果，模型无需查询 manage_assistant_runs。
        """
        tasks = set(_PENDING_BY_SESSION.get(session_id) or ())
        if not tasks:
            return [], 0
        done, pending = await asyncio.wait(tasks, timeout=0)
        for task in done:
            # 结果注入了本回合，等同交付边界吸收：就地认领，等待中的唤醒回合
            # 不再就同一结果补发摘要。
            _claim_absorbed_in_turn(getattr(task, "_assistant_run_record", None))
        return [self._result_from_task(task) for task in done], len(pending)

    async def wait_for_run(
        self,
        project,
        owner,
        run_id: str,
        timeout: float,
        *,
        poll_interval: float = 1.0,
    ) -> dict:
        """阻塞等待单个委派到达终态，返回最新 record（超时则可能仍非终态）。

        进程内 pending task 优先（完成即唤醒，无轮询开销）；task 不在本
        进程（多 worker 部署、进程重启）时退化为落盘文件轮询——run() 的
        finally 会把终态 _save 到磁盘，跨 worker 依然可见。
        """
        record = self.get(project, owner, run_id)
        if record.get("status") in TERMINAL:
            return record
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, min(float(timeout), 3600.0))
        task = self._pending_task(str(record.get("source_session_id") or ""), run_id)
        if task is not None:
            remaining = deadline - loop.time()
            if remaining > 0:
                await asyncio.wait({task}, timeout=remaining)
            in_memory = getattr(task, "_assistant_run_record", None)
            if isinstance(in_memory, dict):
                record = in_memory
            if record.get("status") in TERMINAL:
                return record
        while loop.time() < deadline:
            await asyncio.sleep(poll_interval)
            try:
                record = self.get(project, owner, run_id)
            except ValueError:
                break
            if record.get("status") in TERMINAL:
                return record
        return record

    async def wait_for_session_runs(self, session_id: str, timeout: float) -> tuple[list[dict], int]:
        """等待该会话的后台委派完成，返回 (已完成结果列表, 仍在运行数)。

        结果取自进程内 record 引用（状态由 run() 就地更新），不落盘读取；
        超时后仅返回已完成部分，未完成者留给调用方决定后续。
        """
        tasks = set(_PENDING_BY_SESSION.get(session_id) or ())
        if not tasks:
            return [], 0
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        results = []
        for task in done:
            _claim_absorbed_in_turn(getattr(task, "_assistant_run_record", None))
            results.append(self._result_from_task(task))
        return results, len(pending)

    async def command(
        self,
        context,
        *,
        action,
        run_id=None,
        message=None,
        offset=0,
        limit=20,
        wait_seconds=0,
    ):
        from config.settings import settings

        user = await resolve_task_user(context)
        project, owner = settings.project_id, user.id
        if action not in {"list", "get", "result", "cancel", "steer"}:
            raise ValueError("不支持的委派操作")
        try:
            wait_seconds = float(wait_seconds)
        except (TypeError, ValueError):
            raise ValueError("wait_seconds 须为不小于 0 的秒数")
        if wait_seconds < 0 or wait_seconds > 600:
            raise ValueError("wait_seconds 须在 0-600 秒之间")
        if action == "list":
            paths = sorted(
                self._directory(project, owner).glob("delegation_*.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            records = [
                json.loads(path.read_text(encoding="utf-8"))
                for path in paths[offset : offset + min(limit, 50)]
            ]
            return {"runs": [await self.inspect(project, owner, record) for record in records]}
        record = self.get(project, owner, run_id)
        if action in {"cancel", "steer"}:
            require_assistant_request(context.session_id)
            if getattr(context, "scheduled_task_context", None):
                raise PermissionError("后台任务不能新增委派指令")
            if record["status"] in TERMINAL:
                raise ValueError("该运行已经结束，请读取结果；后续修改需显式复用子会话")
            if action == "cancel":
                accepted = await self.registry.cancel(run_id, reason="assistant_user_cancelled")
            else:
                from app.agent.runtime.steering import steering_registry

                if not isinstance(message, str) or not message.strip() or len(message) > 20000:
                    raise ValueError("补充要求须为非空文本且不超过20000字符")
                if record["kind"] != "child" or not record.get("child_session_id"):
                    raise ValueError("该运行暂不支持补充要求；不要重启或伪造已受理")
                accepted = await steering_registry.add_input(record["child_session_id"], message)
            return {
                "run_id": run_id,
                "accepted": accepted,
                "status": f"{action}_requested" if accepted else "not_accepted",
                "notice": "受理不等于已停止或已处理；请再次查询真实状态",
            }
        if action == "result":
            if "result" not in record:
                return {
                    "run": await self.inspect(project, owner, record),
                    "result_available": False,
                }
            serialized = json.dumps(record["result"], ensure_ascii=False, default=str)
            size = min(limit, 20000)
            return {
                "run_id": run_id,
                "status": record["status"],
                "result_available": True,
                "content": serialized[offset : offset + size],
                "offset": offset,
                "total_chars": len(serialized),
                "has_more": offset + size < len(serialized),
            }
        if action == "get":
            if wait_seconds > 0 and record["status"] not in TERMINAL:
                record = await self.wait_for_run(project, owner, run_id, wait_seconds)
            view = await self.inspect(project, owner, record)
            hint = self._polling_hint(context, run_id, record, used_wait=bool(wait_seconds))
            if hint:
                view["polling_hint"] = hint
            return {"run": view}
        return {"run": await self.inspect(project, owner, record)}

    @staticmethod
    def _polling_hint(context, run_id: str, record: dict, *, used_wait: bool) -> str | None:
        """连续无进展 get 的反轮询提示；等待式查询或到达终态即清零。

        事故复盘（2026-11-08）显示主 Agent 会把 get 当唯一进度通道空转上百
        次：这里在第三次起直接在返回里给出确定性改道指引（错误信息即召回
        钩子），引导模型改用 wait_seconds 阻塞等待或转做其他工作。
        """
        key = (str(getattr(context, "session_id", "") or ""), str(run_id))
        if record.get("status") in TERMINAL or used_wait:
            _GET_POLL_COUNTS.pop(key, None)
            return None
        count = min(_GET_POLL_COUNTS.get(key, 0) + 1, 9999)
        if len(_GET_POLL_COUNTS) > 128:
            for stale in list(_GET_POLL_COUNTS)[: len(_GET_POLL_COUNTS) - 128]:
                _GET_POLL_COUNTS.pop(stale, None)
        _GET_POLL_COUNTS[key] = count
        if count < 3:
            return None
        return (
            "该运行仍为 running，连续查询未带来新信息。不要继续轮询："
            "改用 action=get 且传 wait_seconds（如 120）阻塞等待终态；"
            "或先执行其他工作/直接给出阶段答复，委派完成后系统会自动把结果注入。"
        )

    async def launch(self, context, execute, kwargs, *, kind):
        from config.settings import settings

        user = await resolve_task_user(context)
        request = require_assistant_request(context.session_id)
        if getattr(context, "scheduled_task_context", None):
            raise PermissionError("后台任务不能新增用户委派")
        project, owner = settings.project_id, user.id
        kwargs = dict(kwargs)
        raw_background = kwargs.pop("run_in_background", None)
        # 委派负载可能整包被模型序列化成 JSON 字符串（历史轨迹实测）：不在这里
        # 解析的话，goal 提取与下游 execute 都会按字符串处理而失败。
        kwargs["workflow"] = coerce_json_object(kwargs.get("workflow")) or kwargs.get("workflow")
        # 阶段 B：助手委派默认后台执行（首轮先答复计划，结果在交付边界按
        # 内联/溢出策略整合）；显式传 false 才同步等待。开关可按部署回退。
        # 布尔可能以字符串送达（"false"/"true"）：bool("false") 是 True，必须按字面读。
        background = coerce_bool_flag(
            raw_background, default=settings.assistant_delegation_background_default
        )
        if kwargs.get("background_task_id") or kwargs.get("cancel_background_task"):
            raise ValueError("查询或停止委派请使用 manage_assistant_runs")
        run_id = "delegation_" + uuid4().hex
        record = {
            "run_id": run_id,
            "kind": kind,
            "status": "running",
            "owner_user_id": user.id,
            "source_session_id": context.session_id,
            "source_request_id": request.request_id,
            "target_mode": kwargs.get("target_mode"),
            "goal": str(
                kwargs.get("goal")
                or kwargs.get("task_description")
                or (kwargs.get("workflow") or {}).get("goal")
                or "工作流委派"
            )[:500],
            "created_at": _now(),
            "updated_at": _now(),
        }
        if kind == "child":
            kwargs = self.child_arguments(project, owner, record, kwargs)
        self._save(project, owner, record)
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def run():
            token = managed_delegation.set((self, project, owner, record))
            try:
                entered.set()
                await gate.wait()
                result = await execute(context=context, **kwargs)
                record["result"] = result
                status = result.get("status") if isinstance(result, dict) else None
                record["status"] = (
                    status
                    if status in TERMINAL
                    else "failed"
                    if isinstance(result, dict) and result.get("success") is False
                    else "succeeded"
                )
                return {
                    **result,
                    "metadata": {**(result.get("metadata") or {}), "assistant_run_id": run_id},
                }
            except asyncio.CancelledError:
                record["status"] = "cancelled"
                raise
            except Exception:
                record["status"] = "failed"
                raise
            finally:
                managed_delegation.reset(token)
                record["updated_at"] = _now()
                try:
                    self._save(project, owner, record)
                finally:
                    await self.registry.unregister(run_id)

        task = asyncio.create_task(run())

        class CancellationHandle:
            async def cancel(self, *, reason):
                task.cancel()

        try:
            await self.registry.register(
                run_id, CancellationHandle(), session_id=context.session_id
            )
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self.registry.unregister(run_id)
            record["status"] = "failed"
            self._save(project, owner, record)
            raise
        gate.set()
        _LIVE_TASKS.add(task)
        if background:
            # 供源会话运行时在交付边界等待并读取结果（wait_for_session_runs）。
            task._assistant_run_record = record
            _PENDING_BY_SESSION.setdefault(context.session_id, set()).add(task)

        def finished(done):
            _LIVE_TASKS.discard(done)
            record = getattr(done, "_assistant_run_record", None)
            if record is not None:
                session_tasks = _PENDING_BY_SESSION.get(
                    str(record.get("source_session_id") or "")
                )
                if session_tasks is not None:
                    session_tasks.discard(done)
                _request_wake_after_terminal(record)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        # Do not expose a handle before the coroutine can persist cancellation.
        try:
            await entered.wait()
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        if background:
            return {
                "success": True,
                "status": "async_launched",
                "data": {"run_id": run_id},
                "summary": (
                    "委派已受理（后台执行）。不要轮询进度：需要等待时用 "
                    "manage_assistant_runs action=get run_id 传 wait_seconds（如 120）阻塞等待；"
                    "也可先做其他工作或给出阶段答复，委派完成后系统会自动把结果注入下一轮。"
                ),
            }
        return await task

    async def steer_run(
        self, project, owner, *, session_id: str, run_id: str, message: str
    ) -> bool:
        """HTTP 追问直通（阶段 B）：把用户追问写入运行中子会话的 steering。

        与 command(action="steer") 同一套状态校验；HTTP 侧以会话归属校验
        （路由层 _source 确保 owner==user）+ web_assistant_request 权限域
        替代工具上下文。
        """
        record = self.get(project, owner, run_id)
        if record.get("source_session_id") != session_id:
            raise PermissionError("委派不属于该会话")
        require_assistant_request(session_id)
        if record["status"] in TERMINAL:
            raise ValueError("该运行已经结束，请读取结果；后续修改需显式复用子会话")
        if record["kind"] != "child" or not record.get("child_session_id"):
            raise ValueError("该运行暂不支持补充要求；不要重启或伪造已受理")
        from app.agent.runtime.steering import steering_registry

        accepted = await steering_registry.add_input(record["child_session_id"], message)
        if accepted:
            await self._persist_steer_message(session_id, record["run_id"], message)
        return accepted

    async def _persist_steer_message(self, session_id: str, run_id: str, message: str) -> None:
        """把转交消息落进父会话 transcript（fail-soft）。

        落库后前端轮询快照即可见，无需本地回显；写入失败只记日志，
        不影响 steering 已受理的事实。
        """
        try:
            from app.db.session_repository import get_session_repository

            await get_session_repository().add_message(
                session_id,
                {
                    "role": "user",
                    "type": "user",
                    "content": message,
                    "data": {"source": "direct_through", "run_id": run_id},
                },
            )
        except Exception:  # noqa: BLE001 — 回显不阻塞转交
            logger.warning(
                "assistant_steer_message_persist_failed",
                session_id=session_id,
                run_id=run_id,
                exc_info=True,
            )

    def child_arguments(self, project, owner, record, kwargs):
        kwargs = dict(kwargs)
        supplied_session = kwargs.get("session_id")
        if supplied_session:
            paths = self._directory(project, owner).glob("delegation_*.json")
            records = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
            if not any(supplied_session in item.get("child_sessions", []) for item in records):
                raise PermissionError("子会话不属于本人的委派记录")
        kwargs["force_new_session"] = not bool(supplied_session)
        prior_callback = kwargs.get("_on_session_started")

        def started(session_id):
            sessions = record.setdefault("child_sessions", [])
            if session_id not in sessions:
                sessions.append(session_id)
            if record["kind"] == "child":
                record["child_session_id"] = session_id
            self._save(project, owner, record)
            if prior_callback:
                prior_callback(session_id)

        kwargs["_on_session_started"] = started
        return kwargs


def _claim_absorbed_in_turn(record: dict | None) -> None:
    """回合内吸收了后台委派结果时就地认领，唤醒通路据此让路。

    终态回调（done callback）总是先于 asyncio.wait 的等待方恢复，所以认领时
    wake_state 多半已是 pending（已入队、唤醒回合正让路排队）——同样要认领，
    否则回合结束时会就同一结果再补发一份重复摘要。已投递/已丢弃的终态不覆盖。
    """
    if record and record.get("wake_state") in (None, "", "pending"):
        record["wake_state"] = "absorbed_in_turn"
        _persist_wake_state(record)


def _persist_wake_state(record: dict) -> None:
    """把 wake_state 收口落盘（fail-soft）：账本与磁盘委派记录保持同形。"""
    try:
        from config.settings import settings

        owner = record.get("owner_user_id")
        if not owner:
            return
        AssistantRunService()._save(settings.project_id, str(owner), record)
    except Exception:
        logger.warning(
            "assistant_delegation_wake_state_persist_failed",
            run_id=record.get("run_id"),
            exc_info=True,
        )


def _request_wake_after_terminal(record: dict) -> None:
    """后台委派终态沿：交付边界未认领时请求唤醒（对齐 ZCode 完成通知生产者）。

    终态为 cancelled（用户取消/停止）的委派不唤醒，直接收口 discarded；
    交付边界吸收方会把 wake_state 改为 absorbed_in_turn，本函数据此让路。
    """
    try:
        if record.get("wake_state"):
            return
        status = record.get("status")
        if status == "cancelled":
            record["wake_state"] = "discarded"
            _persist_wake_state(record)
            return
        if status not in TERMINAL:
            return
        from config.settings import settings

        if not settings.assistant_delegation_wakeup_enabled:
            return
        record["wake_state"] = "pending"
        _persist_wake_state(record)
        from app.social.assistant_wakeup import request_delegation_wakeup

        request_delegation_wakeup(record)
    except Exception:
        logger.warning(
            "assistant_delegation_wake_request_failed",
            run_id=record.get("run_id"),
            exc_info=True,
        )
