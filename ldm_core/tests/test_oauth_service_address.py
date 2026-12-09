"""An OAuth client extension is given addresses that answer (LDM-#2601).

Two defects, both measured on real projects:

1. The public name was the extension's FOLDER (``ecopulse-headless-auth``),
   but Traefik routes its LCP id (``ecopulseheadlessauth``):
   ``http://ecopulse-headless-auth.e2e.localhost/ready`` answered 404 and
   ``http://ecopulseheadlessauth.e2e.localhost/ready`` 200 (2.27.0,
   ldm-cx-samples v1.4.1).
2. Liferay calls a headless-server extension at ``homePageURL`` plus the
   action's resource path (``PortalCatapultImpl._getLocation``). Inside the
   Liferay container the public name resolves to Liferay itself (2.27.1, SSL,
   Windows), so object and workflow actions failed. The address that works is
   the extension's container on ``liferay-net``: ``<project>-<id>:<port>``.

A user-agent block is called by a browser, so it keeps the public URL.
"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ldm_core.handlers.composer import ComposerService
from ldm_core.tests.test_workspace import MockWorkspaceManager

HOST = "e2e.localhost"
FOLDER = "ecopulse-headless-auth"
LCP_ID = "ecopulseheadlessauth"
INTERNAL = f"e2e-boot-{LCP_ID}:3002"

HEADLESS = {
    "type": "oAuthApplicationHeadlessServer",
    "buildTimestamp": 1,
    ".serviceAddress": "localhost:3002",
    ".serviceScheme": "http",
    "homePageURL": "http://localhost:3002",
    "typeSettings": [
        ".serviceAddress=localhost:3002",
        ".serviceScheme=http",
        "homePageURL=http://localhost:3002",
    ],
}
USER_AGENT = {
    "type": "oAuthApplicationUserAgent",
    "buildTimestamp": 1,
    "homePageURL": "http://localhost:3002",
    "redirectURIs": ["http://localhost:3002/o/oauth2/redirect"],
}


class _Zip(unittest.TestCase):
    def setUp(self):
        self.manager = MockWorkspaceManager()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "e2e-boot"
        self.root.mkdir()
        self.zip_path = self.root / f"{FOLDER}.zip"

    def write(self, blocks):
        with zipfile.ZipFile(self.zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                f"{FOLDER}.client-extension-config.json", json.dumps(blocks, indent=2)
            )

    def rewrite(self, ssl=False, service_host=INTERNAL, meta=None):
        meta = dict(meta or {}, ssl="true" if ssl else "false")
        self.manager.read_meta = lambda *_a, **_k: meta  # type: ignore[method-assign,assignment,misc]
        with patch("ldm_core.workspace.utils.UI"):
            self.manager.workspace._rewrite_oauth_urls_in_zip(
                self.zip_path,
                HOST,
                FOLDER,
                root_dir=self.root,
                ext_id=LCP_ID,
                service_host=service_host,
            )
        return self.zip_path.read_bytes()

    def block(self, key):
        with zipfile.ZipFile(self.zip_path) as zf:
            return json.loads(zf.read(f"{FOLDER}.client-extension-config.json"))[key]


class AHeadlessServerIsCalledInsideDocker(_Zip):
    def test_it_gets_the_container_address_over_http(self):
        self.write({"app": dict(HEADLESS)})
        self.rewrite(ssl=True)
        block = self.block("app")

        self.assertEqual(INTERNAL, block[".serviceAddress"])
        self.assertEqual("http", block[".serviceScheme"])
        self.assertEqual(f"http://{INTERNAL}", block["homePageURL"])

    def test_typesettings_agree(self):
        self.write({"app": dict(HEADLESS)})
        self.rewrite(ssl=True)

        self.assertEqual(
            [
                f".serviceAddress={INTERNAL}",
                ".serviceScheme=http",
                f"homePageURL=http://{INTERNAL}",
            ],
            self.block("app")["typeSettings"],
        )

    def test_an_address_an_older_ldm_wrote_is_corrected(self):
        """The folder-name host the rewrite wrote before LDM-#2601."""
        stale = dict(HEADLESS)
        stale[".serviceAddress"] = f"{FOLDER}.{HOST}"
        stale[".serviceScheme"] = "https"
        stale["homePageURL"] = f"https://{FOLDER}.{HOST}"
        stale["typeSettings"] = []
        self.write({"app": stale})
        self.rewrite(ssl=True)
        block = self.block("app")

        self.assertEqual(INTERNAL, block[".serviceAddress"])
        self.assertEqual("http", block[".serviceScheme"])
        self.assertEqual(f"http://{INTERNAL}", block["homePageURL"])

    def test_a_second_pass_leaves_the_zip_alone(self):
        """LDM-#2588: no repack, or Liferay restarts the bundle every run."""
        self.write({"app": dict(HEADLESS)})
        first = self.rewrite(ssl=True)
        second = self.rewrite(ssl=True)

        self.assertEqual(first, second)


class AUserAgentIsCalledByTheBrowser(_Zip):
    def test_it_gets_the_public_lcp_id_host(self):
        self.write({"app": dict(USER_AGENT)})
        self.rewrite(ssl=True)
        block = self.block("app")

        self.assertEqual(f"https://{LCP_ID}.{HOST}", block["homePageURL"])
        self.assertEqual(
            [f"https://{LCP_ID}.{HOST}/o/oauth2/redirect"], block["redirectURIs"]
        )

    def test_without_ssl_the_port_is_read_under_the_lcp_id(self):
        """`_resolve_and_persist_cx_port` saves `port_<id>`, not the folder."""
        self.write({"app": dict(USER_AGENT)})
        self.rewrite(meta={f"port_{LCP_ID}": "58081"})

        self.assertEqual(
            f"http://{LCP_ID}.{HOST}:58081", self.block("app")["homePageURL"]
        )

    def test_a_folder_name_redirect_from_an_older_ldm_is_corrected(self):
        stale = dict(USER_AGENT)
        stale["homePageURL"] = f"https://{FOLDER}.{HOST}"
        stale["redirectURIs"] = [f"https://{FOLDER}.{HOST}/o/oauth2/redirect"]
        self.write({"app": stale})
        self.rewrite(ssl=True)
        block = self.block("app")

        self.assertEqual(f"https://{LCP_ID}.{HOST}", block["homePageURL"])
        self.assertEqual(
            [f"https://{LCP_ID}.{HOST}/o/oauth2/redirect"], block["redirectURIs"]
        )


class TheScannerAndTheComposerAgree(unittest.TestCase):
    """The seam: the address written into the config must be the container
    the composer actually creates, at the port it listens on."""

    def test_the_service_host_names_the_composed_container(self):
        ext = {
            "id": LCP_ID,
            "deploy": True,
            "is_service": True,
            "path": "/tmp/x",
            "loadBalancer": {"targetPort": 3002},
        }
        host = ComposerService.extension_service_host(
            {"container_name": "e2e-boot"}, Path("/tmp/e2e-boot"), LCP_ID, ext
        )

        manager = MockWorkspaceManager()
        manager.workspace.scan_client_extensions = lambda *_a, **_k: [ext]  # type: ignore[method-assign]
        composer = ComposerService(manager)
        services = composer._build_extensions_services(
            {"root": Path("/tmp/e2e-boot"), "cx": Path("/tmp/cx")},
            {},
            HOST,
            "e2e-boot",
            False,
        )

        name, _, port = host.partition(":")
        self.assertIn(name, services)
        self.assertEqual(name, services[name].get("container_name"))
        self.assertEqual("3002", port)

    def test_only_a_microservice_gets_an_internal_address(self):
        from ldm_core.workspace.metadata import _service_host

        meta = {"container_name": "e2e-boot"}
        ext = {"loadBalancer": {"targetPort": 3002}}
        self.assertIsNone(_service_host(meta, Path("/tmp/p"), LCP_ID, ext, False))
        self.assertEqual(
            INTERNAL, _service_host(meta, Path("/tmp/p"), LCP_ID, ext, True)
        )


class TheFolderScannerPassesTheAddresses(unittest.TestCase):
    """The caller seam: `_process_existing_cx_folders` must hand the rewrite
    the LCP id and the container address, or the tests above prove a
    function nothing calls with those arguments."""

    def test_it_passes_the_lcp_id_and_the_service_host(self):
        from ldm_core.workspace import metadata

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "e2e-boot"
            source = root / "client-extensions"
            folder = source / FOLDER
            folder.mkdir(parents=True)
            osgi = root / "osgi" / "client-extensions"
            osgi.mkdir(parents=True)
            (osgi / f"{FOLDER}.zip").write_bytes(b"PK")

            calls = []

            class Scanner:
                manager = None

                def _rewrite_oauth_urls_in_zip(self, *args, **kwargs):
                    calls.append((args, kwargs))

            info = {
                "type": "oAuthApplicationHeadlessServer",
                "id": LCP_ID,
                "loadBalancer": {"targetPort": 3002},
            }
            with (
                patch.object(metadata, "_scan_extension_metadata", return_value=info),
                patch.object(metadata, "folder_cx_is_service", return_value=True),
                patch.object(
                    metadata, "_resolve_and_persist_cx_port", return_value=58081
                ),
            ):
                metadata._process_existing_cx_folders(
                    Scanner(),
                    source,
                    osgi,
                    root,
                    HOST,
                    {"container_name": "e2e-boot"},
                    [],
                    set(),
                )

        self.assertEqual(1, len(calls))
        _args, kwargs = calls[0]
        self.assertEqual(LCP_ID, kwargs.get("ext_id"))
        self.assertEqual(INTERNAL, kwargs.get("service_host"))


if __name__ == "__main__":
    unittest.main()
