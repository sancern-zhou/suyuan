"""守门：标准库 logger 禁止按 structlog 风格传关键字参数。

structlog 与标准库 logging 在本项目并存：structlog 支持
logger.info("event", key=value)；标准库 Logger 只认
exc_info / stack_info / stacklevel / extra，其余关键字参数在 Logger._log()
抛 TypeError。这类写法多出现在 except 分支的告警里，一旦触发就用 TypeError
顶掉真实异常——报错被掩盖、本应容错的分支变成致命失败（生产实例：
2026-12-07 组分站周审核，sup 表单"源库缺表则跳过"分支的
logger.warning(table=..., error=...) 让 83 张表的循环在第 17 张整批中止，
模型只看到 Logger._log() 报错，换参盲试 9 轮）。

规则：logging.getLogger(...) 绑定的名字（含内联调用）只允许标准库关键字
参数；需要带上下文时用 extra={...}。经自定义封装函数取得的 logger 无法
静态判定类型，不在扫描范围；语法错误文件在运行时同样无法导入，跳过。
"""

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2] / "app"

_LOG_METHODS = {"debug", "info", "warning", "warn", "error",
                "exception", "critical", "fatal", "log"}
_STDLIB_KWARGS = {"exc_info", "stack_info", "stacklevel", "extra"}


def _is_logging_getlogger(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "getLogger"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "logging")


def _stdlib_logger_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        if _is_logging_getlogger(node.value):
            names.update(ast.unparse(target) for target in targets)
    return names


def _misused_calls(tree: ast.AST) -> list[tuple[int, str]]:
    names = _stdlib_logger_names(tree)
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in _LOG_METHODS:
            continue
        receiver = node.func.value
        is_stdlib = _is_logging_getlogger(receiver) or (
            isinstance(receiver, (ast.Name, ast.Attribute))
            and ast.unparse(receiver) in names
        )
        if not is_stdlib:
            continue
        bad = sorted({kw.arg for kw in node.keywords
                      if kw.arg and kw.arg not in _STDLIB_KWARGS})
        if bad:
            violations.append((node.lineno, ", ".join(bad)))
    return violations


def test_stdlib_loggers_reject_structlog_style_kwargs():
    violations: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(APP_ROOT.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except SyntaxError:
            continue
        found = _misused_calls(tree)
        if found:
            violations[path.relative_to(APP_ROOT).as_posix()] = found
    assert not violations, (
        "标准库 logger 只接受 exc_info/stack_info/stacklevel/extra；带上下文"
        "字段请用 extra={...}（structlog 风格关键字会抛 TypeError，并顶掉 "
        "except 分支里的真实异常）：\n"
        + "\n".join(f"  {name}:{line} kwargs={kwargs}"
                    for name, found in violations.items()
                    for line, kwargs in found)
    )
