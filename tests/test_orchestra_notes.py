"""orchestra.notes: suggestions never move anything, apply and undo are safe, and only a local model is asked."""

import shutil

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


def tiny_pdf(text: str) -> bytes:
    """A one-page PDF showing `text`, written by hand so the test needs no PDF library."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, table)


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler-utils not installed")
def test_a_pdf_is_read_and_moved_whole(base):
    data = tiny_pdf("solder the backplate")
    (base / "inbox" / "a.pdf").write_bytes(data)
    (base / "inbox" / "broken.pdf").write_bytes(b"not a pdf")
    seen = []
    found = notes.sort(base, lambda prompt: seen.append(prompt) or '{"notebook": "build"}')
    assert list(found) == ["a.pdf"] and "solder the backplate" in seen[0]
    assert notes.apply(base) == 1 and (base / "build" / "a.pdf").read_bytes() == data


@pytest.mark.parametrize("url", ["https://api.example.com", "http://192.168.1.5:8080", "http://127.0.0.1.example.com"])
def test_only_a_local_model_is_asked(url):
    with pytest.raises(SystemExit):
        notes.check_local(url)
