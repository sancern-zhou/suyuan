"""Offline acceptance of the Guangdong monitoring question set."""
import importlib.util
from pathlib import Path

import pytest

from app.agent.evaluation.runner import read_case_scores
from app.agent.evaluation.store import EvaluationStore

path = Path(__file__).resolve().parents[4] / "projects/guangdong/backend/evaluation/monitoring_eval.py"
spec = importlib.util.spec_from_file_location("gd_monitoring_eval", path)
gd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gd)


@pytest.mark.asyncio
async def test_frozen_feedback(tmp_path):
    ds = gd.dataset()
    store = EvaluationStore(tmp_path, "guangdong", "offline")
    assert len(ds["cases"]) == 16
    for case in ds["cases"]:
        assert set(gd.replay_input(case)) == {"question", "params", "source", "tool"}
    run_id = await gd.run_frozen(store, stage="query_feedback",
                                 versions={"fixture": ds["version"], "code": "working-tree"},
                                 snapshot={"source": ds["source"], "model": "none"})
    scores = read_case_scores(store, store.get("run", run_id), {c["id"] for c in ds["cases"]})
    defects = {key: s["details"] for key, s in scores.items() if s["metrics"].get("pass") != 1}
    assert not defects, defects


def test_scorer_rejects_zero_substitution_and_silent_refusal():
    case = next(c for c in gd.dataset()["cases"] if c["id"] == "pub-zero")
    expected = case["oracle"]
    calls = [{"endpoint": expected["endpoint"], "params": expected["params"]}]
    row = {"status": "success", "success": True, "summary": "SO2 缺测",
           "data": [{"measurements": {"SO2": None, "PM2_5": 0}}]}
    score = lambda visible: gd.score_feedback(case, dict(calls=calls, raw=row, visible=visible)).metrics
    assert score(row)["pass"] == 1
    assert score(dict(row, status="partial"))["pass"] == 0
    assert score(dict(row, summary="查询正常"))["pass"] == 0
    assert score(dict(row, data=[{"measurements": {"SO2": 0, "PM2_5": 0}}]))["pass"] == 0


@pytest.mark.asyncio
async def test_answer_pairing_and_lost_evidence(tmp_path):
    ds = gd.dataset()
    store = EvaluationStore(tmp_path, "guangdong", "offline")
    async def score(variant, answers):
        return await gd.run_frozen(store, stage="query_answer", annotations=answers,
                                   snapshot={"source": ds["source"]}, versions={"control": variant})

    def review(**claims):
        return dict(evidence_ref="synthetic-review", claims=claims, reviewed=True,
                    scope_correct=True, unsupported_claims=False)

    # Synthetic scorer controls only. Neither side represents a live model run.
    correct = review(improvement_pct=7.5, fine_rate_pp=2)
    wrong = review(improvement_pct=10, fine_rate_pp=2)
    base = await score("A", {"report-improve": wrong, "station-alert-zero": review(total=1, unprocessed=0)})
    candidate = await score("B", {"report-improve": correct})
    with pytest.raises(ValueError, match="计划"):
        gd.compare(store, base, candidate, planned={"model"})
    result = gd.compare(store, base, candidate, planned={"control"})
    assert result.paired_count == 1 and result.deltas["pass"] == 1
    assert result.candidate_counts["unknown"] == len(ds["cases"]) - 1
    assert result.baseline_counts["scored"] == 2

    assert [r["case_id"] for r in result.cases if r["relation"] == "lost_scoring"] == ["station-alert-zero"]
    assert gd.score_answer(ds["cases"][0], {}).status == "unknown"
    assert gd.score_answer(ds["cases"][0], {**review(), "claims": None}).status == "unsupported"
    assert gd.score_answer(ds["cases"][0], {**review(), "refused": True}).metrics["pass"] == 0
    assert gd.score_answer(ds["cases"][0], review(pm25=False, unit="μg/m³", basis="发布")).metrics["pass"] == 0


@pytest.mark.asyncio
async def test_experiment_boundaries(tmp_path):
    cfg = dict(stage="query_answer", versions={"recording": "A"}, snapshot={"freeze": 1})
    a = EvaluationStore(tmp_path, "guangdong", "owner-a")
    b = EvaluationStore(tmp_path, "guangdong", "owner-b")
    with pytest.raises(ValueError):
        await gd.run_frozen(EvaluationStore(tmp_path, "other", "owner-a"), annotations={}, **cfg)
    with pytest.raises(ValueError):
        await gd.run_frozen(a, annotations={"unfrozen": {}}, **cfg)
    run = await gd.run_frozen(a, annotations={}, **cfg)
    assert run not in b.list_ids("run")
    other = await gd.run_frozen(a, stage="query_answer", versions={"recording": "B"},
                                snapshot={"freeze": 2}, annotations={})
    with pytest.raises(ValueError, match="快照"):
        gd.compare(a, run, other, planned={"recording"})


def test_correct_number_with_wrong_standard_is_not_a_pass():
    case = next(c for c in gd.dataset()["cases"] if c["id"] == "hour-reviewed")
    expected = case["oracle"]
    row = dict(status="success", success=True, summary="审核实况", data=[{"measurements": {"PM2_5": 12}}])
    calls = [{"endpoint": expected["endpoint"], "params": dict(expected["params"], nsType=2)}]
    result = gd.score_feedback(case, dict(raw=row, visible=row, calls=calls))
    assert result.details["failed_checks"] == ["request"]
    assert result.metrics["pass"] == 0


@pytest.fixture
def auto(monkeypatch):
    monkeypatch.syspath_prepend(str(path.parents[4]))
    from projects.guangdong.backend.evaluation import automatic
    return automatic


@pytest.mark.parametrize("text", ['{"x":{"a":1,"a":2}}', '{"n":NaN}', '{"n":1e999}', "[]", "{}{}", " " * 12001])
def test_invalid_answer_object(auto, text):
    with pytest.raises(ValueError):
        auto.parse_object(text)


def test_review_evidence(auto):
    import json
    case = next(c for c in gd.dataset()["cases"] if c["id"] == "pub-zero")
    report = dict(claims={"pm25": 0, "unit": "μg/m³", "basis": "发布"},
                  quotes={"pm25": "浓度0", "unit": "μg/m³", "basis": "发布"},
                  scope_correct=True, unsupported_claims=False, uncertain=False)

    def score(**changes):
        return auto.evaluate(case, {"answer": "发布浓度0 μg/m³", "review": json.dumps({**report, **changes})})

    assert score().metrics["pass"] == 1
    assert score(scope_correct=False).metrics["pass"] == 0
    assert score(unsupported_claims=True).metrics["pass"] == 0
    assert score(uncertain=True).status == "unknown"
    assert score(quotes={**report["quotes"], "basis": "原始"}).status == "unknown"
    assert score(claims={**report["claims"], "pm25": 10}).status == "unknown"


@pytest.mark.asyncio
async def test_auto_iteration(auto, tmp_path):
    import json
    from types import SimpleNamespace
    from projects.guangdong.backend.evaluation import cli

    class Model:
        def __init__(self, name, text):
            self.configuration = {"model": name, "provider": "fake"}
            self.text = text
            self.calls = 0

        async def complete(self, *, messages, tools, **kwargs):
            data = json.loads(messages[-1]["content"])
            assert set(data) == ({"question", "feedback", "answer"} if self.configuration["model"] == "judge"
                                 else {"question", "feedback"})
            assert not tools
            self.calls += 1
            return SimpleNamespace(content=[dict(type="text", text=self.text)], provider_requests=1,
                                   stop_reason="stop", response_model=self.configuration["model"], usage=None)

    store = EvaluationStore(tmp_path, "guangdong", "offline")
    feedback = await cli.execute(store, SimpleNamespace(action="feedback", revision="v1"))
    assert not cli.report(store, feedback)["review"]
    a = Model("a", '{"pm25":0,"unit":"μg/m³","basis":"发布"}')
    b = Model("b", '{"pm25":1,"unit":"μg/m³","basis":"发布"}')
    left = await auto.run_answers(store, feedback, a)
    right = await auto.run_answers(store, feedback, b)
    assert a.calls == b.calls == 16
    result = cli.diff(store, SimpleNamespace(baseline=left, candidate=right, change="candidate"))
    assert result["changes"]["regressed"] == ["pub-zero"]
    with pytest.raises(ValueError):
        await auto.run_answers(store, feedback, a, a)
    judge = Model("judge", "invalid")
    reviewed = await auto.run_answers(store, feedback, a, judge)
    assert cli.report(store, reviewed)["counts"] == {"unknown": 16}
    assert judge.calls == 16
    judge.text = '{"claims":{},"quotes":{},"scope_correct":true,"unsupported_claims":false,"uncertain":false}'
    reviewed = await auto.run_answers(store, feedback, a, judge)
    assert cli.report(store, reviewed)["counts"] == {"scored": 16}
    assert len(cli.report(store, reviewed)["review"]) == 16
