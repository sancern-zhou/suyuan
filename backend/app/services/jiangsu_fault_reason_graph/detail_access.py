"""阶段 C2 详细文件的读取护栏（评审 10.1 P1 C2 授权）。

``diagnostic_guidance/`` 下的详细文件在数据注册表（通用可读面）里，哈希路径本身不能校验归属。
本模块在共享读取边界（``path_config.is_agent_readable_path`` 与 ``read_file``）注册一个
守卫：只有当前**正在运行的**智能事件研判执行，且请求路径恰好等于**本轮派发快照**登记的
``diagnostic_guidance_path``、冻结记录仍满足发布与版本复核条件时才放行。

即使路径已知：跨会话（session 不匹配）、跨事件、旧轮次（令牌/快照不匹配）、身份缺失
（无执行上下文或非研判任务）、知识版本已变化或撤回，一律拒绝（守卫失败按拒绝处理）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.utils.path_config import get_data_registry, register_read_guard, resolve_agent_path

# 与 shadow.DETAIL_DIRNAME 保持一致（shadow 还需被无环导入，这里不反向依赖）。
DETAIL_DIRNAME = Path("jiangsu_smart_events") / "diagnostic_guidance"


def detail_root() -> Path:
    return (get_data_registry() / DETAIL_DIRNAME).resolve()


def detail_read_guard(path: Path, context: Any) -> bool:
    """守卫：当前执行上下文只能读本轮快照登记的那一个详细文件。"""
    from app.services.jiangsu_smart_event_store import read_dispatch
    from app.tools.jiangsu.fault_reason_paths import (
        _delivery_policy_problem,
        _round_context,
        _smart_event_service,
    )

    try:
        event_id, attrs = _round_context(context)
        service = _smart_event_service()
        if service._graph_config_conflict():
            return False
        data = read_dispatch(service.packages.root, event_id, attrs)
        payload = data.get("payload") or {}
        entry = payload.get("diagnostic_guidance_path")
        if not entry or resolve_agent_path(str(entry)).resolve() != Path(path).resolve():
            return False
        record = payload.get("diagnostic_guidance") or {}
        if not record:
            return False
        return _delivery_policy_problem(record, service.load_config()) is None
    except (ValueError, OSError, KeyError, TypeError):
        return False


def register_detail_read_guard() -> None:
    """启动时注册（幂等）：jiangsu-ops 项目的 scheduled 生命周期块调用。"""
    register_read_guard(detail_root(), detail_read_guard)
