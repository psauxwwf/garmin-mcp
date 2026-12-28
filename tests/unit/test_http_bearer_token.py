"""HTTP auth via the MCP SDK's built-in OAuth server."""

import json
from unittest.mock import Mock

import pytest
from mcp.server import MCPServer as FastMCP
from starlette.testclient import TestClient

import garmin_mcp
from garmin_mcp import activity_management, http_auth, user_clients, users
from tests.oauth_helpers import sync_login

@pytest.fixture
def http_env(monkeypatch, tmp_path):
    for name in (
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
        "GARMIN_MCP_PUBLIC_URL",
        "GARMIN_MCP_STATELESS_HTTP",
        "GARMIN_MCP_TRANSPORT",
        "GARMIN_ENABLED_TOOLS",
        "GARMIN_DISABLED_TOOLS",
        "GARMIN_TOOL_PROFILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    return monkeypatch


def _run_main_and_build(monkeypatch, transport):
    """Run main() up to app.run() and return the Starlette app it would serve."""
    built = {}

    def capture_run(self, **_kwargs):
        built["app"] = (
            self.streamable_http_app()
            if transport == "streamable-http"
            else self.sse_app()
        )

    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", transport)
    monkeypatch.setattr(FastMCP, "run", capture_run)
    garmin_mcp.main()
    return built["app"]


def test_streamable_http_offers_oauth_metadata_and_requires_a_bearer(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        access = tokens["access_token"]
        anonymous = client.post("/mcp", json={})
        wrong_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {access}x"}
        )
        wrong_scheme = client.post(
            "/mcp", json={}, headers={"Authorization": f"Basic {access}"}
        )
        with_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {access}"}
        )
        metadata = client.get("/.well-known/oauth-authorization-server")
        resource_metadata = client.get(
            "/.well-known/oauth-protected-resource/mcp"
        )
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
    assert "resource_metadata=" in anonymous.headers["WWW-Authenticate"]
    assert wrong_token.status_code == 401
    assert wrong_scheme.status_code == 401
    # The handshake itself rejects an empty body, but auth let it through.
    assert with_token.status_code != 401
    assert metadata.status_code == 200
    meta = metadata.json()
    assert meta["issuer"] == "http://127.0.0.1:8000"
    assert meta["authorization_endpoint"] == "http://127.0.0.1:8000/authorize"
    assert meta["token_endpoint"] == "http://127.0.0.1:8000/token"
    assert meta["registration_endpoint"] == "http://127.0.0.1:8000/register"
    assert meta["revocation_endpoint"] == "http://127.0.0.1:8000/revoke"
    assert resource_metadata.status_code == 200
    prm = resource_metadata.json()
    assert prm["resource"] == "http://127.0.0.1:8000/mcp"
    assert prm["authorization_servers"] == ["http://127.0.0.1:8000"]
    assert probe.status_code == 200 and probe.text == "ok"
    assert ready.status_code in (200, 503)


def test_sse_requires_the_token(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "sse")

    with TestClient(app) as client:
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/sse",
        )
        anonymous = client.get("/sse")
        messages = client.post("/messages/", json={})
        with_token = client.post(
            "/messages/",
            json={},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        resource_metadata = client.get("/.well-known/oauth-protected-resource/sse")
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert anonymous.status_code == 401
    assert messages.status_code == 401
    assert with_token.status_code != 401
    assert resource_metadata.status_code == 200
    assert resource_metadata.json()["resource"] == "http://127.0.0.1:8000/sse"
    assert probe.status_code == 200
    assert ready.status_code in (200, 503)


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_probes_stay_open_when_auth_is_configured(http_env, transport):
    app = _run_main_and_build(http_env, transport)

    with TestClient(app) as client:
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert probe.status_code == 200 and probe.text == "ok"
    assert ready.status_code in (200, 503)


def test_without_users_the_endpoint_is_closed(http_env):
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        anonymous = client.post("/mcp", json={})
        bogus = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer nope"}
        )
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
    assert bogus.status_code == 401
    assert probe.status_code == 200
    assert ready.status_code in (200, 503)


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_first_user_added_after_closed_start_enables_oauth(http_env, transport):
    app = _run_main_and_build(http_env, transport)
    resource = (
        "http://127.0.0.1:8000/mcp"
        if transport == "streamable-http"
        else "http://127.0.0.1:8000/sse"
    )

    with TestClient(app) as client:
        if transport == "streamable-http":
            while_closed = client.post("/mcp", json={})
        else:
            while_closed = client.post("/messages/", json={})
        alice_password = users.add_user("alice")
        anonymous = (
            client.post("/mcp", json={})
            if transport == "streamable-http"
            else client.get("/sse")
        )
        wrong = (
            client.post("/mcp", json={}, headers={"Authorization": "Bearer nope"})
            if transport == "streamable-http"
            else client.get("/sse", headers={"Authorization": "Bearer nope"})
        )
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource=resource,
        )
        endpoint = "/mcp" if transport == "streamable-http" else "/messages/"
        good = client.post(
            endpoint,
            json={},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )

    assert while_closed.status_code == 401
    assert anonymous.status_code == 401
    assert wrong.status_code == 401
    assert good.status_code != 401


def test_removing_last_user_invalidates_oauth_tokens_and_keeps_auth_enforced(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        access = tokens["access_token"]
        with_user = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {access}"}
        )
        users.remove_user("alice")
        anonymous = client.post("/mcp", json={})
        stale_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {access}"}
        )

    assert with_user.status_code != 401
    assert anonymous.status_code == 401
    assert stale_token.status_code == 401


def test_bearer_scheme_is_case_insensitive_and_token_is_not(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        access = tokens["access_token"]
        lower_scheme = client.post(
            "/mcp", json={}, headers={"Authorization": f"bearer {access}"}
        )
        upper_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {access.upper()}"}
        )

    assert lower_scheme.status_code != 401
    assert upper_token.status_code == 401


def test_multi_user_oauth_tokens_are_accepted(http_env):
    alice_password = users.add_user("alice")
    bob_password = users.add_user("bob")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        _, alice_tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        _, bob_tokens = sync_login(
            client,
            username="bob",
            password=bob_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        alice = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {alice_tokens['access_token']}"},
        )
        bob = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {bob_tokens['access_token']}"},
        )
        unknown = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer not-a-token"}
        )
        anonymous = client.post("/mcp", json={})
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert alice_tokens["access_token"] != bob_tokens["access_token"]
    assert alice.status_code != 401
    assert bob.status_code != 401
    assert unknown.status_code == 401
    assert anonymous.status_code == 401
    assert probe.status_code == 200
    assert ready.status_code in (200, 503)


def test_multi_user_sse_accepts_oauth_token(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "sse")

    with TestClient(app) as client:
        anonymous = client.get("/sse")
        messages = client.post("/messages/", json={})
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/sse",
        )
        with_token = client.post(
            "/messages/",
            json={},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )

    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
    assert messages.status_code == 401
    assert with_token.status_code != 401


def test_login_page_rejects_wrong_password_and_expired_request(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        _, wrong = sync_login(
            client,
            username="alice",
            password="wrong-password",
            resource="http://127.0.0.1:8000/mcp",
            expect_status=401,
        )
        assert "Invalid username or password" in wrong.text
        assert "Login password" in wrong.text

        missing = client.get("/oauth/login", params={"request_id": "unknown"})
        assert missing.status_code == 400
        assert "expired" in missing.text

        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        assert tokens["access_token"]


def test_warns_when_bound_beyond_loopback_without_auth(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    http_env.setenv("GARMIN_MCP_PUBLIC_URL", "https://garmin.example.com")
    _run_main_and_build(http_env, "streamable-http")

    err = capsys.readouterr().err
    assert "WARNING: GARMIN_MCP_HOST=0.0.0.0" in err
    assert "GARMIN_MCP_DATA_DIR" in err
    assert "GARMIN_MCP_PUBLIC_URL" in err


def test_main_requires_public_url_when_bound_beyond_loopback(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    with pytest.raises(SystemExit) as exc_info:
        _run_main_and_build(http_env, "streamable-http")

    assert exc_info.value.code == 1
    assert "GARMIN_MCP_PUBLIC_URL is required" in capsys.readouterr().err


def test_no_warning_on_loopback(http_env, capsys):
    _run_main_and_build(http_env, "streamable-http")
    assert "WARNING" not in capsys.readouterr().err


def test_no_warning_when_users_configured(http_env, capsys):
    users.add_user("alice")
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    http_env.setenv("GARMIN_MCP_PUBLIC_URL", "https://garmin.example.com")
    _run_main_and_build(http_env, "streamable-http")

    err = capsys.readouterr().err
    assert "WARNING" not in err
    assert "OAuth issuer https://garmin.example.com" in err
    assert "/oauth/login" in err


def test_hot_add_first_user_on_http_routes_to_user_client(http_env, capsys):
    app = _run_main_and_build(http_env, "streamable-http")
    proxy = activity_management.garmin_client
    assert isinstance(proxy, user_clients.RoutingGarminProxy)
    assert proxy.manager is not None
    assert proxy.manager.store.snapshot() == {}

    alice_password = users.add_user("alice")
    created = []

    def factory(username, is_cn):
        client = Mock()
        client.login = Mock(return_value=(None, None))
        client.get_full_name = Mock(return_value=username)
        client.is_cn = is_cn
        created.append(client)
        return client

    proxy.manager._client_factory = factory
    proxy.manager._proxy_factory = lambda client, username: client

    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    access_token = AccessToken(
        token="t",
        client_id="alice",
        subject="alice",
        scopes=[],
        resource="http://127.0.0.1:8000/mcp",
    )
    token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        assert proxy.get_full_name() == "alice"
    finally:
        auth_context_var.reset(token)

    assert len(created) == 1
    assert "alice" in proxy.manager._clients

    with TestClient(app) as client:
        _, tokens = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource="http://127.0.0.1:8000/mcp",
        )
        added = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        ready = client.get("/readyz")

    assert added.status_code != 401
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "mode": "multi-user", "users": 1}
    assert alice_password not in capsys.readouterr().err


def test_password_rotation_and_user_removal_apply_to_oauth_logins(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")
    resource = "http://127.0.0.1:8000/mcp"

    with TestClient(app) as client:
        _, first = sync_login(
            client, username="alice", password=alice_password, resource=resource
        )
        rotated_password = users.rotate_password("alice")

        # Already-issued access tokens remain valid after a password rotation.
        existing = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {first['access_token']}"},
        )
        _, old_login = sync_login(
            client,
            username="alice",
            password=alice_password,
            resource=resource,
            expect_status=401,
        )
        assert old_login.status_code == 401
        _, rotated = sync_login(
            client, username="alice", password=rotated_password, resource=resource
        )
        new = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {rotated['access_token']}"},
        )
        assert existing.status_code != 401
        assert new.status_code != 401

        users.remove_user("alice")
        removed = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {rotated['access_token']}"},
        )

    assert removed.status_code == 401


def test_startup_messages_do_not_leak_login_passwords(http_env, capsys):
    alice_password = users.add_user("alice")
    _run_main_and_build(http_env, "streamable-http")

    captured = capsys.readouterr()
    assert alice_password not in captured.out
    assert alice_password not in captured.err


def test_stdio_does_not_require_http_oauth(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    http_env.setenv("GARMIN_MCP_TRANSPORT", "stdio")
    http_env.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    garmin_mcp.main()

    err = capsys.readouterr().err
    assert "WARNING" not in err
    assert "Authorization" not in err


def test_oauth_refresh_rotation_and_revocation_endpoints(http_env):
    alice_password = users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")
    resource = "http://127.0.0.1:8000/mcp"

    with TestClient(app) as client:
        info, tokens = sync_login(
            client, username="alice", password=alice_password, resource=resource
        )
        refresh = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": info["client_id"],
            },
        )
        assert refresh.status_code == 200, refresh.text
        rotated = refresh.json()
        assert rotated["access_token"] != tokens["access_token"]
        assert rotated["refresh_token"] != tokens["refresh_token"]

        reused = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": info["client_id"],
            },
        )
        assert reused.status_code == 400
        assert reused.json()["error"] == "invalid_grant"

        works = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {rotated['access_token']}"},
        )
        assert works.status_code != 401

        revoked = client.post(
            "/revoke",
            data={
                "token": rotated["access_token"],
                "token_type_hint": "access_token",
                "client_id": info["client_id"],
            },
        )
        assert revoked.status_code == 200
        after_revoke = client.post(
            "/mcp",
            json={},
            headers={"Authorization": f"Bearer {rotated['access_token']}"},
        )
        assert after_revoke.status_code == 401
        refresh_after_revoke = client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": rotated["refresh_token"],
                "client_id": info["client_id"],
            },
        )
        assert refresh_after_revoke.status_code == 400
        assert refresh_after_revoke.json()["error"] == "invalid_grant"


def test_login_page_escapes_client_metadata(http_env):
    users.add_user("alice")
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        info, page = sync_login(
            client,
            username="alice",
            password="wrong",
            client_name="<script>alert(1)</script>",
            resource="http://127.0.0.1:8000/mcp",
            expect_status=401,
        )
        assert info["client_name"] == "<script>alert(1)</script>"
        assert "<script>alert(1)</script>" not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text


class TestAuthHelpers:
    def test_build_auth_settings_uses_resource_server_url(self):
        settings = http_auth.build_auth_settings(
            "https://garmin.example.com", "https://garmin.example.com/mcp"
        )
        assert str(settings.issuer_url) == "https://garmin.example.com"
        assert str(settings.resource_server_url) == "https://garmin.example.com/mcp"
        assert settings.validate_token_resource is True
        assert settings.scopes_supported == ["mcp"]
        assert settings.client_registration_options.enabled is True
        assert settings.revocation_options.enabled is True

    @pytest.mark.parametrize(
        ("host", "port", "expected"),
        [
            ("127.0.0.1", 8000, "http://127.0.0.1:8000"),
            ("::1", 8000, "http://[::1]:8000"),
            ("[::1]", 8000, "http://[::1]:8000"),
            ("localhost", 8000, "http://localhost:8000"),
        ],
    )
    def test_resolve_public_url_formats_loopback_hosts(
        self, http_env, host, port, expected
    ):
        assert http_auth.resolve_public_url(host, port) == expected

    def test_resolve_public_url_honours_env_and_strips_trailing_slash(self, http_env):
        http_env.setenv("GARMIN_MCP_PUBLIC_URL", "https://garmin.example.com/")
        assert (
            http_auth.resolve_public_url("0.0.0.0", 8000)
            == "https://garmin.example.com"
        )

    @pytest.mark.parametrize(
        "value",
        [
            "http://garmin.example.com",
            "https://garmin.example.com/path",
            "ftp://garmin.example.com",
            "https://user:pass@garmin.example.com",
            "not-a-url",
        ],
    )
    def test_resolve_public_url_rejects_invalid_values(self, http_env, value):
        http_env.setenv("GARMIN_MCP_PUBLIC_URL", value)
        with pytest.raises(ValueError, match="GARMIN_MCP_PUBLIC_URL"):
            http_auth.resolve_public_url("127.0.0.1", 8000)

    def test_resource_url_per_transport(self):
        assert (
            http_auth.resource_url("https://garmin.example.com", "streamable-http")
            == "https://garmin.example.com/mcp"
        )
        assert (
            http_auth.resource_url("https://garmin.example.com", "sse")
            == "https://garmin.example.com/sse"
        )

    def test_exposure_warning_mentions_users_and_public_url(self):
        warning = http_auth.exposure_warning("0.0.0.0", 8000)
        assert "WARNING: GARMIN_MCP_HOST=0.0.0.0" in warning
        assert "GARMIN_MCP_DATA_DIR" in warning
        assert "GARMIN_MCP_PUBLIC_URL" in warning


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("localhost", True),
        ("::1", True),
        ("[::1]", True),
        ("0.0.0.0", False),
        ("::", False),
        ("192.168.1.10", False),
        ("garmin.internal", False),
    ],
)
def test_is_loopback(host, expected):
    assert http_auth.is_loopback(host) is expected
