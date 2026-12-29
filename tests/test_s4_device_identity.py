"""Sprint S4 — Gateway installation identity, OS credential vault, and Cloud linking tests."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from src import gateway
from src.cloud_link import (
    complete_pairing,
    get_cloud_status,
    rotate_device_credential,
    start_pairing,
    unlink_cloud_device,
)
from src.config import DEFAULT_GATEWAY_API_KEY
from src.credential_vault import (
    CredentialVaultUnavailableError,
    MacOSKeychainVault,
    RestrictedFileVault,
    select_credential_vault,
)
from src.installation import ensure_installation_id


def test_installation_id_persists_and_rejects_symlinks(tmp_path: Path) -> None:
    install_id = ensure_installation_id(tmp_path)
    assert str(uuid.UUID(install_id, version=4)) == install_id
    assert ensure_installation_id(tmp_path) == install_id

    symlink_dir = tmp_path / "sym"
    symlink_dir.mkdir()
    (symlink_dir / "installation.json").symlink_to(tmp_path / "installation.json")
    with pytest.raises(ValueError, match="symlinked"):
        ensure_installation_id(symlink_dir)


def test_gateway_rejects_insecure_default_key_at_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway.settings, "gateway_api_key", DEFAULT_GATEWAY_API_KEY)
    monkeypatch.delenv("CVSTHRA_ALLOW_DEV_DEFAULT_KEY", raising=False)
    assert gateway._is_valid_gateway_key(DEFAULT_GATEWAY_API_KEY) is False

    monkeypatch.setenv("CVSTHRA_ALLOW_DEV_DEFAULT_KEY", "1")
    assert gateway._is_valid_gateway_key(DEFAULT_GATEWAY_API_KEY) is True


def test_credential_vault_refuses_silent_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CVSTHRA_ALLOW_INSECURE_FILE_VAULT", raising=False)
    with pytest.raises(
        CredentialVaultUnavailableError, match="Refusing silent plaintext downgrade"
    ):
        select_credential_vault(tmp_path, platform="unsupported-os")

    vault = select_credential_vault(
        tmp_path, allow_insecure_fallback=True, platform="unsupported-os"
    )
    assert isinstance(vault, RestrictedFileVault)
    vault.set_secret("acct-1", "secret-123")
    assert vault.get_secret("acct-1") == "secret-123"
    assert vault.delete_secret("acct-1") is True
    assert vault.get_secret("acct-1") is None


@pytest.mark.skipif(sys.platform != "darwin", reason="Native macOS Keychain test")
def test_native_macos_keychain_round_trip() -> None:
    vault = MacOSKeychainVault(service="dev.cvsthra.gateway.test")
    account = f"test-{uuid.uuid4()}"
    try:
        vault.set_secret(account, "cvsthra_dev_native_test_secret")
        assert vault.get_secret(account) == "cvsthra_dev_native_test_secret"
    finally:
        assert vault.delete_secret(account) is True
        assert vault.get_secret(account) is None


def test_cloud_pkce_link_rotate_offline_and_unlink(tmp_path: Path) -> None:
    vault = RestrictedFileVault(tmp_path)
    state = {"revoked": False, "rotated": False, "offline": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["offline"]:
            raise httpx.ConnectError("Cloud unreachable", request=request)
        if request.url.path == "/api/devices/pairing/start":
            return httpx.Response(
                200,
                json={
                    "pairing_token": "pair.tok.sig",
                    "scopes": ["device:sync:read"],
                    "expires_at": "2026-12-28T23:00:00Z",
                },
            )
        if request.url.path == "/api/devices/pairing/exchange":
            return httpx.Response(
                200,
                json={
                    "device_id": "dev-uuid-1",
                    "installation_id": ensure_installation_id(tmp_path),
                    "device_token": "cvsthra_dev_initial_token",
                    "token_prefix": "cvsthra_dev_init",
                    "scopes": ["device:sync:read"],
                    "expires_at": "2027-03-28T00:00:00Z",
                },
            )
        if request.url.path == "/api/devices/self":
            if state["revoked"]:
                return httpx.Response(401, json={"error": "revoked"})
            return httpx.Response(200, json={"device_id": "dev-uuid-1", "status": "active"})
        if request.url.path == "/api/devices/self/rotate":
            state["rotated"] = True
            return httpx.Response(
                200,
                json={
                    "device_id": "dev-uuid-1",
                    "device_token": "cvsthra_dev_rotated_token",
                    "token_prefix": "cvsthra_dev_rota",
                    "scopes": ["device:sync:read"],
                    "expires_at": "2027-03-29T00:00:00Z",
                },
            )
        if request.url.path == "/api/devices/self/unlink":
            state["revoked"] = True
            return httpx.Response(200, json={"unlinked": True})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    install_id = ensure_installation_id(tmp_path)

    started = start_pairing(cloud_url="https://cloud.example", data_dir=tmp_path, client=client)
    meta = complete_pairing(
        cloud_url="https://cloud.example",
        data_dir=tmp_path,
        pairing_code="cvsthra_pair_123",
        code_verifier=started["code_verifier"],
        vault=vault,
        client=client,
    )
    assert meta.cloud_device_id == "dev-uuid-1"
    # Raw token is never stored in cloud_link.json
    cloud_link_raw = (tmp_path / "cloud_link.json").read_text("utf-8")
    assert "cvsthra_dev_initial_token" not in cloud_link_raw

    # Rotate credential
    rotated = rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)
    assert rotated.token_prefix == "cvsthra_dev_rota"

    # Offline status check must not raise
    state["offline"] = True
    offline_status = get_cloud_status(
        data_dir=tmp_path, verify_remote=True, vault=vault, client=client
    )
    assert offline_status["linked"] is True
    assert offline_status["remote_status"] == "unreachable_offline"

    # Local-only unlink does not claim remote revocation and preserves installation_id
    local_unlink = unlink_cloud_device(
        data_dir=tmp_path, local_only=True, vault=vault, client=client
    )
    assert local_unlink["unlinked"] is True
    assert local_unlink["remote_revoked"] is False
    assert ensure_installation_id(tmp_path) == install_id
    assert not (tmp_path / "cloud_link.json").exists()

    # Re-link and perform server-confirmed unlink
    state["offline"] = False
    complete_pairing(
        cloud_url="https://cloud.example",
        data_dir=tmp_path,
        pairing_code="cvsthra_pair_456",
        code_verifier=started["code_verifier"],
        vault=vault,
        client=client,
    )
    remote_unlink = unlink_cloud_device(
        data_dir=tmp_path, local_only=False, vault=vault, client=client
    )
    assert remote_unlink["remote_revoked"] is True
    saved_install = json.loads((tmp_path / "installation.json").read_text("utf-8"))
    assert saved_install["installation_id"] == install_id
