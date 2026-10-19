"""The adapters' _latest_handoff_id query returns the newest handoff for a slug."""
import pytest

import context_layer as cl

pytestmark = pytest.mark.integration


async def test_latest_handoff_id(codex_hook):
    assert await codex_hook._latest_handoff_id("adapter-query-empty") is None

    await cl.create_handoff("adapter-query", "main", [], [], "older adapter handoff")
    newer = await cl.create_handoff("adapter-query", "main", [], [], "newer adapter handoff")
    assert await codex_hook._latest_handoff_id("adapter-query") == str(newer["id"])
