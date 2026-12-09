"""A `--jvm-*` tuning flag takes effect on a project that already exists (LDM-#2670).

The first run persists the resolved JVM string as `jvm_args` in meta, and every
later run reused it: `args.jvm_args or project_meta["jvm_args"]`. The tuning
cascade, where the CLI flag is the most specific layer, was consulted only when
both were empty. So `ldm run <existing> --jvm-tiered-stop-at-level false` did
nothing and said nothing.

Found in ldm-cx-samples CI: `ldm init` then `ldm run e2e-boot
--jvm-tiered-stop-at-level false` under GITHUB_ACTIONS=true, and all five boots
kept lean's `-XX:TieredStopAtLevel=1`.

These tests run the real `ConfigResolutionStage.execute` and the real tuning
cascade, then hand the persisted meta to the composer's `LIFERAY_JVM_OPTS`
builder, so they cross both seams the flag has to pass through.
"""

import unittest
from unittest.mock import MagicMock, patch

from ldm_core.handlers.composer import ComposerService
from ldm_core.pipelines.run import ConfigResolutionStage, RunPipelineContext

LEAN = (
    "-Xms1536m -Xmx2048m -XX:MaxMetaspaceSize=512m -XX:MetaspaceSize=512m "
    "-XX:TieredStopAtLevel=1"
)
TIERED = "-XX:TieredStopAtLevel=1"
TUNING_FLAGS = (
    "jvm_heap_min",
    "jvm_heap_max",
    "jvm_metaspace",
    "jvm_new_size",
    "jvm_tiered_stop_at_level",
)


class _ExistingProject(unittest.TestCase):
    def run_stage(self, stored=LEAN, **flags):
        manager = MagicMock()
        manager.non_interactive = True
        manager.verbose = False
        manager.args.sidecar = False
        manager.args.database_mode = None
        manager.args.search_mode = None
        manager.args.jvm_args = None
        for key in TUNING_FLAGS:
            setattr(manager.args, key, None)
        for key, value in flags.items():
            setattr(manager.args, key, value)
        manager.defaults.get.side_effect = lambda _k, default=None: default
        manager.meta = {}
        self.composer = ComposerService(manager)
        manager.composer.get_default_jvm_args.side_effect = (
            self.composer.get_default_jvm_args
        )

        meta = {"container_name": "proj", "tag": "2026.q1.12-lts"}
        if stored is not None:
            meta["jvm_args"] = stored
        context = RunPipelineContext(
            manager, project_id="proj", paths={"root": MagicMock()}
        )
        context.set("project_meta", meta)

        with (
            patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}),
            patch("ldm_core.pipelines.run.UI.info") as info,
        ):
            ConfigResolutionStage().execute(context)
        self.info = " ".join(str(c.args[0]) for c in info.call_args_list)
        self.meta = context.get("project_meta")
        return self.meta["jvm_args"]

    def opts(self):
        return self.composer._build_liferay_jvm_opts(self.meta)


class AFlagOnAnExistingProject(_ExistingProject):
    def test_tiered_false_drops_the_flag_from_the_container(self):
        stored = self.run_stage(jvm_tiered_stop_at_level="false")

        self.assertNotIn(TIERED, stored)
        self.assertNotIn(TIERED, self.opts())
        # lean's heap is kept: only the flag that was passed changed.
        self.assertIn("-Xmx2048m", stored)

    def test_a_heap_flag_takes_effect(self):
        stored = self.run_stage(jvm_heap_max="4096")

        self.assertIn("-Xmx4096m", stored)
        self.assertIn("-Xmx4096m", self.opts())
        self.assertNotIn("-Xmx2048m", stored)

    def test_the_recalculation_is_announced(self):
        self.run_stage(jvm_tiered_stop_at_level="false")

        self.assertIn("--jvm-tiered-stop-at-level", self.info)

    def test_the_new_string_is_what_the_next_run_reuses(self):
        """Persisted, so a later run without the flag keeps it."""
        first = self.run_stage(jvm_tiered_stop_at_level="false")
        second = self.run_stage(stored=first)

        self.assertEqual(first, second)
        self.assertNotIn(TIERED, second)


class WithoutAFlag(_ExistingProject):
    def test_the_stored_string_is_kept(self):
        """A project keeps the tuning it was created with. The cascade would
        give something else here (GITHUB_ACTIONS is set), so this fails if
        the stored string is recomputed on every run."""
        custom = "-Xms1g -Xmx3g -XX:MaxMetaspaceSize=600m -XX:MetaspaceSize=600m"
        stored = self.run_stage(stored=custom)

        self.assertEqual(custom, stored)
        self.assertNotIn("Recalculating", self.info)

    def test_jvm_args_still_replaces_everything(self):
        explicit = "-Xms1g -Xmx1g"
        stored = self.run_stage(jvm_args=explicit, jvm_heap_max="4096")

        self.assertEqual(explicit, stored)


class TheFlagHelper(unittest.TestCase):
    def test_it_lists_only_scalars_that_were_passed(self):
        args = MagicMock()
        for key in TUNING_FLAGS:
            setattr(args, key, None)
        args.jvm_heap_max = "4096"
        args.jvm_tiered_stop_at_level = "false"

        self.assertEqual(
            ["jvm_heap_max", "jvm_tiered_stop_at_level"],
            ComposerService.cli_tuning_flags(args),
        )

    def test_a_mock_is_not_a_flag(self):
        self.assertEqual([], ComposerService.cli_tuning_flags(MagicMock()))


if __name__ == "__main__":
    unittest.main()
