#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

use_local_stack
[[ "$(health_code)" == 200 ]] || fail "Local Sentry is unavailable. Run make sentry-up."
umask 077
uv run --no-env-file --project "$root" python "$infra/scripts/bootstrap.py"
