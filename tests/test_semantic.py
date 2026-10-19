"""Semantic search and graph lineage through the data layer."""
import pytest

import context_layer as cl

pytestmark = pytest.mark.integration

SLUG = "semantic-demo"


async def test_semantic_search_and_lineage():
    h1 = await cl.create_handoff(
        SLUG, "main",
        [{"text": "Use JWT", "rationale": "Stateless"}],
        ["Add refresh rotation"],
        "We decided to use JWT tokens for authentication because they are stateless "
        "and work across services. The login endpoint needs rate limiting.",
    )
    h2 = await cl.create_handoff(
        SLUG, "main",
        [{"text": "Added refresh", "rationale": "Closes theft window"}],
        ["Deploy to staging"],
        "Continued: implemented refresh token rotation to close the token theft "
        "window. Next is deploying to staging.",
        continues_from_id=str(h1["id"]),
    )

    hits = await cl.semantic_search_handoffs(
        "how do we handle login security and session tokens?")
    hit_ids = {str(hit["id"]) for hit in hits}
    assert {str(h1["id"]), str(h2["id"])} & hit_ids
    relevances = [hit["relevance"] for hit in hits]
    assert relevances == sorted(relevances, reverse=True)

    lineage = await cl.get_handoff_lineage(str(h2["id"]))
    assert [str(x["id"]) for x in lineage["continues_from"]] == [str(h1["id"])]
    parent = await cl.get_handoff_lineage(str(h1["id"]))
    assert [str(x["id"]) for x in parent["continued_by"]] == [str(h2["id"])]

    closed = await cl.close_handoff(str(h2["id"]))
    assert closed["status"] == "closed"
