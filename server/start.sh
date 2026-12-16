#!/bin/sh
# Start the server (used by Render). Uses the real Hyderabad roads if the build downloaded them.
cd "$(dirname "$0")"
if [ -z "$CITY" ] && [ -f data/hyderabad_pilot.osm.json ]; then
  export CITY=data/hyderabad_pilot.json
  echo "Map: real Hyderabad roads (OpenStreetMap)"
else
  echo "Map: ${CITY:-simulated grid}"
fi
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
