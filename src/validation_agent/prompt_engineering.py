# Task types for current_task:
#   1. plan_prompt: planner decides what skills + requirements + context
#      information are needed to finish other tasks. Does not generate
#      test cases itself. Uses planner LLM.
#      e.g. main_instruction.md path + read-main-instruction skill + planner LLM.
#   2. testcase_prompt: requirement + skill + validation LLM.
#      Generates feature files (BDD test cases) from requirements.
#   3. bench_prompt: DUT header (e.g. window_api.h) + requirements
#      + generate-bench skill + validation LLM. Generates bench.py.
#   4. pipeline_prompt: context + skill + validation LLM.
#      Generates CI / Jenkinsfile.
#   5. automate_prompt: BDD test cases (feature) + skill + validation LLM.
#      Generates step definitions (pytest automation).
#   6. triage_prompt: test case results + skills + validation LLM.
#      May involve RAG, MCP. Triages failures.
#   7. compress_prompt: long prompt + skill + planner LLM.
#      Summarizes the prompt into a shorter, reasonable version
#      that keeps what the skill needs. Uses planner LLM.
from dataclasses import dataclass

TASK_PARTS = {   
    "plan_prompt": ["main_instruction", "skill"],
    "testcase_prompt": ["requirements", "skill"],
    "bench_prompt": ["header", "requirements", "skill"],
    "pipeline_prompt": ["context", "skill"],
    "automate_prompt": ["feature", "skill"],
    "triage_prompt": ["results", "skill"],
    "compress_prompt": ["prompt", "skill"],
}


@dataclass(frozen=True)
class Prompt:
    """A prompt ready to become messages (design doc §4.3).

    system holds what does not change between calls (role, skill,
    output rules); human holds this call's task (one requirement,
    header, feedback). Nodes wrap these in SystemMessage /
    HumanMessage — never a bare string.
    """

    system: str
    human: str

    def __len__(self) -> int:
        return len(self.system) + len(self.human)


class PromptEngineering:


    def __init__(self, current_task):
        self.current_task_ = current_task 


    def build_prompt(self, inputs):
        #Assemble the prompt for the current task from its inputs.
        #inputs:
        #e.g {"skill": /content/of/skills, "requirements": /what/user/wants/to/run, "...": /info/that/task/need/to/finish e.g header file of C++}

        try:
            keys = TASK_PARTS[self.current_task_]
        except KeyError:
            raise ValueError(f"Unknown task:{self.current_task_}")
        
        # The skill text is the system prompt (§5.1); everything
        # else is this call's human message.
        system = inputs.get("skill", "")
        sections = []
        for key in keys:
            if key == "skill":
                continue
            sections.append(f"## {key}\n{inputs[key]}")
        return Prompt(system=system, human="\n\n".join(sections))


    def check_size(self, prompt, max_tokens):
        #detect if prompt size is over the limit

        return len(prompt) // 4 <= max_tokens  # Prompt.__len__


    def select_llm(self):
        #select what LLM is used to finish task
        if self.current_task_ in ("plan_prompt", "compress_prompt"):
            return "planner"
        return "validation"

    def prepare(self, inputs, max_tokens):
        #build and check the prompt; select the llm
        #return (prompt, llm_type). Notice the user
        #if too big, compress_prompt task first, then re-try
        prompt = self.build_prompt(inputs)
        if not self.check_size(prompt, max_tokens):
            print(f"prompt too big for context window ({max_tokens} tokens)\n \
                  trying compress prompt and retrying...")
            self.current_task_ = "compress_prompt"
            compress_inputs = dict(inputs)
            compress_inputs["prompt"] = prompt.human
            prompt = self.build_prompt(compress_inputs)

        return prompt, self.select_llm()


PLANNER_SYSTEM = """You are the chief engineer of a validation agent.
Read the input pack summary and the requirements, then output a plan:
which files to generate, in order, with which skill.

Reply with ONLY a JSON object, no prose, in exactly this shape:
{"steps": [{"step": "generate_automation",
             "requirement_id": "PW-001" or null,
             "skill": "generate-bench",
             "output": "output/automation/bench.py",
             "inputs": ["input/dut/include/window_api.h"]}]}

Rules:
- "step" is one of generate_features, generate_automation, generate_ci.
- The bench comes first: one generate-bench task producing
  output/automation/bench.py, requirement_id null, inputs listing the
  DUT C API header.
- One task per generated file. Paths are relative, never absolute,
  never containing "..".
- "inputs" lists only files that exist in the pack."""


def _rag_section(rag: list | None) -> str | None:
    """Retrieved reference material with source attribution (§5.3).

    ``rag`` is extra_context["rag"]: [{"content", "source"}, ...].
    Malformed entries are skipped, never guessed at; no usable
    entries means no section, and the prompt is exactly as before
    RAG existed."""
    if not rag:
        return None
    blocks = []
    for entry in rag:
        if not isinstance(entry, dict):
            continue
        content, source = entry.get("content"), entry.get("source")
        if isinstance(content, str) and content.strip() and isinstance(source, str):
            blocks.append(f"### source: {source}\n{content}")
    if not blocks:
        return None
    return (
        "## reference material (retrieved from the pack)\n"
        "Cite the source path when you rely on this material.\n\n"
        + "\n\n".join(blocks)
    )


def build_planner_prompt(
    main_instruction: str, requirements: list, rag: list | None = None
) -> Prompt:
    """Planner prompt (§2.3): pack overview + every requirement.

    Planning needs the whole picture, so all requirements go in;
    generation is the opposite — one requirement per prompt (§4.3).
    """
    lines = [
        f"- {req.get('req_id', '?')}: {req.get('description', '')}"
        for req in requirements
    ]
    human = (
        f"## main_instruction\n{main_instruction}\n\n"
        f"## requirements\n" + "\n".join(lines)
    )
    section = _rag_section(rag)
    if section:
        human += f"\n\n{section}"
    return Prompt(system=PLANNER_SYSTEM, human=human)


def build_generator_prompt(
    skill_text: str,
    task: dict,
    input_contents: dict,
    requirement: dict | None,
    feedback: str | None,
    rag: list | None = None,
) -> Prompt:
    """Generator prompt (§2.3, risk 6): skill as system, then exactly
    one requirement plus the task's input files as human. Numbers in
    the requirement go in verbatim — never compressed, never batched
    with other requirements."""
    sections = [f"## task\nGenerate {task['output']} using the skill above."]
    if requirement is not None:
        sections.append(
            f"## requirement {requirement.get('req_id', '')}\n"
            f"{requirement.get('description', '')}"
        )
    for path, content in input_contents.items():
        sections.append(f"## {path}\n{content}")
    section = _rag_section(rag)
    if section:
        sections.append(section)
    if feedback:
        sections.append(
            "## reviewer feedback on the previous version\n"
            f"{feedback}\nFix exactly this; keep everything else."
        )
    sections.append(
        "Reply with ONLY the file content, no explanation, "
        "no markdown fences."
    )
    return Prompt(system=skill_text, human="\n\n".join(sections))


# The §2.4 checklist lives here, in the review prompt template, not
# scattered through node code. Every item must hold; one miss = fail.
REVIEWER_SYSTEM = """You are the reviewer of a validation agent.
You check one generated file against its requirement(s). You never
rewrite the file; you only judge it.

Check every item; if any item fails, the verdict is "fail":
1. The test really constructs the condition in the requirement
   (e.g. drives current above 900mA, then asserts reversal) — not
   merely calls a function and asserts nothing raised.
2. Assertions target the requirement's exact numbers (100ms, 50mm,
   900mA, 200ms, 500ms, ±2mm, 25mm — every number, verbatim).
3. Assertions check a real effect (position really moved, state
   really changed), not just that a call did not throw.
4. The whole requirement is covered, including boundaries and both
   directions where the requirement has two.
5. Only bench API / header functions that actually exist are used;
   no invented functions, no needed function left unused.
6. Tests are independent: no execution-order dependence, no shared
   mutable state.

Reply with ONLY a JSON object, no prose, in exactly this shape:
{"verdict": "pass" or "fail",
 "feedback": "what to fix, as a direction for the generator; empty only on pass",
 "target": "the exact file path you were given",
 "checks": ["one short result per checklist item above"]}"""


def build_reviewer_prompt(
    target: str,
    target_content: str,
    requirements: list,
    input_contents: dict,
) -> Prompt:
    """Reviewer prompt (§2.3/§2.4): checklist as system, then the
    target file, its requirement(s) and the task's input files
    (header / bench API surface for checklist item 5) as human."""
    sections = [f"## file under review: {target}\n{target_content}"]
    lines = [
        f"- {req.get('req_id', '?')}: {req.get('description', '')}"
        for req in requirements
    ]
    sections.append("## requirement(s)\n" + "\n".join(lines))
    for path, content in input_contents.items():
        sections.append(f"## {path}\n{content}")
    sections.append(
        f'Review {target} against the checklist. '
        f'"target" in your reply must be exactly "{target}".'
    )
    return Prompt(system=REVIEWER_SYSTEM, human="\n\n".join(sections))


# The triage verdict rules live here, in the prompt template, like
# the reviewer checklist (§2.4). Exactly one verdict per failure
# run; when in doubt between test_bug and dut_bug, the evidence in
# the log decides — a test that asserted the requirement's exact
# numbers and saw the DUT do something else is a DUT bug.
TRIAGE_SYSTEM = """You are the triage agent of a validation agent.
A generated pytest suite just failed. You judge why, from the
test results, the pytest log, and the requirements. You never
rewrite tests or code; you only give the verdict.

Exactly one verdict:
- "test_bug": the test itself is wrong — it asserts something the
  requirement does not say, uses the bench API wrongly, or fails
  before it ever exercises the DUT. The generator will rewrite
  the target file from your feedback.
- "dut_bug": the test asserted the requirement correctly and the
  DUT behaved differently. A person will be shown your verdict;
  the agent does not fix the DUT.
- "environment": the bench, connection, files, or setup failed —
  missing files, import/collection errors in the bench, timeouts,
  no tests collected. Neither the test logic nor the DUT is at
  fault. A person will be shown your verdict.

Reply with ONLY a JSON object, no prose, in exactly this shape:
{"verdict": "test_bug" or "dut_bug" or "environment",
 "target": "the test file the verdict is about, e.g. output/automation/test_pw001.py",
 "feedback": "the evidence and, for test_bug, exactly what the generator must fix; never empty"}"""


def build_triage_prompt(
    test_results: dict,
    log_tail: str,
    requirements: list,
) -> Prompt:
    """Triage prompt (§6.5): structured results + the tail of the
    pytest log (where failures print) + requirements, so the
    verdict is judged against what the tests were supposed to
    assert, not against the log alone."""
    lines = [
        f"- {req.get('req_id', '?')}: {req.get('description', '')}"
        for req in requirements
    ]
    human = (
        f"## test results\n{test_results}\n\n"
        f"## requirements\n" + "\n".join(lines) + "\n\n"
        f"## pytest log (tail)\n{log_tail}"
    )
    return Prompt(system=TRIAGE_SYSTEM, human=human)
