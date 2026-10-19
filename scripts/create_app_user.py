#!/usr/bin/env python3
"""Create a least-privilege SurrealDB user for Context Layer.

The app otherwise signs in as root. This defines a database-level user
(EDITOR role: read/write and schema changes in SURREAL_NS/SURREAL_DB only,
no access to other databases or to user management) using the root
credentials from .env.

Usage:
    python scripts/create_app_user.py                  # print the .env lines to use
    python scripts/create_app_user.py --write-env      # also switch .env to the new user
    python scripts/create_app_user.py --username cl_app --password <pw>
"""
import argparse
import asyncio
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_layer.env import load_local_env  # noqa: E402

load_local_env(ROOT / ".env")

from surrealdb import AsyncSurreal  # noqa: E402

from context_layer import core  # noqa: E402

USERNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
# DEFINE USER only takes a string literal, so keep passwords free of quotes,
# backslashes and control characters.
PASSWORD_RE = re.compile(r'^[^"\\\x00-\x1f]{12,128}$')


async def create_user(username: str, password: str) -> None:
    db = AsyncSurreal(core.SURREAL_URL)
    await db.connect()
    try:
        await db.signin({"username": core.SURREAL_ROOT_USER, "password": core.SURREAL_ROOT_PASS})
        ns = core._tenant_ns(core.SURREAL_NS)
        await db.use(ns, core.SURREAL_DB)
        # Both values are validated in main(); DEFINE USER doesn't accept parameters.
        await db.query(
            f'DEFINE USER OVERWRITE {username} ON DATABASE PASSWORD "{password}" ROLES EDITOR;'
        )
    finally:
        await db.close()


def update_env(env_path: Path, values: dict[str, str]) -> None:
    """Set KEY=VALUE lines in .env, replacing existing keys and appending new ones."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    remaining = dict(values)
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            out.append(f"{key}={remaining.pop(key)}")
        else:
            out.append(line)
    out.extend(f"{k}={v}" for k, v in remaining.items())
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--username", default="context_layer_app")
    parser.add_argument("--password", help="defaults to a random 32-character password")
    parser.add_argument("--write-env", action="store_true",
                        help="switch .env to the new user, keeping root for starting the DB")
    args = parser.parse_args()

    if not USERNAME_RE.match(args.username):
        parser.error("username must be letters, digits and underscores")
    if args.password and not PASSWORD_RE.match(args.password):
        parser.error("password must be 12-128 characters without quotes, backslashes "
                     "or control characters")
    if core.SURREAL_AUTH_LEVEL != "root" and not core.SURREAL_ROOT_PASS:
        print("SURREAL_ROOT_USER / SURREAL_ROOT_PASS must be set to create users.", file=sys.stderr)
        return 1
    password = args.password or secrets.token_urlsafe(24)

    asyncio.run(create_user(args.username, password))
    print(f"Created database user '{args.username}' on "
          f"{core._tenant_ns(core.SURREAL_NS)}/{core.SURREAL_DB} (role EDITOR).")

    values = {
        "SURREAL_ROOT_USER": core.SURREAL_ROOT_USER,
        "SURREAL_ROOT_PASS": core.SURREAL_ROOT_PASS,
        "SURREAL_USER": args.username,
        "SURREAL_PASS": password,
        "SURREAL_AUTH_LEVEL": "database",
    }
    if args.write_env:
        update_env(ROOT / ".env", values)
        print("Updated .env: the app now signs in as this user; root is kept only to start "
              "the database and manage users. Restart MCP clients to pick it up.")
    else:
        print("Set these in .env to use it (rerun with --write-env to do it automatically):")
        for key in ("SURREAL_USER", "SURREAL_AUTH_LEVEL"):
            print(f"  {key}={values[key]}")
        print("  SURREAL_PASS=<the password you chose>" if args.password
              else f"  SURREAL_PASS={password}")
        print("  SURREAL_ROOT_USER / SURREAL_ROOT_PASS = your current root credentials")
    return 0


if __name__ == "__main__":
    sys.exit(main())
