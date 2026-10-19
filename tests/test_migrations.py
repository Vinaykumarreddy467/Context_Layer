"""The migration runner applies every migration once to the throwaway database."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

import context_layer as cl

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_VERSIONS = sorted(
    int(re.match(r"(\d{4})_", mf.name).group(1))
    for mf in (ROOT / "sql" / "migrations").glob("*.surql")
)


async def _applied_versions() -> list[int]:
    db = await cl._connect()
    try:
        result = await db.query("SELECT version FROM schema_version;")
    finally:
        await db.close()
    return sorted(row["version"] for row in result[0])


async def test_all_migrations_recorded():
    assert await _applied_versions() == EXPECTED_VERSIONS
    db = await cl._connect()
    try:
        info = await db.query("INFO FOR DB;")
    finally:
        await db.close()
    assert {"handoff", "continues_from", "schema_version"} <= set(info[0]["tables"])


async def test_rerun_is_idempotent():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_migrations.py")],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert await _applied_versions() == EXPECTED_VERSIONS
