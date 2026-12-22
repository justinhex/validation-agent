"""Graph topology only (design doc §1.1, §1.7).

build_graph is a pure function: deps in, compiled graph out. No
module-level graph or LLM instances, no business logic here.

Only the supervisor chooses where to go next, via the Command it
returns; every worker has exactly one static edge, back to the
supervisor. One node, one routing mechanism (§11 rule 14).
"""

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from validation_agent.nodes import (
    GraphDeps,
    make_generator_node,
    make_human_checkpoint_node,
    make_planner_node,
    make_reviewer_node,
    make_supervisor_node,
)
from validation_agent.state import AgentState

# Every node the supervisor's Command can name (routing table §1.3,
# Phase 1 rows). Declared so LangGraph knows the supervisor's possible
# destinations even though it has no static edges.
SUPERVISOR_DESTINATIONS = (
    "planner",
    "generator",
    "reviewer",
    "human_checkpoint",
    END,
)

WORKERS = ("planner", "generator", "reviewer", "human_checkpoint")


def build_graph(deps: GraphDeps, *, checkpointer=None):
    builder = StateGraph(AgentState)
    builder.add_node(
        "supervisor",
        make_supervisor_node(deps),
        destinations=SUPERVISOR_DESTINATIONS,
    )
    # RetryPolicy only on the LLM-calling nodes (§1.7): the supervisor
    # is a pure function and human_checkpoint waits on a person.
    builder.add_node(
        "planner",
        make_planner_node(deps),
        retry_policy=RetryPolicy(max_attempts=3),
    )
    builder.add_node(
        "generator",
        make_generator_node(deps),
        retry_policy=RetryPolicy(max_attempts=3),
    )
    builder.add_node(
        "reviewer",
        make_reviewer_node(deps),
        retry_policy=RetryPolicy(max_attempts=3),
    )
    builder.add_node("human_checkpoint", make_human_checkpoint_node(deps))

    builder.add_edge(START, "supervisor")
    for worker in WORKERS:
        builder.add_edge(worker, "supervisor")
    # No edge out of the supervisor: its Command decides.

    return builder.compile(checkpointer=checkpointer)
