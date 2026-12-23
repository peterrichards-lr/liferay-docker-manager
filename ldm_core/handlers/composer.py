import json
import math
import os
import platform
import re
from pathlib import Path
from typing import ClassVar

from ldm_core.constants import LFR_TUNNEL_IMAGE_LATEST, LIFERAY_STOP_GRACE_SECONDS
from ldm_core.ui import UI
from ldm_core.utils import (
    dict_to_yaml,
    resolve_dependency_version,
    sanitize_id,
    shared_database_name,
)


def resolve_access_url(
    host_name, meta, ssl_active, proxy_ports=None, host_override=None
):
    """The single source of truth for a project's access URL (LDM-#1568).

    Three sites used to derive this independently and disagree for the same
    project: `ldm info`/`ldm list` read the metadata, the readiness banner
    guessed the scheme from the hostname, and the fragment/Headless base URL
    read the *global proxy's* ports. A package declaring `host_name`
    "aica-e2e.demo" with `ssl` "false" -- which the flagship `ldm quickstart
    aica` path produces on every run -- got `http://host:8080` from the first,
    `https://host` from the second and `http://host:80` from the third. Only
    the first serves.

    The rule, in one place:

    - ``ssl_active`` decides the scheme. Callers MUST obtain it from
      ``ComposerService._is_ssl_active(host_name, meta)`` -- the rule that
      `ldm info` already used -- rather than re-deriving it from the hostname.
    - Over **https** the request is served by the global Traefik proxy, so the
      port is the proxy's mapped 443 when one is actually running
      (``proxy_ports``), else the project's recorded ``ssl_port``, else 443.
    - Over **http** nothing fronts a `localhost` or custom-domain project:
      its Traefik labels are emitted only under `if ssl_enabled`, and they
      hardcode `tls=true` / `entrypoints=websecure`. The proxy's http port
      serves nothing for such a project and must NOT be consulted. The port is
      Liferay's own published port from metadata.
    - LDM-#2514: the one exception is a non-SSL ``*.localhost`` project, which
      gets a plain-HTTP router on the proxy's ``web`` entrypoint. It is served
      at ``http://<host>`` with no port, but only when the run pipeline
      recorded that it provisioned that router (``http_proxy_port`` in the
      metadata) AND the proxy's http port is 80. Otherwise -- port 80 was taken
      and the proxy fell back to another, or the router was never provisioned
      -- the URL falls back to Liferay's own published port, which such a
      project still publishes for exactly that reason. A ``host_override``
      also takes the direct port: the proxy routes on the ``Host`` header, and
      an override address would not carry the name the router matches.
    - The port is omitted when it is the scheme's default, so
      ``http://host:80`` is never printed as a distinct thing from
      ``http://host``.

    ``proxy_ports`` is dict-or-absent: ``InfraService.get_proxy_ports()``
    returns ``None`` when no proxy can be inspected, and anything that is not a
    dict is treated as absence here so a caller cannot accidentally feed a
    sentinel back in as a port.

    ``host_override`` substitutes the host in the emitted URL *without*
    affecting the SSL decision -- `cmd_wait` dials a remote node's address or
    127.0.0.1, neither of which should change whether the project is SSL.
    """
    meta = meta or {}
    host_name = host_name or meta.get("host_name") or "localhost"

    if not isinstance(proxy_ports, dict):
        proxy_ports = None

    if ssl_active:
        scheme = "https"
        default_port = 443
        port = (proxy_ports or {}).get("https") or meta.get("ssl_port") or 443
    else:
        scheme = "http"
        default_port = 80
        port = meta.get("port", 8080)
        from ldm_core.hostnames import routes_http_via_proxy

        if routes_http_via_proxy(host_name, False) and host_override in (
            None,
            host_name,
        ):
            recorded = meta.get("http_proxy_port")
            proxy_http = (proxy_ports or {}).get("http") or recorded
            try:
                if recorded and int(proxy_http) == default_port:
                    port = default_port
            except (TypeError, ValueError):
                pass

    try:
        port = int(port)
    except (TypeError, ValueError):
        port = default_port

    emitted_host = host_override or host_name
    suffix = "" if port == default_port else f":{port}"
    return f"{scheme}://{emitted_host}{suffix}"


def _volume_role(volume_name):
    """Classifies a named volume by how destructive removing it would be (LDM-#1267).

    Consumed by `ldm prune` so that reclaiming disposable storage can never
    silently take a database with it:

    - ``state``   OSGi bundle state. Regenerated on the next boot; removing it
                  only costs a slower startup. LDM already wipes this itself
                  when the Liferay tag changes (`pipelines/run.py`).
    - ``data``    Database and project data. Removing it is destructive.
    - ``unknown`` Anything unrecognised. Deliberately NOT treated as disposable
                  -- an unclassified volume must default to the safe side, so a
                  future volume suffix cannot become sweepable by omission.

    Order matters: `<project>-db-db-data` ends in `-data`, so `data` is tested
    before any broader match.

    LDM-#2243 moved the implementation to `ldm_core.utils.volume_role`. This
    name is kept because it is the one the composer tests import, and because a
    classifier reachable only from the composer is how the snapshot paths came
    to create volumes with no role at all.
    """
    from ldm_core.utils import volume_role

    return volume_role(volume_name)


def _named_volume_definition(safe_vol_key, project_name, project_uuid=None):
    """Builds the compose definition for one named volume (LDM-#1267).

    LDM-424: `name` is set explicitly so Docker does not prefix the volume with
    the compose project name (which breaks hydration).

    The labels mirror what services already receive via `_inject_ldm_labels`,
    so a volume's owner is recoverable from `docker volume inspect` rather than
    guessed from its name.

    LDM-#2243: the label set itself now comes from
    `ldm_core.utils.volume_ownership_labels`, shared with the `docker volume
    create` calls in `snapshot/volumes.py`. Two construction sites that merely
    agreed today is what let those calls carry no labels at all.
    """
    from ldm_core.utils import volume_ownership_labels

    return {
        "name": safe_vol_key,
        "labels": volume_ownership_labels(safe_vol_key, project_name, project_uuid),
    }


#: How many times Docker restarts a client extension service that exits with a
#: non-zero status (LDM-#2594). Without it one crash at start-up -- an OOM kill
#: under CPU contention -- left the service down for the session. Bounded so an
#: extension that always fails stops, with its last exit still visible to
#: `docker inspect`. Services only: a `kind: Job` is meant to exit and gets no
#: container here at all, and Liferay's restarts are LDM's own.
CX_SERVICE_RESTART_ATTEMPTS = 3
CX_SERVICE_RESTART_POLICY = f"on-failure:{CX_SERVICE_RESTART_ATTEMPTS}"

#: The memory sizes at which `heap_tier` changes tier (LDM-#2190).
HEAP_TIER_BOUNDARIES_GB = (4, 8)

# LDM-#2753: where the host-level default context lives, relative to the
# project's `files/` (which the Liferay image copies over /opt/liferay at
# start), and the line that marks the file as LDM's to write and to remove.
TOMCAT_HOST_CONTEXT_DEFAULT = Path(
    "tomcat", "conf", "Catalina", "localhost", "context.xml.default"
)
TOMCAT_REMOTE_IP_VALVE_MARKER = "<!-- Managed by LDM (LDM-#2753)"
TOMCAT_REMOTE_IP_VALVE_CONTEXT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f"{TOMCAT_REMOTE_IP_VALVE_MARKER}: written while SSL is on and removed "
    "when it is off. Delete this line to keep the file as your own. -->\n"
    "<Context>\n"
    '\t<Valve className="org.apache.catalina.valves.RemoteIpValve" '
    'protocolHeader="X-Forwarded-Proto" />\n'
    "</Context>\n"
)


def heap_tier(mem_gb):
    """Liferay's (max heap GB, min heap GB, metaspace) for this much memory.

    The single source of the adaptive tiers. `_adaptive_tuning` sizes the JVM
    with it, and `ldm doctor` reports what an allocation buys with it
    (LDM-#2190) -- the doctor's thresholds and these tiers were chosen
    independently, and two tables that must agree is how a 7.6 GB allocation
    passed with no hint that it bought a flat 3 GB heap.
    """
    # Adaptive Tiers for Low-Memory environments
    if mem_gb <= 4:
        return 2.0, 1.0, "384m"
    if mem_gb <= 8:
        return 3.0, 2.0, "512m"
    # 80/20 DESIGN: Leave room for Sidecar and OS
    max_heap_gb = max(4.0, float(math.floor(mem_gb * 0.50)))
    min_heap_gb = max(2.0, float(math.floor(mem_gb * 0.25)))
    max_heap_gb = min(max_heap_gb, 12.0 if mem_gb < 24 else 32.0)
    min_heap_gb = min(min_heap_gb, 4.0)
    return max_heap_gb, min_heap_gb, "768m" if mem_gb <= 16 else "1024m"


class ComposerService:
    """Service for Stack Composition and Metadata translation."""

    def __init__(self, manager=None):
        self.manager = manager

    def get_physical_host_memory_bytes(self) -> int:
        """Auto-detects the host physical memory in bytes."""
        import sys

        # Unix-like platforms
        try:
            if hasattr(os, "sysconf"):
                pagesize = os.sysconf("SC_PAGE_SIZE")
                num_pages = os.sysconf("SC_PHYS_PAGES")
                if pagesize > 0 and num_pages > 0:
                    return pagesize * num_pages
        except (ValueError, AttributeError, OSError):
            pass

        # Windows platform
        if sys.platform == "win32":
            try:
                import ctypes

                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(stat)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return stat.ullTotalPhys
            except Exception:
                pass

        # Global fallback (16 GB)
        return 16 * 1024 * 1024 * 1024

    # LDM-#1449: named profiles are DATA, not code.
    #
    # `lean` used to be an early `return` of a fixed string, which meant it
    # bypassed the adaptive calculation entirely -- the same all-or-nothing
    # shape as `--jvm-args`, just with better-chosen numbers. Expressed as
    # overrides it goes through the same merge as every other layer, so a
    # profile that sets four keys leaves the rest adaptive, and a later fix to
    # the adaptive sizing reaches lean too.
    #
    # Values are ABSOLUTE, not caps. A profile key replaces the adaptive value
    # outright, which is what `lean` needs: on a 64 GB runner it must still
    # produce a small heap, and an absolute does that. Cap/floor semantics
    # ("adaptive, but no more than X") would be a separate key shape and can be
    # added later without breaking absolutes -- doing it the other way round
    # could not.
    #
    # `new_size_mb: None` means "omit the flag". That is not "no young
    # generation size": the image's setenv.sh then decides (LDM-#2711).
    TUNING_PROFILES: ClassVar[dict] = {
        "lean": {
            # Optimized for 7GB GitHub Runners (2GB heap)
            "heap_min_mb": 1536,
            "heap_max_mb": 2048,
            "metaspace": "512m",
            # LDM-#2711: explicit, NOT None. Omitting the flag left the
            # liferay/dxp image's own `-XX:NewSize=1536m -XX:MaxNewSize=1536m`
            # in force, which pinned the young generation at the whole
            # 1536 MB initial heap. Measured on 2026.q1.15-lts: the old
            # generation was 476 MB and 99.9% full straight after boot, with
            # no room to grow. 675 is the adaptive path's own rule for a
            # 2 GB heap (a third, `max(512, ...)`); it gave 822 MB of old
            # generation, 58% used, with the same boot time and GC time.
            "new_size_mb": 675,
            # LDM-#2669: no `tiered_stop_at_level`. It cut the code cache to
            # 48 MB, and in CI (where lean is implicit) site initializers then
            # aborted silently after "CodeCache is full". Without it, ten
            # ldm-cx-samples boots ran clean and about three times faster.
            # `--jvm-tiered-stop-at-level true` still turns it on.
        },
    }

    # Config keys, in the LDM-#1449 cascade, mapped to the internal setting they
    # override. Names follow the existing style (`db_max_active`,
    # `elasticsearch_heap_size`).
    _TUNING_CONFIG_KEYS: ClassVar[dict] = {
        "jvm_heap_min": "heap_min_mb",
        "jvm_heap_max": "heap_max_mb",
        "jvm_metaspace": "metaspace",
        "jvm_new_size": "new_size_mb",
        "jvm_tiered_stop_at_level": "tiered_stop_at_level",
    }

    @classmethod
    def cli_tuning_flags(cls, args):
        """The `--jvm-*` tuning flags given on this command line (LDM-#2670).

        Returns their config keys in cascade order. Argparse leaves an unpassed
        flag as None; anything that is not a scalar (a test double's Mock) is
        treated as not passed, the same rule `_tuning_value` applies.
        """
        return [
            key
            for key in cls._TUNING_CONFIG_KEYS
            if isinstance(getattr(args, key, None), (str, int, bool))
        ]

    def get_default_jvm_args(self, target_name=None):
        """Calculates recommended JVM arguments based on available host and Docker RAM.

        LDM-#1449: the calculation now produces a settings mapping which the
        cascade layers over, rather than a string assembled in one place. The
        rendered output is unchanged -- `test_tuning_cascade.py` pins it
        byte-for-byte across memory tiers, platforms and `--lean`, because
        `--lean` is applied implicitly whenever GITHUB_ACTIONS=true and a change
        there would silently alter what CI runs.
        """
        return self._render_jvm_args(self._resolve_tuning(target_name))

    def _resolve_tuning(self, target_name=None, origins_out=None):
        """Merges the tuning layers, most specific last (LDM-#1449).

            adaptive calculation   base, unchanged behaviour
            profile                --lean / TUNING_PROFILES
            /etc/ldmrc             per-machine    ) both via the defaults
            ~/.ldmrc               per-user       ) cascade
            project meta           per-project
            CLI flag               most specific

        An unset key keeps the adaptive value. That single property is what
        separates this from `--jvm-args`, which replaces everything.
        """
        settings = self._adaptive_tuning(target_name)
        # LDM-#1458: record which layer supplied each value. A five-layer
        # cascade means a value can change because of a file the user is not
        # looking at; without attribution, "why is my heap this size?" means
        # reading three config files and knowing the adaptive tiers. Same
        # reasoning as LDM-#1351, which made `ldm info` report the names
        # actually applied rather than the ones requested.
        origins = dict.fromkeys(settings, "calculated")

        # LDM-385: 'Lean' profile for CI or low-memory environments.
        is_lean = (
            getattr(self.manager.args, "lean", False)
            or os.getenv("GITHUB_ACTIONS") == "true"
        )
        if is_lean:
            profile = self.TUNING_PROFILES["lean"]
            settings.update(profile)
            origins.update(dict.fromkeys(profile, "profile (lean)"))

        defaults = getattr(self.manager, "defaults", None)
        meta = getattr(self.manager, "meta", None) or {}
        for config_key, setting in self._TUNING_CONFIG_KEYS.items():
            value = None
            if defaults is not None:
                value = self._tuning_value(config_key, defaults.get(config_key))
                if value is not None:
                    origins[setting] = "ldm config"
            if isinstance(meta, dict):
                from_meta = self._tuning_value(config_key, meta.get(config_key))
                if from_meta is not None:
                    value = from_meta
                    origins[setting] = "project meta"
            cli_value = self._tuning_value(
                config_key, getattr(self.manager.args, config_key, None)
            )
            if cli_value is not None:
                value = cli_value
                origins[setting] = "command line"
            if value is not None:
                settings[setting] = value

        if origins_out is not None:
            origins_out.update(origins)
        return settings

    # Sizes accept a bare number of megabytes or a JVM-style suffix, matching
    # what a user would write in `-Xmx`.
    _SIZE_RE = re.compile(r"^\d+[kKmMgG]?$")

    @classmethod
    def _tuning_value(cls, config_key, raw):
        """Validates one configured tuning value, or returns None (LDM-#1449).

        Two jobs, both protecting the adaptive calculation:

        1. **Reject non-scalars.** Config values arrive from YAML, JSON or
           argparse and are always scalars. Anything else -- most often a test
           double whose `.get()` returns a Mock rather than None -- means "not
           configured". Without this a Mock renders as `-Xmx1m` and the adaptive
           sizing is silently discarded.

        2. **Reject values that cannot mean what the setting needs.** A bad
           value must not reach the renderer: `int("huge")` raises
           `ValueError: invalid literal for int()` at container start, naming
           neither the setting nor the layer it came from. Warn, ignore it, and
           keep the adaptive value -- a project that starts on sane defaults is
           better than one that will not start at all.
        """
        if raw is None:
            return None
        if config_key == "jvm_tiered_stop_at_level":
            return cls._tuning_flag(config_key, raw)
        return cls._tuning_size(config_key, raw)

    @staticmethod
    def _tuning_flag(config_key, raw):
        """A boolean tuning setting."""
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
            return raw.strip().lower() == "true"
        if isinstance(raw, int):
            return bool(raw)
        UI.warning(
            f"Ignoring '{config_key}={raw}': expected true or false (LDM-#1449)."
        )
        return None

    @classmethod
    def _tuning_size(cls, config_key, raw):
        """A size setting, normalised to megabytes where the renderer needs it.

        `jvm_metaspace` is rendered verbatim into `-XX:MetaspaceSize`, which
        accepts a JVM suffix. The heap and new-size settings are rendered as
        `...m`, so a suffixed value must be normalised here -- otherwise
        `int("8g")` raises at container start.
        """
        if isinstance(raw, bool):
            UI.warning(f"Ignoring '{config_key}={raw}': expected a size.")
            return None

        text = str(raw).strip()
        if not cls._SIZE_RE.match(text):
            UI.warning(
                f"Ignoring '{config_key}={raw}': expected a size such as 2048, "
                "512m or 8g. Keeping the value LDM calculated (LDM-#1449)."
            )
            return None

        if config_key == "jvm_metaspace":
            return text

        unit = text[-1].lower()
        if unit.isdigit():
            return int(text)
        number = int(text[:-1])
        multipliers = {"g": 1024, "m": 1, "k": 0}
        if unit == "k":
            return max(1, number // 1024)
        return number * multipliers[unit]

    @staticmethod
    def _render_jvm_args(settings):
        """Renders the settings mapping into the JVM argument string.

        Flag order is load-bearing only in that it must not change: the
        byte-identical assertions in test_tuning_cascade.py compare against
        output captured before this refactor.
        """
        parts = [
            f"-Xms{int(settings['heap_min_mb'])}m",
            f"-Xmx{int(settings['heap_max_mb'])}m",
            f"-XX:MaxMetaspaceSize={settings['metaspace']}",
            f"-XX:MetaspaceSize={settings['metaspace']}",
        ]
        new_size = settings.get("new_size_mb")
        if new_size is not None:
            parts.append(f"-XX:NewSize={int(new_size)}m")
            parts.append(f"-XX:MaxNewSize={int(new_size)}m")
        if settings.get("tiered_stop_at_level"):
            parts.append("-XX:TieredStopAtLevel=1")
        return " ".join(parts)

    def docker_allocation(self, target_name=None):
        """What the heap is sized from: Docker's CPUs and memory, and the host's.

        LDM-#2172: extracted from `_adaptive_tuning` so the boot record
        (`startup-status.json`, `--benchmark`) can report the very figures the
        sizing used. A 9m57s boot on a 7.6 GB Windows host was attributed to
        search mode because the timing was recorded without the allocation
        (LDM-#2164); a second reading taken elsewhere could disagree with the
        one that sized the heap.

        `sizing_memory_bytes` is min(host, Docker), or the host's when Docker
        reports nothing.
        """
        docker_mem = 0
        cpus = None
        try:
            # LDM-#1133: sizing must reflect the RAM of whichever daemon
            # will actually run the container -- a remote target's host
            # can have wildly different available memory than the
            # orchestrating machine's local Docker Desktop/Colima VM.
            target_name = getattr(self.manager, "target", None) or target_name
            from ldm_core.docker_service import DockerService

            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

            # We use self.manager.run_command from the base mixin
            docker_info_raw = self.manager.run_command(
                [*docker_prefix, "info", "--format", "{{json .}}"], check=False
            )
            if docker_info_raw:
                info = json.loads(docker_info_raw)
                docker_mem = info.get("MemTotal", 0)
                cpus = info.get("NCPU")
        except Exception:
            pass

        # Get host physical memory
        host_mem = self.get_physical_host_memory_bytes()

        # Effective memory is the minimum of both (or host_mem if docker_mem is zero/invalid)
        if docker_mem > 0:
            mem_bytes = min(host_mem, docker_mem)
        else:
            mem_bytes = host_mem
        return {
            "docker_cpus": cpus,
            "docker_memory_bytes": docker_mem or None,
            "host_memory_bytes": host_mem,
            "sizing_memory_bytes": mem_bytes,
        }

    def _adaptive_tuning(self, target_name=None):
        """The unchanged adaptive calculation, as a settings mapping."""
        try:
            mem_bytes = self.docker_allocation(target_name)["sizing_memory_bytes"]

            mem_gb = mem_bytes / (1024**3)

            max_heap_gb, min_heap_gb, metaspace = heap_tier(mem_gb)

            new_size_mb = max(512, math.floor((max_heap_gb * 1024) * 0.33))

            # LDM-#1464: `-XX:TieredStopAtLevel=1` is no longer applied by
            # default on macOS/Windows.
            #
            # It was added on the stated grounds that it "speeds up bundle
            # resolution significantly". Measured over five full starts per arm
            # on macOS 26.6.2 / Colima with 2026.q1.7-lts, that benefit is not
            # reproducible -- warm median time-to-ready was **130.5s either
            # way**, with identical means and identical spread (129-135s).
            #
            # The cost is real and was measured in LDM-#1448: the flag drops the
            # JVM's ergonomic ReservedCodeCacheSize from 240 MB to **48 MB**,
            # the figure Liferay's tuning guidance calls out as harmful. The
            # reindex path (LDM-422/423) already had to undo the flag and raise
            # the cache to 512m to avoid VirtualMachineError -- a symptom of
            # this same cause.
            #
            # Capping at C1 is also a throughput trade that time-to-ready cannot
            # see, so the unmeasured cost points the same way as the measured
            # one.
            #
            # Anyone relying on the previous behaviour keeps it with a single
            # config key: `jvm_tiered_stop_at_level=true`, or
            # `--jvm-tiered-stop-at-level true` (LDM-#1449). `--lean` stopped
            # setting it in LDM-#2669.
            tiered = False

            return {
                "heap_min_mb": int(min_heap_gb * 1024),
                "heap_max_mb": int(max_heap_gb * 1024),
                "metaspace": metaspace,
                "new_size_mb": new_size_mb,
                "tiered_stop_at_level": tiered,
            }
        except Exception:
            # Unchanged fallback, as a mapping.
            return {
                "heap_min_mb": 4096,
                "heap_max_mb": 12288,
                "metaspace": "768m",
                "new_size_mb": None,
                "tiered_stop_at_level": True,
            }

    def _is_ssl_active(self, host_name, meta):
        """Determines if SSL/Proxy routing should be enabled for a project."""
        from ldm_core.hostnames import auto_ssl_default

        is_literal_localhost = host_name == "localhost"

        # Priority: 1. CLI Arg, 2. Meta 'ssl', 3. Meta 'use_ssl', 4. Default.
        # LDM-#2514: the default is True for custom domains only --
        # `localhost` and `*.localhost` stay HTTP unless SSL is asked for.
        ssl_arg = getattr(self.manager.args, "ssl", None)
        meta_ssl = meta.get("ssl", meta.get("use_ssl"))

        if ssl_arg is not None:
            active = ssl_arg
        elif meta_ssl is not None:
            active = str(meta_ssl).lower() == "true"
        else:
            active = auto_ssl_default(host_name)

        if is_literal_localhost:
            return False

        return active

    def _update_tunnel_env_file(self, project_name, meta, subdomain, share_domain):
        """Writes the sidecar's non-secret settings to the project's `.env`.

        LDM-#2505: never the token, and never a gateway. The token used to be
        written here in plain text, in a folder people zip, share and commit;
        it now reaches `docker compose` through the environment only (see
        `ShareService.export_sidecar_token`). `LFT_SERVER_URL` used to be
        written for every share, pinning the sidecar to one gateway with no
        region election or failover -- a pin, when asked for, is now emitted
        in the compose file for that run only. Lines an earlier LDM wrote for
        either are removed, and the token's removal is announced.
        """
        import re
        from pathlib import Path

        if not hasattr(self.manager, "detect_project_path"):
            return
        project_path = self.manager.detect_project_path(project_name)
        if not (project_path and isinstance(project_path, (str, Path))):
            return
        if share_domain:
            meta["share_domain"] = share_domain
            self.manager.write_meta(project_path, meta)

        env_file = Path(project_path) / ".env"
        env_content = env_file.read_text() if env_file.exists() else ""

        if "LFT_SUBDOMAIN=" in env_content:
            env_content = re.sub(
                r"LFT_SUBDOMAIN=.*",
                f"LFT_SUBDOMAIN={subdomain}",
                env_content,
            )
        else:
            env_content = env_content.rstrip() + f"\nLFT_SUBDOMAIN={subdomain}\n"

        env_content, token_lines = re.subn(
            r"^LFT_CLIENT_TOKEN=.*(?:\n|$)", "", env_content, flags=re.MULTILINE
        )
        env_content, pin_lines = re.subn(
            r"^LFT_SERVER_URL=.*(?:\n|$)", "", env_content, flags=re.MULTILINE
        )

        env_file.write_text(env_content.strip() + "\n")

        if token_lines:
            UI.info(
                f"Removed the plain-text LFT_CLIENT_TOKEN from {env_file}. The "
                "tunnel token is now read from your keyring and passed to the "
                "sidecar at start-up, never written to the project."
            )
        if pin_lines:
            UI.detail(
                f"Removed LFT_SERVER_URL from {env_file}: the sidecar is no "
                "longer pinned to one gateway unless you ask for one."
            )

    def write_docker_compose(  # noqa: C901, PLR0912, PLR0915
        self, paths, meta, liferay_env=None, target_context=None
    ):
        """Generates the docker-compose.yml file using the Builder Pattern.

        `target_context` (a `ldm_core.config.TargetContext`) is normally
        supplied by the caller -- the `run`/`init` pipeline resolves it once
        in `ProjectInitializationStage` and threads it through, exactly so
        this function doesn't re-resolve (and re-pin) a target independently
        of the rest of the command. Direct/legacy callers that don't have
        one yet get a correct resolution here too (see below), just without
        the pinning side effect -- that's the pipeline's job, not this
        function's.
        """
        # Ensure paths is a dictionary for subscripting
        if not isinstance(paths, dict):
            paths = self.manager.setup_paths(paths)

        from ldm_core.utils import refuse_reserved_project_name, sanitize_id

        original_name = meta.get("container_name") or paths["root"].name
        # LDM-#2457: backstop for any caller that reaches compose generation
        # without resolving the project through `detect_project_path`.
        refuse_reserved_project_name(original_name)
        project_name = sanitize_id(original_name)

        if original_name != project_name and getattr(
            self.manager.args, "verbose", False
        ):
            UI.detail(
                f"Project name '{original_name}' contains invalid characters for Docker. Using '{project_name}' for container names."
            )

        host_name = meta.get("host_name", "localhost")
        ssl_enabled = self._is_ssl_active(host_name, meta)

        # LDM-#1134/#1121/#1135: bind-mount sources must reference the
        # *remote* host's filesystem when a --node target is active, not
        # this host's -- otherwise Docker auto-creates them empty (and
        # root-owned) on the remote engine. `paths` is still used unchanged
        # everywhere else in the builders below (local filesystem reads);
        # `mount_paths` is the remote-mapped equivalent, used exclusively
        # for bind-mount source strings. See
        # docs/explanation/remote-node-architecture.md for why this goes
        # through the shared resolver rather than an ad-hoc lookup here.
        if target_context is None:
            from ldm_core.config import resolve_target_context

            target_context = resolve_target_context(
                explicit_target=getattr(self.manager, "target", None),
                meta=meta,
                project_root=paths["root"],
                pin=False,
            )

        if target_context.is_remote and not target_context.remote_root:
            UI.warning(
                f"Could not resolve the home directory on remote target "
                f"'{target_context.target.name}' -- bind mounts may point at the "
                "wrong host's paths. Check SSH connectivity."
            )

        mount_paths = {
            key: (target_context.map_path(value) if isinstance(value, Path) else value)
            for key, value in paths.items()
        }

        services = {}

        # Build individual services
        services["liferay"] = self._build_liferay_service(
            paths, meta, host_name, project_name, ssl_enabled, liferay_env, mount_paths
        )

        search_service = self._build_search_service(meta)
        if search_service:
            services["search"] = search_service

        db_service = self._build_db_service(meta, project_name)
        if db_service:
            db_service_name = f"{project_name}-db"
            services[db_service_name] = db_service
            # Add dependency from liferay to db
            services["liferay"]["depends_on"] = {
                db_service_name: {"condition": "service_healthy"}
            }

        # Append Microservices/Client Extensions
        ext_services = self._build_extensions_services(
            paths, meta, host_name, project_name, ssl_enabled, mount_paths
        )
        services.update(ext_services)

        custom_containers = meta.get("custom_containers")
        if not custom_containers:
            custom_containers = self.manager.defaults.get("custom_containers", [])
        elif isinstance(custom_containers, str):
            import json

            try:
                custom_containers = json.loads(custom_containers)
            except Exception:
                custom_containers = []

        if custom_containers:
            custom_services = self._build_custom_containers(
                custom_containers,
                host_name,
                project_name,
                ssl_enabled,
                meta,
                mount_paths,
            )
            services.update(custom_services)

        search_kibana_enabled = (
            str(
                meta.get(
                    "search_kibana_enabled",
                    getattr(self.manager.defaults, "global_defaults", {}).get(
                        "search_kibana_enabled", "false"
                    ),
                )
            ).lower()
            == "true"
        )
        if search_kibana_enabled:
            kibana_service = self._build_kibana_service(meta, project_name)
            if kibana_service:
                services["kibana"] = kibana_service

        ngrok_service = self._build_ngrok_service(host_name, meta)
        if ngrok_service:
            services["ngrok"] = ngrok_service

        lfr_tunnel_service = self._build_lfr_tunnel_service(paths, meta, project_name)
        if lfr_tunnel_service:
            services["lfr-tunnel"] = lfr_tunnel_service

        compose = {
            # LDM-#1307: set the Compose project name explicitly.
            #
            # Without this, Compose derives it from the working directory,
            # lowercasing and discarding anything outside [a-z0-9_-]. For a
            # directory with no ASCII alphanumerics at all -- "Żółć", "日本語",
            # any Cyrillic, Greek or Arabic name -- that derivation yields an
            # empty string and Compose refuses to run:
            #
            #     Error Details: project name must not be empty
            #
            # so the project could not start at all. `project_name` is the
            # sanitize_id() form already used for container names and volume
            # prefixes, so naming the project after it keeps every Docker-facing
            # identifier consistent, while the human-readable name stays in the
            # project metadata and directory. Docker never has to understand
            # the original; LDM does the translating.
            "name": project_name,
            "services": services,
            "networks": {"liferay-net": {"external": True}},
        }

        # LDM-#1928 / LDM-#1917: every routes subtree this compose is about to
        # mount must exist on the host first. Docker creates a missing
        # bind-mount source itself, as an empty root-owned directory -- the
        # same hazard the remote mapping above guards against, and precisely
        # what `migrate_layout` scaffolded before it was accidentally unwired.
        self._scaffold_routes_tree(services, paths, mount_paths)

        project_uuid = meta.get("uuid") if isinstance(meta, dict) else None
        self._inject_ldm_labels(services, project_name, project_uuid)

        # LDM-369: Add top-level volumes for Named Volumes (data/state)
        named_volumes: dict[str, dict] = {}
        for svc in services.values():
            for vol in svc.get("volumes", []):
                if ":" in vol:
                    parts = vol.split(":")
                    if len(parts) >= 2:
                        # Handle Windows drive letters (e.g., C:/path or C:\path)
                        if (
                            len(parts[0]) == 1
                            and parts[0].isalpha()
                            and (parts[1].startswith("/") or parts[1].startswith("\\"))
                        ):
                            host_side = parts[0] + ":" + parts[1]
                        else:
                            host_side = parts[0]
                    else:
                        host_side = vol

                    # If it doesn't look like a path, it's a named volume
                    if not (
                        host_side.startswith(".")
                        or host_side.startswith("/")
                        or "/" in host_side
                        or "\\" in host_side
                    ):
                        # Ensure the volume identifier contains no spaces
                        safe_vol_key = sanitize_id(host_side)
                        # LDM-424: Force explicit volume naming to prevent Docker from prefixing
                        # with the project name (which causes hydration mismatches).
                        #
                        # LDM-#1267: carry the same ownership labels the services
                        # get (see _inject_ldm_labels). Without them a volume is
                        # anonymous as to origin, so nothing can distinguish an
                        # abandoned LDM volume from a third-party one -- which is
                        # why `ldm prune` has no safe way to reclaim them (#1266).
                        named_volumes[safe_vol_key] = _named_volume_definition(
                            safe_vol_key, project_name, project_uuid
                        )

        if named_volumes:
            compose["volumes"] = named_volumes

        self._merge_archetype_overlay(meta, compose)

        self._inject_logging_limits(compose)

        from ldm_core.utils import safe_write_text

        safe_write_text(paths["compose"], dict_to_yaml(compose))

    def is_using_named_volumes(self):
        """Returns True if the current platform/configuration uses Docker Named Volumes for data/state."""
        # Current policy: Named Volumes are used on all platforms to prevent locking errors.
        return True

    def _resolve_liferay_image(self, meta):
        # LDM-381: Determine base image and sanitized tag
        tag = str(meta.get("tag") or "latest")
        is_portal = str(meta.get("portal", "false")).lower() == "true"

        # Explicit tag prefixes take precedence and are stripped
        if tag.startswith("dxp-"):
            is_portal = False
            tag = tag[4:]
        elif tag.startswith("portal-"):
            is_portal = True
            tag = tag[7:]

        # Heuristic: Is it a legacy portal update tag? (e.g. 7.4.13-u102)
        is_legacy_portal_u_tag = (
            "u" in tag and "." in tag and tag.index("u") > tag.rindex(".")
        )

        image = meta.get("image_tag")
        if not image:
            # LDM-381: Portal is deprecated, default to DXP
            if is_portal or is_legacy_portal_u_tag:
                image = f"liferay/portal:{tag}"
            else:
                image = f"liferay/dxp:{tag}"
        elif str(image).startswith("-"):
            # It's a suffix
            suffix = str(image)
            image_base = (
                "liferay/portal"
                if (is_portal or is_legacy_portal_u_tag)
                else "liferay/dxp"
            )
            image = f"{image_base}:{tag}{suffix}"
        return image

    def _resolve_target_mac(self, meta) -> str:
        """The MAC to pin, or "" to leave Docker's assignment alone.

        Only for remote targets: local runs validate today, as the
        compatibility matrix shows, and pinning there would change working
        behaviour for no benefit.

        Never inferred. `ip a` on these nodes shows `ens5` beside `docker0` and
        `br-*` -- all plausible, one correct -- and a wrong guess produces a
        healthy container, `License registered` in the log, and a portal that
        will not sign in. The configured value is the contract (LDM-#1752).
        """
        target_name = getattr(self.manager, "target", None) or (
            meta.get("target") if isinstance(meta, dict) else None
        )
        if not target_name or target_name == "local":
            return ""
        try:
            from ldm_core.config import load_targets

            node = load_targets().get(target_name)
        except Exception:
            return ""
        return (getattr(node, "mac_address", "") or "").strip() if node else ""

    def _build_liferay_service(  # noqa: C901, PLR0912, PLR0915
        self,
        paths,
        meta,
        host_name,
        project_name,
        ssl_enabled,
        base_env,
        mount_paths=None,
    ):
        """Constructs the primary Liferay service definition.

        LDM-#1134: `paths` is used for BOTH local filesystem reads (e.g.
        checking whether a custom ES config file already exists on this
        host) AND bind-mount source construction -- those must NOT be the
        same thing when a remote --node target is active, since the
        bind-mount source needs to be a path that exists on the *remote*
        host, not this one. `mount_paths` (defaults to `paths` for local
        targets/callers that don't pass it) is used exclusively for the
        bind-mount source strings below; `paths` continues to be used for
        every local filesystem check.
        """
        if mount_paths is None:
            mount_paths = paths
        tag = str(meta.get("tag") or "latest")
        scale = int(meta.get("scale_liferay", 1))
        port = meta.get("port", 8080)
        from ldm_core.utils import resolve_infrastructure_mode

        search_mode = resolve_infrastructure_mode(
            "search_mode", meta, self.manager.defaults
        )
        use_shared_search = search_mode == "shared"
        if use_shared_search:
            UI.detail("Utilizing Global Shared Infrastructure")

        jvm_opts = str(meta.get("jvm_args", ""))
        if "-Dfile.encoding" not in jvm_opts:
            jvm_opts += " -Dfile.encoding=UTF8"
        if "-Duser.timezone" not in jvm_opts:
            jvm_opts += " -Duser.timezone=GMT"

        mandatory_opens = [
            "java.base/java.lang=ALL-UNNAMED",
            "java.base/java.lang.invoke=ALL-UNNAMED",
            "java.base/java.lang.reflect=ALL-UNNAMED",
            "java.base/java.net=ALL-UNNAMED",
            "java.base/java.util=ALL-UNNAMED",
            "java.base/java.util.concurrent=ALL-UNNAMED",
            "java.base/java.text=ALL-UNNAMED",
            "java.base/java.time=ALL-UNNAMED",
            "java.base/sun.net.www.protocol.http=ALL-UNNAMED",
            "java.base/sun.net.www.protocol.https=ALL-UNNAMED",
            "java.base/sun.nio.ch=ALL-UNNAMED",
            "java.base/sun.security.action=ALL-UNNAMED",
            "java.base/sun.security.ssl=ALL-UNNAMED",
            "java.base/sun.security.util=ALL-UNNAMED",
            "java.base/sun.security.x509=ALL-UNNAMED",
            "java.base/sun.util.calendar=ALL-UNNAMED",
            "java.management/sun.management=ALL-UNNAMED",
            "java.rmi/sun.rmi.transport=ALL-UNNAMED",
            "jdk.management/com.sun.management.internal=ALL-UNNAMED",
            "jdk.zipfs/jdk.nio.zipfs=ALL-UNNAMED",
        ]
        for opt in mandatory_opens:
            flag = f"--add-opens={opt}"
            if flag not in jvm_opts:
                jvm_opts += f" {flag}"

        if "-Djdk.util.zip.disableZip64ExtraFieldValidation=true" not in jvm_opts:
            jvm_opts += " -Djdk.util.zip.disableZip64ExtraFieldValidation=true"

        # LDM-422/423: Self-Tuning JVM for Reindexing (Performance & Stability Win)
        # If a reindex is scheduled, we must scale up the compiler resources.
        reindex_active = str(meta.get("reindex_required", "false")).lower() == "true"
        if reindex_active:
            # 1. Disable TieredStopAtLevel (Enable C2 compiler for reindex performance)
            if "-XX:TieredStopAtLevel=1" in jvm_opts:
                jvm_opts = jvm_opts.replace("-XX:TieredStopAtLevel=1", "")

            # 2. Increase CodeCache (Prevent NoSuchMethodException/VirtualMachineError)
            if "-XX:ReservedCodeCacheSize" not in jvm_opts:
                jvm_opts += " -XX:ReservedCodeCacheSize=512m"
        # LDM-#2308: no `else` adding -XX:TieredStopAtLevel=1 on darwin/windows.
        # One sat here, after the tuning cascade had resolved, and LDM-#1464
        # removed the default only from `_adaptive_tuning`. Because the
        # cascade's output always carries -Xms, it re-added the flag on every
        # macOS and Windows build and `jvm_tiered_stop_at_level=false` did
        # nothing. The flag now comes only from `_render_jvm_args`.

        # LDM-369: JVM argument deduplication
        # We use a dictionary-style merge where the last flag wins for any duplicated key
        opt_map = {}
        for opt in jvm_opts.split(" "):
            if not opt:
                continue
            if opt.startswith("-D"):
                key = opt.split("=", 1)[0]
                opt_map[key] = opt
            elif opt.startswith("-Xm"):
                # Use 4 chars to distinguish -Xms and -Xmx
                key = opt[:4]
                opt_map[key] = opt
            elif opt.startswith("-XX:"):
                key = opt.split("=", 1)[0]
                opt_map[key] = opt
            else:
                opt_map[opt] = opt

        liferay_env = []
        # LDM-#1944: Liferay runs under Tomcat, and `catalina.sh` sets
        # `UMASK="0027"` unless the variable is already set:
        #
        #     if [ -z "$UMASK" ]; then
        #         UMASK="0027"
        #     fi
        #     umask $UMASK
        #
        # 0027 is 750 on directories and 640 on files, so every config tree
        # Liferay publishes under `routes/` was readable only by uid 1000. A
        # client extension runs as whatever uid its own image declares, so it
        # was refused with `Permission denied` on `routes/default/<ext-id>` --
        # the tree holding the OAuth2 credentials Liferay generates for it.
        # That is the whole of LDM-#1944; nothing in Liferay's own code sets a
        # mode (`Files.createDirectories` is called with an empty
        # `FileAttribute[]`), so the umask is the only input.
        #
        # 0022 gives 755/644. That is TIGHTER than the status quo, not looser:
        # `routes` is already reclaimed at chmod 777 pre-boot (`handlers/
        # base.py`), so the credentials are world-readable on the host today.
        #
        # Do not remove this as an unused variable -- it is read by
        # `catalina.sh`, not by LDM, so nothing in this repository references
        # it. The `[ -z "$UMASK" ]` guard above is what makes the override
        # work at all.
        liferay_env.append("UMASK=0022")
        liferay_env.append(f"LIFERAY_JVM_OPTS={' '.join(opt_map.values())}")
        liferay_env.append(
            "LIFERAY_LOG4J2_CONFIGURATION_FILE=/opt/liferay/osgi/log4j/portal-log4j-ext.xml"
        )

        if use_shared_search:
            liferay_env.extend(
                [
                    "LIFERAY_ELASTICSEARCH_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=true",
                    "LIFERAY_ELASTICSEARCH_PERIOD_SIDECAR_PERIOD_ENABLED=false",
                    "LIFERAY_ELASTICSEARCH_PERIOD_CONNECTION_PERIOD_URL=http://liferay-search-global:9200",
                    f"LIFERAY_ELASTICSEARCH_PERIOD_INDEX_PERIOD_NAME_PERIOD_PREFIX=ldm-{project_name}-",
                ]
            )
            self._write_shared_search_config(paths, meta, project_name)
        else:
            # Check if user has explicitly provided custom remote search configs
            is_es8 = self.manager.parse_version(meta.get("tag")) >= (2024, 1, 0)
            es_ver = "8" if is_es8 else "7"
            es_main_conf = (
                paths.get("configs", paths["root"] / "osgi" / "configs")
                / f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConfiguration.config"
            )
            has_custom_remote = es_main_conf.exists()

            if not has_custom_remote:
                # LDM-Sidecar: We must explicitly tell Liferay which ports to use for Sidecar
                # because LDM defaults to 9201 to avoid global search collisions.
                # We use portal-ext.properties to ensure these take precedence over .config files.
                es_port = int(meta.get("es_port", 9201))
                tcp_port = es_port + 100

                def get_es_props(ver):
                    base = f"module.framework.properties.com.liferay.portal.search.elasticsearch{ver}.configuration.ElasticsearchConfiguration"
                    return {
                        f"{base}.operationMode": "EMBEDDED",
                        f"{base}.sidecarHttpPort": str(es_port),
                        f"{base}.sidecarTransportTcpPort": str(tcp_port),
                        f"{base}.transportTcpPort": str(tcp_port),
                        f"{base}.sidecarNetworkHost": "0.0.0.0",  # nosec B104
                    }

                self.manager.config.update_portal_ext(paths, get_es_props(7))
                self.manager.config.update_portal_ext(paths, get_es_props(8))

                liferay_env.extend(
                    [
                        "LIFERAY_ELASTICSEARCH_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=false",
                        "LIFERAY_ELASTICSEARCH_PERIOD_SIDECAR_PERIOD_ENABLED=true",
                        "LIFERAY_ELASTICSEARCH_PERIOD_OPERATION_PERIOD_MODE=EMBEDDED",
                    ]
                )

            if "-Dliferay.auto.deploy.interval" not in jvm_opts:
                jvm_opts += " -Dliferay.auto.deploy.interval=5000"

        # LDM-422: Automatic Reindex on Startup
        if str(meta.get("reindex_required", "false")).lower() == "true":
            liferay_env.append("LIFERAY_INDEX_PERIOD_ON_PERIOD_STARTUP=true")
            liferay_env.append("LIFERAY_INDEX_PERIOD_ON_PERIOD_STARTUP_PERIOD_DELAY=30")

        # LDM-424: Inject Smart Store Implementation
        dl_store = meta.get("dl_store_impl")
        if dl_store:
            liferay_env.append(f"LIFERAY_DL_PERIOD_STORE_PERIOD_IMPL={dl_store}")

        custom_env_val = meta.get("custom_env", "{}")
        if isinstance(custom_env_val, dict):
            custom_env_dict = custom_env_val
        else:
            try:
                custom_env_dict = json.loads(custom_env_val or "{}")
            except Exception:
                custom_env_dict = {}
                if isinstance(custom_env_val, str) and custom_env_val:
                    for pair in custom_env_val.split(","):
                        if "=" in pair:
                            k, v = pair.split("=", 1)
                            custom_env_dict[k.strip()] = v.strip()

        has_jdbc_env = False
        for k, v in custom_env_dict.items():
            liferay_env.append(f"{k}={v}")
            if k.startswith("LIFERAY_JDBC_PERIOD_"):
                has_jdbc_env = True

        self._inject_liferay_extensions_routes(paths, meta, project_name, liferay_env)

        db_type, db_mode = self._inject_liferay_db_env(
            paths, meta, project_name, tag, has_jdbc_env, liferay_env
        )

        # LDM-#2279: `base_env` is the run pipeline's environment -- the
        # LDM-#2154 virtual host, `--upgrade-db`, LIFERAY_HOME. It was the seed
        # of this list until eba44451 (v2.7.2) started the list empty and left
        # the parameter unread, so none of it has reached a container since.
        # Merged here rather than seeded, so a key the composer or the user's
        # custom_env already set keeps that value and no key appears twice:
        # what Compose does with a repeated list key is not something to rely
        # on.
        own_keys = {entry.split("=", 1)[0] for entry in liferay_env}
        liferay_env[:0] = [
            entry
            for entry in (base_env or [])
            if entry.split("=", 1)[0] not in own_keys
        ]

        port_list = self._inject_liferay_share_env(
            paths, meta, host_name, project_name, ssl_enabled, port
        )
        self._sync_tomcat_remote_ip_valve(paths, ssl_enabled)

        image = self._resolve_liferay_image(meta)

        depends_on = []
        # LDM-#1511: one axis, one question. This used to consult both -- two
        # `db_type` values and one `db_mode` value -- because "who owns the
        # database" was split across them. `_build_db_service` emits the
        # per-project container in exactly one mode, so the dependency must be
        # declared in exactly that mode; anything else names a service the
        # compose file does not define.
        if db_mode == "isolated":
            depends_on.append(f"{project_name}-db")

        # 80/20 DESIGN: SELinux compatibility for Fedora/RHEL
        z_label = ":z" if platform.system().lower() == "linux" else ""

        service = {
            "image": image,
            "ports": port_list,
            "environment": liferay_env,
            # LDM-#2050: override the image's healthcheck, which declares a
            # working Liferay dead.
            #
            # `liferay/dxp` ships StartPeriod 10s, Interval 4s, no Retries --
            # so Docker's default of 3 applies, and TWELVE SECONDS of
            # unresponsiveness marks the container unhealthy. A portal that is
            # busy is not a portal that is dead: site initialisation blocks
            # request serving for longer than that routinely, and a reported
            # run was killed twenty seconds after logging
            # "addLayoutPageTemplates took 7156 ms" with no errors at all.
            # `depends_on: service_healthy` aborts on unhealthy, so compose
            # takes the stack down and blames Liferay.
            #
            # The test is the image's own, unchanged -- what "healthy" means
            # is Liferay's to define, not ours. Only the patience is ours.
            #
            # Both numbers are derived from choices LDM has already made
            # rather than picked to make a symptom stop:
            #
            #   start_period 600s -- `_wait_for_ready` (runtime/readiness.py)
            #       already treats 600s as the boot budget. A healthcheck that
            #       declares death at 22s contradicts the thing LDM itself
            #       waits for. During start_period a failure does not count
            #       toward retries and a success marks healthy IMMEDIATELY, so
            #       this costs a fast boot nothing -- it is not a timeout.
            #
            #   retries 10 -- the same value LDM already writes for the
            #       database healthcheck below. At the image's 4s interval
            #       that tolerates 40s of unresponsiveness, roughly five times
            #       the longest initialiser step observed.
            #
            # This does not extend how long a hung boot takes to surface:
            # `_wait_for_ready` still gives up at 600s and reports what the
            # logs said.
            "healthcheck": {
                "test": [
                    "CMD-SHELL",
                    'curl --cookie "/tmp/healthcheck" '
                    '--cookie-jar "/tmp/healthcheck" --fail --show-error '
                    '--silent "http://localhost:8080/c/portal/layout" '
                    "|| exit 1",
                ],
                "interval": "4s",
                "timeout": "60s",
                "start_period": "600s",
                "retries": 10,
            },
            # LDM-#2697: `ldm stop` and every other compose stop/down/restart
            # would otherwise SIGKILL Liferay after Docker's default 10 s,
            # which can tear the OSGi state (the mechanism of LDM-#2667).
            "stop_grace_period": f"{LIFERAY_STOP_GRACE_SECONDS}s",
            "labels": [
                f"com.liferay.ldm.project={project_name}",
                "com.liferay.ldm.managed=true",
            ],
            "volumes": [
                f"{mount_paths['deploy'].as_posix()}:/mnt/liferay/deploy{z_label}",
                f"{mount_paths['files'].as_posix()}:/mnt/liferay/files{z_label}",
                f"{mount_paths['scripts'].as_posix()}:/mnt/liferay/scripts{z_label}",
                # LDM-#1918: Liferay reads and WRITES its config trees under
                # /opt/liferay/routes. Measured with a deployed
                # oAuthApplicationHeadlessServer extension, Liferay produced
                # /opt/liferay/routes/default/dxp/com.liferay.lxc.dxp.main.domain
                # and three siblings -- inside the container, because this
                # mounted /workspace/routes, which Liferay never touches.
                #
                # It was /opt/liferay/routes until fe166799 (2026-05-18) removed
                # the mount; 5857d14f (2026-07-01) reinstated it at the wrong
                # path and added the test that pinned it there.
                f"{mount_paths.get('routes', mount_paths['root'] / 'routes').as_posix()}:/opt/liferay/routes{z_label}",
                f"{project_name}-data:/opt/liferay/data",
                f"{mount_paths['modules'].as_posix()}:/opt/liferay/osgi/modules{z_label}",
                # LDM-#1918: `osgi/marketplace` was mounted until the
                # stack.py -> composer.py refactor. Without this an .lpkg
                # dropped there is silently ignored.
                #
                # LDM-#1917: this comment used to claim marketplace "is created
                # in every project (handlers/base.py)". That has been FALSE
                # since `64c75e9f` unwired `migrate_layout`, which was the only
                # thing that created it. It is in neither `mount_dirs`
                # (`handlers/config.py`) nor `verify_runtime_environment`
                # (`handlers/base.py`); the sole creator left is a `mkdir -p`
                # run INSIDE a container, which does not run without a docker
                # binary, under --dry-run, or on Windows. So this mount can
                # still find no host directory and let Docker create one as
                # root -- do not rely on the directory existing.
                f"{mount_paths.get('marketplace', mount_paths['root'] / 'osgi' / 'marketplace').as_posix()}:/opt/liferay/osgi/marketplace{z_label}",
                # LDM-#1364: restored. `df59dea6` ("isolate configuration
                # volumes", v2.7.2) removed BOTH this and the osgi/modules
                # mount above; `57fd4b9f` brought modules back and this was
                # overlooked, so from v2.7.2 onwards nothing a user put in
                # <project>/osgi/configs ever reached Liferay.
                #
                # That was invisible because seven code paths still READ the
                # directory and change LDM's behaviour on what they find --
                # run.py even prints "Custom Elasticsearch OSGi configs
                # detected" and offers a choice, about a file the container
                # could not see. Confirmed by experiment: an
                # ElasticsearchConfiguration.config here had no effect and
                # Liferay started its embedded sidecar, while the identical
                # file placed where the container could read it connected to
                # the global cluster and indexed immediately.
                f"{mount_paths.get('configs', mount_paths['root'] / 'osgi' / 'configs').as_posix()}:/opt/liferay/osgi/configs{z_label}",
                f"{mount_paths['cx'].as_posix()}:/opt/liferay/osgi/client-extensions{z_label}",
                f"{mount_paths['portal_log4j'].as_posix()}:/opt/liferay/osgi/log4j{z_label}",
            ],
            "networks": ["liferay-net"],
        }

        # LDM-#1752: Liferay's licence binds to a MAC. On a remote node the
        # container takes a bridge-assigned address (02:42:...), validation
        # fails with "MAC address matching failed", and the portal serves the
        # Activation page rather than Sign In. Measured on node-a: pinning to
        # the host's own NIC address was the only difference between a failed
        # and a passed validation, same image, mounts, env and licence.
        #
        # BOTH forms are written. Measured together on Compose v5.2.0 / CLI
        # 29.7.2 against daemon 25.0.14 they coexist with no conflict, no
        # error and no deprecation warning -- but that is one toolchain, and a
        # version honouring only one of them would otherwise drop the MAC
        # silently. Neither key is trusted: `ExecutionStage` re-reads the MAC
        # from the running container and refuses on a mismatch, which is what
        # actually guarantees the outcome.
        mac = self._resolve_target_mac(meta)
        if mac:
            service["mac_address"] = mac
            service["networks"] = {"liferay-net": {"mac_address": mac}}

        if depends_on:
            service["depends_on"] = depends_on

        cpu_limit = meta.get("cpu_limit")
        mem_limit = meta.get("mem_limit")
        if cpu_limit or mem_limit:
            service["deploy"] = {"resources": {"limits": {}}}
            if cpu_limit:
                service["deploy"]["resources"]["limits"]["cpus"] = str(cpu_limit)
            if mem_limit:
                service["deploy"]["resources"]["limits"]["memory"] = (
                    str(mem_limit) + "M"
                )

        if scale == 1:
            liferay_container = sanitize_id(
                meta.get("liferay_container_name") or project_name
            )
            service["container_name"] = liferay_container

            # LDM-#2445: a stable hostname for host-locked Marketplace keys.
            # Docker otherwise uses the container ID, which changes on every
            # recreate. `ExecutionStage` confirms the running container has it.
            from ldm_core.runtime.container_hostname import configured

            container_hostname = configured(meta)
            if container_hostname:
                service["hostname"] = container_hostname

            # Host-mapped state if requested
            is_persist_osgi = str(meta.get("persist_osgi", "false")).lower() == "true"
            if is_persist_osgi:
                state_mapping = f"{mount_paths['state'].as_posix()}:/opt/liferay/osgi/state{z_label}"
            else:
                safe_volume_prefix = sanitize_id(liferay_container)
                state_mapping = f"{safe_volume_prefix}-state:/opt/liferay/osgi/state"

            service["volumes"].extend(
                [
                    state_mapping,
                    f"{mount_paths['logs'].as_posix()}:/opt/liferay/logs{z_label}",
                ]
            )
        else:
            from ldm_core.runtime.container_hostname import configured

            if configured(meta):
                UI.warning(
                    f"Container hostname '{configured(meta)}' is not applied: "
                    f"Liferay is scaled to {scale} and every replica would share "
                    "it (LDM-#2445)."
                )
            liferay_env.extend(
                [
                    "LIFERAY_CLUSTER_PERIOD_LINK_PERIOD_ENABLED=true",
                    "LIFERAY_LUCENE_PERIOD_REPLICATE_PERIOD_WRITE=true",
                ]
            )

        # LDM-#1568: routing exists ONLY for SSL projects, and every label below
        # is hardcoded to TLS (`tls=true`, `entrypoints=websecure`). A custom
        # domain without SSL therefore has no router at all -- the global proxy,
        # even when one happens to be running for another project, serves
        # nothing on this host name. That is why `resolve_access_url` above must
        # not consult the proxy's http port.
        #
        # This is the intended design, not a gap awaiting work: only SSL custom
        # domains are proxy-fronted, because a proxy is what makes SSL on a
        # custom domain possible at all. A non-SSL custom domain is served
        # directly on the project's own port, and stays that way. Adding an
        # `entrypoints=web` router here would move the canonical URL of every
        # existing non-SSL custom-host project from `host:port` to `host`,
        # require port 80, and pull Traefik onto boot paths that skip infra
        # entirely -- for no gain, since the direct port already works.
        #
        # LDM-#2514 is the deliberate exception, and only for `*.localhost`:
        # those names are new, so no existing project's URL moves, and the
        # point of a named local host is a port-free URL with its own cookie
        # scope. They get a plain-HTTP router on the `web` entrypoint. The
        # direct port is STILL published (`_inject_liferay_share_env` keys on
        # `not ssl_enabled`), so a proxy that could not bind port 80 leaves the
        # project reachable on `host:port`, which is what the URL resolver
        # then reports.
        from ldm_core.hostnames import routes_http_via_proxy

        if routes_http_via_proxy(host_name, ssl_enabled):
            traefik_id = f"{project_name}-main"
            service["labels"].extend(
                [
                    "traefik.enable=true",
                    "traefik.docker.network=liferay-net",
                    f"traefik.http.routers.{traefik_id}.rule=Host(`{host_name}`)",
                    f"traefik.http.routers.{traefik_id}.entrypoints=web",
                    f"traefik.http.services.{traefik_id}.loadbalancer.server.port=8080",
                ]
            )
        elif ssl_enabled:
            traefik_id = f"{project_name}-main"
            service["labels"].extend(
                [
                    "traefik.enable=true",
                    "traefik.docker.network=liferay-net",
                    f"traefik.http.routers.{traefik_id}.rule=Host(`{host_name}`)",
                    f"traefik.http.routers.{traefik_id}.tls=true",
                    f"traefik.http.routers.{traefik_id}.entrypoints=websecure",
                    f"traefik.http.routers.{traefik_id}.tls.domains[0].main={host_name}",
                    f"traefik.http.routers.{traefik_id}.tls.domains[0].sans=*.{host_name}",
                    f"traefik.http.services.{traefik_id}.loadbalancer.server.port=8080",
                ]
            )

        return service

    def _build_liferay_jvm_opts(self, meta):
        jvm_opts = str(meta.get("jvm_args", ""))
        if "-Dfile.encoding" not in jvm_opts:
            jvm_opts += " -Dfile.encoding=UTF8"
        if "-Duser.timezone" not in jvm_opts:
            jvm_opts += " -Duser.timezone=GMT"

        mandatory_opens = [
            "java.base/java.lang=ALL-UNNAMED",
            "java.base/java.lang.invoke=ALL-UNNAMED",
            "java.base/java.lang.reflect=ALL-UNNAMED",
            "java.base/java.net=ALL-UNNAMED",
            "java.base/java.util=ALL-UNNAMED",
            "java.base/java.util.concurrent=ALL-UNNAMED",
            "java.base/java.text=ALL-UNNAMED",
            "java.base/java.time=ALL-UNNAMED",
            "java.base/sun.net.www.protocol.http=ALL-UNNAMED",
            "java.base/sun.net.www.protocol.https=ALL-UNNAMED",
            "java.base/sun.nio.ch=ALL-UNNAMED",
            "java.base/sun.security.action=ALL-UNNAMED",
            "java.base/sun.security.ssl=ALL-UNNAMED",
            "java.base/sun.security.util=ALL-UNNAMED",
            "java.base/sun.security.x509=ALL-UNNAMED",
            "java.base/sun.util.calendar=ALL-UNNAMED",
            "java.management/sun.management=ALL-UNNAMED",
            "java.rmi/sun.rmi.transport=ALL-UNNAMED",
            "jdk.management/com.sun.management.internal=ALL-UNNAMED",
            "jdk.zipfs/jdk.nio.zipfs=ALL-UNNAMED",
        ]
        for opt in mandatory_opens:
            flag = f"--add-opens={opt}"
            if flag not in jvm_opts:
                jvm_opts += f" {flag}"

        return self._merge_jvm_opts(jvm_opts)

    def _merge_jvm_opts(self, jvm_opts):
        opt_map = {}
        for opt in jvm_opts.split(" "):
            if opt:
                if "=" in opt:
                    key = opt.split("=")[0]
                    opt_map[key] = opt
                else:
                    opt_map[opt] = opt

        return f"LIFERAY_JVM_OPTS={' '.join(opt_map.values())}"

    def _write_shared_search_config(self, paths, meta, project_name):
        """Writes the OSGi config that actually configures shared search (LDM-#1353).

        The `LIFERAY_ELASTICSEARCH*` environment variables above do **not**
        reach Liferay. `indexNamePrefix`, `productionModeEnabled` and the
        sidecar toggle are OSGi configuration on
        `com.liferay.portal.search.elasticsearch{N}.configuration.ElasticsearchConfiguration`
        -- confirmed from the metatype shipped in the image -- while `LIFERAY_*`
        variables map to *portal properties*, and `portal.properties` contains
        no `elasticsearch.*` key at all.

        Measured on a running project: with only the env vars set, Liferay
        started its embedded sidecar (`Sidecar Elasticsearch … started at
        127.0.0.1:9201`) and the global cluster stayed empty for 360s. The same
        values written here produced 18 `ldm-<project>-*` indices in
        `liferay-search-global` with no sidecar.

        The env vars are left in place deliberately: removing configuration
        that currently does nothing is tidying, not this fix, and it would
        inflate the diff.

        `indexNamePrefix` is written in the project's own case; Liferay
        lowercases it via `CompanyIdIndexNameBuilder.setIndexNamePrefix`
        (`StringUtil.trim` then `StringUtil.toLowerCase`), which is why the
        observed indices were `ldm-sharedidx-*` from a configured
        `ldm-SharedIdx-`.
        """
        from ldm_core.utils import safe_write_text, search_index_prefix

        is_es8 = self.manager.parse_version(meta.get("tag")) >= (2024, 1, 0)
        es_ver = "8" if is_es8 else "7"
        configs_dir = paths.get("configs") or (paths["root"] / "osgi" / "configs")
        target = (
            configs_dir
            / f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConfiguration.config"
        )

        # Only meaningful because #1364 restored the osgi/configs mount; before
        # that this directory never reached the container.
        try:
            configs_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - filesystem edge case
            UI.warning(f"Could not create {configs_dir}: {exc}")
            return

        contents = (
            'productionModeEnabled=B"true"\n'
            'networkHostAddresses=["http://liferay-search-global:9200"]\n'
            f'indexNamePrefix="{search_index_prefix(project_name)}"\n'
        )
        safe_write_text(target, contents)
        UI.debug(f"Wrote shared-search OSGi config: {target.name}")

    def _inject_liferay_search_env(
        self, meta, project_name, use_shared_search, liferay_env
    ):
        if use_shared_search:
            from ldm_core.utils import sanitize_id

            safe_project_name = sanitize_id(project_name)
            liferay_env.append(
                f"LIFERAY_ELASTICSEARCH7_PERIOD_INDEX_PERIOD_NAME_PERIOD_PREFIX=ldm_{safe_project_name}"
            )
            liferay_env.append(
                f"LIFERAY_ELASTICSEARCH8_PERIOD_INDEX_PERIOD_NAME_PERIOD_PREFIX=ldm_{safe_project_name}"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH7_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=true"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH8_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=true"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH7_PERIOD_NETWORK_PERIOD_HOST_PERIOD_ADDRESSES=liferay-search-global:9200"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH8_PERIOD_NETWORK_PERIOD_HOST_PERIOD_ADDRESSES=liferay-search-global:9200"
            )
        else:
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH7_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=true"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH8_PERIOD_PRODUCTION_PERIOD_MODE_PERIOD_ENABLED=true"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH7_PERIOD_NETWORK_PERIOD_HOST_PERIOD_ADDRESSES=search:9200"
            )
            liferay_env.append(
                "LIFERAY_ELASTICSEARCH8_PERIOD_NETWORK_PERIOD_HOST_PERIOD_ADDRESSES=search:9200"
            )

    def _inject_liferay_extensions_routes(self, paths, meta, project_name, liferay_env):
        extensions = []
        if self.manager and hasattr(self.manager, "workspace"):
            extensions = self.manager.workspace.scan_client_extensions(
                paths["root"],
                paths.get("cx"),
                paths.get("ce_dir"),
                host_name=meta.get("host_name"),
            )
        elif self.manager:
            from ldm_core.handlers.workspace import WorkspaceService

            cx_handler = WorkspaceService(self.manager)
            extensions = cx_handler.scan_client_extensions(
                paths["root"],
                paths.get("cx"),
                paths.get("ce_dir"),
                host_name=meta.get("host_name"),
            )

        for ext in extensions:
            if ext.get("deploy") and ext.get("is_service"):
                ext_id = ext.get("id")
                if ext_id:
                    svc_id = self.extension_service_id(project_name, ext_id)
                    ms_port = self._resolve_container_port(ext)
                    env_key = f"LIFERAY_ROUTES_CLIENT_EXTENSION_{ext_id.replace('-', '_').upper()}"
                    liferay_env.append(f"{env_key}=http://{svc_id}:{ms_port}")

    def _inject_liferay_db_env(
        self, paths, meta, project_name, tag, has_jdbc_env, liferay_env
    ):
        db_type = meta.get("db_type", "postgresql")
        baseline_default = "isolated"
        ldm_version = meta.get("ldm_version")
        if ldm_version and self.manager.parse_version(ldm_version) >= (2, 11, 75):
            baseline_default = "shared"

        if hasattr(self.manager, "defaults") and self.manager.defaults is not None:
            baseline_default = self.manager.defaults.get(
                "database_mode", baseline_default
            )

        from ldm_core.utils import LEGACY_EXTERNAL_DB_TYPE, resolve_database_config

        # LDM-#1359: the CLI override MUST be passed here. `_build_db_service`
        # passes it and this did not, so within one run the two functions
        # disagreed about the mode: `_build_db_service` saw "shared" and
        # correctly omitted the per-project database service, while this fell
        # through to "isolated" and both wrote the isolated JDBC URL and left
        # `depends_on: <project>-db` in place (see the depends_on guard below,
        # which keys off this same `db_mode`). The result was a compose file
        # referencing an undefined service -- `ldm run --database-mode shared`
        # failed at `docker compose config` for every project, capitalised or
        # not, which is why #1354 and #1357 were never reached.
        override = getattr(getattr(self.manager, "args", None), "database_mode", None)
        # LDM-#1511: engine and mode resolved as one pair. `hypersonic` implies
        # `embedded` and the legacy `db_type: "external"` implies `external`,
        # so a stored mode that contradicts the engine is migrated here rather
        # than silently producing a URL nothing can connect to.
        db_type, db_mode = resolve_database_config(
            meta, self.manager.defaults, override
        )

        # Warn only about a mode somebody actually CHOSE -- the CLI override or
        # a value persisted into this project's meta. Comparing against the
        # fully resolved `resolve_infrastructure_mode` result instead would
        # warn on the CONVENTION DEFAULT: `database_mode` defaults to
        # "isolated", so every Hypersonic project -- whose mode is `embedded`
        # by definition -- printed "mode 'isolated' does not apply" on every
        # single run, about a value the user never typed.
        chosen_mode = override or meta.get("database_mode")
        if chosen_mode and str(chosen_mode).strip().lower() != db_mode:
            requested_mode = str(chosen_mode).strip().lower()
            from ldm_core.ui import UI

            UI.warning(
                f"Database mode '{requested_mode}' does not apply to engine "
                f"'{meta.get('db_type') or db_type}'; using '{db_mode}' "
                "(LDM-#1511)."
            )

        if db_mode == "shared":
            from ldm_core.ui import UI

            UI.detail("Utilizing Global Shared Infrastructure")

        db_updates = {}
        if db_type == LEGACY_EXTERNAL_DB_TYPE:
            # Legacy read path (LDM-#1511 decision 2): the stored `jdbc_url`
            # did not name a scheme LDM recognises, so there is no engine to
            # resolve a driver or dialect from. Write what the user gave us,
            # exactly as the pre-#1511 external branch did.
            if not has_jdbc_env:
                db_updates = {
                    "jdbc.default.url": meta.get("jdbc_url", ""),
                    "jdbc.default.username": meta.get("jdbc_user", ""),
                    "jdbc.default.password": meta.get("jdbc_pass", ""),
                }
            liferay_env.append("LIFERAY_HSQL_PERIOD_ENABLED=false")
        elif db_type in ["mysql", "mariadb"]:
            from ldm_core.utils import resolve_dependency_version

            driver = (
                resolve_dependency_version(tag, "jdbc_driver_mysql")
                or "org.mariadb.jdbc.Driver"
            )
            # LDM-#1361: resolve the dialect the same way the driver and the
            # PostgreSQL branch already do. It was hardcoded to MariaDB103Dialect
            # while compatibility.json maps `jdbc_dialect_mysql` per tag range
            # and returns MySQL8Dialect for older ranges -- so an older tag was
            # given a dialect its mapping does not specify.
            dialect = (
                resolve_dependency_version(tag, "jdbc_dialect_mysql")
                or "org.hibernate.dialect.MariaDB103Dialect"
            )
            host = f"{project_name}-db"
            db_name = "lportal"
            if db_mode == "shared":
                # LDM-#1361: was hardcoded to `liferay-db-global`, i.e. this
                # MariaDB URL named the PostgreSQL container on port 3306 and
                # could never connect (LDM-#1357).
                from ldm_core.utils import shared_database_container

                host = shared_database_container(db_type)
                db_name = shared_database_name(project_name)

            url = (
                f"jdbc:mariadb://{host}:3306/{db_name}?"
                "characterEncoding=UTF-8"
                "&dontTrackOpenResources=true"
                "&holdResultsOpenOverStatementClose=true"
                "&serverTimezone=GMT"
                "&useFastDateParsing=false"
                "&useUnicode=true"
                "&useSSL=false"
                "&allowPublicKeyRetrieval=true"
                "&rewriteBatchedStatements=true"
                "&prepStmtCacheSize=1000"
                "&prepStmtCacheSqlLimit=2048"
                "&useLocalSessionState=true"
                "&useLocalTransactionState=true"
                "&permitMysqlScheme=true"
            )
            if not has_jdbc_env:
                db_updates = {
                    "jdbc.default.driverClassName": driver,
                    "jdbc.default.url": url,
                    "jdbc.default.username": "lportal",
                    "jdbc.default.password": "test",  # nosec B105
                    "hibernate.dialect": dialect,
                }
            liferay_env.append("LIFERAY_HSQL_PERIOD_ENABLED=false")
        elif db_type == "postgresql":
            from ldm_core.utils import resolve_dependency_version

            driver = (
                resolve_dependency_version(tag, "jdbc_driver_postgresql")
                or "org.postgresql.Driver"
            )
            url = f"jdbc:postgresql://{project_name}-db:5432/lportal"
            if db_mode == "shared":
                from ldm_core.utils import shared_database_container

                db_name = shared_database_name(project_name)
                url = f"jdbc:postgresql://{shared_database_container(db_type)}:5432/{db_name}"

            dialect = (
                resolve_dependency_version(tag, "jdbc_dialect_postgresql")
                or "org.hibernate.dialect.PostgreSQL10Dialect"
            )
            if not has_jdbc_env:
                db_updates = {
                    "jdbc.default.driverClassName": driver,
                    "jdbc.default.url": url,
                    "jdbc.default.username": "lportal",
                    "jdbc.default.password": "test",  # nosec B105
                    "hibernate.dialect": dialect,
                }
            liferay_env.append("LIFERAY_HSQL_PERIOD_ENABLED=false")

        if db_updates and db_mode == "external":
            # LDM-#1511: the coordinates are the user's, but the ENGINE is
            # still known -- so the driver and the per-tag dialect resolved
            # above still apply and are kept. Under the old model choosing
            # "external" discarded the engine, so `driverClassName` and
            # `hibernate.dialect` were never written for an external database
            # at all, and the care taken over the MySQL dialect in #1361 was
            # unavailable to an external MySQL.
            db_updates.update(
                {
                    "jdbc.default.url": meta.get("jdbc_url", ""),
                    "jdbc.default.username": meta.get("jdbc_user", ""),
                    "jdbc.default.password": meta.get("jdbc_pass", ""),
                }
            )

        if db_updates:
            # LDM-#1454: write the names Liferay actually reads.
            #
            # These were `jdbc.default.maxActive` / `minIdle` / `maxIdle`, which
            # are DBCP / Tomcat-JDBC names. Liferay uses HikariCP: verified by
            # extracting portal.properties from liferay/dxp:2026.q1.7-lts, where
            # the documented pool block is maximumPoolSize / minimumIdle /
            # connectionTimeout / idleTimeout / maxLifetime, and the three names
            # LDM wrote appear nowhere in all 12,085 lines.
            #
            # So the settings were accepted, written to portal-ext.properties,
            # and silently ignored -- every project ran on Liferay's built-in
            # defaults (maximumPoolSize=180, minimumIdle=10). Correcting the
            # names therefore gives these values effect for the FIRST time; the
            # figures below were chosen deliberately for a laptop running one
            # project, not inherited from keys nobody could have tested.
            #
            # `maxIdle` has no HikariCP equivalent -- Hikari has a single pool
            # size and governs idle connections with `idleTimeout` -- so
            # `db_max_idle` is superseded by `db_idle_timeout` and warned about
            # below rather than dropped, to avoid breaking an existing ~/.ldmrc.
            db_updates.update(self._hikari_pool_settings())
            self.manager.config.update_portal_ext(paths, db_updates)

        return db_type, db_mode

    def _hikari_pool_settings(self):
        """Connection-pool properties, under the names Liferay reads (LDM-#1454).

        Extracted from `_inject_liferay_db_env` rather than inlined: that method
        imports `UI` inside a conditional, which makes the name function-local,
        so an earlier reference raises UnboundLocalError. Keeping this separate
        also keeps that method under ruff's complexity limit.
        """
        db_max_active = "15"
        db_min_idle = "2"
        db_idle_timeout = "600000"

        defaults = getattr(self.manager, "defaults", None)
        if defaults is not None:
            db_max_active = defaults.get("db_max_active", "15")
            db_min_idle = defaults.get("db_min_idle", "2")
            db_idle_timeout = defaults.get("db_idle_timeout", "600000")

            # Superseded, not silently dropped: AGENTS.md forbids breaking an
            # existing ~/.ldmrc, but a setting that quietly stops working is the
            # defect this issue is about.
            if defaults.get("db_max_idle") is not None:
                UI.warning(
                    "'db_max_idle' no longer has an effect: Liferay uses "
                    "HikariCP, which has no maximum-idle setting. Use "
                    "'db_idle_timeout' (milliseconds) instead (LDM-#1454)."
                )

        return {
            "jdbc.default.maximumPoolSize": db_max_active,
            "jdbc.default.minimumIdle": db_min_idle,
            "jdbc.default.idleTimeout": db_idle_timeout,
        }

    def _inject_liferay_share_env(
        self, paths, meta, host_name, project_name, ssl_enabled, port
    ):
        is_share = (
            getattr(self.manager.args, "share", False) is True
            or str(meta.get("share", "false")).lower() == "true"
        )
        share_provider = (
            getattr(self.manager.args, "share_provider", None)
            or meta.get("share_provider")
            or "lfr-tunnel"
        )
        share_subdomain = (
            getattr(self.manager.args, "share_subdomain", None)
            or meta.get("share_subdomain")
            or project_name
        )

        share_host = None
        # LDM-#2503: a custom domain the project requests is the whole public
        # host. Taken from the project's own request rather than from a live
        # lookup: at compose time the tunnel is usually not up yet, and the
        # lookup's fallback cannot see the project's meta.
        custom_domain = (
            self.manager.share.project_custom_domain(meta)
            if is_share and share_provider == "lfr-tunnel"
            else None
        )
        if not isinstance(custom_domain, str):
            custom_domain = None
        if custom_domain:
            share_host = custom_domain
        elif is_share and share_provider in ["lfr-tunnel", "lfr-tunnel-docker"]:
            public_url = self.manager.share.resolve_public_tunnel_url(share_subdomain)
            if public_url:
                from urllib.parse import urlparse

                parsed = urlparse(public_url)
                share_host = parsed.netloc or parsed.path

        port_list = []
        if host_name == "localhost" or not ssl_enabled:
            bind_ip = self.manager.get_resolved_ip(host_name) or "127.0.0.1"
            port_list.append(f"{bind_ip}:{port}:8080")

        tunnel_managed_cors = getattr(
            self.manager.args, "tunnel_managed_cors", False
        ) or self.manager.config.get_global_config().get("tunnel_managed_cors", False)

        valid_hosts = f"localhost,127.0.0.1,{host_name},liferay"
        # LDM-#2747: an HTTP project's extensions reach Liferay by its
        # container name, so Liferay must accept it as a host. Without it the
        # request fails with "Invalid host name <container>" (measured).
        network_host = self.liferay_network_host(meta, project_name)
        if network_host and network_host not in valid_hosts.split(","):
            valid_hosts += f",{network_host}"
        if not tunnel_managed_cors:
            # LDM-#1077: dynamic, not hardcoded -- a self-hosted Liferay
            # Tunnel deployment (~/.ldmrc "tunnel_base_domains" override)
            # needs its own gateway domain(s) allow-listed here too, or
            # requests proxied through it get rejected by Liferay's own
            # virtual-host validation.
            for known_domain in self.manager.share.get_known_tunnel_base_domains():
                valid_hosts += f",*.{known_domain}"
            # LDM-#2503: a custom domain is on none of those, so Liferay's
            # virtual-host check would reject every request it proxies.
            if custom_domain:
                valid_hosts += f",{custom_domain}"

        # AICA#1283: the header keys alone are inert. Liferay honours a
        # forwarded header only when its `.enabled` flag is set, and all three
        # default to false -- so behind Traefik, which terminates TLS,
        # `portal.isSecure(request)` was false and OAuth redirect URIs were
        # registered as http:// for an https:// origin, breaking every browser
        # sign-in. The protocol key was also misspelt `proto` since #85; the
        # property is `web.server.forwarded.protocol.header`.
        forwarded_props = {
            "web.server.forwarded.host.header": "X-Forwarded-Host",
            "web.server.forwarded.port.header": "X-Forwarded-Port",
            "web.server.forwarded.protocol.header": "X-Forwarded-Proto",
            "web.server.forwarded.protocol.enabled": "true",
            "web.server.forwarded.port.enabled": "true",
            "virtual.hosts.valid.hosts": valid_hosts,
        }

        if not tunnel_managed_cors and share_host:
            forwarded_props.update(
                {
                    "web.server.host": share_host,
                    "web.server.https.port": "443",
                    "web.server.protocol": "https",
                }
            )
        elif not tunnel_managed_cors and ssl_enabled:
            forwarded_props.update(
                {
                    "web.server.host": host_name,
                    "web.server.https.port": "443",
                    "web.server.protocol": "https",
                }
            )
        else:
            forwarded_props.update(
                {
                    "web.server.host": "",
                    "web.server.https.port": "",
                    "web.server.protocol": "",
                }
            )

        kept_for_user = self.manager.config.update_portal_ext(paths, forwarded_props)
        # LDM-#2730: a key the portal-ext user section sets is left to it, so
        # with SSL or sharing on the project keeps its own value. Keeping it
        # silently would serve the wrong host through the proxy or tunnel.
        if (
            isinstance(kept_for_user, dict)
            and not tunnel_managed_cors
            and (share_host or ssl_enabled)
        ):
            reason = "sharing" if share_host else "SSL"
            for key in (
                "web.server.host",
                "web.server.protocol",
                "web.server.https.port",
            ):
                if key in kept_for_user:
                    wanted, kept = kept_for_user[key]
                    UI.warning(
                        f"portal-ext.properties: '{key}' is set to '{kept}' in the "
                        f"user section, but {reason} needs '{wanted}'. Keeping "
                        "the user section's value; change or remove it there "
                        "if the portal should use the other."
                    )
        return port_list

    def _sync_tomcat_remote_ip_valve(self, paths, ssl_enabled):
        """Make Tomcat take the scheme from Traefik's header on SSL (LDM-#2753).

        Traefik terminates TLS and forwards plain http to 8080. The
        `web.server.forwarded.*` properties above serve only where Liferay
        builds the portal URL itself; a redirect built from the raw
        `request.getRequestURL()` (the friendly URL servlet's) stayed
        `http://` because Tomcat never read `X-Forwarded-Proto`. A
        `RemoteIpValve` makes it read it.

        Written as the host's `context.xml.default`, which Tomcat loads for
        every context on top of that context's own file, rather than as
        `ROOT.xml`: a `ROOT.xml` in `files/` would replace the image's own
        one, and LDM would then be pinning a copy of image configuration
        across every tag it runs. The valve's default `internalProxies`
        trusts private addresses only, and on an SSL project 8080 is reached
        only over the Docker network.

        The file is LDM's only while it carries the marker line: a file
        without it is the user's, and is neither overwritten nor removed.
        With SSL off LDM removes its own copy, and the directories it left
        empty.
        """
        files_dir = paths.get("files")
        if not isinstance(files_dir, Path):
            return
        target = files_dir / TOMCAT_HOST_CONTEXT_DEFAULT
        try:
            existing = target.read_text(encoding="utf-8") if target.exists() else None
        except (OSError, UnicodeDecodeError):
            existing = ""  # unreadable: not provably LDM's, so leave it alone
        ours = existing is not None and TOMCAT_REMOTE_IP_VALVE_MARKER in existing
        dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"

        if ssl_enabled:
            if existing is None or (
                ours and existing != TOMCAT_REMOTE_IP_VALVE_CONTEXT
            ):
                from ldm_core.utils import safe_write_text

                try:
                    if not dry_run:
                        target.parent.mkdir(parents=True, exist_ok=True)
                    safe_write_text(target, TOMCAT_REMOTE_IP_VALVE_CONTEXT)
                except OSError as exc:
                    UI.warning(f"Could not write {target}: {exc}")
            elif not ours and "RemoteIpValve" not in existing:
                UI.warning(
                    f"{target} is your own file, so LDM did not add the "
                    "RemoteIpValve that SSL needs. Without it, redirects "
                    "Liferay builds from the request use http://."
                )
            return

        if not ours:
            return
        if dry_run:
            UI.detail(f"[DRY RUN] Would remove {target}")
            return
        try:
            target.unlink()
        except OSError as exc:
            UI.warning(f"Could not remove {target}: {exc}")
            return
        try:
            # The directories LDM created for it, innermost first, while empty.
            # `parents` ends at ".", which is files/ itself: never removed.
            for parent in list(TOMCAT_HOST_CONTEXT_DEFAULT.parents)[:-1]:
                (files_dir / parent).rmdir()
        except OSError:
            pass  # a directory still holding the user's files stays

    def _build_ngrok_service(self, host_name, meta):
        is_expose = (
            getattr(self.manager.args, "expose", False) is True
            or str(meta.get("expose", "false")).lower() == "true"
        )
        if is_expose:
            auth_token = self.manager.config.get_ngrok_auth_token()
            if auth_token:
                return {
                    "image": "ngrok/ngrok:latest",
                    "networks": ["liferay-net"],
                    "environment": [f"NGROK_AUTHTOKEN={auth_token}"],
                    "command": [
                        "http",
                        "https://proxy:443",
                        f"--host-header={host_name}",
                    ],
                }
            from ldm_core.ui import UI

            UI.warning("ngrok authtoken not found, ngrok service will not be started.")
        return None

    def _build_lfr_tunnel_service(self, paths, meta, project_name):
        is_share = (
            getattr(self.manager.args, "share", False) is True
            or str(meta.get("share", "false")).lower() == "true"
        )
        share_provider = (
            getattr(self.manager.args, "share_provider", None)
            or meta.get("share_provider")
            or "lfr-tunnel"
        )
        if is_share and share_provider == "lfr-tunnel-docker":
            token = self.manager.share._get_auth_token()
            if token:
                subdomain = (
                    getattr(self.manager.args, "share_subdomain", None)
                    or meta.get("share_subdomain")
                    or project_name
                )

                share_domain = getattr(
                    self.manager.args, "share_domain", None
                ) or meta.get("share_domain")
                if not share_domain:
                    _, share_domain = self.manager.share.resolve_share_config(meta)

                # LDM-#2505: the gateway the user asked for, if any. Unlike the
                # native client, the sidecar cannot run unpinned yet -- see
                # below.
                share_service = self.manager.share
                pinned_url = share_service.sidecar_gateway_pin()

                self._update_tunnel_env_file(
                    project_name, meta, subdomain, share_domain
                )
                # LDM-#2505: the token travels through this process's
                # environment to `docker compose`, never through a file.
                share_service.export_sidecar_token(token)

                share_inspector = (
                    getattr(self.manager.args, "share_inspector", False) is True
                    or str(meta.get("share_inspector", "false")).lower() == "true"
                )

                lfr_env = [
                    # Bare name: Compose takes the value from its own
                    # environment, so the token is in neither the compose file
                    # nor .env.
                    "LFT_CLIENT_TOKEN",
                    "LFT_TARGET_HOST=liferay",
                    f"LFT_CLIENT_SUBDOMAIN=${{LFT_SUBDOMAIN:-{subdomain}}}",
                    "LFT_PRESERVE_HOST=true",
                ]
                lfr_env.append("LFT_INSPECTOR_BIND=${LFT_INSPECTOR_BIND:-0.0.0.0}")

                image = (
                    getattr(self.manager.args, "share_image", None)
                    or meta.get("share_image")
                    or LFR_TUNNEL_IMAGE_LATEST
                )

                # The published image has no gateway of its own (its build
                # sets no DefaultServerURL), so a sidecar with no gateway
                # variable exits at startup with "No tunnel server
                # configured". It therefore always gets one: the gateway the
                # user pinned, else the one its share domain resolves to.
                # LDM-#2536: as LFT_CLIENT_BOOTSTRAP -- region election and
                # failover -- on an image known to be v1.52.12 or later, unless
                # the user pinned it; as LFT_CLIENT_SERVER otherwise. Known
                # means its tag, or for `:latest` the version `share start`
                # probed (LDM-#2542). Exactly one: the client refuses both.
                from ldm_core.handlers.share_sidecar import sidecar_gateway_env

                gateway_url = pinned_url or share_service.resolve_tunnel_gateway_url(
                    share_domain
                )
                lfr_env.append(
                    sidecar_gateway_env(
                        image, gateway_url, pinned=bool(pinned_url), meta=meta
                    )
                )
                # LDM-#2543: the project's own custom domain, which
                # project_custom_domain() returns only for an image known to
                # read it (v1.52.12+). The subdomain stays: the status lookup
                # finds the tunnel by it, as with the native -domain.
                sidecar_custom_domain = share_service.project_custom_domain(meta)
                if sidecar_custom_domain:
                    lfr_env.append(f"LFT_CLIENT_CUSTOM_DOMAIN={sidecar_custom_domain}")

                from ldm_core.utils import sanitize_id

                logs_dir = str(paths["root"] / "logs")
                tunnel_svc = {
                    "image": image,
                    "pull_policy": "always",
                    "container_name": sanitize_id(
                        meta.get("tunnel_container_name")
                        or f"{project_name}-lfr-tunnel"
                    ),
                    "networks": ["liferay-net"],
                    "environment": lfr_env,
                    "volumes": [f"{logs_dir}:/opt/liferay/logs"],
                    "entrypoint": [
                        "/bin/sh",
                        "-c",
                        f"./lfr-tunnel -ports {meta.get('share_ports', '8080')} 2>&1 | tee /opt/liferay/logs/lfr-tunnel.log",
                    ],
                    "deploy": {
                        "resources": {
                            "limits": {
                                "cpus": "0.10",
                                "memory": "50M",
                            },
                            "reservations": {
                                "cpus": "0.05",
                                "memory": "20M",
                            },
                        }
                    },
                    "depends_on": {"liferay": {"condition": "service_healthy"}},
                }
                if share_inspector:
                    tunnel_svc["ports"] = ["4040:4040"]
                return tunnel_svc
            from ldm_core.ui import UI

            UI.warning(
                "Liferay Tunnel token not found, lfr-tunnel service will not be started."
            )
        return None

    def _inject_ldm_labels(self, services, project_name, project_uuid=None):
        for _, svc_data in services.items():
            if "labels" not in svc_data:
                svc_data["labels"] = []

            if isinstance(svc_data["labels"], dict):
                svc_data["labels"] = [f"{k}={v}" for k, v in svc_data["labels"].items()]

            standard_labels = [
                f"com.liferay.ldm.project={project_name}",
                "com.liferay.ldm.managed=true",
            ]
            # LDM-#1395: see _named_volume_definition. Applied here rather than
            # at each individual builder because this is the one place that
            # sweeps every service.
            if project_uuid:
                standard_labels.append(f"com.liferay.ldm.project.uuid={project_uuid}")
            for label in standard_labels:
                if label not in svc_data["labels"]:
                    svc_data["labels"].append(label)

    def _merge_archetype_overlay(self, meta, compose):
        archetype_name = meta.get("archetype")
        if archetype_name:
            from ldm_core.constants import SCRIPT_DIR

            archetype_overlay_path = (
                SCRIPT_DIR
                / "ldm_core"
                / "resources"
                / "archetypes"
                / archetype_name
                / "compose-overlay.yml"
            )
            if archetype_overlay_path.exists():
                import yaml

                def deep_merge(dict1, dict2):
                    for key, val in dict2.items():
                        if isinstance(val, dict):
                            dict1[key] = deep_merge(dict1.get(key, {}), val)
                        elif isinstance(val, list):
                            dict1[key] = dict1.get(key, []) + val
                        else:
                            dict1[key] = val
                    return dict1

                try:
                    overlay_data = (
                        yaml.safe_load(
                            archetype_overlay_path.read_text(encoding="utf-8")
                        )
                        or {}
                    )
                    compose = deep_merge(compose, overlay_data)

                    if (
                        "liferay2" in compose["services"]
                        and "liferay" in compose["services"]
                    ):
                        compose["services"]["liferay2"]["image"] = compose["services"][
                            "liferay"
                        ]["image"]

                except Exception as e:
                    from ldm_core.ui import UI

                    # LDM-#1548: swallowing this emitted a compose file with
                    # the overlay missing entirely -- for the `clustered`
                    # archetype that means no `liferay2` service, so a
                    # two-node request booted a single-node stack and exited
                    # 0. The archetype the user asked for cannot be honoured,
                    # which is a validation error (1) under the contract in
                    # .agents/skills/ldm-architecture/SKILL.md -- the same
                    # bucket the #996 triage put "archetype not found" in --
                    # not an infrastructure failure.
                    UI.die(
                        f"Failed to merge archetype overlay: {e}",
                        tip=(
                            f"The '{archetype_name}' archetype overlay at "
                            f"{archetype_overlay_path} could not be applied."
                        ),
                        exit_code=1,
                    )

    def _inject_logging_limits(self, compose):
        max_size = "10m"
        max_file = "3"
        if hasattr(self.manager, "defaults") and self.manager.defaults is not None:
            max_size = self.manager.defaults.get("log_max_size", "10m")
            max_file = str(self.manager.defaults.get("log_max_file", "3"))

        logging_block = {
            "driver": "json-file",
            "options": {
                "max-size": max_size,
                "max-file": max_file,
            },
        }
        for svc_conf in compose.get("services", {}).values():
            if "logging" not in svc_conf:
                svc_conf["logging"] = logging_block

    def _build_search_service(self, meta):
        """Constructs the Sidecar Elasticsearch service if required."""
        # LDM-369: If sidecar is active, we do NOT want a separate search container.
        # Liferay will use its internal sidecar search inside the main container.
        return

    def _build_db_service(self, meta, project_name):
        """Constructs the Database service (MySQL/PostgreSQL) if required."""
        from ldm_core.utils import resolve_database_config

        # LDM-#1511: engine and mode resolved together, so the legacy
        # `db_type: "external"` spelling arrives here already migrated.
        db_type, db_mode = resolve_database_config(
            meta or {},
            self.manager.defaults,
            getattr(self.manager.args, "database_mode", None),
        )

        if db_mode != "isolated":
            if db_mode == "shared":
                UI.detail("Utilizing Global Shared Infrastructure")
            return None

        tag = str(meta.get("tag") or "latest")
        db_container = sanitize_id(
            meta.get("db_container_name") or f"{project_name}-db"
        )
        scale = int(meta.get("scale_db", 1))

        if db_type in ["postgresql", "postgres"]:
            pg_ver = resolve_dependency_version(tag, "postgresql") or "16"
            service = {
                "image": f"postgres:{pg_ver}",
                "command": [
                    "postgres",
                    "-c",
                    "shared_buffers=1024MB",
                    "-c",
                    "max_connections=200",
                ],
                "environment": {
                    "POSTGRES_PASSWORD": "test",  # nosec B105
                    "POSTGRES_USER": "lportal",
                    "POSTGRES_DB": "lportal",
                },
                "healthcheck": {
                    # LDM-#2307: `-d postgres`. With no -d, pg_isready asks for a
                    # database named after the user -- `lportal`, which does
                    # not exist until the image's init script creates it -- so
                    # every first boot logged `FATAL: database "lportal" does
                    # not exist`, and `ldm logs` told users to run `ldm
                    # hydrate`. The answer does not depend on the database.
                    "test": ["CMD-SHELL", "pg_isready -U lportal -d postgres"],
                    "interval": "10s",
                    "timeout": "5s",
                    "retries": 10,
                    "start_period": "60s",
                },
                "networks": ["liferay-net"],
                "volumes": [f"{db_container}-db-data:/var/lib/postgresql/data"],
                "labels": [f"com.liferay.ldm.project={project_name}"],
            }
            if scale == 1:
                service["container_name"] = db_container
            else:
                service["deploy"] = {"replicas": scale}
            return service
        if db_type in ["mysql", "mariadb"]:
            is_modern = False
            try:
                major_ver = int(tag.split(".", maxsplit=1)[0])
                if major_ver >= 2024:
                    is_modern = True
            except (ValueError, IndexError):
                pass

            target_mysql = resolve_dependency_version(tag, "mysql")
            target_mariadb = resolve_dependency_version(tag, "mariadb")

            auth_flags = []
            if db_type == "mysql":
                mysql_image_ver = (
                    target_mysql if target_mysql else ("8.4" if is_modern else "5.7")
                )
                try:
                    ver_parts = mysql_image_ver.split(".")
                    if (
                        len(ver_parts) >= 2
                        and int(ver_parts[0]) == 8
                        and int(ver_parts[1]) >= 4
                    ):
                        auth_flags = ["--mysql-native-password=ON"]
                    else:
                        auth_flags = [
                            "--default-authentication-plugin=mysql_native_password"
                        ]
                except ValueError:
                    auth_flags = [
                        "--default-authentication-plugin=mysql_native_password"
                    ]

            image = (
                f"mysql:{mysql_image_ver}"
                if db_type == "mysql"
                else (f"mariadb:{target_mariadb}" if target_mariadb else "mariadb:10.6")
            )
            service = {
                "image": image,
                "command": [
                    "mysqld",
                    "--character-set-server=utf8mb4",
                    "--collation-server=utf8mb4_unicode_ci",
                    "--character-set-filesystem=utf8mb4",
                    "--lower_case_table_names=1",
                    "--bind-address=0.0.0.0",
                    "--skip-name-resolve",
                    *auth_flags,
                ],
                "environment": {
                    "MYSQL_ROOT_PASSWORD": "test",  # nosec B105
                    "MYSQL_USER": "lportal",
                    "MYSQL_PASSWORD": "test",  # nosec B105
                    "MYSQL_DATABASE": "lportal",
                    "MYSQL_TCP_PORT": "3306",
                },
                "healthcheck": {
                    "test": [
                        "CMD",
                        "mysqladmin",
                        "ping",
                        "-h",
                        "127.0.0.1",
                        "-uroot",
                        "-ptest",
                    ],
                    "interval": "10s",
                    "timeout": "5s",
                    "retries": 10,
                    "start_period": "60s",
                },
                "networks": ["liferay-net"],
                "volumes": [f"{db_container}-db-data:/var/lib/mysql"],
                "labels": [f"com.liferay.ldm.project={project_name}"],
            }
            if scale == 1:
                service["container_name"] = db_container
            else:
                service["deploy"] = {"replicas": scale}
            return service
        return None

    @staticmethod
    def _http_healthcheck(url):
        """A healthcheck that GETs ``url`` with whatever the image has. LDM-#2591.

        It was ``curl -f`` alone, and a client-extension image need not ship
        curl -- the samples' ``node:22-slim`` has only ``node``. The check
        then failed on ``exec: "curl": executable file not found``, Docker
        marked the container unhealthy, and Traefik dropped its route, so on a
        custom-host or SSL project the extension answered 404.

        curl, then wget, then Node's ``fetch`` (Node 18+): a tool that is
        missing exits 127 and the next is tried. ``url`` is built by LDM from a
        port and a probe path, so it carries no shell metacharacters of its
        own, but it is quoted regardless.
        """
        import shlex

        quoted = shlex.quote(url)
        node_js = (
            f"fetch({url!r}).then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
        )
        return [
            "CMD-SHELL",
            f"curl -fsS -o /dev/null {quoted} 2>/dev/null"
            f" || wget -q -O /dev/null {quoted} 2>/dev/null"
            f" || node -e {shlex.quote(node_js)}",
        ]

    def _map_probe_to_healthcheck(self, probe, target_port):
        """Converts an LCP JSON probe definition to a Docker healthcheck.

        Recovered from `7711cff0` (LDM-#1918). `workspace/metadata.py` has never
        stopped parsing `readinessProbe`/`livenessProbe` into the extension's
        info; the consumer was lost in the stack.py -> composer.py refactor, so
        a declared probe has been silently discarded since.

        Note this is the SECOND time this function has gone missing --
        `7711cff0` is itself titled "restore missing healthcheck mapper". A
        parsed-but-unread field is the tell; see LDM-#1918.
        """
        interval = probe.get("interval", 30)
        timeout = probe.get("timeout", 10)
        retries = probe.get("retries", 3)
        start_period = probe.get("initialDelay", 60)

        test_cmd = self._http_healthcheck(f"http://localhost:{target_port}/")

        if probe.get("httpGet"):
            path = probe["httpGet"].get("path", "/")
            port = probe["httpGet"].get("port", target_port)
            test_cmd = self._http_healthcheck(f"http://localhost:{port}{path}")
        elif probe.get("tcpSocket"):
            port = probe["tcpSocket"].get("port", target_port)
            test_cmd = ["CMD-SHELL", f"nc -z localhost {port}"]
        elif probe.get("exec"):
            test_cmd = ["CMD", *probe["exec"].get("command", [])]

        return {
            "test": test_cmd,
            "interval": f"{interval}s",
            "timeout": f"{timeout}s",
            "retries": retries,
            "start_period": f"{start_period}s",
        }

    #: Where Liferay Cloud publishes DXP metadata, and therefore where a stock
    #: client-extension image looks for it -- the image sets
    #: LIFERAY_ROUTES_DXP to exactly this. LDM-#1911.
    LXC_DXP_METADATA_MOUNT = "/etc/liferay/lxc/dxp-metadata"
    # LDM-#1928: the extension's OWN init metadata -- where Liferay publishes
    # per-extension config, including the OAuth2 client credentials it
    # generates when it registers the extension's application. Real extensions
    # declare BOTH trees and read BOTH:
    #
    #     "LIFERAY_ROUTES_CLIENT_EXTENSION": "/etc/liferay/lxc/ext-init-metadata",
    #     "LIFERAY_ROUTES_DXP":              "/etc/liferay/lxc/dxp-metadata"
    #     "config.node.config.trees": ["${LIFERAY_ROUTES_CLIENT_EXTENSION}",
    #                                  "${LIFERAY_ROUTES_DXP}"]
    #
    # LDM forwarded the variable from LCP.json and mounted nothing at it, so
    # every extension was told to read a path that did not exist. Only the DXP
    # half was ever mounted.
    LXC_EXT_INIT_METADATA_MOUNT = "/etc/liferay/lxc/ext-init-metadata"

    # LDM-#1944: the project's virtual-instance tree, mounted at ONE path,
    # with the two trees above addressed as subdirectories of it.
    #
    # The two constants above are leaf mounts, and a leaf bind mount resolves
    # its source inode ONCE, at container-create time. When the host directory
    # is deleted and recreated -- which something does, between the mount being
    # established and Liferay publishing -- the container keeps the orphaned
    # inode and reads an empty directory forever, while the live one is
    # populated beside it. Measured on AICA's deployment: the extension held
    # inode 2013443 while the live directory was 2013444, and reproduced
    # against plain Docker with no Liferay involved.
    #
    # Anchoring here means the leaf is resolved INSIDE the container, on every
    # read, so it follows whatever the live directory is.
    #
    # `routes_root`'s docstring already recorded the asymmetry this removes --
    # "Liferay mounts the whole tree; every other container gets a subtree of
    # it". The Liferay container has never had this bug, because it mounts
    # above the level that gets replaced.
    #
    # `routes/default`, NOT `routes`. `default` is the virtual-instance id, and
    # mounting `routes` would expose every OTHER virtual instance's trees --
    # a separate decision, recorded deliberately in
    # `test_refactor_regressions.py::test_it_is_the_instance_subtree_not_the_whole_routes_directory`.
    # One level is enough: measured across four days on the deployment that
    # reported this, `default/` and `default/dxp/` both persisted while
    # `default/<projectName>/` was replaced, so `default` is not what goes.
    #
    # Isolation is knowingly traded away: every extension in a project can read
    # every other extension's OAuth2 credentials. Decided deliberately on
    # LDM-#1944 -- LDM is for demos, testbeds and experimentation, never
    # production. Do NOT re-narrow this to a per-extension mount to "fix" that;
    # doing so reintroduces this bug. Isolation needs a mechanism that does not
    # depend on a leaf bind mount surviving deletion.
    LXC_ROUTES_MOUNT = "/etc/liferay/lxc/routes"

    @staticmethod
    def extension_service_id(project_name, ext_id):
        """The compose service and container name of a microservice extension.

        Also its DNS name on ``liferay-net``, which is how Liferay reaches it:
        the routes variable uses it, and LDM-#2601 writes ``<this>:<port>``
        into a headless-server OAuth config, so the scanner and the composer
        must agree on it.
        """
        return f"{project_name}-{ext_id}"

    @classmethod
    def extension_service_host(cls, meta, root_dir, ext_id, ext_info):
        """``<project>-<id>:<port>``: the extension's address inside Docker."""
        from ldm_core.utils import sanitize_id

        project = sanitize_id(meta.get("container_name") or Path(root_dir).name)
        port = cls._resolve_container_port(ext_info)
        return f"{cls.extension_service_id(project, ext_id)}:{port}"

    @staticmethod
    def _resolve_container_port(ext):
        """The port INSIDE the extension's container, never None.

        LDM-#1996. This was a `next()` over a generator whose guard and whose
        yielded value were different keys:

            next(
                (p.get("port") for p in ext.get("ports", [])
                 if isinstance(p, dict) and p.get("external")),
                (ext.get("loadBalancer") or {}).get("targetPort", 8080),
            )

        A `ports` entry with `external` truthy and no `port` key satisfies the
        guard and yields **None**, and `next` returns that -- its default only
        applies when the generator is EMPTY, not when it produces a falsy value.
        So the port became None and the label became

            traefik.http.services.<svc>.loadbalancer.server.port=None

        Traefik cannot parse that, and a malformed `traefik.*` label makes it
        discard the **whole container's** configuration rather than that one
        label. The container then runs with correct-looking labels and no
        router, and its hostname returns 404 -- which is indistinguishable from
        every other cause of a 404 (see LDM-#1989).

        Same family as the bug this replaced: `dict.get`'s default not applying
        to a key that exists with value None (LDM-#1962). Both are "the default
        did not fire because the value was present and falsy".

        `targetPort: None` explicitly declared hits it the same way, which is
        why the fallback is applied at the end rather than inside either lookup.
        """
        for entry in ext.get("ports") or []:
            if isinstance(entry, dict) and entry.get("external") and entry.get("port"):
                return entry["port"]
        return (ext.get("loadBalancer") or {}).get("targetPort") or 8080

    def _apply_ext_runtime_options(self, service, ext, svc_id, ms_port, scale):
        """Healthcheck, replicas and memory limit for one extension service.

        LDM-#1918: the probe and the memory limit were dropped in the
        stack.py -> composer.py refactor while `workspace/metadata.py` carried
        on parsing `readinessProbe`, `livenessProbe` and `memory` into the
        extension's info. A parsed-but-unread field is the tell.

        Kept out of `_build_extensions_services` so restoring them does not
        push that function past its statement ceiling -- the alternative was
        another `noqa`, and silencing complexity warnings on a builder is how
        the refactor that lost these became hard to review in the first place.
        """
        probe = ext.get("readinessProbe") or ext.get("livenessProbe")
        if probe:
            service["healthcheck"] = self._map_probe_to_healthcheck(probe, ms_port)

        deploy: dict = {}
        if scale == 1:
            service["container_name"] = svc_id
        else:
            deploy["replicas"] = scale

        if ext.get("memory"):
            deploy["resources"] = {"limits": {"memory": f"{ext['memory']}m"}}
            # LDM-#2676: without this, Docker lets a container on a host with
            # swap use memory plus swap up to twice the limit, so a declared
            # 20 MB behaved like 40 MB. The declared value is the ceiling, as
            # on Liferay Cloud. Measured: MemorySwap then equals Memory.
            service["memswap_limit"] = f"{ext['memory']}m"

        if deploy:
            service["deploy"] = deploy

    @staticmethod
    def _volume_target(spec):
        """The container-side path of a compose volume entry.

        LDM-#1928: a short-form string is `source:target[:opts]`, and on Linux
        LDM appends an SELinux `:z`, so the target is the SECOND field and not
        simply whatever follows the last colon. Long-form entries are dicts.
        """
        if isinstance(spec, dict):
            return spec.get("target")
        parts = str(spec).split(":")
        return parts[1] if len(parts) > 1 else None

    @staticmethod
    def routes_root(mount_paths):
        """The host-side routes tree -- the shared config space.

        LDM-#1928: one expression, because it was written out byte-identically
        at each mount site and the two must never drift. Liferay mounts the
        whole tree; every other container gets a subtree of it.
        """
        return mount_paths.get("routes", mount_paths["root"] / "routes")

    def _scaffold_routes_tree(self, services, paths, mount_paths):
        """Create every routes subtree the generated compose is about to mount.

        Derived from the services that were just built, rather than from a
        second list of paths kept in step by hand -- a mount and its host
        directory cannot drift if one is read off the other.

        LDM-#1928 / LDM-#1917. Docker creates a missing bind-mount source
        itself, as an empty root-owned directory -- the same hazard the remote
        mapping above already guards against, and the reason `migrate_layout`
        scaffolded `routes/default/dxp` before it was accidentally unwired.

        Uses `paths` (local), never `mount_paths` (remote-mapped): creating a
        remote target's directory on this machine would be worse than not
        creating it. When the two differ the mount is remote and this is
        skipped -- tracked separately, since fixing it needs to happen over the
        connection, not here.
        """
        if not paths or mount_paths.get("root") != paths.get("root"):
            return
        from ldm_core.utils import safe_mkdir

        routes = self.routes_root(mount_paths)
        prefix = f"{routes.as_posix()}/"
        for service in services.values():
            for spec in service.get("volumes") or []:
                source = (
                    spec.get("source")
                    if isinstance(spec, dict)
                    else str(spec).split(":")[0]
                )
                if source and str(source).startswith(prefix):
                    safe_mkdir(Path(str(source)), parents=True, exist_ok=True)
            # LDM-#1944: with the extension mount anchored at the routes ROOT,
            # the loop above no longer reaches the per-extension subtrees --
            # the only source it sees is `routes` itself, which already exists.
            #
            # They still have to be created. An extension starting before
            # Liferay has published reads the tree immediately, and a path that
            # does not exist is a different failure from one that is empty:
            # `config.node` treats a missing tree as a configuration error
            # rather than an empty one. Before anchoring, these directories
            # existed because they WERE the mount sources.
            #
            # Derived from the environment for the same reason the loop above
            # is derived from the volumes: a container path and its host
            # directory cannot drift if one is read off the other.
            for entry in service.get("environment") or []:
                key, _, value = str(entry).partition("=")
                if not key.startswith("LIFERAY_ROUTES_"):
                    continue
                anchor = f"{self.LXC_ROUTES_MOUNT}/"
                if not value.startswith(anchor):
                    continue
                safe_mkdir(
                    routes.joinpath("default", *value[len(anchor) :].split("/")),
                    parents=True,
                    exist_ok=True,
                )

    @staticmethod
    def _announce_name_split(ext, ext_id, host_name):
        """LDM-#1984: one extension, two user-visible names, differing only by
        hyphens. Say which applies where, once, when they differ.

        The subdomain and the `/etc/hosts` entry are built from the LCP.json
        **id**; the routes directory is named from **projectName**. The id
        conventionally drops the hyphens the directory keeps, so the two look
        almost identical and nothing told anyone which was which.

        Requesting the wrong one gets a Traefik 404 -- no router matched -- and
        since LDM-#1973 the subdomain is the only way in, so there is no second
        path that might accidentally work. The two fail differently, which is
        worse rather than better: the hosts entry is written from the id too, so
        the stripped name resolves and 404s while the hyphenated name may not
        resolve at all.

        Observed cost: a consuming team hand-encoded the mapping for three
        sibling extensions, got one wrong, and read the resulting 404 as a proxy
        fault. Their repository carries BOTH conventions across those three,
        which is what a rule nobody can derive looks like.

        Extracted rather than inlined because the branch took
        `_build_extensions_services` back over its complexity limit, and that
        suppression was deliberately removed in LDM-#1973.
        """
        routes_dir_name = ext.get("project_name")
        if not routes_dir_name or routes_dir_name == ext_id:
            return
        UI.detail(
            f"Client extension '{ext_id}': reachable at {ext_id}.{host_name} "
            f"(from its LCP.json id). Its config tree is "
            f"routes/default/{routes_dir_name} (from projectName) -- the two "
            f"differ, and only the first is a hostname."
        )

    def _extension_routes_mounts(self, ext, ext_id, mount_paths):
        """The config-tree space a client extension can see: the whole tree.

        LDM-#1928 established that an extension needs TWO trees, not one --
        `default/dxp` (what Liferay publishes about ITSELF, which
        `lxcConfig.dxpMainDomain()` resolves) and `default/<projectName>` (what
        it publishes about THIS extension, including the OAuth2 credentials
        generated when it registers the extension's application). Before that,
        only the DXP half was ever mounted.

        LDM-#1944 replaced those two leaf mounts with one anchored at the
        routes root. See `LXC_ROUTES_MOUNT` for why; in short, a leaf bind
        mount cannot survive its source directory being deleted and recreated,
        and something recreates it between the mount being established and
        Liferay publishing.

        Two earlier decisions were subsumed rather than reverted, and both are
        worth keeping in view because each was a separate day's diagnosis:

        * The per-extension subtree is named from the extension's
          `projectName`, NOT its `LCP.json` id. Liferay resolves the directory
          from the `ext.lxc.liferay.com/projectName` ConfigMap label and calls
          `Files.createDirectories` on it
          (`RoutesPortalK8sConfigMapModifier`), and that label is fed from
          `projectName` in the extension's own
          `<name>.client-extension-config.json`. The two differ for
          essentially every extension -- the id drops the hyphens the
          directory keeps (`ecopulseheadlessauth` against
          `ecopulse-headless-auth`) -- and all 16 samples in `ldm-cx-samples`
          differ. That naming now lives in `_extension_routes_env`, because
          under the anchored mount it decides a path INSIDE the container
          rather than a mount source.

        * The container-side targets used to be derived from the extension's
          own declaration, with the constants as fallback (LDM-#1923 option
          4). That is now inverted: LDM sets them. See `_extension_routes_env`.

        NOT /opt/liferay/routes. That is correct for the Liferay container --
        it writes its config trees there -- but a client extension built on
        `liferay/node-runner` does `COPY . /opt/liferay`, so /opt/liferay/routes
        holds the APPLICATION'S OWN route handlers. Mounting over it shadows
        the app and the container will not start. Measured on a live
        deployment: 16 .cjs handlers sat there (LDM-#1911).
        """
        routes = self.routes_root(mount_paths)
        return [f"{(routes / 'default').as_posix()}:{self.LXC_ROUTES_MOUNT}"]

    def _extension_routes_env(self, ext, ext_id):
        """Where, INSIDE the container, each tree now lives.

        LDM-#1944. These override whatever the extension's own LCP.json
        declares, which is a deliberate reversal of the rule applied to every
        other variable here.

        LDM owns the mount layout, and the extension cannot know it. An
        extension declaring `/etc/liferay/lxc/ext-init-metadata` is describing
        Liferay Cloud's layout, where that path IS the tree; under the anchored
        mount nothing is mounted there, so honouring the declaration would
        point it at an empty path -- the exact failure this change exists to
        remove. Honouring it was right while the mount was a leaf, and is wrong
        now that it is not.

        The values still route through the SAME variables the extension reads,
        so nothing downstream needs to know. `application.json` interpolates
        them into `config.node.config.trees`, and the SDK resolves the trees
        from there rather than reading either path itself.
        """
        routes_name = ext.get("project_name") or ext_id
        anchor = self.LXC_ROUTES_MOUNT
        env = [f"LIFERAY_ROUTES_DXP={anchor}/dxp"]
        if routes_name:
            env.append(f"LIFERAY_ROUTES_CLIENT_EXTENSION={anchor}/{routes_name}")
        return env

    # LDM-#1973: this carried a complexity suppression for C901 and PLR0912.
    # Removing the host-port block took the branch count back under the
    # limit, so it was dropped -- a fair measure of how much of this
    # function was spent deciding a number nothing used.
    def _extension_bind_ip(self, meta, host_name):
        """Where a service extension's host port is published. LDM-#2581.

        The address Liferay's own port is published on, not every interface.
        `0.0.0.0` came over unchanged when LDM-#1985 restored this port, and
        it exposed the extensions -- which take object and workflow action
        calls and hold OAuth credentials -- to the whole network while the
        portal stayed on loopback. The port exists so a browser on this
        machine can reach the extension, and loopback serves that. An
        explicit `bind_ip` in the meta is the opt-in for remote access.
        """
        explicit = meta.get("bind_ip")
        if explicit:
            return explicit
        resolved = self.manager.get_resolved_ip(host_name)
        return resolved if isinstance(resolved, str) and resolved else "127.0.0.1"

    @staticmethod
    def liferay_network_host(meta, project_name):
        """The name a container on liferay-net reaches this project's Liferay by.

        Its container name, which is unique, unlike the `liferay` alias every
        project's Liferay carries on the shared network. None when Liferay is
        scaled, since its replicas then have no fixed name.
        """
        if int(meta.get("scale_liferay", 1)) != 1:
            return None
        return sanitize_id(meta.get("liferay_container_name") or project_name)

    def _extension_dxp_address_env(self, meta, project_name, ssl_enabled):
        """LDM-#2747: where an HTTP project's extensions reach Liferay."""
        network_host = self.liferay_network_host(meta, project_name)
        if ssl_enabled or not network_host:
            return []
        return [f"COM_LIFERAY_LXC_DXP_MAINDOMAIN={network_host}:8080"]

    def _build_extensions_services(
        self, paths, meta, host_name, project_name, ssl_enabled, mount_paths=None
    ):
        # LDM-#1134: see _build_liferay_service's docstring -- `paths` is
        # used for local filesystem scanning (scan_client_extensions must
        # read the actual extensions present on this host), `mount_paths`
        # is used exclusively for the `routes` bind-mount source below.
        if mount_paths is None:
            mount_paths = paths

        # 4. Append Microservices/Client Extensions
        services = {}
        extensions = []
        if self.manager and hasattr(self.manager, "workspace"):
            extensions = self.manager.workspace.scan_client_extensions(
                paths["root"],
                paths.get("cx"),
                paths.get("ce_dir"),
                host_name=meta.get("host_name"),
            )
        else:
            # Fallback for standalone/mock usage
            from ldm_core.handlers.workspace import WorkspaceService

            cx_handler = WorkspaceService(self.manager)
            extensions = cx_handler.scan_client_extensions(
                paths["root"],
                paths.get("cx"),
                paths.get("ce_dir"),
                host_name=meta.get("host_name"),
            )
        for ext in extensions:
            if ext.get("deploy") and ext.get("is_service"):
                ext_id = ext.get("id")
                svc_id = self.extension_service_id(project_name, ext_id)

                self._announce_name_split(ext, ext_id, host_name)
                ms_port = self._resolve_container_port(ext)
                scale = int(meta.get(f"scale_{ext_id}", 1))

                # LDM-#2676: the LCP id and source folder, so a container the
                # kernel killed for memory can be traced back to the LCP.json
                # that set its limit without rescanning the workspace.
                from ldm_core.runtime.extension_oom import extension_labels

                labels = [
                    "traefik.enable=true",
                    f"com.liferay.ldm.project={project_name}",
                    *extension_labels(ext_id, ext["path"]),
                ]
                services[svc_id] = {
                    # LDM-#2653: an image reference must be lowercase. A project
                    # named `LdaUpper` produced `LdaUpper-<ext>:latest`, which
                    # Docker refuses ("repository name must be lowercase"), so
                    # Liferay never started. The service, container and volume
                    # names may keep their case; Docker accepts those.
                    "image": f"{svc_id.lower()}:latest",
                    "build": {"context": Path(ext["path"]).as_posix()},
                    "pull_policy": "build",
                    # LDM-#2594: a crash at start-up is retried, a bounded
                    # number of times. Only this branch gets it: it is reached
                    # for `is_service` extensions alone, which excludes Jobs
                    # and static extensions (`cx_is_service`).
                    "restart": CX_SERVICE_RESTART_POLICY,
                    "networks": ["liferay-net"],
                    "labels": labels,
                    # LDM-#1918: lets the extension resolve the project's host
                    # name back to the Docker host, which is how it reaches
                    # Liferay when the project is served under a custom name.
                    "extra_hosts": [f"{host_name}:host-gateway"],
                    # LDM-#1911 / LDM-#1928: the two config-tree subtrees,
                    # each at the path the extension itself declares.
                    #
                    # NOT /opt/liferay/routes. That is correct for the Liferay
                    # container -- it writes its config trees there -- but a
                    # client extension built on liferay/node-runner does
                    # `COPY . /opt/liferay`, so /opt/liferay/routes is the
                    # APPLICATION'S OWN route handlers. Mounting over it
                    # shadows the app and the container will not start.
                    # Measured on a live deployment: 16 .cjs handlers sat there.
                    "volumes": self._extension_routes_mounts(ext, ext_id, mount_paths),
                    # LDM-#1928: the tree is written by Liferay at boot, so an
                    # extension that starts first reads an empty directory.
                    # Nothing gated these on Liferay -- the only depends_on in
                    # this file pointed the other way (liferay -> db) or was
                    # the tunnel's. `service_healthy` resolves against the
                    # liferay/dxp image's OWN HEALTHCHECK, which curls
                    # /c/portal/layout, so it means "serving pages", not merely
                    # "process started". Measured: compose honours an
                    # image-level healthcheck for this condition.
                    "depends_on": {"liferay": {"condition": "service_healthy"}},
                }

                # LDM-#1918: every client-extension container used to be told
                # the project's DXP domain directly. `lxcConfig.dxpMainDomain()`
                # in @liferay/client-extension SDKs resolves
                # `com.liferay.lxc.dxp.main.domain` from this, so losing it left
                # extensions unable to find Liferay at all -- which is what an
                # external team eventually reported (LDM-#1903).
                #
                # First, so anything the extension declares itself wins.
                env_list = [
                    f"LIFERAY_LXC_DXP_MAIN_DOMAIN={host_name}",
                    f"LIFERAY_LXC_DXP_DOMAINS={host_name}",
                ]
                # LDM-#2747: on an HTTP project the routes give `mainDomain`
                # as `localhost:8080` -- Tomcat's port, not the published one
                # (#2289) -- and `localhost` resolves to the Docker host
                # (extra_hosts above), where nothing is published on 8080 and
                # a 127.0.0.1-bound port is not reachable anyway. Liferay's
                # Spring Boot library then cannot fetch its client ID or JWKS
                # and the extension does not start (measured). Point it at
                # Liferay over the project network instead. This key, not
                # LIFERAY_LXC_DXP_MAIN_DOMAIN, is the one the library reads
                # (`${com.liferay.lxc.dxp.mainDomain}`), and Spring's
                # environment outranks the routes config tree. Token checks
                # use `com.liferay.lxc.dxp.domains`, which is left alone.
                # First, so an extension that sets it itself still wins.
                env_list[:0] = self._extension_dxp_address_env(
                    meta, project_name, ssl_enabled
                )
                env_vars = ext.get("env", {})
                env_list += [f"{k}={v}" for k, v in env_vars.items()]

                # LDM-#1944: AFTER the extension's own declarations, so LDM
                # wins on these two specifically.
                #
                # Every other variable here follows "the extension's own
                # declaration wins". These two are the exception because LDM
                # owns the mount layout and the extension cannot know it: an
                # extension declaring `/etc/liferay/lxc/ext-init-metadata` is
                # describing Liferay Cloud's layout, and under the anchored
                # mount nothing is mounted there. Honouring the declaration
                # would point it at an empty path, which is the failure this
                # change removes.
                env_list += self._extension_routes_env(ext, ext_id)

                # LDM-#1903: section 4 of docs/reference/configuration.md
                # documents service-specific targeting "including Client
                # Extensions" -- `SERVICEID_FOO=bar` on the host arriving as
                # `FOO=bar` in that service's container. The code implementing
                # it worked, but nothing ever called it with a `target_id`, so
                # the branch was unreachable and a client-extension container
                # received only what its own LCP.json declared.
                #
                # Targeted variables ONLY, deliberately -- not the global
                # passthrough pool that `get_host_passthrough_env` also
                # returns. A targeted variable names one service explicitly, so
                # delivering it surprises nobody. The global pool is implicit,
                # and injecting it into every client-extension container of
                # every existing project would be a behaviour change nobody
                # asked for -- and it carries whatever `LDM_*` values the
                # developer happens to have exported (LDM-#1910).
                #
                # Appended after the extension's own env so an explicitly
                # targeted value wins, matching how `_build_liferay_service`
                # appends `custom_env` last.
                if self.manager and hasattr(self.manager, "workspace"):
                    targeted = self.manager.workspace.get_service_targeted_env(
                        ext_id, paths
                    )
                    env_list.extend(f"{k}={v}" for k, v in targeted.items())
                # Fix Node.js microservice SSL issues against local mkcert Traefik proxy
                if not any(
                    e.startswith("NODE_TLS_REJECT_UNAUTHORIZED=") for e in env_list
                ):
                    env_list.append("NODE_TLS_REJECT_UNAUTHORIZED=0")

                services[svc_id]["environment"] = env_list

                self._apply_ext_runtime_options(
                    services[svc_id], ext, svc_id, ms_port, scale
                )

                traefik_svc_id = f"{svc_id}-svc"
                labels.extend(
                    [
                        "traefik.docker.network=liferay-net",
                        f"traefik.http.routers.{traefik_svc_id}.rule=Host(`{ext['id']}.{host_name}`)",
                        f"traefik.http.services.{traefik_svc_id}.loadbalancer.server.port={ms_port}",
                    ]
                )
                if ssl_enabled:
                    labels.append(f"traefik.http.routers.{traefik_svc_id}.tls=true")

                services[svc_id]["labels"] = labels

                # LDM-#1985: publish a host port, but ONLY when no proxy
                # will front this project, and WITHOUT the rewrite that used
                # to sit here.
                #
                # Two separate mistakes are being undone.
                #
                # LDM-#1969 was a collision -- two client extensions binding
                # the same host port. Its cause was the rewrite this block no
                # longer performs:
                #
                #     if safe_host_port in (80, 443):  safe_host_port += 10000
                #     elif safe_host_port == 8080:     safe_host_port = 28080
                #
                # 28080 is a CONSTANT, so it is not a per-project answer: the
                # first extension in EVERY project that resolves to 8080 lands
                # on it, and at most one client extension on the whole host
                # can ever bind it. Measured against two separate projects,
                # one extension each, both publishing `0.0.0.0:28080`. The
                # per-project deduplication in `_resolve_and_persist_cx_port`
                # cannot see this, because it runs upstream and the rewrite
                # discards its answer for anything landing on 8080.
                #
                # LDM-#1973 then removed the whole block, on the grounds that
                # an extension is reached through Traefik by subdomain so the
                # mapping was redundant. That is true only where a proxy
                # EXISTS, and `setup_infrastructure` returns without
                # provisioning one unless SSL is on (`handlers/infra.py`, the
                # `if not use_ssl: return` early exit). In a non-SSL project
                # the extension then carried routing labels with nothing
                # running to read them, and no port either -- unreachable from
                # the host. That is LDM-#1985.
                #
                # Note the condition below is the ORIGINAL one and is the
                # point: `not ssl_enabled` is precisely "no proxy will front
                # this", so the mapping appears exactly where it is the only
                # way in, and SSL projects continue to publish nothing and use
                # the subdomain.
                #
                # The port published is now the resolved, deduplicated one,
                # verbatim. Two extensions get 8080 and 8081 and keep them.
                if not ssl_enabled:
                    bind_ip = self._extension_bind_ip(meta, host_name)
                    # LDM-#1987: read the port off the EXTENSION, not off
                    # `meta`.
                    #
                    # `meta.get(f"port_{ext_id}")` was always None here, so
                    # every extension fell through to `ms_port` -- 8080 for any
                    # extension declaring no ports -- and two of them published
                    # the same host port. The second container then failed to
                    # bind, which is LDM-#1969.
                    #
                    # The cause is a dict-identity seam. `scan_client_extensions`
                    # takes no `meta` parameter at all; it reads its own copy
                    # from disk (`workspace/metadata.py`), and the resolver
                    # mutates and persists THAT. This function holds the
                    # pipeline's `project_meta`, which never receives the keys
                    # -- and `run.py` rewrites that dict wholesale before the
                    # composer runs, so they are not on disk to be re-read
                    # either.
                    #
                    # `_resolve_and_persist_cx_port` now returns the value and
                    # the scan attaches it as `host_port`, so nothing depends on
                    # two callers sharing a mutable dict.
                    #
                    # Every test in this area used to bracket that seam without
                    # crossing it: the composer tests hand-built a meta dict AND
                    # mocked the scan, so they asserted the composer honours a
                    # key the real pipeline never supplied.
                    resolved_port_str = ext.get("host_port") or meta.get(
                        f"port_{ext_id}"
                    )
                    safe_host_port = 8080
                    if resolved_port_str:
                        try:
                            safe_host_port = int(resolved_port_str)
                        except ValueError:
                            if ms_port is not None:
                                try:
                                    safe_host_port = int(str(ms_port))
                                except ValueError:
                                    pass
                    elif ms_port is not None:
                        try:
                            safe_host_port = int(str(ms_port))
                        except ValueError:
                            pass

                    services[svc_id]["ports"] = [
                        f"{bind_ip}:{safe_host_port}:{ms_port}"
                    ]
        return services

    def _build_kibana_service(self, meta, project_name):
        """Constructs an optional Kibana service for index debugging."""
        from ldm_core.utils import resolve_infrastructure_mode

        search_mode = resolve_infrastructure_mode(
            "search_mode", meta, self.manager.defaults
        )

        # Determine Elasticsearch URL based on mode
        # By default, Sidecar search runs within the Liferay container itself, but
        # shared search runs in the global search container.
        if search_mode == "shared":
            es_url = "http://liferay-search-global:9200"
        else:
            # Sidecar exposes on liferay container
            es_url = f"http://{project_name}-liferay:9200"

        # Try to resolve a matching Kibana version
        tag = str(meta.get("tag") or "latest")
        from ldm_core.utils import resolve_dependency_version

        kibana_ver = resolve_dependency_version(tag, "elasticsearch") or "8.11.1"

        return {
            "image": f"kibana:{kibana_ver}",
            "container_name": f"{project_name}-kibana",
            "ports": ["5601:5601"],
            "environment": [f"ELASTICSEARCH_HOSTS={es_url}"],
            "networks": ["liferay-net"],
            "labels": [
                f"com.liferay.ldm.project={project_name}",
                "com.liferay.ldm.managed=true",
            ],
        }

    def _apply_shared_project_context(self, service, volumes, host_name, mount_paths):
        """Give a custom service the same shared space as everything else.

        LDM-#1928: custom services are part of the project, so they get the
        routes subtree, the LXC domain variables, a route back to the host and
        the same wait for Liferay that client extensions get.

        The user's own declarations win in every one of the four. A custom
        container is an arbitrary third-party image: anything LDM adds must be
        additive and must never replace something configured deliberately.
        Mounting over an image's own files is LDM-#1911, and doing it to an
        image LDM knows nothing about would be worse.
        """
        if mount_paths:
            declared = {self._volume_target(v) for v in volumes}
            if self.LXC_DXP_METADATA_MOUNT not in declared:
                routes = self.routes_root(mount_paths)
                volumes.append(
                    f"{(routes / 'default' / 'dxp').as_posix()}"
                    f":{self.LXC_DXP_METADATA_MOUNT}"
                )
        if volumes:
            service["volumes"] = volumes

        existing_env = list(service.get("environment") or [])
        declared_env = {str(entry).split("=", 1)[0] for entry in existing_env}
        lxc_env = [
            f"{key}={host_name}"
            for key in ("LIFERAY_LXC_DXP_MAIN_DOMAIN", "LIFERAY_LXC_DXP_DOMAINS")
            if key not in declared_env
        ]
        if lxc_env:
            service["environment"] = lxc_env + existing_env

        service.setdefault("extra_hosts", [f"{host_name}:host-gateway"])
        # Only when the user has not expressed their own ordering -- a custom
        # service may deliberately not depend on Liferay at all.
        service.setdefault("depends_on", {"liferay": {"condition": "service_healthy"}})

    def _build_custom_containers(
        self,
        custom_containers,
        host_name,
        project_name,
        ssl_enabled,
        meta,
        mount_paths=None,
    ):
        from typing import Any

        services: dict[str, Any] = {}
        if not isinstance(custom_containers, list):
            return services

        for container in custom_containers:
            image = container.get("image")
            if not image:
                continue

            c_name = container.get("service_name")
            if not c_name:
                continue

            svc_id = f"{project_name}-{c_name}"
            scale = int(meta.get(f"scale_{c_name}", 1))

            service = {
                "image": image,
                "networks": ["liferay-net"],
                "labels": [f"com.liferay.ldm.project={project_name}"],
            }

            if scale == 1:
                service["container_name"] = svc_id
            else:
                service["deploy"] = {"replicas": scale}

            depends_on_list = container.get("depends_on", [])
            if depends_on_list:
                service["depends_on"] = {
                    dep: {"condition": "service_started"} for dep in depends_on_list
                }

            env_vars = container.get("environment", [])
            if env_vars:
                if isinstance(env_vars, dict):
                    service["environment"] = [f"{k}={v}" for k, v in env_vars.items()]
                elif isinstance(env_vars, list):
                    service["environment"] = env_vars

            ports = container.get("ports", [])
            if ports:
                service["ports"] = ports

            volumes = list(container.get("volumes", []) or [])
            self._apply_shared_project_context(service, volumes, host_name, mount_paths)

            subdomain = container.get("subdomain")
            if subdomain:
                service["labels"].append("traefik.enable=true")
                service["labels"].append("traefik.docker.network=liferay-net")
                traefik_svc_id = f"{svc_id}-svc"
                service["labels"].append(
                    f"traefik.http.routers.{traefik_svc_id}.rule=Host(`{subdomain}.{host_name}`)"
                )
                if ssl_enabled:
                    service["labels"].append(
                        f"traefik.http.routers.{traefik_svc_id}.tls=true"
                    )

            services[c_name] = service

        return services
