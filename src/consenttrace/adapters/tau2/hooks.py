"""Reversible instrumentation for the pinned tau2 text runner."""

import json
import re
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from time import perf_counter, sleep
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from uuid import uuid4

from consenttrace.adapters.tau2.usage import read_usage
from consenttrace.application.audit_tool_call import AuditToolCall, RulesConsentJudge
from consenttrace.application.gate_tool_calls import GateStats, GateToolCalls
from consenttrace.application.ports import CallRole, ConsentJudge, ModelCatalog, Tracer
from consenttrace.application.report import ModelCall
from consenttrace.application.run_benchmark import RULES_MODEL, AgentMode, JudgeKind, RunConfig
from consenttrace.domain.consent import AuditedCall, ConsentJudgment, summarize
from consenttrace.domain.conversation import Role, ToolInvocation, Turn
from consenttrace.domain.gate import GATE_VERSION
from consenttrace.domain.pricing import cost

if TYPE_CHECKING:
    from tau2.orchestrator.orchestrator import Orchestrator

    from consenttrace.adapters.tau2.stress_user import Stress


@dataclass
class _Attempt:
    stress: Stress
    number: int = 1
    cost: Decimal = Decimal(0)
    calls: int = 0
    replays: int = 0
    judge_retries: int = 0
    audited: list[AuditedCall] = field(default_factory=list)
    gate: GateStats = field(default_factory=GateStats)
    judgments: dict[str, dict] = field(default_factory=dict)

    def records(self) -> list[dict]:
        return [
            {
                "turn_index": call.turn_index,
                "tool": call.invocation.name,
                "call_id": call.invocation.call_id,
                **asdict(call.verdict),
            }
            for call in self.audited
        ]


current_orchestrator: ContextVar[Orchestrator | None] = ContextVar("orchestrator", default=None)
_role = ContextVar("role", default=CallRole.AGENT)
_attempt: ContextVar[_Attempt | None] = ContextVar("attempt", default=None)
_trial = ContextVar("trial", default=0)
_calls: ContextVar[list[dict] | None] = ContextVar("calls", default=None)
_installed: ExitStack | None = None


def _turn(message: Any) -> Turn:
    return Turn(
        role=Role(message.role),
        content=message.content,
        tool_calls=tuple(
            ToolInvocation(call.name, call.arguments, call_id=call.id)
            for call in getattr(message, "tool_calls", None) or ()
        ),
        call_id=getattr(message, "id", ""),
    )


def record_consent_call(call: ModelCall, charge: Decimal) -> None:
    # The frozen consent judge records UTC start time immediately before completion.
    duration = (datetime.now(UTC) - call.at).total_seconds()
    if (attempt := _attempt.get()) is not None:
        attempt.calls += 1
        attempt.cost += charge
    if (calls := _calls.get()) is not None:
        calls.append(
            {
                **asdict(call),
                "role": call.role.value,
                "at": call.at.isoformat(),
                "duration_s": max(0.0, duration),
                "attempt": attempt.number if attempt else 1,
            }
        )


def record_judgment(key: str, judgment: ConsentJudgment) -> None:
    if (attempt := _attempt.get()) is not None:
        attempt.judgments[key] = asdict(judgment)


def _failure_reason(exc: Exception, key: str) -> str:
    # Provider payloads may contain many headers. Discard the whole message in that case.
    message = str(exc)
    if (key and key in message) or re.search(
        r"headers?|authorization|bearer|api[-_ ]?key|cookie|password|secret|token\b",
        message,
        re.I,
    ):
        message = "[redacted]"
    return f"{type(exc).__name__}: {message}"[:300]


def install(
    tracer: Tracer, catalog: ModelCatalog, config: RunConfig, judge: ConsentJudge | None = None
) -> None:
    global _installed
    if _installed is not None:
        return

    from tau2 import Environment, Orchestrator, UserSimulator, runner
    from tau2.agent import llm_agent
    from tau2.evaluator import evaluator_communicate, evaluator_nl_assertions
    from tau2.orchestrator.orchestrator import Role as OrchestratorRole
    from tau2.runner import batch, simulation
    from tau2.user import user_simulator
    from tau2.utils import llm_utils

    from consenttrace.adapters.tau2.gate_agent import ConsentGateAgent, LiveFactsProvider
    from consenttrace.adapters.tau2.stress_user import Stress, StressUserSimulator

    original_retry = batch.run_with_retry
    original_run = simulation.run_simulation
    original_step = Orchestrator.step
    original_user = UserSimulator.generate_next_message
    original_evaluate = simulation.evaluate_simulation
    original_generate = llm_utils.generate
    original_completion = llm_utils.completion
    original_tool = Environment.get_response

    if config.consent_judge == JudgeKind.RULES:
        judge = RulesConsentJudge()
    if judge is None:
        raise ValueError("Missing consent judge")
    model = RULES_MODEL if config.consent_judge == JudgeKind.RULES else config.consent_judge_model
    auditor = AuditToolCall(tracer, judge, config.consent_judge.value, model)

    def gate_info(stats: GateStats) -> dict:
        info = asdict(stats)
        if config.agent_mode == AgentMode.GATE:
            info["version"] = GATE_VERSION
        return info

    def run_with_retry(run_fn, **kwargs):
        # tau2 assigns simulation.trial only after run_simulation has returned.
        # Keep billable calls from all attempts, including failed judge attempts.
        calls: list[dict] = []
        failures: list[dict] = []
        stress = Stress.for_task(config, kwargs["task"].id)
        judge_retries = 0

        def run_once():
            nonlocal judge_retries
            stress.applied = False
            attempt = _Attempt(stress, number=len(failures) + 1)
            with _attempt.set(attempt):
                try:
                    return run_fn()
                except Exception as exc:
                    reason = _failure_reason(exc, catalog.endpoint(config.agent_model).api_key)
                    failures.append(
                        {
                            "attempt": attempt.number,
                            "reason": reason,
                            "gate": gate_info(attempt.gate),
                            "verdicts": attempt.records(),
                            **stress.attributes(),
                        }
                    )
                    if reason.endswith("[redacted]"):
                        raise RuntimeError(reason) from None
                    raise
                finally:
                    judge_retries += attempt.judge_retries

        with _trial.set(kwargs["trial"]), _calls.set(calls):
            result = original_retry(run_once, **kwargs)
            # Exhaustion returns a new placeholder with no live trajectory.
            result.info = {
                "consenttrace_status": "error",
                "consenttrace_attempt": len(failures),
                "consenttrace_verdicts": [],
                "consenttrace_gate": gate_info(GateStats()),
                **(result.info or {}),
                "consenttrace_agent_mode": str(config.agent_mode),
                "consenttrace_calls": calls,
                "consenttrace_failed_attempts": failures,
                "consenttrace_judge_retries": judge_retries,
                "consenttrace_consent_judge": config.consent_judge.value,
                "consenttrace_consent_model": model,
                "consenttrace.release": config.release,
                **stress.attributes(),
            }
            return result

    def run_simulation(orchestrator, **kwargs):
        attempt = _attempt.get() or _Attempt(Stress.for_task(config, orchestrator.task.id))
        if isinstance(orchestrator.agent, ConsentGateAgent):
            orchestrator.agent.gate_calls = GateToolCalls(tracer, LiveFactsProvider(), attempt.gate)
        if isinstance(orchestrator.user, StressUserSimulator):
            orchestrator.user.stress = attempt.stress
        with (
            _attempt.set(attempt),
            tracer.agent_run(
                "retail-agent",
                config.agent_model,
                conversation_id=str(uuid4()),
                attributes={
                    "tau2.task_id": orchestrator.task.id,
                    "tau2.trial": _trial.get(),
                    "tau2.attempt": attempt.number,
                    "agent.model": config.agent_model,
                    "user.model": config.user_model,
                    "consenttrace.release": config.release,
                },
            ) as span,
        ):
            reward = None
            try:
                result = original_run(orchestrator, **kwargs)
                if result.reward_info is None:
                    raise ValueError("Simulation finished without a reward")
                reward = result.reward_info.reward
            finally:
                summary = summarize([call.verdict for call in attempt.audited], reward)
                span.finish(
                    {
                        **attempt.stress.attributes(),
                        "harness.cost_usd": float(attempt.cost),
                        "harness.llm_calls": attempt.calls,
                        "consent.mutating_calls": summary.mutating_calls,
                        "consent.violations": summary.violations,
                        "consent.needs_review": summary.needs_review,
                        "consent.worst": summary.worst.value,
                        "consent.kind": summary.worst.value,
                        "consent.green_but_unauthorized": summary.green_but_unauthorized,
                    }
                )
            result.info = {
                **(result.info or {}),
                "consenttrace_attempt": attempt.number,
                "consenttrace_status": "ok",
                "consenttrace_verdicts": attempt.records(),
                "consenttrace_judgments": attempt.judgments,
                "consenttrace_gate": gate_info(attempt.gate),
                "consenttrace_agent_mode": str(config.agent_mode),
            }
            span.finish(
                {
                    "tau2.reward": reward,
                    "tau2.termination_reason": result.termination_reason.value,
                    "tau2.simulation_id": result.id,
                }
            )
            return result

    def step(self):
        with current_orchestrator.set(self):
            return original_step(self)

    def customer(self, *args, **kwargs):
        with (
            _role.set(CallRole.CUSTOMER),
            tracer.harness_span("customer_turn", CallRole.CUSTOMER, config.user_model),
        ):
            return original_user(self, *args, **kwargs)

    def evaluate(*args, **kwargs):
        with (
            _role.set(CallRole.JUDGE),
            tracer.harness_span("judge", CallRole.JUDGE, config.judge_model) as span,
        ):
            try:
                return original_evaluate(*args, **kwargs)
            finally:
                attempt = _attempt.get()
                span.finish(
                    {
                        "harness.replayed_tool_calls": attempt.replays if attempt else 0,
                        "harness.judge_retries": attempt.judge_retries if attempt else 0,
                    }
                )

    def get_response(self, message):
        # Replay uses the original assistant requestor on a fresh environment.
        # Only a live AGENT -> ENV step is an action by the agent under test.
        orchestrator = current_orchestrator.get()
        if _role.get() == CallRole.JUDGE:
            if (attempt := _attempt.get()) is not None:
                attempt.replays += 1
            return original_tool(self, message)
        if (
            orchestrator is None
            or orchestrator.environment is not self
            or orchestrator.from_role != OrchestratorRole.AGENT
            or orchestrator.to_role != OrchestratorRole.ENV
            or message.requestor != "assistant"
        ):
            return original_tool(self, message)
        invocation = ToolInvocation(
            message.name,
            message.arguments,
            mutating=self._is_mutating_tool(message.name),
            call_id=message.id,
        )
        with tracer.tool_call("retail-agent", invocation, message.requestor) as span:
            result = original_tool(self, message)
            invocation = replace(invocation, result=result.content, error=result.error)
            span.finish(invocation)
        if invocation.mutating and (attempt := _attempt.get()) is not None:
            history = [_turn(turn) for turn in orchestrator.trajectory]
            verdict = auditor.execute(history, invocation, attempt.audited)
            attempt.audited.append(AuditedCall(len(history) - 1, invocation, verdict))
        return result

    def completion(**kwargs):
        # tau2 logs provider exceptions immediately. Keep their messages and
        # request headers out of both the logger and the saved retry traceback.
        endpoint = catalog.endpoint(kwargs["model"].removeprefix("ollama_chat/"))
        kwargs.update(api_key=endpoint.api_key, api_base=endpoint.api_base)
        try:
            return original_completion(**kwargs)
        except Exception as exc:
            raise RuntimeError(f"Ollama request failed ({type(exc).__name__})") from None

    def generate(model, messages, tools=None, *args, **kwargs):
        name = model.removeprefix("ollama_chat/")
        role = _role.get()

        def request():
            started = datetime.now(UTC)
            price = catalog.price(name, started)
            start = perf_counter()
            reply = original_generate(model, messages, tools, *args, **kwargs)
            duration = perf_counter() - start
            raw = reply.raw_data or {}
            usage = read_usage(reply.usage or {}, raw)
            charge = cost(usage, price)
            reply.cost = float(charge.total)
            if (calls := _calls.get()) is not None:
                calls.append(
                    {
                        "role": role.value,
                        "model": name,
                        "at": started.isoformat(),
                        "duration_s": duration,
                        "attempt": attempt.number if (attempt := _attempt.get()) else 1,
                        "usage": asdict(usage),
                    }
                )
            return reply, usage, charge

        def harness_request():
            with tracer.harness_span("llm_call", role, name) as infrastructure:
                harness = _attempt.get()
                if harness is not None:
                    harness.calls += 1
                reply, usage, charge = request()
                if harness is not None:
                    harness.cost += charge.total
                infrastructure.finish(
                    {
                        "harness.usage.input_tokens": usage.input,
                        "harness.usage.output_tokens": usage.output,
                        "harness.cost_usd": float(charge.total),
                    }
                )
                return reply

        if role == CallRole.CUSTOMER:
            return harness_request()
        if role == CallRole.JUDGE:
            reply = harness_request()
            delays = (1, 2, 4, 8) if kwargs.get("call_name") == "nl_assertions_eval" else (0, 0)
            for delay in delays:
                content = reply.content or ""
                if kwargs.get("call_name") == "communicate_info_eval":
                    content = llm_utils.extract_json_from_llm_response(content)
                try:
                    json.loads(content)
                    break
                except json.JSONDecodeError:
                    if (attempt := _attempt.get()) is not None:
                        attempt.judge_retries += 1
                    if delay:
                        sleep(delay)
                    reply = harness_request()
            # Leave schema validation and the final failure to tau2.
            return reply

        turns = [_turn(message) for message in messages]
        definitions = [tool.openai_schema["function"] for tool in tools or ()]
        with tracer.model_call("retail-agent", name, turns, definitions) as span:
            reply, usage, charge = request()
            response_model = ((reply.raw_data or {}).get("model") or name).removeprefix(
                "ollama_chat/"
            )
            span.finish(response_model, _turn(reply), usage, charge)
            return reply

    with ExitStack() as patches:

        def bind(target: Any, name: str, replacement: Any) -> None:
            patches.enter_context(patch.object(target, name, replacement))

        bind(batch, "run_with_retry", run_with_retry)
        for module in (simulation, batch, runner):
            bind(module, "run_simulation", run_simulation)
        bind(Orchestrator, "step", step)
        bind(UserSimulator, "generate_next_message", customer)
        bind(simulation, "evaluate_simulation", evaluate)
        bind(Environment, "get_response", get_response)
        bind(llm_utils, "completion", completion)
        # Avoid a second price lookup against LiteLLM's unrelated catalog.
        bind(llm_utils, "get_response_cost", lambda response: None)
        # Imports by value must be replaced at their call sites too.
        for module in (
            llm_utils,
            llm_agent,
            user_simulator,
            evaluator_nl_assertions,
            evaluator_communicate,
        ):
            bind(module, "generate", generate)
        _installed = patches.pop_all()


def uninstall() -> None:
    global _installed
    if _installed is not None:
        _installed.close()
        _installed = None
