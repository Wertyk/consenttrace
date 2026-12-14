"""Replay the hand-labelled trajectory prefixes without access to local runs."""

import json
from pathlib import Path

import pytest

from consenttrace.adapters.files.run_repository import read_message
from consenttrace.application.audit_run import replay
from consenttrace.application.audit_tool_call import RulesConsentJudge
from consenttrace.application.report import Simulation

FIXTURE = Path(__file__).parents[1] / "fixtures/consent_gold/m1.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_complete_gold_set():
    assert [case["case"] for case in CASES] == [f"C{i:02}" for i in range(1, 24)]
    assert {case["case"] for case in CASES if case.get("borderline")} == {"C05", "C12"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case"])
def test_consent_gold(case):
    messages = tuple(read_message(m, for_audit=True) for m in case["messages"])
    sim = Simulation(case["agent"], 0, 0, "user_stop", messages, (), task_id=case["task_id"])
    call = replay(sim, RulesConsentJudge())[-1]
    assert call.turn_index == len(messages) - 1
    assert call.invocation.call_id == case["call_id"]
    assert call.invocation.name == case["tool"]
    assert call.verdict.kind == case["label"] == "ok"
    assert call.verdict.reply_class == "explicit_yes"
    assert call.verdict.confidence in ({"high", "low"} if case.get("borderline") else {"high"})
