import contextlib
import json
import os
import platform
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from ldm_core import common_assets
from ldm_core.common_assets import REQUIRED_CONFIG_KEYS
from ldm_core.constants import (
    PORTAL_EXT_USER_SECTION_MARKERS,
    PROJECT_META_FILE,
    SCRIPT_DIR,
)
from ldm_core.defaults import CONVENTION_DEFAULTS, STATE_BEARING_DEFAULTS
from ldm_core.ui import UI
from ldm_core.utils import (
    atomic_copy,
    get_actual_home,
    global_common_dir,
    is_continuation_line,
    is_credential_shaped,
    is_local_host,
    run_command,
    safe_write_text,
)


def split_portal_ext_user_section(content):
    """Split portal-ext text at its user-section marker (LDM-#2730).

    Returns `(head, user_section)`. `user_section` starts at the first line
    that is one of `PORTAL_EXT_USER_SECTION_MARKERS` and is the original text,
    character for character, so it can be written back unchanged. Without a
    marker it is "" and `head` is the whole content.
    """
    offset = 0
    for line in content.splitlines(keepends=True):
        if line.strip() in PORTAL_EXT_USER_SECTION_MARKERS:
            return content[:offset], content[offset:]
        offset += len(line)
    return content, ""


def _join_head_and_user_section(head_lines, original_head, user_section):
    """Reassemble a rewritten head with the untouched user section.

    The head is normalised the way LDM always wrote the whole file. A blank
    line the original left before the marker is kept, so a run is a fixed
    point and the marker does not creep up against LDM's last key.
    """
    head = "\n".join(head_lines).strip()
    if not head:
        return user_section
    original_lines = original_head.splitlines()
    gap = "\n" if original_lines and not original_lines[-1].strip() else ""
    return head + "\n" + gap + user_section


def _match_meta_type(current, target):
    """Writes the reverted value in the type the project already used.

    LDM-#1854. `CONVENTION_DEFAULTS` stores scalars as strings, but the run
    pipeline writes some of them into `meta` as their natural type -- a real
    project's meta carries `"port": 8080`, an int. Reverting with the raw
    convention value would quietly change the type as well as the value, which
    is a difference no caller asked for and none would expect to find.
    """
    if isinstance(current, bool) or not isinstance(current, int):
        return target
    text = str(target)
    return int(text) if text.lstrip("-").isdigit() else target


def classify_common_properties(common_dirs):
    """Returns `(global_ext, local_ext)`: the layer 3 and 4 portal-ext.properties.

    LDM-#2451. A folder is layer 3 (global) only when it IS the global common
    folder, `<LDM_HOME>/.ldm/common`; every other folder -- a workspace
    `common/` or `LDM_COMMON_DIR` -- is layer 4 (local). This used to test the
    resolved path for the substrings `.ldm`, `home` and `global`, so on Linux,
    where every user path is under `/home/`, a workspace `common/` landed in
    layer 3 and silently overwrote `~/.ldm/common/portal-ext.properties`.

    Both sides are resolved, because a symlinked home (macOS `/var` ->
    `/private/var`) would otherwise compare unequal to itself.
    """
    global_dir = global_common_dir().resolve()
    global_ext, local_ext = None, None
    for cd in common_dirs or []:
        cd_ext = cd / "portal-ext.properties"
        if not cd_ext.exists():
            continue
        is_global = Path(cd).resolve() == global_dir
        previous = global_ext if is_global else local_ext
        if previous is not None and previous.resolve() != cd_ext.resolve():
            UI.warning(
                f"Two common folders map to the same properties layer "
                f"({'global' if is_global else 'local'}): {previous} and "
                f"{cd_ext}. Only {cd_ext} is used."
            )
        if is_global:
            global_ext = cd_ext
        else:
            local_ext = cd_ext
    return global_ext, local_ext


class ConfigService:
    """Service for configuration management (env, logging, browser)."""

    def __init__(self, manager):
        self.manager = manager

    def get_global_config(self):
        """Helper to load global LDM configuration from ~/.ldmrc."""
        from ldm_core.utils import get_actual_home, load_global_config_safe

        config_path = get_actual_home() / ".ldmrc"
        return load_global_config_safe(config_path)

    def get_ngrok_auth_token(self):
        """Retrieves the NGROK_AUTHTOKEN from env vars or global config."""
        token = os.environ.get("NGROK_AUTHTOKEN")
        if token:
            return token
        config = self.get_global_config()
        return config.get("ngrok_authtoken")

    def set_global_config(self, key, value):
        """Saves a key-value pair to the global config (~/.ldmrc)."""
        from ldm_core.utils import get_actual_home, save_global_config_safe

        config = self.get_global_config()
        config[key] = value
        config_path = get_actual_home() / ".ldmrc"
        save_global_config_safe(config_path, config)

    def set_ngrok_auth_token(self, token):
        """Saves the NGROK_AUTHTOKEN to global config."""
        self.set_global_config("ngrok_authtoken", token)

    def _get_properties(self, content):
        """Robustly extracts properties from a string, handling multi-line values."""
        props: dict[str, str] = {}
        if not content:
            return props

        lines = content.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()

            # Skip comments and empty lines when looking for a new key
            if not stripped or stripped.startswith(("#", "!")):
                i += 1
                continue

            if "=" in line:
                key, val = line.split("=", 1)
                key = key.strip()
                full_val = [val]

                # If the line ends in a backslash, it's a continuation.
                # We must consume the next line(s) regardless of their content
                # until we find a line that DOES NOT end a continuation from the previous.
                temp_val = val
                while is_continuation_line(temp_val) and i + 1 < len(lines):
                    i += 1
                    temp_val = lines[i]
                    full_val.append(temp_val)

                props[key] = "\n".join(full_val).strip()

            i += 1

        return props

    def _get_properties_with_metadata(self, content):
        """Robustly extracts properties and their metadata (like !important) from a string.
        Returns a tuple: (properties_dict, important_keys_set)
        """
        props: dict[str, str] = {}
        important_keys: set[str] = set()
        if not content:
            return props, important_keys

        lines = content.splitlines()
        i = 0
        last_comment_was_important = False

        while i < len(lines):
            line = lines[i]
            stripped = line.strip()

            if not stripped:
                i += 1
                continue

            if stripped.startswith(("#", "!")):
                comment_text = stripped[1:].strip().lower()
                if comment_text == "!important" or comment_text.startswith(
                    "!important"
                ):
                    last_comment_was_important = True
                else:
                    last_comment_was_important = False
                i += 1
                continue

            if "=" in line:
                key, val = line.split("=", 1)
                key = key.strip()
                full_val = [val]

                is_important = last_comment_was_important
                # Reset comment state
                last_comment_was_important = False

                # Handle continuation lines
                temp_val = val
                while is_continuation_line(temp_val) and i + 1 < len(lines):
                    i += 1
                    temp_val = lines[i]
                    full_val.append(temp_val)

                # Check if the last line has an inline comment with !important
                last_line_stripped = temp_val.strip()
                if " #" in last_line_stripped:
                    parts = last_line_stripped.split(" #", 1)
                    inline_comment = parts[1].strip().lower()
                    if inline_comment == "!important" or inline_comment.startswith(
                        "!important"
                    ):
                        is_important = True
                        # Strip inline comment from value representation
                        idx = full_val[-1].rfind(" #")
                        full_val[-1] = full_val[-1][:idx]

                value = "\n".join(full_val).strip()
                props[key] = value
                if is_important:
                    important_keys.add(key)
            else:
                last_comment_was_important = False

            i += 1

        return props, important_keys

    def validate_properties(  # noqa: C901, PLR0912, PLR0915
        self, paths, properties_dict, project_meta, is_dry_run=False
    ):
        """Statically verifies properties for quotes, JDBC structure, database compatibility, and mount paths."""
        errors = []
        project_meta = project_meta or {}

        # 1. Unclosed quotes check
        for k, v in properties_dict.items():
            if not isinstance(v, str):
                continue
            if v.startswith(('"', "'")):
                quote_char = v[0]
                if len(v) < 2 or not v.endswith(quote_char):
                    errors.append(f"Property '{k}' has an unclosed quote: {v}")

        # 2. Malformed JDBC URLs check
        jdbc_url = properties_dict.get("jdbc.default.url")
        if jdbc_url:
            if not jdbc_url.startswith("jdbc:"):
                errors.append(
                    f"Property 'jdbc.default.url' is malformed (must start with 'jdbc:'): {jdbc_url}"
                )
            else:
                parts = jdbc_url.split(":", 2)
                if len(parts) >= 2:
                    subprotocol = parts[1]
                    if subprotocol in ["postgresql", "mysql", "mariadb"]:
                        if "//" not in jdbc_url:
                            errors.append(
                                f"Property 'jdbc.default.url' coordinates are malformed (missing '//'): {jdbc_url}"
                            )
                        if jdbc_url.count("[") != jdbc_url.count("]"):
                            errors.append(
                                f"Property 'jdbc.default.url' has mismatched bracket symbols: {jdbc_url}"
                            )
                        if jdbc_url.count("{") != jdbc_url.count("}"):
                            errors.append(
                                f"Property 'jdbc.default.url' has mismatched braces symbols: {jdbc_url}"
                            )

        # 3. Conflicting Database Configuration check
        driver_class = properties_dict.get("jdbc.default.driverClassName")
        db_type = project_meta.get("db_type")

        if db_type:
            db_type_lower = db_type.lower()
            if db_type_lower == "hypersonic":
                if driver_class and not any(
                    x in driver_class.lower() for x in ["hsqldb", "hypersonic"]
                ):
                    errors.append(
                        f"Database conflict: project is configured for Hypersonic in meta.json, "
                        f"but portal-ext.properties driver class is '{driver_class}'"
                    )
                if jdbc_url and "hsqldb" not in jdbc_url.lower():
                    errors.append(
                        f"Database conflict: project is configured for Hypersonic in meta.json, "
                        f"but portal-ext.properties jdbc.default.url is '{jdbc_url}'"
                    )
            elif db_type_lower == "postgresql":
                if driver_class and "postgresql" not in driver_class.lower():
                    errors.append(
                        f"Database conflict: project is configured for PostgreSQL in meta.json, "
                        f"but portal-ext.properties driver class is '{driver_class}'"
                    )
                if jdbc_url and "postgresql" not in jdbc_url.lower():
                    errors.append(
                        f"Database conflict: project is configured for PostgreSQL in meta.json, "
                        f"but portal-ext.properties jdbc.default.url is '{jdbc_url}'"
                    )
            elif db_type_lower in ["mysql", "mariadb"]:
                if driver_class and not any(
                    x in driver_class.lower() for x in ["mysql", "mariadb"]
                ):
                    errors.append(
                        f"Database conflict: project is configured for {db_type} in meta.json, "
                        f"but portal-ext.properties driver class is '{driver_class}'"
                    )
                if jdbc_url and not any(
                    x in jdbc_url.lower() for x in ["mysql", "mariadb"]
                ):
                    errors.append(
                        f"Database conflict: project is configured for {db_type} in meta.json, "
                        f"but portal-ext.properties jdbc.default.url is '{jdbc_url}'"
                    )

        # Internal consistency check within properties
        if driver_class and jdbc_url:
            dc_lower = driver_class.lower()
            ju_lower = jdbc_url.lower()
            if "postgresql" in dc_lower and "postgresql" not in ju_lower:
                errors.append(
                    f"Driver-URL mismatch: driver is PostgreSQL ('{driver_class}') "
                    f"but jdbc.default.url is '{jdbc_url}'"
                )
            elif any(x in dc_lower for x in ["mysql", "mariadb"]) and not any(
                x in ju_lower for x in ["mysql", "mariadb"]
            ):
                errors.append(
                    f"Driver-URL mismatch: driver is MySQL/MariaDB ('{driver_class}') "
                    f"but jdbc.default.url is '{jdbc_url}'"
                )
            elif "hsqldb" in dc_lower and "hsqldb" not in ju_lower:
                errors.append(
                    f"Driver-URL mismatch: driver is HSQLDB ('{driver_class}') "
                    f"but jdbc.default.url is '{jdbc_url}'"
                )

        # 4. Missing Mount Paths check
        # LDM-#1134: "logs" and "routes" were missing from this list, so
        # they never got proactively created locally -- meaning they
        # didn't exist yet when sync_project_to_target() rsyncs the
        # project tree to a remote --node target (rsync only copies what
        # exists on the source), and Docker then auto-created them fresh
        # on the remote engine as root-owned when the container first
        # bind-mounted them, causing permission errors distinct from
        # (but related to) the ones #1117 already fixed for named volumes.
        mount_dirs = [
            ("deploy", paths.get("deploy")),
            ("files", paths.get("files")),
            ("configs", paths.get("configs")),
            ("modules", paths.get("modules")),
            ("cx", paths.get("cx")),
            ("scripts", paths.get("scripts")),
            ("log4j", paths.get("log4j")),
            ("portal_log4j", paths.get("portal_log4j")),
            ("logs", paths.get("logs")),
            ("routes", paths.get("routes")),
        ]

        for name, path in mount_dirs:
            if not path:
                continue
            if not path.exists():
                if is_dry_run:
                    UI.warning(f"Mount directory '{name}' is missing at: {path}")
                else:
                    try:
                        path.mkdir(parents=True, exist_ok=True)
                        UI.detail(f"Created missing mount directory: {path}")
                    except Exception as e:
                        UI.warning(
                            f"Could not create missing mount directory '{name}' at {path}: {e}"
                        )

        if errors:
            for err in errors:
                UI.error(err)
            UI.die(
                "Config Integrity check failed: properties validation errors detected."
            )

    def update_portal_ext(self, paths, updates, important_keys=None):  # noqa: C901, PLR0912, PLR0915
        """Updates or adds properties in portal-ext.properties, handling multi-line values.

        LDM-#2730: when the file has a user-section marker
        (`PORTAL_EXT_USER_SECTION_MARKERS`), everything from the marker down
        is written back unchanged, a key that section sets is never written
        anywhere (any copy LDM left above the marker is removed, so each key
        appears once), and new keys go above the marker.

        Returns `{key: (ldm_value, user_value)}` for the keys LDM wanted to
        set to a different value but left to the user section, so a caller
        that knows the value matters (SSL, sharing) can say so.
        """
        kept_for_user: dict[str, tuple[str, str]] = {}
        if not updates:
            return kept_for_user

        if isinstance(paths, dict):
            pe_path = paths["files"] / "portal-ext.properties"
        else:
            pe_path = Path(paths)
            if pe_path.is_dir():
                pe_path = pe_path / "portal-ext.properties"

        # LDM-#2287: utf-8-sig -- a BOM would otherwise fuse onto the first
        # property's name and silently lose it.
        content = pe_path.read_text(encoding="utf-8-sig") if pe_path.exists() else ""
        head, user_section = split_portal_ext_user_section(content)
        drop_from_head: set[str] = set()
        if user_section:
            user_props = self._get_properties(user_section)
            for k, v in updates.items():
                if k in user_props:
                    drop_from_head.add(k)
                    if str(v) != user_props[k]:
                        kept_for_user[k] = (str(v), user_props[k])
            updates = {k: v for k, v in updates.items() if k not in user_props}
            head_props = self._get_properties(head)
            if not updates and not (drop_from_head & set(head_props)):
                return kept_for_user
            content = head
        props = self._get_properties(content)

        # Update the properties dictionary
        for k, v in updates.items():
            props[k] = v
        for k in drop_from_head:
            props.pop(k, None)

        # Re-generate the entire file content to ensure clean structure
        # We try to preserve the order of the original file if possible
        new_lines = []
        original_keys_found = set()

        if content:
            lines = content.splitlines()
            i = 0
            while i < len(lines):
                line = lines[i]
                stripped = line.strip()

                # Clean up existing preceding !important comments if the key is in updates
                if stripped.startswith(("#", "!")):
                    comment_text = stripped[1:].strip().lower()
                    if comment_text == "!important" or comment_text.startswith(
                        "!important"
                    ):
                        # Peek ahead to see if the next property is being updated
                        next_i = i + 1
                        while next_i < len(lines) and lines[next_i].strip().startswith(
                            ("#", "!")
                        ):
                            next_i += 1
                        if next_i < len(lines) and "=" in lines[next_i]:
                            next_key = lines[next_i].split("=", 1)[0].strip()
                            if next_key in updates or next_key in drop_from_head:
                                # Skip this comment line, it will be regenerated or discarded
                                i += 1
                                continue
                    new_lines.append(line)
                    i += 1
                    continue

                if "=" in line:
                    key = line.split("=", 1)[0].strip()
                    if key in drop_from_head:
                        # LDM-#2730: the user section sets this key. A copy
                        # here too would make Liferay read the two as a list.
                        temp_val = line.split("=", 1)[1]
                        while is_continuation_line(temp_val) and i + 1 < len(lines):
                            i += 1
                            temp_val = lines[i]
                    elif key in props:
                        # Write preceding !important if key is important
                        if important_keys and key in important_keys:
                            new_lines.append("# !important")

                        # Replace the entire block
                        new_lines.append(f"{key}={props[key]}")
                        original_keys_found.add(key)

                        # Skip the original block's continuations
                        temp_val = line.split("=", 1)[1]
                        while is_continuation_line(temp_val) and i + 1 < len(lines):
                            i += 1
                            temp_val = lines[i]
                    else:
                        # Keep original property
                        new_lines.append(line)
                else:
                    # Not a property line and not a comment? Keep it just in case
                    new_lines.append(line)

                i += 1

        # Add any new keys that weren't in the original file
        for k, v in props.items():
            if k not in original_keys_found:
                if important_keys and k in important_keys:
                    new_lines.append("# !important")
                new_lines.append(f"{k}={v}")

        if user_section:
            safe_write_text(
                pe_path, _join_head_and_user_section(new_lines, head, user_section)
            )
            return kept_for_user

        safe_write_text(pe_path, "\n".join(new_lines).strip() + "\n")
        return kept_for_user

    def remove_portal_ext(self, paths, keys_to_remove):
        """Surgically removes specific properties from portal-ext.properties."""
        pe_path = paths["files"] / "portal-ext.properties"
        if not pe_path.exists():
            return

        from ldm_core.utils import safe_write_text

        # LDM-#2730: only above the user-section marker. The section below it
        # is the user's, and is written back unchanged.
        head, user_section = split_portal_ext_user_section(
            pe_path.read_text(encoding="utf-8-sig")
        )
        lines = head.splitlines()
        new_lines: list[str] = []
        i = 0

        while i < len(lines):
            line = lines[i]
            stripped = line.strip()

            if "=" in stripped and not stripped.startswith(("#", "!")):
                key = stripped.split("=", 1)[0].strip()
                if key in keys_to_remove:
                    # Skip the entire block
                    temp_val = stripped.split("=", 1)[1]
                    while is_continuation_line(temp_val) and i + 1 < len(lines):
                        i += 1
                        temp_val = lines[i]
                    i += 1
                    if new_lines and new_lines[-1].strip().lower() in (
                        "# !important",
                        "!important",
                    ):
                        new_lines.pop()
                    continue

            new_lines.append(line)
            i += 1

        if user_section:
            safe_write_text(
                pe_path, _join_head_and_user_section(new_lines, head, user_section)
            )
            return

        safe_write_text(pe_path, "\n".join(new_lines).strip() + "\n")

    def sync_logging(self, paths):
        """Injects custom logging levels into the project's portal-log4j-ext.xml."""
        target = paths["portal_log4j"] / "portal-log4j-ext.xml"

        # Always ensure the directory exists
        with contextlib.suppress(PermissionError, OSError):
            paths["portal_log4j"].mkdir(parents=True, exist_ok=True)

        # 1. Ensure we have a valid baseline XML structure with hot-reload enabled
        standard_template = '<?xml version="1.0"?>\n<Configuration strict="true" monitorInterval="5">\n\t<Loggers>\n\t</Loggers>\n</Configuration>\n'

        if not target.exists() or target.stat().st_size < 10:
            safe_write_text(target, standard_template)

        # 2. Inject custom levels if logging.json exists
        logging_file = paths["root"] / "logging.json"
        if not logging_file.exists():
            return

        try:
            log_data = json.loads(logging_file.read_text(encoding="utf-8"))
            if not log_data:
                return

            content = target.read_text(encoding="utf-8")
            # Safety check: If the file was corrupted, restore template
            if "<Loggers>" not in content:
                content = standard_template

            for _bundle, categories in log_data.items():
                for category, level in categories.items():
                    tag = f'<Logger name="{category}" level="{level}" />'
                    if category not in content:
                        content = content.replace(
                            "</Loggers>", f"\t\t{tag}\n\t</Loggers>"
                        )
                    else:
                        content = re.sub(
                            rf'<Logger name="{category}" level=".*?" />',
                            tag,
                            content,
                        )

            safe_write_text(target, content)
        except Exception as e:
            UI.error(f"Failed to sync logging: {e}")

    def generate_log_template(self, content):
        """Adds a standard header to a generated XML log configuration."""
        if "<Configuration" in content and "Loggers" not in content:
            # Add Loggers tag if missing
            if "</Configuration>" in content:
                content = content.replace(
                    "</Configuration>",
                    "\t<Loggers>\n\t</Loggers>\n</Configuration>",
                )

        return (
            f"<!-- Generated by LDM from template ({datetime.now().isoformat()}) -->\n"
            + content
        )

    def get_samples_root(self):
        """Locates or downloads the global samples directory."""
        from ldm_core.constants import VERSION

        # 1. Priority: Environment Variable (Development Override)
        env_path = os.environ.get("LDM_SAMPLES_PATH")
        if env_path:
            p = Path(env_path).resolve()
            if p.exists():
                return p

        # 2. Check Cache (~/.ldm/references/samples/vVERSION)
        home = get_actual_home()
        cache_base = home / ".ldm" / "references" / "samples"

        cache_versioned = cache_base / f"v{VERSION}"
        if cache_versioned.exists():
            self._refresh_samples_once(VERSION, cache_versioned)
            return cache_versioned

        # Backwards compatibility for older caches
        cache_base / "current"

        # 3. Check Local (Source Checkout)
        # We check relative to SCRIPT_DIR and also CWD for convenience during dev
        # But we do this BEFORE prompting for download so developers don't have to download
        # if they are actively working in the LDM repo.
        samples_root = SCRIPT_DIR / "references" / "samples"
        if not samples_root.exists():
            samples_root = Path.cwd() / "references" / "samples"

        if samples_root.exists():
            return samples_root

        # 4. Prompt & Download
        # LDM-#2491: one lookup for the whole command, not one per call.
        self._samples_refresh_checked = True
        if self.manager.non_interactive:
            UI.detail(f"Auto-downloading sample pack for v{VERSION}...")
            if self.manager.assets.download_samples(VERSION, cache_versioned):
                return cache_versioned
            UI.die("Failed to download sample pack.")
        else:
            UI.heading("On-Demand Sample Pack")
            UI.detail("Sample assets are not bundled with the standalone binary.")
            # LDM-#2491: the pack is the latest ldm-cx-samples release, and its
            # size is that release's -- "~50MB" was out of date by v1.3.3.
            if UI.confirm(
                "Download the latest sample pack from GitHub (a large download)?",
                "Y",
            ):
                if self.manager.assets.download_samples(VERSION, cache_versioned):
                    UI.success("Sample pack ready.")
                    return cache_versioned
                UI.die("Failed to download sample pack.")
            else:
                UI.die("Sample pack required for --samples mode.")
        return None

    def _refresh_samples_once(self, version, cache_versioned):
        """Refreshes an extracted sample pack when a newer release exists.

        LDM-#2491: the cache used to be reused forever, so a new samples
        release never reached anyone who had run `--samples` once. Checked at
        most once per command -- `get_samples_root` is called for the tag, the
        database and the sync -- and offline first: with no network, or when
        the refresh fails, the cached pack is used as it is.
        """
        if getattr(self, "_samples_refresh_checked", False):
            return
        self._samples_refresh_checked = True

        assets = self.manager.assets
        newer = assets.samples_update_available(cache_versioned)
        if not newer:
            return
        UI.info(f"A newer sample pack is available ({newer}); updating the cache...")
        if not assets.download_samples(version, cache_versioned, release_tag=newer):
            UI.warning("Could not update the sample pack; using the cached one.")

    def get_samples_manifest(self):
        """The samples pack's package manifest (LDM-#2492), or {}."""
        from ldm_core.handlers.assets import read_samples_manifest

        return read_samples_manifest(self.get_samples_root())

    def get_samples_tag(self):
        """The Liferay tag the samples pack declares, or None.

        LDM-#2492: read from the package manifest, which is JSON. This used to
        look for `tag=` lines in a `meta` that the extracted samples never
        contain, so it always returned None.
        """
        return self.get_samples_manifest().get("tag") or None

    def get_samples_db_type(self):
        """The database type the samples pack declares, or None (LDM-#2492)."""
        return self.get_samples_manifest().get("db_type") or None

    def samples_are_stateless(self):
        """True when the samples pack declares itself stateless (LDM-#2493).

        A stateless pack has no snapshot to restore, so `ldm run --samples`
        deploys its assets onto a vanilla instance. A pack that does not say
        so restores as it always has.
        """
        from ldm_core.snapshot.package_kind import is_stateless

        return is_stateless(self.get_samples_manifest())

    def sync_samples(self, paths):
        """Sync global samples into the current project path with on-demand download support."""
        samples_root = self.get_samples_root()
        UI.detail("Syncing project samples...")
        try:
            shutil.copytree(
                samples_root,
                paths["root"],
                dirs_exist_ok=True,
                copy_function=atomic_copy,
            )
        except shutil.Error:
            # Ignore Errno 1 (Operation not permitted) which happens in CI when copying directory stats
            # over existing directories owned by another user/process.
            pass

    def cmd_init_common(self):
        """Creates ~/.ldm/common, whose files reach every project, and fills in
        any missing baseline files. Existing files are never overwritten."""
        from ldm_core.utils import global_common_dir, safe_write_text

        # LDM-#2452: always the global folder. get_common_dir() falls back to
        # ./common in the current directory when ~/.ldm/common does not exist
        # yet, which put a first-run baseline wherever the user happened to be.
        common_dir = global_common_dir()
        with contextlib.suppress(PermissionError, OSError):
            common_dir.mkdir(parents=True, exist_ok=True)

        UI.heading("Initializing Baseline Common Assets")

        active_dir = self.manager.get_common_dir()
        with contextlib.suppress(OSError):
            if active_dir.resolve() != common_dir.resolve():
                UI.info(
                    f"Another common folder is active here and was left unchanged: {active_dir}"
                )

        try:
            import importlib.resources as pkg_resources

            from ldm_core import resources

            baseline_path = pkg_resources.files(resources) / "common_baseline"

            created_count = 0
            for resource_file in baseline_path.iterdir():
                # Skip non-files or directories
                if not resource_file.is_file():
                    continue

                target_file = common_dir / resource_file.name
                if not target_file.exists():
                    content = resource_file.read_text(encoding="utf-8")
                    safe_write_text(target_file, content)
                    UI.detail(f"  + Created {resource_file.name}")
                    created_count += 1

            if created_count == 0:
                UI.detail("  (All baseline assets already present)")

            UI.success(f"Baseline common assets initialized in: {common_dir}")
        except Exception as e:
            UI.error(f"Failed to initialize common assets: {e}")
            if self.manager.verbose:
                import traceback

                traceback.print_exc()

    def _configure_captcha(self, project_meta, host_updates, paths):
        """Configures Captcha settings based on project metadata."""
        if not project_meta:
            return

        no_captcha = str(project_meta.get("no_captcha", "false")).lower() == "true"
        captcha_cfg = (
            paths["configs"]
            / "com.liferay.captcha.configuration.CaptchaConfiguration.config"
        )
        if no_captcha:
            host_updates["captcha.enforce.disabled"] = "true"

            if not captcha_cfg.exists():
                with contextlib.suppress(PermissionError, OSError):
                    captcha_cfg.parent.mkdir(parents=True, exist_ok=True)
                from ldm_core.utils import safe_write_text

                safe_write_text(captcha_cfg, 'maxChallenges=I"-1"\n')
        else:
            # LDM-369: If not explicitly disabled, ensure it's enabled (reversible)
            if captcha_cfg.exists():
                with contextlib.suppress(PermissionError, OSError):
                    captcha_cfg.unlink()

            host_updates["captcha.enforce.disabled"] = "false"

    def _configure_fast_login(self, project_meta, host_updates):
        """Configures fast-login developer bypasses."""
        if not project_meta:
            return

        fast_login = str(project_meta.get("fast_login", "false")).lower() == "true"
        if fast_login:
            db_type = project_meta.get("db_type", "postgresql")
            if db_type == "hypersonic":
                UI.warning(
                    "The '--fast-login' feature (specifically password policy bypass) does not fully work with the default Hypersonic database. "
                    "For best results, use an external database like PostgreSQL or MySQL."
                )

            host_updates.update(
                {
                    "captcha.check.portal.create_account": "false",
                    "captcha.check.portal.send_password": "false",
                    "company.security.strangers.verify": "false",
                    "enterprise.product.notification.enabled": "false",
                    "live.users.enabled": "true",
                    "passwords.default.policy.change.required": "false",
                    "passwords.passwordpolicytoolkit.generator": "static",
                    "passwords.passwordpolicytoolkit.static": "test",
                    "setup.wizard.enabled": "false",
                    "terms.of.use.required": "false",
                    "users.last.name.required": "false",
                    "users.reminder.queries.custom.question.enabled": "false",
                    "users.reminder.queries.enabled": "false",
                }
            )

    def _configure_feature_flags(self, project_meta, global_config, host_updates):
        """Merges global and project-specific feature flags."""
        global_features = global_config.get("features", "")
        project_features = project_meta.get("features", "") if project_meta else ""

        # Merge global and project features
        all_features = set()
        for f_list in [global_features, project_features]:
            if f_list:
                for f in f_list.split(","):
                    if f.strip():
                        all_features.add(f.strip())

        if all_features:
            for f in sorted(all_features):
                if f.lower() in ["dev", "beta", "release"]:
                    host_updates[f"feature.flag.ui.visible[{f.lower()}]"] = "true"
                else:
                    host_updates[f"feature.flag.{f}"] = "true"

    def _configure_fragment_override_flags(
        self, paths, version, project_meta, host_updates
    ):
        """Enables the page-element PUT that fragment overrides rely on (LDM-#2427).

        Before 2026.Q4 the admin-site per-element PUT is gated by two flags,
        both off by default: LPD-35443 gates the whole page-specification API,
        and LPD-74328 is checked inside the PUT itself. With either off every
        call answers 400 `UnsupportedOperationException`, which is why the
        Headless route always fell through to the SQL patcher (LDM-#1618).
        Measured live on 2026.q1.14-lts and 2026.q3.0; on Q4.0 the bytecode
        checks neither, so nothing is set there. See custom-osgi-modules#57.

        LPD-74328 is a `dev` flag. Using it for LDM's local and demo
        environments is a maintainer decision (2026-11-20), on condition that
        it is flagged as unsupported -- hence the warning.
        """
        root = paths.get("root") if isinstance(paths, dict) else None
        if not root:
            return
        root = Path(root)
        if not any(
            (root / sub / "fragment-overrides.json").exists()
            for sub in ("configs", ".ldm")
        ):
            return

        meta = project_meta or {}
        tag = (
            version
            or meta.get("tag")
            or meta.get("version")
            or meta.get("liferay_version")
            or meta.get("last_run_liferay_version")
        )
        dxp_version = self.manager.parse_version(tag)
        # Below 2025.Q1 the page-specification API does not exist, and the
        # fragment patcher skips Headless entirely.
        if not ((2025, 1) <= dxp_version[:2] < (2026, 4)):
            return

        host_updates["feature.flag.LPD-35443"] = "true"
        host_updates["feature.flag.LPD-74328"] = "true"
        UI.warning(
            "fragment-overrides.json: enabling feature.flag.LPD-35443 and "
            "feature.flag.LPD-74328 so the Headless page-element update works on "
            f"{tag}. LPD-74328 is an unsupported dev flag; use this only for "
            "local and demo environments (LDM-#2427)."
        )

    def _configure_admin_user(self, global_config, host_updates):
        """Maps global configuration admin user details into portal properties."""
        admin_mappings = {
            "admin_password": "default.admin.password",  # pragma: allowlist secret
            "admin_screen_name": "default.admin.screen.name",
            "admin_email_prefix": "default.admin.email.address.prefix",
            "admin_first_name": "default.admin.first.name",
            "admin_middle_name": "default.admin.middle.name",
            "admin_last_name": "default.admin.last.name",
        }
        for config_key, portal_key in admin_mappings.items():
            val = global_config.get(config_key)
            if val is not None:
                host_updates[portal_key] = val

    def _persist_resolved_admin_credentials(self, paths, project_meta):
        """LDM-#1062: reads the final, fully-resolved portal-ext.properties
        (after _resolve_properties_cascade has applied the 5-layer cascade)
        and persists the REAL admin email/password into
        project_meta["credentials"] -- the single source of truth
        `ldm info --credentials` and the run-completion banner already
        prefer (ldm_core/diagnostics/info.py, ldm_core/runtime/readiness.py).

        Without this, both display sites are permanently blind to any
        override -- via ~/.ldmrc (mapped in _configure_admin_user above) or
        a raw portal-ext.properties layer -- always showing LDM's hardcoded
        DEFAULT_ADMIN_EMAIL/DEFAULT_ADMIN_PASSWORD regardless of what's
        actually configured on the real Liferay instance.
        """
        if project_meta is None:
            return

        from ldm_core.constants import DEFAULT_ADMIN_EMAIL, DEFAULT_ADMIN_PASSWORD

        target_ext = paths["files"] / "portal-ext.properties"
        if not target_ext.exists():
            return

        try:
            props = self._get_properties(target_ext.read_text(encoding="utf-8-sig"))
        except OSError:
            return

        default_prefix, _, default_suffix = DEFAULT_ADMIN_EMAIL.partition("@")
        prefix = props.get("default.admin.email.address.prefix", default_prefix)
        suffix = props.get("default.admin.email.address.suffix", default_suffix)
        password = props.get(
            "default.admin.password",  # pragma: allowlist secret
            DEFAULT_ADMIN_PASSWORD,
        )

        project_meta["credentials"] = [
            {
                "type": "admin",
                "email": f"{prefix}@{suffix}",
                "password": password,
            }
        ]

    def _resolve_properties_cascade(  # noqa: C901, PLR0912, PLR0915
        self, paths, host_updates, project_meta, is_dry_run
    ):
        """Resolves the 5-layer properties hierarchy and syncs to portal-ext.properties."""
        target_ext = paths["files"] / "portal-ext.properties"

        import hashlib
        import json

        def _hash_file(p):
            if p and p.exists():
                try:
                    return hashlib.sha256(p.read_bytes()).hexdigest()
                except OSError:
                    pass
            return ""

        seed_ext = (
            Path(__file__).parent.parent
            / "resources"
            / "common_baseline"
            / "portal-ext.properties"
        )
        ldmp_ext = paths["root"] / ".liferay-docker" / "ldmp-portal-ext.properties"

        global_ext, local_ext = classify_common_properties(paths.get("common_dirs", []))

        current_hashes = {
            "seed": _hash_file(seed_ext),
            "ldmp": _hash_file(ldmp_ext),
            "global": _hash_file(global_ext),
            "local": _hash_file(local_ext),
            "target": _hash_file(target_ext),
            "host_updates": hashlib.sha256(
                json.dumps(host_updates or {}, sort_keys=True).encode()
            ).hexdigest(),
        }

        ldm_dir = paths["root"] / ".liferay-docker"
        manifest_path = ldm_dir / "properties_manifest.json"

        bypass_engine = False
        if not is_dry_run and manifest_path.exists():
            try:
                cached_hashes = json.loads(manifest_path.read_text(encoding="utf-8"))
                if current_hashes == cached_hashes:
                    bypass_engine = True
            except (json.JSONDecodeError, OSError):
                pass

        if not bypass_engine:
            # 1. Load Pre-warmed Seed properties (Layer 1)
            seed_props, seed_imp = {}, set()
            if seed_ext.exists():
                try:
                    seed_props, seed_imp = self._get_properties_with_metadata(
                        seed_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass

            # 2. Load LDMP overrides (Layer 2)
            ldmp_props, ldmp_imp = {}, set()
            if ldmp_ext.exists():
                try:
                    ldmp_props, ldmp_imp = self._get_properties_with_metadata(
                        ldmp_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass

            # 3. Load Global & Local Common properties (Layers 3 & 4)
            global_props, global_imp = {}, set()
            local_props, local_imp = {}, set()

            if global_ext:
                try:
                    global_props, global_imp = self._get_properties_with_metadata(
                        global_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass
            if local_ext:
                try:
                    local_props, local_imp = self._get_properties_with_metadata(
                        local_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass

            # 4. Load Project-level customizations (Layer 5)
            project_props, project_imp = {}, set()
            if target_ext.exists():
                try:
                    project_props, project_imp = self._get_properties_with_metadata(
                        target_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass

            # Compute Project Baseline = Seed + LDMP
            baseline_props = dict(seed_props)
            baseline_props.update(ldmp_props)
            baseline_imp = set(seed_imp)
            for k in ldmp_props:
                if k in ldmp_imp:
                    baseline_imp.add(k)
                else:
                    baseline_imp.discard(k)

            # Compute Project Customizations (Layer 5 effective)
            project_custom_props = {}
            project_custom_imp = set()
            for k, v in project_props.items():
                if k not in baseline_props:
                    project_custom_props[k] = v
                    if k in project_imp:
                        project_custom_imp.add(k)
                else:
                    val_differs = v != baseline_props[k]
                    imp_differs = (k in project_imp) != (k in baseline_imp)
                    if val_differs or imp_differs:
                        project_custom_props[k] = v
                        if k in project_imp:
                            project_custom_imp.add(k)

            # 5. Resolve cascade winner using CSS-style !important rule
            all_keys = (
                set(seed_props.keys())
                | set(ldmp_props.keys())
                | set(global_props.keys())
                | set(local_props.keys())
                | set(project_custom_props.keys())
            )

            winning_props = {}
            winning_imp = set()

            for k in all_keys:
                entries = []
                if k in seed_props:
                    entries.append((1, "seed", seed_props[k], k in seed_imp))
                if k in ldmp_props:
                    entries.append((2, "ldmp", ldmp_props[k], k in ldmp_imp))
                if k in global_props:
                    entries.append((3, "global", global_props[k], k in global_imp))
                if k in local_props:
                    entries.append((4, "local", local_props[k], k in local_imp))
                if k in project_custom_props:
                    entries.append(
                        (5, "project", project_custom_props[k], k in project_custom_imp)
                    )

                important_entries = [e for e in entries if e[3]]
                if important_entries:
                    winner = max(important_entries, key=lambda x: x[0])
                else:
                    winner = max(entries, key=lambda x: x[0])

                winning_props[k] = winner[2]
                if winner[3]:
                    winning_imp.add(k)

            # Merge System/Runtime Injections (host_updates) as highest priority normal overrides
            if host_updates:
                for k, v in host_updates.items():
                    winning_props[k] = v
                    winning_imp.discard(k)

            # Pre-Flight static properties verification
            self.validate_properties(
                paths, winning_props, project_meta, is_dry_run=is_dry_run
            )

            # Diff and apply changes to target_ext
            current_props, current_imp = {}, set()
            if target_ext.exists():
                try:
                    current_props, current_imp = self._get_properties_with_metadata(
                        target_ext.read_text(encoding="utf-8")
                    )
                except (FileNotFoundError, OSError):
                    pass

            to_update = {}
            for k, v in winning_props.items():
                if current_props.get(k) != v or (k in current_imp) != (
                    k in winning_imp
                ):
                    to_update[k] = v

            if to_update:
                if is_dry_run:
                    UI.detail("[DRY RUN] Would update portal-ext.properties with:")
                    for k, v in to_update.items():
                        imp_str = " # !important" if k in winning_imp else ""
                        UI.detail(f"  {k}={v}{imp_str}")
                else:
                    if not target_ext.exists():
                        with contextlib.suppress(PermissionError, OSError):
                            target_ext.parent.mkdir(parents=True, exist_ok=True)
                    self.update_portal_ext(
                        target_ext, to_update, important_keys=winning_imp
                    )

            # Save copy as original-portal-ext.properties if not exists
            if not is_dry_run:
                orig_pe = ldm_dir / "original-portal-ext.properties"
                if not orig_pe.exists():
                    ldm_dir.mkdir(parents=True, exist_ok=True)
                    import shutil

                    if target_ext.exists():
                        shutil.copy2(target_ext, orig_pe)

                # Update the target hash after modifications and save manifest
                current_hashes["target"] = _hash_file(target_ext)
                with contextlib.suppress(PermissionError, OSError):
                    ldm_dir.mkdir(parents=True, exist_ok=True)
                    manifest_path.write_text(json.dumps(current_hashes, indent=2))

    def _sync_common_assets_files(self, paths, project_meta):  # noqa: C901, PLR0912, PLR0915
        """Copies global or local common assets (license, configs, xml) into the project."""
        history_file = paths["root"] / ".liferay-docker.deployed"
        history = set()
        if history_file.exists():
            try:
                history = set(history_file.read_text(encoding="utf-8").splitlines())
            except (FileNotFoundError, OSError):
                pass

        # LDM-#2424: each `.config`/`.cfg` is resolved to the ONE common dir that
        # supplies it (the last, as before) and applied once, after the loop.
        # Applying it once per dir wrote a name present in two dirs twice per
        # sync, which the checksum record would then read as a project edit.
        config_winners: dict[str, tuple[Path, Path]] = {}

        has_any_common = False
        for common_dir in paths.get("common_dirs", []):
            if not common_dir.exists():
                continue
            has_any_common = True
            if self.manager.verbose:
                UI.detail(f"Checking global assets in: {common_dir}")

            patterns = [
                ("*.xml", paths["deploy"]),
                ("*.lpkg", paths["deploy"]),
                ("*.config", paths["configs"]),
                ("*.cfg", paths["configs"]),
            ]

            use_sidecar = False
            if project_meta:
                use_shared_search = (
                    str(project_meta.get("use_shared_search", "true")).lower() == "true"
                )
                use_sidecar = not use_shared_search

            search_inspect = None
            if not use_sidecar:
                target_name = getattr(self.manager, "target", None) or (
                    project_meta.get("target") if project_meta else None
                )
                from ldm_core.docker_service import DockerService

                docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

                search_inspect = run_command(
                    [
                        *docker_prefix,
                        "inspect",
                        "-f",
                        "{{.Config.Image}}",
                        "liferay-search-global",
                    ],
                    check=False,
                )
            search_running = search_inspect is not None
            search_version = 8
            if search_inspect and ":7." in search_inspect:
                search_version = 7

            for pattern, target in patterns:
                for match in common_dir.glob(pattern):
                    if match.name == "portal-log4j-ext.xml":
                        continue

                    # Common's `-REMOTE` files land with the suffix stripped, so
                    # every delete below targets the destination name, not
                    # match.name (LDM-#2458).
                    dest_name = match.name.replace("-REMOTE", "")
                    dest = target / dest_name

                    if "elasticsearch" in match.name.lower():
                        if not search_running:
                            if dest.exists():
                                dest.unlink()
                            continue

                        if "-REMOTE" not in match.name and "Connection" in match.name:
                            if dest.exists():
                                dest.unlink()
                            continue

                        is_es7_file = "elasticsearch7" in match.name
                        is_es8_file = "elasticsearch8" in match.name

                        should_copy = False
                        if search_version == 7 and is_es7_file:
                            should_copy = True
                        elif search_version == 8:
                            if is_es7_file or is_es8_file:
                                should_copy = True

                        if not should_copy:
                            if dest.exists():
                                dest.unlink()
                            continue

                    sidecar_conflicts = [
                        "com.liferay.portal.search.elasticsearch7.configuration.ElasticsearchConfiguration.config",
                        "com.liferay.portal.search.elasticsearch8.configuration.ElasticsearchConfiguration.config",
                        "com.liferay.portal.search.elasticsearch7.configuration.ElasticsearchConnectionConfiguration.config",
                        "com.liferay.portal.search.elasticsearch8.configuration.ElasticsearchConnectionConfiguration.config",
                    ]

                    if dest_name in sidecar_conflicts:
                        use_sidecar = (
                            project_meta
                            and str(
                                project_meta.get("use_shared_search", "true")
                            ).lower()
                            == "false"
                        )

                        if use_sidecar:
                            if dest.exists():
                                dest.unlink()
                            continue

                        # LDM-#2424: the connection config follows the
                        # common_config_policy, with its required keys checked
                        # when the policy keeps a user's copy.
                        if dest_name in REQUIRED_CONFIG_KEYS:
                            config_winners[dest_name] = (match, dest)
                            continue

                        # ElasticsearchConfiguration: rewritten by the composer
                        # after this sync (`_write_shared_search_config`), so no
                        # policy applies to it.
                        content = match.read_text(encoding="utf-8")
                        if (
                            not dest.exists()
                            or dest.read_text(encoding="utf-8") != content
                        ):
                            from ldm_core.utils import safe_write_text

                            # Deliberately neither reads nor records .liferay-docker.deployed
                            # history: this file must track common/ (LDM-#2453).
                            safe_write_text(dest, content)
                        continue

                    if pattern == "*.xml":
                        new_lic_info = self.manager.license._parse_license_xml(match)
                        if new_lic_info:
                            project_licenses = self.manager.license.find_license(paths)
                            should_copy_license = True
                            if project_licenses:
                                for old_lic in project_licenses:
                                    if "Global" in old_lic.get("location", ""):
                                        continue
                                    if not self.manager.license.is_better_license(
                                        new_lic_info, old_lic
                                    ):
                                        should_copy_license = False
                                        break

                            if should_copy_license:
                                if project_licenses:
                                    for old_lic in project_licenses:
                                        if "Project" in old_lic.get("location", ""):
                                            old_path = Path(old_lic["path"])
                                            if old_path.exists() and old_path != dest:
                                                with contextlib.suppress(OSError):
                                                    old_path.unlink()
                                                    UI.detail(
                                                        f"  - Removed conflicting project license: {old_path.name}"
                                                    )
                                atomic_copy(match, dest)
                                history.add(match.name)
                                UI.detail(
                                    f"  + Synced license from Common: {match.name}"
                                )
                            continue

                    if pattern.endswith("config") or pattern.endswith("cfg"):
                        config_winners[dest_name] = (match, dest)
                        continue

                    if not dest.exists():
                        atomic_copy(match, dest)
                        history.add(match.name)

        if has_any_common:
            from ldm_core.utils import safe_write_text

            self._apply_common_configs(paths, project_meta, config_winners, history)
            safe_write_text(history_file, "\n".join(sorted(history)))
        else:
            UI.warning(
                "Global or local 'common/' folder not found. Some baseline assets may be missing."
            )
            UI.detail(
                f"You can recreate the baseline by running: {UI.CYAN}ldm init-common{UI.COLOR_OFF}"
            )

    def _common_config_policy(self, paths, project_meta):
        """`common_config_policy` for this project (LDM-#2424).

        The project's own `meta` value wins; a project without one inherits the
        defaults cascade (`ldm defaults common_config_policy ...`), as the
        `jvm_*` tuning keys do. `ldm infra migrate-search` syncs without passing
        the meta, so it is read from disk then.
        """
        meta = project_meta
        if meta is None:
            with contextlib.suppress(Exception):
                meta = self.manager.read_meta(paths["root"])
        policy, rejected = common_assets.resolve_policy(
            meta, getattr(self.manager, "defaults", None)
        )
        if rejected is not None:
            UI.warning(
                f"Ignoring unknown {common_assets.POLICY_KEY} '{rejected}'; using "
                f"'{policy}'. Valid values: {', '.join(common_assets.POLICIES)}."
            )
        return policy

    def _apply_common_configs(self, paths, project_meta, winners, history):  # noqa: C901, PLR0915
        """Applies each common-supplied `.config`/`.cfg` once, under the policy (LDM-#2424).

        `winners` maps destination name -> (source in common, destination). A
        file is "edited" when its checksum differs from the one recorded for
        what LDM last wrote, in `.liferay-docker/common_assets.json`.
        """
        if not winners:
            return

        root = paths["root"]
        checksums = common_assets.load_checksums(root)
        original = dict(checksums)
        policy = None
        project = root.name
        key = common_assets.POLICY_KEY
        remedies = (
            "  To take the common/ version instead, delete the project's copy, or "
            "set the policy to overwrite:\n"
            f"    every project:  ldm defaults {key} overwrite\n"
            f"    this project:   ldm config common-config-policy overwrite "
            f"{project}"
        )

        for dest_name, (match, dest) in winners.items():
            try:
                common_bytes = match.read_bytes()
            except OSError:
                continue
            common_sum = common_assets.sha256_bytes(common_bytes)

            if not dest.exists():
                atomic_copy(match, dest)
                history.add(match.name)
                checksums[dest_name] = common_sum
                continue

            # A file LDM did not copy is the user's own, as before. The
            # required-key files are the exception: LDM always rewrote them and
            # never recorded them, so they are treated as LDM's.
            managed = dest_name in REQUIRED_CONFIG_KEYS
            if match.name not in history and not managed:
                continue

            try:
                current_bytes = dest.read_bytes()
            except OSError:
                continue
            current_sum = common_assets.sha256_bytes(current_bytes)

            if current_sum == common_sum:
                history.add(match.name)
                checksums[dest_name] = common_sum
                continue

            recorded = checksums.get(dest_name)
            if recorded is None:
                # Listed before checksums existed: an edit cannot be told from
                # an older common/ copy, so it is not treated as an edit -- but
                # replacing content that differed is said out loud.
                atomic_copy(match, dest)
                history.add(match.name)
                checksums[dest_name] = common_sum
                UI.warning(
                    f"Replaced {dest_name} in '{project}' with the common/ "
                    "version. It differed, and LDM has no record of what it last "
                    "wrote there, so it could not tell an edit from an older "
                    f"copy. From now on, edits to it follow {key}."
                )
                continue

            if current_sum == recorded:
                atomic_copy(match, dest)
                checksums[dest_name] = common_sum
                continue

            if policy is None:
                policy = self._common_config_policy(paths, project_meta)

            if policy == common_assets.OVERWRITE:
                atomic_copy(match, dest)
                checksums[dest_name] = common_sum
                continue

            if policy == common_assets.WARN:
                atomic_copy(match, dest)
                checksums[dest_name] = common_sum
                UI.warning(
                    f"Replaced your edited {dest_name} in '{project}' with the "
                    f"common/ version ({key} is 'warn')."
                )
                continue

            # protect: the user's copy stays, and so does the recorded checksum,
            # so the warning repeats on every sync until the two are reconciled.
            if common_sum != recorded:
                UI.warning(
                    f"Kept your edited {dest_name} in '{project}': the common/ "
                    f"version has changed and was NOT applied ({key} is "
                    f"'protect').\n{remedies}"
                )

            problems = common_assets.required_key_problems(
                dest_name, current_bytes.decode("utf-8", errors="replace")
            )
            if problems:
                lines = [
                    f"    {k}: expected {expected}, "
                    + ("missing" if actual is None else f"found {actual}")
                    for k, expected, actual in problems
                ]
                UI.warning(
                    f"Kept your edited {dest_name} in '{project}', but settings "
                    "LDM needs are missing or different, so the project may "
                    "behave unexpectedly:\n"
                    + "\n".join(lines)
                    + "\n  Fix those keys in the project's copy. "
                    + remedies.lstrip()
                )

        if checksums != original:
            common_assets.save_checksums(root, checksums)

    def sync_common_assets(
        self, paths, host_updates=None, version=None, project_meta=None
    ):
        """Synchronizes configuration, assets, and properties from global/local common to the project."""
        if not isinstance(paths, dict):
            paths = self.manager.setup_paths(paths)

        if "common_dirs" not in paths:
            if paths.get("common"):
                paths["common_dirs"] = [paths["common"]]
            else:
                paths["common_dirs"] = []

        if host_updates is None:
            host_updates = {}

        global_config = self.get_global_config()

        self._configure_captcha(project_meta, host_updates, paths)
        self._configure_fast_login(project_meta, host_updates)
        self._configure_feature_flags(project_meta, global_config, host_updates)
        self._configure_fragment_override_flags(
            paths, version, project_meta, host_updates
        )
        self._configure_admin_user(global_config, host_updates)

        is_dry_run = (
            getattr(self.manager.args, "dry_run_properties", False)
            or getattr(self.manager.args, "dry_run", False)
            or os.environ.get("LDM_DRY_RUN", "").lower() == "true"
        )
        self._resolve_properties_cascade(paths, host_updates, project_meta, is_dry_run)

        if not is_dry_run:
            self._persist_resolved_admin_credentials(paths, project_meta)

        self._sync_common_assets_files(paths, project_meta)

    def cmd_log_level(self, project_id=None):
        """Manage Liferay internal logging levels via file-based hot-reloading."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            return

        # 1. Determine action from args
        bundle = getattr(self.manager.args, "bundle", None)
        category = getattr(self.manager.args, "category", None)
        level = getattr(self.manager.args, "level", None)
        remove = getattr(self.manager.args, "remove", False)
        list_levels = getattr(self.manager.args, "list", False)

        if list_levels:
            logging_json = root / "logging.json"
            if not logging_json.exists():
                UI.detail("No custom log levels defined.")
                return
            UI.heading(f"Log Levels for {root.name}")
            print(logging_json.read_text(encoding="utf-8"))
            return

        if not category:
            UI.die("Log-level requires --category.")

        # Default bundle to 'portal' if not provided
        if not bundle:
            bundle = "portal"

        if not remove and not level:
            UI.die("Log-level requires --level.")

        # 2. Persistence: Update logging.json
        logging_json = root / "logging.json"
        log_data = {}
        if logging_json.exists():
            with contextlib.suppress(Exception):
                log_data = json.loads(logging_json.read_text(encoding="utf-8"))

        if remove:
            if bundle in log_data and category in log_data[bundle]:
                del log_data[bundle][category]
                if not log_data[bundle]:
                    del log_data[bundle]
        else:
            if bundle not in log_data:
                log_data[bundle] = {}
            log_data[bundle][category] = level

        from ldm_core.utils import safe_write_text

        safe_write_text(logging_json, json.dumps(log_data, indent=4))

        # 3. Synchronize to portal-log4j-ext.xml
        paths = self.manager.setup_paths(root)
        self.sync_logging(paths)

        UI.success(
            "Log level updated and persisted. Liferay will hot-reload the changes within 5 seconds."
        )

    def _print_global_config(self, config):
        """Print `~/.ldmrc`, with the deciding store visible (LDM-#2174).

        Extracted from `cmd_config` rather than suppressing the complexity
        warning the new branches tripped.

        LDM-#1970: values are masked by KEY NAME, because `UI.redact` matches
        `KEY=value` with no spaces and this prints `key = value`.

        LDM-#2174: the `defaults` block is expanded rather than dumped as one
        value. It used to print as `defaults = {'database_mode': 'isolated',
        ...}` -- a single collapsed line for the store that DECIDES, directly
        beneath readable top-level lines for the store that does not. A reader
        takes the first.

        Expanding it also closes a redaction hole: LDM-#1970 masks
        credential-shaped KEY NAMES, and `defaults` is not one, so every
        credential inside the block (an ngrok authtoken, say) was printed
        verbatim however carefully the top level was masked.
        """
        UI.heading("Global LDM Configuration")
        if not config:
            UI.detail("No global configuration found.")
            return

        nested_defaults = config.get("defaults")
        if not isinstance(nested_defaults, dict):
            nested_defaults = {}

        for k, v in sorted(config.items()):
            if k == "defaults" and nested_defaults:
                continue
            shown = "[REDACTED]" if is_credential_shaped(k) else v
            # A top-level key the defaults block also holds is the conflict
            # LDM-#2174 is about: this line is the one nothing reads.
            if k in nested_defaults:
                print(
                    f"  {k} = {shown}   "
                    f"{UI.BYELLOW}<- shadowed; the 'defaults' value below is "
                    f"what projects use{UI.COLOR_OFF}"
                )
            else:
                print(f"  {k} = {shown}")

        if nested_defaults:
            print("  defaults:")
            for k, v in sorted(nested_defaults.items()):
                shown = "[REDACTED]" if is_credential_shaped(k) else v
                print(f"    {k} = {shown}")

        if any(is_credential_shaped(k) for k in config) or any(
            is_credential_shaped(k) for k in nested_defaults
        ):
            UI.detail(
                "Credential-shaped values are hidden. "
                "Use 'ldm config <key> --reveal' to print one."
            )

    def _resolve_config_value(self, config, key):
        """The value `key` actually takes, and where it came from (LDM-#2174).

        Two stores sit behind one command name:

        - the **document root** of `~/.ldmrc`, which `ldm config set` writes and
          which specific features look their own key up in (`share_domain`,
          `targets`, ...)
        - the **`defaults` block**, which `ldm defaults` writes and which
          `DefaultsManager.get_resolved()` reads -- and that resolver is what
          every project-creation decision consults

        A key the cascade owns is answered by the cascade, because that is the
        value projects will get. Anything else is a plain config value and
        still comes from the root.

        `DefaultsManager._load` returns `data["defaults"]` whenever that key is
        present, so a top-level `database_mode` is invisible to the resolver.
        Reporting it as the answer -- which is what this command did before
        LDM-#2174 -- told the user the opposite of what their projects used.

        Returns `(value, source)`, or `(None, None)` when the key is unset
        everywhere.
        """
        defaults_mgr = self.manager.defaults
        resolved = defaults_mgr.get_resolved()
        in_root = key in config

        if key in resolved:
            if key in defaults_mgr.user_defaults:
                source = "user default (~/.ldmrc 'defaults')"
            elif key in defaults_mgr.global_defaults:
                source = "global default (/etc/ldmrc 'defaults')"
            else:
                source = "convention"
            value = resolved[key]
            # The conflict this issue exists for. Reported through UI.detail
            # rather than UI.warning on purpose: `ldm config get <key>` is a
            # documented scripting mechanism, so nothing may be added to
            # stdout. The bare listing says it loudly instead, where there is
            # no such contract.
            if in_root and str(config[key]) != str(value):
                UI.detail(
                    f"  (top-level '{key}' is {config[key]!r}, which nothing "
                    f"reads; the cascade resolves {value!r})"
                )
            return value, source

        if in_root:
            return config[key], "~/.ldmrc (top level)"
        return None, None

    def cmd_config(self, key=None, value=None):
        """View or set global LDM configuration."""
        config_path = get_actual_home() / ".ldmrc"
        config = {}
        if config_path.exists():
            with contextlib.suppress(Exception):
                # LDM-#2281: utf-8-sig, as load_global_config_safe reads it.
                config = json.loads(config_path.read_text(encoding="utf-8-sig"))

        if not key and not value:
            self._print_global_config(config)
            return

        if key and value is None:
            # LDM-#2174: answer from the store that DECIDES, not the one this
            # command happens to write.
            #
            # `ldm config get search_mode` used to report "not found" for a key
            # with a real, active value of `shared`, because it read only the
            # document root of ~/.ldmrc and never consulted the cascade. Worse,
            # on a file carrying both -- which is the normal state once
            # `ldm defaults` has created a `defaults` block -- it reported the
            # top-level value while every project resolved the other one.
            #
            # A cascading key is answered by the cascade; anything else is a
            # plain config value and still comes from the root. The provenance
            # goes through UI.detail, which is gated behind --info/--verbose
            # (LDM-#1036), so the bare value on stdout is unchanged and the
            # documented scripting contract still holds.
            val, source = self._resolve_config_value(config, key)
            if val is not None:
                # LDM-#1970: `ldm config get <key>` is a documented scripting
                # mechanism (docs/reference/cli/system.md), so masking it
                # unconditionally would break working scripts. It requires an
                # explicit opt-in instead, following the precedent already set
                # by `ldm info --credentials --password-only`.
                #
                # There is no key name in this output, so nothing downstream
                # could redact it after the fact -- the decision has to be made
                # here, from the key.
                if is_credential_shaped(key) and not getattr(
                    self.manager.args, "reveal", False
                ):
                    # Exits non-zero rather than printing nothing. A script
                    # doing `TOKEN=$(ldm config gemini_api_key)` must fail
                    # loudly here; returning 0 with empty stdout would bind an
                    # empty token and break somewhere else entirely.
                    UI.die(
                        f"'{key}' holds a credential and is not printed by default.",
                        tip=(
                            f"Use 'ldm config {key} --reveal' to print it. It will "
                            f"appear in your terminal history and scrollback."
                        ),
                    )
                UI.detail(f"  ({key} resolved from: {source})")
                print(val)
            else:
                UI.die(f"Configuration key '{key}' not found.")
            return

        if key and value:
            is_removal = (
                getattr(self.manager.args, "remove", False) or value.lower() == "unset"
            )
            # LDM-#1151: `target` is not a plain config value -- the actual
            # default-target resolution (get_active_target()/
            # resolve_target_context()) never reads this generic key at
            # all, only the `targets` registry's `is_default` flag
            # (maintained by `ldm target use`/`ldm target set`). Silently
            # accepting `ldm config target <value>` here would print a
            # convincing success message while having zero effect on which
            # node commands actually run against -- worse than a no-op,
            # since it gives false confidence a real routing decision
            # changed. Removal is harmless (it's just clearing an inert,
            # possibly stale key) so that's still allowed through.
            if key == "target" and not is_removal:
                UI.die(
                    "'target' is not a plain config value -- it has no effect on "
                    "which node commands run against. Use 'ldm target use "
                    f"{value}' to change the default target, or 'ldm target set "
                    f"{value} -p <project>' (or 'cd <project> && ldm target set {value}') to pin a specific project."
                )

            # LDM-#1651: a key that CONVENTION_DEFAULTS owns is read through
            # DefaultsManager, which loads `~/.ldmrc`'s `defaults` block when
            # one exists and the document root only otherwise
            # (`ldm_core/defaults.py:51`). `ldm config set` writes the root, so
            # on any file that has a `defaults` block -- the normal state, since
            # `ldm config database-mode` and friends create one -- the value
            # lands where the resolver cannot see it, and `ldm config` lists it
            # back afterwards, which reads as applied. That is the same failure
            # as `target` above: a convincing success with no effect. Removal
            # stays allowed, for the same reason it does there.
            if not is_removal and key in CONVENTION_DEFAULTS:
                UI.die(
                    f"'{key}' is a cascading default, not a plain config value. "
                    "'ldm config set' writes the root of ~/.ldmrc, which the "
                    "defaults resolver ignores whenever a 'defaults' block "
                    f"exists -- so this would have no effect. Use 'ldm defaults {key} "
                    f"{value}' instead (add --global to write /etc/ldmrc)."
                )

            # LDM-#2174: the guard above covers CONVENTION_DEFAULTS only, so a
            # key that lives in someone's `defaults` block WITHOUT being a
            # convention -- `ngrok_authtoken` is one, and appears in exactly
            # this shape on a maintainer's machine -- could still be written to
            # the root, where it shadows the value in use and nothing says so.
            # Same failure, a different door.
            if not is_removal and (
                key in self.manager.defaults.user_defaults
                or key in self.manager.defaults.global_defaults
            ):
                UI.die(
                    f"'{key}' already has a value in the 'defaults' block, which "
                    "is the one LDM reads. Writing it at the top level of "
                    "~/.ldmrc would shadow nothing and change nothing. Use "
                    f"'ldm defaults {key} {value}' instead (add --global to "
                    "write /etc/ldmrc)."
                )

            # Set specific key
            if is_removal:
                config.pop(key, None)
                UI.success(f"Configuration key '{key}' removed.")
            else:
                config[key] = value
                UI.success(f"Configuration key '{key}' set to '{value}'.")

            from ldm_core.utils import safe_write_text

            safe_write_text(config_path, json.dumps(config, indent=4))

    def cmd_revert(self, project_id=None):
        """Reverts a project's LDM configuration to the resolved defaults.

        LDM-#1854. `ldm run` freezes settings into a project's `meta`, which
        then overrides the cascade for that project forever. This clears those
        overrides so the project follows the defaults again.

        Two boundaries define it:

        - **LDM-controlled configuration only.** Only keys
          `CONVENTION_DEFAULTS` owns are touched. A project's `meta` also holds
          container names, UUIDs, credentials and run history, none of which is
          configuration and none of which is this command's business.
        - **State-bearing keys are refused.** Some values have already had an
          effect outside LDM -- a name in Liferay's virtualhost table, data in
          a particular engine's volume. Reverting the value does not reverse
          the effect, so reverting it silently would leave a project whose
          configuration and whose actual state disagree. See
          `STATE_BEARING_DEFAULTS` for the reason attached to each.

        The target is the *resolved* default (convention < global < user), not
        raw convention: a user who set a deliberate global default meant it to
        apply to projects that have no opinion of their own.

        Values are rewritten rather than removed. `port`, `host_name` and
        `db_type` are read from `meta` by direct indexing in a dozen places, so
        deleting the key would raise `KeyError` rather than fall back.
        """
        root = self.manager.detect_project_path(project_id, fatal=False)
        if not root:
            UI.die(
                "Project not found or not initialized. Name it explicitly, or "
                "run this from inside the project folder."
            )

        meta = self.manager.read_meta(root)
        defaults_mgr = self.manager.defaults
        force_all = getattr(self.manager.args, "force", False)
        force_keys = set(getattr(self.manager.args, "force_keys", None) or [])

        unknown = sorted(force_keys - set(STATE_BEARING_DEFAULTS))
        if unknown:
            UI.die(
                f"--force-key only applies to state-bearing keys; "
                f"{', '.join(unknown)} is not one. "
                f"Valid: {', '.join(sorted(STATE_BEARING_DEFAULTS))}."
            )

        revertible, refused = [], []
        for key in sorted(CONVENTION_DEFAULTS):
            if key not in meta:
                continue
            target = defaults_mgr.get(key)
            current = meta[key]
            if str(current) == str(target):
                continue
            if key in STATE_BEARING_DEFAULTS and not (force_all or key in force_keys):
                refused.append(key)
                continue
            revertible.append((key, current, target))

        if refused:
            UI.raw("")
            UI.warning(
                f"{len(refused)} setting(s) will NOT be reverted, because the "
                "value is not the whole of the decision:"
            )
            for key in refused:
                UI.raw(f"  {key.ljust(16)} {STATE_BEARING_DEFAULTS[key]}")
            UI.raw(
                "\n  Revert one anyway with '--force-key <key>'. LDM changes "
                "the setting only -- it does not migrate the data, move the "
                "container, or rewrite the virtualhost."
            )

        if not revertible:
            UI.raw("")
            UI.info(
                f"No LDM-controlled configuration on '{root.name}' differs "
                "from the defaults; nothing to revert."
            )
            sys.exit(5)

        UI.raw("")
        UI.warning(
            "This reverts LDM-controlled configuration only -- the settings "
            "LDM resolves for a project. It does not touch anything you have "
            "changed inside Liferay itself."
        )
        UI.raw(f"\nThe following will be reverted on '{root.name}':")
        for key, current, target in revertible:
            UI.raw(
                f"  {key.ljust(24)} {str(current).ljust(20)} "
                f"-> {UI.DIM}{target!s}{UI.COLOR_OFF}"
            )
        UI.raw("")

        if not self.manager.non_interactive and not UI.confirm(
            f"Revert {len(revertible)} setting(s)?", default="N"
        ):
            UI.info("Nothing was changed.")
            return

        for key, current, target in revertible:
            meta[key] = _match_meta_type(current, target)
        self.manager.write_meta(root, meta)

        UI.success(f"Reverted {len(revertible)} setting(s) on '{root.name}'.")
        UI.info(
            "The project must be recreated for these to take effect: "
            f"run 'ldm run {root.name}'."
        )

    def _reset_all_defaults(self, global_level, defaults_mgr):
        """Clears every customised cascading default (LDM-#1853).

        Scope is deliberately the keys ``CONVENTION_DEFAULTS`` owns, not the
        whole file: ``ldm config set`` writes other keys into the root of the
        same ``~/.ldmrc``, and those are not this command's to remove.

        This returns *future* projects to convention. A project that has
        already run froze its settings into its own ``meta``, and clearing a
        default here does not reach it -- LDM-#1854 covers that, and the
        message says so rather than leaving the user to discover it.
        """
        store = (
            defaults_mgr.global_defaults if global_level else defaults_mgr.user_defaults
        )
        scope = "/etc/ldmrc" if global_level else "~/.ldmrc"

        customised = sorted(k for k in store if k in CONVENTION_DEFAULTS)
        if not customised:
            UI.info(f"No LDM defaults are customised in {scope}; nothing to reset.")
            sys.exit(5)

        UI.raw(f"\nThe following will be removed from {scope}:")
        for k in customised:
            UI.raw(
                f"  {k.ljust(24)} {str(store[k]).ljust(20)} "
                f"-> {UI.DIM}{CONVENTION_DEFAULTS[k]!s}{UI.COLOR_OFF}"
            )
        UI.raw("")

        if not self.manager.non_interactive and not UI.confirm(
            f"Reset {len(customised)} default(s) to convention?", default="N"
        ):
            UI.info("Nothing was changed.")
            return

        remover = (
            defaults_mgr.remove_global_default
            if global_level
            else defaults_mgr.remove_user_default
        )
        for k in customised:
            remover(k)

        UI.success(f"Reset {len(customised)} default(s) to convention in {scope}.")
        UI.info(
            "This applies to NEW projects only. A project that has already run "
            "keeps the settings frozen into its own meta -- see LDM-#1854."
        )

    def cmd_defaults(self, key=None, value=None):
        """View or manage cascading configuration defaults."""
        global_level = getattr(self.manager.args, "global_level", False)
        remove = getattr(self.manager.args, "remove", False)
        defaults_mgr = self.manager.defaults

        if getattr(self.manager.args, "reset_all", False):
            self._reset_all_defaults(global_level, defaults_mgr)
            return

        if remove:
            if not key:
                UI.die("Key required to remove a default.")
            if global_level:
                defaults_mgr.remove_global_default(key)
                UI.success(f"Removed global default '{key}'.")
            else:
                defaults_mgr.remove_user_default(key)
                UI.success(f"Removed user default '{key}'.")
            return

        if key and value:
            if global_level:
                defaults_mgr.set_global_default(key, value)
                UI.success(f"Set global default '{key}' to '{value}'.")
            else:
                defaults_mgr.set_user_default(key, value)
                UI.success(f"Set user default '{key}' to '{value}'.")
            return

        # View defaults
        resolved = defaults_mgr.get_resolved()

        UI.detail("\nLDM Cascading Defaults")
        UI.detail("======================")
        for k in sorted(resolved.keys()):
            v = resolved[k]
            display_v = str(v)
            if k == "tag" and not v:
                display_v = "<auto-discover latest>"

            if k in defaults_mgr.user_defaults:
                source = f"{UI.CYAN}User{UI.COLOR_OFF}"
            elif k in defaults_mgr.global_defaults:
                source = f"{UI.YELLOW}Global{UI.COLOR_OFF}"
            else:
                source = f"{UI.DIM}Convention{UI.COLOR_OFF}"
            UI.raw(f"  {k.ljust(15)}: {display_v.ljust(20)} [{source}]")
        UI.raw("")

    def cmd_container_hostname(self, value=None, project_id=None, unset=False):
        """Show, set or unset a project's container hostname (LDM-#2445).

        Written to project meta, never `~/.ldmrc`: the hostname is what a
        host-locked activation key was issued for, so it belongs to the
        project. With `--unset` a lone positional names the project, because
        there is no value to set.
        """
        from ldm_core.runtime import container_hostname as ch

        if unset and value and not project_id:
            project_id, value = value, None
        if unset and value:
            UI.die("--unset takes no hostname; pass only the project.")

        root = self.manager.detect_project_path(project_id)
        if not root:
            return
        meta = self.manager.read_meta(root) or {}
        current = ch.configured(meta)

        if not unset and not value:
            if current:
                print(current)
            else:
                UI.detail(
                    f"No container hostname is set for '{root.name}'; Docker "
                    "uses the container ID."
                )
            return

        if unset:
            if not current:
                UI.detail(f"No container hostname is set for '{root.name}'.")
                return
            meta.pop(ch.META_KEY, None)
            self.manager.write_meta(root, meta)
            UI.success(f"Container hostname removed for '{root.name}'.")
        else:
            ch.die_if_invalid(value)
            if value == current:
                UI.detail(f"Container hostname is already '{value}'.")
                return
            meta[ch.META_KEY] = value
            self.manager.write_meta(root, meta)
            ch.warn_if_shared(value, root)
            UI.success(f"Container hostname for '{root.name}' set to '{value}'.")

        UI.info(
            "The hostname is fixed when the container is created. To apply it, "
            f"run 'ldm stop {root.name}' and then 'ldm run {root.name}' "
            "(this recreates the Liferay container)."
        )

    def cmd_database_mode(self, mode=None):
        """View or change the active database profile (isolated or shared)."""
        global_level = getattr(self.manager.args, "global_level", False)

        if mode is None:
            # Viewing the active database mode
            if global_level:
                db_mode = self.manager.defaults.user_defaults.get("database_mode")
                if db_mode is None:
                    db_mode = self.manager.defaults.global_defaults.get("database_mode")
                if db_mode is None:
                    db_mode = "isolated"
                UI.detail(
                    f"Global default database mode is set to: {UI.CYAN}{db_mode}{UI.COLOR_OFF}"
                )
            else:
                # Try to detect local project first
                project_path = self.manager.detect_project_path(None)
                db_mode = None
                if project_path:
                    meta = self.manager.read_meta(project_path)
                    if meta:
                        db_mode = meta.get("database_mode")

                if db_mode is not None:
                    UI.detail(
                        f"Project database mode is set to: {UI.CYAN}{db_mode}{UI.COLOR_OFF} (local)"
                    )
                else:
                    # Fallback to resolved defaults
                    db_mode = self.manager.defaults.get("database_mode", "isolated")
                    UI.detail(
                        f"Active database mode is: {UI.CYAN}{db_mode}{UI.COLOR_OFF} (from defaults)"
                    )
            return

        # Setting the database mode
        if global_level:
            self.manager.defaults.set_user_default("database_mode", mode)
            UI.success(
                f"Global default database mode set to: {UI.CYAN}{mode}{UI.COLOR_OFF}"
            )
        else:
            project_path = self.manager.detect_project_path(None)
            if not project_path:
                UI.die(
                    "No project context found. Run this within an LDM project or use --global."
                )
            meta = self.manager.read_meta(project_path)
            if not meta:
                meta = {}
            meta["database_mode"] = mode
            self.manager.write_meta(project_path, meta)
            UI.success(f"Project database mode set to: {UI.CYAN}{mode}{UI.COLOR_OFF}")

    def cmd_common_config_policy(self, policy=None, project_id=None):
        """View or set one project's `common_config_policy` (LDM-#2424).

        Writes the project's `meta`, which overrides the defaults cascade for
        that project only; `--unset` removes it so the project inherits
        `ldm defaults common_config_policy` again.
        """
        key = common_assets.POLICY_KEY
        unset = getattr(self.manager.args, "unset", False)
        valid = ", ".join(common_assets.POLICIES)

        # `--unset myproj`: argparse fills the first positional, POLICY.
        if unset and project_id is None and policy not in common_assets.POLICIES:
            policy, project_id = None, policy

        if policy is not None and policy not in common_assets.POLICIES:
            UI.die(
                f"'{policy}' is not a valid {key}. Valid values: {valid}.",
                tip=(
                    "To show a named project's value, use "
                    f"'ldm config common-config-policy -p {policy}'."
                ),
            )
        if policy is not None and unset:
            UI.die(f"Give a value or --unset, not both. Valid values: {valid}.")

        root = self.manager.detect_project_path(project_id, fatal=False)
        if not root:
            UI.die(
                "Project not found or not initialized. Name it explicitly, or "
                "run this from inside the project folder. To set the policy for "
                f"every project, use 'ldm defaults {key} <value>'."
            )
        meta = self.manager.read_meta(root) or {}

        if unset:
            if key in meta:
                del meta[key]
                self.manager.write_meta(root, meta)
            default, source = self._common_config_policy_default()
            UI.success(
                f"Removed {key} from '{root.name}'. It now inherits '{default}' "
                f"from the {source}."
            )
            return

        if policy is not None:
            meta[key] = policy
            self.manager.write_meta(root, meta)
            UI.success(f"Set {key} for '{root.name}' to '{policy}'.")
            return

        own = meta.get(key)
        if own not in (None, ""):
            UI.raw(f"{own}  (set on project '{root.name}')")
        else:
            default, source = self._common_config_policy_default()
            UI.raw(f"{default}  (inherited from the {source})")

    def _common_config_policy_default(self):
        """The value a project without its own policy inherits, and its layer."""
        key = common_assets.POLICY_KEY
        defaults_mgr = self.manager.defaults
        value, _rejected = common_assets.resolve_policy(None, defaults_mgr)
        if key in defaults_mgr.user_defaults:
            source = "user default (~/.ldmrc)"
        elif key in defaults_mgr.global_defaults:
            source = "global default (/etc/ldmrc)"
        else:
            source = "convention default"
        return value, source

    def cmd_edit(self, project_id=None, target="meta", tui=False):  # noqa: C901, PLR0912, PLR0915
        root_path = self.manager.detect_project_path(project_id)
        if not root_path:
            return

        if tui:
            if target != "properties":
                UI.warning(
                    "Interactive TUI is only supported for editing properties. Switching target to 'properties'."
                )
                target = "properties"

            paths = self.manager.setup_paths(root_path)
            pe_path = paths["files"] / "portal-ext.properties"
            with contextlib.suppress(PermissionError, OSError):
                paths["files"].mkdir(exist_ok=True)
            if not pe_path.exists():
                from ldm_core.utils import safe_write_text

                safe_write_text(pe_path, "")

            # Run TUI loop
            while True:
                UI.raw("\n" + "=" * 60)
                UI.raw(
                    f" LDM Interactive Properties Editor (TUI) - Project: {project_id or root_path.name}"
                )
                UI.raw("=" * 60)

                # Load current overrides
                content = (
                    pe_path.read_text(encoding="utf-8") if pe_path.exists() else ""
                )
                props, important_keys = self._get_properties_with_metadata(content)

                sorted_keys = sorted(props.keys())

                if sorted_keys:
                    UI.raw("\nCurrent Custom Overrides:")
                    for idx, k in enumerate(sorted_keys, 1):
                        imp_str = " [!important]" if k in important_keys else ""
                        UI.raw(f"  {idx:2d}. {k} = {props[k]}{imp_str}")
                else:
                    UI.raw("\nNo custom property overrides defined yet.")

                UI.raw("\nOptions:")
                UI.raw("  [A] Add a new override")
                if sorted_keys:
                    UI.raw("  [E] Edit an override (by index)")
                    UI.raw("  [D] Delete an override (by index)")
                    UI.raw("  [T] Toggle !important on an override")
                UI.raw("  [R] Rebuild & Sync properties to containers")
                UI.raw("  [Q] Quit / Exit")

                try:
                    choice = input("\nSelect an option: ").strip().lower()
                except (KeyboardInterrupt, EOFError):
                    UI.raw("\nExiting TUI.")
                    break

                if choice == "q":
                    break
                if choice == "a":
                    try:
                        key = input("Enter property key: ").strip()
                        if not key or not re.match(r"^[a-zA-Z0-9_.-]+$", key):
                            UI.error("Invalid property key format.")
                            continue
                        val = input("Enter property value: ").strip()
                        imp_choice = (
                            input("Mark as !important? (y/N): ").strip().lower()
                        )
                        is_important = imp_choice in ("y", "yes")

                        important_set = {key} if is_important else None
                        self.update_portal_ext(
                            paths, {key: val}, important_keys=important_set
                        )
                        UI.success(f"Added override: {key}={val}")
                    except Exception as e:
                        UI.error(f"Error adding override: {e}")
                elif choice == "e" and sorted_keys:
                    try:
                        idx_str = input("Enter override index to edit: ").strip()
                        idx = int(idx_str) - 1
                        if idx < 0 or idx >= len(sorted_keys):
                            UI.error("Invalid index.")
                            continue
                        key = sorted_keys[idx]
                        old_val = props[key]
                        old_imp = key in important_keys

                        UI.raw(f"Editing: {key} (current value: {old_val})")
                        val = input(
                            f"Enter new value (press Enter to keep '{old_val}'): "
                        ).strip()
                        if not val:
                            val = old_val

                        imp_choice = (
                            input(f"Mark as !important? (current: {old_imp}) (y/N): ")
                            .strip()
                            .lower()
                        )
                        is_important = (
                            imp_choice in ("y", "yes") if imp_choice else old_imp
                        )

                        important_set = {key} if is_important else None
                        self.update_portal_ext(
                            paths, {key: val}, important_keys=important_set
                        )
                        UI.success(f"Updated override: {key}={val}")
                    except Exception as e:
                        UI.error(f"Error editing override: {e}")
                elif choice == "d" and sorted_keys:
                    try:
                        idx_str = input("Enter override index to delete: ").strip()
                        idx = int(idx_str) - 1
                        if idx < 0 or idx >= len(sorted_keys):
                            UI.error("Invalid index.")
                            continue
                        key = sorted_keys[idx]
                        confirm = (
                            input(
                                f"Are you sure you want to delete override '{key}'? (y/N): "
                            )
                            .strip()
                            .lower()
                        )
                        if confirm in ("y", "yes"):
                            self.remove_portal_ext(paths, {key})
                            UI.success(f"Removed override '{key}'")
                    except Exception as e:
                        UI.error(f"Error deleting override: {e}")
                elif choice == "t" and sorted_keys:
                    try:
                        idx_str = input(
                            "Enter override index to toggle !important: "
                        ).strip()
                        idx = int(idx_str) - 1
                        if idx < 0 or idx >= len(sorted_keys):
                            UI.error("Invalid index.")
                            continue
                        key = sorted_keys[idx]
                        is_important = key not in important_keys

                        # Load all current important keys and toggle this one
                        new_important_keys = set(important_keys)
                        if is_important:
                            new_important_keys.add(key)
                        else:
                            new_important_keys.discard(key)

                        self.update_portal_ext(
                            paths, {key: props[key]}, important_keys=new_important_keys
                        )
                        status_str = "important" if is_important else "not important"
                        UI.success(f"Toggled '{key}' to {status_str}")
                    except Exception as e:
                        UI.error(f"Error toggling !important: {e}")
                elif choice == "r":
                    try:
                        self.cmd_rebuild_properties(project_id)
                        UI.success("Properties rebuilt and synced successfully.")
                    except Exception as e:
                        UI.error(f"Error rebuilding properties: {e}")
                else:
                    UI.error("Invalid option selection.")
            return

        import subprocess

        if target == "meta":
            file_to_edit = root_path / PROJECT_META_FILE
        else:
            file_to_edit = root_path / "files" / "portal-ext.properties"
            with contextlib.suppress(PermissionError, OSError):
                (root_path / "files").mkdir(exist_ok=True)
            if not file_to_edit.exists():
                from ldm_core.utils import safe_write_text

                safe_write_text(file_to_edit, "")

        editor = os.environ.get(
            "EDITOR", "vi" if platform.system() != "Windows" else "notepad"
        )
        try:
            subprocess.run([editor, str(file_to_edit)], check=False)
        except Exception as e:
            UI.error(f"Failed to open editor '{editor}': {e}")

    def cmd_rebuild_properties(self, project_id=None):
        """Reconstruct/sync properties cleanly, preserving project customizations."""
        root_path = self.manager.detect_project_path(project_id)
        if not root_path:
            return

        paths = self.manager.setup_paths(root_path)
        project_meta = self.manager.read_meta(root_path) or {}

        # Verify environment first (required to construct runtime/DB host updates properly)
        self.manager.verify_runtime_environment(paths)

        is_dry_run = getattr(self.manager.args, "dry_run", False)

        UI.heading(f"Rebuilding Properties for project: {root_path.name}")
        if is_dry_run:
            UI.detail("Running in DRY RUN mode. Showing properties changes:")

        self.sync_common_assets(paths, project_meta=project_meta)

        if not is_dry_run:
            # LDM-#1066: sync_common_assets() mutates project_meta in place
            # (e.g. _configure_captcha, _configure_fast_login, and
            # _persist_resolved_admin_credentials per #1062) -- without this,
            # those mutations were computed correctly but silently dropped,
            # never reaching disk.
            self.manager.write_meta(root_path, project_meta)
            UI.success("Properties successfully rebuilt.")

    def cmd_revert_properties(self, project_id=None):
        """Restore files/portal-ext.properties from original-portal-ext.properties."""
        root_path = self.manager.detect_project_path(project_id)
        if not root_path:
            return

        paths = self.manager.setup_paths(root_path)
        ldm_dir = paths["root"] / ".liferay-docker"
        orig_pe = ldm_dir / "original-portal-ext.properties"
        target_pe = paths["files"] / "portal-ext.properties"

        if not orig_pe.exists():
            UI.die(f"Revert failed: No original properties backup found at {orig_pe}.")
            return

        UI.heading(f"Reverting Properties for project: {root_path.name}")

        import shutil

        try:
            target_pe.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(orig_pe, target_pe)
            UI.success(f"Properties reverted to original version: {target_pe}")
        except Exception as e:
            UI.die(f"Failed to revert properties: {e}")

    def cmd_reset_properties(self, project_id=None):
        """Discard project customizations and rebuild properties purely from layers."""
        root_path = self.manager.detect_project_path(project_id)
        if not root_path:
            return

        paths = self.manager.setup_paths(root_path)
        project_meta = self.manager.read_meta(root_path) or {}

        # Verify environment first
        self.manager.verify_runtime_environment(paths)

        target_pe = paths["files"] / "portal-ext.properties"
        is_dry_run = getattr(self.manager.args, "dry_run", False)

        UI.heading(f"Resetting Properties for project: {root_path.name}")
        if is_dry_run:
            UI.detail("Running in DRY RUN mode. Showing properties reset cascade:")

        temp_backup = None
        if target_pe.exists() and not is_dry_run:
            temp_backup = target_pe.with_suffix(".properties.reset_tmp")
            try:
                shutil.move(str(target_pe), str(temp_backup))
            except Exception as e:
                UI.die(f"Failed to start properties reset: {e}")
                return

        try:
            if is_dry_run:
                # In dry run, temporarily move out project customizations and run dry-run sync
                os.environ["LDM_DRY_RUN"] = "true"
                if target_pe.exists():
                    temp_backup = target_pe.with_suffix(".properties.reset_tmp")
                    shutil.move(str(target_pe), str(temp_backup))
                try:
                    self.sync_common_assets(paths, project_meta=project_meta)
                finally:
                    if temp_backup and temp_backup.exists():
                        shutil.move(str(temp_backup), str(target_pe))
                    os.environ.pop("LDM_DRY_RUN", None)
            else:
                self.sync_common_assets(paths, project_meta=project_meta)
                # LDM-#1066: see matching comment in cmd_rebuild_properties --
                # project_meta mutations from sync_common_assets() were never
                # persisted here either.
                self.manager.write_meta(root_path, project_meta)
                UI.success("Properties successfully reset.")
        finally:
            if temp_backup and temp_backup.exists() and not is_dry_run:
                try:
                    temp_backup.unlink()
                except Exception:
                    pass

    def cmd_env(self, project_id=None):  # noqa: C901, PLR0912, PLR0915
        pid = project_id
        vars_to_apply = getattr(self.manager.args, "vars", [])

        # LDM-#2384: `-s/--service` was parsed and then ignored -- custom_env is
        # applied to the Liferay container only (composer), so `-s my-ext K=V`
        # silently set K on Liferay. Refuse before anything is written and name
        # the route that does reach a service. `-s liferay` names the container
        # custom_env already targets, so it stays accepted as a no-op.
        service = getattr(self.manager.args, "service", None)
        if service and service.lower() != "liferay":
            from ldm_core.workspace.metadata import service_env_prefix

            prefix = service_env_prefix(service)
            # A bare leading word is a project id (resolved below), not a key.
            pairs = [p for p in vars_to_apply if "=" in p] or ["<KEY>=<value>"]
            examples = " ".join(f"{prefix}{p}" for p in pairs)
            UI.die(
                f"'ldm config env' cannot target service '{service}': it only "
                "sets variables on the Liferay container. Nothing was changed.",
                tip=(
                    f"Set it on the host when starting the project instead: "
                    f"{examples} ldm run ...\n"
                    "See 'Service-Specific Targeting': https://github.com/"
                    "peterrichards-lr/liferay-docker-manager/blob/master/docs/"
                    "reference/configuration.md#4-service-specific-targeting"
                ),
            )
        if vars_to_apply and "=" not in vars_to_apply[0] and not pid:
            test_path = self.manager.detect_project_path(vars_to_apply[0])
            if test_path:
                pid = vars_to_apply.pop(0)

        root_path = self.manager.detect_project_path(pid)
        if not root_path:
            return
        paths = self.manager.setup_paths(root_path)
        project_meta = self.manager.read_meta(paths["root"])

        custom_env_val = project_meta.get("custom_env", "{}")
        if isinstance(custom_env_val, dict):
            custom_env = custom_env_val
        else:
            try:
                custom_env = json.loads(custom_env_val or "{}")
            except Exception:
                # Fallback for legacy comma-separated string format
                custom_env = {}
                if isinstance(custom_env_val, str) and custom_env_val:
                    for pair in custom_env_val.split(","):
                        if "=" in pair:
                            k, v = pair.split("=", 1)
                            custom_env[k.strip()] = v.strip()

        if getattr(self.manager.args, "import_env", False):
            for v in self.manager.workspace.get_host_passthrough_env(paths):
                if "=" in v:
                    k, val = v.split("=", 1)
                    custom_env[k] = val
            vars_to_apply = []

        if not vars_to_apply:
            if self.manager.non_interactive:
                # In non-interactive mode, if no vars are provided, we default to --import
                # This enables 'ldm env <pid> -y' to sync all shell vars automatically.
                UI.detail(
                    "No specific variables provided. Syncing all passthrough shell vars..."
                )
                for v in self.manager.workspace.get_host_passthrough_env(paths):
                    if "=" in v:
                        k, val = v.split("=", 1)
                        custom_env[k] = val
            else:
                UI.heading("Environment Variables")
                if custom_env:
                    for k, v in sorted(custom_env.items()):
                        print(f"  {k}={v}")
                passthroughs = self.manager.workspace.get_host_passthrough_env(paths)
                if passthroughs:
                    UI.detail("\nHost Passthrough:")
                    for v in passthroughs:
                        print(f"  {v}")

                key = UI.ask("\nEnter Key (or Enter to apply current shell vars)")
                if not key:
                    # Apply shell vars as promised by the prompt
                    for v in self.manager.workspace.get_host_passthrough_env(paths):
                        if "=" in v:
                            k, val = v.split("=", 1)
                            custom_env[k] = val
                    project_meta["custom_env"] = json.dumps(custom_env)
                    self.manager.write_meta(paths["root"], project_meta)
                    self.manager.runtime.cmd_run(
                        project_id=project_meta.get("container_name")
                        or paths["root"].name,
                        no_up=True,
                        no_wait=True,
                        paths=paths,
                        project_meta=project_meta,
                    )
                    UI.success("Environment variables synchronized from shell.")
                    return

                if "=" in key:
                    k, v = key.split("=", 1)
                    custom_env[k] = v
                else:
                    value = UI.ask(f"Enter Value for {key}")
                    custom_env[key] = value

        if vars_to_apply:
            # Batch update from CLI
            for pair in vars_to_apply:
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if getattr(self.manager.args, "remove", False):
                        custom_env.pop(k, None)
                    else:
                        custom_env[k] = v
                elif getattr(self.manager.args, "remove", False):
                    custom_env.pop(pair, None)

        # Final Commit
        project_meta["custom_env"] = json.dumps(custom_env)
        self.manager.write_meta(paths["root"], project_meta)
        self.manager.runtime.cmd_run(
            project_id=project_meta.get("container_name") or paths["root"].name,
            no_up=True,
            no_wait=True,
            paths=paths,
            project_meta=project_meta,
        )
        UI.success("Environment updated.")

    def cmd_feature(self, project_id=None, enable=None, disable=None):
        """View or manage enabled feature flags for a project."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            UI.die(f"Project '{project_id}' not found.")

        meta = self.manager.read_meta(root)
        current_features = meta.get("features", "").split(",")
        current_features = [f.strip() for f in current_features if f.strip()]

        if enable or disable:
            features_set = set(current_features)
            if enable:
                for f in enable:
                    # Flatten comma-separated input
                    for x in f.split(","):
                        if x.strip():
                            features_set.add(x.strip())

            if disable:
                for f in disable:
                    for x in f.split(","):
                        if x.strip() in features_set:
                            features_set.remove(x.strip())

            meta["features"] = ",".join(sorted(features_set))
            self.manager.write_meta(root, meta)
            UI.success("Project metadata updated with new feature flags.")
            UI.detail(
                "Run 'ldm run' or 'ldm deploy' to apply changes to portal-ext.properties."
            )
            current_features = list(features_set)

        UI.heading(f"Feature Flags for '{root.name}'")
        if not current_features:
            UI.detail("No feature flags explicitly enabled for this project.")
        else:
            for f in sorted(current_features):
                if f.lower() in ["dev", "beta", "release"]:
                    UI.raw(
                        f"  {UI.GREEN}✓{UI.COLOR_OFF} {UI.WHITE}{f}{UI.COLOR_OFF} (UI Visibility)"
                    )
                else:
                    UI.raw(f"  {UI.GREEN}✓{UI.COLOR_OFF} {UI.WHITE}{f}{UI.COLOR_OFF}")

        UI.raw("")

    def cmd_ssl_mode(self, mode, project_id=None, subdomain=None, domain=None):
        """Switch project network routing between hosts-based SSL and share tunnel."""
        from ldm_core.ui import UI

        root_path = self.manager.detect_project_path(project_id)
        if not root_path:
            return

        project_name = root_path.name
        self.manager.setup_paths(root_path)
        project_meta = self.manager.read_meta(root_path) or {}

        # 1. Determine running state
        is_running = False
        container_name = (
            project_meta.get("liferay_container_name")
            or project_meta.get("container_name")
            or project_name
        )
        try:
            import subprocess

            target_name = getattr(self.manager, "target", None) or project_meta.get(
                "target"
            )
            from ldm_core.docker_service import DockerService

            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

            inspect_res = subprocess.run(
                [*docker_prefix, "inspect", "-f", "{{.State.Running}}", container_name],
                capture_output=True,
                text=True,
                check=False,
            )
            is_running = inspect_res.stdout.strip() == "true"
        except Exception:
            is_running = False

        UI.heading(f"Switching SSL Mode to '{mode}' for project: {project_name}")

        # If running, stop (unless --no-restart is passed)
        no_restart = getattr(self.manager.args, "no_restart", False)
        if is_running and not no_restart:
            UI.warning(
                f"Stopping running project container stack '{project_name}' (downtime initiated)..."
            )
            # LDM-#1410: internal step of an SSL mode switch, not the end of a
            # user-facing stop.
            self.manager.runtime.cmd_stop(project_id=project_name, emit_hint=False)

        if mode == "hosts":
            # Switch to local hosts-based SSL
            project_meta["ssl"] = "true"
            # Keep existing host_name if it is not localhost/empty, otherwise default.
            # LDM-#2513: the default is `<project>.localhost`, not
            # `<project>.local` -- `.local` is the mDNS TLD (slow lookups on
            # macOS) and always needed a hosts-file edit, so sudo. A
            # `.localhost` name resolves to loopback with no entry at all.
            from ldm_core.hostnames import is_loopback_name, localhost_name_for

            existing_host = project_meta.get("host_name", "localhost")
            if existing_host == "localhost":
                project_meta["host_name"] = localhost_name_for(project_name)

            self.manager.write_meta(root_path, project_meta)

            # Synchronize environment files (.env)
            target_url = f"https://{project_meta['host_name']}"
            self._sync_env_files(root_path, target_url)
            if not is_loopback_name(project_meta["host_name"]):
                UI.detail(
                    "Tip: You can run 'ldm system fix-hosts' to update your local /etc/hosts file if needed."
                )

        elif mode == "share":
            # Switch to public share tunnel
            project_meta["ssl"] = "false"
            project_meta["host_name"] = "localhost"

            if subdomain:
                project_meta["share_subdomain"] = subdomain
            if domain:
                project_meta["share_domain"] = domain

            self.manager.write_meta(root_path, project_meta)

            # Determine public URL
            sub = subdomain or project_meta.get("share_subdomain") or project_name
            dom = domain or project_meta.get("share_domain") or "lfr-demo.online"
            public_url = f"https://{sub}.{dom}"

            # Synchronize environment files (.env)
            self._sync_env_files(root_path, public_url)

        # 2. Rebuild properties
        self.cmd_rebuild_properties(project_name)

        # 3. Start back up if it was running and not --no-restart
        if is_running and not no_restart:
            UI.detail(
                f"Starting project container stack '{project_name}' in mode '{mode}'..."
            )
            self.manager.runtime.cmd_run(project_id=project_name)

    def _sync_env_files(self, project_path, target_url):
        """Find and update LIFERAY_URL/LIFERAY_PORTAL_URL/AICA_LIFERAY_URL in client extension .env files."""
        from ldm_core.ui import UI

        env_files = list(project_path.rglob(".env"))
        if not env_files:
            return

        import re

        url_patterns = [
            re.compile(r"^(LIFERAY_URL\s*=\s*).*$", re.MULTILINE),
            re.compile(r"^(LIFERAY_PORTAL_URL\s*=\s*).*$", re.MULTILINE),
            re.compile(r"^(AICA_LIFERAY_URL\s*=\s*).*$", re.MULTILINE),
        ]

        updated_count = 0
        for env_file in env_files:
            try:
                content = env_file.read_text(encoding="utf-8")
                new_content = content
                for pattern in url_patterns:
                    new_content = pattern.sub(rf"\g<1>{target_url}", new_content)
                if new_content != content:
                    env_file.write_text(new_content, encoding="utf-8")
                    updated_count += 1
            except Exception as e:
                UI.debug(f"Failed to update env file {env_file}: {e}")

        if updated_count > 0:
            UI.success(
                f"Synchronized Liferay URL configuration in {updated_count} local environment file(s) to: {target_url}"
            )

    def cmd_config_add_container(self, args):  # noqa: C901, PLR0912, PLR0915
        """Interactively add a custom container to the project configuration by inspecting the image."""
        import json
        import subprocess

        from ldm_core.ui import UI

        root = self.manager.detect_project_path(
            getattr(args, "project", None) or getattr(args, "project_flag", None)
        )
        if not root:
            UI.die("Project not found.")

        image_name = args.image
        service_name = args.service_name or image_name.split(":")[0].split("/")[-1]

        project_meta = self.manager.read_meta(root) or {}
        target_name = getattr(self.manager, "target", None) or project_meta.get(
            "target"
        )
        from ldm_core.constants import (
            IMAGE_INSPECT_TIMEOUT,
            IMAGE_PULL_TIMEOUT,
        )
        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        UI.detail(f"Inspecting image '{image_name}'...")
        # LDM-#1332: these bypass BaseHandler.run_command, so the timeout
        # forwarding added in #1306 cannot reach them -- they must be bounded
        # here. `inspect` is a local daemon query and should be near-instant;
        # `pull` is network-bound and is the sharpest case in the audit,
        # because it runs precisely when the image is absent, which is when an
        # unreachable or throttled registry is most likely to stall it. It
        # previously hung with no output and no bound: the exact failure #1306
        # set out to remove.
        try:
            output = subprocess.check_output(
                [*docker_prefix, "image", "inspect", image_name],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=IMAGE_INSPECT_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            UI.error(f"Timed out inspecting image '{image_name}'.")
            UI.info(
                f"  The query was bounded at {IMAGE_INSPECT_TIMEOUT}s. This is a "
                "local daemon call, so a timeout points at the Docker daemon "
                "rather than the network."
            )
            UI.info("  Check with:  docker info")
            UI.die("Cannot inspect the image; refusing to continue.", exit_code=3)
        except subprocess.CalledProcessError:
            UI.detail(
                f"Image '{image_name}' not found on the target. Attempting to pull..."
            )
            # Announced before it blocks: a large pull is slow, and silence
            # here is indistinguishable from a stall.
            UI.info(f"Pulling '{image_name}' (this may take several minutes)...")
            try:
                subprocess.check_call(
                    [*docker_prefix, "pull", image_name],
                    timeout=IMAGE_PULL_TIMEOUT,
                )
                output = subprocess.check_output(
                    [*docker_prefix, "image", "inspect", image_name],
                    text=True,
                    timeout=IMAGE_INSPECT_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                UI.error(f"Timed out pulling image '{image_name}'.")
                UI.info(
                    f"  The pull was bounded at {IMAGE_PULL_TIMEOUT}s "
                    f"({IMAGE_PULL_TIMEOUT // 60} minutes), which is generous "
                    "for a large image. Likely causes:"
                )
                UI.info("  - the registry is unreachable, throttling, or rate-limiting")
                UI.info("  - the Docker daemon is not responding")
                UI.info(
                    f"  Check with:  docker info    and    docker pull {image_name}"
                )
                UI.die("Cannot pull the image; refusing to continue.", exit_code=3)
            except Exception as e2:
                UI.die(f"Failed to inspect or pull image '{image_name}': {e2}")

        data = json.loads(output)[0]
        config = data.get("Config", {})
        exposed_ports = list(config.get("ExposedPorts", {}).keys())
        volumes = (
            list(config.get("Volumes", {}).keys()) if config.get("Volumes") else []
        )

        service_config = {
            "image": image_name,
        }

        # Handle Ports
        if exposed_ports:
            UI.heading("Port Mappings")
            UI.detail(
                f"The image exposes the following ports: {', '.join(exposed_ports)}"
            )
            ports_config = []
            for port in exposed_ports:
                # Ask user for target port
                port_num = port.split("/")[0]
                target = UI.ask(
                    f"Enter host port to bind for exposed port {port} (leave empty to not bind)",
                    default="",
                )
                if target:
                    # Very basic validation could be added here
                    ports_config.append(f"{target}:{port_num}")
            if ports_config:
                service_config["ports"] = ports_config

        # Handle Volumes
        if volumes:
            UI.heading("Volume Mappings")
            UI.detail(f"The image declares the following volumes: {', '.join(volumes)}")
            volumes_config = []
            for vol in volumes:
                bind_path = UI.ask(
                    f"Enter local path or named volume to mount to {vol} (leave empty for ephemeral/anonymous)",
                    default="",
                )
                if bind_path:
                    volumes_config.append(f"{bind_path}:{vol}")
            if volumes_config:
                service_config["volumes"] = volumes_config

        # Ask for Custom Env Vars?
        UI.heading("Environment Variables")
        if UI.confirm("Do you want to add custom environment variables?"):
            env_config = []
            while True:
                env_k = UI.ask("Enter ENV KEY (leave empty to finish)", default="")
                if not env_k:
                    break
                env_v = UI.ask(f"Enter Value for {env_k}")
                env_config.append(f"{env_k}={env_v}")
            if env_config:
                service_config["environment"] = env_config

        # Load existing project meta
        meta = self.manager.read_meta(root)
        custom_containers = meta.get("custom_containers")
        if isinstance(custom_containers, str):
            try:
                custom_containers = json.loads(custom_containers)
            except Exception:
                custom_containers = []
        if not isinstance(custom_containers, list):
            custom_containers = []

        service_config["service_name"] = service_name

        # Remove existing service with same name if any
        custom_containers = [
            c for c in custom_containers if c.get("service_name") != service_name
        ]
        custom_containers.append(service_config)

        meta["custom_containers"] = custom_containers
        self.manager.write_meta(root, meta)

        UI.success(
            f"Added service '{service_name}' to custom containers configuration."
        )
        UI.detail(
            "Run 'ldm run' or 'ldm deploy' to regenerate docker-compose.yml and bring up the updated stack."
        )

    @staticmethod
    def _warn_if_mac_matches_no_interface(node) -> None:
        """Say so when a pinned MAC belongs to none of the node's interfaces.

        LDM-#1780. The post-start guard compares the *container's* MAC against
        the *configured* one, so a typo passes it: LDM pins the wrong value
        faithfully, both agree, and Liferay then refuses the licence. What the
        operator sees is the LDM-#1752 symptom all over again -- healthy
        container, "License registered" in the log, Activation page instead of
        Sign In -- roughly twenty minutes after the mistake was made.

        **Warns, never refuses.** Liferay validates the container's MAC against
        the licence and does not care what the host's interfaces are, so a
        licence bound to a MAC that is not a current NIC is legitimate, if
        unusual. Refusing would block a working configuration to catch a likely
        typo, which is the wrong trade.

        Silent when the node cannot be asked: unreachable is not wrong.
        """
        configured = (getattr(node, "mac_address", "") or "").strip().lower()
        if not configured:
            return

        from ldm_core.config import remote_interface_macs

        # Announced because it is a network round trip the operator did not
        # ask for. Registering a node that is currently stopped is legitimate,
        # and there the SSH ConnectTimeout is paid in full: measured 6s -> 16s
        # on an unroutable host. A silent ten-second pause is indistinguishable
        # from a hang, which is the LDM-#1728 finding applied to a new wait.
        #
        # UI.info, not UI.detail: detail is gated behind --info/--verbose
        # (LDM-#1036), so it would be invisible exactly when it is needed.
        UI.info(
            f"Checking '{node.name}'s interfaces for the pinned MAC "
            f"(up to 10s if the node is unreachable)..."
        )

        interfaces = remote_interface_macs(node)
        if not interfaces:
            return  # could not ask -- say nothing rather than guess

        if configured in interfaces.values():
            return

        listing = ", ".join(f"{n} {m}" for n, m in sorted(interfaces.items()))
        UI.warning(
            f"MAC {configured} matches none of '{node.name}'s interfaces ({listing})."
        )
        UI.detail(
            "Liferay binds the licence to the MAC, so if this is a typo the "
            "container will start healthy, log 'License registered', and serve "
            "the Activation page instead of Sign In. Left as configured -- a "
            "licence bound to a MAC that is not a current interface is valid."
        )

    @staticmethod
    def _describe_target_value(value) -> str:
        """Renders a stored target field for the change announcement."""
        if isinstance(value, bool):
            return "yes" if value else "no"
        return str(value) if value else "(none)"

    def _diff_target_node(self, existing, node, passed: dict):
        """Returns (changes, kept) between the stored node and the resolved one.

        LDM-#1797. `kept` names a field that was *not* passed and holds a
        non-default value -- i.e. exactly what the old replace-everything
        behaviour would have silently discarded. "Did I just lose my MAC pin?"
        is the question this command used to answer wrong, so the answer goes
        on screen rather than into `~/.ldmrc` alone.
        """
        # `unset` is the value a field would have reverted to under that old
        # behaviour -- `TargetNode`'s default. Only a field that differs from
        # it was ever at risk, so only those are worth naming.
        # Keyed on the parameter name, not the display label, so a reworded
        # label cannot silently stop matching the `passed` map.
        fields = (
            ("host", "host", "localhost", existing.host, node.host),
            ("user", "SSH user", "", existing.user, node.user),
            ("key", "SSH key", "", existing.key_path, node.key_path),
            ("mac_address", "MAC pin", "", existing.mac_address, node.mac_address),
            ("default", "default", False, existing.is_default, node.is_default),
        )

        changes: list[str] = []
        kept: list[str] = []
        for field, label, unset, was, now in fields:
            if field not in passed:
                raise KeyError(f"target field {field!r} missing from `passed`")
            if was != now:
                changes.append(
                    f"{label}: {self._describe_target_value(was)} -> "
                    f"{self._describe_target_value(now)}"
                )
            elif passed[field] is None and was != unset:
                kept.append(f"{label} {self._describe_target_value(was)}")
        return changes, kept

    @staticmethod
    def _announce_target_add(
        name: str,
        host: str,
        *,
        is_update: bool,
        changes: list[str],
        kept: list[str],
        context_endpoint: str | None = None,
    ) -> None:
        """An update is never silent (LDM-#1797).

        `UI.info`, not `UI.detail`: detail is gated behind `--info`/`--verbose`
        (LDM-#1036), so this would be invisible in exactly the ordinary
        invocation where the operator needs to see what moved.
        """
        if not is_update:
            UI.success(f"Target node '{name}' ({host}) registered successfully.")
            if context_endpoint:
                UI.info(f"Docker context '{name}' dials {context_endpoint}.")
            return

        if changes:
            UI.success(f"Target node '{name}' ({host}) updated.")
            for change in changes:
                UI.info(f"Changed {change}")
        else:
            # Silence here reads as "it took my flags", which is the misreading
            # that made the old replace-everything behaviour so damaging.
            #
            # "stored settings", not "nothing": the Docker context is rebuilt on
            # every remote add, and the repair for a drifted SSH user (the other
            # half of LDM-#1797) changes the context while `~/.ldmrc` was right
            # all along. Claiming nothing happened there would be false.
            UI.success(
                f"Target node '{name}' ({host}) already matched; "
                f"stored settings unchanged."
            )

        if context_endpoint:
            UI.info(f"Docker context '{name}' rebuilt to dial {context_endpoint}.")

        if kept:
            UI.info(f"Kept {', '.join(kept)} (not passed).")
            UI.info(
                'Pass a flag with an empty value to clear one, e.g. --mac-address "".'
            )

    def cmd_target_add(
        self,
        name: str,
        host: str | None = None,
        user: str | None = None,
        key: str | None = None,
        default: bool | None = None,
        mac_address: str | None = None,
    ) -> None:
        """Handler for 'ldm target add <name> --host <host>'.

        **`add` on an existing node merges** (LDM-#1797). Every parameter
        defaults to `None`, meaning "the flag was not given", and an omitted
        flag keeps whatever the node already has.

        It used to replace. `save_target_node` does
        `raw_targets[target.name] = target.to_dict()`, and this handler built a
        fresh `TargetNode` from only the flags it was passed, so any field not
        re-passed reverted to its default. The documented repair for a wrong
        SSH user --

            ldm target add node-a --host 203.0.113.10 --user ec2-user

        -- therefore reported "registered successfully" and silently destroyed
        the node's `mac_address`. The next `ldm run` booted a container with a
        bridge MAC, Liferay refused the licence, and the operator got the
        LDM-#1752 symptom: healthy container, `License registered` in the log,
        Activation page instead of Sign In. LDM-#1789 exists specifically to
        detect a dropped pin, and this dropped one using the documented command
        during routine maintenance, with no warning.

        **Clearing a value is still expressible, and deliberately so**: pass the
        flag with an empty string. `--mac-address ""` removes a pin,
        `--user ""` removes the SSH user. `None` (absent) and `""` (given, and
        empty) are different inputs, which is what makes "keep" the default
        without making "clear" impossible. `--default` is the exception -- a
        `store_true` flag has no empty spelling, so it can only be *set* here;
        moving the default elsewhere is what `ldm target use <other>` is for.

        An update is never silent: what changed is named, and so is the fact
        that nothing did.
        """
        from ldm_core.config import TargetNode, load_targets, save_target_node

        if not name:
            UI.die(
                "Target name is required (e.g. 'ldm target add win-wsl --host 192.168.1.50')."
            )

        try:
            existing = load_targets().get(name)
        except Exception:
            existing = None

        # For a brand-new node this is simply the field defaults, so both paths
        # resolve through the same expressions below.
        base = existing or TargetNode(name=name)

        resolved_host = (base.host if host is None else host) or "localhost"
        resolved_user = base.user if user is None else user
        resolved_key = base.key_path if key is None else key
        resolved_default = base.is_default if default is None else default
        resolved_mac = (
            base.mac_address
            if mac_address is None
            # LDM-#1752: normalised to lower case so a value typed in upper
            # case does not read as a mismatch against `docker inspect`, which
            # reports lower case.
            else mac_address.strip().lower()
        )

        node = TargetNode(
            name=name,
            host=resolved_host,
            user=resolved_user,
            key_path=resolved_key,
            is_default=resolved_default,
            # Registration time belongs to the original registration, not to
            # the most recent edit of it.
            created_at=base.created_at,
            mac_address=resolved_mac,
        )

        changes, kept = (
            ([], [])
            if existing is None
            else self._diff_target_node(
                existing,
                node,
                passed={
                    "host": host,
                    "user": user,
                    "key": key,
                    "mac_address": mac_address,
                    "default": default,
                },
            )
        )

        save_target_node(node)
        self._warn_if_mac_matches_no_interface(node)

        # Auto-create/update Docker CLI context for remote SSH targets.
        # LDM-#1797: rebuilt from the *resolved* node, so an update that only
        # supplies `--user` still rebuilds the context against the stored host
        # -- which is the whole repair for a context dialling the wrong user.
        context_endpoint: str | None = None
        if not is_local_host(resolved_host):
            ssh_prefix = f"{resolved_user}@" if resolved_user else ""
            endpoint = f"ssh://{ssh_prefix}{resolved_host}"
            context_endpoint = endpoint
            # Add SSH key to ssh-agent if key path provided
            if resolved_key:
                expanded_key = Path(resolved_key).expanduser()
                if expanded_key.exists():
                    run_command(
                        ["ssh-add", str(expanded_key)], check=False, capture_output=True
                    )
            # Add target host key to known_hosts to prevent Docker SSH host key verification failure
            try:
                import subprocess

                ssh_dir = Path.home() / ".ssh"
                ssh_dir.mkdir(parents=True, exist_ok=True)
                scan_res = subprocess.run(
                    ["ssh-keyscan", "-H", resolved_host],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if (
                    scan_res
                    and scan_res.returncode == 0
                    and scan_res.stdout
                    and scan_res.stdout.strip()
                ):
                    with (ssh_dir / "known_hosts").open("a") as kh:
                        kh.write(scan_res.stdout.strip() + "\n")
            except Exception:
                pass

            # Remove existing context if updating
            run_command(
                ["docker", "context", "rm", name], check=False, capture_output=True
            )
            # Create fresh docker context
            run_command(
                ["docker", "context", "create", name, "--docker", f"host={endpoint}"],
                check=False,
                capture_output=True,
            )

        self._announce_target_add(
            name,
            resolved_host,
            is_update=existing is not None,
            changes=changes,
            kept=kept,
            context_endpoint=context_endpoint,
        )

        if resolved_default:
            UI.detail(f"Target node '{name}' set as active global default.")

    def cmd_target_ls(self) -> None:
        """Handler for 'ldm target ls'."""
        from ldm_core.config import load_targets

        targets = load_targets()
        UI.heading("Registered Target Compute Nodes")
        if not targets:
            UI.detail(
                "No custom target nodes registered. Active target: local (localhost)."
            )
            return

        headers = ["TARGET NAME", "HOST / ENDPOINT", "SSH USER", "ACTIVE DEFAULT"]
        rows = []
        for t_name, target in targets.items():
            default_badge = "YES [DEFAULT]" if target.is_default else "NO"
            user_str = target.user or "-"
            rows.append([t_name, target.host, user_str, default_badge])

        UI.table(rows, headers=headers)

    def cmd_target_use(self, name: str) -> None:
        """Handler for 'ldm target use <name>'."""
        from ldm_core.config import set_default_target

        if not name:
            UI.die("Target name is required (e.g. 'ldm target use win-wsl').")

        if set_default_target(name):
            UI.success(f"Switched default target node to '{name}'.")
        else:
            UI.die(
                f"Target node '{name}' not found. Use 'ldm target ls' to view registered nodes."
            )

    def cmd_target_rm(self, name: str) -> None:
        """Handler for 'ldm target rm <name>'."""
        from ldm_core.config import delete_target_node

        if not name:
            UI.die("Target name is required (e.g. 'ldm target rm win-wsl').")

        if name == "local":
            UI.die("Cannot delete built-in 'local' target node.")

        if delete_target_node(name):
            run_command(
                ["docker", "context", "rm", name], check=False, capture_output=True
            )
            UI.success(f"Target node '{name}' removed.")
        else:
            UI.die(f"Target node '{name}' not found.")

    def cmd_target_set(self, name: str) -> None:
        """Handler for 'ldm target set <name>' for active project."""
        from ldm_core.config import load_targets

        if not name:
            UI.die("Target name is required (e.g. 'ldm target set win-wsl').")

        targets = load_targets()
        if name not in targets:
            UI.die(
                f"Target node '{name}' not found. Register it first via 'ldm target add {name}'."
            )

        root = self.manager.detect_project_path(
            getattr(self.manager.args, "project", None)
        )
        meta = self.manager.read_meta(root)
        meta["target"] = name
        self.manager.write_meta(root, meta)
        UI.success(
            f"Assigned project '{root.name}' to execute on target node '{name}'."
        )

    def cmd_target_status(self, name: str = "") -> None:
        """Handler for 'ldm target status [name]'."""
        from ldm_core.config import TargetNode, load_targets
        from ldm_core.diagnostics.doctor import (
            LOW_DISK_THRESHOLD_BYTES,
            measure_engine_free_bytes,
        )
        from ldm_core.docker_service import DockerService
        from ldm_core.utils import is_local_host, run_command

        all_targets = load_targets()
        if name:
            if name not in all_targets:
                UI.die(f"Target node '{name}' not found.")
            targets_to_probe = {name: all_targets[name]}
        else:
            targets_to_probe = all_targets

        UI.heading("Target Compute Nodes Status & Connectivity Probe")
        headers = [
            "TARGET",
            "HOST / ENDPOINT",
            "STATUS",
            "ENGINE VERSION",
            "CPUs / MEMORY",
            "RUNNING CONTAINERS",
            "DISK FREE",
        ]
        rows = []
        drifted: list[tuple[str, TargetNode, str]] = []

        for t_name, target in targets_to_probe.items():
            cmd = [
                *DockerService.get_docker_cmd_prefix(t_name),
                "info",
                "--format",
                "{{.ServerVersion}}|{{.NCPU}}|{{.MemTotal}}|{{.ContainersRunning}}",
            ]
            res = run_command(cmd, check=False, capture_output=True, timeout=15)
            host_display = target.host if target.host else "localhost"
            if res and "|" in res:
                parts = res.strip().split("|")
                version = parts[0] if len(parts) > 0 else "unknown"
                cpus = parts[1] if len(parts) > 1 else "-"
                mem_bytes = (
                    int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                )
                mem_gb = f"{mem_bytes / (1024**3):.1f} GB" if mem_bytes else "-"
                running = parts[3] if len(parts) > 3 else "0"
                status_str = f"{UI.GREEN}ONLINE{UI.COLOR_OFF}"
                # LDM-#2145: `docker info` carries no free-space figure, so
                # this is a second probe -- the same one doctor uses, bounded
                # so one slow node cannot stall the table. A node that fills
                # silently fails as anything but "disk full"; this column is
                # where an operator can see it coming. "-" means unmeasured.
                free = measure_engine_free_bytes(
                    DockerService.get_docker_cmd_prefix(t_name),
                    timeout=20,
                    run=run_command,
                )
                if free is None:
                    disk = "-"
                elif free < LOW_DISK_THRESHOLD_BYTES:
                    disk = f"{UI.YELLOW}{free / (1024**3):.1f} GB (LOW){UI.COLOR_OFF}"
                else:
                    disk = f"{free / (1024**3):.1f} GB"
                rows.append(
                    [
                        t_name,
                        host_display,
                        status_str,
                        f"v{version}",
                        f"{cpus} CPUs / {mem_gb}",
                        running,
                        disk,
                    ]
                )
            else:
                status_str = f"{UI.RED}OFFLINE{UI.COLOR_OFF}"
                rows.append([t_name, host_display, status_str, "-", "-", "-", "-"])

            # LDM-#1346: the probe above dials `docker --context <name>`, whose
            # endpoint Docker stores separately from `~/.ldmrc`. When the two
            # disagree, this table printed the *stored* host beside a result
            # obtained from a different machine -- an OFFLINE against an address
            # that was never contacted. Say so rather than quietly disagreeing
            # with ourselves.
            if not is_local_host(target.host):
                context_host = DockerService.get_context_endpoint_host(t_name)
                if context_host and context_host != target.host:
                    drifted.append((t_name, target, context_host))

        UI.table(rows, headers=headers)

        for t_name, target, context_host in drifted:
            UI.warning(
                f"Target '{t_name}' is registered as {target.host}, but its Docker "
                f"context points at {context_host}. The status above was probed "
                f"against {context_host}."
            )
            fix = f"ldm target add {t_name} --host {target.host}"
            if target.user:
                fix += f" --user {target.user}"
            if target.key_path:
                fix += f" --key {target.key_path}"
            UI.hint(f"Re-register the node to rebuild the context: {fix}")

    def cmd_target_migrate(self, source_target: str, dest_target: str) -> None:
        """Handler for 'ldm target migrate <source> <dest>'."""
        from ldm_core.config import load_targets, sync_project_to_target

        all_targets = load_targets()
        if source_target != "local" and source_target not in all_targets:
            UI.die(f"Source target '{source_target}' not found in target registry.")
        if dest_target != "local" and dest_target not in all_targets:
            UI.die(f"Destination target '{dest_target}' not found in target registry.")

        root = self.manager.detect_project_path(None, for_init=True)
        if not root:
            UI.die("No active project detected to migrate.")

        UI.heading(
            f"Migrating Project '{root.name}' from '{source_target}' to '{dest_target}'"
        )

        meta = self.manager.read_meta(root) or {}
        meta["target"] = source_target
        self.manager.write_meta(root, meta)

        UI.detail("1/5 Creating snapshot of current workload on source node...")
        self.manager.snapshot.cmd_snapshot(name=f"Pre-migration to {dest_target}")

        UI.detail("2/5 Stopping container stack on source node...")
        self.manager.runtime.cmd_down()

        UI.detail("3/5 Syncing workspace state to destination node...")
        if dest_target != "local" and not sync_project_to_target(root, dest_target):
            # LDM-#2139: step 4 below records the project as living on
            # dest_target, and step 5 starts it there. Doing either on the
            # strength of a transfer that failed is what turns a network error
            # into a project pointing at a node missing its files.
            #
            # Refusing is safe precisely here: step 1 took a snapshot, step 2
            # only stopped the stack, and the source node still holds
            # everything. Nothing has been destroyed yet, and the metadata
            # still names the source -- so the operator can retry or start the
            # old node back up. That stops being true one line further down.
            UI.die(
                f"Could not sync '{root.name}' to '{dest_target}'. The project "
                f"has NOT been migrated: it still belongs to '{source_target}' "
                f"and its files are intact there. Fix the transfer and re-run "
                f"the migration.",
                exit_code=3,
            )

        UI.detail("4/5 Reassigning project target metadata...")
        meta["target"] = dest_target
        self.manager.write_meta(root, meta)

        UI.detail("5/5 Starting workload on destination target node...")
        self.manager.runtime.cmd_run()
        UI.success(
            f"Successfully migrated project '{root.name}' to target node '{dest_target}'."
        )
