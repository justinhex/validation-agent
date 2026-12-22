"""Skill loading (design doc §5.1): a skill is Markdown, loading it
is a pure function. Nodes never read skill files themselves."""

from pathlib import Path

from validation_agent.errors import SkillNotFoundError


def load_skill_text(skill_name: str, skills_dir: Path) -> str:
    """Read skills/<skill_name>/SKILL.md in full.

    Plan tasks name skills with hyphens (``generate-bench``, §3.4)
    while the folders on disk use underscores (``generate_bench/``),
    so hyphens are normalized before the lookup. A missing skill is
    a permanent error: fail fast, never guess a substitute.
    """
    folder = skill_name.replace("-", "_")
    if not folder or "/" in folder or "\\" in folder or folder in (".", ".."):
        raise SkillNotFoundError(f"invalid skill name: {skill_name!r}")
    path = skills_dir / folder / "SKILL.md"
    if not path.is_file():
        raise SkillNotFoundError(
            f"skill not found: {skill_name} (looked in {path})"
        )
    return path.read_text(encoding="utf-8")
