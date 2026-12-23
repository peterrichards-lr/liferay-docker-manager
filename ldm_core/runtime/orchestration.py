import contextlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

from ldm_core.handlers.base import BaseHandler
from ldm_core.ui import UI
from ldm_core.utils import (
    ProjectLock,
    announce_remote_targets,
    get_actual_home,
    get_compose_cmd,  # noqa: F401 -- kept as the mock injection point several
    # test files patch (`ldm_core.runtime.orchestration.get_compose_cmd`),
    # even though no code in this module calls it directly anymore.
    shared_database_name,
)

# LDM-#1421: bound the Docker calls on the paths users touch most.
#
# `start`, `stop`, `restart` and `down` had nine unbounded `run_command` calls,
# every one of which can contact a daemon that may never answer. LDM-#1410
# showed the cost: a stalled socket wedged `ldm restore` for 84 minutes across
# three machines, unkillable with Ctrl+C, because nothing bounded the call.
#
# The point is as much attribution as recovery. Unbounded, a stalled daemon is
# indistinguishable from LDM being slow. Bounded, it reports
# `Command timed out after Ns: docker ...`, naming the step and the daemon --
# which is what turned that 84-minute mystery into a one-line diagnosis.
#
# Sized to the operation and deliberately generous: `compose down` on a large
# stack legitimately takes a while, and the goal is to bound these at all, not
# to be strict. Follows the pattern of snapshot/database.py (#1410) and
# handlers/infra.py (#1413) -- named constants with the reasoning recorded,
# rather than magic numbers at the call sites.
_COMPOSE_LIFECYCLE_TIMEOUT = 300  # compose start/stop/restart/down
_COMPOSE_DEPLOY_TIMEOUT = 600  # compose up -d <svc> -- may pull an image
_DOCKER_PROBE_TIMEOUT = 30  # ps/volume ls -- local queries that answer or do not
_DOCKER_REMOVE_TIMEOUT = 60  # rm -f / volume rm -f


def _volume_sizes(manager, docker_prefix):
    """Best-effort {volume_name: size_bytes} from `docker system df -v`.

    Sizes are not available from `docker volume ls`/`inspect` -- only the `df`
    scan knows them, and on a machine with hundreds of build-cache entries that
    scan is not free. So this is advisory: any failure returns {} and the caller
    reports a count without a size, rather than failing a teardown over a
    cosmetic number.
    """
    try:
        out = manager.run_command(
            [*docker_prefix, "system", "df", "-v", "--format", "{{json .Volumes}}"],
            check=False,
            capture_output=True,
            timeout=_DOCKER_PROBE_TIMEOUT,
        )
        if not out:
            return {}
        sizes = {}
        for entry in json.loads(out.strip()):
            name = entry.get("Name")
            raw = entry.get("Size")
            if not name or not raw:
                continue
            sizes[name] = raw
        return sizes
    except Exception:
        return {}


# LDM-#2118: every target a bare `reset all` is responsible for. `db` was
# absent, so the database volume was never considered -- see
# `_reset_volume_for` for why its name does not follow the others'.
_RESET_ALL_TARGETS = ("data", "logs", "state", "db", "global-search")

# LDM-#2127: every target the CLI advertises. `target` is a bare positional
# with no argparse `choices=`, so before this existed ANY string was accepted
# and reported success -- `ldm reset demo banana` wiped nothing and printed
# "reset successful". Rejecting the unknown is what would have surfaced the
# rest of #2127 years earlier, so it is the part to keep even if the targets
# below change.
_RESET_KNOWN_TARGETS = (
    "data",
    "logs",
    "state",
    "db",
    "search",
    "global-search",
    "all",
)

# LDM-#2127: advertised, with no implementation, and not implementable the way
# the others are. A sidecar Elasticsearch runs INSIDE the Liferay container and
# exists only while that container runs -- but `reset` stops the stack before
# it wipes anything, so by the time a wipe would happen there is no endpoint
# left to delete indices through. Its on-disk files live in the project's own
# data volume, which `reset data` already removes.
#
# Refused rather than silently succeeding, and deliberately NOT withdrawn from
# the CLI: whether to implement it against the sidecar port or drop the target
# is a maintainer's decision, and a refusal keeps both open while making the
# command honest today.
_RESET_UNIMPLEMENTED_TARGETS = ("search",)


def _parse_reset_targets(target):
    """Expand `all`, split the comma form, and reject anything unrecognised.

    LDM-#2127. Returns an ordered, de-duplicated list. Raises `ValueError`
    with a user-facing message rather than calling `UI.die`, so the parsing is
    testable without a process exit -- the caller turns it into exit 1
    (Generic/Validation Error, per the exit-code contract: a bad target is
    user input, not an infrastructure fault).

    The comma form is documented -- `ldm reset demo search,db` appears in
    `docs/how-to/data_management.md` -- and was never parsed: `[target]` made
    the whole string one literal target, matching nothing, resetting neither.
    """
    raw = [part.strip() for part in str(target or "").split(",")]
    requested = [part for part in raw if part]
    if not requested:
        raise ValueError(
            f"No reset target given. Valid targets: {', '.join(_RESET_KNOWN_TARGETS)}."
        )

    unknown = [t for t in requested if t not in _RESET_KNOWN_TARGETS]
    if unknown:
        raise ValueError(
            f"Unknown reset target(s): {', '.join(unknown)}. "
            f"Valid targets: {', '.join(_RESET_KNOWN_TARGETS)}."
        )

    unimplemented = [t for t in requested if t in _RESET_UNIMPLEMENTED_TARGETS]
    if unimplemented:
        raise ValueError(
            f"Reset target '{unimplemented[0]}' is not implemented. A sidecar "
            "Elasticsearch runs inside the Liferay container and is gone by the "
            "time reset wipes anything; its indices live in the project's data "
            "volume, so 'ldm reset <project> data' removes them. Use "
            "'global-search' for the shared search node."
        )

    expanded = []
    for t in requested:
        for resolved in _RESET_ALL_TARGETS if t == "all" else (t,):
            if resolved not in expanded:
                expanded.append(resolved)
    return expanded


def _reset_volume_for(target, container_name, meta):
    """The named volume a reset target owns, or None if it owns none.

    LDM-#2118. `data` and `state` follow `<container>-<target>`, which is
    LDM-369's hybrid mount strategy. The database does not: `_build_db_service`
    names its volume `<db_container>-db-data`, where db_container is
    `db_container_name` or `<project>-db`. For a project `devcon2026` that is
    `devcon2026-db-db-data`.

    Nothing in the reset path matched that shape. `reset all` removed
    `<project>-data` and `<project>-state`, reported success, and left the
    full PGDATA behind; `reset db` -- advertised in the CLI help -- did
    nothing at all, because `setup_paths` has no `db` key either, so neither
    the volume branch nor the directory branch had anything to act on.

    Returned regardless of database mode. The caller probes Docker for the
    volume before removing it, and a shared-database project simply has none,
    so resolving the mode here would add a second thing to keep in step with
    the composer for no gain.
    """
    if target in ("data", "state"):
        return f"{container_name}-{target}"
    if target == "db":
        from ldm_core.utils import sanitize_id

        db_container = sanitize_id(
            (meta or {}).get("db_container_name") or f"{container_name}-db"
        )
        return f"{db_container}-db-data"
    return None


def _sweep_project_volumes(
    manager, docker_prefix, this, others=(), consider_ambiguous=True
):
    """Removes the volumes belonging to a project being deleted (LDM-#1414).

    `compose down -v` removes the volumes a compose file declares, but it cannot
    run when that file is missing, and then volumes are stranded. This finds
    them by ownership, not by name filter (LDM-#2777): see
    `ldm_core/runtime/ownership.py` for the order of evidence.

    - OWNED volumes are removed.
    - FOREIGN volumes are never touched. Before #2777 a `name=^<project>-`
      filter removed `demo-staging`'s volumes, database included, when `demo`
      was deleted.
    - AMBIGUOUS volumes -- unlabelled, named like this project, but not a name
      it declares -- are listed and need their own answer, default No. Under
      `-y` they are skipped with a warning: skipping leaves disk space to
      reclaim with `ldm prune --legacy-volumes`, deleting would lose data, and
      prune already treats name-only evidence the same way.

    Never raises: a teardown that fails because cleanup failed is worse than one
    that leaves a volume behind and says so. Bounded with the LDM-#1421
    constants.
    """
    from ldm_core.runtime.ownership import AMBIGUOUS, FOREIGN, OWNED, resolve

    try:
        found = resolve(
            manager, docker_prefix, "volume", this, others, _DOCKER_PROBE_TIMEOUT
        )
    except Exception as e:
        UI.debug(f"Volume sweep lookup failed for '{this.stem}': {e}")
        return

    for name in found[FOREIGN]:
        UI.detail(f"  Leaving volume '{name}': it belongs to another project.")

    to_remove = list(found[OWNED])
    # After a successful `compose down -v` the project's declared volumes are
    # already gone, so a name-only match is nothing this teardown created.
    ambiguous = found[AMBIGUOUS] if consider_ambiguous else []
    if ambiguous:
        UI.warning(
            f"{len(ambiguous)} unlabelled volume(s) are named like '{this.stem}' "
            "but cannot be proven to be its:"
        )
        for name in ambiguous:
            print(f"    {UI.CYAN}{name}{UI.COLOR_OFF}")
        if getattr(manager, "non_interactive", False):
            UI.warning(
                "  Left in place. Remove them with 'ldm prune --legacy-volumes' "
                "once you know they are not needed."
            )
        elif UI.confirm("Remove these volumes as well?", "N"):
            to_remove.extend(ambiguous)

    if not to_remove:
        return

    sizes = _volume_sizes(manager, docker_prefix)

    removed = []
    for name in to_remove:
        try:
            res = manager.run_command(
                [*docker_prefix, "volume", "rm", name],
                check=False,
                capture_output=True,
                timeout=_DOCKER_REMOVE_TIMEOUT,
            )
            if res is not None:
                removed.append(name)
        except Exception as e:
            UI.debug(f"Could not remove volume '{name}': {e}")

    if not removed:
        # In use by another container, most likely. Say so: an invisible
        # failure here is what #1414 is about.
        UI.warning(
            f"Could not remove {len(to_remove)} volume(s) for '{this.stem}'; "
            "they may still be in use. Run 'ldm prune' once nothing needs them."
        )
        return

    reclaimed = ", ".join(s for s in (sizes.get(n) for n in removed) if s)
    if reclaimed:
        UI.success(f"Removed {len(removed)} volume(s) for '{this.stem}' ({reclaimed}).")
    else:
        UI.success(f"Removed {len(removed)} volume(s) for '{this.stem}'.")
    for name in removed:
        UI.detail(f"  - {name}")


def _sweep_project_containers(manager, docker_prefix, this, others=()):
    """Force-removes leftover containers this project owns (LDM-#888, #2777).

    Only OWNED containers: every compose container carries the compose project
    label, so a container never needs a name prefix to be found, and an
    unlabelled one is ours only if its name is one we declare (the share
    inspector proxy, for instance). Before #2777 a `name=^/<project>-` filter
    removed `demo-staging`'s containers on every `ldm rm`/`down`/`reset` of
    `demo`. Never raises.
    """
    from ldm_core.runtime.ownership import FOREIGN, OWNED, resolve

    try:
        found = resolve(
            manager, docker_prefix, "container", this, others, _DOCKER_PROBE_TIMEOUT
        )
    except Exception as e:
        UI.debug(f"Standalone container sweeper warning for '{this.stem}': {e}")
        return
    for name in found[FOREIGN]:
        UI.detail(f"  Leaving container '{name}': it belongs to another project.")
    if found[OWNED]:
        try:
            manager.run_command(
                [*docker_prefix, "rm", "-f", *found[OWNED]],
                check=False,
                capture_output=True,
                timeout=_DOCKER_REMOVE_TIMEOUT,
            )
        except Exception as e:
            UI.debug(f"Standalone container sweeper warning for '{this.stem}': {e}")


class OrchestrationService(BaseHandler):
    """Orchestration service for runtime operations."""

    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager

    def cmd_run(
        self,
        project_id=None,
        is_restart=False,
        no_up=None,
        browser=None,
        **kwargs,
    ):
        """Main entry point for starting or updating a project stack."""
        from ldm_core.pipelines.run import RunPipelineContext, create_run_pipeline

        pipeline = create_run_pipeline()
        context = RunPipelineContext(
            self.manager,
            project_id=project_id,
            is_restart=is_restart,
            no_up=no_up,
            browser=browser,
            **kwargs,
        )
        return pipeline.run(context)

    def cmd_start(  # noqa: C901, PLR0912, PLR0915
        self,
        project_id=None,
        service=None,
        all_projects=False,
        clean_state=False,
        force_recreate=False,
        share_options=None,
    ):
        """Starts project containers.

        `share_options` (LDM-#2010) is the `--share*` flags as a dict, or None
        when sharing was not asked for. Sharing here is **auxiliary**: the
        project starts, and then it is shared. `ldm start --share` is
        `ldm start` followed by `ldm share start`, and saves the second
        command rather than changing what either one does.

        Its keys are `ShareService.cmd_start()` parameter names and are
        splatted into it once the containers are up, so the two signatures
        cannot drift apart silently the way hand-copied arguments would.
        """
        # LDM-#2010: refused up front, not after the work. A tunnel leases one
        # subdomain and forwards to one target, so there is no reading of
        # `--share --all` that does what it says -- and finding that out after
        # N projects had already been started would be worse than useless.
        if share_options and all_projects:
            UI.die(
                "--share cannot be combined with --all.",
                details=(
                    "A tunnel leases one subdomain and forwards to one "
                    "project; there is no sensible way to share several."
                ),
                tip="Name the project: ldm start <project> --share",
            )

        targets = []
        if all_projects:
            targets = [r["path"] for r in self.manager.find_dxp_roots()]
        else:
            root = self.manager.detect_project_path(project_id, fatal=False)
            if not root:
                UI.die(
                    "Project not found or not initialized. Please use 'ldm run' to initialize and configure a new project."
                )
            targets = [root]

        if not targets:
            UI.detail("No projects found to start.")
            return

        announce_remote_targets(self.manager, targets)

        capture = not (UI.INFO_MODE or UI.VERBOSE)
        # LDM-#1343: batch mode must not abandon the remaining projects.
        failures = []
        for root in targets:
            UI.detail(f"Starting project: {root.name}...")
            meta = self.manager.read_meta(root)
            # LDM-#1324: `start` bypasses the run pipeline entirely, so a
            # project started but never `run` here stayed absent from the
            # registry and was findable only from the right directory.
            # Best-effort: failing to record it must not block the start.
            with contextlib.suppress(Exception):
                self.manager.register_project(
                    meta.get("liferay_container_name")
                    or meta.get("container_name")
                    or root.name,
                    root,
                    host_name=meta.get("host_name"),
                )
            target_name = getattr(self.manager, "target", None) or meta.get("target")
            if target_name:
                from ldm_core.config import sync_project_to_target

                sync_project_to_target(root, target_name=target_name)

            from ldm_core.docker_service import DockerService

            compose_base = DockerService.get_compose_cmd_prefix(target_name)

            # LDM-#1870: `docker compose start` only starts EXISTING
            # containers -- it never creates them. A project whose
            # containers were removed (e.g. `docker rm`, volumes intact)
            # but whose meta/root survive would otherwise reach compose
            # and surface compose's own internal wording about a service
            # the user never named (e.g. `service "x-db" has no container
            # to start`). `--force-recreate` takes the `up -d` path below,
            # which does create containers, so this check does not apply
            # there.
            if not force_recreate:
                existing = self.manager.run_command(
                    [*compose_base, "ps", "-a", "-q"],
                    check=False,
                    capture_output=True,
                    cwd=str(root),
                    timeout=_DOCKER_PROBE_TIMEOUT,
                )
                if not (existing and existing.strip()):
                    message = (
                        f"Project '{root.name}' has no containers to start "
                        "(they may have been removed, e.g. via `docker rm`). "
                        "Please use 'ldm run' to recreate it."
                    )
                    if all_projects:
                        UI.warning(f"{message} Continuing.")
                        failures.append(root.name)
                        continue
                    UI.die(message)

            # LDM-#2319: Compose cannot start shared search for us -- the
            # compose file names it only in Liferay's environment, never as a
            # dependency. Read from that file rather than re-derived from meta,
            # since it is exactly what `compose start` is about to run.
            compose_file = root / "docker-compose.yml"
            if (
                compose_file.exists()
                and "liferay-search-global" in compose_file.read_text(errors="replace")
                and not self.manager.infra.ensure_global_search_started(
                    target_name=target_name, fatal=not all_projects
                )
            ):
                failures.append(root.name)
                continue

            from ldm_core.provenance import record_last_started

            with ProjectLock(root):
                if clean_state:
                    # LDM-#2564: the folder AND the live volume, by its real
                    # name. This used to remove `<project>_osgi-state-volume`,
                    # which no project has -- and was never even reached,
                    # because nothing passed `clean_state`.
                    from ldm_core.snapshot import osgi_state

                    osgi_state.wipe_osgi_state(
                        self.manager,
                        root,
                        self.manager.read_meta(root),
                        "requested by --clean-state",
                        target_name=target_name,
                    )

                if force_recreate:
                    from ldm_core.runtime import portal_patches

                    if portal_patches.recreate_with_patches(
                        self.manager,
                        root,
                        meta,
                        compose_base,
                        DockerService.get_docker_cmd_prefix(target_name),
                        service=service,
                        capture=capture,
                    ):
                        record_last_started(self.manager, root)
                        continue
                    cmd = [
                        *compose_base,
                        "up",
                        "-d",
                        "--force-recreate",
                        "--remove-orphans",
                    ]
                else:
                    cmd = [*compose_base, "start"]
                if service:
                    cmd.append(service)
                else:
                    # LDM-#2526: never the lfr-tunnel-docker sidecar. Started
                    # here it would put the instance on its public URL before
                    # `share.cmd_start` (`--share`, below) has checked the
                    # default admin login; that call starts it afterwards.
                    from ldm_core.handlers.share_credentials import (
                        services_holding_back_sidecar,
                    )

                    held_back = services_holding_back_sidecar(compose_file)
                    cmd.extend(held_back)
                    if (
                        held_back
                        and not share_options
                        and str(meta.get("share", "false")).lower() == "true"
                    ):
                        UI.hint(
                            f"The share tunnel for '{root.name}' was not "
                            "started. Run 'ldm share start "
                            f"{root.name}' to share it again."
                        )
                res = self.manager.run_command(
                    cmd,
                    check=not all_projects,
                    capture_output=capture,
                    cwd=str(root),
                    timeout=_COMPOSE_LIFECYCLE_TIMEOUT,
                )
                if all_projects and res is None:
                    UI.warning(f"Could not start '{root.name}'; continuing.")
                    failures.append(root.name)
                else:
                    self._verify_pinned_mac_after_lifecycle(root, meta, target_name)
                    # LDM-#1937: the only other line this command emitted was
                    # `UI.detail`, which prints nothing outside INFO/VERBOSE,
                    # so a successful `ldm start` said nothing at all. The
                    # success line goes after the MAC check deliberately --
                    # that check can `UI.die` with exit 3, and announcing
                    # success first would be a lie on the way out.
                    UI.success(f"Project '{root.name}' started.")
                    # LDM-#2779: after the MAC check, for the reason above.
                    record_last_started(self.manager, root)
        # Mirrors cmd_stop: `_report_batch_failures` exits non-zero when any
        # project failed, so reaching here means every target started.
        self._report_batch_failures(failures, "start")

        if share_options:
            # Reached only once every target started, so the tunnel is never
            # opened towards a project that failed to come up -- which is the
            # refusal LDM-#2009 added on the other path.
            self.manager.share.cmd_start(project_id=targets[0].name, **share_options)
        UI.hint(
            "Run 'ldm status' to view environment status, or 'ldm logs -f' to tail the logs."
        )

    @staticmethod
    def _report_batch_failures(failures, action):
        """Reports projects that failed during a batch operation (LDM-#1343).

        Batch commands used to abandon every remaining project when one failed:
        `run_command` defaults to `check=True`, and on failure it calls
        `sys.exit()` rather than raising, so a single unreachable compute node
        ended the whole run. Observed with `ldm rm --all`: one project was
        removed, the next failed against a sleeping node, and the two after it
        were never attempted -- with nothing said about them.

        A try/except cannot fix that, because `sys.exit()` is not an exception
        the caller can meaningfully catch; the batch loops therefore pass
        `check=False` and inspect the return, which is `None` only on failure
        (success returns a string, possibly empty).

        Exits non-zero so automation still notices, but only after every
        project has had its turn.
        """
        if not failures:
            return
        UI.error(
            f"{len(failures)} project(s) failed to {action}: {', '.join(failures)}"
        )
        UI.info(
            "The remaining projects were still processed. A common cause is a "
            "compute node that is powered off or unreachable -- check with "
            "'ldm target status'."
        )
        sys.exit(1)

    def cmd_stop(
        self, project_id=None, service=None, all_projects=False, emit_hint=True
    ):
        """Stops project containers.

        `emit_hint=False` suppresses the closing next-step hint, for callers that
        stop containers as one internal step of a larger operation (LDM-#1410).

        The restore path calls this mid-flight (`snapshot/database.py`). With the
        hint always emitted, a restore printed

            Next step: Run 'ldm run' to restart the container, ...

        in the middle of its own work -- so when the following Docker call then
        blocked, the last thing on screen said the command had finished. Three
        machines sat wedged behind that line, one for 84 minutes. A misleading
        "done" is worse than no output at all.
        """
        targets = []
        if all_projects:
            targets = [r["path"] for r in self.manager.find_dxp_roots()]
        else:
            root = self.manager.detect_project_path(project_id)
            if root:
                targets = [root]

        if not targets:
            UI.detail("No projects found to stop.")
            return

        announce_remote_targets(self.manager, targets)

        # LDM-#1090/#1133: get_compose_cmd() always returns a plain local
        # ["docker", "compose"] prefix regardless of the project's target --
        # a project running on a remote node would have this command sent
        # to the LOCAL Docker daemon instead, where the containers don't
        # exist. Resolve per-project, matching cmd_start's own (correct)
        # pattern, which this was inconsistent with.
        from ldm_core.docker_service import DockerService

        capture = not (UI.INFO_MODE or UI.VERBOSE)
        # LDM-#1343: in batch mode one unreachable node must not abandon the
        # rest. See _report_batch_failures for why check=False is the mechanism.
        failures = []
        for root in targets:
            UI.detail(f"Stopping project: {root.name}...")
            meta = self.manager.read_meta(root)
            target_name = getattr(self.manager, "target", None) or meta.get("target")
            compose_base = DockerService.get_compose_cmd_prefix(target_name)
            cmd = [*compose_base, "stop"]
            if service:
                cmd.append(service)
            res = self.manager.run_command(
                cmd,
                check=not all_projects,
                capture_output=capture,
                cwd=str(root),
                timeout=_COMPOSE_LIFECYCLE_TIMEOUT,
            )
            if all_projects and res is None:
                UI.warning(f"Could not stop '{root.name}'; continuing.")
                failures.append(root.name)
        self._report_batch_failures(failures, "stop")
        if emit_hint:
            # LDM-#1937: `docker compose stop` stops containers, it does not
            # remove them -- so they still exist and `ldm start` (a plain
            # `docker compose start`) is the cheapest correct next command.
            # This used to name `ldm run`, which re-runs validation, compose
            # regeneration and the whole orchestration pipeline to achieve the
            # same thing. `ldm run` IS the right advice when containers were
            # *removed* rather than stopped (LDM-#1870), but having just
            # stopped them ourselves we know that is not the state we are in.
            UI.hint(
                "Run 'ldm start' to start the container again, or 'ldm status' to view environment status."
            )

    def cmd_restart(
        self,
        project_id=None,
        service=None,
        all_projects=False,
        force_recreate=False,
        apply=False,
    ):
        """Restarts project containers.

        `apply` (LDM-#2731) first re-runs the configuration steps `ldm run`
        runs on an existing project, then recreates the containers.
        """
        if apply:
            self._restart_applying_configuration(
                project_id, service=service, all_projects=all_projects
            )
            return
        targets = []
        if all_projects:
            targets = [r["path"] for r in self.manager.find_dxp_roots()]
        else:
            root = self.manager.detect_project_path(project_id)
            if root:
                targets = [root]

        if not targets:
            UI.detail("No projects found to restart.")
            return

        announce_remote_targets(self.manager, targets)

        # LDM-#1090/#1133: see cmd_stop above -- same issue, same fix.
        from ldm_core.docker_service import DockerService

        capture = not (UI.INFO_MODE or UI.VERBOSE)
        # LDM-#1343: batch mode must not abandon the remaining projects.
        failures = []
        for root in targets:
            UI.detail(f"Restarting project: {root.name}...")
            meta = self.manager.read_meta(root)
            target_name = getattr(self.manager, "target", None) or meta.get("target")
            compose_base = DockerService.get_compose_cmd_prefix(target_name)
            if force_recreate:
                from ldm_core.runtime import portal_patches

                if portal_patches.recreate_with_patches(
                    self.manager,
                    root,
                    meta,
                    compose_base,
                    DockerService.get_docker_cmd_prefix(target_name),
                    service=service,
                    capture=capture,
                ):
                    continue
                cmd = [
                    *compose_base,
                    "up",
                    "-d",
                    "--force-recreate",
                    "--remove-orphans",
                ]
            else:
                cmd = [*compose_base, "restart"]
            if service:
                cmd.append(service)
            res = self.manager.run_command(
                cmd,
                check=not all_projects,
                capture_output=capture,
                cwd=str(root),
                timeout=_COMPOSE_LIFECYCLE_TIMEOUT,
            )
            if all_projects and res is None:
                UI.warning(f"Could not restart '{root.name}'; continuing.")
                failures.append(root.name)
            else:
                self._verify_pinned_mac_after_lifecycle(root, meta, target_name)
                # LDM-#2317: as LDM-#1937 for start -- the only other line was
                # UI.detail, so a successful restart printed nothing at all.
                # LDM-#2391: but "restarted" is the containers, not the portal,
                # and automation reading it as ready got 404s. Exit timing is
                # unchanged -- scripts rely on it -- so the line says what to
                # run, in the same UI.success that --quiet still shows.
                if service in (None, "liferay"):
                    UI.success(
                        f"Project '{root.name}' restarted. Liferay is still "
                        f"starting -- run 'ldm wait {root.name}' before relying on it."
                    )
                else:
                    UI.success(f"Project '{root.name}' restarted.")
        self._report_batch_failures(failures, "restart")
        UI.hint(
            "'ldm restart' reuses the existing docker-compose.yml. To apply "
            "changes made to the project's meta, run 'ldm restart --apply'."
        )

    def _restart_applying_configuration(
        self, project_id=None, service=None, all_projects=False
    ):
        """`ldm restart --apply` (LDM-#2731).

        Runs the same configuration steps `ldm run` runs on an existing
        project -- resolve the config, sync `~/.ldm/common/`, write
        portal-ext.properties (honouring the LDM-#2730 user section) and
        regenerate docker-compose.yml -- through the run pipeline itself, so
        the two cannot drift apart. The pipeline then recreates the containers
        (`up -d --force-recreate --remove-orphans`, or create/patch/start when
        portal patches apply, honouring `--force-portal-patches`).

        It never offers to create a project: `paths` and `project_meta` are
        handed to the pipeline, which skips its project-selection stage.
        """
        if all_projects:
            UI.die(
                "--apply cannot be combined with --all.",
                tip="Name the project: ldm restart --apply <project>",
            )
        if service:
            UI.die(
                "--apply regenerates and recreates the whole project, not one service.",
                tip="Run 'ldm restart --apply' without a service name.",
            )

        root = self.manager.detect_project_path(project_id, fatal=False)
        is_project = bool(root) and any(
            (Path(root) / f).exists()
            for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]
        )
        if not is_project:
            where = f"'{project_id}'" if project_id else "this folder"
            UI.die(
                f"{where} is not an LDM project, so there is nothing to apply.",
                tip="Run 'ldm run' to create a project.",
            )
        root = Path(root)

        # `no_wait`: as plain `ldm restart`, this returns once the containers
        # are recreated; the line below names `ldm wait`.
        ok = self.cmd_run(
            root.name,
            is_restart=True,
            paths=self.manager.setup_paths(root),
            project_meta=self.manager.read_meta(root),
            force_recreate=True,
            no_wait=True,
        )
        if ok is False:
            UI.die(
                f"Could not apply the configuration of '{root.name}'.",
                tip=f"Check 'ldm logs {root.name}' and 'ldm status {root.name}'.",
                exit_code=4,
            )
        UI.success(
            f"Project '{root.name}' reconfigured and restarted. Liferay is still "
            f"starting -- run 'ldm wait {root.name}' before relying on it."
        )

    def _verify_pinned_mac_after_lifecycle(self, root, meta, target_name):
        """Confirm the pin survived a start or restart (LDM-#1798).

        These are the routes where a stale container is actually reachable.
        `ldm run` cannot produce one -- `mac_address` is part of the compose
        service spec, so changing the configured value makes compose recreate
        the container by itself -- which is why the refusal branch had never
        executed despite being the guard the whole feature rests on.

        The hint is `ldm run`, not `ldm rm && ldm run`: from here a plain re-run
        recreates the container with the new MAC, and telling an operator to
        remove the project first would be destructive advice for a problem that
        does not need it.
        """
        from ldm_core.runtime.mac_pin import verify_pinned_mac

        verify_pinned_mac(
            meta,
            target_name,
            dry_run=bool(getattr(self.manager, "dry_run", False)),
            recreate_hint=f"ldm run {root.name}",
            # LDM-#1804: off by default here. The MAC comparison itself is a
            # local `docker inspect` and stays -- it is the interface
            # cross-check that costs an SSH round trip, measured turning a 2.9s
            # restart into 4.3s. `--verify-mac` opts back in for a node whose
            # interfaces may have changed since it was registered.
            check_interfaces=bool(getattr(self.manager.args, "verify_mac", False)),
        )

    @staticmethod
    def _project_removal_facts(root):
        """Size on disk and whether a snapshot exists, for the LDM-#1703 prompt.

        Both are best-effort: a project whose size cannot be walked is still
        deletable, and refusing to remove it because `stat` failed would be a
        worse outcome than an unhelpful prompt. Size returns None and snapshot
        presence returns False in that case, and the prompt says so.

        Symlinks are skipped rather than followed -- `osgi/` can contain links
        into shared caches, and following them would report a size that is not
        this project's to free.
        """
        # A path that is not there cannot be sized, and reporting "0 B" for it
        # would read as "nothing to lose" -- the opposite of the truth when the
        # cause is a permission error rather than an empty directory.
        if not root.is_dir():
            return None, False

        total = 0
        sized = True
        try:
            for entry in root.rglob("*"):
                try:
                    if entry.is_file() and not entry.is_symlink():
                        total += entry.stat().st_size
                except OSError:
                    continue
        except OSError:
            sized = False

        has_snapshot = False
        try:
            snapshots = root / "snapshots"
            has_snapshot = snapshots.is_dir() and any(snapshots.iterdir())
        except OSError:
            pass

        return (total if sized else None), has_snapshot

    def _confirm_permanent_deletion(self, targets):
        """Name the blast radius before removing anything (LDM-#1703).

        Size and snapshot presence are the two facts that decide whether a
        deletion is recoverable, and neither was surfaced at the moment the
        decision was made. `ldm snapshot` is the real undo for database state;
        saying so here is the difference between an informed `y` and a reflex.
        """
        UI.warning("The following will be permanently removed:")
        for root in targets:
            size, has_snapshot = self._project_removal_facts(root)
            size_text = UI.format_size(size) if size is not None else "size unknown"
            state_text = (
                "snapshot available"
                if has_snapshot
                else "no snapshot -- database state will be lost"
            )
            # `print`, not `UI.detail`: detail is gated behind INFO_MODE /
            # VERBOSE, so on a default run these lines -- the entire reason the
            # prompt exists -- were invisible while the prompt still appeared.
            # Caught by running the command, not by the unit tests, which
            # asserted only that `UI.detail` had been called.
            print(f"  {UI.CYAN}{root.name}{UI.COLOR_OFF}: {size_text}, {state_text}")

            # LDM-#2077: a removal that reaches another machine has to say so
            # before it is agreed to, not after. Naming the node and the exact
            # path is the difference between consenting to a deletion and
            # consenting to a word.
            node_line = self._node_removal_line(root)
            if node_line:
                print(node_line)

        noun = "project" if len(targets) == 1 else f"{len(targets)} projects"
        return UI.confirm(
            f"Permanently delete this {noun}, including containers and volumes?",
            "N",
        )

    def _node_removal_line(self, root):
        """What will be removed on a node, if anything (LDM-#2077).

        Returns None for a local project so the prompt is unchanged for the
        common case. Any failure to resolve the target returns None too: this
        is a confirmation line, and failing to render it must not stop someone
        deleting a project.
        """
        try:
            from ldm_core.config import (
                get_active_target,
                is_local_host,
                remote_project_dir,
            )

            meta = self.manager.read_meta(root) or {}
            target = get_active_target(project_target=meta.get("target"))
            if target.name == "local" or is_local_host(target.host):
                return None
            return (
                f"    {UI.BYELLOW}and on node '{target.name}' ({target.host}): "
                f"{remote_project_dir(root.name)}{UI.COLOR_OFF}"
            )
        except Exception:  # nosec B110 - a prompt detail must never block the prompt
            return None

    def cmd_down(  # noqa: C901, PLR0912, PLR0913, PLR0915
        self,
        project_id=None,
        service=None,
        all_projects=False,
        delete=False,
        infra=False,
        clean_hosts=False,
        volumes=False,
        keep_credentials=False,
        sweep_volumes=True,
    ):
        """Tears down project containers and volumes.

        After `compose down`, two sweeps remove leftovers: containers always,
        volumes only with `delete` or `volumes`. `sweep_volumes=False` turns
        the volume sweep off (reset, LDM-#2118); it does not affect the `-v` on
        the compose command.

        Both sweeps decide ownership from labels and exact names
        (`ldm_core/runtime/ownership.py`), never from a name prefix alone
        (LDM-#2777). Before that, a project called `demo-staging` lost its
        containers on every `rm`/`down`/`reset` of `demo`, and its volumes on
        `rm demo --delete`.
        """
        is_dry_run = getattr(self.manager, "dry_run", False)

        if infra:
            if is_dry_run:
                UI.detail(
                    f"{UI.BYELLOW}[Dry Run] Would tear down global Traefik infrastructure.{UI.COLOR_OFF}"
                )
            else:
                # LDM-#2371: infra goes down BEFORE the project, so the
                # project this call removes is still running when the infra
                # guard scans. It is not "another project" using the infra.
                infra_svc = self.manager.infra
                infra_svc.cmd_infra_down(
                    removing=infra_svc.names_removed_with(project_id, all_projects)
                )

        targets = []
        if all_projects:
            targets = [r["path"] for r in self.manager.find_dxp_roots()]
        else:
            root = self.manager.detect_project_path(project_id)
            if root:
                targets = [root]

        if not targets and not infra:
            UI.detail("No projects found to tear down.")
            return

        announce_remote_targets(self.manager, targets)

        # LDM-#1703: `--delete` is the most destructive thing LDM does, and it
        # was the only destructive command that never asked. `ldm prune` stops
        # to ask before removing DATA volumes; this removed the containers, the
        # volumes, the shared database schema, the registry entry AND the
        # project directory on the strength of one flag.
        #
        # Placed HERE, before the teardown loop, and not at the `safe_rmtree`
        # further down, because by that point it is far too late to protect
        # anything: `compose down -v` has already destroyed the volumes and the
        # shared schema has already been dropped. A prompt at the deletion site
        # would guard only the directory -- the cheap, reproducible part.
        #
        # The `non_interactive` gate is load-bearing, not defensive. `UI.ask`
        # returns its default verbatim under `-y`, which `UI.confirm` then reads
        # as "unchanged", so `UI.confirm(..., "N")` evaluates to False in
        # automation (measured). Relying on the default would therefore make
        # every scripted `ldm rm --delete` silently refuse -- including the 70
        # calls across the two E2E verification scripts.
        # LDM-#1703: the flag wins over the stored default, and the default is
        # off. Resolved once here rather than per project so a `--all` teardown
        # cannot treat two projects differently.
        # `getattr`, because `defaults` is not guaranteed on every manager --
        # `handlers/base.py:1254` guards the same attribute the same way. A
        # config lookup must never abort a teardown the user asked for, which
        # is the principle the tombstone write already follows.
        _defaults = getattr(self.manager, "defaults", None)
        _stored = (
            _defaults.get("tombstone_keep_credentials", "false")
            if _defaults
            else "false"
        )
        keep_credentials = bool(keep_credentials) or str(_stored).strip().lower() in (
            "true",
            "1",
            "yes",
        )
        if keep_credentials and delete:
            UI.warning(
                "Credentials will be kept in the removal archive in plaintext. "
                "Securing ~/.ldm/removed is yours to do (LDM-#1703)."
            )

        if delete and not is_dry_run and not self.manager.non_interactive:
            if not self._confirm_permanent_deletion(targets):
                UI.detail("Aborted. Nothing was removed.")
                return

        # LDM-#1343: this is the loop the original report hit -- `ldm rm --all`
        # removed one project, failed on a sleeping node, and never attempted
        # the two after it.
        failures = []
        # LDM-#2777: every registered project's identity, read once before
        # anything is removed, so a project torn down earlier in an `--all`
        # run still protects its own leftovers from the ones after it.
        others_cache = None
        for root in targets:
            UI.warning(f"Tearing down stack: {root.name}")

            # DNS Cleanup (if requested)
            if clean_hosts:
                meta = self.manager.read_meta(root)
                host = meta.get("host_name")
                if host and host != "localhost":
                    # Collect subdomains as well (from extensions)
                    unresolved, _non_local = self.manager.validate_project_dns(root)[1:]
                    # The primary host covers its own subdomains: removal
                    # matches "<anything>.<host>" too (LDM-#2648), which is
                    # what removes an extension subdomain LDM wrote -- that
                    # one resolves, so it is never in `unresolved`.
                    to_clean = [host, *unresolved]
                    if is_dry_run:
                        UI.detail(
                            f"  {UI.BYELLOW}- [Dry Run] Would remove hosts entries: {', '.join(to_clean)}{UI.COLOR_OFF}"
                        )
                    else:
                        self.manager._remove_hosts_entries(hostnames=to_clean)

            if is_dry_run:
                UI.detail(
                    f"  {UI.BYELLOW}- [Dry Run] Would run docker compose down{' -v' if volumes or delete else ''} --remove-orphans in {root.name}{UI.COLOR_OFF}"
                )
            else:
                # LDM-#1090/#1133: get_compose_cmd()/raw "docker" calls below
                # always target the local daemon regardless of this
                # project's actual target -- a project running remotely
                # would leave its containers running untouched while this
                # reports success. Resolve per-project, matching cmd_start.
                from ldm_core.docker_service import DockerService

                meta_for_target = self.manager.read_meta(root)
                target_name = getattr(self.manager, "target", None) or (
                    meta_for_target.get("target") if meta_for_target else None
                )
                compose_base = DockerService.get_compose_cmd_prefix(target_name)
                docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
                capture = not (UI.INFO_MODE or UI.VERBOSE)
                cmd = [*compose_base, "down"]
                if volumes or delete:
                    cmd.append("-v")
                cmd.append("--remove-orphans")

                # LDM-#2096: a project whose target node is unregistered --
                # decommissioned, renamed, or `ldm target rm`'d -- could not
                # be removed AT ALL. `docker --context <gone>` cannot resolve
                # an endpoint, check=True exited 1 here, and the directory,
                # volumes and registry entry all survived with no flag to get
                # past it. The `--all` path has always degraded through the
                # branch below; the single-project form could not reach it.
                #
                # That made LDM-#2077's node removal unreachable exactly when
                # it was needed, contradicting the principle its own tests
                # state: a node we cannot reach is not a reason to leave the
                # project half-deleted HERE.
                #
                # Scoped to non-local targets deliberately. A LOCAL
                # `compose down` that fails means containers on this machine,
                # and deleting the directory anyway would orphan them
                # silently -- that is what check=True is protecting and it is
                # not weakened. Resolved through config's own helpers rather
                # than by comparing the name to "local", so a target that
                # merely points at localhost is treated as local too.
                is_remote_target = False
                try:
                    from ldm_core.config import get_active_target, is_local_host

                    _tgt = get_active_target(project_target=target_name)
                    is_remote_target = not (
                        _tgt.name == "local" or is_local_host(_tgt.host)
                    )
                except Exception:  # nosec B110 - fail safe to the strict path
                    is_remote_target = False

                if (root / "docker-compose.yml").exists():
                    res = self.manager.run_command(
                        cmd,
                        check=not (all_projects or is_remote_target),
                        capture_output=capture,
                        cwd=str(root),
                        timeout=_COMPOSE_LIFECYCLE_TIMEOUT,
                    )
                    if is_remote_target and not all_projects and res is None:
                        # Say what survives. The sweeps below also run against
                        # the same unreachable node and degrade on their own
                        # (check=False, inside try/except), so execution
                        # reaches the local removal either way -- but the user
                        # must not discover from silence that containers were
                        # left on another machine.
                        UI.warning(
                            f"Could not reach node '{target_name}' to tear down "
                            f"'{root.name}'. Any containers and volumes it has "
                            "there are NOT removed and must be cleaned up on "
                            "the node itself."
                        )
                        UI.warning(
                            "  Continuing with the local removal; the project "
                            "would otherwise be impossible to remove at all."
                        )
                    if all_projects and res is None:
                        # Skip the rest of THIS project's teardown -- the
                        # container sweep and volume removal below assume the
                        # stack came down -- but carry on with the others.
                        UI.warning(
                            f"Could not tear down '{root.name}'; skipping it and "
                            "continuing with the remaining projects."
                        )
                        failures.append(root.name)
                        continue
                elif delete or volumes:
                    # LDM-#1414: this was UI.debug, so it needed --verbose to be
                    # seen at all. It matters: `compose down -v` is what removes
                    # the project's volumes, so skipping it silently orphans
                    # every one of them, permanently. The sweep below now covers
                    # that case, but the user should still be told the compose
                    # file was missing.
                    UI.warning(
                        f"No docker-compose.yml found in {root}; falling back to "
                        "removing this project's containers and volumes by label."
                    )
                else:
                    UI.debug(
                        f"No docker-compose.yml found in {root}. Skipping docker-compose down."
                    )

                # Sweep and force-remove any leftover standalone/orphaned
                # containers this project owns -- by ownership, never by a
                # name prefix (LDM-#2777).
                from ldm_core.runtime.ownership import other_owners, owner_for

                meta_disk = self.manager.read_meta(root)
                this_owner = owner_for(root, meta_disk or {})
                if others_cache is None:
                    others_cache = other_owners(self.manager)
                others = [o for o in others_cache if o.stem != this_owner.stem]
                _sweep_project_containers(
                    self.manager, docker_prefix, this_owner, others
                )

                # LDM-#1414: mirror the container sweep for VOLUMES. Containers
                # have been swept by label since #1267; volumes never were, and
                # were removed only as a side effect of `compose down -v`. When
                # the compose file is absent -- deleted by hand, lost to a failed
                # run, torn down out of order -- every volume the project owned
                # was orphaned permanently, and silently.
                #
                # Only on an explicit delete/volumes request: `ldm down` on its
                # own must keep the data, which is the whole point of stopping
                # rather than deleting.
                if (delete or volumes) and sweep_volumes:
                    _sweep_project_volumes(
                        self.manager,
                        docker_prefix,
                        this_owner,
                        others,
                        consider_ambiguous=not (root / "docker-compose.yml").exists(),
                    )

            if delete:
                meta = self.manager.read_meta(root)
                if meta:
                    ldm_version = meta.get("ldm_version")
                    if ldm_version and self.manager.parse_version(ldm_version) >= (
                        2,
                        11,
                        75,
                    ):
                        pass
                    from ldm_core.utils import resolve_database_config

                    # LDM-#1511: engine and mode resolved as one pair, so a
                    # Hypersonic project can no longer resolve to "shared"
                    # from a ~/.ldmrc default and be excluded again here.
                    db_type, db_mode = resolve_database_config(
                        meta, self.manager.defaults
                    )

                    if db_mode == "shared":
                        project_name = meta.get("project_name", root.name)
                        db_name = shared_database_name(project_name)
                        from ldm_core.utils import shared_database_container

                        global_db_container = shared_database_container(db_type)

                        if is_dry_run:
                            UI.detail(
                                f"  {UI.BYELLOW}- [Dry Run] Would drop database {db_name} from shared container {global_db_container}{UI.COLOR_OFF}"
                            )
                        else:
                            UI.detail(f"Dropping shared database schema: {db_name}")
                            # LDM-#1361: both credentials were wrong and both
                            # failed silently -- the call below is
                            # `check=False` inside a bare `except`, so a
                            # rejected login looks exactly like a successful
                            # drop. The global PostgreSQL container is created
                            # with `POSTGRES_USER=lportal`, never `liferay`;
                            # the global MySQL container's root password is
                            # `test`, matching the isolated MySQL service in
                            # handlers/composer.py, never `liferay`. The MySQL
                            # arm had no way of being right before now, since
                            # nothing created the container it names.
                            drop_cmd = []
                            if db_type == "postgresql":
                                drop_cmd = [
                                    *docker_prefix,
                                    "exec",
                                    global_db_container,
                                    "dropdb",
                                    "-U",
                                    "lportal",
                                    "--if-exists",
                                    db_name,
                                ]
                            elif db_type in ["mysql", "mariadb"]:
                                drop_cmd = [
                                    *docker_prefix,
                                    "exec",
                                    global_db_container,
                                    "mysql",
                                    "-u",
                                    "root",
                                    "-ptest",
                                    "-e",
                                    f"DROP DATABASE IF EXISTS {db_name};",
                                ]

                            if drop_cmd:
                                try:
                                    subprocess.run(
                                        drop_cmd, check=False, capture_output=True
                                    )
                                except Exception as e:
                                    UI.warning(
                                        f"Failed to drop shared database {db_name} (container might be offline): {e}"
                                    )

                    # LDM-#2318: Liferay leaves a persistent
                    # `action.auto_create_index` entry for this project's index
                    # prefix on the shared node, and nothing else removes it.
                    # Kept when another registered project resolves to the
                    # same prefix, since that entry is still in use.
                    from ldm_core.utils import (
                        registered_project_names,
                        search_index_prefix,
                    )

                    project_name = meta.get("project_name", root.name)
                    index_prefix = search_index_prefix(project_name)
                    shared_prefix = any(
                        search_index_prefix(other) == index_prefix
                        for other in registered_project_names()
                        if other not in {project_name, root.name}
                    )
                    if shared_prefix:
                        pass
                    elif is_dry_run:
                        UI.detail(
                            f"  {UI.BYELLOW}- [Dry Run] Would delete {index_prefix}* indices from the shared search node{UI.COLOR_OFF}"
                        )
                        UI.detail(
                            f"  {UI.BYELLOW}- [Dry Run] Would remove {index_prefix}* from the shared search node's auto-create setting{UI.COLOR_OFF}"
                        )
                    else:
                        # LDM-#2337: the shared database schema is dropped
                        # above; the project's indices on the shared search
                        # node were left there for good. Same deleter as
                        # `ldm reset ... global-search`, which matches by name
                        # and excludes projects whose prefix extends this one.
                        try:
                            from ldm_core.snapshot.search import (
                                SearchSnapshotService,
                            )

                            SearchSnapshotService(self)._delete_project_indices(
                                project_name, docker_prefix
                            )
                        except Exception as e:
                            UI.warning(
                                f"Could not delete {index_prefix}* indices from the shared search node: {e}"
                            )
                        # Best effort: a stale entry is harmless, and must
                        # never stop the delete. `ldm doctor` reports it.
                        try:
                            if self.manager.infra.remove_auto_create_entries(
                                [index_prefix], docker_prefix
                            ):
                                UI.detail(
                                    f"Removed {index_prefix}* from the shared search node's auto-create setting."
                                )
                        except Exception as e:
                            UI.warning(
                                f"Could not remove {index_prefix}* from the shared search node's auto-create setting: {e}"
                            )

                if is_dry_run:
                    from ldm_core.utils import archive_project_config

                    archive_project_config(root, keep_credentials=keep_credentials)
                    UI.warning(
                        f"  {UI.BYELLOW}- [Dry Run] Would unregister project {root.name} and permanently delete directory {root}{UI.COLOR_OFF}"
                    )
                else:
                    UI.warning(f"Permanently deleting project directory: {root.name}")

                    # LDM-#1703: keep the 20 KB that cannot be regenerated, not
                    # the gigabyte that can. The tar holds meta, files/,
                    # osgi/configs and routes/ - the resolved tag and port, the
                    # feature flags, the config overrides - and is named in the
                    # output, because a path discovered afterwards is no use to
                    # somebody who has just watched their project disappear.
                    #
                    # Configuration only. A project rebuilt from one boots
                    # empty; `ldm snapshot` is what preserves state.
                    from ldm_core.utils import archive_project_config

                    tombstone = archive_project_config(
                        root, keep_credentials=keep_credentials
                    )
                    if tombstone:
                        UI.info(f"Configuration archived to: {tombstone}")
                        UI.detail(
                            "  credentials kept (plaintext)"
                            if keep_credentials
                            else "  credentials removed; re-enter them after restoring"
                        )

                    # Release the lock before attempting deletion to avoid WinError 32 on Windows
                    path_key = Path(root).resolve().as_posix()
                    if (
                        hasattr(self.manager, "_active_locks")
                        and path_key in self.manager._active_locks
                    ):
                        self.manager._active_locks[path_key].release()
                        del self.manager._active_locks[path_key]

                    # LDM-#2077: the node keeps its own copy, and nothing
                    # removed it. `--delete` promised "permanently delete its
                    # directory from disk" while leaving a directory that is
                    # bind-mounted straight back into the next container, so a
                    # three-week-old config tree could present itself to a
                    # freshly built environment as current.
                    #
                    # Before the local removal, deliberately: the target is
                    # read from the project's own meta, which is inside the
                    # directory about to be deleted.
                    from ldm_core.config import remove_project_from_target

                    try:
                        remove_project_from_target(
                            root, meta.get("target") if meta else None
                        )
                    except Exception as exc:  # nosec B110 - never block the local removal
                        UI.warning(f"  Could not remove the node's copy: {exc}")

                    self.manager.unregister_project(root.name)
                    self.manager.safe_rmtree(root)

        self._report_batch_failures(failures, "tear down")

    def _ship_to_node(self, placed, active_target, node_target, root, meta):
        """Puts artifacts just placed locally onto the node too (LDM-#1894).

        The local placement is the same work whatever the target -- the
        command must not behave differently because a project happens to run
        elsewhere, and the node comes from the project's own `meta`, so a
        caller never names it.

        What a remote project needs on top is the artifact present on the
        NODE. `osgi/modules` and `osgi/client-extensions` are bind-mounts from
        the project directory (`handlers/composer.py`), so the running
        container reads it straight from there: no container operation, no
        restart. That matters because the previous guidance -- a full
        `ldm run` resync -- restarts the stack, which is no use to a caller
        mid-run that has already waited out a boot.

        Doing the local work regardless also keeps the two ends consistent: a
        later `ldm run` rsyncs the whole project, and would otherwise push a
        directory missing the expanded client-extension the local path creates
        for image builds.
        """
        if not placed:
            return
        from ldm_core.config import (
            fix_remote_artifact_ownership,
            push_artifact_to_target,
        )
        from ldm_core.utils import liferay_container_of

        failed = []
        for dest, subdir in placed:
            UI.detail(f"Shipping {dest.name} to '{active_target.name}'...")
            if not push_artifact_to_target(active_target, root.name, dest, subdir):
                failed.append(dest.name)
        if failed:
            UI.die(
                f"Could not place {', '.join(failed)} on '{active_target.name}'. "
                "The local copy was updated; the running container was not."
            )
        # A file written over SSH is owned by the SSH user, and Liferay runs as
        # `liferay` -- it ignores what it cannot read, silently.
        fix_remote_artifact_ownership(
            node_target,
            liferay_container_of(meta),
            "/opt/liferay/osgi/modules",
            "/opt/liferay/osgi/client-extensions",
        )

    def cmd_deploy(self, project_id=None, targets=None, service=None):
        """Deploys a project, specific services, or individual artifacts."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        paths = self.manager.setup_paths(root)

        # Normalize targets (legacy support for service parameter)
        if service and not targets:
            targets = [service]
        elif not targets:
            targets = []

        if not targets:
            # Full stack sync
            self.cmd_run(
                project_id=project_id,
                rebuild=getattr(self.manager.args, "rebuild", False),
            )
            return

        # LDM-#1090/#1133: whether this project runs on a remote target.
        # get_active_target() is always called -- even with node_target
        # falsy -- so its own persisted-default (`ldm target use`)
        # fallback runs; short-circuiting on a falsy node_target here would
        # be the exact "hardcoded local before checking" bug this session
        # has fixed repeatedly elsewhere (#1121/#1135/#1145/#1149/etc.).
        meta = self.manager.read_meta(root)
        node_target = getattr(self.manager, "target", None) or (
            meta.get("target") if meta else None
        )
        from ldm_core.config import get_active_target
        from ldm_core.docker_service import DockerService

        active_target = get_active_target(node_target)
        is_remote_target = active_target.name != "local" and active_target.host not in (
            "localhost",
            "127.0.0.1",
            "",
        )

        # Handle specific targets (services or files)
        from ldm_core.utils import atomic_copy

        services_to_up = set()
        placed: list[tuple[Path, str]] = []
        redeployed: list = []
        for t in targets:
            t_path = Path(t)
            if t_path.exists() and t_path.is_file():
                ext = t_path.suffix.lower()
                if ext in [".jar", ".war"]:
                    dest = paths["modules"] / t_path.name
                    UI.detail(f"Syncing Module: {t_path.name}")
                    atomic_copy(t_path, dest)
                    placed.append((dest, "osgi/modules"))
                elif ext == ".zip":
                    # Potentially a CX or Fragment
                    from ldm_core.handlers.workspace import WorkspaceService
                    from ldm_core.runtime.extension_restart import (
                        prepare_zip_redeploy,
                    )

                    # LDM-#2743: the routes Liferay is about to replace, read
                    # before the zip lands where it watches.
                    pending = prepare_zip_redeploy(paths, t_path)
                    handler = WorkspaceService(self.manager)
                    handler._sync_cx_artifact(t_path, paths)
                    placed.append((paths["cx"] / t_path.name, "osgi/client-extensions"))
                    redeployed.append(pending)  # None: it runs no container
                else:
                    UI.warning(f"Unsupported file type for deployment: {t}")
            else:
                # Treat as service name -- the compose file/service already
                # exists wherever this project runs (from a prior `ldm
                # run`), so starting it there is safely redirectable.
                services_to_up.add(t)

        # LDM-#1894: the local placement above is the same work whatever the
        # target -- the command must not behave differently because a project
        # happens to run elsewhere, and the node is read from the project's own
        # meta, so a caller never names it. What a remote project needs on top
        # is the artifact present on the NODE, because `osgi/modules` and
        # `osgi/client-extensions` are bind-mounts from the project directory
        # (handlers/composer.py): the running container reads it straight from
        # there, with no container operation and no restart.
        #
        # Doing the local work regardless also keeps the two ends consistent --
        # a later `ldm run` rsyncs the whole project, and it would otherwise
        # push a directory missing the expanded client-extension the local path
        # creates for image builds.
        if is_remote_target:
            self._ship_to_node(placed, active_target, node_target, root, meta)

        # LDM-#2743: placing a zip never rebuilt its extension's image, so the
        # container kept running the old code with the credentials it read at
        # startup. Rebuild and recreate that one container -- no other -- once
        # Liferay has re-published its routes.
        redeployed = [p for p in redeployed if p]
        if redeployed:
            from ldm_core.runtime.extension_restart import finish_zip_redeploys

            finish_zip_redeploys(
                self.manager,
                paths,
                redeployed,
                DockerService.get_compose_cmd_prefix(node_target),
                watch_routes=not is_remote_target,
                target_name=node_target,
                meta=meta,
            )

        if services_to_up:
            compose_base = DockerService.get_compose_cmd_prefix(node_target)
            for svc in sorted(services_to_up):
                UI.detail(f"Deploying service '{svc}'...")
                self.manager.run_command(
                    [*compose_base, "up", "-d", svc],
                    capture_output=False,
                    cwd=str(root),
                    timeout=_COMPOSE_DEPLOY_TIMEOUT,
                )
        else:
            UI.success("Artifact deployment complete.")

    def cmd_scale(self, project_id, scale_args, no_run=False):
        """Scales project services."""
        project_path = self.manager.detect_project_path(project_id)
        if not project_path:
            UI.die("Project not found.")

        meta = self.manager.read_meta(project_path)
        from ldm_core.utils import sanitize_id

        project_name = sanitize_id(meta.get("container_name") or project_path.name)

        for arg in scale_args:
            if "=" not in arg:
                UI.error(f"Invalid scale argument: {arg}. Expected service=number")
                continue
            service, count = arg.split("=", 1)
            if not count.isdigit():
                UI.error(f"Invalid scale count for {service}: {count}")
                continue
            meta[f"scale_{service}"] = count
            # Store the standard naming pattern so future lookups avoid docker ps.
            # Docker Compose v2 convention: {compose_project}-{service}-{index}
            meta[f"container_name_pattern_{service}"] = (
                f"{project_name}-{service}-{{index}}"
            )

        self.manager.write_meta(project_path, meta)
        UI.success(f"Updated scale factors for project {project_path.name}")

        if not no_run:
            # Trigger regeneration and restart (pass is_restart=True to bypass running check)
            self.cmd_run(project_id, is_restart=True)

    def cmd_browser(self, project_id=None):
        """Opens the project's URL in the default browser."""
        from ldm_core.utils import open_browser

        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        meta = self.manager.read_meta(root)
        host_name = meta.get("host_name", "localhost")
        ssl_enabled = str(meta.get("ssl", "false")).lower() == "true"
        port = meta.get("port", 8080)

        protocol = "https" if ssl_enabled else "http"
        url = f"{protocol}://{host_name}"
        if not ssl_enabled and port != 80:
            url += f":{port}"

        container_name = meta.get("container_name", root.name)
        target_name = getattr(self.manager, "target", None) or meta.get("target")
        from ldm_core.docker_service import DockerService

        status = DockerService.get_status(container_name, target_name=target_name)
        if status != "running":
            UI.warning(
                f"Project '{root.name}' container is currently {status}. Opening browser for {url}..."
            )
        else:
            UI.detail(f"Opening browser: {UI.CYAN}{url}{UI.COLOR_OFF}")

        open_browser(url)

    def cmd_renew_ssl(self, project_id=None, all_projects=False):
        """Forces renewal of SSL certificates for projects."""
        targets = []
        if all_projects:
            targets = [
                {"path": r["path"], "meta": self.manager.read_meta(r["path"])}
                for r in self.manager.find_dxp_roots()
            ]
        else:
            root = self.manager.detect_project_path(project_id)
            if root:
                meta = self.manager.read_meta(root)
                targets.append({"path": root, "meta": meta})

        if not targets:
            UI.detail("No projects found for SSL renewal.")
            return

        actual_home = get_actual_home()
        cert_dir = actual_home / "liferay-docker-certs"

        for target in targets:
            host_name = target["meta"].get("host_name")
            from ldm_core.hostnames import is_localhost_subdomain

            # LDM-#2514: a `*.localhost` project without SSL has no
            # certificate to renew, and asking mkcert for one would make it a
            # requirement for a project that does not use it (LDM-#2515).
            if is_localhost_subdomain(host_name) and (
                str(target["meta"].get("ssl", "false")).lower() != "true"
            ):
                continue
            if host_name and host_name != "localhost":
                UI.detail(f"Renewing SSL for {UI.CYAN}{host_name}{UI.COLOR_OFF}...")
                # Delete existing certs to force renewal
                for f in [f"{host_name}.pem", f"{host_name}-key.pem"]:
                    if (cert_dir / f).exists():
                        (cert_dir / f).unlink()
                self.manager.infra.setup_ssl(cert_dir, host_name)

        UI.success(
            "SSL renewal complete. Changes will be detected by Traefik automatically."
        )

    def _reset_dry_run(self, root, target, reset_targets, tear_down):
        """Preview what `cmd_reset` would remove, changing nothing.

        Extracted from `cmd_reset` in LDM-#2127 rather than suppressing the
        complexity warning the new branches tripped. The preview is a separate
        concern from performing the reset, and keeping it inline is what made
        the function long enough to hide that two of its targets did nothing.
        """
        UI.warning(
            f"[Dry Run] Resetting {UI.BOLD}{root.name}{UI.COLOR_OFF} ({target})..."
        )
        meta = self.manager.read_meta(root)
        c_name = meta.get("container_name") or root.name
        if tear_down:
            UI.detail(
                f"  {UI.BYELLOW}- Would stop/tear down project stack (down).{UI.COLOR_OFF}"
            )
        else:
            UI.detail(
                f"  {UI.BYELLOW}- Would stop project stack if running.{UI.COLOR_OFF}"
            )

        for t in reset_targets:
            # LDM-#2127: announced in the dry run like every other target. It
            # was absent entirely, so `--dry-run` could not have revealed that
            # the real path did nothing for it either.
            if t == "global-search":
                UI.detail(
                    f"  {UI.BYELLOW}- Would delete this project's indices from "
                    f"the shared search node.{UI.COLOR_OFF}"
                )
                continue
            volume_name = _reset_volume_for(t, c_name, meta)
            if volume_name:
                UI.detail(
                    f"  {UI.BYELLOW}- Would delete Docker named volume: {volume_name}{UI.COLOR_OFF}"
                )
            paths = self.manager.setup_paths(root)
            path = paths.get(t)
            if path and path.exists():
                UI.detail(
                    f"  {UI.BYELLOW}- Would delete host directory: {path.relative_to(root) if path.is_relative_to(root) else path}{UI.COLOR_OFF}"
                )
        UI.success(f"[Dry Run] Project {root.name} reset completed (no changes made).")
        return True

    def cmd_reset(self, project_id=None, target="all"):
        """Wipes local state (data, logs, osgi/state) for a project."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return None

        # LDM-#2127: validate BEFORE anything is stopped or removed. An unknown
        # or unimplemented target must not reach the point where the stack has
        # been torn down and the only thing left to do is print success.
        requested_raw = [p.strip() for p in str(target or "").split(",") if p.strip()]
        try:
            reset_targets = _parse_reset_targets(target)
        except ValueError as exc:
            UI.die(str(exc), exit_code=1)
        tear_down = "all" in requested_raw

        is_dry_run = getattr(self.manager, "dry_run", False)
        if is_dry_run:
            return self._reset_dry_run(root, target, reset_targets, tear_down)

        UI.warning(f"Resetting {UI.BOLD}{root.name}{UI.COLOR_OFF} ({target})...")

        meta = self.manager.read_meta(root)
        c_name = meta.get("container_name") or root.name
        from ldm_core.docker_service import DockerService

        # LDM-#1090/#1133: is_running/volume ls/volume rm all used to run
        # unconditionally against the local Docker daemon -- for a project
        # running on a remote node, this would report "not running" (the
        # container lives remotely) and silently fail to find/remove its
        # volumes there.
        node_target = getattr(self.manager, "target", None) or meta.get("target")
        is_running = DockerService.is_running(c_name, target_name=node_target)
        docker_prefix = DockerService.get_docker_cmd_prefix(node_target)

        # LDM-388: If target is 'all', we must 'down -v' to destroy anonymous DB volumes
        #
        # LDM-#2118: `volumes=True` is what actually produces the `-v`.
        # `cmd_down` appends it only when `volumes or delete`, and this passed
        # `delete=False` and nothing else -- so for the entire life of this
        # comment the command it describes was never the command that ran, and
        # compose kept every named volume it had declared.
        #
        # `sweep_volumes=False` because the same flag also enables cmd_down's
        # no-compose-file fallback, which matches volumes on the name prefix
        # `<project>-`. Measured: a reset of `devcon2026` removed
        # `devcon2026-staging-data`, which belongs to a different project.
        # A reset must not be able to do that; `--delete` still can, and still
        # asks first.
        if tear_down:
            self.cmd_down(root.name, delete=False, volumes=True, sweep_volumes=False)
        elif is_running:
            # LDM-#1410: internal step of a reset, which then wipes directories.
            self.cmd_stop(root.name, emit_hint=False)

        # 2. Wipe directories
        paths = self.manager.setup_paths(root)
        targets = reset_targets

        for t in targets:
            # LDM-#2127: the shared search node is not a volume and not a host
            # directory, so it fell through both branches below and the command
            # reported success having touched nothing. Reuses the LDM-#2119
            # deleter rather than issuing a second wildcard DELETE: ES 8
            # defaults `action.destructive_requires_name` to true and answers a
            # wildcard with 400, which is why the first attempt never removed an
            # index on either branch.
            if t == "global-search":
                from ldm_core.snapshot.search import SearchSnapshotService

                removed = SearchSnapshotService(self)._delete_project_indices(
                    c_name, docker_prefix
                )
                if not removed:
                    UI.detail("  - No search indices found for this project.")
                continue

            path = paths.get(t)

            # LDM-369: Handle Named Volumes (Hybrid Mount Strategy)
            volume_name = _reset_volume_for(t, c_name, meta)
            if volume_name:
                # Check if this volume exists in Docker
                try:
                    res = self.manager.run_command(
                        [
                            *docker_prefix,
                            "volume",
                            "ls",
                            "-q",
                            "-f",
                            f"name=^{volume_name}$",
                        ],
                        check=False,
                        timeout=_DOCKER_PROBE_TIMEOUT,
                    )
                    # LDM-#1421: `check=False` means a timeout returns None
                    # rather than exiting, so this must not assume a string.
                    # Without the guard the AttributeError is swallowed by the
                    # `except Exception` below and reported as "Warning removing
                    # docker volume X: 'NoneType' object has no attribute
                    # 'strip'" -- which names neither the timeout nor the daemon,
                    # and is exactly the attribution problem this issue is about.
                    if res and res.strip():
                        UI.detail(
                            f"  - Removing Docker volume {UI.CYAN}{volume_name}{UI.COLOR_OFF}..."
                        )
                        self.manager.run_command(
                            [*docker_prefix, "volume", "rm", "-f", volume_name],
                            check=False,
                            timeout=_DOCKER_REMOVE_TIMEOUT,
                        )
                except Exception as e:
                    UI.detail(f"Warning removing docker volume {volume_name}: {e}")

            if path and path.exists():
                UI.detail(f"  - Cleaning {t} (host)...")
                # LDM-#2356: Liferay writes logs/ and data/ as uid 1000, which
                # a host user with any other uid on native Linux cannot remove.
                # safe_rmtree reclaims ownership and retries on PermissionError.
                self.manager.safe_rmtree(path)
                path.mkdir(parents=True, exist_ok=True)

        UI.success(f"Project {root.name} reset successful.")
        return None

    def _generate_keycloak_realm(self, project_root):
        """Dynamically generates the keycloak-realm.json to avoid tracking secrets in git."""

        from ldm_core.utils import safe_write_text

        realm_data = {
            "realm": "liferay",
            "enabled": True,
            "users": [
                {
                    "username": "test",
                    "enabled": True,
                    "email": "test@liferay.com",
                    "firstName": "Test",
                    "lastName": "Test",
                    "credentials": [
                        {"type": "password", "value": "test", "temporary": False}
                    ],
                }
            ],
            "clients": [
                {
                    "clientId": "liferay-client",
                    "enabled": True,
                    "clientAuthenticatorType": "client-secret",
                    "secret": "secret",  # pragma: allowlist secret
                    "redirectUris": ["*"],
                    "webOrigins": ["*"],
                    "publicClient": False,
                    "protocol": "openid-connect",
                }
            ],
        }

        safe_write_text(
            project_root / "keycloak-realm.json", json.dumps(realm_data, indent=2)
        )

    def cmd_shell(self, project_id=None, service="liferay"):
        """Enters a project container via bash."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        service_name = service or "liferay"

        meta = self.manager.read_meta(root)
        target_name = getattr(self.manager, "target", None) or meta.get("target")
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        # LDM-381: Resolve the actual container name using labels
        target_container = self.manager.resolve_container(
            root.name, service_name, target_name=target_name
        )

        UI.detail(f"Entering container: {target_container}")
        try:
            subprocess.run(
                [*docker_prefix, "exec", "-it", target_container, "/bin/bash"],
                check=False,
            )
        except KeyboardInterrupt:
            pass

    def cmd_gogo(self, project_id=None):
        """Connects to the OSGi Gogo shell."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        meta = self.manager.read_meta(root)
        port = meta.get("gogo_port")

        if not port or port == "None":
            UI.die(
                "Gogo shell is not exposed. Run 'ldm run --gogo-port <port>' to enable it."
            )

        UI.detail(f"Connecting to Gogo shell on localhost:{port}...")
        try:
            subprocess.run(["telnet", "localhost", str(port)], check=False)
        except FileNotFoundError:
            UI.error("telnet not found. Run: telnet localhost " + str(port))
        except KeyboardInterrupt:
            pass

    def cmd_reseed(self, project_id=None):
        """Triggers a re-bootstrap of the project from a fresh seed."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return None
        project_meta = self.manager.read_meta(root)
        tag = project_meta.get("tag")
        db_type = project_meta.get("db_type")

        default_shared = (
            "true" if self.manager.parse_version(tag) >= (2025, 1, 0) else "false"
        )
        use_shared = (
            str(project_meta.get("use_shared_search", default_shared)).lower() == "true"
        )
        if not use_shared and self.manager.parse_version(tag) >= (2025, 2, 0):
            use_shared = True
        search_mode = "shared" if use_shared else "sidecar"

        if not tag:
            UI.die("Project missing tag metadata. Cannot reseed.")

        is_dry_run = getattr(self.manager, "dry_run", False)
        if is_dry_run:
            UI.detail(f"Reseed {root.name} from {tag} ({db_type}/{search_mode})...")
            UI.detail(
                f"  {UI.BYELLOW}- [Dry Run] Would reset project stack (cmd_reset all).{UI.COLOR_OFF}"
            )
            UI.detail(
                f"  {UI.BYELLOW}- [Dry Run] Would fetch and extract new seed for tag: {tag}.{UI.COLOR_OFF}"
            )
            up_flag = getattr(self.manager.args, "up", False)
            if up_flag:
                UI.detail(
                    f"  {UI.BYELLOW}- [Dry Run] Would start the project containers (cmd_run).{UI.COLOR_OFF}"
                )
            UI.success(
                f"[Dry Run] Project {root.name} reseed completed (no changes made)."
            )
            return True

        if UI.confirm(
            f"Reseed {root.name} from {tag} ({db_type}/{search_mode})? ALL LOCAL DATA WILL BE LOST.",
            "N",
        ):
            self.cmd_reset(root.name, target="all")
            paths = self.manager.setup_paths(root)
            if self.manager.assets._fetch_seed(tag, db_type, search_mode, paths):
                UI.success("Reseed complete.")
                up_flag = getattr(self.manager.args, "up", False)
                if up_flag or (
                    not self.manager.non_interactive
                    and UI.confirm("Do you want to start the project now?", "Y")
                ):
                    self.cmd_run(project_id)
                else:
                    UI.detail(
                        f"Run {UI.CYAN}ldm run {root.name}{UI.COLOR_OFF} to start the project."
                    )
            else:
                UI.error("Reseed failed.")
        return None

    def _scan_for_expected_deployables(self, root_path):  # noqa: C901, PLR0912
        """Scans workspace deploy and client-extensions paths for deployable targets.

        Returns a dict of {bundle_symbolic_name_or_cx_id: expected_state}
        """
        import zipfile

        targets = {}

        # 1. Scan configs/common/deploy and deploy directories
        deploy_dirs = [
            root_path / "configs" / "common" / "deploy",
            root_path / "deploy",
        ]

        for d in deploy_dirs:
            if not d.exists() or not d.is_dir():
                continue
            for item in d.glob("*"):
                if item.suffix.lower() in [".jar", ".war"]:
                    try:
                        with zipfile.ZipFile(item) as z:
                            try:
                                manifest_content = z.read(
                                    "META-INF/MANIFEST.MF"
                                ).decode("utf-8", errors="ignore")
                                # Unfold manifest lines
                                unfolded_lines: list[str] = []
                                for line in manifest_content.splitlines():
                                    if line.startswith(" ") and unfolded_lines:
                                        unfolded_lines[-1] += line[1:]
                                    else:
                                        unfolded_lines.append(line)

                                symbolic_name = None
                                is_fragment = False
                                for line in unfolded_lines:
                                    if line.startswith("Bundle-SymbolicName:"):
                                        val = line.split(":", 1)[1].strip()
                                        symbolic_name = val.split(";")[0].strip()
                                    elif line.startswith("Fragment-Host:"):
                                        is_fragment = True

                                if symbolic_name:
                                    expected_state = (
                                        "Resolved" if is_fragment else "Active"
                                    )
                                    targets[symbolic_name] = expected_state
                            except KeyError:
                                pass
                    except Exception as e:
                        UI.debug(f"Failed to scan manifest for {item.name}: {e}")

        # 2. Scan client-extensions directory
        cx_dir = root_path / "client-extensions"
        if cx_dir.exists() and cx_dir.is_dir():
            for item in cx_dir.glob("*"):
                if item.is_dir():
                    yaml_file = item / "client-extension.yaml"
                    if yaml_file.exists():
                        try:
                            with open(yaml_file) as f:
                                cx_yaml = yaml.safe_load(f)
                                if cx_yaml and isinstance(cx_yaml, dict):
                                    for key, val in cx_yaml.items():
                                        if isinstance(val, dict):
                                            targets[key] = "Active"
                        except Exception as e:
                            UI.debug(
                                f"Failed to parse client-extension.yaml in {item.name}: {e}"
                            )

        return targets
