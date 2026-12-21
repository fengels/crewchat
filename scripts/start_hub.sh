#!/bin/sh
# Starts the crewchat bridge for the project in the current folder in the background,
# unless one is already running. Output goes to .crewchat/bridge.log; stop it with: kill $(cat .crewchat/bridge.pid)
# Usage (from your project folder): path/to/crewchat/scripts/start_hub.sh
set -e
CREWCHAT_HOME=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONPATH="$CREWCHAT_HOME${PYTHONPATH:+:$PYTHONPATH}"
PY=${PYTHON:-python3}
if "$PY" -m crewchat history -n 1 >/dev/null 2>&1; then
  echo "crewchat: bridge already running"
  exit 0
fi
mkdir -p .crewchat
nohup "$PY" -m crewchat hub "$@" > .crewchat/bridge.log 2>&1 &
echo $! > .crewchat/bridge.pid
echo "crewchat: bridge started (log: .crewchat/bridge.log)"
