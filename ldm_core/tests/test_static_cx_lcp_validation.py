"""A stock static client extension's LCP.json is not reported (LDM-#2607).

Liferay's CX build writes every static extension (themeCSS, themeFavicon,
themeSpritemap, customElement) with `loadBalancer.cdn: true` and no `ports`,
which is what makes LDM serve it without a container (LDM-#2534). The
loadBalancer/external-port check flagged every one, on every run, and its
only remedy -- declaring a port -- would bring the container back.

The LCP.json and Dockerfile here are the shape measured across
ldm-cx-samples' built zips.
"""

import io
import json
import unittest
import zipfile
from unittest.mock import patch

from ldm_core.handlers.validation import ClientExtensionAnalyzer
from ldm_core.workspace.metadata import cx_is_service

MESSAGE = "loadBalancer defined but no ports are marked as 'external: true'."

STATIC_LCP = {
    "id": "ecopulsethemecss",
    "kind": "Deployment",
    "loadBalancer": {"cdn": True, "targetPort": 80},
    "memory": 50,
    "cpu": 0.1,
}
STATIC_DOCKERFILE = "FROM liferay/caddy:latest\nCOPY static/ /public_html/\n"

SERVICE_LCP = {
    "id": "ecopulsemicroservice",
    "kind": "Deployment",
    "loadBalancer": {"targetPort": 3001},
    "ports": [{"port": 3001, "protocol": "HTTP"}],
}


def _zip(lcp, dockerfile):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("LCP.json", json.dumps(lcp))
        zf.writestr("Dockerfile", dockerfile)
    buf.seek(0)
    return buf


class StockStaticExtension(unittest.TestCase):
    def test_lcp_check_reports_nothing(self):
        errors = ClientExtensionAnalyzer.validate_lcp_json_structure(STATIC_LCP)
        self.assertNotIn(MESSAGE, errors)

    def test_the_import_analyzer_passes_it(self):
        with (
            patch("ldm_core.handlers.validation.UI.error") as error,
            zipfile.ZipFile(_zip(STATIC_LCP, STATIC_DOCKERFILE)) as zf,
        ):
            self.assertTrue(ClientExtensionAnalyzer._analyze_zip(zf, "theme.zip"))
        error.assert_not_called()

    def test_it_is_the_shape_ldm_serves_without_a_container(self):
        """The exemption matches what #2534 treats as static."""
        members = {
            "LCP.json": lambda: json.dumps(STATIC_LCP),
            "Dockerfile": lambda: STATIC_DOCKERFILE,
        }
        self.assertFalse(cx_is_service(members))


class ServicesStillChecked(unittest.TestCase):
    def test_a_service_without_an_external_port_is_reported(self):
        errors = ClientExtensionAnalyzer.validate_lcp_json_structure(SERVICE_LCP)
        self.assertIn(MESSAGE, errors)

    def test_cdn_with_ports_but_none_external_is_reported(self):
        """Something listens, so the port question is real again."""
        lcp = dict(STATIC_LCP, ports=[{"port": 8080}])
        errors = ClientExtensionAnalyzer.validate_lcp_json_structure(lcp)
        self.assertIn(MESSAGE, errors)

    def test_a_service_with_an_external_port_is_not(self):
        lcp = dict(SERVICE_LCP, ports=[{"port": 3001, "external": True}])
        errors = ClientExtensionAnalyzer.validate_lcp_json_structure(lcp)
        self.assertNotIn(MESSAGE, errors)


if __name__ == "__main__":
    unittest.main()
