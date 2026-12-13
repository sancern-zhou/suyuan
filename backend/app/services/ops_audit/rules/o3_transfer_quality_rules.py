"""O3 transfer quality checks for operations work order audits."""

from __future__ import annotations

from typing import Any

from app.services.ops_audit.models import Issue


RULE_ID = "RF_O3_TRANSFER_RESULT_INVALID"
RF_TABLE = "RF_HY_O3VALUEPASS"
MIN_VALID_POINTS = 3
MAX_RELATIVE_DIFF_PERCENT = 2.0


def check_o3_transfer_quality_values(
    order: dict[str, Any],
    forms: list[tuple[str, dict[str, Any]]],
    issues: list[Issue],
) -> None:
    """Keep the registered check inactive until the source columns are verified."""

    # Disabled until RF_HY_O3VALUEPASS field mapping is confirmed. Real June
    # records show DELIVER/WORKDENSITY fields are transposed template cells, so
    # comparing them as reference/work transfer points creates broad false
    # positives.
    return
