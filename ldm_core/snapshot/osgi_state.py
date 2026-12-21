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

Which hash `.Id` is depends on Docker's image store (LDM-#2764). On the
containerd store it is the registry digest; on the classic (overlay2) store it
is the image's config digest. Seeds are built on the containerd store, so a
classic-store engine never matched one and discarded every seed's state. The
registry digest is in `RepoDigests` on both stores, so it is what is recorded,
and a record matches any of the image's IDs.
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


def _inspect_ids(image, docker_prefix):
    """The image's registry digests, then its `.Id`; [] when not present."""
    try:
        out = subprocess.check_output(
            [
                *docker_prefix,
                "image",
                "inspect",
                "--format",
                "{{.Id}}{{range .RepoDigests}} {{.}}{{end}}",
                image,
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=_INSPECT_TIMEOUT,
        ).split()
    except (subprocess.SubprocessError, OSError):
        return []
    if not out:
        return []
    ids = [ref.rpartition("@")[2] for ref in out[1:] if "@" in ref]
    ids.append(out[0])
    return list(dict.fromkeys(i for i in ids if i))


def local_image_ids(image, docker_prefix, pull=True):
    """Every ID the local `image` is known by, registry digests first.

    Pulls the image if absent. Pulling here costs nothing extra: `compose up`
    pulls the same image a few seconds later, and the comparison needs it now.
    """
    if not isinstance(image, str) or not image:
        return []
    found = _inspect_ids(image, docker_prefix)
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
        return []
    return _inspect_ids(image, docker_prefix)


def local_image_id(image, docker_prefix, pull=True):
    """The ID to record for `image`: its registry digest, the same on every
    image store; `.Id` for a locally built image, which has none. Else None."""
    ids = local_image_ids(image, docker_prefix, pull=pull)
    return ids[0] if ids else None


def recorded_image_id(state_dir):
    marker = Path(state_dir) / IMAGE_MARKER
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _helper(run_command, mount, script, docker_prefix, env=None):
    """Run `script` in a throwaway alpine container with `mount` at /vol.

    On native Linux the state Docker wrote is owned by the container's user
    (uid 1000), not the user running LDM, so writing into or emptying the
    project's osgi/state folder from Python fails with EACCES -- observed in
    CI on the first version of this fix. A helper container can, as root.
    """
    argv = [*docker_prefix, "run", *helper_container_flags("osgi-state")]
    for key, value in (env or {}).items():
        argv += ["-e", f"{key}={value}"]
    argv += ["-v", f"{mount}:/vol", "alpine", "sh", "-c", script]
    run_command(argv, check=False)


_WRITE_MARKER = (
    f'printf "%s\\n" "$LDM_IMAGE_ID" > /vol/{IMAGE_MARKER} '
    f"&& chown 1000:1000 /vol/{IMAGE_MARKER}"
)


def record_image_id(state_dir, image_id, run_command=None, docker_prefix=None):
    """Stamp `state_dir` with the image that produced its OSGi state.

    Never raises: a snapshot must not fail over the record. When the folder is
    owned by the container's user, the record is written by a helper container.
    """
    if not image_id:
        return
    state_dir = Path(state_dir)
    if not state_dir.is_dir():
        return
    try:
        (state_dir / IMAGE_MARKER).write_text(image_id + "\n", encoding="utf-8")
        return
    except OSError:
        pass
    if run_command is not None and docker_prefix is not None:
        _helper(
            run_command,
            str(state_dir),
            _WRITE_MARKER,
            docker_prefix,
            env={"LDM_IMAGE_ID": image_id},
        )


def record_in_volume(run_command, volume_name, image_id, docker_prefix):
    """Stamp the live state volume, so dehydration copies the record out with
    the right owner. Only an existing volume (see `clear_volume`)."""
    if not image_id or not _volume_exists(volume_name, docker_prefix):
        return
    _helper(
        run_command,
        volume_name,
        _WRITE_MARKER,
        docker_prefix,
        env={"LDM_IMAGE_ID": image_id},
    )


def state_matches_image(state_dir, image_id):
    """(usable, reason). Usable only when the recorded ID is this image's.

    `image_id` is one ID or all of them (`local_image_ids`): a record made on
    the other image store holds a different one of the same image's IDs.
    """
    recorded = recorded_image_id(state_dir)
    if not recorded:
        return False, "it records no Liferay image (made before LDM v2.27.0)"
    ids = {image_id} if isinstance(image_id, str) else set(image_id or ())
    ids.discard("")
    if not ids:
        return False, "the Liferay image could not be inspected to compare"
    if recorded not in ids:
        return False, "it was built by a different Liferay image build"
    return True, ""


def empty_dir(path, run_command=None, docker_prefix=None):
    """Remove everything inside `path`, keeping the directory itself.

    Falls back to a helper container for what Python cannot remove -- state
    owned by the container's user on native Linux.
    """
    import shutil

    path = Path(path)
    if not path.is_dir():
        return
    for item in path.iterdir():
        try:
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        left = any(path.iterdir())
    except OSError:
        left = True
    if left and run_command is not None and docker_prefix is not None:
        _helper(run_command, str(path), "find /vol -mindepth 1 -delete", docker_prefix)


def _volume_exists(volume_name, docker_prefix):
    try:
        subprocess.check_call(
            [*docker_prefix, "volume", "inspect", volume_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_INSPECT_TIMEOUT,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    return True


def clear_volume(run_command, volume_name, docker_prefix):
    """Empty a named volume in place.

    In place rather than `docker volume rm`: a stopped container still
    references the volume, so removing it fails -- which is one reason the old
    `--clean-state` body could never have worked.

    Only an existing volume: `docker run -v name:/vol` would otherwise CREATE
    one, without LDM's ownership labels (LDM-#2243).
    """
    if not _volume_exists(volume_name, docker_prefix):
        return
    _helper(
        run_command,
        volume_name,
        "find /vol -mindepth 1 -delete; chown 1000:1000 /vol",
        docker_prefix,
    )


def wipe_osgi_state(manager, root, meta, reason, target_name=None):
    """Empty the project's OSGi state everywhere it lives, so Liferay rebuilds it.

    The project's `osgi/state` folder AND the live volume: emptying only the
    volume let the next run restore it from the folder, and emptying only the
    folder left the volume as it was.
    """
    root = Path(root)
    UI.warning(f"Clearing the OSGi state of '{root.name}': {reason}.")
    docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
    empty_dir(root / "osgi" / "state", manager.run_command, docker_prefix)
    if str(meta.get("persist_osgi", "false")).lower() == "true":
        return  # the folder IS the mount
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
        docker_prefix = DockerService.get_docker_cmd_prefix(
            getattr(manager, "target", None)
        )
        record_image_id(
            state_dir,
            local_image_id(
                manager.composer._resolve_liferay_image(meta),
                docker_prefix,
                pull=False,
            ),
            manager.run_command,
            docker_prefix,
        )
    except Exception as e:  # never fail a snapshot over the record
        UI.debug(f"Could not record the OSGi state's image: {e}")
