"""Which Docker containers and volumes belong to which project (LDM-#2777).

Teardown used to find a project's leftovers with `docker ps`/`volume ls`
filters that included a name prefix, `name=^<project>-`. A prefix is not an
identity: for two projects `demo` and `demo-staging`, removing `demo` removed
`demo-staging`'s containers on every `ldm rm`/`down`/`reset`, and its volumes,
database included, on `--delete`. The confirmation named only `demo`.

This module decides ownership in Python, on exact strings, from the evidence
each resource carries. The most specific evidence present decides, and the
pieces are never combined:

1. `com.liferay.ldm.project.uuid` (since v2.18.0): ours only if it is our UUID.
2. `com.liferay.ldm.project`: ours only if it names us.
3. `com.docker.compose.project`: ours only if it names us. Every compose
   container carries it, so containers never need a name match.
4. An exact name this project declares or derives (its container names, the
   share inspector proxy, `<c>-data`/`-state`/`<db>-db-data`, and the names in
   its compose file).
5. A name prefix, only for unlabelled resources. The prefix is attributed to
   the registered project with the LONGEST matching name, as LDM-#2313 does for
   search indices. A resource whose longest match is this project, but which
   matched nothing above, is AMBIGUOUS: an unlabelled leftover that may be ours
   or may belong to a project that no longer exists.

Docker's `name=` filter is documented only as "all or part of the name". It is
not used here at all: the inventory lists everything, with labels, and every
decision is an exact comparison.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

OWNED = "owned"
FOREIGN = "foreign"
AMBIGUOUS = "ambiguous"

UUID_LABEL = "com.liferay.ldm.project.uuid"
PROJECT_LABEL = "com.liferay.ldm.project"
COMPOSE_LABEL = "com.docker.compose.project"

_FIELD_SEP = "\t"


@dataclass(frozen=True)
class Resource:
    """A container or volume as Docker reports it."""

    name: str
    uuid: str = ""
    project: str = ""
    compose_project: str = ""


@dataclass
class Owner:
    """What identifies one project's Docker resources."""

    stem: str
    uuid: str = ""
    aliases: set[str] = field(default_factory=set)
    container_names: set[str] = field(default_factory=set)
    volume_names: set[str] = field(default_factory=set)

    def names_me(self, label_value):
        return label_value == self.stem or label_value in self.aliases


def _clean(value):
    value = (value or "").strip()
    return "" if value == "<no value>" else value


def _compose_declared_names(root):
    """Container and volume names the project's compose file declares."""
    containers: set[str] = set()
    volumes: set[str] = set()
    compose = Path(root) / "docker-compose.yml"
    try:
        import yaml

        data = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    except Exception:
        return containers, volumes
    for svc in (data.get("services") or {}).values():
        if isinstance(svc, dict) and svc.get("container_name"):
            containers.add(str(svc["container_name"]))
    for key, vol in (data.get("volumes") or {}).items():
        if isinstance(vol, dict) and vol.get("name"):
            volumes.add(str(vol["name"]))
        elif vol is None and key:
            # An undeclared-name volume: compose names it `<project>_<key>`
            # and stamps the compose label, so step 3 already covers it.
            continue
    return containers, volumes


def owner_for(root, meta):
    """Build the Owner for a project directory and its meta."""
    from ldm_core.runtime.orchestration import _reset_volume_for
    from ldm_core.utils import sanitize_id

    meta = meta or {}
    root = Path(root)
    stem = sanitize_id(meta.get("container_name") or root.name)
    aliases = {
        a
        for a in (
            root.name,
            sanitize_id(root.name),
            meta.get("project_name"),
            sanitize_id(meta.get("project_name")) if meta.get("project_name") else None,
        )
        if a
    }

    containers = {stem, f"{root.name}-lfr-tunnel-inspector-proxy"}
    for key in ("liferay_container_name", "db_container_name", "tunnel_container_name"):
        if meta.get(key):
            containers.add(sanitize_id(meta[key]))

    volumes = set()
    for target in ("data", "state", "db"):
        name = _reset_volume_for(target, stem, meta)
        if name:
            volumes.add(name)

    declared_containers, declared_volumes = _compose_declared_names(root)
    containers |= declared_containers
    volumes |= declared_volumes

    return Owner(
        stem=stem,
        uuid=str(meta.get("uuid") or ""),
        aliases=aliases,
        container_names=containers,
        volume_names=volumes,
    )


def other_owners(manager, root=None):
    """Owners of every registered project except `root`. Never raises.

    With no `root`, every registered project; callers then drop their own
    entry by stem.

    A failure to enumerate returns an empty list, which makes the prefix step
    stricter, not looser: with no other stems known, a prefix match on an
    unlabelled resource is AMBIGUOUS, and ambiguous resources are never
    removed without an explicit answer.
    """
    owners: list[Owner] = []
    try:
        this = Path(root).resolve() if root is not None else None
        entries = manager.find_dxp_roots()
        if not isinstance(entries, list):
            return owners
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not path:
                continue
            path = Path(path)
            try:
                if this is not None and path.resolve() == this:
                    continue
            except OSError:
                continue
            try:
                meta = manager.read_meta(path) or {}
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            owners.append(owner_for(path, meta))
    except Exception:
        return []
    return owners


def _classify_by_label(resource, this):
    """Steps 1-3: the most specific label present decides, alone."""
    if resource.uuid:
        return OWNED if this.uuid and resource.uuid == this.uuid else FOREIGN
    for value in (resource.project, resource.compose_project):
        if value:
            return OWNED if this.names_me(value) else FOREIGN
    return None


def classify(resource, kind, this, others):
    """OWNED, FOREIGN, AMBIGUOUS, or None for a resource unrelated to `this`.

    `kind` is "container" or "volume" and selects which exact names apply.
    """
    by_label = _classify_by_label(resource, this)
    if by_label:
        return by_label

    def exact(owner):
        names = owner.container_names if kind == "container" else owner.volume_names
        return resource.name in names

    if exact(this) or any(exact(o) for o in others):
        return OWNED if exact(this) else FOREIGN

    best = None
    for owner in (this, *others):
        stem = owner.stem
        if (resource.name == stem or resource.name.startswith(stem + "-")) and (
            best is None or len(stem) > len(best.stem)
        ):
            best = owner
    if best is None:
        return None
    return AMBIGUOUS if best is this else FOREIGN


def _inventory(manager, docker_prefix, kind, timeout):
    if kind == "container":
        cmd = [*docker_prefix, "ps", "-a"]
        name_field = "{{.Names}}"
    else:
        cmd = [*docker_prefix, "volume", "ls"]
        name_field = "{{.Name}}"
    fmt = _FIELD_SEP.join(
        [
            name_field,
            f'{{{{.Label "{UUID_LABEL}"}}}}',
            f'{{{{.Label "{PROJECT_LABEL}"}}}}',
            f'{{{{.Label "{COMPOSE_LABEL}"}}}}',
        ]
    )
    out = manager.run_command(
        [*cmd, "--format", fmt],
        check=False,
        capture_output=True,
        timeout=timeout,
    )
    resources = []
    for line in (out or "").splitlines():
        parts = line.split(_FIELD_SEP)
        if not parts or not parts[0].strip():
            continue
        parts += [""] * (4 - len(parts))
        resources.append(
            Resource(
                name=parts[0].strip(),
                uuid=_clean(parts[1]),
                project=_clean(parts[2]),
                compose_project=_clean(parts[3]),
            )
        )
    return resources


def resolve(manager, docker_prefix, kind, this, others, timeout):
    """{OWNED: [...], FOREIGN: [...], AMBIGUOUS: [...]} names for one kind.

    Raises whatever the inventory call raises; callers degrade on it.
    """
    result: dict[str, list[str]] = {OWNED: [], FOREIGN: [], AMBIGUOUS: []}
    for res in _inventory(manager, docker_prefix, kind, timeout):
        verdict = classify(res, kind, this, others)
        if verdict == FOREIGN and not (
            res.name == this.stem or res.name.startswith(this.stem + "-")
        ):
            # Every other project's resources are foreign; only the ones a
            # name prefix would once have swept are worth reporting.
            continue
        if verdict:
            result[verdict].append(res.name)
    return result
