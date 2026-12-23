import contextlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

from ldm_core.constants import (
    BUILD_INFO,
    GITHUB_DOCS_URL,
    LCP_CLI_DOWNLOAD_URL,
    SCRIPT_DIR,
    VERSION,
)
from ldm_core.diagnostics.completions import detect_shell, is_completion_enabled
from ldm_core.diagnostics.info import _get_env_info
from ldm_core.ui import UI
from ldm_core.utils import (
    check_for_updates,
    get_actual_home,
    helper_container_flags,
    is_continuation_line,
    is_local_host,
    resolve_dependency_version,
    run_command,
    strip_ansi,
    verify_executable_checksum,
    version_to_tuple,
)


def _evaluate_marker(marker_str: str) -> bool:
    """Safely evaluates basic environment markers (e.g. sys_platform == 'darwin') without external libraries."""
    marker_str = marker_str.strip()
    if not marker_str:
        return True

    env = {
        "sys_platform": sys.platform,
        "platform_system": platform.system(),
        "os_name": os.name,
        "python_version": platform.python_version(),
    }

    for k, v in env.items():
        if k in marker_str:
            for op in ["==", "!="]:
                if op in marker_str:
                    left, right = marker_str.split(op, 1)
                    left = left.strip()
                    right = right.strip().strip("'\"")
                    if left == k:
                        if op == "==":
                            return str(v) == right
                        return str(v) != right
    return True


# LDM-#2193: the common/ folder shares configuration with every project; the
# row was labelled "Global Config", which read as search settings only.
SHARED_CONFIG_LABEL = "Shared Config (common/)"


#: LDM-#1095: below this much free space on Docker's own filesystem, a running
#: stack can exhaust the remainder mid-run. LDM-#2145 shares it with the
#: remote-run warning and `ldm target status`, so all three agree on "low".
LOW_DISK_THRESHOLD_BYTES = 3 * 1024 * 1024 * 1024  # 3GB


def measure_engine_free_bytes(docker_prefix=None, timeout=None, run=None):
    """Free bytes on "/" as seen from a throwaway container, or None.

    See `DoctorRunner._check_absolute_disk_space` for why this asks Docker
    rather than the host. `docker_prefix` selects the engine, so a remote
    target's prefix measures the node's disk.

    LDM-#2145: extracted so callers outside doctor can reuse it. `timeout`
    bounds the probe -- a remote engine reached over SSH can stall, and a
    caller on the path of `ldm run` must not wait on it. `run` lets a caller
    pass the `run_command` it resolved itself (handlers resolve it
    function-locally; see LDM-#1409). Every failure -- no output, unparsable
    output, timeout, exception -- returns None: being unable to measure is
    never a reason to block anything.
    """
    run = run or run_command
    docker_prefix = docker_prefix or ["docker"]
    try:
        df_out = run(
            [
                *docker_prefix,
                "run",
                *helper_container_flags("disk-probe"),
                "alpine",
                "df",
                "-P",
                "-k",
                "/",
            ],
            check=False,
            timeout=timeout,
        )
        if not df_out:
            return None
        lines = [line for line in df_out.strip().splitlines() if line.strip()]
        if len(lines) < 2:
            return None
        fields = lines[-1].split()
        if len(fields) < 4 or not fields[3].isdigit():
            return None
        return int(fields[3]) * 1024
    except Exception:
        return None


DOCTOR_JSON_SCHEMA_VERSION = 1


class DoctorRunner:
    """Isolated context for running LDM Doctor checks."""

    def __init__(self, handler, project_id=None, all_projects=False):
        from typing import Any

        self.handler = handler
        self.manager = handler.manager
        self.args = handler.manager.args
        self.project_id = project_id
        self.all_projects = all_projects
        self.results: list[tuple[str, str, Any]] = []
        self.hints: list[dict[str, Any]] = []
        self.project_paths = []
        self.requires_ssl = False
        self.is_wsl = False
        self.arch = "unknown"
        self.host_os = "unknown"
        self.provider = "Unknown"
        self.mount_type = "unknown"
        self.docker_version = None
        # Set while `--json` is producing output: the real stdout (LDM-#2525).
        self._json_out: Any = None

    @staticmethod
    def _expected_router_names(docker_prefix):
        """Router names LDM's own labels ASK the proxy to create.

        LDM-#1989 (second pass): the check reported what LOADED and had no idea
        what to expect, so a project whose client-extension router was never
        produced read as healthy -- "Liferay plus two internal routers" looks
        fine unless something knows a third was asked for.

        Observed exactly that on a live deployment: a client extension running
        on the right network with `traefik.enable=true`, a correct
        `rule=Host(...)` and a `loadbalancer.server.port`, and NO router and no
        service in the runtime table. Not bound to the wrong entrypoint --
        absent. The first pass of this check would have called that healthy.

        Read from the containers' own labels rather than from the generated
        compose: what matters is what the proxy can see right now, and a
        compose file on disk may have been regenerated since the stack started.
        """
        import re

        listed = run_command(
            [*docker_prefix, "ps", "--filter", "label=traefik.enable=true", "-q"],
            check=False,
        )
        if not listed:
            return set()

        expected = set()
        for cid in listed.split():
            labels = run_command(
                [*docker_prefix, "inspect", "-f", "{{json .Config.Labels}}", cid],
                check=False,
            )
            if not labels:
                continue
            try:
                parsed = json.loads(labels)
            except (ValueError, TypeError):
                continue
            for key in parsed or {}:
                match = re.match(r"^traefik\.http\.routers\.([^.]+)\.", str(key))
                if match:
                    expected.add(match.group(1))
        return expected

    def _check_traefik_routers(self, docker_prefix):
        """LDM-#1989: LDM writes Traefik routers and never checked they loaded.

        A client extension whose router did not load returns a bare **404**.
        From outside that is indistinguishable from the wrong hostname
        (LDM-#1984), an extension that never becomes a container so never gets a
        router at all, a missing `/etc/hosts` entry, or a genuine proxy fault.
        Four causes, one symptom, and no command distinguished them.

        Diagnosing one such 404 with an external team took several days and
        multiple test-node cycles, eliminating those causes one round trip at a
        time. `/api/http/routers` answers all of them at once, and the proxy has
        been exposing it the whole time: `infra-compose.yml` starts Traefik with
        `--api.insecure=true`.

        Queried from INSIDE the container rather than over the published port.
        The host port may be remapped, firewalled, or -- on a remote node --
        reachable only through a tunnel that forwards 80 and 443 only. Asking
        the container about itself avoids every one of those.
        """
        probe = run_command(
            [
                *docker_prefix,
                "exec",
                "liferay-proxy-global",
                "wget",
                "-q",
                "-O",
                "-",
                "http://localhost:8080/api/http/routers",
            ],
            check=False,
        )
        if not probe:
            # Absence is not a failure. The proxy may not be running, which the
            # check above already reports, and a Traefik build without wget
            # would look identical -- so say "not determined" rather than
            # implying the routers are missing.
            self.results.append(("Traefik Routers", "Not determined", "warn"))
            return

        try:
            routers = json.loads(probe)
        except (ValueError, TypeError):
            self.results.append(
                ("Traefik Routers", "Unreadable response from the proxy API", "warn")
            )
            return

        if not isinstance(routers, list):
            self.results.append(
                ("Traefik Routers", "Unexpected response shape", "warn")
            )
            return

        # Traefik's own `api@internal` and `dashboard@internal` are always
        # present and tell the user nothing. What matters is the routers the
        # DOCKER provider built from LDM's labels.
        ours = [
            r
            for r in routers
            if isinstance(r, dict) and r.get("provider") != "internal"
        ]
        broken = [r for r in ours if r.get("status") not in (None, "enabled")]

        if broken:
            names = sorted(str(r.get("name", "?")) for r in broken)
            self.results.append(
                (
                    "Traefik Routers",
                    f"{len(ours)} loaded, {len(broken)} not enabled: "
                    f"{', '.join(names[:3])}",
                    "warn",
                )
            )
            self.add_hint(
                "Traefik Routers: a router that is loaded but not enabled "
                "returns 404 for its hostname, which looks identical to a wrong "
                "hostname or a missing router. Inspect it with 'docker exec "
                "liferay-proxy-global wget -qO- "
                "http://localhost:8080/api/http/routers'."
            )
            return

        # LDM-#1989: compare against what the labels ASKED for, BEFORE any
        # early return. A router the provider never produced is invisible to a
        # count of what loaded, and if the only missing one is a client
        # extension the count still reads as healthy.
        #
        # Observed live: an extension running on the right network with
        # `traefik.enable=true`, a correct `rule=Host(...)` and a
        # `loadbalancer.server.port`, and NO router and no service in the
        # runtime table. Not bound to the wrong entrypoint -- absent.
        loaded_names = {
            str(r.get("name", "")).split("@")[0] for r in ours if r.get("name")
        }
        missing = sorted(self._expected_router_names(docker_prefix) - loaded_names)
        if missing:
            self.results.append(
                (
                    "Traefik Routers",
                    f"{len(ours)} loaded, {len(missing)} asked for but ABSENT: "
                    f"{', '.join(missing[:3])}",
                    "warn",
                )
            )
            # The labels are CORRECT in this failure mode, so "check your
            # labels" is the wrong advice. One malformed traefik.* label makes
            # Traefik drop the whole container's configuration rather than that
            # label, and only the proxy's own log says which and why.
            self.add_hint(
                "Traefik Routers: a container carries routing labels the proxy "
                "produced no router from, so its hostname returns 404 while "
                "every label looks correct. The proxy's log names why it "
                "skipped a container -- 'docker logs liferay-proxy-global'. "
                "One malformed traefik.* label drops the WHOLE container's "
                "configuration, not just that label."
            )
            return

        if not ours:
            # Nothing asked for and nothing loaded. Legitimate when no project
            # is running; the comparison above has already ruled out the case
            # where something WAS asked for.
            self.results.append(("Traefik Routers", "No project routers loaded", True))
            return

        # The entrypoints are reported because they are the one thing a labels
        # dump cannot tell you, and a router on the wrong entrypoint 404s while
        # every label looks correct.
        entrypoints = sorted({ep for r in ours for ep in (r.get("entryPoints") or [])})
        detail = f"{len(ours)} loaded"
        if entrypoints:
            detail += f" on {', '.join(entrypoints)}"
        self.results.append(("Traefik Routers", detail, True))

    def _check_filesystem_honours_modes(self):
        """LDM-#1946: measure whether modes take, rather than assuming they do.

        `reclaim_volume_permissions()` shells out to Alpine to chown/chmod a
        project tree. On a filesystem that ignores permissions the command
        succeeds and changes nothing, and until LDM-#1957 the helper reported
        that as success because it answered "did the command run".

        Measured on disposable disk images (macOS `hdiutil`), against an APFS
        control:

            FAT32   msdos, noowners   chmod 750 -> exit 0, mode UNCHANGED
            exFAT   exfat, noowners   chmod 750 -> exit 0, mode UNCHANGED
            APFS    owners enabled    chmod 750 -> 0750, as asked

        **The synthesised mode is 0700, not a permissive one.** The intuitive
        reading -- that a non-POSIX filesystem is permissive so LDM works by
        accident -- is exactly backwards: a container running as uid 1000 is
        locked out of the whole tree.

        macOS and Windows hide this because Docker Desktop translates uids
        regardless of mode. On native Linux with removable media -- the common
        exFAT case -- it fails hard while every diagnostic reports the
        permissions as fixed. The same applies to a POSIX volume with macOS's
        "Ignore ownership on this volume" set, which is off by default on many
        external drives.

        Empirical, never nominal. A filesystem NAME check reports "APFS" and
        misses the ownership-ignored case entirely.

        `0751` is deliberate: it differs from the synthesised `0700` and from
        common defaults (`0755`, `0700`, `0777`), so it cannot pass by
        coincidence. The probe was observed distinguishing all three
        filesystems above, so this guard has a canary known to fail rather than
        assumed to.
        """
        import stat
        import tempfile

        # LDM-#2637: on native Windows Python's chmod sets only the read-only
        # bit, so the probe cannot pass on any filesystem, and the advice it
        # leads to (remount with uid=/gid=) does not exist there. Nor does the
        # problem: as above, Docker Desktop translates ownership regardless of
        # mode. WSL reports linux and keeps the probe -- a drvfs mount such as
        # /mnt/c genuinely discards modes.
        if sys.platform == "win32":
            self.results.append(
                (
                    "Filesystem Modes",
                    "Not applicable (Windows: Docker Desktop manages container permissions)",
                    True,
                )
            )
            return

        probe_root = Path.cwd()
        try:
            with tempfile.TemporaryDirectory(dir=probe_root) as probe_dir:
                target = Path(probe_dir) / "mode-probe"
                target.mkdir()
                target.chmod(0o751)
                actual = stat.S_IMODE(target.stat().st_mode)
        except Exception as e:
            # Never fail the whole doctor run over a probe. An unwritable cwd
            # is a different problem and other checks report it.
            self.results.append(
                ("Filesystem Modes", f"Not determined ({type(e).__name__})", "warn")
            )
            return

        if actual == 0o751:
            self.results.append(("Filesystem Modes", f"Enforced ({probe_root})", True))
            return

        self.results.append(
            (
                "Filesystem Modes",
                f"NOT enforced -- asked 0751, got {oct(actual)} ({probe_root})",
                "warn",
            )
        )
        self.add_hint(
            "Filesystem Modes: this filesystem discards permission changes, so "
            "'ldm start --fix-permissions' and every chmod LDM makes here are "
            "inert. There is no setting that adapts to this -- chmod 777 and "
            "group membership are equally ignored."
        )
        self.add_hint(
            "Move the project to a filesystem that enforces modes, or remount "
            "this one with explicit uid=/gid= options. On macOS, check "
            "'Ignore ownership on this volume' in the volume's Get Info panel."
        )

    def add_hint(self, text, doc=None):
        self.hints.append({"text": text, "doc": doc})

    def _report_missing_shared_config(self, common_dir):
        """The common/ row when the folder does not exist (LDM-#2193).

        It said only "Global Config: Missing", as if the folder held search
        settings alone; anything placed there reaches every project.
        """
        self.results.append(
            (
                SHARED_CONFIG_LABEL,
                f"Missing ({common_dir}): files placed here reach every project; "
                "run 'ldm init-common'",
                "warn",
            )
        )
        self.add_hint(
            f"Run '{UI.WHITE}ldm init-common{UI.COLOR_OFF}' to create the shared "
            "folder and its baseline files.",
            f"{GITHUB_DOCS_URL}/how-to/share_configuration.md",
        )

    # The flags whose own output or side effects cannot share stdout with the
    # `--json` object (LDM-#2525).
    _JSON_INCOMPATIBLE = (
        ("--slug", "slug"),
        ("--ssl", "ssl"),
        ("--fix", "fix"),
        ("--fix-hosts", "fix_hosts"),
        ("--bundle", "bundle"),
    )

    def _json_requested(self):
        return getattr(self.args, "json", False) is True

    def _run_json(self):
        """`--json`: every check, printed as one object (LDM-#2525)."""
        conflicts = [
            flag
            for flag, attr in self._JSON_INCOMPATIBLE
            if getattr(self.args, attr, False) is True
        ]
        if conflicts:
            UI.die(f"--json cannot be combined with {', '.join(conflicts)}.")
        # Every check reports through UI as it goes; all of that goes to
        # stderr so stdout carries exactly one JSON object.
        self._json_out = sys.stdout
        with contextlib.redirect_stdout(sys.stderr):
            self.run()

    def run(self):
        if self._json_requested() and self._json_out is None:
            self._run_json()
            return

        self.arch, self.host_os, self.provider, self.mount_type = _get_env_info(
            self.handler
        )

        if getattr(self.args, "slug", False):
            # Use same slug logic as sync_compatibility.py
            clean_arch = self.arch.lower().replace(" ", "-")
            clean_os = self.host_os.lower().replace(" ", "-").replace("+", "")
            clean_provider = self.provider.lower().replace(" ", "-")
            # LDM-#1907/#1909: identity attributes the CLI cannot see for
            # itself -- its parent shell's edition, and whether this is CI.
            # Both land in the OS component so this slug and the canonical name
            # sync_compatibility.py derives agree. Unset on an ordinary run, so
            # the slug is byte-identical there and no existing row is renamed.
            suffix = (
                os.environ.get("LDM_SLUG_OS_SUFFIX", "")
                .strip()
                .lower()
                .replace(" ", "-")
            )
            if suffix:
                clean_os = f"{clean_os}-{suffix}"
            if (
                os.environ.get("LDM_RUN_CONTEXT", "").strip().lower() == "ci"
                or os.environ.get("GITHUB_ACTIONS") == "true"
            ):
                clean_os = f"{clean_os}-ci"
            print(f"{clean_arch}-{clean_os}-{clean_provider}")
            return

        if getattr(self.args, "ssl", False):
            self._check_ssl_diagnostics()
            return

        UI.heading("LDM Doctor - Environmental Health Check")

        # 0. Early Project Resolve (Optional skip allowed)
        skip_project = getattr(self.args, "skip_project", False)
        check_all = self.all_projects or getattr(self.args, "all", False)

        self.project_paths = []
        self.requires_ssl = False
        if check_all:
            roots = self.handler.manager.find_dxp_roots()
            self.project_paths = [r["path"] for r in roots]
            for r in roots:
                p_meta = self.handler.manager.read_meta(r["path"])
                if str(p_meta.get("ssl", "false")).lower() == "true":
                    self.requires_ssl = True
        elif not skip_project:
            p_path = self.handler.manager.detect_project_path(self.project_id)
            if p_path:
                self.project_paths = [p_path]
                p_meta = self.handler.manager.read_meta(p_path)
                if str(p_meta.get("ssl", "false")).lower() == "true":
                    self.requires_ssl = True

        # Detect WSL early for troubleshooting logic
        self.is_wsl = False
        if platform.system().lower() == "linux":
            try:
                with open("/proc/version") as f:
                    if "microsoft" in f.read().lower():
                        self.is_wsl = True
            except Exception:
                pass

        self._check_tooling_and_integrity()
        self._check_docker_runtime()
        self._check_global_config_and_network()
        self._check_target_ssh_users()
        self._check_project_specific()
        self._check_dangling_and_print()

    def _check_tooling_and_integrity(self):  # noqa: C901, PLR0912, PLR0915
        # 0. Version Check
        v_display = f"v{VERSION}{UI.get_beta_label(VERSION)}"
        if BUILD_INFO:
            v_display += f" ({BUILD_INFO})"

        latest, _ = check_for_updates(VERSION, force=True)
        if latest and version_to_tuple(latest) > version_to_tuple(VERSION):
            self.results.append(
                (
                    "LDM Version",
                    f"{v_display} (v{latest} available - Run 'ldm upgrade')",
                    "warn",
                )
            )
            self.add_hint(
                f"Upgrade LDM from v{VERSION} to v{latest} by running '{UI.WHITE}ldm upgrade{UI.COLOR_OFF}'.",
                f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-troubleshooting-version-loop--integrity-issues",
            )
        else:
            self.results.append(("LDM Version", f"{v_display} (Latest)", True))

        # 0.1 Executable Integrity
        status, ok, detected_version = verify_executable_checksum(VERSION)
        is_source = status == "Source"
        if not status:
            status, ok = "Verification Unavailable", "warn"

        # If the version in memory differs from the one detected in the binary,
        # it means shadowing is occurring. We update the version reporting to reflect this.
        if detected_version != VERSION:
            # Re-check for updates using the ACTUAL binary version
            latest, _ = check_for_updates(detected_version, force=True)
            if latest and version_to_tuple(latest) > version_to_tuple(detected_version):
                self.results[0] = (
                    "LDM Version",
                    f"v{detected_version} (v{latest} available - Run 'ldm upgrade')",
                    "warn",
                )
            else:
                self.results[0] = ("LDM Version", f"v{detected_version} (Latest)", True)

            # Add a shadow warning to the integrity status
            status = f"{status} (Shadowed by {VERSION})"
            ok = "warn" if ok is True else ok

        if ok is False:
            status = f"{status} {UI.WHITE}(Run 'ldm upgrade --repair'){UI.COLOR_OFF}"
            self.add_hint(
                f"Repair your LDM installation by running '{UI.WHITE}ldm upgrade --repair{UI.COLOR_OFF}'.",
                f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-troubleshooting-version-loop--integrity-issues",
            )

        self.results.append(("Executable Integrity", status, ok))

        # 0.2 Executable Path

        try:
            from ldm_core.install_layout import launcher_path

            self.results.append(("Executable Path", str(launcher_path()), True))
        except Exception:
            pass

        # 1. System Info
        self.results.append(("Python Version", sys.version.split()[0], True))
        self.results.append(("Platform", platform.platform(), True))

        # 1.15 Does this filesystem actually enforce permission modes?
        self._check_filesystem_honours_modes()

        # 1.2 Virtual Environment Check
        is_in_venv = (
            sys.prefix != sys.base_prefix
            or hasattr(sys, "real_prefix")
            or "VIRTUAL_ENV" in os.environ
        )
        if is_in_venv:
            self.results.append(("Virtual Environment", "Active (.venv)", True))
        elif is_source:
            self.results.append(("Virtual Environment", "Not Activated", "warn"))
            self.add_hint(
                "Virtual Environment: Running Python globally. It is highly recommended to run inside the virtualenv.",
                f"{GITHUB_DOCS_URL}/how-to/development.md#1-run-from-source-live-development",
            )
            self.add_hint("Run: source .venv/bin/activate")
        else:
            self.results.append(("Virtual Environment", "Not Required (Binary)", True))

        # 1.3 Dependency Integrity Check
        if is_source and (is_in_venv or os.path.exists(".venv")):
            packages = []
            for req_filename in ["requirements.txt", "requirements-dev.txt"]:
                req_file = SCRIPT_DIR / req_filename
                if not req_file.exists():
                    continue
                try:
                    for line in req_file.read_text().splitlines():
                        line = line.strip()
                        if not line or line.startswith("#") or line.startswith("-"):
                            continue

                        parts = line.split(";")
                        # Strip all PEP 440 version specifiers (>=, <=, !=, ~=, >, <, ==)
                        # and PEP 508 extras/URL markers before looking up the package name.
                        name = re.split(r"[><=!~\s@;\[]+", parts[0])[0].strip()

                        if len(parts) > 1:
                            marker_str = parts[1].strip()
                            if not _evaluate_marker(marker_str):
                                continue

                        if name:
                            packages.append((name, req_filename))
                except Exception:
                    pass

            dep_failures = []
            for pkg, _ in packages:
                res, status = _verify_dependency_integrity(self.handler, pkg)
                if status is not True:
                    dep_failures.append((pkg, res, status))

            if dep_failures:
                worst_status = (
                    "error" if any(f[2] == "error" for f in dep_failures) else "warn"
                )
                first_failed_pkg, first_failed_reason, _ = dep_failures[0]
                self.results.append(
                    (
                        "Dependency Integrity",
                        f"Failed ({first_failed_pkg} - {first_failed_reason})",
                        worst_status,
                    )
                )
                self.add_hint(
                    f"Virtual environment dependencies failed integrity verification: {first_failed_pkg} is {first_failed_reason.lower()}.",
                    f"{GITHUB_DOCS_URL}/reference/security.md",
                )
                self.add_hint(
                    f"Re-install dependencies using: {UI.WHITE}pip install --force-reinstall -r requirements.txt{UI.COLOR_OFF}"
                )
            else:
                self.results.append(
                    ("Dependency Integrity", "Verified (All packages OK)", True)
                )

        self._check_gui_dependencies()

        # 1.1 Shell Completion Check
        self._check_shell_completion()

    def _check_shell_completion(self):
        """Whether tab-completion is set up for the user's shell."""
        if is_completion_enabled(self.handler):
            self.results.append(("Shell Completion", "Enabled (Active)", True))
        else:
            # LDM-#2637: PowerShell on Windows, which never sets $SHELL.
            shell = detect_shell()
            if shell in ["bash", "zsh", "fish", "powershell"]:
                self.results.append(
                    ("Shell Completion", f"Not Enabled ({shell})", "warn")
                )
                self.add_hint(
                    f"Enable tab-completion for {shell} by running '{UI.WHITE}ldm completion{UI.COLOR_OFF}'.",
                    f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#3-shell-autocompletion",
                )
            else:
                self.results.append(
                    ("Shell Completion", f"Unsupported ({shell or 'unknown'})", "warn")
                )

    def _check_gui_dependencies(self):
        """Checks if native UI tray dependencies are met."""
        if not getattr(self.args, "detailed", False):
            return

        import sys

        # On Linux, OS-level dependencies are often missing
        if sys.platform.startswith("linux"):
            self.results.append(("Native GUI Tray", "Unsupported (Linux)", "warn"))
            self.add_hint(
                "System Tray GUI: Native tray is not officially supported on Linux due to Wayland/AppIndicator fragmentation. The CLI will gracefully fallback to the Web Dashboard.",
                f"{GITHUB_DOCS_URL}/reference/advanced_cli.md",
            )
            self.add_hint(
                "If you wish to try it, ensure you have AppIndicator GTK3 libraries installed (e.g. `sudo dnf install libappindicator-gtk3` or `sudo apt install libappindicator3-1`)."
            )
            return

        # Check Python imports
        try:
            import pystray  # noqa: F401
            from PIL import Image  # noqa: F401

            self.results.append(("Native GUI Tray", "Ready", True))
        except ImportError as e:
            self.results.append(("Native GUI Tray", "Missing Dependencies", "warn"))
            self.add_hint(
                f"System Tray GUI dependencies failed to load: {e}. The CLI will gracefully fallback to the Web Dashboard.",
                f"{GITHUB_DOCS_URL}/reference/advanced_cli.md",
            )
            if sys.platform == "darwin":
                self.add_hint(
                    "On macOS, if running from a bundle across different Python versions, you may need to install them locally: pip install pystray Pillow"
                )

    def _check_docker_runtime(self):  # noqa: C901, PLR0912, PLR0915
        # LDM-#1090/#1133: an explicit --node/--target means the user wants
        # to know about THAT node's Docker engine, not this machine's local
        # Colima/OrbStack/Docker Desktop setup. Route to a deliberately
        # narrower check that only covers what genuinely reflects the
        # remote engine (version, context, resource allocation) -- the
        # local-machine-only provider-detection heuristics below (Colima/
        # OrbStack/Docker Desktop app versions, WSL socket symlink checks)
        # have no remote equivalent LDM can query and stay local-only.
        explicit_target_name = getattr(self.manager, "target", None)
        if explicit_target_name and explicit_target_name != "local":
            from ldm_core.config import get_active_target

            active_target = get_active_target(explicit_target_name)
            if active_target.name != "local" and active_target.host not in (
                "localhost",
                "127.0.0.1",
                "",
            ):
                self._check_docker_runtime_remote(active_target)
                return

        # 2. Docker Check
        # Perform a silent check first to avoid double error reporting in the UI
        self.docker_version = None
        try:
            import subprocess

            docker_bin = shutil.which("docker")
            if docker_bin:
                res = subprocess.run(
                    [docker_bin, "version", "--format", "{{.Server.Version}}"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0:
                    self.docker_version = res.stdout.strip()
        except Exception:
            pass

        if self.docker_version:
            self.results.append(
                ("Docker Engine", f"Running (v{self.docker_version})", True)
            )

            # 2.0 Docker Context & Provider Check
            try:
                context = (
                    self.handler.manager.run_command(
                        ["docker", "context", "show"], check=False
                    )
                    or ""
                ).strip()
                if context:
                    self.results.append(("Docker Context", context, True))

                # Identify Provider
                if self.is_wsl:
                    if context in ["desktop-linux", "docker-desktop"]:
                        self.provider = "Docker Desktop"
                    elif context == "default":
                        # If default, check if endpoint is local or redirected
                        inspect = self.handler.manager.run_command(
                            ["docker", "context", "inspect", "default"], check=False
                        )
                        if "docker-desktop" in str(inspect).lower():
                            self.provider = "Docker Desktop"
                        else:
                            self.provider = "Native WSL2"
                elif platform.system().lower() == "darwin":
                    if context == "orbstack":
                        self.provider = "OrbStack"
                    else:
                        # On Mac, 'colima' or 'default' (standard socket) is treated as Colima
                        # for LDM's compatibility tracking purposes.
                        self.provider = "Colima"
                elif platform.system().lower() == "windows":
                    # On Windows native, any standard context is Docker Desktop
                    if context in ["default", "desktop-linux", "docker-desktop"]:
                        self.provider = "Docker Desktop"

                self.results.append(("Docker Provider", self.provider, True))

                # Try to get specific self.provider versions
                provider_version = None
                if self.provider == "OrbStack":
                    try:
                        orb_v = self.handler.manager.run_command(
                            ["orb", "version"], check=False
                        )
                        if orb_v and "version" in orb_v.lower():
                            v_match = re.search(r"version\s+([0-9.]+)", orb_v, re.I)
                            if v_match:
                                provider_version = f"v{v_match.group(1)}"
                    except Exception:
                        pass
                elif self.provider == "Colima":
                    try:
                        col_v = self.handler.manager.run_command(
                            ["colima", "version"], check=False
                        )
                        if col_v and "version" in col_v.lower():
                            v_match = re.search(r"version\s+([0-9.]+)", col_v, re.I)
                            if v_match:
                                provider_version = f"v{v_match.group(1)}"
                    except Exception:
                        pass
                elif self.provider == "Docker Desktop":
                    try:
                        # On Mac, check the app bundle
                        if platform.system().lower() == "darwin":
                            plist = "/Applications/Docker.app/Contents/Info.plist"
                            if os.path.exists(plist):
                                v_res = self.handler.manager.run_command(
                                    [
                                        "defaults",
                                        "read",
                                        plist,
                                        "CFBundleShortVersionString",
                                    ],
                                    check=False,
                                )
                                if v_res:
                                    provider_version = f"v{v_res.strip()}"

                        # Fallback/Windows: Try to parse from 'docker version' Server section
                        if not provider_version:
                            dv_res = self.handler.manager.run_command(
                                ["docker", "version"], check=False
                            )
                            # Look for "Server: Docker Desktop 4.x.x"
                            dd_match = re.search(
                                r"Server:\s+Docker Desktop\s+([0-9.]+)",
                                dv_res or "",
                                re.I,
                            )
                            if dd_match:
                                provider_version = f"v{dd_match.group(1)}"
                    except Exception:
                        pass

                if provider_version:
                    self.results.append(
                        (f"{self.provider} Version", provider_version, True)
                    )

                # Proactive Colima SSHFS warning
                if getattr(self, "_colima_mount_not_writable", False):
                    self.add_hint(
                        "Colima: Your mount is not explicitly marked as 'writable'. With 'sshfs', this often causes permission errors.",
                        f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#3-the-ghost-mount-issue",
                    )
                    self.add_hint(
                        "Fix: 'colima stop' then 'colima start --mount [HOME]:w'"
                    )

                # Check for symlinked socket in WSL (Docker Desktop override)
                if self.is_wsl:
                    socket_path = Path("/var/run/docker.sock")
                    if socket_path.is_symlink():
                        target = socket_path.resolve()
                        self.results.append(
                            ("Docker Socket", f"Symlinked to {target.name}", "warn")
                        )
                        self.add_hint(
                            "WSL: Your Docker socket is symlinked, likely by Docker Desktop 'WSL Integration'.",
                            f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-linux--wsl-docker-permissions",
                        )
                        self.add_hint(
                            "To use 'Native' Docker in this distro, disable 'WSL Integration' in Docker Desktop settings and delete the symlink."
                        )
            except Exception:
                pass

            # 2.0.1 Docker Compose Check
            from ldm_core.utils import get_compose_cmd

            compose_bin = get_compose_cmd()
            if compose_bin:
                self.results.append(("Docker Compose", "Plugin v2 Detected", True))
            else:
                self.results.append(("Docker Compose", "Plugin NOT FOUND", False))
                self.add_hint(
                    "LDM requires the Docker Compose V2 plugin. Please install it via your Docker provider settings."
                )

            # 2.1 Docker Credentials Check
            creds_status, creds_ok = _check_docker_creds(self.handler)
            if creds_status:
                self.results.append(("Docker Creds Store", creds_status, creds_ok))

            # 2.2 Docker Resources
            docker_info_raw = run_command(
                ["docker", "info", "--format", "{{json .}}"], check=False
            )
            if docker_info_raw:
                res_results = _check_docker_resources(self.handler, docker_info_raw)
                for comp, stat, ok in res_results:
                    self.results.append((comp, stat, ok))
                    if ok is not True:
                        res_type = "CPU cores" if "CPU" in comp else "RAM"
                        self.add_hint(
                            f"Allocate more {res_type} in your Docker provider settings.",
                            f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#docker-resource-alignment-windowswsl2macos",
                        )
        else:
            # Trigger the detailed error reporting from base.py
            self.handler.manager.check_docker()
            self.results.append(("Docker Engine", "Not reachable", False))
            self.add_hint(
                "If Docker is running but LDM cannot connect, ensure your user is in the 'docker' group.",
                f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-linux--wsl-docker-permissions",
            )
            if self.is_wsl:
                self.add_hint(
                    "WSL: To use Native Docker, run: 'sudo service docker start'",
                    f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-linux--wsl-docker-permissions",
                )
                self.add_hint(
                    "WSL: To use Docker Desktop, ensure 'WSL Integration' is enabled in the Docker Desktop dashboard."
                )

    def _check_docker_runtime_remote(self, active_target):
        """Docker engine checks for an explicit --node/--target.
        Deliberately narrower than _check_docker_runtime's local path: only
        checks that genuinely reflect the remote engine (version, context,
        resource allocation), skipping this-machine-only provider-detection
        heuristics that have no remote equivalent (Colima/OrbStack/Docker
        Desktop app versions, WSL socket symlink checks, credential store)."""
        import subprocess

        self.docker_version = None
        docker_bin = shutil.which("docker")
        try:
            if docker_bin:
                res = subprocess.run(
                    [
                        docker_bin,
                        "--context",
                        active_target.name,
                        "version",
                        "--format",
                        "{{.Server.Version}}",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0:
                    self.docker_version = res.stdout.strip()
        except Exception:
            pass

        engine_label = f"Docker Engine ({active_target.name})"
        if not self.docker_version:
            self.results.append((engine_label, "Not reachable", False))
            self.add_hint(
                f"Could not reach Docker on remote target '{active_target.name}' "
                f"({active_target.host}). Check SSH connectivity and that "
                "Docker is running there.",
            )
            return

        self.results.append((engine_label, f"Running (v{self.docker_version})", True))
        self.results.append(("Docker Context", active_target.name, True))
        self.provider = f"Remote ({active_target.host})"
        self.results.append(("Docker Provider", self.provider, True))

        from ldm_core.docker_service import DockerService

        docker_prefix = DockerService.get_docker_cmd_prefix(active_target.name)
        docker_info_raw = self.handler.manager.run_command(
            [*docker_prefix, "info", "--format", "{{json .}}"], check=False
        )
        if docker_info_raw:
            res_results = _check_docker_resources(self.handler, docker_info_raw)
            for comp, stat, ok in res_results:
                self.results.append((comp, stat, ok))
                if ok is not True:
                    res_type = "CPU cores" if "CPU" in comp else "RAM"
                    self.add_hint(
                        f"Allocate more {res_type} on the remote Docker engine "
                        f"'{active_target.name}'.",
                    )

    def _any_project_uses_ssl(self):
        """True when any LDM project on this machine has SSL enabled (LDM-#2515).

        `requires_ssl` covers only the project doctor was pointed at (or all of
        them under `--all`). Whether mkcert is *needed* is a machine question,
        so every project is consulted. A failure to enumerate them answers
        True: when it cannot be shown that nothing needs mkcert, the existing
        warning stands.
        """
        try:
            for root in self.handler.manager.find_dxp_roots() or []:
                meta = self.handler.manager.read_meta(root["path"]) or {}
                if str(meta.get("ssl", "false")).lower() == "true":
                    return True
        except Exception:
            return True
        return False

    def _check_global_config_and_network(self):  # noqa: C901, PLR0912, PLR0915
        # 3. mkcert Check
        mkcert_status, mkcert_ok, ca_root = check_mkcert(self.handler)

        # 4. Volume Write Test (Proactive detection of RO mounts)
        if self.docker_version and self.project_paths:
            # Test the first project found
            test_path = self.project_paths[0]
            try:
                # We spin up a tiny container and try to touch a file as UID 1000 (Liferay user)
                # This catches the 'VOLUME MOUNT IS READ-ONLY' issue seen in Colima/WSL
                from ldm_core.utils import get_actual_home

                test_path.relative_to(get_actual_home())

                res = self.handler.manager.run_command(
                    [
                        "docker",
                        "run",
                        *helper_container_flags("write-probe"),
                        "-v",
                        f"{test_path}:/test-mount",
                        "alpine",
                        "sh",
                        "-c",
                        "touch /test-mount/.ldm-write-test && rm /test-mount/.ldm-write-test",
                    ],
                    check=False,
                )

                if "Permission denied" in str(res) or "Read-only file system" in str(
                    res
                ):
                    self.results.append(("Volume Permissions", "❌ Read-Only", False))
                    self.add_hint(
                        "Your Docker volume mounts are read-only for the 'liferay' user (UID 1000).",
                        f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#-permission--mount-issues",
                    )
                    if self.provider == "Colima":
                        # Check for custom LaunchAgent setup
                        if (
                            Path(get_actual_home())
                            / "Library/LaunchAgents/com.github.abiosoft.colima.plist"
                        ).exists():
                            self.add_hint(
                                "Detected custom Colima LaunchAgent. Please update your '/usr/local/bin/colima-start-fg' script."
                            )
                            self.add_hint(
                                'Change to: colima start --mount-type virtiofs --mount "$HOME:w"'
                            )
                        else:
                            # Detect architecture
                            self.arch = platform.machine().lower()
                            is_intel = "x86" in self.arch or "i386" in self.arch

                            if self.mount_type == "sshfs":
                                self.add_hint(
                                    "Colima Fix: Your mount type is 'sshfs'. You MUST add ':w' to your mount paths for write access."
                                )
                                self.add_hint(
                                    "Run: 'colima stop' then 'colima start --mount [HOME]:w'"
                                )
                            else:
                                self.add_hint(
                                    "Colima Fix (Standard): 'colima stop' then 'colima start --mount [HOME]:w'"
                                )

                            if is_intel:
                                self.add_hint(
                                    "Note: If performance is poor, try: 'colima stop' then 'colima start --mount [HOME]:w --vm-type=vz'"
                                )
                            else:
                                self.add_hint(
                                    "Colima Fix (Advanced): 'colima stop' then 'colima start --mount [HOME]:w --vm-type=vz --mount-type=virtiofs'",
                                    f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#1-recommended-start-command-apple-silicon",
                                )

                        self.add_hint(
                            "Recommended: Upgrade Colima to the latest version ('brew upgrade colima') for better macOS integration."
                        )

                else:
                    self.results.append(("Volume Permissions", "✅ Writable", True))
            except Exception:
                # Skip if we can't perform the test (e.g. path outside home)
                pass

        # Escalate to error if project requires SSL
        if mkcert_ok == "warn" and self.requires_ssl:
            mkcert_ok = False

        # LDM-#2515: mkcert only matters to a project that uses SSL. With none,
        # its absence (or an uninitialised CA) is neutral, not a warning, so a
        # clean machine running only default projects gets a green doctor. It
        # is set up lazily the first time a project needs SSL.
        mkcert_needed = self.requires_ssl or self._any_project_uses_ssl()
        if mkcert_ok is not True and not mkcert_needed:
            mkcert_status = (
                "Not needed (no project uses SSL)"
                if mkcert_status == "Not installed"
                else f"{mkcert_status} -- not needed, no project uses SSL"
            )
            mkcert_ok = True
        self.mkcert_needed = mkcert_needed

        self.results.append(("mkcert", mkcert_status, mkcert_ok))
        if mkcert_ok is not True:
            if mkcert_status == "Not installed":
                self.add_hint(
                    "Install 'mkcert' to enable local SSL (brew install mkcert / scoop install mkcert / apt install mkcert).",
                    f"{GITHUB_DOCS_URL}/reference/third_party_tools.md#2-mkcert-local-https",
                )
            elif "Permission Denied" in mkcert_status:
                cert_dir = get_actual_home() / "liferay-docker-certs"
                self.add_hint(
                    f"Fix permissions: {UI.WHITE}sudo chown -R $USER {cert_dir.parent}{UI.COLOR_OFF}"
                )
            else:
                self.add_hint(
                    f"Run '{UI.WHITE}mkcert -install{UI.COLOR_OFF}' to initialize the local trust store.",
                    f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-fixing-ssl-trust-issues-mkcert",
                )
        else:
            # Detect WSL
            self.is_wsl = False
            if platform.system().lower() == "linux":
                try:
                    with open("/proc/version") as f:
                        if "microsoft" in f.read().lower():
                            self.is_wsl = True
                except Exception:
                    pass

            if self.is_wsl and mkcert_needed:
                # Check if CAROOT points to Windows
                is_win_ca = ca_root and "/mnt/c/" in ca_root
                if not is_win_ca:
                    self.add_hint(
                        f"[WSL] Your browser won't trust WSL certificates. Run '{UI.WHITE}mkcert -install{UI.COLOR_OFF}' on Windows, then in WSL set: {UI.WHITE}export CAROOT=\"/mnt/c/Users/<user>/AppData/Local/mkcert\"{UI.COLOR_OFF}",
                        f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#windowswsl-mkcert-ssl-not-secure-in-chrome",
                    )
                else:
                    self.add_hint(
                        f"[WSL] To avoid 'Insecure' browser warnings, you must ALSO run '{UI.WHITE}mkcert -install{UI.COLOR_OFF}' on your Windows host (via PowerShell or CMD).",
                        f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#windowswsl-mkcert-ssl-not-secure-in-chrome",
                    )

        # 4. OpenSSL Check
        openssl_status, openssl_ok = _check_openssl(self.handler)
        self.results.append(("OpenSSL", openssl_status, openssl_ok))
        if openssl_ok is not True:
            self.add_hint(
                "Install OpenSSL (available via brew, macports, scoop, or apt).",
                f"{GITHUB_DOCS_URL}/reference/third_party_tools.md#3-openssl",
            )

        # 4.1 Core Orchestration Tools & Path Integrity
        nc_bin = shutil.which("nc")
        ncat_bin = shutil.which("ncat")
        active_nc = nc_bin or ncat_bin

        # telnet, nc/ncat and lcp are deliberately ABSENT here. Each already
        # has a dedicated check below that says what it is FOR -- "Missing
        # (Gogo Shell disabled)", "Missing (Cloud Fetch disabled)" -- and
        # carries a platform-specific install hint. Listing them here as well
        # reported one cause twice, and for telnet and lcp that was two
        # WARNINGS each: a machine missing both showed four warnings for two
        # problems, which overstates how much is wrong.
        tool_list = [
            ("docker", shutil.which("docker")),
            ("mkcert", shutil.which("mkcert")),
            ("openssl", shutil.which("openssl")),
        ]

        # Add Docker Compose (detect if it's the plugin or standalone)
        from ldm_core.utils import get_compose_cmd

        compose_bin = get_compose_cmd()
        if compose_bin:
            tool_list.append(("docker compose", " ".join(compose_bin)))

        # mkcert is optional -- it only gates local SSL -- so its absence is a
        # warning. docker and openssl are not: without them LDM cannot work.
        # LDM-#2515: and when no project uses SSL, not even that.
        optional_tools = {"mkcert"}
        for tool_name, tool_path in tool_list:
            if tool_path:
                self.results.append((f"Path: {tool_name}", str(tool_path), True))
            elif tool_name == "mkcert" and not mkcert_needed:
                self.results.append(
                    (f"Path: {tool_name}", "Not needed (no project uses SSL)", True)
                )
            else:
                self.results.append(
                    (
                        f"Path: {tool_name}",
                        "Not Found",
                        "warn" if tool_name in optional_tools else False,
                    )
                )

        # 4.1.5 Optional Database Clients (Recommended for developers)
        # Note: LDM uses 'docker exec' for snapshots, so local clients are NOT required for LDM operations.
        for db_tool in ["mysql", "psql"]:
            tool_path = shutil.which(db_tool)
            if tool_path:
                self.results.append((f"Client: {db_tool}", str(tool_path), True))
            else:
                self.results.append(
                    (
                        f"Client: {db_tool}",
                        f"{UI.WHITE}Not installed{UI.COLOR_OFF}",
                        "warn",
                    )
                )
                self.add_hint(
                    f"Optional: Install '{db_tool}' on your host to manually inspect databases from outside Docker."
                )

        # 4.2 Legacy Compatibility Checks (Maintain existing summary lines)
        telnet_bin = shutil.which("telnet")
        nc_bin = shutil.which("nc")
        ncat_bin = shutil.which("ncat")  # Nmap's netcat version
        lcp_bin = shutil.which("lcp")

        self.results.append(
            (
                "Tool: telnet",
                "Installed" if telnet_bin else "Missing (Gogo Shell disabled)",
                True if telnet_bin else "warn",
            )
        )
        if not telnet_bin:
            if platform.system().lower() == "windows":
                self.add_hint(
                    "To enable telnet on Windows, run this in an Admin PowerShell: "
                    f"'{UI.WHITE}Enable-WindowsOptionalFeature -Online -FeatureName TelnetClient{UI.COLOR_OFF}'"
                )
            else:
                self.add_hint(
                    "Install telnet for Gogo Shell support (e.g. 'brew install telnet' or 'apt-get install telnet')."
                )

        # Netcat / Ncat check (Deprecated - Log-level sync now uses native file hot-reloading)
        active_nc = nc_bin or ncat_bin
        self.results.append(
            (
                "Tool: netcat (nc/ncat)",
                (
                    "Installed (Deprecated/Unused)"
                    if active_nc
                    else "Missing (Deprecated/Unused - Native file hot-reloads used)"
                ),
                True,
            )
        )

        self.results.append(
            (
                "Tool: lcp cli",
                "Installed" if lcp_bin else "Missing (Cloud Fetch disabled)",
                True if lcp_bin else "warn",
            )
        )
        if not lcp_bin:
            self.add_hint(
                "Install Liferay Cloud CLI for 'cloud-fetch' support.",
                LCP_CLI_DOWNLOAD_URL,
            )

        # 4.2 Liferay Cloud Check
        lcp_status, lcp_ok = _check_lcp_cli(self.handler)
        if lcp_status:
            self.results.append(("Liferay Cloud Auth", lcp_status, lcp_ok))

        # 4.3 Tunnel client (LDM-#1578)
        tunnel_status, tunnel_ok = _check_lfr_tunnel(self.handler)
        if tunnel_status:
            self.results.append(("lfr-tunnel Client", tunnel_status, tunnel_ok))
            path_hint = lfr_tunnel_path_hint(self.manager)
            if path_hint:
                self.add_hint(path_hint)
            elif tunnel_status == "Not installed":
                self.add_hint(
                    "Install lfr-tunnel to share a local instance, or use the "
                    "containerised provider with "
                    "'ldm share --share-provider lfr-tunnel-docker'."
                )

        # 4.2 Project Health (if specific project is being checked)
        if self.project_paths and len(self.project_paths) == 1:
            p_path = self.project_paths[0]
            meta = self.handler.manager.read_meta(p_path)
            if meta:
                is_seeded = str(meta.get("seeded", "false")).lower() == "true"
                s_version = meta.get("seed_version")
                if is_seeded:
                    self.results.append(
                        (
                            "Project Initialization",
                            f"✅ Seeded (v{s_version if s_version else 'unknown'})",
                            True,
                        )
                    )
                else:
                    self.results.append(
                        ("Project Initialization", "Vanilla (Not Seeded)", "warn")
                    )

        # 4.3 Shared Config (common/) Check
        base_path = self.project_paths[0] if self.project_paths else None
        common_dir = self.handler.manager.get_common_dir(base_path)
        search_version = 8  # Default

        if not common_dir.exists():
            self._report_missing_shared_config(common_dir)
        else:
            try:
                import importlib.resources as pkg_resources

                from ldm_core import resources

                pe_file = common_dir / "portal-ext.properties"
                if not pe_file.exists():
                    self.results.append(
                        (
                            SHARED_CONFIG_LABEL,
                            f"Overrides Active (no baseline) at {common_dir}",
                            True,
                        )
                    )
                else:
                    baseline_content = (
                        pkg_resources.files(resources)
                        / "common_baseline"
                        / "portal-ext.properties"
                    ).read_text()
                    if pe_file.read_text().strip() == baseline_content.strip():
                        self.results.append(
                            (
                                SHARED_CONFIG_LABEL,
                                f"Baseline (v{VERSION}) at {common_dir}",
                                True,
                            )
                        )
                    else:
                        prop_status, prop_ok, prop_details = validate_properties_file(
                            self.handler, pe_file
                        )
                        if prop_ok is True:
                            self.results.append(
                                (
                                    SHARED_CONFIG_LABEL,
                                    f"Custom Overrides at {common_dir}",
                                    True,
                                )
                            )
                        else:
                            self.results.append(
                                (
                                    SHARED_CONFIG_LABEL,
                                    f"Invalid Format ({prop_status})",
                                    prop_ok,
                                )
                            )
                            self.add_hint(
                                f"Verify the syntax in '{UI.WHITE}common/portal-ext.properties{UI.COLOR_OFF}'."
                            )
                            if prop_details:
                                for detail in prop_details:
                                    print(
                                        f"  {UI.YELLOW}⚠{UI.COLOR_OFF} [Global] {detail}"
                                    )

                search_inspect = run_command(
                    [
                        "docker",
                        "inspect",
                        "-f",
                        "{{.Config.Image}}",
                        "liferay-search-global",
                    ],
                    check=False,
                )
                search_version = 8
                if search_inspect and ":7." in search_inspect:
                    search_version = 7

                v_id = "elasticsearch7" if search_version == 7 else "elasticsearch8"
                es_main = (
                    common_dir
                    / f"com.liferay.portal.search.{v_id}.configuration.ElasticsearchConfiguration.config"
                )
                es_conn = (
                    common_dir
                    / f"com.liferay.portal.search.{v_id}.configuration.ElasticsearchConnectionConfiguration-REMOTE.config"
                )

                if not es_main.exists() or not es_conn.exists():
                    self.results.append(
                        (
                            "Global Search Config",
                            f"Missing {v_id.upper()} (Run 'ldm init-common')",
                            "warn",
                        )
                    )
                    self.add_hint(
                        f"Run '{UI.WHITE}ldm init-common{UI.COLOR_OFF}' to restore search configuration files."
                    )
                else:
                    msg = f"REMOTE mode ready ({v_id.upper()})"
                    if search_version == 8:
                        compat_main = (
                            common_dir
                            / "com.liferay.portal.search.elasticsearch7.configuration.ElasticsearchConfiguration.config"
                        )
                        if compat_main.exists():
                            msg = "REMOTE mode ready (ES8 + ES7 Compat)"

                    # Project Override Check
                    if self.manager and self.manager.meta:
                        use_sidecar = (
                            str(
                                self.manager.meta.get("use_shared_search", "true")
                            ).lower()
                            == "false"
                        )
                        if use_sidecar:
                            msg = "SIDECAR mode active (Local Project)"

                    self.results.append(("Global Search Config", msg, True))
            except Exception:
                self.results.append((SHARED_CONFIG_LABEL, "Overrides Active", True))

        # 5. Network Check
        if self.docker_version:
            has_net = run_command(
                ["docker", "network", "inspect", "liferay-net"], check=False
            )
            if has_net:
                self.results.append(("Docker Network", "liferay-net exists", True))
            else:
                self.results.append(
                    ("Docker Network", "missing (will be created on run)", "warn")
                )
                self.add_hint(
                    "Shared infrastructure network 'liferay-net' will be created during project startup.",
                    f"{GITHUB_DOCS_URL}/reference/cli/system.md#infra-setup--infra-down--infra-restart-legacy-infra-setup-infra-down-infra-restart",
                )

            # 6. Global Services Check
            search_label = "Global Search (ES8)"
            if search_version == 7:
                search_label = "Global Search (ES7)"

            global_services = [
                ("liferay-proxy-global", "Global SSL Proxy"),
                ("liferay-search-global", search_label),
            ]

            if platform.system().lower() == "darwin":
                global_services.append(("liferay-docker-proxy", "Docker Socket Bridge"))

            # LDM-#1090/#1133/#1165: shared infra resolves to whichever
            # target is active for this invocation (a project on a remote
            # node has its shared search/proxy *on that node*, not always
            # local -- see docs/explanation/remote-node-architecture.md
            # §5), so these health checks must ask the same engine
            # setup_global_search()/setup_global_database() actually use,
            # not always the local daemon.
            infra_target_name = getattr(self.manager, "target", None)
            from ldm_core.docker_service import DockerService

            infra_docker_prefix = DockerService.get_docker_cmd_prefix(infra_target_name)

            for container, label in global_services:
                is_running = run_command(
                    [*infra_docker_prefix, "ps", "-q", "-f", f"name=^{container}$"],
                    check=False,
                )
                if is_running:
                    status = "Running"
                    from typing import Any

                    ok: Any = True

                    # Version check for Global Search
                    if container == "liferay-search-global":
                        from ldm_core.constants import (
                            ELASTICSEARCH7_VERSION,
                            ELASTICSEARCH_VERSION,
                        )

                        # Discover latest tag if not already known
                        tag = None
                        if self.project_paths:
                            first_meta = self.handler.manager.read_meta(
                                self.project_paths[0]
                            )
                            tag = first_meta.get("tag")

                        target_ver = resolve_dependency_version(tag, "elasticsearch")
                        if not target_ver:
                            target_ver = (
                                ELASTICSEARCH_VERSION
                                if search_version == 8
                                else ELASTICSEARCH7_VERSION
                            )

                        running_ver = run_command(
                            [
                                *infra_docker_prefix,
                                "inspect",
                                "-f",
                                "{{.Config.Image}}",
                                container,
                            ],
                            check=False,
                        )
                        if running_ver and target_ver not in running_ver:
                            status = f"Running (OUTDATED: {running_ver.split(':')[-1]})"
                            ok = False
                            self.add_hint(
                                f"Your Global Search container is outdated. Please run '{UI.WHITE}ldm infra-restart --search{UI.COLOR_OFF}'."
                            )

                    if container == "liferay-docker-proxy":
                        # Deliberately always local, unlike the rest of this
                        # loop: this macOS-only socket bridge (see the
                        # platform.system() == "darwin" guard above where
                        # this entry is added) is a concept specific to
                        # *this* orchestrating machine's Docker Desktop/
                        # Colima setup -- a remote Linux target has no
                        # equivalent to redirect to.
                        inspect = run_command(
                            [
                                "docker",
                                "network",
                                "inspect",
                                "liferay-net",
                                "-f",
                                "{{range .Containers}}{{.Name}} {{end}}",
                            ],
                            check=False,
                        )
                        if container not in (inspect or ""):
                            status = "Isolated (Connect with ldm infra-setup)"
                            ok = "warn"
                            self.add_hint(
                                f"Run '{UI.WHITE}ldm infra-setup{UI.COLOR_OFF}' to reconnect the macOS socket bridge."
                            )

                    if container == "liferay-search-global":
                        try:
                            # 1. Connectivity Check
                            search_res = run_command(
                                [
                                    *infra_docker_prefix,
                                    "exec",
                                    "liferay-search-global",
                                    "curl",
                                    "-s",
                                    "-o",
                                    "/dev/null",
                                    "-w",
                                    "%{http_code}",
                                    "http://localhost:9200",
                                ],
                                check=False,
                            )
                            if search_res not in {"200", "401"}:
                                status = f"Unreachable (HTTP {search_res})"
                                ok = "warn"
                                self.add_hint(
                                    f"Run '{UI.WHITE}ldm infra-restart --search{UI.COLOR_OFF}' if the search cluster is unresponsive."
                                )
                            else:
                                # 2. Disk Watermark / Blocked Indices Check
                                watermark_status = _check_elasticsearch_watermarks(
                                    self.handler,
                                    self.add_hint,
                                    docker_prefix=infra_docker_prefix,
                                )
                                if watermark_status:
                                    status = watermark_status
                                    ok = False
                                _check_orphaned_auto_create_entries(
                                    self.handler.manager.infra,
                                    self.add_hint,
                                    infra_docker_prefix,
                                )
                        except Exception:
                            pass

                    log_status, log_ok = _check_container_health_logs(
                        self.handler,
                        container,
                        add_hint=self.add_hint,
                        target_name=(
                            infra_target_name
                            if container != "liferay-docker-proxy"
                            else None
                        ),
                    )
                    if log_status:
                        status = log_status
                        ok = log_ok

                    self.results.append((label, status, ok))
                else:
                    cmd_hint = "ldm infra-setup"
                    if container == "liferay-search-global":
                        cmd_hint = "ldm infra-setup --search"
                        self.results.append(
                            (
                                label,
                                f"Not running (Run '{cmd_hint}') {UI.WHITE}(Sidecar will be used){UI.COLOR_OFF}",
                                "warn",
                            )
                        )
                    else:
                        self.results.append(
                            (label, f"Not running (Run '{cmd_hint}')", "warn")
                        )
                    self.add_hint(
                        f"Start shared infrastructure by running '{UI.WHITE}{cmd_hint}{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/reference/cli/system.md#infra-setup--infra-down--infra-restart-legacy-infra-setup-infra-down-infra-restart",
                    )

            # 6.9 Which Traefik routers did the proxy actually load?
            self._check_traefik_routers(infra_docker_prefix)

            # 7. Tag Discovery Check
            from ldm_core.constants import API_BASE_DXP
            from ldm_core.utils import discover_latest_tag

            try:
                # Use a cached/quick check for doctor
                latest_tag = discover_latest_tag(
                    API_BASE_DXP, release_type="lts", verbose=False
                )
                if latest_tag:
                    self.results.append(
                        (
                            "Liferay Docker Tags",
                            f"Available (Latest: {latest_tag})",
                            True,
                        )
                    )
                else:
                    self.results.append(
                        (
                            "Liferay Docker Tags",
                            "Unavailable (Discovery failed)",
                            "warn",
                        )
                    )
                    self.add_hint(
                        "Docker Hub API might be rate-limited or unreachable."
                    )
            except Exception as e:
                self.results.append(
                    ("Liferay Docker Tags", f"Error ({str(e)[:30]}...)", "warn")
                )
        else:
            self.results.append(("Docker Network", "Skipped (Engine down)", "warn"))
            self.results.append(
                ("Global Infrastructure", "Skipped (Engine down)", "warn")
            )

    def _check_project_specific(self):  # noqa: C901, PLR0912, PLR0915
        # 7. Project-Specific Check (Optional)
        for p_path in self.project_paths:
            UI.heading(f"Project Health: {p_path.name}")
            meta = self.handler.manager.read_meta(p_path)
            env_args = meta.get("env_args", [])
            blacklisted_prefixes = [
                "LIFERAY_ELASTICSEARCH",
                "LIFERAY_WEB_SERVER",
                "LIFERAY_VIRTUAL_HOSTS",
                "LIFERAY_CLUSTER",
                "LIFERAY_LUCENE",
                "COM_LIFERAY_LXC_DXP",
            ]
            poisoned = [
                arg
                for arg in env_args
                if any(arg.startswith(p) for p in blacklisted_prefixes)
            ]
            if poisoned:
                self.results.append(
                    (
                        f"[{p_path.name}] Metadata",
                        f"Poisoned ({len(poisoned)} legacy vars)",
                        "warn",
                    )
                )
                self.add_hint(
                    f"[{p_path.name}] Clean legacy environment variables by running '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}'.",
                    f"{GITHUB_DOCS_URL}/reference/cli/core.md#config-env-legacy-env",
                )
            else:
                self.results.append((f"[{p_path.name}] Metadata", "Healthy", True))

            self._check_pinned_mac(p_path, meta)

            from ldm_core.handlers.validation import CustomContainerValidator

            custom_containers = meta.get("custom_containers")
            if custom_containers:
                container_errors = CustomContainerValidator.validate_custom_containers(
                    custom_containers
                )
                if container_errors:
                    self.results.append(
                        (
                            f"[{p_path.name}] Custom Containers",
                            f"Invalid ({len(container_errors)} errors)",
                            False,
                        )
                    )
                    self.add_hint(
                        f"[{p_path.name}] Fix the custom container schema errors in your .ldmrc file.",
                    )
                    for err in container_errors:
                        UI.raw(f"  {UI.RED}✗{UI.COLOR_OFF} {err}")
                else:
                    self.results.append(
                        (f"[{p_path.name}] Custom Containers", "Valid", True)
                    )

            if self.handler.manager.require_compose(p_path, silent=True):
                self.results.append(
                    (f"[{p_path.name}] Config", "docker-compose.yml OK", True)
                )
            else:
                self.results.append(
                    (f"[{p_path.name}] Config", "docker-compose.yml MISSING", False)
                )
                self.add_hint(
                    f"[{p_path.name}] Regenerate missing configuration by running '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}'.",
                    f"{GITHUB_DOCS_URL}/reference/cli/core.md#run-alias-up",
                )

            pe_file = p_path / "files" / "portal-ext.properties"
            if pe_file.exists():
                prop_status, prop_ok, prop_details = validate_properties_file(
                    self.handler, pe_file
                )
                self.results.append(
                    (f"[{p_path.name}] Properties", prop_status, prop_ok)
                )
                if prop_ok is not True:
                    self.add_hint(
                        f"[{p_path.name}] Verify syntax in '{UI.WHITE}{p_path.name}/files/portal-ext.properties{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/explanation/properties.md",
                    )
                    if prop_details:
                        for detail in prop_details:
                            UI.raw(f"  {UI.YELLOW}⚠{UI.COLOR_OFF} {detail}")
            else:
                self.results.append(
                    (
                        f"[{p_path.name}] Properties",
                        "portal-ext.properties MISSING",
                        "warn",
                    )
                )

            # --- Liferay Log Health ---
            # LDM-#1090/#1133: this project's own containers may be running
            # on a remote target -- resolve it the same way every other
            # command does (explicit --node, then the project's own pin),
            # instead of always querying the local Docker daemon.
            from ldm_core.docker_service import DockerService
            from ldm_core.utils import sanitize_id

            project_target_name = getattr(self.manager, "target", None) or meta.get(
                "target"
            )
            docker_prefix = DockerService.get_docker_cmd_prefix(project_target_name)
            from ldm_core.config import get_active_target

            _active_project_target = get_active_target(project_target_name)
            is_remote_project = (
                _active_project_target.name != "local"
                and not is_local_host(_active_project_target.host)
            )

            p_id = sanitize_id(
                meta.get("liferay_container_name")
                or meta.get("container_name")
                or p_path.name
            )
            liferay_container = None
            possible_names = [p_id, f"{p_id}-liferay", f"{p_id}-liferay-1"]
            for name in possible_names:
                if run_command(
                    [*docker_prefix, "ps", "-q", "-f", f"name=^{name}$"], check=False
                ):
                    liferay_container = name
                    break

            if liferay_container:
                log_status, log_ok = _check_liferay_health_logs(
                    self.handler, liferay_container, target_name=project_target_name
                )
                self.results.append(
                    (f"[{p_path.name}] Liferay Logs", log_status, log_ok)
                )
                if log_ok is not True:
                    self.add_hint(
                        f"[{p_path.name}] Check detailed Liferay logs by running '{UI.WHITE}ldm logs {p_path.name} liferay{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/reference/cli/core.md#logs",
                    )

            # LDM-#2676: an extension the kernel killed for memory stays down,
            # and its LCP.json is the only place to fix it.
            from ldm_core.runtime.extension_oom import (
                find_extension_oom_kills,
                killed_phrase,
                limit_sentence,
            )

            oom_kills = find_extension_oom_kills(
                sanitize_id(meta.get("container_name") or p_path.name),
                project_target_name,
                run=run_command,
            )
            if oom_kills:
                self.results.append(
                    (
                        f"[{p_path.name}] Extension Memory",
                        "Out of memory: " + ", ".join(k["id"] for k in oom_kills),
                        False,
                    )
                )
                for kill in oom_kills:
                    self.add_hint(
                        f"[{p_path.name}] '{kill['id']}' {killed_phrase(kill)}. "
                        f'{limit_sentence(kill)} Raise "memory" there '
                        f"and run '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}' again.",
                        f"{GITHUB_DOCS_URL}/how-to/client_extensions.md",
                    )

            osgi_config_dir = p_path / "osgi" / "configs"

            # Smart Detection based on Liferay Version
            is_es8 = self.handler.manager.parse_version(meta.get("tag")) >= (2024, 1, 0)
            es_ver = "8" if is_es8 else "7"

            es_main_conf = (
                osgi_config_dir
                / f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConfiguration.config"
            )
            es_conn_conf = (
                osgi_config_dir
                / f"com.liferay.portal.search.elasticsearch{es_ver}.configuration.ElasticsearchConnectionConfiguration.config"
            )

            use_shared_search = (
                str(meta.get("use_shared_search", "false")).lower() == "true"
            )
            configs_exist = es_main_conf.exists() and es_conn_conf.exists()
            configs_partial = es_main_conf.exists() or es_conn_conf.exists()

            if use_shared_search:
                if configs_exist:
                    self.results.append(
                        (f"[{p_path.name}] OSGi Search", "REMOTE mode detected", True)
                    )
                elif configs_partial:
                    self.results.append(
                        (f"[{p_path.name}] OSGi Search", "Partial / Incomplete", "warn")
                    )
                    self.add_hint(
                        f"[{p_path.name}] Ensure both Elasticsearch configs exist in '{UI.WHITE}osgi/configs/{UI.COLOR_OFF}'."
                    )
                else:
                    self.results.append(
                        (
                            f"[{p_path.name}] OSGi Search",
                            "REMOTE mode (via ENV vars)",
                            True,
                        )
                    )
            elif configs_exist:
                self.results.append(
                    (
                        f"[{p_path.name}] OSGi Search",
                        "REMOTE mode (Custom OSGi Configs)",
                        True,
                    )
                )
            elif configs_partial:
                self.results.append(
                    (
                        f"[{p_path.name}] OSGi Search",
                        "Partial / Incomplete (Custom Configs)",
                        "warn",
                    )
                )
                self.add_hint(
                    f"[{p_path.name}] Ensure both custom Elasticsearch configs exist in '{UI.WHITE}osgi/configs/{UI.COLOR_OFF}'."
                )
            else:
                self.results.append(
                    (f"[{p_path.name}] OSGi Search", "SIDECAR mode active", "warn")
                )
                self.add_hint(
                    f"[{p_path.name}] Enable global search by running '{UI.WHITE}ldm migrate-search {p_path.name}{UI.COLOR_OFF}'.",
                    f"{GITHUB_DOCS_URL}/reference/cli/system.md#infra-migrate-search-legacy-migrate-search",
                )

            # 7.2.3 LCP.json Validation (Extensions)
            for lcp_file in p_path.rglob("LCP.json"):
                # Avoid validating LCP.json in the project root if it's not a service
                # (Standard Liferay Cloud workspaces have a root LCP.json)
                rel_path = lcp_file.relative_to(p_path)
                lcp_status, lcp_ok, lcp_errors = validate_lcp_json(
                    self.handler, lcp_file
                )
                self.results.append(
                    ("Extension Config", f"{lcp_status} ({rel_path})", lcp_ok)
                )
                if lcp_errors:
                    for err in lcp_errors:
                        UI.raw(f"  {UI.YELLOW}⚠{UI.COLOR_OFF} {err}")
                self._check_erc_list(p_path, lcp_file)

            # 7.2.4 License Check
            self._check_project_license(p_path, meta)

            host_name = meta.get("host_name", "localhost")
            ssl_enabled = str(meta.get("ssl", "false")).lower() == "true"
            ssl_cert_name = meta.get("ssl_cert")

            if ssl_enabled and host_name != "localhost":
                actual_home = get_actual_home()
                cert_dir = actual_home / "liferay-docker-certs"
                cert_file = cert_dir / (ssl_cert_name or f"{host_name}.pem")
                key_file = cert_dir / cert_file.name.replace(".pem", "-key.pem")
                traefik_conf = cert_dir / f"traefik-{host_name}.yml"

                if cert_file.exists() and key_file.exists():
                    cert_status = "Cert & Key OK"
                    from typing import Any

                    ok: Any = True
                    openssl_bin = shutil.which("openssl")
                    if openssl_bin:
                        try:
                            expiry_res = run_command(
                                [
                                    openssl_bin,
                                    "x509",
                                    "-enddate",
                                    "-noout",
                                    "-in",
                                    str(cert_file),
                                ],
                                check=False,
                            )
                            if expiry_res and "notAfter=" in expiry_res:
                                expiry_str = expiry_res.split("=", 1)[1].strip()

                                # Parse OpenSSL date: "Feb 24 10:57:51 2123 GMT"
                                try:
                                    from datetime import datetime

                                    # We try multiple common OpenSSL formats
                                    formats = [
                                        "%b %d %H:%M:%S %Y %Z",
                                        "%b %d %H:%M:%S %Y",
                                    ]
                                    expiry_dt = None
                                    for fmt in formats:
                                        try:
                                            # Strip potential double spaces (sometimes seen in openssl output)
                                            clean_expiry = " ".join(expiry_str.split())
                                            expiry_dt = datetime.strptime(
                                                clean_expiry, fmt
                                            )
                                            break
                                        except Exception:  # nosec B112
                                            continue

                                    if expiry_dt:
                                        now = datetime.now()
                                        diff = expiry_dt - now
                                        days = diff.days

                                        if days < 0:
                                            cert_status = (
                                                f"EXPIRED ({abs(days)} days ago)"
                                            )
                                            ok = False
                                        elif days < 30:
                                            cert_status = (
                                                f"Expires in {days} days! (Renew soon)"
                                            )
                                            ok = "warn"
                                        else:
                                            cert_status = (
                                                f"Valid ({days} days remaining)"
                                            )
                                except Exception:
                                    cert_status = f"Valid until {expiry_str}"
                        except Exception:
                            pass
                    self.results.append((f"[{p_path.name}] SSL Cert", cert_status, ok))
                else:
                    self.results.append(
                        (
                            f"[{p_path.name}] SSL Cert",
                            "Missing (.pem or -key.pem)",
                            False,
                        )
                    )
                    self.add_hint(
                        f"[{p_path.name}] Regenerate SSL certificates by running '{UI.WHITE}ldm run {p_path.name} --force-ssl{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-fixing-ssl-trust-issues-mkcert",
                    )

                if traefik_conf.exists():
                    conf_content = traefik_conf.read_text()
                    expected_cert = f"certFile: /etc/traefik/certs/{host_name}.pem"
                    expected_key = f"keyFile: /etc/traefik/certs/{host_name}-key.pem"

                    if expected_cert in conf_content and expected_key in conf_content:
                        self.results.append(
                            (f"[{p_path.name}] Traefik SSL", "Config OK", True)
                        )
                    else:
                        self.results.append(
                            (f"[{p_path.name}] Traefik SSL", "Invalid Content", "warn")
                        )
                        self.add_hint(
                            f"[{p_path.name}] Regenerate Traefik routing by running '{UI.WHITE}ldm run {p_path.name} --force-ssl{UI.COLOR_OFF}'.",
                            f"{GITHUB_DOCS_URL}/reference/cli/core.md#ssl-defaults-new-projects",
                        )
                else:
                    self.results.append(
                        (f"[{p_path.name}] Traefik SSL", "Config MISSING", False)
                    )
                    self.add_hint(
                        f"[{p_path.name}] Regenerate Traefik routing by running '{UI.WHITE}ldm run {p_path.name} --force-ssl{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/reference/cli/core.md#ssl-defaults-new-projects",
                    )

            compose_file = p_path / "docker-compose.yml"
            if compose_file.exists():
                try:
                    import yaml

                    with open(compose_file) as f:
                        compose_data = yaml.safe_load(f)

                    liferay_service = (compose_data.get("services") or {}).get(
                        "liferay", {}
                    )
                    labels = liferay_service.get("labels", [])
                    label_list = []
                    if isinstance(labels, list):
                        label_list = labels
                    elif isinstance(labels, dict):
                        label_list = [f"{k}={v}" for k, v in labels.items()]

                    p_id = meta.get("container_name") or p_path.name
                    has_net_label = any(
                        "traefik.docker.network=liferay-net" in label
                        for label in label_list
                    )
                    double_prefixed = []
                    for label in label_list:
                        if "=" in label:
                            key = label.split("=", 1)[0]
                            if key.count(p_id) > 1:
                                double_prefixed.append(key)

                    if not has_net_label:
                        self.results.append(
                            (
                                f"[{p_path.name}] Traefik Labels",
                                "Missing Net Label",
                                False,
                            )
                        )
                        self.add_hint(
                            f"[{p_path.name}] Fix Traefik labels by running '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}'.",
                            f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-dns--subdomain-configuration",
                        )
                    elif double_prefixed:
                        self.results.append(
                            (
                                f"[{p_path.name}] Traefik Labels",
                                f"Double Prefixed ({len(double_prefixed)} labels)",
                                "warn",
                            )
                        )
                        for dp in double_prefixed:
                            UI.raw(f"  {UI.YELLOW}⚠{UI.COLOR_OFF} {dp}")
                        self.add_hint(
                            f"[{p_path.name}] Standardize Traefik labels by running '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}'.",
                            f"{GITHUB_DOCS_URL}/reference/cli/core.md",
                        )
                    else:
                        self.results.append(
                            (f"[{p_path.name}] Traefik Labels", "Standardized OK", True)
                        )
                except Exception as e:
                    self.results.append(
                        (
                            f"[{p_path.name}] Traefik Labels",
                            f"Check Failed ({e})",
                            "warn",
                        )
                    )

            dns_res = self.handler.manager.validate_project_dns(p_path)
            dns_ok = dns_res[0]
            unresolved = dns_res[1]
            non_local = dns_res[2]

            # LDM-#2513: a stored bare host name (no dot) predates the
            # normalisation `--host-name` now applies. It is never rewritten
            # silently, so suggest the sudo-free form instead.
            if (
                isinstance(host_name, str)
                and host_name != "localhost"
                and "." not in host_name
            ):
                from ldm_core.hostnames import localhost_name_for

                suggested = localhost_name_for(host_name)
                self.add_hint(
                    f"[{p_path.name}] Host name '{host_name}' has no domain and "
                    f"needs a hosts-file entry. '{suggested}' resolves with none: "
                    f"{UI.WHITE}ldm run {p_path.name} --host-name {suggested}"
                    f"{UI.COLOR_OFF}",
                    f"{GITHUB_DOCS_URL}/reference/networking.md",
                )

            if host_name != "localhost":
                fix_hosts = getattr(self.args, "fix_hosts", False)
                needs_fix = unresolved + [h for h, ip in non_local]

                if dns_ok and not non_local:
                    self.results.append(
                        (
                            f"[{p_path.name}] DNS ({host_name})",
                            "All domains resolve",
                            True,
                        )
                    )
                elif fix_hosts and needs_fix:
                    if self.handler.manager._apply_hosts_fix(
                        needs_fix, project=p_path.name
                    ):
                        self.results.append(
                            (
                                f"[{p_path.name}] DNS ({host_name})",
                                "Fixed (Appended to hosts)",
                                True,
                            )
                        )
                    else:
                        self.results.append(
                            (
                                f"[{p_path.name}] DNS ({host_name})",
                                "Fix failed (Permission denied?)",
                                False,
                            )
                        )
                elif non_local and not unresolved:
                    # Resolves but to an unexpected IP (e.g. 10.0.0.99)
                    ip_list = [f"{h}={ip}" for h, ip in non_local]
                    self.results.append(
                        (
                            f"[{p_path.name}] DNS ({host_name})",
                            f"Non-local IP ({', '.join(ip_list)})",
                            "warn",
                        )
                    )
                    self.add_hint(
                        f"[{p_path.name}] Hostname resolves to an external IP. Point it to 127.0.0.1 in your local hosts file or run '{UI.WHITE}ldm doctor --fix-hosts{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-dns--subdomain-configuration",
                    )
                else:
                    self.results.append(
                        (
                            f"[{p_path.name}] DNS ({host_name})",
                            f"{len(unresolved)} domain(s) unresolved",
                            False,
                        )
                    )
                    self.add_hint(
                        f"[{p_path.name}] Add missing hostnames to your local hosts file or run '{UI.WHITE}ldm doctor --fix-hosts{UI.COLOR_OFF}'.",
                        f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-dns--subdomain-configuration",
                    )
                    for d in unresolved:
                        UI.raw(f"  {UI.RED}×{UI.COLOR_OFF} {d}")

            # 7.2.5 Database Version Check
            db_type = meta.get("db_type", "postgresql")
            if db_type in ["mysql", "postgresql", "mariadb"]:
                db_container = meta.get("db_container_name") or f"{p_id}-db"
                # Check if running
                is_db_running = run_command(
                    [*docker_prefix, "ps", "-q", "-f", f"name=^{db_container}$"],
                    check=False,
                )
                if is_db_running:
                    target_db_ver = resolve_dependency_version(meta.get("tag"), db_type)
                    running_db_ver = run_command(
                        [
                            *docker_prefix,
                            "inspect",
                            "-f",
                            "{{.Config.Image}}",
                            db_container,
                        ],
                        check=False,
                    )
                    if (
                        target_db_ver
                        and running_db_ver
                        and target_db_ver not in running_db_ver
                    ):
                        self.results.append(
                            (
                                f"[{p_path.name}] DB Version",
                                f"OUTDATED ({running_db_ver.split(':')[-1]})",
                                "warn",
                            )
                        )
                        self.add_hint(
                            f"[{p_path.name}] Database image is outdated. Run '{UI.WHITE}ldm run {p_path.name}{UI.COLOR_OFF}' to update."
                        )
                    else:
                        self.results.append(
                            (f"[{p_path.name}] DB Version", "Up to date", True)
                        )

            # 7.2.6 Mount Integrity Check
            try:
                # Detect if the project is located on a Windows mount in WSL
                # This is a major source of permission and performance issues
                is_wsl_mount = False
                if platform.system().lower() == "linux" and "/mnt/" in str(
                    p_path.resolve()
                ):
                    is_wsl_mount = True

                if is_wsl_mount:
                    self.results.append(
                        (
                            f"[{p_path.name}] Mount Integrity",
                            "WSL Mount (/mnt/c) Detected",
                            False,
                        )
                    )
                    self.add_hint(
                        f"[{p_path.name}] Using Windows-mounted paths (/mnt/c) in WSL2 causes severe permission and performance issues with Liferay. "
                        f"Move your project to the native Linux filesystem (e.g. ~/repos/{p_path.name}).",
                        f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#-linux--wsl-docker-permissions",
                    )
                elif platform.system().lower() == "darwin" and not is_remote_project:
                    # LDM-#1090/#1133: this check writes a token to a LOCAL
                    # host path and verifies it appears inside the
                    # container via bind mount -- meaningless (and always a
                    # false-positive "BROKEN") for a remote project, whose
                    # container bind-mounts from the *remote* host's
                    # filesystem, not this one.
                    if liferay_container:
                        import uuid

                    token_val = f"DOCTOR_LIVE_{uuid.uuid4().hex[:8]}"
                    deploy_dir = p_path / "deploy"
                    token_file = deploy_dir / ".ldm_doctor_check"

                    try:
                        with contextlib.suppress(PermissionError, OSError):
                            deploy_dir.mkdir(parents=True, exist_ok=True)
                        from ldm_core.utils import safe_write_text

                        safe_write_text(token_file, token_val)
                        verify_res = run_command(
                            [
                                "docker",
                                "exec",
                                liferay_container,
                                "cat",
                                "/opt/liferay/deploy/.ldm_doctor_check",
                            ],
                            check=False,
                        )

                        if token_val in (verify_res or ""):
                            self.results.append(
                                (f"[{p_path.name}] Mounts", "Live (OK)", True)
                            )
                        else:
                            self.results.append(
                                (f"[{p_path.name}] Mounts", "BROKEN", False)
                            )
                            self.add_hint(
                                f"[{p_path.name}] Ensure Docker has permission to share your home directory.",
                                f"{GITHUB_DOCS_URL}/tutorials/quick_start.md#3-the-ghost-mount-issue",
                            )
                    finally:
                        if token_file.exists():
                            token_file.unlink()
                else:
                    self.results.append(
                        (f"[{p_path.name}] Mounts", "Verified on start", True)
                    )
            except Exception:
                pass

    def _check_erc_list(self, p_path, lcp_file):
        """Warn when a config-node microservice's LCP.json lacks its ERC list.

        LDM-#2407. A warning, never a failure, and only for an ABSENT
        variable. A present list that omits a declared ERC is usually
        deliberate, so it is a verbose-only detail. See `erc_list_gap`.
        """
        from ldm_core.workspace.metadata import (
            describe_erc_list_gap,
            erc_list_gap,
        )

        try:
            gap = erc_list_gap(lcp_file.parent)
        except Exception:
            return
        if not gap:
            return
        label = lcp_file.parent.relative_to(p_path).as_posix()
        summary, tip = describe_erc_list_gap(gap, label)
        if gap["listed"] is not None:
            UI.detail(f"[{p_path.name}] {summary}")
            return
        self.results.append(
            (f"[{p_path.name}] OAuth ERC List", f"Missing ({label})", "warn")
        )
        self.add_hint(
            f"[{p_path.name}] {summary} {tip}",
            f"{GITHUB_DOCS_URL}/how-to/client_extensions.md"
            "#oauth-applications-must-be-listed-in-lcpjson",
        )

    def _check_project_license(self, p_path, meta):
        """Report the project's licence, and say where a missing one goes.

        LDM-#2443: a package no longer carries its publisher's licence, so a
        project imported from one is unlicensed until the consumer adds their
        own key. The hint says so, with the absolute path to put it in.

        The image is resolved the way the composer resolves it: a CE project
        stores `portal: "true"` with a bare tag, so `meta["tag"]` alone never
        contains "portal" and CE was reported as a missing licence.
        """
        from ldm_core.handlers.license import (
            is_restored_from_package,
            own_licence_locations,
        )

        manager = self.handler.manager
        base_path = self.project_paths[0] if self.project_paths else None
        common_dir = manager.get_common_dir(base_path)
        image = manager.composer._resolve_liferay_image(meta)
        lic_status, lic_ok, lic_details = manager.license.check_license_health(
            {"common": common_dir, **manager.setup_paths(p_path)},
            image_tag=image,
        )
        self.results.append((f"[{p_path.name}] License", lic_status, lic_ok))
        if lic_ok is not True:
            if is_restored_from_package(meta):
                self.add_hint(
                    f"[{p_path.name}] This project was imported from a package, "
                    "which does not carry its publisher's licence: "
                    f"{UI.WHITE}{own_licence_locations(p_path)}{UI.COLOR_OFF}.",
                    f"{GITHUB_DOCS_URL}/reference/cli/core.md#what-a-package-leaves-out",
                )
            else:
                self.add_hint(
                    f"[{p_path.name}] Place a valid DXP license in global '{UI.WHITE}common/{UI.COLOR_OFF}' or '{UI.WHITE}deploy/{UI.COLOR_OFF}'.",
                    f"{GITHUB_DOCS_URL}/how-to/share_configuration.md#2-add-the-file",
                )
        if lic_details:
            for detail in lic_details:
                UI.raw(f"  {UI.CYAN}ℹ{UI.COLOR_OFF} {detail}")

    def _check_pinned_mac(self, p_path, meta):
        """Is the running container still carrying the node's pinned MAC?

        LDM-#1789. `_verify_pinned_mac` runs in the `ldm run` pipeline and
        nowhere else, so it can only catch a pin that failed during a run *this
        client performed*. It cannot see the case that actually bites:

            compose is generated CLIENT-side. An `ldm` older than v2.23.0 has
            no `--mac-address` at all, so running one against a node configured
            for a pin renders a compose file without it, the container takes a
            bridge address, and the command exits 0 saying "started".

        Measured on a real node: configured `06:ff:c5:f9:cf:a5`, container
        `02:42:ac:12:00:03`, exit 0, and no mention of the MAC anywhere in the
        output. That is the original LDM-#1752 symptom -- healthy container,
        `License registered`, Activation page -- reachable purely by using an
        older binary.

        The fix cannot live in the old client, so it lives here: `ldm doctor`
        reads the MAC the container actually has and compares it with the one
        the node is configured for. Re-running a current `ldm run` repairs it,
        which is worth saying, because otherwise the finding is a puzzle rather
        than an instruction.

        Silent unless there is something to report. A project with no target,
        no configured MAC, or no running container has nothing to say.
        """
        target_name = meta.get("target")
        if not target_name or target_name == "local":
            return

        try:
            from ldm_core.config import load_targets

            node = load_targets().get(target_name)
        except Exception:
            return

        expected = (
            (getattr(node, "mac_address", "") or "").strip().lower() if node else ""
        )
        if not expected:
            return

        from ldm_core.docker_service import DockerService
        from ldm_core.utils import liferay_container_of

        container = liferay_container_of(meta)
        actual = DockerService.container_mac_address(container, target_name)

        if actual is None:
            # Unreadable is not wrong -- the container may simply not be
            # running. Saying "mismatch" here would be a false alarm on every
            # stopped project, which is how a check gets ignored.
            return

        if actual == expected:
            self.results.append((f"[{p_path.name}] MAC pin", "Pinned", True))
            return

        self.results.append((f"[{p_path.name}] MAC pin", f"DROPPED ({actual})", "warn"))
        self.add_hint(
            f"[{p_path.name}] The container's MAC is {actual}, not the "
            f"{expected} configured for node '{target_name}'. Liferay's licence "
            f"binds to it, so the portal will serve the Activation page rather "
            f"than Sign In. Compose is generated client-side, so this is what "
            f"an 'ldm' older than v2.23.0 produces against a pinned node. "
            f"Recreate with a current client: "
            f"{UI.WHITE}ldm rm {p_path.name} && ldm run {p_path.name}{UI.COLOR_OFF}.",
        )

    def _check_target_ssh_users(self):
        """Does each remote node's Docker context still dial the user we stored?

        LDM-#1797. A target's SSH user is recorded in two places that nothing
        keeps in step: `~/.ldmrc` holds `user`, and the Docker context holds
        `ssh://<user>@<host>`. `ldm target add` writes both, so they agree at
        the moment it runs -- and afterwards a `docker context update`, a
        hand-edited `~/.ldmrc`, or a context rebuilt by anything other than LDM
        separates them silently.

        Measured on `node-a`:

            context : ssh://ldm-automation@203.0.113.10
            ~/.ldmrc: user=ec2-user
            $ docker --context node-a version
              ldm-automation@203.0.113.10: Permission denied (publickey,...).

        That is the worst shape a failure can take: `ldm target ls` showed a
        correct configuration, the node was genuinely reachable, and every
        command that went through the context failed naming a user the operator
        had never configured. Nothing in LDM said the two disagreed.

        This is the same shape as `_check_pinned_mac` above -- two sources of
        truth for one fact, compared against reality here rather than trusted.
        Local targets have no context and no SSH user, so they are skipped.
        """
        try:
            from ldm_core.config import load_targets

            targets = load_targets()
        except Exception:
            return

        from ldm_core.docker_service import DockerService

        for name, node in targets.items():
            host = getattr(node, "host", "") or ""
            if not host or is_local_host(host):
                continue

            configured = (getattr(node, "user", "") or "").strip()
            if not configured:
                # Nothing was configured, so there is nothing to disagree with.
                # SSH picks the local user and LDM never claimed otherwise.
                continue

            actual = DockerService.get_context_endpoint_user(name)
            if actual is None:
                # No context, unreadable, or not an SSH endpoint. A node may be
                # registered before its context exists; reporting drift here
                # would be a finding on a configuration that is merely absent.
                continue

            if actual == configured:
                self.results.append((f"[{name}] SSH user", "In step", True))
                continue

            dialled = actual or "the local username"
            self.results.append((f"[{name}] SSH user", f"DRIFTED ({dialled})", "warn"))
            self.add_hint(
                f"[{name}] Target '{name}' is configured for SSH user "
                f"'{configured}', but its Docker context dials {dialled}. "
                f"'ldm target ls' shows the configured value while every "
                f"command goes through the context, so this fails as "
                f"'Permission denied (publickey)' naming a user you never "
                f"configured. Rebuild the context: "
                f"{UI.WHITE}ldm target add {name} --user {configured}"
                f"{UI.COLOR_OFF} (other stored settings are kept).",
            )

    def _check_absolute_disk_space(self, docker_prefix=None):
        """LDM-#1095: `docker system df`'s Reclaimable figure only reports
        unused Docker resources -- it says nothing about actual free space,
        and reports nothing at all when the disk is genuinely running out
        (nothing reclaimable, it's just filling up). Confirmed real-world
        failure: images fit an 8GB EC2 root volume (~3.6GB), but the
        running stack (DB/OSGi state/search/document library) consumed the
        remaining headroom mid-run, causing a PostgreSQL PANIC with nothing
        in "reclaimable" to have flagged it.

        Queries free space via a throwaway container's own view of "/"
        rather than the host filesystem directly -- on Docker Desktop/Colima
        (macOS/Windows), Docker's actual storage lives inside a VM with its
        own separate, often far more constrained disk than the host's; a
        host-side shutil.disk_usage() check would silently pass while the
        VM's disk is the one actually full (confirmed directly against a
        real Colima setup during the #1083 investigation this same day).

        `docker_prefix` (e.g. `["docker", "--context", "node-a"]`) redirects
        this to a remote target's engine -- disk space is a property of
        whichever engine you're asking, so an explicit --node/--target
        should reflect that engine's disk, not always the local one.
        """
        # LDM-#2145: the measurement moved to `measure_engine_free_bytes` so
        # the remote-run warning and `ldm target status` ask the same question
        # the same way. This method keeps its reporting unchanged.
        available_bytes = measure_engine_free_bytes(docker_prefix)
        if available_bytes is None:
            return

        available_gb = available_bytes / (1024**3)
        if available_bytes < LOW_DISK_THRESHOLD_BYTES:
            self.results.append(
                (
                    "Disk Space (Available)",
                    f"{available_gb:.1f}GB free",
                    "warn",
                )
            )
            self.add_hint(
                f"Only {available_gb:.1f}GB of absolute free space remains on Docker's "
                "filesystem. This is separate from reclaimable Docker resources -- a "
                "running stack (database, OSGi state, search index, document library) "
                "can consume the remaining headroom mid-run even when nothing is "
                f"reclaimable. Free up space or move to a larger disk before starting "
                "a new project."
            )
        else:
            self.results.append(
                (
                    "Disk Space (Available)",
                    f"{available_gb:.1f}GB free",
                    True,
                )
            )

    # LDM-#1435: where each runtime keeps the disk image backing its VM.
    # Checked in order; the first that exists wins. The user's home volume is
    # the fallback because all three keep their images under it by default.
    _ENGINE_STORAGE_PATHS = (
        "~/.colima",
        "~/.docker/desktop",
        "~/.orbstack",
        "/var/lib/docker",
    )

    def _check_host_disk_space(self, is_remote=False):
        """Checks the HOST filesystem backing Docker's storage (LDM-#1435).

        `_check_absolute_disk_space` asks Docker, deliberately: on Docker
        Desktop, Colima and OrbStack the engine's storage lives in a VM with its
        own, far smaller disk, so a host-side check passes on exactly the
        machines most likely to fail. That reasoning is correct and unchanged.

        It is also only half the picture. The VM's disk is typically a **sparse
        image on the host filesystem**, so the space Docker reports is a promise
        the host may be unable to honour. Measured on a developer machine at one
        moment:

            docker run --rm alpine df -P -h /   ->  77.9 GB free
            df -h /System/Volumes/Data          ->   2.8 GB free, 100% capacity

        The pre-flight passed at 77.9 GB and the run then died with ENOSPC
        (LDM-#1430, LDM-#1429). Neither view is sufficient alone: Docker-only
        misses host exhaustion, host-only misses the VM limit.

        Skipped for a remote target: the engine is on another machine, so this
        host's free space says nothing about it.
        """
        if is_remote:
            return

        min_free_bytes = 3 * 1024 * 1024 * 1024  # 3GB, matching the Docker check
        try:
            path = None
            for candidate in self._ENGINE_STORAGE_PATHS:
                expanded = Path(candidate).expanduser()
                if expanded.exists():
                    path = expanded
                    break
            if path is None:
                # All three runtimes keep their images under the user's home by
                # default, so this is the right fallback rather than "/", which
                # on macOS is a sealed read-only volume and always looks full.
                path = Path.home()

            usage = shutil.disk_usage(path)
        except Exception:
            return

        available_gb = usage.free / (1024**3)
        label = "Disk Space (Host)"
        if usage.free < min_free_bytes:
            self.results.append((label, f"{available_gb:.1f}GB free", "warn"))
            self.add_hint(
                f"Only {available_gb:.1f}GB remains on the host filesystem backing "
                f"Docker's storage ({path}). Docker may report far more free space: "
                "its disk is usually a sparse image on this volume, so what it "
                "reports is a promise the host cannot keep. A run that passes "
                "Docker's own check can still fail with 'No space left on device' "
                "(LDM-#1435)."
            )
        else:
            self.results.append((label, f"{available_gb:.1f}GB free", True))

    def _check_dangling_and_print(self):  # noqa: C901, PLR0912, PLR0915
        # LDM-#1090/#1133: disk space/reclaimable-resources are properties
        # of whichever Docker engine you ask -- redirect both to an
        # explicit --node/--target's engine instead of always the local
        # one, matching _check_docker_runtime's own remote redirect.
        explicit_target_name = getattr(self.manager, "target", None)
        docker_prefix = None
        if explicit_target_name and explicit_target_name != "local":
            from ldm_core.config import get_active_target
            from ldm_core.docker_service import DockerService

            active_target = get_active_target(explicit_target_name)
            if active_target.name != "local" and active_target.host not in (
                "localhost",
                "127.0.0.1",
                "",
            ):
                docker_prefix = DockerService.get_docker_cmd_prefix(active_target.name)

        # 4.4 Dangling Docker Resources Check
        self._check_absolute_disk_space(docker_prefix=docker_prefix)
        # LDM-#1435: and the host volume backing it. `docker_prefix` is only set
        # above when an explicit target resolved to a genuinely remote host, so
        # it doubles as the "is this another machine?" signal -- this host's free
        # space says nothing about a remote engine's.
        self._check_host_disk_space(is_remote=docker_prefix is not None)
        df_out = run_command(
            [*(docker_prefix or ["docker"]), "system", "df", "--format", "{{json .}}"],
            check=False,
        )
        if df_out:
            reclaimable_bytes = 0
            for line in df_out.strip().split("\n"):
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    # Extract Reclaimable space bytes from string (e.g., "7.937GB (99%)" or "437.4MB")
                    reclaim_str = data.get("Reclaimable", "")
                    if reclaim_str:
                        # Extract the size part before the space/parenthesis
                        size_str = reclaim_str.split(" ")[0].upper()

                        # Convert string to bytes
                        multiplier = 1
                        if "GB" in size_str:
                            multiplier = 1073741824
                            size_str = size_str.replace("GB", "")
                        elif "MB" in size_str:
                            multiplier = 1048576
                            size_str = size_str.replace("MB", "")
                        elif "KB" in size_str:
                            multiplier = 1024
                            size_str = size_str.replace("KB", "")
                        elif "B" in size_str:
                            size_str = size_str.replace("B", "")

                        if size_str.replace(".", "", 1).isdigit():
                            reclaimable_bytes += int(float(size_str) * multiplier)

                except Exception:
                    pass

            # If reclaimable space is more than 5GB (5 * 1024 * 1024 * 1024)
            if reclaimable_bytes > 5368709120:
                reclaim_gb = reclaimable_bytes // 1073741824
                self.results.append(
                    (
                        "Disk Space",
                        f"{reclaim_gb}GB reclaimable docker resources",
                        "warn",
                    )
                )
                self.add_hint(
                    f"You have over {reclaim_gb}GB of unused Docker resources. Run '{UI.WHITE}ldm prune{UI.COLOR_OFF}' and '{UI.WHITE}docker system prune --volumes{UI.COLOR_OFF}' to reclaim space and prevent disk watermark issues."
                )

        # Determine subsystem categories
        def get_subsystem(component_name: str) -> str:
            system_comps = {
                "LDM Version",
                "Executable Integrity",
                "Executable Path",
                "Python Version",
                "Platform",
                "Shell Completion",
                "Virtual Environment",
            }
            docker_comps = {
                "Docker Engine",
                "Docker Context",
                "Docker Provider",
                "Docker Socket",
                "Docker Compose",
                "Docker Creds Store",
                "CPU Cores",
                "RAM",
                "Volume Permissions",
                "OpenSSL",
                "Docker Network",
                "Global SSL Proxy",
                "Global Search (ES8)",
                "Global Search (ES7)",
                "Docker Socket Bridge",
                "Liferay Docker Tags",
                "Disk Space",
                "Disk Space (Available)",
            }
            if component_name in system_comps:
                return "system"
            if component_name in docker_comps:
                return "docker"
            if component_name.endswith(" Version") and component_name not in (
                "LDM Version",
                "Python Version",
            ):
                return "docker"
            if (
                component_name.startswith("Path: ")
                or component_name.startswith("Client: ")
                or component_name.startswith("Tool: ")
                or component_name.startswith("Liferay Cloud Auth")
            ):
                return "docker"
            return "project"

        # Categorize results
        categorized: dict[str, list[tuple[str, str, Any]]] = {
            "system": [],
            "docker": [],
            "project": [],
        }
        subsystem_status: dict[str, bool | str] = {
            "system": True,
            "docker": True,
            "project": True,
        }
        all_ok = True
        has_warnings = False

        for component, status, ok in self.results:
            sub = get_subsystem(component)
            categorized[sub].append((component, status, ok))
            if ok is True:
                pass
            elif ok == "warn":
                has_warnings = True
                if subsystem_status[sub] is True:
                    subsystem_status[sub] = "warn"
            else:
                all_ok = False
                subsystem_status[sub] = False

        if self._json_out is not None:
            self._emit_json(get_subsystem, subsystem_status, all_ok)

        # Read filter & verbosity flags
        show_system = getattr(self.args, "system", False)
        show_docker = getattr(self.args, "docker", False)
        show_project = getattr(self.args, "project", False)
        detailed_mode = getattr(self.args, "detailed", False) or getattr(
            self.args, "verbose", False
        )
        has_subsystem_filter = show_system or show_docker or show_project

        # Output Results Table or Dashboard Summary
        if not has_subsystem_filter and not detailed_mode:
            # Print Summary Dashboard View (Default)
            UI.raw("\n--- Environment Health Summary ---")

            def format_dashboard_line(label, status):
                if status is True:
                    color = UI.GREEN
                    icon = "[ OK ]"
                elif status == "warn":
                    color = UI.YELLOW
                    icon = "[WARN]"
                else:
                    color = UI.RED
                    icon = "[FAIL]"
                return f"{color}{icon:<6}{UI.COLOR_OFF} {label}"

            UI.raw(
                format_dashboard_line(
                    "System (Python, Executable, Venv)", subsystem_status["system"]
                )
            )
            UI.raw(
                format_dashboard_line(
                    "Docker (Engine, Compose, Resources)", subsystem_status["docker"]
                )
            )
            UI.raw(
                format_dashboard_line(
                    "Project (Metadata, DNS, Mounts, SSL)", subsystem_status["project"]
                )
            )

            # This view lists only problems, so a check that ran and passed
            # looks exactly like a check that never ran. An external consumer
            # went looking for the filesystem mode check here, did not find
            # it, and reasonably concluded it might not have executed -- it
            # had, and had passed. Saying how many passed makes "silent
            # because healthy" distinguishable from "silent because absent",
            # which is the whole complaint.
            passed = sum(1 for _c, _s, ok in self.results if ok is True)
            total = len(self.results)
            if total:
                UI.raw(
                    f"\n{passed} of {total} checks passed and are not listed "
                    f"individually. Run '{UI.WHITE}ldm doctor --detailed"
                    f"{UI.COLOR_OFF}' to see every check."
                )

            # If there are failures or warnings, print the standard table with only the failing/warning checks
            if not all_ok or has_warnings:
                UI.raw(f"\n{'Component':<35} {'Status':<30}")
                UI.raw("-" * 75)
                for component, status, ok in self.results:
                    if ok is not True:
                        color = UI.YELLOW if ok == "warn" else UI.RED
                        icon = "⚠️ " if ok == "warn" else "❌ "
                        UI.raw(f"{component:<35} {color}{icon} {status}{UI.COLOR_OFF}")
        else:
            # Print Detailed View (Filtered or Full)
            UI.raw(f"\n{'Component':<35} {'Status':<30}")
            UI.raw("-" * 75)

            subsystems_to_show = []
            if has_subsystem_filter:
                if show_system:
                    subsystems_to_show.append("system")
                if show_docker:
                    subsystems_to_show.append("docker")
                if show_project:
                    subsystems_to_show.append("project")
            else:
                subsystems_to_show = ["system", "docker", "project"]

            for sub in subsystems_to_show:
                for component, status, ok in categorized[sub]:
                    if ok is True:
                        color = UI.GREEN
                        icon = "✅ "
                    elif ok == "warn":
                        color = UI.YELLOW
                        icon = "⚠️ "
                    else:
                        color = UI.RED
                        icon = "❌ "
                    UI.raw(f"{component:<35} {color}{icon} {status}{UI.COLOR_OFF}")

        # Print Actionable Hints at the end
        auto_fix_mode = getattr(self.args, "fix", False)
        if self.hints and (detailed_mode or has_subsystem_filter):
            UI.raw(f"\n{UI.CYAN}--- Recommended Actions ---{UI.COLOR_OFF}")
            for h in self.hints:
                padding = UI.get_padding("ℹ")
                UI.raw(f"{UI.CYAN}ℹ{padding}{UI.COLOR_OFF}Fix: {h['text']}")
                if h["doc"]:
                    UI.raw(f"   Doc: {UI.CYAN}{h['doc']}{UI.COLOR_OFF}")
                UI.raw("")

        fixable_commands = []
        if auto_fix_mode and self.hints:
            for h in self.hints:
                if not h.get("text"):
                    continue
                # Remove color codes for reliable regex matching
                clean_text = re.sub(r"\033\[[0-9;]*m", "", str(h["text"]))
                # Look for Run '...' or Run: '...'
                match = re.search(r"Run\s*:?\s*'([^']+)'", clean_text)
                if match:
                    cmd_str = match.group(1)
                    if cmd_str.startswith("ldm ") and cmd_str not in fixable_commands:
                        fixable_commands.append(cmd_str)

        if fixable_commands:
            UI.heading("Auto-Remediation")
            for cmd_str in fixable_commands:
                UI.detail(f"Applying fix: {UI.CYAN}{cmd_str}{UI.COLOR_OFF}")
                # This same LDM, however it was installed (LDM-#2714).
                from ldm_core.install_layout import ldm_self_cmd

                full_cmd = [*ldm_self_cmd(), *cmd_str.split()[1:]]
                # We use os.system or subprocess to run the LDM command
                try:
                    subprocess.run(full_cmd, check=True)
                except subprocess.CalledProcessError:
                    UI.error(f"Auto-fix failed for: {cmd_str}")

        if getattr(self.args, "bundle", False):
            _generate_debug_bundle(self.handler, self.results, self.project_paths)
            sys.exit(0)

        if all_ok and not has_warnings:
            UI.success("Everything looks good! Your environment is ready.")
            sys.exit(0)
        elif all_ok and has_warnings:
            msg = "Some non-critical issues were detected. Check the items above."
            if self.hints and not detailed_mode and not auto_fix_mode:
                msg += f" Run '{UI.WHITE}ldm doctor --detailed{UI.COLOR_OFF}' for troubleshooting hints and fixes."
            UI.warning(msg)
            sys.exit(0)
        else:
            msg = "Critical issues were detected. Check the items above."
            if self.hints and not detailed_mode and not auto_fix_mode:
                msg += f" Run '{UI.WHITE}ldm doctor --detailed{UI.COLOR_OFF}' for troubleshooting hints and fixes."
            if auto_fix_mode:
                msg += f" (Attempted {len(fixable_commands)} auto-fixes)."
            UI.error(msg)
            sys.exit(1)

    @staticmethod
    def _json_status(ok):
        if ok is True:
            return "pass"
        if ok == "warn":
            return "warn"
        return "fail"

    def _emit_json(self, get_subsystem, subsystem_status, all_ok):
        """Print the `ldm system doctor --json` object and exit (LDM-#2525).

        Schema in docs/reference/cli/system.md. Exit codes match the formatted
        view: 0 when nothing failed (warnings included), 1 otherwise.
        """
        # Details and hints go through UI.redact, as the trace log does: this
        # output is made to be pasted into tickets and CI logs, and a check's
        # detail can quote a KEY=value line. UI.redact is also the sanitizer
        # LDM's CodeQL query recognises (.github/codeql/ldm-python-queries).
        checks = [
            {
                "name": strip_ansi(str(component)),
                "subsystem": get_subsystem(component),
                "status": self._json_status(ok),
                "detail": strip_ansi(UI.redact(str(status))),
            }
            for component, status, ok in self.results
        ]
        counts = {"pass": 0, "warn": 0, "fail": 0}
        for check in checks:
            counts[check["status"]] += 1
        overall = "fail" if counts["fail"] else ("warn" if counts["warn"] else "pass")
        payload = {
            "schema_version": DOCTOR_JSON_SCHEMA_VERSION,
            "status": overall,
            "summary": {**counts, "total": len(checks)},
            "subsystems": {
                sub: self._json_status(state) for sub, state in subsystem_status.items()
            },
            "checks": checks,
            # Hints are recorded per run, not per check, so they are reported
            # the same way rather than guessed onto a check.
            "hints": [
                {
                    "text": strip_ansi(UI.redact(str(h.get("text") or ""))),
                    "doc": h.get("doc"),
                }
                for h in self.hints
            ],
            "projects": [str(p) for p in self.project_paths],
        }
        print(json.dumps(payload, indent=2), file=self._json_out, flush=True)
        sys.exit(0 if all_ok else 1)

    def _check_ssl_diagnostics(self):  # noqa: C901, PLR0912, PLR0915
        UI.heading("LDM Doctor - SSL Diagnostics")
        target_domain = getattr(self.args, "domain", None)
        domains_to_check = []

        if target_domain:
            domains_to_check.append(target_domain)
        else:
            UI.detail("Scanning for active projects with SSL enabled...")
            roots = self.handler.manager.find_dxp_roots()
            for r in roots:
                p_meta = self.handler.manager.read_meta(r["path"])
                if str(p_meta.get("ssl", "false")).lower() == "true":
                    host_name = p_meta.get("host_name")
                    if host_name:
                        domains_to_check.append(host_name)

        if not domains_to_check:
            UI.warning(
                "No SSL-enabled projects detected. Pass --domain to explicitly check a domain."
            )
            return

        import socket
        import subprocess

        for domain in set(domains_to_check):
            print(f"\n{UI.BOLD}=== SSL Analysis: {domain} ==={UI.COLOR_OFF}")
            try:
                ip = socket.gethostbyname(domain)
                print(f"🌍 Resolves to: {ip}")
                if ip != "127.0.0.1":
                    UI.warning(
                        f"Domain {domain} does not resolve to 127.0.0.1 locally. It resolves to {ip}. Routing may bypass Traefik."
                    )
            except Exception as e:
                UI.error(f"Failed to resolve {domain}: {e}")
                continue

            print("🔍 Fetching certificate chain...")
            # Use openssl s_client to fetch cert info without external py libs
            cmd = [
                "openssl",
                "s_client",
                "-showcerts",
                "-connect",
                "127.0.0.1:443",
                "-servername",
                domain,
            ]
            try:
                res = subprocess.run(
                    cmd, input=b"", capture_output=True, timeout=5, check=False
                )
                out = res.stdout.decode("utf-8", errors="ignore")

                # Parse subject and issuer from openssl output
                subject = "Unknown"
                issuer = "Unknown"

                for line in out.splitlines():
                    if line.strip().startswith("subject="):
                        subject = line.strip().replace("subject=", "").strip()
                    elif line.strip().startswith("issuer="):
                        issuer = line.strip().replace("issuer=", "").strip()

                if "Unknown" in subject and "Unknown" in issuer:
                    UI.error(
                        "Failed to extract certificate details. Is Traefik running?"
                    )
                    continue

                print(f"📄 Subject: {subject}")
                print(f"🖋  Issuer:  {issuer}")

                if (
                    "CN = TRAEFIK DEFAULT CERT" in subject
                    or "CN=TRAEFIK DEFAULT CERT" in subject
                ):
                    UI.error(
                        "❌ Certificate Mismatch: Traefik is serving its default fallback certificate instead of the project certificate."
                    )

                    if getattr(self.args, "fix", False):
                        UI.detail("Auto-fix: Restarting Traefik proxy...")
                        try:
                            self.manager.infra.cmd_restart_proxy()
                        except Exception as e:
                            UI.error(f"Failed to restart Traefik: {e}")
                    else:
                        print(
                            f"   💡 Hint: Try restarting Traefik: {UI.WHITE}docker restart liferay-proxy-global{UI.COLOR_OFF}"
                        )
                        print(
                            f"   💡 Or run this command with the --fix flag: {UI.WHITE}ldm doctor --ssl --fix{UI.COLOR_OFF}"
                        )
                elif "mkcert development CA" in issuer or "mkcert" in issuer.lower():
                    UI.success(
                        "Certificate is a valid LDM local development certificate."
                    )
                else:
                    UI.detail("Certificate is valid but issued by a third party.")

            except subprocess.TimeoutExpired:
                UI.error("Timeout fetching certificate. Is port 443 open?")
            except Exception as e:
                UI.error(f"Error fetching certificate: {e}")

        print("")


def run_doctor(handler, project_id=None, all_projects=False, fix_hosts=False):
    """Verify host environment health and project dependencies."""
    if fix_hosts and handler.manager and hasattr(handler.manager, "args"):
        handler.manager.args.fix_hosts = True
    runner = DoctorRunner(handler, project_id, all_projects)
    runner.run()


def _verify_dependency_integrity(self, package_name: str) -> tuple[str, str | bool]:
    """Verify the file integrity of a dependency against its RECORD metadata."""
    import base64
    import hashlib

    try:
        dist = distribution(package_name)
    except Exception:
        return "Missing", "error"

    record_content = dist.read_text("RECORD")
    if not record_content:
        return "No RECORD found", "warn"

    for line in record_content.splitlines():
        parts = line.split(",")
        if len(parts) < 3:
            continue

        rel_path, hash_info, _ = parts[0], parts[1], parts[2]
        if not hash_info or not hash_info.startswith("sha256="):
            continue

        expected_hash = hash_info.split("=", 1)[1]
        path: Any
        locate_res = dist.locate_file(rel_path)
        if type(locate_res).__name__ in ("MagicMock", "Mock"):
            path = locate_res
        else:
            path = Path(str(locate_res))

        if not path.exists():
            # We skip missing bin wrappers/metadata files to avoid false positives,
            # but flag any missing Python source files as corrupted.
            if rel_path.endswith(".py"):
                return f"Corrupted: {rel_path} missing", "error"
            continue

        try:
            h = hashlib.sha256()
            h.update(path.read_bytes())
            actual_hash = (
                base64.urlsafe_b64encode(h.digest()).decode("utf-8").rstrip("=")
            )
            if actual_hash != expected_hash:
                return f"Tampered: {rel_path} modified", "error"
        except Exception as e:
            return f"Error reading {rel_path}: {e}", "error"

    return "OK", True


def check_mkcert(self):  # noqa: PLR0911
    """Checks for mkcert installation, root CA trust, and write permissions."""
    try:
        mkcert_bin = shutil.which("mkcert")
        if not mkcert_bin:
            return "Not installed", "warn", None

        ca_root = run_command([mkcert_bin, "-CAROOT"], check=False)
        if not (ca_root and os.path.exists(ca_root) and os.listdir(ca_root)):
            return "Installed (Root CA NOT FOUND)", "warn", ca_root

        # Permission Check for global certs folder
        cert_dir = get_actual_home() / "liferay-docker-certs"
        if cert_dir.exists():
            if not os.access(cert_dir, os.W_OK):
                return (
                    "Installed (Permission Denied to Certs Folder)",
                    "warn",
                    ca_root,
                )
        elif not os.access(cert_dir.parent, os.W_OK):
            return (
                "Installed (Permission Denied to Home Directory)",
                "warn",
                ca_root,
            )

        # Deep check for Root CA trust on macOS
        is_trusted = True
        if platform.system().lower() == "darwin":
            trust_check = run_command(
                ["security", "find-certificate", "-c", "mkcert"],
                check=False,
            )
            if not trust_check:
                is_trusted = False

        if is_trusted:
            return "Installed (Root CA Trusted)", True, ca_root
        return "Installed (NOT TRUSTED)", "warn", ca_root
    except Exception:
        return "Not found in PATH", "warn", None


def _check_openssl(self):
    """Checks for OpenSSL installation."""
    try:
        openssl_version = run_command(["openssl", "version"], check=False)
        if openssl_version:
            return openssl_version, True
        if platform.system().lower() == "windows":
            return (
                "Not found (Install Git for Windows, Scoop, or Chocolatey)",
                False,
            )
        return "Not found", False
    except Exception:
        return "Not found in PATH", False


def _check_lcp_cli(self):
    """Checks for Liferay Cloud CLI installation and authentication."""
    try:
        lcp_bin = shutil.which("lcp")
        if not lcp_bin:
            return "LCP CLI Not Installed", "warn"

        is_auth, _ = self.manager.cloud._is_cloud_authenticated()
        if is_auth:
            return "Logged In", True
        return "Not Logged In (Run 'lcp login')", "warn"
    except Exception:
        return None, None


def describe_tunnel_client(version, mtime_epoch):
    """The doctor line for a resolved lfr-tunnel binary.

    LDM-#1578: `lfr-tunnel -version` prints "lfr-tunnel version v1.48.12" --
    semver and nothing else. No flag exposes a build date, so the only date
    available is the file's mtime, which records the last install or
    self-upgrade. It is labelled "updated" rather than "built" because that is
    what it actually means: the client self-upgrades, so the file is routinely
    not the one that was first installed.

    No staleness threshold is applied. A meaningful one would need the
    gateway's minimum version, and that is a network call this check
    deliberately does not make -- see the wrapper below.
    """
    if not version:
        return "Version unreadable", "warn"

    label = version if str(version).startswith("v") else f"v{version}"
    if mtime_epoch is None:
        return label, True

    when = datetime.fromtimestamp(mtime_epoch).strftime("%Y-%m-%d")
    return f"{label} (updated {when})", True


def _check_lfr_tunnel(self):
    """Presence, version and staleness of the lfr-tunnel client (LDM-#1578).

    Resolution goes through ShareService._resolve_existing_binary() rather than
    a bare shutil.which(), so doctor reports the binary `ldm share` will
    actually use: that helper honours LDM_LFR_TUNNEL_BIN and the `ldmrc`
    `lfr_tunnel_bin` setting as well as PATH. A bare PATH lookup would report
    "Not installed" to anyone who configured a custom path, and would drift
    from `share` over time.

    Offline by design. Comparing against the gateway's floor would need
    `-check-version`, which requires a gateway URL and -- measured -- exits 0
    while failing when it has none, so the answer would be silently absent for
    most users. A raised floor is explained at `ldm share` time instead
    (LDM-#1575).
    """
    try:
        from ldm_core.handlers.share import ShareService

        service = ShareService(self.manager)
        bin_path = service._resolve_existing_binary(quiet=True)
        if not bin_path:
            # LDM-#2562: a client outside the excluded location is reported,
            # never run -- not even for its version.
            refused = _refused_tunnel_client(self.manager)
            if refused:
                return f"Outside the allowed folder, not run ({refused})", "warn"
            return "Not installed", "warn"

        version = service._get_installed_version(bin_path)
        try:
            mtime = Path(bin_path).stat().st_mtime
        except Exception:
            mtime = None
        status, ok = describe_tunnel_client(version, mtime)
        # LDM-#2577: say which client -- it may come from LDM_LFR_TUNNEL_BIN,
        # the ldmrc setting, the excluded folder or PATH.
        status = f"{status} at {bin_path}"
        shadow = _shadowing_tunnel_client(self.manager)
        if shadow and ok is True:
            return f"{status}; 'lfr-tunnel' on PATH is {shadow}", "warn"
        return status, ok
    except Exception:
        return None, None


def _tunnel_overrides(manager):
    env_value = os.environ.get("LDM_LFR_TUNNEL_BIN") or os.environ.get("LFR_TUNNEL_BIN")
    config_value = manager.config.get_global_config().get("lfr_tunnel_bin")
    return env_value, config_value


def _refused_tunnel_client(manager):
    """The first client LDM will not run, or None. Executes nothing."""
    from ldm_core.handlers import tunnel_client_path as tcp

    for source, path in tcp.candidates(*_tunnel_overrides(manager)):
        if not tcp.may_run(source, path):
            return path
    return None


def _shadowing_tunnel_client(manager):
    """A different client that `lfr-tunnel` in a shell would run. LDM-#2562."""
    from ldm_core.handlers import tunnel_client_path as tcp

    return tcp.shadowing_copy()


def lfr_tunnel_path_hint(manager):
    """The fix hint for a refused or shadowing client, or None. LDM-#2562."""
    from ldm_core.handlers import tunnel_client_path as tcp

    try:
        path = _refused_tunnel_client(manager) or _shadowing_tunnel_client(manager)
    except Exception:
        return None
    if not path:
        return None
    _summary, tip = tcp.refusal_text(path)
    return (
        f"The lfr-tunnel client at '{path}' is outside "
        f"'{tcp.excluded_client_path().parent}', so endpoint protection blocks "
        f"it. {tip.replace(chr(10) + '    ', ' ')}"
    )


def _check_orphaned_auto_create_entries(infra, add_hint, docker_prefix):
    """Hints at `action.auto_create_index` entries left by deleted projects.

    LDM-#2318. Liferay writes one per index prefix and never removes it.
    `ldm rm --delete` now removes the deleted project's entry, so what remains
    comes from projects deleted before that, or by hand. Harmless today, so a
    hint rather than a failed check.
    """
    import json

    from ldm_core.utils import (
        auto_create_index_without,
        orphaned_auto_create_prefixes,
        registered_project_names,
    )

    current = infra.auto_create_index_setting(docker_prefix)
    orphans = orphaned_auto_create_prefixes(current, registered_project_names())
    if not orphans:
        return
    body = json.dumps(
        {
            "persistent": {
                "action.auto_create_index": auto_create_index_without(
                    current, set(orphans)
                )
            }
        },
        separators=(",", ":"),
    )
    add_hint(
        f"Global Search keeps an auto-create entry for {len(orphans)} project(s) "
        f"no longer registered ({', '.join(orphans)}). Remove them with:\n"
        f"      {UI.WHITE}docker exec liferay-search-global curl -s -X PUT "
        "localhost:9200/_cluster/settings -H 'Content-Type: application/json' "
        f"-d '{body}'{UI.COLOR_OFF}"
    )


def _check_elasticsearch_watermarks(self, add_hint, docker_prefix=None):
    """Checks if Elasticsearch is blocking indices due to disk watermarks."""
    search_name = "liferay-search-global"
    docker_prefix = docker_prefix or ["docker"]
    try:
        # 1. Check for unassigned shards and allocation decisions
        explain_raw = run_command(
            [
                *docker_prefix,
                "exec",
                search_name,
                "curl",
                "-s",
                "http://localhost:9200/_cluster/allocation/explain",
            ],
            check=False,
        )
        if not explain_raw:
            return None

        import json

        data = json.loads(explain_raw)

        # Check for disk_threshold decider in node decisions
        decisions = data.get("node_allocation_decisions", [])
        for node in decisions:
            for decider in node.get("deciders", []):
                if (
                    decider.get("decider") == "disk_threshold"
                    and decider.get("decision") == "NO"
                ):
                    explanation = decider.get("explanation", "")
                    add_hint(
                        f"Elasticsearch: {explanation}",
                        f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#-disk-space-issues-elasticsearch-flood-stage",
                    )
                    add_hint(
                        f"Run '{UI.WHITE}ldm prune --seeds --samples{UI.COLOR_OFF}' to reclaim space."
                    )
                    return "Disk Watermark Exceeded (Blocked)"

        # 2. Check for explicitly read-only indices
        settings_raw = run_command(
            [
                *docker_prefix,
                "exec",
                search_name,
                "curl",
                "-s",
                "http://localhost:9200/_all/_settings?flat_settings=true",
            ],
            check=False,
        )
        if settings_raw and "index.blocks.read_only_allow_delete" in settings_raw:
            add_hint(
                "Elasticsearch indices are in READ-ONLY mode due to flood-stage disk pressure.",
                f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#-disk-space-issues-elasticsearch-flood-stage",
            )
            return "Read-Only (Flood Stage)"

    except Exception:
        pass
    return None


def _check_docker_creds(self):
    """Checks for Docker credential store health."""
    try:
        docker_config_path = get_actual_home() / ".docker" / "config.json"
        if not docker_config_path.exists():
            return None, None

        with open(docker_config_path) as f:
            config = json.loads(f.read())
            creds_store = config.get("credsStore")
            if not creds_store:
                return None, None

            helper_bin = f"docker-credential-{creds_store}"
            if not shutil.which(helper_bin):
                return f"Broken ({creds_store} helper missing)", False
            return f"OK ({creds_store})", True
    except Exception:
        return None, None


def _memory_buys(mem_gb):
    """`7.6 GB (Liferay heap 3 GB; above 8 GB gives 4 GB)` (LDM-#2190).

    A tick only says the floor is met. On the commonest Windows setup -- WSL2's
    default, 7.6 GB -- the floor is met and the heap is a flat 3 GB that does
    not scale, and the line said nothing about it. Both figures come from
    `heap_tier`, the function that actually sizes the JVM, so they cannot drift
    from it. The pass/fail contract is unchanged.
    """
    from ldm_core.handlers.composer import HEAP_TIER_BOUNDARIES_GB, heap_tier

    def gb(value):
        return f"{value:g} GB"

    text = f"{mem_gb:.1f} GB (Liferay heap {gb(heap_tier(mem_gb)[0])}"
    above = next((b for b in HEAP_TIER_BOUNDARIES_GB if mem_gb <= b), None)
    if above is not None:
        # Just past the boundary: the smallest allocation the next tier serves.
        text += f"; above {above} GB gives {gb(heap_tier(above + 0.01)[0])}"
    return text + ")"


def _is_wsl2_backend(info):
    """Docker's VM is WSL2's, so `.wslconfig` sets its allocation (LDM-#2176).

    Read from `docker info` rather than from the platform: LDM running in
    Windows PowerShell reports `Windows`, and `is_wsl` is only set when LDM runs
    INSIDE a WSL distro. The engine's kernel names WSL2 either way -- measured
    on Docker Desktop from PowerShell: `6.18.58.1-microsoft-standard-WSL2`.
    """
    kernel = str(info.get("KernelVersion", "")).lower()
    return "microsoft" in kernel and "wsl2" in kernel


def _check_docker_resources(self, docker_info_raw):
    """Checks Docker host CPU and Memory resources."""
    try:
        info = json.loads(docker_info_raw)
        cpus = info.get("NCPU", 0)
        mem_bytes = info.get("MemTotal", 0)
        mem_gb = mem_bytes / (1024**3)

        results = []
        cpus_ok: Any = True
        if cpus < 2:
            cpus_ok = False
        elif cpus < 4:
            cpus_ok = "warn"
        results.append(("Docker CPUs", f"{cpus} Cores", cpus_ok))
        if cpus_ok is not True:
            UI.raw(
                f"  {UI.CYAN}ℹ{UI.COLOR_OFF} Hint: Allocate more CPU cores in your Docker provider settings."
            )
            UI.raw(
                f"    Doc: {UI.CYAN}https://github.com/peterrichards-lr/liferay-docker-manager/blob/master/docs/tutorials/quick_start.md#docker-resource-alignment-windowswsl2macos{UI.COLOR_OFF}"
            )

        mem_ok: Any = True
        if mem_gb < 4.0:
            mem_ok = False
        elif mem_gb < 7.5:
            mem_ok = "warn"
        results.append(("Docker Memory", _memory_buys(mem_gb), mem_ok))
        if mem_ok is not True and _is_wsl2_backend(info):
            # The Docker Desktop slider is greyed out on this backend.
            UI.raw(
                f"  {UI.CYAN}ℹ{UI.COLOR_OFF} Hint: Docker runs on WSL2, so its memory is set in "
                f"%UserProfile%\\.wslconfig: add 'memory=' under [wsl2], then run 'wsl --shutdown'."
            )
            UI.raw(
                f"    Doc: {UI.CYAN}https://github.com/peterrichards-lr/liferay-docker-manager/blob/master/docs/tutorials/quick_start.md#windows-with-the-wsl2-backend{UI.COLOR_OFF}"
            )
        elif mem_ok is not True:
            UI.raw(
                f"  {UI.CYAN}ℹ{UI.COLOR_OFF} Hint: Allocate more RAM in your Docker provider settings."
            )
            UI.raw(
                f"    Doc: {UI.CYAN}https://github.com/peterrichards-lr/liferay-docker-manager/blob/master/docs/tutorials/quick_start.md#docker-resource-alignment-windowswsl2macos{UI.COLOR_OFF}"
            )

        return results
    except Exception:
        return []


def validate_properties_file(self, file_path):  # noqa: C901, PLR0912
    """Checks for structural errors and duplicate keys in a .properties file."""
    errors = []
    try:
        lines = file_path.read_text().splitlines()
        if not lines:
            return "Empty File", "warn", []

        last_line_continued = False
        keys_found: dict[str, list[int]] = {}  # key -> [line_numbers]
        for i, line in enumerate(lines):
            line_num = i + 1
            stripped = line.strip()

            # If the previous line ended in '\', this line MUST be a continuation
            if last_line_continued:
                if not stripped:
                    errors.append(
                        f"Broken continuation (L{line_num}): Backslash followed by empty line"
                    )
                elif "=" in stripped and not stripped.startswith(("#", "!")):
                    # Check if this looks like a new property starting too early
                    errors.append(
                        f"Merge collision (L{line_num}): Backslash followed by new property '{stripped[:15]}...'"
                    )

            # Update state for next line
            if not stripped or stripped.startswith(("#", "!")):
                last_line_continued = False
                continue

            # Normal orphaned line check (no '=' and not a continuation)
            if not last_line_continued and "=" not in stripped:
                errors.append(f"Orphaned line (L{line_num}): '{stripped[:20]}...'")

            # Duplicate Key Detection
            if not last_line_continued and "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                if key:
                    if key in keys_found:
                        keys_found[key].append(line_num)
                    else:
                        keys_found[key] = [line_num]

            last_line_continued = is_continuation_line(stripped)

        # Report Duplicates
        for key, occurrences in keys_found.items():
            if len(occurrences) > 1:
                errors.append(
                    f"Duplicate key '{key}' found on lines: {', '.join(map(str, occurrences))}"
                )

        # Final line check: if the last line ends in '\', it's an invalid continuation
        if last_line_continued:
            errors.append("File ends with a trailing backslash (broken continuation).")

        if errors:
            return f"Inconsistent ({len(errors)} issues)", "warn", errors
        return "Valid Structure", True, []
    except Exception as e:
        return f"Check Failed ({e})", "warn", []


def validate_lcp_json(self, file_path):
    """Validates the structure and content of an LCP.json file."""
    from ldm_core.handlers.validation import ClientExtensionAnalyzer

    try:
        content = file_path.read_text()
        data = json.loads(content)
        errors = ClientExtensionAnalyzer.validate_lcp_json_structure(data)

        if errors:
            return f"Inconsistent ({len(errors)} issues)", "warn", errors
        return "Valid Structure", True, []
    except json.JSONDecodeError as e:
        return f"Invalid JSON ({e})", False, [str(e)]
    except Exception as e:
        return f"Check Failed ({e})", "warn", [str(e)]


def _check_container_health_logs(  # noqa: C901, PLR0912
    self, container_name, add_hint=None, tail=20, target_name=None
):
    """Checks the last N lines of container logs for errors or warnings."""
    from ldm_core.docker_service import DockerService

    try:
        logs = DockerService.get_logs(
            container_name, tail=tail, target_name=target_name
        )
        if not logs:
            return None, None

        # Strip ANSI color codes before analysis to ensure reliable string matching
        clean_logs = strip_ansi(logs)
        lines = clean_logs.splitlines()

        import re

        # 1. Critical Errors (Hard failure keywords)
        # Use word boundaries (\b) to avoid matching "error_logs" or other non-error strings
        critical_keywords = [
            r"\bERROR\b",
            r"\bERR\b",
            r"\bFATAL\b",
            r"\bCRITICAL\b",
            "Exit Code: 1",
            r"\bexception\b",
        ]
        for line in lines:
            line_lower = line.lower()
            if any(re.search(k, line, re.IGNORECASE) for k in critical_keywords):
                # --- NOISE REDUCTION FILTERS ---
                # 1. Ignore "error" strings within WARN level messages (common in JSON logs)
                if "warn" in line.upper() and "error" in line_lower:
                    continue
                # 2. Ignore known non-fatal "operation not supported" errors
                if "operation not supported" in line_lower:
                    continue
                # 3. Ignore benign AWS/S3 credential discovery failures (common in ES8)
                if "failed to obtain region from default provider chain" in line_lower:
                    continue
                if (
                    "software.amazon.awssdk.core.exception.SdkClientException"
                    in line_lower
                ):
                    continue
                # 4. Ignore transient ES boot state errors
                if (
                    "clusterblockexception" in line_lower
                    and "state not recovered" in line_lower
                ):
                    continue
                # 5. Detect Disk Pressure (Flood Stage)
                if "flood stage disk watermark" in line_lower:
                    if add_hint:
                        add_hint(
                            "Elasticsearch disk pressure detected! Reclaim space or move Docker to a different drive.",
                            f"{GITHUB_DOCS_URL}/TROUBLESHOOTING.md#moving-docker-to-an-external-drive-macos--colima",
                        )
                    continue

                return f"Critical (Error in logs: {line.strip()[:40]}...)", False

        # 2. Warnings
        warning_keywords = [
            r"\bWARN\b",
            r"\bWRN\b",
            r"\bWARNING\b",
            "retrying",
            "client version .* is too old",
        ]
        for line in lines:
            if any(re.search(k, line, re.IGNORECASE) for k in warning_keywords):
                # Ignore benign Traefik container churn warnings
                if "Failed to inspect container" in line:
                    continue
                # Ignore benign SLF4J warnings
                if "SLF4J:" in line:
                    continue
                # Ignore ES deprecation warnings (very noisy in logs)
                if "deprecation.elasticsearch" in line.lower():
                    continue
                # Ignore benign HAProxy missing timeout warnings (Docker Socket Bridge)
                if "missing timeouts" in line and "docker-events" in line:
                    continue
                if line.strip().startswith("|") and any(
                    x in line for x in ["timeout", "problem", "invalid"]
                ):
                    continue

                # Ignore benign ES8 initialization status/info lines caught by regex
                # Handles both "level": "INFO" (with space) and ECS "log.level": "INFO"
                if "@timestamp" in line:
                    if re.search(
                        r'("(log\.)?level")\s*:\s*"(INFO|WARN)"',
                        line,
                        re.IGNORECASE,
                    ):
                        # ES8 Watermark filtering (Legitimate for clusters, but noisy in single-node dev)
                        if "flood stage disk watermark" in line.lower():
                            continue
                        # ES8 backup/repository registration warnings (handled by infra-setup)
                        if any(
                            x in line.lower() for x in ["liferay_backup", "path.repo"]
                        ):
                            continue
                        if "ERROR" not in line.upper():
                            continue

                return f"Warning (Issue in logs: {line.strip()[:40]}...)", "warn"

        return None, None
    except Exception:
        return None, None


def _check_liferay_health_logs(self, container_name, tail=50, target_name=None):  # noqa: PLR0911
    """Checks the last N lines of Liferay logs for startup status and errors."""
    from ldm_core.docker_service import DockerService

    try:
        import re

        logs = DockerService.get_logs(
            container_name, tail=tail, target_name=target_name
        )
        if not logs:
            return "Initializing...", True

        lines = logs.splitlines()

        # 1. Success Marker (Liferay is fully up)
        if any("started in" in line.lower() for line in lines) or any(
            "Liferay(TM) Portal" in line and "started" in line.lower() for line in lines
        ):
            return "Ready", True

        # 2. Critical Errors (Hard failure keywords)
        critical_keywords = [
            r"\bERROR\b",
            r"\bFATAL\b",
            r"Elasticsearch.*minimum version requirement",
            "Table .* already exists",
            "Exception in thread",
        ]
        for line in lines:
            if any(re.search(k, line, re.IGNORECASE) for k in critical_keywords):
                # Filter out known non-fatal exceptions (e.g. session timeouts or expected background noise)
                if any(
                    noise in line
                    for noise in [
                        "SessionTimeout",
                        "GarbageCollector",
                        "Keep-Alive",
                        "field not found",
                    ]
                ):
                    continue
                return f"Critical (Error: {line.strip()[:40]}...)", False

        # 3. Startup Progress
        if any("Starting Liferay" in line for line in lines):
            return "Starting...", True

        # 4. Warnings
        warning_keywords = [
            r"\bWARN\b",
            r"\bWRN\b",
            r"\bWARNING\b",
            "Missing license",
            "slow",
        ]
        for line in lines:
            if any(re.search(k, line, re.IGNORECASE) for k in warning_keywords):
                return f"Warning (Issue: {line.strip()[:40]}...)", "warn"

        return "Running (Starting Up)", True
    except Exception:
        return "Running", True


def _generate_debug_bundle(self, results, project_paths):
    """Generates a sanitized ZIP bundle for troubleshooting support."""
    import io
    import zipfile

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle_name = f"ldm-debug-bundle-{timestamp}.zip"
    bundle_path = Path.cwd() / bundle_name

    UI.detail(f"Generating sanitized debug bundle: {bundle_name}...")

    with zipfile.ZipFile(bundle_path, "w") as z:
        # 1. Doctor Report
        report = io.StringIO()
        report.write("LDM DOCTOR REPORT\n")
        report.write("=" * 40 + "\n\n")
        for comp, status, ok in results:
            status_clean = strip_ansi(str(status))
            icon = "[OK]" if ok is True else "[!!]" if ok == "warn" else "[FAIL]"
            report.write(f"{icon} {comp:<35} {status_clean}\n")
        z.writestr("doctor-report.txt", report.getvalue())

        # 2. Config Files (~/.ldmrc)
        #
        # LDM-#1974: `redact_json_text`, NOT `UI.redact`. This bundle is
        # documented as "sanitized" and is meant to be attached to support
        # tickets, and `UI.redact` is a no-op on it: that function matches
        # `KEY=value` with no spaces, while these files are JSON
        # (`"key": "value"`). So the bundle shipped `ngrok_authtoken`, any
        # stored API key, `admin_password` and `db_password` in plaintext under
        # a name telling the reader it was safe to share.
        #
        # Same root cause as LDM-#1970, where `ldm config` printed the same
        # values for the same reason -- a secret is identifiable from its KEY,
        # never from the rendered text.
        from ldm_core.utils import redact_json_text

        ldmrc = get_actual_home() / ".ldmrc"
        if ldmrc.exists():
            z.writestr("ldmrc.txt", redact_json_text(ldmrc.read_text()))

        # 3. Project Specific Data
        for p_path in project_paths:
            p_name = p_path.name
            meta_file = p_path / ".liferay-docker.meta"
            if meta_file.exists():
                # LDM-#2778/#2779: who created or last started the project,
                # on which machine and in which agent session, is not needed
                # to diagnose it, and this bundle is made to be shared.
                from ldm_core.provenance import strip_personal_from_meta_text

                z.writestr(
                    f"projects/{p_name}/meta.txt",
                    strip_personal_from_meta_text(
                        redact_json_text(meta_file.read_text())
                    ),
                )

            compose_file = p_path / "docker-compose.yml"
            if compose_file.exists():
                z.writestr(
                    f"projects/{p_name}/docker-compose.yml",
                    UI.redact(compose_file.read_text()),
                )

            # Collect redacted logs (last 500 lines)
            meta = self.manager.read_meta(p_path)
            p_id = meta.get("container_name") or p_name
            # Use project label to find liferay container
            from ldm_core.docker_service import DockerService

            bundle_target_name = getattr(self.manager, "target", None) or meta.get(
                "target"
            )
            logs = DockerService.get_logs(
                f"{p_id}-liferay", tail=500, target_name=bundle_target_name
            )
            if logs:
                z.writestr(
                    f"projects/{p_name}/liferay-redacted.log",
                    UI.redact(logs),
                )

        global_ldm_dir = get_actual_home() / ".ldm"
        # LDM-#1974: the tunnel token is NOT included.
        #
        # This wrote the file verbatim with `z.write`, so unlike the JSON above
        # no redaction was even attempted -- a live credential copied whole into
        # a zip labelled "sanitized". Its presence or absence is the only part
        # that helps diagnose anything; the value never did.
        tunnel_token = global_ldm_dir / "lfr-tunnel" / "token"
        if tunnel_token.exists():
            z.writestr(
                "ldm_config/lfr-tunnel/token.txt",
                "[REDACTED] a tunnel token is present at "
                "~/.ldm/lfr-tunnel/token.\n"
                "Its value is deliberately excluded from this bundle "
                "(LDM-#1974).\n",
            )

        # Include the global trace log if it exists
        trace_log = global_ldm_dir / "last-command.log"
        if trace_log.exists():
            z.write(trace_log, "last-command.log")

    UI.success(f"Debug bundle created: {bundle_name}")
    UI.detail("Please attach this file to your GitHub Issue.")
    return bundle_path
