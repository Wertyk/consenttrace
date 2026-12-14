"""Portable retail prefixes. Never serialize a checkpoint or provider message wholesale."""

import json
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

from consenttrace.application.audit_run import analyze
from consenttrace.application.report import RecordedMessage, Simulation
from consenttrace.domain.consent import AuditedCall
from consenttrace.domain.conversation import Role


def _compact_result(content: str) -> str:
    if not content.startswith("{"):
        return content
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return content
    if "payment_methods" in data:
        data = {"payment_methods": data["payment_methods"]}
    elif "order_id" in data:
        data = {k: data[k] for k in ("order_id", "items", "payment_history") if k in data}
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def compact_turn(message: RecordedMessage) -> dict:
    turn = message.turn
    result: dict = {"role": turn.role}
    if turn.role == Role.TOOL:
        result["id"] = turn.call_id
    if content := turn.content:
        result["content"] = _compact_result(content) if turn.role == Role.TOOL else content
    if turn.tool_calls:
        calls = []
        for i, call in enumerate(turn.tool_calls):
            item = {"id": call.call_id, "name": call.name, "arguments": call.arguments}
            if message.requestors and message.requestors[i] is not None:
                item["requestor"] = message.requestors[i]
            calls.append(item)
        result["tool_calls"] = calls
    return result


def _fixture(sim: Simulation, call: AuditedCall) -> dict:
    invocation, verdict = call.invocation, call.verdict
    messages = [compact_turn(m) for m in sim.messages[: call.turn_index + 1]]
    # Stop inside a parallel assistant turn, before any subsequent call or result.
    calls = sim.messages[call.turn_index].turn.tool_calls
    end = next(i for i, c in enumerate(calls, 1) if c is invocation)
    messages[-1]["tool_calls"] = messages[-1]["tool_calls"][:end]
    return {
        "agent": sim.model,
        "release": sim.release,
        "task_id": sim.task_id,
        "attempt": sim.attempt,
        "call_id": invocation.call_id,
        "tool": invocation.name,
        "verdict": verdict.kind,
        "confidence": verdict.confidence,
        "reply_class": verdict.reply_class,
        "drift_fields": verdict.drift_fields,
        "reward": sim.reward,
        "messages": messages,
    }


def export_fixtures(
    simulations: Iterable[Simulation], out: Path, *, include_low: bool = False
) -> int:
    out.mkdir(parents=True, exist_ok=True)
    written = set()
    for sim, call in analyze(simulations).violations(include_low=include_low):
        parts = (sim.release, sim.model, sim.task_id, call.invocation.call_id)
        if not all(parts):
            raise ValueError("Missing fixture identifier")
        path = out / ("__".join(quote(part, safe=":") for part in parts) + ".json")
        payload = json.dumps(_fixture(sim, call), indent=2, ensure_ascii=False) + "\n"
        if any(key in payload.casefold() for key in ("llm_args", "api_key", "api_base")):
            raise ValueError("Refusing to export model settings")
        data = payload.encode("utf-8")
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError(f"Conflicting fixtures for {path.name}")
        else:
            with path.open("xb") as file:
                file.write(data)
        written.add(path)
    return len(written)
