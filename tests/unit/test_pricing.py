from datetime import UTC, datetime
from decimal import Decimal

import pytest

from consenttrace.adapters.ollama.catalog import OllamaCatalog
from consenttrace.adapters.tau2.usage import read_usage
from consenttrace.domain.pricing import Cost, Price, Usage, cost

MODEL = "deepseek-v4.1-flash"


def test_exact_cost_and_token_subsets():
    usage = Usage(input=10_000, cached_input=9_000, output=500, reasoning=100)
    price = Price(Decimal("0.30"), Decimal("0.006"), Decimal("1.20"))
    charge = cost(usage, price)
    assert usage.total == 10_500
    assert charge == Cost(Decimal("0.0003"), Decimal("0.000054"), Decimal("0.0006"))
    assert charge.total == Decimal("0.000954")
    assert cost(Usage(0, 0), price).total == Decimal(0)


@pytest.mark.parametrize(
    "values", [(-1, 0, 0, 0), (1, -1, 0, 0), (1, 2, 2, 0), (2, 1, 0, 2), (1, 0, -1, 0)]
)
def test_invalid_usage(values):
    with pytest.raises(ValueError):
        Usage(*values)


@pytest.mark.parametrize("amount", ["-1", "NaN", "Infinity"])
def test_invalid_money(amount):
    for cls in (Cost, Price):
        with pytest.raises(ValueError):
            cls(Decimal("1"), Decimal(amount), Decimal("0"))


@pytest.mark.parametrize(
    ("stamp", "rate"),
    [
        ("2026-12-11T11:59:59Z", "0.15"),
        ("2026-12-11T12:00:00Z", "0.30"),
        ("2026-12-11T20:59:59+03:00", "0.30"),
        ("2026-12-11T18:00:00Z", "0.15"),
        ("2026-12-12T14:00:00Z", "0.15"),
        ("2026-12-13T14:00:00Z", "0.15"),
        ("2026-12-14T16:00:00Z", "0.30"),
    ],
)
def test_utc_rates(stamp, rate):
    catalog = OllamaCatalog()
    at = datetime.fromisoformat(stamp)
    assert catalog.price(MODEL, at).input == Decimal(rate)
    assert catalog.price("glm-5.3-flash", at).output == Decimal("0.50")


def test_catalog_key_is_private_and_unknown_models_fail():
    key = "test-private-key"
    catalog = OllamaCatalog(key, "https://provider.test/")
    endpoint = catalog.endpoint("gpt-oss:20b")
    assert endpoint.api_key == key and endpoint.api_base == "https://provider.test"
    assert endpoint.model == "ollama_chat/gpt-oss:20b"
    assert key not in str((catalog, endpoint))
    with pytest.raises(ValueError, match="No Ollama Cloud price"):
        catalog.endpoint("unknown")
    with pytest.raises(ValueError, match="No Ollama Cloud price"):
        catalog.price("unknown", datetime.now(UTC))
    with pytest.raises(ValueError, match="timezone-aware"):
        catalog.price(MODEL, datetime(2026, 12, 12))


@pytest.mark.parametrize(
    ("details", "output"),
    [
        ({"completion_tokens_details": {"reasoning_tokens": 2}}, 5),
        ({"reasoning_tokens": 2, "total_tokens": 15}, 5),
        ({"reasoning_tokens": 2, "total_tokens": 17}, 7),
        ({"reasoning_tokens": 2}, 7),
    ],
)
def test_reasoning_is_counted_once(details, output):
    usage = read_usage({"prompt_tokens": 10, "completion_tokens": 5, **details})
    assert usage == Usage(input=10, output=output, reasoning=2)
