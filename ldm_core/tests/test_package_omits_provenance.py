"""`ldm package` carries none of the provenance fields (LDM-#2778, LDM-#2779).

Who created and last started a project, on which machine and in which agent
session, are personal; when it was created and last started are not true of
the project an import makes, which gets its own. None of it may travel in a
`.ldmp`.

Runs on real tar files, as `test_package_omits_publisher_material.py` does:
the real snapshot code writes the payload and the manifest from a project
whose meta carries every one of these fields, the real `cmd_package` packs
them, and the assertions read every byte of the package that comes out.
"""

import gzip
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core import provenance as pv
from ldm_core.tests.test_snapshot import MockSnapshotManager
from ldm_core.utils import calculate_sha256

# Every field, each with a value that cannot appear in a package by accident.
PROVENANCE = {
    pv.CREATED_AT: "2026-12-23T09:15:00+00:00",
    pv.CREATED_BY: "example-user",
    pv.CREATED_ON: "example-host.canary",
    pv.CREATED_VIA: "canary-via",
    pv.CREATED_FROM: "package:canary-origin@v0",
    pv.CREATED_BY_AGENT: "canary-agent",
    pv.CREATED_AGENT_SESSION: "canary-session-0000",
    pv.CREATED_INTERACTIVE: "true",
    pv.LAST_STARTED_AT: "2026-12-23T10:30:00+00:00",
    pv.LAST_STARTED_BY: "example-user",
    pv.LAST_STARTED_BY_AGENT: "canary-agent",
    pv.LAST_STARTED_AGENT_SESSION: "canary-session-1111",
    pv.LAST_STARTED_INTERACTIVE: "false",
}
# Values that are distinctive enough to search for as text.
DISTINCTIVE = [v for v in PROVENANCE.values() if v not in ("true", "false")]


def _every_byte(raw: bytes) -> str:
    """Every member name and file body in a .tar.gz, recursing into nested
    .tar.gz members, as one string."""
    chunks = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for member in tar.getmembers():
            chunks.append(member.name)
            if not member.isfile():
                continue
            extracted = tar.extractfile(member)
            data = extracted.read() if extracted else b""
            if member.name.endswith(".tar.gz"):
                chunks.append(_every_byte(data))
            else:
                try:
                    data = gzip.decompress(data)
                except OSError:
                    pass
                chunks.append(data.decode("utf-8", "replace"))
    return "\n".join(chunks)


class ThePackageCarriesNoProvenance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "demo"
        (self.root / "files").mkdir(parents=True)
        (self.root / "files" / "portal-ext.properties").write_text("a=b\n")
        self.project_meta = {
            "project_name": "demo",
            "container_name": "demo",
            "tag": "2026.q1.7-lts",
            "db_type": "postgresql",
            **PROVENANCE,
        }
        # The project's own meta file sits in the root, as on a real project.
        (self.root / "meta").write_text(json.dumps(self.project_meta))
        self.snap = self.root / "snapshots" / "20261223_100000"
        self.snap.mkdir(parents=True)
        self.out = self.tmp / "out"
        self.manager = MockSnapshotManager()

    def _snapshot(self):
        """The payload and manifest, written by the real snapshot code."""
        archive = self.manager.snapshot.archive
        paths = {
            "root": self.root,
            "backups": self.root / "snapshots",
            "data": self.root / "data",
            "cx": self.root / "client-extensions",
            "ce_dir": self.root / "client-extensions",
        }
        with (
            patch.object(MockSnapshotManager, "verify_runtime_environment"),
            patch("ldm_core.snapshot.osgi_state.record_for_project"),
            patch("ldm_core.utils.reclaim_volume_permissions"),
            patch(
                "ldm_core.snapshot.archive.get_actual_home",
                return_value=self.tmp / "home",
            ),
        ):
            payload = archive._create_archive(paths, self.snap, None)
            archive._generate_snapshot_metadata(
                "Release",
                "20261223_100000",
                dict(self.project_meta),
                self.root,
                paths,
                self.snap,
                None,
                None,
                stateless=True,
            )
        (self.snap / "files.tar.gz.sha256").write_text(calculate_sha256(payload))

    def _package(self):
        with (
            patch(
                "ldm_core.handlers.base.BaseHandler.detect_project_path",
                return_value=self.root,
            ),
            patch(
                "ldm_core.handlers.base.BaseHandler.setup_paths",
                return_value={"root": self.root, "backups": self.root / "snapshots"},
            ),
            patch(
                "ldm_core.snapshot.utils.UtilsSnapshotService._list_backups",
                return_value=[{"path": self.snap}],
            ),
            patch("ldm_core.ui.UI.info"),
            patch("ldm_core.ui.UI.success"),
        ):
            self.manager.snapshot.cmd_package(
                project_id="demo",
                output_dir=str(self.out),
                repo="example-org/demo",
                use_latest=True,
            )
        return self.out / "demo.ldmp"

    def test_no_field_and_no_value_is_anywhere_in_the_package(self):
        self._snapshot()
        content = _every_byte(self._package().read_bytes())
        # The harness must be able to see the manifest, or a pass means nothing.
        self.assertIn("2026.q1.7-lts", content)
        self.assertIn("portal-ext.properties", content)
        for key in PROVENANCE:
            self.assertNotIn(f'"{key}"', content, f"{key} was packaged")
        for value in DISTINCTIVE:
            self.assertNotIn(value, content, f"{value!r} was packaged")


if __name__ == "__main__":
    unittest.main()
