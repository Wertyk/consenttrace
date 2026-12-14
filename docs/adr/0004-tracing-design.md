# ADR 0004 — Trace retail simulations at the τ²-bench boundaries

Accepted on 2026-12-13.

## Decision

Run the text benchmark in the CLI process via `TextRunConfig` and
`tau2.runner.run_domain`. Use the Git revision from [ADR 0002](0002-versions.md).
The wheel omits the retail database, tasks, splits, policy and English language
pack. `make tau2-data` extracts the pinned GitHub tree into `.tau2-data/`,
reusing uv's exact Git checkout when available. The runner sets `TAU2_DATA_DIR`
before importing τ²-bench, which resolves these paths at import time.

[llm_utils.py](https://github.com/sierra-research/tau2-bench/blob/d922290/src/tau2/utils/llm_utils.py)
resets `litellm.success_callback` at import. This can prevent a callback-based
integration from closing its spans. Instrument `generate` and its imported
aliases in the text agent, customer and both evaluators. Disable
`LiteLLMIntegration` and `OpenAIIntegration` explicitly. Default SDK integrations
are also off to keep automatic logging, HTTP and exception capture out of this
benchmark. Sample every trace and flush at CLI exit.

## Span contract

Follow [Sentry's Python 3.x manual instrumentation](https://docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation/).
Only the retail agent under test emits GenAI spans. In the first pilot, recording
both sides as agents repeated utterances in Transcript, inflated Agent Runs and
mixed benchmark overhead into model costs. Keep the simulator and judge in the
same trace waterfall as ordinary infrastructure spans.

Each retail span starts with `gen_ai.operation.name`, the matching `sentry.op`
(`gen_ai.<operation>`), `gen_ai.agent.name` and `gen_ai.provider.name=ollama`.
Agent and chat spans include `gen_ai.request.model` at start. Use the Cloud model
ID without LiteLLM's routing prefix. The SDK release is `consenttrace@<release>`.

| Span | Parent and lifetime | Other attributes |
|---|---|---|
| `invoke_agent retail-agent` | Root around `run_simulation`, including evaluation | Start with `gen_ai.conversation.id`, `tau2.task_id`, `tau2.trial`, `agent.model`, `user.model`, `consenttrace.release`. Finish with `tau2.simulation_id`, `tau2.reward`, `tau2.termination_reason`, `harness.cost_usd` and `harness.llm_calls`. |
| `chat <model>` | Root child for one retail generation | System instructions, input messages, tool definitions, response model, output messages, usage and USD cost |
| `execute_tool <name>` | Root child around a live retail `Environment.get_response` | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`, `tool.mutating`, `tool.requestor` |
| `harness.customer_turn` | Root child per `UserSimulator.generate_next_message` | `harness.role=customer`, `harness.model` |
| `harness.judge` | Root child around `evaluate_simulation` | `harness.role=judge`, `harness.model`, `harness.replayed_tool_calls` |
| `harness.llm_call` | Child of the customer turn or judge | `harness.role`, `harness.model`, `harness.usage.input_tokens`, `harness.usage.output_tokens`, `harness.cost_usd` |

Harness spans use their names as `sentry.op`. Fork the current scope and remove
the conversation ID while retaining the trace parent. Send no GenAI attributes,
prompts or replies on these spans. The root's harness cost summarizes the child
charges and must not be added to them again.

Serialize `gen_ai.input.messages` and `gen_ai.output.messages` as JSON arrays
of roles and typed parts. Link tool calls to replies by ID. Keep system prompts
in `gen_ai.system_instructions` so the first user message is available for
conversation titles. Send function schemas in `gen_ai.tool.definitions`.
Use the returned model ID in `gen_ai.response.model` when available.
The SDK's GenAI input and output collection is enabled. Manual attributes
contain benchmark dialogue, so restrict these runs to synthetic data.

The environment uses toolkit mutation metadata and conservatively treats
unknown tools as mutating. A failed tool often returns a normal `ToolMessage`
with `error=True`. Mark the span status as `error` with `error.type=ToolError`.
Exceptions use the exception class. Only an assistant request in the live
orchestrator's agent-to-environment step qualifies. During evaluation τ²-bench
replays writes on a fresh database with the original requestor. Let replay
execute and count it on the judge. It creates no tool span and must never
trigger a second consent check. The report counts trajectory replies only.

## Local Sentry 26.11.0

[Agent queries](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/insights/pages/agents/utils/query.tsx#L16-L30)
filter on `gen_ai.operation.type` for agents, tools and AI clients.
[Agent Activity](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/insights/pages/agents/utils/aiTraceNodes.tsx#L65-L100)
also recognizes the `gen_ai.` name prefix when type is missing.
[Conversations queries](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/ai_monitoring/conversation_query.py#L155-L165)
require both operation type and conversation ID. The harness satisfies none
of these selectors.

The [Conversations layout](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/explore/conversations/layout.tsx#L22-L39)
requires `performance-view` (already enabled in self-hosted) and
`gen-ai-conversations`. Enable only the missing organization flag.
[Registration](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/features/temporary.py#L528)
exposes it to the API. The [feature manager](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/features/manager.py#L329-L366)
consults handlers first, then `settings.SENTRY_FEATURES`. The self-hosted
distribution has no overriding entity handler for this FLAGPOLE feature.
[Agent Activity](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/performance/traceDetails/useTraceLayoutTabs.tsx#L93)
depends on AI spans. The [Timeline](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/insights/pages/agents/components/aiSpanTimeline.tsx#L340-L351)
recognizes [decide rows](https://github.com/getsentry/sentry/blob/26.11.0/static/app/views/insights/pages/agents/utils/evaluation.ts#L269-L279)
without another flag. On `make sentry-start`, compare the mounted configuration
hashes with the last successful start and restart only running Sentry readers
when the contents change.

## Isolation and model routing

Each invocation of `run_simulation` forks a Sentry isolation scope, calls
`new_trace()`, assigns a fresh UUID with `sentry_sdk.ai.set_conversation_id`
and starts the root with no parent. This also separates successive jobs on a
reused thread. Context variables track the active role, trial, harness totals and usage records.
The batch retry wrapper has the zero-based trial number before τ²-bench assigns it
to the result. `current_orchestrator` is set only during `Orchestrator.step`.
Install hooks once before starting workers and restore imported bindings on exit.
One benchmark configuration owns the process during a run.

LiteLLM 1.113.4 routes `ollama_chat/<id>` to `/api/chat`.
`litellm/main.py::_complete_ollama_chat` and
`llms/ollama/chat/transformation.py::OllamaChatConfig.validate_environment`
set the bearer Authorization header from `api_key`. The latter module drops
`tool_choice` and preserves native tool definitions. An offline HTTP test checks
the actual request. LiteLLM can also query `/api/show` for model metadata.
Set the NL assertion judge's imported model and arguments in
`evaluator_nl_assertions`. Independently configure the semantic
`COMMUNICATE` evaluator via `CommunicateScoring.judge`. Both use the selected
judge model, defaulting to the customer model.

Only the composition root reads settings. The catalog receives the key in memory
and excludes it from endpoint representations. τ²-bench prints configuration,
persists model arguments and can log generation kwargs. Store only public
arguments in its config. Add the key to the request arguments immediately before
LiteLLM completion, and replace provider exceptions with a class-only diagnostic
before τ²-bench can log them or save retry tracebacks. Keep verbose request logging
off. No subprocess arguments, model metadata or manual spans need credentials.

## Accounting and reporting

[The price snapshot](../../src/consenttrace/adapters/ollama/prices.json) records
the [Ollama Cloud rates](https://ollama.com/pricing) supplied on 2026-12-13.
Choose the rate at request start in UTC. Peak is Monday through Friday from
12:00 inclusive until 18:00 exclusive. Only models with an explicit discounted
rate use it outside that window. Reject unknown models before starting the batch.

Compute USD with Decimal. Multiply uncached input, cache reads and output
by their respective rates per million tokens, sum and divide by one million.
`gen_ai.usage.input_tokens` includes `cache_read.input_tokens`.
`gen_ai.usage.output_tokens` includes `reasoning.output_tokens`.
`gen_ai.usage.total_tokens` sums those two inclusive totals.
Assume reasoning costs the output rate. Treat completion details as included.
Add separately reported reasoning when the total confirms it is additional,
or when only a separate top-level counter is available without a total.
Ollama Cloud `/api/chat` did not report cache reads in this pilot. Charge all
input at the uncached rate as an upper estimate. Ollama's `eval_count` includes
thinking. LiteLLM 1.113.4 maps `message.thinking` to `reasoning_content` and
`eval_count` to `completion_tokens`. Never tokenize that text again. In the
pilot, 43 of 44 saved message responses contained reasoning text. All 44
reported total tokens equal to prompt plus completion with no cache or reasoning
breakdown. An offline HTTP fixture checks the mapping against LiteLLM.
Use the full response usage when available because τ²-bench reduces message
usage to prompt and completion counts.

Send numeric `gen_ai.cost.total_tokens`, `gen_ai.cost.input_tokens` (including
cache), `gen_ai.cost.cache_read.input_tokens` and `gen_ai.cost.output_tokens`.
Only convert Decimal to float at SDK and τ²-bench boundaries.

The checkpoint's `simulation.info.consenttrace_calls` stores the role, requested
model, UTC start and normalized usage for each returned generation, including
judges and retries. `consenttrace report` prices each record once. Token columns
and `$ agent/task` cover only the agent. `$ harness/task` covers the customer
and judge. `$ total` includes both across all trials. Roles remain distinct
even with one shared model. For the original pilot without role tags, match
ordered calls to the trajectory by usage and assign trailing calls to evaluation.
Plain τ²-bench checkpoints fall back to message usage and local message time.
That fallback cannot reconstruct judge calls or discarded attempts.

A task in the table is one task/trial pair. Count all trials, including abnormal
terminations. Failures are terminations other than user or agent stop.
Missing rewards count as zero. Pass means reward within 0.000001 of one.
Use τ²-bench duration in seconds, the median and an inclusive linearly
interpolated p95. Tool error rate is the fraction of tool replies marked as
errors, reported as zero when there are no tool replies.
