"""Interpose on the assistant turn before tau2 dispatches any calls."""

import json
from collections.abc import Sequence

from pydantic import Field
from tau2.agent.base_agent import ValidAgentInputMessage
from tau2.agent.llm_agent import LLMAgent, LLMAgentState
from tau2.data_model.message import AssistantMessage, Message, UserMessage
from tau2.environment.environment import Environment
from tau2.environment.toolkit import ToolType
from tau2.registry import registry

from consenttrace.adapters.tau2.hooks import current_orchestrator
from consenttrace.application.gate_tool_calls import GateToolCalls
from consenttrace.domain.gate import (
    Ask,
    GateFacts,
    GateState,
    ProposedCall,
    canonical_arguments,
    on_customer_reply,
)

_NAME = "consenttrace_gate_agent"
_NOTE = (
    "When you call a tool that changes the database, the system shows the customer the exact "
    "details and asks for an explicit yes; call the tool once the customer's intent is clear"
)


def _environment() -> Environment:
    orchestrator = current_orchestrator.get()
    if orchestrator is None:
        raise RuntimeError("The consent gate requires a live orchestrator")
    return orchestrator.environment


class LiveFactsProvider:
    def facts_for(self, calls: Sequence[ProposedCall]) -> GateFacts:
        env = _environment()
        facts = GateFacts()
        seen = set()

        def read(kind: str, key: str) -> dict:
            if not key or (kind, key) in seen:
                return {}
            seen.add((kind, key))
            try:
                # The retail toolkit returns typed records. Snapshot them before dispatch.
                record = env.use_tool(f"get_{kind}_details", **{f"{kind}_id": key})
            except ValueError:
                return {}
            data = record.model_dump()
            facts.add(data)
            return data

        needs_variants = any(c.arguments.get("new_item_ids") for c in calls)
        for call in calls:
            args = json.loads(canonical_arguments(call.arguments))
            if call.name == "modify_user_address":
                read("user", str(args.get("user_id", "")))
                continue
            order = read("order", str(args.get("order_id", "")))
            if order:
                read("user", order["user_id"])
                if needs_variants:
                    for item in order["items"]:
                        read("product", item["product_id"])
        return facts


class GateAgentState(LLMAgentState):
    gate: GateState = Field(default_factory=GateState)


class ConsentGateAgent(LLMAgent[GateAgentState]):
    # Bound to this simulation's tracer and counters by hooks.run_simulation.
    gate_calls: GateToolCalls

    @property
    def system_prompt(self) -> str:
        return f"{super().system_prompt}\n\n{_NOTE}"

    def get_init_state(self, message_history: list[Message] | None = None) -> GateAgentState:
        base = super().get_init_state(message_history)
        return GateAgentState(system_messages=base.system_messages, messages=base.messages)

    def generate_next_message(
        self, message: ValidAgentInputMessage, state: GateAgentState
    ) -> tuple[AssistantMessage, GateAgentState]:
        if isinstance(message, UserMessage):
            on_customer_reply(state.gate, message.content or "")
        else:
            # A tool result means the immediately following assistant turn has passed.
            state.gate.retry_batch = frozenset()
        reply, state = super().generate_next_message(message, state)
        if not reply.tool_calls:
            return reply, state
        toolkit = _environment().tools
        writes = [
            ProposedCall(call.id, call.name, call.arguments)
            for call in reply.tool_calls
            if toolkit is None
            or not toolkit.has_tool(call.name)
            or toolkit.tool_type(call.name) == ToolType.WRITE
        ]
        if writes:
            decision = self.gate_calls.execute(state.gate, writes)
            if isinstance(decision, Ask):
                # Remove the whole batch, including reads with no corresponding tool results.
                # Preserve native tau2 billing without retaining the raw provider payload.
                reply = AssistantMessage.text(
                    decision.request,
                    cost=reply.cost,
                    usage=reply.usage,
                    generation_time_seconds=reply.generation_time_seconds,
                )
                state.messages[-1] = reply
        return reply, state


def consenttrace_gate_agent(tools, domain_policy, **kwargs):
    return ConsentGateAgent(
        tools=tools,
        domain_policy=domain_policy,
        llm=kwargs["llm"],
        llm_args=kwargs.get("llm_args"),
        additional_stop_tool_names=kwargs.get("additional_stop_tool_names", frozenset()),
    )


def register() -> str:
    if _NAME not in registry.get_agents():
        registry.register_agent_factory(consenttrace_gate_agent, _NAME)
    return _NAME
