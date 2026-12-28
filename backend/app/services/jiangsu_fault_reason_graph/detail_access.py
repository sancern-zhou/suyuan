"""阶段 C2 详细文件的读取护栏（评审 10.1 P1 C2 授权）。

``diagnostic_guidance/`` 下的详细文件在数据注册表（通用可读面）里，哈希路径本身不能校验归属。
本模块在共享读取边界（``path_config.is_agent_readable_path`` 与 ``read_file``、``execute_python``
的声明输入与字面量直读）注册一个守卫：只有当前**正在运行的**智能事件研判执行，且请求路径恰好等于
**本轮派发快照**登记的 ``diagnostic_guidance_path``、冻结记录仍满足发布与版本复核条件，并且详情
开关此刻显式开启时才放行。

即使路径已知：跨会话（session 不匹配）、跨事件、旧轮次（令牌/快照不匹配）、身份缺失
（无执行上下文或非研判任务）、知识版本已变化或撤回、开关已关闭，一律拒绝（守卫失败按拒绝处理）。

护栏只能约束经过共享读取边界的入口：没有文件系统沙箱的部署（Windows 的 ``execute_python``）
里，模型代码用动态拼出的路径直接 ``open()`` 不经过这里——这是 C2 启用的前置缺口，见方案 §13。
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
    """守卫：当前执行上下文只能读本轮快照登记的那一个详细文件，且详情开关此刻显式开启。

    每次读取都重新取配置（评审 12.3：关闭开关立即停止后续读取）；开关不是显式的 ``True``
    （关闭、缺项、非布尔值）或配置读取失败即拒绝，不再做后续校验。同一次校验只用这一份配置。
    这里只约束 C2 详细文件，不影响独立开启的 C3 查询工具。
    """
    from app.services.jiangsu_fault_reason_graph.shadow import DETAIL_FILE_KEY
    from app.services.jiangsu_smart_event_store import read_dispatch
    from app.tools.jiangsu.fault_reason_paths import (
        _delivery_policy_problem,
        _round_context,
        _smart_event_service,
    )

    try:
        service = _smart_event_service()
        config = service.load_config()
        if not isinstance(config, dict) or config.get(DETAIL_FILE_KEY) is not True:
            return False
        event_id, attrs = _round_context(context)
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
        return _delivery_policy_problem(record, config) is None
    except (ValueError, OSError, KeyError, TypeError):
        return False


def register_detail_read_guard() -> None:
    """启动时注册（幂等）：jiangsu-ops 项目的 scheduled 生命周期块调用。"""
    register_read_guard(detail_root(), detail_read_guard)
