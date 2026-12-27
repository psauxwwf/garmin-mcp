"""Per-user FIT download config isolation tests."""

import json
import os
from contextlib import contextmanager

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from garmin_mcp import activity_analysis, users


@contextmanager
def _authenticated_as(subject):
    """Set the MCP auth contextvar for the duration of the block."""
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
    users.add_user("alice")
    users.add_user("bob")
    return path


@pytest.fixture(autouse=True)
def _clear_fit_env(monkeypatch):
    monkeypatch.delenv("GARMIN_FIT_CONFIG", raising=False)
    monkeypatch.delenv("GARMIN_FIT_DOWNLOAD_DIR", raising=False)


def test_real_user_uses_per_user_path(data_dir, monkeypatch, tmp_path):
    legacy_cfg = tmp_path / "legacy.json"
    monkeypatch.setenv("GARMIN_FIT_CONFIG", str(legacy_cfg))

    with _authenticated_as("alice"):
        assert activity_analysis._get_fit_config_path() == str(
            data_dir / "users" / "alice" / "fit_config.json"
        )


def test_write_and_read_per_user_config(data_dir):
    target = data_dir / "alice" / "downloads"

    with _authenticated_as("alice"):
        activity_analysis._write_fit_config(str(target))
        assert activity_analysis._read_fit_config() == {"download_dir": str(target)}

    cfg_path = data_dir / "users" / "alice" / "fit_config.json"
    assert json.loads(cfg_path.read_text())["download_dir"] == str(target)


def test_alice_and_bob_configs_are_isolated(data_dir):
    with _authenticated_as("alice"):
        activity_analysis._write_fit_config(str(data_dir / "alice" / "dl"))
    with _authenticated_as("bob"):
        activity_analysis._write_fit_config(str(data_dir / "bob" / "dl"))

    with _authenticated_as("alice"):
        assert activity_analysis._read_fit_config()["download_dir"] == str(
            data_dir / "alice" / "dl"
        )
    with _authenticated_as("bob"):
        assert activity_analysis._read_fit_config()["download_dir"] == str(
            data_dir / "bob" / "dl"
        )

    with _authenticated_as("bob"):
        assert activity_analysis._get_fit_config_path() == str(
            data_dir / "users" / "bob" / "fit_config.json"
        )


def test_legacy_no_auth_context_uses_env(tmp_path, monkeypatch):
    env_cfg = tmp_path / "fit_config.json"
    monkeypatch.setenv("GARMIN_FIT_CONFIG", str(env_cfg))

    assert activity_analysis._get_fit_config_path() == str(env_cfg)
    activity_analysis._write_fit_config(str(tmp_path / "saved"))
    assert json.loads(env_cfg.read_text())["download_dir"] == str(tmp_path / "saved")


def test_legacy_no_auth_context_uses_default(monkeypatch):
    assert (
        activity_analysis._get_fit_config_path() == "~/.garminconnect_fit_config.json"
    )


def test_default_subject_keeps_legacy_path(tmp_path, monkeypatch):
    env_cfg = tmp_path / "fit_config.json"
    monkeypatch.setenv("GARMIN_FIT_CONFIG", str(env_cfg))

    with _authenticated_as("default"):
        assert activity_analysis._get_fit_config_path() == str(env_cfg)


def test_default_subject_without_env_uses_default():
    with _authenticated_as("default"):
        assert (
            activity_analysis._get_fit_config_path()
            == "~/.garminconnect_fit_config.json"
        )


def test_real_user_ignores_legacy_env_config(data_dir, tmp_path, monkeypatch):
    legacy_cfg = tmp_path / "legacy.json"
    legacy_cfg.write_text(json.dumps({"download_dir": str(tmp_path / "legacy")}))
    monkeypatch.setenv("GARMIN_FIT_CONFIG", str(legacy_cfg))

    with _authenticated_as("alice"):
        assert activity_analysis._read_fit_config() == {}


def test_resolve_download_dir_uses_per_user_config(data_dir, tmp_path, monkeypatch):
    saved = tmp_path / "alice-saved"
    with _authenticated_as("alice"):
        activity_analysis._write_fit_config(str(saved))
        assert activity_analysis._resolve_download_dir(None) == os.path.abspath(
            str(saved)
        )

    with _authenticated_as("bob"):
        assert activity_analysis._resolve_download_dir(None) is None


def test_resolve_download_dir_precedence_for_real_user(data_dir, tmp_path, monkeypatch):
    saved = tmp_path / "alice-saved"
    env_dir = tmp_path / "env"
    arg_dir = tmp_path / "arg"

    with _authenticated_as("alice"):
        activity_analysis._write_fit_config(str(saved))

        assert activity_analysis._resolve_download_dir(None) == os.path.abspath(
            str(saved)
        )

        monkeypatch.setenv("GARMIN_FIT_DOWNLOAD_DIR", str(env_dir))
        assert activity_analysis._resolve_download_dir(None) == os.path.abspath(
            str(env_dir)
        )
        assert activity_analysis._resolve_download_dir(str(arg_dir)) == os.path.abspath(
            str(arg_dir)
        )
