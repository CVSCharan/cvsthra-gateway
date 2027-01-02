-- Schema v6: Council governance integration
-- Adds council-specific tables and enhances existing structures

PRAGMA user_version = 6;

-- Council constitution ledger table
CREATE TABLE IF NOT EXISTS constitution_ledger (
    version INTEGER PRIMARY KEY,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sha256_hash TEXT NOT NULL,
    parent_version INTEGER,
    changes_summary TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Enhanced agent_approvals with governance action types
ALTER TABLE agent_approvals ADD COLUMN governance_action_type TEXT
    CHECK(governance_action_type IN ('constitution_create', 'constitution_modify', 'permission_grant', 'budget_reserve', 'interrupt_confirm', 'redirect_approve'));

-- Index for governance action type queries
CREATE INDEX IF NOT EXISTS idx_agent_approvals_governance_action
    ON agent_approvals(governance_action_type, status);

-- Policy inheritance tracking
CREATE TABLE IF NOT EXISTS policy_inheritance_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_agent_id TEXT NOT NULL,
    to_agent_id TEXT NOT NULL,
    inherited_tool_allowances TEXT NOT NULL DEFAULT '[]',
    inherited_tool_denials TEXT NOT NULL DEFAULT '[]',
    inherited_model_allowances TEXT NOT NULL DEFAULT '[]',
    inherited_model_denials TEXT NOT NULL DEFAULT '[]',
    inherited_budget_usd REAL NOT NULL DEFAULT 0.0,
    inherited_runtime_seconds INTEGER NOT NULL DEFAULT NULL,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    source_policy_version INTEGER NOT NULL
);

-- Index for inheritance lookups
CREATE INDEX IF NOT EXISTS idx_policy_inheritance_from_to
    ON policy_inheritance_log(from_agent_id, to_agent_id);

-- Budget reconciliation audit trail
CREATE TABLE IF NOT EXISTS budget_reconciliation_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id TEXT NOT NULL,
    previous_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL DEFAULT (datetime('now')),
    reconciliation_note TEXT,
    old_reserved_usd REAL NOT NULL DEFAULT 0.0,
    new_reserved_usd REAL NOT NULL DEFAULT 0.0
);

-- Index for audit queries
CREATE INDEX IF NOT EXISTS idx_budget_reconciliation_reservation
    ON budget_reconciliation_audit(reservation_id);

-- V6: Revised budget_reservations with governance fields
ALTER TABLE budget_reservations ADD COLUMN governance_approved INTEGER NOT NULL DEFAULT 0
    CHECK(governance_approved IN (0, 1));

-- Index for governance-approved reservations
CREATE INDEX IF NOT EXISTS idx_budget_reservations_governance_approved
    ON budget_reservations(governance_approved, month);

-- V6: Enhanced interrupt records with redirect information
ALTER TABLE interrupt_records ADD COLUMN redirect_id TEXT
    REFERENCES redirect_records(redirect_id);

-- Index for interrupt-redirect queries
CREATE INDEX IF NOT EXISTS idx_interrupt_redirect
    ON interrupt_records(redirect_id);

-- V6: Audit trail for all schema mutations
CREATE TABLE IF NOT EXISTS schema_migration_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_version INTEGER NOT NULL,
    to_version INTEGER NOT NULL,
    migrated_by TEXT NOT NULL,
    migrated_at TEXT NOT NULL DEFAULT (datetime('now')),
    success INTEGER NOT NULL DEFAULT 1 CHECK(success IN (0, 1)),
    error_note TEXT,
    records_affected INTEGER NOT NULL DEFAULT 0
);

-- Index for migration audit
CREATE INDEX IF NOT EXISTS idx_schema_migration_versions
    ON schema_migration_audit(from_version, to_version);
