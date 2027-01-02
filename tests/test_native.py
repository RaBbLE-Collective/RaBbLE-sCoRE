"""orchestra/native.py: rabble's own loop and its tools. No model server: replies are handed to it."""

import asyncio
import os

import pytest

from orchestra import events as ev
from orchestra import native
from orchestra import pi_backend


@pytest.fixture
def box(tmp_path):
    """A working folder with a way out of it and a private file in it."""
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "note.md").write_text("alpha\nbeta\n")
    (folder / ".env").write_text("TOKEN=beta")
    (tmp_path / "outside.txt").write_text("beta private")
    with pytest.MonkeyPatch.context():
        try:
            os.symlink(tmp_path / "outside.txt", folder / "way_out")
        except OSError:
            pass   # Windows without the right to make links
    return folder


def run(box, replies, answer="allow_once"):
    """One turn with canned model replies; returns the events and the conversation."""
    session = native.NativeBackend(box, model="local:lfm3")
    queue = list(replies)

    async def ask_model():
        return queue.pop(0)

    session._ask_model = ask_model
    seen = []

    async def turn():
        await session.send("go")
        while True:
            event = await session._queue.get()
            seen.append(event)
            if isinstance(event, ev.PermissionAsk):
                session.answer(event.id, ev.PermissionReply(answer, ""))
            if isinstance(event, ev.TurnDone):
                return

    asyncio.run(asyncio.wait_for(turn(), 20))
    return seen, session._messages


def calls(name, arguments):
    """A model reply that calls one tool."""
    return {"content": "", "tool_calls": [{"id": "c", "name": name, "arguments": arguments}], "tokens": None}


DONE = {"content": "done", "tool_calls": [], "tokens": None}


def test_a_search_does_not_reach_private_or_outside_files(box):
    assert native.run_file_tool("grep", {"pattern": "beta"}, str(box)) == "note.md:2: beta"


def test_edit_needs_exactly_one_match_and_keeps_line_endings(box):
    (box / "w.txt").write_bytes(b"one\r\ntwo\r\n")
    native.run_file_tool("edit", {"path": "w.txt", "old": "one\ntwo", "new": "1\n2"}, str(box))
    assert (box / "w.txt").read_bytes() == b"1\r\n2\r\n"
    with pytest.raises(ValueError):
        native.run_file_tool("edit", {"path": "note.md", "old": "a", "new": "b"}, str(box))


def test_reading_runs_unasked_and_the_result_reaches_the_model(box):
    seen, messages = run(box, [calls("read", '{"path": "note.md"}'), DONE])
    assert not [e for e in seen if isinstance(e, ev.PermissionAsk)]
    assert [m for m in messages if m["role"] == "tool"][0]["content"] == "alpha\nbeta"


def test_a_declined_command_does_not_run(box):
    seen, messages = run(box, [calls("bash", '{"command": "echo x > made"}'), DONE], answer="deny")
    assert not (box / "made").exists()
    assert [m for m in messages if m["role"] == "tool"][0]["content"] == native.DECLINED


def test_an_approved_command_runs(box):
    run(box, [calls("bash", '{"command": "echo x > made"}'), DONE])
    assert (box / "made").exists()


def test_bad_arguments_and_unknown_tools_are_told_to_the_model(box):
    _, messages = run(box, [calls("read", "{oops"), calls("teleport", "{}"), DONE])
    results = [m["content"] for m in messages if m["role"] == "tool"]
    assert all(text.startswith("Error") for text in results)


def test_going_round_in_circles_is_stopped(box):
    seen, messages = run(box, [calls("ls", "{}")] * native.MAX_SAME_CALL)
    assert [e for e in seen if isinstance(e, ev.Error)]
    asked = [m for m in messages if m.get("tool_calls")]
    assert len(asked) == len([m for m in messages if m["role"] == "tool"])   # no call left open


def test_an_interrupted_call_gets_a_result():
    messages = [{"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
                {"role": "tool", "tool_call_id": "a", "content": "ok"}]
    native.close_calls(messages)
    assert messages[-1]["tool_call_id"] == "b"


def test_trimming_empties_old_results_before_dropping_turns():
    system = {"role": "system", "content": "s"}
    turn = [{"role": "user", "content": "q"}, {"role": "tool", "content": "x" * 4000}]
    trimmed = native.trim([system] + turn * 4, budget=2600)
    assert trimmed[0] == system
    assert trimmed[2]["content"] == native.CLEARED
    assert trimmed[-1]["content"] == "x" * 4000


def test_our_loop_serves_when_pi_is_missing(monkeypatch, box):
    monkeypatch.setattr(pi_backend, "pi_program", lambda: None)
    assert isinstance(pi_backend.session(box, model="local:lfm3"), native.NativeBackend)


def test_a_reply_cut_off_at_the_limit_is_reported_by_stream(monkeypatch):
    """finish_reason "length" must reach the loop, or a model that ran out of room looks finished."""
    import io
    import json
    import threading

    lines = [{"choices": [{"delta": {"reasoning_content": "hmm"}}]},
             {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    body = b"".join(b"data: " + json.dumps(line).encode() + b"\n" for line in lines)

    class Reply(io.BytesIO):
        status = 200

    class Connection:
        """Stands in for the model server: accepts the request and plays the lines back."""
        sock = None

        def __init__(self, *_, **__):
            pass

        def request(self, *_):
            pass

        def getresponse(self):
            return Reply(body)

        def close(self):
            pass

    monkeypatch.setattr(native.http.client, "HTTPConnection", Connection)
    reply = native.stream("http://127.0.0.1:1", {}, lambda *_: None, threading.Event(), [])
    assert reply["cut_off"] and not reply["tool_calls"]
