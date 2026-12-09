"""Shared storage and execution primitives for offline agent evaluation."""

from .contracts import CaseScore, EvaluationTarget, EvaluatorVersion, RunManifest
from .runner import RunComparison, compare_runs, run_evaluation
from .store import EvaluationStore

__all__ = [
    "CaseScore", "EvaluationStore", "EvaluationTarget", "EvaluatorVersion", "RunComparison",
    "RunManifest", "compare_runs", "run_evaluation",
]
