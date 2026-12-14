# Credits

## Retail benchmark

[Sierra Research's τ²-bench](https://github.com/sierra-research/tau2-bench/tree/d92229001ad574251e4696545abcae1e74c3edaf)
provides the retail domain, database, policy, tools and tasks. ConsentTrace uses
commit `d92229001ad574251e4696545abcae1e74c3edaf`
([MIT](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/LICENSE),
copyright 2025 Sierra Research). [ADR-0002](docs/adr/0002-versions.md) explains the pin.

Victor Barres, Honghua Dong, Soham Ray, Xujie Si and Karthik Narasimhan (2025).
[τ²-Bench: Evaluating Conversational Agents in a Dual-Control Environment](https://arxiv.org/abs/2506.07982).
The citation comes from the pinned project's README.

## Tracing and Python libraries

The Python package versions and licenses below come from the installed distributions'
metadata and license files. The self-hosted license comes from the downloaded release.

| Project | Use | License |
|---|---|---|
| [Sentry Python SDK](https://github.com/getsentry/sentry-python) (`sentry-sdk` 3.1.0) | Agent Tracing and manual spans | MIT |
| [getsentry/self-hosted 26.11.0](https://github.com/getsentry/self-hosted/tree/26.11.0) | Local trace ingestion, storage and UI | [FSL-1.1-Apache-2.0](https://github.com/getsentry/self-hosted/blob/26.11.0/LICENSE.md) (Functional Source License 1.1, Apache 2.0 Future License) |
| [LiteLLM](https://github.com/BerriAI/litellm) 1.113.4 | Ollama model calls | MIT for the client used here. The enterprise directory has separate terms. |
| [pydantic](https://github.com/pydantic/pydantic) 2.14.4 | Data validation | MIT |
| [pydantic-settings](https://github.com/pydantic/pydantic-settings) 2.16.4 | Runtime configuration | MIT |
| [typer](https://github.com/fastapi/typer) 0.29.3 | Command line | MIT |
| [python-dotenv](https://github.com/theskumar/python-dotenv) 1.2.4 | Environment file parsing | BSD-3-Clause |

## Models via Ollama Cloud

| Model | Role |
|---|---|
| `deepseek-v4.1-flash` | Primary retail agent, with and without ConsentGate |
| `gemma4:31b` | Second retail agent, with and without ConsentGate |
| `glm-5.3-flash` | Customer simulator and τ²-bench reward judge |
| `mimo-v2.6-pro` | Independent consent judge for executed writes |
| `gpt-oss:20b` | Exploratory baseline agent outside the pre-registered comparison |

See the [model selection](docs/results/m1-model-selection.md),
[consent judge design](docs/adr/0007-llm-consent-judge.md) and
[exploratory run](docs/results/v1-consent-review.md). For model terms, see upstream.

## Research

[ADR-0008](docs/adr/0008-consent-gate.md) cites
[Loopjacking](https://arxiv.org/abs/2609.21081) (arXiv 2609.21081) for the risk
that an agent executes a different operation from the one a person approved.

Related work:

- **Approval and consent** — [Approve the Effect, Not the Tool Call](https://icml.cc/virtual/2026/67824),
  [Consent Integrity](https://arxiv.org/abs/2606.02668),
  [Shall We Approve?](https://arxiv.org/abs/2610.40753) and
  [I-HITL](https://arxiv.org/abs/2610.35835).
- **Policy checks and tool use** — [SABER](https://arxiv.org/abs/2512.07850),
  [Deterministic gates](https://huggingface.co/papers/2607.07405),
  [PolicyGuide](https://arxiv.org/abs/2608.19861) and
  [SpecAgent](https://arxiv.org/abs/2610.21463).
- **Trace analysis and replay** — [TraceTrial-Bench](https://arxiv.org/abs/2610.32285),
  [AgentDebugX](https://arxiv.org/abs/2607.18754),
  [AgentRx](https://arxiv.org/abs/2602.02475) and [DoVer](https://arxiv.org/abs/2509.10401).

## Video tools

The demo video was recorded and exported with
[OpenScreen](https://github.com/getopenscreen/openscreen) (MIT) and narrated with
[Phonon via Ollama](https://ollama.com/library/phonon) (`phonon:en`, Apache 2.0).
