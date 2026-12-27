"""留出集划分（阶段 A-5）：专家定层、按工单整体分组、稀有层过采样与缺口记录。"""
from __future__ import annotations

from app.services.jiangsu_fault_reason_graph import (
    PLANNED,
    Candidate,
    ValidationTarget,
    excluded_order_ids,
    split,
)


def _cands(target: ValidationTarget, n: int, *, prefix: str, multi_every: int = 0) -> tuple[Candidate, ...]:
    return tuple(
        Candidate(
            row_id=f"{prefix}-r{i}", order_id=f"{prefix}-o{i}", target=target,
            multi_version=bool(multi_every and i % multi_every == 0),
        )
        for i in range(n)
    )


def test_split_is_deterministic_and_input_order_independent():
    cands = _cands(ValidationTarget.PM_SAMPLING, 30, prefix="pm") + _cands(ValidationTarget.UNLOCATED, 9, prefix="un")
    a = split(cands, seed="s1")
    b = split(cands, seed="s1")
    c = split(tuple(reversed(cands)), seed="s1")
    assert a.digest == b.digest == c.digest
    assert sorted(x.row_id for x in a.holdout) == sorted(x.row_id for x in c.holdout)


def test_seed_changes_the_draw():
    cands = _cands(ValidationTarget.PM_SAMPLING, 30, prefix="pm")
    assert split(cands, seed="s1").digest != split(cands, seed="s2").digest


def test_each_layer_takes_its_planned_count_and_rest_goes_to_train():
    cands = _cands(ValidationTarget.PM_SAMPLING, 30, prefix="pm")
    result = split(cands, seed="s1")
    assert len(result.holdout) == PLANNED[ValidationTarget.PM_SAMPLING] == 10
    assert len(result.train) == 20
    assert {s.target for s in result.strata} == set(PLANNED)


def test_real_pollution_and_site_normal_share_one_layer():
    cands = _cands(ValidationTarget.REAL_POLLUTION, 20, prefix="rp") + _cands(ValidationTarget.SITE_NORMAL, 20, prefix="sn")
    result = split(cands, seed="s1")
    assert len(result.holdout) == 12
    stratum = next(s for s in result.strata if s.target == "real_pollution_or_site_normal")
    assert stratum.available == 40 and stratum.short_by == 0


def test_short_layer_is_recorded_not_filled_with_synthetic():
    cands = _cands(ValidationTarget.POWER_NETWORK, 2, prefix="pw")
    result = split(cands, seed="s1")
    assert len(result.holdout) == 2
    stratum = next(s for s in result.strata if s.target == ValidationTarget.POWER_NETWORK)
    assert stratum.short_by == 3 and stratum.available == 2


def test_oversampling_ratio_applies_per_layer():
    cands = _cands(ValidationTarget.POWER_NETWORK, 20, prefix="pw")
    result = split(cands, seed="s1", ratios={ValidationTarget.POWER_NETWORK: 3.0})
    assert len(result.holdout) == 15


def test_rows_of_one_order_stay_together():
    rows = tuple(
        Candidate(row_id=f"r{i}", order_id="same-order", target=ValidationTarget.COMPOSITE)
        for i in range(5)
    ) + _cands(ValidationTarget.COMPOSITE, 10, prefix="other")
    result = split(rows, seed="s1")
    orders_in_holdout = [c.order_id for c in result.holdout]
    assert orders_in_holdout.count("same-order") <= 1
    assert all(c.order_id != "same-order" for c in result.train) if "same-order" in orders_in_holdout else True


def test_multi_version_and_revoked_orders_are_preferred():
    plain = _cands(ValidationTarget.QC_CALIBRATION, 20, prefix="plain")
    flagged = (
        Candidate(row_id="mv-1", order_id="mv-o1", target=ValidationTarget.QC_CALIBRATION, multi_version=True),
        Candidate(row_id="rv-1", order_id="rv-o1", target=ValidationTarget.QC_CALIBRATION, revoked_order=True),
    )
    result = split(plain + flagged, seed="s1")
    assert {"mv-1", "rv-1"} <= {c.row_id for c in result.holdout}


def test_excluded_orders_cover_all_holdout_orders():
    cands = _cands(ValidationTarget.UNLOCATED, 8, prefix="un")
    result = split(cands, seed="s1")
    assert excluded_order_ids(result) == {c.order_id for c in result.holdout}
    assert not (excluded_order_ids(result) & {c.order_id for c in result.train})
