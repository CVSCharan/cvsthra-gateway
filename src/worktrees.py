"""ParaDev-style isolated Git worktree orchestrator for parallel AI coding agents."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from src import db
from src.config import BASE_DIR

Runner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]
_TASK_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,48}$")
_SUBPROCESS_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
    }
)


def build_allowlisted_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a minimal allowlisted environment for worktree subprocesses."""
    source = base_env if base_env is not None else os.environ
    return {k: v for k, v in source.items() if k in _SUBPROCESS_ENV_ALLOWLIST}


def _default_runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=build_allowlisted_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def validate_task_name(task: str) -> str:
    """Validate task name to prevent path traversal or invalid git branch names."""
    cleaned = task.strip()
    if not _TASK_NAME_RE.match(cleaned):
        raise ValueError(
            "Task name must start with alphanumeric and use only a-z, A-Z, 0-9, '-', '_' (max 49)."
        )
    return cleaned


def _worktree_dir(repo_root: Path, task: str) -> Path:
    return repo_root / ".worktrees" / task


def _branch_name(task: str) -> str:
    return f"agent/{task}"


def create_worktree(
    task: str,
    *,
    repo_root: Path | None = None,
    base_branch: str = "main",
    runner: Runner = _default_runner,
) -> dict[str, Any]:
    """Create an isolated git worktree and branch agent/<task> under .worktrees/<task>."""
    root = repo_root if repo_root is not None else BASE_DIR
    safe_task = validate_task_name(task)
    wt_dir = _worktree_dir(root, safe_task)
    branch = _branch_name(safe_task)

    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    res = runner(["git", "worktree", "add", "-b", branch, str(wt_dir), base_branch], root)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"git worktree add failed for {safe_task}")

    return {"task": safe_task, "branch": branch, "path": str(wt_dir)}


def list_worktrees(
    *,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    runner: Runner = _default_runner,
) -> list[dict[str, Any]]:
    """List active agent/* worktrees joined with per-task SQLite spend."""
    root = repo_root if repo_root is not None else BASE_DIR
    res = runner(["git", "worktree", "list", "--porcelain"], root)
    if res.returncode != 0:
        return []

    task_spend = db.get_task_spend_map(db_path) if db_path is not None else {}
    entries: list[dict[str, Any]] = []
    current: dict[str, str] = {}

    def _flush() -> None:
        branch_ref = current.get("branch", "")
        if branch_ref.startswith("refs/heads/agent/"):
            task_name = branch_ref.removeprefix("refs/heads/agent/")
            spend_info = task_spend.get(task_name, {"requests": 0, "cost_usd": 0.0})
            entries.append(
                {
                    "task": task_name,
                    "branch": f"agent/{task_name}",
                    "path": current.get("worktree", ""),
                    "requests": spend_info["requests"],
                    "cost_usd": spend_info["cost_usd"],
                }
            )

    for line in res.stdout.splitlines():
        if not line.strip():
            if current:
                _flush()
                current = {}
            continue
        if " " in line:
            k, v = line.split(" ", 1)
            current[k] = v.strip()
    if current:
        _flush()

    return entries


def diff_worktree(
    task: str,
    *,
    repo_root: Path | None = None,
    base_branch: str = "main",
    runner: Runner = _default_runner,
) -> dict[str, str]:
    """Return committed diff stat vs base_branch and uncommitted status inside worktree."""
    root = repo_root if repo_root is not None else BASE_DIR
    safe_task = validate_task_name(task)
    wt_dir = _worktree_dir(root, safe_task)
    branch = _branch_name(safe_task)

    stat_res = runner(["git", "diff", "--stat", f"{base_branch}...{branch}"], root)
    status_res = runner(["git", "status", "--short"], wt_dir if wt_dir.exists() else root)
    return {
        "task": safe_task,
        "branch": branch,
        "diff_stat": stat_res.stdout.strip() or "(no committed diff)",
        "working_tree": status_res.stdout.strip() or "(clean)",
    }


def merge_worktree(
    task: str,
    *,
    repo_root: Path | None = None,
    base_branch: str = "main",
    runner: Runner = _default_runner,
) -> tuple[bool, str]:
    """Run pytest inside the worktree and merge agent/<task> into base_branch only if green."""
    root = repo_root if repo_root is not None else BASE_DIR
    safe_task = validate_task_name(task)
    wt_dir = _worktree_dir(root, safe_task)
    branch = _branch_name(safe_task)

    test_res = runner([sys.executable, "-m", "pytest", "-q"], wt_dir if wt_dir.exists() else root)
    if test_res.returncode != 0:
        return False, f"Tests failed in {safe_task}; merge aborted."

    co_res = runner(["git", "checkout", base_branch], root)
    if co_res.returncode != 0:
        return False, f"Failed to checkout {base_branch}: {co_res.stderr.strip()}"

    merge_res = runner(["git", "merge", "--no-ff", branch, "-m", f"merge: {branch}"], root)
    if merge_res.returncode != 0:
        return False, f"Merge failed for {branch}: {merge_res.stderr.strip()}"

    return True, f"Tests passed and merged {branch} into {base_branch}."


def remove_worktree(
    task: str,
    *,
    repo_root: Path | None = None,
    runner: Runner = _default_runner,
) -> tuple[bool, str]:
    """Remove isolated worktree and delete its agent/<task> branch."""
    root = repo_root if repo_root is not None else BASE_DIR
    safe_task = validate_task_name(task)
    wt_dir = _worktree_dir(root, safe_task)
    branch = _branch_name(safe_task)

    rm_res = runner(["git", "worktree", "remove", "--force", str(wt_dir)], root)
    if rm_res.returncode != 0:
        return False, rm_res.stderr.strip() or f"Failed to remove worktree {wt_dir}"

    runner(["git", "branch", "-D", branch], root)
    return True, f"Removed worktree {safe_task} and branch {branch}."
