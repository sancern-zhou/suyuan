"""
统一路径配置管理

解决项目中路径混乱的问题，确保所有模块使用一致的路径。

重要说明：
- 所有数据、报告、图片等文件统一存储在 backend/backend_data_registry/
- 禁止使用绝对路径或相对路径硬编码
- 所有工具必须使用此配置获取路径
"""
import os
from pathlib import Path
import tempfile
import re
from typing import Iterable
import structlog

logger = structlog.get_logger()

# 安装位置可由部署配置覆盖；未配置时才从本模块位置推导。
_DISCOVERED_BACKEND_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(
    os.environ.get("SUYUAN_BACKEND_ROOT", str(_DISCOVERED_BACKEND_ROOT))
).expanduser().resolve()
PROJECT_ROOT = Path(
    os.environ.get("SUYUAN_PROJECT_ROOT", str(BACKEND_ROOT.parent))
).expanduser().resolve()
TEMP_ROOT = Path(tempfile.gettempdir()).resolve()


def resolve_agent_path(path: str | Path) -> Path:
    """Resolve an Agent-facing filesystem path using the one shared contract.

    Relative paths are always relative to ``PROJECT_ROOT`` (the ``suyuan``
    repository root). Absolute paths are
    accepted and normalized. Access control is deliberately handled separately
    by :func:`is_path_within`, because each tool has a different permission
    boundary.
    """
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("path is required")
    # Do not interpret a path from another OS as a relative server path.
    if os.name != "nt" and (
        re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith(("\\\\", "//"))
    ):
        raise ValueError("path belongs to a different operating system")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate.resolve()


def is_path_within(path: str | Path, allowed_roots: Iterable[str | Path]) -> bool:
    """Return whether a resolved path is contained by any allowed root."""
    resolved = Path(path).expanduser().resolve()
    return any(
        resolved.is_relative_to(Path(root).expanduser().resolve())
        for root in allowed_roots
    )


_AGENT_SENSITIVE_NAME_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".htpasswd")
_AGENT_SENSITIVE_FILE_NAMES = {"social_config.yaml", "credentials.json", "secrets.yaml"}


def is_agent_sensitive_path(path: str | Path) -> bool:
    """Secrets and VCS internals that agent file tools must never touch."""
    resolved = Path(path).expanduser().resolve()
    name = resolved.name
    if name.startswith(".env") or name in _AGENT_SENSITIVE_FILE_NAMES:
        return True
    if name.endswith(_AGENT_SENSITIVE_NAME_SUFFIXES) or name.startswith("id_rsa"):
        return True
    # Session-owned plan state must be accessed through TodoRead/TodoWrite.
    if name.lower() == "todos.json" or name.lower().startswith(".todos-"):
        if (
            resolved.parent.name.lower().startswith("agent_session_")
            and resolved.parent.parent == get_sessions_dir().resolve()
        ):
            return True
    parts = {p.lower() for p in resolved.parts}
    return bool(parts & {".git", ".ssh", ".gnupg"})


def get_chart_snapshots_dir() -> Path:
    return get_sessions_dir() / "resource_content" / "chart_snapshots"


def is_chart_snapshot_path(path: str | Path) -> bool:
    return Path(path).expanduser().resolve().is_relative_to(get_chart_snapshots_dir().resolve())


def _is_memory_md_path(path: Path) -> bool:
    """``memory/<mode>/MEMORY.md`` 与 ``memory/<mode>/<user>/MEMORY.md`` 才是常驻层文件。

    用户隔离模式（assistant、enforcement_exam）多一层用户目录。事实层目录
    （``facts``）下的任何文件都不放行——事实条目必须经记忆工具写入，带校验与
    文件锁；即便文件名恰好是 MEMORY.md 也不能绕过。
    """
    memory_root = get_memory_dir().resolve()
    try:
        relative = path.resolve().relative_to(memory_root)
    except ValueError:
        return False
    parts = relative.parts
    directories = parts[:-1]
    if not 1 <= len(directories) <= 2:
        return False
    return not any(part.casefold() == "facts" for part in directories)


def is_agent_protected_write_path(path: str | Path) -> bool:
    """Source/config/deploy areas that agent file tools must never modify."""
    if is_agent_sensitive_path(path) or is_chart_snapshot_path(path):
        return True
    resolved = Path(path).expanduser().resolve()
    # 常驻层 MEMORY.md 按约定由会话 Agent 用 edit_file 维护（事实层才走记忆工具），
    # 因此它是 memory 目录下唯一的文件放行项；其余记忆资产仍是保护范围。
    if resolved.name == "MEMORY.md" and _is_memory_md_path(resolved):
        return False
    protected_roots = [
        BACKEND_ROOT / "app",
        BACKEND_ROOT / "config",
        BACKEND_ROOT / "alembic",
        PROJECT_ROOT / "deploy",
        PROJECT_ROOT / ".github",
        PROJECT_ROOT / "scripts",
        # 记忆与案例库是会话/案例资产的唯一真相：只能经记忆工具与
        # agent_case_library 写入（带校验、上限与文件锁）。直接改文件会绕过
        # 这些约束，历史上出现过脚本直写案例库、绕过入库校验的情况。
        get_memory_dir(),
    ]
    return any(resolved.is_relative_to(root.resolve()) for root in protected_roots)


def agent_skill_write_roots() -> list[Path]:
    """技能目录：Agent 文件工具可写的技能资产位置。

    技能是项目级共享资产，生效目录可能落在仓库根下的 ``projects/<id>/skills``
    （``backend.skills_dir``），不在 :data:`BACKEND_ROOT` 之内，因此写入授权必须
    单独显式声明——不能靠把写根放宽到整个仓库根，那会顺带打开源码与配置区。
    目录按激活顺序去重返回；不存在的目录跳过，不把空路径算进白名单。
    """
    from app.agent.selection_context import active_skill_dirs

    roots: list[Path] = []
    for directory in active_skill_dirs():
        resolved = Path(directory).expanduser().resolve()
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def agent_skill_write_root(path: str | Path) -> Path | None:
    """返回路径所属的可写技能目录；不在任何技能目录内时返回 None。"""
    resolved = Path(path).expanduser().resolve()
    for root in agent_skill_write_roots():
        if resolved == root or resolved.is_relative_to(root):
            return root
    return None


def agent_content_read_roots() -> list[Path]:
    """Roots any agent file-read surface (read_file/glob/list_directory) may read.

    One canonical boundary for tools that return file *content* or listings to
    the model. Never use it for write authorization (see
    :func:`is_agent_protected_write_path`) or for sandbox input staging (see
    :func:`agent_declared_input_roots`).
    """
    return [PROJECT_ROOT, TEMP_ROOT, get_data_registry()]


def agent_declared_input_roots() -> list[Path]:
    """Extra roots a sandboxed tool may stage as declared inputs.

    ``execute_python``-style ``input_files`` declarations are authorized through
    this boundary **plus** caller-side contextual additions (the current
    session data directory and run-authorized catalog paths). It is tighter
    than :func:`agent_content_read_roots`: temporary directories are excluded
    so cross-process staging files cannot be smuggled into the sandbox.
    """
    return [get_data_registry()]


def is_agent_readable_path(
    path: str | Path,
    *,
    extra_allowed: Iterable[str | Path] = (),
    roots: Iterable[str | Path] | None = None,
) -> bool:
    """Shared read authorization: sensitive-path veto plus root membership.

    Every agent file-read surface must route through this predicate (or
    :func:`is_path_within` on :func:`agent_content_read_roots`) so the policy
    lives in exactly one place.
    """
    resolved = Path(path).expanduser().resolve()
    if is_agent_sensitive_path(resolved):
        return False
    if roots is None:
        roots = agent_content_read_roots()
    if is_path_within(resolved, roots):
        return True
    return is_path_within(resolved, extra_allowed)


def describe_agent_read_policy() -> str:
    """Canonical policy text for tool schemas and self-correction error messages.

    Keep this as the single source of truth; validation errors and tool
    descriptions must render this text instead of hand-written variants so the
    documented policy can never drift from the enforced one.
    """
    return (
        f"可读取范围：本会话数据目录、本次运行已授权的资源文件、"
        f"数据注册表 {format_agent_path(get_data_registry())}/ 下的只读文件"
        f"（含各会话数据目录与场景产物目录）；禁止：.env/密钥等敏感文件与临时目录。"
        f"声明前可用 list_session_resources 或 list_directory 确认路径。"
    )


def format_agent_path(path: str | Path) -> str:
    """Format a filesystem path for Agent output without an ambiguous base.

    Paths inside the repository are returned relative to ``PROJECT_ROOT``. A
    backend path therefore always starts with ``backend/``. Paths outside the
    repository (for example temporary files) remain canonical absolute paths.
    """
    resolved = Path(path).expanduser().resolve()
    try:
        return resolved.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(resolved)


def get_data_registry() -> Path:
    """
    获取 data registry 的绝对路径

    统一规范：backend/backend_data_registry/

    Returns:
        Path: backend_data_registry 目录的绝对路径
    """
    from config.settings import settings

    configured = Path(settings.data_registry_dir).expanduser()
    if not configured.is_absolute():
        configured = BACKEND_ROOT / configured
    return configured.resolve()


def get_datasets_dir() -> Path:
    """获取数据集目录"""
    return get_data_registry() / "datasets"


def get_reports_dir() -> Path:
    """获取报告目录"""
    return get_data_registry() / "reports"


def get_images_dir() -> Path:
    """获取图片缓存目录"""
    return get_data_registry() / "images"


def get_uploads_dir() -> Path:
    """获取上传文件目录"""
    return get_data_registry() / "uploads"


def get_charts_dir() -> Path:
    """获取图表和可下载报告输出目录"""
    return get_data_registry() / "charts"


def get_memory_dir() -> Path:
    """获取记忆目录"""
    return get_data_registry() / "memory"


def get_sessions_dir() -> Path:
    """获取会话目录"""
    return get_data_registry() / "sessions"


def get_social_dir() -> Path:
    """获取社交数据目录"""
    return get_data_registry() / "social"


def get_social_memory_dir() -> Path:
    """获取社交记忆目录"""
    return get_social_dir() / "memory"


def get_python_output_dir() -> Path:
    """获取Python脚本输出目录"""
    return get_data_registry() / "python_output_files"


def get_chart_images_dir() -> Path:
    """获取图表图片输出目录"""
    return get_data_registry() / "chart_images"


# 验证路径存在
def ensure_directories():
    """确保所有必要的目录存在"""
    directories = [
        get_data_registry(),
        get_datasets_dir(),
        get_reports_dir(),
        get_images_dir(),
        get_uploads_dir(),
        get_charts_dir(),
        get_memory_dir(),
        get_sessions_dir(),
        get_social_dir(),
        get_social_memory_dir(),
        get_python_output_dir(),
        get_chart_images_dir(),
    ]

    for directory in directories:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning("directory_creation_failed", path=str(directory), error=str(e))


# 启动时验证
ensure_directories()

# 日志记录
logger.info(
    "path_config_initialized",
    data_registry=str(get_data_registry()),
    backend_root=str(BACKEND_ROOT)
)
