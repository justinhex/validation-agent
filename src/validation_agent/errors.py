"""Typed errors (design doc §6.1).

Nodes raise these, never bare Exception, so the driver can tell a
permanent failure (bad plan, missing skill — retrying wastes tokens)
from a transient one (LLM timeout — RetryPolicy handles it).
"""


class ValidationAgentError(Exception):
    """Base class for every error this package raises on purpose."""


class PlanValidationError(ValidationAgentError):
    """The planner's plan does not match the §3.4 shape."""


class SkillNotFoundError(ValidationAgentError):
    """A plan task names a skill that is not under skills/."""


class ReviewParseError(ValidationAgentError):
    """The reviewer's output is not the §3.1 review shape.

    Never repaired with defaults: a guessed verdict could fake-pass
    a bad test file, which is the failure the reviewer exists to
    prevent (§2.4).
    """


class HumanDecisionError(ValidationAgentError):
    """The resume value at a human checkpoint is not the §1.5 shape.

    Never repaired with a default: guessing "approve" would wave a
    step through that no human actually approved.
    """


class ManifestError(ValidationAgentError):
    """The output manifest is corrupt, or a manifest operation was
    asked to do something it cannot honestly do (adopt a missing
    file, revert without a snapshot, record a non-durable path).
    Never repaired with a guessed baseline: a wrong baseline is how
    hand edits get silently overwritten."""


class TriageParseError(ValidationAgentError):
    """The triage agent's output is not the verdict shape
    (verdict test_bug|dut_bug|environment, target, feedback).

    Never repaired with a default verdict: guessing "test_bug"
    would send the generator to rewrite a test that may have
    caught a real DUT bug, and guessing "dut_bug" would stop the
    run on a broken test. Either guess can fake-pass the product.
    """
