"""app_setup: download what the local app needs, checked by sha256, and nothing else.

    python app_setup.py [--all] [--no-models] [--backend windows-cuda|windows-vulkan|windows-cpu]

It runs before every start. What is already there and checked is not downloaded again, so a computer
that has everything needs no network. Only the Python standard library is used.
"""

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]    # the bundled Python does not add a script's folder itself

import catalog
import rabble_node
from app_server import data_home

TRIES = 20          # a download that drops is resumed where it stopped, this many times
WAIT_S = 5          # seconds between tries


def fetch(item: dict, folder: Path) -> Path:
    """rabble_node.fetch (resumes, checks the sha256), tried again when the connection drops."""
    for attempt in range(1, TRIES + 1):
        try:
            return rabble_node.fetch(item, folder)
        except OSError as error:
            print(f"\n  the download stopped ({error}); trying again ({attempt} of {TRIES})")
            time.sleep(WAIT_S)
    raise SystemExit(f"{item['file']} could not be downloaded. Check the internet connection and start RaBbLE again.")


def install_llama(backend: str) -> None:
    """Unpack the llama.cpp build for `backend`, once for each build number."""
    folder = data_home() / "llama" / backend
    mark = folder / "build"
    build = catalog.CATALOG["llama"]["build"]
    if mark.is_file() and mark.read_text() == build:
        return
    for item in catalog.CATALOG["llama"]["platforms"][backend]:
        rabble_node.unpack(fetch(item, data_home() / "downloads"), folder)
    mark.write_text(build)


def install_models(every: bool) -> None:
    """Each model and its drafter; the optional ones only when `every` is set."""
    for model in catalog.CATALOG["models"].values():
        if model.get("optional") and not every:
            continue
        print(f"{model['name']}  ({model['source']['licence']})")
        for part in (model, model["drafter"]):
            fetch(dict(part["source"], file=part["file"]), data_home() / "models")


def main() -> int:
    """Download what is missing; the exit status is what start.cmd looks at."""
    parser = argparse.ArgumentParser(description="download what the local RaBbLE app needs")
    parser.add_argument("--all", action="store_true", help="also the optional models")
    parser.add_argument("--no-models", action="store_true", help="llama.cpp only, for a test")
    parser.add_argument("--backend", choices=sorted(catalog.CATALOG["llama"]["platforms"]))
    args = parser.parse_args()
    backend = args.backend or rabble_node.detect_backend()
    if backend in catalog.CATALOG["llama"]["platforms"]:
        install_llama(backend)
    elif not (os.environ.get("RABBLE_LLAMA_SERVER") or shutil.which("llama-server")):
        # macOS and Linux: llama.cpp comes from the system's own package manager
        raise SystemExit("llama-server was not found. Install llama.cpp (macOS: brew install llama.cpp) and run this again.")
    if not args.no_models:
        install_models(args.all)
    return 0


if __name__ == "__main__":
    sys.exit(main())
