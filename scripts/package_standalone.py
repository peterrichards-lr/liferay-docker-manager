#!/usr/bin/env python3
"""Build LDM's self-contained macOS/Linux archives (LDM-#2714, #2537).

Each archive unpacks to one `ldm/` folder, meant to live at `~/liferay/ldm/`:

    ldm/
      bin/ldm            POSIX sh launcher (follows symlinks to find the folder)
      python/            a python-build-standalone CPython, LDM installed into
                         its own site-packages
      BUILD.json         target, interpreter and LDM version

The running process is `ldm/python/bin/python3`, inside the folder, and
nothing is unpacked at run time -- unlike the shiv zipapps, which ran on the
system python3 and unpacked to `~/.shiv/ldm_<hash>/`.

Every target is built on Linux. The interpreter is a download, and the
packages are installed for the target platform with
`pip --platform --only-binary=:all:`, exactly as the macOS zipapps have been
cross-packaged since LDM-#2686. So no macOS runner is needed to publish a
release.

The interpreter is pinned by release, version and SHA-256 below. Bump all
three together, from that release's own SHA256SUMS, and prefer a release at
least two weeks old.

Usage:
    python3 scripts/package_standalone.py --target linux-x86_64 --out dist
    python3 scripts/package_standalone.py --target all --out dist
"""

from __future__ import annotations

import argparse
import compileall
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PBS_RELEASE = "20261124"
PBS_PYTHON = "3.13.18"
PBS_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/"
    "{release}/cpython-{python}+{release}-{triple}-install_only_stripped.tar.gz"
)

# The archive's top-level folder. The installer unpacks it into ~/liferay/.
ROOT_NAME = "ldm"


@dataclass(frozen=True)
class Target:
    name: str  # also the asset suffix: ldm-<name>.tar.gz
    triple: str  # python-build-standalone target triple
    sha256: str  # of the interpreter tarball, from PBS_RELEASE's SHA256SUMS
    pip_platforms: tuple[str, ...]  # `pip --platform` tags, most specific first


TARGETS = {
    t.name: t
    for t in (
        Target(
            "macos-arm64",
            "aarch64-apple-darwin",
            "296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967",  # pragma: allowlist secret - pinned SHA-256
            ("macosx_11_0_arm64",),
        ),
        Target(
            "macos-x86_64",
            "x86_64-apple-darwin",
            "bb16e167ec9e38368118ce3e43ba2c7852fea2cdba16e1852555a8997747f78a",  # pragma: allowlist secret - pinned SHA-256
            ("macosx_11_0_x86_64",),
        ),
        Target(
            "linux-x86_64",
            "x86_64-unknown-linux-gnu",
            "b56ceb4fc1d8f0c49b7bd4dc91cd176bad7b86a88b9fc509bae6b10b3ee36692",  # pragma: allowlist secret - pinned SHA-256
            ("manylinux_2_17_x86_64", "manylinux2014_x86_64"),
        ),
        Target(
            "linux-aarch64",
            "aarch64-unknown-linux-gnu",
            "300d388cef58ff23f101e1a41512dc51db9adae136b138c61af9ae1b1d9703a7",  # pragma: allowlist secret - pinned SHA-256
            ("manylinux_2_17_aarch64", "manylinux2014_aarch64"),
        ),
    )
}

# `-I`: the user's PYTHONPATH, PYTHONHOME and user site-packages must not reach
# LDM's interpreter -- the same isolation a frozen binary has. The folder is
# found from the launcher's own path, following symlinks, so a link such as
# ~/.local/bin/ldm -> ~/liferay/ldm/bin/ldm works.
LAUNCHER = """#!/bin/sh
# LDM launcher (LDM-#2714). Runs LDM on the interpreter bundled beside it.
self="$0"
case "$self" in */*) ;; *) self="$(command -v -- "$self")" ;; esac
while [ -L "$self" ]; do
    link="$(readlink -- "$self")"
    case "$link" in
        /*) self="$link" ;;
        *) self="$(dirname -- "$self")/$link" ;;
    esac
done
root="$(cd -- "$(dirname -- "$self")/.." && pwd -P)"
exec "$root/python/bin/python3" -I -m ldm_core "$@"
"""


# Parts of the interpreter LDM never loads, removed to keep the archive small.
# LDM's tray uses pystray/Pillow, not Tk. pip is left out on purpose: the
# bundled interpreter is LDM's, not a Python for the user to install into.
PRUNE = (
    "include",
    "lib/python{mm}/ensurepip",
    "lib/python{mm}/idlelib",
    "lib/python{mm}/tkinter",
    "lib/python{mm}/turtledemo",
    "lib/python{mm}/test",
    "lib/python{mm}/site-packages/pip",
    "lib/python{mm}/site-packages/pip-*.dist-info",
    "lib/python{mm}/lib-dynload/_tkinter*",
    "lib/tcl*",
    "lib/tk*",
    "lib/itcl*",
    "lib/thread*",
    "lib/libtcl*",
    "lib/libtk*",
)


def prune(python_dir: Path) -> None:
    mm = ".".join(PBS_PYTHON.split(".")[:2])
    for pattern in PRUNE:
        for path in python_dir.glob(pattern.format(mm=mm)):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()


def site_packages(python_dir: Path) -> Path:
    major_minor = ".".join(PBS_PYTHON.split(".")[:2])
    return python_dir / "lib" / f"python{major_minor}" / "site-packages"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_interpreter(target: Target, cache: Path) -> Path:
    """The pinned interpreter tarball, downloaded once and checked every time."""
    url = PBS_URL.format(release=PBS_RELEASE, python=PBS_PYTHON, triple=target.triple)
    dest = cache / url.rsplit("/", 1)[1]
    if not dest.exists():
        cache.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url, timeout=300) as resp, part.open("wb") as fh:  # nosec B310 - fixed https URL
            shutil.copyfileobj(resp, fh)
        part.rename(dest)
    actual = sha256_of(dest)
    if actual != target.sha256:
        dest.unlink()
        raise SystemExit(
            f"{dest.name}: SHA-256 {actual} does not match the pinned "
            f"{target.sha256}. Refusing to package it."
        )
    return dest


def unpack_interpreter(tarball: Path, root: Path) -> Path:
    """Unpack the interpreter as root/python (its archive's own top folder)."""
    with tarfile.open(tarball) as tar:
        # Not ldm_core.utils.safe_extract: this runs before LDM's dependencies
        # are installed. The "tar" filter refuses any member that would land
        # outside `root` (absolute paths, `..`, links pointing out), and the
        # tarball is hash-checked against a pin before it gets here. It keeps
        # the interpreter's own symlinks (bin/python3 -> python3.13).
        tar.extractall(root, filter="tar")  # nosec B202  # nosemgrep: enforce-safe-extract
    python_dir = root / "python"
    if not (python_dir / "bin" / "python3").exists():
        raise SystemExit(f"{tarball.name} has no python/bin/python3")
    return python_dir


def build_ldm_wheel(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # nosec B603 - fixed argv
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(out), str(REPO)],
        check=True,
    )
    (wheel,) = out.glob("liferay_docker_manager-*.whl")
    return wheel


# Packages LDM needs only on macOS, named explicitly. LDM and pystray declare
# them behind `sys_platform == "darwin"`, and pip evaluates such markers
# against the interpreter RUNNING pip -- the Linux build host -- not against
# `--platform`. So they were silently skipped, and v2.28.0-pre.2's tray failed
# on macOS: pystray's backend needs PyObjC (Quartz, Cocoa). FSEvents is LDM's
# own darwin dependency (pyproject.toml), dropped the same way.
DARWIN_ONLY = (
    "pyobjc-framework-Quartz",
    "pyobjc-framework-Cocoa",
    "pyobjc-framework-FSEvents",
)


def pip_install_argv(target: Target, dest: Path, wheel: Path) -> list[str]:
    argv = [
        sys.executable, "-m", "pip", "install",
        "--no-compile", "--no-warn-script-location",
        "--only-binary=:all:",
        "--implementation", "cp",
        "--python-version", ".".join(PBS_PYTHON.split(".")[:2]),
        "--target", str(dest),
    ]  # fmt: skip
    for platform in target.pip_platforms:
        argv += ["--platform", platform]
    extra = DARWIN_ONLY if target.name.startswith("macos") else ()
    return [*argv, "-r", str(REPO / "requirements.txt"), *extra, str(wheel)]


def write_launcher(root: Path) -> Path:
    launcher = root / "bin" / "ldm"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(LAUNCHER, encoding="utf-8", newline="\n")
    launcher.chmod(0o755)
    return launcher


def ldm_version() -> str:
    for line in (REPO / "ldm_core" / "constants.py").read_text().splitlines():
        if line.startswith("VERSION = "):
            return line.split('"')[1]
    raise SystemExit("VERSION not found in ldm_core/constants.py")


def write_archive(root: Path, out: Path) -> Path:
    """tar.gz of `root`, named ldm/ inside, keeping modes and symlinks."""

    def normalise(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        tar.add(root, arcname=ROOT_NAME, filter=normalise)
    return out


def build(target: Target, out_dir: Path, cache: Path, wheel: Path) -> Path:
    with tempfile.TemporaryDirectory(prefix=f"ldm-{target.name}-") as tmp:
        root = Path(tmp) / ROOT_NAME
        root.mkdir()
        python_dir = unpack_interpreter(fetch_interpreter(target, cache), root)
        prune(python_dir)
        dest = site_packages(python_dir)
        subprocess.run(pip_install_argv(target, dest, wheel), check=True)  # nosec B603
        # Bytecode from this 3.13 host is valid for the bundled 3.13. Hash
        # based, so it never goes stale against unpacked mtimes.
        compileall.compile_dir(
            dest,
            quiet=1,
            workers=0,
            invalidation_mode=compileall.py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
        write_launcher(root)
        (root / "BUILD.json").write_text(
            json.dumps(
                {
                    "ldm": ldm_version(),
                    "target": target.name,
                    "python": PBS_PYTHON,
                    "python_build_standalone": PBS_RELEASE,
                },
                indent=2,
            )
            + "\n"
        )
        return write_archive(root, out_dir / f"ldm-{target.name}.tar.gz")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", required=True, choices=[*sorted(TARGETS), "all"])
    parser.add_argument("--out", type=Path, default=REPO / "dist")
    parser.add_argument(
        "--cache", type=Path, default=Path(tempfile.gettempdir()) / "ldm-pbs-cache"
    )
    args = parser.parse_args(argv)

    if sys.version_info[:2] != tuple(int(p) for p in PBS_PYTHON.split(".")[:2]):
        parser.error(
            f"run this with Python {'.'.join(PBS_PYTHON.split('.')[:2])}: the "
            "bytecode it compiles must match the bundled interpreter"
        )

    targets = list(TARGETS.values()) if args.target == "all" else [TARGETS[args.target]]
    if sys.platform == "darwin" and any(t.name.startswith("linux") for t in targets):
        # The Linux interpreter's terminfo database has names that differ only
        # in case, which a case-insensitive macOS volume turns into symlink
        # loops. CI builds every target on Linux.
        parser.error("build the linux-* targets on Linux (CI does)")
    with tempfile.TemporaryDirectory(prefix="ldm-wheel-") as wheel_dir:
        wheel = build_ldm_wheel(Path(wheel_dir))
        for target in targets:
            archive = build(target, args.out, args.cache, wheel)
            print(f"{archive}  {sha256_of(archive)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
