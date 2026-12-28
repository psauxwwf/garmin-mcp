"""Unit tests for the built-in OAuth provider and its persisted state."""

import hashlib
import json
import stat
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from garmin_mcp import oauth, users

ISSUER = "http://127.0.0.1:8000"
RESOURCE = "http://127.0.0.1:8000/mcp"
REDIRECT_URI = "http://127.0.0.1:9999/callback"


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    path = tmp_path / "data"
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(path))
    return path


@pytest.fixture
def clock():
    state = {"now": 1_000_000.0}

    def now():
        return state["now"]

    now.state = state
    return now


def _provider(clock=None, **kwargs):
    store = users.UserStore()
    return oauth.GarminOAuthProvider(
        store,
        issuer_url=ISSUER,
        resource_url=RESOURCE,
        state_path=oauth.get_state_file(),
        clock=clock,
        **kwargs,
    )


def _client(client_id="client-1", *, name="Test Client"):
    return OAuthClientInformationFull(
        client_id=client_id,
        redirect_uris=[AnyUrl(REDIRECT_URI)],
        client_name=name,
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope="mcp",
    )


def _params(*, resource=RESOURCE, state="client-state", challenge="challenge"):
    return AuthorizationParams(
        state=state,
        scopes=["mcp"],
        code_challenge=challenge,
        redirect_uri=AnyUrl(REDIRECT_URI),
        redirect_uri_provided_explicitly=True,
        resource=resource,
    )


def _request_id(url: str) -> str:
    parsed = urlparse(url)
    assert parsed.path == oauth.LOGIN_PATH
    return parse_qs(parsed.query)["request_id"][0]


async def _authorize(provider, client, password, **kwargs):
    await provider.register_client(client)
    login_url = await provider.authorize(client, _params(**kwargs))
    request_id = _request_id(login_url)
    redirect = provider.complete_authorization(request_id, "alice", password)
    parsed = urlparse(redirect)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == REDIRECT_URI
    return redirect, parse_qs(parsed.query)["code"][0]


async def _exchange(provider, client, code):
    auth_code = await provider.load_authorization_code(client, code)
    assert auth_code is not None
    return await provider.exchange_authorization_code(client, auth_code)


async def test_oauth_state_is_private_and_tokens_are_hashed(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    redirect, code = await _authorize(provider, client, alice_password)
    assert "iss=" in redirect
    tokens = await _exchange(provider, client, code)

    state_path = data_dir / "oauth.json"
    mode = stat.S_IMODE(state_path.stat().st_mode)
    assert mode == 0o600
    raw = state_path.read_text()
    state = json.loads(raw)
    assert state["version"] == oauth.STATE_VERSION
    assert client.client_id in state["clients"]
    assert code not in raw
    assert tokens.access_token not in raw
    assert tokens.refresh_token not in raw

    def digest(value):
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    assert digest(tokens.access_token) in state["access_tokens"]
    assert digest(tokens.refresh_token) in state["refresh_tokens"]
    assert state["authorization_codes"] == {}


async def test_clients_and_tokens_persist_across_restarts(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(provider, client, alice_password)
    tokens = await _exchange(provider, client, code)

    reloaded = _provider(clock)
    stored_client = await reloaded.get_client(client.client_id)
    assert stored_client is not None
    assert stored_client.client_name == "Test Client"
    access = await reloaded.load_access_token(tokens.access_token)
    assert access is not None
    assert access.subject == "alice"
    assert access.resource == RESOURCE
    refresh = await reloaded.load_refresh_token(client, tokens.refresh_token)
    assert refresh is not None
    assert refresh.subject == "alice"


async def test_authorization_code_is_single_use(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(provider, client, alice_password)
    auth_code = await provider.load_authorization_code(client, code)
    assert auth_code is not None
    await provider.exchange_authorization_code(client, auth_code)
    with pytest.raises(TokenError) as exc:
        await provider.exchange_authorization_code(client, auth_code)
    assert exc.value.error == "invalid_grant"


async def test_refresh_token_rotates_and_revoke_removes_grant(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(provider, client, alice_password)
    first = await _exchange(provider, client, code)

    first_refresh = await provider.load_refresh_token(client, first.refresh_token)
    assert first_refresh is not None
    second = await provider.exchange_refresh_token(client, first_refresh, ["mcp"])
    assert second.refresh_token != first.refresh_token
    assert second.access_token != first.access_token
    assert await provider.load_refresh_token(client, first.refresh_token) is None
    assert (await provider.load_access_token(second.access_token)).subject == "alice"

    second_access = await provider.load_access_token(second.access_token)
    assert second_access is not None
    await provider.revoke_token(second_access)
    assert await provider.load_access_token(second.access_token) is None
    assert await provider.load_refresh_token(client, second.refresh_token) is None


async def test_user_removal_invalidates_access_and_refresh_tokens(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(provider, client, alice_password)
    tokens = await _exchange(provider, client, code)
    assert await provider.load_access_token(tokens.access_token) is not None

    users.remove_user("alice")
    assert await provider.load_access_token(tokens.access_token) is None
    assert await provider.load_refresh_token(client, tokens.refresh_token) is None


async def test_user_removed_between_login_and_code_exchange(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(provider, client, alice_password)
    users.remove_user("alice")
    with pytest.raises(TokenError) as exc:
        await _exchange(provider, client, code)
    assert exc.value.error == "invalid_grant"


async def test_login_errors_keep_pending_request_for_retry(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    await provider.register_client(client)
    request_id = _request_id(await provider.authorize(client, _params()))

    with pytest.raises(oauth.LoginError):
        provider.complete_authorization(request_id, "alice", "wrong")
    with pytest.raises(oauth.LoginError):
        provider.complete_authorization(request_id, "bob", alice_password)
    redirect = provider.complete_authorization(request_id, "alice", alice_password)
    assert "code=" in redirect
    with pytest.raises(oauth.PendingAuthorizationExpired):
        provider.complete_authorization(request_id, "alice", alice_password)


async def test_pending_login_and_tokens_expire(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    await provider.register_client(client)
    request_id = _request_id(await provider.authorize(client, _params()))
    clock.state["now"] += oauth.PENDING_LOGIN_TTL + 1
    assert provider.pending_login(request_id) is None
    with pytest.raises(oauth.PendingAuthorizationExpired):
        provider.complete_authorization(request_id, "alice", alice_password)

    _, code = await _authorize(provider, client, alice_password)
    clock.state["now"] += oauth.AUTHORIZATION_CODE_TTL + 1
    with pytest.raises(TokenError):
        await _exchange(provider, client, code)

    _, code = await _authorize(provider, client, alice_password)
    tokens = await _exchange(provider, client, code)
    clock.state["now"] += oauth.ACCESS_TOKEN_TTL + 1
    assert await provider.load_access_token(tokens.access_token) is None


async def test_authorize_rejects_unknown_resource(data_dir, clock):
    users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    await provider.register_client(client)
    with pytest.raises(AuthorizeError) as exc:
        await provider.authorize(
            client, _params(resource="http://127.0.0.1:8000/other")
        )
    assert exc.value.error == "invalid_target"


async def test_authorize_accepts_equivalent_resource_url(data_dir, clock):
    alice_password = users.add_user("alice")
    provider = _provider(clock)
    client = _client()
    _, code = await _authorize(
        provider,
        client,
        alice_password,
        resource="HTTP://127.0.0.1:8000/mcp/",
    )
    tokens = await _exchange(provider, client, code)
    access = await provider.load_access_token(tokens.access_token)
    assert access is not None
    assert access.resource == RESOURCE


def test_corrupt_or_unsupported_state_fails_clearly(data_dir):
    state_path = data_dir / "oauth.json"
    data_dir.mkdir(parents=True)
    state_path.write_text("{not json")
    with pytest.raises(ValueError, match="Invalid JSON"):
        _provider()

    state_path.write_text(json.dumps({"version": 99}))
    with pytest.raises(ValueError, match="Invalid OAuth state"):
        _provider()


def test_login_page_escapes_client_name():
    html = oauth._login_page_html(
        request_id='r"id<',
        client_name="<script>alert(1)</script>",
        username='alice"',
        error="<b>bad</b>",
    )
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert 'value="alice&quot;"' in html
    assert "&lt;b&gt;bad&lt;/b&gt;" in html
