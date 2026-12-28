"""HTTP OAuth configuration helpers for the MCP SDK auth integration.

HTTP transports expose full read/write access to Garmin accounts.  The server
acts as OAuth 2.1 authorization server for MCP clients using the ``mcp`` SDK's
built-in auth support (``AuthSettings`` + an
``OAuthAuthorizationServerProvider`` implemented in :mod:`garmin_mcp.oauth`).
Clients discover the endpoints, register dynamically and obtain bearer access
tokens through the browser login flow; those tokens are validated per request
by the SDK and carry the username in ``AccessToken.subject``.

``GARMIN_MCP_PUBLIC_URL`` sets the externally visible base URL used as the
OAuth issuer (for example ``https://garmin.example.com``).  It is required
when binding beyond loopback because the OAuth issuer must be HTTPS; on
loopback it defaults to ``http://<host>:<port>``.
"""

import ipaddress
import os
from urllib.parse import urlparse

from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)

from garmin_mcp import users

OAUTH_SCOPE = "mcp"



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


def resolve_public_url(host: str, port: int) -> str:
    """Return the externally visible base URL used as the OAuth issuer.

    Read ``GARMIN_MCP_PUBLIC_URL`` when set; otherwise use loopback
    ``http://host:port``.  A non-loopback bind requires an explicit public URL
    because RFC 8414 issuers must be HTTPS outside localhost.
    """
    raw = os.getenv("GARMIN_MCP_PUBLIC_URL", "").strip()
    if raw:
        url = raw.rstrip("/")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(
                f"Invalid GARMIN_MCP_PUBLIC_URL {raw!r}: expected an absolute "
                "http(s) URL such as https://garmin.example.com"
            )
        if (
            parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                f"Invalid GARMIN_MCP_PUBLIC_URL {raw!r}: expected just the "
                "scheme and host (no path, query, fragment, or credentials)"
            )
        if parsed.scheme != "https" and parsed.hostname not in (
            "localhost",
            "127.0.0.1",
            "::1",
        ):
            raise ValueError(
                f"Invalid GARMIN_MCP_PUBLIC_URL {raw!r}: OAuth requires https "
                "unless the host is localhost/127.0.0.1"
            )
        return f"{parsed.scheme}://{parsed.netloc}"
    if is_loopback(host):
        return f"http://{_url_host(host)}:{port}"
    raise ValueError(
        f"GARMIN_MCP_PUBLIC_URL is required when GARMIN_MCP_HOST={host!r} is "
        "not a loopback address: set it to the externally reachable https URL "
        "of this server, e.g. https://garmin.example.com"
    )


def resource_url(public_url: str, transport: str) -> str:
    """Return the RFC 8707 resource identifier for an HTTP transport."""
    path = "/mcp" if transport == "streamable-http" else "/sse"
    return f"{public_url.rstrip('/')}{path}"


def build_auth_settings(public_url: str, resource: str) -> AuthSettings:
    """Build SDK auth settings for the embedded OAuth authorization server."""
    return AuthSettings(
        issuer_url=public_url,
        resource_server_url=resource,
        scopes_supported=[OAUTH_SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=[OAUTH_SCOPE],
            default_scopes=[OAUTH_SCOPE],
        ),
        revocation_options=RevocationOptions(enabled=True),
        validate_token_resource=True,
    )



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
        "~/.garmin-mcp). Set GARMIN_MCP_PUBLIC_URL to the public https URL clients "
        "use as the OAuth issuer."
    )
