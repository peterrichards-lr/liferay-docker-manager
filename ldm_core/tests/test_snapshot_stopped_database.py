"""LDM-#2688: a snapshot of a stopped project still dumps its database.

Before the fix, a stopped database container made `_snapshot_database` skip
the dump without a word. The snapshot wrote `includes_database: false`, printed
"Snapshot saved" and exited 0, so the user held a snapshot that restores to an
empty portal.

These tests drive the real `_snapshot_database` against a fake Docker that
tracks whether the database container is running. No real Docker is touched.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core.tests.test_snapshot import MockSnapshotManager


class FakeDocker:
    """Answers the commands the snapshot sends, for one project database."""

    def __init__(self, running=False, can_start=True):
        self.running = running
        self.can_start = can_start
        self.calls = []

    def __call__(self, cmd, stdout_file=None, **kwargs):  # noqa: PLR0911
        self.calls.append(list(cmd))
        joined = " ".join(str(c) for c in cmd)
        if "compose" in cmd and "up" in cmd:
            if self.can_start:
                self.running = True
            return ""
        if "compose" in cmd and "stop" in cmd:
            self.running = False
            return ""
        if " ps " in f" {joined} ":
            # Only the project's own database container exists.
            if "name=^proj-db$" in joined and self.running:
                return "abc123"
            return ""
        if "exec" in cmd and ("pg_isready" in cmd or "mysqladmin" in cmd):
            # run_command returns None when a check=False command fails.
            return "accepting connections" if self.running else None
        if "exec" in cmd and ("pg_dump" in cmd or "mysqldump" in cmd):
            if not self.running:
                raise RuntimeError("container is not running")
            stdout_file.write(b"CREATE TABLE layout_;")
            return ""
        return ""

    def ran(self, *words):
        return [c for c in self.calls if all(w in c for w in words)]


class SnapshotOfAStoppedDatabase(unittest.TestCase):
    def setUp(self):
        self.manager = MockSnapshotManager()
        self.root = Path(tempfile.mkdtemp()) / "proj"
        self.root.mkdir()
        self.snap_dir = self.root / "snapshots" / "s1"
        self.snap_dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root.parent)

        from ldm_core.config import TargetNode

        for target, value in [
            (
                "ldm_core.docker_service.get_active_target",
                TargetNode(name="local", host="localhost", is_default=True),
            ),
            ("ldm_core.docker_service.DockerService.get_docker_cmd_prefix", ["docker"]),
            (
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                ["docker", "compose"],
            ),
            ("ldm_core.snapshot.database.time.sleep", None),
        ]:
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def snapshot(self, docker, db_type="postgresql"):
        with patch.object(self.manager, "run_command", side_effect=docker):
            return self.manager.snapshot.database._snapshot_database(
                {"db_type": db_type, "container_name": "proj"},
                "proj",
                self.snap_dir,
                {"root": self.root},
            )

    def test_a_stopped_database_is_started_dumped_and_stopped_again(self):
        docker = FakeDocker(running=False)

        dump = self.snapshot(docker)

        self.assertIsNotNone(dump, "the dump was skipped")
        self.assertTrue(dump.exists() and dump.stat().st_size > 0)
        self.assertTrue(docker.ran("compose", "up", "-d", "proj-db"))
        self.assertTrue(docker.ran("compose", "stop", "proj-db"))
        self.assertFalse(docker.running, "the database was left running")

    def test_a_stopped_mysql_database_is_dumped_too(self):
        docker = FakeDocker(running=False)

        dump = self.snapshot(docker, db_type="mysql")

        self.assertIsNotNone(dump)
        self.assertTrue(docker.ran("exec", "proj-db", "mysqldump"))
        self.assertFalse(docker.running)

    def test_a_running_database_is_dumped_without_being_restarted_or_stopped(self):
        docker = FakeDocker(running=True)

        dump = self.snapshot(docker)

        self.assertIsNotNone(dump)
        self.assertFalse(docker.ran("compose", "up"))
        self.assertFalse(docker.ran("compose", "stop"))
        self.assertTrue(docker.running)

    def test_a_database_that_cannot_start_fails_the_snapshot_with_exit_3(self):
        docker = FakeDocker(running=False, can_start=False)

        with self.assertRaises(SystemExit) as raised:
            self.snapshot(docker)

        self.assertEqual(raised.exception.code, 3)
        self.assertFalse((self.snap_dir / "database.sql").exists())


if __name__ == "__main__":
    unittest.main()
