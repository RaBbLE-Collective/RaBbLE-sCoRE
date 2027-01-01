"""server/facts.py: which questions bring up which card, and that the copy matches its source."""

from pathlib import Path

import pytest

import agents
import facts

SOURCE = Path(__file__).resolve().parents[2] / "RaBbLE-Grimoire" / "RaBbLE-sCoRE" / "RaBbLE-sCoRE-Facts.md"


@pytest.mark.parametrize("question,expected", [
    ("Who are you?", "an entity, not an assistant"),
    ("What is sCoRE?", "coordination server"),
    ("Tell me about the Grimoire.", "source of truth"),
    ("Who made you?", "Mark McConachie"),
    ("Does my voice go to the cloud?", "outside model services"),
    ("What can you do?", "cannot yet set timers"),
])
def test_a_question_about_rabble_brings_its_card(question, expected):
    assert expected in facts.prompt_lines(question)


@pytest.mark.parametrize("question", ["What is the capital of France?", "Tell me about localised pain."])
def test_other_questions_add_nothing(question):
    assert facts.prompt_lines(question) == ""


def test_cards_are_short_and_few():
    for where in ("node", "cloud"):
        assert all(len(text) < 400 for _title, _phrases, text in facts.load(where=where))   # characters
    assert len(facts.lookup("who are you, who made you, what can you do, privacy")) == facts.MAX_CARDS


@pytest.mark.skipif(not SOURCE.is_file(), reason="no Grimoire beside this checkout")
def test_the_copy_matches_the_grimoire():
    assert facts.CARDS_FILE.read_text(encoding="utf-8") == SOURCE.read_text(encoding="utf-8")


def test_a_home_node_gets_its_own_cards(monkeypatch):
    monkeypatch.setenv("SCORE_NODE", "1")
    assert "on the computer in the house" in facts.prompt_lines("Is this private?")
    assert "outside model services" not in facts.prompt_lines("Is this private?")


def test_every_persona_carries_the_fixed_facts_and_style():
    for prompt in (agents.rabble_system_prompt("default", "fast"), agents.RABBLE_SYSTEM_SMALL):
        assert "Mark McConachie" in prompt and "No closing offer" in prompt
