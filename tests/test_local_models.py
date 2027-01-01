"""Local llama.cpp models and the choice of `claude` binary (orchestra/local_models.py)."""

import asyncio

import pytest

from orchestra import local_models as lm
from orchestra.backend import ClaudeCodeBackend
from orchestra.config import EngineConfig


def test_installed_claude_is_preferred_over_the_sdk_bundle(monkeypatch):
    monkeypatch.setenv("RABBLE_CLAUDE_CLI", "/opt/claude")
    assert lm.claude_cli() == "/opt/claude"


def test_a_local_model_is_pointed_at_this_machine(monkeypatch, tmp_path):
    monkeypatch.setenv("RABBLE_LOCAL_LLM_URL", "http://127.0.0.1:9999/")
    engine = EngineConfig(fallback_model="sonnet", env={"KEEP": "1"})
    options = ClaudeCodeBackend(tmp_path, model="local:qwen", engine=engine).options()
    assert options.model == "qwen"
    assert options.env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9999"
    assert options.env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "qwen"
    assert options.env["KEEP"] == "1"
    assert options.fallback_model is None


def test_a_cloud_model_keeps_the_real_address(tmp_path):
    options = ClaudeCodeBackend(tmp_path, model="opus").options()
    assert options.model == "opus"
    assert "ANTHROPIC_BASE_URL" not in options.env


def test_crossing_between_cloud_and_local_needs_a_new_session(tmp_path):
    backend = ClaudeCodeBackend(tmp_path, model="opus")
    with pytest.raises(ValueError, match="/clear"):
        asyncio.run(backend.set_model("local:qwen"))


def test_an_outside_server_that_is_down_is_neither_listed_nor_started(monkeypatch):
    monkeypatch.setenv("RABBLE_LOCAL_LLM_URL", "http://127.0.0.1:1")
    assert lm.picker_rows() == []
    with pytest.raises(RuntimeError, match="no local model server"):
        lm.ensure_server()


def test_models_are_listed_from_the_preset_before_the_server_runs(monkeypatch, tmp_path):
    preset = tmp_path / "config" / "RaBbLE" / "llama-models.ini"
    preset.parent.mkdir(parents=True)
    preset.write_text("; comment\n[*]\njinja = on\n[small]\nmodel = a.gguf\n")
    script = tmp_path / "spells" / "llama-router.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.delenv("RABBLE_LOCAL_LLM_URL", raising=False)
    monkeypatch.setattr(lm, "DEFAULT_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("RABBLE_LLAMA_ROUTER", str(script))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert [row["value"] for row in lm.picker_rows()] == ["local:auto", "local:small"]
    with pytest.raises(RuntimeError, match="did not start"):
        lm.ensure_server()


def test_a_local_session_starts_untrusted_whatever_was_saved(tmp_path):
    backend = ClaudeCodeBackend(tmp_path, model="local:qwen", permission_mode="auto", trust_override="trusted")
    assert (backend.permission_mode, backend.trust_profile()) == ("default", "strict")
    assert "PreToolUse" in backend.options().hooks
    cloud = ClaudeCodeBackend(tmp_path, model="opus", permission_mode="auto", trust_override="trusted")
    assert (cloud.permission_mode, cloud.trust_profile()) == ("auto", "trusted")
    assert "PreToolUse" not in cloud.options().hooks


def test_a_local_call_asks_even_where_an_allow_rule_would_pass_it(tmp_path):
    backend = ClaudeCodeBackend(tmp_path, model="local:qwen")

    def decision(tool, tool_input):
        call = {"tool_name": tool, "tool_input": tool_input}
        reply = asyncio.run(backend._on_local_tool(call, None, None))
        return reply.get("hookSpecificOutput", {}).get("permissionDecision")

    assert decision("Bash", {"command": "gh secret list"}) == "ask"
    assert decision("Write", {"file_path": str(tmp_path / "a")}) == "ask"
    assert decision("Read", {"file_path": "/etc/passwd"}) == "ask"
    assert decision("Read", {"file_path": str(tmp_path / ".env")}) == "ask"
    assert decision("Read", {"file_path": str(tmp_path / "notes.md")}) is None
    assert decision("Grep", {"pattern": "x"}) is None
    backend.set_trust("standard")   # the Observer loosened it by hand
    assert decision("Bash", {"command": "ls"}) is None
