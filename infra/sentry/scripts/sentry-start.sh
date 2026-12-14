#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

# An unpacked release alone has no Relay credentials or generated Sentry secret.
[[ -s "$release/relay/credentials.json" && -s "$release/sentry/config.yml" ]] ||
  fail "Sentry $version is not installed. Run make sentry-up."
use_local_stack
for volume in "${volumes[@]}"; do check_volume_owner "$volume"; done

# Compose cannot detect changes inside the /etc/sentry bind mount. Keep the
# last applied hashes until the updated stack is healthy, including on retries.
stamp=.consenttrace-config.sha256
config_hashes() {
  shasum -a 256 sentry/sentry.conf.py sentry/config.yml
}
if [[ ! -e "$stamp" && -f sentry/sentry.conf.py ]]; then
  config_hashes > "$stamp"
fi
apply_local_config
updated=$(config_hashes)
if [[ ! -f "$stamp" || "$(<"$stamp")" != "$updated" ]]; then
  # Only running services using sentry_defaults in our pinned errors-only profile.
  running=$(docker compose ps --status running --services)
  readers=()
  while IFS= read -r service; do
    case "$service" in
      web|taskworker|taskscheduler|process-spans|process-segments|sentry-cleanup|\
      events-consumer|attachments-consumer|post-process-forwarder-errors)
        readers+=("$service") ;;
    esac
  done <<< "$running"
  if (( ${#readers[@]} )); then
    docker compose restart --no-deps "${readers[@]}"
  fi
fi
start_local_stack
printf '%s\n' "$updated" > "$stamp"
