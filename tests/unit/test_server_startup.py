"""Startup smoke tests for the packaged MCP server."""

import asyncio
import threading
from unittest.mock import Mock

import garmin_mcp
import pytest
from mcp.server import MCPServer as FastMCP
from starlette.testclient import TestClient

from garmin_mcp import activity_management, user_clients, users


@pytest.fixture(autouse=True)
def _isolate_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "garmin-mcp-data"))


def test_main_registers_tools_and_starts_stdio(monkeypatch):
    """Run main() without real Garmin auth and stop before entering the server loop."""
    run_calls = []

    monkeypatch.delenv("GARMIN_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("GARMIN_MCP_HOST", raising=False)
    monkeypatch.delenv("GARMIN_MCP_PORT", raising=False)
    monkeypatch.delenv("GARMIN_ENABLED_TOOLS", raising=False)
    monkeypatch.delenv("GARMIN_DISABLED_TOOLS", raising=False)
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())

    def capture_run(self, **kwargs):
        tools = asyncio.run(self.list_tools())
        run_calls.append(
            {
                "transport": kwargs.get("transport"),
                "tool_count": len(tools),
                "tool_names": [tool.name for tool in tools],
                "tools": {tool.name: tool for tool in tools},
            }
        )

    monkeypatch.setattr(FastMCP, "run", capture_run)

    garmin_mcp.main()

    assert run_calls
    assert run_calls[0]["transport"] == "stdio"
    assert run_calls[0]["tool_count"] >= 10
    assert "get_devices" in run_calls[0]["tool_names"]
    assert "get_workouts" in run_calls[0]["tool_names"]

    tools = run_calls[0]["tools"]
    assert tools["get_devices"].annotations.read_only_hint is True
    assert tools["create_run_workout"].annotations.destructive_hint is False
    assert tools["delete_workout"].annotations.destructive_hint is True
    assert tools["schedule_workout"].annotations.idempotent_hint is True
    assert tools["set_fit_download_dir"].annotations.open_world_hint is False


def test_main_rejects_malformed_allowlist_before_garmin_initialization(
    monkeypatch, capsys
):
    init_api = Mock()
    monkeypatch.setenv("GARMIN_ENABLED_TOOLS", ",,  ,")
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)
    monkeypatch.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    with pytest.raises(SystemExit) as exc_info:
        garmin_mcp.main()

    assert exc_info.value.code == 1
    assert (
        "Invalid GARMIN_ENABLED_TOOLS: expected at least one tool name"
        in capsys.readouterr().err
    )
    init_api.assert_not_called()


def test_main_starts_server_before_garmin_login_completes(monkeypatch):
    """app.run() must not wait on Garmin login to finish (issue #255).

    slow_init_api() blocks until the test releases it. If main() still
    called init_api() synchronously before app.run(), this test would fail
    with the assertion message below instead of hanging forever, because
    the release only happens *after* main() has already returned.
    """
    import threading

    monkeypatch.delenv("GARMIN_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("GARMIN_MCP_HOST", raising=False)
    monkeypatch.delenv("GARMIN_MCP_PORT", raising=False)

    login_release = threading.Event()

    def slow_init_api(_email, _password):
        released = login_release.wait(2)
        assert released, "login must not need to finish before app.run() is called"
        return Mock()

    monkeypatch.setattr(garmin_mcp, "init_api", slow_init_api)

    reached_run = threading.Event()

    def capture_run(self, **kwargs):
        reached_run.set()

    monkeypatch.setattr(FastMCP, "run", capture_run)

    try:
        garmin_mcp.main()
        assert reached_run.is_set()
    finally:
        login_release.set()


def test_main_applies_tool_profile(monkeypatch, capsys):
    """GARMIN_TOOL_PROFILE=minimal registers exactly the minimal set."""
    from garmin_mcp.tool_profiles import TOOL_PROFILES

    run_calls = []
    monkeypatch.delenv("GARMIN_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("GARMIN_ENABLED_TOOLS", raising=False)
    monkeypatch.delenv("GARMIN_DISABLED_TOOLS", raising=False)
    monkeypatch.setenv("GARMIN_TOOL_PROFILE", "minimal")
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())

    def capture_run(self, **kwargs):
        tools = asyncio.run(self.list_tools())
        run_calls.append({tool.name for tool in tools})

    monkeypatch.setattr(FastMCP, "run", capture_run)

    garmin_mcp.main()

    assert run_calls[0] == TOOL_PROFILES["minimal"]
    assert "Tool profile: minimal (" in capsys.readouterr().err


def test_main_profile_composes_with_allow_and_deny_lists(monkeypatch):
    from garmin_mcp.tool_profiles import TOOL_PROFILES

    run_calls = []
    monkeypatch.delenv("GARMIN_MCP_TRANSPORT", raising=False)
    monkeypatch.setenv("GARMIN_TOOL_PROFILE", "nutrition")
    monkeypatch.setenv("GARMIN_ENABLED_TOOLS", "get_activities")
    monkeypatch.setenv("GARMIN_DISABLED_TOOLS", "delete_food_log,delete_custom_food")
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    monkeypatch.setattr(
        FastMCP,
        "run",
        lambda self, **kwargs: run_calls.append(
            {t.name for t in asyncio.run(self.list_tools())}
        ),
    )

    garmin_mcp.main()

    expected = (TOOL_PROFILES["nutrition"] | {"get_activities"}) - {
        "delete_food_log",
        "delete_custom_food",
    }
    assert run_calls[0] == expected


def test_main_rejects_unknown_tool_profile_before_garmin_initialization(
    monkeypatch, capsys
):
    init_api = Mock()
    monkeypatch.setenv("GARMIN_TOOL_PROFILE", "helth")
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)
    monkeypatch.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    with pytest.raises(SystemExit) as exc_info:
        garmin_mcp.main()

    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert "Unknown GARMIN_TOOL_PROFILE 'helth'" in err
    assert "Known profiles:" in err
    init_api.assert_not_called()


def _http_env(monkeypatch, transport="streamable-http"):
    for name in (
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
        "GARMIN_MCP_PUBLIC_URL",
        "GARMIN_MCP_STATELESS_HTTP",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", transport)


def test_main_multi_user_http_skips_env_login_and_reports_users(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "multi"))
    users.add_user("alice")
    users.add_user("bob", is_cn=True)
    _http_env(monkeypatch)
    # Legacy credential env is ignored in multi-user mode, even if malformed.
    monkeypatch.setenv("GARMIN_EMAIL", "legacy@example.com")
    monkeypatch.setenv("GARMIN_EMAIL_FILE", str(tmp_path / "missing-email"))
    init_api = Mock()
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)
    built = {}

    def capture_run(self, **kwargs):
        built["app"] = self.streamable_http_app()

    monkeypatch.setattr(FastMCP, "run", capture_run)

    garmin_mcp.main()

    init_api.assert_not_called()
    proxy = activity_management.garmin_client
    assert isinstance(proxy, user_clients.RoutingGarminProxy)
    assert proxy.manager is not None
    assert proxy.manager.store.snapshot().keys() == {"alice", "bob"}

    with TestClient(built["app"]) as client:
        health = client.get("/healthz")
        ready = client.get("/readyz")

    assert health.status_code == 200 and health.text == "ok"
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "mode": "multi-user",
        "users": 2,
    }
    err = capsys.readouterr().err
    assert "Multi-user HTTP mode" in err
    assert "OAuth issuer" in err
    assert "oauth/login" in err


def test_main_legacy_http_keeps_login_readiness_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "empty"))
    _http_env(monkeypatch)
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    built = {}

    def capture_run(self, **kwargs):
        built["app"] = self.streamable_http_app()

    monkeypatch.setattr(FastMCP, "run", capture_run)

    garmin_mcp.main()

    proxy = activity_management.garmin_client
    assert isinstance(proxy, user_clients.RoutingGarminProxy)
    # HTTP transports always have a manager so a hot-added user routes to its
    # own client; with no users the legacy login/readiness payload is unchanged.
    assert proxy.manager is not None
    with TestClient(built["app"]) as client:
        ready = client.get("/readyz")
    assert ready.status_code in (200, 503)
    body = ready.json()
    assert set(body) == {"status"}
    assert body["status"] in ("pending", "ready", "failed")


def test_main_stdio_keeps_legacy_login_even_with_users(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "users"))
    users.add_user("alice")
    for name in (
        "GARMIN_MCP_TRANSPORT",
        "GARMIN_MCP_HOST",
        "GARMIN_MCP_PORT",
        "GARMIN_MCP_PUBLIC_URL",
        "GARMIN_MCP_STATELESS_HTTP",
    ):
        monkeypatch.delenv(name, raising=False)
    called = threading.Event()

    def fake_init_api(_email, _password):
        called.set()
        return Mock()

    monkeypatch.setattr(garmin_mcp, "init_api", fake_init_api)
    monkeypatch.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    garmin_mcp.main()

    assert called.wait(5), "stdio must still start the legacy env login"
    assert activity_management.garmin_client.manager is None


def test_main_exits_on_malformed_users_file(monkeypatch, tmp_path, capsys):
    data_dir = tmp_path / "broken-startup"
    data_dir.mkdir()
    (data_dir / "users.json").write_text("{broken")
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(data_dir))
    _http_env(monkeypatch)
    init_api = Mock()
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)
    monkeypatch.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    with pytest.raises(SystemExit) as exc_info:
        garmin_mcp.main()

    assert exc_info.value.code == 1
    assert "Invalid JSON" in capsys.readouterr().err
    init_api.assert_not_called()


def test_multi_user_readiness_reports_error_for_broken_users_file(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "broken"))
    users.add_user("alice")
    store = users.UserStore()
    broken = tmp_path / "broken" / "users.json"
    broken.write_text("{broken")

    status_code, body = garmin_mcp._multi_user_readiness(store)

    assert status_code == 503
    assert body["status"] == "failed"
    assert body["mode"] == "multi-user"
    assert "Invalid JSON" in body["error"]
