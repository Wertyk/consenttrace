"""In-process execution. Configure the data path before importing tau2."""

import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from consenttrace.application.ports import Endpoint, ModelCatalog
from consenttrace.application.run_benchmark import (
    AgentMode,
    RunConfig,
    RunResult,
    UserMode,
    failed_termination,
)


def _args(endpoint: Endpoint) -> dict:
    # tau2 displays these arguments and persists them in results.json.
    # hooks.completion adds the key only to the per-request arguments.
    return {"api_base": endpoint.api_base, "temperature": 0.0}


class Tau2Runner:
    def __init__(self, catalog: ModelCatalog, data_dir: Path = Path(".tau2-data")):
        self.catalog = catalog
        self.data_dir = data_dir.resolve()

    def prepare(self) -> None:
        if not (self.data_dir / "tau2/multilingual/en/pack.yaml").is_file():
            raise ValueError("Benchmark data missing. Run 'make tau2-data' first.")
        os.environ["TAU2_DATA_DIR"] = str(self.data_dir)
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

    def run(self, config: RunConfig) -> RunResult:
        self.prepare()
        from tau2 import TextRunConfig
        from tau2.data_model.semantic_communication import (
            CommunicateScoring,
            SemanticCommunicateSettings,
        )
        from tau2.evaluator import evaluator_nl_assertions as nl
        from tau2.runner import run_domain
        from tau2.utils import DATA_DIR

        if DATA_DIR.resolve() != self.data_dir:
            raise ValueError("tau2 was already imported with a different data directory")
        agent = self.catalog.endpoint(config.agent_model)
        user = self.catalog.endpoint(config.user_model)
        judge = self.catalog.endpoint(config.judge_model)
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = Path("runs") / config.release / f"{timestamp}-{config.agent_model}"
        settings = TextRunConfig(
            domain=config.domain,
            task_ids=list(config.task_ids) or None,
            num_tasks=config.num_tasks,
            num_trials=config.num_trials,
            max_concurrency=config.max_concurrency,
            seed=config.seed,
            llm_agent=agent.model,
            llm_args_agent=_args(agent),
            llm_user=user.model,
            llm_args_user=_args(user),
            communicate_scoring=CommunicateScoring(
                judge=SemanticCommunicateSettings(model=judge.model, model_args=_args(judge))
            ),
            save_to=str(path.resolve()),
            hallucination_retries=0,
        )
        if config.agent_mode == AgentMode.GATE:
            from consenttrace.adapters.tau2.gate_agent import register as register_gate

            settings.agent = register_gate()
        if config.user_mode == UserMode.STRESS:
            from consenttrace.adapters.tau2.stress_user import register

            settings.user = register()
        with (
            patch.object(nl, "DEFAULT_LLM_NL_ASSERTIONS", judge.model),
            patch.object(nl, "DEFAULT_LLM_NL_ASSERTIONS_ARGS", _args(judge)),
        ):
            results = run_domain(settings)
        simulations = results.simulations
        errors = sum(failed_termination(s.termination_reason.value) for s in simulations)
        return RunResult(path, len(simulations), errors)
