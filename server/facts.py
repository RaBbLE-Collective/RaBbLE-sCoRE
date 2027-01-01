"""Facts about RaBbLE for a small model to answer from, looked up instead of carried in every prompt.

The cards are in facts.md, a copy of RaBbLE-Grimoire/RaBbLE-sCoRE/RaBbLE-sCoRE-Facts.md. A card is
brought up when the question holds one of its `Match:` phrases as whole words. No model is involved,
so it costs no extra pass and does not depend on a small model deciding to look. A card with an
`On:` line holds only for a home node or only for the public sCoRE.
"""

import os
import re
from pathlib import Path

CARDS_FILE = Path(__file__).resolve().parent / "facts.md"
# cards added to one prompt at most: more would bring back the long prompt this replaces
MAX_CARDS = 2


def surface() -> str:
    """"node" for a sCoRE at home (its launcher sets SCORE_NODE), else "cloud"."""
    return "node" if os.getenv("SCORE_NODE") else "cloud"


def load(path: Path = CARDS_FILE, where: str | None = None) -> list[tuple[str, list[str], str]]:
    """The cards that hold on `where` (default this server) as (title, match phrases, facts).
    Text before the first `##` is about the file."""
    where = where or surface()
    cards = []
    for block in path.read_text(encoding="utf-8").split("\n## ")[1:]:
        title, match, *facts = block.strip().split("\n")
        if facts and facts[0].startswith("On:"):
            if facts.pop(0).removeprefix("On:").strip() != where:
                continue
        phrases = [phrase.strip().lower() for phrase in match.removeprefix("Match:").split(",")]
        cards.append((title, phrases, " ".join(facts).strip()))
    return cards


def lookup(question: str) -> list[str]:
    """The facts of up to MAX_CARDS cards the question matches, the most phrases first."""
    # punctuation off and spaces single, so "Who are you?" holds "who are you"
    words = " " + " ".join(re.findall(r"[a-z']+", question.lower())) + " "
    scored = []
    for order, (_title, phrases, facts) in enumerate(load()):
        hits = sum(f" {phrase} " in words for phrase in phrases)
        if hits:
            scored.append((-hits, order, facts))
    return [facts for _hits, _order, facts in sorted(scored)[:MAX_CARDS]]


def prompt_lines(question: str) -> str:
    """What to add to the system prompt for this question; "" when nothing matches."""
    found = lookup(question)
    if not found:
        return ""
    return "\n\nFacts about you. Answer from them:\n" + "\n".join(f"- {facts}" for facts in found)
