"""查询类工具失败原因的分类：只依据异常类别，不透出消息文本。"""

from __future__ import annotations

# DB-API 2.0 规定的异常类名；pyodbc、asyncpg 经 SQLAlchemy 等驱动都遵守。
_CONNECTION_ERRORS = {"InterfaceError", "OperationalError", "ConnectionError"}
_REJECTED_ERRORS = {
    "ProgrammingError",
    "DataError",
    "IntegrityError",
    "InternalError",
    "NotSupportedError",
    "DatabaseError",
}
_TIMEOUT_SQLSTATES = {"HYT00", "S1T00"}


def describe_query_failure(exc: BaseException) -> str:
    """把查询异常归成模型可见的原因类别。

    原始异常消息可能带连接串、账号、SQL 文本或堆栈，只写日志，不进结果。
    类别由异常类型和标准 SQLSTATE 确定；说不清原因时只报告内部错误，不做猜测。
    """
    names = {cls.__name__ for cls in type(exc).__mro__}
    sqlstate = str(exc.args[0]) if exc.args else ""
    if isinstance(exc, TimeoutError) or "TimeoutError" in names or sqlstate in _TIMEOUT_SQLSTATES:
        return "查询超时"
    if isinstance(exc, ConnectionError) or names & _CONNECTION_ERRORS:
        return "连接数据源失败或连接中断"
    if names & _REJECTED_ERRORS:
        return "数据库拒绝了这条语句"
    return "处理查询时发生内部错误"
