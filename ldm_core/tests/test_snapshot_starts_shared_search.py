"""A snapshot of a stopped project must include its search index (LDM-#2744).

With shared search, `ldm snapshot` of a project whose containers were all
stopped found `liferay-search-global` stopped too, skipped the search snapshot
without a message, and reported success. Restoring that snapshot cleared the
project's indices with nothing to put back.

These drive the real `cmd_snapshot` with Docker faked: shared search is
started for the snapshot and stopped again, or the snapshot fails loudly.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

from ldm_core.tests.test_snapshot import MockSnapshotManager

DOCKER = ["docker"]
SEARCH_PS = ["docker", "ps", "-q", "-f", "name=^liferay-search-global$"]


class _Search:
    """`liferay-search-global` and its snapshot API, as Docker answers them."""

    def __init__(self, running):
        self.running = running
        self.events: list[str] = []

    def __call__(self, argv, *_a, **_k):
        if argv[:2] == ["docker", "ps"]:
            # Any unanchored or differently-anchored filter is a different
            # question; answer it as "no".
            return "abc123\n" if self.running and argv == SEARCH_PS else ""
        if "PUT" in argv and any("_snapshot/liferay_backup/" in a for a in argv):
            self.events.append("snapshot" if self.running else "snapshot-on-stopped")
            return '{"accepted":true}'
        if any("_snapshot/liferay_backup/" in str(a) for a in argv):
            self.events.append("wait")
            return '{"snapshots":[{"state":"SUCCESS"}]}'.replace(" ", "")
        return ""

    def start(self, **_kw):
        self.events.append("start")
        self.running = True
        return True

    def stop(self, *_a, **_k):
        self.events.append("stop")
        self.running = False
        return ""


class SnapshotHarness(unittest.TestCase):
    meta: ClassVar[dict] = {"use_shared_search": "true", "tag": "x"}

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
        self.infra = MagicMock()
        self.infra.scan_running_projects.return_value = []
        # MockSnapshotManager declares no `infra`; the real manager does.
        setattr(self.manager, "infra", self.infra)  # noqa: B010

    def snapshot(self, search):
        snap = self.manager.snapshot
        self.infra.ensure_global_search_started.side_effect = search.start
        self.recorded: dict = {}

        def metadata(*args, **_k):
            self.recorded["search_snapshot"] = args[-1]

        with (
            patch.object(self.manager, "run_command", side_effect=search),
            patch.object(self.manager, "detect_project_path", return_value=self.root),
            patch.object(self.manager, "setup_paths", return_value=self.paths),
            patch.object(self.manager, "read_meta", return_value=dict(self.meta)),
            patch.object(self.manager, "verify_runtime_environment"),
            patch(
                "ldm_core.docker_service.DockerService.get_docker_cmd_prefix",
                return_value=DOCKER,
            ),
            patch(
                "ldm_core.docker_service.DockerService.get_compose_cmd_prefix",
                return_value=None,
            ),
            patch("ldm_core.docker_service.DockerService.stop", search.stop),
            patch.object(snap.database, "_snapshot_database", return_value=None),
            patch.object(snap.custom_containers, "_snapshot_custom_containers"),
            patch.object(snap.volumes, "_dehydrate_named_volumes"),
            patch("ldm_core.runtime.portal_patches.discover_patches"),
            patch.object(
                snap.archive, "_create_archive", return_value=self.root / "none.tgz"
            ),
            patch.object(
                snap.archive, "_generate_snapshot_metadata", side_effect=metadata
            ),
            patch("time.sleep"),
        ):
            snap.cmd_snapshot("proj", name="test")


class AStoppedSharedSearchIsStartedForTheSnapshot(SnapshotHarness):
    def test_search_is_started_snapshotted_and_stopped_again(self):
        search = _Search(running=False)

        self.snapshot(search)

        self.assertEqual(search.events, ["start", "snapshot", "wait", "stop"])
        self.assertTrue(self.recorded["search_snapshot"])
        self.assertFalse(search.running, "search was left running")

    def test_left_running_when_another_project_runs(self):
        search = _Search(running=False)
        self.infra.scan_running_projects.return_value = [("other", "local")]

        self.snapshot(search)

        self.assertNotIn("stop", search.events)
        self.assertTrue(search.running)

    def test_left_running_when_running_projects_cannot_be_checked(self):
        search = _Search(running=False)
        self.infra.scan_running_projects.side_effect = RuntimeError("no answer")

        self.snapshot(search)

        self.assertNotIn("stop", search.events)

    def test_a_search_that_was_running_is_not_started_or_stopped(self):
        search = _Search(running=True)

        self.snapshot(search)

        self.assertEqual(search.events, ["snapshot", "wait"])
        self.infra.ensure_global_search_started.assert_not_called()

    def test_a_search_that_cannot_start_fails_the_snapshot(self):
        search = _Search(running=False)
        self.infra.ensure_global_search_started.return_value = False

        with (
            patch.object(self.manager, "run_command", side_effect=search),
            patch(
                "ldm_core.docker_service.DockerService.get_docker_cmd_prefix",
                return_value=DOCKER,
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            self.manager.snapshot.search._snapshot_search(
                dict(self.meta), self.root, "20261223_120000", "proj"
            )

        self.assertEqual(raised.exception.code, 3)
        self.assertNotIn("snapshot-on-stopped", search.events)


class SidecarSearchIsUntouched(SnapshotHarness):
    meta: ClassVar[dict] = {"use_shared_search": "false", "tag": "x"}

    def test_no_shared_search_is_started(self):
        search = _Search(running=False)

        self.snapshot(search)

        self.infra.ensure_global_search_started.assert_not_called()
        self.assertEqual(search.events, [])


if __name__ == "__main__":
    unittest.main()
