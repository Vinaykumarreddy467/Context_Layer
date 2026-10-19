#!/usr/bin/env python3
"""Start SurrealDB with HTTP endpoint enabled for hooks."""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "data" / "handoffs.db"

sys.path.insert(0, str(ROOT))
from context_layer.env import load_local_env  # noqa: E402

load_local_env(ROOT / ".env")
SURREAL_URL = os.environ.get("SURREAL_URL", "ws://127.0.0.1:8010")
SURREAL_USER = os.environ.get("SURREAL_USER", "root")
SURREAL_PASS = os.environ.get("SURREAL_PASS", "")
SURREAL_NS = os.environ.get("SURREAL_NS", "dev")
SURREAL_DB = os.environ.get("SURREAL_DB", "context_layer")


def _db_reachable() -> bool:
    try:
        import asyncio
        from surrealdb import AsyncSurreal
        from context_layer.core import signin_params

        async def probe():
            db = AsyncSurreal(SURREAL_URL)
            await db.connect()
            await db.signin(signin_params(
                SURREAL_USER, SURREAL_PASS, SURREAL_NS, SURREAL_DB,
                os.environ.get("SURREAL_AUTH_LEVEL", "root").strip().lower(),
            ))
            await db.use(SURREAL_NS, SURREAL_DB)
            await db.query("INFO FOR DB;")
            await db.close()

        asyncio.run(probe())
        return True
    except Exception:
        return False


def main() -> int:
    from context_layer.core import SURREAL_ROOT_PASS, SURREAL_ROOT_USER

    if not SURREAL_ROOT_PASS:
        print("No root password set. Copy .env.example to .env and set SURREAL_PASS "
              "(or SURREAL_ROOT_PASS when SURREAL_USER is an app user).", file=sys.stderr)
        return 1

    if "--foreground" in sys.argv:
        # For service managers (systemd/launchd): run in the foreground so the
        # manager supervises and restarts the database itself.
        DB_DIR.parent.mkdir(parents=True, exist_ok=True)
        return subprocess.call(
            ["surreal", "start", "--username", SURREAL_ROOT_USER, "--password", SURREAL_ROOT_PASS,
             "--bind", "127.0.0.1:8010", f"rocksdb://{DB_DIR}"])

    if _db_reachable():
        print("SurrealDB already running")
        return 0

    DB_DIR.parent.mkdir(parents=True, exist_ok=True)
    log_path = DB_DIR.parent / "surrealdb.log"
    try:
        log_file = log_path.open("ab")
        try:
            proc = subprocess.Popen(
                ["surreal", "start", "--username", SURREAL_ROOT_USER, "--password", SURREAL_ROOT_PASS,
                 "--bind", "127.0.0.1:8010", f"rocksdb://{DB_DIR}"],
                stdout=log_file, stderr=subprocess.STDOUT,
            )
        finally:
            log_file.close()
    except FileNotFoundError:
        print("surreal binary not found on PATH. Install from https://surrealdb.com/install",
              file=sys.stderr)
        return 1

    # Wait for readiness with a bounded timeout; logs are drained to disk.
    for _ in range(30):
        time.sleep(1)
        if _db_reachable():
            print("SurrealDB started successfully")
            return 0
    else:
        detail = ""
        if proc.poll() is not None and log_path.is_file():
            detail = log_path.read_text(encoding="utf-8", errors="replace")[-1000:].strip()
        message = "SurrealDB did not become ready within 30 seconds"
        if detail:
            message += f". Startup detail: {detail}"
        else:
            message += f". Check logs at {log_path}"
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
