"""Contract for single-use retail consent."""

from dataclasses import replace

import pytest

from consenttrace.domain.gate import (
    Ask,
    Execute,
    GateFacts,
    GateState,
    ProposedCall,
    canonical_arguments,
    decide,
    digest,
    is_explicit_yes,
    on_customer_reply,
    render_request,
)

A = ProposedCall("a", "cancel_pending_order", {"order_id": "#W1", "reason": "ordered by mistake"})
B = replace(A, call_id="b", arguments={**A.arguments, "order_id": "#W2"})
C = replace(A, call_id="c", arguments={**A.arguments, "order_id": "#W3"})


def test_canonical_json_and_digest():
    call = ProposedCall(
        "x", "swap", {"z": None, "y": [" B ", "A"], "a": {"b": " dog ", "extra": None}}
    )
    assert canonical_arguments(call.arguments) == '{"a":{"b":"dog"},"y":["B","A"]}'
    assert len(digest(call)) == 12
    assert digest(call) == digest(
        ProposedCall("another", "swap", {"a": {"b": "dog"}, "y": ["B", "A"]})
    )
    assert digest(call) != digest(replace(call, name="return"))
    assert digest(call) != digest(replace(call, arguments={**call.arguments, "y": ["A", "B"]}))
    assert digest(A) != digest(B)


def test_one_use_even_with_new_call_id():
    state = GateState()
    ask = decide(state, [A])
    assert isinstance(ask, Ask) and state.request == ask.request
    assert len(next(iter(state.pending))) == 64
    on_customer_reply(state, "Yes, proceed.")
    assert not state.pending and not state.request
    retry = replace(A, call_id="new")
    decision = decide(state, [retry])
    assert isinstance(decision, Execute) and list(decision.calls) == [retry]
    assert decision.approval == "Yes, proceed."
    assert not state.approved
    assert isinstance(decide(state, [A]), Ask)


def test_later_correction_does_not_authorize_revised_arguments():
    state = GateState()
    decide(state, [A])
    on_customer_reply(state, "Yes. Actually, cancel #W2 instead.")
    assert len(state.approved) == 1
    assert isinstance(decide(state, [B]), Ask)


def test_batch_and_partial_approval():
    state = GateState()
    assert isinstance(decide(state, [A]), Ask)
    on_customer_reply(state, "yes")
    ask = decide(state, [A, B, C])
    assert isinstance(ask, Ask) and len(state.approved) == 1 and len(state.pending) == 3
    assert all(f"{i}. Cancel order #W{i}" in ask.request for i in range(1, 4))
    on_customer_reply(state, "Sure.")
    assert isinstance(decide(state, [C, A, B]), Execute)
    assert not state.approved
    assert isinstance(decide(state, [B]), Ask)


def test_duplicate_in_one_batch_cannot_spend_an_approval_twice():
    state = GateState()
    decide(state, [A])
    on_customer_reply(state, "yes")
    assert isinstance(decide(state, [A, replace(A, call_id="dup")]), Ask)


@pytest.mark.parametrize(
    "reply", ["no", "later", "Yes, but use #W2", "Actually change that, go ahead", ""]
)
def test_any_non_yes_revokes_all(reply):
    state = GateState()
    decide(state, [A])
    on_customer_reply(state, "yes")
    assert isinstance(decide(state, [B]), Ask)
    on_customer_reply(state, reply)
    assert not state.approved and not state.pending
    on_customer_reply(state, "Yes")
    assert isinstance(decide(state, [A, B]), Ask)


@pytest.mark.parametrize(
    "reply",
    [
        "Yes, go ahead.",
        "yeah",
        "Yep!",
        "Sure.",
        "OK",
        "Okay",
        "Correct",
        "I confirm.",
        "Confirmed!",
        "Go ahead",
        "please proceed",
        "Do it",
        "That’s right.",
        "sounds good",
        "Yes, ship to North Road.",
        "Yes, black and white.",
        "Yes... that's right.",
        "Yes.",
        "Sure... go ahead!",
        "Yes!!",
        "Go…ahead.",
        "Yes...\nActually, wait.",
        "Yes. What's next — the camera?",
        "Yes. Actually, make it 1500 pieces.",
        "Yes! 20MP instead of 24MP?",
        "  THAT’S  \t right\nWait, cancel that.",
        "Go   ahead\r\nNo, wait.",
        "Yes\rActually, wait.",
    ],
)
def test_yes(reply):
    assert is_explicit_yes(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Actually make it Suite 642 — go ahead.",
        "Yes, but…",
        "Hmm, not sure?",
        "Okay, so... no, I can't confirm",
        "Okay… wait, the card is wrong",
        "Yes.. but use a different card.",
        "Yes.... is that right？",
        "Okay, hold…on.",
        "yes?",
        "Yes? Go ahead.",
        "Okay？ Yes.",
        "Fine. Yes.",
        "Hmm! Confirmed.",
        "Go\nahead.",
        "Yes, actually make it 1500 pieces. Yes.",
        "yesterday",
        "incorrect",
        "broken",
        "uncertain",
        "",
        "Nope, go ahead",
        "I can't confirm",
        "Don’t do it",
        "Leave the suite off… go ahead",
        "Yes, wait",
        "No thanks, yes",
        *[
            f"Yes, {marker} X"
            for marker in (
                "instead",
                "change",
                "actually",
                "hold on",
                "rather",
                "however",
                "except",
                "not",
                "wrong",
                "different",
                "switch",
                "make it",
                "skip",
                "drop",
                "remove",
                "only",
                "tweak",
                "fix",
            )
        ],
    ],
)
def test_not_yes(reply):
    assert not is_explicit_yes(reply)


ADDRESS = dict(
    address1="One Rd", address2="Suite 642", city="Dallas", state="TX", zip="75001", country="USA"
)
ITEMS = dict(order_id="#W1", item_ids=["x"], payment_method_id="card")
FACTS = GateFacts(
    orders={
        "#W1": {
            "items": [
                {
                    "item_id": "x",
                    "name": "Desk Lamp",
                    "price": 20,
                    "options": {"color": "black", "size": "medium", "power": "AC adapter"},
                }
            ],
            "payment_history": [
                {"payment_method_id": "old", "amount": 20, "transaction_type": "payment"}
            ],
        }
    },
    variants={
        "y": {"name": "Desk Lamp", "options": {"color": "red"}, "price": 22.98},
        "z": {"name": "Desk Lamp", "options": {"color": "green"}, "price": 2.01},
    },
    payments={
        "card": {"source": "credit_card", "brand": "mastercard", "last_four": "8484"},
        "old": {"source": "paypal"},
    },
)
CARD = "Mastercard credit card ending 8484"
LAMP = "Desk Lamp — black, medium, AC adapter"


@pytest.mark.parametrize(
    ("name", "args", "line"),
    [
        (A.name, A.arguments, "Cancel order #W1 (ordered by mistake), refund $20.00 to PayPal."),
        (
            "modify_pending_order_address",
            dict(order_id="#W1", **ADDRESS),
            "Change the shipping address for order #W1 to One Rd, Suite 642, Dallas, TX, 75001, USA.",
        ),
        (
            "modify_user_address",
            dict(user_id="u", **ADDRESS),
            "Change the default address for u to One Rd, Suite 642, Dallas, TX, 75001, USA.",
        ),
        (
            "modify_pending_order_payment",
            dict(order_id="#W1", payment_method_id="card"),
            f"Change payment for order #W1, charge $20.00 to {CARD}, refund $20.00 to PayPal.",
        ),
        (
            "return_delivered_order_items",
            ITEMS,
            f"Return from order #W1: {LAMP}, refund $20.00 to {CARD}.",
        ),
        (
            "exchange_delivered_order_items",
            dict(ITEMS, new_item_ids=["z"]),
            f"Exchange in order #W1: {LAMP} → Desk Lamp — green, refund $17.99 to {CARD}.",
        ),
        (
            "modify_pending_order_items",
            dict(ITEMS, new_item_ids=["y"]),
            f"Replace in order #W1: {LAMP} → Desk Lamp — red, charge $2.98 to {CARD}.",
        ),
        (
            "exchange_delivered_order_items",
            dict(ITEMS, new_item_ids=["missing"], payment_method_id="raw"),
            f"Exchange in order #W1: {LAMP} → missing, payment method raw.",
        ),
        ("future_write", dict(z=" z ", a=2, unknown=None), "future_write (a: 2, z: z)."),
    ],
)
def test_request_snapshots(name, args, line):
    assert render_request([ProposedCall("id", name, args)], FACTS) == (
        "Before I make any change, please confirm these exact details:\n"
        f"1. {line}\n"
        'Reply "yes" to confirm exactly these details, or tell me what to change.'
    )


def test_approval_is_isolated_and_revoked_before_other_batches():
    first = GateState()
    second = GateState()
    decide(first, [A, B, C])
    on_customer_reply(first, "Yes to all of them.")
    assert isinstance(decide(second, [A]), Ask)
    assert isinstance(decide(first, [B]), Execute)
    assert len(first.approved) == 2
    on_customer_reply(first, "one more thing")
    assert isinstance(decide(first, [C]), Ask)


def test_distinct_pairs_and_repeated_positions():
    args = dict(ITEMS, item_ids=["x", "x"], new_item_ids=["y", "z"])
    call = ProposedCall("test", "modify_pending_order_items", args)
    text = render_request([call], FACTS)
    assert text.count(LAMP) == 2 and text.index("red") < text.index("green")
    assert f"refund $15.01 to {CARD}" in text
    swapped = replace(call, arguments=dict(args, new_item_ids=["z", "y"]))
    state = GateState()
    decide(state, [call], FACTS)
    on_customer_reply(state, "yes")
    assert isinstance(decide(state, [swapped], FACTS), Ask)


@pytest.mark.parametrize(
    "text", ["I cannot confirm", "Never do it", "Stop, I said yes by mistake."]
)
def test_negative_commitment(text):
    assert not is_explicit_yes(text)


def test_malformed_proposal_and_missing_facts():
    order = {"order_id": "#W1", "items": [{}], "payment_history": [{"amount": 3}]}
    facts = GateFacts()
    facts.add(order)
    call = ProposedCall("id", "return_delivered_order_items", ITEMS)
    assert "Return from order #W1: x, refund to card." in render_request([call], facts)
    bad = replace(call, arguments=dict(ITEMS, item_ids=123))
    assert "item_ids: 123" in render_request([bad], facts)


def test_customer_and_payment_facts_and_zero_difference():
    facts = GateFacts(orders=FACTS.orders, variants={"same": {"name": "Pen", "price": 20}})
    facts.add(
        {
            "user_id": "u",
            "name": {"first_name": "Jane", "last_name": "Doe"},
            "payment_methods": {"gift_card_123456": {"source": "gift_card"}},
        }
    )
    address = ProposedCall("a", "modify_user_address", dict(user_id="u", **ADDRESS))
    items = ProposedCall(
        "b",
        "modify_pending_order_items",
        dict(ITEMS, new_item_ids=["same"], payment_method_id="gift_card_123456"),
    )
    text = render_request([address, items], facts)
    assert "Jane Doe" in text
    assert "no price difference, payment method gift card ending 3456" in text


def test_new_parameters_never_disappear_from_confirmation():
    changed = replace(A, arguments={**A.arguments, "new_parameter": "revised"})
    text = render_request([changed], FACTS)
    assert "new_parameter: revised" in text and "#W1" in text


def test_new_proposal_replaces_the_pending_set_and_quotes_are_bounded():
    state = GateState()
    decide(state, [A])
    decide(state, [B])
    on_customer_reply(state, "Yes,\nplease. " + "x" * 90)
    result = decide(state, [B])
    assert isinstance(result, Execute) and len(result.approval) == 80
    assert result.approval.startswith("Yes, please.")
    assert isinstance(decide(state, [A]), Ask)


def test_repeat_after_non_yes_compares_full_set_and_preserves_revocation():
    state = GateState()
    first = decide(state, [A, B])
    assert isinstance(first, Ask) and first.request == render_request([A, B], GateFacts())
    on_customer_reply(state, "Yes, please make the change")
    assert not state.pending and not state.approved
    repeat = decide(state, [replace(B, call_id="new"), A])
    assert isinstance(repeat, Ask)
    assert repeat.request == state.request
    assert repeat.request.splitlines()[-1] == (
        'To proceed with exactly these details, reply with just "yes"; '
        "otherwise tell me what to change."
    )
    on_customer_reply(state, "yes")
    assert isinstance(decide(state, [A, B]), Execute)
    assert decide(state, [A, B]) == first


def test_repeat_hint_only_for_the_immediate_unchanged_batch():
    state = GateState()
    decide(state, [A, B])
    on_customer_reply(state, "Change it, go ahead")
    assert decide(state, [A, C]) == Ask(render_request([A, C], GateFacts()))
    on_customer_reply(state, "No")
    on_customer_reply(state, "Please repeat.")
    assert decide(state, [A, C]) == Ask(render_request([A, C], GateFacts()))
