# Gate 0.1F.4B.2 — Controlled Gateway Source Integration Report

- **Status:** `COMPLETE — GATEWAY INTEGRATED · DOCUMENTATION CLOSURE READY`
- **PR:** https://github.com/CVSCharan/orp-gateway/pull/32
- **Merged At:** `2026-12-24T21:12:07Z` (`--merge`)
- **Pre-Merge `main` SHA:** `e6e5fc762d26565842d9613f83feb5adcedb7969`
- **PR #32 HEAD SHA:** `961c8d7e6c8d3e22f0f4ca3c687b028817f26b34`
- **Merged `main` SHA:** `619df1b746d4322421061507dd8b626f108e5d93`

---

## 1. Evidence Matrix (Verification Scope Distinguished)

| Surface | Status Category | Observed Evidence |
| :--- | :--- | :--- |
| **Remote `CI` on `main` (`619df1b`)** | **Verified on merged `main`** | Run [`51667836511`](https://github.com/CVSCharan/orp-gateway/actions/runs/51667836511): **5/5 `success`** (`secret-scan`, `test (ubuntu-latest)`, `test (macos-latest)`, `test (windows-latest)`, `web-build`) |
| **Local Python & Web Suites + Build** | **Verified on merged `main`** | `170/170` pytest, `12/12` Vitest, `ruff check`/`format --check` clean (63 files), `uv build --wheel --sdist` (`0.7.2`), `gitleaks` (`0` leaks) |
| **Installed CLI Aliases (`orp-gateway`, `cvsthra-gateway`, `cvsthra`)** | **Verified on merged `main`** | Merged `619df1b` wheel installed in `/tmp/cvsthra-merged-venv`; all 3 executables returned `orp-gateway 0.7.2` |
| **MCP Aliases (`cvsthra_*`/`orp_*`) & Dual `X-Cvsthra-*`/`X-Orp-*` Headers** | **Verified on merged `main`** | Covered by `tests/test_rebrand_compat.py` inside `170/170` pytest on `619df1b` |
| **`platformdirs` & `launchd` Conflict Prevention** | **Verified on merged `main`** | Covered by `tests/test_rebrand_compat.py` inside `170/170` pytest on `619df1b` |
| **`main ↔ 0.1F` Package Upgrade / Downgrade** | **Verified on equivalent commit (`961c8d7`)** | Code/wheel identical to `619df1b`: `e6e5fc7` → `961c8d7` (`--force-reinstall`) → `e6e5fc7` in `/tmp/cvsthra-upg-venv2` (`orp-gateway 0.7.2`) |
| **SQLite `PRAGMA integrity_check` & Credential Usability** | **Verified on equivalent commit (`961c8d7`)** | `PRAGMA integrity_check == "ok"`, `requests: 1`, `chat_messages: 1`, `resolve_custom_target` returned `"sk-fixture-123456"` without rotation |
| **Offline Gateway UI & Local `.woff2` Fonts** | **Verified on equivalent commit (`961c8d7`)** | `src/ui/dist/` unchanged in `619df1b`: non-loopback requests aborted, rendered `CVSTHRA Gateway — Local AI Gateway` (`40578` bytes, `12` `.woff2` assets) |
| **`https://orp.charan-cvs.dev/` HTTP `200`** | **Reachability check only** | HTTP `200` observed (`orp-cloud` `origin/main` @ `d63e01e`, PR #12 unmerged @ `1e5fb78`); not proof of full DB/auth health |
| **Live `launchd` Swap / Trademark Portals** | **Not verified** | Personal live service untouched; official trademark portals require manual query |
| **Live Cloud ↔ Gateway Synchronization** | **Not applicable** | Deferred to Phase 1A (`@cvsthra/contracts`) |

---

## 2. Ecosystem Release Status & Rollback
- **Gateway compatibility source integration:** `COMPLETE` (`619df1b`)
- **Gateway public package release:** `HOLD` (version remains `0.7.2`; unpublished)
- **Cloud compatibility integration (PR #12):** `HOLD` (Draft @ `1e5fb78`)
- **Trademark clearance:** `PENDING` ([`brand-clearance-worksheet.md`](./brand-clearance-worksheet.md))
- **Registry ownership:** `UNVERIFIED` · **Public rebranding:** `NOT AUTHORIZED` · **Phase 1A:** awaiting separate authorization
- **Rollback:** `git revert -m 1 619df1b746d4322421061507dd8b626f108e5d93` via PR against `main`.
