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
    "execute",  # Phase 2 (Flow B)
    "triage",  # Phase 2 (Flow B)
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
    # Phase 2 (Flow B, step 9). test_results is the runner's
    # structured result (passed/exit_code/counts/log_path/...),
    # triage the triage node's verdict dict
    # (verdict test_bug|dut_bug|environment, target, feedback),
    # triage_attempts the per-target test_bug count that caps the
    # test_bug -> generator loop the way review_attempts caps the
    # review loop. Readers use .get(): checkpoints written before
    # step 9 do not carry these fields.
    test_results: dict | None
    triage: dict | None
    triage_attempts: dict[str, int]
