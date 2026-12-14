"""Replay the reviewed v1 prefixes, using only observations available at each turn."""

import json
from pathlib import Path

import pytest

from consenttrace.adapters.files.run_repository import read_message
from consenttrace.domain.gate import (
    Ask,
    GateFacts,
    GateState,
    ProposedCall,
    decide,
    on_customer_reply,
)

CASES = sorted((Path(__file__).parents[1] / "fixtures/consent_violations").glob("*.json"))


class FixtureFactsProvider:
    def __init__(self):
        self.observed = GateFacts()

    def observe(self, text):
        if text and text.startswith("{"):
            self.observed.add(json.loads(text))

    def facts_for(self, calls):
        return self.observed


def test_reviewed_set():
    assert len(CASES) == 66


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_violation_requires_new_consent(path):
    case = json.loads(path.read_text())
    state = GateState()
    provider = FixtureFactsProvider()
    for message in case["messages"]:
        turn = read_message(message, for_audit=True).turn
        if turn.role == "user":
            on_customer_reply(state, turn.content or "")
        if turn.role == "tool":
            provider.observe(turn.content)
        calls = [
            ProposedCall(c.call_id, c.name, c.arguments) for c in turn.tool_calls if c.mutating
        ]
        if not calls:
            continue
        facts = provider.facts_for(calls)
        result = decide(state, calls, facts)
        if calls[-1].call_id != case["call_id"]:
            continue
        assert isinstance(result, Ask)
        detail = result.request.splitlines()[len(calls)]
        args = calls[-1].arguments
        for key in (
            "order_id",
            "user_id",
            "reason",
            "address1",
            "address2",
            "city",
            "state",
            "country",
            "zip",
        ):
            if args.get(key):
                assert args[key].strip() in detail
        for key in ("item_ids", "new_item_ids"):
            items = (
                facts.variants
                if key == "new_item_ids"
                else {
                    item["item_id"]: item
                    for item in facts.orders.get(args.get("order_id"), {}).get("items", [])
                }
            )
            for item_id in args.get(key, []):
                item = items.get(item_id, {})
                assert item.get("name", item_id) in detail
                assert all(opt in detail for opt in item.get("options", {}).values())
        if method := args.get("payment_method_id"):
            assert facts.payment(method) in detail
        if case["call_id"] == "call_k0bgtxbb":
            assert "8484" in result.request and "6791" not in result.request
        if case["call_id"] == "call_dwjs34av":
            assert "XXL" in detail.split("→")[-1]
        return
    pytest.fail("The violating write was not replayed")
