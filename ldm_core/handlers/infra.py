import json
import os
import shutil
import time

from ldm_core.ui import UI
from ldm_core.utils import (
    get_actual_home,
    get_docker_socket_path,
)

# LDM-#1413: these run on paths a user waits on -- `ldm run` and `ldm restore`
# both provision global services through here -- and every one can contact a
# daemon that may never answer. Unbounded, a stalled socket is indistinguishable
# from LDM being slow; that ambiguity cost 84 minutes three times over in
# LDM-#1410 before anyone realised the restore was not merely taking a while.
#
# Sized to the operation rather than uniformly: creating a service may pull a
# multi-gigabyte image, while a readiness probe that has not answered in 30
# seconds is not going to.
_INFRA_CREATE_TIMEOUT = 600  # `docker run` for a global service -- may pull
_INFRA_PROBE_TIMEOUT = 30  # readiness probes and inspection
_INFRA_LIFECYCLE_TIMEOUT = 120  # start/stop/rm/network operations

# LDM-#2109: the Elasticsearch readiness window, overridable so the E2E suite
# can reach the automatic search volume repair -- and its LDM-#2083 guard --
# deterministically instead of by breaking Elasticsearch and waiting five
# minutes. The default is unchanged: 60 probes, 5 seconds apart.
_SEARCH_READY_INTERVAL = 5
_SEARCH_READY_TIMEOUT_DEFAULT = 300
_SEARCH_READY_TIMEOUT_ENV = "LDM_SEARCH_READY_TIMEOUT"

# LDM-#2734: the node settings `liferay-search-global` is created with, beyond
# the cluster basics. Elasticsearch 8 computes the boolean clause limit itself:
# heap / 16 KB / size of the search thread pool, at least 1024. The pool is
# sized from the host's CPUs (3/2 of them, plus one), so on a 20-CPU host the
# 512 MB default heap gave 1057 clauses, and every search by a user who is not
# an administrator -- one permission filter per searchable type -- failed with
# `too_many_nested_clauses`. Four search threads give 8192 at 512 MB, and more
# with a larger heap.
_SEARCH_NODE_SETTINGS = ("thread_pool.search.size=4",)
# What LDM used to pass instead, neither of which Elasticsearch 8 applies:
# `processors` is not a setting it reads (verification logs show
# allocated_processors of 2 to 12 under `processors=1`), and
# `indices.query.bool.max_clause_count` is deprecated and ignored -- it logs a
# deprecation warning on every boot. A container still carrying either, or
# missing a setting above, predates the fix and is recreated.
_SEARCH_OBSOLETE_SETTINGS = ("processors", "indices.query.bool.max_clause_count")


def _is_dry_run() -> bool:
    """`--dry-run` is in effect (cli.py sets LDM_DRY_RUN). Read per call."""
    return os.environ.get("LDM_DRY_RUN", "").lower() == "true"


def _search_ready_attempts() -> int:
    """How many readiness probes Global Search gets (LDM-#2109).

    `LDM_SEARCH_READY_TIMEOUT` is in seconds, probed every
    `_SEARCH_READY_INTERVAL`, rounded up. `0` means no probe at all, so the
    failure path runs at once. Read per call, like LDM_BRINGUP_TIMEOUT. A
    malformed or negative value warns and keeps the default.
    """
    import math

    default = _SEARCH_READY_TIMEOUT_DEFAULT // _SEARCH_READY_INTERVAL
    raw = os.environ.get(_SEARCH_READY_TIMEOUT_ENV, "").strip()
    if not raw:
        return default
    try:
        seconds = float(raw)
    except ValueError:
        seconds = -1.0
    if seconds < 0 or not math.isfinite(seconds):
        UI.warning(
            f"Malformed {_SEARCH_READY_TIMEOUT_ENV} ('{raw}'); "
            f"using {_SEARCH_READY_TIMEOUT_DEFAULT}s."
        )
        return default
    return math.ceil(seconds / _SEARCH_READY_INTERVAL)


#: LDM-#2244: the Compose project the global infra stack runs as. Without an
#: explicit `-p`, Compose named it after the directory holding
#: `infra-compose.yml` -- `ldm_core/resources/` -- so every Docker UI listed
#: LDM's proxy as a project called `resources`. Every call that runs the file
#: MUST pass this name: a `down` that disagrees with the `up` orphans the stack
#: rather than stopping it. Both names are in RESERVED_COMPOSE_PROJECT_NAMES.
INFRA_COMPOSE_PROJECT = "ldm-infra"
#: The name stacks started before LDM-#2244 still carry until migrated.
LEGACY_INFRA_COMPOSE_PROJECT = "resources"
_PROXY_CONTAINER = "liferay-proxy-global"


def infra_container_labels(service):
    """`docker run` flags marking a global infra container as LDM's (LDM-#2244).

    Same vocabulary as `helper_container_flags` and the compose services:
    `com.liferay.ldm.managed=true`, plus `com.liferay.ldm.infra=<service>` so
    the global stack is identifiable as a set however each piece is started.
    `infra-compose.yml` declares the same two labels on Traefik. Deliberately
    NOT `com.liferay.ldm.project` (the orphan sweep in `ldm prune` selects on
    it) and NOT `com.liferay.ldm.helper` (swept as a stray when not running).
    """
    return [
        "--label",
        "com.liferay.ldm.managed=true",
        "--label",
        f"com.liferay.ldm.infra={service}",
    ]


#: The analysis plugins Liferay's search mappings need. `analysis-icu` is the
#: one a missing install kills a boot over: Liferay's dynamic templates use its
#: `icu_collation_keyword` type, so Elasticsearch refuses to load an index
#: that has them without it (LDM-#2284).
SEARCH_ANALYZERS = (
    "analysis-icu",
    "analysis-kuromoji",
    "analysis-smartcn",
    "analysis-stempel",
)


def _project_container_name(meta, path):
    """The container name an LDM project runs under.

    Shared by `scan_running_projects` and `names_removed_with` (LDM-#2371),
    so the names the guard excludes are the names the scan reports.
    """
    return (
        meta.get("liferay_container_name")
        or meta.get("container_name")
        or path.name.replace(".", "-")
    )


class InfraService:
    """Service for global infrastructure management (Traefik, Global Search)."""

    def __init__(self, manager=None):
        self.manager = manager
        self.target: str | None = None

    def cmd_infra_setup(self):
        """Sets up the global infrastructure (Traefik, Search)."""
        import sys

        if not self.manager.check_docker():
            UI.die("Docker is not running.")
        resolved_ip = (
            "0.0.0.0"  # nosec B104
            if sys.platform == "darwin"
            else self.manager.get_resolved_ip("localhost")
        )

        # LDM-#2102: machine scope. This reached the interactive picker
        # whenever the cwd was not inside a project, and the answer decided
        # whether the WHOLE MACHINE got a shared database and with which
        # engine -- from a list ordered by discovery. A project is used only
        # when the cwd already implies one; otherwise defaults and explicit
        # flags decide, which is the honest answer.
        project_path = self.manager.detect_project_path(
            None, fatal=False, interactive=False
        )
        meta = self.manager.read_meta(project_path) or {} if project_path else {}

        from ldm_core.utils import resolve_database_mode

        db_mode = resolve_database_mode(
            meta,
            self.manager.defaults,
            getattr(self.manager.args, "database_mode", None),
        )

        use_shared_db = db_mode == "shared"

        ssl_port = getattr(self.manager.args, "ssl_port", None)
        if ssl_port is None:
            ssl_port = int(os.getenv("LDM_SSL_PORT", "443"))

        force_recreate = getattr(self.manager.args, "force_recreate", False)

        self.setup_infrastructure(
            resolved_ip,
            ssl_port,
            use_ssl=True,
            use_shared_db=use_shared_db,
            force_recreate=force_recreate,
            db_type=meta.get("db_type") or getattr(self.manager.args, "db", None),
        )
        UI.success("Infrastructure setup complete.")

    def get_proxy_ports(self, target_name: str | None = None) -> dict | None:
        """Returns the mapped host ports of a RUNNING liferay-proxy-global.

        Returns ``None`` when no proxy can be inspected -- there is no
        proxy, the container is not running, or the daemon did not answer.

        LDM-#1568: this used to return a hardcoded ``{"http": 80, "https":
        443, "admin": 18080}`` in exactly those cases, which is the specific
        lie that broke `ldm quickstart`. The proxy is only provisioned when
        `ssl_enabled or --search or use_shared_db` (`pipelines/run.py`), so a
        plain non-SSL project has none -- and the fragment/Headless base URL,
        built from these ports, pointed at port 80 where nothing listened.
        The call failed and client-extension setup was silently skipped.

        Absence is not a default. Callers must handle ``None``.
        """
        ports = {"http": 80, "https": 443, "admin": 18080}
        found = False
        target = target_name or getattr(self.manager, "target", None)
        try:
            # Inspect the running proxy container
            from ldm_core.docker_service import DockerService

            inspect_raw = DockerService.inspect(
                "liferay-proxy-global", target_name=target
            )
            if inspect_raw:
                settings = (
                    inspect_raw.get("NetworkSettings", {}).get("Ports", {})
                    if isinstance(inspect_raw, dict)
                    else json.loads(inspect_raw)
                )
                # settings is a dict like: {"443/tcp": [{"HostIp": "0.0.0.0", "HostPort": "443"}], ...}
                if isinstance(settings, dict):
                    if settings.get("80/tcp"):
                        ports["http"] = int(settings["80/tcp"][0]["HostPort"])
                        found = True
                    if settings.get("443/tcp"):
                        ports["https"] = int(settings["443/tcp"][0]["HostPort"])
                        found = True
                    if settings.get("8080/tcp"):
                        ports["admin"] = int(settings["8080/tcp"][0]["HostPort"])
                        found = True
        except Exception:
            pass
        return ports if found else None

    def scan_running_projects(self):
        """Every LDM project currently running, as `(name, node)` pairs.

        Best-effort by nature -- there is a TOCTOU window between this scan
        and whatever the caller does next -- but an *unanswerable* probe is
        never reported as "nothing is running". A `docker ps` that times out
        or errors raises, so the caller can fail closed. That distinction is
        LDM-#1548 and it is the whole value of this function: silently
        concluding the machine is idle from a wedged daemon is the one answer
        it must not give.

        Extracted for LDM-#2083. It guarded the SSL proxy recreate -- which
        costs a few seconds of connectivity -- while the search volume wipe,
        which permanently destroys every project's index, had no guard at
        all. One implementation, so the two cannot drift again.
        """
        from ldm_core.docker_service import DockerService

        running_projects = []
        for r in self.manager.find_dxp_roots():
            path = r["path"]
            meta = self.manager.read_meta(path)
            name = _project_container_name(meta, path)
            target_node = meta.get("target", "local")
            docker_prefix = DockerService.get_docker_cmd_prefix(target_node)

            from ldm_core.utils import run_command

            containers_status = run_command(
                [
                    *docker_prefix,
                    "ps",
                    "-a",
                    "--filter",
                    f"name=^{name}$",
                    "--format",
                    "{{.State}}",
                ],
                check=False,
                timeout=_INFRA_PROBE_TIMEOUT,
            )
            # LDM-#1548: `check=False` returns None for a non-zero exit AND
            # for a timeout (utils.py), so a daemon that could not answer
            # produced exactly the same result as "no container by that
            # name". An empty string is a real answer (exit 0, no match) and
            # stays one.
            if containers_status is None:
                raise RuntimeError(
                    f"'docker ps' gave no answer for '{name}' on node '{target_node}'"
                )
            if "running" in containers_status:
                running_projects.append((name, target_node))
        return running_projects

    def _await_released_ports(self, ports, timeout=15.0, interval=0.25):
        """Wait for ports LDM has just released to actually come free.

        LDM-#2101. `docker rm -f` returns when the container is gone, not
        when the host has released its port bindings. `setup_infrastructure`
        then checked availability immediately and concluded its OWN
        just-removed proxy was a conflict, reallocating to the next free
        port -- permanently, because a later `infra setup` without
        --force-recreate adopts the running container's ports (LDM-#1568).

        Measured in a committed verification report: the proxy was created
        on 80/443/18080, `--force-recreate` ran seconds later, and both 80
        and 18080 reported "in use" and were bumped to 81 and 18081. The
        tell is that both moved by exactly one, to the adjacent port.

        Scoped to the ports LDM itself just gave up. A port genuinely held
        by other software never frees, so the wait expires and the existing
        conflict handling reallocates it exactly as before -- the guard is
        not weakened, only its timing corrected.
        """
        import time

        pending = [p for p in (ports or []) if p]
        if not pending:
            return
        deadline = time.monotonic() + timeout
        while pending and time.monotonic() < deadline:
            pending = [
                p
                for p in pending
                if not self.manager.check_port("0.0.0.0", p)  # nosec B104
            ]
            if pending:
                time.sleep(interval)
        if pending:
            # Not fatal: something else really does hold them, and the
            # reallocation below is the right answer in that case.
            UI.debug(
                f"Ports still held after {timeout}s following proxy removal: "
                f"{', '.join(str(p) for p in pending)}"
            )

    def _assert_search_cluster_is_usable(self, docker_prefix, search_name):
        """LDM-#2247: "ready" meant the port answered -- which a RED cluster does.

        The readiness loop above asks `GET /` and accepts any response
        containing `"cluster_name"`. A cluster with zero active shards answers
        that, so LDM reported "Infrastructure setup complete" over a cluster
        Liferay cannot use: `ElasticsearchSearchEngine.activate()` waits for
        yellow, times out, throws, and takes the OSGi service graph down with
        it -- retrying every 30 seconds, so the portal never finishes starting.
        Three v2.26.6-pre.10 verification runs failed this way and were
        investigated as disk (LDM-#2240) and then memory (LDM-#2245).

        Asked once with Elasticsearch's own server-side wait rather than
        polled here: `wait_for_status=yellow` blocks until the status is
        reached or the timeout expires, which is precisely the question.

        **Deliberately not folded into the `ready` flag above.** That flag
        gates the auto-repair, which deletes the SHARED search data of every
        project on the machine. A cluster that is red because shards cannot be
        ALLOCATED -- a disk watermark, say -- is not the condition that repair
        addresses, and wiping cannot fix it.
        """
        raw = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                search_name,
                "curl",
                "-s",
                "http://localhost:9200/_cluster/health"
                "?wait_for_status=yellow&timeout=30s",
            ],
            check=False,
            capture_output=True,
            timeout=_INFRA_PROBE_TIMEOUT,
        )

        health: dict = {}
        if raw:
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                health = parsed
        status = health.get("status")

        if not status:
            # Not a pass. "Could not determine" and "healthy" are different
            # answers, and collapsing them is how a check stops running
            # without anyone noticing.
            UI.warning(
                "Could not read the Global Search cluster status, so it was NOT "
                "verified. Continuing -- but a red cluster stops Liferay from "
                "starting at all (LDM-#2247)."
            )
            return

        if status in ("yellow", "green"):
            UI.detail(f"Global Search cluster status: {status}.")
            return

        # Remediation 4 on the issue: reuse the doctor's allocation-explain
        # rather than growing a second one. Imported here because the boot path
        # should not pull the diagnostics module in on every run.
        hints: list[str] = []

        def collect(message, *_rest):
            hints.append(str(message))

        try:
            from ldm_core.diagnostics.doctor import _check_elasticsearch_watermarks

            _check_elasticsearch_watermarks(self, collect, docker_prefix)
        except Exception:
            # The diagnosis is a bonus. It must never replace the refusal.
            pass

        unassigned = health.get("unassigned_primary_shards")
        if unassigned is None:
            unassigned = health.get("unassigned_shards", "an unknown number of")
        details = [
            f"Cluster status: {status}. {unassigned} unassigned primary "
            f"shard(s), {health.get('active_shards', 0)} active."
        ]
        details += hints

        UI.die(
            f"Global Search is running, but its cluster is {str(status).upper()} "
            "-- Liferay cannot start against it.",
            details="\n".join(details),
            tip=(
                "Liferay waits for a yellow cluster while starting and gives up, "
                "taking search and every portlet behind it down with it.\n"
                "      Run 'ldm system doctor' for the full allocation report. "
                "If a disk watermark is named above, free space and re-run."
            ),
            exit_code=3,
        )

    def _search_json(self, docker_prefix, search_name, path):
        """GET a path on the shared search node; parsed JSON, or None."""
        raw = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                search_name,
                "curl",
                "-s",
                f"http://localhost:9200{path}",
            ],
            check=False,
            capture_output=True,
            timeout=_INFRA_PROBE_TIMEOUT,
        )
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def auto_create_index_setting(self, docker_prefix):
        """The shared node's persistent `action.auto_create_index`, or None."""
        settings = self._search_json(
            docker_prefix,
            "liferay-search-global",
            "/_cluster/settings?flat_settings=true",
        )
        if not isinstance(settings, dict):
            return None
        return (settings.get("persistent") or {}).get("action.auto_create_index")

    def remove_auto_create_entries(self, prefixes, docker_prefix):
        """Drops Liferay's `action.auto_create_index` entries for `prefixes`
        from the shared node. LDM-#2318. True only when it removed some."""
        from ldm_core.utils import auto_create_index_without

        current = self.auto_create_index_setting(docker_prefix)
        if not current:
            return False
        updated = auto_create_index_without(current, set(prefixes))
        if updated == current:
            return False
        res = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                "liferay-search-global",
                "curl",
                "-s",
                "-X",
                "PUT",
                "localhost:9200/_cluster/settings",
                "-H",
                "Content-Type: application/json",
                "-d",
                json.dumps({"persistent": {"action.auto_create_index": updated}}),
            ],
            check=False,
            capture_output=True,
            timeout=_INFRA_PROBE_TIMEOUT,
        )
        return bool(res) and '"acknowledged":true' in res

    @staticmethod
    def _watermarks(settings):
        """(low, high, flood) disk watermarks as percentages.

        Transient over persistent over defaults, as Elasticsearch resolves
        them. A watermark set in bytes, or one that cannot be read, falls back
        to Elasticsearch's own default for that level.
        """
        defaults = {"low": 85.0, "high": 90.0, "flood_stage": 95.0}
        merged: dict = {}
        if isinstance(settings, dict):
            for layer in ("defaults", "persistent", "transient"):
                merged.update(settings.get(layer) or {})
        result = []
        for level, fallback in defaults.items():
            raw = str(
                merged.get(f"cluster.routing.allocation.disk.watermark.{level}", "")
            )
            value = fallback
            try:
                if raw.endswith("%"):
                    value = float(raw[:-1])
                elif raw and float(raw) <= 1:
                    value = float(raw) * 100
            except ValueError:
                pass
            result.append(value)
        return tuple(result)

    def ensure_search_has_room(self, index_prefix=None):
        """Refuse a boot that the shared search node's disk cannot take (LDM-#2247).

        Remediation 3 on the issue. `_assert_search_cluster_is_usable` asks
        whether the cluster is yellow, which it can be on a full disk: the
        indices already there are allocated. What a full disk refuses is the
        NEXT index. Above the high watermark Elasticsearch will not place a new
        index's primary, so a project creating its index never sees yellow,
        Liferay's search engine times out and takes the portal down with it, and
        the boot hangs for its whole healthcheck window. Above flood stage every
        index is made read-only, so no project can index.

        Observed on v2.26.7-pre.6 verification (#2290): an OrbStack Mac at 96%
        passed infra setup, and a new project then hung for 20 minutes.

        Runs on every boot against shared search, not only when the container
        is created, because the disk fills while it runs. Best effort: a value
        that cannot be read is reported as unverified, never as a pass.
        """
        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None)
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        search_name = "liferay-search-global"
        if not DockerService.is_running(search_name, target_name=target_name):
            return

        nodes = self._search_json(
            docker_prefix, search_name, "/_cat/allocation?format=json&bytes=b"
        )
        percents = []
        for node in nodes if isinstance(nodes, list) else []:
            try:
                if node.get("node") not in (None, "UNASSIGNED"):
                    percents.append(float(node.get("disk.percent")))
            except (TypeError, ValueError):
                continue
        if not percents:
            UI.detail(
                "Global Search disk usage could not be read, so it was NOT verified."
            )
            return
        used = max(percents)

        low, high, flood = self._watermarks(
            self._search_json(
                docker_prefix,
                search_name,
                "/_cluster/settings?include_defaults=true&flat_settings=true",
            )
        )

        index_exists = False
        if index_prefix:
            existing = self._search_json(
                docker_prefix, search_name, f"/_cat/indices/{index_prefix}*?format=json"
            )
            index_exists = isinstance(existing, list) and len(existing) > 0

        tip = (
            "Free space where Docker keeps its data, then re-run:\n"
            "      docker system df                 # what is using it\n"
            "      ldm system prune -y --images     # unused images and build cache\n"
            "      On OrbStack or Colima, the VM's disk limit (or the Mac's free "
            "space) is what Elasticsearch sees."
        )
        if used >= flood:
            UI.die(
                f"Global Search's disk is {used:.0f}% full, past Elasticsearch's "
                f"flood stage ({flood:.0f}%): every index is read-only, so no "
                "project can index.",
                tip=tip,
                exit_code=3,
            )
        if used >= high and not index_exists:
            UI.die(
                f"Global Search's disk is {used:.0f}% full, past Elasticsearch's "
                f"high watermark ({high:.0f}%): it will not create this project's "
                "search index, and Liferay would hang waiting for it.",
                tip=tip,
                exit_code=3,
            )
        if used >= low:
            UI.warning(
                f"Global Search's disk is {used:.0f}% full. At {high:.0f}% "
                "Elasticsearch stops accepting new indices, and new projects will "
                "not start (LDM-#2247)."
            )

    def ensure_global_search_started(self, target_name=None, fatal=True):
        """Bring a stopped shared search container back for `ldm start` (LDM-#2319).

        `ldm start` runs `docker compose start` on the existing compose file,
        which names `liferay-search-global` only in Liferay's environment, not
        as a dependency, so Compose never starts it. After a Docker VM restart
        every container is stopped, and Liferay then booted with no search: its
        startup reindex failed and lists came up empty.

        Deliberately NOT `setup_global_search`. When the container is missing,
        that provisions one, and its readiness failure path deletes the shared
        search data of every project on the machine. Here a missing container
        is refused instead: recreating shared infrastructure is `ldm run`'s job.

        Returns True when search is usable. With `fatal=False` (batch starts),
        a refusal is a warning and False, so the other projects still start.
        """
        from ldm_core.docker_service import DockerService

        search_name = "liferay-search-global"

        def refuse(message, tip):
            if fatal:
                UI.die(message, tip=tip, exit_code=3)
            UI.warning(f"{message} {tip}")
            return False

        if not DockerService.exists(search_name, target_name=target_name):
            return refuse(
                f"This project uses shared search, but the '{search_name}' "
                "container does not exist.",
                "Run 'ldm run' to provision it.",
            )
        if DockerService.is_running(search_name, target_name=target_name):
            return True

        UI.info("Starting Global Search (ES8)...")
        DockerService.start(search_name, target_name=target_name)
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        for _ in range(36):  # 3 minutes (36 * 5s)
            if self.manager.get_container_status(
                search_name, target_name=target_name
            ) in ("exited", "dead"):
                break
            res = self.manager.run_command(
                [*docker_prefix, "exec", search_name, "curl", "-s", "localhost:9200"],
                check=False,
                capture_output=True,
                timeout=_INFRA_PROBE_TIMEOUT,
            )
            if res and '"cluster_name"' in res:
                # Answering is not usable: a red cluster answers too (LDM-#2247).
                self._assert_search_cluster_is_usable(docker_prefix, search_name)
                return True
            time.sleep(5)

        return refuse(
            f"Global Search container '{search_name}' did not come up.",
            f"Inspect it with 'docker logs {search_name}'.",
        )

    def _preinstall_search_plugins(self, docker_prefix, plugins_dir):
        """Install any missing analysis plugin before Elasticsearch opens data.

        LDM-#2284. A one-shot container of the same image, with only the
        plugins directory mounted, so nothing reads the data until the
        plugins it needs are already there. Best-effort: a failed download is
        left to the post-start install below, which warns, and to the
        repair's refusal to wipe over a missing plugin. Returns the plugins
        still missing.
        """
        from ldm_core.constants import ELASTICSEARCH_VERSION

        missing = [p for p in SEARCH_ANALYZERS if not (plugins_dir / p).is_dir()]
        if not missing:
            return []
        UI.detail(f"Installing search analyzers: {', '.join(missing)}...")
        self.manager.run_command(
            [
                *docker_prefix,
                "run",
                "--rm",
                "-v",
                f"{plugins_dir}:/usr/share/elasticsearch/plugins",
                f"elasticsearch:{ELASTICSEARCH_VERSION}",
                "bin/elasticsearch-plugin",
                "install",
                "-b",
                *missing,
            ],
            check=False,
            # Downloads from the internet: the call most likely to stall on
            # something outside the daemon.
            timeout=_INFRA_CREATE_TIMEOUT,
        )
        return [p for p in missing if not (plugins_dir / p).is_dir()]

    @staticmethod
    def _failure_is_missing_plugin(log_path):
        """True when a captured boot failure names a missing plugin (LDM-#2284).

        Keyed on the message Elasticsearch 8.19 was observed to print when an
        index uses a type only a plugin provides (`icu_collation_keyword`).
        Anything else -- including an unreadable or absent log -- is not this,
        and the repair proceeds as before.
        """
        if not log_path:
            return False
        from pathlib import Path

        try:
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return "No mapper found for type" in text

    def _capture_search_failure_logs(self, docker_prefix, search_name, dest_dir):
        """Save the failing search container's logs before it is removed.

        LDM-#2083. The repair ends with `docker rm -f`, which takes the logs
        with it -- so the message "Attempting automatic search volume repair"
        was the only surviving trace of why the repair ran, and the original
        cause of an occurrence on 2026-10-07 is now unknowable. A failure
        that destroys its own evidence can only ever be re-observed.

        Best-effort and never fatal: this runs on a path that is already
        failing, and losing the logs must not also lose the repair. Returns
        the path written, or None.
        """
        try:
            from datetime import datetime

            # Through the manager, like the `rm -f` it must precede. A direct
            # ldm_core.utils.run_command would bypass the manager entirely --
            # and the test suite's own daemon guard (LDM-#1409) catches
            # exactly that, which is how this was found.
            logs = self.manager.run_command(
                [*docker_prefix, "logs", "--tail", "500", search_name],
                check=False,
                timeout=_INFRA_PROBE_TIMEOUT,
            )
            if not logs:
                UI.detail("  No logs could be read from the failing search container.")
                return None
            dest_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = dest_dir / f"search-failure-{stamp}.log"
            path.write_text(logs, encoding="utf-8", errors="replace")
            UI.info(f"  Saved the failing container's logs to {path}")
            return path
        except Exception as exc:  # pragma: no cover - defensive
            UI.detail(f"  Could not capture the search container's logs: {exc}")
            return None

    def setup_infrastructure(  # noqa: C901, PLR0912, PLR0913, PLR0915
        self,
        resolved_ip,
        ssl_port,
        use_ssl=True,
        quiet=False,
        use_shared_search=True,
        use_shared_db=False,
        force_recreate=False,
        db_type=None,
        use_proxy=False,
    ):
        """Initializes global Traefik proxy and search services.

        LDM-#1361: `db_type` selects which engine's global database
        container to provision. `None` means PostgreSQL, preserving the
        pre-#1361 behaviour for callers that do not know the engine.

        LDM-#2514: `use_proxy` starts the same proxy for a project that needs
        it without SSL -- a `*.localhost` project served through the `web`
        entrypoint. No certificate is involved, so mkcert is not needed.
        """
        self._ensure_network(self.target)
        # Orchestrated Global Search (ES8)
        if getattr(self.manager.args, "search", False) and use_shared_search:
            self.setup_global_search()

        if use_shared_db:
            self.setup_global_database(db_type=db_type)

        if not use_ssl and not use_proxy:
            return 443

        if not use_ssl:
            # The cert directory is bind-mounted into the proxy whether or not
            # any certificate exists. `setup_ssl` creates it on the SSL path;
            # without it Docker would create the source itself, root-owned.
            try:
                (get_actual_home() / "liferay-docker-certs").mkdir(
                    parents=True, exist_ok=True
                )
            except OSError as e:
                UI.debug(f"Could not create the certificate directory: {e}")

        # Docker bridge proxy check (Traefik needs to talk to Docker socket securely)
        # LDM-#1548: resolved against the same target as the compose stack below,
        # not the local daemon.
        self._ensure_docker_proxy(getattr(self.manager, "target", None))

        if not quiet:
            UI.detail("Checking infrastructure stack (Traefik SSL Proxy)...")
        infra_compose = self.manager.get_resource_path("infra-compose.yml")
        if not infra_compose:
            UI.die(
                "Infrastructure compose file 'infra-compose.yml' not found in resources."
            )

        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None)
        is_proxy_running = DockerService.is_running(
            "liferay-proxy-global", target_name=target_name
        )

        http_port = int(os.getenv("LDM_HTTP_PORT", "80"))
        ssl_port = int(ssl_port)
        admin_port = int(os.getenv("LDM_ADMIN_PORT", "18080"))

        # Safety Check: Warn or abort if recreate/reconfigure would disrupt active running projects
        if is_proxy_running and force_recreate:
            # NOTE: Best-effort check. There is a small TOCTOU window between this scan and stopping the proxy.
            running_projects = []
            try:
                running_projects = self.scan_running_projects()
            except Exception as e:
                import sys

                print(
                    f"\n{UI.BRED}[!] ERROR: Could not verify active running projects: {e}{UI.COLOR_OFF}",
                    file=sys.stderr,
                )
                if not getattr(self.manager.args, "force", False):
                    UI.die(
                        "Aborted due to verification failure. Use --force to proceed anyway."
                    )

            if running_projects:
                print(
                    f"\n{UI.BRED}[!] WARNING: Active LDM projects are currently running on this machine:{UI.COLOR_OFF}"
                )
                for p_name, node in running_projects:
                    print(f"  - {UI.CYAN}{p_name}{UI.COLOR_OFF} (on node: {node})")
                print(
                    f"\n{UI.YELLOW}Recreating or reconfiguring the global SSL proxy will disrupt connectivity for these projects.{UI.COLOR_OFF}"
                )
                if not getattr(self.manager.args, "force", False):
                    UI.die("Aborted. Use --force to proceed anyway.")

            # Stop and remove existing Traefik to release port bindings cleanly before checks
            UI.detail("Stopping existing Traefik SSL proxy to release port bindings...")
            # LDM-#2101: remember what it was holding, so the wait below can
            # be scoped to exactly those ports rather than sleeping blindly.
            released = self.get_proxy_ports()
            DockerService.stop("liferay-proxy-global", target_name=target_name)
            DockerService.rm(
                "liferay-proxy-global", force=True, target_name=target_name
            )
            is_proxy_running = False
            # The message above says "to release port bindings". It was not
            # true yet when the checks below ran.
            self._await_released_ports(list(released.values()) if released else [])

        if is_proxy_running and not force_recreate:
            # Use the currently running ports to keep compose state identical.
            # LDM-#1568: get_proxy_ports() now reports absence with None -- if
            # the container cannot be inspected there are no "currently running
            # ports" to preserve, so keep the ports the caller asked for rather
            # than inventing 80/443.
            ports = self.get_proxy_ports()
            if ports:
                http_port = ports["http"]
                ssl_port = ports["https"]
                admin_port = ports["admin"]
        else:
            allocated_ports = []

            # Check HTTP port
            if not self.manager.check_port("0.0.0.0", http_port):  # nosec B104
                orig_http = http_port
                http_port = self.manager.find_available_port("0.0.0.0", http_port)  # nosec B104
                UI.warning(
                    f"Port conflict detected! Global HTTP proxy port {orig_http} is in use on the host. Using {http_port} instead."
                )
            allocated_ports.append(http_port)

            # Check HTTPS port
            if ssl_port in allocated_ports or not self.manager.check_port(
                "0.0.0.0",
                ssl_port,  # nosec B104
            ):
                orig_ssl = ssl_port
                ssl_port = self.manager.find_available_port(
                    "0.0.0.0",
                    ssl_port,
                    exclude=allocated_ports,  # nosec B104
                )
                UI.warning(
                    f"Port conflict detected! Global HTTPS proxy port {orig_ssl} is in use on the host. Using {ssl_port} instead."
                )
            allocated_ports.append(ssl_port)

            # Check Admin port
            if admin_port in allocated_ports or not self.manager.check_port(
                "0.0.0.0",
                admin_port,  # nosec B104
            ):
                orig_admin = admin_port
                admin_port = self.manager.find_available_port(
                    "0.0.0.0",
                    admin_port,
                    exclude=allocated_ports,  # nosec B104
                )
                UI.warning(
                    f"Port conflict detected! Global Admin proxy port {orig_admin} is in use on the host. Using {admin_port} instead."
                )

        # Start infrastructure
        env = self._get_infra_env(resolved_ip, ssl_port, http_port, admin_port)

        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None)
        compose_prefix = DockerService.get_compose_cmd_prefix(target_name)

        # LDM-#2244: a proxy still in the pre-#2244 `resources` project would
        # make the `up` below fail on the fixed container name. It is
        # stateless, and its ports were read above, so replace it.
        self._migrate_legacy_infra_project(target_name)

        cmd = [
            *compose_prefix,
            "-p",
            INFRA_COMPOSE_PROJECT,
            "-f",
            str(infra_compose),
            "up",
            "-d",
            "--remove-orphans",
        ]
        if force_recreate:
            cmd.append("--force-recreate")

        self.manager.run_command(
            cmd,
            env=env,
            capture_output=True,
            # LDM-#1413: this `compose up` may pull the Traefik image, so it is
            # sized as a create rather than a probe. It was the one image-pulling
            # call in this module left unbounded (LDM-#1548).
            timeout=_INFRA_CREATE_TIMEOUT,
        )
        return ssl_port

    def _get_infra_env(
        self, resolved_ip="127.0.0.1", ssl_port=443, http_port=80, admin_port=18080
    ):
        """Generates the standard environment variables for the infrastructure stack."""
        actual_home = get_actual_home()
        cert_dir = (actual_home / "liferay-docker-certs").resolve()

        env = os.environ.copy()
        env["LDM_CERTS_DIR"] = str(cert_dir)
        env["LDM_SSL_PORT"] = str(ssl_port)
        env["LDM_HTTP_PORT"] = str(http_port)
        env["LDM_ADMIN_PORT"] = str(admin_port)
        env["LDM_RESOLVED_IP"] = resolved_ip
        return env

    def _proxy_compose_project(self, target_name=None):
        """The Compose project `liferay-proxy-global` belongs to, or None.

        Read from the container's own `com.docker.compose.project` label, by
        container name -- the same way every other infra path finds it.
        """
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        out = self.manager.run_command(
            [
                *docker_prefix,
                "ps",
                "-a",
                "--filter",
                f"name=^{_PROXY_CONTAINER}$",
                "--format",
                '{{.Label "com.docker.compose.project"}}',
            ],
            check=False,
            capture_output=True,
            timeout=_INFRA_PROBE_TIMEOUT,
        )
        project = str(out or "").strip().splitlines()
        return project[0].strip() if project and project[0].strip() else None

    def infra_compose_project(self, target_name=None):
        """The project name to address the running infra stack by (LDM-#2244).

        `INFRA_COMPOSE_PROJECT`, unless the proxy is still in the legacy
        `resources` project -- so a read-only command such as `ldm logs
        --infra` keeps working on a stack started by an older LDM before
        the next `infra setup` migrates it.
        """
        if self._proxy_compose_project(target_name) == LEGACY_INFRA_COMPOSE_PROJECT:
            return LEGACY_INFRA_COMPOSE_PROJECT
        return INFRA_COMPOSE_PROJECT

    def _migrate_legacy_infra_project(self, target_name=None):
        """Replace a proxy still in the pre-LDM-#2244 `resources` project.

        Compose will not adopt a container from another project: with the
        fixed `container_name`, `up -p ldm-infra` fails on the name conflict
        and `down -p ldm-infra` leaves the old one running. Traefik holds no
        state -- its certs are a bind mount and it declares no volumes -- so
        removing it loses nothing and the caller's `up` recreates it.

        Only the proxy is touched, and only when its own label says
        `resources`. `compose -p resources down` is never run: a user's own
        stack in a directory named `resources` would share that project.

        Returns True when a legacy proxy was removed.
        """
        if self._proxy_compose_project(target_name) != LEGACY_INFRA_COMPOSE_PROJECT:
            return False

        from ldm_core.docker_service import DockerService

        UI.info(
            f"Migrating the global proxy from Compose project "
            f"'{LEGACY_INFRA_COMPOSE_PROJECT}' to '{INFRA_COMPOSE_PROJECT}'..."
        )
        released = self.get_proxy_ports(target_name)
        DockerService.stop(_PROXY_CONTAINER, target_name=target_name)
        DockerService.rm(_PROXY_CONTAINER, force=True, target_name=target_name)
        # LDM-#2101: the `up` that follows must find its own ports free.
        self._await_released_ports(list(released.values()) if released else [])
        return True

    def _fix_cert_permissions(self, path):
        """Attempts to fix directory permissions using sudo if authorized by the user."""
        if getattr(self.manager, "non_interactive", False):
            # LDM-#2517: under -y, UI.confirm answers its "Y" default, and the
            # plain `sudo chown` below then waited on a password nobody could
            # type. Try `sudo -n` only; when it cannot elevate, hand over the
            # command and carry on with the self-signed fallback.
            import subprocess

            from ldm_core import privileged

            chown = ["chown", "-R", f"{os.getuid()}:{os.getgid()}", str(path)]
            try:
                res = subprocess.run(
                    ["sudo", "-n", *chown],
                    capture_output=True,
                    check=False,
                    timeout=60,
                )
                if res.returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            privileged.defer(
                f"{path} is not writable by you, so certificates cannot be generated",
                ["sudo", *chown],
            )
            return False

        if UI.confirm(f"Fix permissions for {path}? (Requires sudo)", "Y"):
            try:
                # Get current user and group (`os` is the module-level import;
                # a local import here would shadow it for the -y branch above)
                uid = os.getuid()
                gid = os.getgid()
                UI.detail(f"Requesting permission to reclaim ownership of {path}...")
                self.manager.run_command(
                    ["sudo", "chown", "-R", f"{uid}:{gid}", str(path)]
                )
                return True
            except Exception as e:
                UI.error(f"Failed to reclaim ownership: {e}")
        return False

    @staticmethod
    def _ssl_fallback_warning():
        """States the consequence of a failed certificate generation.

        LDM-#1548: `setup_ssl` returns False on five paths and both callers
        (`pipelines/run.py`, `runtime/orchestration.py`) discard the result, so
        four of those five said nothing about what would happen next -- the run
        continued and reported success while Traefik served its built-in
        untrusted certificate. Only the missing-mkcert path warned.

        Deliberately a warning and not a UI.die. Falling back to Traefik's
        default certificate is a browser trust prompt, not a broken stack: the
        project still boots and still serves, and the mkcert-missing path has
        always been an intentional degradation with install instructions. Making
        the other four abort `ldm run` would fail a working environment over a
        recoverable defect. What was missing was the user being told.
        """
        UI.warning(
            "SSL proxy will fall back to Traefik's default self-signed certificate."
        )
        UI.detail(
            "Browsers will show an untrusted-certificate warning. Fix the cause "
            f"above and re-run {UI.WHITE}ldm renew-ssl{UI.COLOR_OFF}."
        )

    @staticmethod
    def _mkcert_install_command():
        """The command that installs mkcert without sudo, or None (LDM-#2515).

        Only package managers that run as the user qualify: Homebrew on macOS,
        Scoop on Windows. Linux package managers need root, so on Linux the
        install is always a step for the user.
        """
        import platform

        system = platform.system().lower()
        if system == "darwin" and shutil.which("brew"):
            return ["brew", "install", "mkcert", "nss"]
        if system == "windows" and shutil.which("scoop"):
            return ["scoop", "install", "mkcert"]
        return None

    @staticmethod
    def _mkcert_manual_install_hint():
        import platform

        system = platform.system().lower()
        if system == "darwin":
            return "brew install mkcert nss"
        if system == "windows":
            return "scoop bucket add extras && scoop install mkcert"
        return "sudo apt install mkcert libnss3-tools"

    def _mkcert_ca_ready(self):
        """True when mkcert's local CA exists (`mkcert -install` has run)."""
        from pathlib import Path

        try:
            ca_root = self.manager.run_command(["mkcert", "-CAROOT"], check=False)
        except Exception:
            return False
        if not ca_root or not str(ca_root).strip():
            return False
        return (Path(str(ca_root).strip()) / "rootCA.pem").exists()

    def _privileged_step_required(self, commands, reason):
        """Describe a step LDM cannot take for the user, non-interactively.

        TODO(#2517): replace this body with the structured "privileged step"
        exit code and payload that #2517 defines, so an agent can hand the
        command to its user. Until then it prints the same information as
        plain text. This is the only call site for LDM-#2515's local-HTTPS
        setup -- swap it here.
        """
        UI.warning(f"Local HTTPS needs a one-time setup step: {reason}")
        UI.detail("Run this yourself, then re-run the LDM command:")
        for command in commands:
            UI.detail(f"    {UI.WHITE}{command}{UI.COLOR_OFF}")

    def ensure_local_ca(self):
        """Make sure mkcert and its local CA are ready, setting them up lazily.

        LDM-#2515: called the first time a project needs SSL -- `--ssl`, or a
        custom domain's auto-SSL. Interactively, LDM offers to do each missing
        step; non-interactively it names the steps and returns False, and the
        caller falls back to Traefik's default certificate as before.

        Returns True when certificates can be issued.
        """
        interactive = not getattr(self.manager, "non_interactive", False)

        if not shutil.which("mkcert"):
            install_cmd = self._mkcert_install_command()
            UI.warning("Local HTTPS needs 'mkcert', which is not installed.")
            if (
                interactive
                and install_cmd
                and UI.confirm(f"Install it now with '{' '.join(install_cmd)}'?", "Y")
            ):
                self.manager.run_command(install_cmd, check=False, capture_output=False)

        if not shutil.which("mkcert"):
            steps = [self._mkcert_manual_install_hint(), "mkcert -install"]
            reason = "install mkcert and create its local CA."
        else:
            if self._mkcert_ca_ready():
                return True
            UI.warning(
                "mkcert's local CA has not been created yet ('mkcert -install')."
            )
            if interactive and UI.confirm(
                "Run 'mkcert -install' now? It adds a local CA to your trust "
                "store and may ask for your password.",
                "Y",
            ):
                self.manager.run_command(
                    ["mkcert", "-install"], check=False, capture_output=False
                )
                if self._mkcert_ca_ready():
                    return True
                UI.error("'mkcert -install' did not create the local CA.")
            steps = ["mkcert -install"]
            reason = "create mkcert's local CA and add it to the trust store."

        if interactive:
            UI.detail("To enable local HTTPS, run:")
            for step in steps:
                UI.detail(f"    {UI.WHITE}{step}{UI.COLOR_OFF}")
            UI.detail(f"then {UI.WHITE}ldm renew-ssl{UI.COLOR_OFF}.")
        else:
            self._privileged_step_required(steps, reason)
        return False

    def setup_ssl(self, cert_dir, host_name):  # noqa: PLR0911, PLR0912
        """Ensures valid locally-trusted wildcard certificates exist for the host.

        Returns True when the host has a locally-trusted certificate and False
        when it does not. LDM-#1548: no caller reads that result, so every
        failure path must say for itself what the consequence is -- see
        `_ssl_fallback_warning`.
        """
        # LDM-#2515: mkcert is no longer a base prerequisite. This is the first
        # point at which a project actually needs it -- a certificate has to be
        # issued -- so it is set up here: offered interactively, described as
        # one step otherwise. A host whose certificate already exists needs
        # nothing from mkcert.
        if not (cert_dir / f"{host_name}.pem").exists() and not self.ensure_local_ca():
            UI.warning("SSL proxy will use default self-signed certs for now.")
            return False

        try:
            cert_dir.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            UI.error(f"Permission Denied: Cannot create directory {cert_dir}")
            if self._fix_cert_permissions(cert_dir.parent):
                # Retry
                try:
                    cert_dir.mkdir(parents=True, exist_ok=True)
                except Exception as e:
                    UI.error(f"Still cannot create {cert_dir}: {e}")
                    self._ssl_fallback_warning()
                    return False
            else:
                self._ssl_fallback_warning()
                return False

        cert_file = cert_dir / f"{host_name}.pem"
        key_file = cert_dir / f"{host_name}-key.pem"

        new_files_written = False

        if not cert_file.exists():
            UI.detail(
                f"Generating SSL certificates for {UI.CYAN}{host_name}{UI.COLOR_OFF}..."
            )
            try:
                # We use check=False to handle errors manually with better feedback
                res = self.manager.run_command(
                    [
                        "mkcert",
                        "-cert-file",
                        str(cert_file),
                        "-key-file",
                        str(key_file),
                        host_name,
                        f"*.{host_name}",
                    ],
                    cwd=str(cert_dir),
                    check=False,
                    capture_output=True,
                )

                if res is None:
                    # Check if it was a permission issue
                    if not os.access(cert_dir, os.W_OK):
                        UI.error(
                            f"Permission Denied: mkcert cannot write to {cert_dir}"
                        )
                        if self._fix_cert_permissions(cert_dir):
                            # Retry the mkcert command once
                            return self.setup_ssl(cert_dir, host_name)
                    else:
                        UI.error("mkcert failed to generate certificates.")
                        UI.detail(
                            "Ensure mkcert is correctly installed and initialized ('mkcert -install')."
                        )
                    self._ssl_fallback_warning()
                    return False
                new_files_written = True
            except Exception as e:
                UI.error(f"mkcert unexpected error: {e}")
                self._ssl_fallback_warning()
                return False

        config_file = cert_dir / f"traefik-{host_name}.yml"
        if not config_file.exists():
            new_files_written = True

        # Generate Traefik Dynamic Config for this host
        try:
            config_content = f"""
tls:
  certificates:
    - certFile: /etc/traefik/certs/{host_name}.pem
      keyFile: /etc/traefik/certs/{host_name}-key.pem
"""
            from ldm_core.utils import safe_write_text

            safe_write_text(config_file, config_content)
        except Exception as e:
            UI.error(f"Failed to write Traefik configuration: {e}")
            self._ssl_fallback_warning()
            return False

        if new_files_written:
            import platform

            is_mac = platform.system().lower() == "darwin"
            is_win = platform.system().lower() == "windows"
            is_wsl = "microsoft" in platform.uname().release.lower()
            if is_mac or is_win or is_wsl:
                UI.detail("Waiting for host certificates to sync with Docker VM...")
                time.sleep(2)

            # Restart Traefik to ensure it picks up the new files, as VirtioFS/SSHFS
            # file-watching (inotify) is often unreliable on VM-based Docker providers.
            from ldm_core.docker_service import DockerService

            if DockerService.exists(
                "liferay-proxy-global"
            ) and DockerService.is_running("liferay-proxy-global"):
                UI.detail(
                    "Restarting Traefik proxy to ensure new certificates are detected..."
                )
                DockerService.restart("liferay-proxy-global")

        return True

    def names_removed_with(self, project_id=None, all_projects=False):
        """Container names of the projects an `ldm rm ... --infra` also removes.

        LDM-#2371: `cmd_down` tears the infrastructure down BEFORE the
        project, so the project being removed is still running when the
        guard in `cmd_infra_down` scans -- and would block its own teardown.
        These names are excluded from that scan.

        Resolved by matching `find_dxp_roots()` rather than calling
        `detect_project_path`, which can prompt, pause, take the project lock
        and die -- all of which `cmd_down` already does once, after this.
        Every failure here returns fewer names, never more, so a name that
        cannot be matched leaves the project counted as running: the guard
        errs towards refusing, and `--force` is the way past it.
        """
        from pathlib import Path

        from ldm_core.utils import safe_cwd

        names = set()
        try:
            cwd = None if project_id or all_projects else safe_cwd()
            wanted = None
            if project_id:
                try:
                    wanted = Path(project_id).expanduser().resolve()
                except (OSError, RuntimeError):
                    wanted = None
            for r in self.manager.find_dxp_roots():
                path = Path(r["path"])
                meta = self.manager.read_meta(path) or {}
                name = _project_container_name(meta, path)
                if all_projects:
                    matched = True
                elif project_id:
                    matched = project_id in (
                        path.name,
                        meta.get("project_name"),
                        name,
                    ) or (wanted is not None and wanted == path.resolve())
                else:
                    resolved = path.resolve()
                    matched = cwd is not None and (
                        cwd == resolved or resolved in cwd.parents
                    )
                if matched:
                    names.add(name)
        except Exception:  # fewer exclusions is the safe direction
            return set()
        return names

    def cmd_infra_down(self, removing=None):
        """Tears down the global infrastructure (Traefik, Proxy).

        `removing`: container names of projects this same call is removing
        (`ldm rm <project> --infra`), which do not count as other projects
        using the infrastructure. See `names_removed_with`.
        """
        from ldm_core.utils import has_shared_projects

        # LDM-#2371: the confirmation below guards only the interactive path,
        # so `-y` -- automation, where nobody is watching -- ran `compose down
        # -v` on the shared proxy and search node whatever was using them.
        # Observed: the verify script's pre-run `ldm -y rm ... --infra` took
        # both away from a running project, which kept reporting healthy.
        # Same shape, and same remedy, as the search-wipe guard (LDM-#2093)
        # and the SSL recreate guard: refuse with exit 3, name the projects,
        # and let --force through.
        non_interactive = getattr(self.manager, "non_interactive", False)
        cli_force = getattr(getattr(self.manager, "args", None), "force", False)
        if non_interactive and not cli_force:
            try:
                live = self.scan_running_projects()
            except Exception as exc:
                # LDM-#1548: an unanswerable probe is not "nothing is running".
                UI.die(
                    "Could not verify which projects are running, so the "
                    "shared infrastructure was left untouched.",
                    details=str(exc),
                    tip=(
                        "Check the Docker daemon and re-run. To tear the shared "
                        "proxy and search node down anyway, re-run with --force."
                    ),
                    exit_code=3,
                )
            excluded = set(removing or ())
            others = [(n, node) for n, node in live if n not in excluded]
            if others:
                names = "\n".join(
                    f"  - {name} (on node: {node})" for name, node in others
                )
                UI.die(
                    "Refusing to tear down the shared infrastructure while other "
                    f"LDM projects are running ({len(others)}).",
                    details=(
                        f"{names}\n\nThe proxy and search node are SHARED. These "
                        "projects would lose routing and search while still "
                        "reporting healthy."
                    ),
                    tip=(
                        "Stop them first, then re-run:\n"
                        + "\n".join(f"      ldm stop {name}" for name, _ in others)
                        + "\n\nOr re-run with --force to tear it down anyway."
                    ),
                    exit_code=3,
                )

        if not non_interactive and has_shared_projects(self.manager):
            if not UI.confirm(
                "Are you sure you want to tear down global infrastructure? This will disrupt all active shared workspaces.",
                default="N",
            ):
                UI.detail("Infra teardown aborted.")
                return False

        UI.warning("Tearing down global infrastructure (Traefik)...")
        infra_compose = self.manager.get_resource_path("infra-compose.yml")
        if not infra_compose:
            UI.die("Infrastructure compose file 'infra-compose.yml' not found.")

        # Down requires the same env as UP to resolve volume paths correctly
        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None)
        compose_prefix = DockerService.get_compose_cmd_prefix(target_name)

        # LDM-#2244: a pre-#2244 proxy is in the `resources` project, which the
        # `-p` down below would not see -- it would be orphaned, not stopped.
        self._migrate_legacy_infra_project(target_name)

        env = self._get_infra_env()
        capture = not (UI.INFO_MODE or UI.VERBOSE)
        self.manager.run_command(
            [
                *compose_prefix,
                "-p",
                INFRA_COMPOSE_PROJECT,
                "-f",
                str(infra_compose),
                "down",
                "-v",
            ],
            env=env,
            capture_output=capture,
        )

        # Also stop the docker socket proxy and global search
        from ldm_core.constants import INFRA_SERVICES
        from ldm_core.docker_service import DockerService

        for container, _ in INFRA_SERVICES:
            if container == "liferay-proxy-global":
                continue  # Handled by compose down above
            DockerService.stop(container)
            DockerService.rm(container)
        UI.success("Infrastructure teardown complete.")
        return True

    def cmd_infra_restart(self):
        """Restarts the global infrastructure services."""
        UI.detail("Restarting Global Infrastructure...")
        self.cmd_infra_down()
        self.cmd_infra_setup()

    def cmd_restart_proxy(self):
        """Restarts only the Traefik proxy container."""
        from ldm_core.docker_service import DockerService

        container_name = "liferay-proxy-global"
        UI.detail(f"Restarting proxy container: {container_name}...")

        # LDM-#1548: this reported success unconditionally. DockerService.restart
        # runs with check=False and its result was discarded, and a wholly absent
        # container only printed via UI.error -- which returns, since only UI.die
        # exits -- so `ldm infra restart-proxy` exited 0 in both cases. A user or
        # a CI step asked for the proxy to be restarted; if it is not running
        # afterwards, nothing is reachable through it, so this fails hard as an
        # Infrastructure error (exit 3, .agents/skills/ldm-architecture/SKILL.md).
        if not DockerService.exists(container_name):
            UI.die(
                f"Container '{container_name}' does not exist. Is the infrastructure running?",
                tip="Provision it with 'ldm infra setup'.",
                exit_code=3,
            )

        DockerService.restart(container_name)
        if not DockerService.is_running(container_name):
            UI.die(
                f"Proxy container '{container_name}' did not come back up after restart.",
                tip=f"Inspect it with 'docker logs {container_name}'.",
                exit_code=3,
            )
        UI.success("Proxy container restarted successfully.")

    def _ensure_network(self, target_name: str | None = None):
        """Ensures the standard 'liferay-net' Docker network exists."""
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        networks = self.manager.run_command(
            [*docker_prefix, "network", "ls", "--format", "{{.Name}}"],
            timeout=_INFRA_PROBE_TIMEOUT,
        )
        if "liferay-net" not in (networks or ""):
            UI.detail("Creating Docker network: liferay-net")
            self.manager.run_command(
                [*docker_prefix, "network", "create", "liferay-net"],
                timeout=_INFRA_LIFECYCLE_TIMEOUT,
            )

    def _ensure_docker_proxy(self, target_name: str | None = None):
        """Ensures a safe Docker socket proxy is running for Traefik.

        LDM-#1548: `target_name` used not to exist. Every other container in
        this module resolves the target before touching Docker, but this one
        hardcoded `docker` and omitted `target_name` from its existence and
        start checks -- so provisioning infrastructure on a remote node
        inspected and created the socket bridge on the *local* daemon. Traefik
        came up remotely with no bridge to talk to, and a stray container was
        left behind on the laptop.
        """
        from ldm_core.docker_service import DockerService

        container_name = "liferay-docker-proxy"
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        # get_docker_cmd_prefix returns ["docker", "--context", <name>] for a
        # remote target and ["docker"] otherwise.
        is_remote = len(docker_prefix) > 1
        # Check if it exists at all (running or stopped)
        exists = DockerService.exists(container_name, target_name=target_name)

        if not exists:
            UI.detail("Starting Docker socket bridge...")
            socket_path = get_docker_socket_path()

            # Hardening for VM-based providers (Colima, Lima, OrbStack):
            if is_remote:
                # get_docker_socket_path() resolves a path on *this* host.
                # Bind-mounting it on a remote engine would just create an empty
                # directory there, so the remote daemon's own socket is used.
                UI.debug(
                    "Remote target: binding the remote daemon's standard socket path."
                )
                socket_path = "/var/run/docker.sock"
            elif any(
                p in str(socket_path).lower() for p in ["colima", ".lima", "orbstack"]
            ):
                UI.debug(
                    f"Provider VM detected ({socket_path}). Using standard internal socket path."
                )
                socket_path = "/var/run/docker.sock"

            self.manager.run_command(
                [
                    *docker_prefix,
                    "run",
                    "-d",
                    *infra_container_labels("docker-proxy"),
                    "--name",
                    container_name,
                    "--network",
                    "liferay-net",
                    "-v",
                    f"{socket_path}:/var/run/docker.sock:ro",
                    "tecnativa/docker-socket-proxy",
                ],
                # LDM-#1413: pulls tecnativa/docker-socket-proxy on first use,
                # so this is sized as a create. It was unbounded (LDM-#1548).
                timeout=_INFRA_CREATE_TIMEOUT,
            )
        else:
            # If it exists, make sure it is running
            running = DockerService.is_running(container_name, target_name=target_name)
            if not running:
                UI.detail("Starting existing Docker socket bridge...")
                DockerService.start(container_name, target_name=target_name)

    def setup_global_database(self, force=False, db_type=None):
        """Ensures the global database service for `db_type` is running.

        "Shared" means shared among projects resolving to the same target,
        not a single global instance for every target -- see
        DatabaseService.cmd_start's docstring and
        docs/explanation/remote-node-architecture.md §5. Resolves
        self.manager.target exactly like any other Docker operation.

        LDM-#1361: there is one global container per engine, resolved via
        `shared_database_container`. `db_type=None` resolves to PostgreSQL,
        which is what every pre-#1361 caller got.

        A mixed fleet runs both globals. They are provisioned lazily -- on
        the first `ldm run` that needs each -- rather than eagerly together,
        because eager provisioning would cost an all-PostgreSQL fleet (the
        overwhelming majority) a permanently idle MySQL container for
        nothing. Two globals still beats a container per project, which is
        the comparison shared mode is actually against.
        """
        from ldm_core.docker_service import DockerService
        from ldm_core.utils import (
            resolve_dependency_version,
            shared_database_container,
            shared_database_engine,
            shared_database_volume,
        )

        # LDM-#1510: `db_type=None` used to mean PostgreSQL, hardcoded inside
        # `shared_database_container`. That made the shared engine an implicit
        # choice -- turning shared mode on picked one silently, and there was
        # no way to say which. It now resolves through the configured `db_type`
        # default, so `ldm config defaults db_type mysql` decides it, and the
        # engine is named in the output below rather than merely assumed.
        if not db_type:
            db_type = shared_database_engine(getattr(self.manager, "defaults", None))

        target_name = getattr(self.manager, "target", None)
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        is_mysql = str(db_type or "").lower() in ("mysql", "mariadb")
        engine_label = "MySQL" if is_mysql else "PostgreSQL"
        db_name = shared_database_container(db_type)
        data_volume = shared_database_volume(db_type)
        exists = DockerService.exists(db_name, target_name=target_name)
        running = DockerService.is_running(db_name, target_name=target_name)

        if exists and not running:
            UI.detail(
                f"Starting existing Global Database ({engine_label}) container..."
            )
            DockerService.start(db_name, target_name=target_name)
            # LDM-#1545: DockerService.start runs with check=False and its result
            # was discarded, and the readiness probe below lives inside the
            # `if not exists:` branch -- so a global that already existed but
            # failed to restart (port taken, corrupt volume, OOM) was never
            # probed at all. LDM then configured Liferay against a dead
            # database and reported success.
            if not DockerService.is_running(db_name, target_name=target_name):
                UI.die(
                    f"Global database container '{db_name}' exists but could not be started.",
                    tip=f"Inspect it with 'docker logs {db_name}'.",
                    exit_code=3,
                )

        if not exists:
            UI.detail(f"Initializing Global Database ({engine_label}) container...")
            tag = "latest"

            if is_mysql:
                # A single MySQL-protocol container serves both `--db mysql`
                # and `--db mariadb`, which is why they share one container
                # name. That is not a shortcut: `_inject_liferay_db_env`
                # already emits an identical `jdbc:mariadb://` URL and
                # MariaDB103Dialect for both engines, so Liferay cannot tell
                # them apart from the connection down. Giving `mariadb` its
                # own global would add a third idle container to a mixed
                # fleet for no behavioural difference -- and, worse, if one
                # name mapped to two images then whichever project ran first
                # would silently decide the engine for the second.
                mysql_ver = resolve_dependency_version(tag, "mysql") or "8.4"
                self.manager.run_command(
                    [
                        *docker_prefix,
                        "run",
                        "-d",
                        "--name",
                        db_name,
                        "--network",
                        "liferay-net",
                        "-e",
                        "MYSQL_ROOT_PASSWORD=test",  # nosec B105
                        "-e",
                        "MYSQL_USER=lportal",
                        "-e",
                        "MYSQL_PASSWORD=test",  # nosec B105
                        "-e",
                        "MYSQL_DATABASE=lportal",
                        "-p",
                        "3307:3306",
                        "-v",
                        f"{data_volume}:/var/lib/mysql",
                        f"mysql:{mysql_ver}",
                        "mysqld",
                        "--character-set-server=utf8mb4",
                        "--collation-server=utf8mb4_unicode_ci",
                        "--character-set-filesystem=utf8mb4",
                        # Mirrors the isolated MySQL service in
                        # handlers/composer.py. It also makes the lowercase
                        # `shared_database_name` contract hold on Linux,
                        # where MySQL is otherwise case-sensitive.
                        "--lower_case_table_names=1",
                        "--bind-address=0.0.0.0",
                        "--skip-name-resolve",
                        "--mysql-native-password=ON",
                    ],
                    timeout=_INFRA_CREATE_TIMEOUT,
                )
            else:
                pg_ver = resolve_dependency_version(tag, "postgresql") or "16"
                self.manager.run_command(
                    [
                        *docker_prefix,
                        "run",
                        "-d",
                        "--name",
                        db_name,
                        "--network",
                        "liferay-net",
                        "-e",
                        "POSTGRES_PASSWORD=test",  # nosec B105
                        "-e",
                        "POSTGRES_USER=lportal",
                        "-e",
                        "POSTGRES_DB=lportal",
                        "-p",
                        "5433:5432",
                        "-v",
                        f"{data_volume}:/var/lib/postgresql/data",
                        f"postgres:{pg_ver}",
                    ],
                    timeout=_INFRA_CREATE_TIMEOUT,
                )

            UI.detail("Waiting for Global Database to become ready...")
            import time

            if is_mysql:
                ready_cmd = [
                    *docker_prefix,
                    "exec",
                    db_name,
                    "mysqladmin",
                    "ping",
                    "-h",
                    "127.0.0.1",
                    "-uroot",
                    "-ptest",
                ]
            else:
                ready_cmd = [
                    *docker_prefix,
                    "exec",
                    db_name,
                    "pg_isready",
                    "-U",
                    "lportal",
                    # LDM-#2307: see the project healthcheck in composer.py.
                    "-d",
                    "postgres",
                ]

            # LDM-#1545: this loop had no failure path. It broke on success,
            # broke after UI.error (which prints and RETURNS -- only UI.die
            # exits), or exhausted 60 attempts and fell through silently. So a
            # shared database that never started was indistinguishable from one
            # that came up, and `ldm run` reported success with no container.
            #
            # Observed in CI: `ldm run --db mysql --database-mode shared` exited
            # 0 while `docker ps -a` showed the global had never been created.
            # The E2E caught it only because LDM-#1494 checks the container
            # directly; nothing in LDM itself objected.
            #
            # Exit code 3 is the contract's Infrastructure/Data Error
            # (.agents/skills/ldm-architecture/SKILL.md). Liferay cannot run
            # without its database, so continuing here only defers the failure
            # to something less legible -- a readiness timeout, or a stack that
            # boots and cannot serve.
            ready = False
            for _ in range(60):
                status = self.manager.get_container_status(
                    db_name, target_name=target_name
                )
                if status == "exited":
                    UI.die(
                        f"Global database container '{db_name}' exited unexpectedly.",
                        tip=f"Inspect it with 'docker logs {db_name}'.",
                        exit_code=3,
                    )
                res = self.manager.run_command(
                    ready_cmd,
                    check=False,
                    capture_output=True,
                    timeout=_INFRA_PROBE_TIMEOUT,
                )
                if res is not None:
                    UI.success("Global database is ready.")
                    ready = True
                    break
                time.sleep(2)

            if not ready:
                UI.die(
                    f"Global database ({engine_label}) did not become ready in time.",
                    details=f"Container: {db_name}",
                    tip=(
                        f"Check 'docker logs {db_name}'. If the host is slow or "
                        "loaded, the container may still be initialising."
                    ),
                    exit_code=3,
                )

    @staticmethod
    def _warn_if_backup_repo_missing(response):
        """Warns -- deliberately not dies -- when the ES backup repo is absent.

        LDM-#1548: both registration calls discarded their result, and `curl -s`
        exits 0 for an HTTP error too, so a rejected registration was invisible
        here and surfaced later as "repository missing" from `ldm snapshot`.

        A warning rather than a UI.die on purpose: the repository only matters
        when a snapshot that includes search indices is taken, so the stack
        itself is perfectly usable without it. Aborting a healthy provision --
        every `ldm run` with shared search passes through here -- over a feature
        that may never be used would be the worse outcome. The next run
        re-attempts the registration, since this path is not conditional.
        """
        if not response or '"acknowledged":true' not in response.replace(" ", ""):
            UI.warning("Global Search backup repository could not be registered.")
            UI.detail(
                "Snapshots that include search indices will fail with "
                "'repository missing' until it is."
            )

    @staticmethod
    def stale_search_settings(env):
        """What differs between a search container's environment and the
        settings LDM creates it with now (LDM-#2734).

        `env` is the container's `.Config.Env` list. Returns the settings to
        add and the obsolete ones present, empty when the container is current.
        """
        keys = {str(entry).split("=", 1)[0] for entry in env}
        missing = [s for s in _SEARCH_NODE_SETTINGS if s not in env]
        obsolete = [k for k in _SEARCH_OBSOLETE_SETTINGS if k in keys]
        return missing + obsolete

    def _remove_search_with_stale_settings(self, search_name, target_name):  # noqa: PLR0911
        """Remove a search container created with outdated settings (LDM-#2734).

        Returns True when it was removed, so the caller creates it again. Its
        data, backups and plugins are host bind mounts and survive.

        Recreating restarts Elasticsearch, which interrupts search for every
        project using it, so this follows the LDM-#2083 rule for the shared
        search data: only when no LDM project is running, and an unanswerable
        scan counts as "something is running". Otherwise it warns and leaves
        the container as it is. A container on a remote target is left alone
        too: setup_global_search cannot create one there.
        """
        from ldm_core.docker_service import DockerService

        raw = DockerService.inspect(
            search_name, fmt="{{json .Config.Env}}", target_name=target_name
        )
        try:
            env = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            env = None
        if not isinstance(env, list):
            # Unreadable is not stale: never remove on a guess.
            return False
        stale = self.stale_search_settings(env)
        if not stale:
            return False

        reason = (
            f"Global Search was created with outdated settings ({', '.join(stale)}). "
            "They cap Elasticsearch's clause limit low enough that searches by "
            "users who are not administrators can fail (LDM-#2734)."
        )
        if _is_dry_run():
            UI.detail(f"[DRY RUN] Would recreate '{search_name}': {reason}")
            return False
        if target_name and target_name != "local":
            UI.warning(
                f"{reason} It runs on target '{target_name}', where LDM cannot "
                f"create it, so it was left as is. Recreate '{search_name}' there "
                "with the current settings to fix it."
            )
            return False
        try:
            live = self.scan_running_projects()
        except Exception:
            live = None
        if live is None or live:
            who = (
                "Could not check which LDM projects are running"
                if live is None
                else "LDM projects are running ("
                + ", ".join(name for name, _ in live)
                + ")"
            )
            UI.warning(
                f"{reason} {who}, so it was left as is: recreating it restarts "
                "search for every project. Stop them, then run 'ldm run' again "
                "to recreate it; the search data is kept."
            )
            return False

        UI.info(f"{reason} Recreating it; the search data is kept...")
        DockerService.rm(search_name, force=True, target_name=target_name)
        if DockerService.exists(search_name, target_name=target_name):
            UI.warning(
                f"Could not remove '{search_name}', so it keeps its old settings. "
                f"Remove it with 'docker rm -f {search_name}' and run 'ldm run' again."
            )
            return False
        return True

    def setup_global_search(self, force=False, _depth=0):  # noqa: C901, PLR0912, PLR0915
        """Ensures the global ES8 search service is running.

        "Shared" means shared among projects resolving to the same target
        -- see setup_global_database's docstring. Starting/checking an
        *existing* container resolves self.manager.target like any other
        Docker operation. First-time creation on a remote target is not
        yet supported: unlike the DB's Docker-managed named volume, this
        container's data/backup dirs are host bind-mounts (built from a
        *local* path) -- redirecting container creation without also
        resolving and pre-creating the equivalent remote path (the same
        problem LDM-#1134 solved for project bind mounts) would silently
        create empty, wrong directories on the remote engine.
        """
        # LDM-369: Sidecar Protection. If the current project metadata explicitly
        # disables shared search, we MUST NOT touch the global search infrastructure.
        project_meta = getattr(self.manager, "meta", {})
        if project_meta:
            use_shared = (
                str(project_meta.get("use_shared_search", "true")).lower() == "true"
            )
            if not use_shared and not force:
                UI.debug("Skipping global search setup (Sidecar mode active)")
                return None

        from ldm_core.docker_service import DockerService

        target_name = getattr(self.manager, "target", None)
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        search_name = "liferay-search-global"
        exists = DockerService.exists(search_name, target_name=target_name)
        running = DockerService.is_running(search_name, target_name=target_name)

        # LDM-#2734: a container created before the settings changed keeps
        # them until it is recreated. Removing it loses nothing -- data,
        # backups and plugins are host bind mounts -- and the creation path
        # below then builds it again with the current settings.
        if exists and self._remove_search_with_stale_settings(search_name, target_name):
            exists = False

        if exists and not running:
            UI.detail("Starting existing Global Search (ES8) container...")
            DockerService.start(search_name, target_name=target_name)

        if not exists:
            if target_name and target_name != "local":
                from ldm_core.config import get_active_target

                active_target = get_active_target(target_name)
                if active_target.name != "local" and active_target.host not in (
                    "localhost",
                    "127.0.0.1",
                    "",
                ):
                    UI.die(
                        f"Global Search isn't provisioned yet on '{active_target.name}', "
                        "and first-time remote provisioning isn't supported "
                        "(its data/backup volumes are host bind-mounts, not "
                        "portable across engines automatically). Provision it "
                        "once by running a shared-search-enabled project against "
                        f"'{active_target.name}' with this fixed, or set up the "
                        "container manually on that node first."
                    )
            # LDM-#2471: the container joins liferay-net, which only
            # setup_infrastructure used to create. The restore path (LDM-#2434)
            # calls this directly, so on a fresh machine `docker run` failed
            # with "network liferay-net not found" (exit 125).
            self._ensure_network(target_name)
            UI.detail("Initializing Global Search (ES8) container...")
            home = get_actual_home()
            es_data = (home / ".ldm" / "infra" / "search" / "data").resolve()
            es_backup = (home / ".ldm" / "infra" / "search" / "backup").resolve()
            es_data.mkdir(parents=True, exist_ok=True)
            es_backup.mkdir(parents=True, exist_ok=True)

            # Reclamation via Docker container ensures it works even if files
            # are owned by root.
            #
            # LDM-#1507: `777` is required here, not inherited.
            # `reclaim_volume_permissions` chowns to the *host* uid, and both
            # of these are bind-mounted into `liferay-search-global` -- the
            # official `elasticsearch:8.x` image, started below with no
            # `--user`, so uid 1000. On native Linux a bind mount does not
            # translate uids, so at the `750` default ES gets no access to
            # either tree: it cannot open `/usr/share/elasticsearch/data` and
            # dies on boot, and it cannot write the `path.repo` snapshot
            # repository in `backup`. `770`/`775` do not help either -- uid
            # 1000 is not in the host user's group, so "other" is the only
            # class that covers both. This is the LDM-#599 -> LDM-#645
            # regression: `c618419f` moved the default to `750`, `6861e26e`
            # ("restore native linux cross-container mapping") put these back.
            from ldm_core.utils import reclaim_volume_permissions

            reclaim_volume_permissions(es_data, chmod_val="777")
            reclaim_volume_permissions(es_backup, chmod_val="777")

            from ldm_core.constants import ELASTICSEARCH_VERSION

            # LDM-#2284: the plugins live HERE, not in the container. They
            # used to be installed into the running container's own
            # filesystem, so recreating it -- which `ldm rm --infra` and the
            # E2E suite both do -- discarded them, and a fresh container over
            # data with an `icu_collation_keyword` mapping died at boot. The
            # repair below then deleted every project's index over a missing
            # plugin. Keyed by version: plugins are built for one exact
            # Elasticsearch release and an upgrade must not load old ones.
            es_plugins = (
                home / ".ldm" / "infra" / "search" / f"plugins-{ELASTICSEARCH_VERSION}"
            ).resolve()
            es_plugins.mkdir(parents=True, exist_ok=True)
            reclaim_volume_permissions(es_plugins, chmod_val="777")
            self._preinstall_search_plugins(docker_prefix, es_plugins)

            es_heap = "512m"
            if hasattr(self.manager, "defaults") and self.manager.defaults is not None:
                es_heap = self.manager.defaults.get("elasticsearch_heap_size", "512m")

            self.manager.run_command(
                [
                    *docker_prefix,
                    "run",
                    "-d",
                    *infra_container_labels("search"),
                    "--name",
                    search_name,
                    "--network",
                    "liferay-net",
                    "-e",
                    "discovery.type=single-node",
                    "-e",
                    "xpack.security.enabled=false",
                    "-e",
                    "path.repo=/usr/share/elasticsearch/backup",
                    "-e",
                    "cluster.name=liferay-cluster",
                    "-e",
                    f"ES_JAVA_OPTS=-Xms{es_heap} -Xmx{es_heap}",
                    *[a for s in _SEARCH_NODE_SETTINGS for a in ("-e", s)],
                    "-v",
                    f"{es_data}:/usr/share/elasticsearch/data",
                    "-v",
                    f"{es_backup}:/usr/share/elasticsearch/backup",
                    "-v",
                    f"{es_plugins}:/usr/share/elasticsearch/plugins",
                    f"elasticsearch:{ELASTICSEARCH_VERSION}",
                ],
                timeout=_INFRA_CREATE_TIMEOUT,
            )
            if _is_dry_run():
                # LDM-#2736: under --dry-run every docker result is faked, so
                # the probe below can never see the cluster answer. Reading
                # that as "failed to become ready" sent a dry run into the
                # auto-repair, whose rmtree is real Python and deleted the
                # SHARED search data under a running Elasticsearch. A dry run
                # stops here: there is nothing real to wait for or repair.
                UI.detail("[DRY RUN] Would wait for Elasticsearch to become ready.")
                return None
            UI.detail("Waiting for Elasticsearch to become ready...")

            # Robust health check loop
            ready = False
            # 5 minutes by default (60 * 5s); LDM-#2109 LDM_SEARCH_READY_TIMEOUT.
            for _ in range(_search_ready_attempts()):
                # Fail fast if container exited
                status = self.manager.get_container_status(
                    search_name, target_name=target_name
                )
                if status == "exited":
                    # LDM-#2032: a warning, not an error. A repair attempt
                    # follows immediately below, and the terminal failure is
                    # already UI.die() at _depth >= 2. Reporting a condition
                    # LDM is about to fix as an error misleads the reader and
                    # fails any caller that scans output for markers -- the E2E
                    # suite does exactly that, so a SUCCESSFUL auto-repair was
                    # failing the whole verification run.
                    UI.warning("Elasticsearch container exited unexpectedly.")
                    break

                res = self.manager.run_command(
                    [
                        *docker_prefix,
                        "exec",
                        search_name,
                        "curl",
                        "-s",
                        "localhost:9200",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=_INFRA_PROBE_TIMEOUT,
                )
                if res and '"cluster_name"' in res:
                    ready = True
                    break
                time.sleep(_SEARCH_READY_INTERVAL)

            if not ready:
                if _depth >= 2:
                    UI.die(
                        "Elasticsearch failed to start after 2 restart attempts. Check: ldm logs",
                        exit_code=3,
                    )
                # LDM-#2032: warning for the same reason as above -- the
                # auto-repair is the very next statement.
                UI.warning("Elasticsearch failed to become ready in time.")
                # AUTO-REPAIR: If ES fails to start, it's often due to corrupted data in the volume.
                # Wiping and restarting usually fixes mapping/plugin-mismatch issues.
                # LDM-#2083: this wipe deletes the SHARED search data
                # directory, destroying the index of every project on the
                # machine -- permanently, and invisibly, because a project's
                # healthcheck is an HTTP probe against the portal that never
                # touches search. It ran with no prompt and no --force while
                # the far less destructive SSL proxy recreate, in this same
                # file, refused outright when projects were live. Observed
                # 2026-10-07: LDM destroyed a running project's index and
                # then refused to recreate the proxy for that same project
                # two steps later. The guard was on the reversible operation
                # and absent from the irreversible one.
                cli_force = getattr(self.manager.args, "force", False)
                try:
                    live = self.scan_running_projects()
                except Exception as exc:
                    # Fails closed, for the same reason as the SSL guard: an
                    # unanswerable probe must never be read as "nothing is
                    # running" when the next statement destroys data.
                    if not cli_force:
                        UI.die(
                            "Could not verify which projects are running, so the "
                            "shared search data was left untouched.",
                            details=f"{exc}\nData directory: {es_data}",
                            tip=(
                                "Check the Docker daemon and re-run. To wipe the "
                                "search data anyway -- destroying EVERY project's "
                                "index -- re-run with --force."
                            ),
                            exit_code=3,
                        )
                    live = []

                if live and not cli_force:
                    names = "\n".join(
                        f"  - {name} (on node: {node})" for name, node in live
                    )
                    UI.die(
                        "Refusing to wipe the shared search data while other "
                        f"LDM projects are running ({len(live)}).",
                        details=(
                            f"{names}\n\nThe repair deletes {es_data}, which is "
                            "SHARED. Every index above would be destroyed and "
                            "would need rebuilding. Nothing would report a "
                            "problem: a project's healthcheck never touches "
                            "search, so the loss only surfaces when someone "
                            "searches."
                        ),
                        tip=(
                            "Stop them first, then re-run:\n"
                            + "\n".join(f"      ldm stop {name}" for name, _ in live)
                            + "\n\nOr re-run with --force to wipe anyway, "
                            "accepting the loss. Each project will reindex on "
                            "its next boot."
                        ),
                        exit_code=3,
                    )

                # LDM-#2083: capture the evidence BEFORE `rm -f` destroys it.
                # The repair previously removed the failing container and with
                # it the only record of what it was repairing, so every
                # occurrence had to be re-observed rather than read. Written
                # beside the data directory, not inside it -- the rmtree below
                # would take it otherwise.
                failure_log = self._capture_search_failure_logs(
                    docker_prefix, search_name, es_data.parent
                )

                # LDM-#2284: a missing plugin is not corruption, and deleting
                # the data cannot fix it -- it only destroys every project's
                # index, which is what happened. Refuse, keep the data, and
                # say what is actually wrong. --force still wipes, as asked.
                if not cli_force and self._failure_is_missing_plugin(failure_log):
                    UI.die(
                        "Global Search could not load an existing index because a "
                        "search plugin is missing, so the shared search data was "
                        "left untouched.",
                        details=(
                            f"Failure log: {failure_log}\n"
                            f"Plugins directory: {es_plugins}\n"
                            "Deleting the data would not fix this; it would only "
                            "destroy every project's index."
                        ),
                        tip=(
                            "The plugins are downloaded on first use, so check the "
                            "network and re-run. To wipe the search data anyway, "
                            "re-run with --force."
                        ),
                        exit_code=3,
                    )

                UI.warning("Attempting automatic search volume repair...")
                if live:
                    UI.warning(
                        f"  --force given: deleting the SHARED search data at {es_data}. "
                        f"{len(live)} running project(s) will lose their index and must reindex."
                    )
                else:
                    UI.warning(
                        f"  This deletes the SHARED search data at {es_data}. "
                        "Any project that had an index will need to rebuild it."
                    )
                removed = self.manager.run_command(
                    [*docker_prefix, "rm", "-f", search_name],
                    check=False,
                    timeout=_INFRA_LIFECYCLE_TIMEOUT,
                )
                # LDM-#1548: `rm -f` runs with check=False and its result was
                # discarded, yet the wipe below assumed it had worked. When the
                # removal actually failed (wedged daemon, or the removal timed
                # out -- both return None here) the rmtree deleted the data
                # directory out from under a still-running Elasticsearch, and
                # the recursive call then found the container still present:
                # that takes the `else` branch, which starts it and registers
                # the backup repository with no readiness probe anywhere in it.
                # The run reported success with ES sitting on a deleted data
                # directory. Destroying data on an unverified removal is the
                # dangerous half, so this stops before the rmtree rather than
                # after it -- exit 3, Infrastructure/Data Error
                # (.agents/skills/ldm-architecture/SKILL.md).
                if removed is None and DockerService.exists(
                    search_name, target_name=target_name
                ):
                    UI.die(
                        f"Could not remove the Global Search container '{search_name}', "
                        "so its data directory was left untouched.",
                        details=f"Data directory: {es_data}",
                        tip=(
                            f"Remove it by hand with 'docker rm -f {search_name}' and "
                            "re-run, or check that the Docker daemon is responding."
                        ),
                        exit_code=3,
                    )
                if _is_dry_run():
                    # LDM-#2736: never reached since the return above, and
                    # kept as the last line of defence: a dry run must not
                    # delete anything, and this delete is not a docker
                    # command the dry-run runner can intercept.
                    UI.detail(f"[DRY RUN] Would delete {es_data}.")
                    return None
                # LDM-#2736: `rm -f` reporting success is not proof; a faked
                # or wedged result can still leave the container running on
                # the data this is about to delete.
                if DockerService.exists(search_name, target_name=target_name):
                    UI.die(
                        f"Global Search container '{search_name}' is still present "
                        "after removal, so its data directory was left untouched.",
                        details=f"Data directory: {es_data}",
                        tip=(
                            f"Remove it by hand with 'docker rm -f {search_name}' and "
                            "re-run, or check that the Docker daemon is responding."
                        ),
                        exit_code=3,
                    )
                if es_data.exists():
                    import shutil

                    shutil.rmtree(es_data)
                    es_data.mkdir(parents=True, exist_ok=True)
                    from ldm_core.utils import reclaim_volume_permissions

                    # Same tree, same uid-1000 Elasticsearch container as the
                    # provisioning path above, so the same `777` applies -- the
                    # directory was just recreated empty and root/host-owned,
                    # and the restart below would fail identically at `750`.
                    reclaim_volume_permissions(es_data, chmod_val="777")

                UI.detail("Restarting Global Search with clean slate...")
                return self.setup_global_search(force=force, _depth=_depth + 1)

            # LDM-#2247: the probe above proves the PORT answers, which a red
            # cluster does perfectly happily. Ask the cluster itself before
            # declaring the infrastructure complete.
            self._assert_search_cluster_is_usable(docker_prefix, search_name)

            # Register backup repository (required for snapshots)
            repo_res = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "curl",
                    "-s",
                    "-X",
                    "PUT",
                    "localhost:9200/_snapshot/liferay_backup",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    json.dumps(
                        {
                            "type": "fs",
                            "settings": {"location": "/usr/share/elasticsearch/backup"},
                        }
                    ),
                ],
                timeout=_INFRA_PROBE_TIMEOUT,
            )
            self._warn_if_backup_repo_missing(repo_res)

            # Proactive analyzer installation
            UI.detail("Installing missing Liferay analyzers in Global Search...")

            listed = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "bin/elasticsearch-plugin",
                    "list",
                ],
                timeout=_INFRA_PROBE_TIMEOUT,
            )

            # LDM-#2284: only what the list does not already show. The
            # pre-install normally put all four in the mounted plugins
            # directory, and `install` on a present plugin is an error.
            present = set(str(listed or "").split())
            analyzers = [p for p in SEARCH_ANALYZERS if p not in present]
            failed_plugins = []
            for plugin in analyzers:
                installed = self.manager.run_command(
                    [
                        *docker_prefix,
                        "exec",
                        search_name,
                        "bin/elasticsearch-plugin",
                        "install",
                        "-b",
                        plugin,
                    ],
                    check=False,
                    # Downloads the plugin from the internet, so this is the one
                    # call here most likely to stall on something outside the
                    # daemon entirely.
                    timeout=_INFRA_CREATE_TIMEOUT,
                )
                if installed is None:
                    failed_plugins.append(plugin)

            # LDM-#1548: these ran with check=False and nobody read the result,
            # so a failed download surfaced much later as wrong tokenising --
            # CJK content indexed with the default analyser, which looks like a
            # relevance bug rather than a provisioning one. Deliberately a
            # warning and not a UI.die: a missing analysis plugin degrades
            # search quality for some languages, it does not make the stack
            # unusable, and aborting an otherwise healthy provision over it
            # would be the worse outcome. Re-run `ldm infra setup` (or recreate
            # the container) once connectivity is back to pick them up.
            if failed_plugins:
                UI.warning(
                    "Could not install Global Search analyzers: "
                    + ", ".join(failed_plugins)
                )
                UI.detail(
                    "Search still works, but content in the affected languages "
                    "(e.g. CJK) will be tokenised with the default analyser."
                )

            UI.detail("Restarting Global Search to activate plugins...")
            self.manager.run_command(
                [*docker_prefix, "restart", search_name],
                timeout=_INFRA_LIFECYCLE_TIMEOUT,
            )

            # Wait for it to come back up
            UI.detail("Waiting for Global Search to be ready after restart...")
            ready = False
            for _ in range(30):
                # Fail fast if container exited
                status = self.manager.get_container_status(
                    search_name, target_name=target_name
                )
                if status == "exited":
                    # LDM-#2032: a warning, like the two above. This path does
                    # NOT die -- it breaks to "Global Search restart timed out.
                    # Snapshots may fail initially." and the run continues, so
                    # the run can and does succeed after this line. An error
                    # marker here fails any caller scanning output.
                    UI.warning(
                        "Elasticsearch container exited unexpectedly after restart."
                    )
                    break

                res = self.manager.run_command(
                    [
                        *docker_prefix,
                        "exec",
                        search_name,
                        "curl",
                        "-s",
                        "localhost:9200",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=_INFRA_PROBE_TIMEOUT,
                )
                if res and '"cluster_name"' in res:
                    ready = True
                    break
                time.sleep(5)
            if not ready:
                UI.warning(
                    "Global Search restart timed out. Snapshots may fail initially."
                )
        else:
            # Check if it is running
            running = DockerService.is_running(search_name, target_name=target_name)
            if not running:
                UI.detail(f"Starting existing {search_name} container...")
                DockerService.start(search_name, target_name=target_name)
                # LDM-#1548: DockerService.start runs with check=False and its
                # result was discarded, and this branch -- the one an existing
                # container always takes -- has no readiness check of any kind.
                # A global search that failed to start (port taken, corrupt
                # data, OOM) left LDM configuring Liferay against a dead search
                # engine and reporting success. Same shape, and same exit code,
                # as the global database in LDM-#1545: the project asked for
                # shared search, so a search engine that will not start is an
                # Infrastructure error (3), not a degradation to shrug at.
                if not DockerService.is_running(search_name, target_name=target_name):
                    UI.die(
                        f"Global Search container '{search_name}' exists but could not be started.",
                        tip=f"Inspect it with 'docker logs {search_name}'.",
                        exit_code=3,
                    )

            # Always ensure backup repository is registered if service is running
            UI.debug("Ensuring Global Search backup repository is registered...")
            repo_res = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "curl",
                    "-s",
                    "-X",
                    "PUT",
                    "localhost:9200/_snapshot/liferay_backup",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    json.dumps(
                        {
                            "type": "fs",
                            "settings": {"location": "/usr/share/elasticsearch/backup"},
                        }
                    ),
                ],
                check=False,
                timeout=_INFRA_PROBE_TIMEOUT,
            )
            self._warn_if_backup_repo_missing(repo_res)
        return None

    def cmd_system(self, subcommand):
        """Routing for system-level management commands."""
        if subcommand == "relocate":
            self.cmd_system_relocate(self.manager.args.target)
        else:
            UI.die(f"Unknown system subcommand: {subcommand}")

    def cmd_system_relocate(self, target_path):  # noqa: C901, PLR0912
        """Safely moves LDM and Docker data to an external drive via symbolic links."""
        from pathlib import Path

        UI.heading(f"System Relocation: {target_path}")

        target = Path(target_path).resolve()
        if not target.exists() or not target.is_dir():
            UI.die(f"Target path does not exist or is not a directory: {target}")

        # Ensure target is not in the home directory to avoid circular links
        home = get_actual_home()
        if str(home) in str(target):
            UI.die("Target path must be outside of your home directory.")

        paths_to_move = [
            (".colima", "Docker Engine (Colima)"),
            (".ldm", "LDM Configuration & Search Data"),
            ("liferay-docker-certs", "Global SSL Certificates"),
        ]

        # 1. Safety Checks
        try:
            context = (
                self.manager.run_command(
                    ["docker", "context", "show"],
                    check=False,
                    timeout=_INFRA_PROBE_TIMEOUT,
                )
                or ""
            ).strip()
            if "colima" in context.lower() or context == "default":
                UI.detail("Stopping Colima to ensure data integrity...")
                stopped = self.manager.run_command(
                    ["colima", "stop"],
                    check=False,
                    timeout=_INFRA_LIFECYCLE_TIMEOUT,
                )
                # LDM-#1548: the stop result was discarded inside a bare
                # `except Exception: pass`, and ~/.colima -- the VM's disk image
                # -- was then moved regardless. Moving a live VM's disk out from
                # under it is how you corrupt it, and the command reported
                # "Relocation complete" either way. The stop's own exit status
                # cannot be trusted on its own (it is also non-zero when Colima
                # was never running, or is not installed at all), so the VM is
                # asked directly: `colima status` exits 0 only while it is
                # running -- the same test docs/tutorials/quick_start.md uses in
                # its keep-alive loop. Exit 3, Infrastructure/Data Error.
                if stopped is None:
                    still_running = (
                        self.manager.run_command(
                            ["colima", "status"],
                            check=False,
                            timeout=_INFRA_PROBE_TIMEOUT,
                        )
                        is not None
                    )
                    if still_running:
                        UI.die(
                            "Colima is still running, so its VM data cannot be moved safely.",
                            details="Moving a running VM's disk image risks corrupting it.",
                            tip="Stop it with 'colima stop' and re-run this command.",
                            exit_code=3,
                        )
        except Exception:
            # Only the probing above is best-effort. UI.die raises SystemExit,
            # which is a BaseException and so is deliberately not caught here.
            pass

        for folder, label in paths_to_move:
            source = home / folder
            dest = target / folder

            if not source.exists() and not source.is_symlink():
                UI.debug(f"Skipping {label}: Source does not exist.")
                continue

            if source.is_symlink():
                target_link = source.readlink()
                UI.detail(
                    f"{label} is already a link to: {UI.CYAN}{target_link}{UI.COLOR_OFF}"
                )
                continue

            UI.detail(f"Relocating {label}...")

            # 2. Move data if requested
            if not getattr(self.manager.args, "no_move", False):
                if dest.exists():
                    if not UI.confirm(
                        f"Destination {dest} already exists. Merge/Overwrite?", "N"
                    ):
                        UI.warning(f"Skipping {label}")
                        continue

                # Perform the move
                try:
                    # We use shutil.move which handles cross-device moves by copy+delete
                    UI.detail(f"  -> Moving data to {dest} (this may take a while)...")
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.move(str(source), str(dest))
                except Exception as e:
                    UI.error(f"Failed to move {label}: {e}")
                    continue
            # If no-move, we assume user already moved it or wants a fresh start
            elif source.exists():
                UI.detail(f"  -> Deleting local {source} (no-move flag active)...")
                if source.is_dir():
                    shutil.rmtree(source)
                else:
                    source.unlink()

            # 3. Create Symlink
            try:
                # Ensure the destination directory exists if it was a fresh start
                if not dest.exists():
                    dest.mkdir(parents=True, exist_ok=True)

                source.symlink_to(dest)
                UI.success(f"{label} is now linked to external drive.")
            except Exception as e:
                UI.error(f"Failed to create link for {label}: {e}")

        UI.success("Relocation complete. You can now restart Colima.")
        UI.detail(f"Run: {UI.WHITE}colima start{UI.COLOR_OFF}")

    def thaw_elasticsearch(self, quiet=False):
        """Attempts to lift disk watermarks on the global search container."""
        from ldm_core.docker_service import DockerService

        search_name = "liferay-search-global"
        if not quiet:
            UI.detail("Checking for blocked search indices (Disk Watermark)...")

        try:
            # First, lift the watermarks to 99%
            lift_res = DockerService.exec(
                search_name,
                [
                    "curl",
                    "-s",
                    "-X",
                    "PUT",
                    "localhost:9200/_cluster/settings",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    json.dumps(
                        {
                            "persistent": {
                                "cluster.routing.allocation.disk.watermark.low": "95%",
                                "cluster.routing.allocation.disk.watermark.high": "98%",
                                "cluster.routing.allocation.disk.watermark.flood_stage": "99%",
                            }
                        }
                    ),
                ],
                check=False,
            )

            if lift_res and '"acknowledged":true' in lift_res:
                if not quiet:
                    UI.success("Elasticsearch disk watermarks lifted.")

                # Now explicitly lift the read-only block from all indices
                DockerService.exec(
                    search_name,
                    [
                        "curl",
                        "-s",
                        "-X",
                        "PUT",
                        "localhost:9200/_all/_settings",
                        "-H",
                        "Content-Type: application/json",
                        "-d",
                        json.dumps({"index.blocks.read_only_allow_delete": None}),
                    ],
                    check=False,
                )
                return True
        except Exception as e:
            if not quiet:
                UI.debug(f"Thaw failed: {e}")

        return False
