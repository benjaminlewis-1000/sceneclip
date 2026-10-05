#!/usr/bin/env python3
"""Tests for verify_restore.py. Mocks every subprocess call (docker exec
against a real container isn't available in a plain unit-test run) --
these cover the orchestration logic: which commands get run in what
order, how counts turn into pass/fail, and the marker file lifecycle.
Matches the sibling django_picasa project's test_prune_backups.py
approach of mocking restore_and_verify's shelled-out calls rather than
hitting real Postgres from unittest.

A real end-to-end restore (dump -> restore -> row counts against the
live sceneclip_db container) is exercised by actually running
verify_restore.py directly, e.g. right after backup_db.sh's dump --
that's the thing a mocked test here can't, and shouldn't try to, fake.
"""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import verify_restore as vr


def fake_completed(returncode=0, stdout="", stderr=""):
    r = MagicMock()
    r.returncode = returncode
    r.stdout = stdout
    r.stderr = stderr
    return r


class LatestDumpTests(unittest.TestCase):
    def test_picks_the_newest_dated_dump_and_ignores_other_files(self):
        tmp = tempfile.mkdtemp()
        for name in ["sceneclip_db_2026-09-01.dump", "sceneclip_db_2026-09-15.dump", "sceneclip_db_2026-09-10.dump", "not_a_dump.txt"]:
            open(os.path.join(tmp, name), "w").close()
        self.assertEqual(vr.latest_dump(tmp), os.path.join(tmp, "sceneclip_db_2026-09-15.dump"))

    def test_returns_none_when_no_dumps_exist(self):
        tmp = tempfile.mkdtemp()
        self.assertIsNone(vr.latest_dump(tmp))


class RestoreAndVerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dump_path = os.path.join(self.tmp, "sceneclip_db_2026-10-05.dump")
        open(self.dump_path, "wb").close()

    def test_passes_when_every_sanity_table_has_rows(self):
        # dropdb, createdb, pg_restore, then one psql call per sanity table,
        # then the final cleanup dropdb.
        responses = [
            fake_completed(),  # dropdb (pre-cleanup)
            fake_completed(),  # createdb
            fake_completed(returncode=1),  # pg_restore -- nonzero is normal/ignored
        ] + [fake_completed(stdout=f"{n}\n") for n in [92, 232, 410, 15]] + [
            fake_completed(),  # dropdb (final cleanup)
        ]
        with patch("verify_restore._run", side_effect=responses) as mock_run:
            ok, counts, problems, log = vr.restore_and_verify(self.dump_path)

        self.assertTrue(ok)
        self.assertEqual(counts, dict(zip(vr.SANITY_TABLES, [92, 232, 410, 15])))
        self.assertEqual(problems, [])
        # Cleanup dropdb must run even on the success path.
        self.assertIn("dropdb", mock_run.call_args_list[-1].args[0])

    def test_fails_when_a_sanity_table_comes_back_empty(self):
        responses = [
            fake_completed(),  # dropdb (pre-cleanup)
            fake_completed(),  # createdb
            fake_completed(),  # pg_restore
        ] + [fake_completed(stdout=f"{n}\n") for n in [92, 0, 410, 15]] + [
            fake_completed(),  # dropdb (final cleanup)
        ]
        with patch("verify_restore._run", side_effect=responses):
            ok, counts, problems, log = vr.restore_and_verify(self.dump_path)

        self.assertFalse(ok)
        self.assertEqual(problems, ["videos_scene: 0 rows"])

    def test_fails_fast_when_createdb_itself_fails(self):
        responses = [
            fake_completed(),  # dropdb (pre-cleanup)
            fake_completed(returncode=1, stderr="out of disk"),  # createdb fails
            fake_completed(),  # dropdb (final cleanup, still runs)
        ]
        with patch("verify_restore._run", side_effect=responses) as mock_run:
            ok, counts, problems, log = vr.restore_and_verify(self.dump_path)

        self.assertFalse(ok)
        self.assertEqual(counts, {})
        self.assertIn("createdb failed", problems[0])
        # Never got as far as attempting pg_restore or any psql count.
        self.assertEqual(mock_run.call_count, 3)

    def test_always_drops_the_scratch_db_even_when_createdb_raises(self):
        # The finally-block cleanup dropdb must still run as the 3rd call,
        # even though createdb (the 2nd call) blew up.
        with patch("verify_restore._run") as mock_run:
            mock_run.side_effect = [fake_completed(), RuntimeError("boom"), fake_completed()]
            with self.assertRaises(RuntimeError):
                vr.restore_and_verify(self.dump_path)
            self.assertEqual(mock_run.call_count, 3)
            self.assertIn("dropdb", mock_run.call_args_list[-1].args[0])


class MainMarkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dump_path = os.path.join(self.tmp, "sceneclip_db_2026-10-05.dump")
        open(self.dump_path, "wb").close()
        self.marker_path = vr.failure_marker_path(self.tmp)

    def test_passing_restore_clears_a_stale_marker_and_exits_zero(self):
        with open(self.marker_path, "w") as f:
            f.write("stale failure from a previous night")

        with patch("verify_restore.restore_and_verify", return_value=(True, {"videos_video": 92}, [], "")), \
             patch("sys.argv", ["verify_restore.py", "--dump", self.dump_path, "--backup-dir", self.tmp]):
            with self.assertRaises(SystemExit) as cm:
                vr.main()

        self.assertEqual(cm.exception.code, 0)
        self.assertFalse(os.path.exists(self.marker_path))

    def test_failing_restore_writes_a_marker_and_exits_nonzero(self):
        with patch(
            "verify_restore.restore_and_verify",
            return_value=(False, {"videos_scene": 0}, ["videos_scene: 0 rows"], "restore log here"),
        ), patch("sys.argv", ["verify_restore.py", "--dump", self.dump_path, "--backup-dir", self.tmp]):
            with self.assertRaises(SystemExit) as cm:
                vr.main()

        self.assertNotEqual(cm.exception.code, 0)
        self.assertTrue(os.path.exists(self.marker_path))
        with open(self.marker_path) as f:
            contents = f.read()
        self.assertIn("videos_scene: 0 rows", contents)

    def test_no_dump_available_exits_nonzero_without_touching_the_marker(self):
        empty_dir = tempfile.mkdtemp()
        with patch("sys.argv", ["verify_restore.py", "--backup-dir", empty_dir]):
            with self.assertRaises(SystemExit) as cm:
                vr.main()
        self.assertNotEqual(cm.exception.code, 0)
        self.assertFalse(os.path.exists(vr.failure_marker_path(empty_dir)))


if __name__ == "__main__":
    unittest.main()
