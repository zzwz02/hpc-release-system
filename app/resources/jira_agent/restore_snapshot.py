"""One-shot native-host snapshot restore; stdin/stdout JSON, stdlib only.

The website sends this program through the existing PTY, not a resident service.
Cache publications are locked and atomic; workspaces always get separate inodes.
"""

import base64
import fcntl
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path, PurePosixPath


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def checked_path(root, name):
    pure = PurePosixPath(name)
    if (
        not name
        or pure.is_absolute()
        or ".." in pure.parts
        or str(pure) != name
        or "\\" in name
        or "\0" in name
    ):
        raise ValueError("invalid snapshot path")
    path = root
    for part in pure.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("snapshot path contains a symlink")
    return path


def verified_files(root, manifest):
    if not root.is_dir() or root.is_symlink():
        return None
    try:
        if {str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir()} != set(manifest):
            return None
        contents = {}
        for name, spec in manifest.items():
            path = checked_path(root, name)
            data = path.read_bytes()
            if (
                hashlib.sha256(data).hexdigest() != spec["sha256"]
                or (path.stat().st_mode & 0o777) != spec["mode"]
            ):
                return None
            contents[name] = data
        return contents
    except (OSError, ValueError):
        return None


def restore(payload):
    manifest = payload["manifest"]
    key = digest(manifest)
    if payload["key"] != key:
        raise ValueError("snapshot manifest digest mismatch")
    workspace = Path(payload["workspace"])
    cache_root = Path(payload["cache_root"])
    if not workspace.is_absolute() or not cache_root.is_absolute():
        raise ValueError("snapshot roots must be absolute")
    if workspace.is_symlink() or cache_root.is_symlink():
        raise ValueError("snapshot roots must not be symlinks")
    for name, spec in manifest.items():
        checked_path(workspace, name)
        if spec["mode"] not in (0o644, 0o744):
            raise ValueError("invalid snapshot mode")
    cache_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = checked_path(cache_root, key)
    lock_path = checked_path(cache_root, key + ".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        contents = verified_files(cache, manifest)
        hit = contents is not None
        if not hit:
            if "archive" not in payload:
                return {"ready": False, "cache_key": key}
            files = json.loads(gzip.decompress(base64.b64decode(payload["archive"], validate=True)))
            if set(files) != set(manifest):
                raise ValueError("snapshot file list mismatch")
            contents = {name: text.encode() for name, text in files.items()}
            if any(
                hashlib.sha256(data).hexdigest() != manifest[name]["sha256"]
                for name, data in contents.items()
            ):
                raise ValueError("snapshot content digest mismatch")
            stage = Path(tempfile.mkdtemp(prefix=key + ".", dir=cache_root))
            try:
                for name, data in contents.items():
                    path = checked_path(stage, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    path.chmod(manifest[name]["mode"])
                if cache.exists():
                    shutil.rmtree(cache)
                os.replace(stage, cache)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
        # Retain unrelated task files and never link mutable workspaces to cache.
        workspace.mkdir(parents=True, exist_ok=True)
        for folder in (".git", "attachments", "uploads", "work", "artifacts"):
            checked_path(workspace, folder).mkdir(exist_ok=True)
        for name, data in contents.items():
            path = checked_path(workspace, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".snapshot-", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                os.chmod(temporary, manifest[name]["mode"])
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return {"ready": True, "cache_hit": hit, "cache_key": key, "files": len(contents)}


if __name__ == "__main__":
    import sys

    try:
        print(json.dumps(restore(json.load(sys.stdin))))
    except Exception as exc:
        # No file contents, credentials or absolute paths in errors.
        print(json.dumps({"error": type(exc).__name__}), file=sys.stderr)
        sys.exit(1)
