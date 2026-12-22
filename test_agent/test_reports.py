# Purpose: §12 step 7 acceptance — step reports in the fixed
# six-section format (design doc §7.3, repo design §2).
# Scenarios: all six sections in order; empty inputs/outputs/
# questions render as (none), never blank; a status outside
# completed/stopped/failed raises; write_step_report numbers
# reports sequentially under output/reports/ and returns the
# pack-relative report_path.

import sys
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from validation_agent.reports import (
    ReportError,
    build_step_report,
    write_step_report,
)


def test_report_has_six_sections_in_order():
    text = build_step_report(
        step="generate_automation",
        status="completed",
        inputs=["PW-001"],
        outputs=["output/automation/test_pw001.py"],
        summary="1 requirement -> 1 test file",
        opinion="PW-001 has no edge case yet.",
        questions=["Approve?"],
    )
    sections = [
        "- Step: generate_automation — Status: completed",
        "- Inputs:\n- PW-001",
        "- Outputs:\n- output/automation/test_pw001.py",
        "- Summary: 1 requirement -> 1 test file",
        "- Agent opinion: PW-001 has no edge case yet.",
        "- Open questions:\n- Approve?",
    ]
    positions = [text.index(section) for section in sections]
    assert positions == sorted(positions)


def test_empty_sections_render_none_and_bad_status_raises():
    text = build_step_report(
        step="plan", status="stopped", inputs=[], outputs=[],
        summary="stopped by the person",
    )
    assert text.count("- (none)") == 3
    with pytest.raises(ReportError):
        build_step_report(
            step="plan", status="done", inputs=[], outputs=[],
            summary="x",
        )


def test_write_step_report_numbers_sequentially(tmp_path):
    first = write_step_report(
        tmp_path, step="plan", status="completed",
        inputs=[], outputs=[], summary="planned",
    )
    second = write_step_report(
        tmp_path, step="generate_automation", status="completed",
        inputs=[], outputs=["output/automation/test_pw001.py"],
        summary="generated",
    )
    assert first == "output/reports/01-plan.md"
    assert second == "output/reports/02-generate-automation.md"
    assert (tmp_path / second).read_text(encoding="utf-8").startswith(
        "# Step Report: generate_automation"
    )
