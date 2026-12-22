"""Step reports (design doc §7.3, repo design §2).

One fixed six-section format for every step, written by the driver —
never by a node — to output/reports/NN-<step>.md. The checkpoint
payload carries only the report path and a summary; the full report
stays on disk so state and interrupts never carry file contents.
"""

import re
from pathlib import Path

from validation_agent.errors import ValidationAgentError

_STATUSES = ("completed", "stopped", "failed")
_NUMBERED = re.compile(r"^(\d+)-.*\.md$")


class ReportError(ValidationAgentError):
    """A step report was asked for with a status outside the fixed
    completed / stopped / failed set."""


def _bullets(items: list[str]) -> str:
    if not items:
        return "- (none)"
    return "\n".join(f"- {item}" for item in items)


def build_step_report(
    *,
    step: str,
    status: str,
    inputs: list[str],
    outputs: list[str],
    summary: str,
    opinion: str = "None.",
    questions: list[str] | None = None,
) -> str:
    """The six sections, always in the same order: step, inputs,
    outputs, summary, agent opinion, open questions."""
    if status not in _STATUSES:
        raise ReportError(
            f"report status must be one of {_STATUSES}, got {status!r}"
        )
    return (
        f"# Step Report: {step}\n"
        f"- Step: {step} — Status: {status}\n"
        f"- Inputs:\n{_bullets(inputs)}\n"
        f"- Outputs:\n{_bullets(outputs)}\n"
        f"- Summary: {summary}\n"
        f"- Agent opinion: {opinion}\n"
        f"- Open questions:\n{_bullets(questions or [])}\n"
    )


def write_step_report(
    pack_root: Path,
    *,
    step: str,
    status: str,
    inputs: list[str],
    outputs: list[str],
    summary: str,
    opinion: str = "None.",
    questions: list[str] | None = None,
) -> str:
    """Write the next numbered report; return its pack-relative path
    (the value the checkpoint payload carries as report_path)."""
    pack_root = Path(pack_root)
    reports_dir = pack_root / "output" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    highest = 0
    for existing in reports_dir.iterdir():
        match = _NUMBERED.match(existing.name)
        if match:
            highest = max(highest, int(match.group(1)))
    filename = f"{highest + 1:02d}-{step.replace('_', '-')}.md"
    (reports_dir / filename).write_text(
        build_step_report(
            step=step,
            status=status,
            inputs=inputs,
            outputs=outputs,
            summary=summary,
            opinion=opinion,
            questions=questions,
        ),
        encoding="utf-8",
    )
    return f"output/reports/{filename}"
