import json
import sys

import pytest

from scripts import evaluation_quality_baseline as baseline


def test_read_only_window_and_redaction(tmp_path, monkeypatch):
    root = tmp_path / "model_trajectory"
    session = root / "secret_session"
    session.mkdir(parents=True)
    messages = []
    for index, hour in enumerate((15, 16, 17, 18, 19)):
        request = f"secret_request_{index}"
        use = {"type": "tool_use", "id": f"secret_call_{index}", "name": "get_weather_data",
               "input": {"city": "secret_city"}}
        record = {"session_id": session.name, "run_id": "secret_run", "request_id": request,
                  "started_at": f"2026-12-07T{hour}:00:00+00:00", "status": "completed",
                  "request": {"messages": messages},
                  "response": {"content": [use] if index in (1, 2) else [],
                               "usage": {"input_tokens": 15}}}
        if index == 4:
            record["started_at"] = "2026-12-08T16:00:00+00:00"
        (session / f"{request}.json").write_text(json.dumps(record), encoding="utf-8")
        if index in (1, 2):
            messages.append({"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": use["id"], "is_error": index == 1,
                "content": json.dumps({"status": "empty" if index == 1 else "success",
                                       "summary": "secret_text"})}]})
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["baseline", "--store-dir", str(root), "--output",
                                     str(output), "--start", "2026-12-08", "--end", "2026-12-09"])
    baseline.main()
    text = output.read_text(encoding="utf-8")
    assert "secret" not in text
    report = json.loads(text)
    assert report["model_calls"] == 3
    assert report["tokens"]["input_tokens"]["sum"] == 45
    counts = report["tools"]["get_weather_data"]
    assert counts["calls"] == 2 and counts["repeat_extra_calls"] == 1
    assert counts["error_flags"] == 1
    if baseline.REPORT_VERSION == "2":
        assert counts["unknown"] == 2
    else:
        assert counts["mixed_with_success_groups"] == 1
    with pytest.raises(SystemExit):
        baseline.main()
