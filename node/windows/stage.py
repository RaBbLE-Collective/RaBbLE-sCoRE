"""stage: lay out what the Windows installer carries. CI runs it; so can a laptop, to test the layout.

    python stage.py <out folder> <python-embed.zip> <RaBbLE-Grimoire folder>
"""

import shutil
import sys
import zipfile
from pathlib import Path

SCORE = Path(__file__).resolve().parents[2]
SERVER_FILES = ("agents.py", "facts.py", "facts.md", "grimoire.py")    # the persona the app uses


def main() -> int:
    """Copy the code, the bundled Python and the Grimoire pages into the out folder."""
    out, python_zip, grimoire = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    score = out / "RaBbLE-sCoRE"
    # the assets are built fresh below; the builder itself is not shipped
    skip = shutil.ignore_patterns("__pycache__", "*.pyc", "aether.css", "nebula-face.js", "build_assets.py")
    for folder in ("node", "orchestra"):
        shutil.copytree(SCORE / folder, score / folder, ignore=skip)
    # the style sheet and the face the page loads, built from the Aether and NeBuLA checkouts
    sys.path.insert(0, str(SCORE / "node" / "app"))
    import build_assets
    build_assets.build(score / "node" / "app")
    (score / "server").mkdir()
    for name in SERVER_FILES:
        shutil.copy2(SCORE / "server" / name, score / "server" / name)
    shutil.copy2(SCORE / "LICENSE", score / "LICENSE")
    zipfile.ZipFile(python_zip).extractall(out / "python")
    sys.path.insert(0, str(SCORE / "node"))
    import grimoire_pack
    for page in grimoire_pack.PAGES:
        target = out / "RaBbLE-Grimoire" / page
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(grimoire / page, target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
