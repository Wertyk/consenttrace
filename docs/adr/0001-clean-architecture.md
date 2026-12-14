# ADR 0001 — Keep consent rules independent of the runtime

Accepted on 2026-12-13.

## Context

The same consent decision must remain testable when the retail simulator, model provider,
trace exporter or storage changes. M0 establishes package boundaries. It contains no
auditor, gate or benchmark hooks.

## Decision

Use a uv package under `src/consenttrace`. Dependencies point inward.

| Package | Responsibility | Allowed project dependencies |
| --- | --- | --- |
| `main` | Typer commands and composition root | All inner packages |
| `adapters` | τ²-bench, Sentry, Ollama, files and Sentry CLI integrations | Application and domain |
| `config` | Load and validate settings with pydantic-settings | Application and domain |
| `application` | Use cases and ports expressed as `typing.Protocol` | Domain |
| `domain` | Consent rules and value objects | None, standard library only |

The composition root reads settings and passes each adapter the values it needs.
Direct configuration reads in adapters would hide their inputs, distribute access to
credentials and make tests depend on the caller's environment. Keep configuration and
adapters independent of one another. The inner packages use the standard library.

## Enforcement

`uv run lint-imports` checks two contracts in `pyproject.toml`. The layers contract orders
`main`, the independent pair `adapters | config`, `application` and `domain`. The forbidden
contract includes external packages and blocks the listed SDKs, model libraries,
configuration, CLI and HTTP dependencies from the core. Review new dependencies for
the standard-library rule and extend the explicit denylist when introducing a client.

`make check` also runs shell validation, Ruff, ty and pytest. Temporary imports from
domain to application and `sentry_sdk`, and from adapters to config, broke both contracts.
Removing the probes restored both checks.
