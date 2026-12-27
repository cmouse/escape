#!/bin/sh
# Starts the game in a container. Waits first until its world pack is there.
trap 'exit 0' TERM
while [ ! -f "$ESCAPE_WORLD/world.json" ]; do
  echo "Waiting for a world pack in $ESCAPE_WORLD"
  sleep 5 & wait $!
done
# One process with threads: the game state is a single SQLite file.
exec gunicorn --bind=0.0.0.0:8000 --workers=1 --threads=8 --worker-tmp-dir=/dev/shm --no-control-socket \
  --access-logfile=- escape.wsgi
