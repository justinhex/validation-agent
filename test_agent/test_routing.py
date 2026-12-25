import sys
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from langgraph.graph import END

from validation_agent.state import AgentState
from validation_agent.routing import decide_next

def test_decide_next_no_plan():
    state = AgentState(
        pack_root="test_root",
        requirements=[],
        plan=None,
        generated_files=[],
        review=None,
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="initial"
    )

    command = decide_next(state=state, skip_checkpoints=False)

    assert command.goto == "planner"
    assert command.update == {"current_step": "plan"}

def test_decide_next_plan_to_generator():
    state = AgentState(
        pack_root="test_root",
        requirements=[],
        plan={
            "steps": [
                {
                    "step": "generate_features",
                    "requirement_id": "PW-001",
                    "skill": "generate_tests",
                    "output": "output/features/test_pw001.feature",
                    "inputs": ["input/requriements/requirements_power_window.md"],
                },
                {
                    "step": "generate_automation",
                    "requirement_id": "PW-001",
                    "skill": "generate_tests", # will specify the skill to use for generating automation code
                    "output": "output/automation/test_pw001.py",
                    "inputs": ["input/dut/include/window_api.h"],
                },
            ]
        },
        generated_files=[],
        review=None,
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="plan"
    )

    command = decide_next(
        state=state,
        skip_checkpoints=False
    )

    assert command.goto == "generator"
    assert command.update == {"current_step": "generate_features"}

def _all_generated_state(
    review,
    review_attempts=None,
    extra_context=None,
    current_step="generate_automation",
    human_decision=None,
):
    return AgentState(
        pack_root="test_root",
        requirements=[],
        plan={
            "steps": [
                {
                    "step": "generate_features",
                    "requirement_id": "PW-001",
                    "skill": "generate_tests",
                    "output": "output/features/test_pw001.feature",
                    "inputs": ["input/requriements/requirements_power_window.md"],
                },
                {
                    "step": "generate_automation",
                    "requirement_id": "PW-001",
                    "skill": "generate_tests",
                    "output": "output/automation/test_pw001.py",
                    "inputs": ["input/dut/include/window_api.h"],
                },
            ]
        },
        generated_files=[
            "output/features/test_pw001.feature",
            "output/automation/test_pw001.py",
        ],
        review=review,
        review_attempts=review_attempts or {},
        human_decision=human_decision,
        manifest=None,
        extra_context=extra_context,
        current_step=current_step
    )

def test_decide_next_latest_file_not_reviewed_to_reviewer():
    # No review at all yet: latest generated file must go to reviewer.
    command = decide_next(
        state=_all_generated_state(review=None),
        skip_checkpoints=False
    )
    assert command.goto == "reviewer"

    # Review exists but targets an older file, not the latest one.
    command = decide_next(
        state=_all_generated_state(review={
            "verdict": "pass",
            "feedback": "",
            "target": "output/features/test_pw001.feature",
            "checks": [],
        }),
        skip_checkpoints=False
    )
    assert command.goto == "reviewer"

def test_decide_next_latest_file_reviewed_skips_reviewer():
    # Review already targets the latest generated file: row 3 must not
    # send it back to reviewer (that would loop forever).
    command = decide_next(
        state=_all_generated_state(review={
            "verdict": "pass",
            "feedback": "",
            "target": "output/automation/test_pw001.py",
            "checks": [],
        }),
        skip_checkpoints=False
    )
    assert command is None or command.goto != "reviewer"

def test_decide_next_review_fail_retries_generator():
    # Fail below the attempt limit: back to generator, review consumed,
    # retry target and feedback handed over in extra_context.
    command = decide_next(
        state=_all_generated_state(
            review={
                "verdict": "fail",
                "feedback": "missing stall check",
                "target": "output/automation/test_pw001.py",
                "checks": ["PW-001"],
            },
            review_attempts={"output/automation/test_pw001.py": 1},
            extra_context={"rag": "kept"},
        ),
        skip_checkpoints=False
    )
    assert command.goto == "generator"
    assert command.update["review"] is None
    assert command.update["extra_context"] == {
        "rag": "kept",
        "retry_target": "output/automation/test_pw001.py",
        "retry_feedback": "missing stall check",
    }

def test_decide_next_review_fail_at_limit_escalates():
    # Fail at the attempt limit: escalate to the human checkpoint.
    command = decide_next(
        state=_all_generated_state(
            review={
                "verdict": "fail",
                "feedback": "still missing stall check",
                "target": "output/automation/test_pw001.py",
                "checks": ["PW-001"],
            },
            review_attempts={"output/automation/test_pw001.py": 3},
        ),
        skip_checkpoints=False
    )
    assert command.goto == "human_checkpoint"
    assert command.update == {"current_step": "escalate"}

def test_decide_next_review_pass_skips_retry_and_escalation():
    # A passing review must not trigger retry (row 4) or escalation
    # (row 5); with the step complete it goes to the human checkpoint
    # (row 6) instead.
    command = decide_next(
        state=_all_generated_state(
            review={
                "verdict": "pass",
                "feedback": "",
                "target": "output/automation/test_pw001.py",
                "checks": ["PW-001"],
            },
            review_attempts={"output/automation/test_pw001.py": 1},
        ),
        skip_checkpoints=False
    )
    assert command.goto == "human_checkpoint"


_PASS_REVIEW = {
    "verdict": "pass",
    "feedback": "",
    "target": "output/automation/test_pw001.py",
    "checks": ["PW-001"],
}

def test_decide_next_step_complete_to_human_checkpoint():
    command = decide_next(
        state=_all_generated_state(review=_PASS_REVIEW),
        skip_checkpoints=False
    )
    assert command.goto == "human_checkpoint"

def test_decide_next_skip_checkpoint_advances_to_next_step():
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            current_step="generate_features",
        ),
        skip_checkpoints=True
    )
    assert command.goto == "planner"
    assert command.update == {"current_step": "generate_automation"}

def test_decide_next_skip_checkpoint_all_done_ends():
    command = decide_next(
        state=_all_generated_state(review=_PASS_REVIEW),
        skip_checkpoints=True
    )
    assert command.goto == END
    assert command.update == {"current_step": "done"}

def test_decide_next_approve_with_next_step_to_planner():
    # human_decision set means the checkpoint already happened:
    # row 6 must not send it back to human_checkpoint.
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            current_step="generate_features",
            human_decision="approve",
        ),
        skip_checkpoints=False
    )
    assert command.goto == "planner"
    assert command.update == {
        "current_step": "generate_automation",
        "human_decision": None,
    }

def test_decide_next_approve_all_done_ends():
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            human_decision="approve",
        ),
        skip_checkpoints=False
    )
    assert command.goto == END
    assert command.update == {
        "current_step": "done",
        "human_decision": None,
    }

def test_decide_next_redo_to_generator():
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            human_decision="redo",
            extra_context={"redo_direction": "tighten stall check"},
        ),
        skip_checkpoints=False
    )
    assert command.goto == "generator"
    # Review cleared so the redone file is re-reviewed, not waved
    # through on the old verdict.
    assert command.update == {"human_decision": None, "review": None}

def test_decide_next_stop_ends():
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            human_decision="stop",
        ),
        skip_checkpoints=False
    )
    assert command.goto == END
    assert command.update == {
        "current_step": "stopped",
        "human_decision": None,
    }

def test_decide_next_no_row_matched_fails():
    command = decide_next(
        state=_all_generated_state(
            review=_PASS_REVIEW,
            current_step="escalate",
        ),
        skip_checkpoints=False
    )
    assert command.goto == END
    assert command.update == {"current_step": "failed"}

def test_decide_next_stop_from_escalate_wins_over_row5():
    # Regression (§12 step 6): at an escalate checkpoint the review
    # is still fail with attempts >= cap, so row 5 matches again.
    # The human's decision must be read first, or stop/approve/redo
    # would re-escalate forever.
    command = decide_next(
        state=_all_generated_state(
            review={
                "verdict": "fail",
                "feedback": "asserts nothing real",
                "target": "output/automation/test_pw001.py",
                "checks": [],
            },
            review_attempts={"output/automation/test_pw001.py": 3},
            current_step="escalate",
            human_decision="stop",
        ),
        skip_checkpoints=False,
    )
    assert command.goto == END
    assert command.update == {
        "current_step": "stopped",
        "human_decision": None,
    }


# --- Phase 2 rows 11-14 (step 9) -------------------------------------
# One test per row, plus the environment row, the pass row, the
# triage attempt cap, and the Flow B human-decision handling.
# Phase 2 rows match before rows 1-10: the Flow B entry state has
# plan=None, which row 1 would send to the planner.

def _flow_b_state(**overrides):
    state = AgentState(
        pack_root="test_root",
        requirements=[],
        plan=None,
        generated_files=["output/automation/test_pw001.py"],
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


_FAILED = {
    "passed": False,
    "exit_code": 1,
    "timed_out": False,
    "counts": {"tests": 1, "failures": 1, "errors": 0, "skipped": 0},
    "duration_s": 0.1,
    "log_path": "output/logs/pytest-x.log",
    "summary": "pytest exit 1: 1 failure(s), 0 error(s) in 1 test(s)",
}
_PASSED = {**_FAILED, "passed": True, "exit_code": 0,
           "summary": "1 test(s) passed"}


def test_row11_flow_b_entry_to_executor_not_planner():
    # plan is None: row 1 would go to planner. Row 11 must win.
    command = decide_next(state=_flow_b_state())
    assert command.goto == "executor"


def test_row11b_passed_suite_ends_done():
    command = decide_next(state=_flow_b_state(test_results=_PASSED))
    assert command.goto == END
    assert command.update == {"current_step": "done"}


def test_row12_failed_suite_to_triage():
    command = decide_next(state=_flow_b_state(test_results=_FAILED))
    assert command.goto == "triage"
    assert command.update == {"current_step": "triage"}


def test_row12_beats_row2_incomplete_plan():
    # Failed results + a plan with ungenerated files: row 2 would
    # go to generator; row 12 (triage) must match first.
    state = _flow_b_state(
        test_results=_FAILED,
        plan={"steps": [{
            "step": "generate_automation",
            "requirement_id": "PW-001",
            "skill": "generate-tests",
            "output": "output/automation/test_pw002.py",
            "inputs": [],
        }]},
    )
    assert decide_next(state=state).goto == "triage"


def _triage_state(verdict, attempts=1, **overrides):
    return _flow_b_state(
        current_step="triage",
        test_results=_FAILED,
        triage={
            "verdict": verdict,
            "target": "output/automation/test_pw001.py",
            "feedback": "asserts 50mm, requirement says 25mm",
        },
        triage_attempts={"output/automation/test_pw001.py": attempts},
        **overrides,
    )


def test_row13_test_bug_regenerates_with_feedback():
    command = decide_next(state=_triage_state("test_bug"))
    assert command.goto == "generator"
    # Rewritten file goes through the reviewer before rerun.
    assert command.update["current_step"] == "review"
    assert command.update["test_results"] is None
    assert command.update["triage"] is None
    assert command.update["review"] is None
    extra = command.update["extra_context"]
    assert extra["retry_target"] == "output/automation/test_pw001.py"
    assert "25mm" in extra["retry_feedback"]
    assert extra["review_target"] == "output/automation/test_pw001.py"


def test_row13_test_bug_at_cap_escalates():
    command = decide_next(state=_triage_state("test_bug", attempts=3))
    assert command.goto == "human_checkpoint"
    # --yes has nobody to answer the interrupt: end failed.
    command = decide_next(
        state=_triage_state("test_bug", attempts=3),
        skip_checkpoints=True,
    )
    assert command.goto == END
    assert command.update == {"current_step": "failed"}


def test_row14_dut_bug_to_human_checkpoint():
    command = decide_next(state=_triage_state("dut_bug"))
    assert command.goto == "human_checkpoint"
    command = decide_next(
        state=_triage_state("dut_bug"), skip_checkpoints=True
    )
    assert command.goto == END
    assert command.update == {"current_step": "failed"}


def test_row14b_environment_to_human_checkpoint():
    command = decide_next(state=_triage_state("environment"))
    assert command.goto == "human_checkpoint"


def test_flow_b_approve_acknowledges_dut_bug():
    # The checkpoint already happened; the verdict rows must not
    # re-escalate. Approve = person takes the DUT bug.
    command = decide_next(
        state=_triage_state("dut_bug", human_decision="approve")
    )
    assert command.goto == END
    assert command.update == {
        "current_step": "done",
        "human_decision": None,
    }


def test_flow_b_stop_and_redo_from_triage_checkpoint():
    command = decide_next(
        state=_triage_state("environment", human_decision="stop")
    )
    assert command.goto == END
    assert command.update["current_step"] == "stopped"

    command = decide_next(
        state=_triage_state(
            "dut_bug",
            human_decision="redo",
            extra_context={"redo_direction": "tighten the assert"},
        )
    )
    assert command.goto == "generator"
    assert command.update["extra_context"]["retry_feedback"] == (
        "tighten the assert"
    )


def test_review_after_regeneration_gates_executor():
    # current_step="review": unreviewed rewrite -> reviewer;
    # pass -> executor; fail below cap -> generator again;
    # fail at cap -> human checkpoint.
    base = dict(
        current_step="review",
        extra_context={
            "review_target": "output/automation/test_pw001.py"
        },
    )
    assert decide_next(state=_flow_b_state(**base)).goto == "reviewer"

    passed = _flow_b_state(
        review={"verdict": "pass", "feedback": "",
                "target": "output/automation/test_pw001.py",
                "checks": ["real effect"]},
        **base,
    )
    command = decide_next(state=passed)
    assert command.goto == "executor"
    assert command.update["current_step"] == "execute"
    assert command.update["test_results"] is None

    failed = _flow_b_state(
        review={"verdict": "fail", "feedback": "asserts nothing",
                "target": "output/automation/test_pw001.py",
                "checks": []},
        review_attempts={"output/automation/test_pw001.py": 1},
        **base,
    )
    assert decide_next(state=failed).goto == "generator"

    capped = _flow_b_state(
        review={"verdict": "fail", "feedback": "asserts nothing",
                "target": "output/automation/test_pw001.py",
                "checks": []},
        review_attempts={"output/automation/test_pw001.py": 3},
        **base,
    )
    assert decide_next(state=capped).goto == "human_checkpoint"
