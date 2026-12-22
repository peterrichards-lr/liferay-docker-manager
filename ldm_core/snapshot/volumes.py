import time
from pathlib import Path

from ldm_core.docker_service import DockerService
from ldm_core.snapshot import osgi_state
from ldm_core.ui import UI
from ldm_core.utils import helper_container_flags, sanitize_id, volume_label_flags


class VolumesSnapshotService:
    def __init__(self, facade):
        self.facade = facade
        self.manager = facade.manager
        self.args = facade.manager.args

    def _sync_volume(
        self,
        host_path,
        volume_name,
        direction="to_volume",
        project=None,
        project_uuid=None,
    ):
        """Synchronizes data between a host directory and a Docker Named Volume.

        LDM-#2243: `project` and `project_uuid` are not optional in practice --
        they are what makes the volume reclaimable. They default to None only
        so the signature stays compatible with existing callers in tests; a
        volume created without them is invisible to `ldm prune` for the rest of
        its life, because Docker applies volume labels only at creation.
        """
        host_path_abs = Path(host_path).resolve()
        if not host_path_abs.exists():
            host_path_abs.mkdir(parents=True, exist_ok=True)

        target_name = getattr(self.manager, "target", None) or getattr(
            self.args, "node", None
        )
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        # Ensure volume exists. LDM-#2243: created WITH ownership labels. This
        # call used to be a bare `volume create <name>`, so every volume the
        # snapshot, restore and import paths produced carried nothing --
        # permanently unreclaimable by the label-driven sweep, and mislabelled
        # by `--legacy-volumes` as predating ownership labelling.
        self.manager.run_command(
            [
                *docker_prefix,
                "volume",
                "create",
                *volume_label_flags(volume_name, project, project_uuid),
                volume_name,
            ],
            check=False,
        )

        src = "/host" if direction == "to_volume" else "/vol"
        dst = "/vol" if direction == "to_volume" else "/host"

        # Note: We use 'tar' piped to 'tar' to safely copy the entire directory structure
        # (including hidden files and deep nesting) without relying on shell expansion quirks in Alpine.
        # LDM-420: We MUST chown the files to 1000:1000 (liferay) when hydrating the volume,
        # otherwise the Alpine container creates them as root, causing 404 access errors.
        chown_cmd = f" && chown -R 1000:1000 {dst}" if direction == "to_volume" else ""
        cmd = [
            *docker_prefix,
            "run",
            *helper_container_flags("volume-copy"),
            "-v",
            f"{host_path_abs.as_posix()}:/host",
            "-v",
            f"{volume_name}:/vol",
            "alpine",
            "sh",
            "-c",
            f"tar -cC {src} . | tar -xC {dst}{chown_cmd}",
        ]

        try:
            if self.manager.verbose:
                UI.detail(
                    f"  + Syncing volume {UI.CYAN}{volume_name}{UI.COLOR_OFF} ({direction})..."
                )
            res = self.manager.run_command(cmd, check=False)
            if res is None:
                UI.warning(
                    f"Failed to sync volume {volume_name}: Command execution returned error status."
                )
                return False
            return True
        except Exception as e:
            UI.warning(f"Failed to sync volume {volume_name}: {e}")
            return False

    def _dehydrate_named_volumes(self, paths):
        """Copies data from Docker Named Volumes back to the host for snapshotting."""
        if not self.manager.composer.is_using_named_volumes():
            return

        meta = self.manager.read_meta(paths["root"])
        # LDM-#1512: sanitize_id, because this becomes a DOCKER volume
        # name. LDM-#1307 keeps metadata verbatim and transcodes only for
        # Docker, so `Saarbrücken` in meta is `Saarbruecken` in the daemon.
        # Using the raw value addressed a volume that does not exist,
        # created an empty one, and left the seed stranded on the host.
        c_name = sanitize_id(meta.get("container_name") or paths["root"].name)

        for target in ["data", "state"]:
            volume_name = f"{c_name}-{target}"
            host_path = paths[target]
            UI.detail(
                f"  + Dehydrating volume {UI.CYAN}{volume_name}{UI.COLOR_OFF} to host..."
            )
            if target == "state":
                # LDM-#2564: the snapshot -- and so every seed made from one --
                # records the image this OSGi state was built by. Written into
                # the VOLUME, so the copy below brings it out with the owner
                # the rest of the state has: on native Linux that folder is
                # not writable by the user running LDM.
                target_name = getattr(self.manager, "target", None) or getattr(
                    self.args, "node", None
                )
                docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
                osgi_state.record_in_volume(
                    self.manager.run_command,
                    volume_name,
                    osgi_state.local_image_id(
                        self.manager.composer._resolve_liferay_image(meta),
                        docker_prefix,
                        pull=False,
                    ),
                    docker_prefix,
                )
            self._sync_volume(
                host_path,
                volume_name,
                direction="from_volume",
                project=c_name,
                project_uuid=meta.get("uuid"),
            )

    def hydrate_named_volumes_with_sync_wait(self, paths, meta_defaults=None):
        """Hydrates Named Volumes after a mandatory host filesystem sync wait.

        LDM Architecture Mandate: after extracting a backup/snapshot to the host,
        LDM MUST wait a minimum of 2 seconds before hydrating Docker Named Volumes,
        to compensate for VirtioFS/gRPC-FUSE sync lag on macOS hypervisors. Every
        restore path that hydrates named volumes from freshly-extracted host files
        MUST go through this helper rather than calling _hydrate_named_volumes()
        directly, so the sync wait can't be forgotten on a new code path.
        """
        if not self.manager.composer.is_using_named_volumes():
            return

        time.sleep(2)
        UI.detail("  + Hydrating internal Docker volumes...")
        self._hydrate_named_volumes(paths, meta_defaults=meta_defaults)

    def _hydrate_named_volumes(self, paths, meta_defaults=None):
        """Copies data from the host into Docker Named Volumes after extraction.

        `meta_defaults` supplies keys the project's meta does not have yet.
        LDM-#2764: a seed is restored before a new project's meta is written,
        and the seed carries none, so the OSGi-state check resolved the image
        with no tag -- `liferay/dxp:latest` -- and compared the seed against
        whatever `latest` was local. Every seed whose tag was not that image
        lost its OSGi state.
        """
        self.osgi_state_discarded = False
        if not self.manager.composer.is_using_named_volumes():
            return

        meta = dict(meta_defaults or {})
        meta.update(
            {
                k: v
                for k, v in (self.manager.read_meta(paths["root"]) or {}).items()
                if v
            }
        )
        # LDM-#1512: sanitize_id, because this becomes a DOCKER volume
        # name. LDM-#1307 keeps metadata verbatim and transcodes only for
        # Docker, so `Saarbrücken` in meta is `Saarbruecken` in the daemon.
        # Using the raw value addressed a volume that does not exist,
        # created an empty one, and left the seed stranded on the host.
        c_name = sanitize_id(meta.get("container_name") or paths["root"].name)
        target_name = getattr(self.manager, "target", None) or getattr(
            self.args, "node", None
        )
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        for target in ["data", "state"]:
            volume_name = f"{c_name}-{target}"
            host_path = paths[target]
            # LDM-#2243: created WITH ownership labels, same set the composer
            # declares. This is the call that produced the unlabelled volumes
            # `ldm prune --all` could never reclaim.
            self.manager.run_command(
                [
                    *docker_prefix,
                    "volume",
                    "create",
                    *volume_label_flags(volume_name, c_name, meta.get("uuid")),
                    volume_name,
                ],
                check=False,
            )

            has_files = False
            if host_path.exists():
                try:
                    has_files = any(
                        p.name != osgi_state.IMAGE_MARKER for p in host_path.iterdir()
                    )
                except Exception:
                    has_files = False

            # LDM-#2564: OSGi state is restored only onto the image that built
            # it. A seed's state from another build of the same tag hung
            # Liferay on bundles that never activated, and came back on every
            # run because this copy re-filled the volume from the folder.
            if target == "state" and has_files:
                image_id = osgi_state.local_image_ids(
                    self.manager.composer._resolve_liferay_image(meta), docker_prefix
                )
                usable, why = osgi_state.state_matches_image(host_path, image_id)
                if not usable:
                    UI.warning(
                        f"Not restoring the saved OSGi state into {volume_name}: "
                        f"{why}. Liferay rebuilds it on this start (a slower "
                        "first boot); the database is kept."
                    )
                    osgi_state.empty_dir(
                        host_path, self.manager.run_command, docker_prefix
                    )
                    osgi_state.clear_volume(
                        self.manager.run_command, volume_name, docker_prefix
                    )
                    self.osgi_state_discarded = True
                    continue

            if has_files:
                UI.detail(
                    f"  + Hydrating volume {UI.CYAN}{volume_name}{UI.COLOR_OFF} from host..."
                )
                self._sync_volume(
                    host_path,
                    volume_name,
                    direction="to_volume",
                    project=c_name,
                    project_uuid=meta.get("uuid"),
                )
            else:
                # LDM-#1117: Guarantee 1000:1000 (liferay) ownership on empty named volume root
                # before container boot so Docker Compose initialization doesn't leave it root-owned.
                chown_cmd = [
                    *docker_prefix,
                    "run",
                    *helper_container_flags("chown"),
                    "-v",
                    f"{volume_name}:/vol",
                    "alpine",
                    "chown",
                    "-R",
                    "1000:1000",
                    "/vol",
                ]
                self.manager.run_command(chown_cmd, check=False)

    def _restore_cloud_volume(self, paths, choice_path, project_meta):  # noqa: C901, PLR0912, PLR0915
        UI.detail("  + Restoring cloud data volume...")
        target_data = paths["data"]
        from ldm_core.utils import safe_mkdir

        safe_mkdir(target_data, parents=True, exist_ok=True)

        volume_tgz = choice_path / "volume.tgz"

        if volume_tgz.exists():
            hash_file = target_data / ".ldm_volume.sha256"
            skip_extraction = False
            has_files = False
            try:
                if target_data.exists():
                    has_files = any(
                        item
                        for item in target_data.iterdir()
                        if item.name not in (".DS_Store", ".ldm_volume.sha256")
                    )
            except Exception:
                pass

            if has_files and hash_file.exists():
                try:
                    from ldm_core.utils import calculate_sha256

                    current_hash = calculate_sha256(volume_tgz)
                    cached_hash = hash_file.read_text().strip()
                    if current_hash == cached_hash:
                        skip_extraction = True
                        UI.detail(
                            "  + Volume archive unchanged (hash matched). Skipping extraction."
                        )
                except Exception:
                    pass

            if not skip_extraction:
                self.manager.run_command(
                    ["tar", "-xzf", str(volume_tgz), "-C", str(target_data)]
                )
                try:
                    from ldm_core.utils import calculate_sha256

                    current_hash = calculate_sha256(volume_tgz)
                    hash_file.write_text(current_hash)
                except Exception:
                    pass
        else:
            import shutil

            from ldm_core.utils import safe_rmtree

            if target_data.exists():
                safe_rmtree(target_data)

            UI.detail("  + Unpacking volume to host...")
            shutil.copytree(str(choice_path / "volume"), str(target_data))

            self.hydrate_named_volumes_with_sync_wait(paths)

        UI.success("Cloud volume restoration completed.")

        try:
            doclib_root = target_data / "document_library"
            if doclib_root.exists():
                is_simple = False
                for company_dir in doclib_root.iterdir():
                    if company_dir.is_dir() and company_dir.name.isdigit():
                        subdirs = [
                            d
                            for d in company_dir.iterdir()
                            if d.is_dir() and d.name.isdigit()
                        ]
                        if subdirs:
                            for s in subdirs:
                                grandkids = [
                                    d
                                    for d in s.iterdir()
                                    if d.is_dir() and d.name.isdigit()
                                ]
                                if not grandkids:
                                    is_simple = True
                                    break
                    if is_simple:
                        break

                if is_simple:
                    UI.detail("  + Detected simplified FileSystemStore layout.")
                    project_meta["dl_store_impl"] = (
                        "com.liferay.portal.store.file.system.FileSystemStore"
                    )
                else:
                    project_meta["dl_store_impl"] = (
                        "com.liferay.portal.store.file.system.AdvancedFileSystemStore"
                    )
                self.manager.write_meta(paths["root"], project_meta)
        except Exception as e:
            UI.debug(f"Store detection failed: {e}")
