# Purpose: §12 step 3 + 5 + 6 acceptance for the minimal graph —
# topology (node set, worker->supervisor edges, no static supervisor
# edge), supervisor wiring of GraphDeps into decide_next, empty runs
# that reach END, and the review loop limit (§1.4).
# Scenarios: compile + topology assertion; deps max_review_attempts
# reaching the routing table; skip-checkpoints run to done; human
# stop run to stopped; checkpoint interrupt payload + approve/stop
# resume (§1.5); generated_files carrying the add reducer (§3.1);
# always-fail fake reviewer escalating to the human checkpoint
# after 3 rounds instead of looping forever.

import json
import sys
from operator import add
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START

from validation_agent.graph import build_graph
from langgraph.types import Command

from validation_agent.nodes import GraphDeps, make_supervisor_node
from validation_agent.state import AgentState


def _completed_state(**overrides):
    """One-step plan, its file generated, review passed."""
    state = AgentState(
        pack_root="test_root",
        requirements=[],
        plan={
            "steps": [
                {
                    "step": "generate_automation",
                    "requirement_id": "PW-001",
                    "skill": "generate-tests",
                    "output": "output/automation/test_pw001.py",
                    "inputs": ["input/dut/include/window_api.h"],
                },
            ]
        },
        generated_files=["output/automation/test_pw001.py"],
        review={
            "verdict": "pass",
            "feedback": "",
            "target": "output/automation/test_pw001.py",
            "checks": [],
        },
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="generate_automation",
    )
    state.update(overrides)
    return state


def test_graph_topology():
    graph = build_graph(GraphDeps())
    drawable = graph.get_graph()

    assert set(drawable.nodes) == {
        START,
        "supervisor",
        "planner",
        "generator",
        "reviewer",
        "human_checkpoint",
        "executor",
        "triage",
        END,
    }
    edges = {(edge.source, edge.target) for edge in drawable.edges}
    assert (START, "supervisor") in edges
    for worker in (
        "planner",
        "generator",
        "reviewer",
        "human_checkpoint",
        "executor",
        "triage",
    ):
        assert (worker, "supervisor") in edges
    # The supervisor has no static out-edge: its Command decides.
    # (Its declared destinations show up as conditional edges.)
    assert not any(
        edge.source == "supervisor" and not edge.conditional
        for edge in drawable.edges
    )


def test_supervisor_node_passes_deps_to_routing():
    # Two failed attempts with a deps cap of 2 must escalate (row 5);
    # with the default cap of 3 the same state would retry (row 4).
    # That difference proves max_review_attempts is wired through.
    state = _completed_state(
        review={
            "verdict": "fail",
            "feedback": "asserts nothing real",
            "target": "output/automation/test_pw001.py",
            "checks": [],
        },
        review_attempts={"output/automation/test_pw001.py": 2},
    )

    command = make_supervisor_node(GraphDeps(max_review_attempts=2))(state)
    assert command.goto == "human_checkpoint"
    assert command.update == {"current_step": "escalate"}

    command = make_supervisor_node(GraphDeps())(state)
    assert command.goto == "generator"


def test_invoke_skip_checkpoints_reaches_done():
    graph = build_graph(GraphDeps(skip_checkpoints=True))

    result = graph.invoke(
        _completed_state(), config={"recursion_limit": 100}
    )

    assert result["current_step"] == "done"
    assert result["generated_files"] == ["output/automation/test_pw001.py"]


def test_invoke_human_stop_reaches_stopped():
    graph = build_graph(GraphDeps())

    result = graph.invoke(
        _completed_state(human_decision="stop"),
        config={"recursion_limit": 100},
    )

    assert result["current_step"] == "stopped"
    assert result["human_decision"] is None


def test_checkpoint_interrupts_then_approve_resumes_to_done():
    # §12 step 6: a completed step stops at human_checkpoint with a
    # summary+paths payload (no file contents, §1.5); approve on
    # the same thread resumes to done.
    graph = build_graph(GraphDeps(), checkpointer=InMemorySaver())
    config = {
        "configurable": {"thread_id": "test-approve"},
        "recursion_limit": 100,
    }
    result = graph.invoke(_completed_state(), config)
    payload = result["__interrupt__"][0].value
    assert payload["step"] == "generate_automation"
    assert payload["files"] == ["output/automation/test_pw001.py"]
    assert payload["review"]["verdict"] == "pass"
    assert graph.get_state(config).next == ("human_checkpoint",)

    result = graph.invoke(
        Command(resume={"decision": "approve"}), config
    )
    assert result["current_step"] == "done"
    assert result["human_decision"] is None


def test_checkpoint_stop_resumes_to_stopped():
    graph = build_graph(GraphDeps(), checkpointer=InMemorySaver())
    config = {
        "configurable": {"thread_id": "test-stop"},
        "recursion_limit": 100,
    }
    result = graph.invoke(_completed_state(), config)
    assert "__interrupt__" in result
    result = graph.invoke(Command(resume={"decision": "stop"}), config)
    assert result["current_step"] == "stopped"


def test_generated_files_uses_add_reducer():
    hints = get_type_hints(AgentState, include_extras=True)
    assert get_args(hints["generated_files"])[1] is add


def test_review_loop_escalates_after_three_failures(tmp_path):
    # §12 step 5 acceptance: a fake reviewer that always fails must
    # escalate to human_checkpoint after 3 rounds, never loop
    # forever (§1.4). Since step 6 the escalation stops at a real
    # interrupt whose payload carries the failed review and the
    # attempt count (§6), and a stop decision ends the run.
    header = tmp_path / "input/dut/include/window_api.h"
    header.parent.mkdir(parents=True)
    header.write_text("WindowApi* window_create(void);\n", encoding="utf-8")
    skill = tmp_path / "skills/generate_tests/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# generate-tests\nWrite pytest tests.\n",
                     encoding="utf-8")

    target = "output/automation/test_pw001.py"
    deps = GraphDeps(
        generator_llm=FakeListChatModel(
            responses=["def test_pw001():\n    assert True\n"]
        ),
        reviewer_llm=FakeListChatModel(responses=[json.dumps({
            "verdict": "fail",
            "feedback": "asserts nothing real",
            "target": target,
            "checks": ["no real effect asserted"],
        })]),
        skills_dir=tmp_path / "skills",
    )
    graph = build_graph(deps, checkpointer=InMemorySaver())
    config = {
        "configurable": {"thread_id": "test-review-loop"},
        "recursion_limit": 100,
    }
    state = _completed_state(
        pack_root=str(tmp_path),
        requirements=[
            {"req_id": "PW-001", "description": "Press up, window closes."}
        ],
        generated_files=[],
        review=None,
    )

    visited = []
    interrupt_payload = None
    for chunk in graph.stream(state, config, stream_mode="updates"):
        visited.extend(chunk)
        if "__interrupt__" in chunk:
            interrupt_payload = chunk["__interrupt__"][0].value

    # Exactly 3 generate/review rounds: initial + 2 retries under
    # the cap, third fail escalates instead of dispatching a 4th.
    assert visited.count("generator") == 3
    assert visited.count("reviewer") == 3
    assert interrupt_payload["step"] == "escalate"
    assert interrupt_payload["review"]["verdict"] == "fail"
    assert interrupt_payload["review_attempts"] == {target: 3}
    final = graph.get_state(config).values
    assert final["review_attempts"] == {target: 3}
    assert final["current_step"] == "escalate"

    result = graph.invoke(Command(resume={"decision": "stop"}), config)
    assert result["current_step"] == "stopped"
