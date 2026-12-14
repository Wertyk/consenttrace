"""Normalize LiteLLM usage kept in raw_data and tau2's shorter message usage."""

from consenttrace.domain.pricing import Usage


def read_usage(usage: dict, raw: dict | None = None) -> Usage:
    data = {**usage, **((raw or {}).get("usage") or {})}
    inputs = data.get("prompt_tokens", data.get("input_tokens"))
    outputs = data.get("completion_tokens", data.get("output_tokens"))
    if inputs is None or outputs is None:
        raise ValueError("Missing input or output token count")
    prompt = data.get("prompt_tokens_details") or data.get("input_tokens_details") or {}
    completion = data.get("completion_tokens_details") or data.get("output_tokens_details") or {}
    cached = (
        prompt.get("cached_tokens")
        or data.get("cached_input_tokens")
        or data.get("cached_tokens")
        or 0
    )
    reasoning = completion.get("reasoning_tokens") or data.get("reasoning_tokens") or 0
    # LiteLLM details are inclusive. Standalone counters may be additional.
    total = data.get("total_tokens")
    if reasoning and (
        total == inputs + outputs + reasoning
        or (total is None and not completion.get("reasoning_tokens"))
    ):
        outputs += reasoning
    return Usage(input=inputs, cached_input=cached, output=outputs, reasoning=reasoning)
