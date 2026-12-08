"""LDM-#2650: the verify scripts' progress bar and per-phase timings.

The helpers are extracted from each script and EXECUTED. The bash bar is
drawn to the device LDM_VERIFY_PROGRESS_TTY names; the tests point it at a
file, and one test runs the real terminal path in a pseudo-terminal. Nothing
here touches the developer's own terminal.
"""

import os
import re
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ldm_core.tests.test_verify_scripts import (
    BASH_SCRIPT,
    PS1_SCRIPT,
    _extract_function,
    _pwsh_binary,
)

_BASH_HELPERS = re.compile(
    r"^PROGRESS_ENABLED=false\n.*?^progress_timings\(\) \{.*?^\}", re.M | re.S
)
_PS_HELPERS = re.compile(
    r"^\$script:ProgressStart = .*?^function Get-ProgressTimings \{.*?^\}", re.M | re.S
)

_SCENARIO = """
progress_init
progress_phase 0 "Preparing"
echo line-one
progress_phase 52 ".ldmp round trip"
echo line-two
progress_end
progress_timings
echo "ENABLED_AFTER=$PROGRESS_ENABLED"
"""


def _milestones(text, call):
    return [
        (int(m.group(1)), m.group(2))
        for m in re.finditer(rf'^\s*{call} (\d+) "([^"]+)"$', text, re.M)
    ]


@unittest.skipIf(sys.platform == "win32", "bash half; POSIX only")
class TestBashProgress(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ldm-progress-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self.helpers = _extract_function(BASH_SCRIPT, _BASH_HELPERS)

    def _run(self, env_extra):
        env = {"PATH": os.environ["PATH"], "LINES": "30", "COLUMNS": "100"}
        env.update(env_extra)
        return subprocess.run(
            ["bash", "-c", self.helpers + _SCENARIO],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=30,
        )

    def test_the_bar_goes_to_the_terminal_and_never_to_stdout(self):
        tty = self.tmp / "tty"
        tty.touch()
        res = self._run({"LDM_VERIFY_PROGRESS_TTY": str(tty)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("\x1b", res.stdout)
        self.assertNotIn("[##", res.stdout)
        drawn = tty.read_text()
        self.assertIn("[##########----------]  52%  .ldmp round trip", drawn)
        self.assertIn("\x1b[1;", drawn)  # the scroll region was set
        self.assertTrue(drawn.endswith("H"), repr(drawn[-20:]))
        self.assertIn("\x1b[r", drawn)  # ...and given back at the end
        self.assertIn("ENABLED_AFTER=false", res.stdout)

    def test_no_terminal_means_no_bar_but_the_timings_are_still_recorded(self):
        res = self._run({})  # stdout is a pipe here
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("\x1b", res.stdout)
        self.assertIn("Phase timings (LDM-#2650):", res.stdout)
        self.assertRegex(res.stdout, r"\n\s+0%\s+\d+m\d\ds  Preparing\n")
        self.assertRegex(res.stdout, r"\n\s+52%\s+\d+m\d\ds  \.ldmp round trip\n")
        self.assertRegex(res.stdout, r"\n  total \d+m\d\ds\n")

    def test_the_opt_out_draws_nothing(self):
        tty = self.tmp / "tty"
        tty.touch()
        res = self._run(
            {"LDM_VERIFY_PROGRESS_TTY": str(tty), "LDM_VERIFY_NO_PROGRESS": "1"}
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(tty.read_text(), "")
        self.assertIn("Phase timings (LDM-#2650):", res.stdout)

    @unittest.skipUnless(hasattr(os, "openpty"), "needs a pseudo-terminal")
    def test_a_real_terminal_reserves_its_bottom_row_and_gets_it_back(self):
        import fcntl
        import pty
        import struct
        import termios

        pid, fd = pty.fork()
        if pid == 0:  # pragma: no cover - the child
            os.environ["TERM"] = "xterm-256color"
            os.execv("/bin/bash", ["bash", "-c", self.helpers + _SCENARIO])
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        out = b""
        while True:
            ready, _, _ = select.select([fd], [], [], 10)
            if not ready:
                break
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.waitpid(pid, 0)
        text = out.decode(errors="replace")
        self.assertIn("\x1b[1;29r", text)  # rows 1-29 scroll; row 30 is the bar's
        self.assertIn("\x1b[30;1H\x1b[2K[##########----------]  52%", text)
        self.assertIn("\x1b[r\x1b[30;1H", text)  # region reset, cursor below


@unittest.skipUnless(_pwsh_binary(), "pwsh/powershell not available on this machine")
class TestPowerShellProgress(unittest.TestCase):
    def test_phases_are_recorded_and_the_timings_rendered(self):
        helpers = _extract_function(PS1_SCRIPT, _PS_HELPERS)
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe.ps1"
            script.write_text(
                helpers
                + "\nSet-ProgressPhase 0 'Preparing'\n"
                + "Set-ProgressPhase 52 '.ldmp round trip'\n"
                + "Complete-Progress\n"
                + "Get-ProgressTimings | ForEach-Object { Write-Output $_ }\n"
                + 'Write-Output "SHOWN=$script:ProgressShown"\n',
                encoding="utf-8",
            )
            res = subprocess.run(
                [_pwsh_binary(), "-NoProfile", "-NonInteractive", "-File", str(script)],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Phase timings (LDM-#2650):", res.stdout)
        self.assertRegex(res.stdout, r"\n\s+52%\s+\d+m\d\ds  \.ldmp round trip")
        self.assertRegex(res.stdout, r"\n  total \d+m\d\ds")
        # Output is redirected here, so no bar was shown.
        self.assertIn("SHOWN=False", res.stdout)


class TestMilestones(unittest.TestCase):
    def test_both_halves_share_one_rising_list_of_milestones(self):
        bash = _milestones(BASH_SCRIPT.read_text(encoding="utf-8"), "progress_phase")
        ps1 = _milestones(PS1_SCRIPT.read_text(encoding="utf-8"), "Set-ProgressPhase")
        # File order differs only where the finalizer is defined, so compare
        # the run order: sorted by percentage, which must be strictly rising.
        self.assertEqual(sorted(bash), sorted(ps1))
        pcts = [p for p, _ in sorted(bash)]
        self.assertEqual(pcts, sorted(set(pcts)), "a percentage repeats")
        self.assertEqual(pcts[0], 0)
        self.assertGreaterEqual(len(pcts), 10)

    def test_the_timings_and_the_reset_are_wired_into_both_exits(self):
        # Config-level, deliberately: the exit paths need a full run. The
        # helpers themselves are exercised above.
        bash = BASH_SCRIPT.read_text(encoding="utf-8")
        cleanup = re.search(r"^cleanup_test_projects\(\) \{.*?^\}", bash, re.M | re.S)
        assert cleanup
        body = [ln.strip() for ln in cleanup.group(0).splitlines() if ln.strip()]
        self.assertEqual(body[-2], "progress_end")
        self.assertIn('progress_phase 98 "Cleaning up"', body[:4])
        ps1 = PS1_SCRIPT.read_text(encoding="utf-8")
        tail = ps1[ps1.rindex("\n} finally {") :]
        finally_block = tail[: tail.index("\n}\n") + 3]
        last = [ln.strip() for ln in finally_block.splitlines() if ln.strip()][-2]
        self.assertEqual(last, "Complete-Progress")


if __name__ == "__main__":
    unittest.main()
