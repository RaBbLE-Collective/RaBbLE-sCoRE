"""
OAuth 2.1 for the Collective MCP: the sign-in page Claude opens when you add the connector.

  GET  /.well-known/oauth-protected-resource[/mcp]   RFC 9728: /mcp is protected, here is its authorization server
  GET  /.well-known/oauth-authorization-server       RFC 8414 metadata
  POST /oauth/register                               RFC 7591 dynamic client registration (public clients)
  GET  /oauth/authorize                              the login page (the same accounts as the portal)
  POST /oauth/authorize                              checks the password, issues a one-time code, redirects back
  POST /oauth/token                                  authorization_code + PKCE S256, and refresh_token (rotating)

The access token is a short JWT for the member's own account, audience = the /mcp URL, typ "mcp". Its
audience keeps it out of every other route (auth.decode_token refuses a token that carries one). Which
Grimoire the member sees is decided per request from their tier, not baked into the token.

Env: MCP_PUBLIC_URL (default https://score.joinrabble.world) is the issuer and the base of /mcp.
     MCP_ACCESS_TTL_MIN (default 60), MCP_REFRESH_TTL_DAYS (default 30).
"""

import base64
import hashlib
import html
import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jose import JWTError, jwt

import accounts
import accounts_routes
import auth
import db
import rate_limit
import users as user_store

logger = logging.getLogger("rabble.mcp.oauth")

router = APIRouter()

SCOPE = "grimoire"
_CODE_TTL_S = 600
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}
_MAX_CLIENTS = 5000


def issuer() -> str:
    return os.getenv("MCP_PUBLIC_URL", "https://score.joinrabble.world").strip().rstrip("/")


def resource() -> str:
    return issuer() + "/mcp"


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "")))
    except ValueError:
        return default


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _in(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def challenge_header() -> str:
    return f'Bearer resource_metadata="{issuer()}/.well-known/oauth-protected-resource"'


# ── metadata ─────────────────────────────────────────────────────────────────

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource():
    return {"resource": resource(), "authorization_servers": [issuer()],
            "scopes_supported": [SCOPE], "bearer_methods_supported": ["header"],
            "resource_name": "RaBbLE Collective"}


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/mcp")
def authorization_server():
    base = issuer()
    return {"issuer": base, "authorization_endpoint": base + "/oauth/authorize",
            "token_endpoint": base + "/oauth/token", "registration_endpoint": base + "/oauth/register",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": [SCOPE]}


# ── dynamic client registration ──────────────────────────────────────────────

def _redirect_ok(uri: str) -> bool:
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    if u.fragment or not u.netloc:
        return False
    return u.scheme == "https" or (u.scheme == "http" and (u.hostname or "") in _LOOPBACK)


async def _form(request: Request) -> dict:
    """An application/x-www-form-urlencoded body as {name: first value}. Hand-parsed (no python-multipart
    dependency): OAuth forms are always urlencoded, and 16 KB is far past any real one."""
    body = await request.body()
    if len(body) > 16384:
        raise HTTPException(413, "request too large")
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}


def _err(status: int, code: str, desc: str) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": desc}, status_code=status,
                        headers={"Cache-Control": "no-store"})


@router.post("/oauth/register")
async def register(request: Request):
    rate_limit.apply_limit(f"mcp:register:{accounts_routes._h(accounts_routes._ip(request))}", 3600, 30, "mcp register")
    try:
        body = await request.json()
        uris = body["redirect_uris"]
    except (ValueError, KeyError, TypeError):
        return _err(400, "invalid_client_metadata", "redirect_uris is required")
    if not isinstance(uris, list) or not uris or len(uris) > 10 or not all(isinstance(u, str) and _redirect_ok(u) for u in uris):
        return _err(400, "invalid_redirect_uri", "redirect_uris must be https URLs or http loopback URLs")
    if (db.query_one("SELECT COUNT(*) AS n FROM mcp_clients") or {"n": 0})["n"] >= _MAX_CLIENTS:
        return _err(503, "temporarily_unavailable", "client registrations are closed for now")
    name = str(body.get("client_name") or "MCP client")[:80]
    cid = "mcp_" + secrets.token_urlsafe(18)
    db.execute("INSERT INTO mcp_clients (client_id, client_name, redirect_uris, created_at) VALUES (?, ?, ?, ?)",
               (cid, name, json.dumps(uris), db.now_ts()))
    return JSONResponse({"client_id": cid, "client_name": name, "redirect_uris": uris,
                         "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                         "token_endpoint_auth_method": "none", "scope": SCOPE}, status_code=201)


def _client(cid: str) -> dict | None:
    row = db.query_one("SELECT * FROM mcp_clients WHERE client_id = ?", (cid,))
    if row:
        row["redirect_uris"] = json.loads(row["redirect_uris"])
    return row


# ── the login page ───────────────────────────────────────────────────────────

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>RaBbLE: connect</title>
<style>
:root{--bg:#0a0010;--surface:#12132a;--raised:#1a1b2e;--border:#2a2840;--text:#e8e6f0;--muted:#6b6880;--magenta:#ff2d9b;--cyan:#00f5ff;--red:#ff2d6a}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:16px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}
main{width:min(26rem,92vw);background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:2rem}
h1{margin:0 0 .25rem;font-size:1.25rem;color:var(--magenta)}p{margin:.25rem 0 1rem;color:var(--muted)}b{color:var(--text)}
label{display:block;margin:.75rem 0 .25rem;font-size:.85rem;color:var(--muted)}
input[type=text],input[type=password]{width:100%;padding:.6rem .7rem;background:var(--raised);color:var(--text);border:1px solid var(--border);border-radius:6px;font:inherit}
input:focus{outline:2px solid var(--cyan);outline-offset:1px}
button{margin-top:1.25rem;width:100%;padding:.7rem;background:var(--magenta);color:var(--bg);border:0;border-radius:6px;font:inherit;font-weight:700;cursor:pointer}
.err{color:var(--red);margin:.75rem 0 0}.fine{font-size:.8rem;margin-top:1rem}
</style></head><body><main>
<h1>RaBbLE</h1>
<p>Sign in to connect <b>__CLIENT__</b> to your Grimoire.</p>
__ERROR__
<form method="post" action="/oauth/authorize" autocomplete="on">
__HIDDEN__
<label for="u">Username or email</label><input id="u" name="identifier" type="text" autocomplete="username" required autofocus>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in and connect</button>
</form>
<p class="fine">The same account as the RaBbLE portal. This connector reads your Grimoire; a personal Grimoire can also be written to.</p>
</main></body></html>"""

_PARAMS = ("response_type", "client_id", "redirect_uri", "code_challenge", "code_challenge_method", "state", "scope", "resource")


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https: http://localhost:* http://127.0.0.1:*; frame-ancestors 'none'; base-uri 'none'"})


def _page(params: dict, client: dict, error: str = "", status: int = 200) -> HTMLResponse:
    hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(params.get(k, ""), quote=True)}">' for k in _PARAMS)
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    return _html(_PAGE.replace("__CLIENT__", html.escape(client["client_name"] or "an app"))
                 .replace("__ERROR__", err).replace("__HIDDEN__", hidden), status)


def _problem(msg: str) -> HTMLResponse:
    return _html(f"<!doctype html><meta charset=utf-8><title>RaBbLE</title><body style='font:16px monospace;padding:2rem'>{html.escape(msg)}</body>", 400)


def _validate(p: dict):
    """(client, None) when the request may show a login page, else (None, an HTML error). A bad client or
    redirect is never redirected to: it would send the user (and a code) to an address nobody vouched for."""
    client = _client(p.get("client_id", ""))
    if not client:
        return None, _problem("Unknown client. Add the connector again.")
    if p.get("redirect_uri") not in client["redirect_uris"]:
        return None, _problem("That redirect address is not registered for this client.")
    if p.get("response_type") != "code" or p.get("code_challenge_method") != "S256" or not p.get("code_challenge"):
        return None, _problem("This connector must use the code flow with PKCE (S256).")
    if p.get("resource") and p["resource"].rstrip("/") != resource():
        return None, _problem("That resource is not served here.")
    return client, None


@router.get("/oauth/authorize")
def authorize_page(request: Request):
    p = {k: request.query_params.get(k, "") for k in _PARAMS}
    client, bad = _validate(p)
    return bad or _page(p, client)


@router.post("/oauth/authorize")
async def authorize_submit(request: Request):
    form = await _form(request)
    p = {k: form.get(k, "") for k in _PARAMS}
    client, bad = _validate(p)
    if bad:
        return bad
    try:
        acct = accounts_routes.authenticate(form.get("identifier", ""), form.get("password", ""), request)
    except HTTPException as e:
        return _page(p, client, "Invalid username or password." if e.status_code == 401 else "Too many attempts. Wait a few minutes.", e.status_code)
    except accounts_routes.NotVerified:
        return _page(p, client, "Verify your email first: check your inbox for the link.", 403)
    code = "mc_" + secrets.token_urlsafe(32)
    db.execute("INSERT INTO mcp_codes (code_hash, client_id, user_id, redirect_uri, code_challenge, created_at, expires_at, used) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
               (_sha(code), client["client_id"], acct["user_id"], p["redirect_uri"], p["code_challenge"],
                db.now_ts(), _in(timedelta(seconds=_CODE_TTL_S))))
    q = {"code": code}
    if p["state"]:
        q["state"] = p["state"]
    sep = "&" if "?" in p["redirect_uri"] else "?"
    return RedirectResponse(p["redirect_uri"] + sep + urlencode(q), status_code=303, headers={"Cache-Control": "no-store"})


# ── tokens ───────────────────────────────────────────────────────────────────

def _access_token(user_id: str, client_id: str) -> tuple[str, int]:
    ttl = _int_env("MCP_ACCESS_TTL_MIN", 60) * 60
    now = time.time()
    tok = jwt.encode({"iss": issuer(), "sub": user_id, "aud": resource(), "scope": SCOPE, "typ": "mcp",
                      "cid": client_id, "iat": now, "exp": now + ttl}, auth.SECRET, algorithm=auth.ALGORITHM)
    return tok, ttl


def _issue_refresh(user_id: str, client_id: str, family: str | None = None) -> str:
    raw = "mr_" + secrets.token_urlsafe(32)
    db.execute("INSERT INTO mcp_refresh (token_hash, user_id, client_id, family_id, created_at, expires_at, used, revoked) "
               "VALUES (?, ?, ?, ?, ?, ?, 0, 0)",
               (_sha(raw), user_id, client_id, family or secrets.token_urlsafe(12), db.now_ts(),
                _in(timedelta(days=_int_env("MCP_REFRESH_TTL_DAYS", 30)))))
    return raw


def _token_reply(user_id: str, client_id: str, family: str | None = None) -> JSONResponse:
    access, ttl = _access_token(user_id, client_id)
    return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": ttl, "scope": SCOPE,
                         "refresh_token": _issue_refresh(user_id, client_id, family)},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _pkce_ok(verifier: str, challenge: str) -> bool:
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return secrets.compare_digest(digest, challenge)


@router.post("/oauth/token")
async def token(request: Request):
    rate_limit.apply_limit(f"mcp:token:{accounts_routes._h(accounts_routes._ip(request))}", 600, 60, "mcp token")
    f = await _form(request)
    grant, cid = f.get("grant_type", ""), f.get("client_id", "")
    client = _client(cid)
    if not client:
        return _err(401, "invalid_client", "unknown client")
    now = db.now_ts()
    if grant == "authorization_code":
        code, verifier = f.get("code", ""), f.get("code_verifier", "")
        row = db.query_one("SELECT * FROM mcp_codes WHERE code_hash = ?", (_sha(code),))
        # the code is spent first: a wrong verifier or redirect burns it, so a stolen code gets one guess
        if not row or db.execute("UPDATE mcp_codes SET used = 1 WHERE code_hash = ? AND used = 0", (row["code_hash"],)) != 1:
            return _err(400, "invalid_grant", "code is invalid or already used")
        if row["client_id"] != cid or row["expires_at"] <= now or f.get("redirect_uri", "") != row["redirect_uri"] \
                or not verifier or not _pkce_ok(verifier, row["code_challenge"]):
            return _err(400, "invalid_grant", "code does not match this request")
        if f.get("resource") and f["resource"].rstrip("/") != resource():
            return _err(400, "invalid_target", "that resource is not served here")
        return _token_reply(row["user_id"], cid)
    if grant == "refresh_token":
        raw = f.get("refresh_token", "")
        row = db.query_one("SELECT * FROM mcp_refresh WHERE token_hash = ?", (_sha(raw),))
        if not row or row["client_id"] != cid or row["revoked"] or row["expires_at"] <= now:
            return _err(400, "invalid_grant", "refresh token is invalid or expired")
        if db.execute("UPDATE mcp_refresh SET used = 1 WHERE token_hash = ? AND used = 0 AND revoked = 0", (row["token_hash"],)) != 1:
            db.execute("UPDATE mcp_refresh SET revoked = 1 WHERE family_id = ?", (row["family_id"],))
            logger.warning("mcp refresh reuse detected user_id=%s", row["user_id"])
            return _err(400, "invalid_grant", "refresh token was already used")
        if not accounts.by_user_id(row["user_id"]):
            return _err(400, "invalid_grant", "account is gone")
        return _token_reply(row["user_id"], cid, row["family_id"])
    return _err(400, "unsupported_grant_type", "use authorization_code or refresh_token")


# ── the /mcp gate ────────────────────────────────────────────────────────────

def verify_access_token(raw: str) -> dict | None:
    """The member's claims for a valid MCP access token, else None."""
    try:
        c = jwt.decode(raw, auth.SECRET, algorithms=[auth.ALGORITHM], audience=resource(), issuer=issuer())
    except JWTError:
        return None
    if c.get("typ") != "mcp" or not accounts.session_valid(c):
        return None
    prof = user_store.get_user(c["sub"])
    if not prof or prof.tier == "guest":
        return None
    return {"sub": c["sub"], "name": prof.display_name, "handle": prof.handle, "tier": prof.tier}


async def mcp_user(request: Request) -> dict:
    """A member by MCP OAuth token, or by the portal's own Bearer token or X-API-Key (Claude Code with a header).
    A 401 carries the metadata pointer that tells an MCP client where to sign in."""
    hdr = request.headers.get("authorization", "")
    if hdr[:7].lower() == "bearer ":
        claims = verify_access_token(hdr[7:].strip())
        if claims:
            return claims
    if not hdr and not request.headers.get("x-api-key"):
        # No credentials at all. The public demo would take this for a guest (and answer 403): an MCP client
        # needs the 401 and the metadata pointer to start signing in.
        raise HTTPException(401, "Sign in to connect.", headers={"WWW-Authenticate": challenge_header()})
    try:
        creds = await auth._bearer(request)
        user = await auth.require_user(request, creds, request.headers.get("x-api-key"))
        return await auth.require_member(user)
    except HTTPException as e:
        if e.status_code == 401:
            raise HTTPException(401, e.detail, headers={"WWW-Authenticate": challenge_header()})
        raise
