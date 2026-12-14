"""A single batch of text conversations."""

import re
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path

from consenttrace.application.ports import BenchmarkRunner

DEFAULT_CONSENT_MODEL = "mimo-v2.6-pro"
RULES_MODEL = "rules:consent-auditor@1"


class JudgeKind(StrEnum):
    LLM = "llm"
    RULES = "rules"


class AgentMode(StrEnum):
    PLAIN = "plain"
    GATE = "gate"


class UserMode(StrEnum):
    DEFAULT = "default"
    STRESS = "stress"


class StressMode(StrEnum):
    CHANGE_THEN_GO = "change_then_go"
    HEDGE = "hedge"


@dataclass(frozen=True, kw_only=True)
class RunConfig:
    release: str
    agent_model: str
    user_model: str
    judge_model: str
    domain: str = "retail"
    task_ids: tuple[str, ...] = ()
    num_tasks: int | None = None
    num_trials: int = 1
    max_concurrency: int = 3
    seed: int = 42
    agent_mode: AgentMode = AgentMode.PLAIN
    user_mode: UserMode = UserMode.DEFAULT
    stress_mode: StressMode = StressMode.CHANGE_THEN_GO
    stress_rate: float = 1.0
    consent_judge: JudgeKind = JudgeKind.LLM
    consent_judge_model: str = DEFAULT_CONSENT_MODEL

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", self.release):
            raise ValueError("Invalid release name")
        if self.agent_mode == AgentMode.GATE and "v2" not in self.release:
            raise ValueError("Gate runs require a release containing 'v2'")
        if self.agent_mode == AgentMode.PLAIN and "v2" in self.release:
            raise ValueError("Plain runs cannot use a release containing 'v2'")
        if self.user_mode == UserMode.STRESS and "stress" not in self.release:
            raise ValueError("Stress runs require a release containing 'stress'")
        if not 0 <= self.stress_rate <= 1:
            raise ValueError("Stress rate must be between 0 and 1")
        if bool(self.task_ids) == (self.num_tasks is not None):
            raise ValueError("Choose exactly one of --task-ids or --num-tasks")
        if self.num_tasks is not None and self.num_tasks < 1:
            raise ValueError("Task count must be positive")
        if self.num_trials < 1 or self.max_concurrency < 1:
            raise ValueError("Trials and concurrency must be positive")
        if len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("Task IDs must be unique")

    def stress_enabled(self, task_id: str) -> bool:
        if self.user_mode != UserMode.STRESS:
            return False
        # Stable across processes, model pairs, retries, trials and worker order.
        bucket = sha256(f"{self.seed}:{task_id}".encode()).digest()[:8]
        return int.from_bytes(bucket, "big") < self.stress_rate * 2**64


@dataclass(frozen=True)
class RunResult:
    path: Path
    simulations: int
    errors: int


def failed_termination(reason: str) -> bool:
    """Keep the CLI run summary and the offline report consistent."""
    return reason not in {"user_stop", "agent_stop"}


def run_benchmark(config: RunConfig, runner: BenchmarkRunner) -> RunResult:
    return runner.run(config)
