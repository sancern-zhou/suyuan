"""乡镇云平台（TownCloudClient）登录治理回归测试。

背景（2026-11-27）：平台提前吊销 token 后，业务接口返回 HTTP 200 +
{"code": 500, "msg": "Login status expired"}，客户端只认 401，5 个抓取器
拿失效 token 空转 5 小时不重登；本地到期后重登又被平台以"用户不存在/
密码错误"拒绝，仍每轮重试 8 次，多抓取器轮番失败登录。

修复面：
- token 失效判定覆盖平台的 code 500 "Login status expired" 形态；
- 非验证码原因被拒不重试，登记跨实例/跨进程登录退避（Redis，挂了降级进程内）；
- 退避窗口内全部实例直接跳过；登录成功清除退避与计数。
"""

import base64
import json
import time
from datetime import datetime

import pytest
import requests
from Crypto.PublicKey import RSA

import app.integrations.xuchang.town_cloud_client as town_mod
from app.integrations.xuchang.town_cloud_client import (
    LOGIN_BACKOFF_BASE_SECONDS,
    LOGIN_BACKOFF_MAX_SECONDS,
    LOGIN_BACKOFF_STEP_SECONDS,
    TownCloudClient,
    TownCloudLoginError,
    captcha_failure,
    login_backoff_seconds,
    token_rejected,
)

BACKOFF_KEY = "suyuan:fetcher:town_cloud_login_backoff"
BACKOFF_COUNT_KEY = "suyuan:fetcher:town_cloud_login_backoff_count"

LOGIN_OK = {"code": 200, "data": {"access_token": "tok", "expires_in": 43200}}
LOGIN_BAD_PASSWORD = {"code": 500, "msg": "用户不存在/密码错误"}
LOGIN_BAD_CAPTCHA = {"code": 500, "msg": "验证码错误"}
EXPIRED = {"code": 500, "msg": "Login status expired"}
OK_ROWS = {"code": 200, "rows": [{"a": 1}], "total": 1}

_PUBLIC_KEY_DER = RSA.generate(1024).publickey().export_key(format="DER")


class StubRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return False
        self.store[key] = str(value)
        return True

    def incr(self, key):
        value = int(self.store.get(key, "0")) + 1
        self.store[key] = str(value)
        return value

    def expire(self, key, ttl):
        return True

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)


class BrokenRedis:
    def get(self, key):
        raise ConnectionError("down")

    def set(self, *args, **kwargs):
        raise ConnectionError("down")

    def incr(self, key):
        raise ConnectionError("down")

    def expire(self, *args):
        raise ConnectionError("down")

    def delete(self, *args):
        raise ConnectionError("down")


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeCloud:
    """按 URL 分发的 requests 替身：auth/key、code、auth/login 与业务接口。"""

    def __init__(self, login_results, data_results=()):
        self.login_results = list(login_results)
        self.data_results = list(data_results)
        self.login_calls = 0
        self.code_calls = 0
        self.data_calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        if url.endswith("/prod-api/auth/key"):
            data = base64.b64encode(_PUBLIC_KEY_DER).decode()
            return FakeResponse({"code": 200, "data": data})
        if url.endswith("/prod-api/code"):
            self.code_calls += 1
            return FakeResponse(
                {"uuid": "captcha-1", "img": base64.b64encode(b"jpg").decode()}
            )
        self.data_calls += 1
        status, payload = self.data_results.pop(0)
        return FakeResponse(payload, status_code=status)

    def post(self, url, **kwargs):
        self.login_calls += 1
        return FakeResponse(self.login_results.pop(0))


def make_client(cloud, redis_client, login_retries=3):
    client = TownCloudClient(
        base_url="http://town.test",
        username="u",
        password="p",
        timeout=5,
        login_retries=login_retries,
        redis_client=redis_client,
    )
    client._read_captcha_with_vision = lambda data: "6"
    return client


def expire_backoff(redis):
    redis.store.pop(BACKOFF_KEY, None)
    TownCloudClient._process_backoff["until"] = 0.0


@pytest.fixture(autouse=True)
def reset_process_backoff():
    TownCloudClient._process_backoff = {"until": 0.0, "count": 0, "reason": ""}
    yield
    TownCloudClient._process_backoff = {"until": 0.0, "count": 0, "reason": ""}


@pytest.fixture
def install(monkeypatch):
    def _install(cloud):
        monkeypatch.setattr(town_mod, "requests", cloud)

    return _install


def test_token_rejected_covers_platform_expired_shape():
    assert token_rejected({"code": 500, "msg": "Login status expired"})
    assert token_rejected({"code": 500, "msg": "not login"})
    assert token_rejected({"code": 401})
    assert token_rejected({"code": "401"})


def test_token_rejected_ignores_unrelated_errors():
    assert not token_rejected({"code": 500, "msg": "内部服务器错误"})
    assert not token_rejected({"code": 200, "rows": []})
    assert not token_rejected(None)
    assert not token_rejected([])


def test_only_captcha_failures_are_retryable():
    assert captcha_failure("验证码错误")
    assert captcha_failure("验证码已失效")
    assert not captcha_failure("用户不存在/密码错误")
    assert not captcha_failure("登录信息解密失败")


def test_login_backoff_grows_then_caps():
    assert login_backoff_seconds(0) == LOGIN_BACKOFF_BASE_SECONDS
    assert login_backoff_seconds(1) == LOGIN_BACKOFF_BASE_SECONDS
    assert login_backoff_seconds(2) == LOGIN_BACKOFF_BASE_SECONDS + LOGIN_BACKOFF_STEP_SECONDS
    assert login_backoff_seconds(50) == LOGIN_BACKOFF_MAX_SECONDS


def test_expired_token_triggers_relogin_and_retry(install):
    cloud = FakeCloud([LOGIN_OK], [(200, EXPIRED), (200, OK_ROWS)])
    install(cloud)
    client = make_client(cloud, StubRedis())
    client._token, client._token_expires_at = "stale", time.time() + 3600

    rows = client.fetch_air_data(datetime(2026, 11, 27, 16, 0), datetime(2026, 11, 27, 17, 0))

    assert rows == [{"a": 1}]
    assert cloud.login_calls == 1
    assert cloud.data_calls == 2
    assert client._token == "tok"


def test_unrelated_500_is_returned_without_relogin(install):
    cloud = FakeCloud([LOGIN_OK], [(200, {"code": 500, "msg": "内部服务器错误"}), (200, OK_ROWS)])
    install(cloud)
    client = make_client(cloud, StubRedis())
    client._token, client._token_expires_at = "stale", time.time() + 3600

    with pytest.raises(RuntimeError, match="内部服务器错误"):
        client.fetch_air_data(datetime(2026, 11, 27, 16, 0), datetime(2026, 11, 27, 17, 0))

    assert cloud.login_calls == 0
    assert cloud.data_calls == 1


def test_http_401_still_triggers_relogin(install):
    cloud = FakeCloud([LOGIN_OK], [(401, {}), (200, OK_ROWS)])
    install(cloud)
    client = make_client(cloud, StubRedis())
    client._token, client._token_expires_at = "stale", time.time() + 3600

    assert client.fetch_station_directory("4") == [{"a": 1}]
    assert cloud.login_calls == 1
    assert cloud.data_calls == 2


def test_repeated_401_after_relogin_still_raises_http_error(install):
    cloud = FakeCloud([LOGIN_OK], [(401, {}), (401, {})])
    install(cloud)
    client = make_client(cloud, StubRedis())
    client._token, client._token_expires_at = "stale", time.time() + 3600

    with pytest.raises(requests.HTTPError):
        client.fetch_station_directory("4")


def test_rejected_credentials_stop_after_single_attempt(install):
    cloud = FakeCloud([LOGIN_BAD_PASSWORD, LOGIN_OK, LOGIN_OK])
    install(cloud)
    client = make_client(cloud, StubRedis(), login_retries=8)

    with pytest.raises(TownCloudLoginError, match="用户不存在/密码错误") as exc:
        client.login()

    assert "不重试" in str(exc.value)
    assert cloud.login_calls == 1
    assert cloud.code_calls == 1


def test_rejection_registers_backoff_shared_across_instances(install):
    redis = StubRedis()
    cloud = FakeCloud([LOGIN_BAD_PASSWORD])
    install(cloud)
    first = make_client(cloud, redis)
    with pytest.raises(TownCloudLoginError, match="被拒绝"):
        first.login()

    second = make_client(cloud, redis)
    with pytest.raises(TownCloudLoginError, match="退避中") as exc:
        second.login()

    assert "用户不存在/密码错误" in str(exc.value)
    assert cloud.login_calls == 1
    assert cloud.code_calls == 1
    stored = json.loads(redis.store[BACKOFF_KEY])
    assert stored["until"] == pytest.approx(time.time() + LOGIN_BACKOFF_BASE_SECONDS, abs=5)


def test_backoff_grows_across_rejections_and_caps(install):
    redis = StubRedis()
    cloud = FakeCloud([LOGIN_BAD_PASSWORD] * 8)
    install(cloud)
    client = make_client(cloud, redis)

    waits = []
    for _ in range(8):
        expire_backoff(redis)
        with pytest.raises(TownCloudLoginError, match="被拒绝"):
            client.login()
        stored = json.loads(redis.store[BACKOFF_KEY])
        waits.append(stored["until"] - time.time())

    assert waits[0] == pytest.approx(300, abs=5)
    assert waits[1] == pytest.approx(600, abs=5)
    assert waits[-1] == pytest.approx(LOGIN_BACKOFF_MAX_SECONDS, abs=5)
    assert cloud.login_calls == 8
    assert not cloud.login_results


def test_backoff_count_expiry_resets_to_base(install):
    redis = StubRedis()
    cloud = FakeCloud([LOGIN_BAD_PASSWORD] * 3)
    install(cloud)
    client = make_client(cloud, redis)
    for _ in range(2):
        expire_backoff(redis)
        with pytest.raises(TownCloudLoginError, match="被拒绝"):
            client.login()
    redis.store.pop(BACKOFF_COUNT_KEY, None)
    TownCloudClient._process_backoff["count"] = 0
    expire_backoff(redis)

    with pytest.raises(TownCloudLoginError, match="被拒绝"):
        client.login()

    stored = json.loads(redis.store[BACKOFF_KEY])
    assert stored["until"] - time.time() == pytest.approx(300, abs=5)


def test_login_success_clears_backoff(install):
    redis = StubRedis()
    cloud = FakeCloud([LOGIN_BAD_PASSWORD, LOGIN_OK])
    install(cloud)
    client = make_client(cloud, redis)
    with pytest.raises(TownCloudLoginError, match="被拒绝"):
        client.login()
    expire_backoff(redis)

    assert client.login() == "tok"

    assert BACKOFF_KEY not in redis.store
    assert BACKOFF_COUNT_KEY not in redis.store
    assert TownCloudClient._process_backoff["count"] == 0
    assert TownCloudClient._process_backoff["reason"] == ""


def test_captcha_errors_still_retry_with_fresh_captcha(install):
    redis = StubRedis()
    cloud = FakeCloud([LOGIN_BAD_CAPTCHA, LOGIN_BAD_CAPTCHA, LOGIN_OK])
    install(cloud)
    client = make_client(cloud, redis, login_retries=3)

    assert client.login() == "tok"

    assert cloud.login_calls == 3
    assert cloud.code_calls == 3
    assert BACKOFF_KEY not in redis.store


def test_expired_token_surfaces_rejection_reason(install):
    cloud = FakeCloud([LOGIN_BAD_PASSWORD], [(200, EXPIRED)])
    install(cloud)
    client = make_client(cloud, StubRedis())
    client._token, client._token_expires_at = "stale", time.time() + 3600

    with pytest.raises(TownCloudLoginError, match="用户不存在/密码错误"):
        client.fetch_station_directory("4")


def test_redis_down_falls_back_to_process_shared_backoff(install):
    cloud = FakeCloud([LOGIN_BAD_PASSWORD])
    install(cloud)
    first = make_client(cloud, BrokenRedis())
    with pytest.raises(TownCloudLoginError, match="被拒绝"):
        first.login()

    second = make_client(cloud, BrokenRedis())
    with pytest.raises(TownCloudLoginError, match="退避中"):
        second.login()

    assert cloud.login_calls == 1
