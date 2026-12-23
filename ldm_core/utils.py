import contextlib
import datetime
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

import requests

try:
    import keyring
except ImportError:
    keyring = None  # type: ignore[assignment]

from urllib.parse import urlparse

from ldm_core.constants import (
    ASCII_TRANSCODE_MAP,
    LEGACY_TAG_PATTERN,
    LIFERAY_RELEASES_JSON_URL,
    MAX_INACTIVE_TAG_CHECKS,
    NIGHTLY_TAG_PATTERN,
    RESERVED_COMPOSE_PROJECT_NAMES,
    SCRIPT_DIR,
    TAG_DISCOVERY_MAX_PAGES,
    TAG_PATTERN,
)
from ldm_core.ui import UI

# The legacy `7.4.13-uNNN` update line, the only family with a withdrawn tag
# ranking above its real newest release (LDM-#1649).
LEGACY_UPDATE_TAG_SUFFIX = re.compile(r"-u\d+$")

DOCKER_HUB_HOST = "hub.docker.com"

_DRY_RUN_VFS: dict[str, str] = {}


def is_local_host(host: str | None) -> bool:
    """Returns True if host represents a local loopback interface (localhost, 127.0.0.0/8, ::1, or empty)."""
    if not host or host.lower() in ("localhost", ""):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback
    except ValueError:
        return False


def reset_dry_run_vfs() -> None:
    """Clears the in-memory dry-run virtual filesystem. Call in test teardown."""
    _DRY_RUN_VFS.clear()


class Benchmarker:
    """A global timer to benchmark LDM operations, separating human vs machine time."""

    is_active = False
    _start_time = 0.0
    human_time = 0.0
    download_time = 0.0

    @classmethod
    def reset(cls):
        """Resets all benchmarking metrics to factory defaults."""
        cls.is_active = False
        cls._start_time = 0.0
        cls.human_time = 0.0
        cls.download_time = 0.0

    @classmethod
    def start(cls):
        cls.is_active = True
        cls._start_time = time.time()
        cls.human_time = 0.0
        cls.download_time = 0.0

    @classmethod
    def add_human_time(cls, duration):
        if cls.is_active:
            cls.human_time += duration

    @classmethod
    def add_download_time(cls, duration):
        if cls.is_active:
            cls.download_time += duration

    @classmethod
    def print_report(cls):
        if not cls.is_active or not cls._start_time:
            return

        total_time = time.time() - cls._start_time
        machine_time = total_time - cls.human_time - cls.download_time
        machine_time = max(machine_time, 0.0)

        UI.heading("Benchmark Report")
        UI._print(
            f"  ● {UI.WHITE}Total Elapsed Time: {UI.BOLD}{UI.format_duration(total_time)}{UI.COLOR_OFF}"
        )
        UI._print(
            f"  ● {UI.CYAN}Human Input Time:   {UI.format_duration(cls.human_time)}{UI.COLOR_OFF}"
        )
        UI._print(
            f"  ● {UI.CYAN}Download Time:      {UI.format_duration(cls.download_time)}{UI.COLOR_OFF}"
        )
        UI._print(
            f"  ● {UI.GREEN}LDM Processing:     {UI.format_duration(machine_time)}{UI.COLOR_OFF}\n"
        )

    @classmethod
    @contextlib.contextmanager
    def measure_human(cls):
        start = time.time()
        try:
            yield
        finally:
            cls.add_human_time(time.time() - start)

    @classmethod
    @contextlib.contextmanager
    def measure_download(cls):
        start = time.time()
        try:
            yield
        finally:
            cls.add_download_time(time.time() - start)


def get_resource_path(filename):
    """Resiliently locates internal resource files (supports source vs bundled)."""
    # 1. Check bundled package structure (site-packages/ldm_core/resources)
    path = SCRIPT_DIR / "ldm_core" / "resources" / filename
    if path.exists():
        return path

    # 2. Check source development structure (root/resources)
    path = SCRIPT_DIR / "resources" / filename
    if path.exists():
        return path

    return None


def strip_ansi(text):
    """Removes ANSI escape sequences (colors, formatting) from a string."""
    if not text:
        return text
    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
    return ansi_escape.sub("", text)


def is_lcp_workspace(path):
    """Detects if the given path is a Liferay Cloud Platform (LCP) workspace."""
    p = Path(path).resolve()
    return (
        (p / "liferay" / "LCP.json").exists()
        or (p / "liferay" / "lcp.json").exists()
        or (p / "LCP.json").exists()
        or (p / "lcp.json").exists()
    )


def parse_lcp_backups(data_in):
    """
    Robustly parses Liferay Cloud CLI backup table output using pattern recognition.
    Supports both JSON list and plain text table formats.
    """
    if not data_in:
        return []
    if isinstance(data_in, list):
        return data_in

    if isinstance(data_in, str):
        # 1. Clean output
        text = strip_ansi(data_in)

        if "No backups found" in text or "Failed to fetch" in text or "Error" in text:
            return []

        # 2. Regex for Liferay Cloud Backup IDs: dxpcloud-xxx-timestamp or bk123456
        id_pattern = re.compile(r"\b(dxpcloud-[a-z0-9-]+|bk[0-9]{6,})\b")

        parsed = []
        lines = text.strip().splitlines()
        for raw_line in lines:
            line = raw_line.strip()
            if not line or "Backup ID" in line or "Backup Id" in line or "----" in line:
                continue

            match = id_pattern.search(line)
            if match:
                backup_id = match.group(1)
                # Extract date heuristic
                parts = [p.strip() for p in re.split(r"\s{2,}|\|", line)]
                # Skip the ID itself (index 0) to avoid picking up year markers in the ID
                created_date = "unknown"
                for p in parts[1:]:
                    if any(
                        target in p for target in ["AM", "PM", "2024", "2025", "2026"]
                    ):
                        created_date = p
                        break

                parsed.append({"id": backup_id, "created": created_date})
        return parsed
    return []


def get_lcp_environment_variables(workspace_path, environment_id):
    """
    Parses a Liferay Cloud LCP.json file to extract environment variables.
    Returns a dictionary of merged global and environment-specific variables.
    """
    p = Path(workspace_path).resolve()

    # Heuristic for finding LCP.json
    candidates = [
        p / "liferay" / "LCP.json",
        p / "liferay" / "lcp.json",
        p / "LCP.json",
        p / "lcp.json",
    ]

    lcp_json = None
    for c in candidates:
        if c.exists():
            lcp_json = c
            break

    if not lcp_json:
        return None

    try:
        data = json.loads(lcp_json.read_text())
        envs: dict = {}

        # 1. Global variables
        global_envs = data.get("env") or {}
        envs.update(global_envs)

        # 2. Environment specific overrides
        env_configs = (data.get("environments") or {}).get(environment_id) or {}
        env_specific = env_configs.get("env") or {}
        envs.update(env_specific)

        return envs
    except Exception:
        return None


def download_file(url, destination):
    """Downloads a file securely from a URL to a destination path using atomic replacement."""
    destination = Path(destination)
    temp_dest = destination.with_suffix(".download_tmp")
    try:
        if not url.startswith("https://"):
            raise ValueError(f"Invalid URL scheme: {url}")

        response = requests.get(
            url, headers={"User-Agent": "ldm-cli"}, timeout=30, stream=True
        )

        response.raise_for_status()
        with Benchmarker.measure_download():
            temp_dest.parent.mkdir(parents=True, exist_ok=True)
            with open(temp_dest, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)

        # Atomic replacement ensures partial/corrupted files are never left in the final path
        temp_dest.replace(destination)
        return True
    except Exception as e:
        if temp_dest.exists():
            try:
                temp_dest.unlink()
            except OSError:
                pass
        UI.error(f"Download failed: {e}")
        return False


def get_seed_url(tag, db="postgresql", search="shared"):
    """Checks GitHub for a seeded state asset matching the given Liferay configuration."""
    from ldm_core.constants import SEED_VERSION

    tag_name = "seeded-states"

    # Construct asset names with the seed logic version
    target_name = f"seeded-{tag}-{db}-{search}-v{SEED_VERSION}.tar.gz"
    fallback_postgresql = f"seeded-{tag}-postgresql-shared-v{SEED_VERSION}.tar.gz"

    # Legacy asset names for backward compatibility
    legacy_patterns = [
        f"seeded-{tag}-{db}-{search}.tar.gz",
        f"seeded-{tag}-postgresql-shared.tar.gz",
        f"seeded-{tag}.tar.gz",
    ]

    # List of releases to check in priority order:
    # 1. Current LDM version (ensures logic-matched seeds)
    # 2. Permanent 'seeded-states' release (Living repository of seeds)
    target_tags = [tag_name, "seeded-states"]

    for t in target_tags:
        api_url = f"https://api.github.com/repos/peterrichards-lr/liferay-docker-manager/releases/tags/{t}"
        try:
            response = requests.get(
                api_url, headers={"User-Agent": "ldm-cli"}, timeout=10
            )
            if response.status_code == 200:
                data = response.json()
                assets = data.get("assets", [])

                # Priority 1: Exact match with SEED_VERSION
                for asset in assets:
                    if asset["name"] == target_name:
                        return asset["browser_download_url"]

                # Priority 2: High-perf default (Postgres + Shared) with SEED_VERSION
                if db != "postgresql" or search != "shared":
                    for asset in assets:
                        if asset["name"] == fallback_postgresql:
                            return asset["browser_download_url"]

                # Priority 3: Legacy patterns (No SEED_VERSION)
                for pattern in legacy_patterns:
                    for asset in assets:
                        if asset["name"] == pattern:
                            return asset["browser_download_url"]
        except Exception:  # nosec B112
            continue
    return None


def load_env_blacklist(path):
    """Loads environment variable blacklist patterns from a file."""
    patterns: list[str] = []
    if not path or not path.exists():
        return patterns
    try:
        with Path(path).open() as f:
            for line in f:
                # LDM-423: Robustly strip whitespace and inline comments
                line = line.split("#")[0].strip()
                if line:
                    patterns.append(line)
    except Exception as e:
        UI.warning(f"Failed to load blacklist from {path}: {e}")
    return patterns


def dns_label(identifier, max_length=63):
    """Returns `identifier` reduced to a valid DNS label (LDM-#1356).

    `sanitize_id` targets Docker's rules, which are the most permissive of any
    consumer: it keeps `_` and `.`, and preserves case. A DNS label allows
    neither punctuation, and must be lowercase ASCII letters, digits and
    hyphens, not starting or ending with a hyphen, at most 63 characters.

    The tunnel subdomain defaulted to the raw project directory name, so a
    project called `Saarbrücken` asked the provider for a subdomain that is not
    a valid label at all -- and on macOS the directory name arrives NFD-
    decomposed, so it was not even stable across platforms.

    Returns an empty string when nothing usable survives; callers must treat
    that as "no default subdomain" rather than passing it on.
    """
    import re

    label = sanitize_id(identifier)
    if not label:
        return ""

    label = str(label).lower()
    label = re.sub(r"[^a-z0-9-]+", "-", label)
    label = re.sub(r"-{2,}", "-", label).strip("-")
    # Truncating can expose a trailing hyphen, so strip again afterwards.
    return label[:max_length].strip("-")


def search_index_prefix(identifier):
    """Returns the Elasticsearch index prefix Liferay will actually use.

    LDM configures `indexNamePrefix` as `ldm-<sanitized name>-`, and Liferay
    lowercases it on the way in via
    `CompanyIdIndexNameBuilder.setIndexNamePrefix` (`StringUtil.trim` then
    `StringUtil.toLowerCase`). Index names are then `<prefix><companyId>-<...>`
    -- observed on a running project: a configured `ldm-TrioTest-` produced
    `ldm-triotest-14683668377142-workflow-metrics-transitions`.

    Centralised because three call sites need it -- the config LDM writes, the
    value `ldm info` reports, and the pattern snapshot/restore match on. The
    same formula duplicated across nine sites is how `shared_database_name`
    drifted and broke `--database-mode shared` (LDM-#1354).
    """
    return f"ldm-{sanitize_id(identifier)}-".lower()


def search_index_pattern(identifier, project_names=None):
    """The Elasticsearch pattern that matches this project's indices and no
    other registered project's. LDM-#2313.

    `<prefix>*` alone is not that: `ldm-a-*` also matches `ldm-a-b-*`, so
    restoring `a` deleted `a-b`'s indices and snapshotting `a` captured them.
    Every registered project whose prefix extends this one is excluded with
    Elasticsearch's multi-target `-` syntax, e.g. `ldm-a-*,-ldm-a-b-*`.

    Matching on the company ID instead (`<prefix><digits>-`) was rejected: an
    index pattern has no character classes, and a project named `a-2` has
    indices `ldm-a-2-<companyId>-...`, which a digit match would still give to
    `a`.

    `project_names` defaults to the global registry. An index left by a
    project that is no longer registered is still matched, as before.
    """
    prefix = search_index_prefix(identifier)
    if project_names is None:
        project_names = registered_project_names()
    extending = sorted(
        {
            other
            for other in (search_index_prefix(name) for name in project_names)
            if other != prefix and other.startswith(prefix)
        }
    )
    return ",".join([f"{prefix}*", *(f"-{other}*" for other in extending)])


def _auto_create_entry_prefix(entry):
    """The index prefix an `action.auto_create_index` entry names, or None
    when the entry is not one Liferay writes for an LDM project."""
    match = re.fullmatch(r"[+-](ldm-[a-z0-9._-]*-)\*", entry)
    return match.group(1) if match else None


def auto_create_index_without(value, prefixes):
    """`action.auto_create_index` with the entries for `prefixes` removed.

    LDM-#2318. Liferay's Elasticsearch connector, not LDM, writes this
    persistent setting: `ElasticsearchSearchEngine.setAutoCreateIndex` adds or
    swaps a `-<prefix>*` / `+<prefix>*` entry for its own index prefix, so a
    stray write cannot auto-create an index with the wrong mappings. The entry
    is right while the project exists and is never removed after it, so every
    deleted project leaves one behind on the shared node.

    Returns None when nothing but the catch-all `*` would remain, meaning the
    setting should be reset to Elasticsearch's default.
    """
    entries = [e.strip() for e in str(value or "").split(",") if e.strip()]
    kept = [e for e in entries if _auto_create_entry_prefix(e) not in prefixes]
    if not kept or kept == ["*"]:
        return None
    return ",".join(kept)


def orphaned_auto_create_prefixes(value, project_names):
    """LDM index prefixes in `action.auto_create_index` that no registered
    project uses. LDM-#2318."""
    live = {search_index_prefix(name) for name in project_names}
    found = (_auto_create_entry_prefix(e.strip()) for e in str(value or "").split(","))
    return sorted({p for p in found if p and p not in live})


def liferay_container_of(meta):
    """The container name compose actually creates for this project's Liferay.

    LDM-#1564: readiness resolved this as a bare
    `meta.get("liferay_container_name") or meta.get("container_name")`, with no
    transcoding, while handlers/composer.py emits

        service["container_name"] = sanitize_id(
            meta.get("liferay_container_name") or sanitize_id(original_name)
        )

    For a non-ASCII project the two disagree: Docker holds
    `test-naming-Zolc` while readiness polled `test-naming-Żółć`, which never
    matches. Liferay booted fine and LDM watched a name that did not exist
    until the 900s timeout expired -- so `ldm run` looked like a 15-minute
    hang followed by a failure, on a healthy stack.

    Same class as LDM-#1512. LDM-#1524 transcoded the volume paths; this was
    the site it missed, and the only one whose symptom is a slow timeout
    rather than an error.

    One function so the two halves cannot drift apart again. sanitize_id is
    idempotent, so the nested call in composer collapses to this.
    """
    return sanitize_id(
        meta.get("liferay_container_name") or meta.get("container_name") or ""
    )


def shared_database_name(identifier):
    """Returns the shared-mode database name for `identifier`, always lowercase.

    LDM-#1354: the formula was duplicated at nine call sites and none of them
    lowercased, which broke `--database-mode shared` on PostgreSQL outright.
    PostgreSQL folds an unquoted identifier, so `CREATE DATABASE
    lportal_MyProject` creates `lportal_myproject`; the existence check then
    compared a quoted literal that could never match, and the JDBC URL named a
    database that does not exist. Every run re-attempted the create, and the
    second run died because `run_command(check=True)` saw
    `ERROR: database "lportal_myproject" already exists`.

    Lowercasing is unconditional rather than PostgreSQL-only, and deliberately
    so: the shared database may be **external**, in which case LDM never runs
    the create and cannot know how the name was cased. A DBA running an
    unquoted `CREATE DATABASE` gets a lowercase name, so lowercasing makes
    LDM's reference match the likely reality *and* makes it predictable -- the
    name can be computed without knowing which code path produced it.

    Quoting the identifier to preserve case was rejected for the same reason:
    it only works when LDM controls both creation and connection, which it
    does not.
    """
    return f"lportal_{sanitize_id(identifier).replace('-', '_')}".lower()


# The global shared-database container for each engine. There is one per
# engine rather than one overall: `liferay-db-global` is a `postgres:<ver>`
# image and cannot serve a MariaDB JDBC URL, which is exactly why
# `--database-mode shared --db mysql` was refused between LDM-#1360 and
# LDM-#1361.
#
# `liferay-db-mysql-global` is not a new name. It has been referenced by the
# readiness-wait and teardown branches since the original shared-database
# commit (#310) -- in `pipelines/run.py`, `snapshot/database.py` and
# `runtime/orchestration.py` -- while nothing ever created it. Those branches
# were dead code against a container that did not exist; #1361 makes them real
# rather than renaming them, so no existing name changes and nothing scripting
# against `liferay-db-global` breaks.
SHARED_DB_CONTAINERS = {
    "postgresql": "liferay-db-global",
    "mysql": "liferay-db-mysql-global",
    "mariadb": "liferay-db-mysql-global",
}

_DEFAULT_SHARED_DB_ENGINE = "postgresql"


def shared_database_container(db_type=None):
    """Returns the global shared-database container name for `db_type`.

    LDM-#1361: five sites hardcoded `liferay-db-global` with no engine
    awareness, and three others carried their own inline
    `"liferay-db-mysql-global" if db_type in [...] else "liferay-db-global"`
    ternary. Centralised for the reason given on `shared_database_name`:
    that formula was duplicated at nine sites, none of them agreed, and the
    disagreement is what broke `--database-mode shared` in LDM-#1354.

    An unrecognised or absent `db_type` resolves to the PostgreSQL container.
    PostgreSQL is LDM's default engine, so this preserves the behaviour of
    every call site that previously hardcoded it -- notably `db_type` read
    from a `meta` written before the key existed.

    `hypersonic` is deliberately not in the map and so falls through to the
    PostgreSQL default. Callers must not reach here for Hypersonic at all --
    it is in-process and cannot be shared, which `_inject_liferay_db_env`
    enforces by downgrading it to `isolated` -- so returning a container name
    for it would be meaningless either way.
    """
    return SHARED_DB_CONTAINERS.get(
        str(db_type or _DEFAULT_SHARED_DB_ENGINE).lower(),
        SHARED_DB_CONTAINERS[_DEFAULT_SHARED_DB_ENGINE],
    )


def shared_database_volume(db_type=None):
    """Returns the named data volume for the global container of `db_type`.

    Derived from the container name rather than tabulated separately, so a
    third engine cannot acquire a container without a matching volume. The
    PostgreSQL value is `liferay-db-global-data`, which is what `ldm nuke`
    and the E2E suite already know.
    """
    return f"{shared_database_container(db_type)}-data"


def is_shared_capable_db(db_type):
    """Whether `db_type` can join a global shared cluster.

    Both engines that LDM provisions a global container for qualify.
    `external` does not: LDM neither creates nor owns that server, so there
    is no global container to resolve. `hypersonic` does not: it is
    in-process.
    """
    return str(db_type or "").lower() in SHARED_DB_CONTAINERS


def shared_database_engine(defaults=None):
    """The engine shared mode uses when no project names one (LDM-#1510).

    #1361 gave each engine its own global container, but the FALLBACK stayed
    hardcoded: `shared_database_container(None)` resolves to PostgreSQL --
    "what every pre-#1361 caller got", as `setup_global_database` puts it.
    That left the choice implicit, so turning shared mode on silently picked
    an engine and there was no way to say which.

    Routed through the existing `db_type` default so the answer has ONE
    source. A separate `shared_db_engine` key was considered and rejected: it
    would split "which engine" across two settings that could disagree, which
    is precisely the split #1511 removed from the engine/mode axes.

    An engine with no global container -- `hypersonic` (in-process) or the
    legacy `external` marker -- cannot back a shared container, so it falls
    through to PostgreSQL rather than producing a name for a container that
    can never exist.
    """
    engine = None
    if defaults is not None:
        with contextlib.suppress(Exception):
            engine = defaults.get("db_type")
    if not is_shared_capable_db(engine):
        return _DEFAULT_SHARED_DB_ENGINE
    return str(engine).strip().lower()


def registered_project_count():
    """How many projects the global registry currently records (LDM-#1510).

    Reads the registry file directly. There is no registry object to ask:
    `handlers/base.py` writes this file and `find_dxp_roots` reads it, each
    opening it themselves, and the `manager.registry` referenced by
    `has_shared_projects` below is guarded by `hasattr` because it does not
    generally exist.

    Honours `LDM_HOME` through `get_actual_home`, so a test can point it at a
    temp directory and never touch the developer's real `~/.ldm` (#1349).

    Returns 0 for a missing or unreadable registry. An absent registry means
    no projects have been recorded, which is exactly what the run that creates
    the first one starts from -- and a corrupt one must not turn a cosmetic tip
    into a failed `ldm run`.
    """
    return len(registered_project_names())


def registered_project_names():
    """The project names the global registry records, or `[]` when it is
    missing or unreadable. See `registered_project_count` for why the file is
    read directly."""
    from ldm_core.constants import REGISTRY_FILE

    registry_path = get_actual_home() / ".ldm" / REGISTRY_FILE
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(registry, dict):
        return []
    return list(registry)


# --- LDM-#1511: the database model has two axes, not one -------------------
#
# `db_type` answers *which engine* -- dialect, driver, JDBC scheme.
# `database_mode` answers *who owns the container*.
#
# `external` used to occupy a slot on the engine axis, which meant choosing it
# DISCARDED the engine: an external MySQL could not be given the per-tag
# dialect resolution `--db mysql` gets (#1361), and `--db postgresql
# --database-mode external` was inexpressible. `hypersonic` is the mirror
# image -- a genuine engine whose mode happens to be "no container at all".
#
# The old spelling keeps working. `--db external`, and a `db_type: "external"`
# already written into a project's `meta`, are read forward by
# `normalize_database_selection` rather than rejected.
DB_ENGINES = ("postgresql", "mysql", "mariadb", "hypersonic")
DB_MODES = ("isolated", "shared", "external", "embedded")

# The legacy engine-axis spelling of the external MODE. It survives as an
# engine value for exactly one reason: a project whose stored `jdbc_url` does
# not name a scheme LDM recognises has no engine to migrate TO, and the
# maintainer's decision on #1511 is to fall back to the legacy read path there
# rather than guess an engine or prompt mid-run.
LEGACY_EXTERNAL_DB_TYPE = "external"

# Which modes each engine can physically run in. Anything outside this grid is
# rejected, not accepted and quietly ignored -- `--database-mode shared` was
# accepted and silently did nothing until #1359, and making the mode axis total
# is only worth doing if the pairing can then be checked.
DB_ENGINE_MODES = {
    "postgresql": ("isolated", "shared", "external"),
    "mysql": ("isolated", "shared", "external"),
    "mariadb": ("isolated", "shared", "external"),
    # In-JVM. There is no container to isolate, share or point elsewhere.
    "hypersonic": ("embedded",),
    LEGACY_EXTERNAL_DB_TYPE: ("external",),
}

# Engines whose mode is a property of the engine itself, not a choice.
_DB_ENGINE_IMPLIED_MODE = {
    "hypersonic": "embedded",
    LEGACY_EXTERNAL_DB_TYPE: "external",
}

# The migration table from the #1511 decision: a stored `jdbc_url` names the
# engine an existing `db_type: "external"` project is really running against.
_JDBC_SCHEME_ENGINES = {
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "mysql": "mysql",
    "mariadb": "mysql",
}


class DatabaseConfigError(ValueError):
    """An engine/mode pairing that cannot work (LDM-#1511)."""


def infer_db_engine_from_jdbc_url(jdbc_url):
    """The engine behind a JDBC URL, or None when it cannot be told.

    Used to read a legacy `db_type: "external"` project forward: the engine it
    is really running against is recoverable from the URL it already stored.
    Returning None is meaningful -- it selects the legacy read path.
    """
    if not jdbc_url:
        return None
    match = re.match(r"\s*jdbc:([a-z0-9_+-]+):", str(jdbc_url), re.IGNORECASE)
    if not match:
        return None
    return _JDBC_SCHEME_ENGINES.get(match.group(1).lower())


def _reject_database_pairing(engine, mode):
    allowed = DB_ENGINE_MODES.get(engine, DB_MODES)
    raise DatabaseConfigError(
        f"Database engine '{engine}' cannot run in database mode '{mode}'. "
        f"'{engine}' supports: {', '.join(allowed)}."
    )


def validate_database_selection(db_type, db_mode):
    """Raise `DatabaseConfigError` for an impossible engine/mode pairing.

    A blank mode is not an error -- it means "unspecified", and resolution
    fills it in. An unrecognised *engine* is deliberately not this function's
    business: the import paths already police that with their own message.
    """
    engine = str(db_type or "").strip().lower() or "postgresql"
    mode = str(db_mode or "").strip().lower()
    if not mode:
        return
    if engine not in DB_ENGINE_MODES:
        return
    if mode not in DB_MODES:
        raise DatabaseConfigError(
            f"Unknown database mode '{mode}' (engine '{engine}'). "
            f"Valid modes: {', '.join(DB_MODES)}."
        )
    if mode not in DB_ENGINE_MODES[engine]:
        _reject_database_pairing(engine, mode)


def normalize_database_selection(db_type, db_mode=None, jdbc_url=None, strict=False):
    """Canonical `(engine, mode)` for a database selection (LDM-#1511).

    Reads the legacy `db_type: "external"` spelling forward: the engine is
    recovered from `jdbc_url` where the scheme names one, and falls back to the
    legacy marker where it cannot be. A project that booted yesterday boots
    today either way.

    `strict=True` refuses a mode that contradicts an engine which implies its
    own -- the CLI path, where the user typed both values and one of them is
    going to be ignored. `strict=False` lets the engine's implied mode win,
    which is how a `meta` written under the old model migrates instead of
    being rejected: `hypersonic` + a persisted `database_mode: "shared"` is a
    state LDM itself used to produce.
    """
    engine = str(db_type or "").strip().lower() or "postgresql"
    mode = str(db_mode or "").strip().lower() or None

    implied = _DB_ENGINE_IMPLIED_MODE.get(engine)
    if implied:
        if strict and mode is not None and mode != implied:
            _reject_database_pairing(engine, mode)
        if engine == LEGACY_EXTERNAL_DB_TYPE:
            engine = infer_db_engine_from_jdbc_url(jdbc_url) or LEGACY_EXTERNAL_DB_TYPE
        return engine, implied

    if mode is None:
        mode = "isolated"
    validate_database_selection(engine, mode)
    return engine, mode


def ldm_manages_database_container(db_mode):
    """Whether LDM itself runs the database container for this mode.

    True for `isolated` and `shared`; false for `external` (someone else's
    server) and `embedded` (no container at all). This is the question the
    old `db_type not in ["hypersonic", "external"]` tests were really asking,
    and asking it of the mode is the whole point of #1511.
    """
    return str(db_mode or "").strip().lower() in ("isolated", "shared")


def resolve_database_config(meta, defaults, args_override=None, db_type=None):
    """The `(engine, mode)` a project actually runs with.

    Resolution order for the mode is `resolve_infrastructure_mode`'s
    (CLI override > meta > defaults); the pair is then normalised and checked.
    An impossible pairing exits `1` with a message naming both values rather
    than being silently accepted and behaving unexpectedly later.
    """
    meta = meta or {}
    engine_in = db_type if db_type is not None else meta.get("db_type")
    mode = resolve_infrastructure_mode("database_mode", meta, defaults, args_override)
    if not isinstance(mode, str):
        # A `MagicMock` args attribute, which argparse can never produce -- the
        # same class of test contamination `RunPipelineContext.SafeArgsWrapper`
        # guards against. Treat it as "unspecified" rather than as a mode name
        # that fails validation.
        mode = None
    try:
        return normalize_database_selection(engine_in, mode, meta.get("jdbc_url"))
    except DatabaseConfigError as exc:
        UI.die(str(exc), exit_code=1)
        raise


def resolve_database_mode(meta, defaults, args_override=None, db_type=None):
    """The database MODE: isolated | shared | external | embedded.

    A drop-in for `resolve_infrastructure_mode("database_mode", ...)` that
    additionally honours the engine axis, so a Hypersonic project can no
    longer resolve to `shared` just because a `~/.ldmrc` default says so.
    """
    return resolve_database_config(meta, defaults, args_override, db_type)[1]


# Runtime forwarders. These hold a published port as a CONSEQUENCE of a
# container publishing it, so naming one as "the holder" sends the reader after
# the wrong process (LDM-#1479).
_PORT_FORWARDERS = (
    "docker-proxy",
    "com.docker.backend",
    "vpnkit",
    "wslrelay",
    "qemu",
    "ssh",
)


def native_port_listener(port, timeout=2.0):
    """Describe the host process listening on `port`, or None (LDM-#1479).

    Only consulted when no container publishes the port, since a container is
    the commonest holder and `docker ps` answers that authoritatively.

    Best-effort by design. Returns None when no tool is available, when the
    holder belongs to another user and is therefore invisible, or when the
    probe times out. A port conflict must still be reported when this can add
    nothing to it -- never let diagnosis failure become command failure.

    Args:
        port (int): the contended host port.
        timeout (float): seconds to allow the probe.

    Returns:
        str | None: a short description, or None if nothing was identified.
    """
    import shutil

    probes = [
        (["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], True),
        (["ss", "-lptnH", f"sport = :{port}"], False),
    ]
    for cmd, skip_header in probes:
        if not shutil.which(cmd[0]):
            continue
        try:
            out = run_command(cmd, check=False, timeout=timeout)
        except Exception:
            continue
        if not out:
            continue
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if skip_header and lines:
            lines = lines[1:]
        if not lines:
            continue
        first = lines[0]
        fields = first.split()
        name = fields[0] if fields else first
        # lsof: COMMAND PID USER ... -- a PID is what the user acts on.
        described = (
            f"{name} (PID {fields[1]})"
            if len(fields) > 1 and fields[1].isdigit()
            else name
        )
        if any(f in first for f in _PORT_FORWARDERS):
            return f"{described}, a container port forwarder rather than the owner"
        return described
    return None


def sanitize_id(identifier):
    """
    Sanitizes a string to be used as a safe identifier (e.g. project ID, container name, volume prefix).
    Transcodes German umlauts & special characters, normalizes Unicode diacritics, and enforces
    RFC-1123 safe ASCII alphanumeric characters, dashes, underscores, and dots.
    """
    if not identifier:
        return identifier
    import hashlib
    import re
    import unicodedata

    s = str(identifier)

    # Transcode characters NFKD cannot handle.
    #
    # Two distinct groups, for two distinct reasons:
    #
    # 1. German umlauts and Eszett DO decompose under NFKD, but to the wrong
    #    thing for German: NFKD would give "u" for "ü" where German convention
    #    is "ue". These are explicit to preserve that convention.
    #
    # 2. Stroked and barred letters do NOT decompose at all (LDM-#1308). "ł"
    #    (U+0142) is an atomic codepoint, not "l" plus a combining stroke, so
    #    NFKD leaves it intact and the ASCII-ignore step below discards it
    #    outright -- "Żółć" silently became "Zoc", losing a letter and
    #    colliding with any real project named "Zoc". Same for "Đ" (U+0110):
    #    "Được" became "uoc", losing the leading consonant entirely.
    replacements = dict(ASCII_TRANSCODE_MAP)
    for char, repl in replacements.items():
        s = s.replace(char, repl)

    # Normalize remaining Unicode diacritics (e.g. é -> e, ñ -> n)
    s = unicodedata.normalize("NFKD", s).encode("ASCII", "ignore").decode("utf-8")

    # Replace spaces with dashes
    s = s.replace(" ", "-")

    # Strip non-alphanumeric/dash/underscore/dot chars
    sanitized = re.sub(r"[^a-zA-Z0-9\-_.]", "", s)

    # Fallback for non-latin scripts (e.g. CJK script)
    if not sanitized:
        short_hash = hashlib.sha256(str(identifier).encode("utf-8")).hexdigest()[:8]
        return f"project-{short_hash}"

    return sanitized


def reserved_compose_project_name(name):
    """The reserved Compose project name `name` would collide with, or None.

    LDM-#2457. `name` is a project name as the user gave it (or a meta
    `container_name`); the compose file's `name:` is its `sanitize_id()` form
    (`ComposeHandler`). The comparison is deliberately conservative: it also
    ignores case and any character Compose does not allow in a project name,
    so `Resources` is refused too rather than relying on how a given Compose
    version treats such a `name:`.
    """
    if not name:
        return None
    sanitized = sanitize_id(str(name)) or ""
    normalized = re.sub(r"[^a-z0-9_-]", "", sanitized.lower()).lstrip("_-")
    return normalized if normalized in RESERVED_COMPOSE_PROJECT_NAMES else None


def refuse_reserved_project_name(name):
    """Exit 1 when `name` would share a Compose project LDM reserves (LDM-#2457).

    Called before any compose or docker command, from every path that names
    or creates a project.
    """
    reserved = reserved_compose_project_name(name)
    if not reserved:
        return
    UI.die(
        f"The project name '{name}' is reserved: LDM's shared infrastructure "
        f"uses the Docker Compose project '{reserved}'.",
        details=(
            "A project of that name would share the infrastructure's Compose "
            "project, and starting it would remove the shared Traefik proxy "
            "that routes every project."
        ),
        tip="Choose another project name, e.g. 'my-resources'.",
        exit_code=1,
    )


def _blacklist_pattern_matches(key, pattern):
    """One blacklist glob: `exact`, `prefix*`, `*suffix`, or `*substring*`."""
    if pattern.endswith("*") and pattern.startswith("*"):
        return pattern[1:-1] in key
    if pattern.endswith("*"):
        return key.startswith(pattern[:-1])
    if pattern.startswith("*"):
        return key.endswith(pattern[1:])
    return key == pattern


def is_credential_shaped(key):
    """True when a config key's NAME says it holds a credential.

    LDM-#1970. Masking is decided from the key, never from the rendered text.
    Two reasons that matters:

    * `ldm config <key>` prints the value alone -- there is no key name in the
      output for a regex to match against, so a post-hoc scrub cannot work.
    * `UI.redact` requires `KEY=value` with no spaces. The config listing
      prints `key = value`, and stored config is JSON (`"key": "value"`), so
      neither form matches it. See LDM-#1974 for the same weakness in the
      debug bundle.

    Deliberately NOT `is_env_var_blacklisted`, despite the similar shape. That
    answers "may this environment variable be forwarded into a container",
    which is a different question, and its patterns are `_`-suffix-shaped and
    case-sensitive: `ngrok_authtoken` -- a real stored secret -- matches none
    of them even uppercased, because there is no underscore before `TOKEN`.

    The key is TOKENISED rather than substring-matched. A bare
    `key.endswith("key")` masks `monkey`, `donkey` and `turkey`, and
    `"key" in key` also masks `keystore_path` -- measured, not hypothetical.
    Splitting on the separators config keys actually use avoids both while
    still catching `gemini_api_key` and `github_pat`.

    Errs toward masking: `tombstone_keep_credentials` is a boolean flag and is
    masked anyway. Hiding a non-secret is a cosmetic annoyance; printing a
    secret is not.
    """
    if not key:
        return False

    tokens = [t for t in re.split(r"[^a-z0-9]+", str(key).lower()) if t]

    # Matched anywhere WITHIN a token, because these compound without a
    # separator: `authtoken`, `apisecret`, `dbpassword`.
    embedded = ("password", "passwd", "secret", "token", "credential", "private")
    # Matched as a WHOLE token only -- too short or too common otherwise.
    whole = {"key", "keys", "pat", "apikey", "auth", "pass"}

    return any(
        any(marker in token for marker in embedded) or token in whole
        for token in tokens
    )


def redact_json_text(text):
    """Mask credential-shaped values in a JSON document, by KEY NAME.

    LDM-#1974: `ldm system doctor --bundle` writes `~/.ldmrc` and every
    project's `meta` into a zip documented as a "sanitized" bundle intended for
    support tickets and GitHub issues. Both went through `UI.redact`, which is a
    **no-op on JSON**: it matches `KEY=value` with no spaces, and JSON is
    `"key": "value"`. So the bundle shipped `admin_password`, `db_password`,
    `ngrok_authtoken` and any stored API key in plaintext, under a name that
    told the user it was safe to attach.

    Same root as LDM-#1970, where `ldm config` printed the same values for the
    same reason: the decision has to be made from the KEY, because nothing in
    the rendered text marks a secret as one.

    Returns the ORIGINAL text unchanged when it does not parse as JSON. A
    caller that cannot be sure should treat a non-JSON document as unredacted
    and decide separately -- silently returning something that looks processed
    would be worse than returning the input.
    """
    import json

    def _walk(node):
        if isinstance(node, dict):
            return {
                k: ("[REDACTED]" if is_credential_shaped(k) else _walk(v))
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text
    return json.dumps(_walk(parsed), indent=4, sort_keys=True)


def is_env_var_blacklisted(key, blacklist):
    """Checks if an environment variable key matches any pattern in the blacklist.

    A pattern beginning with `!` is a **negation**: it un-blacklists a key that
    another pattern would otherwise block, and negations win (LDM-#1910).

    Negation exists because the blacklist is inherited. `_get_effective_blacklist`
    concatenates the shipped `common/env-blacklist.txt` with the project's own,
    so before this a project could only ever *add* patterns -- there was no way
    to opt back in to something the default list blocked. Adding credential-shaped
    patterns without that would have turned a silent leak into a silent breakage,
    with no recourse short of editing the installed LDM.

    It is immediately load-bearing rather than speculative: the default list
    blocks `*_API_KEY`, and the documented AI-provider passthrough
    (`OPENAI_`, `ANTHROPIC_`, ...) depends on negations to keep working.
    """
    negations = [p[1:] for p in blacklist if p.startswith("!") and len(p) > 1]
    if any(_blacklist_pattern_matches(key, p) for p in negations):
        return False
    return any(
        _blacklist_pattern_matches(key, p) for p in blacklist if not p.startswith("!")
    )


def _sanitize_shell_command(cmd):
    """
    Sanitizes a shell command string to prevent common injection attacks.
    Allows pipes (|) and redirections (<, >) but blocks dangerous metacharacters.
    """
    if not isinstance(cmd, str):
        return cmd

    # 1. Block obviously malicious sequences
    dangerous = [";", "&&", "||", "$(", "]]", "[[", "`"]
    for char in dangerous:
        if char in cmd:
            UI.die(
                f"Security Violation: Shell command contains forbidden character '{char}'"
            )

    # 2. Pattern Verification: If shell=True is used, it MUST match LDM usage patterns
    # (Docker operations, Compression, or Windows bridge)
    safe_patterns = [
        "docker",
        "gzip",
        "cmd.exe",
        "cat",
        "pg_dump",
        "mysql",
        "mariadb",
        "complete",
    ]
    is_safe = any(pattern in cmd.lower() for pattern in safe_patterns)

    if not is_safe:
        UI.die("Security Violation: Unrecognized shell command pattern.")

    return cmd


_SSH_FAILURE_REASONS = {
    "operation timed out": "timed out",
    "connection timed out": "timed out",
    "connection refused": "refused the connection",
    "no route to host": "has no network route",
    "network is unreachable": "is on an unreachable network",
    "permission denied": "refused the SSH credentials",
    "host key verification failed": "failed SSH host key verification",
    "could not resolve hostname": "could not be resolved by DNS",
    "name or service not known": "could not be resolved by DNS",
}

# LDM-#1863: one tip for every reason above sent a node that was merely still
# booting to "its public IP may have changed". The *message* already named the
# cause correctly; only the remediation advice was generic, and the advice is
# the half a caller acts on. Keyed on the phrase, not the stderr fragment, so
# the two DNS spellings share a tip without repeating it.
_SSH_FAILURE_TIPS = {
    "refused the connection": (
        "Nothing is listening on port {port}. If the node was started moments "
        "ago, sshd may not be up yet -- wait a few seconds and retry. "
        "Otherwise it may be stopped or re-addressed: check with "
        "'ldm target status {node}', then re-register with '{rebuild}'."
    ),
    "refused the SSH credentials": (
        "The node is reachable and sshd answered, so this is authentication "
        "rather than connectivity. A node seconds into a cold boot will accept "
        "a connection before it will authenticate -- retry shortly. If it "
        "persists, check the stored key and user with "
        "'ldm target status {node}'."
    ),
    "timed out": (
        "Nothing answered within the connect timeout. That is usually a "
        "firewall or security group dropping the packets, or a node that is "
        "stopped and whose public IP has changed since it was registered. "
        "Check with 'ldm target status {node}', then re-register with "
        "'{rebuild}'."
    ),
    "has no network route": (
        "The host is not routable from here. Check any VPN or bastion the node "
        "sits behind, then confirm its address with 'ldm target status {node}'."
    ),
    "is on an unreachable network": (
        "The host is not routable from here. Check any VPN or bastion the node "
        "sits behind, then confirm its address with 'ldm target status {node}'."
    ),
    "failed SSH host key verification": (
        "The node's host key has changed. That is expected after a rebuild and "
        "a warning sign otherwise. Once you are satisfied it is the same "
        "machine, drop the stale entry with 'ssh-keygen -R {host}'."
    ),
    "could not be resolved by DNS": (
        "The stored hostname does not resolve. Re-register the node with an "
        "address that does: '{rebuild}'."
    ),
}


def _ssh_failure_reason(stderr: str) -> str:
    """The phrase naming why SSH failed, or a catch-all."""
    lowered = (stderr or "").lower()
    return next(
        (phrase for key, phrase in _SSH_FAILURE_REASONS.items() if key in lowered),
        "could not be reached",
    )


# LDM-#1863: a node that is booting is not a node that is broken. sshd accepts
# a TCP connection seconds before it will authenticate, so both of these are
# "not ready yet" during a cold boot -- and a timeout is the shape a security
# group briefly presents too. The rest are excluded deliberately: a wrong
# hostname, a changed host key and an absent route do not resolve by waiting,
# and retrying them only delays a correct error.
_SSH_TRANSIENT_REASONS = frozenset(
    {
        "refused the connection",
        "refused the SSH credentials",
        "timed out",
    }
)

_SSH_READY_TIMEOUT_ENV = "LDM_SSH_READY_TIMEOUT"
_SSH_READY_TIMEOUT_DEFAULT = 30.0
_SSH_RETRY_DELAY = 3.0


def ssh_ready_budget() -> float:
    """Seconds to keep retrying a remote *transport* failure. 0 disables it."""
    raw = os.environ.get(_SSH_READY_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return _SSH_READY_TIMEOUT_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        UI.warning(
            f"{_SSH_READY_TIMEOUT_ENV}={raw!r} is not a number; "
            f"using {_SSH_READY_TIMEOUT_DEFAULT}s."
        )
        return _SSH_READY_TIMEOUT_DEFAULT
    return max(0.0, value)


_SSH_FAILURE_TIP_DEFAULT = (
    "The node may be stopped, or its public IP may have changed since it was "
    "registered. Check with 'ldm target status {node}', then re-register with "
    "'{rebuild}'."
)


def _context_node(parts) -> str | None:
    """The node named by `--context <node>`, or None for a local command."""
    for i, token in enumerate(parts):
        if token == "--context" and i + 1 < len(parts):
            return parts[i + 1]
    return None


#: LDM-#1906: a full Docker host printed Docker's own "no space left on device"
#: and nothing else, and an experienced operator concluded in public that LDM
#: could not reclaim the space. It can: `--images` runs `docker image prune -af`
#: AND `docker builder prune -af` (LDM-#1086), and build cache was the largest
#: single item in the reported case.
#:
#: Unlike the LDM-#1345 diagnosis this ADDS a tip and suppresses nothing -- the
#: stderr names the path that filled, which is the half worth keeping.
_DISK_FULL_MARKERS = ("no space left on device", "enospc")


# LDM-#2036: Windows reserves dynamic port ranges (commonly for Hyper-V/WSL
# via WinNAT). A bind inside one fails with a message that reads like a
# privilege problem and is not -- nothing is listening on the port, so every
# "what is using this port" instinct comes back empty. Both markers are
# required: "ports are not available" alone is also emitted when another
# container holds the port, which is a different problem with a different
# remedy and is already diagnosed elsewhere (LDM-#1350).
_RESERVED_PORT_MARKERS = (
    "ports are not available",
    "forbidden by its access permissions",
)

_RESERVED_PORT_RE = re.compile(r"listen tcp[^:]*:(\d+)")


def reserved_port_tip(cmd, stderr: str) -> str | None:
    """Names the Windows reserved-port range when a Docker bind is refused.

    Returns None for anything else, so every other failure is unchanged --
    the same contract as `disk_space_tip`, with which it shares a call site.

    The signature is self-gating to Windows: that socket error text is
    Windows', so no platform check is needed and none is made, which keeps
    this testable on any host.
    """
    if not stderr:
        return None
    lowered = stderr.lower()
    if not all(marker in lowered for marker in _RESERVED_PORT_MARKERS):
        return None

    parts = cmd if isinstance(cmd, list) else str(cmd).split()
    if not parts or "docker" not in Path(str(parts[0])).name.lower():
        return None

    match = _RESERVED_PORT_RE.search(stderr)
    port = f"Port {match.group(1)}" if match else "That port"
    # LDM-#2041: the gentler remedy leads, and the heavier one carries its
    # cost. The first version of this tip named WSL as a consumer of WinNAT in
    # one breath and told the reader to restart WinNAT in the next, with no
    # warning -- advice that cost the maintainer their WSL networking. Worse,
    # Docker Desktop on the WSL2 backend rides the same stack, so following it
    # to fix a Docker problem can take Docker down on the way.
    return (
        f"{port} is inside a range Windows has reserved -- usually taken by "
        "Hyper-V or WSL via WinNAT -- so Docker cannot bind it. Nothing is "
        "listening on it, so it will not show up as in use. Confirm with "
        "'netsh interface ipv4 show excludedportrange protocol=tcp'. "
        "Restarting Docker Desktop usually frees the range and is the safe "
        "option, so try that first. Restarting WinNAT instead ('net stop "
        "winnat' then 'net start winnat', from an elevated prompt) also works "
        "but DISRUPTS WSL2 and the Docker Desktop WSL2 backend -- run 'wsl "
        "--shutdown' afterwards to restore them. The ranges move when the "
        "host or WinNAT restarts, so a port that worked yesterday can fail "
        "today."
    )


def disk_space_tip(cmd, stderr: str) -> str | None:
    """Names LDM's own reclamation command when a Docker command hits ENOSPC.

    Returns None for anything else, so every other failure is unchanged.

    Gated on the command being docker: `ldm system prune` reclaims Docker's
    storage, so pointing a `gzip` or `tar` ENOSPC at it would name a remedy
    that cannot help.
    """
    if not stderr:
        return None
    if not any(marker in stderr.lower() for marker in _DISK_FULL_MARKERS):
        return None

    parts = cmd if isinstance(cmd, list) else str(cmd).split()
    if not parts or "docker" not in Path(str(parts[0])).name.lower():
        return None

    node = _context_node(parts)
    prune = "ldm system prune --images"
    where = "The Docker host is out of disk."
    if node:
        prune += f" --node {node}"
        where = f"The Docker host for node '{node}' is out of disk."
    return (
        f"{where} Reclaim unused images and build cache with '{prune}' "
        "(or --all). Build cache is usually the largest item and is safe "
        "to rebuild."
    )


def diagnose_remote_context_failure(cmd, stderr: str) -> tuple[str, str] | None:
    """Turns a remote Docker context connection failure into a diagnosis (#1345).

    A `docker --context <node>` command that cannot reach its node prints the
    entire underlying failure: a URL-encoded Compose label filter, a
    `docker.example.com` placeholder host that looks alarming and is not real,
    and -- in the last few words -- the one fact that matters. This recognises
    that shape and returns ``(message, tip)``; the caller keeps the raw stderr
    behind ``--verbose``/``--info``.

    Returns None for anything unrecognised, so every other failure keeps
    printing stderr verbatim. For most commands (a Compose config error, a
    failed build) the stderr *is* the useful output -- this narrows the cases
    LDM can name, it does not suppress detail generally.
    """
    if not stderr:
        return None

    parts = cmd if isinstance(cmd, list) else str(cmd).split()
    node = _context_node(parts)
    if not node:
        return None

    lowered = stderr.lower()
    if "error during connect" not in lowered and "ssh:" not in lowered:
        return None

    reason = _ssh_failure_reason(stderr)

    host = None
    port = "22"
    match = re.search(r"connect to host (\S+) port (\d+)", stderr)
    if match:
        host, port = match.group(1), match.group(2)
    else:
        endpoint = re.search(r"ssh://(?:(\S+?)@)?([^\s/:]+)", stderr)
        if endpoint:
            host = endpoint.group(2)

    user_match = re.search(r"ssh -l (\S+)", stderr)
    user = user_match.group(1) if user_match else None

    if host:
        where = f"{user}@{host}:{port}" if user else f"{host}:{port}"
        message = f"Cannot reach compute node '{node}' over SSH ({where} {reason})."
    else:
        message = f"Cannot reach compute node '{node}' over SSH -- it {reason}."

    rebuild = f"ldm target add {node} --host <ip>"
    if user:
        rebuild += f" --user {user}"
    rebuild += " --key <key>"

    template = _SSH_FAILURE_TIPS.get(reason, _SSH_FAILURE_TIP_DEFAULT)
    tip = template.format(node=node, rebuild=rebuild, port=port, host=host or "<host>")
    return message, tip


def announce_remote_targets(manager, project_paths) -> None:
    """Says up front that a command will resolve a remote node (LDM-#1341).

    Resolving `docker --context <node>` against a sleeping node waits ~30s per
    attempt with no output, so the command is indistinguishable from wedged.
    The delay is legitimate -- a remote node genuinely takes longer to reach --
    but silence is not.

    Emitted once per command rather than per project, and naming the
    project/node pairs, so a project unexpectedly pointed at a node is visible
    too. Uses ``UI.info``: ``UI.detail`` is gated behind ``--info``/``--verbose``
    (LDM-#1036) and would be invisible exactly when it is needed.

    Remoteness is decided by ``DockerService.get_docker_cmd_prefix()``, which
    already knows that all of ``127.0.0.0/8`` counts as local -- reused rather
    than re-derived, because two disagreeing definitions of "is this remote" is
    what LDM-#1324 had to unpick for project discovery.
    """
    from ldm_core.config import get_active_target
    from ldm_core.docker_service import DockerService

    remote = []
    for path in project_paths:
        try:
            meta = manager.read_meta(path)
        except Exception:
            # A project whose meta cannot be read is the existing loops'
            # problem to report, not this announcement's.
            continue
        target_name = get_active_target(meta.get("target")).name
        if "--context" in DockerService.get_docker_cmd_prefix(target_name):
            remote.append((Path(path).name, target_name))

    if not remote:
        return

    pairs = ", ".join(f"{name} -> {node}" for name, node in remote)
    if len(remote) == 1:
        subject = "1 project targets"
    else:
        subject = f"{len(remote)} projects target"
    UI.info(
        f"{subject} a remote compute node ({pairs}); this may take longer "
        "than usual, and will wait if the node is asleep."
    )


class CommandResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


_LAST_COMMAND_FAILURE: tuple[str, CommandResult] | None = None


def last_command_failure() -> tuple[str, CommandResult] | None:
    """The most recent `run_command(check=False)` failure, or None.

    LDM-#1615: `check=False` returns `None` on a non-zero exit and on a
    timeout, and threw `result.stderr` away without recording it anywhere --
    so docker's own explanation of a failure could not reach the caller even
    when the caller wanted it.

    That is why LDM-#1603's `_docker_failure_detail`
    (`ldm_core/handlers/database.py`) never fired as intended: its
    `docker said:` branches read `.stderr`/`.stdout` off a
    `subprocess.CompletedProcess`, while `run_command` returns `str | None`.
    Observed against a mocked `docker stop` exiting 1 with
    "Error response from daemon: cannot stop container xyz: permission
    denied" -- `DockerService.stop` returned `None` and the detail line read
    "no output was captured". The branch was unreachable at every real call
    site; only the tests, which passed a `MagicMock` with a `.stderr`
    attribute, ever reached it.

    Returns `(command_string, CommandResult)`. The command string is included
    deliberately: a caller reading this after the fact needs to know *which*
    command the record belongs to, because it holds the last failure and not
    necessarily the one the caller just issued.
    """
    return _LAST_COMMAND_FAILURE


def _record_command_failure(
    display_cmd: str,
    returncode: int,
    stdout: Any,
    stderr: Any,
) -> None:
    """Records a `check=False` command failure for `last_command_failure()`.

    Also traces the exit code and stderr. `check=False` failures previously
    left nothing in `~/.ldm/last-command.log` beyond the `[CMD]` line, so a
    trace log from a failed run was indistinguishable from a successful one.
    """
    global _LAST_COMMAND_FAILURE  # noqa: PLW0603

    def _text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            return value.decode("utf-8", errors="ignore")
        except Exception:
            return str(value)

    result = CommandResult(
        returncode=returncode,
        stdout=_text(stdout).strip(),
        stderr=_text(stderr).strip(),
    )
    _LAST_COMMAND_FAILURE = (display_cmd, result)

    UI.trace(f"[EXIT {returncode}] {display_cmd}")
    if result.stderr:
        UI.trace(f"[STDERR] {result.stderr}")
    if result.stdout:
        UI.trace(f"[STDOUT] {result.stdout}")


_NO_RETRY = object()
"""Sentinel: this failure was not retried, so the caller reports it as before.

A plain ``None`` cannot say this -- ``run`` returns ``None`` legitimately (a
command with no captured output), so ``None`` would be indistinguishable from a
successful retry of such a command.
"""


class CommandRunner:
    def __init__(self, env: dict[str, str] | None = None):
        self.env = env

    def _retry_while_node_wakes(self, cmd, stderr, message, deadline, **kwargs):
        """Re-runs a remote command while its node may still be booting.

        Returns ``_NO_RETRY`` when this failure is not one to wait on, or when
        the budget is spent -- the caller then reports it exactly as before.
        """
        if _ssh_failure_reason(stderr) not in _SSH_TRANSIENT_REASONS:
            return _NO_RETRY

        now = time.monotonic()
        if deadline is None:
            budget = ssh_ready_budget()
            if budget <= 0:
                return _NO_RETRY
            deadline = now + budget
            # Said once, up front, and never silently: waiting without saying so
            # is the failure LDM-#1341 already had to fix on this same path.
            UI.info(
                f"{message} It may still be starting -- retrying for up to "
                f"{budget:.0f}s. Set {_SSH_READY_TIMEOUT_ENV}=0 to disable."
            )
        if now >= deadline:
            return _NO_RETRY

        time.sleep(min(_SSH_RETRY_DELAY, max(0.0, deadline - now)))
        if time.monotonic() >= deadline:
            return _NO_RETRY
        return self.run(cmd, _ssh_deadline=deadline, **kwargs)

    def run(  # noqa: C901, PLR0912, PLR0913, PLR0915
        self,
        cmd,
        shell: bool = False,
        capture_output: bool = True,
        check: bool = True,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        verbose: bool = False,
        stdout_file: Any = None,
        timeout: float | None = None,
        merge_stderr: bool = False,
        *,
        _ssh_deadline: float | None = None,
    ) -> str | None:
        resolved_env = dict(
            env
            if env is not None
            else (self.env if self.env is not None else os.environ)
        )

        resolved_env["DOCKER_CLI_HINTS"] = "false"
        if "DOCKER_API_VERSION" not in resolved_env:
            resolved_env["DOCKER_API_VERSION"] = "1.44"

        # LDM-#1090: DOCKER_HOST -- often inherited from the calling shell
        # (e.g. Colima's `eval $(colima env)`) -- takes precedence over
        # --context per Docker CLI's own connection-resolution rules,
        # silently redirecting a deliberately-targeted remote --context
        # command back to whatever socket DOCKER_HOST points at. Every
        # DockerService.get_docker_cmd_prefix() call site relies on
        # --context alone to redirect to a remote node, with no explicit
        # env= override of its own -- strip DOCKER_HOST here, once,
        # whenever a command explicitly requests a Docker context, so
        # --context actually wins regardless of what the caller's shell
        # happened to export.
        if isinstance(cmd, list) and "--context" in cmd:
            resolved_env.pop("DOCKER_HOST", None)

        # Hardening: Sanitize if shell is enabled
        if shell:
            cmd = _sanitize_shell_command(cmd)

        # Automatically resolve absolute paths for list-based commands (resolves Bandit B607)
        if isinstance(cmd, list) and len(cmd) > 0 and not shell:
            executable = shutil.which(cmd[0])
            if executable:
                cmd[0] = executable

        display_cmd = UI.redact(" ".join(cmd) if isinstance(cmd, list) else cmd)
        UI.trace(f"[CMD] {display_cmd}")
        if verbose:
            UI.debug(f"Executing: {display_cmd}")

        try:
            # If stdout_file is provided, route stdout to the file descriptor and capture stderr separately.
            # Otherwise, we use capture_output.
            stdout_dest = (
                stdout_file
                if stdout_file
                else (subprocess.PIPE if capture_output else None)
            )
            # LDM-#2188: `merge_stderr` folds the child's stderr into the
            # returned string. This function returns stdout only, and a caller
            # scanning output for a marker has no way to know the marker is on
            # the other stream -- Tomcat writes its startup lines through juli
            # to stderr, so the readiness scan could not see
            # `Catalina.start Server startup in` at all, and `ready_by_logs`
            # has never fired since it was written.
            #
            # Opt-in, and deliberately not the default: hundreds of call sites
            # parse the return value, and folding diagnostics into it would
            # corrupt every one that expects clean stdout.
            if merge_stderr and (capture_output or stdout_file):
                stderr_dest: Any = subprocess.STDOUT
            else:
                stderr_dest = (
                    subprocess.PIPE if (capture_output or stdout_file) else None
                )

            # Bandit: B602 (shell=True) is used for complex commands where needed,
            # B603 (subprocess_without_shell_equals_true) is safe as we now use absolute paths.
            result = subprocess.run(  # nosec B602 B603
                cmd,
                shell=shell,
                stdout=stdout_dest,
                stderr=stderr_dest,
                check=check,
                env=resolved_env,
                cwd=cwd,
                timeout=timeout,
            )

            if result.returncode != 0 and not check:
                # LDM-#1615: record before discarding. This is the branch that
                # made `ldm db stop`'s CI failures undiagnosable.
                _record_command_failure(
                    display_cmd, result.returncode, result.stdout, result.stderr
                )
                return None

            if stdout_file:
                return ""

            stdout_str = ""
            if result.stdout:
                stdout_str = (
                    result.stdout
                    if isinstance(result.stdout, str)
                    else result.stdout.decode("utf-8", errors="ignore")
                )
            stdout_str = stdout_str.strip()
            if stdout_str:
                UI.trace(f"[STDOUT] {stdout_str}")
            return stdout_str

        except subprocess.TimeoutExpired as e:
            if not check:
                # LDM-#1615: `check=False` returns None for a timeout exactly
                # as it does for a non-zero exit, so the caller cannot tell
                # them apart. Record which it was.
                _record_command_failure(
                    display_cmd,
                    124,
                    e.stdout,
                    f"Command timed out after {e.timeout}s.",
                )
                return None
            cmd_str = UI.redact(" ".join(cmd) if isinstance(cmd, list) else cmd)
            UI.error(f"Command timed out after {e.timeout}s: {cmd_str}")
            UI.trace(f"[ERROR] Timeout after {e.timeout}s")
            sys.exit(124)
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            # LDM-#1615: this branch sits OUTSIDE the `if check:` guard below,
            # which reads as deliberate but is unreachable under `check=False`:
            # `subprocess.run(check=False)` never raises CalledProcessError, so
            # a child exiting 130 returns normally and is handled by the
            # `returncode != 0 and not check` branch above. It fires only for
            # `check=True` callers. Recorded rather than moved -- relocating it
            # would change control flow on the interrupt path, which is one of
            # the paths under investigation, for no behavioural gain. The
            # `FileNotFoundError` half of the tuple genuinely does arrive under
            # `check=False`, and correctly falls through to `return None`.
            if isinstance(e, subprocess.CalledProcessError) and e.returncode == 130:
                raise KeyboardInterrupt()

            if check:
                # Provide a clean, user-friendly error message instead of a stack trace
                # Use redaction to protect sensitive info in the error log
                cmd_str = UI.redact(" ".join(cmd) if isinstance(cmd, list) else cmd)

                if isinstance(e, FileNotFoundError):
                    UI.error(
                        f"Command not found: {cmd[0] if isinstance(cmd, list) else cmd}"
                    )
                    sys.exit(127)

                err_details = ""
                if e.stderr:
                    err_details = (
                        e.stderr
                        if isinstance(e.stderr, str)
                        else e.stderr.decode("utf-8", errors="ignore")
                    )

                # LDM-#1345: a node we cannot reach gets a diagnosis rather than
                # the whole HTTP/SSH blob. Unrecognised failures fall through and
                # print stderr verbatim, because for most commands stderr *is*
                # the useful output.
                diagnosis = diagnose_remote_context_failure(cmd, err_details)
                if diagnosis:
                    message, tip = diagnosis

                    # LDM-#1863: retry a *transport* failure while the node may
                    # still be coming up. Safe precisely here and nowhere else:
                    # this branch is only reached for "error during connect",
                    # which means SSH never carried the command, so the remote
                    # side provably did not run it. Retrying a command that had
                    # begun executing would risk doing it twice.
                    retried = self._retry_while_node_wakes(
                        cmd,
                        err_details,
                        message,
                        _ssh_deadline,
                        # Forwarded unchanged from this same call; the value is
                        # the caller's, not a literal True. Same annotation as
                        # run_command's own forward below.
                        shell=shell,  # nosec B604
                        capture_output=capture_output,
                        check=check,
                        env=env,
                        cwd=cwd,
                        verbose=verbose,
                        stdout_file=stdout_file,
                        timeout=timeout,
                    )
                    if retried is not _NO_RETRY:
                        return retried

                    UI.error(message, tip=tip)
                    UI.trace(f"[ERROR] Exit {e.returncode}")
                    UI.trace(f"[STDERR] {err_details.strip()}")
                    UI.detail(f"Failed command: {cmd_str}")
                    UI.detail(f"Underlying error: {err_details.strip()}")
                    sys.exit(e.returncode)

                # LDM-#1906: the stderr below is kept -- it names the path
                # that filled. Only the remedy was missing.
                UI.error(
                    f"Command failed (Exit {e.returncode}): {cmd_str}",
                    # LDM-#2036: first tip that recognises the failure wins.
                    # Each returns None for anything it does not recognise, so
                    # order expresses specificity, not precedence.
                    tip=(
                        disk_space_tip(cmd, err_details)
                        or reserved_port_tip(cmd, err_details)
                    ),
                )
                UI.trace(f"[ERROR] Exit {e.returncode}")
                if err_details:
                    UI.trace(f"[STDERR] {err_details.strip()}")
                    try:
                        print(
                            f"{UI.WHITE}Error Details:{UI.COLOR_OFF} {err_details.strip()}"
                        )
                    except Exception:
                        try:
                            encoding = sys.stdout.encoding or "utf-8"
                            safe_details = err_details.encode(
                                encoding, errors="backslashreplace"
                            ).decode(encoding)
                            print(
                                f"{UI.WHITE}Error Details (Safe):{UI.COLOR_OFF} {safe_details.strip()}"
                            )
                        except Exception:
                            pass
                sys.exit(e.returncode)
            return None
        except KeyboardInterrupt:
            # Standardize exit behavior on Ctrl+C to 130
            #
            # LDM-#1615: this was `UI.detail`, which prints only under
            # --info/--verbose (ldm_core/ui.py), so exit 130 from here
            # produced *no output at all* under a plain invocation. It is one
            # of the silent non-zero exit paths out of `ldm db stop`, and a
            # non-zero exit with nothing on either stream is undiagnosable by
            # construction. `UI.warning` is unconditional.
            UI.warning("Execution interrupted by user; exiting 130.")
            sys.exit(130)


class DryRunCommandRunner(CommandRunner):
    def run(  # noqa: PLR0913
        self,
        cmd,
        shell: bool = False,
        capture_output: bool = True,
        check: bool = True,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        verbose: bool = False,
        stdout_file: Any = None,
        timeout: float | None = None,
        merge_stderr: bool = False,
        *,
        _ssh_deadline: float | None = None,
    ) -> str | None:
        # `merge_stderr` accepted and ignored for the same reason as
        # `_ssh_deadline` below: a dry run produces no streams to merge
        # (LDM-#2188).
        del merge_stderr
        # Accepted and ignored: a dry run never executes, so it never reaches
        # the transport-retry path. It is in the signature because the
        # supertype has it -- a caller holding a CommandRunner must be able to
        # pass it whichever runner is behind the reference.
        del _ssh_deadline
        display_cmd = UI.redact(" ".join(cmd) if isinstance(cmd, list) else cmd)
        cmd_str = " ".join(cmd) if isinstance(cmd, list) else cmd
        UI.detail(f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {display_cmd}")
        mock_output = ""
        if "MemTotal" in cmd_str:
            mock_output = "17179869184"
        elif "{{json .}}" in cmd_str or "info --format {{json" in cmd_str:
            mock_output = '{"MemTotal": 17179869184}'
        elif "context show" in cmd_str:
            mock_output = "default"
        elif "docker inspect" in cmd_str:
            if "{{.State.Status}}" in cmd_str or "{{.State.Health.Status}}" in cmd_str:
                mock_output = "running"
            else:
                mock_output = "[]"
        return mock_output


_CURRENT_RUNNER: CommandRunner | None = None


def get_runner() -> CommandRunner:
    if _CURRENT_RUNNER is not None:
        return _CURRENT_RUNNER
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        return DryRunCommandRunner()
    return CommandRunner()


def set_runner(runner: CommandRunner | None) -> None:
    global _CURRENT_RUNNER  # noqa: PLW0603
    _CURRENT_RUNNER = runner


def run_command(  # noqa: PLR0913
    cmd,
    shell: bool = False,
    capture_output: bool = True,
    check: bool = True,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    verbose: bool = False,
    stdout_file: Any = None,
    timeout: float | None = None,
    merge_stderr: bool = False,
) -> str | None:
    return get_runner().run(
        cmd,
        shell=shell,  # nosec B604
        capture_output=capture_output,
        check=check,
        env=env,
        cwd=cwd,
        verbose=verbose,
        stdout_file=stdout_file,
        timeout=timeout,
        merge_stderr=merge_stderr,
    )


#: Retry budget for every outbound HTTP fetch. Deliberately a constant, not a
#: parameter (LDM-#1905): no caller has ever varied it, and `_fetch_with_retry`
#: is module-private with two same-file call sites, so none could. Its sibling
#: `timeout` IS varied by both callers (15 and 30) -- that is the difference
#: between a knob that earns its keep and a false affordance.
_FETCH_MAX_RETRIES = 3


def _fetch_with_retry(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
) -> requests.Response | None:
    """Fetches a URL with retries, handling rate limits (429) and transient errors."""
    import random

    if headers is None:
        headers = {}

    # Default to generic User-Agent if not specified
    if "User-Agent" not in headers:
        headers["User-Agent"] = "Mozilla/5.0"

    for attempt in range(_FETCH_MAX_RETRIES):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", 5))
                UI.debug(f"Rate limited (429) on {url}. Retrying in {retry_after}s...")
                time.sleep(retry_after)
                continue

            response.raise_for_status()
            return response
        except requests.RequestException as e:
            if attempt == _FETCH_MAX_RETRIES - 1:
                UI.debug(f"Request failed after {_FETCH_MAX_RETRIES} attempts: {e}")
                return None
            # Exponential backoff with random jitter
            wait = 0.5 * (2**attempt) + random.uniform(0, 0.1)
            UI.debug(f"Transient error fetching {url}: {e}. Retrying in {wait:.2f}s...")
            time.sleep(wait)
    return None


def get_json(url):
    try:
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Invalid URL scheme: {url}")

        response = _fetch_with_retry(url, timeout=15)
        if response is not None:
            return response.json()
    except Exception as e:
        UI.error(f"Failed to fetch data: {e}")
    return None


def get_raw(url):
    """Fetches raw text from a URL."""
    try:
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Invalid URL scheme: {url}")

        response = _fetch_with_retry(url, timeout=30)
        if response is not None:
            return response.text
    except Exception as e:
        UI.error(f"Failed to fetch data: {e}")
    return None


def safe_write_text(path, content, encoding="utf-8", mode=None):
    """Atomically writes text to a file using a temporary file and robust replacement."""
    path = Path(path).resolve()
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(f"{UI.BYELLOW}[DRY RUN] Would write file:{UI.COLOR_OFF} {path}")
        _DRY_RUN_VFS[str(path)] = content
        return
    tmp_path = path.with_suffix(".tmp" + path.suffix)
    try:
        if mode is not None:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            fd = os.open(tmp_path, flags, mode)
            with open(fd, "w", encoding=encoding) as f:
                f.write(content)
        else:
            tmp_path.write_text(content, encoding=encoding)

        # Robust replacement with retries (for Windows file locking)
        # and fallback (for permission nuances in CI)
        max_retries = 3
        for i in range(max_retries):
            try:
                shutil.move(str(tmp_path), str(path))
                if (
                    mode is not None
                    and platform.system().lower() != "windows"
                    and path.exists()
                ):
                    path.chmod(mode)
                return
            except (OSError, PermissionError) as e:
                if i == max_retries - 1:
                    # Final attempt: manual copy and unlink (robust for cross-user permissions)
                    try:
                        shutil.copyfile(tmp_path, path)
                        tmp_path.unlink()
                        return
                    except Exception:
                        raise e
                time.sleep(0.1)
    except Exception as e:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise e


def _fixup_unix_permissions(path):
    """
    Ensures a file is writable by Liferay (UID 1000) and world-readable/writable on Unix.
    This prevents 'Unable to write' errors in Liferay's AutoDeployScanner when LDM
    is running as root (e.g., in CI environments).
    """
    if platform.system().lower() == "windows":
        return

    path_obj = Path(path)
    if not path_obj.exists():
        return

    with contextlib.suppress(OSError):
        # 1. Broaden permissions: ensure rw-rw-rw- (666) while preserving execute bits
        current_mode = path_obj.stat().st_mode
        path_obj.chmod(current_mode | 0o666)

        # 2. Handover ownership: if running as root, proactively chown to Liferay UID 1000
        if hasattr(os, "getuid") and os.getuid() == 0:
            os.chown(path, 1000, 1000)


def safe_copy(src, dst):
    """Copies a file safely, ignoring metadata preservation errors (EPERM/OSError)."""
    try:
        if Path(src).resolve() == Path(dst).resolve():
            return
    except Exception:
        pass
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(f"{UI.BYELLOW}[DRY RUN] Would copy:{UI.COLOR_OFF} {src} -> {dst}")
        return
    try:
        shutil.copyfile(src, dst)

        # Try to copy permissions/mode, but ignore if it fails (common for cross-user files)
        with contextlib.suppress(OSError, PermissionError):
            shutil.copymode(src, dst)

        _fixup_unix_permissions(dst)
    except Exception as e:
        raise e


def atomic_copy(src, dst):
    """
    Copies a file to a temporary location and then moves it to the destination
    atomically within the same filesystem. This prevents 'partial file' reads
    by Liferay's auto-deployer.
    """
    dst_path = Path(dst).resolve()
    # Create a hidden temp file in the same directory to ensure same filesystem rename.
    # Liferay ignores files starting with a dot, allowing us to perform fixups
    # in-place without triggering the scanner.
    tmp_dst = dst_path.parent / f".{dst_path.name}.tmp"

    try:
        # 1. Perform safe copy to hidden temp file
        # This already calls _fixup_unix_permissions(tmp_dst)
        safe_copy(src, tmp_dst)

        # 2. Atomic rename to final destination with retries
        max_retries = 3
        for i in range(max_retries):
            try:
                # We rename the perfectly-permissioned file into its final place.
                # Since it's on the same filesystem, this is atomic.
                shutil.move(str(tmp_dst), str(dst_path))
                return
            except (OSError, PermissionError):
                if i == max_retries - 1:
                    # Final attempt: direct copy if rename is blocked (e.g. cross-device)
                    # Note: This loses atomicity but ensures the file is delivered
                    safe_copy(tmp_dst, dst_path)
                    with contextlib.suppress(OSError):
                        tmp_dst.unlink()
                    return
                time.sleep(0.1)
    except Exception as e:
        if tmp_dst.exists():
            with contextlib.suppress(OSError):
                tmp_dst.unlink()
        raise e


def safe_move(src, dst):
    """Moves a file safely, handling cross-filesystem and permission nuances."""
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(f"{UI.BYELLOW}[DRY RUN] Would move:{UI.COLOR_OFF} {src} -> {dst}")
        return
    # We follow the same atomic pattern for moves to ensure permissions are fixed
    # BEFORE the file becomes visible to any scanners.
    try:
        atomic_copy(src, dst)
        with contextlib.suppress(OSError, PermissionError):
            os.unlink(src)
    except (OSError, PermissionError):
        # Fallback for simple renames if they are definitely on the same device
        # and we can tolerate the permission fixup happening slightly after.
        try:
            shutil.move(str(src), str(dst))
            _fixup_unix_permissions(dst)
        except Exception as e:
            raise e


def github_token_source() -> str | None:
    """Which source supplied the token `get_github_token()` would return.

    LDM-#2098. Message-only, and it mirrors that function's precedence
    exactly -- if the two ever disagree the diagnostics point at the wrong
    credential, which is worse than saying nothing.

    The precedence matters to the user: `GITHUB_PAT` wins over
    `GITHUB_TOKEN` and over the `gh` CLI, so somebody with three
    credentials configured and an expired PAT gets 401s while holding two
    working ones, and nothing told them which was in play.
    """
    if os.environ.get("GITHUB_PAT"):
        return "GITHUB_PAT"
    if os.environ.get("GITHUB_TOKEN"):
        return "GITHUB_TOKEN"
    return "the gh CLI" if get_github_token() else None


def get_github_token() -> str | None:
    """Retrieve GitHub token from environment variables or gh CLI."""
    token = os.environ.get("GITHUB_PAT") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token

    try:
        import subprocess

        res = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return None


#: Sources whose credential GitHub has already rejected in this process, so the
#: warning is given once rather than on every lookup (LDM-#2347).
_rejected_credential_sources: set[str] = set()


def github_credential_advice(source) -> str:
    """How to fix a rejected credential from ``source`` (LDM-#2382).

    "Renew or unset" fits a variable, not the gh CLI's stored login.
    """
    if source == "the gh CLI":
        return (
            "Renew it with 'gh auth login', or run 'gh auth logout' so LDM "
            "stops using it"
        )
    return f"Renew or unset {source}"


def is_github_rate_limited(response) -> bool:
    """429, or a 403 whose rate-limit budget is spent."""
    if response.status_code == 429:
        return True
    headers = getattr(response, "headers", None) or {}
    return (
        response.status_code == 403 and str(headers.get("X-RateLimit-Remaining")) == "0"
    )


def github_get(url, headers=None, timeout=20, **kwargs):
    """GET a GitHub API URL anonymously, adding the user's credential only
    when the anonymous answer cannot be the real one.

    LDM-#2382. Every lookup LDM makes by default -- the update check, upgrade,
    seeds, public `.ldmp` releases -- is against a public repository. The
    credential was attached first (LDM-#726) only to lift the 60-an-hour
    anonymous rate limit, so a user's `gh` login went out on every daily
    update check, and an expired one made every lookup cost a 401 and a
    warning. Now the credential is read, and sent, only when the anonymous
    request is rate-limited or answers 404, which is how GitHub hides a
    private repository (LDM-#380).

    A rejected credential (401) warns once per source, on stderr so it cannot
    corrupt `--json` or `--slug` output (LDM-#2347). A rate-limited anonymous
    answer then stands; an anonymous 404 does not, because a private
    repository answers 404 too, so the 401 is returned instead.

    Returns ``(response, token)``. ``token`` is the credential the response was
    obtained with, or None when it was anonymous, so a follow-up download can
    reuse whichever one worked.
    """
    import requests

    base = dict(headers or {})
    anonymous = requests.get(url, headers=base, timeout=timeout, **kwargs)
    if anonymous.status_code != 404 and not is_github_rate_limited(anonymous):
        return anonymous, None

    token = get_github_token()
    if not token:
        return anonymous, None

    response = requests.get(
        url,
        headers={**base, "Authorization": f"token {token}"},
        timeout=timeout,
        **kwargs,
    )
    if response.status_code != 401:
        return response, token

    source = github_token_source() or "your environment"
    if source not in _rejected_credential_sources:
        _rejected_credential_sources.add(source)
        UI.warning(
            f"GitHub rejected the credential from {source} (HTTP 401), so "
            "LDM is continuing without it.",
            file=sys.stderr,
        )
        UI.warning(
            f"  Public releases still work. {github_credential_advice(source)}; "
            "private repositories need a valid one.",
            file=sys.stderr,
        )
    # After an anonymous 404 the repository may be private, so whether the
    # thing exists is unknown: report the 401, not "not found" (LDM-#2364).
    return (response if anonymous.status_code == 404 else anonymous), None


def child_process_environment():
    """A copy of os.environ minus this ldm's PyInstaller state.

    For any process that outlives this one, or that may start ldm again
    (LDM-#2411, LDM-#2708). A PyInstaller one-file build unpacks into
    %TEMP%\\_MEI... and exports variables (`_PYI_*`, and `_MEIPASS2` on older
    bootloaders) telling any PyInstaller program it starts to reuse that
    folder. Once this ldm.exe exits the folder is deleted, so a later ldm.exe
    started from that environment -- by the updater, or by an lfr-tunnel hook
    running `ldm tunnel-event` -- looks for python313.dll there and fails.
    `PYINSTALLER_RESET_ENVIRONMENT=1` is PyInstaller's documented switch for a
    frozen program launching another. On a non-frozen run none of the dropped
    variables exist, and the reset flag is ignored by everything else.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("_PYI_") and k != "_MEIPASS2"
    }
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def get_real_username():
    """The OS username of the person running LDM, even under sudo.

    `SUDO_USER`, then `USER`, then `getpass.getuser()`. Shared by
    `get_actual_home` and the project provenance fields (LDM-#2778), so a
    project created under `sudo` records the real user, not `root`, and finds
    the same home that user's state lives in.
    """
    import getpass

    return os.environ.get("SUDO_USER") or os.environ.get("USER") or getpass.getuser()


def get_actual_home():
    """Returns the home directory of the real user, even when running with sudo.

    LDM-#1349: `LDM_HOME` overrides everything else, and is the only way to
    redirect LDM's state directory (`<home>/.ldm`) from outside the process.

    Setting `HOME` is not sufficient and never was: on macOS this function
    reconstructs `/Users/<username>` from `SUDO_USER`/`USER`, so it ignores
    `HOME` entirely. That left subprocess-based tests with no way to isolate
    themselves -- and one of them runs `ldm prune --seeds --samples`, which
    deleted the developer's real ~1GB seed cache and sample cache on every
    suite run (#1349). In-process tests could patch this function; a
    subprocess could not be reached at all.

    The override is deliberately not restricted to test code. CI, containers
    and anyone wanting a non-default state directory need the same primitive,
    and a test-only switch would rot.
    """
    override = os.environ.get("LDM_HOME", "").strip()
    if override:
        return Path(override).expanduser()

    real_user = get_real_username()
    if platform.system().lower() == "darwin" and real_user:
        home = Path(f"/Users/{real_user}")
        if home.exists():
            return home
    return Path.home()


def global_common_dir():
    """Returns the global common folder, `<home>/.ldm/common`, whose files reach
    every project.

    `<home>` is `get_actual_home()`, so `LDM_HOME` redirects it. This is the
    only folder the properties cascade treats as layer 3 (LDM-#2451), and the
    one `ldm init-common` always targets (LDM-#2452). It deliberately does not
    use `get_common_dir()`, whose last resort is `./common` in the current
    directory when this folder does not exist yet -- the first-run case
    `init-common` exists for.
    """
    return get_actual_home() / ".ldm" / "common"


def safe_cwd():
    """Returns the current working directory safely, returning None if deleted."""
    try:
        return Path.cwd()
    except FileNotFoundError:
        return None


def open_browser(url):
    """Launches the system browser, with special handling for WSL to use the host browser."""
    # Safety: Do not open browser tabs during automated tests
    if os.getenv("LDM_TEST_MODE") == "true" or "unittest" in sys.modules:
        return True

    import webbrowser

    system = platform.system().lower()

    # 1. Detect WSL
    is_wsl = False
    if system == "linux":
        try:
            with open("/proc/version") as f:
                if "microsoft" in f.read().lower():
                    is_wsl = True
        except Exception:
            pass

    if is_wsl:
        # On WSL, use the Windows host's 'start' command to open the browser
        # We try to find cmd.exe even if it's not in the current Linux PATH
        cmd_exe = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
        if os.path.exists(cmd_exe):
            try:
                # Fix: Force cmd.exe to start from a safe Windows path (C:\) to avoid
                # "UNC paths are not supported" warnings when running from WSL.
                subprocess.run(
                    [cmd_exe, "/c", "start", url.replace("&", "^&")],
                    check=False,
                    cwd="/mnt/c",
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception:
                pass

        # If we are in WSL and cmd.exe failed or wasn't found
        UI.detail(
            f"Please open this URL in your Windows browser: {UI.CYAN}{url}{UI.COLOR_OFF}"
        )
        return False

    # 2. Standard Launch
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def validate_liferay_tag(tag):
    """
    Validates if a tag exists in Liferay's official releases.json.
    Returns True if valid, False if invalid, and True if the network request fails
    (to prevent blocking users during offline usage).
    """
    if not tag:
        return False

    url = LIFERAY_RELEASES_JSON_URL
    try:
        # Use a short timeout so we don't delay the CLI experience
        response = requests.get(url, headers={"User-Agent": "LDM-CLI"}, timeout=5)
        if response.status_code != 200:
            return True

        data = response.json()
        valid_tags = []
        for entry in data:
            entry_url = entry.get("url", "")
            if entry_url:
                # e.g., https://releases-cdn.liferay.com/dxp/2026.q1.7-lts -> 2026.q1.7-lts
                valid_tags.append(entry_url.split("/")[-1])

        # Some tags might not perfectly match the URL, so let's also check targetPlatformVersion
        for entry in data:
            target_plat = entry.get("targetPlatformVersion", "")
            if target_plat:
                valid_tags.append(target_plat)

        return tag in valid_tags
    except Exception:
        # Don't fail the tool if the network request fails (e.g. offline, rate limited)
        return True


def resolve_liferay_docker_tag(tag, manager=None):  # noqa: C901, PLR0912, PLR0915
    """
    Resolves a partial or user-supplied tag (e.g., '2026.q1.7', 'dxp-2026.q1.7')
    to the official Docker image tag (e.g., '2026.q1.7-lts') using releases.json.

    If offline or no match is found, falls back to applying configurable tag_heuristics.

    Returns (resolved_tag, is_portal) if resolved, otherwise (None, None).
    """
    if not tag:
        return None, None

    # Load tag heuristics rules
    heuristics = None
    if manager:
        heuristics = manager.defaults.get("tag_heuristics")
    else:
        # Avoid circular imports by loading config directly
        try:
            user_path = get_actual_home() / ".ldmrc"
            if user_path.exists():
                data = json.loads(user_path.read_text())
                defaults = data.get("defaults", {}) if "defaults" in data else data
                heuristics = defaults.get("tag_heuristics")
        except Exception:
            pass

    if heuristics is None:
        heuristics = {r"\.q1\.\d+$": "-lts"}

    def normalize(t):
        if not t:
            return ""
        return re.sub(r"^(dxp|portal)-", "", str(t)).lower().strip()

    normalized_query = normalize(tag)

    # 1. Check cache first
    cache_path = get_actual_home() / ".liferay_docker_cache.json"
    cache_key = f"resolve_tag_{tag}"
    if cache_path.exists():
        try:
            with open(cache_path) as f:
                cache = json.load(f)
                if cache_key in cache:
                    entry = cache[cache_key]
                    if time.time() - entry.get("timestamp", 0) < 86400:
                        return entry.get("tag"), entry.get("is_portal")
        except Exception:
            pass

    # 2. Fetch releases.json online
    url = LIFERAY_RELEASES_JSON_URL
    online_resolved_tag = None
    is_portal = False

    try:
        response = requests.get(url, headers={"User-Agent": "LDM-CLI"}, timeout=5)
        if response.status_code == 200:
            data = response.json()
            for entry in data:
                entry_url = entry.get("url", "")
                entry_tag = entry_url.split("/")[-1] if entry_url else ""
                entry_release_key = entry.get("releaseKey", "")
                entry_target_platform = entry.get("targetPlatformVersion", "")

                # Check if matches normalized or exact
                matches = False
                if tag in [
                    entry_tag,
                    entry_release_key,
                    entry_target_platform,
                ] or normalized_query in [
                    normalize(entry_tag),
                    normalize(entry_release_key),
                    normalize(entry_target_platform),
                ]:
                    matches = True

                if matches and entry_tag:
                    product = entry.get("product", "")
                    is_portal = (
                        product.lower() == "portal"
                        or "portal" in entry_url.lower()
                        or entry_release_key.startswith("portal-")
                    )
                    online_resolved_tag = entry_tag
                    break
    except Exception:
        pass

    # 3. If online success and resolved, cache and return
    if online_resolved_tag:
        try:
            cache = {}
            if cache_path.exists():
                with open(cache_path) as f:
                    cache = json.load(f)
            cache[cache_key] = {
                "tag": online_resolved_tag,
                "is_portal": is_portal,
                "timestamp": time.time(),
            }
            with open(cache_path, "w") as f:
                json.dump(cache, f)
        except Exception:
            pass
        return online_resolved_tag, is_portal

    # 4. If online check failed / returned no match, apply heuristics
    for pattern, suffix in heuristics.items():
        try:
            if re.search(pattern, normalized_query, re.IGNORECASE):
                if not normalized_query.endswith(suffix.lower()):
                    resolved_tag = f"{normalized_query}{suffix}"
                    is_portal = tag.lower().startswith("portal-")
                    return resolved_tag, is_portal
        except Exception:
            # Handle potential invalid regex in config
            pass

    return None, None


def _tag_discovery_sweeps(release_type, prefix_filter):
    """Server-side `&name=` filters to try, in order (LDM-#1647).

    `&name=` is a substring match, and each sweep is sized so that one pass
    enumerates a whole family rather than a recency window of it. Two of the
    old filters were simply wrong about the data:

    - `-qr` matches **zero** `liferay/dxp` tags. A Quarterly Release is
      named `2026.q3.2`; there is no `-qr` suffix anywhere in the registry,
      so the option could never resolve. Quarterly tags share no suffix
      either, hence the `.q` sweep.
    - the unfiltered sweep is 7049 tags deep, far past any page ceiling, so
      `any` must look for quarterly tags explicitly instead of hoping they
      appear in the window.
    """
    if prefix_filter:
        return [prefix_filter]
    if release_type in ("lts", "u"):
        return [f"-{release_type}"]
    if release_type in ("nightly", "master"):
        return ["nightly"]
    if release_type == "qr":
        return [".q"]
    # `any`: quarterly first, then everything (portal has no quarterly tags).
    return [".q", None]


def _accept_discovered_tag(name, release_type, prefix_filter):
    """Whether `name` is a releasable tag of the requested family.

    Rejects the decorated variants that sit beside every real tag
    (`-slim`, `-d10.0.84-20260903131313`) by anchoring on the tag patterns,
    which is also why `nightly` needs its own: the old
    `"nightly" in name` test admitted 3596 build-stamped nightlies and let
    the natural sort crown one from 2021.
    """
    if prefix_filter and not name.startswith(prefix_filter):
        return False

    if release_type in ("nightly", "master"):
        return bool(re.match(NIGHTLY_TAG_PATTERN, name))

    is_release = bool(re.match(TAG_PATTERN, name) or re.match(LEGACY_TAG_PATTERN, name))
    if release_type == "lts":
        return is_release and "-lts" in name
    if release_type == "u":
        return is_release and "-u" in name
    if release_type == "qr":
        return bool(re.match(TAG_PATTERN, name))
    return is_release


def _fallback_release_tags(api_url, release_type, prefix_filter):
    """Candidate tags from `releases.json`, when the registry answered nothing.

    LDM-#1648: the previous fallback read
    `releases-cdn.liferay.com/tools/workspace/.product_info.json`, described in
    the code as "a robust secondary/fast source". It could not be one: fetched
    2026-09-10 it held 322 entries ending at DXP 7.4-u112 / Portal 7.4-ga112
    (bundle URLs dated 2024-02), and **zero** of its 321 image tags match any
    quarterly release. It was also one flat document of dxp *and* portal
    images, so it answered `--portal` lookups with `liferay/dxp` tags.

    `releases.json` is the document `resolve_liferay_docker_tag` already
    consumes. Each entry's `url` ends in exactly the Docker tag -- verified
    across all four families, which is why nothing here reconstructs a tag from
    parts (`releaseKey` would get portal wrong: `portal-7.4-ga132` against a
    registry tag of `7.4.3.132-ga132`):

        dxp/2026.q3.2         dxp/2026.q1.12-lts
        dxp/7.4.13-u112       portal/7.4.3.132-ga132

    It cannot serve `nightly` (unpublished builds are not releases) and lags
    the `-u` line, which is inherent to a release index rather than a fix owed.
    """
    expected_product = "portal" if "portal" in api_url.lower() else "dxp"

    tags = []
    try:
        raw = get_raw(LIFERAY_RELEASES_JSON_URL)
        if not raw:
            return []
        for entry in json.loads(raw):
            if not isinstance(entry, dict):
                continue
            if str(entry.get("product", "")).strip().lower() != expected_product:
                continue
            tag = str(entry.get("url", "")).rstrip("/").rsplit("/", 1)[-1]
            if tag and _accept_discovered_tag(tag, release_type, prefix_filter):
                tags.append(tag)
    except Exception:
        return []
    return tags


def _is_inactive_registry_tag(api_url, tag):
    """Whether the registry reports `tag` as withdrawn (LDM-#1649).

    `liferay/dxp:7.4.13-u999` is a real tag, published 2025-05-14 between the
    u12x releases, carrying a single amd64 image. On a version sort it beats
    the true newest update release `7.4.13-u152`, and nothing about the *name*
    says it should not. The registry does say so, explicitly:

        7.4.13-u999   tag_status='inactive'   images=['inactive']  (1 image)
        7.4.13-u152   tag_status='active'     images=['active']    (2 images)

    **Fails open by design.** Every uncertain outcome -- a non-Docker-Hub
    source, an unreachable registry, an unparseable body, a tag with no image
    list -- returns False and keeps the candidate. A network hiccup discarding
    the correct answer would be a worse bug than the one this fixes, so this
    only ever rejects on a positive statement of inactivity.
    """
    # Compare the parsed hostname rather than searching the string for it:
    # `hub.docker.com` can sit anywhere in a URL (a path, a query parameter,
    # a look-alike host), so a substring test is not a host test.
    if urlparse(api_url).hostname != DOCKER_HUB_HOST:
        return False

    base, _, _ = api_url.partition("/tags")
    raw = get_raw(f"{base}/tags/{tag}")

    data = None
    if raw:
        with contextlib.suppress(Exception):
            data = json.loads(raw)
    if not isinstance(data, dict):
        return False

    if str(data.get("tag_status", "")).strip().lower() == "inactive":
        return True

    images = data.get("images")
    if not isinstance(images, list) or not images:
        return False
    return all(
        isinstance(image, dict)
        and str(image.get("status", "")).strip().lower() == "inactive"
        for image in images
    )


def discover_latest_tag(  # noqa: C901, PLR0912, PLR0915
    api_url, release_type="any", prefix_filter=None, verbose=False, refresh=False
):
    cache_path = get_actual_home() / ".liferay_docker_cache.json"
    cache_key = f"{api_url}_{release_type}_{prefix_filter}"

    if not refresh and cache_path.exists():
        try:
            with open(cache_path) as f:
                cache = json.load(f)
                if cache_key in cache:
                    entry = cache[cache_key]
                    if time.time() - entry.get("timestamp", 0) < 86400:
                        val = entry.get("tag")
                        if val:
                            return val
        except Exception:
            pass

    if verbose:
        print("Initial tag discovery (this may take a some seconds)...")
    start_time = time.time()

    if prefix_filter:
        prefix_filter = prefix_filter.lower()

    # Fetch from the Primary API (Docker Hub or releases.liferay.com). The
    # releases.json fallback below is consulted only if this finds nothing --
    # LDM-#1648: it used to be fetched eagerly on every single discovery, one
    # guaranteed request whose result was thrown away whenever the registry
    # answered normally (which is almost always).
    #
    # LDM-#1647: newest-first is `ordering=last_updated`, NOT
    # `ordering=-last_updated`. Docker Hub inverts the DRF convention, so the
    # signed form asked for the *oldest* tags: the window was 300 tags from
    # 2018-2020, none of which any discovery pattern accepts. `lts` survived
    # only because `&name=-lts` narrows the repository to 186 tags, so the
    # window covered the whole family and the order stopped mattering.
    base_url = api_url.replace("ordering=name", "ordering=last_updated")

    tags: list[str] = []
    page = 0

    for api_filter in _tag_discovery_sweeps(release_type, prefix_filter):
        url = base_url + (f"&name={api_filter}" if api_filter else "")

        sweep_page = 0
        while url and sweep_page < TAG_DISCOVERY_MAX_PAGES:
            sweep_page += 1
            page += 1
            if verbose:
                sys.stdout.write(f"\rFetching page {page}...")
                sys.stdout.flush()

            raw_data = get_raw(url)
            if not raw_data:
                break

            current_page_tags = []
            next_url = None

            if raw_data.strip().startswith("{"):
                # 1. Handle JSON (Docker Hub)
                try:
                    data = json.loads(raw_data)
                    for result in data.get("results", []):
                        current_page_tags.append(result["name"])
                    next_url = data.get("next")
                except Exception:
                    break
            else:
                # 2. Handle HTML (releases.liferay.com)
                # Find all links that look like version tags (directories)
                # Example: <li><a href="/dxp/7.4.13-u103" ...
                matches = re.findall(r'href="[^"]*/([^"/]+)"', raw_data)
                for m in matches:
                    current_page_tags.append(m)
                # HTML listings usually don't have "next" pages in the same way
                next_url = None

            tags.extend(
                name
                for name in current_page_tags
                if _accept_discovered_tag(name, release_type, prefix_filter)
            )

            url = next_url

        if tags:
            # The first sweep that yields anything wins; `any` only falls
            # through to the unfiltered sweep for a repository with no
            # quarterly tags at all (`liferay/portal`).
            break
        if verbose and sweep_page >= TAG_DISCOVERY_MAX_PAGES:
            print(
                f"\nSweep '{api_filter}' hit the {TAG_DISCOVERY_MAX_PAGES}-page "
                "ceiling without a match; results may be incomplete."
            )

    if not tags:
        # LDM-#1647: the fallback list used to be merged inside the fetch loop,
        # *after* the `if not raw_data: break` -- so a dead primary API
        # discarded the secondary source, the one case it exists for.
        tags = _fallback_release_tags(api_url, release_type, prefix_filter)

    # Deduplicate tags
    tags = list(set(tags))

    duration = time.time() - start_time
    if verbose:
        print(f"\nFetched {page} pages in {duration:.1f}s")

    def natural_sort_key(s):
        return [
            int(text) if text.isdigit() else text.lower()
            for text in re.split("([0-9]+)", s)
        ]

    # Rank by family before version: a quarterly release always wins over a
    # legacy `7.x` tag, so mixed candidate pools cannot be decided by numeric
    # coincidence.
    quarterly = [name for name in tags if re.match(TAG_PATTERN, name)]
    ranked = sorted(quarterly or tags, key=natural_sort_key)

    latest_tag = ""
    inactive_checks = 0
    while ranked:
        candidate = ranked.pop()
        if (
            inactive_checks < MAX_INACTIVE_TAG_CHECKS
            and LEGACY_UPDATE_TAG_SUFFIX.search(candidate)
            and _is_inactive_registry_tag(api_url, candidate)
        ):
            # LDM-#1649: a real tag that upstream has withdrawn. Skipping it is
            # only safe because the check fails *open* -- see the helper.
            inactive_checks += 1
            if verbose:
                UI.detail(f"Skipping {candidate}: withdrawn upstream (inactive).")
            continue
        latest_tag = candidate
        break

    if latest_tag:
        try:
            cache = {}
            if cache_path.exists():
                with open(cache_path) as f:
                    cache = json.load(f)
            cache[cache_key] = {"tag": latest_tag, "timestamp": time.time()}
            with open(cache_path, "w") as f:
                json.dump(cache, f)
        except Exception:
            pass

    return latest_tag if latest_tag != "" else None


def yaml_to_dict(content):
    """Parses YAML content using PyYAML."""
    import yaml

    try:
        return yaml.safe_load(content) or {}
    except Exception as e:
        UI.warning(f"Could not parse YAML content: {e}")
        return {}


def dict_to_yaml(d: dict, indent: int = 0) -> str:
    import yaml

    class BlockStyleDumper(yaml.SafeDumper):
        def increase_indent(self, flow=False, indentless=False):
            return super().increase_indent(flow=False, indentless=False)

    return yaml.dump(
        d,
        Dumper=BlockStyleDumper,
        default_flow_style=False,
        sort_keys=False,
    )


def check_port(port):
    """Checks if a TCP port is currently in use on the host."""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            # Try to connect to localhost on the given port
            if s.connect_ex(("127.0.0.1", int(port))) == 0:
                return True
    except Exception:
        pass
    return False


def is_within_root(path, root):
    try:
        path = Path(path).resolve()
        root = Path(root).resolve()
        return root in path.parents or path == root
    except Exception:
        return False


def try_parse_json(val_str: str) -> Any:
    """Attempts to parse a string as a JSON array or object.

    Returns the parsed structure, or the original string if parsing fails.
    """
    if (val_str.startswith("[") and val_str.endswith("]")) or (
        val_str.startswith("{") and val_str.endswith("}")
    ):
        try:
            import json

            return json.loads(val_str)
        except Exception:
            pass
    return val_str


def flat_meta_significant_lines(content: str) -> list[str]:
    """The lines of a legacy flat meta file that were meant to carry a key.

    Blank lines and `#` comments are part of the flat format and are expected
    to yield nothing, so a file made only of them is *silent*, not malformed.
    Every other line was supposed to hold a key and an `=` sign.

    LDM-#1629: this is the distinction between "this meta file says nothing"
    and "this is not a meta file", which the legacy parser could not draw --
    it skipped any line without an `=`, so a downloaded 404 page parsed to {}.
    """
    return [
        stripped
        for line in content.splitlines()
        if (stripped := line.strip()) and not stripped.startswith("#")
    ]


class MetaReadError(Exception):
    """A metadata file exists but could not be parsed.

    LDM-#1522: read_meta returns {} for an unreadable file, which is correct
    for a project directory -- a missing meta there is a normal state. It is
    wrong for a signed package manifest, where "says nothing" and "could not
    be read" must not look alike: the checks downstream are security controls,
    and one of them (db_type) is written `if db_type and ...`, so an empty dict
    satisfies it vacuously.

    Callers verifying a manifest pass strict=True and handle this.
    """


def read_meta(path, strict=False):  # noqa: C901, PLR0912, PLR0915
    """Reads LDM project metadata from a file (supports JSON and Flat formats).

    `path` is the metadata **file**, not the project directory -- use
    `resolve_meta_file_path()` or `BaseHandler.read_meta()` if you have a root.

    Three outcomes, and they are deliberately distinct (LDM-#1629):

    - **Absent** -- no file. `{}` non-strict, `MetaReadError` under strict.
    - **Silent** -- present but holding nothing to parse (empty, or only
      blanks and `#` comments). Always `{}`, in both modes: a zero-byte meta
      is a real state, and `snapshot/archive.py` reads its truthiness as
      "does this project carry metadata".
    - **Unparseable** -- present, holding content, and in neither supported
      format. `MetaReadError` under strict; a warning and `{}` otherwise.
    """
    meta: dict[str, Any] = {}
    path = Path(path)
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    resolved_path = str(path.resolve())
    if is_dry_run and resolved_path in _DRY_RUN_VFS:
        content = _DRY_RUN_VFS[resolved_path].strip()
        try:
            if content.startswith("{"):
                return json.loads(content)
            for line in content.splitlines():
                stripped_line = line.strip()
                if (
                    stripped_line
                    and not stripped_line.startswith("#")
                    and "=" in stripped_line
                ):
                    k, v_str = stripped_line.split("=", 1)
                    k, v_str = k.strip(), v_str.strip()
                    dry_val: Any = v_str
                    if v_str == "None":
                        dry_val = None
                    elif v_str.lower() == "true":
                        dry_val = True
                    elif v_str.lower() == "false":
                        dry_val = False
                    else:
                        dry_val = try_parse_json(v_str)
                    meta[k] = dry_val
            return meta
        except Exception as e:
            if strict:
                raise MetaReadError(f"Could not read dry-run metadata: {e}") from e
            UI.warning(f"Could not read dry-run metadata: {e}")
            return meta

    if not path.exists():
        if strict:
            raise MetaReadError(f"No metadata file at {path}")
        return meta

    try:
        # LDM-#2287: utf-8-sig, so a meta saved with a byte-order mark
        # (Windows PowerShell 5.1, older Notepad) is not read as "no metadata".
        content = path.read_text(encoding="utf-8-sig").strip()
        if content.startswith("{"):
            meta = json.loads(content)
        else:
            for line in content.splitlines():
                stripped_line = line.strip()
                if (
                    stripped_line
                    and not stripped_line.startswith("#")
                    and "=" in stripped_line
                ):
                    k, v_str = stripped_line.split("=", 1)
                    k, v_str = k.strip(), v_str.strip()
                    v: Any = v_str
                    if v_str == "None":
                        v = None
                    elif v_str.lower() == "true":
                        v = True
                    elif v_str.lower() == "false":
                        v = False
                    else:
                        v = try_parse_json(v_str)
                    meta[k] = v
            if meta:
                # Silently auto-upgrade the legacy flat file to JSON format
                try:
                    write_meta(path, meta)
                except Exception:
                    pass
            elif flat_meta_significant_lines(content):
                # LDM-#1629: the file had lines that were supposed to be
                # `key=value` and none of them were, so this is not a meta
                # file in either format -- a downloaded 404 page being the
                # case that matters. Raised into the handler below so strict
                # and non-strict callers are dispatched exactly as they
                # already are for malformed JSON: strict gets a
                # MetaReadError, non-strict gets a warning and {}.
                #
                # Deliberately *before* the auto-upgrade above rather than
                # after: writing {} over content LDM could not parse
                # destroys the evidence, and until now it did (measured on
                # `<html>404</html>`, which was replaced with `{}` on read).
                # The JSON branch has always left an unparseable file alone.
                raise MetaReadError(
                    "content is in neither the JSON object format nor the "
                    "legacy flat key-value format"
                )
    except Exception as e:
        if strict:
            raise MetaReadError(f"Could not read metadata at {path}: {e}") from e
        UI.warning(f"Could not read metadata at {path}: {e}")

    # Schema Validation (Hardening)
    # Ensure mandatory fields are present and valid to prevent runtime crashes
    required_keys = ["container_name", "tag", "db_type"]
    missing = [k for k in required_keys if k not in meta]
    if missing and path.name == ".liferay-docker.meta":
        # Don't warn for internal meta files or temporary ones
        UI.warning(f"Metadata in {path} is missing required keys: {', '.join(missing)}")

    # Type/Value validation for critical fields
    if meta.get("port") and not str(meta["port"]).isdigit():
        UI.warning(
            f"Invalid port value in {path}: {meta['port']}. Falling back to 8080."
        )
        meta["port"] = 8080
        # LDM-#1119: without this, a one-time corruption (e.g. a stray test
        # double's repr somehow persisted into a real meta file) re-prints
        # this warning on every single subsequent read forever, since
        # nothing ever corrects the file on disk -- self-heal by writing
        # the fix back, matching the legacy-format auto-upgrade above.
        # Read-only callers (e.g. scanning many projects for `ldm list`)
        # must not be broken by a failed write here, so this is best-effort.
        with contextlib.suppress(Exception):
            write_meta(path, meta)

    return meta


def resolve_meta_file_path(path) -> Path:
    """Resolves a project root directory (or an already-specific meta file
    path) to the actual metadata file path, preserving an existing
    alternate filename (`.liferay-docker.meta`) if present.

    `write_meta()` below treats `path` literally as the file to write --
    passing it a bare project directory silently clobbers that directory
    with a file (exactly the bug this function exists to prevent; see
    LDM-#1147 Phase 2). Shared by `BaseHandler.write_meta()` and
    `resolve_target_context()`'s pinning write-back so both agree on the
    same file.
    """
    p = Path(path)
    if p.name in ["meta", ".liferay-docker.meta", ".ldm.meta"] or p.suffix == ".meta":
        return p
    target = p / "meta"
    if (p / ".liferay-docker.meta").exists():
        target = p / ".liferay-docker.meta"
    return target


def write_meta(path, meta):
    """Writes project metadata to a file (atomically). `path` must already
    be the specific meta file path -- use `resolve_meta_file_path()` first
    if you only have a project root directory."""
    path = Path(path)
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        import json

        content = json.dumps(meta, indent=4, sort_keys=True)
        UI.detail(
            f"{UI.BYELLOW}[DRY RUN] Would write metadata file:{UI.COLOR_OFF} {path}"
        )
        _DRY_RUN_VFS[str(path.resolve())] = content
        return
    try:
        # Use a more explicit tmp name to avoid issues with double suffixes
        tmp_path = path.parent / f"{path.name}.tmp"

        # Ensure parent directory exists
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(tmp_path, "w", encoding="utf-8") as f:
            import json

            json.dump(meta, f, indent=4, sort_keys=True)

        # macOS filesystem sometimes has race conditions with renames in temp dirs
        max_retries = 3
        for i in range(max_retries):
            try:
                shutil.move(str(tmp_path), str(path))
                break
            except (OSError, PermissionError) as e:
                if i == max_retries - 1:
                    # Final attempt: manual copy and unlink (robust for cross-user permissions)
                    try:
                        shutil.copyfile(tmp_path, path)
                        tmp_path.unlink()
                        break
                    except Exception:
                        raise e
                time.sleep(0.1)
    except Exception as e:
        UI.warning(f"Could not write metadata at {path}: {e}")


def project_meta_file(path):
    """Returns the metadata file inside `path`, or None if there is none.

    LDM-#1324: a single definition of "this directory carries project
    metadata", used by *both* the directory scan and registry validation in
    `find_dxp_roots`. Those two previously disagreed -- the scan accepted
    `meta`, `.liferay-docker.meta` and `.ldm.meta`, while the registry path
    accepted only the first two -- so a project written with `.ldm.meta` was
    discoverable by one route and silently invisible to the other.
    """
    from ldm_core.constants import PROJECT_META_FILE

    for candidate in (PROJECT_META_FILE, ".liferay-docker.meta", ".ldm.meta"):
        found = Path(path) / candidate
        if found.exists():
            return found
    return None


def is_valid_project_dir(path, allow_structural=True):
    """True when `path` looks like an LDM project (LDM-#1324).

    `allow_structural` covers the pre-metadata layout -- a directory holding
    both `files/` and `deploy/`. It is disabled when scanning the user's home
    directory, where those names are far too generic to be evidence of
    anything, which is the one place the two original definitions were
    deliberately different rather than accidentally so.
    """
    path = Path(path)
    if not path.is_dir():
        return False
    if project_meta_file(path) is not None:
        return True
    if allow_structural:
        return (path / "files").exists() and (path / "deploy").exists()
    return False


def find_dxp_roots(search_dir=None):  # noqa: C901, PLR0912, PLR0915
    """Discovers LDM projects in the target directory by looking for metadata or specific structure."""
    from ldm_core.constants import REGISTRY_FILE

    actual_home = get_actual_home()
    search_dirs = []

    # Check for LDM_WORKSPACE environment variable
    custom_workspace = os.environ.get("LDM_WORKSPACE")

    # Priority 1: Specific directory provided
    if search_dir:
        search_dirs.append(Path(search_dir))
    # Priority 2: Isolated workspace (Exclusive search)
    elif custom_workspace:
        # IMPORTANT: If LDM_WORKSPACE is set, we ONLY search that directory
        # to support true isolation in tests and dev environments.
        search_dirs = [Path(custom_workspace).expanduser().resolve()]
    # Priority 3: Default discovery logic (Multiple paths)
    else:
        cwd = safe_cwd()
        if cwd:
            search_dirs.append(cwd)

        # Common default locations
        for common in [actual_home / "ldm", Path("/Volumes/SanDisk/ldm")]:
            if common.exists() and common.is_dir():
                search_dirs.append(common)

    roots = []
    seen_paths = set()
    # LDM-#1324: projects the directory scan finds, for reconciliation below.
    discovered_by_scan: list[tuple[Path, dict]] = []

    # Priority 4: Global Registry (Pruning & Inclusion)
    registry_path = actual_home / ".ldm" / REGISTRY_FILE
    if registry_path.exists():
        try:
            registry = json.loads(registry_path.read_text())
            dirty = False
            for name, data in list(registry.items()):
                path_str = data.get("path") if isinstance(data, dict) else data
                if path_str:
                    item = Path(path_str)
                    if item.exists() and item.is_dir():
                        abs_path = item.resolve()
                        if abs_path not in seen_paths:
                            # LDM-#1324: validated through the shared helper so
                            # the registry and the scan cannot disagree about
                            # what counts as a project.
                            meta_file = project_meta_file(item)

                            if meta_file is None:
                                # Registered, still on disk, but no longer a
                                # project. Previously this was skipped in
                                # silence and the stale entry kept forever;
                                # only a vanished path was ever pruned.
                                del registry[name]
                                dirty = True
                            else:
                                meta = read_meta(meta_file)
                                last_seen = (
                                    data.get("last_seen")
                                    if isinstance(data, dict)
                                    else None
                                )
                                roots.append(
                                    {
                                        "path": item,
                                        "version": meta.get("tag") or "unknown",
                                        "last_seen": last_seen,
                                    }
                                )
                                seen_paths.add(abs_path)
                    else:
                        # Path no longer exists, prune it
                        del registry[name]
                        dirty = True

            if dirty:
                safe_write_text(registry_path, json.dumps(registry, indent=4))
        except Exception:  # nosec B110
            pass

    for s_dir in search_dirs:
        if not s_dir.exists() or not s_dir.is_dir():
            continue

        is_home = s_dir.resolve() == actual_home.resolve()

        try:
            for item in s_dir.iterdir():
                if item.is_dir() and not item.name.startswith("."):
                    abs_path = item.resolve()
                    if abs_path in seen_paths:
                        continue

                    # LDM-#1324: one shared definition, see is_valid_project_dir.
                    found_meta: Any = project_meta_file(item)

                    if is_valid_project_dir(item, allow_structural=not is_home):
                        meta = read_meta(found_meta) if found_meta else {}
                        version = meta.get("tag") or "unknown"
                        roots.append({"path": item, "version": version})
                        seen_paths.add(abs_path)
                        discovered_by_scan.append((item, meta))
        except Exception:  # nosec B112
            continue

    # LDM-#1324: reconcile. A project the scan can see but the registry does
    # not know about is only findable while the caller happens to be standing
    # in the right place -- the registry exists precisely so that location
    # stops mattering. Recording it here means discovery is self-healing
    # rather than depending on the project having been created through the one
    # code path that registers.
    #
    # Best-effort throughout: `list` is a read command from the user's point of
    # view, so failing to write the registry must never fail the command.
    if discovered_by_scan:
        with contextlib.suppress(Exception):
            registry = {}
            if registry_path.exists():
                with contextlib.suppress(Exception):
                    registry = json.loads(registry_path.read_text())

            # Built as an explicit loop rather than a comprehension: the
            # registry stores entries as either {"path": ...} or a bare path
            # string, and narrowing that inline leaves the value typed
            # `Any | None`, which mypy rejects at the Path() call.
            known: set[str] = set()
            for entry in registry.values():
                entry_path = entry.get("path") if isinstance(entry, dict) else entry
                if entry_path:
                    known.add(str(Path(entry_path).resolve()))

            added = False
            for item, meta in discovered_by_scan:
                if str(item.resolve()) in known:
                    continue
                name = (
                    meta.get("liferay_container_name")
                    or meta.get("container_name")
                    or item.name
                )
                registry[name] = {
                    "path": str(item.resolve()),
                    "host": meta.get("host_name"),
                    "last_seen": time.time(),
                }
                added = True

            if added:
                registry_path.parent.mkdir(parents=True, exist_ok=True)
                safe_write_text(registry_path, json.dumps(registry, indent=4))

    return sorted(roots, key=lambda x: x["path"])


def safe_extract(archive, target_path, members=None):
    """Safely extracts a Zip or Tar archive to a target path, preventing directory traversal."""
    target_path = Path(target_path).resolve()
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(
            f"{UI.BYELLOW}[DRY RUN] Would extract archive to:{UI.COLOR_OFF} {target_path}"
        )
        return

    if hasattr(archive, "namelist"):  # ZipFile
        safe_members = []
        archive_members = members if members is not None else archive.infolist()
        for info in archive_members:
            filename = info if isinstance(info, str) else info.filename
            # Check if ZipFile member is a symlink
            is_link = False
            if not isinstance(info, str):
                is_link = (info.external_attr >> 16) & 0o170000 == 0o120000
            link_target = None
            if is_link:
                try:
                    link_target = (
                        archive.read(filename).decode("utf-8", errors="ignore").strip()
                    )
                except Exception:
                    pass

            if not is_safe_path(target_path, filename, is_link, link_target):
                raise ValueError(
                    f"Security Block: Traversal detected in member {filename}"
                )
            safe_members.append(filename)
        archive.extractall(target_path, members=safe_members)

    elif hasattr(archive, "getmembers"):  # TarFile
        safe_members = []
        archive_members = members if members is not None else archive.getmembers()
        for member in archive_members:
            is_link = member.issym() or member.islnk()
            if not is_safe_path(target_path, member.name, is_link, member.linkname):
                raise ValueError(
                    f"Security Block: Traversal detected in member {member.name}"
                )
            safe_members.append(member)
        archive.extractall(target_path, members=safe_members)


def get_compose_cmd():
    """Returns the base command for Docker Compose v2 (Plugin). Legacy v1 is not supported."""
    docker_bin = shutil.which("docker")
    if docker_bin:
        try:
            # Verify the v2 plugin is installed and functional
            res = subprocess.run(
                [docker_bin, "compose", "version"],
                capture_output=True,
                encoding="utf-8",
                check=False,
            )
            if res.returncode == 0 and "Docker Compose version" in res.stdout:
                return ["docker", "compose"]
        except Exception:
            pass

    # Final: No working v2 Compose plugin found
    return []


def get_docker_socket_path():
    """Dynamically discovers the active Docker socket path."""
    system = platform.system().lower()
    if system in ["windows", "win32"]:
        return "//./pipe/docker_engine"

    # 1. Try to ask Docker for the current context's endpoint
    try:
        # We run this silently to avoid chicken-and-egg errors during initialization
        res = subprocess.run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            endpoint = res.stdout.strip()
            # Convert unix:///var/run/docker.sock to /var/run/docker.sock
            if endpoint.startswith("unix://"):
                path = endpoint.replace("unix://", "")
                if os.path.exists(path):
                    return path
    except Exception:
        pass

    # 2. Fallback to common platform defaults
    if system == "darwin":
        # Docker Desktop for Mac often uses this path even if not in the symlink
        real_socket = get_actual_home() / ".docker/run/docker.sock"
        if real_socket.exists():
            return str(real_socket)

    # Check for modern Linux socket path
    if os.path.exists("/run/docker.sock"):
        return "/run/docker.sock"

    return "/var/run/docker.sock"


def shiv_zipapp_version(path):
    """The LDM version inside a shiv zipapp at ``path``, or None if it is not one.

    LDM-#2566. shiv writes a shebang, then a zip holding its ``_bootstrap``
    package and an ``environment.json``; a pip console-script wrapper is a
    shebang and plain Python, never a zip. Returns ``""`` for a shiv zipapp
    whose version cannot be read, so the caller still treats it as a binary.

    The version comes from the packaged ``constants.py`` marker, read whole:
    the ``-pre.N`` suffix picks a pre-release's own ``checksums.txt``.
    """
    import zipfile

    try:
        if not zipfile.is_zipfile(path):
            return None
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "environment.json" not in names or not any(
                n.startswith("_bootstrap/") for n in names
            ):
                return None
            constants = "site-packages/ldm_core/constants.py"
            if constants not in names:
                return ""
            text = archive.read(constants).decode("utf-8", "replace")
    except (OSError, zipfile.BadZipFile):
        return None
    match = re.search(r"^# LDM_MAGIC_VERSION:\s*(\S+)", text, re.MULTILINE)
    return match.group(1) if match else ""


def _standalone_integrity(version):
    """verify_executable_checksum's answer for a self-contained install.

    LDM-#2714: the install is a folder, not one file, so there is no single
    hash to compare against checksums.txt. Its own BUILD.json says which
    version it is. None when this is not a self-contained install.
    """
    from ldm_core.install_layout import standalone_root

    root = standalone_root()
    if root is None:
        return None
    built = version
    with contextlib.suppress(OSError, ValueError, AttributeError):
        built = json.loads((root / "BUILD.json").read_text()).get("ldm") or version
    return f"Self-contained build in {root} (files not hash-checked)", True, built


def verify_executable_checksum(version):  # noqa: C901, PLR0911, PLR0912
    """Verifies the current binary against the official checksums.txt from GitHub."""
    standalone = _standalone_integrity(version)
    if standalone is not None:
        return standalone

    exe_path = Path(sys.argv[0]).resolve()

    # Detection Logic:
    # 1. If it ends in .py, it's definitely source.
    # 2. If it's a frozen binary (PyInstaller), it's a binary.
    # 3. If it's a large binary data file (Shiv), it's a binary.
    is_source = exe_path.suffix.lower() == ".py"
    is_frozen = getattr(sys, "frozen", False)

    if is_source and not is_frozen:
        return "Source", True, version

    if not exe_path.exists():
        return "Source", True, version

    try:
        import hashlib
        import re

        # 1. Read content once for version extraction and hashing
        with open(exe_path, "rb") as f:
            content = f.read()

        # A shebang script is source, whatever it is called. `ldm` installed as
        # a console-script wrapper has no .py suffix and is not frozen, so the
        # checks above classify it as a compiled binary -- and its hash is then
        # compared against checksums.txt for the real binary, which it can
        # never match. Reported as tampered when nothing is wrong.
        #
        # LDM-#2566: except a shiv zipapp. The Linux and macOS release
        # binaries are `#!/usr/bin/env python3` followed by a zip, so this
        # rule called them "Source" and doctor never checked them at all.
        if content.startswith(b"#!"):
            shiv_version = shiv_zipapp_version(exe_path)
            if shiv_version is None:
                return "Source", True, version
            if shiv_version:
                version = shiv_version

        # 1.1 "Magic Byte" Version Extraction
        # We look for the marker in the binary content to find the TRUE version.
        # If this marker exists, it's definitely a packaged binary.
        magic_match = re.search(b"LDM_MAGIC_VERSION: ([0-9.]+)", content)
        if not magic_match and is_source:
            return "Source", True, version

        if magic_match:
            extracted_version = magic_match.group(1).decode()
            # If we extracted a version that is different from what we think we are,
            # we should use the extracted one for fetching checksums.
            if extracted_version != version:
                version = extracted_version

        # 1.2 Calculate local hash
        sha = hashlib.sha256()
        sha.update(content)
        local_hash = sha.hexdigest()

        # 2. Fetch official checksums
        url = f"https://github.com/peterrichards-lr/liferay-docker-manager/releases/download/v{version}/checksums.txt"
        official_data = ""
        try:
            response = requests.get(url, headers={"User-Agent": "ldm-cli"}, timeout=5)
            if response.status_code == 200:
                official_data = response.text
        except Exception:
            pass

        # 3. Identify binary name in checksum file
        # We prefer the unified 'ldm-macos' (universal2) asset
        system = platform.system().lower()
        machine = platform.machine().lower()

        candidates = []
        if system == "darwin":
            if machine == "arm64":
                candidates.append("ldm-macos-arm64")
            else:
                candidates.append("ldm-macos-x86_64")
            candidates.append("ldm-macos")  # Fallback for legacy unified binary
        elif system in ["win32", "windows"]:
            candidates.append("ldm-windows.exe")
        else:
            candidates.append("ldm-linux")

        expected_hash = None

        # Try to find the most specific asset first
        for cand in candidates:
            for line in official_data.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == cand:
                    expected_hash = parts[0]
                    break
            if expected_hash:
                break

        if expected_hash:
            if local_hash == expected_hash:
                return f"Verified ({local_hash[:12]})", True, version
            return f"TAMPERED / MISMATCH ({local_hash[:12]})", False, version

        return f"Unknown Build ({local_hash[:12]})", "warn", version
    except Exception:
        return None, "warn", version


def version_to_tuple(v):
    """Converts a SemVer-style version string to a numeric tuple for comparison.
    Ensures that stable releases (e.g. 2.4.26) rank higher than pre-releases
    (e.g. 2.4.26-beta.1) of the same base version.
    """
    if not v:
        return (0, 0, 0, 0)

    # Strip leading 'v'
    v = v.lstrip("v")

    import re

    # Safety: Return zeroed tuple if no numbers are present
    if not re.search(r"\d", v):
        return (0, 0, 0, 0)

    # Split base version from pre-release suffix

    parts = v.split("-", 1)
    base_part = parts[0]
    pre_part = parts[1] if len(parts) > 1 else None

    # Extract base numbers (major.minor.patch)
    base_nums = [int(n) for n in re.findall(r"\d+", base_part)]
    while len(base_nums) < 3:
        base_nums.append(0)

    if pre_part is None:
        # Stable Release Logic
        # If there's already a 4th numeric part (e.g. 1.2.3.4), use it.
        if len(base_nums) >= 4:
            return tuple(base_nums[:4])
        # Otherwise, use a high sentinel (999) so stable > any beta.
        return (base_nums[0], base_nums[1], base_nums[2], 999)
    # Pre-release Logic
    # We assign a weight to the prefix so 'pre' ranks higher than 'beta'
    weight = 0
    if "beta" in pre_part.lower():
        weight = 1
    elif "pre" in pre_part.lower():
        weight = 2

    # Extract the first number from the pre-release string (e.g. 'beta.1' -> 1)
    pre_nums = [int(n) for n in re.findall(r"\d+", pre_part)]
    beta_num = pre_nums[0] if pre_nums else 0
    # Use the actual number, which is naturally < 999
    return (base_nums[0], base_nums[1], base_nums[2], weight, beta_num)


def _check_updates_fallback(cache_file, now, pre_release=False):  # noqa: C901, PLR0912
    """Fallback check using RSS feed or HTML redirect to bypass GitHub API rate limiting."""
    try:
        headers = {"User-Agent": "ldm-cli", "Cache-Control": "no-cache"}
        system = sys.platform
        machine = platform.machine().lower()

        if system == "darwin":
            if machine == "arm64":
                target_asset = "ldm-macos-arm64"
            else:
                target_asset = "ldm-macos-x86_64"
        elif system in ["win32", "windows"]:
            target_asset = "ldm-windows.exe"
        else:
            target_asset = "ldm-linux"

        if pre_release:
            atom_url = "https://github.com/peterrichards-lr/liferay-docker-manager/releases.atom"
            response = requests.get(atom_url, headers=headers, timeout=5)
            if response.status_code == 200:
                titles = re.findall(r"<title>v?([^<]+)</title>", response.text)
                discovered = []
                for title in titles:
                    clean_t = title.strip().lstrip("v")
                    if re.match(r"^\d+\.\d+\.\d+", clean_t):
                        discovered.append((version_to_tuple(clean_t), clean_t))
                if discovered:
                    discovered.sort(key=lambda x: x[0], reverse=True)
                    for _, candidate_version in discovered:
                        release_url = f"https://github.com/peterrichards-lr/liferay-docker-manager/releases/download/v{candidate_version}/{target_asset}"
                        try:
                            head_resp = requests.head(
                                release_url,
                                headers={"User-Agent": "ldm-cli"},
                                timeout=3,
                                allow_redirects=True,
                            )
                            if head_resp.status_code in [200, 302]:
                                try:
                                    cache_file.write_text(
                                        json.dumps(
                                            {
                                                "last_check": now,
                                                "latest_version": candidate_version,
                                                "url": release_url,
                                            }
                                        )
                                    )
                                except Exception:
                                    pass
                                return candidate_version, release_url
                        except Exception:
                            continue
        else:
            url = "https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest"
            response = requests.head(
                url, headers=headers, timeout=5, allow_redirects=False
            )
            if response.status_code in [301, 302]:
                location = response.headers.get("Location", "")
                if "/releases/tag/" in location:
                    latest_version = location.split("/releases/tag/")[-1].lstrip("v")
                    release_url = f"https://github.com/peterrichards-lr/liferay-docker-manager/releases/download/v{latest_version}/{target_asset}"

                    try:
                        cache_file.write_text(
                            json.dumps(
                                {
                                    "last_check": now,
                                    "latest_version": latest_version,
                                    "url": release_url,
                                }
                            )
                        )
                    except Exception:
                        pass

                    return latest_version, release_url
    except Exception:
        pass
    return None, None


def _newer_tagged_release(than, headers, find_asset_url):
    """A published release whose tag ranks above ``than``, or None.

    LDM-#2590. GitHub's release list is not a complete index: on 2026-12-02 it
    omitted v2.27.0-pre.11 for over 20 minutes while ``releases/tags/`` served
    it. The tags are read separately and the highest one above ``than`` is
    resolved directly. A tag whose release is not published yet (the build
    still running, or a draft) answers 404 there and is skipped, as is one
    without this platform's asset.

    Returns ``(release, asset_url)``. Never raises: the list's answer stands.
    """
    api = "https://api.github.com/repos/peterrichards-lr/liferay-docker-manager"
    try:
        response, _ = github_get(
            f"{api}/git/matching-refs/tags/v", headers=headers, timeout=5
        )
        if response.status_code != 200:
            return None
        tags = [
            ref.get("ref", "").removeprefix("refs/tags/") for ref in response.json()
        ]
        newer = sorted(
            (t for t in tags if t and version_to_tuple(t.lstrip("v")) > than),
            key=lambda t: version_to_tuple(t.lstrip("v")),
            reverse=True,
        )
        # Highest first, and only a few: anything beyond is a tag that never
        # published, which the list's own answer already covers.
        for tag in newer[:3]:
            release_response, _ = github_get(
                f"{api}/releases/tags/{tag}", headers=headers, timeout=5
            )
            if release_response.status_code != 200:
                continue
            release = release_response.json()
            if release.get("draft"):
                continue
            asset_url = find_asset_url(release)
            if asset_url:
                return release, asset_url
    except Exception as exc:
        UI.debug(f"Tag lookup for a newer release skipped: {exc}")
    return None


def check_for_updates(current_version, force=False, pre_release=False, tag=None):  # noqa: C901, PLR0911, PLR0912, PLR0915
    """Checks GitHub for the latest release of LDM."""
    cache_suffix = "_pre" if pre_release else ""
    cache_file = Path.home() / f".ldm_update_cache{cache_suffix}"
    cache_duration = 86400  # 24 hours
    now = time.time()

    if not tag and not force and cache_file.exists():
        lock_file = cache_file.with_suffix(cache_file.suffix + ".lock")
        lock = FileLock(lock_file)
        try:
            lock.acquire(exclusive=False)  # shared read lock
            with contextlib.suppress(json.JSONDecodeError, OSError):
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                if now - data.get("last_check", 0) < cache_duration:
                    return data.get("latest_version"), data.get("url")
        finally:
            lock.release()

    # Direct tag asset resolution fallback if tag is specified
    if tag:
        clean_tag = tag.lstrip("v")
        system = sys.platform
        machine = platform.machine().lower()
        if system == "darwin":
            target_asset = (
                "ldm-macos-arm64" if machine == "arm64" else "ldm-macos-x86_64"
            )
        elif system in ["win32", "windows"]:
            target_asset = "ldm-windows.exe"
        else:
            target_asset = "ldm-linux"
        candidate_url = f"https://github.com/peterrichards-lr/liferay-docker-manager/releases/download/v{clean_tag}/{target_asset}"

    try:
        headers = {"User-Agent": "ldm-cli"}
        if force or tag:
            headers["Cache-Control"] = "no-cache"

        if tag:
            # Specific release tag lookup
            if not tag.startswith("v"):
                tag = f"v{tag}"
            url = f"https://api.github.com/repos/peterrichards-lr/liferay-docker-manager/releases/tags/{tag}"
        elif pre_release:
            # Get more releases to ensure we find the latest SemVer even with re-tagging
            url = "https://api.github.com/repos/peterrichards-lr/liferay-docker-manager/releases?per_page=100"
        else:
            # Latest stable release only
            url = "https://api.github.com/repos/peterrichards-lr/liferay-docker-manager/releases/latest"

        if not url.startswith("https://"):
            raise ValueError(f"Invalid URL scheme: {url}")

        # Anonymous first; the credential is added only if this is
        # rate-limited (LDM-#2382).
        response, _ = github_get(url, headers=headers, timeout=5)
        if response.status_code == 200:
            res_data = response.json()

            system = sys.platform
            machine = platform.machine().lower()

            candidates = []
            if system == "darwin":
                candidates.append("ldm-macos")  # Unified/Universal2 binary
                if machine == "arm64":
                    candidates.append("ldm-macos-arm64")
                else:
                    candidates.append("ldm-macos-x86_64")
            elif system in ["win32", "windows"]:
                candidates.append("ldm-windows.exe")
            else:
                candidates.append("ldm-linux")

            def _find_asset_url(release_obj):
                assets = release_obj.get("assets", [])
                for cand in candidates:
                    for asset in assets:
                        if asset.get("name") == cand:
                            return asset.get("browser_download_url")
                return None

            # If pre_release, we get a list of releases. We must find the highest SemVer with a matching binary asset.
            if isinstance(res_data, list):
                if not res_data:
                    return None, None

                highest_data = None
                highest_version_tuple = (0, 0, 0, 0)
                highest_asset_url = None

                for release in res_data:
                    tag_name = release.get("tag_name", "")
                    # LDM-#1265: preview builds are disposable artifacts for
                    # validating an idea that may be abandoned. They must never
                    # be served as an upgrade, to anyone, including --beta users.
                    #
                    # `version_to_tuple("preview-1265.1")` is (0,0,0,0,1265),
                    # which already sorts below every real release -- but that
                    # safety is an artefact of how unrecognised labels rank, not
                    # a stated rule. Skipping the pattern outright makes the
                    # intent explicit and survives someone changing that ranking.
                    if tag_name.startswith("preview-"):
                        continue
                    v_str = tag_name.lstrip("v")
                    v_tuple = version_to_tuple(v_str)
                    asset_url = _find_asset_url(release)
                    if asset_url and v_tuple > highest_version_tuple:
                        highest_version_tuple = v_tuple
                        highest_data = release
                        highest_asset_url = asset_url

                # LDM-#2590: the list can lag or omit a release that is
                # published (v2.27.0-pre.11 was missing 22 minutes after
                # publishing), so a newer tag is resolved directly.
                newer = _newer_tagged_release(
                    highest_version_tuple, headers, _find_asset_url
                )
                if newer:
                    highest_data, highest_asset_url = newer

                if not highest_data:
                    return None, None
                res_data = highest_data
                found_url = highest_asset_url
            else:
                found_url = _find_asset_url(res_data)

            latest_version = res_data.get("tag_name", "").lstrip("v")
            release_url = found_url or res_data.get("html_url")

            # Update cache atomically with FileLock (only for general update checks, not tag lookups)
            if not tag:
                lock_file = cache_file.with_suffix(cache_file.suffix + ".lock")
                lock = FileLock(lock_file)
                try:
                    lock.acquire(exclusive=True)
                    tmp = cache_file.with_suffix(cache_file.suffix + ".tmp")
                    tmp.write_text(
                        json.dumps(
                            {
                                "last_check": now,
                                "latest_version": latest_version,
                                "url": release_url,
                            }
                        ),
                        encoding="utf-8",
                    )
                    tmp.replace(cache_file)
                except Exception as e:
                    UI.debug(f"Could not write update cache: {e}")
                finally:
                    lock.release()

            return latest_version, release_url

        if tag:
            # Fallback HEAD check for direct asset download URL when GitHub API rate-limited
            try:
                head_resp = requests.head(
                    candidate_url,
                    headers={"User-Agent": "ldm-cli"},
                    timeout=5,
                    allow_redirects=True,
                )
                if head_resp.status_code in [200, 302]:
                    return clean_tag, candidate_url
            except Exception:
                pass
            return None, None

        # Fallback if API status code is not 200 (e.g. 403 rate limited)
        fallback_version, fallback_url = _check_updates_fallback(
            cache_file, now, pre_release=pre_release
        )
        if fallback_version:
            return fallback_version, fallback_url

    except Exception:
        if tag:
            try:
                head_resp = requests.head(
                    candidate_url,
                    headers={"User-Agent": "ldm-cli"},
                    timeout=5,
                    allow_redirects=True,
                )
                if head_resp.status_code in [200, 302]:
                    return clean_tag, candidate_url
            except Exception:
                pass
            return None, None
        # Fallback if request failed completely (e.g. API DNS/connection error)
        try:
            fallback_version, fallback_url = _check_updates_fallback(
                cache_file, now, pre_release=pre_release
            )
            if fallback_version:
                return fallback_version, fallback_url
        except Exception:
            pass
        return None, None
    return None, None


def calculate_sha256(file_path):
    """Calculates the SHA-256 hash of a file."""
    sha = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            sha.update(chunk)
    return sha.hexdigest()


def packaged_compatibility_path():
    """Where the baseline dependency matrix ships (LDM-#2007).

    `ldm_core/resources` is the one directory both packagers already carry --
    `pyproject.toml`'s `package-data` and `ldm-macos.spec`'s `datas`. This used
    to read `Path(__file__).parent.parent / "compatibility.json"`, the copy at
    the repository ROOT, which neither ships: an installed build had no
    baseline at all, so the fallback existed only for developers running from a
    checkout.

    The root copy stays where it is -- `master/compatibility.json` is the URL
    every released client fetches and a published release asset -- so the two
    are kept identical by
    `test_compatibility_matrix.py::test_the_packaged_copy_matches_the_published_root_copy`.
    """
    return Path(__file__).parent / "resources" / "compatibility.json"


def _read_compatibility_matrix(path):
    """A usable matrix from `path`, or None.

    "Usable" means it parses AND carries mappings, because that is what
    `resolve_dependency_version()` requires. A file that parses to something
    without them is no more useful than a missing one, and treating it as a
    successful read is what would let an empty answer stop the fallback chain.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("mappings") else None


def fetch_compatibility_metadata(force=False):
    """Fetches and caches the project compatibility matrix from GitHub.

    Four sources, in order: a fresh cache, a refresh from master, a **stale**
    cache, and the packaged baseline.

    LDM-#2007: the third step did not exist. Past 24h the cache was skipped
    outright, so a failed refresh discarded a perfectly valid copy sitting on
    disk and returned the baseline -- which, per
    `packaged_compatibility_path()`, no installed build had. Every dependency
    then fell back to its hardcoded literal in the callers, and
    `pipelines/run.py`'s `"16"` reads as a PostgreSQL downgrade from any
    genuine `16.x` pin: a project whose version had not changed refused to
    start.

    A stale matrix is old, not wrong. It pins dependency versions per Liferay
    tag range, and yesterday's answer for a tag that already exists does not
    change -- so preferring it over no answer at all is not a trade.
    """
    cache_dir = get_actual_home() / ".ldm" / "cache"
    cache_file = cache_dir / "compatibility.json"
    cache_duration = 86400  # 24 hours

    # 1. A fresh cache answers without touching the network.
    if (
        not force
        and cache_file.exists()
        and time.time() - cache_file.stat().st_mtime < cache_duration
    ):
        fresh = _read_compatibility_matrix(cache_file)
        if fresh:
            return fresh

    # 2. Refresh from master (evergreen source).
    url = "https://raw.githubusercontent.com/peterrichards-lr/liferay-docker-manager/master/compatibility.json"
    cache_dir.mkdir(parents=True, exist_ok=True)

    if download_file(url, cache_file):
        fetched = _read_compatibility_matrix(cache_file)
        if fetched:
            return fetched

    # 3. The refresh failed, or landed something unusable. Say so once -- the
    #    only other output is download_file()'s error, which reports the
    #    failure without saying what it costs.
    stale = _read_compatibility_matrix(cache_file)
    if stale:
        UI.detail("Using the cached compatibility matrix; the refresh failed.")
        return stale

    # 4. Last resort: the matrix shipped inside the package.
    baseline = _read_compatibility_matrix(packaged_compatibility_path())
    if baseline:
        UI.detail("Using the bundled compatibility matrix; the refresh failed.")
        return baseline
    return {}


def resolve_dependency_version(liferay_tag, dependency_name):
    """Resolves the best matching version for a dependency based on the Liferay tag."""
    matrix = fetch_compatibility_metadata()
    if not matrix or "mappings" not in matrix:
        # Fallback to hardcoded constants if metadata fails
        from ldm_core.constants import ELASTICSEARCH7_VERSION, ELASTICSEARCH_VERSION

        if dependency_name == "elasticsearch":
            v_tuple = version_to_tuple(liferay_tag)
            return (
                ELASTICSEARCH_VERSION
                if v_tuple >= (2024, 1, 0)
                else ELASTICSEARCH7_VERSION
            )
        return None

    # Sort mappings by tag precedence (highest first)
    # This allows us to find the first >= match in descending order
    def get_range_val(entry):
        r = entry.get("tag_range", "").replace(">=", "")
        return version_to_tuple(r)

    mappings = sorted(matrix["mappings"], key=get_range_val, reverse=True)

    tag_tuple = version_to_tuple(liferay_tag)

    for entry in mappings:
        range_str = entry.get("tag_range", "")
        if range_str.startswith(">="):
            range_val = range_str.replace(">=", "")
            if tag_tuple >= version_to_tuple(range_val):
                return (entry.get("dependencies") or {}).get(dependency_name)

    return None


def safe_mkdir(path, parents=True, exist_ok=True):
    """Creates a directory safely, raising PermissionError if the path cannot be created."""
    path_obj = Path(path).resolve()
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(
            f"{UI.BYELLOW}[DRY RUN] Would create directory:{UI.COLOR_OFF} {path_obj}"
        )
        return
    path_obj.mkdir(parents=parents, exist_ok=exist_ok)


def verify_safe_to_delete(path):
    """Raises ValueError if the path matches safety-critical directories (home, system roots, active CWD, LDM source, or git repos)."""
    import os

    path_obj = Path(path).resolve()

    # 1. Block home directory and system roots
    actual_home = get_actual_home().resolve()
    if path_obj == actual_home or path_obj == Path.home().resolve():
        raise ValueError(f"Safety Violation: Cannot delete home directory: {path_obj}")

    system_roots = [
        Path("/"),
        Path("/usr"),
        Path("/var"),
        Path("/etc"),
        Path("/bin"),
        Path("/lib"),
        Path("/private"),
        Path("/Users"),
        Path("/Volumes"),
    ]

    # Windows-specific safety gates
    if platform.system().lower() == "windows":
        path_str = str(path_obj)
        # Block UNC roots first: \\server\share (starts with \\)
        # UNC root paths also have len(parts)==1, so check this before the drive-root gate
        if path_str.startswith("\\\\"):
            raise ValueError(
                f"Safety Violation: Cannot delete UNC path root: {path_obj}"
            )
        parts = path_obj.parts
        # Block drive roots: C:\, D:\, etc. (only 1 part when at root)
        if len(parts) <= 1:
            raise ValueError(
                f"Safety Violation: Cannot delete Windows drive root: {path_obj}"
            )
        # Add common Windows system directories to blocklist
        import string

        system_roots.extend(
            [
                Path(f"{d}:\\")
                for d in string.ascii_uppercase
                if Path(f"{d}:\\").exists()
            ]
        )
        system_roots.extend(
            [
                Path("C:\\Windows"),
                Path("C:\\Program Files"),
                Path("C:\\Program Files (x86)"),
                Path("C:\\Users"),
                Path("C:\\ProgramData"),
            ]
        )

    if path_obj in system_roots or any(
        path_obj == r.resolve() for r in system_roots if os.path.exists(r)
    ):
        raise ValueError(
            f"Safety Violation: Cannot delete system directory: {path_obj}"
        )

    # 2. Block the current working directory or any of its parent folders
    cwd = safe_cwd()
    if cwd:
        cwd_resolved = cwd.resolve()
        if cwd_resolved == path_obj or path_obj in cwd_resolved.parents:
            raise ValueError(
                f"Safety Violation: Cannot delete current working directory or its parent: {path_obj}"
            )

    # 3. Block deletion of the LDM installation/source directory or any of its parents
    try:
        pkg_dir = Path(__file__).parent.parent.resolve()
        if path_obj == pkg_dir or path_obj in pkg_dir.parents:
            raise ValueError(
                f"Safety Violation: Cannot delete LDM installation/source directory: {path_obj}"
            )
    except Exception as e:
        if isinstance(e, ValueError):
            raise e

    # 4. Block directory if it contains .git
    git_dir = path_obj / ".git"
    if os.path.exists(git_dir):
        raise ValueError(
            f"Safety Violation: Cannot delete a git repository: {path_obj}"
        )


# LDM-#1703: what a removed project's directory holds that cannot be
# regenerated. Measured on a booted 2026.q1.12-lts project: osgi/ was 1.1 GB and
# data/ 19 MB, both reproducible from the image and the seed, while these four
# came to about 20 KB and hold the only record of how the project was
# configured - the resolved tag and port in `meta`, the feature flags in
# files/portal-ext.properties, any OSGi config overrides, and the routes.
#
# Deliberately not archived: osgi/state, osgi/modules, data, logs, snapshots.
# Keeping those would defeat the point of the delete, which is to free the
# space.
TOMBSTONE_MEMBERS = ("meta", "files", "osgi/configs", "routes")

# LDM-#1703: what a tombstone must not carry by default.
#
# The archive exists so a deleted project's configuration can be rebuilt, and
# credentials are part of that configuration -- a password set six months ago
# is exactly the irreproducible thing the tombstone is for. But keeping them
# means `~/.ldm/removed/*.tar.gz` holds plaintext database and admin passwords
# for the last fifty deleted projects, at whatever the umask happens to be.
#
# So the default is to redact and the choice is the user's, either per command
# (`ldm rm --delete --keep-credentials`) or once
# (`ldm config set tombstone_keep_credentials true`). Opting in means accepting
# responsibility for where the archive lives.
#
# The marker is deliberately a sentence rather than `***`: someone restoring a
# project six months from now needs to understand the value was removed and
# must be re-entered, not wonder whether the password really was asterisks.
TOMBSTONE_REDACTION = "<removed by ldm -- re-enter this value after restoring>"

# Keys in `meta`. `jdbc_pass` is the external-database password; each entry in
# `credentials` is {type, email, password} and only the password is dropped --
# the email is how you know which account to reset.
TOMBSTONE_SECRET_META_KEYS = ("jdbc_pass",)

# Keys in files/portal-ext.properties.
TOMBSTONE_SECRET_PROPERTY_KEYS = (
    "default.admin.password",  # pragma: allowlist secret
    "jdbc.default.password",  # pragma: allowlist secret
)


def redact_meta_secrets(raw):
    """Return `meta` file content with credential values removed.

    Parsed as JSON first, because that is what `write_meta` produces. A meta
    that cannot be parsed is redacted line-by-line instead rather than passed
    through -- shipping a secret because the file was in an unexpected shape
    would be the wrong way to fail.
    """
    import json
    import re

    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        redacted = raw
        for key in (*TOMBSTONE_SECRET_META_KEYS, "password"):
            redacted = re.sub(
                rf'("{re.escape(key)}"\s*[:=]\s*")[^"]*(")',
                rf"\1{TOMBSTONE_REDACTION}\2",
                redacted,
            )
        return redacted

    if not isinstance(data, dict):
        return raw

    for key in TOMBSTONE_SECRET_META_KEYS:
        if data.get(key):
            data[key] = TOMBSTONE_REDACTION

    credentials = data.get("credentials")
    if isinstance(credentials, list):
        for entry in credentials:
            if isinstance(entry, dict) and entry.get("password"):
                entry["password"] = TOMBSTONE_REDACTION

    return json.dumps(data, indent=4, sort_keys=True)


def redact_properties_secrets(raw):
    """Return portal-ext.properties content with credential values removed.

    Line-based and order-preserving: everything the user wrote stays where they
    wrote it, including comments, and only the value of a known secret key is
    replaced.

    **Commented-out secrets are redacted too**, with the comment marker kept.
    The first version deliberately skipped them, reasoning that a disabled
    property is not in effect and rewriting it would be a surprise. That is the
    right instinct for configuration and the wrong one for a secret: a
    commented `default.admin.password=hunter2` sitting in the archive is still
    `hunter2` in plaintext, and "it was commented out" is no comfort to whoever
    finds it. Two tests here asserted the opposite of each other until this was
    settled.
    """
    lines = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or "=" not in line:
            lines.append(line)
            continue

        prefix = ""
        body = line
        if stripped.startswith(("#", "!")):
            marker = stripped[0]
            prefix = line[: line.index(marker) + 1]
            body = line[line.index(marker) + 1 :]
            if "=" not in body:
                lines.append(line)
                continue

        key = body.split("=", 1)[0].strip()
        if key in TOMBSTONE_SECRET_PROPERTY_KEYS:
            lines.append(f"{prefix}{key}={TOMBSTONE_REDACTION}")
            continue
        lines.append(line)
    return "\n".join(lines) + ("\n" if raw.endswith("\n") else "")


# At ~20 KB an entry, fifty tombstones cost a megabyte, so pruning is by count
# rather than age - a project removed a year ago is as recoverable as one
# removed yesterday, and nothing about the passage of time makes its
# configuration less useful.
TOMBSTONE_KEEP = 50


def tombstone_dir():
    """Where tombstones for removed projects are kept.

    LDM-#1715: `get_actual_home()`, not `Path.home()`. Two reasons, both of
    which apply to every other `~/.ldm` consumer and neither of which this one
    was honouring:

    * under `sudo`, `Path.home()` is root's home, so the archive landed in
      `/root/.ldm/removed` where the user will never find it -- for a feature
      whose whole purpose is "you can get this back", that is close to not
      writing it at all;
    * it ignored `LDM_HOME`, which exists (LDM-#1349) precisely so state can be
      redirected from outside the process. Without it the production path has
      no seam, so anything driving the real CLI writes into the developer's own
      `~/.ldm/removed` -- the exact thing the testing rules forbid.
    """
    return get_actual_home() / ".ldm" / "removed"


def _prune_tombstones(keep=TOMBSTONE_KEEP, protect=None):
    """Keeps the newest `keep` tombstones, by age, and removes the rest.

    LDM-#2630: this sorted by FILENAME, and the files are named
    `<project>-<timestamp>`, so "newest" meant "latest in the alphabet". With
    50 archives already held -- an E2E run leaves `test-naming-...` ones --
    `ldm down cxspre -d` wrote `cxspre-...`, pruned it at once as the "oldest",
    and still printed its path. Sorted by modification time now, and the
    archive just written (`protect`) is never removed.
    """
    store = tombstone_dir()
    if not store.is_dir():
        return

    def age(path):
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    archives = sorted(store.glob("*.tar.gz"), key=lambda p: (age(p), p.name))
    stale = archives[:-keep] if keep > 0 else archives
    for old in stale:
        if protect is not None and old == protect:
            continue
        with contextlib.suppress(OSError):
            old.unlink()


def _tar_add(archive, source, arcname, redactor=None):
    """Add `source` to `archive`, optionally rewriting its content first.

    Redaction streams from memory rather than editing the file on disk: the
    project still exists at this point, and a deletion that is later aborted
    must not have silently stripped the user's passwords out of it.
    """
    import io
    import tarfile

    if redactor is None:
        archive.add(source, arcname=arcname)
        return

    try:
        payload = redactor(source.read_text(encoding="utf-8")).encode("utf-8")
    except (OSError, UnicodeDecodeError):
        # Unreadable or not text. Omit it rather than risk shipping a secret
        # verbatim -- a missing member is recoverable, a leaked password is not.
        UI.warning(f"Could not redact {arcname}; omitting it from the archive.")
        return

    info = tarfile.TarInfo(name=arcname)
    info.size = len(payload)
    info.mode = 0o600
    archive.addfile(info, io.BytesIO(payload))


def archive_project_config(root, timestamp=None, keep_credentials=False):
    """Archives a project's configuration before its directory is deleted.

    LDM-#1703. `ldm rm --delete` removes the reproducible gigabyte and the
    irreplaceable kilobytes together. This keeps the second without keeping the
    first: a tar.gz of TOMBSTONE_MEMBERS under ~/.ldm/removed, named for the
    project and the moment.

    It restores configuration, never state. A project rebuilt from a tombstone
    boots empty unless a snapshot was taken; `ldm snapshot` is the tool for
    that, and this is not a substitute for it.

    Returns the archive path, or None when there was nothing to archive or the
    archive could not be written - a tombstone is a convenience, and failing to
    write one must never stop a deletion the user asked for.
    """
    import tarfile

    root = Path(root).resolve()
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"

    present = [m for m in TOMBSTONE_MEMBERS if (root / m).exists()]
    if not present:
        return None

    stamp = timestamp or datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = tombstone_dir() / f"{root.name}-{stamp}.tar.gz"

    if is_dry_run:
        UI.detail(
            f"{UI.BYELLOW}[DRY RUN] Would archive config to:{UI.COLOR_OFF} {target}"
        )
        return target

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # 0o700: the store holds project configuration and, when the user has
        # opted in, their credentials. Not a substitute for the user securing
        # it, but a sane floor.
        with contextlib.suppress(OSError):
            os.chmod(target.parent, 0o700)

        redactors = (
            {}
            if keep_credentials
            else {
                "meta": redact_meta_secrets,
                "files/portal-ext.properties": redact_properties_secrets,
            }
        )

        with tarfile.open(target, "w:gz") as archive:
            for member in present:
                source = root / member
                if source.is_dir():
                    # Walked rather than added recursively, so a redactor can
                    # intercept a file inside -- `TarFile.add(recursive=True)`
                    # gives no seam to do that.
                    #
                    # Directory entries are added explicitly (recursive=False)
                    # so the archive keeps the shape the recursive add produced,
                    # including directories that are legitimately empty. Without
                    # this an empty `routes/` would vanish from the archive
                    # rather than be restored as an empty directory.
                    archive.add(source, arcname=member, recursive=False)
                    for entry in sorted(source.rglob("*")):
                        arcname = entry.relative_to(root).as_posix()
                        if entry.is_dir():
                            archive.add(entry, arcname=arcname, recursive=False)
                        elif entry.is_file():
                            _tar_add(archive, entry, arcname, redactors.get(arcname))
                else:
                    _tar_add(archive, source, member, redactors.get(member))

        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
    except (OSError, tarfile.TarError) as e:
        # Never block the deletion. The user asked for the space back, and a
        # failed convenience is not a reason to refuse it.
        UI.warning(f"Could not archive project configuration ({e}); continuing.")
        with contextlib.suppress(OSError):
            if target.exists():
                target.unlink()
        return None

    _prune_tombstones(protect=target)
    # LDM-#2630: the caller prints this path, so it must name a real file.
    if not target.is_file():
        return None
    return target


def safe_rmtree(path):
    """Deletes a directory tree safely, with JIT permission reclamation if needed."""
    path_obj = Path(path).resolve()
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        UI.detail(
            f"{UI.BYELLOW}[DRY RUN] Would delete directory tree:{UI.COLOR_OFF} {path_obj}"
        )
        return
    verify_safe_to_delete(path_obj)
    if not path_obj.exists():
        return

    import stat

    def remove_readonly(func, p, excinfo):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            if excinfo and len(excinfo) > 1 and excinfo[1] is not None:
                raise excinfo[1]
            raise

    try:
        shutil.rmtree(path_obj, onerror=remove_readonly)
    except (OSError, PermissionError) as e:
        if platform.system().lower() != "windows":
            if reclaim_volume_permissions(path_obj):
                shutil.rmtree(path_obj, onerror=remove_readonly)
            else:
                raise e
        else:
            raise e


def helper_container_flags(purpose, name=None):
    """`docker run` flags marking a container as an LDM throwaway (LDM-#1506).

    LDM runs short-lived alpine containers to chown volumes, probe writability
    and measure disk. They were started anonymously, so a stray was
    indistinguishable from anything the user ran -- one was found sitting in
    `created` state for two days under the Docker-generated name
    `affectionate_hofstadter`.

    That matters because `--rm` only fires when a container EXITS. One that
    never starts is never reclaimed, and without a label nothing can identify
    it afterwards: `ldm prune` reclaims orphaned volumes by label (LDM-#1393 /
    LDM-#1395) but had no way to recognise LDM's own containers.

    Follows the existing vocabulary rather than inventing one:
    `com.liferay.ldm.managed=true` is already stamped on archetype services.

    Args:
        purpose (str): short slug for what the helper does, e.g. "chown".
            Surfaces in `docker ps --filter label=...` so a stray explains
            itself.
        name (str | None): an explicit container name, so a caller can
            remove the container itself when the run times out before it
            starts (LDM-#2574). See `remove_helper_container`.

    Returns:
        list[str]: flags to splice in after "run".
    """
    flags = [
        "--rm",
        "--label",
        "com.liferay.ldm.managed=true",
        "--label",
        f"com.liferay.ldm.helper={purpose}",
    ]
    if name:
        flags += ["--name", name]
    return flags


def helper_container_name(purpose):
    """A unique name for one helper run, e.g. ``ldm-helper-chown-1a2b3c4d5e6f``."""
    import uuid

    return f"ldm-helper-{purpose}-{uuid.uuid4().hex[:12]}"


def remove_helper_container(name, docker_prefix=None):
    """Remove a helper container by name; never raises (LDM-#2574).

    `--rm` fires only when a container EXITS. A `docker run` cut off by its
    timeout while the daemon is still creating the container leaves it in
    `created` state for good -- found after the v2.27.0-pre.7 share checks,
    where three projects started one after another and a 15s chown helper ran
    out of time. Removing it by the name it was given is exact: it cannot
    touch another run's helper, which a label sweep could.
    """
    with contextlib.suppress(Exception):
        run_command(
            [*(docker_prefix or ["docker"]), "rm", "-f", name],
            check=False,
            capture_output=True,
            timeout=15,
        )


LDM_VOLUME_LABEL_MANAGED = "com.liferay.ldm.managed"
LDM_VOLUME_LABEL_PROJECT = "com.liferay.ldm.project"
LDM_VOLUME_LABEL_ROLE = "com.liferay.ldm.role"
LDM_VOLUME_LABEL_UUID = "com.liferay.ldm.project.uuid"


def volume_role(volume_name):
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

    Lives here rather than in `composer.py` since LDM-#2243, because the
    snapshot paths create volumes too and a classifier only the composer can
    reach is how they came to be created unclassified.
    """
    name = str(volume_name)
    if name.endswith("-data"):
        return "data"
    if name.endswith("-state"):
        return "state"
    return "unknown"


#: Longest first, so `<project>-db-db-data` is not read as `<project>-db-db`.
#: The same list `ldm_core/diagnostics/prune.py` matches on for the
#: `--legacy-volumes` fallback -- the suffixes LDM actually generates.
_VOLUME_NAME_SUFFIXES = ("-db-db-data", "-data", "-state")


def volume_project_from_name(volume_name):
    """Best-effort owning project for a volume, from its name alone.

    LDM-#2243. A fallback for a caller that cannot supply the project, used so
    that a missing argument produces a *correct* label rather than the string
    "None" -- which would be worse than no label, because it would satisfy the
    managed-label filter in `ldm prune` while attributing the volume to a
    project that does not exist.

    Naming is weaker evidence of ownership than being told, which is why this
    is the fallback and not the mechanism.
    """
    name = str(volume_name or "")
    for suffix in _VOLUME_NAME_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)] or name
    return name


def volume_ownership_labels(volume_name, project_name, project_uuid=None):
    """The ownership labels every LDM-created Named Volume must carry.

    LDM-#2243. The architecture mandate says to build a volume definition in
    exactly one place, because a second construction site is how the labels get
    silently dropped -- and that is precisely what happened: `snapshot/volumes.py`
    created volumes with a bare `docker volume create <name>`, carrying nothing.

    **Docker applies volume labels only at creation.** Declaring them later, in
    compose or anywhere else, does not retrofit an existing volume -- verified,
    `docker volume inspect` still reports `map[]`. So a volume created without
    them is invisible to the label-driven sweep in `ldm prune` *forever*; it is
    reachable only by the name-pattern fallback behind `--legacy-volumes`,
    whose own message tells the user the volume predates ownership labelling.
    That message was false for volumes created minutes earlier.

    Returned as a dict for compose (`_named_volume_definition`); see
    `volume_label_flags` for the `docker volume create` form.
    """
    labels = {
        LDM_VOLUME_LABEL_PROJECT: project_name or volume_project_from_name(volume_name),
        LDM_VOLUME_LABEL_MANAGED: "true",
        LDM_VOLUME_LABEL_ROLE: volume_role(volume_name),
    }
    # LDM-#1395: the name label is only as stable as the name. A renamed
    # project's volumes would keep the old one and belong to nothing, and two
    # projects sharing a name share the label entirely. The UUID makes
    # ownership exact. The name label stays -- it is what a human reads in
    # `docker volume inspect`.
    if project_uuid:
        labels[LDM_VOLUME_LABEL_UUID] = project_uuid
    return labels


def volume_label_flags(volume_name, project_name, project_uuid=None):
    """`--label` arguments for `docker volume create`, matching compose exactly.

    LDM-#2243. Splices into the command line:

        [*docker_prefix, "volume", "create",
         *volume_label_flags(name, project, uuid), name]

    A volume created without these is unreclaimable by `ldm prune` for the rest
    of its life, so this is not cosmetic metadata.
    """
    flags = []
    for key, value in volume_ownership_labels(
        volume_name, project_name, project_uuid
    ).items():
        flags.extend(["--label", f"{key}={value}"])
    return flags


def reclaim_volume_permissions(
    path, uid=None, gid=None, chmod_val="750", docker_prefix=None
):
    """Forces ownership and permissions of a directory via Docker (Linux/macOS).

    The default is `750` (owner full, group read/execute, others nothing).
    **No production caller currently takes that default** -- every call site
    passes `chmod_val` explicitly, and all but one pass `777`. LDM-#1507
    audited them; what follows is why, so the next reader does not "fix" a
    deliberate widening.

    ## Why `750` is not usable at most call sites (LDM-#599 / LDM-#645)

    This helper `chown`s to the *host* user (`os.getuid()`/`os.getgid()` by
    default) and then applies `chmod_val`. The directories it is pointed at
    are **bind mounts shared with containers that run as uid 1000**:

    - `elasticsearch:8.x` (`liferay-search-global`) runs as uid 1000 and is
      started with no `--user` override -- see `InfraService`'s `docker run`.
    - The Liferay image's Tomcat/Equinox process runs as uid 1000 (the same
      mismatch documented at `pipelines/run.py`'s named-volume hydration).

    A bind mount performs no UID translation on native Linux, so after a
    `chown` to the host uid (1001 on CI, 501 on macOS) a mode of `750` leaves
    uid 1000 with **no access at all** to a tree it must read *and* write.
    Neither `770` nor `775` helps: the container uid is not in the host user's
    group either, so the "other" class is the only one both parties land in.

    That is not hypothetical. LDM-#599 (commit `c618419f`) changed this
    default from a hardcoded `777` to `750` and broke native Linux; LDM-#645
    (commit `6861e26e`, "restore native linux cross-container mapping")
    re-widened the affected sites to `777` one release later. Tightening one
    of them again reproduces that regression.

    On macOS and Windows the point is largely moot -- Docker Desktop's
    virtiofs/gRPC-FUSE bind mounts present files as the host user regardless
    of mode -- which is exactly why the LDM-#599 regression was not caught
    before it shipped.

    ## When `750` *is* the right value

    Any tree that only LDM itself touches (no container uid on the other side
    of the mount) should take the default. Keep it as the default so such a
    caller gets least privilege for free; `777` is opt-in and every opt-in
    carries a comment naming the container and uid it is for.

    `docker_prefix` (e.g. `["docker", "--context", "node-a"]`, from
    `TargetContext.docker_prefix`) lets a caller redirect this to a remote
    target -- pass `path` already remapped onto the remote filesystem (e.g.
    via `TargetContext.map_path()`) when doing so. When given, this skips
    the local-machine platform/existence checks below: they'd otherwise
    check *this* host's OS/filesystem for a path that only needs to exist
    on the remote engine (already ensured by `sync_project_to_target()`),
    not here.
    """
    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        return True

    is_remote = docker_prefix is not None
    if not is_remote:
        import platform
        from pathlib import Path

        system_type = platform.system().lower()
        if system_type not in ["darwin", "linux"]:
            return True

        if not Path(path).exists():
            return True

    if uid is None:
        uid = str(os.getuid()) if hasattr(os, "getuid") else "1000"
    if gid is None:
        gid = str(os.getgid()) if hasattr(os, "getgid") else "1000"

    from ldm_core.ui import UI

    if UI.VERBOSE:
        UI.warning(
            f"Reclaiming volume permissions for {path} (Docker volume may have root-owned files)..."
        )

    # LDM-#1946: the `stat` is the verification. Without it this function
    # answers "did the docker run execute", not "did the mode change" -- and
    # those differ on any filesystem that silently discards modes (exFAT/FAT32
    # mounted `noowners`, NTFS, Docker Desktop's bind mounts). Measured: a
    # `chmod 750` on FAT32 exits 0, prints nothing, and leaves the mode
    # untouched. `ldm start --fix-permissions` exists for exactly those
    # external drives, so this is the common case there, not an edge one.
    docker_cmd = (
        f"chown -R {uid}:{gid} /workspace; "
        f"chmod -R {chmod_val} /workspace; "
        f"stat -c '%a' /workspace"
    )
    # str(), not Path(path).as_posix() -- path may already be a PurePosixPath
    # (the remote-mapped case), and re-wrapping it in a local Path type
    # would resolve it against this host's path conventions instead.
    mount_source = str(path) if is_remote else Path(path).as_posix()
    helper_name = helper_container_name("chown")

    try:
        res = run_command(
            [
                *(docker_prefix or ["docker"]),
                "run",
                *helper_container_flags("chown", name=helper_name),
                "-v",
                f"{mount_source}:/workspace",
                "alpine",
                "sh",
                "-c",
                docker_cmd,
            ],
            check=False,
            capture_output=True,
            timeout=15,
        )
        # LDM-#1946: report a mode that did not take, rather than reporting
        # success regardless.
        #
        # The RETURN VALUE is deliberately left as "the command ran". One
        # caller -- the `shutil.rmtree` fallback in `safe_rmtree` above --
        # treats False as "give up and re-raise", so returning False here
        # would stop LDM deleting a project directory on precisely the
        # external drives this helper exists to serve. The honest signal goes
        # to the user instead; the control flow is unchanged.
        if res is None:
            # LDM-#2574: timed out or failed -- possibly before the container
            # started, when `--rm` never fires.
            remove_helper_container(helper_name, docker_prefix)
        _verify_reclaimed_mode(res, path, chmod_val)
        return res is not None
    except Exception:
        remove_helper_container(helper_name, docker_prefix)
        return False


def _verify_reclaimed_mode(res, path, chmod_val):
    """Warns when a reclaimed directory did not actually take the mode.

    LDM-#1946. Split out so the check is testable without driving Docker, and
    so `reclaim_volume_permissions` keeps one exit path.
    """
    from ldm_core.ui import UI

    actual = ""
    if res is not None:
        # Last line: the chown/chmod above may have printed to stdout too.
        lines = str(getattr(res, "stdout", res) or "").strip().splitlines()
        actual = lines[-1].strip() if lines else ""
    if not actual or not actual.isdigit():
        # Nothing to compare against. Silence is correct here: the command may
        # legitimately have produced no output (a remote engine, a stubbed
        # runner in tests), and inventing a warning would train people to
        # ignore this one.
        return

    if actual.lstrip("0") != chmod_val.lstrip("0"):
        UI.warning(
            f"Permissions on {path} did not take: asked for {chmod_val}, "
            f"filesystem reports {actual}. This filesystem does not honour "
            f"chmod (exFAT/FAT32 with 'noowners', NTFS, or a Docker Desktop "
            f"bind mount), so a container may still be unable to read or "
            f"write there (LDM-#1946)."
        )


def get_all_options(parser):
    """Recursively extract all option strings from an argparse parser."""
    import argparse

    options = set()
    for action in parser._actions:
        for opt in action.option_strings:
            options.add(opt)
    # Walk subparsers
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for choices in action.choices.values():
                options.update(get_all_options(choices))
    return options


def stale_man_page_options(options, project_root):
    """Options documented in ldm.1 that no longer exist in the parser (#1482).

    Only this direction is checked. The man page is a CURATED subset,
    documenting well under a third of the parser's options by design -- so an
    undocumented flag is not drift there, and requiring parity would mean
    documenting a couple of hundred flags. An option it documents that has been
    REMOVED is unambiguously wrong, though: ldm.1 carried `--shared`/
    `--dedicated` long after `ldm db mode` became `ldm config database-mode`.

    Deliberately no exact ratio here (LDM-#1842). This docstring carried
    "roughly 42 of 238" for long enough that both numbers were wrong; LDM-#1833
    replaced them with a measured 54 of 246, and documenting a handful more
    options in that same change made it 59 before the change had even landed. A
    precise count in prose is a liability, not information -- it decays on every
    edit to either side and nothing checks it. Measure it if you need it:

        re.findall(r"\\fB(--?[a-zA-Z0-9][a-zA-Z0-9-]*)\\fR", man_text)

    which is the same pattern this function uses below.

    Args:
        options (set): every option string the parser accepts.
        project_root (Path): repository root.

    Returns:
        list[str]: sorted stale option strings, empty when clean.
    """
    import re

    man_path = project_root / "ldm_core" / "resources" / "ldm.1"
    if not man_path.exists():
        return []

    man_text = man_path.read_text(encoding="utf-8").replace("\\-", "-")
    man_opts = set(re.findall(r"\\fB(--?[a-zA-Z0-9][a-zA-Z0-9-]*)\\fR", man_text))
    # JVM flags named in prose, not ldm options.
    for external in ["--add-opens", "-h", "--help", "-Xms", "-Xmx"]:
        man_opts.discard(external)
    return sorted(o for o in man_opts if o not in options)


def verify_cli_drift():
    """Verify that all CLI options in cli.py are documented in the guides.

    Returns:
        int: 0 if check passes, 1 if drift is found.
    """
    import sys
    from pathlib import Path

    from ldm_core.cli import get_parser

    # Get all options from the parser
    parser, _ = get_parser()
    options = get_all_options(parser)

    # Ignore standard help options
    options.discard("-h")
    options.discard("--help")

    # Read documentation files
    project_root = Path(__file__).parent.parent
    doc_paths = [
        project_root / "docs" / "reference" / "cli" / "core.md",
        project_root / "docs" / "reference" / "cli" / "data.md",
        project_root / "docs" / "reference" / "cli" / "system.md",
        project_root / "docs" / "reference" / "cli" / "cloud.md",
        project_root / "docs" / "reference" / "advanced_cli.md",
    ]

    doc_text = ""
    for path in doc_paths:
        if path.exists():
            doc_text += "\n" + path.read_text(encoding="utf-8")

    # 1. Check for options in parser but missing in docs (undocumented options)
    missing_docs = []
    for opt in sorted(options):
        # Check if option string is documented
        if opt not in doc_text:
            missing_docs.append(opt)

    # 2. Check for options in docs but missing in parser (stale/removed options)
    import re

    documented_opts = set(re.findall(r"\`(-[a-zA-Z0-9-]+|--[a-zA-Z0-9-]+)\`", doc_text))
    # Discard non-ldm documented strings (like JVM exports or standard help)
    for external in ["--add-opens", "-h", "--help"]:
        documented_opts.discard(external)

    missing_parser = []
    for opt in sorted(documented_opts):
        if opt not in options:
            missing_parser.append(opt)

    stale_man = stale_man_page_options(options, project_root)

    if missing_docs or missing_parser or stale_man:
        if missing_docs:
            print(
                "❌ CLI Documentation Drift Detected (Undocumented options)!",
                file=sys.stderr,
            )
            print(
                "The following CLI options exist in parser but are not documented in docs/guides/:",
                file=sys.stderr,
            )
            for opt in missing_docs:
                print(f"  - {opt}", file=sys.stderr)
        if missing_parser:
            print(
                "❌ CLI Documentation Drift Detected (Stale/removed options)!",
                file=sys.stderr,
            )
            print(
                "The following CLI options are documented in docs/guides/ but no longer exist in parser:",
                file=sys.stderr,
            )
            for opt in missing_parser:
                print(f"  - {opt}", file=sys.stderr)
        if stale_man:
            print(
                "❌ Man Page Drift Detected (Stale/removed options)!",
                file=sys.stderr,
            )
            print(
                "The following options are documented in ldm_core/resources/ldm.1 "
                "but no longer exist in the parser:",
                file=sys.stderr,
            )
            for opt in stale_man:
                print(f"  - {opt}", file=sys.stderr)
        print(
            "\nPlease sync ldm_core/cli.py and docs/reference/cli/*.md or docs/reference/advanced_cli.md.",
            file=sys.stderr,
        )
        return 1

    print("✅ No CLI documentation drift detected.")
    return 0


def check_troubleshooting_signatures(line):
    """Checks a log line against known error signatures and returns advice.

    Args:
        line (str): The log line to analyze.

    Returns:
        str | None: The troubleshooting advice, or None if no match.
    """
    import re

    SIGNATURES = {
        r"Unable to create lock manager|access_denied_exception|LockManager": (
            "Host POSIX filesystem lock conflict detected. macOS/Windows hypervisors sometimes deadlock volume directories. Run 'ldm rescue' to release stale POSIX locks."
        ),
        r"Connection to .* refused|Connection refused|psycopg2\.OperationalError": (
            "Database connection refused. The database container might still be starting up or unhealthy. Verify its status via 'ldm status'."
        ),
        # LDM-#2307: this used to say "Run 'ldm hydrate'", and fired on every
        # first PostgreSQL boot -- nothing was wrong. The healthcheck no longer
        # produces the line, but compose files rendered before that fix still
        # do, so the advice must be true on a first boot too.
        r"database .* does not exist|FATAL:\s+database .* does not exist": (
            "PostgreSQL was asked for a database that does not exist yet. On a project's first boot this is expected: the image creates it moments later (look for 'CREATE DATABASE'). Only if it keeps appearing once the database is up is something wrong; check 'ldm status'."
        ),
        # LDM-#2307: one signature used to cover heap, metaspace and code cache,
        # matched the bare word "CodeCache" (LDM's own JVM flag), and named
        # fixes that cannot work: portal properties do not set JVM flags, and
        # the --jvm-* flags exist only on `ldm run`. Each failure needs its own
        # fix. Most specific first: the dict is matched in order.
        r"OutOfMemoryError: Java heap space": (
            "Liferay ran out of heap. Raise it with 'ldm stop <project>' and then 'ldm run <project> --jvm-heap-max 8g'. 'ldm info' shows the JVM arguments in effect."
        ),
        r"OutOfMemoryError: Metaspace": (
            "Liferay ran out of metaspace. Raise it with 'ldm stop <project>' and then 'ldm run <project> --jvm-metaspace 1024m'. 'ldm info' shows the JVM arguments in effect."
        ),
        r"CodeCache is full|CodeHeap '[^']*' is full": (
            "The JVM code cache is full, so the compiler has stopped and Liferay will slow down. The usual cause is -XX:TieredStopAtLevel=1, which cuts the cache to 48 MB. Turn it off with 'ldm stop <project>' and then 'ldm run <project> --jvm-tiered-stop-at-level false'. 'ldm info' shows the JVM arguments in effect."
        ),
        r"java\.lang\.OutOfMemoryError": (
            "Liferay's JVM ran out of memory. 'ldm info' shows the JVM arguments in effect; heap and metaspace are set with --jvm-heap-max and --jvm-metaspace on 'ldm run' (after 'ldm stop')."
        ),
        r"ClusterBlockException|index\.blocks\.read_only": (
            "Elasticsearch write block detected due to low disk space threshold. LDM will attempt to auto-thaw or you can clear disk space."
        ),
    }

    # LDM-#2307: Tomcat echoes every JVM option at startup as `Command line
    # argument: -XX:...`, LDM's own flags included. Those are settings, never
    # errors.
    if "Command line argument:" in line:
        return None

    for pattern, advice in SIGNATURES.items():
        if re.search(pattern, line, re.IGNORECASE):
            return advice
    return None


def resolve_infrastructure_mode(mode_key, meta, defaults, args_override=None):  # noqa: PLR0911
    """
    Resolves the infrastructure mode (database_mode or search_mode), respecting legacy fallbacks.
    Prioritizes: 1. CLI Override, 2. Project Meta, 3. Defaults (with version-aware fallbacks).
    """
    try:
        from packaging.version import parse as parse_version
    except ImportError:

        def _fallback_parse(v_str):
            """Robust zero-dependency fallback for LDM version strings."""
            cleaned = str(v_str).lstrip("v").split("-")[0]
            parts = []
            for part in cleaned.split("."):
                try:
                    parts.append(int(part))
                except ValueError:
                    parts.append(0)
            while len(parts) < 3:
                parts.append(0)
            return tuple(parts[:3])

        parse_version = _fallback_parse  # type: ignore[assignment]

    if args_override:
        return args_override

    meta_val = meta.get(mode_key)
    if meta_val:
        return meta_val

    # Handle legacy boolean flags
    if (
        mode_key == "search_mode"
        and str(meta.get("use_shared_search")).lower() == "true"
    ):
        return "shared"

    ldm_version = meta.get("ldm_version", "0.0.0")
    # Projects created before v2.14.0 must fallback to legacy isolated/sidecar modes
    # to prevent accidentally hijacking a local sidecar into shared infrastructure.
    if parse_version(ldm_version) < parse_version("2.14.0"):
        if mode_key == "database_mode":
            return "isolated"
        if mode_key == "search_mode":
            return "sidecar"

    # Modern defaults (v2.14.0+)
    if mode_key == "database_mode":
        return defaults.get("database_mode", "shared")
    if mode_key == "search_mode":
        return defaults.get("search_mode", "shared")

    return defaults.get(mode_key)


def has_shared_projects(manager):
    """Returns True if any registered project utilizes shared database or search infrastructure."""
    if not hasattr(manager, "registry"):
        return False

    projects = manager.registry.get_projects()
    for _project_id, project_data in projects.items():
        from pathlib import Path

        path = Path(project_data.get("path", ""))
        if not path.exists():
            continue
        meta = manager.read_meta(path) or {}
        db_mode = resolve_database_mode(meta, manager.defaults)
        search_mode = resolve_infrastructure_mode("search_mode", meta, manager.defaults)
        if db_mode == "shared" or search_mode == "shared":
            return True
    return False


def is_continuation_line(line_str: str) -> bool:
    """Checks if a properties line ends in an active continuation backslash.

    Count trailing backslashes:
    - Odd count = active continuation.
    - Even count = escaped backslash (not continuation).
    """
    stripped = line_str.rstrip(" \t\r\n")
    backslash_count = 0
    for char in reversed(stripped):
        if char == "\\":
            backslash_count += 1
        else:
            break
    return (backslash_count % 2) != 0


class FileLock:
    """Cross-platform non-blocking file lock."""

    def __init__(self, lock_file_path):
        self.lock_file = Path(lock_file_path)
        self.fd = None

    def acquire(self, mode="w+", exclusive=True, retries=5):
        """Acquires a non-blocking flock. Employs fcntl.flock on Unix systems and msvcrt.locking (locking the first byte of the file) on Windows."""
        import atexit
        import random
        import time

        self.lock_file.parent.mkdir(parents=True, exist_ok=True)

        for attempt in range(retries):
            try:
                self._try_acquire(mode, exclusive)
                atexit.register(self.release)
                return
            except RuntimeError as e:
                if attempt == retries - 1:
                    # Final attempt failed; read PID of the process currently holding the lock for better logging
                    pid = None
                    try:
                        if self.lock_file.exists():
                            content = self.lock_file.read_text(encoding="utf-8").strip()
                            if content.isdigit():
                                pid = int(content)
                    except Exception:
                        pass
                    pid_msg = f" (held by PID {pid})" if pid else ""
                    raise RuntimeError(
                        f"Could not acquire lock on file: {self.lock_file}{pid_msg}"
                    ) from e

                # Exponential backoff with jitter
                wait = min(0.05 * (2**attempt) + random.uniform(0, 0.02), 1.0)
                time.sleep(wait)

    def _try_acquire(self, mode: str, exclusive: bool):
        self.fd = open(self.lock_file, mode)  # noqa: SIM115
        try:
            if os.name != "nt":
                import fcntl

                lock_type = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                fcntl.flock(self.fd, lock_type | fcntl.LOCK_NB)
            else:
                import msvcrt

                self.fd.seek(0)
                lock_type = msvcrt.LK_NBLCK if exclusive else msvcrt.LK_NBRLCK  # type: ignore[attr-defined]
                msvcrt.locking(self.fd.fileno(), lock_type, 1)  # type: ignore[attr-defined]

            if exclusive and ("w" in mode or "+" in mode):
                self.fd.truncate(0)
                self.fd.seek(0)
                self.fd.write(str(os.getpid()))
                self.fd.flush()

        except (BlockingIOError, PermissionError, OSError):
            if self.fd:
                self.fd.close()
                self.fd = None
            raise RuntimeError(f"Could not acquire lock on file: {self.lock_file}")

    def release(self):
        """Releases the active file lock and unregisters the exit handler."""
        import atexit

        atexit.unregister(self.release)
        if self.fd:
            try:
                if os.name != "nt":
                    import fcntl

                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                else:
                    import msvcrt

                    self.fd.seek(0)
                    msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            except Exception:
                pass
            self.fd.close()
            self.fd = None
            with contextlib.suppress(OSError):
                if self.lock_file.exists():
                    self.lock_file.unlink()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


class ProjectLock:
    """Application-level concurrency lock for workspace projects."""

    def __init__(self, project_path):
        self.lock_file = Path(project_path) / ".liferay-docker" / ".ldm_lock"
        self.fd = None

    def _try_acquire(self):
        import atexit

        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        self.fd = open(self.lock_file, "a+")  # noqa: SIM115
        try:
            if os.name != "nt":
                import fcntl

                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt

                self.fd.seek(0)
                msvcrt.locking(self.fd.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]

            self.fd.truncate(0)
            self.fd.seek(0)
            self.fd.write(f"PID: {os.getpid()}\n")
            self.fd.flush()
            atexit.register(self.release)
        except Exception:
            if self.fd:
                self.fd.close()
                self.fd = None
            raise

    def acquire(self, retries=5):
        """Acquires a non-blocking exclusive file lock on the project."""
        import random
        import time

        for attempt in range(retries):
            try:
                self._try_acquire()
                return
            except (BlockingIOError, PermissionError, OSError, RuntimeError) as e:
                if attempt == retries - 1:
                    # Final attempt failed; read PID of the process currently holding the lock for better logging
                    pid = None
                    try:
                        if self.lock_file.exists():
                            content = self.lock_file.read_text(encoding="utf-8").strip()
                            pid_str = (
                                content.split()[-1]
                                if content.startswith("PID: ")
                                else content
                            )
                            if pid_str.isdigit():
                                pid = int(pid_str)
                    except Exception:
                        pass
                    pid_msg = f" (held by PID {pid})" if pid else ""
                    raise RuntimeError(
                        "Concurrency Violation: Another instance of LDM is running on this project.\n"
                        f"Lock file: {self.lock_file}{pid_msg}\n"
                        "If this is incorrect, delete the lock file."
                    ) from e

                # Exponential backoff with jitter
                wait = min(0.05 * (2**attempt) + random.uniform(0, 0.02), 1.0)
                time.sleep(wait)

    def release(self):
        """Releases the lock and deletes the lock file."""
        import atexit

        atexit.unregister(self.release)
        if self.fd:
            try:
                if os.name != "nt":
                    import fcntl

                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                else:
                    import msvcrt

                    self.fd.seek(0)
                    msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            except Exception:
                pass
            self.fd.close()
            self.fd = None
            with contextlib.suppress(OSError):
                if self.lock_file.exists():
                    self.lock_file.unlink()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


def load_global_config_safe(config_path: Path) -> dict:
    """Loads global JSON config file with shared/exclusive locking and validation."""
    if not config_path.exists():
        return {}

    lock_file = config_path.with_suffix(config_path.suffix + ".lock")
    lock = FileLock(lock_file)
    try:
        lock.acquire(exclusive=False)
        # LDM-#2281: utf-8-sig, not utf-8. Windows PowerShell 5.1 and older
        # Notepad save UTF-8 with a byte-order mark, which plain utf-8 keeps and
        # json.loads rejects -- so a hand-edited ~/.ldmrc was ignored and every
        # setting fell back to its default. utf-8-sig reads both forms.
        content = config_path.read_text(encoding="utf-8-sig")
        if not content.strip():
            return {}
        return json.loads(content)
    except json.JSONDecodeError as e:
        UI.warning(
            f"Configuration file '{config_path}' contains invalid JSON syntax:\n"
            f"  {e.msg} at line {e.lineno}, column {e.colno}"
        )
        return {}
    except Exception as e:
        UI.warning(f"Failed to read configuration file '{config_path}': {e}")
        return {}
    finally:
        lock.release()


def save_global_config_safe(config_path: Path, data: dict) -> bool:
    """Saves global JSON config file securely and atomically with exclusive locking."""
    lock_file = config_path.with_suffix(config_path.suffix + ".lock")
    lock = FileLock(lock_file)
    try:
        lock.acquire(exclusive=True)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if platform.system().lower() != "windows":
            try:
                config_path.parent.chmod(0o700)
            except OSError:
                pass
        temp_file = config_path.with_suffix(config_path.suffix + ".tmp")

        # Write securely with 0600 permissions
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(temp_file, flags, 0o600)
        with open(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=4))

        temp_file.replace(config_path)
        if platform.system().lower() != "windows" and config_path.exists():
            config_path.chmod(0o600)
        return True
    except Exception as e:
        UI.warning(f"Failed to write configuration file '{config_path}': {e}")
        return False
    finally:
        lock.release()


def get_keyring_token(service_name: str, username: str) -> str | None:
    """Retrieves the token from the OS-native credential vault."""
    if (
        os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("LDM_NO_KEYRING") == "1"
    ):
        return None

    if keyring is not None:
        try:
            return keyring.get_password(service_name, username)
        except Exception as e:
            UI.debug(f"Failed to retrieve password from keyring: {e}")
    return None


def set_keyring_token(service_name: str, username: str, token: str) -> bool:
    """Saves the token to the OS-native credential vault."""
    if (
        os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("LDM_NO_KEYRING") == "1"
    ):
        return False

    if keyring is not None:
        try:
            keyring.set_password(service_name, username, token)
            return True
        except Exception as e:
            UI.debug(f"Failed to store password in keyring: {e}")
    return False


def delete_keyring_token(service_name: str, username: str) -> bool:
    """Removes a token from the OS-native credential vault (LDM-#2705).

    Returns True only when an entry existed and was removed; a missing entry,
    a disabled keyring and a backend error all return False.
    """
    if (
        os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("LDM_NO_KEYRING") == "1"
    ):
        return False

    if keyring is not None:
        try:
            if keyring.get_password(service_name, username) is None:
                return False
            keyring.delete_password(service_name, username)
            return True
        except Exception as e:
            UI.debug(f"Failed to delete password from keyring: {e}")
    return False


def is_safe_path(
    target_path: Path,
    member_name: str,
    is_link: bool = False,
    link_target: str | None = None,
) -> bool:
    """Verifies that a member name and optional link target resolve inside target_path."""
    try:
        target_path = Path(target_path).resolve()

        # Prevent Zip Slip / Tar Slip directory traversal vulnerabilities by rejecting traversal segments or absolute paths
        if Path(member_name).is_absolute() or ".." in member_name.split("/"):
            return False

        member_path = (target_path / member_name).resolve()
        if target_path not in member_path.parents and member_path != target_path:
            return False

        # Enforce that symbolic link destinations also resolve within the extraction root
        if is_link and link_target:
            if Path(link_target).is_absolute() or link_target.startswith("/"):
                return False

            link_dir = member_path.parent
            link_dest = (link_dir / link_target).resolve()
            if target_path not in link_dest.parents and link_dest != target_path:
                return False

        return True
    except Exception:
        return False
