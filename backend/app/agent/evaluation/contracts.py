"""Versioned identities for evaluation targets, methods, and results."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


TargetKind = Literal["task_result", "rule_model", "agent_trace"]
ScoreStatus = Literal["scored", "unknown", "unsupported", "failed"]


@dataclass(frozen=True, slots=True)
class EvaluationTarget:
    kind: TargetKind
    reference: str

    def __post_init__(self) -> None:
        if self.kind not in ("task_result", "rule_model", "agent_trace") or not self.reference:
            raise ValueError("Evaluation target requires a supported kind and reference")


@dataclass(frozen=True, slots=True)
class EvaluatorVersion:
    name: str
    version: str
    method: Literal["code", "model_judge", "agent", "human"] = "code"

    def __post_init__(self) -> None:
        if not self.name or not self.version or self.method not in ("code", "model_judge", "agent", "human"):
            raise ValueError("Evaluator requires a name, version and supported method")


@dataclass(frozen=True, slots=True)
class RunManifest:
    target: EvaluationTarget
    evaluator: EvaluatorVersion
    output_stage: str
    versions: dict[str, Any]
    source_trace: dict[str, Any] | None = None
    job_id: str | None = None
    execution_details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.output_stage or not self.versions:
            raise ValueError("Evaluation run requires an output stage and version references")


@dataclass(frozen=True, slots=True)
class CaseScore:
    metrics: dict[str, float] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    status: ScoreStatus = "scored"

    def __post_init__(self) -> None:
        if self.status not in ("scored", "unknown", "unsupported", "failed"):
            raise ValueError("Unsupported evaluation score status")
        if self.status != "scored" and self.metrics:
            raise ValueError("Only scored cases can carry numeric metrics")
