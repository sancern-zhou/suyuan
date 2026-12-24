import json

import pytest

from app.services.ops_audit.rules.rf_required_rules import check_rf_required_fields


@pytest.mark.parametrize("users,patrol,expected", [
    ("李四、张三", "张三，李四", False),
    ("张三;张三", "张三", False),
    ("张三", "李四", True),
    ("李四、张三", "张三", True),
    ("张三", "张三/李四", True),
    ("123456", "张三", False),
    ("张三、123", "张三", False),
    (None, "张三", False),
])
@pytest.mark.parametrize("key", ["USERS", "Users"])
def test_weekly_people(key, users, patrol, expected):
    issues = []
    check_rf_required_fields(
        {"DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": "Week"},
        [("RF_W_INSPECTIONSUMMARY", {key: users, "PATROLMAN": patrol, "CAR": "步行"})],
        issues,
    )
    hits = [i for i in issues if i.rule_id == "RF_WEEKLY_PATROL_PERSON_MISMATCH"]
    assert len(hits) == int(expected)
    if expected:
        evidence = json.loads(hits[0].evidence)
        assert evidence["only_in_users"] or evidence["only_in_patrolman"]
