"""Deferred deployment of site-initializer client extensions (LDM-#1779).

A site-initializer client extension must NOT be present in
``osgi/client-extensions/`` when the portal first starts against an empty
database. ``SiteInitializerClientExtension``'s bundle tracker opens during
portal startup, before the built-in ``welcome`` and ``cms`` site initializers
have created the Guest site's layouts, and ``ServiceContextFactory`` needs one.
Measured on DXP ``2026.q3.0``::

    ERROR bundle com.liferay.site.initializer.extender:1.0.147
      [SiteInitializerClientExtension(4567)] : The activate method has thrown
      an exception
    java.lang.RuntimeException: java.lang.NullPointerException:
      Cannot invoke "com.liferay.portal.kernel.model.Layout.getGroupId()"
      because "layout" is null
        at com.liferay.portal.util.PortalImpl.getCanonicalURL(PortalImpl.java:1556)
        at ...ServiceContextFactory._getInstance(ServiceContextFactory.java:176)
        at ...SiteResourceImpl._addGroup(SiteResourceImpl.java:482)
        at ...SiteInitializerClientExtension.addingBundle(...:94)

**The failure is silent.** The bundle still logs ``STARTED``, no site is
created, no fragments are imported, and the only sign is one stack trace among
several thousand startup lines. The same artifact dropped into the *running*
portal initialises in ~100 ms.

So ``ldm import`` stages such an artifact here instead of deploying it, and
``_wait_for_ready`` copies it into ``osgi/client-extensions/`` once the portal
is healthy. A warning alone was rejected: it would leave the consumer with a
site that silently never initialises, which is the exact class of failure this
cycle has been spent removing.

Only the *import* path defers. ``ldm deploy`` and the ``ldm dev`` file monitor
call ``_sync_cx_artifact`` with the default ``defer_site_initializers=False``,
because dropping an artifact into a portal that is already up is precisely the
moment that works.
"""

from __future__ import annotations

import json
import re
import time
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ldm_core.ui import UI
from ldm_core.workspace.metadata import zip_cx_is_service

#: The header Liferay's ``SiteInitializerClientExtension`` tracks bundles on.
#: Read out of a real built artifact --
#: ``ldm-cx-samples/client-extensions/ecopulse-site-initializer``, whose
#: ``client-extension.yaml`` declares ``type: siteInitializer`` and whose
#: ``dist/*.zip`` carries this key. The yaml is a *source* descriptor and is
#: not present in the built zip, so it cannot be the marker here.
SITE_INITIALIZER_HEADER = "Liferay-Client-Extension-Site-Initializer"

#: Where that header lives inside the built zip.
PLUGIN_PACKAGE_PROPERTIES = "WEB-INF/liferay-plugin-package.properties"

#: Staging directory, relative to the project root. ``.ldm/`` already holds
#: project-scoped LDM state (``fragment-overrides.json``) and is archived into
#: a ``.ldmp`` package wholesale, so a package built from a project whose
#: initializer has not yet been deployed carries the deferral with it. A
#: stateless package does not archive ``.ldm/``; it ships this directory
#: explicitly, every site initializer in it (``write_stateless_payload``).
DEFERRED_DIRNAME = "deferred-client-extensions"


def deferred_dir(root: Path) -> Path:
    """The staging directory for one project root."""
    return Path(root) / ".ldm" / DEFERRED_DIRNAME


#: LDM-#2619: fragment-collection zips held back from ``deploy/``. Kept apart
#: from `DEFERRED_DIRNAME` because they go back to a different directory.
DEFERRED_DEPLOY_DIRNAME = "deferred-deploy"


def deferred_deploy_dir(root: Path) -> Path:
    """Where fragment-collection zips wait out a project's first boot."""
    return Path(root) / ".ldm" / DEFERRED_DEPLOY_DIRNAME


def is_fragment_collection_zip(zip_path: Path) -> bool:
    """True for a fragment-collection export (``collection.json`` inside).

    LDM-#2619. Liferay's ``FragmentFileInstaller`` takes a zip whose
    collections carry ``collection.json`` and whose fragments carry
    ``fragment.json``. Anything else in ``deploy/`` -- the activation key, an
    LPKG, a WAR -- must never be held back. Unreadable means "not one".
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            names = {Path(n).name for n in archive.namelist()}
    except Exception:
        return False
    return "collection.json" in names or "fragment.json" in names


def is_site_initializer_zip(zip_path: Path) -> bool:
    """True when the built client-extension zip declares a site initializer.

    Keyed on the header the extender itself tracks, not on the file name and
    not on the source ``client-extension.yaml``. A zip that cannot be read is
    reported as *not* a site initializer -- deferring an artifact we failed to
    identify would change the deployment moment for extensions that are fine
    where they are.
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            raw = archive.read(PLUGIN_PACKAGE_PROPERTIES).decode(
                "utf-8", errors="replace"
            )
    except Exception:
        return False

    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip() == SITE_INITIALIZER_HEADER and value.strip():
            return True
    return False


def is_batch_zip(zip_path: Path) -> bool:
    """True when the built client-extension zip declares a batch import.

    LDM-#2614: keyed on ``Liferay-Client-Extension-Batch``, the header
    `batch_bundles` already reads. A zip that cannot be read is not one, for
    the reason `is_site_initializer_zip` gives.
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            return bool(_plugin_properties(archive).get(BATCH_HEADER))
    except Exception:
        return False


def should_defer_zip(zip_path: Path) -> bool:
    """Whether a zip must not be in ``osgi/client-extensions/`` at first boot.

    A site initializer fails silently when the portal starts with it present
    (LDM-#1779). A batch extension imports while the portal is still starting,
    and object definitions it publishes then never get their REST endpoints
    (``/o/c/...`` answers 404, LDM-#2614). Both are deployed by
    `deploy_pending` once the portal is healthy, batch first.
    """
    return is_site_initializer_zip(zip_path) or is_batch_zip(zip_path)


def hold_back_for_first_boot(root: Path) -> list[str]:
    """Stage every deferrable zip already in ``osgi/client-extensions/``.

    LDM-#2614: for a project that has not booted yet but got its zips by a
    path that defers nothing -- a samples package packed by an older LDM, or
    a zip copied in by hand. Returns the names staged. Best-effort per zip: a
    zip left in place behaves as it always did.
    """
    from ldm_core.utils import safe_move

    staged: list[str] = []
    cx_dir = Path(root) / "osgi" / "client-extensions"
    if cx_dir.is_dir():
        for zip_path in sorted(cx_dir.glob("*.zip")):
            try:
                if zip_path.is_file() and should_defer_zip(zip_path):
                    stage_for_deferred_deploy(zip_path, Path(root))
                    staged.append(zip_path.name)
            except Exception as exc:  # nosec B112 - leave this one where it is
                UI.warning(f"Could not hold back '{zip_path.name}': {exc}")

    # LDM-#2619: a fragment collection in deploy/ is imported while the
    # portal is still starting, before the company's `com.liferay.fragment`
    # resource permission exists. The import is refused ("Someone may be
    # trying to circumvent the permission checker"), Liferay still logs
    # "Deployed ... successfully", and the collection never exists.
    deploy_dir = Path(root) / "deploy"
    if deploy_dir.is_dir():
        for zip_path in sorted(deploy_dir.glob("*.zip")):
            try:
                if zip_path.is_file() and is_fragment_collection_zip(zip_path):
                    target = deferred_deploy_dir(root)
                    target.mkdir(parents=True, exist_ok=True)
                    if (target / zip_path.name).exists():
                        (target / zip_path.name).unlink()
                    safe_move(str(zip_path), str(target / zip_path.name))
                    staged.append(zip_path.name)
            except Exception as exc:  # nosec B112 - leave this one where it is
                UI.warning(f"Could not hold back '{zip_path.name}': {exc}")
    return staged


def rejected_dir(root: Path) -> Path:
    """Where an artifact LDM refuses to deploy is parked (LDM-#1962)."""
    return Path(root) / ".ldm" / "rejected-client-extensions"


def cx_service_missing_lcp_id(zip_path: Path) -> bool:
    """True when a zip is a SERVICE extension that declares no LCP.json id.

    LDM-#1962. `is_service` keys on a Dockerfile, so a zip carrying one is
    deployed as a container and needs an identity. That identity comes only
    from `LCP.json`, and every real client extension has one -- every sample in
    `ldm-cx-samples` carries both `client-extension.yaml` and `LCP.json`.

    LDM must not invent one from the directory name. Liferay names the routes
    tree it publishes from the extension's `projectName`, which routinely
    differs from the folder (`ecopulse-headless-auth` declares
    `ecopulseheadlessauth`), so a guess would bind a directory Liferay never
    writes to -- LDM-#1944's failure, arrived at deliberately.

    A zip that cannot be read is reported as fine. Refusing an artifact we
    failed to identify would block deployments that are perfectly valid, and
    the existing `is_site_initializer_zip` takes the same view for the same
    reason.
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            # LDM-#2534: `is_service` itself, not a copy of it. A Dockerfile
            # alone is not enough: a `kind: Job` (a real site initializer
            # ships both) and a static extension (every one the CX build
            # writes has a Dockerfile) are never given a container identity.
            if not zip_cx_is_service(archive):
                return False
            names = archive.namelist()
            lcp = next(
                (n for n in names if n == "LCP.json" or n.endswith("/LCP.json")),
                None,
            )
            if lcp is None:
                # No LCP.json at all: a Dockerfile with no identity beside it.
                return True
            data = json.loads(archive.read(lcp).decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                return False
            return not data.get("id")
    except Exception:
        return False


def reject_cx_artifact(zip_path: Path, root: Path, reason: str) -> Path:
    """Park an artifact LDM will not deploy, and say where it went.

    LDM-#1962. `osgi/client-extensions` is a bind mount Liferay reads from, so
    an artifact left there is deployed whatever LDM thinks of it. Moving it is
    what makes the refusal real.

    Nothing is destroyed -- the zip is moved, not deleted, so it can be
    inspected and put back once it carries what it needs.
    """
    from ldm_core.utils import safe_move

    target_dir = rejected_dir(root)
    target_dir.mkdir(parents=True, exist_ok=True)
    parked = target_dir / Path(zip_path).name
    if parked.exists():
        parked.unlink()
    safe_move(str(zip_path), str(parked))

    UI.error(
        f"Refusing to deploy client extension '{Path(zip_path).stem}': {reason}",
        details=(
            "A client extension that ships a Dockerfile is deployed as a "
            "service, and its identity comes from LCP.json. LDM will not "
            "derive it from the directory name: Liferay names the config tree "
            "it publishes from the extension's projectName, which routinely "
            "differs from the folder, so a guess binds a directory Liferay "
            "never writes to."
        ),
        tip=(
            f"The artifact was moved to {parked} and NOT deployed. Add an "
            f"LCP.json declaring its id, then deploy it again."
        ),
    )
    return parked


def stage_for_deferred_deploy(zip_path: Path, root: Path) -> Path:
    """Move ``zip_path`` into the project's deferral staging directory.

    Returns the staged path. The caller is expected to have already placed the
    expanded build context under ``client-extensions/<stem>/`` -- that folder
    is what ``scan_client_extensions`` reads to describe the extension to
    compose, and it is deliberately left in place so the deferral is invisible
    to everything except the deployment moment.
    """
    from ldm_core.utils import safe_move

    target_dir = deferred_dir(root)
    target_dir.mkdir(parents=True, exist_ok=True)
    staged = target_dir / Path(zip_path).name
    if staged.exists():
        staged.unlink()
    safe_move(str(zip_path), str(staged))
    return staged


def pending(root: Path) -> list[Path]:
    """Staged artifacts (site initializers, batch extensions) awaiting a healthy portal."""
    target_dir = deferred_dir(root)
    if not target_dir.is_dir():
        return []
    return sorted(target_dir.glob("*.zip"))


#: One task per data file. A batch client extension names its data folder in
#: ``Liferay-Client-Extension-Batch`` and its bundle in ``Bundle-SymbolicName``
#: (``WEB-INF/liferay-plugin-package.properties``). Read out of the real
#: ``ecopulse-batch.zip``: ``Bundle-SymbolicName=ecopulsebatch``,
#: ``Liferay-Client-Extension-Batch=batch/``, three data files, three tasks.
BATCH_HEADER = "Liferay-Client-Extension-Batch"
BATCH_DATA_SUFFIX = ".batch-engine-data.json"

#: ``BatchEngineImportTaskExecutorImpl`` logs, at INFO (DXP 2026.q1.14-lts)::
#:
#:   ... [SystemExecutorServiceUtil-3][BatchEngineImportTaskExecutorImpl:106]
#:   Started batch engine import task 201
#:   ... [SystemExecutorServiceUtil-3][BatchEngineImportTaskExecutorImpl:195]
#:   Finished batch engine import task 201 in 4061ms
#:
#: The thread name and the line number vary, so neither is matched. It logs
#: ``Finished`` even when the task failed -- after logging the ERROR below.
_BATCH_STARTED = re.compile(
    r"BatchEngineImportTaskExecutorImpl\b[^\]]*\]\s*"
    r"Started batch engine import task (\d+)"
)
_BATCH_FINISHED = re.compile(
    r"BatchEngineImportTaskExecutorImpl\b[^\]]*\]\s*"
    r"Finished batch engine import task (\d+)"
)
_BATCH_FAILED = "Unable to update batch engine import task"

#: How long the held-back initializers wait for batch imports. Measured: a
#: whole ecopulse-batch import takes ~5-30s; the bound is for a task that
#: never logs ``Finished`` (one early-return path in the executor does not).
BATCH_WAIT_SECONDS = 300
BATCH_POLL_SECONDS = 5
#: How long "bundle started, nothing running" must hold, unchanged, before
#: the initializers go in. A batch extension's tasks may begin just after its
#: ``STARTED`` line -- measured under 1s in the pre.9 checks.
BATCH_SETTLE_SECONDS = 10


def _plugin_properties(archive: zipfile.ZipFile) -> dict[str, str]:
    try:
        raw = archive.read(PLUGIN_PACKAGE_PROPERTIES).decode("utf-8", errors="replace")
    except KeyError:
        return {}
    props: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        props[key.strip()] = value.strip()
    return props


def batch_bundles(cx_dir: Path) -> list[tuple[str | None, int]]:
    """``(Bundle-SymbolicName, data files)`` for each deployed batch extension."""
    bundles: list[tuple[str | None, int]] = []
    for archive_path in sorted(Path(cx_dir).glob("*.zip")):
        try:
            with zipfile.ZipFile(archive_path, "r") as archive:
                props = _plugin_properties(archive)
                folder = props.get(BATCH_HEADER)
                if not folder:
                    continue
                folder = folder.rstrip("/") + "/"
                count = sum(
                    1
                    for name in archive.namelist()
                    if name.startswith(folder) and name.endswith(BATCH_DATA_SUFFIX)
                )
        except Exception:
            continue
        if count:
            bundles.append((props.get("Bundle-SymbolicName") or None, count))
    return bundles


def expected_batch_tasks(cx_dir: Path) -> int:
    """How many batch import tasks the deployed client extensions will run."""
    return sum(count for _name, count in batch_bundles(cx_dir))


def _bundle_started_at(log: str, name: str) -> int | None:
    """Offset of ``STARTED <name>_<version>`` in ``log``, or None."""
    match = re.search(
        r"BundleStartStopLogger\b[^\]]*\]\s*STARTED " + re.escape(name) + r"_",
        log,
    )
    return match.start() if match else None


def batch_imports_done(
    log: str, bundles: Sequence[tuple[str | None, int]]
) -> tuple[bool, int, int, tuple[int, int]]:
    """``(quiet, finished, expected, signature)`` for this boot's log. LDM-#2578.

    ``quiet`` is True when every batch bundle has logged ``STARTED`` and every
    import task started this boot has finished. ``signature`` changes
    whenever a task starts or finishes, so the caller can require ``quiet`` to
    hold, unchanged, for a settle period (see `wait_for_batch_imports`).

    Two orders were measured, and neither can be counted on:

    - pre.8: Liferay runs import tasks of its own at startup, before any batch
      extension -- five of them -- so a plain count of ``Finished`` lines was
      met before ``ecopulsebatch`` had started. The ``STARTED`` line is
      therefore required.
    - pre.9: a batch extension imports during bundle activation, and
      ``BundleStartStopLogger`` logs ``STARTED`` only once ``activate()``
      returns. On one boot the tasks ran after the line; on another they had
      finished 1 ms before it. So the tasks are not looked for on either side
      of the line: the line proves the bundle activated, and "nothing still
      running" (whatever started it) is what makes it safe.
    """
    expected = sum(count for _name, count in bundles)
    started = set(_BATCH_STARTED.findall(log))
    finished = set(_BATCH_FINISHED.findall(log))
    signature = (len(started), len(finished))
    all_started = all(
        name is None or _bundle_started_at(log, name) is not None
        for name, _count in bundles
    )
    quiet = all_started and started <= finished
    return quiet, len(finished & started), expected, signature


def _portal_container(project_meta: dict, root: Path) -> tuple[list[str], str]:
    from ldm_core.docker_service import DockerService
    from ldm_core.utils import liferay_container_of

    prefix = DockerService.get_docker_cmd_prefix(project_meta.get("target"))
    return prefix, liferay_container_of(project_meta) or Path(root).name


#: LDM-#2628: every Docker call the first-boot waits make is bounded. Their
#: deadlines are checked between polls, so one `docker logs` that stalled (a
#: slow CI runner) blocked a run for 39 minutes, past every deadline. A call
#: that times out reads as "nothing yet" and the loop reaches its deadline.
DOCKER_READ_TIMEOUT = 60


def _portal_started_at(manager: Any, project_meta: dict, root: Path) -> str | None:
    """The container's ``.State.StartedAt``, or None (LDM-#2346's reading).

    ``docker logs`` on a restarted container includes the earlier runs, whose
    ``Finished`` lines would release the initializers before this boot's
    batch has run.
    """
    from ldm_core.runtime.readiness import parse_started_at

    prefix, container = _portal_container(project_meta, root)
    try:
        return parse_started_at(
            manager.run_command(
                [*prefix, "inspect", "-f", "{{.State.StartedAt}}", container],
                check=False,
                timeout=DOCKER_READ_TIMEOUT,
            )
        )
    except Exception:
        return None


def _read_portal_log(
    manager: Any, project_meta: dict, root: Path, started_at: str | None
) -> str:
    prefix, container = _portal_container(project_meta, root)
    window = ["--since", started_at] if started_at else []
    try:
        out = manager.run_command(
            [*prefix, "logs", *window, container],
            check=False,
            capture_output=True,
            merge_stderr=True,
            timeout=DOCKER_READ_TIMEOUT,
        )
    except Exception:
        return ""
    return out if isinstance(out, str) else ""


def wait_for_batch_imports(
    manager: Any,
    root: Path,
    cx_dir: Path,
    project_meta: dict,
    timeout: float = BATCH_WAIT_SECONDS,
    poll: float = BATCH_POLL_SECONDS,
    settle: float | None = None,
) -> bool:
    """Wait until the batch client extensions' import tasks have finished.

    LDM-#2578: held-back initializers were deployed the moment the portal was
    healthy. A batch extension may still be importing object definitions then,
    and a display page template imported before its object's fields are
    published loses its mappings -- seen as EcoPulse's Energy Sector page
    rendering "Sector Name" in 2 of 7 boots.

    Counts finished tasks against the data files deployed, rather than
    waiting for "no task running": the tasks run one after another with gaps
    of a few hundred ms between them, when nothing is running yet more is to
    come. It waits instead until every batch bundle has started and nothing
    is importing, held unchanged for ``settle`` seconds (see
    `batch_imports_done`). Returns False on timeout; the caller deploys
    anyway, as before.
    """
    bundles = batch_bundles(cx_dir)
    expected = sum(count for _name, count in bundles)
    if expected == 0:
        return True
    if settle is None:
        settle = BATCH_SETTLE_SECONDS

    deadline = time.monotonic() + timeout
    announced = False
    warned_failure = False
    # This boot only: an earlier run's imports must not count.
    started_at = _portal_started_at(manager, project_meta, root)
    quiet_since: float | None = None
    quiet_signature: tuple[int, int] | None = None
    while True:
        log = _read_portal_log(manager, project_meta, root, started_at)
        quiet, finished, _expected, signature = batch_imports_done(log, bundles)
        now = time.monotonic()
        if not quiet or signature != quiet_signature:
            # Anything starting or finishing restarts the settle period.
            quiet_since = now if quiet else None
            quiet_signature = signature if quiet else None
        done = quiet_since is not None and now - quiet_since >= settle
        if _BATCH_FAILED in log and not warned_failure:
            warned_failure = True
            UI.warning(
                "A batch client extension import task failed (see the Liferay "
                "log: 'Unable to update batch engine import task'). Site "
                "initializers that use what it imports may be incomplete."
            )
        if done:
            return True
        if now >= deadline:
            UI.warning(
                f"Batch imports did not finish within {int(timeout)}s "
                f"({finished} import task(s) finished this boot, "
                f"{expected} expected from batch extensions); deploying the "
                "site initializer(s) anyway."
            )
            return False
        if not announced:
            announced = True
            UI.info(
                f"Waiting for {expected} batch import task(s) to finish before "
                "deploying site initializer(s)..."
            )
        time.sleep(poll)


#: ``BundleSiteInitializer`` logs one line per site it finishes (DXP
#: 2026.q1.14-lts, measured in the pre.10 checks)::
#:
#:   ... [fileinstall-directory-watcher][BundleSiteInitializer:554]
#:   Initialized EcoPulse Smart City for group 34906 in 5339 ms
#:
#: Keyed on this, not on the bundle's ``STARTED`` line: ``Initializing ...``
#: came 29s BEFORE ``STARTED ecopulsesiteinitializer`` on one boot and after it
#: on another.
_SITE_INITIALIZED = re.compile(
    r"BundleSiteInitializer\b[^\]]*\]\s*Initialized (.+?) for group (\d+) in \d+ ms"
)
#: The line it logs when it starts on a site (same build)::
#:
#:   ... [BundleSiteInitializer:536] Initializing EcoPulse Smart City for group 34906
_SITE_INITIALIZING = re.compile(
    r"BundleSiteInitializer\b[^\]]*\]\s*Initializing (.+?) for group (\d+)\s*$",
    re.MULTILINE,
)
SITE_INITIALIZER_WAIT_SECONDS = 300

#: LDM-#2668: the JVM's own warning when its code cache fills, which it prints
#: to the container log as ``OpenJDK 64-Bit Server VM warning: CodeCache is
#: full. Compiler has been disabled.`` (or ``CodeHeap 'non-profiled nmethods'
#: is full`` with a segmented cache). The same shape as the general hint in
#: ``utils.py``.
_CODE_CACHE_FULL = re.compile(r"CodeCache is full|CodeHeap '[^']*' is full")

#: LDM-#2659: Tomcat's main class, which ``jcmd`` accepts in place of a PID.
#: The image has ``jcmd`` (``/usr/bin/jcmd``) but no ``ps`` or ``pgrep``, so
#: the PID could not be looked up any other way. Measured on
#: ``liferay/dxp:2026.q1.14-lts`` and ``2026.q4.0``: ``jcmd -l`` lists
#: ``55 org.apache.catalina.startup.Bootstrap start``.
_PORTAL_MAIN_CLASS = "org.apache.catalina.startup.Bootstrap"
THREAD_DUMP_MARKER = "Full thread dump"


def initialized_sites(log: str) -> int:
    """How many ``Initialized <site> for group <id> in <n> ms`` lines ``log`` holds."""
    return len(_SITE_INITIALIZED.findall(log))


def code_cache_filled(log: str) -> bool:
    """Whether the JVM logged that its code cache filled up. LDM-#2668."""
    return bool(_CODE_CACHE_FULL.search(log))


def unfinished_sites(log: str) -> list[str]:
    """Sites ``log`` shows initialisation starting for but never finishing.

    LDM-#2659: a samples boot on v2.27.2 had EcoPulse stop part-way through its
    import with no error logged, and the timeout said only ``(1 of 2)``.
    """
    finished = {(m.group(1), m.group(2)) for m in _SITE_INITIALIZED.finditer(log)}
    stalled: list[str] = []
    for m in _SITE_INITIALIZING.finditer(log):
        name = m.group(1).strip()
        if (name, m.group(2)) not in finished and name not in stalled:
            stalled.append(name)
    return stalled


def capture_thread_dump(manager: Any, project_meta: dict, root: Path) -> Path | None:
    """Write a thread dump of the portal JVM to ``<root>/logs``. LDM-#2659.

    Taken with ``jcmd`` inside the container rather than ``docker kill
    --signal=QUIT``: PID 1 is ``tini`` running the entrypoint script, and a
    signal that reaches a shell instead of the JVM could stop the container.
    Returns the file written, or None if no dump could be taken.
    """
    prefix, container = _portal_container(project_meta, root)
    try:
        out = manager.run_command(
            [*prefix, "exec", container, "jcmd", _PORTAL_MAIN_CLASS, "Thread.print"],
            check=False,
            capture_output=True,
            merge_stderr=True,
            timeout=DOCKER_READ_TIMEOUT,
        )
    except Exception:
        return None
    if not isinstance(out, str) or THREAD_DUMP_MARKER not in out:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    try:
        log_dir = Path(root) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"ldm-thread-dump-{stamp}.txt"
        path.write_text(out, encoding="utf-8")
    except OSError:
        return None
    return path


def wait_for_site_initializers(
    manager: Any,
    root: Path,
    project_meta: dict,
    baseline: int,
    count: int,
    timeout: float | None = None,
    poll: float = BATCH_POLL_SECONDS,
    deployed: Sequence[str] = (),
) -> bool:
    """Wait for ``count`` more sites to finish initialising. LDM-#2587.

    Deploying a held-back initializer only copies its zip into
    ``osgi/client-extensions``. Fragment overrides were applied straight after
    and then overwritten when the initializer imported its pages -- in the
    pre.10 checks ``ldm run`` returned 27s before EcoPulse's
    ``addOrUpdateLayoutsContent``. Returns False on timeout; the caller
    patches anyway, as before.
    """
    if timeout is None:
        timeout = SITE_INITIALIZER_WAIT_SECONDS
    started_at = _portal_started_at(manager, project_meta, root)
    deadline = time.monotonic() + timeout
    while True:
        log = _read_portal_log(manager, project_meta, root, started_at)
        done = initialized_sites(log) - baseline
        if done >= count:
            return True
        if time.monotonic() >= deadline:
            _report_site_initializer_timeout(
                manager, root, project_meta, log, timeout, done, count, deployed
            )
            return False
        time.sleep(poll)


def _report_site_initializer_timeout(
    manager: Any,
    root: Path,
    project_meta: dict,
    log: str,
    timeout: float,
    done: int,
    count: int,
    deployed: Sequence[str],
) -> None:
    """Say which site is missing, and keep a thread dump of why. LDM-#2659."""
    UI.warning(
        f"Site initializer(s) did not finish within {int(timeout)}s "
        f"({max(done, 0)} of {count}); applying fragment overrides anyway."
    )
    stalled = unfinished_sites(log)
    if stalled:
        UI.warning(
            "Started initialising but never finished: " + ", ".join(stalled) + "."
        )
    if len(stalled) < count - max(done, 0):
        what = f" (deployed: {', '.join(deployed)})" if deployed else ""
        UI.warning(
            f"{count - max(done, 0) - len(stalled)} site initializer(s) never "
            f"started initialising{what}."
        )
    if code_cache_filled(log):
        # LDM-#2668: in ldm-cx-samples CI the initializer aborted silently,
        # with its group rolled back and nothing stuck in the thread dump, in
        # 2 of the 3 boots where the cache filled during the import. A
        # contributing factor rather than a proven cause, so it is worded as
        # one.
        name = Path(root).name
        UI.warning(
            "The JVM code cache filled up while Liferay was starting "
            "('CodeCache is full'), which can make a site initializer stop "
            "without logging an error. To give it the full cache: "
            f"'ldm stop {name}', then "
            f"'ldm run {name} --jvm-tiered-stop-at-level false'."
        )
    dump = capture_thread_dump(manager, project_meta, root)
    if dump is not None:
        UI.info(f"Thread dump of the portal saved to {dump}")
    else:
        UI.warning("Could not take a thread dump of the portal (jcmd failed).")


def deploy_pending(
    manager: Any, root: Path, paths: dict, project_meta: dict
) -> list[str]:
    """Copy every staged initializer into ``osgi/client-extensions/``.

    Called once the portal is healthy. Returns the names deployed, so the
    caller can stay quiet when there was nothing to do.

    The OAuth URL rewrite that ``scan_client_extensions`` performs at compose
    time is applied here instead, because it only ever runs against a zip that
    is already in ``osgi/client-extensions/`` and a deferred artifact is not
    there yet. Skipping it would trade one silent failure for another: a
    site-initializer bundling an ``oAuthApplicationHeadlessServer`` would get
    ``localhost`` URLs on a project served under a custom host name.
    """
    staged = pending(root)
    fragments = sorted(deferred_deploy_dir(root).glob("*.zip"))
    if not staged and not fragments:
        return []

    cx_dir = paths["cx"]
    cx_dir.mkdir(parents=True, exist_ok=True)
    host_name = project_meta.get("host_name") or "localhost"

    # LDM-#2614: held-back batch extensions go in first, on the running
    # portal, so the objects they publish get their REST endpoints.
    batches = [a for a in staged if is_batch_zip(a)]
    staged = [a for a in staged if a not in batches]
    deployed_batches: list[str] = []
    if batches:
        UI.info(
            "Deploying batch client extension(s) held back from the first boot: "
            + ", ".join(a.name for a in batches)
        )
        deployed_batches = _deploy_staged(manager, batches, cx_dir, host_name, root)

    # LDM-#2578: not while a batch extension is still importing what the
    # initializer's display pages map to.
    wait_for_batch_imports(manager, root, cx_dir, project_meta)

    # LDM-#2619: fragment collections, once the company's permissions exist,
    # and before the initializers whose pages may use them.
    deployed_fragments: list[str] = []
    if fragments:
        deployed_fragments = _deploy_fragment_collections(
            manager, root, paths, project_meta, fragments
        )
    deployed_batches += deployed_fragments
    if not staged:
        return deployed_batches

    # LDM-#2587: what this boot has already initialised, so the wait below
    # counts only the sites these artifacts create. An unreadable log (no
    # container to ask) cannot be observed, so it is not waited on.
    before_log = _read_portal_log(
        manager, project_meta, root, _portal_started_at(manager, project_meta, root)
    )
    baseline = initialized_sites(before_log) if before_log else None

    # `UI.info`, not `UI.detail`. Site initialisation takes tens of seconds
    # after this point and creates a site the user is waiting for, so a
    # default run that said nothing here would look like the boot had simply
    # finished with no site -- which is the symptom this whole change exists
    # to remove. LDM-#1728 is the same lesson: a poll rendered with `UI.detail`
    # is invisible on a default run and indistinguishable from a hang.
    UI.info(
        "Deploying site initializer(s) held back from the first boot: "
        + ", ".join(a.name for a in staged)
    )

    deployed = _deploy_staged(manager, staged, cx_dir, host_name, root)

    if deployed and baseline is not None:
        UI.info(
            f"Waiting for {len(deployed)} site initializer(s) to finish before "
            "applying fragment overrides..."
        )
        wait_for_site_initializers(
            manager, root, project_meta, baseline, len(deployed), deployed=deployed
        )
    return deployed_batches + deployed


def _deploy_staged(
    manager: Any, artifacts: Sequence[Path], cx_dir: Path, host_name: str, root: Path
) -> list[str]:
    """Move staged zips into ``osgi/client-extensions/``, rewriting OAuth URLs."""
    deployed: list[str] = []
    for artifact in artifacts:
        try:
            rewrite = getattr(
                getattr(manager, "workspace", None), "_rewrite_oauth_urls_in_zip", None
            )
            if callable(rewrite):
                rewrite(
                    artifact,
                    host_name,
                    artifact.stem.lower().replace("_", "-"),
                    root,
                )
            from ldm_core.utils import safe_move

            destination = cx_dir / artifact.name
            if destination.exists():
                destination.unlink()
            safe_move(str(artifact), str(destination))
            deployed.append(artifact.name)
        except Exception as exc:
            UI.error(
                f"  ! Failed to deploy deferred client extension {artifact.name}: {exc}"
            )
    return deployed


#: ``FragmentFileInstaller`` logs, once it has imported a zip (DXP
#: 2026.q1.14-lts, ldm-cx-samples CI run 47327089336)::
#:
#:   ... [fileinstall-directory-watcher][FragmentFileInstaller:88]
#:   Deployed responsive-menus.zip successfully
#:
#: It logs this even when the import was refused, so it marks "processed",
#: not "imported". On a held-back first boot the refusal cannot happen.
FRAGMENT_WAIT_SECONDS = 120


def _fragment_deployed(log: str, name: str) -> bool:
    return (
        re.search(
            r"FragmentFileInstaller\b[^\]]*\]\s*Deployed "
            + re.escape(name)
            + r" successfully",
            log,
        )
        is not None
    )


def _deploy_fragment_collections(
    manager: Any,
    root: Path,
    paths: dict,
    project_meta: dict,
    fragments: Sequence[Path],
    timeout: float = FRAGMENT_WAIT_SECONDS,
    poll: float = BATCH_POLL_SECONDS,
) -> list[str]:
    """Put held-back fragment zips back in ``deploy/`` and wait for the import.

    LDM-#2619. ``deploy/`` is the mounted auto-deploy directory, scanned at
    runtime, so dropping a zip there is the stock route. Returns the names
    put back. Waits until Liferay logs each one as deployed, so the site
    initializers that follow can use the fragments; on timeout it warns and
    carries on, as the batch wait does.
    """
    from ldm_core.utils import safe_move

    deploy_dir = Path(paths.get("deploy") or Path(root) / "deploy")
    deploy_dir.mkdir(parents=True, exist_ok=True)
    UI.info(
        "Deploying fragment collection(s) held back from the first boot: "
        + ", ".join(f.name for f in fragments)
    )
    deployed: list[str] = []
    for artifact in fragments:
        try:
            safe_move(str(artifact), str(deploy_dir / artifact.name))
            deployed.append(artifact.name)
        except Exception as exc:
            UI.error(f"  ! Failed to deploy fragment collection {artifact.name}: {exc}")
    if not deployed:
        return deployed

    started_at = _portal_started_at(manager, project_meta, root)
    deadline = time.monotonic() + timeout
    while True:
        log = _read_portal_log(manager, project_meta, root, started_at)
        if log and all(_fragment_deployed(log, name) for name in deployed):
            return deployed
        if not log or time.monotonic() >= deadline:
            if log:
                UI.warning(
                    f"Fragment collection(s) not reported deployed within "
                    f"{int(timeout)}s: {', '.join(deployed)}. Continuing."
                )
            return deployed
        time.sleep(poll)
