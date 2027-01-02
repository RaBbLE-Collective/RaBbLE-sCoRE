"""Sealed cosmos backup: the round trip, what the target can see, and what the server refuses."""

import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import cosmos_blobs
import storage
from conftest import FakeR2
from orchestra import cosmos

needs_age = pytest.mark.skipif(not shutil.which("age-keygen"), reason="age not installed")


@pytest.fixture
def keys(tmp_path, monkeypatch):
    """A throwaway key pair, unprotected so that no terminal is needed."""
    monkeypatch.setenv("RABBLE_COSMOS_CONFIG", str(tmp_path / "config"))
    (tmp_path / "config").mkdir()
    secret, public = cosmos.new_key()
    (tmp_path / "config" / "recipients.txt").write_text(public + "\n")
    return secret.encode()


@needs_age
def test_round_trip_leaks_nothing_and_resends_nothing(tmp_path, keys, monkeypatch):
    monkeypatch.setattr(cosmos, "PART_BYTES", 8)                      # force several parts
    base = tmp_path / "cosmos"
    (base / "notes" / "inbox").mkdir(parents=True)
    (base / "notes" / "inbox" / "physics.pdf").write_bytes(b"momentum is conserved")
    target = cosmos.FolderTarget(str(tmp_path / "drive"))
    assert cosmos.backup(base, target) == 1
    stored = b"".join(p.read_bytes() for p in target.path.iterdir())
    assert b"momentum" not in stored and b"physics" not in stored
    assert not any("physics" in name for name in target.names())
    before = target.names()
    assert cosmos.backup(base, target) == 0 and target.names() == before
    assert cosmos.restore(target, tmp_path / "back", keys) == 1
    assert (tmp_path / "back" / "notes" / "inbox" / "physics.pdf").read_bytes() == b"momentum is conserved"


@needs_age
def test_a_removed_file_is_still_in_the_earlier_manifest(tmp_path, keys):
    base = tmp_path / "cosmos"
    base.mkdir()
    (base / "a.md").write_text("keep me")
    target = cosmos.FolderTarget(str(tmp_path / "drive"))
    cosmos.backup(base, target)
    first = next(n for n in target.names() if n.startswith("manifest-"))
    (base / "a.md").unlink()
    cosmos.backup(base, target)
    assert cosmos.restore(target, tmp_path / "now", keys) == 0
    assert cosmos.restore(target, tmp_path / "then", keys, first) == 1


@needs_age
def test_a_moved_file_is_not_sent_again(tmp_path, keys):
    base = tmp_path / "cosmos"
    base.mkdir()
    (base / "a.pdf").write_bytes(b"lecture one")
    target = cosmos.FolderTarget(str(tmp_path / "drive"))
    cosmos.backup(base, target)
    (base / "physics").mkdir()
    (base / "a.pdf").rename(base / "physics" / "a.pdf")
    assert cosmos.backup(base, target) == 0
    assert cosmos.restore(target, tmp_path / "back", keys) == 1
    assert (tmp_path / "back" / "physics" / "a.pdf").read_bytes() == b"lecture one"


def test_the_key_never_goes_over_plain_http():
    with pytest.raises(SystemExit):
        cosmos.ServerTarget("http://score.example.com", "k")


# ── the server ───────────────────────────────────────────────────────────────

SEALED = cosmos_blobs.AGE_HEADER + b"ciphertext"


def client(user_id: str, tier: str = "free") -> TestClient:
    app = FastAPI()
    app.include_router(cosmos_blobs.router)
    token = auth.make_token(user_id, "x", tier)
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


@pytest.fixture(params=["folder", "r2"])
def server_store(request, tmp_path, monkeypatch):
    cosmos_blobs._used.clear()
    if request.param == "r2":
        storage.set_client(FakeR2())
    else:
        monkeypatch.setenv("COSMOS_LOCAL_DIR", str(tmp_path / "blobs"))
    yield
    storage.set_client(None)


def test_server_keeps_sealed_blobs_apart_and_never_overwrites(server_store):
    mine, theirs = client("user-aaaaaa"), client("user-bbbbbb")
    assert mine.put("/api/v1/cosmos/blobs/abcdefgh", content=SEALED).status_code == 200
    assert mine.put("/api/v1/cosmos/blobs/abcdefgh", content=SEALED + b"x").status_code == 409
    assert mine.get("/api/v1/cosmos/blobs/abcdefgh").content == SEALED
    assert theirs.get("/api/v1/cosmos/blobs/abcdefgh").status_code == 404
    assert mine.get("/api/v1/cosmos/blobs").json()["blobs"] == [{"name": "abcdefgh", "size": len(SEALED)}]


def test_server_refuses_plaintext_guests_and_over_quota(server_store, monkeypatch):
    mine = client("user-aaaaaa")
    assert mine.put("/api/v1/cosmos/blobs/abcdefgh", content=b"my diary").status_code == 400
    assert client("guest-cccccc", "guest").get("/api/v1/cosmos/blobs").status_code == 403
    monkeypatch.setenv("COSMOS_QUOTA_BYTES", str(len(SEALED)))
    assert mine.put("/api/v1/cosmos/blobs/abcdefgh", content=SEALED).status_code == 200
    assert mine.put("/api/v1/cosmos/blobs/ijklmnop", content=SEALED).status_code == 413


def test_server_says_so_when_it_has_nowhere_safe_to_keep_a_backup(monkeypatch):
    monkeypatch.delenv("COSMOS_LOCAL_DIR", raising=False)
    storage.set_client(None)
    monkeypatch.delenv("R2_ENDPOINT", raising=False)
    assert client("user-aaaaaa").put("/api/v1/cosmos/blobs/abcdefgh", content=SEALED).status_code == 503


def test_a_session_can_replace_and_delete_and_the_old_copy_stays(server_store):
    mine = client("user-aaaaaa")
    url = "/api/v1/cosmos/blobs/abcdefgh"
    newer = SEALED + b"2"
    assert mine.put(url + "?replace=true", content=SEALED).status_code == 404     # nothing to replace yet
    assert mine.put(url, content=SEALED).status_code == 200
    assert mine.put(url + "?replace=true", content=newer).status_code == 200
    assert mine.get(url).content == newer
    assert mine.get(url + "?previous=true").content == SEALED
    assert mine.get("/api/v1/cosmos/blobs").json()["blobs"] == [{"name": "abcdefgh", "size": len(newer)}]
    assert client("user-bbbbbb").delete(url).status_code == 404                  # never another account's
    assert mine.delete(url).status_code == 200
    assert mine.get(url).status_code == 404
    assert mine.get("/api/v1/cosmos/blobs").json()["blobs"] == []
    assert mine.get(url + "?previous=true").content == newer


def test_a_key_can_only_add(server_store, monkeypatch):
    import auth_routes
    monkeypatch.setattr(auth_routes, "verify_api_key", lambda key: {"id": "user-aaaaaa", "name": "x", "tier": "pro"})
    keyed = client("user-aaaaaa")
    del keyed.headers["Authorization"]
    keyed.headers["X-API-Key"] = "a-key"
    url = "/api/v1/cosmos/blobs/abcdefgh"
    assert keyed.put(url, content=SEALED).status_code == 200
    assert keyed.put(url + "?replace=true", content=SEALED).status_code == 403
    assert keyed.delete(url).status_code == 403


def test_pro_has_its_own_allowance_and_may_always_shrink(server_store, monkeypatch):
    pro = client("user-aaaaaa", "pro")
    url = "/api/v1/cosmos/blobs/abcdefgh"
    monkeypatch.setenv("COSMOS_QUOTA_PRO_BYTES", str(len(SEALED) + 1))
    assert pro.put(url, content=SEALED + b"x").status_code == 200
    assert pro.put(url + "?replace=true", content=SEALED + b"xy").status_code == 413
    monkeypatch.setenv("COSMOS_QUOTA_PRO_BYTES", "1")
    assert pro.put(url + "?replace=true", content=SEALED).status_code == 200
    assert cosmos_blobs.quota_for("pro") == 1


def test_each_tier_gets_its_allowance(monkeypatch):
    for name in ("COSMOS_QUOTA_BYTES", "COSMOS_QUOTA_PRO_BYTES"):
        monkeypatch.delenv(name, raising=False)
    assert cosmos_blobs.quota_for("free") == 25 * 1024 ** 2
    assert cosmos_blobs.quota_for("pro") == 250 * 1024 ** 2
    assert cosmos_blobs.quota_for("admin") == 5 * 1024 ** 3
