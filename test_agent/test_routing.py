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