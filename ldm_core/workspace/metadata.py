import json
import os
import re
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml

if TYPE_CHECKING:
    pass
from ldm_core.constants import SCRIPT_DIR
from ldm_core.ui import UI
from ldm_core.utils import (
    is_env_var_blacklisted,
    load_env_blacklist,
    safe_copy,
)


def _parse_client_extension_yaml(self, content):
    """Parse client-extension.yaml content using PyYAML for robust structured extraction.

    Uses yaml.safe_load instead of fragile regex matching so that comments,
    nested configuration blocks, and multi-line YAML values are all handled
    correctly.  Falls back to an empty result on any parse failure.
    """
    info: dict[str, Any] = {"type": None, "oauth_erc": None}
    try:
        data = yaml.safe_load(content)
        if isinstance(data, dict):
            # Top-level "type" field (single-block format)
            if "type" in data:
                info["type"] = str(data["type"]).strip()
            # Top-level oAuthApplicationHeadlessServer ERC (single-block format)
            if "oAuthApplicationHeadlessServer" in data:
                info["oauth_erc"] = str(data["oAuthApplicationHeadlessServer"]).strip()
            else:
                # Multi-block format: scan nested configuration dicts
                for block in data.values():
                    if not isinstance(block, dict):
                        continue
                    if info["type"] is None and "type" in block:
                        info["type"] = str(block["type"]).strip()
                    if info["oauth_erc"] is None and (
                        erc := block.get("oAuthApplicationHeadlessServer")
                    ):
                        info["oauth_erc"] = str(erc).strip()
                    if info["type"] and info["oauth_erc"]:
                        break
    except Exception:
        pass
    return info


OAUTH_APPLICATION_TYPES = (
    "oAuthApplicationHeadlessServer",
    "oAuthApplicationUserAgent",
)
OAUTH_ERC_LIST_VAR = "LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES"


def declared_oauth_application_ercs(cx_dir):
    """Every OAuth application ERC a client extension directory declares.

    LDM-#2407. Read from `client-extension.yaml`, where the ERC is the block
    key; failing that from the built `*.client-extension-config.json`, where
    it is the configuration key's suffix after `~`. The second form is what an
    LDM project holds: it keeps extracted build zips, which carry no YAML.
    `_parse_client_extension_yaml` is not reused because it keeps only the
    first headless-server ERC and no user-agent ones.
    """
    ercs: list[str] = []
    yaml_file = next(cx_dir.glob("client-extension.y*ml"), None)
    if yaml_file:
        try:
            data = yaml.safe_load(yaml_file.read_text())
        except Exception:
            data = None
        if isinstance(data, dict):
            for key, block in data.items():
                if (
                    isinstance(block, dict)
                    and block.get("type") in OAUTH_APPLICATION_TYPES
                ):
                    ercs.append(str(key).strip())
        return ercs

    for cfg_file in sorted(cx_dir.glob("*client-extension-config.json")):
        try:
            data = json.loads(cfg_file.read_text())
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for key, val in data.items():
            if (
                isinstance(val, dict)
                and val.get("type") in OAUTH_APPLICATION_TYPES
                and "~" in key
            ):
                erc = key.split("~", 1)[1].strip()
                if erc and erc not in ercs:
                    ercs.append(erc)
    return ercs


def _split_erc_list(raw):
    """The ERCs in a `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES` value.

    Mirrors config-node's `unquote`: one pair of surrounding quotes is
    stripped, then the value splits on commas.
    """
    if isinstance(raw, list):
        return [str(v).strip() for v in raw if str(v).strip()]
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return [part.strip() for part in text.split(",") if part.strip()]


CONFIG_NODE_PACKAGES = ("@rotty3000/config-node", "@liferay/client-extension")


def _depends_on_config_node(cx_dir):
    """Whether the extension's package.json depends on config-node.

    A missing or unreadable package.json counts as no: a Spring Boot or other
    runtime reads its own configuration and fails clearly when the key is
    absent, whereas config-node 0.4.1 throws an unrelated TypeError.
    """
    try:
        data = json.loads((cx_dir / "package.json").read_text())
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    for section in ("dependencies", "devDependencies"):
        deps = data.get(section)
        if isinstance(deps, dict) and any(p in deps for p in CONFIG_NODE_PACKAGES):
            return True
    return False


def erc_list_gap(cx_dir):
    """Report a config-node microservice whose LCP.json does not name its OAuth apps.

    LDM-#2407. config-node's `lxcConfig.oauthApplication(erc)` resolves only
    an ERC listed in `liferay.oauth.application.external.reference.codes`,
    which its env provider (`7000-individual-env-vars`) maps from
    `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES`. Neither DXP nor LDM
    writes that list -- Liferay's PaaS docs make it the author's `LCP.json`
    `env` entry -- and config-node 0.4.1 throws a TypeError when it is absent,
    which names nothing useful.

    Considered only: a directory that declares an `oAuthApplication*` ERC,
    ships a microservice (`LCP.json` plus `Dockerfile`, not a `Job`), and
    whose `package.json` depends on config-node. The association is
    same-directory: Liferay's samples, AICA and ldm-cx-samples all declare a
    service's OAuth application in that service's own `client-extension.yaml`.

    config-node can also read the key from `application.json`, but from the
    process's working directory and the nearest `package.json` above it --
    a runtime location LDM cannot see -- so that is deliberately not treated
    as satisfying the list.

    Returns None when there is nothing to say, else a dict with `declared`,
    `listed` (None when the variable is absent, which is the warning case) and
    `missing` (ERCs a present list omits, which is informational only).
    """
    lcp_file = cx_dir / "LCP.json"
    if (
        not lcp_file.is_file()
        or not (cx_dir / "Dockerfile").is_file()
        or not _depends_on_config_node(cx_dir)
    ):
        return None
    try:
        lcp = json.loads(lcp_file.read_text())
    except Exception:
        # An unreadable LCP.json is reported by validate_lcp_json already.
        return None
    if not isinstance(lcp, dict) or str(lcp.get("kind") or "").lower() == "job":
        return None

    declared = declared_oauth_application_ercs(cx_dir)
    if not declared:
        return None

    env = lcp.get("env")
    raw = env.get(OAUTH_ERC_LIST_VAR) if isinstance(env, dict) else None
    if raw is None:
        return {"declared": declared, "listed": None, "missing": declared}
    listed = _split_erc_list(raw)
    missing = [erc for erc in declared if erc not in listed]
    return (
        {"declared": declared, "listed": listed, "missing": missing}
        if missing
        else None
    )


def describe_erc_list_gap(gap, label):
    """The (summary, tip) pair for a gap from `erc_list_gap`."""
    if gap["listed"] is None:
        summary = (
            f"'{label}' uses config-node and declares OAuth application(s) "
            f"{', '.join(gap['declared'])}, but its LCP.json env has no "
            f"{OAUTH_ERC_LIST_VAR}. lxcConfig.oauthApplication(erc) resolves "
            "only ERCs in that list, and config-node 0.4.1 throws a TypeError "
            "without it."
        )
        tip = (
            f'Add to the "env" block of {label}/LCP.json: '
            f'"{OAUTH_ERC_LIST_VAR}": "{",".join(gap["declared"])}" -- '
            "listing the applications this service looks up."
        )
    else:
        summary = (
            f"'{label}' declares OAuth application(s) "
            f"{', '.join(gap['missing'])} that its LCP.json "
            f"{OAUTH_ERC_LIST_VAR} does not list; oauthApplication(erc) will "
            "not resolve them in this service. Fine if it never looks them up."
        )
        tip = ""
    return summary, tip


def warn_erc_list_gaps(workspace_root):
    """Warn, at import, for each config-node microservice lacking the list.

    LDM-#2407. Advisory only, and only for an ABSENT variable: a list that
    omits an ERC is usually deliberate (AICA leaves out user-agent
    applications it never looks up), so import says nothing about it.
    """
    ce_dir = workspace_root / "client-extensions"
    if not ce_dir.is_dir():
        return
    for item in sorted(ce_dir.iterdir()):
        if not item.is_dir() or item.name.startswith("."):
            continue
        gap = erc_list_gap(item)
        if gap and gap["listed"] is None:
            summary, tip = describe_erc_list_gap(gap, item.name)
            UI.warning(summary)
            UI.raw(f"  {tip}")


#: Client-extension types whose content Liferay serves from the deployed zip.
#: Measured, not listed from memory (LDM-#2534): these are the types carried
#: by the static extensions in `ldm-cx-samples`, every one of which the CX
#: build packages as `FROM liferay/caddy` + `COPY static/ /public_html/` and
#: gives a `baseURL` of `${portalURL}/o/<projectName>` -- the portal, not a
#: sidecar. A type missing from this set is still recognised as static by its
#: LCP.json (`loadBalancer.cdn`), which the build writes for all of them.
STATIC_CX_TYPES = frozenset(
    {
        "customElement",
        "themeCSS",
        "themeFavicon",
        "themeSpritemap",
    }
)


def _declared_cx_types(text, is_yaml):
    """Every `type` a client-extension.yaml or *.client-extension-config.json declares."""
    try:
        data = yaml.safe_load(text) if is_yaml else json.loads(text)
    except Exception:
        return set()
    if not isinstance(data, dict):
        return set()
    types = set()
    if is_yaml and isinstance(data.get("type"), str):
        types.add(data["type"].strip())
    for block in data.values():
        if isinstance(block, dict) and isinstance(block.get("type"), str):
            types.add(block["type"].strip())
    return types


def cx_is_service(members):
    """Whether a client extension runs as a container of its own. LDM-#2534.

    The ONE answer to "is this a service", shared by the metadata scan of a
    built zip (`_process_built_cx_zips`), of an expanded folder
    (`_process_existing_cx_folders`), the `ldm dev` monitor and the stateless
    package's slimming (`snapshot/archive.py`). They used to carry copies of
    "has a Dockerfile and is not a Job", which is true of every static
    extension too: Liferay's CX build writes a Dockerfile and an LCP.json into
    all of them. Measured across `ldm-cx-samples`' 16 built zips:

    * 9 static (themeCSS, themeFavicon, themeSpritemap, customElement):
      `FROM liferay/caddy`, LCP.json `loadBalancer.cdn: true`, no `ports`
    * 3 `kind: Job` (batch, two site initializers)
    * 4 services (node microservices, object/workflow actions): a real
      runtime, LCP.json `ports` declared, no `cdn`

    So a static extension is one that declares no ports AND either asks for
    the CDN or declares only `STATIC_CX_TYPES`. A declared port keeps an
    extension a service whatever its type, because something is listening.

    `members` maps a member's basename to a zero-argument callable returning
    its text; only the basenames below are read. An LCP.json that cannot be
    read leaves the extension a service: building a container that was not
    needed costs time, dropping one that was breaks the extension.
    """
    if "Dockerfile" not in members:
        return False

    lcp: Any = {}
    if "LCP.json" in members:
        try:
            lcp = json.loads(members["LCP.json"]())
        except Exception:
            lcp = None
    if not isinstance(lcp, dict):
        return True

    if str(lcp.get("kind") or "").capitalize() == "Job":
        return False
    if lcp.get("deploy", True) is False:
        return False
    # A static extension whose image was customised (its own Caddyfile, extra
    # build steps) serves something the deployed zip does not, so it keeps
    # its container: dropping it would change what Liferay serves.
    return (
        bool(lcp.get("ports"))
        or not _is_static_cx(members, lcp)
        or not _is_stock_static_dockerfile(members)
    )


#: The Dockerfile Liferay's CX build writes for every static extension,
#: measured across ldm-cx-samples' built zips (all seven identical):
#: ``FROM liferay/caddy:latest`` then ``COPY static/ /public_html/``.
_STOCK_STATIC_FROM = re.compile(r"^FROM\s+liferay/caddy(?::[\w.\-]+)?(?:@\S+)?$", re.I)
_STOCK_STATIC_COPY = re.compile(r"^COPY\s+static/?\s+/public_html/?$", re.I)


def _is_stock_static_dockerfile(members):
    """Whether the Dockerfile is the build's generated caddy pair. LDM-#2534.

    Comments and blank lines are ignored; anything else -- another base image,
    a Caddyfile, a RUN step -- means the image was customised. An unreadable
    Dockerfile counts as customised, for the reason `cx_is_service` gives.
    """
    try:
        text = members["Dockerfile"]()
    except Exception:
        return False
    lines = [
        " ".join(line.split())
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return (
        len(lines) == 2
        and bool(_STOCK_STATIC_FROM.match(lines[0]))
        and bool(_STOCK_STATIC_COPY.match(lines[1]))
    )


def _is_static_cx(members, lcp):
    """No ports assumed: the CDN flag, or nothing but `STATIC_CX_TYPES`."""
    load_balancer = lcp.get("loadBalancer")
    if isinstance(load_balancer, dict) and load_balancer.get("cdn") is True:
        return True
    types: set[str] = set()
    for name, read in members.items():
        is_yaml = name in ("client-extension.yaml", "client-extension.yml")
        if is_yaml or name.endswith("client-extension-config.json"):
            try:
                types |= _declared_cx_types(read(), is_yaml)
            except Exception:
                continue
    return bool(types) and types <= STATIC_CX_TYPES


def folder_cx_is_service(folder):
    """`cx_is_service` for an expanded client extension directory."""
    folder = Path(folder)
    members = {
        p.name: (lambda p=p: p.read_text(encoding="utf-8", errors="replace"))
        for p in folder.iterdir()
        if p.is_file()
    }
    return cx_is_service(members)


def zip_cx_is_service(zip_ref):
    """`cx_is_service` for an open client-extension zip.

    Members match by basename, at any depth, as the zip scan always has.
    """
    members: dict[str, Any] = {}
    for name in zip_ref.namelist():
        if name.endswith("/"):
            continue
        members.setdefault(
            Path(name).name,
            lambda n=name: zip_ref.read(n).decode("utf-8", errors="replace"),
        )
    return cx_is_service(members)


def _get_effective_blacklist(self, paths=None):
    blacklist = load_env_blacklist(SCRIPT_DIR / "common" / "env-blacklist.txt")
    if paths and paths.get("root"):
        proj_blacklist = load_env_blacklist(paths["root"] / "env-blacklist.txt")
        blacklist.extend(proj_blacklist)
    return sorted(set(blacklist))


def _parse_client_extension_config_json(self, content):
    try:
        data = json.loads(content)
        prefix = "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~"
        for key, val in data.items():
            if key.startswith(prefix):
                return key[len(prefix) :]
            if val.get("type") == "oAuthApplicationHeadlessServer":
                return val.get("projectId") or val.get("projectName")
    except Exception:
        pass
    return None


def parse_cx_project_name(content):
    """The name Liferay publishes this extension's routes tree under.

    LDM-#1944. Liferay does NOT use the `LCP.json` id for that directory. The
    chain, from the portal source:

    * the CX build emits `<name>.client-extension-config.json` carrying BOTH
      `projectId` (equal to the `LCP.json` id) and `projectName` (equal to the
      extension directory)
    * `BaseConfigurationFactory` reads `ext.lxc.liferay.com.projectName`, or
      `projectName`, and publishes it as the label
      `ext.lxc.liferay.com/projectName`
    * `RoutesPortalK8sConfigMapModifier` resolves the path straight from that
      label and calls `Files.createDirectories` on it

    So the tree is `routes/default/<projectName>`, and an extension mounted at
    `routes/default/<id>` reads a real, empty, readable directory while Liferay
    fills a different one beside it.

    The two are not interchangeable: the id drops the hyphens the directory
    keeps. Across `ldm-cx-samples`, all 16 differ.

    The configuration key is also a fallback source, because it is suffixed
    with the same name -- `...HeadlessServerConfiguration~ecopulse-headless-auth`.
    """
    try:
        data = json.loads(content)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    prefix = "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~"
    suffix_name = None
    for key, val in data.items():
        if isinstance(val, dict):
            # `projectName` is authoritative -- it is the value Liferay itself
            # resolves the directory from. `projectId` is deliberately NOT a
            # fallback: it is the id, which is the wrong string.
            name = val.get("ext.lxc.liferay.com.projectName") or val.get("projectName")
            if name:
                return str(name).strip()
        if suffix_name is None and key.startswith(prefix):
            suffix_name = key[len(prefix) :]
    return suffix_name


def _parse_lcp_json(self, content, context_name=None):
    info: dict[str, Any] = {
        "id": None,
        "kind": None,
        "deploy": True,  # Default to True if not specified
        "cpu": 1,
        "memory": 512,
        "ports": [],
        "loadBalancer": None,
        "readinessProbe": None,
        "livenessProbe": None,
        "oauth_erc": None,
        "project_name": None,  # LDM-#1944
        "env": {},
        "has_load_balancer": False,
    }
    try:
        data = json.loads(content)

        # Proactive Validation
        # Create a temporary file to use the validator (which expects a path)
        import tempfile
        from pathlib import Path

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tf:
            tf.write(content)
            tf_path = Path(tf.name)

        try:
            status, ok, errors = self.manager.diagnostics.validate_lcp_json(tf_path)
            if not ok or ok == "warn":
                header = "LCP.json Issue"
                if context_name:
                    header = f"LCP.json Issue ({context_name})"
                UI.warning(f"{header}: {status}")
                if errors:
                    for err in errors:
                        UI.raw(f"  {UI.YELLOW}⚠{UI.COLOR_OFF} {err}")
        finally:
            if tf_path.exists():
                tf_path.unlink()

        info["id"] = data.get("id")
        if data.get("kind"):
            info["kind"] = data["kind"].capitalize()
        for k in [
            "cpu",
            "memory",
            "ports",
            "deploy",
            "loadBalancer",
            "readinessProbe",
            "livenessProbe",
        ]:
            if k in data:
                info[k] = data[k]
        info["has_load_balancer"] = "loadBalancer" in data or any(
            p.get("external") for p in cast(list[dict[str, Any]], info.get("ports", []))
        )
        env = data.get("env", {})
        info["env"] = env
        if "LIFERAY_BATCH_OAUTH_APP_ERC" in env:
            info["oauth_erc"] = env["LIFERAY_BATCH_OAUTH_APP_ERC"]
    except Exception:
        pass
    return info


def _merge_metadata_info(self, info, new_info):
    for k in info:
        if new_info.get(k) is not None:
            if k == "has_load_balancer":
                info[k] = info[k] or new_info[k]
            elif k == "ports" and new_info[k]:
                cast(list, info[k]).extend(new_info[k])
            elif k == "loadBalancer" and new_info[k]:
                if info[k] is None:
                    info[k] = {}
                cast(dict, info[k]).update(new_info[k])
            else:
                info[k] = new_info[k]
    if new_info.get("env"):
        cast(dict, info["env"]).update(new_info["env"])


def _scan_extension_zip_metadata(self, zip_ref, info):
    for f in zip_ref.namelist():
        name = Path(f).name
        if name in ["client-extension.yaml", "client-extension.yml"]:
            _merge_metadata_info(
                self,
                info,
                _parse_client_extension_yaml(self, zip_ref.read(f).decode("utf-8")),
            )
        elif name == "LCP.json":
            _merge_metadata_info(
                self,
                info,
                _parse_lcp_json(
                    self, zip_ref.read(f).decode("utf-8"), info.get("contextName")
                ),
            )
        elif name == "client-extension-config.json" or f.endswith(
            ".client-extension-config.json"
        ):
            content = zip_ref.read(f).decode("utf-8")
            erc = _parse_client_extension_config_json(self, content)
            if erc:
                info["oauth_erc"] = erc
            # LDM-#1944: same in the deployed-zip path as in the folder scan.
            project_name = parse_cx_project_name(content)
            if project_name:
                info["project_name"] = project_name


def _scan_extension_folder_metadata(self, folder_path, info):
    yaml_file = next(folder_path.glob("client-extension.y*ml"), None)
    if yaml_file:
        _merge_metadata_info(
            self, info, _parse_client_extension_yaml(self, yaml_file.read_text())
        )
    lcp_file = folder_path / "LCP.json"
    if lcp_file.exists():
        _merge_metadata_info(
            self,
            info,
            _parse_lcp_json(self, lcp_file.read_text(), info.get("contextName")),
        )
    cfg_file = next(folder_path.glob("*client-extension-config.json"), None)
    if cfg_file:
        content = cfg_file.read_text()
        erc = _parse_client_extension_config_json(self, content)
        if erc:
            info["oauth_erc"] = erc
        # LDM-#1944: the name Liferay publishes the routes tree under. Not the
        # LCP.json id -- see parse_cx_project_name.
        project_name = parse_cx_project_name(content)
        if project_name:
            info["project_name"] = project_name


def _scan_extension_metadata(self, folder_path=None, zip_ref=None):
    info: dict[str, Any] = {
        "id": None,
        "type": None,
        "kind": None,
        "deploy": True,
        "cpu": 1,
        "memory": 512,
        "ports": [],
        "loadBalancer": None,
        "readinessProbe": None,
        "livenessProbe": None,
        "oauth_erc": None,
        "project_name": None,  # LDM-#1944
        "env": {},
        "has_load_balancer": False,
    }

    if zip_ref:
        _scan_extension_zip_metadata(self, zip_ref, info)
    elif folder_path:
        _scan_extension_folder_metadata(self, folder_path, info)
    return info


def _resolve_and_persist_cx_port(self, ext_info, ext_id, meta, root_dir):
    load_balancer = ext_info.get("loadBalancer") or {}
    default_port = next(
        (p.get("port") for p in ext_info.get("ports", []) if isinstance(p, dict)),
        load_balancer.get("targetPort", 8080),
    )
    try:
        default_port = int(default_port)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        default_port = 8080

    # LDM-#1987: the caller needs this value, and reading it back out of `meta`
    # does not work. `scan_client_extensions` resolved its OWN copy of the meta
    # from disk, so the dict mutated here is not the dict the composer holds --
    # see the docstring there. Returning it removes the shared-dict assumption
    # rather than trying to satisfy it.
    meta_port_key = f"port_{ext_id}"

    # LDM-#2123: a persisted port is sticky, which is right -- the extension's
    # own container holds it while the project runs, and re-resolving on mere
    # unavailability would move the port on every `ldm run`.
    #
    # It is wrong for exactly one case. Windows reserved ranges MOVE when the
    # host or WinNAT restarts, so a port chosen and stored on a day it was free
    # can be inside a reservation the next day. Nothing can bind it then, and
    # because the stored value was never re-examined the project failed at
    # `docker compose up` on every subsequent run with no way out but editing
    # meta by hand.
    #
    # `port_is_reserved` answers the narrow question and not the broad one: a
    # busy port is left alone, only an outright refusal clears the entry.
    persisted_port = meta.get(meta_port_key)
    # The wildcard address, for the reason given on `find_available_port`:
    # Docker publishes on 0.0.0.0, so that is the bind whose answer matters.
    if persisted_port is not None and self.manager.port_is_reserved("", persisted_port):
        UI.warning(
            f"Host port {persisted_port} for client extension '{ext_id}' is "
            "now inside a range the OS has reserved, so Docker cannot bind "
            "it. Choosing another."
        )
        del meta[meta_port_key]

    if meta_port_key not in meta:
        # LDM-#1969: exclude the ports already assigned to OTHER extensions in
        # this project, or two of them get the same one.
        #
        # `find_available_port` asks whether a port is free ON THE HOST RIGHT
        # NOW. During a first run neither extension's container exists yet, so
        # both probes return the same free port, both are persisted, and the
        # collision only appears when the second container tries to bind:
        #
        #     Bind for 0.0.0.0:28080 failed: port is already allocated
        #
        # `meta` accumulates each `port_<ext_id>` as it is resolved and is
        # shared across the scan loop, so it already holds everything assigned
        # so far -- including on a re-run, where previously-persisted ports
        # must also be avoided.
        #
        # This mirrors what `handlers/infra.py` already does for the proxy
        # ports, which maintains an `allocated_ports` list and passes it as
        # `exclude`. The client-extension path never adopted the pattern.
        taken = []
        for key, value in meta.items():
            if key == meta_port_key or not key.startswith("port_"):
                continue
            try:
                taken.append(int(value))
            except (ValueError, TypeError):
                # A malformed entry is not worth failing a run over; it simply
                # cannot be excluded.
                continue

        resolved_port = self.manager.find_available_port(
            "127.0.0.1", default_port, exclude=taken
        )
        meta[meta_port_key] = str(resolved_port)
        self.manager.write_meta(root_dir, meta)

    return meta.get(meta_port_key)


def _process_built_cx_zips(  # noqa: C901
    self,
    ce_build_dir,
    ce_source_truth,
    osgi_cx_dir,
    root_dir,
    host_name,
    meta,
    extensions,
):
    import os

    from ldm_core.utils import UI

    if not ce_build_dir or not ce_build_dir.exists():
        return

    for item in [i for i in ce_build_dir.iterdir() if i.suffix.lower() == ".zip"]:
        try:
            target_folder = ce_source_truth / item.stem
            root_zip_copy = ce_source_truth / item.name

            is_same = False
            try:
                if item.resolve() == root_zip_copy.resolve() or os.path.samefile(
                    item, root_zip_copy
                ):
                    is_same = True
            except Exception:
                pass

            if not is_same:
                safe_copy(item, root_zip_copy)

            with zipfile.ZipFile(root_zip_copy, "r") as zip_ref:
                ext_info = _scan_extension_metadata(self, zip_ref=zip_ref)
                namelist = zip_ref.namelist()

                if ext_info["type"] or any(
                    Path(f).name in ["client-extension.yaml", "LCP.json"]
                    for f in namelist
                ):
                    # LDM-#2534: the shared rule, not a copy of it.
                    is_service = zip_cx_is_service(zip_ref)

                    if is_service:
                        if target_folder.exists():
                            self.manager.safe_rmtree(target_folder)
                        target_folder.mkdir(parents=True)
                        from ldm_core.utils import safe_extract

                        safe_extract(zip_ref, target_folder)

                    dest_zip = osgi_cx_dir / item.name
                    is_same_dest = False
                    try:
                        if (
                            root_zip_copy.resolve() == dest_zip.resolve()
                            or os.path.samefile(root_zip_copy, dest_zip)
                        ):
                            is_same_dest = True
                    except Exception:
                        pass

                    if not is_same_dest:
                        if dest_zip.exists():
                            os.remove(dest_zip)
                        safe_copy(root_zip_copy, dest_zip)

                    ext_id = ext_info.get("id") or item.stem
                    host_port = None
                    if is_service:
                        host_port = _resolve_and_persist_cx_port(
                            self, ext_info, ext_id, meta, root_dir
                        )

                    if host_name:
                        self._rewrite_oauth_urls_in_zip(
                            dest_zip,
                            host_name,
                            item.stem.lower().replace("_", "-"),
                            root_dir,
                            ext_id=ext_id,
                            service_host=_service_host(
                                meta, root_dir, ext_id, ext_info, is_service
                            ),
                        )

                    extensions.append(
                        {
                            "name": item.stem.lower().replace("_", "-"),
                            "id": ext_info.get("id") or item.stem,
                            "path": target_folder,
                            "is_service": is_service,
                            # LDM-#1987: the host port travels WITH the
                            # extension, not through a meta dict the composer
                            # does not share.
                            "host_port": host_port,
                            "port": next(
                                (
                                    p.get("port")
                                    for p in ext_info.get("ports", [])
                                    if p.get("external")
                                ),
                                80,
                            ),
                            **ext_info,
                        }
                    )
        except Exception as e:
            UI.error(f"Failed to process {item.name}: {e}")


def _service_host(meta, root_dir, ext_id, ext_info, is_service):
    """Where Liferay reaches this extension, or None if it runs no container.

    LDM-#2601: only a microservice has a container on ``liferay-net`` to call.
    """
    if not is_service:
        return None
    from ldm_core.handlers.composer import ComposerService

    return ComposerService.extension_service_host(meta, root_dir, ext_id, ext_info)


def _process_existing_cx_folders(
    self, ce_source_truth, osgi_cx_dir, root_dir, host_name, meta, extensions, found_ids
):
    for item in [
        i
        for i in ce_source_truth.iterdir()
        if i.is_dir() and not i.name.startswith(".")
    ]:
        ext_info = _scan_extension_metadata(self, folder_path=item)
        if ext_info["type"] or (item / "LCP.json").exists():
            found_ids.add(item.name)
            # LDM-#2534: the shared rule, not a copy of it.
            is_service = folder_cx_is_service(item)
            port = next(
                (p.get("port") for p in ext_info.get("ports", []) if p.get("external")),
                80,
            )
            entry = {
                "id": ext_info.get("id") or item.name,
                "name": item.name.lower().replace("_", "-"),
                "port": port,
                "path": item,
                "is_service": is_service,
                **ext_info,
            }
            ext_id = ext_info.get("id") or item.name
            if is_service:
                entry["host_port"] = _resolve_and_persist_cx_port(
                    self, ext_info, ext_id, meta, root_dir
                )

            if host_name:
                dest_zip = osgi_cx_dir / f"{item.name}.zip"
                if not dest_zip.exists():
                    alt_name = item.name.replace("-", "_")
                    if (osgi_cx_dir / f"{alt_name}.zip").exists():
                        dest_zip = osgi_cx_dir / f"{alt_name}.zip"
                    elif (osgi_cx_dir / f"{item.name.replace('_', '-')}.zip").exists():
                        dest_zip = osgi_cx_dir / f"{item.name.replace('_', '-')}.zip"

                if dest_zip.exists():
                    self._rewrite_oauth_urls_in_zip(
                        dest_zip,
                        host_name,
                        item.name.lower().replace("_", "-"),
                        root_dir,
                        ext_id=ext_id,
                        service_host=_service_host(
                            meta, root_dir, ext_id, ext_info, is_service
                        ),
                    )

            existing = next((e for e in extensions if e["id"] == entry["id"]), None)
            if existing:
                existing.update(entry)
            else:
                extensions.append(entry)


def scan_client_extensions(self, root_dir, osgi_cx_dir, ce_build_dir, host_name=None):
    extensions: list[dict[str, Any]] = []
    if not root_dir.exists():
        return extensions
    meta = self.manager.read_meta(root_dir) or {}

    ce_source_truth = root_dir / "client-extensions"
    ce_source_truth.mkdir(parents=True, exist_ok=True)
    osgi_cx_dir.mkdir(parents=True, exist_ok=True)

    found_ids: set[str] = set()

    _process_built_cx_zips(
        self,
        ce_build_dir,
        ce_source_truth,
        osgi_cx_dir,
        root_dir,
        host_name,
        meta,
        extensions,
    )
    _process_existing_cx_folders(
        self,
        ce_source_truth,
        osgi_cx_dir,
        root_dir,
        host_name,
        meta,
        extensions,
        found_ids,
    )

    return extensions


def scan_standalone_services(self, root_path):
    services: list[dict[str, Any]] = []
    services_dir = root_path / "services"
    if not services_dir.exists():
        return services
    for item in [
        i for i in services_dir.iterdir() if i.is_dir() and not i.name.startswith(".")
    ]:
        if (item / "LCP.json").exists() and (item / "Dockerfile").exists():
            ext_info = _scan_extension_metadata(self, folder_path=item)
            port = next(
                (p.get("port") for p in ext_info.get("ports", []) if p.get("external")),
                80,
            )
            services.append(
                {
                    "id": ext_info.get("id") or item.name,
                    "name": item.name.lower().replace("_", "-"),
                    "path": item,
                    "port": port,
                    "is_standalone": True,
                    **ext_info,
                }
            )
    return services


def _announce_withheld(withheld):
    """Names variables that matched a forwarding rule but were withheld.

    A dropped variable used to be indistinguishable from one that was never
    set, which is how LDM-#1903 cost an external team days: they exported
    `COM_LIFERAY_LXC_DXP_*` because the documentation listed the prefix as
    automatic passthrough, and nothing said the `_DXP_` subset was excluded.

    Names only, never values -- the point of withholding a credential is not
    served by printing it.
    """
    if not withheld:
        return
    from ldm_core.ui import UI

    names = sorted(withheld)
    UI.detail(f"Withheld from container environment (blacklisted): {', '.join(names)}")
    UI.detail(
        "  If one of these is needed, add its negation to the project's "
        "env-blacklist.txt:"
    )
    # The exact line, not a placeholder. LDM-#1910 blocks credential shapes on
    # every route, so the users most likely to see this are the ones whose
    # working setup just stopped -- notably anyone supplying an OAuth2 client
    # extension's secret by environment because LDM never populates the routes
    # that should carry it (LDM-#1911). Making them derive the syntax from an
    # example is friction at exactly the wrong moment.
    for name in names:
        UI.detail(f"    !{name}")


def get_host_passthrough_env(self, paths=None, target_id=None):
    blacklist = _get_effective_blacklist(self, paths)
    withheld: set[str] = set()

    # 1. Global Strip-Forwarding (LDM_VAR=xxx -> VAR=xxx in ALL containers)
    global_pool = {}
    for k, v in os.environ.items():
        if not k.upper().startswith("LDM_"):
            continue
        if is_env_var_blacklisted(k, blacklist):
            withheld.add(k)
            continue
        global_pool[k[4:]] = v

    # 2. Passthrough Prefixes (Preserve prefix, forward to ALL containers)
    # Default set covers Liferay Cloud and common AI providers
    passthrough_prefixes = [
        "LXC_",
        "COM_LIFERAY_LXC_",
        "OPENAI_",
        "GEMINI_",
        "ANTHROPIC_",
        "MISTRAL_",
    ]
    # Allow user to extend this list via host environment
    extra_prefixes = os.environ.get("LDM_FORWARD_PREFIXES")
    if extra_prefixes:
        passthrough_prefixes.extend(
            [p.strip() for p in extra_prefixes.split(",") if p.strip()]
        )

    for k, v in os.environ.items():
        if not any(k.upper().startswith(p.upper()) for p in passthrough_prefixes):
            continue
        if is_env_var_blacklisted(k, blacklist):
            withheld.add(k)
            continue
        global_pool[k] = v

    _announce_withheld(withheld)

    if not target_id:
        # Multi-service request (used for initialcompose generation)
        res = [f"{k}={v}" for k, v in global_pool.items()]
        exts = self.scan_client_extensions(paths["root"], paths["cx"], paths["ce_dir"])
        services = self.scan_standalone_services(paths["root"])

        # Add un-stripped service/liferay vars to the comprehensive list
        for k, v in os.environ.items():
            if is_env_var_blacklisted(k, blacklist):
                continue
            if k.upper().startswith("LIFERAY_") or any(
                k.upper().startswith(e["id"].upper().replace("-", "_") + "_")
                for e in exts + services
            ):
                res.append(f"{k}={v}")
        return sorted(set(res))

    # Targeted service request: [SERVICE_ID]_VAR=xxx -> VAR=xxx
    targeted = get_service_targeted_env(self, target_id, blacklist=blacklist)
    return [f"{k}={v}" for k, v in {**global_pool, **targeted}.items()]


def service_env_prefix(target_id):
    """The host-variable prefix that targets one service (LDM-#1903).

    ``my-ext`` -> ``MY_EXT_``. Shared with ``ldm config env -s``'s refusal
    (LDM-#2384), which names this route by example and must spell the prefix
    exactly as the resolver below will match it.
    """
    return target_id.upper().replace("-", "_") + "_"


def get_service_targeted_env(self, target_id, paths=None, blacklist=None):
    """Host variables explicitly addressed to one service (LDM-#1903).

    ``SERVICEID_FOO=bar`` in the host environment becomes ``FOO=bar`` inside
    that service's container -- section 4 of ``docs/reference/configuration.md``.
    The Liferay container is the exception and keeps the full name, because its
    own settings are already ``LIFERAY_``-prefixed.

    Split out of ``get_host_passthrough_env`` so the composer can inject
    **only** these, without the global passthrough pool that function also
    returns. That distinction is the whole point: a targeted variable is an
    explicit act naming one service, so delivering it surprises nobody. The
    global pool is implicit, and quietly starting to inject it into every
    client-extension container of every existing project would be a behaviour
    change nobody asked for -- see the PR for why that half was left alone.

    The blacklist still applies. Note it excludes ``COM_LIFERAY_LXC_DXP_*``
    and ``LIFERAY_ROUTES_*`` as LDM-managed, so those cannot be forwarded by
    any route, targeted or not.

    LDM-#1954: that last sentence was false for four releases. The blacklist
    was tested against the host spelling while the container received the
    *stripped* name, and the two differ by the service prefix for every target
    but Liferay -- so a pattern anchored at the START of the name never
    matched. ``SERVICEID_LIFERAY_ROUTES_CLIENT_EXTENSION`` sailed past
    ``LIFERAY_ROUTES_*`` and arrived as ``LIFERAY_ROUTES_CLIENT_EXTENSION``,
    repointing a tree LDM manages. Suffix patterns (``*_API_KEY``,
    ``*_OAUTH2_*_CLIENT_SECRET``) were never affected, because a prefix does
    not disturb a suffix match -- which is why the credential half of
    LDM-#1910 held and this went unnoticed. The branch itself was unreachable
    until LDM-#1903 made it callable.
    """
    if blacklist is None:
        blacklist = _get_effective_blacklist(self, paths)
    prefix = service_env_prefix(target_id)
    keeps_full_name = target_id.lower() == "liferay"

    delivered = {}
    for key, value in os.environ.items():
        if not key.upper().startswith(prefix):
            continue
        # Test the name the container will actually RECEIVE. The host spelling
        # is tested too, so a blacklist entry written against either form
        # still bites; checking only one is exactly how LDM-#1954 happened.
        name = key if keeps_full_name else key[len(prefix) :]
        if is_env_var_blacklisted(key, blacklist) or is_env_var_blacklisted(
            name, blacklist
        ):
            continue
        delivered[name] = value
    return delivered
