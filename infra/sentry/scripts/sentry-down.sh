#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

use_local_stack
if (( $# == 0 )); then
  docker compose down
elif [[ $# == 1 && "$1" == --purge ]]; then
  echo "WARNING! Deleting all local ConsentTrace Sentry data, users and traces." >&2
  for volume in "${volumes[@]}"; do check_volume_owner "$volume"; done
  docker compose down --volumes
  docker volume rm "${volumes[@]}"
else
  fail "Usage: sentry-down.sh [--purge]"
fi
