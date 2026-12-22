# Purpose: §12 step 6 acceptance — human_checkpoint decisions and
# the driver invoke/resume loop on SqliteSaver (§1.5, §1.6).
# Scenarios: decision shape validation (bad shapes raise, never a
# guessed approve); driver asks decide() at the checkpoint and
# approve finishes; redo regenerates the latest file with the
# human's direction and re-reviews it before the next checkpoint;
# a run stopped at a checkpoint resumes from a fresh graph
# instance on the same SQLite file (resume --run shape).

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langgraph.checkpoint.memory import InMemorySaver

from validation_agent.driver import open_checkpointer, run_graph
from validation_agent.errors import HumanDecisionError
from validation_agent.graph import build_graph
from validation_agent.nodes import GraphDeps, validate_human_decision
from validation_agent.state import AgentState

TARGET = "output/automation/test_pw001.py"


def _completed_state(tmp_path, **overrides):
    state = AgentState(
        pack_root=str(tmp_path),
        requirements=[
            {"req_id": "PW-001", "description": "Press up, window closes."}
        ],
        plan={
            "steps": [
                {
                    "step": "generate_automation",
                    "requirement_id": "PW-001",
                    "skill": "generate-tests",
                    "output": TARGET,
                    "inputs": ["input/dut/include/window_api.h"],
                },
            ]
        },
        generated_files=[TARGET],
        review={
            "verdict": "pass",
            "feedback": "",
            "target": TARGET,
            "checks": ["real effect asserted"],
        },
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="generate_automation",
    )
    state.update(overrides)
    return state


def _pack(tmp_path):
    header = tmp_path / "input/dut/include/window_api.h"
    header.parent.mkdir(parents=True)
    header.write_text("WindowApi* window_create(void);\n", encoding="utf-8")
    skill = tmp_path / "skills/generate_tests/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# generate-tests\nWrite pytest tests.\n",
                     encoding="utf-8")
    target = tmp_path / TARGET
    target.parent.mkdir(parents=True)
    target.write_text("def test_old():\n    assert True\n", encoding="utf-8")


@pytest.mark.parametrize("decision", [
    "approve",
    {"decision": "maybe"},
    {"decision": "redo"},
    {"decision": "redo", "direction": "  "},
    {"decision": "approve", "direction": "looks fine"},
    {"decision": "stop", "extra": 1},
])
def test_bad_human_decision_raises(decision):
    with pytest.raises(HumanDecisionError):
        validate_human_decision(decision)


def test_driver_approve_finishes(tmp_path):
    graph = build_graph(GraphDeps(), checkpointer=InMemorySaver())
    seen = []

    def decide(payload):
        seen.append(payload)
        return {"decision": "approve"}

    result = run_graph(
        graph, _completed_state(tmp_path),
        run_id="driver-approve", decide=decide,
    )
    assert result["current_step"] == "done"
    assert len(seen) == 1
    assert seen[0]["files"] == [TARGET]


def test_driver_redo_regenerates_latest_and_reviews(tmp_path):
    # Redo after completion: generator redoes the latest file with
    # the human's direction, the old verdict is cleared so the
    # reviewer judges the new version, then the checkpoint asks
    # again and approve finishes.
    _pack(tmp_path)
    deps = GraphDeps(
        generator_llm=FakeListChatModel(
            responses=["def test_pw001():\n    assert window_closed()\n"]
        ),
        reviewer_llm=FakeListChatModel(responses=[json.dumps({
            "verdict": "pass",
            "feedback": "",
            "target": TARGET,
            "checks": ["real effect asserted"],
        })]),
        skills_dir=tmp_path / "skills",
    )
    graph = build_graph(deps, checkpointer=InMemorySaver())
    decisions = iter([
        {"decision": "redo", "direction": "assert the window closes"},
        {"decision": "approve"},
    ])
    result = run_graph(
        graph, _completed_state(tmp_path),
        run_id="driver-redo", decide=lambda payload: next(decisions),
    )
    assert result["current_step"] == "done"
    assert result["review"]["verdict"] == "pass"
    assert "test_pw001" in (tmp_path / TARGET).read_text(encoding="utf-8")
    # Redo direction consumed by the generator, not left behind.
    assert not (result["extra_context"] or {}).get("redo_direction")


def test_sqlite_resume_from_fresh_graph_instance(tmp_path):
    # resume --run shape: process 1 stops at the checkpoint and
    # exits; a brand-new graph on the same SQLite file surfaces the
    # pending interrupt and finishes on approve. Nothing is kept
    # in memory between the two.
    checkpoint_path = tmp_path / ".checkpoints/checkpoints.sqlite"
    config = {
        "configurable": {"thread_id": "sqlite-run"},
        "recursion_limit": 100,
    }
    graph1 = build_graph(
        GraphDeps(), checkpointer=open_checkpointer(checkpoint_path)
    )
    result = graph1.invoke(_completed_state(tmp_path), config)
    assert "__interrupt__" in result
    assert checkpoint_path.is_file()

    graph2 = build_graph(
        GraphDeps(), checkpointer=open_checkpointer(checkpoint_path)
    )
    result = run_graph(
        graph2, None, run_id="sqlite-run",
        decide=lambda payload: {"decision": "approve"},
    )
    assert result["current_step"] == "done"


# --- step 7: reports + manifest wired into the driver -------------

from validation_agent.driver import DriverError, preflight_sync, status
from validation_agent.manifest import load_manifest, record_generated


def test_preflight_refuses_drift_without_resolver(tmp_path):
    _pack(tmp_path)
    record_generated(tmp_path, [TARGET], _completed_state(tmp_path)["plan"])
    (tmp_path / TARGET).write_text("hand edited\n", encoding="utf-8")
    assert status(tmp_path)["modified"] == [TARGET]
    with pytest.raises(DriverError, match="drifted"):
        preflight_sync(tmp_path)
    # The person's explicit adopt resolves it; nothing was overwritten.
    resolved = preflight_sync(
        tmp_path, lambda path, kind: "adopt"
    )
    assert resolved["modified"] == []
    assert (tmp_path / TARGET).read_text(encoding="utf-8") == "hand edited\n"
    entry = load_manifest(tmp_path)["files"][TARGET]
    assert entry["source"] == "hand-modified"


def test_preflight_rejects_wrong_action_for_kind(tmp_path):
    _pack(tmp_path)
    record_generated(tmp_path, [TARGET], _completed_state(tmp_path)["plan"])
    (tmp_path / TARGET).write_text("hand edited\n", encoding="utf-8")
    with pytest.raises(DriverError, match="invalid drift resolution"):
        preflight_sync(tmp_path, lambda path, kind: "delete")


def test_checkpoint_writes_report_and_records_decision(tmp_path):
    _pack(tmp_path)
    record_generated(tmp_path, [TARGET], _completed_state(tmp_path)["plan"])
    graph = build_graph(GraphDeps(), checkpointer=InMemorySaver())
    seen = []

    def decide(payload):
        seen.append(payload)
        return {"decision": "approve"}

    result = run_graph(
        graph, _completed_state(tmp_path),
        run_id="driver-step7", decide=decide, pack_root=tmp_path,
    )
    assert result["current_step"] == "done"
    report_path = seen[0]["report_path"]
    assert report_path == "output/reports/01-generate-automation.md"
    report = (tmp_path / report_path).read_text(encoding="utf-8")
    assert "- Open questions:" in report
    manifest = load_manifest(tmp_path)
    assert manifest["decisions"][0]["decision"] == "approve"
    assert manifest["files"][TARGET]["source"] == "generated"
    # Final report follows the checkpoint report.
    assert (tmp_path / "output/reports/02-done.md").exists()
