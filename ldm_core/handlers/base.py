import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ldm_core.manager import LiferayManager

import contextlib

from ldm_core.constants import SCRIPT_DIR
from ldm_core.ui import UI
from ldm_core.utils import (
    get_actual_home,
    helper_container_flags,
    helper_container_name,
    refuse_reserved_project_name,
    safe_cwd,
)

# LDM-#2123: the boundary between the two things EACCES can mean on a bind.
# Below it, an unprivileged process is being refused a privileged port and
# Docker's daemon can still bind it. At or above it, the refusal is about the
# port itself -- on Windows, a WinNAT-reserved range -- and nothing can bind it.
PRIVILEGED_PORT_CEILING = 1024


class BaseHandler:
    """Base mixin for LiferayManager containing shared core logic."""

    def __init__(self, args):
        self.args = args
        self.non_interactive = getattr(args, "non_interactive", False)
        self.verbose = getattr(args, "verbose", False)
        # Type stubs for LiferayManager methods (satisfied by mixin resolution)
        self.manager: LiferayManager = None  # type: ignore

    def flag_reindex(self, project_path):
        """Marks the project for a full search reindex on next boot."""
        meta = self.read_meta(project_path)
        if meta:
            meta["reindex_required"] = "true"
            self.write_meta(project_path, meta)
            return True
        return False

    def is_wsl(self):
        """Checks if the current environment is WSL."""
        if platform.system().lower() == "linux":
            try:
                with open("/proc/version") as f:
                    if "microsoft" in f.read().lower():
                        return True
            except Exception:
                pass
        return False

    def ensure_hostnames_resolve(self, root, host_name, project_id=None):  # noqa: PLR0912
        """Verifies that the main host and all extension subdomains resolve, fixing them if needed."""
        from ldm_core.hostnames import is_loopback_name

        # LDM-#2513: `localhost` and every `*.localhost` name -- the project's
        # own and its client extensions' `<cx>.<project>.localhost` -- resolve
        # to loopback with no hosts entry (RFC 6761), so they never reach the
        # hosts-file prompt below and never ask for sudo. Only custom domains
        # do.
        if is_loopback_name(host_name):
            return True

        # LDM-#2513: the sudo-free alternative to a `.local` name.
        localhost_form = (
            f"{host_name[: -len('.local')]}.localhost"
            if host_name.endswith(".local")
            else None
        )

        # Windows/WSL .local warning
        if host_name.endswith(".local") and (
            platform.system().lower() == "windows" or self.is_wsl()
        ):
            UI.warning(f"Hostname '{host_name}' uses the '.local' TLD.")
            UI.detail(
                "On Windows, '.local' is reserved for mDNS and may ignore your hosts file."
            )
            UI.detail(
                f"Recommended: Use '{localhost_form}', which needs no hosts "
                "entry, or '.test' / '.internal' instead."
            )

        # macOS .local warning
        if host_name.endswith(".local") and platform.system().lower() == "darwin":
            UI.warning(f"Hostname '{host_name}' uses the '.local' TLD.")
            UI.warning(
                "On macOS, '.local' hostnames can resolve slowly due to mDNS/Bonjour overhead."
            )
            UI.detail(
                f"Recommended: Use '{localhost_form}', which needs no hosts "
                "entry, or a TLD like '.test' or '.internal'."
            )

            import sys

            if sys.stdout.isatty() and not getattr(UI, "NON_INTERACTIVE", False):
                if not UI.confirm(
                    "Do you want to continue with this hostname?", default="Y"
                ):
                    UI.die("Aborted by user.")

        # Collect all required hostnames (main + extensions)
        required_hosts = [host_name]
        paths = self.setup_paths(root)
        if paths["cx"].exists():
            manager = getattr(self, "manager", None) or (
                self if hasattr(self, "workspace") else None
            )
            if manager and hasattr(manager, "workspace"):
                extensions = manager.workspace.scan_client_extensions(
                    paths["root"], paths["cx"], paths["ce_dir"]
                )
            else:
                from ldm_core.handlers.workspace import WorkspaceService

                handler = WorkspaceService(getattr(self, "manager", None) or self)
                extensions = handler.scan_client_extensions(
                    paths["root"], paths["cx"], paths["ce_dir"]
                )
            for ext in extensions:
                if ext.get("deploy") and ext.get("has_load_balancer"):
                    required_hosts.append(f"{ext['id']}.{host_name}")

        unresolved = [
            h for h in required_hosts if not self.check_hostname(h, silent=True)
        ]

        if unresolved:
            if self.non_interactive:
                UI.detail(
                    f"Missing host entries detected: {', '.join(unresolved)}. Attempting non-interactive fix..."
                )
                if self._apply_hosts_fix(
                    unresolved,
                    project=project_id,
                    resume=f"ldm run {project_id}" if project_id else None,
                ):
                    # Give the OS a moment to refresh DNS cache
                    import time

                    time.sleep(0.5)
                    still_broken = [
                        h for h in unresolved if not self.check_hostname(h, silent=True)
                    ]
                    if not still_broken:
                        UI.success("All host entries fixed automatically.")
                        return True
                    UI.die(
                        f"Hostname resolution failed for: {', '.join(still_broken)} even after attempted fix."
                    )
                else:
                    UI.die(
                        "Hostname resolution failed and fix could not be applied non-interactively."
                    )
            else:
                UI.warning(f"Missing host entries detected: {', '.join(unresolved)}")
                UI.detail("LDM can try to fix this by adding entries to /etc/hosts.")
                if UI.confirm("Add host entries? (Requires sudo)", "Y"):
                    return self._apply_hosts_fix(unresolved)
                # LDM-#1535: "Aborted." alone reads as though the work was
                # lost. It is not -- the project is on disk and only DNS is
                # missing -- so name the two commands that finish the job.
                UI.die(
                    "Aborted: hostnames must resolve before the stack can start.\n"
                    "   The project itself is intact. Add the entries and run it "
                    "when ready:\n"
                    "       ldm doctor --fix-hosts\n"
                    f"       ldm run {project_id or '<project>'}"
                )

        return True

    def _get_effective_target_name(self, meta: dict | None = None) -> str | None:
        target_name = getattr(self, "target", None)
        if isinstance(target_name, str):
            return target_name
        node_arg = getattr(getattr(self, "args", None), "node", None)
        if isinstance(node_arg, str):
            return node_arg
        if isinstance(meta, dict) and isinstance(meta.get("target"), str):
            return meta["target"]
        return None

    def _pre_flight_checks(self, host_name, port, ssl_enabled=False, meta=None):  # noqa: C901, PLR0912, PLR0915
        """Runs critical safety checks before starting containers."""
        root = Path(meta.get("root"))
        # 1. RAM Check
        mem_limit = meta.get("mem_limit") if meta else None
        self.check_ram(mem_limit=mem_limit)

        # 2. Hostname Check
        project_id = meta.get("project_name") if meta else None
        self.ensure_hostnames_resolve(root, host_name, project_id=project_id)

        # LDM-#1090: port availability was always checked via a raw local
        # socket bind/connect against the orchestrating host -- meaningless
        # (and actively wrong) for a project running on a remote --node
        # target, since the port that matters is the target's, not ours.
        # Reported case: --port 8080 refused locally due to an unrelated
        # stale SSH forward, while 8080 was actually free on the target.
        #
        # LDM-#1090 (regression, live-verified): meta["target"] is only
        # ever populated by `ldm target set`/migrate (config.py) -- it's
        # NEVER written during `ldm run` itself, so for a brand-new
        # project's first `ldm run --node <target>`, meta.get("target")
        # is always empty and this fell back to "local" even with --node
        # explicitly passed, silently re-enabling the exact broken local
        # check this comment block claims to have fixed. self.target
        # (set from args.node/args.target at LiferayManager construction,
        # manager.py) is authoritative and available immediately
        # regardless of whether meta has been persisted yet -- prefer it.
        from ldm_core.config import get_active_target

        target_name = getattr(self, "target", None)
        if not isinstance(target_name, str):
            node_arg = getattr(getattr(self, "args", None), "node", None)
            target_name = node_arg if isinstance(node_arg, str) else None
        if not isinstance(target_name, str):
            target_name = meta.get("target") if isinstance(meta, dict) else None
        active_target = get_active_target(target_name)
        target_node = active_target.name if active_target else "local"
        is_remote_target = active_target is not None and active_target.name != "local"

        # 3. Port Check (Only if not using SSL proxy which handles routing dynamically)
        if is_remote_target and not ssl_enabled:
            UI.detail(
                f"Skipping local port availability check for remote target '{target_node}' "
                "-- port conflicts must be resolved on the target node itself."
            )
            return port
        if not ssl_enabled and not is_remote_target:
            resolved_ip = (
                self.get_resolved_ip(host_name)
                if host_name != "localhost"
                else "127.0.0.1"
            )
            # Handle cases where resolution fails (e.g. immediately after hosts update)
            if not resolved_ip:
                resolved_ip = "127.0.0.1"

            # Skip port check if the container is already running (it already owns the port)
            from ldm_core.docker_service import DockerService

            container_name = meta.get("container_name") if meta else None
            is_running = (
                DockerService.is_running(container_name) if container_name else False
            )

            if not is_running and not self.check_port(resolved_ip, port):
                if self.non_interactive:
                    UI.die(f"Port {port} is already in use on {resolved_ip}.")
                new_port = self.find_available_port(resolved_ip, port)
                UI.warning(f"Port {port} is in use. Using {new_port} instead.")
                port = new_port

        # 4. Custom Container Port Checks
        from ldm_core.docker_service import DockerService

        custom_containers = meta.get("custom_containers") if meta else None
        if isinstance(custom_containers, str):
            import json

            try:
                custom_containers = json.loads(custom_containers)
            except Exception:
                custom_containers = []

        if (
            custom_containers
            and isinstance(custom_containers, list)
            and not is_remote_target
        ):
            resolved_ip = (
                self.get_resolved_ip(host_name)
                if host_name != "localhost"
                else "127.0.0.1"
            )
            if not resolved_ip:
                resolved_ip = "127.0.0.1"

            for container in custom_containers:
                c_name = container.get("service_name")
                if not c_name:
                    continue

                svc_id = f"{project_id}-{c_name}" if project_id else c_name
                is_running = DockerService.is_running(svc_id)

                if not is_running:
                    for p_mapping in container.get("ports", []):
                        parts = str(p_mapping).split(":")
                        host_port_str = None
                        if len(parts) == 2:
                            host_port_str = parts[0]
                        elif len(parts) == 3:
                            host_port_str = parts[1]

                        if host_port_str and host_port_str.isdigit():
                            c_port = int(host_port_str)
                            if not self.check_port(resolved_ip, c_port):
                                UI.die(
                                    f"Custom container port {c_port} for '{c_name}' is already in use on {resolved_ip}."
                                )

        # 5. Registry Conflict Check
        project_name = meta.get("project_name") if meta else None
        if project_name and root:
            self.check_registry_collisions(project_name, root, host_name=host_name)

        return port

    LDM_HOST_TAG = "# [LDM]"

    @staticmethod
    def _fix_hosts_commands(domains, project=None):
        """The manual `ldm fix-hosts` commands that cover `domains` (LDM-#2496).

        `fix-hosts` takes ONE positional: a project, whose every hostname it
        fixes, or a single hostname. Suggesting all domains on one line gave a
        command the parser rejects for any project with client extensions.
        """
        if project:
            return [f"ldm fix-hosts {project}"]
        return [f"ldm fix-hosts {d}" for d in domains]

    @staticmethod
    def _hosts_append_command(content, hosts_path="/etc/hosts"):
        """The argv a person runs to append ``content`` to the hosts file.

        One argv (`sudo sh -c ...`) because the remedy needs a redirect, and an
        argv is what LDM-#2517's payload carries and ``shlex.join`` quotes.
        """
        import shlex

        from ldm_core import privileged

        lines = [line for line in content.splitlines() if line.strip()]
        script = (
            "printf '%s\\n' "
            + " ".join(shlex.quote(line) for line in lines)
            + f" >> {shlex.quote(hosts_path)}"
        )
        return privileged.sudo_sh(script)

    def _apply_hosts_fix(self, unresolved_domains, project=None, resume=None):
        """Attempts to append missing host entries to the system hosts file.

        ``resume`` is the command to run once a person has applied the entries
        by hand, reported with LDM-#2517's privileged-step payload.
        """
        # 1. Filter out empty or already resolved (sanity check)
        # LDM-#2513: never write a `*.localhost` entry -- those names resolve
        # to loopback without one, so an entry is a sudo prompt for nothing.
        from ldm_core.hostnames import is_loopback_name

        domains = sorted(
            {d for d in unresolved_domains if d and not is_loopback_name(d)}
        )
        if not domains:
            return True

        # Standard LDM expected IP for local development
        target_ip = "127.0.0.1"
        is_windows = platform.system().lower() == "windows"
        is_wsl = self.is_wsl()

        new_entries = []
        for d in domains:
            # Standardize on explicit host entries with the LDM tag for easy removal later
            new_entries.append(f"{target_ip} {d} {self.LDM_HOST_TAG}")

        if not new_entries:
            return True

        content_to_add = "\n# Added by Liferay Docker Manager (LDM)\n"
        content_to_add += "\n".join(new_entries) + "\n"

        hosts_path = (
            r"C:\Windows\System32\drivers\etc\hosts" if is_windows else "/etc/hosts"
        )

        try:
            if is_windows or is_wsl:
                # Target the Windows hosts file
                win_hosts = r"C:\Windows\System32\drivers\etc\hosts"
                UI.detail(
                    f"Requesting permission to update Windows hosts file: {win_hosts}..."
                )

                # LDM-#2648: an encoded script, run elevated through a UAC
                # prompt and WAITED for -- see ldm_core/hosts_edit.py.
                from ldm_core import hosts_edit

                script = hosts_edit.windows_append_script(
                    ["# Added by Liferay Docker Manager (LDM)", *new_entries]
                )
                if not self._run_windows_elevated(script, is_wsl):
                    return False

                if is_wsl:
                    UI.success("Windows hosts file updated via WSL interop.")
                    UI.detail(
                        "WSL will sync this change automatically (on next restart or via DNS cache)."
                    )
            else:
                # Standard Linux / macOS (non-WSL)
                UI.detail(f"Requesting elevated privileges to update: {hosts_path}")
                UI.detail(f"Adding entries:\n{content_to_add.strip()}")

                sudo_prefix = ["sudo", "-n"] if self.non_interactive else ["sudo"]
                cmd = [*sudo_prefix, "tee", "-a", hosts_path]

                process = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL
                )
                process.communicate(input=content_to_add.encode())

                if process.returncode != 0:
                    if self.non_interactive:
                        # LDM-#2517: name the exact command and exit with the
                        # privileged-step code, rather than a generic failure
                        # an agent cannot act on. `sudo -n` never prompted, so
                        # nothing has waited on a password.
                        from ldm_core import privileged

                        commands = self._fix_hosts_commands(domains, project)
                        privileged.require(
                            f"{hosts_path} needs entries for: {', '.join(domains)}",
                            self._hosts_append_command(content_to_add, hosts_path),
                            resume=resume,
                            alternative=" && ".join(commands),
                        )
                    return False

            return True
        except Exception as e:
            UI.error(f"Failed to update hosts file: {e}")
            return False

    def _list_hosts_entries(self):
        """Returns the hostnames LDM manages in the system hosts file (#1416).

        Read-only and unprivileged -- the hosts file is world-readable, so the
        caller can show the user what is about to be removed *before* asking for
        sudo. Previously nothing listed them, so an `ldm system prune --all`
        surfaced only an unexplained `Password:` prompt and the entries were
        gone with no record of what they had been.
        """
        hosts_path = (
            Path(r"C:\Windows\System32\drivers\etc\hosts")
            if platform.system().lower() == "windows"
            else Path("/etc/hosts")
        )
        found = []
        try:
            for line in hosts_path.read_text(errors="ignore").splitlines():
                if self.LDM_HOST_TAG not in line or line.strip().startswith("#"):
                    continue
                parts = line.split()
                # `<ip> <hostname> # [LDM]` -- take the hostnames between them.
                for token in parts[1:]:
                    if token.startswith("#"):
                        break
                    found.append(token)
        except Exception:  # nosec B110 -- an unreadable hosts file is not fatal
            return []
        return found

    def _run_windows_elevated(self, script, is_wsl):
        """Run ``script`` in an elevated PowerShell and wait for it (LDM-#2648).

        True only when the elevated script itself exited 0. A declined UAC
        prompt is reported as such rather than as a generic failure.
        """
        from ldm_core import hosts_edit

        exe = "powershell.exe" if is_wsl else "powershell"
        res = subprocess.run(
            [
                exe,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                hosts_edit.elevated_launcher(script),
            ],
            check=False,
        )
        if res.returncode == 0:
            return True
        if res.returncode == hosts_edit.ERROR_CANCELLED:
            UI.error(
                "The Windows hosts file was not changed: the UAC prompt was declined."
            )
        else:
            UI.error(
                f"The Windows hosts file was not changed: the elevated edit exited {res.returncode}."
            )
        return False

    def _remove_hosts_entries(self, hostnames=None, all_ldm=False):
        """Removes LDM-tagged entries from the system hosts file."""
        # LDM-#2513: LDM never writes a `*.localhost` entry, so removing one
        # would be an elevation prompt for nothing.
        from ldm_core.hostnames import is_loopback_name

        hostnames = [h for h in (hostnames or []) if not is_loopback_name(h)]
        if not hostnames and not all_ldm:
            return True

        is_windows = platform.system().lower() == "windows"
        is_wsl = self.is_wsl()

        # Construction of the PowerShell/Bash removal script
        # This script filters the hosts file for lines containing our tag (and optionally hostname)
        if is_windows or is_wsl:
            # LDM-#2648: the old filter double-quoted its patterns, Windows
            # stripped the quotes on the way into the elevated powershell.exe,
            # and what ran was a syntax error -- the removal never worked, and
            # nothing waited to find out. See ldm_core/hosts_edit.py.
            from ldm_core import hosts_edit

            UI.detail("Requesting permission to clean Windows hosts file...")
            script = hosts_edit.windows_remove_script(
                hostnames, self.LDM_HOST_TAG, all_ldm=all_ldm
            )
            return self._run_windows_elevated(script, is_wsl)
        # macOS / Linux
        hosts_path = "/etc/hosts"
        UI.detail(f"Requesting elevated privileges to clean: {hosts_path}")

        try:
            # Use sudo sed to surgically remove lines
            sudo_prefix = ["sudo", "-n"] if self.non_interactive else ["sudo"]
            # LDM-#1416: BSD sed (macOS) takes the backup suffix as a
            # separate argument; GNU sed (Linux) requires it attached, and
            # the previous `else ""` appended an *empty* argument that GNU
            # sed reads as the script expression. Both now write a backup,
            # so a mistaken removal is always recoverable.
            if platform.system().lower() == "darwin":
                cmd = [*sudo_prefix, "sed", "-i", ".ldm.bak"]
            else:
                cmd = [*sudo_prefix, "sed", "-i.ldm.bak"]

            # ... remaining cmd logic ...
            UI.detail(f"Command: {' '.join(cmd)}")

            # LDM-#2648: the host as a whole word, then the tag -- the
            # order LDM writes them in. The old expression wanted the host
            # AFTER the tag and never matched an entry LDM had written.
            from ldm_core import hosts_edit

            for expr in hosts_edit.posix_remove_expressions(
                hostnames, self.LDM_HOST_TAG, all_ldm=all_ldm
            ):
                cmd.extend(["-e", expr])

            cmd.append(hosts_path)
            subprocess.run(cmd, check=True)
            return True
        except Exception as ex:
            if self.non_interactive and isinstance(ex, subprocess.CalledProcessError):
                # LDM-#2517: `sudo -n` could not elevate. Cleanup, so it is
                # deferred rather than fatal -- `ldm down` calls this BEFORE
                # `compose down`, and stopping here would leave the
                # containers it was removing running.
                from ldm_core import privileged

                privileged.defer(
                    f"LDM-managed entries remain in {hosts_path}",
                    ["sudo", *cmd[len(sudo_prefix) :]],
                )
            else:
                UI.error(f"Failed to clean {hosts_path}: {ex}")
            return False
        return True

    def check_ram(self, mem_limit=None):
        """Verifies if the host has enough RAM allocated to Docker."""
        try:
            from ldm_core.docker_service import DockerService

            target_name = getattr(self, "target", None) or getattr(
                getattr(self, "args", None), "node", None
            )
            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
            res = self.run_command(
                [*docker_prefix, "info", "--format", "{{.MemTotal}}"], check=False
            )
            if not res:
                return
            mem_total = int(res)
            # Default to 8GB if no limit specified
            min_required = 8 * 1024 * 1024 * 1024
            if mem_limit:
                # Convert 12g to bytes
                if "g" in mem_limit.lower():
                    min_required = (
                        int(mem_limit.lower().replace("g", "")) * 1024 * 1024 * 1024
                    )
                elif "m" in mem_limit.lower():
                    min_required = int(mem_limit.lower().replace("m", "")) * 1024 * 1024

            if mem_total and mem_total < min_required:
                UI.detail(
                    f"Docker has less than {UI.format_size(min_required)} RAM allocated."
                )
                UI.detail(
                    "Liferay might be slow or unstable. Increase RAM in Docker Desktop settings."
                )
        except Exception:
            pass

    @staticmethod
    def _eacces_means_unprivileged(port):
        """Is this EACCES the privileged-port one, or the port itself?

        LDM-#2123. `check_port` decides availability by binding, and EACCES on
        a bind has two causes that need OPPOSITE answers:

          * below 1024 -- an unprivileged process cannot bind a privileged
            port, but Docker's daemon binds them routinely. LDM's own
            inability is not evidence about the port, so the right question is
            whether anything is LISTENING. That fallback is preserved, and it
            is what makes `ldm infra setup --ssl-port 443` work.

          * at or above 1024 -- on Windows this is WSAEACCES, raised for a
            bind inside a range WinNAT has reserved for Hyper-V or WSL. The
            port is unusable by anything, Docker included.

        Only the first was handled. The listener check was applied to both, and
        NOTHING EVER LISTENS ON A RESERVED PORT, so the second was reported
        free: `find_available_port` settled on it, `_resolve_and_persist_cx_port`
        wrote it into the project meta, and Docker refused the publish with the
        exact text `reserved_port_tip` was added to explain (LDM-#2036). LDM
        was diagnosing a port it had chosen itself.

        Found on 2026-10-09 verifying v2.26.5-pre.4 on Windows 11 /
        PowerShell 5.1, where the `syntheticsvc` client extension declares
        container port 3001 and WinNAT had reserved that range that day. The
        same suite passed on the same machine the day before -- the ranges move
        when the host or WinNAT restarts, which is why this surfaced as a
        sudden regression in software that had not changed.

        Deliberately not platform-gated. EACCES on a high port means "something
        outside this process has claimed it" on every platform, and gating on
        `platform.system()` would leave the logic untested everywhere but
        Windows -- which is where it is hardest to run.
        """
        try:
            return int(port) < PRIVILEGED_PORT_CEILING
        except (TypeError, ValueError):
            # An unparseable port cannot be shown to be reserved. Leave the
            # verdict to the existing fallback rather than inventing one.
            return True

    def _eacces_verdict(self, ip, port):
        """Availability when the bind was refused with EACCES.

        LDM-#2123. Below 1024 this is the familiar unprivileged-bind refusal
        and says nothing about whether Docker's daemon can bind the port, so
        the question becomes whether anything is LISTENING. At or above 1024
        the refusal is about the port itself -- a Windows reserved range --
        and nothing can bind it.
        """
        import socket

        if not self._eacces_means_unprivileged(port):
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn_s:
            conn_s.settimeout(0.5)
            return conn_s.connect_ex((ip, int(port))) != 0

    def port_is_reserved(self, ip, port):
        """True only when the OS refuses the bind OUTRIGHT, never when it is busy.

        LDM-#2123. This is deliberately NOT `not check_port(...)`, and the
        difference is the whole point.

        A port held by a running container is UNAVAILABLE but not RESERVED, and
        only the second justifies throwing away a persisted choice. A project's
        client extension holds its own published port for as long as it runs --
        that is the normal steady state -- so re-resolving on mere
        unavailability would hand the extension a different host port on every
        single `ldm run`, which is a worse bug than the one being fixed.

        A WinNAT-reserved range answers EACCES instead of EADDRINUSE, and
        nothing can bind it: not LDM, not Docker, not next week. That is the
        one case where a stored value is known to be dead.
        """
        import socket

        if self._eacces_means_unprivileged(port):
            return False

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            try:
                s.bind((ip, int(port)))
            except PermissionError:
                return True
            except (OSError, OverflowError, ValueError):
                # Busy, unreachable or unparseable. None of those is evidence
                # that the port can never be bound, so the stored value stands.
                return False
        return False

    def check_port(self, ip, port):
        """Checks if a port is available on a specific IP."""
        import errno
        import socket

        # LDM-#1417: ask whether anything is *listening* before asking whether
        # we can bind. Windows permits a bind to 127.0.0.1:P while another
        # socket holds 0.0.0.0:P -- which is exactly how Docker Desktop
        # publishes -- so the bind test alone reports a container-held port as
        # free. The EADDRINUSE fallback below never runs because the bind does
        # not raise, and LDM-#1350's fatal guard silently passes; the run then
        # dies with Docker's own "port is already allocated" and exit 1.
        # A successful connect proves a listener on every platform.
        #
        # Order matters: this must precede the bind, which would otherwise be
        # testing against the socket this call just bound.
        #
        # Keep the timeout short. Measured on Windows 11 / Docker Desktop, a
        # container-held port connects in under 25ms, but a *free* port never
        # refuses quickly -- it burns the whole timeout -- so this is the cost
        # of every negative answer. find_available_port() pays it once, on the
        # port it settles on, because occupied candidates answer immediately.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn_s:
            conn_s.settimeout(0.5)
            try:
                if conn_s.connect_ex((ip, int(port))) == 0:
                    return False
            except (OSError, OverflowError, ValueError):
                # An unreachable address or an out-of-range port is not
                # evidence of a listener. Leave the verdict to the bind test,
                # which already classifies both.
                pass

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            try:
                s.bind((ip, int(port)))
                return True
            except PermissionError:
                # Caught by CLASS, not by errno. Windows reports WSAEACCES
                # (10013) rather than EACCES (13) on a socket, and CPython
                # still raises PermissionError for it -- so matching the class
                # is what makes this reachable on the platform it is for.
                return self._eacces_verdict(ip, port)
            except OSError as e:
                if e.errno in (errno.EACCES, errno.EPERM, errno.EADDRINUSE):
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn_s:
                        conn_s.settimeout(0.5)
                        res = conn_s.connect_ex((ip, int(port)))
                        return res != 0
                return False
            except OverflowError:
                return False

    def find_available_port(self, ip, start_port, exclude=None):
        """Finds the next available port starting from a given number.

        LDM-#2123 adds the reservation probe, and it probes the WILDCARD
        address rather than `ip`. That is deliberate and is the point of it.

        Callers pass `127.0.0.1` here, but Docker publishes on `0.0.0.0`, and
        the two are not interchangeable for this question. Whether Windows
        refuses a loopback bind inside a WinNAT-reserved range or only the
        wildcard one, binding the wildcard is what Docker will actually do --
        so asking the same question Docker asks cannot be wrong about the
        answer Docker gets.

        Ordering is load-bearing. `check_port` runs first because it short-
        circuits on anything already occupied and carries the connect timeout;
        the bind probe only runs for a candidate that has otherwise been
        accepted.
        """
        port = int(start_port)
        exclude_ports = exclude or []
        while (
            port in exclude_ports
            or not self.check_port(ip, port)
            or self.port_is_reserved("", port)
        ):
            port += 1
            if port > 65535:
                UI.die("No available ports found.")
        return port

    @staticmethod
    def _project_uuid_at(path):
        """Reads the stable UUID of the project rooted at `path`, or None.

        None is a legitimate answer, not an error: a project written before
        LDM-#1393 has no UUID until something writes its meta again. Callers
        must treat an unknown identity as "cannot prove these are the same
        project" and fall back to the pre-UUID behaviour.
        """
        from ldm_core.utils import project_meta_file, read_meta

        meta_file = project_meta_file(path)
        if meta_file is None:
            return None
        with contextlib.suppress(Exception):
            return (read_meta(meta_file) or {}).get("uuid")
        return None

    def check_registry_collisions(self, project_name, project_root, host_name=None):  # noqa: C901, PLR0912, PLR0915
        """Checks if another project with the same name or hostname exists at a different path."""
        from ldm_core.constants import REGISTRY_FILE

        actual_home = get_actual_home()
        registry_path = actual_home / ".ldm" / REGISTRY_FILE
        if not registry_path.exists():
            return

        try:
            registry = json.loads(registry_path.read_text())
        except Exception as e:
            UI.warning(f"Failed to load registry: {e}")
            return

        # Robust path resolution
        if isinstance(project_root, dict):
            current_root_path = Path(project_root.get("root", ".")).resolve()
        else:
            current_root_path = Path(project_root).resolve()

        # 1. Check Project Name
        existing_path = registry.get(project_name)
        if existing_path:
            if isinstance(existing_path, dict):
                existing_path = existing_path.get("path")

            abs_existing = str(Path(existing_path).resolve())
            abs_current = str(current_root_path)

            if abs_existing != abs_current:
                # LDM-#1393: the name is the user's key and can legitimately
                # describe two different projects, so a name match at a new path
                # is ambiguous on its own. The UUID resolves it: identical means
                # this is the *same* project that has moved, which is not a
                # collision at all -- the later register_project() call simply
                # re-points the path. Only differing (or unknown) identities
                # reach the conflict handling below.
                existing_entry = registry.get(project_name)
                existing_uuid = (
                    existing_entry.get("uuid")
                    if isinstance(existing_entry, dict)
                    else None
                )
                incoming_uuid = self._project_uuid_at(current_root_path)
                if existing_uuid and incoming_uuid and existing_uuid == incoming_uuid:
                    UI.detail(
                        f"Project '{project_name}' moved from {existing_path} to "
                        f"{abs_current}; updating its registered path."
                    )
                    return

                if not Path(abs_existing).exists():
                    UI.detail(
                        f"Stale registry entry found for project '{project_name}' at: {existing_path} (path no longer exists). Cleaning up..."
                    )
                    self.unregister_project(project_name)
                    try:
                        registry = json.loads(registry_path.read_text())
                    except Exception:
                        registry = {}
                else:
                    overwrite = getattr(self.args, "overwrite_registry", False)
                    if not overwrite:
                        # LDM-#1393: `non_interactive` used to set overwrite=True
                        # here, silently unregistering the other project and
                        # running `compose down -v` against it -- destroying its
                        # volumes without telling anyone. `--overwrite-registry`
                        # exists precisely to authorise that, and the error below
                        # already names it, so automation must pass it explicitly
                        # rather than have it inferred from `-y`.
                        if not self.non_interactive:
                            UI.warning(
                                f"Two different projects are both called "
                                f"'{project_name}':"
                            )
                            UI.raw(f"    already registered:  {existing_path}")
                            UI.raw(f"    being registered:    {abs_current}")
                            ans = UI.ask(
                                "Unregister the one already registered and use "
                                "this path instead? Its containers and volumes "
                                "will be destroyed. [y/N]",
                                "N",
                            ).upper()
                            if ans == "Y":
                                overwrite = True

                    if overwrite:
                        # Automatically stop/down the old project stack if docker-compose.yml exists
                        old_root = Path(existing_path).resolve()
                        if (old_root / "docker-compose.yml").exists():
                            from ldm_core.utils import get_compose_cmd

                            compose_base = get_compose_cmd()
                            UI.detail(
                                f"Tearing down conflicting stack at: {existing_path}..."
                            )
                            try:
                                capture = not (UI.INFO_MODE or UI.VERBOSE)
                                self.run_command(
                                    [*compose_base, "down", "-v", "--remove-orphans"],
                                    check=False,
                                    capture_output=capture,
                                    cwd=str(old_root),
                                )
                            except Exception as e:
                                UI.warning(
                                    f"Failed to run compose down for old project stack: {e}"
                                )

                        UI.detail(
                            f"Unregistering existing project '{project_name}' from: {existing_path}"
                        )
                        self.unregister_project(project_name)
                        try:
                            registry = json.loads(registry_path.read_text())
                        except Exception:
                            registry = {}

                    else:
                        UI.die(
                            f"Project collision: '{project_name}' is already registered at:\n"
                            f"  {UI.CYAN}{existing_path}{UI.COLOR_OFF}\n"
                            f"Current path:\n"
                            f"  {UI.CYAN}{abs_current}{UI.COLOR_OFF}\n\n"
                            f"Run {UI.BOLD}ldm down --delete{UI.COLOR_OFF} in the original folder to remove it, "
                            f"or run with {UI.BOLD}--overwrite-registry{UI.COLOR_OFF} to automatically overwrite the registry."
                        )

        # 2. Check Hostname (if provided and not localhost)
        if host_name and host_name != "localhost":
            for name, data in registry.items():
                if name == project_name:
                    continue

                existing_host = None
                existing_path = None
                if isinstance(data, dict):
                    existing_host = data.get("host")
                    existing_path = data.get("path")

                if existing_host == host_name:
                    abs_existing = str(Path(existing_path).resolve())
                    abs_current = str(current_root_path)

                    if abs_existing != abs_current:
                        UI.die(
                            f"Hostname collision: '{host_name}' is already registered for project '{name}' at:\n"
                            f"  {UI.CYAN}{existing_path}{UI.COLOR_OFF}\n\n"
                            f"Each project must have a unique Virtual Hostname."
                        )

    def register_project(self, project_name, project_root, host_name=None):
        """Registers a project in the global registry."""
        from ldm_core.constants import REGISTRY_FILE
        from ldm_core.utils import safe_write_text

        actual_home = get_actual_home()
        ldm_dir = actual_home / ".ldm"
        from ldm_core.utils import safe_mkdir

        safe_mkdir(ldm_dir, parents=True, exist_ok=True)

        registry_path = ldm_dir / REGISTRY_FILE

        registry = {}
        if registry_path.exists():
            with contextlib.suppress(Exception):
                registry = json.loads(registry_path.read_text())

        # We store both path and host for better collision detection, plus the
        # project's UUID (LDM-#1393) -- the primary key that distinguishes a
        # project that moved from a different project sharing its name.
        resolved_root = Path(project_root).resolve()
        entry = {
            "path": str(resolved_root),
            "host": host_name,
            "last_seen": time.time(),
        }
        project_uuid = self._project_uuid_at(resolved_root)
        if project_uuid:
            entry["uuid"] = project_uuid
        registry[project_name] = entry

        try:
            safe_write_text(registry_path, json.dumps(registry, indent=4))
        except Exception as e:
            UI.warning(f"Failed to update registry: {e}")

    def unregister_project(self, project_name):
        """Removes a project from the global registry."""
        from ldm_core.constants import REGISTRY_FILE
        from ldm_core.utils import safe_write_text

        actual_home = get_actual_home()
        registry_path = actual_home / ".ldm" / REGISTRY_FILE

        if not registry_path.exists():
            return

        try:
            registry = json.loads(registry_path.read_text())
            if project_name in registry:
                del registry[project_name]
                safe_write_text(registry_path, json.dumps(registry, indent=4))
        except Exception:
            pass

    def _check_java_version(self, expected="21"):
        """Verifies the system Java version."""
        java_bin = shutil.which("java")
        if not java_bin:
            return False
        try:
            # Bandit: B603 (subprocess_without_shell_equals_true) is a general warning.
            res = subprocess.run(  # nosec B603
                [java_bin, "-version"], capture_output=True, text=True, check=True
            )
            output = res.stderr

            # LDM-#1660: the dot must be OPTIONAL. OpenJDK GA releases print no
            # dotted component until their first update lands -- `openjdk
            # version "25" 2025-09-16` -- and requiring `\.` made that string
            # match nothing at all, so the code below reported a version
            # mismatch for a JDK *newer* than required.
            match = re.search(r'version\s+"(\d+)(?:[._]|")', output)
            if match:
                actual_version = int(match.group(1))
                if actual_version >= int(expected):
                    if self.verbose:
                        UI.detail(
                            f"Verified system Java version is JDK {actual_version} (>= {expected})"
                        )
                    return True
            UI.error(
                f"System Java version mismatch. Expected JDK {expected} or higher."
            )
            print(f"{UI.WHITE}Actual output:{UI.COLOR_OFF}\n{output.strip()}")
            return False
        except Exception as e:
            UI.error(f"Failed to verify Java version: {e}")
            return False

    def _check_gradle_java_version(self, gradlew_path, expected="21"):
        """Verifies the JVM version used by Gradle."""
        try:
            if platform.system().lower() != "windows":
                # Bandit: B103 (chmod 0o755) is safe for gradlew as it needs to be executable.
                try:
                    os.chmod(gradlew_path, 0o755)  # nosec B103
                except Exception:
                    pass
            # Bandit: B603 (subprocess_without_shell_equals_true) is a general warning.
            res = subprocess.run(  # nosec B603
                [str(gradlew_path), "-v"], capture_output=True, text=True, check=True
            )
            output = res.stdout
            # LDM-#1660: same optional dot as _check_java_version above --
            # Gradle reports `JVM: 25 (Eclipse Adoptium 25+36)` for a GA build.
            match = re.search(r"JVM:\s+(\d+)(?:[.\s]|$)", output)
            if match:
                actual_version = int(match.group(1))
                if actual_version >= int(expected):
                    if self.verbose:
                        UI.detail(
                            f"Verified Gradle JVM version is JDK {actual_version} (>= {expected})"
                        )
                    return True
            UI.error(f"Gradle JVM version mismatch. Expected JDK {expected} or higher.")
            print(f"{UI.WHITE}Actual output:{UI.COLOR_OFF}\n{output.strip()}")
            return False
        except Exception as e:
            UI.error(f"Failed to verify Gradle JVM version: {e}")
            return False

    def read_meta(self, path, strict=False):
        """Reads project metadata, supporting both modern and legacy filenames.

        LDM-#1522: strict=True is for callers verifying a package manifest,
        where an unreadable file must not be indistinguishable from a silent
        one. It propagates MetaReadError instead of degrading to {}.
        """
        import os

        from ldm_core.utils import MetaReadError, read_meta

        # If passed a dict, return it (already loaded)
        if isinstance(path, dict):
            return path
        # If passed a directory (as string or Path), look for metadata files
        try:
            p_str = str(path)
            if os.path.isdir(p_str):
                for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]:
                    f_path = os.path.join(p_str, f)
                    if os.path.exists(f_path):
                        return read_meta(Path(f_path), strict=strict)
                if strict:
                    raise MetaReadError(f"No metadata file found in {p_str}")
                return {}
        except MetaReadError:
            # LDM-#1522: never swallowed. The bare `except Exception: pass`
            # below exists to tolerate odd paths, not to hide a parse failure
            # the caller explicitly asked to be told about.
            raise
        except Exception:
            pass
        return read_meta(path, strict=strict)

    @staticmethod
    def _ensure_project_uuid(target, meta):
        """Guarantees the project carries a stable internal UUID (LDM-#1393).

        The UUID is LDM's primary key for a project. The project *name* is the
        user's key -- unique, and what every command resolves by -- but it is
        chosen by the user and can therefore collide, which is how registering a
        project copied in from elsewhere could silently unregister an unrelated
        one and tear down its volumes.

        Deliberately never surfaced by default: users think in names.

        It is read back from the existing meta file rather than taken only from
        the passed dict, because callers routinely read a meta, build a fresh
        dict from a subset of it, and write that back. Trusting the dict alone
        would mint a *new* UUID on such a write and silently change the
        project's identity -- worse than not having one.
        """
        if meta.get("uuid"):
            return meta

        from ldm_core.utils import read_meta

        carried = None
        if target.exists():
            with contextlib.suppress(Exception):
                carried = (read_meta(target) or {}).get("uuid")

        # Mutated in place, not copied. The UUID belongs to the project, and
        # everything downstream of the write -- notably the compose builder,
        # which stamps it onto the ownership labels (LDM-#1395) -- reads the
        # caller's dict. Returning a copy left that dict without the key, so the
        # labels were silently never applied even though the meta file on disk
        # had it. Caught by asserting against a real `ldm init` rather than a
        # meta dict with the uuid pre-set by the test.
        meta["uuid"] = carried or str(uuid.uuid4())
        return meta

    def write_meta(self, path, meta):
        """Writes project metadata, preserving the existing filename if possible."""
        from ldm_core.utils import resolve_meta_file_path, safe_mkdir, write_meta

        # If passed a dict as path, skip (logic error in caller)
        if isinstance(path, dict):
            return

        try:
            target = resolve_meta_file_path(path)
            safe_mkdir(target.parent, parents=True, exist_ok=True)
            # LDM-#1393: every write goes through here, so this is also where an
            # existing project without a UUID gets one, on first touch.
            write_meta(target, self._ensure_project_uuid(target, meta))
        except Exception:
            pass

    def run_command(
        self,
        cmd,
        check=True,
        cwd=None,
        env=None,
        capture_output=True,
        stdout_file=None,
        timeout=None,
        merge_stderr=False,
    ):
        """Thin wrapper over utils.run_command.

        LDM-#1306: `timeout` is forwarded so callers can bound Docker and
        registry operations. Without it, every call through this wrapper was
        unbounded regardless of what utils.run_command supported, so a stalled
        pull or wedged mount hung indefinitely with no output.
        """
        from ldm_core.utils import run_command

        # Safety: If cwd is a dictionary (common error in refactored handlers), extract root
        if isinstance(cwd, dict):
            cwd = str(cwd.get("root", "."))
        elif hasattr(cwd, "resolve"):  # Path-like
            cwd = str(cwd)

        return run_command(
            cmd,
            check=check,
            cwd=cwd,
            env=env,
            capture_output=capture_output,
            verbose=self.verbose,
            stdout_file=stdout_file,
            timeout=timeout,
            merge_stderr=merge_stderr,
        )

    def require_compose(self, root_path, silent=False):
        """Verifies that a docker-compose.yml file exists in the project root."""
        if not root_path or not (root_path / "docker-compose.yml").exists():
            if not silent:
                UI.error(f"docker-compose.yml not found in {root_path}")
            return False
        return True

    def resolve_container(self, project_name, service="liferay", target_name=None):
        """Resolves a service to an actual container name or ID via labels."""
        from ldm_core.docker_service import DockerService
        from ldm_core.utils import sanitize_id

        safe_name = sanitize_id(project_name)
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        cmd = [
            *docker_prefix,
            "ps",
            "-a",
            "--format",
            "{{.Names}}",
            "-f",
            f"label=com.liferay.ldm.project={safe_name}",
            "-f",
            f"label=com.docker.compose.service={service}",
        ]
        res = self.run_command(cmd, check=False)
        if res:
            # Return the first matching name
            return res.splitlines()[0].strip()

        # Fallback to standard naming convention
        return f"{safe_name}-{service}-1"

    def get_container_status(self, container_name, target_name=None):
        """Returns the health or status of a container."""
        from ldm_core.docker_service import DockerService

        try:
            # First try to get health status
            health = DockerService.get_health(container_name, target_name=target_name)
            if health and health != "unknown":
                return health

            # Fallback to general state
            status = DockerService.get_status(container_name, target_name=target_name)
            if status and status != "unknown":
                return status
        except Exception:
            pass
        return "unknown"

    def get_container_state(self, container_name, target_name=None):
        """Returns a container's state ('running', 'exited', ...), never its
        health: an exited container can keep a stale 'healthy' (LDM-#2429).
        'unknown' when the container does not exist."""
        from ldm_core.docker_service import DockerService

        try:
            return DockerService.get_status(container_name, target_name=target_name)
        except Exception:
            return "unknown"

    def select_project_interactively(self, roots=None, heading="Select Project"):  # noqa: C901, PLR0912
        """Prompts the user to select a project from a list."""
        if self.non_interactive:
            return None

        project_roots = roots or self.find_dxp_roots()
        if not project_roots:
            return None

        # Fuzzy selection loop
        filter_str = ""
        while True:
            UI.heading(heading)
            filtered = [
                r
                for r in project_roots
                if not filter_str or filter_str.lower() in r["path"].name.lower()
            ]

            if not filtered:
                UI.warning(
                    f"No projects match '{filter_str}'. Clear filter (Enter) or 'q' to quit."
                )
                filter_str = ""
                continue

            # LDM-#2719: a filter that matched was applied without a word, so
            # the redrawn list read as the question simply being asked again.
            if filter_str:
                if len(filtered) == len(project_roots):
                    # Matching every project changes nothing, so the input was
                    # almost certainly meant as an option, not a filter.
                    UI.warning(
                        f"'{filter_str}' is not an option, and every project "
                        "contains it. Enter a number, n, s or q."
                    )
                    filter_str = ""
                else:
                    UI.info(
                        f"Showing projects whose name contains '{filter_str}' "
                        f"({len(filtered)} of {len(project_roots)}). "
                        "Press Enter to clear the filter."
                    )

            # Check for duplicate names to decide if we need to show paths
            names = [r["path"].name for r in filtered]
            from collections import Counter

            counts = Counter(names)

            for i, r in enumerate(filtered):
                name = r["path"].name
                version = r["version"]
                path_obj = r["path"]

                display_line = f"[{i + 1}] {name} [{UI.CYAN}{version}{UI.COLOR_OFF}]"

                # If there are duplicates, or if we want to always show a hint of where it is
                if counts[name] > 1:
                    # Try to make path relative to home or CWD
                    from ldm_core.utils import get_actual_home

                    home = get_actual_home()
                    try:
                        if path_obj.is_relative_to(home):
                            display_path = f"~/{path_obj.relative_to(home)}"
                        elif path_obj.is_relative_to(Path.cwd()):
                            display_path = f"./{path_obj.relative_to(Path.cwd())}"
                        else:
                            display_path = str(path_obj)
                    except Exception:
                        display_path = str(path_obj)

                    display_line = f"[{i + 1}] {name} {UI.DIM}({display_path}){UI.COLOR_OFF} [{UI.CYAN}{version}{UI.COLOR_OFF}]"

                print(display_line)

            prompt = "\nSelect index, type to filter"
            if filter_str:
                prompt += f" (Current: {UI.CYAN}{filter_str}{UI.COLOR_OFF})"
            prompt += ", 'n' for new, 's' to skip, or 'q' to quit"

            choice = UI.ask(prompt, "1" if len(filtered) == 1 else None)

            if not choice:
                if filter_str:
                    filter_str = ""
                    continue
                return None

            if str(choice).lower() == "q":
                sys.exit(0)
            if str(choice).lower() == "s":
                return None
            if str(choice).lower() == "n":
                return {"new": True}

            # If choice is numeric, it's an index selection
            if str(choice).isdigit():
                idx = int(choice) - 1
                if 0 <= idx < len(filtered):
                    return filtered[idx]
                UI.error(f"Invalid index: {choice}")
            else:
                # Treat as filter string
                filter_str = str(choice)

    def detect_project_path(
        self, project_id=None, for_init=False, fatal=True, interactive=True
    ):
        """Resolve a project path, optionally without ever asking.

        LDM-#2102: `interactive=False` is for commands whose scope is the
        MACHINE rather than a project -- `infra setup` reached the picker
        and the answer silently determined machine-wide database topology,
        from a list ordered by discovery rather than relevance. Such a
        command should use whatever the cwd already implies, or nothing.
        """
        path = self._detect_project_path_raw(
            project_id, for_init=for_init, fatal=fatal, interactive=interactive
        )
        if path and for_init:
            # LDM-#2457: every path that creates, adopts, imports or runs a
            # project resolves it here with `for_init=True` -- `run`/`init`,
            # every `import` variant (and so `link`/`clone`), `quickstart`,
            # hydration and snapshot restore. Refused before the lock, and
            # before any compose or docker command.
            self._refuse_reserved_compose_name(path)
        if path:
            self._acquire_lock_if_needed(path)
            self._check_external_drive_warning(path)
        return path

    def _refuse_reserved_compose_name(self, project_path):
        """Refuse a project whose Compose project name LDM reserves (LDM-#2457).

        The name checked is the one `ComposeHandler` writes as `name:` -- meta
        `container_name`, else the directory name -- so an existing project
        whose metadata names it `resources` is refused as well.
        """
        meta: dict = {}
        with contextlib.suppress(Exception):
            if Path(project_path).exists():
                meta = self.read_meta(project_path) or {}
        refuse_reserved_project_name(
            meta.get("container_name") or Path(project_path).name
        )

    def _check_external_drive_warning(self, project_path):
        """Warns the user if the project is located on a macOS external drive (/Volumes/)."""
        # LDM-#1092: deduplicate external-drive warning across all handler/service
        # instances in the process by tracking warned paths on BaseHandler.
        warned_paths: set[Path] = getattr(BaseHandler, "_warned_volume_paths", set())
        if getattr(self, "_warned_volumes", False):
            return

        try:
            resolved_path = Path(project_path).resolve()
            if resolved_path in warned_paths:
                return

            if len(resolved_path.parts) >= 2 and resolved_path.parts[1] == "Volumes":
                self._warned_volumes = True
                warned_paths.add(resolved_path)
                BaseHandler._warned_volume_paths = warned_paths  # type: ignore[attr-defined]

                marker_file = resolved_path / ".ldm_external_drive_accepted"
                if marker_file.exists():
                    return

                UI.warning(
                    f"Project path '{resolved_path}' is located on an external drive (/Volumes/)."
                )
                UI.warning(
                    "Running Docker bind-mounts against macOS external drives can cause performance issues or OSGi lock crashes."
                )
                UI.warning(
                    "You may need to use the '--fix-permissions' flag if you encounter file permission errors."
                )

                if sys.stdout.isatty() and not getattr(UI, "NON_INTERACTIVE", False):
                    if not UI.confirm("Do you want to continue?", default="Y"):
                        UI.die("Aborted by user.")
                    else:
                        try:
                            resolved_path.mkdir(parents=True, exist_ok=True)
                            marker_file.touch()
                        except Exception:
                            pass
        except Exception:
            pass

    def _acquire_lock_if_needed(self, path):
        if not path:
            return

        lock_commands = {
            "run",
            "up",
            "stop",
            "restart",
            "down",
            "rm",
            "deploy",
            "snapshot",
            "restore",
            "hydrate",
            "import",
            "init-from",
            "scale",
        }
        cmd = getattr(self.args, "command", None)
        subcmd = getattr(self.args, "subcommand", None)

        is_config_lock = cmd == "config" and subcmd in [
            "edit",
            "rebuild-properties",
            "revert-properties",
            "reset-properties",
        ]
        is_rescue_lock = cmd == "system" and subcmd == "rescue"

        clear_lock = False
        if hasattr(self, "args") and self.args is not None:
            clear_lock = getattr(self.args, "clear_lock", False)

        if not clear_lock and (
            cmd in lock_commands or is_config_lock or is_rescue_lock
        ):
            from ldm_core.utils import ProjectLock

            mgr = getattr(self, "manager", None) or self
            if not hasattr(mgr, "_active_locks"):
                mgr._active_locks = {}  # type: ignore[attr-defined, union-attr]

            path_key = Path(path).resolve().as_posix()
            if path_key not in mgr._active_locks:  # type: ignore[attr-defined, union-attr]
                lock = ProjectLock(path)
                try:
                    lock.acquire()
                    mgr._active_locks[path_key] = lock  # type: ignore[attr-defined, union-attr]
                except RuntimeError as e:
                    UI.die(str(e))

    def _detect_project_path_raw(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self, project_id=None, for_init=False, fatal=True, interactive=True
    ):
        """Resolves a project ID or path to a full filesystem path."""
        no_home_warn = False
        if hasattr(self, "args") and self.args is not None:
            val = getattr(self.args, "no_home_warn", False)
            if not hasattr(val, "_mock_return_value"):
                no_home_warn = bool(val)
        if not no_home_warn and hasattr(self, "defaults") and self.defaults is not None:
            val = self.defaults.get("no_home_warn", "false")
            if not hasattr(val, "_mock_return_value"):
                no_home_warn = str(val).lower() == "true"

        cwd = safe_cwd()
        if cwd:
            try:
                resolved_cwd = cwd.resolve()
                home = get_actual_home().resolve()
                if resolved_cwd == home:
                    if not no_home_warn and not getattr(
                        BaseHandler, "_warned_home", False
                    ):
                        BaseHandler._warned_home = True  # type: ignore[attr-defined]
                        UI.warning(
                            "You are running LDM from your Home directory. "
                            "For better performance and to avoid noise, it is recommended to "
                            "run LDM from a dedicated workspace folder (e.g. ~/ldm)."
                        )
                        UI.interruptible_pause(5, "Press CTRL+C to cancel ")
            except Exception:
                pass

        pid = (
            project_id
            or getattr(self.args, "project", None)
            or getattr(self.args, "project_flag", None)
        )

        idx_flag = None
        if hasattr(self, "args") and self.args is not None:
            val = getattr(self.args, "index_flag", None)
            if val is not None and not hasattr(val, "_mock_return_value"):
                idx_flag = val

        if idx_flag is not None:
            try:
                idx = int(idx_flag)
                roots = self.find_dxp_roots()
                if 1 <= idx <= len(roots):
                    return roots[idx - 1]["path"].resolve()
                if fatal:
                    UI.die(
                        f"Invalid project index: {idx}. Total available projects: {len(roots)}"
                    )
                return None
            except (ValueError, TypeError):
                pass

        if pid:
            p = Path(pid).expanduser().resolve()
            # Safety: exists() can raise PermissionError if the dir is 0700 root-owned
            try:
                # Support multiple metadata filenames
                has_meta = any(
                    (p / f).exists()
                    for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]
                )
                if has_meta:
                    # If the project is directly in the home directory, warn the user
                    if (
                        p.parent == Path.home().resolve()
                        and not no_home_warn
                        and not getattr(BaseHandler, "_warned_home", False)
                    ):
                        BaseHandler._warned_home = True  # type: ignore[attr-defined]
                    return p
            except PermissionError:
                # If we get permission denied, but the path exists, it's definitely the project
                if p.is_dir():
                    return p

            # Discovery Search paths
            search_dirs = []
            custom_workspace = os.environ.get("LDM_WORKSPACE")

            if custom_workspace:
                search_dirs.append(Path(custom_workspace).expanduser().resolve())
            else:
                cwd = safe_cwd()
                search_dirs = []
                if cwd:
                    search_dirs.extend([cwd, cwd.parent])
                search_dirs.append(get_actual_home() / "ldm")

                # Only fallback to SCRIPT_DIR if we are NOT initializing a new project
                if not for_init:
                    search_dirs.append(SCRIPT_DIR)

                # MacOS specific fallback
                if Path("/Volumes/SanDisk/ldm").exists():
                    search_dirs.append(Path("/Volumes/SanDisk/ldm"))

            # LDM-383: Priority 4 - Global Registry
            from ldm_core.constants import REGISTRY_FILE

            registry_path = get_actual_home() / ".ldm" / REGISTRY_FILE
            if registry_path.exists():
                try:
                    registry = json.loads(registry_path.read_text())
                    for name, data in registry.items():
                        path_str = data.get("path") if isinstance(data, dict) else data
                        if path_str:
                            item = Path(path_str)
                            if item.exists() and item.is_dir():
                                # Check if this registered project matches the PID
                                if pid in (item.name, name):
                                    return item.resolve()

                                # Deep check metadata if folder name didn't match
                                meta_file = None
                                for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]:
                                    if (item / f).exists():
                                        meta_file = item / f
                                        break
                                if meta_file:
                                    meta = self.read_meta(item)
                                    if (
                                        meta.get("project_name") == pid
                                        or meta.get("container_name") == pid
                                    ):
                                        return item.resolve()
                except Exception:
                    pass

            for s_dir in search_dirs:
                if not s_dir.exists():
                    continue
                p_test = s_dir / pid
                try:
                    # Support multiple metadata filenames
                    has_meta = any(
                        (p_test / f).exists()
                        for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]
                    )
                    has_structure = (p_test / "files").exists() and (
                        p_test / "deploy"
                    ).exists()
                    if has_meta or has_structure:
                        return p_test
                except PermissionError:
                    if p_test.is_dir():
                        return p_test

            for s_dir in search_dirs:
                if not s_dir.exists():
                    continue
                try:
                    for item in s_dir.iterdir():
                        if item.is_dir() and not item.name.startswith("."):
                            # Support multiple metadata filenames
                            meta_file = None
                            for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]:
                                if (item / f).exists():
                                    meta_file = item / f
                                    break

                            try:
                                if meta_file:
                                    meta = self.read_meta(item)
                                    # LDM-383: Match by folder name, project_name, or container_name
                                    if (
                                        item.name == pid
                                        or meta.get("project_name") == pid
                                        or meta.get("container_name") == pid
                                    ):
                                        return item.resolve()
                            except PermissionError:
                                continue
                except Exception:  # nosec B112
                    continue

        cwd = safe_cwd()
        if cwd:
            cwd = cwd.resolve()
            # Check for multiple metadata filenames
            has_meta = any(
                (cwd / f).exists()
                for f in ["meta", ".liferay-docker.meta", ".ldm.meta"]
            )

            # LDM-383: If pid is provided, check if CWD metadata matches it
            if pid and has_meta:
                try:
                    meta = self.read_meta(cwd)
                    if (
                        cwd.name == pid
                        or meta.get("project_name") == pid
                        or meta.get("container_name") == pid
                    ):
                        return cwd
                except Exception:
                    pass

            if (
                (cwd / "files" / "portal-ext.properties").exists()
                or (cwd / "deploy").exists()
                or has_meta
            ):
                # If no pid or pid matches directory name, return CWD
                if not pid or cwd.name == pid:
                    return cwd

        if pid and for_init:
            p = Path(pid).expanduser().resolve()
            if p.is_file():
                if fatal:
                    UI.die(
                        f"Cannot initialize project: '{p}' already exists and is a file."
                    )
                return None
            # LDM-#1120: a bare project name resolved here is relative to
            # CWD/search dirs, not necessarily the workspace the caller
            # intended -- if it happens to collide with the name of an
            # unrelated, pre-existing git checkout (e.g. a developer's own
            # separate clone of the same upstream repo living alongside
            # LDM's workspace), this path previously returned it silently
            # with zero verification, and callers like quickstart/import's
            # snapshot-restore then wrote/deleted directly into it --
            # confirmed to have destroyed ~150 tracked files in a real
            # repo, twice. Refuse when the resolved directory already has
            # a .git of its own and no LDM metadata, unless --force.
            if p.exists() and (p / ".git").exists():
                has_own_meta = any(
                    (p / f).exists()
                    for f in ("meta", ".liferay-docker.meta", ".ldm.meta")
                )
                force = (
                    getattr(self.args, "force", False)
                    if hasattr(self, "args")
                    else False
                )
                if not has_own_meta and not force:
                    if fatal:
                        UI.die(
                            f"'{p}' looks like an unrelated git repository (contains "
                            "its own .git directory) with no existing LDM project "
                            "metadata. Refusing to initialize a new LDM project here "
                            "-- this would risk overwriting or deleting tracked "
                            "source during snapshot-restore/reset operations. Pass "
                            "--force if this is genuinely intended, or run from a "
                            "different directory / choose a different project name."
                        )
                    return None
            if p.parent.exists():
                no_home_warn = (
                    getattr(self.args, "no_home_warn", False)
                    if hasattr(self, "args")
                    else False
                )
                if (
                    p.parent == Path.home().resolve()
                    and not no_home_warn
                    and not getattr(BaseHandler, "_warned_home", False)
                ):
                    BaseHandler._warned_home = True  # type: ignore[attr-defined]
                    UI.warning(
                        "You are running LDM from your Home directory. "
                        "For better performance and to avoid noise, it is recommended to "
                        "run LDM from a dedicated workspace folder (e.g. ~/ldm)."
                    )
                    UI.interruptible_pause(5, "Press CTRL+C to cancel ")
                return p

        if pid and str(pid).isdigit():
            idx = int(pid)
            roots = self.find_dxp_roots()
            if 1 <= idx <= len(roots):
                return roots[idx - 1]["path"].resolve()

        if pid:
            # If we reached here, a PID was specified but not found in any search dir or CWD
            if not for_init and fatal:
                # LDM-#1344: the searched-location list is diagnostic detail, not
                # something the user can act on -- it was dominated by the shiv
                # site-packages path and repeated entries, and offered no next
                # step. Default output is now the failure plus that next step;
                # the locations move behind --verbose/--info, the tier UI.detail
                # already occupies.
                verbose = UI.VERBOSE or UI.INFO_MODE
                UI.die(
                    f"Project '{pid}' not found.",
                    details=(
                        "Looked in:\n" + self._describe_search_locations(search_dirs)
                        if verbose
                        else None
                    ),
                    tip=(
                        "Run 'ldm list' to see the projects LDM knows about."
                        if verbose
                        else "Run 'ldm list' to see the projects LDM knows about, "
                        "or re-run with --verbose to see every location searched."
                    ),
                )
            elif not fatal:
                return None

        # LDM-#2102: a machine-scope command must not reach the picker.
        # Returning None lets the caller fall back to defaults, which is the
        # honest answer when nothing in the request names a project.
        if not interactive:
            return None

        selection = self.select_project_interactively()
        if selection and selection.get("new"):
            return None
        return selection["path"] if selection else None

    @staticmethod
    def _describe_search_locations(search_dirs):
        """Renders the discovery locations for the not-found diagnostic (LDM-#1344).

        Deduplicated and order-preserving: `cwd`, `cwd.parent` and `~/ldm`
        overlap in the common case -- running from the recommended workspace
        made `~/ldm` appear twice -- and the same path printed twice reads as a
        bug in the search rather than in the message.

        The registry is named explicitly because it *is* consulted (see the
        REGISTRY_FILE lookup earlier in `_detect_project_path_raw`) and its
        absence from the old list sent anyone debugging a miss to the wrong
        place.
        """
        from ldm_core.constants import REGISTRY_FILE

        seen = set()
        lines = []
        for d in search_dirs:
            text = str(d)
            if text in seen:
                continue
            seen.add(text)
            lines.append(f"  - {text}")

        lines.append("  - the current folder")
        lines.append(
            f"  - the project registry ({get_actual_home() / '.ldm' / REGISTRY_FILE})"
        )
        return "\n".join(lines)

    def find_dxp_roots(self, search_dir=None):
        """Discovers LDM projects via utils."""
        from ldm_core.utils import find_dxp_roots

        return find_dxp_roots(search_dir)

    def parse_version(self, tag):
        """Parses a Liferay tag into a sortable tuple."""
        if not tag:
            return (0, 0, 0)
        parts = re.findall(r"\d+", str(tag))
        return tuple(map(int, parts))

    def get_common_dir(self, project_path=None):  # noqa: PLR0911
        """Finds the 'common' directory by prioritizing Env, CWD, Project Parent, then Global ~/.ldm/common."""
        # Priority 1: Environment override
        env_common = os.environ.get("LDM_COMMON_DIR")
        if env_common:
            return Path(env_common).resolve()

        # Safety: If passed a dict, extract root
        if isinstance(project_path, dict):
            project_path = project_path.get("root", ".")

        from ldm_core.utils import safe_cwd

        cwd = safe_cwd()
        common_path = (cwd / "common") if cwd else None
        if common_path and common_path.exists():
            return common_path

        if project_path:
            p_path = Path(project_path).resolve()
            p_parent_common = p_path.parent / "common"
            if p_parent_common.exists():
                return p_parent_common

            p_grandparent_common = p_path.parent.parent / "common"
            if p_grandparent_common.exists():
                return p_grandparent_common

        exe_path = Path(sys.argv[0]).resolve()
        is_source = exe_path.suffix.lower() == ".py"

        if is_source:
            if (SCRIPT_DIR / "common").exists():
                return SCRIPT_DIR / "common"

        global_common = get_actual_home() / ".ldm" / "common"
        if global_common.exists():
            return global_common

        return (cwd / "common") if cwd else get_actual_home() / ".ldm" / "common"

    def get_common_dirs(self, project_path=None):
        """Finds all active 'common' directories in order of priority (Global first, then Local)."""
        dirs = []

        # 1. Global User Home common dir
        global_common = get_actual_home() / ".ldm" / "common"
        if global_common.exists():
            dirs.append(global_common.resolve())

        # 2. Local / Env common dir
        env_common = os.environ.get("LDM_COMMON_DIR")
        if env_common:
            env_path = Path(env_common).resolve()
            if env_path.exists() and env_path not in dirs:
                dirs.append(env_path)
        else:
            if isinstance(project_path, dict):
                project_path = project_path.get("root", ".")

            from ldm_core.utils import safe_cwd

            cwd = safe_cwd()

            candidates = []
            if cwd:
                candidates.append(cwd / "common")
            if project_path:
                p_path = Path(project_path).resolve()
                candidates.append(p_path.parent / "common")
                candidates.append(p_path.parent.parent / "common")

            for cand in candidates:
                cand_res = cand.resolve()
                if cand_res.exists():
                    if cand_res not in dirs:
                        dirs.append(cand_res)
                    break  # Only take the first matching local common dir

        return dirs

    def setup_paths(self, project_path):
        """Initializes a standard path dictionary for a project."""
        # Safety: If passed a dict (common error in refactored handlers), extract root
        if isinstance(project_path, dict):
            project_path = project_path.get("root", ".")
        elif hasattr(project_path, "resolve"):  # Path-like
            project_path = str(project_path)

        root = Path(project_path).resolve()
        common_dirs = self.get_common_dirs(root)
        common_path = common_dirs[-1] if common_dirs else self.get_common_dir(root)
        return {
            "root": root,
            "common": common_path,
            "common_dirs": common_dirs,
            "data": root / "data",
            "deploy": root / "deploy",
            "files": root / "files",
            "osgi": root / "osgi",
            "configs": root / "osgi" / "configs",
            "marketplace": root / "osgi" / "marketplace",
            "state": root / "osgi" / "state",
            "modules": root / "osgi" / "modules",
            "backups": root / "snapshots",
            "cx": root / "osgi" / "client-extensions",
            "routes": root / "routes",
            "scripts": root / "scripts",
            "logs": root / "logs",
            "log4j": root / "osgi" / "log4j",
            "portal_log4j": root / "osgi" / "portal-log4j",
            "ce_dir": root / "client-extensions",
            "compose": root / "docker-compose.yml",
        }

    def verify_runtime_environment(self, paths):  # noqa: C901, PLR0912, PLR0915
        """Verifies volume mounts and synchronizes permissions across the project root."""
        # Safety: If passed a direct path (common error in refactored handlers), initialize paths dict
        if not isinstance(paths, dict):
            paths = self.setup_paths(paths)

        root = paths["root"]
        system_type = platform.system().lower()

        if system_type in ["darwin", "linux"]:
            # Ensure the project root actually exists before we try to write to it
            try:
                if not root.exists():
                    from ldm_core.utils import safe_mkdir

                    safe_mkdir(root, parents=True, exist_ok=True)
            except Exception as e:
                if self.verbose:
                    UI.warning(f"Could not ensure root directory exists: {e}")

            from ldm_core.config import get_active_target

            target_name = getattr(self, "target", None) or getattr(
                getattr(self, "args", None), "node", None
            )
            active_target = get_active_target(target_name)
            is_remote_target = (
                active_target is not None and active_target.name != "local"
            )

            if is_remote_target:
                if self.verbose:
                    UI.detail(
                        f"Skipping local host volume mount check for remote target '{active_target.name}'."
                    )
                return

            # Regression fix: this call used check=True (the run_command
            # default) with no guard for "docker isn't installed at all"
            # -- only for "a remote target is active." On a machine/CI
            # runner with no docker binary at all (e.g. GitHub Actions'
            # macos-latest, which has never shipped Docker), this hit
            # run_command's FileNotFoundError handler and hard sys.exit(127)
            # ("Command not found: docker"), even for `ldm init --no-up`,
            # which never intends to touch Docker at all. Matches the
            # existing shutil.which("docker") guard pattern already used
            # elsewhere (e.g. pipelines/run.py's compose-syntax validation).
            if not shutil.which("docker"):
                if self.verbose:
                    UI.detail(
                        "Skipping local host volume mount check -- docker is not installed."
                    )
                return

            # LDM-#1704: the probe cannot answer under a dry run, so asking it
            # produces a confident lie.
            #
            # The check writes a sentinel with `safe_write_text` and then has a
            # container compare it. Under `LDM_DRY_RUN` the write goes to
            # `_DRY_RUN_VFS` and never reaches disk (utils.py:1477), and
            # `run_command` announces the container instead of running it -- so
            # `verify_res` is not "OK", the `else` branch fires, and the user is
            # told VOLUME MOUNTING IS BROKEN on a host where it works. `FAIL` is
            # the only verdict that branch could ever return here.
            #
            # It is not merely noise: the macOS advice that follows tells the
            # user to `colima stop` and restart with specific mount flags -- a
            # disruptive change to fix a problem they do not have. And a preview
            # that aborts at step three says nothing about steps four onward,
            # which is the entire purpose of `--dry-run`.
            if getattr(self, "dry_run", False) or (
                os.environ.get("LDM_DRY_RUN", "").lower() == "true"
            ):
                UI.warning(
                    f"  {UI.BYELLOW}- [Dry Run] Would verify Docker can mount "
                    f"{root}{UI.COLOR_OFF}"
                )
                return

            if self.verbose:
                UI.detail("Synchronizing directory permissions via Docker...")

            # LDM-#1704: the probe cannot run under dry run, and judging its
            # absent result reported a healthy host as broken. safe_write_text
            # sends the sentinel to the dry-run VFS rather than the disk, and
            # run_command announces the container instead of starting it - so
            # the comparison below was between a token never written and a
            # container that never ran, and `FAIL` was the only answer it could
            # give. It then told the user to stop and reconfigure Colima.
            #
            # Skipped rather than passed: the check genuinely did not run, and a
            # dry run printing a green mount check would be a different false
            # claim.
            if os.environ.get("LDM_DRY_RUN", "").lower() == "true":
                UI.info(
                    "[DRY RUN] Skipping Docker mount verification "
                    "(nothing is written for it to probe)."
                )
                return

            import uuid

            from ldm_core.utils import safe_write_text

            token_val = f"LDM_VERIFY_{uuid.uuid4().hex[:8]}"
            token_file = root / ".ldm_mount_check"
            try:
                safe_write_text(token_file, token_val)
            except (PermissionError, OSError) as e:
                if self.verbose:
                    UI.debug(f"Could not create mount-check token (ignoring): {e}")
                token_val = "SKIP"  # nosec B105

            try:
                # HARDENING: Mount the project root directly for the write test.
                # Mounting the parent was sometimes too aggressive on older macOS versions.

                # Aggressive sub-directory creation
                docker_cmd = (
                    "mkdir -p /workspace/data /workspace/deploy /workspace/files "
                    "/workspace/logs /workspace/osgi/state /workspace/osgi/configs "
                    "/workspace/osgi/modules /workspace/osgi/portal-log4j /workspace/osgi/log4j "
                    "/workspace/osgi/marketplace /workspace/osgi/client-extensions "
                    "/workspace/routes /workspace/snapshots 2>/dev/null || true; "
                )

                if token_val != "SKIP":  # nosec B105
                    docker_cmd += (
                        f'if [ "$(cat /workspace/.ldm_mount_check 2>/dev/null)" = "{token_val}" ]; then '
                        f"if touch /workspace/.ldm_write_test 2>/dev/null; then echo 'OK'; "
                        # If touch fails, try an aggressive fix once before
                        # reporting failure.
                        #
                        # LDM-#1507: this `777` is a last resort, not a default
                        # -- it runs only after a `touch` inside the mounted
                        # workspace has already failed, i.e. the mount is
                        # unwritable and the alternative is the `NO_WRITE` bail
                        # out below. It is the project *root*, so it is the
                        # broadest widening in the codebase; it is also the one
                        # the macOS self-healing path (`b8d6eb7e`) depends on,
                        # and the container performing the touch is not the
                        # host user, so a group-only mode would not restore the
                        # write. Narrow it only together with the failure
                        # branch it guards.
                        f"else chmod 777 /workspace 2>/dev/null; "
                        f"if touch /workspace/.ldm_write_test 2>/dev/null; then echo 'OK'; else echo 'NO_WRITE'; fi; "
                        f"fi; "
                        f"else echo 'FAIL'; fi"
                    )
                else:
                    docker_cmd += " echo 'OK'"

                # LDM-#1306: bounded, and announced before it blocks.
                #
                # This probe had no timeout, so a stalled image pull, an
                # unreachable registry or a wedged mount hung indefinitely with
                # nothing printed -- "working" and "wedged" looked identical and
                # the only recourse was to kill it and guess. Seen twice: a WSL2
                # run sitting silently at "Synchronizing Assets", and Docker Hub
                # returning HTTP 500 during v2.16.0 verification.
                #
                # 120s is deliberately generous: the probe itself takes seconds,
                # but the first run on a machine may pull the alpine image.
                #
                # check=False so a timeout returns None instead of exiting 124
                # with a generic message -- the diagnosis below is the point.
                # UI.info, not UI.detail: detail is gated behind --info/--verbose
                # (LDM-#1036), so the announcement would be invisible by default
                # -- exactly when someone is staring at a silent stall trying to
                # work out whether anything is happening.
                UI.info(
                    "Verifying Docker can mount the project directory "
                    "(pulls alpine on first use)..."
                )
                probe_name = helper_container_name("chown")
                verify_res = self.run_command(
                    [
                        "docker",
                        "run",
                        *helper_container_flags("chown", name=probe_name),
                        "-v",
                        f"{root.as_posix()}:/workspace",
                        "alpine",
                        "sh",
                        "-c",
                        docker_cmd,
                    ],
                    check=False,
                    timeout=120,
                )

                if verify_res is None:
                    # LDM-#2574: cut off before it started, `--rm` never
                    # fires; remove it by the name it was given.
                    with contextlib.suppress(Exception):
                        self.run_command(
                            ["docker", "rm", "-f", probe_name],
                            check=False,
                            timeout=15,
                        )
                    # UI.info throughout, for the same reason as the
                    # announcement above: UI.detail is gated behind
                    # --info/--verbose (LDM-#1036), so a diagnosis written with
                    # it would be invisible in exactly the situation it exists
                    # to explain -- the user would see a bare refusal.
                    UI.error("Docker mount verification did not complete.")
                    UI.info(
                        "The probe was bounded at 120s and timed out or failed. "
                        "Likely causes:"
                    )
                    UI.info(
                        "  - the 'alpine' image pull stalled, or the registry "
                        "is unreachable"
                    )
                    UI.info("  - the Docker daemon is not responding")
                    UI.info(f"  - the mount of {root} is wedged")
                    UI.info("Check with:  docker info    and    docker pull alpine")
                    UI.die(
                        "Cannot verify Docker mounting; refusing to continue.",
                        exit_code=3,
                    )

                if "OK" not in (verify_res or ""):
                    # ... (rest of error handling) ...
                    if "NO_WRITE" in (verify_res or ""):
                        UI.error("FATAL: VOLUME MOUNT IS READ-ONLY")
                        UI.detail(
                            f"{UI.BYELLOW}Reason:{UI.COLOR_OFF} Docker can see the files, but the 'liferay' user cannot write to: {root}"
                        )
                    else:
                        UI.error("FATAL: VOLUME MOUNTING IS BROKEN")
                        UI.detail(
                            f"{UI.BYELLOW}Reason:{UI.COLOR_OFF} Docker cannot see the files in: {root}"
                        )

                    engine = (
                        self.macos_docker_engine() if system_type == "darwin" else None
                    )
                    if system_type == "darwin" and engine != "colima":
                        # LDM-#2242: true for every engine, and naming none.
                        UI.info(
                            f"\nThe Docker engine cannot use {root}. Make sure "
                            "that path is shared with it, with write access."
                        )
                        if engine == "docker-desktop":
                            UI.info(
                                "Docker Desktop: Settings > Resources > File Sharing."
                            )
                    if engine == "colima":
                        actual_home = Path.home()

                        with contextlib.suppress(Exception):
                            from ldm_core.utils import get_actual_home

                            actual_home = get_actual_home()

                        cert_dir = actual_home / "liferay-docker-certs"
                        mount_hint = self.get_colima_mount_flags([root, cert_dir])

                        # Detect architecture to provide accurate advice
                        arch = platform.machine().lower()
                        is_intel = "x86" in arch or "i386" in arch

                        # LDM-#1971: the commands below were `UI.detail`, so
                        # this printed "To fix this, run:" and then nothing
                        # before `sys.exit(1)` -- a fatal error whose
                        # remediation was blank.
                        UI.info("\nTo fix this, run:")
                        UI.info("colima stop")

                        if is_intel:
                            # Intel Macs (especially on Monterey) often need sshfs with :w
                            # We explicitly suggest adding :w to the HOME mount
                            UI.info("colima start --mount /Users/$(whoami):w")
                            UI.info(
                                f"{UI.WHITE}Note: If write errors persist, try: 'colima stop' then 'colima start --vm-type vz --mount /Users/$(whoami):w'{UI.COLOR_OFF}"
                            )
                        else:
                            # Apple Silicon defaults to vz/virtiofs
                            UI.info(
                                f"colima start {mount_hint} --vm-type vz --mount-type virtiofs"
                            )

                    sys.exit(1)

                if system_type == "darwin" and self.verbose:
                    UI.success("Volume mounts verified and permissions synchronized.")

                # Only reclaim permissions for specific volumes that need it (data, state, logs, deploy, etc.)
                # Reclaiming the root itself causes ownership issues for the host user (e.g. in CI)
                from ldm_core.utils import reclaim_volume_permissions

                composer = getattr(self, "composer", None)
                if not composer and hasattr(self, "manager") and self.manager:
                    composer = getattr(self.manager, "composer", None)
                use_volumes = composer.is_using_named_volumes() if composer else False

                # LDM-#1507: `777` is load-bearing for the container-shared
                # entries here. Everything in this list is bind-mounted into
                # the Liferay container (uid 1000 for Tomcat/Equinox), or into
                # the sidecar Elasticsearch under `data/elasticsearch8`; the
                # helper chowns to the host uid (1001 on Linux CI), and a bind
                # mount does no uid translation on native Linux, so `750`
                # leaves those containers unable to write the very trees this
                # pre-boot check exists to guarantee are writable. This loop
                # passed no `chmod_val` at all until LDM-#599 (`c618419f`)
                # moved the helper's default to `750` underneath it; LDM-#645
                # (`6861e26e`, "restore native linux cross-container mapping")
                # then pinned `777` here explicitly, one release later.
                #
                # UNVERIFIED, left for a human (LDM-#1507): the widening was
                # applied to the whole list at once, so there is no per-entry
                # evidence. `backups` and `routes` in particular are plausibly
                # host-only -- `backups` holds DB dumps LDM writes itself, and
                # `routes` holds Traefik dynamic config that is only read --
                # and might take the `750` default. Nothing in the history says
                # either way, and getting it wrong breaks a boot, so they stay
                # as they are until someone verifies them on native Linux.
                for v in [
                    "data",
                    "state",
                    "logs",
                    "deploy",
                    "log4j",
                    "portal_log4j",
                    "files",
                    "configs",
                    "backups",
                    "cx",
                    "routes",
                ]:
                    if v in paths and paths[v].exists():
                        # LDM-382: Skip reclamation for data/state if they are Docker-managed volumes
                        if use_volumes and v in ["data", "state"]:
                            continue
                        reclaim_volume_permissions(paths[v], chmod_val="777")

            except Exception as e:
                if self.verbose:
                    UI.warning(f"Could not verify mounts automatically: {e}")
            finally:
                try:
                    if token_file.exists():
                        token_file.unlink()
                    write_test = root / ".ldm_write_test"
                    if write_test.exists():
                        write_test.unlink()
                except Exception:
                    pass
        else:
            pass

        for p_key in [
            "data",
            "deploy",
            "files",
            "state",
            "cx",
            "configs",
            "modules",
            "backups",
        ]:
            if p_key in paths:
                from ldm_core.utils import safe_mkdir

                safe_mkdir(paths[p_key], parents=True, exist_ok=True)

        pe_file = paths["files"] / "portal-ext.properties"
        if pe_file.exists() and pe_file.is_dir():
            UI.warning(f"Removing ghost directory at {pe_file}")
            self.safe_rmtree(pe_file)

        if not pe_file.exists():
            with contextlib.suppress(Exception):
                pe_file.touch()

    def check_docker(self):
        """Verifies Docker accessibility."""
        if os.getenv("LDM_IGNORE_DOCKER", "false").lower() == "true":
            return True

        try:
            docker_bin = shutil.which("docker")
            if not docker_bin:
                return False

            res = subprocess.run(
                [docker_bin, "version", "--format", "{{.Server.Version}}"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                return True

            if hasattr(os, "getuid") and os.getuid() == 0:
                UI.error("FATAL: RUNNING AS ROOT/SUDO IS PROHIBITED")
                if platform.system().lower() == "linux":
                    # LDM-#1971: a second, independent root check carrying the
                    # same suppressed `usermod` fix as the one in cli.py. Both
                    # were found only by auditing for the pattern rather than
                    # fixing the one site that was reported.
                    UI.info(
                        f"If you are using sudo because of Docker permissions, please run:\n"
                        f"{UI.CYAN}sudo usermod -aG docker $USER{UI.COLOR_OFF} and restart your terminal session.\n"
                    )
                sys.exit(1)

            return False
        except Exception:
            return False

    def migrate_layout(self, paths):
        """Ensures modern project directory structure and permissions."""
        # Safety: If passed a direct path (common error in refactored handlers), initialize paths dict
        if not isinstance(paths, dict):
            paths = self.setup_paths(paths)

        essential_paths = [
            "data",
            "deploy",
            "state",
            "marketplace",
            "files",
            "configs",
            "modules",
            "cx",
            "scripts",
            "routes",
            "logs",
            "log4j",
            "portal_log4j",
        ]
        for key in essential_paths:
            if key in paths:
                from ldm_core.utils import safe_mkdir

                safe_mkdir(paths[key], parents=True, exist_ok=True)

        routes_base = paths["root"] / "routes" / "default" / "dxp"
        from ldm_core.utils import safe_mkdir

        safe_mkdir(routes_base, parents=True, exist_ok=True)

    def get_resolved_ip(self, host_name):
        """Resolves a hostname to its IP address."""
        from ldm_core.hostnames import is_loopback_name

        # LDM-#2513: `*.localhost` is loopback by definition (RFC 6761). Not
        # every resolver implements that (glibc without nss-myhostname does
        # not), so it is answered here rather than asked of the OS.
        if not host_name or is_loopback_name(host_name):
            return "127.0.0.1"
        try:
            import socket

            return socket.gethostbyname(host_name)
        except socket.gaierror:
            return None

    def check_hostname(self, host_name, silent=False):
        """Verifies that the hostname resolves to the local machine."""
        if host_name == "localhost":
            return True

        resolved_ip = self.get_resolved_ip(host_name)
        if not resolved_ip:
            if not silent:
                UI.error(f"Hostname '{host_name}' does not resolve to any IP address.")
                UI.detail(
                    f"Please add it to your local hosts file or run '{UI.WHITE}ldm doctor --fix-hosts{UI.COLOR_OFF}'."
                )
            return False

        # Get host's own primary IP for local check
        import socket

        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0)
            try:
                s.connect(("10.254.254.254", 1))
                host_ip = s.getsockname()[0]
            except Exception:
                host_ip = "127.0.0.1"
            finally:
                s.close()
        except Exception:
            host_ip = "127.0.0.1"

        local_ips = ["127.0.0.1", "0.0.0.0", host_ip]  # nosec B104

        if resolved_ip in local_ips:
            return True

        if not silent:
            UI.warning(
                f"Hostname '{host_name}' resolves to non-local IP: {resolved_ip}"
            )
            UI.detail("It should resolve to 127.0.0.1 for local development.")
        return False

    def cmd_fix_hosts(self, target=None):
        """Fixes missing host entries for a specific hostname or a LDM project."""
        if not target:
            # If no target provided, run doctor's fix-hosts logic (scans all/current project)
            manager = getattr(self, "manager", None) or self
            return manager.diagnostics.cmd_doctor(fix_hosts=True)  # type: ignore[union-attr]

        # 1. Try to treat as a project first (non-fatal)
        root = self.detect_project_path(target, fatal=False)
        if root:
            UI.detail(f"Scanning project '{target}' for required hostnames...")
            dns_ok, unresolved, non_local = self.validate_project_dns(root)
            needs_fix = unresolved + [h for h, ip in non_local]

            if not needs_fix:
                UI.success(f"All domains for project '{target}' resolve correctly.")
                return True

            UI.detail(f"Found {len(needs_fix)} domain(s) needing fix.")
            return self._apply_hosts_fix(needs_fix, project=target)

        # 2. Otherwise treat as direct hostname
        return self._apply_hosts_fix([target])

    def validate_project_dns(self, project_id):
        """Verifies that the project's hostname and all active client extensions resolve correctly."""
        root = self.detect_project_path(project_id)
        if not root:
            return False, [], []

        paths = self.setup_paths(root)
        meta = self.read_meta(root)
        host_name = meta.get("host_name", "localhost")
        if host_name == "localhost":
            return True, [], []

        unresolved = []
        non_local = []

        # Get host's own primary IP for local check
        import socket

        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0)
            try:
                # does not even have to be reachable
                s.connect(("10.254.254.254", 1))
                host_ip = s.getsockname()[0]
            except Exception:
                host_ip = "127.0.0.1"
            finally:
                s.close()
        except Exception:
            host_ip = "127.0.0.1"

        local_ips = ["127.0.0.1", "0.0.0.0", host_ip]  # nosec B104

        def check_host(h):
            ip = self.get_resolved_ip(h)
            if not ip:
                unresolved.append(h)
            elif ip not in local_ips:
                non_local.append((h, ip))

        check_host(host_name)

        if paths["cx"].exists():
            from ldm_core.handlers.workspace import WorkspaceService

            handler = WorkspaceService(self)
            extensions = handler.scan_client_extensions(
                paths["root"], paths["cx"], paths["ce_dir"]
            )
            for ext in extensions:
                if ext.get("deploy") and ext.get("has_load_balancer"):
                    ext_host = f"{ext['id']}.{host_name}"
                    check_host(ext_host)

        return len(unresolved) == 0 and len(non_local) == 0, unresolved, non_local

    def safe_rmtree(self, path):
        """Securely deletes a directory tree, handling potential Docker/Root permission issues."""
        from ldm_core.utils import safe_rmtree

        safe_rmtree(path)

    def macos_docker_engine(self):
        """Which engine serves Docker on this Mac: colima, orbstack, docker-desktop or None.

        LDM-#2242: the mount-failure remediation printed `colima stop` /
        `colima start` to every macOS user -- including OrbStack users, who do
        not have Colima, and for whom following it would start a second runtime
        under the one they use. Read from the socket Docker actually talks to:
        `DOCKER_HOST` when set, else the current context's endpoint. Symlinks
        are resolved first, because `/var/run/docker.sock` is a link any of the
        three may own. None means unknown, and the caller must then name no
        engine at all.
        """
        endpoint = os.environ.get("DOCKER_HOST", "")
        if not endpoint:
            with contextlib.suppress(Exception):
                context = (
                    self.run_command(["docker", "context", "show"], check=False) or ""
                ).strip()
                if context:
                    endpoint = (
                        self.run_command(
                            [
                                "docker",
                                "context",
                                "inspect",
                                context,
                                "--format",
                                "{{.Endpoints.docker.Host}}",
                            ],
                            check=False,
                        )
                        or ""
                    ).strip()
        if endpoint.startswith("unix://"):
            endpoint = endpoint[len("unix://") :]
            with contextlib.suppress(OSError):
                endpoint = os.path.realpath(endpoint)
        endpoint = endpoint.lower()
        if "/.colima/" in endpoint:
            return "colima"
        if "/.orbstack/" in endpoint:
            return "orbstack"
        if "/.docker/run/" in endpoint:
            return "docker-desktop"
        return None

    def get_colima_mount_flags(self, paths):
        """Generates the necessary --mount flags for Colima based on project paths."""
        mounts = set()
        real_user = os.environ.get("USER") or os.environ.get("LOGNAME")

        for p in paths:
            abs_path = Path(p).resolve()
            parts = abs_path.parts

            if len(parts) >= 3 and parts[1] in ["Users", "Volumes"]:
                mount_point = os.path.join(parts[0], parts[1], parts[2])
                if parts[1] == "Users" and real_user and parts[2] == real_user:
                    mount_point = os.path.join(parts[0], parts[1], "$(whoami)")
            elif len(parts) >= 2:
                mount_point = os.path.join(parts[0], parts[1])
            else:
                mount_point = parts[0]

            mounts.add(f"--mount {mount_point}:w")

        return " ".join(sorted(mounts))

    def check_uncommitted_changes(self, project_path):
        """Checks if a project has uncommitted git changes in critical paths."""
        if getattr(self, "_skip_git_check", False):
            return True

        p = Path(project_path).resolve()
        if not p.exists() or not (p / ".git").exists():
            return True

        import subprocess

        try:
            res = subprocess.run(
                ["git", "status", "--porcelain"],
                capture_output=True,
                text=True,
                cwd=str(p),
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return True

            lines = res.stdout.strip().split("\n")
            critical_changes = []
            for line in lines:
                parts = line.strip().split(None, 1)
                if len(parts) < 2:
                    continue
                filepath = parts[1]
                # Critical folders or files
                if (
                    filepath.startswith("files/")
                    or filepath.startswith("configs/")
                    or filepath in {".env", "docker-compose.yml"}
                ):
                    critical_changes.append(filepath)

            if not critical_changes:
                return True

            force = getattr(self.args, "force", False)
            if force:
                return True

            UI.warning(
                "You have uncommitted changes in critical project files:\n"
                + "\n".join(f"  - {f}" for f in critical_changes[:10])
                + (
                    f"\n  ... and {len(critical_changes) - 10} more"
                    if len(critical_changes) > 10
                    else ""
                )
            )

            if self.non_interactive:
                UI.die(
                    "Aborting to protect uncommitted changes. "
                    "Run with --force to overwrite these files."
                )

            ans = UI.ask(
                "Do you want to proceed and overwrite these changes? [y/N]", "N"
            ).upper()
            if ans != "Y":
                UI.die("Aborting operation to protect uncommitted changes.")

        except Exception as e:
            UI.debug(f"Failed to check git status: {e}")
        return True
