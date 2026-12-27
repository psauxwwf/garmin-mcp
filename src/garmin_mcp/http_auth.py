"""Bearer authentication for the HTTP transports via MCP SDK TokenVerifier.

GARMIN_MCP_TRANSPORT=streamable-http|sse serves full read/write access to the
Garmin account.  When users exist in ``users.json`` (managed by
``garmin-mcp user ...`` under ``GARMIN_MCP_DATA_DIR``), every request must carry
that user's API key as ``Authorization: Bearer <key>``.  Without configured
users, the legacy shared secret ``GARMIN_MCP_HTTP_TOKEN`` may be used instead.
If neither is configured, the HTTP transport still starts but starts closed:
every MCP request returns 401 until the first user is added or the legacy
token is set.  The liveness and readiness probes stay open because they reveal
nothing beyond "up" and "logged in".

The MCP SDK's built-in resource-server auth (``MCPServer(auth=..., token_verifier=...)``)
validates each MCP request; custom routes such as ``/healthz`` and ``/readyz``
remain unauthenticated.
"""

import hmac
import ipaddress
import os

from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings

from garmin_mcp import users


def resolve_http_token() -> str | None:
    """Read GARMIN_MCP_HTTP_TOKEN; None when unset or blank."""
    token = os.getenv("GARMIN_MCP_HTTP_TOKEN", "").strip()
    return token or None


def is_loopback(host: str) -> bool:
    """True when the bind address only accepts connections from this machine."""
    host = host.strip().strip("[]").lower()
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url_host(host: str) -> str:
    """Format a bind address for use in an HTTP URL (brackets around IPv6)."""
    host = host.strip() or "127.0.0.1"
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if ":" in host:
        return f"[{host}]"
    return host


def build_auth_settings(host: str, port: int) -> AuthSettings:
    """Build SDK auth settings for an HTTP bind address.

    ``resource_server_url`` stays None: this server is a plain bearer-token
    resource server with no OAuth authorization flow, so the SDK must not
    advertise protected-resource metadata or require an OAuth resource.
    """
    return AuthSettings(
        issuer_url=f"http://{_url_host(host)}:{port}",
        resource_server_url=None,
    )


class GarminTokenVerifier(TokenVerifier):
    """Verify bearer tokens against multi-user API keys or the legacy token.

    The active mode is decided per request from the current store contents:
    if any users are configured, only their API keys are accepted and the
    legacy token is ignored; otherwise the legacy shared secret is accepted.
    With no users and no legacy token every request is rejected (401), including
    a server that started closed and gains its first user later.
    """

    def __init__(
        self,
        store: users.UserStore | None = None,
        legacy_token: str | None = None,
    ):
        if store is None:
            # Resolve the users.json path once at construction so later env
            # changes cannot point this verifier at a different store.
            store = users.UserStore(os.path.abspath(users.get_users_file()))
        self._store = store
        normalized = (legacy_token or "").strip()
        self._legacy_token = normalized or None

    @property
    def store(self) -> users.UserStore:
        """The hot-reloading user store backing this verifier."""
        return self._store

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not token.strip():
            return None

        try:
            self._store.reload_if_changed()
        except ValueError:
            # A corrupt/unreadable users.json changed on disk must deny access
            # with a normal 401 instead of surfacing an unhandled 500; /readyz
            # reports the parse error separately.
            return None

        if self._store.snapshot():
            username = self._store.find_by_key(token)
            if username is None:
                return None
            return AccessToken(
                token=token,
                client_id=username,
                subject=username,
                scopes=[],
            )

        if self._legacy_token is not None and hmac.compare_digest(
            token, self._legacy_token
        ):
            return AccessToken(
                token=token,
                client_id="default",
                subject="default",
                scopes=[],
            )

        return None


def auth_is_configured(store: users.UserStore, legacy_token: str | None) -> bool:
    """True when either configured users or a legacy shared token enable auth."""
    store.reload_if_changed()
    return bool(store.snapshot()) or legacy_token is not None


def exposure_warning(host: str, port: int) -> str:
    """Startup warning for an HTTP bind beyond loopback with no auth configured.

    The endpoint is closed (401) rather than open in this state, so the warning
    explains how to enable access instead of claiming the account is exposed.
    """
    return (
        f"WARNING: GARMIN_MCP_HOST={host} is listening beyond loopback with no "
        "HTTP authentication configured yet: every MCP request to port "
        f"{port} returns 401 until a user is added with "
        "'garmin-mcp user add <name>' (stored under GARMIN_MCP_DATA_DIR, default "
        "~/.garmin-mcp), or the legacy GARMIN_MCP_HTTP_TOKEN is set. "
        "A reverse proxy with its own authentication can also front the server."
    )
