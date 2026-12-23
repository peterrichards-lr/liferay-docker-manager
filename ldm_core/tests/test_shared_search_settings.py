"""Shared search gets a clause limit Liferay can live with (LDM-#2734).

`liferay-search-global` was created with `processors=1` and
`indices.query.bool.max_clause_count=10000`. Elasticsearch 8 applies neither:
it derives the clause limit from heap / 16 KB / search threads, and sized the
search pool from the host's CPUs, so a 20-CPU host got 1057 clauses and every
search by a user who is not an administrator failed with
`too_many_nested_clauses`.

The container is only created when it does not exist, so the fix must also
recreate one built with the old settings -- keeping its data, and never while
an LDM project is running.

No real Docker: DockerService and the manager's run_command are faked, and the
search data lives in a temporary home.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.handlers.infra import InfraService

OLD_ENV = [
    "discovery.type=single-node",
    "ES_JAVA_OPTS=-Xms512m -Xmx512m",
    "processors=1",
    "indices.query.bool.max_clause_count=10000",
    "PATH=/usr/share/elasticsearch/bin:/usr/bin",
]
NEW_ENV = [
    "discovery.type=single-node",
    "ES_JAVA_OPTS=-Xms512m -Xmx512m",
    "thread_pool.search.size=4",
    "PATH=/usr/share/elasticsearch/bin:/usr/bin",
]


class _Docker:
    """`liferay-search-global` as Docker sees it: present and running until
    `rm` removes it, then created again by `docker run`."""

    def __init__(self, env, exists=True):
        self.env = env
        self.present = exists
        self.removed = False

    def exists(self, *_a, **_k):
        return self.present

    def is_running(self, *_a, **_k):
        return self.present

    def inspect(self, *_a, **_k):
        return json.dumps(self.env) if self.env is not None else ""

    def rm(self, *_a, **_k):
        self.present = False
        self.removed = True
        return ""


class SearchSettingsHarness(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ldm-2734-"))
        self.addCleanup(shutil.rmtree, self.home)
        self.data = self.home / ".ldm" / "infra" / "search" / "data"
        self.data.mkdir(parents=True)
        (self.data / "sentinel").write_text("index data")

        self.manager = MagicMock()
        self.manager.target = None
        self.manager.meta = {"use_shared_search": "true"}
        self.manager.args = MagicMock(force=False)
        self.manager.defaults.get.side_effect = lambda _k, default=None: default
        self.manager.get_container_status.return_value = "running"
        self.manager.run_command.return_value = '{"cluster_name": "liferay-cluster"}'
        self.infra = InfraService(self.manager)

    def setup_search(self, docker, live=None, scan_error=False):
        scan = patch.object(
            InfraService,
            "scan_running_projects",
            side_effect=RuntimeError("no answer") if scan_error else None,
            return_value=live or [],
        )
        with (
            patch("ldm_core.docker_service.DockerService.exists", docker.exists),
            patch(
                "ldm_core.docker_service.DockerService.is_running", docker.is_running
            ),
            patch("ldm_core.docker_service.DockerService.inspect", docker.inspect),
            patch("ldm_core.docker_service.DockerService.rm", docker.rm),
            patch("ldm_core.docker_service.DockerService.start"),
            patch("ldm_core.handlers.infra.get_actual_home", return_value=self.home),
            patch("time.sleep"),
            scan,
            patch("ldm_core.ui.UI.warning") as self.warning,
            patch("ldm_core.ui.UI.info"),
            patch("ldm_core.ui.UI.detail"),
        ):
            self.infra.setup_global_search()

    def run_cmd(self):
        for call in self.manager.run_command.call_args_list:
            cmd = call.args[0]
            if "run" in cmd and "liferay-search-global" in cmd and "-d" in cmd:
                return cmd
        return None


class NewContainersGetAClauseLimitLiferayCanUse(SearchSettingsHarness):
    def test_created_with_four_search_threads_and_no_ignored_settings(self):
        self.setup_search(_Docker(env=None, exists=False))

        cmd = self.run_cmd()
        self.assertIsNotNone(cmd)
        assert cmd is not None
        self.assertIn("thread_pool.search.size=4", cmd)
        self.assertNotIn("processors=1", cmd)
        self.assertFalse(
            any("max_clause_count" in str(a) for a in cmd),
            "Elasticsearch 8 ignores max_clause_count; passing it only logs a deprecation",
        )


class OldContainersAreRecreated(SearchSettingsHarness):
    def test_recreated_with_new_settings_when_nothing_runs(self):
        docker = _Docker(OLD_ENV)

        self.setup_search(docker)

        self.assertTrue(docker.removed, "the old container was kept")
        cmd = self.run_cmd()
        self.assertIsNotNone(cmd, "it was removed and not created again")
        assert cmd is not None
        self.assertIn("thread_pool.search.size=4", cmd)

    def test_the_search_data_survives_the_recreate(self):
        self.setup_search(_Docker(OLD_ENV))

        self.assertEqual((self.data / "sentinel").read_text(), "index data")
        self.assertTrue(
            any(str(self.data) in str(a) for a in self.run_cmd() or []),
            "the new container does not mount the existing data",
        )

    def test_left_alone_while_a_project_runs(self):
        docker = _Docker(OLD_ENV)

        self.setup_search(docker, live=[("proj", "local")])

        self.assertFalse(docker.removed)
        self.assertIsNone(self.run_cmd())
        warned = " ".join(str(c.args[0]) for c in self.warning.call_args_list)
        self.assertIn("proj", warned)
        self.assertIn("thread_pool.search.size", warned)

    def test_left_alone_when_running_projects_cannot_be_checked(self):
        docker = _Docker(OLD_ENV)

        self.setup_search(docker, scan_error=True)

        self.assertFalse(docker.removed)
        self.assertTrue(self.warning.called)

    def test_a_current_container_is_not_recreated(self):
        docker = _Docker(NEW_ENV)

        self.setup_search(docker)

        self.assertFalse(docker.removed)
        self.assertIsNone(self.run_cmd())

    def test_an_unreadable_container_is_not_recreated(self):
        docker = _Docker(env=None)

        self.setup_search(docker)

        self.assertFalse(docker.removed)


class StaleSettings(unittest.TestCase):
    def test_names_what_differs(self):
        self.assertEqual(
            InfraService.stale_search_settings(OLD_ENV),
            [
                "thread_pool.search.size=4",
                "processors",
                "indices.query.bool.max_clause_count",
            ],
        )
        self.assertEqual(InfraService.stale_search_settings(NEW_ENV), [])


if __name__ == "__main__":
    unittest.main()
