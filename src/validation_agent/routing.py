from langgraph.types import Command
from validation_agent.state import AgentState


def decide_next(
    state: AgentState,
    *,
    skip_checkpoints: bool = False,
    max_review_attempts: int = 3,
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

    if (
        state["review"] is not None
        and state["review"]["verdict"] == "fail"
        and state["review_attempts"].get(state["review"]["target"], 0)
        < max_review_attempts
    ):
        # Consume the review on retry dispatch: clearing it is what makes
        # row 3 send the regenerated file back to the reviewer. The retry
        # target and feedback travel in extra_context for the generator.
        return Command(
            goto="generator",
            update={
                "review": None,
                "extra_context": {
                    **(state["extra_context"] or {}),
                    "retry_target": state["review"]["target"],
                    "retry_feedback": state["review"]["feedback"],
                },
            },
        )

    if (
        state["review"] is not None
        and state["review"]["verdict"] == "fail"
        and state["review_attempts"].get(state["review"]["target"], 0)
        >= max_review_attempts
    ):
        return Command(
            goto="human_checkpoint",
            update={"current_step": "escalate"},
        )