"""One canonical task slug: case and surrounding spaces don't split a project."""
import uuid

import pytest

import context_layer as cl
from context_layer.core import normalize_task_slug


@pytest.mark.parametrize("raw, expected", [
    ("Context_layer", "context_layer"),
    ("  Context_Layer\n", "context_layer"),
    ("already-lower", "already-lower"),
    ("", ""),
    (None, None),
])
def test_normalize_task_slug(raw, expected):
    assert normalize_task_slug(raw) == expected


@pytest.mark.integration
async def test_case_variants_share_one_history():
    base = f"slug-case-{uuid.uuid4().hex[:6]}"
    mixed = f"  {base.upper()} "
    created = await cl.create_handoff(
        task_slug=mixed, git_branch="main", decisions=[], next_steps=["Next"],
        raw_content=f"Handoff saved under a mixed-case slug {base}.",
    )
    assert created["task_slug"] == base

    latest = await cl.get_latest_handoff(base.title())
    assert str(latest["id"]) == str(created["id"])
    hits = await cl.search_handoffs("mixed-case slug", task_slug=base.upper())
    assert str(created["id"]) in {str(h["id"]) for h in hits}

    await cl.record_decision(task_slug=base.upper(), kind="decision", text="Use one slug",
                             rationale="Case variants are the same project")
    assert [d["text"] for d in await cl.list_decisions(base)] == ["Use one slug"]


@pytest.mark.integration
async def test_database_stores_slugs_lowercased_whatever_writes_them():
    """Migration 0006: a write that bypasses the code is normalized too."""
    created = await cl.create_handoff(
        task_slug="db-level-slug", git_branch="main", decisions=[], next_steps=[],
        raw_content=f"Direct write check {uuid.uuid4().hex}.",
    )
    db = await cl._connect()
    try:
        await db.query("UPDATE $id SET task_slug = '  Raw_Written_SLUG ';", {"id": created["id"]})
        rows = (await db.query("SELECT task_slug FROM $id;", {"id": created["id"]}))[0]
    finally:
        await db.close()
    assert rows[0]["task_slug"] == "raw_written_slug"
