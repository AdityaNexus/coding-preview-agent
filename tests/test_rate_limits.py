import io
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from skill_reviewer import agents, cli


@pytest.fixture
def fake_run(tmp_path, monkeypatch):
    fake = runpy.run_path(str(Path(__file__).with_name("fake_server.py")))
    handler = fake["Handler"]
    calls, waits, limits = [], [], []
    clock = SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append, time=lambda: 0)
    monkeypatch.setattr(agents, "time", clock)

    def dispatch(self, request):
        if request.url.path != "/tokenize":
            calls.append((clock.monotonic(), json.loads(request.content)))
            if limits:
                return httpx.Response(429, headers=limits.pop(0), json={"error": {"message": "Slow down"}})
        server = handler.__new__(handler)
        server.path, server.headers = request.url.path, request.headers
        server.rfile = io.BytesIO(request.content)
        payload = {}
        server.reply = payload.update
        server.do_POST()
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "b.js").write_text("x = 1\n")

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["review", str(tmp_path), *args])
        cli.main()
        return json.loads((tmp_path / "review_report.json").read_text(encoding="utf-8"))

    return run, calls, waits, limits, fake["SCRIPT"]


def test_preload_and_interval(fake_run, tmp_path):
    run, calls, waits, _, script = fake_run
    script[:] = [("add_finding", dict(line=1, severity="low", issue="sample", fix="fix", code="x = 1")),
                 ("finish", {})]
    data = run("--preload-skills", "--min-interval", "2.5")
    assert data["complete"] and len(data["findings"]) == 2
    assert [t for t, _ in calls] == [0, 2.5, 5, 7.5]
    assert waits == [2.5] * 3
    skills = cli.discover(cli.SKILLS_DIR)
    for i, language in enumerate(("python-review", "javascript-review")):
        prompt = calls[i * 2][1]["messages"][0]["content"]
        assert skills["system"].read() in prompt and skills[language].read() in prompt
        other = "javascript-review" if i == 0 else "python-review"
        assert skills[other].read() not in prompt
        assert set(data["files"][i]["skills"]) == {"system", language}
    assert "preload-skills: on" in (tmp_path / "review_report.md").read_text(encoding="utf-8")


def test_defaults(fake_run, tmp_path):
    run, calls, waits, _, _ = fake_run
    data = run("--max-requests", "1")
    assert waits == []
    assert data["files"][0]["skills"] == ["code-review"]
    assert "Already loaded:" not in calls[0][1]["messages"][0]["content"]
    assert "preload-skills: off" in (tmp_path / "review_report.md").read_text(encoding="utf-8")


def test_rate_limit_stops_entire_run(fake_run, tmp_path):
    run, calls, waits, limits, _ = fake_run
    limits.extend([{"Retry-After": "4"}, {}, {}])
    data = run()
    assert waits == [4, 10]
    assert len(calls) == data["model_steps"] == 3
    assert calls[0][1] == calls[1][1] == calls[2][1]
    assert not data["complete"] and data["error"] == "stopped: rate limit"
    assert data["files"][0]["status"] == "stopped: rate limit"
    assert data["files"][1]["status"] == "not reviewed: rate limit"
    assert len(list((tmp_path / ".review_trace").glob("*.json"))) == 3
    assert "stopped: rate limit" in (tmp_path / "review_report.md").read_text(encoding="utf-8")


def test_recovery_after_two_retries(fake_run):
    run, calls, waits, limits, script = fake_run
    script[:] = [("finish", {})]
    limits.extend([{"Retry-After": "Thu, 01 Jan 1970 00:00:07 GMT"}, {"Retry-After": "1"}])
    data = run("--preload-skills", "--min-interval", "3")
    assert data["complete"] and data["model_steps"] == 4
    assert [t for t, _ in calls] == [0, 7, 10, 13]
    assert waits == [7, 3, 3]


def test_retries_respect_request_cap(fake_run):
    run, calls, waits, limits, _ = fake_run
    limits.extend([{}, {}, {}])
    data = run("--max-requests", "2")
    assert len(calls) == data["model_steps"] == 2
    assert waits == [10]
    assert data["error"] == "stopped: rate limit"
