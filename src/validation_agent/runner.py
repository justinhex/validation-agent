"""Run the generated pytest suite (design doc Flow B, step 9).

The executor node's hands: subprocess pytest on output/automation,
a hard timeout, the full output in output/logs/, and a structured
result dict for state["test_results"]. The suite under
output/automation is LLM-generated (bench.py + test_*.py); this
module only runs it and reports what really happened.

No fake pass (risk 1): passed is True only when pytest exits 0
AND at least one test was collected and passed. A missing
automation directory, zero collected tests (pytest exit 5), a
collection error, or a timeout are all structured failures for
triage to judge — never a pass, never an exception into the graph.
"""

import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

AUTOMATION_DIR = "output/automation"
LOG_DIR = "output/logs"
DEFAULT_TIMEOUT_S = 600


def _counts(junit_path: Path) -> dict | None:
    """Test counts from pytest's JUnit XML, or None when the file
    is missing/unreadable (e.g. pytest died before writing it).
    Counts are evidence, not the verdict: the exit code decides
    passed, the counts explain it."""
    try:
        root = ET.parse(junit_path).getroot()
    except (OSError, ET.ParseError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root)
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in totals:
            try:
                totals[key] += int(suite.get(key, 0))
            except ValueError:
                return None
    return totals


def run_pytest(
    pack_root: Path,
    *,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    automation_dir: str = AUTOMATION_DIR,
    log_dir: str = LOG_DIR,
    python_executable: str | None = None,
) -> dict:
    """Run pytest once; return the test_results dict.

    Shape: {passed, exit_code, timed_out, counts, duration_s,
    log_path, summary}. log_path is relative to pack_root, like
    every other path in state. exit_code is None when pytest
    never ran (missing/empty automation) or was killed on timeout.
    """
    pack_root = Path(pack_root)
    logs = pack_root / log_dir
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    log_path = logs / f"pytest-{stamp}.log"
    junit_path = logs / f"pytest-{stamp}.xml"
    rel_log = f"{log_dir}/{log_path.name}"

    def result(passed, exit_code, timed_out, counts, duration, summary):
        return {
            "passed": passed,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "counts": counts,
            "duration_s": round(duration, 3),
            "log_path": rel_log,
            "summary": summary,
        }

    automation = pack_root / automation_dir
    test_files = (
        sorted(automation.glob("test_*.py"))
        if automation.is_dir()
        else []
    )
    if not test_files:
        summary = (
            f"no generated tests to run: {automation_dir}/ has no "
            "test_*.py (Flow A has not generated the suite yet, "
            "or output/ was cleaned)"
        )
        log_path.write_text(summary + "\n", encoding="utf-8")
        return result(False, None, False, None, 0.0, summary)

    command = [
        python_executable or sys.executable,
        "-m",
        "pytest",
        automation_dir,
        "-q",
        "-p",
        "no:cacheprovider",
        f"--junitxml={log_dir}/{junit_path.name}",
    ]
    started = time.monotonic()
    timed_out = False
    exit_code: int | None = None
    try:
        proc = subprocess.run(
            command,
            cwd=pack_root,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        exit_code = proc.returncode
        output = proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        # subprocess.run has already killed the child. Partial
        # output is evidence for triage; a hang is a failure,
        # never a pass.
        timed_out = True
        output = (exc.stdout or b"")
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        stderr = exc.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        output += stderr
        output += f"\n[validation-agent] pytest timed out after {timeout_s}s and was killed\n"
    duration = time.monotonic() - started
    log_path.write_text(output, encoding="utf-8")
    counts = _counts(junit_path)

    if timed_out:
        return result(
            False, None, True, counts, duration,
            f"pytest timed out after {timeout_s}s",
        )
    if exit_code == 0 and counts and counts["tests"] > 0:
        return result(
            True, exit_code, False, counts, duration,
            f"{counts['tests']} test(s) passed",
        )
    if exit_code == 0:
        # Exit 0 with no collected tests would be a fake pass.
        return result(
            False, exit_code, False, counts, duration,
            "pytest exited 0 but collected no tests",
        )
    if counts:
        summary = (
            f"pytest exit {exit_code}: {counts['failures']} "
            f"failure(s), {counts['errors']} error(s) in "
            f"{counts['tests']} test(s)"
        )
    else:
        summary = f"pytest exit {exit_code} (see {rel_log})"
    return result(False, exit_code, False, counts, duration, summary)
