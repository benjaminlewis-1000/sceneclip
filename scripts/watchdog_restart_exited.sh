#!/bin/bash
# Catches the one failure mode neither `restart: unless-stopped` nor the
# `autoheal` sidecar actually covers: a container that is fully Exited and
# just sits there.
#
# Proven live on 2026-12-23 while testing autoheal: `docker kill`ing
# sceneclip_redis reproduced the real 2026-12-10 incident exactly --
# RestartCount stayed 0 and the container sat Exited indefinitely, the
# restart policy never re-triggering on its own. autoheal didn't help
# either: it only reacts to a RUNNING container's healthcheck transitioning
# to unhealthy (a live docker event), and a stopped container never runs
# a healthcheck again, so no such event ever fires for it. Both
# mechanisms only handle a container that's up but broken; this handles
# one that's not up at all.
#
# Deliberately host cron, not another container -- so it still runs even
# if the whole sceneclip_* stack, autoheal included, is down.
set -uo pipefail

for name in sceneclip_web sceneclip_worker sceneclip_worker_encode sceneclip_db sceneclip_redis sceneclip_frontend sceneclip_autoheal; do
    status=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null) || continue
    if [ "$status" = "exited" ]; then
        echo "$(date -Iseconds) $name is Exited -- starting it"
        docker start "$name"
    fi
done
