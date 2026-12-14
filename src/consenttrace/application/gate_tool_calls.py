"""One decision per proposed write batch, before any tool is dispatched."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from consenttrace.application.ports import GateFactsProvider, GateRecord, Tracer
from consenttrace.domain.gate import Ask, Execute, GateState, ProposedCall, decide, digest


@dataclass
class GateStats:
    questions: int = 0
    executions: int = 0
    blocked_calls: int = 0
    digests: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GateToolCalls:
    tracer: Tracer
    provider: GateFactsProvider
    stats: GateStats = field(default_factory=GateStats)

    def execute(self, state: GateState, calls: Sequence[ProposedCall]) -> Ask | Execute:
        with self.tracer.gate() as span:
            result = decide(state, calls, self.provider.facts_for(calls))
            digests = tuple(map(digest, calls))
            self.stats.digests.extend(digests)
            if isinstance(result, Ask):
                self.stats.questions += 1
                self.stats.blocked_calls += len(calls)
            else:
                self.stats.executions += len(calls)
            span.finish(GateRecord(tuple(calls), digests, self.stats.questions, result))
            return result
