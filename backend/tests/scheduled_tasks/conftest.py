"""定时任务测试的公共隔离：任务收尾的历史学习不得真实访问大模型。

任务执行完会走历史学习的整合调用（history_learning._consolidation_call /
_daily_memory_consolidation_call）。单测环境没有可用的 provider 凭据，放任它
会真实访问外部接口：每个用例都要等 failover 链逐个超时/401（三个文件合计
十几分钟），失败结果还会写进 llm_failover 的模块级冷却表，污染同进程后续
用例（如 test_llm_service_api_modes 的模型断言）。这里统一返回"整合不可用"
（与真实调用失败走同一条降级路径）；需要验证整合逻辑本身的用例自行
monkeypatch 覆盖。
"""

from unittest.mock import AsyncMock

import pytest

from app.scheduled_tasks import history_learning


@pytest.fixture(autouse=True)
def _stub_history_learning_llm(monkeypatch):
    monkeypatch.setattr(
        history_learning,
        "_consolidation_call",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        history_learning,
        "_daily_memory_consolidation_call",
        AsyncMock(return_value=""),
    )
