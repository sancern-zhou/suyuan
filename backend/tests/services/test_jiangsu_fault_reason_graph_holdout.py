"""留出集划分（阶段 A-5）：唯一性校验、事件级来源隔离、完整内容版本冻结、专家定层与过采样。"""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.services.jiangsu_fault_reason_graph import (
    PLANNED,
    Candidate,
    HoldoutError,
    ValidationTarget,
    excluded_source_ids,
    split,
)
from app.services.jiangsu_fault_reason_graph.holdout import content_digest


def _c(target: ValidationTarget, n: int, *, prefix: str, event_per: int = 1, **flags) -> tuple[Candidate, ...]:
    """n 行，每 ``event_per`` 行共享一个事件与一张工单。"""
    return tuple(
        Candidate(
            row_id=f"{prefix}-r{i}", order_id=f"{prefix}-o{i // event_per}", event_id=f"{prefix}-e{i // event_per}",
            target=target, **flags,
        )
        for i in range(n)
    )


# ---------- 唯一性与一致性（评审第 4 条） ----------

def test_duplicate_row_id_is_rejected():
    rows = _c(ValidationTarget.PM_SAMPLING, 3, prefix="a")
    dup = Candidate(row_id="a-r0", order_id="a-x", event_id="a-x", target=ValidationTarget.PM_SAMPLING)
    with pytest.raises(HoldoutError, match="row_id 重复"):
        split((*rows, dup), seed="s")


def test_order_in_two_events_is_rejected():
    a = Candidate(row_id="r1", order_id="o1", event_id="e1", target=ValidationTarget.PM_SAMPLING)
    b = Candidate(row_id="r2", order_id="o1", event_id="e2", target=ValidationTarget.PM_SAMPLING)
    with pytest.raises(HoldoutError, match="被归到两个事件"):
        split((a, b), seed="s")


def test_order_with_conflicting_targets_is_rejected():
    a = Candidate(row_id="r1", order_id="o1", event_id="e1", target=ValidationTarget.PM_SAMPLING)
    b = Candidate(row_id="r2", order_id="o1", event_id="e1", target=ValidationTarget.UNLOCATED)
    with pytest.raises(HoldoutError, match="不同的验证目标"):
        split((a, b), seed="s")


@pytest.mark.parametrize("missing", ["row_id", "order_id", "event_id"])
def test_missing_identifier_is_rejected(missing):
    kw = {"row_id": "r", "order_id": "o", "event_id": "e"}
    kw[missing] = ""
    with pytest.raises(HoldoutError, match="缺少"):
        split((Candidate(target=ValidationTarget.PM_SAMPLING, **kw),), seed="s")


# ---------- 事件级来源隔离（评审第 4 条） ----------

def test_all_rows_of_a_held_event_move_to_holdout():
    """一张工单被抽中后，同事件的其余工单与行全部跟到留出集，训练侧一条不留。"""
    rows = (
        _c(ValidationTarget.PM_SAMPLING, 6, prefix="pm", event_per=2)
        + _c(ValidationTarget.UNLOCATED, 3, prefix="un", event_per=3)
    )
    result = split(rows, seed="s1")
    held_events = {c.event_id for c in result.holdout}
    assert held_events and held_events <= {c.event_id for c in rows}
    assert not ({c.event_id for c in result.train} & held_events)
    # 同事件的行没有被拆到两侧
    for event in held_events:
        assert all(c in result.holdout for c in rows if c.event_id == event)


def test_exclusion_lists_every_event_and_order_of_the_holdout():
    rows = _c(ValidationTarget.PM_SAMPLING, 8, prefix="pm", event_per=2)
    result = split(rows, seed="s1")
    ex = excluded_source_ids(result)
    assert set(ex.event_ids) == {c.event_id for c in result.holdout}
    assert set(ex.order_ids) == {c.order_id for c in result.holdout}
    assert not (set(ex.event_ids) & {c.event_id for c in result.train})


def test_one_order_counts_once_toward_the_layer_quota():
    rows = _c(ValidationTarget.PM_SAMPLING, 10, prefix="pm", event_per=5)  # 2 张工单、每张 5 行
    result = split(rows, seed="s1")
    stratum = next(s for s in result.strata if s.target == ValidationTarget.PM_SAMPLING)
    assert len(stratum.selected) == 2  # 配额按工单计，不按行计


# ---------- 完整内容版本冻结（评审第 4 条） ----------

def test_content_digest_is_independent_of_input_order():
    rows = _c(ValidationTarget.PM_SAMPLING, 6, prefix="pm") + _c(ValidationTarget.UNLOCATED, 3, prefix="un")
    assert content_digest(rows, seed="s") == content_digest(tuple(reversed(rows)), seed="s")


@pytest.mark.parametrize("mutate", [
    lambda c: replace(c, target=ValidationTarget.UNLOCATED),
    lambda c: replace(c, multi_version=True),
    lambda c: replace(c, revoked_order=True),
    lambda c: replace(c, extra_labels=("x",)),
    lambda c: replace(c, event_id=c.event_id + "-moved"),
])
def test_any_content_change_changes_the_digest(mutate):
    rows = list(_c(ValidationTarget.PM_SAMPLING, 4, prefix="pm"))
    before = content_digest(tuple(rows), seed="s")
    rows[2] = mutate(rows[2])
    assert content_digest(tuple(rows), seed="s") != before


def test_extra_label_order_does_not_change_the_digest():
    a = Candidate(row_id="r", order_id="o", event_id="e", target=ValidationTarget.COMPOSITE, extra_labels=("x", "y"))
    b = Candidate(row_id="r", order_id="o", event_id="e", target=ValidationTarget.COMPOSITE, extra_labels=("y", "x"))
    assert content_digest((a,), seed="s") == content_digest((b,), seed="s")


def test_seed_is_part_of_the_digest():
    rows = _c(ValidationTarget.PM_SAMPLING, 4, prefix="pm")
    assert content_digest(rows, seed="s1") != content_digest(rows, seed="s2")


def test_seed_is_part_of_both_digests():
    """种子是划分的一部分：换种子 → 内容版本与划分版本都变，便于追溯是哪个种子抽的。"""
    rows = _c(ValidationTarget.PM_SAMPLING, 60, prefix="pm")
    a, b = split(rows, seed="s1"), split(rows, seed="s2")
    assert a.content_digest != b.content_digest
    assert a.split_digest != b.split_digest
    assert [c.row_id for c in a.holdout] != [c.row_id for c in b.holdout]


def test_split_digest_binds_the_content_digest():
    """划分版本绑定内容版本：同一划分不可能对应两份不同的输入内容。"""
    rows = _c(ValidationTarget.PM_SAMPLING, 60, prefix="pm")
    a = split(rows, seed="s1")
    assert a.to_dict()["content_digest"] == a.content_digest
    assert a.to_dict()["split_digest"] == a.split_digest
    assert a.split_digest != a.content_digest


def test_split_is_reproducible():
    rows = _c(ValidationTarget.PM_SAMPLING, 10, prefix="pm")
    a, b = split(rows, seed="s1"), split(tuple(reversed(rows)), seed="s1")
    assert a.split_digest == b.split_digest
    assert [c.row_id for c in a.holdout] == [c.row_id for c in b.holdout]


# ---------- 分层、过采样与缺口 ----------

def test_each_layer_takes_its_planned_count():
    rows = _c(ValidationTarget.PM_SAMPLING, 30, prefix="pm")
    result = split(rows, seed="s1")
    assert len(result.holdout) == PLANNED[ValidationTarget.PM_SAMPLING] == 10
    assert len(result.train) == 20


def test_real_pollution_and_site_normal_share_one_layer():
    rows = _c(ValidationTarget.REAL_POLLUTION, 20, prefix="rp") + _c(ValidationTarget.SITE_NORMAL, 20, prefix="sn")
    result = split(rows, seed="s1")
    assert len(result.holdout) == 12
    stratum = next(s for s in result.strata if s.target == "real_pollution_or_site_normal")
    assert stratum.available == 40 and stratum.short_by == 0


def test_short_layer_is_recorded_not_filled():
    rows = _c(ValidationTarget.POWER_NETWORK, 2, prefix="pw")
    result = split(rows, seed="s1")
    stratum = next(s for s in result.strata if s.target == ValidationTarget.POWER_NETWORK)
    assert len(result.holdout) == 2 and stratum.short_by == 3 and stratum.available == 2


def test_available_counts_orders_not_rows():
    """配额单位是独立事件：一事件多工单多行只算一个可用事件（本例 3 事件各 1 单），缺口按事件算。"""
    rows = _c(ValidationTarget.POWER_NETWORK, 6, prefix="pw", event_per=2)  # 3 张工单、6 行
    result = split(rows, seed="s1")
    stratum = next(s for s in result.strata if s.target == ValidationTarget.POWER_NETWORK)
    assert stratum.available == 3 and stratum.short_by == 2
    assert len(result.holdout) == 6  # 抽中 3 张工单，事件级隔离把它们的所有行都带进留出集
    assert {c.order_id for c in result.holdout} == {"pw-o0", "pw-o1", "pw-o2"}


def test_unknown_target_is_rejected_at_construction():
    """层名写错不能悄悄生成一个计划表里没有的层（那会让这些候选永远抽不到、也不被记录）。"""
    with pytest.raises(HoldoutError, match="未知的验证目标"):
        Candidate(row_id="r", order_id="o", event_id="e", target="pm_sample")
    # 合法的字符串层名会被统一成枚举
    assert Candidate(row_id="r", order_id="o", event_id="e", target="pm_sampling").target is ValidationTarget.PM_SAMPLING


def test_oversampling_ratio_applies_per_layer():
    rows = _c(ValidationTarget.POWER_NETWORK, 20, prefix="pw")
    assert len(split(rows, seed="s1", ratios={ValidationTarget.POWER_NETWORK: 3.0}).holdout) == 15


def test_multi_version_and_revoked_orders_are_preferred():
    plain = _c(ValidationTarget.QC_CALIBRATION, 20, prefix="plain")
    flagged = (
        Candidate(row_id="mv", order_id="mv-o", event_id="mv-e", target=ValidationTarget.QC_CALIBRATION, multi_version=True),
        Candidate(row_id="rv", order_id="rv-o", event_id="rv-e", target=ValidationTarget.QC_CALIBRATION, revoked_order=True),
    )
    assert {"mv", "rv"} <= {c.row_id for c in split(plain + flagged, seed="s1").holdout}


def test_event_is_the_sampling_unit_review_example():
    """评审 10.1 P1 抽样单位：同一事件 12 张工单只算 1 个可用事件（可用 1、入选 1、缺 11），不是 12 例已满。"""
    rows = tuple(
        Candidate(row_id=f"e1-r{i}", order_id=f"e1-o{i}", event_id="e1", target=ValidationTarget.REAL_POLLUTION)
        for i in range(12)
    )
    result = split(rows, seed="s1")
    stratum = next(s for s in result.strata if s.target == "real_pollution_or_site_normal")
    assert stratum.planned == 12 and stratum.available == 1 and stratum.selected == ("e1",)
    assert stratum.short_by == 11
    # 原始行数与工单数保留供追溯（不参与抽签与缺口）
    assert stratum.order_count == 12 and stratum.row_count == 12
    # 抽中事件即整体隔离：12 行全部进留出集，训练侧为空
    assert {c.event_id for c in result.holdout} == {"e1"} and len(result.holdout) == 12
    assert result.train == ()
    assert result.exclusion.event_ids == ("e1",)


def test_event_primary_layer_conflict_requires_expert_confirmation():
    """每事件一个主层；同一事件的行标到不同主层时交专家确认，不静默选层。"""
    rows = (
        Candidate(row_id="a", order_id="o1", event_id="e1", target=ValidationTarget.PM_SAMPLING),
        Candidate(row_id="b", order_id="o2", event_id="e1", target=ValidationTarget.QC_CALIBRATION),
    )
    with pytest.raises(HoldoutError, match="跨层冲突需专家确认"):
        split(rows, seed="s1")
