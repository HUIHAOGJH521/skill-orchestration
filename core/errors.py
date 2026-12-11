"""Errors raised by the orchestration kernel."""

from __future__ import annotations


class SkillOrchestrationError(Exception):
    """Base error for index, plan, fusion, and execution."""


class SkillParseError(SkillOrchestrationError):
    def __init__(self, path: str, errors: list[str]):
        self.path = path
        self.errors = errors
        super().__init__(f"{path}: " + "; ".join(errors))


class DoctorError(SkillOrchestrationError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


class RetrievalRejected(SkillOrchestrationError):
    """The routed set exceeds a hard cap or is otherwise unusable."""


class FusionRejected(SkillOrchestrationError):
    def __init__(self, failures: list[str]):
        self.failures = failures
        super().__init__("fusion rejected: " + "; ".join(failures))


class PlanRejected(SkillOrchestrationError):
    """The action graph is cyclic, conflicted, or has bad bindings."""


class ExecutionRejected(SkillOrchestrationError):
    """A node refused to run, or the run could not start."""
