"""LDM-#2654: `ldm undeploy` takes OSGi modules and client extensions out of a project.

It mirrors `ldm deploy`. A module is the jar `ldm deploy` copied into
`osgi/modules/`; Liferay uninstalls the bundle when the jar goes, and no
container is touched. A client extension takes four steps by hand: delete the
deployed zip from `osgi/client-extensions/` (Liferay undeploys it and drops
its OAuth application), delete the source folder and zip from
`client-extensions/`, stop and remove its container, and optionally its image.

These tests use a real project tree in a temp directory, a temp `LDM_HOME`,
and a mocked `run_command`. Nothing here talks to Docker.
"""

import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

import yaml

from ldm_core.runtime.undeploy import UndeployService
from ldm_core.ui import UI

PROJECT = "proj"
FOLDER = "my-svc"
LCP_ID = "mysvc"
SERVICE = f"{PROJECT}-{LCP_ID}"
IMAGE = f"{SERVICE}:latest"

MODULE_JAR = "com.acme.greeter-1.2.3.jar"
MODULE_BSN = "com.acme.greeter.impl"
MANAGED_JAR = "com.liferay.custom.dxp.routes.domain.jar"


def _write_zip(path, lcp_id):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("LCP.json", json.dumps({"id": lcp_id, "ports": [{"port": 3001}]}))
        z.writestr("Dockerfile", "FROM node:20\n")


def _write_jar(path, bsn):
    manifest = (
        "Manifest-Version: 1.0\r\n"
        f"Bundle-SymbolicName: {bsn};singleton:=true\r\n"
        "Bundle-Version: 1.2.3\r\n"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", manifest)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()

        home = self.base / "ldm-home"
        home.mkdir()
        env = patch.dict(os.environ, {"LDM_HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)

        self.root = self.base / PROJECT
        self.cx = self.root / "osgi" / "client-extensions"
        self.ce = self.root / "client-extensions"
        self.modules = self.root / "osgi" / "modules"
        for d in (self.cx, self.ce, self.modules):
            d.mkdir(parents=True)

        # The extension: deployed zip, source folder, source zip.
        self.deployed_zip = self.cx / f"{FOLDER}.zip"
        self.source_dir = self.ce / FOLDER
        self.source_zip = self.ce / f"{FOLDER}.zip"
        _write_zip(self.deployed_zip, LCP_ID)
        _write_zip(self.source_zip, LCP_ID)
        self.source_dir.mkdir()
        (self.source_dir / "LCP.json").write_text(
            json.dumps({"id": LCP_ID, "ports": [{"port": 3001}]})
        )
        (self.source_dir / "Dockerfile").write_text("FROM node:20\n")

        # A neighbouring extension.
        self.other_dir = self.ce / "other-svc"
        self.other_dir.mkdir()
        (self.other_dir / "LCP.json").write_text(json.dumps({"id": "othersvc"}))
        (self.other_dir / "Dockerfile").write_text("FROM node:20\n")
        self.other_zip = self.cx / "other-svc.zip"
        _write_zip(self.other_zip, "othersvc")

        # Modules: one user module, one neighbour, one LDM-managed workaround.
        self.module = self.modules / MODULE_JAR
        _write_jar(self.module, MODULE_BSN)
        self.other_module = self.modules / "com.acme.other-2.0.0.jar"
        _write_jar(self.other_module, "com.acme.other")
        self.managed = self.modules / MANAGED_JAR
        _write_jar(self.managed, "com.liferay.custom.dxp.routes.domain")

        self.compose_file = self.root / "docker-compose.yml"
        self.compose_file.write_text(
            yaml.safe_dump(
                {
                    "services": {
                        "liferay": {"image": "liferay/dxp"},
                        SERVICE: {
                            "image": IMAGE,
                            "depends_on": {"liferay": {"condition": "service_healthy"}},
                        },
                        f"{PROJECT}-othersvc": {
                            "image": f"{PROJECT}-othersvc:latest",
                            "depends_on": [SERVICE, "liferay"],
                        },
                    }
                }
            )
        )

        self.mgr = MagicMock()
        self.mgr.detect_project_path.return_value = self.root
        self.mgr.read_meta.return_value = {"container_name": PROJECT}
        self.mgr.target = None
        self.mgr.dry_run = False
        self.mgr.non_interactive = True
        self.mgr.run_command.return_value = ""
        self.mgr.setup_paths.return_value = {
            "root": self.root,
            "cx": self.cx,
            "ce_dir": self.ce,
            "modules": self.modules,
            "compose": self.compose_file,
        }

        tgt = MagicMock()
        tgt.name = "local"
        tgt.host = "localhost"
        for where in ("ldm_core.config", "ldm_core.docker_service"):
            target_patch = patch(f"{where}.get_active_target", return_value=tgt)
            target_patch.start()
            self.addCleanup(target_patch.stop)
        sync_patch = patch("ldm_core.config.sync_project_to_target", return_value=True)
        self.sync = sync_patch.start()
        self.addCleanup(sync_patch.stop)

    def _undeploy(self, *targets, **kwargs):
        return UndeployService(self.mgr).cmd_undeploy(PROJECT, list(targets), **kwargs)

    def _undeploy_capturing(self, *targets, **kwargs):
        """(exit code or None, stdout + stderr)."""
        out = io.StringIO()
        code = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                self._undeploy(*targets, **kwargs)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def _commands(self):
        return [c.args[0] for c in self.mgr.run_command.call_args_list]

    def _assert_nothing_deleted(self):
        for p in (
            self.deployed_zip,
            self.source_dir,
            self.source_zip,
            self.other_dir,
            self.other_zip,
            self.module,
            self.other_module,
            self.managed,
        ):
            self.assertTrue(p.exists(), f"{p} was deleted")


class TestClientExtension(_Base):
    def test_deletes_exactly_the_three_paths(self):
        before = set(self.root.rglob("*"))
        self._undeploy(FOLDER)

        for p in (self.deployed_zip, self.source_dir, self.source_zip):
            self.assertFalse(p.exists(), f"{p} survived")
        removed = before - set(self.root.rglob("*"))
        expected = {self.deployed_zip, self.source_zip, self.source_dir}
        expected |= {p for p in before if self.source_dir in p.parents}
        self.assertEqual(removed, expected)

    def test_stops_and_removes_only_that_service(self):
        self._undeploy(FOLDER)
        compose_cmds = [c for c in self._commands() if "compose" in c]
        self.assertTrue(compose_cmds, "no compose command was run")
        verbs = []
        for c in compose_cmds:
            tail = c[c.index("compose") + 1 :]
            verbs.append(tail[0])
            self.assertEqual(tail[-1], SERVICE, c)
            self.assertNotIn("down", tail)
            self.assertNotIn("liferay", tail)
        self.assertIn("stop", verbs)
        self.assertIn("rm", verbs)

    def test_found_by_lcp_id(self):
        self._undeploy(LCP_ID)
        self.assertFalse(self.source_dir.exists())
        self.assertFalse(self.deployed_zip.exists())
        self.assertTrue(self.other_dir.exists())

    def test_found_by_underscored_folder_name(self):
        self._undeploy("my_svc")
        self.assertFalse(self.source_dir.exists())

    def test_compose_file_no_longer_names_the_service(self):
        self._undeploy(FOLDER)
        compose = yaml.safe_load(self.compose_file.read_text())
        self.assertNotIn(SERVICE, compose["services"])
        self.assertIn("liferay", compose["services"])
        other = compose["services"][f"{PROJECT}-othersvc"]
        self.assertEqual(other["depends_on"], ["liferay"])

    def test_liferay_is_not_restarted(self):
        self._undeploy(FOLDER)
        for c in self._commands():
            self.assertNotIn("restart", c)
            self.assertNotIn("up", c)


class TestModule(_Base):
    def _assert_only_module_gone(self):
        self.assertFalse(self.module.exists())
        for p in (self.other_module, self.managed, self.source_dir, self.deployed_zip):
            self.assertTrue(p.exists(), f"{p} was deleted")

    def test_by_file_name(self):
        self._undeploy(MODULE_JAR)
        self._assert_only_module_gone()

    def test_by_name_without_version(self):
        self._undeploy("com.acme.greeter")
        self._assert_only_module_gone()

    def test_by_bundle_symbolic_name(self):
        self._undeploy(MODULE_BSN)
        self._assert_only_module_gone()

    def test_no_container_or_compose_change(self):
        compose_before = self.compose_file.read_text()
        self._undeploy(MODULE_JAR)
        self.mgr.run_command.assert_not_called()
        self.assertEqual(self.compose_file.read_text(), compose_before)

    def test_war_is_a_module_too(self):
        war = self.modules / "legacy-portlet.war"
        war.write_bytes(b"PK")
        self._undeploy("legacy-portlet")
        self.assertFalse(war.exists())

    def test_cx_and_module_in_one_call(self):
        self._undeploy(FOLDER, MODULE_JAR)
        self.assertFalse(self.module.exists())
        self.assertFalse(self.source_dir.exists())
        self.assertTrue(self.other_module.exists())


class TestManagedModules(_Base):
    def test_explicit_target_is_refused(self):
        for name in (MANAGED_JAR, "com.liferay.custom.dxp.routes.domain"):
            with self.subTest(name=name):
                code, out = self._undeploy_capturing(name)
                self.assertEqual(code, 1)
                self.assertIn("managed by LDM", out)
        self._assert_nothing_deleted()

    def test_all_never_takes_a_managed_module(self):
        self._undeploy(all_items=True)
        self.assertTrue(self.managed.exists())
        self.assertFalse(self.module.exists())
        self.assertFalse(self.other_module.exists())


class TestKinds(_Base):
    def setUp(self):
        super().setUp()
        # A module whose unversioned name is also the extension's folder name.
        self.clash = self.modules / f"{FOLDER}-1.0.0.jar"
        _write_jar(self.clash, "com.acme.mysvc.clash")

    def test_name_matching_both_kinds_is_ambiguous(self):
        code, out = self._undeploy_capturing(FOLDER)
        self.assertEqual(code, 1)
        self.assertIn("--cx-only", out)
        self.assertIn("--modules-only", out)
        self.assertTrue(self.clash.exists())
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()

    def test_cx_only_resolves_it(self):
        self._undeploy(FOLDER, kind="cx")
        self.assertFalse(self.source_dir.exists())
        self.assertTrue(self.clash.exists())

    def test_modules_only_resolves_it(self):
        self._undeploy(FOLDER, kind="modules")
        self.assertFalse(self.clash.exists())
        self.assertTrue(self.source_dir.exists())
        self.mgr.run_command.assert_not_called()


class TestAll(_Base):
    def test_no_targets_without_all_is_refused(self):
        code, out = self._undeploy_capturing()
        self.assertEqual(code, 1)
        self.assertIn("--all", out)
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()

    def test_all_removes_everything_but_managed(self):
        self._undeploy(all_items=True)
        for p in (
            self.module,
            self.other_module,
            self.deployed_zip,
            self.source_dir,
            self.source_zip,
            self.other_dir,
            self.other_zip,
        ):
            self.assertFalse(p.exists(), f"{p} survived")
        self.assertTrue(self.managed.exists())

    def test_all_modules_only(self):
        self._undeploy(all_items=True, kind="modules")
        self.assertFalse(self.module.exists())
        self.assertFalse(self.other_module.exists())
        self.assertTrue(self.managed.exists())
        self.assertTrue(self.source_dir.exists())
        self.assertTrue(self.other_zip.exists())
        self.mgr.run_command.assert_not_called()

    def test_all_cx_only(self):
        self._undeploy(all_items=True, kind="cx")
        self.assertTrue(self.module.exists())
        self.assertFalse(self.source_dir.exists())
        self.assertFalse(self.other_dir.exists())

    def test_all_lists_and_cautions(self):
        self.mgr.dry_run = True
        code, out = self._undeploy_capturing(all_items=True)
        self.assertIsNone(code)
        self.assertIn(MODULE_JAR, out)
        self.assertIn(FOLDER, out)
        self.assertIn("workflow", out.lower())
        self._assert_nothing_deleted()

    def test_all_with_no_answer_deletes_nothing(self):
        self.mgr.non_interactive = False
        with UI.patch(non_interactive=False), patch("builtins.input", return_value="n"):
            self._undeploy(all_items=True)
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()


class TestImageFlag(_Base):
    def _image_rms(self):
        return [
            c
            for c in self._commands()
            if "image" in c and c[c.index("image") + 1] == "rm"
        ]

    def test_image_kept_by_default(self):
        self._undeploy(FOLDER)
        self.assertEqual(self._image_rms(), [])

    def test_image_removed_with_flag(self):
        self._undeploy(FOLDER, remove_image=True)
        rms = self._image_rms()
        self.assertEqual(len(rms), 1)
        self.assertEqual(rms[0][-1], IMAGE)


class TestRefusals(_Base):
    def test_unknown_target_exits_1_and_deletes_nothing(self):
        code, out = self._undeploy_capturing("does-not-exist")
        self.assertEqual(code, 1)
        self.assertIn("LCP.json", out)
        self.assertIn("Bundle-SymbolicName", out)
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()

    def test_one_unknown_target_stops_the_others(self):
        code, _ = self._undeploy_capturing(MODULE_JAR, "does-not-exist")
        self.assertEqual(code, 1)
        self._assert_nothing_deleted()

    def test_path_traversal_is_refused(self):
        outside = self.base / "x"
        outside.mkdir()
        (outside / "LCP.json").write_text(json.dumps({"id": "x"}))
        looked_up = AssertionError("a traversal name reached the lookup")
        for bad in ("../x", "..", "a/b", "/etc", "..\\x"):
            with self.subTest(name=bad):
                with (
                    patch.object(UndeployService, "_resolve", side_effect=looked_up),
                    self.assertRaises(SystemExit) as cm,
                ):
                    self._undeploy(bad)
                self.assertEqual(cm.exception.code, 1)
        self.assertTrue(outside.exists())
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()

    def test_symlink_out_of_the_project_is_refused(self):
        outside = self.base / "workspace-ext"
        outside.mkdir()
        (outside / "LCP.json").write_text(json.dumps({"id": "linked"}))
        (outside / "keep.txt").write_text("source")
        link = self.ce / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(SystemExit) as cm:
            self._undeploy("linked")
        self.assertEqual(cm.exception.code, 1)
        self.assertTrue((outside / "keep.txt").exists())
        self.assertTrue(link.is_symlink())
        self.mgr.run_command.assert_not_called()


class TestConfirmation(_Base):
    def test_no_answer_deletes_nothing(self):
        self.mgr.non_interactive = False
        with UI.patch(non_interactive=False), patch("builtins.input", return_value="n"):
            self._undeploy(FOLDER, MODULE_JAR)
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()

    def test_yes_answer_removes(self):
        self.mgr.non_interactive = False
        with UI.patch(non_interactive=False), patch("builtins.input", return_value="y"):
            self._undeploy(FOLDER)
        self.assertFalse(self.source_dir.exists())

    def test_caution_printed_before_the_prompt(self):
        self.mgr.non_interactive = False
        seen = []

        def answer(*_a, **_k):
            seen.append(True)
            return "n"

        with (
            UI.patch(non_interactive=False),
            patch("builtins.input", side_effect=answer),
            patch("sys.stdout.write") as write,
        ):
            self._undeploy(FOLDER)
        out = "".join(str(c.args[0]) for c in write.call_args_list)
        self.assertTrue(seen)
        self.assertIn("validation", out.lower())
        self.assertIn("workflow", out.lower())
        self.assertIn(FOLDER, out)

    def test_no_cx_caution_for_modules_alone(self):
        code, out = self._undeploy_capturing(MODULE_JAR)
        self.assertIsNone(code)
        self.assertNotIn("workflow", out.lower())

    def test_dry_run_deletes_nothing(self):
        self.mgr.dry_run = True
        self._undeploy(FOLDER, MODULE_JAR)
        self._assert_nothing_deleted()
        self.mgr.run_command.assert_not_called()


class TestRemoteTarget(_Base):
    def _remote(self, *targets):
        tgt = MagicMock()
        tgt.name = "node-b"
        tgt.host = "16.0.0.1"
        self.mgr.target = "node-b"
        with (
            patch("ldm_core.config.get_active_target", return_value=tgt),
            patch("ldm_core.docker_service.get_active_target", return_value=tgt),
            patch("ldm_core.docker_tunnel.active_tunnel", return_value=None),
        ):
            self._undeploy(*targets)

    def test_remote_project_is_synced_so_the_node_loses_the_zip(self):
        self._remote(FOLDER)
        self.sync.assert_called_once()
        for c in [c for c in self._commands() if "compose" in c]:
            self.assertIn("--context", c)

    def test_remote_module_is_synced(self):
        self._remote(MODULE_JAR)
        self.sync.assert_called_once()

    def test_local_project_is_not_synced(self):
        self._undeploy(FOLDER)
        self.sync.assert_not_called()


class TestCli(unittest.TestCase):
    def _parse(self, argv):
        from ldm_core.cli import (
            _resolve_undeploy_positionals,
            get_parser,
            preprocess_args,
        )

        parser, _ = get_parser()
        args = parser.parse_args(preprocess_args(argv))
        _resolve_undeploy_positionals(args)
        return args

    def test_single_positional_is_a_target(self):
        args = self._parse(["undeploy", "my-svc"])
        self.assertEqual(args.command, "undeploy")
        self.assertEqual(args.targets, ["my-svc"])
        self.assertIsNone(args.project)

    def test_single_positional_with_all_is_the_project(self):
        args = self._parse(["undeploy", "demo", "--all"])
        self.assertEqual(args.project, "demo")
        self.assertEqual(args.targets, [])
        self.assertTrue(args.all)

    def test_project_and_targets(self):
        args = self._parse(
            ["undeploy", "demo", "a", "b", "-y", "--remove-image", "--cx-only"]
        )
        self.assertEqual(args.project, "demo")
        self.assertEqual(args.targets, ["a", "b"])
        self.assertTrue(args.remove_image)
        self.assertTrue(args.cx_only)
        self.assertTrue(args.non_interactive)

    def test_kind_flags_are_mutually_exclusive(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            self._parse(["undeploy", "a", "--cx-only", "--modules-only"])

    def test_remove_extension_is_gone(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            self._parse(["remove-extension", "a"])

    def test_dispatch_reaches_the_handler(self):
        from ldm_core.cli import _build_command_map

        args = self._parse(
            ["undeploy", "demo", "my-svc", "--remove-image", "--modules-only"]
        )
        manager = MagicMock()
        cmds = _build_command_map(args, manager)
        cmds[("undeploy", None)]()
        manager.runtime.cmd_undeploy.assert_called_once_with(
            "demo",
            ["my-svc"],
            all_items=False,
            kind="modules",
            remove_image=True,
        )

    def test_requires_docker(self):
        from ldm_core.cli import _get_docker_required_commands

        self.assertIn(("undeploy", None), _get_docker_required_commands())


if __name__ == "__main__":
    unittest.main()
