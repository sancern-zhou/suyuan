"""Tests for the tool-argument coercion boundary."""
from app.utils.argument_coercion import coerce_bool_flag, coerce_json_object


def test_bool_flag_default_when_missing():
    assert coerce_bool_flag(None, default=True) is True
    assert coerce_bool_flag(None, default=False) is False


def test_bool_flag_real_booleans_pass_through():
    assert coerce_bool_flag(True, default=False) is True
    assert coerce_bool_flag(False, default=True) is False
    assert coerce_bool_flag(1, default=False) is True
    assert coerce_bool_flag(0, default=True) is False


def test_bool_flag_strings_read_by_meaning_not_truthiness():
    """bool("false") 是 True：字符串必须按字面读（历史轨迹实测的误判源）。"""
    assert coerce_bool_flag("false", default=True) is False
    assert coerce_bool_flag("False", default=True) is False
    assert coerce_bool_flag(" false ", default=True) is False
    assert coerce_bool_flag("true", default=False) is True
    assert coerce_bool_flag("0", default=True) is False
    assert coerce_bool_flag("1", default=False) is True


def test_json_object_accepts_mapping_and_json_text():
    mapping = {"workflow_id": "wf", "nodes": []}
    assert coerce_json_object(mapping) is mapping
    assert coerce_json_object('{"workflow_id": "wf"}') == {"workflow_id": "wf"}


def test_json_object_rejects_non_object_payloads():
    assert coerce_json_object('["nodes"]') is None
    assert coerce_json_object('"plain"') is None
    assert coerce_json_object('{broken') is None
    assert coerce_json_object(123) is None
    assert coerce_json_object(None) is None
