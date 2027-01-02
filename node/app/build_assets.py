"""Build the two files the local app's page takes from its neighbours: Aether's style sheet and NeBuLA's
face. Both are generated, so neither is committed; the installer's stage step and a checkout run this.

    python build_assets.py [<out folder>]      # default: this folder

Needs Node (npx) and the RaBbLE-Aether and RaBbLE-NeBuLA checkouts beside RaBbLE-sCoRE.
"""

import shutil
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent
COLLECTIVE = APP.parents[2]                        # app -> node -> RaBbLE-sCoRE -> the folder of checkouts
ESBUILD = "esbuild@0.28.1"                         # pinned: the same bundler on every machine
# file written -> (source under COLLECTIVE, extra esbuild flags)
ASSETS = {
    "aether.css": ("RaBbLE-Aether/src/entry.css", ()),
    "nebula-face.js": ("RaBbLE-NeBuLA/src/ui/entity-face.js", ("--format=iife", "--global-name=Face")),
}


def build(out: Path) -> None:
    """Bundle and minify each asset into `out`. Raises when a checkout, npx or esbuild is missing."""
    npx = shutil.which("npx")                      # on Windows this is npx.cmd, which a bare name misses
    if not npx:
        raise FileNotFoundError("npx was not found: install Node to build the app's assets")
    out.mkdir(parents=True, exist_ok=True)
    for name, (source, flags) in ASSETS.items():
        entry = COLLECTIVE / source
        if not entry.is_file():
            raise FileNotFoundError(f"{entry} is missing: clone it beside RaBbLE-sCoRE")
        subprocess.run([npx, "--yes", ESBUILD, str(entry), "--bundle", "--minify", f"--outfile={out / name}", *flags],
                       check=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else APP)
