"""Clean-machine acceptance test: init -> doctor -> /health in an isolated temp workspace."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src import cli, db, gateway


def test_clean_machine_init_doctor_and_health(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_check_port_free", lambda _host, _port: True)

    rc_init = cli.cmd_init(repo_root=tmp_path, non_interactive=True)
    assert rc_init == 0
    assert (tmp_path / ".env").exists()

    rc_doc = cli.cmd_doctor(repo_root=tmp_path)
    assert rc_doc == 0

    settings = cli.Settings(_env_file=tmp_path / ".env")
    db.init_db(settings.db_path)
    monkeypatch.setattr(gateway.settings, "db_path", settings.db_path)
    monkeypatch.setattr(gateway.settings, "gateway_api_key", settings.gateway_api_key)

    client = TestClient(gateway.app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"


def test_clean_machine_setup_with_key_and_dry_run_service(tmp_path: Path) -> None:
    rc = cli.cmd_setup(
        repo_root=tmp_path,
        openrouter_key="sk-or-v1-setupacceptance9999",
        dry_run=True,
    )
    assert rc == 0
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "sk-or-v1-setupacceptance9999" in env_text
    assert "sk-or-v1-replace-me" not in env_text
