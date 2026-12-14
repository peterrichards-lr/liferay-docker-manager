import os
import shutil
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass
from ldm_core.ui import UI
from ldm_core.utils import (
    atomic_copy,
    safe_copy,
    safe_move,
)
from ldm_core.workspace.metadata import (
    _resolve_and_persist_cx_port,
    _scan_extension_metadata,
    _service_host,
    warn_erc_list_gaps,
    zip_cx_is_service,
)
from ldm_core.workspace.site_initializers import (
    should_defer_zip,
    stage_for_deferred_deploy,
)


def _sync_client_extensions(self, workspace_root, paths, overwrite):
    ce_dir = workspace_root / "client-extensions"
    if ce_dir.exists():
        for dist_zip in list(ce_dir.glob("*.zip")) + list(ce_dir.glob("*/dist/*.zip")):
            _sync_cx_artifact(
                self, dist_zip, paths, overwrite=overwrite, defer_site_initializers=True
            )


def _sync_modules_and_themes(self, workspace_root, paths, overwrite):
    for folder in ["modules", "themes"]:
        base_dir = workspace_root / folder
        if base_dir.exists():
            for jar in base_dir.glob("**/build/libs/*.[jw]ar"):
                if not any(
                    x in jar.name.lower() for x in ["-sources", "-javadoc", "-tests"]
                ):
                    dest = paths["modules"] / jar.name
                    if not overwrite and dest.exists():
                        UI.detail(f"  - Skipping existing module: {jar.name}")
                        continue
                    atomic_copy(jar, dest)
                    UI.detail(f"  + Synced {folder.capitalize()[:-1]}: {jar.name}")


#: The descriptor that marks a zip as a fragment collection Liferay's
#: auto-deploy imports, as opposed to a client extension.
FRAGMENT_DESCRIPTOR = "liferay-deploy-fragments.json"


def _workspace_fragment_zips(workspace_root):
    frag_dir = Path(workspace_root) / "fragments"
    if not frag_dir.is_dir():
        return []
    return list(frag_dir.glob("*.zip")) + list(frag_dir.glob("*/dist/*.zip"))


def deploy_bound_workspace_artefacts(workspace_root):
    """Names of the files `ldm link`/`import` puts in the project's `deploy/`.

    The same selection the sync makes: every top-level entry of the
    workspace's `deploy/` (`VolumeSyncStage`'s structural copy) and every
    fragment collection `_sync_fragments` routes there. Liferay's auto-deploy
    consumes `deploy/` once the portal boots, so these are what a stateless
    package loses when it is built after a boot (`_stage_stateless_package`).
    """
    root = Path(workspace_root)
    names = set()
    deploy_src = root / "deploy"
    if deploy_src.is_dir():
        from ldm_core.handlers.license import is_licence_xml

        for item in deploy_src.iterdir():
            # A licence never ships in a package (LDM-#2443), so its absence
            # is not a loss.
            if item.suffix.lower() == ".xml" and item.is_file():
                try:
                    if is_licence_xml(item.read_bytes()):
                        continue
                except OSError:
                    pass
            names.add(item.name)
    for zip_file in _workspace_fragment_zips(root):
        try:
            with zipfile.ZipFile(zip_file, "r") as zip_ref:
                if FRAGMENT_DESCRIPTOR in zip_ref.namelist():
                    names.add(zip_file.name)
        except Exception:
            continue
    return sorted(names)


def _sync_fragments(self, workspace_root, paths, overwrite):
    frag_dir = workspace_root / "fragments"
    if frag_dir.exists():
        for zip_file in _workspace_fragment_zips(workspace_root):
            try:
                with zipfile.ZipFile(zip_file, "r") as zip_ref:
                    if FRAGMENT_DESCRIPTOR in zip_ref.namelist():
                        dest = paths["deploy"] / zip_file.name
                        if not overwrite and dest.exists():
                            UI.detail(
                                f"  - Skipping existing fragment: {zip_file.name}"
                            )
                            continue
                        atomic_copy(zip_file, dest)
                        UI.detail(f"  + Synced Fragment: {zip_file.name}")
                    else:
                        _sync_cx_artifact(
                            self,
                            zip_file,
                            paths,
                            overwrite=overwrite,
                            defer_site_initializers=True,
                        )
            except Exception:
                pass


def _sync_fragment_overrides(self, workspace_root, paths, overwrite):
    for override_file in [
        workspace_root / ".ldm" / "fragment-overrides.json",
        workspace_root / "configs" / "fragment-overrides.json",
    ]:
        if override_file.exists():
            dest = paths["root"] / ".ldm" / "fragment-overrides.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not overwrite and dest.exists():
                UI.detail("  - Skipping existing fragment overrides")
                continue
            try:
                if override_file.resolve() != dest.resolve():
                    safe_copy(override_file, dest)
                    UI.detail("  + Synced Fragment Overrides")
            except Exception:
                pass


def _hydrate_from_workspace(self, workspace_root, paths, overwrite=True):
    """Initial scan and sync of artifacts from workspace to project."""
    UI.detail("Scanning workspace for built artifacts...")

    _sync_client_extensions(self, workspace_root, paths, overwrite)
    _sync_modules_and_themes(self, workspace_root, paths, overwrite)
    _sync_fragments(self, workspace_root, paths, overwrite)
    _sync_fragment_overrides(self, workspace_root, paths, overwrite)

    # LDM-#2407: the workspace source is the one place import sees a
    # microservice's client-extension.yaml beside its LCP.json. Advisory, so a
    # failure to read either must never fail the import.
    try:
        warn_erc_list_gaps(workspace_root)
    except Exception:
        pass

    return True


def _reject_unidentified_cx(zip_path, paths) -> bool:
    """Refuse a service extension that declares no `LCP.json` id.

    LDM-#1962. Returns True when the artifact was rejected, in which case the
    caller must not continue -- step 3 of the sync moves the zip into
    `osgi/client-extensions`, which is a bind mount Liferay reads from, so an
    artifact left there is deployed whatever LDM decided.

    LDM will not invent the missing id. Liferay names the config tree it
    publishes from the extension's `projectName`, which routinely differs from
    the directory, so a guess binds a tree Liferay never writes to (LDM-#1944).

    Split out of `_sync_cx_artifact` to keep that function within its branch
    budget, and because "should this be deployed at all" is a separate question
    from "how is it synced".
    """
    from ldm_core.workspace.site_initializers import (
        cx_service_missing_lcp_id,
        reject_cx_artifact,
    )

    if not cx_service_missing_lcp_id(zip_path):
        return False

    # Prefer the copy already in `osgi/client-extensions`: on an existing
    # project that is the one Liferay will read, and it is the one that has to
    # move. Moved, never deleted.
    already_deployed = paths["cx"] / zip_path.name
    target = already_deployed if already_deployed.exists() else zip_path
    reject_cx_artifact(
        target,
        paths["root"],
        "it ships a Dockerfile but declares no LCP.json id",
    )
    return True


def _rewrite_oauth_for_deploy(self, zip_path, root_zip_path, paths):
    """Give the zip the OAuth addresses `ldm run` would write. LDM-#2707.

    `ldm deploy`, the `ldm dev` monitor and `ldm import` reach Liferay through
    `_sync_cx_artifact`, which used to move the zip as built, still on
    `http://localhost:<port>`. The arguments are the run path's
    (`_process_built_cx_zips`), from the same helpers. Without a `host_name`
    -- `ldm import` before first boot -- it is skipped, as the run path skips
    it, and the next `ldm run` writes them.
    """
    root = paths["root"]
    meta = self.manager.read_meta(root)
    if not isinstance(meta, dict):
        return
    host_name = meta.get("host_name")
    if not host_name or not isinstance(host_name, str):
        return
    try:
        with zipfile.ZipFile(root_zip_path, "r") as zip_ref:
            ext_info = _scan_extension_metadata(self, zip_ref=zip_ref)
            is_service = zip_cx_is_service(zip_ref)
        ext_id = ext_info.get("id") or zip_path.stem
        if is_service:
            _resolve_and_persist_cx_port(self, ext_info, ext_id, meta, root)
        self._rewrite_oauth_urls_in_zip(
            root_zip_path,
            host_name,
            zip_path.stem.lower().replace("_", "-"),
            root,
            ext_id=ext_id,
            service_host=_service_host(meta, root, ext_id, ext_info, is_service),
        )
    except Exception as e:
        UI.warning(f"  ! Could not rewrite OAuth URLs in {zip_path.name}: {e}")


def _sync_cx_artifact(
    self, zip_path, paths, overwrite=True, defer_site_initializers=False
):
    """Internal helper for the mandatory 3-step CX sync sequence.

    ``defer_site_initializers`` (LDM-#1779) applies to callers that run
    *before* the portal boots -- i.e. ``ldm import`` hydration. A
    site-initializer client extension present in ``osgi/client-extensions/``
    at first boot silently fails to initialise its site, so step 3 parks it in
    ``.ldm/deferred-client-extensions/`` and ``_wait_for_ready`` deploys it
    once the portal is healthy. See ``workspace/site_initializers.py``.

    It defaults to ``False`` because ``ldm deploy`` and the ``ldm dev`` file
    monitor also call this helper, and for them the portal is already running
    -- which is the moment a site initializer works.
    """
    ce_source_truth = paths["root"] / "client-extensions"
    ce_source_truth.mkdir(parents=True, exist_ok=True)

    if _reject_unidentified_cx(zip_path, paths):
        return

    # Step 1: Copy ZIP to root client-extensions/
    root_zip_path = ce_source_truth / zip_path.name

    # In 'no-overwrite' mode, we check if the final destination exists
    dest_zip = paths["cx"] / zip_path.name
    if not overwrite and dest_zip.exists():
        UI.detail(f"  - Skipping existing CX: {zip_path.name}")
        return

    if zip_path.resolve() != root_zip_path.resolve():
        safe_copy(zip_path, root_zip_path)
    # Step 2: Expand ZIP in root for Docker builds
    try:
        with zipfile.ZipFile(root_zip_path, "r") as zip_ref:
            target_folder = ce_source_truth / zip_path.stem
            if target_folder.exists():
                if not overwrite:
                    # If skipping, we don't clear/re-expand the build folder either
                    pass
                else:
                    shutil.rmtree(target_folder)
                    target_folder.mkdir(parents=True)
                    from ldm_core.utils import safe_extract

                    safe_extract(zip_ref, target_folder)
            else:
                target_folder.mkdir(parents=True)
                from ldm_core.utils import safe_extract

                safe_extract(zip_ref, target_folder)

            # Prune pre-existing host node_modules to force clean native compilation in Docker
            host_node_modules = target_folder / "node_modules"
            if host_node_modules.exists():
                shutil.rmtree(host_node_modules, ignore_errors=True)
                UI.detail(
                    f"  + Pruned host node_modules from CX build context: {zip_path.name}"
                )

            if overwrite or not dest_zip.exists():
                UI.detail(f"  + Synced & Expanded CX: {zip_path.name}")
    except Exception as e:
        UI.error(f"  ! Failed to expand CX {zip_path.name}: {e}")

    # Step 3: Move original ZIP to osgi/client-extensions/ for Liferay
    if dest_zip.exists():
        if not overwrite:
            if root_zip_path.exists():
                os.remove(root_zip_path)
            return
        os.remove(dest_zip)

    # LDM-#2707: before the zip reaches the directory Liferay watches, or the
    # deferred staging area, so Liferay never reads it on localhost.
    _rewrite_oauth_for_deploy(self, zip_path, root_zip_path, paths)

    # LDM-#1779: ...unless it is a site initializer and the portal has not
    # booted yet, in which case it is staged for post-readiness deployment.
    # LDM-#2614: a batch extension too.
    if defer_site_initializers and should_defer_zip(root_zip_path):
        stage_for_deferred_deploy(root_zip_path, paths["root"])
        UI.detail(f"  + Held back until first boot completes: {zip_path.name}")
        return

    safe_move(str(root_zip_path), str(dest_zip))


def _prompt_cloud_hydration(self, source_path, project_name=None):
    """Helper to prompt for and orchestrate Liferay Cloud data hydration."""
    from ldm_core.utils import is_lcp_workspace

    source = Path(source_path).resolve()
    is_cloud = is_lcp_workspace(source)

    hydrate_env = getattr(self.manager.args, "hydrate_from", None)

    # Automation Path: If --hydrate-from is provided, we skip prompts
    if is_cloud and hydrate_env:
        _execute_cloud_hydration(self, hydrate_env, source_path, project_name)
        return

    # Interactive Path
    if is_cloud and not self.manager.non_interactive:
        UI.detail("\n> Detected Liferay Cloud Workspace structure.")
        if UI.confirm(
            "Would you also like to pull the remote database and document library to complete the local replica?",
            "Y",
        ):
            default_env = self.manager.defaults.get("target_env", "prd")
            env_id = UI.ask(
                "Which environment would you like to mirror (e.g., prd, uat)",
                default_env,
            )
            if env_id:
                _execute_cloud_hydration(
                    self, env_id.strip(), source_path, project_name
                )


def _execute_cloud_hydration(self, env_id, source_path, project_name):
    """Internal helper to execute the cloud fetch/restore/sync sequence."""
    # Persist the chosen environment for future cloud operations
    project_path = self.manager.detect_project_path(project_name, for_init=True)
    if not project_path:
        return

    p_meta = self.manager.read_meta(project_path)
    p_meta["cloud_env_id"] = env_id
    self.manager.write_meta(project_path, p_meta)

    self.manager.setup_paths(project_path)

    UI.detail(f"Fetching backups from '{env_id}'...")
    try:
        # 1. Sync Env Vars (Do this first so they are in place for the restoration boot)
        # LDM-423: Skip env sync if --no-env-sync is provided
        if not getattr(self.manager.args, "no_env_sync", False):
            self.manager.cloud.cmd_cloud_fetch(
                project_id=project_name,
                env_id=env_id,
                sync_env=True,
                download=False,
                restore=False,
                source_path=str(source_path),
            )
        else:
            UI.detail("  - Skipping environment variable sync (--no-env-sync).")

        # 2. Fetch Data & Restore
        # We set no_run=True to prevent cmd_restore from starting the stack early.
        # The outer cmd_import/cmd_init_from will handle the final startup.
        self.manager.cloud.cmd_cloud_fetch(
            project_id=project_name,
            env_id=env_id,
            sync_env=False,
            download=True,
            restore=True,
            no_run=True,
        )

    except SystemExit:
        UI.warning(
            "Cloud hydration could not be completed. Falling back to local runtime only."
        )
