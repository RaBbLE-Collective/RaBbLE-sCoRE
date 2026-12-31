"""Local models for the harness: which `claude` binary drives a session, and how a session is
pointed at a llama.cpp `llama-server` on this machine instead of Anthropic.

A local model is written `local:<preset>` in `/model`, where <preset> is a model name the server
lists on GET /v1/models. llama-server speaks Anthropic's Messages API (/v1/messages), so Claude
Code drives it unchanged once ANTHROPIC_BASE_URL points at it. That address is read when the
`claude` process starts, so moving between cloud and local needs a new session (`/clear`); moving
between two local presets does not (the router loads the other model).

Env:
  RABBLE_CLAUDE_CLI    path of the `claude` binary to drive (default: the installed one)
  RABBLE_LOCAL_LLM_URL llama-server origin (default http://127.0.0.1:8080)
"""

import json
import os
import shutil
import urllib.request
from pathlib import Path

PREFIX = "local:"
DEFAULT_URL = "http://127.0.0.1:8080"
# The built-in tools a local session is given. Claude Code otherwise sends every built-in, plugin and
# MCP tool with each request (175 tools, about 70 000 tokens here), which overflows a local context.
TOOLS = ["Bash", "Read", "Edit", "Write", "Glob", "Grep", "TodoWrite", "AskUserQuestion"]
# seconds to wait for the model list: the server is on loopback, and a session must not stall on it
LIST_TIMEOUT_S = 0.5


def claude_cli() -> str | None:
    """The installed Claude Code, which updates itself. The Agent SDK otherwise runs the copy bundled
    in its wheel, which is as old as the pinned SDK and so does not know newer models.
    None (nothing installed) leaves the SDK on that bundled copy."""
    override = os.environ.get("RABBLE_CLAUDE_CLI")
    if override:
        return override
    on_path = shutil.which("claude")
    if on_path:
        return on_path
    # a systemd user unit's PATH often lacks ~/.local/bin, where the native installer puts it
    native = Path.home() / ".local" / "bin" / "claude"
    return str(native) if native.is_file() else None


def server_url() -> str:
    return os.environ.get("RABBLE_LOCAL_LLM_URL", DEFAULT_URL).rstrip("/")


def is_local(model: str | None) -> bool:
    return bool(model) and model.startswith(PREFIX)


def wire_name(model: str | None) -> str | None:
    """The model name to hand Claude Code: the preset for a local model, else the value unchanged."""
    return model[len(PREFIX):] if is_local(model) else model


def session_env(model: str) -> dict[str, str]:
    """Environment that points one `claude` process at the local server."""
    name = wire_name(model)
    return {
        "ANTHROPIC_BASE_URL": server_url(),
        # a placeholder: llama-server checks no key, and setting it keeps the real login off this address
        "ANTHROPIC_AUTH_TOKEN": "local",
        "ANTHROPIC_API_KEY": "",
        # Claude Code calls the tiers by name for side work (titles, organs): all of them stay local
        "ANTHROPIC_DEFAULT_OPUS_MODEL": name,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": name,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": name,
        "CLAUDE_CODE_SUBAGENT_MODEL": name,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",   # no telemetry or update calls from a local session
        # Anthropic-only message features that local chat templates refuse (llama-server answers 500):
        "ENABLE_TOOL_SEARCH": "false",                     # tool search sends `tool_reference` blocks
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",     # beta fields a non-Anthropic server does not know
    }


def picker_rows() -> list[dict]:
    """`/model` rows for what the local server offers now; empty when it is not running."""
    try:
        with urllib.request.urlopen(f"{server_url()}/v1/models", timeout=LIST_TIMEOUT_S) as reply:
            listed = json.load(reply)["data"]
        names = [str(entry["id"]) for entry in listed]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    rows = []
    for name in names:
        # `latest` keeps the row on the picker's first screen
        rows.append({"value": PREFIX + name, "label": f"local {name}", "family": None, "version": None, "latest": True})
    return rows
