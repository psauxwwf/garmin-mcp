# Garmin MCP Server - Project Guide

## Overview

This is a Model Context Protocol (MCP) server that connects to Garmin Connect and exposes fitness and health data to Claude and other MCP-compatible clients. The server provides 161 tools organized into 16 functional modules.

## Task Runner

Use the root `Taskfile.yml` as the entry point for development tasks. Run `task --list` for the available commands. `task sync` installs dependencies, `task run` starts the server, `task auth` authenticates, `task test` runs offline tests, `task test:file -- <path>` runs selected tests, and `task typecheck` runs ty. Pass additional arguments after `--`. Run `task test:e2e` only when explicitly requested: it accesses a real account and can modify data.

`task build` uses `Dockerfile.build` and Nuitka to create `dist/garmin-mcp`;
Nuitka builds on all CPU cores (`--jobs=0`, no limit).
`task test:binary` checks its MCP protocol and an offline tool without credentials.
The executable is a Linux onefile bundle, not a fully statically linked binary.
Nuitka's cache is retained by the Docker BuildKit builder between builds, subject
to BuildKit cache cleanup. The runtime `Dockerfile` copies the prebuilt
`dist/garmin-mcp` into `debian:13-slim` (no Python install in the image); run
`task build` before `docker compose build` / `docker compose up --build` with
`docker-compose.yaml`. Compose serves plain HTTP on container port 80,
published on `127.0.0.1:8000`, behind a reverse proxy that terminates TLS;
direct TLS in the container is optional
and disabled by default (`GARMIN_MCP_SSL_CERTFILE`/`GARMIN_MCP_SSL_KEYFILE`,
`./store/certs`); see the certbot command in the `docker-compose.yaml` comment.
`task release VERSION=v1.2.3` publishes the existing Linux binary via GitHub
CLI; verify that it matches the intended commit before publishing.

## Critical: Garmin API Integration

**The integration with Garmin's API is done via the [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) library.**

### When Debugging or Implementing New Tools

**Read the installed version of python-garminconnect in `.venv/lib/python*/site-packages/garminconnect/` first.** Its `api/`, `client/`, and `fit.py` are the source of truth for available methods, signatures, request payloads, and response handling. Upstream examples can describe a newer version than this project uses.

For supplementary examples, consult the python-garminconnect repository:

1. **[example.py](https://github.com/cyberjunky/python-garminconnect/blob/master/example.py)** - Contains examples for many available API endpoints
2. **[demo.py](https://github.com/cyberjunky/python-garminconnect/blob/master/demo.py)** - Comprehensive demo with 100+ API methods organized by category

Check these against the installed library when looking for:
- **Available API endpoints** - Check if a method actually exists in the library
- **Correct method signatures** - Verify parameter names and types
- **Expected output formats** - See what data structure each endpoint returns
- **Method names** - Confirm the exact name of Garmin client methods

### Library Version

Requires `garminconnect[workout]>=0.3.22`; see [uv.lock](uv.lock) for the resolved version.

### Important Note

Not all Garmin Connect API endpoints have corresponding methods in python-garminconnect. Before implementing a new tool:
1. Search the installed library source for the method and read its implementation.
2. Check [example.py](https://github.com/cyberjunky/python-garminconnect/blob/master/example.py) and [demo.py](https://github.com/cyberjunky/python-garminconnect/blob/master/demo.py) for supplementary examples.
3. Verify that any examples apply to the installed, locked version.

If a method doesn't exist in python-garminconnect, you'll need to either:
- Use an alternative method that provides similar data
- Request the feature in the python-garminconnect repository
- Implement a custom API call if absolutely necessary

## Project Structure

```
src/garmin_mcp/
├── __init__.py                 # Main MCP server entry point
├── __main__.py                 # Module entry point
├── activity_analysis.py        # Activity analysis and FIT file parsing
├── activity_management.py      # Activity CRUD operations
├── activity_timeline.py        # Pause-aware, time-weighted FIT resampling
├── auth_cli.py                 # Interactive login CLI (garmin-mcp auth / garmin-mcp-auth)
├── calendar_events.py          # Calendar events and scheduled activities
├── challenges.py               # Challenges and badges
├── courses.py                  # Course management
├── cycling_workout.py          # Offline cycling workout preview
├── data_management.py          # Data upload/download operations
├── devices.py                  # Device information
├── gear_management.py          # Gear tracking
├── health_wellness.py          # Health metrics (steps, HR, sleep, etc.)
├── http_auth.py                # HTTP OAuth settings, public URL/resource helpers
├── oauth.py                    # Built-in OAuth 2.1 provider + /oauth/login page (persisted state)
├── local_time.py               # Local time zone handling for timestamps
├── nutrition.py                # Nutrition and food logging
├── swimming.py                 # Pool swim workout construction
├── tool_annotations.py         # MCP tool behavior annotations
├── tool_profiles.py            # Named subsets of registered tools
├── token_utils.py              # OAuth token management utilities
├── training.py                 # Training and performance metrics
├── user_cli.py                 # `garmin-mcp user ...` CLI (add/list/rotate-password/remove)
├── user_clients.py             # Per-user Garmin client manager and routing proxy
├── user_profile.py             # User account information
├── users.py                    # Multi-user store (users.json, login-password hashes, token dirs)
├── weight_management.py        # Weight and body composition
├── womens_health.py            # Women's health tracking
├── workout_analysis.py         # Workout structure validation and totals
├── workout_builders.py         # Programmatic workout creation
├── workout_templates.py        # Workout template helpers
├── workouts.py                 # Workout management
└── write_errors.py             # Write outcome tracking and retry guidance

tests/
├── unit/                       # Helpers, server configuration, auth, users/CLI, packaging
├── fixtures/                   # Shared mock API responses and captured payloads
├── integration/                # Tool calls with mocked Garmin API
│   ├── test_activity_analysis_tools.py
│   ├── test_activity_management_tools.py
│   ├── test_activity_resampled_stream.py
│   ├── test_calendar_events_tools.py
│   ├── test_challenges_tools.py
│   ├── test_courses_tools.py
│   ├── test_health_wellness_tools.py
│   ├── test_nutrition_tools.py
│   ├── test_other_modules_tools.py
│   ├── test_preview_cycling_workout.py
│   ├── test_schedule_response_ids.py
│   ├── test_swim_analysis_tools.py
│   ├── test_training_tools.py
│   ├── test_workout_builders_tools.py
│   └── test_workouts_tools.py
└── e2e/                        # Live tests; require real credentials and may write
    ├── test_brand_and_micros_live.py
    ├── test_delete_custom_food_live.py
    ├── test_delete_food_log_live.py
    ├── test_nested_workout_target_values_live.py
    ├── test_server_e2e.py
    └── test_upsert_dedup_and_update_merge_live.py
```

## Architecture

### Module Pattern

Each functional module follows this pattern:

```python
# Global client reference (set by main)
garmin_client = None

def configure(client):
    """Configure the module with the Garmin client instance"""
    global garmin_client
    garmin_client = client

def register_tools(app):
    """Register all tools with the MCP server app"""

    @app.tool()
    async def tool_name(param: str) -> str:
        """Tool description"""
        try:
            result = garmin_client.method_name(param)
            if not result:
                return f"No data found."
            return result
        except Exception as e:
            return f"Error: {str(e)}"

    return app
```

### Main Server ([__init__.py](src/garmin_mcp/__init__.py))

The main server uses MCP SDK v2's `MCPServer` and:
1. Initializes the Garmin Connect client
2. Configures all modules with the client instance
3. Registers all tools from each module
4. Handles authentication (including MFA)

Two runtime modes exist:
- **Single-user stdio** (no users needed): one Garmin account from env vars or `GARMINTOKENS`. HTTP transports always use OAuth and start closed (`401`) until a user is configured.
- **Multi-user HTTP** (active when `users.json` in `GARMIN_MCP_DATA_DIR` has users, default data dir `~/.garmin-mcp`): the server embeds an OAuth 2.1 authorization server via the MCP SDK's `AuthSettings` + `auth_server_provider`; `oauth.py` implements the provider, persists clients/hashed tokens in `oauth.json`, and serves the `/oauth/login` page where users sign in with their username and login password (the secret from `garmin-mcp user add`). Access tokens carry the username as `AccessToken.subject`; `user_clients.py` lazily logs in and routes tool calls to that user's Garmin client and token dir. `/readyz` reports `mode: "multi-user"`. `GARMIN_MCP_PUBLIC_URL` sets the OAuth issuer and is required on non-loopback binds.

## Authentication

Garmin credentials are read from environment variables:
- `GARMIN_EMAIL` or `GARMIN_EMAIL_FILE`
- `GARMIN_PASSWORD` or `GARMIN_PASSWORD_FILE`

For accounts with MFA enabled, use the pre-authentication CLI before starting the MCP server:

```bash
garmin-mcp auth              # single-user login (garmin-mcp-auth is an alias)
```

This saves OAuth tokens to `~/.garminconnect` so the MCP server can start without an interactive terminal. Token utilities are in [token_utils.py](src/garmin_mcp/token_utils.py).

For multi-user HTTP, set `GARMIN_MCP_DATA_DIR` (default `~/.garmin-mcp`) and manage users via the CLI:

```bash
export GARMIN_MCP_DATA_DIR=~/.garmin-mcp
garmin-mcp user add alice [--is-cn]   # prints OAuth login password once
garmin-mcp user list
garmin-mcp user rotate-password alice # new OAuth login password
garmin-mcp user remove alice          # also removes tokens
garmin-mcp auth alice [--verify|--diagnose|--force-reauth]
```

`users.json` stores SHA-256 login-password hashes (`0600`), `oauth.json` stores registered OAuth clients and hashed tokens (`0600`), and per-user Garmin tokens live in `users/<name>/garmin_tokens.json` (dir `0700`). The server hot-reloads `users.json` on change; removing a user invalidates their OAuth tokens.

## Development Guidelines

### Adding a New Tool

1. **Check python-garminconnect first**: Read the method in the installed, locked library and verify its signature and payload handling.

2. **Choose the correct module**: Add the tool to the appropriate module based on functionality

3. **Follow the pattern**:
   ```python
   @app.tool()
   async def get_something(param: str) -> str:
       """Clear description of what the tool does

       Args:
           param: Description of parameter
       """
       try:
           result = garmin_client.garminconnect_method(param)
           if not result:
               return f"No data found."
           return result
       except Exception as e:
           return f"Error: {str(e)}"
   ```

4. **Add tests**: Create integration tests in `tests/integration/test_[module]_tools.py`

### Error Handling

All tools should:
- Wrap API calls in try/except blocks
- Return user-friendly error messages
- Handle empty/null responses gracefully

## Testing

Unit and integration tests run offline with mocked Garmin clients. Obtain the current test count with `task test -- --collect-only`.

```bash
# Run the offline suite
task test

# Run specific module tests
task test:file -- tests/integration/test_health_wellness_tools.py -v
```

**End-to-end tests** use the real MCP server and Garmin API. They are deselected by default, require credentials, and can create or delete foods, food logs, and workouts. Run them only when explicitly requested:

```bash
task test:e2e
```

### Multi-user test coverage

Keep these tests updated when changing users, CLI or HTTP auth:

- `tests/unit/test_users.py` — user store: add/list/rotate/remove, hashed keys, file permissions, username validation, corrupt/missing `users.json`, `mtime` hot-reload.
- `tests/unit/test_user_cli.py` — `garmin-mcp user ...` dispatch, `garmin-mcp auth <name>` token path/`is_cn`, unknown user, single-user `auth` without name.
- `tests/unit/test_user_clients.py` — per-subject client routing, default client without token, caching, uncached login errors, per-user locks.
- `tests/unit/test_http_bearer_token.py` — OAuth metadata, `401`/`WWW-Authenticate`, full DCR + login + PKCE token flow, open `/healthz` and `/readyz`, startup warnings.
- `tests/unit/test_oauth_provider.py` — provider persistence, hashed token storage, refresh rotation/revocation, login errors, user removal.
- `tests/oauth_helpers.py` — shared helpers for driving the OAuth flow in tests.
- Integration tests cover HTTP requests with multiple users and isolated Garmin clients.

Isolate `GARMIN_MCP_DATA_DIR` with `tmp_path` in tests that touch the user store.

### Test Structure

Each tool should have at least two tests:
1. **Success case**: Verify the tool works with expected data
2. **Exception case**: Verify error handling when the API fails

Example:
```python
async def test_tool_success(app_with_module, mock_garmin_client):
    """Test tool with valid response"""
    mock_garmin_client.method.return_value = {"data": "value"}
    result = await call_tool(app_with_module, "tool_name", {"param": "value"})
    assert "value" in result

async def test_tool_exception(app_with_module, mock_garmin_client):
    """Test tool when API raises exception"""
    mock_garmin_client.method.side_effect = Exception("API Error")
    result = await call_tool(app_with_module, "tool_name", {"param": "value"})
    assert "Error" in result
```

## Running the Server

### With MCP Inspector (for testing)

```bash
npx @modelcontextprotocol/inspector uv run garmin-mcp
```

### With Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "uvx",
      "args": [
        "--python", "3.13",
        "--from", "git+https://github.com/Taxuspt/garmin_mcp",
        "garmin-mcp"
      ],
      "env": {
        "GARMIN_EMAIL": "YOUR_GARMIN_EMAIL",
        "GARMIN_PASSWORD": "YOUR_GARMIN_PASSWORD"
      }
    }
  }
}
```

## Common Patterns

### Date Parameters

Many tools accept dates in `YYYY-MM-DD` format:
```python
async def get_data(date: str) -> str:
    """Get data for a specific date

    Args:
        date: Date in YYYY-MM-DD format
    """
```

### Activity IDs

Activity IDs are typically large integers (e.g., `12345678901`):
```python
async def get_activity_detail(activity_id: int) -> str:
```

### Return Types

All tools return `str` (MCP requirement). Complex objects are returned as JSON strings.

## Troubleshooting

### Method doesn't exist in garminconnect

Search the installed library source first. Examples in the upstream repository may target a different version and do not list every method.

### Unexpected output format

Read the installed method's response handling and check captured fixtures. The Garmin API can return different structures than expected; a mocked reproduction verifies local handling without contacting Garmin.

### Authentication issues

For MFA accounts, run `garmin-mcp auth` (or `garmin-mcp-auth`) first to pre-authenticate and save tokens. In multi-user mode run `garmin-mcp auth <name>` with the server's `GARMIN_MCP_DATA_DIR`.

Check logs at:
- macOS: `~/Library/Logs/Claude/mcp-server-garmin.log`
- Windows: `%APPDATA%\Claude\logs\mcp-server-garmin.log`

## Key Dependencies

- Python `>=3.13`
- `garminconnect[workout]>=0.3.22` - Garmin Connect API wrapper
- `mcp>=2.4.1,<3` - Model Context Protocol SDK
- `fitparse>=1.2.0` - FIT file parsing for activity analysis
- `requests>=2.34.2` - HTTP client
- `ty>=1.5.0` - development type checker; existing findings remain

## Resources

- [python-garminconnect GitHub](https://github.com/cyberjunky/python-garminconnect)
- [example.py - API examples](https://github.com/cyberjunky/python-garminconnect/blob/master/example.py)
- [demo.py - Comprehensive API demo](https://github.com/cyberjunky/python-garminconnect/blob/master/demo.py)
- [MCP Documentation](https://modelcontextprotocol.io/)
