import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
SSE_ROUTES = {
    Path("api/agent.py"),
    Path("api/knowledge_qa.py"),
    Path("api/report_generation.py"),
    Path("api/expert_deliberation.py"),
    # App 端会话流（/api/social/app/chat/stream、/chat/runs/{id}/events）
    Path("api/social_app_routes.py"),
}


def _raw_sse_streaming_response_lines(path: Path) -> list[int]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function_name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if function_name != "StreamingResponse":
            continue
        for keyword in node.keywords:
            if (
                keyword.arg == "media_type"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == "text/event-stream"
            ):
                lines.append(node.lineno)
    return lines


def test_application_has_no_raw_sse_streaming_responses():
    violations = {
        str(path.relative_to(APP_ROOT)): lines
        for path in APP_ROOT.rglob("*.py")
        if "deprecated" not in path.relative_to(APP_ROOT).parts
        if (lines := _raw_sse_streaming_response_lines(path))
    }

    assert violations == {}


def test_every_current_sse_route_uses_the_system_factory():
    for relative_path in SSE_ROUTES:
        source = (APP_ROOT / relative_path).read_text(encoding="utf-8")
        # 统一入口两种等价形态：直接调用工厂，或转发到已走工厂的 agent 流
        assert (
            "from app.core.sse import create_sse_response" in source
            or "from app.api.agent import AgentAnalyzeRequest, analyze_stream" in source
        ), relative_path
        assert "create_sse_response(" in source or "analyze_stream(" in source, relative_path
