"""A verification run that never reached its end is not a pass (LDM-#2761).

A run stopped about a minute in, during "Preparing isolated test environment",
printed "Verification Complete (pass)" and wrote a `-pass` report ending
"E2E SECTIONS PASSED", although no assertion had run. The EXIT trap read
`$? = 0` and took that as the verdict. A `-pass` report is the input to
`sync_compatibility.py`, so a killed full run could have published coverage
that never happened.

These run the REAL top half of `verify_e2e_refactor.sh` -- everything above
`# --- Execution ---`, which is where the EXIT trap and its helpers are
defined -- followed by a stand-in for the run. `ldm`, `docker` and the
keep-awake tools are stubs on PATH, and HOME, LDM_HOME and the working
directory are temporary, so nothing reaches real Docker or the developer's
state.
"""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SH = REPO / "scripts" / "verify_e2e_refactor.sh"

_STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "{log}"
case "$1 $2" in
  "--version "*) echo "ldm v{version}" ;;
  "system doctor") echo "test-slug" ;;
  "list --json") echo "[]" ;;
esac
exit 0
"""


def _script_version():
    for line in SH.read_text().splitlines():
        if line.startswith("SCRIPT_VERSION="):
            return line.split("=", 1)[1].strip().strip('"')
    raise AssertionError("SCRIPT_VERSION not found")


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class AKilledRunIsNotAPass(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        stubs = self.root / "stubs"
        stubs.mkdir()
        self.calls = self.root / "calls.log"
        stub = _STUB.format(log=self.calls, version=_script_version())
        for name in ("ldm", "docker", "caffeinate", "systemd-inhibit"):
            path = stubs / name
            path.write_text(stub)
            # lint: executable-stub -- the script under test calls ldm, docker and the keep-awake tools by name; these stand in on a temp dir prepended to PATH for one child shell, so nothing real runs
            path.chmod(0o755)
        top = SH.read_text().split("# --- Execution ---", 1)[0]
        self.assertIn("trap cleanup_test_projects EXIT", top)
        self.top = top
        self.env = {
            "PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": str(self.root),
            "LDM_HOME": str(self.root / ".ldm"),
            "LDM_E2E_SECTIONS": "boundary",
            "LDM_TEST_PORT": "54321",
            "TERM": "dumb",
        }

    def _run(self, body, kill_after=None):
        script = self.root / "verify.sh"
        script.write_text(self.top + "\n" + body + "\n")
        proc = subprocess.Popen(
            ["bash", str(script)],
            cwd=self.work,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        if kill_after is not None:
            time.sleep(kill_after)
            # As the background task runner did: SIGTERM to the process group.
            os.killpg(proc.pid, signal.SIGTERM)
        out, _ = proc.communicate(timeout=120)
        reports = sorted(p.name for p in self.work.glob("verify-*.txt"))
        return proc.returncode, out, reports

    def _assert_failed(self, code, out, reports):
        self.assertNotEqual(code, 0, out)
        self.assertEqual(len(reports), 1, out)
        self.assertTrue(reports[0].endswith("-fail.txt"), reports)
        self.assertNotIn("Verification Complete (pass)", out)
        text = (self.work / reports[0]).read_text()
        self.assertNotIn("PASSED", text)

    def test_a_run_that_falls_out_before_the_end_is_a_failure(self):
        """$? is 0 here, as it was in the reported run."""
        code, out, reports = self._run("true")
        self._assert_failed(code, out, reports)
        self.assertIn("stopped before its last check", out)

    def test_a_run_killed_with_sigterm_is_a_failure(self):
        code, out, reports = self._run("sleep 30", kill_after=3)
        self._assert_failed(code, out, reports)
        self.assertEqual(code, 143, out)

    def test_a_run_that_reaches_the_end_still_passes(self):
        code, out, reports = self._run("E2E_REACHED_END=true")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(reports), 1, out)
        self.assertTrue(reports[0].endswith("-pass.txt"), reports)
        self.assertIn("Verification Complete (pass)", out)

    def test_the_real_script_sets_the_marker_as_its_last_statement(self):
        """The trap's pass depends on it, so it must be the final line run."""
        lines = [
            line
            for line in SH.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(lines[-1].strip(), "E2E_REACHED_END=true")


if __name__ == "__main__":
    unittest.main()
