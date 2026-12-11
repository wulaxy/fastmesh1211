#!/usr/bin/env bash
# FastMesh1211 curl examples. Set FASTMESH1211_URL / FASTMESH1211_TOKEN
# first (see .env.example). The token goes in a header, never in a URL.
set -euo pipefail

curl -s "$FASTMESH1211_URL/health"; echo
curl -s -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  "$FASTMESH1211_URL/gui/state"; echo
curl -s -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  "$FASTMESH1211_URL/gui/windows"; echo
# Screenshot (jpeg, max width 1280) to a file:
curl -s -X POST -H "X-FastMesh-Token: $FASTMESH1211_TOKEN" \
  -H "Content-Type: application/json" -d '{}' \
  "$FASTMESH1211_URL/screenshot?format=jpeg&max_width=1280" -o shot.jpg
echo "saved shot.jpg"
