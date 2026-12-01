from langgraph.types import Command
from validation_agent.state import AgentState


def decide_next(
    state: AgentState, *, skip_checkpoints: bool = False
) -> Command:

    if state["plan"] is None:
        return Command(
            goto="planner", update={"current_step": "plan"}
            ) 