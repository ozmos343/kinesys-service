#!/bin/bash
# ensure-subscriber.sh — reinstall + start the kinesys align subscriber if missing/down.
# idempotent; no-op when healthy. the repo copy of the unit is the source of truth.
# /etc/systemd/system is wiped on VM restart/replacement, so this is the recovery path:
# a runtime cron runs it every 10 minutes.
set -u
REPO=/home/hatch/workspace/kinesys-service
UNIT=kinesys-align-subscriber.service
SRC="$REPO/$UNIT"
DST="/etc/systemd/system/$UNIT"
changed=0
if [ ! -f "$DST" ] || ! cmp -s "$SRC" "$DST"; then
  cp "$SRC" "$DST"
  systemctl daemon-reload
  systemctl enable "$UNIT" >/dev/null 2>&1
  changed=1
  echo "subscriber: unit installed/updated"
fi
if ! systemctl is-active --quiet "$UNIT"; then
  systemctl start "$UNIT"
  changed=1
  echo "subscriber: started"
fi
if [ "$changed" = 0 ]; then
  echo "subscriber: ok"
fi
