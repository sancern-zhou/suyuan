"""从仓库 projects 目录加载当前项目随代码发布的扩展，不修改进程搜索路径。"""

from importlib import import_module

from app.project_config.loader import repository_root
from app.project_config.models import validate_identifier

_PROJECTS = repository_root() / "projects"
__path__ = [str(_PROJECTS)]


def project_fetchers(project: str, *, explicit: bool) -> dict:
    """仅加载指定项目的 backend/fetchers 包。包内导入错误直接上报。"""
    validate_identifier(project)
    if not (_PROJECTS / project / "backend" / "fetchers" / "__init__.py").is_file():
        return {}
    package = import_module(f"{__name__}.{project}.backend.fetchers")
    # 旧部署未声明 fetchers 时，全量调度只覆盖明确允许默认启用的项目包。
    if not explicit and not getattr(package, "REGISTER_BY_DEFAULT", False):
        return {}
    return package.FETCHERS
