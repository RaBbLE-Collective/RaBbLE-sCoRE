"""The local app end to end (node/app_server.py), with a stand-in model server: no GPU, no network."""

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "node"))
import app_server


class FakeModel(BaseHTTPRequestHandler):
    """Answers like llama-server. Asked to "write", it calls the write tool once, then says done."""

    def log_message(self, *arguments):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "babble"}, {"id": "cobble"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = body["messages"][-1]
        if last["role"] == "user" and "write" in last["content"]:
            delta = {"tool_calls": [{"index": 0, "id": "c1", "function": {
                "name": "write", "arguments": json.dumps({"path": "note.txt", "content": "hello"})}}]}
        else:
            delta = {"content": "done"}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\ndata: [DONE]\n".encode())


def serve(handler, port=0):
    """A server on a free port, running in the background."""
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The app against the stand-in; yields (call, folder)."""
    monkeypatch.setenv("RABBLE_APP_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("RABBLE_VRAM_GIB", "8")
    monkeypatch.setattr(app_server, "card_mib", lambda: 8192)
    model = serve(FakeModel)
    application = app_server.App(tmp_path / "work", f"http://127.0.0.1:{model.server_port}")
    web = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    web.RequestHandlerClass = app_server.handler(application, "secret", web.server_port)
    threading.Thread(target=web.serve_forever, daemon=True).start()

    def call(path, body=None, token="secret", host=None):
        headers = {"X-RaBbLE-Token": token, **({"Host": host} if host else {})}
        request = urllib.request.Request(f"http://127.0.0.1:{web.server_port}{path}", headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        return urllib.request.urlopen(request, timeout=30)

    yield call, tmp_path / "work"
    web.shutdown()
    model.shutdown()


def test_the_page_is_served_and_the_api_needs_the_token(app):
    call, _ = app
    assert b"RaBbLE" in call("/", token="").read()
    for kwargs in ({"token": "wrong"}, {"host": "evil.example"}):
        with pytest.raises(urllib.error.HTTPError) as refused:
            call("/api/state", **kwargs)
        assert refused.value.code == 403


def test_talk_answers(app):
    call, _ = app
    events = [json.loads(line) for line in call("/api/send", {"text": "hi"})]
    assert {"type": "text", "text": "done"} in events and events[-1]["type"] == "done"


def test_a_context_that_does_not_fit_is_refused(app):
    call, _ = app
    call("/api/settings", {"model": "cobble"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        call("/api/settings", {"context": 65536, "turbo": True})
    assert "graphics memory" in json.loads(refused.value.read())["error"]


@pytest.mark.parametrize("allow", [True, False])
def test_the_agent_writes_only_after_a_yes(app, allow):
    call, folder = app
    call("/api/settings", {"model": "cobble"})
    events = []
    for line in call("/api/send", {"text": "write a note"}):
        events.append(json.loads(line))
        if events[-1]["type"] == "ask":
            call("/api/answer", {"id": events[-1]["id"], "allow": allow})
    assert any(e["type"] == "ask" for e in events) and events[-1]["type"] == "done"
    assert (folder / "note.txt").exists() is allow


def test_the_talk_model_can_read_but_never_write(app):
    call, folder = app
    events = [json.loads(line) for line in call("/api/send", {"text": "write a note"})]
    assert events[-1]["type"] == "done" and not any(e["type"] == "ask" for e in events)
    assert not (folder / "note.txt").exists()


def test_a_thought_is_taken_out_of_the_reply():
    assert app_server.answer_only("first try</think>the answer") == "the answer"
    assert app_server.answer_only("only this</think>") == "only this"
    assert app_server.answer_only("plain") == "plain"


def test_an_optional_model_not_downloaded_is_not_offered(app):
    application = app_server.App(app_server.data_home() / "work", None)    # its own server: files are looked for
    offered = [model["key"] for model in application.state()["models"]]
    assert "gobble" not in offered
    assert "babble" in offered
