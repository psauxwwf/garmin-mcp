"""Exercise the MCP v2 protocol and transport configuration without Garmin."""

import json
from unittest.mock import Mock

import pytest
from mcp.client import Client
from mcp.server import MCPServer

import garmin_mcp
from garmin_mcp import activity_management


@pytest.mark.asyncio
async def test_mcp_v2_lists_and_calls_registered_garmin_tool():
    client = Mock()
    client.get_activities.return_value = [{"activityId": 42}]
    activity_management.configure(client)
    server = MCPServer("Garmin test")
    activity_management.register_tools(garmin_mcp._ToolFilter(server, set(), set()))

    async with Client(server, mode="legacy") as session:
        tools = await session.list_tools()
        tool = next(tool for tool in tools.tools if tool.name == "get_activities")
        assert tool.annotations.read_only_hint is True
        result = await session.call_tool("get_activities", {"start": 0, "limit": 1})

    assert not result.is_error
    assert json.loads(result.content[0].text)["activities"][0]["id"] == 42


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
def test_main_passes_transport_options_to_mcp_v2(monkeypatch, transport, tmp_path):
    calls = []
    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", transport)
    monkeypatch.setenv("GARMIN_MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("GARMIN_MCP_PORT", "9876")
    monkeypatch.setenv("GARMIN_MCP_STATELESS_HTTP", "true")
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("GARMIN_MCP_HTTP_TOKEN", raising=False)
    monkeypatch.delenv("GARMIN_MCP_SSL_CERTFILE", raising=False)
    monkeypatch.delenv("GARMIN_MCP_SSL_KEYFILE", raising=False)
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    monkeypatch.setattr(MCPServer, "run", lambda self, **kwargs: calls.append(kwargs))

    garmin_mcp.main()

    expected = {"transport": transport}
    if transport != "stdio":
        expected.update(host="127.0.0.1", port=9876)
    if transport == "streamable-http":
        expected["stateless_http"] = True
    assert calls == [expected]


@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
def test_main_serves_https_when_certificates_are_configured(
    monkeypatch, transport, tmp_path
):
    calls = []
    monkeypatch.setenv("GARMIN_MCP_TRANSPORT", transport)
    monkeypatch.setenv("GARMIN_MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("GARMIN_MCP_PORT", "9443")
    monkeypatch.setenv("GARMIN_MCP_STATELESS_HTTP", "true")
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GARMIN_MCP_SSL_CERTFILE", "/certs/fullchain.pem")
    monkeypatch.setenv("GARMIN_MCP_SSL_KEYFILE", "/certs/privkey.pem")
    monkeypatch.delenv("GARMIN_MCP_HTTP_TOKEN", raising=False)
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    monkeypatch.setattr(
        MCPServer, "run", lambda self, **kwargs: pytest.fail("plain run() called")
    )

    def capture_tls(app, transport_, host, port, stateless, cert, key):
        calls.append(
            {
                "transport": transport_,
                "host": host,
                "port": port,
                "stateless_http": stateless,
                "cert": cert,
                "key": key,
            }
        )

    monkeypatch.setattr(garmin_mcp, "_run_http_tls", capture_tls)

    garmin_mcp.main()

    assert calls == [
        {
            "transport": transport,
            "host": "127.0.0.1",
            "port": 9443,
            "stateless_http": True,
            "cert": "/certs/fullchain.pem",
            "key": "/certs/privkey.pem",
        }
    ]
