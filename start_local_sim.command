#!/bin/zsh
set -eu
cd "${0:A:h}"
mkdir -p storage
if (( $# == 0 )); then
  set -- --symbols SPX
fi
# Prevent idle system sleep while this process runs. Does not defeat closing the lid or power-off.
exec /usr/bin/caffeinate -i -s .venv/bin/python -u scripts/run_local_sim.py "$@"
