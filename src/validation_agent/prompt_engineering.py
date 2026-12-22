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


def build_planner_prompt(main_instruction: str, requirements: list) -> Prompt:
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
    return Prompt(system=PLANNER_SYSTEM, human=human)


def build_generator_prompt(
    skill_text: str,
    task: dict,
    input_contents: dict,
    requirement: dict | None,
    feedback: str | None,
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
