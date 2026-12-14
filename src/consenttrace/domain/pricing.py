"""USD prices per million tokens and exact charges per request."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Usage:
    """Input includes cache reads. Output includes reasoning."""

    input: int
    output: int
    cached_input: int = 0
    reasoning: int = 0

    def __post_init__(self) -> None:
        if any(
            type(n) is not int or n < 0
            for n in (self.input, self.output, self.cached_input, self.reasoning)
        ):
            raise ValueError("Token counts must be non-negative integers")
        if self.cached_input > self.input or self.reasoning > self.output:
            raise ValueError("Token subsets cannot exceed their totals")

    @property
    def total(self) -> int:
        return self.input + self.output


@dataclass(frozen=True)
class _Amounts:
    input: Decimal
    cached_input: Decimal
    output: Decimal

    def __post_init__(self) -> None:
        for amount in (self.input, self.cached_input, self.output):
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
                raise ValueError("Amounts must be finite non-negative decimals")


@dataclass(frozen=True)
class Price(_Amounts):
    """Rates per million tokens for each billing category."""


@dataclass(frozen=True)
class Cost(_Amounts):
    """Disjoint charges. Input covers only uncached tokens."""

    @property
    def total_input(self) -> Decimal:
        return self.input + self.cached_input

    @property
    def total(self) -> Decimal:
        return self.total_input + self.output


def cost(usage: Usage, price: Price) -> Cost:
    return Cost(
        (usage.input - usage.cached_input) * price.input / 1_000_000,
        usage.cached_input * price.cached_input / 1_000_000,
        usage.output * price.output / 1_000_000,
    )
