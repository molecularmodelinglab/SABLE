#!/usr/bin/env bash
set -euo pipefail

# Standalone images default to the API; campaigns run in a separate worker.
if [ "$#" -eq 0 ]; then
  set -- api
fi
case "$1" in
  api)
    shift
    exec python -m uvicorn server.app:app --host 0.0.0.0 --port 8000 "$@"
    ;;
  worker)
    shift
    exec python -m server.services.campaign_runner "$@"
    ;;
  run|resume|export|--*)
    echo "Legacy run commands are retired. Use the API and campaign worker." >&2
    exit 2
    ;;
  *)
    exec "$@"
    ;;
esac
