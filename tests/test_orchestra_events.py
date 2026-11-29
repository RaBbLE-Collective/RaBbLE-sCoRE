"""The engine/face event contract (orchestra/events.py): every event round-trips
through JSON, which is what fixture replay and `python -m orchestra.probe` rely on.
Run: server/.venv/bin/python -m pytest tests"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from orchestra import events as ev  # noqa: E402

SAMPLES = [
    ev.SessionStarted("s1", "opus", "/home/x"),
    ev.Capabilities(["compact", "endsession"], ["endsession"], [{"name": "notes", "status": "connected"}], ["p"], ["mcp x: failed"]),
    ev.Models([{"value": "fable", "label": "Fable 5.1", "family": "fable", "version": "5.1", "latest": False}]),
    ev.SessionResumed("s1"),
    ev.TextDelta(ev.LEAD, "hel"),
    ev.TextBlock("gobble", "found it"),
    ev.Thinking(ev.LEAD),
    ev.ThinkingText(ev.LEAD, "checking the reconnect path"),
    ev.Narration(ev.LEAD, "Reading `orchestra/events.py`", "tu1"),
    ev.ToolCall(ev.LEAD, "tu1", "Bash", {"command": "ls"}),
    ev.ToolResult(ev.LEAD, "tu1", True, "3 files"),
    ev.PermissionAsk("p1", ev.LEAD, "Bash", {"command": "rm x"}, title="Run rm?",
                     suggestions=[{"type": "addRules", "destination": "session"}]),
    ev.PermissionResolved("p1", "allow", "local:1000"),
    ev.UserSaid("local:1000", "hello", "rabble-tui"),
    ev.OrganStarted("gobble", "tu2", "t1", "map the beam reconnect"),
    ev.OrganProgress("gobble", "t1", {"tokens": 10}, "Grep"),
    ev.OrganDone("gobble", "t1", "completed", "it lives in beam.py"),
    ev.Usage(1200, 0.01, 4.5),
    ev.RateLimited("warning", 1761400000.0),
    ev.EntropyChanged(0.55, "ELEVATED", "strict", "context compacted"),
    ev.ModelUsed("claude-opus-5-5"),
    ev.TurnDone("end_turn", "background"),
    ev.Error("boom"),
]


def test_every_event_kind_has_a_sample():
    assert {type(e).kind for e in SAMPLES} == set(ev._KINDS)


@pytest.mark.parametrize("event", SAMPLES, ids=lambda e: e.kind)
def test_round_trip(event):
    line = event.to_json()
    assert "\n" not in line
    assert ev.from_json(line) == event


def test_type_tag_and_defaults():
    d = ev.TurnDone("end_turn").to_dict()
    assert d == {"type": "TurnDone", "stop_reason": "end_turn", "origin": "observer"}
    assert ev.PermissionAsk("p", ev.LEAD, "Edit", {}).suggestions == []


def test_unknown_keys_dropped_unknown_type_refused():
    assert ev.from_dict({"type": "Error", "text": "x", "gone": 1}) == ev.Error("x")
    with pytest.raises(ValueError):
        ev.from_dict({"type": "Nope"})


def test_events_are_frozen():
    with pytest.raises(AttributeError):
        ev.Error("x").text = "y"


def test_all_events_fixture_matches_samples():
    """tests/fixtures/orchestra/all-events.jsonl holds one line per event kind and is what the Rust
    contract test (tui/rabble-proto) parses. Regenerate it when events.py changes:
      python -c "import sys; sys.path[:0]=['.','tests']; from test_orchestra_events import SAMPLES; \
open('tests/fixtures/orchestra/all-events.jsonl','w').write(''.join(e.to_json()+chr(10) for e in SAMPLES))" """
    path = os.path.join(os.path.dirname(__file__), "fixtures", "orchestra", "all-events.jsonl")
    assert [ev.from_json(line) for line in open(path, encoding="utf-8")] == SAMPLES
    assert {type(e).kind for e in SAMPLES} == set(ev._KINDS)


def test_models_event_marks_the_newest_of_each_family():
    from orchestra.sdk_map import SdkMapper
    info = {"models": [
        {"value": "default", "displayName": "Default"},
        {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus 5.5"},
        {"value": "fable", "resolvedModel": "claude-fable-5-1", "displayName": "Fable 5.1"},
        {"value": "claude-fable-5-2", "resolvedModel": "claude-fable-5-2", "displayName": "Fable 5.2"},
        {"value": "claude-haiku-4-5-20251001", "resolvedModel": "claude-haiku-4-5-20251001", "displayName": "Haiku 4.5"},
        {"value": "haiku", "resolvedModel": "claude-haiku-5-5", "displayName": "Haiku 5.5"},
    ]}
    rows = {r["value"]: r for r in SdkMapper.models_event(info).models}
    assert "default" not in rows
    assert [v for v, r in rows.items() if r["latest"]] == ["opus", "claude-fable-5-2", "haiku"]
    assert rows["claude-haiku-4-5-20251001"]["version"] == "4.5"
    assert SdkMapper.models_event(None) is None and SdkMapper.models_event({"models": []}) is None
