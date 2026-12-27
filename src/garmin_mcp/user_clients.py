"""Per-user Garmin clients and request-time routing for multi-user HTTP.

Each authenticated MCP request carries the username in ``AccessToken.subject``.
``RoutingGarminProxy`` is installed as the module-level ``garmin_client`` and
resolves the target for each attribute access:

* a real user subject -> lazily created per-user client from
  :class:`UserClientManager` (cached and wrapped in ``_GarminProxy``);
* no token (stdio) or the synthetic ``default`` subject (legacy
  ``GARMIN_MCP_HTTP_TOKEN``) -> the legacy single-user client.

The Garmin client is synchronous and not guaranteed to be thread-safe; each
user gets its own lock so concurrent first requests create exactly one client
while different users remain independent.
"""

from __future__ import annotations

import inspect
import os
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable

import garminconnect
from garminconnect import Garmin

from garmin_mcp import _GarminProxy, token_utils, users

_ORIGINAL_GARMIN = Garmin
_ORIGINAL_PROXY = _GarminProxy

try:
    from mcp.server.auth.middleware.auth_context import get_access_token
except ImportError:  # pragma: no cover - mcp is a required dependency

    def get_access_token():  # type: ignore[no-redef]
        return None


def get_current_subject() -> str | None:
    """Return the authenticated subject for the current request, if any.

    Multi-user HTTP requests carry the username in ``AccessToken.subject``.
    Legacy single-user HTTP uses ``"default"`` and stdio has no access token;
    callers treat both as the legacy/default account. Missing auth context or
    an import problem degrades gracefully to ``None``.
    """
    try:
        token = get_access_token()
    except Exception:
        return None
    if token is None:
        return None
    subject = getattr(token, "subject", None)
    if not isinstance(subject, str) or not subject:
        return None
    return subject


def _current_garmin_class() -> Any:
    # Honour monkeypatches of either garmin_mcp.user_clients.Garmin or
    # garminconnect.Garmin.
    if Garmin is not _ORIGINAL_GARMIN:
        return Garmin
    return garminconnect.Garmin


def _current_proxy_class() -> Any:
    # Honour monkeypatches of either garmin_mcp.user_clients._GarminProxy or
    # garmin_mcp._GarminProxy.
    if _GarminProxy is not _ORIGINAL_PROXY:
        return _GarminProxy
    package = sys.modules.get("garmin_mcp")
    return getattr(package, "_GarminProxy", _GarminProxy)


def _default_client_factory(username: str, is_cn: bool) -> Any:
    return _current_garmin_class()(is_cn=is_cn)


def _call_client_factory(
    factory: Callable[..., Any], username: str, is_cn: bool
) -> Any:
    """Call an injected client factory with the signature it accepts.

    Supports ``factory(username, is_cn)``, ``factory(is_cn=...)`` and
    ``factory(is_cn)`` so tests can inject simple lambdas or fake classes.
    """
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(username, is_cn)

    parameters = list(signature.parameters.values())
    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters)
    positional = [
        p
        for p in parameters
        if p.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    names = {p.name for p in parameters}
    if not has_varargs and len(positional) < 2:
        positional_only = any(
            p.kind is inspect.Parameter.POSITIONAL_ONLY for p in positional
        )
        if "is_cn" in names and not positional_only:
            return factory(is_cn=is_cn)
        if len(positional) >= 1:
            return factory(is_cn)
        return factory()
    return factory(username, is_cn)


def _call_proxy_factory(
    factory: Callable[..., Any] | None,
    client: Any,
    username: str,
    lock: Any = None,
) -> Any:
    """Wrap a raw client, optionally using an injected proxy factory."""
    if factory is None:
        return _current_proxy_class()(client, username=username, lock=lock)
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(client, username)

    parameters = list(signature.parameters.values())
    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters)
    positional = [
        p
        for p in parameters
        if p.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if has_varargs or len(positional) >= 2:
        return factory(client, username)
    return factory(client)


@dataclass
class _ClientEntry:
    proxy: Any
    identity: tuple[Any, ...]


class UserClientManager:
    """Lazily creates and caches one Garmin client per configured user.

    ``store`` is hot-reloaded on every lookup. The cache is pruned when the
    store generation changes: a removed user (or a re-created user whose token
    directory/record changed) is dropped, while a key rotation keeps the same
    cached client because it is still the same Garmin account.
    """

    def __init__(
        self,
        store: users.UserStore | None = None,
        *,
        client_factory: Callable[..., Any] | None = None,
        proxy_factory: Callable[..., Any] | None = None,
    ):
        self._store = store if store is not None else users.UserStore()
        self._client_factory = client_factory or _default_client_factory
        self._proxy_factory = proxy_factory
        self._lock = threading.RLock()
        self._locks: dict[str, threading.Lock] = {}
        self._clients: dict[str, _ClientEntry] = {}
        self._generation = self._store.generation()

    @property
    def store(self) -> users.UserStore:
        """The hot-reloading user store backing this manager."""
        return self._store

    def _identity(self, username: str, record: dict) -> tuple[Any, ...]:
        token_dir = users.user_token_path(username)
        try:
            inode = os.stat(token_dir).st_ino
        except OSError:
            inode = None
        return (
            token_dir,
            inode,
            record.get("created_at"),
            bool(record.get("is_cn")),
        )

    def _prune_locked(self) -> None:
        snapshot = self._store.snapshot()
        for name in list(self._clients):
            record = snapshot.get(name)
            if record is None:
                del self._clients[name]
                continue
            if self._identity(name, record) != self._clients[name].identity:
                del self._clients[name]

    def _refresh(self) -> None:
        self._store.reload_if_changed()
        with self._lock:
            generation = self._store.generation()
            if generation != self._generation:
                self._prune_locked()
                self._generation = generation

    def _lock_for(self, username: str) -> threading.Lock:
        with self._lock:
            lock = self._locks.get(username)
            if lock is None:
                lock = threading.Lock()
                self._locks[username] = lock
            return lock

    def invalidate(self, username: str | None = None) -> None:
        """Drop one cached client, or all of them when ``username`` is None."""
        with self._lock:
            if username is None:
                self._clients.clear()
            else:
                self._clients.pop(username, None)

    def get_client(self, username: str) -> Any:
        """Return the cached proxy for ``username``, creating it on first use.

        Raises ``ValueError`` for an unknown user and ``RuntimeError`` when the
        user's saved tokens are missing or fail to load. Failed logins are not
        cached, so a later request retries after ``garmin-mcp auth <username>``.
        """
        self._refresh()
        with self._lock_for(username):
            # Another concurrent request for this user may have populated the
            # cache while this one waited on the per-user lock.
            self._refresh()
            with self._lock:
                entry = self._clients.get(username)
                if entry is not None:
                    return entry.proxy
                record = self._store.get(username)
            if record is None:
                raise ValueError(
                    f"Unknown user: {username} "
                    "(not found in users.json; check GARMIN_MCP_DATA_DIR)"
                )

            identity = self._identity(username, record)
            proxy = self._create_client(
                username, bool(record["is_cn"]), self._lock_for(username)
            )
            with self._lock:
                current = self._store.get(username)
                if (
                    current is not None
                    and self._identity(username, current) == identity
                ):
                    self._clients[username] = _ClientEntry(proxy, identity)
            return proxy

    def _create_client(self, username: str, is_cn: bool, lock: Any) -> Any:
        tokenstore = users.user_token_path(username)
        try:
            client = _call_client_factory(self._client_factory, username, is_cn)
            client.login(tokenstore=tokenstore)
        except Exception as exc:
            detail = str(exc).strip().rstrip(".") or exc.__class__.__name__
            if os.path.isfile(os.path.join(tokenstore, token_utils.TOKEN_FILE_NAME)):
                problem = f"tokens in '{tokenstore}' could not be loaded"
            else:
                problem = f"no {token_utils.TOKEN_FILE_NAME} in '{tokenstore}'"
            raise RuntimeError(
                f"Garmin login failed for user '{username}': {problem}: {detail}. "
                f"Run 'garmin-mcp auth {username}' to authenticate."
            ) from exc
        return _call_proxy_factory(self._proxy_factory, client, username, lock=lock)


class RoutingGarminProxy:
    """Module-level ``garmin_client`` that routes by authenticated subject.

    ``default_client`` serves stdio and legacy single-user HTTP (including the
    synthetic ``"default"`` subject). Real usernames go through ``manager``.
    The resolved target is a ``_GarminProxy`` so timeout and error-translation
    behavior is identical in both modes, including ``.client`` access.
    """

    def __init__(
        self, default_client: Any = None, manager: UserClientManager | None = None
    ):
        # Allow RoutingGarminProxy(manager) as a convenience.
        if isinstance(default_client, UserClientManager) and manager is None:
            manager = default_client
            default_client = None
        proxy_cls = _current_proxy_class()
        self._default_client = default_client
        self._default_proxy = (
            proxy_cls(default_client)
            if default_client is not None and not isinstance(default_client, proxy_cls)
            else default_client
        )
        self._manager = manager

    @property
    def default_proxy(self) -> Any:
        """The proxy used for legacy/default requests."""
        return self._default_proxy

    @property
    def manager(self) -> UserClientManager | None:
        """The per-user client manager, if multi-user routing is enabled."""
        return self._manager

    def _resolve(self) -> Any:
        subject = get_current_subject()
        if subject is not None and subject != "default":
            if self._manager is None:
                raise RuntimeError(
                    f"No Garmin client manager configured for authenticated user '{subject}'."
                )
            return self._manager.get_client(subject)
        if self._default_proxy is None:
            raise RuntimeError("No default Garmin client is configured.")
        return self._default_proxy

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return getattr(self._resolve(), name)
