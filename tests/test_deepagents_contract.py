from pathlib import Path

from agent_fakes import FakeModel, _final, _tool_call
from langgraph.checkpoint.memory import InMemorySaver

from oh_my_minicode.agent import build_agent, build_model
from oh_my_minicode.deepagents_contract import (
    APPROVAL_ACTIONS_KEY,
    APPROVAL_REVIEWS_KEY,
    HARNESS_PROVIDER,
    STREAM_INTERRUPTS_KEY,
    STREAM_MODEL_NODE,
    STREAM_TOOLS_NODE,
    build_task_request,
)
from oh_my_minicode.permission import PermissionMode


def test_harness_provider_matches_model_ls_provider():
    assert build_model("dummy", None)._get_ls_params()["ls_provider"] == HARNESS_PROVIDER


def test_task_request_resets_skills_metadata():
    assert build_task_request("hello") == {
        "messages": [{"role": "user", "content": "hello"}],
        "skills_metadata": None,
    }


def test_deepagents_stream_node_names(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("read_file", {"file_path": "/missing"}, "c1"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, permission=PermissionMode.TRUSTED_AUTO)
    updates = list(
        agent.stream(
            build_task_request("read"),
            config={"configurable": {"thread_id": "contract-nodes"}},
            stream_mode="updates",
        )
    )

    node_names = {name for update in updates for name in update}
    assert {STREAM_MODEL_NODE, STREAM_TOOLS_NODE} <= node_names


def test_deepagents_interrupt_payload_shape(tmp_path: Path):
    fake = FakeModel(
        responses=[
            _tool_call("execute", {"command": "echo hi"}, "c1"),
            _final("done"),
        ]
    )
    agent = build_agent(fake, tmp_path, checkpointer=InMemorySaver())
    updates = list(
        agent.stream(
            build_task_request("run"),
            config={"configurable": {"thread_id": "contract-interrupt"}},
            stream_mode="updates",
        )
    )

    interrupt_update = next(update for update in updates if STREAM_INTERRUPTS_KEY in update)
    payload = interrupt_update[STREAM_INTERRUPTS_KEY][0].value
    assert {APPROVAL_ACTIONS_KEY, APPROVAL_REVIEWS_KEY} <= set(payload)
    assert payload[APPROVAL_ACTIONS_KEY][0]["name"] == "execute"
    review = payload[APPROVAL_REVIEWS_KEY][0]
    assert review["action_name"] == "execute"
    assert {"approve", "reject"} <= set(review["allowed_decisions"])
