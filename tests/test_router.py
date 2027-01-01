"""orchestra/router.py and the routed pi session. No model and no `pi` needed."""

import asyncio
import json
from pathlib import Path

import pytest

from orchestra import local_models
from orchestra import pi_backend
from orchestra import router
from orchestra import trust


@pytest.fixture(autouse=True)
def no_front_model(monkeypatch, tmp_path):
    """Default settings, and a front model that cannot be asked unless a test says otherwise."""
    monkeypatch.setenv("RABBLE_ROUTER_CONFIG", str(tmp_path / "router.json"))
    monkeypatch.setattr(router, "ask_front", lambda text, front: None)


@pytest.mark.parametrize("text,tier", [
    ("hello, how are you?", "chat"),
    ("find the largest file in my downloads", "work"),
    ("write a function that parses dates", "code"),
])
def test_word_rules_sort_when_the_front_model_is_away(text, tier):
    """Each kind of message lands on its tier by words alone."""
    assert router.choose(text, None, router.config()) == (tier, text, "word rules")


def test_the_observer_can_name_the_tier():
    """!code picks the tier and is cut from the message."""
    assert router.choose("!code hello", None, router.config()) == ("code", "hello", "you")


def test_a_short_reply_stays_with_the_model_at_work():
    """A few words continue the tier already working."""
    assert router.choose("yes go on", "work", router.config())[0] == "work"


def test_the_front_model_is_believed(monkeypatch):
    """The front model's verdict wins over the word rules."""
    monkeypatch.setattr(router, "ask_front", lambda text, front: "code")
    assert router.choose("hello there my good friend", None, router.config())[0] == "code"


def test_the_observers_file_changes_the_tiers(tmp_path):
    """router.json overrides a tier; a value of the wrong kind is ignored."""
    (tmp_path / "router.json").write_text(json.dumps({"work": "qwen9", "chat": 5}))
    settings = router.config()
    assert settings["work"] == "qwen9"
    assert settings["chat"] == router.DEFAULTS["chat"]


def test_nothing_is_sent_off_this_machine_to_be_sorted():
    """Only loopback addresses may sort a message."""
    assert router.loopback("http://127.0.0.1:8093")
    assert not router.loopback("https://example.com")


def test_a_shell_command_always_asks(tmp_path):
    """No mode, trust or session allowance lets a command run unasked."""
    session = pi_backend.PiBackend(tmp_path, model=router.AUTO)
    session.trust_override = "open"
    session.permission_mode = "bypassPermissions"
    session._allowed_tools.add("Bash")
    assert not session.passes("Bash", {"command": "ls"})


def test_each_message_switches_pi_before_it_is_sent(tmp_path):
    """The model switch is confirmed before the prompt goes."""
    session = pi_backend.PiBackend(tmp_path, model=router.AUTO)
    told = []

    async def tell(record):
        """Stand in for pi: record what it is told and confirm a model switch."""
        told.append(record)
        if record["type"] == "set_model":
            session._handle({"type": "response", "command": "set_model", "success": True})

    session._tell = tell
    asyncio.run(session.send("!work look around"))
    assert [record["type"] for record in told] == ["set_model", "prompt"]
    assert told[0]["modelId"] == router.DEFAULTS["work"]
    assert told[1]["message"] == "look around"


def test_without_claude_a_session_opens_on_the_routed_local_model(monkeypatch):
    """A cloud name becomes local:auto only when Claude cannot be reached."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(local_models, "claude_cli", lambda: None)
    assert local_models.default_model("sonnet", True) == router.AUTO
    assert local_models.default_model(None, True) == router.AUTO
    assert local_models.default_model("local:lfm3", True) == "local:lfm3"
    assert local_models.default_model("sonnet", False) == "sonnet"
    monkeypatch.setattr(local_models, "claude_cli", lambda: "/usr/bin/claude")
    assert local_models.default_model("sonnet", True) == "sonnet"


@pytest.mark.parametrize("path", [r"C:\Users\me\.ssh\config", r"C:\work\.env", r"C:\Users\me\.aws\config",
                                  r"proj\.claude\settings.json", "/home/me/.ssh/config"])
def test_private_paths_are_caught_with_either_separator(path):
    """The same folders are private on Windows and Linux."""
    assert trust.SENSITIVE_PATH.search(path)


def test_a_javascript_pi_is_run_by_node(monkeypatch):
    """No .cmd wrapper between the engine and pi."""
    monkeypatch.setenv("RABBLE_PI", "/x/cli.js")
    assert pi_backend.pi_command()[-1] == "/x/cli.js"
    assert pi_backend.pi_command()[0].endswith("node")


def test_a_small_gpu_keeps_the_small_model_on_the_cpu(tmp_path, monkeypatch):
    """The Windows launcher's settings: 8 GiB leaves the GPU to the big model, 12 GiB holds both."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent.parent / "node"))
    import rabble_chat
    assert "n-gpu-layers = 0" in rabble_chat.preset(8, tmp_path, False)
    assert "n-gpu-layers = 0" not in rabble_chat.preset(12, tmp_path, False)
    assert rabble_chat.BIG not in rabble_chat.preset(12, tmp_path, False)
    assert rabble_chat.tiers(True)["code"] == rabble_chat.BIG
