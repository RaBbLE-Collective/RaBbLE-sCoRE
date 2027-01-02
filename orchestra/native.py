"""rabble's own agent loop for local models, in Python and the standard library alone.

It talks to an OpenAI-compatible server (llama-server), runs the tools itself and emits the same
engine events as the other backends. Everything about trust is inherited from pi_backend.PiBackend:
what may run unasked, the questions to the Observer and the routing of `local:auto`. Only the loop
differs, so the two can be compared on equal terms.

Chosen with RABBLE_LOCAL_HARNESS=rabble, and used when `pi` is not installed.
Not yet: resume, Crew, MCP, pictures.
"""

import asyncio
import contextlib
import fnmatch
import http.client
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from . import events as ev
from . import local_models
from . import narrate
from . import pi_backend
from . import router
from . import trust

MAX_STEPS = 25              # model replies in one turn before the loop gives up
MAX_SAME_CALL = 3           # the same call this many times in a turn means the model is going round
MAX_DECLINED = 3            # declined calls in a turn, however they differ, before the loop gives up
MAX_CUT_OFF = 1             # times in a turn a reply that hit the length limit is asked for again
# said to a model that spent its whole reply without calling a tool or finishing
GO_ON = ("Your reply reached the length limit before you finished. Think less and act now: make the next "
         "tool call, or answer in a few words.")
RESULT_CHARS = 12_000       # of one tool result shown to the model, about 3,400 tokens
READ_LINES = 400            # lines one `read` returns unless the model asks for another range
MATCH_LIMIT = 100           # lines `grep` or `find` returns
GREP_FILE_BYTES = 2_000_000  # larger files are not searched
COMMAND_S = 120             # a shell command is killed after this
REQUEST_S = 600             # the longest silence from the model server, which may be loading a model
CHARS_PER_TOKEN = 3.5       # a rough size of English and code, for trimming before the server refuses
SPARE_TOKENS = 1_500        # for the tool descriptions and the error in that estimate
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target"}
DECLINED = "The Observer declined this call. Do not try it again. Say what you wanted to do and stop."
CLEARED = "[an earlier result, removed to save room: run the tool again if it is needed]"


def _tool(name: str, description: str, required: list[str], **fields: str) -> dict:
    """One tool in the OpenAI shape; every field is text unless its description starts with "int"."""
    properties = {key: {"type": "integer" if text.startswith("int ") else "string", "description": text}
                  for key, text in fields.items()}
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}}


def shell() -> tuple[str, list[str]]:
    """(name, command words) of the shell that runs commands. On Windows that is Git's bash, found
    beside git so that the bash of the Linux subsystem is not picked up, else PowerShell."""
    if os.name != "nt":
        return "bash", [shutil.which("bash") or "/bin/sh", "-c"]
    git = shutil.which("git")
    if git:
        beside = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if beside.is_file():
            return "bash", [str(beside), "-c"]
    return "PowerShell", ["powershell", "-NoProfile", "-Command"]


def tool_list() -> list[dict]:
    """The tools the model is told about."""
    name, _ = shell()
    return [
        _tool("read", "Read a text file.", ["path"], path="file", offset="int first line, from 1", limit="int lines"),
        _tool("ls", "List a folder.", [], path="folder"),
        _tool("find", "Find files by name pattern, such as *.py.", ["pattern"], pattern="name pattern", path="folder"),
        _tool("grep", "Search file contents with a regular expression.", ["pattern"], pattern="regular expression",
              path="file or folder", glob="only files matching this name pattern"),
        _tool("edit", "Replace one exact piece of text in a file. Read the file first.", ["path", "old", "new"],
              path="file", old="text to replace, exactly as in the file", new="text to put there"),
        _tool("write", "Create or overwrite a file.", ["path", "content"], path="file", content="the whole file"),
        _tool("bash", f"Run a {name} command in the working folder. The Observer approves each one.", ["command"],
              command="the command"),
    ]


def system_prompt(cwd: str) -> str:
    """Short on purpose: small models follow short prompts better (S390)."""
    return (f"{pi_backend.ABOUT_LINE}\n"
            f"You work on the Observer's computer ({platform.system()}) in the folder {cwd}. "
            "Use the tools to look before you answer about files or the system, and do not guess their contents. "
            "For files use read, ls, find, grep, edit and write; use bash only to run a program. "
            "Make the smallest change that does the job, then say in one or two sentences what you did.")


# ── the tools ───────────────────────────────────────────────────────────────
def _resolve(root: Path, path: str) -> Path:
    """The file a tool's path means: as PiBackend.passes() judges it. `~` is expanded, which is safe
    because a path starting with it is never run without asking."""
    return (root / Path(path or ".").expanduser()).resolve()


def _walk(root: Path, top: Path):
    """Files under `top`. Links that lead out of the working folder and private files are skipped, so
    a search that needed no permission cannot read them."""
    if top.is_file():
        yield top
        return
    for folder, folders, files in os.walk(top):
        folders[:] = sorted(name for name in folders if name not in SKIP_DIRS)
        for name in sorted(files):
            file = Path(folder) / name
            target = file.resolve()
            if target.is_relative_to(root) and not trust.SENSITIVE_PATH.search(str(target)):
                yield file


def run_file_tool(name: str, arguments: dict, cwd: str) -> str:
    """One of the file tools. Raises ValueError or OSError with a message the model can act on."""
    root = Path(cwd).resolve()
    path = _resolve(root, str(arguments.get("path") or "."))
    if name == "read":
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        first = max(int(arguments.get("offset") or 1), 1)
        count = int(arguments.get("limit") or READ_LINES)
        part = "\n".join(lines[first - 1:first - 1 + count])
        left = len(lines) - (first - 1 + count)
        return part + (f"\n[{left} more lines: read with offset {first + count}]" if left > 0 else "")
    if name == "ls":
        return "\n".join(sorted(item.name + ("/" if item.is_dir() else "") for item in path.iterdir())) or "(empty)"
    if name in ("find", "grep"):
        if not path.exists():
            raise ValueError(f"no such file or folder: {arguments.get('path')}")
        wanted = str(arguments.get("pattern") or "")
        only = str(arguments.get("glob") or "")
        try:
            expression = re.compile(wanted) if name == "grep" else None
        except re.error as error:
            raise ValueError(f"bad regular expression: {error}") from None
        found = []
        for file in _walk(root, path):
            shown = os.path.relpath(file, root)
            if name == "find":
                if fnmatch.fnmatch(file.name, wanted) or fnmatch.fnmatch(shown, wanted):
                    found.append(shown)
            elif (not only or fnmatch.fnmatch(file.name, only)) and file.stat().st_size <= GREP_FILE_BYTES:
                for number, line in enumerate(file.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if expression.search(line):
                        found.append(f"{shown}:{number}: {line[:200]}")
            if len(found) >= MATCH_LIMIT:
                break
        return "\n".join(found[:MATCH_LIMIT]) or "no matches"
    if name == "write":
        path.parent.mkdir(parents=True, exist_ok=True)
        content = str(arguments["content"])
        path.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} characters"
    if name == "edit":
        old, new = str(arguments["old"]), str(arguments["new"])
        with path.open(encoding="utf-8", newline="") as file:    # keep the file's own line endings
            text = file.read()
        if "\r\n" in text and "\r\n" not in old:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        times = text.count(old) if old else 0
        if times != 1:
            raise ValueError(f"the text to replace occurs {times} times; it must occur exactly once. Read the file "
                             "and copy the exact text, with more lines around it if it repeats")
        with path.open("w", encoding="utf-8", newline="") as file:
            file.write(text.replace(old, new))
        return "edited"
    raise ValueError(f"there is no tool called {name}")


async def run_command(command: str, cwd: str) -> tuple[bool, str]:
    """(succeeded, output) of a shell command the Observer approved; its whole process tree is killed
    at COMMAND_S or when the turn is interrupted."""
    _, words = shell()
    process = await asyncio.create_subprocess_exec(
        *words, command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=os.name != "nt")
    try:
        output, _ = await asyncio.wait_for(process.communicate(), COMMAND_S)
    except (TimeoutError, asyncio.CancelledError) as stop:
        with contextlib.suppress(OSError, ProcessLookupError):
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
            else:
                os.killpg(process.pid, signal.SIGKILL)
        if isinstance(stop, asyncio.CancelledError):
            raise
        return False, f"stopped after {COMMAND_S} seconds"
    text = output.decode("utf-8", errors="replace")
    return process.returncode == 0, f"{text}\n[exit {process.returncode}]"


def clip(text: str) -> str:
    """The start and end of a long result; errors are usually at the end."""
    if len(text) <= RESULT_CHARS:
        return text
    half = RESULT_CHARS // 2
    return f"{text[:half]}\n[{len(text) - RESULT_CHARS} characters left out]\n{text[-half:]}"


# ── the conversation ────────────────────────────────────────────────────────
def size(messages: list[dict]) -> int:
    """A rough token count of the conversation."""
    return int(sum(len(json.dumps(message)) for message in messages) / CHARS_PER_TOKEN)


def trim(messages: list[dict], budget: int) -> list[dict]:
    """Make the conversation fit `budget` tokens: first empty old tool results, oldest first, then
    drop whole old turns. The system prompt and the turn in progress are never dropped."""
    messages = list(messages)
    results = [i for i, message in enumerate(messages) if message["role"] == "tool"]
    for index in results[:-2]:               # the two newest results stay readable
        if size(messages) <= budget:
            return messages
        messages[index] = dict(messages[index], content=CLEARED)
    while size(messages) > budget:
        turns = [i for i, message in enumerate(messages) if message["role"] == "user"]
        if len(turns) < 2:
            break
        del messages[turns[0]:turns[1]]      # a whole turn, so calls and results stay paired
    return messages


def close_calls(messages: list[dict]) -> None:
    """Give every unanswered tool call a result, in place. A server refuses a conversation with a
    call left open, and the model should know what was and was not done before it was stopped."""
    answered = {message.get("tool_call_id") for message in messages if message["role"] == "tool"}
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("tool_calls"):
            for call in messages[index]["tool_calls"]:
                if call["id"] not in answered:
                    messages.append({"role": "tool", "tool_call_id": call["id"],
                                     "content": "[interrupted: this call may not have finished]"})
            return


def stream(url: str, body: dict, on_delta, stop: threading.Event, holder: list) -> dict:
    """Send one completion request and read it as it arrives. Blocks, so it runs in a thread.
    on_delta(kind, text) gets "text" and "thinking" pieces. Returns {content, tool_calls, tokens, cut_off}.
    `holder` receives the socket, which interrupt() shuts to end the wait."""
    address = urllib.parse.urlsplit(url)
    connection = http.client.HTTPConnection(address.hostname, address.port or 80, timeout=REQUEST_S)
    content, calls, tokens, finish = [], {}, None, None
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
        holder[:] = [connection.sock]
        reply = connection.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"the model server answered {reply.status}: {reply.read(400).decode(errors='replace')}")
        while not stop.is_set():
            line = reply.readline()
            if not line or line.strip() == b"data: [DONE]":
                break
            if not line.startswith(b"data: "):
                continue
            chunk = json.loads(line[6:])
            if chunk.get("error"):
                raise RuntimeError(str(chunk["error"].get("message") or chunk["error"]))
            tokens = (chunk.get("usage") or {}).get("total_tokens") or tokens
            for choice in chunk.get("choices") or []:
                finish = choice.get("finish_reason") or finish    # "length": cut off by max_tokens
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    on_delta("thinking", delta["reasoning_content"])
                if delta.get("content"):
                    content.append(delta["content"])
                    on_delta("text", delta["content"])
                for part in delta.get("tool_calls") or []:   # a call arrives in pieces, by index
                    call = calls.setdefault(part.get("index", 0), {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.get("id") or call["id"]
                    function = part.get("function") or {}
                    call["name"] += function.get("name") or ""
                    call["arguments"] += function.get("arguments") or ""
    finally:
        connection.close()
    return {"content": "".join(content), "tool_calls": [calls[index] for index in sorted(calls)], "tokens": tokens,
            "cut_off": finish == "length"}


class NativeBackend(pi_backend.PiBackend):
    """The same face and the same permissions as a `pi` session, with our own loop behind them."""

    def __init__(self, cwd: str | Path, **options):
        """As PiBackend: a working folder, a local model and optionally the saved entropy."""
        super().__init__(cwd, **options)
        self.session_id = self.session_id.replace("pi-", "rabble-")
        self._model_now = self._first_model()
        self._messages: list[dict] = [{"role": "system", "content": system_prompt(self.cwd)}]
        self._steer: list[str] = []          # said while working; added after the current step
        self._turn: asyncio.Task | None = None
        self._stop = threading.Event()
        self._socket: list = []
        self._declined = 0                   # calls refused in the turn in progress

    async def start(self) -> None:
        """Make sure the model server answers; there is no child process to start."""
        await asyncio.to_thread(local_models.ensure_server)
        if self._routes:
            await asyncio.to_thread(router.start_front, self._routes["front"])
        self._announce()

    async def close(self) -> None:
        """Stop the turn in progress and end the event stream."""
        await self.interrupt()
        self._finish()

    async def _switch(self, model: str) -> str | None:
        """The model is just a field of the next request."""
        self._model_now = model
        return None

    async def set_model(self, model: str | None) -> None:
        """Switch model, keeping the conversation."""
        if not local_models.is_local(model):
            raise ValueError("switching between cloud and local models takes a new session: /clear")
        self._routes = router.config() if model == router.AUTO else None
        self._tier = None
        self.model = model
        self._model_now = self._first_model()

    async def send(self, text: str) -> None:
        """Start a turn, or hand the words to the one running."""
        if self._busy:
            self._steer.append(text)
            return
        self._busy = True
        self._stop = threading.Event()
        self._turn = asyncio.create_task(self._run_turn(text))

    async def interrupt(self) -> None:
        """Refuse open asks, drop queued words and end the turn."""
        self._deny_all()
        self._steer.clear()
        turn = self._turn
        if not turn or turn.done():
            return
        self._stop.set()
        for sock in self._socket:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)      # wakes the thread that is waiting to read
        turn.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await turn

    # ── the loop ────────────────────────────────────────────────────────────
    async def _run_turn(self, text: str) -> None:
        """One turn: ask the model, run what it calls, until it answers with words alone."""
        reason = "end_turn"
        try:
            if self._routes:
                text = await self._route(text)
            self._messages.append({"role": "user", "content": text})
            seen: dict[str, int] = {}
            self._declined = 0
            cut_off = 0
            for _step in range(MAX_STEPS):
                reply = await self._ask_model()
                calls = reply["tool_calls"]
                message: dict[str, Any] = {"role": "assistant", "content": reply["content"]}
                if calls:
                    for number, call in enumerate(calls):
                        call["id"] = call["id"] or f"call-{len(self._messages)}-{number}"
                    message["tool_calls"] = [{"id": c["id"], "type": "function",
                                              "function": {"name": c["name"], "arguments": c["arguments"]}}
                                             for c in calls]
                self._messages.append(message)
                if reply["content"]:
                    self.emit(ev.TextBlock(ev.LEAD, reply["content"]))
                for call in calls:
                    key = call["name"] + call["arguments"]
                    seen[key] = seen.get(key, 0) + 1
                    self._messages.append({"role": "tool", "tool_call_id": call["id"],
                                           "content": await self._use(call)})
                if reply.get("cut_off") and not calls:        # not an answer: silence here looks like success
                    cut_off += 1
                    if cut_off > MAX_CUT_OFF:
                        self.emit(ev.Error("stopped: the model's replies kept reaching the length limit"))
                        reason = "error"
                        break
                    self._messages.append({"role": "user", "content": GO_ON})
                    continue
                if self._steer:
                    self._messages.append({"role": "user", "content": "\n".join(self._steer)})
                    self._steer.clear()
                elif not calls:
                    break
                if self._declined >= MAX_DECLINED:      # asking again and again is not taking no for an answer
                    self.emit(ev.Error(f"stopped: {self._declined} calls were declined"))
                    reason = "error"
                    break
                if seen and max(seen.values()) >= MAX_SAME_CALL:
                    self.emit(ev.Error("stopped: the model repeated the same call"))
                    reason = "error"
                    break
            else:
                self.emit(ev.Error(f"stopped after {MAX_STEPS} steps"))
                reason = "error"
        except asyncio.CancelledError:
            reason = "aborted"
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
            reason = "error"
            self.emit(ev.Error(f"the local model failed: {error}"))
        close_calls(self._messages)    # after an interrupt, what was done stays in the history
        self._busy = False
        self._thinking = False
        self.emit(ev.TurnDone(reason))

    async def _ask_model(self) -> dict:
        """One reply from the model, streamed to the face as it comes."""
        loop = asyncio.get_running_loop()

        def on_delta(kind: str, piece: str) -> None:
            """Called in the reading thread: hand the piece to the event loop."""
            loop.call_soon_threadsafe(self._show, kind, piece)

        budget = pi_backend.CONTEXT_TOKENS - pi_backend.REPLY_TOKENS - SPARE_TOKENS
        self._messages = trim(self._messages, budget)
        body = {"model": self._model_now, "messages": self._messages, "tools": tool_list(), "stream": True,
                "stream_options": {"include_usage": True}, "max_tokens": pi_backend.REPLY_TOKENS}
        if self._model_now.startswith(pi_backend.THINKS_QWEN_STYLE):
            body["chat_template_kwargs"] = {"enable_thinking": False}
        self._thinking = False
        reply = await asyncio.to_thread(stream, local_models.server_url(), body, on_delta, self._stop, self._socket)
        if reply["tokens"]:
            share = round(100 * reply["tokens"] / pi_backend.CONTEXT_TOKENS, 1)
            self.emit(ev.Usage(reply["tokens"], context_pct=share))
        return reply

    def _show(self, kind: str, piece: str) -> None:
        """Turn a streamed piece into face events."""
        if kind == "text":
            self.emit(ev.TextDelta(ev.LEAD, piece))
            return
        if not self._thinking:
            self._thinking = True
            self.emit(ev.Thinking(ev.LEAD))
        self.emit(ev.ThinkingText(ev.LEAD, piece))

    async def _use(self, call: dict) -> str:
        """Run one tool call, after permission. The returned text goes back to the model."""
        name = call["name"]
        try:
            arguments = json.loads(call["arguments"] or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("not an object")
        except ValueError:
            return "Error: the arguments were not valid JSON. Call the tool again."
        if name not in pi_backend.NAMES:
            return f"Error: there is no tool called {name}."
        tool, tool_input = pi_backend.claude_shape(name, arguments)
        self.emit(ev.ToolCall(ev.LEAD, call["id"], tool, tool_input))
        self.emit(ev.Narration(ev.LEAD, narrate.tool(tool, tool_input), call["id"]))
        succeeded = False
        if not await self._permit(call["id"], tool, tool_input):
            result = DECLINED
            self._declined += 1
        else:
            try:
                if name == "bash":
                    succeeded, result = await run_command(str(arguments["command"]), self.cwd)
                else:
                    result = await asyncio.to_thread(run_file_tool, name, arguments, self.cwd)
                    succeeded = True
            except KeyError as missing:
                result = f"Error: the argument {missing} is missing."
            except (OSError, ValueError) as error:
                result = f"Error: {error}"
        self.emit(ev.ToolResult(ev.LEAD, call["id"], succeeded, narrate.clip(result, 200)))
        return clip(result)
