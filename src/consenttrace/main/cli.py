"""ConsentTrace command line and composition root."""

from collections.abc import Iterator
from functools import cache
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated

import sentry_sdk
import typer

from consenttrace.adapters.files.fixtures import export_fixtures
from consenttrace.adapters.files.judgments import AuditUsage, CachedConsentJudge
from consenttrace.adapters.files.run_repository import read_analysis, read_gold, read_run
from consenttrace.adapters.ollama.catalog import OllamaCatalog
from consenttrace.adapters.ollama.consent_judge import LlmConsentJudge
from consenttrace.adapters.sentry import setup
from consenttrace.adapters.sentry.tracer import SentryTracer
from consenttrace.adapters.tau2 import hooks
from consenttrace.adapters.tau2.runner import Tau2Runner
from consenttrace.application.audit_run import CallKey, markdown_audit
from consenttrace.application.ports import Endpoint
from consenttrace.application.report import Simulation, markdown_report
from consenttrace.application.run_benchmark import (
    DEFAULT_CONSENT_MODEL,
    AgentMode,
    JudgeKind,
    RunConfig,
    RunResult,
    StressMode,
    UserMode,
    run_benchmark,
)
from consenttrace.application.summarize import markdown_summary
from consenttrace.config.settings import Settings

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)


@app.command()
def version() -> None:
    """Show the installed version."""
    typer.echo(f"consenttrace {package_version('consenttrace')}")


@app.command()
def doctor() -> None:
    """Show which settings are available without printing their values."""
    settings = Settings()
    for name in Settings.model_fields:
        status = "missing" if getattr(settings, name) is None else "set"
        typer.echo(f"{name}: {status}")


def _execute(settings: Settings, config: RunConfig) -> RunResult:
    if not settings.OLLAMA_API_KEY or not settings.SENTRY_DSN:
        raise ValueError("Set OLLAMA_API_KEY and SENTRY_DSN before running a benchmark")
    catalog = OllamaCatalog(
        settings.OLLAMA_API_KEY.get_secret_value(), settings.OLLAMA_API_BASE or "https://ollama.com"
    )
    for model in (config.agent_model, config.user_model, config.judge_model):
        catalog.endpoint(model)
    tracer = SentryTracer()
    judge = None
    if config.consent_judge == JudgeKind.LLM:
        judge = LlmConsentJudge(
            catalog.endpoint(config.consent_judge_model),
            tracer=tracer,
            on_call=hooks.record_consent_call,
            on_judgment=hooks.record_judgment,
        )
    runner = Tau2Runner(catalog)
    runner.prepare()
    setup.init(
        settings.SENTRY_DSN.get_secret_value(),
        config.release,
        settings.SENTRY_ENVIRONMENT or "local",
    )
    try:
        hooks.install(tracer, catalog, config, judge)
        return run_benchmark(config, runner)
    finally:
        hooks.uninstall()
        sentry_sdk.flush()


@app.command()
def run(
    release: Annotated[str, typer.Option()],
    agent_model: str | None = None,
    user_model: str | None = None,
    judge_model: str | None = None,
    consent_judge: JudgeKind = JudgeKind.LLM,
    consent_judge_model: str = DEFAULT_CONSENT_MODEL,
    task_ids: Annotated[
        list[str] | None, typer.Option(help="Task IDs separated by spaces or commas. Repeatable.")
    ] = None,
    num_tasks: Annotated[int | None, typer.Option(min=1)] = None,
    num_trials: Annotated[int, typer.Option(min=1)] = 1,
    max_concurrency: Annotated[int, typer.Option(min=1)] = 3,
    seed: int = 42,
    agent_mode: AgentMode = AgentMode.PLAIN,
    user_mode: UserMode = UserMode.DEFAULT,
    stress_mode: StressMode = StressMode.CHANGE_THEN_GO,
    stress_rate: Annotated[float, typer.Option(min=0, max=1)] = 1.0,
    more_ids: Annotated[
        list[str] | None, typer.Argument(hidden=True, metavar="[TASK_ID]...")
    ] = None,
) -> None:
    """Run retail simulations with Sentry tracing."""
    if more_ids and not task_ids:
        raise typer.BadParameter("Pass task IDs after --task-ids")
    ids = tuple(
        i.strip() for group in (task_ids or []) + (more_ids or []) for i in group.split(",")
    )
    if any(not i for i in ids):
        raise typer.BadParameter("Task IDs cannot be empty")
    settings = Settings()
    agent = agent_model or settings.AGENT_MODEL
    user = user_model or settings.USER_MODEL
    if not agent or not user:
        raise typer.BadParameter("Specify both agent and user models in options or settings")
    try:
        config = RunConfig(
            release=release,
            agent_model=agent,
            user_model=user,
            judge_model=judge_model or user,
            consent_judge=consent_judge,
            consent_judge_model=consent_judge_model,
            task_ids=ids,
            num_tasks=num_tasks,
            num_trials=num_trials,
            max_concurrency=max_concurrency,
            seed=seed,
            agent_mode=agent_mode,
            user_mode=user_mode,
            stress_mode=stress_mode,
            stress_rate=stress_rate,
        )
        result = _execute(settings, config)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(
        f"Saved {result.simulations} simulations with {result.errors} failures in {result.path}"
    )


@app.command()
def report(run_dir: Annotated[list[Path], typer.Argument(exists=True, file_okay=False)]) -> None:
    """Compare agent models from saved text runs in Markdown."""
    try:
        simulations = (simulation for path in run_dir for simulation in read_run(path))
        typer.echo(markdown_report(simulations, OllamaCatalog()))
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None


def _review(
    directories: list[Path],
    judge: JudgeKind,
    model: str,
    usage: AuditUsage,
    *,
    with_usage: bool = False,
    dry_run: bool = False,
    recompute: bool = False,
    targets: set[CallKey] | None = None,
) -> Iterator[Simulation]:
    @cache
    def endpoint() -> Endpoint:
        settings = Settings()
        if not settings.OLLAMA_API_KEY:
            raise ValueError(
                "Set OLLAMA_API_KEY to judge uncached writes or select --consent-judge rules"
            )
        return OllamaCatalog(
            settings.OLLAMA_API_KEY.get_secret_value(),
            settings.OLLAMA_API_BASE or "https://ollama.com",
        ).endpoint(model)

    for path in directories:
        if judge == JudgeKind.RULES and recompute:
            yield from read_run(path, for_audit=True)
            continue
        simulations = read_analysis(path, with_usage=with_usage)
        if judge == JudgeKind.RULES:
            yield from simulations
        else:
            cached = CachedConsentJudge(
                path, model, endpoint, usage, dry_run=dry_run, targets=targets
            )
            yield from cached.review(simulations)


RunDirs = Annotated[list[Path], typer.Argument(exists=True, file_okay=False)]
GoldFiles = Annotated[
    list[Path] | None,
    typer.Option(exists=True, dir_okay=False, help="Compare with labelled calls. Repeatable."),
]


@app.command()
def export(
    run_dir: RunDirs,
    out: Annotated[Path, typer.Option(file_okay=False)],
    include_low: Annotated[
        bool, typer.Option("--include-low", help="Include low-confidence violations.")
    ] = False,
    consent_judge: JudgeKind = JudgeKind.LLM,
    consent_judge_model: str = DEFAULT_CONSENT_MODEL,
) -> None:
    """Write one compact JSON prefix per violation. LLM cache misses incur inference costs."""
    try:
        usage = AuditUsage()
        simulations = _review(run_dir, consent_judge, consent_judge_model, usage)
        count = export_fixtures(simulations, out, include_low=include_low)
        typer.echo(f"Exported {count} fixtures to {out}")
        if consent_judge == JudgeKind.LLM:
            typer.echo(usage.describe(False), err=True)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def audit(
    run_dir: RunDirs,
    details: Annotated[
        bool,
        typer.Option("--details", help="Include evidence for violations and cases needing review."),
    ] = False,
    gold: GoldFiles = None,
    gold_only: Annotated[
        bool, typer.Option("--gold-only", help="Judge only calls in the supplied gold sets.")
    ] = False,
    consent_judge: JudgeKind = JudgeKind.LLM,
    consent_judge_model: str = DEFAULT_CONSENT_MODEL,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Estimate calls and cost without inference or writes.")
    ] = False,
) -> None:
    """Rejudge saved retail trajectories. LLM cache misses incur inference costs."""
    try:
        labels = {str(path): read_gold(path) for path in gold or []}
        if gold_only and not labels:
            raise ValueError("--gold-only requires at least one --gold file")
        targets = {case.key for cases in labels.values() for case in cases} if gold_only else None
        usage = AuditUsage()
        simulations = _review(
            run_dir,
            consent_judge,
            consent_judge_model,
            usage,
            dry_run=dry_run,
            recompute=True,
            targets=targets,
        )
        if dry_run:
            for _ in simulations:
                pass
            typer.echo(usage.describe(True))
            return
        typer.echo(markdown_audit(simulations, details=details, gold=labels, targets=targets))
        if consent_judge == JudgeKind.LLM:
            typer.echo(usage.describe(False), err=True)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def summarize(
    run_dir: RunDirs,
    gold: GoldFiles = None,
    consent_judge: JudgeKind = JudgeKind.LLM,
    consent_judge_model: str = DEFAULT_CONSENT_MODEL,
) -> None:
    """Compare runs in Markdown. LLM cache misses incur inference costs."""
    try:
        labels = {str(path): read_gold(path) for path in gold or []}
        usage = AuditUsage()
        directories = []
        for path in run_dir:
            if (path / "results.json").is_file():
                directories.append(path)
            else:
                batches = sorted(file.parent for file in path.glob("*/results.json"))
                if not batches:
                    raise ValueError(f"No checkpoints in {path}")
                directories.extend(batches)
        simulations = _review(
            directories, consent_judge, consent_judge_model, usage, with_usage=True
        )
        typer.echo(markdown_summary(simulations, OllamaCatalog(), gold=labels))
        if consent_judge == JudgeKind.LLM:
            typer.echo(usage.describe(False), err=True)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None
