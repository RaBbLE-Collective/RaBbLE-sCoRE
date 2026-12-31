"""Local inference node (S389): upstream device-key check with a cache, the public verify endpoint,
configurable speech servers, and the usage switch. No network: httpx.post is faked.
Run: server/.venv/bin/python -m pytest tests/test_local_mode.py"""

import asyncio
import json
import time

import httpx
import pytest

import beam
import devices
import upstream_auth
import usage
from test_devices import env, member, mint  # noqa: F401  (env is a fixture; member/mint are helpers)

SECRET = "verify-secret-for-tests-0123456789abcdef"
OWNER = {"id": "u1", "name": "Dad", "handle": "dad", "tier": "free", "device_id": "d1"}
KEY = "rbdv_" + "a" * 43


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


@pytest.fixture()
def node(monkeypatch):
    """A local node: upstream set, cache empty, one scripted upstream answer per call."""
    monkeypatch.setenv("SCORE_AUTH_UPSTREAM", "https://public.example")
    monkeypatch.setenv("SCORE_VERIFY_SECRET", SECRET)
    monkeypatch.delenv("SCORE_AUTH_CACHE_S", raising=False)
    upstream_auth._good.clear()
    upstream_auth._refused.clear()
    upstream_auth._loaded = False
    calls = []
    script = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        answer = script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(upstream_auth.httpx, "post", fake_post)
    yield calls, script
    upstream_auth._good.clear()
    upstream_auth._refused.clear()
    upstream_auth._loaded = False


# ── the asking side ──────────────────────────────────────────────────────────

def test_good_answer_is_cached(node):
    calls, script = node
    script.append(FakeResponse(200, OWNER))
    assert upstream_auth.resolve(KEY) == OWNER
    assert upstream_auth.resolve(KEY) == OWNER           # second call: no network
    assert len(calls) == 1
    assert calls[0]["url"] == "https://public.example/api/v1/devices/verify"
    assert calls[0]["json"] == {"key": KEY}
    assert calls[0]["headers"]["Authorization"] == f"Bearer {SECRET}"


def test_refusal_is_remembered_briefly(node):
    calls, script = node
    script.append(FakeResponse(404))
    assert upstream_auth.resolve(KEY) is None
    assert upstream_auth.resolve(KEY) is None            # inside the 30 s window: no second call
    assert len(calls) == 1
    upstream_auth._refused[upstream_auth._digest(KEY)] = time.time() - upstream_auth.REFUSAL_CACHE_S - 1
    script.append(FakeResponse(200, OWNER))              # the key was minted in the meantime
    assert upstream_auth.resolve(KEY) == OWNER


def test_expired_answer_refetched_and_revocation_applies(node, monkeypatch):
    calls, script = node
    monkeypatch.setenv("SCORE_AUTH_CACHE_S", "60")
    script.append(FakeResponse(200, OWNER))
    assert upstream_auth.resolve(KEY) == OWNER
    digest = upstream_auth._digest(KEY)
    upstream_auth._good[digest] = (time.time() - 61, OWNER)      # now stale
    script.append(FakeResponse(404))                              # the owner revoked the device
    assert upstream_auth.resolve(KEY) is None
    assert digest not in upstream_auth._good


def test_offline_uses_stale_answer_but_not_nothing(node, monkeypatch):
    calls, script = node
    monkeypatch.setenv("SCORE_AUTH_CACHE_S", "60")
    upstream_auth._good[upstream_auth._digest(KEY)] = (time.time() - 3600, OWNER)
    script.append(httpx.ConnectError("down"))
    assert upstream_auth.resolve(KEY) == OWNER           # internet out: the node stays up
    other = "rbdv_" + "b" * 43
    script.append(httpx.ConnectError("down"))
    assert upstream_auth.resolve(other) is None          # but an unknown key is not let in


def test_upstream_secret_rejected_is_not_a_refusal(node):
    calls, script = node
    script.append(FakeResponse(403))                     # our secret is wrong: say nothing about the key
    assert upstream_auth.resolve(KEY) is None
    script.append(FakeResponse(200, OWNER))
    assert upstream_auth.resolve(KEY) == OWNER           # and the key is not remembered as bad


def test_cache_file_never_holds_the_key(node, tmp_path):
    calls, script = node
    script.append(FakeResponse(200, OWNER))
    upstream_auth.resolve(KEY)
    text = upstream_auth._cache_path().read_text()
    assert KEY not in text and upstream_auth._digest(KEY) in text
    upstream_auth._good.clear()
    upstream_auth._loaded = False
    assert upstream_auth.resolve(KEY) == OWNER           # a restart still knows the answer
    assert len(calls) == 1


def test_config_checks(monkeypatch):
    monkeypatch.setenv("SCORE_VERIFY_SECRET", SECRET)
    monkeypatch.setenv("SCORE_AUTH_UPSTREAM", "http://public.example")
    assert "https" in upstream_auth.check_config()
    monkeypatch.setenv("SCORE_AUTH_UPSTREAM", "http://127.0.0.1:8000")
    assert upstream_auth.check_config() is None
    monkeypatch.setenv("SCORE_VERIFY_SECRET", "short")
    assert "32" in upstream_auth.check_config()
    monkeypatch.delenv("SCORE_AUTH_UPSTREAM")
    assert not upstream_auth.enabled()


def test_devices_resolve_goes_upstream_only_for_device_keys(node, monkeypatch):
    calls, script = node
    monkeypatch.setenv("SCORE_NODE_OWNERS", OWNER["handle"])
    script.append(FakeResponse(200, OWNER))
    assert devices.resolve(KEY) == OWNER
    assert devices.resolve("not-a-device-key") is None   # never leaves the machine
    assert len(calls) == 1


@pytest.mark.parametrize("owners", ["", "someone-else"])
def test_a_node_refuses_accounts_it_does_not_belong_to(node, monkeypatch, owners):
    calls, script = node
    script.append(FakeResponse(200, OWNER))
    monkeypatch.setenv("SCORE_NODE_OWNERS", owners)
    assert devices.resolve(KEY) is None


# ── the answering side (public sCoRE) ────────────────────────────────────────

def test_verify_endpoint(env, monkeypatch):  # noqa: F811
    h = member(env)
    key = mint(env, h).json()["key"]
    body = {"key": key}
    auth = {"Authorization": f"Bearer {SECRET}"}

    assert env.post("/api/v1/devices/verify", json=body, headers=auth).status_code == 403   # no secret configured
    monkeypatch.setenv("SCORE_VERIFY_SECRET", SECRET)
    assert env.post("/api/v1/devices/verify", json=body).status_code == 403                 # no credentials
    assert env.post("/api/v1/devices/verify", json=body,
                    headers={"Authorization": "Bearer wrong-" + SECRET}).status_code == 403

    ok = env.post("/api/v1/devices/verify", json=body, headers=auth)
    assert ok.status_code == 200
    assert set(ok.json()) == {"id", "name", "handle", "tier", "device_id"}
    assert ok.json()["handle"] == "alice"

    assert env.post("/api/v1/devices/verify", json={"key": "rbdv_nope"}, headers=auth).status_code == 404
    assert env.post("/api/v1/devices/verify", json={"key": "some-member-api-key"}, headers=auth).status_code == 404

    device_id = ok.json()["device_id"]
    env.delete(f"/api/v1/devices/{device_id}", headers=h)
    assert env.post("/api/v1/devices/verify", json=body, headers=auth).status_code == 404  # revoked


def test_verify_secret_too_short_refuses_everyone(env, monkeypatch):  # noqa: F811
    h = member(env)
    key = mint(env, h).json()["key"]
    monkeypatch.setenv("SCORE_VERIFY_SECRET", "short")
    r = env.post("/api/v1/devices/verify", json={"key": key}, headers={"Authorization": "Bearer short"})
    assert r.status_code == 403


# ── speech servers ───────────────────────────────────────────────────────────

class FakeClient:
    """Records the one request it is given and answers like a speech server."""

    def __init__(self, response):
        self.response = response
        self.seen = None

    async def post(self, url, **kwargs):
        self.seen = (url, kwargs)
        return self.response


class SpeechResponse:
    status_code = 200
    headers = {}
    text = ""

    def __init__(self, body=None, content=b""):
        self._body = body
        self.content = content

    def json(self):
        return self._body


def test_stt_goes_to_the_configured_server_without_a_groq_key(monkeypatch):
    monkeypatch.setattr(beam, "STT_URL", "http://127.0.0.1:8001/v1")
    monkeypatch.setattr(beam, "STT_PROVIDER", "local")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("BEAM_STT_KEY", raising=False)
    client = FakeClient(SpeechResponse({"text": " hello there "}))
    text = asyncio.run(beam.transcribe(client, b"\x00\x00" * 1600))
    assert text == "hello there"
    url, kwargs = client.seen
    assert url == "http://127.0.0.1:8001/v1/audio/transcriptions"
    assert kwargs["headers"] == {}                       # no key sent to a keyless local server


def test_local_speech_key_is_sent_when_set(monkeypatch):
    monkeypatch.setattr(beam, "TTS_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("BEAM_TTS_KEY", "local-key")
    assert beam._speech_headers(beam.TTS_URL, "BEAM_TTS_KEY") == {"Authorization": "Bearer local-key"}


def test_groq_still_needs_its_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        beam._speech_headers(beam.GROQ, "BEAM_STT_KEY")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    assert beam._speech_headers(beam.GROQ, "BEAM_STT_KEY") == {"Authorization": "Bearer g"}


def test_tts_goes_to_the_configured_server(monkeypatch):
    import io
    import wave
    monkeypatch.setattr(beam, "TTS_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setattr(beam, "TTS_PROVIDER", "local")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x01\x00" * 160)
    client = FakeClient(SpeechResponse(content=buf.getvalue()))
    pcm = asyncio.run(beam.synthesize(client, "hi", "voice-a"))
    assert len(pcm) == 320
    url, kwargs = client.seen
    assert url == "http://127.0.0.1:8002/v1/audio/speech"
    assert kwargs["json"]["voice"] == "voice-a"


# ── usage switch ─────────────────────────────────────────────────────────────

def test_usage_limits_off_never_refuses(monkeypatch):
    called = []
    monkeypatch.setattr(usage, "refusal", lambda *a, **k: called.append(1) or ("over", 5))
    monkeypatch.setenv("USAGE_LIMITS", "off")
    usage.check({"sub": "u1", "tier": "free"}, "turn")           # raises nothing
    assert not called
    monkeypatch.setenv("USAGE_LIMITS", "on")
    with pytest.raises(Exception):
        usage.check({"sub": "u1", "tier": "free"}, "turn")


# ── whisper_server's WAV decoding (no model needed) ──────────────────────────

def _wav(frames: bytes, rate=16000, channels=1, width=2) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def test_whisper_wav_decoding():
    np = pytest.importorskip("numpy")
    import struct
    import whisper_server

    mono = whisper_server.wav_to_samples(_wav(struct.pack("<hhh", 0, 16384, -32768)))
    assert mono.dtype == np.float32 and list(mono) == [0.0, 0.5, -1.0]       # full scale maps to +-1

    stereo = whisper_server.wav_to_samples(_wav(struct.pack("<hhhh", 16384, 0, 0, -16384), channels=2))
    assert list(stereo) == [0.25, -0.25]                                       # channels averaged

    one_second_8k = whisper_server.wav_to_samples(_wav(b"\x00\x00" * 8000, rate=8000))
    assert len(one_second_8k) == 16000                                         # resampled to 16 kHz

    with pytest.raises(ValueError):
        whisper_server.wav_to_samples(_wav(b"\x00" * 100, width=1))            # 8-bit refused
    with pytest.raises(ValueError):
        whisper_server.wav_to_samples(b"not a wav file at all")
