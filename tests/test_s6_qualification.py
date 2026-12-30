"""Sprint S6 — Crash-recovery, two-mode E2E, and cross-platform native vault qualification."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from src.cloud_link import get_cloud_status, rotate_device_credential
from src.credential_vault import (
    CredentialVaultUnavailableError,
    RestrictedFileVault,
    WindowsCredentialVault,
    select_credential_vault,
)
from src.installation import ensure_installation_id


def test_abrupt_crash_mid_rotation_leaves_reauthorization_required_on_restart(
    tmp_path: Path,
) -> None:
    """Simulate abrupt process termination between Cloud rotation commit and local persistence."""
    vault = RestrictedFileVault(tmp_path)
    install_id = ensure_installation_id(tmp_path)
    vault.set_secret(f"cloud-device-token:{install_id}", "cvsthra_dev_token_A")
    (tmp_path / "cloud_link.json").write_text(
        '{"cloud_url":"https://cloud.example","cloud_device_id":"d1",'
        f'"installation_id":"{install_id}","token_prefix":"cvsthra_dev_tokA",'
        '"scopes":["device:sync:read"],"expires_at":"2027-01-01T00:00:00Z",'
        '"linked_at":"2026-12-28T00:00:00Z","reauthorization_required":false}',
        encoding="utf-8",
    )

    class AbruptCrash(BaseException):
        pass

    def handler(request: httpx.Request) -> httpx.Response:
        # Cloud commits rotation (Token A -> Token B), then client crashes before saving Token B
        raise AbruptCrash("SIGKILL / power loss after server commit")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(AbruptCrash):
        rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)

    # On restart, Gateway must NOT report an active Cloud connection
    status = get_cloud_status(data_dir=tmp_path, verify_remote=False, vault=vault)
    assert status["reauthorization_required"] is True
    assert status["remote_status"] == "reauthorization_required"


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows Credential Manager test")
def test_native_windows_credential_manager_round_trip() -> None:
    vault = WindowsCredentialVault(service="dev.cvsthra.gateway.test")
    account = f"test-{uuid.uuid4()}"
    try:
        vault.set_secret(account, "cvsthra_dev_win_secret_1")
        assert vault.get_secret(account) == "cvsthra_dev_win_secret_1"
        vault.set_secret(account, "cvsthra_dev_win_secret_2")
        assert vault.get_secret(account) == "cvsthra_dev_win_secret_2"
    finally:
        assert vault.delete_secret(account) is True
        assert vault.get_secret(account) is None


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux Secret Service / fail-closed test"
)
def test_linux_secret_service_or_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CVSTHRA_ALLOW_INSECURE_FILE_VAULT", raising=False)
    if os.getenv("DBUS_SESSION_BUS_ADDRESS"):
        vault = select_credential_vault(tmp_path)
        assert vault.backend_name == "linux_secret_service"
        account = f"test-{uuid.uuid4()}"
        try:
            vault.set_secret(account, "cvsthra_dev_linux_secret_1")
            assert vault.get_secret(account) == "cvsthra_dev_linux_secret_1"
            vault.set_secret(account, "cvsthra_dev_linux_secret_2")
            assert vault.get_secret(account) == "cvsthra_dev_linux_secret_2"
        finally:
            assert vault.delete_secret(account) is True
            assert vault.get_secret(account) is None

        # Verify unavailable D-Bus session fails closed (no silent plaintext downgrade)
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        with pytest.raises(CredentialVaultUnavailableError, match="Refusing silent plaintext"):
            select_credential_vault(tmp_path)
    else:
        with pytest.raises(CredentialVaultUnavailableError, match="Refusing silent plaintext"):
            select_credential_vault(tmp_path)
