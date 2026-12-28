"""Built-in OAuth 2.1 authorization server for HTTP MCP transports.

The ``mcp`` SDK provides the OAuth protocol endpoints (authorization-server
metadata, dynamic client registration, ``/authorize``, ``/token`` and
``/revoke``) when an :class:`~mcp.server.auth.provider.OAuthAuthorizationServerProvider`
is passed to ``MCPServer``.  This module implements that provider:

* registered clients and issued tokens are persisted in
  ``<GARMIN_MCP_DATA_DIR>/oauth.json`` (mode ``0600``); access and refresh
  tokens are stored only as SHA-256 hashes;
* ``/authorize`` redirects to ``/oauth/login``, a small browser login page
  where the user enters their MCP username and login password (the one-time
  secret printed by ``garmin-mcp user add``);
* access tokens carry the username in ``AccessToken.subject`` so the existing
  per-user Garmin client routing keeps working.

"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.auth_utils import resource_url_from_server_url
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from garmin_mcp import users

STATE_VERSION = 1
STATE_FILE_NAME = "oauth.json"

# Authorization codes and the intermediate login page are short-lived; access
# tokens are refreshed with the longer-lived (rotating) refresh token.
AUTHORIZATION_CODE_TTL = 300
PENDING_LOGIN_TTL = 600
ACCESS_TOKEN_TTL = 3600
REFRESH_TOKEN_TTL = 30 * 24 * 3600
SCOPE = "mcp"

LOGIN_PATH = "/oauth/login"


def get_state_file() -> str:
    """Return the path to the persisted OAuth client/token store."""
    return os.path.join(users.get_data_dir(), STATE_FILE_NAME)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_url(url: str) -> str:
    return url.rstrip("/")


def _ensure_private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _save_state_file(path: str, state: dict[str, Any]) -> None:
    data_dir = os.path.dirname(path) or "."
    _ensure_private_dir(data_dir)
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=".oauth.", suffix=".tmp", dir=data_dir)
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
    try:
        dir_fd = os.open(data_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _load_state_file(path: str) -> dict[str, Any]:
    empty = {
        "version": STATE_VERSION,
        "clients": {},
        "authorization_codes": {},
        "access_tokens": {},
        "refresh_tokens": {},
    }
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return empty
    except OSError as exc:
        raise ValueError(f"Cannot read OAuth state file '{path}': {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in OAuth state file '{path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Invalid OAuth state file '{path}': expected a JSON object")
    expected = set(empty)
    if set(data) != expected:
        missing = expected - set(data)
        extra = set(data) - expected
        parts = []
        if missing:
            parts.append("missing " + ", ".join(sorted(missing)))
        if extra:
            parts.append("unexpected " + ", ".join(sorted(extra)))
        raise ValueError(f"Invalid OAuth state file '{path}': " + "; ".join(parts))
    if type(data["version"]) is not int or data["version"] != STATE_VERSION:
        raise ValueError(
            f"Unsupported OAuth state version {data['version']!r} in '{path}': "
            f"expected {STATE_VERSION}"
        )
    for key in expected - {"version"}:
        if not isinstance(data[key], dict):
            raise ValueError(
                f"Invalid OAuth state file '{path}': '{key}' must be an object"
            )
    for client_id, record in data["clients"].items():
        try:
            OAuthClientInformationFull.model_validate(record)
        except Exception as exc:
            raise ValueError(
                f"Invalid OAuth client {client_id!r} in '{path}': {exc}"
            ) from exc
    return data


class LoginError(Exception):
    """Wrong username or login password on the OAuth login page."""


class PendingAuthorizationExpired(Exception):
    """The authorization request behind the login page is unknown or expired."""


@dataclass(frozen=True)
class PendingLogin:
    """Information shown on the login page for a pending authorization."""

    request_id: str
    client_name: str | None


class GarminOAuthProvider:
    """Persistent OAuth authorization server provider backed by ``users.json``.

    Implements the ``mcp`` SDK's ``OAuthAuthorizationServerProvider`` protocol.
    The active-user check in :meth:`load_access_token` hot-reloads
    ``users.json`` so removing a user immediately invalidates their tokens.
    """

    def __init__(
        self,
        store: users.UserStore,
        *,
        issuer_url: str,
        resource_url: str,
        state_path: str | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self._store = store
        self._issuer_url = _normalize_url(issuer_url)
        self._resource_url = _normalize_url(resource_url_from_server_url(resource_url))
        self._state_path = state_path if state_path is not None else get_state_file()
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        state = _load_state_file(self._state_path)
        self._clients: dict[str, dict[str, Any]] = state["clients"]
        self._codes: dict[str, dict[str, Any]] = state["authorization_codes"]
        self._access: dict[str, dict[str, Any]] = state["access_tokens"]
        self._refresh: dict[str, dict[str, Any]] = state["refresh_tokens"]

    @property
    def store(self) -> users.UserStore:
        """The hot-reloading user store backing this provider."""
        return self._store

    @property
    def issuer_url(self) -> str:
        return self._issuer_url

    @property
    def resource_url(self) -> str:
        return self._resource_url

    @property
    def state_path(self) -> str:
        return self._state_path

    # --- persistence ---------------------------------------------------------

    def _save_locked(self) -> None:
        _save_state_file(
            self._state_path,
            {
                "version": STATE_VERSION,
                "clients": self._clients,
                "authorization_codes": self._codes,
                "access_tokens": self._access,
                "refresh_tokens": self._refresh,
            },
        )

    def _prune_pending_locked(self) -> None:
        now = self._clock()
        expired = [
            rid
            for rid, pending in self._pending.items()
            if pending["expires_at"] <= now
        ]
        for rid in expired:
            self._pending.pop(rid, None)

    def _prune_locked(self) -> None:
        now = self._clock()
        self._prune_pending_locked()
        for bucket in (self._codes, self._access, self._refresh):
            expired = [
                key
                for key, record in bucket.items()
                if record.get("expires_at") is not None and record["expires_at"] <= now
            ]
            for key in expired:
                bucket.pop(key, None)

    # --- user store helpers --------------------------------------------------

    def _users_snapshot(self) -> dict[str, dict] | None:
        try:
            self._store.reload_if_changed()
            return self._store.snapshot()
        except ValueError:
            return None

    def _user_exists(self, subject: str | None) -> bool:
        if not subject:
            return False
        snapshot = self._users_snapshot()
        return snapshot is not None and subject in snapshot


    # --- OAuthAuthorizationServerProvider protocol ---------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._lock:
            record = self._clients.get(client_id)
            if record is None:
                return None
            return OAuthClientInformationFull.model_validate(record)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self._lock:
            self._prune_locked()
            self._clients[client_info.client_id] = client_info.model_dump(mode="json")
            self._save_locked()

    async def authorize(
        self,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
    ) -> str:
        if params.resource is not None:
            requested = _normalize_url(resource_url_from_server_url(str(params.resource)))
            if requested != self._resource_url:
                raise AuthorizeError(
                    error="invalid_target",
                    error_description=(
                        f"Unknown resource {params.resource!r}; expected "
                        f"{self._resource_url!r}"
                    ),
                )
        scopes = list(params.scopes) if params.scopes else [SCOPE]
        request_id = secrets.token_urlsafe(24)
        pending = {
            "client_id": client.client_id,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "code_challenge": params.code_challenge,
            "scopes": scopes,
            "state": params.state,
            "resource": requested
            if params.resource is not None
            else self._resource_url,
            "expires_at": self._clock() + PENDING_LOGIN_TTL,
        }
        with self._lock:
            self._prune_pending_locked()
            self._pending[request_id] = pending
        return f"{self._issuer_url}{LOGIN_PATH}?{urlencode({'request_id': request_id})}"

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: str,
    ) -> AuthorizationCode | None:
        with self._lock:
            record = self._codes.get(_hash_token(authorization_code))
            if record is None or record.get("client_id") != client.client_id:
                return None
            return AuthorizationCode(
                code=authorization_code,
                scopes=list(record["scopes"]),
                expires_at=record["expires_at"],
                client_id=record["client_id"],
                code_challenge=record["code_challenge"],
                redirect_uri=record["redirect_uri"],
                redirect_uri_provided_explicitly=record[
                    "redirect_uri_provided_explicitly"
                ],
                resource=record.get("resource"),
                subject=record.get("subject"),
            )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        with self._lock:
            key = _hash_token(authorization_code.code)
            record = self._codes.get(key)
            if (
                record is None
                or record.get("client_id") != client.client_id
                or record.get("subject") is None
            ):
                raise TokenError(
                    error="invalid_grant",
                    error_description="authorization code does not exist",
                )
            if record["expires_at"] <= self._clock():
                self._codes.pop(key, None)
                self._save_locked()
                raise TokenError(
                    error="invalid_grant",
                    error_description="authorization code has expired",
                )
            subject = record["subject"]
            if not self._user_exists(subject):
                self._codes.pop(key, None)
                self._save_locked()
                raise TokenError(
                    error="invalid_grant",
                    error_description="user no longer exists",
                )
            self._codes.pop(key, None)
            tokens = self._issue_tokens_locked(
                client_id=client.client_id,
                subject=subject,
                scopes=list(record.get("scopes") or [SCOPE]),
                resource=record.get("resource") or self._resource_url,
                grant_id=secrets.token_urlsafe(16),
            )
            self._save_locked()
            return tokens

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:
        with self._lock:
            record = self._refresh.get(_hash_token(refresh_token))
            if record is None or record.get("client_id") != client.client_id:
                return None
            expires_at = record.get("expires_at")
            if expires_at is not None and expires_at <= self._clock():
                return None
            subject = record.get("subject")
            if not self._user_exists(subject):
                return None
            return RefreshToken(
                token=refresh_token,
                client_id=record["client_id"],
                scopes=list(record.get("scopes") or []),
                expires_at=expires_at,
                resource=record.get("resource"),
                subject=subject,
            )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        with self._lock:
            key = _hash_token(refresh_token.token)
            record = self._refresh.get(key)
            if record is None or record.get("client_id") != client.client_id:
                raise TokenError(
                    error="invalid_grant",
                    error_description="refresh token does not exist",
                )
            expires_at = record.get("expires_at")
            if expires_at is not None and expires_at <= self._clock():
                self._refresh.pop(key, None)
                self._save_locked()
                raise TokenError(
                    error="invalid_grant",
                    error_description="refresh token has expired",
                )
            subject = record.get("subject")
            if not self._user_exists(subject):
                self._refresh.pop(key, None)
                self._save_locked()
                raise TokenError(
                    error="invalid_grant",
                    error_description="user no longer exists",
                )
            granted = list(scopes) if scopes else list(record.get("scopes") or [])
            allowed = set(record.get("scopes") or [])
            if any(scope not in allowed for scope in granted):
                raise TokenError(
                    error="invalid_scope",
                    error_description="requested scope was not granted by refresh token",
                )
            self._refresh.pop(key, None)
            tokens = self._issue_tokens_locked(
                client_id=record["client_id"],
                subject=subject,
                scopes=granted,
                resource=record.get("resource") or self._resource_url,
                grant_id=record.get("grant_id") or secrets.token_urlsafe(16),
            )
            self._save_locked()
            return tokens

    async def exchange_identity_assertion(
        self,
        client: OAuthClientInformationFull,
        params: IdentityAssertionParams,
    ) -> OAuthToken:
        """ID-JAG (SEP-990) grant is not enabled for this server."""
        raise TokenError(
            error="unsupported_grant_type",
            error_description=(
                "The JWT bearer grant is not supported by this authorization server"
            ),
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token or not token.strip():
            return None
        with self._lock:
            key = _hash_token(token)
            record = self._access.get(key)
            if record is not None:
                expires_at = record.get("expires_at")
                if expires_at is not None and expires_at <= self._clock():
                    self._access.pop(key, None)
                    self._save_locked()
                    return None
                subject = record.get("subject")
                if not self._user_exists(subject):
                    return None
                return AccessToken(
                    token=token,
                    client_id=record["client_id"],
                    subject=subject,
                    scopes=list(record.get("scopes") or []),
                    expires_at=expires_at,
                    resource=record.get("resource"),
                    claims={"grant_id": record.get("grant_id")},
                )
            return None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._lock:
            key = _hash_token(token.token)
            record = self._access.get(key)
            if record is not None:
                self._access.pop(key, None)
            else:
                record = self._refresh.pop(key, None)
            if record is None:
                return
            grant_id = record.get("grant_id")
            if grant_id is not None:
                for bucket in (self._access, self._refresh):
                    for other_key, other in list(bucket.items()):
                        if other.get("grant_id") == grant_id:
                            bucket.pop(other_key, None)
            self._prune_locked()
            self._save_locked()

    def _issue_tokens_locked(
        self,
        *,
        client_id: str,
        subject: str | None,
        scopes: list[str],
        resource: str | None,
        grant_id: str,
    ) -> OAuthToken:
        now = self._clock()
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        self._access[_hash_token(access_token)] = {
            "client_id": client_id,
            "subject": subject,
            "scopes": scopes,
            "expires_at": int(now + ACCESS_TOKEN_TTL),
            "resource": resource,
            "grant_id": grant_id,
        }
        self._refresh[_hash_token(refresh_token)] = {
            "client_id": client_id,
            "subject": subject,
            "scopes": scopes,
            "expires_at": int(now + REFRESH_TOKEN_TTL),
            "resource": resource,
            "grant_id": grant_id,
        }
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL,
            scope=" ".join(scopes) or None,
            refresh_token=refresh_token,
        )

    # --- browser login flow --------------------------------------------------

    def pending_login(self, request_id: str) -> PendingLogin | None:
        """Return display info for a pending authorization, or None if expired."""
        if not request_id:
            return None
        with self._lock:
            self._prune_pending_locked()
            pending = self._pending.get(request_id)
            if pending is None:
                return None
            client = self._clients.get(pending["client_id"]) or {}
            client_name = client.get("client_name") or pending["client_id"]
            return PendingLogin(request_id=request_id, client_name=client_name)

    def complete_authorization(
        self, request_id: str, username: str, password: str
    ) -> str:
        """Validate credentials, create a code and return the client redirect URL.

        Raises :class:`PendingAuthorizationExpired` when the request id is
        unknown/expired and :class:`LoginError` for wrong credentials.
        """
        with self._lock:
            self._prune_pending_locked()
            pending = self._pending.get(request_id)
            if pending is None:
                raise PendingAuthorizationExpired()
            snapshot = self._users_snapshot()
            record = snapshot.get(username) if snapshot is not None else None
            if (
                not password
                or record is None
                or not hmac.compare_digest(
                    record["password_sha256"], users.hash_password(password)
                )
            ):
                raise LoginError("Invalid username or password")

            del self._pending[request_id]
            code = secrets.token_urlsafe(32)
            now = self._clock()
            self._codes[_hash_token(code)] = {
                "client_id": pending["client_id"],
                "scopes": pending["scopes"],
                "expires_at": now + AUTHORIZATION_CODE_TTL,
                "code_challenge": pending["code_challenge"],
                "redirect_uri": pending["redirect_uri"],
                "redirect_uri_provided_explicitly": pending[
                    "redirect_uri_provided_explicitly"
                ],
                "resource": pending["resource"],
                "subject": username,
            }
            self._prune_locked()
            self._save_locked()
            params: dict[str, str] = {"code": code, "iss": self._issuer_url}
            if pending["state"] is not None:
                params["state"] = pending["state"]
            return construct_redirect_uri(pending["redirect_uri"], **params)


def _login_page_html(
    *,
    request_id: str,
    client_name: str | None = None,
    username: str = "",
    error: str | None = None,
) -> str:
    target = html.escape(client_name or "your MCP client")
    rid = html.escape(request_id, quote=True)
    user = html.escape(username, quote=True)
    error_html = (
        f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in — Garmin MCP</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0;
         padding: 2rem 1rem; background: #f6f7f9; color: #1c2024; }}
  main {{ max-width: 26rem; margin: 3rem auto; background: #fff;
          border: 1px solid #dfe3e8; border-radius: 12px; padding: 1.5rem 1.75rem;
          box-shadow: 0 4px 18px rgba(0,0,0,.06); }}
  h1 {{ font-size: 1.25rem; margin: 0 0 .5rem; }}
  p {{ line-height: 1.45; }}
  label {{ display: block; font-weight: 600; margin-top: 1rem; }}
  input {{ width: 100%; box-sizing: border-box; margin-top: .35rem;
           padding: .55rem .65rem; border: 1px solid #b9c0c9; border-radius: 8px;
           font: inherit; }}
  button {{ margin-top: 1.25rem; width: 100%; padding: .65rem;
            border: 0; border-radius: 8px; background: #1166d6; color: #fff;
            font: inherit; font-weight: 600; cursor: pointer; }}
  button:hover {{ background: #0d54b3; }}
  .error {{ color: #a51d2d; background: #fdecee; padding: .5rem .65rem;
            border-radius: 8px; }}
</style>
</head>
<body>
<main>
<h1>Garmin MCP</h1>
<p>Sign in to authorize <strong>{target}</strong>.</p>
{error_html}
<form method="post" action="{LOGIN_PATH}">
  <input type="hidden" name="request_id" value="{rid}">
  <label for="username">Username</label>
  <input id="username" name="username" value="{user}" autocomplete="username"
         autocapitalize="none" required autofocus>
  <label for="password">Login password</label>
  <input id="password" name="password" type="password"
         autocomplete="current-password" required>
  <button type="submit">Authorize</button>
</form>
</main>
</body>
</html>
"""


def _html_response(content: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        content,
        status_code=status_code,
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


def login_handler(provider: GarminOAuthProvider) -> Callable[[Request], Any]:
    """Build the ASGI handler for ``GET/POST /oauth/login``."""

    async def handler(request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request_id", "")
            pending = provider.pending_login(request_id)
            if pending is None:
                return _html_response(
                    _login_page_html(
                        request_id=request_id,
                        error="The authorization request has expired. "
                        "Return to your MCP client and try again.",
                    ),
                    status_code=400,
                )
            return _html_response(
                _login_page_html(request_id=request_id, client_name=pending.client_name)
            )

        form = await request.form()
        raw_request_id = form.get("request_id", "")
        raw_username = form.get("username", "")
        raw_password = form.get("password", "")
        request_id = raw_request_id if isinstance(raw_request_id, str) else ""
        username = raw_username.strip() if isinstance(raw_username, str) else ""
        password = raw_password if isinstance(raw_password, str) else ""
        pending = provider.pending_login(request_id)
        if pending is None:
            return _html_response(
                _login_page_html(
                    request_id=request_id,
                    error="The authorization request has expired. "
                    "Return to your MCP client and try again.",
                ),
                status_code=400,
            )
        if not username or not password:
            return _html_response(
                _login_page_html(
                    request_id=request_id,
                    client_name=pending.client_name,
                    username=username,
                    error="Enter your username and login password.",
                ),
                status_code=400,
            )
        try:
            redirect_url = provider.complete_authorization(
                request_id, username, password
            )
        except PendingAuthorizationExpired:
            return _html_response(
                _login_page_html(
                    request_id=request_id,
                    error="The authorization request has expired. "
                    "Return to your MCP client and try again.",
                ),
                status_code=400,
            )
        except LoginError:
            return _html_response(
                _login_page_html(
                    request_id=request_id,
                    client_name=pending.client_name,
                    username=username,
                    error="Invalid username or password.",
                ),
                status_code=401,
            )
        return RedirectResponse(
            redirect_url,
            status_code=302,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    return handler


def register_login_route(app: Any, provider: GarminOAuthProvider) -> None:
    """Register ``/oauth/login`` as an unauthenticated custom MCP route."""
    handler = login_handler(provider)

    @app.custom_route(LOGIN_PATH, methods=["GET", "POST"])
    async def oauth_login(request: Request) -> Response:
        return await handler(request)
