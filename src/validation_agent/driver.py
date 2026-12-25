"""Run orchestration (design doc §1.6, §10.3).

The driver owns everything around the graph: building deps from
settings, opening the SqliteSaver checkpointer, and the
invoke/resume loop that stops at human checkpoints and feeds the
person's decision back in, the sync preflight that stops a run when
output/ has drifted from the manifest, and the step reports and
manifest updates written as nodes complete (step 7). It never builds
prompts, calls an LLM directly, decides routing, or writes generated
files — those belong to nodes and the supervisor.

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
from validation_agent import manifest as manifest_store
from validation_agent.graph import build_graph
from validation_agent.model import create_chat_model
from validation_agent.reports import write_step_report
from validation_agent.nodes import GraphDeps
from validation_agent.retrieval import build_retriever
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
    pack_root: Path | None = None,
) -> GraphDeps:
    """Settings -> GraphDeps (§9.2), one LLM instance per agent.

    Generator and reviewer read the same "hil" role config today
    but get separate instances, so swapping one role's model later
    is a .env change, not a code change. A missing role raises
    KeyError from model_config — loud, before any run starts.

    With pack_root, the retriever is built over the pack (§5.3,
    lexical for now — step 8 option A). MCP: if the pack carries
    input/mcp.json the run asked for MCP, but no transport exists
    yet, so that fails loud here instead of pretending to connect;
    without mcp.json, mcp_manager is None (§9.2). When the
    transport lands, this is where MCPManager(client,
    call_budget=settings.mcp_call_budget) gets built.
    """
    retriever = None
    if pack_root is not None:
        pack_root = Path(pack_root)
        if (pack_root / "input" / "mcp.json").is_file():
            raise DriverError(
                "input/mcp.json present but no MCP transport is "
                "built yet (step 8 option A: MCPManager interface "
                "only, budget would be "
                f"{settings.mcp_call_budget}); remove input/mcp.json "
                "to run without MCP, or wait for the transport step"
            )
        retriever = build_retriever(pack_root, settings)
    planner = model_config(settings, "planner")
    hil = model_config(settings, "hil")
    return GraphDeps(
        planner_llm=create_chat_model(**planner.to_kwargs()),
        generator_llm=create_chat_model(**hil.to_kwargs()),
        reviewer_llm=create_chat_model(**hil.to_kwargs()),
        # Triage shares the hil role config today, own instance
        # like generator/reviewer; a dedicated TRIAGE_* role in
        # .env is a config change once build_deps reads it.
        triage_llm=create_chat_model(**hil.to_kwargs()),
        skills_dir=skills_dir,
        mcp_manager=None,
        retriever=retriever,
        skip_checkpoints=skip_checkpoints,
        max_review_attempts=settings.max_review_attempts,
        pytest_timeout_s=settings.pytest_timeout_s,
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


# Drift resolutions a person may choose at preflight, per drift kind
# (repo design §7). "ignore" is an explicit human choice to run with
# the drift in place; anything not listed here is rejected loud.
_DRIFT_ACTIONS = {
    "modified": {"adopt", "revert", "ignore"},
    "added": {"adopt", "delete", "ignore"},
    "deleted": {"accept_deletion", "ignore"},
}


def status(pack_root: Path) -> dict:
    """The `validation-agent status` report: scan output/, compare
    against the manifest, change nothing."""
    return manifest_store.sync_status(Path(pack_root))


def preflight_sync(
    pack_root: Path,
    resolve_drift: Callable[[str, str], str] | None = None,
) -> dict:
    """Stop before a run when output/ drifted from the manifest.

    Each drifted file goes to resolve_drift(path, kind), which
    returns one of the §7 actions for that kind. With no resolver,
    drift raises DriverError listing every drifted file — a run
    never silently overwrites a hand edit. Returns the post-
    resolution status (ignored drift still shows, by the person's
    explicit choice).
    """
    pack_root = Path(pack_root)
    current = manifest_store.sync_status(pack_root)
    drift = [
        (path, kind)
        for kind in ("modified", "added", "deleted")
        for path in current[kind]
    ]
    if not drift:
        return current
    if resolve_drift is None:
        listing = ", ".join(f"{path} ({kind})" for path, kind in drift)
        raise DriverError(
            f"output drifted from the manifest: {listing}. "
            "Resolve each file (adopt / revert / delete / "
            "accept_deletion) before running."
        )
    for path, kind in drift:
        action = resolve_drift(path, kind)
        if action not in _DRIFT_ACTIONS[kind]:
            raise DriverError(
                f"invalid drift resolution {action!r} for {path} "
                f"({kind}); expected one of "
                f"{sorted(_DRIFT_ACTIONS[kind])}"
            )
        if action == "adopt":
            manifest_store.adopt(pack_root, path)
        elif action == "revert":
            manifest_store.revert(pack_root, path)
        elif action == "delete":
            manifest_store.delete_added(pack_root, path)
        elif action == "accept_deletion":
            manifest_store.accept_deletion(pack_root, path)
        # "ignore": the person's explicit choice; nothing changes.
    return manifest_store.sync_status(pack_root)


def _stream_once(graph, graph_input, config, on_update) -> dict | None:
    """Stream one invoke/resume leg; return the interrupt payload if
    the graph stopped at a human checkpoint, else None. Node
    completions go to on_update(node, update) as they happen, which
    is where the driver writes reports and manifest updates (§10.3).
    """
    payload = None
    for chunk in graph.stream(
        graph_input, config, stream_mode="updates"
    ):
        for node, update in chunk.items():
            if node == "__interrupt__":
                payload = update[0].value
            elif on_update is not None:
                on_update(node, update or {})
    return payload


def run_graph(
    graph,
    initial_state: AgentState | None,
    *,
    run_id: str,
    decide: Callable[[dict], dict],
    pack_root: Path | None = None,
    resolve_drift: Callable[[str, str], str] | None = None,
) -> dict:
    """Stream, stopping at each human checkpoint for decide(payload)
    to return the §1.5 decision dict, then resume on the same
    thread_id (§1.5, §1.6).

    Pass initial_state=None with an existing run_id to resume a run
    that stopped at a checkpoint in an earlier process: the first
    leg then only surfaces the pending interrupt, and decide is
    asked before anything new runs.

    With pack_root set, the driver also does its step-7 work: sync
    preflight before the run (drift needs resolve_drift or the run
    refuses to start), a manifest record as each file is generated,
    a step report at each checkpoint (its path joins the payload as
    report_path, so the person reads the report before deciding),
    the decision recorded in the manifest, and a final report.

    Returns the final state. A routing loop that hits the
    recursion safety net raises DriverError instead of spinning;
    typed node errors propagate unchanged.
    """
    pack_root = Path(pack_root) if pack_root is not None else None
    if pack_root is not None:
        preflight_sync(pack_root, resolve_drift)
    config = {
        "configurable": {"thread_id": run_id},
        "recursion_limit": RECURSION_LIMIT,
    }

    def on_update(node, update):
        if pack_root is None or node != "generator":
            return
        generated = update.get("generated_files") or []
        if generated:
            plan = graph.get_state(config).values.get("plan")
            manifest_store.record_generated(
                pack_root, generated, plan
            )

    graph_input = initial_state
    try:
        while True:
            payload = _stream_once(
                graph, graph_input, config, on_update
            )
            if payload is None:
                break
            if pack_root is not None:
                payload = {
                    **payload,
                    "report_path": write_step_report(
                        pack_root,
                        step=payload["step"],
                        status="completed",
                        inputs=[],
                        outputs=list(payload.get("files") or []),
                        summary=payload.get("summary", ""),
                        questions=[
                            "Approve, redo with a direction, "
                            "or stop?"
                        ],
                    ),
                }
            decision = decide(payload)
            if pack_root is not None:
                manifest_store.record_decision(
                    pack_root,
                    run_id=run_id,
                    step=payload["step"],
                    decision=decision["decision"],
                )
            graph_input = Command(resume=decision)
    except GraphRecursionError as exc:
        if pack_root is not None:
            write_step_report(
                pack_root,
                step="run",
                status="failed",
                inputs=[],
                outputs=[],
                summary=(
                    f"run {run_id!r} hit the recursion limit "
                    f"({RECURSION_LIMIT})"
                ),
            )
        raise DriverError(
            f"run {run_id!r} hit the recursion limit "
            f"({RECURSION_LIMIT}); this is a routing bug, "
            f"not a long run"
        ) from exc
    result = graph.get_state(config).values
    if pack_root is not None:
        stopped = result.get("current_step") == "stopped"
        write_step_report(
            pack_root,
            step=result.get("current_step", "run"),
            status="stopped" if stopped else "completed",
            inputs=[
                f"{len(result.get('requirements') or [])} "
                "requirement(s)"
            ],
            outputs=list(result.get("generated_files") or []),
            summary=(
                f"run {run_id!r} finished at "
                f"{result.get('current_step')!r} with "
                f"{len(result.get('generated_files') or [])} "
                "generated file(s)"
            ),
        )
    return result

def run(
    settings: Settings,
    initial_state: AgentState | None,
    *,
    run_id: str,
    decide: Callable[[dict], dict],
    skills_dir: Path = Path("skills"),
    skip_checkpoints: bool = False,
    resolve_drift: Callable[[str, str], str] | None = None,
) -> dict:
    """Real-run entry: settings -> deps -> graph on SqliteSaver ->
    invoke/resume loop. The CLI (argparse only) calls this; it is
    also what a resume command calls with initial_state=None and
    the original run_id."""
    pack_root = (
        Path(initial_state["pack_root"])
        if initial_state is not None
        else None
    )
    # On resume (initial_state=None) the pack is unknown here, so
    # no retriever is built; planning already happened before the
    # checkpoint, so nothing downstream needs it this leg.
    deps = build_deps(
        settings,
        skills_dir=skills_dir,
        skip_checkpoints=skip_checkpoints,
        pack_root=pack_root,
    )
    graph = build_graph(
        deps, checkpointer=open_checkpointer(settings.checkpoint_path)
    )
    return run_graph(
        graph,
        initial_state,
        run_id=run_id,
        decide=decide,
        pack_root=pack_root,
        resolve_drift=resolve_drift,
    )


def initial_test_state(pack_root: Path) -> AgentState:
    """Flow B entry state for `validation-agent test` (step 9):
    no plan — the generated suite already on disk under
    output/automation is the input. current_step="execute" is
    what routing row 11 keys on; requirements are parsed from
    input/requirements/*.md when present so triage and the
    reviewer judge against them (absent = empty, not an error:
    the suite can still run)."""
    from validation_agent.helpers.requirements_parser import (
        parse_requirements,
    )

    pack_root = Path(pack_root)
    automation = pack_root / "output" / "automation"
    generated = (
        sorted(
            f"output/automation/{path.name}"
            for path in automation.glob("*.py")
        )
        if automation.is_dir()
        else []
    )
    requirements = []
    req_dir = pack_root / "input" / "requirements"
    if req_dir.is_dir():
        for req_file in sorted(req_dir.glob("*.md")):
            requirements.extend(
                {
                    "req_id": req.req_id,
                    "description": req.description,
                    "path": str(req_file),
                }
                for req in parse_requirements(str(req_file))
            )
    return AgentState(
        pack_root=str(pack_root),
        requirements=requirements,
        plan=None,
        generated_files=generated,
        review=None,
        review_attempts={},
        human_decision=None,
        manifest=None,
        extra_context=None,
        current_step="execute",
        test_results=None,
        triage=None,
        triage_attempts={},
    )


def run_test(
    settings: Settings,
    pack_root: Path,
    *,
    run_id: str,
    decide: Callable[[dict], dict],
    skills_dir: Path = Path("skills"),
    skip_checkpoints: bool = False,
    resolve_drift: Callable[[str, str], str] | None = None,
) -> dict:
    """Flow B entry: settings -> deps -> graph -> executor first.
    The CLI's `test` subcommand calls this; decide answers human
    checkpoints (dut_bug / environment / capped test_bug)."""
    pack_root = Path(pack_root)
    deps = build_deps(
        settings,
        skills_dir=skills_dir,
        skip_checkpoints=skip_checkpoints,
        pack_root=pack_root,
    )
    graph = build_graph(
        deps, checkpointer=open_checkpointer(settings.checkpoint_path)
    )
    return run_graph(
        graph,
        initial_test_state(pack_root),
        run_id=run_id,
        decide=decide,
        pack_root=pack_root,
        resolve_drift=resolve_drift,
    )
