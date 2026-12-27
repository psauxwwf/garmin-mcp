"""HTTP bearer auth via MCP SDK TokenVerifier (#339, multi-user keys)."""

from unittest.mock import Mock

import pytest
from mcp.server import MCPServer as FastMCP
from starlette.testclient import TestClient

import garmin_mcp
from garmin_mcp import activity_management, http_auth, user_clients, users

TOKEN = "s3cret-token"


@pytest.fixture
def http_env(monkeypatch, tmp_path):
    for name in (
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
        "GARMIN_MCP_HTTP_TOKEN",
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


def test_streamable_http_requires_the_token(http_env):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        anonymous = client.post("/mcp", json={})
        wrong_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}x"}
        )
        wrong_scheme = client.post(
            "/mcp", json={}, headers={"Authorization": f"Basic {TOKEN}"}
        )
        with_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
    assert wrong_token.status_code == 401
    assert wrong_scheme.status_code == 401
    # The handshake itself rejects an empty body, but auth let it through.
    assert with_token.status_code != 401
    assert probe.status_code == 200 and probe.text == "ok"
    assert ready.status_code in (200, 503)


def test_sse_requires_the_token(http_env):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "sse")

    with TestClient(app) as client:
        anonymous = client.get("/sse")
        messages = client.post("/messages/", json={})
        with_token = client.post(
            "/messages/", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert anonymous.status_code == 401
    assert messages.status_code == 401
    assert with_token.status_code != 401
    assert probe.status_code == 200
    assert ready.status_code in (200, 503)


@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
def test_probes_stay_open_when_auth_is_configured(http_env, transport):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, transport)

    with TestClient(app) as client:
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert probe.status_code == 200 and probe.text == "ok"
    assert ready.status_code in (200, 503)


def test_without_users_or_token_the_endpoint_is_closed(http_env):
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
def test_first_user_added_after_closed_start_enables_auth(http_env, transport):
    app = _run_main_and_build(http_env, transport)

    with TestClient(app) as client:
        if transport == "streamable-http":
            while_closed = client.post("/mcp", json={})
            alice_key = users.add_user("alice")
            anonymous = client.post("/mcp", json={})
            wrong = client.post(
                "/mcp", json={}, headers={"Authorization": "Bearer nope"}
            )
            good = client.post(
                "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
            )
        else:
            while_closed = client.post("/messages/", json={})
            alice_key = users.add_user("alice")
            anonymous = client.get("/sse")
            wrong = client.get("/sse", headers={"Authorization": "Bearer nope"})
            good = client.post(
                "/messages/",
                json={},
                headers={"Authorization": f"Bearer {alice_key}"},
            )

    assert while_closed.status_code == 401
    assert anonymous.status_code == 401
    assert wrong.status_code == 401
    assert good.status_code != 401


def test_removing_last_user_keeps_auth_enforced(http_env):
    app = _run_main_and_build(http_env, "streamable-http")
    alice_key = users.add_user("alice")

    with TestClient(app) as client:
        with_user = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )
        users.remove_user("alice")
        anonymous = client.post("/mcp", json={})
        stale_key = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )

    assert with_user.status_code != 401
    assert anonymous.status_code == 401
    assert stale_key.status_code == 401


def test_bearer_scheme_is_case_insensitive_and_token_is_not(http_env):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        lower_scheme = client.post(
            "/mcp", json={}, headers={"Authorization": f"bearer {TOKEN}"}
        )
        upper_token = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN.upper()}"}
        )

    assert lower_scheme.status_code != 401
    assert upper_token.status_code == 401


def test_multi_user_keys_are_accepted_and_legacy_token_is_ignored(http_env):
    alice_key = users.add_user("alice")
    bob_key = users.add_user("bob")
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "streamable-http")

    with TestClient(app) as client:
        alice = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )
        bob = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {bob_key}"}
        )
        unknown = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer not-a-key"}
        )
        legacy = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        anonymous = client.post("/mcp", json={})
        probe = client.get("/healthz")
        ready = client.get("/readyz")

    assert alice.status_code != 401
    assert bob.status_code != 401
    assert unknown.status_code == 401
    assert legacy.status_code == 401
    assert anonymous.status_code == 401
    assert probe.status_code == 200
    assert ready.status_code in (200, 503)


def test_multi_user_sse_requires_key(http_env):
    alice_key = users.add_user("alice")
    app = _run_main_and_build(http_env, "sse")

    with TestClient(app) as client:
        anonymous = client.get("/sse")
        messages = client.post("/messages/", json={})
        with_key = client.post(
            "/messages/", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )

    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
    assert messages.status_code == 401
    assert with_key.status_code != 401


def test_warns_when_bound_beyond_loopback_without_auth(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    _run_main_and_build(http_env, "streamable-http")

    err = capsys.readouterr().err
    assert "WARNING: GARMIN_MCP_HOST=0.0.0.0" in err
    assert "GARMIN_MCP_DATA_DIR" in err
    assert "GARMIN_MCP_HTTP_TOKEN" in err


def test_no_warning_on_loopback_or_with_auth_configured(http_env, capsys):
    _run_main_and_build(http_env, "streamable-http")
    assert "WARNING" not in capsys.readouterr().err

    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    _run_main_and_build(http_env, "streamable-http")
    err = capsys.readouterr().err
    assert "WARNING" not in err
    assert "Authorization: Bearer" in err


def test_no_warning_when_users_configured_even_without_legacy_token(http_env, capsys):
    users.add_user("alice")
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    _run_main_and_build(http_env, "streamable-http")

    err = capsys.readouterr().err
    assert "WARNING" not in err
    assert "Authorization: Bearer" in err


def test_hot_add_first_user_on_legacy_http_routes_to_user_client(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "streamable-http")
    proxy = activity_management.garmin_client
    assert isinstance(proxy, user_clients.RoutingGarminProxy)
    assert proxy.manager is not None
    assert proxy.manager.store.snapshot() == {}

    alice_key = users.add_user("alice")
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
        token=alice_key, client_id="alice", subject="alice", scopes=[]
    )
    token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        assert proxy.get_full_name() == "alice"
    finally:
        auth_context_var.reset(token)

    assert len(created) == 1
    assert "alice" in proxy.manager._clients

    with TestClient(app) as client:
        added = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )
        legacy = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        ready = client.get("/readyz")

    assert added.status_code != 401
    assert legacy.status_code == 401
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "mode": "multi-user", "users": 1}
    assert alice_key not in capsys.readouterr().err


def test_key_rotation_and_removal_apply_immediately_to_http_keys(http_env):
    alice_key = users.add_user("alice")
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    app = _run_main_and_build(http_env, "streamable-http")

    rotated_key = users.rotate_key("alice")
    with TestClient(app) as client:
        old = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {alice_key}"}
        )
        new = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {rotated_key}"}
        )
        assert old.status_code == 401
        assert new.status_code != 401

        users.remove_user("alice")
        removed = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {rotated_key}"}
        )
        legacy_again = client.post(
            "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
        )

    assert removed.status_code == 401
    assert legacy_again.status_code != 401


def test_startup_messages_do_not_leak_plaintext_keys(http_env, capsys):
    alice_key = users.add_user("alice")
    _run_main_and_build(http_env, "streamable-http")

    captured = capsys.readouterr()
    assert alice_key not in captured.out
    assert alice_key not in captured.err


def test_stdio_ignores_the_token(http_env, capsys):
    http_env.setenv("GARMIN_MCP_HTTP_TOKEN", TOKEN)
    http_env.setenv("GARMIN_MCP_HOST", "0.0.0.0")
    http_env.setenv("GARMIN_MCP_TRANSPORT", "stdio")
    http_env.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    garmin_mcp.main()

    err = capsys.readouterr().err
    assert "WARNING" not in err
    assert "Authorization" not in err


class TestGarminTokenVerifier:
    async def test_user_key_returns_access_token(self, http_env):
        alice_key = users.add_user("alice")
        verifier = http_auth.GarminTokenVerifier()

        token = await verifier.verify_token(alice_key)

        assert token is not None
        assert token.token == alice_key
        assert token.client_id == "alice"
        assert token.subject == "alice"
        assert token.scopes == []

    async def test_unknown_key_is_rejected(self, http_env):
        users.add_user("alice")
        verifier = http_auth.GarminTokenVerifier()

        assert await verifier.verify_token("unknown") is None

    async def test_hot_reload_add_rotate_remove(self, http_env):
        verifier = http_auth.GarminTokenVerifier()

        alice_key = users.add_user("alice")
        first = await verifier.verify_token(alice_key)
        assert first is not None and first.subject == "alice"

        rotated_key = users.rotate_key("alice")
        assert await verifier.verify_token(alice_key) is None
        rotated = await verifier.verify_token(rotated_key)
        assert rotated is not None and rotated.subject == "alice"

        users.remove_user("alice")
        assert await verifier.verify_token(rotated_key) is None

    async def test_hot_reload_external_rewrite(self, http_env):
        old_key = users.add_user("alice")
        verifier = http_auth.GarminTokenVerifier()
        alice_record = users.get_user("alice")
        assert alice_record is not None

        new_key = "externally-rotated-key"
        users.save_users(
            {
                "alice": {
                    **alice_record,
                    "key_sha256": users.hash_key(new_key),
                }
            }
        )

        # The old key's hash was replaced, so it must be rejected and the new
        # key accepted without recreating the verifier.
        assert await verifier.verify_token(old_key) is None
        token = await verifier.verify_token(new_key)
        assert token is not None and token.subject == "alice"

    async def test_corrupt_users_file_denies_token_instead_of_raising(self, http_env):
        alice_key = users.add_user("alice")
        verifier = http_auth.GarminTokenVerifier()
        assert await verifier.verify_token(alice_key) is not None

        with open(users.get_users_file(), "w", encoding="utf-8") as fh:
            fh.write("{broken")

        assert await verifier.verify_token(alice_key) is None

    async def test_legacy_token_without_users_returns_default(self, http_env):
        verifier = http_auth.GarminTokenVerifier(legacy_token=TOKEN)

        token = await verifier.verify_token(TOKEN)

        assert token is not None
        assert token.token == TOKEN
        assert token.client_id == "default"
        assert token.subject == "default"
        assert token.scopes == []

        assert await verifier.verify_token("wrong") is None
        assert await verifier.verify_token(TOKEN.upper()) is None

    async def test_users_configured_ignore_legacy_token(self, http_env):
        alice_key = users.add_user("alice")
        verifier = http_auth.GarminTokenVerifier(legacy_token=TOKEN)

        assert await verifier.verify_token(TOKEN) is None
        token = await verifier.verify_token(alice_key)
        assert token is not None and token.subject == "alice"

    @pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
    async def test_blank_token_is_rejected(self, http_env, blank):
        verifier = http_auth.GarminTokenVerifier(legacy_token=TOKEN)
        assert await verifier.verify_token(blank) is None

    async def test_no_users_no_legacy_token_rejects_everything(self, http_env):
        verifier = http_auth.GarminTokenVerifier()
        assert await verifier.verify_token(TOKEN) is None

    async def test_hot_added_first_user_is_accepted_by_existing_verifier(
        self, http_env
    ):
        verifier = http_auth.GarminTokenVerifier()
        assert await verifier.verify_token(TOKEN) is None

        alice_key = users.add_user("alice")
        alice = await verifier.verify_token(alice_key)
        assert alice is not None and alice.subject == "alice"

        users.remove_user("alice")
        assert await verifier.verify_token(alice_key) is None


class TestAuthHelpers:
    def test_resolve_http_token_treats_blank_as_unset(self, monkeypatch):
        monkeypatch.setenv("GARMIN_MCP_HTTP_TOKEN", "   ")
        assert http_auth.resolve_http_token() is None
        monkeypatch.setenv("GARMIN_MCP_HTTP_TOKEN", " abc ")
        assert http_auth.resolve_http_token() == "abc"

    def test_auth_is_configured(self, http_env):
        store = users.UserStore()
        assert http_auth.auth_is_configured(store, None) is False
        assert http_auth.auth_is_configured(store, TOKEN) is True

        store = users.UserStore()
        users.add_user("alice")
        assert http_auth.auth_is_configured(store, None) is True

    def test_build_auth_settings_has_no_resource_server_url(self):
        settings = http_auth.build_auth_settings("127.0.0.1", 8000)
        assert str(settings.issuer_url) == "http://127.0.0.1:8000"
        assert settings.resource_server_url is None

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("::1", "http://[::1]:8000"),
            ("[::1]", "http://[::1]:8000"),
            ("0.0.0.0", "http://0.0.0.0:8000"),
            ("garmin.internal", "http://garmin.internal:8000"),
        ],
    )
    def test_build_auth_settings_formats_hosts(self, host, expected):
        settings = http_auth.build_auth_settings(host, 8000)
        assert str(settings.issuer_url) == expected

    def test_exposure_warning_mentions_users_and_legacy_token(self):
        warning = http_auth.exposure_warning("0.0.0.0", 8000)
        assert "WARNING: GARMIN_MCP_HOST=0.0.0.0" in warning
        assert "GARMIN_MCP_DATA_DIR" in warning
        assert "GARMIN_MCP_HTTP_TOKEN" in warning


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
