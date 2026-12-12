"""从仓库 projects 目录加载当前项目随代码发布的扩展，不修改进程搜索路径。"""

from importlib import import_module

from app.project_config.loader import repository_root
from app.project_config.models import validate_identifier

_PROJECTS = repository_root() / "projects"
__path__ = [str(_PROJECTS)]


def load_extension(project: str, package: str):
    """仅从项目内的 Python 包加载扩展。缺包表示未提供扩展，导入错误向上传递。"""
    validate_identifier(project)
    validate_identifier(package)
    if not (_PROJECTS / project / "backend" / package / "__init__.py").is_file():
        return None
    return import_module(f"{__name__}.{project}.backend.{package}")


def project_fetchers(project: str, *, explicit: bool) -> dict:
    """仅加载指定项目的 backend/fetchers 包。包内导入错误直接上报。"""
    package = load_extension(project, "fetchers")
    if package is None:
        return {}
    # 旧部署未声明 fetchers 时，全量调度只覆盖明确允许默认启用的项目包。
    if not explicit and not getattr(package, "REGISTER_BY_DEFAULT", False):
        return {}
    return package.FETCHERS
