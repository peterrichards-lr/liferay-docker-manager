"""`ldm deploy` writes the OAuth addresses `ldm run` writes (LDM-#2707).

Two gaps left by LDM-#2601:

1. Only the `ldm run` scan called `_rewrite_oauth_urls_in_zip`. `ldm deploy`,
   the `ldm dev` monitor and `ldm import` go through `_sync_cx_artifact`,
   which moved the zip into `osgi/client-extensions/` with
   `http://localhost:<port>` still in it, so Liferay registered the
   application there until the next `ldm stop` + `ldm run`.
2. Liferay calls a USER-AGENT application too, for the object actions,
   workflow actions and validation rules bound to it: at the application's
   address plus each action's `resourcePath`. That address is the public
   `https://<LCP id>.<host>`, which inside the Liferay container resolves to
   Liferay itself. Liferay calls an absolute `resourcePath` as written, so a
   relative one is made absolute on the extension's container on
   `liferay-net`. The application's own address stays public: the browser
   uses it.

The config shape is the one Liferay's CX build writes (ldm-cx-samples
`ecopulse-object-action`, liferay-learning-management `liferay-lms-etc-node`):
each block is keyed `<configuration PID>~<ERC>`, and an action names its
application in `oAuth2ApplicationExternalReferenceCode`, with `resourcePath`
both as a field and as a `typeSettings` entry.

Nothing here is mocked but the port probe: the zip is real, the sync is the
real `_sync_cx_artifact`, and every assertion reads the zip Liferay would read.
"""

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.workspace import WorkspaceService
from ldm_core.tests.test_workspace_hydration import _FakeManager

PROJECT = "e2e-boot"
HOST = "e2e.localhost"
FOLDER = "ecopulse-headless-auth"
LCP_ID = "ecopulseheadlessauth"
INTERNAL = f"{PROJECT}-{LCP_ID}:3002"
PUBLIC = f"https://{LCP_ID}.{HOST}"

OAUTH = "com.liferay.oauth2.provider.configuration.OAuth2Provider"
HEADLESS_KEY = f"{OAUTH}ApplicationHeadlessServerConfiguration~svc-oahs"
USER_AGENT_KEY = f"{OAUTH}ApplicationUserAgentConfiguration~svc-oaua"
OBJECT_ACTION = "com.liferay.object.internal.configuration."
OBJECT_ACTION += "FunctionObjectActionExecutorImplConfiguration~"
WORKFLOW_ACTION = "com.liferay.portal.workflow.kaleo.runtime.internal."
WORKFLOW_ACTION += "configuration.FunctionActionExecutorImplConfiguration~"


def _action(kind, erc, path):
    return {
        "type": kind,
        "buildTimestamp": 1,
        "oAuth2ApplicationExternalReferenceCode": erc,
        "resourcePath": path,
        "typeSettings": [
            f"oAuth2ApplicationExternalReferenceCode={erc}",
            f"resourcePath={path}",
        ],
    }


def _config():
    return {
        HEADLESS_KEY: {
            "type": "oAuthApplicationHeadlessServer",
            "buildTimestamp": 1,
            ".serviceAddress": "localhost:3002",
            ".serviceScheme": "http",
            "homePageURL": "http://localhost:3002",
            "typeSettings": [
                ".serviceAddress=localhost:3002",
                ".serviceScheme=http",
            ],
        },
        USER_AGENT_KEY: {
            "type": "oAuthApplicationUserAgent",
            "buildTimestamp": 1,
            ".serviceAddress": "localhost:3002",
            ".serviceScheme": "http",
            "homePageURL": "http://localhost:3002",
            "redirectURIs": ["http://localhost:3002/o/oauth2/redirect"],
            "typeSettings": [".serviceAddress=localhost:3002", ".serviceScheme=http"],
        },
        f"{OBJECT_ACTION}ua-object": _action("objectAction", "svc-oaua", "/object"),
        f"{WORKFLOW_ACTION}ua-workflow": _action(
            "workflowAction", "svc-oaua", "/workflow"
        ),
        f"{OBJECT_ACTION}ua-absolute": _action(
            "objectAction", "svc-oaua", "https://example.com/hook"
        ),
        f"{OBJECT_ACTION}hs-object": _action("objectAction", "svc-oahs", "/headless"),
    }


def _cx_zip(path: Path, config=None, *, service=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lcp: dict[str, object] = {
        "id": LCP_ID,
        "kind": "Deployment",
        "loadBalancer": {"targetPort": 3002},
    }
    if service:
        lcp["ports"] = [{"external": True, "port": 3002}]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            f"{FOLDER}.client-extension-config.json",
            json.dumps(config or _config(), indent=2),
        )
        archive.writestr("LCP.json", json.dumps(lcp))
        archive.writestr("Dockerfile", "FROM node:22\n")
        archive.writestr("server.js", "require('http').createServer().listen(3002);")
    return path


class _DeployCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        env = patch.dict(os.environ, {"LDM_HOME": str(base / "ldm-home")})
        env.start()
        self.addCleanup(env.stop)

        self.root = base / PROJECT
        self.root.mkdir()
        self.paths = {
            "root": self.root,
            "cx": self.root / "osgi" / "client-extensions",
        }
        self.paths["cx"].mkdir(parents=True)
        self.manager = _FakeManager(self.root)
        # The only probe of the host: nothing here may bind a real port.
        self.manager.port_is_reserved = lambda *_a, **_k: False  # type: ignore[method-assign]
        # `_parse_lcp_json` drops the LCP id if its validator is missing.
        diagnostics = MagicMock()
        diagnostics.validate_lcp_json.return_value = ("Valid", True, [])
        self.manager.diagnostics = diagnostics  # type: ignore[attr-defined]
        self.service = WorkspaceService(self.manager)
        self.source = _cx_zip(base / "workspace" / "dist" / f"{FOLDER}.zip")

    def meta(self, **extra):
        meta = {
            "container_name": PROJECT,
            "ssl": "true",
            f"port_{LCP_ID}": "58081",
            **extra,
        }
        self.manager.write_meta(self.root, meta)

    def deploy(self):
        with patch("ldm_core.workspace.utils.UI"):
            self.service._sync_cx_artifact(self.source, self.paths)
        return self.paths["cx"] / self.source.name

    @staticmethod
    def blocks(zip_path):
        with zipfile.ZipFile(zip_path) as archive:
            return json.loads(archive.read(f"{FOLDER}.client-extension-config.json"))


class DeployWritesTheRunAddresses(_DeployCase):
    """Gap 1: the zip in `osgi/client-extensions/` carries the run addresses."""

    def test_the_headless_server_gets_the_container_address(self):
        self.meta(host_name=HOST)
        block = self.blocks(self.deploy())[HEADLESS_KEY]

        self.assertEqual(INTERNAL, block[".serviceAddress"])
        self.assertEqual("http", block[".serviceScheme"])
        self.assertEqual(f"http://{INTERNAL}", block["homePageURL"])
        self.assertEqual(
            [f".serviceAddress={INTERNAL}", ".serviceScheme=http"],
            block["typeSettings"],
        )

    def test_the_user_agent_keeps_the_public_address(self):
        self.meta(host_name=HOST)
        block = self.blocks(self.deploy())[USER_AGENT_KEY]

        self.assertEqual(PUBLIC, block["homePageURL"])
        self.assertEqual([f"{PUBLIC}/o/oauth2/redirect"], block["redirectURIs"])
        self.assertEqual(f"{LCP_ID}.{HOST}", block[".serviceAddress"])

    def test_liferay_never_sees_the_unrewritten_zip(self):
        """The rewrite happens BEFORE the move into the watched directory."""
        self.meta(host_name=HOST)
        from ldm_core.workspace import hydration

        landed = []
        real_move = hydration.safe_move

        def move(src, dst):
            landed.append(self.blocks(src)[HEADLESS_KEY][".serviceAddress"])
            return real_move(src, dst)

        with patch.object(hydration, "safe_move", side_effect=move):
            self.deploy()

        self.assertEqual([INTERNAL], landed)

    def test_without_a_host_name_the_zip_is_deployed_untouched(self):
        """`ldm import` before first boot: the run path skips it too."""
        self.meta()
        deployed = self.deploy()

        self.assertEqual(self.source.read_bytes(), deployed.read_bytes())

    def test_without_project_meta_the_zip_is_deployed_untouched(self):
        deployed = self.deploy()

        self.assertEqual(self.source.read_bytes(), deployed.read_bytes())


class AUserAgentsActionsReachTheContainer(_DeployCase):
    """Gap 2: Liferay calls the actions bound to a user-agent application."""

    def test_a_relative_resource_path_becomes_the_container_url(self):
        self.meta(host_name=HOST)
        blocks = self.blocks(self.deploy())

        for key, path in (
            (f"{OBJECT_ACTION}ua-object", "/object"),
            (f"{WORKFLOW_ACTION}ua-workflow", "/workflow"),
        ):
            with self.subTest(key=key):
                want = f"http://{INTERNAL}{path}"
                self.assertEqual(want, blocks[key]["resourcePath"])
                self.assertIn(f"resourcePath={want}", blocks[key]["typeSettings"])

    def test_an_absolute_resource_path_is_left_alone(self):
        self.meta(host_name=HOST)
        block = self.blocks(self.deploy())[f"{OBJECT_ACTION}ua-absolute"]

        self.assertEqual("https://example.com/hook", block["resourcePath"])
        self.assertIn("resourcePath=https://example.com/hook", block["typeSettings"])

    def test_a_headless_servers_action_stays_relative(self):
        """Its application's address is already the container."""
        self.meta(host_name=HOST)
        block = self.blocks(self.deploy())[f"{OBJECT_ACTION}hs-object"]

        self.assertEqual("/headless", block["resourcePath"])

    def test_a_second_pass_leaves_the_zip_alone(self):
        """LDM-#2588: no repack, or Liferay restarts the bundle every run."""
        self.meta(host_name=HOST)
        deployed = self.deploy()
        first = deployed.read_bytes()
        with patch("ldm_core.workspace.utils.UI"):
            self.service._rewrite_oauth_urls_in_zip(
                deployed,
                HOST,
                FOLDER,
                self.root,
                ext_id=LCP_ID,
                service_host=INTERNAL,
            )

        self.assertEqual(first, deployed.read_bytes())

    def test_without_a_container_nothing_is_made_absolute(self):
        """No service host: there is no container on liferay-net to call."""
        self.meta(host_name=HOST)
        _cx_zip(self.source, service=False)
        with patch(
            "ldm_core.workspace.hydration.zip_cx_is_service", return_value=False
        ):
            block = self.blocks(self.deploy())[f"{OBJECT_ACTION}ua-object"]

        self.assertEqual("/object", block["resourcePath"])


if __name__ == "__main__":
    unittest.main()
