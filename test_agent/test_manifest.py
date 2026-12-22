# Purpose: §12 step 7 acceptance — manifest sync four states and
# adopt/revert (repo design §7, design doc §1.6/§3.6).
# Scenarios: missing/corrupt manifest reports unknown, never clean;
# ok/modified/added/deleted classified by hash; only durable dirs
# sync; adopt marks hand-modified vs hand-added and preserves
# provenance; accept-deletion and delete-added; revert restores from
# the snapshot mirror and raises loud without one; record_generated
# carries step + requirement IDs from the plan; decisions recorded.

import sys
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from validation_agent.errors import ManifestError
from validation_agent.manifest import (
    accept_deletion,
    adopt,
    delete_added,
    load_manifest,
    record_decision,
    record_generated,
    revert,
    sync_status,
)

TARGET = "output/automation/test_pw001.py"
PLAN = {
    "steps": [
        {
            "step": "generate_automation",
            "requirement_id": "PW-001",
            "skill": "generate-tests",
            "output": TARGET,
            "inputs": [],
        }
    ]
}


def _write(tmp_path, rel, text):
    file = tmp_path / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def test_missing_manifest_reports_unknown_not_clean(tmp_path):
    _write(tmp_path, TARGET, "def test_a():\n    assert True\n")
    status = sync_status(tmp_path)
    assert status["manifest_missing"] is True
    assert status["added"] == [TARGET]
    assert status["ok"] == []


def test_corrupt_manifest_reports_unknown_not_clean(tmp_path):
    _write(tmp_path, TARGET, "def test_a():\n    assert True\n")
    _write(tmp_path, "output/manifest.json", "{not json")
    status = sync_status(tmp_path)
    assert status["manifest_corrupt"] is True
    assert status["added"] == [TARGET]
    with pytest.raises(ManifestError):
        load_manifest(tmp_path)


def test_record_generated_then_ok_with_provenance(tmp_path):
    _write(tmp_path, TARGET, "def test_a():\n    assert True\n")
    record_generated(tmp_path, [TARGET], PLAN)
    status = sync_status(tmp_path)
    assert status["ok"] == [TARGET]
    entry = load_manifest(tmp_path)["files"][TARGET]
    assert entry["source"] == "generated"
    assert entry["step"] == "generate_automation"
    assert entry["requirement_ids"] == ["PW-001"]


def test_four_states_and_only_durable_dirs_sync(tmp_path):
    _write(tmp_path, TARGET, "original\n")
    _write(tmp_path, "output/features/pw001.feature", "Feature: x\n")
    record_generated(
        tmp_path, [TARGET, "output/features/pw001.feature"], PLAN
    )
    _write(tmp_path, TARGET, "hand edited\n")                    # modified
    _write(tmp_path, "output/ci/Jenkinsfile", "pipeline {}\n")   # added
    (tmp_path / "output/features/pw001.feature").unlink()        # deleted
    _write(tmp_path, "output/reports/01-plan.md", "# report\n")  # ignored
    _write(tmp_path, "output/logs/run.log", "log\n")             # ignored
    status = sync_status(tmp_path)
    assert status["modified"] == [TARGET]
    assert status["added"] == ["output/ci/Jenkinsfile"]
    assert status["deleted"] == ["output/features/pw001.feature"]
    assert status["ok"] == []


def test_adopt_marks_hand_modified_and_hand_added(tmp_path):
    _write(tmp_path, TARGET, "original\n")
    record_generated(tmp_path, [TARGET], PLAN)
    _write(tmp_path, TARGET, "hand edited\n")
    entry = adopt(tmp_path, TARGET)
    assert entry["source"] == "hand-modified"
    assert entry["step"] == "generate_automation"  # provenance kept
    assert sync_status(tmp_path)["ok"] == [TARGET]

    _write(tmp_path, "output/automation/helper.py", "x = 1\n")
    entry = adopt(tmp_path, "output/automation/helper.py")
    assert entry["source"] == "hand-added"


def test_accept_deletion_and_delete_added(tmp_path):
    _write(tmp_path, TARGET, "original\n")
    record_generated(tmp_path, [TARGET], PLAN)
    (tmp_path / TARGET).unlink()
    accept_deletion(tmp_path, TARGET)
    assert sync_status(tmp_path)["deleted"] == []

    _write(tmp_path, "output/automation/stray.py", "x = 1\n")
    delete_added(tmp_path, "output/automation/stray.py")
    assert not (tmp_path / "output/automation/stray.py").exists()
    assert sync_status(tmp_path)["added"] == []


def test_revert_restores_snapshot_and_raises_without_one(tmp_path):
    _write(tmp_path, TARGET, "original\n")
    record_generated(tmp_path, [TARGET], PLAN)
    _write(tmp_path, TARGET, "hand edited\n")
    with pytest.raises(ManifestError):
        revert(tmp_path, TARGET)  # no snapshot: loud, never invented

    _write(
        tmp_path,
        "output/.snapshots/automation/test_pw001.py",
        "original\n",
    )
    entry = revert(tmp_path, TARGET)
    assert entry["source"] == "generated"
    assert (tmp_path / TARGET).read_text(encoding="utf-8") == "original\n"
    assert sync_status(tmp_path)["ok"] == [TARGET]


def test_non_durable_paths_and_missing_files_raise(tmp_path):
    with pytest.raises(ManifestError):
        adopt(tmp_path, "output/reports/01-plan.md")
    with pytest.raises(ManifestError):
        adopt(tmp_path, "output/automation/missing.py")
    with pytest.raises(ManifestError):
        record_generated(tmp_path, ["../outside.py"], PLAN)


def test_record_decision_lands_in_manifest(tmp_path):
    record_decision(
        tmp_path,
        run_id="run-1",
        step="generate_automation",
        decision="approve",
    )
    manifest = load_manifest(tmp_path)
    assert manifest["steps"] == {"generate_automation": "approve"}
    assert manifest["decisions"][0]["decision"] == "approve"
    assert manifest["decisions"][0]["run_id"] == "run-1"
