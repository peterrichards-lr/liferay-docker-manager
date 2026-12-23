# CLI System Commands

## `system doctor` (legacy: `doctor`)

Verify host environment health, Docker resources (CPUs/Memory), disk space (warns on dangling volumes), and project dependencies. Includes checks for tools: `mkcert`, `telnet`, `nc`, `lcp`, `lfr-tunnel`, and the Docker Compose V2 plugin. `mkcert` is reported as *not needed* -- a pass, not a warning -- while no project uses SSL (LDM-#2515).

The `lfr-tunnel` row reports the client's version and the date it was last
installed or self-upgraded, for whichever binary `ldm share` would use --
`LDM_LFR_TUNNEL_BIN`, the `lfr_tunnel_bin` setting, or `PATH`. The date comes
from the file itself, because `lfr-tunnel -version` reports no build date.
The check is offline and does not compare against the gateway's minimum
version; a client below that floor is explained when `ldm share` runs. A
missing client is a warning, not a failure -- sharing is optional, and the
containerised `lfr-tunnel-docker` provider needs no host binary.

The `Executable Integrity` row hashes the running binary and compares it with
the release's `checksums.txt`: `Verified`, `TAMPERED / MISMATCH` (repair with
`ldm system upgrade --repair`), or `Unknown Build` when the release lists no
matching asset. The Linux and macOS release binaries are shiv zipapps -- a
`#!/usr/bin/env python3` line followed by a zip -- and are checked like the
Windows `.exe`; before LDM-#2566 they were reported as `Source` and not
checked at all. `Source` now means a checkout or a pip console-script wrapper,
and only then does doctor advise a virtual environment.

For every registered remote target, `doctor` also compares the SSH user in
`~/.ldmrc` against the user that node's Docker context actually dials, and
reports a `DRIFTED` row when they disagree (LDM-#1797). The two are stored
separately and nothing keeps them in step, so the failure shows up as
`Permission denied (publickey)` naming a user `ldm target ls` never mentions.
The repair it names is `ldm target add <name> --user <user>`, which keeps the
node's other settings.

```bash
ldm system doctor          # Health check for current/selected project
ldm system doctor --all    # Batch validate every project in your workspace
ldm system doctor --detailed  # Show detailed troubleshooting hints and automatic fixes
ldm system doctor --fix       # Automatically apply recommended fixes
ldm system doctor --bundle    # Generate a sanitized zip bundle of logs and config
ldm system doctor --slug      # Output a machine-readable environment identifier string
ldm system doctor --fix-hosts # Add missing domains to /etc/hosts (will prompt for sudo)
ldm system doctor --ssl       # Run SSL diagnostic workflow to verify certificate chains and routing
ldm system doctor --ssl --domain aica.local # Check a specific domain
ldm system doctor --json      # Every check as pass/warn/fail, with fix hints, as one JSON object

# Legacy flat form (still works):
ldm doctor --fix
```

`--json` prints a stable object instead of the dashboard -- the schema is in
[Machine-Readable Output](../json_output.md#ldm-system-doctor-json). It lists
every check, passed ones included, and keeps the exit code: `0` unless a check
failed. It cannot be combined with `--fix`, `--fix-hosts`, `--bundle`, `--slug`
or `--ssl`.

## `system fix-hosts` (legacy: `fix-hosts`)

Manually append missing project hostnames to your system's `/etc/hosts` file. This command is automatically triggered by `ldm run` if a resolution failure is detected, but can also be called surgically.

```bash
# Fix all hostnames for a project (including extension subdomains)
ldm system fix-hosts my-project

# Add a specific raw hostname
ldm system fix-hosts custom.local

# Run a full fix for all projects via doctor
ldm system doctor --fix-hosts

# Legacy flat form (still works):
ldm fix-hosts my-project
```

## `system seeds`

List available pre-warmed database seeds from GitHub.

```bash
ldm system seeds
```

> [!NOTE]  
> **Seed Retention Policy:** LDM only maintains one pre-warmed seed per quarterly release (the absolute latest patch). When a new patch is released, the previous seed is deleted to conserve storage and reduce confusion.

## `wait` (Readiness Gating)

Blocks execution until a Liferay instance is genuinely ready for work. This is highly recommended for CI/CD pipelines and complex deployment scripts. Unlike basic Docker healthchecks, `ldm wait` performs a **3-Phase Verification**:

1. **Log Readiness**: Scans Docker logs for the Tomcat `"Server startup"` marker. Only the current boot is read: the first scan starts at the container's own start time, so a restarted container is not reported ready on the marker left in its log by the previous run.
2. **HTTP Availability**: Polls the instance until it responds with an `HTTP 200` or `302` on its primary port.
3. **CPU Idle State**: Actively monitors the container's CPU usage, blocking until it drops below the threshold (default: 15.0%) for consecutive checks (default: 3). This is configurable via `--cpu-idle-threshold` and `--cpu-idle-checks` options.

Before any phase, `ldm wait` checks that the project's Liferay container is running. If it is exited, created, dead or absent, the command fails at once with exit code `1` and a hint to start the project with `ldm start` or `ldm run`. It does not wait out the timeout, and it does not read the stopped run's logs, which still hold that run's ready markers.

```bash
# Wait for the current project to be fully idle (up to 15 minutes by default)
ldm wait

# Wait for a specific project with a custom timeout
ldm wait my-project --timeout 300
```

Time the host spends asleep, or the Docker VM spends suspended, does not count toward `--timeout`. LDM detects it as a single poll interval far longer than any poll takes (over a minute), warns once that the host or Docker VM appears to have been suspended, and extends the deadline by that time -- up to the larger of one hour and the timeout, so a Docker daemon that blocks on every call still times out. If the wait still times out, the failure says a suspension happened, so it is not read as an unhealthy Liferay alone.

## `status` (alias: `ps`)

Lightweight summary of all active global services and running projects.

```bash
ldm status          # Show active global services and running projects
ldm status --all    # Show all managed projects (including stopped ones)
ldm ps

# Machine-readable output for scripts/automation, instead of the color-coded
# tables -- a stable JSON object: {"infrastructure": [...], "projects": [...]}.
# Combines with --detailed (per-container service/status/ports/image) and -a/--all.
ldm status --json
```

## `info`

Displays a user-friendly, formatted view of a project's internal metadata (`.liferay-docker.meta`). This is incredibly useful for diagnosing configuration issues or verifying project state without opening the file manually.

```bash
ldm info [project]
ldm info [project] --credentials  # Print the default admin credentials block
ldm info [project] --credentials --credential-type database  # Print the database credentials
ldm info [project] --credentials --password-only  # Print ONLY the raw password string (useful for CI scripts: `export PASS=$(ldm info --credentials --password-only)`)
ldm info [project] --json  # A stable JSON object: status, local URL, share and extension URLs
ldm info [project] --json --meta  # The same, plus the project's raw metadata under "meta", secrets omitted
```

`--json` carries no credentials; the schema is in
[Machine-Readable Output](../json_output.md#ldm-info-json).

`--meta` ![Added in v2.28.2](https://img.shields.io/badge/Added%20in-v2.28.2-blue)
adds a `meta` object to the `--json` output: every metadata key, with
credentials, `custom_env` and any key naming a password, secret, token or key
left out. Its keys are LDM's internal storage and may change between versions;
see [`--meta`](../json_output.md#-meta-the-projects-raw-metadata). It needs
`--json`, and is ignored with `--credentials`.

The metadata records who created the project and when (`created_at`,
`created_by`, `created_via`, `created_from`, ...), and who last started it
(`last_started_at`, `last_started_by`). Both are listed in
[Project provenance fields](../json_output.md#project-provenance-fields).

The output includes an **`ID:`** row -- the project's internal UUID (LDM-#1393).
LDM identifies projects by this, not by their name: the name is yours to choose
and can legitimately be shared by two projects in different directories, so it
cannot be a reliable identity.

You will not see it anywhere else. `ldm list` and every routine command work in
project names, because that is how you think about them. It appears here because
this is the diagnostic view, and it is the value stamped on every container and
volume as `com.liferay.ldm.project.uuid` -- so it is what to match when working
out which Docker resources belong to which project:

```bash
docker ps --filter "label=com.liferay.ldm.project.uuid=<id from ldm info>"
```

Projects created before this existed have no ID, and the row is simply omitted.
One is assigned the next time their metadata is written.

> [!NOTE]
> **Security Posture regarding `ldm info --credentials`:**
> This feature intentionally outputs clear-text credentials to stdout. Because LDM is a local development and CI tool, the caller already has read access to the local `.liferay-docker.meta` file on disk. Providing a native extraction method encourages developers to dynamically source passwords in automated integration scripts, rather than hardcoding sensitive data into version control (which is significantly riskier).

## `browser` (alias: `open`)

Launch the project URL in your system browser. If no project is specified, LDM will present a list of currently running projects to select from.

```bash
ldm browser [project]
ldm open [project]
ldm browser [project] -u /path # Open a specific path (e.g., /web/guest)
ldm browser --list             # List available URLs without opening
ldm browser --remove           # Remove saved custom URLs from history
```

## `system upgrade` (legacy: `upgrade`)

Automatically download and install the latest version of LDM for your architecture. Includes integrity verification. If the automatic process fails, LDM will provide a manual `curl` or `PowerShell` command to complete the installation.

> [!TIP]
> **Post-Upgrade Release Notes**: After a successful upgrade, LDM will automatically display a "What's New" release notes banner summarising the key changes in the new version. This is shown once on the next command run after the upgrade completes. ![Added in v2.15.16](https://img.shields.io/badge/Added%20in-v2.15.16-blue)

```bash
ldm system upgrade                   # Standard upgrade to latest stable
ldm system upgrade --pre-release     # Upgrade to the latest pre-release/beta
ldm system upgrade --repair          # Re-download current version to fix integrity issues
ldm system upgrade --check           # Check for updates without installing

# Legacy flat form (still works):
ldm upgrade --beta
```

`--check` always states its result: either that LDM is already up to date, or which newer version is available.

**From v2.28.0 the upgrade is done by the release's own installer** (LDM-#2510). LDM downloads that release's `install.sh` (or `install.ps1` on Windows), checks it against the release's `checksums.txt`, and runs it. The installer verifies the archive in turn and swaps the whole `~/liferay/ldm` folder in at once, putting the previous one back if anything fails. A self-contained install upgrades in place and its PATH setup is left alone. It needs no `sudo`.

**Upgrading an older single-file install to v2.28.0 or later moves it.** The new release is installed into `~/liferay/ldm` (an existing `~/Liferay` is reused), and on macOS and Linux the old binary, such as `/usr/local/bin/ldm`, is replaced with a symlink to `~/liferay/ldm/bin/ldm`. Every terminal, IDE and script that ran the old path then runs the new install. If the old binary's folder is owned by root, replacing it is the one step that needs your password, asked once. With `-y`, LDM asks for nothing: it prints the exact `sudo ln -sfn ...` command and exits with code 6, the privileged-step code. If you decline, the new install still works from `~/liferay/ldm/bin/ldm`; run the printed command later to point the old path at it. On Windows, once the new install is in place, the old `ldm.exe` is replaced by an `ldm.cmd` that runs the new one, so terminals that were already open keep working. Terminals opened afterwards find the new folder first on your user PATH.

**You are also offered the move once, before any upgrade.** A release before v2.28.0 upgrades with its own code, so it installs v2.28.0 as a single file in the same place. The first time that build runs in an interactive terminal, it offers to move into `~/liferay/ldm` now. Whatever you answer, it doesn't ask again: `ldm upgrade` makes the move later, or `ldm upgrade --repair` makes it straight away. Scripts, `-y`, `--json`, the MCP server and the tray are never asked.

**Single-file builds are unsupported** (LDM-#2788). They stop being published at the end of January 2027. Every command run from one prints a one-line warning on stderr saying so and pointing to `ldm upgrade` (or `ldm upgrade --repair` when it is already the latest version). The warning is left out with `--json` or `LDM_JSON=1`, with `--quiet`, by `ldm upgrade` itself and by the MCP server and the tray, and it never goes to stdout.

A self-contained install can't be taken back below v2.28.0 with `ldm upgrade`. Download that release's single-file build by hand if you need it.

**On Windows the upgrade finishes in its own window.** A running `ldm.exe` cannot replace itself, so `ldm system upgrade` stages the new binary, exits, and a separate window swaps it in. That window says `[OK] LDM upgraded`, runs `ldm doctor --skip-project` so you can see the new version is healthy, and then closes after 60 seconds or when you press a key. It used to close the moment the swap succeeded, with `doctor` in a second window that vanished as soon as it finished (LDM-#2327). The window is drawn by the version you upgrade *from*, so this applies from the upgrade after the one that installs the fix.

If that window shows `[PYI-10120:ERROR] Failed to load Python DLL ... _MEI...\python313.dll`, the upgrade itself has still succeeded: check with `ldm version` in a new window. The old `ldm.exe` handed its own temporary folder to the new one, and the folder had already been deleted. Upgrades *from* the release containing LDM-#2411 clear that hand-over, so `doctor` runs.

**Upgrading from a pre-release.** On a pre-release build, a plain `ldm system upgrade` offers to switch back to the stable tier and defaults to *No*. With `-y` that prompt is not asked, so the default applies: LDM stays on the pre-release and says so. To take the stable release unattended, pass `--beta` (which considers stable and pre-release versions alike) or name it with `-v vX.Y.Z`. `--beta` reads GitHub's release list and also the repository's tags, resolving any newer tag directly: the list can omit a release that is already published (it did for v2.27.0-pre.11, LDM-#2590). A tag whose release is still building, a draft, or a release without your platform's binary is not offered.

**The upgraded binary is writable only by its owner.** On macOS and Linux the new binary is installed with mode 755. An upgrade through `sudo` installs it owned by root, with the same mode. Releases v2.7.6 to v2.26.8 left it writable by every local user (mode 777), so anyone with an account on the machine could replace it ([GHSA-cq82-rxm7-vw5c](https://github.com/peterrichards-lr/liferay-docker-manager/security/advisories/GHSA-cq82-rxm7-vw5c)).

An upgrade *from* one of those releases is still carried out by the old release's code, so the new binary starts out world-writable too. From the fixed release on, every `ldm` command checks its own binary, scripted and CI runs included, and reports on stderr. If you own the binary, or run as root, it removes other accounts' write access and says so once. Run as root, it also gives a binary in a root-owned folder such as `/usr/local/bin` back to root. Anything it can't fix, it reports on every run, with the command to run.

To check an install yourself, run `ls -lL "$(command -v ldm)"`. The capital L makes `ls` follow a symlink to the binary itself. A `w` in the group or other position of the mode means other accounts can change it; as the binary's owner, run `chmod 755 "$(command -v ldm)"`. If the binary is in a root-owned folder but not owned by root, also run `sudo chown root "$(command -v ldm)"`.

> [!NOTE]
> **Old builds are cleaned up**: on macOS and Linux each LDM version unpacks itself into its own `~/.shiv/ldm_<build id>/` directory (about 80 MB). On that same first run after an upgrade, LDM now removes the previous versions' directories, leaving the running one and anything that is not LDM's untouched (LDM-#2296). Before this, nothing removed them. To reclaim the space on an older install, delete every `~/.shiv/ldm_*` directory except the newest while no `ldm` command is running.
>
> From v2.28.0 the self-contained install (`~/liferay/ldm`) unpacks nothing, so its first run removes every `~/.shiv/ldm_*` directory the earlier builds left. Other applications' entries are left alone (LDM-#2714).

## `system completion` (legacy: `completion`)

Configure shell autocompletion for `ldm`. Supports **Bash**, **Zsh**, **Fish**, and **PowerShell**.

```bash
ldm system completion           # Auto-detect your shell
ldm system completion zsh       # Generate setup for Zsh specifically
ldm system completion bash      # Generate setup for Bash
ldm system completion fish      # Generate setup for Fish
ldm system completion powershell  # Generate setup for PowerShell

# Legacy flat form (still works):
ldm completion
```

**Setup Summary:**

1. Run `ldm system completion` to get the command for your shell.
2. Add the provided command to your shell profile (`.zshrc`, `.bashrc`, `config.fish`, or PowerShell's `$PROFILE`). `ldm system setup-completion` does this for you.
3. Restart your terminal.

This enables TAB completion for all commands, namespaces, subcommands, and project names.

## `system man` (legacy: `man`)

Display the comprehensive manual page for LDM. This provides an offline reference for all commands, options, and architecture details.

```bash
ldm system man

# Legacy flat form (still works):
ldm man
```

### Native Integration (`man ldm`)

To support the native system `man ldm` command, add this to your shell profile (`.zshrc` or `.bashrc`):

```bash
export MANPATH="$MANPATH:$HOME/.ldm/man"
```

## `infra renew-ssl` (legacy: `renew-ssl`)

Refresh project-specific SSL certificates immediately.

```bash
ldm infra renew-ssl           # Interactive selector
ldm infra renew-ssl demo      # Renew for 'demo' specifically
ldm infra renew-ssl --all     # Renew certificates for every project

# Legacy flat form (still works):
ldm renew-ssl demo
```

## `infra init-common` (legacy: `init-common`)

Create `~/.ldm/common`, whose files reach every project, and fill in any missing baseline files. Existing files are never overwritten, and it always writes to `~/.ldm/common`: when another `common/` folder is active (`LDM_COMMON_DIR` or a workspace `common/`), it says so and leaves that folder unchanged. See [Share configuration across projects](../../how-to/share_configuration.md).

```bash
ldm infra init-common

# Legacy flat form (still works):
ldm init-common
```

## `infra setup` / `infra down` / `infra restart` (legacy: `infra-setup`, `infra-down`, `infra-restart`)

Independently manage global infrastructure services (Traefik proxy, Search sidecar, Bridge).

```bash
ldm infra setup            # Start global services manually
ldm infra setup --search   # Also initialize the Global Search container
ldm infra setup --es7      # Force Global Search to use legacy Elasticsearch 7
ldm infra setup --ssl-port 8443 # Custom SSL port for Traefik proxy (default: 443 or LDM_SSL_PORT)
ldm infra setup --force-recreate # Force recreate proxy containers to re-apply ports
ldm infra down             # Stop and remove global services
ldm infra restart          # Reset all global services in one go
ldm infra restart --search # Restart and also initialize/restart Global Search
ldm infra restart-proxy    # Restarts only the Traefik proxy container

# Legacy flat forms (still work):
ldm infra-setup --search
ldm infra-down
ldm infra-restart
```

`infra down` and `infra restart` take the proxy and search node away from every project using them. Interactively they ask first; with `-y` they refuse (exit 3) while any LDM project is running -- naming each one with an `ldm stop` command -- and also when Docker cannot say what is running. Pass `--force` to proceed anyway (LDM-#2371).

> [!TIP]
> **Sidecar Fallback**: If the Global Search (ES8) container is not running, `ldm` will automatically default to Liferay's internal **Sidecar** search. It also cleans up global ES configurations in your project to ensure the Sidecar initializes correctly.

## `infra migrate-search` (legacy: `migrate-search`)

Migrates a project from using the internal Sidecar search to the shared **Global Search container**.

```bash
ldm infra migrate-search [project]

# Legacy flat form (still works):
ldm migrate-search [project]
```

**What it does:**

1. Verifies the project is stopped.
2. Ensures the Global Search container is running (offers to start it).
3. Deletes internal indices (`data/elasticsearch7` or `data/elasticsearch8`).
4. Re-syncs Global ES configurations from `common/`.
5. Offers to restart the project immediately.

## `system prune` (legacy: `prune`)

Identify and reclaim disk space by safely removing orphaned resources. This command scans your Docker environment for containers and global search snapshots that no longer have a matching project folder on your disk, as well as cleaning up temporary files, large asset caches, and (with `--images`) unused Docker images and build cache. If `ldm system doctor` warns you about low disk space, run this with `--all`.

```bash
ldm system prune
ldm system prune --seeds --samples   # Also clear large pre-warmed asset caches
ldm system prune --images            # Also reclaim unused Docker images and build cache
ldm system prune --all               # Run all pruning operations without asking (includes --images)
ldm system prune --clean-hosts       # Remove all LDM-tagged entries from /etc/hosts

# Legacy flat form (still works):
ldm prune --seeds --samples
```

**What it cleans.** Run without flags, `ldm system prune` removes stray LDM
helper containers -- one-shot `chown` or probe containers that hold nothing --
and **asks before every other step**. Each question defaults to No, apart from
temporary files. The flags answer some of the questions in advance:

| Step | Without flags | Answered in advance by |
| :--- | :--- | :--- |
| **Orphaned containers**: `com.liferay.ldm.managed` containers whose project folder was deleted | asks | `--all` |
| **Orphaned search snapshots** in the global vault, from deleted projects | asks | `--all` |
| **Temporary files**: residual `.*.tmp` files from interrupted sync or build operations | asks (default Yes) | `--all` |
| **Orphaned SSL certificates** in the global cert store | asks | `--all` |
| **Pre-warmed seeds**: Database + Search + OSGi state archives | asks | `--seeds`, `--all` |
| **Sample extensions**: cached sample client extensions | asks | `--samples`, `--all` |
| **Dangling Docker volumes**: anonymous volumes only, via `docker volume prune` | asks | `--all` |
| **Orphaned LDM volumes: OSGi state** -- regenerated on the next boot | asks | `--all` |
| **Orphaned LDM volumes: project DATA** -- a deleted project's database | asks, separately, **every time** | nothing: `--all` still asks, and `-y` skips them |
| **Docker images and build cache**: `docker image prune -af` and `docker builder prune -af`, usually the biggest reclaimable consumer | asks | `--images`, `--all` |
| **LDM hosts entries** in `/etc/hosts` (needs sudo, or a UAC prompt on Windows and WSL; reclaims no disk space) | not run | `--clean-hosts`, `--all` -- and it still asks |
| **Legacy LDM volumes**: unlabelled volumes from before LDM labelled them, matched by name | not run | `--legacy-volumes` -- and it always asks |

Expect a question about permanently deleting **DATA** volumes whenever a
project's folder was removed without `ldm rm`: its database volume is left
behind and is now orphaned. Answer No if you may still want that project. A
DATA volume is never removed without an interactive Yes (LDM-#1267).

**On a remote target** (`--node`, or a default set with `ldm target use`),
"orphaned" can only mean "not registered on *this* machine", and on a shared
node that includes every project started from another machine. So against a
remote target `ldm system prune` skips the orphaned-container,
orphaned-search-snapshot and stray helper-container sweeps entirely, saying
so -- a helper another user is about to start looks exactly like a stray, and
removing it would break their operation mid-flight. `--all` no longer
answers the OSGi-state volume question -- it still asks interactively, and `-y`
skips it. Image and build-cache pruning (`--images`) work on a node exactly as
they do locally, so `ldm -y system prune --images --node <target>` is safe on
a shared node (LDM-#2459).

Legacy volumes are matched by name pattern rather than by the owning-project
label that Docker only applies at creation, which is weaker evidence of
ownership. So every candidate is listed and grouped by project, volumes of a
registered project are excluded, and `--all` does not cover the step.

## `clear-cache`

Clears the local Docker Hub tag cache. LDM caches Liferay tags for 24 hours to improve performance; use this command to force a fresh fetch from the registry.

```bash
ldm clear-cache
```

## `system relocate`

Safely move your LDM global configuration, Docker volumes, and cached assets to an external drive (e.g., an external SSD). This is highly recommended for macOS users to save internal disk space and bypass filesystem locking issues.

```bash
ldm system relocate /Volumes/SanDisk
```

## `system init-ci` (legacy: `init-ci`)

Write a GitHub Actions workflow to `.github/workflows/` that builds the
checked-out workspace and packages it as an `.ldmp`. The workflow links the
workspace with `ldm link . --no-monitor --build --non-interactive`, waits with
`--wait-for-deployables`, runs your setup and verify steps, packages, and then
runs `ldm down` even if an earlier step failed. A `project` argument, when
given, is passed to every `ldm` command in the workflow. The step-by-step
guide is in [Workspace Import](../../how-to/workspace_import.md).

- **`--repo`**: GitHub `owner/repo` for the package metadata. Detected from the `origin` remote when omitted.
- **`--trigger`**: `release` (default), `tag`, `push` or `manual`.
- **`--workflow-name`**: File name to write (default: `ldm-package-release.yml`).
- **`--setup-step`** `CMD`: A command to run once Liferay and the deployables are up. Repeatable; the commands run in the order given, one workflow step each, and a non-zero exit fails the job.
- **`--verify-step`** `CMD`: A command to run after every setup step. Repeatable, in order. The package is built only if every verify step exits `0`.
- **`--stateless`**: Package with `ldm package --stateless`: the project's assets only, with no database or OSGi state, deployed onto a vanilla instance on import. The workflow never boots Liferay: it links with `ldm link . --no-monitor --build --no-run --non-interactive`, runs your setup and verify steps, and packages. There is no wait and no `ldm down`, and no licence is needed. A boot would let Liferay's auto-deploy consume `deploy/`, which the package then could not carry. Setup and verify steps therefore run against the files, not a running portal. See [Stateful and stateless packages](core.md#stateful-and-stateless-packages).

```bash
ldm system init-ci --trigger tag \
    --setup-step "setup/rebuild.sh" \
    --verify-step "setup/step7-verify.sh"
```

The workflow pins the LDM version that generated it, installing that
version's `ldm-linux` release binary after checking it against the release's
`checksums.txt`. To upgrade, run
`init-ci` again from the newer LDM with the same `--setup-step` and
`--verify-step` flags.

## `share token`

Show which source `ldm share` takes the tunnel token from, or clear the copies
LDM stored. It never prints the token itself.

```bash
# Name the source in use: LFT_CLIENT_TOKEN, ~/.lfr-tunnel/token, the OS keyring or ~/.ldmrc
ldm share token

# Remove LDM's stored copies: the OS keyring entry and lfr_tunnel_token in ~/.ldmrc
ldm share token --reset
```

`--reset` leaves `~/.lfr-tunnel/token` alone: it belongs to the client, and
`lfr-tunnel login` replaces it. See
[Authentication for Liferay Tunnel](../../how-to/sharing_tunnels.md#authentication-for-liferay-tunnel-lfr-tunnel)
for the order LDM reads the sources in (LDM-#2705).

## `config` (get / set / remove)

View or set generic custom environment variables inside a project's metadata. The `config` command now has explicit subcommands for clarity, while the legacy positional form is still supported.

```bash
# New namespaced form:
ldm config get MY_VAR           # Get a project-level variable
ldm config set MY_VAR "value"   # Set a project-level variable
ldm config remove MY_VAR        # Remove a variable

# Legacy positional form (still works):
ldm config MY_VAR "value"       # Detected as 'set'
ldm config MY_VAR --remove      # Detected as 'remove'
```

### Credential-shaped values are hidden (`--reveal`)

Values whose **key name** looks like a credential -- anything containing
`password`, `secret`, `token`, `credential` or `private`, or a whole word of
`key`, `pat`, `auth` or `pass` -- are not printed.

```bash
ldm config                      # gemini_api_key = [REDACTED]
ldm config gemini_api_key       # refuses, exits non-zero
ldm config gemini_api_key --reveal   # prints the value
```

The listing masks them. Reading one by name refuses and **exits non-zero**
rather than printing nothing, so a script writing
`TOKEN=$(ldm config gemini_api_key)` fails at that line instead of silently
binding an empty string.

`--reveal` is the opt-in, matching `ldm info --credentials --password-only`.
The value goes to your terminal history and scrollback, and to anything
capturing the session, so prefer reading `~/.ldmrc` directly when you only need
to confirm a value is present.

Key names are always shown; only values are hidden. The match errs toward
hiding -- `tombstone_keep_credentials` is a boolean and is masked anyway,
because showing a secret is worse than hiding a flag (LDM-#1970).

## `config defaults` (legacy: `defaults`)

View or manage LDM's Cascading Configuration Defaults. This system resolves settings (like the default DB type, search mode, or host name) using a hierarchy: Convention -> Global -> User -> Project.

```bash
# View the resolved configuration tree and their sources
ldm config defaults

# Set a custom default just for your local user (~/.ldmrc)
ldm config defaults db_type mysql

# Remove a local user default to fall back to the convention
ldm config defaults --remove db_type

# Set a system-wide global default (requires permissions, writes to /etc/ldmrc)
sudo ldm config defaults port 9090 --global

# Let common/ always replace a project's edited copy of a shared .config
# (protect | warn | overwrite; default protect)
ldm config defaults common_config_policy overwrite

# Return every customised default to convention ("get me back to stock")
ldm config defaults --reset-all

# ...without the confirmation prompt, for automation
ldm -y config defaults --reset-all

# ...at the global level instead (/etc/ldmrc)
sudo ldm config defaults --reset-all --global

# Legacy flat form (still works):
ldm defaults db_type mysql
```

`common_config_policy` decides what the `common/` sync does to a project's
edited copy of a shared `.config` or `.cfg`. One project overrides it with
[`ldm config common-config-policy`](core.md#config-common-config-policy). See
[Overriding a shared file in one project](../configuration.md#overriding-a-shared-file-in-one-project).

## `config revert`

Returns a **named or current project** to the configuration defaults. Where
`ldm config defaults --reset-all` affects projects you have not created yet,
this one affects a project that already exists.

```bash
# Revert the project in the current folder
ldm config revert

# ...or a named one
ldm config revert my-project

# Without the confirmation prompt, for automation
ldm -y config revert my-project

# Revert a state-bearing key as well (see below)
ldm config revert my-project --force-key host_name

# Revert everything, including every state-bearing key
ldm config revert my-project --force
```

### What it touches

**LDM-controlled configuration only** — the settings LDM resolves for a
project. A project's metadata also holds container names, its UUID,
credentials and run history; none of that is configuration and none of it is
touched. Nothing you have changed inside Liferay itself is touched either.

Values return to the **resolved** default (convention, then any global default,
then any user default) — not raw convention. A deliberate global default is
what a project with no opinion of its own is supposed to get.

### What it refuses, and why

Five settings are not reverted by default, because the value is not the whole
of the decision — each has already had an effect outside LDM, and changing the
value back does not reverse it:

| Setting | Why |
| :--- | :--- |
| `host_name` | written into Liferay's virtualhost table; the running site would still answer on the old name |
| `db_type` | the data lives in that engine's volume, and another engine cannot read it |
| `database_mode` | the data lives in the container and volume that mode created |
| `search_mode` | the indices live where that mode put them, and reindexing is costly |
| `tag` | the database has been upgraded to that version, and Liferay does not support downgrades |

`--force-key <key>` reverts one of them; `--force` reverts all of them. Either
way **LDM changes the setting only** — it does not migrate data, move
containers, or rewrite virtualhosts. Untangling those consequences is yours.

Exit code `5` when nothing differs from the defaults: nothing failed, and
nothing needed to change.

> [!NOTE]
> Changing a project's configuration does not change a running container.
> Run `ldm run <project>` afterwards for the new values to take effect.

### Resetting everything (`--reset-all`)

`--remove` clears one key. `--reset-all` clears them all, which previously
meant 23 separate invocations or hand-editing `~/.ldmrc`.

It lists what will change before it changes anything, showing each current
value and the convention it returns to, and asks for confirmation (declined by
default). `-y` skips the prompt.

Two boundaries are worth knowing:

- **Only the keys the defaults system owns are touched.** `ldm config set`
  writes other keys into the same file; those are left alone.
- **It affects NEW projects only.** A project that has already run froze its
  settings into its own `meta`, and clearing a default here does not reach it.
  Reverting an existing project is a separate concern -- not every key can be
  safely reverted once a project exists, because some have external
  consequences (a `host_name` written into Liferay's virtualhost table, data
  living in a particular engine's volume).

Exit code `5` when nothing was customised: nothing failed, and nothing needed
to change.

---

## Backward Compatibility Reference

All legacy flat-form commands are automatically translated to their namespaced equivalents by the `preprocess_args` layer. Both forms are valid and permanent:

| Legacy Command | New Canonical Form |
| :--- | :--- |
| `ldm init-from` | `ldm link` |
| `ldm prune` | `ldm system prune` |
| `ldm doctor` | `ldm system doctor` |
| `ldm upgrade` | `ldm system upgrade` |
| `ldm completion` | `ldm system completion` |
| `ldm man` | `ldm system man` |
| `ldm fix-hosts` | `ldm system fix-hosts` |
| `ldm dev-setup` | `ldm system dev-setup` |
| `ldm infra-setup` | `ldm infra setup` |
| `ldm infra-down` | `ldm infra down` |
| `ldm infra-restart` | `ldm infra restart` |
| `ldm init-common` | `ldm infra init-common` |
| `ldm renew-ssl` | `ldm infra renew-ssl` |
| `ldm migrate-search` | `ldm infra migrate-search` |
| `ldm cloud-fetch` | `ldm cloud fetch` |
| `ldm env` | `ldm config env` |
| `ldm feature` | `ldm config feature` |
| `ldm log-level` | `ldm config log-level` |
| `ldm edit` | `ldm config edit` |
| `ldm defaults` | `ldm config defaults` |
| `ldm init-from` | `ldm link` |
| `ldm start` | `ldm db start` |

---

## All CLI Options Reference

The following is a comprehensive index of all registered CLI option flags and their descriptions:

- **`--archetype`**: Apply an Extensible Stack Archetype (e.g. 'keycloak-sso', 'clustered')
- **`--ascii`**: Enable ASCII-safe output translation.
- **`--auto-install-lfr-tunnel`** *(deprecated)*: LDM no longer downloads a
  client. The flag still parses and still means "do not prompt", so it
  continues to work with a `lfr_tunnel_install_cmd` configured in `~/.ldmrc`;
  without one it warns and explains how to install the client.

LDM resolves an existing `lfr-tunnel` client rather than installing one, in
this order:

1. `LDM_LFR_TUNNEL_BIN`
2. `lfr_tunnel_bin` in `~/.ldmrc`
3. anywhere on `PATH`
4. `~/liferay/lfr-tunnel/lfr-tunnel` -- the location endpoint protection is
   configured to allow (`lfr-tunnel.exe` on Windows)
5. `~/.ldm/bin/lfr-tunnel` -- where LDM used to install its own copy. Still
   resolved so existing setups keep working, but never written to again.

Every candidate is resolved to its real path (symlinks included) before it is
probed or executed, so a legacy `~/.ldm/bin/lfr-tunnel` that is itself a
symlink to the whitelisted location is invoked by that resolved, whitelisted
path -- not by the unresolved, non-whitelisted symlink.

If no client is found, LDM explains how to install one and points at the
containerised `lfr-tunnel-docker` provider, which needs no host binary.

- **`--background`**: Run dashboard in background.
- **`--backup-dir`**: Directory path to backup archives.
- **`--benchmark`**: Display performance benchmark on execution. On a command that boots Liferay this also prints a startup phase breakdown -- see [Where a single slow boot spent its time](../tuning.md#where-a-single-slow-boot-spent-its-time).
- **`--build-info`**: Inject build metadata into the source.
- **`--bump`**: Increment the version logically.
- **`--clone-only`**: Force cloning the Git repository instead of downloading the LDM package (.ldmp).
- **`--clear-lock`** ![Added in v2.15.17](https://img.shields.io/badge/Added%20in-v2.15.17-blue): Clear the stale concurrency project lock for the specified project and exit.
- **`--container`**: Show detailed Docker container diagnostic checks.
- **`--docker`**: Show detailed Docker diagnostic checks.
- **`--domain`**: For `share start`, a tunnel base domain (e.g. lfr-demo.online, lfr-demo.se), a host on one (`peters.lfr-demo.se`), `default` for the standard gateway, or a custom domain registered to you in the Liferay Tunnel portal. A custom domain is the whole public hostname, is requested for this project only (native `lfr-tunnel` provider, client v1.52.12 or later) and is remembered for it -- see [Custom domains](../../how-to/sharing_tunnels.md#custom-domains).
- **`--download`**: Force downloading of dependencies.
- **`--dry-run`**: Preview execution without mutations.
- **`--files-only`**: Extract or backup files/folders only.
- **`--force-boot`**: Restart the container immediately to apply the scheduled reindex, without prompting.
- **`--force-downgrade`**: Force a version downgrade (bypassing safety validations).
- **`--grep`**: Grep search pattern for filtering log lines.
- **`--grep-i`**: Case-insensitive grep search.
- **`--grep-v`**: Inverted grep search (select non-matching lines).
- **`--hydrate-from`**: Automatically hydrate data from a Liferay Cloud environment.
- **`--image`**: Custom Docker image to use for the sharing tunnel sidecar.
- **`--index`**: Force indexing check.
- **`--inspector`**: Expose the lfr-tunnel local inspector dashboard on port 4040.
- **`--keep-config`**: Retain global config file ~/.ldmrc.
- **`--keep-last`**: Keep only the specified number of most recent snapshots.
- **`--latest`**: Restore the most recent snapshot.
- **`--leave-running`** ![Added in v2.11.34](https://img.shields.io/badge/Added%20in-v2.11.34-blue): Keep the running project active and abort the import if it is currently running.
- **`--legacy-volumes`**: Also offer LDM volumes created before ownership labelling existed. Always interactive, never covered by `--all`.
- **`--list-backups`**: List backups in project work-folders.
- **`--list-envs`**: List all cloud environments.
- **`--logs`**: Stream container logs.
- **`--name`**: Specify target name.
- **`--no-color`**: Disable ANSI color codes in output.
- **`--no-env-sync`**: Skip syncing environment variables from Liferay Cloud.
- **`--no-home-warn`**: Suppress warning when running LDM from the root of the user's home directory.
- **`--tunnel-managed-cors`**: Skip local CORS patching and defer entirely to the tunnel gateway's dynamic header injection.
- **`--no-move`**: Skip moving existing data (just create symlinks).
- **`--no-restart`**: Do not automatically stop and restart the containers.
- **`--no-run`**: Update the metadata without automatically restarting the stack.
- **`--no-unicode`**: Disable Unicode characters in output and force ASCII safe-replacements.
- **`--older-than`**: Delete snapshots older than the specified number of days.

## `tray`

Launch the cross-platform LDM System Tray GUI application to monitor runtime container health, view active URLs, and launch/stop instances.

```bash
ldm tray                        # Launch System Tray GUI
ldm tray --autostart            # Install launch-on-login autostart
ldm tray --uninstall-autostart  # Remove launch-on-login autostart
```

---

## Global and Subcommand Flags Reference

- **`--all`**: Apply command across all managed projects.
- **`--allow-default-credentials`** (`share start`, and `run`, `start`, `import`, `quickstart` with `--share`): Share even though the instance still accepts the default admin login (`test@liferay.com`). Without it LDM asks first, and refuses under `-y`. See [Sharing & Tunnels](../../how-to/sharing_tunnels.md#default-admin-credentials). ![Added in v2.27.0](https://img.shields.io/badge/Added%20in-v2.27.0-blue)
- **`--autostart`** / **`--install-autostart`**: Install System Tray application to launch automatically on user login.
- **`--bundle`**: Generate a sanitized zip bundle of logs and config.
- **`--credentials`**: Print admin or service credentials.
- **`--cpu-idle-checks`**: Number of consecutive checks required to verify Liferay is idle (default: 3). ![Added in v2.15.26](https://img.shields.io/badge/Added%20in-v2.15.26-blue)
- **`--cpu-idle-threshold`**: CPU percentage threshold below which Liferay is considered idle (default: 15.0). ![Added in v2.15.26](https://img.shields.io/badge/Added%20in-v2.15.26-blue)
- **`--detailed`**: Show detailed diagnostic information.
- **`--domain`**: Specify target domain for diagnostics or routing.
- **`--download`**: Download asset or seed.
- **`--dry-run`**: Print actions without executing them.
- **`--fix`**: Automatically apply recommended fixes.
- **`--fix-hosts`**: Add missing domains to `/etc/hosts`.
- **`--force`**: Force operation without prompting.
- **`--format`**: Specify output format (`json`, `table`, `csv`).
- **`--fragment-patch-timeout`** (`wait`): Per-loop seconds to poll the headless-admin-site API for OSGi/Site Initializer readiness before patching fragment overrides (default: 300, or 900 when auto-detected on an external drive). Runs after — and additive to — `wait`'s own `--timeout`; also overridable via `LDM_FRAGMENT_PATCH_TIMEOUT`. ![Added in v2.15.27](https://img.shields.io/badge/Added%20in-v2.15.27-blue)
- **`--global`**: Apply setting globally.
- **`--help`**: Display CLI help menu.
- **`--json`** (`info`, `system doctor`, `share status`, `status`, `list`): Print a stable JSON object instead of formatted output. Schemas: [Machine-Readable Output](../json_output.md). ![Added in v2.27.0](https://img.shields.io/badge/Added%20in-v2.27.0-blue)
- **`--meta`** (`info`, with `--json`): Add the project's raw metadata, secrets omitted, as a `meta` object. Not part of the stable schema. ![Added in v2.28.2](https://img.shields.io/badge/Added%20in-v2.28.2-blue)
- **`--index`** / **`-i`**: Select project by 1-based index from list. ![Added in v2.15.22](https://img.shields.io/badge/Added%20in-v2.15.22-blue)
- **`--leave-running`**: Leave workspace containers running after operation.
- **`--list`**: List items or URLs.
- **`--no-ssl`**: Bypass local SSL/mkcert generation and use HTTP.
- **`--non-interactive`**: Run in non-interactive mode.
- **`--output`**: Directory path to save generated output.
- **`--overwrite-registry`**: Automatically overwrite existing project registry entries.
- **`--ports`**: Comma-separated ports to expose. `share start` defaults to the project's own port.
- **`--print`**: Output current version string only.
- **`--project`**: Show detailed Project diagnostic checks.
- **`--project-id`**: Specific project ID to target.
- **`--default`**: Set target compute node as active global default.
- **`--force-recreate`**: Force recreation of Docker containers.
- **`--host`**: Host IP address or SSH connection string for target compute node.
- **`--key`**: Path to SSH key identity file for target compute node.
- **`--promote`**: Promote current pre-release to stable.
- **`--provider`**: Tunnel provider (defaults to lfr-tunnel).
- **`--quiet`**: Quiet mode (suppress info logs).
- **`--reboot`**: Force container reboot instead of runtime reindexing.
- **`--reindex`**: Force full search reindex on startup.
- **`--reset`** (`share token`): Remove the tunnel token LDM stored in the OS keyring and `~/.ldmrc`; `~/.lfr-tunnel/token` is left for `lfr-tunnel login`. See [`share token`](#share-token).
- **`--restore`**: Restore project backup/snapshot.
- **`--service`**: Specify container service.
- **`--set`**: Directly set version string.
- **`--share-domain`**: As `share start --domain`, for `run` and `start` with `--share`.
- **`--share-image`**: Custom Docker image for sharing sidecar.
- **`--share-inspector`**: Expose local inspector dashboard on port 4040.
- **`--share-provider`**: Sharing provider to use.
- **`--status`**: Check status without performing upgrade.
- **`--stop-running`**: Automatically stop running project.
- **`--subdomain`**: Custom subdomain prefix.
- **`--sync-env`**: Sync configuration env vars.
- **`--system`**: Show detailed system diagnostic checks.
- **`--tail`**: Number of lines to show from end of logs.
- **`--timestamps`**: Show timestamps.
- **`--token`**: CSRF/Authentication token for dashboard mutations.
- **`--trigger`**: Event trigger for workflow.
- **`--tui`**: Launch interactive terminal configuration menu.
- **`--uninstall-autostart`**: Remove System Tray launch-on-login autostart.
- **`--up`**: Automatically start project after reseeding.
- **`--url`**: Remote packages download URL; for `share start`, the public tunnel URL to claim (shorthand for `--subdomain` plus `--domain`).
- **`--user`**: SSH user name for target compute node connection.
- **`--version`**: Target specific version of LDM.
- **`--wait-for-bundles`**: Comma-separated list of expected OSGi bundle symbolic names.
- **`--wait-for-deployables`**: Scan workspace for JARs/YAMLs and block until deployed.
- **`--stream-status`**: Stream Liferay startup milestones to stdout in real-time.
- **`--stream-logs`**: Stream raw Docker container logs to stdout in real-time.
- **`--workflow-name`**: Name of workflow file.
- **`-V`**: Show LDM version.
- **`-q`**: Quiet mode.

## `target` (Multi-Node Compute Node Management)

Manage local and remote compute target nodes for multi-node execution, live workload migration, and remote container orchestration:

```bash
ldm target add win-wsl --host 192.168.1.50 --user developer --key ~/.ssh/id_rsa --default
ldm target ls
ldm target use win-wsl
ldm target status win-wsl
ldm target set win-wsl
ldm target migrate local win-wsl
ldm target rm win-wsl
```

### `target add` adds **or updates** -- omitted flags are kept

Running `target add` against a name that already exists **merges** onto the
stored node: any flag you do not pass keeps its stored value (LDM-#1797).

```bash
ldm target add node-a --user ec2-user     # host, key, MAC pin and default kept
```

It used to replace the node wholesale, so the obvious repair for a wrong SSH
user reported *"registered successfully"* and silently erased the node's
`--mac-address`, producing the activation failure described below.

Clearing a value is still possible -- an absent flag and a flag passed with an
empty value are different inputs:

```bash
ldm target add node-a --mac-address ""    # removes the pin
ldm target add node-a --user ""           # removes the SSH user
```

`--default` is the exception: a `store_true` flag has no empty spelling, so
`target add` can only set it. Use `ldm target use <name>` to move the default.

An update reports what it changed and what it kept:

```text
✅  Target node 'node-a' (203.0.113.10) updated.
ℹ  Changed SSH user: ldm-automation -> ec2-user
ℹ  Docker context 'node-a' rebuilt to dial ssh://ec2-user@203.0.113.10.
ℹ  Kept host 203.0.113.10, MAC pin 06:ff:c5:f9:cf:a5 (not passed).
```

An update that moves nothing reports `stored settings unchanged` rather than a
bare success -- and still names the Docker context it rebuilt, since a remote
`target add` always rebuilds one.

### A node's disk (`target status` and remote runs)

`target status` shows a **DISK FREE** column: the space left on the node's
Docker filesystem, measured the same way `ldm doctor` measures it -- from a
throwaway container's view of `/`, so it reports the engine's disk rather than
this machine's. Below 3GB it is marked `(LOW)`. A `-` means the node was
offline or the probe did not answer within 20 seconds (LDM-#2145).

Before a run on a remote target, `ldm run` takes the same measurement and
**warns** when the node is below 3GB, with a hint to reclaim images and build
cache via `ldm prune --node <name> --images`. It never refuses: a node may be
shared, and stopping one project's run over another's usage is its own hazard.
A probe that fails or takes longer than 30 seconds is skipped silently, and
`--dry-run` does not probe at all.

A nearly full node rarely fails as "disk full". The case behind this check was
a BuildKit `yarn install` that intermittently errored or hung on a node with
98MB free; nothing on the node had ever been pruned.

### `--mac-address` (licence activation on remote nodes)

Liferay's licence binds to a MAC address. On a remote node the container takes
a bridge-assigned address, validation fails, and the portal serves the **DXP
Activation page** instead of the Sign In form -- with a healthy container and
`License registered` in the log, so nothing looks wrong.

```bash
ldm target add node-a --host 10.0.0.9 --user ec2-user \
  --mac-address 06:d0:95:e5:26:a7
```

Use the node's own primary NIC address (the one the licence allows). LDM does
not infer it: a node typically shows `ens5` beside `docker0` and `br-*`, all
plausible and only one licensed, and a wrong value produces the failure above.
Re-run `ldm target add` with the same name to change it -- and see above: the
re-run keeps every other setting you do not pass.

`target add` reads the node's interfaces over SSH and **warns** when the value
you gave matches none of them, naming each one so you can pick the right one:

```text
⚠️  MAC 02:42:de:ad:be:ef matches none of 'node-a's interfaces
    (docker0 02:42:11:22:33:44, ens5 06:1a:2b:3c:4d:5e).
```

It warns rather than refuses, and records the value as given: Liferay validates
the *container's* MAC against the licence and does not care what the host's
interfaces are, so a licence bound to a MAC that is not a current NIC is
legitimate, if unusual. A node that cannot be reached says nothing at all --
unable to ask is not the same as wrong (LDM-#1780).

The check is one SSH round trip, and `target add` announces it because
registering a node that is currently stopped is legitimate and pays the full
connect timeout there -- measured 6s to 16s against an unroutable host:

```text
ℹ  Checking 'node-a's interfaces for the pinned MAC (up to 10s if the node is
   unreachable)...
```

No `--mac-address`, no round trip and no line.

LDM re-reads the MAC from the running container and **refuses** when it does
not match, because writing the value into the compose file is a request rather
than a guarantee. The MAC can only be set at container creation, so a changed
value requires a recreate.

See `docs/explanation/remote-node-architecture.md` for the measurement and the
bridge-only safety caveat.

### `target migrate`

Migrate a running project workload live between target compute nodes with zero manual data loss:

```bash
ldm target migrate local win-wsl
ldm target migrate win-wsl node-a
```

*(Performs pre-flight target probe -> creates live snapshot on source -> stops source stack -> syncs workspace via `rsync` -> reassigns project target metadata -> starts workload on destination node).*

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-23* | *Last Reviewed: 2026-12-23*
