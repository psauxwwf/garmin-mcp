"""Unit tests for the multi-user login-password and credential store."""

import hashlib
import json
import os
import stat
from datetime import datetime

import pytest

from garmin_mcp import users
from garmin_mcp.users import UserStore


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    path = tmp_path / "data"
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(path))
    return path


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class TestPaths:
    def test_default_data_dir(self, monkeypatch, tmp_path):
        monkeypatch.delenv("GARMIN_MCP_DATA_DIR", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

        assert users.get_data_dir() == str(tmp_path / ".garmin-mcp")
        assert users.get_users_file() == str(tmp_path / ".garmin-mcp" / "users.json")

    def test_env_data_dir_expands_home_placeholder(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("GARMIN_MCP_DATA_DIR", "${HOME}/custom-data")

        assert users.get_data_dir() == str(tmp_path / "custom-data")
        assert users.get_users_file() == str(tmp_path / "custom-data" / "users.json")

    def test_env_data_dir_expands_tilde(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("GARMIN_MCP_DATA_DIR", "~/other-data")

        assert users.get_data_dir() == str(tmp_path / "other-data")


class TestValidateUsername:
    @pytest.mark.parametrize(
        "name",
        ["a", "0", "alice", "user-1_x", "a" * 64, "abc123_-XYZ".lower()],
    )
    def test_valid_names(self, name):
        assert users.validate_username(name) == name

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "Alice",
            "ALICE",
            "-alice",
            "_alice",
            "a/b",
            "../escape",
            "a.b",
            "a b",
            "alice\n",
            "a" * 65,
            "é",
        ],
    )
    def test_invalid_names(self, name):
        with pytest.raises(ValueError):
            users.validate_username(name)

    def test_non_string_rejected(self):
        with pytest.raises(ValueError):
            users.validate_username(None)  # type: ignore[arg-type]


class TestHashKey:
    def test_known_digest(self):
        assert (
            users.hash_password("abc")
            == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        )
        assert users.hash_password("abc") == hashlib.sha256(b"abc").hexdigest()


class TestUserLifecycle:
    def test_add_list_get(self, data_dir):
        key = users.add_user("alice")

        assert isinstance(key, str) and len(key) >= 32
        assert users.list_users() == ["alice"]
        assert users.get_user("missing") is None

        record = users.get_user("alice")
        assert record is not None
        assert set(record) == {"password_sha256", "is_cn", "created_at"}
        assert record["password_sha256"] == users.hash_password(key)
        assert record["password_sha256"] != key
        assert record["is_cn"] is False
        created = datetime.fromisoformat(record["created_at"])
        assert created.utcoffset() is not None
        assert created.utcoffset().total_seconds() == 0

        raw = open(users.get_users_file(), encoding="utf-8").read()
        assert key not in raw
        assert users.hash_password(key) in raw

    def test_list_sorted(self, data_dir):
        users.add_user("zoe")
        users.add_user("alice")
        users.add_user("bob", is_cn=True)

        assert users.list_users() == ["alice", "bob", "zoe"]
        assert users.user_is_cn("bob") is True
        assert users.user_is_cn("alice") is False

    def test_add_existing_rejected(self, data_dir):
        users.add_user("alice")
        with pytest.raises(ValueError):
            users.add_user("alice")
        assert users.list_users() == ["alice"]

    def test_find_by_password(self, data_dir):
        alice_key = users.add_user("alice")
        bob_key = users.add_user("bob", is_cn=True)

        assert users.find_user_by_password(alice_key) == "alice"
        assert users.find_user_by_password(bob_key) == "bob"
        assert users.find_user_by_password("not-a-key") is None
        assert users.find_user_by_password("") is None

    def test_rotate_password(self, data_dir):
        old_key = users.add_user("alice", is_cn=True)
        before = users.get_user("alice")

        new_key = users.rotate_password("alice")

        assert new_key != old_key
        after = users.get_user("alice")
        assert after is not None and before is not None
        assert after["password_sha256"] == users.hash_password(new_key)
        assert after["is_cn"] == before["is_cn"] is True
        assert after["created_at"] == before["created_at"]
        assert users.find_user_by_password(old_key) is None
        assert users.find_user_by_password(new_key) == "alice"

    def test_remove_user_deletes_record_and_tokens(self, data_dir):
        key = users.add_user("alice")
        token_dir = users.user_token_path("alice")
        os.makedirs(token_dir, exist_ok=True)
        token_file = os.path.join(token_dir, "garmin_tokens.json")
        with open(token_file, "w", encoding="utf-8") as fh:
            fh.write("{}")

        assert users.user_has_tokens("alice") is True
        users.remove_user("alice")

        assert users.get_user("alice") is None
        assert users.list_users() == []
        assert users.find_user_by_password(key) is None
        assert not os.path.exists(token_dir)
        assert users.user_has_tokens("alice") is False

    def test_remove_only_deletes_named_user(self, data_dir):
        users.add_user("alice")
        users.add_user("bob")

        users.remove_user("alice")

        assert users.list_users() == ["bob"]

    def test_token_path_and_has_tokens(self, data_dir):
        users.add_user("alice")
        expected = data_dir / "users" / "alice"
        assert users.user_token_path("alice") == str(expected)
        assert users.user_has_tokens("alice") is False

        os.makedirs(expected, exist_ok=True)
        (expected / "garmin_tokens.json").write_text("{}", encoding="utf-8")
        assert users.user_has_tokens("alice") is True

    def test_token_path_validates_username(self, data_dir):
        with pytest.raises(ValueError):
            users.user_token_path("../escape")

    def test_unknown_user_errors(self, data_dir):
        with pytest.raises(KeyError):
            users.rotate_password("ghost")
        with pytest.raises(KeyError):
            users.remove_user("ghost")
        with pytest.raises(KeyError):
            users.user_is_cn("ghost")


class TestPermissions:
    def test_add_user_sets_private_modes(self, data_dir):
        users.add_user("alice")

        assert _mode(data_dir) == 0o700
        assert _mode(data_dir / "users") == 0o700
        assert _mode(data_dir / "users" / "alice") == 0o700
        assert _mode(users.get_users_file()) == 0o600

    def test_save_users_keeps_private_modes(self, data_dir):
        users.add_user("alice")
        current = users.load_users()
        users.save_users(current)

        assert _mode(data_dir) == 0o700
        assert _mode(users.get_users_file()) == 0o600


class TestPersistenceAndSchema:
    def test_missing_file_is_empty(self, data_dir):
        assert users.load_users() == {}
        assert users.list_users() == []
        assert users.get_user("alice") is None

    def test_save_and_reload_round_trip(self, data_dir):
        record = {
            "password_sha256": users.hash_password("secret"),
            "is_cn": True,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        users.save_users({"alice": record})

        assert users.load_users() == {"alice": record}
        raw = open(users.get_users_file(), encoding="utf-8").read()
        assert json.loads(raw) == {"version": 2, "users": {"alice": record}}
        assert raw.endswith("\n")

    def test_save_is_deterministic(self, data_dir):
        users.add_user("alice")
        with open(users.get_users_file(), encoding="utf-8") as fh:
            first = fh.read()
        users.save_users(users.load_users())
        with open(users.get_users_file(), encoding="utf-8") as fh:
            second = fh.read()
        assert first == second

    def test_corrupt_json_raises_value_error(self, data_dir):
        data_dir.mkdir(parents=True)
        (data_dir / "users.json").write_text("{not json", encoding="utf-8")

        with pytest.raises(ValueError, match="Invalid JSON"):
            users.load_users()

    def _write_store(self, data_dir, payload):
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "users.json").write_text(json.dumps(payload), encoding="utf-8")

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"users": {}},
            {"version": 2},
            {"version": 1, "users": {}},
            {"version": True, "users": {}},
            {"version": 2, "users": []},
            {"version": 2, "users": {}, "extra": 1},
        ],
    )
    def test_invalid_top_level_schema(self, data_dir, payload):
        self._write_store(data_dir, payload)

        with pytest.raises(ValueError):
            users.load_users()

    @pytest.mark.parametrize(
        "record",
        [
            "not-an-object",
            {},
            {"password_sha256": "a" * 64, "is_cn": False},
            {"password_sha256": "A" * 64, "is_cn": False, "created_at": "now"},
            {"password_sha256": "abc", "is_cn": False, "created_at": "now"},
            {"password_sha256": "g" * 64, "is_cn": False, "created_at": "now"},
            {"password_sha256": "a" * 64, "is_cn": 1, "created_at": "now"},
            {"password_sha256": "a" * 64, "is_cn": "false", "created_at": "now"},
            {"password_sha256": "a" * 64, "is_cn": False, "created_at": 123},
            {"password_sha256": "a" * 64, "is_cn": False, "created_at": ""},
            {
                "password_sha256": "a" * 64,
                "is_cn": False,
                "created_at": "now",
                "extra": True,
            },
        ],
    )
    def test_invalid_record_schema(self, data_dir, record):
        self._write_store(data_dir, {"version": 2, "users": {"alice": record}})

        with pytest.raises(ValueError):
            users.load_users()

    def test_invalid_username_in_file_rejected(self, data_dir):
        record = {
            "password_sha256": "a" * 64,
            "is_cn": False,
            "created_at": "now",
        }
        self._write_store(data_dir, {"version": 2, "users": {"../escape": record}})

        with pytest.raises(ValueError):
            users.load_users()

    def test_duplicate_password_hashes_rejected(self, data_dir):
        record = {
            "password_sha256": "a" * 64,
            "is_cn": False,
            "created_at": "now",
        }
        self._write_store(
            data_dir,
            {"version": 2, "users": {"alice": record, "bob": dict(record)}},
        )

        with pytest.raises(ValueError, match="Duplicate password hash"):
            users.load_users()

    def test_save_validates_records(self, data_dir):
        with pytest.raises(ValueError):
            users.save_users({"alice": {"password_sha256": "short"}})
        assert not os.path.exists(users.get_users_file())


class TestUserStore:
    def test_initial_empty_store(self, data_dir):
        store = UserStore()

        assert store.path == users.get_users_file()
        assert store.snapshot() == {}
        assert store.generation() == 0
        assert store.get("alice") is None
        assert store.find_by_password("anything") is None
        assert store.reload_if_changed() is False

    def test_explicit_path_is_independent_of_env(self, data_dir, tmp_path):
        other = tmp_path / "elsewhere" / "users.json"
        store = UserStore(str(other))
        users.add_user("alice")

        assert store.path == str(other)
        assert store.snapshot() == {}
        assert store.reload_if_changed() is False

    def test_reload_on_external_change_and_deletion(self, data_dir):
        store = UserStore(str(users.get_users_file()))

        key = users.add_user("alice")
        assert store.generation() == 0
        assert store.reload_if_changed() is True
        assert store.generation() == 1
        assert store.snapshot()["alice"]["password_sha256"] == users.hash_password(key)
        assert store.find_by_password(key) == "alice"
        assert store.reload_if_changed() is False
        assert store.generation() == 1

        new_key = users.rotate_password("alice")
        assert store.reload_if_changed() is True
        assert store.generation() == 2
        assert store.find_by_password(key) is None
        assert store.find_by_password(new_key) == "alice"

        users.remove_user("alice")
        assert store.reload_if_changed() is True
        assert store.generation() == 3
        assert store.snapshot() == {}
        assert store.find_by_password(new_key) is None
        assert store.reload_if_changed() is False

    def test_reload_detects_file_deletion_directly(self, data_dir):
        key = users.add_user("alice")
        store = UserStore()

        os.unlink(users.get_users_file())

        assert store.reload_if_changed() is True
        assert store.generation() == 1
        assert store.snapshot() == {}
        assert store.find_by_password(key) is None
        assert store.reload_if_changed() is False

        # Recreating the file is another change.
        users.add_user("bob")
        assert store.reload_if_changed() is True
        assert store.generation() == 2
        assert store.snapshot().keys() == {"bob"}

    def test_reload_detects_in_place_mtime_change(self, data_dir):
        key = users.add_user("alice")
        store = UserStore()
        record = users.get_user("alice")
        assert record is not None

        # Rewrite the same inode with the same byte length, changing only mtime.
        new_key = "in-place-rotated-key"
        payload = (
            json.dumps(
                {
                    "version": 2,
                    "users": {
                        "alice": {**record, "password_sha256": users.hash_password(new_key)}
                    },
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        stat_before = os.stat(users.get_users_file())
        assert len(payload.encode("utf-8")) == stat_before.st_size
        with open(users.get_users_file(), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.utime(
            users.get_users_file(),
            ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns + 1_000_000),
        )

        assert store.reload_if_changed() is True
        assert store.generation() == 1
        assert store.find_by_password(key) is None
        assert store.find_by_password(new_key) == "alice"

    def test_snapshot_and_get_return_copies(self, data_dir):
        users.add_user("alice", is_cn=True)
        store = UserStore()

        snap = store.snapshot()
        snap["alice"]["is_cn"] = False
        snap["mallory"] = {"password_sha256": "a" * 64, "is_cn": False, "created_at": "x"}

        assert store.snapshot().keys() == {"alice"}
        assert store.snapshot()["alice"]["is_cn"] is True

        record = store.get("alice")
        assert record is not None
        record["is_cn"] = False
        assert store.get("alice")["is_cn"] is True  # type: ignore[index]

    def test_reload_error_keeps_previous_snapshot(self, data_dir):
        key = users.add_user("alice")
        store = UserStore()
        generation = store.generation()

        with open(users.get_users_file(), "w", encoding="utf-8") as fh:
            fh.write("{broken")

        with pytest.raises(ValueError):
            store.reload_if_changed()
        assert store.generation() == generation
        assert store.find_by_password(key) == "alice"
