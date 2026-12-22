"""Verify dynamic .env loading into os.environ for custom provider keys."""

from __future__ import annotations

import os
from pathlib import Path

from src.config import load_env_into_environ


def test_load_env_into_environ_populates_dynamic_keys_without_override(
    tmp_path: Path,
    monkeypatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "ORP_PROVIDER_TEST_KEY=sk-from-dotenv\n"
        'ORP_QUOTED_KEY="quoted-value"\n'
        "ORP_EXISTING_KEY=from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("ORP_PROVIDER_TEST_KEY", raising=False)
    monkeypatch.delenv("ORP_QUOTED_KEY", raising=False)
    monkeypatch.setenv("ORP_EXISTING_KEY", "explicit-env-wins")

    load_env_into_environ(env_file)

    assert os.environ["ORP_PROVIDER_TEST_KEY"] == "sk-from-dotenv"
    assert os.environ["ORP_QUOTED_KEY"] == "quoted-value"
    assert os.environ["ORP_EXISTING_KEY"] == "explicit-env-wins"
