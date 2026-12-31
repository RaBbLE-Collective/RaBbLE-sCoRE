"""
Upstream device-key check: how a local sCoRE (inference only) uses the public sCoRE for logins.

A local sCoRE on a LAN machine has no accounts of its own. When SCORE_AUTH_UPSTREAM is set,
a Pocket's device key (rbdv_...) is not looked up in the local database: it is sent to the
public sCoRE (POST <upstream>/api/v1/devices/verify), which answers with the owner it
resolves to ({id, name, handle, tier, device_id}) or refuses it. Only device keys go
upstream; nothing else about the Pocket, its audio or its replies does.

The answer is cached so the node keeps working when the internet is down:
  - a good answer is kept SCORE_AUTH_CACHE_S seconds (default 86400, one day) in memory and
    in DATA_DIR/upstream_auth_cache.json (only the sha256 of the key is stored, never the key);
  - a refusal is kept 30 s in memory only, so a key minted a moment ago is not locked out;
  - when the upstream cannot be reached, an expired good answer is still used (the local
    node stays up offline). The cost: a key the owner revoked stays usable on this node
    until the node can reach the upstream again, or at most until the cache is cleared.

Env (local node):
  SCORE_AUTH_UPSTREAM  public sCoRE origin, e.g. https://rabble-score-x7qq.onrender.com. Unset = off.
                       Plain http:// is refused for any host but loopback (the secret would travel in the clear).
  SCORE_VERIFY_SECRET  shared with the public sCoRE (>= 32 chars); sent as a Bearer token.
  SCORE_AUTH_CACHE_S   seconds a good answer is trusted (default 86400).
  SCORE_AUTH_TIMEOUT_S seconds to wait for the upstream (default 5).
"""

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("rabble.upstream_auth")

MIN_SECRET = 32                    # chars: the same floor as SCORE_NODE_SECRET
DEFAULT_CACHE_S = 86400.0          # one day: a revoked key reaches a node within this long
DEFAULT_TIMEOUT_S = 5.0            # a LAN Pocket should not wait long to be let in
REFUSAL_CACHE_S = 30.0             # how long "not a valid key" is remembered
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
VERIFY_PATH = "/api/v1/devices/verify"

_good: dict[str, tuple[float, dict]] = {}     # sha256(key) -> (monotonic-free epoch seconds, owner)
_refused: dict[str, float] = {}               # sha256(key) -> epoch seconds it was refused
_loaded = False


def upstream() -> str:
    """The upstream origin with no trailing slash, or "" when this node uses its own database."""
    return os.getenv("SCORE_AUTH_UPSTREAM", "").strip().rstrip("/")


def enabled() -> bool:
    """True when this server asks an upstream sCoRE about device keys."""
    return bool(upstream())


def _cache_s() -> float:
    """Seconds an accepted key is trusted before it is asked about again."""
    try:
        return max(0.0, float(os.getenv("SCORE_AUTH_CACHE_S", DEFAULT_CACHE_S)))
    except ValueError:
        return DEFAULT_CACHE_S


def _timeout_s() -> float:
    """Seconds to wait for the upstream sCoRE."""
    try:
        return max(0.5, float(os.getenv("SCORE_AUTH_TIMEOUT_S", DEFAULT_TIMEOUT_S)))
    except ValueError:
        return DEFAULT_TIMEOUT_S


def _digest(key: str) -> str:
    """sha256 of a key in hex: what the cache holds, never the key."""
    return hashlib.sha256(key.encode()).hexdigest()


def _cache_path() -> Path:
    """The file the accepted answers are kept in, under DATA_DIR."""
    return Path(os.getenv("DATA_DIR", "data")) / "upstream_auth_cache.json"


def _load() -> None:
    """Read the on-disk cache once per process. A missing or damaged file is an empty cache."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        raw = json.loads(_cache_path().read_text())
        for digest, entry in raw.items():
            _good[digest] = (float(entry["at"]), dict(entry["owner"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _save() -> None:
    """Write the good answers to disk (mode 0600). Never raises: the cache is a convenience."""
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({d: {"at": at, "owner": owner} for d, (at, owner) in _good.items()})
        tmp = path.with_suffix(".tmp")
        tmp.write_text(body)
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except OSError as exc:
        logger.warning("upstream auth cache not saved: %s", type(exc).__name__)


def clear() -> None:
    """Forget every cached answer (memory and disk). Tests, and an owner who wants a revoke to bite now."""
    global _loaded
    _good.clear()
    _refused.clear()
    _loaded = True
    try:
        _cache_path().unlink()
    except OSError:
        pass


def check_config() -> str | None:
    """A plain reason this node cannot use its upstream, or None when it can."""
    base = upstream()
    if not base:
        return "SCORE_AUTH_UPSTREAM is not set"
    parts = urlsplit(base)
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        return "SCORE_AUTH_UPSTREAM must be https:// (http:// only for loopback)"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "SCORE_AUTH_UPSTREAM is not a valid URL"
    if len(os.getenv("SCORE_VERIFY_SECRET", "").strip()) < MIN_SECRET:
        return f"SCORE_VERIFY_SECRET must be at least {MIN_SECRET} characters"
    return None


def resolve(key: str) -> dict | None:
    """A device key to its owner ({id, name, handle, tier, device_id}), or None.

    Blocking (it may call the upstream): call it from a thread, not the event loop.
    """
    _load()
    digest = _digest(key)
    now = time.time()

    refused_at = _refused.get(digest)
    if refused_at is not None and now - refused_at < REFUSAL_CACHE_S:
        return None

    hit = _good.get(digest)
    if hit and now - hit[0] < _cache_s():
        return dict(hit[1])

    problem = check_config()
    if problem:
        logger.error("upstream auth unusable: %s", problem)
        return dict(hit[1]) if hit else None

    try:
        response = httpx.post(
            upstream() + VERIFY_PATH,
            json={"key": key},
            headers={"Authorization": f"Bearer {os.getenv('SCORE_VERIFY_SECRET', '').strip()}"},
            timeout=_timeout_s(),
        )
    except httpx.HTTPError as exc:
        logger.warning("upstream auth unreachable (%s)%s", type(exc).__name__,
                       ": using the cached answer" if hit else "")
        return dict(hit[1]) if hit else None

    if response.status_code == 200:
        owner = response.json()
        _good[digest] = (now, owner)
        _refused.pop(digest, None)
        _save()
        return dict(owner)
    if response.status_code == 404:                  # the key is not (or no longer) valid
        _good.pop(digest, None)
        _refused[digest] = now
        _save()
        return None
    # 401/403 (our secret is wrong), 429, 5xx: the upstream could not say, so treat it as unreachable
    logger.warning("upstream auth answered %s%s", response.status_code,
                   ": using the cached answer" if hit else "")
    return dict(hit[1]) if hit else None
