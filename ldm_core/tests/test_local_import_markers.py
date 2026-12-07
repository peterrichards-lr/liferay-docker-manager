"""A local `.ldmp` import sets the markers a GitHub/quickstart import sets (LDM-#2639).

There are two import paths. `importer._hydrate_ldm_package_to_project` (a
GitHub release, quickstart) wrote `first_boot_pending`,
`creation_announcement_pending` and `restored_from_package`;
`pipelines/import_pipeline.ProjectSetupStage` (`ldm import <file.ldmp>`) wrote
none of them. Found by the LDM-#2610 round-trip check on v2.27.2-pre.2: the
copy's first boot left the package's `deploy/` fragment collection in place,
and Liferay refused it mid-startup -- LDM-#2619's failure on the path #2619's
verification never took.

Both paths are driven through the real code here.
"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from ldm_core.pipelines.run import (
    CREATION_ANNOUNCEMENT_PENDING,
    CREATION_MODES_KEPT,
    FIRST_BOOT_PENDING,
)
from ldm_core.tests.test_workspace import MockWorkspaceManager

RESTORED = "restored_from_package"


class TheLocalImport(unittest.TestCase):
    """`ProjectSetupStage`: `ldm import <file>`."""

    def setUp(self):
        self._td = TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.project_path = self.tmp / "copy"

    def run_stage(self, *, ldmp=True, existing=False, answer=None):
        from ldm_core.pipelines.import_pipeline import (
            ImportPipelineContext,
            ProjectSetupStage,
        )

        backup_dir = self.tmp / "extract"
        backup_dir.mkdir(exist_ok=True)
        if ldmp:
            (backup_dir / "meta").write_text(json.dumps({"tag": "2026.q1.7-lts"}))
        if existing:
            self.project_path.mkdir()
            (self.project_path / "meta").write_text(json.dumps({"tag": "x"}))

        manager = MagicMock()
        manager.non_interactive = answer is None
        manager.args = MagicMock(
            project="copy",
            project_flag=None,
            host_name=None,
            ssl=None,
            port=None,
            db=None,
        )
        manager.detect_project_path.return_value = self.project_path
        manager.setup_paths.return_value = {"root": self.project_path}
        manager.read_meta.side_effect = lambda p: (
            json.loads((backup_dir / "meta").read_text())
            if p == backup_dir and ldmp
            else {}
        )
        context = ImportPipelineContext(manager=manager)
        context.set("backup_dir", backup_dir)
        context.set("source_resolved", self.tmp / "pkg.ldmp")
        with (
            patch("ldm_core.pipelines.import_pipeline.UI") as ui,
            patch.object(ProjectSetupStage, "_record_linked_workspace"),
            patch.object(ProjectSetupStage, "_resolve_cloud_project_id"),
        ):
            if answer is not None:
                ui.ask.return_value = answer
            ProjectSetupStage().execute(context)
        return manager.write_meta.call_args.args[1]

    def test_a_new_project_gets_every_marker(self):
        meta = self.run_stage()
        self.assertEqual(meta.get(FIRST_BOOT_PENDING), "true")
        self.assertEqual(meta.get(CREATION_ANNOUNCEMENT_PENDING), "true")
        self.assertEqual(meta.get(RESTORED), "true")

    def test_an_overwrite_is_a_first_boot_that_keeps_its_modes(self):
        """`-y` over an existing project overwrites it, as `--replace` does on
        the hydrate path."""
        meta = self.run_stage(existing=True)
        self.assertEqual(meta.get(FIRST_BOOT_PENDING), "true")
        self.assertEqual(meta.get(CREATION_ANNOUNCEMENT_PENDING), CREATION_MODES_KEPT)

    def test_skip_existing_keeps_the_project_as_it_was(self):
        meta = self.run_stage(existing=True, answer="N")
        self.assertNotIn(FIRST_BOOT_PENDING, meta)
        self.assertNotIn(CREATION_ANNOUNCEMENT_PENDING, meta)
        self.assertEqual(meta.get(RESTORED), "true")

    def test_a_workspace_import_is_not_a_package(self):
        meta = self.run_stage(ldmp=False)
        for key in (FIRST_BOOT_PENDING, CREATION_ANNOUNCEMENT_PENDING, RESTORED):
            self.assertNotIn(key, meta)


class TheReleaseAssetImport(unittest.TestCase):
    """`_hydrate_ldm_package_to_project` keeps setting them after the move to
    the shared helper."""

    def setUp(self):
        self.manager = MockWorkspaceManager()
        self.manager.args.port = None
        self.manager.args.host_name = None
        self.manager.args.ssl = None
        self.manager.args.replace = False
        self._td = TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.project_dir = Path(self._td.name) / "dsr"
        self.project_dir.mkdir()

    def hydrate(self):
        from ldm_core.workspace.importer import _hydrate_ldm_package_to_project

        with patch.object(MockWorkspaceManager, "verify_runtime_environment"):
            _hydrate_ldm_package_to_project(
                self.manager.workspace,
                self.project_dir,
                "dsr",
                {"tag": "2026.q1.7-lts"},
                Path(self._td.name) / "extract",
            )
        return self.manager.read_meta(self.project_dir)

    def test_a_new_project_gets_every_marker(self):
        meta = self.hydrate()
        self.assertEqual(meta.get(FIRST_BOOT_PENDING), "true")
        self.assertEqual(meta.get(CREATION_ANNOUNCEMENT_PENDING), "true")
        self.assertEqual(meta.get(RESTORED), "true")

    def test_an_existing_project_without_replace_is_only_marked_restored(self):
        self.manager.write_meta(self.project_dir, {"tag": "x", "ldm_version": "1"})
        meta = self.hydrate()
        self.assertNotIn(FIRST_BOOT_PENDING, meta)
        self.assertEqual(meta.get(RESTORED), "true")


if __name__ == "__main__":
    unittest.main()
