-- ============================================================
-- Migration 0005: decision ledger
-- ============================================================

-- Decisions and dead ends as first-class records per task, kept across
-- handoffs instead of being buried in each one's decisions array.
--   kind:   "decision" (settled choice + why) or "dead_end" (an approach that
--           failed or a pitfall, and why -- so agents don't retry it)
--   status: "settled" until a newer decision replaces it ("superseded")
-- text_hash (SHA-256 of the normalized text) keeps one record per statement.
DEFINE TABLE IF NOT EXISTS decision SCHEMAFULL;

DEFINE FIELD IF NOT EXISTS task_slug     ON decision TYPE string;
DEFINE FIELD IF NOT EXISTS kind          ON decision TYPE string ASSERT $value IN ["decision", "dead_end"];
DEFINE FIELD IF NOT EXISTS text          ON decision TYPE string;
DEFINE FIELD IF NOT EXISTS rationale     ON decision TYPE string DEFAULT "";
DEFINE FIELD IF NOT EXISTS status        ON decision TYPE string DEFAULT "settled"
    ASSERT $value IN ["settled", "superseded"];
DEFINE FIELD IF NOT EXISTS files         ON decision TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS source        ON decision TYPE option<record<handoff>>;
DEFINE FIELD IF NOT EXISTS superseded_by ON decision TYPE option<record<decision>>;
DEFINE FIELD IF NOT EXISTS text_hash     ON decision TYPE string;
DEFINE FIELD IF NOT EXISTS created_at    ON decision TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS updated_at    ON decision TYPE datetime DEFAULT time::now();

DEFINE INDEX IF NOT EXISTS decision_task_status_idx ON decision FIELDS task_slug, status;
DEFINE INDEX IF NOT EXISTS decision_unique_idx ON decision FIELDS task_slug, kind, text_hash UNIQUE;
