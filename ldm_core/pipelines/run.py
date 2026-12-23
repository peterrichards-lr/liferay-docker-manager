"""
Orchestrates the main 'ldm run' pipeline.
"""

import contextlib
import os
import platform
import time
import typing
from pathlib import Path

from ldm_core.pipelines.base import Pipeline, PipelineContext, PipelineStage
from ldm_core.pipelines.validation import ValidationStage as SharedValidationStage
from ldm_core.runtime.portal_workarounds import sync_workarounds
from ldm_core.ui import UI
from ldm_core.utils import (
    get_actual_home,
    get_compose_cmd,
    sanitize_id,
    shared_database_name,
)


class RunPipelineContext(PipelineContext):
    """Strongly typed context for the Run pipeline."""

    def __init__(self, manager, **kwargs):
        super().__init__(**kwargs)
        self.manager = manager

        # Wrap mock args to prevent mock attribute contamination
        if type(manager.args).__name__ in ("MagicMock", "Mock"):

            class SafeArgsWrapper:
                def __init__(self, original):
                    self.__dict__["_original"] = original

                def __getattr__(self, name):
                    val = getattr(self._original, name)
                    if type(val).__name__ in ("MagicMock", "Mock"):
                        return None
                    return val

                def __setattr__(self, name, value):
                    setattr(self._original, name, value)

            self.manager.args = SafeArgsWrapper(manager.args)

        self.set("total_start", kwargs.get("total_start") or time.time())
        self.set("is_new_project", False)
        self.set("init_success", False)
        # LDM-#1630: fail safe. Until ProjectInitializationStage has measured
        # it, assume the project directory was already there, so a rollback
        # can never delete a directory LDM has not proven it created.
        self.set("root_existed", True)
        paths = kwargs.get("paths")
        if paths and not isinstance(paths, dict):
            paths = self.manager.setup_paths(paths)
        self.set("paths", paths or {})
        self.set("project_meta", kwargs.get("project_meta", {}))
        self.set("is_restart", kwargs.get("is_restart", False))
        self.set("project_id", kwargs.get("project_id"))
        self.set("no_up", kwargs.get("no_up"))
        self.set("browser", kwargs.get("browser"))
        self.set("rebuild", kwargs.get("rebuild", False))
        self.set("no_wait", kwargs.get("no_wait", False))
        self.set("show_summary", kwargs.get("show_summary", True))
        self.set("follow", kwargs.get("follow", False))


def _resolve_pipeline_target_context(manager, project_meta, root):
    """Resolves this command's TargetContext exactly once, as early as
    ProjectInitializationStage knows the project's metadata -- pinning an
    unpinned project's first-ever resolved target in the process. Every
    later stage in this pipeline reads the result from
    `context.get("target_context")` instead of independently re-deriving
    it (the exact anti-pattern that produced the same "falsy value skips
    the persisted-default fallback" bug three separate times in this
    codebase). See docs/explanation/remote-node-architecture.md."""
    from ldm_core.config import resolve_target_context

    explicit_target = getattr(manager, "target", None)
    # Test-safety: a bare MagicMock() manager (used throughout this
    # pipeline's unit tests) auto-generates a `.target` attribute that is
    # itself a MagicMock, not a real string/None -- mirrors the
    # SafeArgsWrapper guard above for the identical class of problem.
    if type(explicit_target).__name__ in ("MagicMock", "Mock"):
        explicit_target = None

    return resolve_target_context(
        explicit_target=explicit_target,
        meta=project_meta if isinstance(project_meta, dict) else None,
        project_root=root,
    )


def compose_db_service_name(paths, meta):
    """The compose SERVICE name for this project's database.

    Must agree with `composer.write_docker_compose`, which derives it as
    `sanitize_id(meta["container_name"] or <dir>) + "-db"`. This existed twice
    as `sanitize_id(paths["root"].name) + "-db"` -- the directory name only --
    so the two disagreed for any project whose `container_name` differed from
    its folder.

    That was invisible until LDM-#1836, because a bulk `project_meta.update()`
    reset `container_name` to the project id on every run, guaranteeing they
    matched. Honouring `-c/--container` removed that guarantee and the
    disagreement surfaced immediately: compose emitted `smoke-test-db` while
    the pipeline ran `docker compose up -d smoke-project-db`, which failed with
    "no such service".

    Derived in one place so they cannot drift apart again -- the same reasoning
    as `project_has_own_db_service` above.
    """
    base = (meta or {}).get("container_name") or paths["root"].name
    return f"{sanitize_id(base)}-db"


def project_has_own_db_service(db_mode):
    """Whether compose defines a `<project>-db` service for this project.

    Must agree with composer._build_db_service, which emits that service in
    exactly one mode. When the two disagreed, the pipeline named
    `<project>-db` as a startup dependency for an `external` project and ran
    `docker compose up -d <project>-db` against a service the compose file
    never defined -- with check=True, so it raised. `--db external` could not
    work in the default isolated mode (LDM-#1554).

    LDM-#1511 collapsed the test from two axes to one. It used to read
    `db_type not in ("hypersonic", "external") and not use_shared_db`, which
    needed both axes because `external` and `embedded` were being spelled as
    engine values; now that they live on the mode axis, the per-project
    container exists in `isolated` and nowhere else.

    Kept extracted rather than inlined as `db_mode == "isolated"`: inline, the
    only way to test the rule is to restate it in the test, which then passes
    no matter what the pipeline actually does.
    """
    return str(db_mode or "").strip().lower() == "isolated"


# The measured cost of one project's database container, from the #1510
# investigation: `docker stats --no-stream` reported 108.4MiB and 126.5MiB for
# two PostgreSQL containers on the same machine. Stated as a number rather
# than as "saves resources" because the number is what makes the trade-off
# decidable -- the same project's Liferay heap is -Xmx3072m, about 25x this.
SHARED_DB_TIP_MB = 120

# A liveness bound on bringing the container stack up, NOT a performance
# expectation (LDM-#2064).
#
# `docker compose up -d` here was the one unbounded call in the run: against a
# remote node, `DOCKER_HOST=ssh://` carries the image pull, any build and
# container creation over a single SSH connection, and `run_command`'s default
# `timeout=None` meant a transport that stopped answering hung the run with no
# error and no diagnosis. Observed on a consumer's CI, 2026-10-06: 106 minutes
# of silence after "Starting Container Stack", the process still alive at
# cancellation, and no `ssh` among the orphans -- the transport had gone and
# the Docker client never noticed.
#
# Deliberately much larger than `_COMPOSE_LIFECYCLE_TIMEOUT` (300s, in
# `runtime/orchestration.py`), because start/stop/restart cannot pull or build
# and this can. Both of those are bounded by the user's network and Dockerfile,
# which LDM has no way to predict, so this number is a judgement rather than a
# derivation and is stated as one: well above the slowest legitimate cold pull
# and build seen, and well below "nobody is watching any more".
#
# On expiry `CommandRunner` prints the command and exits 124. That is the whole
# benefit -- a named failure at a known time instead of an unbounded wait.
_STACK_BRINGUP_TIMEOUT_DEFAULT = 1800

#: Named for the operation it bounds, and deliberately not for two shorter
#: spellings that were considered. `LDM_COMPOSE_TIMEOUT` would promise every
#: compose call, when `start`/`stop`/`restart`/`down` keep
#: `_COMPOSE_LIFECYCLE_TIMEOUT` and the rest are unbounded. `LDM_UP_TIMEOUT`
#: would read as a cap on the whole of `ldm up`, which it is not -- the
#: readiness wait that follows has its own, larger budget and is unaffected.
#: "Bring-up" names the compose phase alone. Follows
#: `LDM_FRAGMENT_PATCH_TIMEOUT`, which names its operation the same way.
_STACK_BRINGUP_TIMEOUT_ENV = "LDM_BRINGUP_TIMEOUT"


#: Project meta key recording that the imported-licence warning was shown.
LICENCE_HINT_SHOWN_KEY = "licence_hint_shown"


def _warn_if_imported_without_licence(manager, paths, project_meta) -> None:
    """Warn, once, that an imported DXP project has no licence yet.

    LDM-#2443: `ldm package` leaves the publisher's licence out, so a project
    imported from a package boots to DXP's activation page until the consumer
    adds their own key. Only imported projects are warned (a project the user
    built themselves is theirs to license), and CE needs no key.

    Once only: a licence activated through the browser lives in the data
    volume, where `find_license` cannot see it, so without a marker the
    warning would repeat on every run of a licensed project. The marker
    (`LICENCE_HINT_SHOWN_KEY`) is written to the project meta after the
    warning is printed. `ldm doctor` keeps saying it; doctor is asked for.

    Advisory only: nothing here may fail the run.
    """
    try:
        from ldm_core.handlers.license import (
            is_restored_from_package,
            own_licence_locations,
        )

        if not is_restored_from_package(project_meta):
            return
        if str(project_meta.get(LICENCE_HINT_SHOWN_KEY, "false")).lower() == "true":
            return
        image = manager.composer._resolve_liferay_image(project_meta)
        _status, is_ok, _details = manager.license.check_license_health(
            paths, image_tag=image
        )
        if is_ok is True:
            return
        UI.warning(
            "This project was imported from a package, which does not carry "
            "its publisher's licence, so DXP will show its activation page. "
            f"To activate it, {own_licence_locations(paths['root'])}."
        )
        project_meta[LICENCE_HINT_SHOWN_KEY] = "true"
        manager.write_meta(paths["root"], project_meta)
    except Exception:
        # Advisory only; a failure here must never fail the run.
        return


def _stack_bringup_timeout() -> float | None:
    """Seconds to allow the stack bring-up, or None for no bound (LDM-#2064).

    Read per call rather than at import, so setting the variable affects the
    run that sets it.

    The default is a judgement (see above) and a judgement can be wrong for
    somebody: a Dockerfile doing genuinely heavy work on a slow link could
    exceed 30 minutes legitimately, and without an escape hatch their only
    recourse would be patching LDM. `0` disables the bound and restores the
    pre-LDM-#2064 behaviour, which is worth saying plainly -- it reinstates
    the hang this guard exists to prevent, so it warns rather than going
    quietly.

    A malformed value warns and falls back rather than failing the run: a typo
    in an environment variable should not stop someone starting a stack.
    """
    raw = os.environ.get(_STACK_BRINGUP_TIMEOUT_ENV, "").strip()
    if not raw:
        return _STACK_BRINGUP_TIMEOUT_DEFAULT

    try:
        value = float(raw)
    except ValueError:
        UI.warning(
            f"Malformed {_STACK_BRINGUP_TIMEOUT_ENV} ('{raw}'); "
            f"using {_STACK_BRINGUP_TIMEOUT_DEFAULT}s."
        )
        return _STACK_BRINGUP_TIMEOUT_DEFAULT

    if value < 0:
        UI.warning(
            f"{_STACK_BRINGUP_TIMEOUT_ENV} must not be negative "
            f"('{raw}'); using {_STACK_BRINGUP_TIMEOUT_DEFAULT}s."
        )
        return _STACK_BRINGUP_TIMEOUT_DEFAULT

    if value == 0:
        UI.warning(
            f"{_STACK_BRINGUP_TIMEOUT_ENV}=0: the stack bring-up is unbounded. "
            "A Docker transport that stops answering will hang this run with "
            "no error."
        )
        return None

    return value


def should_offer_shared_database_tip(
    *, is_first_project, mode_chosen_explicitly, resolved_mode
):
    """Whether to tell the user that shared database mode exists (LDM-#1510).

    Shared mode works and saves ~120 MB per project, but nothing advertises
    it, so the default of one container per project is a choice nobody makes
    knowingly.

    Three conditions, and all three matter:

    - **First project only.** The completion banner is already dense --
      banner, phases, readiness, URL, path, `Next:` hints, credentials -- and
      a line added to that stream on every run gets skipped, exactly as the
      credentials tip did (#1508). First creation is when the choice is
      actually live.
    - **Not if the user has already chosen.** If `database_mode` is set in
      `~/.ldmrc` or `/etc/ldmrc` -- to anything, `isolated` included -- the
      decision is made and an offer to reconsider is noise. `DefaultsManager`
      already separates the layers; `has_explicit` asks it the question.
    - **Only when the mode really is isolated.** There is nothing to offer a
      project that is already shared, external or embedded.

    Extracted as a module-level function so the rule can be called directly.
    Inline in the pipeline, the only way to test it would be to restate it in
    the test, which then passes no matter what the pipeline does.
    """
    if not is_first_project:
        return False
    if mode_chosen_explicitly:
        return False
    return str(resolved_mode or "").strip().lower() == "isolated"


def offer_shared_database_tip(manager, db_mode, is_new_project):
    """Emits the #1510 tip when `should_offer_shared_database_tip` says to.

    Names the engine shared mode would use. Stating it is the point of the
    third part of #1510: the global container's engine used to be an implicit
    PostgreSQL fallback, so turning shared mode on silently picked one.
    """
    from ldm_core.utils import registered_project_count, shared_database_engine

    defaults = getattr(manager, "defaults", None)
    mode_chosen_explicitly = False
    if defaults is not None and hasattr(defaults, "has_explicit"):
        with contextlib.suppress(Exception):
            mode_chosen_explicitly = bool(defaults.has_explicit("database_mode"))

    # `register_project` runs in EnvironmentSetupStage, before this, so the
    # project that has just been created is already counted. One entry means
    # it is the only one there has ever been.
    is_first_project = bool(is_new_project) and registered_project_count() <= 1

    if not should_offer_shared_database_tip(
        is_first_project=is_first_project,
        mode_chosen_explicitly=mode_chosen_explicitly,
        resolved_mode=db_mode,
    ):
        return False

    engine = shared_database_engine(defaults)
    engine_label = "MySQL" if engine in ("mysql", "mariadb") else "PostgreSQL"
    # The command goes first because `UI.hint` prefixes "Next step:" -- the
    # banner's own `Next:` block sets that expectation, and "Next step: Each
    # project runs its own database" would not read as one.
    UI.hint(
        f"Run 'ldm config database-mode shared' to share one {engine_label} "
        f"container across all projects, instead of one database per project "
        f"(~{SHARED_DB_TIP_MB} MB each)."
    )
    return True


def _mode_provenance(manager, key, flag_value):
    """How a resolved mode was chosen: an explicit flag, config, or the default.

    LDM-#2163. The decision recorded on the issue is that the valuable part is
    telling the user *which* choice they landed on and *how* it was made --
    not changing the preference.

    `DefaultsManager.has_explicit` already separates "someone set this" from
    "this fell back to convention", which is the same question LDM-#1510 asks
    before offering a tip. Reused rather than re-derived.
    """
    if flag_value:
        return "flag"
    defaults = getattr(manager, "defaults", None)
    if defaults is not None and hasattr(defaults, "has_explicit"):
        with contextlib.suppress(Exception):
            if defaults.has_explicit(key):
                return "config"
    return "default"


#: LDM-#2267: meta key marking a project as created but not yet announced.
#: Written by the `.ldmp` import, which creates the project's meta before its
#: first boot -- so by that boot `is_new_project` ("no meta yet") is False and
#: the announcement below would never fire for it.
CREATION_ANNOUNCEMENT_PENDING = "creation_announcement_pending"

#: LDM-#2275: the marker's value when `quickstart --replace` kept the modes the
#: replaced project recorded. "true" means they were resolved now. The
#: announcement must not call a kept mode "default" -- it may not be.
CREATION_MODES_KEPT = "kept"

#: LDM-#2614: meta key marking a project whose portal has not yet completed a
#: first boot. Set when the project is created (here, or by the `.ldmp`
#: import), cleared by readiness once the client extensions held back from
#: that boot are deployed. While it is set, batch and site-initializer zips
#: are kept out of `osgi/client-extensions/` until the portal is healthy.
#: Never back-filled: an existing project's extensions are already imported,
#: and moving them out would make Liferay import them again (LDM-#2588).
FIRST_BOOT_PENDING = "first_boot_pending"


def announce_creation(manager, context, db_mode, started):
    """The end-of-run announcement and tip, for a project created now.

    One body for the two places a run finishes, so they cannot drift.
    `is_new_project` keeps its exact old behaviour. A pending marker counts as
    "new" only on a run that actually started the stack, and is cleared only
    then: the import's own scaffold run (`no_up`) passes through here too, and
    consuming the marker there would announce nothing to nobody.
    """
    pending = bool(context.get("creation_announcement_pending")) and started
    is_creation = bool(context.get("is_new_project")) or pending
    announce_resolved_infrastructure(
        manager,
        context.get("search_mode"),
        db_mode,
        is_creation,
        context.get("project_id"),
        kept=pending and bool(context.get("creation_modes_kept")),
    )
    offer_shared_database_tip(manager, db_mode, is_creation)
    # LDM-#2256: the existing-project counterpart. Only on a boot that
    # actually started the stack, and never alongside the creation
    # announcement -- a project made now resolved against today's defaults.
    if started and not is_creation:
        notice_mode_disagrees_with_default(
            manager, context, context.get("search_mode"), db_mode
        )
    if pending:
        project_meta = context.get("project_meta")
        paths = context.get("paths")
        if isinstance(project_meta, dict) and paths:
            project_meta.pop(CREATION_ANNOUNCEMENT_PENDING, None)
            manager.write_meta(paths["root"], project_meta)


#: LDM-#2256: meta key recording that an existing project has been told, once,
#: that its mode disagrees with the user's explicit default.
MODE_DEFAULT_NOTICE_SHOWN = "mode_default_notice_shown"

#: LDM-#2256: the modes `ldm run --search-mode/--database-mode` moves a project
#: between with nothing more to supply. `remote`, `external` and `embedded` need
#: more (a cluster, a JDBC URL, the Hypersonic engine), so a one-line command
#: offered for them would not be an honest one.
_MOVABLE_MODES = {
    "search_mode": ("shared", "sidecar"),
    "database_mode": ("shared", "isolated"),
}


def notice_mode_disagrees_with_default(manager, context, search_mode, db_mode):
    """Tell the owner, once, that an existing project ignores their default.

    LDM-#2256, item 3 of LDM-#2163's remediation. Projects created by
    `init`/`run` between v2.14.0 and the LDM-#2163 fix carry no `ldm_version`,
    so the legacy guard in `resolve_infrastructure_mode` kept them on
    sidecar/isolated whatever the user's defaults say. That is correct -- their
    on-disk state is isolated -- and `ldm_version` is deliberately NOT
    back-filled, because writing it would flip them to shared on the next boot:
    the hijack the guard exists to prevent. Nothing here changes the mode.

    Speaks only when the user SET the default (`has_explicit`, the question
    LDM-#1510 asks): a convention default is not a choice the project is
    ignoring. An axis chosen with a flag on this run is the user deciding now,
    so it is left alone.

    Once per project, recorded in its meta, because a notice on every boot is
    the banner noise LDM-#1508 and LDM-#1510 removed. It also self-extinguishes
    when acted on: once the modes agree there is nothing to say.

    There is no in-place migration, so the notice says the data does not move
    -- offering the command without that sentence would invite data loss.
    """
    project_meta = context.get("project_meta")
    paths = context.get("paths")
    if not isinstance(project_meta, dict) or not paths:
        return False
    if str(project_meta.get(MODE_DEFAULT_NOTICE_SHOWN, "")).lower() == "true":
        return False
    defaults = getattr(manager, "defaults", None)
    if defaults is None or not hasattr(defaults, "has_explicit"):
        return False

    args = manager.args
    axes = (
        (
            "search_mode",
            "Search",
            "--search-mode",
            "search index",
            search_mode,
            getattr(args, "search_mode", None) or getattr(args, "sidecar", False),
        ),
        (
            "database_mode",
            "Database",
            "--database-mode",
            "database",
            db_mode,
            getattr(args, "database_mode", None),
        ),
    )
    mismatched = []
    for key, label, flag, noun, resolved, flag_given in axes:
        if flag_given:
            continue
        explicit = False
        with contextlib.suppress(Exception):
            explicit = bool(defaults.has_explicit(key))
        if not explicit:
            continue
        wanted = defaults.get(key)
        if not isinstance(wanted, str) or not isinstance(resolved, str):
            continue
        wanted, current = wanted.lower(), resolved.lower()
        movable = _MOVABLE_MODES[key]
        if current != wanted and current in movable and wanted in movable:
            mismatched.append((label, flag, noun, current, wanted))
    if not mismatched:
        return False

    name = context.get("project_id") or project_meta.get("project_name") or "<project>"
    has = ", ".join(f"{label}: {current}" for label, _, _, current, _ in mismatched)
    want = ", ".join(f"{label}: {wanted}" for label, _, _, _, wanted in mismatched)
    nouns = " and ".join(noun for _, _, noun, _, _ in mismatched)
    flags = " ".join(f"{flag} {wanted}" for _, flag, _, _, wanted in mismatched)
    # UI.info, not UI.detail -- see `announce_resolved_infrastructure`.
    UI.info(f"Project '{name}' runs {has}; your config default is {want}.")
    UI.info(
        f"  Moving it does not migrate its data: it starts empty on the new "
        f"{nouns}. To move it: ldm run {name} {flags}"
    )
    UI.info("  To keep it as it is, do nothing. Shown once for this project.")

    project_meta[MODE_DEFAULT_NOTICE_SHOWN] = "true"
    manager.write_meta(paths["root"], project_meta)
    return True


def announce_resolved_infrastructure(
    manager, search_mode, db_mode, is_new_project, project_id=None, *, kept=False
):
    """Say which infrastructure a new project landed on, once, at creation.

    LDM-#2163. Writing `ldm_version` at creation flips new `init`/`run`
    projects from sidecar/isolated to shared, because the pre-2.14.0 guard in
    `resolve_infrastructure_mode` stops firing on them. That is the correct
    resolution -- but it happens silently, and it also silences the only
    explanation the user was getting: `should_offer_shared_database_tip`
    speaks only when the resolved mode is `isolated`, so it goes quiet for
    exactly the projects this change moves.

    So the two halves ship together. Without this, the fix would change what
    every new project gets AND remove the sentence that mentioned it.

    At creation only, never per boot -- the completion banner is already dense
    (banner, phases, readiness, URL, path, `Next:` hints, credentials) and a
    line added to every run gets skipped, which is the lesson of #1508 and
    #1510. The decision is live when the project is made.

    Deliberately carries no performance claim. The figures that looked like
    evidence were refuted in LDM-#2167: two boots attributed to search mode
    differed by host, one of them a Windows machine with 7.6 GB allocated to
    Docker Desktop. They measured the host, not the mode.
    """
    if not is_new_project:
        return False

    how = {
        "flag": "chosen with a flag",
        "config": "from your config",
        "default": "default",
        "kept": "kept from the project it replaced",
    }

    def _how(key, flag_value):
        provenance = _mode_provenance(manager, key, flag_value)
        # LDM-#2275: a flag still wins over a kept mode, as it does in
        # `resolve_infrastructure_mode`.
        return how["kept" if kept and provenance != "flag" else provenance]

    search_how = _how("search_mode", getattr(manager.args, "search_mode", None))
    db_how = _how("database_mode", getattr(manager.args, "database_mode", None))

    # UI.info, NOT UI.detail: detail is gated behind --info/--verbose
    # (LDM-#1036), so an announcement written with it would be invisible in
    # exactly the situation it exists to explain. That is the failure LDM-#1790
    # and LDM-#2180 each removed, and it is easy to repeat here.
    UI.info(f"Search: {search_mode} ({search_how}). Database: {db_mode} ({db_how}).")
    if str(search_mode).lower() == "shared" or str(db_mode).lower() == "shared":
        name = project_id or "<project>"
        UI.info(
            "  Shared infrastructure lets several LDM projects run side by "
            "side. For a self-contained project with nothing to set up first: "
            f"ldm run {name} --search-mode sidecar --database-mode isolated"
        )
    return True


class ProjectInitializationStage(PipelineStage):
    """Handles project selection, discovery, and path setup."""

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        paths = context.get("paths")
        project_meta = context.get("project_meta")
        if paths and project_meta:
            context.set("root", paths.get("root"))
            context.set(
                "target_context",
                _resolve_pipeline_target_context(
                    manager, project_meta, paths.get("root")
                ),
            )
            return

        project_id = context.get("project_id")

        project_id = (
            project_id
            or manager.args.project
            or getattr(manager.args, "project_flag", None)
        )
        if getattr(manager.args, "select", False) and not project_id:
            if manager.non_interactive:
                UI.die("Project selection is not supported in non-interactive mode.")
            selection = manager.select_project_interactively(
                heading="Available Projects"
            )
            if not selection:
                context.stopped = True
                return
            if selection.get("new"):
                project_id = None
            else:
                project_id = selection["path"].name

        root = manager.detect_project_path(project_id, for_init=True)
        if not root:
            if manager.non_interactive:
                UI.die("Project not found and no name provided to initialize.")
            default_name = f"ldm-{int(time.time())}"
            project_id = UI.ask("Enter a new project name to initialize", default_name)
            if not project_id:
                context.stopped = True
                return
            root = manager.detect_project_path(project_id, for_init=True)
            if not root:
                # LDM-#996: this is LDM's own initialization/orchestration layer
                # failing to establish the project's directory structure after
                # the user already supplied a valid name -- an orchestration
                # error, not a user-input validation problem.
                UI.die("Failed to resolve project path.", exit_code=4)

        project_id = root.name
        paths = manager.setup_paths(root)
        project_meta = manager.read_meta(paths["root"])

        is_new_project = not any(
            (root / f).exists() for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]
        )
        # LDM-#1630: `is_new_project` says only that the directory holds no LDM
        # metadata -- a pre-existing folder of the user's own files satisfies
        # it, because `ldm run <name>` deliberately adopts a directory that is
        # already there. `root_existed` is the narrower fact the rollback below
        # needs: whether this run is the thing that created the directory. It
        # matters now because rollback fires on `UI.die`, and the refusals in
        # RuntimeValidationStage/ConfigResolutionStage all sit after this stage.
        context.set("root_existed", root.exists())
        if is_new_project:
            # LDM-#2163: stamp the version that created this project, which
            # the local `ldm import` pipeline (`pipelines/import_pipeline.py`)
            # did and `init`/`run` never did. The `.ldmp` import -- quickstart,
            # and `ldm import` of a release -- did not either, until LDM-#2267
            # (`workspace/importer.py`, `_hydrate_ldm_package_to_project`).
            #
            # `resolve_infrastructure_mode` reads `meta.get("ldm_version",
            # "0.0.0")` and sends anything below 2.14.0 to the legacy
            # isolated/sidecar modes. That guard exists to stop a project
            # created BEFORE the shared model from being hijacked into shared
            # infrastructure -- but with no version written it fired on
            # projects created today, so two projects made on the same machine
            # on the same day got different infrastructure depending on which
            # command made them.
            #
            # Gated on `is_new_project`, not `root_existed`: `ldm run <name>`
            # deliberately adopts a directory the user already has, and that
            # is still an LDM project being created now. Deliberately NOT
            # back-filled into existing projects -- see the migration note on
            # the issue. Their on-disk state is isolated, so writing a version
            # would flip them to shared on the next boot, which is exactly the
            # hijack the guard was built to prevent.
            from ldm_core.constants import VERSION

            project_meta["ldm_version"] = VERSION
            project_meta[FIRST_BOOT_PENDING] = "true"
            # LDM-#2778: who created it and when, under the same gate and for
            # the same reason -- never back-filled into an existing project.
            from ldm_core.provenance import created_via, stamp_creation

            stamp_creation(project_meta, manager, via=created_via(manager, "run"))

            UI.print_banner()
            if getattr(manager.args, "vanilla", False):
                UI.detail("Vanilla start requested: Bypassing pre-warmed seeding.")
        elif getattr(
            manager.args, "command", ""
        ) != "quickstart" and not project_meta.get("is_quickstart"):
            # LDM-#1036: this is the only context the user gets before the
            # countdown below asks them to decide whether to cancel -- it
            # must stay visible by default (UI.info, gated only on
            # --quiet), not UI.detail (gated behind --info/--verbose, which
            # nothing here implies), or the countdown fires with zero
            # explanation of what continuing will do.
            UI.info(
                f"The LDM project '{project_id}' already exists and this command will reconfigure it."
            )
            UI.interruptible_pause(5, "Press CTRL+C to cancel ")

        if project_meta.pop("is_quickstart", None):
            manager.write_meta(paths["root"], project_meta)

        scale_list = getattr(manager.args, "scale_list", None)
        if scale_list:
            for arg in scale_list:
                if "=" in arg:
                    service, count = arg.split("=", 1)
                    if count.isdigit():
                        project_meta[f"scale_{service}"] = count
            manager.write_meta(paths["root"], project_meta)

        context.set("project_id", project_id)
        context.set("root", root)
        context.set("is_new_project", is_new_project)
        marker = str(project_meta.get(CREATION_ANNOUNCEMENT_PENDING, "")).lower()
        context.set(
            "creation_announcement_pending", marker in ("true", CREATION_MODES_KEPT)
        )
        context.set("creation_modes_kept", marker == CREATION_MODES_KEPT)
        context.set("paths", paths)
        context.set("project_meta", project_meta)
        context.set(
            "target_context",
            _resolve_pipeline_target_context(manager, project_meta, paths["root"]),
        )
        return

    def rollback(self, context: PipelineContext) -> None:
        context = typing.cast(RunPipelineContext, context)
        is_new_project = context.get("is_new_project")
        init_success = context.get("init_success")
        root = context.get("root")
        project_id = context.get("project_id")

        if is_new_project and not init_success:
            # LDM-#1630: only remove a directory this run created. Rollback now
            # runs on `UI.die`, and every refusal in RuntimeValidationStage and
            # ConfigResolutionStage -- an unknown `--archetype`, `--samples`
            # with no hostname, a failed tag lookup -- happens after this stage
            # has succeeded. `is_new_project` is true for a pre-existing folder
            # that merely lacks LDM metadata, which is the normal shape of
            # "adopt this directory", so keying the delete on it alone would
            # turn those refusals into data loss. `verify_safe_to_delete`
            # already refuses a git repository and the working directory; this
            # covers the folder that is neither.
            if root and root.exists() and not context.get("root_existed", True):
                UI.detail(f"Cleaning up failed initialization: {root}")
                context.manager.safe_rmtree(root)
            if project_id:
                context.manager.unregister_project(project_id)


class RuntimeValidationStage(PipelineStage):
    """Validates runtime, Docker engine state, port collisions, and downgrade constraints."""

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        project_meta = context.get("project_meta")
        project_id = context.get("project_id")
        is_restart = context.get("is_restart")
        paths = context.get("paths")

        custom_containers = project_meta.get("custom_containers")
        if custom_containers:
            from ldm_core.handlers.validation import CustomContainerValidator

            container_errors = CustomContainerValidator.validate_custom_containers(
                custom_containers
            )
            if container_errors:
                for err in container_errors:
                    UI.error(f"Custom container configuration error: {err}")
                UI.die(
                    "Custom container validation failed. Please fix your configuration in .ldmrc or project.json."
                )

        from ldm_core.docker_service import DockerService

        container_name = project_meta.get("container_name") or project_id
        no_up = context.get("no_up")
        if no_up is None:
            no_up = getattr(manager.args, "no_up", False)

        if not no_up and not is_restart:
            if DockerService.is_running(container_name):
                if manager.non_interactive:
                    # LDM-#1094: exit_code=5 (Idempotent No-Op), not the
                    # generic 1 -- automation calling `ldm run`/`up`
                    # non-interactively needs to tell "nothing to do, it's
                    # already up" apart from an actual validation failure.
                    # LDM-#2317: this used to say "Use 'ldm restart' to apply
                    # updates". Restart reuses the existing compose file and
                    # never re-renders it from meta, so it applies nothing.
                    UI.die(
                        f"Project '{project_id}' is already running. To apply "
                        "configuration changes, run 'ldm stop' and then 'ldm run' "
                        "('ldm restart' reuses the existing compose file).",
                        exit_code=5,
                    )
                elif not UI.confirm(
                    f"Project '{project_id}' is already running. Reconfigure and restart?",
                    "Y",
                ):
                    context.stopped = True
                    return
                context.set("is_restart", True)

        tag = project_meta.get("tag")
        db_type = project_meta.get("db_type", "postgresql")
        from ldm_core.utils import resolve_dependency_version

        # LDM-#2007: no `or "16"` here. An unresolved dependency means the
        # compatibility matrix was unavailable, not that the project wants
        # PostgreSQL 16 -- and "16" compares as a DOWNGRADE from any genuine
        # 16.x pin, so the placeholder refused to start projects whose version
        # had not changed. The guards below already skip a None, which is the
        # honest answer: with no matrix there is nothing to compare against.
        current_pg_ver = None
        if db_type in ["postgresql", "postgres"]:
            current_pg_ver = resolve_dependency_version(tag, "postgresql")

        current_mysql_ver = None
        if db_type in ["mysql", "mariadb"]:
            if db_type == "mysql":
                current_mysql_ver = resolve_dependency_version(tag, "mysql")
            else:
                current_mysql_ver = resolve_dependency_version(tag, "mariadb")

        current_es_major = "8"
        if tag:
            es_version = resolve_dependency_version(tag, "elasticsearch")
            if es_version:
                current_es_major = es_version.split(".")[0]

        if not getattr(manager.args, "force_downgrade", False):
            last_lr_ver = project_meta.get("last_run_liferay_version")
            if (
                last_lr_ver
                and tag
                and manager.parse_version(tag) < manager.parse_version(last_lr_ver)
            ):
                UI.die(
                    f"Downgrade detected: Liferay version tag changed from '{last_lr_ver}' to '{tag}'. "
                    f"This can cause schema corruption. Use '--force-downgrade' to bypass."
                )

            last_pg_ver = project_meta.get("last_run_postgres_version")
            if last_pg_ver and current_pg_ver:
                try:
                    last_major = last_pg_ver.split(".")[0]
                    curr_major = current_pg_ver.split(".")[0]
                    if last_major != curr_major:
                        if manager.parse_version(
                            current_pg_ver
                        ) > manager.parse_version(last_pg_ver):
                            UI.die(
                                f"Incompatible database directory: PostgreSQL version changed from '{last_pg_ver}' (major version {last_major}) to '{current_pg_ver}' (major version {curr_major}). "
                                f"PostgreSQL does not support in-place major version upgrades on the same data directory.\n"
                                f"To resolve this, please:\n"
                                f"  1. Back up your database if needed (e.g. running your old version instance and exporting).\n"
                                f"  2. Reset the database container and volume: ldm reset {paths['root'].name} --db\n"
                                f"  3. Restart the project to initialize a new clean database container.\n"
                                f"  4. Restore your database snapshot."
                            )
                except Exception:
                    pass

            if (
                last_pg_ver
                and current_pg_ver
                and manager.parse_version(current_pg_ver)
                < manager.parse_version(last_pg_ver)
            ):
                UI.die(
                    f"Downgrade detected: PostgreSQL version changed from '{last_pg_ver}' to '{current_pg_ver}'. "
                    f"PostgreSQL does not support automatic database directory downgrades. Use '--force-downgrade' to bypass."
                )

            last_mysql_ver = project_meta.get("last_run_mysql_version")
            if last_mysql_ver and current_mysql_ver:
                try:
                    last_major = last_mysql_ver.split(".")[0]
                    curr_major = current_mysql_ver.split(".")[0]
                    if last_major != curr_major:
                        if manager.parse_version(
                            current_mysql_ver
                        ) > manager.parse_version(last_mysql_ver):
                            UI.die(
                                f"Incompatible database directory: {db_type.upper()} version changed from '{last_mysql_ver}' (major version {last_major}) to '{current_mysql_ver}' (major version {curr_major}). "
                                f"{db_type.upper()} does not support in-place major version upgrades on the same data directory.\n"
                                f"To resolve this, please:\n"
                                f"  1. Back up your database if needed (e.g. running your old version instance and exporting).\n"
                                f"  2. Reset the database container and volume: ldm reset {paths['root'].name} --db\n"
                                f"  3. Restart the project to initialize a new clean database container.\n"
                                f"  4. Restore your database snapshot."
                            )
                except Exception:
                    pass

            last_es_major = project_meta.get("last_run_elasticsearch_major")
            if last_es_major and last_es_major != current_es_major:
                es_dir_name = f"elasticsearch{current_es_major}"
                es_path = paths["data"] / es_dir_name
                if es_path.exists() and getattr(manager, "dry_run", False):
                    # LDM-#2736: a dry run deletes nothing.
                    UI.detail(
                        f"[DRY RUN] Would clear the stale search indices at {es_path}."
                    )
                elif es_path.exists():
                    UI.warning(
                        f"Upgrade detected: Elasticsearch version changed from major '{last_es_major}' to '{current_es_major}'."
                    )
                    UI.detail(
                        f"Automatically clearing stale search indices at {es_path} to prevent container startup crashes..."
                    )
                    from ldm_core.utils import safe_rmtree

                    with contextlib.suppress(Exception):
                        safe_rmtree(es_path)

        context.set("current_pg_ver", current_pg_ver)
        context.set("current_mysql_ver", current_mysql_ver)
        context.set("current_es_major", current_es_major)
        return


class ConfigResolutionStage(PipelineStage):
    """Resolves tags, databases, archtypes, and constructs project configuration."""

    def _resolve_tag(self, manager, project_meta, is_samples, is_portal):  # noqa: C901, PLR0912, PLR0915
        tag_latest = getattr(manager.args, "tag_latest", False)
        prefix = getattr(manager.args, "tag_prefix", None)

        if tag_latest or prefix:
            tag = None
        else:
            tag = (
                getattr(manager.args, "tag", None)
                or project_meta.get("tag")
                or manager.defaults.get("tag")
            )

        if tag:
            from ldm_core.utils import resolve_liferay_docker_tag

            resolved_tag, resolved_is_portal = resolve_liferay_docker_tag(tag, manager)
            if resolved_tag:
                tag = resolved_tag
                is_portal = resolved_is_portal
            elif tag.startswith("dxp-"):
                is_portal = False
                tag = tag[4:]
            elif tag.startswith("portal-"):
                is_portal = True
                tag = tag[7:]

        is_nightly = getattr(manager.args, "nightly", False) or getattr(
            manager.args, "master", False
        )
        if is_nightly and not tag:
            rt = "nightly"
            can_discover = True

        if is_samples and not tag:
            tag = manager.config.get_samples_tag()

        if not tag:
            can_discover = tag_latest or bool(prefix) or is_nightly
            if manager.non_interactive:
                can_discover = True

            from ldm_core.constants import API_BASE_DXP, API_BASE_PORTAL
            from ldm_core.utils import discover_latest_tag

            api_base = API_BASE_PORTAL if is_portal else API_BASE_DXP
            default_rt = str(manager.defaults.get("release_type", "lts") or "lts")
            raw_rt = getattr(manager.args, "release_type", None)
            rt = (
                str(raw_rt)
                if raw_rt
                else (
                    "nightly"
                    if is_nightly
                    # LDM-#1080: --tag-latest means "the latest Liferay tag,
                    # period" -- it must not be silently narrowed down to
                    # the global release_type default (normally "lts"),
                    # which would make it resolve the latest *LTS* tag
                    # instead of the true latest (which may well be a
                    # newer quarterly RC). Only fall back to that default
                    # when the user gave neither --tag-latest nor a prefix
                    # and hasn't specified --release-type either.
                    else ("any" if (prefix or tag_latest) else default_rt)
                )
            )
            # LDM-#1061: explicit "latest" -> "any" normalization, matching the
            # interactive prompt's own mapping below, rather than relying on
            # discover_latest_tag()'s implicit "no recognized filter -> no
            # filtering" fallthrough to coincidentally produce the same result.
            if rt.lower() == "latest":
                rt = "any"

            # LDM-#1647: `--refresh` was a declared flag with no consumer
            # anywhere, and `discover_latest_tag(refresh=...)` was never passed
            # True outside tests -- so a discovery answer, including a wrong
            # one, was pinned for 24h with no user-facing way to re-ask.
            force_refresh = bool(getattr(manager.args, "refresh", False))

            if not can_discover:
                if manager.verbose:
                    UI.detail(
                        f"Pre-resolving latest {rt.upper()} release to populate default prompt..."
                    )
                default_resolved_tag = discover_latest_tag(
                    api_base,
                    release_type=rt,
                    prefix_filter=prefix,
                    verbose=manager.verbose,
                    refresh=force_refresh,
                )
                ans = UI.ask(
                    "Release type (lts|u|qr|nightly|master|latest), prefix, or specific tag",
                    default_resolved_tag,
                )
                if ans == default_resolved_tag:
                    tag = default_resolved_tag
                elif ans.lower() in [
                    "any",
                    "latest",
                    "u",
                    "lts",
                    "qr",
                    "nightly",
                    "master",
                ]:
                    release_type = "any" if ans.lower() == "latest" else ans.lower()
                    if manager.verbose:
                        UI.detail(f"Discovering latest {ans.upper()} release...")
                    tag = discover_latest_tag(
                        api_base,
                        release_type=release_type,
                        verbose=manager.verbose,
                        refresh=force_refresh,
                    )
                    if not tag:
                        # LDM-#996: a failed external API lookup (Docker Hub tag
                        # discovery), not a user-input validation error.
                        UI.die(
                            f"Could not find any tags for release type: {ans}",
                            exit_code=3,
                        )
                else:
                    if manager.verbose:
                        UI.detail(f"Discovering latest tag matching prefix: {ans}...")
                    tag = discover_latest_tag(
                        api_base,
                        release_type="any",
                        prefix_filter=ans,
                        verbose=manager.verbose,
                        refresh=force_refresh,
                    )
                    if not tag:
                        tag = ans
            else:
                if manager.verbose:
                    UI.detail("Automatically discovering latest Liferay tag...")
                tag = discover_latest_tag(
                    api_base,
                    release_type=rt,
                    prefix_filter=prefix,
                    verbose=manager.verbose,
                    refresh=force_refresh,
                )
                if not tag:
                    # LDM-#996: same external-API-failure category as the
                    # release-type branch above.
                    UI.die(
                        "Failed to discover latest Liferay tag. Please specify one explicitly with -t.",
                        exit_code=3,
                    )
                if manager.verbose:
                    UI.success(f"Using tag: {tag}")

        return tag, is_portal

    @staticmethod
    def _stored_jvm_args(manager, project_meta):
        """The JVM string to reuse, or None to resolve it afresh (LDM-#2670).

        The first run persists the resolved string as `jvm_args` in meta, and
        a later run reused it, so the `--jvm-*` tuning flags only ever applied
        when a project was created. On an existing project they were dropped
        without a word.

        `--jvm-args` still replaces everything. Otherwise, a tuning flag on
        this command line means the stored string is out of date: return None,
        so the caller resolves through the tuning cascade, where the flag is
        the most specific layer. Without a flag the stored string is kept, as
        before, so a project keeps the tuning it was created with.
        """
        explicit = getattr(manager.args, "jvm_args", None)
        if explicit:
            return explicit
        stored = project_meta.get("jvm_args")
        from ldm_core.handlers.composer import ComposerService

        flags = ComposerService.cli_tuning_flags(manager.args) if stored else []
        if flags:
            names = ", ".join("--" + key.replace("_", "-") for key in flags)
            UI.info(f"Recalculating the JVM arguments for {names}.")
            return None
        return stored

    # Where a linked workspace's `gradle.properties` can be, in preference
    # order. An LCP repository nests the Gradle workspace under `liferay/`;
    # `cmd_set_version` (workspace/versioning.py) already probes both shapes
    # against the project root, and this mirrors it so the property LDM
    # *writes* is the property LDM reads back.
    @staticmethod
    def _find_workspace_gradle_properties(paths, project_meta):
        candidates: list[Path] = []
        linked = (project_meta or {}).get("workspace_path")
        if linked:
            linked_path = Path(linked)
            candidates += [
                linked_path / "gradle.properties",
                linked_path / "liferay" / "gradle.properties",
            ]
        root = (paths or {}).get("root")
        if root:
            candidates += [
                Path(root) / "gradle.properties",
                Path(root) / "liferay" / "gradle.properties",
            ]
        for candidate in candidates:
            with contextlib.suppress(OSError):
                if candidate.is_file():
                    return candidate
        return None

    @staticmethod
    def _read_workspace_product(gradle_properties):
        """The `liferay.workspace.product` pin, or None.

        Anchored to the start of a line so a commented-out pin is not read as
        one -- `#liferay.workspace.product=...` is how a developer disables it.
        """
        import re

        try:
            content = gradle_properties.read_text(encoding="utf-8")
        except OSError:
            return None
        match = re.search(
            r"^[ \t]*liferay\.workspace\.product[ \t]*=[ \t]*(\S+)[ \t]*$",
            content,
            re.MULTILINE,
        )
        return match.group(1) if match else None

    def _warn_on_workspace_product_mismatch(  # noqa: PLR0911
        self, manager, paths, project_meta, tag, is_portal
    ):
        """Say so when the tag being booted is not the line the workspace pins.

        LDM-#1658. `liferay.workspace.product` was write-only: `ldm set-version`
        wrote it and nothing ever read it back, so `_resolve_tag` could pick a
        different product line without a word. Before LDM-#1647 the discovery
        answers failed closed and the developer chose a tag by hand; now they
        resolve, which made a pre-existing gap reachable in ordinary use.

        The cost lands far from the cause. A shared fragment/override bundle
        carries `Import-Package` ranges bound to one product line -- bnd copies
        a declared range into the manifest verbatim -- so a bundle cut for
        `dxp-2026.q3.0` does not resolve on `2026.q3.2`. What the developer
        sees is an unresolved bundle in the OSGi log at boot, nowhere near the
        tag decision that caused it.

        Three deliberate silences:

        * **an explicit `-t/--tag` is a decision, not an accident** -- it is
          never second-guessed;
        * a workspace with no pin has expressed no opinion;
        * agreement needs no message, and is settled on the normalised strings
          so the common case costs no network call.

        Non-interactive warns and proceeds. Failing would break CI that has
        been running this way for as long as the gap has existed, and the
        mismatch may well be deliberate.

        Returns `(tag, is_portal)`: accepting a `portal-` pin on a DXP run has
        to carry the repository change with it, or LDM would look the tag up
        in the wrong image repository.
        """
        if getattr(manager.args, "tag", None):
            return tag, is_portal

        gradle_properties = self._find_workspace_gradle_properties(paths, project_meta)
        if not gradle_properties:
            return tag, is_portal

        product_key = self._read_workspace_product(gradle_properties)
        if not product_key or not tag:
            return tag, is_portal

        import re

        def normalise(value):
            return re.sub(r"^(dxp|portal)-", "", str(value)).strip().lower()

        if normalise(product_key) == normalise(tag):
            return tag, is_portal

        # Only now is a resolution worth its cost: `dxp-2026.q1.7` and
        # `2026.q1.7-lts` are the same release spelled two ways, and the
        # normalised compare above cannot know that.
        from ldm_core.utils import resolve_liferay_docker_tag

        pinned_tag, pinned_is_portal = resolve_liferay_docker_tag(product_key, manager)
        if not pinned_tag:
            pinned_tag = normalise(product_key)
            pinned_is_portal = product_key.startswith("portal-")
        if normalise(pinned_tag) == normalise(tag):
            return tag, is_portal

        UI.warning(
            f"The linked workspace pins liferay.workspace.product={product_key} "
            f"(Docker tag {pinned_tag}), but this run resolved {tag}."
        )
        UI.warning(
            f"  Source: {gradle_properties}\n"
            "  Artifacts built for one product line may not resolve on another -- "
            "an OSGi bundle with Import-Package ranges bound to the pinned line "
            "will fail to resolve at boot, far from this decision."
        )

        if manager.non_interactive:
            UI.detail("Proceeding with the resolved tag (non-interactive).")
            return tag, is_portal

        if UI.confirm(f"Use the workspace's pinned tag '{pinned_tag}' instead?", "Y"):
            UI.detail(f"Using the workspace's pinned tag: {pinned_tag}")
            return pinned_tag, bool(pinned_is_portal)

        # LDM-#1790: visible. Which Liferay line is being booted is not a
        # detail -- it is the first thing anyone needs when a boot misbehaves,
        # and its absence is what made LDM-#1782 expensive.
        UI.info(f"Using Liferay tag {tag}.")
        return tag, is_portal

    @staticmethod
    def _apply_compatibility_claim(manager, paths, project_meta, tag) -> None:
        """Enforce a declared ceiling, then announce what is claimed (LDM-#1791).

        A package's `tag` says how it was **built**. Its `compatibility` claim
        says what it has been **tested** on, and until LDM-#1791 nothing could
        tell the two apart -- so a consumer deviating from the pin had no way
        to know whether they were doing something the publisher tested and
        rejected, something nobody has tried, or something fine.

        Two behaviours, and both are deliberate about their tone:

        * **A declared ceiling refuses.** A refutation is a tested fact
          ("we tried a later line and it failed"), so refusing above the last
          verified line is defensible where refusing on a bare pin would not
          be. `--ignore-verified-ceiling` overrides it, because packages get
          fixed and a consumer may know more than the publisher did -- and the
          override is written into the project meta, not merely tolerated.

        * **No claim is announced, not implied.** Every package already in the
          wild has no `compatibility` key and inherits this. LDM-#1782 was
          silence being read as success, so the default state gets a line of
          its own at the moment the tag is resolved rather than being left to
          look like approval. `UI.info`, not `UI.detail`, for the same reason
          LDM-#1790 moved the pin announcement: `detail` prints only under
          `--info`/`--verbose`, which is not the verbosity CI runs at.

        The refusal is exit code `1`. Per the LDM-#996 triage of this very
        file, `4` is for LDM-internal orchestration failures and `3` for
        external data/API failures; a requested tag colliding with a
        precondition the package declares is neither. It is a validation
        problem in the inputs, which the triage deliberately left under `1`.
        """
        from ldm_core import compatibility
        from ldm_core.constants import VERSION

        if not tag:
            return

        claim = compatibility.read_claim(project_meta)

        top = compatibility.ceiling(claim)
        if top and compatibility.exceeds_ceiling(claim, tag):
            if not getattr(manager.args, compatibility.OVERRIDE_ARG, False):
                UI.die(compatibility.refusal_message(tag, top), exit_code=1)

            record = compatibility.override_record(tag, top, VERSION)
            project_meta[compatibility.OVERRIDE_KEY] = record
            with contextlib.suppress(Exception):
                manager.write_meta(paths["root"], project_meta)
            UI.warning(
                f"Overriding the package's verified ceiling {record['ceiling']} "
                f"to run {tag}. Recorded in the project metadata as "
                f"'{compatibility.OVERRIDE_KEY}'."
            )

        # LDM-#2179: announced only when there IS a package to announce it
        # about. This fired for every resolved tag, so a project created from
        # scratch was told what "the package records" when it had no package,
        # no publisher, and nobody who could have made a claim. Lacking any
        # other reading it lands as "this Liferay version is unsupported" --
        # one user filed three of seven bug reports against this single line,
        # and read it as an upgrade regression because it had been added in
        # the release they upgraded to.
        #
        # LDM-#1782's reasoning is untouched: silence must not read as
        # success, and for a package it still gets a line of its own. The
        # defect was the audience, not the wording.
        if compatibility.is_packaged(project_meta):
            UI.info(compatibility.describe(claim, tag))

    @staticmethod
    def _apply_container_hostname(manager, project_meta, project_root) -> None:
        """`--container-hostname` -> meta, validated (LDM-#2445).

        The flag wins over meta and is persisted with the rest of meta by
        `EnvironmentSetupStage`, so a later `ldm run` without it keeps the
        value. `isinstance` rather than truthiness: an unset attribute on a
        mocked or foreign namespace must not be mistaken for a hostname.
        """
        from ldm_core.runtime import container_hostname as ch

        flag = getattr(manager.args, "container_hostname", None)
        if isinstance(flag, str) and flag:
            ch.die_if_invalid(flag)
            project_meta[ch.META_KEY] = flag
            ch.warn_if_shared(flag, project_root)
            return

        existing = ch.configured(project_meta)
        if existing:
            # A hand-edited meta must not reach the compose file unchecked.
            ch.die_if_invalid(existing)

    @staticmethod
    def _apply_inert_flags(manager, project_meta) -> None:
        """Wire up `--env` and `--gogo-port`; warn that `--mount-logs` is a no-op.

        LDM-#1695. All three were declared and consumed by nothing. Observed
        before the fix -- `ldm init envtest --env LDM_PROBE=hello --gogo-port
        11311 --mount-logs` recorded none of the three keys, and the generated
        compose carried no `LDM_PROBE`.

        `--gogo-port` is the `--cloud-project` shape exactly: a live consumer
        (`runtime/orchestration.py:1150` reads `meta.get("gogo_port")`) with no
        producer anywhere.

        `--mount-logs` is different and is deliberately NOT wired up. Nothing
        reads it under any spelling, and the behaviour it names now happens
        anyway -- `handlers/composer.py:1095` bind-mounts `logs/` for every
        single-node project, inside `if scale == 1`. Removing the flag would
        break any script that passes it, so it is accepted and reported as the
        no-op it is.
        """
        env_pairs = getattr(manager.args, "env", None) or []
        custom_env = {
            k: v for pair in env_pairs if "=" in pair for k, v in [pair.split("=", 1)]
        }
        if custom_env:
            import json

            existing = {}
            with contextlib.suppress(Exception):
                existing = json.loads(project_meta.get("custom_env") or "{}")
            if not isinstance(existing, dict):
                existing = {}
            existing.update(custom_env)
            project_meta["custom_env"] = json.dumps(existing)

        gogo_port = getattr(manager.args, "gogo_port", None)
        if gogo_port:
            project_meta["gogo_port"] = str(gogo_port)

        if getattr(manager.args, "mount_logs", False):
            UI.warning(
                "--mount-logs has no effect and is kept only so existing "
                "scripts keep working: logs/ is bind-mounted automatically for "
                "every single-node project (LDM-#1695)."
            )

        # LDM-#1836: `-c/--container` is the fourth flag of this family --
        # declared on `run` and `up`, accepted silently, and read by nothing.
        # Anyone passing it got a project named after the directory instead,
        # with no indication.
        #
        # SANITISE HERE, not at the point of use. `composer.py:582` runs the
        # name through `sanitize_id()` before stamping it on the ownership
        # labels, while `prune.py:387` reads `meta["container_name"]` raw to
        # decide which projects are live. Those agreed only because the value
        # had always come from an already-sanitised project id. A raw
        # "My Project" would label as one string and match as another, and
        # prune would offer a live project's containers as orphans. Storing the
        # sanitised form keeps the two readers looking at the same string.
        requested_container = getattr(manager.args, "container", None)
        if requested_container:
            # `sanitize_id` never returns empty -- it falls back to a
            # generated `project-<hash>` for input with nothing usable in it
            # (e.g. "///"). So there is no "reduces to nothing" case to guard;
            # the notice below is what makes that substitution visible.
            safe_container = sanitize_id(requested_container)

            existing = project_meta.get("container_name")
            if existing and existing != safe_container:
                # `container_name` is frozen into meta and drives the Liferay,
                # database and tunnel container names. Changing it on a live
                # project renames every container and leaves the old volumes
                # behind, owned by a name nothing resolves any more.
                UI.die(
                    f"This project's containers are already named "
                    f"'{existing}'. Changing that would rename every container "
                    f"and orphan its volumes. Remove the project first "
                    f"(`ldm down {project_meta.get('project_name') or ''} "
                    f"--volumes`) and recreate it, or drop --container.".replace(
                        "  ", " "
                    ),
                    exit_code=1,
                )

            if safe_container != requested_container:
                UI.detail(
                    f"Container name '{requested_container}' is not Docker-safe; "
                    f"using '{safe_container}'."
                )
            project_meta["container_name"] = safe_container

    def _resolve_database(self, manager, project_meta, is_samples):
        """Resolves the `(engine, mode)` pair this run uses (LDM-#1511).

        This is the read-old-write-new step of the #1511 migration: a project
        whose `meta` still says `db_type: "external"` comes back out of here as
        its real engine plus `database_mode: "external"`, and the caller
        persists both. Where the engine cannot be inferred from the stored
        `jdbc_url`, the legacy marker survives and the legacy read path in
        `_inject_liferay_db_env` handles it -- deliberately, so a project that
        booted yesterday boots today.
        """
        db_type = (
            getattr(manager.args, "db", None)
            or project_meta.get("db_type")
            or manager.defaults.get("db_type")
            or "postgresql"
        )
        if (
            is_samples
            and not getattr(manager.args, "db", None)
            and not project_meta.get("db_type")
        ):
            # LDM-#2492: a pack that declares no db_type must not erase the
            # default resolved above -- None here fell through to postgresql
            # whatever the user's ~/.ldmrc said.
            db_type = manager.config.get_samples_db_type() or db_type

        from ldm_core.utils import LEGACY_EXTERNAL_DB_TYPE, resolve_database_config

        mode_override = getattr(manager.args, "database_mode", None)
        db_type, db_mode = resolve_database_config(
            project_meta, manager.defaults, mode_override, db_type=db_type
        )

        # Keyed on the MODE, not the engine: `--db postgresql --database-mode
        # external` needs these details just as much as the legacy
        # `--db external` did, and used to be inexpressible.
        if db_mode == "external" and not project_meta.get("jdbc_url"):
            UI.heading("External Database Configuration")
            project_meta["jdbc_url"] = UI.ask(
                "JDBC URL (e.g. jdbc:postgresql://host:5432/db)",
                "jdbc:postgresql://db:5432/lportal",
            )
            project_meta["jdbc_user"] = UI.ask("Database Username", "liferay")
            project_meta["jdbc_pass"] = UI.ask("Database Password", "liferay")

            if db_type == LEGACY_EXTERNAL_DB_TYPE:
                # The URL did not exist when the engine was first resolved.
                # Now it does, so `--db external` recovers its engine too.
                db_type, db_mode = resolve_database_config(
                    project_meta, manager.defaults, mode_override, db_type=db_type
                )

        return db_type, db_mode

    def _resolve_share_and_expose(self, manager, project_meta):
        is_share = (
            getattr(manager.args, "share", False) is True
            or getattr(manager.args, "expose", False) is True
            or str(project_meta.get("share", "false")).lower() == "true"
        )
        share_subdomain = getattr(
            manager.args, "share_subdomain", None
        ) or project_meta.get("share_subdomain")
        share_image = getattr(manager.args, "share_image", None) or project_meta.get(
            "share_image"
        )
        share_inspector = (
            getattr(manager.args, "share_inspector", False) is True
            or str(project_meta.get("share_inspector", "false")).lower() == "true"
        )

        share_domain = getattr(manager.args, "share_domain", None) or project_meta.get(
            "share_domain"
        )
        share_provider = getattr(
            manager.args, "share_provider", None
        ) or project_meta.get("share_provider")

        if is_share and getattr(manager.args, "expose", False) is True:
            share_provider = "ngrok"

        if is_share and share_provider != "ngrok":
            share_provider, share_domain = manager.share.resolve_share_config(
                project_meta
            )

        if not share_provider:
            share_provider = "lfr-tunnel"

        is_expose = (
            getattr(manager.args, "expose", False) is True
            or str(project_meta.get("expose", "false")).lower() == "true"
            or (is_share and share_provider == "ngrok")
        )
        if is_expose:
            auth_token = manager.config.get_ngrok_auth_token()
            if not auth_token:
                UI.detail(
                    "An ngrok Auth Token is required to use the expose feature (it enables custom host headers and HTTPS)."
                )
                UI.detail(
                    f"You can find yours at: {UI.CYAN}https://dashboard.ngrok.com/get-started/your-authtoken{UI.COLOR_OFF}"
                )
                auth_token = UI.ask("Enter your ngrok Auth Token")
                if auth_token:
                    manager.config.set_ngrok_auth_token(auth_token)
                    UI.success("Saved ngrok token to global configuration.")
                else:
                    UI.warning("No token provided. Ngrok will not be configured.")
                    is_expose = False
                    if hasattr(manager.args, "expose"):
                        manager.args.expose = False
                    is_share = False

        return {
            "is_share": is_share,
            "share_subdomain": share_subdomain,
            "share_image": share_image,
            "share_inspector": share_inspector,
            "share_domain": share_domain,
            "share_provider": share_provider,
            "is_expose": is_expose,
        }

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        project_meta = context.get("project_meta")
        paths = context.get("paths")
        project_id = context.get("project_id")

        no_up = context.get("no_up")
        if no_up is None:
            no_up = getattr(manager.args, "no_up", False)

        is_samples = getattr(manager.args, "samples", False)

        # LDM-#1285: `--vanilla` is an intent flag -- "give me a Liferay with
        # nothing pre-populated" -- not merely a second name for `--no-seed`,
        # which is a mechanism flag meaning "skip the pre-warmed seed archive".
        #
        # Before this, `--vanilla` was consulted only at the seeding gate
        # (handlers/assets.py), so `ldm run --vanilla --samples` skipped the
        # seed and then restored a sample snapshot -- a combination that
        # silently contradicted itself and produced a decidedly non-vanilla
        # instance. Refusing is better than silently dropping whichever flag
        # loses: quietly ignoring one the user explicitly typed is its own
        # surprise, and LDM prefers loud refusal for contradictory input.
        if getattr(manager.args, "vanilla", False):
            conflicting = []
            if is_samples:
                conflicting.append("--samples")
            if getattr(manager.args, "snapshot", None):
                conflicting.append("--snapshot")
            if conflicting:
                UI.die(
                    f"--vanilla cannot be combined with {' or '.join(conflicting)}: "
                    "--vanilla means nothing pre-populated, while "
                    f"{conflicting[0]} restores content into the project. "
                    "Drop one of them -- use --no-seed instead of --vanilla if "
                    "you only meant to skip the pre-warmed seed.",
                    exit_code=1,
                )

        is_portal = (
            getattr(manager.args, "portal", False)
            or str(project_meta.get("portal", manager.defaults.get("portal"))).lower()
            == "true"
        )

        tag, is_portal = self._resolve_tag(manager, project_meta, is_samples, is_portal)

        # LDM-#1658: the linked workspace's own `liferay.workspace.product`
        # pin is the one opinion nothing in the chain above consults.
        tag, is_portal = self._warn_on_workspace_product_mismatch(
            manager, paths, project_meta, tag, is_portal
        )

        # LDM-#1791: the tag is now settled, which is the only moment at which
        # "and has anyone actually tested this?" can be answered before it
        # matters. Enforces a declared ceiling; otherwise announces the claim,
        # including the default of no claim at all.
        self._apply_compatibility_claim(manager, paths, project_meta, tag)

        # LDM-#2513: the flag and the prompt answer are normalised -- a bare
        # `myproj` becomes `myproj.localhost` -- while a stored host name is
        # used as it is: existing projects are never silently rewritten.
        from ldm_core.hostnames import localhost_name_for, normalize_host_name_or_die

        host_name = (
            normalize_host_name_or_die(getattr(manager.args, "host_name", None))
            or project_meta.get("host_name")
            or manager.defaults.get("host_name")
            or "localhost"
        )

        if is_samples:
            if host_name == "localhost":
                if manager.non_interactive:
                    UI.die("--samples requires a custom hostname.")
                host_name = normalize_host_name_or_die(
                    UI.ask("Enter project Virtual Hostname", "samples.local")
                )

        if getattr(manager.args, "ssl", None) is True and not getattr(
            manager.args, "host_name", None
        ):
            if not manager.non_interactive:
                # LDM-#2513: offer the sudo-free named host alongside the
                # default. The default itself is unchanged.
                host_name = normalize_host_name_or_die(
                    UI.ask(
                        "Enter project Virtual Hostname (e.g. "
                        f"{localhost_name_for(project_id)}, no hosts entry "
                        "needed)",
                        host_name,
                    )
                )

        db_type, db_mode_resolved = self._resolve_database(
            manager, project_meta, is_samples
        )

        archetype_name = getattr(manager.args, "archetype", None) or project_meta.get(
            "archetype"
        )
        if archetype_name:
            from ldm_core.constants import SCRIPT_DIR

            archetype_dir = (
                SCRIPT_DIR / "ldm_core" / "resources" / "archetypes" / archetype_name
            )
            if not archetype_dir.exists():
                UI.die(
                    f"Archetype '{archetype_name}' not found. Available archetypes: {[d.name for d in (SCRIPT_DIR / 'ldm_core' / 'resources' / 'archetypes').iterdir() if d.is_dir()]}"
                )
            project_meta["archetype"] = archetype_name

        jvm_args = self._stored_jvm_args(manager, project_meta)
        port_val = getattr(manager.args, "port", None) or project_meta.get(
            "port", manager.defaults.get("port")
        )
        port = int(port_val) if port_val is not None else 8080

        # LDM-#1695: three flags were declared on `run`, `import` and
        # `init-from` and read by nothing. `--env` is the one that matters --
        # it is published in docs/reference/cli/core.md
        # (`ldm run my-project --env LIFERAY_COMPANY_DEFAULT_WEB_ID=...`) and
        # did nothing at all. `composer.py` still consumes
        # `meta["custom_env"]`, and `ldm config env` still writes it, so both
        # ends of the plumbing were intact; only the flag-to-meta step was
        # missing, dropped with the rest of the literal in PR #497.
        self._apply_inert_flags(manager, project_meta)
        self._apply_container_hostname(manager, project_meta, paths["root"])

        project_meta["root"] = str(paths["root"].resolve())
        project_meta["project_name"] = project_id

        base_container_name = project_meta.get("container_name") or project_id
        project_meta["container_name"] = base_container_name
        project_meta["liferay_container_name"] = base_container_name
        project_meta["db_container_name"] = f"{base_container_name}-db"
        project_meta["tunnel_container_name"] = f"{base_container_name}-lfr-tunnel"

        ssl_val = manager.composer._is_ssl_active(host_name, project_meta)

        if not no_up:
            port = manager._pre_flight_checks(
                host_name, port, ssl_enabled=ssl_val, meta=project_meta
            )
        else:
            manager.check_registry_collisions(
                project_id, paths["root"], host_name=host_name
            )

        project_meta["port"] = port

        if getattr(manager.args, "reindex", False):
            (paths["root"] / ".ldm_reindex").touch()
            project_meta["reindex_required"] = "true"

        no_vol_cache = (
            getattr(manager.args, "no_vol_cache", False)
            or str(project_meta.get("no_vol_cache", "false")).lower() == "true"
        )

        is_external_volume = platform.system().lower() == "darwin" and str(
            paths["root"]
        ).startswith("/Volumes/")
        if is_external_volume and not getattr(manager.args, "internal_state", None):
            if str(project_meta.get("internal_state", "false")).lower() != "true":
                UI.detail(
                    "External volume detected. Automatically enabling '--internal-state' for stability."
                )
                project_meta["internal_state"] = "true"

        internal_state = (
            getattr(manager.args, "internal_state", False)
            or str(project_meta.get("internal_state", "false")).lower() == "true"
        )
        # LDM-#1447: both of these are inert. They are computed here and
        # persisted to meta below, and nothing reads them again -- there is no
        # `-Xverify:none` anywhere in the codebase and no TLD configuration at
        # all, so the "defaults" the documentation described never existed.
        #
        # They are kept rather than removed because AGENTS.md forbids breaking
        # existing flags: dropping them would fail any script that passes one.
        # But a flag that silently does nothing is how this survived unnoticed,
        # so passing one explicitly now says so.
        #
        # `-Xverify:none` should NOT simply be implemented: it has been
        # deprecated since JDK 13 and these images run Java 21
        # (compatibility.json, >=2025.q2.0), where it warns and does nothing.
        # A real TLD skip remains worthwhile -- tracked in LDM-#1446.
        no_jvm_verify = (
            getattr(manager.args, "no_jvm_verify", False)
            or str(project_meta.get("no_jvm_verify", "false")).lower() == "true"
        )
        no_tld_skip = (
            getattr(manager.args, "no_tld_skip", False)
            or str(project_meta.get("no_tld_skip", "false")).lower() == "true"
        )
        for flag_name, was_passed in (
            ("--no-jvm-verify", getattr(manager.args, "no_jvm_verify", False)),
            ("--no-tld-skip", getattr(manager.args, "no_tld_skip", False)),
        ):
            if was_passed:
                UI.warning(
                    f"{flag_name} has no effect and is accepted only for "
                    "compatibility (LDM-#1446)."
                )

        env_type = getattr(manager.args, "env_type", None) or project_meta.get(
            "env_type", "dev"
        )
        cpu_limit = getattr(manager.args, "cpu_limit", None) or project_meta.get(
            "cpu_limit"
        )
        mem_limit = getattr(manager.args, "mem_limit", None) or project_meta.get(
            "mem_limit"
        )

        if not jvm_args:
            jvm_args = manager.composer.get_default_jvm_args(
                target_name=project_meta.get("target")
            )

        external_snapshot = getattr(manager.args, "snapshot", None)
        if external_snapshot:
            snap_path = Path(external_snapshot).resolve()
            snap_meta = manager.read_meta(snap_path)
            tag = tag or snap_meta.get("tag")
            db_type = db_type or snap_meta.get("db_type")

        if tag and tag != project_meta.get("tag"):
            from ldm_core.utils import validate_liferay_tag

            if manager.verbose:
                UI.detail(f"Validating tag '{tag}' against Liferay releases...")
            if not validate_liferay_tag(tag):
                UI.warning(
                    f"Tag '{tag}' is not listed in official Liferay releases. If this is not a custom image, the Docker pull may fail."
                )

        share_expose_config = self._resolve_share_and_expose(manager, project_meta)

        from ldm_core.utils import resolve_infrastructure_mode

        # LDM-#1362: the CLI override MUST be passed. Without it
        # `--search-mode shared` was silently ignored -- `resolve_infrastructure_mode`
        # prioritises override > meta > defaults, and the override never
        # arrived, so the flag produced a SIDECAR Elasticsearch embedded in the
        # Liferay container: the exact opposite of the memory saving shared mode
        # exists for. Same omission as #1359 (`database_mode`) and #1374
        # (`no_up`); the sibling `database_mode` call twenty lines below has
        # always passed it.
        search_mode = resolve_infrastructure_mode(
            "search_mode",
            project_meta,
            manager.defaults,
            getattr(manager.args, "search_mode", None),
        )
        use_shared_search = search_mode == "shared"
        # `--sidecar` is a separate, older flag meaning "definitely not shared".
        # It wins over the resolved mode, which is the pre-existing behaviour.
        if getattr(manager.args, "sidecar", False):
            use_shared_search = False
            search_mode = "sidecar"

        # LDM-#1359: resolved before the metadata below is assembled, so the
        # mode can be PERSISTED. It used to be resolved only at compose time,
        # which left `database_mode` absent from meta -- so every later command
        # (snapshot, restore, db query, orchestration) resolved it from
        # defaults instead and silently assumed "isolated" for a project that
        # was provisioned "shared".
        #
        # LDM-#1511: `db_mode_resolved` now comes back from `_resolve_database`
        # alongside the engine, because the two axes cannot be resolved
        # independently -- `db_type: "external"` determines the mode, and
        # `hypersonic` determines it too.

        # LDM-#1361 removed the LDM-#1360 refusal that used to sit here.
        # `--database-mode shared --db mysql` exited 1 because the only global
        # container was `postgres:<ver>` while `_inject_liferay_db_env` emitted
        # `jdbc:mariadb://liferay-db-global:3306/...` -- the MySQL port of a
        # PostgreSQL container, which could never connect. There is now a
        # global MySQL container per `shared_database_container`, so the
        # combination is provisioned rather than refused. Nothing replaces the
        # guard: Hypersonic is still downgraded to isolated (with a warning) by
        # `_inject_liferay_db_env`, and `external` never consults a global
        # container at all.

        persist_osgi_arg = getattr(manager.args, "persist_osgi", None)
        if persist_osgi_arg is not None:
            persist_osgi = persist_osgi_arg
        else:
            persist_osgi = (
                str(project_meta.get("persist_osgi", "false")).lower() == "true"
            )

        no_captcha = (
            getattr(manager.args, "no_captcha", False)
            or str(project_meta.get("no_captcha", "false")).lower() == "true"
        )
        fast_login = (
            getattr(manager.args, "fast_login", False)
            or str(project_meta.get("fast_login", "false")).lower() == "true"
        )

        features = getattr(manager.args, "feature", None)
        if features:
            flat_features = []
            for f in features:
                flat_features.extend([x.strip() for x in f.split(",") if x.strip()])
            project_meta["features"] = ",".join(flat_features)

        project_meta.update(
            {
                "project_name": project_id,
                "tag": tag or "",
                "portal": str(is_portal).lower(),
                "host_name": host_name,
                # LDM-#1836: `or project_id`, not a bare reset. This bulk
                # update runs AFTER `_apply_inert_flags` has honoured
                # `-c/--container`, so assigning `project_id` unconditionally
                # threw that value away -- while `db_container_name`, set a
                # few lines earlier and absent from this dict, kept it. The
                # result was a split-brain naming: liferay container named
                # after the directory, database container after the flag.
                # Caught by the E2E assertion, not by the unit test, which
                # called the helper directly and so never crossed this line.
                "container_name": project_meta.get("container_name") or project_id,
                "ssl": str(ssl_val).lower(),
                "db_type": db_type or project_meta.get("db_type", "postgresql"),
                "port": port,
                "jvm_args": jvm_args,
                "use_shared_search": str(use_shared_search).lower(),
                # LDM-#1359: persisted so later commands agree with the run
                # that provisioned the project.
                "database_mode": db_mode_resolved,
                # LDM-#1362: same reasoning for search. Without this, every
                # later command resolved the mode from defaults and could
                # disagree with how the project was actually provisioned --
                # and `ldm info` had to guess it from the Liferay tag.
                "search_mode": search_mode,
                "no_vol_cache": str(no_vol_cache).lower(),
                "internal_state": str(internal_state).lower(),
                "no_jvm_verify": str(no_jvm_verify).lower(),
                "no_tld_skip": str(no_tld_skip).lower(),
                "no_captcha": str(no_captcha).lower(),
                "fast_login": str(fast_login).lower(),
                "persist_osgi": str(persist_osgi).lower(),
                "features": project_meta.get("features", ""),
                "env_type": env_type,
                "cpu_limit": cpu_limit,
                "mem_limit": mem_limit,
                "expose": str(share_expose_config["is_expose"]).lower(),
                "share": str(share_expose_config["is_share"]).lower(),
                "share_subdomain": share_expose_config["share_subdomain"] or "",
                "share_provider": share_expose_config["share_provider"],
                "share_image": share_expose_config["share_image"] or "",
                "share_inspector": str(share_expose_config["share_inspector"]).lower(),
                "share_domain": share_expose_config["share_domain"] or "",
                "archetype": archetype_name or project_meta.get("archetype", ""),
            }
        )

        context.set("host_name", host_name)
        context.set("tag", tag)
        context.set("db_type", db_type)
        # LDM-#1511: the mode travels with the engine. Downstream stages ask
        # "who owns the database" of this, not of `db_type`.
        context.set("db_mode", db_mode_resolved)
        context.set("use_shared_search", use_shared_search)
        # LDM-#2163: the resolved mode itself, not only the boolean derived
        # from it. The creation announcement names the mode, and inferring
        # "sidecar" from `not use_shared_search` would be wrong the moment a
        # third search mode exists.
        context.set("search_mode", search_mode)
        context.set("is_samples", is_samples)
        context.set("external_snapshot", external_snapshot)


class EnvironmentSetupStage(PipelineStage):
    """Initializes external volumes, seeds templates, and clears obsolete locks."""

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        project_meta = context.get("project_meta")
        paths = context.get("paths")
        is_new_project = context.get("is_new_project")
        tag = context.get("tag")
        db_type = context.get("db_type")
        project_id = context.get("project_id")

        if getattr(manager.args, "command", "") != "quickstart":
            UI.phase(1, 3, "Synchronizing Assets")

        # LDM-#1917: re-wire `migrate_layout`.
        #
        # It was never meant to be removed. `64c75e9f` rewrote `sync_stack`
        # wholesale -- 2,517 lines out of `stack.py` -- and the call went with
        # it, unmentioned in the commit message. `tests/test_stack.py` had
        # stubbed the method since before that, so nothing went red and it sat
        # unreachable for months while still being maintained: `c91c5123`
        # removed a chmod block from it a month AFTER it stopped being called.
        #
        # Two guarantees died with it, and neither was re-homed:
        #
        # * `osgi/marketplace` has no other Python creator. The only thing that
        #   makes it is a `mkdir -p` run INSIDE a container, which is skipped
        #   when there is no docker binary, under `--dry-run`, and on Windows
        #   -- while `composer.py` bind-mounts it unconditionally, so Docker
        #   creates the source as root (the LDM-#1134 hazard).
        # * `routes/default/dxp` is otherwise scaffolded only when some service
        #   mounts it. `_scaffold_routes_tree` matches a routes-root-plus-slash
        #   prefix and Liferay's own mount is the routes root exactly, so it
        #   never matches.
        #
        # Placed here, before `ComposerStage`, because the point is to deny
        # Docker the chance to create a bind-mount source itself -- which it
        # does as root. It must therefore run before anything is mounted, not
        # after. `safe_mkdir` announces rather than acts under `--dry-run`, and
        # every call is `exist_ok=True`, so this is idempotent and safe to run
        # on every pass.
        #
        # This is NOT retired by LDM-#1944. That is about the permissions
        # Liferay sets on content it writes at runtime; this is about who
        # creates the directory in the first place. Different failure modes.
        manager.migrate_layout(paths)

        # LDM-#1511: a pre-warmed seed is a database dump restored into a
        # container LDM owns. In `external` mode there is no such container, so
        # the lookup is skipped rather than attempted -- which is what happened
        # before by accident, because `db_type: "external"` produced a seed
        # filename that could never exist upstream.
        db_mode = context.get("db_mode")
        if (
            is_new_project
            and db_mode != "external"
            and manager.assets._ensure_seeded(tag, db_type, paths)
        ):
            from ldm_core.constants import SEED_VERSION

            # Merge the seed's meta INTO the context's, rather than replacing
            # it. The re-read exists because seed extraction can introduce keys
            # the pipeline has not seen; the context's dict holds everything
            # ConfigResolutionStage resolved from the CLI -- db_type, port,
            # host_name, container_name -- which for a NEW project has not been
            # written to disk yet.
            #
            # Replacing therefore discarded all of it. `ldm run <proj> --db
            # mysql --database-mode shared --port N` on a fresh project silently
            # became postgresql on 8080 with host_name None, so the MySQL global
            # was never created, and container_name=None reached the readiness
            # probe and raised
            #   TypeError: sequence item 4: expected str instance, NoneType found
            # which did not fail the run. The shared-database boot check has
            # failed on every v2.20.0 pre-release for this reason and passed on
            # every v2.19.x.
            #
            # setdefault, so CLI-resolved values stay authoritative and the seed
            # only contributes keys nobody has set.
            seed_meta = manager.read_meta(paths["root"]) or {}
            project_meta = context.get("project_meta")
            # LDM-#2778: a seed is a snapshot of someone else's project. Its
            # creator and last start are not this project's.
            from ldm_core.provenance import (
                CREATED_FROM,
                PROVENANCE_KEYS,
                seed_origin,
            )

            for _k, _v in seed_meta.items():
                if _k in PROVENANCE_KEYS:
                    continue
                project_meta.setdefault(_k, _v)
            project_meta["seeded"] = "true"
            project_meta["seed_version"] = str(SEED_VERSION)
            # Which seed this project came from (the question #2775 needed
            # answered). Set only when nothing earlier recorded an origin.
            project_meta.setdefault(
                CREATED_FROM, seed_origin(tag, db_type, SEED_VERSION)
            )
            manager.write_meta(paths["root"], project_meta)
            # LDM-#1509: this rebinds a LOCAL name. Without putting it back,
            # context["project_meta"] still holds the pre-seed dict, and the
            # later stages re-read that and write it straight back over the
            # file -- three times -- dropping `seeded` and `seed_version`.
            # `ldm doctor` then reported a genuinely seeded project as
            # "Vanilla (Not Seeded)" while the same run had printed
            # "Project bootstrapped from seed".
            context.set("project_meta", project_meta)
            if project_meta.get("archetype"):
                from ldm_core.constants import SCRIPT_DIR

                archetype_dir = (
                    SCRIPT_DIR
                    / "ldm_core"
                    / "resources"
                    / "archetypes"
                    / project_meta["archetype"]
                )
                if archetype_dir.exists():
                    import shutil

                    for item in archetype_dir.iterdir():
                        if item.name not in ["archetype.json", "compose-overlay.yml"]:
                            dest = paths["root"] / item.name
                            if item.is_dir():
                                shutil.copytree(item, dest, dirs_exist_ok=True)
                            else:
                                shutil.copy2(item, dest)
                    if project_meta["archetype"] == "keycloak-sso":
                        manager.runtime._generate_keycloak_realm(paths["root"])

            context.set("init_success", True)
            manager.register_project(
                project_id, paths["root"], host_name=project_meta.get("host_name")
            )
        elif is_new_project:
            context.set("init_success", True)
            manager.register_project(
                project_id, paths["root"], host_name=project_meta.get("host_name")
            )
        else:
            # LDM-#1324: register on EVERY run, not only when the project is
            # new. An existing project that was never registered -- created by
            # hand, cloned, or predating registration -- stayed unregistered
            # forever, discoverable only while it happened to sit one level
            # under the search directory, because find_dxp_roots() scans with
            # iterdir(). The E2E verification project is exactly that shape:
            # its directory and `meta` are written directly and then run, so
            # `is_new_project` is False and it was never recorded.
            #
            # This also refreshes `last_seen`, which was otherwise frozen at
            # creation time and useless for ordering by recency.
            manager.register_project(
                project_id, paths["root"], host_name=project_meta.get("host_name")
            )

        no_up = context.get("no_up")
        if no_up is None:
            no_up = getattr(manager.args, "no_up", False)
        if not no_up:
            manager.verify_runtime_environment(paths)

        if str(project_meta.get("persist_osgi", "false")).lower() == "true":
            osgi_state_dir = paths["state"]
            tag_marker = osgi_state_dir / ".ldm_tag"
            # LDM-#1285: `--vanilla` promises nothing pre-populated, and a
            # host-persisted OSGi state directory from a previous run is
            # pre-populated bundle state. Wiping it unconditionally here is what
            # makes the promise hold even when the tag has not changed --
            # otherwise `--persist-osgi` would quietly carry resolved bundles
            # into an instance the user asked to be pristine.
            is_vanilla = getattr(manager.args, "vanilla", False)
            if osgi_state_dir.exists():
                with contextlib.suppress(Exception):
                    saved_tag = (
                        tag_marker.read_text().strip() if tag_marker.exists() else None
                    )
                    if is_vanilla:
                        UI.warning(
                            "--vanilla: wiping persisted OSGi state so the "
                            "instance starts with no pre-resolved bundles."
                        )
                    if (is_vanilla or saved_tag != tag) and getattr(
                        context.manager, "dry_run", False
                    ):
                        # LDM-#2736: a dry run deletes nothing.
                        UI.detail(
                            f"[DRY RUN] Would wipe the OSGi state in {osgi_state_dir}."
                        )
                    elif is_vanilla or saved_tag != tag:
                        UI.warning(
                            f"OSGi state invalidation: Liferay tag changed from '{saved_tag}' to '{tag}'. Wiping state to prevent bundle conflicts."
                        )
                        import shutil

                        for item in osgi_state_dir.iterdir():
                            if item.is_dir():
                                shutil.rmtree(item, ignore_errors=True)
                            else:
                                item.unlink(missing_ok=True)
            osgi_state_dir.mkdir(parents=True, exist_ok=True)
            if tag:
                tag_marker.write_text(tag)

        # LDM-#2564: `--clean-state` was accepted here and never read, and
        # `--vanilla` left a seeded osgi/state folder in place, which the
        # hydration below then copied back into the volume on every run.
        clean_state = getattr(manager.args, "clean_state", False) is True
        is_vanilla_run = getattr(manager.args, "vanilla", False) is True
        if (clean_state or is_vanilla_run) and not no_up:
            from ldm_core.snapshot import osgi_state

            osgi_state.wipe_osgi_state(
                manager,
                paths["root"],
                project_meta,
                "requested by --clean-state"
                if clean_state
                else "--vanilla starts with no pre-resolved bundles",
                target_name=getattr(manager, "target", None),
            )

        use_volumes = manager.composer.is_using_named_volumes()
        if use_volumes and not no_up:
            # LDM-#817: a freshly-created Named Volume (via `docker volume
            # create` / `docker compose up` on first use, or after `ldm reset`
            # deletes and recreates one) starts out root-owned. Equinox runs
            # as UID 1000 inside the Liferay container and cannot create its
            # OSGi lock file in a root-owned, empty volume, crashing on first
            # boot with "Unable to create lock manager". #817 was closed
            # claiming this was fixed, but the actual chown injection was
            # never implemented -- reopened and fixed here for real, reusing
            # the same volume-ownership mechanism the snapshot-restore path
            # already relies on (LDM-420 in ldm_core/snapshot/volumes.py),
            # rather than depending entirely on the Liferay image's own
            # entrypoint to self-chown a volume it didn't create.
            manager.snapshot.volumes.hydrate_named_volumes_with_sync_wait(paths)

        es_data = paths["data"] / "elasticsearch8"
        if es_data.exists() and not use_volumes:
            UI.detail("Clearing stale search locks and enforcing permissions...")
            for lock_file in es_data.rglob("write.lock"):
                with contextlib.suppress(Exception):
                    lock_file.unlink()
            if platform.system().lower() != "windows":
                from ldm_core.utils import run_command

                # LDM-369 / LDM-#1507: `777` required, and this one is host-side
                # on purpose. `es_data` is the *sidecar* Elasticsearch index
                # directory, bind-mounted (this branch only runs when
                # `not use_volumes`) into the Liferay container, whose sidecar
                # ES process runs as uid 1000. The host owns the tree, so
                # without the world bits the sidecar fails its writes with
                # `access_denied_exception` and leaves the index read-only --
                # fragment indexing then fails silently (`d1677e84`).
                #
                # UNVERIFIED (LDM-#1507): why this is a plain host-side `chmod`
                # rather than `reclaim_volume_permissions` is not recorded
                # anywhere -- `d1677e84` introduced it without saying. It does
                # differ in two observable ways: it changes no ownership, and
                # it needs no helper container, so it still works when the
                # files are host-owned and costs no Docker round trip on a
                # path that runs immediately before every boot. It cannot
                # repair root-owned files, which the helper can. Do not
                # collapse the two without establishing which property the
                # sidecar actually depends on.
                run_command(["chmod", "-R", "777", str(es_data)], check=False)

        is_samples = context.get("is_samples")
        if is_samples:
            manager.config.sync_samples(paths)

        manager.write_meta(paths["root"], project_meta)


class ComposerStage(PipelineStage):
    """Generates compose definitions and applies overrides."""

    @staticmethod
    def _record_http_proxy_port(manager, project_meta, host_name):
        """Persist the proxy's observed http port for a `*.localhost` project.

        LDM-#2514: `resolve_access_url` serves `http://<host>` with no port
        only when this key says the proxy holds port 80. When port 80 was
        already taken, `setup_infrastructure` binds the proxy elsewhere; the
        project then falls back to Liferay's own published port, and the user
        is told so here rather than handed a URL that does not answer.
        """
        ports = None
        try:
            ports = manager.infra.get_proxy_ports()
        except Exception:
            ports = None
        http_port = ports.get("http") if isinstance(ports, dict) else None
        if not http_port:
            project_meta.pop("http_proxy_port", None)
            return
        project_meta["http_proxy_port"] = http_port
        if int(http_port) != 80:
            from ldm_core.handlers.composer import resolve_access_url

            UI.warning(
                f"Port 80 is not available to the global proxy (it is on "
                f"{http_port}), so '{host_name}' cannot be served without a "
                f"port. Liferay is reachable at "
                f"{resolve_access_url(host_name, project_meta, False)}."
            )

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        project_meta = context.get("project_meta")
        paths = context.get("paths")
        host_name = context.get("host_name")
        use_shared_search = context.get("use_shared_search")
        tag = context.get("tag")

        # LDM-#2743: each extension's routes BEFORE this stage places the zips,
        # because a running Liferay starts re-publishing them as soon as a zip
        # lands. ExecutionStage compares after readiness.
        context.set("routes_before", _snapshot_extension_routes(paths))

        last_lr_ver = project_meta.get("last_run_liferay_version")
        is_upgrade = False
        if last_lr_ver and tag:
            try:
                is_upgrade = manager.parse_version(tag) > manager.parse_version(
                    last_lr_ver
                )
            except Exception:
                pass

        upgrade_db = False
        if is_upgrade:
            backup_on_upgrade = getattr(manager.args, "backup_on_upgrade", False)
            no_backup_on_upgrade = getattr(manager.args, "no_backup_on_upgrade", False)

            if not backup_on_upgrade and not no_backup_on_upgrade:
                if not manager.non_interactive:
                    UI.warning(
                        f"Upgrade detected: Liferay version is changing from '{last_lr_ver}' to '{tag}'."
                    )
                    if UI.confirm(
                        "Would you like to take a database backup snapshot before proceeding?",
                        default=True,
                    ):
                        backup_on_upgrade = True

            if backup_on_upgrade:
                from ldm_core.utils import sanitize_id

                container_name = sanitize_id(
                    project_meta.get("liferay_container_name")
                    or project_meta.get("container_name")
                    or paths["root"].name
                )
                db_container = project_meta.get("db_container_name")
                if not db_container:
                    db_container = f"{container_name}-db"

                from ldm_core.utils import (
                    ldm_manages_database_container,
                    resolve_database_mode,
                )

                db_mode = resolve_database_mode(project_meta, manager.defaults)
                use_shared_db = db_mode == "shared"

                import shutil

                # LDM-#1511: "is there a database container LDM can start" is a
                # question about the mode. It used to be asked of the engine.
                if ldm_manages_database_container(db_mode) and shutil.which("docker"):
                    is_running = manager.run_command(
                        ["docker", "ps", "-q", "-f", f"name=^{db_container}$"],
                        check=False,
                    )
                    compose_file = paths["root"] / "docker-compose.yml"
                    if compose_file.exists() and not is_running:
                        UI.detail(
                            "Starting database container temporarily to take a snapshot backup..."
                        )
                        db_svc = compose_db_service_name(paths, project_meta)
                        db_args = (
                            ["up", "-d", db_svc] if not use_shared_db else ["up", "-d"]
                        )
                        manager.run_command(
                            [*get_compose_cmd(), "-f", str(compose_file), *db_args]
                        )
                        time.sleep(5)

                    snapshot_name = f"Pre-upgrade snapshot to {tag}"
                    try:
                        manager.snapshot.cmd_snapshot(
                            context.get("project_id"), name=snapshot_name
                        )
                        UI.success(
                            f"Database backup snapshot '{snapshot_name}' created successfully."
                        )
                    except Exception as e:
                        UI.warning(f"Failed to create pre-upgrade database backup: {e}")

            if getattr(manager.args, "upgrade_db", False):
                upgrade_db = True
            elif getattr(manager.args, "no_upgrade_db", False):
                upgrade_db = False
            elif not manager.non_interactive:
                UI.warning(
                    "New Liferay versions often require a database schema upgrade."
                )
                if UI.confirm(
                    "Do you want to run Liferay's database auto-upgrade tool on startup?",
                    default=True,
                ):
                    upgrade_db = True

        liferay_env = ["LIFERAY_HOME=/opt/liferay"]
        if upgrade_db:
            liferay_env.append(
                "LIFERAY_UPGRADE_PERIOD_DATABASE_PERIOD_AUTO_PERIOD_RUN=true"
            )

        if not use_shared_search:
            is_es8 = manager.parse_version(tag) >= (2024, 1, 0) if tag else True
            es_ver = "8" if is_es8 else "7"
            es_main_conf = (
                paths.get("configs", paths["root"] / "osgi" / "configs")
                / f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConfiguration.config"
            )
            if es_main_conf.exists():
                UI.warning(
                    f"Custom Elasticsearch OSGi configs detected in '{es_main_conf.parent.name}', but LDM Shared Search is disabled."
                )
                search_mode_arg = getattr(manager.args, "search_mode", None)
                choice = "1"
                if search_mode_arg == "sidecar" or getattr(
                    manager.args, "sidecar", False
                ):
                    choice = "2"
                elif search_mode_arg == "shared":
                    choice = "3"
                elif search_mode_arg == "remote":
                    choice = "1"
                elif not manager.non_interactive:
                    UI.detail(
                        "How would you like to resolve this search configuration?"
                    )
                    UI.detail(
                        "  [1] Keep configs: Connect to my own external Remote cluster (Default)"
                    )
                    UI.detail(
                        "  [2] Delete configs: Fallback to LDM Sidecar (Internal) mode"
                    )
                    UI.detail(
                        "  [3] Delete configs: Migrate to LDM Global (Shared) Search"
                    )
                    choice = UI.ask("Select an option [1/2/3]", "1").strip()
                if choice == "2":
                    es_main_conf.unlink()
                    es_conn_conf = es_main_conf.with_name(
                        f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConnectionConfiguration.config"
                    )
                    if es_conn_conf.exists():
                        es_conn_conf.unlink()
                    UI.success("Removed custom configs. Proceeding with Sidecar mode.")
                elif choice == "3":
                    es_main_conf.unlink()
                    es_conn_conf = es_main_conf.with_name(
                        f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConnectionConfiguration.config"
                    )
                    if es_conn_conf.exists():
                        es_conn_conf.unlink()
                    use_shared_search = True
                    project_meta["use_shared_search"] = "true"
                    manager.write_meta(paths["root"], project_meta)
                    context.set("use_shared_search", True)
                    UI.success("Migrating to Global Shared Search.")
                else:
                    UI.detail(
                        "Keeping custom configs. LDM Sidecar injection will be bypassed."
                    )

        from ldm_core.utils import resolve_database_mode

        # LDM-#1359: this resolution was already correct -- it passes the CLI
        # override. The defect was `_inject_liferay_db_env` in composer.py
        # omitting it, so the compose file and this disagreed. Kept explicit
        # (rather than reusing the earlier local, which is in another stage's
        # scope) and now backed by the persisted meta value.
        db_mode = resolve_database_mode(
            project_meta,
            manager.defaults,
            getattr(manager.args, "database_mode", None),
        )
        use_shared_db = db_mode == "shared"
        context.set("db_mode", db_mode)
        context.set("use_shared_db", use_shared_db)
        if use_shared_db or use_shared_search:
            UI.detail("Utilizing Global Shared Infrastructure")

        # LDM-#2154: tell the PORTAL its own domain, not just the extensions.
        #
        # Liferay publishes `com.liferay.lxc.dxp.main.domain` into
        # `routes/default/dxp`, and every client extension resolves the portal
        # through that file -- but it derives the value from its own company
        # virtual host, which nothing set. So a project created with
        # `--host-name` published `localhost`, measured 2026-10-13, and an
        # extension served on the real host name was sent to localhost while
        # the portal registered its OAuth redirect URIs against the same wrong
        # value.
        #
        # `LIFERAY_LXC_DXP_MAIN_DOMAIN` does NOT do this. It is set on the
        # extension containers (composer.py) and the portal ignores it --
        # measured by setting it on the liferay service, deleting the tree and
        # recreating the container, which republished `localhost:8080`
        # unchanged.
        #
        # These two are Liferay's own mechanism, from its portal.properties:
        # the first sets the default company's virtual host, the second
        # re-applies it on EVERY startup. The second is what covers a project
        # whose database already carries the wrong value -- seeded, imported,
        # or restored from a snapshot taken on another host -- where setting
        # the name alone would be ignored because the company already exists.
        #
        # Measured: a fresh project with both set published
        # `aica-e2e.demo:8080` on its FIRST boot, with the virtualhost row
        # written by Liferay itself and no restart.
        #
        # Deliberately applied for localhost too, so the published value is
        # LDM's to predict on every project rather than only on custom-host
        # ones. It does mean LDM owns the default company's virtual host: a
        # value set by hand in the Control Panel is re-applied on the next
        # boot. That is the right trade for demo and testbed environments,
        # which is what LDM builds.
        liferay_env.extend(
            [
                f"LIFERAY_COMPANY_PERIOD_DEFAULT_PERIOD_VIRTUAL_PERIOD_HOST_PERIOD_NAME={host_name}",
                "LIFERAY_COMPANY_PERIOD_DEFAULT_PERIOD_VIRTUAL_PERIOD_HOST_PERIOD_SYNC_PERIOD_ON_PERIOD_STARTUP=true",
            ]
        )

        if host_name != "localhost":
            liferay_env.extend(
                [
                    "LIFERAY_WEB_PERIOD_SERVER_PERIOD_DISPLAY_PERIOD_NODE_PERIOD_NAME=true",
                    "LIFERAY_REDIRECT_PERIOD_URL_PERIOD_IPS_PERIOD_ALLOWED=127.0.0.1,0.0.0.0/0",
                ]
            )

        import shutil

        no_up = context.get("no_up")
        if no_up is None:
            no_up = getattr(manager.args, "no_up", False)

        if shutil.which("docker") and not no_up:
            # Reads the TargetContext ProjectInitializationStage already
            # resolved (and possibly pinned) for this command -- falls back
            # to the pre-migration ad-hoc lookup only when this stage is
            # invoked directly without running the full pipeline first
            # (isolated unit tests), so a real target never gets resolved
            # (and no pin ever written) outside the one real call site.
            target_context = context.get("target_context")
            if target_context is not None:
                target_name = target_context.target.name
            else:
                target_name = getattr(manager, "target", None) or (
                    project_meta.get("target")
                    if isinstance(project_meta, dict)
                    else None
                )
            manager.infra._ensure_network(target_name)

        ssl_enabled = str(project_meta.get("ssl", "false")).lower() == "true"
        ssl_port = project_meta.get("ssl_port", 443)

        # LDM-#1568: a custom host name with SSL off gets no Traefik router --
        # `composer.py` emits routing labels only under `if ssl_enabled`, and
        # they are hardcoded to `tls=true` / `entrypoints=websecure`, so there
        # is no http entrypoint to front it with. The project is reachable only
        # on Liferay's own published port, which is what the shared URL
        # resolver reports everywhere. That is a legitimate thing for a package
        # to intend (the AICA `.ldmp` declares exactly this), so say what the
        # user gets rather than refusing to start.
        #
        # LDM-#2514: a `*.localhost` name is not a custom host name. Without
        # SSL it is the normal named-local case and is fronted by the proxy's
        # plain-HTTP router (provisioned below), so it gets no warning.
        from ldm_core.hostnames import is_custom_domain, routes_http_via_proxy

        http_proxy = routes_http_via_proxy(host_name, ssl_enabled)
        if not http_proxy:
            # A recorded proxy port only means something while the project is
            # routed through the proxy's HTTP router.
            project_meta.pop("http_proxy_port", None)
        if is_custom_domain(host_name) and not ssl_enabled:
            from ldm_core.handlers.composer import resolve_access_url

            UI.warning(
                f"'{host_name}' is a custom host name but SSL is disabled, so no "
                f"proxy will front it. Liferay is reachable at "
                f"{resolve_access_url(host_name, project_meta, False)} only -- "
                f"point that name at this host and keep the port. Re-run with "
                f"--ssl to serve it on https://{host_name} through the global "
                f"proxy."
            )

        # Provision what the resolved modes actually need, and only when
        # something is being started.
        #
        # Deliberately OUTSIDE the `ssl_enabled or --search or use_shared_db`
        # gate below: a shared-SEARCH-only project satisfies none of those, so
        # nesting this inside it meant the provisioning never ran for exactly
        # the case #1363 is about. Found by booting it -- the static reading
        # looked correct.
        # LDM-#1361: the engine decides WHICH global container is provisioned,
        # so it has to be read here and threaded through. Reads the persisted
        # meta (ProjectInitializationStage writes `db_type`), which is the same
        # source the compose file's JDBC URL is built from -- so the container
        # provisioned and the container Liferay dials cannot disagree.
        shared_db_type = project_meta.get("db_type", "postgresql")

        if shutil.which("docker") and not no_up:
            if use_shared_search:
                UI.detail("Ensuring global search service is running...")
                manager.infra.setup_global_search()
                # LDM-#2247: a cluster can be yellow on a disk too full to take
                # this project's new index; refuse before the boot hangs.
                from ldm_core.utils import search_index_prefix

                manager.infra.ensure_search_has_room(
                    search_index_prefix(
                        project_meta.get("container_name") or context.get("project_id")
                    )
                )
            if use_shared_db:
                UI.detail("Ensuring global database service is running...")
                manager.infra.setup_global_database(db_type=shared_db_type)

        if (
            ssl_enabled
            or http_proxy
            or getattr(manager.args, "search", False)
            or use_shared_db
        ):
            infra_start = time.time()
            resolved_ip = manager.get_resolved_ip(host_name) or "127.0.0.1"
            if ssl_enabled and not no_up:
                ssl_start = time.time()
                actual_home = get_actual_home()
                cert_dir = actual_home / "liferay-docker-certs"
                manager.infra.setup_ssl(cert_dir, host_name)
                if manager.verbose:
                    UI.debug(
                        f"SSL certificate generation took: {UI.format_duration(time.time() - ssl_start)}"
                    )

            import shutil

            if shutil.which("docker") and not no_up:
                ssl_port = manager.infra.setup_infrastructure(
                    resolved_ip,
                    ssl_port,
                    use_ssl=ssl_enabled,
                    quiet=getattr(manager.args, "quiet", False),
                    use_shared_search=use_shared_search,
                    use_shared_db=use_shared_db,
                    db_type=shared_db_type,
                    use_proxy=http_proxy,
                )
            project_meta["ssl_port"] = ssl_port

            # LDM-#2514: record the proxy's http port, so every URL LDM
            # reports (`resolve_access_url`) can tell whether the port-free
            # `http://<project>.localhost` is really served. Only what was
            # observed is recorded: a proxy that could not be inspected leaves
            # no key, and the URL falls back to Liferay's own published port.
            if http_proxy and shutil.which("docker") and not no_up:
                self._record_http_proxy_port(manager, project_meta, host_name)

            # LDM-#1363: `ldm run` assumed the global infrastructure was
            # already up. For search this meant Liferay was pointed at
            # `liferay-search-global:9200` and started against a container that
            # did not exist -- it then indexed nowhere, silently. For the
            # database the `docker exec liferay-db-global` below simply failed.
            #
            # Neither container was provisioned here: `setup_global_search` and
            # `setup_global_database` were only reachable via `ldm infra setup`
            # (handlers/infra.py) and, for search, an interactive prompt in
            # runtime/search.py that `ldm run` never reaches. #1365 made this
            # routine -- the test suite removed `liferay-search-global` on every
            # run -- so a developer's next shared-search project booted broken.
            #
            if shutil.which("docker") and use_shared_db and not no_up:
                # LDM-#1401: honour the active target. These commands used the
                # bare `docker` executable while every neighbour resolves a
                # prefix, so for a project on a remote target the global
                # container was created on the REMOTE engine (see
                # infra.setup_global_database, which resolves it correctly)
                # while this per-project CREATE DATABASE ran against the LOCAL
                # daemon. The existence check runs with check=False, so a local
                # daemon without that container simply returns nothing and the
                # create proceeds -- failing, if at all, with an error naming
                # the wrong daemon.
                #
                # Resolved here rather than reusing the `target_name` computed
                # earlier in this method: that binding sits inside a different
                # conditional and is not guaranteed to exist at this point.
                #
                # Shared *database* on a remote target is supported --
                # setup_global_search's docstring records that the first-time
                # remote limitation is specific to search, whose data dirs are
                # host bind-mounts, and contrasts it with the database's
                # Docker-managed named volume.
                from ldm_core.docker_service import DockerService
                from ldm_core.utils import shared_database_container

                _shared_db_target = context.get("target_context")
                if _shared_db_target is not None:
                    _shared_db_target_name = _shared_db_target.target.name
                else:
                    _shared_db_target_name = getattr(manager, "target", None) or (
                        project_meta.get("target")
                        if isinstance(project_meta, dict)
                        else None
                    )
                docker_prefix = DockerService.get_docker_cmd_prefix(
                    _shared_db_target_name
                )

                global_db = shared_database_container(shared_db_type)
                db_name = shared_database_name(context.get("project_id"))
                is_mysql_global = str(shared_db_type).lower() in ("mysql", "mariadb")
                UI.detail(f"Ensuring global database '{db_name}' exists...")

                if is_mysql_global:
                    # LDM-#1361: the DDL runs as `root`, not `lportal`. The
                    # official MySQL image grants MYSQL_USER privileges on
                    # MYSQL_DATABASE only, so `lportal` cannot CREATE DATABASE
                    # at all -- and the GRANT below is what lets Liferay, which
                    # connects as `lportal`, use the database once it exists.
                    # Omitting it produces a successful create followed by an
                    # access-denied at Liferay boot. Matches the `root`
                    # credentials the teardown DROP in runtime/orchestration.py
                    # already assumes.
                    check_cmd = [
                        *docker_prefix,
                        "exec",
                        global_db,
                        "mysql",
                        "-u",
                        "root",
                        "-ptest",
                        "-N",
                        "-B",
                        "-e",
                        f"SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = '{db_name}'",  # nosec B608
                    ]
                    create_cmd = [
                        *docker_prefix,
                        "exec",
                        global_db,
                        "mysql",
                        "-u",
                        "root",
                        "-ptest",
                        "-e",
                        (
                            f"CREATE DATABASE IF NOT EXISTS {db_name} "
                            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; "
                            f"GRANT ALL PRIVILEGES ON {db_name}.* TO 'lportal'@'%'; "
                            "FLUSH PRIVILEGES;"
                        ),
                    ]
                else:
                    check_cmd = [
                        *docker_prefix,
                        "exec",
                        global_db,
                        "psql",
                        "-U",
                        "lportal",
                        "-d",
                        "lportal",
                        "-tc",
                        f"SELECT 1 FROM pg_database WHERE datname = '{db_name}'",  # nosec B608
                    ]
                    create_cmd = [
                        *docker_prefix,
                        "exec",
                        global_db,
                        "psql",
                        "-U",
                        "lportal",
                        "-d",
                        "lportal",
                        "-c",
                        f"CREATE DATABASE {db_name};",
                    ]

                exists_check = manager.run_command(
                    check_cmd, check=False, capture_output=True
                )
                if not exists_check or "1" not in exists_check:
                    manager.run_command(create_cmd, check=True)
                    UI.success(
                        f"Created database '{db_name}' on global "
                        f"{'MySQL' if is_mysql_global else 'PostgreSQL'} container."
                    )

            if manager.verbose:
                UI.debug(
                    f"Infrastructure setup took: {UI.format_duration(time.time() - infra_start)}"
                )

        config_handler = manager.config
        config_handler.sync_common_assets(paths, version=tag, project_meta=project_meta)
        # LDM-#2289: bundles working around Liferay defects, for the lines
        # they apply to. Internal; see portal_workarounds.
        sync_workarounds(manager, paths, tag)
        config_handler.sync_logging(paths)
        config_handler.remove_portal_ext(paths, ["include-and-override"])

        manager.composer.write_docker_compose(
            paths,
            project_meta,
            liferay_env=liferay_env,
            target_context=context.get("target_context"),
        )

        import shutil

        if shutil.which("docker"):
            UI.debug("Validating generated docker-compose.yml syntax...")
            manager.run_command(
                [*get_compose_cmd(), "config", "--quiet"],
                cwd=str(paths["root"]),
                check=True,
            )

        compose_file = paths["root"] / "docker-compose.yml"
        if compose_file.exists() and not no_up:
            import yaml

            try:
                with open(compose_file) as f:
                    compose_data = yaml.safe_load(f) or {}
                ports_to_check = []
                services = compose_data.get("services", {})
                for svc_name, svc_conf in services.items():
                    ports = svc_conf.get("ports", [])
                    for port_entry in ports:
                        if isinstance(port_entry, str):
                            parts = port_entry.split(":")
                            if len(parts) >= 2:
                                host_port = parts[-2]
                                if host_port.isdigit():
                                    ports_to_check.append((svc_name, int(host_port)))
                        elif isinstance(port_entry, dict):
                            published = port_entry.get("published")
                            if published:
                                ports_to_check.append((svc_name, int(published)))
                from ldm_core.docker_service import DockerService

                # LDM-#1727: every question below is about the machine the
                # container will run on, which is not this one when --target
                # names a node. All three DockerService helpers already take a
                # target; the call sites simply never passed one, so a remote
                # run was refused for conflicts on the operator's laptop and
                # cleared for conflicts on the node.
                target_context = context.get("target_context")
                target_name = (
                    target_context.target.name if target_context is not None else None
                )
                is_remote = bool(
                    target_context is not None and target_context.is_remote
                )
                where = f"node '{target_name}'" if is_remote else "the host"

                # LDM-#1417: ask Docker's allocator, once, before probing any
                # socket. `docker compose up` refuses a taken port from this
                # table -- "port is already allocated" -- without ever
                # attempting a host bind, and on Windows the socket probes
                # cannot see a container-held port at all. Resolved here
                # rather than per-service so the whole loop costs one call.
                docker_held_ports = DockerService.published_host_ports(target_name)

                for svc_name, mapped_port in ports_to_check:
                    container_name = (
                        services[svc_name].get("container_name")
                        or f"{context.get('project_id')}-{svc_name}-1"
                    )

                    if not DockerService.is_running(container_name, target_name):
                        # LDM-#1727: the socket probe is local-only and stays
                        # that way. Probing the node's published port from here
                        # answers a different question -- measured against a
                        # real node, a port held by a running container timed
                        # out rather than connecting, because the security
                        # group drops it. A probe that reports "free" for a
                        # port that is in use is worse than no probe, so on a
                        # remote target the allocator above is the sole
                        # authority (which is what its own docstring argues it
                        # should be anyway).
                        if mapped_port in docker_held_ports or (
                            not is_remote
                            and not manager.check_port("127.0.0.1", mapped_port)
                        ):
                            # LDM-#996: staying fatal here is deliberate. By this
                            # point the port is written into the generated
                            # docker-compose.yml, so moving it means regenerating
                            # the compose file, not just picking a new number.
                            #
                            # LDM-#1350: the *advice* was wrong, though. Telling
                            # the user to stop a process contradicts LDM's own
                            # documented behaviour of moving to the next free
                            # port, which the pre-flight check really does
                            # (handlers/base.py). The pre-flight printed nothing
                            # because the port was genuinely free when it ran;
                            # what sits between the two checks is a seed download
                            # that can take minutes. Re-running is what actually
                            # resolves it, so name the port a re-run would pick.
                            #
                            # Bounded scan, not find_available_port(): that walks
                            # to 65535 and would issue ~57k probes on a busy host,
                            # inside an error path. A short window gives the same
                            # answer whenever one exists nearby, since the
                            # pre-flight also takes the first free port above this
                            # one.
                            alternative = next(
                                (
                                    candidate
                                    for candidate in range(
                                        mapped_port + 1,
                                        min(mapped_port + 21, 65536),
                                    )
                                    if candidate not in docker_held_ports
                                    and (
                                        is_remote
                                        or manager.check_port("127.0.0.1", candidate)
                                    )
                                ),
                                None,
                            )
                            # LDM-#1397: the promise of a re-run picking another
                            # port is only true for the port the pre-flight
                            # actually governs, on an interactive run. Under -y
                            # the pre-flight dies rather than re-selecting
                            # (handlers/base.py), and services with a literal
                            # port in the compose builder -- kibana's 5601,
                            # lfr-tunnel's 4040 -- are never pre-flighted at all,
                            # so a re-run regenerates the same port and fails
                            # identically. Promising otherwise sends the user
                            # round a loop that cannot terminate.
                            preflight_governs = svc_name == "liferay"
                            non_interactive = getattr(manager, "non_interactive", False)
                            if (
                                alternative
                                and preflight_governs
                                and not non_interactive
                            ):
                                tip = (
                                    f"Re-run 'ldm run' -- the pre-flight check will "
                                    f"select port {alternative} instead. Or free up "
                                    f"port {mapped_port} on {where} and re-run to keep it."
                                )
                            elif preflight_governs and non_interactive:
                                tip = (
                                    f"A re-run will fail the same way: with -y the "
                                    f"pre-flight refuses rather than moving the port. "
                                    f"Free up port {mapped_port} on {where}, or set an "
                                    f"explicit one with --port, then re-run."
                                )
                            else:
                                tip = (
                                    f"Service '{svc_name}' has a fixed port, so a "
                                    f"re-run will produce {mapped_port} again. Free "
                                    f"up port {mapped_port} on {where}, or disable/move "
                                    f"that service, then re-run."
                                )
                            # LDM-#1479: say what is HOLDING the port, not just
                            # what needs it. Working that out is per-OS and is
                            # the slow part of resolving a conflict. Diagnosis
                            # is best-effort and must never change the outcome:
                            # this is still exit 4 with the same advice if
                            # nothing can be identified.
                            holder = None
                            try:
                                from ldm_core.utils import native_port_listener

                                container = DockerService.container_publishing_port(
                                    mapped_port, target_name
                                )
                                if container:
                                    holder = f"container '{container}'"
                                elif not is_remote:
                                    # LDM-#1727: native_port_listener reads
                                    # *this* machine's socket table, so on a
                                    # remote target it would name a local PID
                                    # for a conflict on the node -- the
                                    # specific wrong answer this issue was
                                    # filed about.
                                    listener = native_port_listener(mapped_port)
                                    if listener:
                                        holder = listener
                            except Exception as diag_err:  # pragma: no cover
                                UI.debug(f"Port holder lookup failed: {diag_err}")

                            held_by = (
                                f" It is currently held by {holder}." if holder else ""
                            )
                            UI.die(
                                f"Port conflict detected: Port {mapped_port} is already in use on {where} "
                                f"and is required by service '{svc_name}' in your compose configuration."
                                f"{held_by}",
                                tip=tip,
                                exit_code=4,
                            )
            except SystemExit:
                raise
            except Exception as e:
                UI.debug(
                    f"Failed to check port collisions from docker-compose.yml: {e}"
                )

        manager.write_meta(paths["root"], project_meta)


def _verify_pinned_mac(manager, context, project_meta) -> None:
    """Pipeline wrapper around the shared MAC check (LDM-#1752).

    The body moved to `ldm_core.runtime.mac_pin` so `ldm start` and
    `ldm restart` can run it too -- this pipeline is the one path where a
    mismatch cannot occur, because `mac_address` is part of the compose service
    spec and compose recreates the container whenever it changes (LDM-#1798).

    LDM-#1799: dry-run is read from the manager, not the context. The previous
    `context.get("dry_run")` was never true -- nothing writes that key -- so a
    dry run inspected a container it had not created and warned that it could
    not read its MAC. The rest of this file reads `manager.dry_run`, which is
    the tell that should have been checked before writing the guard.
    """
    from ldm_core.runtime.mac_pin import verify_pinned_mac

    target_name = getattr(manager, "target", None) or (
        project_meta.get("target") if isinstance(project_meta, dict) else None
    )
    project_id = context.get("project_id")
    verify_pinned_mac(
        project_meta,
        target_name,
        dry_run=bool(getattr(manager, "dry_run", False)),
        # From the run pipeline the container has just been created, so a
        # mismatch means the toolchain ignored the request -- a plain re-run
        # would recreate it identically. Removing it first is the escape.
        recreate_hint=f"ldm rm {project_id} && ldm run {project_id}",
    )


def _verify_container_hostname(manager, context, project_meta) -> None:
    """Pipeline wrapper around `verify_container_hostname` (LDM-#2445)."""
    from ldm_core.runtime.container_hostname import verify_container_hostname

    target_name = getattr(manager, "target", None) or (
        project_meta.get("target") if isinstance(project_meta, dict) else None
    )
    project_id = context.get("project_id")
    verify_container_hostname(
        project_meta,
        target_name,
        dry_run=bool(getattr(manager, "dry_run", False)),
        recreate_hint=f"ldm stop {project_id} && ldm run {project_id} --force-recreate",
    )


def _patch_docker_prefix(manager, target_context):
    """Returns the `docker` argv prefix to use for `docker cp` (LDM-#1264).

    `compose_base` cannot be reused: it is a *compose* prefix, and `cp` is a
    plain docker subcommand. A remote target carries its own prefix; otherwise
    resolve from the manager's target the same way the compose prefix is.
    """
    if target_context is not None and target_context.is_remote:
        return target_context.docker_prefix

    from ldm_core.docker_service import DockerService

    return DockerService.get_docker_cmd_prefix(getattr(manager, "target", None))


#: LDM-#2145: bound on the pre-run disk probe. The probe is a `docker run` on
#: the node, so a first use may pull alpine; past this, the run proceeds
#: unmeasured rather than waiting on it.
_REMOTE_DISK_PROBE_TIMEOUT = 30


def _warn_if_remote_disk_low(target_context) -> None:
    """Warns before a remote run when the node's Docker disk is nearly full.

    LDM-#2145: `_check_host_disk_space` correctly skips a remote target --
    this host's free space says nothing about the node -- and nothing took its
    place, so a long-lived node filled to 98MB free while every `ldm run`
    against it synced and started without asking. The failure then surfaced
    as an intermittently hanging `yarn install`, not as a full disk.

    Warns, never refuses: a hard stop on a shared node is its own hazard. A
    probe that fails, times out or returns nothing parsable is silent, so
    being unable to measure never blocks a run.
    """
    from ldm_core.diagnostics.doctor import (
        LOW_DISK_THRESHOLD_BYTES,
        measure_engine_free_bytes,
    )

    free = measure_engine_free_bytes(
        target_context.docker_prefix, timeout=_REMOTE_DISK_PROBE_TIMEOUT
    )
    if free is None or free >= LOW_DISK_THRESHOLD_BYTES:
        return

    name = target_context.target.name
    UI.warning(
        f"Target node '{name}' has only {free / (1024**3):.1f}GB free on "
        f"Docker's filesystem. Builds and the running stack can exhaust it "
        f"mid-run, and that failure rarely looks like a full disk."
    )
    # `--images` is what reaches unused images and build cache, which held
    # 18GB of the measured node's 28GB; plain `prune` leaves both alone.
    UI.hint(
        f"Reclaim unused images and build cache on the node (it may be shared "
        f"with other projects): ldm prune --node {name} --images"
    )


def _hold_back_for_first_boot(paths, project_meta):
    """Keep batch and site-initializer zips out of the first boot. LDM-#2614.

    The pack and import paths already park them, but a zip can arrive by a
    path that does not: a samples package packed by an older LDM, or one
    copied in by hand. `deploy_pending` puts them back once the portal is
    healthy, batch first.
    """
    if not isinstance(project_meta, dict) or not paths:
        return
    if str(project_meta.get(FIRST_BOOT_PENDING, "")).lower() != "true":
        return
    from ldm_core.workspace.site_initializers import hold_back_for_first_boot

    staged = hold_back_for_first_boot(paths["root"])
    if staged:
        UI.detail(
            "  + Held back until the portal is ready (LDM-#2614): " + ", ".join(staged)
        )


def _foreign_volumes(manager, paths, project_meta, docker_prefix):
    """``[(volume, owner uuid, created)]`` this new project would inherit.

    LDM-#2629. Only a volume that exists AND carries another project's
    `com.liferay.ldm.project.uuid` counts: that label is exact ownership
    (LDM-#1395). A volume with no uuid label may be one this run's own
    restore just created, so it is not refused on a guess.
    """
    import json as _json

    import yaml

    from ldm_core.utils import LDM_VOLUME_LABEL_UUID

    our_uuid = project_meta.get("uuid")
    compose = Path(paths["root"]) / "docker-compose.yml"
    if not our_uuid or not compose.is_file():
        return []
    try:
        declared = (yaml.safe_load(compose.read_text()) or {}).get("volumes") or {}
    except Exception:
        return []
    foreign = []
    for key, spec in declared.items():
        spec = spec if isinstance(spec, dict) else {}
        if spec.get("external"):
            continue
        name = spec.get("name") or key
        out = manager.run_command(
            [
                *docker_prefix,
                "volume",
                "inspect",
                "--format",
                "{{json .Labels}}|{{.CreatedAt}}",
                name,
            ],
            check=False,
            timeout=60,
        )
        if not out or "|" not in out:
            continue  # absent: compose creates it, ours
        raw_labels, _, created = out.partition("|")
        try:
            labels = _json.loads(raw_labels) or {}
        except Exception:
            continue
        owner = labels.get(LDM_VOLUME_LABEL_UUID)
        if owner and owner != our_uuid:
            foreign.append((name, owner, created.strip()))
    return foreign


def _refuse_foreign_volumes(manager, paths, project_meta, docker_prefix):
    """A new project must not boot on another project's data. LDM-#2629.

    `ldm down` leaves named volumes behind, and compose reuses any volume
    whose name matches, so a project created later under the same name booted
    its "first" boot on the old project's database -- seen in the v2.27.2-pre.1
    checks, where both site initializers then failed. Refused, never deleted:
    removing a database is the user's decision.
    """
    if not isinstance(project_meta, dict) or not paths:
        return
    if str(project_meta.get(FIRST_BOOT_PENDING, "")).lower() != "true":
        return
    foreign = _foreign_volumes(manager, paths, project_meta, docker_prefix)
    if not foreign:
        return
    lines = "\n".join(
        f"  {name}  (project uuid {owner}, created {created or 'unknown'})"
        for name, owner, created in foreign
    )
    names = " ".join(name for name, _o, _c in foreign)
    UI.die(
        "This new project would start on volumes another project left behind.",
        details=(
            "These already exist and belong to a different project of the same "
            f"name:\n{lines}\nStarting now would boot on that project's data."
        ),
        tip=(
            "If that data is not needed, remove the volumes and run again:\n"
            f"    docker volume rm {names}\n"
            "or create this project under another name."
        ),
    )


def _snapshot_extension_routes(paths):
    """LDM-#2743: each extension's routes fingerprint, or None if unreadable.

    Best effort: a project with no compose file yet (its first run) has no
    extension container to restart, and this must never fail a run.
    """
    from ldm_core.runtime.extension_restart import snapshot_routes

    try:
        return snapshot_routes(paths)
    except Exception as e:
        UI.trace(f"Routes snapshot skipped: {e}")
        return None


def _restart_extensions_whose_routes_changed(manager, context, paths, compose_base):
    """LDM-#2743: restart an extension whose routes Liferay rewrote in this run.

    `ldm run` already rebuilds every extension image (`pull_policy: build`)
    and recreates a container whose image changed, so new code is covered. A
    container whose image did not change keeps running with the credentials it
    read at startup, and Liferay can re-publish them after that. Local only:
    on a remote target Liferay writes the routes on the node.
    """
    target_context = context.get("target_context")
    if target_context is not None and target_context.is_remote:
        return
    from ldm_core.docker_service import DockerService
    from ldm_core.runtime.extension_restart import (
        refresh_extensions_after_boot,
        restart_extensions_with_changed_routes,
    )

    try:
        restart_extensions_with_changed_routes(
            manager, paths, context.get("routes_before"), compose_base
        )
        # And one that started before Liferay published its routes at all:
        # readiness can come before the OAuth2 applications exist.
        target = getattr(target_context, "target", None)
        target_name = getattr(target, "name", None)
        refresh_extensions_after_boot(
            manager,
            paths,
            compose_base,
            DockerService.get_docker_cmd_prefix(target_name),
            context.get("project_meta") or {},
            target_name=target_name,
        )
    except Exception as e:
        UI.warning(f"Could not check client extensions' routes for changes: {e}")


class ExecutionStage(PipelineStage):
    """Boots dependencies, checks readiness, and starts Liferay."""

    def execute(self, context: PipelineContext) -> None:  # noqa: C901, PLR0912, PLR0915
        context = typing.cast(RunPipelineContext, context)
        manager = context.manager
        paths = context.get("paths")
        project_meta = context.get("project_meta")
        project_id = context.get("project_id")

        # LDM-#1307: every Docker-facing identifier built here must go through
        # sanitize_id. The compose file defines services and containers under
        # the sanitized name, so a raw project id -- which may contain any
        # Unicode the user typed -- never resolves against it.
        # LDM-#1836: `safe_project_id` lived here solely to build
        # `f"{safe_project_id}-db"`, which disagreed with the name compose
        # actually emits. `compose_db_service_name()` owns that derivation now,
        # so both the variable and its local import are dead.

        is_samples = context.get("is_samples")
        external_snapshot = context.get("external_snapshot")
        # LDM-#1374: the args fallback is required. Three sibling stages
        # (:233, :612, :977) resolve this as context-then-args; this one read
        # only the context, and the CLI never puts `no_up` there -- `cli.py`
        # dispatches `("run", None)` as `cmd_run(project)` with no kwarg, so
        # `context.set("no_up", None)` at :52 leaves it None.
        #
        # `if not None` is true, so the guarded block below always ran:
        # `ldm run --no-up` started the stack and waited for readiness. The
        # sibling flag `--no-seed` worked throughout because it is read from
        # `args` directly, which is what made this look like a parser problem.
        no_up = context.get("no_up")
        if no_up is None:
            no_up = getattr(manager.args, "no_up", False)

        # Reads the TargetContext ProjectInitializationStage already
        # resolved (and possibly pinned) for this command. Falling back to
        # a raw (possibly-None) target_name here -- as this used to -- was
        # a real, live bug: DockerService.get_compose_cmd_prefix(None) used
        # to short-circuit to a plain local `docker compose` prefix without
        # ever consulting a persisted default target (see #1149), and the
        # `if target_name:` guard below skipped the remote sync entirely
        # for the same reason -- a project relying solely on a persisted
        # `ldm target use` default (no explicit --node, no project-meta
        # pin) would build a compose file with correctly remote-mapped
        # bind mounts, then never actually rsync the project files there
        # and start the containers against the *local* Docker daemon
        # instead. The isolated-test fallback below (no target_context on
        # context) mirrors the old ad-hoc lookup for stage-level unit tests
        # that invoke this stage directly without running the full
        # pipeline first.
        target_context = context.get("target_context")
        if target_context is not None:
            if target_context.is_remote:
                # LDM-#2145: before the sync, which is the first thing to
                # consume the node's disk. Not under --dry-run: the probe
                # starts a container, and a dry run previews (LDM-#1704).
                if not getattr(manager, "dry_run", False):
                    _warn_if_remote_disk_low(target_context)

                from ldm_core.config import sync_project_to_target

                sync_project_to_target(
                    paths["root"], target_name=target_context.target.name
                )
            compose_base = target_context.compose_prefix
        else:
            target_name = getattr(manager, "target", None) or (
                project_meta.get("target") if isinstance(project_meta, dict) else None
            )
            if target_name:
                from ldm_core.config import sync_project_to_target

                sync_project_to_target(paths["root"], target_name=target_name)

            from ldm_core.docker_service import DockerService

            compose_base = DockerService.get_compose_cmd_prefix(target_name)
        db_type = (
            project_meta.get("db_type", "postgresql")
            if isinstance(project_meta, dict)
            else "postgresql"
        )
        use_shared_db = context.get("use_shared_db")
        # LDM-#1511: set by ConfigResolutionStage; resolved here as a fallback
        # so this stage still behaves when invoked outside the full pipeline.
        db_mode = context.get("db_mode")
        if not db_mode:
            from ldm_core.utils import resolve_database_mode

            db_mode = resolve_database_mode(
                project_meta if isinstance(project_meta, dict) else {},
                manager.defaults,
                getattr(manager.args, "database_mode", None),
            )

        # LDM-#2493: a stateless samples pack is assets only, already copied
        # into the project by sync_samples; there is no snapshot to restore.
        # A pack that does not declare itself stateless restores as before.
        restore_samples = bool(is_samples) and (
            manager.config.samples_are_stateless() is not True
        )
        if restore_samples or external_snapshot:
            db_svc = compose_db_service_name(paths, project_meta)
            db_args = ["up", "-d", db_svc] if not use_shared_db else ["up", "-d"]
            # Bounded for the same reason as the main bring-up below
            # (LDM-#2072): this is a `compose up` that can pull, so it can
            # hang on a dead transport exactly as that one could.
            manager.run_command(
                [*compose_base, *db_args],
                cwd=str(paths["root"]),
                timeout=_stack_bringup_timeout(),
            )
            time.sleep(5)
            manager.snapshot.cmd_restore(
                project_id,
                auto_index=1 if restore_samples else None,
                backup_dir=external_snapshot if not restore_samples else None,
            )

        if getattr(manager.args, "command", "") != "quickstart":
            UI.phase(2, 3, "Starting Container Stack")

        if not no_up:
            _warn_if_imported_without_licence(manager, paths, project_meta)
            _hold_back_for_first_boot(paths, project_meta)
            _refuse_foreign_volumes(
                manager,
                paths,
                project_meta,
                _patch_docker_prefix(manager, target_context),
            )

        # LDM-#1264: portal patches must be copied in *after* the container
        # exists but *before* it boots -- OSGi resolves bundles at startup, so
        # patching a running container needs a second restart and briefly runs
        # the unpatched JAR. `up -d` gives no such seam, so when patches are
        # present the single `up` becomes create -> cp -> start.
        from ldm_core.runtime import portal_patches as _portal_patches

        # Gated on `no_up`: with nothing being started there is nothing to
        # patch, and the version policy must not abort a run that was only ever
        # going to write configuration.
        portal_patch_plan = (
            []
            if no_up
            else _portal_patches.plan_patches(
                manager,
                paths["root"],
                project_meta.get("tag") if isinstance(project_meta, dict) else None,
                force=getattr(manager.args, "force_portal_patches", False),
            )
        )

        if portal_patch_plan:
            cmd = [*compose_base, "create", "--remove-orphans"]
        else:
            cmd = [*compose_base, "up", "-d", "--remove-orphans"]
        rebuild = context.get("rebuild") or getattr(manager.args, "rebuild", False)
        if rebuild:
            cmd.append("--build")

        force_recreate = context.get("force_recreate") or getattr(
            manager.args, "force_recreate", False
        )
        if force_recreate:
            cmd.append("--force-recreate")

        # LDM-#2526: the lfr-tunnel-docker sidecar is left out of the bring-up.
        # Started here it would make the instance public before the
        # default-credentials check, which can only run once the portal
        # answers; `share.cmd_start` (readiness, or the --no-wait branch below)
        # runs the check and only then starts the sidecar.
        from ldm_core.handlers.share_credentials import (
            services_holding_back_sidecar,
        )

        held_back_services = services_holding_back_sidecar(
            paths.get("compose") or paths["root"] / "docker-compose.yml"
        )
        cmd.extend(held_back_services)

        # LDM-#2749: outside the summary block, because the readiness wait
        # below needs it too -- under `-q` the block is skipped and the wait
        # raised UnboundLocalError.
        host_name = project_meta.get("host_name")
        show_summary = context.get("show_summary") and not getattr(
            manager.args, "quiet", False
        )
        if show_summary:
            tag_val = project_meta.get("tag")
            db_val = project_meta.get("db_type", "postgresql")
            port_val = project_meta.get("port", 8080)
            ssl_enabled = str(project_meta.get("ssl", "false")).lower() == "true"
            ssl_port = project_meta.get("ssl_port", 443)

            display_port = f":{port_val}"
            if ssl_enabled and port_val == 8080:
                display_port = ""

            UI.detail(
                f"{UI.WHITE}⚡{UI.COLOR_OFF} Starting {UI.BYELLOW}{project_id}{UI.COLOR_OFF} stack ({tag_val}, {db_val}, {host_name}{display_port})..."
            )
            UI.detail(f"=== Stack Configuration: {project_id} ===")
            UI.detail(f"  + Liferay: {UI.CYAN}{tag_val}{UI.COLOR_OFF}")
            UI.detail(f"  + DB Type: {UI.CYAN}{db_val}{UI.COLOR_OFF}")
            search_mode = (
                "Shared (ES8)"
                if str(project_meta.get("use_shared_search", "true")).lower() == "true"
                else "Sidecar (Internal)"
            )
            UI.detail(f"  + Search:  {UI.CYAN}{search_mode}{UI.COLOR_OFF}")
            UI.detail(f"  + Host:    {UI.BOLD}{host_name}{UI.COLOR_OFF}")
            if ssl_enabled:
                UI.detail(
                    f"  + SSL:     {UI.GREEN}Active (Port {ssl_port}){UI.COLOR_OFF}"
                )
                UI.detail(
                    f"  + Port:    {UI.YELLOW}Disabled (SSL Proxy Active){UI.COLOR_OFF}"
                )
            else:
                UI.detail(f"  + Port:    {UI.CYAN}8080 -> {port_val}{UI.COLOR_OFF}")

        if not no_up:
            tag_val = project_meta.get("tag")
            project_meta["last_run_liferay_version"] = tag_val
            db_type_val = project_meta.get("db_type", "postgresql")
            if db_type_val in ["postgresql", "postgres"]:
                from ldm_core.utils import resolve_dependency_version

                # LDM-#2007: record only what the matrix actually resolved.
                # The placeholder used to be written into the meta, so an
                # offline run overwrote a real "16.2" with "16" and the value
                # every later downgrade check reads was corrupted by a run
                # that simply could not reach the matrix.
                current_pg = resolve_dependency_version(tag_val, "postgresql")
                if current_pg:
                    project_meta["last_run_postgres_version"] = current_pg
            if db_type_val in ["mysql", "mariadb"]:
                from ldm_core.utils import resolve_dependency_version

                current_mysql = resolve_dependency_version(tag_val, "mysql")
                if current_mysql:
                    project_meta["last_run_mysql_version"] = current_mysql
            current_es = (
                "7"
                if tag_val and any(v in tag_val for v in ["7.3", "7.2", "7.1", "7.0"])
                else "8"
            )
            project_meta["last_run_elasticsearch_major"] = current_es

            manager.write_meta(paths["root"], project_meta)

            if manager.verbose:
                duration_str = UI.format_duration(
                    time.time() - context.get("total_start")
                )
                UI.debug(f"Time to orchestration start: {duration_str}")

            deps = []
            # LDM-#1511: the per-project database service exists in exactly one
            # mode, so wait on it in exactly that mode. Asking the engine
            # instead meant an `external` project queued `<project>-db` as a
            # dependency -- a service `_build_db_service` had deliberately not
            # emitted -- and `docker compose up -d <project>-db` failed on a
            # service the compose file does not define.
            if project_has_own_db_service(db_mode):
                # LDM-#1836: derive this the way composer names the service,
                # not from the project id. The two agreed only while a bulk
                # update forced `container_name` to equal the project id;
                # honouring `-c/--container` removed that and this queued
                # `<project>-db` against a compose file defining
                # `<container_name>-db`. Same failure the LDM-#1511 comment
                # above describes, reached by a different route.
                deps.append(compose_db_service_name(paths, project_meta))

            if deps:
                UI.detail(
                    f"Starting dependencies: {UI.CYAN}{', '.join(deps)}{UI.COLOR_OFF}..."
                )
                manager.run_command(
                    [*compose_base, "up", "-d", *deps],
                    cwd=str(paths["root"]),
                    check=True,
                    timeout=_stack_bringup_timeout(),
                )
                for dep in deps:
                    UI.detail(
                        f"Waiting for {UI.CYAN}{dep}{UI.COLOR_OFF} to be ready..."
                    )
                    start_wait = time.time()
                    while time.time() - start_wait < 60:
                        container_target = (
                            dep
                            if dep.startswith(project_id)
                            else f"{project_id}-{dep}-1"
                        )
                        status = manager.get_container_status(container_target)
                        if status in {"healthy", "running"}:
                            time.sleep(2)
                            break
                        if status == "exited":
                            UI.error(f"Dependency '{dep}' exited unexpectedly.")
                            context.stopped = True
                            return None
                        time.sleep(2)
            elif db_mode == "shared":
                from ldm_core.utils import shared_database_container

                global_db_container = shared_database_container(db_type)
                UI.detail(
                    f"Waiting for shared database ({UI.CYAN}{global_db_container}{UI.COLOR_OFF}) to be ready..."
                )
                start_wait = time.time()
                while time.time() - start_wait < 60:
                    status = manager.get_container_status(global_db_container)
                    if status in {"healthy", "running"}:
                        time.sleep(2)
                        break
                    if status == "exited":
                        UI.error(
                            f"Global database container '{global_db_container}' exited unexpectedly."
                        )
                        context.stopped = True
                        return None
                    time.sleep(2)

            # LDM-#1090/#1133: this used to always reclaim permissions on
            # the LOCAL path via a plain local `docker run`, gated only on
            # *this* machine's OS -- for a project on a remote target, the
            # files that matter are the already-synced remote copies (this
            # host's OS is irrelevant to them), and a plain local `docker
            # run` can't even see them. Redirect via the same
            # docker_prefix/map_path the rest of this stage already uses
            # for a remote target; otherwise keep the existing local-only
            # gating unchanged.
            #
            # LDM-#1507: `777` required in both branches below, for the same
            # reason and on the same four trees. These are bind-mounted into
            # the Liferay container, whose Tomcat/Equinox runs as uid 1000; the
            # helper chowns them to the host uid, which is 1001 on Linux CI and
            # never 1000. At `750` the container cannot write `logs/`, cannot
            # pick up a hot deploy from `deploy/`, and cannot manage its own
            # `osgi/state` -- which is precisely the native-Linux breakage
            # LDM-#645 (`6861e26e`) was raised to undo. The remote branch is a
            # deliberate mirror of the local one (LDM-#1090/#1133, `0695db27`)
            # and if anything needs it more: remote targets are Linux by this
            # project's conventions, so no Docker Desktop uid translation
            # papers over a narrower mode there.
            target_context = context.get("target_context")
            if target_context is not None and target_context.is_remote:
                from ldm_core.utils import reclaim_volume_permissions

                # LDM-#2144: `routes` joined this list. Liferay publishes
                # into `routes/default/<project>` as uid 1000 under its own
                # umask, and `_scaffold_routes_tree` uses
                # `safe_mkdir(..., exist_ok=True)`, which sets no mode on a
                # directory that already exists. A `routes/default` created
                # before the UMASK=0022 fix (LDM-#1944) therefore kept mode
                # 750 indefinitely: nothing re-moded it, and Liferay's own
                # `_deleteRoutes` removes only the per-project child beneath
                # it. Measured on a node where the three client-extension
                # children were correctly 755 and their parent was still 750
                # from before the upgrade.
                #
                # A 750 directory owned by uid 1000 cannot be traversed by the
                # SSH user doing the remote sync, so rsync failed on it every
                # run -- and rsync abandons `--delete` for the WHOLE transfer
                # after an I/O error, so the node accumulated stale files
                # indefinitely (LDM-#2139 is why that is now audible).
                #
                # This is the only mechanism positioned to repair it. rsync's
                # own `-p`/`-g` cannot: it attempts the chgrp and is refused,
                # because the SSH user does not own the directory. Nor can any
                # in-process step, for the same reason. Only a root helper
                # container can, which is what this is.
                for p_key in ["deploy", "logs", "osgi", "files", "routes"]:
                    if p_key in paths:
                        reclaim_volume_permissions(
                            target_context.map_path(paths[p_key]),
                            chmod_val="777",
                            docker_prefix=target_context.docker_prefix,
                        )
            elif platform.system().lower() == "linux" or getattr(
                manager.args, "fix_permissions", False
            ):
                from ldm_core.utils import reclaim_volume_permissions

                # LDM-#2144: `routes` as above. The local branch is guarded by
                # the existence check inside reclaim_volume_permissions.
                for p_key in ["deploy", "logs", "osgi", "files", "routes"]:
                    if p_key in paths:
                        reclaim_volume_permissions(paths[p_key], chmod_val="777")

            follow = context.get("follow") or getattr(manager.args, "follow", False)
            manager.run_command(
                cmd,
                cwd=str(paths["root"]),
                capture_output=not follow,
                timeout=_stack_bringup_timeout(),
            )

            if portal_patch_plan:
                # `cmd` was a `create`, so the containers exist but are not
                # running. Patch, then start.
                _portal_patches.copy_patches_into(
                    manager,
                    portal_patch_plan,
                    project_meta.get("container_name") or project_id,
                    _patch_docker_prefix(manager, target_context),
                    force=getattr(manager.args, "force_portal_patches", False),
                )
                # LDM-#2072: on this path the bring-up is `create` + `start`,
                # so bounding only the `create` above left the half that
                # actually starts the containers unbounded. Same bound, because
                # it is the same operation in two steps -- a `start` that takes
                # thirty minutes is as broken as a `create` that does.
                manager.run_command(
                    [*compose_base, "start", *held_back_services],
                    cwd=str(paths["root"]),
                    capture_output=not follow,
                    timeout=_stack_bringup_timeout(),
                )

            # LDM-#1752: the container is up, so the MAC it ACTUALLY has can
            # be read. Emitting `mac_address` into the compose file is a
            # request, not a guarantee -- a toolchain that ignores the form LDM
            # wrote drops it silently, and so does a container created before
            # the configured value changed, which cannot be corrected in place
            # (`docker network connect --mac-address` does not exist on 25.0.14).
            #
            # Every one of those presents identically: healthy container,
            # `License registered` in the log, and a portal serving the
            # Activation page instead of Sign In. Checking here turns all of
            # them into one named error, before the operator spends fifteen
            # minutes waiting for a boot that will not let them sign in.
            _verify_pinned_mac(manager, context, project_meta)
            # LDM-#2445: same request-then-confirm for the container hostname,
            # which host-locked Marketplace activation keys are checked against.
            _verify_container_hostname(manager, context, project_meta)

            if follow:
                # LDM-#2779: the stack is up; following its logs is not part
                # of starting it, and only ends when the user interrupts.
                _record_successful_start(manager, paths, project_meta)
                context.set("logs_attached", True)
                # DELIBERATELY UNBOUNDED (LDM-#2072). `logs -f` follows until
                # the user interrupts it; that is its whole purpose. A bound
                # here would kill a developer's log tail after thirty minutes,
                # which is a new defect rather than the completion of the
                # guard it looks like. A test asserts this stays unbounded.
                manager.run_command(
                    [*compose_base, "logs", "-f"], cwd=str(paths["root"])
                )
                return None
            no_wait = context.get("no_wait") or getattr(manager.args, "no_wait", False)

            # LDM-#1704: nothing was started under a dry run, so nothing can
            # become ready -- `_wait_for_ready` polls a container that does not
            # exist for the full `--timeout` (900s by default) and then reports
            # a boot failure that never happened.
            #
            # Latent until now. The mount check aborted every dry run three
            # phases earlier (`FATAL: VOLUME MOUNTING IS BROKEN`), so execution
            # had never reached this line -- the same shape as LDM-#1262, where
            # fixing one assertion revealed the next block had been broken all
            # along. Fixing only the mount check would have turned a wrong
            # message into a fifteen-minute hang, which is worse.
            #
            # Not folded into `no_wait`: that branch also starts share tunnels
            # and prints a "started in background" banner, neither of which is
            # true here.
            if getattr(manager, "dry_run", False):
                UI.warning(
                    f"  {UI.BYELLOW}- [Dry Run] Would wait for Liferay to become "
                    f"ready, then report the project URL{UI.COLOR_OFF}"
                )
                # Bare, not `return True`: `PipelineStage.execute` is declared
                # `-> None` and `Pipeline.run` discards stage return values.
                # The neighbouring `return ready` only type-checks because
                # `ready` is `Any`.
                return None

            if not no_wait:
                timeout_val = getattr(manager.args, "timeout", 900)
                if timeout_val is None:
                    timeout_val = 900

                if getattr(manager.args, "command", "") != "quickstart":
                    UI.phase(3, 3, "Awaiting Liferay Readiness")

                ready = manager.runtime._wait_for_ready(
                    project_meta,
                    host_name,
                    context.get("total_start"),
                    timeout=timeout_val,
                    browser=context.get("browser"),
                )
                # LDM-#1510: after the completion banner, not before it, and
                # only on a run that actually succeeded -- a tip about saving
                # memory is not what someone whose boot just timed out needs.
                if ready:
                    # LDM-#2779: only now -- a boot that never became ready
                    # is not "last started", it is the failure below.
                    _record_successful_start(manager, paths, project_meta)
                    _restart_extensions_whose_routes_changed(
                        manager, context, paths, compose_base
                    )
                    # LDM-#2163: paired with the tip below, because the two
                    # are complementary -- the tip speaks only when the mode
                    # is isolated, this speaks when a project is created.
                    announce_creation(manager, context, db_mode, started=True)
                    return ready

                # LDM-#1790. A boot that never became healthy must not exit 0.
                #
                # `_wait_for_ready` has already said what went wrong -- a
                # timeout, or the OOM kill of LDM-#1773 -- so this adds the
                # exit code and what to do next, rather than a second error
                # saying the same thing.
                #
                # It used to `return ready`, which reached nothing:
                # `PipelineStage.execute` is declared `-> None` and the runner
                # discards the value, so the False was dropped on the floor.
                # A caller under `set -e` therefore carried on against an
                # instance that was never up -- observed in LDM-#1782, where
                # the first visible symptom was a seeding failure twenty-five
                # minutes later, in a different subsystem.
                #
                # Exit 3, not 1: the configuration was accepted and the
                # environment did not deliver, which is the same reading
                # `_verify_pinned_mac` takes.
                #
                # Rollback runs on the way out and is a no-op here:
                # `ProjectInitializationStage` only deletes a project it
                # created *and* whose init did not succeed, and `init_success`
                # is set by `EnvironmentSetupStage`, two stages earlier. The
                # stack is deliberately left running -- it is the evidence.
                UI.die(
                    f"Project '{project_id}' did not become ready.",
                    details=(
                        "The containers are still running so they can be "
                        "inspected; nothing has been torn down."
                    ),
                    tip=(
                        f"    ldm logs {project_id} --tail 200\n"
                        f"    ldm status {project_id}"
                    ),
                    exit_code=3,
                )

        no_wait = getattr(manager.args, "no_wait", False)
        if no_wait:
            # LDM-#2779: --no-wait asked only for the stack to be brought up,
            # and it was. Gated as the bring-up is: nothing starts under
            # `no_up` or a dry run.
            if not no_up and not getattr(manager, "dry_run", False):
                _record_successful_start(manager, paths, project_meta)
            if str(project_meta.get("share", "false")).lower() == "true":
                share_subdomain = project_meta.get(
                    "share_subdomain"
                ) or project_meta.get("project_name")
                share_port = project_meta.get("port", 8080)
                share_provider = project_meta.get("share_provider") or "lfr-tunnel"
                manager.share.cmd_start(
                    project_id=project_meta.get("project_name"),
                    subdomain=share_subdomain,
                    ports=str(share_port),
                    provider=share_provider,
                    image=project_meta.get("share_image"),
                    inspector=str(project_meta.get("share_inspector", "false")).lower()
                    == "true",
                )
            UI.success(f"Project '{project_id}' started in background.")
            # LDM-#1508: the line above just printed project_id; a tip that
            # omits it makes the user supply it again.
            UI.hint(
                f"Run 'ldm link <path-to-cx>' to attach client extensions, "
                f"or 'ldm logs -f {project_id}' to tail logs."
            )
            # LDM-#1510: the other place a run finishes. Without this, whether
            # a first-time user is told shared mode exists would depend on
            # whether they happened to pass --no-wait.
            # LDM-#2163: the other place a run finishes, for the same reason
            # the tip is duplicated here -- whether a user is told which
            # infrastructure their new project landed on must not depend on
            # whether they happened to pass --no-wait.
            announce_creation(manager, context, db_mode, started=not no_up)

        return None


def _record_successful_start(manager, paths, project_meta) -> None:
    """LDM-#2779: who last started the project, and when."""
    from ldm_core.provenance import record_last_started

    record_last_started(manager, paths["root"], project_meta)


def create_run_pipeline() -> Pipeline:
    pipeline = Pipeline(name="RunPipeline")
    pipeline.add_stage(ProjectInitializationStage())
    pipeline.add_stage(SharedValidationStage())
    pipeline.add_stage(RuntimeValidationStage())
    pipeline.add_stage(ConfigResolutionStage())
    pipeline.add_stage(EnvironmentSetupStage())
    pipeline.add_stage(ComposerStage())
    pipeline.add_stage(ExecutionStage())
    return pipeline
