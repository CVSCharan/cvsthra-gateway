"""Unit tests for the orp-gateway cross-platform CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import cli, db


def test_serve_refuses_non_loopback_host(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["serve", "--host", "0.0.0.0"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "Refusing non-loopback host" in captured.err


def test_init_creates_env_without_printing_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".env.example").write_text(
        "OPENROUTER_API_KEY=sk-or-v1-replace-me\nGATEWAY_API_KEY=local-dev-key-change-me\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg_data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))

    rc = cli.cmd_init(repo_root=tmp_path, non_interactive=True)
    assert rc == 0
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "local-dev-key-change-me" not in env_text
    assert "orpkey-" in env_text

    out = capsys.readouterr().out
    assert "sk-or-v1-" not in out
    assert "orpkey-" not in out


def test_doctor_runs_offline_and_reports_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=sk-or-v1-fake\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_check_port_free", lambda host, port: True)
    monkeypatch.setattr(cli, "_check_dir_writable", lambda path: True)

    rc = cli.cmd_doctor(repo_root=tmp_path, check_network=False, port=4000)
    assert rc == 0
    out = capsys.readouterr().out
    assert "[PASS] python>=3.11" in out
    assert "[PASS] env_file_present" in out
    assert "[PASS] port_4000_free" in out
    assert "openrouter_reachable" not in out


def test_spend_cli_outputs_sqlite_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "gateway.db"
    db.record_request(
        db_file,
        role="router/coding",
        model="anthropic/claude-sonnet-4",
        prompt_tokens=200,
        completion_tokens=50,
        cached_tokens=150,
        cost_usd=0.0025,
    )
    orig_settings = cli.Settings
    monkeypatch.setattr(cli, "Settings", lambda _env_file=None: orig_settings(db_path=db_file))
    rc = cli.cmd_spend(repo_root=tmp_path)
    assert rc == 0
    out = capsys.readouterr().out
    assert "Spent: $0.0025 / $15.00" in out
    assert "Cached: 150" in out
    assert "router/coding" in out


def test_serve_auto_loads_dotenv_into_environ(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("ORP_PROVIDER_CUSTOM_KEY=secret-from-dotenv\n", encoding="utf-8")
    monkeypatch.delenv("ORP_PROVIDER_CUSTOM_KEY", raising=False)
    monkeypatch.setattr(cli, "BASE_DIR", tmp_path)

    captured: dict[str, object] = {}

    def fake_run(app: str, **kwargs: object) -> None:
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    rc = cli.cmd_serve(host="127.0.0.1", port=4567)
    assert rc == 0
    import os

    assert os.environ["ORP_PROVIDER_CUSTOM_KEY"] == "secret-from-dotenv"
    assert captured["app"] == "src.gateway:app"
    assert captured["port"] == 4567
    assert captured["log_level"] == "info"


def test_serve_debug_flag_enables_debug_log_level(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "BASE_DIR", tmp_path)
    captured: dict[str, object] = {}

    def fake_run(app: str, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    rc = cli.cmd_serve(host="127.0.0.1", port=4000, debug=True)
    assert rc == 0
    assert captured["log_level"] == "debug"


def test_cli_accepts_global_debug_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_check_port_free", lambda host, port: True)
    monkeypatch.setattr(cli, "_check_dir_writable", lambda path: True)
    rc = cli.main(["--debug", "doctor"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "[debug] command=doctor" in err
    assert "openrouter_key=" in err


def test_doctor_bundle_redacts_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "gateway.log").write_text(
        "INFO leaked sk-or-v1-secret1234567890abcdef and gw-secret-key\n",
        encoding="utf-8",
    )
    orig_settings = cli.Settings
    monkeypatch.setattr(
        cli,
        "Settings",
        lambda _env_file=None: orig_settings(
            data_dir=tmp_path / "data",
            db_path=tmp_path / "data" / "gateway.db",
            usage_log_path=log_dir / "usage.jsonl",
            gateway_api_key="gw-secret-key",
        ),
    )
    monkeypatch.setattr(cli, "_check_port_free", lambda _host, _port: True)
    out_file = tmp_path / "diag.json"
    rc = cli.cmd_doctor(repo_root=tmp_path, bundle=True, bundle_out=out_file)
    assert rc == 0
    content = out_file.read_text(encoding="utf-8")
    assert "sk-or-v1-" not in content
    assert "gw-secret-key" not in content
    assert "[REDACTED_SECRET]" in content
    assert "[REDACTED_LOCAL_KEY]" in content
