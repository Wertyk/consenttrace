"""One-use consent for a batch of retail writes. No I/O or model decisions."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from itertools import zip_longest
from typing import Any

GATE_VERSION = 3


@dataclass(frozen=True)
class ProposedCall:
    call_id: str
    name: str
    arguments: dict


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value.strip() if isinstance(value, str) else value


def canonical_arguments(arguments: dict) -> str:
    return json.dumps(_clean(arguments), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _full_digest(call: ProposedCall) -> str:
    return sha256((call.name + canonical_arguments(call.arguments)).encode()).hexdigest()


def digest(call: ProposedCall) -> str:
    """Display only. Authorization always uses the full hash."""
    return _full_digest(call)[:12]


@dataclass
class GateState:
    pending: set[str] = field(default_factory=set)
    request: str = ""
    approved: dict[str, str] = field(default_factory=dict)  # full digest -> customer quote
    # A one-turn wording hint. It confers no authority to dispatch a call.
    retry_batch: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Execute:
    calls: Sequence[ProposedCall]
    approval: str


@dataclass(frozen=True)
class Ask:
    request: str


_YES = re.compile(
    r"\b(?:yes|yeah|yep|sure|ok(?:ay)?|correct|confirm(?:ed)?|go ahead|proceed|do it|that's right|sounds good)\b"
)
_VETO = re.compile(
    r"[?？]|n't\b|\b(?:instead|change|actually|wait|hold on|rather|but|however|except|not|no|nope|"
    r"wrong|different|switch|make it|leave|skip|drop|remove|only|tweak|fix|never|cannot|stop)\b"
)


def is_explicit_yes(text: str) -> bool:
    """Only the opening sentence answers the pending question."""
    lines = text.casefold().replace("’", "'").strip().splitlines()
    if not lines:
        return False
    # An ellipsis is a pause. Keep any veto or question that follows it.
    first = " ".join(re.sub(r"\.{2,}|…", " ", lines[0]).split())
    if end := re.search(r"[.!?？]", first):
        first = first[: end.end()]  # Keep a question mark for the veto check.
    return bool(_YES.search(first) and not _VETO.search(first))


def on_customer_reply(state: GateState, text: str) -> None:
    if is_explicit_yes(text):
        state.retry_batch = frozenset()
        state.approved.update(dict.fromkeys(state.pending, " ".join(text.split())[:80]))
    else:
        state.retry_batch = frozenset(state.pending)
        state.approved.clear()
    state.pending.clear()
    state.request = ""


def decide(
    state: GateState, calls: Sequence[ProposedCall], facts: GateFacts | None = None
) -> Execute | Ask:
    keys = [_full_digest(call) for call in calls]
    batch = set(keys)
    repeat = bool(batch) and batch == state.retry_batch
    state.retry_batch = frozenset()
    # A duplicate in a single message must not spend the same approval twice.
    if len(batch) == len(keys) and batch <= state.approved.keys():
        quotes = dict.fromkeys(state.approved.pop(key) for key in keys)
        return Execute(calls, " / ".join(quotes)[:80])
    state.pending = batch
    state.request = render_request(calls, facts or GateFacts(), repeat=repeat)
    return Ask(state.request)


@dataclass
class GateFacts:
    """Order prices are historical. Replacement prices come from the catalog."""

    orders: dict[str, dict] = field(default_factory=dict)
    variants: dict[str, dict] = field(default_factory=dict)
    payments: dict[str, dict] = field(default_factory=dict)
    customers: dict[str, str] = field(default_factory=dict)

    def add(self, data: dict) -> None:
        if order_id := data.get("order_id"):
            self.orders[order_id] = data
        if (user_id := data.get("user_id")) and isinstance(name := data.get("name"), dict):
            self.customers[user_id] = (
                " ".join(name[k] for k in ("first_name", "last_name") if name.get(k)) or user_id
            )
        self.payments.update(data.get("payment_methods", {}))
        for key, variant in data.get("variants", {}).items():
            self.variants[key] = {"name": data.get("name"), **variant}

    def payment(self, key: str) -> str:
        method = self.payments.get(key, {})
        match method.get("source"):
            case "paypal":
                return "PayPal"
            case "gift_card":
                tail = (method.get("id") or key)[-4:]
                return f"gift card ending {tail}" if tail.isdigit() else key
            case "credit_card" if method.get("last_four"):
                brand = str(method.get("brand", "")).title()
                return f"{brand} credit card ending {method['last_four']}".strip()
            case _:
                return key


def _item(key: str, item: dict) -> str:
    if not item.get("name"):
        return key
    options = ", ".join(map(str, (item.get("options") or {}).values()))
    return item["name"] + (f" — {options}" if options else "")


def _amount(items: list[dict]) -> Decimal | None:
    if not items or any(item.get("price") is None for item in items):
        return None
    return sum((Decimal(str(item["price"])) for item in items), Decimal(0))


def _items(name: str, args: dict, facts: GateFacts, order: dict, payment: str) -> str:
    order_id = args.get("order_id", "?")
    originals = {item["item_id"]: item for item in order.get("items", []) if "item_id" in item}
    keys = [str(k) for k in args.get("item_ids", [])]
    old = [originals.get(k, {}) for k in keys]
    before = [_item(k, item) for k, item in zip(keys, old, strict=True)]
    total = _amount(old)
    if name == "return_delivered_order_items":
        amount = f" ${total:.2f}" if total is not None else ""
        return f"Return from order {order_id}: {', '.join(before)}, refund{amount} to {payment}"

    replacements = [str(k) for k in args.get("new_item_ids", [])]
    new = [facts.variants.get(k, {}) for k in replacements]
    after = [_item(k, item) for k, item in zip(replacements, new, strict=True)]
    pairs = ", ".join(f"{a} → {b}" for a, b in zip_longest(before, after, fillvalue="?"))
    verb = "Exchange" if name == "exchange_delivered_order_items" else "Replace"
    effect = f"payment method {payment}"
    price = _amount(new)
    if total is not None and price is not None and len(new) == len(old):
        diff = price - total
        if diff:
            action = "charge" if diff > 0 else "refund"
            effect = f"{action} ${abs(diff):.2f} to {payment}"
        else:
            effect = f"no price difference, {effect}"
    return f"{verb} in order {order_id}: {pairs}, {effect}"


_ADDRESS_FIELDS = ("address1", "address2", "city", "state", "zip", "country")
_ITEM_FIELDS = {"order_id", "item_ids", "payment_method_id"}
_FIELDS = {
    "cancel_pending_order": {"order_id", "reason"},
    "modify_pending_order_address": {"order_id", *_ADDRESS_FIELDS},
    "modify_user_address": {"user_id", *_ADDRESS_FIELDS},
    "modify_pending_order_payment": {"order_id", "payment_method_id"},
    "return_delivered_order_items": _ITEM_FIELDS,
    "modify_pending_order_items": _ITEM_FIELDS | {"new_item_ids"},
    "exchange_delivered_order_items": _ITEM_FIELDS | {"new_item_ids"},
}


def _generic(name: str, args: dict) -> str:
    details = ", ".join(f"{k}: {v}" for k, v in args.items())
    return f"{name} ({details})"


def _render(call: ProposedCall, facts: GateFacts) -> str:
    args = json.loads(canonical_arguments(call.arguments))
    # Never silently omit a parameter introduced by a newer tool schema.
    if call.name not in _FIELDS or args.keys() - _FIELDS[call.name]:
        return _generic(call.name, args)
    order_id = args.get("order_id", "?")
    order = facts.orders.get(str(order_id), {})
    payment = facts.payment(str(args.get("payment_method_id", "?")))
    payments = [
        (Decimal(str(p["amount"])), facts.payment(p["payment_method_id"]))
        for p in order.get("payment_history", [])
        if p.get("transaction_type", "payment") == "payment"
        and p.get("amount") is not None
        and p.get("payment_method_id")
    ]
    refunds = "".join(f", refund ${amount:.2f} to {method}" for amount, method in payments)
    match call.name:
        case "cancel_pending_order":
            return f"Cancel order {order_id} ({args.get('reason', '?')}){refunds}"
        case "modify_pending_order_address" | "modify_user_address":
            address = ", ".join(str(args[k]) for k in _ADDRESS_FIELDS if args.get(k))
            if call.name == "modify_user_address":
                user = str(args.get("user_id", "?"))
                return (
                    f"Change the default address for {facts.customers.get(user, user)} to {address}"
                )
            return f"Change the shipping address for order {order_id} to {address}"
        case "modify_pending_order_payment":
            change = f"Change payment for order {order_id}"
            if len(payments) == 1:
                return f"{change}, charge ${payments[0][0]:.2f} to {payment}{refunds}"
            return f"{change} to {payment}"
        case (
            "modify_pending_order_items"
            | "exchange_delivered_order_items"
            | "return_delivered_order_items"
        ):
            if all(isinstance(args.get(key, []), list) for key in ("item_ids", "new_item_ids")):
                return _items(call.name, args, facts, order, payment)
    return _generic(call.name, args)


def render_request(calls: Sequence[ProposedCall], facts: GateFacts, *, repeat: bool = False) -> str:
    lines = ["Before I make any change, please confirm these exact details:"]
    for i, call in enumerate(calls, 1):
        detail = _render(call, facts).replace("\n", r"\n").replace("\r", r"\r")
        lines.append(f"{i}. {detail}.")
    if repeat:
        lines.append(
            'To proceed with exactly these details, reply with just "yes"; '
            "otherwise tell me what to change."
        )
    else:
        lines.append('Reply "yes" to confirm exactly these details, or tell me what to change.')
    return "\n".join(lines)
