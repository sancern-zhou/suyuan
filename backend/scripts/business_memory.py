"""定时任务业务记忆的宿主机管理入口：转发给 app.scheduled_tasks.business_memory.manage。

用法（宿主机，conda backend_py311）：

    cd backend
    python scripts/business_memory.py --env-file .env.jiangsu-ops list
    python scripts/business_memory.py --env-file .env.jiangsu-ops show --task jiangsu_smart_event_ai_judgment --version 3
    python scripts/business_memory.py --env-file .env.jiangsu-ops approve --task jiangsu_smart_event_ai_judgment --version 3 --approver <审批人>
    python scripts/business_memory.py --env-file .env.jiangsu-ops revoke --task jiangsu_smart_event_ai_judgment --approver <审批人>
    python scripts/business_memory.py --env-file .env.jiangsu-ops rebuild --task jiangsu_smart_event_ai_judgment
    python scripts/business_memory.py --env-file .env.jiangsu-ops mode --task jiangsu_smart_event_ai_judgment --mode shadow --approver <操作人>

``--env-file`` 决定项目标识（来源扩展与快照命名空间）和数据注册表位置，与 worker 使用
同一份环境文件；已存在的环境变量优先，不覆盖。不带 ``--env-file`` 时沿用当前环境。

Windows 开发机没有 fcntl：旧执行摘要链路的 TaskCaseStorage 在导入时需要它。本脚本不读写
旧链路，只在缺失时于本进程注入无操作替身；业务记忆自身的文件锁走 portalocker，不受影响。
Linux 容器内可直接 ``python -m app.scheduled_tasks.business_memory.manage``。
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))


def _load_env_file(path: Path) -> None:
    """读取后端环境文件；已存在的环境变量优先，不覆盖。"""
    if not path.is_file():
        raise SystemExit(f"环境文件不存在：{path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")
    print(f"env_file_loaded path={path}")


def _install_fcntl_stub() -> None:
    try:
        import fcntl  # noqa: F401
    except ModuleNotFoundError:
        stub = types.ModuleType("fcntl")
        stub.LOCK_EX, stub.LOCK_SH, stub.LOCK_UN, stub.LOCK_NB = 2, 1, 8, 4
        stub.flock = lambda *args, **kwargs: None
        sys.modules.setdefault("fcntl", stub)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--env-file"]:
        if len(args) < 2:
            raise SystemExit("--env-file 需要一个路径")
        _load_env_file(Path(args[1]).expanduser().resolve())
        args = args[2:]
    _install_fcntl_stub()
    from app.scheduled_tasks.business_memory.manage import main as manage_main

    return manage_main(args)


if __name__ == "__main__":
    sys.exit(main())
