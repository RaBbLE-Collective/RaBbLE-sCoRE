"""
The Collective MCP server: Claude web and remote Claude Code read (and, for a personal Grimoire, write) through it.

  POST /mcp     JSON-RPC 2.0, MCP streamable HTTP (stateless, JSON replies only; no SSE stream)

Who signs in decides which Grimoire they get (source_for):
  admin tier (the RaBbLE-Architect)  the Collective's Grimoire, read-only (SnapshotSource)
  everyone else                      their own personal Grimoire in R2 under grimoires/<user_id>/ (PersonalSource), read and write

Auth: an MCP OAuth token from the login page (mcp_oauth.py), or the portal's Bearer token / X-API-Key.

Collective source: a local checkout when one exists (GRIMOIRE_PATH, or the sibling repo on a laptop);
otherwise a snapshot of GRIMOIRE_REPO at GRIMOIRE_REF (GITHUB_TOKEN optional for a private repo): the
repo tarball is streamed to a temp file and only the text files (a few MB) are kept under
DATA_DIR/grimoire/<sha>/, refreshed when the branch head moves (checked at most every 5 minutes).
Render's disk is ephemeral, so a restart simply fetches it again.

Collective writes (agent-inbox branch commits) are not built; see log/plans/Collective-MCP-Plan.md.
"""

import asyncio
import logging
import os
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

import mcp_oauth
import storage

logger = logging.getLogger("rabble.mcp")

router = APIRouter()

SERVER_INFO = {"name": "rabble-collective", "title": "RaBbLE Collective", "version": "0.1.0"}
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

_TEXT_EXT = {".md", ".yml", ".yaml", ".txt", ".toml", ".sh", ".py", ".json"}
_SKIP_PARTS = {".git", "node_modules", "__pycache__", ".venv"}
_SKIP_NAMES = {".env", ".secrets", "secrets"}
_MAX_FILE_BYTES = 200_000     # larger files are listed but not indexed or read whole
_READ_CHARS = 40_000          # one grimoire_read page


# ── Sources ──────────────────────────────────────────────────────────────────

def _ok_path(path: str) -> str | None:
    """A normalised repo-relative POSIX path, or None if it is unsafe or not readable text."""
    p = PurePosixPath(path.strip().strip("/"))
    parts = p.parts
    if not parts or p.is_absolute() or ".." in parts or any(x in _SKIP_PARTS for x in parts):
        return None
    if parts[-1] in _SKIP_NAMES or parts[-1].startswith(".env") or p.suffix.lower() not in _TEXT_EXT:
        return None
    return str(p)


class LocalSource:
    kind = "local"

    def __init__(self, root: Path):
        self.root = root.resolve()

    def tree_sync(self) -> list[tuple[str, int]]:
        out = []
        for dirpath, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in _SKIP_PARTS]
            for f in files:
                full = Path(dirpath) / f
                rel = str(full.relative_to(self.root).as_posix())
                if _ok_path(rel):
                    try:
                        out.append((rel, full.stat().st_size))
                    except OSError:
                        pass
        return sorted(out)

    async def tree(self) -> list[tuple[str, int]]:
        return await asyncio.to_thread(self.tree_sync)

    async def read(self, path: str, client=None) -> str | None:
        full = (self.root / path).resolve()
        if self.root not in full.parents or not full.is_file():
            return None
        return await asyncio.to_thread(lambda: full.read_text(encoding="utf-8", errors="replace"))

    def describe(self) -> str:
        return f"local checkout {self.root}"


class SnapshotSource(LocalSource):
    """A GitHub repo at a ref, kept as a text-only copy on disk."""
    kind = "snapshot"
    _RECHECK_S = 300

    def __init__(self, repo: str, ref: str, token: str, base: Path):
        self.repo, self.ref, self.token, self.base = repo, ref, token, base
        self.root = base / "none"
        self._sha, self._checked = "", 0.0
        self._lock: asyncio.Lock | None = None

    def _headers(self, accept: str) -> dict:
        h = {"User-Agent": "rabble-collective-mcp", "Accept": accept}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    async def _fresh(self) -> None:
        if self.root.is_dir() and time.time() - self._checked < self._RECHECK_S:
            return
        self._lock = self._lock or asyncio.Lock()
        async with self._lock:
            if self.root.is_dir() and time.time() - self._checked < self._RECHECK_S:
                return
            try:
                async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
                    r = await c.get(f"https://api.github.com/repos/{self.repo}/commits/{self.ref}",
                                    headers=self._headers("application/vnd.github.sha"))
                    r.raise_for_status()
                    sha = r.text.strip()
                    if sha != self._sha or not self.root.is_dir():
                        await self._download(c, sha)
                self._checked = time.time()
            except (httpx.HTTPError, OSError, tarfile.TarError) as e:
                if not self.root.is_dir():
                    raise httpx.HTTPError(f"snapshot unavailable: {e}")
                logger.warning("mcp snapshot refresh failed, serving the last copy: %s", e)
                self._checked = time.time() - self._RECHECK_S + 30   # try again in 30 s

    async def _download(self, c: httpx.AsyncClient, sha: str) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        url = (f"https://api.github.com/repos/{self.repo}/tarball/{sha}" if self.token
               else f"https://codeload.github.com/{self.repo}/tar.gz/{sha}")
        with tempfile.NamedTemporaryFile(dir=self.base, suffix=".tgz", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            async with c.stream("GET", url, headers=self._headers("application/octet-stream"), timeout=120) as r:
                r.raise_for_status()
                with open(tmp_path, "wb") as f:
                    async for chunk in r.aiter_bytes(1 << 16):
                        f.write(chunk)
            dest = self.base / sha
            await asyncio.to_thread(self._extract, tmp_path, dest)
        finally:
            tmp_path.unlink(missing_ok=True)
        old, self.root, self._sha = self.root, dest, sha
        for d in self.base.iterdir():
            if d.is_dir() and d != dest:
                shutil.rmtree(d, ignore_errors=True)
        logger.info("mcp snapshot: %s@%s -> %s", self.repo, sha[:8], dest)

    @staticmethod
    def _extract(tgz: Path, dest: Path) -> None:
        part = dest.with_name(dest.name + ".part")
        shutil.rmtree(part, ignore_errors=True)
        with tarfile.open(tgz, "r|gz") as t:
            for m in t:
                if not m.isfile() or m.size > _MAX_FILE_BYTES:
                    continue
                rel = _ok_path("/".join(PurePosixPath(m.name).parts[1:]))   # drop the <repo>-<sha>/ prefix
                if not rel:
                    continue
                out = part / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(t.extractfile(m).read())
        shutil.rmtree(dest, ignore_errors=True)
        part.rename(dest)

    async def tree(self):
        await self._fresh()
        return await super().tree()

    async def read(self, path: str, client=None):
        await self._fresh()
        return await super().read(path)

    def describe(self) -> str:
        return f"github {self.repo}@{self.ref} ({self._sha[:8] or 'not fetched'})"


_WRITE_EXT = {".md", ".yml", ".yaml", ".txt", ".json"}
_MAX_PERSONAL_FILES = 500
_USER_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


class PersonalSource:
    """One member's Grimoire: R2 objects under grimoires/<user_id>/ (a local directory when R2 is unset)."""
    kind = "personal"
    writable = True

    def __init__(self, user_id: str):
        if not _USER_ID.match(user_id):
            raise ValueError("bad user id")
        self.key = f"grimoires/{user_id}/"
        self.local = None if storage.configured() else Path(os.getenv("DATA_DIR", "data")) / "grimoires" / user_id

    async def tree(self):
        def go():
            if self.local is not None:
                return LocalSource(self.local).tree_sync() if self.local.is_dir() else []
            return sorted((i["key"][len(self.key):], i["size"]) for i in storage.list_keys(self.key)
                          if _ok_path(i["key"][len(self.key):]))
        return await asyncio.to_thread(go)

    async def read(self, path: str, client=None):
        def go():
            if self.local is not None:
                f = self.local / path
                return f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None
            data = storage.get(self.key + path)
            return None if data is None else data.decode("utf-8", errors="replace")
        return await asyncio.to_thread(go)

    async def write(self, path: str, text: str) -> None:
        data = text.encode()
        if len(data) > _MAX_FILE_BYTES:
            raise ToolError(f"file too large (limit {_MAX_FILE_BYTES} bytes)")
        if (await self.read(path)) is None and len(await self.tree()) >= _MAX_PERSONAL_FILES:
            raise ToolError(f"your Grimoire is full ({_MAX_PERSONAL_FILES} files)")

        def go():
            if self.local is not None:
                f = self.local / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data)
            else:
                storage.put(self.key + path, data, "text/plain; charset=utf-8")
        await asyncio.to_thread(go)

    def describe(self) -> str:
        return "your personal Grimoire"


_source = None


def _find_local() -> Path | None:
    env = os.getenv("GRIMOIRE_PATH", "").strip()
    if env:
        p = Path(env)
        return p if p.is_dir() else None
    here = Path(__file__).resolve().parent
    for c in (here.parent.parent / "RaBbLE-Grimoire", here.parent / "RaBbLE-Grimoire"):
        if c.is_dir():
            return c
    return None


def get_source():
    """The Collective's Grimoire."""
    global _source
    if _source is None:
        local = None if os.getenv("GRIMOIRE_SOURCE", "").lower() == "snapshot" else _find_local()
        _source = LocalSource(local) if local else SnapshotSource(
            os.getenv("GRIMOIRE_REPO", "RaBbLE-Collective/RaBbLE-Grimoire"),
            os.getenv("GRIMOIRE_REF", "new-horizons"),
            os.getenv("GITHUB_TOKEN", "").strip(),
            Path(os.getenv("DATA_DIR", "data")) / "grimoire",
        )
    return _source


def set_source(src) -> None:
    """Tests swap the Collective source here."""
    global _source
    _source = src


def source_for(user: dict):
    """Admin tier (the Architect) gets the Collective; every other account gets its own personal Grimoire."""
    return get_source() if user.get("tier") == "admin" else PersonalSource(str(user["sub"]))


# ── Tools ────────────────────────────────────────────────────────────────────

class ToolError(Exception):
    """Reported to the model as an isError tool result, not a protocol error."""


async def _orient(src, _args: dict) -> str:
    tree = await src.tree()
    paths = {p for p, _ in tree}
    parts = [f"Source: {src.describe()}. {len(tree)} readable files.\n"]
    if src.kind == "personal":
        if not tree:
            parts.append("This Grimoire is empty. It is yours: use grimoire_write to add notes, plans and context "
                         "(start with README.md describing what lives here), and grimoire_read, grimoire_list and "
                         "grimoire_search to find them again in any session.")
        else:
            readme = await src.read("README.md") if "README.md" in paths else None
            if readme:
                parts.append("## README.md\n" + readme[:4000])
            parts.append("## Files\n" + "\n".join(f"{p}  ({n} bytes)" for p, n in tree[:60]))
        return "\n\n".join(parts)
    log = await src.read("log/SESSION-LOG.md") if "log/SESSION-LOG.md" in paths else None
    if log:
        parts.append("## Session log, top (current state and next)\n" + "\n".join(log.splitlines()[:22]))
    gists = [p for p in sorted(paths) if p.startswith("gist/")]
    if gists:
        parts.append("## Gists (distilled orientation; read these first)\n" + "\n".join(gists))
    parts.append("## Where to go next\n"
                 "- registry/epochs/current.epoch.yml: epoch exit evidence\n"
                 "- log/BLOCKERS.md: open blockers\n"
                 "- log/plans/ and log/handoffs/: plans and cold-start handoffs\n"
                 "- RaBbLE-Agent/RaBbLE-Identity.md: who RaBbLE is\n"
                 "Use grimoire_list to browse a directory, grimoire_search to find a topic.")
    return "\n\n".join(parts)


async def _list(src, args: dict) -> str:
    prefix = str(args.get("path", "")).strip().strip("/")
    if ".." in prefix.split("/"):
        raise ToolError("path must not contain '..'")
    tree = await src.tree()
    depth = len(prefix.split("/")) if prefix else 0
    dirs: dict[str, int] = {}
    files: list[tuple[str, int]] = []
    for p, size in tree:
        if prefix and not p.startswith(prefix + "/"):
            continue
        rest = p.split("/")[depth:]
        if len(rest) == 1:
            files.append((rest[0], size))
        else:
            dirs[rest[0]] = dirs.get(rest[0], 0) + 1
    if not dirs and not files:
        raise ToolError(f"nothing under '{prefix or '/'}'")
    lines = [f"{prefix or '/'}"]
    lines += [f"  {d}/  ({n} files)" for d, n in sorted(dirs.items())]
    lines += [f"  {f}  ({s} bytes)" for f, s in files]
    return "\n".join(lines)


async def _read(src, args: dict) -> str:
    path = _ok_path(str(args.get("path", "")))
    if not path:
        raise ToolError("path must be a repo-relative text file (md, yml, txt, ...) inside the Grimoire")
    offset = max(0, int(args.get("offset", 0) or 0))
    text = await src.read(path)
    if text is None:
        raise ToolError(f"not found: {path}")
    page = text[offset:offset + _READ_CHARS]
    more = offset + _READ_CHARS < len(text)
    head = f"{path}  [{offset}:{offset + len(page)} of {len(text)} chars]"
    tail = f"\n\n[truncated; call again with offset={offset + _READ_CHARS}]" if more else ""
    return f"{head}\n\n{page}{tail}"


async def _search(src, args: dict) -> str:
    query = str(args.get("query", "")).strip().lower()
    if not query:
        raise ToolError("query is required")
    prefix = str(args.get("path", "")).strip().strip("/")
    limit = min(max(int(args.get("max_results", 12) or 12), 1), 40)
    terms = query.split()
    tree = [(p, s) for p, s in await src.tree()
            if (not prefix or p.startswith(prefix + "/")) and s <= _MAX_FILE_BYTES]
    texts: dict[str, str] = {}
    sem = asyncio.Semaphore(16)

    async def fetch(p: str):
        async with sem:
            t = await src.read(p)
        if t is not None:
            texts[p] = t

    await asyncio.gather(*(fetch(p) for p, _ in tree))
    scored = []
    for p, t in texts.items():
        low, lp = t.lower(), p.lower()
        hits = sum(low.count(w) for w in terms)
        path_hits = sum(w in lp for w in terms)
        if hits or path_hits:
            scored.append((path_hits * 8 + min(hits, 60), p, low))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return f"No matches for '{query}' ({len(texts)} of {len(tree)} files searched)."
    out = [f"{len(scored)} files match '{query}' ({len(texts)} of {len(tree)} files searched). Top {min(limit, len(scored))}:"]
    for _, p, low in scored[:limit]:
        i = min((low.find(w) for w in terms if w in low), default=-1)
        snippet = ""
        if i >= 0:
            a = texts[p][max(0, i - 80):i + 160].replace("\n", " ")
            snippet = f"\n    \u2026{a}\u2026"
        out.append(f"- {p}{snippet}")
    return "\n".join(out)


async def _write(src, args: dict) -> str:
    if not getattr(src, "writable", False):
        raise ToolError("this Grimoire is read-only")
    path = _ok_path(str(args.get("path", "")))
    if not path or PurePosixPath(path).suffix.lower() not in _WRITE_EXT or path.split("/")[0].startswith("."):
        raise ToolError("path must be a relative .md, .yml, .yaml, .txt or .json file")
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("content (a string) is required")
    mode = str(args.get("mode", "replace"))
    if mode not in ("replace", "append"):
        raise ToolError("mode is 'replace' or 'append'")
    if mode == "append":
        old = await src.read(path) or ""
        content = old + ("" if not old or old.endswith("\n") else "\n") + content
    await src.write(path, content)
    return f"wrote {path} ({len(content.encode())} bytes, {mode})"


_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_RW = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "grimoire_orient": (_orient, _RO, {
        "description": "Start here. Returns the Grimoire's current state: for the Collective, the top of the session log, the gist files to read first and where plans, handoffs and blockers live; for a personal Grimoire, its README and file list.",
        "inputSchema": {"type": "object", "properties": {}},
    }),
    "grimoire_list": (_list, _RO, {
        "description": "List a Grimoire directory (subdirectories with file counts, then files). Empty path lists the root.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Repo-relative directory, e.g. 'log/plans'. Empty for the root."}}},
    }),
    "grimoire_read": (_read, _RO, {
        "description": "Read one Grimoire text file. Long files come in pages of about 40,000 characters; pass offset to continue.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Repo-relative file path, e.g. 'log/plans/Portal-Plan.md'."},
            "offset": {"type": "integer", "description": "Character offset to start from (default 0)."}},
            "required": ["path"]},
    }),
    "grimoire_search": (_search, _RO, {
        "description": "Search the Grimoire's text files for words (all words count; path matches rank higher). Returns file paths with a snippet. Optionally restrict to a directory.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string"},
            "path": {"type": "string", "description": "Only search under this directory."},
            "max_results": {"type": "integer", "description": "1 to 40, default 12."}},
            "required": ["query"]},
    }),
    "grimoire_write": (_write, _RW, {
        "description": "Write a note, plan or context file to your personal Grimoire (not available on the read-only Collective Grimoire). mode 'replace' overwrites the file; 'append' adds to the end.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative path ending .md, .yml, .yaml, .txt or .json, e.g. 'plans/launch.md'."},
            "content": {"type": "string"},
            "mode": {"type": "string", "enum": ["replace", "append"], "description": "Default replace."}},
            "required": ["path", "content"]},
    }),
}


def _tools_for(src) -> dict:
    return {n: t for n, t in TOOLS.items() if n != "grimoire_write" or getattr(src, "writable", False)}


# ── JSON-RPC ─────────────────────────────────────────────────────────────────

def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


async def handle(msg: dict, src=None) -> dict | None:
    """One JSON-RPC message in, one reply out (None for a notification). src defaults to the Collective's Grimoire."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _err(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    src = src or get_source()
    mid, method = msg.get("id"), msg.get("method")
    params = msg.get("params") or {}
    if "id" not in msg:
        return None   # notifications/initialized, notifications/cancelled: nothing to do
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": ("The RaBbLE Collective's Grimoire (its knowledge layer) or your own personal Grimoire. "
                             "Call grimoire_orient first. "
                             + ("Write notes and plans with grimoire_write." if getattr(src, "writable", False)
                                else "This Grimoire is read-only here: to propose a plan or note, hand it to Mark in your reply.")),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    tools = _tools_for(src)
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, **spec, "annotations": ann} for n, (_, ann, spec) in tools.items()]}}
    if method == "tools/call":
        name = params.get("name")
        if name not in tools:
            return _err(mid, -32602, f"unknown tool: {name}")
        try:
            text = await tools[name][0](src, params.get("arguments") or {})
            res = {"content": [{"type": "text", "text": text}], "isError": False}
        except ToolError as e:
            res = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except (ValueError, TypeError) as e:
            res = {"content": [{"type": "text", "text": f"bad arguments: {e}"}], "isError": True}
        except (httpx.HTTPError, storage.Unavailable) as e:
            logger.warning("mcp %s: source error: %s", name, e)
            res = {"content": [{"type": "text", "text": "The Grimoire source is unreachable right now; try again shortly."}], "isError": True}
        return {"jsonrpc": "2.0", "id": mid, "result": res}
    return _err(mid, -32601, f"method not found: {method}")


@router.post("/mcp")
async def mcp_post(request: Request, user: dict = Depends(mcp_oauth.mcp_user)):
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse(_err(None, -32700, "parse error"), status_code=400)
    src = source_for(user)
    if isinstance(body, list):
        replies = [r for r in [await handle(m, src) for m in body] if r is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    reply = await handle(body, src)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)


@router.get("/mcp")
async def mcp_get(user: dict = Depends(mcp_oauth.mcp_user)):
    return Response(status_code=405, headers={"Allow": "POST"})
