"""End-to-end HTTP integration tests for multi-user MCP routing.

The real application built by ``garmin_mcp.main()`` is exercised through the
Streamable HTTP ASGI endpoint with per-user bearer keys.  Garmin itself is
replaced by a fake client class so no network or real token directory is
touched.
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

BASE_URL = "http://127.0.0.1:8765"
LEGACY_TOKEN = "legacy-shared-token"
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
    legacy_token=LEGACY_TOKEN,
):
    """Build the multi-user HTTP app through main() with mocked Garmin clients."""
    for name in (
        "GARMIN_MCP_HTTP_TOKEN",
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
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
    keys = {
        name: users.add_user(name, is_cn=(name == "bob"))
        for name in users_to_add
    }
    alice_key = keys.get("alice")
    bob_key = keys.get("bob")

    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("GARMIN_MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("GARMIN_MCP_PORT", "8765")
    monkeypatch.setenv("GARMIN_MCP_STATELESS_HTTP", "true" if stateless else "false")
    if legacy_token is not None:
        monkeypatch.setenv("GARMIN_MCP_HTTP_TOKEN", legacy_token)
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
        "alice_key": alice_key,
        "bob_key": bob_key,
        "keys": keys,
        "instances": instances,
    }


@asynccontextmanager
async def _raw_client(app):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
    ) as http:
        yield http


@asynccontextmanager
async def _keyed_transport(app, key):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        headers=headers,
    ) as http:
        async with streamable_http_client(
            f"{BASE_URL}/mcp", http_client=http
        ) as streams:
            yield streams


async def _call_full_name(app, key):
    async with Client(_keyed_transport(app, key), mode="legacy") as client:
        result = await client.call_tool("get_full_name", {})
    assert not result.is_error
    content = result.content[0]
    assert isinstance(content, TextContent)
    return json.loads(content.text)["full_name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stateless", [True, False])
async def test_multi_user_http_routes_tools_by_api_key(
    monkeypatch, tmp_path, stateless
):
    server = _start_server(monkeypatch, tmp_path, stateless=stateless)
    app = server["app"]

    async with app.router.lifespan_context(app):
        async with _raw_client(app) as http:
            health = await http.get("/healthz")
            ready = await http.get("/readyz")
            anonymous = await http.post("/mcp", json={})
            wrong_key = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": "Bearer not-a-real-key"},
            )
            legacy = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {LEGACY_TOKEN}"},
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
        assert wrong_key.status_code == 401
        # Users exist, so the legacy shared token must be ignored over HTTP.
        assert legacy.status_code == 401

        assert await _call_full_name(app, server["alice_key"]) == "Alice Smith"
        assert await _call_full_name(app, server["bob_key"]) == "Bob Chen"
        # Repeated calls keep their routing and reuse the cached client.
        assert await _call_full_name(app, server["alice_key"]) == "Alice Smith"
        assert await _call_full_name(app, server["bob_key"]) == "Bob Chen"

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
async def test_key_rotation_and_user_removal_hot_reload_over_http(
    monkeypatch, tmp_path, stateless
):
    server = _start_server(monkeypatch, tmp_path, stateless=stateless)
    app = server["app"]

    async with app.router.lifespan_context(app):
        assert await _call_full_name(app, server["alice_key"]) == "Alice Smith"
        assert await _call_full_name(app, server["bob_key"]) == "Bob Chen"

        rotated_key = users.rotate_key("alice")

        async with _raw_client(app) as http:
            old_alice = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {server['alice_key']}"},
            )
        assert old_alice.status_code == 401

        assert await _call_full_name(app, rotated_key) == "Alice Smith"

        users.remove_user("bob")

        async with _raw_client(app) as http:
            removed_bob = await http.post(
                "/mcp",
                json={},
                headers={"Authorization": f"Bearer {server['bob_key']}"},
            )
            ready = await http.get("/readyz")
        assert removed_bob.status_code == 401
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "mode": "multi-user",
            "users": 1,
        }

        # Alice's rotated key still routes to her cached client.
        assert await _call_full_name(app, rotated_key) == "Alice Smith"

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
        legacy_token=None,
    )
    app = server["app"]

    async with app.router.lifespan_context(app):
        async with _raw_client(app) as http:
            while_closed = await http.post("/mcp", json={})
        assert while_closed.status_code == 401

        alice_key = users.add_user("alice", is_cn=False)
        async with _raw_client(app) as http:
            anonymous = await http.post("/mcp", json={})
            wrong = await http.post(
                "/mcp", json={}, headers={"Authorization": "Bearer nope"}
            )
            ready = await http.get("/readyz")
        assert anonymous.status_code == 401
        assert wrong.status_code == 401
        assert ready.json() == {
            "status": "ready",
            "mode": "multi-user",
            "users": 1,
        }

        assert await _call_full_name(app, alice_key) == "Alice Smith"

    instances = server["instances"]
    assert [(client.username, client.is_cn) for client in instances] == [
        ("alice", False)
    ]
