"""Sealed backup blobs for a member's cosmos: /api/v1/cosmos/blobs.

The client (orchestra/cosmos.py) encrypts with `age` to the member's own public keys before
uploading, so this server holds ciphertext it has no key for. Names are random, so it learns no file
name either. It does see the account, how many blobs there are, their sizes and when they arrived.

A plain upload only creates. Replacing (PUT ?replace=true) and deleting need a signed-in session, never
an API key or a device key, and keep the copy they displace (GET ?previous=true), so that a stolen key
cannot destroy a backup and one bad update can be taken back. One earlier copy is kept; it does not count
against the allowance. Anything that does not start with the age header is refused, so a client bug cannot
store plaintext by accident.

Storage is R2 under cosmos/<user id>/ (storage.py, counted against the monthly request budget), or
the folder COSMOS_LOCAL_DIR on a self-hosted node. With neither, the routes answer 503: a hosted
disk is wiped on every deploy and must never be reported as a backup.

Env:
  COSMOS_LOCAL_DIR     folder for a self-hosted node; used only when R2 is not configured
  COSMOS_QUOTA_BYTES   stored bytes allowed for a free account (default 25 MiB)
  COSMOS_QUOTA_PRO_BYTES  the same for a "pro" account (default 250 MiB)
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
DEFAULT_QUOTA_BYTES = 25 * 1024 ** 2      # a free member: 100 of them fit in a quarter of R2's free 10 GB
ADMIN_QUOTA_BYTES = 5 * 1024 ** 3         # the owner's own backups
PRO_QUOTA_BYTES = 250 * 1024 ** 2          # Mark's first allowance for a paid member, to be tried and raised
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


def _writer(user: dict = Depends(auth.require_member), creds=Depends(auth._bearer)) -> str:
    """The account's id, for the calls that change what is already stored: a signed-in session only."""
    if creds is None or user.get("device_id"):
        raise HTTPException(403, "Sign in to change or delete a stored file: a key can only add.")
    return _member(user)


def quota_for(tier: str) -> int:
    """Bytes an account of this tier may store."""
    if tier == "pro":
        return int(os.getenv("COSMOS_QUOTA_PRO_BYTES", str(PRO_QUOTA_BYTES)))
    if tier == "admin":
        return ADMIN_QUOTA_BYTES
    return int(os.getenv("COSMOS_QUOTA_BYTES", str(DEFAULT_QUOTA_BYTES)))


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


def _used_bytes(user_id: str) -> int:
    """What the account has stored, earlier copies not counted."""
    if user_id not in _used:
        _used[user_id] = sum(item["size"] for item in _listing(user_id))
    return _used[user_id]


def _check_quota(total: int, tier: str) -> None:
    """Raises 413 when `total` stored bytes would be more than the tier allows."""
    quota = quota_for(tier)
    if total > quota:
        raise HTTPException(413, f"Backup quota reached ({quota} bytes).")


def _write(user_id: str, name: str, data: bytes, *, create_only: bool) -> None:
    """Puts the bytes in place. With create_only, an existing name is a 409."""
    root = _local_root()
    try:
        if root is None:
            storage.put(f"cosmos/{user_id}/{name}", data, if_none_match="*" if create_only else None)
        else:
            folder = root / user_id
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(folder / name, "xb" if create_only else "wb") as handle:
                handle.write(data)
    except (storage.PreconditionFailed, FileExistsError):
        raise HTTPException(409, "A blob with that name exists. To change it, sign in and replace it.")


def _keep_previous(user_id: str, name: str, data: bytes) -> None:
    """Keeps the copy that is about to be displaced, in a place the listing does not see."""
    root = _local_root()
    if root is None:
        storage.put(f"cosmos-previous/{user_id}/{name}", data)
    else:
        folder = root / "previous" / user_id      # "previous" is too short to be a user id
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder / name).write_bytes(data)


def _store(user_id: str, name: str, data: bytes, tier: str) -> None:
    """A new blob. Raises HTTPException 409 if the name exists, 413 over quota."""
    used = _used_bytes(user_id)
    _check_quota(used + len(data), tier)
    _write(user_id, name, data, create_only=True)
    _used[user_id] = used + len(data)


def _replace(user_id: str, name: str, data: bytes, tier: str) -> None:
    """New bytes under a name that exists; the old ones are kept as the previous copy."""
    old = _load(user_id, name)
    if old is None:
        raise HTTPException(404, "No such blob")
    total = _used_bytes(user_id) - len(old) + len(data)
    if len(data) > len(old):              # an account over its allowance may still make a file smaller
        _check_quota(total, tier)
    _keep_previous(user_id, name, old)
    _write(user_id, name, data, create_only=False)
    _used[user_id] = total


def _remove(user_id: str, name: str) -> None:
    """Takes a blob out of the account's files; it stays as the previous copy."""
    old = _load(user_id, name)
    if old is None:
        raise HTTPException(404, "No such blob")
    used = _used_bytes(user_id)
    _keep_previous(user_id, name, old)
    root = _local_root()
    if root is None:
        storage.delete(f"cosmos/{user_id}/{name}")
    else:
        (root / user_id / name).unlink()
    _used[user_id] = used - len(old)


def _load_previous(user_id: str, name: str) -> bytes | None:
    root = _local_root()
    if root is None:
        return storage.get(f"cosmos-previous/{user_id}/{name}")
    path = root / "previous" / user_id / name
    return path.read_bytes() if path.is_file() else None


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
async def put_blob(name: str, request: Request, replace: bool = False, user: dict = Depends(auth.require_member),
                   creds=Depends(auth._bearer)):
    """Store one sealed blob for a member: age data only, at most MAX_BLOB_BYTES. An existing name is only
    changed with ?replace=true from a signed-in session."""
    user_id = _writer(user, creds) if replace else _member(user)
    _check_name(name)
    body = bytearray()
    async for chunk in request.stream():          # stop reading as soon as it is too big
        body += chunk
        if len(body) > MAX_BLOB_BYTES:
            raise HTTPException(413, "Blob too large.")
    if not body.startswith(AGE_HEADER):
        raise HTTPException(400, "Only age-encrypted data is accepted.")
    await _in_thread(_replace if replace else _store, user_id, name, bytes(body), user.get("tier", "free"))
    return {"ok": True}


@router.delete("/blobs/{name}")
async def delete_blob(name: str, user_id: str = Depends(_writer)):
    _check_name(name)
    await _in_thread(_remove, user_id, name)
    return {"ok": True}


@router.get("/blobs/{name}")
async def get_blob(name: str, previous: bool = False, user_id: str = Depends(_member)):
    _check_name(name)
    data = await _in_thread(_load_previous if previous else _load, user_id, name)
    if data is None:
        raise HTTPException(404, "No such blob")
    return Response(data, media_type="application/octet-stream")
