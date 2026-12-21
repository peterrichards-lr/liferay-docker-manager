import os
import platform
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass
from ldm_core.runtime.extension_restart import (
    RoutesWatcher,
    finish_zip_redeploys,
    prepare_zip_redeploy,
)
from ldm_core.ui import UI
from ldm_core.utils import (
    atomic_copy,
)
from ldm_core.workspace.metadata import folder_cx_is_service


def _is_remote_target(node_target):
    """Whether the project runs on another machine (same test as `ldm deploy`)."""
    try:
        from ldm_core.config import get_active_target

        target = get_active_target(node_target)
    except Exception:
        return False
    return target.name != "local" and target.host not in ("localhost", "127.0.0.1", "")


def cmd_monitor(self, source_path=None, project_id=None):  # noqa: C901, PLR0912, PLR0915
    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer
        from watchdog.observers.polling import PollingObserverVFS
    except ImportError:
        UI.die("watchdog required: pip install watchdog")

    project_id = (
        project_id
        or getattr(self.manager.args, "project", None)
        or self.manager.detect_project_path()
    )
    if not project_id:
        UI.die(
            "No project specified and no project found in current directory. "
            "Use 'ldm monitor <project_name>' or navigate to a project folder."
        )

    paths = self.manager.setup_paths(project_id)
    project_meta = self.manager.read_meta(paths["root"])

    if not source_path:
        source_path = project_meta.get("workspace_path")
        if not source_path:
            UI.die("No workspace path provided and project is not linked to a source.")
        UI.detail(f"Using linked workspace: {source_path}")

    source = Path(source_path).resolve()
    from ldm_core.utils import is_lcp_workspace

    workspace_root = (
        source / "liferay"
        if (source / "liferay").exists() and is_lcp_workspace(source)
        else source
    )
    UI.heading(f"Monitoring: {workspace_root.name}")

    # LDM-#2743: the real manager, for the compose calls that restart or
    # rebuild one extension. `self` is the workspace handler.
    ldm = self.manager
    node_target = getattr(ldm, "target", None) or (project_meta or {}).get("target")
    is_remote = _is_remote_target(node_target)
    from ldm_core.docker_service import DockerService

    compose_base = DockerService.get_compose_cmd_prefix(node_target)
    routes_watcher = RoutesWatcher(ldm, paths, compose_base, target_name=node_target)

    class WorkspaceEventHandler(FileSystemEventHandler):
        def __init__(self, manager, workspace_root, paths, project_meta, delay):
            (
                self.manager,
                self.workspace_root,
                self.paths,
                self.project_meta,
                self.delay,
            ) = (manager, workspace_root, paths, project_meta, delay)
            self.timer, self.pending_files, self.lock = (
                None,
                set(),
                threading.Lock(),
            )

        def on_created(self, event):
            if not event.is_directory:
                self._handle_event(event.src_path)

        def on_modified(self, event):
            if not event.is_directory:
                self._handle_event(event.src_path)

        def _handle_event(self, path):
            p = Path(path)

            # Performance Optimization: Skip massive build/node_modules directories early
            if any(x in p.parts for x in ["build", "node_modules", ".gradle", ".lsp"]):
                # We only care about the specific artifacts in 'dist' or 'libs'
                if not any(x in p.parts for x in ["dist", "libs"]):
                    UI.detail(f"Monitor: Skipping deep build file: {p.name}")
                    return

            # Refined Filtering Logic:
            # 1. client-extensions/**/*.zip
            # 2. fragments/**/*.zip
            # 3. modules/*/build/libs/*.jar

            is_valid = False
            if p.suffix.lower() == ".zip":
                if "client-extensions" in p.parts or "fragments" in p.parts:
                    is_valid = True
            elif p.suffix.lower() in [".jar", ".war"] and (
                "modules" in p.parts and "build" in p.parts and "libs" in p.parts
            ):
                is_valid = True

            if is_valid:
                UI.detail(f"Monitor: Detected valid artifact: {p.name}")
                with self.lock:
                    self.pending_files.add(p)
                    if self.timer:
                        self.timer.cancel()
                    self.timer = threading.Timer(self.delay, self._process_pending)
                    self.timer.start()
            else:
                UI.detail(f"Monitor: Ignoring non-artifact change: {p.name}")

        def _process_pending(self):
            with self.lock:
                files, self.pending_files, self.timer = (
                    list(self.pending_files),
                    set(),
                    None,
                )
            if not files:
                return

            redeployed = []
            unbuilt_service = False
            for f in files:
                # 1. Determine action based on type
                if f.suffix.lower() == ".zip":
                    # Client Extension. LDM-#2743: the routes Liferay is about
                    # to replace, read before the zip lands where it watches.
                    pending = (
                        prepare_zip_redeploy(self.paths, f)
                        if "client-extensions" in f.parts
                        else None
                    )
                    if pending:
                        routes_watcher.pause(pending.container.service)
                    self.manager._sync_cx_artifact(f, self.paths)
                    if pending:
                        redeployed.append(pending)
                    elif "client-extensions" in f.parts:
                        target_folder = self.paths["ce_dir"] / f.stem
                        # LDM-#2534: the same rule that decides whether the
                        # composer generates a service for it at all. One with
                        # no service in the compose file yet needs a run.
                        if target_folder.is_dir() and folder_cx_is_service(
                            target_folder
                        ):
                            unbuilt_service = True
                else:
                    # JARs for Liferay modules (sync to deploy)
                    dest_path = self.paths["deploy"] / f.name
                    UI.detail(f"Syncing Module: {f.name}")
                    atomic_copy(f, dest_path)

            # 3. Trigger deployment from the project's internal state.
            # LDM-#2743: an extension with a container is rebuilt and recreated
            # by itself -- this used to run `compose up -d <zip folder name>`,
            # which is not the service's name (`<project>-<LCP id>`).
            if redeployed:
                try:
                    finish_zip_redeploys(
                        ldm,
                        self.paths,
                        redeployed,
                        compose_base,
                        watch_routes=not is_remote,
                        target_name=node_target,
                        meta=self.project_meta,
                    )
                finally:
                    for p in redeployed:
                        routes_watcher.resume(p.container)
            if unbuilt_service or not redeployed:
                self.manager.runtime.cmd_deploy()

            UI.success("Deployment complete.")

    # On macOS, Native Observer (Kqueue) often hits file descriptor limits
    # because it requires an open file handle for every directory.
    # PollingObserver is much safer for large workspace monitoring.
    # Polling Optimization: Exclude massive dependencies to reduce file/stat overhead
    ignored_dirs = {
        "node_modules",
        "build",
        ".gradle",
        ".git",
        ".idea",
        ".vscode",
        "backup",
        "ci",
        "database",
        "search",
        "webserver",
    }

    def filtered_scandir(path=None):
        for entry in os.scandir(path):
            if entry.is_dir(follow_symlinks=False) and entry.name in ignored_dirs:
                continue
            yield entry

    is_mac = platform.system().lower() == "darwin"
    delay = float(getattr(self.manager.args, "delay", 2.0))

    if is_mac:
        # Proactively increase file descriptor limits for this process
        try:
            import resource

            _soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)

            # Try to set a generous limit (e.g., 4096)
            new_soft = min(hard, 4096)
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))

            if self.manager.verbose:
                UI.detail(f"OS File Limits: Soft={new_soft}, Hard={hard}")
        except Exception:
            pass

        if self.manager.verbose:
            UI.detail("Using PollingObserver for macOS stability.")
        observer = PollingObserverVFS(
            stat=os.stat,
            listdir=filtered_scandir,
            polling_interval=delay,  # type: ignore[arg-type]
        )
    else:
        observer = Observer()  # type: ignore[assignment]

    UI.detail("Scanning for workspace branches...")
    watch_targets = []
    allowed_branches = ["client-extensions", "modules", "fragments"]

    for branch in allowed_branches:
        target = workspace_root / branch
        if target.exists():
            watch_targets.append(target)
            UI.detail(f"  + Watching: {branch}")

    if not watch_targets:
        watch_targets = [workspace_root]

    handler = WorkspaceEventHandler(
        self,
        workspace_root,
        paths,
        project_meta,
        float(getattr(self.manager.args, "delay", 2.0)),
    )

    for target in watch_targets:
        try:
            # We now watch branches recursively but the handler filters precisely
            observer.schedule(handler, str(target), recursive=True)
        except OSError as e:
            if e.errno == 24:  # Too many open files
                if not is_mac and not isinstance(observer, PollingObserverVFS):
                    UI.error("Hit system file limit. Switching to PollingObserver...")
                    # Switch to polling for this and future targets. Deliberately
                    # do NOT start the replacement here: observers are Thread
                    # subclasses, so the unconditional start() after this loop
                    # would raise "threads can only be started once". Starting
                    # mid-loop would also begin watching before the remaining
                    # targets were registered.
                    observer.stop()
                    observer = PollingObserverVFS(
                        stat=os.stat,
                        listdir=filtered_scandir,
                        polling_interval=delay,
                    )
                    observer.schedule(handler, str(target), recursive=True)
                else:
                    # Already polling (or on macOS, which polls by default):
                    # there is no lower-cost watcher left to fall back to.
                    # Fail loudly rather than silently leaving this target
                    # unwatched, which would drop artifact syncs without a word.
                    UI.die(
                        f"Fatal: OS file limit reached even with Polling. Path: {target}"
                    )
            else:
                raise e

    observer.start()

    try:
        UI.detail("Watching for changes (Press Ctrl+C to stop)...")
        if not is_remote:
            # LDM-#2743: Liferay writes the routes on this machine only when
            # the project runs here.
            routes_watcher.poll()
        while True:
            time.sleep(1)
            if not is_remote:
                routes_watcher.poll()
    except KeyboardInterrupt:
        observer.stop()
        UI.detail("Monitor stopped.")
    observer.join()
