"""LDM-#2648: the commands that add and remove LDM's hosts entries.

The generated PowerShell and sed are EXECUTED against temporary hosts files.
Only `Start-Process -Verb RunAs` itself (the UAC prompt) is Windows-only and
not run here; what it is handed is.
"""

import base64
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ldm_core import hosts_edit

TAG = "# [LDM]"
HOSTS = (
    "127.0.0.1 localhost\n"
    "127.0.0.1 ldmrt8082.test # [LDM]\n"
    "127.0.0.1 foo.ldmrt8082.test # [LDM]\n"
    "127.0.0.1 ldmrt8082.test\n"
    "127.0.0.1 other.test # [LDM]\n"
)


def _pwsh():
    return shutil.which("pwsh") or shutil.which("powershell")


def _lines(path):
    return path.read_text(encoding="utf-8").splitlines()


@unittest.skipUnless(_pwsh(), "pwsh/powershell not available on this machine")
class TestWindowsScripts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ldm-hosts-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.hosts = self.tmp / "hosts"

    def _run_encoded(self, script):
        # -EncodedCommand, exactly as the elevated process receives it.
        res = subprocess.run(
            [
                _pwsh(),
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                hosts_edit.encode_powershell(script),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_removal_drops_only_the_tagged_entry_for_that_host(self):
        self.hosts.write_text(HOSTS, encoding="utf-8")
        self._run_encoded(
            hosts_edit.windows_remove_script(
                ["ldmrt8082.test"], TAG, path=str(self.hosts)
            )
        )
        self.assertEqual(
            _lines(self.hosts),
            [
                "127.0.0.1 localhost",
                "127.0.0.1 foo.ldmrt8082.test # [LDM]",  # a different host
                "127.0.0.1 ldmrt8082.test",  # not LDM's to remove
                "127.0.0.1 other.test # [LDM]",
            ],
        )
        self.assertFalse(self.hosts.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_removal_of_all_drops_every_tagged_line(self):
        self.hosts.write_text(HOSTS, encoding="utf-8")
        self._run_encoded(
            hosts_edit.windows_remove_script(
                [], TAG, all_ldm=True, path=str(self.hosts)
            )
        )
        self.assertEqual(
            _lines(self.hosts), ["127.0.0.1 localhost", "127.0.0.1 ldmrt8082.test"]
        )

    def test_append_adds_the_entries_without_a_bom(self):
        self.hosts.write_text("127.0.0.1 localhost", encoding="utf-8")  # no newline
        self._run_encoded(
            hosts_edit.windows_append_script(
                [
                    "# Added by Liferay Docker Manager (LDM)",
                    "127.0.0.1 o'brien.test # [LDM]",
                ],
                path=str(self.hosts),
            )
        )
        lines = [ln for ln in _lines(self.hosts) if ln.strip()]
        self.assertEqual(
            lines,
            [
                "127.0.0.1 localhost",
                "# Added by Liferay Docker Manager (LDM)",
                "127.0.0.1 o'brien.test # [LDM]",
            ],
        )
        self.assertFalse(self.hosts.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_a_failing_edit_exits_nonzero(self):
        script = hosts_edit.windows_remove_script(
            ["x.test"], TAG, path=str(self.tmp / "missing" / "hosts")
        )
        res = subprocess.run(
            [
                _pwsh(),
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                hosts_edit.encode_powershell(script),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertNotEqual(res.returncode, 0)


class TestLauncher(unittest.TestCase):
    def test_the_launcher_carries_no_double_quotes_and_waits(self):
        # Windows strips unescaped double quotes from the command line on the
        # way into the elevated powershell.exe: the original LDM-#2648 defect.
        launcher = hosts_edit.elevated_launcher("Write-Output 'hi'")
        self.assertNotIn('"', launcher)
        self.assertIn("-Verb RunAs -Wait -PassThru", launcher)
        self.assertIn("exit $p.ExitCode", launcher)
        self.assertIn(f"exit {hosts_edit.ERROR_CANCELLED}", launcher)

    def test_the_encoded_script_decodes_to_the_original(self):
        script = hosts_edit.windows_remove_script(["a.test"], TAG)
        launcher = hosts_edit.elevated_launcher(script)
        encoded = launcher.split("'-EncodedCommand','", 1)[1].split("'", 1)[0]
        self.assertEqual(base64.b64decode(encoded).decode("utf-16-le"), script)


@unittest.skipIf(sys.platform == "win32", "sed; POSIX only")
class TestPosixExpressions(unittest.TestCase):
    def _sed(self, exprs):
        with tempfile.TemporaryDirectory() as tmp:
            hosts = Path(tmp) / "hosts"
            hosts.write_text(HOSTS, encoding="utf-8")
            cmd = ["sed"]
            for expr in exprs:
                cmd += ["-e", expr]
            res = subprocess.run(
                [*cmd, str(hosts)], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.splitlines()

    def test_the_host_entry_ldm_wrote_is_matched(self):
        out = self._sed(hosts_edit.posix_remove_expressions(["ldmrt8082.test"], TAG))
        self.assertEqual(
            out,
            [
                "127.0.0.1 localhost",
                "127.0.0.1 foo.ldmrt8082.test # [LDM]",
                "127.0.0.1 ldmrt8082.test",
                "127.0.0.1 other.test # [LDM]",
            ],
        )

    def test_all_matches_every_tagged_line(self):
        out = self._sed(hosts_edit.posix_remove_expressions([], TAG, all_ldm=True))
        self.assertEqual(out, ["127.0.0.1 localhost", "127.0.0.1 ldmrt8082.test"])


class TestHandlerWiring(unittest.TestCase):
    def _handler(self):
        from ldm_core.handlers.base import BaseHandler

        handler = BaseHandler.__new__(BaseHandler)
        handler.non_interactive = True
        handler.is_wsl = lambda: False  # type: ignore[method-assign]
        return handler

    def _remove_on_windows(self, returncode):
        handler = self._handler()
        with (
            mock.patch(
                "ldm_core.handlers.base.platform.system", return_value="Windows"
            ),
            mock.patch(
                "ldm_core.handlers.base.subprocess.run",
                return_value=subprocess.CompletedProcess([], returncode),
            ) as run,
            mock.patch("ldm_core.handlers.base.UI") as ui,
        ):
            ok = handler._remove_hosts_entries(hostnames=["ldmrt8082.test"])
        return ok, run, ui

    def test_windows_removal_runs_the_encoded_launcher_and_trusts_its_exit(self):
        ok, run, _ui = self._remove_on_windows(0)
        self.assertTrue(ok)
        argv = run.call_args.args[0]
        self.assertEqual(
            argv[:4], ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
        )
        self.assertIn("-EncodedCommand", argv[4])
        self.assertNotIn('"', argv[4])

    def test_a_declined_prompt_is_a_failure_and_says_so(self):
        ok, _run, ui = self._remove_on_windows(hosts_edit.ERROR_CANCELLED)
        self.assertFalse(ok)
        self.assertIn("UAC prompt was declined", ui.error.call_args.args[0])

    def test_a_failed_edit_is_a_failure(self):
        ok, _run, ui = self._remove_on_windows(1)
        self.assertFalse(ok)
        self.assertIn("exited 1", ui.error.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
