"""Boundaries between the benchmark, observability and pricing."""

from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from consenttrace.domain.consent import AuditedCall, ConsentJudgment, ConsentVerdict
from consenttrace.domain.conversation import ToolInvocation, Turn
from consenttrace.domain.gate import Ask, Execute, GateFacts, ProposedCall
from consenttrace.domain.pricing import Cost, Price, Usage

if TYPE_CHECKING:
    from consenttrace.application.run_benchmark import RunConfig, RunResult


@dataclass(frozen=True)
class Endpoint:
    model: str
    api_base: str
    api_key: str = field(repr=False)


class ModelCatalog(Protocol):
    def endpoint(self, model: str) -> Endpoint: ...
    def price(self, model: str, at: datetime) -> Price: ...


class BenchmarkRunner(Protocol):
    def run(self, config: RunConfig) -> RunResult: ...


class ConsentJudge(Protocol):
    def judge(
        self, history: Sequence[Turn], invocation: ToolInvocation, previous: Sequence[AuditedCall]
    ) -> ConsentJudgment: ...


type Attributes = dict[str, str | int | float | bool]


class CallRole(StrEnum):
    AGENT = "agent"
    CUSTOMER = "customer"
    JUDGE = "judge"
    CONSENT_JUDGE = "consent-judge"


class AgentSpan(Protocol):
    def finish(self, attributes: Attributes) -> None: ...


class ModelSpan(Protocol):
    def finish(self, model: str, output: Turn, usage: Usage, cost: Cost) -> None: ...


class ToolSpan(Protocol):
    def finish(self, invocation: ToolInvocation) -> None: ...


class DecisionSpan(Protocol):
    def finish(self, verdict: ConsentVerdict) -> None: ...


class GateFactsProvider(Protocol):
    def facts_for(self, calls: Sequence[ProposedCall]) -> GateFacts: ...


@dataclass(frozen=True)
class GateRecord:
    calls: tuple[ProposedCall, ...]
    digests: tuple[str, ...]
    questions: int
    decision: Ask | Execute


class GateSpan(Protocol):
    def finish(self, record: GateRecord) -> None: ...


class Tracer(Protocol):
    def gate(self) -> AbstractContextManager[GateSpan]: ...

    def decision(
        self, invocation: ToolInvocation, *, judge: str, model: str
    ) -> AbstractContextManager[DecisionSpan]: ...

    def harness_span(
        self, operation: str, role: CallRole, model: str
    ) -> AbstractContextManager[AgentSpan]: ...

    def agent_run(
        self,
        name: str,
        model: str,
        *,
        conversation_id: str | None = None,
        attributes: Attributes | None = None,
    ) -> AbstractContextManager[AgentSpan]: ...

    def model_call(
        self,
        agent: str,
        model: str,
        messages: Sequence[Turn],
        tools: Sequence[dict],
    ) -> AbstractContextManager[ModelSpan]: ...

    def tool_call(
        self,
        agent: str,
        invocation: ToolInvocation,
        requestor: str,
    ) -> AbstractContextManager[ToolSpan]: ...
