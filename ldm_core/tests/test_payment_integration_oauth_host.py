"""A payment integration's OAuth application gets the container (LDM-#2745).

Liferay calls a ``commercePaymentIntegration`` itself, from its container, at
the home page URL of the integration's OAuth application plus a fixed path
(``/set-up-payment``, ``/authorize``, ``/capture``, ...). The application is a
user agent one, so the rewrite gave it the public ``<LCP id>.<host>`` over
https, which inside the Liferay container resolves to Liferay itself. The
address that worked (LDM 2.27.6, SSL, Liferay 2026.Q4.3) was the container:
``<project>-<LCP id>:<port>`` over http.

These build a real zip, run the real rewrite and read the zip back.
"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import yaml

from ldm_core.tests.test_workspace import MockWorkspaceManager

HOST = "e2e.localhost"
FOLDER = "pay-provider"
LCP_ID = "payprovider"
INTERNAL = f"e2e-boot-{LCP_ID}:8000"
PUBLIC = f"{LCP_ID}.{HOST}"
PID = "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationUserAgentConfiguration"

# The shape the issue reports: one user agent application, named by the
# payment integration's oAuth2ApplicationExternalReferenceCode.
CX_YAML = """\
pay-oaua:
    .serviceAddress: localhost:8000
    .serviceScheme: http
    name: Pay Provider OAuth
    scopes:
        - Liferay.Headless.Commerce.Admin.Order.everything
    type: oAuthApplicationUserAgent
    homePageURL: http://localhost:8000
    redirectURIs:
        - http://localhost:8000/o/oauth2/redirect
    typeSettings:
        - .serviceAddress=localhost:8000
        - .serviceScheme=http
        - homePageURL=http://localhost:8000
pay-provider:
    key: pay-provider
    name: Pay Provider
    oAuth2ApplicationExternalReferenceCode: pay-oaua
    paymentIntegrationType: 3
    type: commercePaymentIntegration
"""


class _Zip(unittest.TestCase):
    def setUp(self):
        self.manager = MockWorkspaceManager()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "e2e-boot"
        self.root.mkdir()
        self.zip_path = self.root / f"{FOLDER}.zip"

    def write(self, name, text):
        self.member = name
        with zipfile.ZipFile(self.zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(name, text)

    def rewrite(self):
        self.manager.read_meta = lambda *_a, **_k: {"ssl": "true"}  # type: ignore[method-assign,assignment,misc]
        with patch("ldm_core.workspace.utils.UI"):
            self.manager.workspace._rewrite_oauth_urls_in_zip(
                self.zip_path,
                HOST,
                FOLDER,
                root_dir=self.root,
                ext_id=LCP_ID,
                service_host=INTERNAL,
            )
        return self.zip_path.read_bytes()

    def config(self):
        with zipfile.ZipFile(self.zip_path) as zf:
            text = zf.read(self.member).decode("utf-8")
        return (
            json.loads(text) if self.member.endswith(".json") else yaml.safe_load(text)
        )


class ThePaymentApplicationIsCalledInsideDocker(_Zip):
    def test_client_extension_yaml_gets_the_container_over_http(self):
        self.write("client-extension.yaml", CX_YAML)
        self.rewrite()
        app = self.config()["pay-oaua"]

        self.assertEqual(INTERNAL, app[".serviceAddress"])
        self.assertEqual("http", app[".serviceScheme"])
        self.assertEqual(f"http://{INTERNAL}", app["homePageURL"])
        self.assertEqual(
            [
                f".serviceAddress={INTERNAL}",
                ".serviceScheme=http",
                f"homePageURL=http://{INTERNAL}",
            ],
            app["typeSettings"],
        )

    def test_redirect_uris_stay_public(self):
        """The browser follows the OAuth redirect, so it stays on Traefik."""
        self.write("client-extension.yaml", CX_YAML)
        self.rewrite()

        self.assertEqual(
            [f"https://{PUBLIC}/o/oauth2/redirect"],
            self.config()["pay-oaua"]["redirectURIs"],
        )

    def test_the_built_config_keyed_by_pid_and_erc(self):
        """The CX build keys an application ``<configuration PID>~<ERC>``."""
        blocks = yaml.safe_load(CX_YAML)
        blocks[f"{PID}~pay-oaua"] = blocks.pop("pay-oaua")
        self.write(f"{FOLDER}.client-extension-config.json", json.dumps(blocks))
        self.rewrite()
        app = self.config()[f"{PID}~pay-oaua"]

        self.assertEqual(INTERNAL, app[".serviceAddress"])
        self.assertEqual("http", app[".serviceScheme"])
        self.assertEqual(f"http://{INTERNAL}", app["homePageURL"])

    def test_a_second_pass_leaves_the_zip_alone(self):
        """LDM-#2588: no repack, or Liferay restarts the bundle every run."""
        self.write("client-extension.yaml", CX_YAML)
        first = self.rewrite()
        second = self.rewrite()

        self.assertEqual(first, second)


class AUserAgentNoPaymentNamesStaysPublic(_Zip):
    def test_it_keeps_the_public_host(self):
        blocks = yaml.safe_load(CX_YAML)
        blocks["pay-provider"]["oAuth2ApplicationExternalReferenceCode"] = (
            "some-other-oaua"
        )
        self.write("client-extension.yaml", yaml.safe_dump(blocks))
        self.rewrite()
        app = self.config()["pay-oaua"]

        self.assertEqual(PUBLIC, app[".serviceAddress"])
        self.assertEqual("https", app[".serviceScheme"])
        self.assertEqual(f"https://{PUBLIC}", app["homePageURL"])


if __name__ == "__main__":
    unittest.main()
