# M1 — Model selection (Ollama Cloud, τ²-bench retail)

Run on 2026-12-13 (Sunday, so DeepSeek used its off-peak rate). Release
`consenttrace@v1-selection-20261213T143257Z`. Each agent ran the same 10 retail tasks
(`0,1,2,3,4,6,7,8,10,11`), one trial each, seed 42, temperature 0. `glm-5.3-flash` played
both the customer simulator and the judge. Costs come from the pinned Ollama Cloud price
table (`src/consenttrace/adapters/ollama/prices.json`). Ollama does not report cached
tokens, so input cost is an upper bound.

Regenerate the table with
`uv run --no-env-file consenttrace report runs/v1-selection-20261213T143257Z/*/`.

| Agent | Simulations | Failures | Mean reward | Pass rate | p50 (s) | p95 (s) | Agent input/task | Agent cached/task | Agent output/task | $ agent/task | $ harness/task | $ total | Tool errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| deepseek-v4.1-flash | 10 | 0 | 1.000 | 100.0% | 24.98 | 30.72 | 75492.5 | 0.0 | 3009.8 | 0.01312976 | 0.00230862 | 0.15438380 | 0.0% |
| gemma4:31b | 10 | 0 | 0.700 | 70.0% | 18.14 | 20.87 | 97898.7 | 0.0 | 1218.4 | 0.01419318 | 0.00294140 | 0.17134578 | 0.0% |
| gpt-oss:20b | 10 | 0 | 0.900 | 90.0% | 31.50 | 47.52 | 97563.8 | 0.0 | 2486.4 | 0.00757539 | 0.00342092 | 0.10996311 | 1.4% |
| nemotron-3-super | 10 | 1 | 0.700 | 70.0% | 43.70 | 73.10 | 167513.9 | 0.0 | 7587.9 | 0.00706545 | 0.00404334 | 0.11108784 | 0.0% |

## Decision

- **Primary agent: `deepseek-v4.1-flash`.** It solved all 10 tasks at $0.013 per task for
  the agent, with p95 latency of 31 s and no tool errors.
- **Second agent: `gemma4:31b`.** The plan picks the weakest model that still calls tools
  correctly. It reached reward 0.70 with no tool errors and all 11 of its write actions
  correct across the 10 tasks, and it comes from a different model family. `nemotron-3-super` also reached
  0.70, but it had an infrastructure failure and the slowest runs, with a 167k-token
  context per task.
- **Customer simulator and judge: `glm-5.3-flash`.** When the agent asks for confirmation,
  the customer often answers loosely, for example *"Yeah, one moment — let me double-check
  everything here…"* or *"Yeah, let me double-check that… okay so — keyboard goes
  from…"*. This is realistic and is exactly the ambiguity the M2 consent auditor must
  classify.

## Harness finding: judge returned empty output, so whole simulations re-ran

Two runs failed inside τ²-bench's NL-assertion judge
(`tau2/evaluator/evaluator_nl_assertions.py:123`, `json.loads(assistant_message.content)`).
In both, `glm-5.3-flash` returned empty content and the parse raised `JSONDecodeError`:

- `v1-pilot-fixed`, task 2: one failed attempt, then a successful re-run.
- This selection, task 4 with `nemotron-3-super`: the task failed after 4 attempts.

τ²-bench handles the error by re-running the whole simulation, agent included. The repeats
cost extra tokens, and the agent repeated mutating tool calls in a fresh environment. In
Sentry, the root `invoke_agent` span has `status=error` and `error.type=JSONDecodeError`,
and the failing `harness.judge` span is marked as an error. For M2: retry only the judge
call on empty or invalid JSON, and tag attempts so that failed attempts stay out of the
consent statistics.
