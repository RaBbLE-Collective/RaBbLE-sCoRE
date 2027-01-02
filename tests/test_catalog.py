"""The app's model menu: what fits on which card (node/catalog.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "node"))
import catalog

GTX_1080_MIB = 8192


def test_the_measured_point_is_reproduced():
    assert catalog.need_mib(catalog.CATALOG["models"]["cobble"], 32768, True) == 7508


def test_a_bigger_context_never_needs_less():
    for model in catalog.CATALOG["models"].values():
        for turbo in (True, False):
            needs = [catalog.need_mib(model, size, turbo) for size in catalog.CATALOG["contexts"]]
            assert needs == sorted(needs)


def test_options_that_would_spill_are_greyed_with_a_reason():
    usable = catalog.usable_mib(GTX_1080_MIB, "Windows")
    options = catalog.context_options("cobble", True, usable)
    assert any(not o["fits"] and "graphics memory" in o["reason"] for o in options)
    assert all(o["reason"] == "" for o in options if o["fits"])


def test_the_dads_card_starts_both_tiers_at_16k():
    assert catalog.best("babble", GTX_1080_MIB, "Windows") == (16384, True)
    context, turbo = catalog.best("cobble", GTX_1080_MIB, "Windows")
    assert context == 16384


def test_a_small_card_offers_nothing_for_the_agent():
    assert catalog.best("cobble", 4096, "Windows") is None
