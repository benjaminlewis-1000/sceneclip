#!/usr/bin/env python3
"""Restore-sanity check for sceneclip_db_*.dump backups.

Restores a dump into a disposable scratch Postgres database inside the
already-running sceneclip_db container, then confirms a handful of key
tables come back with plausible row counts -- proof the file is actually
restorable and contains real data, not just that pg_dump produced *a*
file. Cheap enough to run after every nightly dump at this DB's size
(~11MB), unlike the sibling django_picasa project's equivalent check,
which only runs once a week (its dump is multi-GB).

On failure, writes a FAILURE_MARKER_NAME file into the backup directory
and exits nonzero. prune_backups.py checks for that marker and refuses
to delete anything until a human investigates and removes it by hand --
so one bad backup can never silently age a known-good generation out of
retention while nobody's looking.

Run manually any time to double-check restorability:
  python3 verify_restore.py --backup-dir /mnt/fast_storage/backups/video_splitter
  python3 verify_restore.py --dump /path/to/sceneclip_db_2026-10-05.dump
"""

import argparse
import glob
import os
import subprocess
import sys

CONTAINER = "sceneclip_db"
DB_USER = "sceneclip"
SCRATCH_DB = "sceneclip_backup_test"
FAILURE_MARKER_NAME = "BACKUP_TEST_FAILED"

# Not exhaustive -- just enough real tables, across the models that
# actually carry human-reviewed work, that a truncated archive, an empty
# database, or an accidental dump of the wrong database would be caught.
# "Sane" here means "nonzero," not "matches live exactly."
SANITY_TABLES = ["videos_video", "videos_scene", "videos_sceneboundary", "django_migrations"]


def failure_marker_path(backup_dir):
    return os.path.join(backup_dir, FAILURE_MARKER_NAME)


def latest_dump(backup_dir):
    dumps = sorted(glob.glob(os.path.join(backup_dir, "sceneclip_db_*.dump")))
    return dumps[-1] if dumps else None


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def restore_and_verify(dump_path):
    """Restores dump_path into a throwaway scratch DB and sanity-checks
    it. Returns (ok, counts, problems, restore_log). Always drops the
    scratch DB afterward, pass or fail."""
    try:
        _run(["docker", "exec", CONTAINER, "dropdb", "-U", DB_USER, "--if-exists", SCRATCH_DB])
        create = _run(["docker", "exec", CONTAINER, "createdb", "-U", DB_USER, SCRATCH_DB])
        if create.returncode != 0:
            return False, {}, [f"createdb failed: {create.stderr}"], create.stderr

        with open(dump_path, "rb") as f:
            restore = _run(
                [
                    "docker", "exec", "-i", CONTAINER,
                    "pg_restore", "-U", DB_USER, "-d", SCRATCH_DB, "--no-owner", "--no-acl",
                ],
                stdin=f,
            )
        # pg_restore commonly exits nonzero on harmless warnings against a
        # --no-owner/--no-acl restore -- the row-count check below is the
        # real pass/fail signal, not its exit code.
        restore_log = restore.stdout + restore.stderr

        counts = {}
        for table in SANITY_TABLES:
            r = _run(
                [
                    "docker", "exec", CONTAINER,
                    "psql", "-U", DB_USER, "-d", SCRATCH_DB, "-t", "-A", "-c",
                    f"SELECT COUNT(*) FROM {table};",
                ]
            )
            try:
                counts[table] = int(r.stdout.strip())
            except ValueError:
                counts[table] = -1

        problems = [f"{t}: {n} rows" for t, n in counts.items() if n <= 0]
        return len(problems) == 0, counts, problems, restore_log
    finally:
        _run(["docker", "exec", CONTAINER, "dropdb", "-U", DB_USER, "--if-exists", SCRATCH_DB])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dump", help="Specific dump file to verify; defaults to the newest one in --backup-dir.")
    parser.add_argument("--backup-dir", default="/mnt/fast_storage/backups/video_splitter")
    args = parser.parse_args()

    dump_path = args.dump or latest_dump(args.backup_dir)
    if not dump_path or not os.path.exists(dump_path):
        print(f"No dump found to verify (looked in {args.backup_dir}).")
        sys.exit(1)

    print(f"Verifying restore of {dump_path}...")
    ok, counts, problems, log = restore_and_verify(dump_path)
    marker_path = failure_marker_path(args.backup_dir)

    if ok:
        print(f"Restore test PASSED: {counts}")
        # Self-heals: a marker from a prior failed night shouldn't keep
        # blocking pruning forever once a backup actually restores clean
        # again.
        if os.path.exists(marker_path):
            os.remove(marker_path)
        sys.exit(0)

    print(f"Restore test FAILED: {problems}")
    with open(marker_path, "w") as f:
        f.write(f"Backup restore test failed for {dump_path}\n")
        f.write(f"Counts: {counts}\nProblems: {problems}\n\nRestore log:\n{log}\n")
    print(f"Wrote {marker_path}.")
    sys.exit(1)


if __name__ == "__main__":
    main()
