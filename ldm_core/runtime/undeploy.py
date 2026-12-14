"""`ldm undeploy`: take OSGi modules and client extensions out of a project. LDM-#2654.

The reverse of `ldm deploy`, for the two kinds it places.

**OSGi modules.** `cmd_deploy` copies a `.jar` or `.war` to `osgi/modules/`
and nowhere else (`runtime/orchestration.py`), so undeploying one is deleting
that file. Liferay watches the directory and uninstalls the bundle. No
container is touched and nothing is regenerated. LDM's own workaround bundles
(`runtime/portal_workarounds.py`, identified by `is_ldm_bundle`) live in the
same directory and are never undeployed: `ldm run` puts them back anyway, and
naming one is refused.

**Client extensions.** By hand this is four steps, and missing one has a
consequence:

1. Delete ``<name>.zip`` from ``osgi/client-extensions/``. Liferay undeploys
   the extension and removes its OAuth application.
2. Delete ``client-extensions/<name>/`` and ``client-extensions/<name>.zip``.
   ``_process_existing_cx_folders`` builds a compose service from every folder
   there, and ``_process_built_cx_zips`` re-extracts the zip into one, so
   leaving either brings the service back on the next ``ldm run``.
3. Stop and remove the extension's container. Its Traefik route is a label on
   that container, so it goes with it.
4. Optionally remove the image ``<project>-<LCP id>:latest``.

Liferay is never restarted. The compose file is not regenerated here: the run
pipeline's ``ComposerStage`` also rewrites the Liferay service (routes and
extension variables), and applying that means recreating Liferay. Instead the
extension's service is pruned from the existing file, so ``ldm start`` and
``ldm restart`` never meet a service whose build context is gone, and the next
``ldm run`` regenerates the whole file as usual.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

from ldm_core.ui import UI

# Same bounds as the lifecycle commands in `runtime/orchestration.py`.
_COMPOSE_TIMEOUT = 300
_DOCKER_REMOVE_TIMEOUT = 60

#: What `cmd_deploy` copies into `osgi/modules/`.
MODULE_SUFFIXES = (".jar", ".war")

CAUTION = (
    "Remove what in Liferay still uses these client extensions FIRST. An "
    "object validation rule whose extension is gone blocks every save of its "
    'object ("Engine function#... does not exist"), and a workflow action '
    "whose extension is gone leaves entries pending. LDM does not check for "
    "these."
)

#: `-1.2.3`, `_7.4.13`, `-1.0.0-SNAPSHOT`, `-2.0.0.RELEASE` at the end of a stem.
_VERSION_SUFFIX = re.compile(r"[-_]v?\d+(?:\.\d+)*(?:[.-][A-Za-z0-9]+)*$")


def _norm(name: str) -> str:
    """The spelling-insensitive key `_folder_name_aliases` matches on (LDM-#2585)."""
    return re.sub(r"[-_]", "", str(name)).lower()


def _invalid_name(name: str) -> bool:
    """A name that is not a single, plain directory entry."""
    return (
        not name
        or name in (".", "..")
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or Path(name).is_absolute()
    )


def _lcp_id(entry: Path) -> str | None:
    """The `id` from an extension's LCP.json, in a folder or a zip, if any."""
    try:
        if entry.is_dir():
            lcp = entry / "LCP.json"
            data = json.loads(lcp.read_text(encoding="utf-8")) if lcp.is_file() else {}
        else:
            with zipfile.ZipFile(entry) as z:
                member = next(
                    (n for n in z.namelist() if Path(n).name == "LCP.json"), None
                )
                data = json.loads(z.read(member)) if member else {}
    except Exception:
        return None
    value = data.get("id") if isinstance(data, dict) else None
    return str(value) if value else None


def bundle_symbolic_name(jar: Path) -> str | None:
    """`Bundle-SymbolicName` from a jar's manifest, without its directives."""
    try:
        with zipfile.ZipFile(jar) as z:
            text = z.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
    except Exception:
        return None
    # Manifest lines wrap at 72 bytes; a continuation starts with one space.
    unfolded = re.sub(r"\r?\n ", "", text)
    for line in unfolded.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Bundle-SymbolicName":
            return value.split(";", 1)[0].strip() or None
    return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return path != root


class UndeployService:
    """Implements `ldm undeploy`."""

    def __init__(self, manager):
        self.manager = manager

    # -- inventory ----------------------------------------------------------

    @staticmethod
    def _modules(paths) -> list[dict[str, Any]]:
        """Every module `ldm deploy` could have placed, with its match keys."""
        from ldm_core.runtime.portal_workarounds import is_ldm_bundle

        modules_dir = paths.get("modules")
        if not modules_dir or not Path(modules_dir).is_dir():
            return []
        found = []
        for p in sorted(Path(modules_dir).iterdir()):
            if not p.is_file() or p.suffix.lower() not in MODULE_SUFFIXES:
                continue
            keys = {p.name, p.stem, _VERSION_SUFFIX.sub("", p.stem)}
            bsn = bundle_symbolic_name(p) if p.suffix.lower() == ".jar" else None
            if bsn:
                keys.add(bsn)
            found.append(
                {
                    "path": p,
                    "keys": {k.lower() for k in keys if k},
                    "bsn": bsn,
                    "managed": is_ldm_bundle(p.name),
                }
            )
        return found

    @staticmethod
    def _cx_entries(paths) -> list[Path]:
        """Every extension artefact: source folders and zips, deployed zips."""
        found: list[Path] = []
        ce_dir = paths.get("ce_dir")
        cx_dir = paths.get("cx")
        if ce_dir and Path(ce_dir).is_dir():
            for e in sorted(Path(ce_dir).iterdir()):
                if e.name.startswith("."):
                    continue
                if e.is_dir() or e.suffix.lower() == ".zip":
                    found.append(e)
        if cx_dir and Path(cx_dir).is_dir():
            found.extend(
                e for e in sorted(Path(cx_dir).iterdir()) if e.suffix.lower() == ".zip"
            )
        return found

    def _groups(self, paths) -> dict[str, dict[str, Any]]:
        """Extension artefacts grouped per extension, keyed by normalised name.

        `my-svc/`, `my_svc.zip` and the deployed `my-svc.zip` are one
        extension -- `_process_existing_cx_folders` pairs them the same way.
        """
        groups: dict[str, dict[str, Any]] = {}
        for entry in self._cx_entries(paths):
            stem = entry.name if entry.is_dir() else entry.stem
            key = _norm(stem)
            group = groups.setdefault(
                key,
                {"key": key, "names": set(), "paths": [], "id": None, "folder": None},
            )
            group["names"].add(stem)
            group["paths"].append(entry)
            if entry.is_dir() and group["folder"] is None:
                group["folder"] = entry
            lcp_id = _lcp_id(entry)
            # The source folder's LCP.json wins, as it does in the scan.
            if lcp_id and (group["id"] is None or entry.is_dir()):
                group["id"] = lcp_id
        return groups

    # -- lookup -------------------------------------------------------------

    def _resolve(self, name, modules, groups):
        """(modules, extensions) one target names. Exits 1 if it is unusable."""
        wanted = name.lower()
        mods = [m for m in modules if wanted in m["keys"]]
        cxs = [
            g
            for key, g in groups.items()
            if key == _norm(name) or (g["id"] and _norm(g["id"]) == _norm(name))
        ]

        if mods and cxs:
            UI.error(f"'{name}' matches both an OSGi module and a client extension:")
            for m in mods:
                print(f"  module: {m['path'].name}")
            for g in cxs:
                print(f"  client extension: {self._label(g)}")
            UI.info("Add --cx-only or --modules-only to say which to undeploy.")
            raise SystemExit(1)

        managed = [m for m in mods if m["managed"]]
        if managed:
            UI.die(
                f"'{managed[0]['path'].name}' is managed by LDM and is not "
                "undeployed: it works around a Liferay defect, and 'ldm run' "
                "installs it again."
            )

        if len(cxs) > 1:
            UI.error(f"'{name}' matches more than one client extension:")
            for g in cxs:
                print(f"  {self._label(g)}")
            UI.info("Name the extension by its folder name instead.")
            raise SystemExit(1)

        if not mods and not cxs:
            UI.error(f"Nothing named '{name}' is deployed in this project.")
            UI.info(
                "OSGi modules in osgi/modules/ are matched by file name, by "
                "name without the version, and by Bundle-SymbolicName. Client "
                "extensions are matched by folder or zip name in "
                "client-extensions/ and osgi/client-extensions/ (hyphens, "
                "underscores and case ignored), and by the 'id' in their "
                "LCP.json."
            )
            self._list_available(modules, groups)
            raise SystemExit(1)

        return mods, cxs

    @staticmethod
    def _label(group) -> str:
        return f"{sorted(group['names'])[0]} (LCP id: {group['id'] or '-'})"

    def _list_available(self, modules, groups) -> None:
        user_modules = [m for m in modules if not m["managed"]]
        if not user_modules and not groups:
            UI.info("This project has no modules or client extensions to undeploy.")
            return
        if user_modules:
            UI.info("OSGi modules in this project:")
            for m in user_modules:
                print(f"  {m['path'].name}" + (f" ({m['bsn']})" if m["bsn"] else ""))
        if groups:
            UI.info("Client extensions in this project:")
            for g in sorted(groups.values(), key=lambda g: sorted(g["names"])[0]):
                print(f"  {self._label(g)}")

    # -- compose ------------------------------------------------------------

    @staticmethod
    def _read_compose(compose_path: Path) -> dict | None:
        import yaml

        try:
            data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _service_in_compose(compose: dict | None, svc_id: str, ext_id: str):
        """The compose service for an extension, by name or its LDM-#2676 label."""
        services = (compose or {}).get("services") or {}
        if svc_id in services:
            return svc_id
        from ldm_core.runtime.extension_oom import EXTENSION_LABEL

        wanted = f"{EXTENSION_LABEL}={ext_id}"
        for name, svc in services.items():
            labels = (svc or {}).get("labels") or []
            if isinstance(labels, dict):
                labels = [f"{k}={v}" for k, v in labels.items()]
            if wanted in labels:
                return name
        return None

    @staticmethod
    def _prune_compose(compose_path: Path, compose: dict, removed: set[str]) -> None:
        """Drop services, and every `depends_on` naming them, from the file."""
        from ldm_core.utils import dict_to_yaml, safe_write_text

        services = compose.get("services") or {}
        for name in removed:
            services.pop(name, None)
        for svc in services.values():
            if not isinstance(svc, dict) or "depends_on" not in svc:
                continue
            deps = svc["depends_on"]
            if isinstance(deps, list):
                deps = [d for d in deps if d not in removed]
            elif isinstance(deps, dict):
                deps = {k: v for k, v in deps.items() if k not in removed}
            if deps:
                svc["depends_on"] = deps
            else:
                svc.pop("depends_on")
        safe_write_text(compose_path, dict_to_yaml(compose))

    # -- command ------------------------------------------------------------

    def _plan(self, paths, targets, all_items, kind):
        modules = self._modules(paths) if kind != "cx" else []
        groups = self._groups(paths) if kind != "modules" else {}
        kept: list[dict[str, Any]] = []
        if all_items:
            plan_mods = [m for m in modules if not m["managed"]]
            kept = [m for m in modules if m["managed"]]
            plan_cx = list(groups.values())
        else:
            by_path: dict[Path, dict[str, Any]] = {}
            by_key: dict[str, dict[str, Any]] = {}
            for name in targets:
                mods, cxs = self._resolve(name, modules, groups)
                for m in mods:
                    by_path[m["path"]] = m
                for g in cxs:
                    by_key[g["key"]] = g
            plan_mods = list(by_path.values())
            plan_cx = list(by_key.values())
        return plan_mods, plan_cx, kept

    def cmd_undeploy(  # noqa: C901, PLR0912, PLR0915
        self,
        project_id=None,
        targets=None,
        all_items=False,
        kind=None,
        remove_image=False,
    ):
        targets = [str(t).strip() for t in (targets or [])]
        if targets and all_items:
            UI.die("Name what to undeploy, or pass --all, not both.")
        if not targets and not all_items:
            UI.die(
                "Name the modules or client extensions to undeploy, or pass "
                "--all to undeploy every one in the project."
            )
        for name in targets:
            if _invalid_name(name):
                UI.die(
                    f"'{name}' is not a module or client extension name: give "
                    "its file name, folder name, LCP.json id or "
                    "Bundle-SymbolicName, with no path."
                )

        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        root = Path(root).resolve()
        paths = self.manager.setup_paths(root)

        plan_mods, plan_cx, kept = self._plan(paths, targets, all_items, kind)
        if not plan_mods and not plan_cx:
            UI.info("Nothing to undeploy.")
            return

        # Never delete outside the project. Every candidate came from listing
        # the project's own directories, so a name alone cannot escape it --
        # but a symlink resolves wherever it points, and `ldm link`
        # workspaces are exactly where a user's source lives.
        all_paths = [m["path"] for m in plan_mods] + [
            p for g in plan_cx for p in g["paths"]
        ]
        for p in all_paths:
            resolved = p.resolve()
            if not _is_within(resolved, root):
                UI.die(
                    f"Refusing to remove '{p}': it resolves to '{resolved}', "
                    f"outside the project directory '{root}'."
                )

        from ldm_core.handlers.composer import ComposerService
        from ldm_core.utils import sanitize_id

        meta = self.manager.read_meta(root) or {}
        project_name = sanitize_id(meta.get("container_name") or root.name)
        compose_path = Path(paths.get("compose") or root / "docker-compose.yml")
        compose = self._read_compose(compose_path) if compose_path.is_file() else None
        for g in plan_cx:
            ext_id = g["id"] or (
                g["folder"].name if g["folder"] else sorted(g["names"])[0]
            )
            svc_id = ComposerService.extension_service_id(project_name, ext_id)
            g["service"] = self._service_in_compose(compose, svc_id, ext_id)
            g["image"] = f"{(g['service'] or svc_id).lower()}:latest"

        def rel(p):
            return p.relative_to(root).as_posix() + ("/" if p.is_dir() else "")

        UI.warning("The following will be undeployed:")
        for m in plan_mods:
            print(f"  module: {UI.CYAN}{rel(m['path'])}{UI.COLOR_OFF}")
        for g in plan_cx:
            print(f"  client extension: {UI.CYAN}{self._label(g)}{UI.COLOR_OFF}")
            for p in g["paths"]:
                print(f"    {rel(p)}")
            if g["service"]:
                print(f"    container: {g['service']} (stopped and removed)")
            if remove_image and g["service"]:
                print(f"    image: {g['image']}")
        for m in kept:
            print(f"  kept (managed by LDM): {rel(m['path'])}")
        if plan_cx:
            UI.warning(CAUTION)

        if getattr(self.manager, "dry_run", False):
            UI.info("[Dry Run] Nothing was removed.")
            return

        # UI.confirm(..., "N") is False under -y (see cmd_down), so the gate
        # is the flag itself, not the prompt's default.
        count = len(plan_mods) + len(plan_cx)
        if not self.manager.non_interactive and not UI.confirm(
            f"Undeploy {'this' if count == 1 else f'these {count}'}?", "N"
        ):
            UI.info("Aborted. Nothing was removed.")
            return

        from ldm_core.config import (
            get_active_target,
            is_local_host,
            sync_project_to_target,
        )
        from ldm_core.docker_service import DockerService
        from ldm_core.utils import safe_rmtree

        target_name = getattr(self.manager, "target", None) or meta.get("target")
        capture = not (UI.INFO_MODE or UI.VERBOSE)

        # Containers first: if Docker refuses, run_command exits before any
        # file is touched. Modules have no container.
        services = [g["service"] for g in plan_cx if g["service"]]
        if services:
            compose_base = DockerService.get_compose_cmd_prefix(target_name)
            for service in services:
                for verb in (["stop"], ["rm", "-f"]):
                    self.manager.run_command(
                        [*compose_base, *verb, service],
                        capture_output=capture,
                        cwd=str(root),
                        timeout=_COMPOSE_TIMEOUT,
                    )

        # Modules: Liferay uninstalls the bundle when the file goes.
        for m in plan_mods:
            m["path"].unlink(missing_ok=True)

        # Extensions: the deployed zip first, so Liferay undeploys it and drops
        # its OAuth application; then the sources `ldm run` would rebuild from.
        cx_dir = Path(paths["cx"]).resolve() if paths.get("cx") else None
        for g in plan_cx:
            for p in sorted(g["paths"], key=lambda p: p.resolve().parent != cx_dir):
                if p.is_dir() and not p.is_symlink():
                    safe_rmtree(p)
                else:
                    p.unlink(missing_ok=True)

        if services and compose is not None:
            self._prune_compose(compose_path, compose, set(services))

        # A remote project's Liferay reads the NODE's copy of osgi/. The sync
        # is rsync --delete, so the removal reaches it too.
        active = get_active_target(target_name)
        if active.name != "local" and not is_local_host(active.host):
            if not sync_project_to_target(root, target_name):
                UI.warning(
                    f"Could not sync the removal to '{active.name}'. Liferay "
                    "there keeps what was undeployed until the next 'ldm run'."
                )

        if remove_image and services:
            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
            for g in plan_cx:
                if not g["service"]:
                    continue
                res = self.manager.run_command(
                    [*docker_prefix, "image", "rm", g["image"]],
                    check=False,
                    capture_output=True,
                    timeout=_DOCKER_REMOVE_TIMEOUT,
                )
                if res is None:
                    UI.warning(
                        f"Could not remove image '{g['image']}'; it may already be gone."
                    )

        UI.success(f"Undeployed {count} item{'s' if count != 1 else ''}.")
        if plan_cx:
            UI.info(
                "Liferay was not restarted. The next 'ldm run' regenerates "
                "docker-compose.yml without the removed extensions."
            )
