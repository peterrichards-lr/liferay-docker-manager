"""LDM-#2788: a single-file build says, once per run, that it is unsupported.

The detection under test is the real one (`single_file_build`, built on
`legacy_install` and `install_layout`): only `sys` attributes and the files on
disk are arranged. Nothing here executes a binary; the "binaries" are plain,
non-executable files.
"""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ldm_core import cli
from ldm_core.diagnostics import install_upgrade as iu
from ldm_core.tests.test_install_layout import make_standalone
from ldm_core.ui import UI


class _StopError(Exception):
    pass


class TheSingleFileNoticeFollowsTheInstallLayout(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        # A shiv zipapp in /usr/local/bin, and a one-file ldm.exe.
        self.zipapp = self.tmp / "usr-local-bin" / "ldm"
        self.zipapp.parent.mkdir()
        self.zipapp.write_text("zipapp")  # never run
        self.onefile = self.tmp / "bin" / "ldm.exe"
        self.onefile.parent.mkdir()
        self.onefile.write_text("exe")  # never run
        self.onedir = self.tmp / "liferay" / "ldm-win" / "ldm.exe"
        (self.onedir.parent / "_internal").mkdir(parents=True)
        self.onedir.write_text("exe")  # never run
        env = {k: v for k, v in os.environ.items() if k != "LDM_JSON"}
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        quiet = patch.object(UI, "QUIET_MODE", False)
        quiet.start()
        self.addCleanup(quiet.stop)

    # --- layouts -----------------------------------------------------------

    def _shiv(self):
        return (
            patch.object(iu.sys, "platform", "darwin"),
            patch.object(sys, "frozen", False, create=True),
            patch.multiple(sys, executable="/usr/bin/python3", argv=[str(self.zipapp)]),
        )

    def _standalone(self):
        root = make_standalone(self.tmp / "s")
        main_py = root / "python/lib/python3.13/site-packages/ldm_core/__main__.py"
        return (
            patch.object(iu.sys, "platform", "darwin"),
            patch.object(sys, "frozen", False, create=True),
            patch.multiple(
                sys,
                executable=str(root / "python" / "bin" / "python3"),
                argv=[str(main_py)],
            ),
        )

    def _windows(self, exe):
        return (
            patch.object(iu.sys, "platform", "win32"),
            patch.object(sys, "frozen", True, create=True),
            patch.multiple(sys, executable=str(exe), argv=[str(exe)]),
        )

    def _warn(self, layout, **args):
        ns = SimpleNamespace(
            command=args.pop("command", "run"),
            subcommand=args.pop("subcommand", None),
            json=args.pop("json", False),
        )
        out, err = io.StringIO(), io.StringIO()
        a, b, c = layout
        with a, b, c, redirect_stdout(out), redirect_stderr(err):
            printed = iu.warn_single_file_build(ns)
        return printed, out.getvalue(), err.getvalue()

    # --- detection -----------------------------------------------------------

    def test_a_shiv_zipapp_is_a_single_file_build(self):
        a, b, c = self._shiv()
        with a, b, c:
            self.assertEqual(iu.single_file_build(), self.zipapp.resolve())

    def test_a_windows_one_file_exe_is_a_single_file_build(self):
        a, b, c = self._windows(self.onefile)
        with a, b, c:
            self.assertEqual(iu.single_file_build(), self.onefile.resolve())

    def test_the_installed_builds_are_not(self):
        for layout in (self._standalone(), self._windows(self.onedir)):
            a, b, c = layout
            with a, b, c:
                self.assertIsNone(iu.single_file_build())

    # --- the notice ------------------------------------------------------------

    def test_a_single_file_build_warns_once_on_stderr(self):
        for layout in (self._shiv(), self._windows(self.onefile)):
            printed, out, err = self._warn(layout)
            self.assertTrue(printed)
            self.assertEqual(out, "")
            self.assertEqual(err.count("unsupported"), 1)
            self.assertIn("end of January 2027", err)
            self.assertIn("ldm upgrade", err)

    def test_the_installed_builds_say_nothing(self):
        for layout in (self._standalone(), self._windows(self.onedir)):
            printed, out, err = self._warn(layout)
            self.assertFalse(printed)
            self.assertEqual((out, err), ("", ""))

    def test_json_output_is_never_polluted(self):
        printed, out, err = self._warn(self._shiv(), json=True)
        self.assertFalse(printed)
        self.assertEqual((out, err), ("", ""))
        with patch.dict(os.environ, {"LDM_JSON": "1"}):
            printed, out, err = self._warn(self._shiv())
        self.assertFalse(printed)
        self.assertEqual((out, err), ("", ""))

    def test_quiet_upgrade_and_stdio_servers_say_nothing(self):
        with patch.object(UI, "QUIET_MODE", True):
            self.assertFalse(self._warn(self._shiv())[0])
        for kw in (
            {"command": "upgrade"},
            {"command": "system", "subcommand": "upgrade"},
            {"command": "mcp"},
            {"command": "tray"},
        ):
            with self.subTest(**kw):
                printed, out, err = self._warn(self._shiv(), **kw)
                self.assertFalse(printed)
                self.assertEqual((out, err), ("", ""))

    # --- the call site -----------------------------------------------------

    def _main(self, argv, layout):
        """Run the real cli.main() up to the line after the notice."""
        out, err = io.StringIO(), io.StringIO()
        a, b, c = layout
        env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
        with (
            a,
            b,
            c,
            patch.dict(os.environ, env, clear=True),
            patch.object(cli.sys, "argv", argv),
            patch.object(cli.UI, "init_trace_log"),
            patch.object(cli, "_check_root_safety"),
            patch.object(cli, "LiferayManager"),
            patch.object(cli, "check_and_display_upgrade_banner"),
            patch.object(cli, "_offer_install_migration"),
            patch.object(
                cli, "_resolve_service_disambiguation", side_effect=_StopError
            ),
            redirect_stdout(out),
            redirect_stderr(err),
            self.assertRaises(_StopError),
        ):
            cli.main()
        return out.getvalue(), err.getvalue()

    def test_main_prints_it_and_keeps_json_stdout_clean(self):
        out, err = self._main([str(self.zipapp), "list"], self._shiv())
        self.assertEqual(out, "")
        self.assertEqual(err.count("unsupported"), 1)

        out, err = self._main([str(self.zipapp), "list", "--json"], self._shiv())
        self.assertEqual((out, err), ("", ""))


if __name__ == "__main__":
    unittest.main()
