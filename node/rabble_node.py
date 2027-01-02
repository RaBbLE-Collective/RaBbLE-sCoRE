"""A sCoRE node on your own computer: the same server as the public sCoRE (../server), with a
local model (llama.cpp), local speech to text (whisper.cpp) and a local voice plugged into it.

    python rabble_node.py setup [--backend windows-cuda] [--model NAME]
    python rabble_node.py models            what can be installed
    python rabble_node.py pull NAME         download one model
    python rabble_node.py start [--model NAME]
    python rabble_node.py set town NAME      also: units, skills (on | off), search (firecrawl | wikipedia), voice

Everything downloaded is pinned in manifest.json and checked against its sha256 before use.
Standard library only, so it runs before anything is installed. Python 3.11 or newer.
"""

import argparse
import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent / "server"
MANIFEST = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
WINDOWS = platform.system() == "Windows"
# ports: llama.cpp, Whisper and the voice stay on loopback; only sCoRE is on the LAN
LLAMA_PORT, WHISPER_PORT, TTS_PORT, SCORE_PORT = 8080, 8001, 8002, 8000
# bytes read at a time while downloading and hashing
CHUNK = 1024 * 1024
# seconds to wait for a service to answer; a first Whisper start downloads its model
READY_TIMEOUT_S = 900


def home() -> Path:
    """Where the node keeps its downloads and settings (RABBLE_NODE_HOME overrides)."""
    if os.environ.get("RABBLE_NODE_HOME"):
        return Path(os.environ["RABBLE_NODE_HOME"])
    if WINDOWS:
        return Path(os.environ["LOCALAPPDATA"]) / "RaBbLE" / "node"
    return Path.home() / ".local" / "share" / "RaBbLE" / "node"


def detect_backend() -> str:
    """Which llama.cpp build suits this computer."""
    if platform.system() == "Darwin":
        return "macos-arm64"
    if not WINDOWS:
        return "linux-vulkan"
    return "windows-cuda" if shutil.which("nvidia-smi") else "windows-vulkan"


def vram_mib() -> int | None:
    """Memory of the first NVIDIA GPU in MiB, or None when it cannot be asked."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        return int(out.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def sha256(path: Path) -> str:
    """Hex sha256 of a file, read in CHUNK pieces."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def fetch(item: dict, folder: Path) -> Path:
    """Download one manifest entry into `folder`, resuming a part file; keeps it only if the
    sha256 matches. A file already there and checked before is not read again."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / item["file"]
    mark = target.with_name(target.name + ".sha256")
    if target.is_file() and mark.is_file() and mark.read_text() == item["sha256"]:
        return target
    if not (target.is_file() and sha256(target) == item["sha256"]):
        part = target.with_name(target.name + ".part")
        have = part.stat().st_size if part.is_file() else 0
        if have < item["size"]:
            request = urllib.request.Request(item["url"], headers={"Range": f"bytes={have}-"} if have else {})
            with urllib.request.urlopen(request, timeout=120) as reply:
                resumed = reply.status == 206
                have = have if resumed else 0
                with part.open("ab" if resumed else "wb") as out:
                    while block := reply.read(CHUNK):
                        out.write(block)
                        have += len(block)
                        print(f"\r  {item['file']}  {100 * have // item['size']:3d}%", end="", flush=True)
            print()
        if sha256(part) != item["sha256"]:
            part.unlink()
            raise SystemExit(f"{item['file']}: checksum does not match, deleted. Run the command again.")
        part.replace(target)
    mark.write_text(item["sha256"])
    return target


def unpack(archive: Path, folder: Path) -> None:
    """Extract a checked llama.cpp or whisper.cpp archive; refuses entries that would land outside `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(folder)   # zipfile drops `..` and absolute parts itself
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(folder, filter="data")


def llama_server(backend: str) -> Path:
    """The llama-server program of an installed build."""
    name = "llama-server.exe" if backend.startswith("windows") else "llama-server"
    found = sorted((home() / "llama" / backend).rglob(name))
    if not found:
        raise SystemExit("llama.cpp is not installed: run `rabble_node.py setup`")
    return found[0]


def whisper_platform() -> str | None:
    """The whisper.cpp build to download, or None where upstream ships no server (macOS)."""
    return {"Windows": "windows", "Linux": "linux"}.get(platform.system())


def whisper_server() -> Path:
    """The whisper-server program: ours, else one already installed (`brew install whisper-cpp`)."""
    name = "whisper-server.exe" if WINDOWS else "whisper-server"
    found = sorted((home() / "whisper").rglob(name))
    if found:
        return found[0]
    on_path = shutil.which(name)
    if on_path:
        return Path(on_path)
    raise SystemExit("whisper-server is not installed: run `rabble_node.py setup` (macOS: brew install whisper-cpp)")


def model_entry(name: str) -> dict:
    """The manifest entry for a model name."""
    for model in MANIFEST["models"]:
        if model["name"] == name:
            return model
    raise SystemExit(f"no model {name!r}. Approved: {', '.join(m['name'] for m in MANIFEST['models'])}")


def pull(name: str) -> None:
    """Download and check every file of one model."""
    model = model_entry(name)
    have = vram_mib()
    print(f"{name}  ({model['licence']})")
    if have and have < model["min_vram_mib"]:
        print(f"  warning: wants {model['min_vram_mib']} MiB of GPU memory, this GPU has {have}; it will be slow")
    for item in model["files"]:
        fetch(item, home() / "models")


def venv_python() -> Path:
    """The Python inside the node's own environment."""
    return home() / "venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def pip_install(arguments: list[str]) -> None:
    """pip install into the node's own environment; stops the setup on failure."""
    subprocess.run([str(venv_python()), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    *arguments], check=True)


def node_requirements() -> str:
    """The server's packages without the cloud's Postgres driver (psycopg, LGPL): a node keeps
    its data in SQLite, and db.py imports the driver only when DATABASE_URL is set."""
    lines = (SERVER / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.startswith("psycopg")) + "\n"


def load_settings() -> dict:
    """The node's saved settings; secrets are made on the first run and kept."""
    path = home() / "node.json"
    saved = json.loads(path.read_text()) if path.is_file() else {}
    saved.setdefault("jwt_secret", secrets.token_urlsafe(32))
    saved.setdefault("pocket_key", secrets.token_urlsafe(32))
    saved.setdefault("backend", detect_backend())
    saved.setdefault("model", MANIFEST["default_model"])
    saved.setdefault("voice_engine", "pocket")   # or "system"
    saved.setdefault("voice", "marius")          # or "javert"
    saved.setdefault("skills", "on")             # timers, weather, lookups; "off" keeps all of it home
    saved.setdefault("town", "")                 # for "what's the weather"
    saved.setdefault("units", "fahrenheit")      # or "celsius"
    saved.setdefault("search", "firecrawl")      # or "wikipedia"
    # accounts whose Pockets may log in through the public sCoRE (handles); empty = local key only
    saved.setdefault("owners", [])
    saved.setdefault("upstream", "")
    saved.setdefault("verify_secret", "")
    return saved


def save_settings(settings: dict) -> None:
    """Write the settings, readable by this user only where the system allows it."""
    path = home() / "node.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2))
    path.chmod(0o600)


def setup(backend: str | None, model: str | None) -> None:
    """Install llama.cpp, the server's Python packages and one model."""
    settings = load_settings()
    settings["backend"] = backend or settings["backend"]
    settings["model"] = model or settings["model"]
    if settings["backend"] not in MANIFEST["llama"]["platforms"]:
        raise SystemExit(f"no llama.cpp build for {settings['backend']!r}")
    print(f"llama.cpp {MANIFEST['llama']['build']} for {settings['backend']}")
    for item in MANIFEST["llama"]["platforms"][settings["backend"]]:
        unpack(fetch(item, home() / "downloads"), home() / "llama" / settings["backend"])
    print(f"whisper.cpp {MANIFEST['whisper']['build']} (speech to text)")
    if whisper_platform():
        for item in MANIFEST["whisper"]["platforms"][whisper_platform()]:
            unpack(fetch(item, home() / "downloads"), home() / "whisper")
    fetch(MANIFEST["whisper"]["model"], home() / "models")
    fetch(MANIFEST["whisper"]["vad"], home() / "models")
    print("Python packages")
    if not venv_python().is_file():
        import venv     # here, not at the top: the app's bundled Windows Python has no venv module
        venv.create(home() / "venv", with_pip=True)
    wanted = home() / "requirements-node.txt"
    wanted.write_text(node_requirements())
    pip_install(["-r", str(wanted)])
    print("Voice")
    if not WINDOWS and platform.system() == "Linux":   # the default Linux torch is a multi-gigabyte GPU build
        pip_install(["torch", "--index-url", "https://download.pytorch.org/whl/cpu"])
    pip_install(["-r", str(HERE / "requirements-voice.txt")])
    pull(settings["model"])
    save_settings(settings)
    print("Done. Start it with `rabble_node.py start`.")


def server_env(settings: dict) -> dict:
    """The environment that turns the public server into a local node."""
    env = dict(os.environ)
    env.update({
        "SCORE_NODE": "1",       # the server reads no .env file
        "DEMO_MODE": "false",    # the node is on the LAN: no anonymous guests
        "JWT_SECRET": settings["jwt_secret"],
        "DATA_DIR": str(home() / "data"),
        "BEAM_STT_URL": f"http://127.0.0.1:{WHISPER_PORT}/v1",
        "BEAM_STT_MODEL": "small.en",      # whisper.cpp serves one model; the name is only logged
        "BEAM_TTS_URL": f"http://127.0.0.1:{TTS_PORT}/v1",
        "BEAM_TTS_MODEL": "system",
        "BEAM_TTS_VOICE": "system",
        "BEAM_TTS_VOICES": "system",
        "LOCAL_LLM_URL": f"http://127.0.0.1:{LLAMA_PORT}",
        "BEAM_LLM_CHAIN": f"local_llm:{settings['model']}",
        "BEAM_REASONING_EFFORT": "none",
        "USAGE_LIMITS": "off",   # no plan limits on your own hardware
        "NODE_SKILLS": settings["skills"],
        "NODE_TOWN": settings["town"],
        "NODE_UNITS": settings["units"],
        "NODE_SEARCH": settings["search"],
    })
    if settings["upstream"]:   # account keys, checked with the public sCoRE and limited to `owners`
        env["SCORE_AUTH_UPSTREAM"] = settings["upstream"]
        env["SCORE_VERIFY_SECRET"] = settings["verify_secret"]
        env["SCORE_NODE_OWNERS"] = ",".join(settings["owners"])
    else:                      # one key made by this node, for one household
        env["BEAM_ALLOW_GUEST_POCKETS"] = "true"
        env["BEAM_DEVICE_TOKEN"] = settings["pocket_key"]
    return env


def lan_address() -> str:
    """This computer's address on the local network (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))   # a documentation address: only picks the route
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def wait_for(port: int, process: subprocess.Popen, what: str) -> None:
    """Block until something listens on a loopback port, or the process dies."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"{what} stopped during start; see {home() / 'logs'}")
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.5)
    raise SystemExit(f"{what} did not start in {READY_TIMEOUT_S} s")


def start(model_name: str | None) -> None:
    """Run the four services until Ctrl-C or one of them stops."""
    settings = load_settings()
    settings["model"] = model_name or settings["model"]
    save_settings(settings)
    model = model_entry(settings["model"])
    models = home() / "models"
    if not all((models / f["file"]).is_file() for f in model["files"]):
        raise SystemExit(f"model not downloaded: run `rabble_node.py pull {model['name']}`")
    llama = [str(llama_server(settings["backend"])), "-m", str(models / model["files"][0]["file"]),
             "--alias", model["name"], "--host", "127.0.0.1", "--port", str(LLAMA_PORT),
             "--jinja", "--reasoning", model["reasoning"], "--ctx-size", str(model["preset"]["ctx-size"])]
    if "mmproj" in model["preset"]:
        llama += ["--mmproj", str(models / model["preset"]["mmproj"])]
    # on the CPU, so the GPU stays free for the language model
    whisper = [str(whisper_server()), "-m", str(models / MANIFEST["whisper"]["model"]["file"]),
               "--host", "127.0.0.1", "--port", str(WHISPER_PORT), "--inference-path", "/v1/audio/transcriptions",
               "--language", "en", "--no-gpu", "--suppress-nst",
               # hear only where someone is speaking: without this, silence is written down as "you"
               "--vad", "--vad-model", str(models / MANIFEST["whisper"]["vad"]["file"])]
    python = str(venv_python())
    services = [
        ("llama", LLAMA_PORT, llama, HERE),
        ("whisper", WHISPER_PORT, whisper, HERE),
        ("voice", TTS_PORT, [python, str(HERE / "tts_server.py")], HERE),
        ("score", SCORE_PORT, [python, "-m", "uvicorn", "main:app", "--host", "0.0.0.0",
                               "--port", str(SCORE_PORT)], SERVER),
    ]
    env = server_env(settings)
    env["BEAM_PROMPT"] = model["persona"]   # small models get a few lines of persona, not all of it
    env["NODE_TTS_PORT"] = str(TTS_PORT)
    env["NODE_TTS_ENGINE"], env["NODE_TTS_VOICE"] = settings["voice_engine"], settings["voice"]
    logs = home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    running = []

    def stop_requested(signum, frame):
        """Turn a stop signal into the same clean shutdown as Ctrl-C."""
        raise KeyboardInterrupt

    # a service manager, or a script, stops us with SIGTERM: the services must go down with us
    signal.signal(signal.SIGTERM, stop_requested)
    signal.signal(signal.SIGINT, stop_requested)
    try:
        for name, port, command, folder in services:
            print(f"starting {name} ...", flush=True)
            with (logs / f"{name}.log").open("wb") as log:
                process = subprocess.Popen(command, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT)
            running.append((name, process))
            wait_for(port, process, name)
        sys.stdout.reconfigure(line_buffering=True)   # say it now, also into a file or a service log
        print(f"\nsCoRE node is up with {model['name']}.")
        print(f"  Pocket server URL:  http://{lan_address()}:{SCORE_PORT}")
        if not settings["upstream"]:
            print(f"  Pocket key:         {settings['pocket_key']}")
        print("Ctrl-C stops it.")
        while all(process.poll() is None for _, process in running):
            time.sleep(1)
        raise SystemExit("a service stopped: " + ", ".join(n for n, p in running if p.poll() is not None))
    except KeyboardInterrupt:
        pass
    finally:
        for _, process in reversed(running):
            process.terminate()


def main() -> None:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description="A sCoRE node on your own computer.")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("setup")
    install.add_argument("--backend", choices=sorted(MANIFEST["llama"]["platforms"]))
    install.add_argument("--model")
    commands.add_parser("models")
    commands.add_parser("pull").add_argument("name")
    commands.add_parser("start").add_argument("--model")
    change = commands.add_parser("set", help="change a setting, e.g. set town Leeds")
    change.add_argument("key", choices=["town", "units", "skills", "search", "voice", "voice_engine"])
    change.add_argument("value")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11 or newer is needed")
    if args.command == "setup":
        setup(args.backend, args.model)
    elif args.command == "pull":
        pull(args.name)
    elif args.command == "set":
        settings = load_settings()
        settings[args.key] = args.value
        save_settings(settings)
    elif args.command == "start":
        start(args.model)
    else:
        for model in MANIFEST["models"]:
            size = sum(f["size"] for f in model["files"]) / 1e9
            print(f"{model['name']:18} {size:5.1f} GB  GPU {model['min_vram_mib'] // 1000:2d} GB+  "
                  f"{model['licence']}\n    {model['note']}")


if __name__ == "__main__":
    main()
