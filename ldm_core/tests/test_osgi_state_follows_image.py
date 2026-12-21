"""LDM-#2564: OSGi state is restored only onto the image that built it.

A 2026.q4.1 seed's OSGi state hung startup ("Waiting on startup required
bundles to activate: prism-theme, classic-theme, cms-theme"). It came back on
every run because `_hydrate_named_volumes` re-filled the volume from the
project's osgi/state folder; `--clean-state` was never passed to anything and
removed a volume name no project has; `--vanilla` left the folder alone.

These drive the real CLI dispatch, the real run stage, the real `cmd_start`
and the real helpers -- Docker itself is faked.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.cli import _build_command_map, get_parser, preprocess_args
from ldm_core.snapshot import osgi_state


def _parse(*argv):
    return get_parser()[0].parse_args(preprocess_args(["ldm", *argv])[1:])


class TheImageRecord(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state / "org.eclipse.osgi").mkdir()

    def test_no_record_is_not_usable(self):
        """Every seed and snapshot made before this fix: skipped once."""
        usable, why = osgi_state.state_matches_image(self.state, "sha256:a")
        self.assertFalse(usable)
        self.assertIn("records no Liferay image", why)

    def test_the_same_image_is_usable(self):
        osgi_state.record_image_id(self.state, "sha256:a")
        self.assertEqual(
            osgi_state.state_matches_image(self.state, "sha256:a"), (True, "")
        )

    def test_another_build_of_the_tag_is_not(self):
        osgi_state.record_image_id(self.state, "sha256:a")
        usable, why = osgi_state.state_matches_image(self.state, "sha256:b")
        self.assertFalse(usable)
        self.assertIn("different Liferay image build", why)

    def test_an_image_that_cannot_be_inspected_is_not_trusted(self):
        osgi_state.record_image_id(self.state, "sha256:a")
        self.assertFalse(osgi_state.state_matches_image(self.state, None)[0])


# LDM-#2764: `docker image inspect` for liferay/dxp:2026.q3.11, as each image
# store reports it. The seed records the registry digest (`18502c54...`).
_INDEX = "sha256:18502c54c89b93b5eb012e7efc08d59cfb601fcc801216461285f7bc84d3611e"
_CONFIG = "sha256:5288285a623116253221d7b58a96f176e7026c827033fe39490cdbaa1cc4d753"
_CLASSIC = f"{_CONFIG} liferay/dxp@{_INDEX}\n"
_CONTAINERD = f"{_INDEX} liferay/dxp@{_INDEX}\n"


class EitherImageStore(unittest.TestCase):
    """The same image is recognised whichever image store Docker uses."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state / "org.eclipse.osgi").mkdir()

    def _ids(self, inspect_output, pull=True):
        with patch.object(
            osgi_state.subprocess, "check_output", return_value=inspect_output
        ):
            return osgi_state.local_image_ids("liferay/dxp:2026.q3.11", [], pull)

    def test_a_seed_matches_on_the_classic_store(self):
        osgi_state.record_image_id(self.state, _INDEX)
        self.assertEqual(
            osgi_state.state_matches_image(self.state, self._ids(_CLASSIC)),
            (True, ""),
        )

    def test_a_seed_matches_on_the_containerd_store(self):
        osgi_state.record_image_id(self.state, _INDEX)
        self.assertEqual(
            osgi_state.state_matches_image(self.state, self._ids(_CONTAINERD)),
            (True, ""),
        )

    def test_a_record_of_the_config_digest_still_matches(self):
        """Snapshots taken on a classic store before this fix recorded `.Id`."""
        osgi_state.record_image_id(self.state, _CONFIG)
        self.assertTrue(
            osgi_state.state_matches_image(self.state, self._ids(_CLASSIC))[0]
        )

    def test_another_build_still_does_not_match(self):
        osgi_state.record_image_id(self.state, "sha256:" + "0" * 64)
        self.assertFalse(
            osgi_state.state_matches_image(self.state, self._ids(_CLASSIC))[0]
        )

    def test_the_registry_digest_is_what_is_recorded(self):
        with patch.object(osgi_state.subprocess, "check_output", return_value=_CLASSIC):
            recorded = osgi_state.local_image_id("liferay/dxp:2026.q3.11", [], False)
        self.assertEqual(recorded, _INDEX)

    def test_a_locally_built_image_records_its_id(self):
        self.assertEqual(self._ids("sha256:abc\n", pull=False), ["sha256:abc"])


class WipingTheState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "q41"
        state = self.root / "osgi" / "state" / "org.eclipse.osgi"
        state.mkdir(parents=True)
        (state / "framework.info.1").write_text("stale")
        self.manager = MagicMock()

    def test_the_folder_and_the_real_volume_are_both_cleared(self):
        with (
            patch.object(osgi_state, "clear_volume") as clear,
            patch.object(osgi_state.UI, "warning"),
        ):
            osgi_state.wipe_osgi_state(
                self.manager, self.root, {"container_name": "q41"}, "test"
            )
        self.assertEqual(list((self.root / "osgi" / "state").iterdir()), [])
        self.assertEqual(clear.call_args.args[1], "q41-state")

    def test_persist_mode_has_no_volume_to_clear(self):
        with (
            patch.object(osgi_state, "clear_volume") as clear,
            patch.object(osgi_state.UI, "warning"),
        ):
            osgi_state.wipe_osgi_state(
                self.manager,
                self.root,
                {"container_name": "q41", "persist_osgi": "true"},
                "test",
            )
        clear.assert_not_called()
        self.assertEqual(list((self.root / "osgi" / "state").iterdir()), [])

    def test_a_missing_volume_is_not_created(self):
        """`docker run -v name:/vol` would create one without LDM's labels."""
        run = MagicMock()
        with patch(
            "subprocess.check_call",
            side_effect=osgi_state.subprocess.CalledProcessError(1, "inspect"),
        ):
            osgi_state.clear_volume(run, "q41-state", ["docker"])
        run.assert_not_called()

    def test_an_existing_volume_is_emptied_in_place(self):
        run = MagicMock()
        with patch("subprocess.check_call", return_value=0):
            osgi_state.clear_volume(run, "q41-state", ["docker"])
        argv = run.call_args.args[0]
        self.assertIn("q41-state:/vol", argv)
        self.assertNotIn("rm", argv[:3], "not `docker volume rm`")


class StateOwnedByTheContainersUser(unittest.TestCase):
    """Native Linux: the state Docker wrote belongs to uid 1000, not to the
    user running LDM. The first version of this fix wrote the image record
    with Python there and the CI snapshot died with EACCES."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        (self.state / "org.eclipse.osgi").mkdir(parents=True)

    def test_an_unwritable_folder_routes_the_record_through_a_helper(self):
        run = MagicMock()
        with patch.object(Path, "write_text", side_effect=PermissionError(13, "x")):
            osgi_state.record_image_id(self.state, "sha256:a", run, ["docker"])
        argv = run.call_args.args[0]
        self.assertIn(f"{self.state}:/vol", argv)
        self.assertIn("LDM_IMAGE_ID=sha256:a", argv)

    def test_without_a_helper_it_never_raises(self):
        with patch.object(Path, "write_text", side_effect=PermissionError(13, "x")):
            osgi_state.record_image_id(self.state, "sha256:a")

    def test_what_python_cannot_remove_is_removed_by_a_helper(self):
        run = MagicMock()
        with patch("shutil.rmtree", side_effect=PermissionError(13, "x")):
            osgi_state.empty_dir(self.state, run, ["docker"])
        argv = run.call_args.args[0]
        self.assertIn(f"{self.state}:/vol", argv)
        self.assertIn("find /vol -mindepth 1 -delete", argv)

    def test_a_folder_python_could_empty_needs_no_helper(self):
        run = MagicMock()
        osgi_state.empty_dir(self.state, run, ["docker"])
        run.assert_not_called()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_dehydration_stamps_the_volume_before_copying_it_out(self):
        """The record must travel WITH the state, owned like the state."""
        from ldm_core.snapshot.volumes import VolumesSnapshotService

        order = []
        service = VolumesSnapshotService.__new__(VolumesSnapshotService)
        service.manager = MagicMock()
        service.args = MagicMock(node=None)
        service.manager.target = None
        service.manager.composer.is_using_named_volumes.return_value = True
        service.manager.read_meta.return_value = {"container_name": "q41"}
        service._sync_volume = lambda *a, **_k: order.append(("sync", a[1]))  # type: ignore[method-assign]
        with (
            patch.object(osgi_state, "local_image_id", return_value="sha256:a"),
            patch.object(
                osgi_state,
                "record_in_volume",
                side_effect=lambda _r, vol, *_: order.append(("stamp", vol)),
            ),
        ):
            service._dehydrate_named_volumes(
                {"root": Path("/x"), "data": Path("/x/d"), "state": Path("/x/s")}
            )
        self.assertEqual(
            order,
            [("sync", "q41-data"), ("stamp", "q41-state"), ("sync", "q41-state")],
        )


class CleanStateReachesStart(unittest.TestCase):
    def test_start_passes_it_to_cmd_start(self):
        args = _parse("start", "q41", "--clean-state")
        manager = MagicMock()
        _build_command_map(args, manager)[("start", None)]()
        self.assertIs(manager.runtime.cmd_start.call_args.kwargs["clean_state"], True)

    def test_without_the_flag_it_is_false(self):
        args = _parse("start", "q41")
        manager = MagicMock()
        _build_command_map(args, manager)[("start", None)]()
        self.assertIs(manager.runtime.cmd_start.call_args.kwargs["clean_state"], False)


class CleanStateAndVanillaReachTheRunStage(unittest.TestCase):
    def _run(self, **flags):
        from ldm_core.pipelines.run import EnvironmentSetupStage, RunPipelineContext
        from ldm_core.utils import read_meta, write_meta

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "meta").write_text(
            json.dumps(
                {
                    "project_name": "q41",
                    "container_name": "q41",
                    "tag": "2026.q4.1",
                    "db_type": "postgresql",
                    "port": "8080",
                }
            ),
            encoding="utf-8",
        )
        manager = MagicMock()
        manager.read_meta = lambda p: read_meta(p / "meta" if p.is_dir() else p)
        manager.write_meta = lambda p, m: write_meta(p / "meta" if p.is_dir() else p, m)
        manager.assets._ensure_seeded.return_value = False
        manager.args.command = "run"
        manager.args.no_up = False
        manager.args.clean_state = flags.get("clean_state", False)
        manager.args.vanilla = flags.get("vanilla", False)

        context = RunPipelineContext(manager=manager)
        context.set("project_meta", manager.read_meta(root))
        context.set(
            "paths",
            {k: root / k for k in ("data", "cx", "ce_dir", "deploy", "logs", "files")}
            | {"root": root, "state": root / "osgi" / "state"},
        )
        context.set("is_new_project", False)
        context.set("tag", "2026.q4.1")
        context.set("db_type", "postgresql")
        context.set("project_id", "q41")
        with patch.object(osgi_state, "wipe_osgi_state") as wipe:
            EnvironmentSetupStage().execute(context)
        return wipe, manager

    def test_clean_state_wipes_before_the_volume_is_hydrated(self):
        wipe, _ = self._run(clean_state=True)
        wipe.assert_called_once()
        self.assertIn("--clean-state", wipe.call_args.args[3])

    def test_vanilla_wipes_an_existing_projects_seeded_state(self):
        wipe, _ = self._run(vanilla=True)
        wipe.assert_called_once()
        self.assertIn("--vanilla", wipe.call_args.args[3])

    def test_a_plain_run_does_not_wipe(self):
        wipe, _ = self._run()
        wipe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
