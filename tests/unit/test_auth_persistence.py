"""Saved tokens are retained when profile loading or verification fails."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

import garmin_mcp
from garmin_mcp import auth_cli, token_utils


@pytest.fixture
def saved_token_login(monkeypatch, tmp_path):
    token_path = tmp_path / "tokens"
    credential_client = Mock(display_name=None, unit_system=None)
    credential_client.client.login.return_value = (None, None)

    def dump(path):
        Path(path).mkdir(parents=True, exist_ok=True)
        (Path(path) / "garmin_tokens.json").write_text("{}")

    credential_client.client.dump.side_effect = dump
    initial_client = Mock()
    initial_client.login.side_effect = GarminConnectAuthenticationError("no saved tokens")
    ready_client = Mock(display_name="test-user", unit_system="metric")
    constructor = Mock(side_effect=[initial_client, credential_client, ready_client])
    monkeypatch.setattr(garmin_mcp, "Garmin", constructor)
    monkeypatch.setattr(token_utils, "get_token_path", lambda: str(token_path))
    monkeypatch.setattr(auth_cli, "Garmin", Mock(return_value=credential_client))
    monkeypatch.setattr(auth_cli, "token_exists", lambda _: False)
    monkeypatch.setattr(auth_cli, "get_credentials", lambda: ("user@example.invalid", "unused-test-password"))
    verify = Mock(return_value=(True, "test-user"))
    monkeypatch.setattr(auth_cli, "_verify_saved_tokens", verify)
    return token_path, credential_client, ready_client, verify


@pytest.mark.parametrize("error", [
    GarminConnectAuthenticationError("Failed to retrieve social profile"),
    GarminConnectAuthenticationError("Failed to retrieve user settings"),
    GarminConnectConnectionError("HTTP error: API Error 503 - profile unavailable"),
    GarminConnectTooManyRequestsError("profile rate limited"),
])
def test_server_post_save_profile_failure_preserves_tokens_and_diagnoses_stage(
    saved_token_login, capsys, error
):
    token_path, credential_client, ready_client, _ = saved_token_login
    ready_client.login.side_effect = error

    result = garmin_mcp.init_api("user@example.invalid", "unused-test-password")

    assert result is None
    assert (token_path / "garmin_tokens.json").is_file()
    ready_client.login.assert_called_once_with(str(token_path))
    assert credential_client.display_name is None
    message = capsys.readouterr().err
    assert "tokens were saved" in message.lower()
    assert str(token_path) in message
    assert "profile" in message.lower()
    assert str(error) in message
    assert "Invalid email or password" not in message
    assert "Invalid credentials" not in message


def test_cli_post_save_verification_failure_retains_tokens_and_diagnoses_stage(
    saved_token_login, capsys
):
    token_path, _, _, verify = saved_token_login
    verify.return_value = (False, "Failed to retrieve user settings")

    result = auth_cli.authenticate(str(token_path))

    assert result is False
    verify.assert_called_once_with(str(token_path), False)
    assert (token_path / "garmin_tokens.json").is_file()
    error = capsys.readouterr().err
    assert "tokens were saved" in error.lower()
    assert str(token_path) in error
    assert "profile" in error.lower()
    assert "Failed to retrieve user settings" in error
    assert "Invalid email or password" not in error
