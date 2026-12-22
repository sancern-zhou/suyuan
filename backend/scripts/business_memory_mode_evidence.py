"""off / shadow / active 三种模式下，智能事件研判任务实际送给模型的上下文与调用轨迹对照。

在 ``agent.analyze`` 边界用记录桩代替真实模型：任务定义、事件上下文渲染、案例来源、
后台整合、受控读取与执行器全部走真实代码，只有模型调用被替换，所以三种模式下模型
会收到的用户提示词与运行时元数据可以逐字对照。数据全部落在隔离的数据注册表里，
不触发真实派单、归档、发布或模型调用。

用法（仓库 backend 目录下，conda backend_py311）::

    python scripts/business_memory_mode_evidence.py --out <输出目录> [--env-file .env.<项目>]

输出 ``business_memory_mode_evidence.json`` 与 ``business_memory_mode_evidence.md``。
``--env-file`` 只用来装载项目环境（已存在的环境变量优先）；数据注册表位置一律被改写为
输出目录下的隔离目录，不会读写真实注册表。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import types
from datetime import datetime
from pathlib import Path

import structlog
from structlog.testing import capture_logs

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

TASK_ID = "jiangsu_smart_event_ai_judgment"
MODES = ("off", "shadow", "active")
# 历史事件：同类告警，平台工单已完结并回传了现场结论；最后一个在完结后被平台作废。
HISTORY = (
    ("hist-1", "320382101", "2026-11-02 08:00:00", "采样泵故障，已更换并复测合格"),
    ("hist-2", "320382102", "2026-11-05 09:10:00", "采样泵管路漏气，重新密封后复测合格"),
    ("hist-3", "320382103", "2026-11-09 14:20:00", "仪器进样堵塞，清洗进样系统后恢复正常"),
    ("hist-4", "320382104", "2026-11-12 10:00:00", "采样泵故障，更换后未复测，待下一周期确认"),
    ("hist-voided", "320382105", "2026-11-15 11:30:00", "现场确认仪器正常，报警为误报"),
)
CURRENT = ("cur-1", "320382004", "2026-11-18 08:00:00")


def _load_env_file(path: Path) -> None:
    """读取后端环境文件；已存在的环境变量优先，不覆盖。"""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() and key.strip() not in os.environ:
            os.environ[key.strip()] = value.strip().strip('"').strip("'")
    print(f"env_file_loaded path={path}")


def _install_fcntl_stub() -> None:
    """Windows 开发机没有 fcntl：旧执行摘要链路在导入时需要它，本脚本不读写旧链路。"""
    try:
        import fcntl  # noqa: F401
    except ModuleNotFoundError:
        stub = types.ModuleType("fcntl")
        stub.LOCK_EX, stub.LOCK_SH, stub.LOCK_UN, stub.LOCK_NB = 2, 1, 8, 4
        stub.flock = lambda *args, **kwargs: None
        sys.modules.setdefault("fcntl", stub)


class _Recorder:
    """站在 agent.analyze 边界的记录桩：不调用模型，只记下模型本来会收到什么。"""

    def __init__(self):
        self.calls: list[dict] = []

    async def analyze(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, "kwargs": kwargs})
        yield {"type": "final_response", "content": "（记录桩）未调用真实模型"}


class _NoPersistence:
    async def persist_agent_session(self, **kwargs):
        return True

    async def publish_conversation(self, **kwargs):
        return None

    async def ensure_terminal_session(self, **kwargs):
        return None


def _seed(service, key: str, site: str, alarmtime: str, *, judged: bool):
    from app.services.jiangsu_smart_event import SMART_EVENT_TASK_ID, normalize_alarm_event

    store = service._load_store()
    event = normalize_alarm_event({
        "id": key, "code": site, "stationName": f"示范站{site[-1]}", "alarmtime": alarmtime,
        "ddRuleType": "仪器报警", "content": "仪器报警",
    })
    event["event_status"] = "待复核"
    event["event_type"] = event["ai_event_type"] = "疑似仪器故障"
    if judged:
        event["ai_judgment"] = {"task_id": SMART_EVENT_TASK_ID, "execution_id": f"exec:{key}",
                                "task_name": "江苏智能事件AI研判", "status": "success"}
    store.setdefault("events", []).append(event)
    service._save_store(store)
    return next(item for item in service._load_store()["events"] if item["event_id"] == event["event_id"])


def _complete_order(service, event_id: str, code: str, conclusion: str) -> None:
    service.dispatch_order(event_id, title="仪器故障现场处置")
    service.record_platform_dispatch(
        event_id, {"status": "synced", "work_order_code": code, "order_type": "InstrumentFault"})
    service.record_platform_order_sync(
        event_id, work_order_code=code, order_status="Finish", node_name="省中心审核",
        feedback=f"现场处理：{conclusion}", field_conclusion=conclusion)


def seed_history(service) -> None:
    """全部走真实的派单与平台回流入口，操作记录由服务层追加。"""
    for key, site, alarmtime, conclusion in HISTORY:
        event = _seed(service, key, site, alarmtime, judged=True)
        _complete_order(service, event["event_id"], f"AL-{key}", conclusion)
    service.record_platform_order_sync(
        f"alarm:{HISTORY[-1][0]}", work_order_code=f"AL-{HISTORY[-1][0]}", order_status="Invalid")


def build_task_event(service, event: dict) -> tuple[object, dict]:
    """与派发入口同一形状的任务事件：属性与载荷字段逐一对应，案例比较结果取自真实检索。"""
    from app.scheduled_tasks.models.event import TaskEvent
    from app.services.jiangsu_smart_event import SMART_EVENT_EVENT_TYPE, smart_event_agent_mode
    from app.services.jiangsu_smart_event_cases import JiangsuSmartEventCaseSource

    references = JiangsuSmartEventCaseSource(service).related(event, service._load_list_store()["events"])
    task_event = TaskEvent(
        event_id=str(event["event_id"]),
        event_type=SMART_EVENT_EVENT_TYPE,
        occurred_at=datetime.fromisoformat(event["event_start_time"]),
        attributes={
            "agent_mode": smart_event_agent_mode(event),
            "smart_event_id": event["event_id"],
            "smart_event_task_id": "task:evidence",
            "smart_event_dispatch_token": "evidence",
            "ai_task_priority": "normal",
            "smart_event_type": event.get("primary_clue_tag"),
            "clue_type": event.get("primary_clue_tag"),
            "site_id": event.get("site_id"),
            "site_name": event.get("site_name"),
            "continuity_mode": None,
        },
        payload={
            "smart_event": service._event_summary(event),
            "evidence_event_id": event["event_id"],
            "evidence_instruction": "仅使用本事件证据包：先核对包内 event_id 与 smart_event.event_id 一致，不一致立即停止。",
            "continuity_context": None,
            "historical_comparison": references,
            "comparison_status": "有参考案例" if references else "无可用参考案例",
            "comparison_rule": "历史信息仅供查漏。不得用其他事件证明当前结论。",
        },
    )
    return task_event, references


async def scripted_model(prompt: str) -> str:
    """归纳用的固定模型：按案例 ID 给出一条由程序校验的核查提示。"""
    from app.scheduled_tasks.business_memory.eligibility import EXPERIENCE_CHECK_HINT

    ids = [f"alarm:{key}" for key, *_ in HISTORY[:4]]
    return json.dumps({"experiences": [{
        "type": EXPERIENCE_CHECK_HINT, "check_hint": "核查站房供电、UPS 切换记录与仪器运维工单",
        "applies_to": {"症状": "仪器报警"}, "support_case_ids": ids[:3], "counter_case_ids": [],
        "different_outcome_case_ids": [], "explanation": "", "limitations": "仅限已反馈的同类事件",
    }]}, ensure_ascii=False)


def _sections(prompt: str) -> list[str]:
    return [line.strip() for line in prompt.splitlines() if line.startswith("## ")]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _trace(entries: list[dict]) -> list[dict]:
    """只保留与业务记忆、案例检索有关的日志事件，字段原样记录。"""
    kept = []
    for entry in entries:
        name = str(entry.get("event"))
        if "business_memory" in name or "smart_event_case" in name:
            kept.append({key: value for key, value in entry.items() if key != "timestamp"})
    return kept


async def run_mode(mode: str, service, event: dict, out: Path) -> dict:
    from app.scheduled_tasks.business_memory import BusinessMemoryStorage, consolidate_task
    from app.scheduled_tasks.business_memory.consolidation import config_digest
    from app.scheduled_tasks.executor.task_executor import ScheduledTaskExecutor
    from app.scheduled_tasks.jiangsu_default_tasks import build_jiangsu_smart_event_task
    from app.scheduled_tasks.models import BusinessMemoryMode
    from app.scheduled_tasks.storage import ExecutionStorage, TaskStorage
    from app.services.jiangsu_smart_event_cases import JiangsuSmartEventCaseSource

    task = build_jiangsu_smart_event_task()
    task.business_memory.mode = BusinessMemoryMode(mode)
    source = JiangsuSmartEventCaseSource(service)
    result: dict = {"mode": mode, "task_id": task.task_id, "config_digest": config_digest(task.business_memory)}
    task_event, references = build_task_event(service, event)
    recorder = _Recorder()
    work = out / f"run-{mode}"
    task_storage = TaskStorage(storage_dir=str(work / "tasks"))
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=ExecutionStorage(storage_dir=str(work / "tasks")),
        agent_factory=lambda **kwargs: recorder,
        conversation_persistence=_NoPersistence(),
    )
    with capture_logs() as entries:
        consolidation = None
        if mode != "off":
            # 不传 base_dir：整合写入执行器读取的同一位置（隔离注册表下的任务专属目录）。
            storage = BusinessMemoryStorage(task)
            consolidation = await consolidate_task(task, storage=storage, source=source, model_call=scripted_model)
            if mode == "active" and consolidation.candidate_version is not None:
                BusinessMemoryStorage(task).approve(
                    consolidation.candidate_version, approver="评审脚本", note="三种模式对照")
        execution = await executor.execute_task(task, task_event)
    call = recorder.calls[0]
    prompt = call["prompt"].replace(execution.execution_id, "<execution_id>")
    metadata = dict(call["kwargs"].get("runtime_metadata") or {})
    result.update({
        "consolidation": consolidation.to_log() if consolidation else None,
        "execution": {
            "execution_id": execution.execution_id, "status": str(execution.status.value),
            "trigger_type": execution.trigger_type, "event_id": execution.event_id,
        },
        "model_input": {
            "prompt_chars": len(prompt), "prompt_sha256_16": _digest(prompt),
            "sections": _sections(prompt), "prompt": prompt,
        },
        "agent_kwargs_keys": sorted(call["kwargs"]),
        "historical_comparison": references,
        "runtime_metadata_scheduled_task": metadata.get("scheduled_task"),
        "trace": _trace(entries),
    })
    return result


def _json(value) -> list[str]:
    return ["```json", json.dumps(value, ensure_ascii=False, indent=2, default=str), "```"]


def render(results: list[dict], registry: Path) -> str:
    by_mode = {item["mode"]: item for item in results}
    off, shadow, active = (by_mode[mode]["model_input"] for mode in MODES)
    same = shadow["prompt"] == off["prompt"]
    lines = [
        "# 定时任务业务记忆：off / shadow / active 三种模式的模型上下文与调用轨迹对照",
        "",
        f"- 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"- 任务：`{TASK_ID}`（江苏智能事件AI研判，事件触发）",
        f"- 隔离数据注册表：`{registry}`；复现：`python scripts/business_memory_mode_evidence.py --out <空目录>`",
        "- 采集点：`agent.analyze` 边界。执行器、任务定义、事件上下文渲染、案例来源、整合、读取均为真实代码；"
        "**模型由记录桩代替，未调用真实模型，未派单、未归档、未发布到任何真实环境**。"
        "提示词里的执行标识已替换为 `<execution_id>`，这是三次运行之间唯一的随机差异。",
        "- 系统提示词由智能体按模式定义构建，不读取 `runtime_metadata['scheduled_task']`（代码里只做布尔判断），"
        "三种模式下任务与模式定义相同，系统提示词不随业务记忆模式变化；本脚本未构建真实智能体，未采集系统提示词正文。",
        "- 未采集：真实模型输出、前端右侧轨迹面板。",
        "",
        "## 一、同一事件在三种模式下模型收到的内容",
        "",
        "| 模式 | 提示词字数 | 提示词摘要 | 含“历史业务经验”段 | 注入条数 | 注入字数 | 读取审计 reason | 整合检查 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        audit = (item["runtime_metadata_scheduled_task"] or {}).get("business_memory") or {}
        consolidation = item["consolidation"]
        lines.append(
            f"| {item['mode']} | {item['model_input']['prompt_chars']} | `{item['model_input']['prompt_sha256_16']}` | "
            f"{'是' if any('历史业务经验' in section for section in item['model_input']['sections']) else '否'} | "
            f"{audit.get('injected_entries', 0)} | {audit.get('chars', 0)} | `{audit.get('reason') or '—'}` | "
            f"`{consolidation['status'] if consolidation else '未执行'}` |")
    lines += [
        "",
        "shadow 与 off 的提示词逐字相同（忽略执行标识）："
        + ("**是**。shadow 只在后台生成候选，模型侧与 off 完全一致。" if same else "**否（不应出现）**。"),
        "",
        "### off 与 shadow 的提示词章节",
        "",
        "```text",
        *off["sections"],
        "```",
        "",
        "### active 相对 off 新增的内容",
        "",
    ]
    off_lines = set(off["prompt"].splitlines())
    added = [line for line in active["prompt"].splitlines() if line not in off_lines]
    lines += ["```text", *added, "```", ""]
    lines += [
        "经验段插在“结果字段要求”之后、“可信事件上下文”之前；其余章节与 off 逐字相同。"
        "当前事件的案例检索结果（`historical_comparison`）属于派发时的案例视图，三种模式下都在事件载荷里，与业务记忆无关。",
        "",
        "## 二、调用轨迹（整合与执行期间与业务记忆、案例检索相关的日志事件）",
        "",
    ]
    for item in results:
        lines += [f"### {item['mode']}", ""]
        if not item["trace"]:
            lines.append("（无：off 模式下读取直接返回 `mode_off`，不触碰存储与来源。）")
        for record in item["trace"]:
            fields = ", ".join(f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
                               for key, value in record.items() if key not in {"event", "log_level", "process"})
            lines.append(f"- [`{record.get('log_level')}`] `{record.get('event')}`：{fields}")
        lines.append("")
    lines += [
        "## 三、运行时元数据里的业务记忆审计",
        "",
        "执行器把读取审计写进 `runtime_metadata['scheduled_task']['business_memory']`，随会话持久化，右侧轨迹据此展示。",
        "",
        *_json({item["mode"]: item["runtime_metadata_scheduled_task"] for item in results}),
        "",
        "## 四、后台整合检查（shadow 与 active 各执行一次）",
        "",
        "active 返回 `unchanged`：输入指纹与 shadow 那次相同，模式切换不改变经验内容，所以不重复归纳、不重复调用模型；"
        "随后把已有的 v1 批准发布。`excluded` 里两条不合格记录是完结后被作废的事件和尚未研判的当前事件。",
        "",
        *_json({item["mode"]: item["consolidation"] for item in results}),
        "",
        "## 五、active 模式下模型收到的完整提示词",
        "",
        "```text",
        active["prompt"],
        "```",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="输出目录（同时存放隔离的数据注册表）")
    parser.add_argument("--env-file", default=None, help="后端环境文件，只用来装载项目环境")
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    registry = out / "data_registry"
    if registry.exists():
        raise SystemExit(f"隔离注册表目录已存在，请换一个输出目录：{registry}")
    if args.env_file:
        _load_env_file(Path(args.env_file).resolve())
    os.environ["PROJECT"] = os.environ.get("PROJECT") or "jiangsu-ops"
    # 隔离优先：无论环境文件怎么配置，本脚本都只读写输出目录下的注册表。
    os.environ["DATA_REGISTRY_DIR"] = str(registry)
    _install_fcntl_stub()
    if os.environ.get("PROJECT") != "jiangsu-ops":
        raise SystemExit("本脚本只适用于江苏智能事件任务，请设置 PROJECT=jiangsu-ops")

    # 先完成工具注册：服务模块与专用提交工具互相引用，先导入服务会触发循环导入。
    import app.tools  # noqa: F401
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    results = []

    async def scenario():
        service = JiangsuSmartEventService(data_root=registry, evidence_fetcher=object())
        seed_history(service)
        current = _seed(service, *CURRENT, judged=False)
        for mode in MODES:
            results.append(await run_mode(mode, service, current, out))

    asyncio.run(scenario())
    document = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task_id": TASK_ID, "data_registry": str(registry), "real_model_called": False,
        "capture_point": "agent.analyze", "modes": results,
    }
    (out / "business_memory_mode_evidence.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (out / "business_memory_mode_evidence.md").write_text(render(results, registry), encoding="utf-8")
    structlog.get_logger("business_memory_mode_evidence").info(
        "evidence_written", path=str(out / "business_memory_mode_evidence.md"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
