#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

if [[ ! -f "$release/install.sh" ]]; then
  echo "Downloading self-hosted Sentry $version..."
  mkdir -p "$root/.sentry-selfhosted"
  stage=$(mktemp -d "$root/.sentry-selfhosted/download.XXXXXXXX")
  curl -qfsSL --retry 3 "https://github.com/getsentry/self-hosted/archive/refs/tags/$version.tar.gz" \
    -o "$stage/release.tar.gz"
  mkdir "$stage/release"
  tar -xzf "$stage/release.tar.gz" --strip-components=1 -C "$stage/release"
  mv "$stage/release" "$release"
  rm "$stage/release.tar.gz"
  rmdir "$stage"
fi

use_local_stack
apply_local_config
# Upstream removes this legacy, unscoped volume during installation.
if docker volume inspect sentry-symbolicator >/dev/null 2>&1; then
  fail "A legacy Sentry installation exists. Use a clean Docker context."
fi
for volume in "${volumes[@]}"; do
  docker volume create --label "consenttrace.owner=$COMPOSE_PROJECT_NAME" "$volume" >/dev/null
  check_volume_owner "$volume"
done

echo "Installing local Sentry. The first run downloads images and applies migrations."
# Upstream may dump Relay credentials on errors. Keep the installer log local.
if ! ./install.sh --skip-user-creation --no-report-self-hosted-issues \
  --apply-automatic-config-updates </dev/null >/dev/null 2>&1; then
  fail "Installation failed. Inspect the private sentry_install_log file in $release."
fi
start_local_stack
echo "Run make sentry-bootstrap."
