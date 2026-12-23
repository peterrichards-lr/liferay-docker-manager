"""Tomcat takes the scheme from Traefik's X-Forwarded-Proto on SSL (LDM-#2753).

Traefik terminates TLS and forwards plain http to 8080. Without a
`RemoteIpValve`, a redirect Liferay builds from the raw request URL (the
friendly URL servlet's, for an object entry opened by id) went to `http://`,
which LDM's proxy does not serve.

LDM writes the valve into `files/tomcat/conf/Catalina/localhost/
context.xml.default`, which the image copies over /opt/liferay and Tomcat
loads for every context on top of the image's own ROOT.xml. Driven through the
real `_build_liferay_service` against a real temporary project tree.
"""

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.composer import ComposerService
from ldm_core.handlers.config import ConfigService
from ldm_core.tests.test_composer import MockComposerManager
from ldm_core.tests.test_workspace import MockWorkspaceManager

VALVE = "org.apache.catalina.valves.RemoteIpValve"
# Spelled out rather than imported, so the tests load against code without it.
HOST_CONTEXT_DEFAULT = Path(
    "tomcat", "conf", "Catalina", "localhost", "context.xml.default"
)


class TheRemoteIpValve(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        root = Path(self._td.name) / "proj"
        root.mkdir()
        self.paths = BaseHandler.setup_paths(MockWorkspaceManager(), root)
        self.paths["files"].mkdir(parents=True, exist_ok=True)
        manager = MockComposerManager()
        from ldm_core.defaults import DefaultsManager

        manager.defaults = DefaultsManager()  # type: ignore[assignment]
        manager.args.share = False
        manager.config = ConfigService(manager)  # type: ignore[assignment]
        self.composer = ComposerService(manager)
        self.target = self.paths["files"] / HOST_CONTEXT_DEFAULT

    def tearDown(self):
        self._td.cleanup()

    def _compose(self, ssl):
        self.composer._build_liferay_service(
            self.paths,
            {"tag": "2026.q4.3", "container_name": "proj"},
            "proj.demo",
            "proj",
            ssl,
            [],
            self.paths,
        )

    def test_ssl_writes_a_valve_that_reads_x_forwarded_proto(self):
        self._compose(True)
        root = ET.fromstring(self.target.read_text(encoding="utf-8"))
        self.assertEqual(root.tag, "Context")
        valves = [v for v in root.findall("Valve") if v.get("className") == VALVE]
        self.assertEqual(len(valves), 1)
        self.assertEqual(valves[0].get("protocolHeader"), "X-Forwarded-Proto")
        # Only private addresses are trusted: the valve's own default. A
        # catch-all would let any caller claim https.
        self.assertIsNone(valves[0].get("internalProxies"))
        self.assertIsNone(valves[0].get("trustedProxies"))

    def test_the_image_root_xml_is_not_replaced(self):
        self._compose(True)
        self.assertFalse(
            (self.target.parent / "ROOT.xml").exists(),
            "a ROOT.xml in files/ would replace the image's own",
        )

    def test_ssl_off_removes_what_ldm_wrote_and_its_empty_directories(self):
        self._compose(True)
        self.assertTrue(self.target.exists())
        self._compose(False)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.paths["files"] / "tomcat").exists())
        self.assertTrue(self.paths["files"].is_dir())

    def test_ssl_off_keeps_a_directory_holding_other_files(self):
        self._compose(True)
        sibling = self.target.parent / "ROOT.xml"
        sibling.write_text("<Context/>", encoding="utf-8")
        self._compose(False)
        self.assertFalse(self.target.exists())
        self.assertEqual(sibling.read_text(encoding="utf-8"), "<Context/>")

    def test_a_users_own_file_is_never_overwritten(self):
        self.target.parent.mkdir(parents=True)
        mine = "<Context>\n\t<Environment name='x' value='y' type='java.lang.String'/>\n</Context>\n"
        self.target.write_text(mine, encoding="utf-8")
        self._compose(True)
        self.assertEqual(self.target.read_text(encoding="utf-8"), mine)

    def test_a_users_own_file_is_never_removed(self):
        self.target.parent.mkdir(parents=True)
        mine = "<Context/>\n"
        self.target.write_text(mine, encoding="utf-8")
        self._compose(False)
        self.assertEqual(self.target.read_text(encoding="utf-8"), mine)

    def test_an_outdated_ldm_copy_is_refreshed(self):
        self.target.parent.mkdir(parents=True)
        # An earlier LDM's copy: marked as LDM's, valve missing its header.
        stale = (
            "<!-- Managed by LDM (LDM-#2753): an earlier version -->\n"
            f'<Context>\n\t<Valve className="{VALVE}" />\n</Context>\n'
        )
        self.target.write_text(stale, encoding="utf-8")
        self._compose(True)
        root = ET.fromstring(self.target.read_text(encoding="utf-8"))
        self.assertEqual(
            [v.get("protocolHeader") for v in root.findall("Valve")],
            ["X-Forwarded-Proto"],
        )

    def test_http_projects_get_no_valve(self):
        self._compose(False)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
