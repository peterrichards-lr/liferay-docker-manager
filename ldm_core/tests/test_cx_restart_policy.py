"""LDM-#2594: a client extension service is restarted after a crash, a bounded
number of times, and nothing else in the project is.

LDM wrote no `restart:` policy for any service, so Docker's default `no`
applied and an extension that crashed once at start-up stayed down. Seen in the
v2.27.0 short check: an OOM kill five seconds after "listening", and the service
was gone for the rest of the session.

These drive the REAL workspace scan and the REAL composer, from built zips on
disk to the YAML `write_docker_compose` would write, so the rule that decides
"is this a service" (`cx_is_service`) is the one exercised -- not a hand-built
extension dict that says `is_service: True`.
"""

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import yaml

from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.composer import CX_SERVICE_RESTART_POLICY, ComposerService
from ldm_core.handlers.workspace import WorkspaceService
from ldm_core.tests.test_composer import MockComposerManager
from ldm_core.tests.test_workspace import MockWorkspaceManager

SERVICE_ID = "ecopulse-object-action"
JOB_ID = "ecopulse-batch-job"


def _write_zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)


def _service_zip(path):
    """A microservice: a real runtime, a declared port, not a Job."""
    _write_zip(
        path,
        {
            "LCP.json": json.dumps(
                {
                    "id": SERVICE_ID,
                    "kind": "Deployment",
                    "memory": 256,
                    "ports": [{"port": 3002, "external": True}],
                }
            ),
            "client-extension.yaml": f"{SERVICE_ID}:\n  type: objectAction\n",
            "Dockerfile": 'FROM node:20\nCMD ["node", "index.js"]\n',
        },
    )


def _job_zip(path):
    """A `kind: Job` extension, shaped like ldm-cx-samples' batch extensions:
    it has a Dockerfile and an LCP.json too, so only `kind` separates it."""
    _write_zip(
        path,
        {
            "LCP.json": json.dumps({"id": JOB_ID, "kind": "Job", "memory": 256}),
            "client-extension.yaml": f"{JOB_ID}:\n  type: batch\n",
            "Dockerfile": 'FROM liferay/batch\nCMD ["/run.sh"]\n',
        },
    )


class TestRestartPolicyInTheRenderedCompose(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        root = Path(self._td.name) / "proj"
        root.mkdir()

        ws_manager = MockWorkspaceManager()
        self.paths = BaseHandler.setup_paths(ws_manager, root)
        self.paths["ce_dir"].mkdir(parents=True, exist_ok=True)
        _service_zip(self.paths["ce_dir"] / f"{SERVICE_ID}.zip")
        _job_zip(self.paths["ce_dir"] / f"{JOB_ID}.zip")

        port_patch = patch.object(
            ws_manager, "check_port", side_effect=lambda _ip, _p: True
        )
        port_patch.start()
        self.addCleanup(port_patch.stop)

        manager = MockComposerManager()
        from ldm_core.defaults import DefaultsManager

        manager.defaults = DefaultsManager()  # type: ignore[assignment]
        # The real scan, so `cx_is_service` decides what becomes a container.
        manager.workspace = WorkspaceService(ws_manager)  # type: ignore[assignment]
        self.composer = ComposerService(manager)
        self.services = self._render()

    def _render(self):
        from ldm_core.config import TargetNode

        meta = {
            "container_name": "proj",
            "tag": "2026.q1.0-lts",
            "host_name": "localhost",
            # A project-local database, so the db service is in the compose.
            "db_type": "postgresql",
        }
        with (
            patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}),
            patch(
                "ldm_core.config.get_active_target",
                return_value=TargetNode(
                    name="local", host="localhost", is_default=True
                ),
            ),
            patch("ldm_core.utils.safe_write_text") as write,
        ):
            self.composer.write_docker_compose(self.paths, meta)
        return yaml.safe_load(write.call_args.args[1])["services"]

    def _service_for(self, ext_id):
        return next(
            (spec for name, spec in self.services.items() if name.endswith(ext_id)),
            None,
        )

    def test_a_service_extension_restarts_on_failure_a_bounded_number_of_times(self):
        svc = self._service_for(SERVICE_ID)
        self.assertIsNotNone(svc, f"no compose service for {SERVICE_ID}")
        self.assertEqual(svc.get("restart"), "on-failure:3")
        self.assertEqual(svc.get("restart"), CX_SERVICE_RESTART_POLICY)

    def test_a_job_extension_gets_no_restart_policy(self):
        """A Job is meant to exit. It runs no compose service at all, and so
        nothing in the compose restarts it."""
        job = self._service_for(JOB_ID)
        self.assertTrue(job is None or "restart" not in job, job)

    def test_liferay_and_the_database_get_no_restart_policy(self):
        """LDM manages Liferay's restarts; infrastructure is not an extension."""
        self.assertIn("liferay", self.services)
        self.assertIn("proj-db", self.services, list(self.services))
        for name in ("liferay", "proj-db"):
            self.assertNotIn("restart", self.services[name], name)

    def test_only_the_service_extension_carries_a_restart_policy(self):
        with_restart = sorted(n for n, s in self.services.items() if "restart" in s)
        self.assertEqual(
            with_restart, [ComposerService.extension_service_id("proj", SERVICE_ID)]
        )

    def test_search_is_not_a_project_service(self):
        """Search is global infrastructure (`liferay-search`), started outside
        this compose file; nothing here may give it a policy either."""
        self.assertNotIn("search", self.services)


if __name__ == "__main__":
    unittest.main()
