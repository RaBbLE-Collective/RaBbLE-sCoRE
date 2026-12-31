"""
A small local speech-to-text server for a local sCoRE node.

It speaks the one call the beam makes, OpenAI's POST /v1/audio/transcriptions, so a
local sCoRE only needs BEAM_STT_URL=http://127.0.0.1:8001/v1 (see beam.py). It wraps
faster-whisper (MIT; CTranslate2 underneath, also MIT) and runs on the CPU by default, which
leaves the GPU to Ollama. Install: pip install -r requirements-local.txt. Run, from server/:

    python -m whisper_server

The first start downloads the model (about 0.5 GB for small.en) into the Hugging Face cache.
There is no login: it binds 127.0.0.1 unless WHISPER_HOST says otherwise, so only this machine
can reach it. Do not expose it on a network you do not trust.

Env:
  WHISPER_MODEL     model size or path (default small.en; base.en is faster, large-v3-turbo is slower and better)
  WHISPER_DEVICE    cpu (default) or cuda
  WHISPER_COMPUTE   int8 (default, the fast CPU choice); float16 for cuda
  WHISPER_LANGUAGE  language code, e.g. en; empty = detect (default en: right for the .en models)
  WHISPER_BEAM      beam size (default 1, greedy: fastest, plenty for a short push-to-talk clip)
  WHISPER_VAD       true (default): skip stretches with no speech, so a silent clip returns empty text
  WHISPER_HOST      bind address (default 127.0.0.1)
  WHISPER_PORT      port (default 8001)
"""

import io
import logging
import os
import threading
import time
import wave

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

logger = logging.getLogger("rabble.whisper")

MODEL_NAME = os.getenv("WHISPER_MODEL", "small.en")
DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE", "int8")
LANGUAGE = os.getenv("WHISPER_LANGUAGE", "en").strip() or None      # None = let the model detect
BEAM_SIZE = int(os.getenv("WHISPER_BEAM", "1"))
USE_VAD = os.getenv("WHISPER_VAD", "true").lower() in ("1", "true", "yes")
SAMPLE_RATE = 16000                    # Hz: what Whisper expects, and what the beam sends
MAX_UPLOAD_BYTES = 16 * 1024 * 1024    # 16 MB: about 8 minutes of 16 kHz 16-bit mono, beyond the beam's 5 minute segments

app = FastAPI(title="RaBbLE local speech-to-text", docs_url=None, redoc_url=None)

_model = None                          # the loaded faster_whisper.WhisperModel
_model_lock = threading.Lock()         # one transcription at a time: the model is not safe to share across threads


def load_model():
    """Load the model once (downloads it on first use). Called at startup so the first Pocket turn is not slow."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel   # imported late so `import whisper_server` stays cheap
        started = time.monotonic()
        _model = WhisperModel(MODEL_NAME, device=DEVICE, compute_type=COMPUTE_TYPE)
        logger.info("whisper model %s loaded on %s/%s in %.1fs", MODEL_NAME, DEVICE, COMPUTE_TYPE,
                    time.monotonic() - started)
    return _model


def wav_to_samples(data: bytes) -> np.ndarray:
    """16-bit PCM WAV bytes to mono float32 samples in [-1, 1] at 16 kHz, the array faster-whisper takes directly.

    Only 16-bit PCM WAV is accepted (the beam's format): decoding it here keeps the server independent of PyAV's
    decoder, whose API moves between releases. Other rates are resampled by linear interpolation; stereo is averaged.
    Raises ValueError for anything else.
    """
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"not a WAV file: {exc}") from exc
    if width != 2:
        raise ValueError(f"only 16-bit WAV is accepted, got {8 * width}-bit")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0   # 2^15: full scale of a signed 16-bit sample
    if channels > 1:
        samples = samples[: len(samples) - len(samples) % channels].reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE and len(samples):
        out_length = int(len(samples) * SAMPLE_RATE / rate)
        positions = np.linspace(0, len(samples) - 1, out_length)
        samples = np.interp(positions, np.arange(len(samples)), samples).astype(np.float32)
    return samples


@app.on_event("startup")
def _startup() -> None:
    load_model()


@app.get("/health")
def health() -> dict:
    return {"ok": True, "model": MODEL_NAME, "device": DEVICE, "compute": COMPUTE_TYPE}


@app.post("/v1/audio/transcriptions")
def transcribe(file: UploadFile = File(...), model: str = Form(default=""),
               response_format: str = Form(default="json"), language: str = Form(default="")) -> dict:
    """16-bit PCM WAV in (the beam sends 16 kHz mono), {"text": ...} out. Anything else is a 400.

    `model` is accepted and ignored: this server runs the one model it was started with. A `language` form field
    overrides WHISPER_LANGUAGE for this call.
    """
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "audio too large")
    if not data:
        raise HTTPException(400, "empty audio")

    try:
        samples = wav_to_samples(data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    started = time.monotonic()
    with _model_lock:
        segments, info = load_model().transcribe(
            samples,
            language=language.strip() or LANGUAGE,
            beam_size=BEAM_SIZE,
            vad_filter=USE_VAD,
            temperature=0.0,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()   # segments is lazy: decoding happens here
    logger.info("transcribed %.1fs of audio in %.2fs", info.duration, time.monotonic() - started)
    return {"text": text}


def main() -> None:
    """Load the model and serve."""
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host=os.getenv("WHISPER_HOST", "127.0.0.1"), port=int(os.getenv("WHISPER_PORT", "8001")))


if __name__ == "__main__":
    main()
