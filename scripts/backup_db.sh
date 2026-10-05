#!/bin/bash
# Nightly Postgres backup for SceneClip. Dumps the `sceneclip` DB (scene
# boundaries, review decisions, descriptions/dates -- the human-reviewed
# work; everything else, source videos and exported clips, is already
# covered by the existing rsync/rclone jobs against /mnt/data/samba_share,
# and the preview-clip cache under APPDATA_ROOT is just a regenerable
# cache) out of the running `sceneclip_db` container, then prunes old
# generations.
#
# Meant to run from host cron, not inside any SceneClip container --
# `docker exec` works against the container by name regardless of which
# directory this runs from.
#
# To restore a given day's dump:
#   docker exec -i sceneclip_db pg_restore -U sceneclip -d sceneclip --clean --if-exists \
#     < /mnt/fast_storage/backups/video_splitter/sceneclip_db_YYYY-MM-DD.dump
set -euo pipefail

BACKUP_DIR=/mnt/fast_storage/backups/video_splitter
DATE=$(date +%F)

mkdir -p "$BACKUP_DIR"

# Custom format (-F c) is already compressed and is what pg_restore
# expects for --clean/--if-exists -- no separate tar/zstd step needed at
# this DB's size (~11MB).
docker exec sceneclip_db pg_dump -U sceneclip -F c sceneclip > "$BACKUP_DIR/sceneclip_db_${DATE}.dump"

SCRIPT_DIR="$(dirname "$0")"

# Prove tonight's dump is actually restorable before trusting it enough
# to let pruning delete anything -- see verify_restore.py's docstring.
# Don't `set -e` through this: a failed restore test should still let
# prune_backups.py run (it'll see the marker and refuse to delete), not
# abort the whole script.
python3 "$SCRIPT_DIR/verify_restore.py" --backup-dir "$BACKUP_DIR" || true

python3 "$SCRIPT_DIR/prune_backups.py" --backup-dir "$BACKUP_DIR"
