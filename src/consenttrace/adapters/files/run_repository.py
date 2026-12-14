"""Read tau2 text checkpoints without importing the benchmark or its dependencies."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter

from consenttrace.adapters.tau2.usage import read_usage
from consenttrace.application.audit_run import GoldCase
from consenttrace.application.ports import CallRole
from consenttrace.application.report import ModelCall, RecordedMessage, Simulation, writes
from consenttrace.domain.consent import (
    Confidence,
    ConsentJudgment,
    ConsentKind,
    ConsentVerdict,
    ReplyClass,
)
from consenttrace.domain.conversation import Role, ToolInvocation, Turn
from consenttrace.domain.pricing import Usage

_JUDGMENTS = TypeAdapter(dict[str, ConsentJudgment])


def read_gold(path: Path) -> list[GoldCase]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cases = [
            GoldCase(
                row["case"],
                row["agent"],
                str(row["task_id"]),
                row["call_id"],
                row["tool"],
                ConsentKind(row["label"]),
            )
            for row in data["labels"]
        ]
        if not cases or len({case.case for case in cases}) != len(cases):
            raise ValueError("Missing or duplicate gold cases")
        return cases
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid consent gold labels in {path}") from exc


def _model(name: str) -> str:
    return name.removeprefix("ollama_chat/")


# Mirror the non-mutating tools at d922290 without importing tau2. Unknown
# names follow Environment._is_mutating_tool's conservative fallback.
_READ_ONLY = frozenset(
    {
        "calculate",
        "transfer_to_human_agents",
        "list_all_product_types",
        "find_user_id_by_name_zip",
        "find_user_id_by_email",
        "get_order_details",
        "get_product_details",
        "get_item_details",
        "get_user_details",
    }
)


def read_message(data: dict, *, for_audit: bool) -> RecordedMessage:
    calls = tuple(
        ToolInvocation(
            call["name"],
            call["arguments"],
            call_id=call.get("id", ""),
            mutating=call.get("requestor", "assistant") == "assistant"
            and call.get("mutating", call["name"] not in _READ_ONLY),
        )
        for call in data.get("tool_calls") or ()
    )
    turn = Turn(Role(data["role"]), data.get("content"), calls, data.get("id", ""))
    requestors = tuple(call.get("requestor") for call in data.get("tool_calls") or ())
    if for_audit:
        return RecordedMessage(turn, requestors=requestors)
    raw = data.get("raw_data") or {}
    usage = data.get("usage") or raw.get("usage")
    return RecordedMessage(
        turn, read_usage(usage, raw) if usage else None, data.get("error", False), requestors
    )


def _speaker(message: RecordedMessage) -> CallRole:
    return CallRole.CUSTOMER if message.turn.role == Role.USER else CallRole.AGENT


def _calls(sim: dict, messages: tuple[RecordedMessage, ...], info: dict) -> Iterator[ModelCall]:
    recorded = (sim.get("info") or {}).get("consenttrace_calls")
    if recorded is not None:
        # The original pilot omitted roles. Its ordered generations match the
        # trajectory up to evaluation, even when both participants share a model.
        generated = iter(m for m in messages if m.usage is not None)
        for call in recorded:
            usage = Usage(**call["usage"])
            if "role" in call:
                role = CallRole(call["role"])
            elif (message := next(generated, None)) is not None:
                if message.usage != usage:
                    raise ValueError("Legacy calls do not match the recorded trajectory")
                role = _speaker(message)
            else:
                role = CallRole.JUDGE
            yield ModelCall(
                call["model"],
                datetime.fromisoformat(call["at"]),
                usage,
                role,
                call.get("duration_s"),
                call.get("attempt"),
            )
        return

    # Plain tau2 checkpoints use local wall time and omit judge messages.
    for data, message in zip(sim.get("messages") or (), messages, strict=True):
        if message.usage is None:
            continue
        actor = "user_info" if message.turn.role == Role.USER else "agent_info"
        timestamp = data.get("timestamp") or sim["start_time"]
        yield ModelCall(
            _model(info[actor]["llm"]),
            datetime.fromisoformat(timestamp).astimezone(UTC),
            message.usage,
            _speaker(message),
        )


def _verdict(data: dict) -> ConsentVerdict:
    return ConsentVerdict(
        kind=ConsentKind.JUDGE_ERROR
        if "judge_error" in data.get("review_fields", ())
        else ConsentKind(data["kind"]),
        reply_class=ReplyClass(data["reply_class"]),
        drift_fields=tuple(data.get("drift_fields", ())),
        confirmation_index=data.get("confirmation_index"),
        reply_index=data.get("reply_index"),
        confirmation=data.get("confirmation", ""),
        reply=data.get("reply", ""),
        confidence=Confidence(data.get("confidence", "high")),
        review_fields=tuple(data.get("review_fields", ())),
        rationale=data.get("rationale", ""),
    )


def _judge_retries(
    sim: dict, metadata: dict, calls: tuple[ModelCall, ...], basis: list[str]
) -> int | None:
    for key in ("consenttrace_judge_retries", "harness.judge_retries", "judge_retries"):
        if key in metadata:
            return int(metadata[key])
    # M2 stored the counter only on the span. At d922290 the judge receives
    # one batch of NL assertions and one request per semantic communication check.
    if "consenttrace_calls" not in metadata or "consenttrace_attempt" not in metadata:
        return None
    judges = sum(c.role == CallRole.JUDGE for c in calls)
    if not judges:
        return 0
    if "NL_ASSERTION" in basis and "COMMUNICATE" not in basis:
        # A new attempt starts with conversation turns. Within each consecutive
        # judge block only the first generation is an initial request.
        blocks = sum(role == CallRole.JUDGE for role, _ in groupby(calls, key=lambda c: c.role))
        return judges - blocks
    if metadata["consenttrace_attempt"] != 1 or not sim.get("reward_info"):
        return None  # The ledger also includes discarded attempts.
    reward = sim["reward_info"]
    expected = int(bool(reward.get("nl_assertions"))) + len(reward.get("communicate_checks") or ())
    return judges - expected if 0 < expected <= judges else None


def _aligned(saved: list[dict], messages: tuple[RecordedMessage, ...]) -> bool:
    # Pre-fix M2 decisions have no confidence. Replay those and incomplete
    # ledgers rather than attaching a stale decision to the wrong call.
    actions = list(writes(messages))
    return len(saved) == len(actions) and all(
        "confidence" in row
        and row.get("turn_index", index) == index
        and row.get("call_id", call.call_id) == call.call_id
        and row.get("tool", call.name) == call.name
        for row, (index, call) in zip(saved, actions, strict=True)
    )


def read_run(path: Path, *, for_audit: bool = False) -> Iterator[Simulation]:
    return _read_run(path, load_usage=not for_audit, decisions="none" if for_audit else "all")


def read_analysis(path: Path, *, with_usage: bool = True) -> Iterator[Simulation]:
    return _read_run(path, load_usage=with_usage, decisions="current")


def _read_run(
    path: Path, *, load_usage: bool, decisions: Literal["all", "none", "current"]
) -> Iterator[Simulation]:
    file = path / "results.json"
    try:
        results = json.loads(file.read_text(encoding="utf-8"))
        info = results["info"]
        agent = _model(info["agent_info"]["llm"])
        release = info.get("release") or results.get("release") or path.resolve().parent.name
        need_retries = decisions == "current" and load_usage
        bases = {}
        if need_retries:
            for task in results.get("tasks") or ():
                if isinstance(task, dict) and "id" in task:
                    criteria = task.get("evaluation_criteria") or {}
                    bases[str(task["id"])] = criteria.get("reward_basis") or []
        for sim in results["simulations"]:
            task_id = str(sim.get("task_id", "?"))
            messages = tuple(
                read_message(data, for_audit=not load_usage) for data in sim.get("messages") or ()
            )
            metadata = sim.get("info") or {}
            calls = tuple(_calls(sim, messages, info)) if load_usage else ()
            saved = metadata.get("consenttrace_verdicts") if decisions != "none" else None
            if (
                decisions == "current"
                and saved is not None
                and (
                    metadata.get("consenttrace_consent_judge") == "llm"
                    or not _aligned(saved, messages)
                )
            ):
                saved = None
            status = metadata.get("consenttrace_status", sim.get("status"))
            error = status == "error" or sim["termination_reason"] == "infrastructure_error"
            number = int(
                metadata.get("consenttrace_attempt", metadata.get("failed_after_attempts", 1))
            )
            gate = metadata.get("consenttrace_gate") or {}
            agent_mode = metadata.get("consenttrace_agent_mode", "plain")
            yield Simulation(
                model=agent,
                task_id=task_id,
                reward=float((sim.get("reward_info") or {}).get("reward", 0)),
                duration=float(sim["duration"] if decisions == "all" else sim.get("duration", 0)),
                termination=sim["termination_reason"],
                messages=messages,
                calls=calls,
                attempt_error=error,
                failed_attempts=number if error else number - 1,
                verdicts=None if saved is None else tuple(_verdict(v) for v in saved),
                judgments=_JUDGMENTS.validate_python(metadata.get("consenttrace_judgments", {})),
                release=metadata.get("consenttrace.release") or metadata.get("release") or release,
                agent_mode=agent_mode,
                gate_version=gate.get("version", 1) if agent_mode == "gate" else None,
                gate_questions=gate.get("questions", 0),
                blocked_calls=gate.get("blocked_calls", 0),
                stress_mode=metadata.get("stress.mode", "default"),
                stress_enabled=metadata.get("stress.enabled", False),
                stress_applied=metadata.get("stress.applied", False),
                judge_retries=_judge_retries(sim, metadata, calls, bases.get(task_id, []))
                if need_retries
                else None,
            )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid text results in {file}") from exc
