#!/usr/bin/env bash
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PLUGIN_ID="net-monitor"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "Installing ${PLUGIN_ID} into ${HERMES_HOME}..."

mkdir -p "${HERMES_HOME}/plugins/${PLUGIN_ID}/dashboard"
mkdir -p "${HERMES_HOME}/desktop-plugins/${PLUGIN_ID}"

cp "${SRC_DIR}/plugin.yaml" "${HERMES_HOME}/plugins/${PLUGIN_ID}/plugin.yaml"
cp "${SRC_DIR}/__init__.py" "${HERMES_HOME}/plugins/${PLUGIN_ID}/__init__.py"
cp "${SRC_DIR}/collector.py" "${HERMES_HOME}/plugins/${PLUGIN_ID}/collector.py"
cp "${SRC_DIR}/dashboard/manifest.json" "${HERMES_HOME}/plugins/${PLUGIN_ID}/dashboard/manifest.json"
cp "${SRC_DIR}/dashboard/plugin_api.py" "${HERMES_HOME}/plugins/${PLUGIN_ID}/dashboard/plugin_api.py"
cp "${SRC_DIR}/desktop/plugin.js" "${HERMES_HOME}/desktop-plugins/${PLUGIN_ID}/plugin.js"

if command -v hermes >/dev/null 2>&1; then
  hermes plugins enable "${PLUGIN_ID}" || true
  echo "Done. Restart gateway if needed ('hermes gateway restart') and run 'Reload desktop plugins' (Cmd+K) in Hermes Desktop."
else
  echo "Files copied. Enable '${PLUGIN_ID}' in Hermes plugins and reload desktop plugins."
fi
