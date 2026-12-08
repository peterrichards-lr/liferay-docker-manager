"""LDM-#2610: the round trip's HTTPS probe reports what it saw, and no more.

v2.27.2-pre.4's Windows run reported only `answered '000'`: the probe caught
every exception and printed a bare 000, so the report could not say that
nothing was listening on 443 (the Custom SSL Port check had moved the proxy).
The probe now prints `000 <reason>`, and it does not follow redirects -- a 302
is a pass in itself, and following one to a URL Liferay built for another port
would fail it.

The bash helper is extracted and EXECUTED against a loopback HTTP server. The
PowerShell half embeds the same Python, and a parity test pins the two copies
together, so this exercises both.
"""

import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from ldm_core.tests.test_verify_scripts import (
    BASH_SCRIPT,
    PS1_SCRIPT,
    _extract_function,
    _pwsh_binary,
)

CAFILE: str | None
try:
    import certifi

    CAFILE = certifi.where()
except ImportError:  # pragma: no cover - certifi ships with requests
    CAFILE = None

_HELPER = re.compile(r"^https_status_until_serving\(\) \{.*?^\}", re.M | re.S)


class _Redirecting(BaseHTTPRequestHandler):
    hits: ClassVar[list[str]] = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        type(self).hits.append(self.path)
        self.send_response(302)
        self.send_header("Location", "http://127.0.0.1:1/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipIf(sys.platform == "win32", "bash half; POSIX only")
@unittest.skipUnless(CAFILE, "certifi not available for a CA bundle")
class TestBashHttpsProbe(unittest.TestCase):
    def _probe(self, url, budget=0):
        helper = _extract_function(BASH_SCRIPT, _HELPER)
        script = (
            f'VENV_PYTHON="{sys.executable}"\n{helper}\n'
            f'https_status_until_serving "{url}" "{CAFILE}" {budget} 1\n'
        )
        res = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def test_a_302_is_reported_and_not_followed(self):
        _Redirecting.hits = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirecting)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        status = self._probe(f"http://127.0.0.1:{port}/c/portal/layout")
        self.assertEqual(status, "302")
        # Followed, the Location would have been tried and failed as 000.
        self.assertEqual(_Redirecting.hits, ["/c/portal/layout"])

    def test_nothing_listening_reports_000_with_the_reason(self):
        status = self._probe(f"http://127.0.0.1:{_free_port()}/c/portal/layout")
        self.assertTrue(status.startswith("000 "), status)
        self.assertRegex(status, r"^000 \w+(Error|Exception): .+")


class TestProbeParityAndWiring(unittest.TestCase):
    def _python_probe(self, text, start, end):
        body = text[text.index(start) + len(start) :]
        return body[: body.index(end)].strip()

    def test_both_halves_embed_the_same_probe(self):
        bash = self._python_probe(
            _extract_function(BASH_SCRIPT, _HELPER), "<<'PYEOF' 2>/dev/null", "PYEOF\n)"
        )
        bash = bash.split("\n", 1)[1]  # drop the rest of the heredoc line
        ps1_text = PS1_SCRIPT.read_text(encoding="utf-8")
        ps1 = self._python_probe(ps1_text, "$sslProbe = @'", "'@")
        self.assertEqual(bash.strip(), ps1.strip())
        self.assertIn("NoRedirect", ps1)

    def test_both_halves_probe_the_proxys_published_port(self):
        # Config-level, deliberately: the port comes from a running proxy.
        # The same docker inspect format is the one the finalizers' restore
        # has used since LDM-#2112.
        fmt = '{{(index (index .NetworkSettings.Ports "443/tcp") 0).HostPort}}'
        bash = BASH_SCRIPT.read_text(encoding="utf-8")
        ps1 = PS1_SCRIPT.read_text(encoding="utf-8")
        self.assertIn(
            'SSL_URL="https://${ROUNDTRIP_SSL_HOST}:${SSL_PROXY_PORT:-443}"', bash
        )
        self.assertIn('$sslUrl = "https://${rtSslHost}:$sslProxyPort"', ps1)
        self.assertGreaterEqual(bash.count(fmt), 2)
        # The PowerShell half must not pass that template at all: 5.1 strips
        # its quotes (see TestPowerShellProxyPort). One helper reads it.
        self.assertNotIn(f"--format '{fmt}'", ps1)
        self.assertEqual(ps1.count("$sslProxyPort = Get-ProxySslHostPort"), 1)
        self.assertEqual(ps1.count("$current = Get-ProxySslHostPort"), 1)
        self.assertEqual(ps1.count("$now = Get-ProxySslHostPort"), 1)
        for text in (bash, ps1):
            self.assertNotIn("https://${ROUNDTRIP_SSL_HOST}/c/portal/layout", text)
            self.assertNotIn('"https://$rtSslHost/c/portal/layout"', text)


# A stand-in for docker that behaves as the real one does with each template:
# the JSON form answers; the index form answers only if its quotes arrived;
# a quote-stripped index template is rejected, as docker rejects it.
_DOCKER_STUB = """#!/bin/sh
case "$*" in
  *'{{json .NetworkSettings.Ports}}'*)
    echo '{"443/tcp":[{"HostIp":"0.0.0.0","HostPort":"8443"}],"80/tcp":[{"HostIp":"0.0.0.0","HostPort":"80"}]}' ;;
  *'"443/tcp"'*) echo 8443 ;;
  *) echo 'template: :1: function "tcp" not defined' >&2; exit 1 ;;
esac
"""

_PS_PORT_HELPER = re.compile(r"^function Get-ProxySslHostPort \{.*?^\}", re.M | re.S)


@unittest.skipIf(sys.platform == "win32", "stubbed docker is a POSIX script")
@unittest.skipUnless(_pwsh_binary(), "pwsh/powershell not available on this machine")
class TestPowerShellProxyPort(unittest.TestCase):
    def _port(self, legacy):
        helper = _extract_function(PS1_SCRIPT, _PS_PORT_HELPER)
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "docker"
            stub.write_text(_DOCKER_STUB)
            # lint: executable-stub -- stands in for docker on a PATH prepended for one pwsh child; it only echoes canned inspect output
            stub.chmod(0o755)
            mode = "Legacy" if legacy else "Standard"
            script = Path(tmp) / "probe.ps1"
            script.write_text(
                f"$PSNativeCommandArgumentPassing = '{mode}'\n{helper}\n"
                'Write-Output "PORT=[$(Get-ProxySslHostPort)]"\n',
                encoding="utf-8",
            )
            env = {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}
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

    def test_the_port_reads_under_windows_powershell_51_argument_passing(self):
        # Legacy is how Windows PowerShell 5.1 always passes arguments: it
        # strips embedded double quotes. The v2.27.2-pre.5 failure.
        self.assertIn("PORT=[8443]", self._port(legacy=True))

    def test_and_under_pwsh_7(self):
        self.assertIn("PORT=[8443]", self._port(legacy=False))


if __name__ == "__main__":
    unittest.main()
