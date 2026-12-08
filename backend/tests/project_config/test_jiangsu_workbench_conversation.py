"""工作台对话浮窗的项目侧契约：取数工具声明与注册、模式提示词里的工作项路由。"""

from pathlib import Path

from app.project_config.loader import load_project_context
from app.tools import create_global_tool_registry

REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPT = REPO_ROOT / "projects" / "jiangsu-ops" / "prompts" / "station_fault_diagnosis.md"


def test_event_judgment_tool_is_declared_and_registered():
    context = load_project_context("jiangsu-ops", repo_root=REPO_ROOT)

    assert "jiangsu_fetch_event_judgment" in context.manifest.backend.tools
    # 工作台浮窗声明的智能体模式必须能调到它
    assert "jiangsu_fetch_event_judgment" in context.manifest.backend.agent_mode_tools["station_fault_diagnosis"]
    assert "jiangsu_fetch_event_judgment" in create_global_tool_registry(context=context).list_tools()


def test_prompt_routes_workbench_followups_to_event_judgment_tool():
    prompt = PROMPT.read_text(encoding="utf-8")

    assert "<work_item>" in prompt
    assert "jiangsu_fetch_event_judgment" in prompt
    # 只加条件分支，不动后台研判与普通诊断的路由
    assert "不套用输出结构" in prompt
    assert "江苏智能事件 AI 研判只调用 `submit_task_review`" in prompt