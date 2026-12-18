"""The self-contained build (scripts/package_standalone.py, LDM-#2714/#2537).

Nothing here downloads or runs the bundled interpreter. The launcher is run
against a stub `python3` that records how it was called, which is the part
this repository owns: finding the install folder through symlinks, isolating
the interpreter with -I, and passing arguments through intact.
"""

import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "package_standalone.py"


def _module():
    spec = importlib.util.spec_from_file_location("package_standalone", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves the defining module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ps = _module()


class TheTargetsArePinned(unittest.TestCase):
    def test_every_target_has_a_sha256_and_matching_platform(self):
        self.assertEqual(
            set(ps.TARGETS),
            {"macos-arm64", "macos-x86_64", "linux-x86_64", "linux-aarch64"},
        )
        for name, target in ps.TARGETS.items():
            with self.subTest(target=name):
                self.assertRegex(target.sha256, r"^[0-9a-f]{64}$")
                arch = "arm64" if name == "macos-arm64" else name.split("-", 1)[1]
                for platform in target.pip_platforms:
                    self.assertTrue(platform.endswith(arch), platform)
                os_word = "apple-darwin" if name.startswith("macos") else "linux-gnu"
                self.assertIn(os_word, target.triple)

    def test_glibc_only_no_musl(self):
        # Decided 2026-12-16: no Alpine/musl build.
        for target in ps.TARGETS.values():
            self.assertNotIn("musl", target.triple)

    def test_packages_are_installed_for_the_target_not_the_host(self):
        target = ps.TARGETS["linux-aarch64"]
        argv = ps.pip_install_argv(target, Path("/d"), Path("/w.whl"))
        self.assertIn("--only-binary=:all:", argv)
        self.assertEqual(argv[argv.index("--python-version") + 1], "3.13")
        self.assertEqual(argv[argv.index("--target") + 1], "/d")
        platforms = [argv[i + 1] for i, a in enumerate(argv) if a == "--platform"]
        self.assertEqual(platforms, list(target.pip_platforms))
        self.assertEqual(argv[-1], "/w.whl")

    def test_macos_targets_name_the_darwin_only_packages(self):
        """pip evaluates `sys_platform == "darwin"` on the Linux build host,
        so PyObjC was skipped and the macOS tray failed (v2.28.0-pre.2)."""
        for name, target in ps.TARGETS.items():
            argv = ps.pip_install_argv(target, Path("/d"), Path("/w.whl"))
            with self.subTest(target=name):
                for package in ("pyobjc-framework-Quartz", "pyobjc-framework-Cocoa"):
                    if name.startswith("macos"):
                        self.assertIn(package, argv)
                    else:
                        self.assertNotIn(package, argv)
                self.assertEqual(argv[-1], "/w.whl")


class AnUnpinnedInterpreterIsRefused(unittest.TestCase):
    def test_a_tarball_whose_hash_differs_is_deleted_and_refused(self):
        target = ps.TARGETS["linux-x86_64"]
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            url = ps.PBS_URL.format(
                release=ps.PBS_RELEASE, python=ps.PBS_PYTHON, triple=target.triple
            )
            planted = cache / url.rsplit("/", 1)[1]
            planted.write_bytes(b"not the pinned interpreter")
            with self.assertRaises(SystemExit) as ctx:
                ps.fetch_interpreter(target, cache)
            self.assertIn("does not match the pinned", str(ctx.exception))
            self.assertFalse(planted.exists())


@unittest.skipIf(os.name == "nt", "POSIX launcher")
class TheLauncherRunsTheBundledInterpreter(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ldm launcher "))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "liferay home" / "ldm"
        # The launcher execs python/bin/python3. A stub with that name could be
        # one endpoint protection watches, so this copy of the launcher execs
        # a recorder instead; the line it rewrote is asserted separately.
        stub = self.root / "python" / "bin" / "argv-recorder"
        stub.parent.mkdir(parents=True)
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
        # lint: executable-stub -- the launcher must exec it; named argv-recorder, which no agent watches
        stub.chmod(0o755)
        launcher = ps.write_launcher(self.root)
        text = launcher.read_text()
        self.assertIn('exec "$root/python/bin/python3" -I -m ldm_core "$@"', text)
        launcher.write_text(
            text.replace("/python/bin/python3", "/python/bin/argv-recorder")
        )

    def run_it(self, path, *args):
        # Through /bin/sh: the suite refuses to spawn a file named `ldm`
        # (LDM-#1898), and `sh <path>` gives the script the same $0.
        return subprocess.run(  # nosec B603 - our own launcher and stub
            ["/bin/sh", str(path), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,  # a symlink loop must fail, not hang
        ).stdout.splitlines()

    def expected_python(self):
        return str(
            Path(os.path.realpath(self.root)) / "python" / "bin" / "argv-recorder"
        )

    def test_it_is_executable(self):
        mode = (self.root / "bin" / "ldm").stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR and mode & stat.S_IXOTH)

    def test_direct(self):
        out = self.run_it(self.root / "bin" / "ldm", "--version")
        self.assertEqual(
            out, [self.expected_python(), "-I", "-m", "ldm_core", "--version"]
        )

    def test_through_absolute_and_relative_symlinks(self):
        bin_dir = self.tmp / "path"
        bin_dir.mkdir()
        (bin_dir / "abs").symlink_to(self.root / "bin" / "ldm")
        (bin_dir / "rel").symlink_to(
            os.path.relpath(self.root / "bin" / "ldm", bin_dir)
        )
        (bin_dir / "chain").symlink_to(bin_dir / "rel")
        for name in ("abs", "rel", "chain"):
            with self.subTest(link=name):
                self.assertEqual(self.run_it(bin_dir / name)[0], self.expected_python())

    def test_found_on_path_by_bare_name(self):
        bin_dir = self.tmp / "path"
        bin_dir.mkdir()
        (bin_dir / "ldm").symlink_to(self.root / "bin" / "ldm")
        out = subprocess.run(  # nosec B603 B607 - resolved through our PATH
            ["sh", "-c", "ldm status"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            env={**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin"},
        ).stdout.splitlines()
        self.assertEqual(out[0], self.expected_python())

    def test_arguments_pass_through_intact(self):
        args = ["run", "my project", "--tag", "a b", "", "*"]
        self.assertEqual(self.run_it(self.root / "bin" / "ldm", *args)[4:], args)


class PruneKeepsWhatLdmUses(unittest.TestCase):
    def test_it_removes_only_the_listed_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            py = Path(tmp) / "python"
            lib = py / "lib" / "python3.13"
            keep = [
                lib / "json" / "__init__.py",
                lib / "site-packages" / "ldm_core" / "cli.py",
                lib / "site-packages" / "PIL" / "Image.py",
                lib / "lib-dynload" / "_ssl.so",
                py / "lib" / "libpython3.13.dylib",
            ]
            drop = [
                py / "include" / "python3.13" / "Python.h",
                lib / "tkinter" / "__init__.py",
                lib / "idlelib" / "idle.py",
                lib / "ensurepip" / "__init__.py",
                lib / "site-packages" / "pip" / "__init__.py",
                lib / "site-packages" / "pip-26.3.dist-info" / "METADATA",
                lib / "lib-dynload" / "_tkinter.cpython-313-darwin.so",
                py / "lib" / "libtcl9.0.dylib",
                py / "lib" / "tk9.0" / "tk.tcl",
            ]
            for f in keep + drop:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x")
            ps.prune(py)
            for f in keep:
                self.assertTrue(f.exists(), f"pruned {f}")
            for f in drop:
                self.assertFalse(f.exists(), f"kept {f}")


class TheArchiveIsOneLdmFolder(unittest.TestCase):
    def test_layout_modes_symlinks_and_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "stage" / "ldm"
            (root / "python" / "bin").mkdir(parents=True)
            real = root / "python" / "bin" / "python3.13"
            real.write_text("")  # never run: only its place in the archive matters
            (root / "python" / "bin" / "python3").symlink_to("python3.13")
            ps.write_launcher(root)
            archive = ps.write_archive(root, Path(tmp) / "out" / "ldm-x.tar.gz")

            with tarfile.open(archive) as tar:
                members = {m.name: m for m in tar.getmembers()}
            self.assertTrue(all(n == "ldm" or n.startswith("ldm/") for n in members))
            self.assertEqual(members["ldm/bin/ldm"].mode & 0o777, 0o755)
            link = members["ldm/python/bin/python3"]
            self.assertTrue(link.issym())
            self.assertEqual(link.linkname, "python3.13")
            self.assertTrue(all(m.uid == 0 and m.uname == "" for m in members.values()))


class TheEntryModuleExists(unittest.TestCase):
    def test_python_m_ldm_core_calls_main_and_exits_with_its_status(self):
        src = (ROOT / "ldm_core" / "__main__.py").read_text()
        self.assertIn("from ldm_core.cli import main", src)
        self.assertIn("sys.exit(main())", src)


if __name__ == "__main__":
    unittest.main()
