"""Share bugs found by the v2.27.0-pre.5 live share checks (2026-12-01).

- LDM-#2567: an SSL project on a custom host publishes no local port, and the
  native client was handed the meta port anyway -- publishing another
  project's Liferay under this project's address.
- LDM-#2568: `share status` reported whichever tunnel answered on :4040.
- LDM-#2569: a refused share left its custom domain in meta, so the next share
  of the same project requested it again.
- LDM-#2570: the lfr-tunnel-docker sidecar elects its region, but `share start`
  printed the bootstrap host's URL.

These drive `cmd_start` / `cmd_status` with the client and Docker recorded,
never run, and assert what crosses the boundary: the argv, the meta written,
what the user is told.
"""

import json
import os
from typing import ClassVar
from unittest.mock import MagicMock, patch

from ldm_core.handlers.composer import ComposerService
from ldm_core.tests.test_share_custom_domain import (
    CUSTOM,
    REFUSED_TAKEN,
    _completed,
    _exit,
    _Start,
)

SSL_PROJECT = {
    "host_name": "aica-e2e.demo",
    "ssl": "true",
    "port": 8080,
    "container_name": "proj",
}


class _SslAware(_Start):
    """`_Start`, with the composer's real SSL rule behind `manager.composer`."""

    def setUp(self):
        super().setUp()
        self.mock_manager.args.ssl = None
        self.mock_manager.composer = ComposerService(self.mock_manager)

    def started(self, mock_run):
        return [
            c.args[0]
            for c in mock_run.call_args_list
            if c.args and "-background" in c.args[0]
        ]


@patch.dict(os.environ, {}, clear=True)
@patch("subprocess.run")
class AnSslProjectIsNotTunnelledToAPortItDoesNotPublish(_SslAware):
    """LDM-#2567."""

    def test_it_is_refused_and_no_client_is_started(self, mock_run):
        self.meta = dict(SSL_PROJECT)
        with patch("ldm_core.handlers.share.UI") as ui:
            ui.die.side_effect = _exit
            mock_run.return_value = _completed()
            with self.assertRaises(SystemExit) as ctx:
                self.service.cmd_start(subdomain="demo")
        self.assertEqual(ctx.exception.code, 3)
        self.assertEqual(self.started(mock_run), [], "no tunnel may start")
        (call,) = ui.die.call_args_list
        self.assertIn("publishes no local port", call.args[0])
        self.assertIn("aica-e2e.demo", call.kwargs["details"])
        self.assertIn("lfr-tunnel-docker", call.kwargs["tip"])

    def test_with_a_custom_domain_the_sidecar_is_not_offered(self, mock_run):
        """The sidecar refuses a custom domain (LDM-#2503), so it is no way out."""
        self.meta = dict(SSL_PROJECT)
        with patch("ldm_core.handlers.share.UI") as ui:
            ui.die.side_effect = _exit
            mock_run.return_value = _completed()
            with self.assertRaises(SystemExit):
                self.service.cmd_start(subdomain="demo", domain=CUSTOM)
        (call,) = ui.die.call_args_list
        self.assertNotIn("lfr-tunnel-docker", call.kwargs["tip"])
        self.assertIn("--no-ssl", call.kwargs["tip"])

    def test_an_explicit_port_is_honoured(self, mock_run):
        self.meta = dict(SSL_PROJECT)
        self.start(mock_run, subdomain="demo", ports="9443")
        (cmd,) = self.started(mock_run)
        self.assertEqual(cmd[cmd.index("-ports") + 1], "9443")

    def test_a_project_without_ssl_still_shares_its_own_port(self, mock_run):
        self.meta = dict(SSL_PROJECT, ssl="false", port=8095)
        self.start(mock_run, subdomain="demo")
        (cmd,) = self.started(mock_run)
        self.assertEqual(cmd[cmd.index("-ports") + 1], "8095")

    def test_localhost_still_shares_its_own_port(self, mock_run):
        self.meta = dict(SSL_PROJECT, host_name="localhost", port=8096)
        self.start(mock_run, subdomain="demo")
        (cmd,) = self.started(mock_run)
        self.assertEqual(cmd[cmd.index("-ports") + 1], "8096")


@patch.dict(os.environ, {}, clear=True)
@patch("subprocess.run")
class ARefusedShareLeavesTheProjectAsItWas(_Start):
    """LDM-#2569."""

    def setUp(self):
        super().setUp()
        self.writes: list = []
        self.mock_manager.write_meta = lambda _r, m: self.writes.append(dict(m))  # type: ignore[method-assign]

    def test_a_refused_custom_domain_is_not_left_in_meta(self, mock_run):
        self.meta = {"container_name": "proj"}
        mock_run.return_value = _completed(returncode=1, stderr=REFUSED_TAKEN)
        with (
            patch("ldm_core.handlers.share.UI") as ui,
            self.assertRaises(SystemExit) as ctx,
        ):
            ui.die.side_effect = _exit
            self.service.cmd_start(subdomain="demo", domain=CUSTOM)
        self.assertEqual(ctx.exception.code, 3)
        self.assertTrue(self.writes, "the share did write meta before starting")
        self.assertEqual(self.writes[-1], {"container_name": "proj"})
        self.assertNotIn("share_custom_domain", self.writes[-1])

    def test_a_share_that_starts_keeps_it(self, mock_run):
        self.meta = {"container_name": "proj"}
        self.start(mock_run, subdomain="demo", domain=CUSTOM)
        self.assertEqual(self.writes[-1].get("share_custom_domain"), CUSTOM)

    def test_a_taken_domain_mentions_a_second_registered_domain(self, mock_run):
        mock_run.return_value = _completed(returncode=1, stderr=REFUSED_TAKEN)
        with (
            patch("ldm_core.handlers.share.UI") as ui,
            self.assertRaises(SystemExit),
        ):
            ui.die.side_effect = _exit
            self.service.cmd_start(subdomain="demo", domain=CUSTOM)
        (call,) = ui.die.call_args_list
        self.assertIn("second custom domain", call.kwargs["tip"])


@patch("subprocess.run")
class StatusReportsOnlyThisProjectsTunnel(_Start):
    """LDM-#2568."""

    # The shape lfr-tunnel v1.52.13 actually serves on :4040 (`/api/info`,
    # `/api/state`), captured in the pre.6 share checks. The first version of
    # this fixture invented `state.subdomain`, which the client never sends --
    # so the test passed while the fix did nothing against a real tunnel.
    OTHER: ClassVar[dict] = {
        "info": {
            "client_subdomain": "aica-q4",
            "client_version": "v1.52.13",
            "connection": {"state": "connected", "reconnect_count": 0},
            "status": "healthy",
            "subdomain": {
                "assigned": "aica-q4",
                "conflict": False,
                "leased": True,
                "public_urls": [f"https://{CUSTOM}"],
                "requested": "aica-q4",
            },
        },
        "state": {
            "assigned": "aica-q4",
            "preserve_host": True,
            "public_urls": [f"https://{CUSTOM}"],
        },
    }
    OWN_STATUS = json.dumps(
        {
            "running": False,
            "status": "stopped",
            "connection_state": "disconnected",
            "public_urls": [],
        }
    )

    def status(self, mock_run, api_data):
        self.service._get_tunnel_api_state = MagicMock(return_value=api_data)  # type: ignore[method-assign]
        mock_run.return_value = _completed(stdout=self.OWN_STATUS)
        with patch("ldm_core.handlers.share.UI") as ui:
            self.service.cmd_status("proj")
        return " ".join(str(c.args[0]) for c in ui.raw.call_args_list if c.args)

    def test_another_projects_tunnel_on_4040_is_not_reported(self, mock_run):
        self.meta = {"share_subdomain": "e2e-boot", "share_provider": "lfr-tunnel"}
        out = self.status(mock_run, self.OTHER)
        self.assertNotIn(CUSTOM, out)
        self.assertIn("disconnected", out)

    def test_this_projects_own_tunnel_on_4040_is_reported(self, mock_run):
        self.meta = {"share_subdomain": "aica-q4", "share_provider": "lfr-tunnel"}
        out = self.status(mock_run, self.OTHER)
        self.assertIn(CUSTOM, out)

    def test_json_status_does_not_report_another_projects_tunnel(self, mock_run):
        from ldm_core.handlers.share_status_json import build_share_status_payload

        self.meta = {"share_subdomain": "e2e-boot2", "share_provider": "lfr-tunnel"}
        self.service._get_tunnel_api_state = MagicMock(return_value=self.OTHER)  # type: ignore[method-assign]
        self.service._get_binary_path = MagicMock(return_value=None)  # type: ignore[method-assign]
        payload = build_share_status_payload(self.service, "proj")
        self.assertIsNone(payload["public_url"])
        self.assertFalse(payload["active"])

    def test_the_subdomain_the_client_was_started_with_comes_first(self, _run):
        """The gateway may lease another name; the project records the requested one."""
        from ldm_core.handlers.share_status_json import live_tunnel_subdomain

        api = {
            "info": {
                "client_subdomain": "e2e-boot",
                "subdomain": {"assigned": "e2e-boot-x7", "requested": "e2e-boot"},
            },
            "state": {"assigned": "e2e-boot-x7"},
        }
        self.assertEqual("e2e-boot", live_tunnel_subdomain(api))

    def test_json_status_is_not_active_when_the_client_says_not_running(self, mock_run):
        """LDM-#2573: the installed client answers for a tunnel that is not there."""
        from ldm_core.handlers.share_status_json import build_share_status_payload

        self.meta = {"share_subdomain": "e2e-boot2", "share_provider": "lfr-tunnel"}
        self.service._get_tunnel_api_state = MagicMock(return_value=self.OTHER)  # type: ignore[method-assign]
        self.service._get_binary_path = MagicMock(return_value=__file__)  # type: ignore[method-assign]
        mock_run.return_value = _completed(stdout='{"running": false}')
        payload = build_share_status_payload(self.service, "proj")
        self.assertTrue(
            any("-status-json" in c.args[0] for c in mock_run.call_args_list),
            "the installed client must have been asked",
        )
        self.assertFalse(payload["active"])
        self.assertIsNone(payload["source"])
        self.assertEqual(payload["status"], "inactive")

    def test_json_status_is_active_when_the_client_reports_its_tunnel(self, mock_run):
        from ldm_core.handlers.share_status_json import build_share_status_payload

        self.meta = {"share_subdomain": "e2e-boot2", "share_provider": "lfr-tunnel"}
        self.service._get_tunnel_api_state = MagicMock(return_value={})  # type: ignore[method-assign]
        self.service._get_binary_path = MagicMock(return_value=__file__)  # type: ignore[method-assign]
        mock_run.return_value = _completed(
            stdout=json.dumps(
                {
                    "running": True,
                    "status": "healthy",
                    "connection_state": "connected",
                    "public_urls": ["https://e2e-boot2.lfr-demo.online"],
                }
            )
        )
        payload = build_share_status_payload(self.service, "proj")
        self.assertTrue(payload["active"])
        self.assertEqual(payload["source"], "native-client")
        self.assertEqual(payload["public_url"], "https://e2e-boot2.lfr-demo.online")

    def test_json_status_reports_this_projects_own_tunnel(self, mock_run):
        from ldm_core.handlers.share_status_json import build_share_status_payload

        self.meta = {"share_subdomain": "aica-q4", "share_provider": "lfr-tunnel"}
        self.service._get_tunnel_api_state = MagicMock(return_value=self.OTHER)  # type: ignore[method-assign]
        payload = build_share_status_payload(self.service, "proj")
        self.assertEqual(payload["public_url"], f"https://{CUSTOM}")
        self.assertEqual(payload["subdomain"], "aica-q4")


@patch("ldm_core.utils.get_compose_cmd", return_value=["docker", "compose"])
@patch("subprocess.run")
class TheSidecarsElectedRegionIsWhatIsPrinted(_Start):
    """LDM-#2570."""

    def test_the_url_the_sidecar_registered_is_announced(self, mock_run, _compose):
        self.meta = {"container_name": "e2e-boot"}

        def run(argv, *_a, **_k):
            if "exec" in argv and "-status-json" in argv:
                return _completed(
                    stdout=json.dumps({"public_urls": ["https://e2e-boot.lfr-demo.se"]})
                )
            return _completed()

        mock_run.side_effect = run
        self.service._get_docker_installed_version = MagicMock(return_value="1.52.13")  # type: ignore[method-assign]
        with patch("ldm_core.handlers.share.UI") as ui:
            ui.die.side_effect = _exit
            self.service.cmd_start(
                project_id="e2e-boot",
                subdomain="e2e-boot",
                provider="lfr-tunnel-docker",
            )
        said = " ".join(str(c.args[0]) for c in ui.success.call_args_list if c.args)
        self.assertIn("https://e2e-boot.lfr-demo.se", said)
        self.assertNotIn("lfr-demo.online", said)

    def test_without_an_answer_it_falls_back_as_before(self, mock_run, _compose):
        self.meta = {"container_name": "e2e-boot"}
        mock_run.return_value = _completed()
        self.service._get_docker_installed_version = MagicMock(return_value="1.52.13")  # type: ignore[method-assign]
        with patch("ldm_core.handlers.share.UI") as ui:
            ui.die.side_effect = _exit
            self.service.cmd_start(
                project_id="e2e-boot",
                subdomain="e2e-boot",
                provider="lfr-tunnel-docker",
            )
        said = " ".join(str(c.args[0]) for c in ui.success.call_args_list if c.args)
        # resolve_public_tunnel_url is stubbed by the base fixture.
        self.assertIn("https://demo.lfr-demo.online", said)
