"""Say so when a client-extension container ran out of memory (LDM-#2676).

An extension's `LCP.json` declares `memory`, and the composer applies it as a
hard Docker limit (LDM-#1918). When a service needs more, the kernel kills it
and Docker records `OOMKilled: true`. Nothing in LDM looked: `ldm run` and
`ldm wait` finished normally, and the extension stayed down, so the only way to
find out was `docker inspect`.

LDM does not raise the limit itself. The value is the user's, and it is what
Liferay Cloud applies too, so LDM's job is to name the file and the value to
change. Measured on 2026-12-09: `ecopulseheadlessauth`, declaring 50 MB, was
killed 5 seconds after it started, and nothing reported it.

The composer labels each extension container with its LCP id and its source
folder, so this needs no scan of the workspace: that scan rewrites files and
persists ports, which a report must not do.

`OOMKilled` alone misses kills. Measured on 2026-12-10 in ldm-cx-samples CI
(Ubuntu, cgroup v2): an extension declaring 10 MB was killed with exit 137 and
Docker reported `OOMKilled=false`. So an extension that exited 137 while its
project's Liferay is still running is reported too, as a likely memory kill.
Liferay still running rules out `ldm stop`, which stops everything and can also
end an extension with 137 when it ignores SIGTERM.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from ldm_core.ui import UI

EXTENSION_LABEL = "com.liferay.ldm.extension"
EXTENSION_SOURCE_LABEL = "com.liferay.ldm.extension.source"

# Docker's exit code for SIGKILL, which is how the kernel ends an OOM victim.
KILLED_EXIT_CODE = 137

# `memory` when LCP.json declares none (`workspace/metadata.py`, _parse_lcp_json).
DEFAULT_MEMORY_MB = 512

# Extensions start only once Liferay is healthy (`depends_on: service_healthy`),
# so a check made the moment Liferay is ready can arrive before an extension
# that is about to be killed has been. The measured kill came 5 s after start.
SETTLE_SECONDS = 15


def extension_labels(ext_id, source_dir) -> list[str]:
    """The labels the composer puts on an extension container."""
    return [
        f"{EXTENSION_LABEL}={ext_id}",
        f"{EXTENSION_SOURCE_LABEL}={Path(source_dir).as_posix()}",
    ]


def _run(cmd, run=None):
    """`run` is the caller's command runner, so tests that mock it cover this."""
    if run is None:
        from ldm_core.utils import run_command as run
    try:
        return run(cmd, check=False) or ""
    except Exception:
        return ""


def _extension_containers(project_name, docker_prefix, run=None):
    """(container, LCP id, source folder, exit code or None) per extension.

    The exit code is read from `.Status` ("Exited (137) 2 minutes ago", or
    "Restarting (137) ..." between retries), and is None for a container that
    has not exited.
    """
    out = _run(
        [
            *docker_prefix,
            "ps",
            "-a",
            "--filter",
            f"label=com.liferay.ldm.project={project_name}",
            "--filter",
            f"label={EXTENSION_LABEL}",
            "--format",
            "{{.Names}}\t{{.Label "
            f'"{EXTENSION_LABEL}"'
            "}}\t{{.Label "
            f'"{EXTENSION_SOURCE_LABEL}"'
            "}}\t{{.Status}}",
        ],
        run,
    )
    found = []
    for line in str(out).splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) >= 3 and parts[0]:
            found.append((*parts[:3], _exit_code(parts[3] if len(parts) > 3 else "")))
    return found


def _exit_code(status):
    """137 from "Exited (137) 2 minutes ago"; None when it has not exited.

    LDM-#2594: also from "Restarting (137) 3 seconds ago". Extension services
    run under `restart: on-failure:3`, so one the kernel killed is often between
    retries when this is asked, and its last exit is the kill.
    """
    match = re.match(r"(?:Exited|Restarting) \((-?\d+)\)", status)
    return int(match.group(1)) if match else None


def _liferay_running(project_name, docker_prefix, run=None):
    """Is this project's Liferay container up? Then nobody ran `ldm stop`."""
    out = _run(
        [
            *docker_prefix,
            "ps",
            "-q",
            "--filter",
            f"label=com.liferay.ldm.project={project_name}",
            "--filter",
            "label=com.docker.compose.service=liferay",
            "--filter",
            "status=running",
        ],
        run,
    )
    return bool(str(out).strip())


def _settle(names, docker_prefix, run=None):
    """Wait, once, until every running extension has been up SETTLE_SECONDS."""
    youngest = None
    for name in names:
        out = _run(
            [
                *docker_prefix,
                "inspect",
                "-f",
                "{{.State.Running}} {{.State.StartedAt}}",
                name,
            ],
            run,
        ).strip()
        running, _, started = out.partition(" ")
        if running != "true":
            continue
        try:
            # Docker writes nanoseconds; fromisoformat takes at most micro.
            stamp = started.replace("Z", "+00:00")
            head, dot, rest = stamp.partition(".")
            if dot:
                frac, tz = rest[:-6], rest[-6:]
                stamp = f"{head}.{frac[:6]}{tz}"
            age = (
                datetime.now(timezone.utc) - datetime.fromisoformat(stamp)
            ).total_seconds()
        except ValueError:
            continue
        youngest = age if youngest is None else min(youngest, age)
    if youngest is not None and youngest < SETTLE_SECONDS:
        time.sleep(SETTLE_SECONDS - max(youngest, 0))


def declared_memory(source_dir):
    """(MB, declared) for an extension folder: its LCP.json, or LDM's default."""
    try:
        data = json.loads((Path(source_dir) / "LCP.json").read_text(encoding="utf-8"))
        value = data.get("memory") if isinstance(data, dict) else None
        if value is not None:
            return int(value), True
    except (OSError, ValueError, TypeError):
        pass
    return DEFAULT_MEMORY_MB, False


def find_extension_oom_kills(
    project_name, target_name=None, settle=False, run=None
) -> list[dict]:
    """The project's extension containers the kernel killed for memory.

    Never raises and changes nothing: a container that cannot be inspected is
    left out, since "could not ask" is not "killed".
    """
    from ldm_core.docker_service import DockerService

    try:
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        containers = _extension_containers(project_name, docker_prefix, run)
        if containers and settle:
            _settle([c[0] for c in containers], docker_prefix, run)
        killed = []
        liferay_up = None
        for name, ext_id, source, exit_code in containers:
            confirmed = DockerService.container_was_oom_killed(
                name, target_name=target_name
            )
            if not confirmed:
                if exit_code != KILLED_EXIT_CODE:
                    continue
                if liferay_up is None:
                    liferay_up = _liferay_running(project_name, docker_prefix, run)
                if not liferay_up:
                    continue
            mb, declared = declared_memory(source)
            killed.append(
                {
                    "container": name,
                    "id": ext_id,
                    "lcp_json": str(Path(source) / "LCP.json"),
                    "memory_mb": mb,
                    "declared": declared,
                    "confirmed": bool(confirmed),
                }
            )
        return killed
    except Exception:
        return []


def killed_phrase(kill) -> str:
    """How sure LDM is: Docker said so, or only the exit code does."""
    if kill.get("confirmed", True):
        return "was killed for running out of memory"
    return (
        f"exited with code {KILLED_EXIT_CODE} while the project was running, "
        "most likely killed for running out of memory"
    )


def limit_sentence(kill) -> str:
    """Where the limit came from, for one entry of find_extension_oom_kills."""
    mb, lcp = kill["memory_mb"], kill["lcp_json"]
    if kill["declared"]:
        return f'Its limit is {mb} MB, from "memory": {mb} in {lcp}.'
    return f'Its limit is {mb} MB, LDM\'s default, because {lcp} declares no "memory".'


def report_extension_oom_kills(
    project_name, target_name=None, settle=True, run=None, project_ref=None
) -> int:
    """Print every extension of this project that was OOM-killed. Returns the count.

    `project_ref` is the name the user knows the project by, for the hint.
    """
    killed = find_extension_oom_kills(project_name, target_name, settle, run)
    for kill in killed:
        UI.error(
            f"\nClient extension '{kill['id']}' {killed_phrase(kill)} "
            f"(container {kill['container']})."
        )
        UI.info(limit_sentence(kill))
        UI.info(
            f"Raise \"memory\" in that LCP.json, then run 'ldm run {project_ref or project_name}' "
            "again. LDM applies the value as written and does not change it."
        )
    return len(killed)
