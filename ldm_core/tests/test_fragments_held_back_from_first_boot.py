"""Fragment collections in deploy/ are held back from a project's first boot (LDM-#2619).

ldm-cx-samples CI, LDM v2.27.1 (run 47327089336). `deploy/` held two fragment
collections; Liferay picked them up while the portal was still starting::

    [fileinstall-directory-watcher][FragmentFileInstaller:82] Deploying ecopulse-supplemental-fragments.zip
    [fileinstall-directory-watcher][FragmentFileInstaller:139] Someone may be trying to circumvent the
      permission checker: {companyId=..., name=com.liferay.fragment, primKey=com.liferay.fragment, scope=4}
    [fileinstall-directory-watcher][FragmentFileInstaller:88] Deployed ecopulse-supplemental-fragments.zip successfully

and the Global group then had no fragment collections at all. The same
deploy/ held `activation-key.xml`, which must never move.

They go through the LDM-#2614 first-boot hold-back: parked while the project
carries `first_boot_pending`, put back in deploy/ once the portal is healthy
(the scanner picks runtime drops up), and waited on before the site
initializers.
"""

import itertools
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ldm_core.pipelines.run import FIRST_BOOT_PENDING, _hold_back_for_first_boot
from ldm_core.snapshot.archive import write_stateless_payload
from ldm_core.tests.test_batch_before_site_initializers import _Project
from ldm_core.workspace.site_initializers import (
    deferred_deploy_dir,
    deploy_pending,
    is_fragment_collection_zip,
)

DEPLOYED = (
    "2026-12-04 11:44:05.994 INFO  [fileinstall-directory-watcher]"
    "[FragmentFileInstaller:88] Deployed {name} successfully\n"
)


def _fragment_zip(path):
    """A collection export: <collection>/collection.json, <fragment>/fragment.json."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ecopulse-supplemental/collection.json", '{"name": "EcoPulse"}')
        z.writestr(
            "ecopulse-supplemental/utility-status/fragment.json",
            '{"name": "Utility Status"}',
        )
        z.writestr("ecopulse-supplemental/utility-status/index.html", "<div></div>")
    return path


def _other_zip(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("readme.txt", "not a fragment collection")
    return path


class _Root(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.deploy = self.root / "deploy"
        self.deploy.mkdir(parents=True)

    def deploy_dir_as_shipped(self):
        _fragment_zip(self.deploy / "ecopulse-supplemental-fragments.zip")
        _other_zip(self.deploy / "something-else.zip")
        (self.deploy / "activation-key.xml").write_text("<licence/>")


class TheDetector(_Root):
    def test_a_collection_export_is_one(self):
        zip_path = _fragment_zip(self.deploy / "f.zip")
        self.assertTrue(is_fragment_collection_zip(zip_path))

    def test_other_zips_are_not(self):
        self.assertFalse(is_fragment_collection_zip(_other_zip(self.deploy / "o.zip")))
        (self.deploy / "bad.zip").write_bytes(b"nope")
        self.assertFalse(is_fragment_collection_zip(self.deploy / "bad.zip"))


class TheRunTimeHoldBack(_Root):
    def test_a_new_project_parks_only_the_fragment_collection(self):
        self.deploy_dir_as_shipped()
        _hold_back_for_first_boot({"root": self.root}, {FIRST_BOOT_PENDING: "true"})
        self.assertEqual(
            ["activation-key.xml", "something-else.zip"],
            sorted(p.name for p in self.deploy.iterdir()),
        )
        self.assertEqual(
            ["ecopulse-supplemental-fragments.zip"],
            [p.name for p in deferred_deploy_dir(self.root).iterdir()],
        )

    def test_an_existing_project_is_left_alone(self):
        self.deploy_dir_as_shipped()
        _hold_back_for_first_boot({"root": self.root}, {})
        self.assertEqual(3, len(list(self.deploy.iterdir())))
        self.assertFalse(deferred_deploy_dir(self.root).exists())


class TheStatelessPackage(_Root):
    def test_a_parked_collection_ships_in_deploy(self):
        parked = deferred_deploy_dir(self.root)
        parked.mkdir(parents=True)
        _fragment_zip(parked / "ecopulse-supplemental-fragments.zip")
        dst = Path(self._tmp.name) / "files.tar.gz"
        write_stateless_payload(self.root, dst)
        with tarfile.open(dst) as tar:
            names = tar.getnames()
        self.assertIn("deploy/ecopulse-supplemental-fragments.zip", names)
        self.assertFalse(any(".ldm/deferred-deploy" in n for n in names), names)


class TheDeployment(_Project):
    def setUp(self):
        super().setUp()
        self.deploy = self.root / "deploy"
        parked = deferred_deploy_dir(self.root)
        parked.mkdir(parents=True)
        _fragment_zip(parked / "ecopulse-supplemental-fragments.zip")
        self.zip_name = "ecopulse-supplemental-fragments.zip"

    def _deploy(self, log_after_drop):
        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            dropped = (self.deploy / self.zip_name).exists()
            return log_after_drop if dropped else ""

        self.manager.run_command.side_effect = run
        with (
            patch("time.sleep"),
            patch(
                "ldm_core.workspace.site_initializers.wait_for_batch_imports",
                return_value=True,
            ),
        ):
            return deploy_pending(
                self.manager,
                self.root,
                {"cx": self.cx, "deploy": self.deploy},
                self.meta,
            )

    def test_it_goes_back_into_deploy_once_the_portal_is_ready(self):
        deployed = self._deploy(DEPLOYED.format(name=self.zip_name))
        self.assertEqual([self.zip_name], deployed)
        self.assertTrue((self.deploy / self.zip_name).is_file())
        self.assertEqual([], list(deferred_deploy_dir(self.root).iterdir()))

    def test_it_waits_for_liferay_to_report_it_deployed(self):
        clock = itertools.count(0, 30)  # each poll advances 30s
        with (
            patch("ldm_core.workspace.site_initializers.UI.warning") as warning,
            patch(
                "ldm_core.workspace.site_initializers.time.monotonic",
                side_effect=lambda: next(clock),
            ),
        ):
            self._deploy("nothing about fragments\n")
        messages = " ".join(str(c.args[0]) for c in warning.call_args_list)
        self.assertIn("not reported deployed", messages)


if __name__ == "__main__":
    unittest.main()
