import logging

from langgraph.graph import END
from langgraph.types import Command
from validation_agent.state import AgentState

logger = logging.getLogger(__name__)


def _plan_steps(state: AgentState) -> list[str]:
    """Distinct plan steps in order of first appearance."""
    steps: list[str] = []
    for task in state["plan"]["steps"]:
        if task["step"] not in steps:
            steps.append(task["step"])
    return steps


def _next_step(state: AgentState) -> str | None:
    steps = _plan_steps(state)
    if state["current_step"] not in steps:
        return None
    index = steps.index(state["current_step"])
    return steps[index + 1] if index + 1 < len(steps) else None


def _step_complete(state: AgentState) -> bool:
    """Current step done: all its outputs generated and review passed.

    Row 3 already guarantees a non-None review targets the latest
    generated file, so no target check is needed here.
    """
    outputs = [
        task["output"]
        for task in state["plan"]["steps"]
        if task["step"] == state["current_step"]
    ]
    return (
        bool(outputs)
        and all(output in state["generated_files"] for output in outputs)
        and state["review"] is not None
        and state["review"]["verdict"] == "pass"
    )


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

    # Rows 7-10 before rows 4-6: a set human_decision means the
    # checkpoint already happened, so the person's word wins over
    # the review rows — otherwise stop/approve/redo from an
    # escalate checkpoint (fail, attempts >= cap) would match
    # row 5 again and re-escalate forever.
    if state["human_decision"] == "approve":
        next_step = _next_step(state)
        if next_step is not None:
            return Command(
                goto="planner",
                update={
                    "current_step": next_step,
                    "human_decision": None,
                },
            )
        return Command(
            goto=END,
            update={"current_step": "done", "human_decision": None},
        )

    if state["human_decision"] == "redo":
        # Direction travels in extra_context["redo_direction"];
        # the generator clears it after use. Clearing review (as
        # row 4 does on retry) is what sends the redone file back
        # through the reviewer instead of reusing the old verdict.
        return Command(
            goto="generator",
            update={"human_decision": None, "review": None},
        )

    if state["human_decision"] == "stop":
        return Command(
            goto=END,
            update={"current_step": "stopped", "human_decision": None},
        )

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

    # Row 6: step complete and review passed. A set human_decision means
    # the checkpoint already happened, so rows 7-10 handle it instead.
    if state["human_decision"] is None and _step_complete(state):
        if not skip_checkpoints:
            return Command(goto="human_checkpoint")
        next_step = _next_step(state)
        if next_step is not None:
            return Command(
                goto="planner",
                update={"current_step": next_step},
            )
        return Command(goto=END, update={"current_step": "done"})

    # Rows 11-14 are Phase 2 (executor/triage state fields do not exist
    # yet). Anything reaching here is a routing bug.
    logger.error(
        "decide_next: no routing row matched (current_step=%s)",
        state["current_step"],
    )
    return Command(goto=END, update={"current_step": "failed"})