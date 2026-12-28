"""Unit tests for user management and per-user authentication CLI."""

import json
import os
import shutil
import stat

import pytest
from unittest.mock import Mock

from garmin_mcp import auth_cli, user_cli, users


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    path = tmp_path / "data"
    monkeypatch.setenv("GARMIN_MCP_DATA_DIR", str(path))
    return path


def _extract_key(output: str) -> str:
    """Return the single long standalone login password line printed by the CLI."""
    for line in output.splitlines():
        candidate = line.strip()
        if len(candidate) >= 32 and " " not in candidate:
            return candidate
    raise AssertionError(f"No login password found in output:\n{output}")


class TestUserAdd:
    def test_add_prints_key_once_and_stores_only_hash(self, data_dir, capsys):
        user_cli.main(["add", "alice"])

        out = capsys.readouterr().out
        key = _extract_key(out)
        assert out.count(key) == 1
        assert "save it now" in out
        assert "garmin-mcp auth alice" in out

        record = users.get_user("alice")
        assert record is not None
        assert record["is_cn"] is False
        assert record["password_sha256"] == users.hash_password(key)
        assert users.find_user_by_password(key) == "alice"

        raw = (data_dir / "users.json").read_text()
        assert key not in raw
        assert record["password_sha256"] in raw
        assert json.loads(raw)["version"] == 2
        assert os.path.isdir(users.user_token_path("alice"))

    def test_add_is_cn_marks_region(self, data_dir, capsys):
        user_cli.main(["add", "bob", "--is-cn"])

        out = capsys.readouterr().out
        assert "garmin.cn" in out
        record = users.get_user("bob")
        assert record is not None
        assert record["is_cn"] is True

    def test_add_duplicate_exits_1(self, data_dir, capsys):
        user_cli.main(["add", "alice"])
        capsys.readouterr()

        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(["add", "alice"])

        assert exc_info.value.code == 1
        assert "already exists" in capsys.readouterr().err

    def test_add_invalid_name_exits_1(self, data_dir, capsys):
        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(["add", "Alice"])

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "Error:" in err
        assert "Invalid username" in err


class TestUserList:
    def test_list_empty(self, data_dir, capsys):
        user_cli.main(["list"])
        assert "No users configured." in capsys.readouterr().out

    def test_list_sorted_with_region_tokens_and_hash_prefix(self, data_dir, capsys):
        user_cli.main(["add", "bob", "--is-cn"])
        bob_key = _extract_key(capsys.readouterr().out)
        user_cli.main(["add", "alice"])
        alice_key = _extract_key(capsys.readouterr().out)

        alice_tokens = os.path.join(
            users.user_token_path("alice"), "garmin_tokens.json"
        )
        with open(alice_tokens, "w") as fh:
            fh.write("{}")

        user_cli.main(["list"])
        out = capsys.readouterr().out

        lines = out.splitlines()
        alice_line = next(line for line in lines if line.startswith("alice"))
        bob_line = next(line for line in lines if line.startswith("bob"))
        assert lines.index(alice_line) < lines.index(bob_line)

        assert "garmin.com" in alice_line
        assert "yes" in alice_line
        assert users.get_user("alice")["password_sha256"][:12] in alice_line

        assert "garmin.cn" in bob_line
        assert "no" in bob_line
        assert users.get_user("bob")["password_sha256"][:12] in bob_line

        assert alice_key not in out
        assert bob_key not in out


class TestUserRotateKey:
    def test_rotate_invalidates_old_key_and_prints_new_once(self, data_dir, capsys):
        user_cli.main(["add", "alice"])
        old_key = _extract_key(capsys.readouterr().out)

        user_cli.main(["rotate-password", "alice"])
        out = capsys.readouterr().out
        new_key = _extract_key(out)

        assert new_key != old_key
        assert out.count(new_key) == 1
        assert "old login password stops working" in out.lower()
        assert users.find_user_by_password(old_key) is None
        assert users.find_user_by_password(new_key) == "alice"
        assert new_key not in (data_dir / "users.json").read_text()

    def test_rotate_unknown_exits_1(self, data_dir, capsys):
        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(["rotate-password", "ghost"])

        assert exc_info.value.code == 1
        assert "Unknown user" in capsys.readouterr().err


class TestUserRemove:
    def test_remove_deletes_record_and_tokens(self, data_dir, capsys):
        user_cli.main(["add", "alice"])
        capsys.readouterr()
        token_dir = users.user_token_path("alice")
        with open(os.path.join(token_dir, "garmin_tokens.json"), "w") as fh:
            fh.write("{}")

        user_cli.main(["remove", "alice"])
        out = capsys.readouterr().out

        assert "Removed user 'alice'" in out
        assert "tokens removed" in out
        assert users.get_user("alice") is None
        assert not os.path.exists(token_dir)
        assert not os.path.exists(data_dir / "users" / "alice")

    def test_remove_unknown_exits_1(self, data_dir, capsys):
        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(["remove", "ghost"])

        assert exc_info.value.code == 1
        assert "Unknown user" in capsys.readouterr().err


class TestUserCliParser:
    def test_help_exits_0(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(["--help"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "usage: garmin-mcp user" in out
        assert "rotate-password" in out

    @pytest.mark.parametrize("argv", [["bogus"], []])
    def test_unknown_or_missing_subcommand_exits_nonzero(self, argv, capsys):
        with pytest.raises(SystemExit) as exc_info:
            user_cli.main(argv)

        assert exc_info.value.code != 0


class TestPerUserAuth:
    @pytest.fixture
    def alice(self, data_dir):
        key = users.add_user("alice", is_cn=True)
        return users.user_token_path("alice"), key

    def test_verify_uses_user_path_and_stored_is_cn(self, alice, monkeypatch, capsys):
        token_path, _ = alice
        verify = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "verify_tokens", verify)
        monkeypatch.setenv("GARMIN_IS_CN", "false")

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--verify"])

        assert exc_info.value.code == 0
        verify.assert_called_once_with(token_path, True, username="alice")
        assert "User: alice" in capsys.readouterr().out

    def test_verify_stored_false_ignores_env_is_cn(self, data_dir, monkeypatch):
        users.add_user("bob", is_cn=False)
        token_path = users.user_token_path("bob")
        verify = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "verify_tokens", verify)
        monkeypatch.setenv("GARMIN_IS_CN", "true")

        with pytest.raises(SystemExit):
            auth_cli.main(["bob", "--verify"])

        verify.assert_called_once_with(token_path, False, username="bob")

    def test_verify_is_cn_flag_overrides_stored_region(self, data_dir, monkeypatch):
        users.add_user("bob", is_cn=False)
        token_path = users.user_token_path("bob")
        verify = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "verify_tokens", verify)

        with pytest.raises(SystemExit):
            auth_cli.main(["bob", "--is-cn", "--verify"])

        verify.assert_called_once_with(token_path, True, username="bob")

    def test_diagnose_uses_user_path_and_stored_is_cn(self, alice, monkeypatch, capsys):
        token_path, _ = alice
        diagnose = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "diagnose_tokens", diagnose)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--diagnose"])

        assert exc_info.value.code == 0
        diagnose.assert_called_once_with(
            token_path,
            True,
            username="alice",
        )

    def test_diagnose_prints_user_hints(self, alice, monkeypatch, capsys):
        token_path, _ = alice
        token_file = os.path.join(token_path, "garmin_tokens.json")
        with open(token_file, "w", encoding="utf-8") as fh:
            fh.write('{"di_token": "a", "di_refresh_token": "b"}')
        validate = Mock(return_value=(True, ""))
        monkeypatch.setattr(auth_cli, "validate_tokens", validate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--diagnose"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "User                 : alice" in out
        assert "Base64" not in out
        assert "garmin-mcp-auth" not in out

    def test_verify_user_missing_tokens_uses_named_auth_hint(
        self, alice, monkeypatch, capsys
    ):
        token_path, _ = alice
        monkeypatch.setattr(
            auth_cli,
            "validate_tokens",
            Mock(return_value=(False, "Tokens expired or invalid")),
        )
        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--verify"])

        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "Run 'garmin-mcp auth alice --force-reauth'" in out
        assert "garmin-mcp-auth" not in out

    def test_diagnose_user_missing_tokens_uses_named_auth_hint(
        self, alice, monkeypatch, capsys
    ):
        token_path, _ = alice
        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--diagnose"])

        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "garmin-mcp auth alice" in out
        assert "garmin-mcp-auth" not in out

    @pytest.mark.parametrize("extra", [[], ["--force-reauth"]])
    def test_authenticate_uses_per_user_paths_and_stored_is_cn(
        self, alice, monkeypatch, extra
    ):
        token_path, _ = alice
        authenticate = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", *extra])

        assert exc_info.value.code == 0
        authenticate.assert_called_once_with(
            token_path,
            "--force-reauth" in extra,
            True,
        )

    def test_authenticate_recreates_missing_user_token_dir(self, alice, monkeypatch):
        token_path, _ = alice
        shutil.rmtree(token_path)
        assert not os.path.exists(token_path)
        monkeypatch.setattr(auth_cli, "authenticate", Mock(return_value=True))

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice"])

        assert exc_info.value.code == 0
        assert os.path.isdir(token_path)
        assert stat.S_IMODE(os.stat(token_path).st_mode) == 0o700

    @pytest.mark.parametrize(
        "argv",
        [
            ["ghost"],
            ["ghost", "--verify"],
            ["ghost", "--diagnose"],
            ["ghost", "--force-reauth"],
        ],
    )
    def test_unknown_user_exits_1_with_hint(self, data_dir, monkeypatch, capsys, argv):
        verify = Mock()
        diagnose = Mock()
        authenticate = Mock()
        monkeypatch.setattr(auth_cli, "verify_tokens", verify)
        monkeypatch.setattr(auth_cli, "diagnose_tokens", diagnose)
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(argv)

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "Unknown user 'ghost'" in err
        assert "garmin-mcp user add ghost" in err
        verify.assert_not_called()
        diagnose.assert_not_called()
        authenticate.assert_not_called()

    def test_token_path_conflicts_with_username(self, alice, monkeypatch, capsys):
        authenticate = Mock()
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["alice", "--token-path", "/custom/path"])

        assert exc_info.value.code == 2
        assert (
            "--token-path cannot be combined with a username" in capsys.readouterr().err
        )
        authenticate.assert_not_called()

    def test_legacy_verify_without_name_unchanged(self, tmp_path, monkeypatch):
        legacy_path = tmp_path / "legacy_tokens"
        monkeypatch.setenv("GARMINTOKENS", str(legacy_path))
        monkeypatch.setenv("GARMIN_IS_CN", "true")
        verify = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "verify_tokens", verify)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["--verify"])

        assert exc_info.value.code == 0
        verify.assert_called_once_with(str(legacy_path), True)

    def test_nameless_auth_in_multi_user_data_dir_requires_username(
        self, alice, monkeypatch, capsys
    ):
        authenticate = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main([])

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "specify a user: garmin-mcp auth <name>" in err
        assert "configured: alice" in err
        authenticate.assert_not_called()

    def test_nameless_auth_in_empty_multi_user_data_dir_hints_user_add(
        self, data_dir, monkeypatch, capsys
    ):
        authenticate = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main([])

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "garmin-mcp user add <name>" in err
        assert "garmin-mcp auth <name>" in err
        authenticate.assert_not_called()

    def test_nameless_auth_with_explicit_legacy_token_path_still_works(
        self, data_dir, tmp_path, monkeypatch
    ):
        token_path = tmp_path / "legacy_tokens"
        authenticate = Mock(return_value=True)
        monkeypatch.setattr(auth_cli, "authenticate", authenticate)

        with pytest.raises(SystemExit) as exc_info:
            auth_cli.main(["--token-path", str(token_path)])

        assert exc_info.value.code == 0
        authenticate.assert_called_once()
        assert authenticate.call_args[0][0] == str(token_path)
