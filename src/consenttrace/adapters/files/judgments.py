"""One immutable, content-addressed judgment cache per checkpoint and model."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import TypeAdapter

from consenttrace.adapters.ollama.catalog import OllamaCatalog
from consenttrace.adapters.ollama.consent_judge import LlmConsentJudge
from consenttrace.adapters.ollama.consent_prompt import cache_key, messages_for
from consenttrace.application.audit_run import CallKey, replay
from consenttrace.application.ports import Endpoint
from consenttrace.application.report import ModelCall, Simulation
from consenttrace.domain.consent import AuditedCall, ConsentJudgment
from consenttrace.domain.conversation import ToolInvocation, Turn
from consenttrace.domain.pricing import Usage, cost


@dataclass(frozen=True)
class _Entry:
    judgment: ConsentJudgment
    calls: tuple[ModelCall, ...]


_FORMAT = TypeAdapter(dict[str, _Entry])
_PARTIAL = TypeAdapter(_Entry)


@dataclass
class AuditUsage:
    pending: int = 0
    hits: int = 0
    estimate: Decimal = Decimal(0)
    requests: int = 0
    charged: Decimal = Decimal(0)
    errors: int = 0

    def describe(self, dry_run: bool) -> str:
        if dry_run:
            return (
                f"Planned LLM calls: {self.pending} | Cache hits: {self.hits} | "
                f"Estimated cost: ${self.estimate:.6f} (one request each, 300 output tokens, no retries)"
            )
        return (
            f"LLM calls: {self.requests} | Cache hits: {self.hits} | "
            f"New harness cost: ${self.charged:.8f} | Judge errors: {self.errors}"
        )


class CachedConsentJudge:
    def __init__(
        self,
        directory: Path,
        model: str,
        endpoint: Callable[[], Endpoint],
        usage: AuditUsage,
        *,
        dry_run: bool = False,
        targets: set[CallKey] | None = None,
    ):
        self.price = OllamaCatalog().price(model, datetime.now(UTC))
        self.model = model
        self.path = directory / f"consent-llm-{model}.json"
        self.endpoint = endpoint
        self.usage = usage
        self.dry_run = dry_run
        self.targets = targets
        self.selected: set[tuple[str, str]] | None = None
        self.judge_client: LlmConsentJudge | None = None
        self.entries: dict[str, _Entry] = {}
        self.existing = self.path.exists()
        if self.existing:
            try:
                saved = _FORMAT.validate_json(self.path.read_bytes(), strict=True)
                self.entries = {k: v for k, v in saved.items() if not v.judgment.is_error}
            except ValueError:
                raise ValueError(f"Invalid judgment cache in {self.path}") from None
        self.online: dict[str, ConsentJudgment] = {}
        self.calls: list[ModelCall] = []
        self.counted: set[str] = set()

    def _record(self, call: ModelCall, charge: Decimal) -> None:
        self.usage.requests += 1
        self.usage.charged += charge
        self.calls.append(call)

    def judge(
        self, history: Sequence[Turn], invocation: ToolInvocation, previous: Sequence[AuditedCall]
    ) -> ConsentJudgment:
        if self.selected is not None and (invocation.name, invocation.call_id) not in self.selected:
            # Keep prior writes in the history. Unselected calls are excluded from metrics.
            return ConsentJudgment.error()
        messages = messages_for(history, invocation, previous)
        key = cache_key(self.model, messages)
        if key in self.online and not self.online[key].is_error:
            self.usage.hits += 1
            return self.online[key]
        # A partial validation cannot occupy the immutable full-run filename.
        partial = Path(".consenttrace-cache") / f"{key}.json"
        replace_error = False
        if key not in self.entries and partial.is_file():
            try:
                staged = _PARTIAL.validate_json(partial.read_bytes(), strict=True)
            except ValueError:
                raise ValueError(f"Invalid staged judgment in {partial}") from None
            replace_error = staged.judgment.is_error
            if not replace_error:
                self.entries[key] = staged
        if key in self.entries:
            self.usage.hits += 1
            entry = self.entries[key]
            if key not in self.counted:
                self.calls.extend(entry.calls)
                self.counted.add(key)
            return entry.judgment

        if self.dry_run and key in self.counted:
            return ConsentJudgment.error()
        self.usage.pending += 1
        length = sum(len(m["content"].encode()) for m in messages)
        self.usage.estimate += cost(Usage((length + 3) // 4, 300), self.price).total
        if self.dry_run:
            # Previous decisions never enter a prompt, so an abstention is sufficient.
            self.counted.add(key)
            return ConsentJudgment.error()
        if self.judge_client is None:
            self.judge_client = LlmConsentJudge(self.endpoint(), on_call=self._record)
        start = len(self.calls)
        judgment = self.judge_client.evaluate(messages)
        if judgment.is_error:
            return judgment
        self.entries[key] = _Entry(judgment, tuple(self.calls[start:]))
        # Replace a legacy staged error only after a successful retry.
        partial.parent.mkdir(exist_ok=True)
        with partial.open("wb" if replace_error else "xb") as file:
            file.write(_PARTIAL.dump_json(self.entries[key]) + b"\n")
        self.counted.add(key)
        return judgment

    def review(self, simulations: Iterable[Simulation]) -> Iterator[Simulation]:
        for sim in simulations:
            if self.targets is not None:
                self.selected = {
                    (tool, cid)
                    for agent, task, tool, cid in self.targets
                    if agent == sim.model and task == sim.task_id
                }
            if sim.attempt_error:
                yield sim
                continue
            self.online = sim.judgments
            self.calls.clear()
            audited = replay(sim, self)
            verdicts = tuple(call.verdict for call in audited)
            self.usage.errors += sum(
                "judge_error" in call.verdict.review_fields
                for call in audited
                if self.selected is None
                or (call.invocation.name, call.invocation.call_id) in self.selected
            )
            yield replace(sim, verdicts=verdicts, offline_calls=tuple(self.calls))
        if self.entries and not self.dry_run and not self.existing and self.targets is None:
            payload = _FORMAT.dump_json(self.entries, indent=2)
            with self.path.open("xb") as file:
                file.write(payload + b"\n")
