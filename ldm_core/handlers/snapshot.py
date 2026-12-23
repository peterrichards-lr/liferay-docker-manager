import json
import os
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

from ldm_core.constants import LIFERAY_STOP_GRACE_SECONDS
from ldm_core.handlers.base import BaseHandler
from ldm_core.pipelines.base import die_if_the_pipeline_failed
from ldm_core.snapshot.archive import (
    ArchiveSnapshotService,
    describe_publisher_material,
    describe_shipped_portal_patches,
    describe_shipped_scripts,
    write_redistributable_payload,
)
from ldm_core.snapshot.custom_containers import CustomContainersSnapshotService
from ldm_core.snapshot.database import DatabaseSnapshotService
from ldm_core.snapshot.package_kind import is_stateless
from ldm_core.snapshot.search import SearchSnapshotService
from ldm_core.snapshot.utils import UtilsSnapshotService
from ldm_core.snapshot.volumes import VolumesSnapshotService
from ldm_core.ui import UI
from ldm_core.utils import get_actual_home

# LDM-#1773. The search topology is a property of the machine LDM is running
# on, not of the package -- the same class of thing as `jdbc.default.url` and
# `virtual.hosts.valid.hosts`, which `restore` already regenerates. These two
# prefixes cover every key LDM itself emits for search:
#
#   composer._build_liferay_service   -> LIFERAY_ELASTICSEARCH_PERIOD_*
#   composer._inject_liferay_search_env -> LIFERAY_ELASTICSEARCH{7,8}_PERIOD_*
#   composer's sidecar branch         -> module.framework.properties....
#                                        ElasticsearchConfiguration.*
LDM_SEARCH_ENV_PREFIX = "LIFERAY_ELASTICSEARCH"
LDM_SEARCH_PROPERTY_PREFIX = (
    "module.framework.properties.com.liferay.portal.search.elasticsearch"
)

# LDM-#2370. Every Liferay-service environment key LDM renders itself, beyond
# search. Until LDM-#2370 a snapshot's `custom_env` was captured from the
# RENDERED compose, so packages published before then carry these as if the
# publisher had declared them -- AICA v3.3.59 shipped its CI machine's
# `aica-e2e.demo` virtual host this way. They are machine properties: LDM
# re-emits the right value for the consumer, and `custom_env` is appended
# after LDM's entries, so a carried copy is either redundant or wins wrongly.
#
# Snapshots now capture the project's declared `meta["custom_env"]` instead,
# so no NEW emission can leak through capture; this set therefore only has to
# cover what has ever been rendered, and is applied on both sides (capture,
# for a project whose meta was polluted by a pre-fix restore; restore, for
# packages already published). Sources, from `git log -S` over ldm_core:
#
#   pipelines/run.py (base_env)       -> virtual host pair, display node name,
#                                        redirect IPs, upgrade auto-run
#   composer._build_liferay_service   -> log4j file, index-on-startup pair
#   composer (scale > 1)              -> cluster link, lucene replicate
#   composer._inject_liferay_extensions_routes -> LIFERAY_ROUTES_*
#   search (all generations)          -> the search prefixes below
#
# Deliberately NOT here: `LIFERAY_DL_PERIOD_STORE_PERIOD_IMPL` describes the
# packaged document-library layout, not the machine (see archive.py), and
# `LIFERAY_JDBC_PERIOD_*`, which is also a supported user declaration
# (`composer`'s `has_jdbc_env`).
LDM_RENDERED_ENV_KEYS = frozenset(
    {
        "LIFERAY_COMPANY_PERIOD_DEFAULT_PERIOD_VIRTUAL_PERIOD_HOST_PERIOD_NAME",
        "LIFERAY_COMPANY_PERIOD_DEFAULT_PERIOD_VIRTUAL_PERIOD_HOST_PERIOD_SYNC_PERIOD_ON_PERIOD_STARTUP",
        "LIFERAY_WEB_PERIOD_SERVER_PERIOD_DISPLAY_PERIOD_NODE_PERIOD_NAME",
        "LIFERAY_REDIRECT_PERIOD_URL_PERIOD_IPS_PERIOD_ALLOWED",
        "LIFERAY_UPGRADE_PERIOD_DATABASE_PERIOD_AUTO_PERIOD_RUN",
        "LIFERAY_LOG4J2_CONFIGURATION_FILE",
        "LIFERAY_INDEX_PERIOD_ON_PERIOD_STARTUP",
        "LIFERAY_INDEX_PERIOD_ON_PERIOD_STARTUP_PERIOD_DELAY",
        "LIFERAY_CLUSTER_PERIOD_LINK_PERIOD_ENABLED",
        "LIFERAY_LUCENE_PERIOD_REPLICATE_PERIOD_WRITE",
    }
)
LDM_RENDERED_ENV_PREFIXES = (
    LDM_SEARCH_ENV_PREFIX,
    "LIFERAY_SEARCH_PERIOD_ELASTICSEARCH",
    "LIFERAY_MODULE_PERIOD_FRAMEWORK_PERIOD_PROPERTIES_PERIOD_COM_PERIOD_LIFERAY_PORTAL_PERIOD_SEARCH_PERIOD_ELASTICSEARCH",
    "LIFERAY_ROUTES_",
)


def is_ldm_rendered_env_key(key):
    """True when LDM renders `key` itself (LDM-#2370)."""
    upper = str(key).upper()
    return upper in LDM_RENDERED_ENV_KEYS or upper.startswith(LDM_RENDERED_ENV_PREFIXES)


def _split_custom_env(custom_env, is_removed):
    """Shared body of the `custom_env` strips: returns `(kept, removed)`,
    with `kept` in the form `custom_env` arrived in (LDM-#2315)."""
    as_string = False
    if isinstance(custom_env, str):
        try:
            parsed = json.loads(custom_env)
        except ValueError:
            return custom_env, {}
        if not isinstance(parsed, dict):
            return custom_env, {}
        custom_env, as_string = parsed, True
    elif not isinstance(custom_env, dict):
        return custom_env, {}

    kept, removed = {}, {}
    for key, value in custom_env.items():
        if is_removed(key):
            removed[key] = value
        else:
            kept[key] = value
    if as_string:
        return json.dumps(kept), removed
    return kept, removed


def strip_ldm_rendered_env(custom_env):
    """Removes every key LDM renders itself from a `custom_env`. LDM-#2370.

    The generalisation of `strip_ldm_search_env` below, with the same
    contract: returns `(kept, removed)`, `kept` in the form `custom_env`
    arrived in -- a JSON object string stays a string (LDM-#2315), anything
    else that is not a dict is returned unchanged.
    """
    return _split_custom_env(custom_env, is_ldm_rendered_env_key)


def strip_ldm_search_env(custom_env):
    """Removes LDM's own search environment from a restored `custom_env`.

    Returns `(kept, removed)`. `removed` is a dict; `kept` takes the form
    `custom_env` arrived in (see LDM-#2315 below).

    Until LDM-#2370 a snapshot's `custom_env` was captured from the **rendered
    compose file** of the publisher's machine (`snapshot/archive.py`), so in
    packages published before then these entries are not a
    publisher's declaration at all -- they are LDM's own output from a
    different machine, travelling back in. `composer._build_liferay_service`
    appends `custom_env` *after* the shared-search block, and Compose resolves
    a duplicated key to the later entry, so the restored copy silently wins:

        LIFERAY_ELASTICSEARCH_PERIOD_SIDECAR_PERIOD_ENABLED=false   # shared mode
        ...
        LIFERAY_ELASTICSEARCH_PERIOD_SIDECAR_PERIOD_ENABLED=true    # from custom_env
        LIFERAY_ELASTICSEARCH_PERIOD_OPERATION_PERIOD_MODE=EMBEDDED

    A project that resolved to shared search then starts an embedded
    Elasticsearch **inside** the Liferay container as well, whose sidecar JVM
    defaults to `-Xmx2g` -- enough to OOM an 8 GB machine sized for a 3 GB
    ceiling.

    Unconditional rather than "only when it contradicts the resolved mode":
    LDM re-emits the correct values for whatever mode this machine resolves, so
    an entry that agrees is redundant and one that disagrees is harmful. There
    is no third case, and comparing values would add a way to be subtly wrong
    about which is which.

    LDM-#2315: a snapshot's `meta` holds `custom_env` as a **JSON string**
    (`archive.py` writes `json.dumps(...)`), not a dict, so a dict-only check
    returned every real snapshot's value untouched and the strip never ran. A
    JSON object string is parsed, stripped, and returned as a string again, so
    `meta` keeps the form it was read in. Anything else that is not a dict is
    returned unchanged.

    Restore uses `strip_ldm_rendered_env`, which covers this prefix and every
    other key LDM renders (LDM-#2370); this narrower strip remains for `fork`,
    whose concern is only the source project's indices (LDM-#2314).
    """
    return _split_custom_env(
        custom_env, lambda key: str(key).upper().startswith(LDM_SEARCH_ENV_PREFIX)
    )


def strip_ldm_search_properties(text):
    """Removes LDM's own search properties from a restored portal-ext text.

    Returns `(text, removed)`.

    Layer 2 of `_resolve_properties_cascade`. A package built on a `--sidecar`
    machine carries `...ElasticsearchConfiguration.operationMode=EMBEDDED` and
    that machine's sidecar ports, and `module.framework.properties.*` is
    deliberately the highest-precedence route into that configuration --
    `composer.py`'s own comment says so. Nothing rewrote it on a shared-search
    import, because `operationMode` is written only in the sidecar branch.

    Operates on the text rather than a parsed dict so that everything else in
    the file -- comments, ordering, blank lines, the publisher's own
    properties -- survives the copy unchanged.
    """
    kept_lines, removed = [], {}
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped and "=" in stripped:
            # A commented-out setting keeps its leading `#` or `!` in the key
            # read here, so it never matches the prefix and survives the copy.
            # That is deliberate -- it is inert, and deleting it would destroy
            # a note the publisher left on purpose. An explicit comment guard
            # was dropped from this loop because it could not change any
            # outcome, and a branch no input can reach is not a safeguard.
            key = stripped.split("=", 1)[0].strip()
            if key.startswith(LDM_SEARCH_PROPERTY_PREFIX):
                removed[key] = stripped.split("=", 1)[1].strip()
                continue
        kept_lines.append(line)
    return "".join(kept_lines), removed


def _list_stripped_keys(removed):
    """One line per discarded key: the name always, `=value` with --info.
    LDM-#2376."""
    show_values = UI.INFO_MODE or UI.VERBOSE
    for key in sorted(removed):
        UI.info(f"  - {key}={removed[key]}" if show_values else f"  - {key}")


def announce_stripped_search_keys(removed, source, search_mode):
    """Says what was discarded and where it came from. LDM-#1773.

    Silent stripping was rejected deliberately: a publisher who set
    `operationMode` on purpose would otherwise get no signal at all, and the
    announcement is what makes this recoverable rather than mysterious.
    """
    if not removed:
        return

    UI.warning(
        f"Discarded {len(removed)} search setting(s) from the package's "
        f"{source}; this machine resolved search_mode '{search_mode}'."
    )
    # LDM-#2376: the key names are what the operator acts on, so they print
    # at default verbosity -- `UI.detail` hid them, leaving only the count.
    # The values stay behind --info.
    _list_stripped_keys(removed)
    UI.detail(
        "Search topology belongs to the machine LDM runs on, not to the "
        "package -- the same as the JDBC URL and virtual host, which are also "
        "regenerated on import. Left in place, these start an embedded "
        "Elasticsearch alongside the shared one (LDM-#1773)."
    )


def announce_stripped_machine_keys(removed, source):
    """Says which non-search LDM-rendered keys were discarded. LDM-#2370.

    Same reasoning as `announce_stripped_search_keys`: a silent strip leaves
    a publisher who set one of these on purpose with no signal at all.
    """
    if not removed:
        return

    UI.warning(
        f"Discarded {len(removed)} machine-specific setting(s) from the "
        f"package's {source}; LDM generates these for this machine."
    )
    _list_stripped_keys(removed)  # LDM-#2376
    UI.detail(
        "They were rendered by LDM on the publisher's machine -- its virtual "
        "host among them -- and would override this machine's values "
        "(LDM-#2370)."
    )


class SnapshotService(BaseHandler):
    def __init__(self, manager):
        super().__init__(manager.args)
        self.manager = manager
        self.database = DatabaseSnapshotService(self)
        self.search = SearchSnapshotService(self)
        self.volumes = VolumesSnapshotService(self)
        self.custom_containers = CustomContainersSnapshotService(self)
        self.archive = ArchiveSnapshotService(self)
        self.utils = UtilsSnapshotService(self)

    def _defer_restored_site_initializers(self, paths):
        """Hold back any restored site-initializer CX until the portal is up.

        LDM-#2105. Returns the names staged, for the caller's benefit and so
        a test can assert on the outcome rather than on the call.

        Best-effort per artifact: a zip that cannot be read or moved must not
        fail a restore that has otherwise succeeded. Leaving one in place
        reproduces the old behaviour for that one extension only, which is
        strictly better than aborting after the data is already on disk.
        """
        from ldm_core.workspace.site_initializers import (
            should_defer_zip,
            stage_for_deferred_deploy,
        )

        root = paths.get("root") if isinstance(paths, dict) else None
        if not root:
            return []
        cx_dir = Path(root) / "osgi" / "client-extensions"
        if not cx_dir.is_dir():
            return []

        staged = []
        for zip_path in sorted(cx_dir.glob("*.zip")):
            try:
                # LDM-#2614: batch extensions are held back too.
                if not should_defer_zip(zip_path):
                    continue
                stage_for_deferred_deploy(zip_path, Path(root))
                staged.append(zip_path.name)
            except Exception as exc:  # nosec B112 - never fail a restore here
                UI.warning(
                    f"Could not hold back site initializer '{zip_path.name}': {exc}"
                )
                continue

        if staged:
            UI.detail(
                "  + Held back "
                + ", ".join(staged)
                + " until the portal is ready (LDM-#2105)."
            )
        return staged

    def _install_restored_portal_ext(self, paths, project_meta):
        """Copies the restored portal-ext into the cascade, minus LDM's own
        search settings. LDM-#1773.

        The extracted file lands in BOTH ends of the properties cascade: it is
        layer 5 (project customisations) where it sits, and it is copied to
        `ldmp-portal-ext.properties` as layer 2. Stripping only the layer-2
        copy would achieve nothing -- the key would stop matching the baseline
        and be promoted to a layer-5 customisation, which outranks every other
        layer. So the strip happens once, on the file itself, and the copy is
        taken from the cleaned text.

        Written rather than `copy2`'d for that reason; the mtime is not worth
        shipping a second copy of the setting to preserve.
        """
        target_pe = paths["files"] / "portal-ext.properties"
        if not target_pe.exists():
            return

        ldm_dir = paths["root"] / ".liferay-docker"
        ldm_dir.mkdir(parents=True, exist_ok=True)

        text = target_pe.read_text(encoding="utf-8")
        text, removed = strip_ldm_search_properties(text)
        if removed:
            target_pe.write_text(text, encoding="utf-8")
        (ldm_dir / "ldmp-portal-ext.properties").write_text(text, encoding="utf-8")

        announce_stripped_search_keys(
            removed,
            "portal-ext.properties",
            self._resolved_search_mode(project_meta),
        )

    def _clean_restored_custom_env(self, custom_env, project_meta):
        """Removes every LDM-rendered key from a restored `custom_env` and
        returns what is left. LDM-#1773 (search), LDM-#2370 (the rest).

        `composer._build_liferay_service` appends `custom_env` *after* LDM's
        own entries, and the run pipeline's `base_env` (the virtual host) is
        merged only for keys not already present -- so a carried copy from
        the publisher's machine wins over what LDM decides on this one.
        """
        custom_env, removed = strip_ldm_rendered_env(custom_env)
        search = {
            k: v
            for k, v in removed.items()
            if str(k).upper().startswith(LDM_SEARCH_ENV_PREFIX)
        }
        announce_stripped_search_keys(
            search,
            "captured environment",
            self._resolved_search_mode(project_meta),
        )
        announce_stripped_machine_keys(
            {k: v for k, v in removed.items() if k not in search},
            "captured environment",
        )
        return custom_env

    def _resolved_search_mode(self, project_meta):
        """The search mode THIS machine resolved, for the announcement.

        Reported rather than acted on: the strip is unconditional, because LDM
        re-emits the correct values for whichever mode this is. Naming it tells
        the operator what the discarded settings were measured against.
        """
        try:
            from ldm_core.utils import resolve_infrastructure_mode

            return resolve_infrastructure_mode(
                "search_mode", project_meta or {}, self.manager.defaults
            )
        except Exception:
            return "unknown"

    def cmd_snapshots(self, paths=None):
        """Lists snapshots for a project."""
        if not paths:
            root = self.manager.detect_project_path()
            if not root:
                return None
            paths = self.manager.setup_paths(root)

        backups_dir = paths["backups"]
        if not backups_dir.exists():
            UI.detail("No snapshots found.")
            return []

        backups = sorted(
            [d for d in backups_dir.iterdir() if d.is_dir()],
            key=lambda x: x.name,
            reverse=True,
        )

        if not backups:
            UI.detail("No snapshots found.")
            return []

        # Ensure paths is a dictionary for subscripting
        if not isinstance(paths, dict):
            paths = self.manager.setup_paths(paths)

        UI.heading(f"Snapshots for {paths['root'].name}")
        for i, b in enumerate(backups):
            meta = self.manager.read_meta(b / "meta") or {}
            name = meta.get("name", "Untitled")
            timestamp = b.name
            size = self.utils._get_dir_size(b)

            inc_db = meta.get("includes_database") in [True, "true"]
            inc_vol = meta.get("includes_volume_assets") in [True, "true"]
            inc_cx = meta.get("includes_client_extensions") in [True, "true"]
            inc_modules = meta.get("includes_osgi_modules") in [True, "true"]

            parts = []
            if inc_db:
                parts.append("DB")
            if inc_vol:
                parts.append("VOL")
            if inc_cx:
                parts.append("CX")
            if inc_modules:
                parts.append("MOD")

            inc_str = f" [{','.join(parts)}]" if parts else ""
            print(
                f"[{i + 1}] {UI.CYAN}{timestamp}{UI.COLOR_OFF} - {UI.BOLD}{name}{UI.COLOR_OFF} ({size}){UI.DIM}{inc_str}{UI.COLOR_OFF}"
            )

        return backups

    def cmd_snapshot(self, project_id=None, name=None):  # noqa: C901, PLR0912, PLR0915
        """Creates or manages snapshots of the project state."""
        is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
        if is_dry_run:
            UI.detail(
                f"{UI.BYELLOW}[DRY RUN] Would create or manage snapshots for project: {project_id}{UI.COLOR_OFF}"
            )
            return
        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        paths = self.manager.setup_paths(root)
        project_meta = self.manager.read_meta(root)

        self.manager.verify_runtime_environment(paths)

        delete_arg = getattr(self.manager.args, "delete", None)
        keep_last = getattr(self.manager.args, "keep_last", None)
        older_than = getattr(self.manager.args, "older_than", None)
        if name is None:
            name = getattr(self.manager.args, "name", None)

        if delete_arg or keep_last is not None or older_than is not None:
            self.utils._manage_snapshots(paths, delete_arg, keep_last, older_than)
            if not name and not self.manager.non_interactive and not delete_arg:
                return
            if delete_arg:
                return

        if not name:
            if self.manager.non_interactive:
                name = f"Auto-snapshot {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            else:
                name = UI.ask("Snapshot Name", "Manual Snapshot")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap_dir = paths["backups"] / timestamp
        from ldm_core.utils import safe_mkdir

        safe_mkdir(snap_dir, parents=True, exist_ok=True)
        UI.detail(f"Creating snapshot: {name}...")

        from ldm_core.utils import sanitize_id

        container_name = sanitize_id(
            project_meta.get("liferay_container_name")
            or project_meta.get("container_name")
            or root.name
        )

        # LDM-#2667: never copy the OSGi state out of a running Liferay.
        # Equinox may be mid-write, and a torn copy restores into a first boot
        # that waits for ever on /classic-theme and /cms-theme. Seeds are
        # snapshots of a running project too, so this protects every seed.
        liferay_stopped = self._stop_liferay_for_snapshot(paths, project_meta)
        try:
            search_snapshot_name = self.search._snapshot_search(
                project_meta, root, timestamp, container_name
            )
            db_snapshot_file = self.database._snapshot_database(
                project_meta, container_name, snap_dir, paths
            )

            if search_snapshot_name:
                if self.search._wait_for_search_snapshot(search_snapshot_name):
                    UI.success("Search snapshot completed.")
                    try:
                        es_backup_source = (
                            get_actual_home() / ".ldm" / "infra" / "search" / "backup"
                        )
                        if es_backup_source.exists():
                            snap_es_dir = paths["backups"] / timestamp / "search"
                            from ldm_core.utils import safe_mkdir

                            safe_mkdir(snap_es_dir, parents=True, exist_ok=True)
                    except Exception as e:
                        UI.warning(f"Could not copy search snapshots: {e}")
                else:
                    UI.warning(
                        "Search snapshot failed or timed out. Project snapshot will proceed without it."
                    )
                    search_snapshot_name = None

            self.custom_containers._snapshot_custom_containers(project_meta, snap_dir)

            self.volumes._dehydrate_named_volumes(paths)

            # LDM-#2444: give every patch JAR its sidecar before the archive is
            # written, as `ldm run` would, so the package carries the release each
            # patch was introduced against rather than leaving the consumer's first
            # boot to stamp its own.
            from ldm_core.runtime.portal_patches import discover_patches

            discover_patches(paths["root"], project_meta.get("tag"))

            files_tar = self.archive._create_archive(
                paths, snap_dir, search_snapshot_name
            )

            self.archive._generate_snapshot_metadata(
                name,
                timestamp,
                project_meta,
                root,
                paths,
                snap_dir,
                db_snapshot_file,
                search_snapshot_name,
            )

            from ldm_core.utils import calculate_sha256

            if files_tar.exists() and getattr(self.manager.args, "verify", True):
                sha = calculate_sha256(files_tar)
                (snap_dir / "files.tar.gz.sha256").write_text(sha)
            elif files_tar.exists():
                UI.warning("Integrity checksum generation skipped via --no-verify.")

            UI.success(f"Snapshot saved: {snap_dir}")
        finally:
            if liferay_stopped:
                self._start_liferay_after_snapshot(paths, project_meta)
            # LDM-#2744: after Liferay is back, so a project that runs again
            # keeps the search it now needs.
            self.search.stop_search_started_for_snapshot(project_meta)

    # A clean Liferay shutdown can take well over Docker's default 10 s, after
    # which it is killed and the state it was writing is torn again.
    _LIFERAY_STOP_GRACE = LIFERAY_STOP_GRACE_SECONDS

    def _stop_liferay_for_snapshot(self, paths, project_meta):
        """Stop the project's Liferay service if it is running (LDM-#2667).

        Only Liferay: the database and search stay up for the dump and the
        search snapshot. Returns True when Liferay was running, so the caller
        starts it again afterwards.
        """
        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        compose_base = DockerService.get_compose_cmd_prefix(target_name)
        if not compose_base:
            return False
        running = self.manager.run_command(
            [*compose_base, "ps", "-q", "--status", "running", "liferay"],
            cwd=str(paths["root"]),
            check=False,
            capture_output=True,
        )
        if not running or not str(running).strip():
            return False
        UI.info(
            "Stopping Liferay for the snapshot so its OSGi state is saved "
            "consistently; it starts again afterwards."
        )
        self.manager.run_command(
            [*compose_base, "stop", "-t", str(self._LIFERAY_STOP_GRACE), "liferay"],
            cwd=str(paths["root"]),
            check=False,
            capture_output=True,
            timeout=self._LIFERAY_STOP_GRACE + 120,
        )
        return True

    def _start_liferay_after_snapshot(self, paths, project_meta):
        """Start the Liferay service the snapshot stopped (LDM-#2667)."""
        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        compose_base = DockerService.get_compose_cmd_prefix(target_name)
        res = self.manager.run_command(
            [*compose_base, "start", "liferay"],
            cwd=str(paths["root"]),
            check=False,
            capture_output=True,
            timeout=300,
        )
        if res is None:
            UI.warning(
                "Could not start Liferay again after the snapshot. "
                "Start it with 'ldm start'."
            )
            return
        UI.info("Liferay is starting again. 'ldm wait' reports when it is ready.")

    def cmd_restore(  # noqa: C901, PLR0912, PLR0915
        self, project_id=None, auto_index=None, backup_dir=None, no_run=None
    ):
        is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
        if is_dry_run:
            UI.detail(
                f"{UI.BYELLOW}[DRY RUN] Would restore snapshot for project: {project_id}{UI.COLOR_OFF}"
            )
            return
        root_path = self.manager.detect_project_path(project_id, for_init=True)
        if not root_path:
            return
        self.manager.check_uncommitted_changes(root_path)
        project_id = root_path.name
        paths = self.manager.setup_paths(root_path)
        project_meta = self.manager.read_meta(paths["root"]) or {}

        if getattr(self.manager.args, "list", False):
            self.cmd_snapshots(paths)
            return

        choice_path = self.utils._resolve_snapshot_choice(paths, auto_index, backup_dir)
        if not choice_path:
            return

        if not (paths["root"] / "docker-compose.yml").exists():
            UI.detail("Scaffolding Docker environment for restore...")
            self.manager.runtime.cmd_run(
                project_id=project_meta.get("container_name") or paths["root"].name,
                no_up=True,
                show_summary=False,
                paths=paths,
                project_meta=project_meta,
            )

        from ldm_core.utils import sanitize_id

        container_name = sanitize_id(
            project_meta.get("liferay_container_name")
            or project_meta.get("container_name")
            or paths["root"].name
        )
        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        # LDM-#2392: both index clears -- the reset's and _restore_search's --
        # need shared search running, and nothing on this path started it. With
        # it down (after a Docker VM restart, say) each clear was skipped with a
        # warning and the restore carried on, so the previous build's documents
        # survived it. Started here, before anything is reset, so a container
        # that cannot be started stops the restore (exit 3) while the project
        # is still intact. Same gate as `ldm start` (LDM-#2319): read from the
        # compose file, which is what will boot.
        compose_file = paths["root"] / "docker-compose.yml"
        if compose_file.exists() and "liferay-search-global" in compose_file.read_text(
            errors="replace"
        ):
            # LDM-#2434: on a machine that has never had shared search -- every
            # first `ldm quickstart`, every fresh CI runner -- the refusal
            # below stopped the restore with exit 3, because quickstart reaches
            # this point before anything provisions search. A restore is about
            # to boot the project, so it provisions an ABSENT container the way
            # `ldm run` does. `ldm start` keeps refusing (LDM-#2319): there the
            # container's absence means someone removed it. Local targets
            # only: `setup_global_search` reads `manager.target`, not the
            # meta's target, and cannot create search on a remote node anyway,
            # so a remote restore keeps the refusal and its tip.
            if target_name in (None, "local") and not DockerService.exists(
                "liferay-search-global", target_name=target_name
            ):
                UI.info("Shared search does not exist yet; provisioning it...")
                self.manager.infra.setup_global_search()
            self.manager.infra.ensure_global_search_started(target_name=target_name)

        if (
            self.manager.run_command(
                [*docker_prefix, "ps", "-q", "-f", f"name=^{container_name}$"],
                check=False,
            )
            or (paths["root"] / "docker-compose.yml").exists()
        ):
            self.manager.runtime.cmd_reset(project_id=paths["root"].name, target="all")
            time.sleep(2)

        files_tar = choice_path / "files.tar.gz"
        volume_tgz = choice_path / "volume.tgz"

        if files_tar.exists():
            sha_file = choice_path / "files.tar.gz.sha256"
            verify_enabled = getattr(self.manager.args, "verify", True)

            if verify_enabled:
                if sha_file.exists():
                    UI.phase(1, 4, "Analyzing Snapshot Integrity")
                    UI.detail("Verifying snapshot integrity...")
                    from ldm_core.utils import calculate_sha256

                    actual_sha = calculate_sha256(files_tar)
                    expected_sha = sha_file.read_text().strip()
                    if actual_sha != expected_sha:
                        UI.die(
                            f"Integrity check failed for snapshot: {choice_path.name}\n"
                            f"Expected: {expected_sha}\n"
                            f"Actual:   {actual_sha}\n"
                            f"The snapshot file may be corrupted or tampered with."
                        )
                    UI.success("Snapshot integrity verified.")
                else:
                    UI.warning(
                        "Snapshot does not have an integrity checksum. Verification skipped."
                    )
                    UI.interruptible_pause(3, "Press CTRL+C to cancel ")
            else:
                UI.warning("Integrity verification disabled via --no-verify.")
                UI.interruptible_pause(3, "Press CTRL+C to cancel ")

            UI.phase(2, 4, "Restoring Workspace Data")
            self.archive._extract_snapshot_archive(files_tar, paths)

            if "files" in paths:
                self._install_restored_portal_ext(paths, project_meta)

            if (choice_path / ".ldm").exists():
                import shutil

                shutil.copytree(
                    choice_path / ".ldm", paths["root"] / ".ldm", dirs_exist_ok=True
                )
        elif volume_tgz.exists() or (choice_path / "volume").is_dir():
            self.volumes._restore_cloud_volume(paths, choice_path, project_meta)
        else:
            UI.die(f"Snapshot files not found in {choice_path}")

        # LDM-#2105: a restored tree arrives whole, site-initializer client
        # extension included, so the zip is sitting in
        # osgi/client-extensions/ before the container starts. Liferay then
        # processes it during startup and SiteInitializerClientExtension
        # NPEs on a null Layout, because the portal's default layouts do not
        # exist yet -- 48 times on the reported run, with no site created
        # and /web/<site> returning 404 afterwards.
        #
        # LDM-#1779 built the deferral for exactly this and wired it into
        # `ldm import` hydration only; the restore path never calls
        # `_sync_cx_artifact`, so it never took the branch. Staged here,
        # after everything that writes the tree and before the stack is
        # started; `_wait_for_ready` deploys it once the portal is healthy,
        # deliberately before the fragment patcher.
        self._defer_restored_site_initializers(paths)

        UI.phase(3, 4, "Finalizing Metadata")
        snap_meta = self.manager.read_meta(choice_path / "meta")

        custom_env = snap_meta.get("custom_env")
        if custom_env:
            project_meta["custom_env"] = self._clean_restored_custom_env(
                custom_env, project_meta
            )
            self.manager.write_meta(paths["root"], project_meta)

        snap_tag = snap_meta.get("tag")
        if snap_tag:
            project_meta["tag"] = snap_tag
            project_meta["last_run_liferay_version"] = snap_tag
            self.manager.write_meta(paths["root"], project_meta)
            # LDM-#2171: `is_restore=True` used to be passed here and has
            # never been read. `RunPipelineContext.__init__` sets a fixed list
            # of keys and that is not one of them, so it landed in **kwargs and
            # was discarded -- born that way in b1ff1bcd (2026-07-15), together
            # with the test that asserts it is passed. Removed rather than
            # wired up: there is no branch waiting for it, and inventing a
            # restore-specific semantic to justify the argument is backwards.
            self.manager.runtime.cmd_run(
                project_id=project_meta.get("container_name") or paths["root"].name,
                no_up=True,
                show_summary=False,
                paths=paths,
                project_meta=project_meta,
            )

        # LDM-#2493: a stateless package carries no database, search snapshot
        # or images, and is meant for a vanilla instance. The reset above has
        # already cleared any previous state, so Liferay creates a fresh
        # database on first boot. A manifest without `package_kind` is
        # stateful and restores exactly as before.
        stateless = is_stateless(snap_meta)
        unsearchable: list = []
        if stateless:
            UI.phase(4, 4, "Deploying Package Assets")
            UI.detail(
                "Stateless package: nothing to restore. Liferay starts as a "
                "vanilla instance and deploys the package's assets."
            )
        else:
            UI.phase(4, 4, "Restoring Database Components")
            self.database._restore_database(
                paths, choice_path, project_meta, container_name
            )

            unsearchable = (
                self.search._restore_search(choice_path, snap_meta, container_name)
                or []
            )

            self.custom_containers._restore_custom_images(choice_path, project_meta)

        if not unsearchable:
            UI.success("Restore complete.")

        # A vanilla instance indexes as it starts: nothing restored to reindex.
        if not stateless:
            if self.flag_reindex(paths["root"]):
                UI.detail("  + Scheduled automatic search reindex for next boot.")
            else:
                UI.warning(
                    "  ! Could not schedule automatic reindex (metadata missing)."
                )

        # LDM-#2316: a restored index that cannot answer a search used to be a
        # warning above "Restore complete." and exit 0, so automation booted a
        # portal whose search-backed lists were empty. Failed here, AFTER the
        # reindex is scheduled, so the fix below is all it then takes.
        if unsearchable:
            UI.die(
                f"Restore finished, but {len(unsearchable)} search index(es) "
                "cannot answer a search, so the project would boot with empty "
                "search-backed lists.",
                tip=(
                    "Run 'docker restart liferay-search-global' (this briefly "
                    "interrupts search for every project using it), then "
                    f"'ldm run {paths['root'].name}' -- the reindex is already "
                    "scheduled."
                ),
                exit_code=3,
            )

        if no_run is None:
            no_run = getattr(self.manager.args, "no_run", False)
        up_flag = getattr(self.manager.args, "up", False)

        if not no_run:
            if up_flag or (
                not self.manager.non_interactive
                and UI.confirm("Do you want to start the project now?", "Y")
            ):
                # LDM-#2171: the verdict was discarded here, so a boot that
                # failed and rolled back still exited 0 -- and "Restore
                # complete." is printed above, BEFORE the boot is attempted,
                # so nothing on screen contradicted it either. Same defect
                # family as LDM-#2155/#2156; this was the call site missed
                # when those were fixed.
                die_if_the_pipeline_failed(
                    self.manager.runtime.cmd_run(project_id), "The restored project"
                )
            else:
                UI.detail(
                    f"Run {UI.CYAN}ldm run {paths['root'].name}{UI.COLOR_OFF} to start the project."
                )

    def _compatibility_claim_args(self, announce=True):
        """Validate `--verified` / `--refuted` / `--evidence`; return the trio.

        LDM-#1791. The producer half of the compatibility claim: what this
        package has actually been TESTED on, as distinct from the `tag` it
        happens to have been built with.

        **Evidence is mandatory.** LDM-#1791 is explicit that if `verified` can
        be produced by something that did not actually run, it becomes noise
        within a month -- so there is no way to declare a claim here without
        pointing at what produced it, and LDM never manufactures one of its
        own. A package that declares nothing keeps the default, which is "no
        claim", which is what every package published so far already carries.

        Refusal is exit code `1`: a missing required argument is a user-input
        validation error, the same class as any other bad flag combination.

        Called from the top of `cmd_package`, deliberately. Stamping happens
        much later, after a snapshot has been taken -- refusing there would
        mean the user pays for a full snapshot before being told a flag is
        missing, which is the wrong order for an argument check.
        """
        args = self.manager.args
        verified = getattr(args, "verified", None)
        refuted = getattr(args, "refuted", None)
        evidence = getattr(args, "evidence", None)

        if not verified and not refuted:
            if evidence and announce:
                UI.warning(
                    "--evidence was given with neither --verified nor "
                    "--refuted, so there is no claim for it to support. "
                    "Ignoring it."
                )
            return None, None, None

        if not evidence:
            UI.die(
                "A compatibility claim must point at its evidence: pass "
                "--evidence <url or reference> alongside --verified/--refuted.\n"
                "  A claim LDM could mint without anything having run would be "
                "worth nothing within a month (LDM-#1791).",
                exit_code=1,
            )

        return verified, refuted, evidence

    def _record_compatibility_claim(self, meta) -> None:
        """Stamp the validated claim into the manifest about to be packaged."""
        from ldm_core import compatibility
        from ldm_core.constants import VERSION

        verified, refuted, evidence = self._compatibility_claim_args(announce=False)

        claim = compatibility.build_claim(
            verified=verified,
            refuted=refuted,
            evidence=evidence,
            ldm_version=VERSION,
        )
        if claim:
            meta[compatibility.CLAIM_KEY] = claim
            if verified:
                UI.detail(f"Package declares {verified} verified ({evidence}).")
            if refuted:
                UI.detail(
                    f"Package declares {refuted} refuted -- tried and failed "
                    f"({evidence})."
                )

    @staticmethod
    def _refuse_consumed_deploy_artefacts(project_meta, paths):
        """Refuse a stateless package whose `deploy/` lost the workspace's files.

        `ldm link` stages fragment collections and the workspace's `deploy/`
        into the project's `deploy/`, and Liferay's auto-deploy CONSUMES that
        directory once the portal boots. A stateless package ships no database,
        so whatever was imported from `deploy/` is simply gone from it -- the
        ldm-cx-samples package shipped an empty `deploy/` and its fragments
        never reached any importer, with nothing said.

        Refused rather than warned: a package silently missing what it was
        meant to carry is the LDM-#1429 failure. Building without a boot is the
        design (`_stage_stateless_package` takes no snapshot), so the remedy is
        to package before running. Only a linked project is checked -- without
        `workspace_path` there is no record of what `deploy/` should hold.
        """
        from ldm_core.workspace.hydration import deploy_bound_workspace_artefacts

        linked = project_meta.get("workspace_path")
        if not linked:
            return
        workspace = Path(linked)
        # A Liferay Cloud repository keeps its Gradle workspace in `liferay/`,
        # which is where the sync read it from (LDM-#1681).
        candidates = [workspace, workspace / "liferay"]
        expected: set[str] = set()
        for candidate in candidates:
            if candidate.is_dir():
                expected.update(deploy_bound_workspace_artefacts(candidate))
        if not expected:
            return
        deploy_dir = paths["deploy"]
        missing = sorted(
            name for name in expected if not (Path(deploy_dir) / name).exists()
        )
        if not missing:
            return
        UI.die(
            f"deploy/ no longer holds {len(missing)} file(s) the linked workspace "
            f"put there: {', '.join(missing)}. Liferay's auto-deploy consumed "
            "them when the project booted, and a stateless package carries no "
            "database, so they would be missing from it.",
            tip=(
                "Build a stateless package without booting: 'ldm link <workspace> "
                "<project> --no-run --no-monitor' (or re-link an existing "
                "project), then 'ldm package <project> --stateless'."
            ),
            exit_code=1,
        )

    def _stage_stateless_package(self, root, paths, staging):
        """Lays out a stateless package in `staging`: meta + files.tar.gz.

        LDM-#2493. The same two members a snapshot directory holds, so the
        packaging in `cmd_package` -- the publisher-material filter, the
        payload checksum -- runs on it unchanged. Nothing is snapshotted: no
        database dump, no `data/`, no `osgi/state`, no search snapshot, and no
        container is started or asked.
        """
        from ldm_core.runtime.portal_patches import discover_patches
        from ldm_core.snapshot.archive import write_stateless_payload

        project_meta = self.manager.read_meta(root) or {}
        self._refuse_consumed_deploy_artefacts(project_meta, paths)
        # As `cmd_snapshot` does: give each patch JAR its sidecar first.
        discover_patches(paths["root"], project_meta.get("tag"))

        UI.detail("Building a stateless package from the project's assets...")
        added = write_stateless_payload(paths["root"], staging / "files.tar.gz")
        if not added:
            UI.warning(
                "The project has no assets to package (client extensions, "
                "deploy/, configs, OSGi modules, fragment overrides), so the "
                "package will boot a plain vanilla instance."
            )
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.archive._generate_snapshot_metadata(
            f"Stateless package {timestamp}",
            timestamp,
            project_meta,
            root,
            paths,
            staging,
            None,
            None,
            stateless=True,
        )
        return staging

    def cmd_package(  # noqa: C901, PLR0912, PLR0915
        self,
        project_id=None,
        output_dir=None,
        repo=None,
        use_latest=False,
        snapshot=None,
        include_marketplace=False,
        stateless=False,
    ):
        """Bundles a project snapshot into a .ldmp package for GitHub release.

        With `stateless` (LDM-#2493) no snapshot is taken: the package holds
        the project's assets only and declares `package_kind: stateless`, so
        import deploys it onto a vanilla instance instead of restoring it.
        """
        # LDM-#1791: before anything is created. A claim with no evidence is
        # refused, and paying for a full snapshot first would be the wrong
        # order for an argument check.
        self._compatibility_claim_args()

        # LDM-#2493: a stateless package is built from the project's files, so
        # a snapshot to package contradicts it. Refused rather than ignored.
        if stateless and (snapshot or use_latest):
            UI.die(
                "--stateless cannot be combined with "
                f"{'--snapshot' if snapshot else '--use-latest'}: a stateless "
                "package is built from the project's assets and takes no "
                "snapshot. Drop one of them.",
                exit_code=1,
            )
            return

        is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
        if is_dry_run:
            UI.detail(f"[DRY RUN] Would package project: {project_id}")
            return

        root = self.manager.detect_project_path(project_id)
        if not root:
            UI.die("Failed to locate project directory.")
            return

        project_name = root.name
        paths = self.manager.setup_paths(root)

        # LDM-#2493: removed after the package is written, below.
        stateless_staging = tempfile.TemporaryDirectory() if stateless else None

        # 1. Obtain or create the snapshot
        if stateless_staging is not None:
            latest_snap_dir = self._stage_stateless_package(
                root, paths, Path(stateless_staging.name)
            )
        elif snapshot:
            # Resolve specific snapshot path
            latest_snap_dir = paths["backups"] / snapshot
            if not latest_snap_dir.exists():
                # Try locating it in backups list (e.g. by name match or partial name)
                backups = self.utils._list_backups(paths)
                found = None
                for b in backups:
                    if b["name"] == snapshot or b["path"].name == snapshot:
                        found = b["path"]
                        break
                if found:
                    latest_snap_dir = found
                else:
                    UI.die(
                        f"Snapshot '{snapshot}' not found for project '{project_name}'."
                    )
                    return
        elif use_latest:
            # Locate latest snapshot
            backups = self.utils._list_backups(paths)
            if not backups:
                UI.detail("No existing snapshots found. Creating a new one...")
                self.cmd_snapshot(project_id)
                backups = self.utils._list_backups(paths)
            if not backups:
                UI.die("Failed to locate or create a project snapshot.")
                return
            latest_snap_dir = backups[-1]["path"]
        else:
            # Create a fresh snapshot
            UI.detail("Creating a fresh snapshot for the package...")
            self.cmd_snapshot(project_id)
            backups = self.utils._list_backups(paths)
            if not backups:
                UI.die("Failed to create project snapshot.")
                return
            latest_snap_dir = backups[-1]["path"]

        # 2. Resolve repository identifier
        if not repo:
            # Try to read git remote from project's linked workspace
            project_meta = self.manager.read_meta(root)
            workspace_path = project_meta.get("workspace_path")
            if workspace_path and Path(workspace_path).exists():
                try:
                    origin_url = self.manager.run_command(
                        ["git", "remote", "get-url", "origin"], cwd=workspace_path
                    ).strip()

                    parsed = self.manager.workspace._parse_github_repo(origin_url)
                    if parsed:
                        repo = f"{parsed[0]}/{parsed[1]}"
                except Exception:
                    pass

        if not repo:
            if self.manager.non_interactive:
                UI.die(
                    "GitHub repository identifier required. Use --repo <owner/repo>."
                )
            else:
                repo = UI.ask(
                    "GitHub Repository (owner/repo)",
                    "peterrichards-lr/liferay-ai-commerce-accelerator",
                )

        # 3. Write repo manifest to meta file in snapshot directory
        meta = self.manager.read_meta(latest_snap_dir)
        meta["github_repository"] = repo
        self._record_compatibility_claim(meta)
        self.manager.write_meta(latest_snap_dir, meta)

        # 4. Generate package tarball (.ldmp)
        output_path = Path(output_dir or Path.cwd()).resolve()
        output_path.mkdir(parents=True, exist_ok=True)
        package_file = output_path / f"{project_name}.ldmp"
        sha_file = output_path / f"{project_name}.ldmp.sha256"

        UI.detail(f"Generating LDM package at: {package_file}...")
        from ldm_core.utils import calculate_sha256

        omitted = []
        shipped_patches = []
        shipped_scripts = []
        try:
            with (
                tempfile.TemporaryDirectory() as scratch,
                tarfile.open(package_file, "w:gz") as tar,
            ):
                for item in latest_snap_dir.iterdir():
                    # LDM-#2443, LDM-#2446: the package carries a copy of the
                    # payload without the publisher's licences and routes, and
                    # a checksum for that copy. The snapshot itself is untouched.
                    if item.name == "files.tar.gz.sha256":
                        continue
                    if item.name != "files.tar.gz":
                        tar.add(item, arcname=item.name)
                        continue
                    payload = Path(scratch) / "files.tar.gz"
                    omitted = write_redistributable_payload(
                        item, payload, include_marketplace
                    )
                    shipped_patches = describe_shipped_portal_patches(
                        payload, meta.get("portal_patches")
                    )
                    shipped_scripts = describe_shipped_scripts(payload)
                    tar.add(payload, arcname="files.tar.gz")
                    sha_copy = Path(scratch) / "files.tar.gz.sha256"
                    sha_copy.write_text(calculate_sha256(payload))
                    tar.add(sha_copy, arcname="files.tar.gz.sha256")
        except Exception as e:
            UI.die(f"Failed to generate package archive: {e}")

        if omitted:
            UI.info(
                "Left out of the package, because they belong to this "
                "installation rather than to whoever imports it:"
            )
            for line in describe_publisher_material(omitted):
                UI.info(f"  - {line}")

        # LDM-#2444: whoever imports this boots these JARs over the stock ones.
        if shipped_patches:
            UI.info(
                f"Portal patches shipped in the package ({len(shipped_patches)}), "
                "applied over the stock JARs on every boot:"
            )
            for line in shipped_patches:
                UI.info(f"  - {line}")

        # LDM-#2443: scripts/ ships and is mounted in the importer's container.
        # LDM-#2533: and Liferay's entrypoint EXECUTES it there, before the
        # portal starts, so the listing is a warning, not information.
        if shipped_scripts:
            UI.warning(
                f"This package ships {len(shipped_scripts)} script(s) that "
                "Liferay's entrypoint will EXECUTE inside the container of "
                "everyone who imports it, before the portal starts: "
                f"{', '.join(name for name, _flagged in shipped_scripts)}. "
                "If any is a developer tool rather than a container start-up "
                "hook, move it out of the project's scripts/ and package again."
            )
            for name, flagged in shipped_scripts:
                if flagged:
                    UI.warning(
                        f"{name} mentions a licence or routes. Check it does not "
                        "write this installation's licence key or client-extension "
                        "credentials into the importer's container."
                    )

        if stateless_staging is not None:
            stateless_staging.cleanup()

        # 5. Generate checksum
        sha = calculate_sha256(package_file)
        sha_file.write_text(f"{sha}  {package_file.name}\n")

        UI.success(f"Successfully created LDM package: {package_file}")
