"""A local voice for a sCoRE node: POST /audio/speech (OpenAI's shape).

Two engines. `pocket`: Kyutai's Pocket TTS, a small neural voice on the CPU (credit in NOTICE).
`system`: the operating system's own voice (Windows System.Speech, macOS `say`, Linux `espeak-ng`),
used when asked for, or when the neural voice cannot be loaded.
Answers 16-bit PCM WAV, which is what the beam reads. No login: it binds loopback only.

Env: NODE_TTS_PORT (default 8002), NODE_TTS_ENGINE (pocket | system, default pocket),
NODE_TTS_VOICE (marius | javert, default marius).
"""

import io
import json
import os
import platform
import subprocess
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# bytes: a spoken chunk is at most a few hundred characters, so anything larger is not ours
MAX_REQUEST = 16 * 1024
# seconds: the longest one chunk may take to speak into a file
SPEAK_TIMEOUT_S = 60
# samples a second for the macOS voice
MAC_RATE = 22050

# The text arrives on stdin and the file path in an environment variable, so neither is ever
# read as part of the script.
WINDOWS_SCRIPT = """
Add-Type -AssemblyName System.Speech
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voice.SetOutputToWaveFile($env:RABBLE_WAV)
$voice.Speak([Console]::In.ReadToEnd())
$voice.Dispose()
"""


# only the donated CC0 recordings: other built-in voices carry credit or non-commercial terms
VOICES = ("marius", "javert")
# a 16-bit sample's largest value: the model gives -1.0 to 1.0
FULL_SCALE = 32767


class PocketVoice:
    """Pocket TTS loaded once. One sentence at a time: the model keeps state while it speaks."""

    def __init__(self, voice: str):
        """Load the model and one voice; the first run downloads them."""
        from pocket_tts import TTSModel
        self.model = TTSModel.load_model()
        self.state = self.model.get_state_for_audio_prompt(voice)
        self.lock = threading.Lock()

    def speak(self, text: str) -> bytes:
        """`text` as a mono 16-bit WAV at the model's sample rate."""
        with self.lock:
            audio = self.model.generate_audio(self.state, text)
        samples = (audio.clamp(-1.0, 1.0) * FULL_SCALE).short().numpy().tobytes()
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)   # bytes a sample
            out.setframerate(self.model.sample_rate)
            out.writeframes(samples)
        return buffer.getvalue()


def load_engine():
    """The function that turns text into WAV bytes, chosen by NODE_TTS_ENGINE."""
    if os.environ.get("NODE_TTS_ENGINE", "pocket") != "pocket":
        return speak
    voice = os.environ.get("NODE_TTS_VOICE", VOICES[0])
    if voice not in VOICES:
        voice = VOICES[0]
    try:
        loaded = PocketVoice(voice)
    except Exception as error:   # no package, no network on the first run: still give the node a voice
        print(f"neural voice unavailable ({error}); using the system voice", flush=True)
        return speak
    print(f"voice: Pocket TTS, {voice}", flush=True)
    return loaded.speak


def speak(text: str) -> bytes:
    """`text` spoken into a WAV file, returned as its bytes."""
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / "speech.wav"
        system = platform.system()
        if system == "Windows":
            command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SCRIPT]
        elif system == "Darwin":
            command = ["say", f"--data-format=LEI16@{MAC_RATE}", "-o", str(wav), "-f", "-"]
        else:
            command = ["espeak-ng", "-w", str(wav), "--stdin"]
        subprocess.run(command, input=text.encode("utf-8"), env=dict(os.environ, RABBLE_WAV=str(wav)),
                       check=True, timeout=SPEAK_TIMEOUT_S, stdout=subprocess.DEVNULL)
        return wav.read_bytes()


class Handler(BaseHTTPRequestHandler):
    engine = staticmethod(speak)   # replaced at start by load_engine()

    def do_POST(self):
        """{"input": text} in, a WAV out. The model and voice fields are accepted and ignored."""
        length = int(self.headers.get("Content-Length") or 0)
        if not self.path.endswith("/audio/speech") or not 0 < length <= MAX_REQUEST:
            self.send_error(404)
            return
        try:
            audio = self.engine(str(json.loads(self.rfile.read(length))["input"]))
        except (ValueError, KeyError, RuntimeError, OSError, subprocess.SubprocessError) as error:
            self.send_error(500, str(error)[:80])
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(audio)))
        self.end_headers()
        self.wfile.write(audio)


if __name__ == "__main__":
    port = int(os.environ.get("NODE_TTS_PORT", "8002"))
    Handler.engine = staticmethod(load_engine())   # before listening, so "up" means ready to speak
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
