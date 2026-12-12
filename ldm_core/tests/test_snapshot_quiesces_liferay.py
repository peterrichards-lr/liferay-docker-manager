"""LDM-#2667: a snapshot must not copy the OSGi state out of a running Liferay.

`ldm snapshot` copied the `-state` volume while Liferay was running. When
Equinox was mid-write the copy was torn, and the first boot after restoring it
waited for ever on /classic-theme and /cms-theme. Stopping Liferay before the
snapshot removed the hang in 14 of 14 CI jobs (it hung in about 1 in 3 before).

The fake below is Docker Compose. No real Docker is touched.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core.tests.test_snapshot import MockSnapshotManager

COMPOSE = ["docker", "compose"]


class _Compose:
    """Docker Compose for one project. `events` records, in order, every
    Liferay stop/start and every snapshot step, so a test can assert which
    happened first."""

    def __init__(self, liferay_running):
        self.liferay_running = liferay_running
        self.events = []
        self.calls = []

    def __call__(self, argv, *_args, **_kwargs):
        self.calls.append(argv)
        if argv[:2] != COMPOSE:
            return ""
        if argv[2:] == ["ps", "-q", "--status", "running", "liferay"]:
            return "c0ffee\n" if self.liferay_running else ""
        if argv[2] == "stop" and argv[-1] == "liferay":
            self.liferay_running = False
            self.events.append(("stop", argv))
            return ""
        if argv[2:] == ["start", "liferay"]:
            self.liferay_running = True
            self.events.append(("start", argv))
            return ""
        return ""


class ASnapshotStopsARunningLiferay(unittest.TestCase):
    def setUp(self):
        self.manager = MockSnapshotManager()
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.paths = {
            "root": self.root,
            "backups": self.root / "snapshots",
            "state": self.root / "osgi" / "state",
            "data": self.root / "data",
        }

    def snapshot(self, compose, fail_in_archive=False):
        snap = self.manager.snapshot

        def step(name):
            def record(*_a, **_k):
                compose.events.append(
                    (name, "liferay running" if compose.liferay_running else "")
                )
                if name == "archive" and fail_in_archive:
                    raise RuntimeError("disk full")
                return self.root / "files.tar.gz"

            return record

        with (
            patch.object(self.manager, "run_command", side_effect=compose),
            patch.object(self.manager, "detect_project_path", return_value=self.root),
            patch.object(self.manager, "setup_paths", return_value=self.paths),
            patch.object(self.manager, "read_meta", return_value={"tag": "x"}),
            patch.object(self.manager, "verify_runtime_environment"),
            patch(
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                return_value=COMPOSE,
            ),
            patch.object(snap.search, "_snapshot_search", return_value=None),
            patch.object(snap.database, "_snapshot_database", side_effect=step("db")),
            patch.object(snap.custom_containers, "_snapshot_custom_containers"),
            patch.object(
                snap.volumes, "_dehydrate_named_volumes", side_effect=step("state")
            ),
            patch("ldm_core.runtime.portal_patches.discover_patches"),
            patch.object(snap.archive, "_create_archive", side_effect=step("archive")),
            patch.object(snap.archive, "_generate_snapshot_metadata"),
        ):
            snap.cmd_snapshot("proj", name="test")

    def test_the_state_is_copied_only_after_liferay_has_stopped(self):
        compose = _Compose(liferay_running=True)

        self.snapshot(compose)

        kinds = [e[0] for e in compose.events]
        self.assertEqual(kinds, ["stop", "db", "state", "archive", "start"])
        for name, running in compose.events:
            if name in ("db", "state", "archive"):
                self.assertEqual(running, "", f"{name} ran while Liferay was up")

    def test_only_liferay_is_stopped_and_it_gets_time_to_shut_down(self):
        compose = _Compose(liferay_running=True)

        self.snapshot(compose)

        stop = compose.events[0][1]
        self.assertEqual(stop[-1], "liferay")
        grace = int(stop[stop.index("-t") + 1])
        self.assertGreater(grace, 10, "Docker's default 10 s kills Liferay mid-write")

    def test_liferay_is_started_again_when_the_snapshot_fails(self):
        compose = _Compose(liferay_running=True)

        with self.assertRaises(RuntimeError):
            self.snapshot(compose, fail_in_archive=True)

        self.assertEqual(compose.events[-1][0], "start")
        self.assertTrue(compose.liferay_running)

    def test_a_stopped_liferay_is_neither_stopped_nor_started(self):
        compose = _Compose(liferay_running=False)

        self.snapshot(compose)

        kinds = [e[0] for e in compose.events]
        self.assertEqual(kinds, ["db", "state", "archive"])


if __name__ == "__main__":
    unittest.main()
