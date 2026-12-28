"""End-to-end HTTP integration tests for multi-user MCP routing.

The real application built by ``garmin_mcp.main()`` is exercised through the
Streamable HTTP ASGI endpoint with per-user OAuth access tokens obtained via
the embedded authorization server.  Garmin itself is replaced by a fake client
class so no network or real token directory is touched.
"""

import json
import os
from contextlib import asynccontextmanager
from unittest.mock import Mock

import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer as FastMCP
from mcp.types import TextContent

import garmin_mcp
from garmin_mcp import user_clients, users
from tests.oauth_helpers import (
    authorization_params,
    parse_login_redirect,
    parse_redirect,
    pkce_pair,
    registration_payload,
)

BASE_URL = "http://127.0.0.1:8765"
ACCOUNTS = {
    "alice": "Alice Smith",
    "bob": "Bob Chen",
}


def _start_server(
    monkeypatch,
    tmp_path,
    *,
    stateless,
    users_to_add=("alice", "bob"),
):
    """Build the multi-user HTTP app through main() with mocked Garmin clients."""
    for name in (
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
        "GARMIN_MCP_PUBLIC_URL",
        "GARMIN_MCP_STATELESS_HTTP",
        "GARMIN_MCP_TRANSPORT",
        "GARMIN_MCP_CALL_TIMEOUT",
        "GARMIN_ENABLED_TOOLS",
        "GARMIN_DISABLED_TOOLS",
        "GARMIN_TOOL_PROFILE",
        "GARMIN_EMAIL",
        "GARMIN_EMAIL_FILE",
        "GARMIN_PASSWORD",
        "GARMIN_PASSWORD_FILE",
        "GARMINTOKENS",
        "GARMIN_IS_CN",
        "GARMIN_FIT_CONFIG",
    ):
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "data"))
    passwords = {
        name: users.add_user(name, is_cn=(name == "bob"))
        for name in users_to_add
    }
    alice_password = passwords.get("alice")
    bob_password = passwords.get("bob")

    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("GARMIN_MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("GARMIN_MCP_PORT", "8765")
    monkeypatch.setenv("GARMIN_MCP_STATELESS_HTTP", "true" if stateless else "false")
    # Keep the app small and fast: only the tool used by these tests registers.
    monkeypatch.setenv("GARMIN_ENABLED_TOOLS", "get_full_name")

    init_api = Mock()
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)

    instances = []

    class FakeGarmin:
        def __init__(self, is_cn=False):
            self.is_cn = is_cn
            self.username: str | None = None
            self.login_calls = []
            instances.append(self)

        def login(self, tokenstore=None):
            assert tokenstore is not None
            self.login_calls.append(tokenstore)
            self.username = os.path.basename(tokenstore)
            return (None, None)

        def get_full_name(self):
            assert self.username is not None
            return ACCOUNTS[self.username]

    monkeypatch.setattr(user_clients, "Garmin", FakeGarmin)

    built = {}

    def capture_run(self, **kwargs):
        built["run_kwargs"] = kwargs
        built["app"] = self.streamable_http_app(
            stateless_http=kwargs.get("stateless_http", False)
        )

    monkeypatch.setattr(FastMCP, "run", capture_run)
    garmin_mcp.main()

    assert "app" in built, "main() did not reach app.run()"
    if users_to_add:
        init_api.assert_not_called()
    assert built["run_kwargs"] == {
        "transport": "streamable-http",
        "host": "127.0.0.1",
        "port": 8765,
        "stateless_http": stateless,
    }

    return {
        "app": built["app"],
        "alice_password": alice_password,
        "bob_password": bob_password,
        "passwords": passwords,
        "instances": instances,
    }


@asynccontextmanager
async def _raw_client(app):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
    ) as http:
        yield http


async def _login(http, username, password, *, expect_status=200):
    """Run DCR -> /authorize -> /oauth/login -> /token against the app."""
    redirect_uri = "http://127.0.0.1:9999/callback"
    registration = await http.post(
        "/register", json=registration_payload(redirect_uri=redirect_uri)
    )
    assert registration.status_code == 201, registration.text
    info = registration.json()
    verifier, challenge = pkce_pair()
    state = "test-state"
    authorize = await http.get(
        "/authorize",
        params=authorization_params(
            info["client_id"],
            challenge=challenge,
            state=state,
            redirect_uri=redirect_uri,
            resource=f"{BASE_URL}/mcp",
        ),
        follow_redirects=False,
    )
    assert authorize.status_code == 302, authorize.text
    request_id = parse_login_redirect(authorize.headers["location"])
    login = await http.post(
        "/oauth/login",
        data={"request_id": request_id, "username": username, "password": password},
        follow_redirects=False,
    )
    if expect_status != 200:
        assert login.status_code == expect_status, login.text
        return login
    assert login.status_code == 302, login.text
    base, query = parse_redirect(login.headers["location"])
    assert base == redirect_uri
    assert query["state"][0] == state
    token = await http.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": redirect_uri,
            "client_id": info["client_id"],
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    return token.json()


@asynccontextmanager
async def _keyed_transport(app, token):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        headers=headers,
    ) as http:
        async with streamable_http_client(
            f"{BASE_URL}/mcp", http_client=http
        ) as streams:
            yield streams


async def _call_full_name(app, token):
    async with Client(_keyed_transport(app, token), mode="legacy") as client:
        result = await client.call_tool("get_full_name", {})
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    return json.loads(content.text)["full_name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stateless", [True, False])
async def test_multi_user_http_routes_tools_by_oauth_token(
    monkeypatch, tmp_path, stateless
):
    server = _start_server(monkeypatch, tmp_path, stateless=stateless)
    app = server["app"]

    async with app.router.lifespan_context(app):
        async with _raw_client(app) as http:
            health = await http.get("/healthz")
            ready = await http.get("/readyz")
            alice = await _login(http, "alice", server["alice_password"])
            bob = await _login(http, "bob", server["bob_password"])
            anonymous = await http.post("/mcp", json={})
            wrong_token = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": "Bearer not-a-real-token"},
            )

        assert health.status_code == 200 and health.text == "ok"
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "mode": "multi-user",
            "users": 2,
        }
        assert anonymous.status_code == 401
        assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
        assert wrong_token.status_code == 401

        alice_token = alice["access_token"]
        bob_token = bob["access_token"]
        assert await _call_full_name(app, alice_token) == "Alice Smith"
        assert await _call_full_name(app, bob_token) == "Bob Chen"
        # Repeated calls keep their routing and reuse the cached client.
        assert await _call_full_name(app, alice_token) == "Alice Smith"
        assert await _call_full_name(app, bob_token) == "Bob Chen"

    instances = server["instances"]
    assert [(client.username, client.is_cn) for client in instances] == [
        ("alice", False),
        ("bob", True),
    ]
    assert instances[0].login_calls == [users.user_token_path("alice")]
    assert instances[1].login_calls == [users.user_token_path("bob")]
    # Auth contextvars are reset after each request finishes.
    assert user_clients.get_current_subject() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stateless", [True, False])
async def test_password_rotation_and_user_removal_hot_reload_over_http(
    monkeypatch, tmp_path, stateless
):
    server = _start_server(monkeypatch, tmp_path, stateless=stateless)
    app = server["app"]

    async with app.router.lifespan_context(app):
        async with _raw_client(app) as http:
            alice = await _login(http, "alice", server["alice_password"])
            bob = await _login(http, "bob", server["bob_password"])

        alice_token = alice["access_token"]
        bob_token = bob["access_token"]
        assert await _call_full_name(app, alice_token) == "Alice Smith"
        assert await _call_full_name(app, bob_token) == "Bob Chen"

        rotated_password = users.rotate_password("alice")

        async with _raw_client(app) as http:
            old_login = await _login(
                http, "alice", server["alice_password"], expect_status=401
            )
            rotated = await _login(http, "alice", rotated_password)
            # Existing access tokens remain valid after a password rotation.
            old_alice = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {alice_token}"},
            )
        assert old_login.status_code == 401
        assert old_alice.status_code != 401
        alice_token = rotated["access_token"]
        assert await _call_full_name(app, alice_token) == "Alice Smith"

        users.remove_user("bob")

        async with _raw_client(app) as http:
            removed_bob = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {bob_token}"},
            )
            ready = await http.get("/readyz")
        assert removed_bob.status_code == 401
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "mode": "multi-user",
            "users": 1,
        }

        # Alice's rotated OAuth token still routes to her cached client.
        assert await _call_full_name(app, alice_token) == "Alice Smith"

    instances = server["instances"]
    assert [(client.username, client.is_cn) for client in instances] == [
        ("alice", False),
        ("bob", True),
    ]
    assert instances[0].login_calls == [users.user_token_path("alice")]
    assert instances[1].login_calls == [users.user_token_path("bob")]
    assert user_clients.get_current_subject() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stateless", [True, False])
async def test_first_user_added_after_closed_start_enables_auth_and_routes(
    monkeypatch, tmp_path, stateless
):
    server = _start_server(
        monkeypatch,
        tmp_path,
        stateless=stateless,
        users_to_add=(),
    )
    app = server["app"]

    async with app.router.lifespan_context(app):
        async with _raw_client(app) as http:
            while_closed = await http.post("/mcp", json={})
        assert while_closed.status_code == 401

        alice_password = users.add_user("alice", is_cn=False)
        async with _raw_client(app) as http:
            anonymous = await http.post("/mcp", json={})
            wrong = await http.post(
                "/mcp", json={}, headers={"Authorization": "Bearer nope"}
            )
            alice = await _login(http, "alice", alice_password)
            ready = await http.get("/readyz")
        assert anonymous.status_code == 401
        assert wrong.status_code == 401
        assert ready.json() == {
            "status": "ready",
            "mode": "multi-user",
            "users": 1,
        }

        assert await _call_full_name(app, alice["access_token"]) == "Alice Smith"

    instances = server["instances"]
    assert [(client.username, client.is_cn) for client in instances] == [
        ("alice", False)
    ]
