"""catalog: the models the local app offers, and which context sizes fit on this graphics card.

The data is catalog.json. This file turns it into the choices a settings menu shows: every context
size with whether it fits, and why not when it does not. Memory is in MiB, context in tokens.
"""

import json
from pathlib import Path

CATALOG = json.loads((Path(__file__).resolve().parent / "catalog.json").read_text(encoding="utf-8"))


def need_mib(model: dict, context: int, turbo: bool) -> int:
    """GPU memory `model` needs, fully on the card, at `context` tokens.

    A straight line through one measured point: base_mib at at_ctx tokens, plus per_1k_mib for every
    1024 tokens above it (below it, minus). The drafter adds its own base and slope. An estimate:
    good to a few hundred MiB, which the reserve in `usable_mib` is there to absorb.
    """
    thousands = (context - model["at_ctx"]) / 1024
    need = model["base_mib"] + thousands * model["per_1k_mib"]
    if turbo:
        need += model["turbo_mib"] + thousands * model["turbo_per_1k_mib"]
    return round(need)


def usable_mib(total_mib: int, system: str) -> int:
    """The card's memory minus what the desktop is assumed to hold. `system` is platform.system()."""
    return total_mib - CATALOG["reserve_mib"].get(system.lower(), CATALOG["reserve_mib"]["linux"])


def context_options(key: str, turbo: bool, usable: int) -> list[dict]:
    """Every context size for the model `key`: tokens, MiB needed, whether to offer it, and why not."""
    model = CATALOG["models"][key]
    options = []
    for context in CATALOG["contexts"]:
        need = need_mib(model, context, turbo)
        reason = ""
        if context < model["least"]:
            reason = "Too small: the tools and instructions would fill it."
        elif context > model["limit"]:
            reason = "More than this model can hold."
        elif need > usable:
            reason = f"Needs about {need / 1024:.1f} GB of graphics memory; {usable / 1024:.1f} GB is free for it."
        options.append({"context": context, "need_mib": need, "fits": not reason, "reason": reason})
    return options


def menu(total_mib: int, system: str) -> list[dict]:
    """The whole choice for a card: each model with its context sizes, with and without the drafter."""
    usable = usable_mib(total_mib, system)
    return [{"key": key, "name": model["name"], "tier": model["tier"], "real": model["real"],
             "says": model["says"],
             "turbo": context_options(key, True, usable),
             "plain": context_options(key, False, usable)}
            for key, model in CATALOG["models"].items()]


def best(key: str, total_mib: int, system: str, wanted: int = 16384) -> tuple[int, bool] | None:
    """The settings to start with: (context, turbo). The drafter is kept when `wanted` tokens fit with
    it, dropped when they only fit without it, and the context shrinks after that. None: the model
    does not fit this card at any size."""
    usable = usable_mib(total_mib, system)
    sizes = sorted((size for size in CATALOG["contexts"] if size <= wanted), reverse=True)
    for size in sizes:
        for turbo in (True, False):
            if next(o for o in context_options(key, turbo, usable) if o["context"] == size)["fits"]:
                return size, turbo
    return None
