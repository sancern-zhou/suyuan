"""运行时公告行的类型登记与存量回读归一化。

技能目录公告（skill_catalog）自 2026-12-04 起写进转写，但类型直到
2026-12-14 才登记进 VALID_MSG_TYPES：此前落库时被判为未知类型兜底成
final，恢复会话后整份技能清单作为"AI 回复"上屏，并连带把该轮的思考与
工具过程挂到这条假回复下面。这里把两条防线都钉住。
"""

from app.agent.skills.listing import CATALOG_HEADING
from app.db.session_repository import SessionRepository, TYPE_TO_ROLE, VALID_MSG_TYPES


class _ContextRow:
    id = 11
    role = "assistant"
    msg_type = "final"
    timestamp = None
    sequence_number = 3
    data = None
    msg_metadata = None

    def __init__(self, content):
        self.content = content


class _LightRow(_ContextRow):
    def __init__(self, content, *, msg_type="final", preview=None):
        super().__init__(content)
        self.msg_type = msg_type
        self.display_content = content
        self.content_preview = preview if preview is not None else content[:2000]
        self.human_feedback = None


def _catalog_content():
    return f"{CATALOG_HEADING}\n\n- alpha：做甲类任务\n- beta：做乙类任务"


def test_skill_catalog_is_a_registered_message_type():
    assert "skill_catalog" in VALID_MSG_TYPES
    # 公告是模型可见的运行时消息，角色必须与 todo_reminder 一致（user），
    # 否则恢复后会被当成助手发言再次回灌。
    assert TYPE_TO_ROLE["skill_catalog"] == "user"


def test_legacy_catalog_row_stored_as_final_reads_back_as_announcement():
    """存量行（DB 里仍是 final）回读时按正文改回公告语义。"""
    message = SessionRepository._message_row_to_context_dict(
        _ContextRow(_catalog_content())
    )

    assert message["type"] == "skill_catalog"
    assert message["role"] == "user"


def test_legacy_catalog_row_reads_back_in_lightweight_restore():
    message = SessionRepository()._message_row_to_light_dict(_LightRow(_catalog_content()))

    assert message["type"] == "skill_catalog"
    assert message["role"] == "user"
    # 轻量行也必须给全量正文：截断会让按行重算的目录指纹失效，下一轮重发整份清单。
    assert message["content"] == _catalog_content()


def test_real_final_answer_is_not_reclassified():
    answer = "已取回昨天全省站点 PM2.5 日均数据。\n\n## 结论\n\n- 全省整体优良。"
    message = SessionRepository._message_row_to_context_dict(_ContextRow(answer))

    assert message["type"] == "final"
    assert message["role"] == "assistant"


def test_answer_merely_mentioning_the_heading_is_not_reclassified():
    """正文只是引用该标题（不在行首）时保持 final。"""
    answer = "用户问的是这句话的意思：" + CATALOG_HEADING
    message = SessionRepository._message_row_to_context_dict(_ContextRow(answer))

    assert message["type"] == "final"
