import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    pass
from ldm_core.ui import UI
from ldm_core.utils import sanitize_id

# LDM-#2175: the port is OPTIONAL. A client extension fronted by a proxy on :80
# declares `http://localhost/o/oauth2/redirect` -- which the substring guard
# `"localhost" in uri` admits and a mandatory `:\d+` could never touch. The URI
# was appended unchanged and `modified` left unset, so the `buildTimestamp`
# bump was skipped too and the zip never repacked. In silence.
_LOCALHOST_URL = re.compile(r"https?://localhost(?::\d+)?")

# The only block types this rewrite claims, and so is answerable for.
_OAUTH_BLOCK_TYPES = ("oAuthApplicationUserAgent", "oAuthApplicationHeadlessServer")
_OAUTH_URL_FIELDS = (".serviceAddress", "homePageURL")
_OAUTH_URL_SETTINGS = (".serviceAddress=", "homePageURL=", "redirectURIs=")


def _rewrite_localhost(value: str, external_url: str) -> str:
    """Swap a `localhost` origin for the externally reachable one.

    The replacement is a callable rather than a template so that a `\\` or a
    `\\g` arriving in `external_url` is inserted literally instead of being
    read as a backreference.
    """
    return _LOCALHOST_URL.sub(lambda _match: external_url, value)


def _urls_left_on_localhost(data: dict) -> list[str]:
    """Values this rewrite is answerable for that still point at localhost.

    Each guard and the action behind it are written separately, so a guard can
    admit a value its action cannot change. That is a silent no-op, and it is
    how LDM-#2175 went unnoticed -- the regex was only how it happened that
    time. This asks the one question no guard can ask about itself: did the
    rewrite actually leave anything behind?
    """
    stranded: list[str] = []
    for block in data.values():
        if not isinstance(block, dict) or block.get("type") not in _OAUTH_BLOCK_TYPES:
            continue
        candidates = [block.get(field, "") for field in _OAUTH_URL_FIELDS]
        candidates += block.get("redirectURIs") or []
        candidates += [
            setting
            for setting in block.get("typeSettings") or []
            if isinstance(setting, str)
            and any(marker in setting for marker in _OAUTH_URL_SETTINGS)
        ]
        stranded += [
            value
            for value in candidates
            if isinstance(value, str) and "localhost" in value
        ]
    return stranded


_ABSOLUTE_URL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_ACTION_ERC = "oAuth2ApplicationExternalReferenceCode"


def _container_resource_path(path: str, base: str) -> str:
    """``base`` + a relative ``path``; an absolute one is returned as written."""
    if not path or _ABSOLUTE_URL.match(path):
        return path
    return f"{base}{path if path.startswith('/') else '/' + path}"


def _payment_application_ercs(data: dict) -> set[str]:
    """ERCs of the OAuth applications a payment integration names.

    LDM-#2745. Liferay calls a ``commercePaymentIntegration`` itself, from its
    container, at its application's ``homePageURL`` plus a fixed path
    (``/set-up-payment``, ``/authorize``, ``/capture``, ...), with no
    ``resourcePath`` to make absolute. No browser calls that application -- the
    payment URL is served by Liferay -- so it needs the container address, as
    a headless server does.
    """
    return {
        str(block[_ACTION_ERC])
        for block in data.values()
        if isinstance(block, dict)
        and block.get("type") == "commercePaymentIntegration"
        and block.get(_ACTION_ERC)
    }


def _point_user_agent_actions_at(data: dict, base: str) -> None:
    """Make the resource paths of a user-agent application's actions absolute.

    LDM-#2707. Liferay calls an object action, workflow action or validation
    rule at its application's address plus the action's ``resourcePath``. A
    user-agent application keeps its public address for the browser, and
    inside the Liferay container that name resolves to Liferay itself. Liferay
    calls an absolute ``resourcePath`` as written, so a relative one is
    prefixed with the extension's container on ``liferay-net`` (``base``).

    The shape is the CX build's: an application is keyed
    ``<configuration PID>~<ERC>`` (a bare ``<ERC>`` in client-extension.yaml),
    and an action names it in ``oAuth2ApplicationExternalReferenceCode``, with
    ``resourcePath`` both as a field and as a ``typeSettings`` entry.
    """
    ercs = {
        str(key).rpartition("~")[2]
        for key, block in data.items()
        if isinstance(block, dict) and block.get("type") == "oAuthApplicationUserAgent"
    }
    if not ercs:
        return
    for block in data.values():
        if not isinstance(block, dict) or block.get(_ACTION_ERC) not in ercs:
            continue
        path = block.get("resourcePath")
        if isinstance(path, str):
            block["resourcePath"] = _container_resource_path(path, base)
        settings = block.get("typeSettings")
        if isinstance(settings, list):
            for i, setting in enumerate(settings):
                if isinstance(setting, str) and setting.startswith("resourcePath="):
                    value = setting.partition("=")[2]
                    settings[i] = (
                        f"resourcePath={_container_resource_path(value, base)}"
                    )


def cmd_init(self, project_id=None):
    """Scaffolds a project without starting it."""
    UI.detail(f"Initializing project shell: {project_id or 'interactively'}")
    self.manager.runtime.cmd_run(project_id, no_up=True)
    UI.success("Initialization complete. You can now run 'ldm doctor' or 'ldm run'.")


def _ensure_stopped(self, project_name, project_path=None):
    """Ensures that the project is not running, stopping it if requested or possible."""
    from ldm_core.docker_service import DockerService

    c_name = project_name
    if project_path and hasattr(project_path, "exists") and project_path.exists():
        meta = self.manager.read_meta(project_path)
        # LDM-#1512: this is passed to DockerService.stop()/is_running(),
        # so it must be the transcoded name the daemon actually holds.
        c_name = sanitize_id(meta.get("container_name") or project_name)

    def stop_container():
        if project_path and hasattr(project_path, "exists") and project_path.exists():
            try:
                self.manager.runtime.cmd_stop(project_id=project_name)
                return
            except Exception:
                pass
        DockerService.stop(c_name)

    if DockerService.is_running(c_name):
        if getattr(self.manager.args, "leave_running", False):
            UI.die(
                f"Project '{project_name}' is currently running. `--leave-running` was specified, so the project remains running. Aborting import."
            )
        elif (
            getattr(self.manager.args, "stop_running", False)
            or self.manager.non_interactive
        ):
            UI.detail(f"Stopping running project '{project_name}' automatically...")
            stop_container()
        elif UI.confirm(
            f"Project '{project_name}' is currently running. Stop it before continuing?",
            "Y",
        ):
            stop_container()
        else:
            UI.die("Import aborted. Cannot modify a running project's foundation.")


def _rewrite_oauth_urls_in_zip(  # noqa: C901, PLR0912, PLR0915
    self,
    zip_path: Path,
    host_name: str,
    ext_name: str,
    root_dir: Path | None = None,
    ext_id: str | None = None,
    service_host: str | None = None,
):
    """Point an OAuth client extension's URLs at addresses that answer.

    LDM-#2601, two corrections:

    - The public name is the LCP id (``ext_id``), because that is the host
      Traefik routes (``composer.py``, ``Host(`<id>.<host>`)``). The folder
      name (``ext_name``) gave ``ecopulse-headless-auth.e2e.localhost``, a 404,
      where ``ecopulseheadlessauth.e2e.localhost`` answered 200. The resolved
      port is also saved under ``port_<id>``, so the folder name missed it.
    - Liferay calls a headless-server extension at its ``homePageURL`` plus
      the action's resource path (``PortalCatapultImpl._getLocation``). From
      inside the Liferay container the public name resolves to Liferay itself,
      so a headless-server block gets the extension's container on
      ``liferay-net`` instead: ``service_host`` (``<project>-<id>:<port>``)
      over http. A user-agent block is called by a browser, so it keeps the
      public URL, as do the redirect URIs.

    LDM-#2707: Liferay also calls a user-agent application, for the actions
    bound to it, so their relative ``resourcePath`` is made absolute on
    ``service_host`` (``_point_user_agent_actions_at``).

    LDM-#2745: a user-agent application a ``commercePaymentIntegration`` names
    is called only by Liferay, at its ``homePageURL`` plus a fixed path, so it
    gets ``service_host`` over http like a headless server
    (``_payment_application_ercs``). Its redirect URIs stay public.
    """
    if not host_name:
        return
    public_name = ext_id or ext_name

    import tempfile

    from ldm_core.utils import safe_extract

    meta: dict = {}
    if root_dir is not None:
        meta = self.manager.read_meta(root_dir) or {}
    ssl_enabled = str(meta.get("ssl", "false")).lower() == "true"
    protocol = "https" if ssl_enabled else "http"

    # LDM-#1985: the port is back, and is now CORRECT.
    #
    # This URL is written INTO the extension's own OAuth configuration, inside
    # the deployed artifact, so a wrong one is baked in.
    #
    # It used to be wrong. `meta[port_<ext_name>]` is the port the resolver
    # assigned, and the composer then rewrote 8080 to 28080 before publishing
    # it -- so this wrote `:8080` for a container listening on 28080. LDM-#1973
    # removed the port entirely to escape that, which was right only where a
    # Traefik proxy exists to serve the bare subdomain; a non-SSL project has
    # none (LDM-#1985).
    #
    # With the rewrite deleted, the resolved port IS the published port, so
    # reading it here is accurate again. SSL keeps the bare subdomain, because
    # there the proxy fronts it and nothing is published.
    if host_name == "localhost":
        if ssl_enabled:
            external_url = "https://localhost"
        else:
            port = meta.get(f"port_{public_name}") or "8080"
            external_url = f"http://localhost:{port}"
    elif ssl_enabled:
        external_url = f"https://{public_name}.{host_name}"
    else:
        port = meta.get(f"port_{public_name}")
        if port and port not in ["80", "443", 80, 443]:
            external_url = f"http://{public_name}.{host_name}:{port}"
        else:
            external_url = f"http://{public_name}.{host_name}"

    # An address LDM wrote on an earlier run (the folder-name host before
    # LDM-#2601) is corrected too, not only one still on localhost.
    def rewritable(value: str) -> bool:
        return "localhost" in value or f".{host_name}" in value

    old_host = f"{ext_name}.{host_name}"
    new_host = f"{public_name}.{host_name}"

    modified = False
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        try:
            with zipfile.ZipFile(zip_path, "r") as zip_ref:
                safe_extract(zip_ref, tmp_path)
        except Exception as e:
            UI.warning(f"Failed to extract zip for OAuth rewriting: {e}")
            return

        config_file = None
        is_json = False
        if (tmp_path / "client-extension.yaml").exists():
            config_file = tmp_path / "client-extension.yaml"
        else:
            json_files = list(tmp_path.glob("*.client-extension-config.json"))
            if json_files:
                config_file = json_files[0]
                is_json = True

        if not config_file:
            return

        try:
            content = config_file.read_text(encoding="utf-8")
            if is_json:
                import json

                data = json.loads(content)
            else:
                data = yaml.safe_load(content)

            if not isinstance(data, dict):
                return

            # LDM-#2588: what decides whether the zip is rewritten. The guards
            # below test `"localhost" in value`, which an address this has
            # already rewritten -- `<ext>.<project>.localhost` -- still
            # satisfies, and `.serviceScheme=https` was marked modified even
            # when it already said https. So every `ldm run` and every
            # `share start` repacked each OAuth extension with a new
            # buildTimestamp, and Liferay restarted it, re-ran its batch import
            # and re-imported every site initializer over the pages.
            import copy

            original = copy.deepcopy(data)

            payment_ercs = _payment_application_ercs(data)

            for _key, block in data.items():
                if isinstance(block, dict) and block.get("type") in _OAUTH_BLOCK_TYPES:
                    internal = service_host is not None and (
                        block.get("type") == "oAuthApplicationHeadlessServer"
                        or str(_key).rpartition("~")[2] in payment_ercs
                    )
                    if internal:
                        want_address = str(service_host)
                        want_scheme = "http"
                        want_home = f"http://{service_host}"
                    else:
                        want_address = new_host
                        want_scheme = protocol
                        want_home = external_url

                    service_address = block.get(".serviceAddress", "")
                    if rewritable(service_address) and service_address != want_address:
                        block[".serviceAddress"] = want_address
                        modified = True

                    scheme = block.get(".serviceScheme")
                    if scheme in ("http", "https") and scheme != want_scheme:
                        if internal or want_scheme == "https":
                            block[".serviceScheme"] = want_scheme
                            modified = True

                    hp_url = block.get("homePageURL", "")
                    if rewritable(hp_url) and hp_url != want_home:
                        block["homePageURL"] = want_home
                        modified = True

                    redirects = block.get("redirectURIs", [])
                    if redirects and isinstance(redirects, list):
                        new_redirects = []
                        for uri in redirects:
                            new_uri = _rewrite_localhost(uri, external_url)
                            if old_host != new_host:
                                new_uri = new_uri.replace(old_host, new_host)
                            new_redirects.append(new_uri)
                            if new_uri != uri:
                                modified = True
                        block["redirectURIs"] = new_redirects

                    ts = block.get("typeSettings", [])
                    if isinstance(ts, list):
                        for i, setting in enumerate(ts):
                            key, _, value = setting.partition("=")
                            if key == ".serviceAddress" and rewritable(value):
                                wanted = f".serviceAddress={want_address}"
                            elif key == ".serviceScheme" and value in (
                                "http",
                                "https",
                            ):
                                keep = not internal and want_scheme == "http"
                                wanted = (
                                    setting if keep else f".serviceScheme={want_scheme}"
                                )
                            elif key == "homePageURL" and rewritable(value):
                                wanted = f"homePageURL={want_home}"
                            elif "redirectURIs=" in setting and rewritable(setting):
                                wanted = _rewrite_localhost(setting, external_url)
                                if old_host != new_host:
                                    wanted = wanted.replace(old_host, new_host)
                            else:
                                continue
                            if wanted != setting:
                                ts[i] = wanted
                                modified = True

            if service_host is not None:
                _point_user_agent_actions_at(data, f"http://{service_host}")

            if "localhost" not in external_url:
                stranded = _urls_left_on_localhost(data)
                if stranded:
                    UI.warning(
                        f"These OAuth URLs in '{ext_name}' still point at "
                        f"localhost after the rewrite to {external_url}: "
                        + ", ".join(stranded)
                    )

            # The flags above say a guard fired; only a changed value is a
            # reason to touch the zip Liferay watches.
            modified = data != original

            if modified:
                import time

                current_ts = int(time.time() * 1000)
                for _key, block in data.items():
                    if isinstance(block, dict) and "buildTimestamp" in block:
                        # Bump the timestamp to force Liferay to re-evaluate it over the snapshot DB
                        block["buildTimestamp"] = current_ts

                if is_json:
                    import json

                    config_file.write_text(
                        json.dumps(data, indent=2),
                        encoding="utf-8",
                    )
                else:

                    class NoAliasDumper(yaml.SafeDumper):
                        def ignore_aliases(self, data):
                            return True

                    config_file.write_text(
                        yaml.dump(data, Dumper=NoAliasDumper, sort_keys=False),
                        encoding="utf-8",
                    )

                temp_zip_path = tmp_path / "repacked.zip"
                with zipfile.ZipFile(
                    temp_zip_path, "w", zipfile.ZIP_DEFLATED
                ) as new_zip:
                    for root, _dirs, files in os.walk(tmp_path):
                        for file in files:
                            if file == "repacked.zip":
                                continue
                            file_path = Path(root) / file
                            arcname = file_path.relative_to(tmp_path)
                            new_zip.write(file_path, arcname)

                # Overwrite original zip. Use shutil.move to handle cross-device
                # moves across different volume mount points (e.g. /tmp -> /Volumes/...)
                shutil.move(temp_zip_path, zip_path)
                UI.detail(
                    f"  + Dynamically rewrote OAuth profile URLs in {zip_path.name}"
                )

        except Exception as e:
            UI.warning(
                f"Failed to modify client-extension.yaml for OAuth rewriting in {zip_path.name}: {e}"
            )
