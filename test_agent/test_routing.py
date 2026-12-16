import sys
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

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

def _all_generated_state(review, review_attempts=None, extra_context=None):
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
        human_decision=None,
        manifest=None,
        extra_context=extra_context,
        current_step="generate_automation"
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
    # A passing review must not trigger retry or escalation.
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
    assert command is None or command.goto not in (
        "generator",
        "human_checkpoint",
    )
