# ADR 0002 — Run the pinned retail benchmark on Python 3.15

Accepted on 2026-12-13.

## Decision

Use option A. Pin the interpreter to CPython 3.15.2 and lock LiteLLM 1.113.4,
sentry-sdk 3.1.0 and Sierra τ²-bench 2.0.0 at
[`d92229001ad574251e4696545abcae1e74c3edaf`](https://github.com/sierra-research/tau2-bench/tree/d92229001ad574251e4696545abcae1e74c3edaf).
The PyPI distribution named `tau2` belongs to a different project. Keep the Git source
in `tool.uv.sources` and install with uv so this mapping is honored.

The [upstream metadata](https://github.com/sierra-research/tau2-bench/blob/d922290/pyproject.toml)
requires Python `>=3.12,<3.14` and LiteLLM `>=1.80.15,<1.82.7`.
The static uv metadata mirrors the base dependencies and drops only those two upper
bounds. The LiteLLM override and direct dependency select the tested release line.
`uv.lock` records exact versions. This is a local compatibility decision outside the
upstream support range.

## Evidence

- `uv sync` resolved and built the Git package. The first `import tau2` raised
  `ModuleNotFoundError: No module named 'audioop'` in
  `tau2/voice/utils/audio_preprocessing.py`. The registry imports voice utilities even
  for text-only retail. Add `audioop-lts>=0.2.2` as a direct dependency to provide
  the removed standard-library module.
- `make smoke` verifies the installed Git origin, imports τ²-bench and sentry-sdk,
  resolves `retail` through the registry, builds the environment and calls the READ
  tool `list_all_product_types`. The wheel omits the repository data. The test sets
  `TAU2_DATA_DIR` to a one-product fixture, disables automatic dotenv loading before
  import, uses LiteLLM's local price map and blocks socket connections.
- The same READ call with the pinned checkout's full `data/` directory returned 50
  products on macOS arm64 with network connections disabled. No model was called.
- `uv pip show tau2` reports 2.0.0. Use `uv pip freeze` or the distribution's
  `direct_url.json` for the Git URL and full commit.

## Revisit

The smoke test covers imports and one retail read. Model requests, streaming and trace
export remain untested. Recheck these before the first full run. Review the metadata
copy whenever the revision changes and remove the exceptions when upstream supports
these versions. If compatibility fails, the untested fallback is Python 3.13 and
LiteLLM 1.82.6 with upstream metadata and no overrides.
