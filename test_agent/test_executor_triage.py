# Purpose: §12 step 9 acceptance for the executor + triage nodes,
# the Flow B graph loop, and the minimal CLI.
# Scenarios: executor writes only test_results (injected runner);
# triage verdict shape validation (bad output raises, never a
# guessed verdict); triage node writes its report + counts
# test_bug attempts; full Flow B graph — fail -> triage test_bug
# -> regenerate -> re-review -> rerun -> pass; dut_bug stops at
# the human checkpoint; repeated test_bug escalates at the cap
# instead of looping; CLI test subcommand wiring + exit codes
# (driver faked at the cli boundary, no LLM, no subprocess).

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from langchain_core.language_models.fake_chat_models import (
    FakeListChatModel,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from validation_agent import cli
from validation_agent.driver import initial_test_state
from validation_agent.errors import TriageParseError
from validation_agent.graph import build_graph
from validation_agent.nodes import (
    GraphDeps,
    make_executor_node,
    make_triage_node,
    validate_triage,
)
from validation_agent.state import AgentState

TARGET = "output/automation/test_pw001.py"
FAILED = {
    "passed": False, "exit_code": 1, "timed_out": False,
    "counts": {"tests": 1, "failures": 1, "errors": 0, "skipped": 0},
    "duration_s": 0.1, "log_path": "output/logs/pytest-x.log",
    "summary": "pytest exit 1: 1 failure(s)",
}
PASSED = {**FAILED, "passed": True, "exit_code": 0,
          "summary": "1 test(s) passed"}


def _state(tmp_path, **overrides):
    state = AgentState(
        pack_root=str(tmp_path),
        requirements=[
            {"req_id": "PW-001", "description": "Vent stops at 25mm."}
        ],
        plan=None,
        generated_files=[TARGET],
        review=None,
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="execute",
        test_results=None,
        triage=None,
        triage_attempts={},
    )
    state.update(overrides)
    return state


def _pack(tmp_path):
    target = tmp_path / TARGET
    target.parent.mkdir(parents=True)
    target.write_text(
        "def test_vent():\n    assert position() == 50\n",
        encoding="utf-8",
    )
    log = tmp_path / "output/logs/pytest-x.log"
    log.parent.mkdir(parents=True)
    log.write_text("assert 50 == 25\n1 failed\n", encoding="utf-8")
    skill = tmp_path / "skills/generate_tests/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# generate-tests\nWrite pytest tests.\n",
                     encoding="utf-8")


def test_executor_writes_only_test_results(tmp_path):
    node = make_executor_node(
        GraphDeps(test_runner=lambda pack_root: dict(FAILED))
    )
    update = node(_state(tmp_path))
    assert update == {"test_results": FAILED}


@pytest.mark.parametrize("raw", [
    "not json",
    {"verdict": "maybe", "target": TARGET, "feedback": "x"},
    {"verdict": "test_bug", "target": TARGET, "feedback": ""},
    {"verdict": "test_bug", "target": "/abs/test.py", "feedback": "x"},
    {"verdict": "dut_bug", "target": TARGET},
    {"verdict": "dut_bug", "target": TARGET, "feedback": "x",
     "extra": 1},
])
def test_validate_triage_rejects_bad_shapes(raw):
    with pytest.raises(TriageParseError):
        validate_triage(raw)


def test_triage_node_writes_report_and_counts_attempt(tmp_path):
    _pack(tmp_path)
    verdict = json.dumps({
        "verdict": "test_bug",
        "target": TARGET,
        "feedback": "asserts 50mm; PW-001 says 25mm",
    })
    node = make_triage_node(GraphDeps(
        triage_llm=FakeListChatModel(responses=[verdict])
    ))
    update = node(_state(
        tmp_path, current_step="triage", test_results=dict(FAILED)
    ))
    assert update["triage"]["verdict"] == "test_bug"
    assert update["triage_attempts"] == {TARGET: 1}
    report = tmp_path / update["triage"]["report_path"]
    assert report.is_file()
    assert "test_bug" in report.read_text(encoding="utf-8")


def test_triage_node_bad_llm_output_raises(tmp_path):
    _pack(tmp_path)
    node = make_triage_node(GraphDeps(
        triage_llm=FakeListChatModel(responses=["looks fine to me"])
    ))
    with pytest.raises(TriageParseError):
        node(_state(
            tmp_path, current_step="triage",
            test_results=dict(FAILED),
        ))


def _flow_b_deps(tmp_path, *, triage_responses, runner_results):
    results = iter(runner_results)
    return GraphDeps(
        generator_llm=FakeListChatModel(responses=[
            "def test_vent():\n    assert position() == 25\n"
        ] * 10),
        reviewer_llm=FakeListChatModel(responses=[json.dumps({
            "verdict": "pass", "feedback": "", "target": TARGET,
            "checks": ["asserts 25mm exactly"],
        })] * 10),
        triage_llm=FakeListChatModel(responses=triage_responses),
        skills_dir=tmp_path / "skills",
        test_runner=lambda pack_root: dict(next(results)),
    )


def test_flow_b_test_bug_regenerates_reviews_and_passes(tmp_path):
    _pack(tmp_path)
    deps = _flow_b_deps(
        tmp_path,
        triage_responses=[json.dumps({
            "verdict": "test_bug", "target": TARGET,
            "feedback": "asserts 50mm; PW-001 says 25mm",
        })],
        runner_results=[FAILED, PASSED],
    )
    graph = build_graph(deps, checkpointer=InMemorySaver())
    result = graph.invoke(
        _state(tmp_path),
        config={"configurable": {"thread_id": "flow-b-pass"},
                "recursion_limit": 100},
    )
    assert result["current_step"] == "done"
    assert result["test_results"]["passed"] is True
    # The file really was rewritten with the corrected assert.
    assert "== 25" in (tmp_path / TARGET).read_text(encoding="utf-8")


def test_flow_b_dut_bug_stops_at_human_checkpoint(tmp_path):
    _pack(tmp_path)
    deps = _flow_b_deps(
        tmp_path,
        triage_responses=[json.dumps({
            "verdict": "dut_bug", "target": TARGET,
            "feedback": "test asserts 25mm, DUT stopped at 50mm",
        })],
        runner_results=[FAILED],
    )
    graph = build_graph(deps, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "flow-b-dut"},
              "recursion_limit": 100}
    result = graph.invoke(_state(tmp_path), config=config)
    payload = result["__interrupt__"][0].value
    assert payload["triage"]["verdict"] == "dut_bug"
    result = graph.invoke(
        Command(resume={"decision": "approve"}), config=config
    )
    assert result["current_step"] == "done"
    # Acknowledged, not passed: the failure stays on the record.
    assert result["test_results"]["passed"] is False


def test_flow_b_repeated_test_bug_escalates_at_cap(tmp_path):
    _pack(tmp_path)
    verdict = json.dumps({
        "verdict": "test_bug", "target": TARGET,
        "feedback": "still asserts the wrong number",
    })
    deps = _flow_b_deps(
        tmp_path,
        triage_responses=[verdict] * 10,
        runner_results=[FAILED] * 10,
    )
    graph = build_graph(deps, checkpointer=InMemorySaver())
    result = graph.invoke(
        _state(tmp_path),
        config={"configurable": {"thread_id": "flow-b-cap"},
                "recursion_limit": 100},
    )
    # Cap is 3 verdicts: 2 regenerations, third escalates.
    payload = result["__interrupt__"][0].value
    assert payload["triage_attempts"] == {TARGET: 3}


def test_initial_test_state_scans_pack(tmp_path):
    _pack(tmp_path)
    req = tmp_path / "input/requirements/req.md"
    req.parent.mkdir(parents=True)
    req.write_text("- **PW-001**: Vent stops at 25mm.\n",
                   encoding="utf-8")
    state = initial_test_state(tmp_path)
    assert state["current_step"] == "execute"
    assert state["plan"] is None
    assert state["generated_files"] == [TARGET]
    assert state["requirements"][0]["req_id"] == "PW-001"


def test_cli_test_subcommand_exit_codes(monkeypatch, tmp_path):
    seen = {}

    def fake_run_test(settings, pack_root, **kwargs):
        seen.update(kwargs)
        seen["pack_root"] = pack_root
        return {
            "current_step": "done",
            "test_results": {"passed": True,
                             "summary": "1 test(s) passed"},
        }

    monkeypatch.setattr(cli, "load_settings", lambda env: object())
    monkeypatch.setattr(cli, "run_test", fake_run_test)
    code = cli.main(
        ["test", "--pack-root", str(tmp_path), "--yes",
         "--run-id", "cli-1"]
    )
    assert code == 0
    assert seen["skip_checkpoints"] is True
    assert seen["run_id"] == "cli-1"

    # Acknowledged DUT bug: done, but the suite failed -> exit 1.
    monkeypatch.setattr(
        cli, "run_test",
        lambda settings, pack_root, **kwargs: {
            "current_step": "done",
            "test_results": {"passed": False,
                             "summary": "pytest exit 1"},
        },
    )
    assert cli.main(["test", "--pack-root", str(tmp_path)]) == 1
