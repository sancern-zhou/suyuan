"""助手提示词契约：面向环境监测分析和运维管理的智能体，不保留人格与个人事管理。"""

from app.agent.prompts.assistant_role_contract import ASSISTANT_MEDIA_CONTRACT, ASSISTANT_ROLE_CONTRACT
from app.agent.prompts.prompt_builder import build_react_system_prompt

# 旧"个人助理"定位的措辞与工具名，任何一条重现都意味着人格或个人事管理被带回了提示词。
PERSONAL_ASSISTANT_MARKERS = (
    "助理灵魂",
    "用户助理",
    "像朋友一样",
    "陪伴与做事方式",
    "我如何使用记忆",
    "个人档案",
    "使用教练",
    "持续事项",
    "manage_assistant_memory",
    "manage_assistant_schedule",
    "manage_assistant_tasks",
    "manage_assistant_coaching",
    "send_notification",
    "soul.md",
    "USER.md",
    "HEARTBEAT.md",
    "MEMORY.md",
)


def test_assistant_prompt_states_the_professional_positioning():
    prompt = build_react_system_prompt("assistant")

    assert "面向环境监测分析和运维管理的智能体" in prompt
    assert "按顺序判断执行方式" in prompt
    for marker in PERSONAL_ASSISTANT_MARKERS:
        assert marker not in prompt, marker


def test_assistant_prompt_ignores_personal_context_inputs():
    """调用方即使传入个人记忆、档案与人设偏好，也不进入助手提示词。"""
    prompt = build_react_system_prompt(
        "assistant",
        memory_context="个人记忆标记",
        memory_file_path="/private/MEMORY.md",
        user_context="用户档案标记",
        user_preferences={"assistant_name": "苏小环", "assistant_personality": "活泼"},
    )

    for marker in ("个人记忆标记", "用户档案标记", "苏小环", "活泼", "MEMORY.md"):
        assert marker not in prompt, marker


def test_assistant_contracts_survive_project_prompt_override(monkeypatch):
    from app.agent.prompts import prompt_builder

    monkeypatch.setattr(prompt_builder, "load_project_mode_prompt", lambda mode: "项目自定义助手提示词")

    prompt = build_react_system_prompt("assistant")

    assert "项目自定义助手提示词" in prompt
    assert ASSISTANT_ROLE_CONTRACT in prompt and ASSISTANT_MEDIA_CONTRACT in prompt


def test_media_contract_keeps_delivery_rules_without_the_notification_tool():
    for rule in ("[[chart:已发布文件路径]]", "publish_session_file", "<client_channel>"):
        assert rule in ASSISTANT_MEDIA_CONTRACT

    assert "send_notification" not in ASSISTANT_MEDIA_CONTRACT
    assert "助手只转交已有图表，不生成专业图表" not in ASSISTANT_MEDIA_CONTRACT
