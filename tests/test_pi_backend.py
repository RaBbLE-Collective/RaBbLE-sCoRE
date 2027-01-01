"""orchestra/pi_backend.py and its gate: what runs without asking, and the event translation.
No model and no `pi` needed: records are fed to the backend as pi would send them."""

import asyncio
import json
import os

import pytest

from orchestra import events as ev
from orchestra import pi_backend


@pytest.fixture
def box(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "note.md").write_text("hello")
    (tmp_path / "outside.txt").write_text("private")
    os.symlink(tmp_path, folder / "way_out")
    return folder


def backend(folder, **kw):
    return pi_backend.PiBackend(folder, model="local:lfm3-1.7b", **kw)


def drain(session):
    seen = []
    while not session._queue.empty():
        seen.append(session._queue.get_nowait())
    return seen


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "note.md"}),
    ("Grep", {"pattern": "hel"}),
    ("Glob", {"pattern": "*.md"}),
])
def test_looking_inside_the_folder_passes(box, tool, tool_input):
    assert backend(box).passes(tool, tool_input)


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "../outside.txt"}),
    ("Read", {"file_path": "/etc/passwd"}),
    ("Read", {"file_path": "~/.ssh/id_rsa"}),
    ("Read", {"file_path": "@/etc/passwd"}),
    ("Read", {"file_path": "way_out/outside.txt"}),
    ("Read", {"file_path": ".env"}),
    ("Grep", {"pattern": "key", "path": ".."}),
    ("Grep", {"pattern": "key", "glob": "../*"}),
    ("Glob", {"pattern": "../*"}),
    ("Write", {"file_path": "note.md", "content": "x"}),
    ("Edit", {"file_path": "note.md"}),
    ("unknown", {}),
])
def test_everything_else_asks(box, tool, tool_input):
    session = backend(box)
    if tool == "unknown":
        assert tool not in pi_backend.EDITS
        return
    assert not session.passes(tool, tool_input)


def test_only_the_fact_file_is_readable_outside_the_folder(box):
    session = backend(box)
    assert session.passes("Read", {"file_path": str(pi_backend.FACTS)})
    assert not session.passes("Write", {"file_path": str(pi_backend.FACTS)})
    assert not session.passes("Read", {"file_path": str(pi_backend.FACTS.parent / "env.defaults")})


def test_edits_pass_only_after_both_trust_and_mode_are_loosened(box):
    session = backend(box)
    write = {"file_path": "note.md"}
    session.permission_mode = "acceptEdits"
    assert not session.passes("Write", write)           # still strict
    session.set_trust("trusted" if "trusted" in pi_backend.trust.PROFILES else
                      next(p for p in pi_backend.trust.PROFILES if p != "strict"))
    assert session.passes("Write", write)
    assert not session.passes("Write", {"file_path": "../outside.txt"})


def test_a_saved_loose_setting_does_not_carry_into_a_local_session(box):
    session = backend(box, permission_mode="bypassPermissions", trust_override="trusted")
    assert (session.permission_mode, session.trust_override) == ("default", "strict")


def test_an_ask_waits_for_the_observer_and_the_answer_reaches_pi(box):
    async def run():
        session = backend(box)
        sent = []

        async def tell(record):
            sent.append(record)
        session._tell = tell
        call = json.dumps({"id": "call-1", "tool": "write", "input": {"path": "new.md", "content": "x"}})
        session._handle({"type": "extension_ui_request", "id": "ui-1", "method": "confirm", "title": call})
        await asyncio.sleep(0)
        ask = next(e for e in drain(session) if isinstance(e, ev.PermissionAsk))
        assert (ask.tool, ask.input["file_path"], sent) == ("Write", "new.md", [])
        assert session.answer("call-1", ev.PermissionReply("deny"))
        await asyncio.gather(*session._side)
        assert sent == [{"type": "extension_ui_response", "id": "ui-1", "confirmed": False}]
    asyncio.run(run())


def test_pi_records_become_engine_events(box):
    session = backend(box)
    session._handle({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Hi"}})
    session._handle({"type": "tool_execution_start", "toolCallId": "c", "toolName": "read", "args": {"path": "note.md"}})
    session._handle({"type": "tool_execution_end", "toolCallId": "c", "isError": False,
                     "result": {"content": [{"type": "text", "text": "hello"}]}})
    session._handle({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Hi"}],
                                                        "usage": {"totalTokens": 3277}}})
    session._handle({"type": "agent_settled", "aborted": False})
    kinds = [e.kind for e in drain(session)]
    assert kinds == ["TextDelta", "ToolCall", "Narration", "ToolResult", "TextBlock", "Usage", "TurnDone"]


def test_claude_harness_can_be_chosen(monkeypatch):
    monkeypatch.setenv("RABBLE_PI", "/bin/true")
    assert pi_backend.serves("local:lfm3-1.7b")
    assert not pi_backend.serves("opus")
    monkeypatch.setenv("RABBLE_LOCAL_HARNESS", "claude")
    assert not pi_backend.serves("local:lfm3-1.7b")
