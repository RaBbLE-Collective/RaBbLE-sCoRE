"""Local models for the harness: which `claude` binary drives a session, and how a session is
pointed at a llama.cpp `llama-server` on this machine instead of Anthropic.

A local model is written `local:<preset>` in `/model`, where <preset> is a model name the server
lists on GET /v1/models. llama-server speaks Anthropic's Messages API (/v1/messages), so Claude
Code drives it unchanged once ANTHROPIC_BASE_URL points at it. That address is read when the
`claude` process starts, so moving between cloud and local needs a new session (`/clear`); moving
between two local presets does not (the router loads the other model).

The server is RaBbLE-OS's `spells/llama-router.sh`. The engine starts it when a local session opens
and it is not already answering, and leaves it running for later sessions: an idle model is
unloaded by the server itself, so what stays behind holds no GPU memory.

Env:
  RABBLE_CLAUDE_CLI    path of the `claude` binary to drive (default: the installed one)
  RABBLE_LOCAL_LLM_URL llama-server origin (default http://127.0.0.1:8080). Set it, and the
                       engine only connects: it never starts a server of its own
  RABBLE_LLAMA_ROUTER  path of llama-router.sh (default: RaBbLE-OS beside this repo)
"""

import configparser
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

PREFIX = "local:"
DEFAULT_URL = "http://127.0.0.1:8080"
# The built-in tools a local session is given. Claude Code otherwise sends every built-in, plugin and
# MCP tool with each request (175 tools, about 70 000 tokens here), which overflows a local context.
TOOLS = ["Bash", "Read", "Edit", "Write", "Glob", "Grep", "TodoWrite", "AskUserQuestion"]
# seconds to wait for the model list: the server is on loopback, and a session must not stall on it
LIST_TIMEOUT_S = 0.5
# seconds a server started here may take to answer (it lists models before loading any)
START_TIMEOUT_S = 30
START_POLL_S = 0.25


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


def default_model(model: str | None, has_local_harness: bool) -> str | None:
    """The model a new session opens on. With no Claude Code and no API key there is nothing in the
    cloud to talk to, so a cloud name (or none) becomes the routed local model."""
    if is_local(model) or not has_local_harness or claude_cli() or os.environ.get("ANTHROPIC_API_KEY"):
        return model
    return PREFIX + "auto"


def server_url() -> str:
    """Base URL of the local model server, without a trailing slash."""
    return os.environ.get("RABBLE_LOCAL_LLM_URL", DEFAULT_URL).rstrip("/")


def is_local(model: str | None) -> bool:
    """True for a model name that means a model on this machine."""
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


def router_script() -> Path | None:
    """The script that serves the local models, or None when this machine does not have it."""
    override = os.environ.get("RABBLE_LLAMA_ROUTER")
    # parents[2] is the Collective root: <root>/RaBbLE-sCoRE/orchestra/local_models.py
    script = Path(override) if override else Path(__file__).resolve().parents[2] / "RaBbLE-OS" / "spells" / "llama-router.sh"
    return script if script.is_file() else None


def preset_names() -> list[str]:
    """Model names in the router's preset file, for listing them before the server is running."""
    script = router_script()
    if script is None:
        return []
    preset = configparser.ConfigParser(comment_prefixes=(";", "#"), interpolation=None)
    try:
        preset.read(script.resolve().parent.parent / "config" / "RaBbLE" / "llama-models.ini")
    except configparser.Error:
        return []
    # "*" holds the settings every model shares, so it is not a model
    return [name for name in preset.sections() if name != "*"]


def served_names() -> list[str] | None:
    """Model names the server offers now; None when nothing answers."""
    try:
        with urllib.request.urlopen(f"{server_url()}/v1/models", timeout=LIST_TIMEOUT_S) as reply:
            return [str(entry["id"]) for entry in json.load(reply)["data"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def log_path() -> Path:
    """Where the model server started by the engine writes its output."""
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "RaBbLE" / "llama-router.log"


def ensure_server() -> None:
    """Start the local model server unless one is answering, and wait for it.
    Blocks up to START_TIMEOUT_S, so call it off the event loop. Raises RuntimeError saying why."""
    if served_names() is not None:
        return
    if os.environ.get("RABBLE_LOCAL_LLM_URL"):
        raise RuntimeError(f"no local model server answers at {server_url()}")
    script = router_script()
    if script is None:
        raise RuntimeError("llama-router.sh not found: set RABBLE_LLAMA_ROUTER to its path")
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as sink:
        # its own process group, so ending this session or pressing Ctrl-C leaves it serving others
        server = subprocess.Popen([str(script)], stdin=subprocess.DEVNULL, stdout=sink,
                                  stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if served_names() is not None:
            return
        if server.poll() is not None:
            break
        time.sleep(START_POLL_S)
    raise RuntimeError(f"the local model server did not start: see {log}")


def picker_rows() -> list[dict]:
    """`/model` rows for the local models: what the server offers, else what it would be started with."""
    names = served_names()
    if names is None:
        # an outside server that is down cannot be started from here, so offer nothing
        names = [] if os.environ.get("RABBLE_LOCAL_LLM_URL") else preset_names()
    rows = []
    if names:
        rows.append({"value": PREFIX + "auto", "label": "local auto (small to big)", "family": None,
                     "version": None, "latest": True})
    for name in names:
        # `latest` keeps the row on the picker's first screen
        rows.append({"value": PREFIX + name, "label": f"local {name}", "family": None, "version": None, "latest": True})
    return rows
