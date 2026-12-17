"""`--dry-run` must never delete the shared search data (LDM-#2736).

Under --dry-run every docker result is faked, so the readiness probe never
sees Elasticsearch answer. That sent a dry run into the auto-repair, whose
`shutil.rmtree` is plain Python and deleted ~/.ldm/infra/search/data for real,
under a running Elasticsearch, destroying every shared-search project's index.

Driven through the real DryRunCommandRunner against a temporary LDM_HOME, with
every real subprocess forbidden: nothing here touches Docker or ~/.ldm.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core import utils
from ldm_core.handlers.infra import InfraService


def _no_real_subprocess(*args, **_kwargs):
    raise AssertionError(f"a real subprocess was started: {args[0] if args else ''}")


class DryRunSparesTheSearchData(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ldm-2736-"))
        self.addCleanup(__import__("shutil").rmtree, self.home)
        self.data = self.home / ".ldm" / "infra" / "search" / "data"
        (self.data / "indices").mkdir(parents=True)
        (self.data / "node.lock").write_text("")
        (self.data / "indices" / "sentinel").write_text("index data")

    def _service(self):
        manager = MagicMock()
        manager.target = None
        manager.meta = {"use_shared_search": "true"}
        manager.args = MagicMock(force=False, non_interactive=True)
        manager.non_interactive = True
        manager.run_command.side_effect = lambda cmd, **_k: (
            utils.DryRunCommandRunner().run(cmd)
        )
        manager.get_container_status.return_value = "running"
        service = InfraService.__new__(InfraService)
        service.manager = manager
        return service, manager

    def test_a_dry_run_deletes_nothing_and_starts_nothing(self):
        service, manager = self._service()
        with (
            patch.dict(
                os.environ,
                {
                    "LDM_HOME": str(self.home),
                    "LDM_DRY_RUN": "true",
                    "LDM_SEARCH_READY_TIMEOUT": "0",
                },
            ),
            patch.object(subprocess, "run", side_effect=_no_real_subprocess),
            patch.object(subprocess, "Popen", side_effect=_no_real_subprocess),
            patch.object(InfraService, "scan_running_projects", return_value=[]),
        ):
            service.setup_global_search()

        self.assertTrue((self.data / "indices" / "sentinel").exists())
        self.assertTrue((self.data / "node.lock").exists())
        issued = [
            " ".join(map(str, c.args[0])) for c in manager.run_command.call_args_list
        ]
        self.assertFalse(
            any(" rm -f liferay-search-global" in cmd for cmd in issued),
            "a dry run reached the search repair",
        )


if __name__ == "__main__":
    unittest.main()
