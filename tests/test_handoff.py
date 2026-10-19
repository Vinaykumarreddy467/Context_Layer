"""Create a handoff, then resume it through the data layer."""
import pytest

import context_layer as cl

pytestmark = pytest.mark.integration


async def test_create_then_resume():
    handoff = await cl.create_handoff(
        task_slug="test-task",
        git_branch="main",
        decisions=[{"text": "Testing the setup", "rationale": "Sanity check"}],
        next_steps=["Confirm this works"],
        raw_content="First test handoff.",
    )
    assert handoff["status"] == "open"
    assert handoff["task_slug"] == "test-task"

    resumed = await cl.resume_handoff("test-task")
    assert str(resumed["id"]) == str(handoff["id"])
    assert resumed["status"] == "resumed"
    assert resumed["next_steps"] == ["Confirm this works"]


async def test_resume_unknown_task_returns_none():
    assert await cl.resume_handoff("no-such-task") is None
