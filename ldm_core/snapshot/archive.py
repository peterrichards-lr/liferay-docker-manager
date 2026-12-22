import errno
import json
import os
import re
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ldm_core.handlers.license import is_licence_xml
from ldm_core.runtime import container_hostname
from ldm_core.runtime.portal_patches import package_patch_set
from ldm_core.runtime.portal_workarounds import is_ldm_bundle
from ldm_core.snapshot.package_kind import PACKAGE_KIND_KEY, STATELESS
from ldm_core.ui import UI
from ldm_core.utils import get_actual_home, safe_extract
from ldm_core.workspace.metadata import folder_cx_is_service
from ldm_core.workspace.site_initializers import (
    DEFERRED_DEPLOY_DIRNAME,
    DEFERRED_DIRNAME,
    deferred_dir,
    should_defer_zip,
)

# LDM-#1579: the directory/pattern pairs that define what a project ships, as
# paths relative to the project root.
#
# The snapshot generator globs a project on disk; the importer reads member
# names out of a package's files.tar.gz, before anything is extracted. Stating
# the sets once means those two views cannot disagree about what a package
# contains -- disagreement between two scans is exactly what LDM-#1568 was.
#
# "themes" is deliberately absent from the module sources. `modules_list` below
# iterates ["modules", "deploy", "themes"], but setup_paths() defines no
# "themes" key, so `paths.get("themes")` is always None and that branch has
# never matched anything. Mirrored here as it actually behaves, not as it reads.
CLIENT_EXTENSION_SOURCES = (
    ("osgi/client-extensions", "*.zip"),
    ("deploy", "*.zip"),
    ("client-extensions", "*.zip"),
    ("client-extensions", "*/dist/*.zip"),
)

# LDM-#1942: ONE declaration, in ONE vocabulary.
#
# There used to be two hand-maintained tuples here -- `_RECLAIM_PATH_KEYS`,
# holding keys into `setup_paths`, and `_ARCHIVE_DIR_NAMES`, holding directory
# names under the project root. The strings looked alike and were not:
# `client-extensions` is a valid DIRECTORY NAME and an invalid PATH KEY (the
# two client-extension trees are keyed `cx` and `ce_dir`), so the same string
# was correct in one list and a silent miss in the other. `paths.get(key)`
# returns None for a wrong key and for an absent directory alike, so the miss
# had no warning, no error and no log line -- it simply never fired.
#
# Two changes remove the class of bug rather than guarding it:
#
#   * Every tree is named by its `setup_paths` KEY and nothing else. There is
#     no second vocabulary to get wrong.
#   * The archive name is DERIVED -- `paths[key].relative_to(paths["root"])` --
#     so it cannot disagree with the path it names. `ce_dir` yields
#     `client-extensions`, `cx` yields `osgi/client-extensions`.
#
# What this deliberately does NOT remove is the POLICY: whether a tree is
# archived, and whether it is reclaimed for the container (uid 1000, `777`) or
# for the host (the invoking uid, `755`). No code can derive "should this be
# chowned". The registry makes that choice impossible to state against a tree
# that does not exist, which is the defect -- not impossible to make.
#
# `test_snapshot_reclaim_keys.py` fails if any key here is absent from
# `setup_paths`, and indexing is `paths[key]`, never `paths.get(key)`: a wrong
# key must raise rather than quietly do nothing.


#: Reclaim for the CONTAINER -- uid 1000, mode 777. LDM-#1134: the container
#: writes here as uid 1000 and the host must read it back; `755` would make
#: the host's own `deploy/` read-only to it afterwards.
RECLAIM_CONTAINER = "container"

#: Reclaim for the HOST -- the invoking uid, mode 755. LDM-388: these back the
#: named volumes, staged on the host and hydrated on restore, and `777` broke
#: Elasticsearch on restore.
RECLAIM_HOST = "host"


@dataclass(frozen=True)
class ProjectTree:
    """One tree under the project root, declared once.

    `key` is a `setup_paths` key. It is the only identifier -- the archive
    name is derived from the resolved path, so there is no second string.
    """

    key: str
    reclaim: str | None = None


PROJECT_TREES: tuple[ProjectTree, ...] = (
    ProjectTree("files", reclaim=RECLAIM_CONTAINER),
    ProjectTree("deploy", reclaim=RECLAIM_CONTAINER),
    ProjectTree("configs", reclaim=RECLAIM_CONTAINER),
    ProjectTree("data", reclaim=RECLAIM_HOST),
    ProjectTree("logs", reclaim=RECLAIM_CONTAINER),
    ProjectTree("modules", reclaim=RECLAIM_CONTAINER),
    # LDM-#1941: `marketplace` joined late. It was not a bind mount until
    # LDM-#1918 restored it, so nothing containerised had ever written there.
    # Once mounted, Liferay creates `osgi/marketplace/override` as uid 1000 and
    # the archive -- which adds the whole `osgi` tree as one entry -- failed
    # that entry outright, so `ldm snapshot` produced no backup at all on
    # native Linux. Pre-creating the directory does not help: `override` is
    # created by the container at runtime, not by Docker at mount time.
    ProjectTree("marketplace", reclaim=RECLAIM_CONTAINER),
    ProjectTree("state", reclaim=RECLAIM_HOST),
)

# The archive list stays DIRECTORY NAMES and is deliberately NOT derived from
# the registry above. Measured, the two vocabularies do not merely contain
# different strings -- they contain the SAME string meaning different places:
#
#     archive entry "configs"  ->  <root>/configs
#     path key      "configs"  ->  <root>/osgi/configs
#
# Deriving the archive from path keys would therefore have archived
# `osgi/configs` (already inside the `osgi` entry) and silently stopped
# archiving `<root>/configs` -- a backup quietly losing a directory, which is
# the worst possible outcome for this file. `.ldm` has no path key at all.
#
# So this is two lists on purpose. What made LDM-#1942 a bug was not their
# existence, it was that a wrong entry in the reclaim list failed SILENTLY;
# that is fixed above by indexing rather than `.get()`. Anyone tempted to
# harmonise these should read `test_snapshot_reclaim_keys.py` first.
_ARCHIVE_DIR_NAMES: tuple[str, ...] = (
    "files",
    "scripts",
    "osgi",
    "data",
    "deploy",
    "routes",
    "client-extensions",
    "configs",
    # LDM-#2444: patched portal JARs and their `.jar.json` sidecars. Without
    # them a package of a patched project boots stock `osgi/portal` JARs
    # against a database built with the patched ones, and nothing says so.
    "portal-patches",
    ".ldm",
)

#: LDM-#2444: the patch JARs a payload ships, for `ldm package` to list.
PORTAL_PATCH_SOURCES = (("portal-patches", "*.jar"),)

# LDM-#2493: what `ldm package --stateless` puts in files.tar.gz. Assets only --
# what a vanilla instance needs to behave like the project -- and nothing the
# project's Liferay wrote at runtime: no `data/`, no `osgi/state`, no `logs/`,
# no generated `files/`, no `snapshots/`, no search backup. Paths are relative
# to the project root, which is the layout every files.tar.gz has, so LDM
# v2.26.x `--samples` (which copies the extracted member over the project)
# still reads a stateless pack correctly. One file is deliberately stored at a
# different project path than it was found at: a site initializer, which goes
# to `.ldm/deferred-client-extensions/` so that copy defers it too.
#
# Whole trees. `osgi/modules` goes through `_omit_ldm_bundles` like the
# snapshot's `osgi` entry. Publisher material is filtered afterwards by
# `write_redistributable_payload`, exactly as for a stateful package.
#
# Three trees are not added whole -- see `write_stateless_payload`:
# `osgi/client-extensions` loses its site initializers to
# `.ldm/deferred-client-extensions`, and `client-extensions` ships only the
# descriptors of an extension that is not a container.
STATELESS_TREES: tuple[str, ...] = (
    "deploy",
    "configs",
    "osgi/configs",
    "osgi/client-extensions",
    "osgi/modules",
    "scripts",
    "portal-patches",
    # The expanded client extensions -- each `<name>/` with its Dockerfile,
    # LCP.json and config -- are what `ldm run` builds microservice sidecars
    # from; the zips alone start nothing outside Liferay.
    "client-extensions",
    # Site-initializer zips, held back until the portal is healthy. See
    # `_stateless_site_initializers`.
    f".ldm/{DEFERRED_DIRNAME}",
)

#: The members of a non-container client extension that LDM reads. Everything
#: that describes one is read from these and nothing else:
#: `_scan_extension_folder_metadata` (yaml, LCP.json, config json),
#: `_scan_for_expected_deployables` (yaml).
#:
#: Not the Dockerfile (LDM-#2534). Only a container needs one, and a container
#: ships whole. An LDM that predates the shared `cx_is_service` rule keys on
#: the Dockerfile alone -- `ldm run --samples` in v2.26.x copies a stateless
#: payload straight over a project -- so a Dockerfile left in a slimmed static
#: extension would have it build `COPY static/` from a folder without one.
CX_DESCRIPTOR_PATTERNS = (
    "client-extension.y*ml",
    "LCP.json",
    "*client-extension-config.json",
)

# Single files.
STATELESS_GLOBS: tuple[tuple[str, str], ...] = (
    ("files", "portal-ext.properties"),
    (".ldm", "fragment-overrides.json"),
)


def _stateless_site_initializers(root):
    """The site-initializer zips a stateless package ships, by name.

    LDM-#1779: a site initializer present in `osgi/client-extensions/` when a
    portal first starts against an empty database fails silently -- and a
    stateless package is, by definition, imported onto an empty database.
    `ldm import` holds one back in `.ldm/deferred-client-extensions/` and
    `_wait_for_ready` deploys it once the portal is healthy (every LDM since
    v2.23.0). So the package puts it there: wherever the payload is extracted
    or copied, the zip is never in `osgi/client-extensions/` at first boot.

    That covers the readers that do not defer anything themselves: `ldm run
    --samples`, which copies the extracted payload over the project -- in this
    LDM and in v2.26.x, which predates stateless packages -- and the stateless
    import.

    Both sources: a zip `ldm link` already parked there (it is not deployed
    until `ldm wait` succeeds, and was being left out of the package), and one
    in `osgi/client-extensions/` after it was deployed. The parked copy wins:
    it is the one `_wait_for_ready` would deploy over the other.
    """
    root = Path(root)
    chosen: dict[str, Path] = {}
    cx_dir = root / "osgi" / "client-extensions"
    if cx_dir.is_dir():
        for zip_path in sorted(cx_dir.glob("*.zip")):
            # LDM-#2614: batch extensions are parked with them.
            if zip_path.is_file() and should_defer_zip(zip_path):
                chosen[zip_path.name] = zip_path
    parked = deferred_dir(root)
    if parked.is_dir():
        for zip_path in sorted(parked.glob("*.zip")):
            if zip_path.is_file():
                chosen[zip_path.name] = zip_path
    return chosen


def _is_container_cx(folder):
    """True unless `folder` is a client extension known not to be a container.

    LDM-#2534: the same rule `_process_existing_cx_folders` applies, from the
    same function, so a folder slimmed here is one the importer never builds.
    A copy of the rule lived here and treated every static extension as a
    container, because Liferay's build gives each a Dockerfile. Anything the
    rule cannot read is a container, so it ships whole -- shipping too much
    costs bytes, shipping too little loses the build context.
    """
    try:
        return folder_cx_is_service(folder)
    except OSError:
        return True


def _descriptor_only_cx_dirs(root, shipped_zips):
    """Expanded client extensions shipped as their descriptors alone.

    `ldm link` expands every client extension into `client-extensions/<stem>/`
    and moves the zip to `osgi/client-extensions/`, so a package carrying both
    trees carried each extension twice: a site initializer's images doubled
    the package. Only a container needs its expanded tree, as a build context.
    For any other extension LDM reads nothing from that directory but its
    descriptors (`CX_DESCRIPTOR_PATTERNS`) -- to list it, to forward its
    environment, and to find the zip whose OAuth URLs it rewrites for the
    consumer's host -- so those are what ships.

    Only when the extension's own zip ships beside it, so the package still
    holds everything it held. A directory with no descriptor is not one LDM
    recognises as an extension, so it is left alone.
    """
    root = Path(root)
    slim: set[str] = set()
    ce_dir = root / "client-extensions"
    if not ce_dir.is_dir():
        return slim
    for folder in sorted(ce_dir.iterdir()):
        if not folder.is_dir() or f"{folder.name}.zip" not in shipped_zips:
            continue
        has_descriptor = any(
            next(folder.glob(p), None) is not None for p in CX_DESCRIPTOR_PATTERNS
        )
        if has_descriptor and not _is_container_cx(folder):
            slim.add(folder.name)
    return slim


def _keep_descriptors_only(slim):
    """Tar filter: within `client-extensions/<name>/` for each name in `slim`,
    keep the directory and its top-level descriptors, drop everything else."""

    def _filter(tarinfo):
        parts = PurePosixPath(tarinfo.name).parts
        if len(parts) < 3 or parts[0] != "client-extensions" or parts[1] not in slim:
            return tarinfo
        if len(parts) == 3 and tarinfo.isfile():
            name = parts[2]
            if any(PurePosixPath(name).match(p) for p in CX_DESCRIPTOR_PATTERNS):
                return tarinfo
        return None

    return _filter


#: LDM-#2609: Windows' classic path limit. MAX_PATH is 260 including the
#: terminating NUL, so 259 characters is the longest path that works without
#: long-path support.
WINDOWS_MAX_PATH = 259


def _windows_long_paths_enabled():
    """True/False from the registry, or None when it cannot be read."""
    try:
        import importlib

        # Imported by name: a Windows-only module mypy cannot type on the
        # other platforms it runs on.
        winreg = importlib.import_module("winreg")

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "LongPathsEnabled")
        return value == 1
    except Exception:
        return None


def _longest_member_path(target_root, members):
    longest = ""
    for m in members:
        if m.isfile():
            full = str(Path(target_root) / m.name)
            if len(full) > len(longest):
                longest = full
    return longest


def refuse_paths_too_long_for_windows(target_root, members, platform=None):
    """Refuse a restore whose files cannot be written on this Windows host.

    LDM-#2609. A package's deepest member plus the directory it lands in
    (`ldm quickstart` and `ldm import` use the current directory) can pass
    MAX_PATH. Without long-path support that file is not written, and before
    `fail_if_members_missing` nothing said so. Allowed through when the
    registry says long paths are on; the post-extract check still catches a
    process that cannot use them.
    """
    platform = platform or sys.platform
    if platform != "win32":
        return
    longest = _longest_member_path(target_root, members)
    if len(longest) <= WINDOWS_MAX_PATH:
        return
    if _windows_long_paths_enabled() is True:
        return
    UI.die(
        f"This package has a file whose path would be {len(longest)} characters "
        f"here, over Windows' {WINDOWS_MAX_PATH}-character limit, so it could "
        "not be written.",
        details=f"Deepest file: {longest}",
        tip=(
            "Restore it into a shorter directory (for example C:\\ldm), or enable "
            "long paths: set HKLM\\SYSTEM\\CurrentControlSet\\Control\\FileSystem"
            "\\LongPathsEnabled to 1 (Group Policy: 'Enable Win32 long paths') "
            "and run the command again."
        ),
    )


def fail_if_members_missing(target_root, members):
    """Fail the restore when a file in the archive was not written. LDM-#2609."""
    if os.environ.get("LDM_DRY_RUN", "").lower() == "true":
        return
    target_root = Path(target_root)
    missing = [
        m.name for m in members if m.isfile() and not (target_root / m.name).exists()
    ]
    if not missing:
        return
    shown = ", ".join(missing[:10]) + (
        f" and {len(missing) - 10} more" if len(missing) > 10 else ""
    )
    longest = max(len(str(target_root / name)) for name in missing)
    tip = None
    if sys.platform == "win32" and longest > WINDOWS_MAX_PATH:
        tip = (
            f"The longest is {longest} characters, over Windows' "
            f"{WINDOWS_MAX_PATH}-character limit. Restore into a shorter "
            "directory, or enable Win32 long paths."
        )
    UI.die(
        f"The restore did not write {len(missing)} file(s) from the archive.",
        details=f"Missing: {shown}",
        tip=tip,
    )


def _add_parked_fragment_collections(tar, root):
    """LDM-#2619: ship a fragment collection parked for a first boot that has
    not happened in its own place, `deploy/`. The consumer's run parks it
    again; an older LDM deploys it as it always did. Returns the names."""
    parked = Path(root) / ".ldm" / DEFERRED_DEPLOY_DIRNAME
    if not parked.is_dir():
        return []
    added = []
    for f in sorted(parked.glob("*.zip")):
        if f.is_file() and not (Path(root) / "deploy" / f.name).exists():
            tar.add(f, arcname=f"deploy/{f.name}")
            added.append(f"deploy/{f.name}")
    return added


def write_stateless_payload(root, dst):
    """Writes files.tar.gz `dst` holding only the project's assets. LDM-#2493.

    Returns the archive names added, sorted. An absent tree is skipped; an
    unreadable one raises, because a package silently missing a tree it was
    meant to carry is the LDM-#1429 failure in another form.
    """
    root = Path(root)
    added: list[str] = []
    initializers = _stateless_site_initializers(root)
    cx_dir = root / "osgi" / "client-extensions"
    shipped_zips = set(initializers)
    if cx_dir.is_dir():
        shipped_zips.update(p.name for p in cx_dir.glob("*.zip") if p.is_file())
    slim = _descriptor_only_cx_dirs(root, shipped_zips)
    deferred_tree = f".ldm/{DEFERRED_DIRNAME}"

    def _osgi_cx_filter(tarinfo):
        rel = PurePosixPath(tarinfo.name)
        if (
            tarinfo.isfile()
            and rel.parent == PurePosixPath("osgi/client-extensions")
            and rel.name in initializers
        ):
            return None
        return _omit_ldm_bundles(tarinfo)

    with tarfile.open(dst, "w:gz") as tar:
        for rel in STATELESS_TREES:
            if rel == deferred_tree:
                for name, zip_path in sorted(initializers.items()):
                    tar.add(zip_path, arcname=f"{deferred_tree}/{name}")
                if initializers:
                    UI.detail(
                        "Adding site initializer(s) to package, held back until "
                        "the portal is ready: " + ", ".join(sorted(initializers))
                    )
                    added.append(rel)
                continue
            src = root / rel
            if src.is_dir():
                UI.detail(f"Adding {rel} to package...")
                if rel == "osgi/client-extensions":
                    tar.add(src, arcname=rel, filter=_osgi_cx_filter)
                elif rel == "client-extensions":
                    tar.add(src, arcname=rel, filter=_keep_descriptors_only(slim))
                else:
                    tar.add(src, arcname=rel, filter=_omit_ldm_bundles)
                added.append(rel)
        added.extend(_add_parked_fragment_collections(tar, root))
        for directory, pattern in STATELESS_GLOBS:
            base = root / directory
            if not base.is_dir():
                continue
            for f in sorted(base.glob(pattern)):
                if f.is_file():
                    arcname = f.relative_to(root).as_posix()
                    tar.add(f, arcname=arcname)
                    added.append(arcname)
    return sorted(added)


def trees_to_reclaim(policy: str) -> tuple["ProjectTree", ...]:
    """Every tree declared for one reclaim policy."""
    return tuple(t for t in PROJECT_TREES if t.reclaim == policy)


def _resolve_tree(paths, tree: "ProjectTree"):
    """The tree's path, or None with a WARNING saying the key is not real.

    LDM-#1942 was a reclaim entry that never fired because `paths.get(key)`
    cannot tell a wrong key from an absent directory. The obvious remedy --
    index with `paths[key]` so a bad key raises -- was tried and is WRONG
    here: this loop runs inside a broad `except Exception`, so the raise is
    swallowed and aborts the whole loop, silently reclaiming NOTHING. That
    trades one quiet entry for every quiet entry.

    The defect was the silence, not the tolerance. So the lookup stays
    tolerant and stops being silent, and `test_snapshot_reclaim_keys.py`
    fails the build if a declared key is not real.
    """
    target = paths.get(tree.key)
    if target is None:
        UI.warning(
            f"Permission reclaim skipped: '{tree.key}' is not a project path "
            f"key, so nothing was reclaimed for it (LDM-#1942)."
        )
    return target


OSGI_MODULE_SOURCES = (
    ("osgi/modules", "*.jar"),
    ("osgi/modules", "*.war"),
    ("deploy", "*.jar"),
    ("deploy", "*.war"),
)


def _omit_ldm_bundles(tarinfo):
    """Tar filter dropping LDM's own workaround jars from osgi/modules.

    LDM-#2359: `ldm run` places them there, so archiving the `osgi` tree as one
    entry carried them into every snapshot and, through `ldm package`, every
    `.ldmp`. The next `ldm run` installs the right variant for its own tag.
    """
    rel = PurePosixPath(tarinfo.name)
    if (
        tarinfo.isfile()
        and rel.parent == PurePosixPath("osgi/modules")
        and is_ldm_bundle(rel.name)
    ):
        return None
    return tarinfo


# LDM-#2443, LDM-#2446: what a snapshot keeps for its own project but a
# package must not hand to whoever imports it. Applied only when `ldm package`
# builds the .ldmp: a local snapshot stays complete, so a licensed project
# restores licensed.
OMITTED_LICENCE = "licence"
OMITTED_ROUTES = "routes"
OMITTED_MARKETPLACE = "marketplace"

_LICENCE_XML_DIRS = (PurePosixPath("deploy"), PurePosixPath("osgi/modules"))


def _is_licence_xml(data: bytes) -> bool:
    """The gate LicenseService._parse_license_xml applies before parsing."""
    return is_licence_xml(data)


def publisher_only_reason(tar, member, include_marketplace=False):  # noqa: PLR0911
    """Why `member` of a files.tar.gz belongs to the publisher, or None.

    - `routes/`: the OAuth client credentials and DXP host the publisher's
      Liferay wrote for its client extensions (LDM-#2446). The consumer's
      Liferay writes its own on first boot.
    - `data/license/`, and licence XMLs in `deploy/` or `osgi/modules/`: DXP
      and Marketplace activation keys (LDM-#2443).
    - `*.lpkg` in `deploy/` or `osgi/marketplace/`: licensed Marketplace
      products, unless the publisher opts in with --include-marketplace.

    Each applies under `files/` too. The project's `files/` is mounted at
    `/mnt/liferay/files` and copied over `/opt/liferay` when the container
    starts, so `files/deploy/key.xml` delivers the key exactly as
    `deploy/key.xml` does (LDM-#2443).
    """
    rel = PurePosixPath(member.name.lstrip("./"))
    if rel.parts[:1] == ("files",):
        rel = PurePosixPath(*rel.parts[1:])
    if not rel.parts:
        return None
    if rel.parts[0] == "routes":
        return OMITTED_ROUTES
    if rel.parts[:2] == ("data", "license"):
        return OMITTED_LICENCE
    if not member.isfile():
        return None
    suffix = rel.suffix.lower()
    if suffix == ".lpkg" and not include_marketplace:
        if rel.parent == PurePosixPath("deploy") or rel.parts[:2] == (
            "osgi",
            "marketplace",
        ):
            return OMITTED_MARKETPLACE
    if suffix == ".xml" and rel.parent in _LICENCE_XML_DIRS:
        handle = tar.extractfile(member)
        if handle is not None and _is_licence_xml(handle.read()):
            return OMITTED_LICENCE
    return None


def find_publisher_material(payload, include_marketplace=False):
    """Every file in a files.tar.gz that belongs to the publisher, as
    (name, reason) pairs. Directory entries are not listed."""
    found = []
    with tarfile.open(payload, "r:gz") as tar:
        for member in tar.getmembers():
            reason = publisher_only_reason(tar, member, include_marketplace)
            if reason and member.isfile():
                found.append((member.name.lstrip("./"), reason))
    return found


def write_redistributable_payload(src, dst, include_marketplace=False):
    """Copies files.tar.gz `src` to `dst` without the publisher's material.
    Returns what it left out, as (name, reason) pairs."""
    omitted = []
    with tarfile.open(src, "r:gz") as tin, tarfile.open(dst, "w:gz") as tout:
        for member in tin.getmembers():
            reason = publisher_only_reason(tin, member, include_marketplace)
            if reason:
                if member.isfile():
                    omitted.append((member.name.lstrip("./"), reason))
                continue
            data = tin.extractfile(member) if member.isfile() else None
            tout.addfile(member, data)
    return omitted


def describe_publisher_material(found):
    """One line per reason, naming the files, for the package and import
    messages."""
    labels = {
        OMITTED_LICENCE: "licence keys",
        OMITTED_MARKETPLACE: "Marketplace products",
        OMITTED_ROUTES: "client-extension routes (OAuth credentials, DXP host)",
    }
    lines = []
    for reason in (OMITTED_LICENCE, OMITTED_MARKETPLACE, OMITTED_ROUTES):
        names = sorted(n for n, r in found if r == reason)
        if not names:
            continue
        if reason == OMITTED_ROUTES:
            lines.append(f"{labels[reason]}: routes/ ({len(names)} files)")
        else:
            lines.append(f"{labels[reason]}: {', '.join(names)}")
    return lines


# LDM-#2443: `scripts/` ships, deliberately -- it is part of how the project
# behaves -- but it is mounted at `/mnt/liferay/scripts` in whoever imports the
# package, so a script that writes a licence or routes would hand over what the
# filter above leaves out. `ldm package` names every script and flags those.
_SCRIPT_CONCERN = re.compile(rb"licen[cs]e|routes", re.IGNORECASE)


def describe_shipped_scripts(payload):
    """Every file under `scripts/` in files.tar.gz `payload`, as
    (name, flagged) pairs. `flagged` is True when its content mentions a
    licence or routes. Informational: nothing is left out."""
    shipped = []
    with tarfile.open(payload, "r:gz") as tar:
        for member in tar.getmembers():
            rel = PurePosixPath(member.name.lstrip("./"))
            if not member.isfile() or rel.parts[:1] != ("scripts",):
                continue
            handle = tar.extractfile(member)
            data = handle.read() if handle is not None else b""
            shipped.append((rel.as_posix(), bool(_SCRIPT_CONCERN.search(data))))
    return sorted(shipped)


def describe_shipped_portal_patches(payload, recorded):
    """One line per patch JAR in files.tar.gz `payload`, for `ldm package`.

    LDM-#2444. Read from the payload rather than the meta, so the list is what
    the package actually ships; `recorded` (the meta's `portal_patches`)
    supplies the release each was introduced against.
    """
    with tarfile.open(payload, "r:gz") as tar:
        names = scan_member_names(tar.getnames(), PORTAL_PATCH_SOURCES)
    by_name = {e.get("name"): e for e in recorded or [] if isinstance(e, dict)}
    lines = []
    for name in names:
        entry = by_name.get(name) or {}
        introduced = entry.get("introduced_in")
        line = f"{name}: introduced in {introduced or 'an unrecorded release'}"
        if entry.get("max_version"):
            line += f", max_version {entry['max_version']}"
        lines.append(line)
    return lines


def scan_member_names(names, sources):
    """Bare filenames among `names` matching any (directory, pattern) source.

    `names` are POSIX-relative paths as stored in a package's files.tar.gz.

    Matching is anchored at the package root. PurePosixPath.match() alone is
    right-anchored, so "vendor/deploy/x.zip" would satisfy "deploy/*.zip";
    comparing segment counts first rejects that. Returns sorted, de-duplicated
    bare names, matching what _scan_client_extension_archives() produces for
    the same tree.
    """
    found: set[str] = set()
    for raw in names:
        name = str(raw).lstrip("./")
        if not name:
            continue
        rel = PurePosixPath(name)
        for directory, pattern in sources:
            full = f"{directory}/{pattern}"
            if len(rel.parts) == len(PurePosixPath(full).parts) and rel.match(full):
                found.add(rel.name)
                break
    return sorted(found)


def _scan_client_extension_archives(paths):
    """Every client-extension archive this project ships, as bare filenames.

    LDM-#1568: the single source of truth for both `includes_client_extensions`
    and `client_extensions` in a snapshot manifest. They previously scanned
    different directory sets, so a package could claim to include extensions
    and list none -- and the import side had no way to tell that apart from a
    project that genuinely has none.

    Order is stable (sorted) so a manifest does not churn between snapshots of
    an unchanged project, and duplicates are collapsed: the same archive can
    legitimately appear both in a build directory and staged for deploy.
    """
    found: set[str] = set()
    candidates = [
        (paths.get("cx"), "*.zip"),
        (paths.get("deploy"), "*.zip"),
        (paths.get("ce_dir"), "*.zip"),
        (paths.get("ce_dir"), "*/dist/*.zip"),
    ]
    for dir_path, pattern in candidates:
        if not dir_path or not dir_path.exists() or not dir_path.is_dir():
            continue
        try:
            found.update(f.name for f in dir_path.glob(pattern))
        except Exception:
            # A single unreadable directory must not lose the others.
            pass
    return sorted(found)


class ArchiveSnapshotService:
    def __init__(self, facade):
        self.facade = facade
        self.manager = facade.manager
        self.args = facade.manager.args

    def _create_archive(self, paths, snap_dir, search_snapshot_name):  # noqa: C901
        self.manager.verify_runtime_environment(paths)

        try:
            from ldm_core.utils import reclaim_volume_permissions

            UI.detail("Reclaiming project permissions before snapshot...")
            # LDM-388 / LDM-#1507: the two loops below differ deliberately.
            #
            # Bind-mounted project dirs are chowned to 1000:1000 -- the uid the
            # Liferay container's Tomcat/Equinox runs as -- so the container is
            # still able to write them after the snapshot. That leaves the host
            # user (501 on macOS, 1001 on CI) outside both owner and group, and
            # the host user is the one that has to read every file back to add
            # it to the tarball below. `777` is what lets both sides in; `750`
            # would hand LDM a snapshot of files it cannot open, and `755`
            # would make the host's own `deploy/` read-only to it afterwards.
            #
            # `data`/`state` take the opposite treatment (host uid, `755`) --
            # see the comment on that loop.
            # LDM-#1942: the list now lives at module level as
            # `_RECLAIM_PATH_KEYS`, beside the archive list it kept drifting
            # from. The comments that were inside it follow.
            # LDM-#1941: `marketplace` joined this list late. It was not a
            # bind mount until LDM-#1918 restored it (`ac1210db`), so
            # nothing containerised had ever written there and there was
            # never anything the host user could not read back. Once
            # mounted, Liferay creates `osgi/marketplace/override` as uid
            # 1000 and the archive below -- which adds the whole `osgi`
            # tree as one entry -- failed that entry outright, so
            # `ldm snapshot` produced no backup at all on native Linux.
            # Pre-creating the directory (the LDM-#1134 remedy for `logs`
            # and `routes`) does not help: `override` is created by the
            # container at runtime, not by Docker at mount time.
            for tree in trees_to_reclaim(RECLAIM_CONTAINER):
                target = _resolve_tree(paths, tree)
                if target is not None and target.exists():
                    reclaim_volume_permissions(
                        target, uid="1000", gid="1000", chmod_val="777"
                    )
            # LDM-388: host uid and `755`, deliberately *not* `777`. These are
            # the trees that back the named volumes (`data`, `state`) -- staged
            # on the host and hydrated into the volume on restore -- and per
            # LDM-388 giving them `777` broke Elasticsearch on restore.
            #
            # NOTE (LDM-#1507): the loop is not gated on named-volume mode, so
            # in bind-mount mode it also narrows a `data`/`state` pair that
            # containers do mount directly. The pre-boot reclaim in
            # `BaseHandler` and the sidecar `chmod` in `pipelines/run.py`
            # re-widen them before the next boot, which is why this has never
            # surfaced. Not changed here: LDM-388's restore failure is the
            # better-evidenced of the two.
            # LDM-#2688: native Windows has no uid/gid, and `os.getuid` raised
            # AttributeError here on every snapshot ("module 'os' has no
            # attribute 'getuid'"). There is nothing to reclaim there.
            for tree in trees_to_reclaim(RECLAIM_HOST) if hasattr(os, "getuid") else []:
                target = _resolve_tree(paths, tree)
                if target is not None and target.exists():
                    reclaim_volume_permissions(
                        target,
                        uid=str(os.getuid()),
                        gid=str(os.getgid()),
                        chmod_val="755",
                    )
        except Exception as e:
            UI.debug(f"Failed to reclaim permissions: {e}")

        from ldm_core.utils import safe_mkdir

        safe_mkdir(snap_dir, parents=True, exist_ok=True)
        files_tar = snap_dir / "files.tar.gz"

        # LDM-#1429: a snapshot that skipped its payload is not a snapshot.
        # Previously every OSError here was caught, labelled "permission error"
        # and skipped past. On a full Docker disk that produced five warnings
        # naming the wrong cause, an archive containing essentially nothing, and
        # a "Database dump completed." success line -- the user would hold a
        # .tar.gz they believe is a backup and which cannot restore anything.
        skipped: list[tuple[str, str]] = []
        out_of_space = False

        # LDM-#2564: the archived OSGi state records the image that built it,
        # so a restore -- or a seed made from this snapshot -- can tell.
        from ldm_core.snapshot import osgi_state as _osgi_state

        _osgi_state.record_for_project(self.manager, paths)

        with tarfile.open(files_tar, "w:gz") as tar:
            for f in _ARCHIVE_DIR_NAMES:
                f_path = paths["root"] / f
                if f_path.exists():
                    if not self._add_to_archive(tar, f_path, f, skipped):
                        out_of_space = True
                        break

            osgi_state = paths.get("state")
            if osgi_state and osgi_state.exists() and osgi_state.is_dir():
                try:
                    tar_names = [m.name for m in tar.getmembers()]
                    if "osgi/state" not in tar_names:
                        UI.detail("Adding missing osgi/state to archive...")
                        tar.add(osgi_state, arcname="osgi/state")
                except Exception:
                    pass

            # LDM-#2608: `.ldm` is in _ARCHIVE_DIR_NAMES, so the walk above
            # normally carries this file already. Adding it again wrote a
            # second member of the same name into every stateful package.
            # Kept as a fallback for when that walk skipped `.ldm`.
            fragment_overrides = paths["root"] / ".ldm" / "fragment-overrides.json"
            if fragment_overrides.exists() and (
                ".ldm/fragment-overrides.json" not in tar.getnames()
            ):
                try:
                    UI.detail("Adding .ldm/fragment-overrides.json to archive...")
                    tar.add(fragment_overrides, arcname=".ldm/fragment-overrides.json")
                except Exception as e:
                    UI.warning(
                        f"Skipping .ldm/fragment-overrides.json due to error: {e}"
                    )

            if search_snapshot_name:
                es_infra_backup = (
                    get_actual_home() / ".ldm" / "infra" / "search" / "backup"
                )
                if es_infra_backup.exists():
                    from ldm_core.utils import reclaim_volume_permissions

                    # LDM-#1507: `777` required. This is the shared
                    # `liferay-search-global` snapshot repository, written by
                    # the uid-1000 Elasticsearch container; the host user has
                    # to read every file to add it to the tarball. The chown
                    # here hands ownership to the host, so anything narrower
                    # than world-writable locks ES out of its own `path.repo`
                    # for the *next* snapshot (LDM-#645, `6861e26e`).
                    reclaim_volume_permissions(es_infra_backup, chmod_val="777")
                    tar.add(es_infra_backup, arcname="search_backup")

        # LDM-#1429: refuse to hand back an archive that is missing content.
        # Done after the `with` closes, so the tarball is finalised before it is
        # removed -- and removed it must be, or a truncated .tar.gz is left on
        # disk looking exactly like a usable snapshot.
        self._fail_incomplete_archive(files_tar, skipped, out_of_space)

        return files_tar

    @staticmethod
    def _add_to_archive(tar, f_path, name, skipped):
        """Adds one entry, recording why if it could not (LDM-#1429).

        Returns False when the disk is full, which is not a "skip": every
        remaining write fails the same way, slowly.

        The causes are separated deliberately. `PermissionError` is a subclass
        of `OSError`, so the previous combined handler asserted "permission
        error" for every OS-level failure -- ENOSPC, a stale mount, an I/O error
        -- and sent the user to chmod when the fix was disk space.
        """
        try:
            UI.detail(f"Adding {name} to archive...")
            if name == "osgi":
                # LDM-#2359: the one tree LDM writes its own bundle into.
                tar.add(f_path, arcname=name, filter=_omit_ldm_bundles)
            else:
                tar.add(f_path, arcname=name)
            return True
        except PermissionError as e:
            # The original case, and the only one that message was right about.
            UI.warning(f"Skipping {name} due to permission error: {e}")
            skipped.append((name, f"permission error: {e}"))
            return True
        except OSError as e:
            if e.errno == errno.ENOSPC:
                UI.warning(f"Cannot add {name}: no space left on device.")
                skipped.append((name, "no space left on device"))
                return False
            UI.warning(f"Skipping {name}: {e}")
            skipped.append((name, str(e)))
            return True

    @staticmethod
    def _fail_incomplete_archive(files_tar, skipped, out_of_space):
        """Refuses to hand back an archive missing content (LDM-#1429).

        Called after the tarfile context closes, so the file is finalised before
        it is removed -- and removed it must be, or a truncated .tar.gz is left
        on disk looking exactly like a usable snapshot.

        Exit 3 per the contract in .agents/skills/ldm-architecture: a full disk
        during a backup is an Infrastructure/Data error, not a validation one.

        No-ops when nothing was skipped, so the caller stays a single call.
        """
        if not skipped:
            return

        missing = "\n".join(f"  - {name}: {why}" for name, why in skipped)
        try:
            files_tar.unlink()
        except OSError:
            pass

        if out_of_space:
            UI.die(
                "Snapshot failed: the disk filled up while writing the archive.",
                details=f"Could not add:\n{missing}",
                tip=(
                    "Free up space and re-run. Docker's disk is usually the one "
                    "that matters, not the host's -- check it with "
                    "'docker system df', and reclaim with 'ldm prune'."
                ),
                exit_code=3,
            )
        UI.die(
            "Snapshot failed: content could not be added to the archive.",
            details=f"Could not add:\n{missing}",
            tip=(
                "The archive was removed rather than left incomplete: a snapshot "
                "missing these cannot restore the project. Resolve the errors "
                "above and re-run."
            ),
            exit_code=3,
        )

    def _extract_snapshot_archive(self, files_tar, paths, meta_defaults=None):  # noqa: C901, PLR0912, PLR0915
        """Extracts a snapshot tarball into the project root with security checks.

        `meta_defaults` fills in what the project's own metadata lacks when its
        volumes are hydrated -- a seed restores before a new project's meta is
        written (LDM-#2764).
        """
        # Ensure paths is a dictionary for subscripting
        if not isinstance(paths, dict):
            paths = self.manager.setup_paths(paths)

        # Guardrail: Active Git Repository Source Tree Overwrite Protection (Issue #1126)
        target_root = paths["root"].resolve()
        is_git_repo = (target_root / ".git").exists()
        has_meta = bool(self.manager.read_meta(target_root))
        force = bool(getattr(self.manager.args, "force", False))

        if is_git_repo and not has_meta and not force:
            if getattr(self.manager, "non_interactive", False):
                UI.die(
                    f"Refusing to extract snapshot over active git repository '{target_root}' without LDM project metadata.\n"
                    f"Use --force to override this safety guard or specify a dedicated project path."
                )
            else:
                UI.warning(
                    f"Target directory '{target_root}' is a git repository root without LDM project metadata."
                )
                if not UI.ask(
                    "Extracting this snapshot will overwrite source files in your working repository. Proceed?",
                    default="n",
                ):
                    UI.die("Snapshot restore cancelled by user.")

        import shutil

        try:
            free_space = shutil.disk_usage(target_root).free
            archive_size = Path(files_tar).stat().st_size
            if free_space < archive_size * 1.5:
                free_mb = round(free_space / (1024 * 1024), 2)
                required_mb = round((archive_size * 1.5) / (1024 * 1024), 2)
                UI.die(
                    f"Insufficient disk space on target partition to safely extract backup. "
                    f"Required: {required_mb} MB (1.5x archive size), Available: {free_mb} MB."
                )
        except OSError as e:
            UI.warning(f"Could not verify available disk space: {e}")

        no_osgi = getattr(self.manager.args, "no_osgi_seed", False)

        with tarfile.open(files_tar, "r:gz") as tar:
            from ldm_core.utils import is_safe_path

            # 1. Extract standard project files
            target_root = paths["root"].resolve()
            members = []
            for m in tar.getmembers():
                if m.name.startswith("search_backup"):
                    continue

                # OSGi State Handling: Only extract if not opted-out
                if m.name.startswith("osgi/state") and no_osgi:
                    continue

                # Security: Validate path to prevent Zip Slip / Path Traversal
                is_link = m.issym() or m.islnk()
                if not is_safe_path(target_root, m.name, is_link, m.linkname):
                    UI.error(f"Security: Skipping unsafe member: {m.name}")
                    continue

                member_path = (target_root / m.name).resolve()
                # Pre-emptively remove file to avoid PermissionError (Errno 13) during overwrite
                if member_path.exists() and not member_path.is_dir():
                    try:
                        member_path.unlink()
                    except Exception:
                        pass

                members.append(m)

            # LDM-#2609: refused before anything is written, not discovered
            # afterwards in a half-restored project.
            refuse_paths_too_long_for_windows(target_root, members)
            tar.errorlevel = (
                0  # Robustness: suppress non-fatal OSErrors (like copystat failures)
            )
            safe_extract(tar, target_root, members=members)
            # LDM-#2609: errorlevel 0 also swallows a failed file WRITE --
            # tarfile logs it at debug level and carries on -- so a member
            # that could not be created (MAX_PATH on Windows, among others)
            # vanished while the restore reported success. Check the result.
            fail_if_members_missing(target_root, members)

            # 2. Extract search_backup if present
            has_search = any(
                m.name.startswith("search_backup") for m in tar.getmembers()
            )
            if has_search:
                es_infra_backup = (
                    get_actual_home() / ".ldm" / "infra" / "search" / "backup"
                )
                from ldm_core.utils import safe_mkdir

                safe_mkdir(es_infra_backup, parents=True, exist_ok=True)
                es_infra_root = es_infra_backup.resolve()

                # Reclaim permissions before extracting (Fixes [Errno 13] in CI/Linux)
                from ldm_core.utils import reclaim_volume_permissions

                # LDM-#1507: `777` required, and it is the restore side of the
                # same tree. The host user extracts into a directory the
                # uid-1000 Elasticsearch container owns, then ES has to read
                # the restored repository back to run `_restore`. Both uids
                # need write here, and they share no group (LDM-#645).
                reclaim_volume_permissions(es_infra_backup, chmod_val="777")

                for m in tar.getmembers():
                    if m.name.startswith("search_backup/"):
                        # Security: Validate path
                        rel_name = m.name.replace("search_backup/", "", 1)
                        if not rel_name:
                            continue
                        is_link = m.issym() or m.islnk()
                        if not is_safe_path(
                            es_infra_root, rel_name, is_link, m.linkname
                        ):
                            UI.error(f"Security: Skipping unsafe ES member: {m.name}")
                            continue

                        # Temporarily adjust member name for extraction into the target dir
                        m.name = rel_name
                        tar.extract(m, path=es_infra_root)  # nosec B202

            # 3. Hydrate Named Volumes (LDM-382)
            # If using Named Volumes (macOS), sync the extracted files into Docker
            # volumes. Goes through hydrate_named_volumes_with_sync_wait() (not
            # _hydrate_named_volumes() directly) so the mandatory 2-second host
            # filesystem sync wait (VirtioFS/gRPC-FUSE lag) is never skipped on
            # this restore path -- see ldm-architecture/SKILL.md.
            self.facade.volumes.hydrate_named_volumes_with_sync_wait(
                paths, meta_defaults=meta_defaults
            )

    @staticmethod
    def _declared_custom_env(project_meta):
        """The `LIFERAY_*` environment the publisher DECLARED. LDM-#2370.

        This used to be read from the project's rendered `docker-compose.yml`,
        which holds everything LDM generated for the publisher's machine as
        well -- the virtual host above all. `composer._build_liferay_service`
        appends `custom_env` after LDM's own entries, so on the consumer the
        carried host won, and AICA v3.3.59 pointed every consumer's default
        company at its CI build's `aica-e2e.demo`.

        `meta["custom_env"]` is the only place a user's Liferay environment
        enters the rendered service: `ldm config env`, `--env`, and the cloud
        env sync all write it, and the composer reads nothing else into that
        list. Parsed the way the composer parses it (dict, JSON string, or
        legacy `K=V,K=V`). Kept to `LIFERAY_*` and clear of the three keys the
        compose-based capture also excluded, so the package's shape does not
        change; then passed through the same strip restore applies, because a
        project restored before LDM-#2370 holds a polluted copy in its meta.

        `dl_store_impl` is carried as before: the composer rendered it from
        meta, so the old capture shipped it, and it describes the packaged
        document-library layout rather than the machine -- `.ldmp` restore
        does not re-detect it (only the cloud-volume path does).
        """
        from ldm_core.handlers.snapshot import strip_ldm_rendered_env

        declared = {}
        dl_store = project_meta.get("dl_store_impl")
        if dl_store:
            declared["LIFERAY_DL_PERIOD_STORE_PERIOD_IMPL"] = dl_store

        raw = project_meta.get("custom_env")
        if isinstance(raw, dict):
            parsed = raw
        else:
            try:
                parsed = json.loads(raw or "{}")
            except ValueError:
                parsed = {}
                for pair in str(raw).split(","):
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        parsed[k.strip()] = v.strip()
        if not isinstance(parsed, dict):
            parsed = {}

        standard_vars = (
            "LIFERAY_JVM_OPTS",
            "LIFERAY_HOME",
            "LIFERAY_HSQL_PERIOD_ENABLED",
        )
        for key, val in parsed.items():
            key = str(key)
            if key.startswith("LIFERAY_") and key not in standard_vars:
                declared[key] = str(val)

        kept, _ = strip_ldm_rendered_env(declared)
        return kept

    def _running_services(self, project_meta, root):
        """Compose services of this project that are running now, sorted."""
        try:
            from ldm_core.utils import sanitize_id

            safe_name = sanitize_id(project_meta.get("container_name") or root.name)
            target_name = getattr(self.manager, "target", None) or (
                project_meta.get("target") if isinstance(project_meta, dict) else None
            )
            from ldm_core.docker_service import DockerService

            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

            cmd = [
                *docker_prefix,
                "ps",
                "--filter",
                f"label=com.liferay.ldm.project={safe_name}",
                "--filter",
                "status=running",
                "--format",
                '{{.Label "com.docker.compose.service"}}',
            ]
            res = self.manager.run_command(cmd, check=False)
            if res and res.strip():
                return sorted(
                    {line.strip() for line in res.strip().splitlines() if line.strip()}
                )
        except Exception:
            pass
        return []

    def _generate_snapshot_metadata(  # noqa: C901, PLR0912, PLR0913
        self,
        name,
        timestamp,
        project_meta,
        root,
        paths,
        snap_dir,
        db_snapshot_file,
        search_snapshot_name,
        stateless=False,
    ):
        custom_env_dict = self._declared_custom_env(project_meta)

        db_included = db_snapshot_file is not None and db_snapshot_file.exists()

        has_data = False
        data_dir = paths.get("data")
        # LDM-#2493: a stateless package ships no `data/`, whatever is on disk.
        if not stateless and data_dir and data_dir.exists() and data_dir.is_dir():
            try:
                has_data = any(data_dir.iterdir())
            except Exception:
                pass

        # LDM-#1568: `has_cx` and `cx_list` used to scan DIFFERENT directory
        # sets -- has_cx looked in cx/, deploy/ and the client-extension build
        # dir, while cx_list looked only in the build dir. A project whose
        # extensions live in cx/ or deploy/ therefore produced a manifest
        # claiming `includes_client_extensions: "true"` with
        # `client_extensions: ""`: the package truthfully said it shipped
        # extensions and then listed none.
        #
        # Observed in the published AICA package, which ships six archives
        # under osgi/client-extensions/ and lists zero. Importing it produced a
        # half-installed project.
        #
        # One scan now feeds both, so the pair cannot disagree by construction.
        cx_list = _scan_client_extension_archives(paths)
        has_cx = bool(cx_list)

        has_modules = False
        for d in ["modules", "deploy"]:
            dir_path = paths.get(d)
            if dir_path and dir_path.exists() and dir_path.is_dir():
                try:
                    # LDM-#2359: LDM's own bundle is not the project's.
                    if any(
                        not is_ldm_bundle(f.name) for f in dir_path.glob("*.jar")
                    ) or any(dir_path.glob("*.war")):
                        has_modules = True
                        break
                except Exception:
                    pass
        if not has_modules:
            for s_folder in ["modules", "themes"]:
                base = paths["root"] / s_folder
                if base.exists() and base.is_dir():
                    try:
                        if any(base.glob("**/build/libs/*.[jw]ar")):
                            has_modules = True
                            break
                    except Exception:
                        pass

        modules_list: list[str] = []
        for d in ["modules", "deploy", "themes"]:
            dir_path = paths.get(d)
            if dir_path and dir_path.exists() and dir_path.is_dir():
                try:
                    for ext in ["*.jar", "*.war"]:
                        modules_list.extend(
                            f.name
                            for f in dir_path.glob(ext)
                            if not is_ldm_bundle(f.name)
                        )
                except Exception:
                    pass
        modules_list = sorted(set(modules_list))

        # LDM-#2493: a stateless package is built from files on disk, often on
        # a CI runner with nothing running; there are no services to ask.
        active_services = (
            [] if stateless else self._running_services(project_meta, root)
        )

        meta = {
            "name": name,
            "timestamp": timestamp,
            "tag": project_meta.get("tag") or self.manager.defaults.get("tag"),
            "db_type": project_meta.get("db_type"),
            "host_name": getattr(self.manager.args, "host_name", None)
            or project_meta.get("host_name"),
            # LDM-#2445: unlike `host_name`, part of what the package needs to
            # work -- a host-locked activation key fails on any other name.
            "container_hostname": container_hostname.configured(project_meta) or None,
            "ssl": str(
                getattr(self.manager.args, "ssl", None)
                if getattr(self.manager.args, "ssl", None) is not None
                else (project_meta.get("ssl") or "false")
            ).lower(),
            "search_snapshot": search_snapshot_name,
            "custom_env": json.dumps(custom_env_dict) if custom_env_dict else None,
            "includes_database": str(db_included).lower(),
            "includes_volume_assets": str(has_data).lower(),
            "includes_client_extensions": str(has_cx).lower(),
            "includes_osgi_modules": str(has_modules).lower(),
            "client_extensions": ",".join(cx_list) if cx_list else "",
            "osgi_modules": ",".join(modules_list) if modules_list else "",
            "active_services": ",".join(active_services) if active_services else "",
            # LDM-#2444: name, introduced_in and max_version per patch, so
            # `ldm import` can refuse a release-line mismatch before boot.
            "portal_patches": package_patch_set(paths["root"]),
        }
        # LDM-#2493: written only for a stateless package. Its absence means
        # stateful, so a stateful manifest is byte-for-byte what it was.
        if stateless:
            meta[PACKAGE_KIND_KEY] = STATELESS
        self.manager.write_meta(snap_dir, meta)
