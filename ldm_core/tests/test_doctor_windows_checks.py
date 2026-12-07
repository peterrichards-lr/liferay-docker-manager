"""LDM-#2637: two doctor warnings a Windows user could not act on.

Seen on v2.27.2-pre.1 on Windows 11:

    Filesystem Modes   NOT enforced -- asked 0751, got 0o777 (C:\\Users\\...)
    Shell Completion   Unsupported ()

**Filesystem Modes.** The probe chmods a directory to 0751 and reads it back.
On native Windows Python's chmod only sets the read-only bit, so it can never
pass, and the hint that followed (remount with uid=/gid=) has no Windows
equivalent. The check's own docstring says the problem it detects does not
arise there: Docker Desktop translates ownership regardless of mode.

**Shell Completion.** The shell came from $SHELL, which Windows never sets, so
the name was empty -- "Unsupported ()" -- although `ldm completion` supports
PowerShell. Following that thread showed `ldm completion powershell` itself was
broken: the hand-written bridge had lost every `$variable` in 2026-07 (it
printed " = {" and "param(, , , , )"), and it read completions from stdout,
where argcomplete does not write them on Windows.
"""

import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.diagnostics import completions
from ldm_core.diagnostics.completions import detect_shell, run_completion
from ldm_core.ui import UI


class _Stub:
    """Just enough DoctorRunner for the checks under test (see
    test_doctor_new_checks for why a stub with the real methods bound)."""

    def __init__(self):
        self.results: list = []
        self.hints: list = []
        self.handler = MagicMock()

    def add_hint(self, *args, **_kwargs):
        self.hints.append(args[0] if args else "")


def _runner():
    from ldm_core.diagnostics.doctor import DoctorRunner

    stub = _Stub()
    for name in ("_check_filesystem_honours_modes", "_check_shell_completion"):
        setattr(stub, name, types.MethodType(getattr(DoctorRunner, name), stub))
    return stub


def _result(runner, component):
    return next(((s, ok) for c, s, ok in runner.results if c == component), None)


def _env_without_shell():
    env = dict(os.environ)
    env.pop("SHELL", None)
    return env


class FilesystemModesOnWindows(unittest.TestCase):
    def test_native_windows_is_not_applicable_and_never_probes(self):
        r = _runner()
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(Path, "chmod", side_effect=AssertionError("probed")),
        ):
            r._check_filesystem_honours_modes()

        status, ok = _result(r, "Filesystem Modes")
        self.assertIs(ok, True, "a Windows user cannot act on this; it must not warn")
        self.assertIn("Not applicable", status)
        self.assertEqual(r.hints, [], "no uid=/gid= remount advice on Windows")

    def test_linux_still_probes(self):
        """WSL reports linux, and a drvfs mount there really discards modes."""
        r = _runner()
        with patch.object(sys, "platform", "linux"):
            r._check_filesystem_honours_modes()
        status, _ok = _result(r, "Filesystem Modes")
        self.assertNotIn("Not applicable", status)


class ShellDetection(unittest.TestCase):
    def detect(self, platform, shell=None):
        env = _env_without_shell()
        if shell is not None:
            env["SHELL"] = shell
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(sys, "platform", platform),
        ):
            return detect_shell()

    def test_windows_without_shell_is_powershell(self):
        self.assertEqual(self.detect("win32"), "powershell")

    def test_git_bash_on_windows_keeps_its_shell(self):
        self.assertEqual(self.detect("win32", "/usr/bin/bash"), "bash")
        self.assertEqual(
            self.detect("win32", r"C:\Program Files\Git\bin\bash.exe"), "bash"
        )

    def test_pwsh_is_powershell(self):
        self.assertEqual(self.detect("darwin", "/usr/local/bin/pwsh"), "powershell")

    def test_unix_without_shell_stays_unknown(self):
        """Only native Windows has a default to assume."""
        self.assertEqual(self.detect("linux"), "")


class ShellCompletionCheckOnWindows(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def check(self, platform="win32"):
        r = _runner()
        with (
            patch.dict("os.environ", _env_without_shell(), clear=True),
            patch.object(sys, "platform", platform),
            patch.object(completions, "get_actual_home", return_value=self.home),
        ):
            r._check_shell_completion()
        return r

    def test_names_powershell_and_points_at_ldm_completion(self):
        r = self.check()
        status, ok = _result(r, "Shell Completion")
        self.assertEqual(status, "Not Enabled (powershell)")
        self.assertEqual(ok, "warn")
        self.assertTrue(any("ldm completion" in h for h in r.hints), r.hints)

    def test_a_profile_carrying_it_reads_enabled(self):
        profile = (
            self.home / "Documents" / "PowerShell" / "Microsoft.PowerShell_profile.ps1"
        )
        profile.parent.mkdir(parents=True)
        profile.write_text(
            "ldm completion powershell | Out-String | Invoke-Expression\n"
        )
        status, ok = _result(self.check(), "Shell Completion")
        self.assertEqual(status, "Enabled (Active)")
        self.assertIs(ok, True)

    def test_never_prints_empty_brackets(self):
        status, _ok = _result(self.check(platform="linux"), "Shell Completion")
        self.assertEqual(status, "Unsupported (unknown)")


class PowerShellCompletionScript(unittest.TestCase):
    def script(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_completion(MagicMock(), target_shell="powershell")
        return buf.getvalue()

    def test_the_script_keeps_its_variables(self):
        out = self.script()
        self.assertIn("Register-ArgumentCompleter -Native -CommandName ldm", out)
        self.assertIn("$wordToComplete", out)
        self.assertNotIn("param(, ", out, "the $variables were lost (LDM-#2637)")
        self.assertNotIn("\n = {", out)

    def test_it_reads_completions_from_a_temp_file_not_stdout(self):
        self.assertIn("_ARGCOMPLETE_STDOUT_FILENAME", self.script())

    def test_ldm_writes_completions_where_the_script_reads_them(self):
        """Drive LDM's real parser with the environment the script sets.

        The old bridge read stdout; argcomplete writes to the named file, so it
        could not have worked even before its variables were lost.
        """
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "completions.txt"
            env = {
                **_env_without_shell(),
                "LDM_HOME": str(Path(tmp) / "home"),
                "COMP_LINE": "ldm sta",
                "COMP_POINT": "7",
                "_ARGCOMPLETE": "1",
                "_ARGCOMPLETE_SHELL": "powershell",
                "_ARGCOMPLETE_IFS": "\n",
                "_ARGCOMPLETE_SUPPRESS_SPACE": "0",
                "ARGCOMPLETE_USE_TEMPFILES": "1",
                "_ARGCOMPLETE_STDOUT_FILENAME": str(out),
            }
            proc = subprocess.run(  # nosec B603
                [sys.executable, "-c", "from ldm_core.cli import main; main()"],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, "", "completions must not go to stdout")
            self.assertEqual(out.read_text().split(), ["start", "status"])


class CompletionGuidanceOnWindows(unittest.TestCase):
    def setUp(self):
        self.addCleanup(UI.reset)

    def guidance(self):
        UI.reset()
        buf = io.StringIO()
        with (
            patch.dict("os.environ", _env_without_shell(), clear=True),
            patch.object(sys, "platform", "win32"),
            redirect_stdout(buf),
        ):
            run_completion(MagicMock())
        return buf.getvalue()

    def test_guides_powershell_instead_of_refusing(self):
        out = self.guidance()
        self.assertIn("ldm completion powershell | Out-String | Invoke-Expression", out)
        self.assertIn("$PROFILE", out)
        self.assertNotIn("Found: )", out)

    def test_no_bash_manpath_advice_for_powershell(self):
        self.assertNotIn("MANPATH", self.guidance())


if __name__ == "__main__":
    unittest.main()
