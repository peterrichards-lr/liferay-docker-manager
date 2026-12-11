import time
from pathlib import Path

from ldm_core.ui import UI
from ldm_core.utils import shared_database_name

# LDM-#1410: every Docker call in the restore path is bounded. Unbounded, a
# stalled socket wedges `ldm restore` forever -- observed at 84 minutes on three
# machines across two runtimes, unkillable with Ctrl+C, behind a hint that said
# it had finished. A timeout turns that into a clear failure at a known step.
#
# Generous rather than tight: starting the database may pull its image on a
# clean machine. The point is to bound it at all, not to be strict.
_DB_START_TIMEOUT = 300  # `compose up -d <db>` -- may include an image pull
_DB_PROBE_TIMEOUT = 30  # `docker ps` probes -- fast, or the socket is gone


class DatabaseSnapshotService:
    def __init__(self, facade):
        self.facade = facade
        self.manager = facade.manager
        self.args = facade.manager.args

    def _snapshot_database(self, project_meta, container_name, snap_dir, paths):  # noqa: C901, PLR0912
        from ldm_core.utils import (
            ldm_manages_database_container,
            resolve_database_config,
        )

        # LDM-#1511: engine and mode together. A dump is taken by exec'ing into
        # a container LDM runs, so BOTH have to hold: an engine that can be
        # dumped, and a mode in which there is something to dump it from. The
        # engine test alone used to cover this only because `db_type:
        # "external"` was not an engine.
        db_type, db_mode = resolve_database_config(
            project_meta or {},
            self.manager.defaults,
            db_type=project_meta.get("db_type", "hypersonic"),
        )
        db_snapshot_file = None
        if db_type in ["mysql", "postgresql", "mariadb"] and (
            ldm_manages_database_container(db_mode)
        ):
            db_container = project_meta.get("db_container_name")
            if db_mode == "shared":
                # LDM-#1361: was hardcoded, so a shared MySQL project dumped
                # from the PostgreSQL container. The restore path 160 lines
                # below already resolved this per engine; only the snapshot
                # path did not, which is the asymmetry the single resolver
                # removes.
                from ldm_core.utils import shared_database_container

                db_container = shared_database_container(db_type)

            target_name = getattr(self.manager, "target", None) or (
                project_meta.get("target") if isinstance(project_meta, dict) else None
            )
            from ldm_core.docker_service import DockerService

            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

            if not db_container:
                for suffix in ["-db", "-db-1"]:
                    candidate = f"{container_name}{suffix}"
                    if self.manager.run_command(
                        [*docker_prefix, "ps", "-q", "-f", f"name=^{candidate}$"],
                        timeout=_DB_PROBE_TIMEOUT,
                    ):
                        db_container = candidate
                        break

            # LDM-#2688: a stopped database used to skip the dump silently.
            # The snapshot then wrote `includes_database: false`, printed
            # "Snapshot saved" and exited 0 -- a snapshot of a database
            # project without its database, which restores to an empty portal.
            # Start it for the dump instead, the way the restore path already
            # does, and stop it again afterwards so the project is left as
            # found. A database that cannot be started fails the snapshot.
            started_db_svc = None
            if not (
                db_container
                and self.manager.run_command(
                    [*docker_prefix, "ps", "-q", "-f", f"name=^{db_container}$"],
                    timeout=_DB_PROBE_TIMEOUT,
                )
            ):
                db_container, started_db_svc = self._start_database_for_dump(
                    db_type,
                    db_mode,
                    container_name,
                    paths,
                    target_name,
                    docker_prefix,
                )

            try:
                db_snapshot_file = snap_dir / "database.sql"
                UI.detail(f"Triggering orchestrated database snapshot ({db_type})...")

                db_name = "lportal"
                if db_mode == "shared":
                    db_name = shared_database_name(paths["root"].name)

                if db_type in ["mysql", "mariadb"]:
                    dump_cmd = [
                        *docker_prefix,
                        "exec",
                        db_container,
                        "mysqldump",
                        "-u",
                        "lportal",
                        "-ptest",
                        "--opt",
                        "--add-drop-table",
                        db_name,
                    ]
                else:
                    dump_cmd = [
                        *docker_prefix,
                        "exec",
                        db_container,
                        "pg_dump",
                        "-U",
                        "lportal",
                        "--clean",
                        "--if-exists",
                        db_name,
                    ]

                try:
                    with open(db_snapshot_file, "wb") as db_f:
                        self.manager.run_command(dump_cmd, stdout_file=db_f)
                    if db_snapshot_file.stat().st_size > 0:
                        UI.success("Database dump completed.")
                    else:
                        if db_snapshot_file and db_snapshot_file.exists():
                            import time

                            for _ in range(5):
                                try:
                                    db_snapshot_file.unlink()
                                    break
                                except OSError:
                                    time.sleep(0.2)
                        UI.die("Database dump returned no content.", exit_code=3)
                except Exception as e:
                    if db_snapshot_file and db_snapshot_file.exists():
                        import time

                        for _ in range(5):
                            try:
                                db_snapshot_file.unlink()
                                break
                            except OSError:
                                time.sleep(0.2)
                    UI.die(f"Database dump failed: {e}", exit_code=3)
            finally:
                if started_db_svc:
                    self._stop_database_after_dump(started_db_svc, paths, target_name)
        return db_snapshot_file

    def _start_database_for_dump(
        self, db_type, db_mode, container_name, paths, target_name, docker_prefix
    ):
        """Start a stopped database so it can be dumped (LDM-#2688).

        Returns ``(container, service)``: ``service`` is the compose service
        this call started and must stop again, or None for the shared global
        database, which other projects use and is left running. Exits 3 when
        the database cannot be started or never accepts connections.
        """
        from ldm_core.docker_service import DockerService
        from ldm_core.utils import sanitize_id

        if db_mode == "shared":
            from ldm_core.utils import shared_database_container

            UI.info("The shared database is not running; starting it for the dump...")
            # Waits for readiness itself and exits 3 if the database never comes up.
            self.manager.infra.setup_global_database(db_type=db_type)
            return shared_database_container(db_type), None

        UI.info("The database container is stopped; starting it for the dump...")
        db_svc = f"{sanitize_id(paths['root'].name)}-db"
        compose_base = DockerService.get_compose_cmd_prefix(target_name)
        if compose_base:
            self.manager.run_command(
                [*compose_base, "up", "-d", db_svc],
                cwd=str(paths["root"]),
                check=False,
                timeout=_DB_START_TIMEOUT,
            )

        if db_type in ["mysql", "mariadb"]:
            probe = ["mysqladmin", "ping", "-h", "127.0.0.1", "-ulportal", "-ptest"]
        else:
            probe = ["pg_isready", "-U", "lportal", "-d", "postgres"]

        for _ in range(30):
            for suffix in ["-db", "-db-1"]:
                candidate = f"{container_name}{suffix}"
                if self.manager.run_command(
                    [*docker_prefix, "ps", "-q", "-f", f"name=^{candidate}$"],
                    timeout=_DB_PROBE_TIMEOUT,
                ) and (
                    self.manager.run_command(
                        [*docker_prefix, "exec", candidate, *probe],
                        check=False,
                        capture_output=True,
                        timeout=_DB_PROBE_TIMEOUT,
                    )
                    is not None
                ):
                    return candidate, db_svc
            time.sleep(2)

        if compose_base:
            self._stop_database_after_dump(db_svc, paths, target_name)
        UI.die(
            "The database container is stopped and could not be started for the "
            "snapshot, so no snapshot was taken.",
            tip="Start the project with 'ldm start', then run 'ldm snapshot' again.",
            exit_code=3,
        )
        return None, None  # unreachable: UI.die exits

    def _stop_database_after_dump(self, db_svc, paths, target_name):
        """Stop the database this snapshot started, leaving the project as found."""
        from ldm_core.docker_service import DockerService

        compose_base = DockerService.get_compose_cmd_prefix(target_name)
        if not compose_base:
            return
        try:
            self.manager.run_command(
                [*compose_base, "stop", db_svc],
                cwd=str(paths["root"]),
                check=False,
                timeout=_DB_START_TIMEOUT,
            )
            UI.info("Stopped the database container again.")
        except Exception as e:
            UI.warning(
                f"Could not stop the database container after the dump: {e}. "
                "It is still running; stop it with 'ldm stop' if you need to."
            )

    def _restore_database(self, paths, choice_path, project_meta, container_name):  # noqa: C901, PLR0912, PLR0915
        sql_file = choice_path / "database.sql"
        db_gz = choice_path / "database.gz"

        if db_gz.exists() and not sql_file.exists():
            UI.detail("  + Decompressing cloud database dump...")
            import gzip
            import shutil

            try:
                with gzip.open(str(db_gz), "rb") as f_in:
                    with open(str(sql_file), "wb") as f_out:
                        shutil.copyfileobj(f_in, f_out)
                UI.success("Cloud database dump decompressed.")
            except Exception as e:
                UI.warning(f"Failed to decompress {db_gz.name}: {e}")

        from ldm_core.utils import (
            ldm_manages_database_container,
            resolve_database_config,
        )

        db_type, db_mode = resolve_database_config(
            project_meta or {},
            self.manager.defaults,
            db_type=project_meta.get("db_type", "hypersonic"),
        )
        if db_type == "hypersonic":
            UI.success("  + Hypersonic database restored successfully (file-based).")
        elif not ldm_manages_database_container(db_mode):
            # LDM-#1511: same reasoning as the snapshot path -- a restore
            # streams SQL into a container LDM runs, and in `external` mode
            # there is none. LDM must not touch someone else's server.
            UI.warning(
                f"Skipping database restore: in '{db_mode}' mode LDM does not "
                "run this database. Restore the dump yourself if you need it."
            )
        elif sql_file.exists():
            try:
                import tempfile

                scrubbed = False
                with tempfile.NamedTemporaryFile(
                    dir=str(sql_file.parent), delete=False, mode="w", encoding="utf-8"
                ) as temp_file:
                    temp_sql = Path(temp_file.name)

                    with open(str(sql_file), encoding="utf-8", errors="ignore") as f_in:
                        first_chunk = f_in.read(4096)
                        if "\\restrict" in first_chunk:
                            UI.detail(
                                "  + Scrubbing Cloud-specific meta-commands from SQL dump..."
                            )
                            f_in.seek(0)
                            for line in f_in:
                                if line.startswith("\\restrict") or line.startswith(
                                    "\\unrestrict"
                                ):
                                    continue
                                temp_file.write(line)
                            scrubbed = True

                if scrubbed:
                    from ldm_core.utils import safe_move

                    safe_move(str(temp_sql), str(sql_file))
                elif temp_sql.exists():
                    temp_sql.unlink(missing_ok=True)
            except Exception as e:
                UI.debug(f"SQL scrub failed: {e}")
                if "temp_sql" in locals() and temp_sql.exists():
                    temp_sql.unlink(missing_ok=True)

            UI.detail(f"Triggering orchestrated database restore ({db_type})...")

            # LDM-#1410: no terminal hint -- this is an internal step of the
            # restore, not the end of a user-facing stop.
            self.manager.runtime.cmd_stop(
                paths["root"].name, service="liferay", emit_hint=False
            )

            target_name = getattr(self.manager, "target", None) or (
                project_meta.get("target") if isinstance(project_meta, dict) else None
            )
            from ldm_core.docker_service import DockerService

            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

            db_container = project_meta.get("db_container_name")
            if db_mode == "shared":
                from ldm_core.utils import shared_database_container

                db_container = shared_database_container(db_type)

            if not db_container:
                for suffix in ["-db", "-db-1"]:
                    candidate = f"{container_name}{suffix}"
                    if self.manager.run_command(
                        [*docker_prefix, "ps", "-q", "-f", f"name=^{candidate}$"]
                    ):
                        db_container = candidate
                        break

            if not db_container or not self.manager.run_command(
                [*docker_prefix, "ps", "-q", "-f", f"name=^{db_container}$"],
                timeout=_DB_PROBE_TIMEOUT,
            ):
                # UI.info, not UI.detail: the latter is gated behind
                # --info/--verbose (LDM-#1036), so the one line that locates a
                # block here was invisible by default -- the same mistake
                # LDM-#1306 and LDM-#1341 each had to correct.
                UI.info("Starting the database container for the restore...")
                if db_mode == "shared":
                    self.manager.infra.setup_global_database(db_type=db_type)
                else:
                    compose_base = DockerService.get_compose_cmd_prefix(target_name)
                    if compose_base:
                        from ldm_core.utils import sanitize_id

                        # LDM-#1307: the compose file defines this service under
                        # the sanitized name; the raw directory name will not
                        # resolve for a non-ASCII project.
                        db_svc = f"{sanitize_id(paths['root'].name)}-db"
                        self.manager.run_command(
                            [*compose_base, "up", "-d", db_svc],
                            cwd=str(paths["root"]),
                            timeout=_DB_START_TIMEOUT,
                        )

                        for _i in range(10):
                            time.sleep(2)
                            for suffix in ["-db", "-db-1"]:
                                candidate = f"{container_name}{suffix}"
                                if self.manager.run_command(
                                    [
                                        *docker_prefix,
                                        "ps",
                                        "-q",
                                        "-f",
                                        f"name=^{candidate}$",
                                    ],
                                    timeout=_DB_PROBE_TIMEOUT,
                                ):
                                    db_container = candidate
                                    break
                            if db_container:
                                break

            if db_mode == "shared" and db_container:
                UI.detail(
                    f"Waiting for shared database ({UI.CYAN}{db_container}{UI.COLOR_OFF}) to be ready..."
                )
                start_wait = time.time()
                while time.time() - start_wait < 60:
                    status = self.manager.get_container_status(db_container)
                    if status in {"healthy", "running"}:
                        time.sleep(2)
                        break
                    if status == "exited":
                        # LDM-#1548: UI.error prints and RETURNS, and
                        # handlers/snapshot.py ignores what this returns -- so
                        # a bare `return` here made `ldm snapshot restore`
                        # print "Restore complete." and exit 0 with the dump
                        # never applied. The sibling failure at the end of
                        # _execute_orchestrated_db_restore already dies with 3.
                        UI.die(
                            f"Global database container '{db_container}' exited unexpectedly.",
                            exit_code=3,
                        )
                    time.sleep(2)

            if db_container:
                self._execute_orchestrated_db_restore(
                    db_container, db_type, sql_file, paths, project_meta
                )
            else:
                # LDM-#1548: there is a database.sql to restore and nowhere to
                # restore it to. Falling off the end here reported success.
                UI.die(
                    "  ! Could not find database container for restore.",
                    exit_code=3,
                )

    def _execute_orchestrated_db_restore(  # noqa: C901, PLR0912, PLR0915
        self, db_container, db_type, sql_file, paths, project_meta
    ):
        """Internal helper to execute a robust SQL import into a running DB container."""
        import subprocess

        from ldm_core.utils import resolve_database_mode

        target_name = getattr(self.manager, "target", None) or (
            project_meta.get("target") if isinstance(project_meta, dict) else None
        )
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        db_mode = resolve_database_mode(project_meta or {}, self.manager.defaults)
        db_name = "lportal"
        if db_mode == "shared":
            db_name = shared_database_name(paths["root"].name)

        def _wipe_db():
            # LDM-#2140: hoisted so BOTH engines report the same way. It used
            # to live inside the PostgreSQL branch, which is why the MySQL one
            # below had no verdict to set and no warning to reach.
            wipe_success = False

            # 1. Clean Slate (LDM-410)
            # Cloud dumps often lack DROP TABLE commands. We must wipe the target DB first.
            if db_type == "postgresql":
                UI.detail("  - Wiping existing PostgreSQL database schema...")
                # LDM-416: Liferay's official image sets POSTGRES_USER=lportal, meaning the
                # default 'postgres' user DOES NOT EXIST. We must use lportal (which is granted superuser).
                # We use a comprehensive DO block to drop all objects in the public schema
                # to guarantee a clean slate without needing to drop the database itself.
                wipe_script = """
                DO $$ DECLARE
                    r RECORD;
                BEGIN
                    FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname = 'public') LOOP
                        EXECUTE 'DROP TABLE IF EXISTS public.' || quote_ident(r.tablename) || ' CASCADE';
                    END LOOP;
                    FOR r IN (SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'S') LOOP
                        EXECUTE 'DROP SEQUENCE IF EXISTS public.' || quote_ident(r.relname) || ' CASCADE';
                    END LOOP;
                    FOR r IN (SELECT viewname FROM pg_views WHERE schemaname = 'public') LOOP
                        EXECUTE 'DROP VIEW IF EXISTS public.' || quote_ident(r.viewname) || ' CASCADE';
                    END LOOP;

                    -- LDM-416: Clear Large Objects to prevent pg_largeobject_metadata_oid_index collisions
                    -- 'lo_unlink' is insufficient for Liferay's usage pattern. We must directly delete.
                    DELETE FROM pg_largeobject_metadata;
                    DELETE FROM pg_largeobject;

                    -- Mock cloudsqlsuperuser to prevent ON_ERROR_STOP=1 from aborting LCP imports
                    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'cloudsqlsuperuser') THEN
                        CREATE ROLE cloudsqlsuperuser;
                    END IF;
                END $$;
                """
                # LDM-418: Execute via stdin instead of -c to prevent multi-line parsing failures across docker exec
                # We wrap this in a retry loop because a freshly created Postgres container
                # will initialize and then restart itself, causing temporary connection refusals.
                for _wipe_attempt in range(6):  # Up to ~30 seconds wait
                    try:
                        subprocess.run(
                            [
                                *docker_prefix,
                                "exec",
                                "-i",
                                db_container,
                                "psql",
                                "-U",
                                "lportal",
                                "-d",
                                db_name,
                            ],
                            input=wipe_script.encode("utf-8"),
                            check=True,
                            capture_output=True,
                        )
                        wipe_success = True
                        break
                    except subprocess.CalledProcessError as e:
                        # LDM-423: Capture both stdout and stderr for robust error parsing
                        # psql sometimes sends connection errors to stdout
                        raw_err = (e.stderr or b"").decode(errors="ignore")
                        raw_out = (e.stdout or b"").decode(errors="ignore")
                        err_out = f"{raw_err} {raw_out}".lower()

                        if (
                            "shutting down" in err_out
                            or "starting up" in err_out
                            or "does not exist" in err_out
                            or "no such file or directory" in err_out
                        ):
                            UI.debug(f"DB initializing, waiting... ({err_out.strip()})")
                            time.sleep(5)
                        else:
                            UI.warning(f"  ! Non-fatal wipe error: {err_out.strip()}")
                            break  # Other SQL error, stop retrying
                    except Exception as e:
                        UI.warning(f"  ! Wipe encountered an error: {e}")
                        break

            elif db_type in ["mysql", "mariadb"]:
                UI.detail("  - Wiping existing MySQL database...")
                # LDM-#2140: this fired once with check=False and read nothing,
                # while the PostgreSQL branch above retried, classified the
                # error and reported a verdict. The retry is not a PostgreSQL
                # concern: its own comment says a freshly created container
                # "will initialize and then restart itself, causing temporary
                # connection refusals", which is a container-lifecycle
                # property. The official MySQL and MariaDB entrypoints do the
                # same -- a temporary server runs initialisation, then stops
                # and restarts. So this branch was exposed to exactly the race
                # the one above was built to survive, and could not report
                # losing it: the import then landed on a schema that was never
                # emptied, with "Wiping existing MySQL database..." printed
                # either way because the detail line precedes the command.
                wipe_cmd = [
                    *docker_prefix,
                    "exec",
                    db_container,
                    "mysql",
                    "-u",
                    "lportal",
                    "-ptest",
                    "-e",
                    f"DROP DATABASE IF EXISTS {db_name}; CREATE DATABASE {db_name};",
                ]
                for _wipe_attempt in range(6):  # Up to ~30 seconds wait
                    try:
                        subprocess.run(wipe_cmd, check=True, capture_output=True)
                        wipe_success = True
                        break
                    except subprocess.CalledProcessError as e:
                        # Same handling as the PostgreSQL branch (LDM-423):
                        # the client does not reliably use stderr.
                        raw_err = (e.stderr or b"").decode(errors="ignore")
                        raw_out = (e.stdout or b"").decode(errors="ignore")
                        err_out = f"{raw_err} {raw_out}".lower()

                        if (
                            "can't connect" in err_out
                            or "connection refused" in err_out
                            or "server has gone away" in err_out
                            or "is starting" in err_out
                            or "no such file or directory" in err_out
                        ):
                            UI.debug(f"DB initializing, waiting... ({err_out.strip()})")
                            time.sleep(5)
                        else:
                            UI.warning(f"  ! Non-fatal wipe error: {err_out.strip()}")
                            break  # Other SQL error, stop retrying
                    except Exception as e:
                        UI.warning(f"  ! Wipe encountered an error: {e}")
                        break

            if db_type in ("postgresql", "mysql", "mariadb") and not wipe_success:
                UI.warning(
                    "  ! Could not confirm successful schema wipe. Restore may fail."
                )

        # 2. Build Import Command as a list
        import_cmd = []
        if db_type == "postgresql":
            # LDM-410: Use standard user and enforce error stopping for reliability
            import_cmd = [
                *docker_prefix,
                "exec",
                "-i",
                db_container,
                "psql",
                "-U",
                "lportal",
                "-d",
                db_name,
                "-v",
                "ON_ERROR_STOP=1",
            ]
        elif db_type in ["mysql", "mariadb"]:
            import_cmd = [
                *docker_prefix,
                "exec",
                "-i",
                db_container,
                "mysql",
                "-u",
                "lportal",
                "-ptest",
                db_name,
            ]

        # 3. Execute with Retry
        if import_cmd:
            success = False
            baseline_file = Path(sql_file).parent / ".restore_baseline.sql"
            baseline_dump_cmd = []
            if db_type in ["mysql", "mariadb"]:
                baseline_dump_cmd = [
                    *docker_prefix,
                    "exec",
                    db_container,
                    "mysqldump",
                    "-u",
                    "lportal",
                    "-ptest",
                    "--opt",
                    "--add-drop-table",
                    db_name,
                ]
            elif db_type == "postgresql":
                baseline_dump_cmd = [
                    *docker_prefix,
                    "exec",
                    db_container,
                    "pg_dump",
                    "-U",
                    "lportal",
                    "--clean",
                    "--if-exists",
                    db_name,
                ]

            has_baseline = False
            if baseline_dump_cmd:
                try:
                    with open(baseline_file, "wb") as bf:
                        subprocess.run(
                            baseline_dump_cmd,
                            stdout=bf,
                            stderr=subprocess.PIPE,
                            check=False,
                        )
                    if baseline_file.exists() and baseline_file.stat().st_size > 0:
                        has_baseline = True
                except Exception as e:
                    UI.debug(f"Could not create pre-restore baseline (non-fatal): {e}")

            for i in range(3):  # Retry up to 3 times for flaky Docker IO
                # LDM-422: We MUST wipe the DB at the start of EVERY retry attempt.
                # If attempt 1 fails halfway through, the tables are created. Attempt 2 will instantly
                # fail with "relation already exists" unless the schema is dropped again.
                _wipe_db()
                try:
                    # Pipe the file stream directly via stdin to prevent memory buffering and command injection
                    with open(sql_file, "rb") as sql_f:
                        subprocess.run(
                            import_cmd,
                            stdin=sql_f,
                            check=True,
                            capture_output=True,
                        )
                    success = True
                    break
                except subprocess.CalledProcessError as e:
                    # LDM-423: Capture both for better debugging
                    raw_err = (e.stderr or b"").decode(errors="ignore")
                    raw_out = (e.stdout or b"").decode(errors="ignore")
                    err_out = f"{raw_err} {raw_out}".strip()

                    if i < 2:
                        UI.warning(f"  ! Restore attempt {i + 1} failed, retrying...")
                        UI.debug(f"  ! Error: {err_out}")
                        time.sleep(5)
                    else:
                        UI.error(
                            f"  ! Database restore failed after 3 attempts: {err_out}"
                        )
                except Exception as e:
                    if i < 2:
                        UI.warning(f"  ! Restore attempt {i + 1} failed, retrying...")
                        UI.debug(f"  ! Error: {e}")
                        time.sleep(5)
                    else:
                        UI.error(f"  ! Database restore failed after 3 attempts: {e}")

            if not success:
                if has_baseline and baseline_file.exists():
                    UI.detail("Restoring database to the pre-restore baseline...")
                    _wipe_db()
                    try:
                        with open(baseline_file, "rb") as bf_read:
                            subprocess.run(
                                import_cmd,
                                stdin=bf_read,
                                check=True,
                                capture_output=True,
                            )
                        UI.detail(
                            "Original database data has been successfully restored."
                        )
                    except Exception as e:
                        UI.error(f"Failed to restore original database baseline: {e}")

                if baseline_file.exists():
                    try:
                        baseline_file.unlink()
                    except OSError:
                        pass

                UI.die(
                    "Database restore failed after all retries. Original data has been preserved.",
                    exit_code=3,
                )

            if baseline_file.exists():
                try:
                    baseline_file.unlink()
                except OSError:
                    pass

            if success:
                UI.success("  + Database restored successfully.")

                # LDM-410: Auto-update virtualhost to match local hostname

                host_name = project_meta.get("host_name", "localhost")
                from ldm_core.utils import resolve_database_mode

                db_mode = resolve_database_mode(
                    project_meta or {}, self.manager.defaults
                )
                db_name = "lportal"
                if db_mode == "shared":
                    db_name = shared_database_name(paths["root"].name)

                # LDM-#2141: both branches below discarded what run_command
                # returned. `UI.detail` announces the sync BEFORE the statement
                # runs, and `+ Database restored successfully.` is printed
                # directly above -- so a restore that left the SOURCE machine's
                # hostname in the database looked exactly like one that worked.
                # This is also the last statement in the method and the caller
                # reads nothing back, so there was no later chance to notice.
                vh_result = None
                vh_attempted = False

                if db_type == "postgresql":
                    UI.detail(f"  - Synchronizing Virtual Host entries to: {host_name}")
                    vh_attempted = True
                    vh_result = self.manager.run_command(
                        [
                            *docker_prefix,
                            "exec",
                            db_container,
                            "psql",
                            "-U",
                            "lportal",
                            "-d",
                            db_name,
                            "-c",
                            f"UPDATE virtualhost SET hostname = '{host_name}';",  # nosec B608
                        ],
                        check=False,
                    )
                elif db_type in ["mysql", "mariadb"]:
                    UI.detail(f"  - Synchronizing Virtual Host entries to: {host_name}")
                    vh_attempted = True
                    vh_result = self.manager.run_command(
                        [
                            *docker_prefix,
                            "exec",
                            db_container,
                            "mysql",
                            "-u",
                            "lportal",
                            "-ptest",
                            "-e",
                            f"UPDATE {db_name}.virtualhost SET hostname = '{host_name}';",  # nosec B608
                        ],
                        check=False,
                    )

                # A warning, not a failure: the dump IS restored and the
                # database is usable. But the symptom of a stale hostname --
                # a site that will not resolve, or OAuth redirect URIs
                # registered against the wrong host -- appears far from this
                # point and with nothing connecting it back.
                if vh_attempted and vh_result is None:
                    UI.warning(
                        f"  ! Could not synchronize Virtual Host entries to "
                        f"'{host_name}'. The project may still answer on the "
                        f"hostname it was snapshotted from. See "
                        f"'~/.ldm/last-command.log' for the database client's "
                        f"own error."
                    )
