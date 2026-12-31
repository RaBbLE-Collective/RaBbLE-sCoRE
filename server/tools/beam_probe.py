"""
beam_probe: act as a Pocket for one voice turn, to test a sCoRE's beam without the hardware.

Sends a WAV file to a beam endpoint exactly as the firmware does (hello, turn.begin, 40 ms of
16 kHz mono PCM at a time, turn.end), then prints what comes back with timings: the transcript the
server heard, the reply text, and how much reply speech arrived and when the first of it did.

    BEAM_KEY=<device key or test token> python tools/beam_probe.py ws://192.168.1.50:8000/api/v1/beam hello.wav

The key is read from the BEAM_KEY environment variable (never an argument, so it stays out of shell
history); leave it unset for a beam started with BEAM_ALLOW_GUEST=true. The WAV must be 16-bit PCM;
other rates and stereo are converted. --out reply.wav saves the reply speech. Exit status 1 when the
turn ends in an error or no reply speech arrives.
"""

import argparse
import array
import asyncio
import io
import json
import os
import struct
import sys
import time
import wave

import websockets

RATE = 16000                         # Hz: the beam's one audio format
FRAME_BYTES = RATE * 2 * 40 // 1000  # 40 ms of 16-bit mono: the firmware's frame size (1280 bytes)
KIND_MIC = 0x01                      # binary frame kinds, see RaBbLE-Pocket-Beam-Protocol.md
KIND_REPLY = 0x02
CODEC_PCM = 0x00
TURN = 1
TURN_TIMEOUT_S = 90.0                # the device itself gives up on a turn after 60 s; this is a little longer


def read_pcm(path: str) -> bytes:
    """A 16-bit PCM WAV as 16 kHz mono 16-bit little-endian bytes (linear resampling, stereo averaged)."""
    with wave.open(path, "rb") as wav:
        rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
        frames = wav.readframes(wav.getnframes())
    if width != 2:
        sys.exit(f"{path}: need 16-bit PCM, got {8 * width}-bit")
    samples = array.array("h", frames)
    if channels > 1:
        samples = array.array("h", (sum(samples[i:i + channels]) // channels for i in range(0, len(samples), channels)))
    if rate != RATE:
        out_len = int(len(samples) * RATE / rate)
        last = len(samples) - 1
        resampled = array.array("h", bytes(2 * out_len))
        for i in range(out_len):
            pos = i * rate / RATE
            j = int(pos)
            nxt = samples[j + 1] if j < last else samples[j]
            resampled[i] = int(samples[j] + (nxt - samples[j]) * (pos - j))
        samples = resampled
    return samples.tobytes()


def wav_bytes(pcm: bytes) -> bytes:
    """Wrap raw 16-bit PCM in a WAV header."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm)
    return buf.getvalue()


async def probe(url: str, pcm: bytes, speak: bool, out_path: str | None) -> int:
    """Play one question into a beam and print what comes back."""
    key = os.getenv("BEAM_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    reply_pcm = bytearray()
    first_audio_s = None
    status = 1
    async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
        await ws.send(json.dumps({"type": "hello", "proto": "rabble-beam/0", "device": "RaBbLE-Probe", "fw": "probe",
                                  "audio": {"rate": RATE, "format": "pcm_s16le", "channels": 1}}))
        await ws.send(json.dumps({"type": "turn.begin", "turn": TURN, "mode": "voice", "speak": speak}))
        header = struct.pack("<BBH", KIND_MIC, CODEC_PCM, TURN & 0xFFFF)
        for start in range(0, len(pcm), FRAME_BYTES):
            await ws.send(header + pcm[start:start + FRAME_BYTES])
        await ws.send(json.dumps({"type": "turn.end", "turn": TURN}))
        ended_at = time.monotonic()
        print(f"sent {len(pcm) / (RATE * 2):.1f} s of speech")

        deadline = ended_at + TURN_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=deadline - time.monotonic())
            except asyncio.TimeoutError:
                break
            elapsed = time.monotonic() - ended_at
            if isinstance(msg, bytes):
                if len(msg) > 4 and msg[0] == KIND_REPLY:
                    if first_audio_s is None:
                        first_audio_s = elapsed
                        print(f"[{elapsed:5.2f}s] first reply speech")
                    reply_pcm += msg[4:]
                continue
            data = json.loads(msg)
            kind = data.get("type")
            if kind == "heard" and data.get("final"):
                print(f"[{elapsed:5.2f}s] heard: {data.get('text')!r}")
            elif kind == "reply":
                print(f"[{elapsed:5.2f}s] reply: {data.get('text')!r}")
            elif kind == "error":
                print(f"[{elapsed:5.2f}s] ERROR: {data.get('text')} {data.get('reason', '')}")
                return 1
            elif kind == "done":
                print(f"[{elapsed:5.2f}s] done")
                status = 0
                break
            elif kind in ("ready", "sent"):
                print(f"[{elapsed:5.2f}s] {kind}")
    seconds = len(reply_pcm) / (RATE * 2)
    print(f"reply speech: {seconds:.1f} s" + (f", first after {first_audio_s:.2f} s" if first_audio_s is not None else ""))
    if out_path and reply_pcm:
        with open(out_path, "wb") as f:
            f.write(wav_bytes(bytes(reply_pcm)))
        print(f"saved {out_path}")
    if speak and not reply_pcm:
        return 1
    return status


def main() -> None:
    """Parse the command line and run the probe."""
    parser = argparse.ArgumentParser(description="Send one voice turn to a RaBbLE beam endpoint.")
    parser.add_argument("url", help="ws://host:port/api/v1/beam or wss://...")
    parser.add_argument("wav", help="16-bit PCM WAV with the question")
    parser.add_argument("--no-speak", action="store_true", help="ask for text only (the Pocket's speaker-off mode)")
    parser.add_argument("--out", help="write the reply speech to this WAV file")
    args = parser.parse_args()
    sys.exit(asyncio.run(probe(args.url, read_pcm(args.wav), not args.no_speak, args.out)))


if __name__ == "__main__":
    main()
