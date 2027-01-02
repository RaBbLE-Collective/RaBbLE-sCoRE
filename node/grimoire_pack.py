"""grimoire_pack: the small Grimoire the app carries, copied into the work folder so a model can read it.

A few public pages, under 25 KB. Nothing here may name a person beyond what is already public.
"""

from pathlib import Path

# where the Grimoire sits: beside sCoRE, on a laptop and in the installer alike
GRIMOIRE = Path(__file__).resolve().parents[2] / "RaBbLE-Grimoire"

PAGES = (
    "gist/RaBbLE-Gist-Overview.md",
    "gist/RaBbLE-Collective-gist.md",
    "gist/RaBbLE-Entity-gist.md",
    "gist/RaBbLE-Identity-gist.md",
    "gist/RaBbLE-Integration-Map-gist.md",
    "gist/RaBbLE-Roadmap-gist.md",
    "gist/RaBbLE-Versioning-gist.md",
    "RaBbLE-sCoRE/RaBbLE-sCoRE-Facts.md",
)


def copy(folder: Path, source: Path = GRIMOIRE) -> int:
    """Put the pages into `folder`/Grimoire, replacing older copies. Returns how many were copied."""
    copied = 0
    for page in PAGES:
        if not (source / page).is_file():
            continue
        target = folder / "Grimoire" / Path(page).name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((source / page).read_bytes())
        copied += 1
    return copied
