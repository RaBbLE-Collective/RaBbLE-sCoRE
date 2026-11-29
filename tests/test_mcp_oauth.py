"""MCP OAuth (mcp_oauth.py) and per-account Grimoire routing (grimoire_mcp.py): the connector's whole path, offline."""

import base64
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import auth
import db
import grimoire_mcp as g
import mailer
import rate_limit
import users

PW = "correct horse battery"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
COLLECTIVE = {"log/SESSION-LOG.md": "## LATEST\nCollective state\n"}


class _Collective:
    kind = "fake"

    async def tree(self):
        return [(p, len(t)) for p, t in COLLECTIVE.items()]

    async def read(self, path, client=None):
        return COLLECTIVE.get(path)

    def describe(self):
        return "fake collective"


@pytest.fixture()
def c(data_dir, monkeypatch):
    for k in ("ACCOUNT_CAP", "REQUIRE_VERIFIED_EMAIL", "AUTH_IP_HEADER", "MAIL_PROVIDER", "SIGNUP_INVITE_ONLY", "RABBLE_ADMIN_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://score.test")
    rate_limit._windows.clear()
    mailer.set_mailer(mailer.ConsoleMailer())
    g.set_source(_Collective())
    import main
    yield TestClient(main.app, follow_redirects=False)
    g.set_source(None)
    mailer.set_mailer(None)
    rate_limit._windows.clear()


def signup(c, name, admin=False):
    tok = users.create_invite(created_by="t").token
    r = c.post("/api/v1/auth/signup", json={"username": name, "email": f"{name}@example.com", "password": PW, "invite_token": tok})
    assert r.status_code == 201
    if admin:
        db.execute("UPDATE users SET tier = 'admin' WHERE handle = ?", (name.lower(),))


def register(c, uris=(REDIRECT,)):
    r = c.post("/oauth/register", json={"redirect_uris": list(uris), "client_name": "Claude <b>"})
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def authorize(c, cid, name="alice", pw=PW, challenge=CHALLENGE, redirect=REDIRECT):
    q = {"response_type": "code", "client_id": cid, "redirect_uri": redirect, "code_challenge": challenge,
         "code_challenge_method": "S256", "state": "st8", "resource": "https://score.test/mcp"}
    return c.post("/oauth/authorize", data={**q, "identifier": name, "password": pw})


def code_from(r):
    assert r.status_code == 303, r.text
    qs = parse_qs(urlsplit(r.headers["location"]).query)
    assert qs["state"] == ["st8"]
    return qs["code"][0]


def exchange(c, cid, code, verifier=VERIFIER, redirect=REDIRECT):
    return c.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": cid, "code": code,
                                        "code_verifier": verifier, "redirect_uri": redirect})


def rpc(c, token, method, params=None, mid=1):
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}},
                  headers={"Authorization": f"Bearer {token}"})


def tool(c, token, name, **args):
    r = rpc(c, token, "tools/call", {"name": name, "arguments": args}).json()["result"]
    return r["isError"], r["content"][0]["text"]


def connect(c, name):
    cid = register(c)
    t = exchange(c, cid, code_from(authorize(c, cid, name))).json()
    return cid, t


def test_metadata(c):
    pr = c.get("/.well-known/oauth-protected-resource").json()
    assert pr["resource"] == "https://score.test/mcp" and pr["authorization_servers"] == ["https://score.test"]
    assert c.get("/.well-known/oauth-protected-resource/mcp").json() == pr
    meta = c.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"] and meta["registration_endpoint"].endswith("/oauth/register")


def test_unauthenticated_mcp_points_at_the_metadata(c, monkeypatch):
    monkeypatch.setattr(auth, "DEMO_MODE", True)          # the public demo takes a bare request for a guest: still 401 here
    monkeypatch.setattr(auth, "DEMO_MODE_PUBLIC", True)
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401
    assert 'resource_metadata="https://score.test/.well-known/oauth-protected-resource"' in r.headers["www-authenticate"]


@pytest.mark.parametrize("uris", [["http://evil.example/cb"], ["ftp://x/y"], [], ["https://x/y#frag"], "nope"])
def test_register_rejects_bad_redirects(c, uris):
    assert c.post("/oauth/register", json={"redirect_uris": uris}).status_code == 400


def test_register_allows_loopback_http(c):
    assert register(c, ("http://localhost:33418/callback", "http://127.0.0.1:1/cb"))


def test_login_page_escapes_and_locks_down(c):
    cid = register(c)
    r = c.get("/oauth/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT,
                                          "code_challenge": CHALLENGE, "code_challenge_method": "S256", "state": 'a"><script>'})
    assert r.status_code == 200 and "Claude &lt;b&gt;" in r.text and "<script>" not in r.text
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_authorize_never_redirects_to_an_unregistered_address(c):
    cid = register(c)
    signup(c, "alice")
    r = authorize(c, cid, redirect="https://evil.example/steal")
    assert r.status_code == 400 and "location" not in r.headers
    r = c.get("/oauth/authorize", params={"response_type": "code", "client_id": "nope", "redirect_uri": REDIRECT,
                                          "code_challenge": CHALLENGE, "code_challenge_method": "S256"})
    assert r.status_code == 400


def test_pkce_s256_is_required(c):
    cid = register(c)
    r = c.get("/oauth/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT,
                                          "code_challenge": CHALLENGE, "code_challenge_method": "plain"})
    assert r.status_code == 400


def test_wrong_password_shows_the_page_again(c):
    cid = register(c)
    signup(c, "alice")
    r = authorize(c, cid, pw="wrong password here")
    assert r.status_code == 401 and "Invalid username or password" in r.text and "location" not in r.headers


def test_full_flow_and_the_token_is_scoped_to_mcp(c):
    signup(c, "alice")
    cid, t = connect(c, "alice")
    assert t["token_type"] == "Bearer" and t["refresh_token"].startswith("mr_")
    r = rpc(c, t["access_token"], "initialize", {"protocolVersion": "2025-06-18"})
    assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "rabble-collective"
    # the audience keeps an MCP token out of the rest of the API
    assert c.get("/api/v1/usage", headers={"Authorization": f"Bearer {t['access_token']}"}).status_code == 401


def test_code_is_single_use_and_bound_to_the_verifier_and_redirect(c):
    signup(c, "alice")
    cid = register(c)
    code = code_from(authorize(c, cid))
    assert exchange(c, cid, code, verifier="x" * 64).status_code == 400   # wrong verifier burns the code
    assert exchange(c, cid, code).status_code == 400
    code = code_from(authorize(c, cid))
    assert exchange(c, cid, code, redirect="https://claude.ai/other").status_code == 400
    code = code_from(authorize(c, cid))
    assert exchange(c, cid, code).status_code == 200
    assert exchange(c, cid, code).status_code == 400
    other = register(c)
    code = code_from(authorize(c, cid))
    assert exchange(c, other, code).status_code == 400    # another client cannot redeem it


def test_refresh_rotates_and_reuse_revokes_the_family(c):
    signup(c, "alice")
    cid, t = connect(c, "alice")
    r = c.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["refresh_token"]})
    assert r.status_code == 200
    new = r.json()
    assert new["refresh_token"] != t["refresh_token"] and rpc(c, new["access_token"], "ping").status_code == 200
    again = c.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": t["refresh_token"]})
    assert again.status_code == 400
    after = c.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": new["refresh_token"]})
    assert after.status_code == 400    # the family is dead


def test_the_login_decides_the_grimoire(c):
    signup(c, "markm", admin=True)
    signup(c, "alice")
    _, arch = connect(c, "markm")
    _, alice = connect(c, "alice")
    err, text = tool(c, arch["access_token"], "grimoire_orient")
    assert not err and "Collective state" in text
    err, text = tool(c, alice["access_token"], "grimoire_orient")
    assert not err and "personal Grimoire" in text and "Collective state" not in text
    names = lambda tok: {t["name"] for t in rpc(c, tok, "tools/list").json()["result"]["tools"]}
    assert "grimoire_write" in names(alice["access_token"]) and "grimoire_write" not in names(arch["access_token"])
    # the Collective Grimoire does not offer the tool at all, so a call is a protocol error, not a tool result
    r = rpc(c, arch["access_token"], "tools/call", {"name": "grimoire_write", "arguments": {"path": "x.md", "content": "no"}})
    assert r.json()["error"]["code"] == -32602


def test_personal_grimoire_roundtrip_and_isolation(c):
    signup(c, "alice")
    signup(c, "bob")
    _, a = connect(c, "alice")
    _, b = connect(c, "bob")
    tok = a["access_token"]
    assert not tool(c, tok, "grimoire_write", path="plans/launch.md", content="Ship the portal")[0]
    assert not tool(c, tok, "grimoire_write", path="plans/launch.md", content="then the MCP", mode="append")[0]
    err, text = tool(c, tok, "grimoire_read", path="plans/launch.md")
    assert not err and "Ship the portal\nthen the MCP" in text
    assert "plans/" in tool(c, tok, "grimoire_list")[1]
    assert "plans/launch.md" in tool(c, tok, "grimoire_search", query="portal")[1]
    # bob sees none of it
    assert tool(c, b["access_token"], "grimoire_read", path="plans/launch.md")[0]
    assert "empty" in tool(c, b["access_token"], "grimoire_orient")[1]


@pytest.mark.parametrize("path", ["../x.md", ".git/x.md", "a.exe", ".hidden/x.md", "x.png"])
def test_personal_write_rejects_bad_paths(c, path):
    signup(c, "alice")
    _, a = connect(c, "alice")
    assert tool(c, a["access_token"], "grimoire_write", path=path, content="x")[0]


def test_personal_grimoire_uses_r2_when_configured(c, r2):
    signup(c, "alice")
    _, a = connect(c, "alice")
    assert not tool(c, a["access_token"], "grimoire_write", path="n.md", content="hello")[0]
    assert any(k.startswith("score/grimoires/") or k.startswith("grimoires/") for k in r2.objects)
    assert "hello" in tool(c, a["access_token"], "grimoire_read", path="n.md")[1]


def test_portal_bearer_still_works_on_mcp(c):
    signup(c, "alice")
    t = c.post("/api/v1/auth/login", json={"identifier": "alice", "password": PW}).json()["token"]
    assert rpc(c, t, "ping").status_code == 200
