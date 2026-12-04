"""LDM-#2551 / LDM-#2552: what `ldm share start` says when the tunnel fails.

#2552: the planned address was printed as "Public URL: ..." before the tunnel
existed, and stayed on screen above the error when it then failed, reading as
though sharing had worked. It now reads "Will share at", and the failure says
the address is not live.

#2551: a stopped project has been refused before any tunnel starts since
LDM-#2009. A container that is up while Liferay is still booting is let
through on purpose, and the gateway then says only "Downstream Offline: local
port(s) 8080 not responsive" -- which testers read as "the project isn't
running". The failure now names what the project is actually doing.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.share import ShareService
from ldm_core.tests.test_share import MockManager

OFFLINE = "Downstream Offline: local port(s) 8080 not responsive."


class ProjectManager(MockManager):
    """A project whose container reports ``state`` and ``health``."""

    def __init__(self, state="running", health="running"):
        super().__init__()
        self.state = state
        self.health = health
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        self.root.mkdir()
        # `_publishes_direct_port` asks the composer whether SSL is on.
        self.composer = MagicMock()
        self.composer._is_ssl_active.return_value = False

    def detect_project_path(self, project_id=None):
        # cmd_start names the project after its folder.
        return self.root

    def get_container_state(self, container_name, target_name=None):
        return self.state

    def get_container_status(self, container_name, target_name=None):
        # cmd_start's own pre-flight (LDM-#2009) reads this too; a booting
        # container passes it, which is the case under test.
        return self.health if self.state == "running" else self.state


def failed_start(manager, reason=OFFLINE):
    """Runs a native `share start` whose tunnel health check fails."""
    service = ShareService(manager)
    service._ensure_binary = MagicMock(return_value=Path("/fake/bin/lfr-tunnel"))  # type: ignore[method-assign]
    service._resolve_existing_binary = MagicMock(return_value=None)  # type: ignore[method-assign]
    service._get_tunnel_api_state = MagicMock(return_value={})  # type: ignore[method-assign]
    service._get_auth_token = MagicMock(return_value="token")  # type: ignore[method-assign]
    service._poll_tunnel_health = MagicMock(return_value=(False, reason))  # type: ignore[method-assign]
    started = MagicMock(returncode=0, stdout="", stderr="")
    with (
        patch("ldm_core.handlers.share.UI") as ui,
        patch("subprocess.run", return_value=started),
    ):
        service.cmd_start(
            project_id="demo",
            subdomain="demo",
            domain="lfr-demo.se",
            ports="8080",
            provider="lfr-tunnel",
        )
    return ui


def die_call(ui):
    calls = [c for c in ui.die.call_args_list if "Unable to establish" in c.args[0]]
    assert len(calls) == 1, ui.die.call_args_list
    return calls[0]


class ThePlannedAddressIsNotCalledPublic(unittest.TestCase):
    def test_it_reads_will_share_at(self):
        ui = failed_start(ProjectManager())
        notes = [str(c.args[0]) for c in ui.info.call_args_list]
        self.assertTrue(any(n.startswith("Will share at:") for n in notes), notes)
        self.assertFalse(any("Public URL" in n for n in notes), notes)

    def test_the_failure_says_the_address_is_not_live(self):
        call = die_call(failed_start(ProjectManager()))
        self.assertEqual(
            call.kwargs["details"],
            "Nothing was shared: https://demo.lfr-demo.se is not live.",
        )
        self.assertEqual(call.kwargs["exit_code"], 3)


class DownstreamOfflineNamesTheProjectsState(unittest.TestCase):
    def tip(self, manager, reason=OFFLINE):
        return die_call(failed_start(manager, reason)).kwargs["tip"]

    def test_liferay_still_starting(self):
        tip = self.tip(ProjectManager(state="running", health="starting"))
        self.assertIn("Liferay in 'demo' is still starting", tip)
        self.assertIn("ldm status demo", tip)

    def test_liferay_failing_its_healthcheck(self):
        tip = self.tip(ProjectManager(state="running", health="unhealthy"))
        self.assertIn("failing its healthcheck", tip)
        self.assertIn("ldm logs demo", tip)

    def test_running_and_healthy_but_the_port_does_not_answer(self):
        tip = self.tip(ProjectManager(state="running", health="healthy"))
        self.assertIn("running, but nothing answered on port 8080", tip)
        self.assertIn("--ports", tip)

    def test_the_running_tip_never_points_at_ldm_status(self):
        """LDM-#2604: `ldm status` shows no port."""
        tip = self.tip(ProjectManager(state="running", health="healthy"))
        self.assertNotIn("ldm status", tip)
        self.assertIn("docker port demo", tip)

    def test_a_port_other_than_the_published_one_names_the_published_one(self):
        manager = ProjectManager(state="running", health="healthy")
        service = ShareService(manager)
        tip = service._downstream_offline_hint(OFFLINE, {"port": 8081}, "demo", "18999")
        self.assertIn("nothing answered on port 18999", tip)
        self.assertIn("ldm share start demo --ports 8081", tip)

    def test_an_ssl_project_is_told_it_publishes_no_port(self):
        """The case seen verifying v2.27.1-pre.1: --ports onto an SSL project."""
        manager = ProjectManager(state="running", health="healthy")
        manager.composer = MagicMock()
        manager.composer._is_ssl_active.return_value = True
        service = ShareService(manager)
        meta = {"host_name": "aica-e2e.demo", "port": 8080}
        tip = service._downstream_offline_hint(OFFLINE, meta, "demo", "18999")
        self.assertIn("publishes no local port", tip)
        self.assertIn("https://aica-e2e.demo", tip)
        self.assertIn("ldm run demo --no-ssl", tip)
        self.assertNotIn("ldm status", tip)

    def test_a_project_that_stopped_after_the_pre_flight(self):
        """Read the state, not the health: an exited container can keep a
        stale 'healthy' (LDM-#2429)."""
        manager = ProjectManager(state="running", health="healthy")
        service = ShareService(manager)
        manager.state = "exited"
        tip = service._downstream_offline_hint(OFFLINE, {}, "demo", "8080")
        self.assertIn("Project 'demo' is not running", tip)
        self.assertIn("ldm start demo", tip)

    def test_other_failures_get_no_project_hint(self):
        """A conflict or an auth failure is not about the project."""
        tip = self.tip(
            ProjectManager(state="running", health="starting"),
            reason="Subdomain Conflict: Subdomain 'demo' is already taken.",
        )
        self.assertIsNone(tip)


if __name__ == "__main__":
    unittest.main()
