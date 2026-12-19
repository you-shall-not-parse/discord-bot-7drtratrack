import csv
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from deploy import bifrost_rehearse as runner


class Rehearsal(unittest.TestCase):
    def simulate(self, failure=None):
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "test.pyz"
            with ZipFile(archive, "w") as z:
                z.writestr("rehearse.sql", "test only")
            calls = []

            def run(cmd, **kw):
                calls.append((cmd, kw.get("input")))
                if failure and failure in cmd and "--list" not in cmd:
                    raise subprocess.CalledProcessError(1, cmd)
                if "pg_dump" in cmd:
                    kw["stdout"].write(b"fixture")
                return subprocess.CompletedProcess(cmd, 0, stdout=b"100")

            with patch.object(sys, "argv", [str(archive)]), patch.object(Path, "home", return_value=Path(root)), \
                    patch.object(runner.os, "umask"), patch.object(subprocess, "run", run):
                if failure:
                    with self.assertRaises(subprocess.CalledProcessError):
                        runner.main()
                else:
                    runner.main()
            return calls

    def test_clone_only(self):
        calls = self.simulate()
        self.assertEqual(calls[0][0][:4], ["sudo", "-n", "docker", "exec"])
        self.assertIn("SELECT pg_database_size(current_database())", calls[0][0])
        self.assertTrue(all(cmd[:3] == ["sudo", "-n", "docker"]
                            for cmd, _ in calls if cmd[0] == "sudo"))
        db = next(cmd[-1] for cmd, _ in calls if "createdb" in cmd)
        self.assertRegex(db, r"^bf_rehearsal_\d{8}_\d{6}_[a-f0-9]{8}$")
        self.assertEqual([cmd[-1] for cmd, body in calls if body], [db])
        self.assertEqual([cmd[-1] for cmd, _ in calls if "--single-transaction" in cmd], [db])

    def test_abort_before_import(self):
        for stage in ("psql", "pg_dump", "createdb", "pg_restore"):
            self.assertFalse(any(body for _, body in self.simulate(stage)))

    def test_private_bundle_if_present(self):
        path = Path.home() / "Downloads/7DR-HLL-only-2026-12-18.v2.rehearsal.pyz"
        if not path.exists():
            self.skipTest("Private 7DR archive unavailable")
        with ZipFile(path) as z:
            self.assertIsNone(z.testzip())
            sql = z.read("rehearse.sql").decode()
        maps, players = [list(csv.reader(io.StringIO((part + "\n").split("\n", 1)[1].split("\n\\.\n")[0])))
                         for part in sql.split("\nCOPY ")[1:]]
        self.assertEqual((len(maps), len(players)), (523, 15367))
        self.assertEqual(len({row[1] for row in players}), 5215)
        self.assertEqual({len(row) for row in players}, {26})
        self.assertEqual([sum(int(row[i]) for row in players) for i in (3, 4)], [117912, 121891])
        self.assertTrue(sql.strip().endswith("COMMIT;"))
