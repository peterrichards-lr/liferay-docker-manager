"""LDM-#2656: the verify scripts refuse at the start when another container
holds host port 5433, the port `ldm db start` publishes the global database on.

On the v2.27.2-pre.6 Colima run another project's database held 5433, and the
`ldm db start` check failed about 25 minutes in. Both helpers are EXECUTED
against a stand-in for docker; the PowerShell one under both argument-passing
modes, since Windows PowerShell 5.1 strips embedded double quotes.
"""

import os
import re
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

# What `docker ps --format '{{.Names}}|{{.Ports}}'` prints. A template that
# arrived with anything else is rejected, as a mangled one would be.
_DOCKER_STUB = """#!/bin/sh
case "$*" in
  "ps --format {{.Names}}|{{.Ports}}")
    echo 'liferay-db-global|0.0.0.0:5433->5432/tcp'
    echo 'other-project-db-1|0.0.0.0:5433->5432/tcp, [::]:5433->5432/tcp'
    echo 'lookalike|0.0.0.0:15433->5432/tcp'
    echo 'web|0.0.0.0:8080->80/tcp'
    echo 'quiet|'
    ;;
  *) echo "unexpected: $*" >&2; exit 1 ;;
esac
"""

_BASH_HELPER = re.compile(r"^db_port_holders\(\) \{.*?^\}", re.M | re.S)
_PS_HELPER = re.compile(r"^function Get-DbPortHolders \{.*?^\}", re.M | re.S)


def _stub_dir(tmp):
    stub = Path(tmp) / "docker"
    stub.write_text(_DOCKER_STUB)
    # lint: executable-stub -- stands in for docker on a PATH prepended for one child shell; it only echoes canned `docker ps` output
    stub.chmod(0o755)
    return {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}


@unittest.skipIf(sys.platform == "win32", "bash half; POSIX only")
class TestBashPortHolders(unittest.TestCase):
    def test_only_another_container_on_5433_is_named(self):
        helper = _extract_function(BASH_SCRIPT, _BASH_HELPER)
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                ["bash", "-c", f"{helper}\ndb_port_holders\n"],
                capture_output=True,
                text=True,
                check=False,
                env=_stub_dir(tmp),
                timeout=60,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.split(), ["other-project-db-1"])


@unittest.skipIf(sys.platform == "win32", "stubbed docker is a POSIX script")
@unittest.skipUnless(_pwsh_binary(), "pwsh/powershell not available on this machine")
class TestPowerShellPortHolders(unittest.TestCase):
    def _holders(self, legacy):
        helper = _extract_function(PS1_SCRIPT, _PS_HELPER)
        with tempfile.TemporaryDirectory() as tmp:
            env = _stub_dir(tmp)
            mode = "Legacy" if legacy else "Standard"
            script = Path(tmp) / "probe.ps1"
            script.write_text(
                f"$PSNativeCommandArgumentPassing = '{mode}'\n{helper}\n"
                "$h = @(Get-DbPortHolders)\n"
                "Write-Output \"HOLDERS=[$($h -join ',')]\"\n",
                encoding="utf-8",
            )
            res = subprocess.run(
                [_pwsh_binary(), "-NoProfile", "-NonInteractive", "-File", str(script)],
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=60,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def test_windows_powershell_51_argument_passing(self):
        self.assertIn("HOLDERS=[other-project-db-1]", self._holders(legacy=True))

    def test_pwsh_7(self):
        self.assertIn("HOLDERS=[other-project-db-1]", self._holders(legacy=False))


class TestWiring(unittest.TestCase):
    """Config-level, deliberately: the refusal sits in the pre-flight of a
    full run. The helpers it acts on are executed above."""

    def test_bash_refuses_before_the_disk_check(self):
        text = BASH_SCRIPT.read_text(encoding="utf-8")
        call = text.index("DB_PORT_HOLDERS=$(db_port_holders")
        block = text[call : text.index("\nfi\n", call)]
        self.assertIn("exit 1", block)
        self.assertLess(
            call, text.index('check_docker_disk "$MIN_DISK_GB" "to finish"')
        )

    def test_powershell_refuses_before_the_disk_check(self):
        text = PS1_SCRIPT.read_text(encoding="utf-8")
        call = text.index("$dbPortHolders = @(Get-DbPortHolders)")
        block = text[call : text.index("\n    }\n", call)]
        self.assertIn("throw ", block)
        self.assertLess(call, text.index("Test-DockerDiskSpace -NeedGb $minDiskGb"))


if __name__ == "__main__":
    unittest.main()
