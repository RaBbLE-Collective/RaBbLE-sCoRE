"""Smoke test of the terminal on a real machine, run by .github/workflows/windows-installer.yml on
Windows: the real `pi` and permission gate against a fake model server (no model, no GPU), then the
terminal opened headless. Not collected by pytest; run it with the terminal's Python:

    python tests/windows_smoke.py <path to pi's cli.js> <empty work folder>
"""

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCORE = Path(__file__).resolve().parent.parent
PI_SCRIPT, WORK = sys.argv[1], Path(sys.argv[2]).resolve()
TARGET = Path(os.environ.get("RABBLE_UNDER_TEST", SCORE))   # the installed copy, when testing the installer
sys.path.insert(0, str(TARGET))
TURN_S = 120                     # a cold start of node on a CI machine is slow


class FakeModel(BaseHTTPRequestHandler):
    """An OpenAI-compatible server that asks for one shell command, then says it is done."""

    def log_message(self, *arguments):
        """Keep the test output to its own lines."""

    def do_GET(self):
        """The model list."""
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": n} for n in ("ministral-3b", "qwen3.5-9b", "lfm3")]}).encode())

    def do_POST(self):
        """A completion: one word for the router, a streamed tool call or reply for pi."""
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        if not asked.get("stream"):
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "work"}}]}).encode())
            return
        if asked["messages"][-1]["role"] == "tool":
            delta, finish = {"content": "done"}, "stop"
        else:
            command = {"command": "echo ran > proof.txt"}
            delta = {"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                     "function": {"name": "bash", "arguments": json.dumps(command)}}]}
            finish = "tool_calls"
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for part, reason in ((delta, None), ({}, finish)):
            chunk = {"id": "x", "object": "chat.completion.chunk", "model": asked["model"],
                     "choices": [{"index": 0, "delta": part, "finish_reason": reason}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


async def main() -> None:
    """A denied command must not run, an approved one must, and the terminal must open."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    WORK.mkdir(parents=True, exist_ok=True)
    os.environ.update(RABBLE_LOCAL_LLM_URL=f"http://127.0.0.1:{server.server_port}", RABBLE_PI=PI_SCRIPT,
                      XDG_STATE_HOME=str(WORK / "state"), RABBLE_ROUTER_CONFIG=str(WORK / "none.json"))
    from orchestra import events as ev
    from orchestra import pi_backend

    proof = WORK / "proof.txt"
    for harness, decision, should_exist in (("pi", "deny", False), ("pi", "allow_once", True),
                                            ("rabble", "deny", False), ("rabble", "allow_once", True)):
        os.environ["RABBLE_LOCAL_HARNESS"] = harness
        proof.unlink(missing_ok=True)
        session = pi_backend.session(WORK, model="local:auto")
        await session.start()
        await session.send("make a proof file")

        async def turn():
            async for event in session.events():
                if isinstance(event, ev.PermissionAsk):
                    assert event.tool == "Bash", event
                    session.answer(event.id, ev.PermissionReply(decision, ""))
                elif isinstance(event, ev.ToolResult):
                    print("tool result:", event)
                elif isinstance(event, ev.TurnDone):
                    return

        await asyncio.wait_for(turn(), TURN_S)
        await session.close()
        assert proof.exists() == should_exist, f"{decision}: file exists is {proof.exists()}"
        print(f"ok: {harness} {decision}")

    from ui.app import RabbleApp
    from ui.prefs import Settings
    app = RabbleApp(lambda resume, cont: pi_backend.session(WORK, model="local:auto"), cwd=str(WORK),
                    resume=None, continue_=False, settings=Settings.load())
    async with app.run_test() as pilot:
        await pilot.pause(5)
    print("ok: the terminal opens")


asyncio.run(main())
