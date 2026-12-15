#!/usr/bin/env bash
# FastMesh1211 curl examples. Set FASTMESH1211_URL /
# FASTMESH1211_AGENT_ID first (see .env.example). No credential:
# your device must be owner-bound in the panel first.
set -euo pipefail

curl -s "$FASTMESH1211_URL/device/status"; echo
curl -s -H "X-FastMesh-Agent-Id: $FASTMESH1211_AGENT_ID" \
  "$FASTMESH1211_URL/snapshot"; echo
curl -s -H "X-FastMesh-Agent-Id: $FASTMESH1211_AGENT_ID" \
  "$FASTMESH1211_URL/gui/windows"; echo
# Screenshot (standard tier 960px q60; detail=high upgrades) to a file:
curl -s -X POST -H "X-FastMesh-Agent-Id: $FASTMESH1211_AGENT_ID" \
  -H "Content-Type: application/json" -d '{}' \
  "$FASTMESH1211_URL/screenshot?format=jpeg" -o shot.jpg
echo "saved shot.jpg"
