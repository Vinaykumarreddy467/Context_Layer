#!/usr/bin/env python3
"""
Migration runner for Context Layer SurrealDB schema.

Usage:
    python scripts/run_migrations.py           # Apply all pending migrations
    python scripts/run_migrations.py --status  # Show migration status
    python scripts/run_migrations.py --fake 0003  # Mark migration as applied without running
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import context_layer as cl  # noqa: E402
from context_layer import migrations  # noqa: E402


async def run_migrations(fake_version: int | None = None) -> int:
    """Apply all pending migrations; returns a process exit code."""
    db = await cl._connect()
    try:
        if not migrations.discover():
            print("No migration files found.")
            return 0
        try:
            applied = await migrations.apply_pending(db, fake_version=fake_version)
        except migrations.MigrationError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"\nAll migrations complete ({len(applied)} applied).")
        return 0
    finally:
        await db.close()


async def show_status() -> int:
    """Show migration status."""
    db = await cl._connect()
    try:
        applied = await migrations.applied_versions(db)
        found = migrations.discover()
        if not found:
            print("No migration files found.")
            return 0
        print("Migration Status:")
        print("-----------------")
        for m in found:
            status = "APPLIED" if m.version in applied else "PENDING"
            print(f"  {m.version:04d} - {m.description}: {status}")
        return 0
    finally:
        await db.close()


def main() -> int:
    if "--status" in sys.argv:
        return asyncio.run(show_status())
    if "--fake" in sys.argv:
        try:
            version = int(sys.argv[sys.argv.index("--fake") + 1])
        except (IndexError, ValueError):
            print("Usage: python run_migrations.py --fake <version>")
            return 1
        return asyncio.run(run_migrations(fake_version=version))
    return asyncio.run(run_migrations())


if __name__ == "__main__":
    sys.exit(main())
