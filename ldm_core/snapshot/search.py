import json
import time

from ldm_core.ui import UI
from ldm_core.utils import search_index_pattern

# LDM-#2689: how long a restored index may answer `_count` with an error
# before it is reported dead -- 10 probes, 3 s apart, about 30 s in all.
_DEAD_INDEX_ATTEMPTS = 10
_DEAD_INDEX_RETRY_SECONDS = 3


class SearchSnapshotService:
    def __init__(self, facade):
        self.facade = facade
        self.manager = facade.manager
        self.args = facade.manager.args
        # LDM-#2744: whether `_snapshot_search` started shared search, so
        # `stop_search_started_for_snapshot` can put it back.
        self.started_search_for_snapshot = False

    def _resolve_docker_prefix(self, project_meta=None):
        """Resolves the docker CLI prefix for the project's active target.

        Shared infra containers (e.g. `liferay-search-global`) live on
        whichever node the project resolves to -- see
        docs/explanation/remote-node-architecture.md.
        """
        target_name = getattr(self.manager, "target", None) or (
            project_meta.get("target") if isinstance(project_meta, dict) else None
        )
        from ldm_core.docker_service import DockerService

        return DockerService.get_docker_cmd_prefix(target_name)

    def _snapshot_search(self, project_meta, root, timestamp, container_name):
        search_snapshot_name = None
        search_name = "liferay-search-global"
        docker_prefix = self._resolve_docker_prefix(project_meta)

        if str(project_meta.get("use_shared_search", "false")).lower() == "true":
            # LDM-#2744: this used to skip the search snapshot, with no message,
            # whenever shared search was stopped -- which it is for a project
            # whose containers are all stopped. The snapshot then reported
            # success without an index, and restoring it cleared the project's
            # indices with nothing to put back. Start it, as the database half
            # does since LDM-#2688, or stop here.
            if not self.manager.run_command(
                [*docker_prefix, "ps", "-q", "-f", f"name=^{search_name}$"]
            ):
                self._start_search_for_snapshot(project_meta)
            # LDM-#1355: Elasticsearch requires snapshot names to be
            # lowercase and rejects anything else outright:
            #
            #   invalid_snapshot_name_exception: Invalid snapshot name
            #   [Saarbruecken_20260826_120000], must be lowercase
            #
            # Unlike the index prefix -- which Liferay lowercases for us in
            # CompanyIdIndexNameBuilder.setIndexNamePrefix -- nothing
            # normalises this, so every capitalised project silently failed
            # to snapshot its search state.
            search_snapshot_name = f"{container_name}_{timestamp}".lower()
            UI.detail(
                f"Triggering orchestrated search snapshot: {search_snapshot_name}..."
            )
            # LDM-#1355: the response is now inspected. `curl -s` with no
            # --fail and an unchecked return meant Elasticsearch's rejection
            # was swallowed and the name was still handed back to the caller,
            # which records it in meta as `search_snapshot`. A restore then
            # looked for a snapshot that had never been created. A snapshot
            # that was not taken must not be reported as taken.
            response = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "curl",
                    "-s",
                    "-X",
                    "PUT",
                    f"localhost:9200/_snapshot/liferay_backup/{search_snapshot_name}?wait_for_completion=false",
                    "-H",
                    "Content-Type: application/json",
                    "-d",
                    json.dumps({"indices": search_index_pattern(container_name)}),
                ],
                check=False,
            )
            if not self._snapshot_accepted(response):
                UI.warning(
                    "Elasticsearch refused the search snapshot "
                    f"'{search_snapshot_name}'; search state will NOT be "
                    "included in this snapshot."
                )
                if response:
                    UI.detail(f"Elasticsearch said: {str(response).strip()}")
                return None
        return search_snapshot_name

    def _search_target(self, project_meta):
        """The target node shared search lives on, as `_resolve_docker_prefix`."""
        return getattr(self.manager, "target", None) or (
            project_meta.get("target") if isinstance(project_meta, dict) else None
        )

    def _start_search_for_snapshot(self, project_meta):
        """Start stopped shared search for the snapshot, or exit 3 (LDM-#2744).

        `ensure_global_search_started` is what `ldm start` and `ldm restore`
        use: it waits until the cluster is usable and never provisions a
        missing container, so a snapshot cannot create an empty node and save
        nothing from it.
        """
        UI.info("Shared search is not running; starting it for the search snapshot...")
        if not self.manager.infra.ensure_global_search_started(
            target_name=self._search_target(project_meta), fatal=False
        ):
            UI.die(
                "Shared search could not be started, so no snapshot was taken: "
                "it would not include this project's search index.",
                tip="Start the project with 'ldm start', then run 'ldm snapshot' again.",
                exit_code=3,
            )
        self.started_search_for_snapshot = True

    def stop_search_started_for_snapshot(self, project_meta):
        """Stop shared search again if the snapshot started it (LDM-#2744).

        Other projects share it, so it is stopped only when no LDM project is
        running. An unanswerable scan leaves it running: a stray running
        container costs memory, a stopped one breaks a project's search.
        """
        if not self.started_search_for_snapshot:
            return
        self.started_search_for_snapshot = False
        try:
            live = self.manager.infra.scan_running_projects()
        except Exception:
            live = None
        if live is None or live:
            UI.info("Left shared search running: other LDM projects may be using it.")
            return
        from ldm_core.docker_service import DockerService

        DockerService.stop(
            "liferay-search-global", target_name=self._search_target(project_meta)
        )
        UI.info("Stopped shared search again.")

    @staticmethod
    def _snapshot_accepted(response):
        """True when Elasticsearch acknowledged the snapshot request (LDM-#1355).

        A missing response is treated as accepted: `docker exec ... curl` can
        legitimately return nothing, and this must not turn a working snapshot
        into a reported failure. Only an explicit error payload counts as a
        refusal.
        """
        if not response:
            return True

        text = str(response)
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            # Not JSON -- fall back to looking for the error shape in the text.
            lowered = text.lower()
            return not ('"error"' in lowered or "exception" in lowered)

        return not (isinstance(payload, dict) and payload.get("error"))

    def _restore_search(self, choice_path, meta, container_name):
        """Returns the restored indices that cannot answer a search (LDM-#2316)."""
        search_snapshot_name = meta.get("search_snapshot")
        search_name = "liferay-search-global"
        docker_prefix = self._resolve_docker_prefix(meta)

        search_running = bool(
            self.manager.run_command(
                [*docker_prefix, "ps", "-q", "-f", f"name=^{search_name}$"]
            )
        )

        # LDM-#2119: clearing the project's indices is a property of RESTORING,
        # not of having a search snapshot to put back.
        #
        # This used to sit inside the branch below, so a snapshot taken while
        # search was a sidecar, taken before search existed, or whose search
        # snapshot failed, skipped it entirely. The database was replaced and
        # the previous build's documents survived beside it -- 189 orphaned
        # object-entry documents on the reported run.
        #
        # The reindex scheduled by `handlers/snapshot.py` is what made this
        # look handled. It is not the same thing: a reindex re-adds documents
        # for classes that still have indexers, and an orphaned document is
        # precisely one whose class no longer has one.
        if search_running:
            self._delete_project_indices(container_name, docker_prefix)
        elif search_snapshot_name and search_snapshot_name != "None":
            UI.error(
                "Global search service not running. Could not restore search indices."
            )
            return []
        else:
            # Nothing to restore and nothing reachable to clear. Say so rather
            # than returning silently: the indices, wherever they are, still
            # hold the previous build's documents.
            UI.warning(
                "Global search service not running; this project's existing "
                "indices were not cleared. Documents from the previous build "
                "may survive this restore."
            )
            return []

        if not (search_snapshot_name and search_snapshot_name != "None"):
            # Indices cleared, nothing to put back. The reindex scheduled by
            # `handlers/snapshot.py` rebuilds what Liferay can index, which is
            # now the whole of it rather than a layer over stale documents.
            return []

        UI.detail(f"Triggering orchestrated search restore: {search_snapshot_name}...")

        self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                search_name,
                "curl",
                "-s",
                "-X",
                "POST",
                f"localhost:9200/_snapshot/liferay_backup/{search_snapshot_name}/_restore",
                "-H",
                "Content-Type: application/json",
                "-d",
                json.dumps(
                    {
                        "indices": search_index_pattern(container_name),
                        "include_global_state": False,
                    }
                ),
            ]
        )

        if self._wait_for_search_restore(
            search_snapshot_name, container_name, docker_prefix=docker_prefix
        ):
            dead = self._indices_that_cannot_search(container_name, docker_prefix)
            if dead:
                UI.warning(
                    f"Search restore finished, but {len(dead)} index(es) cannot "
                    f"answer a search: {', '.join(dead)}.\n"
                    "Liferay's reindex will write nothing to them, so anything "
                    "backed by search will be empty (LDM-#2316).\n"
                    "Fix: run 'docker restart liferay-search-global' (this briefly "
                    "interrupts search for every project using it), then restart "
                    "this project so Liferay reindexes."
                )
                # LDM-#2316: returned so cmd_restore can fail the restore
                # rather than end on "Restore complete." over them.
                return dead
            UI.success("Search restore completed.")
        else:
            UI.warning(
                "Search restore timed out or might be still in progress. Verify index status later."
            )
        return []

    def _wait_for_search_snapshot(self, snapshot_name, timeout=120, docker_prefix=None):
        docker_prefix = docker_prefix or self._resolve_docker_prefix()
        search_name = "liferay-search-global"
        start_time = time.time()
        while time.time() - start_time < timeout:
            res = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "curl",
                    "-s",
                    "localhost:9200/_snapshot/liferay_backup/" + snapshot_name,
                ],
                check=False,
            )
            if res and '"state":"SUCCESS"' in res:
                return True
            if res and '"state":"FAILED"' in res:
                return False
            time.sleep(5)
        return False

    def _wait_for_search_restore(
        self, snapshot_name, container_name, timeout=60, docker_prefix=None
    ):
        docker_prefix = docker_prefix or self._resolve_docker_prefix()
        search_name = "liferay-search-global"
        start_time = time.time()
        while time.time() - start_time < timeout:
            res = self.manager.run_command(
                [
                    *docker_prefix,
                    "exec",
                    search_name,
                    "curl",
                    "-s",
                    # LDM-#2119: the same wrong pattern `_delete_project_indices`
                    # carried. Liferay's indices are `ldm-<name>-*`, so
                    # `<container_name>-*` matched nothing and this loop could
                    # only ever time out into "Search restore timed out".
                    f"localhost:9200/{search_index_pattern(container_name)}/_recovery",
                ],
                check=False,
            )
            if res and self._recovery_finished(res):
                return True
            time.sleep(5)
        return False

    @staticmethod
    def _recovery_finished(res):
        """True when every shard `_recovery` lists has reached DONE (LDM-#2689).

        This used to accept any response holding one `"stage":"DONE"` and no
        `"stage":"INDEX"`. Recovery passes through INIT, INDEX, VERIFY_INDEX,
        TRANSLOG and FINALIZE before DONE, so shards in any stage but INDEX
        passed the check, and the dead-index probe below then caught them
        before they had started. The reported runs named 9, 5 and 13 indices,
        a different set each time, and one run was clean.
        """
        try:
            recovery = json.loads(res)
        except (TypeError, ValueError):
            # Not JSON (an error page, or a test double): the old reading.
            return '"stage":"DONE"' in res and '"stage":"INDEX"' not in res
        if not isinstance(recovery, dict):
            return False
        stages = [
            shard.get("stage")
            for index in recovery.values()
            if isinstance(index, dict)
            for shard in index.get("shards", [])
            if isinstance(shard, dict)
        ]
        return bool(stages) and all(stage == "DONE" for stage in stages)

    def _indices_that_cannot_search(self, container_name, docker_prefix):
        """Restored indices that are STARTED but answer every search with 503.

        LDM-#2316. Twice on 2026-11-02 a restored company index came back with
        a shard Elasticsearch listed as STARTED while every `_count`, search and
        `_delete_by_query` answered 503 (`AlreadyClosedException: this
        ReferenceManager is closed`). `_recovery` reports DONE for such a shard,
        so the wait above declared success, and Liferay's reindex -- which opens
        each indexer with a delete-by-query -- then wrote nothing.

        `_count` is the cheapest request that needs a working searcher. Only an
        actual non-200 answer counts: a probe that could not run at all says
        nothing about the index, and reporting it dead would send the user to
        restart shared search for no reason.
        """
        # LDM-#2689: one answer is not enough. A shard that has not started yet
        # also answers 503, so a single probe reported healthy indices as dead,
        # a different set on each run. Ask again for up to about 30 seconds and
        # report only the indices that never answer. The #2316 dead shard
        # answers 503 indefinitely, so it is still reported.
        candidates = self._project_index_names(container_name, docker_prefix)
        for attempt in range(_DEAD_INDEX_ATTEMPTS):
            candidates = [
                name
                for name in candidates
                if self._count_status(name, docker_prefix) not in ("", "200")
            ]
            if not candidates:
                break
            if attempt < _DEAD_INDEX_ATTEMPTS - 1:
                time.sleep(_DEAD_INDEX_RETRY_SECONDS)
        return candidates

    def _count_status(self, name, docker_prefix):
        """The HTTP status of `<name>/_count`, or "" when the probe could not run."""
        code = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                "liferay-search-global",
                "curl",
                "-s",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                f"localhost:9200/{name}/_count",
            ],
            check=False,
        )
        return str(code or "").strip()

    def _project_index_names(self, container_name, docker_prefix=None):
        """The concrete indices this project owns on the shared search node.

        LDM-#2119. Resolved by name, deliberately, because a wildcard cannot be
        deleted: LDM runs `elasticsearch:8.x`, which defaults
        `action.destructive_requires_name` to true and answers a wildcard
        DELETE with 400. Nothing in `handlers/infra.py` sets that to false.

        The pattern comes from `search_index_prefix`, which is the single
        source for what LDM writes into `indexNamePrefix` (`composer.py`) and
        what the snapshot and restore calls in this module already match on.
        `_delete_project_indices` used to build its own -- `<container_name>-*`
        -- with no `ldm-` prefix and no lowercasing, so it named indices that
        do not exist. Both faults were independently sufficient to make the
        delete a no-op, which is why it had never removed an index on either
        branch.

        LDM-#2313: the pattern is now `search_index_pattern`, which excludes
        every registered project whose prefix extends this one. `ldm-a-*`
        alone matched `ldm-a-b-*` too, so this deleted another project's
        indices.
        """
        docker_prefix = docker_prefix or self._resolve_docker_prefix()
        pattern = search_index_pattern(container_name)
        res = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                "liferay-search-global",
                "curl",
                "-s",
                f"localhost:9200/_cat/indices/{pattern}?h=index",
            ],
            check=False,
        )
        if not res:
            return []

        names = []
        for line in str(res).splitlines():
            name = line.strip()
            # `_cat` answers an unmatched pattern with a JSON error document on
            # some versions and an empty body on others. An index name contains
            # neither whitespace nor a brace, so this rejects the error shape
            # without having to parse it.
            if not name or " " in name or name.startswith(("{", "[")):
                continue
            names.append(name)
        return names

    def _delete_project_indices(self, container_name, docker_prefix=None):
        """Removes this project's search indices. Returns what it removed.

        LDM-#2119. Previously issued a wildcard DELETE with `check=False`, so
        Elasticsearch's 400 was discarded and the caller could not tell a
        successful purge from a rejected one. A restore then proceeded onto
        indices that were still there.
        """
        docker_prefix = docker_prefix or self._resolve_docker_prefix()
        names = self._project_index_names(container_name, docker_prefix)
        if not names:
            return []

        res = self.manager.run_command(
            [
                *docker_prefix,
                "exec",
                "liferay-search-global",
                "curl",
                "-s",
                "-X",
                "DELETE",
                f"localhost:9200/{','.join(names)}",
            ],
            check=False,
        )
        if not self._snapshot_accepted(res):
            UI.warning(
                f"Could not clear {len(names)} search index(es) for "
                f"{container_name}; they are still on the shared search node. "
                f"Response: {res}"
            )
            return []

        UI.detail(f"  - Cleared {len(names)} stale search index(es).")
        return names
