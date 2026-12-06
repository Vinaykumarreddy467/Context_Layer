"""Embedding model location and loading, and MCP startup not waiting for it."""
import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import fastembed
import pytest

from context_layer import core

ROOT = Path(__file__).resolve().parent.parent


def test_model_cache_defaults_to_the_checkout(monkeypatch):
    monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
    assert core.embedding_cache_dir() == ROOT / "data" / "models"


def test_model_cache_honours_fastembed_cache_path(monkeypatch, tmp_path):
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path))
    assert core.embedding_cache_dir() == tmp_path


def test_model_loads_once_into_the_cache_dir(monkeypatch, tmp_path):
    calls = []

    class FakeEmbedding:
        def __init__(self, model_name, cache_dir):
            calls.append((model_name, cache_dir))
            time.sleep(0.05)  # long enough for the other threads to arrive

    monkeypatch.setattr(fastembed, "TextEmbedding", FakeEmbedding)
    monkeypatch.setattr(core, "_embedder", None)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path))

    threads = [threading.Thread(target=core._load_embedder) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    asyncio.run(core._ensure_embedder_loaded())

    assert calls == [(core.EMBEDDING_MODEL, str(tmp_path))]
    assert isinstance(core._embedder, FakeEmbedding)


def test_tokenizer_loads_on_first_use_into_the_model_cache(monkeypatch, tmp_path):
    if core.tiktoken is None:
        pytest.skip("tiktoken is not installed")
    requested = []

    class FakeEncoding:
        def encode(self, text):
            return text.split()

    def get_encoding(name):
        requested.append((name, os.environ.get("TIKTOKEN_CACHE_DIR")))
        return FakeEncoding()

    for name in ("TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.setenv(name, "")  # recorded, so teardown restores the original
        monkeypatch.delenv(name)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path))
    monkeypatch.setattr(core, "_enc", None)
    monkeypatch.setattr(core.tiktoken, "get_encoding", get_encoding)

    assert core._count_tokens("three short words") == 3
    assert core._count_tokens("again") == 1
    assert requested == [("cl100k_base", str(tmp_path / "tiktoken"))]


def test_mcp_starts_serving_before_the_model_loads(monkeypatch):
    from context_layer import server

    release, loaded = threading.Event(), threading.Event()

    def slow_load():
        release.wait(10)
        loaded.set()

    served = []
    monkeypatch.setenv("CONTEXT_LAYER_LOG_FILE", "-")
    monkeypatch.setattr(server, "_ensure_surreal", lambda: None)
    monkeypatch.setattr(server.cl.core, "_load_embedder", slow_load)
    monkeypatch.setattr(server.mcp, "run", lambda *a, **k: served.append(loaded.is_set()))

    assert server.main() == 0
    assert served == [False], "mcp.run() should start while the model is still loading"
    release.set()
    assert loaded.wait(5)


@pytest.mark.integration
async def test_mcp_handshake_does_not_depend_on_the_model(tmp_path):
    from conftest import McpServer

    blocker = tmp_path / "a-file"
    blocker.write_text("", encoding="utf-8")
    env = {**os.environ,
           # A cache path under a regular file: loading the model fails at once.
           "FASTEMBED_CACHE_PATH": str(blocker / "models"),
           "CONTEXT_LAYER_LOG_FILE": "-"}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "mcp_server.py"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, cwd=str(ROOT), env=env,
    )
    server = McpServer(proc)
    try:
        response = await server.request("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        }, timeout=60)
        assert response["result"]["serverInfo"]["name"] == "context-layer"
        proc.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        await proc.stdin.drain()

        # Tools that don't embed keep working; ones that do report the error.
        text = await server.request("tools/call", {
            "name": "search_handoffs", "arguments": {"query": "anything"}})
        assert not text["result"].get("isError"), text
        semantic = await server.request("tools/call", {
            "name": "semantic_search_handoffs", "arguments": {"query": "anything"}})
        assert semantic["result"].get("isError"), semantic
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


# --- Windows loader-lock deadlock (CI hang in test_mcp_semantic) -----------
# Importing fastembed's native libraries on a worker thread while another
# thread is being started deadlocked on Windows. They must be imported on the
# main / event-loop thread before any worker thread touches the model.

def test_import_embedding_runtime_loads_the_native_libraries():
    core.import_embedding_runtime()
    for name in ("numpy", "onnxruntime", "tokenizers"):
        assert name in sys.modules, name


def test_mcp_imports_the_runtime_before_starting_the_warmup_thread(monkeypatch):
    from context_layer import server

    events = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            events.append("thread started")

    monkeypatch.setenv("CONTEXT_LAYER_LOG_FILE", "-")
    monkeypatch.setattr(server, "_ensure_surreal", lambda: None)
    monkeypatch.setattr(server.cl.core, "import_embedding_runtime",
                        lambda: events.append("runtime imported"))
    monkeypatch.setattr(server.threading, "Thread", RecordingThread)
    monkeypatch.setattr(server.mcp, "run", lambda *a, **k: events.append("serving"))

    assert server.main() == 0
    assert events == ["runtime imported", "thread started", "serving"]


@pytest.mark.parametrize("call", ["embed", "ensure_loaded"])
def test_async_paths_import_the_runtime_on_the_event_loop_thread(monkeypatch, call):
    imported_on = []
    monkeypatch.setattr(core, "_embedder", None)
    monkeypatch.setattr(core, "import_embedding_runtime",
                        lambda: imported_on.append(threading.get_ident()))
    monkeypatch.setattr(core, "_embed", lambda text: [0.0])
    monkeypatch.setattr(core, "_load_embedder", lambda: None)

    coro = core._embed_async("x") if call == "embed" else core._ensure_embedder_loaded()
    asyncio.run(coro)
    assert imported_on == [threading.get_ident()]
