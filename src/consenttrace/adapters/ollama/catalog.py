"""Pinned Ollama Cloud rates and LiteLLM routing."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files

from consenttrace.application.ports import Endpoint
from consenttrace.domain.pricing import Price


class OllamaCatalog:
    def __init__(self, api_key: str = "", api_base: str = "https://ollama.com"):
        self._api_key = api_key
        self._api_base = api_base.rstrip("/")
        data = json.loads(files(__package__).joinpath("prices.json").read_text(encoding="utf-8"))
        self._prices = {
            tier: {model: Price(*map(Decimal, rates)) for model, rates in data[tier].items()}
            for tier in ("standard", "off_peak")
        }

    def _validate(self, model: str) -> None:
        if model not in self._prices["standard"]:
            raise ValueError(f"No Ollama Cloud price for model {model!r}")

    def endpoint(self, model: str) -> Endpoint:
        self._validate(model)
        if not self._api_key:
            raise ValueError("OLLAMA_API_KEY is required for model calls")
        return Endpoint(f"ollama_chat/{model}", self._api_base, self._api_key)

    def price(self, model: str, at: datetime) -> Price:
        self._validate(model)
        if at.utcoffset() is None:
            raise ValueError("Pricing requires a timezone-aware timestamp")
        utc = at.astimezone(UTC)
        if utc.weekday() >= 5 or not 12 <= utc.hour < 18:
            if model in self._prices["off_peak"]:
                return self._prices["off_peak"][model]
        return self._prices["standard"][model]
