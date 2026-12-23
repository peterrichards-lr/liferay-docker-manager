import argparse
import os
import platform
import sys
import warnings

if sys.version_info < (3, 10):  # noqa: UP036
    sys.stderr.write(
        f"Error: LDM requires Python 3.10 or higher.\n"
        f"Current Python version is: {platform.python_version()}\n\n"
        f"Please install Python 3.10+ (via Homebrew or python.org) and run LDM using a newer Python interpreter:\n"
        f"  python3.12 /usr/local/bin/ldm [args]\n"
    )
    sys.exit(1)


from ldm_core.constants import LFR_TUNNEL_IMAGE_LATEST, SCRIPT_DIR, VERSION
from ldm_core.manager import LiferayManager
from ldm_core.ui import UI
from ldm_core.utils import check_for_updates

try:
    import argcomplete
except ImportError:
    argcomplete = None  # type: ignore


def project_completer(prefix, **kwargs):
    from ldm_core.utils import find_dxp_roots

    roots = find_dxp_roots()
    return [r["path"].name for r in roots if r["path"].name.startswith(prefix)]


def _resolve_legacy_commands(cmd, cmd_idx, processed_list):
    legacy_map = {
        "infra-setup": ("infra", "setup"),
        "infra-down": ("infra", "down"),
        "infra-restart": ("infra", "restart"),
        "init-common": ("infra", "init-common"),
        "renew-ssl": ("infra", "renew-ssl"),
        "migrate-search": ("infra", "migrate-search"),
        "cloud-fetch": ("cloud", "fetch"),
        "defaults": ("config", "defaults"),
        "env": ("config", "env"),
        "feature": ("config", "feature"),
        "log-level": ("config", "log-level"),
        "edit": ("config", "edit"),
        "rebuild-properties": ("config", "rebuild-properties"),
        "revert-properties": ("config", "revert-properties"),
        "reset-properties": ("config", "reset-properties"),
        "ssl-mode": ("config", "ssl-mode"),
        "prune": ("system", "prune"),
        "doctor": ("system", "doctor"),
        "upgrade": ("system", "upgrade"),
        "version": ("system", "version"),
        "dev-setup": ("system", "dev-setup"),
        "completion": ("system", "completion"),
        "setup-completion": ("system", "setup-completion"),
        "man": ("system", "man"),
        "fix-hosts": ("system", "fix-hosts"),
        "nuke": ("system", "nuke"),
        "rescue": ("system", "rescue"),
        "seeds": ("system", "seeds"),
        "relocate": ("system", "relocate"),
        "init-ci": ("system", "init-ci"),
    }
    if cmd in legacy_map:
        ns, subcmd = legacy_map[cmd]
        new_args = list(processed_list)
        new_args[cmd_idx : cmd_idx + 1] = [ns, subcmd]
        return new_args
    return None


def _resolve_legacy_config_commands(cmd_idx, processed_list):
    subcmds = [
        "get",
        "set",
        "remove",
        "defaults",
        "env",
        "feature",
        "log-level",
        "edit",
        "add-container",
        "rebuild-properties",
        "revert-properties",
        "reset-properties",
        "revert",
        "ssl-mode",
        "database-mode",
        "common-config-policy",
        "container-hostname",
    ]
    if cmd_idx + 1 < len(processed_list) and processed_list[cmd_idx + 1] in subcmds:
        return processed_list

    remaining = processed_list[cmd_idx + 1 :]
    remove_present = False
    non_flag_args = []
    other_flags = []

    for arg in remaining:
        if arg == "--remove":
            remove_present = True
        elif arg.startswith("-"):
            other_flags.append(arg)
        else:
            non_flag_args.append(arg)

    new_args = processed_list[:cmd_idx]
    if remove_present:
        new_args += ["config", "remove"]
        if non_flag_args:
            new_args.append(non_flag_args[0])
        new_args += other_flags
        if len(non_flag_args) > 1:
            new_args += non_flag_args[1:]
    elif len(non_flag_args) >= 2:
        new_args += [
            "config",
            "set",
            non_flag_args[0],
            non_flag_args[1],
            *non_flag_args[2:],
            *other_flags,
        ]
    elif len(non_flag_args) == 1:
        new_args += ["config", "get", non_flag_args[0], *other_flags]
    else:
        new_args += ["config", "get", *other_flags]

    return new_args


def preprocess_args(args_list: list[str]) -> list[str]:
    if not args_list:
        return args_list

    has_prog = True
    first = args_list[0]

    all_cmds = {
        "infra-setup",
        "infra-down",
        "infra-restart",
        "restart-proxy",
        "init-common",
        "init-ci",
        "renew-ssl",
        "migrate-search",
        "cloud-fetch",
        "defaults",
        "env",
        "feature",
        "log-level",
        "edit",
        "add-container",
        "rebuild-properties",
        "revert-properties",
        "reset-properties",
        "revert",
        "prune",
        "doctor",
        "upgrade",
        "version",
        "dev-setup",
        "completion",
        "setup-completion",
        "nuke",
        "rescue",
        "quickstart",
        "guide",
        "onboarding",
        "reset-admin",
        "set-version",
        "man",
        "fix-hosts",
        "config",
        "run",
        "up",
        "import",
        "link",
        "clone",
        "hydrate",
        "init",
        "init-from",
        "monitor",
        "stop",
        "restart",
        "down",
        "rm",
        "logs",
        "deploy",
        "undeploy",
        "reindex",
        "snapshot",
        "restore",
        "info",
        "reset",
        "re-seed",
        "cache",
        "clear-cache",
        "clear-tags",
        "shell",
        "gogo",
        "browser",
        "open",
        "scale",
        "wait",
        "status",
        "ps",
        "list",
        "ls",
        "infra",
        "cloud",
        "system",
        "share",
        "node",
        "power",
        "wake",
        "sleep",
        "enforce",
        "sync-dns",
        "tunnel-event",
        "dashboard",
        "mcp",
        "ai",
        "package",
        "relocate",
        "start",
        "inspector",
        "token",
        "tray",
        "setup",
        "fetch",
        "get",
        "set",
        "remove",
        "ssl-mode",
        "database-mode",
        "common-config-policy",
        "container-hostname",
        "fork",
        "db",
        "query",
        "seeds",
        "target",
        "add",
        "use",
        "select",
        "migrate",
        "update-tags",
        "db-reset",
        "sql",
    }

    if first.startswith("-") or first in all_cmds:
        has_prog = False

    processed_list = args_list if has_prog else ["ldm", *args_list]

    cmd_idx = -1
    skip_next = False
    for i in range(1, len(processed_list)):
        if skip_next:
            skip_next = False
            continue

        arg = processed_list[i]
        if arg in (
            "--node",
            "-p",
            "--project",
            "--target",
            "--backup-dir",
            "--config",
            "--env-id",
            "--output",
            "--template",
            "--source",
            "--key",
            "--value",
        ):
            skip_next = True
            continue

        if not arg.startswith("-"):
            cmd_idx = i
            break

    if cmd_idx != -1:
        cmd = processed_list[cmd_idx]
        legacy_resolved = _resolve_legacy_commands(cmd, cmd_idx, processed_list)
        if legacy_resolved:
            processed_list = legacy_resolved
        elif cmd == "config":
            processed_list = _resolve_legacy_config_commands(cmd_idx, processed_list)

    if not has_prog:
        processed_list = processed_list[1:]

    return processed_list


class LDMHelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Custom HelpFormatter for LDM CLI offering progressive disclosure command grouping."""

    def format_help(self):
        root_sec = getattr(self, "_root_section", None)
        items_len = len(root_sec.items) if root_sec is not None else 0
        if self._prog != "ldm" or items_len <= 1:
            return super().format_help()

        from ldm_core.constants import VERSION

        lines = [
            "Usage: ldm <command> [options]\n",
            f"Liferay Docker Manager (ldm) v{VERSION}\n",
            "CORE COMMANDS (Start Here):",
            "  run (up)        Start Liferay container environment in current folder",
            "  link            Connect local client extensions or OSGi modules",
            "  logs            Tail or filter Liferay container logs",
            "  stop / down     Stop or destroy local container instance",
            "  status (ps)     Show container and service status",
            "  list (ls)       List all managed LDM workspaces\n",
            "WORKSPACE & DATA MANAGEMENT:",
            "  snapshot        Save and restore instant DB and volume checkpoints",
            "  import          Import compiled hydrated data packages (.ldmp)",
            "  package         Package workspace into reproducible archive",
            "  clone           Clone and set up a remote Git workspace repository",
            "  fork            Fork existing workspace state for isolated testing\n",
            "DIAGNOSTICS & SYSTEM:",
            "  doctor          Run host health, RAM, and Docker diagnostics",
            "  info            Print workspace paths, URLs, and environment configuration",
            "  system          Manage global Docker assets and perform container cleanup\n",
            "COMPUTE & INFRASTRUCTURE (Advanced):",
            "  target          Manage remote Docker compute nodes (add/ls/use/status)",
            "  share           Expose local instance via lfr-tunnel",
            "  cloud           Fetch logs and stacks from Liferay Cloud PaaS",
            "  config          Manage global LDM configuration options\n",
            'Use "ldm <command> --help" for detailed options on a specific command.',
            'Use "ldm guide" for an interactive onboarding tutorial.\n',
        ]
        return "\n".join(lines)


def _new_base_sub_parent():
    """Builds a FRESH parent parser each call (LDM-#1835).

    `parents=` copies action *references*, not the actions themselves, so
    every subparser built from one shared instance holds the same objects.
    A `conflict_handler="resolve"` child that redeclares `-f` or `--force`
    therefore empties `option_strings` on the object all 103 subparsers
    share.

    argparse treats an action with no option strings as a POSITIONAL, and a
    positional with `nargs=0` always matches -- so `force` was set True on
    every invocation of all 54 affected commands, with no flag passed. That
    silently disabled the `--force` guards in upgrade.py, infra.py, base.py
    and snapshot/archive.py.

    Only the `conflict_handler="resolve"` parsers can mutate a shared
    parent -- the default handler raises instead -- so only those call this.
    The rest keep sharing one instance, which costs ~17ms less at startup.
    `test_no_flag_degrades_to_a_positional` guards the whole class.
    """
    _p = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    _p.add_argument(
        "--target",
        "--node",
        dest="target",
        help="Specify compute target node identifier (e.g. local, node-a)",
    )
    _p.add_argument(
        "-n",
        "--nightly",
        action="store_true",
        help="Target latest Liferay DXP nightly build (7.4.13.nightly)",
    )
    _p.add_argument(
        "--master",
        action="store_true",
        help="Target latest Liferay DXP master/nightly build (alias for --nightly)",
    )
    _p.add_argument(
        "--pull",
        action="store_true",
        help="Force pull latest Docker image layers before running or starting",
    )
    # LDM-#1791: a declared ceiling is a tested negative result, so LDM refuses
    # above it. Packages do get fixed, and a consumer may know more than the
    # publisher did -- hence an explicit override, recorded rather than silent.
    #
    # Declared here rather than on `run` alone because the ceiling is enforced
    # in the run *pipeline*, which `init`, `import`, `link`, `clone`,
    # `init-from`, `restore` and `quickstart` all reach. Nine copies of the
    # flag would drift; one shared declaration cannot. Same reasoning that put
    # `--pull` and `--nightly` here.
    _p.add_argument(
        "--ignore-verified-ceiling",
        action="store_true",
        help="Boot a Liferay tag above the package's declared verified ceiling; the override is recorded in the project metadata",
    )
    _p.add_argument("--info", action="store_true", help="Show informational logging")
    _p.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose debug logging"
    )
    _p.add_argument(
        "-y",
        "--non-interactive",
        action="store_true",
        help="Accept all defaults and skip confirmation prompts",
    )
    _p.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress, info and next-step messages (warnings, successes and errors still print)",
    )
    _p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show commands that would run without executing them",
    )
    _p.add_argument(
        "--benchmark",
        action="store_true",
        help="Run execution time benchmarks on operations",
    )
    _p.add_argument(
        "--overwrite-registry",
        action="store_true",
        help="Automatically overwrite project registry collisions",
    )
    _p.add_argument(
        "--force-downgrade",
        action="store_true",
        help="Bypass version checks to force a downgrade",
    )
    _p.add_argument(
        "--upgrade-db",
        action="store_true",
        help="Force-enable database auto-upgrade tool on startup",
    )
    _p.add_argument(
        "--no-upgrade-db",
        action="store_true",
        help="Force-disable database auto-upgrade tool",
    )
    _p.add_argument(
        "--backup-on-upgrade",
        action="store_true",
        help="Force database backup snapshot before upgrading version",
    )
    _p.add_argument(
        "--no-backup-on-upgrade",
        action="store_true",
        help="Force-disable database backup snapshot before upgrading version",
    )
    _p.add_argument(
        "--no-home-warn",
        action="store_true",
        help="Disable warning when running in user's home directory",
    )
    _p.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force execution, bypassing general safety validations",
    )
    _p.add_argument(
        "--no-color", action="store_true", help="Disable color codes in output"
    )
    _p.add_argument(
        "--tunnel-managed-cors",
        action="store_true",
        help="Skip local CORS patching and defer to tunnel gateway's dynamic header injection",
    )
    _p.add_argument(
        "--no-unicode",
        "--ascii",
        action="store_true",
        help="Disable Unicode characters in output and force ASCII safe-replacements",
    )
    return _p


def get_parser():  # noqa: PLR0915
    # Define a parent parser for common arguments shared by all subparsers
    # This allows flags like -v and -y to be placed both before AND after subcommands
    base_parent = argparse.ArgumentParser(add_help=False)
    base_parent.add_argument(
        "--info",
        action="store_true",
        help="Show informational logging (middle tier)",
    )
    base_parent.add_argument("-v", "--verbose", action="store_true")
    base_parent.add_argument("-y", "--non-interactive", action="store_true")
    base_parent.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress, info and next-step messages (warnings, successes and errors still print)",
    )
    base_parent.add_argument(
        "--dry-run", action="store_true", help="Preview execution without mutations"
    )
    base_parent.add_argument(
        "--benchmark", action="store_true", help="Display performance benchmark"
    )
    base_parent.add_argument(
        "--overwrite-registry",
        action="store_true",
        help="Automatically overwrite existing project registry entries in case of collisions",
    )
    base_parent.add_argument(
        "--no-home-warn",
        action="store_true",
        help="Suppress warning when running LDM from the root of the user's home directory",
    )
    base_parent.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force execution of destructive or risky operations without safety checks or prompts",
    )
    base_parent.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color codes in output",
    )
    base_parent.add_argument(
        "--no-unicode",
        "--ascii",
        action="store_true",
        help="Disable Unicode characters in output and force ASCII safe-replacements",
    )

    base_parent.add_argument(
        "-i",
        "--index",
        dest="index_flag",
        type=int,
        help="Select project by 1-based index from the project list",
    )

    base_parent.add_argument(
        "--target",
        "--node",
        dest="target",
        help="Specify compute target node identifier (e.g. local, node-a)",
    )

    base_parent.add_argument(
        "-n",
        "--nightly",
        action="store_true",
        help="Target latest Liferay DXP nightly build (7.4.13.nightly)",
    )
    base_parent.add_argument(
        "--master",
        action="store_true",
        help="Target latest Liferay DXP master/nightly build (alias for --nightly)",
    )
    base_parent.add_argument(
        "--pull",
        action="store_true",
        help="Force pull latest Docker image layers before running or starting",
    )

    # For subparsers, we want the global flags but we SUPPRESS the default (False)
    # so they don't overwrite the value set by the main parser if provided before the command.
    base_sub_parent = _new_base_sub_parent()
    parser = argparse.ArgumentParser(
        prog="ldm",
        description=f"Liferay Docker Manager (ldm) v{VERSION}",
        parents=[base_parent],
        formatter_class=LDMHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    subparsers = parser.add_subparsers(dest="command")

    # Command: run (alias: up)
    run = subparsers.add_parser(
        "run",
        aliases=["up"],
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
    )
    run.add_argument("project", nargs="?")
    run.add_argument("-t", "--tag")
    run.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    run.add_argument("--tag-prefix")
    run.add_argument("-p", "--project", dest="project_flag")
    run.add_argument(
        "-c",
        "--container",
        help=(
            "Name the project's containers explicitly instead of deriving "
            "the name from the directory. Sanitised to a Docker-safe form, "
            "and refused on a project that already exists"
        ),
    )
    run.add_argument("--host-name")
    run.add_argument("--ssl", action="store_true", default=None)
    run.add_argument("--no-ssl", action="store_false", dest="ssl")
    run.add_argument("--force-ssl", action="store_true")
    run.add_argument(
        "--clean-state",
        action="store_true",
        help="Wipe the OSGi state volume contents before starting Liferay",
    )
    run.add_argument(
        "--fix-permissions",
        action="store_true",
        help="Fix root permissions on bind-mounted directories for macOS/Windows external drives",
    )
    run.add_argument(
        "--force-recreate",
        action="store_true",
        help="Recreate containers even if their configuration and image haven't changed",
    )
    run.add_argument(
        "--force-portal-patches",
        action="store_true",
        help="Apply portal-patches/ JARs even when their recorded Liferay version does not match this project's release line, or the target JAR is absent from the image",
    )
    run.add_argument(
        "--port", type=int, help="Host port to publish Liferay on (default: 8080)"
    )
    run.add_argument(
        "--container-hostname",
        help="Fixed hostname for the Liferay container (persisted). Some Marketplace apps lock activation keys to it. Lowercase letters, digits and hyphens, max 63 (LDM-#2445)",
    )
    run.add_argument("--db", choices=["postgresql", "mysql", "hypersonic"])
    run.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    run.add_argument(
        "--database-mode",
        choices=["isolated", "shared", "external", "embedded"],
        help="Explicitly force a specific Database mode: isolated (a container per project), shared (one global container per engine), external (someone else's server -- LDM writes the JDBC details only) or embedded (in-JVM; Hypersonic only). LDM-#1511",
    )
    run.add_argument(
        "--release-type",
        choices=["any", "latest", "u", "lts", "qr", "nightly", "master"],
        help="Release channel to discover the latest tag from when no -t/--tag-prefix is given (LDM-#1061: kept in sync with the interactive prompt's own advertised options)",
    )
    run.add_argument("--portal", action="store_true")
    run.add_argument(
        "--refresh",
        action="store_true",
        help="Ignore the 24h tag discovery cache and re-query the registry (LDM-#1647)",
    )
    run.add_argument(
        "--sidecar",
        action="store_true",
        help="Use internal Liferay Sidecar search instead of the shared Global Search container",
    )
    run.add_argument(
        "--es7", action="store_true", help="Use Elasticsearch 7 for global search"
    )
    run.add_argument("--no-up", action="store_true")
    run.add_argument("--no-wait", action="store_true")
    run.add_argument("--mount-logs", action="store_true")
    run.add_argument("--gogo-port", type=int)
    run.add_argument("--jvm-args", help="Override Liferay JVM arguments")
    run.add_argument(
        "--reindex",
        action="store_true",
        help="Force a full search reindex on startup",
    )
    run.add_argument(
        "--no-vol-cache",
        action="store_true",
        help="Disable :cached volumes on macOS/Windows",
    )
    run.add_argument(
        "--internal-state",
        action="store_true",
        help="Use internal anonymous volume for OSGi state (fixes locking issues on external drives)",
    )
    # LDM-#1447: both are accepted and have no effect. They are retained rather
    # than removed because AGENTS.md forbids breaking existing flags -- dropping
    # them would fail any script that passes one. The help text says so plainly,
    # and using either emits a warning (ldm_core/pipelines/run.py).
    run.add_argument(
        "--no-jvm-verify",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    run.add_argument(
        "--no-tld-skip",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    run.add_argument(
        "--no-seed", action="store_true", help="Disable automatic project seeding"
    )
    run.add_argument(
        "--vanilla",
        action="store_true",
        help="Bypass seeding to start a completely fresh vanilla Liferay",
    )
    run.add_argument(
        "--no-osgi-seed",
        action="store_true",
        help="Skip seeding the OSGi state folder (use when re-calculating bundles)",
    )
    run.add_argument(
        "--no-captcha",
        action="store_true",
        help="Disable CAPTCHA enforcement for Omni-Admin actions (testing only)",
    )
    run.add_argument(
        "--fast-login",
        action="store_true",
        help="Bypass typical startup prompts (terms of use, password reset) - best with external DBs",
    )
    run.add_argument(
        "--feature",
        nargs="+",
        help="Enable one or more Liferay feature flags (e.g. LPS-122920)",
    )
    run.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="Tail the Liferay logs once the stack is up",
    )
    run.add_argument("--env", action="append")
    run.add_argument(
        "--samples",
        action="store_true",
        help="Initialize with sample client extensions",
    )
    run.add_argument(
        "--snapshot",
        help="Initialize project from an external snapshot folder",
    )
    run.add_argument(
        "--timeout",
        type=int,
        default=900,
        help="Maximum time to wait for health (default: 900)",
    )
    run.add_argument(
        "--lean",
        action="store_true",
        help="Use a resource-optimized JVM profile (useful for CI or low-memory systems)",
    )
    # LDM-#1449: per-setting tuning overrides.
    #
    # Unlike `--jvm-args`, which replaces LDM's defaults wholesale, an unset
    # flag here keeps the adaptive calculation -- so changing the heap does not
    # discard metaspace sizing, the platform compiler decision or the reindex
    # scale-up. Each also has a config key of the same name usable through
    # `ldm config` and project meta; see docs/reference/tuning.md.
    for _flag, _help in (
        ("--jvm-heap-min", "Initial heap, e.g. 2048, 512m or 8g (-Xms)"),
        ("--jvm-heap-max", "Maximum heap, e.g. 2048, 512m or 8g (-Xmx)"),
        ("--jvm-metaspace", "Metaspace size, e.g. 768m (-XX:MetaspaceSize)"),
        ("--jvm-new-size", "Young generation size, e.g. 2048 (-XX:NewSize)"),
    ):
        run.add_argument(_flag, help=f"{_help}. Overrides LDM's calculated value.")
    run.add_argument(
        "--jvm-tiered-stop-at-level",
        choices=["true", "false"],
        help=(
            "Force -XX:TieredStopAtLevel=1 on or off. Off by default, "
            "including under --lean. It reduces the JVM code cache from 240MB to 48MB "
            "(see docs/reference/tuning.md)"
        ),
    )
    run.add_argument(
        "--open",
        action="store_true",
        help="Automatically open Liferay in browser after starting",
    )
    run.add_argument(
        "--scale",
        nargs="+",
        dest="scale_list",
        help="Scale services (e.g. --scale liferay=2)",
    )
    run.add_argument(
        "--expose",
        action="store_true",
        help="(Legacy) Alias for --share --share-provider ngrok: share the instance through an ngrok tunnel",
    )
    run.add_argument(
        "--share",
        action="store_true",
        help="Automatically start a secure tunnel (lfr-tunnel) to share the instance",
    )
    run.add_argument(
        "--allow-default-credentials",
        action="store_true",
        help="Share even if the instance still accepts the default admin login (test@liferay.com). Without it, LDM asks, or refuses under -y",
    )
    run.add_argument(
        "--share-subdomain",
        help="Custom subdomain to use when sharing the instance",
    )
    run.add_argument(
        "--share-provider",
        choices=["lfr-tunnel", "lfr-tunnel-docker", "ngrok"],
        help="Sharing provider to use (defaults to lfr-tunnel)",
    )
    run.add_argument(
        "--share-image",
        help=f"Custom Docker image to use for the sharing tunnel sidecar (defaults to {LFR_TUNNEL_IMAGE_LATEST})",
    )
    run.add_argument(
        "--share-inspector",
        action="store_true",
        help="Expose the lfr-tunnel local inspector dashboard on port 4040",
    )
    run.add_argument(
        "--share-domain",
        help="Custom domain to use when sharing the instance (e.g. lfr-demo.online, lfr-demo.se)",
    )
    run.add_argument(
        "--auto-install-lfr-tunnel",
        action="store_true",
        help="(Deprecated) LDM no longer downloads a client. Still suppresses the prompt when lfr_tunnel_install_cmd is configured",
    )
    run.add_argument(
        "--persist-osgi",
        action="store_true",
        default=None,
        help="Persist the OSGi state folder across container restarts",
    )
    run.add_argument(
        "--no-persist-osgi",
        action="store_false",
        dest="persist_osgi",
        help="Do not persist the OSGi state folder",
    )
    run.add_argument(
        "--on-validation-failure",
        choices=["die", "ignore"],
        default="die",
        dest="on_validation_failure",
        help=(
            "Behaviour when a config file (e.g. fragment-overrides.json) fails "
            "schema validation in non-interactive mode. "
            "'die' (default) aborts with exit code 1; "
            "'ignore' logs a warning and continues"
        ),
    )

    # Command: import
    imp = subparsers.add_parser(
        "import",
        parents=[base_sub_parent],
        help="Import a hydrated .ldmp package, archive or Git repository as a project",
    )
    imp.add_argument(
        "source",
        help="Path or URL to import: a .ldmp package, an archive, or a Git repository",
    )
    imp.add_argument("project", nargs="?")
    imp.add_argument("-p", "--project", dest="project_flag")
    imp.add_argument("--cloud-project", help="Liferay Cloud project ID")
    imp.add_argument("--target-env", default="local")
    imp.add_argument(
        "--hydrate-from",
        help="Automatically hydrate data from a Liferay Cloud environment",
    )
    imp.add_argument(
        "--no-env-sync",
        action="store_true",
        help="Skip syncing environment variables from Liferay Cloud",
    )
    imp.add_argument("--no-run", action="store_true")
    imp.add_argument(
        "--stop-running",
        action="store_true",
        help="Automatically stop the project if it is currently running",
    )
    imp.add_argument(
        "--leave-running",
        action="store_true",
        help="Keep the running project active and abort the import if it is currently running",
    )
    imp.add_argument(
        "--share",
        action="store_true",
        help="Automatically start a secure tunnel (lfr-tunnel) to share the instance after import",
    )
    imp.add_argument(
        "--allow-default-credentials",
        action="store_true",
        help="Share even if the instance still accepts the default admin login (test@liferay.com). Without it, LDM asks, or refuses under -y",
    )
    imp.add_argument(
        "--share-subdomain",
        help="Custom subdomain to use when sharing the instance",
    )
    imp.add_argument(
        "--share-provider",
        choices=["lfr-tunnel", "lfr-tunnel-docker", "ngrok"],
        help="Sharing provider to use (defaults to lfr-tunnel)",
    )
    imp.add_argument(
        "--share-image",
        help="Custom Docker image to use for the sharing tunnel sidecar",
    )
    imp.add_argument(
        "--share-inspector",
        action="store_true",
        help="Expose the lfr-tunnel local inspector dashboard on port 4040",
    )
    imp.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    imp.add_argument(
        "--database-mode",
        choices=["isolated", "shared", "external", "embedded"],
        help="Explicitly force a specific Database mode: isolated (a container per project), shared (one global container per engine), external (someone else's server -- LDM writes the JDBC details only) or embedded (in-JVM; Hypersonic only). LDM-#1511",
    )
    imp.add_argument(
        "--share-domain",
        help="Custom domain to use when sharing the instance (e.g. lfr-demo.online, lfr-demo.se)",
    )
    imp.add_argument(
        "--auto-install-lfr-tunnel",
        action="store_true",
        help="(Deprecated) LDM no longer downloads a client. Still suppresses the prompt when lfr_tunnel_install_cmd is configured",
    )
    imp.add_argument(
        "--force-portal-patches",
        action="store_true",
        help="Import and boot a package whose portal-patches/ JARs were recorded against a different Liferay release line than the one it will run",
    )
    imp.add_argument("--backup-dir")
    imp.add_argument("--build", action="store_true")
    imp.add_argument("--host-name")
    imp.add_argument("--ssl", action="store_true", default=None)
    imp.add_argument("--no-ssl", action="store_false", dest="ssl")
    imp.add_argument("--port", type=int)
    imp.add_argument("--db", choices=["postgresql", "mysql", "hypersonic"])
    imp.add_argument(
        "--lean", action="store_true", help="Use a resource-optimized JVM profile"
    )
    imp.add_argument("--mount-logs", action="store_true")
    imp.add_argument("--gogo-port", type=int)
    imp.add_argument("--jvm-args", help="Override Liferay JVM arguments")
    imp.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    imp.add_argument("--tag-prefix", help="Prefix for Liferay tag discovery")
    imp.add_argument("--no-vol-cache", action="store_true")
    imp.add_argument("--internal-state", action="store_true")
    imp.add_argument(
        "--no-jvm-verify",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    imp.add_argument(
        "--no-tld-skip",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    imp.add_argument("--no-seed", action="store_true")
    imp.add_argument(
        "--clone-only",
        action="store_true",
        help="Force cloning the Git repository instead of downloading the LDM package (.ldmp)",
    )
    imp.add_argument("--no-osgi-seed", action="store_true")
    imp.add_argument("--sidecar", action="store_true")
    imp.add_argument("--no-captcha", action="store_true")
    imp.add_argument("--fast-login", action="store_true")
    imp.add_argument("--feature", nargs="+")
    imp.add_argument(
        "--verify", action="store_true", default=True, help="Verify snapshot integrity"
    )
    imp.add_argument(
        "--no-verify",
        action="store_false",
        dest="verify",
        help="Skip snapshot integrity verification",
    )
    imp.add_argument(
        "--persist-osgi",
        action="store_true",
        default=None,
        help="Persist the OSGi state folder across container restarts",
    )
    imp.add_argument(
        "--no-persist-osgi",
        action="store_false",
        dest="persist_osgi",
        help="Do not persist the OSGi state folder",
    )
    imp.add_argument("--env", action="append")

    # Command: hydrate
    hydrate = subparsers.add_parser("hydrate", parents=[base_sub_parent])
    hydrate.add_argument("backup_path", help="Path to local cloud backup directory")
    hydrate.add_argument("project", nargs="?")
    hydrate.add_argument("-p", "--project", dest="project_flag")
    hydrate.add_argument("-t", "--tag", help="Liferay Tag (e.g. 2024.q1.3)")
    hydrate.add_argument(
        "--db",
        choices=["postgresql", "mysql", "hypersonic"],
        help="Database type for the seed",
    )
    hydrate.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )

    # Command: init
    init = subparsers.add_parser("init", parents=[base_sub_parent])
    init.add_argument("project", nargs="?")
    init.add_argument(
        "-a",
        "--archetype",
        help="Apply an Extensible Stack Archetype (e.g. 'keycloak-sso', 'clustered')",
    )
    init.add_argument("-t", "--tag", help="Liferay Tag (e.g. 2025.q1.0)")
    init.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    # LDM-#2168: every other project-creating command had this.
    init.add_argument("--tag-prefix", help="Prefix for Liferay tag discovery")
    init.add_argument("--host-name", help="Virtual Hostname")
    init.add_argument(
        "--container-hostname",
        help="Fixed hostname for the Liferay container (persisted). Some Marketplace apps lock activation keys to it. Lowercase letters, digits and hyphens, max 63 (LDM-#2445)",
    )
    init.add_argument(
        "--db",
        choices=["postgresql", "mysql", "hypersonic", "external"],
        help="Database engine. 'external' is the legacy spelling of '--database-mode external' and still works: LDM infers the engine from the JDBC URL you supply (LDM-#1511). Prefer '--db postgresql --database-mode external' to keep the dialect and driver",
    )
    init.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    init.add_argument(
        "--database-mode",
        choices=["isolated", "shared", "external", "embedded"],
        help="Explicitly force a specific Database mode: isolated (a container per project), shared (one global container per engine), external (someone else's server -- LDM writes the JDBC details only) or embedded (in-JVM; Hypersonic only). LDM-#1511",
    )
    init.add_argument("--internal-state", action="store_true")
    init.add_argument(
        "--samples", action="store_true", help="Initialize with sample extensions"
    )
    init.add_argument("--sidecar", action="store_true")
    init.add_argument(
        "--expose",
        action="store_true",
        help="(Legacy) Alias for --share --share-provider ngrok: record ngrok sharing in the project metadata",
    )
    init.add_argument(
        "--no-captcha",
        action="store_true",
        help="Disable CAPTCHA for Omni-Admin actions",
    )
    init.add_argument(
        "--fast-login",
        action="store_true",
        help="Bypass typical startup prompts (terms of use, password reset)",
    )
    init.add_argument(
        "--no-seed", action="store_true", help="Disable automatic project seeding"
    )
    init.add_argument(
        "--vanilla",
        action="store_true",
        help="Bypass seeding to start a completely fresh vanilla Liferay",
    )
    init.add_argument("--feature", nargs="+")
    init.add_argument("--ssl", action="store_true", default=None)
    init.add_argument("--no-ssl", action="store_false", dest="ssl")

    # Command: init-from
    init_from = subparsers.add_parser("init-from", parents=[base_sub_parent])
    init_from.add_argument("source")
    init_from.add_argument("project", nargs="?")
    init_from.add_argument("-p", "--project", dest="project_flag")
    init_from.add_argument(
        "--no-monitor",
        action="store_true",
        help=(
            "Link the workspace without starting the file watcher. The link is "
            "still recorded, so 'ldm monitor <project>' can attach later. "
            "Without this, 'ldm init-from' ends in a watcher that runs until Ctrl-C"
        ),
    )
    init_from.add_argument(
        "--no-run",
        action="store_true",
        help=(
            "Set the project up without starting it. `cmd_import` has always "
            "honoured this; the flag was simply never declared here, so "
            "'ldm init-from' could not be scripted without booting Liferay (LDM-#1689)"
        ),
    )
    init_from.add_argument("--cloud-project", help="Liferay Cloud project ID")
    init_from.add_argument("--target-env", default="local")
    init_from.add_argument(
        "--hydrate-from",
        help="Automatically hydrate data from a Liferay Cloud environment",
    )
    init_from.add_argument(
        "--no-env-sync",
        action="store_true",
        help="Skip syncing environment variables from Liferay Cloud",
    )
    init_from.add_argument("--build", action="store_true")
    init_from.add_argument("--host-name")
    init_from.add_argument("--ssl", action="store_true", default=None)
    init_from.add_argument("--no-ssl", action="store_false", dest="ssl")
    init_from.add_argument("--port", type=int)
    init_from.add_argument("--db", choices=["postgresql", "mysql", "hypersonic"])
    init_from.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    init_from.add_argument("--mount-logs", action="store_true")
    init_from.add_argument("--gogo-port", type=int)
    init_from.add_argument("--jvm-args", help="Override Liferay JVM arguments")
    init_from.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    init_from.add_argument("--tag-prefix", help="Prefix for Liferay tag discovery")
    init_from.add_argument("--no-vol-cache", action="store_true")
    init_from.add_argument("--internal-state", action="store_true")
    init_from.add_argument(
        "--no-jvm-verify",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    init_from.add_argument(
        "--no-tld-skip",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    init_from.add_argument("--no-seed", action="store_true")
    init_from.add_argument("--no-osgi-seed", action="store_true")
    init_from.add_argument("--no-captcha", action="store_true")
    init_from.add_argument("--fast-login", action="store_true")
    init_from.add_argument("--feature", nargs="+")
    init_from.add_argument("--sidecar", action="store_true")
    init_from.add_argument("--env", action="append")
    init_from.add_argument("--delay", type=float, default=2.0)

    # Command: link
    link = subparsers.add_parser("link", parents=[base_sub_parent])
    link.add_argument(
        "source", help="Path to local Liferay Workspace or Cloud Workspace"
    )
    link.add_argument("project", nargs="?")
    link.add_argument("-p", "--project", dest="project_flag")
    link.add_argument(
        "--no-monitor",
        action="store_true",
        help=(
            "Link the workspace without starting the file watcher. The link is "
            "still recorded, so 'ldm monitor <project>' can attach later. "
            "Without this, 'ldm link' ends in a watcher that runs until Ctrl-C"
        ),
    )
    link.add_argument(
        "--no-run",
        action="store_true",
        help=(
            "Set the project up without starting it. `cmd_import` has always "
            "honoured this; the flag was simply never declared here, so "
            "'ldm link' could not be scripted without booting Liferay (LDM-#1689)"
        ),
    )
    link.add_argument("--cloud-project", help="Liferay Cloud project ID")
    link.add_argument("--target-env", default="local")
    link.add_argument(
        "--hydrate-from",
        help="Automatically hydrate data from a Liferay Cloud environment",
    )
    link.add_argument(
        "--no-env-sync",
        action="store_true",
        help="Skip syncing environment variables from Liferay Cloud",
    )
    link.add_argument(
        "--build",
        action="store_true",
        help="Compile and build Java modules and custom elements before linking",
    )
    link.add_argument("--host-name")
    link.add_argument("--ssl", action="store_true", default=None)
    link.add_argument("--no-ssl", action="store_false", dest="ssl")
    link.add_argument("--port", type=int)
    link.add_argument("--db", choices=["postgresql", "mysql", "hypersonic"])
    link.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    link.add_argument(
        "--database-mode",
        choices=["isolated", "shared", "external", "embedded"],
        help="Explicitly force a specific Database mode: isolated (a container per project), shared (one global container per engine), external (someone else's server -- LDM writes the JDBC details only) or embedded (in-JVM; Hypersonic only). LDM-#1511",
    )
    link.add_argument("--mount-logs", action="store_true")
    link.add_argument("--gogo-port", type=int)
    link.add_argument("--jvm-args", help="Override Liferay JVM arguments")
    link.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    link.add_argument("--tag-prefix", help="Prefix for Liferay tag discovery")
    link.add_argument("--no-vol-cache", action="store_true")
    link.add_argument("--internal-state", action="store_true")
    link.add_argument(
        "--no-jvm-verify",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    link.add_argument(
        "--no-tld-skip",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    link.add_argument("--no-seed", action="store_true")
    link.add_argument("--no-osgi-seed", action="store_true")
    link.add_argument("--no-captcha", action="store_true")
    link.add_argument("--fast-login", action="store_true")
    link.add_argument("--feature", nargs="+")
    link.add_argument("--sidecar", action="store_true")
    link.add_argument("--env", action="append")
    link.add_argument("--delay", type=float, default=2.0)

    # Command: clone
    clone = subparsers.add_parser("clone", parents=[base_sub_parent])
    clone.add_argument("source", help="Git repository URL to clone")
    clone.add_argument("project", nargs="?")
    clone.add_argument("-p", "--project", dest="project_flag")
    clone.add_argument("--cloud-project", help="Liferay Cloud project ID")
    clone.add_argument("--target-env", default="local")
    clone.add_argument(
        "--hydrate",
        action="store_true",
        help="Download and restore database/volume assets from GitHub releases if present",
    )
    clone.add_argument(
        "--hydrate-from",
        help="Automatically hydrate data from a Liferay Cloud environment",
    )
    clone.add_argument(
        "--no-env-sync",
        action="store_true",
        help="Skip syncing environment variables from Liferay Cloud",
    )
    clone.add_argument(
        "--build",
        action="store_true",
        help="Compile and build Java modules and custom elements after cloning",
    )
    clone.add_argument("--host-name")
    clone.add_argument("--ssl", action="store_true", default=None)
    clone.add_argument("--no-ssl", action="store_false", dest="ssl")
    clone.add_argument("--port", type=int)
    clone.add_argument("--db", choices=["postgresql", "mysql", "hypersonic"])
    clone.add_argument(
        "--search-mode",
        choices=["shared", "sidecar", "remote"],
        help="Explicitly force a specific Elasticsearch mode (overrides local repository configs)",
    )
    clone.add_argument(
        "--database-mode",
        choices=["isolated", "shared", "external", "embedded"],
        help="Explicitly force a specific Database mode: isolated (a container per project), shared (one global container per engine), external (someone else's server -- LDM writes the JDBC details only) or embedded (in-JVM; Hypersonic only). LDM-#1511",
    )
    clone.add_argument("--mount-logs", action="store_true")
    clone.add_argument("--gogo-port", type=int)
    clone.add_argument("--jvm-args", help="Override Liferay JVM arguments")
    clone.add_argument(
        "--tag-latest",
        action="store_true",
        help="Automatically use the latest Liferay tag",
    )
    clone.add_argument("--tag-prefix", help="Prefix for Liferay tag discovery")
    clone.add_argument("--no-vol-cache", action="store_true")
    clone.add_argument("--internal-state", action="store_true")
    clone.add_argument(
        "--no-jvm-verify",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    clone.add_argument(
        "--no-tld-skip",
        action="store_true",
        help="(no-op) Accepted for compatibility; has no effect. See LDM-#1446",
    )
    clone.add_argument("--no-seed", action="store_true")
    clone.add_argument("--no-osgi-seed", action="store_true")
    clone.add_argument("--no-captcha", action="store_true")
    clone.add_argument("--fast-login", action="store_true")
    clone.add_argument("--feature", nargs="+")
    clone.add_argument("--sidecar", action="store_true")
    clone.add_argument("--env", action="append")

    # Command: fork
    fork = subparsers.add_parser("fork", parents=[base_sub_parent])
    fork.add_argument("source", help="The ID/name of the source project to fork from")
    # LDM-#2314: `dest` is not `target`. `manager.py` reads `args.target` as
    # the compute target, so the new project's name was taken for a remote
    # node and fork failed with "context not found". The positional and its
    # help are unchanged.
    fork.add_argument(
        "fork_target",
        metavar="target",
        help="The ID/name of the new forked project",
    )
    fork.add_argument(
        "--snapshot",
        help="The name of the snapshot to use. If not specified, a new one will be created",
    )

    # Command: monitor
    monitor = subparsers.add_parser("monitor", parents=[base_sub_parent])
    monitor.add_argument("source", nargs="?")
    monitor.add_argument("-p", "--project")
    monitor.add_argument("--delay", type=float, default=2.0)

    # Command: start, stop, restart, down (alias: rm), logs, deploy
    for cmd in ["start", "stop", "restart", "down", "logs", "deploy"]:
        aliases = []
        if cmd == "down":
            aliases = ["rm"]
        p = subparsers.add_parser(
            cmd,
            aliases=aliases,
            parents=[_new_base_sub_parent()],
            conflict_handler="resolve",
        )
        p.add_argument("project", nargs="?")

        if cmd in ("start", "restart"):
            # LDM-#1804: the MAC comparison always runs on these commands -- it
            # is a local `docker inspect`. This opts into the extra interface
            # cross-check, which is an SSH round trip to the node and was
            # measured turning a 2.9s restart into 4.3s. Off by default because
            # a wrong pin is already caught once at `ldm target add`
            # (LDM-#1780); this covers the narrower case of a node whose
            # interfaces changed after it was registered.
            p.add_argument(
                "--verify-mac",
                action="store_true",
                help=(
                    "Also check the pinned MAC against the node's interfaces "
                    "(adds an SSH round trip)"
                ),
            )

        if cmd == "deploy":
            p.add_argument(
                "targets",
                nargs="*",
                help="Optional: specific services or files to deploy",
            )
            p.add_argument("--rebuild", action="store_true")
        elif cmd == "logs":
            p.add_argument("service", nargs="*")
        else:
            p.add_argument("service", nargs="?")

        p.add_argument("-p", "--project", dest="project_flag")

        if cmd == "down":
            p.add_argument(
                "-V",
                "--volumes",
                action="store_true",
                help="Also remove the project's Docker Compose volumes (implied by --delete)",
            )
            p.add_argument(
                "--keep-credentials",
                action="store_true",
                help=(
                    "Keep database and admin passwords in the ~/.ldm/removed "
                    "archive that --delete writes. They are removed by default; "
                    "opting in means the archive holds them in plaintext and "
                    "securing it is yours to do. Set permanently with "
                    "'ldm config set tombstone_keep_credentials true'"
                ),
            )
            p.add_argument(
                "-d",
                "--delete",
                action="store_true",
                help=(
                    "Beyond stopping/removing containers: drop the project's schema "
                    "from the shared database (if applicable), unregister the "
                    "project, and permanently delete its directory from disk -- "
                    "including the copy on its target node, if it has one "
                    "(LDM-#2077). "
                    "This cannot be undone -- use 'ldm rm' without --delete to "
                    "just tear down containers and keep the project"
                ),
            )
            p.add_argument(
                "--infra",
                action="store_true",
                help="Also tear down the shared global infrastructure (proxy, search, etc.), independently of any project target",
            )
            p.add_argument(
                "--clean-hosts",
                action="store_true",
                help="Remove project entries from hosts file",
            )
        elif cmd == "start":
            # LDM-#2010: `ldm run` has carried these since sharing existed,
            # but `run` RECONFIGURES -- which is exactly what someone sharing
            # an already-configured project does not want, and in the reported
            # case the reconfigure is what failed. `start` is the command that
            # boots without reconfiguring, so it is where asking for a tunnel
            # belongs. The names keep `run`'s `share_` prefix so the two
            # commands read the same.
            p.add_argument(
                "--share",
                action="store_true",
                help="Start a secure tunnel (lfr-tunnel) once the containers are up",
            )
            p.add_argument(
                "--allow-default-credentials",
                action="store_true",
                help="Share even if the instance still accepts the default admin login (test@liferay.com). Without it, LDM asks, or refuses under -y",
            )
            p.add_argument(
                "--share-subdomain",
                help="Custom subdomain to use when sharing the instance",
            )
            p.add_argument(
                "--share-domain",
                help=(
                    "Tunnel base domain (e.g. lfr-demo.se), a host on one "
                    "(e.g. peters.lfr-demo.se), or a custom vanity domain"
                ),
            )
            p.add_argument(
                "--share-url",
                help=(
                    "The public URL to claim, e.g. https://peters.lfr-demo.se "
                    "-- shorthand for --share-subdomain and --share-domain"
                ),
            )
            p.add_argument(
                "--share-provider",
                choices=["lfr-tunnel", "lfr-tunnel-docker", "ngrok"],
                help="Sharing provider to use (defaults to lfr-tunnel)",
            )
            p.add_argument(
                "--share-image",
                help="Custom Docker image to use for the sharing tunnel sidecar",
            )
            p.add_argument(
                "--share-inspector",
                action="store_true",
                help="Expose the lfr-tunnel local inspector dashboard on port 4040",
            )
            p.add_argument(
                "--force-recreate",
                action="store_true",
                help="Recreate containers (internally aliases to run --force-recreate)",
            )
            p.add_argument(
                "--force-portal-patches",
                action="store_true",
                help="Apply portal-patches/ JARs even when their recorded Liferay version does not match this project's release line, or the target JAR is absent from the image",
            )
            p.add_argument(
                "--clean-state",
                action="store_true",
                help="Wipe the OSGi state volume contents before starting Liferay",
            )
            p.add_argument(
                "--fix-permissions",
                action="store_true",
                help="Fix root permissions on bind-mounted directories for macOS/Windows external drives",
            )
        if cmd == "restart":
            p.add_argument(
                "--force-recreate",
                action="store_true",
                help="Recreate containers during restart (internally aliases to run --force-recreate)",
            )
            p.add_argument(
                "--force-portal-patches",
                action="store_true",
                help="Apply portal-patches/ JARs even when their recorded Liferay version does not match this project's release line, or the target JAR is absent from the image",
            )
            p.add_argument(
                "--apply",
                action="store_true",
                help=(
                    "Re-apply the project's configuration first (as 'ldm run' "
                    "does: sync ~/.ldm/common, write portal-ext.properties, "
                    "regenerate docker-compose.yml), then recreate the "
                    "containers. Existing projects only"
                ),
            )
        if cmd == "logs":
            p.add_argument("-f", "--follow", action="store_true")
            p.add_argument(
                "-n",
                "--tail",
                type=str,
                default="100",
                help="Number of lines to show from the end of the logs (default: 100)",
            )
            p.add_argument(
                "-t",
                "--timestamps",
                action="store_true",
                help="Show timestamps",
            )
            p.add_argument(
                "--since",
                type=str,
                help="Show logs since timestamp (e.g. 2013-01-02T13:23:37Z) or relative (e.g. 42m for 42 minutes)",
            )
            p.add_argument(
                "--until",
                type=str,
                help="Show logs before a timestamp (e.g. 2013-01-02T13:23:37Z) or relative (e.g. 42m for 42 minutes)",
            )
            p.add_argument(
                "--no-wait",
                action="store_true",
                help="Do not wait for container to be available",
            )
            p.add_argument(
                "--export",
                action="store_true",
                help="Export logs to a text file in the current directory",
            )
            p.add_argument(
                "--include-infra",
                action="store_true",
                help="Also include global infrastructure logs when exporting/viewing project logs",
            )
            p.add_argument(
                "--infra",
                action="store_true",
                help="View logs for global infrastructure",
            )
            p.add_argument(
                "-i",
                "--instance",
                type=int,
                metavar="N",
                help="Target a specific scaled replica by index (e.g. --instance 2 targets liferay-2)",
            )
            p.add_argument(
                "-g",
                "--grep",
                type=str,
                help="Grep search pattern for filtering log lines",
            )
            p.add_argument(
                "--grep-i",
                action="store_true",
                help="Case-insensitive grep search",
            )
            p.add_argument(
                "--grep-v",
                action="store_true",
                help="Inverted grep search (select non-matching lines)",
            )
            p.add_argument(
                "-l",
                "--level",
                type=str,
                choices=[
                    "DEBUG",
                    "INFO",
                    "WARN",
                    "WARNING",
                    "ERROR",
                    "FATAL",
                    "debug",
                    "info",
                    "warn",
                    "warning",
                    "error",
                    "fatal",
                ],
                help="Filter log lines at or above this severity level",
            )
        if cmd in ["start", "stop", "restart", "down", "logs"]:
            p.add_argument(
                "--all", action="store_true", help="Apply to all running projects"
            )

    # Command: reindex
    reindex = subparsers.add_parser("reindex", parents=[base_sub_parent])
    reindex.add_argument("project", nargs="?")
    reindex.add_argument("-p", "--project", dest="project_flag")
    reindex.add_argument(
        "--reboot",
        "--force-boot",
        action="store_true",
        dest="force_boot",
        help="Restart the container immediately to apply the scheduled reindex, without prompting",
    )

    # Command: snapshot, restore
    snap = subparsers.add_parser(
        "snapshot", parents=[_new_base_sub_parent()], conflict_handler="resolve"
    )
    snap.add_argument("project", nargs="?")
    snap.add_argument("-p", "--project", dest="project_flag")
    snap.add_argument("-n", "--name")
    snap.add_argument(
        "--files-only",
        action="store_true",
        help="Snapshot the document library and volumes only, skipping the database",
    )
    snap.add_argument(
        "--delete",
        help="Delete a snapshot by name or index",
    )
    snap.add_argument(
        "--keep-last",
        type=int,
        help="Keep only the specified number of most recent snapshots",
    )
    snap.add_argument(
        "--older-than",
        type=int,
        help="Delete snapshots older than the specified number of days",
    )
    snap.add_argument(
        "--verify",
        action="store_true",
        default=True,
        help="Generate integrity checksum for snapshot",
    )
    snap.add_argument(
        "--no-verify",
        action="store_false",
        dest="verify",
        help="Skip integrity checksum generation",
    )

    rest = subparsers.add_parser(
        "restore", parents=[_new_base_sub_parent()], conflict_handler="resolve"
    )
    rest.add_argument("project", nargs="?")
    rest.add_argument("-p", "--project", dest="project_flag")
    rest.add_argument("-i", "--index", type=int)
    rest.add_argument("-n", "--name")
    rest.add_argument(
        "--latest", action="store_true", help="Restore the most recent snapshot"
    )
    rest.add_argument("--list", action="store_true", help="List available snapshots")
    rest.add_argument(
        "--up",
        action="store_true",
        help="Automatically start the project after restore",
    )
    rest.add_argument("--backup-dir")
    rest.add_argument(
        "--verify", action="store_true", default=True, help="Verify snapshot integrity"
    )
    rest.add_argument(
        "--no-verify",
        action="store_false",
        dest="verify",
        help="Skip snapshot integrity verification",
    )

    # Simple Lifecycle Commands
    info = subparsers.add_parser("info", parents=[base_sub_parent])
    info.add_argument("project", nargs="?")
    info.add_argument("-p", "--project", dest="project_flag")
    info.add_argument(
        "--credentials",
        action="store_true",
        help="Print only the project credentials and exit (useful for scripting)",
    )
    info.add_argument(
        "--credential-type",
        default="admin",
        help="Specify the credential type to extract (default: admin)",
    )
    info.add_argument(
        "--password-only",
        action="store_true",
        help="Output only the raw password string for piping into other commands",
    )
    info.add_argument(
        "--json",
        action="store_true",
        help="Emit a stable, machine-readable JSON object (URLs, status, share) instead of the formatted view",
    )
    # LDM-#2780: on this parser only, never a shared parent (parents= shares
    # the action objects between every child parser).
    info.add_argument(
        "--meta",
        action="store_true",
        help=(
            "With --json, add a 'meta' object holding the project's raw "
            "metadata, secrets omitted. Its keys are internal and may change "
            "between versions"
        ),
    )
    reset = subparsers.add_parser("reset", parents=[base_sub_parent])
    reset.add_argument("project", nargs="?")
    reset.add_argument(
        "target",
        nargs="?",
        default="state",
        help=(
            "Target to reset: state, data, logs, db, global-search, or all. "
            "A comma-separated list is accepted. An unrecognised target is "
            "refused rather than reported successful (default: state)"
        ),
    )
    reset.add_argument("-p", "--project", dest="project_flag")

    reseed = subparsers.add_parser("re-seed", parents=[base_sub_parent])
    reseed.add_argument("project", nargs="?")
    reseed.add_argument("-p", "--project", dest="project_flag")
    reseed.add_argument("--no-osgi-seed", action="store_true")
    reseed.add_argument(
        "--up",
        action="store_true",
        help="Automatically start the project after reseeding",
    )

    # Cache management
    cache = subparsers.add_parser(
        "cache", aliases=["clear-cache", "clear-tags"], parents=[base_sub_parent]
    )
    cache.add_argument(
        "target",
        nargs="?",
        default="tags",
        help="Target to clear: tags, seeds, samples, all (default: tags)",
    )

    shell = subparsers.add_parser("shell", parents=[base_sub_parent])
    shell.add_argument("project", nargs="?")
    shell.add_argument("service", nargs="?")
    shell.add_argument("-p", "--project", dest="project_flag")

    gogo = subparsers.add_parser("gogo", parents=[base_sub_parent])
    gogo.add_argument("project", nargs="?")
    gogo.add_argument("-p", "--project", dest="project_flag")

    # Command: browser (alias: open)
    browser = subparsers.add_parser(
        "browser", aliases=["open"], parents=[base_sub_parent]
    )
    browser.add_argument("project", nargs="?")
    browser.add_argument("-p", "--project", dest="project_flag")
    browser.add_argument("-u", "--url")
    browser.add_argument("--remove", action="store_true")
    browser.add_argument("--list", action="store_true")

    # Command: undeploy (LDM-#2654) -- the reverse of `deploy`, same positionals.
    undeploy = subparsers.add_parser(
        "undeploy",
        parents=[base_sub_parent],
        help="Remove OSGi modules and client extensions from a project",
    )
    undeploy.add_argument("project", nargs="?")
    undeploy.add_argument(
        "targets",
        nargs="*",
        help=(
            "Modules (file name, name without version, or Bundle-SymbolicName) "
            "or client extensions (folder name or LCP.json id) to undeploy"
        ),
    )
    undeploy.add_argument("-p", "--project", dest="project_flag")
    undeploy.add_argument(
        "--all",
        action="store_true",
        help="Undeploy every module and client extension in the project (never LDM's own bundles)",
    )
    undeploy_kind = undeploy.add_mutually_exclusive_group()
    undeploy_kind.add_argument(
        "--cx-only",
        action="store_true",
        help="Only consider client extensions",
    )
    undeploy_kind.add_argument(
        "--modules-only",
        action="store_true",
        help="Only consider OSGi modules",
    )
    undeploy.add_argument(
        "--remove-image",
        action="store_true",
        help="Also remove each client extension's Docker image (kept by default)",
    )

    scale = subparsers.add_parser("scale", parents=[base_sub_parent])
    scale.add_argument("project", nargs="?")
    scale.add_argument("service_scale", nargs="+")
    scale.add_argument("-p", "--project", dest="project_flag")
    scale.add_argument("--timeout", type=int, default=900)
    scale.add_argument(
        "--no-run",
        action="store_true",
        help="Update the metadata without automatically restarting the stack",
    )

    # Command: wait
    wait_cmd = subparsers.add_parser(
        "wait",
        parents=[base_sub_parent],
        help="Block execution until a project is fully ready (HTTP 200/302)",
    )
    wait_cmd.add_argument("project", nargs="?")
    wait_cmd.add_argument(
        "--timeout",
        type=int,
        default=900,
        help="Maximum time to wait in seconds (default: 900)",
    )
    wait_cmd.add_argument(
        "-d",
        "--wait-for-deployables",
        action="store_true",
        dest="wait_for_deployables",
        help="Scan local workspace for JARs/YAMLs and block until they are deployed in Liferay",
    )
    wait_cmd.add_argument(
        "--wait-for-bundles",
        help="Comma-separated list of expected OSGi bundle symbolic names to wait for",
    )
    wait_cmd.add_argument(
        "--probe-url",
        dest="probe_url",
        metavar="URL",
        help="Probe this URL instead of the one derived from the target (LDM-#1891)",
    )
    wait_cmd.add_argument(
        "--stream-status",
        action="store_true",
        help="Stream Liferay startup milestones to stdout in real-time without using an interactive spinner",
    )
    wait_cmd.add_argument(
        "--stream-logs",
        action="store_true",
        help="Stream raw Docker container logs to stdout in real-time while waiting",
    )
    wait_cmd.add_argument(
        "--cpu-idle-threshold",
        type=float,
        help="CPU percentage threshold below which Liferay is considered idle (default: 15.0)",
    )
    wait_cmd.add_argument(
        "--cpu-idle-checks",
        type=int,
        help="Number of consecutive checks required to verify Liferay is idle (default: 3)",
    )
    wait_cmd.add_argument(
        "--fragment-patch-timeout",
        type=int,
        help=(
            "Per-loop seconds to poll the headless-admin-site API for OSGi/Site "
            "Initializer readiness before patching fragment overrides (default: "
            "300, or 900 on an external drive). See "
            "docs/how-to/runtime_overrides.md (LDM-#1020)"
        ),
    )

    status = subparsers.add_parser("status", aliases=["ps"], parents=[base_sub_parent])
    status.add_argument("project", nargs="?")
    status.add_argument("--all", action="store_true", help="Show all managed projects")
    status.add_argument(
        "-d",
        "--detailed",
        action="store_true",
        help="Show detailed container listing",
    )
    status.add_argument(
        "--json",
        action="store_true",
        help="Emit a stable, machine-readable JSON object instead of the formatted tables",
    )
    list_cmd = subparsers.add_parser("list", aliases=["ls"], parents=[base_sub_parent])
    list_cmd.add_argument(
        "--json",
        action="store_true",
        help="Emit a stable, machine-readable JSON array instead of the formatted table",
    )

    # Command: dashboard
    dashboard = subparsers.add_parser(
        "dashboard",
        parents=[base_sub_parent],
        help="Launch the visual health dashboard",
    )
    dashboard.add_argument(
        "--port", type=int, default=19000, help="Port to run the dashboard on"
    )
    dashboard.add_argument(
        "--host", default="127.0.0.1", help="Host address to bind to"
    )
    dashboard.add_argument(
        "--background", action="store_true", help="Run dashboard in background"
    )
    dashboard.add_argument("--token", help="CSRF/Authentication token for mutations")

    # Command: tray
    tray = subparsers.add_parser(
        "tray",
        parents=[base_sub_parent],
        help="Launch the cross-platform System Tray GUI",
    )
    tray.add_argument(
        "--autostart",
        "--install-autostart",
        action="store_true",
        dest="autostart",
        help="Configure native autostart on system boot/login",
    )
    tray.add_argument(
        "--uninstall-autostart",
        action="store_true",
        dest="uninstall_autostart",
        help="Remove native autostart configuration",
    )

    # Command: mcp
    subparsers.add_parser(
        "mcp",
        parents=[base_sub_parent],
        help="Start the Model Context Protocol (MCP) JSON-RPC server",
    )

    # Command: ai
    ai = subparsers.add_parser(
        "ai",
        parents=[base_sub_parent],
        help="Start an interactive troubleshooting session with LDM AI",
    )
    # LDM-#1505: optional. The parser's own help has always promised an
    # "interactive troubleshooting session", but a required positional made
    # the bare `ldm ai` the one form that could not work.
    ai.add_argument(
        "query",
        nargs="?",
        default=None,
        help="What do you want to ask LDM AI? Omit it for an interactive session",
    )

    # Command: guide
    subparsers.add_parser(
        "guide",
        aliases=["onboarding"],
        parents=[base_sub_parent],
        help="Interactive developer onboarding walkthrough & LDM conventions",
    )

    # Command: quickstart
    quickstart_cmd = subparsers.add_parser(
        "quickstart",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Bootstrap and start a predefined accelerator demo stack",
    )
    # LDM-#2270: no `choices`. A fixed list made argparse reject every
    # template from ~/.ldm_templates.json before cmd_quickstart could look it
    # up, so the override feature was dead from the day it shipped.
    # cmd_quickstart validates instead, against built-ins and overrides alike.
    quickstart_cmd.add_argument(
        "template",
        help="Accelerator template to bootstrap: 'aica', or one defined in ~/.ldm_templates.json",
    )
    quickstart_cmd.add_argument(
        "--share",
        action="store_true",
        help="Expose the bootstrap stack dynamically using lfr-tunnel",
    )
    quickstart_cmd.add_argument(
        "--allow-default-credentials",
        action="store_true",
        help="Share even if the instance still accepts the default admin login (test@liferay.com). Without it, LDM asks, or refuses under -y",
    )
    quickstart_cmd.add_argument(
        "--share-subdomain",
        help="Custom subdomain to use when sharing the stack",
    )
    quickstart_cmd.add_argument(
        "--name",
        "-n",
        help="Custom target project directory name (defaults to template default)",
    )
    quickstart_cmd.add_argument(
        "--host-name",
        help="Custom host-name / domain to configure for the bootstrap stack",
    )
    quickstart_cmd.add_argument(
        "--ssl",
        action="store_true",
        default=None,
        help="Force enable HTTPS (SSL) for the bootstrap stack",
    )
    quickstart_cmd.add_argument(
        "--no-ssl",
        action="store_false",
        dest="ssl",
        help="Force disable HTTPS (SSL) for the bootstrap stack",
    )
    quickstart_cmd.add_argument(
        "--no-seed",
        action="store_true",
        help="Disable automatic project seeding",
    )
    quickstart_cmd.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing project of the same name, deleting its database and volumes (LDM-#2269)",
    )
    # Command: set-version
    set_version_cmd = subparsers.add_parser(
        "set-version",
        parents=[base_sub_parent],
        help="Update the Liferay Workspace version and docker tag mapping",
    )
    set_version_cmd.add_argument(
        "product_key",
        help="The new product key (e.g. dxp-2024.q1.3)",
    )
    set_version_cmd.add_argument(
        "project",
        nargs="?",
        help="Name of the project to update (defaults to current directory)",
    )

    # Command: package
    package_cmd = subparsers.add_parser(
        "package",
        parents=[base_sub_parent],
        help="Package a project snapshot into a portable LDM package (.ldmp)",
    )
    package_cmd.add_argument(
        "project",
        nargs="?",
        help="Name of the project to package (defaults to current directory)",
    )
    package_cmd.add_argument(
        "-o",
        "--output",
        help="Directory path to save the generated package (defaults to current working directory)",
    )
    package_cmd.add_argument(
        "--repo",
        help="GitHub Repository owner/repo identifier (defaults to git origin remote resolution)",
    )
    package_cmd.add_argument(
        "--use-latest",
        action="store_true",
        help="Package the latest existing snapshot instead of creating a fresh snapshot",
    )
    package_cmd.add_argument(
        "--snapshot",
        help="Target a specific snapshot name or directory to package",
    )
    # LDM-#2493: assets only, deployed onto a vanilla instance on import.
    package_cmd.add_argument(
        "--stateless",
        action="store_true",
        help="Package only the project's assets (client extensions, deploy/, configs, modules); no database, data/ or OSGi state. Import boots a vanilla instance",
    )
    # LDM-#2443: Marketplace products are licensed, so they are left out of a
    # package unless the publisher says their licence allows redistribution.
    package_cmd.add_argument(
        "--include-marketplace",
        action="store_true",
        help="Ship Marketplace products (.lpkg) in the package; only if their licence allows redistribution",
    )
    package_cmd.add_argument(
        "--host-name",
        help="Custom host-name / domain to store in the package metadata",
    )
    package_cmd.add_argument(
        "--ssl",
        action="store_true",
        default=None,
        help="Force enable HTTPS (SSL) default in the package metadata",
    )
    package_cmd.add_argument(
        "--no-ssl",
        action="store_false",
        dest="ssl",
        help="Force disable HTTPS (SSL) default in the package metadata",
    )
    # LDM-#1791: what the package has been TESTED on, as opposed to the tag it
    # happens to have been built with. Absent means "no claim", which is what
    # every package published before this inherits.
    package_cmd.add_argument(
        "--verified",
        help="Record a Liferay tag this package has been tested against (requires --evidence)",
    )
    package_cmd.add_argument(
        "--refuted",
        help="Record a Liferay tag that was tried and failed; declares the verified ceiling (requires --evidence)",
    )
    package_cmd.add_argument(
        "--evidence",
        help="URL or reference to what produced the --verified/--refuted result (mandatory for either)",
    )

    # ==================== NAMESPACES ====================

    # Namespace: infra
    infra = subparsers.add_parser(
        "infra",
        parents=[base_sub_parent],
        help="Manage the shared global infrastructure (proxy, network, search)",
    )
    infra_subparsers = infra.add_subparsers(dest="subcommand")

    infra_setup = infra_subparsers.add_parser(
        "setup",
        parents=[base_sub_parent],
        help="Start the global infrastructure services (Traefik proxy, bridge network)",
    )
    infra_setup.add_argument(
        "--search",
        action="store_true",
        help="Also initialize Global Search container",
    )
    infra_setup.add_argument(
        "--es7", action="store_true", help="Use Elasticsearch 7 for global search"
    )
    infra_setup.add_argument(
        "--ssl-port",
        type=int,
        help="Custom SSL port for the Traefik proxy (defaults to LDM_SSL_PORT or 443)",
    )
    infra_setup.add_argument(
        "--force-recreate",
        action="store_true",
        help="Force recreate Traefik proxy container even if already running",
    )

    infra_subparsers.add_parser(
        "down",
        parents=[base_sub_parent],
        help="Stop and remove the global infrastructure containers",
    )

    infra_restart = infra_subparsers.add_parser(
        "restart",
        parents=[base_sub_parent],
        help="Restart all global infrastructure services in one go",
    )
    infra_restart.add_argument(
        "--search",
        action="store_true",
        help="Also restart Global Search container",
    )
    infra_restart.add_argument(
        "--es7", action="store_true", help="Use Elasticsearch 7 for global search"
    )

    infra_subparsers.add_parser(
        "restart-proxy",
        parents=[base_sub_parent],
        help="Restart only the Traefik proxy container",
    )

    infra_subparsers.add_parser(
        "init-common",
        parents=[base_sub_parent],
        help="Create ~/.ldm/common, whose files reach every project, and fill in missing baseline files",
    )

    renew_ssl = infra_subparsers.add_parser(
        "renew-ssl",
        parents=[base_sub_parent],
        help="Refresh project-specific SSL certificates",
    )
    renew_ssl.add_argument("project", nargs="?")
    renew_ssl.add_argument("-p", "--project", dest="project_flag")
    renew_ssl.add_argument(
        "--all", action="store_true", help="Renew SSL for all projects"
    )

    migrate_search = infra_subparsers.add_parser(
        "migrate-search",
        parents=[base_sub_parent],
        help="Migrate a project from Sidecar to the shared Global Search container",
    )
    migrate_search.add_argument("project", nargs="?")
    migrate_search.add_argument("-p", "--project", dest="project_flag")

    # Namespace: share
    share = subparsers.add_parser(
        "share",
        parents=[base_sub_parent],
        help="Share local project runtime publicly via lfr-tunnel",
    )
    share_subparsers = share.add_subparsers(dest="subcommand")

    share_start = share_subparsers.add_parser(
        "start",
        parents=[base_sub_parent],
        help="Start the sharing tunnel for a project (lfr-tunnel or ngrok)",
    )
    share_start.add_argument("project", nargs="?")
    share_start.add_argument("-p", "--project", dest="project_flag")
    share_start.add_argument(
        "--subdomain",
        help="Custom subdomain prefix (defaults to machine hostname)",
    )
    share_start.add_argument(
        "--ports",
        help="Comma-separated ports to expose (defaults to the project's own port)",
    )
    share_start.add_argument(
        "--provider",
        choices=["lfr-tunnel", "lfr-tunnel-docker", "ngrok"],
        help="Tunnel provider (defaults to lfr-tunnel)",
    )
    share_start.add_argument(
        "--image",
        help=f"Custom Docker image to use for the sharing tunnel sidecar (defaults to {LFR_TUNNEL_IMAGE_LATEST})",
    )
    share_start.add_argument(
        "--inspector",
        action="store_true",
        help="Expose the lfr-tunnel local inspector dashboard on port 4040",
    )
    share_start.add_argument(
        "--allow-default-credentials",
        action="store_true",
        help="Share even if the instance still accepts the default admin login (test@liferay.com). Without it, LDM asks, or refuses under -y",
    )
    share_start.add_argument(
        "--domain",
        help=(
            "Tunnel base domain (e.g. lfr-demo.online, lfr-demo.se), or a host "
            "on one (e.g. peters.lfr-demo.se), or a custom domain registered to "
            "you in the Liferay Tunnel portal -- the whole public hostname, "
            "requested for this project only (native client v1.52.12+). Pass "
            "'default' to use the standard gateway and clear the project's "
            "custom domain"
        ),
    )
    share_start.add_argument(
        "--url",
        help=(
            "The public URL to claim, e.g. https://peters.lfr-demo.se -- "
            "shorthand for --subdomain and --domain together"
        ),
    )
    share_start.add_argument(
        "--auto-install-lfr-tunnel",
        action="store_true",
        help="(Deprecated) LDM no longer downloads a client. Still suppresses the prompt when lfr_tunnel_install_cmd is configured",
    )
    share_inspector = share_subparsers.add_parser(
        "inspector",
        parents=[base_sub_parent],
        help="Expose the lfr-tunnel local inspector dashboard on port 4040 after the fact",
    )
    share_inspector.add_argument("project", nargs="?")
    share_inspector.add_argument("-p", "--project", dest="project_flag")
    share_inspector.add_argument(
        "--port",
        type=int,
        default=4040,
        help="Local port to expose the inspector on (defaults to 4040)",
    )

    share_status = share_subparsers.add_parser(
        "status",
        parents=[base_sub_parent],
        help="Show the status and public URL of the active sharing tunnel",
    )
    share_status.add_argument("project", nargs="?")
    share_status.add_argument("-p", "--project", dest="project_flag")
    share_status.add_argument(
        "--json",
        action="store_true",
        help="Emit a stable, machine-readable JSON object with the public share URL instead of the formatted view",
    )

    share_stop = share_subparsers.add_parser(
        "stop",
        parents=[base_sub_parent],
        help="Terminate the active sharing tunnel for a project",
    )
    share_stop.add_argument("project", nargs="?")
    share_stop.add_argument("-p", "--project", dest="project_flag")

    # LDM-#2705: LDM keeps its own copies of the tunnel token (OS keyring and
    # ~/.ldmrc); this names the one in use and clears them in one step.
    share_token = share_subparsers.add_parser(
        "token",
        parents=[base_sub_parent],
        help="Show which tunnel token source ldm share uses, or clear LDM's stored copies",
    )
    share_token.add_argument(
        "--reset",
        action="store_true",
        help="Remove the tunnel token LDM stored in the OS keyring and ~/.ldmrc (~/.lfr-tunnel/token is left for lfr-tunnel login)",
    )

    subparsers.add_parser(
        "tunnel-event",
        parents=[base_sub_parent],
        help="Handle lfr-tunnel hook protocol events (internal hook handler)",
    )

    # Namespace: cloud
    cloud = subparsers.add_parser(
        "cloud",
        parents=[base_sub_parent],
        help="Manage Liferay Cloud PaaS projects and environments",
    )
    cloud_subparsers = cloud.add_subparsers(dest="subcommand")

    cloud_fetch = cloud_subparsers.add_parser(
        "fetch",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Sync a local project with a live Liferay Cloud environment",
    )
    cloud_fetch.add_argument("project", nargs="?")
    cloud_fetch.add_argument("env_id", nargs="?")
    cloud_fetch.add_argument("service", nargs="?")
    cloud_fetch.add_argument("-p", "--project", dest="project_flag")
    cloud_fetch.add_argument("--list-envs", action="store_true")
    cloud_fetch.add_argument("--list-backups", action="store_true")
    cloud_fetch.add_argument("--download", action="store_true")
    cloud_fetch.add_argument("--restore", action="store_true")
    cloud_fetch.add_argument("--sync-env", action="store_true")
    cloud_fetch.add_argument(
        "--no-env-sync",
        action="store_true",
        help="Skip syncing environment variables from Liferay Cloud",
    )
    cloud_fetch.add_argument("--logs", action="store_true")
    cloud_fetch.add_argument("-f", "--follow", action="store_true")

    cloud_deploy = cloud_subparsers.add_parser(
        "deploy",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Deploy a workspace project to a Liferay Cloud environment",
    )
    cloud_deploy.add_argument("project", nargs="?")
    cloud_deploy.add_argument("-p", "--project", dest="project_flag")
    cloud_deploy.add_argument("-e", "--environment", dest="env_id")
    cloud_deploy.add_argument("--override", action="store_true")
    cloud_deploy.add_argument("--force", action="store_true")
    cloud_deploy.add_argument(
        "-d",
        "--direct",
        action="store_true",
        help="Direct fast-path lcp deploy bypassing Jenkins",
    )
    cloud_deploy.add_argument(
        "-s",
        "--service",
        default="liferay",
        help="Target service name (default: liferay)",
    )
    cloud_deploy.add_argument(
        "-g", "--git", action="store_true", help="Force Git-driven push deployment"
    )
    cloud_deploy.add_argument(
        "--no-wait",
        action="store_true",
        help="Trigger deployment asynchronously without tailing build logs",
    )

    cloud_tags = cloud_subparsers.add_parser(
        "update-tags",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Update service image tag references in LCP.json",
    )
    cloud_tags.add_argument("project", nargs="?")
    cloud_tags.add_argument("-p", "--project", dest="project_flag")
    cloud_tags.add_argument("--apply", action="store_true")
    cloud_tags.add_argument("--commit", action="store_true")

    cloud_sql = cloud_subparsers.add_parser(
        "sql",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Execute a SQL script against a Liferay Cloud database",
    )
    cloud_sql.add_argument("project", nargs="?")
    cloud_sql.add_argument("-p", "--project", dest="project_flag")
    cloud_sql.add_argument("-f", "--file", dest="script_file")
    cloud_sql.add_argument("-o", "--out", dest="output_file")
    cloud_sql.add_argument("--force", action="store_true")

    cloud_db_reset = cloud_subparsers.add_parser(
        "db-reset",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Reset the public schema on a Liferay Cloud database",
    )
    cloud_db_reset.add_argument("project", nargs="?")
    cloud_db_reset.add_argument("-p", "--project", dest="project_flag")
    cloud_db_reset.add_argument("-e", "--environment", dest="env_id")
    cloud_db_reset.add_argument(
        "--override-production-safety-lock", action="store_true"
    )

    cloud_status = cloud_subparsers.add_parser(
        "status",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Show the status of a Liferay Cloud project environment",
    )
    cloud_status.add_argument("project", nargs="?")
    cloud_status.add_argument("-p", "--project", dest="project_flag")
    cloud_status.add_argument("-e", "--environment", dest="env_id")

    cloud_logs = cloud_subparsers.add_parser(
        "logs",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Stream logs for a Liferay Cloud service",
    )
    cloud_logs.add_argument("project", nargs="?")
    cloud_logs.add_argument("-p", "--project", dest="project_flag")
    cloud_logs.add_argument("-s", "--service", dest="service")
    cloud_logs.add_argument("-f", "--follow", action="store_true")

    # Namespace: config
    config_parser = subparsers.add_parser(
        "config",
        parents=[base_sub_parent],
        help="Manage cascading project and global configuration",
    )
    # LDM-#1970: credential-shaped values are hidden by default. `ldm config
    # get <key>` is a documented scripting mechanism, so masking it outright
    # would break working scripts -- this is the explicit opt-in, following the
    # precedent of `ldm info --credentials --password-only`.
    config_parser.add_argument(
        "--reveal",
        action="store_true",
        help="Print a credential-shaped config value instead of hiding it",
    )
    config_subparsers = config_parser.add_subparsers(dest="subcommand")

    cfg_get = config_subparsers.add_parser(
        "get",
        parents=[base_sub_parent],
        help="Show one or all generic project config values",
    )
    cfg_get.add_argument("key", nargs="?")
    cfg_get.add_argument(
        "--reveal",
        action="store_true",
        help="Print a credential-shaped config value instead of hiding it",
    )

    cfg_set = config_subparsers.add_parser(
        "set",
        parents=[base_sub_parent],
        help="Set a generic project config value",
    )
    cfg_set.add_argument("key")
    cfg_set.add_argument("value")

    cfg_remove = config_subparsers.add_parser(
        "remove",
        parents=[base_sub_parent],
        help="Remove a generic project config value",
    )
    cfg_remove.add_argument("key")

    defaults = config_subparsers.add_parser(
        "defaults",
        parents=[base_sub_parent],
        help="View or modify cascading configuration defaults",
    )
    defaults.add_argument("key", nargs="?", help="The configuration key to set or view")
    defaults.add_argument("value", nargs="?", help="The value to set")
    defaults.add_argument(
        "--global",
        dest="global_level",
        action="store_true",
        help="Apply to the global system level (/etc/ldmrc)",
    )
    defaults.add_argument(
        "--remove", action="store_true", help="Remove the custom default"
    )
    defaults.add_argument(
        "--reset-all",
        dest="reset_all",
        action="store_true",
        help="Remove every customised default, returning to convention",
    )

    revert = config_subparsers.add_parser(
        "revert",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Revert a project's LDM configuration to the resolved defaults",
    )
    revert.add_argument(
        "project_id", nargs="?", help="Project to revert (detected if omitted)"
    )
    # NOT `--force`: that is already on the shared base parent, and redeclaring
    # it on a resolving child is precisely LDM-#1835 -- argparse empties the
    # shared action's option_strings, turning it into an always-firing
    # positional for all 54 commands. The inherited `--force` reverts every
    # key; this reverts named ones.
    revert.add_argument(
        "--force-key",
        dest="force_keys",
        action="append",
        metavar="KEY",
        help="Revert this state-bearing key too (repeatable)",
    )

    db_mode = config_subparsers.add_parser(
        "database-mode",
        parents=[base_sub_parent],
        help="View or change the active database profile (isolated or shared)",
    )
    db_mode.add_argument(
        "mode",
        nargs="?",
        choices=["isolated", "shared"],
        help="Set database mode to either 'isolated' or 'shared'",
    )
    db_mode.add_argument(
        "--global",
        dest="global_level",
        action="store_true",
        help="Apply to the global system level",
    )

    env = config_subparsers.add_parser(
        "env",
        parents=[base_sub_parent],
        help="Manage persistent environment variables in project metadata",
    )
    env.add_argument("vars", nargs="*")
    env.add_argument("-p", "--project", dest="project_flag")
    env.add_argument(
        "-s",
        "--service",
        help=(
            "Only 'liferay' is accepted: these variables always go to the "
            "Liferay container. To reach another service, set "
            "<SERVICE_ID>_<KEY>=<value> in the environment of 'ldm run'"
        ),
    )
    env.add_argument("--remove", action="store_true")
    env.add_argument("--import", action="store_true", dest="import_env")

    feat = config_subparsers.add_parser(
        "feature",
        parents=[base_sub_parent],
        help="Toggle Liferay feature flags",
    )
    feat.add_argument("project", nargs="?")
    feat.add_argument("-p", "--project", dest="project_flag")
    feat.add_argument("--enable", nargs="+", help="Enable one or more feature flags")
    feat.add_argument("--disable", nargs="+", help="Disable one or more feature flags")

    log_level = config_subparsers.add_parser(
        "log-level",
        parents=[base_sub_parent],
        help="Manage Liferay Log4j2 logging levels without restarting",
    )
    log_level.add_argument("project", nargs="?")
    log_level.add_argument("-p", "--project", dest="project_flag")
    log_level.add_argument("-b", "--bundle")
    log_level.add_argument("-c", "--category")
    log_level.add_argument(
        "-l", "--level", choices=["DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OFF"]
    )
    log_level.add_argument("--remove", action="store_true")
    log_level.add_argument("--list", action="store_true")

    # LDM-#2424. The value is validated by the handler rather than through
    # `choices`, so an invalid one exits 1 with the valid values named instead
    # of argparse's exit 2.
    common_policy = config_subparsers.add_parser(
        "common-config-policy",
        parents=[base_sub_parent],
        help=(
            "View or set what the common/ sync does to this project's edited "
            "copy of a shared .config (protect, warn or overwrite)"
        ),
    )
    common_policy.add_argument(
        "policy",
        nargs="?",
        metavar="POLICY",
        help="protect, warn or overwrite. Omit to show the effective value",
    )
    common_policy.add_argument("project", nargs="?")
    common_policy.add_argument("-p", "--project", dest="project_flag")
    common_policy.add_argument(
        "--unset",
        action="store_true",
        help="Remove the project's value so it inherits 'ldm defaults' again",
    )

    edit_cmd = config_subparsers.add_parser(
        "edit",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Open project config files in $EDITOR",
    )
    edit_cmd.add_argument("project", nargs="?")
    edit_cmd.add_argument("-p", "--project", dest="project_flag")
    edit_cmd.add_argument(
        "--target",
        choices=["meta", "properties"],
        default="meta",
        help="Which file to edit (default: meta)",
    )
    edit_cmd.add_argument(
        "--tui",
        "-t",
        action="store_true",
        help="Launch interactive terminal menu to configure property overrides",
    )

    rebuild_props = config_subparsers.add_parser(
        "rebuild-properties",
        parents=[base_sub_parent],
        help="Reconstruct/sync properties cleanly, preserving project customizations",
    )
    rebuild_props.add_argument("project", nargs="?")
    rebuild_props.add_argument("-p", "--project", dest="project_flag")

    revert_props = config_subparsers.add_parser(
        "revert-properties",
        parents=[base_sub_parent],
        help="Revert property overrides, leaving default properties file intact",
    )
    revert_props.add_argument("project", nargs="?")
    revert_props.add_argument("-p", "--project", dest="project_flag")

    target_parser = subparsers.add_parser(
        "target",
        parents=[base_sub_parent],
        help="Manage local and remote compute target nodes for multi-node execution",
    )
    target_subparsers = target_parser.add_subparsers(dest="target_command")

    t_add = target_subparsers.add_parser(
        "add", parents=[base_sub_parent], help="Register a new compute target node"
    )
    t_add.add_argument(
        "name", help="Name identifier for the target node (e.g. win-wsl, node-a)"
    )
    # LDM-#1797: every default is None -- the sentinel for "the flag was not
    # given". `add` on an existing node merges, so an omitted flag keeps the
    # stored value; passing a flag with an empty string clears it. A literal
    # default here would be indistinguishable from an omission, which is how
    # `ldm target add node-a --user ec2-user` used to erase the node's MAC pin.
    t_add.add_argument(
        "--host",
        default=None,
        help="Host IP or SSH connection string (e.g. 192.168.1.50); default localhost",
    )
    t_add.add_argument("--user", default=None, help="SSH user name")
    t_add.add_argument("--key", default=None, help="Path to SSH key identity file")
    t_add.add_argument(
        "--default",
        action="store_true",
        default=None,
        help="Set this target node as active global default",
    )
    t_add.add_argument(
        "--mac-address",
        default=None,
        help=(
            "Pin the Liferay container to this MAC on the node. Liferay's "
            "licence binds to it; without a pin the container takes a bridge "
            "address and the portal serves the Activation page (LDM-#1752)"
        ),
    )

    target_subparsers.add_parser(
        "ls",
        aliases=["list"],
        parents=[base_sub_parent],
        help="List all registered compute target nodes",
    )

    t_use = target_subparsers.add_parser(
        "use",
        aliases=["select"],
        parents=[base_sub_parent],
        help="Switch active global default target node",
    )
    t_use.add_argument("name", help="Target node name to activate as default")

    t_rm = target_subparsers.add_parser(
        "rm",
        aliases=["remove"],
        parents=[base_sub_parent],
        help="Remove a registered compute target node",
    )
    t_rm.add_argument("name", help="Target node name to remove")

    t_set = target_subparsers.add_parser(
        "set",
        parents=[base_sub_parent],
        help="Assign current project to execute on target node",
    )
    t_set.add_argument("name", help="Target node name for current project")

    t_status = target_subparsers.add_parser(
        "status",
        parents=[base_sub_parent],
        help="Probe status and connectivity of registered target compute nodes",
    )
    t_status.add_argument(
        "name", nargs="?", default="", help="Optional target node name to probe"
    )
    t_migrate = target_subparsers.add_parser(
        "migrate",
        parents=[base_sub_parent],
        help="Migrate active project workload live between target compute nodes",
    )
    t_migrate.add_argument("source", help="Source target node identifier (or 'local')")
    t_migrate.add_argument(
        "dest", help="Destination target node identifier (or 'local')"
    )

    node = subparsers.add_parser(
        "node",
        parents=[base_sub_parent],
        help="Manage target node power state and cost control",
    )
    node_subparsers = node.add_subparsers(dest="node_command")
    node_power = node_subparsers.add_parser(
        "power",
        parents=[base_sub_parent],
        help="Target compute node power lifecycle commands",
    )
    node_power_subparsers = node_power.add_subparsers(dest="power_command")

    for sub_p in (node_subparsers, node_power_subparsers):
        sub_p.add_parser(
            "status",
            parents=[base_sub_parent],
            help="Display target compute node power status and active wake TTLs",
        )
        n_wake = sub_p.add_parser(
            "wake",
            parents=[base_sub_parent],
            help="Wake a target compute node during off-hours",
        )
        n_wake.add_argument("name", help="Target node name (e.g. my-node)")
        n_wake.add_argument(
            "--ttl", default="2h", help="Wake duration (e.g. 2h, 4h). Default: 2h"
        )
        n_sleep = sub_p.add_parser(
            "sleep",
            parents=[base_sub_parent],
            help="Immediately shut down a target compute node",
        )
        n_sleep.add_argument("name", help="Target node name (e.g. my-node)")
        sub_p.add_parser(
            "enforce",
            parents=[base_sub_parent],
            help="Enforce scheduled off-hours shutdowns and expire TTLs",
        )
        sub_p.add_parser(
            "sync-dns",
            parents=[base_sub_parent],
            help="Re-read each node's public IPv4 from AWS EC2 and update config",
        )

    reset_props = config_subparsers.add_parser(
        "reset-properties",
        parents=[base_sub_parent],
        help="Discard project customizations and rebuild properties purely from layers",
    )
    reset_props.add_argument("project", nargs="?")
    reset_props.add_argument("-p", "--project", dest="project_flag")

    ssl_mode = config_subparsers.add_parser(
        "ssl-mode",
        parents=[base_sub_parent],
        help="Switch project network routing between hosts-based SSL and share tunnel",
    )
    ssl_mode.add_argument(
        "mode",
        choices=["hosts", "share"],
        help="Desired SSL/routing mode",
    )
    ssl_mode.add_argument("project", nargs="?")
    ssl_mode.add_argument("-p", "--project", dest="project_flag")
    ssl_mode.add_argument(
        "--subdomain",
        help="Subdomain to use for share mode (optional)",
    )
    ssl_mode.add_argument(
        "--domain",
        help="Domain to use for share mode (optional)",
    )
    ssl_mode.add_argument(
        "--no-restart",
        action="store_true",
        help="Do not automatically stop and restart the containers",
    )

    container_hostname = config_subparsers.add_parser(
        "container-hostname",
        parents=[base_sub_parent],
        help="Show, set or unset the Liferay container's fixed hostname (LDM-#2445)",
    )
    container_hostname.add_argument(
        "value",
        nargs="?",
        help="Hostname to set. Omit to print the current value",
    )
    container_hostname.add_argument("project", nargs="?")
    container_hostname.add_argument("-p", "--project", dest="project_flag")
    container_hostname.add_argument(
        "--unset",
        action="store_true",
        help="Remove the configured hostname (Docker then uses the container ID)",
    )

    add_container = config_subparsers.add_parser(
        "add-container",
        parents=[base_sub_parent],
        help="Interactively add a custom container to the LDM project configuration",
    )
    add_container.add_argument(
        "--image", required=True, help="Docker image name (e.g. wordpress:latest)"
    )
    add_container.add_argument(
        "--service-name", help="Name for the service in docker-compose.yml"
    )
    add_container.add_argument("project", nargs="?")
    add_container.add_argument("-p", "--project", dest="project_flag")

    # Namespace: db
    db = subparsers.add_parser(
        "db",
        parents=[base_sub_parent],
        help="Manage shared database infrastructure and query project databases",
    )
    db_subparsers = db.add_subparsers(dest="subcommand")

    db_subparsers.add_parser(
        "start",
        parents=[base_sub_parent],
        help="Start the shared global databases (e.g. Postgres, MySQL)",
    )

    db_subparsers.add_parser(
        "stop",
        parents=[base_sub_parent],
        help="Stop the shared global databases (e.g. Postgres, MySQL)",
    )

    db_query = db_subparsers.add_parser(
        "query",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Safe, SELECT-only SQL execution against project databases",
    )
    db_query.add_argument("project", nargs="?")
    db_query.add_argument("-p", "--project", dest="project_flag")
    db_query.add_argument("-s", "--sql", help="SQL statement to execute")
    db_query.add_argument(
        "-f",
        "--format",
        choices=["table", "csv", "json"],
        default="table",
        help="Output format (default: table)",
    )
    db_query.add_argument(
        "--allow-db-query",
        action="store_true",
        dest="allow_db_query",
        help="Explicitly bypass query execution prompt / config check",
    )

    db_reset_admin = db_subparsers.add_parser(
        "reset-admin",
        help="Reset the default admin user (test@liferay.com) password to 'test' and unlock the account",
    )
    db_reset_admin.add_argument("project", nargs="?")
    db_reset_admin.add_argument("-p", "--project", dest="project_flag")

    # Namespace: system
    system = subparsers.add_parser(
        "system",
        parents=[base_sub_parent],
        help="Run diagnostics and manage global LDM state and utilities",
    )
    system_subparsers = system.add_subparsers(dest="subcommand")

    system_subparsers.add_parser(
        "seeds",
        parents=[base_sub_parent],
        help="List available pre-warmed database seeds from GitHub",
    )

    relocate = system_subparsers.add_parser(
        "relocate", help="Safely move LDM/Docker data to an external drive"
    )
    relocate.add_argument(
        "target", help="Target directory on the external drive (e.g. /Volumes/SanDisk)"
    )
    relocate.add_argument(
        "--no-move",
        action="store_true",
        help="Skip moving existing data (just create symlinks)",
    )

    prune = system_subparsers.add_parser(
        "prune",
        parents=[base_sub_parent],
        help="Reclaim disk space by safely removing orphaned containers, search snapshots, dangling Docker volumes/images/build cache, and temporary files",
    )
    prune.add_argument(
        "--clean-hosts",
        action="store_true",
        help="Remove all LDM-tagged entries from hosts file",
    )
    prune.add_argument(
        "--seeds",
        action="store_true",
        help="Also clear the pre-warmed seed cache",
    )
    prune.add_argument(
        "--samples",
        action="store_true",
        help="Also clear the sample extension cache",
    )
    prune.add_argument(
        "--images",
        action="store_true",
        help=(
            "Also remove dangling/unused Docker images and unused build cache "
            "(docker image prune -af && docker builder prune -af) -- the usual "
            "cause of a Docker VM disk filling up, previously left to a printed "
            "hint instead of something LDM actually did"
        ),
    )
    prune.add_argument(
        "--legacy-volumes",
        action="store_true",
        help=(
            "Also offer LDM volumes created before ownership labelling existed "
            "(LDM-#1267). These carry no labels -- Docker only labels a volume "
            "at creation, so pre-existing volumes never acquire them -- and are "
            "matched by name pattern instead. Always interactive, never covered "
            "by --all, and every candidate is listed before anything is removed"
        ),
    )
    prune.add_argument(
        "--all",
        action="store_true",
        help=(
            "Run all pruning operations without asking (includes seeds, samples, "
            "images, and hosts). Deliberately excludes --legacy-volumes, which is "
            "matched by name rather than by ownership label and so always requires "
            "an interactive decision"
        ),
    )

    doctor = system_subparsers.add_parser(
        "doctor",
        parents=[base_sub_parent],
        help="Run comprehensive health checks on your Docker environment, mounts, connectivity, and disk space",
    )
    doctor.add_argument("project", nargs="?")
    doctor.add_argument("-p", "--project-id", dest="project_flag")
    doctor.add_argument(
        "--system",
        action="store_true",
        help="Show detailed system diagnostic checks",
    )
    doctor.add_argument(
        "--docker",
        action="store_true",
        help="Show detailed Docker diagnostic checks",
    )
    doctor.add_argument(
        "--project",
        action="store_true",
        help="Show detailed Project diagnostic checks",
    )
    doctor.add_argument(
        "--skip-project",
        action="store_true",
        help="Skip project-specific health checks",
    )
    doctor.add_argument(
        "--slug",
        action="store_true",
        help="Output a machine-readable environment identifier",
    )
    doctor.add_argument(
        "--all", action="store_true", help="Run health checks for all projects"
    )
    doctor.add_argument(
        "--fix-hosts",
        action="store_true",
        help="Automatically fix missing entries in /etc/hosts (custom domains only; *.localhost names need none)",
    )
    doctor.add_argument(
        "--bundle",
        action="store_true",
        help="Generate a sanitized debug bundle for troubleshooting",
    )
    doctor.add_argument(
        "--detailed",
        action="store_true",
        help="Show detailed troubleshooting hints and fixes",
    )
    doctor.add_argument(
        "--fix",
        action="store_true",
        help="Automatically apply recommended fixes (e.g., pruning, lifting watermarks)",
    )
    doctor.add_argument(
        "--ssl",
        action="store_true",
        help="Run SSL diagnostic workflow to verify certificate chains and routing",
    )
    doctor.add_argument(
        "--domain",
        type=str,
        help="Specific domain to check SSL certificates for (used with --ssl)",
    )
    doctor.add_argument(
        "--json",
        action="store_true",
        help="Emit a stable, machine-readable JSON object of every check (pass/warn/fail) and its fix hints",
    )

    upgrade = system_subparsers.add_parser(
        "upgrade",
        parents=[_new_base_sub_parent()],
        conflict_handler="resolve",
        help="Update ldm to the latest stable or pre-release version",
    )
    upgrade.add_argument(
        "--check",
        "--status",
        action="store_true",
        dest="check_only",
        help="Check for updates without performing the upgrade",
    )
    upgrade.add_argument(
        "--repair",
        action="store_true",
        help="Re-download the current version to fix integrity issues",
    )
    upgrade.add_argument("--timeout", type=int, default=900)
    upgrade.add_argument(
        "--pre-release",
        "--beta",
        dest="pre_release",
        action="store_true",
        help="Include pre-release (beta) versions during upgrade",
    )
    upgrade.add_argument(
        "-v",
        "--version",
        help="Target a specific version of LDM (e.g. v2.11.53)",
    )

    version_cmd = system_subparsers.add_parser(
        "version",
        parents=[base_sub_parent],
        help="Inspect, bump or stamp the LDM version (maintainer utility)",
    )
    version_cmd.add_argument(
        "--bump",
        choices=["major", "minor", "patch", "beta", "preminor", "premajor"],
        help="Increment the version logically",
    )
    version_cmd.add_argument(
        "--set", dest="set_version", help="Directly set the version string"
    )
    version_cmd.add_argument(
        "--build-info", help="Inject build metadata into the source"
    )
    version_cmd.add_argument(
        "--check", action="store_true", help="Verify version synchronization"
    )
    version_cmd.add_argument(
        "--print", action="store_true", help="Output current version string only"
    )
    version_cmd.add_argument(
        "--promote",
        action="store_true",
        help="Promote the current beta to a stable release",
    )

    system_subparsers.add_parser(
        "dev-setup",
        parents=[base_sub_parent],
        help="Configure the LDM development environment",
    )

    fix_hosts_cmd = system_subparsers.add_parser(
        "fix-hosts",
        parents=[base_sub_parent],
        help="Append missing project hostnames/subdomains to the hosts file (custom domains only; *.localhost names need none)",
    )
    fix_hosts_cmd.add_argument(
        "host_name",
        nargs="?",
        help="Optional hostname/project to fix",
    )

    completion = system_subparsers.add_parser(
        "completion",
        parents=[base_sub_parent],
        help="Print the shell TAB completion setup for your shell",
    )
    completion.add_argument(
        "shell", choices=["bash", "zsh", "fish", "powershell"], nargs="?"
    )

    setup_completion = system_subparsers.add_parser(
        "setup-completion",
        parents=[base_sub_parent],
        help="Install shell TAB completion into your shell profile",
    )
    setup_completion.add_argument(
        "shell", choices=["bash", "zsh", "fish", "powershell"], nargs="?"
    )

    system_subparsers.add_parser(
        "man",
        parents=[base_sub_parent],
        help="Display the LDM manual page",
    )

    nuke_cmd = system_subparsers.add_parser(
        "nuke",
        parents=[base_sub_parent],
        help="Completely reset/wipe all global LDM state, caches, certificates, registry, and docker infrastructure",
    )
    nuke_cmd.add_argument(
        "--keep-config",
        action="store_true",
        help="Retain global config file ~/.ldmrc",
    )

    rescue_cmd = system_subparsers.add_parser(
        "rescue",
        parents=[base_sub_parent],
        help="Recover/self-heal local LDM global proxy or specific project environments",
    )
    rescue_cmd.add_argument(
        "project",
        nargs="?",
        help="Optional specific project ID or container name to rescue",
    )
    rescue_cmd.add_argument(
        "-p", "--project-id", dest="project_flag", help="Specific project ID to rescue"
    )
    rescue_cmd.add_argument(
        "--clear-lock",
        action="store_true",
        help="Clear the stale concurrency project lock for the specified project and exit",
    )

    init_ci = system_subparsers.add_parser(
        "init-ci",
        parents=[base_sub_parent],
        help="Generate a GitHub Actions workflow to build and package LDM (.ldmp) releases",
    )
    init_ci.add_argument(
        "--repo",
        help="GitHub Repository Identifier (owner/repo). Auto-detects from git remote if omitted",
    )
    init_ci.add_argument(
        "--workflow-name",
        default="ldm-package-release.yml",
        help="Name of the workflow file (defaults to ldm-package-release.yml)",
    )
    init_ci.add_argument(
        "--trigger",
        choices=["release", "tag", "push", "manual"],
        default=None,
        help="Event trigger for the release package generation workflow",
    )
    init_ci.add_argument(
        "project",
        nargs="?",
        help="Optional specific project ID to package (defaults to current directory workspace)",
    )
    init_ci.add_argument("-p", "--project", dest="project_flag")
    # LDM-#2493
    init_ci.add_argument(
        "--stateless",
        action="store_true",
        help="Package with 'ldm package --stateless': assets only, deployed onto a vanilla instance on import",
    )
    init_ci.add_argument(
        "--setup-step",
        action="append",
        dest="setup_steps",
        metavar="CMD",
        help=(
            "Command to run after Liferay and the deployables are up, before "
            "packaging. Repeatable; runs in the order given, and a non-zero "
            "exit fails the job (LDM-#2447)"
        ),
    )
    init_ci.add_argument(
        "--verify-step",
        action="append",
        dest="verify_steps",
        metavar="CMD",
        help=(
            "Command to run after the setup steps; the package is built only "
            "if every verify step exits 0. Repeatable, runs in the order given"
        ),
    )

    # Overwrite parse_known_args of the parser to run preprocess_args automatically:
    orig_parse_known_args = parser.parse_known_args

    def parse_known_args_wrapper(args=None, namespace=None):
        if args is None:
            import sys

            preprocessed = preprocess_args(sys.argv[1:])
        else:
            preprocessed = preprocess_args(args)
        return orig_parse_known_args(preprocessed, namespace)

    parser.parse_known_args = parse_known_args_wrapper  # type: ignore[method-assign]

    return parser, subparsers


def resolve_release_announcements(version, announcements):
    """Pick the upgrade banner's announcements for `version` (LDM-#2412).

    Tried in order, first present key wins:

      1. the exact version                        "2.26.11-pre.2"
      2. the version without any pre-release      "2.26.11"
         or build suffix
      3. the "X.Y" minor key, ONLY for an X.Y.0   "2.26" (for "2.26.0[-pre.N]")

    A patch with no entry of its own gets an empty list, never the minor's:
    the "X.Y" entry describes X.Y.0, which the user has already seen, so the
    old unconditional fallback re-printed it as new (v2.26.10 shipped like
    that). Step 2 is what lets a pre-release tester see the entry its stable
    will show; before it, "2.26.11-pre.2" could never match "2.26.11".
    """
    if version in announcements:
        return announcements[version]

    base = version.split("-", 1)[0].split("+", 1)[0]
    if base in announcements:
        return announcements[base]

    parts = base.split(".")
    if len(parts) == 3 and parts[2] == "0":
        return announcements.get(".".join(parts[:2]), [])
    return []


def _offer_install_migration(args):
    """LDM-#2510: once, interactively, offer to move a single-file install
    into ~/liferay/ldm.

    It must never end the command the user typed: a failed download dies with
    SystemExit, which is caught here as well as any other error.
    """
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    from contextlib import suppress

    from ldm_core.diagnostics.install_upgrade import offer_migration

    with suppress(Exception, SystemExit):
        offer_migration(args, bool(getattr(args, "non_interactive", False)))


def _warn_single_file_build(args):
    """LDM-#2788: one stderr line per run on a single-file build, saying it is
    unsupported and stops being published at the end of January 2027."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    from ldm_core.diagnostics.install_upgrade import warn_single_file_build

    warn_single_file_build(args)


def check_and_display_upgrade_banner():
    # Only run if not completing/testing

    if "_ARGCOMPLETE" in os.environ:
        return
    import sys

    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.argv[0]:
        return

    # GHSA-cq82-rxm7-vw5c: an upgrade from an affected release is carried out
    # by that release's code, which leaves this binary world-writable. Before
    # the TTY check, so scripted and CI hosts are covered too; it warns on
    # stderr and never raises.
    from ldm_core.diagnostics.upgrade import repair_binary_mode

    repair_binary_mode()

    if not sys.stdout.isatty():
        return

    try:
        from ldm_core.constants import RELEASE_ANNOUNCEMENTS, VERSION
        from ldm_core.utils import (
            get_actual_home,
            load_global_config_safe,
            save_global_config_safe,
        )

        user_path = get_actual_home() / ".ldmrc"
        root_data = load_global_config_safe(user_path)
        last_version = root_data.get("last_run_version")

        if last_version != VERSION:
            from ldm_core.ui import UI

            UI.heading("Welcome to Liferay Docker Manager")
            print(f"🎉 {UI.GREEN}LDM has been upgraded to v{VERSION}!{UI.COLOR_OFF}")

            announcements = resolve_release_announcements(
                VERSION, RELEASE_ANNOUNCEMENTS
            )

            if announcements:
                print(
                    f"\n📢 {UI.BYELLOW}Important Changes & UX Refactoring in this Release:{UI.COLOR_OFF}"
                )
                for item in announcements:
                    if isinstance(item, (tuple, list)) and len(item) == 2:
                        cmd, desc = item
                        print(f"  * {UI.CYAN}{cmd:<18}{UI.COLOR_OFF} : {desc}")
                    else:
                        print(f"  * {item}")
                print()

            # LDM-#2296: the first run of a new version is when the previous
            # build's shiv extraction becomes dead weight. Best effort.
            # LDM-#2714: a self-contained install unpacks nothing, so every
            # extraction an earlier zipapp left is.
            from ldm_core.install_layout import standalone_root
            from ldm_core.shiv_cache import (
                prune_all_extractions,
                prune_stale_extractions,
            )

            removed, freed = (
                prune_all_extractions()
                if standalone_root() is not None
                else prune_stale_extractions()
            )
            if removed:
                UI.info(
                    f"Removed {removed} old LDM extraction(s) from the shiv cache, "
                    f"freeing {freed // (1024 * 1024)} MB."
                )

            root_data["last_run_version"] = VERSION
            save_global_config_safe(user_path, root_data)
    except Exception:
        pass


def _validate_database_flags(args):
    """Reject an engine/mode pairing that cannot work, at parse time.

    LDM-#1511: `--database-mode` used to be accepted for any `--db` and simply
    not apply -- `--db external --database-mode shared` set two flags that both
    suppressed the per-project container and meant nothing together, and
    `--db hypersonic --database-mode shared` was accepted and downgraded. That
    is the same shape as #1359, where `--database-mode shared` was accepted and
    silently did nothing. Making the mode axis total is only worth doing if the
    pairing is then checked, so an impossible pair exits 1 here, naming both
    values, before any project state is read or written.
    """
    db_type = getattr(args, "db", None)
    db_mode = getattr(args, "database_mode", None)
    if not db_type or not db_mode:
        return

    from ldm_core.utils import DatabaseConfigError, normalize_database_selection

    try:
        normalize_database_selection(db_type, db_mode, strict=True)
    except DatabaseConfigError as exc:
        UI.die(f"{exc} (--db {db_type} --database-mode {db_mode})", exit_code=1)


def _check_root_safety(args):
    # Root Safety Guard: refuse to run as root, for EVERY command (LDM-#2520).
    #
    # `system upgrade` and `system fix-hosts` used to be exempt. Neither needs
    # it: fix-hosts runs `sudo tee` for the one privileged write, and from
    # v2.28.0 the install is a folder the user owns (~/liferay/ldm), so root
    # running user-writable code is exactly what this guard exists to stop.
    # Running as root also leaves root-owned files in the user's home folder.
    # LDM_ALLOW_ROOT=true, GITHUB_ACTIONS and a `.ldm_allow_root` file beside
    # the code still override it (docs/reference/security.md).
    if platform.system().lower() != "windows":
        import os

        try:
            if os.geteuid() == 0:
                allow_root_file = SCRIPT_DIR / ".ldm_allow_root"
                allow_root = (
                    os.environ.get("LDM_ALLOW_ROOT", "false").lower() == "true"
                    or os.environ.get("GITHUB_ACTIONS", "false").lower() == "true"
                    or allow_root_file.exists()
                )
                if not allow_root:
                    # LDM-#1971: these were `UI.detail`, which prints nothing
                    # unless --info/--verbose. The user saw "Security Risk"
                    # and an exit, with the explanation, the docs link and the
                    # actual fix all suppressed -- on a check that runs on
                    # EVERY invocation, so it is the first thing a new Linux
                    # user hits. They cannot re-run with --verbose to recover
                    # it either, because the process is ending.
                    UI.error(
                        "Security Risk: Do not run LDM with 'sudo'. It asks for "
                        "your password itself when it needs to."
                    )
                    UI.info(
                        "Running as root leaves files in your home directory owned by root, which then break LDM for your own account.\n"
                        "Run the same command again without 'sudo'. That includes 'ldm system upgrade' and 'ldm system fix-hosts', which ask for your password only for the step that needs it."
                    )
                    UI.info(
                        f"\nSee troubleshooting: {UI.CYAN}https://github.com/peterrichards-lr/liferay-docker-manager/blob/master/docs/tutorials/quick_start.md#-troubleshooting-sudo--root-issues{UI.COLOR_OFF}"
                    )
                    if platform.system().lower() == "linux":
                        UI.info(
                            f"\nIf you are using sudo because of Docker permissions, please run:\n"
                            f"{UI.CYAN}sudo usermod -aG docker $USER{UI.COLOR_OFF} and restart your terminal session."
                        )
                    import sys

                    sys.exit(1)
        except AttributeError:
            # os.geteuid() not available on this platform (though handled by system check)
            pass


def _resolve_service_disambiguation(args):
    # Disambiguation Heuristic:
    # If the user provides 'ldm logs liferay', argparse puts 'liferay' in project.
    # We detect if the first positional arg is actually a service name.
    if args.command in ["start", "logs", "stop", "restart", "down", "rm", "deploy"]:
        service_id = getattr(args, "project", None)
        # Standard Liferay services
        known_services = ["liferay", "db", "search", "proxy", "elasticsearch"]
        if service_id in known_services:
            # Shift arguments: service_id is definitely a service
            if args.command == "logs":
                # logs takes nargs='*'
                args.service = [service_id] + (getattr(args, "service", []) or [])
            else:
                # others take nargs='?'
                args.service = service_id
            args.project = None


def _resolve_undeploy_positionals(args):
    """`ldm undeploy my-ext` names what to undeploy, not a project (LDM-#2654).

    The positionals are `deploy`'s, so argparse fills `project` first. With
    one positional and no `--all` it is a target, and the project comes from
    `-p` or the current directory. With `--all` it stays the project:
    `ldm undeploy demo --all`.
    """
    if getattr(args, "command", None) != "undeploy":
        return
    if (
        not getattr(args, "targets", None)
        and not getattr(args, "all", False)
        and getattr(args, "project", None)
    ):
        args.targets = [args.project]
        args.project = None


def _get_docker_required_commands():
    return [
        ("run", None),
        ("up", None),
        ("init-from", None),
        ("monitor", None),
        ("start", None),
        ("stop", None),
        ("restart", None),
        ("down", None),
        ("rm", None),
        ("logs", None),
        ("deploy", None),
        ("undeploy", None),
        ("snapshot", None),
        ("restore", None),
        ("hydrate", None),
        ("import", None),
        ("link", None),
        ("clone", None),
        ("scale", None),
        ("status", None),
        ("ps", None),
        ("list", None),
        ("ls", None),
        # Namespaced commands requiring docker:
        ("infra", "down"),
        ("infra", "restart"),
        ("infra", "restart-proxy"),
        ("infra", "setup"),
        ("cloud", "fetch"),
        ("db", "query"),
        ("config", "env"),
        ("config", "log-level"),
        ("config", "ssl-mode"),
        ("system", "prune"),
    ]


def _share_options_from_args(args):
    """The share flags `ldm start` hands to ShareService, or None (LDM-#2010).

    A dict rather than seven more keyword arguments on `cmd_start()`: the keys
    are `ShareService.cmd_start()`'s own parameter names and are splatted
    straight into it, so the two signatures cannot drift apart silently the
    way seven hand-copied arguments would.

    None when `--share` was not asked for, which is what keeps every other
    `ldm start` untouched.
    """
    if not getattr(args, "share", False):
        return None
    return {
        "subdomain": getattr(args, "share_subdomain", None),
        "domain": getattr(args, "share_domain", None),
        "url": getattr(args, "share_url", None),
        "provider": getattr(args, "share_provider", None),
        "image": getattr(args, "share_image", None),
        "inspector": getattr(args, "share_inspector", False),
    }


def _share_status(args, manager):
    """`ldm share status`, or its `--json` object (LDM-#2525)."""
    project_id = getattr(args, "project", None) or getattr(args, "project_flag", None)
    if getattr(args, "json", False) is True:
        from ldm_core.handlers.share_status_json import print_share_status_json

        return print_share_status_json(manager.share, project_id)
    return manager.share.cmd_status(project_id=project_id)


def _exit_code_for_pipeline(result):
    """Turn a pipeline's ``False`` into the exit-code contract (LDM-#2155).

    ``Pipeline.run`` returns ``False`` when a stage raised an unexpected
    exception: it rolls back and leaves the verdict to the caller
    (``pipelines/base.py``). The caller is this dispatcher -- and it ignores
    bools deliberately (see ``_execute_command``), so every such failure
    exited 0 with the work undone. `ldm quickstart aica` reporting success to
    a CI job over a stack that never came up is what made it worth fixing.

    Converted here rather than in ``cmd_run``, which 27 call sites read as a
    bool -- including ``handlers/mcp.py``, where a ``sys.exit`` would stop the
    server rather than report a failed boot. The CLI owns exit codes; the
    handler keeps its signature.

    ``UI.die`` is untouched: it raises ``SystemExit`` and ``Pipeline.run``
    re-raises it with the stage's own code, the idempotent 5 included.
    """
    if result is False:
        UI.error(
            "The command did not complete: a stage failed and its work was "
            "rolled back. The error above says which, and "
            "'~/.ldm/last-command.log' has the detail."
        )
        # 4 -- Orchestration/Deployment Error, per the contract in
        # .agents/skills/ldm-architecture/SKILL.md. The failure is LDM's own
        # orchestration layer, not user input (1) or an external API (3).
        return 4
    return result


def _build_command_map(args, manager):
    from collections.abc import Callable
    from typing import Any

    cmds: dict[tuple[str, str | None], Callable[..., Any]] = {
        ("run", None): lambda: _exit_code_for_pipeline(
            (
                manager.runtime.cmd_run(getattr(args, "project", None)),
                manager.runtime.cmd_browser(getattr(args, "project", None))
                if getattr(args, "open", False)
                else None,
            )[0]
        ),
        ("up", None): lambda: _exit_code_for_pipeline(
            (
                manager.runtime.cmd_run(getattr(args, "project", None)),
                manager.runtime.cmd_browser(getattr(args, "project", None))
                if getattr(args, "open", False)
                else None,
            )[0]
        ),
        ("dashboard", None): lambda: manager.dashboard.cmd_dashboard(
            port=getattr(args, "port", 19000),
            host=getattr(args, "host", "127.0.0.1"),
            background=getattr(args, "background", False),
            token=getattr(args, "token", None),
        ),
        ("tray", None): lambda: (
            manager.tray.setup_autostart()
            if getattr(args, "autostart", False)
            else (
                manager.tray.remove_autostart()
                if getattr(args, "uninstall_autostart", False)
                else manager.tray.cmd_tray()
            )
        ),
        ("hydrate", None): lambda: manager.cloud.cmd_hydrate(
            args.backup_path, getattr(args, "project", None)
        ),
        ("mcp", None): manager.mcp.cmd_mcp,
        ("ai", None): lambda: manager.ai.cmd_ai(args.query),
        ("guide", None): manager.workspace.cmd_guide,
        ("quickstart", None): lambda: _exit_code_for_pipeline(
            manager.workspace.cmd_quickstart(
                args.template,
                share=args.share,
                share_subdomain=args.share_subdomain,
            )
        ),
        ("package", None): lambda: manager.snapshot.cmd_package(
            getattr(args, "project", None),
            output_dir=getattr(args, "output", None),
            repo=getattr(args, "repo", None),
            use_latest=getattr(args, "use_latest", False),
            snapshot=getattr(args, "snapshot", None),
            include_marketplace=getattr(args, "include_marketplace", False),
            stateless=getattr(args, "stateless", False),
        ),
        ("import", None): lambda: manager.workspace.cmd_import(args.source),
        ("link", None): lambda: manager.workspace.cmd_link(args.source),
        ("clone", None): lambda: manager.workspace.cmd_clone(args.source),
        ("init-from", None): lambda: manager.workspace.cmd_init_from(args.source),
        ("validate", None): lambda: manager.workspace.cmd_validate(
            getattr(args, "project", None)
        ),
        ("fork", None): lambda: manager.workspace.cmd_fork(
            args.source, args.fork_target, snapshot=getattr(args, "snapshot", None)
        ),
        ("monitor", None): lambda: manager.workspace.cmd_monitor(args.source),
        ("init", None): lambda: manager.workspace.cmd_init(
            getattr(args, "project", None)
        ),
        ("start", None): lambda: manager.runtime.cmd_start(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
            clean_state=getattr(args, "clean_state", False) is True,
            force_recreate=getattr(args, "force_recreate", False),
            share_options=_share_options_from_args(args),
        ),
        ("stop", None): lambda: manager.runtime.cmd_stop(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
        ),
        ("restart", None): lambda: manager.runtime.cmd_restart(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
            force_recreate=getattr(args, "force_recreate", False),
            apply=getattr(args, "apply", False),
        ),
        ("down", None): lambda: manager.runtime.cmd_down(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
            delete=getattr(args, "delete", False),
            infra=getattr(args, "infra", False),
            clean_hosts=getattr(args, "clean_hosts", False),
            volumes=getattr(args, "volumes", False),
            keep_credentials=getattr(args, "keep_credentials", False),
        ),
        ("rm", None): lambda: manager.runtime.cmd_down(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
            delete=getattr(args, "delete", False),
            infra=getattr(args, "infra", False),
            clean_hosts=getattr(args, "clean_hosts", False),
            volumes=getattr(args, "volumes", False),
            keep_credentials=getattr(args, "keep_credentials", False),
        ),
        ("logs", None): lambda: manager.runtime.cmd_logs(
            getattr(args, "project", None),
            getattr(args, "service", None),
            all_projects=args.all,
            infra=getattr(args, "infra", False),
            follow=getattr(args, "follow", False),
            no_wait=getattr(args, "no_wait", False),
            tail=getattr(args, "tail", "100"),
            timestamps=getattr(args, "timestamps", False),
            since=getattr(args, "since", None),
            until=getattr(args, "until", None),
            instance=getattr(args, "instance", None),
            grep=getattr(args, "grep", None),
            grep_i=getattr(args, "grep_i", False),
            grep_v=getattr(args, "grep_v", False),
            level=getattr(args, "level", None),
            export=getattr(args, "export", False),
            include_infra=getattr(args, "include_infra", False),
        ),
        ("deploy", None): lambda: manager.runtime.cmd_deploy(
            getattr(args, "project", None), targets=getattr(args, "targets", [])
        ),
        ("undeploy", None): lambda: manager.runtime.cmd_undeploy(
            getattr(args, "project", None) or getattr(args, "project_flag", None),
            getattr(args, "targets", None) or [],
            all_items=getattr(args, "all", False),
            kind=(
                "cx"
                if getattr(args, "cx_only", False)
                else "modules"
                if getattr(args, "modules_only", False)
                else None
            ),
            remove_image=getattr(args, "remove_image", False),
        ),
        ("reindex", None): lambda: manager.runtime.cmd_reindex(
            getattr(args, "project", None)
        ),
        ("snapshot", None): lambda: manager.snapshot.cmd_snapshot(
            getattr(args, "project", None)
        ),
        ("restore", None): lambda: manager.snapshot.cmd_restore(
            getattr(args, "project", None)
        ),
        ("info", None): lambda: manager.diagnostics.cmd_info(
            getattr(args, "project", None),
            credentials_only=getattr(args, "credentials", False),
            credential_type=getattr(args, "credential_type", "admin"),
            password_only=getattr(args, "password_only", False),
            as_json=getattr(args, "json", False),
            include_meta=getattr(args, "meta", False),
        ),
        ("reset", None): lambda: manager.runtime.cmd_reset(
            getattr(args, "project", None), getattr(args, "target", "state")
        ),
        ("re-seed", None): lambda: manager.runtime.cmd_reseed(
            getattr(args, "project", None)
        ),
        ("cache", None): lambda: manager.diagnostics.cmd_cache(
            getattr(args, "target", "tags")
        ),
        ("clear-cache", None): lambda: manager.diagnostics.cmd_cache("tags"),
        ("clear-tags", None): lambda: manager.diagnostics.cmd_cache("tags"),
        ("wait", None): lambda: manager.runtime.cmd_wait(
            getattr(args, "project", None),
            timeout=getattr(args, "timeout", 600),
            wait_for_deployables=getattr(args, "wait_for_deployables", False),
            wait_for_bundles=getattr(args, "wait_for_bundles", None),
            stream_status=getattr(args, "stream_status", False),
            stream_logs=getattr(args, "stream_logs", False),
            cpu_idle_threshold=getattr(args, "cpu_idle_threshold", None),
            cpu_idle_checks=getattr(args, "cpu_idle_checks", None),
            fragment_patch_timeout=getattr(args, "fragment_patch_timeout", None),
            probe_url=getattr(args, "probe_url", None),
        ),
        ("status", None): lambda: manager.diagnostics.cmd_status(
            getattr(args, "project", None),
            all_projects=args.all,
            detailed=getattr(args, "detailed", False),
            as_json=getattr(args, "json", False),
        ),
        ("ps", None): lambda: manager.diagnostics.cmd_status(
            getattr(args, "project", None),
            all_projects=args.all,
            detailed=getattr(args, "detailed", False),
            as_json=getattr(args, "json", False),
        ),
        ("list", None): lambda: manager.diagnostics.cmd_list(
            as_json=getattr(args, "json", False)
        ),
        ("ls", None): lambda: manager.diagnostics.cmd_list(
            as_json=getattr(args, "json", False)
        ),
        ("shell", None): lambda: manager.runtime.cmd_shell(
            getattr(args, "project", None), getattr(args, "service", None)
        ),
        ("gogo", None): lambda: manager.runtime.cmd_gogo(
            getattr(args, "project", None)
        ),
        ("browser", None): lambda: manager.runtime.cmd_browser(
            getattr(args, "project", None)
        ),
        ("open", None): lambda: manager.runtime.cmd_browser(
            getattr(args, "project", None)
        ),
        ("scale", None): lambda: manager.runtime.cmd_scale(
            getattr(args, "project", None),
            args.service_scale,
            getattr(args, "no_run", False),
        ),
        # share namespace:
        ("share", "start"): lambda: manager.share.cmd_start(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
            subdomain=getattr(args, "subdomain", None),
            ports=getattr(args, "ports", None),
            provider=getattr(args, "provider", None),
            image=getattr(args, "image", None),
            inspector=getattr(args, "inspector", False),
            # LDM-#2008: passed explicitly rather than sniffed off
            # `manager.args` inside resolve_share_config(). That indirection
            # worked, but it meant `--domain` reached the resolver by a route
            # no reader of this dispatch could see.
            domain=getattr(args, "domain", None),
            url=getattr(args, "url", None),
        ),
        ("share", "inspector"): lambda: manager.share.cmd_inspector(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
            port=getattr(args, "port", 4040),
        ),
        ("share", "status"): lambda: _share_status(args, manager),
        ("share", "token"): lambda: manager.share.cmd_token(
            reset=getattr(args, "reset", False),
        ),
        ("share", "stop"): lambda: manager.share.cmd_stop(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
        ),
        ("tunnel-event", None): manager.share.cmd_tunnel_event,
        # infra namespace:
        ("infra", "setup"): manager.infra.cmd_infra_setup,
        ("infra", "down"): manager.infra.cmd_infra_down,
        ("infra", "restart"): manager.infra.cmd_infra_restart,
        ("infra", "restart-proxy"): manager.infra.cmd_restart_proxy,
        ("infra", "init-common"): manager.config.cmd_init_common,
        ("infra", "renew-ssl"): lambda: manager.runtime.cmd_renew_ssl(
            getattr(args, "project", None)
        ),
        ("infra", "migrate-search"): lambda: manager.runtime.cmd_migrate_search(
            getattr(args, "project", None)
        ),
        # cloud namespace:
        ("cloud", "fetch"): lambda: manager.cloud.cmd_cloud_fetch(
            getattr(args, "project", None),
            getattr(args, "env_id", None),
            follow=getattr(args, "follow", False),
        ),
        ("cloud", "deploy"): lambda: manager.cloud.cmd_cloud_deploy(
            getattr(args, "project", None),
            getattr(args, "env_id", None),
            override=getattr(args, "override", False),
            force=getattr(args, "force", False),
            direct=getattr(args, "direct", False),
            service=getattr(args, "service", "liferay"),
            git=getattr(args, "git", False),
            no_wait=getattr(args, "no_wait", False),
        ),
        ("cloud", "update-tags"): lambda: manager.cloud.cmd_cloud_update_tags(
            getattr(args, "project", None),
            apply=getattr(args, "apply", False),
            commit=getattr(args, "commit", False),
        ),
        ("cloud", "sql"): lambda: manager.cloud.cmd_cloud_sql(
            getattr(args, "project", None),
            script_file=getattr(args, "script_file", None),
            output_file=getattr(args, "output_file", None),
            force=getattr(args, "force", False),
        ),
        ("cloud", "db-reset"): lambda: manager.cloud.cmd_cloud_db_reset(
            getattr(args, "project", None),
            getattr(args, "env_id", None),
            override_lock=getattr(args, "override_production_safety_lock", False),
        ),
        ("cloud", "status"): lambda: manager.cloud.cmd_cloud_status(
            getattr(args, "project", None),
            getattr(args, "env_id", None),
        ),
        ("cloud", "logs"): lambda: manager.cloud.cmd_cloud_logs(
            getattr(args, "project", None),
            service=getattr(args, "service", None),
            follow=getattr(args, "follow", False),
        ),
        # config namespace:
        ("config", "get"): lambda: manager.config.cmd_config(
            getattr(args, "key", None), None
        ),
        ("config", "set"): lambda: manager.config.cmd_config(args.key, args.value),
        ("config", "remove"): lambda: (
            setattr(args, "remove", True)  # type: ignore[func-returns-value]
            or manager.config.cmd_config(args.key, "unset")
        ),
        ("config", "revert"): lambda: manager.config.cmd_revert(
            getattr(args, "project_id", None)
        ),
        ("config", "defaults"): lambda: manager.config.cmd_defaults(
            getattr(args, "key", None), getattr(args, "value", None)
        ),
        ("config", "database-mode"): lambda: manager.config.cmd_database_mode(
            getattr(args, "mode", None)
        ),
        ("config", "env"): lambda: manager.config.cmd_env(
            getattr(args, "project", None)
        ),
        ("config", "feature"): lambda: manager.config.cmd_feature(
            getattr(args, "project", None),
            enable=getattr(args, "enable", None),
            disable=getattr(args, "disable", None),
        ),
        ("config", "log-level"): lambda: manager.config.cmd_log_level(
            getattr(args, "project", None)
        ),
        ("config", "common-config-policy"): (
            lambda: manager.config.cmd_common_config_policy(
                getattr(args, "policy", None), getattr(args, "project", None)
            )
        ),
        ("config", "edit"): lambda: manager.config.cmd_edit(
            getattr(args, "project", None), args.target, getattr(args, "tui", False)
        ),
        ("config", "rebuild-properties"): lambda: manager.config.cmd_rebuild_properties(
            getattr(args, "project", None)
        ),
        ("config", "revert-properties"): lambda: manager.config.cmd_revert_properties(
            getattr(args, "project", None)
        ),
        ("config", "reset-properties"): lambda: manager.config.cmd_reset_properties(
            getattr(args, "project", None)
        ),
        ("config", "ssl-mode"): lambda: manager.config.cmd_ssl_mode(
            args.mode,
            getattr(args, "project", None),
            subdomain=getattr(args, "subdomain", None),
            domain=getattr(args, "domain", None),
        ),
        ("config", "add-container"): lambda: manager.config.cmd_config_add_container(
            args
        ),
        (
            "config",
            "container-hostname",
        ): lambda: manager.config.cmd_container_hostname(
            getattr(args, "value", None),
            getattr(args, "project", None) or getattr(args, "project_flag", None),
            unset=getattr(args, "unset", False),
        ),
        # db namespace:
        ("db", "query"): lambda: manager.database.cmd_query(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
            sql=getattr(args, "sql", None),
            output_format=getattr(args, "format", "table"),
            allow_query=getattr(args, "allow_db_query", False),
        ),
        ("db", "start"): manager.database.cmd_start,
        ("db", "stop"): manager.database.cmd_stop,
        ("db", "reset-admin"): lambda: manager.database.cmd_reset_admin(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None)
        ),
        # system namespace:
        ("system", "relocate"): lambda: manager.infra.cmd_system("relocate"),
        ("system", "prune"): manager.diagnostics.cmd_prune,
        ("system", "doctor"): lambda: manager.diagnostics.cmd_doctor(
            getattr(args, "project", None), all_projects=args.all
        ),
        ("system", "upgrade"): manager.diagnostics.cmd_upgrade,
        ("system", "version"): lambda: manager.dev.cmd_version(
            bump_type=args.bump,
            promote=args.promote,
            set_version=args.set_version,
            build_info=args.build_info,
            check=args.check,
            print_only=args.print,
        ),
        ("system", "dev-setup"): manager.dev.cmd_dev_setup,
        ("system", "seeds"): manager.assets.cmd_list_seeds,
        ("system", "completion"): lambda: manager.diagnostics.cmd_completion(
            args.shell
        ),
        ("system", "setup-completion"): lambda: (
            manager.diagnostics.cmd_setup_completion(args.shell)
        ),
        ("system", "man"): manager.diagnostics.cmd_man,
        ("system", "fix-hosts"): lambda: manager.cmd_fix_hosts(
            getattr(args, "host_name", None)
        ),
        ("system", "nuke"): lambda: manager.system.cmd_nuke(
            force=getattr(args, "force", False),
            keep_config=getattr(args, "keep_config", False),
        ),
        ("system", "rescue"): lambda: manager.system.cmd_rescue(
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
            clear_lock=getattr(args, "clear_lock", False),
        ),
        ("system", "init-ci"): lambda: manager.system.cmd_init_ci(
            repo=getattr(args, "repo", None),
            workflow_name=getattr(args, "workflow_name", "ldm-package-release.yml"),
            trigger=getattr(args, "trigger", None),
            project_id=getattr(args, "project", None)
            or getattr(args, "project_flag", None),
            setup_steps=getattr(args, "setup_steps", None),
            verify_steps=getattr(args, "verify_steps", None),
            stateless=getattr(args, "stateless", False),
        ),
        # target namespace:
        ("target", "add"): lambda: manager.config.cmd_target_add(
            args.name,
            # LDM-#1797: None means "not given" -- never coerce with `or ""`.
            host=getattr(args, "host", None),
            user=getattr(args, "user", None),
            key=getattr(args, "key", None),
            default=getattr(args, "default", None),
            # LDM-#1759: the flag was declared and parsed, and then not passed
            # here -- so `cmd_target_add` took its default and stored "".
            mac_address=getattr(args, "mac_address", None),
        ),
        ("target", "ls"): manager.config.cmd_target_ls,
        ("target", "list"): manager.config.cmd_target_ls,
        ("target", "use"): lambda: manager.config.cmd_target_use(args.name),
        ("target", "select"): lambda: manager.config.cmd_target_use(args.name),
        ("target", "rm"): lambda: manager.config.cmd_target_rm(args.name),
        ("target", "remove"): lambda: manager.config.cmd_target_rm(args.name),
        ("target", "set"): lambda: manager.config.cmd_target_set(args.name),
        ("target", "status"): lambda: manager.config.cmd_target_status(
            getattr(args, "name", "")
        ),
        ("target", "migrate"): lambda: manager.config.cmd_target_migrate(
            args.source, args.dest
        ),
        # node namespace:
        ("node", "power"): manager.node.cmd_node_power_status,
        ("node", "status"): manager.node.cmd_node_power_status,
        ("node", "wake"): lambda: manager.node.cmd_node_power_wake(
            args.name, ttl=getattr(args, "ttl", "2h")
        ),
        ("node", "sleep"): lambda: manager.node.cmd_node_power_sleep(args.name),
        ("node", "enforce"): manager.node.cmd_node_power_enforce,
        ("node", "sync-dns"): manager.node.cmd_node_power_sync_dns,
    }
    return cmds


def _execute_command(args, current_cmd, cmds):
    import sys
    import threading
    from typing import Any

    update_info = {}

    def run_update_check():
        latest: Any = None
        # LDM-#2432: gated so its writes can be stopped before shutdown.
        with UI.gated_background_writes():
            latest, _url = check_for_updates(VERSION)
        update_info["latest"] = latest

    update_thread = None
    is_upgrade_or_completion = args.command == "system" and getattr(
        args, "subcommand", None
    ) in ["upgrade", "completion", "setup-completion"]
    # LDM-#2432: CI never acts on the notice, and a network call racing a
    # short-lived command is where the exit-134 abort was observed.
    is_ci = bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))
    if not is_upgrade_or_completion and not is_ci:
        UI.open_background_writes()
        update_thread = threading.Thread(target=run_update_check, daemon=True)
        update_thread.start()

    try:
        _dispatch_command(args, current_cmd, cmds)
    finally:
        # LDM-#2432: runs on every exit, including the SystemExit raised by
        # UI.die, which used to skip the join entirely. A thread still running
        # after the join is left to die with the process, but it can no longer
        # be holding -- or later take -- a stream lock the shutdown flush needs.
        if update_thread:
            update_thread.join(timeout=0.05)
            UI.close_background_writes()

    is_completion = args.command == "system" and getattr(args, "subcommand", None) in [
        "completion",
        "setup-completion",
    ]
    if update_thread and not is_completion:
        latest = update_info.get("latest")
        if latest:
            from ldm_core.utils import version_to_tuple

            if version_to_tuple(latest) > version_to_tuple(VERSION):
                print(
                    f"\n{UI.BYELLOW}[!] A new version of LDM is available: v{latest}{UI.COLOR_OFF}",
                    file=sys.stderr,
                )
                print(
                    f"    Run {UI.CYAN}ldm system upgrade{UI.COLOR_OFF} to install the latest version.\n",
                    file=sys.stderr,
                )


def _exit_for_deferred_privileged_steps():
    """Exit with the privileged-step code if a step was deferred (LDM-#2517).

    A deferred step is one that did not stop the command -- cleanup such as
    removing hosts entries during `ldm rm`. The command finishes its work, and
    only then reports that a person still has a step to run.
    """
    from ldm_core import privileged

    if privileged.has_deferred():
        sys.exit(privileged.PRIVILEGED_STEP_EXIT_CODE)


def _dispatch_command(args, current_cmd, cmds):
    import sys

    try:
        from ldm_core.utils import Benchmarker

        if getattr(args, "benchmark", False):
            Benchmarker.start()

        result = cmds[current_cmd]()

        if getattr(args, "benchmark", False):
            Benchmarker.print_report()

        # LDM-#1548: a handler that RETURNS an exit code used to have it
        # discarded, so `ldm node wake <n>` exited 0 when the underlying
        # script failed (handlers/node.py:_run_node_script is the only place
        # in handlers/ that reports this way). Deliberately narrow:
        #   - None means "said nothing" -- the overwhelming majority of
        #     handlers -- and is left alone.
        #   - bool is excluded explicitly: bool IS an int in Python, and
        #     the ("run", None) entry returns Pipeline.run()'s bool. A
        #     returned False must not become exit 0-by-accident, nor True
        #     become exit 1.
        #   - Non-int returns (lists, paths, MagicMocks) are ignored.
        # Handlers that fail by calling UI.die still exit through sys.exit
        # before reaching here; this only adds a channel, it removes none.
        if isinstance(result, int) and not isinstance(result, bool) and result != 0:
            sys.exit(result)

        _exit_for_deferred_privileged_steps()

    except SystemExit as e:
        # LDM-#2517: a handler that ends in `sys.exit(0)` must not swallow a
        # privileged step it deferred along the way.
        if e.code in (0, None):
            _exit_for_deferred_privileged_steps()
        raise
    except KeyboardInterrupt:
        print(f"\n{UI.WHITE}Aborted.{UI.COLOR_OFF}")
        sys.exit(130)
    except Exception as e:
        # LDM-#1615: `details=e` loses the exception TYPE, and str(e) is empty
        # for several of the ones that matter (MemoryError, a bare OSError),
        # so this printed "Details:" followed by nothing -- an exit 1 with no
        # usable evidence. This is the catch-all non-zero exit path out of
        # every command, including `ldm db stop`, whose three CI failures
        # produced no diagnosis at all. The traceback goes to the trace log
        # (~/.ldm/last-command.log) rather than the terminal, so the
        # user-facing output gains only the exception type.
        import traceback

        UI.trace(traceback.format_exc())
        UI.die("An unexpected error occurred.", details=f"{type(e).__name__}: {e}")


def _setup_sigpipe_handler():
    import sys

    if sys.platform != "win32":
        import signal

        try:
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        except AttributeError:
            pass


def _setup_argcomplete(parser):
    if argcomplete:

        def attach_completers(p):
            for action in p._actions:
                if action.dest in ["project", "project_flag"]:
                    action.completer = project_completer
                if isinstance(action, argparse._SubParsersAction):
                    for sub_p in action.choices.values():
                        attach_completers(sub_p)

        attach_completers(parser)
        argcomplete.autocomplete(parser)


def main():
    from ldm_core.utils import reset_dry_run_vfs

    reset_dry_run_vfs()

    # Suppress watchdog warning on macOS when fsevents is missing (kqueue is a fine fallback)
    warnings.filterwarnings("ignore", message="Failed to import fsevents")

    import sys

    # Before anything prints. On Windows sys.stdout defaults to the ANSI code
    # page, which makes UI._print fall back to ASCII for every line and
    # flatten project names to "?" (LDM-#1484).
    UI.configure_stream_encoding()

    _setup_sigpipe_handler()

    sys.argv = preprocess_args(sys.argv)

    parser, subparsers = get_parser()
    UI.init_trace_log(sys.argv)

    _setup_argcomplete(parser)

    # Use parse_args (intermixed is not supported by subparsers)
    args = parser.parse_args()

    _check_root_safety(args)
    _validate_database_flags(args)

    # LDM-#2517: a privileged-step payload is printed as JSON when the command
    # itself was asked for `--json` (LDM_JSON=1 covers the commands without one).
    from ldm_core import privileged

    privileged.set_json_mode(getattr(args, "json", False) is True)

    if not args.command:
        parser.print_help()
        return

    namespaces = ["infra", "cloud", "config", "system", "node"]
    if args.command in namespaces and not getattr(args, "subcommand", None):
        if args.command == "node" and getattr(args, "node_command", None) == "power":
            if not getattr(args, "power_command", None):
                sub_parser = subparsers.choices["node"]
                sub_parser.print_help()
                return
        elif args.command == "node" and not getattr(args, "node_command", None):
            sub_parser = subparsers.choices["node"]
            sub_parser.print_help()
            return
        elif args.command != "node":
            sub_parser = subparsers.choices[args.command]
            sub_parser.print_help()
            return

    # Set environment variable LDM_DRY_RUN if dry-run is specified
    if getattr(args, "dry_run", False) is True:
        import os

        os.environ["LDM_DRY_RUN"] = "true"

    manager = LiferayManager(args)
    check_and_display_upgrade_banner()
    _warn_single_file_build(args)
    _offer_install_migration(args)

    _resolve_service_disambiguation(args)
    _resolve_undeploy_positionals(args)

    # Use a simpler project name detection for the docker_required check
    # to avoid failing if the detected root doesn't have a name yet (initialization case)
    docker_required = _get_docker_required_commands()
    cmd = getattr(args, "command", None)
    if cmd is not None and not isinstance(cmd, str):
        cmd = None

    if cmd == "node":
        subcommand = getattr(args, "power_command", None) or getattr(
            args, "node_command", None
        )
    elif cmd == "target":
        subcommand = getattr(args, "target_command", None)
    else:
        subcommand = getattr(args, "subcommand", None)

    if subcommand is not None and not isinstance(subcommand, str):
        subcommand = None
    current_cmd = (cmd, subcommand)
    if current_cmd in docker_required and not manager.check_docker():
        UI.die("Docker not accessible.")

    cmds = _build_command_map(args, manager)

    if current_cmd in cmds:
        _execute_command(args, current_cmd, cmds)
    else:
        parser.print_help()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        # Graceful exit for CTRL+C or CTRL+D
        import sys

        sys.stdout.write("\n\r")
        sys.exit(0)
