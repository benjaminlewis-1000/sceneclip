#!/usr/bin/env python3
"""Tests for prune_backups.py. Plain unittest, no Django/pytest dependency
-- matches the script's own "pure stdlib" design.

Run with: python3 -m unittest scripts.test_prune_backups -v
      or: python3 test_prune_backups.py -v   (from inside scripts/)
"""
import datetime
import os
import tempfile
import unittest

import prune_backups as pb


def d(s):
    return datetime.date.fromisoformat(s)


class ParseBackupsTests(unittest.TestCase):
    def test_parses_dated_backups_and_ignores_other_files(self):
        tmp = tempfile.mkdtemp()
        for name in [
            "sceneclip_db_2026-08-01.dump",
            "sceneclip_db_2026-08-15.dump",
            "not_a_backup.txt",
            "sceneclip_db_bad-date.dump",
        ]:
            open(os.path.join(tmp, name), "w").close()
        backups = pb.parse_backups(tmp)
        self.assertEqual(
            backups,
            [(d("2026-08-01"), "sceneclip_db_2026-08-01.dump"), (d("2026-08-15"), "sceneclip_db_2026-08-15.dump")],
        )


class ClassifyTests(unittest.TestCase):
    def test_keeps_every_backup_within_the_daily_window(self):
        today = d("2026-09-15")
        backups = [(today - datetime.timedelta(days=n), f"sceneclip_db_{today - datetime.timedelta(days=n)}.dump") for n in range(7)]
        keep, delete = pb.classify(backups, today)
        self.assertEqual(keep, {fname for _, fname in backups})
        self.assertEqual(delete, set())

    def test_collapses_backups_older_than_a_week_to_one_per_iso_week(self):
        today = d("2026-09-15")  # Tuesday
        # Every day for the 5 weeks before the daily window -- should
        # collapse to one kept file per ISO week within the 4-week
        # weekly-retention stretch, and nothing kept beyond that.
        backups = []
        for n in range(8, 43):
            date = today - datetime.timedelta(days=n)
            backups.append((date, f"sceneclip_db_{date}.dump"))
        keep, delete = pb.classify(backups, today)

        kept_dates = sorted(date for date, fname in backups if fname in keep)
        kept_weeks = {date.isocalendar()[:2] for date in kept_dates}
        self.assertEqual(len(kept_dates), len(kept_weeks), "at most one kept backup per ISO week")

        daily_cutoff = today - datetime.timedelta(days=pb.DAILY_RETENTION_DAYS)
        weekly_cutoff = today - datetime.timedelta(days=pb.DAILY_RETENTION_DAYS + pb.WEEKLY_RETENTION_DAYS)
        self.assertTrue(all(weekly_cutoff < date <= daily_cutoff for date in kept_dates))

        # Backups older than the weekly cutoff are deleted outright.
        self.assertTrue(any(date <= weekly_cutoff for date, fname in backups if fname in delete))

    def test_keeps_the_earliest_backup_in_each_kept_iso_week(self):
        today = d("2026-09-15")
        # Three backups in the same ISO week, all inside the weekly tier.
        backups = [
            (d("2026-09-01"), "sceneclip_db_2026-09-01.dump"),
            (d("2026-09-02"), "sceneclip_db_2026-09-02.dump"),
            (d("2026-09-03"), "sceneclip_db_2026-09-03.dump"),
        ]
        keep, delete = pb.classify(backups, today)
        self.assertEqual(keep, {"sceneclip_db_2026-09-01.dump"})
        self.assertEqual(delete, {"sceneclip_db_2026-09-02.dump", "sceneclip_db_2026-09-03.dump"})


if __name__ == "__main__":
    unittest.main()
