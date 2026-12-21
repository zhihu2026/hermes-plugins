#!/usr/bin/env bash
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PLUGIN_ID="session-auto-name"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "Installing ${PLUGIN_ID} into ${HERMES_HOME}..."

mkdir -p "${HERMES_HOME}/plugins/${PLUGIN_ID}"

cp "${SRC_DIR}/plugin.yaml" "${HERMES_HOME}/plugins/${PLUGIN_ID}/plugin.yaml"
cp "${SRC_DIR}/__init__.py" "${HERMES_HOME}/plugins/${PLUGIN_ID}/__init__.py"

if command -v hermes >/dev/null 2>&1; then
  hermes plugins enable "${PLUGIN_ID}" || true
  echo "Done. Restart gateway if needed ('hermes gateway restart')."
else
  echo "Files copied. Enable '${PLUGIN_ID}' in Hermes plugins and restart gateway."
fi
