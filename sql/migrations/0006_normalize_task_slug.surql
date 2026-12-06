-- ============================================================
-- Migration 0006: one canonical form for task_slug
-- ============================================================

-- Slugs were compared exactly, so "Context_layer" and "context_layer"
-- split one project into two histories. The code now trims and lowercases
-- every slug (core.normalize_task_slug); these VALUE clauses make the
-- database store the same form whatever writes to it, and the UPDATEs
-- bring existing records in line.
DEFINE FIELD OVERWRITE task_slug ON handoff TYPE string
    VALUE string::lowercase(string::trim($value));
DEFINE FIELD OVERWRITE task_slug ON decision TYPE string
    VALUE string::lowercase(string::trim($value));

UPDATE handoff SET task_slug = string::lowercase(string::trim(task_slug))
    WHERE task_slug != string::lowercase(string::trim(task_slug));
UPDATE decision SET task_slug = string::lowercase(string::trim(task_slug))
    WHERE task_slug != string::lowercase(string::trim(task_slug));
