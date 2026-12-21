"""Restart a client extension's container when its zip or routes change.

LDM-#2743. Liferay writes an extension's OAuth2 credentials into
``routes/default/<projectName>`` when it deploys the extension, and it rewrites
that tree when the zip is deployed again. An extension that reads the tree once
at startup keeps the old client id and secret. Liferay's own Spring Boot
library (``com.liferay.client.extension.util.spring.boot3`` 1.0.9) builds its
client registration once at startup and never re-reads it, so restarting the
process is the only way such an extension picks up re-published routes.

So LDM restarts **that extension's** container, never another extension's, and
never Liferay, the database or search:

* ``ldm deploy <zip>`` and the ``ldm monitor`` file watcher (the ``ldm dev``
  watcher in the docs) place a zip, wait a bounded time for Liferay to
  re-publish the extension's routes, then rebuild its image and recreate its
  container. A placed zip never rebuilt the image before: ``cmd_deploy`` only
  ran ``compose up`` for a service NAME, and the watcher named the zip's
  folder, which is not the compose service (``<project>-<LCP id>``).
* ``ldm run`` already rebuilds every extension image (``pull_policy: build``)
  and recreates a container whose image changed. What it did not do is restart
  a container whose routes Liferay rewrote after it started, so after the
  portal is ready it compares each extension's routes with what they were
  before the run and restarts the ones that changed.
* The watcher also polls every extension's routes while it runs and restarts
  the extension whose routes changed, once they have stopped changing.

No always-on process does this: a zip copied by hand into
``osgi/client-extensions/`` while nothing of LDM's is running is not covered.

Which containers are extensions is read from the generated compose file, not
from a workspace scan: the scan rewrites zips and persists ports, which a
check must not do. The composer labels every extension container
(``extension_oom.extension_labels``) and sets ``LIFERAY_ROUTES_CLIENT_EXTENSION``
to the directory named from its ``projectName``, so both the source folder and
the routes directory come from the same file compose runs.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ldm_core.ui import UI

# How long `ldm deploy` and the watcher wait for Liferay to re-publish a
# redeployed extension's routes before rebuilding it anyway. An extension
# whose credentials did not change has nothing re-published, so this bounds
# what that extension costs.
ROUTES_WAIT_SECONDS = 30.0

# The routes count as fully written once they have not changed for this long.
# Liferay writes the files of one tree in quick succession, not atomically.
ROUTES_SETTLE_SECONDS = 3.0

POLL_SECONDS = 1.0

# `compose restart` / `up` of one service -- a build can take a while.
_RESTART_TIMEOUT = 300
_RECREATE_TIMEOUT = 600


@dataclass(frozen=True)
class ExtensionContainer:
    """One client extension that runs a container, as the compose file has it."""

    service: str
    source: str
    routes_name: str | None


def _env_value(environment: Any, key: str) -> str | None:
    if isinstance(environment, dict):
        value = environment.get(key)
        return None if value is None else str(value)
    if isinstance(environment, list):
        # The LAST value, as Docker applies it. A Liferay Workspace LCP.json
        # declares LIFERAY_ROUTES_CLIENT_EXTENSION=/etc/liferay/lxc/
        # ext-init-metadata, and the composer appends its own value after it.
        # Taking the first left every such extension without a routes name,
        # so no routes change was ever seen (measured on a real project).
        prefix = f"{key}="
        found = None
        for item in environment:
            if isinstance(item, str) and item.startswith(prefix):
                found = item[len(prefix) :]
        return found
    return None


def extension_containers(compose_path: Path) -> list[ExtensionContainer]:
    """Every extension service in the generated compose file.

    An extension with no container (a ``kind: Job``, a static extension served
    from its zip) has no service there, so it is never returned.
    """
    import yaml

    from ldm_core.handlers.composer import ComposerService
    from ldm_core.runtime.extension_oom import EXTENSION_SOURCE_LABEL

    try:
        data = yaml.safe_load(Path(compose_path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    services = (data or {}).get("services") or {}
    prefix = f"{ComposerService.LXC_ROUTES_MOUNT}/"
    found = []
    for name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        # Labels take the same two shapes as environment in a compose file.
        source = _env_value(svc.get("labels"), EXTENSION_SOURCE_LABEL)
        if not source:
            continue
        routes = _env_value(svc.get("environment"), "LIFERAY_ROUTES_CLIENT_EXTENSION")
        routes_name = (
            routes[len(prefix) :] if routes and routes.startswith(prefix) else None
        )
        found.append(ExtensionContainer(str(name), source, routes_name or None))
    return found


def container_for_zip(compose_path: Path, zip_path: Path) -> ExtensionContainer | None:
    """The extension container built from this zip, if it has one.

    The composer builds an extension from ``client-extensions/<zip stem>``,
    which is the folder the zip is expanded into.
    """
    stem = Path(zip_path).stem
    for container in extension_containers(compose_path):
        if Path(container.source).name == stem:
            return container
    return None


def routes_dir(paths: dict, routes_name: str) -> Path:
    from ldm_core.handlers.composer import ComposerService

    return ComposerService.routes_root(paths) / "default" / routes_name


def routes_fingerprint(paths: dict, routes_name: str | None) -> str | None:
    """A digest of every file under the extension's routes, or None if absent."""
    if not routes_name:
        return None
    base = routes_dir(paths, routes_name)
    if not base.is_dir():
        return None
    digest = hashlib.sha256()
    try:
        files = sorted(p for p in base.rglob("*") if p.is_file())
    except OSError:
        return None
    for path in files:
        digest.update(path.relative_to(base).as_posix().encode())
        digest.update(b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError as e:
            # Unreadable now does not mean unchanged: record that it failed.
            digest.update(f"<unreadable:{e.errno}>".encode())
        digest.update(b"\0")
    return digest.hexdigest()


def wait_for_routes_change(
    paths: dict,
    before: dict[str, str | None],
    timeout: float | None = None,
    settle: float | None = None,
) -> set[str]:
    """Wait until the routes in ``before`` have changed and stopped changing.

    Returns the routes names that changed. Gives up on the ones that have not
    changed after ``timeout``; a tree still being written at that point is
    waited on for at most one more ``timeout``. The module constants are read
    at call time, not bound as defaults, so a test can shorten them.
    """
    timeout = ROUTES_WAIT_SECONDS if timeout is None else timeout
    settle = ROUTES_SETTLE_SECONDS if settle is None else settle
    clock, sleep = time.monotonic, time.sleep
    start = clock()
    last: dict[str, tuple[str | None, float]] = {}
    # Liferay deletes an extension's routes directory when the zip is
    # re-deployed and writes the new one about 10 s later (measured: removed
    # 2 s after the zip was placed, back 10 s after that). A missing tree is
    # that gap, not the result: restarting into it starts the extension with
    # no credentials, and it fails.
    removed: set[str] = set()
    while True:
        now = clock()
        for name, previous in before.items():
            current = routes_fingerprint(paths, name)
            if current is None and previous is not None:
                removed.add(name)
                last.pop(name, None)
                continue
            if current == previous:
                removed.discard(name)
                last.pop(name, None)
                continue
            seen = last.get(name)
            if seen is None or seen[0] != current:
                last[name] = (current, now)
        settled = {n for n, (_fp, since) in last.items() if now - since >= settle}
        waiting_for_change = now - start < timeout and len(last) < len(before)
        still_writing = bool(set(last) - settled) and now - start < 2 * timeout
        still_missing = bool(removed - set(last)) and now - start < 2 * timeout
        if not waiting_for_change and not still_writing and not still_missing:
            return set(last)
        sleep(POLL_SECONDS)


def wait_for_routes_to_settle(
    paths: dict,
    names: Iterable[str],
    settle: float | None = None,
    timeout: float | None = None,
) -> dict[str, str | None]:
    """Fingerprints once none of ``names`` has changed for ``settle`` seconds."""
    settle = ROUTES_SETTLE_SECONDS if settle is None else settle
    timeout = ROUTES_WAIT_SECONDS if timeout is None else timeout
    clock, sleep = time.monotonic, time.sleep
    names = list(names)
    start = clock()
    current = {n: routes_fingerprint(paths, n) for n in names}
    stable_since = start
    while clock() - stable_since < settle and clock() - start < timeout:
        sleep(POLL_SECONDS)
        latest = {n: routes_fingerprint(paths, n) for n in names}
        if latest != current:
            current, stable_since = latest, clock()
    return current


def _state(manager: Any, service: str, target_name: str | None) -> str:
    try:
        return str(manager.get_container_state(service, target_name=target_name))
    except Exception:
        return "unknown"


def _is_running(manager: Any, service: str, target_name: str | None) -> bool:
    return _state(manager, service, target_name) == "running"


# Docker's states for a container that stopped by itself, or is trying to.
_CRASHED_STATES = frozenset({"exited", "dead", "restarting"})


def restart_extension(
    manager: Any,
    root: Path,
    compose_base: list[str],
    container: ExtensionContainer,
    reason: str,
    target_name: str | None = None,
) -> bool:
    """``compose restart`` this one extension's container, and say why.

    Never started when it is not running: a stopped project stays stopped.
    """
    if not _is_running(manager, container.service, target_name):
        UI.detail(
            f"Not restarting '{container.service}': it is not running ({reason})."
        )
        return False
    UI.info(f"Restarting '{container.service}': {reason}.")
    result = manager.run_command(
        [*compose_base, "restart", container.service],
        check=False,
        cwd=str(root),
        timeout=_RESTART_TIMEOUT,
    )
    if result is None:
        UI.warning(
            f"Could not restart '{container.service}'. "
            f"Run 'docker restart {container.service}' to pick up its new routes."
        )
        return False
    return True


def recreate_extension(
    manager: Any,
    root: Path,
    compose_base: list[str],
    container: ExtensionContainer,
    reason: str,
    target_name: str | None = None,
) -> bool:
    """Rebuild this one extension's image and recreate its container.

    ``--no-deps``: the service ``depends_on`` Liferay, and ``up`` would
    otherwise bring Liferay into the operation too. The caller decides
    whether the container should be touched (``_rebuildable``).
    """
    UI.info(f"Rebuilding and recreating '{container.service}': {reason}.")
    result = manager.run_command(
        [
            *compose_base,
            "up",
            "-d",
            "--no-deps",
            "--build",
            "--force-recreate",
            container.service,
        ],
        check=False,
        cwd=str(root),
        timeout=_RECREATE_TIMEOUT,
    )
    if result is None:
        UI.warning(f"Could not rebuild '{container.service}'.")
        return False
    return True


@dataclass
class PendingRedeploy:
    """An extension whose zip is about to be placed, with its routes before."""

    container: ExtensionContainer
    zip_name: str
    before: str | None


def prepare_zip_redeploy(paths: dict, zip_path: Path) -> PendingRedeploy | None:
    """Call BEFORE the zip is placed: records the routes Liferay will replace."""
    compose = paths.get("compose") or Path(paths["root"]) / "docker-compose.yml"
    container = container_for_zip(compose, zip_path)
    if container is None:
        return None
    return PendingRedeploy(
        container,
        Path(zip_path).name,
        routes_fingerprint(paths, container.routes_name),
    )


def finish_zip_redeploys(
    manager: Any,
    paths: dict,
    pending: list[PendingRedeploy],
    compose_base: list[str],
    *,
    watch_routes: bool,
    target_name: str | None = None,
    meta: dict | None = None,
) -> list[str]:
    """Rebuild and recreate each redeployed extension once its routes are in.

    ``watch_routes`` is False for a remote target: Liferay writes the routes
    on the node, so the local tree says nothing. Returns the services
    recreated.
    """
    liferay_up = _liferay_running(manager, meta, target_name)
    running = [
        p
        for p in pending
        if _rebuildable(manager, p.container.service, target_name, liferay_up)
    ]
    for p in pending:
        if p not in running:
            UI.info(
                f"Not rebuilding '{p.container.service}': the project is not "
                "running. The next 'ldm run' builds it."
            )
    if not running:
        return []

    changed: set[str] = set()
    to_watch = {
        p.container.routes_name: p.before for p in running if p.container.routes_name
    }
    if watch_routes and to_watch and liferay_up:
        UI.info(
            "Waiting up to "
            f"{int(ROUTES_WAIT_SECONDS)}s for Liferay to re-publish the routes of "
            f"{', '.join(sorted(p.container.service for p in running))}..."
        )
        changed = wait_for_routes_change(paths, to_watch)

    done = []
    for p in running:
        reason = f"{p.zip_name} was re-deployed"
        if p.container.routes_name in changed:
            reason += " and Liferay re-published its routes"
        if recreate_extension(
            manager,
            Path(paths["root"]),
            compose_base,
            p.container,
            reason,
            target_name=target_name,
        ):
            done.append(p.container.service)
    return done


def _rebuildable(
    manager: Any, service: str, target_name: str | None, liferay_up: bool
) -> bool:
    """Running, or crashed while Liferay runs.

    A redeploy is how a broken extension is fixed, so one that exited while
    the project is up is rebuilt too. Measured: an extension that failed at
    startup was skipped, behind a verbose-only message pointing at 'ldm run',
    which refuses a running project. A project that is stopped stays stopped.
    """
    state = _state(manager, service, target_name)
    return state == "running" or (liferay_up and state in _CRASHED_STATES)


def _liferay_running(manager: Any, meta: dict | None, target_name: str | None) -> bool:
    from ldm_core.utils import liferay_container_of

    if meta is None:
        return True
    return _is_running(manager, liferay_container_of(meta), target_name)


def snapshot_routes(paths: dict) -> dict[str, str | None]:
    """Every extension's routes fingerprint, keyed by routes name."""
    compose = paths.get("compose") or Path(paths["root"]) / "docker-compose.yml"
    return {
        c.routes_name: routes_fingerprint(paths, c.routes_name)
        for c in extension_containers(compose)
        if c.routes_name
    }


def restart_extensions_with_changed_routes(
    manager: Any,
    paths: dict,
    before: dict[str, str | None] | None,
    compose_base: list[str],
    target_name: str | None = None,
) -> list[str]:
    """After ``ldm run``: restart each extension whose routes changed during it.

    ``before`` is ``snapshot_routes`` from before the stack came up. An
    extension that is new in this run is absent from it, and its container
    started after Liferay was healthy, so it is compared against nothing.
    """
    if before is None:
        return []
    compose = paths.get("compose") or Path(paths["root"]) / "docker-compose.yml"
    containers = [c for c in extension_containers(compose) if c.routes_name]
    if not containers:
        return []
    after = wait_for_routes_to_settle(paths, [str(c.routes_name) for c in containers])
    restarted = []
    for c in containers:
        name = str(c.routes_name)
        if name not in before or after.get(name) is None:
            continue
        if after[name] == before[name]:
            continue
        if restart_extension(
            manager,
            Path(paths["root"]),
            compose_base,
            c,
            "Liferay re-published its routes during this run",
            target_name=target_name,
        ):
            restarted.append(c.service)
    return restarted


class RoutesWatcher:
    """The watcher's poll of every extension's routes (``ldm monitor``).

    ``poll`` is called from the watcher's main loop. A routes change restarts
    that extension once the tree has not changed for ``settle`` seconds. While
    the watcher itself is redeploying an extension's zip it is paused for that
    extension, because the redeploy recreates the container anyway.
    """

    def __init__(
        self,
        manager: Any,
        paths: dict,
        compose_base: list[str],
        target_name: str | None = None,
        settle: float | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.manager = manager
        self.paths = paths
        self.compose_base = compose_base
        self.target_name = target_name
        self.settle = ROUTES_SETTLE_SECONDS if settle is None else settle
        self.clock = clock or time.monotonic
        self.lock = threading.Lock()
        self.paused: set[str] = set()
        self.baseline: dict[str, str | None] = {}
        self.pending: dict[str, tuple[str | None, float]] = {}

    def _containers(self) -> list[ExtensionContainer]:
        compose = (
            self.paths.get("compose") or Path(self.paths["root"]) / "docker-compose.yml"
        )
        return [c for c in extension_containers(compose) if c.routes_name]

    def pause(self, service: str) -> None:
        with self.lock:
            self.paused.add(service)

    def resume(self, container: ExtensionContainer) -> None:
        """Take the routes as they are now as the new baseline."""
        with self.lock:
            self.baseline[container.service] = routes_fingerprint(
                self.paths, container.routes_name
            )
            self.pending.pop(container.service, None)
            self.paused.discard(container.service)

    def poll(self) -> list[str]:
        restarted = []
        now = self.clock()
        for c in self._containers():
            with self.lock:
                if c.service in self.paused:
                    continue
                current = routes_fingerprint(self.paths, c.routes_name)
                if c.service not in self.baseline:
                    self.baseline[c.service] = current
                    continue
                if current == self.baseline[c.service]:
                    self.pending.pop(c.service, None)
                    continue
                seen = self.pending.get(c.service)
                if seen is None or seen[0] != current:
                    self.pending[c.service] = (current, now)
                    continue
                if now - seen[1] < self.settle:
                    continue
                self.baseline[c.service] = current
                self.pending.pop(c.service, None)
            # Removed (an undeploy) is not something to restart for.
            if current is None:
                continue
            if restart_extension(
                self.manager,
                Path(self.paths["root"]),
                self.compose_base,
                c,
                f"Liferay re-published its routes (routes/default/{c.routes_name})",
                target_name=self.target_name,
            ):
                restarted.append(c.service)
        return restarted


def _started_at(manager: Any, container: str, docker_prefix: list[str]) -> float | None:
    """When Docker last started this container, as a POSIX time, or None."""
    from datetime import datetime

    out = manager.run_command(
        [*docker_prefix, "inspect", "-f", "{{.State.StartedAt}}", container],
        capture_output=True,
        check=False,
    )
    value = str(out or "").strip()
    # 2026-12-21T08:46:24.017410478Z -- nanoseconds, which Python does not parse.
    match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$", value)
    if not match or match.group(1).startswith("0001"):
        return None
    fraction = (match.group(2) or ".0")[:7]
    try:
        parsed = datetime.fromisoformat(f"{match.group(1)}{fraction}+00:00")
    except ValueError:
        return None
    return parsed.timestamp()


def _written_at(paths: dict, routes_name: str) -> float | None:
    """When Liferay last wrote any file of this routes tree, or None."""
    base = routes_dir(paths, routes_name)
    try:
        times = [p.stat().st_mtime for p in base.rglob("*") if p.is_file()]
    except OSError:
        return None
    return max(times) if times else None


def refresh_extensions_after_boot(
    manager: Any,
    paths: dict,
    compose_base: list[str],
    docker_prefix: list[str],
    meta: dict,
    target_name: str | None = None,
    timeout: float | None = None,
) -> list[str]:
    """Restart each extension that started before Liferay wrote its routes.

    LDM-#2743. Liferay writes every extension's routes on each boot, and
    creates its OAuth2 applications only after it reports healthy (measured:
    14 s later), so an extension gated on ``service_healthy`` can start first,
    find no client ID, and never ask again. Comparing the container's start
    with the tree's last write needs no record of what came before, so it
    serves ``ldm wait`` after any start or restart as well as ``ldm run``.

    Restarts only an extension whose tree was written during this boot and
    after the extension started. Local only: on a remote target Liferay
    writes the routes on the node.
    """
    from ldm_core.utils import liferay_container_of

    compose = paths.get("compose") or Path(paths["root"]) / "docker-compose.yml"
    containers = [c for c in extension_containers(compose) if c.routes_name]
    if not containers:
        return []
    booted = _started_at(manager, liferay_container_of(meta), docker_prefix)
    if booted is None:
        return []

    def published(c: ExtensionContainer) -> bool:
        written = _written_at(paths, str(c.routes_name))
        return written is not None and written >= booted

    timeout = ROUTES_WAIT_SECONDS if timeout is None else timeout
    clock, sleep = time.monotonic, time.sleep
    pending = [c for c in containers if not published(c)]
    if pending:
        UI.info(
            f"Waiting up to {int(timeout)}s for Liferay to publish the routes of "
            f"{', '.join(sorted(c.service for c in pending))}..."
        )
        deadline = clock() + timeout
        while pending and clock() < deadline:
            sleep(POLL_SECONDS)
            pending = [c for c in pending if not published(c)]
    wait_for_routes_to_settle(paths, [str(c.routes_name) for c in containers])

    restarted = []
    for c in containers:
        written = _written_at(paths, str(c.routes_name))
        if written is None or written < booted:
            continue
        if not _rebuildable(manager, c.service, target_name, True):
            continue
        started = _started_at(manager, c.service, docker_prefix)
        if started is not None and started >= written:
            continue
        UI.info(
            f"Restarting '{c.service}': it started before Liferay published its "
            "routes, so it has no current OAuth2 credentials."
        )
        result = manager.run_command(
            [*compose_base, "restart", c.service],
            check=False,
            cwd=str(paths["root"]),
            timeout=_RESTART_TIMEOUT,
        )
        if result is None:
            UI.warning(
                f"Could not restart '{c.service}'. "
                f"Run 'docker restart {c.service}' to pick up its routes."
            )
            continue
        restarted.append(c.service)
    return restarted
