"""Shared fixtures for the Context Layer test suite.

Integration tests (``@pytest.mark.integration``) run against a throwaway
SurrealDB database, never the real ``context_layer`` one: SURREAL_DB must
name a database containing "test" (a random one is picked when unset). The
database is dropped and migrated before the session and dropped afterwards.

    pytest -m "not integration"            # unit tests, no database
    SURREAL_DB=context_layer_test3 pytest  # everything, against SurrealDB
"""
import asyncio
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

API_KEY = "test-key-123"

# Everything below must be set before context_layer is imported: it reads
# its settings at import time and loads .env only for keys not already set.
_requested_db = os.environ.get("SURREAL_DB")
if not _requested_db:
    os.environ["SURREAL_DB"] = f"context_layer_test_{uuid.uuid4().hex[:8]}"
elif "test" not in _requested_db.lower():
    raise pytest.UsageError(
        f"SURREAL_DB={_requested_db!r} does not look like a throwaway database. "
        "The test suite drops its database; use a name containing 'test'."
    )
os.environ["CONTEXT_LAYER_API_KEY"] = API_KEY
os.environ["ANTHROPIC_API_KEY"] = ""  # always use local extraction, never the paid API
os.environ.pop("CONTEXT_LAYER_TASK_SLUG", None)

from context_layer.env import load_local_env  # noqa: E402

load_local_env(ROOT / ".env")

import context_layer as cl  # noqa: E402


async def _drop_database() -> None:
    db = await cl._connect()
    try:
        await db.query(f"REMOVE DATABASE IF EXISTS `{cl.SURREAL_DB}`;")
    finally:
        await db.close()


@pytest.fixture(scope="session")
def surreal_db():
    """A freshly migrated throwaway database; dropped after the session."""
    assert "test" in cl.SURREAL_DB.lower(), cl.SURREAL_DB
    try:
        asyncio.run(_drop_database())
    except Exception as exc:
        pytest.fail(
            f"SurrealDB is not usable at {cl.SURREAL_URL} ({type(exc).__name__}: {exc}). "
            "Start it, or run only the unit tests with: pytest -m \"not integration\"",
            pytrace=False,
        )
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_migrations.py")],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    yield cl.SURREAL_DB
    asyncio.run(_drop_database())


@pytest.fixture(autouse=True)
def _integration_db(request):
    """Give every integration test the throwaway database."""
    if request.node.get_closest_marker("integration"):
        request.getfixturevalue("surreal_db")


@pytest.fixture(scope="session")
def codex_hook():
    """adapters/codex/hook.py loaded as a module (it is a script, not a package)."""
    spec = importlib.util.spec_from_file_location(
        "codex_hook", ROOT / "adapters" / "codex" / "hook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- MCP server over stdio -------------------------------------------------

HANG_DUMP_SECONDS = 60  # below McpServer.request's 120 s timeout

class McpServer:
    """Minimal JSON-RPC client for mcp_server.py over stdin/stdout."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        self._id = 0
        # Drain stderr continuously so the server can never block on a full
        # pipe, and keep the tail (logs, hang stack dumps) for failure messages.
        self._stderr = bytearray()
        self._stderr_task = asyncio.ensure_future(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        while chunk := await self.proc.stderr.read(4096):
            self._stderr += chunk
            del self._stderr[:-40_000]

    def stderr_tail(self, chars: int = 15_000) -> str:
        return self._stderr.decode(errors="replace")[-chars:]

    async def request(self, method: str, params: dict, timeout: float = 120) -> dict:
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        await self.proc.stdin.drain()
        while True:
            try:
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=timeout)
            except TimeoutError:
                raise TimeoutError(
                    f"MCP server did not answer {method} within {timeout:.0f} s; "
                    f"server stderr:\n{self.stderr_tail()}") from None
            if not line:
                await asyncio.sleep(0.2)  # let the drain task collect the last output
                raise RuntimeError(f"MCP server exited during {method}:\n{self.stderr_tail()}")
            response = json.loads(line)
            if response.get("id") == self._id:  # skip notifications
                return response

    async def close(self) -> None:
        if self.proc.returncode is None:
            self.proc.terminate()
        await self.proc.wait()
        self._stderr_task.cancel()

    async def call_tool(self, name: str, arguments: dict, timeout: float = 120):
        """Call a tool and return its result decoded from the first text block."""
        response = await self.request("tools/call", {"name": name, "arguments": arguments},
                                      timeout=timeout)
        result = response["result"]
        assert not result.get("isError"), result
        text = result["content"][0]["text"] if result["content"] else ""
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    async def tool_names(self) -> list[str]:
        response = await self.request("tools/list", {})
        return [tool["name"] for tool in response["result"]["tools"]]


@pytest.fixture
async def mcp_server(surreal_db):
    """Spawn mcp_server.py against the throwaway database and initialize it."""
    # The server runs under faulthandler: if it is still alive after
    # HANG_DUMP_SECONDS it prints every thread's stack to stderr, so a hung
    # request fails with the stacks showing where it is stuck.
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        "import faulthandler, runpy, sys; "
        "faulthandler.dump_traceback_later(float(sys.argv[1]), repeat=True); "
        "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')",
        str(HANG_DUMP_SECONDS), str(ROOT / "mcp_server.py"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(ROOT),
    )
    server = McpServer(proc)
    try:
        response = await server.request("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        })
        assert response["result"]["serverInfo"]["name"] == "context-layer"
        proc.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        await proc.stdin.drain()
        yield server
    finally:
        await server.close()


# --- REST API server -------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ApiClient:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def request(self, method: str, path: str, body=None, key: str = API_KEY,
                raw: bytes | None = None):
        data = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(
            self.base + path, method=method, data=data,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())


@pytest.fixture(scope="session")
def api_server(surreal_db):
    """Run scripts/api_server.py against the throwaway database."""
    port = _free_port()
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "api_server.py"),
         "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    client = ApiClient(port)
    try:
        deadline = time.time() + 120
        while True:
            try:
                if client.request("GET", "/health")[0] == 200:
                    break
            except OSError:
                pass
            if server.poll() is not None or time.time() > deadline:
                raise RuntimeError("API server did not become ready")
            time.sleep(0.5)
        yield client
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
