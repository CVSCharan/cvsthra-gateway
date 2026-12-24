# CLAUDE.md — ORP Gateway

See [AGENTS.md](./AGENTS.md) for canonical project rules, architecture boundaries, and non-negotiables.

- **On-demand Skills (`.agents/skills/`):** Load only the skill matching the active task (`python-patterns`, `python-testing`, `backend-patterns`, `api-design`, `security-review`, `database-migrations`, `tdd-workflow`, `verification-loop`, `cost-aware-llm-pipeline`, `context-budget`).
- **Advisory Agent Roles (`.claude/agents/`):** `planner`, `architect`, `code-reviewer`, `security-reviewer`, `tdd-guide`, `build-error-resolver`, `database-reviewer`, `refactor-cleaner`, `doc-updater`, `release-guardian`.
- **Provenance & Policy:** [engineering/capabilities.lock.yaml](./engineering/capabilities.lock.yaml) (`auto_execute_hooks: false`, `global_install: false`).
