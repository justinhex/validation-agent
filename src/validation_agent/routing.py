from langgraph.types import Command
from validation_agent.state import AgentState


def decide_next(
    state: AgentState, *, skip_checkpoints: bool = False
) -> Command:

    if state["plan"] is None:
        return Command(
            goto="planner", update={"current_step": "plan"}
            ) 

    for task in state["plan"]["steps"]:
        if task["output"] not in state["generated_files"]:
            return Command(
                goto="generator",
                update={
                    "current_step": task["step"]
                }
            )

    if state["generated_files"] and (
        state["review"] is None
        or state["review"]["target"] != state["generated_files"][-1]
    ):
        return Command(goto="reviewer")