from operator import add
from typing import Annotated, Literal, TypedDict

# current_step is a Literal, not a free string (§3.3): a misspelled
# step name is a type error at write time, not a routing bug at
# run time.
StepName = Literal[
    "plan",
    "generate_features",
    "generate_automation",
    "generate_ci",
    "review",
    "escalate",
    "human_checkpoint",
    "execute",  # Phase 2
    "triage",  # Phase 2
    "done",
    "stopped",
    "failed",
]


class AgentState(TypedDict):
    pack_root: str
    requirements: list[dict]
    plan: dict | None
    # The one accumulating field (§3.1): the generator returns just the
    # new path(s) and LangGraph appends them via the add reducer.
    generated_files: Annotated[list[str], add]
    review: dict | None
    review_attempts: dict[str, int]
    human_decision: str | None
    manifest: dict | None
    extra_context: dict | None
    current_step: StepName
