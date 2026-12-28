"""Durable multi-user login-password and credential store.

Each user gets a random OAuth login password (stored only as a SHA-256 hex
digest in ``users.json``) and a private token directory ``users/<name>`` where
garminconnect keeps that user's Garmin OAuth tokens. ``users.json`` is written
atomically and both the data directory and the files inside it are owner-only.
"""

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from datetime import datetime, timezone

from garmin_mcp.token_utils import TOKEN_FILE_NAME, resolve_token_path

DEFAULT_DATA_DIR = "~/.garmin-mcp"

USERNAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")

STORE_VERSION = 2


def get_data_dir() -> str:
    """Return the resolved base data directory ($GARMIN_MCP_DATA_DIR or default)."""
    raw = os.getenv("GARMIN_MCP_DATA_DIR") or DEFAULT_DATA_DIR
    return resolve_token_path(raw)


def get_users_file() -> str:
    """Return the path to the users registry file."""
    return os.path.join(get_data_dir(), "users.json")


def validate_username(name: str) -> str:
    """Validate a username and return it unchanged.

    The pattern allows only lowercase letters, digits, ``_`` and ``-`` with an
    alphanumeric first character, so a username can never escape the users
    directory or collide with path syntax.
    """
    if not isinstance(name, str) or not USERNAME_PATTERN.fullmatch(name):
        raise ValueError(
            f"Invalid username {name!r}: must match "
            f"^{USERNAME_PATTERN.pattern}$ (1-64 chars, lowercase letters, "
            "digits, '_' or '-', starting with a letter or digit)"
        )
    return name


def hash_password(password: str) -> str:
    """Return the SHA-256 hex digest of an OAuth login password."""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _validate_users(users: object) -> dict[str, dict]:
    """Validate the username -> record mapping and return a normalized copy."""
    if not isinstance(users, dict):
        raise ValueError("'users' must be a JSON object mapping username to record")

    normalized: dict[str, dict] = {}
    seen_hashes: dict[str, str] = {}
    for name, record in users.items():
        validate_username(name)
        if not isinstance(record, dict):
            raise ValueError(f"Record for user {name!r} must be a JSON object")

        expected = {"password_sha256", "is_cn", "created_at"}
        missing = expected - record.keys()
        if missing:
            raise ValueError(
                f"Record for user {name!r} is missing field(s): "
                + ", ".join(sorted(missing))
            )
        extra = record.keys() - expected
        if extra:
            raise ValueError(
                f"Record for user {name!r} has unexpected field(s): "
                + ", ".join(sorted(extra))
            )

        password_sha256 = record["password_sha256"]
        if not isinstance(password_sha256, str) or not _SHA256_PATTERN.fullmatch(password_sha256):
            raise ValueError(
                f"Record for user {name!r} has invalid 'password_sha256': "
                "expected 64 lowercase hex characters"
            )

        is_cn = record["is_cn"]
        if type(is_cn) is not bool:
            raise ValueError(
                f"Record for user {name!r} has invalid 'is_cn': expected bool"
            )

        created_at = record["created_at"]
        if not isinstance(created_at, str) or not created_at.strip():
            raise ValueError(
                f"Record for user {name!r} has invalid 'created_at': "
                "expected a non-empty string"
            )

        if password_sha256 in seen_hashes:
            raise ValueError(
                f"Duplicate password hash shared by users "
                f"{seen_hashes[password_sha256]!r} and {name!r}"
            )
        seen_hashes[password_sha256] = name
        normalized[name] = {
            "password_sha256": password_sha256,
            "is_cn": is_cn,
            "created_at": created_at,
        }
    return normalized


def _parse_store(data: object) -> dict[str, dict]:
    """Validate the top-level users.json document and return its users mapping."""
    if not isinstance(data, dict):
        raise ValueError("users file must contain a JSON object")

    expected = {"version", "users"}
    missing = expected - data.keys()
    if missing:
        raise ValueError("missing top-level field(s): " + ", ".join(sorted(missing)))
    extra = data.keys() - expected
    if extra:
        raise ValueError("unexpected top-level field(s): " + ", ".join(sorted(extra)))

    version = data["version"]
    if type(version) is not int or version != STORE_VERSION:
        raise ValueError(f"unsupported version {version!r}: expected {STORE_VERSION}")

    return _validate_users(data["users"])


def _load_users_from_path(path: str) -> dict[str, dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"Cannot read users file '{path}': {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in users file '{path}': {exc}") from exc

    try:
        return _parse_store(data)
    except ValueError as exc:
        raise ValueError(f"Invalid users file '{path}': {exc}") from exc


def _ensure_private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _save_users_to_path(path: str, users: dict[str, dict]) -> None:
    normalized = _validate_users(users)
    data_dir = os.path.dirname(path) or "."
    _ensure_private_dir(data_dir)

    payload = (
        json.dumps(
            {"version": STORE_VERSION, "users": normalized},
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    fd, tmp_path = tempfile.mkstemp(prefix=".users.", suffix=".tmp", dir=data_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    # Best-effort directory sync so the rename survives a crash.
    try:
        dir_fd = os.open(data_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def load_users() -> dict[str, dict]:
    """Load and validate users.json; a missing file yields ``{}``."""
    return _load_users_from_path(get_users_file())


def save_users(users: dict[str, dict]) -> None:
    """Validate users and write users.json atomically with owner-only modes."""
    _save_users_to_path(get_users_file(), users)


def list_users() -> list[str]:
    """Return registered usernames sorted alphabetically."""
    return sorted(load_users())


def get_user(name: str) -> dict | None:
    """Return a copy of the record for ``name``, or None when unknown."""
    record = load_users().get(name)
    return copy.deepcopy(record) if record is not None else None


def user_token_path(name: str) -> str:
    """Return the per-user token directory (validating the username first)."""
    validate_username(name)
    return os.path.join(get_data_dir(), "users", name)


def add_user(name: str, is_cn: bool = False) -> str:
    """Create a user, its token directory, and return the plaintext password once."""
    validate_username(name)
    users_path = get_users_file()
    users = _load_users_from_path(users_path)
    if name in users:
        raise ValueError(f"User {name!r} already exists")

    password = secrets.token_urlsafe(32)
    users[name] = {
        "password_sha256": hash_password(password),
        "is_cn": bool(is_cn),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    token_dir = user_token_path(name)
    _ensure_private_dir(os.path.dirname(token_dir))
    _ensure_private_dir(token_dir)
    _save_users_to_path(users_path, users)
    return password


def rotate_password(name: str) -> str:
    """Replace a user's OAuth login password, returning it once."""
    users_path = get_users_file()
    users = _load_users_from_path(users_path)
    if name not in users:
        raise KeyError(f"Unknown user: {name}")

    password = secrets.token_urlsafe(32)
    users[name]["password_sha256"] = hash_password(password)
    _save_users_to_path(users_path, users)
    return password


def remove_user(name: str) -> None:
    """Delete a user record and their token directory."""
    users_path = get_users_file()
    users = _load_users_from_path(users_path)
    if name not in users:
        raise KeyError(f"Unknown user: {name}")

    del users[name]
    _save_users_to_path(users_path, users)
    token_dir = user_token_path(name)
    if os.path.exists(token_dir):
        shutil.rmtree(token_dir)


def find_user_by_password(password: str) -> str | None:
    """Return the username whose stored password hash matches, else None."""
    if not password:
        return None
    digest = hash_password(password)
    for name, record in load_users().items():
        if hmac.compare_digest(record["password_sha256"], digest):
            return name
    return None


def user_is_cn(name: str) -> bool:
    """Return whether a user's Garmin account is on the China region."""
    users = load_users()
    if name not in users:
        raise KeyError(f"Unknown user: {name}")
    return bool(users[name]["is_cn"])


def user_has_tokens(name: str) -> bool:
    """Return True when the user's garminconnect token file exists."""
    return os.path.isfile(os.path.join(user_token_path(name), TOKEN_FILE_NAME))


def _stat_signature(path: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_ino, st.st_size)


class UserStore:
    """Thread-safe, hot-reloading view of users.json for a long-running server.

    The file signature (mtime_ns, inode, size) is checked by
    :meth:`reload_if_changed`; atomic writes replace the inode, and deletion
    reloads as an empty store. Every successful reload increments the
    generation so callers can invalidate per-user caches.
    """

    def __init__(self, path: str | None = None):
        self._path = path if path is not None else get_users_file()
        self._lock = threading.RLock()
        self._generation = 0
        self._signature = _stat_signature(self._path)
        self._users = _load_users_from_path(self._path) if self._signature else {}

    @property
    def path(self) -> str:
        """Path of the users file watched by this store."""
        return self._path

    def reload_if_changed(self) -> bool:
        """Reload when users.json's stat signature changed; True if reloaded."""
        with self._lock:
            signature = _stat_signature(self._path)
            if signature == self._signature:
                return False
            users = _load_users_from_path(self._path) if signature else {}
            self._users = users
            self._signature = signature
            self._generation += 1
            return True

    def generation(self) -> int:
        """Return a counter that increments on every successful reload."""
        with self._lock:
            return self._generation

    def snapshot(self) -> dict[str, dict]:
        """Return a deep copy of the current username -> record mapping."""
        with self._lock:
            return copy.deepcopy(self._users)

    def get(self, name: str) -> dict | None:
        """Return a copy of the cached record for ``name``, or None."""
        with self._lock:
            record = self._users.get(name)
            return copy.deepcopy(record) if record is not None else None

    def find_by_password(self, password: str) -> str | None:
        """Return the cached username matching ``password``, or None."""
        if not password:
            return None
        digest = hash_password(password)
        with self._lock:
            for name, record in self._users.items():
                if hmac.compare_digest(record["password_sha256"], digest):
                    return name
            return None
