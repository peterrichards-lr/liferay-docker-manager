"""OSGi state that belongs to the image it runs on. LDM-#2564.

A project's OSGi state reaches its `<container>-state` volume from the
project's `osgi/state` folder, which a seed or a snapshot restore fills. Every
`ldm run` copies that folder into the volume again (`_hydrate_named_volumes`),
so state built by a different Liferay build came back however often the volume
was deleted. A 2026.q4.1 seed did exactly that: Liferay waited forever on
three theme bundles that never activated.

So OSGi state now carries the ID of the image that produced it (`.ldm_image`,
written when a snapshot dehydrates the volume), and is restored only onto that
same image. Docker image IDs are content hashes: the same build gives the same
ID on every machine, a rebuilt tag a different one. State with no record --
every seed and snapshot made before this -- is skipped once, and Liferay
builds its own. The database is never touched here.
"""

import subprocess
from pathlib import Path

from ldm_core.constants import IMAGE_PULL_TIMEOUT
from ldm_core.docker_service import DockerService
from ldm_core.ui import UI
from ldm_core.utils import helper_container_flags, sanitize_id

#: Written beside the OSGi state: the ID of the image that produced it.
IMAGE_MARKER = ".ldm_image"

#: Seconds allowed for `docker image inspect`. A pull is done by Docker itself.
_INSPECT_TIMEOUT = 30


def state_volume_name(meta, root):
    """The project's OSGi state volume, named as the composer declares it."""
    return f"{sanitize_id(meta.get('container_name') or Path(root).name)}-state"


def local_image_id(image, docker_prefix, pull=True):
    """The local ID (sha256:...) of `image`, pulling it if absent; else None.

    Pulling here costs nothing extra: `compose up` pulls the same image a few
    seconds later, and the comparison needs it now.
    """
    if not isinstance(image, str) or not image:
        return None

    def inspect():
        try:
            out = subprocess.check_output(
                [*docker_prefix, "image", "inspect", "--format", "{{.Id}}", image],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=_INSPECT_TIMEOUT,
            ).strip()
        except (subprocess.SubprocessError, OSError):
            return None
        return out or None

    found = inspect()
    if found or not pull:
        return found
    UI.detail(f"Pulling '{image}' to check the project's OSGi state against it...")
    try:
        subprocess.check_call(
            [*docker_prefix, "pull", image],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=IMAGE_PULL_TIMEOUT,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    return inspect()


def recorded_image_id(state_dir):
    marker = Path(state_dir) / IMAGE_MARKER
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def record_image_id(state_dir, image_id):
    """Stamp `state_dir` with the image that produced its OSGi state."""
    if not image_id:
        return
    state_dir = Path(state_dir)
    if state_dir.is_dir():
        (state_dir / IMAGE_MARKER).write_text(image_id + "\n", encoding="utf-8")


def state_matches_image(state_dir, image_id):
    """(usable, reason). Usable only when the recorded ID is this image's."""
    recorded = recorded_image_id(state_dir)
    if not recorded:
        return False, "it records no Liferay image (made before LDM v2.27.0)"
    if not image_id:
        return False, "the Liferay image could not be inspected to compare"
    if recorded != image_id:
        return False, "it was built by a different Liferay image build"
    return True, ""


def empty_dir(path):
    """Remove everything inside `path`, keeping the directory itself."""
    import shutil

    path = Path(path)
    if not path.is_dir():
        return
    for item in path.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)


def clear_volume(run_command, volume_name, docker_prefix):
    """Empty a named volume in place.

    In place rather than `docker volume rm`: a stopped container still
    references the volume, so removing it fails -- which is one reason the old
    `--clean-state` body could never have worked.

    Only an existing volume: `docker run -v name:/vol` would otherwise CREATE
    one, without LDM's ownership labels (LDM-#2243).
    """
    try:
        subprocess.check_call(
            [*docker_prefix, "volume", "inspect", volume_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_INSPECT_TIMEOUT,
        )
    except (subprocess.SubprocessError, OSError):
        return
    run_command(
        [
            *docker_prefix,
            "run",
            *helper_container_flags("clean-osgi-state"),
            "-v",
            f"{volume_name}:/vol",
            "alpine",
            "sh",
            "-c",
            "find /vol -mindepth 1 -delete; chown 1000:1000 /vol",
        ],
        check=False,
    )


def wipe_osgi_state(manager, root, meta, reason, target_name=None):
    """Empty the project's OSGi state everywhere it lives, so Liferay rebuilds it.

    The project's `osgi/state` folder AND the live volume: emptying only the
    volume let the next run restore it from the folder, and emptying only the
    folder left the volume as it was.
    """
    root = Path(root)
    UI.warning(f"Clearing the OSGi state of '{root.name}': {reason}.")
    empty_dir(root / "osgi" / "state")
    if str(meta.get("persist_osgi", "false")).lower() == "true":
        return  # the folder IS the mount
    docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
    clear_volume(manager.run_command, state_volume_name(meta, root), docker_prefix)


def record_for_project(manager, paths):
    """Stamp the project's saved OSGi state with its image before archiving.

    Covers `--persist-osgi`, where the state lives in the folder itself and no
    volume is dehydrated. Harmless when dehydration already wrote the same ID.
    """
    state_dir = Path(paths.get("state") or Path(paths["root"]) / "osgi" / "state")
    try:
        if not state_dir.is_dir() or not any(
            p.name != IMAGE_MARKER for p in state_dir.iterdir()
        ):
            return
        meta = manager.read_meta(paths["root"])
        target_name = getattr(manager, "target", None)
        record_image_id(
            state_dir,
            local_image_id(
                manager.composer._resolve_liferay_image(meta),
                DockerService.get_docker_cmd_prefix(target_name),
                pull=False,
            ),
        )
    except Exception as e:  # never fail a snapshot over the record
        UI.debug(f"Could not record the OSGi state's image: {e}")
