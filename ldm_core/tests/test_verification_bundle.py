"""The verification bundle must contain what the suite actually needs (LDM-#1718).

`docs/TESTING.md` told a verifier to fetch one file:

    curl -fsSL ".../${LDM_REF}/scripts/verify_e2e_refactor.sh" -o verify_e2e_refactor.sh

The suite also needs `common/`, which carries the DXP activation key and the
Elasticsearch configuration. Without it LDM emits a **warning**, not a failure
(`handlers/config.py`), so the run completed, exited 0 and reported success --
having applied neither. Every assertion genuinely passed; they tested a smaller
system than the report claimed.

That is the family of defect LDM-#1662 fixed, one layer quieter: there a
*failed* run was reported as passed, here a *degraded* one is.

The bundle also fixes a second hazard. `LDM_REF` is derived from whichever
binary is on PATH, so the script could come from a different release than the
binary under test. Published per tag, the pairing is structural.

The tests below are mostly about **refusing to build** rather than about
building. A bundle that quietly omits `common/` would recreate the original
hole while looking like the fix for it, so absence is a hard error and that is
what most of this file pins.
"""

import importlib.util
import re
import shutil
import subprocess  # nosec B404
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

_REPO = Path(__file__).resolve().parent.parent.parent
_BUILDER = _REPO / "scripts" / "build_verification_bundle.py"


def _load():
    spec = importlib.util.spec_from_file_location("build_verification_bundle", _BUILDER)
    assert spec is not None and spec.loader is not None, f"cannot load {_BUILDER}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# What a Liferay activation key looks like to the detector: its root element.
_LICENCE = "<?xml version='1.0'?><license><owner>Verifier</owner></license>\n"


def _fake_repo(
    root: Path,
    *,
    with_common=True,
    with_ps1=True,
    with_harness=True,
    with_realism=True,
    with_published_domain=True,
):
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "verify_e2e_refactor.sh").write_text("#!/bin/bash\n")
    if with_ps1:
        (root / "scripts" / "verify_e2e_refactor.ps1").write_text("# ps1\n")
    if with_realism:
        # LDM-#2017: required, because both verify scripts shell out to it.
        (root / "scripts" / "check_cx_fixture_realism.py").write_text("# realism\n")
    if with_published_domain:
        # LDM-#2154: the same -- both halves shell out to it, so a bundle
        # without it fails a from-assets run on a missing file.
        (root / "scripts" / "check_published_dxp_domain.py").write_text("# domain\n")
        (root / "scripts" / "check_startup_phases.py").write_text("# phases\n")
        (root / "scripts" / "check_roundtrip_env_leak.py").write_text("# env leak\n")
        (root / "scripts" / "first_boot_fixtures.py").write_text("# first boot\n")
        (root / "scripts" / "fake_github_release.py").write_text("# fake release\n")
    if with_harness:
        (root / "scripts" / "fragment_override_harness.py").write_text("# harness\n")
    if with_common:
        common = root / "common"
        common.mkdir(exist_ok=True)
        (common / "activation-key-dxpdevelopment.xml").write_text(_LICENCE)
        (common / "elasticsearch8.config").write_text("a=b\n")
    return root


class BundleTestCase(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = _fake_repo(self.base / "repo")
        self.out = self.base / "out"

    def _build(self, tag="v9.9.9"):
        return self.mod.build(tag, self.out, root=self.repo)

    def _names(self, archive_path):
        with zipfile.ZipFile(archive_path) as archive:
            return set(archive.namelist())


class WhatItContains(BundleTestCase):
    def test_common_is_in_the_bundle(self):
        """The whole point: the folder the single-file curl never fetched."""
        names = self._names(self._build())

        self.assertTrue(
            any(n.startswith("common/") for n in names),
            "common/ is absent -- the bundle reproduces the hole it exists to close",
        )

    def test_a_local_activation_key_never_travels(self):
        """LDM-#2443: a developer's checkout has its key in `common/`, and
        `collect()` walks the filesystem, not git. A locally built bundle
        must not publish it."""
        names = self._names(self._build())

        self.assertFalse(any("activation-key" in n for n in names))
        self.assertIn("common/elasticsearch8.config", names)

    def test_a_licence_is_left_out_whatever_it_is_named(self):
        """`.gitignore` covers `activation-key-*.xml` only; detection is by
        content, as `ldm package` does it."""
        (self.repo / "common" / "my-dxp-key.xml").write_text(_LICENCE)
        (self.repo / "common" / "not-a-licence.xml").write_text("<beans/>\n")

        archive = self._build()
        names = self._names(archive)
        with zipfile.ZipFile(archive) as bundle:
            text = bundle.read("MANIFEST.txt").decode()

        self.assertNotIn("common/my-dxp-key.xml", names)
        self.assertIn("common/not-a-licence.xml", names)
        self.assertNotIn("my-dxp-key.xml", text)
        self.assertIn("NOT INCLUDED: the DXP activation key", text)

    def test_an_absent_activation_key_is_declared_not_glossed_over(self):
        """LDM-#1733: the manifest used to claim the key was in the bundle.

        It cannot be. `.gitignore` excludes `common/activation-key-*.xml` --
        correctly, it is licensed -- so no CI checkout has one to package, and
        every published bundle lacks it. The manifest asserted otherwise while
        listing its own contents, which showed no key, directly underneath.

        This passed before the fix because `collect()` walks the filesystem
        rather than git, and a developer's checkout HAS the key sitting there
        untracked. The test verified the developer's machine, not the artifact
        users download -- the precise shape the Behaviour Coverage Gate exists
        to catch.
        """
        repo = _fake_repo(self.base / "nokey")
        for stray in (repo / "common").glob("activation-key-*"):
            stray.unlink()

        with zipfile.ZipFile(self.mod.build("v9.9.9", self.out, root=repo)) as archive:
            text = archive.read("MANIFEST.txt").decode()

        self.assertIn("NOT INCLUDED", text)
        self.assertIn("activation-key", text)
        self.assertIn(
            "cp ",
            text,
            "saying it is missing is only half of it -- say how to supply one",
        )

    def test_both_script_halves_travel_together(self):
        """One bundle serves either platform, so the pair cannot drift."""
        names = self._names(self._build())

        self.assertIn("verify_e2e_refactor.sh", names)
        self.assertIn("verify_e2e_refactor.ps1", names)

    def test_the_scripts_are_at_the_top_level_beside_common(self):
        """LDM looks for `common/` beside the script, not under `scripts/`."""
        names = self._names(self._build())

        self.assertNotIn("scripts/verify_e2e_refactor.sh", names)
        self.assertIn("verify_e2e_refactor.sh", names)

    def test_the_manifest_names_the_tag(self):
        with zipfile.ZipFile(self._build("v2.22.0-pre.3")) as archive:
            manifest = archive.read("MANIFEST.txt").decode()

        self.assertIn("v2.22.0-pre.3", manifest)
        self.assertIn("common/", manifest)

    def test_checksums_cover_every_member(self):
        archive_path = self._build()
        with zipfile.ZipFile(archive_path) as archive:
            sums = archive.read("SHA256SUMS").decode()
            members = [
                n for n in archive.namelist() if n not in ("MANIFEST.txt", "SHA256SUMS")
            ]

        for member in members:
            self.assertIn(member, sums, f"{member} is unchecksummed")


class TabCompletionPicksTheSuite(BundleTestCase):
    """`verify_<TAB>` should reach the runnable suite (LDM-#1748).

    The bundle is unpacked into a directory the operator then types in, and
    while three files began `verify_` the completion stopped dead at that
    prefix -- one extra listing, every single time, before any useful keystroke.

    The Python harness was renamed out of the namespace rather than the suite
    renamed into a longer one: the harness is opt-in and currently cannot
    complete a run at all (LDM-#1729), so it is the one that should cost the
    keystrokes.

    This asserts the PROPERTY rather than the filenames, so adding
    `verify_something_else.sh` to the bundle fails here and the trade-off gets
    made deliberately instead of eroding.
    """

    def _verify_prefixed(self):
        names = self._names(self._build())
        return sorted(n for n in names if n.startswith("verify_") and "/" not in n)

    def test_completion_reaches_the_suite_name(self):
        names = self._verify_prefixed()
        self.assertTrue(names, "no verify_* entries at all")

        prefix = names[0]
        for name in names[1:]:
            while not name.startswith(prefix):
                prefix = prefix[:-1]

        self.assertEqual(
            prefix,
            "verify_e2e_refactor.",
            f"`verify_<TAB>` stops at {prefix!r}; only the platform halves of "
            "the suite should share that namespace",
        )

    def test_only_the_two_platform_halves_use_the_prefix(self):
        self.assertEqual(
            self._verify_prefixed(),
            ["verify_e2e_refactor.ps1", "verify_e2e_refactor.sh"],
        )

    def test_the_harness_is_still_shipped_under_its_new_name(self):
        """Renaming it must not quietly drop it from the bundle."""
        self.assertIn("fragment_override_harness.py", self._names(self._build()))


class WhatItRefusesToBuild(BundleTestCase):
    """Absence must be loud. A quiet omission is the original defect."""

    def test_a_missing_common_is_a_hard_error(self):
        repo = _fake_repo(self.base / "nocommon", with_common=False)

        with self.assertRaises(FileNotFoundError) as ctx:
            self.mod.build("v9.9.9", self.out, root=repo)

        self.assertIn("common/", str(ctx.exception))

    def test_an_empty_common_is_also_an_error(self):
        """Present-but-empty is the same outcome for the verifier."""
        repo = _fake_repo(self.base / "emptycommon", with_common=False)
        (repo / "common").mkdir()

        with self.assertRaises(FileNotFoundError):
            self.mod.build("v9.9.9", self.out, root=repo)

    def test_a_missing_script_half_is_an_error(self):
        """A bundle serving only one platform is worse than no bundle."""
        repo = _fake_repo(self.base / "nops1", with_ps1=False)

        with self.assertRaises(FileNotFoundError) as ctx:
            self.mod.build("v9.9.9", self.out, root=repo)

        self.assertIn("verify_e2e_refactor.ps1", str(ctx.exception))

    def test_a_missing_harness_is_an_error(self):
        """LDM-#2610: first_boot_fixtures.py imports the harness's builders, so
        a bundle without it fails the round trip on an ImportError."""
        repo = _fake_repo(self.base / "noharness", with_harness=False)

        with self.assertRaises(FileNotFoundError) as ctx:
            self.mod.build("v9.9.9", self.out, root=repo)

        self.assertIn("fragment_override_harness.py", str(ctx.exception))


class TheRealRepositoryBuilds(unittest.TestCase):
    """Against the actual tree, not a fixture -- the fixture could drift."""

    def test_it_builds_and_carries_the_real_common(self):
        mod = _load()
        with TemporaryDirectory() as tmp:
            archive_path = mod.build("v0.0.0-test", Path(tmp))
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()

        self.assertTrue(any(n.startswith("common/") for n in names))
        self.assertIn("verify_e2e_refactor.sh", names)
        self.assertIn("verify_e2e_refactor.ps1", names)

    def test_the_manifest_never_claims_a_key_it_does_not_carry(self):
        """Against the real tree, whichever way this machine happens to be set
        up: the manifest and the contents must agree."""
        mod = _load()
        with TemporaryDirectory() as tmp:
            with zipfile.ZipFile(mod.build("v0.0.0-test", Path(tmp))) as archive:
                names = archive.namelist()
                text = archive.read("MANIFEST.txt").decode()

        has_key = any("activation-key" in n for n in names)
        self.assertEqual(
            has_key,
            "NOT INCLUDED: the DXP activation key" not in text,
            "the manifest and the bundle contents disagree about the key",
        )


class EveryHelperTheScriptsInvokeIsBundled(unittest.TestCase):
    """The bundle must carry what the verify scripts SHELL OUT TO (LDM-#2017).

    `REQUIRED_FILES` listed the two verify scripts and nothing else, so when
    LDM-#1975 moved the client-extension realism checks into a shared
    `scripts/check_cx_fixture_realism.py`, the bundle stopped being
    self-contained and nothing said so.

    In a checkout all three files sit in `scripts/`, so
    `${E2E_SCRIPT_DIR}/check_cx_fixture_realism.py` resolves. From an
    unzipped bundle only the listed members exist, and it does not. CI could
    never catch it -- CI runs the verify script from the repository, and only
    a from-assets run, which is what a verifier actually does, reaches the
    packaged layout. `v2.26.0-pre.9` and `-pre.10` both shipped unverifiable.

    So this derives the requirement from the scripts rather than trusting the
    tuple. A hand-maintained list drifts the moment someone adds a helper --
    that is precisely what happened -- and a derived one cannot.
    """

    #: How each half names a sibling helper.
    #:   bash: "${E2E_SCRIPT_DIR}/name.py" or "$E2E_SCRIPT_DIR/name.py"
    #:   ps1:  (Join-Path $PSScriptRoot "name.py")
    _PATTERNS = (
        re.compile(r"\$\{?E2E_SCRIPT_DIR\}?/([A-Za-z0-9_]+\.py)"),
        re.compile(r"Join-Path\s+\$PSScriptRoot\s+[\"']([A-Za-z0-9_]+\.py)[\"']"),
    )

    def _referenced_helpers(self):
        found = set()
        for name in ("verify_e2e_refactor.sh", "verify_e2e_refactor.ps1"):
            text = (_REPO / "scripts" / name).read_text(encoding="utf-8")
            for pattern in self._PATTERNS:
                found.update(pattern.findall(text))
        return found

    def test_the_scripts_do_reference_at_least_one_helper(self):
        """Guards the guard: a regex that matches nothing passes vacuously.

        If both patterns stopped matching -- a rename, a change of idiom --
        the assertion below would hold against an empty set and report that
        every helper is bundled while checking none.
        """
        self.assertTrue(
            self._referenced_helpers(),
            "no helper references were found in either verify script; the "
            "patterns have drifted and the bundling check is now vacuous",
        )

    def test_every_helper_the_verify_scripts_invoke_is_bundled(self):
        mod = _load()
        with TemporaryDirectory() as tmp:
            with zipfile.ZipFile(mod.build("v0.0.0-test", Path(tmp))) as archive:
                names = set(archive.namelist())

        missing = sorted(h for h in self._referenced_helpers() if h not in names)
        self.assertEqual(
            missing,
            [],
            f"the verify scripts shell out to {missing}, which the bundle does "
            "not carry -- a from-assets run will fail on a missing file while "
            "CI, running from a checkout, passes",
        )


class TheReleaseWorkflowPublishesIt(unittest.TestCase):
    """A bundle nobody ships is the same as no bundle."""

    def _ci(self):
        root = Path(__file__).resolve().parent.parent.parent
        return (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def test_the_release_job_builds_it(self):
        self.assertIn("build_verification_bundle.py", self._ci())

    def test_the_release_job_publishes_it(self):
        self.assertIn("verification-bundle.zip", self._ci())

    def test_it_is_built_before_the_checksums_that_cover_it(self):
        """Built after, and checksums.txt would not include it."""
        text = self._ci()
        build_at = text.index("build_verification_bundle.py")
        sums_at = text.index("sha256sum ldm-linux")

        self.assertLess(
            build_at,
            sums_at,
            "the bundle is built after the checksums, so it is unchecksummed",
        )
        # LDM-#1735: this used to assert the exact adjacency
        # `verification-bundle.zip ../compatibility.json`, which broke the
        # moment another asset was added between them -- pinning the argument
        # ORDER rather than the property that matters. What matters is that
        # the bundle is on the checksum line at all.
        sums_line = next(
            line for line in text.splitlines() if "sha256sum ldm-linux" in line
        )
        self.assertIn("verification-bundle.zip", sums_line)


class ChecksumsVerifyAsPublished(unittest.TestCase):
    """LDM-#2611: `sha256sum -c checksums.txt` passes in a folder of assets.

    Runs the release job's real "Generate Checksums" script against dummy
    files laid out as CI has them (binaries in bin-temp/, compatibility.json
    at the root), then checks the result the way a user does: every asset
    downloaded into one flat folder.
    """

    def _step_script(self):
        root = Path(__file__).resolve().parent.parent.parent
        ci = yaml.safe_load(
            (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        for job in ci["jobs"].values():
            for step in job.get("steps", []):
                if step.get("name") == "Generate Checksums":
                    return step["run"]
        raise AssertionError("no 'Generate Checksums' step in ci.yml")

    def test_every_line_verifies_in_a_flat_download_folder(self):
        if not shutil.which("sha256sum"):
            self.skipTest("sha256sum is not available")
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            bin_temp = workspace / "bin-temp"
            bin_temp.mkdir(parents=True)
            for name in (
                "ldm-linux",
                "ldm-macos-arm64",
                "ldm-macos-x86_64",
                "ldm-windows.exe",
                "ldm-macos-arm64.tar.gz",
                "ldm-macos-x86_64.tar.gz",
                "ldm-linux-x86_64.tar.gz",
                "ldm-linux-aarch64.tar.gz",
                "ldm-windows.zip",
                "install.sh",
                "install.ps1",
                "verification-bundle.zip",
                "install_verification.sh",
                "install_verification.ps1",
            ):
                (bin_temp / name).write_text(name, encoding="utf-8")
            (workspace / "compatibility.json").write_text("{}", encoding="utf-8")

            subprocess.run(
                ["bash", "-e", "-c", self._step_script()],
                cwd=workspace,
                check=True,
            )

            downloads = Path(tmp) / "downloads"
            downloads.mkdir()
            for f in bin_temp.iterdir():
                shutil.copy(f, downloads / f.name)
            shutil.copy(workspace / "compatibility.json", downloads)

            names = [
                line.split(None, 1)[1].strip()
                for line in (downloads / "checksums.txt").read_text().splitlines()
            ]
            self.assertIn("compatibility.json", names)
            for name in names:
                self.assertNotIn("/", name, f"{name} is not a published asset name")
            result = subprocess.run(
                ["sha256sum", "-c", "checksums.txt"],
                cwd=downloads,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
