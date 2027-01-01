"""server/facts.py: which questions bring up which card, and that the copy matches its source."""

from pathlib import Path

import pytest

import facts

SOURCE = Path(__file__).resolve().parents[2] / "RaBbLE-Grimoire" / "RaBbLE-sCoRE" / "RaBbLE-sCoRE-Facts.md"


@pytest.mark.parametrize("question,expected", [
    ("Who are you?", "an entity, not an assistant"),
    ("Who made you?", "Mark McConachie"),
    ("Does my voice go to the cloud?", "on the computer in the house"),
    ("What can you do?", "cannot search the whole web"),
])
def test_a_question_about_rabble_brings_its_card(question, expected):
    assert expected in facts.prompt_lines(question)


@pytest.mark.parametrize("question", ["What is the capital of France?", "Tell me about localised pain."])
def test_other_questions_add_nothing(question):
    assert facts.prompt_lines(question) == ""


def test_cards_are_short_and_few():
    assert all(len(text) < 400 for _title, _phrases, text in facts.load())   # characters
    assert len(facts.lookup("who are you, who made you, what can you do, privacy")) == facts.MAX_CARDS


@pytest.mark.skipif(not SOURCE.is_file(), reason="no Grimoire beside this checkout")
def test_the_copy_matches_the_grimoire():
    assert facts.CARDS_FILE.read_text(encoding="utf-8") == SOURCE.read_text(encoding="utf-8")
