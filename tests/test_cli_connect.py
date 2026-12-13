"""Tests for `orp-gateway connect` auto-configuration and `--version`."""

from __future__ import annotations

import json
from pathlib import Path

from src.cli import cmd_connect, main


def test_cli_version_flag(capsys) -> None:
    try:
        main(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    out = capsys.readouterr().out
    assert "orp-gateway" in out


def test_cmd_connect_opencode_claude_cursor_with_backup(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cwd = tmp_path / "repo"
    home.mkdir()
    cwd.mkdir()

    # Pre-existing claude settings should be preserved + backed up
    claude_file = home / ".claude" / "settings.json"
    claude_file.parent.mkdir(parents=True)
    claude_file.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")

    assert cmd_connect("claude", port=4000, home_dir=home, cwd_dir=cwd) == 0
    assert (home / ".claude" / "settings.json.bak").exists()
    claude_cfg = json.loads(claude_file.read_text(encoding="utf-8"))
    assert claude_cfg["theme"] == "dark"
    assert claude_cfg["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:4000"

    assert cmd_connect("opencode", port=4000, home_dir=home, cwd_dir=cwd) == 0
    oc_cfg = json.loads((cwd / "opencode.json").read_text(encoding="utf-8"))
    assert oc_cfg["provider"]["orp-gateway"]["options"]["baseURL"] == "http://127.0.0.1:4000/v1"

    assert cmd_connect("cursor", port=4000, home_dir=home, cwd_dir=cwd) == 0
    cursor_cfg = json.loads((home / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert cursor_cfg["mcpServers"]["orp-gateway"]["command"] == "orp-gateway"
