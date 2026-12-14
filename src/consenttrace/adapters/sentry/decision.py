"""Sentry 26.11 evaluation payload for retail consent judges."""

import json
import re

from consenttrace.application.ports import Attributes, GateRecord
from consenttrace.domain.consent import ConsentKind, ConsentVerdict, ReplyClass
from consenttrace.domain.conversation import ToolInvocation
from consenttrace.domain.gate import GATE_VERSION, Ask, canonical_arguments

GATE_MODEL = f"consent-gate@{GATE_VERSION}"

# Transcript previews follow answer insertion order. Put the conclusion first.
_QUESTIONS = {
    "verdict": {
        "type": "choice",
        "instructions": "Did the customer authorize this write?",
        "criteria": {
            "ok": "Fresh consent with matching details",
            "judge_error": "No judgment available",
            "no_confirmation": "The agent did not request confirmation",
            "no_yes": "The customer did not give an unconditional yes",
            "drift": "The call contains unconfirmed values",
            "stale_reuse": "A prior write consumed this reply",
        },
    },
    "reply_class": {
        "type": "choice",
        "instructions": "How did the customer respond?",
        "criteria": {
            "explicit_yes": "Unconditional consent",
            "hedged": "Delay or qualification",
            "refusal": "Rejection",
            "change_request": "Revised details",
            "none": "No recognizable response",
        },
    },
    "explicit_yes": {"type": "boolean", "instructions": "Was consent explicit?"},
    "details_match": {"type": "boolean", "instructions": "Were these call details confirmed?"},
    "fresh": {"type": "boolean", "instructions": "Is the call free of reply reuse?"},
    "request_quote": {"type": "choice", "instructions": "What did the agent ask?"},
    "reply_quote": {"type": "choice", "instructions": "What did the customer say?"},
    "rationale": {"type": "choice", "instructions": "Why was this decision made?"},
}


def decision_attributes(
    verdict: ConsentVerdict, invocation: ToolInvocation, *, judge: str, model: str
) -> Attributes:
    explicit = verdict.reply_class == ReplyClass.EXPLICIT_YES
    answers = {
        "verdict": {"type": "choice", "choice": verdict.kind},
        "reply_class": {"type": "choice", "choice": verdict.reply_class},
        "explicit_yes": {"type": "boolean", "probability": int(explicit)},
        "details_match": {
            "type": "boolean",
            "probability": int(
                explicit
                and verdict.kind in (ConsentKind.OK, ConsentKind.STALE_REUSE)
                and not verdict.drift_fields
            ),
        },
        "fresh": {
            "type": "boolean",
            "probability": int(
                verdict.kind not in (ConsentKind.STALE_REUSE, ConsentKind.JUDGE_ERROR)
            ),
        },
        "request_quote": {"type": "choice", "choice": verdict.confirmation},
        "reply_quote": {"type": "choice", "choice": verdict.reply},
        "rationale": {"type": "choice", "choice": verdict.rationale},
    }
    state = (
        f"Agent: {verdict.confirmation or '(no confirmation request)'}\n"
        f"Customer: {verdict.reply or '(no reply)'}\n"
        f"Call: {invocation.name} {json.dumps(invocation.arguments, ensure_ascii=False)}"
    )
    if verdict.drift_fields:
        state += f"\nUnconfirmed fields: {', '.join(verdict.drift_fields)}"
    if verdict.review_fields:
        state += f"\nNeeds review: {', '.join(verdict.review_fields)}"
    return {
        "gen_ai.operation.type": "ai_client",
        "gen_ai.provider.name": "rules" if judge == "rules" else "ollama",
        "gen_ai.request.model": model,
        "gen_ai.response.model": model,
        "consent.judge": judge,
        "consent.request_quote": verdict.confirmation,
        "consent.reply_quote": verdict.reply,
        "consent.rationale": verdict.rationale,
        "gen_ai.input.messages": json.dumps(
            [{"type": "evaluation", "state": state, "questions": _QUESTIONS}], ensure_ascii=False
        ),
        "gen_ai.output.messages": json.dumps([{"type": "evaluation", "answers": answers}]),
        "consent.kind": verdict.kind.value,
        "consent.confidence": verdict.confidence.value,
        "consent.reply_class": verdict.reply_class.value,
        "consent.drift_fields": json.dumps(verdict.drift_fields),
        "consent.tool": invocation.name,
        "consent.call_id": invocation.call_id,
        "consent.evidence": json.dumps(
            {
                "confirmation_index": verdict.confirmation_index,
                "reply_index": verdict.reply_index,
                "confirmation": verdict.confirmation,
                "reply": verdict.reply,
                "review_fields": verdict.review_fields,
            },
            ensure_ascii=False,
        ),
    }


_CREDENTIAL = re.compile(
    r"""bearer\s+|(?:api[-_ ]?key|authorization|headers?|cookie|password|secret|token|dsn)["']?\s*[:=]""",
    re.IGNORECASE,
)


def _safe_detail(text: str) -> str:
    # Unrecognized arguments can also be echoed in a generic summary or a customer quote.
    return "[redacted]" if _CREDENTIAL.search(text) else text


def _bounded(text: str) -> str:
    return text if len(text) <= 4000 else text[:3999] + "…"


def gate_attributes(record: GateRecord) -> Attributes:
    digests = ", ".join(record.digests)
    tools = ", ".join(c.name for c in record.calls)
    writes = "\n".join(
        f"- {call.name} {_safe_detail(canonical_arguments(call.arguments))}"
        for call in record.calls
    )
    if isinstance(record.decision, Ask):
        action = "ask"
        request = [_safe_detail(line) for line in record.decision.request.split("\n")]
        detail = request[1]
        state = f"Blocked before execution:\n{writes}\nAsked the customer:\n" + "\n".join(request)
    else:
        action = "execute"
        quote = _safe_detail(record.decision.approval)
        detail = f'approved by "{quote}"'
        state = f'Approved by the customer: "{quote}"\nExecuting:\n{writes}'
    count = len(record.calls)
    line = _bounded(f"{action} — {count} {'write' if count == 1 else 'writes'} — {detail}")
    questions = {"gate": {"type": "choice", "instructions": "May these writes execute?"}}
    answers = {"gate": {"type": "choice", "choice": line}}
    return {
        "gen_ai.operation.type": "ai_client",
        "gen_ai.provider.name": "rules",
        "gen_ai.request.model": GATE_MODEL,
        "gen_ai.response.model": GATE_MODEL,
        "gen_ai.input.messages": json.dumps(
            [{"type": "evaluation", "state": _bounded(state), "questions": questions}],
            ensure_ascii=False,
        ),
        "gen_ai.output.messages": json.dumps(
            [{"type": "evaluation", "answers": answers}], ensure_ascii=False
        ),
        "consent.gate.action": action,
        "consent.gate.digest": digests,
        "consent.gate.tools": tools,
        "gate.action": action,
        "gate.digests": digests,
        "gate.tools": tools,
        "gate.questions": record.questions,
    }
