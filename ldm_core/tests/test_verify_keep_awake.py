"""LDM-#2646: the verify scripts keep the host awake and release it on any exit.

The helpers are extracted from each script and EXECUTED, with the inhibitor
replaced by a stub on PATH, so nothing here touches the machine's real power
management. Each stub records its arguments and PID, then `exec sleep`s, so
the test can tell whether the script's release actually ended it -- the stubs
ignore caffeinate's -w and tail's --pid, which means only the explicit release
can end them inside the test.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from ldm_core.tests.test_verify_scripts import (
    BASH_SCRIPT,
    PS1_SCRIPT,
    _extract_function,
    _pwsh_binary,
)

_BASH_HELPERS = re.compile(
    r"^KEEP_AWAKE_PID=\"\"\n.*?^stop_keep_awake\(\) \{.*?^\}", re.M | re.S
)
_PS_HELPERS = re.compile(
    r"^\$script:KeepAwakeStatus = .*?^function Stop-KeepAwake \{.*?^\}", re.M | re.S
)

_STUB = """#!/bin/sh
echo "$@" > "{dir}/{name}.args"
echo $$ > "{dir}/{name}.pid"
exec sleep 300
"""
_REFUSING_STUB = "#!/bin/sh\nexit 1\n"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill -0; ps tells them apart.
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait_dead(pid, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


@unittest.skipIf(sys.platform == "win32", "bash half; POSIX only")
class TestBashKeepAwake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ldm-keepawake-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # A PATH holding only what the helpers need, so a real caffeinate or
        # systemd-inhibit on the host can never be found by mistake.
        for tool in ("sleep", "grep", "cat"):
            found = shutil.which(tool)
            assert found, f"{tool} not on PATH"
            (self.bin / tool).symlink_to(found)
        self.helpers = _extract_function(BASH_SCRIPT, _BASH_HELPERS)

    def _stub(self, name, body):
        path = self.bin / name
        path.write_text(body.format(dir=self.tmp, name=name))
        # lint: executable-stub -- stands in for caffeinate/systemd-inhibit/uname on a PATH holding only this dir; it records its args and sleeps, never touching power management
        path.chmod(0o755)

    def _uname(self, system):
        self._stub("uname", f"#!/bin/sh\necho {system}\n")

    def _run(self, tail):
        script = f"{self.helpers}\n{tail}\n"
        return subprocess.run(
            ["/bin/bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": str(self.bin)},
            timeout=30,
        )

    def _held_then_released(self, tool, exit_code):
        res = self._run(
            "trap stop_keep_awake EXIT\n"
            "start_keep_awake\n"
            'echo "STATUS=$KEEP_AWAKE_STATUS"\n'
            f"exit {exit_code}"
        )
        self.assertEqual(res.returncode, exit_code, res.stderr)
        self.assertIn(f"STATUS=active ({tool}; released on exit)", res.stdout)
        pid = int((self.tmp / f"{tool}.pid").read_text())
        self.assertTrue(
            _wait_dead(pid), f"{tool} still running after the script exited"
        )
        return (self.tmp / f"{tool}.args").read_text()

    def test_macos_holds_caffeinate_and_releases_it_on_a_clean_exit(self):
        self._uname("Darwin")
        self._stub("caffeinate", _STUB)
        args = self._held_then_released("caffeinate", 0)
        self.assertRegex(args.strip(), r"^-i -w \d+$")

    def test_macos_releases_caffeinate_on_a_failing_exit(self):
        self._uname("Darwin")
        self._stub("caffeinate", _STUB)
        self._held_then_released("caffeinate", 1)

    def test_linux_holds_systemd_inhibit_tied_to_the_script(self):
        self._uname("Linux")
        self._stub("systemd-inhibit", _STUB)
        args = self._held_then_released("systemd-inhibit", 1)
        self.assertIn("--what=idle:sleep", args)
        self.assertIn("--mode=block", args)
        self.assertRegex(args, r"tail --pid=\d+ -f /dev/null")

    def test_a_refused_inhibitor_is_reported_and_does_not_fail_the_run(self):
        self._uname("Darwin")
        self._stub("caffeinate", _REFUSING_STUB)
        res = self._run(
            'start_keep_awake\necho "STATUS=$KEEP_AWAKE_STATUS PID=[$KEEP_AWAKE_PID]"'
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("STATUS=unavailable (caffeinate refused)", res.stdout)
        self.assertIn("PID=[]", res.stdout)

    def test_a_missing_inhibitor_is_reported_and_does_not_fail_the_run(self):
        self._uname("Linux")
        res = self._run('start_keep_awake\necho "STATUS=$KEEP_AWAKE_STATUS"')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("STATUS=unavailable (systemd-inhibit not found)", res.stdout)

    def test_the_release_is_wired_into_the_exit_trap_and_the_report(self):
        # Config-level, deliberately: cleanup_test_projects needs Docker and
        # ldm to run. The release itself is exercised above, and both tools
        # are tied to the script's PID, so a missed call still ends with the
        # script rather than outliving it.
        text = BASH_SCRIPT.read_text(encoding="utf-8")
        match = re.search(r"^cleanup_test_projects\(\) \{.*?^\}", text, re.M | re.S)
        assert match, "cleanup_test_projects not found"
        cleanup = match.group(0)
        lines = [ln.strip() for ln in cleanup.splitlines() if ln.strip()]
        # After the teardown it protects; only the progress bar's own cleanup
        # (LDM-#2650) may follow it.
        self.assertIn("stop_keep_awake", lines)
        self.assertGreater(
            lines.index("stop_keep_awake"), lines.index("restore_shared_infrastructure")
        )
        # LDM-#2761: then only the exit that carries the verdict.
        self.assertEqual(lines[-3:-1], ["progress_end", 'exit "$EXIT_CODE"'])
        self.assertIn("\ntrap cleanup_test_projects EXIT\n", text)
        self.assertIn('echo "Keep-awake:   $KEEP_AWAKE_STATUS"', text)
        self.assertLess(text.index("\nstart_keep_awake\n"), text.index("Keep-awake:"))


@unittest.skipUnless(_pwsh_binary(), "pwsh/powershell not available on this machine")
class TestPowerShellKeepAwake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ldm-keepawake-ps-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.helpers = _extract_function(PS1_SCRIPT, _PS_HELPERS)

    def _run(self, body, env=None):
        script = self.tmp / "probe.ps1"
        script.write_text(f"{self.helpers}\n{body}\n", encoding="utf-8")
        return subprocess.run(
            [_pwsh_binary(), "-NoProfile", "-NonInteractive", "-File", str(script)],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=60,
        )

    @unittest.skipIf(sys.platform == "win32", "stubbed POSIX inhibitor path")
    def test_pwsh_holds_the_posix_inhibitor_and_finally_releases_it(self):
        tool = "caffeinate" if sys.platform == "darwin" else "systemd-inhibit"
        stub_dir = self.tmp / "bin"
        stub_dir.mkdir()
        stub = stub_dir / tool
        stub.write_text(_STUB.format(dir=self.tmp, name=tool))
        # lint: executable-stub -- stands in for caffeinate/systemd-inhibit, prepended to PATH for one pwsh child; it records its args and sleeps
        stub.chmod(0o755)
        env = {**os.environ, "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}"}
        res = self._run(
            "try {\n"
            "    Start-KeepAwake\n"
            '    Write-Output "STATUS=$script:KeepAwakeStatus"\n'
            '    throw "simulated failure"\n'
            "} catch { } finally { Stop-KeepAwake }\n"
            'Write-Output "AFTER=[$script:KeepAwakeProcess]"',
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"STATUS=active ({tool}; released on exit)", res.stdout)
        self.assertIn("AFTER=[]", res.stdout)
        pid = int((self.tmp / f"{tool}.pid").read_text())
        self.assertTrue(_wait_dead(pid), f"{tool} still running after Stop-KeepAwake")
        args = (self.tmp / f"{tool}.args").read_text()
        if tool == "caffeinate":
            self.assertRegex(args.strip(), r"^-i -w \d+$")
        else:
            self.assertRegex(args, r"tail --pid=\d+ -f /dev/null")

    @unittest.skipUnless(
        sys.platform == "win32", "SetThreadExecutionState is Windows-only"
    )
    def test_windows_sets_and_clears_the_execution_state(self):
        res = self._run(
            "Start-KeepAwake\n"
            'Write-Output "STATUS=$script:KeepAwakeStatus HELD=$script:KeepAwakeWindows"\n'
            "Stop-KeepAwake\n"
            'Write-Output "HELD_AFTER=$script:KeepAwakeWindows"\n'
            # Clearing returns the previous state: ES_CONTINUOUS|ES_SYSTEM_REQUIRED
            # still set until the Stop above, plain ES_CONTINUOUS after it.
            "$prev = [LdmVerify.Power]::SetThreadExecutionState([uint32]2147483648)\n"
            'Write-Output "PREV=$prev"'
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(
            "STATUS=active (SetThreadExecutionState; released on exit) HELD=True",
            res.stdout,
        )
        self.assertIn("HELD_AFTER=False", res.stdout)
        self.assertIn("PREV=2147483648", res.stdout)

    def test_the_release_is_in_the_outer_finally_and_the_report(self):
        # Config-level, deliberately, as for the bash half: the outer finally
        # needs a full run. Stop-KeepAwake is exercised above.
        text = PS1_SCRIPT.read_text(encoding="utf-8")
        tail = text[text.rindex("\n} finally {") :]
        finally_block = tail[: tail.index("\n}\n") + 3]
        lines = [ln.strip() for ln in finally_block.splitlines() if ln.strip()]
        # After the reap it protects; only the progress bar's own cleanup
        # (LDM-#2650) may follow it.
        self.assertIn("Stop-KeepAwake", lines)
        self.assertEqual(lines[-2], "Complete-Progress")
        self.assertLess(lines.index("Stop-KeepAwake"), lines.index("Complete-Progress"))
        self.assertIn('Write-Output "Keep-awake: $script:KeepAwakeStatus"', text)
        self.assertLess(text.index("\nStart-KeepAwake\n"), text.index("Keep-awake:"))


if __name__ == "__main__":
    unittest.main()
