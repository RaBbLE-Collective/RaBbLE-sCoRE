"""`local:auto`: a small model reads each message and picks which local model answers it.

Tiers, small to big:
  chat   talk and quick questions
  work   looking at or fixing things on this machine
  code   writing or changing programs, and long reasoning

The pick comes from the `front` model, which may be an OpenAI-compatible server of its own (such as
FastFlowLM on the NPU). When it cannot be asked, or answers something else, plain word rules decide,
so routing never stops a turn. The session stays one conversation: only the model behind it changes.

The Observer can name the tier by starting a message with !chat, !work or !code.

Settings, all optional: ~/.config/rabble/router.json (or RABBLE_ROUTER_CONFIG)
  {"chat": "<preset>", "work": "<preset>", "code": "<preset>",
   "front": {"model": "<name>", "url": "http://127.0.0.1:8093", "npu": true}}
Presets are names in RaBbLE-OS config/RaBbLE/llama-models.ini. Without "url" the front model is a
preset on the same server. "npu": true starts `flm serve` for it when nothing answers at the url.
"""

import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from . import local_models

AUTO = local_models.PREFIX + "auto"
TIERS = ("chat", "work", "code")
# the defaults use only presets that ship today; the S392 benchmarks decide the next ones
DEFAULTS = {"chat": "lfm3", "work": "ministral-3b", "code": "qwen4-35b", "front": {"model": "lfm3"}}
# seconds the front model may take before the word rules decide instead
CLASSIFY_TIMEOUT_S = 8
# characters of the message the front model is shown: the intent is almost always at the start
CLASSIFY_CHARS = 2000
# words: a reply this short ("yes", "go on") continues whatever tier was already working
FOLLOW_UP_WORDS = 4

PROMPT = """Sort the message into exactly one word.
chat: talk, greetings, opinions, general questions.
work: anything about this computer or its files: finding, reading, fixing, running, settings.
code: writing or changing a program, debugging code, or a hard problem needing long thought.
Answer with one word: chat, work or code."""

CODE_WORDS = re.compile(r"\b(code|function|script|class|refactor|bug|traceback|compile|unit test|implement|"
                        r"algorithm|architecture|design)\b|\.(py|rs|js|ts|c|cpp|h|sh)\b|```", re.I)
WORK_WORDS = re.compile(r"\b(file|folder|directory|disk|log|service|systemctl|install|package|permission|process|"
                        r"find|list|search|rename|delete|remove|move|run|fix|check|config|network|wifi)\b|(^|\s)~?/", re.I)


def config() -> dict:
    """The tier settings: the defaults, with the Observer's file on top. A broken file is ignored."""
    override = os.environ.get("RABBLE_ROUTER_CONFIG")
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    path = Path(override) if override else Path(base) / "rabble" / "router.json"
    chosen = dict(DEFAULTS)
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        return chosen
    if not isinstance(saved, dict):
        return chosen
    for tier in TIERS:
        if isinstance(saved.get(tier), str):
            chosen[tier] = saved[tier]
    front = saved.get("front")
    if isinstance(front, dict) and isinstance(front.get("model"), str):
        chosen["front"] = front
    return chosen


def loopback(url: str) -> bool:
    """True for an address on this machine: a message is never sent elsewhere to be sorted."""
    return urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def start_front(front: dict) -> None:
    """Start FastFlowLM for an NPU front model if nothing answers yet. It is not waited for: the
    word rules sort messages until it is up."""
    url = front.get("url")
    if not url or not front.get("npu") or not loopback(url) or not shutil.which("flm"):
        return
    try:
        urllib.request.urlopen(f"{url}/v1/models", timeout=local_models.LIST_TIMEOUT_S)
        return
    except OSError:
        pass
    port = str(urllib.parse.urlsplit(url).port)
    # `sg render` because the NPU device belongs to that group; the name is checked so it stays one word
    name = front["model"]
    if not re.fullmatch(r"[\w.:-]+", name) or not port.isdigit():
        return
    subprocess.Popen(["sg", "render", "-c", f"flm serve {name} --port {port}"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def ask_front(text: str, front: dict) -> str | None:
    """The front model's one-word verdict, or None when it cannot be had."""
    url = (front.get("url") or local_models.server_url()).rstrip("/")
    if not loopback(url):
        return None
    body = {"model": front["model"], "max_tokens": 8, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text[:CLASSIFY_CHARS]}]}
    request = urllib.request.Request(f"{url}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=CLASSIFY_TIMEOUT_S) as reply:
            answer = json.load(reply)["choices"][0]["message"]["content"]
        found = re.search(r"\b(chat|work|code)\b", answer.lower())
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    return found.group(1) if found else None


def by_words(text: str) -> str:
    """The fallback sort, by the words in the message."""
    if CODE_WORDS.search(text):
        return "code"
    if WORK_WORDS.search(text):
        return "work"
    return "chat"


def choose(text: str, previous: str | None, settings: dict) -> tuple[str, str, str]:
    """(tier, message to send, who decided) for one message. `previous` is the last turn's tier."""
    named = re.match(r"\s*!(chat|work|code)\b\s*", text)
    if named:
        return named.group(1), text[named.end():], "you"
    if previous in ("work", "code") and len(text.split()) <= FOLLOW_UP_WORDS:
        return previous, text, "follow-up"
    verdict = ask_front(text, settings["front"])
    if verdict:
        return verdict, text, "front model"
    return by_words(text), text, "word rules"
