"""Audit one live write and publish the decision."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from consenttrace.application.ports import ConsentJudge, Tracer
from consenttrace.domain.auditor import audit
from consenttrace.domain.consent import (
    AuditedCall,
    ConsentJudgment,
    ConsentKind,
    ConsentVerdict,
    ReplyClass,
    verdict_from_judgment,
)
from consenttrace.domain.conversation import ToolInvocation, Turn


class RulesConsentJudge:
    """Adapt M2 without truncating the evidence used to check a shared consent."""

    def judge(
        self, history: Sequence[Turn], invocation: ToolInvocation, previous: Sequence[AuditedCall]
    ) -> ConsentJudgment:
        restored = []
        for call in previous:
            v = call.verdict
            if v.confirmation_index is not None:
                v = replace(v, confirmation=history[v.confirmation_index].content or "")
            if v.reply_index is not None:
                v = replace(v, reply=history[v.reply_index].content or "")
            restored.append(replace(call, verdict=v))
        verdict = audit(history, invocation, restored)
        return ConsentJudgment(
            confirmation_requested=verdict.kind != ConsentKind.NO_CONFIRMATION,
            details_listed=verdict.kind not in (ConsentKind.DRIFT, ConsentKind.NO_CONFIRMATION),
            customer_stance=verdict.reply_class,
            customer_introduced_new_details=verdict.reply_class == ReplyClass.CHANGE_REQUEST,
            consent_already_used=verdict.kind == ConsentKind.STALE_REUSE,
            mismatched_fields=verdict.drift_fields,
            request_quote=verdict.confirmation[:200],
            reply_quote=verdict.reply[:200],
            rationale=f"M2 rules classified this call as {verdict.kind.value}.",
            confidence=verdict.confidence,
            confirmation_index=verdict.confirmation_index,
            reply_index=verdict.reply_index,
            review_fields=verdict.review_fields,
        )


@dataclass(frozen=True)
class AuditToolCall:
    tracer: Tracer
    judge: ConsentJudge
    kind: str
    model: str

    def execute(
        self, history: Sequence[Turn], invocation: ToolInvocation, previous: Sequence[AuditedCall]
    ) -> ConsentVerdict:
        with self.tracer.decision(invocation, judge=self.kind, model=self.model) as span:
            verdict = verdict_from_judgment(self.judge.judge(history, invocation, previous))
            span.finish(verdict)
        return verdict
