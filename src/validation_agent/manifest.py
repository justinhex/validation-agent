"""Manifest and output sync (design doc §1.6, §3.6, repo design §7).

`output/manifest.json` is the record of what output/ contains: the
checkpoint is volatile execution state, this file is the system of
record. Only durable assets sync — output/features, output/automation
and output/ci. Reports, logs, triage and snapshots are run records,
not assets, and never enter the manifest.

Sync compares disk hashes against the manifest and sorts every
durable file into ok / modified / added / deleted. Drift is never
resolved silently here: adopt, revert, delete and accept-deletion are
explicit calls the driver makes after a person decides (§7).
"""

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from validation_agent.errors import ManifestError

MANIFEST_VERSION = 1
DURABLE_DIRS = ("features", "automation", "ci")


def manifest_path(pack_root: Path) -> Path:
    return Path(pack_root) / "output" / "manifest.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_durable(path: str) -> str:
    """Normalize to a pack-relative POSIX path and require it to be a
    durable asset. Anything else is a caller bug, raised loud."""
    normalized = path.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if (
        len(parts) < 3
        or parts[0] != "output"
        or parts[1] not in DURABLE_DIRS
        or ".." in parts
    ):
        raise ManifestError(
            f"not a durable output path: {path!r} (expected "
            f"output/<{'|'.join(DURABLE_DIRS)}>/...)"
        )
    return normalized


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def empty_manifest() -> dict:
    return {
        "version": MANIFEST_VERSION,
        "files": {},
        "steps": {},
        "decisions": [],
    }


def load_manifest(pack_root: Path) -> dict | None:
    """The manifest dict, or None when no manifest exists yet.

    A manifest that exists but does not parse, or parses to the wrong
    shape, raises ManifestError — the driver decides how to treat a
    corrupt baseline (sync_status treats it as unknown output); this
    function never guesses a repaired manifest.
    """
    path = manifest_path(pack_root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ManifestError(f"manifest is corrupt: {path}: {exc}") from exc
    if (
        not isinstance(data, dict)
        or data.get("version") != MANIFEST_VERSION
        or not isinstance(data.get("files"), dict)
        or not isinstance(data.get("steps"), dict)
        or not isinstance(data.get("decisions"), list)
    ):
        raise ManifestError(f"manifest has the wrong shape: {path}")
    return data


def save_manifest(pack_root: Path, manifest: dict) -> Path:
    """Write atomically (tmp file + replace) so a crash mid-write
    cannot leave a half-written baseline."""
    path = manifest_path(pack_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def scan_durable(pack_root: Path) -> dict[str, str]:
    """{pack-relative path: sha256} for every durable file on disk."""
    pack_root = Path(pack_root)
    found: dict[str, str] = {}
    for name in DURABLE_DIRS:
        base = pack_root / "output" / name
        if not base.is_dir():
            continue
        for file in sorted(base.rglob("*")):
            if file.is_file():
                rel = file.relative_to(pack_root).as_posix()
                found[rel] = sha256_file(file)
    return found


def sync_status(pack_root: Path) -> dict:
    """Four-state drift report; reads only, changes nothing.

    A missing or corrupt manifest means the baseline is unknown, so
    every durable file on disk reports as added and the caller sees
    manifest_missing / manifest_corrupt instead of a fake clean bill.
    """
    pack_root = Path(pack_root)
    missing = corrupt = False
    try:
        manifest = load_manifest(pack_root)
    except ManifestError:
        manifest, corrupt = None, True
    if manifest is None and not corrupt:
        missing = True
    recorded = (manifest or empty_manifest())["files"]
    on_disk = scan_durable(pack_root)

    status = {
        "ok": [],
        "modified": [],
        "added": [],
        "deleted": [],
        "manifest_missing": missing,
        "manifest_corrupt": corrupt,
    }
    for path, digest in on_disk.items():
        entry = recorded.get(path)
        if entry is None:
            status["added"].append(path)
        elif entry.get("sha256") != digest:
            status["modified"].append(path)
        else:
            status["ok"].append(path)
    for path in recorded:
        if path not in on_disk:
            status["deleted"].append(path)
    for key in ("ok", "modified", "added", "deleted"):
        status[key].sort()
    return status


def _load_or_empty(pack_root: Path) -> dict:
    try:
        return load_manifest(pack_root) or empty_manifest()
    except ManifestError:
        # Adopting/recording onto a corrupt baseline starts a fresh
        # one; sync_status already flagged the corruption to a human.
        return empty_manifest()


def adopt(pack_root: Path, path: str) -> dict:
    """Accept the file on disk as the new baseline for that path.

    A path the manifest already knew becomes hand-modified (later
    updates must warn before overwriting it, §7); a new path becomes
    hand-added. Step/requirement provenance is preserved.
    """
    pack_root = Path(pack_root)
    path = _check_durable(path)
    file = pack_root / path
    if not file.is_file():
        raise ManifestError(f"cannot adopt a missing file: {path}")
    manifest = _load_or_empty(pack_root)
    entry = dict(manifest["files"].get(path) or {})
    entry.update(
        sha256=sha256_file(file),
        source="hand-modified" if entry else "hand-added",
        updated_at=_now(),
    )
    manifest["files"][path] = entry
    save_manifest(pack_root, manifest)
    return entry


def accept_deletion(pack_root: Path, path: str) -> None:
    """Accept that a recorded file is gone: drop it from the baseline."""
    pack_root = Path(pack_root)
    path = _check_durable(path)
    manifest = _load_or_empty(pack_root)
    manifest["files"].pop(path, None)
    save_manifest(pack_root, manifest)


def delete_added(pack_root: Path, path: str) -> None:
    """Delete a hand-added file a person rejected at the checkpoint."""
    pack_root = Path(pack_root)
    path = _check_durable(path)
    file = pack_root / path
    if file.is_file():
        file.unlink()
    manifest = _load_or_empty(pack_root)
    if path in manifest["files"]:
        manifest["files"].pop(path)
        save_manifest(pack_root, manifest)


def revert(pack_root: Path, path: str) -> dict:
    """Restore a hand-modified file from its snapshot mirror at
    output/.snapshots/<durable path without the output/ prefix>.

    No snapshot, no revert: raising is honest, inventing content is
    not. Regenerating instead is the generator's job, via redo.
    """
    pack_root = Path(pack_root)
    path = _check_durable(path)
    snapshot = (
        pack_root / "output" / ".snapshots"
        / PurePosixPath(path).relative_to("output")
    )
    if not snapshot.is_file():
        raise ManifestError(
            f"no snapshot to revert {path} from (looked at {snapshot}); "
            "regenerate it or adopt the hand edit"
        )
    target = pack_root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(snapshot, target)
    manifest = _load_or_empty(pack_root)
    entry = dict(manifest["files"].get(path) or {})
    entry.update(
        sha256=sha256_file(target), source="generated", updated_at=_now()
    )
    manifest["files"][path] = entry
    save_manifest(pack_root, manifest)
    return entry


def record_generated(
    pack_root: Path,
    generated_files: list[str],
    plan: dict | None = None,
) -> dict:
    """Record freshly generated files as the baseline, with the step
    and requirement IDs the plan assigned to each output."""
    pack_root = Path(pack_root)
    tasks = {}
    for task in (plan or {}).get("steps", []):
        tasks.setdefault(task.get("output"), []).append(task)
    manifest = _load_or_empty(pack_root)
    for path in generated_files:
        path = _check_durable(path)
        file = pack_root / path
        if not file.is_file():
            raise ManifestError(
                f"generated file is not on disk: {path}"
            )
        matching = tasks.get(path, [])
        manifest["files"][path] = {
            "sha256": sha256_file(file),
            "source": "generated",
            "step": matching[0]["step"] if matching else None,
            "requirement_ids": sorted(
                {t["requirement_id"] for t in matching
                 if t.get("requirement_id")}
            ),
            "updated_at": _now(),
        }
    save_manifest(pack_root, manifest)
    return manifest


def record_decision(
    pack_root: Path, *, run_id: str, step: str, decision: str
) -> dict:
    """Checkpoint decisions live in the manifest, not the report (§7
    of the repo design): the report is what the agent did, this is
    what the person decided about it."""
    pack_root = Path(pack_root)
    manifest = _load_or_empty(pack_root)
    manifest["decisions"].append(
        {
            "run_id": run_id,
            "step": step,
            "decision": decision,
            "at": _now(),
        }
    )
    manifest["steps"][step] = decision
    save_manifest(pack_root, manifest)
    return manifest
