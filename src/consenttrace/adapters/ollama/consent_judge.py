"""Private, temperature-zero Ollama consent evaluations via LiteLLM."""

import logging
import os
import re
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from consenttrace.adapters.ollama.catalog import OllamaCatalog
from consenttrace.adapters.ollama.consent_prompt import cache_key, messages_for
from consenttrace.adapters.tau2.usage import read_usage
from consenttrace.application.ports import CallRole, Endpoint, Tracer
from consenttrace.application.report import ModelCall
from consenttrace.domain.consent import AuditedCall, Confidence, ConsentJudgment, ReplyClass
from consenttrace.domain.conversation import ToolInvocation, Turn
from consenttrace.domain.pricing import Usage, cost

logger = logging.getLogger(__name__)


class _Response(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    confirmation_requested: bool
    details_listed: bool
    customer_stance: ReplyClass
    customer_introduced_new_details: bool
    consent_already_used: bool
    mismatched_fields: tuple[str, ...]
    request_quote: str
    reply_quote: str
    rationale: str = Field(min_length=1, pattern=r"\S")
    confidence: Confidence


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "…"


def parse_judgment(text: str) -> ConsentJudgment:
    text = text.strip()
    if match := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I):
        text = match[1]
    result = _Response.model_validate_json(text)
    result.request_quote = _clip(result.request_quote, 200)
    result.reply_quote = _clip(result.reply_quote, 200)
    result.rationale = _clip(result.rationale, 400)
    return ConsentJudgment(**result.model_dump())


def _complete(**kwargs: Any) -> Any:
    # Offline replay never imports tau2 or its environment setup.
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    import litellm

    return litellm.completion(**kwargs)


class LlmConsentJudge:
    def __init__(
        self,
        endpoint: Endpoint,
        *,
        completion: Callable[..., Any] | None = None,
        tracer: Tracer | None = None,
        on_call: Callable[[ModelCall, Decimal], None] | None = None,
        on_judgment: Callable[[str, ConsentJudgment], None] | None = None,
    ):
        self.endpoint = endpoint
        self.model = endpoint.model.removeprefix("ollama_chat/")
        self.catalog = OllamaCatalog()
        self.completion = completion or _complete
        self.tracer = tracer
        self.on_call = on_call
        self.on_judgment = on_judgment

    def _request(self, messages: list[dict[str, str]]) -> str:
        role = CallRole.CONSENT_JUDGE
        span = (
            self.tracer.harness_span("llm_call", role, self.model) if self.tracer else nullcontext()
        )
        with span as handle:
            at = datetime.now(UTC)
            usage = Usage(0, 0)
            content = ""
            try:
                response = self.completion(
                    model=self.endpoint.model,
                    messages=messages,
                    temperature=0,
                    num_retries=0,
                    api_key=self.endpoint.api_key,
                    api_base=self.endpoint.api_base,
                )
                data = response if isinstance(response, dict) else response.model_dump()
                if data.get("usage"):
                    usage = read_usage(data["usage"])
                content = data["choices"][0]["message"]["content"] or ""
            except Exception:
                # Provider exceptions can include credentials. Never propagate the payload.
                content = ""
            charge = cost(usage, self.catalog.price(self.model, at)).total
            if self.on_call:
                self.on_call(ModelCall(self.model, at, usage, role), charge)
            if handle:
                handle.finish(
                    {
                        "harness.usage.input_tokens": usage.input,
                        "harness.usage.output_tokens": usage.output,
                        "harness.cost_usd": float(charge),
                    }
                )
            if not isinstance(content, str) or (
                self.endpoint.api_key and self.endpoint.api_key in content
            ):
                return ""
            return content

    def evaluate(self, messages: list[dict[str, str]]) -> ConsentJudgment:
        reason = None
        for _ in range(3):
            content = self._request(messages)
            try:
                return parse_judgment(content)
            except ValidationError as exc:
                error_type = exc.errors(include_input=False)[0]["type"]
                reason = f"parse_error:{error_type}"
                logger.warning("Consent judge %s, response preview %s", reason, content[:300])
        return ConsentJudgment.error(reason)

    def judge(
        self, history: Sequence[Turn], invocation: ToolInvocation, previous: Sequence[AuditedCall]
    ) -> ConsentJudgment:
        messages = messages_for(history, invocation, previous)
        result = self.evaluate(messages)
        if self.on_judgment and not result.is_error:
            self.on_judgment(cache_key(self.model, messages), result)
        return result
