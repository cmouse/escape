#!/bin/sh
# Starts the game in a container. Waits first until its world pack is there.
trap 'exit 0' TERM
while [ ! -f "$ESCAPE_WORLD/world.json" ]; do
  echo "Waiting for a world pack in $ESCAPE_WORLD"
  sleep 5 & wait $!
done
# One process with threads: the game state is a single SQLite file.
# The log has Gunicorn's usual format, but with the player's address instead of the nearest proxy's.
exec gunicorn --bind=0.0.0.0:8000 --workers=1 --threads=8 --worker-tmp-dir=/dev/shm --no-control-socket \
  --access-logfile=- --access-logformat='%({escape.player}e)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s"' \
  escape.wsgi
