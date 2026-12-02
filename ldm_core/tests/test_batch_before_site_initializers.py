"""Held-back site initializers wait for batch imports (LDM-#2578).

ldm-cx-samples #40: in 2 of 7 boots EcoPulse's Energy Sector display page
rendered its fragment defaults, because the held-back site initializer was
deployed while `ecopulse-batch` was still importing the object definitions
its display pages map to.

The log lines below are verbatim from a failing run (DXP 2026.q1.14-lts), and
the batch zip has the layout of the real `ecopulse-batch.zip`.
"""

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.workspace.site_initializers import (
    deferred_dir,
    deploy_pending,
    expected_batch_tasks,
    wait_for_batch_imports,
)

STARTED = (
    "2026-11-30 08:54:{s} INFO  [SystemExecutorServiceUtil-3]"
    "[BatchEngineImportTaskExecutorImpl:106] Started batch engine import task {n}\n"
)
FINISHED = (
    "2026-11-30 08:54:{s} INFO  [SystemExecutorServiceUtil-3]"
    "[BatchEngineImportTaskExecutorImpl:195] Finished batch engine import task {n} "
    "in 4061ms\n"
)
BOOT = "2026-11-30 08:54:30.000 INFO  [main][StartupHelperUtil:76] Server startup\n"


def started(n):
    return STARTED.format(s="42.941", n=n)


def finished(n):
    return FINISHED.format(s="47.004", n=n)


def _batch_zip(path, files=3):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ecopulse-batch.client-extension-config.json", "{}")
        z.writestr("LCP.json", '{"id": "ecopulsebatch"}')
        z.writestr("WEB-INF/liferay-plugin-package.properties", "name=x\n")
        z.writestr("Dockerfile", "FROM scratch\n")
        names = [
            "01-object-definition",
            "02-workflow-definition",
            "03-sxp-blueprint",
            "04-extra",
        ]
        for name in names[:files]:
            z.writestr(f"batch/{name}.batch-engine-data.json", "{}")


def _plain_zip(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("WEB-INF/liferay-plugin-package.properties", "name=x\n")
        z.writestr("static/main.js", "")


class _Project(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.cx = self.root / "osgi" / "client-extensions"
        self.cx.mkdir(parents=True)
        self.manager = MagicMock()
        self.meta = {"container_name": "proj"}

    STARTED_AT = "2026-11-30T08:54:20.123456789Z"

    def logs(self, *answers, started_at=STARTED_AT):
        """Each log read returns the next answer; the last one repeats."""
        reads = []
        queue = list(answers)

        def run(argv, **_kw):
            if "inspect" in argv:
                return started_at
            reads.append(list(argv))
            return queue.pop(0) if len(queue) > 1 else queue[0]

        self.manager.run_command.side_effect = run
        return reads


class TheExpectedTaskCount(_Project):
    def test_one_task_per_batch_data_file(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        _plain_zip(self.cx / "ecopulse-theme.zip")
        self.assertEqual(3, expected_batch_tasks(self.cx))

    def test_no_batch_extension_expects_nothing(self):
        _plain_zip(self.cx / "ecopulse-theme.zip")
        self.assertEqual(0, expected_batch_tasks(self.cx))


class TheWait(_Project):
    def wait(self, **kw):
        with patch("time.sleep"):
            return wait_for_batch_imports(
                self.manager, self.root, self.cx, self.meta, **kw
            )

    def test_it_waits_until_every_task_has_finished(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        reads = self.logs(
            BOOT + started(201),
            BOOT + started(201) + finished(201) + started(202),
            BOOT + finished(201) + finished(202) + finished(203),
        )
        self.assertTrue(self.wait())
        self.assertEqual(3, len(reads), "returned before the third task finished")
        self.assertEqual(
            ["docker", "logs", "--since", self.STARTED_AT, "proj"], reads[0]
        )

    def test_only_this_boots_log_is_read(self):
        """A restarted container's log holds earlier runs' finished tasks."""
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        reads = self.logs(finished(201))
        self.wait()
        self.assertTrue(reads)
        for argv in reads:
            self.assertEqual(self.STARTED_AT, argv[argv.index("--since") + 1])

    def test_without_a_start_time_the_whole_log_is_read(self):
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        reads = self.logs(finished(201), started_at="Error: No such object")
        self.assertTrue(self.wait())
        self.assertEqual(["docker", "logs", "proj"], reads[0])

    def test_started_lines_alone_do_not_count(self):
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        reads = self.logs(started(201), started(201) + finished(201))
        self.assertTrue(self.wait())
        self.assertEqual(2, len(reads))

    def test_the_thread_name_does_not_matter(self):
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        self.logs(
            "2026-11-30 09:10:01.000 INFO  [Refresh Thread: Equinox Container: "
            "19e9eb3a-0000][BatchEngineImportTaskExecutorImpl:195] Finished batch "
            "engine import task 204 in 12ms\n"
        )
        self.assertTrue(self.wait())

    def test_a_task_that_never_finishes_times_out(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        self.logs(started(201))
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            self.assertFalse(self.wait(timeout=0, poll=0))
        warned = " ".join(str(c.args[0]) for c in ui.warning.call_args_list)
        self.assertIn("0 of 3", warned)

    def test_a_failed_task_is_reported(self):
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        self.logs(
            "2026-11-30 08:54:44.000 ERROR [SystemExecutorServiceUtil-3]"
            "[BatchEngineImportTaskExecutorImpl:180] Unable to update batch engine "
            "import task {batchEngineImportTaskId=201}\n" + finished(201)
        )
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            self.assertTrue(self.wait())
        ui.warning.assert_called_once()

    def test_no_batch_extension_reads_no_log(self):
        _plain_zip(self.cx / "ecopulse-theme.zip")
        reads = self.logs("")
        self.assertTrue(self.wait())
        self.assertEqual([], reads)


class TheDeploymentWaits(_Project):
    def test_the_initializer_reaches_osgi_only_after_the_batch(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        staged = deferred_dir(self.root)
        staged.mkdir(parents=True)
        _plain_zip(staged / "ecopulse-site-initializer.zip")
        landed = self.cx / "ecopulse-site-initializer.zip"
        seen_early = []
        answers = [
            started(201),
            finished(201) + finished(202) + started(203),
            finished(201) + finished(202) + finished(203),
        ]

        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            seen_early.append(landed.exists())
            return answers.pop(0) if len(answers) > 1 else answers[0]

        self.manager.run_command.side_effect = run
        with patch("time.sleep"):
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )
        self.assertEqual(["ecopulse-site-initializer.zip"], deployed)
        self.assertTrue(landed.is_file())
        self.assertEqual(
            [False, False, False],
            seen_early,
            "the initializer was deployed while the batch was importing",
        )


if __name__ == "__main__":
    unittest.main()
