# Contributing to CVSTHRA Gateway

Thank you for your interest in contributing to **CVSTHRA Gateway**!

## Development Setup

1. Fork the repository and clone your fork:
   ```bash
   git clone https://github.com/<your-username>/cvsthra-gateway.git
   cd cvsthra-gateway
   uv sync --locked
   ```
2. Create a feature branch from `main`:
   ```bash
   git checkout -b feat/your-change
   ```

## Before Opening a Pull Request

All PRs must pass the CI checks in [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

```bash
# Python lint & formatting
uv run ruff check .
uv run ruff format --check .

# Hermetic test suite (no external network calls)
uv run pytest -v --tb=short
```

If you modify files under `web/`, rebuild the static bundle so `src/ui/dist/` stays in sync:

```bash
cd web && npm ci && npm run build && cd ..
```

## Guidelines

- **No secrets in commits:** Never commit `.env`, API keys, tokens, logs, or `*.db` files (`gitleaks` runs in CI).
- **Keep tests hermetic:** Mock all upstream HTTP calls using `httpx.MockTransport`; tests must pass offline.
- **Cross-platform portability:** Avoid OS-specific shell scripts (`.sh`/`.ps1`); use Python (`pathlib`, UTF-8, LF endings).
- **Security invariants:** Preserve strict loopback binding (`127.0.0.1` / `::1`) and `GATEWAY_API_KEY` Bearer auth.
- **Code owners:** Changes to core gateway, budget, CLI, profile, or CI files require maintainer review via [`.github/CODEOWNERS`](.github/CODEOWNERS).
