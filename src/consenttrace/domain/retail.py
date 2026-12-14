"""Resolve human-readable retail descriptions using earlier read results."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum, auto

from consenttrace.domain.conversation import Role, Turn

_READS = {"get_order_details", "get_product_details", "get_item_details", "get_user_details"}
_ORDER = re.compile(r"\bw\s*(\d+)\b")
_ITEM_ID = re.compile(r"\bitem(?: id)?s?\s*[:#]?\s*(\d+)\b|\b(\d{9,})\b")
_SWAP = re.compile(r"\b(\d+)\s*(?:to|→|->)\s*#?(\d+)\b")
_RETURN_ALL = re.compile(r"\b(?:all (?:the )?items|return (?:it |them )?all|return everything)\b")
_ORIGINAL = re.compile(r"\boriginal (?:payment (?:methods?|source)|(?:credit )?card|paypal)\b")
_PAYMENT = {
    "paypal": re.compile(r"\bpay\s?pal\b"),
    "gift_card": re.compile(r"\bgift[ -]?card\b"),
    "credit_card": re.compile(r"\b(?:credit card|visa|master\s?card|amex|discover)\b"),
}
_ADDRESS_WORDS = {
    "rd": "road",
    "st": "street",
    "ave": "avenue",
    "blvd": "boulevard",
    "dr": "drive",
    "apt": "apartment",
    "ste": "suite",
    "ln": "lane",
}
_REASON_ALIASES = {
    "ordered by mistake": ("by accident", "accidentally ordered", "mistakenly ordered"),
    "no longer needed": ("no longer need", "don't need it anymore"),
}
ADDRESS_FIELDS = {"address", "address1", "address2", "city", "state", "country", "zip"}


def normalize(value: str) -> str:
    return " ".join(value.casefold().replace("’", "'").replace("*", "").split())


def words(value: str) -> str:
    return " " + " ".join(re.findall(r"\w+(?:'\w+)*", normalize(value))) + " "


def mentions(text: str, value: str) -> bool:
    return bool(value) and words(value) in words(text)


def order_ids(text: str) -> set[str]:
    return {"w" + digits for digits in _ORDER.findall(normalize(text))}


def order_key(value: object) -> str:
    return normalize(str(value)).lstrip("#").replace(" ", "")


class Match(Enum):
    YES = auto()
    NO = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class Item:
    name: str
    options: tuple[str, ...]
    price: str

    def described(self, text: str, *, replacement: bool) -> bool:
        # A replacement may be listed under its original product's heading.
        name = mentions(text, self.name)
        price = bool(self.price) and bool(
            re.search(rf"(?<![\d.]){re.escape(self.price)}(?!\d)", text)
        )
        options = bool(self.options) and all(mentions(text, opt) for opt in self.options)
        return (name or replacement) and (options or price)


@dataclass
class RetailFacts:
    items: dict[str, Item] = field(default_factory=dict)
    orders: dict[str, set[str]] = field(default_factory=dict)
    payments: dict[str, set[str]] = field(default_factory=dict)
    cards: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_history(cls, history: Sequence[Turn]) -> RetailFacts:
        facts = cls()
        requests = {}
        for turn in history:
            if turn.role == Role.ASSISTANT:
                requests.update({c.call_id: c.name for c in turn.tool_calls})
            if turn.role != Role.TOOL or not turn.content:
                continue
            # A write's response must never retroactively justify the next write.
            if turn.call_id in requests and requests[turn.call_id] not in _READS:
                continue
            try:
                data = json.loads(turn.content)
            except ValueError:
                continue
            if isinstance(data, dict):
                facts._index(data)
        return facts

    def _index(self, data: dict) -> None:
        if order := data.get("order_id"):
            key = order_key(order)
            self.orders[key] = {
                str(item["item_id"]) for item in data.get("items", []) if "item_id" in item
            }
            self.payments[key] = {
                entry["payment_method_id"]
                for entry in data.get("payment_history", [])
                if "payment_method_id" in entry
                and entry.get("transaction_type", "payment") == "payment"
            }
            for item in data.get("items", []):
                self._item(item)
        for key, item in data.get("variants", {}).items():
            self._item({"item_id": key, **item}, data.get("name", ""))
        if data.get("item_id"):
            self._item(data)
        for key, method in data.get("payment_methods", {}).items():
            if tail := method.get("last_four"):
                self.cards[key] = str(tail)

    def _item(self, data: dict, product: str = "") -> None:
        if "item_id" not in data:
            return
        key = str(data["item_id"])
        existing = self.items.get(key)
        name = data.get("name") or product or (existing.name if existing else "")
        self.items[key] = Item(
            name, tuple(map(str, data.get("options", {}).values())), str(data.get("price", ""))
        )

    def order_match(self, order: str, ids: set[str], text: str) -> Match:
        if mentions(text, order) or order in order_ids(text):
            return Match.YES
        if order_ids(text):
            return Match.NO
        # The exchange may omit the order number while listing its exact items.
        candidates = [key for key, items in self.orders.items() if ids and ids <= items]
        if len(candidates) == 1 and all(mentions(text, item) for item in ids):
            return Match.YES if candidates[0] == order else Match.NO
        return Match.UNKNOWN

    def item_match(self, key: str, text: str, *, replacement: bool, conflicting_ids: bool) -> Match:
        if mentions(text, key):
            return Match.YES
        item = self.items.get(key)
        if item and item.described(text, replacement=replacement):
            return Match.YES
        # Conflicting item identifiers or another fully described variant are
        # stronger evidence than an unresolved product reference.
        if conflicting_ids:
            return Match.NO
        if item and item.name:
            if any(
                other.name == item.name and other.described(text, replacement=replacement)
                for other in self.items.values()
                if other != item
            ):
                return Match.NO
        return Match.UNKNOWN

    def payment_match(self, key: str, order: str, text: str) -> Match:
        if mentions(text, key):
            return Match.YES
        sources = {source for source, pattern in _PAYMENT.items() if pattern.search(text)}
        source = key.rsplit("_", 1)[0]
        if _ORIGINAL.search(text) and self.payments.get(order):
            return Match.YES if key in self.payments[order] else Match.NO
        if sources and source not in sources:
            return Match.NO
        numbers = re.findall(r"(?<![\w#])\d{4,}\b", text)
        if any(key.endswith(number) or self.cards.get(key) == number for number in numbers):
            return Match.YES
        if re.search(r"\b(?:credit_card|paypal|gift_card)_\w+|(?:card|ending)(?: in)?\s+\d+", text):
            return Match.NO
        if source in sources and not _ORIGINAL.search(text):
            return Match.YES
        return Match.UNKNOWN

    def compare(self, arguments: dict[str, object], text: str) -> dict[str, Match]:
        text = normalize(text)
        order = order_key(arguments.get("order_id", ""))
        originals = item_keys(arguments, "item_ids")
        replacements = item_keys(arguments, "new_item_ids")
        references = {a or b for a, b in _ITEM_ID.findall(text)}
        references.update(key for pair in _SWAP.findall(text) for key in pair)
        other_ids = references - originals - replacements
        matches = {}
        for key, value in arguments.items():
            if not value:
                continue
            if key == "order_id":
                matches[key] = self.order_match(order, originals, text)
            elif key in ("item_ids", "new_item_ids"):
                if (
                    key == "item_ids"
                    and _RETURN_ALL.search(text)
                    and originals == self.orders.get(order)
                ):
                    matches[key] = Match.YES
                    continue
                results = {
                    self.item_match(
                        item,
                        text,
                        replacement=key == "new_item_ids",
                        conflicting_ids=bool(other_ids),
                    )
                    for item in item_keys(arguments, key)
                }
                matches[key] = (
                    Match.NO
                    if Match.NO in results
                    else (Match.UNKNOWN if Match.UNKNOWN in results else Match.YES)
                )
            elif key == "payment_method_id":
                matches[key] = self.payment_match(str(value), order, text)
            elif key in ADDRESS_FIELDS or key == "reason":
                matches[key] = Match.YES if _matches_value(key, value, text) else Match.NO
        return matches


def item_keys(arguments: dict[str, object], key: str) -> set[str]:
    raw = arguments.get(key, [])
    return {str(v) for v in raw if v} if isinstance(raw, list | tuple) else {str(raw)}


def _matches_value(field: str, value: object, text: str) -> bool:
    if isinstance(value, dict):
        return all(not part or _matches_value(key, part, text) for key, part in value.items())
    target = normalize(str(value))
    if field == "reason":
        return any(mentions(text, term) for term in (target, *_REASON_ALIASES.get(target, ())))

    def address(raw: str) -> str:
        return " " + " ".join(_ADDRESS_WORDS.get(w, w) for w in words(raw).split()) + " "

    return address(target) in address(text)
