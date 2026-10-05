#!/usr/bin/env python3
"""Backup retention pruning for sceneclip_db_YYYY-MM-DD.dump files.

Two tiers, applied in order:
  - Nightly: keep every backup from the last DAILY_RETENTION_DAYS days.
  - Weekly:  for backups older than that but within WEEKLY_RETENTION_DAYS,
             keep one per ISO week (the earliest backup found in that week).
Anything older than WEEKLY_RETENTION_DAYS is deleted outright.

Simpler than the equivalent script in the sibling django_picasa project
(no monthly tier, no restore-verification step) -- this DB is small
(~11MB) and low-stakes enough that a manual restore-and-check isn't worth
automating.

Pure stdlib (filesystem + datetime) so it has no dependency on this
being run from a Python environment with Django/psycopg installed --
it just needs to be callable from cron right after backup_db.sh's dump.
"""

import argparse
import datetime
import os
import re

FILENAME_RE = re.compile(r"^sceneclip_db_(\d{4}-\d{2}-\d{2})\.dump$")

DAILY_RETENTION_DAYS = 7
WEEKLY_RETENTION_DAYS = 28  # 4 weeks, on top of the 7 daily days


def parse_backups(backup_dir):
    backups = []
    for fname in os.listdir(backup_dir):
        m = FILENAME_RE.match(fname)
        if not m:
            continue
        date = datetime.datetime.strptime(m.group(1), "%Y-%m-%d").date()
        backups.append((date, fname))
    return sorted(backups)


def classify(backups, today):
    """Returns (keep, delete) sets of filenames."""
    daily_cutoff = today - datetime.timedelta(days=DAILY_RETENTION_DAYS)
    weekly_cutoff = today - datetime.timedelta(days=DAILY_RETENTION_DAYS + WEEKLY_RETENTION_DAYS)

    keep = set()

    # Nightly tier: everything newer than daily_cutoff.
    for date, fname in backups:
        if date > daily_cutoff:
            keep.add(fname)

    # Weekly tier: one per ISO week, for the stretch beyond that.
    weekly_seen = set()
    for date, fname in backups:
        if weekly_cutoff < date <= daily_cutoff:
            key = date.isocalendar()[:2]  # (iso_year, iso_week)
            if key not in weekly_seen:
                weekly_seen.add(key)
                keep.add(fname)

    all_names = {fname for _, fname in backups}
    delete = all_names - keep
    return keep, delete


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup-dir", default="/mnt/fast_storage/backups/video_splitter")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    today = datetime.date.today()
    backups = parse_backups(args.backup_dir)
    keep, delete = classify(backups, today)

    print(f"Found {len(backups)} dated backups. Keeping {len(keep)}, deleting {len(delete)}.")
    for date, fname in backups:
        if fname in delete:
            path = os.path.join(args.backup_dir, fname)
            if args.dry_run:
                print(f"Would delete: {fname}")
            else:
                print(f"Deleting: {fname}")
                os.remove(path)


if __name__ == "__main__":
    main()
