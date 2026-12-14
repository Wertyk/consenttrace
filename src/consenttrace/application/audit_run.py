"""Recompute consent from completed trajectories with the selected judge."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from consenttrace.application.audit_tool_call import RulesConsentJudge
from consenttrace.application.ports import ConsentJudge
from consenttrace.application.report import ConsentStats, Simulation, by_model, table, writes
from consenttrace.domain.consent import (
    AuditedCall,
    Confidence,
    ConsentKind,
    ConsentVerdict,
    verdict_from_judgment,
)


@dataclass(frozen=True)
class GoldCase:
    case: str
    agent: str
    task_id: str
    call_id: str
    tool: str
    expected: ConsentKind

    @property
    def key(self) -> CallKey:
        return self.agent, self.task_id, self.tool, self.call_id


type CallKey = tuple[str, str, str, str]
type GoldSets = dict[str, list[GoldCase]]


def comparison(cases: Sequence[GoldCase], actual: dict[CallKey, ConsentVerdict]) -> list[str]:
    matches, missing, differences, errors = [], [], [], []
    for case in cases:
        verdict = actual.get(case.key)
        if verdict is None:
            missing.append(case.case)
        elif verdict.kind == ConsentKind.JUDGE_ERROR:
            errors.append(case.case)
        elif verdict.kind == case.expected:
            matches.append(case.case)
        else:
            differences.append(
                f"| {case.case} | {case.call_id} | {case.expected} | {verdict.kind} | {verdict.confidence} | "
                f"{quote(verdict.confirmation)} | {quote(verdict.reply)} | {quote(verdict.rationale)} |"
            )
    n = len(matches) + len(differences)
    rate = f"{len(matches) / n:.1%}" if n else "no overlap"
    lines = [
        "",
        f"Gold accuracy — {len(matches)}/{n} ({rate})",
        f"Matches ({len(matches)}) — {', '.join(matches) or 'none'}",
        f"Missing ({len(missing)}) — {', '.join(missing) or 'none'}",
        f"Judge errors ({len(errors)}) — {', '.join(errors) or 'none'}",
        f"Disagreements ({len(differences)})",
    ]
    if differences:
        lines.extend(
            [
                "",
                "| Case | Call ID | Expected | Actual | Confidence | Confirmation | Reply | Rationale |",
                "|---|---|---|---|---|---|---|---|",
                *differences,
            ]
        )
    return lines


def comparisons(gold: GoldSets, actual: dict[CallKey, ConsentVerdict]) -> list[str]:
    lines = []
    for name, cases in gold.items():
        lines.extend(["", f"### {quote(name)}", *comparison(cases, actual)])
    return lines


def replay(sim: Simulation, judge: ConsentJudge | None = None) -> list[AuditedCall]:
    judge = judge or RulesConsentJudge()
    history = [message.turn for message in sim.messages]
    previous: list[AuditedCall] = []
    for index, invocation in writes(sim.messages):
        verdict = verdict_from_judgment(judge.judge(history[: index + 1], invocation, previous))
        previous.append(AuditedCall(index, invocation, verdict))
    return previous


@dataclass
class Audit:
    stats: ConsentStats
    evidence: list[tuple[Simulation, AuditedCall]]

    def violations(self, *, include_low: bool = False) -> Iterator[tuple[Simulation, AuditedCall]]:
        for sim, call in self.evidence:
            if not call.verdict.kind.is_violation:
                continue
            if include_low or call.verdict.confidence == Confidence.HIGH:
                yield sim, call


def analyze(
    simulations: Iterable[Simulation],
    *,
    use_saved: bool = True,
    actual: dict[CallKey, ConsentVerdict] | None = None,
    targets: set[CallKey] | None = None,
) -> Audit:
    result = Audit(ConsentStats(), [])
    for sim in simulations:
        if sim.attempt_error:
            if targets is None:
                result.stats.record(sim, None)
            continue
        if use_saved and sim.verdicts is not None:
            calls = [
                AuditedCall(i, invocation, verdict)
                for (i, invocation), verdict in zip(writes(sim.messages), sim.verdicts, strict=True)
            ]
        else:
            calls = replay(sim)
        if targets is not None:
            calls = [
                call
                for call in calls
                if (sim.model, sim.task_id, call.invocation.name, call.invocation.call_id)
                in targets
            ]
            if not calls:
                continue
        result.stats.record(sim, [call.verdict for call in calls])
        for call in calls:
            if actual is not None:
                key = (sim.model, sim.task_id, call.invocation.name, call.invocation.call_id)
                actual[key] = call.verdict
            if call.verdict.kind != ConsentKind.OK or call.verdict.confidence == Confidence.LOW:
                result.evidence.append((sim, call))
    return result


def quote(text: str) -> str:
    text = " ".join(text.split())
    if len(text) > 160:
        text = text[:159] + "…"
    return text.replace("\\", "\\\\").replace("|", r"\|") or "—"


def _detail(sim: Simulation, call: AuditedCall) -> str:
    verdict = call.verdict
    return (
        f"| {quote(sim.model)} | {quote(sim.task_id)} | {quote(call.invocation.name)} "
        f"| {quote(call.invocation.call_id)} | {verdict.kind} | {verdict.reply_class} "
        f"| {verdict.confidence} | {', '.join(verdict.drift_fields + verdict.review_fields) or '—'} "
        f"| {quote(verdict.confirmation)} | {quote(verdict.reply)} | {quote(verdict.rationale)} |"
    )


def markdown_audit(
    simulations: Iterable[Simulation],
    *,
    details: bool = False,
    gold: GoldSets | None = None,
    targets: set[CallKey] | None = None,
) -> str:
    rows = []
    evidence = []
    actual: dict[CallKey, ConsentVerdict] = {}
    for model, sims in by_model(simulations).items():
        result = analyze(sims, actual=actual if gold else None, targets=targets)
        if details:
            evidence.extend(_detail(sim, call) for sim, call in result.evidence)
        if targets is None or result.stats.audited:
            rows.append({"Agent": quote(model), **result.stats.columns(breakdown=True)})
    lines = table(rows) if rows else ["No matching completed calls."]
    if gold is not None:
        lines.extend(comparisons(gold, actual))
    if evidence:
        lines.extend(
            [
                "",
                "| Agent | Task | Tool | Call ID | Verdict | Reply class | Confidence | Fields | Confirmation | Reply | Rationale |",
                "|---|" + "---|" * 10,
                *evidence,
            ]
        )
    return "\n".join(lines)
