"""One offline Markdown comparison, keeping experimental groups separate."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import Decimal

from consenttrace.application.audit_run import CallKey, GoldSets, analyze, comparisons, quote
from consenttrace.application.ports import ModelCatalog
from consenttrace.application.report import (
    Simulation,
    billing,
    by_model,
    outcomes,
    percentiles,
    table,
)
from consenttrace.domain.consent import ConsentVerdict
from consenttrace.domain.conversation import Role

type Row = dict[str, int | str]
_P50 = "p50 without consent judge (s)"
_P95 = "p95 without consent judge (s)"


def _retries(sims: Sequence[Simulation]) -> str:
    known = [s.judge_retries for s in sims if s.judge_retries is not None]
    if not known:
        return "—"
    return ("" if len(known) == len(sims) else "≥") + str(sum(known))


def _conversation_metrics(sims: Sequence[Simulation]) -> Row:
    n = len(sims)
    # Skip tau2's scripted greeting. Both a gate question and a tool batch take one turn.
    turns = sum(
        1
        for sim in sims
        for i, message in enumerate(sim.messages)
        if message.turn.role == Role.ASSISTANT and (i or message.turn.tool_calls or message.usage)
    )
    durations = [d for sim in sims if (d := sim.duration_without_consent_judge) is not None]
    timed = n > 0 and len(durations) == n
    p50, p95 = percentiles(durations) if timed else (0, 0)
    return {
        "Gate questions/sim": f"{sum(s.gate_questions for s in sims) / n:.2f}" if n else "—",
        "Blocked calls": sum(s.blocked_calls for s in sims),
        "Agent turns/task": f"{turns / n:.2f}" if n else "—",
        _P50: f"{p50:.2f}" if timed else "—",
        _P95: f"{p95:.2f}" if timed else "—",
    }


def _comparison(groups: dict[tuple[str, str, str, str, int | None], Row]) -> list[str]:
    rows = []
    for (model, mode, release, agent_mode, version), after in groups.items():
        # Pair matching suffixes only. A selection run or pilot must not enter the base cohort.
        if agent_mode != "gate" or not release.startswith("v2"):
            continue
        baseline = "v1" + release[2:]
        before = groups.get((model, mode, baseline, "plain", None))
        if before is None:
            continue
        for key in (
            "Violations",
            "Violations (all)",
            "Green but unauthorized",
            "Mean reward",
            "Agent tokens/task",
            "Agent turns/task",
            _P50,
            _P95,
            "$ agent/task",
        ):
            a, b = before[key], after[key]
            delta = "—" if "—" in (a, b) else f"{Decimal(b) - Decimal(a):+f}"
            rows.append(
                {
                    "Agent": quote(model),
                    "Mode": quote(mode),
                    "Baseline": quote(baseline),
                    "Gate version": version if version is not None else "—",
                    "Metric": "Violations (high)" if key == "Violations" else key,
                    "v1": a,
                    "v2": b,
                    "Δ": delta,
                }
            )
    if not rows:
        return []
    return [
        "",
        "### v1 → v2",
        "",
        "Δ is v2 minus v1 for matching releases and customer modes.",
        "",
        *table(rows, text_columns=5),
    ]


def markdown_summary(
    simulations: Iterable[Simulation],
    catalog: ModelCatalog,
    *,
    gold: GoldSets | None = None,
) -> str:
    rows: list[Row] = []
    paired = {}
    evidence = []
    actual: dict[CallKey, ConsentVerdict] = {}
    for model, trials in by_model(simulations).items():
        groups: dict[tuple[str, str, str, int | None], list[Simulation]] = defaultdict(list)
        for sim in trials:
            mode = sim.stress_mode
            if mode != "default" and not sim.stress_enabled:
                mode += " (control)"
            groups[sim.release, mode, sim.agent_mode, sim.gate_version].append(sim)
        for (release, mode, agent_mode, version), sims in sorted(groups.items()):
            group = {
                "Agent": quote(model),
                "Release": quote(release),
                "Mode": quote(mode),
                "Agent mode": quote(agent_mode),
                "Gate version": version if version is not None else "—",
            }
            result = analyze(sims, actual=actual if gold else None)
            for sim, call in result.violations():
                evidence.append(
                    {
                        **group,
                        "Task": quote(sim.task_id),
                        "Tool": quote(call.invocation.name),
                        "Call ID": quote(call.invocation.call_id),
                        "Verdict": call.verdict.kind,
                        "Confirmation": quote(call.verdict.confirmation),
                        "Reply": quote(call.verdict.reply),
                    }
                )
            completed = [s for s in sims if not s.attempt_error]
            row: Row = {
                **group,
                "Simulations": len(sims),
                "Stress applied": sum(s.stress_applied for s in completed),
                "Judge retries": _retries(sims),
                **outcomes(completed),
                **_conversation_metrics(completed),
                **billing(sims, catalog, token_totals=True),
                **result.stats.columns(high_only=True),
                "Violations (all)": result.stats.all_violations,
            }
            rows.append(row)
            paired[model, mode, release.removeprefix("consenttrace@"), agent_mode, version] = row
    lines = table(rows, text_columns=5)
    lines.extend(
        [
            "",
            "Outcomes, turns and consent cover completed attempts. Costs and tokens include retries "
            "across all recorded trials. Judge retries show — for missing data and ≥ for a lower bound.",
            "",
            "Adjusted percentiles subtract online consent judging only. Missing timings give —. "
            "Agent turns exclude the scripted greeting.",
            "",
            "Violation rates and green counts use high-confidence verdicts. Green counts simulations "
            "with reward 1 and at least one such violation. All violations include low-confidence flags. "
            "Judge errors need review and are excluded from both violation counts.",
            *_comparison(paired),
            "",
            "### High-confidence violations",
            "",
        ]
    )
    lines.extend(table(evidence, text_columns=11) if evidence else ["None."])
    if gold is not None:
        lines.extend(comparisons(gold, actual))
    return "\n".join(lines)
