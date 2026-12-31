"""A local voice for a sCoRE node: POST /audio/speech (OpenAI's shape) answered with the
operating system's own voice, so nothing is downloaded and nothing is added to what we ship.

Windows: System.Speech through PowerShell. macOS: `say`. Linux: the distro's `espeak-ng`.
Answers 16-bit PCM WAV, which is what the beam reads. No login: it binds loopback only.

Env: NODE_TTS_PORT (default 8002).
"""

import json
import os
import platform
import subprocess
import tempfile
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
    def do_POST(self):
        """{"input": text} in, a WAV out. The model and voice fields are accepted and ignored."""
        length = int(self.headers.get("Content-Length") or 0)
        if not self.path.endswith("/audio/speech") or not 0 < length <= MAX_REQUEST:
            self.send_error(404)
            return
        try:
            audio = speak(str(json.loads(self.rfile.read(length))["input"]))
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            self.send_error(500, str(error)[:80])
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(audio)))
        self.end_headers()
        self.wfile.write(audio)


if __name__ == "__main__":
    port = int(os.environ.get("NODE_TTS_PORT", "8002"))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
