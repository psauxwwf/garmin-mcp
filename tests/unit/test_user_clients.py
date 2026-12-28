"""Unit tests for per-user Garmin clients and request routing."""

import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

import garmin_mcp
from garmin_mcp import user_clients, users
from garmin_mcp.user_clients import (
    RoutingGarminProxy,
    UserClientManager,
    get_current_subject,
)


@contextmanager
def _authenticated_as(subject):
    access_token = AccessToken(
        token="k",
        client_id=subject,
        subject=subject,
        scopes=[],
    )
    token = auth_context_var.set(AuthenticatedUser(access_token))
    try:
        yield
    finally:
        auth_context_var.reset(token)


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    path = tmp_path / "data"
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(path))
    return path


class FakeClient:
    def __init__(self, name="client", is_cn=False):
        self.name = name
        self.is_cn = is_cn
        self.login = Mock(return_value=(None, None))
        self.get_activities = Mock(return_value=[name])
        self.client = SimpleNamespace(
            connectapi=Mock(return_value={"ok": name}),
            put=Mock(return_value={"ok": name}),
        )

    def get_full_name(self):
        return self.name


def _factory(created):
    def make(username, is_cn):
        client = FakeClient(username, is_cn)
        created.append(client)
        return client

    return make


class TestGetCurrentSubject:
    def test_none_without_auth_context(self):
        assert get_current_subject() is None

    def test_returns_authenticated_subject(self):
        with _authenticated_as("alice"):
            assert get_current_subject() == "alice"

    def test_returns_default_subject(self):
        with _authenticated_as("default"):
            assert get_current_subject() == "default"

    def test_none_when_token_has_no_subject(self):
        access_token = AccessToken(
            token="k",
            client_id="client",
            subject=None,
            scopes=[],
        )
        token = auth_context_var.set(AuthenticatedUser(access_token))
        try:
            assert get_current_subject() is None
        finally:
            auth_context_var.reset(token)

    @pytest.mark.asyncio
    async def test_propagates_through_off_event_loop_tool_wrapper(self):
        @garmin_mcp._off_event_loop
        async def handler():
            return get_current_subject()

        with _authenticated_as("alice"):
            assert await handler() == "alice"


class TestRoutingGarminProxy:
    def test_routes_subjects_to_per_user_clients_and_falls_back_to_default(
        self, data_dir
    ):
        users.add_user("alice")
        users.add_user("bob")
        store = users.UserStore()
        created = []
        manager = UserClientManager(
            store,
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        default = FakeClient("legacy")
        routing = RoutingGarminProxy(default_client=default, manager=manager)

        with _authenticated_as("alice"):
            assert routing.get_full_name() == "alice"
        with _authenticated_as("bob"):
            assert routing.get_full_name() == "bob"
        assert routing.get_full_name() == "legacy"
        with _authenticated_as("default"):
            assert routing.get_full_name() == "legacy"

        assert sorted(client.name for client in created) == ["alice", "bob"]

    def test_routes_each_request_independently(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")
        store = users.UserStore()
        manager = UserClientManager(
            store,
            client_factory=_factory([]),
            proxy_factory=lambda client: client,
        )
        routing = RoutingGarminProxy(
            default_client=FakeClient("legacy"), manager=manager
        )

        with _authenticated_as("alice"):
            assert routing.get_activities() == ["alice"]
        with _authenticated_as("bob"):
            assert routing.get_activities() == ["bob"]
        with _authenticated_as("alice"):
            assert routing.get_activities() == ["alice"]
        assert routing.get_activities() is not None

    def test_real_subject_without_manager_is_a_clear_error(self):
        routing = RoutingGarminProxy(default_client=FakeClient("legacy"))
        with _authenticated_as("alice"):
            with pytest.raises(RuntimeError, match="No Garmin client manager"):
                routing.get_full_name()

    def test_default_client_keeps_proxy_translation_and_client_access(self):
        http_client = SimpleNamespace(
            connectapi=Mock(return_value={"ok": True}),
            put=Mock(
                side_effect=GarminConnectConnectionError("API Error 401 - expired")
            ),
        )
        default = SimpleNamespace(
            client=http_client,
            get_activities=Mock(side_effect=GarminConnectTooManyRequestsError("429")),
        )
        routing = RoutingGarminProxy(default_client=default)

        assert routing.client.connectapi("/x") == {"ok": True}
        with pytest.raises(GarminConnectTooManyRequestsError, match="rate limit hit"):
            routing.get_activities()
        with pytest.raises(GarminConnectConnectionError, match="garmin-mcp-auth"):
            routing.client.put("connectapi", "/x", json={})

    def test_routing_proxy_exposes_per_user_client_attribute(self, data_dir):
        users.add_user("alice")
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory([]),
            proxy_factory=lambda client: client,
        )
        routing = RoutingGarminProxy(
            default_client=FakeClient("legacy"), manager=manager
        )

        with _authenticated_as("alice"):
            assert routing.client.connectapi("/x") == {"ok": "alice"}
        assert routing.client.connectapi("/x") == {"ok": "legacy"}

    def test_can_accept_manager_as_single_argument(self, data_dir):
        users.add_user("alice")
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory([]),
            proxy_factory=lambda client: client,
        )
        routing = RoutingGarminProxy(manager)
        with _authenticated_as("alice"):
            assert routing.get_full_name() == "alice"


class TestUserClientManager:
    def test_creates_logs_in_with_tokenstore_and_caches(self, data_dir):
        users.add_user("alice")
        store = users.UserStore()
        created = []
        manager = UserClientManager(
            store,
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )

        first = manager.get_client("alice")
        second = manager.get_client("alice")

        assert first is second
        assert len(created) == 1
        created[0].login.assert_called_once_with(
            tokenstore=users.user_token_path("alice")
        )

    def test_default_factory_uses_garmin_is_cn_and_login_keyword(
        self, data_dir, monkeypatch
    ):
        users.add_user("china", is_cn=True)
        instances = []

        class FakeGarmin:
            def __init__(self, is_cn=False):
                self.is_cn = is_cn
                self.login = Mock(return_value=(None, None))
                instances.append(self)

        monkeypatch.setattr(user_clients, "Garmin", FakeGarmin)
        manager = UserClientManager(users.UserStore())

        manager.get_client("china")

        assert len(instances) == 1
        assert instances[0].is_cn is True
        instances[0].login.assert_called_once_with(
            tokenstore=users.user_token_path("china")
        )

    def test_separate_users_do_not_block_each_other(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")
        alice_started = threading.Event()
        alice_release = threading.Event()

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            if username == "alice":

                def slow_login(tokenstore=None):
                    alice_started.set()
                    alice_release.wait(5)
                    return (None, None)

                client.login = slow_login
            return client

        manager = UserClientManager(
            users.UserStore(),
            client_factory=factory,
            proxy_factory=lambda client: client,
        )

        alice_result = {}
        thread = threading.Thread(
            target=lambda: alice_result.setdefault(
                "client", manager.get_client("alice")
            )
        )
        thread.start()
        try:
            assert alice_started.wait(5), "alice login did not start"
            bob = manager.get_client("bob")
            assert bob.name == "bob"
            assert thread.is_alive(), "alice login should still be in progress"
        finally:
            alice_release.set()
            thread.join(5)
        assert not thread.is_alive()
        assert alice_result["client"].name == "alice"

    def test_concurrent_requests_create_only_one_client_per_user(self, data_dir):
        users.add_user("alice")
        created = []
        login_started = threading.Event()
        release_login = threading.Event()
        created_lock = threading.Lock()

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)

            def slow_login(tokenstore=None):
                login_started.set()
                release_login.wait(5)
                return (None, None)

            client.login = slow_login
            with created_lock:
                created.append(client)
            return client

        manager = UserClientManager(
            users.UserStore(),
            client_factory=factory,
            proxy_factory=lambda client: client,
        )
        results = []
        results_lock = threading.Lock()

        def worker():
            client = manager.get_client("alice")
            with results_lock:
                results.append(client)

        first = threading.Thread(target=worker)
        second = threading.Thread(target=worker)
        first.start()
        try:
            assert login_started.wait(5)
            second.start()
            time.sleep(0.05)
        finally:
            release_login.set()
            first.join(5)
            second.join(5)

        assert len(created) == 1
        assert len(results) == 2
        assert results[0] is results[1]

    def test_login_failure_is_not_cached_and_retry_succeeds(self, data_dir):
        users.add_user("alice")
        created = []

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            if not created:
                client.login.side_effect = GarminConnectAuthenticationError(
                    "Username and password are required"
                )
            created.append(client)
            return client

        manager = UserClientManager(
            users.UserStore(),
            client_factory=factory,
            proxy_factory=lambda client: client,
        )

        with pytest.raises(RuntimeError) as exc:
            manager.get_client("alice")
        message = str(exc.value)
        assert "garmin-mcp auth alice" in message
        assert "garmin-mcp-auth" not in message
        assert users.user_token_path("alice") in message
        assert "Username and password are required" in message
        assert len(created) == 1

        client = manager.get_client("alice")
        assert client is created[-1]
        assert manager.get_client("alice") is client
        assert len(created) == 2

    def test_invalid_token_file_error_is_user_aware(self, data_dir):
        users.add_user("alice")
        token_file = data_dir / "users" / "alice" / "garmin_tokens.json"
        token_file.write_text("{}")

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            client.login.side_effect = GarminConnectAuthenticationError("bad tokens")
            return client

        manager = UserClientManager(
            users.UserStore(),
            client_factory=factory,
            proxy_factory=lambda client: client,
        )

        with pytest.raises(RuntimeError) as exc:
            manager.get_client("alice")
        message = str(exc.value)
        assert "tokens in" in message
        assert "bad tokens" in message
        assert "garmin-mcp auth alice" in message
        assert "garmin-mcp-auth" not in message

    def test_unknown_user_raises_clear_error(self, data_dir):
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory([]),
            proxy_factory=lambda client: client,
        )
        with pytest.raises(ValueError, match="Unknown user: ghost"):
            manager.get_client("ghost")

    def test_removed_user_is_invalidated_on_hot_reload(self, data_dir):
        users.add_user("alice")
        created = []
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        first = manager.get_client("alice")

        users.remove_user("alice")
        with pytest.raises(ValueError, match="Unknown user: alice"):
            manager.get_client("alice")

        users.add_user("alice")
        second = manager.get_client("alice")
        assert second is not first
        assert len(created) == 2

    def test_removed_and_readded_user_between_lookups_gets_a_new_client(self, data_dir):
        users.add_user("alice")
        created = []
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        first = manager.get_client("alice")

        users.remove_user("alice")
        users.add_user("alice")

        second = manager.get_client("alice")
        assert second is not first
        assert len(created) == 2

    def test_other_user_removal_prunes_cache_without_dropping_alice(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")
        created = []
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        alice = manager.get_client("alice")
        bob = manager.get_client("bob")

        users.remove_user("bob")

        assert manager.get_client("alice") is alice
        assert "bob" not in manager._clients
        assert manager._clients["alice"].proxy is alice
        with pytest.raises(ValueError, match="Unknown user: bob"):
            manager.get_client("bob")
        assert len(created) == 2

    def test_key_rotation_keeps_the_cached_client(self, data_dir):
        users.add_user("alice")
        created = []
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        first = manager.get_client("alice")

        users.rotate_password("alice")

        assert manager.get_client("alice") is first
        assert len(created) == 1

    def test_invalidate_one_or_all(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")
        created = []
        manager = UserClientManager(
            users.UserStore(),
            client_factory=_factory(created),
            proxy_factory=lambda client: client,
        )
        alice = manager.get_client("alice")
        bob = manager.get_client("bob")

        manager.invalidate("alice")
        new_alice = manager.get_client("alice")
        assert new_alice is not alice
        assert manager.get_client("bob") is bob

        manager.invalidate()
        assert manager.get_client("alice") is not new_alice
        assert manager.get_client("bob") is not bob
        assert len(created) == 5

    def test_proxy_translates_errors_with_user_specific_auth_hint(self, data_dir):
        users.add_user("alice")

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            client.get_activities.side_effect = GarminConnectAuthenticationError(
                "expired"
            )
            return client

        manager = UserClientManager(users.UserStore(), client_factory=factory)
        proxy = manager.get_client("alice")

        with pytest.raises(GarminConnectAuthenticationError) as exc:
            proxy.get_activities()
        message = str(exc.value)
        assert message.startswith("Garmin authentication failed: expired.")
        assert "garmin-mcp auth alice" in message
        assert "garmin-mcp-auth" not in message

    def test_proxy_translates_rate_limit_errors(self, data_dir):
        users.add_user("alice")

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            client.get_activities.side_effect = GarminConnectTooManyRequestsError("429")
            return client

        manager = UserClientManager(users.UserStore(), client_factory=factory)
        proxy = manager.get_client("alice")

        with pytest.raises(GarminConnectTooManyRequestsError, match="rate limit hit"):
            proxy.get_activities()

    def test_proxy_exposes_client_attribute_with_translation(self, data_dir):
        users.add_user("alice")
        manager = UserClientManager(users.UserStore(), client_factory=_factory([]))
        proxy = manager.get_client("alice")

        assert proxy.client.connectapi("/x") == {"ok": "alice"}
        proxy._client.client.put.side_effect = GarminConnectConnectionError(
            "API Error 401 - expired"
        )
        with pytest.raises(GarminConnectConnectionError) as exc:
            proxy.client.put("connectapi", "/x", json={})
        assert "garmin-mcp auth alice" in str(exc.value)

    def test_proxy_call_lock_serializes_per_user_only(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")
        alice_started = threading.Event()
        alice_second_started = threading.Event()
        release_alice = threading.Event()
        entries = {"alice": 0, "bob": 0}
        entries_lock = threading.Lock()

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            if username == "alice":

                def slow():
                    with entries_lock:
                        entries["alice"] += 1
                        n = entries["alice"]
                    if n == 1:
                        alice_started.set()
                    else:
                        alice_second_started.set()
                    release_alice.wait(5)
                    return n

                client.slow = slow
            else:

                def slow():
                    with entries_lock:
                        entries["bob"] += 1
                    return "bob-done"

                client.slow = slow
            return client

        manager = UserClientManager(users.UserStore(), client_factory=factory)
        alice = manager.get_client("alice")
        bob = manager.get_client("bob")
        results = {}

        first = threading.Thread(
            target=lambda: results.setdefault("first", alice.slow())
        )
        first.start()
        try:
            assert alice_started.wait(5), "first alice call did not start"
            second = threading.Thread(
                target=lambda: results.setdefault("second", alice.slow())
            )
            second.start()
            time.sleep(0.05)
            assert bob.slow() == "bob-done"
            assert not alice_second_started.is_set()
        finally:
            release_alice.set()
            first.join(5)
            if "second" in locals():
                second.join(5)

        assert not first.is_alive()
        assert "second" in locals() and not second.is_alive()
        assert sorted(str(v) for v in results.values()) == ["1", "2"]
        assert entries == {"alice": 2, "bob": 1}

    def test_proxy_preserves_call_timeout(self, data_dir, monkeypatch):
        users.add_user("alice")
        blocked = threading.Event()
        monkeypatch.setenv("GARMIN_MCP_CALL_TIMEOUT", "0.05")

        def factory(username, is_cn):
            client = FakeClient(username, is_cn)
            client.get_full_name = lambda: blocked.wait(5)
            return client

        manager = UserClientManager(users.UserStore(), client_factory=factory)
        proxy = manager.get_client("alice")
        try:
            with pytest.raises(TimeoutError, match="did not return within"):
                proxy.get_full_name()
        finally:
            blocked.set()
