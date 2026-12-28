"""Helpers for driving the built-in MCP OAuth flow in tests."""

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

DEFAULT_REDIRECT_URI = "http://127.0.0.1:9999/callback"


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def registration_payload(
    *, redirect_uri: str = DEFAULT_REDIRECT_URI, client_name: str = "Test Client"
) -> dict:
    return {
        "client_name": client_name,
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }


def authorization_params(
    client_id: str, *, challenge: str, state: str, redirect_uri: str, resource: str | None
) -> dict:
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "scope": "mcp",
    }
    if resource is not None:
        params["resource"] = resource
    return params


def parse_redirect(location: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urlparse(location)
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return base, parse_qs(parsed.query)


def parse_login_redirect(location: str) -> str:
    parsed = urlparse(location)
    assert parsed.path == "/oauth/login", location
    return parse_qs(parsed.query)["request_id"][0]


def sync_login(
    client,
    *,
    username: str | None = None,
    password: str | None = None,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    resource: str | None = None,
    client_name: str = "Test Client",
    expect_status: int = 200,
):
    """Run DCR -> /authorize -> /oauth/login -> /token with a TestClient.

    Returns ``(client_info, token_response_json)`` on success.  When
    ``expect_status`` is 401 the login POST is returned instead (for testing
    wrong credentials) after asserting its status.
    """
    reg = client.post("/register", json=registration_payload(
        redirect_uri=redirect_uri, client_name=client_name
    ))
    assert reg.status_code == 201, reg.text
    info = reg.json()
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(12)
    authorize = client.get(
        "/authorize",
        params=authorization_params(
            info["client_id"],
            challenge=challenge,
            state=state,
            redirect_uri=redirect_uri,
            resource=resource,
        ),
        follow_redirects=False,
    )
    assert authorize.status_code == 302, authorize.text
    request_id = parse_login_redirect(authorize.headers["location"])
    page = client.get("/oauth/login", params={"request_id": request_id})
    assert page.status_code == 200
    assert "Login password" in page.text

    login = client.post(
        "/oauth/login",
        data={
            "request_id": request_id,
            "username": username or "",
            "password": password or "",
        },
        follow_redirects=False,
    )
    if expect_status != 200:
        assert login.status_code == expect_status, login.text
        return info, login

    assert login.status_code == 302, login.text
    base, query = parse_redirect(login.headers["location"])
    assert base == redirect_uri
    assert query["state"][0] == state
    assert query["iss"][0]
    code = query["code"][0]

    token = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": info["client_id"],
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    return info, token.json()
