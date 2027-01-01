"""Encrypted backup of ~/RaBbLE-Cosmos: `python -m orchestra.cosmos keygen | backup | restore`.

Everything is sealed on this machine with `age` (https://age-encryption.org, the distro package)
before it is written anywhere else. The target, a folder or a sCoRE server, receives only
ciphertext under random names.

Keys live in ~/.config/RaBbLE/cosmos:
  recipients.txt   two public keys; enough to back up, unattended, with no passphrase
  identity.age     the private key, itself encrypted with your passphrase
A second private key, the recovery key, is shown once by `keygen` and stored nowhere. Lose the
passphrase and the recovery key and the backup cannot be opened by anyone.

A backup is a set of sealed parts plus one sealed manifest naming them. Nothing is overwritten or
deleted at the target, so an earlier manifest still restores a file you have since removed.
"""

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

PART_BYTES = 16 * 1024 * 1024     # a big PDF goes up in pieces; the server caps one blob near this
TIMEOUT_S = 300                   # one part on a slow uplink
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def root() -> Path:
    return Path(os.getenv("RABBLE_COSMOS") or Path.home() / "RaBbLE-Cosmos")


def config() -> Path:
    return Path(os.getenv("RABBLE_COSMOS_CONFIG") or Path.home() / ".config" / "RaBbLE" / "cosmos")


# ── age ──────────────────────────────────────────────────────────────────────

def seal(data: bytes) -> bytes:
    """Encrypt to every public key in recipients.txt."""
    command = ["age", "-R", str(config() / "recipients.txt")]
    return subprocess.run(command, input=data, capture_output=True, check=True).stdout


def open_sealed(data: bytes, identity: bytes) -> bytes:
    """Decrypt with a private key held in memory: it reaches age through a pipe, never a file."""
    read_end, write_end = os.pipe()
    os.write(write_end, identity)          # a key is a few hundred bytes, well inside a pipe's buffer
    os.close(write_end)
    try:
        command = ["age", "-d", "-i", f"/dev/fd/{read_end}"]
        return subprocess.run(command, input=data, capture_output=True, check=True, pass_fds=(read_end,)).stdout
    finally:
        os.close(read_end)


def load_identity(path: Path) -> bytes:
    """The private key text. A passphrase-protected file is opened once; age asks on the terminal."""
    data = path.read_bytes()
    if not data.startswith((b"age-encryption.org/", b"-----BEGIN AGE")):
        return data
    return subprocess.run(["age", "-d", str(path)], stdout=subprocess.PIPE, check=True).stdout


def new_key() -> tuple[str, str]:
    """(secret key file text, public key) from age-keygen."""
    text = subprocess.run(["age-keygen"], capture_output=True, check=True, text=True).stdout
    public = next(line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("# public key:"))
    return text, public


def keygen() -> None:
    """Make the two key pairs. Needs a terminal: the passphrase and recovery key never go elsewhere."""
    folder = config()
    if (folder / "recipients.txt").exists():
        raise SystemExit(f"keys already exist in {folder}; a new set could not open the old backups")
    terminal = open("/dev/tty", "w", encoding="utf-8")       # fails with no terminal, on purpose
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret, public = new_key()
    terminal.write("Choose a passphrase for your backup key.\n")
    terminal.flush()
    subprocess.run(["age", "-p", "-o", str(folder / "identity.age")], input=secret.encode(), check=True)
    recovery, recovery_public = new_key()
    terminal.write("\nRECOVERY KEY. Write it down or print it, and keep it away from this laptop.\n"
                   "It is shown once and saved nowhere.\n\n" + recovery.splitlines()[-1] + "\n\n")
    terminal.close()
    (folder / "recipients.txt").write_text(f"{public}\n{recovery_public}\n", encoding="utf-8")


# ── targets ──────────────────────────────────────────────────────────────────

class FolderTarget:
    """A directory, for an external drive or another machine's share."""

    def __init__(self, path: str):
        self.path = Path(path).expanduser().resolve()
        self.label = str(self.path)

    def names(self) -> set[str]:
        return {p.name for p in self.path.iterdir()} if self.path.is_dir() else set()

    def put(self, name: str, data: bytes) -> None:
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = self.path / (name + ".tmp")
        part.write_bytes(data)
        part.rename(self.path / name)          # a half-written blob never carries its final name

    def get(self, name: str) -> bytes:
        return (self.path / name).read_bytes()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to whatever address it names."""

    def redirect_request(self, *args, **kwargs):
        return None


class ServerTarget:
    """A sCoRE server's /api/v1/cosmos routes, signed in with an API key."""

    def __init__(self, url: str, api_key: str):
        parts = urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in LOOPBACK:
            raise SystemExit(f"refusing {url}: an API key only travels over https")
        self.label = url.rstrip("/")
        self.key = api_key
        self.opener = urllib.request.build_opener(_NoRedirect())

    def _call(self, method: str, path: str, data: bytes | None = None) -> bytes:
        """One request to the server's blob API; ends the program with the status and reason on an HTTP error."""
        request = urllib.request.Request(self.label + "/api/v1/cosmos" + path, data, method=method,
                                         headers={"X-API-Key": self.key, "User-Agent": "rabble-cosmos",
                                                  "Content-Type": "application/octet-stream"})
        try:
            with self.opener.open(request, timeout=TIMEOUT_S) as reply:
                return reply.read()
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{method} {path}: {error.code} {error.read()[:200].decode(errors='replace')}")

    def names(self) -> set[str]:
        return {item["name"] for item in json.loads(self._call("GET", "/blobs"))["blobs"]}

    def put(self, name: str, data: bytes) -> None:
        self._call("PUT", "/blobs/" + name, data)

    def get(self, name: str) -> bytes:
        return self._call("GET", "/blobs/" + name)


# ── backup and restore ───────────────────────────────────────────────────────

def files(base: Path):
    """Every regular file under the cosmos, skipping symlinks and dot-files."""
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(base)
        if path.is_file() and not path.is_symlink() and not any(p.startswith(".") for p in relative.parts):
            yield relative.as_posix(), path


def file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def state_file(target) -> Path:
    """What this target already holds, so an unchanged file is not sent again. Stays on this machine."""
    return config() / f"state-{hashlib.sha256(target.label.encode()).hexdigest()[:16]}.json"


def backup(base: Path, target) -> int:
    """Send new and changed files, then a manifest. Returns the number of files sent."""
    saved = state_file(target)
    state = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else {"files": {}}
    held = target.names()
    current, sent = {}, 0
    # by content, so a file that was only moved or renamed (the notes sorter does both) is not sent again
    by_hash = {entry["sha256"]: entry for entry in state["files"].values()}
    for name, path in files(base):
        known = by_hash.get(file_hash(path))
        if known and set(known["parts"]) <= held:
            current[name] = known
            continue
        digest, parts, size = hashlib.sha256(), [], 0
        with path.open("rb") as handle:
            while chunk := handle.read(PART_BYTES):
                digest.update(chunk)                  # of the bytes actually sent, even if the file changes
                size += len(chunk)
                parts.append(secrets.token_hex(16))
                target.put(parts[-1], seal(chunk))
        current[name] = {"sha256": digest.hexdigest(), "size": size, "parts": parts}
        sent += 1
        print(f"  sealed {name}")
    has_manifest = any(n.startswith("manifest-") for n in held)
    if current != state["files"] or not has_manifest:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")      # names sort by time
        manifest = json.dumps({"version": 1, "files": current}).encode()
        target.put(f"manifest-{stamp}-{secrets.token_hex(4)}", seal(manifest))
        config().mkdir(mode=0o700, parents=True, exist_ok=True)
        saved.write_text(json.dumps({"target": target.label, "files": current}), encoding="utf-8")
    return sent


def restore(target, destination: Path, identity: bytes, manifest_name: str | None = None) -> int:
    """Rebuild a backup into an empty folder, checking every file's hash."""
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit(f"{destination} is not empty; restore into a new folder")
    manifests = sorted(n for n in target.names() if n.startswith("manifest-") and not n.endswith(".tmp"))
    if not manifests:
        raise SystemExit("no backup found at that target")
    manifest = json.loads(open_sealed(target.get(manifest_name or manifests[-1]), identity))
    for name, entry in manifest["files"].items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise SystemExit(f"refusing an unsafe path in the manifest: {name}")
        path = destination / relative
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with path.open("xb") as handle:
            for part in entry["parts"]:
                chunk = open_sealed(target.get(part), identity)
                digest.update(chunk)
                handle.write(chunk)
        if digest.hexdigest() != entry["sha256"]:
            raise SystemExit(f"{name} does not match its recorded hash")
    return len(manifest["files"])


def api_key() -> str:
    saved = config() / "api-key"
    key = os.getenv("RABBLE_API_KEY") or (saved.read_text(encoding="utf-8").strip() if saved.is_file() else "")
    if not key:
        raise SystemExit(f"set RABBLE_API_KEY, or put your sCoRE key in {saved}")
    return key


def main(argv: list[str] | None = None) -> int:
    """The command line: keygen, backup or restore, to a folder or a sCoRE server. Returns the exit status."""
    parser = argparse.ArgumentParser(prog="orchestra.cosmos", description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["keygen", "backup", "restore"])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--folder", help="a directory to hold the sealed backup")
    where.add_argument("--server", help="a sCoRE server, e.g. https://score.joinrabble.world")
    parser.add_argument("--into", help="restore: an empty folder to rebuild into")
    parser.add_argument("--identity", help="restore: a private key file (default identity.age)")
    parser.add_argument("--manifest", help="restore: an earlier manifest name instead of the latest")
    args = parser.parse_args(argv)
    if args.command == "keygen":
        keygen()
        return 0
    if not (args.folder or args.server):
        parser.error("give --folder or --server")
    target = FolderTarget(args.folder) if args.folder else ServerTarget(args.server, api_key())
    if args.command == "backup":
        if not (config() / "recipients.txt").is_file():
            raise SystemExit("run `keygen` first")
        if not root().is_dir():
            raise SystemExit(f"nothing to back up: {root()} does not exist")
        print(f"sent {backup(root(), target)} new or changed files to {target.label}")
    else:
        if not args.into:
            parser.error("restore needs --into")
        identity = load_identity(Path(args.identity) if args.identity else config() / "identity.age")
        print(f"restored {restore(target, Path(args.into).expanduser(), identity, args.manifest)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
