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
