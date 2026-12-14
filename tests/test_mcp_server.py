"""Hermetic tests for the zero-dependency stdio MCP server (orp-gateway mcp)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from src import db, mcp_server
from src.config import Settings


def test_mcp_initialize_and_tools_list(tmp_path: Path) -> None:
    """MCP server responds to initialize and lists all 4 ORP tools."""
    settings = Settings(data_dir=tmp_path / "data", db_path=tmp_path / "gateway.db")
    init_resp = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        settings=settings,
        repo_root=tmp_path,
    )
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "orp-gateway"

    list_resp = mcp_server.handle_rpc_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        settings=settings,
        repo_root=tmp_path,
    )
    assert list_resp is not None
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert names == {
        "orp_get_budget",
        "orp_top_models",
        "orp_list_worktrees",
        "orp_create_worktree",
        "orp_recommend_model",
    }


def test_mcp_budget_and_top_models_tools(tmp_path: Path) -> None:
    """orp_get_budget and orp_top_models return live SQLite and Master Brain JSON."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "gateway.db"
    settings = Settings(
        data_dir=data_dir,
        db_path=db_path,
        monthly_cap_usd=20.0,
        soft_alert_usd=10.0,
        usd_inr_rate=85.0,
    )
    db.record_request(
        db_path, role="router/coding", model="anthropic/claude-sonnet-4", cost_usd=2.5
    )
    (data_dir / "master_brain_cache.json").write_text(
        json.dumps(
            {
                "refreshed_at": "2026-12-12T00:00:00Z",
                "categories": {
                    "code": {
                        "top": [
                            {
                                "id": "anthropic/claude-sonnet-4",
                                "name": "Claude Sonnet 4",
                                "level": "architect",
                                "master_score": 91.2,
                                "context_length": 200000,
                                "prompt_usd_1m": 3.0,
                                "completion_usd_1m": 15.0,
                                "prompt_inr_1m": 255.0,
                                "completion_inr_1m": 1275.0,
                                "is_free": False,
                            }
                        ]
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    budget_resp = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "orp_get_budget", "arguments": {}},
        },
        settings=settings,
        repo_root=tmp_path,
    )
    assert budget_resp is not None
    assert budget_resp["result"]["isError"] is False
    budget_data = json.loads(budget_resp["result"]["content"][0]["text"])
    assert budget_data["spent_usd"] == 2.5
    assert budget_data["remaining_usd"] == 17.5
    assert budget_data["spent_inr"] == 212.5

    models_resp = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "orp_top_models", "arguments": {"category": "code"}},
        },
        settings=settings,
        repo_root=tmp_path,
    )
    assert models_resp is not None
    models_data = json.loads(models_resp["result"]["content"][0]["text"])
    assert models_data["top"][0]["id"] == "anthropic/claude-sonnet-4"

    rec_resp = mcp_server.handle_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "orp_recommend_model",
                "arguments": {"task": "code", "budget": "auto"},
            },
        },
        settings=settings,
        repo_root=tmp_path,
    )
    assert rec_resp is not None
    assert rec_resp["result"]["isError"] is False
    rec_data = json.loads(rec_resp["result"]["content"][0]["text"])
    assert rec_data["recommended_primary"] == "anthropic/claude-sonnet-4"
    assert rec_data["selected_category"] == "code"


def test_mcp_serve_stdio_loop(tmp_path: Path) -> None:
    """serve_stdio processes newline-delimited JSON-RPC and ignores notifications."""
    settings = Settings(data_dir=tmp_path / "data", db_path=tmp_path / "gateway.db")
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 11, "method": "unknown/method"})
        + "\n"
    )
    stdout = io.StringIO()
    rc = mcp_server.serve_stdio(settings=settings, repo_root=tmp_path, stdin=stdin, stdout=stdout)
    assert rc == 0
    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0] == {"jsonrpc": "2.0", "id": 10, "result": {}}
    assert lines[1]["error"]["code"] == -32601
