"""Cross-platform OS credential vault abstraction for Gateway device tokens.

Supports:
- macOS Keychain (`security` CLI)
- Linux Secret Service (`secret-tool` CLI)
- Windows Credential Manager (`cmdkey` / DPAPI-backed fallback)
- Explicit restricted-file fallback (`CVSTHRA_ALLOW_INSECURE_FILE_VAULT=1` only)

Never silently downgrades to plaintext file storage when native OS storage
is unavailable.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Protocol


class CredentialVaultUnavailableError(RuntimeError):
    """Raised when native OS credential storage is unavailable and fallback is not allowed."""


class CredentialVault(Protocol):
    backend_name: str

    def set_secret(self, account: str, secret: str) -> None: ...
    def get_secret(self, account: str) -> str | None: ...
    def delete_secret(self, account: str) -> bool: ...


class MacOSKeychainVault:
    backend_name = "macos_keychain"

    def __init__(self, service: str = "dev.cvsthra.gateway") -> None:
        self.service = service

    def set_secret(self, account: str, secret: str) -> None:
        res = subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-a",
                account,
                "-s",
                self.service,
                "-w",
                secret,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise CredentialVaultUnavailableError(
                f"macOS Keychain store failed: {res.stderr.strip()}"
            )

    def get_secret(self, account: str) -> str | None:
        res = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-a",
                account,
                "-s",
                self.service,
                "-w",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return None
        return res.stdout.rstrip("\r\n")

    def delete_secret(self, account: str) -> bool:
        res = subprocess.run(
            [
                "security",
                "delete-generic-password",
                "-a",
                account,
                "-s",
                self.service,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0


class LinuxSecretServiceVault:
    backend_name = "linux_secret_service"

    def __init__(self, service: str = "dev.cvsthra.gateway") -> None:
        self.service = service

    def set_secret(self, account: str, secret: str) -> None:
        res = subprocess.run(
            [
                "secret-tool",
                "store",
                "--label",
                f"CVSTHRA Gateway ({account})",
                "service",
                self.service,
                "account",
                account,
            ],
            input=secret,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise CredentialVaultUnavailableError(
                f"Linux Secret Service store failed: {res.stderr.strip()}"
            )

    def get_secret(self, account: str) -> str | None:
        res = subprocess.run(
            ["secret-tool", "lookup", "service", self.service, "account", account],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return None
        val = res.stdout.rstrip("\r\n")
        return val or None

    def delete_secret(self, account: str) -> bool:
        res = subprocess.run(
            ["secret-tool", "clear", "service", self.service, "account", account],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0


class WindowsCredentialVault:
    """Native Windows Credential Manager backend via advapi32.dll (zero external deps)."""

    backend_name = "windows_credential_manager"
    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self, service: str = "dev.cvsthra.gateway") -> None:
        self.service = service

    def _target(self, account: str) -> str:
        return f"{self.service}:{account}"

    def set_secret(self, account: str, secret: str) -> None:
        if sys.platform != "win32":
            raise CredentialVaultUnavailableError("Windows Credential Manager requires win32")
        advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
        blob = secret.encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)

        class _CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        cred = _CREDENTIALW()
        cred.Flags = 0
        cred.Type = self._CRED_TYPE_GENERIC
        cred.TargetName = self._target(account)
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = buf
        cred.Persist = self._CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = account
        if not advapi32.CredWriteW(ctypes.byref(cred), 0):
            raise CredentialVaultUnavailableError(
                f"Windows CredWriteW failed with error {ctypes.GetLastError()}"  # type: ignore[attr-defined]
            )

    def get_secret(self, account: str) -> str | None:
        if sys.platform != "win32":
            return None
        advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]

        class _CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        pcred = ctypes.POINTER(_CREDENTIALW)()
        ok = advapi32.CredReadW(
            self._target(account), self._CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)
        )
        if not ok:
            return None
        try:
            size = pcred.contents.CredentialBlobSize
            raw = bytes(pcred.contents.CredentialBlob[:size])
            return raw.decode("utf-16-le")
        finally:
            advapi32.CredFree(pcred)

    def delete_secret(self, account: str) -> bool:
        if sys.platform != "win32":
            return False
        advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
        return bool(advapi32.CredDeleteW(self._target(account), self._CRED_TYPE_GENERIC, 0))


class RestrictedFileVault:
    """Explicitly opt-in restricted-file vault (0600 POSIX / user-profile ACL)."""

    backend_name = "restricted_file_fallback"

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / ".cloud_credentials.json"

    def _load(self) -> dict[str, str]:
        if self.path.is_symlink():
            raise CredentialVaultUnavailableError(f"Refusing symlinked vault path: {self.path}")
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
        tmp = self.path.with_suffix(".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def set_secret(self, account: str, secret: str) -> None:
        data = self._load()
        data[account] = secret
        self._save(data)

    def get_secret(self, account: str) -> str | None:
        return self._load().get(account)

    def delete_secret(self, account: str) -> bool:
        data = self._load()
        if account not in data:
            return False
        del data[account]
        self._save(data)
        return True


def select_credential_vault(
    data_dir: Path,
    *,
    allow_insecure_fallback: bool | None = None,
    platform: str | None = None,
) -> CredentialVault:
    """Select native OS credential vault, failing closed unless fallback is explicitly allowed."""
    plat = platform or sys.platform
    if allow_insecure_fallback is None:
        allow_insecure_fallback = os.getenv("CVSTHRA_ALLOW_INSECURE_FILE_VAULT") == "1"

    if plat == "darwin" and shutil.which("security"):
        return MacOSKeychainVault()
    if plat == "win32" and sys.platform == "win32":
        return WindowsCredentialVault()
    if (
        plat.startswith("linux")
        and shutil.which("secret-tool")
        and os.getenv("DBUS_SESSION_BUS_ADDRESS")
    ):
        return LinuxSecretServiceVault()

    if allow_insecure_fallback:
        return RestrictedFileVault(data_dir)

    raise CredentialVaultUnavailableError(
        f"Native OS credential storage is unavailable on platform={plat!r}. "
        "Refusing silent plaintext downgrade; set CVSTHRA_ALLOW_INSECURE_FILE_VAULT=1 "
        "only if an explicit restricted-file fallback is acceptable."
    )
