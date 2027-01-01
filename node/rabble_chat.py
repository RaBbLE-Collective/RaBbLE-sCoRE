"""The `rabble` terminal on your own computer with local models only: no Claude, no account.

    python rabble_chat.py setup [--vram GIB] [--backend NAME] [--big]
    python rabble_chat.py start [--folder DIR]

`setup` downloads llama.cpp (pinned in manifest.json), the models (pinned in terminal.json, each
checked against its sha256), the `pi` agent loop and the terminal's one Python package.
`start` runs a llama.cpp model server on this machine and opens `rabble` on `local:auto`: a small
model sorts and chats, a bigger one does the work, and `--big` adds a larger one for code.

Needs Python 3.11 or newer, Node.js 22.19 or newer, and on Windows Git (pi runs commands with its bash).
Built for Windows first; the same file runs on Linux. Standard library only.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import venv
from pathlib import Path

import rabble_node as node

HERE = Path(__file__).resolve().parent
SCORE = HERE.parent
TERMINAL = json.loads((HERE / "terminal.json").read_text(encoding="utf-8"))
PORT = 8081                      # beside llama-router.sh's 8080, so both can run on one machine
CONTEXT = 32768                  # tokens; pi_backend.CONTEXT_TOKENS tells pi the same number
ASSUMED_VRAM_GIB = 8             # when the GPU cannot be asked (AMD and Intel on Windows)
SMALL_ON_GPU_FROM_GIB = 10       # below this the small model runs on the CPU and leaves the GPU to the big one
START_TIMEOUT_S = 60             # the server lists its models before loading any
SMALL, MAIN, BIG = "ministral-3b", "qwen3.5-9b", "qwen-bonsai-27b"


def home() -> Path:
    """Everything this installs, apart from the node's own folder (llama.cpp and models are shared)."""
    return node.home() / "terminal"


def preset(vram_gib: int, models: Path, big: bool) -> str:
    """The model server's settings file: one section a model, loaded when first asked for."""
    wanted = [SMALL, MAIN] + ([BIG] if big else [])
    text = "[*]\njinja = on\n"
    for name in wanted:
        file = models / TERMINAL["models"][name]["files"][0]["file"]
        text += f"\n[{name}]\nmodel = {file}\nctx-size = {CONTEXT}\n"
        if name == SMALL and vram_gib < SMALL_ON_GPU_FROM_GIB:
            text += "n-gpu-layers = 0\n"
        else:
            # fit: put as many layers on the GPU as there is room for, the rest in system memory;
            # the 8-bit cache types halve what the context takes
            text += "fit = on\nflash-attn = on\ncache-type-k = q8_0\ncache-type-v = q8_0\n"
    return text


def tiers(big: bool) -> dict:
    """Which model router.py uses for each kind of message."""
    return {"front": {"model": SMALL}, "chat": SMALL, "work": MAIN, "code": BIG if big else MAIN}


def pi_script() -> Path:
    """pi's program, run by node directly."""
    return home() / "pi" / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "bundle" / "cli.js"


def terminal_python() -> Path:
    """The Python inside the terminal's own environment."""
    return home() / "venv" / ("Scripts/python.exe" if node.WINDOWS else "bin/python")


def missing_tools() -> list[str]:
    """What the Observer has to install first, with the command that does it on Windows."""
    missing = []
    if not shutil.which("node") or not shutil.which("npm"):
        missing.append("Node.js:  winget install OpenJS.NodeJS.LTS")
    if node.WINDOWS and not shutil.which("git"):
        missing.append("Git:      winget install Git.Git")
    return missing


def setup(vram_gib: int | None, backend: str | None, big: bool, with_models: bool = True) -> None:
    """Download and check everything, then write the two settings files. `with_models` False skips
    the model downloads, for testing the rest of the setup."""
    missing = missing_tools()
    if missing:
        raise SystemExit("Install these, open a new window and run setup again:\n  " + "\n  ".join(missing))
    backend = backend or node.detect_backend()
    known = node.vram_mib()
    vram_gib = vram_gib or (round(known / 1024) if known else ASSUMED_VRAM_GIB)
    print(f"llama.cpp {node.MANIFEST['llama']['build']} for {backend}, planning for {vram_gib} GiB of GPU memory")
    for item in node.MANIFEST["llama"]["platforms"][backend]:
        node.unpack(node.fetch(item, node.home() / "downloads"), node.home() / "llama" / backend)
    models = node.home() / "models"
    wanted = [SMALL, MAIN] + ([BIG] if big else [])
    for name in wanted if with_models else []:
        entry = TERMINAL["models"][name]
        print(f"{name}  ({entry['licence']})")
        for item in entry["files"]:
            node.fetch(item, models)
    print("pi (the agent loop)")
    # --ignore-scripts: no package may run code while it is installed
    subprocess.run([shutil.which("npm"), "install", "--prefix", str(home() / "pi"), "--ignore-scripts", "--no-audit",
                    "--no-fund", f"@earendil-works/pi-coding-agent@{TERMINAL['pi']}"], check=True)
    print("terminal")
    if not terminal_python().is_file():
        venv.create(home() / "venv", with_pip=True)
    subprocess.run([str(terminal_python()), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    f"textual=={TERMINAL['textual']}"], check=True)
    (home() / "models.ini").write_text(preset(vram_gib, models, big), encoding="utf-8")
    (home() / "router.json").write_text(json.dumps(tiers(big), indent=2), encoding="utf-8")
    (home() / "backend").write_text(backend, encoding="utf-8")
    print(f"Done. Start it with:  {Path(sys.executable).name} {Path(__file__).name} start")


def answering() -> bool:
    """Whether the model server is up."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/v1/models", timeout=2)
    except OSError:
        return False
    return True


def start(folder: str) -> int:
    """Run the model server and the terminal; the server is stopped when the terminal closes."""
    if not (home() / "backend").is_file():
        raise SystemExit("not set up yet: run `rabble_chat.py setup`")
    backend = (home() / "backend").read_text(encoding="utf-8").strip()
    server = None
    if not answering():
        log = (home() / "llama-server.log").open("ab")
        # --models-max 2: the small model stays loaded beside whichever big one is working
        server = subprocess.Popen([str(node.llama_server(backend)), "--models-preset", str(home() / "models.ini"),
                                   "--models-max", "2", "--host", "127.0.0.1", "--port", str(PORT)],
                                  stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + START_TIMEOUT_S
        while not answering():
            if (server and server.poll() is not None) or time.monotonic() > deadline:
                raise SystemExit(f"the model server did not start: see {home() / 'llama-server.log'}")
            time.sleep(0.5)
        environment = dict(os.environ,
                           RABBLE_LOCAL_LLM_URL=f"http://127.0.0.1:{PORT}",
                           RABBLE_ROUTER_CONFIG=str(home() / "router.json"),
                           RABBLE_PI=str(pi_script()),
                           PYTHONPATH=str(SCORE),
                           PYTHONUTF8="1")   # Windows would otherwise read files in the local code page
        # -P: a `ui` or `orchestra` folder where you start must not be run instead of ours
        return subprocess.run([str(terminal_python()), "-P", "-m", "ui", "--cwd", folder, "--model", "local:auto"],
                              env=environment).returncode
    finally:
        if server:
            server.terminate()


def main() -> int:
    """The command line: setup or start."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["setup", "start"])
    parser.add_argument("--vram", type=int, help="GPU memory in GiB (AMD cards cannot be asked)")
    parser.add_argument("--backend", help="llama.cpp build, such as windows-vulkan or windows-cuda")
    parser.add_argument("--big", action="store_true", help="also the 7.7 GB model for code")
    parser.add_argument("--no-models", action="store_true", help="setup without the model downloads (testing)")
    parser.add_argument("--folder", default=os.getcwd(), help="the folder rabble works in")
    args = parser.parse_args()
    if args.command == "setup":
        setup(args.vram, args.backend, args.big, not args.no_models)
        return 0
    return start(os.path.abspath(args.folder))


if __name__ == "__main__":
    sys.exit(main())
