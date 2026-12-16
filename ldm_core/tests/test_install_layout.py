"""Which layout LDM runs in, and how it starts itself again (LDM-#2714).

The self-contained layout is built for real in a temp folder: python/bin/
python3.13 (never run), bin/ldm and BUILD.json. Only `sys.executable`,
`sys.argv` and `sys.frozen` are patched, the way the process sets them.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core import install_layout as layout


def make_standalone(base: Path, version: str = "2.28.0") -> Path:
    root = base / "liferay" / "ldm"
    (root / "python" / "bin").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / "python" / "bin" / "python3.13").write_text("")
    (root / "python" / "bin" / "python3").symlink_to("python3.13")
    (root / "bin" / "ldm").write_text("#!/bin/sh\n")
    (root / "BUILD.json").write_text(json.dumps({"ldm": version}))
    sp = root / "python" / "lib" / "python3.13" / "site-packages" / "ldm_core"
    sp.mkdir(parents=True)
    (sp / "__main__.py").write_text("")
    return root


class Layouts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        self.root = make_standalone(self.tmp)
        self.main_py = str(
            self.root / "python/lib/python3.13/site-packages/ldm_core/__main__.py"
        )

    def as_standalone(self):
        return patch.multiple(
            sys,
            executable=str(self.root / "python" / "bin" / "python3"),
            argv=[self.main_py, "doctor"],
            create=True,
        )

    def test_standalone_is_recognised_through_the_python3_symlink(self):
        with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
            self.assertEqual(layout.standalone_root(), self.root.resolve())
            self.assertFalse(layout.is_source_checkout())
            self.assertEqual(
                layout.launcher_path(), self.root.resolve() / "bin" / "ldm"
            )
            self.assertEqual(
                layout.ldm_self_cmd(),
                [sys.executable, "-I", "-m", "ldm_core"],
            )

    def test_a_python_without_the_marker_is_not_standalone(self):
        (self.root / "BUILD.json").unlink()
        with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(layout.standalone_root())
            # And argv[0] is a .py file, so it is a source run: the old rule.
            self.assertTrue(layout.is_source_checkout())

    def test_source_checkout(self):
        with (
            patch.multiple(
                sys,
                executable="/usr/bin/python3",
                argv=["/repo/liferay_docker.py"],
                create=True,
            ),
            patch.object(sys, "frozen", False, create=True),
        ):
            self.assertIsNone(layout.standalone_root())
            self.assertTrue(layout.is_source_checkout())
            self.assertEqual(
                layout.ldm_self_cmd(),
                ["/usr/bin/python3", str(Path("/repo/liferay_docker.py").resolve())],
            )

    def test_zipapp(self):
        with (
            patch.multiple(
                sys,
                executable="/usr/bin/python3",
                argv=["/usr/local/bin/ldm"],
                create=True,
            ),
            patch.object(sys, "frozen", False, create=True),
        ):
            self.assertFalse(layout.is_source_checkout())
            self.assertEqual(
                layout.ldm_self_cmd()[1], str(Path("/usr/local/bin/ldm").resolve())
            )

    def test_frozen_does_not_pass_its_own_path_as_an_argument(self):
        # PyInstaller from PATH: argv[0] is a bare name.
        with (
            patch.multiple(
                sys, executable=r"C:\liferay\ldm\ldm.exe", argv=["ldm"], create=True
            ),
            patch.object(sys, "frozen", True, create=True),
        ):
            self.assertEqual(layout.ldm_self_cmd(), [r"C:\liferay\ldm\ldm.exe"])
            self.assertIsNone(layout.standalone_root())
            self.assertFalse(layout.is_source_checkout())


class CallersUseTheLayout(Layouts):
    """The seams: each caller must go through install_layout."""

    def test_integrity_reports_the_build_not_source(self):
        from ldm_core.utils import verify_executable_checksum

        with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
            status, ok, version = verify_executable_checksum("2.28.0")
        self.assertIn("Self-contained build", status)
        self.assertNotEqual(status, "Source")
        self.assertIs(ok, True)
        self.assertEqual(version, "2.28.0")

    def test_integrity_reads_the_version_from_build_json(self):
        from ldm_core.utils import verify_executable_checksum

        (self.root / "BUILD.json").write_text(json.dumps({"ldm": "2.28.1"}))
        with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
            _status, _ok, version = verify_executable_checksum("2.28.0")
        self.assertEqual(version, "2.28.1")

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_the_mode_check_looks_at_the_launcher(self):
        from ldm_core.diagnostics.upgrade import _exposed_binary

        launcher = self.root / "bin" / "ldm"
        launcher.chmod(0o666)  # writable by others; never run
        with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
            exposed = _exposed_binary(None)
        self.assertIsNotNone(exposed)
        self.assertEqual(exposed[0], launcher.resolve())

    def test_upgrade_refuses_a_standalone_install_rather_than_calling_it_source(self):
        from types import SimpleNamespace

        from ldm_core.diagnostics import upgrade

        handler = MagicMock()
        handler.manager.non_interactive = True
        handler.manager.args = SimpleNamespace(
            repair=True, pre_release=False, version=None, force=False
        )

        def die(message, *_a, **_k):
            raise SystemExit(message)

        with (
            self.as_standalone(),
            patch.object(sys, "frozen", False, create=True),
            patch.object(upgrade.UI, "die", side_effect=die),
            # Past the layout check is the download: reaching it is a failure.
            patch.object(
                upgrade.tempfile,
                "mkstemp",
                side_effect=AssertionError(
                    "went on to download over a self-contained install"
                ),
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            upgrade.run_upgrade(handler)
        self.assertIn("self-contained install", str(ctx.exception.code))
        self.assertNotIn("git pull", str(ctx.exception.code))

    def test_the_dashboard_starts_this_ldm_in_each_layout(self):
        from ldm_core.dashboard import server

        started = []
        with (
            patch.object(
                server.subprocess,
                "Popen",
                side_effect=lambda cmd, **_k: started.append(cmd),
            ),
            patch.object(sys, "platform", "darwin"),
        ):
            with self.as_standalone(), patch.object(sys, "frozen", False, create=True):
                server.run_background_ldm_cmd(["start", "p"])
            with (
                patch.multiple(
                    sys, executable=r"C:\ldm\ldm.exe", argv=["ldm"], create=True
                ),
                patch.object(sys, "frozen", True, create=True),
            ):
                server.run_background_ldm_cmd(["stop", "p"])
        self.assertEqual(
            started[0],
            [
                str(self.root / "python" / "bin" / "python3"),
                "-I",
                "-m",
                "ldm_core",
                "start",
                "p",
            ],
        )
        self.assertEqual(started[1], [r"C:\ldm\ldm.exe", "stop", "p"])


class OldExtractionsAreRemovedOnce(unittest.TestCase):
    def test_all_ldm_extractions_and_locks_go_other_apps_stay(self):
        from ldm_core.shiv_cache import prune_all_extractions

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = "a" * 64, "b" * 64
            for name in (
                f"ldm_{a}",
                f"ldm_{b}",
                "otherapp_" + "c" * 64,
                "ldm_notahash",
            ):
                (root / name).mkdir()
                (root / name / "f").write_text("x" * 100)
            (root / f".ldm_{a}_lock").write_text("")
            removed, freed = prune_all_extractions(root)
            self.assertEqual(removed, 2)
            self.assertEqual(freed, 200)
            self.assertEqual(
                sorted(p.name for p in root.iterdir()),
                ["ldm_notahash", "otherapp_" + "c" * 64],
            )

    def test_shiv_root_honours_the_env(self):
        from ldm_core.shiv_cache import shiv_root

        with patch.dict(os.environ, {"SHIV_ROOT": "/x/y"}):
            self.assertEqual(shiv_root(), Path("/x/y"))


if __name__ == "__main__":
    unittest.main()
