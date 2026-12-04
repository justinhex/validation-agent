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