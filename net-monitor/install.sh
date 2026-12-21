#!/usr/bin/env bash
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PLUGIN_ID="net-monitor"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

install_backend_into() {
  local target_home="$1"
  mkdir -p "${target_home}/plugins/${PLUGIN_ID}/dashboard"
  cp "${SRC_DIR}/plugin.yaml" "${target_home}/plugins/${PLUGIN_ID}/plugin.yaml"
  cp "${SRC_DIR}/__init__.py" "${target_home}/plugins/${PLUGIN_ID}/__init__.py"
  cp "${SRC_DIR}/collector.py" "${target_home}/plugins/${PLUGIN_ID}/collector.py"
  cp "${SRC_DIR}/dashboard/manifest.json" "${target_home}/plugins/${PLUGIN_ID}/dashboard/manifest.json"
  cp "${SRC_DIR}/dashboard/plugin_api.py" "${target_home}/plugins/${PLUGIN_ID}/dashboard/plugin_api.py"
  if command -v hermes >/dev/null 2>&1; then
    HERMES_HOME="${target_home}" hermes plugins enable "${PLUGIN_ID}" || true
  fi
}

echo "Installing ${PLUGIN_ID} into ${HERMES_HOME}..."
install_backend_into "${HERMES_HOME}"

mkdir -p "${HERMES_HOME}/desktop-plugins/${PLUGIN_ID}"
cp "${SRC_DIR}/desktop/plugin.js" "${HERMES_HOME}/desktop-plugins/${PLUGIN_ID}/plugin.js"

# Multi-profile hosting: also install & enable for secondary profiles under ~/.hermes/profiles/*
# so switching profiles in Hermes Desktop does not return 404 Plugin not found.
if [ -d "${HERMES_HOME}/profiles" ]; then
  for profile_dir in "${HERMES_HOME}/profiles"/*; do
    if [ -d "${profile_dir}" ] && [ -f "${profile_dir}/config.yaml" ]; then
      echo "Installing ${PLUGIN_ID} into secondary profile: $(basename "${profile_dir}")"
      install_backend_into "${profile_dir}"
    fi
  done
fi

if command -v hermes >/dev/null 2>&1; then
  echo "Done. Restart gateway ('hermes gateway restart') — and standalone dashboard service if used — then run 'Reload desktop plugins' (Cmd+K) in Hermes Desktop."
else
  echo "Files copied. Enable '${PLUGIN_ID}' in Hermes plugins and reload desktop plugins."
fi
