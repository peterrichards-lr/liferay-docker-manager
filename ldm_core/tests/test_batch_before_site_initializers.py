"""Held-back site initializers wait for batch imports (LDM-#2578).

ldm-cx-samples #40: in 2 of 7 boots EcoPulse's Energy Sector display page
rendered its fragment defaults, because the held-back site initializer was
deployed while `ecopulse-batch` was still importing the object definitions
its display pages map to.

The first fix counted `Finished` lines, and the pre.8 checks showed that
Liferay runs import tasks of its own at startup -- five, before
`ecopulsebatch` had even started -- so the count was met by the wrong tasks.
`PRE8_LOG` below is that boot, verbatim apart from elided neighbours; the batch
zip has the layout and properties of the real `ecopulse-batch.zip`.
"""

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.workspace.site_initializers import (
    batch_bundles,
    batch_imports_done,
    deferred_dir,
    deploy_pending,
    expected_batch_tasks,
    wait_for_batch_imports,
)

_EXEC = "INFO  [{thread}][BatchEngineImportTaskExecutorImpl:{line}] "


def started(n, thread="SystemExecutorServiceUtil-4"):
    return (
        f"2026-12-02 09:59:13.291 {_EXEC.format(thread=thread, line=106)}"
        f"Started batch engine import task {n}\n"
    )


def finished(n, thread="SystemExecutorServiceUtil-4"):
    return (
        f"2026-12-02 09:59:16.903 {_EXEC.format(thread=thread, line=195)}"
        f"Finished batch engine import task {n} in 3603ms\n"
    )


def bundle_started(name="ecopulsebatch"):
    return (
        "2026-12-02 09:59:20.958 INFO  [fileinstall-directory-watcher]"
        f"[BundleStartStopLogger:66] STARTED {name}_7.4.13 [1515]\n"
    )


FW = "fileinstall-directory-watcher"

# e2e-boot, v2.27.0-pre.8: Liferay's own tasks 1101-1105, then ecopulsebatch.
LIFERAYS_OWN = (
    started(1101)
    + finished(1101)
    + started(1102)
    + started(1103)
    + finished(1102)
    + finished(1103)
    + started(1104)
    + started(1105)
)
PRE8_LOG = (
    LIFERAYS_OWN
    + bundle_started()
    + started(1106, FW)
    + finished(1106, FW)
    + started(1107, FW)
    + finished(1107, FW)
    + started(1108, FW)
    + finished(1108, FW)
    + finished(1104)
    + finished(1105)
)
ECOPULSE = [("ecopulsebatch", 3)]

# e2e-boot2, v2.27.0-pre.9: the batch imported DURING activation, finishing
# 1 ms before `BundleStartStopLogger` logged STARTED. The pre.9 anchor looked
# for tasks after the line, found none, and waited the full 300s.
PRE9_BEFORE_THE_LINE = (
    started(301)
    + started(306, FW)
    + finished(301)
    + finished(306, FW)
    + started(307, FW)
    + finished(307, FW)
    + started(308, FW)
    + finished(308, FW)
    + bundle_started()
)


def initialized(site, group=34906, ms=5339):
    """Verbatim shape from e2e-boot2's log, v2.27.0-pre.10."""
    return (
        "2026-12-02 15:20:48.647 INFO  [fileinstall-directory-watcher]"
        f"[BundleSiteInitializer:554] Initialized {site} for group {group} in "
        f"{ms} ms\n"
    )


def _batch_zip(path, files=3, symbolic_name="ecopulsebatch"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ecopulse-batch.client-extension-config.json", "{}")
        z.writestr("LCP.json", '{"id": "ecopulsebatch"}')
        z.writestr(
            "WEB-INF/liferay-plugin-package.properties",
            "#Wed Nov 25 13:59:23 UTC 2026\n"
            f"Bundle-SymbolicName={symbolic_name}\n"
            "Liferay-Client-Extension-Batch=batch/\n"
            "module-group-id=liferay\nname=ecopulse-batch\n",
        )
        z.writestr("Dockerfile", "FROM scratch\n")
        names = ["01-object-definition", "02-workflow-definition", "03-sxp-blueprint"]
        for name in names[:files]:
            z.writestr(f"batch/{name}.batch-engine-data.json", "{}")


def _plain_zip(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "WEB-INF/liferay-plugin-package.properties",
            "Bundle-SymbolicName=ecopulsetheme\n"
            "Liferay-Client-Extension-Frontend=static/\n",
        )
        z.writestr("static/main.js", "")
        # A data-file-shaped name outside a declared batch folder is not one.
        z.writestr("batch/stray.batch-engine-data.json", "{}")


class TheBatchBundles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cx = Path(self._tmp.name)

    def test_read_from_the_header_and_symbolic_name(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        _plain_zip(self.cx / "ecopulse-theme.zip")
        self.assertEqual(ECOPULSE, batch_bundles(self.cx))
        self.assertEqual(3, expected_batch_tasks(self.cx))

    def test_no_batch_extension_expects_nothing(self):
        _plain_zip(self.cx / "ecopulse-theme.zip")
        self.assertEqual(0, expected_batch_tasks(self.cx))


class TheLogCheck(unittest.TestCase):
    """`batch_imports_done` against the pre.8 boot, cut at each moment."""

    def test_liferays_own_tasks_do_not_count(self):
        """The pre.8 miss: three Finished lines before ecopulsebatch started."""
        self.assertFalse(batch_imports_done(LIFERAYS_OWN, ECOPULSE)[0])

    def test_liferays_own_tasks_all_finished_are_still_not_the_batch(self):
        """Five finished tasks of Liferay's, none of them ecopulsebatch's."""
        log = LIFERAYS_OWN + finished(1104) + finished(1105)
        self.assertFalse(batch_imports_done(log, ECOPULSE)[0])

    def test_not_done_while_the_batch_runs(self):
        upto_1107 = PRE8_LOG[: PRE8_LOG.index(started(1108, FW))]
        self.assertFalse(batch_imports_done(upto_1107, ECOPULSE)[0])

    def test_done_when_its_tasks_have_finished(self):
        self.assertTrue(batch_imports_done(PRE8_LOG, ECOPULSE)[0])

    def test_a_task_started_after_the_bundle_is_waited_for(self):
        """Liferay's or another's: whatever started since must have finished."""
        log = PRE8_LOG + started(1109)
        self.assertFalse(batch_imports_done(log, ECOPULSE)[0])
        self.assertTrue(batch_imports_done(log + finished(1109), ECOPULSE)[0])

    def test_a_batch_that_finished_before_its_started_line_is_quiet(self):
        """The pre.9 miss: tasks on either side of the line both count."""
        self.assertTrue(batch_imports_done(PRE9_BEFORE_THE_LINE, ECOPULSE)[0])

    def test_a_task_still_running_at_the_line_is_waited_for(self):
        log = started(306, FW) + bundle_started()
        self.assertFalse(batch_imports_done(log, ECOPULSE)[0])
        self.assertTrue(batch_imports_done(log + finished(306, FW), ECOPULSE)[0])

    def test_the_signature_moves_when_a_task_starts_or_finishes(self):
        a = batch_imports_done(PRE8_LOG, ECOPULSE)[3]
        b = batch_imports_done(PRE8_LOG + started(1109), ECOPULSE)[3]
        c = batch_imports_done(PRE8_LOG + started(1109) + finished(1109), ECOPULSE)[3]
        self.assertEqual(3, len({a, b, c}))

    def test_every_batch_bundle_must_have_started(self):
        bundles = [*ECOPULSE, ("veridianbatch", 1)]
        self.assertFalse(batch_imports_done(PRE8_LOG, bundles)[0])
        log = PRE8_LOG + bundle_started("veridianbatch") + started(1110, FW)
        self.assertFalse(batch_imports_done(log, bundles)[0])
        self.assertTrue(batch_imports_done(log + finished(1110, FW), bundles)[0])

    def test_a_similarly_named_bundle_is_not_the_anchor(self):
        log = bundle_started("ecopulsebatchextra")
        for n in (1201, 1202, 1203):
            log += started(n, FW) + finished(n, FW)
        self.assertFalse(batch_imports_done(log, ECOPULSE)[0])


class _Project(unittest.TestCase):
    STARTED_AT = "2026-12-02T09:58:00.123456789Z"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.cx = self.root / "osgi" / "client-extensions"
        self.cx.mkdir(parents=True)
        self.manager = MagicMock()
        self.meta = {"container_name": "proj"}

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


class TheWait(_Project):
    def wait(self, **kw):
        kw.setdefault("settle", 0)
        with patch("time.sleep"):
            return wait_for_batch_imports(
                self.manager, self.root, self.cx, self.meta, **kw
            )

    def test_the_batch_before_its_line_is_not_a_timeout(self):
        """pre.9: deployed 5 minutes late. Now on the first quiet read."""
        _batch_zip(self.cx / "ecopulse-batch.zip")
        reads = self.logs(PRE9_BEFORE_THE_LINE)
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            self.assertTrue(self.wait(timeout=0))
        ui.warning.assert_not_called()
        self.assertEqual(1, len(reads))

    def test_quiet_must_hold_for_the_settle_period(self):
        """A batch whose tasks begin just after STARTED restarts the clock."""
        _batch_zip(self.cx / "ecopulse-batch.zip")
        just_started = LIFERAYS_OWN + finished(1104) + finished(1105) + bundle_started()
        batch_ran = just_started + "".join(
            started(n, FW) + finished(n, FW) for n in (1106, 1107, 1108)
        )
        reads = self.logs(just_started, batch_ran, batch_ran, batch_ran)
        clock = iter(range(0, 1000, 5))  # each read is 5s after the last
        with patch(
            "ldm_core.workspace.site_initializers.time.monotonic",
            side_effect=lambda: next(clock),
        ):
            self.assertTrue(self.wait(settle=10))
        # quiet at t=5 (restarted at t=10 when the batch's tasks appeared),
        # unchanged at t=15 (5s) and t=20 (10s): done on the fourth read.
        self.assertEqual(4, len(reads))

    def test_it_waits_through_liferays_own_tasks_to_the_batch(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        reads = self.logs(LIFERAYS_OWN, LIFERAYS_OWN + bundle_started(), PRE8_LOG)
        self.assertTrue(self.wait())
        self.assertEqual(3, len(reads), "returned before the batch had finished")
        self.assertEqual(
            ["docker", "logs", "--since", self.STARTED_AT, "proj"], reads[0]
        )

    def test_only_this_boots_log_is_read(self):
        """A restarted container's log holds earlier runs' finished tasks."""
        _batch_zip(self.cx / "ecopulse-batch.zip")
        reads = self.logs(PRE8_LOG)
        self.wait()
        self.assertTrue(reads)
        for argv in reads:
            self.assertEqual(self.STARTED_AT, argv[argv.index("--since") + 1])

    def test_without_a_start_time_the_whole_log_is_read(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        reads = self.logs(PRE8_LOG, started_at="Error: No such object")
        self.assertTrue(self.wait())
        self.assertEqual(["docker", "logs", "proj"], reads[0])

    def test_a_batch_that_never_starts_times_out(self):
        _batch_zip(self.cx / "ecopulse-batch.zip")
        self.logs(LIFERAYS_OWN + finished(1104) + finished(1105))
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            self.assertFalse(self.wait(timeout=0, poll=0))
        warned = " ".join(str(c.args[0]) for c in ui.warning.call_args_list)
        self.assertIn("did not finish", warned)
        self.assertIn("3 expected", warned)

    def test_a_failed_task_is_reported(self):
        _batch_zip(self.cx / "ecopulse-batch.zip", files=1)
        self.logs(
            bundle_started()
            + started(1106, FW)
            + "2026-12-02 09:59:21.400 ERROR [fileinstall-directory-watcher]"
            "[BatchEngineImportTaskExecutorImpl:180] Unable to update batch "
            "engine import task {batchEngineImportTaskId=1106}\n" + finished(1106, FW)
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
        answers = [LIFERAYS_OWN, LIFERAYS_OWN + bundle_started(), PRE8_LOG]

        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            if landed.exists():
                # LDM-#2587: deployed; the initializer then finishes its site.
                return PRE8_LOG + initialized("EcoPulse Smart City")
            seen_early.append(landed.exists())
            return answers.pop(0) if len(answers) > 1 else answers[0]

        self.manager.run_command.side_effect = run
        with (
            patch("time.sleep"),
            patch("ldm_core.workspace.site_initializers.BATCH_SETTLE_SECONDS", 0),
        ):
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )
        self.assertEqual(["ecopulse-site-initializer.zip"], deployed)
        self.assertTrue(landed.is_file())
        self.assertEqual(
            [False, False, False, False],
            seen_early,
            "the initializer was deployed while the batch was importing",
        )


class TheOverridesWaitForTheInitializers(_Project):
    """LDM-#2587: fragment overrides were applied, then the initializer
    imported its pages over them (pre.10: `ldm run` returned 27s before
    EcoPulse's addOrUpdateLayoutsContent)."""

    def stage(self, *names):
        staged = deferred_dir(self.root)
        staged.mkdir(parents=True)
        for name in names:
            _plain_zip(staged / f"{name}.zip")

    def test_it_returns_only_after_each_deployed_initializer_finished(self):
        self.stage("ecopulse-site-initializer", "veridian-site-initializer")
        reads: list = []
        answers = [
            bundle_started(),
            bundle_started() + initialized("Guest", 20126, 11135),
            bundle_started()
            + initialized("Guest", 20126, 11135)
            + initialized("EcoPulse Smart City"),
        ]

        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            reads.append(list(argv))
            return answers.pop(0) if len(answers) > 1 else answers[0]

        self.manager.run_command.side_effect = run
        with patch("time.sleep"):
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )
        self.assertEqual(2, len(deployed))
        # baseline, then reads until both sites are initialised
        self.assertEqual(3, len(reads))

    def test_sites_initialised_before_the_deploy_do_not_count(self):
        self.stage("ecopulse-site-initializer")
        earlier = initialized("Liferay DXP", 20119, 900)
        answers = [earlier, earlier, earlier + initialized("EcoPulse Smart City")]
        reads = []

        def run(argv, **_kw):
            if "inspect" in argv:
                return self.STARTED_AT
            reads.append(list(argv))
            return answers.pop(0) if len(answers) > 1 else answers[0]

        self.manager.run_command.side_effect = run
        with patch("time.sleep"):
            deploy_pending(self.manager, self.root, {"cx": self.cx}, self.meta)
        self.assertEqual(3, len(reads), "returned on a site that was already there")

    def test_an_initializer_that_never_finishes_times_out(self):
        from ldm_core.workspace.site_initializers import wait_for_site_initializers

        self.logs(bundle_started())
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            self.assertFalse(
                wait_for_site_initializers(
                    self.manager, self.root, self.meta, 0, 1, timeout=0, poll=0
                )
            )
        warned = " ".join(str(c.args[0]) for c in ui.warning.call_args_list)
        self.assertIn("0 of 1", warned)

    def test_an_unreadable_log_is_not_waited_on(self):
        self.stage("ecopulse-site-initializer")
        self.logs("")
        with patch("ldm_core.workspace.site_initializers.UI") as ui:
            deployed = deploy_pending(
                self.manager, self.root, {"cx": self.cx}, self.meta
            )
        self.assertEqual(["ecopulse-site-initializer.zip"], deployed)
        ui.warning.assert_not_called()

    def test_the_marker_is_the_real_line(self):
        from ldm_core.workspace.site_initializers import initialized_sites

        self.assertEqual(1, initialized_sites(initialized("EcoPulse Smart City")))
        self.assertEqual(
            0,
            initialized_sites(
                "2026-12-02 15:20:43.308 INFO  [fileinstall-directory-watcher]"
                "[BundleSiteInitializer:536] Initializing EcoPulse Smart City "
                "for group 34906\n"
            ),
        )


if __name__ == "__main__":
    unittest.main()
