"""Configure explicit GenAI tracing for benchmark processes."""

import sentry_sdk
from sentry_sdk.transport import Transport


def init(dsn: str, release: str, environment: str, *, transport: Transport | None = None) -> None:
    # Import LiteLLM only after the runner has configured its environment.
    from sentry_sdk.integrations.litellm import LiteLLMIntegration
    from sentry_sdk.integrations.openai import OpenAIIntegration

    sentry_sdk.init(
        dsn=dsn,
        release=f"consenttrace@{release}",
        environment=environment,
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        disabled_integrations=[LiteLLMIntegration, OpenAIIntegration],
        default_integrations=False,
        transport=transport,
    )
