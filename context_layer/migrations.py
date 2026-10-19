"""Versioned schema migrations for the Context Layer SurrealDB database.

Single implementation shared by the MCP server's startup path and
scripts/run_migrations.py. Each pending sql/migrations/NNNN_name.surql file
runs in one transaction together with its schema_version record, so a
failing migration leaves neither half-applied schema nor a false record.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "sql" / "migrations"
MIGRATION_NAME_RE = re.compile(r"^(\d{4})_(.+)\.surql$")
# A USE statement would silently redirect the migration (and its version
# record) to another namespace/database, so migrations must not contain one.
USE_STATEMENT_RE = re.compile(r"^\s*USE\s+(NS|NAMESPACE|DB|DATABASE)\b", re.IGNORECASE | re.MULTILINE)

VERSION_TABLE_SQL = """
DEFINE TABLE IF NOT EXISTS schema_version SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS version ON schema_version TYPE int;
DEFINE FIELD IF NOT EXISTS applied_at ON schema_version TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS description ON schema_version TYPE string;
DEFINE INDEX IF NOT EXISTS version_idx ON schema_version FIELDS version UNIQUE;
"""


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    path: Path


class MigrationError(RuntimeError):
    """A migration failed; its transaction was rolled back."""


def discover(migrations_dir: Path = MIGRATIONS_DIR, log: Callable[[str], None] = print) -> list[Migration]:
    """Return migrations sorted by version; misnamed files are reported and skipped."""
    found = []
    for path in sorted(migrations_dir.glob("*.surql")):
        match = MIGRATION_NAME_RE.match(path.name)
        if not match:
            log(f"  Skipping {path.name}: invalid name format (expected 0001_name.surql)")
            continue
        found.append(Migration(int(match.group(1)), match.group(2).replace("_", " "), path))
    versions = [m.version for m in found]
    duplicates = sorted({v for v in versions if versions.count(v) > 1})
    if duplicates:
        raise MigrationError(f"duplicate migration versions: {duplicates}")
    return found


async def applied_versions(db) -> set[int]:
    await db.query(VERSION_TABLE_SQL)
    result = await db.query("SELECT version FROM schema_version ORDER BY version;")
    rows = result[0] if result and isinstance(result[0], list) else (result or [])
    return {int(r["version"]) for r in rows if isinstance(r, dict) and r.get("version") is not None}


async def apply_pending(
    db,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
    fake_version: int | None = None,
    log: Callable[[str], None] = print,
) -> list[int]:
    """Apply every pending migration in version order; returns the versions applied.

    fake_version records that one migration as applied without running it
    (for schema changes already made by hand).
    """
    applied = await applied_versions(db)
    done = []
    for migration in discover(migrations_dir, log):
        if migration.version in applied:
            continue
        label = f"{migration.version:04d}: {migration.description}"
        record = "CREATE schema_version SET version = $version, description = $description;"
        params = {"version": migration.version, "description": migration.description}
        if fake_version == migration.version:
            await db.query(record, params)
            log(f"  Faked migration {label}")
            continue
        log(f"  Applying migration {label}...")
        sql = migration.path.read_text(encoding="utf-8").strip().rstrip(";")
        if USE_STATEMENT_RE.search(sql):
            raise MigrationError(
                f"migration {label} contains a USE statement; remove it so the runner's "
                "SURREAL_NS / SURREAL_DB selection applies")
        query = f"BEGIN TRANSACTION;\n{sql};\n{record}\nCOMMIT TRANSACTION;"
        try:
            raw = await db.query_raw(query, params)
        except Exception as exc:
            raise MigrationError(f"migration {label} failed and was rolled back: {exc}") from exc
        error = _first_error(raw)
        if error:
            raise MigrationError(f"migration {label} failed and was rolled back: {error}")
        done.append(migration.version)
    return done


def _first_error(raw) -> str | None:
    """The root-cause message from a raw query response, if any statement failed.

    Once one statement fails, SurrealDB reports every other statement in the
    transaction as "not executed", so skip those to surface the real error.
    """
    if not isinstance(raw, dict):
        return None
    if raw.get("error"):
        error = raw["error"]
        return error.get("message", str(error)) if isinstance(error, dict) else str(error)
    errors = [str(s.get("result")) for s in raw.get("result") or []
              if isinstance(s, dict) and s.get("status") == "ERR"]
    if not errors:
        return None
    return next((e for e in errors if "not executed due to a failed transaction" not in e
                 and "Cannot COMMIT" not in e), errors[0])
