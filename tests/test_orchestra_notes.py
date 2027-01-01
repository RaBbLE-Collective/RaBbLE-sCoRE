"""orchestra.notes: suggestions never move anything, apply and undo are safe, and only a local model is asked."""

import pytest

from orchestra import notes


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("RABBLE_NOTES", str(tmp_path / "notes"))
    assert notes.main(["init"]) == 0
    return tmp_path / "notes"


def test_sort_apply_undo(base):
    note = base / "inbox" / "a.md"
    note.write_text("solder the backplate")
    notes.sort(base, lambda prompt: '{"notebook": "Pocket Build!", "title": "backplate", "tags": ["cad"]}')
    assert note.exists()                                    # a suggestion moves nothing
    assert notes.apply(base) == 1
    moved = base / "pocket-build" / "a.md"
    assert moved.read_text() == "solder the backplate" and not note.exists()
    assert notes.undo(base) == 1 and note.exists()


def test_a_reply_cannot_escape_or_overwrite(base):
    (base / "inbox" / "a.md").write_text("new")
    (base / "etc").mkdir()
    (base / "etc" / "a.md").write_text("old")
    notes.sort(base, lambda prompt: '{"notebook": "../../etc", "title": "x"}')
    assert notes.apply(base) == 0
    assert (base / "etc" / "a.md").read_text() == "old"


def test_unusable_reply_leaves_the_note(base):
    (base / "inbox" / "a.md").write_text("x")
    assert notes.sort(base, lambda prompt: "I cannot do that") == {}


@pytest.mark.parametrize("url", ["https://api.example.com", "http://192.168.1.5:8080", "http://127.0.0.1.example.com"])
def test_only_a_local_model_is_asked(url):
    with pytest.raises(SystemExit):
        notes.check_local(url)
