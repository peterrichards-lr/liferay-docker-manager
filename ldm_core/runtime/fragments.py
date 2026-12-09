import base64
import json
import os
import platform
import ssl
import string
import time
import urllib.error
import urllib.request

from ldm_core.handlers.base import BaseHandler
from ldm_core.handlers.composer import resolve_access_url
from ldm_core.ui import UI
from ldm_core.utils import read_meta


class FragmentsService(BaseHandler):
    """Fragments service for runtime operations."""

    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager

    def _resolve_fragment_patch_timeout(self, timeout, root_path):
        """Resolves the effective per-loop OSGi/Site-Initializer-readiness
        poll budget (LDM-#1020): explicit `timeout` arg (from
        --fragment-patch-timeout) > LDM_FRAGMENT_PATCH_TIMEOUT env var >
        900 on an auto-detected macOS external drive > 300 default.

        This method's own polling runs *after* the caller's `ldm wait
        --timeout` deadline has already been satisfied (readiness.py's
        cmd_wait/_wait_for_ready call this with no reference to their own
        overall timeout) -- so this budget is fully additive on top of that,
        not shared with or capped by it.

        The external-drive auto-bump mirrors the detection in
        ldm_core/pipelines/run.py that auto-enables --internal-state -- same
        condition, same rationale: bind-mounts against macOS external drives
        are measurably slower, and this is exactly the retry loop a slow
        redeploy on one can exhaust (see
        peterrichards-lr/liferay-ai-commerce-accelerator#445). It only ever
        adjusts the *default*; an explicit override above always wins.
        """
        if timeout is None:
            try:
                timeout = int(os.getenv("LDM_FRAGMENT_PATCH_TIMEOUT", "0")) or None
            except ValueError:
                UI.warning("Malformed LDM_FRAGMENT_PATCH_TIMEOUT; ignoring.")
                timeout = None
        if timeout is None:
            timeout = 300
            try:
                if (
                    platform.system().lower() == "darwin"
                    and len(root_path.parts) >= 2
                    and root_path.parts[1] == "Volumes"
                ):
                    timeout = 900
                    UI.detail(
                        "External volume detected -- extending OSGi-readiness poll "
                        f"budget to {timeout}s (override with "
                        "--fragment-patch-timeout or LDM_FRAGMENT_PATCH_TIMEOUT)."
                    )
            except Exception:
                pass
        return timeout

    def _published_host_port(self, docker_prefix, container, container_port):
        """The host port ``container_port`` is published on, or None. LDM-#2583.

        ``docker port`` prints one line per address, e.g.
        ``127.0.0.1:3008`` (and ``[::1]:3008``); the port is the same on each.
        """
        import re

        try:
            out = self.manager.run_command(
                [*docker_prefix, "port", container, str(container_port)],
                check=False,
                capture_output=True,
            )
        except Exception:
            return None
        if not isinstance(out, str):
            return None
        for line in out.splitlines():
            match = re.search(r":(\d+)\s*$", line.strip())
            if match:
                return match.group(1)
        return None

    def _patch_fragment_overrides(  # noqa: C901, PLR0912, PLR0915
        self, project_meta, paths, timeout=None
    ):
        """Execute headless API requests to dynamically patch fragment configurations."""
        meta_file = paths["root"] / "meta"
        if meta_file.exists():
            disk_meta = read_meta(meta_file)
            project_meta = {**disk_meta, **(project_meta or {})}

        timeout = self._resolve_fragment_patch_timeout(timeout, paths["root"])
        # LDM-#1728: `timeout` is a budget in SECONDS, and until this was
        # added nothing measured seconds. It was converted straight into a
        # retry count, with the sleep *inside* the loop next to the HTTP
        # calls, so the real cost was `retries x (request latency + 5s)` --
        # unbounded, and worst exactly when the API is slow, which is the
        # situation the budget exists to bound. Both loops below also took the
        # full count each, doubling it again.
        #
        # Observed before the fix: `ldm run` still polling after 27 minutes
        # against a nominal 900s budget, with Liferay healthy throughout.
        #
        # The deadline is shared by both loops and is the real ceiling;
        # `max_retries` stays only as a secondary cap so a pathologically fast
        # failure cannot spin.
        max_retries = max(1, timeout // 5)
        deadline = time.monotonic() + timeout
        last_progress = time.monotonic()

        def budget_spent(waiting_for: str) -> bool:
            """True once the shared budget is gone; reports progress meanwhile.

            The progress line is `UI.info`, not `UI.detail`: detail is gated
            behind INFO_MODE/VERBOSE, so on a default run the old per-attempt
            messages printed nothing at all. A silent multi-minute poll is
            indistinguishable from a hang -- diagnosing LDM-#1728 needed a
            stack sample to tell them apart.
            """
            nonlocal last_progress
            now = time.monotonic()
            if now >= deadline:
                UI.warning(
                    f"Gave up waiting for {waiting_for} after {timeout}s "
                    "(--fragment-patch-timeout / LDM_FRAGMENT_PATCH_TIMEOUT)."
                )
                return True
            if now - last_progress >= 60:
                last_progress = now
                UI.info(
                    f"Still waiting for {waiting_for} -- "
                    f"{int(deadline - now)}s of budget remaining."
                )
            return False

        overrides_file = paths["root"] / "configs" / "fragment-overrides.json"
        if not overrides_file.exists():
            overrides_file = paths["root"] / ".ldm" / "fragment-overrides.json"

        if not overrides_file.exists():
            return

        tag_str = (
            project_meta.get("tag")
            or project_meta.get("version")
            or project_meta.get("liferay_version")
            or project_meta.get("last_run_liferay_version")
            or ""
        )
        dxp_version = self.manager.parse_version(tag_str)
        if dxp_version < (2025, 1, 0):
            UI.warning(
                "fragment-overrides.json found, but DXP version is < 2025.Q1. Headless Page API not supported. Skipping patches."
            )
            return

        try:
            with open(overrides_file) as f:
                overrides = json.load(f)
        except Exception as e:
            UI.warning(f"Failed to read fragment-overrides.json: {e}")
            return

        if not overrides:
            return

        # --- Schema validation ---
        validation_errors = self._validate_fragment_overrides(overrides, overrides_file)
        if validation_errors:
            for err in validation_errors:
                UI.warning(err)
            if self.manager.non_interactive:
                on_failure = getattr(self.manager.args, "on_validation_failure", "die")
                if on_failure == "ignore":
                    UI.warning(
                        "fragment-overrides.json validation failed — continuing "
                        "(--on-validation-failure=ignore)."
                    )
                else:
                    UI.die(
                        "fragment-overrides.json validation failed. Use "
                        "--on-validation-failure=ignore to override.",
                        exit_code=1,
                    )
            elif not UI.confirm(
                "fragment-overrides.json has validation errors. Continue anyway?",
                "N",
            ):
                return

        UI.detail("Executing dynamic Headless API fragment configuration patches...")

        # Determine exposed port and API client
        container_name = project_meta.get("liferay_container_name") or project_meta.get(
            "container_name"
        )

        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        admin_email = self.manager.config.get_global_config().get(
            "admin_email", "test@liferay.com"
        )
        admin_pass = self.manager.config.get_global_config().get(
            "admin_password", "test"
        )

        lfr_port = "8080"
        try:
            inspect_output = self.manager.run_command(
                [*docker_prefix, "port", container_name, "8080"],
                check=False,
                capture_output=True,
            )
            if inspect_output and ":" in inspect_output:
                lfr_port = inspect_output.split(":")[-1].strip()
        except Exception as e:
            UI.debug(
                f"Could not inspect mapped port for container '{container_name}': {e}. "
                "Defaulting to port 8080 — OAuth redirects may be incorrect."
            )

        # 1. Build expansion dictionary
        expansion_env = os.environ.copy()
        host_name = project_meta.get("host_name", "localhost")
        # `pipelines/run.py` persists `ssl` as `str(_is_ssl_active(...)).lower()`,
        # so this reads back the same decision `ldm info` and the readiness
        # banner make -- it is the resolved value, not a raw user preference.
        is_ssl = str(project_meta.get("ssl", "False")).lower() == "true"
        share_enabled = (
            str(project_meta.get("share", "false")).lower() == "true"
            or str(project_meta.get("expose", "false")).lower() == "true"
            or getattr(self.manager.args, "share", False)
        )

        if share_enabled and self.manager.defaults:
            tunnel_subdomain = self.manager.defaults.get("lfr_tunnel_subdomain")
            if tunnel_subdomain:
                host_name = f"{tunnel_subdomain}.lfr.cloud"
                is_ssl = True

        expansion_env["LDM_HOST_NAME"] = host_name
        expansion_env["LDM_PROJECT_ID"] = project_meta.get(
            "project_name", paths["root"].name
        )
        expansion_env["LDM_SSL_ENABLED"] = "true" if is_ssl else "false"
        expansion_env["LDM_HTTP_SCHEME"] = "https" if is_ssl else "http"
        if host_name != "localhost":
            if share_enabled:
                ext_base_url = (
                    f"https://{host_name}" if is_ssl else f"http://{host_name}"
                )
            else:
                # LDM-#1568: this used to build the base URL purely from the
                # global proxy's ports, and get_proxy_ports() answered with a
                # hardcoded 80/443 when there was no proxy to inspect. A
                # non-SSL project has no proxy and no Traefik router, so the
                # Headless call went to http://host:80 where nothing listened;
                # it failed, and the client-extension/fragment setup it drives
                # was skipped with only a warning. The base URL now comes from
                # the same resolver the readiness banner and `ldm info` use, so
                # what we dial is what the user is told to open.
                proxy_ports = None
                try:
                    proxy_ports = self.manager.infra.get_proxy_ports()
                except Exception:
                    pass
                ext_base_url = resolve_access_url(
                    host_name,
                    project_meta,
                    is_ssl,
                    proxy_ports=proxy_ports,
                )
        else:
            ext_base_url = f"http://localhost:{lfr_port}"

        expansion_env["LDM_BASE_URL"] = ext_base_url

        project_name = project_meta.get("project_name", paths["root"].name)
        svc_prefix = f"http://{project_name}-"

        # Extract Docker environment variables (which contain LIFERAY_ROUTES_*)
        if container_name:
            try:
                inspect_output = self.manager.run_command(
                    [
                        *docker_prefix,
                        "inspect",
                        "-f",
                        "{{range .Config.Env}}{{println .}}{{end}}",
                        container_name,
                    ],
                    check=False,
                    capture_output=True,
                )
                if inspect_output:
                    for line in inspect_output.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            if k.startswith(
                                "LIFERAY_ROUTES_CLIENT_EXTENSION_"
                            ) and v.startswith(svc_prefix):
                                ext_id_and_port = v[len(svc_prefix) :]
                                parts = ext_id_and_port.split(":")
                                ext_id = parts[0]
                                ext_port = parts[1] if len(parts) > 1 else "8080"

                                # Add absolute direct Traefik URL for explicit bypass overrides
                                ext_k = k.replace(
                                    "LIFERAY_ROUTES_CLIENT_EXTENSION_",
                                    "LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_",
                                )
                                if host_name != "localhost":
                                    scheme = "https" if is_ssl else "http"
                                    expansion_env[ext_k] = (
                                        f"{scheme}://{ext_id}.{host_name}"
                                    )
                                else:
                                    # LDM-#2583: the PUBLISHED port. The
                                    # route carries the container port, which
                                    # equals the host port only for the first
                                    # project; a second one is remapped
                                    # (LDM-#1987) and pointed at the first
                                    # project's service.
                                    host_port = (
                                        self._published_host_port(
                                            docker_prefix,
                                            f"{project_name}-{ext_id}",
                                            ext_port,
                                        )
                                        or ext_port
                                    )
                                    expansion_env[ext_k] = (
                                        f"http://localhost:{host_port}"
                                    )
                                # LDM-#2585: also under the extension's folder
                                # name. The id is the LCP id, which routinely
                                # drops the hyphens (`ecopulsemicroservice`),
                                # while an override author writes the folder
                                # name (`ECOPULSE_MICROSERVICE`).
                                for alias in self._folder_name_aliases(paths, ext_id):
                                    alias_k = (
                                        "LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_" + alias
                                    )
                                    expansion_env.setdefault(
                                        alias_k, expansion_env[ext_k]
                                    )

                            expansion_env[k] = v
            except Exception as e:
                UI.warning(
                    f"Client extension environment variable expansion failed: {e}\n"
                    "Routes and OAuth URLs for client extensions may not resolve correctly."
                )

        overrides = self._expand_vars(overrides, expansion_env)
        overrides = self._drop_unresolved(overrides)

        auth_string = f"{admin_email}:{admin_pass}"
        auth_b64 = base64.b64encode(auth_string.encode("utf-8")).decode("utf-8")
        headers = {
            "Authorization": f"Basic {auth_b64}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        # 3. Fetch Sites and Patch (with retry to wait for OSGi JAX-RS and Site
        # Initializer). max_retries was already resolved above from timeout.
        patched_count = 0
        all_discovered_keys: set = set()
        debug_page_tree: list = []

        connection_successful = False
        specs_supported = not hasattr(urllib.request.urlopen, "call_args_list") or bool(
            project_meta.get("force_specs", False)
        )
        patched_via_specs = False
        already_in_place = False
        # LDM-#2497: a refused PUT is warned about once per element path, not
        # once per retry -- on 2026.q4.0 the route does not exist, and the
        # retry loop printed the same two 404s 82 times.
        self._refusal_warned: set[tuple[str, str]] = set()
        specs_refused = False

        # Resolve target site scopes from project_meta or ZIP manifests
        target_site_scopes: set[str] = set()
        meta_targets = project_meta.get("target_sites") or project_meta.get(
            "site_initializers"
        )
        if isinstance(meta_targets, list):
            target_site_scopes.update(str(t) for t in meta_targets)
        elif isinstance(meta_targets, str) and meta_targets:
            target_site_scopes.add(meta_targets)

        deploy_dir = paths.get("deploy")
        if (
            not target_site_scopes
            and deploy_dir
            and hasattr(deploy_dir, "exists")
            and deploy_dir.exists()
        ):
            import zipfile

            for zip_path in deploy_dir.glob("*.zip"):
                try:
                    with zipfile.ZipFile(zip_path) as z:
                        if "client-extension.yaml" in z.namelist():
                            import yaml

                            manifest = yaml.safe_load(z.read("client-extension.yaml"))
                            if isinstance(manifest, dict):
                                for v in manifest.values():
                                    if isinstance(v, dict):
                                        sk = v.get("siteKey") or v.get(
                                            "siteInitializerKey"
                                        )
                                        if sk:
                                            target_site_scopes.add(str(sk))
                except Exception as e:
                    UI.debug(
                        f"Failed to extract or parse client-extension.yaml from {zip_path.name}: {e}"
                    )

        # 1. Try specifications-based updates first
        openapi_answered = False
        for attempt in range(max_retries):
            if not specs_supported:
                break
            if budget_spent("page specifications"):
                break
            # LDM-#2605: polling `/sites` before headless-admin-site had
            # registered its resources logged a WebApplicationExceptionMapper
            # ERROR per poll, and the `headless-delivery/v1.0/sites` fallback
            # 404s on every line, so it never detected anything either. The
            # app's own OpenAPI document was the next probe, and on a RESTART
            # it 404s too while the app registers (it was only ever measured
            # on first boots). `/o/api` lists what is registered and can be
            # polled without an ERROR, so the probe asks it -- see
            # `_page_specifications_supported`.
            if not openapi_answered:
                support = self._page_specifications_supported(ext_base_url, headers)
                if support is False:
                    UI.detail(
                        "Page specifications API is not supported on this instance. Falling back to legacy patcher."
                    )
                    specs_supported = False
                    break
                if support is None:
                    UI.detail(
                        f"Waiting for Headless API to become ready (attempt {attempt + 1}/{max_retries})..."
                    )
                    time.sleep(5)
                    continue
                openapi_answered = True
            sites_data = self._api_request(
                "GET", "/o/headless-admin-site/v1.0/sites", ext_base_url, headers
            )
            if not sites_data or "items" not in sites_data:
                UI.detail(
                    f"Waiting for Headless API to become ready (attempt {attempt + 1}/{max_retries})..."
                )
                time.sleep(5)
                continue

            connection_successful = True
            self._spec_puts_sent = 0
            self._spec_puts_refused = 0
            self._spec_writes = 0
            for site in sites_data["items"]:
                site_erc = site.get("externalReferenceCode")
                site_key = site.get("key")
                if not site_erc or site_erc == "L_GLOBAL":
                    continue
                if (
                    target_site_scopes
                    and site_erc not in target_site_scopes
                    and site_key not in target_site_scopes
                ):
                    continue

                pages_data = self._api_request(
                    "GET",
                    f"/o/headless-admin-site/v1.0/sites/{site_erc}/site-pages",
                    ext_base_url,
                    headers,
                )
                if not pages_data or "items" not in pages_data:
                    continue

                for page in pages_data["items"]:
                    page_erc = page.get("externalReferenceCode")
                    page_name = page.get("name")
                    if not page_erc:
                        continue

                    specs_data = self._api_request(
                        "GET",
                        f"/o/headless-admin-site/v1.0/sites/{site_erc}/site-pages/{page_erc}/page-specifications",
                        ext_base_url,
                        headers,
                    )
                    if not specs_data or "items" not in specs_data:
                        continue

                    # LDM-#2427: only the published spec reaches the live
                    # page, and `.../publish` is a stub on every line
                    # (custom-osgi-modules#57), so a draft can never be
                    # promoted through Headless. The published spec is
                    # therefore patched first, and decides success.
                    #
                    # LDM-#2592: the draft is then patched too, but only on a
                    # page whose published spec took the override. Left alone,
                    # it kept the fragment's default (pre.11: plid 27 held
                    # `http://localhost:3001`, another project's service), and
                    # publishing it from the page editor brought that back.
                    specs = sorted(
                        (
                            s
                            for s in specs_data["items"]
                            if s.get("externalReferenceCode")
                        ),
                        key=lambda s: s["externalReferenceCode"].endswith("-draft"),
                    )
                    page_patched = 0
                    for spec in specs:
                        spec_erc = spec["externalReferenceCode"]
                        is_draft = spec_erc.endswith("-draft")
                        if is_draft and not page_patched:
                            continue
                        # A draft write must not count towards success, nor
                        # towards LDM-#2497's "was every write refused?".
                        tally = (
                            getattr(self, "_spec_puts_sent", 0),
                            getattr(self, "_spec_puts_refused", 0),
                        )

                        for experience in spec.get("pageExperiences", []):
                            experience_erc = experience.get("externalReferenceCode")
                            if not experience_erc:
                                continue

                            elements = experience.get("pageElements", [])
                            count = self._process_elements(
                                elements,
                                spec_erc,
                                experience_erc,
                                page_name,
                                site_erc,
                                overrides,
                                ext_base_url,
                                headers,
                                all_discovered_keys,
                                page_erc,
                            )
                            if not is_draft:
                                page_patched += count

                        if is_draft:
                            self._spec_puts_sent, self._spec_puts_refused = tally
                    patched_count += page_patched

            if patched_count > 0:
                patched_via_specs = True
                if not self._spec_writes:
                    # LDM-#2606: every override was already in place; nothing
                    # was written, so there is nothing to restart for.
                    # LDM-#2645: the summary below says so; "Successfully
                    # applied" read as though LDM had patched them again.
                    already_in_place = True
                    break
                # LDM-#2427: the PUT writes the database, but on q1 LTS and
                # q3.0 the rendered page kept the old value until a restart
                # (measured, custom-osgi-modules#57). Unmeasured on Q4.0, so
                # say it everywhere rather than guess.
                project_id = project_meta.get("project_name") or project_meta.get(
                    "container_name"
                )
                UI.warning(
                    "Fragment configuration was updated through the Headless API, "
                    "but Liferay may keep serving the old value until it restarts. "
                    "If a page still shows it, restart the project: "
                    f"ldm restart {project_id or '<project>'}"
                )
                break

            # LDM-#2497: matching elements were found, so the site initializer
            # has run; if Liferay then refused every write with a 4xx, asking
            # again in five seconds gets the same answer. On 2026.q4.0 the
            # route is absent (404) and this loop used to spend its whole
            # budget proving it. A refusal is definitive -- stop here.
            if self._spec_puts_sent and (
                self._spec_puts_refused == self._spec_puts_sent
            ):
                specs_refused = True
                UI.info(
                    "Liferay refused every page-element update through the "
                    "Headless API; not retrying. Trying the legacy patcher "
                    "once, then the database."
                )
                break

            UI.detail(
                f"Waiting for Site Initializer to populate page specifications (attempt {attempt + 1}/{max_retries})..."
            )
            time.sleep(5)

        # 2. Fall back to legacy flow if specs-based traversal failed or is not supported
        if specs_supported and not patched_via_specs and connection_successful:
            UI.detail(
                "Page specifications updates failed or returned no matching fragments. Falling back to legacy patcher & database engine..."
            )
            specs_supported = False

        if not specs_supported:
            # LDM-#2497: after a definitive refusal the pages are known to be
            # populated, so one legacy pass answers the question; waiting for
            # the site initializer again would spend the rest of the budget.
            legacy_attempts = 1 if specs_refused else max_retries
            for attempt in range(legacy_attempts):
                if budget_spent("legacy page elements"):
                    break
                sites_data = (
                    self._api_request(
                        "GET",
                        "/o/headless-admin-site/v1.0/sites",
                        ext_base_url,
                        headers,
                    )
                    or self._api_request(
                        "GET", "/o/headless-delivery/v1.0/sites", ext_base_url, headers
                    )
                    or self._api_request(
                        "GET",
                        "/o/headless-admin-user/v1.0/sites",
                        ext_base_url,
                        headers,
                    )
                )
                if not sites_data or "items" not in sites_data:
                    if specs_refused:
                        break
                    time.sleep(5)
                    continue

                connection_successful = True
                for site in sites_data["items"]:
                    site_id = site["id"]

                    pages_data = self._api_request(
                        "GET",
                        f"/o/headless-delivery/v1.0/sites/{site_id}/site-pages",
                        ext_base_url,
                        headers,
                    )
                    if not pages_data or "items" not in pages_data:
                        continue

                    for page in pages_data["items"]:
                        page_def = page.get("pageDefinition")
                        if not page_def:
                            friendly_path = str(page.get("friendlyUrlPath", "")).lstrip(
                                "/"
                            )
                            if friendly_path:
                                page_details = self._api_request(
                                    "GET",
                                    f"/o/headless-delivery/v1.0/sites/{site_id}/site-pages/{friendly_path}",
                                    ext_base_url,
                                    headers,
                                )
                            elif page.get("id"):
                                page_details = self._api_request(
                                    "GET",
                                    f"/o/headless-delivery/v1.0/site-pages/{page.get('id')}",
                                    ext_base_url,
                                    headers,
                                )
                            else:
                                page_details = None

                            if page_details:
                                page_def = (
                                    page_details.get("pageDefinition") or page_details
                                )
                        if not page_def:
                            continue

                        debug_page_tree.append(page_def)
                        patched_count += self._patch_legacy_elements(
                            page_def,
                            page.get("name"),
                            overrides,
                            ext_base_url,
                            headers,
                            all_discovered_keys,
                        )

                if patched_count > 0 or specs_refused:
                    break

                UI.detail(
                    f"Waiting for Site Initializer to populate legacy pages (attempt {attempt + 1}/{max_retries})..."
                )
                time.sleep(5)

        if not connection_successful:
            UI.warning(
                f"Could not connect to Liferay Headless API at {ext_base_url} to apply fragment overrides."
            )
            if self.manager.non_interactive:
                UI.warning(
                    "Continuing start sequence without applying fragment overrides."
                )
            elif not UI.confirm(
                "Continue starting without applying fragment overrides?", "Y"
            ):
                UI.die("Aborted by user.", exit_code=1)
            return

        if patched_count == 0:
            db_patched = self._patch_database_fragmententrylink(project_meta, overrides)
            if db_patched > 0:
                patched_count = db_patched

        if patched_count > 0 and already_in_place:
            UI.success(
                f"{patched_count} fragment configuration "
                f"override{'' if patched_count == 1 else 's'} already in place; "
                "nothing to update."
            )
        elif patched_count > 0:
            UI.success(
                f"Successfully applied {patched_count} fragment configuration overrides."
            )
        else:
            configured_keys = sorted(overrides.keys())
            discovered_keys = sorted(all_discovered_keys)
            unmatched = sorted(set(configured_keys) - set(discovered_keys))
            UI.warning("No matching fragments found on any site pages after waiting.")
            UI.detail(
                f"  Keys configured in fragment-overrides.json : {configured_keys}"
            )
            UI.detail(
                f"  Keys discovered across all page elements   : "
                f"{discovered_keys if discovered_keys else '(none)'}"
            )
            if unmatched:
                UI.detail(f"  Unmatched keys (in config but not found)   : {unmatched}")
            elif not discovered_keys:
                UI.detail(
                    "  No fragment elements found at all — Site Initializer may not have "
                    "run yet, or the API page element structure is unexpected."
                )
            debug_path = paths["root"] / ".ldm" / "fragment-override-debug.json"
            debug_path.parent.mkdir(parents=True, exist_ok=True)
            debug_path.write_text(json.dumps(debug_page_tree, indent=2))
            UI.detail(f"  Raw page tree written to: {debug_path}")

    #: LDM-#2605: the OpenAPI document of headless-admin-site, and the route
    #: the override writes through (verbatim from 2026.q1.14-lts).
    OPENAPI_PATH = "/o/headless-admin-site/v1.0/openapi.json"
    PAGE_SPECIFICATIONS_ROUTE = (
        "/v1.0/sites/{siteExternalReferenceCode}/site-pages/"
        "{sitePageExternalReferenceCode}/page-specifications"
    )
    OPENAPI_TIMEOUT = 120
    #: LDM-#2605 (restart): Liferay's JSON home document. It lists every REST
    #: resource registered so far, keyed by URL. On a restart Tomcat is up in
    #: seconds, and headless-admin-site's own openapi.json answered 404 -- from
    #: JAXRSUtils.findTargetMethod, logged by Liferay as a
    #: WebApplicationExceptionMapper ERROR -- while the app was still
    #: registering; the probe read that 404 as "this DXP has no such app" and
    #: fell back to the legacy patcher, 30 ERRORs and 5 minutes later. Measured
    #: on 2026-12-07 (2026.q1.14-lts, the samples project): `/o/api` can 404
    #: too while the portal starts, but Liferay logs NO error for it -- a
    #: restart whose first `/o/api` request 404ed left zero ERROR lines -- so
    #: it is safe to poll, and a 404 from it only ever means "not yet".
    API_HOME_PATH = "/o/api"
    APP_PATH = "/o/headless-admin-site"
    APP_OPENAPI_RESOURCE = "/o/headless-admin-site/v1.0/openapi.{type:json|yaml}"
    #: How long after `/o/api` first answers an app that is still not listed
    #: is taken to be absent from this DXP line, rather than still registering.
    APP_REGISTRATION_GRACE = 60

    def _page_specifications_supported(self, base_url, headers):
        """True/False once it can be decided; None while it cannot.

        Asks `/o/api` which resources are registered, rather than requesting
        the app's own document and treating a 404 as an answer:

        - the page-specifications route listed: supported;
        - the app's OpenAPI resource listed but not the route: the app is up
          without it -- fetch its document (it cannot 404 now) and decide;
        - neither: not yet, until APP_REGISTRATION_GRACE seconds after `/o/api`
          first answered, then unsupported (the app is not on this DXP line).
        """
        home = self._api_request(
            "GET",
            self.API_HOME_PATH,
            base_url,
            {**headers, "Accept": "application/json"},
            timeout=self.OPENAPI_TIMEOUT,
        )
        resources = home.get("resources") if isinstance(home, dict) else None
        if not isinstance(resources, dict):
            return None
        if any(
            str(key).endswith(self.APP_PATH + self.PAGE_SPECIFICATIONS_ROUTE)
            for key in resources
        ):
            return True
        if any(str(key).endswith(self.APP_OPENAPI_RESOURCE) for key in resources):
            doc = self._api_request(
                "GET",
                self.OPENAPI_PATH,
                base_url,
                headers,
                timeout=self.OPENAPI_TIMEOUT,
            )
            if isinstance(doc, dict) and isinstance(doc.get("paths"), dict):
                return self.PAGE_SPECIFICATIONS_ROUTE in doc["paths"]
            return None
        return self._unlisted_app_verdict()

    def _unlisted_app_verdict(self):
        """None while headless-admin-site may still be registering; False once
        it is still unlisted APP_REGISTRATION_GRACE seconds after `/o/api`
        first answered -- the app is not on this DXP line."""
        now = time.monotonic()
        first = getattr(self, "_api_home_first_answer", None)
        if first is None:
            self._api_home_first_answer = now
            return None
        return False if now - first >= self.APP_REGISTRATION_GRACE else None

    def _api_request(
        self,
        method,
        path,
        base_url,
        headers,
        payload=None,
        warn_on_refusal=False,
        timeout=None,
    ):
        url = f"{base_url}{path}"
        req = urllib.request.Request(url, headers=headers, method=method)
        if payload:
            req.data = json.dumps(payload).encode("utf-8")

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        self._last_http_status = None
        try:
            with urllib.request.urlopen(  # nosec B310
                req, context=ctx, timeout=timeout
            ) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as e:
            self._last_http_status = e.code
            if warn_on_refusal and e.code in (400, 404):
                # LDM-#2497: once per path per run. The first warning carries
                # Liferay's reason; repeating it on every retry only buried it.
                warned = getattr(self, "_refusal_warned", None)
                if warned is not None:
                    if (method, path) in warned:
                        UI.debug(
                            f"Headless API {method} {path} was refused again: "
                            f"{e.code} {e.reason}"
                        )
                        return None
                    warned.add((method, path))
                # LDM-#2427: a refused write is not an expected status. The
                # 400 from a disabled feature flag was logged at debug level,
                # so the Headless route failed silently for every project and
                # nobody could see why it fell through to SQL.
                detail = ""
                try:
                    body = json.loads(e.read().decode() or "{}")
                    detail = body.get("title") or body.get("type") or ""
                except Exception:
                    pass
                UI.warning(
                    f"Headless API {method} {path} was refused: {e.code} {e.reason}"
                    + (f" ({detail})" if detail else "")
                )
                return None
            if e.code in (400, 404):
                UI.debug(
                    f"Headless API {method} {path} returned expected status: {e.code} {e.reason}"
                )
                return None
            UI.warning(f"Headless API {method} {path} failed: {e.code} {e.reason}")
            return None
        except Exception as e:
            UI.debug(f"Headless API connection to {base_url} failed: {e}")
            return None

    def _patch_via_override_module(self, element_id, config, base_url, headers):
        """Second rung of the fragment-override chain (LDM-#1602).

        The Headless API refuses specification updates on published site
        initializer pages (LDM-#883, upstream LPD-47524), so the rung above
        this one fails on exactly the packages that need it most. The
        `fragment-override` OSGi module answers the same need from inside the
        portal, where `FragmentEntryLinkLocalService` handles cache
        invalidation, model listeners and indexing -- none of which the SQL
        fallback below can do.

        Deliberately not the first rung: this needs a bundle deployed and
        `feature.flag.LPD-99955=true` set, so most projects will not have it.
        Trying the supported API first means nothing changes for them.

        VERIFIED, and the answer was no (LDM-#1618). `element_id` comes from
        the Headless page-element representation, and that id is a **UUID**,
        never a `fragmentEntryLinkId`. Measured on DXP 2026.q1.7-lts against
        real fragments on a real page:

            type='Fragment' id='6f4d9b77-4a14-a5dc-74b8-e0ef4dcee23c'
            type='Fragment' id='09949d2a-917e-6ecb-1dfb-dc5fe417d1f2'

        while the `fragmententrylink` rows backing that same page are numeric
        (`33693`, `33694`, ...). The OpenAPI schema agrees -- `PageElement.id`
        is declared `string`. And the module's own signature is unambiguous:

            @PathParam("fragmentEntryLinkId") long fragmentEntryLinkId

        A UUID cannot be coerced to `long`, so JAX-RS answers 404 before the
        method body runs. This rung has therefore never fired once, on any
        project, since it shipped in LDM-#1602 -- which means LDM has always
        fallen through to the SQL fallback, doing precisely the thing this
        module was introduced to avoid.

        The guard below stops issuing a request that provably cannot succeed.
        The rung is kept rather than deleted because it remains the better
        mechanism whenever a real `fragmentEntryLinkId` is available: making
        it usable needs either the module to accept a page-element UUID and
        resolve it server-side, or LDM to look the numeric id up first.
        Neither belongs in this change, and neither can be verified without a
        deployed module.

        The module merges server-side (its issue #9), so sending LDM's partial
        overrides preserves every editable value it does not mention. Sending
        the same payload to a replacing endpoint would destroy the rest of the
        document, which is what the module's v1.0.0 did and v2.0.0 fixed --
        require v2.0.0 or later.
        """
        # LDM-#1618: a non-numeric id is a guaranteed 404, so do not spend a
        # request on it. This is not a defensive check for an unlikely case --
        # it is the case, for every element the Headless traversal yields.
        if not str(element_id).lstrip("-").isdigit():
            UI.debug(
                f"Skipping the fragment-override module for element "
                f"'{element_id}': the endpoint takes a numeric "
                f"fragmentEntryLinkId and this is a page-element UUID "
                f"(LDM-#1618)."
            )
            return False

        res = self._api_request(
            "PUT",
            f"/o/fragment-override/fragment-entry-links/{element_id}",
            base_url,
            headers,
            payload=config,
        )

        # A 403 (flag off), 404 (module absent, or the id is not a
        # fragmentEntryLinkId) and 409 (existing values unparseable) all arrive
        # here as None from _api_request. Falling through is right for each:
        # the SQL fallback is no worse off than it is today.
        if not isinstance(res, dict):
            return False

        return str(res.get("status", "")).lower() == "success"

    @staticmethod
    def _folder_name_aliases(paths, ext_id):
        """Folder-name spellings of the extension ``ext_id``. LDM-#2585.

        Matched by the id with hyphens and underscores removed, against the
        workspace's ``client-extensions/`` folders and the deployed zips.
        """
        import re
        from pathlib import Path

        def norm(name):
            return re.sub(r"[-_]", "", str(name)).lower()

        wanted = norm(ext_id)
        names = set()
        root = paths.get("root")
        candidates = []
        if root:
            candidates.append(Path(root) / "client-extensions")
        if paths.get("cx"):
            candidates.append(Path(paths["cx"]))
        for base in candidates:
            try:
                entries = list(Path(base).iterdir())
            except OSError:
                continue
            for entry in entries:
                name = entry.stem if entry.suffix == ".zip" else entry.name
                if norm(name) == wanted:
                    names.add(name.replace("-", "_").upper())
        names.discard(str(ext_id).replace("-", "_").upper())
        return sorted(names)

    def _drop_unresolved(self, overrides):
        """Overrides without any field still holding a ``${...}``. LDM-#2586.

        ``safe_substitute`` leaves an unknown variable in place, and writing
        that literal into the page breaks what the fragment's own default
        would have kept working -- the grid map fetched
        ``${LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_...}`` after a restart.
        """
        import re

        unresolved = re.compile(r"\$\{([^}]+)\}")

        def missing(value):
            if isinstance(value, str):
                return unresolved.findall(value)
            if isinstance(value, dict):
                return [m for v in value.values() for m in missing(v)]
            if isinstance(value, list):
                return [m for v in value for m in missing(v)]
            return []

        if not isinstance(overrides, dict):
            return overrides
        cleaned = {}
        for fragment, fields in overrides.items():
            if not isinstance(fields, dict):
                cleaned[fragment] = fields
                continue
            kept = {}
            for field, value in fields.items():
                names = missing(value)
                if names:
                    UI.warning(
                        f"Not overriding '{field}' on fragment '{fragment}': "
                        f"${{{names[0]}}} is not defined, so the fragment keeps "
                        "its own value."
                    )
                    continue
                kept[field] = value
            if kept:
                cleaned[fragment] = kept
        return cleaned

    def _expand_vars(self, obj, expansion_env):
        if isinstance(obj, str):
            res = string.Template(obj).safe_substitute(expansion_env)
            if res != obj:
                import re

                for match in re.findall(r"\$\{([^}]+)\}", obj):
                    if match in expansion_env:
                        UI.detail(
                            f"  + Resolved token ${{{match}}} -> {expansion_env[match]}"
                        )
                for match in re.findall(r"\$([a-zA-Z_][a-zA-Z0-9_]*)", obj):
                    if match in expansion_env:
                        UI.detail(
                            f"  + Resolved token ${match} -> {expansion_env[match]}"
                        )
            return res
        if isinstance(obj, dict):
            return {k: self._expand_vars(v, expansion_env) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._expand_vars(i, expansion_env) for i in obj]
        return obj

    def _extract_candidates(self, element):  # noqa: C901, PLR0912
        """Collect all candidate key identifiers from a page element."""
        candidates: list[str] = []
        if not isinstance(element, dict):
            return candidates

        def_obj = element.get("definition", {})
        if not isinstance(def_obj, dict):
            def_obj = {}
        frag_config = def_obj.get("fragmentConfig", {})
        if not isinstance(frag_config, dict):
            frag_config = {}
        fel = element.get("fragmentEntryLink", {})
        if not isinstance(fel, dict):
            fel = {}
        fel_entry = fel.get("fragmentEntry", {})
        if not isinstance(fel_entry, dict):
            fel_entry = {}
        fel_frag = fel.get("fragment", {})
        if not isinstance(fel_frag, dict):
            fel_frag = {}
        def_frag = def_obj.get("fragment", {})
        if not isinstance(def_frag, dict):
            def_frag = {}
        ped_obj = element.get("pageElementDefinition", {})
        if not isinstance(ped_obj, dict):
            ped_obj = {}
        fi_obj = ped_obj.get("fragmentInstance", {})
        if not isinstance(fi_obj, dict):
            fi_obj = {}
        fr_obj = fi_obj.get("fragmentReference", {})
        if not isinstance(fr_obj, dict):
            fr_obj = {}

        for obj in (
            element,
            def_obj,
            def_frag,
            frag_config,
            fel,
            fel_entry,
            fel_frag,
            ped_obj,
            fi_obj,
            fr_obj,
        ):
            if isinstance(obj, dict):
                for field in (
                    "externalReferenceCode",
                    "fragmentKey",
                    "fragmentEntryKey",
                    "key",
                    "id",
                    "name",
                ):
                    val = obj.get(field)
                    if val and isinstance(val, str):
                        candidates.append(val)

        html_str = fi_obj.get("html")
        if html_str and isinstance(html_str, str):
            candidates.append(html_str)
        js_str = fi_obj.get("js")
        if js_str and isinstance(js_str, str):
            candidates.append(js_str)

        return candidates

    def _process_elements(  # noqa: C901, PLR0913, PLR0912, PLR0915
        self,
        elements,
        spec_erc,
        experience_erc,
        page_name,
        site_erc,
        overrides,
        ext_base_url,
        headers,
        all_discovered_keys,
        page_erc,
    ):
        patched_count = 0
        for element in elements:
            candidates = self._extract_candidates(element)
            all_discovered_keys.update(candidates)

            matched_key = None
            for c in candidates:
                if c in overrides:
                    matched_key = c
                    break
                if c.lower() in overrides:
                    matched_key = c.lower()
                    break
                c_tail = c.split("/")[-1].split(":")[-1]
                if c_tail in overrides:
                    matched_key = c_tail
                    break
                if c_tail.lower() in overrides:
                    matched_key = c_tail.lower()
                    break
                for ok in overrides:
                    if ok in c or ok.lower() in c.lower():
                        matched_key = ok
                        break
                if matched_key:
                    break

            if matched_key:
                element_erc = element.get("externalReferenceCode")
                if element_erc:
                    try:
                        definition = (
                            element.get("pageElementDefinition")
                            or element.get("definition")
                            or {}
                        )
                        fragment_instance = definition.get("fragmentInstance") or {}
                        field_values = fragment_instance.get(
                            "fragmentConfigurationFieldValues"
                        )
                        if field_values is None:
                            field_values = {}
                            fragment_instance["fragmentConfigurationFieldValues"] = (
                                field_values
                            )

                        override_fields = overrides[matched_key]
                        skip_patch = False
                        if isinstance(override_fields, dict):
                            req_site = override_fields.get("siteKey")
                            if req_site and req_site != site_erc:
                                skip_patch = True
                            req_page = override_fields.get(
                                "pagePath"
                            ) or override_fields.get("pageName")
                            if req_page and req_page not in (page_name, page_erc):
                                skip_patch = True
                            req_instance_id = override_fields.get("instanceId")
                            if req_instance_id and req_instance_id not in (
                                element_erc,
                                element.get("id"),
                            ):
                                skip_patch = True

                        if not skip_patch:
                            # LDM-#2606: write only when a value differs, or
                            # every run re-patches (and re-versions) both the
                            # published layout and its draft for nothing.
                            changed = False
                            for field_key, field_val in override_fields.items():
                                if field_key in (
                                    "siteKey",
                                    "pagePath",
                                    "pageName",
                                    "instanceId",
                                    "instanceIndex",
                                ):
                                    continue
                                current = field_values.get(field_key)
                                if isinstance(current, dict):
                                    if current.get("value") != field_val:
                                        current["value"] = field_val
                                        changed = True
                                else:
                                    field_values[field_key] = {
                                        "type": "Text",
                                        "value": field_val,
                                    }
                                    changed = True

                            if not changed:
                                UI.detail(
                                    f"  -> Fragment '{matched_key}' on page '{page_name}' "
                                    f"already carries its override (spec: {spec_erc})"
                                )
                                patched_count += 1
                                skip_patch = True

                        if not skip_patch:
                            if "type" not in definition:
                                definition["type"] = "BasicFragment"

                            put_path = f"/o/headless-admin-site/v1.0/sites/{site_erc}/page-specifications/{spec_erc}/page-experiences/{experience_erc}/page-elements/{element_erc}"
                            res = self._api_request(
                                "PUT",
                                put_path,
                                ext_base_url,
                                headers,
                                payload=element,
                                warn_on_refusal=True,
                            )
                            # LDM-#2497: tally for the caller's "was every
                            # write refused?" decision.
                            self._spec_puts_sent = (
                                getattr(self, "_spec_puts_sent", 0) + 1
                            )
                            status = getattr(self, "_last_http_status", None)
                            if not res and status and 400 <= status < 500:
                                self._spec_puts_refused = (
                                    getattr(self, "_spec_puts_refused", 0) + 1
                                )
                            if res:
                                UI.success(
                                    f"  -> Patched configuration for fragment '{matched_key}' on page '{page_name}' (spec: {spec_erc})"
                                )
                                patched_count += 1
                                self._spec_writes = getattr(self, "_spec_writes", 0) + 1
                    except Exception as e:
                        UI.debug(f"Could not patch element {element_erc}: {e}")

            for child_key in (
                "pageElements",
                "columns",
                "rows",
                "elements",
                "children",
                "components",
            ):
                children = element.get(child_key)
                if isinstance(children, list):
                    patched_count += self._process_elements(
                        children,
                        spec_erc,
                        experience_erc,
                        page_name,
                        site_erc,
                        overrides,
                        ext_base_url,
                        headers,
                        all_discovered_keys,
                        page_erc,
                    )
                elif isinstance(children, dict):
                    patched_count += self._process_elements(
                        [children],
                        spec_erc,
                        experience_erc,
                        page_name,
                        site_erc,
                        overrides,
                        ext_base_url,
                        headers,
                        all_discovered_keys,
                        page_erc,
                    )
        return patched_count

    def _patch_legacy_elements(
        self, element, page_name, overrides, ext_base_url, headers, all_discovered_keys
    ):
        patched_count = 0
        candidates = self._extract_candidates(element)
        all_discovered_keys.update(candidates)

        matched_key = None
        for c in candidates:
            if c in overrides:
                matched_key = c
                break
            if c.lower() in overrides:
                matched_key = c.lower()
                break
            c_tail = c.split("/")[-1].split(":")[-1]
            if c_tail in overrides:
                matched_key = c_tail
                break
            if c_tail.lower() in overrides:
                matched_key = c_tail.lower()
                break

        if matched_key:
            element_id = element.get("id")
            if element_id:
                patch_payload = {
                    "definition": {
                        "config": overrides[matched_key],
                        "fragmentConfig": overrides[matched_key],
                    }
                }
                res = self._api_request(
                    "PATCH",
                    f"/o/headless-delivery/v1.0/page-elements/{element_id}",
                    ext_base_url,
                    headers,
                    payload=patch_payload,
                )
                if res:
                    UI.success(
                        f"  -> Patched configuration for fragment '{matched_key}' on page '{page_name}'"
                    )
                    patched_count += 1
                elif self._patch_via_override_module(
                    element_id, overrides[matched_key], ext_base_url, headers
                ):
                    UI.success(
                        f"  -> Patched configuration for fragment '{matched_key}' on page "
                        f"'{page_name}' via the fragment-override module"
                    )
                    patched_count += 1

        for child_key in (
            "pageElement",
            "pageElements",
            "columns",
            "rows",
            "elements",
            "children",
            "components",
        ):
            children = element.get(child_key)
            if isinstance(children, list):
                for child in children:
                    if isinstance(child, dict):
                        patched_count += self._patch_legacy_elements(
                            child,
                            page_name,
                            overrides,
                            ext_base_url,
                            headers,
                            all_discovered_keys,
                        )
            elif isinstance(children, dict):
                patched_count += self._patch_legacy_elements(
                    children,
                    page_name,
                    overrides,
                    ext_base_url,
                    headers,
                    all_discovered_keys,
                )
        return patched_count

    def _patch_database_fragmententrylink(self, project_meta, overrides):
        """Fallback direct database patcher for fragmententrylink editablevalues.

        Updates editablevalues directly in PostgreSQL/MySQL when DXP Headless REST
        APIs are restricted on published site initializer pages.
        """
        project_name = (
            project_meta.get("project_name")
            or project_meta.get("container_name")
            or "aica"
        )
        db_container = (
            project_meta.get("db_container_name")
            or project_meta.get("db_container")
            or f"{project_name}-db"
        )

        db_type = project_meta.get("db_type", "postgresql").lower()
        if "hsql" in db_type or "hypersonic" in db_type:
            UI.warning(
                f"Unable to auto-patch fragment overrides for database '{db_type}'. "
                "Headless REST API was restricted on published site initializer pages. "
                "Please manually update fragment settings in Liferay Site Administration or configure PostgreSQL/MySQL."
            )
            return 0

        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        is_mysql = "mysql" in db_type or "mariadb" in db_type
        db_cmd_base = (
            [
                *docker_prefix,
                "exec",
                db_container,
                "mysql",
                # LDM-#1083: -N (skip-column-names) so the appended
                # SELECT ROW_COUNT() below comes back as a bare integer,
                # not a header row, for reliable parsing.
                "-N",
                "-u",
                "lportal",
                "-plportal",
                "lportal",
                "-e",
            ]
            if is_mysql
            else [
                *docker_prefix,
                "exec",
                db_container,
                "psql",
                "-U",
                "lportal",
                "-d",
                "lportal",
                "-c",
            ]
        )

        import re

        patched_db_count = 0
        for config in overrides.values():
            if not isinstance(config, dict):
                continue
            for setting_key, setting_val in config.items():
                if not isinstance(setting_val, str) or not setting_val:
                    continue
                try:
                    update_sql = f'UPDATE fragmententrylink SET editablevalues = REGEXP_REPLACE(editablevalues, \'"{setting_key}":"[^"]+"\', \'"{setting_key}":"{setting_val}"\', \'g\') WHERE editablevalues LIKE \'%"{setting_key}":%\';'  # nosec B608
                    # LDM-#1083: mysql's -e batch mode prints nothing for a
                    # plain UPDATE's affected-row count -- ask for it
                    # explicitly via ROW_COUNT(). psql already prints its
                    # own "UPDATE <n>" command tag, parsed below instead.
                    query = (
                        f"{update_sql} SELECT ROW_COUNT();" if is_mysql else update_sql
                    )
                    res = self.manager.run_command(
                        [*db_cmd_base, query],
                        check=False,
                        capture_output=True,
                    )

                    # LDM-#1083: psql's "UPDATE <n>" command tag (and, before
                    # this fix, a bare `"UPDATE" in res` check) is present
                    # even when n == 0 -- the SQL succeeding is not the same
                    # as it having matched anything. Require an actual
                    # positive row count before counting this as a real
                    # patch, or a 0-row match (e.g. the fragment was never
                    # created because its OSGi bundle never started) gets
                    # silently reported as a success.
                    rows_affected = 0
                    if res:
                        if is_mysql:
                            last_line = (
                                res.strip().splitlines()[-1] if res.strip() else ""
                            )
                            if last_line.strip().isdigit():
                                rows_affected = int(last_line.strip())
                        else:
                            match = re.search(r"UPDATE\s+(\d+)", res)
                            if match:
                                rows_affected = int(match.group(1))

                    if rows_affected > 0:
                        UI.debug(
                            f"Direct DB patch for '{setting_key}' -> '{setting_val}' "
                            f"succeeded: {rows_affected} row(s) updated."
                        )
                        patched_db_count += 1
                    else:
                        UI.debug(
                            f"Direct DB patch for '{setting_key}' -> '{setting_val}' "
                            "matched 0 rows -- the fragment's editablevalues may not "
                            "contain this key, or its OSGi bundle never started."
                        )
                except Exception as e:
                    UI.debug(f"Direct DB patch for '{setting_key}' failed: {e}")

        if patched_db_count > 0:
            # LDM-#1242: this previously piped MultiVMPoolUtil.clear() into the
            # Gogo shell and then logged "Flushed Liferay OSGi MultiVMPool
            # cache" unconditionally. Gogo cannot evaluate Java -- it answers
            # `gogo: IOException: no matches found: ...` -- so the cache was
            # never actually invalidated, and no Gogo command on any supported
            # DXP version can invalidate it. Liferay holds fragment
            # configuration in memory, so the patched rows stay invisible until
            # the portal reloads them. Say so plainly rather than claiming a
            # flush that never happened.
            # LDM-#2376: the command is part of the warning itself. It was a
            # separate `UI.detail` line, hidden at default verbosity, so the
            # warning ended in a colon with nothing after it; a separate
            # `UI.info` line would still vanish under --quiet, which the
            # warning does not.
            project_id = project_meta.get("project_name") or project_meta.get(
                "container_name"
            )
            UI.warning(
                f"Patched {patched_db_count} fragment setting(s) directly in the database "
                "because the Headless REST API rejected the update (see upstream #883). "
                "Liferay caches fragment configuration in memory, so this change is not "
                "visible until the portal reloads it -- restart the project to apply it: "
                f"ldm restart {project_id or '<project>'}"
            )
            # LDM-#1602: said here rather than in the docs alone, because this
            # is the moment the user is being told to restart -- which is the
            # cost the module removes. The module updates through
            # FragmentEntryLinkLocalService, so the portal invalidates its own
            # cache and no restart is needed.
            UI.detail(
                "    Avoid this fallback entirely by deploying the fragment-override "
                "module and setting feature.flag.LPD-99955=true "
                "(see docs/how-to/runtime_overrides.md)."
            )

        return patched_db_count

    @staticmethod
    def _validate_fragment_overrides(data, file_path):
        """Statically validate the structure of a fragment-overrides.json payload.

        Expected format is a top-level dictionary where:
        - Every key is a non-empty string (the fragment key).
        - Every value is a dictionary (the configuration payload sent to the
          Headless Page API).

        The legacy format (a JSON list) and any other type are rejected.

        Returns:
            list[str]: A (possibly empty) list of human-readable error messages.
                       An empty list means the data is valid.
        """
        errors = []
        if isinstance(data, list):
            errors.append(
                f"{file_path.name}: root element is a list — this is the legacy "
                "format. Please convert it to a dictionary keyed by fragment key."
            )
            return errors
        if not isinstance(data, dict):
            errors.append(
                f"{file_path.name}: root element must be a JSON object (dict), "
                f"got {type(data).__name__}."
            )
            return errors
        for key, value in data.items():
            if not isinstance(key, str) or not key.strip():
                errors.append(
                    f"{file_path.name}: key {key!r} is not a valid non-empty string."
                )
            if not isinstance(value, dict):
                errors.append(
                    f"{file_path.name}: value for key {key!r} must be a dict "
                    f"(fragment config payload), got {type(value).__name__}."
                )
        return errors
