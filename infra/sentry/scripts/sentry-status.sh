#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

use_local_stack
docker compose ps --all process-spans process-segments snuba-eap-items-consumer
code=$(health_code)
echo "Sentry /_health/ HTTP ${code:-unreachable}"
[[ "$code" == 200 ]]
