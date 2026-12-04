"""Batch client extensions are held back from a project's first boot (LDM-#2614).

ldm-cx-samples CI, v2.27.0, 2 of 4 boots: `ecopulse-batch` imported its object
definitions on `[main]` while the portal was still starting (tasks 101-107 at
09:48:01-03, Tomcat up at 09:48:09). The objects were created and approved,
but `/o/c/energysectors` and `/o/c/greeninitiatives` answered 404 for the
rest of the run. Redeploying the batch on the running portal brought them
back at once.

Site initializers have been held back from the first boot since LDM-#1779,
for the same class of reason. Batch extensions now go with them: parked
wherever a zip is written before that boot, deployed first once the portal is
healthy, and only then the initializers (after the LDM-#2578 batch wait).

Two ways in are covered:
- the pack, import and restore paths park the zip (`should_defer_zip`);
- for a zip that arrived some other way -- a samples package packed by an
  older LDM -- `_hold_back_for_first_boot` moves it out before the stack
  starts, but only while the project carries `first_boot_pending`.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.pipelines.run import FIRST_BOOT_PENDING, _hold_back_for_first_boot
from ldm_core.runtime.readiness import _clear_first_boot_pending
from ldm_core.snapshot.archive import _stateless_site_initializers
from ldm_core.tests.test_batch_before_site_initializers import (
    PRE8_LOG,
    _batch_zip,
    _plain_zip,
    _Project,
    initialized,
)
from ldm_core.tests.test_site_initializer_deferral import _site_initializer_zip
from ldm_core.workspace.site_initializers import (
    deferred_dir,
    deploy_pending,
    hold_back_for_first_boot,
    is_batch_zip,
    pending,
    should_defer_zip,
)


class _Root(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.cx = self.root / "osgi" / "client-extensions"
        self.cx.mkdir(parents=True)

    def first_boot_zips(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        _site_initializer_zip(self.cx / "ecopulse-site-initializer.zip")
        _plain_zip(self.cx / "ecopulse-theme.zip")


class TheDetector(_Root):
    def test_a_batch_zip_is_deferred(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        self.assertTrue(is_batch_zip(self.cx / "ecopulse-batch.zip"))
        self.assertTrue(should_defer_zip(self.cx / "ecopulse-batch.zip"))

    def test_a_static_extension_is_not(self):
        _plain_zip(self.cx / "ecopulse-theme.zip")
        self.assertFalse(should_defer_zip(self.cx / "ecopulse-theme.zip"))

    def test_an_unreadable_zip_is_not(self):
        (self.cx / "broken.zip").write_bytes(b"not a zip")
        self.assertFalse(should_defer_zip(self.cx / "broken.zip"))


class TheStatelessPackage(_Root):
    def test_it_parks_the_batch_with_the_initializer(self):
        self.first_boot_zips()
        self.assertEqual(
            ["ecopulse-batch.zip", "ecopulse-site-initializer.zip"],
            sorted(_stateless_site_initializers(self.root)),
        )


class TheRunTimeHoldBack(_Root):
    def test_a_new_project_keeps_batch_and_initializer_out_of_the_first_boot(self):
        self.first_boot_zips()
        _hold_back_for_first_boot({"root": self.root}, {FIRST_BOOT_PENDING: "true"})
        self.assertEqual(
            ["ecopulse-theme.zip"], sorted(p.name for p in self.cx.glob("*.zip"))
        )
        self.assertEqual(
            ["ecopulse-batch.zip", "ecopulse-site-initializer.zip"],
            [p.name for p in pending(self.root)],
        )

    def test_an_existing_project_is_left_alone(self):
        """No marker: its extensions are imported already, and moving them out
        would make Liferay import them again (LDM-#2588)."""
        self.first_boot_zips()
        _hold_back_for_first_boot({"root": self.root}, {})
        self.assertEqual(3, len(list(self.cx.glob("*.zip"))))
        self.assertEqual([], pending(self.root))

    def test_it_returns_what_it_staged(self):
        self.first_boot_zips()
        self.assertEqual(
            ["ecopulse-batch.zip", "ecopulse-site-initializer.zip"],
            hold_back_for_first_boot(self.root),
        )


class TheDeployment(_Project):
    def test_the_batch_goes_in_before_the_wait_and_the_initializer_after(self):
        staged = deferred_dir(self.root)
        staged.mkdir(parents=True)
        _batch_zip(staged / "ecopulse-batch.zip")
        _plain_zip(staged / "ecopulse-site-initializer.zip")
        batch = self.cx / "ecopulse-batch.zip"
        initializer = self.cx / "ecopulse-site-initializer.zip"
        order = []

        def waited(*_a, **_kw):
            order.append(("wait", batch.exists(), initializer.exists()))
            return True

        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            # The site is initialised only once its initializer is deployed.
            if initializer.exists():
                return PRE8_LOG + initialized("EcoPulse Smart City")
            return PRE8_LOG

        self.manager.run_command.side_effect = run
        with (
            patch(
                "ldm_core.workspace.site_initializers.wait_for_batch_imports",
                side_effect=waited,
            ),
            patch(
                "ldm_core.workspace.site_initializers.is_site_initializer_zip",
                side_effect=lambda p: p.name == "ecopulse-site-initializer.zip",
            ),
            patch(
                "ldm_core.workspace.site_initializers.wait_for_site_initializers",
                return_value=True,
            ),
            patch("time.sleep"),
        ):
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )

        self.assertEqual([("wait", True, False)], order)
        self.assertEqual(
            ["ecopulse-batch.zip", "ecopulse-site-initializer.zip"], deployed
        )
        self.assertTrue(initializer.is_file())
        self.assertEqual([], pending(self.root))

    def test_a_batch_alone_is_deployed_and_waited_on(self):
        staged = deferred_dir(self.root)
        staged.mkdir(parents=True)
        _batch_zip(staged / "ecopulse-batch.zip")
        with patch(
            "ldm_core.workspace.site_initializers.wait_for_batch_imports",
            return_value=True,
        ) as wait:
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )
        self.assertEqual(["ecopulse-batch.zip"], deployed)
        self.assertTrue((self.cx / "ecopulse-batch.zip").is_file())
        wait.assert_called_once()


class TheMarker(unittest.TestCase):
    def test_readiness_clears_it_in_memory_and_on_disk(self):
        manager = MagicMock()
        manager.read_meta.return_value = {"port": "8080", FIRST_BOOT_PENDING: "true"}
        meta = {FIRST_BOOT_PENDING: "true"}
        _clear_first_boot_pending(manager, Path("/proj"), meta)
        self.assertNotIn(FIRST_BOOT_PENDING, meta)
        manager.write_meta.assert_called_once_with(Path("/proj"), {"port": "8080"})

    def test_nothing_is_written_when_it_was_never_set(self):
        manager = MagicMock()
        _clear_first_boot_pending(manager, Path("/proj"), {})
        manager.write_meta.assert_not_called()


if __name__ == "__main__":
    unittest.main()
