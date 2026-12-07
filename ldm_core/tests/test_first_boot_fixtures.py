"""LDM-#2610: the first-boot fixtures and checks both verify scripts share.

`scripts/first_boot_fixtures.py` builds a batch extension, a site initializer,
a fragment collection and `.ldm/fragment-overrides.json`, then checks what the
round trip did with them. Its checks are what stand between a broken hold-back
and a green verification report, so they are tested here against inputs that
must fail as well as ones that must pass.
"""

import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ldm_core.workspace import site_initializers as si

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "first_boot_fixtures.py"


def _load():
    spec = importlib.util.spec_from_file_location("first_boot_fixtures", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fbf = _load()

GOOD_OUTPUT = "\n".join(
    [
        "ℹ  Deploying batch client extension(s) held back from the first boot: ldm-verify-batch.zip",
        "ℹ  Waiting for 1 batch import task(s) to finish before deploying site initializer(s)...",
        "ℹ  Deploying fragment collection(s) held back from the first boot: ldm-verify-fragments.zip",
        "ℹ  Deploying site initializer(s) held back from the first boot: ldm-verify-site-initializer.zip",
    ]
)


def _quiet(fn, *args):
    with redirect_stdout(io.StringIO()) as out:
        result = fn(*args)
    return result, out.getvalue()


class TheFixturesAreWhatLdmHoldsBack(unittest.TestCase):
    """The checks below mean nothing unless LDM classifies each fixture as the
    kind it stands for -- that classification alone decides the hold-back."""

    _tmp: tempfile.TemporaryDirectory
    root: Path
    cx: Path

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        fbf.build(cls.root)
        cls.cx = cls.root / "osgi" / "client-extensions"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_the_batch_is_a_batch_and_is_held_back(self):
        z = self.cx / fbf.BATCH_ZIP
        self.assertTrue(si.is_batch_zip(z))
        self.assertTrue(si.should_defer_zip(z))
        self.assertEqual(si.expected_batch_tasks(self.cx), 1)

    def test_the_site_initializer_is_one_and_is_held_back(self):
        z = self.cx / fbf.SITE_INITIALIZER_ZIP
        self.assertTrue(si.is_site_initializer_zip(z))
        self.assertTrue(si.should_defer_zip(z))

    def test_the_fragment_zip_is_a_collection(self):
        self.assertTrue(
            si.is_fragment_collection_zip(self.root / "deploy" / fbf.FRAGMENTS_ZIP)
        )

    def test_the_overrides_name_the_initializer_fragment(self):
        overrides = json.loads((self.root / fbf.OVERRIDES_REL).read_text())
        self.assertIn(fbf.harness.FRAGMENT_KEY, overrides)

    def test_no_scratch_is_left_in_the_project(self):
        self.assertFalse((self.root / ".ldm-verify-fixture").exists())


def _package(tmp: Path, payload_names: list[str]) -> Path:
    """A .ldmp whose files.tar.gz holds exactly ``payload_names``."""
    inner = tmp / "files.tar.gz"
    with tarfile.open(inner, "w:gz") as tar:
        for name in payload_names:
            info = tarfile.TarInfo(name)
            info.size = 0
            tar.addfile(info, io.BytesIO(b""))
    pkg = tmp / "p.ldmp"
    with tarfile.open(pkg, "w:gz") as tar:
        tar.add(inner, arcname="files.tar.gz")
    return pkg


COMPLETE = [
    f"osgi/client-extensions/{fbf.STATIC_ZIP}",
    fbf.CONFIG_REL,
    f"osgi/client-extensions/{fbf.BATCH_ZIP}",
    f"osgi/client-extensions/{fbf.SITE_INITIALIZER_ZIP}",
    f"deploy/{fbf.FRAGMENTS_ZIP}",
    fbf.OVERRIDES_REL,
]


class CheckPackage(unittest.TestCase):
    def check(self, names):
        with tempfile.TemporaryDirectory() as tmp:
            report, out = _quiet(fbf.check_package, _package(Path(tmp), names))
        return report.failed, out

    def test_a_complete_package_passes(self):
        failed, out = self.check(COMPLETE)
        self.assertFalse(failed, out)

    def test_overrides_twice_fails(self):
        """LDM-#2608."""
        failed, out = self.check([*COMPLETE, fbf.OVERRIDES_REL])
        self.assertTrue(failed)
        self.assertIn("2 time(s)", out)

    def test_a_missing_fragment_collection_fails(self):
        failed, _ = self.check([n for n in COMPLETE if not n.startswith("deploy/")])
        self.assertTrue(failed)

    def test_a_missing_batch_fails(self):
        failed, _ = self.check([n for n in COMPLETE if fbf.BATCH_ZIP not in n])
        self.assertTrue(failed)

    def test_an_unreadable_package_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, _ = _quiet(fbf.check_package, Path(tmp) / "absent.ldmp")
        self.assertTrue(report.failed)


class CheckBoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        cx = self.root / "osgi" / "client-extensions"
        cx.mkdir(parents=True)
        for name in (fbf.BATCH_ZIP, fbf.SITE_INITIALIZER_ZIP):
            (cx / name).write_bytes(b"")
        (self.root / "meta").write_text(json.dumps({"tag": "x"}))
        fbf.harness.build_overrides(self.root / fbf.OVERRIDES_REL)

    def check(self, output=GOOD_OUTPUT):
        report, out = _quiet(fbf.check_boot, self.root, output)
        return report.failed, out

    def test_a_correct_boot_passes(self):
        failed, out = self.check()
        self.assertFalse(failed, out)

    def test_no_project_fails_rather_than_passing_vacuously(self):
        (self.root / "meta").unlink()
        failed, out = self.check()
        self.assertTrue(failed)
        self.assertIn("not an LDM project", out)

    def test_an_extension_that_was_never_held_back_fails(self):
        lines = [ln for ln in GOOD_OUTPUT.splitlines() if fbf.BATCH_ZIP not in ln]
        failed, _ = self.check("\n".join(lines))
        self.assertTrue(failed)

    def test_out_of_order_fails(self):
        lines = GOOD_OUTPUT.splitlines()
        failed, out = self.check("\n".join([lines[3], lines[0], lines[2]]))
        self.assertTrue(failed)
        self.assertIn("out of order", out)

    def test_a_marker_left_behind_fails(self):
        (self.root / "meta").write_text(json.dumps({"first_boot_pending": "true"}))
        failed, _ = self.check()
        self.assertTrue(failed)

    def test_a_zip_still_parked_fails(self):
        parked = self.root / ".ldm" / "deferred-client-extensions"
        parked.mkdir(parents=True)
        (parked / fbf.BATCH_ZIP).write_bytes(b"")
        failed, _ = self.check()
        self.assertTrue(failed)

    def test_overrides_not_restored_fails(self):
        (self.root / fbf.OVERRIDES_REL).unlink()
        failed, _ = self.check()
        self.assertTrue(failed)


GOOD_LOG = (
    "2026-12-07 14:10:42.991 INFO  [Start Level][InterpolationConfigurationPlugin:135] "
    "Replaced value of configuration property 'homePageURL' for PID "
    f"{fbf.CONFIG_PID}\n"
    "2026-12-07 14:10:52.626 INFO  [fileinstall-directory-watcher][BundleStartStopLogger:66] "
    "STARTED ldmverifystatic_7.4.13 [1527]\n"
)


class CheckLog(unittest.TestCase):
    """The two lines measured on DXP 2026.q1.7-lts on 2026-12-07."""

    def check(self, log):
        report, out = _quiet(fbf.check_log, log)
        return report.failed, out

    def test_both_lines_pass(self):
        failed, out = self.check(GOOD_LOG)
        self.assertFalse(failed, out)

    def test_no_static_start_fails(self):
        failed, _ = self.check(GOOD_LOG.splitlines()[0])
        self.assertTrue(failed)

    def test_no_config_line_fails(self):
        failed, _ = self.check(GOOD_LOG.splitlines()[1])
        self.assertTrue(failed)

    def test_another_pid_does_not_count(self):
        failed, _ = self.check(GOOD_LOG.replace("ldm-verify-config", "someone-else"))
        self.assertTrue(failed)


class TheNewFixturesAreWhatTheyClaim(unittest.TestCase):
    def test_the_static_extension_is_not_held_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            z = fbf.build_static(Path(tmp) / fbf.STATIC_ZIP)
            self.assertFalse(si.should_defer_zip(z))

    def test_the_config_interpolates(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = fbf.build_config(Path(tmp) / "x.config").read_text()
        self.assertIn("$[conf:", body)


class CheckImport(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        parked = self.root / ".ldm" / "deferred-client-extensions"
        parked.mkdir(parents=True)
        for name in (fbf.BATCH_ZIP, fbf.SITE_INITIALIZER_ZIP):
            (parked / name).write_bytes(b"")
        fbf.harness.build_overrides(self.root / fbf.OVERRIDES_REL)
        self.meta = {"first_boot_pending": "true", "restored_from_package": "true"}

    def check(self):
        (self.root / "meta").write_text(json.dumps(self.meta))
        report, out = _quiet(fbf.check_import, self.root)
        return report.failed, out

    def test_a_marked_import_passes(self):
        failed, out = self.check()
        self.assertFalse(failed, out)

    def test_no_first_boot_marker_fails(self):
        """LDM-#2639: what a local import produced before the fix."""
        del self.meta["first_boot_pending"]
        failed, out = self.check()
        self.assertTrue(failed)
        self.assertIn("LDM-#2639", out)

    def test_an_unparked_batch_fails(self):
        (self.root / ".ldm" / "deferred-client-extensions" / fbf.BATCH_ZIP).unlink()
        failed, _ = self.check()
        self.assertTrue(failed)


if __name__ == "__main__":
    unittest.main()
