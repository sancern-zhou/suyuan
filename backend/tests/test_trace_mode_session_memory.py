"""SessionMemory 会话路径与文件加载契约回归。

历史背景：溯源模式曾依赖 SessionMemory.data_registry 属性；会话数据统一为
文件资源后（8a530f5b / 7ede05a2）该属性被移除，取数一律走
ExecutionContext / DataContextManager。load_data_from_file 仍按会话文件路径读取。
"""

from app.agent.memory.session_memory import SessionMemory


def test_session_memory_does_not_bind_legacy_data_registry():
    sm = SessionMemory("test_session")

    assert not hasattr(sm, "data_registry")


def test_session_memory_load_data_from_file_with_none():
    sm = SessionMemory("test_session")

    result = sm.load_data_from_file(None)
    assert result is None, "None 参数应该返回 None"


def test_session_memory_initialization_keeps_session_paths():
    sm = SessionMemory("test_session")

    assert sm.session_id == "test_session"
    assert sm.session_dir.exists()
    assert sm.data_dir.exists()


if __name__ == "__main__":
    # 快速验证
    print("测试 SessionMemory 初始化...")
