"""Run orchestration (design doc §1.6, §10.3).

The driver owns everything around the graph: building deps from
settings, opening the SqliteSaver checkpointer, and the
invoke/resume loop that stops at human checkpoints and feeds the
person's decision back in. It never builds prompts, calls an LLM
directly, decides routing, or writes generated files — those belong
to nodes and the supervisor. Step reports and the manifest join
here in step 7; sync preflight needs manifest.py, so it lands
there too, not as a stub here.

Checkpoint state is execution state only (§1.6): it records where a
run stopped so the same run_id can resume, even in a new process.
It is never the record of what output/ contains.
"""

import sqlite3
from pathlib import Path
from typing import Callable

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from validation_agent.config import Settings, model_config
from validation_agent.errors import ValidationAgentError
from validation_agent.graph import build_graph
from validation_agent.model import create_chat_model
from validation_agent.nodes import GraphDeps
from validation_agent.state import AgentState

# Safety net against a routing bug looping forever (§1.4). A full
# Flow A run is a few dozen steps; 100 only fires on a bug.
RECURSION_LIMIT = 100


class DriverError(ValidationAgentError):
    """The run itself failed at the driver level (e.g. the
    recursion safety net fired). Node errors propagate as their
    own typed errors, unwrapped."""


def build_deps(
    settings: Settings,
    *,
    skills_dir: Path = Path("skills"),
    skip_checkpoints: bool = False,
) -> GraphDeps:
    """Settings -> GraphDeps (§9.2), one LLM instance per agent.

    Generator and reviewer read the same "hil" role config today
    but get separate instances, so swapping one role's model later
    is a .env change, not a code change. A missing role raises
    KeyError from model_config — loud, before any run starts.
    """
    planner = model_config(settings, "planner")
    hil = model_config(settings, "hil")
    return GraphDeps(
        planner_llm=create_chat_model(**planner.to_kwargs()),
        generator_llm=create_chat_model(**hil.to_kwargs()),
        reviewer_llm=create_chat_model(**hil.to_kwargs()),
        skills_dir=skills_dir,
        skip_checkpoints=skip_checkpoints,
        max_review_attempts=settings.max_review_attempts,
    )


def open_checkpointer(checkpoint_path: Path) -> SqliteSaver:
    """SqliteSaver on disk for real runs (§1.6); tests use
    InMemorySaver or a tmp-path file through this same function.
    The parent directory is created; the file itself is execution
    state and stays out of git (.checkpoints/ is gitignored)."""
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(checkpoint_path), check_same_thread=False
    )
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def run_graph(
    graph,
    initial_state: AgentState | None,
    *,
    run_id: str,
    decide: Callable[[dict], dict],
) -> dict:
    """Invoke, stopping at each human checkpoint for decide(payload)
    to return the §1.5 decision dict, then resume on the same
    thread_id (§1.5, §1.6).

    Pass initial_state=None with an existing run_id to resume a run
    that stopped at a checkpoint in an earlier process: the first
    invoke then only surfaces the pending interrupt, and decide is
    asked before anything new runs.

    Returns the final state. A routing loop that hits the
    recursion safety net raises DriverError instead of spinning;
    typed node errors propagate unchanged.
    """
    config = {
        "configurable": {"thread_id": run_id},
        "recursion_limit": RECURSION_LIMIT,
    }
    try:
        result = graph.invoke(initial_state, config)
        while "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            decision = decide(payload)
            result = graph.invoke(Command(resume=decision), config)
    except GraphRecursionError as exc:
        raise DriverError(
            f"run {run_id!r} hit the recursion limit "
            f"({RECURSION_LIMIT}); this is a routing bug, "
            f"not a long run"
        ) from exc
    return result


def run(
    settings: Settings,
    initial_state: AgentState | None,
    *,
    run_id: str,
    decide: Callable[[dict], dict],
    skills_dir: Path = Path("skills"),
    skip_checkpoints: bool = False,
) -> dict:
    """Real-run entry: settings -> deps -> graph on SqliteSaver ->
    invoke/resume loop. The CLI (argparse only) calls this; it is
    also what a resume command calls with initial_state=None and
    the original run_id."""
    deps = build_deps(
        settings,
        skills_dir=skills_dir,
        skip_checkpoints=skip_checkpoints,
    )
    graph = build_graph(
        deps, checkpointer=open_checkpointer(settings.checkpoint_path)
    )
    return run_graph(
        graph, initial_state, run_id=run_id, decide=decide
    )
