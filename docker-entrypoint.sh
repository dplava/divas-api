#!/bin/sh
#
# Sync the partner repositories once, keep them fresh in the background, and serve the endpoint.
# Set DIVAS_SYNC_ENABLED=false to serve a data directory that is mounted or managed some other way.
#
set -u

if [ "${DIVAS_SYNC_ENABLED:-true}" = "true" ]; then
   INTERVAL=$(( ${DIVAS_SYNC_INTERVAL_MINUTES:-240} * 60 ))

   # failures are logged and the service starts anyway, serving whatever data is present
   python data_sync.py

   # a shell loop rather than a long-running Python process, so a crash in one pass cannot stop later ones
   ( while sleep "$INTERVAL"; do python data_sync.py; done ) &
fi

exec gunicorn -c gunicorn.conf.py webapp:app
