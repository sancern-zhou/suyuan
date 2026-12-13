"""social 目录测试的共享隔离设置。"""

import pytest


@pytest.fixture(autouse=True)
def _reset_sse_app_status():
    """sse_starlette 的 AppStatus.should_exit_event 是模块级全局事件。

    任一用例创建过 SSE 响应后，该 Event 会绑定到当时的 asyncio 事件循环；
    后续用例在新的循环里复用会抛 "bound to a different event loop"，表现为
    与执行顺序相关的偶发失败。每个用例前后重置。
    """
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None
