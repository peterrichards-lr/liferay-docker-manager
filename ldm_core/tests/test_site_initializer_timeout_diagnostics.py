"""A site-initializer timeout says which site is missing, and why (LDM-#2659).

A samples boot on v2.27.2: EcoPulse stopped part-way through its import, with
no error logged, and its site was never created. LDM waited 300s and said only
``did not finish within 300s (1 of 2)``, so which site was missing, and where
the initializer was stuck, could be found only by reading the portal log.

The log lines are the verbatim shapes from the DXP 2026.q1.14-lts boots. The
``jcmd`` invocation is the one measured against a ``liferay/dxp:2026.q1.14-lts``
container: no ``ps`` or ``pgrep`` in the image, so the JVM is named by its main
class.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.workspace import site_initializers as si

STARTED_AT = "2026-12-02T09:58:00.123456789Z"
DUMP = (
    "55:\n2026-12-09 06:56:46\n"
    "Full thread dump OpenJDK 64-Bit Server VM (21.0.13.1+2-LTS mixed mode)\n"
    '"fileinstall-directory-watcher" #42 daemon prio=5\n'
)


def initializing(site, group=34906):
    return (
        "2026-12-02 15:20:43.308 INFO  [fileinstall-directory-watcher]"
        f"[BundleSiteInitializer:536] Initializing {site} for group {group}\n"
    )


def initialized(site, group=34906, ms=5339):
    return (
        "2026-12-02 15:20:48.647 INFO  [fileinstall-directory-watcher]"
        f"[BundleSiteInitializer:554] Initialized {site} for group {group} in "
        f"{ms} ms\n"
    )


WELCOME = initializing("Liferay DXP", 20119) + initialized("Liferay DXP", 20119, 900)


class TheUnfinishedSites(unittest.TestCase):
    def test_a_site_that_started_and_never_finished_is_named(self):
        log = (
            WELCOME
            + initializing("Pet Clinic", 35001)
            + initialized("Pet Clinic", 35001)
            + initializing("EcoPulse Smart City")
        )
        self.assertEqual(["EcoPulse Smart City"], si.unfinished_sites(log))

    def test_a_finished_site_is_not(self):
        log = (
            WELCOME
            + initializing("EcoPulse Smart City")
            + initialized("EcoPulse Smart City")
        )
        self.assertEqual([], si.unfinished_sites(log))

    def test_the_finished_count_is_unchanged(self):
        log = WELCOME + initializing("EcoPulse Smart City")
        self.assertEqual(1, si.initialized_sites(log))


class _Project(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        self.manager = MagicMock()
        self.meta = {"container_name": "proj"}
        self.execs = []

    def answer(self, log, dump=DUMP):
        def run(argv, **_kw):
            if "inspect" in argv:
                return STARTED_AT
            if "exec" in argv:
                self.execs.append((list(argv), _kw))
                return dump
            return log

        self.manager.run_command.side_effect = run

    def time_out(self, count=2, deployed=()):
        with (
            patch.object(si, "UI") as ui,
            patch("time.sleep"),
            patch.object(si, "_portal_container") as container,
        ):
            container.return_value = (["docker"], "proj")
            done = si.wait_for_site_initializers(
                self.manager,
                self.root,
                self.meta,
                1,
                count,
                timeout=0,
                poll=0,
                deployed=deployed,
            )
        self.assertFalse(done)
        return ui

    @staticmethod
    def said(ui):
        calls = ui.warning.call_args_list + ui.info.call_args_list
        return "\n".join(str(c.args[0]) for c in calls)


class TheTimeout(_Project):
    def test_it_names_the_site_that_stalled(self):
        self.answer(WELCOME + initializing("EcoPulse Smart City"))
        said = self.said(self.time_out(count=1))
        self.assertIn(
            "Started initialising but never finished: EcoPulse Smart City", said
        )

    def test_it_says_when_an_initializer_never_started(self):
        self.answer(WELCOME)
        said = self.said(
            self.time_out(count=1, deployed=["ecopulse-site-initializer.zip"])
        )
        self.assertIn(
            "1 site initializer(s) never started initialising "
            "(deployed: ecopulse-site-initializer.zip)",
            said,
        )
        self.assertNotIn("Started initialising but never finished", said)

    def test_it_saves_a_thread_dump_of_the_portal(self):
        self.answer(WELCOME + initializing("EcoPulse Smart City"))
        said = self.said(self.time_out(count=1))
        argv, kwargs = self.execs[0]
        self.assertEqual(
            [
                "docker",
                "exec",
                "proj",
                "jcmd",
                "org.apache.catalina.startup.Bootstrap",
                "Thread.print",
            ],
            argv,
        )
        self.assertEqual(si.DOCKER_READ_TIMEOUT, kwargs.get("timeout"))
        dumps = list((self.root / "logs").glob("ldm-thread-dump-*.txt"))
        self.assertEqual(1, len(dumps))
        self.assertEqual(DUMP, dumps[0].read_text(encoding="utf-8"))
        self.assertIn(f"Thread dump of the portal saved to {dumps[0]}", said)

    def test_output_that_is_not_a_dump_is_not_saved(self):
        self.answer(
            WELCOME + initializing("EcoPulse Smart City"),
            dump='OCI runtime exec failed: exec: "jcmd": executable file not found',
        )
        said = self.said(self.time_out(count=1))
        self.assertFalse((self.root / "logs").exists())
        self.assertIn("Could not take a thread dump", said)

    def test_no_dump_is_taken_when_the_sites_finish(self):
        self.answer(
            WELCOME
            + initializing("EcoPulse Smart City")
            + initialized("EcoPulse Smart City")
        )
        with patch.object(si, "UI"), patch("time.sleep"):
            self.assertTrue(
                si.wait_for_site_initializers(
                    self.manager, self.root, self.meta, 1, 1, timeout=0, poll=0
                )
            )
        self.assertEqual([], self.execs)


CODE_CACHE_FULL = (
    "OpenJDK 64-Bit Server VM warning: CodeCache is full. Compiler has been "
    "disabled.\n"
    "OpenJDK 64-Bit Server VM warning: Try increasing the code cache size "
    "using -XX:ReservedCodeCacheSize=\n"
    "CodeCache: size=49152Kb used=49149Kb max_used=49149Kb free=2Kb\n"
)


class TheCodeCache(_Project):
    """LDM-#2668: say when the JVM's code cache filled during the import.

    The log lines are the shapes from the ldm-cx-samples CI boots, where the
    cache was 48 MB under ``-XX:TieredStopAtLevel=1``.
    """

    def test_a_full_code_cache_is_named_with_the_fix(self):
        self.answer(WELCOME + initializing("EcoPulse Smart City") + CODE_CACHE_FULL)
        said = self.said(self.time_out(count=1))

        self.assertIn("The JVM code cache filled up", said)
        self.assertIn("'ldm stop proj'", said)
        self.assertIn("'ldm run proj --jvm-tiered-stop-at-level false'", said)

    def test_a_segmented_code_heap_counts_too(self):
        self.answer(
            WELCOME
            + initializing("EcoPulse Smart City")
            + "OpenJDK 64-Bit Server VM warning: CodeHeap 'non-profiled "
            "nmethods' is full. Compiler has been disabled.\n"
        )
        said = self.said(self.time_out(count=1))

        self.assertIn("The JVM code cache filled up", said)

    def test_without_it_nothing_is_said(self):
        self.answer(WELCOME + initializing("EcoPulse Smart City"))
        said = self.said(self.time_out(count=1))

        self.assertNotIn("code cache", said)


class TheDeploymentPassesItsNames(_Project):
    """The seam: deploy_pending hands the zips it deployed to the timeout."""

    def test_the_deployed_zip_is_named_in_the_timeout(self):
        staged = si.deferred_dir(self.root)
        staged.mkdir(parents=True)
        (staged / "ecopulse-site-initializer.zip").write_bytes(b"PK")
        cx = self.root / "osgi" / "client-extensions"
        cx.mkdir(parents=True)
        self.answer(WELCOME)
        with (
            patch.object(si, "UI") as ui,
            patch("time.sleep"),
            patch.object(si, "SITE_INITIALIZER_WAIT_SECONDS", 0),
        ):
            si.deploy_pending(self.manager, self.root, {"cx": cx}, self.meta)
        # The warning itself, not the "Deploying ..." line that also names it.
        never = [
            str(c.args[0])
            for c in ui.warning.call_args_list
            if "never started initialising" in str(c.args[0])
        ]
        self.assertEqual(1, len(never), self.said(ui))
        self.assertIn("(deployed: ecopulse-site-initializer.zip)", never[0])


if __name__ == "__main__":
    unittest.main()
