"""广东取数工具共用的结果状态小工具：错误文本脱敏与目录候选。"""
from app.tools.guangdong.query_result_status import close_candidates, sanitize_error_text


def test_sanitize_error_text_strips_connection_info_and_credentials():
    text = (
        "connection to server at \"10.10.10.137\", port 5432 failed: "
        "FATAL: password authentication failed for user \"ops_ro\"; "
        "Server=SY-SUNCERE-DB01;Database=gd_mart;User ID=sa;PWD=Suncere#2026; "
        "see https://ops.example.internal:8443/docs?token=abc123"
    )

    cleaned = sanitize_error_text(text)

    for leaked in (
        "10.10.10.137", "5432", "SY-SUNCERE-DB01", "Suncere#2026", "abc123",
        "ops.example.internal", "8443",
    ):
        assert leaked not in cleaned
    assert "password authentication failed" in cleaned
    assert "\n" not in cleaned


def test_sanitize_error_text_masks_secret_values_but_keeps_keys():
    assert sanitize_error_text("X-API-Key: k12345 token=t678") == "X-API-Key: *** token=***"
    # 空格分隔的令牌形态与 Bearer 前缀同样打码
    assert sanitize_error_text("401 token abc123 expired") == "401 token *** expired"
    assert sanitize_error_text("Bearer eyJhbGciOiJIUzI1NiJ9.e30.sig") == "Bearer ***"


def test_sanitize_error_text_keeps_business_error_text_untouched():
    text = "SQL执行失败: [42S22] Invalid object name 'dbo.RF_Table'. (208)"

    assert sanitize_error_text(text) == text


def test_sanitize_error_text_truncates_long_text():
    assert sanitize_error_text("x" * 500, limit=50) == "x" * 49 + "…"


def test_sanitize_error_text_handles_empty_input():
    assert sanitize_error_text("http://10.0.0.1:8000/x") == "（错误详情仅含连接信息，已略去）"
    assert sanitize_error_text(None) == ""
    assert sanitize_error_text("   ") == ""


def test_close_candidates_ranks_same_first_character_first():
    # 两字的中文地名错一个字时相似度只有 0.5，首字相同的排在前面
    assert close_candidates("甲站", ["乙站", "甲山"]) == ["甲山", "乙站"]
    assert close_candidates("广洲", ["深圳", "惠州", "广州", "梅州", "佛山市"]) == ["广州"]
    assert close_candidates("广州市", ["深圳", "惠州", "广州", "梅州", "佛山市"]) == ["广州"]
    assert close_candidates("不存在", ["深圳", "广州"]) == []
    assert close_candidates("", ["深圳", "广州"]) == []


def test_close_candidates_limits_and_deduplicates():
    assert close_candidates("天湖", ["天湖站", "天湖站", "天湖子站"], limit=1) == ["天湖站"]


def test_sanitize_error_text_keeps_the_cause_around_connection_details():
    text = (
        "HTTPSConnectionPool(host='openapi.suncere.cn', port=443): Max retries exceeded with url: /v1/data "
        "(Caused by ConnectTimeoutError(<urllib3.connection.HTTPSConnection object at 0x165>, "
        "'Connection timed out. (connect timeout=30)'))"
    )

    cleaned = sanitize_error_text(text)

    assert "openapi.suncere.cn" not in cleaned
    assert "Max retries exceeded" in cleaned
    assert "Connection timed out. (connect timeout=30)" in cleaned


def test_sanitize_error_text_drops_login_names_and_request_url_tail():
    assert sanitize_error_text('FATAL: password authentication failed for user "ops_ro"') == (
        "FATAL: password authentication failed"
    )
    assert sanitize_error_text("401 Client Error: Unauthorized for url: http://10.0.0.1:8000/x") == (
        "401 Client Error: Unauthorized"
    )
    assert sanitize_error_text("API 请求超时: http://10.10.10.137:18405/api/hour") == "API 请求超时"
