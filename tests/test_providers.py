import io
import json
import runpy
import sys
from pathlib import Path

import httpx
import pytest

from skill_reviewer import cli, providers

FAKE = "FAKE-KEY-123"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("unexpected HTTP request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(providers, "getenv", lambda name: FAKE)


def test_missing_key(monkeypatch, capsys):
    monkeypatch.setattr(providers, "getenv", lambda name: None)
    with pytest.raises(SystemExit, match="GEMINI_API_KEY") as exc:
        providers.get_provider("gemini")
    assert FAKE not in str(exc.value)
    assert capsys.readouterr() == ("", "")


def test_model_required(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["review", "--provider", "gemini"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "--model is required" in capsys.readouterr().err


@pytest.mark.parametrize("remote", [False, True])
def test_fake_server_and_cap(tmp_path, monkeypatch, capsys, caplog, remote):
    handler = runpy.run_path(str(Path(__file__).with_name("fake_server.py")))["Handler"]
    calls = []

    def dispatch(self, request):
        path = request.url.path
        if remote:
            assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        if path != "/tokenize":
            calls.append(json.loads(request.content))
        server = handler.__new__(handler)
        server.path, server.headers, server.rfile = path, request.headers, io.BytesIO(request.content)
        payload = {}
        server.reply = payload.update
        server.do_POST()
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("x = 1\n")
    args = ["review", str(tmp_path), "--max-requests", "2"]
    if remote:
        args += ["--provider", "gemini", "--model", "test-model"]
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    assert len(calls) == 2
    assert all(("stop" in call) != remote for call in calls)
    assert calls[0]["model"] == ("test-model" if remote else "local")
    data = json.loads((tmp_path / "review_report.json").read_text(encoding="utf-8"))
    assert not data["complete"] and "max-requests" in data["error"]
    assert data["files"][1]["status"].startswith("not reviewed")
    md = (tmp_path / "review_report.md").read_text(encoding="utf-8")
    assert ("provider: gemini" if remote else "provider: local") in md
    assert "model: fake" in md
    traces = list((tmp_path / ".review_trace").glob("*.json"))
    assert len(traces) == 2
    assert FAKE not in md + str(data) + str(capsys.readouterr()) + caplog.text
    assert all(FAKE not in p.read_text(encoding="utf-8") for p in traces)


@pytest.mark.parametrize("status", [200, 401])
def test_reflected_credential(monkeypatch, caplog, status):
    def reflect(self, request):
        return httpx.Response(status, json={"error": {"message": FAKE}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reflect)
    client, _, _ = providers.get_provider("gemini")
    assert FAKE not in repr(client)
    with pytest.raises(cli.APIConnectionError) as exc:
        client.chat.completions.create(model="test-model", messages=[])
    assert FAKE not in str(exc.value) + str(exc.value.__cause__) + caplog.text


def test_default_gemini_limit(tmp_path, monkeypatch):
    calls = []

    def dispatch(self, request):
        calls.append(request.url.path)
        content = ('{"name":"load_skill","arguments":{"name":"code-review"}}'
                   if len(calls) % 2 else "finish")
        return httpx.Response(200, json={
            "id": "test", "created": 0, "object": "chat.completion", "model": "test-model",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    for number in range(31):
        (tmp_path / f"file{number:02}.py").write_text("x = 1\n")
    monkeypatch.setattr(sys, "argv", ["review", str(tmp_path), "--provider", "gemini",
                                      "--model", "test-model"])
    cli.main()
    data = json.loads((tmp_path / "review_report.json").read_text(encoding="utf-8"))
    assert len(calls) == data["model_steps"] == 60
    assert data["error"] == "max-requests reached (60)"
    assert all(f["status"] == "reviewed" for f in data["files"][:-1])
    assert data["files"][-1]["status"].startswith("not reviewed")


@pytest.mark.parametrize("provider, mode, expected", [
    ("local", "missing", None),
    ("gemini", "signed", "no"),
    ("gemini", "missing", "yes"),
    ("gemini", "mixed", "yes"),
    ("gemini", "text", "yes"),
])
def test_signature_round_trip(tmp_path, monkeypatch, provider, mode, expected):
    requests = []
    signed = {"google": {"thought_signature": "opaque+/==", "additional": 1}, "other": [2]}
    placeholder = "skip_thought_signature_validator"

    def dispatch(self, request):
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": []})
        requests.append(json.loads(request.content))
        name = "load_skill" if len(requests) == 1 else "finish"
        function = {"name": name, "arguments": '{"name":"code-review"}' if name == "load_skill" else "{}"}
        first = {"id": "one", "type": "function", "function": function}
        calls = [first]
        if mode in ("signed", "mixed") or name == "finish":
            first["extra_content"] = signed
        if mode == "mixed" and name == "load_skill":
            calls.append({"id": "two", "type": "function", "extra_content": {"google": {"other": 1}},
                          "function": {"name": "load_skill", "arguments": '{"name":"python-review"}'}})
        message = {"role": "assistant", "content": None, "tool_calls": calls}
        if mode == "text" and name == "load_skill":
            message = {"role": "assistant", "content": json.dumps(function)}
        return httpx.Response(200, json={
            "id": "test", "created": 0, "object": "chat.completion", "model": "test-model",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
        })

    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    monkeypatch.setattr(sys, "argv", ["review", str(tmp_path), "--provider", provider,
                                      "--model", "test-model", "--max-requests", "2"])
    cli.main()
    assert len(requests) == 2
    sent = next(m["tool_calls"] for m in requests[1]["messages"] if m["role"] == "assistant")
    md = (tmp_path / "review_report.md").read_text(encoding="utf-8")
    if provider == "local":
        assert "extra_content" not in sent[0]
        assert "thought-signature fallback" not in md
    else:
        assert f"thought-signature fallback used: {expected}" in md
        if mode in ("signed", "mixed"):
            assert sent[0]["extra_content"] == signed
        else:
            assert sent[0]["extra_content"] == {"google": {"thought_signature": placeholder}}
        if mode == "mixed":
            assert sent[1]["extra_content"] == {"google": {"other": 1, "thought_signature": placeholder}}


@pytest.mark.parametrize("reflected", [False, True])
def test_safe_error_trace(tmp_path, monkeypatch, capsys, caplog, reflected):
    token = FAKE if reflected else "sk-synthetic-example"
    def dispatch(self, request):
        return httpx.Response(400, json=[{"error": {
            "message": f"Function call missing thought_signature. Credential: {token}",
            "details": ["do not persist this field"],
        }}])

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(sys, "argv", ["review", str(tmp_path), "--provider", "gemini", "--model", "test-model"])
    cli.main()
    trace = json.loads((tmp_path / ".review_trace/step_001.json").read_text(encoding="utf-8"))
    assert set(trace) == {"file", "error"}
    assert trace["error"]["status_code"] == 400
    assert "missing thought_signature" in trace["error"]["message"]
    assert "[redacted]" in trace["error"]["message"]
    report = json.loads((tmp_path / "review_report.json").read_text(encoding="utf-8"))
    assert "400: Function call missing thought_signature" in report["files"][0]["status"]
    saved = str(trace) + str(report) + (tmp_path / "review_report.md").read_text(encoding="utf-8")
    assert "do not persist this field" not in saved
    assert token not in saved + str(capsys.readouterr()) + caplog.text


def test_retry_error_kept_in_status(tmp_path, monkeypatch):
    def dispatch(self, request):
        return httpx.Response(500, json={"error": {"message": "Bad tool call"}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", dispatch)
    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(sys, "argv", ["review", str(tmp_path), "--provider", "gemini",
                                      "--model", "test-model", "--max-requests", "2"])
    cli.main()
    data = json.loads((tmp_path / "review_report.json").read_text(encoding="utf-8"))
    assert data["model_steps"] == 2
    assert "500: Bad tool call" in data["files"][0]["status"]
