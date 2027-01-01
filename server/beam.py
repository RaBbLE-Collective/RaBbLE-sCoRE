"""
The beam: RaBbLE-Pocket's voice link to sCoRE (beam protocol v0).

Wire format: RaBbLE-Grimoire/RaBbLE-Pocket/RaBbLE-Pocket-Beam-Protocol.md.
One WebSocket per device at /api/v1/beam. A voice turn streams 16 kHz mono
PCM up while the talk button is held; on turn.end sCoRE transcribes it (Groq
Whisper), runs it through RaBbLE (the persona system prompt, a Groq chain
pinned for speed, the device's recent conversation), streams the reply text
back as it's written, and speaks it (Groq Orpheus) in chunks so the first one
plays while the rest is still being written.

Auth: the device sends "Authorization: Bearer <token>". Accepted: a device key
(rbdv_..., minted by a member for their Pocket), an entity account's key, or a
member/admin JWT. A Pocket belongs to a real member account (S347): the shared
BEAM_DEVICE_TOKEN and guest keys are refused unless BEAM_ALLOW_GUEST_POCKETS=true
(testing only). The refusal closes with code 4401 and reason "key not accepted: ..."
(or "device key required" when no key was sent). BEAM_ALLOW_GUEST=true opens the
beam with no token on a trusted LAN for bench testing. Every turn, speech request
and capture is metered per account (usage.py): over a limit the device gets
error "USAGE LIMIT REACHED" before the model is called.

Env:
  GROQ_API_KEY         speech-to-text, text-to-speech and the default chain (not needed when
                       BEAM_STT_URL, BEAM_TTS_URL and BEAM_LLM_CHAIN all point at local servers)
  BEAM_DEVICE_TOKEN    the shared token (only honoured with BEAM_ALLOW_GUEST_POCKETS=true)
  BEAM_ALLOW_GUEST_POCKETS  true: accept BEAM_DEVICE_TOKEN and guest-tier keys (testing only, default false)
  BEAM_ALLOW_GUEST     true: no token needed (local dev only)
  BEAM_LLM_CHAIN       provider:model,... (default Groq gpt-oss-20b, then gpt-oss-120b)
                       a linked, healthy laptop node (server/node.py) is tried first per turn
  BEAM_STT_URL         base URL of an OpenAI-compatible speech-to-text server, e.g. http://127.0.0.1:8001/v1
                       (default Groq). Local mode: whisper.cpp's whisper-server.
  BEAM_STT_KEY         bearer key for BEAM_STT_URL (optional for a local server)
  BEAM_STT_MODEL       default whisper-large-v3-turbo (Groq); a local server names its own, e.g. small.en
  BEAM_TTS_URL         base URL of an OpenAI-compatible text-to-speech server (default Groq). Must answer 16-bit PCM WAV.
  BEAM_TTS_KEY         bearer key for BEAM_TTS_URL (optional for a local server)
  BEAM_TTS_MODEL       default canopylabs/orpheus-v1-english (Groq); a local server names its own
  BEAM_TTS_VOICE       the voice when the device doesn't pick one (default daniel)
  BEAM_TTS_VOICES      the voices a device may pick per turn (default daniel,austin,troy)
  BEAM_NODE_DEADLINE_S seconds to wait for a linked laptop node before falling back (default 25)
  BEAM_HISTORY_TURNS   conversation turns remembered per device (default 8)
  BEAM_CAPTURE_MAX_S   longest capture recording accepted, seconds (default 600)
  GUEST_DAILY_TURNS    turns per UTC day shared by all per-device guest accounts (default 400)
"""

import array
import asyncio
import hmac
import io
import json
import logging
import os
import re
import struct
import time
import wave

import httpx
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import agents
import facts
import skills
import audit
import auth
import capture
import groqmeter
import guests
import llm
import node
import devices
import pocket_store
import translate
import usage
from fastapi import HTTPException
from tools import server_time

logger = logging.getLogger("rabble.beam")
router = APIRouter()

PROTO = "rabble-beam/0"
KIND_MIC, KIND_REPLY, CODEC_PCM16 = 0x01, 0x02, 0x00
RATE = 16000
FRAME_BYTES = RATE * 2 * 40 // 1000          # 40 ms of reply speech per frame
MAX_NOTE_BYTES = RATE * 2 * 30               # 30 s: the device stops at 15
CAPTURE_MAX_S = int(os.getenv("BEAM_CAPTURE_MAX_S", "600"))
MAX_CAPTURE_BYTES = RATE * 2 * CAPTURE_MAX_S
STT_SEGMENT_BYTES = RATE * 2 * 300           # Whisper gets at most 5 min per request
SHAPE_TIMEOUT_S = 20                         # past this a capture goes out unshaped
KEEP_NOTES, KEEP_NOTES_S = 20, 24 * 3600

GROQ = "https://api.groq.com/openai/v1"
STT_URL = os.getenv("BEAM_STT_URL", "").strip().rstrip("/") or GROQ     # where speech-to-text goes
TTS_URL = os.getenv("BEAM_TTS_URL", "").strip().rstrip("/") or GROQ     # where text-to-speech goes
STT_PROVIDER = "groq" if STT_URL == GROQ else "local"                   # the label usage rows carry
TTS_PROVIDER = "groq" if TTS_URL == GROQ else "local"
STT_MODEL = os.getenv("BEAM_STT_MODEL", "whisper-large-v3-turbo")
TTS_MODEL = os.getenv("BEAM_TTS_MODEL", "canopylabs/orpheus-v1-english")
TTS_VOICE = os.getenv("BEAM_TTS_VOICE", "daniel")
TTS_VOICES = {v.strip() for v in os.getenv("BEAM_TTS_VOICES", "daniel,austin,troy").split(",") if v.strip()}
TTS_MAX_CHARS = 195                          # Orpheus takes at most 200 per request
TTS_FIRST_MIN = 40                           # the first chunk goes at its first sentence past this
HISTORY_TURNS = int(os.getenv("BEAM_HISTORY_TURNS", "8"))
DEFAULT_CHAIN = "groq:openai/gpt-oss-20b,groq:openai/gpt-oss-120b"
# gpt-oss reasons before it answers; keep that short, it's a conversation.
LLM_EXTRA = {"reasoning_effort": os.getenv("BEAM_REASONING_EFFORT", "low")}

VOICE_PROMPT = """

---
You are speaking aloud, through RaBbLE-Pocket: a small round pendant the human \
wears, with your eyes on its screen. They talk by holding its button; you answer \
in speech.
- Reply in one to three short spoken sentences unless they ask for more.
- Plain speech only: no markdown, lists, code, emoji, URLs or stage directions.
- Write numbers, units and symbols the way they're said.
- What they said came through speech recognition: if it's garbled, say so briefly."""

# Recent conversation per device, so the pendant holds the thread across turns
# and reconnects. In memory: a restart (or Render's cold sleep) forgets it.
_history: dict[str, list[dict]] = {}

# Assembled capture notes per user and device, kept until the device answers
# note.saved, so a note that didn't reach the device is sent again on the next
# connection. Same caveat: in memory only.
_kept: dict[str, list[dict]] = {}


def _keep_note(key: str, note: dict):
    notes = _kept.setdefault(key, [])
    notes[:] = [n for n in notes if n["id"] != note["id"]] + [note]
    _prune_kept(key)


def _prune_kept(key: str):
    notes = [n for n in _kept.get(key, []) if time.time() - n["ts"] < KEEP_NOTES_S]
    notes = notes[-KEEP_NOTES:]
    if notes:
        _kept[key] = notes
    else:
        _kept.pop(key, None)


# ── Auth ──────────────────────────────────────────────────────────────────────

def _pin_guest(user: dict) -> dict:
    """Per-device guests (tier "guest") run on Groq only, whatever BEAM_LLM_CHAIN says."""
    return {**user, "llm_backend": guests.BACKEND} if guests.is_guest(user) else user


REASON_NO_KEY = "device key required"
REASON_BAD_KEY = "key not accepted: pair this Pocket with a member account"


def _guest_pockets() -> bool:
    """BEAM_ALLOW_GUEST_POCKETS=true (testing only, default false): the shared BEAM_DEVICE_TOKEN and
    guest-tier keys are accepted again. Production leaves it off: a Pocket is paired to a member account."""
    return os.getenv("BEAM_ALLOW_GUEST_POCKETS", "").lower() in ("1", "true", "yes")


def _bearer(ws: WebSocket) -> str:
    header = ws.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def _authorize(ws: WebSocket) -> dict | None:
    """Who the device is, or None. Accepted: a device key (rbdv_, tied to a member account), an entity
    account's key, a member or admin JWT. Refused: the shared BEAM_DEVICE_TOKEN, guest-tier keys and JWTs,
    the shared admin key and plain member API keys, unless BEAM_ALLOW_GUEST_POCKETS=true (the first two
    kinds only). BEAM_ALLOW_GUEST=true (no token, LAN bench) is a separate, older opt-in."""
    token = _bearer(ws)
    device_token = os.getenv("BEAM_DEVICE_TOKEN", "").strip()
    guests_ok = _guest_pockets()
    if token:
        if device_token and hmac.compare_digest(token.encode(), device_token.encode()):
            return {"sub": "pocket", "name": "RaBbLE-Pocket", "tier": "pro"} if guests_ok else None
        from auth_routes import verify_api_key  # avoid circular at module load
        user = verify_api_key(token)
        if user:
            tier = user.get("tier", "free")
            if user["id"] == "admin":                       # the shared admin key is not an account
                return None
            if not (token.startswith("rbdv_") or tier == "entity" or (tier == "guest" and guests_ok)):
                return None                                 # plain member API keys, and guests unless allowed
            claims = {"sub": user["id"], "name": user["name"], "tier": tier}
            if user.get("device_id"):
                claims["device_id"] = user["device_id"]
            return _pin_guest(claims)
        try:
            claims = auth.decode_token(token)
        except Exception:
            return None
        if claims.get("tier") == "guest" and not guests_ok:
            return None
        if claims.get("sub") in ("guest", "pocket"):        # the shared demo guest and shared-token identities
            return None
        return _pin_guest(claims)
    if os.getenv("BEAM_ALLOW_GUEST", "").lower() in ("1", "true", "yes"):
        return {"sub": "guest", "name": "Guest", "tier": "free"}
    return None


# ── Audio ─────────────────────────────────────────────────────────────────────

def _wav(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _to_pcm16k(wav_bytes: bytes) -> bytes:
    """Any 16-bit PCM WAV to 16 kHz mono 16-bit little-endian, linear interpolation."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"unsupported WAV sample width {width}")
    samples = array.array("h", frames)
    if channels > 1:
        samples = array.array("h", (sum(samples[i:i + channels]) // channels
                                    for i in range(0, len(samples), channels)))
    if rate == RATE:
        return samples.tobytes()
    n_out = int(len(samples) * RATE / rate)
    step = rate / RATE
    out = array.array("h", bytes(2 * n_out))
    last = len(samples) - 1
    for i in range(n_out):
        pos = i * step
        j = int(pos)
        frac = pos - j
        a = samples[j]
        b = samples[j + 1] if j < last else a
        out[i] = int(a + (b - a) * frac)
    return out.tobytes()


# ── Speech (Groq, or a local OpenAI-compatible server) ───────────────────────

class SpeechLimited(Exception):
    """The speech provider said 429: out of speech quota for now."""


def _speech_headers(base: str, key_env: str) -> dict:
    """Auth for a speech call. Groq needs GROQ_API_KEY. Any other server uses `key_env` when set
    and no auth header at all when not (a local server on the LAN usually has none)."""
    if base == GROQ:
        key = os.getenv("GROQ_API_KEY", "")
        if not key:
            raise RuntimeError("GROQ_API_KEY is not set")
        return {"Authorization": f"Bearer {key}"}
    key = os.getenv(key_env, "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


# Whisper writes a note, not words, for a clip with no speech: [BLANK_AUDIO], (wind), [ Silence ]
_NOTE_ONLY = re.compile(r"^(\s*(\[[^\]]*\]|\([^)]*\))[\s.]*)+$")


def spoken_words(text: str) -> str:
    """The transcript, or "" when it holds only such notes, so silence is not sent to the model."""
    return "" if _NOTE_ONLY.match(text) else text


async def transcribe(client: httpx.AsyncClient, pcm: bytes, timeout: float = 30) -> str:
    response = await client.post(
        f"{STT_URL}/audio/transcriptions",
        headers=_speech_headers(STT_URL, "BEAM_STT_KEY"),
        files={"file": ("note.wav", _wav(pcm), "audio/wav")},
        data={"model": STT_MODEL, "response_format": "json", "temperature": "0"},
        timeout=timeout,
    )
    if STT_PROVIDER == "groq":
        groqmeter.record("stt", STT_MODEL, response.headers)
    if response.status_code == 429:
        raise SpeechLimited("speech-to-text")
    if response.status_code != 200:
        raise RuntimeError(f"STT {response.status_code}: {response.text[:200]}")
    return spoken_words((response.json().get("text") or "").strip())


async def synthesize(client: httpx.AsyncClient, text: str, voice: str = TTS_VOICE) -> bytes:
    response = await client.post(
        f"{TTS_URL}/audio/speech",
        headers=_speech_headers(TTS_URL, "BEAM_TTS_KEY"),
        json={"model": TTS_MODEL, "voice": voice, "input": text, "response_format": "wav"},
        timeout=30,
    )
    if TTS_PROVIDER == "groq":
        groqmeter.record("tts", TTS_MODEL, response.headers)
    if response.status_code == 429:
        raise SpeechLimited("text-to-speech")
    if response.status_code != 200:
        raise RuntimeError(f"TTS {response.status_code}: {response.text[:200]}")
    return await asyncio.to_thread(_to_pcm16k, response.content)


# ── Speech chunking ───────────────────────────────────────────────────────────

_SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*\s")


def _speakable(text: str) -> str:
    """What the voice should say: markdown and emoji the model slipped in, out."""
    text = re.sub(r"[*_`#>~]|\[(.*?)\]\(.*?\)", lambda m: m.group(1) or "", text)
    text = re.sub(r"[\U0001F000-\U0001FFFF☀-➿]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class Chunker:
    """Cuts streamed reply text into TTS requests: the first as soon as there's
    a sentence (so speech starts early), then as close to the 200-character cap
    as sentences allow (the free plan allows 100 TTS requests a day)."""

    def __init__(self):
        self.buf = ""
        self.first = True

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out = []
        while True:
            cut = self._cut(final=False)
            if cut is None:
                return out
            out.append(cut)

    def flush(self) -> list[str]:
        out = []
        while self.buf.strip():
            out.append(self._cut(final=True))
        return out

    def _cut(self, final: bool) -> str | None:
        ends = [m.end() for m in _SENTENCE_END.finditer(self.buf)]
        fitting = [e for e in ends if e <= TTS_MAX_CHARS]
        at = None
        if self.first:
            enough = [e for e in fitting if e >= TTS_FIRST_MIN]
            at = enough[0] if enough else None
        elif fitting and (final or len(self.buf) > TTS_MAX_CHARS):
            at = fitting[-1]   # as many whole sentences as fit
        if at is None and (final or len(self.buf) > TTS_MAX_CHARS):
            if len(self.buf) <= TTS_MAX_CHARS:
                at = len(self.buf)
            else:   # one long sentence: break at a space
                at = self.buf.rfind(" ", 0, TTS_MAX_CHARS) + 1 or TTS_MAX_CHARS
        if at is None:
            return None
        chunk, self.buf = self.buf[:at], self.buf[at:]
        self.first = False
        return chunk.strip()


# ── A session ─────────────────────────────────────────────────────────────────

class BeamSession:
    def __init__(self, ws: WebSocket, user: dict):
        self.ws = ws
        self.user = user
        self.device = "unknown"
        self.send_lock = asyncio.Lock()
        self.turn: int | None = None
        self.turn_mode = "voice"
        self.speak = True
        self.lang = translate.DEFAULT_LANG
        self.voice = TTS_VOICE
        self.note_id = None
        self.started = None
        self.tz = None
        self.pcm = bytearray()
        self.task: asyncio.Task | None = None
        self.client = httpx.AsyncClient()
        chain_env = os.getenv("BEAM_LLM_CHAIN", "").strip() or DEFAULT_CHAIN
        self.chain = llm.parse_model_chain(chain_env)
        if guests.is_guest(user):
            self.chain = [n for n in self.chain if n["provider"] == "groq"] or llm.parse_model_chain(DEFAULT_CHAIN)

    def turn_chain(self) -> list[dict]:
        """Voice turns: the owner's laptop node first when one is linked and healthy,
        then BEAM_LLM_CHAIN. Capture shaping keeps plain self.chain (spec D4)."""
        if guests.is_guest(self.user):
            return self.chain   # a guest has no node of its own
        return [{**n, "device_id": self.device} for n in node.node_route(self.user["sub"])] + self.chain

    async def send(self, msg: dict):
        async with self.send_lock:
            await self.ws.send_text(json.dumps(msg))

    async def send_audio(self, turn: int, pcm: bytes):
        header = bytes([KIND_REPLY, CODEC_PCM16]) + struct.pack("<H", turn & 0xFFFF)
        # A little ahead of real time: the device buffers ~4 s and pushes back.
        start = time.monotonic()
        sent_s = 0.0
        for i in range(0, len(pcm), FRAME_BYTES):
            async with self.send_lock:
                await self.ws.send_bytes(header + pcm[i:i + FRAME_BYTES])
            sent_s += min(FRAME_BYTES, len(pcm) - i) / (RATE * 2)
            ahead = sent_s - (time.monotonic() - start) * 1.25
            if ahead > 1.0:
                await asyncio.sleep(ahead - 1.0)

    def history_key(self) -> str:
        return f"{self.user['sub']}:{self.device}"

    def persist(self, what: str, fn, *args):
        """Keep Pocket data for real member accounts only. A store failure is logged, never raised:
        a turn or capture must not break because the portal copy could not be written."""
        if not pocket_store.persists(self.user):
            return None
        try:
            return fn(self.user["sub"], *args)
        except Exception as exc:
            logger.warning("beam could not persist %s: %s", what, type(exc).__name__)
            return None

    # ── messages ──

    async def on_text(self, raw: str):
        msg = json.loads(raw)
        kind, turn = msg.get("type"), msg.get("turn")
        if kind == "hello":
            self.device = str(msg.get("device", "unknown"))[:40]
            logger.info("beam hello device=%s fw=%s proto=%s user=%s",
                        self.device, msg.get("fw"), msg.get("proto"), self.user["sub"])
            if self.user.get("device_id") and msg.get("fw"):   # a paired Pocket: remember which firmware it runs
                try:
                    devices.note_firmware(self.user["device_id"], msg.get("fw"))
                except Exception as exc:
                    logger.warning("could not record firmware version: %s", exc)
            # time: UTC seconds (tools.server_time), so the device sets its clock on every
            # connect; it adds half the round trip.
            await self.send({"type": "ready", "name": "sCoRE", "time": server_time()["time"]})
            await self.resend_kept()
        elif kind == "turn.begin":
            self.cancel_task()
            self.turn, self.turn_mode = turn, msg.get("mode", "voice")
            self.speak = bool(msg.get("speak", True)) and self.turn_mode in ("voice", "translate")
            self.lang = translate.clean_lang(msg.get("lang"))
            voice = str(msg.get("voice", "")).lower()
            self.voice = voice if voice in TTS_VOICES else TTS_VOICE
            self.pcm = bytearray()
            if self.turn_mode == "capture":
                self.speak = False
                self.note_id, self.started, self.tz = msg.get("id"), msg.get("started"), msg.get("tz")
                if msg.get("text") is not None:   # typed capture: no speech to wait for
                    await self.send({"type": "sent", "turn": turn})
                    self.task = asyncio.create_task(self.run_capture(turn, text=str(msg["text"])))
            elif self.turn_mode == "text":
                text = str(msg.get("text", ""))
                await self.send({"type": "sent", "turn": turn})
                self.task = asyncio.create_task(self.run_turn(turn, text=text))
        elif kind == "turn.end" and turn == self.turn and self.turn_mode in ("voice", "capture", "translate"):
            pcm, self.pcm = bytes(self.pcm), bytearray()
            await self.send({"type": "sent", "turn": turn})
            if self.turn_mode == "capture":
                self.task = asyncio.create_task(self.run_capture(turn, pcm=pcm))
            elif self.turn_mode == "translate":
                self.task = asyncio.create_task(self.run_turn(turn, pcm=pcm, lang=self.lang))
            else:
                self.task = asyncio.create_task(self.run_turn(turn, pcm=pcm))
        elif kind == "note.saved":
            key = self.history_key()
            left = [n for n in _kept.get(key, []) if n["id"] != msg.get("id")]
            if left:
                _kept[key] = left
            else:
                _kept.pop(key, None)
        elif kind == "new_convo":
            # A fresh thread: forget this device's recent history (everyone) and rotate the kept
            # conversation (members only; others get null).
            _history.pop(self.history_key(), None)
            cid = self.persist("new conversation", pocket_store.new_conversation, self.device)
            await self.send({"type": "convo_new", "id": cid})
        elif kind == "turn.cancel":
            if turn == self.turn:
                self.cancel_task()
                self.turn = None

    def on_audio(self, data: bytes):
        if len(data) < 4 or data[0] != KIND_MIC or data[1] != CODEC_PCM16 or self.turn is None:
            return
        if struct.unpack("<H", data[2:4])[0] != self.turn & 0xFFFF:
            return
        cap = MAX_CAPTURE_BYTES if self.turn_mode == "capture" else MAX_NOTE_BYTES
        if len(self.pcm) < cap:
            self.pcm += data[4:4 + cap - len(self.pcm)]

    def cancel_task(self):
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None

    # ── usage ──

    def rec(self, kind: str, **fields) -> None:
        """One usage row for this account (never raises). The device is the name it sent in hello."""
        usage.record(self.user, kind, device=self.device if self.device != "unknown" else None, **fields)

    async def usage_ok(self, turn: int, kind: str, amount: float = 0.0) -> bool:
        """The account's allowance, before the call. Over it, the device is told and nothing is spent."""
        try:
            usage.check(self.user, kind, amount)
            return True
        except HTTPException as exc:
            logger.info("beam usage limit: user=%s kind=%s", self.user["sub"], kind)
            await self.send({"type": "error", "turn": turn, "text": "USAGE LIMIT REACHED", "reason": str(exc.detail)})
            return False

    async def stt(self, pcm: bytes, workflow: str, timeout: float = 30) -> str:
        t0 = time.monotonic()
        status = 200
        try:
            return await (transcribe(self.client, pcm) if timeout == 30 else transcribe(self.client, pcm, timeout=timeout))
        except SpeechLimited:
            status = 429
            raise
        except Exception:
            status = 500
            raise
        finally:
            self.rec("stt", workflow=workflow, provider=STT_PROVIDER, model=STT_MODEL, status=status,
                     audio_s=len(pcm) / (RATE * 2), ms=(time.monotonic() - t0) * 1000)

    async def tts(self, text: str) -> bytes:
        t0 = time.monotonic()
        status, pcm = 200, b""
        try:
            pcm = await synthesize(self.client, text, self.voice)
            return pcm
        except SpeechLimited:
            status = 429
            raise
        except Exception:
            status = 500
            raise
        finally:
            self.rec("tts", workflow="voice", provider=TTS_PROVIDER, model=TTS_MODEL, status=status, chars=len(text),
                     audio_s=len(pcm) / (RATE * 2), ms=(time.monotonic() - t0) * 1000)

    # ── a turn ──

    async def guest_ok(self, turn: int) -> bool:
        """A per-device guest spends one of the day's shared turns; out of them, the device is told."""
        if not guests.is_guest(self.user):
            return True
        reason = guests.spend(self.user["sub"])
        if reason is None:
            return True
        logger.info("beam guest refused: %s", reason)
        await self.send({"type": "error", "turn": turn, "text": "GUEST LIMIT REACHED", "reason": reason})
        return False

    async def run_turn(self, turn: int, pcm: bytes | None = None, text: str | None = None,
                       lang: str | None = None):
        """A voice or text turn; with lang, a translate turn: same wire, but the model only
        translates (plain chain, no node, no history) and the speech is the translation."""
        t0 = time.monotonic()
        marks = {}
        workflow = "translate" if lang else "voice"
        try:
            if pcm is not None:
                secs = len(pcm) / (RATE * 2)
                if secs < 0.3:
                    await self.send({"type": "error", "turn": turn, "text": "TOO SHORT TO HEAR"})
                    return
                if not await self.usage_ok(turn, "stt", secs):   # the account's allowance, before any speech or model call
                    return
            if not await self.usage_ok(turn, "turn"):
                return
            if pcm is not None:
                text = await self.stt(pcm, workflow)
                marks["stt"] = time.monotonic() - t0
                logger.info("beam heard %.1fs -> %r (%.2fs)", secs, text, marks["stt"])
                if not text:
                    await self.send({"type": "error", "turn": turn, "text": "DIDN'T CATCH THAT"})
                    return
                await self.send({"type": "heard", "turn": turn, "text": text, "final": True})
            if not await self.guest_ok(turn):   # after the TOO SHORT and STT checks: those cost no guest turn
                return

            if lang:
                history = None
                system, messages = translate.build_prompt(text, lang)
                chain = self.chain
            else:
                history = _history.setdefault(self.history_key(), [])
                messages = history + [{"role": "user", "content": text}]
                if agents.small_prompt_wanted():
                    system = agents.RABBLE_SYSTEM_SMALL + VOICE_PROMPT + facts.prompt_lines(text)
                else:
                    system = agents.rabble_system_prompt("default", "fast") + VOICE_PROMPT
                chain = self.turn_chain()
            # a node's own abilities (timers, weather, lookups): an answer, or something to answer from
            found = skills.NOTHING
            if not lang and skills.enabled():
                found = await skills.handle(text, self.history_key())
                system += found.context

            # Speech runs beside the writing: a queue of chunks, said in order.
            speech: asyncio.Queue[str | None] = asyncio.Queue()
            speaker = asyncio.create_task(self.speak_chunks(turn, speech, marks, t0)) if self.speak else None
            chunker = Chunker()
            reply = []
            sink: dict = {}
            tl, ustatus = time.monotonic(), 499
            try:
                if found.say:
                    pieces = skills.spoken(found.say)
                else:
                    pieces = llm.stream_chat(messages, system, model_tier="fast", chain=chain, user=self.user,
                                             max_tokens=600, extra_body=LLM_EXTRA, sink=sink)
                async for piece in pieces:
                    if "first_text" not in marks:
                        marks["first_text"] = time.monotonic() - t0
                    reply.append(piece)
                    await self.send({"type": "reply", "turn": turn, "text": piece})
                    if speaker:
                        for chunk in chunker.feed(piece):
                            await speech.put(chunk)
                ustatus = 200
            except asyncio.CancelledError:
                raise
            except Exception:
                ustatus = 500
                raise
            finally:
                self.rec("turn", workflow=workflow, status=ustatus, ms=(time.monotonic() - tl) * 1000, **sink)
            if speaker:
                for chunk in chunker.flush():
                    await speech.put(chunk)
                await speech.put(None)
                await speaker

            full = "".join(reply).strip()
            if history is not None:
                history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": full}])
                del history[:-2 * HISTORY_TURNS]
                self.persist("turn", pocket_store.append_turns, self.device,
                             [("user", text), ("assistant", full)])
            await self.send({"type": "done", "turn": turn})
            marks["done"] = time.monotonic() - t0
            logger.info("beam turn %s done: %s", turn, " ".join(f"{k}={v:.2f}s" for k, v in marks.items()))
            audit.log(user_id=self.user["sub"], action="beam", tier="fast", workflow_type=workflow, status=200)
        except asyncio.CancelledError:
            raise
        except SpeechLimited as exc:
            logger.warning("beam %s rate-limited", exc)
            await self.send({"type": "error", "turn": turn, "text": "SPEECH LIMIT REACHED"})
        except Exception as exc:
            logger.exception("beam turn %s failed", turn)
            audit.log(user_id=self.user["sub"], action="beam", tier="fast", workflow_type=workflow,
                      status=500, error=str(exc))
            try:
                await self.send({"type": "error", "turn": turn, "text": "sCoRE HIT A SNAG"})
            except Exception:
                pass

    # ── a capture ──

    async def run_capture(self, turn: int, pcm: bytes | None = None, text: str | None = None):
        """A note, not a conversation: transcribe, shape, send the file. No reply,
        no speech, and the conversation history is never touched."""
        t0 = time.monotonic()
        try:
            source, duration = "text", None
            if pcm is not None:
                source, duration = "voice", round(len(pcm) / (RATE * 2))
                if len(pcm) / (RATE * 2) < 0.3:
                    await self.send({"type": "error", "turn": turn, "text": "TOO SHORT TO HEAR"})
                    return
                if not await self.usage_ok(turn, "stt", len(pcm) / (RATE * 2)):
                    return
            if not await self.usage_ok(turn, "turn"):   # the shaping call is a turn; checked up front so nothing is lost after the cost
                return
            if pcm is not None:
                # Whisper takes long audio badly (and a body limit): 5 min at a time.
                texts = [await self.stt(pcm[i:i + STT_SEGMENT_BYTES], "capture", timeout=120)
                         for i in range(0, len(pcm), STT_SEGMENT_BYTES)]
                text = " ".join(t for t in texts if t)
            text = (text or "").strip()
            if not text:
                await self.send({"type": "error", "turn": turn, "text": "DIDN'T CATCH THAT"})
                return
            if source == "voice":
                await self.send({"type": "heard", "turn": turn, "text": text, "final": True})
            if not await self.guest_ok(turn):
                return

            shaped = await self.shape(text, source)
            created = capture.local_time(self.started, self.tz)
            note_id = capture.safe_id(self.note_id, self.started or time.time(), self.tz, turn)
            md = capture.assemble_note(note_id, created, self.device, source, duration, text, shaped)
            note = {"id": note_id, "title": capture.note_title(md), "md": md,
                    "path": capture.note_path(note_id, created), "ts": time.time()}
            self.persist("note", pocket_store.save_note, note_id, self.device, note["title"], source,
                         created.isoformat(), md, note["ts"])
            _keep_note(self.history_key(), note)   # kept first: the link may drop mid-send
            await self.send_note(turn, note)
            await self.send({"type": "done", "turn": turn})
            logger.info("beam capture %s done: %s %.2fs shaped=%s", note_id, source,
                        time.monotonic() - t0, bool(shaped))
            audit.log(user_id=self.user["sub"], action="beam", tier="fast", workflow_type="capture", status=200)
        except asyncio.CancelledError:
            raise
        except SpeechLimited as exc:
            logger.warning("beam %s rate-limited", exc)
            await self.send({"type": "error", "turn": turn, "text": "SPEECH LIMIT REACHED"})
        except Exception as exc:
            logger.exception("beam capture %s failed", turn)
            audit.log(user_id=self.user["sub"], action="beam", tier="fast", workflow_type="capture",
                      status=500, error=str(exc))
            try:
                await self.send({"type": "error", "turn": turn, "text": "sCoRE HIT A SNAG"})
            except Exception:
                pass

    async def shape(self, transcript: str, source: str) -> dict | None:
        """One fast-tier call for title, tags, summary and notes; None on any
        failure, so the note still goes out with the transcript alone."""
        system, messages = capture.build_prompt(transcript, source)

        sink: dict = {}

        async def collect() -> str:
            return "".join([p async for p in llm.stream_chat(
                messages, system, model_tier="fast", chain=self.chain,
                user=self.user, max_tokens=2000, extra_body=LLM_EXTRA, sink=sink)])
        t0, status = time.monotonic(), 200
        try:
            return capture.parse_shaped(await asyncio.wait_for(collect(), SHAPE_TIMEOUT_S))
        except asyncio.CancelledError:
            status = 499
            raise
        except Exception as exc:   # includes the timeout
            status = 500
            logger.warning("beam capture shaping failed: %r", exc)
            return None
        finally:
            self.rec("turn", workflow="capture", status=status, ms=(time.monotonic() - t0) * 1000, **sink)

    async def send_note(self, turn: int, note: dict):
        parts = capture.split_parts(note["md"])
        for seq, part in enumerate(parts):
            await self.send({"type": "note", "turn": turn, "id": note["id"], "title": note["title"],
                             "path": note["path"], "seq": seq, "last": seq == len(parts) - 1, "md": part})

    async def resend_kept(self):
        key = self.history_key()
        _prune_kept(key)
        for note in list(_kept.get(key, [])):
            await self.send_note(0, note)

    async def speak_chunks(self, turn: int, speech: asyncio.Queue, marks: dict, t0: float):
        """Synthesizes each chunk while the one before plays; out of quota, the
        rest of the reply stays text."""
        pending: asyncio.Task | None = None
        quiet = False
        while True:
            chunk = await speech.get()
            nxt = None
            if chunk and not quiet:
                text = _speakable(chunk)
                if text:
                    try:
                        usage.check(self.user, "tts")
                        nxt = asyncio.create_task(self.tts(text))
                    except HTTPException:
                        logger.info("beam TTS over the usage limit: rest of the reply is text only")
                        quiet = True
            if pending:
                try:
                    pcm = await pending
                    if "first_audio" not in marks:
                        marks["first_audio"] = time.monotonic() - t0
                    await self.send_audio(turn, pcm)
                except SpeechLimited:
                    logger.warning("beam TTS rate-limited: rest of the reply is text only")
                    quiet = True
                    if nxt:
                        nxt.cancel()
                        nxt = None
                except Exception as exc:
                    logger.warning("beam TTS failed: %s", exc)
            pending = nxt
            if chunk is None:
                return

    async def close(self):
        self.cancel_task()
        await self.client.aclose()


@router.websocket("/api/v1/beam")
async def beam(ws: WebSocket):
    user = await asyncio.to_thread(_authorize, ws)   # a local node's key check may wait on the network
    if not user:
        presented = bool(_bearer(ws))
        logger.warning("beam refused: %s from %s", "key not accepted" if presented else "no key",
                       ws.client.host if ws.client else "?")
        await ws.close(code=4401, reason=REASON_BAD_KEY if presented else REASON_NO_KEY)
        return
    await ws.accept()
    session = BeamSession(ws, user)
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                session.on_audio(msg["bytes"])
            elif msg.get("text") is not None:
                try:
                    await session.on_text(msg["text"])
                except (ValueError, KeyError) as exc:
                    logger.warning("beam bad message: %s", exc)
    except WebSocketDisconnect:
        pass
    finally:
        await session.close()
        logger.info("beam closed device=%s", session.device)
