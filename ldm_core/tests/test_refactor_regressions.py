"""Behaviours lost in the stack.py -> composer.py refactor (LDM-#1918).

Seven working features were dropped and shipped broken for ~25 releases. None
had a test. Worse, the commit that half-restored the routes mount at the wrong
path (`5857d14f`) also wrote the test that pinned it there -- a test written
from the implementation rather than the requirement, green every run, actively
defending the regression.

So each test here states WHY the value must be what it is, not merely that it
is. Someone changing one has to argue with the reason, not just update a
string.
"""

import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.config import TargetNode
from ldm_core.handlers.composer import ComposerService
from ldm_core.handlers.workspace import WorkspaceService
from ldm_core.tests.test_composer import MockComposerManager

EXT_ID = "probe-svc"
HOST = "myproj.test"


def _services(ext_overrides=None, env=None, meta=None):
    ext = {
        "id": EXT_ID,
        "deploy": True,
        "is_service": True,
        "path": "/tmp/ms",
        "env": {"OWN": "declared"},
    }
    ext.update(ext_overrides or {})
    with patch.dict(os.environ, env or {}, clear=True):
        mgr = MagicMock()
        mgr.workspace = WorkspaceService(mgr)
        mgr.workspace.scan_client_extensions = MagicMock(return_value=[ext])
        paths = {
            "root": Path("/tmp/p"),
            "cx": Path("/tmp/p/cx"),
            "ce_dir": Path("/tmp/p/ce"),
            "routes": Path("/tmp/p/routes"),
            "marketplace": Path("/tmp/p/osgi/marketplace"),
        }
        node = TargetNode(name="local", host="localhost", is_default=True)
        with patch("ldm_core.config.get_active_target", return_value=node):
            return ComposerService(mgr)._build_extensions_services(
                paths, meta or {}, HOST, "proj", False
            )[f"proj-{EXT_ID}"]


class TestTheRoutesVolumeIsShared(unittest.TestCase):
    """Both containers see the same host directory -- at the path each expects.

    Liferay WRITES its config trees to /opt/liferay/routes (measured, with a
    deployed oAuthApplicationHeadlessServer extension). A client extension
    reads them from the same host tree, but mounted at
    /etc/liferay/lxc/dxp-metadata, which is what its own image declares.

    This class originally asserted the extension mounted Liferay's path. That
    was wrong and it shipped to master -- see
    TestTheMetadataMountDoesNotShadowTheApplication. What is shared is the host
    DIRECTORY, not the container path.
    """

    def test_the_extension_reads_the_tree_liferay_writes(self):
        """Same host directory, so what Liferay writes is what the extension
        reads -- which is the whole point of the shared volume.

        LDM-#1944 changed how the extension's mount is selected here: there is
        one mount now, at `routes/default`, rather than a pair picked out by
        their container targets.
        """
        cx = next(v for v in _services()["volumes"] if ":/etc/liferay/lxc/routes" in v)
        liferay = next(
            v for v in _liferay_service()["volumes"] if ":/opt/liferay/routes" in v
        )
        self.assertTrue(
            cx.split(":")[0].startswith(liferay.split(":")[0]),
            f"the extension reads a different host tree from the one Liferay "
            f"writes: {cx} vs {liferay}",
        )

    def test_it_is_not_mounted_at_workspace_routes(self):
        """The original regression: /workspace/routes is a path nothing writes
        to, so the tree was always empty (LDM-#1911)."""
        self.assertFalse(
            [v for v in _services()["volumes"] if "/workspace/routes" in v]
        )


class TestLiferayRunsWithAReadableUmask(unittest.TestCase):
    """LDM-#1944: a client extension could not read its OAuth2 credentials.

    Liferay runs under Tomcat, and `catalina.sh` sets `UMASK="0027"` unless
    the variable is already set in the environment:

        if [ -z "$UMASK" ]; then
            UMASK="0027"
        fi
        umask $UMASK

    0027 is 750 on directories and 640 on files, so `routes/default/<ext-id>`
    -- the tree holding the OAuth2 credentials Liferay generates when it
    registers an extension -- was readable only by uid 1000. An extension
    runs as whatever uid its own image declares, so it was refused.

    Measured in liferay/dxp:2026.q1.7-lts, replicating catalina.sh's logic:

        UMASK unset -> dir drwxr-x---  file -rw-r-----
        UMASK=0022  -> dir drwxr-xr-x  file -rw-r--r--

    Nothing in Liferay's own code sets a mode -- the k8s agent calls
    `Files.createDirectories` with an empty `FileAttribute[]` and the class
    contains no permissions API at all -- so the umask is the only input.

    This test guards the variable surviving. It cannot observe the resulting
    file modes, which needs a real boot on a real Linux filesystem: Docker
    Desktop presents bind-mounted files as the host user regardless of mode,
    so macOS and Windows cannot see this either way.
    """

    def test_liferay_is_given_a_umask(self):
        self.assertTrue(
            [e for e in _liferay_service()["environment"] if e.startswith("UMASK=")],
            "without UMASK, catalina.sh defaults to 0027 and every config "
            "tree Liferay publishes is unreadable to a client extension "
            "(LDM-#1944)",
        )

    def test_the_umask_grants_read_beyond_the_owner(self):
        """0027 is the bug. Anything that leaves group AND other unable to
        read reproduces it, so the assertion is on the resulting mode rather
        than on a literal string."""
        value = next(
            e.split("=", 1)[1]
            for e in _liferay_service()["environment"]
            if e.startswith("UMASK=")
        )
        file_mode = 0o666 & ~int(value, 8)
        # OTHER-read (0o004), not group-read. A client extension runs as
        # whatever uid its own image declares and is NOT in Liferay's group,
        # so group-read buys it nothing: umask 0027 yields 640, which HAS
        # group-read and still reproduces LDM-#1944 exactly. Asserting
        # `& 0o044` would therefore pass against the bug.
        self.assertTrue(
            file_mode & 0o004,
            f"UMASK={value} yields file mode {oct(file_mode)}, which no uid "
            f"but Liferay's own can read -- that is LDM-#1944 (LDM-#1946 is "
            f"the guard that would catch this at runtime)",
        )


class TestTheExtensionWaitsForLiferayToBeServing(unittest.TestCase):
    """LDM-#1955: this had no pytest coverage at all, only E2E.

    `depends_on: {liferay: {condition: service_healthy}}` is a literal dict in
    `_build_extensions_services`. The custom-container counterpart of exactly
    this behaviour IS unit-tested (`test_shared_routes_space.py`), but the
    client-extension side was asserted only by
    `scripts/verify_e2e_refactor.{sh,ps1}` -- which run in `release-e2e.yml`
    and `scheduled-verification.yml`, NOT on every PR. A refactor dropping the
    key would pass the whole suite and surface only on the next scheduled run,
    by which point it can already be inside a pre-release.

    `service_healthy` rather than `service_started` is the substance:
    the liferay/dxp image's own HEALTHCHECK curls /c/portal/layout, so it means
    "serving pages", not "process started". The tree the extension mounts is
    written by Liferay at boot, so starting early means reading an empty
    directory (LDM-#1928).
    """

    def test_the_extension_declares_a_dependency_on_liferay(self):
        self.assertIn(
            "liferay",
            _services().get("depends_on") or {},
            "the extension starts concurrently with a boot that takes minutes "
            "and reads an empty config tree (LDM-#1928)",
        )

    def test_it_waits_for_healthy_not_merely_started(self):
        cond = (_services()["depends_on"]["liferay"] or {}).get("condition")
        self.assertEqual(
            "service_healthy",
            cond,
            "'started' is not 'serving' -- the config tree is written during "
            "boot, so service_started still reads an empty directory",
        )


class TestTheMetadataMountDoesNotShadowTheApplication(unittest.TestCase):
    """LDM-#1911: the two containers do NOT share a filesystem convention.

    `/opt/liferay/routes` is Liferay's config tree -- it writes there, measured.
    But a client extension built on `liferay/node-runner` does
    `COPY . /opt/liferay`, so for IT that path is the application's own route
    handlers. A live deployment had 16 `.cjs` files there.

    LDM-#1918 restored the pre-refactor mount on both sides without asking
    whether it had ever been right for this one. Mounting over it shadows the
    app and the container does not start -- a silent no-op became a broken
    container. Caught by the consumer, before release.
    """

    def test_the_extension_does_not_mount_over_opt_liferay_routes(self):
        for v in _services()["volumes"]:
            self.assertFalse(
                v.endswith(":/opt/liferay/routes") or ":/opt/liferay/routes:" in v,
                f"this shadows the extension's own application code: {v}",
            )

    def test_the_extension_can_still_resolve_both_trees(self):
        """This used to assert the image's own declared paths were mounted.

        LDM-#1944 inverted that: LDM SETS both variables, because it owns the
        mount layout and the extension cannot know it. The requirement is
        unchanged -- the extension must be able to resolve both trees -- so
        that is what is asserted, on whichever side carries the answer.
        """
        svc = _services()
        mount_target = next(
            v.split(":")[1] for v in svc["volumes"] if ":/etc/liferay/lxc/routes" in v
        )
        for var in ("LIFERAY_ROUTES_DXP", "LIFERAY_ROUTES_CLIENT_EXTENSION"):
            value = next(
                (
                    e.split("=", 1)[1]
                    for e in svc["environment"]
                    if e.startswith(var + "=")
                ),
                None,
            )
            if value is None:
                self.fail(f"{var} is not set: {svc['environment']}")
            self.assertTrue(
                value.startswith(mount_target + "/"),
                f"{var}={value} is outside the mounted tree at {mount_target}, "
                f"so nothing is mounted at it",
            )

    def test_it_is_the_instance_subtree_not_the_whole_routes_directory(self):
        """`default` is the virtual-instance id, so mounting all of `routes/`
        would expose every OTHER virtual instance's trees.

        Kept when LDM-#1944 raised the anchor. It is the reason the mount stops
        at `routes/default` rather than going one level higher, which the
        stale-inode fix did not require -- measured across four days on the
        deployment that reported it, `default/` persisted while
        `default/<projectName>/` was replaced.
        """
        mount = next(
            v for v in _services()["volumes"] if ":/etc/liferay/lxc/routes" in v
        )
        source = mount.split(":")[0]
        self.assertTrue(source.endswith("/routes/default"), source)

    def test_liferay_still_mounts_the_tree_it_writes_to(self):
        """The other half must not regress while fixing this one."""
        got = _liferay_service()["volumes"]
        self.assertTrue([v for v in got if ":/opt/liferay/routes" in v], got)


class TestTheExtensionIsToldWhereLiferayIs(unittest.TestCase):
    """`lxcConfig.dxpMainDomain()` in the Liferay client-extension SDKs resolves
    `com.liferay.lxc.dxp.main.domain`. Without these an extension cannot find
    Liferay at all, which is what an external team reported (LDM-#1903)."""

    def test_the_main_domain_is_the_project_host(self):
        self.assertIn(f"LIFERAY_LXC_DXP_MAIN_DOMAIN={HOST}", _services()["environment"])

    def test_the_domains_list_is_set_too(self):
        self.assertIn(f"LIFERAY_LXC_DXP_DOMAINS={HOST}", _services()["environment"])

    def test_the_extension_can_override_them(self):
        """Its own descriptor wins -- LDM supplies a default, not a mandate."""
        got = _services({"env": {"LIFERAY_LXC_DXP_MAIN_DOMAIN": "chosen.test"}})
        self.assertIn("LIFERAY_LXC_DXP_MAIN_DOMAIN=chosen.test", got["environment"])


class TestTheExtensionCanResolveTheProjectHost(unittest.TestCase):
    def test_extra_hosts_maps_the_project_host_to_the_docker_host(self):
        """Without it an extension cannot reach Liferay when the project is
        served under a custom host name."""
        self.assertEqual([f"{HOST}:host-gateway"], _services()["extra_hosts"])


class TestADeclaredProbeBecomesAHealthcheck(unittest.TestCase):
    """`readinessProbe`/`livenessProbe` have never stopped being parsed into the
    extension's info. The consumer was lost twice -- `7711cff0` is titled
    "restore missing healthcheck mapper" -- so a declared probe was silently
    discarded."""

    def test_an_http_probe_becomes_an_http_healthcheck(self):
        got = _services(
            {"readinessProbe": {"httpGet": {"path": "/health", "port": 3000}}}
        )
        kind, script = got["healthcheck"]["test"]
        self.assertEqual("CMD-SHELL", kind)
        self.assertIn("http://localhost:3000/health", script)

    def test_an_image_without_curl_can_still_pass_it(self):
        """LDM-#2591: node:22-slim has only `node`; `curl -f` never passed."""
        got = _services(
            {"readinessProbe": {"httpGet": {"path": "/ready", "port": 3001}}}
        )
        script = got["healthcheck"]["test"][1]
        for tool in ("curl", "wget", "node"):
            self.assertIn(tool, script)
        self.assertNotEqual(["CMD", "curl"], got["healthcheck"]["test"][:2])


def _image_tool(path, calls, code):
    """A stand-in for curl/wget/node that records its call and exits ``code``."""
    path.write_text(f'#!/bin/sh\necho "{path.name} $*" >> "{calls}"\nexit {code}\n')
    path.chmod(0o755)  # lint: executable-stub -- sh runs it; name unwatched


class TheHealthcheckRunsInAShell(unittest.TestCase):
    """LDM-#2591, executed rather than read: the generated check is run by a
    real `sh` whose PATH holds only the tools a given image would have."""

    def run_check(self, tools, answer_ok=True):
        import subprocess
        import tempfile

        from ldm_core.handlers.composer import ComposerService

        script = ComposerService._http_healthcheck("http://localhost:3001/ready")[1]
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            calls = bin_dir / "calls"
            for tool in tools:
                _image_tool(bin_dir / tool, calls, 0 if answer_ok else 1)
            res = subprocess.run(
                ["/bin/sh", "-c", script],
                env={"PATH": tmp},
                capture_output=True,
                text=True,
                check=False,
            )
            used = calls.read_text().splitlines() if calls.exists() else []
        return res.returncode, [u.split(" ")[0] for u in used if u]

    def test_node_alone_is_enough(self):
        code, used = self.run_check(["node"])
        self.assertEqual(0, code)
        self.assertEqual(["node"], used)

    def test_curl_is_used_first_when_present(self):
        code, used = self.run_check(["curl", "wget", "node"])
        self.assertEqual(0, code)
        self.assertEqual(["curl"], used)

    def test_wget_when_there_is_no_curl(self):
        code, used = self.run_check(["wget", "node"])
        self.assertEqual(0, code)
        self.assertEqual(["wget"], used)

    def test_an_unhealthy_service_still_fails(self):
        code, _used = self.run_check(["curl", "wget", "node"], answer_ok=False)
        self.assertNotEqual(0, code)

    def test_no_tool_at_all_fails(self):
        code, used = self.run_check([])
        self.assertNotEqual(0, code)
        self.assertEqual([], used)

    def test_probe_timings_are_carried_through(self):
        got = _services({"readinessProbe": {"interval": 15, "retries": 5}})
        self.assertEqual("15s", got["healthcheck"]["interval"])
        self.assertEqual(5, got["healthcheck"]["retries"])

    def test_a_liveness_probe_is_used_when_there_is_no_readiness_probe(self):
        got = _services({"livenessProbe": {"tcpSocket": {"port": 9000}}})
        self.assertEqual(
            ["CMD-SHELL", "nc -z localhost 9000"], got["healthcheck"]["test"]
        )

    def test_no_probe_means_no_healthcheck(self):
        self.assertNotIn("healthcheck", _services())


class TestTheExtensionsResourceLimitIsHonoured(unittest.TestCase):
    def test_declared_memory_becomes_a_deploy_limit(self):
        got = _services({"memory": 512})
        self.assertEqual("512m", got["deploy"]["resources"]["limits"]["memory"])

    def test_memory_and_replicas_coexist(self):
        """Both write to `deploy`; an earlier shape had one clobber the other."""
        got = _services({"memory": 256}, meta={f"scale_{EXT_ID}": "3"})
        self.assertEqual(3, got["deploy"]["replicas"])
        self.assertEqual("256m", got["deploy"]["resources"]["limits"]["memory"])


def _liferay_service():
    """The Liferay service as the composer actually builds it."""
    # MockComposerManager, not a bare MagicMock: the builder compares the
    # Liferay tag against a version tuple, and every MagicMock attribute is a
    # mock, so the comparison raises before any volume is built.
    mgr = MockComposerManager()
    mgr.workspace.scan_client_extensions = MagicMock(return_value=[])
    base = Path("/tmp/p")
    paths = {
        "root": base,
        "deploy": base / "deploy",
        "files": base / "files",
        "data": base / "data",
        "configs": base / "osgi/configs",
        "modules": base / "osgi/modules",
        "marketplace": base / "osgi/marketplace",
        "cx": base / "osgi/client-extensions",
        "scripts": base / "scripts",
        "state": base / "osgi/state",
        "logs": base / "logs",
        "routes": base / "routes",
        "log4j": base / "osgi/log4j",
        "portal_log4j": base / "osgi/log4j",
    }
    node = TargetNode(name="local", host="localhost", is_default=True)
    with patch("ldm_core.config.get_active_target", return_value=node):
        return ComposerService(mgr)._build_liferay_service(
            paths,
            {"tag": "2026.q1.7-lts", "container_name": "proj"},
            "localhost",
            "proj",
            False,
            None,
        )


class TestTheLiferayServiceMountsWhatTheProjectOffers(unittest.TestCase):
    """Unmounted, anything dropped in these directories is silently ignored --
    and the directory's existence, where it exists, is what makes that silence
    misleading.

    LDM-#1917: this docstring used to say "both directories are created in
    every project by `setup_paths`". `setup_paths` builds a dict of paths and
    creates nothing, and `marketplace` in particular has had no Python creator
    since `64c75e9f` unwired `migrate_layout`. The mount asserted below is
    therefore not guaranteed a host directory -- which is a second defect, not
    a reason to drop this assertion."""

    def test_marketplace_is_mounted(self):
        got = _liferay_service()["volumes"]
        self.assertTrue(
            # `in`, not `endswith`: Linux appends an SELinux `:z` label, so the
            # mount reads `...:/opt/liferay/osgi/marketplace:z` there and
            # `endswith` passes on macOS and fails in CI. test_composer.py
            # already carries a comment about exactly this and I wrote the
            # fragile form anyway.
            [v for v in got if ":/opt/liferay/osgi/marketplace" in v],
            f"osgi/marketplace is not mounted; an .lpkg there goes nowhere. Got: {got}",
        )

    def test_routes_is_mounted_where_liferay_writes(self):
        """The Liferay half of the shared volume -- it WRITES here."""
        got = _liferay_service()["volumes"]
        self.assertTrue(
            [v for v in got if ":/opt/liferay/routes" in v],
            f"routes is not mounted at the path Liferay writes to. Got: {got}",
        )


if __name__ == "__main__":
    unittest.main()
