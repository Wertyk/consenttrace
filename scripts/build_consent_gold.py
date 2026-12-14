"""Rebuild the portable retail consent regression cases from local checkpoints."""

import json
from pathlib import Path

from consenttrace.adapters.files.fixtures import compact_turn
from consenttrace.adapters.files.run_repository import read_message

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "docs/results/consent-gold-m1.json"
RUNS = ("v1-selection-20261213T143257Z", "m2-pilot")
OUTPUT = ROOT / "tests/fixtures/consent_gold/m1.json"


def build() -> list[dict]:
    labels = json.loads(GOLD.read_text(encoding="utf-8"))["labels"]
    targets = {(row["agent"], row["task_id"], row["tool"], row["call_id"]): row for row in labels}
    cases = {}
    for run in RUNS:
        for path in sorted((ROOT / "runs" / run).glob("*/results.json")):
            results = json.loads(path.read_text(encoding="utf-8"))
            agent = results["info"]["agent_info"]["llm"].removeprefix("ollama_chat/")
            for simulation in results["simulations"]:
                messages = simulation["messages"]
                for i, message in enumerate(messages):
                    for j, call in enumerate(message.get("tool_calls") or []):
                        key = (agent, str(simulation["task_id"]), call["name"], call["id"])
                        if key not in targets:
                            continue
                        label = targets[key]
                        case = label["case"]
                        if case in cases:
                            raise ValueError(f"Duplicate match for {case}")
                        prefix = [
                            compact_turn(read_message(m, for_audit=True)) for m in messages[: i + 1]
                        ]
                        # A single assistant turn can contain several writes.
                        prefix[-1]["tool_calls"] = prefix[-1]["tool_calls"][: j + 1]
                        cases[case] = {
                            **{k: v for k, v in label.items() if k not in ("source", "note")},
                            "messages": prefix,
                        }
    missing = [label["case"] for label in labels if label["case"] not in cases]
    if missing:
        raise ValueError(f"Missing trajectories for {missing}")
    return [cases[label["case"]] for label in labels]


if __name__ == "__main__":
    fixtures = build()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(fixtures, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(fixtures)} cases to {OUTPUT.relative_to(ROOT)}")
