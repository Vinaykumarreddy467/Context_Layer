#!/usr/bin/env python3
"""Back up the Context Layer database with `surreal export`, keeping the newest N.

Usage:
    python scripts/backup_db.py                 # data/backups/<db>-<timestamp>.surql
    python scripts/backup_db.py --keep 14 --dir /path/to/backups
    python scripts/backup_db.py --restore data/backups/<file>.surql   # into a NEW database

Uses the root login (SURREAL_ROOT_USER/PASS, or SURREAL_USER/PASS when root).
Restore never overwrites: it imports into --into (default <db>_restored); point
SURREAL_DB at it, or copy rows across, once you have checked the contents.
"""
import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_layer import core  # noqa: E402
from context_layer.log import configure_logging  # noqa: E402

log = configure_logging("backup")


def _http_endpoint() -> str:
    url = urlsplit(core.SURREAL_URL)
    scheme = "https" if url.scheme == "wss" else "http"
    return f"{scheme}://{url.netloc}"


def _surreal(*args: str) -> subprocess.CompletedProcess:
    exe = shutil.which("surreal")
    if not exe:
        raise SystemExit("`surreal` is not on PATH; install it from https://surrealdb.com/install")
    env = {**os.environ, "SURREAL_USER": core.SURREAL_ROOT_USER, "SURREAL_PASS": core.SURREAL_ROOT_PASS}
    return subprocess.run([exe, *args], env=env, capture_output=True, text=True)


def backup(directory: Path, keep: int) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"{core.SURREAL_DB}-{stamp}.surql"
    result = _surreal("export", "--endpoint", _http_endpoint(),
                      "--namespace", core._tenant_ns(core.SURREAL_NS),
                      "--database", core.SURREAL_DB, str(target))
    if result.returncode != 0:
        target.unlink(missing_ok=True)
        raise SystemExit(f"export failed: {result.stderr.strip() or result.stdout.strip()}")
    text = target.read_text(encoding="utf-8", errors="replace")
    if "handoff" not in text:
        target.unlink(missing_ok=True)
        raise SystemExit("export looks empty (no handoff table); not keeping it")
    old = sorted(directory.glob(f"{core.SURREAL_DB}-*.surql"))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
    log.info("backup written: %s (%d bytes); pruned %d old", target, target.stat().st_size, len(old))
    return target


def restore(file: Path, into: str) -> None:
    if into == core.SURREAL_DB:
        raise SystemExit("refusing to import over the live database; choose a different --into")
    result = _surreal("import", "--endpoint", _http_endpoint(),
                      "--namespace", core._tenant_ns(core.SURREAL_NS), "--database", into, str(file))
    if result.returncode != 0:
        raise SystemExit(f"import failed: {result.stderr.strip() or result.stdout.strip()}")
    log.info("restored %s into database %s", file, into)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", type=Path, default=ROOT / "data" / "backups")
    parser.add_argument("--keep", type=int, default=14, help="backups to keep (0 = keep all)")
    parser.add_argument("--restore", type=Path, help="import this backup into a new database")
    parser.add_argument("--into", help="target database for --restore (default <db>_restored)")
    args = parser.parse_args()
    if args.restore:
        restore(args.restore, args.into or f"{core.SURREAL_DB}_restored")
    else:
        print(backup(args.dir, args.keep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
