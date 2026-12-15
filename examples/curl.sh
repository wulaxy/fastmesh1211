#!/usr/bin/env bash
# FastMesh1211 curl examples. Set FASTMESH1211_URL / FASTMESH1211_TOKEN
# first (see .env.example). The token goes in a header, never in a URL.
set -euo pipefail

curl -s "$FASTMESH1211_URL/health"; echo
curl -s -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  "$FASTMESH1211_URL/snapshot"; echo
curl -s -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  "$FASTMESH1211_URL/gui/windows"; echo
# Screenshot (standard tier 960px q60; detail=high upgrades) to a file:
curl -s -X POST -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  -H "Content-Type: application/json" -d '{}' \
  "$FASTMESH1211_URL/screenshot?format=jpeg" -o shot.jpg
echo "saved shot.jpg"
