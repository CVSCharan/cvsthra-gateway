"""Persistent local Gateway installation identity (independent of Cloud registration)."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path


def ensure_installation_id(data_dir: Path) -> str:
    """Return stable UUIDv4 installation_id, creating data_dir/installation.json if needed.

    Never derived from hardware fingerprints, MAC addresses, hostnames, or PII.
    Survives normal restarts, upgrades, and Cloud unlinking.
    """
    install_path = data_dir / "installation.json"
    if install_path.is_symlink():
        raise ValueError(f"Refusing symlinked installation identity path: {install_path}")

    if install_path.exists():
        raw = json.loads(install_path.read_text(encoding="utf-8"))
        existing = str(raw.get("installation_id", "")).strip()
        parsed = uuid.UUID(existing, version=4)
        return str(parsed)

    data_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(data_dir, 0o700)
        except OSError:
            pass

    installation_id = str(uuid.uuid4())
    payload = {
        "installation_id": installation_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    tmp_path = data_dir / f".installation.json.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, install_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    return installation_id
