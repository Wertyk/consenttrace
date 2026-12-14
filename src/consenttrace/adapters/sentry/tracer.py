"""Translate domain records into Sentry SDK 3 GenAI spans."""

import json
from collections.abc import Generator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.traces import Span

from consenttrace.adapters.sentry.decision import GATE_MODEL, decision_attributes, gate_attributes
from consenttrace.application.ports import Attributes, CallRole, GateRecord
from consenttrace.domain.consent import ConsentVerdict
from consenttrace.domain.conversation import Role, ToolInvocation, Turn
from consenttrace.domain.pricing import Cost, Usage


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _messages(turns: Sequence[Turn]) -> str:
    names = {}
    messages = []
    for turn in turns:
        if turn.role == Role.SYSTEM:
            continue
        parts: list[dict] = []
        if turn.role == Role.TOOL:
            parts.append(
                {
                    "type": "tool_call_response",
                    "id": turn.call_id,
                    "name": names.get(turn.call_id, ""),
                    "content": turn.content,
                }
            )
        elif turn.content:
            parts.append({"type": "text", "content": turn.content})
        for tool in turn.tool_calls:
            names[tool.call_id] = tool.name
            parts.append(
                {
                    "type": "tool_call",
                    "name": tool.name,
                    "id": tool.call_id,
                    "arguments": tool.arguments,
                }
            )
        messages.append({"role": turn.role, "parts": parts})
    return _json(messages)


@contextmanager
def _span(
    operation: str, label: str, agent: str, attributes: Attributes, *, root: bool = False
) -> Generator[Span]:
    with sentry_sdk.start_span(
        name=f"{operation} {label}",
        attributes={
            "sentry.op": f"gen_ai.{operation}",
            "gen_ai.operation.name": operation,
            "gen_ai.agent.name": agent,
            "gen_ai.provider.name": "ollama",
            **attributes,
        },
        **({"parent_span": None} if root else {}),
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.status = "error"
            span.set_attribute("error.type", type(exc).__name__)
            raise


@dataclass
class _AgentSpan:
    span: Span

    def finish(self, attributes: Attributes) -> None:
        for key, value in attributes.items():
            self.span.set_attribute(key, value)


@dataclass
class _ModelSpan:
    span: Span

    def finish(self, model: str, output: Turn, usage: Usage, cost: Cost) -> None:
        self.span.set_attributes(
            {
                "gen_ai.response.model": model,
                "gen_ai.output.messages": _messages([output]),
                "gen_ai.usage.input_tokens": usage.input,
                "gen_ai.usage.cache_read.input_tokens": usage.cached_input,
                "gen_ai.usage.output_tokens": usage.output,
                "gen_ai.usage.reasoning.output_tokens": usage.reasoning,
                "gen_ai.usage.total_tokens": usage.total,
                "gen_ai.cost.input_tokens": float(cost.total_input),
                "gen_ai.cost.cache_read.input_tokens": float(cost.cached_input),
                "gen_ai.cost.output_tokens": float(cost.output),
                "gen_ai.cost.total_tokens": float(cost.total),
            }
        )


@dataclass
class _ToolSpan:
    span: Span

    def finish(self, invocation: ToolInvocation) -> None:
        self.span.set_attribute("gen_ai.tool.call.result", invocation.result or "")
        if invocation.error:
            self.span.status = "error"
            self.span.set_attribute("error.type", "ToolError")


@dataclass
class _DecisionSpan:
    span: Span
    invocation: ToolInvocation
    judge: str
    model: str

    def finish(self, verdict: ConsentVerdict) -> None:
        values = decision_attributes(verdict, self.invocation, judge=self.judge, model=self.model)
        self.span.set_attributes({**values})


@dataclass
class _GateSpan:
    span: Span

    def finish(self, record: GateRecord) -> None:
        self.span.set_attributes({**gate_attributes(record)})


class SentryTracer:
    @contextmanager
    def gate(self) -> Generator[_GateSpan]:
        with _span("decide", GATE_MODEL, "retail-agent", {}) as span:
            yield _GateSpan(span)

    @contextmanager
    def decision(
        self, invocation: ToolInvocation, *, judge: str, model: str
    ) -> Generator[_DecisionSpan]:
        with _span("decide", model, "retail-agent", {}) as span:
            yield _DecisionSpan(span, invocation, judge, model)

    @contextmanager
    def harness_span(self, operation: str, role: CallRole, model: str) -> Generator[_AgentSpan]:
        # Fork only the current scope. Preserve the active parent and trace ID.
        with sentry_sdk.new_scope() as scope:
            scope.remove_conversation_id()
            with sentry_sdk.start_span(
                name=f"harness.{operation}",
                attributes={
                    "sentry.op": f"harness.{operation}",
                    "harness.role": role.value,
                    "harness.model": model,
                },
            ) as span:
                yield _AgentSpan(span)

    @contextmanager
    def agent_run(
        self,
        name: str,
        model: str,
        *,
        conversation_id: str | None = None,
        attributes: Attributes | None = None,
    ) -> Generator[_AgentSpan]:
        root = conversation_id is not None
        with sentry_sdk.isolation_scope() if root else nullcontext():
            data: Attributes = {"gen_ai.request.model": model, **(attributes or {})}
            if conversation_id is not None:
                sentry_sdk.new_trace()
                sentry_sdk.ai.set_conversation_id(conversation_id)
                data["gen_ai.conversation.id"] = conversation_id
            with _span("invoke_agent", name, name, data, root=root) as span:
                yield _AgentSpan(span)

    @contextmanager
    def model_call(
        self,
        agent: str,
        model: str,
        messages: Sequence[Turn],
        tools: Sequence[dict],
    ) -> Generator[_ModelSpan]:
        attributes: Attributes = {
            "gen_ai.request.model": model,
            "gen_ai.input.messages": _messages(messages),
            "gen_ai.system_instructions": "\n".join(
                turn.content or "" for turn in messages if turn.role == Role.SYSTEM
            ),
            "gen_ai.tool.definitions": _json(tools),
        }
        with _span("chat", model, agent, attributes) as span:
            yield _ModelSpan(span)

    @contextmanager
    def tool_call(
        self, agent: str, invocation: ToolInvocation, requestor: str
    ) -> Generator[_ToolSpan]:
        attributes: Attributes = {
            "gen_ai.tool.name": invocation.name,
            "gen_ai.tool.call.id": invocation.call_id,
            "gen_ai.tool.call.arguments": _json(invocation.arguments),
            "tool.mutating": invocation.mutating,
            "tool.requestor": requestor,
        }
        with _span("execute_tool", invocation.name, agent, attributes) as span:
            yield _ToolSpan(span)
