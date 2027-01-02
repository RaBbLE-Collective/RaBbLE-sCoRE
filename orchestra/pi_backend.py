"""A local model driven by `pi` (MIT, github.com/earendil-works/pi) instead of Claude Code.

`pi` is a small agent loop with a short prompt, which small local models follow far better than
Claude Code's (S390 benchmarks: RaBbLE-Grimoire/RaBbLE-sCoRE/benchmarks/S390). This backend runs
`pi --mode rpc` as a child, speaks its JSON lines on stdin and stdout, and turns them into the same
engine events the Claude backend emits, so the terminal does not know the difference.

Untrusted by default, as every local session is: `pi_gate/rabble_gate.ts` sends each tool call here
before it runs, and a shell command always waits for the Observer. Not supported yet: resume, Crew, MCP.

With the model `local:auto`, router.py picks a model for each message and `pi` switches to it,
keeping one conversation.

Env:
  RABBLE_PI              path of the `pi` program (default: PATH, then the user install)
  RABBLE_LOCAL_HARNESS   `claude` keeps local models on Claude Code; default `pi` when pi is found
"""

import asyncio
import contextlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from . import events as ev
from . import local_models
from . import narrate
from . import router
from . import trust
from .backend import _Queued
from .entropy import Entropy

GATE = Path(__file__).resolve().parent / "pi_gate" / "rabble_gate.ts"
GATE_READY = "rabble-gate-ready"
# tokens: the context each local preset is served with is at least this (llama-models.ini)
CONTEXT_TOKENS = 32768
REPLY_TOKENS = 4096
# preset names that can read pictures: the vision builds carry one of these
SEES_IMAGES = ("-vl", "muse")
# preset names whose chat template takes Qwen's enable_thinking switch. pi sends that switch only
# for a model marked "reasoning" under thinkingFormat "qwen-chat-template"; unmarked, nothing is
# sent and Qwen thinks without limit (S392: the sort task ended at the reply cap every time)
THINKS_QWEN_STYLE = ("qwen",)
# pi's thinking level for a session. "off": on the S392 sort task (5 tries each) thinking off was
# right as often as thinking with a 1,024-token budget (mean 2.6 against 2.4 of 6) in 18 to 32 s
# against 52 to 158 s; unbounded thinking never finished. Qwen 4's template also takes reasoning_effort
# low, high and xhigh; not yet measured here.
THINKING_LEVEL = "off"
# seconds for pi to start and for the gate to report
START_TIMEOUT_S = 30
# bytes: one JSON line can carry a whole tool result
LINE_LIMIT = 64 * 1024 * 1024
TOOLS = "read,grep,find,ls,edit,write,bash"
# seconds for pi to confirm a model switch before the message is sent anyway
SWITCH_TIMEOUT_S = 10
# facts about RaBbLE, read when asked rather than carried in every prompt (server/facts.md)
FACTS = Path(__file__).resolve().parent.parent / "server" / "facts.md"
# Worded narrowly: small models read the facts file for ordinary questions about the Observer's own files
ABOUT_LINE = (f"You are RaBbLE, made by Mark McConachie. Only when asked who you are, or about the RaBbLE Collective "
              f"and its parts, read {FACTS} and answer from it; never invent such facts. It says nothing about the "
              "Observer's files: for those, look in the working folder. Stop when the answer is given: "
              "no closing offer or follow-up question.")
# pi's tool names as the face and the trust rules know them (Claude Code's names)
NAMES = {"read": "Read", "grep": "Grep", "find": "Glob", "ls": "Glob", "edit": "Edit", "write": "Write", "bash": "Bash"}
EDITS = {"Edit", "Write"}


def pi_program() -> str | None:
    """Path of the `pi` program, or None when it is not installed."""
    override = os.environ.get("RABBLE_PI")
    if override:
        return override
    on_path = shutil.which("pi")
    if on_path:
        return on_path
    user_install = Path.home() / ".local" / "share" / "RaBbLE" / "pi" / "node_modules" / ".bin" / "pi"
    return str(user_install) if user_install.is_file() else None


def pi_command() -> list[str]:
    """The words that start `pi`. A .js file is run by `node` itself: on Windows the installed
    wrapper is a .cmd file, which would pass our arguments through the command shell."""
    program = pi_program()
    if program.endswith(".js"):
        return [shutil.which("node") or "node", program]
    return [program]


def serves(model: str | None) -> bool:
    """True when a session for this model runs on a local loop (pi or our own), not on Claude Code."""
    return local_models.is_local(model) and os.environ.get("RABBLE_LOCAL_HARNESS") != "claude"


def session(cwd: str | Path, *, model: str, entropy: Entropy | None = None) -> "PiBackend":
    """A local session on the chosen loop: `pi` when it is installed, unless RABBLE_LOCAL_HARNESS
    is `rabble`; our own loop (native.py) otherwise."""
    if os.environ.get("RABBLE_LOCAL_HARNESS") == "rabble" or pi_program() is None:
        from . import native   # imported here: native builds on this module
        return native.NativeBackend(cwd, model=model, entropy=entropy)
    return PiBackend(cwd, model=model, entropy=entropy)


def claude_shape(tool: str, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """pi's call under the names the rest of the engine reads: `path` becomes `file_path`."""
    shaped = dict(tool_input)
    name = NAMES.get(tool, tool)
    if name in ("Read", "Edit", "Write") and "path" in shaped:
        shaped["file_path"] = shaped.pop("path")
    return name, shaped


def inside(path: str, cwd: str) -> bool:
    """Whether a tool path stays in the working folder, symlinks followed."""
    # pi expands `~` and strips a leading `@` itself, after this check, so neither counts as inside
    if path.startswith(("~", "@")):
        return False
    root = Path(cwd).resolve()
    return (root / path).resolve().is_relative_to(root)


class _Asks:
    """Questions waiting on the Observer; the server reads `pending` to replay them to a new face."""

    def __init__(self):
        """Start with no question waiting."""
        self.waiting: dict[str, asyncio.Future] = {}

    @property
    def pending(self) -> list[str]:
        """Ids of the questions still unanswered."""
        return list(self.waiting)


class PiBackend(_Queued):
    def __init__(self, cwd: str | Path, *, model: str, permission_mode: str | None = None,
                 trust_override: str | None = None, entropy: Entropy | None = None):
        """Set up a session in `cwd` for one local model; nothing starts until start()."""
        super().__init__()
        self.cwd = str(cwd)
        self.model = model
        self.local = True
        # as ClaudeCodeBackend does: every local session starts untrusted, whatever was saved;
        # /mode and /trust can loosen it once it is running
        self.permission_mode = "default"
        self.trust_override = "strict"
        self.entropy = entropy or Entropy(model)
        self.end_requested = False
        self.permissions = _Asks()
        self.session_id = "pi-" + uuid.uuid4().hex[:12]
        self._process: asyncio.subprocess.Process | None = None
        self._pump: asyncio.Task | None = None
        self._ready = asyncio.Event()
        self._busy = False
        self._thinking = False
        self._allowed_tools: set[str] = set()   # "allow for session", inside the folder only
        self._side: set[asyncio.Task] = set()
        self._routes = router.config() if model == router.AUTO else None   # None: one model, no routing
        self._tier: str | None = None                                      # the last message's tier
        self._switched: asyncio.Future | None = None                       # waiting for pi to change model

    # ── start and stop ──────────────────────────────────────────────────────
    def _write_config(self) -> Path:
        """pi's model list, kept in our own folder so the user's ~/.pi is never touched."""
        state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        folder = Path(state) / "RaBbLE" / "pi-agent"
        folder.mkdir(parents=True, exist_ok=True)
        names = local_models.served_names() or local_models.preset_names()
        entries = []
        for name in names:
            entry = {"id": name, "name": name, "contextWindow": CONTEXT_TOKENS, "maxTokens": REPLY_TOKENS,
                     "input": ["text", "image"] if any(mark in name for mark in SEES_IMAGES) else ["text"]}
            if name.startswith(THINKS_QWEN_STYLE):
                entry["reasoning"] = True
            entries.append(entry)
        # thinkingFormat applies only to the entries marked "reasoning" above
        compat = {"supportsDeveloperRole": False, "thinkingFormat": "qwen-chat-template"}
        provider = {"baseUrl": local_models.server_url() + "/v1", "api": "openai-completions", "apiKey": "none",
                    "compat": compat, "models": entries}
        (folder / "models.json").write_text(json.dumps({"providers": {"local": provider}}, indent=1))
        return folder

    def command(self) -> list[str]:
        """The `pi` command line: RPC mode, our gate as its only extension, file tools only."""
        return [*pi_command(), "--mode", "rpc", "--no-session", "--provider", "local",
                "--model", self._first_model(), "--tools", TOOLS,
                "--no-extensions", "-e", str(GATE), "--no-skills", "--no-context-files", "--no-prompt-templates",
                "--thinking", THINKING_LEVEL, "--append-system-prompt", ABOUT_LINE]

    def _first_model(self) -> str:
        """The preset `pi` starts on; a routed session starts on its chat model."""
        return self._routes["chat"] if self._routes else local_models.wire_name(self.model)

    async def start(self) -> None:
        """Start the model server and `pi`; raises if the gate does not report in START_TIMEOUT_S."""
        await asyncio.to_thread(local_models.ensure_server)
        if self._routes:
            await asyncio.to_thread(router.start_front, self._routes["front"])
        folder = await asyncio.to_thread(self._write_config)
        env = dict(os.environ, PI_CODING_AGENT_DIR=str(folder), PI_OFFLINE="1")   # no version or catalogue calls
        self._process = await asyncio.create_subprocess_exec(
            *self.command(), cwd=self.cwd, env=env, limit=LINE_LIMIT, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        self._pump = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._ready.wait(), START_TIMEOUT_S)
        except TimeoutError:
            await self.close()
            raise RuntimeError("pi did not load the permission gate, so the session was not started") from None
        self._announce()

    def _announce(self) -> None:
        """Tell the face what was started: models, session id and entropy."""
        name = self._first_model()
        rows = local_models.picker_rows()
        rows += [{"value": alias, "label": alias, "family": alias, "version": None, "latest": True}
                 for alias in ("opus", "sonnet", "haiku")]
        self.emit(ev.Models(rows))
        self.emit(ev.Capabilities(slash_commands=[], skills=[], mcp=[], plugins=[], problems=[]))
        self.entropy.observe_model(name)
        self.emit(ev.SessionStarted(self.session_id, name, self.cwd))
        self.emit(ev.ModelUsed(name))
        self._report_entropy()

    def _report_entropy(self) -> None:
        """Send the session's current entropy score to the face."""
        entropy = self.entropy
        self.emit(ev.EntropyChanged(entropy.score, entropy.band, entropy.trust, "", entropy.capability(),
                                    entropy.capabilities(), entropy.local, entropy.base_capability, entropy.stability))

    async def close(self) -> None:
        """Refuse open asks, stop `pi` (killed after 5 seconds) and end the event stream."""
        self._deny_all()
        process = self._process
        if process and process.returncode is None:
            process.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 5)
            if process.returncode is None:
                process.kill()
        if self._pump:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._pump
        self._finish()

    # ── the face's calls ────────────────────────────────────────────────────
    async def _tell(self, record: dict[str, Any]) -> None:
        """Write one JSON record to `pi`; raises RuntimeError once it has exited."""
        if not self._process or self._process.returncode is not None:
            raise RuntimeError("the pi session has ended")
        self._process.stdin.write((json.dumps(record) + "\n").encode())
        await self._process.stdin.drain()

    async def send(self, text: str) -> None:
        """Give `pi` what the Observer typed; during a turn it is queued to steer it."""
        if self._routes and not self._busy:   # a message said mid-turn stays with the model at work
            text = await self._route(text)
        record: dict[str, Any] = {"type": "prompt", "message": text}
        if self._busy:   # said while it is working: delivered after the current step
            record["streamingBehavior"] = "steer"
        self._busy = True
        await self._tell(record)

    async def _route(self, text: str) -> str:
        """Pick this message's model and switch `pi` to it. Returns the message without any !tier."""
        tier, text, decided_by = await asyncio.to_thread(router.choose, text, self._tier, self._routes)
        self._tier = tier
        model = self._routes[tier]
        failure = await self._switch(model)
        if failure:
            self.emit(ev.Error(f"could not switch to {model}: {failure}"))
        else:
            self.emit(ev.ModelUsed(model))
            self.emit(ev.Narration(ev.LEAD, f"{tier}: {model} (chosen by {decided_by})"))
        return text

    async def _switch(self, model: str) -> str | None:
        """Tell `pi` to change model; None once it has, else why not."""
        self._switched = asyncio.get_running_loop().create_future()
        await self._tell({"type": "set_model", "provider": "local", "modelId": model})
        try:
            return await asyncio.wait_for(self._switched, SWITCH_TIMEOUT_S)
        except TimeoutError:
            return "pi did not confirm the switch"

    async def interrupt(self) -> None:
        """Refuse open asks, drop queued messages and abort the turn."""
        self._deny_all()
        await self._tell({"type": "clear_queue"})
        await self._tell({"type": "abort"})

    def answer(self, ask_id: str, reply: ev.PermissionReply) -> bool:
        """Deliver the Observer's answer; False when that question is not waiting."""
        future = self.permissions.waiting.get(ask_id)
        if future is None or future.done():
            return False
        future.set_result(reply)
        return True

    async def set_model(self, model: str | None) -> None:
        """Switch to another local model in the same session."""
        if not local_models.is_local(model):
            raise ValueError("switching between cloud and local models takes a new session: /clear")
        self._routes = router.config() if model == router.AUTO else None
        self._tier = None
        if not self._routes:
            await self._tell({"type": "set_model", "provider": "local", "modelId": local_models.wire_name(model)})
        self.model = model

    async def set_permission_mode(self, mode: str) -> None:
        """Change the mode that passes() reads."""
        self.permission_mode = mode

    def set_trust(self, profile: str | None) -> None:
        """Change the trust profile; None goes back to what entropy earns."""
        self.trust_override = profile

    async def stop_task(self, task_id: str) -> None:
        """pi has no background tasks."""

    def trust_profile(self) -> str:
        """The trust profile in force: the override, else the entropy score's."""
        return self.trust_override if self.trust_override in trust.PROFILES else self.entropy.trust

    # ── permissions ─────────────────────────────────────────────────────────
    def passes(self, tool: str, tool_input: dict[str, Any]) -> bool:
        """Whether a call runs without asking. Looking inside the folder does; an edit does only
        once the Observer has loosened both trust and mode, or allowed that tool for the session.
        Nothing outside the folder ever passes."""
        if tool == "Bash":   # a command cannot be judged by its path, in any mode or trust: always ask
            return False
        path = str(tool_input.get("file_path") or tool_input.get("path") or ".")
        if tool == "Read" and path == str(FACTS):   # the one file outside the folder it may read unasked
            return True
        if not inside(path, self.cwd):
            return False
        # a search pattern can climb out of the folder even when the path does not
        patterns = [str(tool_input.get("glob") or "")]
        if tool == "Glob":
            patterns.append(str(tool_input.get("pattern") or ""))
        if any(".." in pattern or pattern.startswith("/") for pattern in patterns):
            return False
        if tool not in EDITS:
            absolute = str((Path(self.cwd) / path).resolve())   # the trust rules get a full path
            looked_at = dict(tool_input, file_path=absolute, path=absolute)
            return not trust.local_must_ask(tool, looked_at, self.cwd) and not trust.SENSITIVE_PATH.search(absolute)
        if tool in self._allowed_tools:
            return True
        return self.trust_profile() != "strict" and self.permission_mode in ("acceptEdits", "bypassPermissions")

    async def _decide(self, request_id: str, call: dict[str, Any]) -> None:
        """Answer one gate question, asking the Observer unless the call passes on its own."""
        tool, tool_input = claude_shape(call["tool"], call.get("input") or {})
        approved = await self._permit(str(call.get("id") or request_id), tool, tool_input)
        with contextlib.suppress(RuntimeError, ConnectionError):
            await self._tell({"type": "extension_ui_response", "id": request_id, "confirmed": approved})

    async def _permit(self, ask_id: str, tool: str, tool_input: dict[str, Any]) -> bool:
        """Whether one call may run: by itself when harmless, else by the Observer's answer."""
        if self.passes(tool, tool_input):
            return True
        future = asyncio.get_running_loop().create_future()
        self.permissions.waiting[ask_id] = future
        self.emit(ev.PermissionAsk(ask_id, ev.LEAD, tool, tool_input, description="local model, untrusted session"))
        self.emit(ev.Narration(ev.LEAD, narrate.permission(tool)))
        try:
            reply: ev.PermissionReply = await future
        finally:
            self.permissions.waiting.pop(ask_id, None)
        approved = reply.decision != "deny"
        if reply.decision == "allow_session" and tool != "Bash":
            self._allowed_tools.add(tool)
        return approved

    def _deny_all(self) -> None:
        """Refuse every open question, so nothing is left waiting."""
        for future in list(self.permissions.waiting.values()):
            if not future.done():
                future.set_result(ev.PermissionReply("deny", "Interrupted."))

    # ── what pi says ────────────────────────────────────────────────────────
    async def _run(self) -> None:
        """Read `pi` output line by line until it exits; reports a turn cut short."""
        try:
            while line := await self._process.stdout.readline():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                self._handle(record)
        finally:
            if self._busy:
                self.emit(ev.Error("the pi process ended during a turn"))
                self.emit(ev.TurnDone("error"))
                self._busy = False
            self._finish()

    def _handle(self, record: dict[str, Any]) -> None:
        """Turn one `pi` record into engine events."""
        kind = record.get("type")
        if kind == "response" and record.get("command") == "set_model":
            if self._switched and not self._switched.done():
                self._switched.set_result(None if record.get("success") else str(record.get("error") or "refused"))
        elif kind == "extension_ui_request":
            if record.get("method") == "notify" and record.get("message") == GATE_READY:
                self._ready.set()
            elif record.get("method") == "confirm":
                try:
                    call = json.loads(record.get("title") or "")
                except ValueError:
                    call = {"tool": "unknown"}
                task = asyncio.create_task(self._decide(record["id"], call))
                self._side.add(task)
                task.add_done_callback(self._side.discard)
        elif kind == "message_update":
            event = record.get("assistantMessageEvent") or {}
            if event.get("type") == "text_delta":
                self.emit(ev.TextDelta(ev.LEAD, event.get("delta", "")))
            elif event.get("type") == "thinking_delta":
                if not self._thinking:
                    self._thinking = True
                    self.emit(ev.Thinking(ev.LEAD))
                self.emit(ev.ThinkingText(ev.LEAD, event.get("delta", "")))
        elif kind == "message_end":
            self._message_done(record.get("message") or {})
        elif kind == "tool_execution_start":
            tool, tool_input = claude_shape(record.get("toolName", ""), record.get("args") or {})
            call_id = record.get("toolCallId", "")
            self.emit(ev.ToolCall(ev.LEAD, call_id, tool, tool_input))
            self.emit(ev.Narration(ev.LEAD, narrate.tool(tool, tool_input), call_id))
        elif kind == "tool_execution_end":
            parts = (record.get("result") or {}).get("content") or []
            text = " ".join(part.get("text", "") for part in parts if part.get("type") == "text")
            self.emit(ev.ToolResult(ev.LEAD, record.get("toolCallId", ""), not record.get("isError"), narrate.clip(text, 200)))
        elif kind == "agent_settled":
            self._busy = False
            self.emit(ev.TurnDone("aborted" if record.get("aborted") else "end_turn"))

    def _message_done(self, message: dict[str, Any]) -> None:
        """Close an assistant message: full text, any model error and context use."""
        if message.get("role") != "assistant":
            return
        self._thinking = False
        text = "".join(part.get("text", "") for part in message.get("content", []) if part.get("type") == "text")
        if text:
            self.emit(ev.TextBlock(ev.LEAD, text))
        if message.get("stopReason") == "error":
            self.emit(ev.Error(str(message.get("errorMessage") or "the local model reported an error")))
        tokens = (message.get("usage") or {}).get("totalTokens")
        if tokens:
            self.emit(ev.Usage(tokens, context_pct=round(100 * tokens / CONTEXT_TOKENS, 1)))
