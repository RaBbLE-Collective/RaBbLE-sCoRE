"""Sealed backup blobs for a member's cosmos: /api/v1/cosmos/blobs.

The client (orchestra/cosmos.py) encrypts with `age` to the member's own public keys before
uploading, so this server holds ciphertext it has no key for. Names are random, so it learns no file
name either. It does see the account, how many blobs there are, their sizes and when they arrived.

Blobs are create-only: nothing here overwrites or deletes, so a stolen API key cannot destroy a
backup. Anything that does not start with the age header is refused, so a client bug cannot store
plaintext by accident.

Storage is R2 under cosmos/<user id>/ (storage.py, counted against the monthly request budget), or
the folder COSMOS_LOCAL_DIR on a self-hosted node. With neither, the routes answer 503: a hosted
disk is wiped on every deploy and must never be reported as a backup.

Env:
  COSMOS_LOCAL_DIR     folder for a self-hosted node; used only when R2 is not configured
  COSMOS_QUOTA_BYTES   stored bytes allowed per account (default 5 GiB)
"""

import asyncio
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response

import auth
import storage

router = APIRouter(prefix="/api/v1/cosmos")

AGE_HEADER = b"age-encryption.org/v1\n"
MAX_BLOB_BYTES = 17 * 1024 * 1024          # the client's 16 MiB part plus age's overhead
DEFAULT_QUOTA_BYTES = 5 * 1024 ** 3
_NAME = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_USER_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")

# user id -> bytes stored. Filled from one listing per process, then kept up to date, because a
# listing is a paid-class R2 request.
_used: dict[str, int] = {}


def _member(user: dict = Depends(auth.require_member)) -> str:
    """The signed-in account's id; guests are refused by require_member."""
    if not _USER_ID.match(str(user.get("sub", ""))):
        raise HTTPException(403, "This account cannot hold a backup.")
    return user["sub"]


def _local_root() -> Path | None:
    """The folder to use, or None when R2 holds the blobs."""
    if storage.configured():
        return None
    folder = os.getenv("COSMOS_LOCAL_DIR", "").strip()
    if not folder:
        raise HTTPException(503, "Backup storage is not configured on this server.")
    return Path(folder)


def _listing(user_id: str) -> list[dict]:
    """[{"name", "size"}] for one account."""
    root = _local_root()
    if root is None:
        key = f"cosmos/{user_id}/"
        return [{"name": item["key"][len(key):], "size": item["size"]} for item in storage.list_keys(key)]
    folder = root / user_id
    if not folder.is_dir():
        return []
    return [{"name": path.name, "size": path.stat().st_size} for path in folder.iterdir()]


def _store(user_id: str, name: str, data: bytes) -> None:
    """Create-only write. Raises HTTPException 409 if the name exists, 413 over quota."""
    quota = int(os.getenv("COSMOS_QUOTA_BYTES", str(DEFAULT_QUOTA_BYTES)))
    if user_id not in _used:
        _used[user_id] = sum(item["size"] for item in _listing(user_id))
    if _used[user_id] + len(data) > quota:
        raise HTTPException(413, f"Backup quota reached ({quota} bytes).")
    root = _local_root()
    try:
        if root is None:
            storage.put(f"cosmos/{user_id}/{name}", data, if_none_match="*")
        else:
            folder = root / user_id
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(folder / name, "xb") as handle:
                handle.write(data)
    except (storage.PreconditionFailed, FileExistsError):
        raise HTTPException(409, "A blob with that name exists; blobs are never overwritten.")
    _used[user_id] += len(data)


def _load(user_id: str, name: str) -> bytes | None:
    root = _local_root()
    if root is None:
        return storage.get(f"cosmos/{user_id}/{name}")
    path = root / user_id / name
    return path.read_bytes() if path.is_file() else None


async def _in_thread(call, *args):
    """storage.py is synchronous. A spent or missing R2 budget becomes a 503."""
    try:
        return await asyncio.to_thread(call, *args)
    except storage.Unavailable as error:
        raise HTTPException(503, str(error))


def _check_name(name: str) -> None:
    if not _NAME.match(name):
        raise HTTPException(400, "Bad blob name.")


@router.get("/blobs")
async def list_blobs(user_id: str = Depends(_member)):
    return {"blobs": await _in_thread(_listing, user_id)}


@router.put("/blobs/{name}")
async def put_blob(name: str, request: Request, user_id: str = Depends(_member)):
    """Store one sealed blob for a member: age data only, at most MAX_BLOB_BYTES, never overwritten."""
    _check_name(name)
    body = bytearray()
    async for chunk in request.stream():          # stop reading as soon as it is too big
        body += chunk
        if len(body) > MAX_BLOB_BYTES:
            raise HTTPException(413, "Blob too large.")
    if not body.startswith(AGE_HEADER):
        raise HTTPException(400, "Only age-encrypted data is accepted.")
    await _in_thread(_store, user_id, name, bytes(body))
    return {"ok": True}


@router.get("/blobs/{name}")
async def get_blob(name: str, user_id: str = Depends(_member)):
    _check_name(name)
    data = await _in_thread(_load, user_id, name)
    if data is None:
        raise HTTPException(404, "No such blob")
    return Response(data, media_type="application/octet-stream")
