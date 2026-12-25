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


def _regenerate(state: AgentState, target: str, feedback: str) -> Command:
    """Dispatch the generator to rewrite one file (rows 13 / redo /
    review-fail after regeneration).

    current_step becomes "review": after the generator, the Phase 2
    review rows send the rewritten file back through the reviewer
    before the executor reruns it. A test-bug fix that guts the
    assertions would otherwise pass the executor — a fake pass,
    risk 1. review_target names the file to review, because it is
    not necessarily the latest generated file (option B reviews
    the latest; a triage target can be any file in the suite).
    Clearing test_results/triage/review is what makes the next
    supervisor visit take the review rows, not the stale verdicts.
    """
    return Command(
        goto="generator",
        update={
            "current_step": "review",
            "test_results": None,
            "triage": None,
            "review": None,
            "human_decision": None,
            "extra_context": {
                **(state["extra_context"] or {}),
                "retry_target": target,
                "retry_feedback": feedback,
                "review_target": target,
            },
        },
    )


def _execute_again(state: AgentState) -> Command:
    """Dispatch the executor for a fresh run (review passed, or a
    person approved past a failing review). Stale results/verdicts
    are cleared so row 11, not row 12, matches next."""
    extra = dict(state["extra_context"] or {})
    extra.pop("review_target", None)
    return Command(
        goto="executor",
        update={
            "current_step": "execute",
            "test_results": None,
            "triage": None,
            "human_decision": None,
            "extra_context": extra or None,
        },
    )


def _phase2_next(
    state: AgentState,
    *,
    skip_checkpoints: bool,
    max_review_attempts: int,
    max_triage_attempts: int,
) -> Command | None:
    """Phase 2 rows 11-14 (+ environment, + pass), matched BEFORE
    the generation rows 1-10 (step 9 audit, gap 2): a Flow B entry
    state (plan is None, current_step == "execute") would hit
    row 1 and go to the planner, and a failed test_results with an
    incomplete plan would hit row 2 before row 12. Returns None
    when no Phase 2 row matches, so Flow A routing is untouched.

    The rows are keyed on current_step in execute/triage/review —
    step names Flow A never sets — so a Flow A state cannot be
    hijacked by a stale test_results/triage value.
    """
    step = state["current_step"]
    if step not in ("execute", "triage", "review"):
        return None
    test_results = state.get("test_results")
    triage = state.get("triage")
    extra = state["extra_context"] or {}

    # A set human_decision means the Flow B checkpoint already
    # happened; the person's word wins over the verdict rows, or
    # dut_bug would re-escalate forever (same shape as rows 7-10
    # before rows 4-6). Approve at a triage checkpoint means "I
    # have seen the DUT/environment verdict, it is mine to fix
    # outside the agent" -> done (the CLI still exits non-zero:
    # the tests failed). Approve at a review checkpoint overrides
    # the reviewer and runs the tests. Redo regenerates the file
    # the checkpoint was about, with the person's direction.
    if state["human_decision"] is not None and step in (
        "triage",
        "review",
    ):
        decision = state["human_decision"]
        if decision == "stop":
            return Command(
                goto=END,
                update={
                    "current_step": "stopped",
                    "human_decision": None,
                },
            )
        if decision == "approve":
            if step == "review":
                return _execute_again(state)
            return Command(
                goto=END,
                update={
                    "current_step": "done",
                    "human_decision": None,
                },
            )
        if decision == "redo":
            target = (
                (triage or {}).get("target")
                or (state["review"] or {}).get("target")
                or extra.get("review_target")
                or (
                    state["generated_files"][-1]
                    if state["generated_files"]
                    else None
                )
            )
            if target is None:
                logger.error(
                    "decide_next: redo with no file to regenerate"
                )
                return Command(
                    goto=END, update={"current_step": "failed"}
                )
            return _regenerate(
                state, target, extra.get("redo_direction", "")
            )

    # Row 11: Flow B entry / rerun — no results yet, run pytest.
    if step == "execute" and test_results is None:
        return Command(goto="executor")

    # Row 11b: the suite passed. Done is only reachable on a real
    # pass; the runner never reports passed on zero collected
    # tests, a timeout, or a missing automation directory.
    if step == "execute" and test_results and test_results["passed"]:
        return Command(goto=END, update={"current_step": "done"})

    # Row 12: the suite failed and nobody has judged why yet.
    if (
        step in ("execute", "triage")
        and test_results
        and not test_results["passed"]
        and triage is None
    ):
        return Command(
            goto="triage", update={"current_step": "triage"}
        )

    if step == "triage" and triage is not None:
        verdict = triage["verdict"]
        # Row 13: the test itself is wrong — regenerate it, capped
        # by triage_attempts the way row 4/5 cap the review loop.
        # At the cap (or on dut_bug row 14 / environment row 14b)
        # a person decides; --yes has no person, so it ends failed
        # instead of hanging on an interrupt nobody will answer.
        if verdict == "test_bug":
            attempts = (state.get("triage_attempts") or {}).get(
                triage["target"], 0
            )
            if attempts < max_triage_attempts:
                return _regenerate(
                    state, triage["target"], triage["feedback"]
                )
        if verdict in ("test_bug", "dut_bug", "environment"):
            if skip_checkpoints:
                return Command(
                    goto=END, update={"current_step": "failed"}
                )
            return Command(goto="human_checkpoint")
        logger.error(
            "decide_next: unknown triage verdict %r", verdict
        )
        return Command(goto=END, update={"current_step": "failed"})

    if step == "review":
        # A regenerated file on its way back to the executor must
        # pass the reviewer first (see _regenerate).
        review_target = extra.get("review_target") or (
            state["generated_files"][-1]
            if state["generated_files"]
            else None
        )
        review = state["review"]
        if review is None or review["target"] != review_target:
            return Command(goto="reviewer")
        if review["verdict"] == "pass":
            return _execute_again(state)
        attempts = state["review_attempts"].get(review["target"], 0)
        if attempts < max_review_attempts:
            return _regenerate(
                state, review["target"], review["feedback"]
            )
        if skip_checkpoints:
            return Command(
                goto=END, update={"current_step": "failed"}
            )
        return Command(goto="human_checkpoint")

    return None


def decide_next(
    state: AgentState,
    *,
    skip_checkpoints: bool = False,
    max_review_attempts: int = 3,
    max_triage_attempts: int = 3,
) -> Command:
    phase2 = _phase2_next(
        state,
        skip_checkpoints=skip_checkpoints,
        max_review_attempts=max_review_attempts,
        max_triage_attempts=max_triage_attempts,
    )
    if phase2 is not None:
        return phase2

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

    # Anything reaching here is a routing bug (row 15 fallback).
    logger.error(
        "decide_next: no routing row matched (current_step=%s)",
        state["current_step"],
    )
    return Command(goto=END, update={"current_step": "failed"})
