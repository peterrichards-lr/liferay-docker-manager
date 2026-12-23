"""Tearing down one project never touches another (LDM-#2777).

Two registered projects, `demo` and `demo-staging`. Before #2777 the teardown
sweeps used `name=^/demo-` for containers and `name=^demo-` for volumes, so:

- `ldm rm demo` removed `demo-staging`'s containers, and so did `down` and
  `reset`;
- `ldm rm demo --delete` removed `demo-staging`'s volumes, its database
  included, while the confirmation named only `demo`.

These drive the real `cmd_down` against a fake Docker that holds containers
and volumes WITH their labels and evaluates the real arguments: `--filter
name=X` with `re.search` (as the engine does), `label=k=v` exactly, and
`--format` templates by substitution. A fake that answered canned output per
filter string is what let the bug through `test_orchestration_volume_sweep.py`.

Nothing reaches real Docker or the developer's ~/.ldm: LDM_HOME is a temp dir
and `run_command` is the fake.
"""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ldm_core.runtime.ownership import (
    AMBIGUOUS,
    FOREIGN,
    OWNED,
    Owner,
    Resource,
    classify,
)
from ldm_core.tests.test_orchestration import MockRuntime

UUID = "com.liferay.ldm.project.uuid"
PROJ = "com.liferay.ldm.project"
COMPOSE = "com.docker.compose.project"


def _labels(project, uuid):
    return {UUID: uuid, PROJ: project, COMPOSE: project}


class FakeDocker:
    """Containers and volumes, with labels, and the commands LDM issues."""

    def __init__(self):
        self.containers = {}
        self.volumes = {}
        self.removed_containers = []
        self.removed_volumes = []

    def add_project(self, name, uuid, db=True):
        labels = _labels(name, uuid)
        self.containers[name] = dict(labels)
        if db:
            self.containers[f"{name}-db"] = dict(labels)
        for suffix in ("data", "state", "db-db-data"):
            self.volumes[f"{name}-{suffix}"] = dict(labels)

    # -- evaluation -------------------------------------------------------
    @staticmethod
    def _matches(name, labels, flt, kind):
        key, _, value = flt.partition("=")
        if key == "name":
            subject = f"/{name}" if kind == "container" else name
            return re.search(value, subject) is not None or (
                kind == "container" and re.search(value, name) is not None
            )
        if key == "label":
            k, _, v = value.partition("=")
            return labels.get(k) == v if v else k in labels
        return False

    @staticmethod
    def _render(fmt, name, labels):
        out = fmt.replace("{{.Names}}", name).replace("{{.Name}}", name)
        out = out.replace("{{.ID}}", name)

        def label(m):
            return labels.get(m.group(1), "")

        return re.sub(r'\{\{\.Label "([^"]+)"\}\}', label, out)

    def _listing(self, store, kind, args):
        flt = args[args.index("--filter") + 1] if "--filter" in args else None
        fmt = args[args.index("--format") + 1] if "--format" in args else "{{.Name}}"
        lines = []
        for name, labels in store.items():
            if flt is None or self._matches(name, labels, flt, kind):
                lines.append(self._render(fmt, name, labels))
        return "\n".join(lines)

    def __call__(self, cmd, **kwargs):
        args = [str(a) for a in cmd]
        if "compose" in args:
            return ""  # the compose file is absent in these tests
        if "ps" in args:
            return self._listing(self.containers, "container", args)
        if "volume" in args and "ls" in args:
            return self._listing(self.volumes, "volume", args)
        if "volume" in args and "rm" in args:
            name = args[-1]
            self.volumes.pop(name, None)
            self.removed_volumes.append(name)
            return ""
        if "rm" in args and "-f" in args:
            for name in args[args.index("-f") + 1 :]:
                self.containers.pop(name, None)
                self.removed_containers.append(name)
            return ""
        return ""


class _Harness(MockRuntime):
    """The real cmd_down, real meta files, fake Docker."""

    def __init__(self, roots, docker):
        super().__init__()
        self._roots = roots
        self.run_command = docker  # type: ignore[method-assign,assignment]

    def read_meta(self, path, strict=False):
        meta = Path(path) / "meta"
        return json.loads(meta.read_text()) if meta.exists() else {}

    def detect_project_path(self, project_id=None, *a, **k):
        return self._roots.get(project_id)

    def find_dxp_roots(self, *a, **k):
        return [{"path": p} for p in self._roots.values()]


class TeardownSparesPrefixedProjects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        env = patch.dict(os.environ, {"LDM_HOME": str(base / ".ldm")})
        env.start()
        self.addCleanup(env.stop)
        home = patch("ldm_core.utils.get_actual_home", return_value=base)
        home.start()
        self.addCleanup(home.stop)

        self.roots = {}
        for name, uuid in (("demo", "uuid-demo"), ("demo-staging", "uuid-staging")):
            root = base / "projects" / name
            root.mkdir(parents=True)
            (root / "meta").write_text(
                json.dumps({"project_name": name, "container_name": name, "uuid": uuid})
            )
            self.roots[name] = root

        self.docker = FakeDocker()
        self.docker.add_project("demo", "uuid-demo")
        self.docker.add_project("demo-staging", "uuid-staging")
        self.manager = _Harness(self.roots, self.docker)

        ui = patch("ldm_core.runtime.orchestration.UI")
        self.ui = ui.start()
        self.addCleanup(ui.stop)
        self.ui.confirm.return_value = False

    def _staging(self, names):
        return [n for n in names if n.startswith("demo-staging")]

    def test_down_leaves_the_other_projects_containers(self):
        self.manager.cmd_down("demo")
        self.assertEqual(self._staging(self.docker.removed_containers), [])
        self.assertIn("demo-staging", self.docker.containers)
        self.assertIn("demo-staging-db", self.docker.containers)

    def test_down_still_removes_this_projects_containers(self):
        self.manager.cmd_down("demo")
        self.assertNotIn("demo", self.docker.containers)
        self.assertNotIn("demo-db", self.docker.containers)

    def test_volumes_teardown_leaves_the_other_projects_volumes(self):
        """`down --volumes` uses the same sweep as `--delete`, unconfirmed."""
        self.manager.cmd_down("demo", volumes=True)
        self.assertEqual(self._staging(self.docker.removed_volumes), [])
        for suffix in ("data", "state", "db-db-data"):
            self.assertIn(f"demo-staging-{suffix}", self.docker.volumes)
            self.assertNotIn(f"demo-{suffix}", self.docker.volumes)

    def test_unlabelled_name_only_volume_is_not_removed_under_yes(self):
        """A leftover named like this project, owned by no one provably."""
        self.docker.volumes["demo-old-data"] = {}
        self.manager.cmd_down("demo", volumes=True)
        self.assertIn("demo-old-data", self.docker.volumes)

    def test_unlabelled_derived_name_is_still_removed(self):
        """A pre-label volume with this project's exact derived name is ours."""
        self.docker.volumes["demo-data"] = {}
        self.manager.cmd_down("demo", volumes=True)
        self.assertNotIn("demo-data", self.docker.volumes)

    def test_a_volume_carrying_another_uuid_is_not_removed(self):
        """The name label alone used to be enough (union of filters)."""
        self.docker.volumes["demo-reused-data"] = {
            PROJ: "demo",
            UUID: "uuid-of-an-older-demo",
        }
        self.manager.cmd_down("demo", volumes=True)
        self.assertIn("demo-reused-data", self.docker.volumes)


class ClassifyPicksTheLongestOwner(unittest.TestCase):
    def setUp(self):
        self.demo = Owner(stem="demo", uuid="u1", aliases={"demo"})
        self.staging = Owner(stem="demo-staging", uuid="u2", aliases={"demo-staging"})
        self.staging_db = Owner(stem="demo-staging-db", aliases={"demo-staging-db"})

    def _c(self, name, kind="volume", **labels):
        return classify(
            Resource(name=name, **labels),
            kind,
            self.demo,
            [self.staging, self.staging_db],
        )

    def test_longest_registered_stem_wins(self):
        self.assertEqual(self._c("demo-staging-old"), FOREIGN)
        self.assertEqual(self._c("demo-staging-db-x"), FOREIGN)
        self.assertEqual(self._c("demo-old"), AMBIGUOUS)

    def test_unrelated_names_are_none(self):
        self.assertIsNone(self._c("demonstration-data"))
        self.assertIsNone(self._c("other-data"))

    def test_a_dot_is_not_a_wildcard(self):
        dotted = Owner(stem="a.b", aliases={"a.b"})
        verdict = classify(Resource(name="axb-data"), "volume", dotted, [])
        self.assertIsNone(verdict)

    def test_labels_decide_before_names(self):
        self.assertEqual(self._c("demo-staging-data", uuid="u1"), OWNED)
        self.assertEqual(self._c("demo-data", uuid="u2"), FOREIGN)
        self.assertEqual(self._c("anything", project="demo"), OWNED)
        self.assertEqual(
            self._c("demo-x", kind="container", compose_project="demo-staging"),
            FOREIGN,
        )


if __name__ == "__main__":
    unittest.main()
