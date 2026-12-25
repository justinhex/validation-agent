# Purpose: §12 step 9 acceptance for runner.py — subprocess pytest
# on output/automation with a timeout, a log under output/logs/,
# and a structured result that never fake-passes.
# Scenarios: a passing suite passes with counts; a deliberately
# failing suite really fails (exit 1, failure in the log — the
# no-fake-pass smoke); a missing/empty automation directory is a
# structured failure, not a pass and not an exception; a hanging
# suite is killed at the timeout and reported timed_out.
# The suites written here are test fixtures in a tmp pack, not
# product tests: bench.py / DUT tests in a real pack stay
# LLM-generated under output/automation.

import sys
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from validation_agent.runner import run_pytest


def _pack(tmp_path, test_source=None):
    automation = tmp_path / "output" / "automation"
    automation.mkdir(parents=True)
    if test_source is not None:
        (automation / "test_fixture.py").write_text(
            test_source, encoding="utf-8"
        )
    return tmp_path


def test_passing_suite_passes_with_counts_and_log(tmp_path):
    pack = _pack(
        tmp_path,
        "def test_position():\n    assert 25 == 25\n",
    )
    result = run_pytest(pack, timeout_s=60)
    assert result["passed"] is True
    assert result["exit_code"] == 0
    assert result["timed_out"] is False
    assert result["counts"]["tests"] == 1
    assert result["counts"]["failures"] == 0
    log = pack / result["log_path"]
    assert log.is_file()
    assert "1 passed" in log.read_text(encoding="utf-8")


def test_failing_suite_really_fails_no_fake_pass(tmp_path):
    # The deliberately failing fixture: if the runner reported a
    # pass here, every downstream verdict would be fiction.
    pack = _pack(
        tmp_path,
        "def test_position():\n    assert 50 == 25\n",
    )
    result = run_pytest(pack, timeout_s=60)
    assert result["passed"] is False
    assert result["exit_code"] == 1
    assert result["counts"]["failures"] == 1
    log = (pack / result["log_path"]).read_text(encoding="utf-8")
    assert "assert 50 == 25" in log


def test_missing_automation_is_structured_failure(tmp_path):
    result = run_pytest(tmp_path, timeout_s=60)
    assert result["passed"] is False
    assert result["exit_code"] is None
    assert "no generated tests" in result["summary"]
    assert (tmp_path / result["log_path"]).is_file()


def test_empty_automation_is_structured_failure(tmp_path):
    pack = _pack(tmp_path, test_source=None)
    result = run_pytest(pack, timeout_s=60)
    assert result["passed"] is False
    assert result["exit_code"] is None


def test_hanging_suite_times_out_and_fails(tmp_path):
    pack = _pack(
        tmp_path,
        "import time\n\ndef test_hang():\n    time.sleep(30)\n",
    )
    result = run_pytest(pack, timeout_s=2)
    assert result["passed"] is False
    assert result["timed_out"] is True
    assert result["exit_code"] is None
    assert result["duration_s"] < 20
