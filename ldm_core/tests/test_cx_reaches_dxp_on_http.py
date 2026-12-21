"""On an HTTP project, a client extension's container must be able to reach DXP.

LDM-#2747, measured on Colima with DXP 2026.q1.16-lts and an extension built
on Liferay's Spring Boot library (`com.liferay.client.extension.util.spring.
boot3` 1.0.9):

- the routes give `com.liferay.lxc.dxp.mainDomain = localhost:8080`, Tomcat's
  port (LDM-#2289), not the port LDM publishes;
- `localhost` in the container is the Docker host (`extra_hosts`), where a
  127.0.0.1-bound port is not reachable, so fetching the client ID and the
  JWKS was refused and the extension never started;
- the `liferay` alias is shared by every project's Liferay on `liferay-net`;
- the Liferay container's own name reached it, but Liferay answered
  "Invalid host name" until that name was in `virtual.hosts.valid.hosts`.

Both halves of the fix are asserted here: the extension is pointed at the
container name, and Liferay accepts that name.
"""

import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.config import TargetNode
from ldm_core.handlers.composer import ComposerService
from ldm_core.handlers.share import ShareService
from ldm_core.handlers.workspace import WorkspaceService

EXT_ID = "se-estimator-calc"
KEY = "COM_LIFERAY_LXC_DXP_MAINDOMAIN"


def _cx_env(meta=None, ssl=False, own_env=None):
    """The `environment:` list the composer builds for the extension service."""
    with patch.dict(os.environ, {}, clear=True):
        mgr = MagicMock()
        mgr.workspace = WorkspaceService(mgr)
        mgr.workspace.scan_client_extensions = MagicMock(
            return_value=[
                {
                    "id": EXT_ID,
                    "deploy": True,
                    "is_service": True,
                    "path": "/tmp/ms",
                    "env": own_env or {"JAVA_OPTS": "-Xmx1g"},
                }
            ]
        )
        paths = {
            "root": Path("/tmp/p"),
            "cx": Path("/tmp/p/cx"),
            "ce_dir": Path("/tmp/p/ce"),
        }
        node = TargetNode(name="local", host="localhost", is_default=True)
        with patch("ldm_core.config.get_active_target", return_value=node):
            services = ComposerService(mgr)._build_extensions_services(
                paths, meta or {}, "localhost", "proj", ssl
            )
        return services[f"proj-{EXT_ID}"]["environment"]


def _effective(env, key):
    """The value Docker applies: the last one listed."""
    values = [e.split("=", 1)[1] for e in env if e.startswith(f"{key}=")]
    return values[-1] if values else None


class TheExtensionIsPointedAtLiferaysContainer(unittest.TestCase):
    def test_an_http_project_uses_the_container_name_and_tomcats_port(self):
        self.assertEqual(_effective(_cx_env(), KEY), "proj:8080")

    def test_a_renamed_liferay_container_is_followed(self):
        env = _cx_env({"liferay_container_name": "my-portal"})
        self.assertEqual(_effective(env, KEY), "my-portal:8080")

    def test_an_ssl_project_is_unchanged(self):
        """SSL goes through the proxy and the host name; not measured broken."""
        self.assertIsNone(_effective(_cx_env(ssl=True), KEY))

    def test_a_scaled_liferay_has_no_single_name_to_point_at(self):
        self.assertIsNone(_effective(_cx_env({"scale_liferay": "2"}), KEY))

    def test_an_extension_that_sets_it_itself_still_wins(self):
        env = _cx_env(own_env={KEY: "dxp.example.test"})
        self.assertEqual(_effective(env, KEY), "dxp.example.test")


class _Manager:
    def __init__(self):
        self.args = MagicMock()
        self.args.share = False
        self.args.tunnel_managed_cors = False
        self.config = MagicMock()
        self.config.get_global_config.return_value = {}
        self.share = ShareService(self)
        self.share._advertised_base_domains = MagicMock(return_value=[])  # type: ignore[method-assign]
        self.non_interactive = True

    def get_resolved_ip(self, _host):
        return "127.0.0.1"


class LiferayAcceptsItsContainerName(unittest.TestCase):
    def _valid_hosts(self, meta):
        manager = _Manager()
        with patch.dict(os.environ, {}, clear=True):
            ComposerService(manager)._inject_liferay_share_env(
                {"root": Path("/fake")}, meta, "localhost", "proj", False, 8080
            )
        props = manager.config.update_portal_ext.call_args.args[1]
        return props["virtual.hosts.valid.hosts"].split(",")

    def test_the_container_name_is_a_valid_host(self):
        self.assertIn("proj", self._valid_hosts({}))

    def test_a_renamed_container_is_the_one_listed(self):
        hosts = self._valid_hosts({"liferay_container_name": "my-portal"})
        self.assertIn("my-portal", hosts)

    def test_the_existing_hosts_are_kept(self):
        hosts = self._valid_hosts({})
        for host in ("localhost", "127.0.0.1", "liferay"):
            self.assertIn(host, hosts)


if __name__ == "__main__":
    unittest.main()
