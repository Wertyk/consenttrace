#!/usr/bin/env bash
set -euo pipefail

infra=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
root=$(cd "$infra/../.." && pwd)
version=$(<"$infra/VERSION")
release="$root/.sentry-selfhosted/$version"
# Used by sentry-up, sentry-start and sentry-down.
# shellcheck disable=SC2034
volumes=(sentry-data sentry-postgres sentry-redis sentry-kafka sentry-clickhouse sentry-seaweedfs)

fail() {
  echo "$1" >&2
  exit 1
}

use_local_stack() {
  [[ -f "$release/docker-compose.yml" ]] || fail "Local Sentry is missing. Run make sentry-up."
  cd "$release"
  unset COMPOSE_FILE COMPOSE_ENV_FILES DEBUG
  unset SENTRY_DSN SENTRY_AUTH_TOKEN SENTRY_ADMIN_PASSWORD OLLAMA_API_KEY
  export COMPOSE_PROJECT_NAME=consenttrace-sentry
  set -a
  # shellcheck source=../env.overrides
  source "$infra/env.overrides"
  set +a
  local endpoint
  endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
  [[ "$endpoint" == unix://* && "${DOCKER_HOST:-unix://}" == unix://* ]] ||
    fail "Select a local Docker socket before managing Sentry."
}

# The installer hardcodes these external volume names. Compose down -v skips them.
check_volume_owner() {
  local owner
  owner=$(docker volume inspect --format '{{index .Labels "consenttrace.owner"}}' "$1") ||
    fail "Cannot inspect the local Sentry volume. Run make sentry-up if it is missing."
  [[ "$owner" == "$COMPOSE_PROJECT_NAME" ]] ||
    fail "An external Sentry volume belongs to another installation. Use a clean Docker context."
}

health_code() {
  curl -q --noproxy '*' -s --max-time 5 -o /dev/null -w '%{http_code}' \
    http://127.0.0.1:9000/_health/ || true
}

apply_local_config() {
  uv run --no-env-file --project "$root" python "$infra/scripts/configure.py"
  docker compose config --quiet
}

start_local_stack() {
  docker compose up -d
  echo "Waiting up to 10 minutes for Sentry..."
  local deadline=$((SECONDS + 600))
  while (( SECONDS < deadline )); do
    if [[ "$(health_code)" == 200 ]]; then
      echo "Sentry is ready."
      return 0
    fi
    sleep 5
  done
  fail "Sentry health check timed out. Run make sentry-status."
}
