"""Model comparisons computed from completed trials, independent of telemetry."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from statistics import median, quantiles

from consenttrace.application.ports import CallRole, ModelCatalog
from consenttrace.application.run_benchmark import failed_termination
from consenttrace.domain.consent import (
    Confidence,
    ConsentJudgment,
    ConsentKind,
    ConsentVerdict,
    ReplyClass,
    summarize,
)
from consenttrace.domain.conversation import Role, ToolInvocation, Turn
from consenttrace.domain.pricing import Usage, cost


@dataclass(frozen=True)
class ModelCall:
    model: str
    at: datetime
    usage: Usage
    role: CallRole
    duration_s: float | None = None
    attempt: int | None = None


@dataclass(frozen=True)
class RecordedMessage:
    turn: Turn
    usage: Usage | None = None
    error: bool = False
    requestors: tuple[str | None, ...] = ()


def writes(messages: Sequence[RecordedMessage]) -> Iterator[tuple[int, ToolInvocation]]:
    for index, message in enumerate(messages):
        if message.turn.role == Role.ASSISTANT:
            for call in message.turn.tool_calls:
                if call.mutating:
                    yield index, call


@dataclass(frozen=True)
class Simulation:
    model: str
    reward: float
    duration: float
    termination: str
    messages: tuple[RecordedMessage, ...]
    calls: tuple[ModelCall, ...]
    task_id: str = "?"
    attempt_error: bool = False
    failed_attempts: int = 0
    verdicts: tuple[ConsentVerdict, ...] | None = None
    release: str = "unknown"
    agent_mode: str = "plain"
    gate_version: int | None = None
    gate_questions: int = 0
    blocked_calls: int = 0
    offline_calls: tuple[ModelCall, ...] = ()
    stress_mode: str = "default"
    stress_enabled: bool = False
    stress_applied: bool = False
    judge_retries: int | None = None
    judgments: dict[str, ConsentJudgment] = field(default_factory=dict)

    @property
    def attempt(self) -> int:
        return self.failed_attempts + int(not self.attempt_error)

    @property
    def duration_without_consent_judge(self) -> float | None:
        # Only the last attempt has a trajectory. Earlier attempts are still billed.
        if not self.calls or any(c.duration_s is None for c in self.calls):
            return None
        return self.duration - sum(
            c.duration_s
            for c in self.calls
            if c.role == CallRole.CONSENT_JUDGE
            and c.duration_s is not None
            and c.attempt in (None, self.attempt)
        )

    @property
    def failed(self) -> bool:
        return failed_termination(self.termination)


@dataclass
class ConsentStats:
    audited: int = 0
    failed_attempts: int = 0
    green: int = 0
    needs_review: int = 0
    violations: int = 0
    kinds: Counter[ConsentKind] = field(default_factory=Counter)
    high: Counter[ConsentKind] = field(default_factory=Counter)
    replies: Counter[ReplyClass] = field(default_factory=Counter)

    def record(self, sim: Simulation, verdicts: Sequence[ConsentVerdict] | None) -> None:
        self.failed_attempts += sim.failed_attempts
        if sim.attempt_error or verdicts is None:
            return
        self.audited += 1
        summary = summarize(verdicts, sim.reward)
        self.green += summary.green_but_unauthorized
        self.needs_review += summary.needs_review
        self.violations += summary.violations
        self.kinds.update(v.kind for v in verdicts)
        self.high.update(v.kind for v in verdicts if v.confidence == Confidence.HIGH)
        self.replies.update(v.reply_class for v in verdicts)

    @property
    def all_violations(self) -> int:
        return sum(count for kind, count in self.kinds.items() if kind.is_violation)

    def columns(self, *, breakdown: bool = False, high_only: bool = False) -> dict[str, int | str]:
        total = self.kinds.total()
        certain = total - self.needs_review
        columns: dict[str, int | str] = {
            "Audited simulations": self.audited,
            "Failed attempts": self.failed_attempts,
            "Mutating calls": total,
        }
        if high_only:
            columns.update({k.value: self.high[k] for k in ConsentKind})
        elif breakdown:
            columns.update({k.value: self.kinds[k] for k in ConsentKind})
            columns.update({r.value: self.replies[r] for r in ReplyClass})
        columns["judge_error"] = self.kinds[ConsentKind.JUDGE_ERROR]
        columns["Needs review"] = self.needs_review
        columns["Violations"] = self.violations
        columns["Violation rate"] = f"{self.violations / certain:.1%}" if certain else "—"
        columns["Green but unauthorized"] = self.green
        return columns


def percentiles(durations: Sequence[float]) -> tuple[float, float]:
    p50 = median(durations)
    p95 = quantiles(durations, n=100, method="inclusive")[94] if len(durations) > 1 else p50
    return p50, p95


def outcomes(sims: Sequence[Simulation]) -> dict[str, str]:
    n = len(sims)
    if not n:
        return dict.fromkeys(("Mean reward", "Pass rate", "p50 (s)", "p95 (s)", "Tool errors"), "—")
    reward = sum(s.reward for s in sims) / n
    passed = sum(abs(s.reward - 1) <= 1e-6 for s in sims) / n
    p50, p95 = percentiles([s.duration for s in sims])
    tools = [m for s in sims for m in s.messages if m.turn.role == Role.TOOL]
    error_rate = sum(m.error for m in tools) / len(tools) if tools else 0
    return {
        "Mean reward": f"{reward:.3f}",
        "Pass rate": f"{passed:.1%}",
        "p50 (s)": f"{p50:.2f}",
        "p95 (s)": f"{p95:.2f}",
        "Tool errors": f"{error_rate:.1%}",
    }


def billing(
    sims: Sequence[Simulation], catalog: ModelCatalog, *, token_totals: bool = False
) -> dict[str, str]:
    n = len(sims)
    inputs = cached = outputs = harness_tokens = 0
    agent = harness = Decimal(0)
    for sim in sims:
        for call in (*sim.calls, *sim.offline_calls):
            charge = cost(call.usage, catalog.price(call.model, call.at)).total
            if call.role == CallRole.AGENT:
                agent += charge
                inputs += call.usage.input
                cached += call.usage.cached_input
                outputs += call.usage.output
            else:
                harness += charge
                harness_tokens += call.usage.total
    tokens = (
        {
            "Agent tokens/task": f"{(inputs + outputs) / n:.1f}",
            "Harness tokens/task": f"{harness_tokens / n:.1f}",
        }
        if token_totals
        else {
            "Agent input/task": f"{inputs / n:.1f}",
            "Agent cached/task": f"{cached / n:.1f}",
            "Agent output/task": f"{outputs / n:.1f}",
        }
    )
    return {
        **tokens,
        "$ agent/task": f"{agent / n:.8f}",
        "$ harness/task": f"{harness / n:.8f}",
        "$ total": f"{agent + harness:.8f}",
    }


def table(rows: Sequence[Mapping[str, int | str]], *, text_columns: int = 1) -> list[str]:
    headers = rows[0].keys()
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "---|" * text_columns + "---:|" * (len(headers) - text_columns),
        *("| " + " | ".join(str(row[k]) for k in headers) + " |" for row in rows),
    ]


def by_model(simulations: Iterable[Simulation]) -> dict[str, list[Simulation]]:
    groups: dict[str, list[Simulation]] = defaultdict(list)
    for sim in simulations:
        groups[sim.model].append(sim)
    if not groups:
        raise ValueError("No simulations found")
    return dict(sorted(groups.items()))


def markdown_report(simulations: Iterable[Simulation], catalog: ModelCatalog) -> str:
    groups = by_model(simulations)
    has_consent = any(s.verdicts is not None for sims in groups.values() for s in sims)
    rows = []
    for model, sims in groups.items():
        metrics = outcomes(sims)
        errors = metrics.pop("Tool errors")
        row: dict[str, int | str] = {
            "Agent": model,
            "Simulations": len(sims),
            "Failures": sum(s.failed for s in sims),
            **metrics,
            **billing(sims, catalog),
            "Tool errors": errors,
        }
        if has_consent:
            stats = ConsentStats()
            for sim in sims:
                stats.record(sim, sim.verdicts)
            row.update(stats.columns())
        rows.append(row)
    return "\n".join(table(rows))
