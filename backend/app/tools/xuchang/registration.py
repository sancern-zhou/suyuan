"""许昌项目专属工具注册入口。

共享层 ``create_global_tool_registry`` 只按项目名动态导入本模块；工具实现与注册
都留在项目路径下，其他项目分支不导入，避免许昌业务进入共享层。
"""

from __future__ import annotations

import structlog

from app.project_config.models import ProjectContext
from app.tools.base.registry import ToolRegistry

logger = structlog.get_logger()


def register_project_tools(registry: ToolRegistry, context: ProjectContext) -> None:
    from app.tools.xuchang.bigdata_sql_query.tool import ExecuteBigDataSQLQueryTool

    registry.register(ExecuteBigDataSQLQueryTool(), priority=47)
    logger.info("tool_loaded", tool="execute_bigdata_sql_query")
