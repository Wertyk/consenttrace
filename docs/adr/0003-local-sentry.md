# ADR 0003 — Store agent spans in a local Sentry instance

Accepted on 2026-12-13.

## Context

The participant's network cannot reach sentry.io. The existing production instance
must stay isolated. Use Docker Desktop on the local arm64 Mac with a loopback-only
binding. Pin [self-hosted 26.11.0](https://github.com/getsentry/self-hosted/releases/tag/26.11.0),
the latest stable release at the decision date. Its Compose file, task routing and
Sentry management commands form one versioned unit.

## Decision

Start from `errors-only` to limit the load on a 16 GB machine. Running every
`feature-complete` service would also bring in unrelated ingestion workloads.
Accepting spans at Relay alone does not make them queryable. Enable these three
services for the local trace path.

| Service | Role in 26.11.0 |
| --- | --- |
| `process-spans` | Consume spans and dispatch buffered segments. |
| `process-segments` | Run one dedicated taskworker for `spans.process_segments`. |
| `snuba-eap-items-consumer` | Persist the resulting EAP items for span queries. |

Upstream [moved segment processing to a task](https://github.com/getsentry/self-hosted/pull/4488)
in 26.9. The [26.11.0 configuration](https://github.com/getsentry/self-hosted/blob/26.11.0/sentry/sentry.conf.example.py)
sets the rollout rate to 1.0. Only the first and last services have upstream profile
entries. The middle service extends `taskworker` with the
[segment namespace](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/taskworker/namespaces.py).
The general worker can also process those jobs. Keep the Compose profile small and
set `SENTRY_SELF_HOSTED_ERRORS_ONLY = False` in the application configuration so the
UI can expose tracing. Other features may be visible without their consumers.

Disable Symbolicator and its cleanup job for this Python workload. Make their
relevant dependency optional on every service inheriting `x-sentry-defaults` in the
[pinned Compose file](https://github.com/getsentry/self-hosted/blob/26.11.0/docker-compose.yml).
Bind nginx to `127.0.0.1:9000`, set the public URL to `http://localhost:9000` and retain
events for 30 days so the baseline traces survive through the contest post.

## Operation

On an M4 Pro with 16 GB allocated to Docker Desktop, the first installation took
about 17 minutes. The 29 containers used about 9.3 GiB of RAM at idle. The largest
were `taskworker` (1.3 GiB), `web` (1 GiB), `attachments-consumer` (0.7 GiB),
`process-spans` and `process-segments` (0.5 GiB each). A test `gen_ai` span appeared
in the `spans` dataset after about 20 seconds. Insights → Agents showed runs, cost,
tokens and tool calls.

- Use Bash 4.4 or newer and Docker Compose 2.32.2 or newer. Upstream requires at
  least 7,000 MB and two CPU cores allocated to Docker for this profile. Allow
  headroom for the added workers. Check that port 9000 is free.
- `make sentry-up` stages the release in the ignored `.sentry-selfhosted/` directory.
  The wrapper exports `env.overrides` and copies it to upstream's `.env.custom`.
  It reapplies the overlay while preserving the generated secret key, installs
  noninteractively, starts Compose and polls health for up to ten minutes after
  startup. Keep the local installation logs private.
- Use `make sentry-start` after a reboot or `make sentry-down`. It reapplies the
  configuration, starts the installed release and waits for HTTP 200 without
  running the installer.
- `make sentry-bootstrap` uses the image's
  [createuser](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/runner/commands/createuser.py)
  and [createproject](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/runner/commands/createproject.py)
  commands inside `sentry exec`. It uses the default organization and team, a public
  project DSN and a user token named `consenttrace-cli` with only `org:read`,
  `project:read` and `event:read`. It compares the saved token's SHA-256 digest,
  scopes and expiry. A missing or invalid token is replaced, reading
  [plaintext_token](https://github.com/getsentry/sentry/blob/26.11.0/src/sentry/models/apitoken.py)
  once at creation. A mismatched existing admin password stops bootstrap.
- Bootstrap completes the initial setup wizard with the superuser's email, disables
  registration, selects anonymous usage statistics and opts out of CPU and RAM
  reporting. It records the running version and leaves SMTP settings unchanged.
  Look for `Sentry setup: complete` on each successful run.
- The bootstrap helper accepts single-line dotenv assignments. It parses only the
  admin email, password and token assignments. Other settings pass through as
  opaque bytes during atomic replacement. Credentials travel through private pipes.
  Run bootstrap twice to check reuse. Only field names and status should appear.
- `make sentry-status` shows the three services and health. Verify ingestion separately
  by sending a synthetic `gen_ai` span with the pinned SDK and checking the same trace
  in the `spans` API dataset and Insights → Agents. Compose validation cannot prove
  storage or UI visibility.
- `make sentry-down` preserves data. `make sentry-down PURGE=1` passes `--purge` and
  permanently deletes local data, including the six external volumes. The installer
  uses fixed global volume names. Use a clean local Docker context. The wrappers
  check volume ownership before installation and purge.
