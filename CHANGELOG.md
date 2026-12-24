# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [v2.28.2-pre.4] - 2026-12-24

The `ldm` program is unchanged from pre.3. This pre-release republishes the verification bundle with three fixes to the verification scripts.

### Fixed

- **Verification: the `ldm info --json --meta` check no longer fails on every platform** (LDM-#2802). It required a creation record on the suite's test project, whose settings the suite writes by hand, so LDM correctly recorded none. The creation record is now checked on a project LDM creates.
- **Verification: the bring-up timeout check clears its own leftovers first** (LDM-#2800). Volumes left by an interrupted earlier run made LDM rightly refuse the new test project.
- **Verification: removing the remote-node check's Docker context retries with `-f`, and says why if it still fails** (LDM-#2803).

## [v2.28.2-pre.3] - 2026-12-24

### Fixed

- **`ldm upgrade` run from PowerShell 7 now also gets past unpacking** (LDM-#2797). pre.2 verified the download and then failed with "Cannot find an overload for ExtractToDirectory and the argument count: 3", because Windows PowerShell 5.1 picked up PowerShell 7's `Expand-Archive`. The installer now unpacks the download without it.

## [v2.28.2-pre.2] - 2026-12-24

### Fixed

- **`ldm upgrade` run from PowerShell 7 no longer fails with "Get-FileHash is not recognized"** (LDM-#2797). The updater runs in Windows PowerShell 5.1 and inherited PowerShell 7's module path, so it loaded PowerShell 7's modules, which 5.1 cannot use. The updater now starts with that module path removed, and the installer computes the download checksum without `Get-FileHash`. A download whose checksum does not match is still refused.

## [v2.28.2-pre.1] - 2026-12-23

### Added

- **`ldm info --json --meta`** (LDM-#2780). Adds the project's meta as a `meta` object, documented as unstable. Credentials, `custom_env` and any key naming a password, secret, token or key are left out. `--meta` without `--json` exits 1.
- **Projects record where they came from and who last started them** (LDM-#2778, LDM-#2779).
  - A new project records `created_at`, `created_by`, `created_on`, `created_via` and `created_from` once, on every way of creating one, and never overwrites them.
  - A successful start records `last_started_at` and `last_started_by`. The old `last_run` field is retired.
  - When an AI coding agent ran the command, an optional hint records it. It is never used to decide anything.
  - None of these fields go into a package or the debug bundle.

### Changed

- **Install and upgrade downloads stay inside the install folder** (LDM-#2787). The installers and `ldm upgrade` now download and unpack in `~/liferay/ldm/.staging/` (`%USERPROFILE%\liferay\ldm\.staging\` on Windows), never in `/tmp` or `%TEMP%`, where endpoint protection may quarantine files before they are installed. The new install is still complete before the old one is removed, and the old one is restored on failure.
- **Single-file downloads are unsupported** (LDM-#2788). The single-file builds (`ldm-linux`, `ldm-macos-*`, `ldm-windows.exe`) print a warning on each run and stop being published at the end of January 2027. Run `ldm upgrade` to move to the installed build (`ldm upgrade --repair` if you are already on the latest version). The install docs and release notes now lead with the installer.

### Fixed

- **Removing a project no longer removes another project whose name starts the same way** (LDM-#2777). `ldm rm demo` removed `demo-staging`'s containers, and with `--delete` its volumes and database, because teardown matched leftovers by name prefix. LDM now decides what belongs to a project from its labels and exact names. An unlabelled volume merely named like the project needs its own answer, default No, and is left in place under `-y`.
- **`ldm run -q` no longer crashes before the readiness wait** (LDM-#2749).
- **A payment integration's OAuth application gets the client extension's container address** (LDM-#2745), so Liferay can reach it, instead of the public host, which inside the container resolves to Liferay itself.
- **SSL projects: redirects go to `https://`** (LDM-#2753). Tomcat now honours the proxy's `X-Forwarded-Proto` header through a managed `context.xml.default`. A file of your own there is never overwritten, and LDM removes its copy when SSL is turned off.
- **Shared search gets a usable clause limit** (LDM-#2734). Elasticsearch ignored the `processors` and `max_clause_count` settings, so searches by users who are not administrators could fail. The search thread pool is set instead, giving a limit of 8192 at the default heap. An existing `liferay-search-global` is recreated with the new settings, keeping its data, only when no project is running.
- **`ldm snapshot` of a stopped shared-search project includes the search index** (LDM-#2744). It starts shared search for the snapshot and stops it again, or fails with exit 3 instead of silently leaving the index out.

## [v2.28.1] - 2026-12-23

Client extensions now follow their zip and routes, LDM leaves your own `portal-ext.properties` settings alone, and a seeded project keeps its OSGi state. Verified on six platforms: macOS with OrbStack and with Colima, Fedora, and Windows with WSL2, PowerShell 7 and PowerShell 5.1. The pre-release entries below give the detail.

### Added

- **`ldm restart --apply [project]`** (LDM-#2731). Regenerates the configuration and recreates the containers, without waiting for readiness.
- **A client extension's container follows its zip and routes** (LDM-#2743). `ldm deploy <zip>`, `ldm run`, `ldm monitor` and `ldm wait` restart or recreate only the extension that changed, or one that started before Liferay published its routes. Liferay, the database, search and the other extensions are left alone.

### Changed

- **LDM leaves the user section of `portal-ext.properties` alone** (LDM-#2730). Everything below the accelerators' synced-configs marker, or LDM's own user-section marker, is kept byte for byte, and a key set there is never overwritten.

### Fixed

- **Client extensions reach Liferay on an HTTP project** (LDM-#2747). They are pointed at Liferay's container instead of `localhost:8080`.
- **A seeded project keeps its seed's OSGi state** (LDM-#2764). The state was being discarded on Docker's classic image store, and whenever the local `liferay/dxp:latest` was a different build from the project's tag, adding 4 to 5 minutes to the first start. The restore message no longer claims the OSGi state was restored when it was discarded.
- **The installers give no PATH advice when `ldm` on PATH already runs the new install.**
- **A killed or unfinished verification run is reported as a failure** (LDM-#2761), not as a pass.

## [v2.28.1-pre.3] - 2026-12-22

### Fixed

- **A new project keeps its seed's OSGi state** (LDM-#2764). The seed is restored before the project's metadata is written, so LDM compared the seed's OSGi state with the local `liferay/dxp:latest` image instead of the project's tag. Unless `latest` happened to be the same build, the state was discarded and Liferay rebuilt it, adding about 5 minutes to the first start. The pre.1 fix (comparing registry digests) was needed but not enough on its own.
- **The seed restore message tells the truth.** It said "including OSGi state" even when the state had just been discarded. It now says the database was restored and Liferay rebuilds the OSGi state on first start.

## [v2.28.1-pre.2] - 2026-12-22

Same LDM as pre.1; only the verification scripts changed.

### Fixed

- **A killed or unfinished verification run is reported as a failure** (LDM-#2761). `verify_e2e_refactor.sh` stopped during preparation wrote a `-pass` report although no check had run. A run now passes only if it reaches its last line, `HUP`, `INT` and `TERM` exit 129, 130 and 143, and the script's exit status matches the report. The run's cleanup also no longer stops at the first failing command. `verify_e2e_refactor.ps1` already behaved this way.

## [v2.28.1-pre.1] - 2026-12-21

### Added

- **`ldm restart --apply [project]`** (LDM-#2731). Regenerates the configuration (`common/` sync, `portal-ext.properties`, the compose file) and recreates the containers, without waiting for readiness. It refuses `--all`, a service name, and a folder that isn't an existing project.
- **A client extension's container follows its zip and routes** (LDM-#2743). `ldm deploy <zip>`, `ldm run` and `ldm monitor` restart or recreate only the extension whose zip or routes changed; Liferay, the database, search and other extensions are left alone.
  - A redeployed extension is recreated only once Liferay has re-published its routes, and an extension that crashed is rebuilt while Liferay is up.
  - `ldm wait` restarts an extension that started before Liferay published its routes, so it picks up its OAuth2 credentials.

### Changed

- **LDM leaves the user section of `portal-ext.properties` alone** (LDM-#2730). Everything from the accelerators' `# >>> synced from Liferay Workspace configs/ ... <<<` line, or LDM's own `# >>> ldm: user section ... <<<` line, is kept byte for byte, and a key set there is never written by LDM. LDM warns when it set a different `web.server.*` value for sharing or SSL.

### Fixed

- **Client extensions reach Liferay on an HTTP project** (LDM-#2747). Extensions are pointed at Liferay's container (`<container>:8080`) instead of `localhost:8080`, which resolved to the Docker host, and the container name is accepted as a valid host.
- **A seed's OSGi state is used on Docker's classic image store** (LDM-#2764). On the classic (overlay2) store the image ID is a different hash from the registry digest a seed records, so every seed's OSGi state was discarded and Liferay rebuilt it, about 4 minutes on each new project.
- **The installers give no PATH advice when `ldm` on PATH already runs the new install**, for example through the link `ldm upgrade` leaves at an older install's path.

## [v2.28.0] - 2026-12-18

LDM is now a self-contained install in a folder you own, and it no longer needs sudo to install or upgrade. Verified on six platforms: macOS with OrbStack and with Colima, Fedora, and Windows with WSL2, PowerShell 7 and PowerShell 5.1. The pre-release entries below give the detail.

### Added

- **Self-contained builds** (LDM-#2714, #2537). Each release publishes an archive for each platform: macOS arm64 and x86_64, Linux x86_64 and aarch64, and Windows.
  - On macOS and Linux the archive is one `ldm/` folder holding LDM and its own bundled Python 3.13. Nothing is unpacked to `~/.shiv`, and the system Python is not used.
  - On Windows it is a folder build, so nothing is unpacked to `%TEMP%` on each run.
  - Linux builds need glibc; Alpine (musl) is not supported.
  - The single-file assets are still published.
- **Installers that need no sudo** (LDM-#2511). `install.sh` and `install.ps1` verify the archive against `checksums.txt` and install it into `~/liferay/ldm`, reusing an existing `~/Liferay`. They replace any previous install atomically.
- **A single-file install is offered the move to `~/liferay/ldm` once** (LDM-#2510).

### Changed

- **`ldm upgrade` installs v2.28.0 and later with that release's own installer** (LDM-#2510). A single-file install is moved into `~/liferay/ldm`.
  - On macOS and Linux, the old path becomes a link to the new install. That costs at most one password prompt, and later upgrades need none.
  - On Windows, an `ldm.cmd` is left where the old `ldm.exe` was, so terminals that are already open keep working.
- **LDM refuses to run as root for every command** (LDM-#2520), including `ldm system upgrade` and `ldm system fix-hosts`. `LDM_ALLOW_ROOT=true` still allows it.

### Fixed

- **`ldm run --dry-run` no longer deletes the shared search data** (LDM-#2736). If a project's search results are empty after an earlier dry run, reindex it: Control Panel > Search > Index Actions > Reindex all.
- **`ldm tray` starts on macOS in the self-contained build.** The build now bundles PyObjC.
- **The dashboard, tray and MCP server start the right LDM on Windows** (LDM-#2714).

## [v2.28.0-pre.3] - 2026-12-18

### Fixed

- **`ldm tray` starts on macOS in the self-contained build** (LDM-#2537). The macOS archives are built on Linux, and pip judged `sys_platform == "darwin"` dependencies against the build machine, so PyObjC was left out and the tray could not start. The macOS archives now bundle PyObjC, the build smoke test imports it, and `ldm tray` installs it if it is missing.
- **On Windows, terminals that are already open keep finding `ldm` after the move to `~/liferay/ldm`** (LDM-#2510). The move removed the old `ldm.exe`, and a terminal opened before it kept its old PATH, so `ldm` was no longer recognised there until a new terminal was opened. The old location now holds an `ldm.cmd` that runs the new install.
- **Verification: a tray failure is written to the report**, with the tray's log, instead of only to the console. The Linux sudo check now expects `ldm system fix-hosts` to be refused under `sudo`, as every command has been since pre.2.

## [v2.28.0-pre.2] - 2026-12-17

### Added

- **A single-file install is offered the move to `~/liferay/ldm` once** (LDM-#2510). A release before v2.28.0 upgrades with its own code, so it installs v2.28.0 as a single file in the old place. The first time that build runs in an interactive terminal, it offers to move into `~/liferay/ldm` now. Whatever the answer, it does not ask again: `ldm upgrade` makes the move later, and `ldm upgrade --repair` makes it at once. Scripts, `-y`, `--json`, the MCP server and the tray are never asked.

### Changed

- **LDM refuses to run as root for every command** (LDM-#2520). `ldm system upgrade` and `ldm system fix-hosts` were exempt. Neither needs to be: both ask for your password for the one step that needs it. From v2.28.0 LDM is installed in a folder you own, so running it as root would run code your own account can change with root's privileges. `LDM_ALLOW_ROOT=true`, GitHub Actions and a `.ldm_allow_root` file still allow it, for images where root is the only user.

### Fixed

- **`ldm run --dry-run` no longer deletes the shared search data** (LDM-#2736). Under `--dry-run` every Docker result is simulated, so LDM never saw Elasticsearch answer and went on to its automatic search repair. That repair deleted `~/.ldm/infra/search/data` for real, under the running Elasticsearch, and every project using shared search lost its index. A dry run now stops before the repair. The repair also checks that the search container is really gone before deleting anything. Two other deletes in `ldm run` (the OSGi state on a Liferay tag change, and a project's own search data on an Elasticsearch major-version change) now report instead of deleting under `--dry-run`. Present since April 2026. If a project's search results are empty after a dry run, reindex it: Control Panel > Search > Index Actions > Reindex all.
- **Verification: the import-by-URL check no longer fails on a busy machine.** The scripts' local stand-in for a GitHub release hashed the whole package before it started listening, which could take longer than the 10 seconds the scripts waited. It now listens first, and the scripts wait up to 30 seconds.

## [v2.28.0-pre.1] - 2026-12-17

### Added

- **Self-contained builds** (LDM-#2714, #2537). Each release now also publishes `ldm-macos-arm64.tar.gz`, `ldm-macos-x86_64.tar.gz`, `ldm-linux-x86_64.tar.gz`, `ldm-linux-aarch64.tar.gz` and `ldm-windows.zip`. On macOS and Linux the archive is one `ldm/` folder holding LDM, its own Python 3.13 (python-build-standalone) and a launcher; nothing is unpacked to `~/.shiv` at run time, and the system Python is not used. On Windows it is a PyInstaller folder build, so nothing is unpacked to `%TEMP%\_MEI*` on each run. Linux builds need glibc; Alpine (musl) is not supported. The single-file assets are still published under their old names.
- **Installers that need no sudo** (LDM-#2511). `install.sh` and `install.ps1` are published with each release and listed in `checksums.txt`. They download the archive for the machine, verify it, and install it into `~/liferay/ldm` (an existing `~/Liferay` is reused, never renamed), replacing any previous install atomically and restoring it if anything fails. On macOS and Linux `ldm` is linked from `~/.local/bin` or added to the shell profile; on Windows the folder goes first on the user PATH.

### Changed

- **`ldm upgrade` installs v2.28.0 and later with that release's own installer** (LDM-#2510). The installer is checked against the release's `checksums.txt` before it runs. A self-contained install upgrades in place with no sudo. A single-file install moving to v2.28.0 is moved into `~/liferay/ldm`, and on macOS and Linux its old path (such as `/usr/local/bin/ldm`) becomes a symlink to the new install: one password prompt if that folder is owned by root, or, with `-y`, the exact `sudo ln` command and exit code 6. On Windows the installer runs in its own window after `ldm.exe` exits. Upgrades to releases before v2.28.0 work as before.
- **The self-contained install removes the old `~/.shiv/ldm_*` folders** on its first run (LDM-#2714). Other applications' entries are left alone.

### Fixed

- **The dashboard, tray and MCP server start the right LDM on Windows** (LDM-#2714). They passed `ldm.exe` its own path as the first argument, which the command line rejected.
- **The root-safety message says what running as root breaks**: files left in your home folder owned by root, which then break LDM for your own account.

## [v2.27.7] - 2026-12-16

### Added

- **Custom share domains on the Docker sidecar** (LDM-#2543). `ldm share start --provider lfr-tunnel-docker --domain <custom domain>` now works when the sidecar image is lfr-tunnel v1.52.12 or later. LDM asks the image its version before writing anything, and refuses an older image, or one whose version it cannot read, saying which version it found. A refusal from the gateway (domain taken, not registered to you, over quota) is read from the container's log and explained as for the native client, and the project's settings are put back.
- **An unreserved subdomain is refused before the tunnel starts** (LDM-#2553). With lfr-tunnel v1.52.13 or later, `ldm share start` first asks `lfr-tunnel check-subdomain`. When the name is free but must be reserved in the portal first, or your reservation quota is full, it stops there and says so, instead of starting the client and reporting the gateway's 403.

### Changed

- **The `lean` profile gives Liferay a 675 MB young generation** (LDM-#2711). It set none, so the Liferay image's 1536 MB applied under lean's 2 GB heap. Measured straight after boot, the old generation had 476 MB and was 99.9% full. With 675 MB, the same rule the adaptive sizing uses, it has 822 MB and is 58% used. Boot time and GC time measured the same. `lean` is applied automatically in GitHub Actions. `--jvm-new-size` still overrides it.
- **The Docker sidecar fails over on `:latest`** (LDM-#2542). It was always pinned to one gateway, because the `:latest` tag does not say which release it is. `ldm share start` now records the version the image reports, and an image of v1.52.12 or later gets region election and failover.

### Fixed

- **A failed `ldm run` step says why** (LDM-#2718). The console showed only that a step had failed, with nothing above it, and the next command overwrote the log that held the reason. It now prints the step and the error, for example `Stage 'Synchronizing Assets' failed: OSError: ...`.
- **The project picker says when it applied a filter** (LDM-#2719). Text that matched a project was taken as a filter without a word, so the list looked as if it had just been asked again. It now says which projects the filter shows, and text that every project contains is reported as not an option.
- **`ldm share start` with the Docker sidecar can no longer hang** (LDM-#2600). Starting the sidecar could wait for ever with no container created. It now has five minutes, pull included, and then stops and says what it was waiting for. `ldm share stop` no longer says it removed a tunnel container that did not exist.
- **On Windows, a share survives closing the terminal** (LDM-#2554). The tunnel client stayed attached to the terminal's console and ended when it closed. It is now started detached.

## [v2.27.7-pre.1] - 2026-12-16

### Added

- **Custom share domains on the Docker sidecar** (LDM-#2543). `ldm share start --provider lfr-tunnel-docker --domain <custom domain>` now works when the sidecar image is lfr-tunnel v1.52.12 or later. LDM asks the image its version before writing anything, and refuses an older image, or one whose version it cannot read, saying which version it found. A refusal from the gateway (domain taken, not registered to you, over quota) is read from the container's log and explained as for the native client, and the project's settings are put back.
- **An unreserved subdomain is refused before the tunnel starts** (LDM-#2553). With lfr-tunnel v1.52.13 or later, `ldm share start` first asks `lfr-tunnel check-subdomain`. When the name is free but must be reserved in the portal first, or your reservation quota is full, it stops there and says so, instead of starting the client and reporting the gateway's 403.

### Changed

- **The `lean` profile gives Liferay a 675 MB young generation** (LDM-#2711). It set none, so the Liferay image's 1536 MB applied under lean's 2 GB heap. Measured straight after boot, the old generation had 476 MB and was 99.9% full. With 675 MB, the same rule the adaptive sizing uses, it has 822 MB and is 58% used. Boot time and GC time measured the same. `lean` is applied automatically in GitHub Actions. `--jvm-new-size` still overrides it.
- **The Docker sidecar fails over on `:latest`** (LDM-#2542). It was always pinned to one gateway, because the `:latest` tag does not say which release it is. `ldm share start` now records the version the image reports, and an image of v1.52.12 or later gets region election and failover.

### Fixed

- **A failed `ldm run` step says why** (LDM-#2718). The console showed only that a step had failed, with nothing above it, and the next command overwrote the log that held the reason. It now prints the step and the error, for example `Stage 'Synchronizing Assets' failed: OSError: ...`.
- **The project picker says when it applied a filter** (LDM-#2719). Text that matched a project was taken as a filter without a word, so the list looked as if it had just been asked again. It now says which projects the filter shows, and text that every project contains is reported as not an option.
- **`ldm share start` with the Docker sidecar can no longer hang** (LDM-#2600). Starting the sidecar could wait for ever with no container created. It now has five minutes, pull included, and then stops and says what it was waiting for. `ldm share stop` no longer says it removed a tunnel container that did not exist.
- **On Windows, a share survives closing the terminal** (LDM-#2554). The tunnel client stayed attached to the terminal's console and ended when it closed. It is now started detached.

## [v2.27.6] - 2026-12-15

### Added

- **`ldm undeploy` takes modules and client extensions out of a project** (LDM-#2654). It is the reverse of `ldm deploy`: name a module (by file name, name without version, or Bundle-SymbolicName) or a client extension (by folder name or LCP.json id), or pass `--all`. By default it considers both kinds; `--cx-only` and `--modules-only` narrow it. For a client extension it deletes the deployed zip, so Liferay undeploys it and removes its OAuth application, then the sources `ldm run` would rebuild it from, and stops and removes its container. `--remove-image` also removes the extension's image. Liferay is not restarted. LDM's own workaround bundles are never undeployed. `--dry-run` shows what would be removed.
- **`ldm share token` shows where the tunnel token comes from** (LDM-#2705). `ldm share token --reset` removes the copies LDM stored in the OS keyring and `~/.ldmrc`, and leaves `~/.lfr-tunnel/token` to `lfr-tunnel login`.

### Changed

- **`ldm stop` gives Liferay three minutes to shut down** (LDM-#2697). Docker's default of 10 seconds is shorter than a clean Liferay shutdown, which takes about 18 seconds, so every `ldm stop` killed Liferay (exit code 137) part-way through writing its OSGi state. The Liferay service now has a 180-second stop grace period. Existing projects pick it up on their next `ldm run`.
- **A client extension service restarts if it fails** (LDM-#2594). A service that crashes at start-up, for example because Liferay was not ready yet, is restarted up to three times instead of staying down. An extension killed for running out of memory is still reported (LDM-#2676).
- **The tunnel token from `lfr-tunnel login` takes priority** (LDM-#2705). `ldm share` now reads `~/.lfr-tunnel/token` before the copy in the OS keyring, and refreshes the keyring from it, so logging in again replaces a stale token. `LFT_CLIENT_TOKEN` still comes first.

### Fixed

- **`ldm deploy` writes the OAuth addresses of a client extension** (LDM-#2707). Only `ldm run` rewrote them, so an OAuth extension deployed to a running project kept `http://localhost` addresses until the next run. Liferay can also now reach the actions bound to a user-agent application: their resource paths point at the extension's container.
- **A rejected tunnel token says where it came from** (LDM-#2706). A 401 now names the source LDM used (the environment, `~/.lfr-tunnel/token`, the OS keyring or `~/.ldmrc`) instead of always pointing at `LFT_CLIENT_TOKEN`.
- **Tunnel-event hooks run on Windows** (LDM-#2708). The tunnel client inherited the LDM binary's own runtime environment, so every hook it started failed to load `python313.dll`. The client, and the dashboard's background processes, now start with a clean environment.

### Documentation

- **Why Liferay logs the heap flags twice** (LDM-#2692). The first pair is the Liferay image's default and the second is LDM's; the JVM uses the last, so the heap is LDM's. See *Tuning*.

## [v2.27.6-pre.1] - 2026-12-15

### Added

- **`ldm undeploy` takes modules and client extensions out of a project** (LDM-#2654). It is the reverse of `ldm deploy`: name a module (by file name, name without version, or Bundle-SymbolicName) or a client extension (by folder name or LCP.json id), or pass `--all`. By default it considers both kinds; `--cx-only` and `--modules-only` narrow it. For a client extension it deletes the deployed zip, so Liferay undeploys it and removes its OAuth application, then the sources `ldm run` would rebuild it from, and stops and removes its container. `--remove-image` also removes the extension's image. Liferay is not restarted. LDM's own workaround bundles are never undeployed. `--dry-run` shows what would be removed.
- **`ldm share token` shows where the tunnel token comes from** (LDM-#2705). `ldm share token --reset` removes the copies LDM stored in the OS keyring and `~/.ldmrc`, and leaves `~/.lfr-tunnel/token` to `lfr-tunnel login`.

### Changed

- **`ldm stop` gives Liferay three minutes to shut down** (LDM-#2697). Docker's default of 10 seconds is shorter than a clean Liferay shutdown, which takes about 18 seconds, so every `ldm stop` killed Liferay (exit code 137) part-way through writing its OSGi state. The Liferay service now has a 180-second stop grace period. Existing projects pick it up on their next `ldm run`.
- **A client extension service restarts if it fails** (LDM-#2594). A service that crashes at start-up, for example because Liferay was not ready yet, is restarted up to three times instead of staying down. An extension killed for running out of memory is still reported (LDM-#2676).
- **The tunnel token from `lfr-tunnel login` takes priority** (LDM-#2705). `ldm share` now reads `~/.lfr-tunnel/token` before the copy in the OS keyring, and refreshes the keyring from it, so logging in again replaces a stale token. `LFT_CLIENT_TOKEN` still comes first.

### Fixed

- **`ldm deploy` writes the OAuth addresses of a client extension** (LDM-#2707). Only `ldm run` rewrote them, so an OAuth extension deployed to a running project kept `http://localhost` addresses until the next run. Liferay can also now reach the actions bound to a user-agent application: their resource paths point at the extension's container.
- **A rejected tunnel token says where it came from** (LDM-#2706). A 401 now names the source LDM used (the environment, `~/.lfr-tunnel/token`, the OS keyring or `~/.ldmrc`) instead of always pointing at `LFT_CLIENT_TOKEN`.
- **Tunnel-event hooks run on Windows** (LDM-#2708). The tunnel client inherited the LDM binary's own runtime environment, so every hook it started failed to load `python313.dll`. The client, and the dashboard's background processes, now start with a clean environment.

### Documentation

- **Why Liferay logs the heap flags twice** (LDM-#2692). The first pair is the Liferay image's default and the second is LDM's; the JVM uses the last, so the heap is LDM's. See *Tuning*.

## [v2.27.5] - 2026-12-14

### Changed

- **A snapshot of a running project stops Liferay first** (LDM-#2667). `ldm snapshot`, and `ldm package` which calls it, now stops only the Liferay container, waiting up to three minutes for a clean shutdown. It then takes the snapshot and starts Liferay again, even if the snapshot fails. The database and search keep running. Liferay is unavailable for the snapshot and its restart; `ldm wait` reports when it is ready.
- **argcomplete updated from 3.8.0 to 3.9.1** (#2703). This update reached `master` after v2.27.5-pre.1 was verified, so it is the only change in the binary that the six-platform verification did not cover. argcomplete drives shell tab completion only.

### Fixed

- **A restored project no longer hangs at startup waiting for theme bundles** (LDM-#2667). The snapshot copied Liferay's OSGi state while Liferay was running. If Equinox was writing it at the time, the copy was incomplete, and the first boot after the restore waited for ever on `/classic-theme` and `/cms-theme`. Seeds are snapshots too: the published seeds for 2026.q4.3, 2026.q3.10, 2026.q2.12, 2026.q1.15-lts and 2025.q1.30-lts have been regenerated with Liferay stopped.
- **A snapshot of a stopped project includes its database** (LDM-#2688). If the project's database container was stopped, the dump was skipped without a word and the snapshot had no database. LDM now starts the database for the dump and stops it again afterwards. A shared database is started if needed and left running. If the database cannot be started, the snapshot fails with exit code 3.
- **A search restore no longer reports healthy indices as dead** (LDM-#2689). After restoring Elasticsearch, LDM checked each index once, as soon as any shard had finished. Indices that were still starting answered 503 and were reported dead, so the restore exited 3. LDM now waits until every shard has finished, and re-checks an index that does not answer for about 30 seconds before reporting it.

## [v2.27.5-pre.1] - 2026-12-12

### Changed

- **A snapshot of a running project stops Liferay first** (LDM-#2667). `ldm snapshot`, and `ldm package` which calls it, now stops only the Liferay container, waiting up to three minutes for a clean shutdown. It then takes the snapshot and starts Liferay again, even if the snapshot fails. The database and search keep running. Liferay is unavailable for the snapshot and its restart; `ldm wait` reports when it is ready.

### Fixed

- **A restored project no longer hangs at startup waiting for theme bundles** (LDM-#2667). The snapshot copied Liferay's OSGi state while Liferay was running. If Equinox was writing it at the time, the copy was incomplete, and the first boot after the restore waited for ever on `/classic-theme` and `/cms-theme`. Seeds are snapshots too: the published seeds for 2026.q4.3, 2026.q3.10, 2026.q2.12, 2026.q1.15-lts and 2025.q1.30-lts have been regenerated with Liferay stopped.
- **A snapshot of a stopped project includes its database** (LDM-#2688). If the project's database container was stopped, the dump was skipped without a word and the snapshot had no database. LDM now starts the database for the dump and stops it again afterwards. A shared database is started if needed and left running. If the database cannot be started, the snapshot fails with exit code 3.
- **A search restore no longer reports healthy indices as dead** (LDM-#2689). After restoring Elasticsearch, LDM checked each index once, as soon as any shard had finished. Indices that were still starting answered 503 and were reported dead, so the restore exited 3. LDM now waits until every shard has finished, and re-checks an index that does not answer for about 30 seconds before reporting it.

## [v2.27.4] - 2026-12-11

### Added

- **A client extension killed for running out of memory is now reported** (LDM-#2676). LDM applies the `memory` value in an extension's `LCP.json` as a hard limit. When a service needed more, the kernel killed it and it stayed down without a word. Once Liferay is ready, `ldm run` and `ldm wait` now name the extension and its limit, and say where the limit came from: the `LCP.json` value, or LDM's 512 MB default. They also say to raise `memory` there. `ldm doctor` fails an **Extension Memory** check with the same detail. LDM never changes the limit itself. An extension that exited with code 137 while Liferay is still running is reported as most likely killed for memory, because Docker on cgroup v2 does not always flag the kill. An extension that exits after `ldm stop` is not reported.
- **A site-initializer timeout says when the JVM code cache filled up** (LDM-#2668). If Liferay's log shows `CodeCache is full`, the warning now says so and gives the commands to restart without `-XX:TieredStopAtLevel=1`: `ldm stop <name>`, then `ldm run <name> --jvm-tiered-stop-at-level false`.
- **Verification reports capture a restart that hangs on startup-required bundles** (LDM-#2667). The report now includes the OSGi state the boot read and a thread dump of the waiting threads. The hang itself is not fixed yet.

### Changed

- **Swap no longer stretches an extension's memory limit** (LDM-#2676). On a machine with swap, Docker let an extension use memory plus swap up to twice its declared `memory`, so a service could pass locally and be killed on Liferay Cloud. Swap is now capped at the declared value. Extension containers are recreated once on the next `ldm run`, because they now carry their LCP id and folder as labels and the swap cap.
- **The `lean` profile no longer sets `-XX:TieredStopAtLevel=1`** (LDM-#2669). `lean` is applied automatically under GitHub Actions. The flag shrinks the JVM code cache from 240 MB to 48 MB, which can fill during boot and stall it. To turn it back on, pass `--jvm-tiered-stop-at-level true`.
- **macOS binaries are built on Linux** (LDM-#2686). The macOS zipapps are now cross-packaged on the Linux build, so a release no longer waits for a macOS runner. A separate job still runs the arm64 binary on a Mac after every release build.

### Fixed

- **A `--jvm-*` tuning flag now takes effect on a project that already exists** (LDM-#2670). LDM reused the JVM arguments saved by the project's first run, so a flag such as `--jvm-heap-max` on a later `ldm run` was silently ignored. LDM now recalculates them and says so. `--jvm-args` still replaces them outright.
- **OAuth client extensions are given addresses that answer** (LDM-#2601). Liferay calls a headless-server extension, such as an object or workflow action, at its address in the configuration. That was a public name, which resolves to Liferay itself inside the container, so the actions failed. It is now the extension's container on `liferay-net` (`<project>-<id>:<port>`). Browser-facing apps now get the host named after the extension's LCP id, which is the host Traefik routes, instead of its folder name, which answered 404.
- **A microservice's image name is lowercase when the project name has capitals** (LDM-#2653). Docker refuses image names with uppercase letters, so such a project failed to build its microservices.

## [v2.27.4-pre.4] - 2026-12-10

### Fixed

- **The out-of-memory report now says where to fix it without `-v`** (LDM-#2676). In pre.3, `ldm run` and `ldm wait` printed only the first line, naming the extension. The lines naming its `LCP.json`, its limit and what to change appeared only with `-v` or `--info`. They now print at the default verbosity. `ldm doctor` was not affected.

## [v2.27.4-pre.3] - 2026-12-10

### Fixed

- **Memory kills that Docker does not flag are now reported too** (LDM-#2676). On Linux with cgroup v2, an extension killed for running out of memory can exit with code 137 while Docker reports `OOMKilled=false`, so the pre.2 check missed it. An extension that exited with 137 while the project's Liferay is still running is now reported by `ldm run`, `ldm wait` and `ldm doctor` as most likely killed for running out of memory. An extension that exits after `ldm stop` is not reported.
- **Swap no longer stretches an extension's memory limit** (LDM-#2676). On a machine with swap, Docker let an extension use memory plus swap up to twice its declared `memory`, so a service could pass locally and be killed on Liferay Cloud. Swap is now capped at the declared value. Extension containers with a `memory` value are recreated once on the next `ldm run`.

## [v2.27.4-pre.2] - 2026-12-10

### Fixed

- **A client extension killed for running out of memory is now reported** (LDM-#2676). LDM applies the `memory` value in an extension's `LCP.json` as a hard limit. When a service needed more, the kernel killed it and it stayed down without a word. Once Liferay is ready, `ldm run` and `ldm wait` now name the extension and its limit, and say where the limit came from: the `LCP.json` value, or LDM's 512 MB default. They also say to raise `memory` there. `ldm doctor` fails an **Extension Memory** check with the same detail. LDM never changes the limit itself. Extension containers now carry their LCP id and folder as labels, so existing ones are recreated once on the next `ldm run`.

## [v2.27.4-pre.1] - 2026-12-10

### Added

- **A site-initializer timeout says when the JVM code cache filled up** (LDM-#2668). If Liferay's log shows `CodeCache is full`, the warning now says so and gives the commands to restart without `-XX:TieredStopAtLevel=1`: `ldm stop <name>`, then `ldm run <name> --jvm-tiered-stop-at-level false`.
- **Verification reports capture a restart that hangs on startup-required bundles** (LDM-#2667). When a restarted Liferay repeats `Waiting on startup required bundles to activate`, the report now includes the OSGi state the boot read and a thread dump of the waiting threads. The hang itself is not fixed yet.

### Fixed

- **A `--jvm-*` tuning flag now takes effect on a project that already exists** (LDM-#2670). LDM reused the JVM arguments saved by the project's first run, so a flag such as `--jvm-heap-max` on a later `ldm run` was silently ignored. LDM now recalculates them and says so. `--jvm-args` still replaces them outright.
- **The `lean` profile no longer sets `-XX:TieredStopAtLevel=1`** (LDM-#2669). `lean` is applied automatically under GitHub Actions. The flag shrinks the JVM code cache from 240 MB to 48 MB, which can fill during boot and stall it. To turn it back on, pass `--jvm-tiered-stop-at-level true`.
- **OAuth client extensions are given addresses that answer** (LDM-#2601). Liferay calls a headless-server extension, such as an object or workflow action, at its address in the configuration. That was a public name, which resolves to Liferay itself inside the container, so the actions failed. It is now the extension's container on `liferay-net` (`<project>-<id>:<port>`). Browser-facing apps now get the host named after the extension's LCP id, which is the host Traefik routes, instead of its folder name, which answered 404.
- **A microservice's image name is lowercase when the project name has capitals** (LDM-#2653). Docker refuses image names with uppercase letters, so such a project failed to build its microservices.

## [v2.27.3] - 2026-12-09

### Added

- **A site-initializer timeout now says which site is missing, and saves a thread dump of the portal** (LDM-#2659). Before, the warning said only `did not finish within 300s (1 of 2)`. LDM now names each site that Liferay started initialising but never finished, and lists the deployed zips of any initializer that never started. It then runs `jcmd` inside the container and saves a thread dump to the project's `logs/` folder, so you can see where the initializer was stuck.
- **`release.py` refuses to tag until the macOS build has passed** (LDM-#2644). The build matrix runs only for tags and pull requests, so a macOS-only failure used to appear after the tag was already permanent. The script now checks `build (macos-latest)` for the pushed commit before it bumps or promotes. If no build has run for it, the script starts one and waits.
- **Verification reports time each Guardrails check** (LDM-#2662). Guardrails takes about a quarter of a run. A new "Guardrails check timings" block under the phase timings shows which of its checks take the time.

### Changed

- **The README's Quick Start now ends with a running Liferay, and the First 5 Minutes tutorial matches the CLI.** After installing, three commands take you to a running DXP, with a sample of the ready banner and how to sign in. The tutorial walks through `ldm doctor`, `ldm run`, logs, a snapshot and restore, linking a workspace, and stopping. The man page leads its examples with a first run and links the documentation site.
- **The verify scripts refuse at the start when another container holds port 5433** (LDM-#2656). Before, the global-database check failed about 25 minutes into the run. The scripts now name the container and the `docker stop` command, and stop before pulling anything. The progress bar's percentages are now each phase's average share of the six v2.27.2-pre.6 runs.

### Fixed

- **Fragment overrides that were already in place were reported as applied** (LDM-#2645). LDM now says they are already in place and that there is nothing to update.
- **`ldm prune --clean-hosts` said it needed sudo on Windows** (LDM-#2655). On Windows and WSL it now says it needs administrator rights, which means a UAC prompt.

## [v2.27.3-pre.1] - 2026-12-09

### Added

- **A site-initializer timeout now says which site is missing, and saves a thread dump of the portal** (LDM-#2659). Before, the warning said only `did not finish within 300s (1 of 2)`. LDM now names each site that Liferay started initialising but never finished, and lists the deployed zips of any initializer that never started. It then runs `jcmd` inside the container and saves a thread dump to the project's `logs/` folder, so you can see where the initializer was stuck.
- **`release.py` refuses to tag until the macOS build has passed** (LDM-#2644). The build matrix runs only for tags and pull requests, so a macOS-only failure used to appear after the tag was already permanent. The script now checks `build (macos-latest)` for the pushed commit before it bumps or promotes. If no build has run for it, the script starts one and waits.
- **Verification reports time each Guardrails check** (LDM-#2662). Guardrails takes about a quarter of a run. A new "Guardrails check timings" block under the phase timings shows which of its checks take the time.

### Changed

- **The verify scripts refuse at the start when another container holds port 5433** (LDM-#2656). Before, the global-database check failed about 25 minutes into the run. The scripts now name the container and the `docker stop` command, and stop before pulling anything. The progress bar's percentages are now each phase's average share of the six v2.27.2-pre.6 runs.

### Fixed

- **Fragment overrides that were already in place were reported as applied** (LDM-#2645). LDM now says they are already in place and that there is nothing to update.
- **`ldm prune --clean-hosts` said it needed sudo on Windows** (LDM-#2655). On Windows and WSL it now says it needs administrator rights, which means a UAC prompt.

## [v2.27.2] - 2026-12-08

### Fixed

- **Object REST APIs could answer 404 after a first boot** (LDM-#2614). A batch client extension present as a fresh portal started imported its object definitions during startup, and sometimes the objects were created but `/o/c/...` never registered. Batch extensions are now held back from a project's first boot with the site initializers, and deployed first once the portal is healthy. A new project is also checked just before its first start, which covers a samples package packed by an older LDM.
- **Fragment collections in `deploy/` were lost on a first boot** (LDM-#2619). Liferay imported them while the portal was still starting, refused them, and still logged them as deployed. They are now held back with the batch extensions and put back in `deploy/` once the portal is healthy. Nothing else in `deploy/` moves.
- **A local `ldm import <file.ldmp>` never marked the project for its first boot** (LDM-#2639), so the hold-back above, the imported-without-a-licence warning and the creation announcement were all skipped for it. Both import paths now set the same markers.
- **Fragment overrides were rewritten on every run** (LDM-#2606), with restart advice each time. A layout is now written only when a value differs.
- **The fragment-override step logged ERRORs while Liferay was starting** (LDM-#2605). On a restart it could log 30 of them, take five minutes, and finish with a needless database patch. LDM now asks Liferay's API index (`/o/api`) what is registered, which can be polled without an ERROR.
- **`ldm rm --clean-hosts` never removed a host entry LDM had written** (LDM-#2648). On Windows (and from WSL) the elevated removal lost its double quotes on the way in, so it failed every time, and LDM did not wait for it, so it reported success regardless. LDM now hands the elevated PowerShell an encoded script, waits for it, and reports a declined UAC prompt or a failed edit. On macOS and Linux the removal never matched the line LDM writes. Both now also remove the extension subdomains LDM wrote for the project's host, and Windows writes the hosts file without a byte-order mark.
- **A first boot could hang for ever in the site-initializer wait** (LDM-#2628). Every Docker call the first-boot waits make is now bounded, so they always reach their deadlines.
- **A new project could boot on another project's database** (LDM-#2629). A project created under the name of one removed with `ldm down` reused its volumes silently. It now refuses to start on a volume labelled with another project's uuid, and names the `docker volume rm` command. LDM never deletes it.
- **`ldm down -d` could name an archive that does not exist** (LDM-#2630). Old archives are now pruned by age, and the new one is always kept.
- **On Windows, an import could drop a file whose path was too long without saying so** (LDM-#2609). A restore now refuses, before writing anything, a package whose deepest file would exceed 259 characters while long paths are off, and on every platform it fails, naming the file, if any file was not written.
- **On Windows, doctor warned about things a Windows user cannot change** (LDM-#2637): *Filesystem Modes* now reads *Not applicable*, and *Shell Completion* detects PowerShell. **`ldm completion powershell`** printed a broken script; it now uses argcomplete's own PowerShell support.
- **`ldm share start`'s "nothing answered" tip pointed to `ldm status`** (LDM-#2604). It now names the port the project publishes, or says an SSL project publishes none.
- **The validator reported every stock static client extension** for having no external port (LDM-#2607). A static extension declares none by design; it is no longer reported.
- **A stateful package held `.ldm/fragment-overrides.json` twice** (LDM-#2608).
- **`checksums.txt` listed `../compatibility.json`** (LDM-#2611), so `sha256sum -c` failed on a downloaded release.

### Added

- **The verification scripts exercise what a real package depends on** (LDM-#2610): a `.ldmp` round trip carrying a batch extension, a site initializer, a `deploy/` fragment collection, fragment overrides, a static extension and a `.config`, imported from a file and by repository URL, and served on a custom host with SSL. They also keep the machine awake for the run (LDM-#2646), show a progress bar, and end every report with per-phase timings (LDM-#2650).

## [v2.27.2-pre.6] - 2026-12-08

### Fixed

- **`ldm rm --clean-hosts` never removed a host entry LDM had written** (LDM-#2648). On Windows (and from WSL) the removal ran in an elevated PowerShell whose command lost its double quotes on the way in, so it failed every time, and LDM did not wait for it, so it reported success regardless. LDM now hands the elevated PowerShell an encoded script, waits for it, and reports a declined UAC prompt or a failed edit. On macOS and Linux the removal looked for the host name after LDM's `# [LDM]` tag, but LDM writes the tag after the host name, so it never matched either. It now also removes the extension subdomains LDM wrote for the project's host (they resolve, so they were never treated as LDM's to remove). Adding entries on Windows now waits for the edit too, and both write the hosts file without a byte-order mark. Found by the pre.4 and pre.5 Windows verifications.
- **The verification's SSL check read the wrong port on Windows PowerShell 5.1** (LDM-#2610). 5.1 strips the double quotes from a `docker inspect` template, so the proxy's port read as empty and the check probed 443. It now reads the ports as JSON. The same defect had silently stopped the verification from putting the shared proxy back on its original port at the end of a 5.1 run.

### Added

- **The verification scripts show a progress bar** (LDM-#2650). The console output is unchanged; the bash script pins a bar with the phase, percentage and elapsed time to the bottom row of the terminal, and the PowerShell script uses `Write-Progress`. Every report now ends with how long each phase took.

## [v2.27.2-pre.5] - 2026-12-08

The `ldm` binary is unchanged from pre.4 apart from its version; this pre-release ships fixed verification scripts.

### Fixed

- **The verification's custom-host SSL check probed the wrong port** (LDM-#2610). An earlier check moves the shared proxy to another port and only the end of the run moves it back, so the HTTPS probe found nothing listening on 443. It now asks the proxy which port it is on, no longer follows redirects, and records why when nothing answers. Found by the pre.4 Windows verification, the first run to evaluate this step.
- **The same check failed when Windows removed the hosts entry a few seconds late.** LDM does not yet wait for the elevated hosts edit on Windows (LDM-#2648, to be fixed in a later release), so the verification now allows up to 60 seconds and records a late removal as that known issue.

### Added

- **The verification scripts keep the machine awake for the run** (LDM-#2646). A host that slept part-way through suspended Docker and failed the run for a reason unrelated to LDM. macOS uses `caffeinate`, Linux `systemd-inhibit` and Windows `SetThreadExecutionState`; each is released on every exit, clean or failed. Only system sleep is blocked, and the report header records whether the run was protected.

## [v2.27.2-pre.4] - 2026-12-08

### Fixed

- **Restarting a project with fragment overrides could log 30 ERRORs and take five minutes** (LDM-#2605). The pre.2 fix was right only on a project's first start. On a restart Tomcat is up within seconds, and `headless-admin-site`'s `openapi.json` answered 404 while the app was still registering, which Liferay logs as a `WebApplicationExceptionMapper` ERROR. LDM read that 404 as "no page specifications", fell back to the legacy patcher, polled for five minutes and finished with a database patch for an override that was already in place. LDM now asks Liferay's API index (`/o/api`) what is registered. That can be polled without an ERROR, and a 404 from it only means "not yet". Found by the ldm-cx-samples restart check on pre.3.

## [v2.27.2-pre.3] - 2026-12-07

### Fixed

- **A local `ldm import <file.ldmp>` never marked the project for its first boot** (LDM-#2639). Only an import from a GitHub release (and `ldm quickstart`) set `first_boot_pending`, `restored_from_package` and the creation marker. So a locally imported package's `deploy/` fragment collections were imported while Liferay was starting and refused (the LDM-#2619 failure, on the path its fix never reached), it got no imported-without-a-licence warning, and no creation announcement. Both import paths now set the same markers.
- **On Windows, doctor warned about things a Windows user cannot change** (LDM-#2637). *Filesystem Modes* reported Unix permission bits as "NOT enforced"; Docker Desktop manages container permissions there, so it now reads *Not applicable*. *Shell Completion* read `Unsupported ()`, because Windows sets no `$SHELL`; it now detects PowerShell.
- **`ldm completion powershell` printed a broken script** (LDM-#2637). Every `$variable` had been lost since July, and it read completions from where they are not written on Windows. It now uses argcomplete's own PowerShell support, as bash, zsh and fish already did, and the quick start no longer sends Windows users to a community module.

### Added

- **The verification scripts now exercise what a real package depends on** (LDM-#2610). The `.ldmp` round trip carries a batch extension, a site initializer, a `deploy/` fragment collection, fragment overrides, a static extension and a `.config`, and checks each step: the package, the import, the hold-back and order on the copy's first boot, and that Liferay registered the extension and applied the configuration. The same package is imported by repository URL from a local release server, and the copy is served on a custom host with SSL. Writing the hosts file needs elevation: on Windows approve the UAC prompt; elsewhere an unelevated run reports it as skipped. A client-extension service is also booted beside the portal and must report healthy.

## [v2.27.2-pre.2] - 2026-12-07

### Fixed

- **A first boot could hang for ever in the site-initializer wait** (LDM-#2628). The wait checked its 300 s deadline between polls, but each poll's `docker logs` had no timeout; on a slow CI runner one call stalled and the run printed nothing for 39 minutes. Every Docker call the first-boot waits make is now bounded, so they always reach their deadlines.
- **The fragment-override step logged ERRORs while Liferay was starting** (LDM-#2605). It polled `/o/headless-admin-site/v1.0/sites` before the app was ready, and fell back to a `headless-delivery` route that 404s on every line. It now waits on the app's OpenAPI document, which answers only once the app is ready, and which also says whether page specifications exist on this DXP.
- **A new project could boot on another project's database** (LDM-#2629). `ldm down` keeps named volumes, and a project created later under the same name reused them silently. A new project now refuses to start on a volume labelled with another project's uuid, and names it with the `docker volume rm` command. LDM never deletes it.
- **`ldm down -d` could name an archive that does not exist** (LDM-#2630). Old archives were pruned by filename, so a project whose name sorted early lost its archive the moment it was written. They are now pruned by age, and the new one is always kept.
- **On Windows, an import could drop a file whose path was too long without saying so** (LDM-#2609). A restore now refuses, before writing anything, a package whose deepest file would exceed 259 characters while long paths are off, and on every platform it fails, naming the file, if any file was not written.

### Added

- **`LDM_GITHUB_API_URL`**, a test hook for the verify scripts (LDM-#2610). It points the `ldm quickstart <repo-url>` release lookup at a local server, for a loopback address only, and never sends it a credential.

## [v2.27.2-pre.1] - 2026-12-04

### Fixed

- **Object REST APIs could answer 404 after a first boot** (LDM-#2614). A batch client extension present as a fresh portal started imported its object definitions during startup, and on 2 of 4 ldm-cx-samples CI boots the objects were created but `/o/c/...` never registered. Batch extensions are now held back from a project's first boot with the site initializers, and deployed first once the portal is healthy, before the batch wait and the initializers. A new project is also checked just before its first start, which covers a samples package packed by an older LDM.
- **Fragment collections in `deploy/` were lost on a first boot** (LDM-#2619). Liferay imported them while the portal was still starting, refused them ("Someone may be trying to circumvent the permission checker"), and still logged them as deployed. They are now held back with the batch extensions and put back in `deploy/` once the portal is healthy, before the site initializers. Nothing else in `deploy/` moves.
- **Fragment overrides were rewritten on every run** (LDM-#2606). Both the published layout and its draft were patched, and versioned, even when they already held the override, with restart advice each time. A layout is now written only when a value differs.
- **`ldm share start`'s "nothing answered" tip pointed to `ldm status`**, which shows no port (LDM-#2604). It now names the port the project publishes, or says an SSL project publishes none and offers `--no-ssl` or `--ports`.
- **The validator reported every stock static client extension** (LDM-#2607): "loadBalancer defined but no ports are marked as 'external: true'", a warning in doctor and an error in the import analyzer. A static extension declares no ports by design, and adding one brings its container back. It is no longer reported.
- **A stateful package held `.ldm/fragment-overrides.json` twice** (LDM-#2608).
- **`checksums.txt` listed `../compatibility.json`** (LDM-#2611), so `sha256sum -c` failed on a downloaded release. It is now listed under its published name.

## [v2.27.1] - 2026-12-04

### Fixed

- **`ldm doctor` never checked the Linux or macOS release binary** (LDM-#2566). Both are shiv zipapps, a `#!/usr/bin/env python3` line followed by a zip, and the rule for pip console-script wrappers called any shebang file "Source". So doctor hashed nothing and advised activating a virtual environment. It now recognises shiv's layout and checks the binary against the release's `checksums.txt`, the pre-release's own for a `-pre.N` build.
- **`ldm system upgrade --beta` could miss a published release** (LDM-#2590). It read only GitHub's release list, which omitted v2.27.0-pre.11 for over 20 minutes after it was published. It now also reads the repository's tags and fetches a newer release directly, skipping one still building, a draft, or one without your platform's binary.
- **`ldm share start` printed "Public URL" before the tunnel existed** (LDM-#2552), and the line stayed above the error when the start failed. It now reads "Will share at", and a failed start says the address is not live.
- **"Downstream Offline" now says what the project is doing** (LDM-#2551): not running, Liferay still starting, failing its healthcheck, or running with nothing on the port. A stopped project was already refused before any tunnel started; a project still booting is let through and then failed with the gateway's wording only.
- **A run or a share restarted every client extension with an OAuth block** (LDM-#2588). Each pass rewrote their zips with a new `buildTimestamp` even when nothing had changed: the check for an unrewritten address matched `localhost` inside an address it had already rewritten to `<ext>.<project>.localhost`, the v2.27.0 default host. Liferay then restarted them, re-ran their batch import and re-imported every site initializer over the pages. Sharing a running project with `lfr-tunnel-docker` did the same. A zip is now rewritten only when its configuration changes.
- **Fragment overrides now patch the page's draft too** (LDM-#2592). The draft kept the fragment's default -- on a second project, the first project's service URL -- and publishing the page from the editor brought it back. The published page is still written first and alone decides whether the override took.

## [v2.27.1-pre.1] - 2026-12-03

### Fixed

- **`ldm doctor` never checked the Linux or macOS release binary** (LDM-#2566). Both are shiv zipapps, a `#!/usr/bin/env python3` line followed by a zip, and the rule for pip console-script wrappers called any shebang file "Source". So doctor hashed nothing and advised activating a virtual environment. It now recognises shiv's layout and checks the binary against the release's `checksums.txt`, the pre-release's own for a `-pre.N` build.
- **`ldm system upgrade --beta` could miss a published release** (LDM-#2590). It read only GitHub's release list, which omitted v2.27.0-pre.11 for over 20 minutes after it was published. It now also reads the repository's tags and fetches a newer release directly, skipping one still building, a draft, or one without your platform's binary.
- **`ldm share start` printed "Public URL" before the tunnel existed** (LDM-#2552), and the line stayed above the error when the start failed. It now reads "Will share at", and a failed start says the address is not live.
- **"Downstream Offline" now says what the project is doing** (LDM-#2551): not running, Liferay still starting, failing its healthcheck, or running with nothing on the port. A stopped project was already refused before any tunnel started; a project still booting is let through and then failed with the gateway's wording only.
- **A run or a share restarted every client extension with an OAuth block** (LDM-#2588). Each pass rewrote their zips with a new `buildTimestamp` even when nothing had changed: the check for an unrewritten address matched `localhost` inside an address it had already rewritten to `<ext>.<project>.localhost`, the v2.27.0 default host. Liferay then restarted them, re-ran their batch import and re-imported every site initializer over the pages. Sharing a running project with `lfr-tunnel-docker` did the same. A zip is now rewritten only when its configuration changes.
- **Fragment overrides now patch the page's draft too** (LDM-#2592). The draft kept the fragment's default -- on a second project, the first project's service URL -- and publishing the page from the editor brought it back. The published page is still written first and alone decides whether the override took.

## [v2.27.0] - 2026-12-03

### Added

- **`<project>.localhost` as a named host, with no sudo** (LDM-#2513). A `*.localhost` name resolves to the loopback address on its own (RFC 6761), so LDM edits the hosts file only for custom domains. A bare `--host-name myproj` becomes `myproj.localhost`, and `ldm fork` defaults to `<target>.localhost`.

- **Custom share domains, per project** (LDM-#2503). `ldm share start --domain <host>` requests a domain registered to you, for that project only. It needs Liferay Tunnel v1.52.12 or later. When the gateway refuses (taken, or not registered to you), LDM quotes its message, and a refused share leaves the project's settings as they were (LDM-#2569). The Docker sidecar provider does not support custom domains yet (LDM-#2543).

- **`--json` on `ldm info`, `ldm system doctor` and `ldm share status`** (LDM-#2525). The output is redacted so it is safe to paste into a ticket, and `--json` never prompts. Schemas are in the JSON output reference.

- **Exit code 6, "privileged step required"** (LDM-#2517). Under `-y`, a step that needs sudo stops (or, for cleanup commands, finishes the rest first) and exits 6 instead of prompting.

- **A share checks for the default admin login first** (LDM-#2526). If the instance still accepts the default credentials, an interactive share asks and `-y` exits 1. `--allow-default-credentials` overrides it.

- **The share sidecar fails over between gateways** (LDM-#2536). On `lfr-tunnel` images v1.52.12 or later it elects a region instead of being pinned to one gateway, and `ldm share start` prints the address it actually registered (LDM-#2570).

- **`--clean-state` now works** on `ldm run` and `ldm start` (LDM-#2564). It empties both the project's `osgi/state` folder and the live state volume.

### Changed

- **Static client extensions get no container** (LDM-#2534). Themes, favicons, CSS, spritemaps and custom elements built from the generated image are served by the portal from the deployed zip. An extension with its own `Caddyfile`, base image or build steps still runs as a service.

- **`*.localhost` names do not turn on SSL automatically** (LDM-#2514); custom domains still do. mkcert is set up only when a project first uses SSL (LDM-#2515).

- **A plain `ldm start` no longer restarts a Docker-provider tunnel** (LDM-#2526). It prints a hint to run `ldm share start`.

- **LDM never runs an lfr-tunnel client outside the approved folder** (LDM-#2562). The approved location is checked before `PATH`, and any other copy is named and skipped without being run. `ldm doctor` names the client it found and its path (LDM-#2577). An explicit `LDM_LFR_TUNNEL_BIN` / `lfr_tunnel_bin` still runs, with a warning.

### Fixed

- **`ldm share start` could publish another project** (LDM-#2567). An SSL project on a custom host publishes no local port, so the native client was handed a port another project held. Such a share is now refused with the ways out: the lfr-tunnel-docker sidecar, `--no-ssl`, or `--ports`.

- **`ldm share status` reported another project's tunnel, or "active" with none running** (LDM-#2568, LDM-#2573). It now reports a tunnel only when its subdomain is this project's, and `--json` says `"active": false` when nothing is running.

- **A seed's OSGi state could hang startup on a different image build** (LDM-#2564). OSGi state now records the image it was built by and is restored only onto that image. `--vanilla` also clears seeded OSGi state.

- **Held-back site initializers could import before batch client extensions finished** (LDM-#2578), so display page templates lost their object field mappings. They now wait until every batch bundle has started and every import task this boot has finished.

- **Fragment overrides were overwritten by site initializers, and could resolve to the wrong service** (LDM-#2587, LDM-#2583, LDM-#2585, LDM-#2586). Overrides now wait for held-back initializers to finish. A second project's extension URLs use its own published port, a variable named after the extension's folder resolves, and an unresolved `${...}` is left out with a warning instead of written to the page.

- **A client extension on an image without `curl` was never healthy, and lost its Traefik route** (LDM-#2591). The healthcheck now tries `curl`, then `wget`, then Node's `fetch`.

- **Timed-out helper containers were left behind** (LDM-#2574). The volume-permission helper and the mount probe are named, and removed when their run times out or fails.

- **Two `ldm init --samples` at once deleted each other's extraction** (LDM-#2576). Preparing the samples cache is now held by one LDM process at a time.

### Security

- **Service client extension ports were published on every interface** (LDM-#2581). They are now bound where Liferay's port is: the host name's resolved address, or `127.0.0.1`. An explicit `bind_ip` in the project meta still publishes more widely.

## [v2.27.0-pre.12] - 2026-12-02

### Fixed

- **A client extension on an image without `curl` was never healthy, and lost its Traefik route** (LDM-#2591). An `httpGet` readiness or liveness probe became the healthcheck `curl -f ...`; the samples' `node:22-slim` images have only `node`, so the check failed on `curl: executable file not found`, Docker marked the container unhealthy, and Traefik dropped it. On a custom-host or SSL project the extension then answered 404 -- three of the four sample services, so the grid map fell back to mock data. The check now tries `curl`, then `wget`, then Node's `fetch`.

## [v2.27.0-pre.11] - 2026-12-02

### Fixed

- **Fragment overrides were applied before held-back site initializers finished, and were overwritten** (LDM-#2587). Deploying an initializer only copies its zip; on the pre.10 checks `ldm run` returned 27 seconds before EcoPulse imported its pages over the patched fragment. Overrides now wait until each held-back initializer has logged `Initialized <site> ... in <n> ms`, bounded at five minutes.
- **An override variable named after the extension's folder never resolved** (LDM-#2585). Variables were named only after the LCP id (`ECOPULSEMICROSERVICE`), while the sample's override, like the docs' own example, uses the folder name (`ECOPULSE_MICROSERVICE`). Both are now defined.
- **An unresolved `${...}` in a fragment override was written to the page literally** (LDM-#2586), breaking the grid map's fetch URL after `ldm restart`. Such a field is now left out, the fragment keeps its own value, and LDM warns.

## [v2.27.0-pre.10] - 2026-12-02

### Fixed

- **The pre.9 batch wait could time out when a batch extension imported during its own activation** (LDM-#2578). Liferay logs a bundle's `STARTED` line only once its activation returns, and a batch extension may import before it: on one pre.9 boot the three tasks finished 1 ms before the line, the wait found none after it, and the site initializers were deployed 5 minutes late. The wait no longer looks for the tasks on either side of the line: it deploys once every batch bundle has started and every import task started this boot has finished, held unchanged for ten seconds.
- **A second project's fragments were pointed at the first project's client extension service** (LDM-#2583). On `localhost`, `LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_*` used the extension's container port, which is its host port only for the first project; a second project's ports are remapped (`3008` for `3001`), so its grid map showed the first project's metrics. The published port is now read from Docker.

## [v2.27.0-pre.9] - 2026-12-02

### Fixed

- **The pre.8 batch wait could be satisfied by Liferay's own import tasks** (LDM-#2578). Liferay runs import tasks of its own at startup -- five in the pre.8 checks, all before the `ecopulsebatch` bundle started -- so counting `Finished` lines reached three before the batch extension had begun, and held-back site initializers were protected only by LDM's other waits. Only tasks started after each batch bundle's `STARTED` line now count (the bundle is named by the zip's `Bundle-SymbolicName`), and every task started since then must have finished.

### Security

- **Service client extension ports were published on every interface** (LDM-#2581). On a project without SSL, each service extension's host port was bound to `0.0.0.0` while Liferay's own port was on loopback, so the extensions -- which take object and workflow action calls and hold OAuth credentials -- were reachable from the whole local network. They are now bound where Liferay's port is: the host name's resolved address, or `127.0.0.1`. An explicit `bind_ip` in the project meta still publishes more widely, on purpose. Raised from a Dependabot review in ldm-cx-samples.

## [v2.27.0-pre.8] - 2026-12-02

### Fixed

- **A held-back site initializer could be deployed while a batch client extension was still importing** (LDM-#2578). Its display page templates were then imported before the object fields they map to were published, and lost their mappings -- EcoPulse's Energy Sector page rendered "Sector Name" in 2 of 7 boots (ldm-cx-samples #40). The initializer now waits, up to five minutes, until this boot's Liferay log shows as many finished batch import tasks as the deployed batch extensions carry data files.
- **`ldm share status --json` said `"active": true` for a project with no tunnel running** (LDM-#2573). When no running tunnel answered for the project, LDM asked the installed lfr-tunnel client, which replies even to say nothing is running (`{"running": false}`) -- and any reply counted as active. That reply now gives `active: false`, `source: null` and `status: "inactive"`. Present since `--json` shipped (LDM-#2525); found by the pre.7 share checks.
- **A timed-out volume-permission helper left an alpine container behind** (LDM-#2574). The chown helper's `docker run` is bounded at 15s; cut off while the container was still being created, it left it in `Created` state, where `--rm` never fires. Each helper is now named, and removed by that name when its run times out or fails. Found after the pre.7 share checks.
- **The `ldm run` Docker mount probe could leave an alpine container behind the same way** (LDM-#2574). It is now named and removed by that name when it does not complete.
- **Two `ldm init --samples` at once deleted each other's sample-pack extraction** (LDM-#2576). Both extracted through the same scratch folders in the shared cache, and each began by deleting them. Preparing the cache is now held by one LDM process at a time; a second run waits, says so, and uses the pack the first left in place.
- **`ldm doctor` did not say which lfr-tunnel client it found** (LDM-#2577). The row now names its path, which may come from `LDM_LFR_TUNNEL_BIN`, the `lfr_tunnel_bin` setting, the excluded folder or `PATH`.
- **`ldm share status` now checks the subdomain the client was started with first** (`info.client_subdomain`, LDM-#2568), ahead of the name the gateway assigned, which can differ.

## [v2.27.0-pre.7] - 2026-12-01

### Fixed

- **`ldm share status` still reported another project's tunnel** (LDM-#2568). The pre.6 fix compared the live tunnel's subdomain with the project's, but read it from fields lfr-tunnel never sends (`state.subdomain`, `info.subdomain.name`), so it had nothing to compare and changed nothing against a real tunnel; its test supplied the invented field. The subdomain is now read from what the client serves (`info.client_subdomain`, `info.subdomain.assigned`, `state.assigned`), and `ldm share status --json` applies the same check, which it lacked. Found by the pre.6 share checks.
- **The refusal for an SSL project without a local port said the port was "not bound on this machine"** (LDM-#2567), which is wrong when another project holds it -- the case the refusal exists for. It now says the port is not published by this project.

## [v2.27.0-pre.6] - 2026-12-01

### Fixed

- **`ldm share start` could publish another project** (LDM-#2567). An SSL project on a custom host is served through LDM's proxy only and publishes no local port, but the native lfr-tunnel client was given the project's configured port anyway -- so the share published whatever else held it, in the pre.5 share checks another project's Liferay. Such a share is now refused with the ways out: the lfr-tunnel-docker sidecar (which reaches Liferay inside Docker), `--no-ssl`, or `--ports`.
- **`ldm share status` reported another project's tunnel** (LDM-#2568). It read whichever tunnel answered on the inspector port 4040. It now reports that tunnel only when it is this project's, and otherwise asks the client for this project's own tunnel.
- **A refused share left its custom domain behind** (LDM-#2569). The domain was written to the project before the tunnel started and stayed there when the gateway refused it, so the next share of the project requested it again. A share that fails now leaves the project's settings as they were. A "domain already taken" refusal also says that a second registered custom domain lets both projects be shared at once.
- **`ldm share start` printed the wrong address for the lfr-tunnel-docker provider** (LDM-#2570). Since LDM-#2536 the sidecar elects its region at start, but the address printed was built from the bootstrap host and returned 404. LDM now asks the sidecar for the address it registered.

## [v2.27.0-pre.5] - 2026-11-30

### Fixed

- **A seed's OSGi state could hang startup, and nothing cleared it** (LDM-#2564). A 2026.q4.1 seed's OSGi state, built by a different build of the image, left Liferay waiting forever on `prism-theme`, `classic-theme` and `cms-theme`. It came back on every run, because each `ldm run` copies the project's `osgi/state` folder into the state volume. OSGi state now records the image ID it was built by (snapshots and seeds), and is restored only onto that same image; otherwise LDM skips it with a message and keeps the database.
- **`--clean-state` now works** on `ldm run` and `ldm start` (LDM-#2564). It was accepted but never passed to anything, and its body removed a volume name no project has. It now empties both the project's `osgi/state` folder and the live state volume.
- **`--vanilla` clears an existing project's seeded OSGi state** (LDM-#2564), not only `--persist-osgi` state.

## [v2.27.0-pre.4] - 2026-11-30

### Fixed

- **LDM never runs an lfr-tunnel client outside the approved folder** (LDM-#2562). A stale copy on `PATH` -- an old `runningpoc\bin` install, Homebrew, Scoop -- used to win over a good install in `~/liferay/lfr-tunnel/`, and LDM ran it with `-version` just to read its version, which is what SentinelOne blocks since the exclusions changed on 2026-11-25. The approved location is now checked before `PATH`, and any other copy is named and skipped, with the installer command and lfr-tunnel's guide to moving an older install. `ldm doctor` reports it without running anything, and warns when a stray copy on `PATH` would shadow a good install in your shell. An explicit `LDM_LFR_TUNNEL_BIN` / `lfr_tunnel_bin` outside the folder still runs, with a warning. All platforms.

## [v2.27.0-pre.3] - 2026-11-30

### Fixed

- **`--json` never prompts** (LDM-#2525). `ldm doctor --json` run outside a project stopped at the project picker, and with stdin closed (as in CI) printed "Aborted.", exited 130 and emitted no JSON. `--json` now implies `-y`, so doctor skips the project and prints its object.

### Changed

- **The verify scripts check `info --json` and `doctor --json`** (LDM-#2525): the documented keys, no credentials, and doctor run outside a project with stdin closed, its exit code agreeing with its status.

## [v2.27.0-pre.2] - 2026-11-30

### Fixed

- **A static client extension with a customised image keeps its container** (LDM-#2534). pre.1 stopped running a container for themes, favicons, spritemaps and custom elements, because the portal serves their files from the deployed zip. That holds only for the image the build generates (`FROM liferay/caddy` + `COPY static/ /public_html/`). An extension with its own `Caddyfile`, another base image or extra build steps serves more than the zip, so it now still runs as a service.

## [v2.27.0-pre.1] - 2026-11-30

### Added

- **`<project>.localhost` as a named host, with no sudo** (LDM-#2513). A `*.localhost` name resolves to the loopback address on its own (RFC 6761), so LDM edits the hosts file only for custom domains. A bare `--host-name myproj` becomes `myproj.localhost`, and `ldm fork` defaults to `<target>.localhost`.

- **Custom share domains, per project** (LDM-#2503). `ldm share start --domain <host>` requests a domain registered to you with `-domain`, for that project only. It needs Liferay Tunnel v1.52.12 or later; an older client is refused with an upgrade hint before anything is recorded. When the gateway refuses (409 taken, 403 not registered), LDM quotes its message. A custom domain inherited from `~/.ldmrc` is set aside with a warning rather than claimed by every project. The Docker sidecar provider does not support custom domains yet (LDM-#2543).

- **`--json` on `ldm info`, `ldm system doctor` and `ldm share status`** (LDM-#2525). The doctor's check details and hints are redacted, so the output is safe to paste into a ticket. Schemas are in the JSON output reference.

- **Exit code 6, "privileged step required"** (LDM-#2517). Under `-y`, a step that needs sudo stops (or, for cleanup commands, finishes the rest first) and exits 6 instead of prompting. With `--json` or `LDM_JSON=1`, a `privileged_step` JSON line names the step.

- **A share checks for the default admin login first** (LDM-#2526). If the instance still accepts the default credentials, an interactive share asks and `-y` exits 1. `--allow-default-credentials` overrides it. With the `lfr-tunnel-docker` provider, the sidecar starts only after the check passes, so a refused instance is never made public.

- **The share sidecar fails over between gateways** (LDM-#2536). On `lfr-tunnel` images v1.52.12 or later, the sidecar gets `LFT_CLIENT_BOOTSTRAP` and elects a region instead of being pinned to one gateway. Older tags and `:latest` keep `LFT_CLIENT_SERVER` (LDM-#2542).

### Changed

- **Static client extensions get no container** (LDM-#2534). Themes, favicons, CSS, spritemaps and custom elements are served by the portal, so only extensions that run a service (declared ports, a real runtime) get a sidecar. The same rule decides what `ldm package --stateless` slims and what `ldm dev` redeploys. Slimmed extensions in a stateless package no longer carry a `Dockerfile`.

- **`*.localhost` names do not turn on SSL automatically** (LDM-#2514); custom domains still do. mkcert is optional, and set up only when a project first uses SSL (LDM-#2515).

- **A plain `ldm start` no longer restarts a Docker-provider tunnel** (LDM-#2526). It prints a hint to run `ldm share start`; `ldm run` still re-shares after the credentials check.

### Fixed

- **The share health check no longer gives "connected" as a reason to stop a tunnel** (LDM-#2503). When the status lookup misses a tunnel the client reports as connected under this subdomain, the share is kept with a warning.

- **A `*.localhost` host name is not sent to the tunnel as `-target-host`**, and no longer lets the native provider through for a project on a remote node.

- **Verification scripts** (LDM-#2539, #2541). The isolated boot checks use a free port rather than 8080; the `.ldmp` round trip retries for up to three minutes and records `docker port` and curl evidence if it still does not serve; and the PowerShell failure capture keeps its line breaks.

## [v2.26.16] - 2026-11-25

### Added

- **Stateless packages** (LDM-#2493). `ldm package --stateless` builds an `.ldmp` that carries assets only: `deploy/`, configs, OSGi modules and client extensions, scripts, portal patches and the `client-extensions/` source tree. Importing one deploys it onto a new vanilla instance and skips the database, search and volume restores. A package without a `package_kind` is stateful, exactly as before. `ldm init-ci --stateless` generates a pipeline that packages this way.

- **Low-disk warning before a remote run** (LDM-#2145). `ldm run` against a remote target warns when the node's Docker engine has less than 3 GB free, and `ldm target status` shows a DISK FREE column.

- **A package carries the container hostname** (LDM-#2445). `container_hostname` is recorded in the manifest and applied on import.

- **OAuth client check after import** (LDM-#2446). When a sidecar's OAuth client ID has no match in the restored database, the import ends with a warning naming it, instead of the sidecar failing with 401s later.

- **`LDM_SEARCH_READY_TIMEOUT`** (LDM-#2109) sets, in seconds, how long LDM waits for shared search to become ready. The default is still 5 minutes.

### Changed

- **The global infrastructure stack runs as Compose project `ldm-infra`** (LDM-#2244), with LDM ownership labels. A stack running under the old `resources` name is migrated automatically.

- **An existing project is told once when its mode disagrees with an explicit default** (LDM-#2256), instead of silently keeping its own.

- **The samples pack is refreshed and checksummed** (LDM-#2491), and its manifest is read as JSON (LDM-#2492).

### Fixed

- **`ldm share` shows the client's current log** (LDM-#2502). It read the pre-move `~/.lfr-tunnel/client-<sub>.log`, so a failed share printed a stale log or none. LDM now follows the `[Client] Logs:` path the client prints, then `~/.lfr-tunnel/logs/`, then the old path, and names the file and its modification time.

- **A client below the gateway's `min_version` warns instead of refusing** (LDM-#2504), matching the gateway's 14-day grace period.

- **The Docker share sidecar no longer stores its token in `.env`** (LDM-#2505). The token is passed from the keyring at start, and an existing `LFT_CLIENT_TOKEN` line is removed with a notice. The sidecar always gets a gateway: the one you pinned, else the one its share domain resolves to.

- **The share sidecar's version check uses the published image name** (LDM-#2506), `peterjrichards/lfr-tunnel`.

- **Tunnel lifecycle hooks are registered** (LDM-#2507). The first `ldm share start` adds LDM's hooks to `~/.lfr-tunnel/config.yaml`, says so once, and never replaces a hook you set.

- **Stateless packages ship each client extension once** (LDM-#2493). A non-container extension's expanded folder now carries only its descriptors; the zip carries the rest.

- **Site initializers in a stateless package deploy after the portal is ready** (LDM-#2493). They are stored in `.ldm/deferred-client-extensions/`, which every LDM since v2.23.0 deploys once Liferay is healthy. That includes `--samples` on v2.26.x, and site initializers parked before the publisher's portal was ready are no longer left out.

- **The `ldm init-ci` workflow installs LDM** (LDM-#2493). It ran `pip install liferay-docker-manager`, which is not on PyPI. It now downloads the release binary and verifies it against `checksums.txt`.

- **Fragment overrides reach the live page through the Headless API** (LDM-#2427). LDM writes the published spec only and never calls `/publish`. On 2025.Q1 to 2026.Q3 it sets `feature.flag.LPD-35443` and `feature.flag.LPD-74328`. A refused update is now a warning carrying Liferay's reason, not a silent fall-through to SQL.

- **No more 300-second retry on 2026.Q4.0** (LDM-#2497). A refused page-element update is treated as final: LDM warns once, makes one legacy attempt, then uses SQL.

- **`fix-hosts` suggestions run as printed** (LDM-#2496). LDM suggested one command with several hostnames, which the parser rejected. It now suggests `ldm fix-hosts <project>`, or one command per hostname.

- **The `--database-mode` suggestion names the real flag** (LDM-#2488). It said `--db-mode`.

- **`ldm dev-setup --help` prints help** (LDM-#2477) instead of running the bootstrap.

- **Documented commands parse** (LDM-#2149). Every `ldm` command in the docs is now checked against the real parser, and the 11 that failed are corrected.

- **A stateless package can no longer silently lose `deploy/`** (LDM-#2493). Liferay's auto-deploy consumes `deploy/` at boot, so packaging a linked project after `ldm run` shipped without its fragment collections. `ldm package --stateless` now refuses and names the missing files; package before booting (`ldm link --no-run`, then `ldm package --stateless`).

- **`ldm system init-ci --stateless` never boots Liferay** (LDM-#2493). The generated workflow links with `--no-run --build` and packages straight away, so it needs no licence and no wait. The stateful workflow is unchanged.

- **`ldm link --build` builds before it links.** The workspace was synced before the build, so on a clean checkout nothing built was linked. This was a regression in both kinds of workflow.

- **`ldm link` no longer copies build intermediates and fragments into `client-extensions/`.** A recursive glob picked up every `build/` zip, such as each site initializer's `site-initializer.zip`, which collide on that name, and copied fragment collections where nothing deploys them. Fragments still go to `deploy/`, and extensions to `osgi/client-extensions/`. Projects linked with pre.1 keep the stray zips until they are re-linked.

- **`ldm link --db` is recorded without a run.** A project linked with `--no-run` had no database engine in its metadata, so its package declared `db_type: null`.

- **A workspace's `scripts/` is called out** (LDM-#2533). Liferay's entrypoint executes the project's `scripts/` inside the container. `ldm link` and `ldm import` now warn and name each file copied there, and `ldm package` warns about every script it ships.

- **A custom vanity `share_domain` is not requested from the tunnel** (LDM-#2503). Liferay Tunnel serves a custom domain as the whole hostname, one tunnel at a time, so passing it to every share broke them. Shares come up on `<subdomain>.<default gateway>`, as in v2.26.15. Per-project custom domains follow in v2.27.0.

## [v2.26.16-pre.3] - 2026-11-24

### Fixed

- **Sharing with a custom vanity `share_domain` works again** (LDM-#2503). pre.1 began passing the vanity domain to the tunnel with `-domain`. Liferay Tunnel serves a custom domain as the whole hostname, one tunnel at a time, so the tunnel came up on the bare domain while LDM announced `<project>.<domain>`. LDM's health check then could not find the tunnel and stopped it. LDM no longer requests the vanity domain, and the tunnel comes up on `<subdomain>.<default gateway>` as before this release. Per-project custom domains are tracked in LDM-#2503.

## [v2.26.16-pre.2] - 2026-11-24

### Fixed

- **The Docker share sidecar starts again** (LDM-#2505). pre.1 stopped giving the `lfr-tunnel-docker` sidecar a gateway unless you pinned one, but the published image has none built in, so the sidecar exited at startup with "No tunnel server configured". It now always gets one: the gateway you pinned, else the one its share domain resolves to. The token still never goes into `.env`.
- **A stateless package can no longer silently lose `deploy/`** (LDM-#2493). Liferay's auto-deploy consumes `deploy/` at boot, so packaging a linked project after `ldm run` shipped without its fragment collections. `ldm package --stateless` now refuses and names the missing files; package before booting (`ldm link --no-run`, then `ldm package --stateless`).
- **`ldm system init-ci --stateless` never boots Liferay** (LDM-#2493). The generated workflow links with `--no-run --build` and packages straight away, so it needs no licence and no wait. The stateful workflow is unchanged.
- **`ldm link --build` builds before it links.** The workspace was synced before the build, so on a clean checkout nothing built was linked. This was a regression in both kinds of workflow.
- **`ldm link` no longer copies build intermediates and fragments into `client-extensions/`.** A recursive glob picked up every `build/` zip, such as each site initializer's `site-initializer.zip`, which collide on that name, and copied fragment collections where nothing deploys them. Fragments still go to `deploy/`, and extensions to `osgi/client-extensions/`. Projects linked with pre.1 keep the stray zips until they are re-linked.
- **`ldm link --db` is recorded without a run.** A project linked with `--no-run` had no database engine in its metadata, so its package declared `db_type: null`.
- **A workspace's `scripts/` is called out** (LDM-#2533). Liferay's entrypoint executes the project's `scripts/` inside the container. `ldm link` and `ldm import` now warn and name each file copied there, and `ldm package` warns about every script it ships.

## [v2.26.16-pre.1] - 2026-11-24

### Added

- **Stateless packages** (LDM-#2493). `ldm package --stateless` builds an `.ldmp` that carries assets only: `deploy/`, configs, OSGi modules and client extensions, scripts, portal patches and the `client-extensions/` source tree. Importing one deploys it onto a new vanilla instance and skips the database, search and volume restores. A package without a `package_kind` is stateful, exactly as before. `ldm init-ci --stateless` generates a pipeline that packages this way.
- **Low-disk warning before a remote run** (LDM-#2145). `ldm run` against a remote target warns when the node's Docker engine has less than 3 GB free, and `ldm target status` shows a DISK FREE column.
- **A package carries the container hostname** (LDM-#2445). `container_hostname` is recorded in the manifest and applied on import.
- **OAuth client check after import** (LDM-#2446). When a sidecar's OAuth client ID has no match in the restored database, the import ends with a warning naming it, instead of the sidecar failing with 401s later.
- **`LDM_SEARCH_READY_TIMEOUT`** (LDM-#2109) sets, in seconds, how long LDM waits for shared search to become ready. The default is still 5 minutes.

### Changed

- **The global infrastructure stack runs as Compose project `ldm-infra`** (LDM-#2244), with LDM ownership labels. A stack running under the old `resources` name is migrated automatically.
- **An existing project is told once when its mode disagrees with an explicit default** (LDM-#2256), instead of silently keeping its own.
- **The samples pack is refreshed and checksummed** (LDM-#2491), and its manifest is read as JSON (LDM-#2492).

### Fixed

- **`ldm share` shows the client's current log** (LDM-#2502). It read the pre-move `~/.lfr-tunnel/client-<sub>.log`, so a failed share printed a stale log or none. LDM now follows the `[Client] Logs:` path the client prints, then `~/.lfr-tunnel/logs/`, then the old path, and names the file and its modification time.
- **A vanity `share_domain` is requested from the tunnel** (LDM-#2503). LDM announced `<sub>.<vanity>` and pinned it as `web.server.host` but never passed `-domain`, so the tunnel served `<sub>.lfr-demo.se`. Native shares now pass `-domain`, and the Docker sidecar gets `LFT_CLIENT_CUSTOM_DOMAIN`.
- **A client below the gateway's `min_version` warns instead of refusing** (LDM-#2504), matching the gateway's 14-day grace period.
- **The Docker share sidecar no longer stores its token in `.env` or pins one gateway** (LDM-#2505). The token is passed from the keyring at start, and an existing `LFT_CLIENT_TOKEN` line is removed with a notice. `LFT_CLIENT_SERVER` is set only when you name a gateway.
- **The share sidecar's version check uses the published image name** (LDM-#2506), `peterjrichards/lfr-tunnel`.
- **Tunnel lifecycle hooks are registered** (LDM-#2507). The first `ldm share start` adds LDM's hooks to `~/.lfr-tunnel/config.yaml`, says so once, and never replaces a hook you set.
- **Stateless packages ship each client extension once** (LDM-#2493). A non-container extension's expanded folder now carries only its descriptors; the zip carries the rest.
- **Site initializers in a stateless package deploy after the portal is ready** (LDM-#2493). They are stored in `.ldm/deferred-client-extensions/`, which every LDM since v2.23.0 deploys once Liferay is healthy. That includes `--samples` on v2.26.x, and site initializers parked before the publisher's portal was ready are no longer left out.
- **The `ldm init-ci` workflow installs LDM** (LDM-#2493). It ran `pip install liferay-docker-manager`, which is not on PyPI. It now downloads the release binary and verifies it against `checksums.txt`.
- **Fragment overrides reach the live page through the Headless API** (LDM-#2427). LDM writes the published spec only and never calls `/publish`. On 2025.Q1 to 2026.Q3 it sets `feature.flag.LPD-35443` and `feature.flag.LPD-74328`. A refused update is now a warning carrying Liferay's reason, not a silent fall-through to SQL.
- **No more 300-second retry on 2026.Q4.0** (LDM-#2497). A refused page-element update is treated as final: LDM warns once, makes one legacy attempt, then uses SQL.
- **`fix-hosts` suggestions run as printed** (LDM-#2496). LDM suggested one command with several hostnames, which the parser rejected. It now suggests `ldm fix-hosts <project>`, or one command per hostname.
- **The `--database-mode` suggestion names the real flag** (LDM-#2488). It said `--db-mode`.
- **`ldm dev-setup --help` prints help** (LDM-#2477) instead of running the bootstrap.
- **Documented commands parse** (LDM-#2149). Every `ldm` command in the docs is now checked against the real parser, and the 11 that failed are corrected.

## [v2.26.15] - 2026-11-23

### Fixed

- **`ldm system prune` no longer removes other people's containers on a shared node** (LDM-#2459). On a remote target it judged "orphans" against this machine's project list, so every project started from another machine looked orphaned. `-y` or `--all` then force-removed its containers and deleted its search snapshots. On a remote target (`--node`, or a default set with `ldm target use`), the orphaned-container, search-snapshot and stray-helper sweeps are now skipped with a warning, and `--all` no longer agrees to removing OSGi-state volumes there. `ldm -y system prune --images --node <target>` is safe on a shared node. Local behaviour is unchanged.
- **`ldm quickstart` works on a fresh machine** (LDM-#2471). v2.26.14 provisioned shared search before the `liferay-net` Docker network existed, so the first quickstart failed with exit 125. Shared search now creates the network itself.
- **A package no longer carries licences placed under `files/`** (LDM-#2443). `files/` is copied over `/opt/liferay` when the container starts, so these files were delivered just like their top-level counterparts: keys in `files/deploy/` or `files/osgi/modules/`, `files/data/license/`, and `.lpkg` products in `files/deploy/` or `files/osgi/marketplace/`. They are now left out and listed the same way. `ldm package` also lists the `scripts/` it ships, which run in the importer's container, and warns about any that mention a licence or routes. The release verification bundle leaves out any licence in `common/`, whatever its name.
- **A sidecar-search project loses the shared-search connection config** (LDM-#2458). The delete looked for the common file's `-REMOTE` name, not the project's copy, so `ElasticsearchConnectionConfiguration.config` stayed and kept pointing at `liferay-search-global`.
- **`ldm doctor`'s help links work** (LDM-#2476). 34 links pointed at pages or headings that no longer exist; a test now checks every link LDM prints. `docs/how-to/e2e_testing.md` documented flags that do not exist and a teardown that destroys every project; its commands are corrected.

## [v2.26.15-pre.1] - 2026-11-20

### Fixed

- **`ldm system prune` no longer removes other people's containers on a shared node** (LDM-#2459). On a remote target it judged "orphans" against this machine's project list, so every project started from another machine looked orphaned. `-y` or `--all` then force-removed its containers and deleted its search snapshots. On a remote target (`--node`, or a default set with `ldm target use`), the orphaned-container, search-snapshot and stray-helper sweeps are now skipped with a warning, and `--all` no longer agrees to removing OSGi-state volumes there. `ldm -y system prune --images --node <target>` is safe on a shared node. Local behaviour is unchanged.
- **`ldm quickstart` works on a fresh machine** (LDM-#2471). v2.26.14 provisioned shared search before the `liferay-net` Docker network existed, so the first quickstart failed with exit 125. Shared search now creates the network itself.
- **A package no longer carries licences placed under `files/`** (LDM-#2443). `files/` is copied over `/opt/liferay` when the container starts, so these files were delivered just like their top-level counterparts: keys in `files/deploy/` or `files/osgi/modules/`, `files/data/license/`, and `.lpkg` products in `files/deploy/` or `files/osgi/marketplace/`. They are now left out and listed the same way. `ldm package` also lists the `scripts/` it ships, which run in the importer's container, and warns about any that mention a licence or routes. The release verification bundle leaves out any licence in `common/`, whatever its name.
- **A sidecar-search project loses the shared-search connection config** (LDM-#2458). The delete looked for the common file's `-REMOTE` name, not the project's copy, so `ElasticsearchConnectionConfiguration.config` stayed and kept pointing at `liferay-search-global`.
- **`ldm doctor`'s help links work** (LDM-#2476). 34 links pointed at pages or headings that no longer exist; a test now checks every link LDM prints. `docs/how-to/e2e_testing.md` documented flags that do not exist and a teardown that destroys every project; its commands are corrected.

## [v2.26.14] - 2026-11-20

### Added

- **A fixed container hostname: `ldm run --container-hostname <name>` and `ldm config container-hostname`** (LDM-#2445). Docker gives a container its ID as hostname, so it changed on every recreate, and host-locked Marketplace activation keys (such as Digital Sales Room) failed after any regeneration. The hostname is saved to the project, rendered into the compose file, and checked after start-up (exit 3 on a mismatch). One label only for now: lowercase letters, digits and hyphens, no dots. Packages do not carry it yet.
- **`ldm system init-ci --setup-step` and `--verify-step`** (LDM-#2447). Run a demo's own setup and verification scripts between "Liferay is up" and "package", in order; a failing step publishes nothing.
- **`ldm config common-config-policy`** (LDM-#2424), the per-project form of the new setting below.

### Changed

- **A project's edit to a shared `.config`/`.cfg` is now kept by default** (LDM-#2424). Files copied from `common/` used to be overwritten on every `ldm run`, silently discarding edits made in the project. The new cascading setting `common_config_policy` decides: `protect` (default) keeps the edited copy and warns when a newer `common/` version was not applied; `warn` replaces it and says so; `overwrite` restores the old silent behaviour. Set it with `ldm defaults common_config_policy <value>`, or per project with `ldm config common-config-policy <value> <project>`. Files copied by earlier versions are replaced once, with a warning if they differed. The Elasticsearch connection config follows the same setting, and a kept copy is checked for the keys shared search needs.
- **`~/.ldm/common` is the only global settings folder** (LDM-#2451). On Linux, a workspace `common/` anywhere under `/home/` was treated as global and silently replaced `~/.ldm/common/portal-ext.properties`. After upgrading, settings there that were ignored start reaching existing projects, and its `# !important` keys start winning over workspace values. Keys earlier syncs already wrote into a project still count as project values.
- **`ldm system init-ci` scaffolds `ldm link . --no-monitor --build`** (LDM-#2447), the documented workspace entry point, instead of `ldm import .`. It passes the project name to every command and always stops the environment at the end. Regenerate existing workflows to pick this up.
- **`ldm init-common` always fills `~/.ldm/common`** (LDM-#2452). On a first run it used to create `./common` in whatever directory you were in. Doctor's "Global Config" row is now "Shared Config (common/)" and shows the path (LDM-#2193).

### Fixed

- **A package carries the project's portal patches** (LDM-#2444). `portal-patches/` was left out of snapshots and packages, so an import booted stock portal jars against a database built with the patched ones, with no warning. `ldm package` lists the patches it ships, and `ldm import` refuses a package built for a different Liferay quarter before anything is created (`--force-portal-patches` overrides).
- **After importing a package, LDM tells you where your own DXP key goes** (LDM-#2443). `ldm doctor` and the first `ldm run` name the project's `deploy/` folder and `~/.ldm/common/`. CE projects no longer show the licence as "Missing".
- **The project name `resources` is refused** (LDM-#2457). LDM's shared infrastructure stack uses that Compose project name, so starting a project called `resources` would have removed the Traefik proxy for every project.

## [v2.26.14-pre.2] - 2026-11-19

This pre-release is v2.26.14-pre.1 plus the upgrade notes, so the banner shown after upgrading can be checked during verification. pre.1 was not verified separately.

### Added

- **Upgrade notes for 2.26.14.** After upgrading, LDM shows what changed: edited shared configs are now kept, `~/.ldm/common` settings reach Linux projects, packages carry portal patches, and containers can have a fixed hostname.

## [v2.26.14-pre.1] - 2026-11-19

### Added

- **A fixed container hostname: `ldm run --container-hostname <name>` and `ldm config container-hostname`** (LDM-#2445). Docker gives a container its ID as hostname, so it changed on every recreate, and host-locked Marketplace activation keys (such as Digital Sales Room) failed after any regeneration. The hostname is saved to the project, rendered into the compose file, and checked after start-up (exit 3 on a mismatch). One label only for now: lowercase letters, digits and hyphens, no dots. Packages do not carry it yet.
- **`ldm system init-ci --setup-step` and `--verify-step`** (LDM-#2447). Run a demo's own setup and verification scripts between "Liferay is up" and "package", in order; a failing step publishes nothing.
- **`ldm config common-config-policy`** (LDM-#2424), the per-project form of the new setting below.

### Changed

- **A project's edit to a shared `.config`/`.cfg` is now kept by default** (LDM-#2424). Files copied from `common/` used to be overwritten on every `ldm run`, silently discarding edits made in the project. The new cascading setting `common_config_policy` decides: `protect` (default) keeps the edited copy and warns when a newer `common/` version was not applied; `warn` replaces it and says so; `overwrite` restores the old silent behaviour. Set it with `ldm defaults common_config_policy <value>`, or per project with `ldm config common-config-policy <value> <project>`. Files copied by earlier versions are replaced once, with a warning if they differed. The Elasticsearch connection config follows the same setting, and a kept copy is checked for the keys shared search needs.
- **`~/.ldm/common` is the only global settings folder** (LDM-#2451). On Linux, a workspace `common/` anywhere under `/home/` was treated as global and silently replaced `~/.ldm/common/portal-ext.properties`. After upgrading, settings there that were ignored start reaching existing projects, and its `# !important` keys start winning over workspace values. Keys earlier syncs already wrote into a project still count as project values.
- **`ldm system init-ci` scaffolds `ldm link . --no-monitor --build`** (LDM-#2447), the documented workspace entry point, instead of `ldm import .`. It passes the project name to every command and always stops the environment at the end. Regenerate existing workflows to pick this up.
- **`ldm init-common` always fills `~/.ldm/common`** (LDM-#2452). On a first run it used to create `./common` in whatever directory you were in. Doctor's "Global Config" row is now "Shared Config (common/)" and shows the path (LDM-#2193).

### Fixed

- **A package carries the project's portal patches** (LDM-#2444). `portal-patches/` was left out of snapshots and packages, so an import booted stock portal jars against a database built with the patched ones, with no warning. `ldm package` lists the patches it ships, and `ldm import` refuses a package built for a different Liferay quarter before anything is created (`--force-portal-patches` overrides).
- **After importing a package, LDM tells you where your own DXP key goes** (LDM-#2443). `ldm doctor` and the first `ldm run` name the project's `deploy/` folder and `~/.ldm/common/`. CE projects no longer show the licence as "Missing".
- **The project name `resources` is refused** (LDM-#2457). LDM's shared infrastructure stack uses that Compose project name, so starting a project called `resources` would have removed the Traefik proxy for every project.

## [v2.26.13] - 2026-11-19

### Added

- **`ldm package --include-marketplace`** (LDM-#2443). Ships Marketplace products (`.lpkg`) in a package, which is now left out by default. Use it only when their licence allows redistribution.
- **An exit-code reference** (LDM-#2428). `docs/reference/exit_codes.md` and a new EXIT STATUS section in `man ldm` give the codes scripts can branch on. They also note that code 5 is returned only with `-y`, and list the commands with notable codes.

### Changed

- **The routes contract is documented for client-extension developers** (LDM-#2152). The new `docs/explanation/routes-tree.md` covers which container mounts which part of `routes/`, the variables LDM sets, how each extension's directory is named, and when the tree is filled.
- **Sharing configuration through `~/.ldm/common/` is documented** (Refs LDM-#2193). A new how-to, `docs/how-to/share_configuration.md`, and corrections to the reference on when the sync runs and which files it copies.

### Fixed

- **A package no longer hands out the publisher's licences, Marketplace products or client-extension credentials** (LDM-#2443, LDM-#2446). `ldm package` now leaves out the DXP and Marketplace activation keys, any `.lpkg` products, and `routes/` (the OAuth client IDs and secrets and the DXP host), and names each file it leaves out. A local snapshot still keeps everything. `ldm import` warns when an older package still contains any of it.
- **`ldm quickstart` and package imports work on a machine that has never had shared search** (LDM-#2434). A local restore now provisions shared search first, the way `ldm run` does, instead of stopping with exit code 3.
- **`ldm wait` on a project that is not running fails at once** (LDM-#2429), with exit code 1, instead of waiting about four minutes and printing "Liferay ready" from the stopped run's logs.
- **`ldm db query` tells a failed query from an empty result** (LDM-#2431). A rejected query now exits with code 1 and shows the database's error; an empty result prints `(0 rows)`, or `[]` in JSON. `ldm db reset-admin` no longer reports success when the database rejects the reset.
- **A command that stops with an error no longer crashes Python as it exits** (LDM-#2432), which showed as "Fatal Python error: _enter_buffered_busy", exit code 134, and on macOS a "Python quit unexpectedly" dialog.
- **The trace log no longer records credentials** (LDM-#2437). Every line of `~/.ldm/last-command.log` is now redacted, and the recorded command line masks credential-shaped values.

The verification scripts also gained a working `-Keep` on PowerShell (Refs LDM-#2262), and the reclaim matrix in the docs is now generated from the code (LDM-#2151). Neither ships in the binary.

## [v2.26.13-pre.2] - 2026-11-19

This pre-release includes everything in v2.26.13-pre.1, which was not verified separately.

### Added

- **`ldm package --include-marketplace`** (LDM-#2443). Ships Marketplace products (`.lpkg`) in a package, which is now left out by default. Use it only when their licence allows redistribution.
- **An exit-code reference** (LDM-#2428). `docs/reference/exit_codes.md` and a new EXIT STATUS section in `man ldm` give the codes scripts can branch on. They also note that code 5 is returned only with `-y`, and list the commands with notable codes.

### Changed

- **The routes contract is documented for client-extension developers** (LDM-#2152). The new `docs/explanation/routes-tree.md` covers which container mounts which part of `routes/`, the variables LDM sets, how each extension's directory is named, and when the tree is filled. Until now this lived only in agent notes.

### Fixed

- **A package no longer hands out the publisher's licences, Marketplace products or client-extension credentials** (LDM-#2443, LDM-#2446). An `.ldmp` used to carry the DXP and Marketplace activation keys from `deploy/`, `osgi/modules/` and `data/license/`, any `.lpkg` products, and `routes/`, which holds the OAuth client IDs and secrets and the DXP host the publisher's Liferay wrote for its client extensions. `ldm package` now leaves all of these out and names each file. A local snapshot still keeps everything, so `ldm restore` on the same machine brings a licensed project back licensed. `ldm import` warns when a package made before this release still contains any of it.
- **`ldm wait` on a project that is not running fails at once** (LDM-#2429). On a stopped container it used to wait about four minutes, then print "Liferay ready" from the stopped run's logs. It now exits with code 1 and says to start the project with `ldm start` or `ldm run`.
- **`ldm db query` tells a failed query from an empty result** (LDM-#2431). A query the database rejected used to print nothing and exit 0, exactly like a query that matched no rows. A failed query now exits with code 1 and shows the database's error. An empty result prints `(0 rows)`, or `[]` in JSON. `ldm db reset-admin` no longer reports success when the database rejects the reset.

## [v2.26.13-pre.1] - 2026-11-19

### Fixed

- **`ldm quickstart` and package imports work on a machine that has never had shared search** (LDM-#2434). Since v2.26.11, a restore started shared search before clearing indices, but refused when the `liferay-search-global` container did not exist. So `ldm quickstart aica` on a fresh machine, or a fresh CI runner, stopped with exit code 3: "This project uses shared search, but the 'liferay-search-global' container does not exist." A local restore now provisions shared search first, the way `ldm run` does. A container that exists but will not start still stops the restore with exit code 3 before anything is reset. `ldm start`, and restores on a remote target, keep the refusal.
- **A command that stops with an error no longer crashes Python as it exits** (LDM-#2432). LDM checks for a newer version on a background thread. When a command ended early with an error while that thread was writing output, Python could abort with "Fatal Python error: _enter_buffered_busy" and exit code 134, instead of the error and its exit code. On macOS each one also showed a "Python quit unexpectedly" dialog. LDM now stops that thread writing before it exits, and skips the version check entirely in CI.
- **The trace log no longer records credentials** (LDM-#2437). `~/.ldm/last-command.log`, the file users attach to bug reports, redacted messages LDM printed, but not other lines: messages from Python's `logging`, tracebacks, and other direct trace output were written as given, and the header recorded the full command line. Every trace-log line is now redacted. The command line also masks the value after a credential-shaped setting, such as `ldm config admin_password <value>`, and a `-p<password>` flag.

## [v2.26.12] - 2026-11-18

### Added

- **`ldm doctor` warns when a config-node microservice's `LCP.json` does not set `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES`** (LDM-#2407). config-node's `lxcConfig.oauthApplication(erc)` resolves only the ERCs listed in that variable, and neither DXP nor LDM writes it. Without it, config-node 0.4.1 fails with an unhelpful TypeError. The warning shows the exact line to add. It appears only for a microservice (an `LCP.json` and a `Dockerfile`, not a `Job`) that depends on `@rotty3000/config-node` or `@liferay/client-extension` and declares an OAuth application, and only when the variable is absent. `ldm import`, `link` and `init-from` give the same warning, and it can never fail an import.

### Changed

- **`release.py --promote` refuses a patch release that has no upgrade notes of its own** (LDM-#2412), so a patch can no longer ship showing an older version's notes.

- **The verification reports already in the repository are anonymized** (Refs LDM-#2410). v2.26.11 stopped new reports being archived with home-directory paths. This removes the user names from the 96 reports archived before that.

### Fixed

- **`ldm wait` no longer times out because the host slept or the Docker VM was suspended** (LDM-#2413). The readiness timeout ran on the wall clock, so a MacBook that slept mid-boot used up the whole 600 s and LDM reported "Liferay failed to become healthy". A gap of more than 60 s between polls is now treated as a suspension and excluded from the timeout, with one warning naming how long it lasted. At most `max(1 h, timeout)` is excluded, so a wedged Docker daemon still times out rather than hanging automation.

- **The post-upgrade check on Windows no longer fails with `PYI-10120: Failed to load Python DLL`** (LDM-#2411). The updater inherited the old `ldm.exe`'s PyInstaller environment, which pointed the new binary at a runtime folder that had already been deleted. The upgrade itself always succeeded. This takes effect from the upgrade *out of* this release, because the updater is written by the version you upgrade from.

- **The upgrade banner shows only the notes for the version you installed** (LDM-#2412). A patch with no notes of its own showed the minor's notes as new, as v2.26.10 did, and a pre-release never matched its own notes. Notes are now looked up by the exact version, then the version without its `-pre.N` suffix, and the minor's notes only for an `X.Y.0` release. The 2.26 note for LDM-#1944 wrongly said the config tree was "still blocked"; it now says `UMASK=0022` fixed it.

## [v2.26.12-pre.1] - 2026-11-18

### Added

- **`ldm doctor` warns when a config-node microservice's `LCP.json` does not set `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES`** (LDM-#2407). config-node's `lxcConfig.oauthApplication(erc)` resolves only the ERCs listed in that variable, and neither DXP nor LDM writes it. Without it, config-node 0.4.1 fails with an unhelpful TypeError. The warning shows the exact line to add. It appears only for a microservice (an `LCP.json` and a `Dockerfile`, not a `Job`) that depends on `@rotty3000/config-node` or `@liferay/client-extension` and declares an OAuth application, and only when the variable is absent. `ldm import`, `link` and `init-from` give the same warning, and it can never fail an import.

### Fixed

- **`ldm wait` no longer times out because the host slept or the Docker VM was suspended** (LDM-#2413). The readiness timeout ran on the wall clock, so a MacBook that slept mid-boot used up the whole 600 s and LDM reported "Liferay failed to become healthy". A gap of more than 60 s between polls is now treated as a suspension and excluded from the timeout, with one warning naming how long it lasted. At most `max(1 h, timeout)` is excluded, so a wedged Docker daemon still times out rather than hanging automation.
- **The post-upgrade check on Windows no longer fails with `PYI-10120: Failed to load Python DLL`** (LDM-#2411). The updater inherited the old `ldm.exe`'s PyInstaller environment, which pointed the new binary at a runtime folder that had already been deleted. The upgrade itself always succeeded. This takes effect from the upgrade *out of* this release, because the updater is written by the version you upgrade from.
- **The upgrade banner shows only the notes for the version you installed** (LDM-#2412). A patch with no notes of its own showed the minor's notes as new, as v2.26.10 did, and a pre-release never matched its own notes. Notes are now looked up by the exact version, then the version without its `-pre.N` suffix, and the minor's notes only for an `X.Y.0` release. The 2.26 note for LDM-#1944 wrongly said the config tree was "still blocked"; it now says `UMASK=0022` fixed it.

### Changed

- **`release.py --promote` refuses a patch release that has no upgrade notes of its own** (LDM-#2412), so a patch can no longer ship showing an older version's notes.
- **The verification reports already in the repository are anonymized** (Refs LDM-#2410). v2.26.11 stopped new reports being archived with home-directory paths. This removes the user names from the 96 reports archived before that.

## [v2.26.11] - 2026-11-17

### Fixed

- **Signing in through an `lfr-tunnel` share no longer redirects to `https://127.0.0.1/`** (LDM-#2398). `ldm share start` now starts the client with `-preserve-host`, as the `lfr-tunnel-docker` sidecar already did.

- **`ldm config env -s <service>` refuses a service other than Liferay**, rather than setting the variable on the Liferay container (LDM-#2384). The refusal names the `<SERVICE_ID>_<KEY>=<value> ldm run` form that reaches a client extension. This was v2.26.10's known issue.

- **`ldm version` reports the running binary's version** when run inside an LDM checkout (LDM-#2381). This was v2.26.10's known issue.

- **`ldm restart` says Liferay is still starting** and names `ldm wait <project>` (LDM-#2391). It returns when the containers are back, not when the portal serves; its timing is unchanged.

- **`ldm wait` no longer prints urllib3's `InsecureRequestWarning`** from its readiness probe of the local proxy (LDM-#2393).

- **Snapshot and import name the keys they strip at default verbosity** (LDM-#2376), and a fragment change that needs a restart names `ldm restart <project>` even under `--quiet`.

- **Verbose and dry-run output no longer shows `-ports` as `-p[REDACTED]`** (LDM-#2399).

- **A restore starts shared search before clearing this project's indices** (LDM-#2392). With shared search stopped, after a Docker VM restart for instance, `ldm restore` and `ldm quickstart --replace` warned and kept the previous build's documents. If shared search cannot be started, the restore now stops with exit code 3 before resetting anything.

- **A search index that cannot answer a search fails the command with exit code 3** (LDM-#2316). After a restore, LDM schedules the reindex and then exits rather than reporting "Restore complete.". `ldm run` and `ldm wait` make the same check when the portal becomes ready, because the same dead index has appeared on a fresh boot. Both name the index and the fix. The cause is still under investigation.

- **On Windows, the upgrade window stays open long enough to read** (LDM-#2327). It runs the post-upgrade `doctor` in the same window, then closes after 60 seconds or when you press a key. You will see this from the upgrade *after* the one that installs it.

- **`ldm share start --ports <port>` works for a project that is not on 8080** (LDM-#2408). Every released `lfr-tunnel` client checks port 8080 to decide whether the tunnel is healthy, whatever `--ports` says. So the check never passed, and LDM stopped a working tunnel after 10 seconds, reporting "Local target port 8080 is not responsive". Once the client reports the tunnel connected, authenticated and leased, LDM now checks the port you asked for itself. With the next `lfr-tunnel` release, which checks every port, a second port that is still starting is a warning rather than a failed share.

- **A tunnel health failure names the port that is down,** not always 8080 (LDM-#2408).

### Security

- **`ldm share start` no longer leaves the tunnel client to choose a port when it knows the project** (LDM-#2397). Without `--ports`, LDM passed no port and the client auto-discovered one. Discovery takes any Liferay or LDM container on host port 80, 443, 8080 or 3000, so a project on another port was never chosen, but a *different* project on 8080, or LDM's global proxy, could be published under the URL LDM announced. LDM now passes the project's own port, as `ldm run --share` always has, and prints which port it shares and why.

- **`ldm share start` no longer lets an `LCP.json` bypass the project's own port** (LDM-#2408). LDM read ports from a project's `LCP.json` before the project's own port, and passed Liferay Cloud's port objects to the tunnel client as unreadable text. The client discarded them and auto-discovered a port, which is the path where a different project, or LDM's global proxy, could be published (LDM-#2397). A project now always shares its own port. An `LCP.json` in the current directory is used only when there is no LDM project, and its port numbers are now read correctly.

### Documentation

- **Client extensions: OAuth scopes on objects** (LDM-#2297). The note now explains that Liferay resolves an application's scopes only when it registers, which is before a batch extension has imported the object. LDM's deferred site initializer is what triggers the second, correct registration; it does not cause the missing scope.

### Internal

- **On Windows, the PowerShell window now closes after a verification run** (LDM-#2389). The tray check stopped `ldm.exe` but left its child process attached to the console; it now stops the whole process tree. This was v2.26.10's known issue.

- This cycle's E2E deferrals, and the reason for each, are recorded in LDM-#2405.

## [v2.26.11-pre.2] - 2026-11-17

### Security

- **`ldm share start` no longer lets an `LCP.json` bypass the project's own port** (LDM-#2408). LDM read ports from a project's `LCP.json` before the project's own port, and passed Liferay Cloud's port objects to the tunnel client as unreadable text. The client discarded them and auto-discovered a port, which is the path where a different project, or LDM's global proxy, could be published (LDM-#2397). A project now always shares its own port. An `LCP.json` in the current directory is used only when there is no LDM project, and its port numbers are now read correctly.

### Fixed

- **`ldm share start --ports <port>` works for a project that is not on 8080** (LDM-#2408). Every released `lfr-tunnel` client checks port 8080 to decide whether the tunnel is healthy, whatever `--ports` says. So the check never passed, and LDM stopped a working tunnel after 10 seconds, reporting "Local target port 8080 is not responsive". Once the client reports the tunnel connected, authenticated and leased, LDM now checks the port you asked for itself. With the next `lfr-tunnel` release, which checks every port, a second port that is still starting is a warning rather than a failed share.
- **A tunnel health failure names the port that is down,** not always 8080 (LDM-#2408).

## [v2.26.11-pre.1] - 2026-11-17

### Security

- **`ldm share start` no longer leaves the tunnel client to choose a port when it knows the project** (LDM-#2397). Without `--ports`, LDM passed no port and the client auto-discovered one. Discovery takes any Liferay or LDM container on host port 80, 443, 8080 or 3000, so a project on another port was never chosen, but a *different* project on 8080, or LDM's global proxy, could be published under the URL LDM announced. LDM now passes the project's own port, as `ldm run --share` always has, and prints which port it shares and why.

### Fixed

- **Signing in through an `lfr-tunnel` share no longer redirects to `https://127.0.0.1/`** (LDM-#2398). `ldm share start` now starts the client with `-preserve-host`, as the `lfr-tunnel-docker` sidecar already did.
- **`ldm config env -s <service>` refuses a service other than Liferay**, rather than setting the variable on the Liferay container (LDM-#2384). The refusal names the `<SERVICE_ID>_<KEY>=<value> ldm run` form that reaches a client extension. This was v2.26.10's known issue.
- **`ldm version` reports the running binary's version** when run inside an LDM checkout (LDM-#2381). This was v2.26.10's known issue.
- **`ldm restart` says Liferay is still starting** and names `ldm wait <project>` (LDM-#2391). It returns when the containers are back, not when the portal serves; its timing is unchanged.
- **`ldm wait` no longer prints urllib3's `InsecureRequestWarning`** from its readiness probe of the local proxy (LDM-#2393).
- **Snapshot and import name the keys they strip at default verbosity** (LDM-#2376), and a fragment change that needs a restart names `ldm restart <project>` even under `--quiet`.
- **Verbose and dry-run output no longer shows `-ports` as `-p[REDACTED]`** (LDM-#2399).
- **A restore starts shared search before clearing this project's indices** (LDM-#2392). With shared search stopped, after a Docker VM restart for instance, `ldm restore` and `ldm quickstart --replace` warned and kept the previous build's documents. If shared search cannot be started, the restore now stops with exit code 3 before resetting anything.
- **A search index that cannot answer a search fails the command with exit code 3** (LDM-#2316). After a restore, LDM schedules the reindex and then exits rather than reporting "Restore complete.". `ldm run` and `ldm wait` make the same check when the portal becomes ready, because the same dead index has appeared on a fresh boot. Both name the index and the fix. The cause is still under investigation.
- **On Windows, the upgrade window stays open long enough to read** (LDM-#2327). It runs the post-upgrade `doctor` in the same window, then closes after 60 seconds or when you press a key. You will see this from the upgrade *after* the one that installs it.

### Documentation

- **Client extensions: OAuth scopes on objects** (LDM-#2297). The note now explains that Liferay resolves an application's scopes only when it registers, which is before a batch extension has imported the object. LDM's deferred site initializer is what triggers the second, correct registration; it does not cause the missing scope.

### Internal

- **On Windows, the PowerShell window now closes after a verification run** (LDM-#2389). The tray check stopped `ldm.exe` but left its child process attached to the console; it now stops the whole process tree. This was v2.26.10's known issue.
- This cycle's E2E deferrals, and the reason for each, are recorded in LDM-#2405.

## [v2.26.10] - 2026-11-16

It was verified on v2.26.10-pre.4 across six environments:

- macOS 27 with Colima;
- macOS 27 with OrbStack;
- Fedora 45 (native Docker);
- Windows 11 with PowerShell 5.1 and Docker Desktop;
- Windows 11 with PowerShell 7 and Docker Desktop;
- Windows 11 with WSL2.

CI added the five Linux distributions and macOS with Colima. Stable is identical to pre.4 except for the version stamp. The details are in the pre-release entries below.

### Fixed

- **A package no longer overrides the consumer's environment with the publisher's** (LDM-#2370). Snapshots capture only the environment the publisher declared. Importing strips any LDM-generated key a package carries, so packages already published are corrected on import.
- **`ldm -y rm --infra`, `ldm -y infra down` and `ldm -y infra restart` refuse while other projects are running** (LDM-#2371), naming each project and its `ldm stop` command. `--force` proceeds.
- **Public GitHub lookups no longer send your credential** (LDM-#2382). The update check, upgrade, seeds and public `.ldmp` releases ask anonymously, and read `GITHUB_PAT`, `GITHUB_TOKEN` or the `gh` login only on a rate limit or a 404. A rejected credential warns on stderr, with advice that fits its source.
- **`ldm reset <project> all` works on native Linux when the host user is not uid 1000** (LDM-#2356). This was v2.26.9's known issue.
- **Smaller fixes:**
  - `ldm system upgrade --check` always states its result (LDM-#2358);
  - a restarted container is not reported ready on the previous boot's log line (LDM-#2346);
  - snapshots and packages leave out LDM's own portal-workaround bundle (LDM-#2359);
  - quickstart says it could not query GitHub Releases, rather than "no package", when GitHub never answered (LDM-#2364).

### Documentation

- **`ldm system prune` lists every step it offers**, including the separate question about orphaned project DATA volumes that `--all` never answers for you (LDM-#2383).

### Known issues

- **On Windows, the PowerShell window may not close after a verification run.** It stays open after `exit`, on PowerShell 5.1 and 7. The suspected cause is the verification script's tray check leaving a second `ldm.exe` process attached to the console. This is unconfirmed, and it affects the verification script only, not `ldm`.
- **`ldm config env -s <service>` ignores `--service`** and sets the variable on the Liferay container (LDM-#2384). To target a client extension, set `<SERVICE_ID>_<KEY>=<value>` in the environment of `ldm run`.
- **`ldm version` reports the version of an LDM checkout in the current directory**, not the running binary's (LDM-#2381).
- **The E2E deferrals for this cycle are recorded in LDM-#2368.**

## [v2.26.10-pre.4] - 2026-11-16

### Fixed

- **Public GitHub lookups no longer send your credential** (LDM-#2382). The update check, `ldm system upgrade`, seed downloads and public `.ldmp` releases sent `GITHUB_PAT`, `GITHUB_TOKEN` or your `gh` login on every request, only to lift the anonymous rate limit. They now ask anonymously, and read a credential only when GitHub rate-limits the request or answers 404, which is also how it hides a private repository. Seed downloads send none.
- **A rejected GitHub credential warns on stderr** (LDM-#2382). The warning went to stdout, so on the first command of the day it could land in `--json` output, or in the name of a verification report. When the credential came from the `gh` CLI, the advice is now `gh auth login` or `gh auth logout`, not "unset".

### Documentation

- **`ldm system prune` lists every step it offers** (LDM-#2383). Without flags it asks before removing volumes, images and cached seeds, including a separate question about orphaned project DATA volumes that `--all` never answers for you. The docs described three steps.

### Internal

- The verification scripts' low-disk tip now says what each command removes, including that `docker system prune -a` removes stopped containers (LDM-#2383).
- Development dependencies: playwright 1.65.1, ruff 0.17.5, mkdocs-git-revision-date-localized-plugin 1.7.0.

## [v2.26.10-pre.3] - 2026-11-13

No change to `ldm` itself. This pre-release republishes the verification bundle, because pre.2's cannot pass.

### Internal

- The verification round trip finds the imported copy's directory from `ldm list --json`. pre.2's scripts guessed a path under the work directory, where the copy is not created, so the copy's environment check exited 4 on every platform (LDM-#2372).

## [v2.26.10-pre.2] - 2026-11-13

### Fixed

- **A package no longer overrides the consumer's environment with the publisher's** (LDM-#2370). `ldm snapshot` captured every `LIFERAY_*` setting from the rendered compose file, including the values LDM generates for the publisher's own machine: the default company's virtual host, the display-node flag, redirect IPs, the log4j file, and the reindex, cluster, routes and search keys. On import those replaced the consumer's values. A package built by AICA's CI pointed every consumer's default company at the CI host `aica-e2e.demo`. Snapshots now capture only the environment the publisher declared (`ldm config env`, `--env`), and importing a package strips any LDM-generated key it carries, naming what was dropped, so packages already published are corrected on import. A project imported **before** this release keeps those keys in its own `meta` until it is re-imported.
- **`ldm -y rm --infra`, `ldm -y infra down` and `ldm -y infra restart` refuse while other projects are running** (LDM-#2371). Under `-y` they tore down the shared proxy and search node regardless of what was using them. They now exit 3, name the projects with the `ldm stop` command for each, and fail closed when Docker cannot answer. `--force` proceeds. The project being removed by the same `ldm rm` call does not count.

### Internal

- The verification scripts reset the shared infrastructure only after their running-projects check. Before, a run started next to another project removed its proxy and search node before refusing to continue (LDM-#2371).
- The verification round trip checks that the package it builds, and the copy it imports, carry no LDM-generated environment (LDM-#2372).

## [v2.26.10-pre.1] - 2026-11-13

### Fixed

- **`ldm reset <project> all` no longer fails on native Linux when the host user is not uid 1000** (LDM-#2356). Liferay writes its logs and data as uid 1000, and reset removed them with a plain delete. It now reclaims ownership and retries. This was v2.26.9's known issue, and the reason its Ubuntu platform job and Release E2E run failed.
- **`ldm system upgrade --check` always states its result** (LDM-#2358). When an update was available it printed only its heading unless `--info` was given. `-y` run from a pre-release no longer exits without a word: it says it stayed on the pre-release, and that `--beta` or `-v vX.Y.Z` takes the stable release.
- **A restarted container is no longer reported ready on the previous boot's log line** (LDM-#2346). The first readiness read now starts at the container's own start time, so `ldm run` after `ldm stop` waits for this boot's `Server startup` line instead of finishing in about two seconds.
- **Snapshots and `.ldmp` packages leave out LDM's own portal-workaround bundle** (LDM-#2359). `ldm run` installs the right variant for the importing project's Liferay line. A package built from a snapshot taken before this release still contains it.
- **Quickstart no longer reports "No compiled LDM Package (.ldmp) found" when GitHub never answered the release lookup** (LDM-#2364). After a rejected credential (401), a refused one (403) or a rate limit, it says it could not query GitHub Releases, gives the rate limit's reset time, and names the credential to replace or unset. It exits 2 for a refused credential and 3 for a rate limit or another unanswered request.

### Internal

- CI downloads a pinned actionlint release and verifies its sha256, failing at the download rather than in `tar` (LDM-#2225).
- The search-wipe guard tests no longer fail when another test's temporary directory is garbage-collected during them.

## [v2.26.9] - 2026-11-12

A security release. It was verified on v2.26.9-pre.1 across five environments:

- macOS 27 with OrbStack;
- macOS 27 with Colima;
- Fedora 45 (native Docker);
- Windows 11 with PowerShell 7 and Docker Desktop;
- Windows 11 with WSL2.

Windows PowerShell 5.1 failed. The cause was the verification script, not `ldm` (LDM-#2355), and this release's verification bundle carries the fix. Stable is byte-identical to pre.1 except for the version stamp and this release's announcements. The details are in the pre-release entry below.

### Security

- **The self-upgrade no longer leaves the `ldm` binary writable by every local user** (GHSA-cq82-rxm7-vw5c, LDM-#2351). Releases v2.7.6 to v2.26.8 installed it with mode 777 on macOS and Linux. Upgrading to this release is still performed by the old release, so the first `ldm` command afterwards removes that access and says so on stderr.

### Fixed

- **The DXP domain no longer carries Tomcat's `:8080` behind Traefik** on 2026.q1.14-lts to 2026.q3.x (LDM-#2289).
- **An expired or revoked `GITHUB_PAT` no longer breaks** public quickstarts, seeds or the update check (LDM-#2347).
- **`ldm delete` cleans the shared search node**: it removes the project's indices (LDM-#2337) and its auto-create entry (LDM-#2318).
- **`ldm start` brings a stopped shared search container back** (LDM-#2319).
- **Smaller fixes:**
  - a search restore is not reported complete while an index cannot answer (LDM-#2316);
  - `ldm restart` says what it did (LDM-#2317);
  - log advice is corrected for a first Postgres boot and for JVM memory failures (LDM-#2307);
  - `ldm init --tag-prefix` is accepted (LDM-#2168);
  - the macOS mount-failure advice names the engine in use (LDM-#2242);
  - doctor's Docker memory guidance is clearer (LDM-#2190, LDM-#2176);
  - boot timings record the Docker allocation (LDM-#2172).

### Known issues

- **`ldm reset <project> all` can fail on native Linux when the host user is not uid 1000** (LDM-#2356). Liferay writes its logs as uid 1000, and reset removes them without reclaiming ownership first. This was always the case; a new end-to-end check exposed it in this cycle. It is why the tag's Ubuntu platform job and its Release E2E run fail. Fedora 45, as uid 1000, passed. The fix is planned for v2.26.10.
- **The E2E deferrals for this cycle are recorded in LDM-#2353.** These include:
  - the shared-database readiness wait's `pg_isready -d postgres`, which has no automated assertion (LDM-#2307);
  - a real dead-shard restore, which is still unreproduced (LDM-#2316).

## [v2.26.9-pre.1] - 2026-11-12

### Security

- **The self-upgrade no longer leaves the `ldm` binary writable by every local user** (GHSA-cq82-rxm7-vw5c, LDM-#2351). On macOS and Linux, every `ldm system upgrade` from v2.7.6 to v2.26.8 installed the binary with mode 777. That reused the permission step meant for files LDM drops into `deploy/`, and as root it also gave the binary to uid 1000. As a result, any account on the machine could replace `ldm`. The upgrade now installs it with mode 755, and installs through `sudo` are owned by root. The upgrade into this release is still performed by the old release, so every command now checks its own binary. If you own it, or run as root, it removes the extra write access and says so on stderr. Anything else is reported with the command to run. See `docs/reference/cli/system.md`.

### Fixed

- **The DXP domain no longer carries Tomcat's `:8080` behind Traefik** (LDM-#2289). Liferay's routes writer publishes the connector port on the first plain request when `web.server.protocol=https` (LDM-#2344, reported upstream). On 2026.q1.14-lts up to 2026.q4, `ldm run` now places an internal bundle in `osgi/modules` that removes the port again. It is removed once Liferay fixes the writer. A workaround can now carry a separate jar for each range of Liferay lines.
- **An expired or revoked `GITHUB_PAT` no longer breaks public quickstarts, seeds or the update check** (LDM-#2347). When GitHub rejects the credential, LDM warns once and retries anonymously.
- **`ldm delete` removes the project's indices from the shared search node** (LDM-#2337), and the node's auto-create entry for that project (LDM-#2318). `ldm system doctor` names any that are already orphaned.
- **`ldm start` brings a stopped shared search container back**, and waits for it, before booting Liferay (LDM-#2319).
- **A search restore is not reported complete while a restored index cannot answer a search** (LDM-#2316).
- **`ldm restart` says what it did**, and no longer claims to apply updates (LDM-#2317).
- **Log troubleshooting advice no longer fires on a first Postgres boot**, and each JVM memory failure gets its own fix (LDM-#2307).
- **`ldm init` accepts `--tag-prefix`** (LDM-#2168).
- **The macOS mount-failure remediation is given for the engine actually in use** (LDM-#2242). Before, everyone was given the Colima fix.
- **Doctor explains what the Docker memory allocation buys**: the Liferay heap, and the next tier's (LDM-#2190). It names `.wslconfig` when Docker runs on WSL2 (LDM-#2176).
- **Boot timings record the Docker allocation the heap was sized from** (LDM-#2172).

### Documentation

- The quick start shows how to stop Colima's LaunchAgent resetting the VM size at every login (LDM-#2320).
- OAuth client extensions deploy before a held-back site initializer creates their objects (LDM-#2297).

## [v2.26.8] - 2026-11-10

Verified on v2.26.8-pre.3 across six environments: Fedora 44 (native Docker), macOS 27 with Colima, macOS 27 with OrbStack, Windows 11 with WSL2, and Windows 11 Docker Desktop under both PowerShell 5.1 and PowerShell 7. The tag's CI, Release E2E and multi-OS workflows all passed. Stable is byte-identical to pre.3 except for the version stamp and this release's announcements. The details of each change are in the pre-release entries below.

### Fixed

- **Restoring a snapshot no longer brings back another project's search settings** (LDM-#2315). The restore step meant to drop them never ran, so a restored project could share, and then empty, another project's search index.
- **A project's search operations no longer reach a project whose name starts with its own** (LDM-#2313). Restoring `devcon2026` no longer deletes `devcon2026-approach2`'s indices, and snapshotting it no longer captures them.
- **`ldm fork` works, and the fork is a project of its own** (LDM-#2314). It failed on every call, and it copied the source's UUID, index prefix, container name and project root.
- **`jvm_tiered_stop_at_level=false` works on macOS and Windows** (LDM-#2308). The flag was always on there, which cost about 1.7 s per authenticated headless request on DXP 2026.q3.5. Run `ldm stop` and then `ldm run` to apply it to a running project.
- From pre.1: a boot is refused when the shared search disk is past Elasticsearch's watermarks (LDM-#2247); the Windows self-upgrade runs in its own window, reports its progress and kills nothing (LDM-#2212); old builds no longer pile up in `~/.shiv` (LDM-#2296).

### Changed

- The node-power workflows read their configuration from an Actions secret (LDM-#2292). Nothing here changes `ldm` for users.

### Known issues

- `ldm restart` does not re-render the compose file, so a changed JVM or environment setting needs `ldm stop` and `ldm run` (LDM-#2317).
- Liferay's first DXP-tree write on a custom-host project can carry `:8080` before being corrected (LDM-#2289, under investigation).
- None of this release's fixes has an end-to-end assertion yet (LDM-#2302).

## [v2.26.8-pre.3] - 2026-11-09

### Fixed

- **A restore no longer brings back the snapshot's search settings** (LDM-#2315). Restore is meant to drop LDM's own `LIFERAY_ELASTICSEARCH*` settings from a snapshot's `custom_env` (LDM-#1773), but a snapshot stores `custom_env` as a JSON string and the removal only handled a parsed one, so it never ran. A snapshot taken by another project therefore restored that project's index prefix. Two projects from the same database share a company ID, so the restored project's reindex then emptied the other project's search index. This happened on 2026-11-02.

- **One project's search operations no longer reach another project whose name starts with its own** (LDM-#2313). A project's indices were matched as `ldm-<name>-*`, which also matches `ldm-<name>-<anything>-*`. So restoring `devcon2026` deleted `devcon2026-approach2`'s indices, and snapshotting it captured them. LDM now excludes every registered project whose prefix extends this one, for example `ldm-devcon2026-*,-ldm-devcon2026-approach2-*`. This applies to snapshots, restores and `ldm reset global-search`. Verified against Elasticsearch 8.19.1.

- **`ldm fork` works, and the new project is its own project** (LDM-#2314). The new project's name was read as the compute target, so every fork failed with `context "<name>": context not found`. Fork also copied four things that identify the source project: its UUID, which scopes volume labels and `prune`; its index prefix in `custom_env`; its Liferay container name; and its project root. Restore resolves the container from that copied name, so fork's own restore step acted on the source's container and search indices. The new project now gets its own of each, and fork says which search settings it dropped.

- **`jvm_tiered_stop_at_level=false` works on macOS and Windows** (LDM-#2308). LDM-#1464 removed `-XX:TieredStopAtLevel=1` as a default, but the compose step added it back on macOS and Windows after the tuning had resolved it. So the flag was always on there, and the JVM code cache stayed at 48 MB. Measured on DXP 2026.q3.5: an authenticated headless request took 1.9 s with the flag and 0.22 s without, because Basic auth re-derives a PBKDF2 hash on every request. The flag now comes only from `jvm_tiered_stop_at_level=true` or `--lean`. The workaround of setting `reindex_required` in `meta` is no longer needed. To apply this to a running project, run `ldm stop` and then `ldm run`; `ldm restart` does not re-render the compose file (LDM-#2317).

### Known gaps

- None of the four has an end-to-end assertion; recorded in LDM-#2302.

## [v2.26.8-pre.2] - 2026-10-23

### Changed

- **No code changes from pre.1.** This pre-release exists so the Windows updater rewritten in pre.1 (LDM-#2212) can be exercised: an upgrade always runs the **installed** version's updater, so upgrading from pre.1 to pre.2 is the first time the new one does the swap. On Windows it should open in its own window, say "Replacing …" and then "[OK] LDM upgraded", leave the PowerShell window usable throughout, and kill no other `ldm.exe`.

## [v2.26.8-pre.1] - 2026-10-23

### Fixed

- **A boot is refused when the shared search disk cannot take it** (LDM-#2247). A shared Elasticsearch can report a healthy status on a disk too full to create the next index. Past its high watermark (90% by default) it will not place a new index, so a new project's Liferay waited for search, timed out and hung for its whole healthcheck window. Past flood stage (95%) every index is read-only. LDM now reads the node's disk and the cluster's own thresholds on every boot against shared search. Past flood stage it refuses. Past the high watermark it refuses a project whose index does not exist yet. Past the low watermark it warns. Each refusal names how to free space. Found on an OrbStack Mac during v2.26.7 verification, which hung for 20 minutes at 96% (LDM-#2290).

- **The Windows self-upgrade no longer looks like a frozen terminal** (LDM-#2212). The updater ran in the same PowerShell window as the prompt, so after `ldm` exited the two shared the console and the keyboard. It printed nothing until a retry failed and nothing on success, and every attempt force-killed every `ldm.exe` on the machine. It now runs in its own window, says what it is doing and when it has finished, and kills nothing. Note that an upgrade runs the **previous** version's updater: the new behaviour shows from the upgrade **after** this one.

- **Old builds no longer pile up in `~/.shiv`** (LDM-#2296). On macOS and Linux each LDM version unpacks into its own `~/.shiv/ldm_<build id>/` directory, about 80 MB, and none was ever removed: 12 GB was measured on one machine. On the first run after an upgrade, LDM now removes the earlier versions' directories, leaving the running one and anything that is not LDM's untouched, and says how much it freed.

### Changed

- **The node-power workflows read their configuration from an Actions secret** (LDM-#2292). The maintainer's compute nodes are no longer named in the repository, the binary, the docs or the tests, and every node value is masked in the public Actions logs. Nothing here changes `ldm` for users.

### Known gaps

- None of these has an end-to-end assertion; recorded in LDM-#2302. The Windows updater is first exercised live by the upgrade from this pre-release to the next.

## [v2.26.7] - 2026-10-23

Verified on v2.26.7-pre.6 across six environments: Fedora 44 (native Docker), macOS 27 with Colima, macOS 27 with OrbStack, Windows 11 with WSL2, and Windows 11 Docker Desktop under both PowerShell 5.1 and PowerShell 7. The five Linux distributions in CI passed on every pre-release tag from pre.2 on. Stable is byte-identical to pre.6 except for the version stamp and this release's announcements. The details of each change are in the pre-release entries below.

### Fixed

- **The settings LDM prepares for the Liferay container reach it again** (LDM-#2279). Since v2.7.2 the run pipeline's Liferay environment was dropped by the compose generator: `--upgrade-db` did nothing, and LDM-#2154's virtual host never took effect.
- **OAuth redirect URIs use `https` behind LDM's proxy** (AICA#1283). Liferay's forwarded protocol and port headers are enabled, and the misspelt protocol key is corrected.
- **Recreating the shared search container no longer deletes every project's index** (LDM-#2284). Its analysis plugins persist across recreation, and a missing plugin is reported instead of "repaired" by deletion.
- **`ldm quickstart`**: `--share` starts the stack (LDM-#2268); an existing project is not replaced without `--replace` (LDM-#2269), and a replaced project's modes are resolved correctly (LDM-#2275); custom templates from `~/.ldm_templates.json` work (LDM-#2270); `.ldmp` projects follow your mode defaults and announce them (LDM-#2267).
- **Remote nodes**: a container-written tree no longer disables rsync `--delete`, and teardown reclaims the project before removing it (LDM-#2266).
- **`ldm node power`** works in the installed binary, with no built-in nodes (LDM-#2291).
- **Files saved with a UTF-8 byte-order mark are read**: `~/.ldmrc`, `~/.ldm_templates.json` (LDM-#2281), a project `meta` and `portal-ext.properties` (LDM-#2287).
- From pre.1: `ldm reset` refuses unknown targets and implements `global-search` (LDM-#2127); snapshot, restore and import volumes carry ownership labels (LDM-#2243); `ldm config get` answers from the store that decides (LDM-#2174); `init` and `run` stamp `ldm_version` (LDM-#2163); portless localhost OAuth redirects are rewritten (LDM-#2175); `share start` withdraws a URL it did not get (LDM-#2191); a RED shared search cluster is refused rather than reported ready (LDM-#2247).

### Changed

- The verification suite: refuses unknown arguments (LDM-#2241); the CI workflows no longer pass the `--ci` flag it never accepted; every PowerShell failure writes its report; the PowerShell half works on Windows PowerShell 5.1; a failing container's first errors are captured (LDM-#2290).

### Security

- Credentials inside the `~/.ldmrc` `defaults` block are masked (LDM-#2174).

### Known issues

- On Windows, `ldm system upgrade` can appear to freeze in PowerShell: the updater shares the console and prints nothing on success (LDM-#2212, next cycle).
- Liferay's first DXP-tree write on a custom-host project can carry `:8080` before being corrected (LDM-#2289, under investigation).

## [v2.26.7-pre.6] - 2026-10-22

### Fixed

- **`ldm node power` works in an installed `ldm`** (LDM-#2291). Every subcommand (`status`, `wake`, `sleep`, `enforce`, `sync-dns`) failed with "Target node power management script not found". It ran a script from the repository's `scripts/` directory, which no build ships, and under the standalone binary its way of launching Python would have started `ldm` again rather than Python. The utility now lives inside `ldm` and runs in-process. `sync-dns`, which the CLI has offered since v2.15.30 but which had gone missing, is back: it re-reads each node's public IPv4 address from EC2 and updates `~/.ldmrc`, the node-power config and the Docker context. It no longer syncs DNS names.

  Node definitions and wake state now live in `~/.ldm/node-power-config.json` and `~/.ldm/node-power-state.json`, alongside the targets in `~/.ldmrc`. **No nodes are built in, and nothing is downloaded:** previously the utility seeded two named nodes and fetched a config describing them from this repository when none existed locally. Those were the maintainer's own servers for this repository's CI, and are now confined to the repository.

### Changed

- **The PowerShell verification suite's volume-label check works on Windows PowerShell 5.1.** Windows PowerShell 5.1 strips double quotes from arguments it passes to other programs. The check's `docker --format` template therefore reached Docker broken, and every label read as empty, a failure on volumes that were in fact correctly labelled. It now reads the labels as JSON. Nothing here ships in the binary.

- **A failing container's report now shows its first errors**, not only its last 50 lines, in both halves of the verification suite. A boot that hangs ends in stack frames, so the tail held no error message: the OrbStack round-trip failure (LDM-#2290) could not be diagnosed from its own report. Nothing here ships in the binary.

### Known issues

- LDM-#2290: on macOS with OrbStack, the `.ldmp` round trip's imported copy did not boot in one pre.4 run. The cause is still unknown; the next occurrence's report will now carry the error.

## [v2.26.7-pre.5] - 2026-10-22

### Fixed

- **A project `meta` or `portal-ext.properties` saved with a byte-order mark is read** (LDM-#2287). The same defect as LDM-#2281, in the other two files people edit by hand. Windows PowerShell 5.1 and older Notepad save UTF-8 with a BOM. LDM read a BOM'd `meta` as no metadata at all, so the project ran nameless: it lost its configuration, and its volumes lost their ownership labels. A BOM'd `portal-ext.properties` silently lost its first property. Both are now read with or without one. Found by the PowerShell 5.1 verification run on pre.4. The suite itself also writes those two files without a BOM now.

### Known issues

- **On macOS with OrbStack, the `.ldmp` round trip's imported copy did not boot in one pre.4 verification run.** Its Liferay never answered a healthcheck within about 20 minutes. The original project booted and passed every check, and the round trip passed on Linux, Windows (PowerShell 7 and WSL2) and macOS with Colima. The captured log lacks the error itself, so the cause is not yet known. That machine also had an expired DXP licence and about 5% free disk at the time. Tracked in LDM-#2290.

## [v2.26.7-pre.4] - 2026-10-21

### Fixed

- **OAuth redirects use `https` on SSL projects** (AICA#1283). Traefik terminates TLS and tells Liferay so with `X-Forwarded-Proto`, but Liferay honours that header only when `web.server.forwarded.protocol.enabled` is set. LDM wrote the header names and never the flags, and spelled the protocol key `proto`, which Liferay does not read. Behind the proxy Liferay therefore believed every request was plain HTTP. It registered client extensions' OAuth redirect URIs as `http://` for an `https://` page, and every browser sign-in failed with "No redirectURI … matching origin". The protocol and port flags are now set and the key is corrected. Measured before the fix was written: setting just these two flags on v2.26.7-pre.3 took the redirect refusals in an AICA end-to-end run from 210 to 0.

- **Recreating the shared search container no longer deletes every project's index** (LDM-#2284). The analysis plugins Liferay's indexes need were installed into the running container, so recreating it discarded them. `ldm rm --infra` does that, and so does the verification suite on every run. A fresh container then died on any index using `icu_collation_keyword`, and LDM's automatic repair treated that as corruption and deleted the shared search data. The plugins now live in `~/.ldm/infra/search/plugins-<version>`, installed before Elasticsearch first opens the data, so a recreated container starts with them. A boot failure caused by a missing plugin is no longer "repaired" by deleting anything: LDM keeps the data, explains, and exits 3. `--force` still wipes.

- **A `~/.ldmrc` saved with a byte-order mark is read** (LDM-#2281). Windows PowerShell 5.1 and older Notepad save UTF-8 with a BOM, which LDM read as invalid JSON. `ldm config` then showed an empty configuration without a warning, and every other setting fell back to its default. `~/.ldmrc` and `~/.ldm_templates.json` are now read with or without one.

### Changed

- **Every failure in the PowerShell verification suite writes its report.** Thirty-four checks failed with `exit 1`, which in PowerShell skips the block that writes the `-fail` report, so a failed Windows run left nothing behind. The suite now finalises on every exit, as the bash half's `EXIT` trap always has, and records the failure reason in the report. The LDM-#2174 check's fixture is also written without a BOM, which is what made it fail on PowerShell 5.1. Nothing here ships in the binary.

### Known gaps

- None of these four has an end-to-end assertion that can fail. The suite's published-domain check still runs against a `localhost` project (see pre.3). Recorded in LDM-#2264.

## [v2.26.7-pre.3] - 2026-10-21

### Fixed

- **The settings LDM prepares for the Liferay container reach it again** (LDM-#2279). The run pipeline builds part of Liferay's environment itself and hands it to the compose generator, which had ignored it since v2.7.2. Three things never reached a container as a result:
  - `--upgrade-db` did nothing; Liferay's automatic database upgrade was never switched on.
  - The default company's virtual host from LDM-#2154, new in v2.26.6, never took effect. A project with a custom host name kept `localhost`, and Liferay published `localhost:8080` into `routes/default/dxp`. Client extensions then sent browser sign-ins there, which breaks OAuth.
  - The display-node and redirect allow-list settings for a custom host.

  All of it is now merged into the Liferay service. A variable you set yourself in `custom_env` still wins. A new test feeds the run step's real list through the real compose generator and checks every entry arrives, so a variable added later is covered too.

### Known gaps

- LDM-#2279 has no end-to-end assertion that can fail. The suite's check of the published DXP tree (LDM-#2154) runs against a project configured as `localhost`, which is also what Liferay publishes when the setting never arrives. So it passed on every platform throughout this bug. A project with a custom host name is needed for the check to mean anything. Recorded in LDM-#2264.

## [v2.26.7-pre.2] - 2026-10-21

### Changed

- **`ldm quickstart` accepts templates from `~/.ldm_templates.json`** (LDM-#2270). The overrides file was documented and read, but the parser only allowed `aica`, so argparse rejected every custom template before quickstart could look it up. The feature never worked. An unknown name is still refused, now listing the templates that exist. The man page's quickstart synopsis gains the six flags it was missing, and the CLI reference documents the file's format.

- **The Linux platform verification runs again.** The workflows called the verification script with `--ci`, a flag it never recognised and silently ignored, until LDM-#2241 made it refuse unknown arguments. From then on every Linux job stopped before running anything, including the run for the `v2.26.7-pre.1` tag. pre.1 was therefore never verified on Linux by CI. The flag is gone. Nothing here ships in the binary.

### Fixed

- **Remote sync no longer leaves deleted files on the node** (LDM-#2266). On a remote target the rsync ran before the only step able to reclaim a tree a container had written as uid 1000. A `routes/default` created since the last bring-up failed the transfer, and rsync then skipped `--delete` for the whole sync, so files deleted locally survived on the node and were mounted back in. In AICA's nightly that was a deleted script that ran and killed the container. The trees are now reclaimed on the node, to the node's own uid, before the sync; that covers `ldm run`, `ldm start` and target migration. Remote teardown reclaims the project directory before removing it, and its warning blames reachability only when the node gave no answer.

- **`ldm quickstart --share` starts the stack** (LDM-#2268). It downloaded, restored and seeded, then exited 3 with nothing running, because it asked for the tunnel before the run. The documented example was the failing case. The run already starts the tunnel once the portal is ready, so quickstart now hands the request to it, and the URL arrives at the end of the boot.

- **`ldm quickstart` no longer wipes an existing project without asking** (LDM-#2269). Re-running it, or pointing `--name` at an unrelated project, deleted that project's database and volumes after one warning line. It now asks, defaulting to no. With `-y` it refuses unless `--replace` is given.

- **Projects created from an `.ldmp` follow your mode defaults** (LDM-#2267). The package import behind `ldm quickstart` and `ldm import` of a GitHub release never recorded which LDM created the project. LDM therefore treated every such project as predating shared infrastructure: an isolated database and sidecar search, whatever your defaults said. The import now records the version and the first boot announces the modes, as `init` and `run` have done since LDM-#2163. Quickstart also seeds for the mode the project actually boots in. Existing projects are not changed.

- **`ldm quickstart --replace` resolves a replaced project's modes** (LDM-#2275). A replaced project kept its old settings, so one made by an earlier quickstart stayed isolated/sidecar. When the replaced project records no LDM version, its modes now come from your defaults; when it records one, its modes are kept. Either way the boot says which modes it got and whether they were kept. Answering yes to quickstart's prompt counts as `--replace`.

### Known gaps

- None of the quickstart fixes above (LDM-#2267, #2268, #2269, #2270, #2275), nor the remote sync fix (LDM-#2266), has an end-to-end assertion in the verification suite yet. Each is exercised by unit tests that drive the real code, and is recorded in LDM-#2264.

## [v2.26.7-pre.1] - 2026-10-20

### Changed

- **The E2E suite asserts more of what this cycle fixed**: named volumes carry their ownership labels (LDM-#2243), a newly created project is stamped with the version that created it (LDM-#2163), `config get` reports the deciding store (LDM-#2174), and `share --domain default` chooses the standard gateway (LDM-#2191). The three fixes without an E2E assertion -- LDM-#2127, #2175 and #2247 -- are recorded in LDM-#2264.

### Fixed

- **`ldm reset` no longer reports success while doing nothing** (LDM-#2127). It advertised five targets and a comma-separated form, and three of the five did nothing. The target was a bare positional with no choices, so `ldm reset demo banana` printed "reset successful" having touched nothing; `search` and `global-search` reached neither branch of the wipe; and `search,db` was read as one literal target that matched nothing. `docs/TROUBLESHOOTING.md` recommended `reset global-search` as a remedy, so a reader following the guide ran a command that did nothing.

  Unknown targets are now refused with exit 1, naming the valid ones. The comma form is parsed. `global-search` is implemented, reusing the LDM-#2119 index deleter, and `all` now includes it, as the documentation always said it did. `search` is **refused** rather than silently succeeding: a sidecar Elasticsearch runs inside the Liferay container, so there is nothing separate to wipe. It is refused rather than withdrawn so the implement-or-drop decision stays open.

- **Volumes created by snapshot, restore and import carry ownership labels, so `ldm prune` can reclaim them** (LDM-#2243). `snapshot/volumes.py` created volumes with a bare `docker volume create <name>`, and Docker applies labels only at creation -- declaring them later in compose does not retrofit them. Every volume those paths produced was therefore invisible to the label-driven sweep for the rest of its life: neither `ldm prune` nor `ldm prune --all` could ever remove one, and `--legacy-volumes`, which could, claimed they predated ownership labelling. The label set now has one definition, shared by compose and the direct creates, and an architectural test fails on any future `volume create` that omits it.

- **`ldm config get` answers from the store that actually decides** (LDM-#2174). `ldm config set` writes the top level of `~/.ldmrc`; `ldm defaults` writes its `defaults` block, and that block is what every project-creation decision reads. With both present, `config get database_mode` could report `shared` while every project was created `isolated`. A key the defaults cascade owns is now answered from it, the bare listing expands the `defaults` block and marks any top-level key it shadows, and `config set` refuses any key already present in that block. The value printed on stdout is unchanged, so scripts reading it are unaffected.

- **`init` and `run` stamp `ldm_version` into a new project, as `import` always did** (LDM-#2163). Without it, the guard that keeps a pre-2.14 project on the legacy isolated/sidecar modes fired on projects created today, so two projects made on the same machine on the same day got different infrastructure depending on which command made them -- and a `search_mode` or `database_mode` default of `shared` had no effect on either command. Existing projects are deliberately **not** back-filled: their on-disk data is isolated, and stamping them would move them to shared on the next boot.

  A new project now says which modes it landed on and how each was chosen, once, at creation. This half had to ship with the first: the shared-database tip speaks only when the mode is `isolated`, so the fix would otherwise have changed what new projects get while silencing the only sentence that mentioned it.

- **Portless localhost OAuth redirect URIs are rewritten** (LDM-#2175). The client-extension rewriter admitted any URI containing `localhost` and then acted with a pattern that required a port, so `http://localhost/o/oauth2/redirect` -- an extension fronted by a proxy on port 80 -- passed through unchanged, and the `buildTimestamp` bump that makes Liferay re-read the extension over a restored database was skipped with it. The port is now optional, the pattern is the guard so the two cannot disagree, and the rewrite warns when a URL it is responsible for still points at localhost afterwards.

- **`ldm share start` withdraws a URL it announced but did not get, and `--domain default` asks for the standard gateway** (LDM-#2191). An unregistered custom domain correctly falls back to the standard gateway, but the planned URL had already been printed and was never retracted, leaving two contradictory addresses on screen. It is now withdrawn, with a note that reaching the fallback means that domain lacks approval. And because `share_domain` is sticky, there was no way to ask for the standard gateway without editing metadata by hand: `--domain default` (or `standard`) now does it, and rewrites the project's stored domain -- not `~/.ldmrc`.

- **A RED Global Search cluster is refused instead of reported ready** (LDM-#2247). Readiness meant "Elasticsearch answered HTTP", which a red cluster with zero active shards does happily, so LDM printed "Infrastructure setup complete" over a cluster Liferay cannot start against: `ElasticsearchSearchEngine.activate()` waits for yellow, times out, and takes the portal's service graph down with it every 30 seconds. LDM now asks Elasticsearch for yellow itself, refuses when it cannot get it, names the allocation cause, and treats an unreadable status as not verified rather than healthy. The check deliberately does **not** trigger the auto-repair, which deletes every project's shared search data and cannot fix an allocation failure.

  This is the cause of the macOS / OrbStack verification failures previously investigated as disk and as memory pressure. LDM-#2247 stays open: why the repair leaves unassigned primaries behind is not yet known.

- **The verification scripts refuse unknown arguments, and stop the source project before the `.ldmp` round trip** (LDM-#2241, LDM-#2245). A mistyped option was silently ignored, so `-keep` destroyed the very evidence it was meant to preserve -- and in PowerShell it was worse, binding `-KeepPulled` by prefix abbreviation. The round trip also booted the imported copy beside the still-running source; the source is now stopped first. That is **not** the cause of the OrbStack failures (LDM-#2247 is), and a failed stop warns rather than failing the run.

### Security

- **Credentials inside the `~/.ldmrc` `defaults` block are no longer printed verbatim** (LDM-#2174). LDM-#1970 masks credential-shaped key names, and `defaults` is not one, so the whole block was printed as a single unmasked value. Expanding it, above, puts each key through the mask.

- **The `docs-skip` workflow declares empty permissions** (CodeQL alert 64). It was the only workflow in the repository without a `permissions:` block. Nothing here ships in the binary.

## [v2.26.6] - 2026-10-16

### Changed

- **The E2E suite now performs a `.ldmp` round trip** (LDM-#2131, first of its three proposals): it packs the project, imports the result under a new name, boots it, and asserts the portal actually serves. Every previous `.ldmp` assertion in the suite was refusal testing -- an unparseable manifest and a saved HTTP error page -- so nothing in the verification record could contradict a report that the path was broken. It was broken (LDM-#2159), and it failed *as a refusal*, which refusal testing cannot distinguish from working.

- **The suite now asserts what Liferay published into the DXP config tree**, not merely that the files exist (toward LDM-#2154). Three existing assertions walk `routes/default/dxp` -- scaffolding, mount anchoring and readability -- and none read a byte of the contents, so a tree carrying the wrong domain passed all three. All four published values are now recorded in the verification report whether the assertion passes or fails.

- **The quick-start guide now says where the Docker allocation actually lives on Windows** (toward LDM-#2176). The section was headed "Docker Resource Alignment (Windows/WSL2/macOS)" and covered Docker Desktop sliders and Colima, with no mention of `.wslconfig` -- and on the WSL2 backend, which is the Windows default, those sliders are inert. It now names the file, explains that it does not exist until you create it (which is why WSL2's default of 50% of host RAM applies), warns that setting `processors` can only remove cores, and records the measurement behind it: the same machine, tag and cached seed reached `Liferay ready` in **9m 31s** at the 7.6 GB default and **2m 42s** at `memory=11GB`. `ldm doctor` reported a green tick throughout, because the warning threshold stops at 7.5 GB and the WSL2 default presents as 7.6 -- just above the warning and just below the point where the heap stops being a flat 3 GB.

- **The verification suite now reads what LDM recorded about the boot, not merely that it booted** (LDM-#2177). LDM-#2169 shipped with unit tests that call the matcher and the renderer against a captured log, and nothing in either verification half asserted that a real boot on a real Liferay produces a usable breakdown -- a Feature Verification Script Gate miss, caught after pre.2 was cut. The new assertion reads `startup-status.json`, which LDM writes on every boot, rather than `--benchmark` output, because an assertion that only runs under a flag is one more thing that silently does not run (LDM-#2135). It fails on three distinct shapes: no milestones at all, fewer than three phases, and a set missing `Tomcat Server Ready` however full it otherwise looks. It earned itself on its first real CI run, catching the sliding-window defect that became LDM-#2169. `scripts/check_startup_phases.py` is shared by the `.sh` and `.ps1` halves, so the two cannot drift.

- **The boundary end-to-end slice now watches what it asserts about** (toward LDM-#2199). Its path filter covered `handlers/composer.py`, `workspace/`, `pipelines/` and `verify_e2e_refactor.sh`, but neither the checker scripts the suite shells out to nor `ldm_core/runtime/**` -- which is where `readiness.py` writes `startup-status.json`, the file those checkers read. That gap is why an over-strict assertion shipped in two successive pre-releases without ever meeting a real Liferay: the pull request that introduced it ran lint, build and CodeQL, and nothing that boots a portal. Both are now watched. `ldm_core/runtime` has had 81 commits in 90 days against `pipelines`' 82, so this is parity with a path already in the list rather than a new cost profile.

- **The docs say what LDM is, in the first screen and on their own page** (LDM-#2203, LDM-#2205). A new *About these docs* page records that LDM is a community project, not an official Liferay product and not covered by Liferay Support, that the documentation is written with the help of AI coding agents, and what the dates in every page footer mean -- with each claim mapped to the check that enforces it, and the two that **cannot** be enforced named as disclosures rather than guarantees. The community-project notice also now appears directly below the opening paragraph of the README and the docs home page, because the full disclaimer at the foot of the README was never reached by anyone deciding whether to adopt the tool. Position is asserted, not just presence: a check fails if the notice is missing **or** if it sits below the first section heading.

- **The documentation site carries its own mark, not Liferay's** (LDM-#2215). The favicon was the official Liferay logo, on a site whose own footer says this is not an official Liferay product. It is now LDM's own family mark, shared in form with the sibling community tools, and "Liferay" appears in text only. The site also gains Open Graph and Twitter card tags, a repository link and an edit-this-page action, a `--strict` build that fails on a broken internal link rather than publishing it, and documentation builds on pull requests instead of only after a merge.

  `git-revision-date-localized` is deliberately **not** adopted. It renders a date taken from the last commit to touch a file -- advancing on a typo fix -- next to the last-reviewed date `docs/about.md` publicly promises means a review actually happened. Its one claimed benefit here, feeding the sitemap's `lastmod`, does not exist: MkDocs sets `lastmod` from `page.update_date`, which is the *build* date, and the plugin never assigns to it.

- **The documentation site moved onto the shared `ai-agent-template` docs standard** (LDM-#2229, LDM-#2226). The four shared files -- the stylesheet, the GitHub-alerts hook, `main.html` and `copyright.html` -- are now governed upstream and compared byte for byte by a drift check in docs CI, rather than being four copies maintained by hand across three sites. One rendered-output check replaced three local ones while asserting strictly more, and the left-hand navigation adopted the family's shared order and sentence case. Nothing here ships in the binary; the site is the deliverable.

- **The documentation home page adopts the shared Liferay tools layout** (LDM-#2222). The three community tools' docs sites had drifted in title, in the shape of the task table, in whether the subject index was numbered, and in where the related-tools section sat -- none of which breaks a build, and none of which is visible in one repository's diff. The structure, headings and table formats are now shared; each site keeps its own rows. A rendered-output check asserts the heading text, the three section anchors and their order, both table headers, the related-tools rows, and that no heading carries an emoji -- because an `##` that becomes `###` changes the anchor and silently breaks every inbound link to it.

- **The four shared docs files are synced from their canonical copies, and the formatter is told to leave one alone** (LDM-#2215). The stylesheet, the alerts hook, `main.html` and `copyright.html` are shared verbatim across the three Liferay tools docs sites. LDM's copies predated the consolidating pass and so rendered 14 boxes as `admonition important` -- a class Material 9.7.7 does not define, so they fell back to the generic style with no colour and no icon of their own. They now render as `info` titled "Important", and the one `CAUTION` box recovers its own label instead of reading "Danger". Exactly two labels moved; the site's 69 admonitions are otherwise unchanged.

  Copying the hook in revealed why a shared file needs protecting from its host repository: ruff rewrote it on contact, rewrapping to this repo's `line-length` and stripping a `# noqa` that is redundant here and load-bearing in the repository that owns the file. "Never edit a copy" cannot hold while the formatter edits it every commit, so the path is excluded from ruff -- the counterpart of the `.prettierignore` entry the canonical repository already carries.

  A rendered-output check now also fails any admonition titled with its Material style name rather than its author's label, which catches the class of drift that produced the `CAUTION` box above.

### Fixed

- **`ldm import` can now read the checksum `ldm package` writes** (LDM-#2159). `ldm package` produces the sidecar `.sha256` in `sha256sum` format -- `"<digest>  <filename>"` -- and the local import path compared that whole line against a bare digest, so it could never match. Every locally produced `.ldmp` was refused as "corrupted or tampered with" while being bit-for-bit correct. The remote path, which is what imports from a GitHub release, has parsed the same format correctly all along; only the local branch was missing `.split()[0]`. Anyone moving a project between machines by file, archiving a demo, or verifying a package before upload was affected, and the message sent them hunting a damaged file. Found by performing a `.ldmp` round trip by hand -- the first one this project has ever done -- which is now part of the E2E suite.

- **A failed pipeline no longer exits 0** (LDM-#2155). When a stage raises an unexpected exception, `Pipeline.run` rolls back and returns `False`, leaving the verdict to the caller. Every caller discarded it: `ldm run`, `ldm up`, `ldm import` and `ldm quickstart` all reported success after a boot that had been undone. `ldm quickstart` discarded it twice over, never returning what `cmd_run` answered. The CLI now converts that into exit 4 (Orchestration/Deployment Error) and the import paths stop in place, because every caller uses the project name they return as if it named a working project. A `UI.die` inside a stage is untouched and still carries its own code, the idempotent 5 included.

- **The MCP `start_project` tool no longer answers `Success` after a boot that rolled back** (LDM-#2156). It wrapped `cmd_run` in a `try`/`except` and returned success from the else path, but `Pipeline.run` catches the exception and returns `False`, so the `except` never fired. The caller is an AI agent with no exit code to read and no containers to look at -- the string is the entire result -- so it would go on to poll a URL that never answers.

- **A failed `rsync` to a remote compute node is reported** (LDM-#2139), the **MySQL/MariaDB schema wipe is confirmed before importing over it** (LDM-#2140), and **a post-restore virtual-host update that did not land is reported** (LDM-#2141). One defect family in three subsystems: a result computed correctly and read by nobody. The node-migration case was the most serious -- step 3 of 5 could fail while step 4 reassigned the project's target regardless. Reported by the AICA team from their own node trace.

- **`routes` is reclaimed on every path, and the permission model is documented** (LDM-#2143, LDM-#2144). The reclaim table described one list where the code had four, and `routes` was absent from three of them -- so a `routes/default` created before the UMASK fix kept mode 750 indefinitely, and nothing could repair it: `rsync -a` attempts the `chgrp` and is refused, and no process running as the SSH user can fix a directory owned by another uid. The pre-boot reclaim helper is the only mechanism that can, which made the documentation defect the blocking one.

- **A project created with `--host-name` now publishes that host name to its client extensions** (LDM-#2154). Liferay derives the DXP config tree from its own `virtualhost` table, and the only thing in LDM that ever wrote that table was the post-restore `UPDATE` in `snapshot/database.py`. So `ldm init`, `ldm run`, a seeded project and an import without a database all published `localhost` however correct `--host-name` was -- and every client extension reads that value, with the portal registering its OAuth redirect URIs against it. A team running this against a custom host measured seventy `No redirectURI in http://localhost/o/oauth2/redirect matching origin https://...` failures in a single run, accounting for ten of their twelve failing specs. LDM now sets the default company's virtual host on every boot, using Liferay's own `company.default.virtual.host.name` and `sync.on.startup` properties, so a project whose database already carries the wrong value -- seeded, imported, or restored from a snapshot taken on another host -- is corrected without a restart or an API call. Note the consequence: LDM owns that value, so one set by hand in the Control Panel is re-applied on the next boot.

- **`ldm restore` no longer exits 0 after a boot that failed and was rolled back** (LDM-#2171). The post-restore boot discarded the pipeline's verdict, and "Restore complete." is printed *before* the boot is attempted, so nothing contradicted it. This was the fourth call site of the defect family fixed for `run`, `up`, `quickstart` and the two `import` paths in pre.1, and the one that was missed. It matters most to callers that cannot see containers: an agent or a script reads exit 0 and goes on to poll a URL that never answers. The inert `is_restore` argument beside it -- passed since 2026-07-15, discarded by the pipeline context, and asserted by a test that could not tell -- is removed.

- **A slow Liferay boot can now be decomposed** (LDM-#2169). Four of the five startup milestones LDM tracked never matched a real 2026.q3.7 log, and the fifth matched the container entrypoint's shell banner 41 seconds before the portal began starting -- so a ten-minute boot reported almost nothing, and the quiet stretch that followed read as a stall after progress. No phase durations were kept at all. Markers are now alternatives per milestone, verified against a captured boot log and kept additive so no Liferay line regresses; the verify phase -- the largest single block of the measured boot, 3m30s with no output whatsoever -- is named; and elapsed time is recorded per milestone, persisted to `startup-status.json` on every boot and printed as a phase breakdown under `--benchmark`.

- **A recurring error is no longer reported as new on every poll** (LDM-#2169). The "N new error(s)" warning deduped against raw log lines, and every Liferay line carries its own timestamp, so no two occurrences of one error were ever equal: a single persistent error was announced as new every 30 seconds for an entire boot. Reported by a user watching a slow start, where it was the most prominent and least trustworthy thing on screen.

- **`--sidecar` no longer forfeits the pre-warmed seed** (LDM-#2164). The search mode is part of a seed's filename and only `-shared-` has ever been published -- 21 assets on the `seeded-states` release, none sidecar -- so `--sidecar` asked for a file that does not exist and was told "No seed found for tag", which reads as "this tag has no seed". The mode-specific name is still tried first, so publishing sidecar seeds later needs no change. Narrower than it first appeared: the seed's mode is derived from `--sidecar` and the tag age rather than from the mode the project resolves to, so a no-flag project on a current tag was already finding the shared seed.

- **The `--benchmark` startup phase breakdown now actually prints** (LDM-#2180). It was emitted through `UI.detail`, which only appears under `--info`/`--verbose`, so `ldm run --benchmark` computed the breakdown correctly and showed nobody. Measured against pre.2 on Windows: the Benchmark Report appeared and the phases did not. This is a known failure mode here -- LDM-#1790 fixed exactly this for the pin announcement -- and the tests shipped with LDM-#2169 could not see it because they all call the formatter directly and none touches the call site. The new tests assert the call site.

- **A startup phase can no longer be lost between log polls** (LDM-#2169). The milestone scan read `docker logs --tail 1000` on every poll, which is a sliding window -- and a chatty site initializer emits hundreds of lines in a burst, so `Server startup in` was pushed out of it and never seen. The breakdown silently dropped `Tomcat Server Ready` on exactly the boots it exists to explain: a fast one on a busy project. It now reads the lines *since* the last poll, as a relative duration so a remote node's clock cannot shift the window. The same bug had a latent second half: `ready_by_logs` was recomputed from each window, so once that line scrolled out of the tail the readiness shortcut silently stopped working too. Found by the end-to-end assertion written for this feature, on its first real run.

- **A project with no package is no longer told what "the package records"** (LDM-#2179). The compatibility claim line was announced for every resolved tag, so a project created from scratch was told about a package it did not have, from a publisher who did not exist, and -- lacking any other reading -- it landed as "this Liferay version is unsupported". One user filed three of seven bug reports against this single line and read it as an upgrade regression, because it was added in the release they upgraded to. It now appears only for projects imported from a package, where it is doing the job LDM-#1782 gave it: a package that declares nothing still gets a line of its own, because silence must not read as success. The declared-ceiling refusal is unaffected.

- **Tomcat's own startup lines are read at last, and the log-based readiness check works for the first time** (LDM-#2188). The readiness scan went through a helper that returns stdout only, and Tomcat writes its startup lines through juli to **stderr** -- so `Catalina.load Server initialization` and `Catalina.start Server startup in` were invisible to LDM, while every Liferay log4j line on stdout was read fine. Measured on a 223-line container log, far inside any window, with both lines present under `docker logs ... 2>&1` and neither recorded.

  Two visible consequences. The `--benchmark` phase breakdown was missing its Tomcat boundary, so it could show where time went between database init and the site initializer but not when the portal began serving. And `ready_by_logs` -- the log-based readiness shortcut added in LDM-385 on the grounds that it is "often faster and more reliable than the Docker healthcheck in CI" -- matched that same stderr string, so it has **never once fired**. Every boot has fallen through to the Docker healthcheck. Nothing failed, because the fallback is correct, which is exactly why it went unnoticed for its whole life.

  **Expect `ldm run` to report ready sooner.** On the boot this was measured against, Tomcat finished starting at roughly 1m 54s while the healthcheck went green at 2m 54s; the work in between is largely `BundleSiteInitializer` building the DXP Welcome Page, a showcase site that is not needed to use Liferay. So the readiness figure has been reporting the time to finish a sample site rather than the time to a usable portal. The portal is not faster -- the number is finally measuring the right thing.

  Stderr merging is opt-in and used at exactly one call site. Hundreds of callers parse that return value as clean stdout, and folding diagnostics into it by default would corrupt every one of them.

- **A boot now records how it ended, not just that it started** (LDM-#2187). `"starting"` was the only status ever written to `startup-status.json`, and it was written only from inside the poll loop -- so a boot that finished successfully left a file indistinguishable from one that stalled. Captured on Windows against pre.3, from a portal that had been serving for minutes: `{"status": "starting", "latest_milestone": "Site Initializer Running", "elapsed_seconds": 174}`. That file is not debug output -- `ldm dashboard` and the MCP tools read it to answer "what is this project doing", and an agent has no containers to look at. One writer now serves the poll loop and all five exit paths: `ready` on success, `failed` on container exit and on an OOM kill, `timeout` on exhaustion. It also records `updated_at`, because `elapsed_seconds` alone cannot distinguish a file written a minute ago from one written last week. It never raises -- failing a boot because a diagnostics file could not be written would be the wrong trade.

- **The readiness headline now says what it measures, and the span before it is accounted for** (LDM-#2181). `_wait_for_ready` accepted a `total_start`, the caller passed it correctly, and the function read `self.manager.args.total_start` instead -- which nothing in production ever sets. Measured on Windows against pre.4: `Liferay ready ... (1m 47s)` against a benchmark `Total Elapsed Time: 2m 51s`, with the missing 1m 4s -- asset sync, compose render, container start -- filed under "LDM Processing", which reads as though LDM spent minutes thinking. The headline deliberately stays the readiness wait: the portal is usable at that moment, and changing what the number means would make every previously quoted figure incomparable. It now **says** so -- `1m 47s awaiting readiness` -- and the breakdown opens with `before the readiness wait` so the phases reconcile with the total. `pre_readiness_seconds` is persisted to `startup-status.json` for the dashboard and the MCP tools.

- **The verification suite's `.ldmp` round trip can run on Windows** (LDM-#2197). `scripts/verify_e2e_refactor.ps1` built `$ROUNDTRIP_PKG_DIR` from `$LDM_WORKSPACE` 66 lines before `$LDM_WORKSPACE` was assigned, so `Join-Path` bound a null `-Path` and threw. The throw is **non-terminating**, which is what it cost: the suite printed its banner and carried on with the variable left `$null`, and nothing read it again until the round trip some 6300 lines later -- the end of a multi-hour run, after a full Liferay boot. The outcome was settled in the first second and would have surfaced hours in. The finalizer removes that directory by name too, so a run killed part-way leaked it; it is ~1 GB. The round trip had **never run on Windows**: `git show v2.26.5:scripts/verify_e2e_refactor.ps1` contains no `ROUNDTRIP_PKG_DIR` at all, because the section arrived on 2026-10-13 with LDM-#2159, after that day's Windows verification and on the day v2.26.5 was promoted. The bash half had the two lines in the correct order throughout, so the halves disagreed silently and only Windows was broken.

  No shipped behaviour changes -- this is the verification suite, not `ldm_core`, so the binary is identical to `v2.26.6-pre.5`. The release exists so the bundle a verifier downloads carries the fix.

  A guard went in beside it. `EveryPowerShellVariableReadIsAssigned` (LDM-#2135) asks whether a variable is assigned *anywhere* in the file, and `$LDM_WORKSPACE` is -- 66 lines too late -- so it passed, which was confirmed by running that class against the unfixed script rather than assumed. The new scanner asks whether every **top-level** read is preceded by its own first assignment, using brace depth rather than line position as the boundary: a function body is deferred until something calls it, and the first `function` in that file sits at line 26, above the configuration block. A test pins that distinction so the looser positional scan cannot be substituted later. A full top-of-script scan finds line 139 was the only instance.

- **The verification suite no longer fails a correct boot over a null span** (LDM-#2199). `scripts/check_startup_phases.py` required `pre_readiness_seconds` to be a **number** on every boot that reached `ready`, and `null` is the honest value whenever the readiness wait was not preceded by a boot in the same process. Caught by the PR Boundary E2E on the v2.26.6 tracking PR: seven milestones recorded including `Tomcat Server Ready = 55.8s`, the LDM-#2154 assertion passing immediately above it, and nothing whatever wrong with the boot. `pre_readiness_seconds` is the span *before* the wait -- asset sync, compose render, container start -- derived from `total_start`. `pipelines/run.py:2956` passes it; `cmd_wait` at `runtime/readiness.py:416` does not, and correctly so, because `ldm wait` **is** the readiness wait and the containers were started by an earlier command. The suite takes exactly that path (`ldm run . --no-wait`, then `ldm wait`), so `null` is the normal shape of the file there rather than an edge case. The checker now asserts the **key**, not the value: `write_startup_status` always emits it, as `null` when the span is unknown, so a binary predating LDM-#2181 still fails. Where the value *is* a number it must be non-negative -- `null` means "no span to measure" and a negative means the arithmetic is wrong, and those must not reach the same verdict.

  Deliberately **not** done: making `cmd_wait` pass its own start time so the field is always populated. That records a near-zero number which reads as a measurement and is not one.

  No shipped behaviour changes. As with `-pre.6`, `ldm_core` is untouched and the binary is identical to its predecessor; the release exists so the verification bundle carries the fix.

  Two pre-releases shipped this assertion without it ever meeting a real Liferay, because the boundary slice's path filter did not watch the file it lives in. That filter now watches the checkers the suite shells out to. The remaining gap -- that a *populated* `pre_readiness_seconds` has no end-to-end coverage at all, since the suite never boots through `run.py`'s readiness path -- is recorded as LDM-#2200.

- **A failed `.ldmp` round trip now says why** (LDM-#2208). The round trip piped the output of all three commands it runs -- `package`, `import`, boot -- to `/dev/null` and `Out-Null`, so a failure after a multi-hour verification run reported only *that* it failed. Hit for real on Windows PowerShell 5.1 against `-pre.7`, where `ldm import` refused a package LDM itself had just produced and the only other line printed was a hard-coded hint reading "the integrity check is the first suspect" -- which prints on any non-zero exit, whatever the cause, and in this case pointed away from the likely answer. `ldm package` writes `{sha}  {filename}` and the importer parses it with `.strip()` then `.split()[0]`, so LDM-#2159's fix is present and handles both CRLF and the filename field. All six call sites now capture their output and print it under a labelled banner, into the **results file** as well as the console -- a diagnosis visible only on a terminal that has since been closed is the problem, not a fix for it. The PowerShell side routes it through `ConvertTo-LdmText`, because a `2>&1` merge on 5.1 yields `ErrorRecord` objects that otherwise stringify to `System.Management.Automation.RemoteException` instead of the message.

  Same family as LDM-#2155, LDM-#2171, LDM-#2187 and LDM-#2188: a verdict computed correctly and then not surfaced. Here the verdict *was* the error message.

- **The PowerShell round trip asked Docker for port 80826** (LDM-#2213). `$TEST_PORT` is assigned the **string** `"8082"`, and PowerShell types `+` by its *left* operand -- so `$TEST_PORT + 6` concatenated to `"80826"` rather than adding to 8088. `ldm import` was handed that port, wrote it faithfully into the compose file, and `docker compose config` refused it as an invalid hostPort. The failure therefore presented as an LDM defect and was treated as one for two pre-releases; it never was. The bash half was always correct, because `$((TEST_PORT + 6))` is arithmetic by construction, so this could only ever break Windows -- the same shape as LDM-#2197, where the round trip had never run there at all.

  **The trap was already documented in the file it bit.** The translation notes above the shared-database check spell out this exact arithmetic -- "`$TEST_PORT + 3` is "80823", not 8085" -- and three call sites cast correctly because of it. The round trip, added last for LDM-#2131, is the one that did not. A comment informs whoever reads it and says nothing to whoever does not, so the fix adds a static guard: any `$VAR + <number>` where `$VAR` is anywhere assigned a string literal and carries no `[int]` cast now fails the suite. Neuter-probed -- it reports the defect at its line and finds nothing across the 6,600-line script once fixed.

- **A failed round trip dumped the wrong container's logs** (LDM-#2216). `capture_logs_on_failure` named `${PROJECT_NAME}` and `${PROJECT_NAME}-db-1`, and three things were wrong with that list. `-db-1` is the name compose picks when nothing sets `container_name`; LDM always sets it, so the database is `<project>-db` and **its logs had never been captured on any platform**. `${ROUNDTRIP_PROJECT}` was absent entirely, so when the round trip was what failed the dump emitted the *source* project's logs under a correct-looking heading -- in the pre.8 macOS report, stamped an hour before the failure they were meant to explain. And `docker ps -a | grep -q "$container"` matched on a substring, so `${PROJECT_NAME}` was satisfied by `${PROJECT_NAME}-roundtrip`: the guard passed, `docker logs` then resolved the exact name only, and the mismatch was invisible.

  The PowerShell half had **no failure capture at all** -- no `docker logs` on the failure path -- which is why the pre.7 Windows round-trip failure had to be reproduced by hand.

  Both halves now capture the round-trip project and its database, match names exactly, and record the container's **state** alongside its logs: `state`, `exit`, `oom-killed`, health status and failing streak, plus the healthcheck's own output. That last part is the point. A boot that compose aborts with `dependency failed to start ... is unhealthy` leaves nothing in the log saying so -- the portal is mid-boot and perfectly content -- and a portal killed for memory produces the same log tail as one still booting when compose gave up waiting. Those two have opposite answers, and until now the report could not tell them apart.

- **A verification run now removes the images it pulled and the volumes it created** (LDM-#2214). Two mechanisms existed and neither covered it: the LDM-#2084 sweep removes images compose *built*, matched on the run's own project name, and `--prune-after` is a machine-wide `docker system prune -af --volumes` that is correctly off by default -- it would re-cost a 5 GB Liferay pull on the next run. Everything *pulled* rather than built fell between them, along with any volume outliving the project that made it.

  The design is a diff, not a prune. An inventory of images and volumes is taken before anything is pulled and again at cleanup, and only the difference is removed. That is what makes it safe as a default: an image already on the host is in the start inventory and is never touched, so a warm cache survives, and another project's volumes were there at the start too, so they survive -- a distinction a machine-wide prune cannot make.

  Three decisions, each of which could reasonably have gone the other way. Images are matched by **full ID**, never by tag, because a tag the run merely re-pointed is not a download and a re-pulled tag whose digest was already present must not be reaped. The reap runs **only on a pass**, because a failed run is about to be re-run and re-downloading DXP before every diagnosis costs more than the disk it reclaims; on a failure it says so. And it does **not** force removal: forcing would untag an image a running container still uses, where without it Docker refuses, which is correct and is counted and reported. `--keep-pulled` / `-KeepPulled` opts out.

- **The round trip's containers are captured before they are deleted** (LDM-#2221). LDM-#2216 added `${ROUNDTRIP_PROJECT}` to the failure-log capture and it never once matched. The round trip removes its own project six lines after reporting the failure; the capture runs from the finalizer, at the end of the script. Three reports on three platforms carried the `--- FAILURE DEBUG LOGS ---` heading with no round-trip container beneath it, which reads exactly like a project that was never created.

  It cost a release. `v2.26.6-pre.9` was cut largely to settle whether the macOS round-trip failure was a host out of memory or an `ldm_core` defect -- two answers with opposite responses -- and came back unable to say, because `oom-killed` lives on a container that had already been removed.

  **LDM-#2216's own tests could not see it.** They assert the names appear in the capture list, and they do. The defect is ORDER, the same shape as LDM-#2197: a value read before it was assigned, passing every test that asked only whether it was assigned at all. The new guard asserts the order in both halves rather than the presence of the names.

  The per-container mechanics now take names as arguments, the round trip captures its own project, database and the `derivedsvc`/`syntheticsvc` dependents that compose names in `dependency failed to start`, and the finalizer no longer claims a project it cannot see.

  No shipped behaviour changes. `ldm_core` is untouched and the binary is identical to its predecessor; the release exists so the verification bundle carries the fix. The Fedora 44, WSL2 and macOS 27 passes recorded against `-pre.9` therefore stand.

- **The PowerShell HTTP probes follow redirects, so a 302 is no longer read as `000`** (LDM-#2227). Both PowerShell probes passed `-MaximumRedirection 0`. That does not hand back a 3xx response -- it raises a terminating error, leaving the status to be dug out of `$_.Exception.Response`, and that dig is not version-portable. PowerShell 7 is `HttpClient`-based and populates `.Response` for the blocked redirect, so it reads 302; Windows PowerShell 5.1 is `HttpWebRequest`-based and does not, so the probe fell through to its `"000"` initialiser.

  `/c/portal/layout` 302-redirects an anonymous GET and `/` answers 200 outright. That is the whole difference between the two call sites, and it is why `-pre.9` failed the round trip on 5.1 while the LDM-#1574 access-URL probe passed in the same run, and why PowerShell 7 on the same machine and the same port reported 302. **Liferay was serving throughout.** The reported failure was the probe's.

  The shell half never had this: `http_status()` uses `urllib.request.urlopen`, which follows redirects, and both of its call sites accept the followed result. The two halves had been asking the same URL different questions, and only one of them needed a PowerShell version to answer it. Both now go through a `Get-HttpStatus` helper that follows redirects, which is the twin of `http_status()` and deletes the divergent path entirely.

  The failure is also diagnosable now. The old `catch` discarded `$_.Exception.Message`, so a refused connection, a timeout and an unreadable redirect were the same bare `'000'` -- which is why `-pre.9`'s failure needed a second run on a different shell before it could be read at all.

  The LDM-#1574 probe carried the identical construct and is fixed with it. It survived only because `/` does not redirect; an access URL that did would have thrown and aborted the whole run on 5.1.

### Notes

- **macOS (MacBook Air, OrbStack)** -- `dependency failed to start ... is unhealthy`. Four other machines boot a second Liferay successfully, a MacBook Pro among them, so memory pressure is the leading explanation. `oom-killed` on the round-trip container settles it either way.

- **Windows PowerShell 5.1 (Docker Desktop)** -- answered, and the answer was that the suite was wrong, not LDM. The PowerShell 7 pass on the same machine and port settled it: Liferay was serving a 302 the probe could not read (LDM-#2227, above). `-pre.10` carries the fix; re-running 5.1 confirms it.

`ldm_core` is untouched across the whole of `-pre.10`, so the binary is identical to its predecessor and the Fedora 44, WSL2, macOS 27 and PowerShell 7 passes recorded against `-pre.9` stand. The release exists so the verification bundle carries the script fixes.

## [v2.26.6-pre.10] - 2026-10-16

### Fixed

- **A verification run now removes the images it pulled and the volumes it created** (LDM-#2214). Two mechanisms existed and neither covered it: the LDM-#2084 sweep removes images compose *built*, matched on the run's own project name, and `--prune-after` is a machine-wide `docker system prune -af --volumes` that is correctly off by default -- it would re-cost a 5 GB Liferay pull on the next run. Everything *pulled* rather than built fell between them, along with any volume outliving the project that made it.

  The design is a diff, not a prune. An inventory of images and volumes is taken before anything is pulled and again at cleanup, and only the difference is removed. That is what makes it safe as a default: an image already on the host is in the start inventory and is never touched, so a warm cache survives, and another project's volumes were there at the start too, so they survive -- a distinction a machine-wide prune cannot make.

  Three decisions, each of which could reasonably have gone the other way. Images are matched by **full ID**, never by tag, because a tag the run merely re-pointed is not a download and a re-pulled tag whose digest was already present must not be reaped. The reap runs **only on a pass**, because a failed run is about to be re-run and re-downloading DXP before every diagnosis costs more than the disk it reclaims; on a failure it says so. And it does **not** force removal: forcing would untag an image a running container still uses, where without it Docker refuses, which is correct and is counted and reported. `--keep-pulled` / `-KeepPulled` opts out.

- **The round trip's containers are captured before they are deleted** (LDM-#2221). LDM-#2216 added `${ROUNDTRIP_PROJECT}` to the failure-log capture and it never once matched. The round trip removes its own project six lines after reporting the failure; the capture runs from the finalizer, at the end of the script. Three reports on three platforms carried the `--- FAILURE DEBUG LOGS ---` heading with no round-trip container beneath it, which reads exactly like a project that was never created.

  It cost a release. `v2.26.6-pre.9` was cut largely to settle whether the macOS round-trip failure was a host out of memory or an `ldm_core` defect -- two answers with opposite responses -- and came back unable to say, because `oom-killed` lives on a container that had already been removed.

  **LDM-#2216's own tests could not see it.** They assert the names appear in the capture list, and they do. The defect is ORDER, the same shape as LDM-#2197: a value read before it was assigned, passing every test that asked only whether it was assigned at all. The new guard asserts the order in both halves rather than the presence of the names.

  The per-container mechanics now take names as arguments, the round trip captures its own project, database and the `derivedsvc`/`syntheticsvc` dependents that compose names in `dependency failed to start`, and the finalizer no longer claims a project it cannot see.

  No shipped behaviour changes. `ldm_core` is untouched and the binary is identical to its predecessor; the release exists so the verification bundle carries the fix. The Fedora 44, WSL2 and macOS 27 passes recorded against `-pre.9` therefore stand.

- **The PowerShell HTTP probes follow redirects, so a 302 is no longer read as `000`** (LDM-#2227). Both PowerShell probes passed `-MaximumRedirection 0`. That does not hand back a 3xx response -- it raises a terminating error, leaving the status to be dug out of `$_.Exception.Response`, and that dig is not version-portable. PowerShell 7 is `HttpClient`-based and populates `.Response` for the blocked redirect, so it reads 302; Windows PowerShell 5.1 is `HttpWebRequest`-based and does not, so the probe fell through to its `"000"` initialiser.

  `/c/portal/layout` 302-redirects an anonymous GET and `/` answers 200 outright. That is the whole difference between the two call sites, and it is why `-pre.9` failed the round trip on 5.1 while the LDM-#1574 access-URL probe passed in the same run, and why PowerShell 7 on the same machine and the same port reported 302. **Liferay was serving throughout.** The reported failure was the probe's.

  The shell half never had this: `http_status()` uses `urllib.request.urlopen`, which follows redirects, and both of its call sites accept the followed result. The two halves had been asking the same URL different questions, and only one of them needed a PowerShell version to answer it. Both now go through a `Get-HttpStatus` helper that follows redirects, which is the twin of `http_status()` and deletes the divergent path entirely.

  The failure is also diagnosable now. The old `catch` discarded `$_.Exception.Message`, so a refused connection, a timeout and an unreadable redirect were the same bare `'000'` -- which is why `-pre.9`'s failure needed a second run on a different shell before it could be read at all.

  The LDM-#1574 probe carried the identical construct and is fixed with it. It survived only because `/` does not redirect; an access URL that did would have thrown and aborted the whole run on 5.1.

### Changed

- **The documentation site moved onto the shared `ai-agent-template` docs standard** (LDM-#2229, LDM-#2226). The four shared files -- the stylesheet, the GitHub-alerts hook, `main.html` and `copyright.html` -- are now governed upstream and compared byte for byte by a drift check in docs CI, rather than being four copies maintained by hand across three sites. One rendered-output check replaced three local ones while asserting strictly more, and the left-hand navigation adopted the family's shared order and sentence case. Nothing here ships in the binary; the site is the deliverable.

- **The documentation home page adopts the shared Liferay tools layout** (LDM-#2222). The three community tools' docs sites had drifted in title, in the shape of the task table, in whether the subject index was numbered, and in where the related-tools section sat -- none of which breaks a build, and none of which is visible in one repository's diff. The structure, headings and table formats are now shared; each site keeps its own rows. A rendered-output check asserts the heading text, the three section anchors and their order, both table headers, the related-tools rows, and that no heading carries an emoji -- because an `##` that becomes `###` changes the anchor and silently breaks every inbound link to it.

- **The four shared docs files are synced from their canonical copies, and the formatter is told to leave one alone** (LDM-#2215). The stylesheet, the alerts hook, `main.html` and `copyright.html` are shared verbatim across the three Liferay tools docs sites. LDM's copies predated the consolidating pass and so rendered 14 boxes as `admonition important` -- a class Material 9.7.7 does not define, so they fell back to the generic style with no colour and no icon of their own. They now render as `info` titled "Important", and the one `CAUTION` box recovers its own label instead of reading "Danger". Exactly two labels moved; the site's 69 admonitions are otherwise unchanged.

  Copying the hook in revealed why a shared file needs protecting from its host repository: ruff rewrote it on contact, rewrapping to this repo's `line-length` and stripping a `# noqa` that is redundant here and load-bearing in the repository that owns the file. "Never edit a copy" cannot hold while the formatter edits it every commit, so the path is excluded from ruff -- the counterpart of the `.prettierignore` entry the canonical repository already carries.

  A rendered-output check now also fails any admonition titled with its Material style name rather than its author's label, which catches the class of drift that produced the `CAUTION` box above.

### Notes

What `-pre.10` makes answerable, which `-pre.9` could not:

- **macOS (MacBook Air, OrbStack)** -- `dependency failed to start ... is unhealthy`. Four other machines boot a second Liferay successfully, a MacBook Pro among them, so memory pressure is the leading explanation. `oom-killed` on the round-trip container settles it either way.
- **Windows PowerShell 5.1 (Docker Desktop)** -- answered, and the answer was that the suite was wrong, not LDM. The PowerShell 7 pass on the same machine and port settled it: Liferay was serving a 302 the probe could not read (LDM-#2227, above). `-pre.10` carries the fix; re-running 5.1 confirms it.

`ldm_core` is untouched across the whole of `-pre.10`, so the binary is identical to its predecessor and the Fedora 44, WSL2, macOS 27 and PowerShell 7 passes recorded against `-pre.9` stand. The release exists so the verification bundle carries the script fixes.

## [v2.26.6-pre.9] - 2026-10-15

### Fixed

- **The PowerShell round trip asked Docker for port 80826** (LDM-#2213). `$TEST_PORT` is assigned the **string** `"8082"`, and PowerShell types `+` by its *left* operand -- so `$TEST_PORT + 6` concatenated to `"80826"` rather than adding to 8088. `ldm import` was handed that port, wrote it faithfully into the compose file, and `docker compose config` refused it as an invalid hostPort. The failure therefore presented as an LDM defect and was treated as one for two pre-releases; it never was. The bash half was always correct, because `$((TEST_PORT + 6))` is arithmetic by construction, so this could only ever break Windows -- the same shape as LDM-#2197, where the round trip had never run there at all.

  **The trap was already documented in the file it bit.** The translation notes above the shared-database check spell out this exact arithmetic -- "`$TEST_PORT + 3` is "80823", not 8085" -- and three call sites cast correctly because of it. The round trip, added last for LDM-#2131, is the one that did not. A comment informs whoever reads it and says nothing to whoever does not, so the fix adds a static guard: any `$VAR + <number>` where `$VAR` is anywhere assigned a string literal and carries no `[int]` cast now fails the suite. Neuter-probed -- it reports the defect at its line and finds nothing across the 6,600-line script once fixed.

- **A failed round trip dumped the wrong container's logs** (LDM-#2216). `capture_logs_on_failure` named `${PROJECT_NAME}` and `${PROJECT_NAME}-db-1`, and three things were wrong with that list. `-db-1` is the name compose picks when nothing sets `container_name`; LDM always sets it, so the database is `<project>-db` and **its logs had never been captured on any platform**. `${ROUNDTRIP_PROJECT}` was absent entirely, so when the round trip was what failed the dump emitted the *source* project's logs under a correct-looking heading -- in the pre.8 macOS report, stamped an hour before the failure they were meant to explain. And `docker ps -a | grep -q "$container"` matched on a substring, so `${PROJECT_NAME}` was satisfied by `${PROJECT_NAME}-roundtrip`: the guard passed, `docker logs` then resolved the exact name only, and the mismatch was invisible.

  The PowerShell half had **no failure capture at all** -- no `docker logs` on the failure path -- which is why the pre.7 Windows round-trip failure had to be reproduced by hand.

  Both halves now capture the round-trip project and its database, match names exactly, and record the container's **state** alongside its logs: `state`, `exit`, `oom-killed`, health status and failing streak, plus the healthcheck's own output. That last part is the point. A boot that compose aborts with `dependency failed to start ... is unhealthy` leaves nothing in the log saying so -- the portal is mid-boot and perfectly content -- and a portal killed for memory produces the same log tail as one still booting when compose gave up waiting. Those two have opposite answers, and until now the report could not tell them apart.

### Changed

- **The documentation site carries its own mark, not Liferay's** (LDM-#2215). The favicon was the official Liferay logo, on a site whose own footer says this is not an official Liferay product. It is now LDM's own family mark, shared in form with the sibling community tools, and "Liferay" appears in text only. The site also gains Open Graph and Twitter card tags, a repository link and an edit-this-page action, a `--strict` build that fails on a broken internal link rather than publishing it, and documentation builds on pull requests instead of only after a merge.

  `git-revision-date-localized` is deliberately **not** adopted. It renders a date taken from the last commit to touch a file -- advancing on a typo fix -- next to the last-reviewed date `docs/about.md` publicly promises means a review actually happened. Its one claimed benefit here, feeding the sitemap's `lastmod`, does not exist: MkDocs sets `lastmod` from `page.update_date`, which is the *build* date, and the plugin never assigns to it.

### Notes

`ldm_core` is untouched since `v2.26.6-pre.8`, so the binary is byte-identical apart from its version stamp. This release exists so the verification bundle carries both script fixes. The Fedora 44 and Windows WSL2 passes recorded against `-pre.8` therefore stand and need no re-run; Windows PowerShell 5.1, PowerShell 7 and macOS do.

## [v2.26.6-pre.8] - 2026-10-15

### Fixed

- **A failed `.ldmp` round trip now says why** (LDM-#2208). The round trip piped the output of all three commands it runs -- `package`, `import`, boot -- to `/dev/null` and `Out-Null`, so a failure after a multi-hour verification run reported only *that* it failed. Hit for real on Windows PowerShell 5.1 against `-pre.7`, where `ldm import` refused a package LDM itself had just produced and the only other line printed was a hard-coded hint reading "the integrity check is the first suspect" -- which prints on any non-zero exit, whatever the cause, and in this case pointed away from the likely answer. `ldm package` writes `{sha}  {filename}` and the importer parses it with `.strip()` then `.split()[0]`, so LDM-#2159's fix is present and handles both CRLF and the filename field. All six call sites now capture their output and print it under a labelled banner, into the **results file** as well as the console -- a diagnosis visible only on a terminal that has since been closed is the problem, not a fix for it. The PowerShell side routes it through `ConvertTo-LdmText`, because a `2>&1` merge on 5.1 yields `ErrorRecord` objects that otherwise stringify to `System.Management.Automation.RemoteException` instead of the message.

  Same family as LDM-#2155, LDM-#2171, LDM-#2187 and LDM-#2188: a verdict computed correctly and then not surfaced. Here the verdict *was* the error message.

### Changed

- **The boundary end-to-end slice now watches what it asserts about** (toward LDM-#2199). Its path filter covered `handlers/composer.py`, `workspace/`, `pipelines/` and `verify_e2e_refactor.sh`, but neither the checker scripts the suite shells out to nor `ldm_core/runtime/**` -- which is where `readiness.py` writes `startup-status.json`, the file those checkers read. That gap is why an over-strict assertion shipped in two successive pre-releases without ever meeting a real Liferay: the pull request that introduced it ran lint, build and CodeQL, and nothing that boots a portal. Both are now watched. `ldm_core/runtime` has had 81 commits in 90 days against `pipelines`' 82, so this is parity with a path already in the list rather than a new cost profile.

- **The docs say what LDM is, in the first screen and on their own page** (LDM-#2203, LDM-#2205). A new *About these docs* page records that LDM is a community project, not an official Liferay product and not covered by Liferay Support, that the documentation is written with the help of AI coding agents, and what the dates in every page footer mean -- with each claim mapped to the check that enforces it, and the two that **cannot** be enforced named as disclosures rather than guarantees. The community-project notice also now appears directly below the opening paragraph of the README and the docs home page, because the full disclaimer at the foot of the README was never reached by anyone deciding whether to adopt the tool. Position is asserted, not just presence: a check fails if the notice is missing **or** if it sits below the first section heading.

## [v2.26.6-pre.7] - 2026-10-15

### Fixed

- **The verification suite no longer fails a correct boot over a null span** (LDM-#2199). `scripts/check_startup_phases.py` required `pre_readiness_seconds` to be a **number** on every boot that reached `ready`, and `null` is the honest value whenever the readiness wait was not preceded by a boot in the same process. Caught by the PR Boundary E2E on the v2.26.6 tracking PR: seven milestones recorded including `Tomcat Server Ready = 55.8s`, the LDM-#2154 assertion passing immediately above it, and nothing whatever wrong with the boot. `pre_readiness_seconds` is the span *before* the wait -- asset sync, compose render, container start -- derived from `total_start`. `pipelines/run.py:2956` passes it; `cmd_wait` at `runtime/readiness.py:416` does not, and correctly so, because `ldm wait` **is** the readiness wait and the containers were started by an earlier command. The suite takes exactly that path (`ldm run . --no-wait`, then `ldm wait`), so `null` is the normal shape of the file there rather than an edge case. The checker now asserts the **key**, not the value: `write_startup_status` always emits it, as `null` when the span is unknown, so a binary predating LDM-#2181 still fails. Where the value *is* a number it must be non-negative -- `null` means "no span to measure" and a negative means the arithmetic is wrong, and those must not reach the same verdict.

  Deliberately **not** done: making `cmd_wait` pass its own start time so the field is always populated. That records a near-zero number which reads as a measurement and is not one.

  No shipped behaviour changes. As with `-pre.6`, `ldm_core` is untouched and the binary is identical to its predecessor; the release exists so the verification bundle carries the fix.

  Two pre-releases shipped this assertion without it ever meeting a real Liferay, because the boundary slice's path filter did not watch the file it lives in. That filter now watches the checkers the suite shells out to. The remaining gap -- that a *populated* `pre_readiness_seconds` has no end-to-end coverage at all, since the suite never boots through `run.py`'s readiness path -- is recorded as LDM-#2200.

## [v2.26.6-pre.6] - 2026-10-15

### Fixed

- **The verification suite's `.ldmp` round trip can run on Windows** (LDM-#2197). `scripts/verify_e2e_refactor.ps1` built `$ROUNDTRIP_PKG_DIR` from `$LDM_WORKSPACE` 66 lines before `$LDM_WORKSPACE` was assigned, so `Join-Path` bound a null `-Path` and threw. The throw is **non-terminating**, which is what it cost: the suite printed its banner and carried on with the variable left `$null`, and nothing read it again until the round trip some 6300 lines later -- the end of a multi-hour run, after a full Liferay boot. The outcome was settled in the first second and would have surfaced hours in. The finalizer removes that directory by name too, so a run killed part-way leaked it; it is ~1 GB. The round trip had **never run on Windows**: `git show v2.26.5:scripts/verify_e2e_refactor.ps1` contains no `ROUNDTRIP_PKG_DIR` at all, because the section arrived on 2026-10-13 with LDM-#2159, after that day's Windows verification and on the day v2.26.5 was promoted. The bash half had the two lines in the correct order throughout, so the halves disagreed silently and only Windows was broken.

  No shipped behaviour changes -- this is the verification suite, not `ldm_core`, so the binary is identical to `v2.26.6-pre.5`. The release exists so the bundle a verifier downloads carries the fix.

  A guard went in beside it. `EveryPowerShellVariableReadIsAssigned` (LDM-#2135) asks whether a variable is assigned *anywhere* in the file, and `$LDM_WORKSPACE` is -- 66 lines too late -- so it passed, which was confirmed by running that class against the unfixed script rather than assumed. The new scanner asks whether every **top-level** read is preceded by its own first assignment, using brace depth rather than line position as the boundary: a function body is deferred until something calls it, and the first `function` in that file sits at line 26, above the configuration block. A test pins that distinction so the looser positional scan cannot be substituted later. A full top-of-script scan finds line 139 was the only instance.

## [v2.26.6-pre.5] - 2026-10-14

### Fixed

- **A boot now records how it ended, not just that it started** (LDM-#2187). `"starting"` was the only status ever written to `startup-status.json`, and it was written only from inside the poll loop -- so a boot that finished successfully left a file indistinguishable from one that stalled. Captured on Windows against pre.3, from a portal that had been serving for minutes: `{"status": "starting", "latest_milestone": "Site Initializer Running", "elapsed_seconds": 174}`. That file is not debug output -- `ldm dashboard` and the MCP tools read it to answer "what is this project doing", and an agent has no containers to look at. One writer now serves the poll loop and all five exit paths: `ready` on success, `failed` on container exit and on an OOM kill, `timeout` on exhaustion. It also records `updated_at`, because `elapsed_seconds` alone cannot distinguish a file written a minute ago from one written last week. It never raises -- failing a boot because a diagnostics file could not be written would be the wrong trade.

- **The readiness headline now says what it measures, and the span before it is accounted for** (LDM-#2181). `_wait_for_ready` accepted a `total_start`, the caller passed it correctly, and the function read `self.manager.args.total_start` instead -- which nothing in production ever sets. Measured on Windows against pre.4: `Liferay ready ... (1m 47s)` against a benchmark `Total Elapsed Time: 2m 51s`, with the missing 1m 4s -- asset sync, compose render, container start -- filed under "LDM Processing", which reads as though LDM spent minutes thinking. The headline deliberately stays the readiness wait: the portal is usable at that moment, and changing what the number means would make every previously quoted figure incomparable. It now **says** so -- `1m 47s awaiting readiness` -- and the breakdown opens with `before the readiness wait` so the phases reconcile with the total. `pre_readiness_seconds` is persisted to `startup-status.json` for the dashboard and the MCP tools.

### Changed

- **The verification suite now reads what LDM recorded about the boot, not merely that it booted** (LDM-#2177). LDM-#2169 shipped with unit tests that call the matcher and the renderer against a captured log, and nothing in either verification half asserted that a real boot on a real Liferay produces a usable breakdown -- a Feature Verification Script Gate miss, caught after pre.2 was cut. The new assertion reads `startup-status.json`, which LDM writes on every boot, rather than `--benchmark` output, because an assertion that only runs under a flag is one more thing that silently does not run (LDM-#2135). It fails on three distinct shapes: no milestones at all, fewer than three phases, and a set missing `Tomcat Server Ready` however full it otherwise looks. It earned itself on its first real CI run, catching the sliding-window defect that became LDM-#2169. `scripts/check_startup_phases.py` is shared by the `.sh` and `.ps1` halves, so the two cannot drift.

## [v2.26.6-pre.4] - 2026-10-14

### Fixed

- **Tomcat's own startup lines are read at last, and the log-based readiness check works for the first time** (LDM-#2188). The readiness scan went through a helper that returns stdout only, and Tomcat writes its startup lines through juli to **stderr** -- so `Catalina.load Server initialization` and `Catalina.start Server startup in` were invisible to LDM, while every Liferay log4j line on stdout was read fine. Measured on a 223-line container log, far inside any window, with both lines present under `docker logs ... 2>&1` and neither recorded.

  Two visible consequences. The `--benchmark` phase breakdown was missing its Tomcat boundary, so it could show where time went between database init and the site initializer but not when the portal began serving. And `ready_by_logs` -- the log-based readiness shortcut added in LDM-385 on the grounds that it is "often faster and more reliable than the Docker healthcheck in CI" -- matched that same stderr string, so it has **never once fired**. Every boot has fallen through to the Docker healthcheck. Nothing failed, because the fallback is correct, which is exactly why it went unnoticed for its whole life.

  **Expect `ldm run` to report ready sooner.** On the boot this was measured against, Tomcat finished starting at roughly 1m 54s while the healthcheck went green at 2m 54s; the work in between is largely `BundleSiteInitializer` building the DXP Welcome Page, a showcase site that is not needed to use Liferay. So the readiness figure has been reporting the time to finish a sample site rather than the time to a usable portal. The portal is not faster -- the number is finally measuring the right thing.

  Stderr merging is opt-in and used at exactly one call site. Hundreds of callers parse that return value as clean stdout, and folding diagnostics into it by default would corrupt every one of them.

## [v2.26.6-pre.3] - 2026-10-14

### Fixed

- **The `--benchmark` startup phase breakdown now actually prints** (LDM-#2180). It was emitted through `UI.detail`, which only appears under `--info`/`--verbose`, so `ldm run --benchmark` computed the breakdown correctly and showed nobody. Measured against pre.2 on Windows: the Benchmark Report appeared and the phases did not. This is a known failure mode here -- LDM-#1790 fixed exactly this for the pin announcement -- and the tests shipped with LDM-#2169 could not see it because they all call the formatter directly and none touches the call site. The new tests assert the call site.

- **A startup phase can no longer be lost between log polls** (LDM-#2169). The milestone scan read `docker logs --tail 1000` on every poll, which is a sliding window -- and a chatty site initializer emits hundreds of lines in a burst, so `Server startup in` was pushed out of it and never seen. The breakdown silently dropped `Tomcat Server Ready` on exactly the boots it exists to explain: a fast one on a busy project. It now reads the lines *since* the last poll, as a relative duration so a remote node's clock cannot shift the window. The same bug had a latent second half: `ready_by_logs` was recomputed from each window, so once that line scrolled out of the tail the readiness shortcut silently stopped working too. Found by the end-to-end assertion written for this feature, on its first real run.

- **A project with no package is no longer told what "the package records"** (LDM-#2179). The compatibility claim line was announced for every resolved tag, so a project created from scratch was told about a package it did not have, from a publisher who did not exist, and -- lacking any other reading -- it landed as "this Liferay version is unsupported". One user filed three of seven bug reports against this single line and read it as an upgrade regression, because it was added in the release they upgraded to. It now appears only for projects imported from a package, where it is doing the job LDM-#1782 gave it: a package that declares nothing still gets a line of its own, because silence must not read as success. The declared-ceiling refusal is unaffected.

### Changed

- **The quick-start guide now says where the Docker allocation actually lives on Windows** (toward LDM-#2176). The section was headed "Docker Resource Alignment (Windows/WSL2/macOS)" and covered Docker Desktop sliders and Colima, with no mention of `.wslconfig` -- and on the WSL2 backend, which is the Windows default, those sliders are inert. It now names the file, explains that it does not exist until you create it (which is why WSL2's default of 50% of host RAM applies), warns that setting `processors` can only remove cores, and records the measurement behind it: the same machine, tag and cached seed reached `Liferay ready` in **9m 31s** at the 7.6 GB default and **2m 42s** at `memory=11GB`. `ldm doctor` reported a green tick throughout, because the warning threshold stops at 7.5 GB and the WSL2 default presents as 7.6 -- just above the warning and just below the point where the heap stops being a flat 3 GB.

## [v2.26.6-pre.2] - 2026-10-14

### Fixed

- **A project created with `--host-name` now publishes that host name to its client extensions** (LDM-#2154). Liferay derives the DXP config tree from its own `virtualhost` table, and the only thing in LDM that ever wrote that table was the post-restore `UPDATE` in `snapshot/database.py`. So `ldm init`, `ldm run`, a seeded project and an import without a database all published `localhost` however correct `--host-name` was -- and every client extension reads that value, with the portal registering its OAuth redirect URIs against it. A team running this against a custom host measured seventy `No redirectURI in http://localhost/o/oauth2/redirect matching origin https://...` failures in a single run, accounting for ten of their twelve failing specs. LDM now sets the default company's virtual host on every boot, using Liferay's own `company.default.virtual.host.name` and `sync.on.startup` properties, so a project whose database already carries the wrong value -- seeded, imported, or restored from a snapshot taken on another host -- is corrected without a restart or an API call. Note the consequence: LDM owns that value, so one set by hand in the Control Panel is re-applied on the next boot.

- **`ldm restore` no longer exits 0 after a boot that failed and was rolled back** (LDM-#2171). The post-restore boot discarded the pipeline's verdict, and "Restore complete." is printed *before* the boot is attempted, so nothing contradicted it. This was the fourth call site of the defect family fixed for `run`, `up`, `quickstart` and the two `import` paths in pre.1, and the one that was missed. It matters most to callers that cannot see containers: an agent or a script reads exit 0 and goes on to poll a URL that never answers. The inert `is_restore` argument beside it -- passed since 2026-07-15, discarded by the pipeline context, and asserted by a test that could not tell -- is removed.

- **A slow Liferay boot can now be decomposed** (LDM-#2169). Four of the five startup milestones LDM tracked never matched a real 2026.q3.7 log, and the fifth matched the container entrypoint's shell banner 41 seconds before the portal began starting -- so a ten-minute boot reported almost nothing, and the quiet stretch that followed read as a stall after progress. No phase durations were kept at all. Markers are now alternatives per milestone, verified against a captured boot log and kept additive so no Liferay line regresses; the verify phase -- the largest single block of the measured boot, 3m30s with no output whatsoever -- is named; and elapsed time is recorded per milestone, persisted to `startup-status.json` on every boot and printed as a phase breakdown under `--benchmark`.

- **A recurring error is no longer reported as new on every poll** (LDM-#2169). The "N new error(s)" warning deduped against raw log lines, and every Liferay line carries its own timestamp, so no two occurrences of one error were ever equal: a single persistent error was announced as new every 30 seconds for an entire boot. Reported by a user watching a slow start, where it was the most prominent and least trustworthy thing on screen.

- **`--sidecar` no longer forfeits the pre-warmed seed** (LDM-#2164). The search mode is part of a seed's filename and only `-shared-` has ever been published -- 21 assets on the `seeded-states` release, none sidecar -- so `--sidecar` asked for a file that does not exist and was told "No seed found for tag", which reads as "this tag has no seed". The mode-specific name is still tried first, so publishing sidecar seeds later needs no change. Narrower than it first appeared: the seed's mode is derived from `--sidecar` and the tag age rather than from the mode the project resolves to, so a no-flag project on a current tag was already finding the shared seed.

## [v2.26.6-pre.1] - 2026-10-13

### Fixed

- **`ldm import` can now read the checksum `ldm package` writes** (LDM-#2159). `ldm package` produces the sidecar `.sha256` in `sha256sum` format -- `"<digest>  <filename>"` -- and the local import path compared that whole line against a bare digest, so it could never match. Every locally produced `.ldmp` was refused as "corrupted or tampered with" while being bit-for-bit correct. The remote path, which is what imports from a GitHub release, has parsed the same format correctly all along; only the local branch was missing `.split()[0]`. Anyone moving a project between machines by file, archiving a demo, or verifying a package before upload was affected, and the message sent them hunting a damaged file. Found by performing a `.ldmp` round trip by hand -- the first one this project has ever done -- which is now part of the E2E suite.

- **A failed pipeline no longer exits 0** (LDM-#2155). When a stage raises an unexpected exception, `Pipeline.run` rolls back and returns `False`, leaving the verdict to the caller. Every caller discarded it: `ldm run`, `ldm up`, `ldm import` and `ldm quickstart` all reported success after a boot that had been undone. `ldm quickstart` discarded it twice over, never returning what `cmd_run` answered. The CLI now converts that into exit 4 (Orchestration/Deployment Error) and the import paths stop in place, because every caller uses the project name they return as if it named a working project. A `UI.die` inside a stage is untouched and still carries its own code, the idempotent 5 included.

- **The MCP `start_project` tool no longer answers `Success` after a boot that rolled back** (LDM-#2156). It wrapped `cmd_run` in a `try`/`except` and returned success from the else path, but `Pipeline.run` catches the exception and returns `False`, so the `except` never fired. The caller is an AI agent with no exit code to read and no containers to look at -- the string is the entire result -- so it would go on to poll a URL that never answers.

- **A failed `rsync` to a remote compute node is reported** (LDM-#2139), the **MySQL/MariaDB schema wipe is confirmed before importing over it** (LDM-#2140), and **a post-restore virtual-host update that did not land is reported** (LDM-#2141). One defect family in three subsystems: a result computed correctly and read by nobody. The node-migration case was the most serious -- step 3 of 5 could fail while step 4 reassigned the project's target regardless. Reported by the AICA team from their own node trace.

- **`routes` is reclaimed on every path, and the permission model is documented** (LDM-#2143, LDM-#2144). The reclaim table described one list where the code had four, and `routes` was absent from three of them -- so a `routes/default` created before the UMASK fix kept mode 750 indefinitely, and nothing could repair it: `rsync -a` attempts the `chgrp` and is refused, and no process running as the SSH user can fix a directory owned by another uid. The pre-boot reclaim helper is the only mechanism that can, which made the documentation defect the blocking one.

### Changed

- **The E2E suite now performs a `.ldmp` round trip** (LDM-#2131, first of its three proposals): it packs the project, imports the result under a new name, boots it, and asserts the portal actually serves. Every previous `.ldmp` assertion in the suite was refusal testing -- an unparseable manifest and a saved HTTP error page -- so nothing in the verification record could contradict a report that the path was broken. It was broken (LDM-#2159), and it failed *as a refusal*, which refusal testing cannot distinguish from working.

- **The suite now asserts what Liferay published into the DXP config tree**, not merely that the files exist (toward LDM-#2154). Three existing assertions walk `routes/default/dxp` -- scaffolding, mount anchoring and readability -- and none read a byte of the contents, so a tree carrying the wrong domain passed all three. All four published values are now recorded in the verification report whether the assertion passes or fails.

## [v2.26.5] - 2026-10-13

### Changed

- The E2E suites now exercise the node half of `ldm rm --delete` (LDM-#2080), which previously had no end-to-end coverage in either half. Writing and running that check is what found LDM-#2096.

- `mcp` 2.2.0 -> 2.3.0 and `pytest-playwright` 0.9.0 -> 0.10.0. The MCP bump was verified against the real library rather than the suite's mocked one, and each of 2.3.0's breaking changes checked against this codebase.

### Fixed

- **`ldm rm --delete` can no longer hang forever against a compute node** (LDM-#2094). The node removal added in v2.26.4 issued `ssh` with no `BatchMode=yes`, no `ConnectTimeout` and no timeout on the call, while the two other ssh call sites in the same module have had both since they were written. Without `BatchMode`, ssh falls back to an interactive password prompt when the key is missing, rejected, or the host key unknown -- so `ldm rm --delete -y` waits on a prompt nobody can answer, and in CI there is no terminal at all. Without `ConnectTimeout`, the "node may be unreachable" warning that already existed could not be reached promptly. This is the one defect v2.26.4 introduced rather than inherited, and it is why anyone automating `--delete` against a node should take this release.

- **A project whose target node is gone can be removed again** (LDM-#2096). If the node was decommissioned, renamed or `ldm target rm`'d, `ldm rm <project> --delete` exited 1 during teardown and left the containers, volumes, local directory and registry entry in place, with no flag to get past it. `ldm rm --all --delete` had always degraded gracefully through the branch directly below; the single-project form died on the identical condition. A non-local target now warns that containers on the node are not removed, and continues with the local removal. Local projects still fail fast, because a local `compose down` that fails means containers on this machine and deleting anyway would orphan them.

- **A restored site initializer no longer deploys before Liferay is ready** (LDM-#2105). A snapshot restore writes the project tree whole, so a site-initializer client extension sat in `osgi/client-extensions/` before the container started. Liferay processed it during startup and `SiteInitializerClientExtension` threw on a null `Layout` -- 48 times on the reported run -- leaving the bundle STARTED, no group initialised, and `/web/<site>` returning 404. The deferral built for exactly this (LDM-#1779) was wired into `ldm import` only and had never covered restore, so this affected every `ldm quickstart` of a package carrying one since v2.23.0. The zip is now held in `.ldm/deferred-client-extensions/` and deployed once the portal is healthy. The "Gave up waiting for page specifications" and "No matching fragments found" warnings such a run ended with were downstream of this.

- **The automatic search volume repair refuses to destroy a running project's index** (LDM-#2083). It deleted the *shared* Elasticsearch data directory with no prompt and no `--force`, destroying every project's index on the machine -- silently, because a project's healthcheck is an HTTP probe that never touches search. The far less destructive SSL proxy recreate, in the same file, already refused while projects were live. The repair now applies the same guard, names the projects at risk, gives the exact `ldm stop` commands, fails closed when it cannot tell what is running, and captures the failing container's logs to `~/.ldm/infra/search/search-failure-<timestamp>.log` before removing it -- the repair previously destroyed the only evidence of why it ran.

- **`infra setup --force-recreate` no longer mistakes its own container for a port conflict** (LDM-#2101). It removed the global proxy and checked port availability immediately; `docker rm -f` returns before the host releases the bindings, so LDM reallocated to the next free port and -- because a later `infra setup` adopts the running container's ports by design -- fixed the machine on non-standard ports permanently. Measured in a verification report: created on 80/443/18080, then both 80 and 18080 reported "in use" and bumped to 81 and 18081 seconds later. Ports LDM has just released are now awaited; a port genuinely held by other software still reallocates exactly as before.

- **`ldm infra setup` no longer asks which project** (LDM-#2102). It resolved a project to read two values and, with nothing in the working directory, reached the interactive picker -- where the answer silently decided whether the whole machine got a shared database and with which engine, from a list ordered by discovery. It now uses the project the working directory implies, or defaults and explicit flags, and is scriptable.

- **An expired `GITHUB_PAT` is reported as a rejected credential, not a missing package** (LDM-#2098). `ldm quickstart` answered "No compiled LDM Package found in GitHub Releases" against a release that had one and was readable anonymously: the 401 was written at debug level and invisible by default. The warning now names which source supplied the credential, says the release may be readable without it, and states that this is a credential problem. A 403 sent with a credential no longer claims a rate limit, which it usually is not.

- **The verification suites restore the shared state they change** (LDM-#2100, LDM-#2103). The custom SSL port check moved the global proxy to 8443 and nothing put it back, so every project created on that machine afterwards inherited it. The shared-database boot check could leave its workspace directory behind on an abort. Both are now restored from the exit trap, which an early exit cannot skip -- and the port is recorded before the change rather than reset to a hardcoded 443.

- **Promotion keeps a CHANGELOG bullet's continuation paragraphs** (LDM-#2087). `--promote` carried only the first paragraph of each pre-release bullet forward, silently dropping the rest. v2.26.4's notes lost the caveat saying LDM-#2083 was still open, so they read as though it had been fixed.

- **Verification reports can be synced after a release** (LDM-#2090). Staleness was measured against `HEAD` rather than the release, so the first commit landing after a promote invalidated every report from that cycle.

- **The verification suites now actually restore the global proxy port** (LDM-#2112). The restore added for LDM-#2100 never ran. It was the first statement in the exit trap, where the run's own project is still up, and `ldm infra setup --force-recreate` is refused while LDM projects are running -- `-y` is `--non-interactive`, not `--force`. Three verification runs on three platforms reported pass with the proxy still on 8443. It now runs last, after the teardown, passes `--force`, and re-inspects the port afterwards rather than trusting the command's exit code: "reported success" is not "is on 443".

- **A verification run on Windows no longer destroys the shared proxy out from under other projects** (LDM-#2113). The PowerShell half removed `liferay-proxy-global` and `liferay-search-global` unconditionally at the end of every run, where the bash half has always checked for other running projects first. Those projects' containers keep running, so nothing reported a failure -- the symptom was a site that stopped being reachable and a search index served by a node that no longer existed. The same silent shape as LDM-#2083. The two halves now agree.

- **The exit trap's decisions reach the verification report** (LDM-#2111). Three lines went to the console only: the `VERIFICATION FAILED (Exit Code: N)` banner and both global-infrastructure cleanup decisions. One of them -- "Other LDM projects are running ... Skipping global infrastructure cleanup" -- is the line that explains why the proxy survived on a non-standard port rather than being removed, and it was printed on three runs and recorded on none. Having it would have identified LDM-#2112 on the first run instead of the fourth. A restore or a cleanup that cannot be seen in the artifact is indistinguishable from one that never happened.

- **The PowerShell suite no longer fails on output the binary got right** (LDM-#2115). Windows PowerShell 5.1 turns a native command's stderr into error objects and then *formats* them, hard-wrapping at the console width before the script can read the text. A phrase split across that wrap stopped matching, so an assertion reported `'ldm start' refused but did not name 'ldm run'` against a message that says exactly that -- the wrap had landed between `'ldm` and `run'`. It was console-width dependent: the same script, binary and message passed in a wide terminal and failed in a narrow one. Native captures now take each error object's own message, so no formatter runs and nothing is wrapped. Applied to all 40 capture sites rather than to the nine assertions that happened to be caught, because the next multi-word assertion written would have been exposed again. PowerShell 7 renders errors differently and never showed the fault, which is why Linux, macOS and WSL2 runs always passed.

- **The node-delete verification check works on Windows** (LDM-#2117). It writes a target into the project's metadata to exercise the node half of `ldm rm --delete`, and wrote it with `Set-Content -Encoding UTF8` -- which emits a UTF-8 BOM on Windows PowerShell 5.1, where pwsh 7 does not. `read_meta` chooses its parser with `content.strip().startswith("{")`, and a BOM is not whitespace, so BOM-prefixed JSON fell through to key=value parsing, no line in a JSON document contains `=`, and the metadata came back empty. With no target, the removal took the local path and the announcement the check asserts never happened -- against a binary that was behaving correctly.

  The metadata is now written without a BOM. More importantly, the check's own guard was asking the wrong question: it confirmed the node name was present **in the file**, which it was, rather than whether LDM could read it -- and the only consumer that matters could not parse the document at all. Both halves now read `ldm list --json` and require LDM to resolve the project to the node before relying on it, reporting `wrote: X` against `LDM resolved: Y` when they disagree. The bash half never had the BOM problem but carried the same weak guard, and the two are kept identical so they cannot drift apart.

- **LDM no longer hands Docker a port Windows has reserved** (LDM-#2123). `check_port` decides availability by binding, and Windows refuses a bind inside a WinNAT-reserved range with `EACCES` -- the same error an unprivileged process gets for a port below 1024. Both were treated as the privileged-port case, which falls back to asking whether anything is *listening*; nothing ever listens on a reserved port, so it was reported free. LDM then selected it, wrote it into the project metadata as a client extension's host port, published it, and Docker refused with exactly the message LDM-#2036 added a tip to explain. LDM was diagnosing a port it had chosen itself.

  Above 1024 a refused bind now means unavailable and the search moves on. The sub-1024 fallback is kept, because there `EACCES` says only that *LDM* cannot bind it while Docker's daemon still can -- which is what makes `ldm infra setup --ssl-port 443` work. A stored port is also re-examined now: reserved ranges move when the host or WinNAT restarts, so a port recorded on a day it was free could fall inside a reservation later, and the project then failed on every subsequent run with no remedy but hand-editing metadata. Only an outright refusal clears it -- a port merely in use is left alone, since the extension's own container holds it while the project runs and re-resolving on that would move the host port on every `ldm run` (LDM-#1969). The probe binds the wildcard address rather than loopback, because `0.0.0.0` is what Docker publishes on.

  Found verifying v2.26.5-pre.4 on Windows 11 / PowerShell 5.1, where the suite's client-extension fixture declares container port 3001 and WinNAT had reserved that range that day. The same suite had passed on the same machine the day before, against the same binary.

- **`ldm reset <project> all` no longer leaves the database behind** (LDM-#2118). It reported success and left the project's database volume intact; the project then showed `Not Created`, so the surviving data was invisible until the next start quietly booted it. Reported against v2.26.5-pre.1 on isolated PostgreSQL, with the full PGDATA still in place.

  Two independent gaps. The `down -v` the code documents was never performed -- `cmd_down` appends `-v` only when asked, and the call site asked for neither, so the comment above it described an intention the call did not carry out. And the explicit sweep removed `<project>-data` and `<project>-state` while the database volume is named `<db_container>-db-data`, which nothing matched. The same omission is why `ldm reset <project> db`, a documented target, did nothing at all.

  `reset` deliberately does **not** enable the no-compose-file volume sweep, which identifies volumes partly by the name prefix `<project>-`: measured, a reset of `devcon2026` would otherwise have removed `devcon2026-staging-data`, belonging to a different project. That heuristic remains available to `--delete`, which is deliberate and asks first.

- **A restore no longer leaves the previous build's search documents behind** (LDM-#2119). Restoring a snapshot that carries no search snapshot left the project's existing indices untouched: the database was replaced and the old documents survived beside it. Reported after a restore that left 189 object-entry documents for classes that no longer exist.

  Three defects, and the third made the other two moot. The index deletion was reachable only on the branch that restores a search snapshot; it asked for `<container_name>-*` rather than the `ldm-<name>-` prefix LDM actually configures; and it issued a wildcard DELETE, which Elasticsearch 8 rejects with 400 by default while the call discarded the rejection. Taken together the function had never deleted an index, on either branch -- and the reindex LDM schedules made it look handled, because a reindex re-adds documents for classes that still have indexers and an orphaned document is precisely one whose class no longer has one.

  Clearing is now a property of restoring rather than of having something to put back, indices are resolved by name and deleted explicitly, and a failure warns instead of passing silently.

- **The verification suites restore the shared state they change** (LDM-#2121). LDM-#2100 and LDM-#2112 did not actually stop the global proxy being left on a non-standard port, and both v2.26.5-pre.4 reports show it while reporting pass.

  The suite mistook its own containers for other projects -- the exclusion pattern named two of the five containers a run creates -- so the global infrastructure cleanup was skipped on every run, including on an otherwise empty machine. And the proxy port to restore was read from the live container, so on a machine already polluted by an earlier run the capture returned the wrong port, the restore compared it against itself and correctly concluded there was nothing to do. A machine that reached 8443 once stayed there.

  Both halves now ask `ldm list --json`, which is authoritative about what is an LDM project, and take the port from `LDM_SSL_PORT` or the documented default rather than from the machine's current state.

- **The PowerShell suite no longer stops to ask the operator for a parameter** (LDM-#2132). `Get-RunningProjectsExcept` called `ConvertFrom-LdmJson $raw` positionally, leaving that function's `Mandatory` `-Label` unsupplied. Interactively PowerShell does not treat that as an error -- it *prompts*, so every run halted at a bare `Label:` with the suite apparently hung. Under `-NonInteractive` it does not ask: it writes `missing mandatory parameters` to stderr, leaves the variable `$null`, and the function returns its `__unknown__` sentinel, which skips the shared-infrastructure teardown silently. The parse also sat outside the `try`, so a terminating error escaped a function whose entire contract is to answer `__unknown__` rather than throw.

  The restore is now wrapped in a `finally`, so a finalizer that fails part-way cannot take the proxy restore down with it. Three issues had already surfaced as "the restore did not run" -- LDM-#2112 (it ran first and was refused), LDM-#2121 (it compared the polluted port against itself) and this one. Being last is what LDM-#2112 required and is also what made it fragile, so the ordering stays and the guarantee wraps it. The bash half has had this since it was written, via `set +e`.

  Caught by executing the PowerShell half rather than grepping it. A name-grep passes against a call site that cannot run, which is how this shipped in v2.26.5-pre.5.

- **The PowerShell suite assigns the project name it tests with** (LDM-#2135). `$PROJECT_NAME` was read four times -- for the running-project probe, two route-directory paths and an image filter -- and assigned nowhere. PowerShell yields `$null` for an unassigned variable, stringifies it to empty and never errors, so `Join-Path (Join-Path $LDM_WORKSPACE $PROJECT_NAME) "routes/default"` resolved to a path that cannot exist and the LDM-#1944 client-extension assertions reported `SKIPPED (not run)` on every Windows run. They had never executed there. The bash half assigns it and had been running them all along, which is why this looked like a Docker Desktop backend difference and was recorded as one.

- **The suites no longer demand a port that may be occupied** (LDM-#2136). Both halves asked `ldm infra setup --ssl-port 8443` and then asserted the proxy was on 8443. When something already held that port LDM did the right thing and allocated 8444, and the suite failed the run -- reporting the product broken for behaving correctly. Each half now picks a free port first and asserts on the port it actually asked for. Observed on WSL2 against v2.26.5-pre.5.

### Known issues

- `ldm reset <project> search` and `global-search`, and the comma-separated target form shown in the documentation, are accepted and report success while doing nothing (LDM-#2127). The documentation now marks them, and `docs/TROUBLESHOOTING.md` no longer recommends `reset global-search` as a remedy.

- The E2E verification suite does not exercise `ldm reset`, what a restore does to the search indices, or a successful `.ldmp` round-trip (LDM-#2131). Every fix above is covered by unit tests confirmed with neuter probes, but a Windows reserved-port regression in particular could only be caught by a human run.

- A failed `rsync` to a remote compute node is discarded by all four callers of `sync_project_to_target()` (LDM-#2139). The function reports the failure correctly; nothing reads it. The worst case is project migration, where the target metadata is reassigned whether or not the files arrived. Reported by the AICA team from their own node trace.

- On a snapshot restore, the MySQL/MariaDB schema wipe is unchecked (LDM-#2140) and the post-restore `virtualhost` hostname UPDATE is discarded (LDM-#2141). The PostgreSQL wipe in the same function retries and warns; the MySQL one does neither. A restore that leaves the source machine's hostname in the database prints the same output as one that succeeded.

## [v2.26.5-pre.5] - 2026-10-12

### Fixed

- **LDM no longer hands Docker a port Windows has reserved** (LDM-#2123). `check_port` decides availability by binding, and Windows refuses a bind inside a WinNAT-reserved range with `EACCES` -- the same error an unprivileged process gets for a port below 1024. Both were treated as the privileged-port case, which falls back to asking whether anything is *listening*; nothing ever listens on a reserved port, so it was reported free. LDM then selected it, wrote it into the project metadata as a client extension's host port, published it, and Docker refused with exactly the message LDM-#2036 added a tip to explain. LDM was diagnosing a port it had chosen itself.

  Above 1024 a refused bind now means unavailable and the search moves on. The sub-1024 fallback is kept, because there `EACCES` says only that *LDM* cannot bind it while Docker's daemon still can -- which is what makes `ldm infra setup --ssl-port 443` work. A stored port is also re-examined now: reserved ranges move when the host or WinNAT restarts, so a port recorded on a day it was free could fall inside a reservation later, and the project then failed on every subsequent run with no remedy but hand-editing metadata. Only an outright refusal clears it -- a port merely in use is left alone, since the extension's own container holds it while the project runs and re-resolving on that would move the host port on every `ldm run` (LDM-#1969). The probe binds the wildcard address rather than loopback, because `0.0.0.0` is what Docker publishes on.

  Found verifying v2.26.5-pre.4 on Windows 11 / PowerShell 5.1, where the suite's client-extension fixture declares container port 3001 and WinNAT had reserved that range that day. The same suite had passed on the same machine the day before, against the same binary.

- **`ldm reset <project> all` no longer leaves the database behind** (LDM-#2118). It reported success and left the project's database volume intact; the project then showed `Not Created`, so the surviving data was invisible until the next start quietly booted it. Reported against v2.26.5-pre.1 on isolated PostgreSQL, with the full PGDATA still in place.

  Two independent gaps. The `down -v` the code documents was never performed -- `cmd_down` appends `-v` only when asked, and the call site asked for neither, so the comment above it described an intention the call did not carry out. And the explicit sweep removed `<project>-data` and `<project>-state` while the database volume is named `<db_container>-db-data`, which nothing matched. The same omission is why `ldm reset <project> db`, a documented target, did nothing at all.

  `reset` deliberately does **not** enable the no-compose-file volume sweep, which identifies volumes partly by the name prefix `<project>-`: measured, a reset of `devcon2026` would otherwise have removed `devcon2026-staging-data`, belonging to a different project. That heuristic remains available to `--delete`, which is deliberate and asks first.

- **A restore no longer leaves the previous build's search documents behind** (LDM-#2119). Restoring a snapshot that carries no search snapshot left the project's existing indices untouched: the database was replaced and the old documents survived beside it. Reported after a restore that left 189 object-entry documents for classes that no longer exist.

  Three defects, and the third made the other two moot. The index deletion was reachable only on the branch that restores a search snapshot; it asked for `<container_name>-*` rather than the `ldm-<name>-` prefix LDM actually configures; and it issued a wildcard DELETE, which Elasticsearch 8 rejects with 400 by default while the call discarded the rejection. Taken together the function had never deleted an index, on either branch -- and the reindex LDM schedules made it look handled, because a reindex re-adds documents for classes that still have indexers and an orphaned document is precisely one whose class no longer has one.

  Clearing is now a property of restoring rather than of having something to put back, indices are resolved by name and deleted explicitly, and a failure warns instead of passing silently.

- **The verification suites restore the shared state they change** (LDM-#2121). LDM-#2100 and LDM-#2112 did not actually stop the global proxy being left on a non-standard port, and both v2.26.5-pre.4 reports show it while reporting pass.

  The suite mistook its own containers for other projects -- the exclusion pattern named two of the five containers a run creates -- so the global infrastructure cleanup was skipped on every run, including on an otherwise empty machine. And the proxy port to restore was read from the live container, so on a machine already polluted by an earlier run the capture returned the wrong port, the restore compared it against itself and correctly concluded there was nothing to do. A machine that reached 8443 once stayed there.

  Both halves now ask `ldm list --json`, which is authoritative about what is an LDM project, and take the port from `LDM_SSL_PORT` or the documented default rather than from the machine's current state.

### Changed

- `mcp` 2.2.0 -> 2.3.0 and `pytest-playwright` 0.9.0 -> 0.10.0. The MCP bump was verified against the real library rather than the suite's mocked one, and each of 2.3.0's breaking changes checked against this codebase.

### Known issues

- `ldm reset <project> search` and `global-search`, and the comma-separated target form shown in the documentation, are accepted and report success while doing nothing (LDM-#2127). The documentation now marks them, and `docs/TROUBLESHOOTING.md` no longer recommends `reset global-search` as a remedy.

- The E2E verification suite does not exercise `ldm reset`, what a restore does to the search indices, or a successful `.ldmp` round-trip (LDM-#2131). Every fix above is covered by unit tests confirmed with neuter probes, but a Windows reserved-port regression in particular could only be caught by a human run.

## [v2.26.5-pre.4] - 2026-10-09

### Fixed

- **The node-delete verification check works on Windows** (LDM-#2117). It writes a target into the project's metadata to exercise the node half of `ldm rm --delete`, and wrote it with `Set-Content -Encoding UTF8` -- which emits a UTF-8 BOM on Windows PowerShell 5.1, where pwsh 7 does not. `read_meta` chooses its parser with `content.strip().startswith("{")`, and a BOM is not whitespace, so BOM-prefixed JSON fell through to key=value parsing, no line in a JSON document contains `=`, and the metadata came back empty. With no target, the removal took the local path and the announcement the check asserts never happened -- against a binary that was behaving correctly.

  The metadata is now written without a BOM. More importantly, the check's own guard was asking the wrong question: it confirmed the node name was present **in the file**, which it was, rather than whether LDM could read it -- and the only consumer that matters could not parse the document at all. Both halves now read `ldm list --json` and require LDM to resolve the project to the node before relying on it, reporting `wrote: X` against `LDM resolved: Y` when they disagree. The bash half never had the BOM problem but carried the same weak guard, and the two are kept identical so they cannot drift apart.

## [v2.26.5-pre.3] - 2026-10-09

### Fixed

- **The PowerShell suite no longer fails on output the binary got right** (LDM-#2115). Windows PowerShell 5.1 turns a native command's stderr into error objects and then *formats* them, hard-wrapping at the console width before the script can read the text. A phrase split across that wrap stopped matching, so an assertion reported `'ldm start' refused but did not name 'ldm run'` against a message that says exactly that -- the wrap had landed between `'ldm` and `run'`. It was console-width dependent: the same script, binary and message passed in a wide terminal and failed in a narrow one. Native captures now take each error object's own message, so no formatter runs and nothing is wrapped. Applied to all 40 capture sites rather than to the nine assertions that happened to be caught, because the next multi-word assertion written would have been exposed again. PowerShell 7 renders errors differently and never showed the fault, which is why Linux, macOS and WSL2 runs always passed.

## [v2.26.5-pre.2] - 2026-10-09

### Fixed

- **The verification suites now actually restore the global proxy port** (LDM-#2112). The restore added for LDM-#2100 never ran. It was the first statement in the exit trap, where the run's own project is still up, and `ldm infra setup --force-recreate` is refused while LDM projects are running -- `-y` is `--non-interactive`, not `--force`. Three verification runs on three platforms reported pass with the proxy still on 8443. It now runs last, after the teardown, passes `--force`, and re-inspects the port afterwards rather than trusting the command's exit code: "reported success" is not "is on 443".

- **A verification run on Windows no longer destroys the shared proxy out from under other projects** (LDM-#2113). The PowerShell half removed `liferay-proxy-global` and `liferay-search-global` unconditionally at the end of every run, where the bash half has always checked for other running projects first. Those projects' containers keep running, so nothing reported a failure -- the symptom was a site that stopped being reachable and a search index served by a node that no longer existed. The same silent shape as LDM-#2083. The two halves now agree.

- **The exit trap's decisions reach the verification report** (LDM-#2111). Three lines went to the console only: the `VERIFICATION FAILED (Exit Code: N)` banner and both global-infrastructure cleanup decisions. One of them -- "Other LDM projects are running ... Skipping global infrastructure cleanup" -- is the line that explains why the proxy survived on a non-standard port rather than being removed, and it was printed on three runs and recorded on none. Having it would have identified LDM-#2112 on the first run instead of the fourth. A restore or a cleanup that cannot be seen in the artifact is indistinguishable from one that never happened.

## [v2.26.5-pre.1] - 2026-10-09

### Fixed

- **`ldm rm --delete` can no longer hang forever against a compute node** (LDM-#2094). The node removal added in v2.26.4 issued `ssh` with no `BatchMode=yes`, no `ConnectTimeout` and no timeout on the call, while the two other ssh call sites in the same module have had both since they were written. Without `BatchMode`, ssh falls back to an interactive password prompt when the key is missing, rejected, or the host key unknown -- so `ldm rm --delete -y` waits on a prompt nobody can answer, and in CI there is no terminal at all. Without `ConnectTimeout`, the "node may be unreachable" warning that already existed could not be reached promptly. This is the one defect v2.26.4 introduced rather than inherited, and it is why anyone automating `--delete` against a node should take this release.

- **A project whose target node is gone can be removed again** (LDM-#2096). If the node was decommissioned, renamed or `ldm target rm`'d, `ldm rm <project> --delete` exited 1 during teardown and left the containers, volumes, local directory and registry entry in place, with no flag to get past it. `ldm rm --all --delete` had always degraded gracefully through the branch directly below; the single-project form died on the identical condition. A non-local target now warns that containers on the node are not removed, and continues with the local removal. Local projects still fail fast, because a local `compose down` that fails means containers on this machine and deleting anyway would orphan them.

- **A restored site initializer no longer deploys before Liferay is ready** (LDM-#2105). A snapshot restore writes the project tree whole, so a site-initializer client extension sat in `osgi/client-extensions/` before the container started. Liferay processed it during startup and `SiteInitializerClientExtension` threw on a null `Layout` -- 48 times on the reported run -- leaving the bundle STARTED, no group initialised, and `/web/<site>` returning 404. The deferral built for exactly this (LDM-#1779) was wired into `ldm import` only and had never covered restore, so this affected every `ldm quickstart` of a package carrying one since v2.23.0. The zip is now held in `.ldm/deferred-client-extensions/` and deployed once the portal is healthy. The "Gave up waiting for page specifications" and "No matching fragments found" warnings such a run ended with were downstream of this.

- **The automatic search volume repair refuses to destroy a running project's index** (LDM-#2083). It deleted the *shared* Elasticsearch data directory with no prompt and no `--force`, destroying every project's index on the machine -- silently, because a project's healthcheck is an HTTP probe that never touches search. The far less destructive SSL proxy recreate, in the same file, already refused while projects were live. The repair now applies the same guard, names the projects at risk, gives the exact `ldm stop` commands, fails closed when it cannot tell what is running, and captures the failing container's logs to `~/.ldm/infra/search/search-failure-<timestamp>.log` before removing it -- the repair previously destroyed the only evidence of why it ran.

- **`infra setup --force-recreate` no longer mistakes its own container for a port conflict** (LDM-#2101). It removed the global proxy and checked port availability immediately; `docker rm -f` returns before the host releases the bindings, so LDM reallocated to the next free port and -- because a later `infra setup` adopts the running container's ports by design -- fixed the machine on non-standard ports permanently. Measured in a verification report: created on 80/443/18080, then both 80 and 18080 reported "in use" and bumped to 81 and 18081 seconds later. Ports LDM has just released are now awaited; a port genuinely held by other software still reallocates exactly as before.

- **`ldm infra setup` no longer asks which project** (LDM-#2102). It resolved a project to read two values and, with nothing in the working directory, reached the interactive picker -- where the answer silently decided whether the whole machine got a shared database and with which engine, from a list ordered by discovery. It now uses the project the working directory implies, or defaults and explicit flags, and is scriptable.

- **An expired `GITHUB_PAT` is reported as a rejected credential, not a missing package** (LDM-#2098). `ldm quickstart` answered "No compiled LDM Package found in GitHub Releases" against a release that had one and was readable anonymously: the 401 was written at debug level and invisible by default. The warning now names which source supplied the credential, says the release may be readable without it, and states that this is a credential problem. A 403 sent with a credential no longer claims a rate limit, which it usually is not.

- **The verification suites restore the shared state they change** (LDM-#2100, LDM-#2103). The custom SSL port check moved the global proxy to 8443 and nothing put it back, so every project created on that machine afterwards inherited it. The shared-database boot check could leave its workspace directory behind on an abort. Both are now restored from the exit trap, which an early exit cannot skip -- and the port is recorded before the change rather than reset to a hardcoded 443.

- **Promotion keeps a CHANGELOG bullet's continuation paragraphs** (LDM-#2087). `--promote` carried only the first paragraph of each pre-release bullet forward, silently dropping the rest. v2.26.4's notes lost the caveat saying LDM-#2083 was still open, so they read as though it had been fixed.

- **Verification reports can be synced after a release** (LDM-#2090). Staleness was measured against `HEAD` rather than the release, so the first commit landing after a promote invalidated every report from that cycle.

### Changed

- The E2E suites now exercise the node half of `ldm rm --delete` (LDM-#2080), which previously had no end-to-end coverage in either half. Writing and running that check is what found LDM-#2096.

## [v2.26.4] - 2026-10-08

### Fixed

- **`ldm rm --delete` now removes the project directory on its target node, not only the local copy** (LDM-#2077). The command's own help promised to "permanently delete its directory from disk" and removed only what was on your machine. `sync_project_to_target` pushes a project to a node and had no counterpart, so the node kept its copy with whatever state it had accumulated.
- **The fragment-override harness captures the log its failure message names** (LDM-#2071). It ended a failure with "check the portal log for a client-extension deployment failure" and its evidence artifact was 422 bytes -- `report.json` and nothing else. One intermittent failure then cost two 25-minute re-dispatches to re-observe what the failing run could have recorded for free. It now captures `portal.log`, `containers.txt` and the client-extension directory listing; the last of those discriminates between an artifact Liferay never picked up and one it consumed, which are different failures wanting different fixes.
- **The verification suites no longer leak the images they build** (LDM-#2084). Both halves ran `docker rmi -f "<service>:latest"` -- a name Compose has never produced, since it builds `<project>-<service>`. The removal matched nothing on every run since it was written and the failure was swallowed, leaving two images per run behind along with the build cache each one anchors. Measured on a developer machine: 29 GB of reclaimable images, six orphans from three past runs. The fix asks Compose for the image ID before the container is removed, rather than reconstructing a name -- reconstructing it is what broke, and Compose already changed `_` to `-` between v1 and v2 -- and sweeps anything else the run built, scoped to the run's own project name so it cannot reach a base image or another developer's work.
- **The verification suites refuse to start while other LDM projects are running** (LDM-#2085). They reconfigure the *shared* proxy and search node. Starting beside a live project cost two image pulls and then failed at the SSL section, which `ldm infra setup` correctly refuses while projects run -- but by then LDM's automatic search-volume repair had already deleted the shared Elasticsearch data directory, destroying the live project's index while it carried on reporting healthy, because its healthcheck is an HTTP probe that never touches search. The pre-flight runs before the image pulls, names the running projects, gives the exact `ldm stop` commands and says what is at risk. It uses `ldm list --json`, which is authoritative about LDM projects, rather than the `docker ps` grep already present in the cleanup path, which also matches unrelated containers.

## [v2.26.4-pre.2] - 2026-10-07

### Fixed

- **The verification suites no longer leak the images they build** (LDM-#2084). Both halves ran `docker rmi -f "<service>:latest"` -- a name Compose has never produced, since it builds `<project>-<service>`. The removal matched nothing on every run since it was written and the failure was swallowed, leaving two images per run behind along with the build cache each one anchors. Measured on a developer machine: 29 GB of reclaimable images, six orphans from three past runs. The fix asks Compose for the image ID before the container is removed, rather than reconstructing a name -- reconstructing it is what broke, and Compose already changed `_` to `-` between v1 and v2 -- and sweeps anything else the run built, scoped to the run's own project name so it cannot reach a base image or another developer's work.

- **The verification suites refuse to start while other LDM projects are running** (LDM-#2085). They reconfigure the *shared* proxy and search node. Starting beside a live project cost two image pulls and then failed at the SSL section, which `ldm infra setup` correctly refuses while projects run -- but by then LDM's automatic search-volume repair had already deleted the shared Elasticsearch data directory, destroying the live project's index while it carried on reporting healthy, because its healthcheck is an HTTP probe that never touches search. The pre-flight runs before the image pulls, names the running projects, gives the exact `ldm stop` commands and says what is at risk. It uses `ldm list --json`, which is authoritative about LDM projects, rather than the `docker ps` grep already present in the cleanup path, which also matches unrelated containers.

  **This does not make that repair safe** -- it stops the suite being the thing that triggers it. The repair itself destroys every project's index with no guard of its own, where the far less destructive SSL recreate has one; that is tracked as LDM-#2083 and is still open.

## [v2.26.4-pre.1] - 2026-10-07

### Fixed

- **`ldm rm --delete` now removes the project directory on its target node, not only the local copy** (LDM-#2077). The command's own help promised to "permanently delete its directory from disk" and removed only what was on your machine. `sync_project_to_target` pushes a project to a node and had no counterpart, so the node kept its copy with whatever state it had accumulated.

  That directory is not inert: it is bind-mounted straight back into the next container at `/opt/liferay/routes`, so values written weeks earlier are presented to a fresh run as current configuration. Reported with a `routes/default/dxp` tree three weeks older than the container it was mounted into, holding `com.liferay.lxc.dxp.main.domain = localhost` -- which gave every OAuth user-agent application a redirect URI pointing at localhost, so no browser on the real host could complete a handshake.

  **This is the first time LDM deletes anything on a machine it does not own**, and it is treated accordingly. The project name is validated before it can reach an `rm -rf` over ssh -- empty, `.`, `..`, a path separator or a leading `~` are refused, because each turns a project removal into something else. The confirmation prompt names the node and the exact path before you agree. The removal announces itself on every run, including under `-y` where no prompt appears, and says so on success as well as failure: a removal that worked and one that failed must not be distinguishable only by silence.

  An unreachable node warns and continues; the local removal still happens, and the warning says the node's directory survives and will be reused.

- **The fragment-override harness captures the log its failure message names** (LDM-#2071). It ended a failure with "check the portal log for a client-extension deployment failure" and its evidence artifact was 422 bytes -- `report.json` and nothing else. One intermittent failure then cost two 25-minute re-dispatches to re-observe what the failing run could have recorded for free. It now captures `portal.log`, `containers.txt` and the client-extension directory listing; the last of those discriminates between an artifact Liferay never picked up and one it consumed, which are different failures wanting different fixes.

## [v2.26.3] - 2026-10-07

### Added

- **`scripts/boot_timing.sh`**, a deterministic boot-timing harness (LDM-#2057). Reports Liferay's own `Server startup in` figure and container-start-to-Docker-healthy separately, because they move independently -- the healthcheck's `start_period` and `retries` are LDM's to write, so LDM-#2050 moved one and left the other alone. Contributor tooling: it ships in no release artifact. Built to test a claim that v2.26.0 had slowed Liferay's startup, which it refuted -- +0.6% and +2.0% across three runs each of v2.25.0 and v2.26.2-pre.1, with overlapping ranges and v2.25.0's slowest run slower than v2.26.2's slowest.

### Changed

- **`mypy` 2.4.0 and `ruff` 0.16.10** (LDM-#2062). 2.4.0 tightened inference for class attributes with a `None`-only initialiser, which surfaced eight `attr-defined` errors in `ldm_core/ui.py` -- annotations, not a runtime defect. The pre-commit revs moved in the same change as `requirements-dev.txt`, because a drift between them is LDM-#1407: developers chasing findings CI will never raise, or missing ones it will. **Contributors should re-run `pip install -r requirements-dev.txt`.**

### Fixed

- **A stalled container bring-up can no longer hang a run indefinitely** (LDM-#2064). `docker compose up -d` in the run pipeline was the one call LDM placed no bound on, so a bring-up that stopped making progress produced no error, no diagnosis and no end -- it simply stopped being watched. Reported from a consumer's CI as 106 minutes of silence after `Starting Container Stack`, cancelled with the process still alive. It bites hardest against a **remote node**, where `DOCKER_HOST=ssh://` carries the image pull, the build and container creation over a single connection.
- **The bring-up bound now covers every bring-up, not just the common one** (LDM-#2072). LDM-#2064 bounded `docker compose up`/`create` and missed two calls that are also part of starting a stack: the `compose up` the samples and external-snapshot paths issue for the database before a restore, and the `compose start` that completes the bring-up when portal patches are present -- on that path the operation is `create` **+** `start`, and only the first half was bounded. Both now carry the same bound. A `start` that takes thirty minutes is as broken as a `create` that does.

## [v2.26.3-pre.2] - 2026-10-06

### Fixed

- **The bring-up bound now covers every bring-up, not just the common one** (LDM-#2072). LDM-#2064 bounded `docker compose up`/`create` and missed two calls that are also part of starting a stack: the `compose up` the samples and external-snapshot paths issue for the database before a restore, and the `compose start` that completes the bring-up when portal patches are present -- on that path the operation is `create` **+** `start`, and only the first half was bounded. Both now carry the same bound. A `start` that takes thirty minutes is as broken as a `create` that does.

  `compose logs -f` is deliberately left unbounded and now says so in the source: it follows until the user interrupts it, and a bound there would cap a developer's log tail at thirty minutes. A test asserts it stays unbounded, so a later sweep cannot "complete" the guard and break log following.

  Reported by the AI Commerce Accelerator team, who read the shipped code while checking an unrelated answer. The original test could not have caught this -- it matched the verbs `up` and `create`, which are the verbs the author had in mind, and a test written around the shape of a fix cannot find the part of the problem the fix missed. It is replaced by a contract that inverts the default: every compose command the stage issues must be bounded unless explicitly allowed not to be.

## [v2.26.3-pre.1] - 2026-10-06

### Fixed

- **A stalled container bring-up can no longer hang a run indefinitely** (LDM-#2064). `docker compose up -d` in the run pipeline was the one call LDM placed no bound on, so a bring-up that stopped making progress produced no error, no diagnosis and no end -- it simply stopped being watched. Reported from a consumer's CI as 106 minutes of silence after `Starting Container Stack`, cancelled with the process still alive. It bites hardest against a **remote node**, where `DOCKER_HOST=ssh://` carries the image pull, the build and container creation over a single connection.

  The bring-up now carries a 1800s bound and exits `124` with the command named. That is a liveness bound, not a performance limit, and deliberately not the 300s already used for `start`/`stop`/`restart`/`down`: those cannot pull or build and this can, so reusing it would abort a legitimate cold pull. `LDM_BRINGUP_TIMEOUT` overrides it, and `0` removes the bound and warns that it does.

  No claim is made here about *why* a transport stops answering -- that remains open on the reporting side. The bound addresses the part that was LDM's: an operation with no upper limit cannot fail, it can only be abandoned.

### Added

- **`scripts/boot_timing.sh`**, a deterministic boot-timing harness (LDM-#2057). Reports Liferay's own `Server startup in` figure and container-start-to-Docker-healthy separately, because they move independently -- the healthcheck's `start_period` and `retries` are LDM's to write, so LDM-#2050 moved one and left the other alone. Contributor tooling: it ships in no release artifact. Built to test a claim that v2.26.0 had slowed Liferay's startup, which it refuted -- +0.6% and +2.0% across three runs each of v2.25.0 and v2.26.2-pre.1, with overlapping ranges and v2.25.0's slowest run slower than v2.26.2's slowest.

### Changed

- **`mypy` 2.4.0 and `ruff` 0.16.10** (LDM-#2062). 2.4.0 tightened inference for class attributes with a `None`-only initialiser, which surfaced eight `attr-defined` errors in `ldm_core/ui.py` -- annotations, not a runtime defect. The pre-commit revs moved in the same change as `requirements-dev.txt`, because a drift between them is LDM-#1407: developers chasing findings CI will never raise, or missing ones it will. **Contributors should re-run `pip install -r requirements-dev.txt`.**

## [v2.26.2] - 2026-10-02

### Changed

- **The client-extension guide says that Liferay can rewrite a config tree after the container starts** (LDM-#2029). Liferay -- not LDM -- writes the contents of the routes trees, and rewrites them when it deploys a client extension, which can be minutes after a consumer read them. An extension that resolves its OAuth credentials once and caches them for the life of the process keeps working until its access token expires, then fails to renew and never recovers.
- **A wrong explanation removed from the verification suite** (LDM-#2042). Comments added with the LDM-#2042 fix claimed Liferay publishes the routes tree *on client-extension deploy*, inferred from Windows timestamps where the files appeared in the same minute as a deploy. The Fedora report finds all four files 81 lines **before** its first CX deploy, and a vanilla project with no extension publishes them during boot. Publication happens during boot; the trigger is not established. The fix itself is unaffected -- asserting after the deploys is correct either way.

### Fixed

- **Liferay is no longer declared dead while it is still starting** (LDM-#2050). v2.26.0 gave every client-extension and custom-service container `depends_on: liferay: condition: service_healthy` (LDM-#1928) -- and LDM had never written a healthcheck for the liferay service, so the `liferay/dxp` image's own applied: `StartPeriod 10s`, `Interval 4s`, and no `Retries`, meaning Docker's default of three. **Twelve seconds of unresponsiveness marked a working portal unhealthy**, and compose then aborted the stack with `dependency failed to start`, naming Liferay for something that was not Liferay's fault.

## [v2.26.2-pre.1] - 2026-10-02

### Fixed

- **Liferay is no longer declared dead while it is still starting** (LDM-#2050). v2.26.0 gave every client-extension and custom-service container `depends_on: liferay: condition: service_healthy` (LDM-#1928) -- and LDM had never written a healthcheck for the liferay service, so the `liferay/dxp` image's own applied: `StartPeriod 10s`, `Interval 4s`, and no `Retries`, meaning Docker's default of three. **Twelve seconds of unresponsiveness marked a working portal unhealthy**, and compose then aborted the stack with `dependency failed to start`, naming Liferay for something that was not Liferay's fault.

  Before v2.26.0 nothing read that signal, so the image's defaults were harmless. Making extensions wait for Liferay -- correct in itself -- turned a cosmetic default into a load-bearing one.

  Reported from a CI run killed twenty seconds after logging `addLayoutPageTemplates took 7156 ms`, with a clean console and `BundleSiteInitializer` mid-run. The same pipeline passed at 5m53s and died at 7m17s on the same commit and the same LDM version, which is the signature: the dependency is necessary, a slow boot is the other half.

  LDM now writes a healthcheck reusing **the image's own test** -- what "healthy" means stays Liferay's to define, only the patience is ours. Both numbers are derived from choices LDM had already made rather than picked to stop a symptom: `start_period` matches the boot budget `_wait_for_ready` already allows, and `retries` matches the database healthcheck LDM writes in the same file. A fast boot is not delayed by a second, because a probe that succeeds during the start period marks the container healthy immediately.

  **Not reproduced on a workstation.** A warm restart on Fedora stays `starting` then goes `healthy`, never `unhealthy` -- so this rests on the reported cold-boot CI failure and on v2.26.0 having created the dependency, not on a local reproduction. Recorded so nobody assumes one exists.

### Changed

- **The client-extension guide says that Liferay can rewrite a config tree after the container starts** (LDM-#2029). Liferay -- not LDM -- writes the contents of the routes trees, and rewrites them when it deploys a client extension, which can be minutes after a consumer read them. An extension that resolves its OAuth credentials once and caches them for the life of the process keeps working until its access token expires, then fails to renew and never recovers.

  The guide now says to re-resolve on an authentication failure rather than cache, notes that no signal exists for this so failure-driven re-resolution is the available mechanism, and repeats that the directory is named from `projectName` and not the `LCP.json` `id`.

  Filed originally as a defect in LDM's startup ordering. It is not: measurement showed the consumer read valid credentials at container start, and the failure was a cached client id at token renewal nine minutes later. LDM does what it documented; what was missing was telling an extension author the tree can change underneath them.

- **A wrong explanation removed from the verification suite** (LDM-#2042). Comments added with the LDM-#2042 fix claimed Liferay publishes the routes tree *on client-extension deploy*, inferred from Windows timestamps where the files appeared in the same minute as a deploy. The Fedora report finds all four files 81 lines **before** its first CX deploy, and a vanilla project with no extension publishes them during boot. Publication happens during boot; the trigger is not established. The fix itself is unaffected -- asserting after the deploys is correct either way.

## [v2.26.1] - 2026-10-01

### Changed

- **Re-cut of `v2.26.1-pre.1` so the tag carries its own release notes.** There is no code difference: `git diff v2.26.1-pre.1 v2.26.1-pre.2` is `CHANGELOG.md` and nothing else. The pre.1 entry below was committed *after* that tag was pushed, so the tag's snapshot of this file held the empty stub while the branch held the text.

### Fixed

- **A reserved Windows port no longer costs you WSL** (LDM-#2041). The tip v2.26.0 shipped for a port inside a Windows reserved range named WSL as a consumer of WinNAT in one sentence and recommended restarting WinNAT in the next, with no warning. It cost the maintainer their WSL networking within minutes of release, and it can defeat its own purpose: Docker Desktop on the WSL2 backend rides the same stack, so following the tip to fix a Docker port problem can take Docker down on the way.
- **The routes probe says why it skipped** (LDM-#2042). It had reported a bare "no files under routes/" on three consecutive Windows runs while Linux and macOS reported four published files -- which does not distinguish *the files are absent* from *this check cannot see them*, and only the first is a defect in LDM.

## [v2.26.1-pre.2] - 2026-10-01

### Changed

- **Re-cut of `v2.26.1-pre.1` so the tag carries its own release notes.** There is no code difference: `git diff v2.26.1-pre.1 v2.26.1-pre.2` is `CHANGELOG.md` and nothing else. The pre.1 entry below was committed *after* that tag was pushed, so the tag's snapshot of this file held the empty stub while the branch held the text.

  Verification against pre.1 would have worked -- `SCRIPT_VERSION` in both halves and `LDM_MAGIC_VERSION` all read `2.26.1-pre.1` in the tag and on the branch, so the bundle's scripts and the binary were the matched pair the per-tag bundle exists to guarantee. This is about a tag being a faithful snapshot of what it claims, not about the artifacts being wrong.

## [v2.26.1-pre.1] - 2026-10-01

### Fixed

- **A reserved Windows port no longer costs you WSL** (LDM-#2041). The tip v2.26.0 shipped for a port inside a Windows reserved range named WSL as a consumer of WinNAT in one sentence and recommended restarting WinNAT in the next, with no warning. It cost the maintainer their WSL networking within minutes of release, and it can defeat its own purpose: Docker Desktop on the WSL2 backend rides the same stack, so following the tip to fix a Docker port problem can take Docker down on the way.

  Restarting Docker Desktop is now offered first as the safe remedy. The WinNAT route is still there, carrying its cost -- it **disrupts WSL2 and the Docker Desktop WSL2 backend** -- and the `wsl --shutdown` needed to recover. Pinned by a test on the properties rather than the prose: the recovery step is present, the safe option precedes the disruptive one, and the warning sits beside the command it warns about.

- **The routes probe says why it skipped** (LDM-#2042). It had reported a bare "no files under routes/" on three consecutive Windows runs while Linux and macOS reported four published files -- which does not distinguish *the files are absent* from *this check cannot see them*, and only the first is a defect in LDM.

  The two halves were never measuring the same thing. `verify_e2e_refactor.sh` runs `find` **directly on the host**; the PowerShell half mounts the path into a second container and runs `find` **there**, because bash can read POSIX modes natively and PowerShell cannot. Reasonable in itself, but the one platform that fails is the one with the extra indirection, and on Docker Desktop a Windows-filesystem bind mount need not surface one container's writes to another.

  The skip branch now counts from the host as well and names which case it is: *"the files exist; this check cannot see them through a second container's bind mount"*, or *"not reaching the host here, so a client extension could not read it either"*. The next Windows run settles it at no cost. The `.sh` half is deliberately unchanged -- with no container in that path, a host count *is* the probe count, so the same branch there would be tautological.

## [v2.26.0] - 2026-10-01

### Added

- **The verification suite can now see things it never could** (LDM-#1952, LDM-#1955, LDM-#1966). Several of its checks passed without being able to fail: the routes pairing compared two names that were the same string, the filesystem probe never ran at all because `stat -f` is BSD's format flag but GNU's `--file-system`, and the client-extension fixture had never been shaped like a real extension -- no `LCP.json`, no OAuth application, nothing at `/opt/liferay/routes` to shadow. Each of those gaps had been hiding a live defect, including the one an external team reported as LDM-#1911. The suite now observes **both sides** of the routes boundary in one run -- the directory Liferay publishes against the one LDM mounts -- asserts the modes that actually land on disk, and announces a check it could not evaluate rather than reporting it as a pass. Every product fix in this release was found this way rather than by reading code.
- **Client extensions receive their own config tree** (LDM-#1928). A client extension declares **two** config trees in its `LCP.json` and reads both -- `LIFERAY_ROUTES_DXP` and `LIFERAY_ROUTES_CLIENT_EXTENSION`. LDM forwarded the second variable straight out of the extension's own `LCP.json` and **mounted nothing at it**, so every extension was pointed at a path containing nothing. That tree, `routes/default/<ext-id>`, is where Liferay publishes per-extension config -- including the OAuth2 credentials it generates when it registers the extension's application, which `lxcConfig.oauthApplication(erc)` resolves from there. Only the DXP half had ever been mounted. The container-side targets are **derived** from the extension's own declaration rather than assumed, so a non-standard path is honoured and the constants are only a fallback.
- **Custom services join the shared config space** (LDM-#1928). A `custom_containers` service now receives the routes subtree, the `LIFERAY_LXC_DXP_MAIN_DOMAIN`/`_DOMAINS` variables and `extra_hosts`, the same as a client extension. It previously received none of them, so it could neither read anything Liferay published nor resolve the project host back to the Docker host. Everything LDM adds is **additive**: a volume, variable or `depends_on` declared by the user always wins, because a custom container is an arbitrary third-party image and mounting over its own files is exactly LDM-#1911 done to an image LDM knows nothing about.
- **The routes tree is scaffolded before it is mounted** (LDM-#1928). Docker creates a missing bind-mount source itself, as an empty root-owned directory. Subtrees are now created from the compose that was just generated, so a mount and its host directory cannot drift apart. Skipped for remote targets deliberately -- creating a remote node's directories on the local machine would be worse than not creating them -- and recorded as an open question in `docs/explanation/remote-node-architecture.md` rather than left silent.
- **E2E and architecture coverage for all of the above** (LDM-#1927, LDM-#1934, LDM-#1935). The verification suite now builds the client-extension image and **runs** it, asserting the extension's own code at `/opt/liferay/routes` survives LDM's mounts -- the previous fixture was `FROM alpine`, so nothing could be shadowed and the check would have passed against the very mount that broke a live container. It also asserts both config trees, the `service_healthy` gate specifically, the scaffolded directories and the custom-service case, which was never exercised at all. The mechanism itself is now recorded in `.agents/skills/ldm-architecture/SKILL.md`, with a test that fails if the code and that document disagree.
- **A Docker host that runs out of disk names the remedy** (LDM-#1906). A failure caused by a full Docker host now points at `ldm system prune --images` instead of surfacing the raw error, which read as a corrupt download or a broken image.
- **`ldm system doctor` now says whether this filesystem actually honours the permissions LDM sets** (LDM-#1946). FAT32 and exFAT accept a permission change, report success, and silently discard it -- and the mode they synthesise is the **most** restrictive one, so a container is locked out of the whole tree rather than being let in. Docker Desktop hides this on macOS and Windows; on native Linux with an external drive it fails hard while every diagnostic claims the permissions were fixed. The check measures rather than guessing from the filesystem's name, which also catches a POSIX volume with macOS's "Ignore ownership on this volume" set. Where modes are not honoured there is no setting that adapts -- the remedy is to move the project or remount the volume, and the check says so.
- **`ldm system doctor` now reports which Traefik routers the proxy actually loaded** (LDM-#1989). LDM writes the routing rules for every client extension and had no way to tell you whether the proxy picked them up. A rule that did not load returns a plain 404, which is indistinguishable from a wrong hostname, an extension that was never a container, a missing hosts entry, or a proxy fault -- five causes, one symptom, and nothing to separate them. Diagnosing one such 404 with an external team took several days. The check also reports the entrypoints each router is bound to, which is the one thing the container's own configuration cannot tell you.
- **A client extension whose two names differ now says which is which** (LDM-#1984). Its subdomain comes from the `id` in `LCP.json`; its config directory is named from `projectName`. By convention the first drops the hyphens the second keeps, so the two look nearly identical, and requesting the wrong one gets a 404 with nothing to indicate why. LDM now prints both, and which of them is a hostname, whenever they differ.
- **Upgrading now tells you if you need to rotate credentials** (LDM-#1995). The debug-bundle leak fixed in v2.26.0-pre.6 is fixed in the code, but a fix cannot undo a disclosure: anyone who generated a `doctor --bundle` and attached it to a ticket or an issue has credentials in someone else's hands, and those stay valid until they are changed. Upgrading past this release now says so once, names exactly what to rotate, and says plainly that nothing was exposed if you never ran that command with `--bundle` — which is most people.
- **`ldm start` accepts the share flags** (LDM-#2010). `--share`, `--share-subdomain`, `--share-domain`, `--share-url`, `--share-provider`, `--share-image` and `--share-inspector`, which previously existed on `ldm run` only -- `ldm start x --share` was `unrecognized arguments`. That mattered because `run` **reconfigures** the project before booting it, which is more than someone sharing an already-configured project asked for, and in the reported case the reconfigure is exactly what failed. Sharing here is auxiliary: the project starts, and then it is shared, so `ldm start --share` saves running `ldm start` and `ldm share start` in sequence rather than changing what either does. The tunnel opens only once every container has started. `--share` with `--all` is refused up front -- a tunnel leases one subdomain and forwards to one target, and finding that out after N projects had started would be worse than useless.
- **`ldm share start --url https://peters.lfr-demo.se`** (LDM-#2008) takes the address in the form it is actually handed over in -- in chat, in a ticket, in the portal -- instead of requiring it be decomposed into `--subdomain` and `--domain` correctly. A scheme, a port, a path, a trailing dot and mixed case are all tolerated. LDM now also prints the address it is about to claim *before* connecting, which no output previously said at any point.
- **`ldm share start` says where the address came from, not just what it resolved to** (LDM-#2019). A run that printed `Using custom domain 'dev.example.com'` for a domain the user had never typed was reported as "it is ignoring my subdomain". It was not -- the subdomain was honoured and the *domain* came from `~/.ldmrc` -- but establishing that took a read across three resolution sources. The public URL line now carries the provenance of each half: `subdomain 'peters' from the command line, domain 'dev.example.com' from ~/.ldmrc`. Sources named include `--url` and `--domain` distinctly, the project's `meta`, `~/.ldmrc`, and -- worth spelling out, because it is how a machine acquires a pin nobody remembers setting -- `your prompt answer, now saved to ~/.ldmrc`.
- **`ldm share status` reports the same provenance** (LDM-#2019), because it is where you look when an address has already surprised you: `Address from: subdomain 'peters' from the live tunnel, domain 'lfr-demo.se' from ~/.ldmrc`. It resolves nothing and writes nothing -- unlike `share start` it will not prompt for a domain, and will not persist one to `~/.ldmrc`, so reading the status can never change what the next share does.
- **The global proxy's log level and format are reachable** (LDM-#2005). `docker logs liferay-proxy-global` returning nothing at exit 0 was reported as a possible broken logging driver. It is not: LDM sets no logging configuration at all, and **Traefik's own default level is `ERROR`**, so the proxy is silent unless something fails. An unreadable driver exits *non-zero*; exit 0 with no output means the log is genuinely empty.
- **`LDM_DOCKER_TUNNEL` opens one SSH connection per run instead of one per Docker command** (LDM-#1993), for projects on a remote compute node. Docker's SSH connection helper opens a fresh connection for every `docker --context` invocation, and LDM has ~86 such call sites plus 13 for compose. Measured on an affected node: 478 `Accepted publickey` in 30 hours against sshd's default `MaxStartups 10:30:100`, with 714 lines of throttling -- surfacing to the user as `Docker not accessible`, which names neither SSH nor the node.
- **Every environment variable LDM reads is listed in one place** (LDM-#2025), in `docs/reference/configuration.md`. Three variables shipped during this cycle -- `LDM_DOCKER_TUNNEL`, `LDM_PROXY_LOG_LEVEL` and `LDM_PROXY_LOG_FORMAT` -- were documented in two other files and not in the reference, and a downstream team wired two of the three into their pipeline and missed the third.
- **A port Windows has reserved is now diagnosed, not dumped** (LDM-#2036). Docker refusing to bind a port inside a Windows reserved range surfaced the daemon's own text -- `bind: An attempt was made to access a socket in a way forbidden by its access permissions` -- which reads as a privilege problem and is not. The range is usually taken by Hyper-V or WSL through WinNAT; nothing is listening on the port, so every "what is holding this" check comes back empty. LDM now names the cause, how to confirm it (`netsh interface ipv4 show excludedportrange protocol=tcp`), how to clear it, and the fact that the ranges move when the host restarts -- so a port that worked yesterday can fail today.

### Changed

- **Liferay runs with `UMASK=0022`** (LDM-#1944). Liferay runs under Tomcat, and `catalina.sh` sets `UMASK="0027"` unless the variable is already present -- `750` on directories and `640` on files. Every config tree Liferay published was therefore readable only by uid 1000, while a client extension runs as whatever uid its own image declares. LDM now sets `UMASK=0022` on the Liferay service, so those trees are `755`/`644`. This is **tighter than the previous behaviour, not looser**: `routes` is already reclaimed at `chmod 777` before boot, so the contents were world-readable on the host either way. Note this is a hardening in its own right and **not** the fix for LDM-#1944 -- the extension was never being refused.
- **BEHAVIOUR CHANGE: client-extension and custom-service containers wait for Liferay to be serving** (LDM-#1928). They now declare `depends_on: {liferay: {condition: service_healthy}}`, resolved against the `liferay/dxp` image's **own** `HEALTHCHECK`, which curls `/c/portal/layout` -- so "serving pages", not merely "process started". They previously started concurrently with a boot that takes minutes and read an empty config tree. **Your extension container will appear later than before.** Deploying the extension's artifact is unchanged and still happens immediately, before Liferay is ready -- that ordering is load-bearing, because the artifact is what causes Liferay to register the extension and create its OAuth profile in the first place.
- **Credential-shaped variables are withheld from containers on every route** (LDM-#1910). Where a variable is genuinely needed, an explicit `!` negation re-admits it and the decision is announced rather than silent.
- **`ldm system upgrade` labels the installed version, not the search channel** (LDM-#1912). A stable release was reported as a pre-release when discovered via `--beta`.
- **Liferay runs with `UMASK=0022`** (LDM-#1944, LDM-#1946). `catalina.sh` defaults Tomcat's umask to `0027` unless the variable is already set -- `750` on directories, `640` on files -- so every config tree Liferay published was readable only by uid 1000, while a client extension runs as whatever uid its own image declares. Confirmed against the reporting deployment's logs: `java.io.FileNotFoundException` from `RoutesPortalK8sConfigMapModifier` on three occasions before this change, and none after.
- **Service-targeted variables are filtered on the name the container receives** (LDM-#1954). The blacklist was tested against the host spelling, which carries a service prefix the container never sees, so any pattern anchored at the start of the name never matched -- `SERVICEID_LIFERAY_ROUTES_CLIENT_EXTENSION` sailed past a `LIFERAY_ROUTES_*` rule and arrived as `LIFERAY_ROUTES_CLIENT_EXTENSION`, repointing a tree LDM itself mounts.
- **The WSL certificate path in the troubleshooting guide is correct, and asserted** (LDM-#1958).
- **The client-extension boundary checks run on pull requests, not only after a release tag** (LDM-#1975). `verify_e2e_refactor.sh` is the only suite that observes LDM's edges with Liferay and Docker, and it ran solely on tag pushes -- so every client-extension regression this cycle was found *after* a version number had been spent. A path-filtered slice now runs on any pull request touching the compose builder, the workspace scanners or the pipelines: about five and a half minutes against the full suite's twenty-two, because the boundary assertions themselves take under a minute and the rest is booting a portal. A partial run says so in its own output and is never recorded as a full verification.
- **The PowerShell suite checks custom services again** (LDM-#1982). An edit in v2.26.0-pre.3 removed that check from `verify_e2e_refactor.ps1` while leaving its error message behind, so a different check ran under its name. Windows verification only; the Linux script, which is what CI runs, was unaffected.
- **The verification suite now checks the generated compose for duplicate host ports** (LDM-#1987). Nothing had ever read the port mappings: the only sign of a clash was a container failing to start, minutes later and in a different phase, looking like a Docker fault rather than a configuration one. The suite now fails at generation time and names both services. Its absence is the single clearest reason the defect above survived four passes.
- **A flaky test no longer fails for reasons unrelated to what it tests** (LDM-#1979). Its mocked clock advanced on every reading rather than once per attempt, so the result depended on how many times the code under test happened to look at the clock. It failed on one Python version while three others passed in the same run.
- **The snapshot permission list can no longer contain an entry that does nothing** (LDM-#1992). It reclaims permissions over a list of path keys, and `paths.get(key)` cannot distinguish a key that does not exist from a directory that is not there — so a wrong key was a silent no-op, with no warning and no log line. One such entry had never done anything. It is removed, which changes no behaviour because nothing it would have done was ever done, and a test now fails if a key is not real. The two lists this file maintains are also named for what they hold — one takes path keys, the other directory names — because the same string was valid in one and meaningless in the other, which is how the dead entry looked correct.
- **`ldm system doctor` now reports routing rules the proxy never acted on** (LDM-#2001). It previously listed what the proxy had loaded, which cannot show you the thing most worth knowing: a client extension whose routing was requested and never created. That reads as a healthy proxy — Liferay plus its own internal entries — unless something knows another was expected. The check now compares what LDM asked for against what exists and names the difference, and when something is missing it points at the proxy's log rather than at the labels, because in that situation the labels are correct and the proxy is the only thing that knows why it skipped them.
- **`ldm share start` records the subdomain it used**, not only the domain (LDM-#2008). A later `ldm run --share` on the same project fell back to the project name and came up on a different address. The containerised provider and the run pipeline had always persisted both.
- **Three new sections in `scripts/verify_e2e_refactor.{sh,ps1}`** covering share domain resolution, the stopped-project refusal, and the share flags on `start`. Each was run against both the fixed and the unfixed code on both halves, and each reports the same failures in the same words. Deliberately not a live tunnel: that would import five dependencies the script cannot control -- the gateway, DNS, a token, a leasable subdomain, and a client version the gateway may refuse -- and a release verification that can go red for reasons unrelated to the release is worse than no check. Gating such a test on `lfr-tunnel` being on PATH would be worse still, since it would skip on every CI runner, for ever, and report green.
- **The tunnel base domains LDM classifies against are now learned from the gateway** (LDM-#2015), instead of being a hardcoded pair that was correct by luck. `split_share_host()` decides whether a share domain is a gateway base domain, a host **on** one, or a custom vanity domain -- and it decided that against `["lfr-demo.online", "lfr-demo.se"]` compiled into the binary. That is right for today's hosted gateways and wrong for anything else: a gateway domain LDM had not been told about was read as a vanity domain, so a host on it was never split, no gateway pin was applied, and the portal-registration warning fired for a name needing no registration.
- **`ldm share start --dry-run` still reaches nothing at all.** The fetch happens once per real run and is cached for 24 hours; a dry run uses the cache or the seed. An older gateway, a gateway whose operator declines to advertise, a failed fetch and a stale cache all fall back rather than reporting that the gateway serves no domains -- which would have classified every host as a vanity domain. Both verification suites assert a dry run leaves no cache file behind.
- **The snapshot reclaim policy is one declaration instead of two drifting lists** (LDM-#1942). A `client-extensions` entry sat in the reclaim loop for its whole life without ever firing: it is a valid directory *name* and an invalid path *key*, and `paths.get(key)` cannot tell a wrong key from an absent directory. The policy is now declared once, keyed only by `setup_paths` keys, and **a key that is not real says so** instead of silently reclaiming nothing.

### Removed

- **The ROI claim, and `ldm system roi`** (LDM-#1924). `LDM first-boot seeding saved you 14m 0s of manual work!` was a hardcoded constant passed to a function that formats whatever integer it is handed -- `UI.format_duration(840)` is exactly `14m 0s`, which is why the figure was suspiciously round. It was printed identically whether seeding took twenty seconds from a warm cache or ten minutes from a fresh ~1GB download, while the real elapsed time was measured and discarded. No derivation for the number exists anywhere in the repository's history. Removed outright rather than reworded, following the same decision already taken for the database-restore claim -- which had left `ldm system roi` advertising a contributor whose call site had not existed for months. The `--reset` flag goes with it.

### Fixed

- **Client-extension containers could not use the config-tree mechanism at all** (LDM-#1911). The metadata mount landed on `/opt/liferay/routes`, which is correct for the Liferay container but is the **application's own route handlers** in an extension built on `liferay/node-runner` (`COPY . /opt/liferay`) -- 16 `.cjs` handlers sat there on the deployment that reported it. Mounting over it shadows the app and the container will not start. Reported by an external team consuming LDM, not caught here.
- **Seven behaviours lost in the `stack.py` to `composer.py` refactor** (LDM-#1918), restored with tests that assert *why* each value must be what it is, plus a mechanical guard that fails when a parsed field has no consumer.
- **Service-targeted host environment never reached a client-extension container** (LDM-#1903). The code implementing it worked, but nothing ever called it with a `target_id`, so the branch was unreachable and an extension received only what its own `LCP.json` declared.
- **Two unreachable gating parameters** in `UI.patch` and the disk-space helper (LDM-#1905).
- **Verification reports record which environment produced them** (LDM-#1907, LDM-#1909). A CI container and a developer's workstation reporting the same distro shared one compatibility-matrix row, so whichever synced second silently replaced the first -- a Fedora 44 workstation row at Docker 29.8.1 was destroyed that way and replaced by CI's 28.0.4, removing the only evidence LDM had been exercised on the newer engine. PowerShell 5.1 and 7 on one host collided the same way. Reports now declare a `Run Context:`, and the PowerShell half supplies its own edition, which the CLI cannot see for itself.
- **LDM mounted a routes directory Liferay never writes to** (LDM-#1944). Liferay names the per-extension config tree from the extension's `projectName`, taken from the `ext.lxc.liferay.com/projectName` ConfigMap label; LDM derived it from the `id` in `LCP.json`. Those are different strings for essentially every extension -- the id drops the hyphens the directory keeps, and all 16 samples in `ldm-cx-samples` differ. Traced through Liferay's own `BaseConfigurationFactory` and `RoutesPortalK8sConfigMapModifier` rather than inferred. **It did not fail loudly**, which is why it survived four diagnoses: the scaffold creates whatever the compose declares, so the extension read a real, empty, *readable* directory while Liferay filled a different one beside it.
- **A client extension with no `LCP.json` id is refused, not silently dropped** (LDM-#1962). Such an artifact previously crashed compose generation: `ldm run` exited **0** having written no `docker-compose.yml` at all, and every client extension in the project vanished without a word. Every real client extension carries an `LCP.json` beside its `client-extension.yaml`, so this shape is not a supported one -- LDM now refuses it explicitly and moves the zip into a `rejected/` directory rather than deploying something it cannot identify. A site initializer is exempt, matching the existing `is_service` rule.
- **The pre-boot scaffold is re-wired** (LDM-#1917). `migrate_layout` creates every essential directory before the stack starts, specifically to deny Docker the chance to create a bind-mount source itself as an empty root-owned directory. It had been silently unwired by a refactor months earlier, which is why `marketplace` had no creator at all.
- **A client extension can finally read the config tree Liferay writes** (LDM-#1944). This is the release that closes the bug an external team reported, and the cause was not the one it looked like. **A bind mount resolves its source inode once, at container-create time.** LDM mounted each config tree at its own leaf -- `routes/default/<projectName>` -- and Liferay deletes and recreates that directory after the mount exists. The container kept the orphaned inode and read an empty directory for the rest of its life, while the live one was populated beside it. Measured on the reporting deployment: the extension held inode `2013444` while the host directory was `2013445`, holding 38 files Liferay had written without error. The decisive evidence was the control in the same capture -- `routes/default/dxp/`, mounted into the *same container at the same moment*, reading correctly, because Liferay does not recreate that one.
- **BEHAVIOUR CHANGE: client extensions no longer publish a host port** (LDM-#1973, LDM-#1969). A client extension is reached through Traefik, by subdomain -- `<ext-id>.<host_name>` -- which resolves over the Docker network to the port its `LCP.json` declares. The host port mapping was never on that access path, and SSL projects had never had one at all. It was also actively harmful: the published port was computed by a rewrite (`8080` became `28080`, `80`/`443` gained 10000) applied **downstream** of the per-project uniqueness resolution and never deduplicated itself, so two extensions could be assigned distinct ports and still collide -- `Bind for 0.0.0.0:28080 failed: port is already allocated`. Fixing the allocation in isolation did not help, because the exclusion set is computed before the rewrite.
- **`ldm config` no longer prints stored credentials** (LDM-#1970). It printed every stored value verbatim, which put a live API key and an auth token into a user's terminal and therefore into that session's scrollback and any capture of it. Values are now masked by **key name**, because neither redaction point could work: the listing prints `key = value` with spaces while `UI.redact` requires `KEY=value`, and `ldm config <key>` prints the value alone with no key beside it for anything downstream to key on. Asking for a credential by name now **refuses and exits non-zero** rather than printing nothing, so `TOKEN=$(ldm config gemini_api_key)` fails at that line instead of binding an empty string. `--reveal` is the opt-in. If you have run `ldm config` in a shared or recorded session, rotate what it printed.
- **Fatal errors now show you the fix** (LDM-#1971). Five failure paths put the error at one verbosity tier and the remedy at a lower one, so the remedy printed nothing unless `--info` or `--verbose` was already set -- and re-running to recover it was impossible, because the process had exited. The `sudo` guard runs on **every** invocation, so this was the first thing a new Linux user met: a refusal, with `sudo usermod -aG docker $USER` suppressed. The Colima path printed the literal words "To fix this, run:" followed by nothing at all.
- **`scripts/setup_pre_commit.sh` installs the git hook** (LDM-#1950). It tested for `pre-commit` anywhere on `PATH`, so a global install satisfied the check while the project venv had none, and the hook installation was nested inside that same test -- meaning it never ran once dependencies were present, which is exactly when it is needed. `.git/hooks/pre-commit` carries an absolute interpreter path and is shared by every worktree, so a deleted checkout left the hook pointing at a missing interpreter and commits stopped being gated with nothing reporting it. Contributors should re-run the script.
- **A client extension is reachable again in a project without SSL** (LDM-#1985, LDM-#1969). Two corrections to one block, and the net change is four deleted lines.
- **Two client extensions in one project no longer fight over the same host port** (LDM-#1987, LDM-#1969). The root cause, after three fixes that did not reach it.
- **`ldm info` and the dashboard reported the wrong address for a client extension** (LDM-#1981). Both appended the wrong port -- `ldm info` used Liferay's, and the dashboard a hardcoded 8080 -- so the URL LDM told you to visit reached **Liferay**, which answered 404. Both now report the extension's own port. This is the address a user is most likely to follow, and a wrong one costs exactly the debugging these commands exist to save.
- **`ldm system doctor --bundle` no longer puts credentials in a zip it calls sanitized** (LDM-#1974). The bundle is meant to be attached to support tickets and GitHub issues. It contained your global config (`ngrok_authtoken` and any stored API key), every project's metadata (`admin_password`, `db_password`) and the tunnel token. Two of those went through a redaction step that **does nothing to these files** -- it looks for `KEY=value` and they are JSON -- and the tunnel token was copied in whole with no redaction attempted at all. Values are now masked by key name, including inside nested structures, and the tunnel token is recorded as present rather than included. **If you generated a bundle with an earlier version and shared it, treat what it contained as disclosed.**
- **`ldm info` and the dashboard reported the wrong address for a client extension** (LDM-#1981, shipped in pre.5 and noted here for completeness). Both appended a port belonging to something else, so the URL LDM told you to visit reached Liferay and answered 404.
- **A client extension could be given routing instructions the proxy silently threw away** (LDM-#1996). If its `LCP.json` declared a port entry marked external but gave no port number — or set `targetPort` explicitly to null — LDM wrote a routing label containing the literal text `None`. **Traefik cannot read that, and it discards the whole container's routing configuration rather than the one bad line.** The extension then runs, looks correctly configured, and its address returns 404 with nothing anywhere saying why. The port is now resolved so that a declaration missing its value falls through to the next one rather than being taken as the answer.
- **A host on a known tunnel base domain was read as a custom domain** (LDM-#2008). `share_domain` carries three different kinds of value and LDM told them apart with a bare membership test against a hardcoded list, which has no answer for the most natural thing a user can supply: the host they were given. Measured, `--domain peters.lfr-demo.se` failed three ways at once -- the public URL came out `https://peters.peters.lfr-demo.se`, which can never resolve; the "custom domains must be registered and approved in the portal" warning fired for a subdomain the gateway leases and that needs no registration; and no gateway pin was applied, so the client elected its own and the URL LDM printed diverged from the one actually leased. The classification is now three-way -- a known base domain, a host **on** one, or a genuine vanity domain -- applied at the single point the CLI flag, the project `meta` and `~/.ldmrc` all funnel through. A `--subdomain` that disagrees with the subdomain implied by the domain is refused rather than silently resolved: either is plausibly intended, and picking one is how a tunnel comes up on an address nobody asked for.
- **A failed refresh of the dependency matrix invented a PostgreSQL downgrade** (LDM-#2007). `ldm run` refused to reconfigure a project over a change that had not happened -- the compose file pinned `postgres:16.2`, the project `meta` recorded `16.2`, and the matrix itself specifies `16.2`. Two defects composed. The bundled baseline was read from the repository root, which **neither packager ships**, so an installed build had no baseline at all and the fallback existed only for developers running from a checkout. And past 24 hours the cache was skipped outright, so a perfectly valid copy sat unread on disk while a failed refresh returned the empty baseline. Every dependency then took its hardcoded literal, and `"16"` compares as a downgrade from any genuine `16.x` pin. The matrix now ships inside the package; the fallback order is fresh cache, refresh, **stale cache**, bundled baseline, saying which of the last two it used; and an unresolved version is left unresolved rather than becoming a placeholder that the guard then compares against. An offline run also no longer overwrites the recorded version with that placeholder.
- **`ldm share start` opened a tunnel to a project that was not running** (LDM-#2009), then failed with the gateway's own vocabulary -- `Downstream Offline: Local target port 8080 is not responsive` -- after resolving a domain, ensuring a binary, checking its version against the gateway, fetching a token, leasing a subdomain and starting a background process. All of that was work done for a tunnel that was never going to serve, and the answer arrived last and described the symptom rather than the cause. LDM now establishes locally, before any of it, that there is something to share, and says so naming `ldm start <project>`. A container that is `starting`, `unhealthy` or `restarting` still counts as running -- a Liferay mid-boot is a legitimate thing to tunnel to.
- **`ldm share start --dry-run` required an installed client and a gateway token** (LDM-#2008), and wrote the project `meta`. The short-circuit sat below all three acquisitions, so the one code path that could have been exercised in CI was the one that could not be, which is why the classification defect above reached a user rather than a test. A dry run now resolves and prints without a binary, a token or a network, and writes nothing.
- **The verification bundle omitted a helper the verify scripts shell out to** (LDM-#2017), so a verification run performed the correct way -- from the published release assets -- failed on `check_cx_fixture_realism.py` not existing. Both `v2.26.0-pre.9` and `-pre.10` are unverifiable for this reason and neither can be promoted.
- **A tunnel that dies mid-run is now reported as a tunnel** (LDM-#1993), rather than surfacing as a connection refused against a loopback port -- a symptom naming the wrong subject. It distinguishes "established then died" from "never established", says what ssh said or that it said nothing, reports once per node rather than per command, and falls back to per-command connections rather than failing the run. It says *detected at*, not *died at*: nothing watches the ssh process, so the death is noticed when a command next needs the tunnel.
- **`verify_e2e_refactor.ps1` no longer dies halfway through on Windows PowerShell 5.1** (LDM-#2026). The LDM-#1944/#1946 config-tree readability probe handed `docker` a multi-line `sh -c '...'` payload containing double quotes. Windows PowerShell 5.1 does not escape those when building the command line for a native process, so `docker.exe`'s own argument parser re-split the script at them; `sh` received a truncated `-c` payload and the trailing words became positional parameters, reporting `for: line 6: syntax error: unexpected end of file`. pwsh 7 passes the argument intact, which is why it reproduced nowhere else.
- **`verify_e2e_refactor.ps1` no longer calls a function that does not exist** (LDM-#2028). `Invoke-LoggedCommand` was invoked at lines 3847 and 4189 and defined nowhere in the repository, so the client-extension service section threw `The term 'Invoke-LoggedCommand' is not recognized` the moment it was reached. The real helper is `Log-AndRun`, which takes its arguments as a space-separated **string** -- it does `$args_list.Split(' ')` -- so both sites had the wrong name *and* the wrong argument shape. The `.sh` half is correct at both places; this was a PowerShell-side transcription error.
- **The PowerShell verification suite no longer asserts less than the shell one** (LDM-#2031). Three defects, all Windows-only, all in the region past line 2783 that no Windows run had reached until this week.
- **A repaired Elasticsearch no longer fails the whole verification** (LDM-#2032). `ldm infra` reported three recoverable conditions with `UI.error`, then repaired the search volume and exited 0. The suite scans command output for failure markers *after* the exit code has passed, so a **successful** recovery failed the run -- intermittently, costing a full run each time. All three are now warnings; `UI.die` at the second restart attempt is untouched, so a search engine that never comes up is still an Infrastructure error. The third site was found by reading the path rather than trusting appearances: it looks terminal and is not, breaking instead to "Snapshots may fail initially" while the run continues.
- **The legacy-command check could never fail** (LDM-#2039). It asserted that `ldm doctor --help` printed a usage banner. If the legacy translation broke completely, argparse prints one anyway -- `usage: ldm [-h] ...` -- so the test passed while the behaviour it existed to verify was entirely broken. It now asserts the **translated** target (`ldm system doctor`, `ldm infra setup`), which an untranslated command does not produce.
- **A run that dies before provisioning no longer invents a second failure** (LDM-#2035). The project was never created, so `ldm rm` correctly reported it missing -- and the suite called that a removal failure and added "the project directory may remain", describing leftovers from something that never existed. The two cases are now told apart on evidence: LDM reports it missing **and** no container carries the name. Anything else still warns, because that warning is LDM-#1436's signal, which has fired on runs that otherwise passed and remains unexplained.
- **The installer's own run instruction now works** (LDM-#2037). It ended with `.\verify_e2e_refactor.ps1`, which on a default Windows execution policy fails to load. No hint could come from the suite -- PowerShell refuses to load the file, so nothing in it runs -- and a one-time note would not have helped either, since `-Scope Process` dies with the window. The instruction now leads with the form that needs no policy change at all, and resolves `pwsh` or `powershell` to match the host rather than guessing.

## [v2.26.0-pre.16] - 2026-10-01

### Added

- **A port Windows has reserved is now diagnosed, not dumped** (LDM-#2036). Docker refusing to bind a port inside a Windows reserved range surfaced the daemon's own text -- `bind: An attempt was made to access a socket in a way forbidden by its access permissions` -- which reads as a privilege problem and is not. The range is usually taken by Hyper-V or WSL through WinNAT; nothing is listening on the port, so every "what is holding this" check comes back empty. LDM now names the cause, how to confirm it (`netsh interface ipv4 show excludedportrange protocol=tcp`), how to clear it, and the fact that the ranges move when the host restarts -- so a port that worked yesterday can fail today.

  A sibling of the disk-space tip from LDM-#1906: same call site, returns nothing for anything it does not recognise, so no other failure changes. A port genuinely held by another container is deliberately **not** claimed -- that is a different problem with a different remedy (LDM-#1350), and sending that user to WinNAT would be worse than silence.

### Fixed

- **The legacy-command check could never fail** (LDM-#2039). It asserted that `ldm doctor --help` printed a usage banner. If the legacy translation broke completely, argparse prints one anyway -- `usage: ldm [-h] ...` -- so the test passed while the behaviour it existed to verify was entirely broken. It now asserts the **translated** target (`ldm system doctor`, `ldm infra setup`), which an untranslated command does not produce.

  It was also miscased. The LDM-#2031 conversion made it case-sensitive on `"Usage"`, and argparse emits lowercase. The audit rule behind that conversion -- confirm the literal exists somewhere in `ldm_core` -- was too weak: `"Usage: ldm <command> [options]"` does exist, on a different code path than this command takes. Every converted literal has been re-audited against string constants extracted by AST rather than raw file text, so comments and docstrings no longer count as output; this was the only break.

- **A run that dies before provisioning no longer invents a second failure** (LDM-#2035). The project was never created, so `ldm rm` correctly reported it missing -- and the suite called that a removal failure and added "the project directory may remain", describing leftovers from something that never existed. The two cases are now told apart on evidence: LDM reports it missing **and** no container carries the name. Anything else still warns, because that warning is LDM-#1436's signal, which has fired on runs that otherwise passed and remains unexplained.

- **The installer's own run instruction now works** (LDM-#2037). It ended with `.\verify_e2e_refactor.ps1`, which on a default Windows execution policy fails to load. No hint could come from the suite -- PowerShell refuses to load the file, so nothing in it runs -- and a one-time note would not have helped either, since `-Scope Process` dies with the window. The instruction now leads with the form that needs no policy change at all, and resolves `pwsh` or `powershell` to match the host rather than guessing.

## [v2.26.0-pre.15] - 2026-10-01

### Fixed

- **The PowerShell verification suite no longer asserts less than the shell one** (LDM-#2031). Three defects, all Windows-only, all in the region past line 2783 that no Windows run had reached until this week.

  A mount check read the host path as `v.split(":")[0]`, which on `C:/Users/...` is **`"C"`** -- so the check rejected a mount that was correct, and the error message printed the very mount that refuted it. Unix host paths carry no colon, which is why macOS and Fedora passed throughout. Four sites, fixed by slicing off the known container suffix rather than splitting; verified it still rejects both wrong shapes it exists to catch.

  The same expression elsewhere was **silently passing**: it produced an always-empty set on Windows, so the published-versus-addressed comparison had nothing in it and the assertion verified nothing at all. The `.sh` half had already been rewritten away from that approach and the `.ps1` had kept the superseded version, so the fix was to port the `.sh` implementation across -- it reads `LIFERAY_ROUTES_CLIENT_EXTENSION` and takes the container side of the mount, which no drive letter can disturb, and is stricter besides.

  And PowerShell's `-match` is case-insensitive by default, where the shell half greps case-sensitively almost everywhere (111 plain `grep -q` against 6 `grep -qi`). 36 occurrences were converted, each confirmed verbatim in `ldm_core` or test-created first. **Not a blanket conversion**: polarity decides. A match leading to `[SUCCESS]` must be narrow, because broad passes on output LDM never produced; a match leading to `[ERROR]` must stay broad, because narrow misses failures. Eleven were deliberately left -- narrowing the guard that catches wording LDM must *not* emit would defeat it.

- **A repaired Elasticsearch no longer fails the whole verification** (LDM-#2032). `ldm infra` reported three recoverable conditions with `UI.error`, then repaired the search volume and exited 0. The suite scans command output for failure markers *after* the exit code has passed, so a **successful** recovery failed the run -- intermittently, costing a full run each time. All three are now warnings; `UI.die` at the second restart attempt is untouched, so a search engine that never comes up is still an Infrastructure error. The third site was found by reading the path rather than trusting appearances: it looks terminal and is not, breaking instead to "Snapshots may fail initially" while the run continues.

### Added

- **Every environment variable LDM reads is listed in one place** (LDM-#2025), in `docs/reference/configuration.md`. Three variables shipped during this cycle -- `LDM_DOCKER_TUNNEL`, `LDM_PROXY_LOG_LEVEL` and `LDM_PROXY_LOG_FORMAT` -- were documented in two other files and not in the reference, and a downstream team wired two of the three into their pipeline and missed the third.

  The list is **derived from the source**, because the obvious implementation reproduces the bug: a grep for `os.environ.get("LDM_...")` finds 26 variables and misses all three this was raised about. LDM reads them three ways -- a literal, a module constant (`TUNNEL_ENV_VAR = "LDM_DOCKER_TUNNEL"`), and a `${...}` in a shipped Compose template that never reaches Python at all. The check walks the AST for the first two and scans resources for the third, finding 31, and fails when the table and the code disagree. Variables LDM *writes into containers* are excluded deliberately: documenting them as settings would invite people to set values that are overwritten.

## [v2.26.0-pre.14] - 2026-09-30

### Fixed

- **`verify_e2e_refactor.ps1` no longer calls a function that does not exist** (LDM-#2028). `Invoke-LoggedCommand` was invoked at lines 3847 and 4189 and defined nowhere in the repository, so the client-extension service section threw `The term 'Invoke-LoggedCommand' is not recognized` the moment it was reached. The real helper is `Log-AndRun`, which takes its arguments as a space-separated **string** -- it does `$args_list.Split(' ')` -- so both sites had the wrong name *and* the wrong argument shape. The `.sh` half is correct at both places; this was a PowerShell-side transcription error.

  **Neither line had ever executed.** Both arrived during this cycle (#1919 and #1953, `v2.26.0-pre.1` onward, no stable tag), and every Windows-native run died earlier at the LDM-#2026 quoting defect. Fixing that unmasked this -- which is the general hazard worth naming: a suite that aborts halfway hides every defect after the abort, and fixing them one reported line at a time costs a pre-release number each. Line 4189 was never reached even on the pre.13 run, so a fix aimed only at the reported line would have burnt another number to find it.

  The remedy is therefore a whole-file check rather than a patch. A new guard walks the PowerShell AST and reports every `Verb-Noun` command the script invokes that is neither defined in it nor resolvable as a cmdlet; externals such as `python`, `docker` and `chcp.com` are not `Verb-Noun` shaped and are skipped, and the one Windows-only cmdlet is allowlisted so it stays portable. Run over the whole script, `Invoke-LoggedCommand` is the **only** genuine phantom -- so the class is exhausted, not sampled. Against the script as published in `v2.26.0-pre.13` it reports exactly lines 3847 and 4189, and clean against the fix.

  PowerShell resolves a function name only when the line runs, so neither the parser nor PSScriptAnalyzer objected: the file parses fine and the name is a valid command reference right up until it is evaluated. No CI job runs this script end-to-end under Windows PowerShell 5.1, so nothing in the pipeline could see it either.

## [v2.26.0-pre.13] - 2026-09-30

### Fixed

- **`verify_e2e_refactor.ps1` no longer dies halfway through on Windows PowerShell 5.1** (LDM-#2026). The LDM-#1944/#1946 config-tree readability probe handed `docker` a multi-line `sh -c '...'` payload containing double quotes. Windows PowerShell 5.1 does not escape those when building the command line for a native process, so `docker.exe`'s own argument parser re-split the script at them; `sh` received a truncated `-c` payload and the trailing words became positional parameters, reporting `for: line 6: syntax error: unexpected end of file`. pwsh 7 passes the argument intact, which is why it reproduced nowhere else.

  It aborted the run at line 2783 of 5674. **29 sections had passed; 35 never ran**, including every Share assertion this cycle added -- so a Windows-native run had never exercised them. The `.sh` half is unaffected: bash receives the payload as one argument, and macOS and Fedora runs of pre.12 covered those sections and passed.

  The probe is now handed to the container base64-encoded, so the argument reaching `docker.exe` carries no quote, newline, `$` or `&` for any parser to act on -- removing the class rather than tuning quoting that would have to be right across 5.1, pwsh 7 and `docker.exe` simultaneously. The `\r` strip before encoding is load-bearing: a CRLF checkout would otherwise decode to a script `sh` rejects, failing in a way indistinguishable from the bug.

  **Broken since pre.2**, when the probe was added -- `git tag --contains` puts that commit in no stable tag. The last native PowerShell 5.1 verification on record is `2.25.0-pre.3`, which predates the probe entirely, so it has never passed on 5.1 and was on course to ship in v2.26.0.

  A static guard now fails when any native-command argument in the `.ps1` spans lines. It stands in for a test CI cannot run: `ci.yml`'s only PowerShell 5.1 job exercises this script's *helper functions*, not the script, so nothing in the pipeline observes this class at all.

## [v2.26.0-pre.12] - 2026-09-30

### Added

- **`ldm share start` says where the address came from, not just what it resolved to** (LDM-#2019). A run that printed `Using custom domain 'dev.example.com'` for a domain the user had never typed was reported as "it is ignoring my subdomain". It was not -- the subdomain was honoured and the *domain* came from `~/.ldmrc` -- but establishing that took a read across three resolution sources. The public URL line now carries the provenance of each half: `subdomain 'peters' from the command line, domain 'dev.example.com' from ~/.ldmrc`. Sources named include `--url` and `--domain` distinctly, the project's `meta`, `~/.ldmrc`, and -- worth spelling out, because it is how a machine acquires a pin nobody remembers setting -- `your prompt answer, now saved to ~/.ldmrc`.

- **`ldm share status` reports the same provenance** (LDM-#2019), because it is where you look when an address has already surprised you: `Address from: subdomain 'peters' from the live tunnel, domain 'lfr-demo.se' from ~/.ldmrc`. It resolves nothing and writes nothing -- unlike `share start` it will not prompt for a domain, and will not persist one to `~/.ldmrc`, so reading the status can never change what the next share does.

- **The global proxy's log level and format are reachable** (LDM-#2005). `docker logs liferay-proxy-global` returning nothing at exit 0 was reported as a possible broken logging driver. It is not: LDM sets no logging configuration at all, and **Traefik's own default level is `ERROR`**, so the proxy is silent unless something fails. An unreadable driver exits *non-zero*; exit 0 with no output means the log is genuinely empty.

  ```bash
  LDM_PROXY_LOG_LEVEL=DEBUG LDM_PROXY_LOG_FORMAT=json ldm infra restart-proxy
  ```

  Both default to Traefik's own defaults, so nothing changes for anyone who does not ask. The point is not that `DEBUG` shows more -- it is that `ERROR` is **already on**, so raising the level adds nothing for error-shaped causes and everything for the class Traefik does not treat as an error. Measured against `traefik:v3.6.1` with LDM's production flags: a malformed `traefik.*` label logs at `ERR`; a `traefik.docker.network` naming a network the container is not on logs at `WRN` **and routes anyway, to a defaulted IP**; only the provider filtering a container out is `DEBUG`-only. The middle case has its own troubleshooting entry, because a route that exists and serves possibly the wrong backend is a worse shape than an absent one.

- **`LDM_DOCKER_TUNNEL` opens one SSH connection per run instead of one per Docker command** (LDM-#1993), for projects on a remote compute node. Docker's SSH connection helper opens a fresh connection for every `docker --context` invocation, and LDM has ~86 such call sites plus 13 for compose. Measured on an affected node: 478 `Accepted publickey` in 30 hours against sshd's default `MaxStartups 10:30:100`, with 714 lines of throttling -- surfacing to the user as `Docker not accessible`, which names neither SSH nor the node.

  Measured on `node-a` with this change, 20 identical commands: **21 SSH authentications without the tunnel, 1 with it**, and 21.9s against 4.0s. A full verb sequence -- compose up with an image pull, `ps`, `exec`, streaming `logs -f`, `cp`, `compose down -v` -- completes on **2** authentications total. Off by default.

  **What this does not prove**, stated because the issue has had to retract twice: the reported drops are not verified as fixed. The affected node's `MaxStartups` has since been raised to `100:30:200`, so it cannot shed connections whatever LDM does. The mechanism is measured; the outcome's conditions no longer exist.

### Fixed

- **A tunnel that dies mid-run is now reported as a tunnel** (LDM-#1993), rather than surfacing as a connection refused against a loopback port -- a symptom naming the wrong subject. It distinguishes "established then died" from "never established", says what ssh said or that it said nothing, reports once per node rather than per command, and falls back to per-command connections rather than failing the run. It says *detected at*, not *died at*: nothing watches the ssh process, so the death is noticed when a command next needs the tunnel.

### Changed

- **The snapshot reclaim policy is one declaration instead of two drifting lists** (LDM-#1942). A `client-extensions` entry sat in the reclaim loop for its whole life without ever firing: it is a valid directory *name* and an invalid path *key*, and `paths.get(key)` cannot tell a wrong key from an absent directory. The policy is now declared once, keyed only by `setup_paths` keys, and **a key that is not real says so** instead of silently reclaiming nothing.

  Two tempting fixes were tried and rejected, both by measurement. **Deriving the archive list from path keys** would have silently stopped archiving `<root>/configs` -- `configs` is valid in both vocabularies and resolves to *different directories* in each, so the archive would have gained `osgi/configs`, already inside the `osgi` entry, and lost the real one. **Indexing with `paths[key]` so a bad key raises** is wrong too: the loop runs inside a broad `except Exception`, so the raise is swallowed and aborts the *whole* loop -- trading one quiet entry for every quiet entry. Behaviour is otherwise unchanged and pinned by tests; what is reclaimed did not move.

## [v2.26.0-pre.11] - 2026-09-29

### Fixed

- **The verification bundle omitted a helper the verify scripts shell out to** (LDM-#2017), so a verification run performed the correct way -- from the published release assets -- failed on `check_cx_fixture_realism.py` not existing. Both `v2.26.0-pre.9` and `-pre.10` are unverifiable for this reason and neither can be promoted.

  `verify_e2e_refactor.sh` resolves the helper as `${E2E_SCRIPT_DIR}/check_cx_fixture_realism.py` and the PowerShell half as `Join-Path $PSScriptRoot "check_cx_fixture_realism.py"` -- beside the verify script, in both cases. `build_verification_bundle.py` shipped only the two verify scripts, so in a repository checkout all three sit in `scripts/` together and the reference resolves, while from an unzipped bundle the helper is simply absent. It has been missing since LDM-#1975 moved the client-extension realism checks into a shared file.

  **No CI run could have caught it.** Every workflow invokes the verify script from the repository, so the packaged layout is exercised only by a person running from the release assets -- which is what found it. All five `-pre.10` tag workflows passed, Release E2E and both Platform Verifications included.

  The requirement is now **derived rather than maintained**: a test parses both verify scripts for the helpers they invoke and asserts each is a bundle member. A hand-written list drifts the moment someone adds a helper, which is exactly what happened here. It carries its own guard-the-guard assertion, because a reference pattern that stopped matching would let the check pass while verifying nothing.

## [v2.26.0-pre.10] - 2026-09-29

### Changed

- **The tunnel base domains LDM classifies against are now learned from the gateway** (LDM-#2015), instead of being a hardcoded pair that was correct by luck. `split_share_host()` decides whether a share domain is a gateway base domain, a host **on** one, or a custom vanity domain -- and it decided that against `["lfr-demo.online", "lfr-demo.se"]` compiled into the binary. That is right for today's hosted gateways and wrong for anything else: a gateway domain LDM had not been told about was read as a vanity domain, so a host on it was never split, no gateway pin was applied, and the portal-registration warning fired for a name needing no registration.

  No server change was required. `GET /api/version` -- the endpoint `lfr-tunnel -check-version` already calls -- is unauthenticated and has always carried `supported_domains`; it was simply undocumented, which is why two separate designs were drafted for a field that already existed (lfr-tunnel#2294, closed unbuilt; lfr-tunnel#2295 documents it).

  **The advertised list extends the built-in seed; it does not replace it.** `get_default_tunnel_domain()` returns the first entry, so the seed's *order* decides which gateway LDM defaults to, while the advertised list is the set of names a gateway answers on and carries no preference. Measured: the live gateways advertise the seed's pair in the opposite order, so substituting one for the other would have silently changed the default gateway. `tunnel_base_domains` in `~/.ldmrc` still replaces the lot and suppresses the fetch, and remains the mechanism for a self-hosted gateway.

  Nothing about this is visible if you use the hosted gateways, because they advertise exactly what was hardcoded. What changes is that a domain added to them is picked up without an LDM release, and that the list is no longer right by accident.

- **`ldm share start --dry-run` still reaches nothing at all.** The fetch happens once per real run and is cached for 24 hours; a dry run uses the cache or the seed. An older gateway, a gateway whose operator declines to advertise, a failed fetch and a stale cache all fall back rather than reporting that the gateway serves no domains -- which would have classified every host as a vanity domain. Both verification suites assert a dry run leaves no cache file behind.

## [v2.26.0-pre.9] - 2026-09-29

### Added

- **`ldm start` accepts the share flags** (LDM-#2010). `--share`, `--share-subdomain`, `--share-domain`, `--share-url`, `--share-provider`, `--share-image` and `--share-inspector`, which previously existed on `ldm run` only -- `ldm start x --share` was `unrecognized arguments`. That mattered because `run` **reconfigures** the project before booting it, which is more than someone sharing an already-configured project asked for, and in the reported case the reconfigure is exactly what failed. Sharing here is auxiliary: the project starts, and then it is shared, so `ldm start --share` saves running `ldm start` and `ldm share start` in sequence rather than changing what either does. The tunnel opens only once every container has started. `--share` with `--all` is refused up front -- a tunnel leases one subdomain and forwards to one target, and finding that out after N projects had started would be worse than useless.

- **`ldm share start --url https://peters.lfr-demo.se`** (LDM-#2008) takes the address in the form it is actually handed over in -- in chat, in a ticket, in the portal -- instead of requiring it be decomposed into `--subdomain` and `--domain` correctly. A scheme, a port, a path, a trailing dot and mixed case are all tolerated. LDM now also prints the address it is about to claim *before* connecting, which no output previously said at any point.

### Fixed

- **A host on a known tunnel base domain was read as a custom domain** (LDM-#2008). `share_domain` carries three different kinds of value and LDM told them apart with a bare membership test against a hardcoded list, which has no answer for the most natural thing a user can supply: the host they were given. Measured, `--domain peters.lfr-demo.se` failed three ways at once -- the public URL came out `https://peters.peters.lfr-demo.se`, which can never resolve; the "custom domains must be registered and approved in the portal" warning fired for a subdomain the gateway leases and that needs no registration; and no gateway pin was applied, so the client elected its own and the URL LDM printed diverged from the one actually leased. The classification is now three-way -- a known base domain, a host **on** one, or a genuine vanity domain -- applied at the single point the CLI flag, the project `meta` and `~/.ldmrc` all funnel through. A `--subdomain` that disagrees with the subdomain implied by the domain is refused rather than silently resolved: either is plausibly intended, and picking one is how a tunnel comes up on an address nobody asked for.

- **A failed refresh of the dependency matrix invented a PostgreSQL downgrade** (LDM-#2007). `ldm run` refused to reconfigure a project over a change that had not happened -- the compose file pinned `postgres:16.2`, the project `meta` recorded `16.2`, and the matrix itself specifies `16.2`. Two defects composed. The bundled baseline was read from the repository root, which **neither packager ships**, so an installed build had no baseline at all and the fallback existed only for developers running from a checkout. And past 24 hours the cache was skipped outright, so a perfectly valid copy sat unread on disk while a failed refresh returned the empty baseline. Every dependency then took its hardcoded literal, and `"16"` compares as a downgrade from any genuine `16.x` pin. The matrix now ships inside the package; the fallback order is fresh cache, refresh, **stale cache**, bundled baseline, saying which of the last two it used; and an unresolved version is left unresolved rather than becoming a placeholder that the guard then compares against. An offline run also no longer overwrites the recorded version with that placeholder.

- **`ldm share start` opened a tunnel to a project that was not running** (LDM-#2009), then failed with the gateway's own vocabulary -- `Downstream Offline: Local target port 8080 is not responsive` -- after resolving a domain, ensuring a binary, checking its version against the gateway, fetching a token, leasing a subdomain and starting a background process. All of that was work done for a tunnel that was never going to serve, and the answer arrived last and described the symptom rather than the cause. LDM now establishes locally, before any of it, that there is something to share, and says so naming `ldm start <project>`. A container that is `starting`, `unhealthy` or `restarting` still counts as running -- a Liferay mid-boot is a legitimate thing to tunnel to.

- **`ldm share start --dry-run` required an installed client and a gateway token** (LDM-#2008), and wrote the project `meta`. The short-circuit sat below all three acquisitions, so the one code path that could have been exercised in CI was the one that could not be, which is why the classification defect above reached a user rather than a test. A dry run now resolves and prints without a binary, a token or a network, and writes nothing.

### Changed

- **`ldm share start` records the subdomain it used**, not only the domain (LDM-#2008). A later `ldm run --share` on the same project fell back to the project name and came up on a different address. The containerised provider and the run pipeline had always persisted both.

- **Three new sections in `scripts/verify_e2e_refactor.{sh,ps1}`** covering share domain resolution, the stopped-project refusal, and the share flags on `start`. Each was run against both the fixed and the unfixed code on both halves, and each reports the same failures in the same words. Deliberately not a live tunnel: that would import five dependencies the script cannot control -- the gateway, DNS, a token, a leasable subdomain, and a client version the gateway may refuse -- and a release verification that can go red for reasons unrelated to the release is worse than no check. Gating such a test on `lfr-tunnel` being on PATH would be worse still, since it would skip on every CI runner, for ever, and report green.

## [v2.26.0-pre.8] - 2026-09-28

### Fixed

- **A client extension could be given routing instructions the proxy silently threw away** (LDM-#1996). If its `LCP.json` declared a port entry marked external but gave no port number — or set `targetPort` explicitly to null — LDM wrote a routing label containing the literal text `None`. **Traefik cannot read that, and it discards the whole container's routing configuration rather than the one bad line.** The extension then runs, looks correctly configured, and its address returns 404 with nothing anywhere saying why. The port is now resolved so that a declaration missing its value falls through to the next one rather than being taken as the answer.

  This is the same mistake as v2.26.0-pre.1's, one line above the comment describing it: a default that does not apply because the value is present and empty rather than absent.

### Changed

- **`ldm system doctor` now reports routing rules the proxy never acted on** (LDM-#2001). It previously listed what the proxy had loaded, which cannot show you the thing most worth knowing: a client extension whose routing was requested and never created. That reads as a healthy proxy — Liferay plus its own internal entries — unless something knows another was expected. The check now compares what LDM asked for against what exists and names the difference, and when something is missing it points at the proxy's log rather than at the labels, because in that situation the labels are correct and the proxy is the only thing that knows why it skipped them.

  Raised by the deployment whose run produced exactly that: a running extension, on the right network, with correct labels, and no routing rule at all.

## [v2.26.0-pre.7] - 2026-09-27

### Added

- **Upgrading now tells you if you need to rotate credentials** (LDM-#1995). The debug-bundle leak fixed in v2.26.0-pre.6 is fixed in the code, but a fix cannot undo a disclosure: anyone who generated a `doctor --bundle` and attached it to a ticket or an issue has credentials in someone else's hands, and those stay valid until they are changed. Upgrading past this release now says so once, names exactly what to rotate, and says plainly that nothing was exposed if you never ran that command with `--bundle` — which is most people.

### Changed

- **The snapshot permission list can no longer contain an entry that does nothing** (LDM-#1992). It reclaims permissions over a list of path keys, and `paths.get(key)` cannot distinguish a key that does not exist from a directory that is not there — so a wrong key was a silent no-op, with no warning and no log line. One such entry had never done anything. It is removed, which changes no behaviour because nothing it would have done was ever done, and a test now fails if a key is not real. The two lists this file maintains are also named for what they hold — one takes path keys, the other directory names — because the same string was valid in one and meaningless in the other, which is how the dead entry looked correct.

  Whether a working key should take its place is deliberately still open (LDM-#1942): one candidate would newly reclaim a tree, and the other is your own client-extension source, which this code would chown away. That needs a real Linux run to observe at all, so it is not being guessed at.

## [v2.26.0-pre.6] - 2026-09-27

### Fixed

- **`ldm system doctor --bundle` no longer puts credentials in a zip it calls sanitized** (LDM-#1974). The bundle is meant to be attached to support tickets and GitHub issues. It contained your global config (`ngrok_authtoken` and any stored API key), every project's metadata (`admin_password`, `db_password`) and the tunnel token. Two of those went through a redaction step that **does nothing to these files** -- it looks for `KEY=value` and they are JSON -- and the tunnel token was copied in whole with no redaction attempted at all. Values are now masked by key name, including inside nested structures, and the tunnel token is recorded as present rather than included. **If you generated a bundle with an earlier version and shared it, treat what it contained as disclosed.**

- **`ldm info` and the dashboard reported the wrong address for a client extension** (LDM-#1981, shipped in pre.5 and noted here for completeness). Both appended a port belonging to something else, so the URL LDM told you to visit reached Liferay and answered 404.

### Added

- **`ldm system doctor` now says whether this filesystem actually honours the permissions LDM sets** (LDM-#1946). FAT32 and exFAT accept a permission change, report success, and silently discard it -- and the mode they synthesise is the **most** restrictive one, so a container is locked out of the whole tree rather than being let in. Docker Desktop hides this on macOS and Windows; on native Linux with an external drive it fails hard while every diagnostic claims the permissions were fixed. The check measures rather than guessing from the filesystem's name, which also catches a POSIX volume with macOS's "Ignore ownership on this volume" set. Where modes are not honoured there is no setting that adapts -- the remedy is to move the project or remount the volume, and the check says so.

- **`ldm system doctor` now reports which Traefik routers the proxy actually loaded** (LDM-#1989). LDM writes the routing rules for every client extension and had no way to tell you whether the proxy picked them up. A rule that did not load returns a plain 404, which is indistinguishable from a wrong hostname, an extension that was never a container, a missing hosts entry, or a proxy fault -- five causes, one symptom, and nothing to separate them. Diagnosing one such 404 with an external team took several days. The check also reports the entrypoints each router is bound to, which is the one thing the container's own configuration cannot tell you.

- **A client extension whose two names differ now says which is which** (LDM-#1984). Its subdomain comes from the `id` in `LCP.json`; its config directory is named from `projectName`. By convention the first drops the hyphens the second keeps, so the two look nearly identical, and requesting the wrong one gets a 404 with nothing to indicate why. LDM now prints both, and which of them is a hostname, whenever they differ.

### Changed

- **A flaky test no longer fails for reasons unrelated to what it tests** (LDM-#1979). Its mocked clock advanced on every reading rather than once per attempt, so the result depended on how many times the code under test happened to look at the clock. It failed on one Python version while three others passed in the same run.

## [v2.26.0-pre.5] - 2026-09-26

### Fixed

- **Two client extensions in one project no longer fight over the same host port** (LDM-#1987, LDM-#1969). The root cause, after three fixes that did not reach it.
  LDM allocates a distinct host port per client extension and records it correctly. **The composer never received it.** The routine that scans extensions reads its own copy of the project metadata, assigns the ports into *that*, and saves it; the compose builder is holding a different copy, which never gains those entries -- and the run pipeline rewrites its copy over the top before the compose is generated, so they are not on disk to be re-read either. Every extension therefore fell back to the same default of 8080, two of them published `0.0.0.0:8080:8080`, and the second container could not start: `port is already allocated`.
  The allocated port is now carried on the extension itself rather than passed between two copies of a shared dictionary, so it cannot be lost that way again.
  This is why the earlier attempts missed. v2.26.0-pre.3 deduplicated the allocation -- correcting a value nothing read. It then removed the host port entirely, which silenced the collision but left a client extension unreachable in a project without SSL, where no proxy exists to route it. v2.26.0-pre.4 restored the port and removed a rewrite that had been mapping everything to a fixed `28080`; that rewrite had been hiding the defect, because a constant needs no saved state and a project with one extension always worked.

- **`ldm info` and the dashboard reported the wrong address for a client extension** (LDM-#1981). Both appended the wrong port -- `ldm info` used Liferay's, and the dashboard a hardcoded 8080 -- so the URL LDM told you to visit reached **Liferay**, which answered 404. Both now report the extension's own port. This is the address a user is most likely to follow, and a wrong one costs exactly the debugging these commands exist to save.

### Changed

- **The verification suite now checks the generated compose for duplicate host ports** (LDM-#1987). Nothing had ever read the port mappings: the only sign of a clash was a container failing to start, minutes later and in a different phase, looking like a Docker fault rather than a configuration one. The suite now fails at generation time and names both services. Its absence is the single clearest reason the defect above survived four passes.

## [v2.26.0-pre.4] - 2026-09-26

### Fixed

- **A client extension is reachable again in a project without SSL** (LDM-#1985, LDM-#1969). Two corrections to one block, and the net change is four deleted lines.
  **The collision was the rewrite, not the allocation.** LDM published a client extension's host port through a fixed mapping -- anything landing on 8080 became `28080`, and 80/443 gained 10000. `28080` is a *constant*, so it was never a per-project answer: the first extension in every project that resolved to 8080 claimed it, and at most one client extension on the whole host could bind it. Two projects with one extension each both published `0.0.0.0:28080`, measured. The per-project deduplication added in v2.26.0-pre.3 could not prevent this, because it runs upstream and the rewrite discarded its answer. The mapping is gone; the allocated port is published verbatim, so two extensions get 8080 and 8081 and keep them.
  **And removing the port removed the only way in.** v2.26.0-pre.3 deleted the mapping entirely, on the reasoning that an extension is reached through Traefik on its own subdomain. That holds only where a proxy exists, and one is provisioned **only for an SSL project** -- so a non-SSL project's extension carried routing labels with nothing running to read them, and no published port either. It could not be reached from the host at all. The port is published again, and only when SSL is off: that condition is exactly "no proxy will front this", so the mapping appears where it is the only working address and SSL projects continue to publish nothing and use the subdomain.
  **The OAuth URL written into the extension's own artifact is correct again.** It names the allocated port, which was wrong while the rewrite existed -- `:8080` written for a container published on 28080 -- and is accurate now the rewrite is gone.

### Changed

- **The client-extension boundary checks run on pull requests, not only after a release tag** (LDM-#1975). `verify_e2e_refactor.sh` is the only suite that observes LDM's edges with Liferay and Docker, and it ran solely on tag pushes -- so every client-extension regression this cycle was found *after* a version number had been spent. A path-filtered slice now runs on any pull request touching the compose builder, the workspace scanners or the pipelines: about five and a half minutes against the full suite's twenty-two, because the boundary assertions themselves take under a minute and the rest is booting a portal. A partial run says so in its own output and is never recorded as a full verification.

- **The PowerShell suite checks custom services again** (LDM-#1982). An edit in v2.26.0-pre.3 removed that check from `verify_e2e_refactor.ps1` while leaving its error message behind, so a different check ran under its name. Windows verification only; the Linux script, which is what CI runs, was unaffected.

## [v2.26.0-pre.3] - 2026-09-25

### Fixed

- **A client extension can finally read the config tree Liferay writes** (LDM-#1944). This is the release that closes the bug an external team reported, and the cause was not the one it looked like. **A bind mount resolves its source inode once, at container-create time.** LDM mounted each config tree at its own leaf -- `routes/default/<projectName>` -- and Liferay deletes and recreates that directory after the mount exists. The container kept the orphaned inode and read an empty directory for the rest of its life, while the live one was populated beside it. Measured on the reporting deployment: the extension held inode `2013444` while the host directory was `2013445`, holding 38 files Liferay had written without error. The decisive evidence was the control in the same capture -- `routes/default/dxp/`, mounted into the *same container at the same moment*, reading correctly, because Liferay does not recreate that one.
  There is now **one** mount, at `routes/default`, with both trees addressed as subdirectories through the variables the extension already reads: `LIFERAY_ROUTES_DXP=/etc/liferay/lxc/routes/dxp` and `LIFERAY_ROUTES_CLIENT_EXTENSION=/etc/liferay/lxc/routes/<projectName>`. The leaf is then resolved **inside** the container on every read, so it follows whatever the live directory is. This is why the Liferay container never had this bug: it has always mounted above the level that gets replaced.
  **Two consequences worth knowing.** LDM now *overrides* the routes paths an extension declares in its own `LCP.json`, which reverses the behaviour introduced in v2.26.0-pre.1 -- LDM owns the mount layout and the extension cannot know it, so honouring the declaration would point it at a path nothing is mounted at. And every client extension in a project can now read every other extension's OAuth2 credentials, and the DXP tree. That isolation is **deliberately traded**: LDM is for demos, testbeds and experimentation, not production. Narrowing the mount to restore it would reintroduce this bug.
  Verified end to end on native Linux against a running Liferay, which is what LDM-#1944 was held open for.

- **BEHAVIOUR CHANGE: client extensions no longer publish a host port** (LDM-#1973, LDM-#1969). A client extension is reached through Traefik, by subdomain -- `<ext-id>.<host_name>` -- which resolves over the Docker network to the port its `LCP.json` declares. The host port mapping was never on that access path, and SSL projects had never had one at all. It was also actively harmful: the published port was computed by a rewrite (`8080` became `28080`, `80`/`443` gained 10000) applied **downstream** of the per-project uniqueness resolution and never deduplicated itself, so two extensions could be assigned distinct ports and still collide -- `Bind for 0.0.0.0:28080 failed: port is already allocated`. Fixing the allocation in isolation did not help, because the exclusion set is computed before the rewrite.
  Worse, the relocation was silent, and something downstream believed it: the OAuth URL written **into the extension's own configuration, inside the deployed artifact**, used the pre-rewrite number, so it pointed at nothing or at a different extension's container. That URL is now the subdomain with no port, matching what SSL has always emitted. **If you were reaching an extension on a published host port, use its subdomain instead** -- `ldm fix-hosts` adds the entry.

- **`ldm config` no longer prints stored credentials** (LDM-#1970). It printed every stored value verbatim, which put a live API key and an auth token into a user's terminal and therefore into that session's scrollback and any capture of it. Values are now masked by **key name**, because neither redaction point could work: the listing prints `key = value` with spaces while `UI.redact` requires `KEY=value`, and `ldm config <key>` prints the value alone with no key beside it for anything downstream to key on. Asking for a credential by name now **refuses and exits non-zero** rather than printing nothing, so `TOKEN=$(ldm config gemini_api_key)` fails at that line instead of binding an empty string. `--reveal` is the opt-in. If you have run `ldm config` in a shared or recorded session, rotate what it printed.

- **Fatal errors now show you the fix** (LDM-#1971). Five failure paths put the error at one verbosity tier and the remedy at a lower one, so the remedy printed nothing unless `--info` or `--verbose` was already set -- and re-running to recover it was impossible, because the process had exited. The `sudo` guard runs on **every** invocation, so this was the first thing a new Linux user met: a refusal, with `sudo usermod -aG docker $USER` suppressed. The Colima path printed the literal words "To fix this, run:" followed by nothing at all.

- **`scripts/setup_pre_commit.sh` installs the git hook** (LDM-#1950). It tested for `pre-commit` anywhere on `PATH`, so a global install satisfied the check while the project venv had none, and the hook installation was nested inside that same test -- meaning it never ran once dependencies were present, which is exactly when it is needed. `.git/hooks/pre-commit` carries an absolute interpreter path and is shared by every worktree, so a deleted checkout left the hook pointing at a missing interpreter and commits stopped being gated with nothing reporting it. Contributors should re-run the script.

## [v2.26.0-pre.2] - 2026-09-25

### Fixed

- **LDM mounted a routes directory Liferay never writes to** (LDM-#1944). Liferay names the per-extension config tree from the extension's `projectName`, taken from the `ext.lxc.liferay.com/projectName` ConfigMap label; LDM derived it from the `id` in `LCP.json`. Those are different strings for essentially every extension -- the id drops the hyphens the directory keeps, and all 16 samples in `ldm-cx-samples` differ. Traced through Liferay's own `BaseConfigurationFactory` and `RoutesPortalK8sConfigMapModifier` rather than inferred. **It did not fail loudly**, which is why it survived four diagnoses: the scaffold creates whatever the compose declares, so the extension read a real, empty, *readable* directory while Liferay filled a different one beside it.

- **A client extension with no `LCP.json` id is refused, not silently dropped** (LDM-#1962). Such an artifact previously crashed compose generation: `ldm run` exited **0** having written no `docker-compose.yml` at all, and every client extension in the project vanished without a word. Every real client extension carries an `LCP.json` beside its `client-extension.yaml`, so this shape is not a supported one -- LDM now refuses it explicitly and moves the zip into a `rejected/` directory rather than deploying something it cannot identify. A site initializer is exempt, matching the existing `is_service` rule.

- **The pre-boot scaffold is re-wired** (LDM-#1917). `migrate_layout` creates every essential directory before the stack starts, specifically to deny Docker the chance to create a bind-mount source itself as an empty root-owned directory. It had been silently unwired by a refactor months earlier, which is why `marketplace` had no creator at all.

### Changed

- **Liferay runs with `UMASK=0022`** (LDM-#1944, LDM-#1946). `catalina.sh` defaults Tomcat's umask to `0027` unless the variable is already set -- `750` on directories, `640` on files -- so every config tree Liferay published was readable only by uid 1000, while a client extension runs as whatever uid its own image declares. Confirmed against the reporting deployment's logs: `java.io.FileNotFoundException` from `RoutesPortalK8sConfigMapModifier` on three occasions before this change, and none after.

- **Service-targeted variables are filtered on the name the container receives** (LDM-#1954). The blacklist was tested against the host spelling, which carries a service prefix the container never sees, so any pattern anchored at the start of the name never matched -- `SERVICEID_LIFERAY_ROUTES_CLIENT_EXTENSION` sailed past a `LIFERAY_ROUTES_*` rule and arrived as `LIFERAY_ROUTES_CLIENT_EXTENSION`, repointing a tree LDM itself mounts.

- **The WSL certificate path in the troubleshooting guide is correct, and asserted** (LDM-#1958).

## [v2.26.0-pre.1] - 2026-09-23

### Added

- **The verification suite can now see things it never could** (LDM-#1952, LDM-#1955, LDM-#1966). Several of its checks passed without being able to fail: the routes pairing compared two names that were the same string, the filesystem probe never ran at all because `stat -f` is BSD's format flag but GNU's `--file-system`, and the client-extension fixture had never been shaped like a real extension -- no `LCP.json`, no OAuth application, nothing at `/opt/liferay/routes` to shadow. Each of those gaps had been hiding a live defect, including the one an external team reported as LDM-#1911. The suite now observes **both sides** of the routes boundary in one run -- the directory Liferay publishes against the one LDM mounts -- asserts the modes that actually land on disk, and announces a check it could not evaluate rather than reporting it as a pass. Every product fix in this release was found this way rather than by reading code.
- **Client extensions receive their own config tree** (LDM-#1928). A client extension declares **two** config trees in its `LCP.json` and reads both -- `LIFERAY_ROUTES_DXP` and `LIFERAY_ROUTES_CLIENT_EXTENSION`. LDM forwarded the second variable straight out of the extension's own `LCP.json` and **mounted nothing at it**, so every extension was pointed at a path containing nothing. That tree, `routes/default/<ext-id>`, is where Liferay publishes per-extension config -- including the OAuth2 credentials it generates when it registers the extension's application, which `lxcConfig.oauthApplication(erc)` resolves from there. Only the DXP half had ever been mounted. The container-side targets are **derived** from the extension's own declaration rather than assumed, so a non-standard path is honoured and the constants are only a fallback.
  **The credential path is fixed, but not yet observed end to end.** Liferay names that directory from the extension's `projectName`, while LDM derived it from the `id` in `LCP.json` -- different strings for essentially every extension, since the id drops the hyphens the directory keeps (`ecopulseheadlessauth` against `ecopulse-headless-auth`; 16 of 16 samples differ). LDM mounted a directory Liferay never wrote to, and because the scaffold creates whatever the compose declares, the extension read a real, empty, *readable* directory rather than hitting an error. That is corrected (LDM-#1944): the mount now follows `projectName`, traced through Liferay's own `BaseConfigurationFactory` and `RoutesPortalK8sConfigMapModifier`. It has been verified against Liferay's source and LDM's generated compose, **not** against a running extension reading its credentials, so LDM-#1944 remains open pending that.
- **Custom services join the shared config space** (LDM-#1928). A `custom_containers` service now receives the routes subtree, the `LIFERAY_LXC_DXP_MAIN_DOMAIN`/`_DOMAINS` variables and `extra_hosts`, the same as a client extension. It previously received none of them, so it could neither read anything Liferay published nor resolve the project host back to the Docker host. Everything LDM adds is **additive**: a volume, variable or `depends_on` declared by the user always wins, because a custom container is an arbitrary third-party image and mounting over its own files is exactly LDM-#1911 done to an image LDM knows nothing about.
- **The routes tree is scaffolded before it is mounted** (LDM-#1928). Docker creates a missing bind-mount source itself, as an empty root-owned directory. Subtrees are now created from the compose that was just generated, so a mount and its host directory cannot drift apart. Skipped for remote targets deliberately -- creating a remote node's directories on the local machine would be worse than not creating them -- and recorded as an open question in `docs/explanation/remote-node-architecture.md` rather than left silent.
- **E2E and architecture coverage for all of the above** (LDM-#1927, LDM-#1934, LDM-#1935). The verification suite now builds the client-extension image and **runs** it, asserting the extension's own code at `/opt/liferay/routes` survives LDM's mounts -- the previous fixture was `FROM alpine`, so nothing could be shadowed and the check would have passed against the very mount that broke a live container. It also asserts both config trees, the `service_healthy` gate specifically, the scaffolded directories and the custom-service case, which was never exercised at all. The mechanism itself is now recorded in `.agents/skills/ldm-architecture/SKILL.md`, with a test that fails if the code and that document disagree.
- **A Docker host that runs out of disk names the remedy** (LDM-#1906). A failure caused by a full Docker host now points at `ldm system prune --images` instead of surfacing the raw error, which read as a corrupt download or a broken image.

### Changed

- **Liferay runs with `UMASK=0022`** (LDM-#1944). Liferay runs under Tomcat, and `catalina.sh` sets `UMASK="0027"` unless the variable is already present -- `750` on directories and `640` on files. Every config tree Liferay published was therefore readable only by uid 1000, while a client extension runs as whatever uid its own image declares. LDM now sets `UMASK=0022` on the Liferay service, so those trees are `755`/`644`. This is **tighter than the previous behaviour, not looser**: `routes` is already reclaimed at `chmod 777` before boot, so the contents were world-readable on the host either way. Note this is a hardening in its own right and **not** the fix for LDM-#1944 -- the extension was never being refused.

- **BEHAVIOUR CHANGE: client-extension and custom-service containers wait for Liferay to be serving** (LDM-#1928). They now declare `depends_on: {liferay: {condition: service_healthy}}`, resolved against the `liferay/dxp` image's **own** `HEALTHCHECK`, which curls `/c/portal/layout` -- so "serving pages", not merely "process started". They previously started concurrently with a boot that takes minutes and read an empty config tree. **Your extension container will appear later than before.** Deploying the extension's artifact is unchanged and still happens immediately, before Liferay is ready -- that ordering is load-bearing, because the artifact is what causes Liferay to register the extension and create its OAuth profile in the first place.
- **Credential-shaped variables are withheld from containers on every route** (LDM-#1910). Where a variable is genuinely needed, an explicit `!` negation re-admits it and the decision is announced rather than silent.
- **`ldm system upgrade` labels the installed version, not the search channel** (LDM-#1912). A stable release was reported as a pre-release when discovered via `--beta`.

### Removed

- **The ROI claim, and `ldm system roi`** (LDM-#1924). `LDM first-boot seeding saved you 14m 0s of manual work!` was a hardcoded constant passed to a function that formats whatever integer it is handed -- `UI.format_duration(840)` is exactly `14m 0s`, which is why the figure was suspiciously round. It was printed identically whether seeding took twenty seconds from a warm cache or ten minutes from a fresh ~1GB download, while the real elapsed time was measured and discarded. No derivation for the number exists anywhere in the repository's history. Removed outright rather than reworded, following the same decision already taken for the database-restore claim -- which had left `ldm system roi` advertising a contributor whose call site had not existed for months. The `--reset` flag goes with it.

### Fixed

- **Client-extension containers could not use the config-tree mechanism at all** (LDM-#1911). The metadata mount landed on `/opt/liferay/routes`, which is correct for the Liferay container but is the **application's own route handlers** in an extension built on `liferay/node-runner` (`COPY . /opt/liferay`) -- 16 `.cjs` handlers sat there on the deployment that reported it. Mounting over it shadows the app and the container will not start. Reported by an external team consuming LDM, not caught here.
- **Seven behaviours lost in the `stack.py` to `composer.py` refactor** (LDM-#1918), restored with tests that assert *why* each value must be what it is, plus a mechanical guard that fails when a parsed field has no consumer.
- **Service-targeted host environment never reached a client-extension container** (LDM-#1903). The code implementing it worked, but nothing ever called it with a `target_id`, so the branch was unreachable and an extension received only what its own `LCP.json` declared.
- **Two unreachable gating parameters** in `UI.patch` and the disk-space helper (LDM-#1905).
- **Verification reports record which environment produced them** (LDM-#1907, LDM-#1909). A CI container and a developer's workstation reporting the same distro shared one compatibility-matrix row, so whichever synced second silently replaced the first -- a Fedora 44 workstation row at Docker 29.8.1 was destroyed that way and replaced by CI's 28.0.4, removing the only evidence LDM had been exercised on the newer engine. PowerShell 5.1 and 7 on one host collided the same way. Reports now declare a `Run Context:`, and the PowerShell half supplies its own edition, which the CLI cannot see for itself.

## [v2.25.0] - 2026-09-22

### Added

- **`ldm config revert [project]`** (LDM-#1854) returns an existing project's LDM-controlled configuration to the resolved defaults. `ldm run` freezes settings into a project's `meta`, which then overrides the cascade for that project forever, and there was no way to clear them. Five keys are **refused by default**, because the value is not the whole of the decision -- each has already had an effect outside LDM that changing the value back does not reverse: `host_name` is written into Liferay's virtualhost table; `db_type` and `database_mode` point at data living in that engine's volume and container; `search_mode` at indices; `tag` at a database already upgraded, and Liferay does not support downgrades. The refusal prints the reason for each rather than merely saying no. `--force-key <key>` reverts one, `--force` reverts all, and both say plainly that LDM changes the setting only -- it does not migrate data, move containers or rewrite virtualhosts. Scope is deliberately narrow: container names, the project UUID, credentials and run history are not configuration and are untouched. Reverting **writes** the value rather than deleting the key, because `port`, `host_name` and `db_type` are read from `meta` by direct indexing in 5, 6 and 3 places and a missing key would raise `KeyError` rather than fall back; the original value's type is preserved, since a real project carries `"port": 8080` as an int while the convention table stores `'8080'` as a string.
- **`ldm config defaults --reset-all`** (LDM-#1853) returns every customised cascading default to convention in one command, instead of removing 23 keys one at a time or hand-editing `~/.ldmrc`. `--global` targets `/etc/ldmrc`, `-y` skips the confirmation, and exit `5` reports an idempotent no-op -- nothing failed and nothing needed to change. Only keys the defaults system owns are touched: `ldm config set` writes other keys into the root of the same file and clearing the whole file would silently discard them. It applies to **new projects only**, and says so, pointing at `ldm config revert` for one that already exists.
- **E2E coverage for the containers-removed-volumes-intact scenario** (LDM-#1873), in both script halves. It boots a project, writes a marker into its data volume, removes the containers with `docker rm -f`, then asserts `ldm list` reports `Not Created`, `ldm start` refuses naming `ldm run`, and `ldm run` recreates from the surviving volume with the marker intact -- so the no-data-loss claim is proven rather than inferred from the absence of a crash. Verified by four real Docker runs: both halves pass against correct code and both fail with the same message against a deliberately neutered build.
- **`ldm wait --probe-url <url>`** (LDM-#1891) names the readiness URL instead of deriving it from the target. LDM cannot infer the right target in every topology: with SSL on a remote node the certificate is issued for the project's host name while the derived URL dials the node's address, so the probe and the certificate disagree by construction -- for any SSL-enabled remote project, not only the one that reported it. Reaching the stack through an SSH tunnel makes it worse, because the address LDM can see is not the one the client uses. The supplied URL is used verbatim: no rewriting of scheme, host or port, on remote and local targets alike.
- **`ldm deploy <project> <file...>` works against a remote node** (LDM-#1894). It used to refuse outright: copying the artifact into the local project directory would have updated something the remote container never reads, silently, so failing loudly was the right guard -- but the capability behind it was missing, and the only guidance was `ldm run` for a full resync, which restarts the stack. That is a fair escape hatch for a developer and useless to a CI run that has already waited out a boot. **The command is the same whatever the target**: the node comes from the project's own `meta`, so a caller never names it, and the local end state does not depend on where the project runs -- the artifact is placed locally exactly as before, including expanding a client-extension zip for image builds, and a project on a node additionally has it shipped there. No container operation and no restart are involved, because `osgi/modules` and `osgi/client-extensions` are bind-mounts from the project directory: a file landing in the node's copy is immediately visible to the running container. The upload is staged and then moved, since Liferay *watches* those directories and a partially transferred artifact is a deploy of a truncated file. Ownership is settled through `docker --context <node> exec`, which removes the `chown` follow-ups callers were doing with bare `docker` -- and which, on a remote target, hit the caller's own daemon where the container does not exist.
- **`ldm wait` has end-to-end coverage for the first time** (LDM-#1893), in both script halves. It had none at all, despite owning the only HTTP probe in the codebase and having had its URL resolution changed twice (LDM-#1223, LDM-#1891) on the strength of unit tests alone. Two assertions: `ldm wait` succeeds against a ready project, and `--probe-url` pointed where nothing listens fails **naming that URL**. The second is deliberately arranged to fail closed -- had the override been ignored, the probe would have reached the real project and succeeded, and the assertion would have passed while proving nothing. Verified against a real booted Liferay in both directions, including with the override neutered.

### Changed

- **Nothing in the binary from LDM-#1886**, which aligned the `ruff` pre-commit `rev` with `requirements-dev.txt`. Three versions were in play -- `0.16.8` in CI, `0.16.1` in the local venv, `0.15.6` in the hook -- because Dependabot updates one and not the other. Nothing was failing; both versions present agreed on the tree. That was luck rather than design, and on a formatter the failure mode is a file that flips between what the hook writes and what a developer's own `ruff format` writes.
- Nothing else. `-pre.2` carries `-pre.1`'s change set plus LDM-#1891, so a `-pre.1` verification result remains meaningful for everything except the readiness probe.
- **Breaking, deliberately: a plain binary in `~/.ldm/bin` no longer resolves** (LDM-#1883). That location is outside the whitelist and LDM cannot vouch for what is in it. A symlink from there to the approved binary keeps working, and recovery for anything else is one line, which the refusal names: set `LDM_LFR_TUNNEL_BIN`, or move the binary. The test asserting *"existing `~/.ldm/bin` setups must not break"* was rewritten rather than deleted -- that guarantee was real and is being withdrawn on purpose.
- Verification runs are roughly 30 seconds longer on every platform, the cost of LDM-#1893's coverage. `ldm wait` is what CI pipelines block on and it was completely unguarded, so the trade was taken deliberately.

### Fixed

- **A remote node that was still booting was reported as stopped or re-addressed** (LDM-#1863). `sshd` accepts a TCP connection on port 22 seconds before it will authenticate, so an EC2 instance roughly 15 seconds into a cold boot is reachable and not yet usable -- and the first LDM command against it failed terminally. The caller had waited; their wait was the obvious one, polling until the port accepts, which proves connectivity rather than readiness. Reported from `liferay-ai-commerce-accelerator`. Two halves: each failure reason now carries its own advice, so refused credentials no longer suggests the IP has changed and a host-key failure names the `ssh-keygen -R` entry to purge; and a **transport** failure is retried while the node may still be coming up.
- **A project whose containers were removed reported `Stopped`** (LDM-#1870, LDM-#1872), which told the user it merely needed starting -- so they ran `ldm start`, which runs `docker compose start` and can only start containers that already exist, surfacing Docker's own wording about a service they never named. Both `ldm list` and `ldm status` now report `Not Created`, and `ldm start` refuses up front naming `ldm run`. The volumes survive, so `ldm run` recovers the project with no data loss. Found by a user on v2.24.0; it was never a regression, both code paths were byte-identical since v2.23.0.
- **LDM executed `lfr-tunnel` by a non-whitelisted path** (LDM-#1871). InfoSec whitelist the binary path itself, and LDM-#1576 stopped LDM *writing* to the legacy `~/.ldm/bin` location -- but not executing from it, and execution is what endpoint protection inspects. A legacy install that is a symlink to the approved binary was still invoked by the symlink's own path. Every candidate is now resolved to its real path before being probed or run, so existing setups keep working and the approved binary is launched as itself.
- **A missing `gh` was reported as an unreachable network, silently skipping three release-verification assertions** (LDM-#1869). `verify_published_release.py` handled a non-zero exit from `gh` but not the binary being absent, so it died with an uncaught `FileNotFoundError`, produced no JSON, and the test read that as "could not reach release" and skipped. The checker now reports a missing tool as a finding -- valid JSON, non-zero exit, because a checker that cannot run is a failure and not a no-op -- and the test distinguishes a genuine network skip from a checker that produced nothing at all. Observed directly: the skip count moved from 1 to 4 when `gh` was deleted from the machine, and back to 1 when it returned.
- **The compatibility sync published the verifying developer's username** (LDM-#1861). `anonymize_content` replaced `Path.home()`, which is the home of the machine *running* the sync -- and a report is almost never generated there, since Windows, WSL2 and Linux reports are collected from other machines and synced from one. Local reports were redacted and every foreign one kept its username: 90 of 159 archived reports, in a public repository. Redaction is now by pattern across `C:\Users\`, `/home/` and `/Users/`, with `/home/runner` kept deliberately because it is CI's generic home and records provenance. A guard refuses to write a report that still names someone, using a deliberately broader pattern than the substitution -- a guard sharing that pattern could never fire, which the first version did. This stops the next leak; it does not undo the last, since history retains every past occurrence.
- **The properties-override setup assertions disagreed across platforms** (LDM-#1860). Measured across four inputs, bash `grep -q` and PowerShell `-match` diverged on two: unescaped dots in a properties key are regex wildcards in both, and `-match` is case-insensitive by default, so Windows accepted a wrong-case key that bash rejected. Both halves now match literally and agree on all four.
- **LDM no longer executes an unapproved binary in order to read its version** (LDM-#1883). `_resolve_existing_binary` decided whether a candidate `lfr-tunnel` was usable by running it, so the first thing LDM did with a binary it had not installed and could not vouch for was launch it -- from a location its own comments call outside the EDR whitelist. The observed response removes the binary and the surrounding toolchain with it, the package manager included. LDM-#1871 made sure an approved binary is invoked by its approved path; this closes the prior question, and the hole it left, where a legacy symlink pointing somewhere arbitrary still ended in executing a non-whitelisted path.

## [v2.25.0-pre.3] - 2026-09-21

### Added

- **`ldm deploy <project> <file...>` works against a remote node** (LDM-#1894). It used to refuse outright: copying the artifact into the local project directory would have updated something the remote container never reads, silently, so failing loudly was the right guard -- but the capability behind it was missing, and the only guidance was `ldm run` for a full resync, which restarts the stack. That is a fair escape hatch for a developer and useless to a CI run that has already waited out a boot. **The command is the same whatever the target**: the node comes from the project's own `meta`, so a caller never names it, and the local end state does not depend on where the project runs -- the artifact is placed locally exactly as before, including expanding a client-extension zip for image builds, and a project on a node additionally has it shipped there. No container operation and no restart are involved, because `osgi/modules` and `osgi/client-extensions` are bind-mounts from the project directory: a file landing in the node's copy is immediately visible to the running container. The upload is staged and then moved, since Liferay *watches* those directories and a partially transferred artifact is a deploy of a truncated file. Ownership is settled through `docker --context <node> exec`, which removes the `chown` follow-ups callers were doing with bare `docker` -- and which, on a remote target, hit the caller's own daemon where the container does not exist.
- **`ldm wait` has end-to-end coverage for the first time** (LDM-#1893), in both script halves. It had none at all, despite owning the only HTTP probe in the codebase and having had its URL resolution changed twice (LDM-#1223, LDM-#1891) on the strength of unit tests alone. Two assertions: `ldm wait` succeeds against a ready project, and `--probe-url` pointed where nothing listens fails **naming that URL**. The second is deliberately arranged to fail closed -- had the override been ignored, the probe would have reached the real project and succeeded, and the assertion would have passed while proving nothing. Verified against a real booted Liferay in both directions, including with the override neutered.

### Fixed

- **LDM no longer executes an unapproved binary in order to read its version** (LDM-#1883). `_resolve_existing_binary` decided whether a candidate `lfr-tunnel` was usable by running it, so the first thing LDM did with a binary it had not installed and could not vouch for was launch it -- from a location its own comments call outside the EDR whitelist. The observed response removes the binary and the surrounding toolchain with it, the package manager included. LDM-#1871 made sure an approved binary is invoked by its approved path; this closes the prior question, and the hole it left, where a legacy symlink pointing somewhere arbitrary still ended in executing a non-whitelisted path.

### Changed

- **Breaking, deliberately: a plain binary in `~/.ldm/bin` no longer resolves** (LDM-#1883). That location is outside the whitelist and LDM cannot vouch for what is in it. A symlink from there to the approved binary keeps working, and recovery for anything else is one line, which the refusal names: set `LDM_LFR_TUNNEL_BIN`, or move the binary. The test asserting *"existing `~/.ldm/bin` setups must not break"* was rewritten rather than deleted -- that guarantee was real and is being withdrawn on purpose.
- Verification runs are roughly 30 seconds longer on every platform, the cost of LDM-#1893's coverage. `ldm wait` is what CI pipelines block on and it was completely unguarded, so the trade was taken deliberately.

## [v2.25.0-pre.2] - 2026-09-21

### Added

- **`ldm wait --probe-url <url>`** (LDM-#1891) names the readiness URL instead of deriving it from the target. LDM cannot infer the right target in every topology: with SSL on a remote node the certificate is issued for the project's host name while the derived URL dials the node's address, so the probe and the certificate disagree by construction -- for any SSL-enabled remote project, not only the one that reported it. Reaching the stack through an SSH tunnel makes it worse, because the address LDM can see is not the one the client uses. The supplied URL is used verbatim: no rewriting of scheme, host or port, on remote and local targets alike.

  **The default is unchanged**, and was deliberately not edited. LDM-#1223 made the probe follow the target node rather than dialling `127.0.0.1` on the client, and that remains correct; the existing derivation moved into a helper untouched, with the override as a branch around it. Verified by diffing the moved block against its predecessor -- 30 lines, byte-identical apart from the assignment becoming a return -- and pinned by tests asserting a remote node still probes its own address, a local target still probes by host name, and the scheme still follows the SSL decision.

  One part of the request was not implemented, and deliberately so: it asked that the switch apply equally to `ldm run`'s implicit wait. There is nothing there to override. The codebase contains exactly one HTTP probe, in `ldm wait`; `ldm run` watches container health and Liferay's own logs and issues no HTTP at all. Honouring the switch there would mean giving `ldm run` an HTTP probe it has never had, which changes its behaviour for everyone rather than adding an opt-in.

### Changed

- Nothing else. `-pre.2` carries `-pre.1`'s change set plus LDM-#1891, so a `-pre.1` verification result remains meaningful for everything except the readiness probe.

## [v2.25.0-pre.1] - 2026-09-21

### Added

- **`ldm config revert [project]`** (LDM-#1854) returns an existing project's LDM-controlled configuration to the resolved defaults. `ldm run` freezes settings into a project's `meta`, which then overrides the cascade for that project forever, and there was no way to clear them. Five keys are **refused by default**, because the value is not the whole of the decision -- each has already had an effect outside LDM that changing the value back does not reverse: `host_name` is written into Liferay's virtualhost table; `db_type` and `database_mode` point at data living in that engine's volume and container; `search_mode` at indices; `tag` at a database already upgraded, and Liferay does not support downgrades. The refusal prints the reason for each rather than merely saying no. `--force-key <key>` reverts one, `--force` reverts all, and both say plainly that LDM changes the setting only -- it does not migrate data, move containers or rewrite virtualhosts. Scope is deliberately narrow: container names, the project UUID, credentials and run history are not configuration and are untouched. Reverting **writes** the value rather than deleting the key, because `port`, `host_name` and `db_type` are read from `meta` by direct indexing in 5, 6 and 3 places and a missing key would raise `KeyError` rather than fall back; the original value's type is preserved, since a real project carries `"port": 8080` as an int while the convention table stores `'8080'` as a string.
- **`ldm config defaults --reset-all`** (LDM-#1853) returns every customised cascading default to convention in one command, instead of removing 23 keys one at a time or hand-editing `~/.ldmrc`. `--global` targets `/etc/ldmrc`, `-y` skips the confirmation, and exit `5` reports an idempotent no-op -- nothing failed and nothing needed to change. Only keys the defaults system owns are touched: `ldm config set` writes other keys into the root of the same file and clearing the whole file would silently discard them. It applies to **new projects only**, and says so, pointing at `ldm config revert` for one that already exists.
- **E2E coverage for the containers-removed-volumes-intact scenario** (LDM-#1873), in both script halves. It boots a project, writes a marker into its data volume, removes the containers with `docker rm -f`, then asserts `ldm list` reports `Not Created`, `ldm start` refuses naming `ldm run`, and `ldm run` recreates from the surviving volume with the marker intact -- so the no-data-loss claim is proven rather than inferred from the absence of a crash. Verified by four real Docker runs: both halves pass against correct code and both fail with the same message against a deliberately neutered build.

### Fixed

- **A remote node that was still booting was reported as stopped or re-addressed** (LDM-#1863). `sshd` accepts a TCP connection on port 22 seconds before it will authenticate, so an EC2 instance roughly 15 seconds into a cold boot is reachable and not yet usable -- and the first LDM command against it failed terminally. The caller had waited; their wait was the obvious one, polling until the port accepts, which proves connectivity rather than readiness. Reported from `liferay-ai-commerce-accelerator`. Two halves: each failure reason now carries its own advice, so refused credentials no longer suggests the IP has changed and a host-key failure names the `ssh-keygen -R` entry to purge; and a **transport** failure is retried while the node may still be coming up.
- **A project whose containers were removed reported `Stopped`** (LDM-#1870, LDM-#1872), which told the user it merely needed starting -- so they ran `ldm start`, which runs `docker compose start` and can only start containers that already exist, surfacing Docker's own wording about a service they never named. Both `ldm list` and `ldm status` now report `Not Created`, and `ldm start` refuses up front naming `ldm run`. The volumes survive, so `ldm run` recovers the project with no data loss. Found by a user on v2.24.0; it was never a regression, both code paths were byte-identical since v2.23.0.
- **LDM executed `lfr-tunnel` by a non-whitelisted path** (LDM-#1871). InfoSec whitelist the binary path itself, and LDM-#1576 stopped LDM *writing* to the legacy `~/.ldm/bin` location -- but not executing from it, and execution is what endpoint protection inspects. A legacy install that is a symlink to the approved binary was still invoked by the symlink's own path. Every candidate is now resolved to its real path before being probed or run, so existing setups keep working and the approved binary is launched as itself.
- **A missing `gh` was reported as an unreachable network, silently skipping three release-verification assertions** (LDM-#1869). `verify_published_release.py` handled a non-zero exit from `gh` but not the binary being absent, so it died with an uncaught `FileNotFoundError`, produced no JSON, and the test read that as "could not reach release" and skipped. The checker now reports a missing tool as a finding -- valid JSON, non-zero exit, because a checker that cannot run is a failure and not a no-op -- and the test distinguishes a genuine network skip from a checker that produced nothing at all. Observed directly: the skip count moved from 1 to 4 when `gh` was deleted from the machine, and back to 1 when it returned.
- **The compatibility sync published the verifying developer's username** (LDM-#1861). `anonymize_content` replaced `Path.home()`, which is the home of the machine *running* the sync -- and a report is almost never generated there, since Windows, WSL2 and Linux reports are collected from other machines and synced from one. Local reports were redacted and every foreign one kept its username: 90 of 159 archived reports, in a public repository. Redaction is now by pattern across `C:\Users\`, `/home/` and `/Users/`, with `/home/runner` kept deliberately because it is CI's generic home and records provenance. A guard refuses to write a report that still names someone, using a deliberately broader pattern than the substitution -- a guard sharing that pattern could never fire, which the first version did. This stops the next leak; it does not undo the last, since history retains every past occurrence.
- **The properties-override setup assertions disagreed across platforms** (LDM-#1860). Measured across four inputs, bash `grep -q` and PowerShell `-match` diverged on two: unescaped dots in a properties key are regex wildcards in both, and `-match` is case-insensitive by default, so Windows accepted a wrong-case key that bash rejected. Both halves now match literally and agree on all four.

### Changed

- **Nothing in the binary from LDM-#1886**, which aligned the `ruff` pre-commit `rev` with `requirements-dev.txt`. Three versions were in play -- `0.16.8` in CI, `0.16.1` in the local venv, `0.15.6` in the hook -- because Dependabot updates one and not the other. Nothing was failing; both versions present agreed on the tree. That was luck rather than design, and on a formatter the failure mode is a file that flips between what the hook writes and what a developer's own `ruff format` writes.

## [v2.24.0] - 2026-09-20

### Added

- **`ldm run --container <name>`** (LDM-#1836) names a project's containers explicitly instead of deriving the name from its directory. The flag had been accepted and read by nothing since it was added. The value is sanitised on the way in, which is the substance of the change: the compose builder sanitises before stamping ownership labels while `prune` matches the stored value raw, so an unsanitised value would be labelled one way and matched another -- and `prune` would offer a **live** project's containers as orphans. Refused on a project that already exists, where changing it would rename every container and orphan its volumes; passing the same name again is accepted.
- **The man page is under the documentation review gate** (LDM-#1833). Its `.TH` date is rewritten on every version bump, so it advertised a current date purely because a release ran -- the last real content change was four stamp-only commits earlier. A freshness signal that lies is worse than none. It now carries a roff-comment review stamp that a bump deliberately does not touch, and `check_docs_review.py` holds it to the same 180-day limit as every Markdown document.

### Changed

- **The CLI `--help` text is corrected and completed** (LDM-#1834). `--quiet` claimed to "suppress all standard output" while it gates only informational output -- warnings and errors still print -- and that wrong copy was the only description a user could reach. Whole namespaces rendered as a bare list of choices with no descriptions: `cloud` 0 of 7 subcommands described, `infra` 1 of 7, `config` 7 of 14, `system` 9 of 15, including `completion` and `man`, the two commands the documentation tells users to run. Verified text-only by fingerprinting all 3,546 parser actions before and after: byte-identical.
- **The documentation site renders what it was written to render** (LDM-#1814). 57 GitHub-style alerts were emitted as plain blockquotes with `[!IMPORTANT]` visible in the prose -- disproportionately the warnings -- and all three architecture diagrams rendered as code blocks, because `mkdocs.yml` declared no `markdown_extensions` at all. Every section now has a landing page, Troubleshooting is reachable from the top level rather than filed under project governance, and four documents that contradicted `ldm_core/defaults.py` about LDM's own defaults are corrected.
- Nothing that ships in the binary. `-pre.2` carries the same `ldm_core` code as `-pre.1` apart from the version stamp; only the verification scripts and one test file changed, so a `-pre.1` verification result remains meaningful for everything the suite reached before it stopped.
- Nothing that ships in the binary. `-pre.3` carries the same `ldm_core` code as `-pre.2` and `-pre.1` apart from the version stamp; only the two verification scripts changed. This is the third pre-release in the cycle burnt by a defect in the verification suite rather than in the product, and all three share one shape: an assertion that had never been exercised against the conditions it would actually meet.

### Fixed

- **`--force` was permanently ON for 54 commands** (LDM-#1835). `-f/--force` is declared once on a shared parent parser, and argparse's `parents=` copies action *references*, so every subparser held the same object. A `conflict_handler="resolve"` child that redeclared `-f` or `--force` emptied its `option_strings` -- and argparse treats an action with no option strings as a **positional**, which with `nargs=0` always matches and fires. Measured on the real runtime path: `ldm run demo`, `ldm status` and `ldm down demo` all set `force=True` with no flag passed. Every guard reading `args.force` was disabled -- the non-interactive downgrade abort, the verification-failure abort, critical-change warnings, and the check on operating in a git repo with no LDM metadata. Each fires only on an unusual path, so the bypass was invisible until the moment a guard should have stopped something. Worse: with `--force` not a valid option string, argparse fell back to prefix matching and resolved `ldm system upgrade --force` to `--force-downgrade`, performing a forced downgrade. Verified by differential test against v2.23.0 -- 33 invocations, 27 differ, 26 of them `force: True -> False`.
- **`ldm db stop` reported a successful stop as a failure** (LDM-#1805). `docker stop` is synchronous and succeeds, but `docker ps` can still list the container for a moment afterwards, and the LDM-#1547 guard read that back with no tolerance for the gap. It cost at least seven CI failures across distros *and* workflows, every one passing on a re-run with no code change. The readback is now a bounded poll: a correct stop pays one `docker ps`, and only a stop that never settles pays the ceiling -- which was already a failure path, so the guard keeps its teeth and still exits 3.
- **`ldm guide` printed a precedence hierarchy that was wrong on every level, and recommended a command LDM refuses** (LDM-#1824). It named `.ldm/config.json`, which is not a cascade level anywhere in the codebase, omitted the project `meta` file entirely, and told the user to run `ldm config set database_mode` -- which `handlers/config.py` rejects for any cascading default. It is step 1 of the front-door tutorial, so it was the first thing a new user saw. It now prints the five levels the resolver implements, CLI down to convention, and recommends `ldm defaults`.
- **Three docs links printed on failure paths were 404s** (LDM-#1825). `ldm doctor` (twice) and the sudo/root failure path pointed at `docs/INSTALLATION.md`, renamed long ago. A user already having a bad time was handed a dead link.
- **The man page documented a value the parser rejects and a no-op as functional** (LDM-#1833). `--jvm-tiered-stop-at-level` was documented taking a `LEVEL` with `1` recommended, while the parser accepts only `true`/`false`; `--no-jvm-verify` was described as skipping a start-up check that does not exist. `ldm db query`'s synopsis could not be typed, and `import` documented a path that has hard-errored since v2.15.16.
- **The verification suite could not complete against `-pre.1`** (LDM-#1855). Two assertions added in the previous pre-release were defective, and both were found by running the real published artefact rather than by CI -- one needs Windows, the other needs a terminal.
- **Three tests failed for any developer who had run the verification suite** (LDM-#1856). Running it installs `lfr-tunnel` and exports `LDM_LFR_TUNNEL_BIN`; `_resolve_existing_binary` checks environment variables before the global config and before `shutil.which`, and three tests exercising those later steps never cleared the first one. The result was that `scripts/agent_push.sh` refused every push on that machine, failing on tests unrelated to the change being pushed. The rule this breaks was already written down -- a test must not depend on the developer's real state -- but the environment was not on the list of hazards beside `~/.ldm`, `~/.ldmrc` and Docker contexts, and it is invisible in CI where the variable is never set.
- **A passing configuration reset was reported as broken, whenever the run's random port happened to contain the digits `123`** (LDM-#1858). The Properties Override Reset assertion paired an anchored positive with an *unanchored* negative -- a bare `grep -q "123"` across the whole of `portal-ext.properties`. The generated file carries `jdbc.default.url=jdbc:postgresql://<project>-db:5432/lportal`, and the project is named `ldm-smoke-test-<TEST_PORT>`, so the JDBC line matched on port 61233 and stopped a macOS verification run on `-pre.2` one check from the end. Three things made it look like a product defect and all three were misleading: `ldm config reset-properties` printed its own success immediately above the failure, Windows passed because its ports did not contain those digits, and the same platform had passed this check in the recorded v2.23.0 run. Confirmed not a regression -- `handlers/config.py` and `handlers/base.py` are untouched since v2.23.0 and the assertion was byte-identical. The properties cascade works; the check could not see it. Both greps are now fixed-string (`grep -qF`, `.Contains()`) and carry the full key, which also tightens the positive: the unescaped dots in `test.override.prop=456` were regex wildcards in both `grep` and PowerShell's `-match`. Verified in both directions in both halves -- a correct reset at port 61233 now passes, a reset that genuinely did not happen still fails.

## [v2.24.0-pre.3] - 2026-09-20

### Fixed

- **A passing configuration reset was reported as broken, whenever the run's random port happened to contain the digits `123`** (LDM-#1858). The Properties Override Reset assertion paired an anchored positive with an *unanchored* negative -- a bare `grep -q "123"` across the whole of `portal-ext.properties`. The generated file carries `jdbc.default.url=jdbc:postgresql://<project>-db:5432/lportal`, and the project is named `ldm-smoke-test-<TEST_PORT>`, so the JDBC line matched on port 61233 and stopped a macOS verification run on `-pre.2` one check from the end. Three things made it look like a product defect and all three were misleading: `ldm config reset-properties` printed its own success immediately above the failure, Windows passed because its ports did not contain those digits, and the same platform had passed this check in the recorded v2.23.0 run. Confirmed not a regression -- `handlers/config.py` and `handlers/base.py` are untouched since v2.23.0 and the assertion was byte-identical. The properties cascade works; the check could not see it. Both greps are now fixed-string (`grep -qF`, `.Contains()`) and carry the full key, which also tightens the positive: the unescaped dots in `test.override.prop=456` were regex wildcards in both `grep` and PowerShell's `-match`. Verified in both directions in both halves -- a correct reset at port 61233 now passes, a reset that genuinely did not happen still fails.

### Changed

- Nothing that ships in the binary. `-pre.3` carries the same `ldm_core` code as `-pre.2` and `-pre.1` apart from the version stamp; only the two verification scripts changed. This is the third pre-release in the cycle burnt by a defect in the verification suite rather than in the product, and all three share one shape: an assertion that had never been exercised against the conditions it would actually meet.

## [v2.24.0-pre.2] - 2026-09-20

### Fixed

- **The verification suite could not complete against `-pre.1`** (LDM-#1855). Two assertions added in the previous pre-release were defective, and both were found by running the real published artefact rather than by CI -- one needs Windows, the other needs a terminal.
  - The `--force` check reported a defect that was not there. It matched the *wrapped continuation* of `--jvm-tiered-stop-at-level`'s description -- indented 24 spaces and beginning with a capital `Force` -- rather than an actual positional entry. This was a **parity defect, not a Windows bug**: the bash half matched case-sensitively and passed, while PowerShell's `-match` is case-insensitive by default and failed, so the two halves returned opposite verdicts on identical, correct output. Both now anchor on argparse's exact two-space option indent, and the PowerShell half uses `-cmatch` so they cannot silently diverge again.
  - The `ldm guide` check hung on macOS. `ldm guide` resolves `non_interactive` as `args.non_interactive or not sys.stdin.isatty()`, so on a real terminal it enters an interactive menu loop and blocks. Measured under a pseudo-terminal the problem is worse than a hang: without `-y` the precedence block is not printed at all, so even where it does not block the assertion fails for the wrong reason. Both halves now pass `-y`.
- **Three tests failed for any developer who had run the verification suite** (LDM-#1856). Running it installs `lfr-tunnel` and exports `LDM_LFR_TUNNEL_BIN`; `_resolve_existing_binary` checks environment variables before the global config and before `shutil.which`, and three tests exercising those later steps never cleared the first one. The result was that `scripts/agent_push.sh` refused every push on that machine, failing on tests unrelated to the change being pushed. The rule this breaks was already written down -- a test must not depend on the developer's real state -- but the environment was not on the list of hazards beside `~/.ldm`, `~/.ldmrc` and Docker contexts, and it is invisible in CI where the variable is never set.

### Changed

- Nothing that ships in the binary. `-pre.2` carries the same `ldm_core` code as `-pre.1` apart from the version stamp; only the verification scripts and one test file changed, so a `-pre.1` verification result remains meaningful for everything the suite reached before it stopped.

## [v2.24.0-pre.1] - 2026-09-19

### Fixed

- **`--force` was permanently ON for 54 commands** (LDM-#1835). `-f/--force` is declared once on a shared parent parser, and argparse's `parents=` copies action *references*, so every subparser held the same object. A `conflict_handler="resolve"` child that redeclared `-f` or `--force` emptied its `option_strings` -- and argparse treats an action with no option strings as a **positional**, which with `nargs=0` always matches and fires. Measured on the real runtime path: `ldm run demo`, `ldm status` and `ldm down demo` all set `force=True` with no flag passed. Every guard reading `args.force` was disabled -- the non-interactive downgrade abort, the verification-failure abort, critical-change warnings, and the check on operating in a git repo with no LDM metadata. Each fires only on an unusual path, so the bypass was invisible until the moment a guard should have stopped something. Worse: with `--force` not a valid option string, argparse fell back to prefix matching and resolved `ldm system upgrade --force` to `--force-downgrade`, performing a forced downgrade. Verified by differential test against v2.23.0 -- 33 invocations, 27 differ, 26 of them `force: True -> False`.
- **`ldm db stop` reported a successful stop as a failure** (LDM-#1805). `docker stop` is synchronous and succeeds, but `docker ps` can still list the container for a moment afterwards, and the LDM-#1547 guard read that back with no tolerance for the gap. It cost at least seven CI failures across distros *and* workflows, every one passing on a re-run with no code change. The readback is now a bounded poll: a correct stop pays one `docker ps`, and only a stop that never settles pays the ceiling -- which was already a failure path, so the guard keeps its teeth and still exits 3.
- **`ldm guide` printed a precedence hierarchy that was wrong on every level, and recommended a command LDM refuses** (LDM-#1824). It named `.ldm/config.json`, which is not a cascade level anywhere in the codebase, omitted the project `meta` file entirely, and told the user to run `ldm config set database_mode` -- which `handlers/config.py` rejects for any cascading default. It is step 1 of the front-door tutorial, so it was the first thing a new user saw. It now prints the five levels the resolver implements, CLI down to convention, and recommends `ldm defaults`.
- **Three docs links printed on failure paths were 404s** (LDM-#1825). `ldm doctor` (twice) and the sudo/root failure path pointed at `docs/INSTALLATION.md`, renamed long ago. A user already having a bad time was handed a dead link.
- **The man page documented a value the parser rejects and a no-op as functional** (LDM-#1833). `--jvm-tiered-stop-at-level` was documented taking a `LEVEL` with `1` recommended, while the parser accepts only `true`/`false`; `--no-jvm-verify` was described as skipping a start-up check that does not exist. `ldm db query`'s synopsis could not be typed, and `import` documented a path that has hard-errored since v2.15.16.

### Added

- **`ldm run --container <name>`** (LDM-#1836) names a project's containers explicitly instead of deriving the name from its directory. The flag had been accepted and read by nothing since it was added. The value is sanitised on the way in, which is the substance of the change: the compose builder sanitises before stamping ownership labels while `prune` matches the stored value raw, so an unsanitised value would be labelled one way and matched another -- and `prune` would offer a **live** project's containers as orphans. Refused on a project that already exists, where changing it would rename every container and orphan its volumes; passing the same name again is accepted.
- **The man page is under the documentation review gate** (LDM-#1833). Its `.TH` date is rewritten on every version bump, so it advertised a current date purely because a release ran -- the last real content change was four stamp-only commits earlier. A freshness signal that lies is worse than none. It now carries a roff-comment review stamp that a bump deliberately does not touch, and `check_docs_review.py` holds it to the same 180-day limit as every Markdown document.

### Changed

- **The CLI `--help` text is corrected and completed** (LDM-#1834). `--quiet` claimed to "suppress all standard output" while it gates only informational output -- warnings and errors still print -- and that wrong copy was the only description a user could reach. Whole namespaces rendered as a bare list of choices with no descriptions: `cloud` 0 of 7 subcommands described, `infra` 1 of 7, `config` 7 of 14, `system` 9 of 15, including `completion` and `man`, the two commands the documentation tells users to run. Verified text-only by fingerprinting all 3,546 parser actions before and after: byte-identical.
- **The documentation site renders what it was written to render** (LDM-#1814). 57 GitHub-style alerts were emitted as plain blockquotes with `[!IMPORTANT]` visible in the prose -- disproportionately the warnings -- and all three architecture diagrams rendered as code blocks, because `mkdocs.yml` declared no `markdown_extensions` at all. Every section now has a landing page, Troubleshooting is reachable from the top level rather than filed under project governance, and four documents that contradicted `ldm_core/defaults.py` about LDM's own defaults are corrected.

## [v2.23.0] - 2026-09-19

### Added

- **`ldm target add --mac-address`**: pin the Liferay container to a node's NIC address so a MAC-bound licence activates. Measured on `node-a` with `liferay/dxp:2026.q3.0`: the container recreated identically except for the MAC took validation from "MAC address matching failed" to passed, and the portal from the DXP Activation page to the Sign In form. Without a pin the container takes a bridge address and the failure is silent -- healthy container, `License registered` in the log, and a portal that will not sign in. Configured per node and never inferred: a node shows `ens5` beside `docker0` and `br-*`, all plausible and one licensed (LDM-#1752).
- **The pin is verified, not assumed**: after start LDM reads the container's MAC back and refuses (exit 3) when it is not the configured one, naming both values and stating that a recreate is required. Writing `mac_address` into the compose file is a request -- a toolchain that ignores the form, a container created before the value changed, and a wrongly chosen interface all present identically, and one check covers all three (LDM-#1752).
- **The release contracts are checked *before* the tag exists** (LDM-#1758). `release.py` runs the CHANGELOG ratchet and the architectural-contract tests before creating a tag, and aborts saying the number is still available. Both tags burnt in the previous cycle — `v2.22.0-pre.4` and `v2.23.0-pre.1` — failed preconditions that already had fast tests; they simply were not run at the moment the decision was made. Tags are immutable, so the cost of finding out afterwards is a version number that can never be reclaimed.
- **The published release is verified, not just the build** (LDM-#1768). `scripts/verify_published_release.py --tag X` downloads a release and asserts what a *user* finds: every asset present, every checksum matching, and the manifest's claims true. Validated against real published history rather than fixtures — it reports 4 problems on `v2.22.0-pre.7`, 5 on `-pre.5`, and passes `v2.23.0-pre.2`. Four defects in the previous cycle were invisible to green CI and surfaced only by downloading the release.
- **The Promotion Delta Gate is a check, not a documented rule** (LDM-#1765). `--promote` diffs `ldm_core/` against the last `v*-pre.*` tag and refuses when stable would ship code no pre-release ever verified. `constants.py`, `resources/ldm.1` and `/tests/` are excluded — version stamps and files that do not ship. `--allow-promotion-delta` is the deliberate opt-out. Hit promoting `v2.22.0`, where four commits merged after the verification and shipped in stable.
- **`agent_push.sh` refuses to commit onto `master` or `release/*`** unless `LDM_ALLOW_PROTECTED_BRANCH=1` (LDM-#1764). Four branch mistakes were made in a single day.
- **A package pin now records a claim, not just a version** (LDM-#1791). `tag` in an `.ldmp` manifest, and `liferay.workspace.product` in a workspace, are facts about how a package was *built*, and every consumer reads them as statements about what it *supports*. Those are different, and nothing distinguished them — so a consumer deviating from the pin could not tell whether they were doing something the publisher had tested and rejected, something nobody had tried, or something fine. A package can now declare a **ceiling** ("tested above this and it failed"), which is enforced with an explicit, recorded override, because packages get fixed and a consumer may know more than the publisher did. Everything else defaults to **no claim**, announced visibly when the tag is resolved rather than left silent — a field defaulting to anything reassuring would recreate LDM-#1782, which is silence being read as success. Worth stating plainly, because the whole design follows from it: **there is no such thing as a stale pin.** A package legitimately pins an older line because a later one was tried and failed, or because nobody has had time to qualify one. The pin is the statement of what is known to work.
- **`ldm doctor` detects a MAC pin an older client dropped** (LDM-#1789). Compose runs client-side, so a node configured with a MAC gets no pin at all if the binary that rendered the compose file predates the feature — silently, and with the node's configuration looking correct throughout.
- **`ldm start --verify-mac` / `ldm restart --verify-mac`** (LDM-#1804): opts into checking the pinned MAC against the node's own interfaces. It is **off by default on these two commands** because that check is an SSH round trip, and it was measured turning a 2.9s restart into 4.3s -- 48%, unconditionally, on a hot command. That cost was never a considered trade: LDM-#1798 added the check and only its *failure* path was ever exercised, because a mismatch refuses before the cross-check runs, so the success path went unmeasured until it was timed against a real node. It remains **on by default for `ldm run`**, where 1.4s is noise against a multi-minute boot and the container is being created. Little is lost by the new default -- a wrong pin is already caught once at `ldm target add` (LDM-#1780), where a typo is cheapest to fix and costs one round trip rather than one per restart; `--verify-mac` covers the narrower case of a node whose interfaces changed after it was registered.
- **The E2E suite now asserts that the MAC pin's refusal actually fires** (LDM-#1808). That branch had **never executed in the feature's life**: LDM-#1798 established it was unreachable by any supported command, because `mac_address` is part of the compose service spec, so `ldm run` recreates the container whenever it changes and the two values always agree. Exit `3` was in the documented contract and in `-pre.4`'s CHANGELOG, and had never once fired. The suite now pins a MAC, boots, changes only the *configured* value, runs `ldm restart`, and requires exit `3` naming both addresses. It needs **no remote node and no licence**, and takes about 40 seconds: a target named anything other than `local` and pointed at `127.0.0.1` is checked (`configured_mac` skips only the reserved name) while compose drives the local daemon. Observed to FAIL against `v2.23.0-pre.5`, where `restart` performs no check and exits 0, before being committed.

### Fixed

- **`RELEASE_ANNOUNCEMENTS` carries the `v2.23` entry**, which is what `-pre.1` was spent on: `test_release_announcements_contract` fails the first cut of any new minor until that entry exists, and that path is reachable only through `--bump preminor`/`--premajor` -- `--bump beta` reuses a minor that already has one, so the contract had never fired since it was written (LDM-#1756).
- **`--mac-address` now reaches the handler.** The flag was declared and parsed, and then never passed on, so `cmd_target_add` stored `""`. `target add` reported success and `~/.ldmrc` carried the key with an empty value — a node configured with `-pre.2` has no pin at all. Found by the maintainer running the released binary; CI was green throughout, because both tests for the feature asserted the flag was *declared* and that the docs named it, and neither followed the value to storage. The regression test now drives `_build_command_map` and invokes the real lambda, rather than calling `cmd_target_add` with the arguments the dispatch was supposed to supply (LDM-#1759).
- **A wrong `--mac-address` was pinned faithfully and failed silently** (LDM-#1780). There are two ways the MAC pin fails and only one was guarded. `_verify_pinned_mac` compares the *container's* MAC against the *configured* one, so a typo satisfies it perfectly: LDM pins the wrong address, both values agree, the check passes, and Liferay then refuses the licence — leaving the operator with the original LDM-#1752 symptom (healthy container, `License registered` in the log, Activation page instead of Sign In) about twenty minutes after making the mistake. `target add` now reads the node's `/sys/class/net/*/address` over the SSH round trip LDM already makes and **warns** when the configured value matches none of them, naming each interface so the right one can be picked. It warns rather than refuses, because Liferay validates the container's MAC against the licence and does not care what the host's interfaces are — a licence bound to a MAC that is not a current NIC is legitimate, if unusual. A node that cannot be reached stays silent: unreachable is not wrong. Measured against a real node: a wrong MAC warns and names `docker0` and `ens5`, the host NIC is silent, `docker0` is silent (it *is* an interface), and upper case is silent (normalised). Reported by the AICA team from the `-pre.3` run, where it cost two CI runs.
- **An OOM kill was reported as a health-check timeout** (LDM-#1773). LDM printed *"Timed out waiting for Liferay to become healthy"* after eight minutes while `docker inspect` said `OOMKilled: true` and the log said `Killed  start_liferay.sh`. Those send you to opposite places — one says wait longer or look at the application, the other says this machine does not have enough memory. Neither ending of the wait could report it: the JVM is killed while the entrypoint survives, so the container stays up and never becomes healthy, and `ExitCode` is `0` because the entrypoint then exits cleanly, so nothing in the container's state contradicted the message. Both endings now read `{{.State.OOMKilled}}` from the node the project actually runs on. An unreadable flag stays "could not ask" rather than becoming either claim.
- **An imported package silently overrode the resolved search mode** (LDM-#1773). A project that resolved to shared search rendered a stack running an embedded Elasticsearch *inside* the Liferay container as well, whose sidecar JVM defaults to `-Xmx2g` — enough to be OOM-killed on an 8 GB machine sized for a 3 GB ceiling, which is how both halves of this issue were found. Two routes did it: `custom_env`, which `composer` appends *after* the shared-search block so Compose resolves the duplicate to the later entry; and the packaged `portal-ext.properties`, where `module.framework.properties.*` is the highest-precedence route into that configuration. LDM now strips the search settings it owns from both on import and **says what it removed and where it came from**. Search topology is a property of the consumer's machine, like `jdbc.default.url` and `virtual.hosts.valid.hosts`, which `import` already regenerates. Worth noting for package publishers: you no longer need to sanitise search settings out of a package, and if you set one deliberately the announcement is where you will see it discarded.
- **The Promotion Delta Gate diffed the wrong ref** (LDM-#1777). It runs immediately after the "promotion must be run from a `release/` branch" guard, so `HEAD` is the release branch — while `create_and_push_tag` checks out `master` and tags **that**. A commit merged to `master` and never backported therefore shipped in the stable tag while the gate reported a clean delta, which is the exact failure the gate exists to prevent arriving by another route. It now compares the verified tag against both refs and names which one carries each file, because the remedy differs: a master-only file wants a backport, a branch-only file wants another pre-release. It also reports the commits `master` carries that the release branch does not, on every run — reported rather than refused, because the live example was test-only and a gate that fires on a correct configuration gets disabled.
- **A site-initializer client extension present at first boot never initialised its site** (LDM-#1779). `ldm import` moved every `client-extensions/*.zip` into `osgi/client-extensions/`, which for a site initializer is the wrong moment: its bundle tracker opens before the built-in `welcome`/`cms` initializers have created the Guest site's layouts, and `ServiceContextFactory` needs one — so it threw a `NullPointerException` in `PortalImpl.getCanonicalURL` while the portal went on logging `STARTED`. Nothing surfaced it; the site was simply never initialised. The same artifact dropped into the already-running portal initialises in about 100 ms, so LDM now stages a site-initializer zip and deploys it once the portal is ready. Detection keys on `Liferay-Client-Extension-Site-Initializer` in the built zip's `WEB-INF/liferay-plugin-package.properties` — the header the extender itself tracks — and deliberately not on `client-extension.yaml`, which declares `type: siteInitializer` but is a *source* descriptor that is not present in the built artifact at all. A zip that cannot be read is treated as **not** a site initializer: deferring something LDM failed to identify would change the deployment moment for extensions that are fine where they are. Found while building the LDM-#1745 harness, on a live DXP `2026.q3.0`.
- **A failed boot exited zero, and the run did not say what it had booted** (LDM-#1790). Automation could not distinguish a healthy start from a timeout, and a report of either named neither the LDM version nor the tag it resolved — nor whether that tag came from a flag, a workspace pin or discovery. That last distinction is what made LDM-#1782 expensive to diagnose: green runs had been qualifying one product line while declaring another, and nothing in the output showed it.
- **The MAC pin's refusal could not be reached by any supported command** (LDM-#1798). `_verify_pinned_mac` ran only in the `ldm run` pipeline — which is the one path where a mismatch cannot occur, because `mac_address` is part of the compose *service spec*, so changing the configured value makes compose recreate the container by itself. Measured: a changed pin followed by `ldm run` with no `ldm rm` produced a container created seconds earlier carrying the *new* address. Meanwhile `ldm start` and `ldm restart` — the routes that genuinely leave a stale container — never ran the check at all. So exit `3` was in the documented contract, described in `-pre.4`'s CHANGELOG, and unreachable. The check now lives in `ldm_core/runtime/mac_pin.py` and runs after `start` and `restart` too, and the refusal has now fired on a real node for the first time. Its recovery hint is also caller-specific: from `start`/`restart` a plain `ldm run` recreates the container, so the previous `ldm rm && ldm run` was destructive advice for a problem that does not need it.
- **A wrong-but-applied pin passed silently** (LDM-#1798). The check compared the container's MAC against the *configured* one and never consulted the node, so a MAC belonging to no interface satisfied it perfectly — and Liferay then logged `MAC address matching failed` and served the Activation page, which is the exact LDM-#1752 symptom this check exists to prevent. After a match, the configured value is now checked against the node's interfaces and **warns** when it is on none of them. It warns rather than refuses for LDM-#1780's reason: Liferay validates against the licence, not the host, so a licence bound to a MAC that is not a current NIC is legitimate, if unusual.
- **`--dry-run` inspected a container it never created** (LDM-#1799). The guard read `context.get("dry_run")`; nothing writes that key, and the rest of the pipeline reads `manager.dry_run`. So the guard never fired and a dry run against a pinned node warned that it could not read the MAC of a container that did not exist.
- **A target's SSH user was stored twice and the copies drifted silently** (LDM-#1797). `~/.ldmrc` holds `user`; the Docker context holds `ssh://<user>@<host>`. `ldm target add` writes both, and nothing afterwards kept them in step. Found live: a node's context dialled a user nobody had configured, so every command through it failed with `Permission denied (publickey)` while `ldm target ls` showed a correct configuration. `ldm doctor` now reports the divergence, naming both users and the repair.
- **`ldm target add` erased the fields you did not re-pass** (LDM-#1797). It rebuilt the node from only the flags given, so the obvious repair for the drift above — re-running `add` with the right `--user` — reported success and **silently destroyed the MAC pin**, after which Liferay refused the licence. Sharper than it looks, because LDM-#1789 exists specifically to detect a dropped pin and this dropped one using the documented command during routine maintenance. `add` on an existing node now merges: an omitted flag keeps the stored value, a flag passed empty clears it, and the update says both what changed and what it kept.

### Internal

- **Promotion Delta Gate** added to `release-orchestration`: before `--promote`, diff the shipped code between the verified pre-release tag and HEAD. Every other gate guards the road *to* a pre-release; nothing guarded the gap between verifying one and promoting it, and four commits landed in `v2.22.0` after its `-pre.9` verification -- found by asking afterwards rather than by any check (LDM-#1754).
- **The E2E suite asserts `--mac-address` is actually persisted** (LDM-#1771), rather than that the flag exists. This is the assertion whose absence let LDM-#1759 ship.
- **`RELEASE_ANNOUNCEMENTS` precondition documented** (LDM-#1761): the first cut of any new minor fails `test_release_announcements_contract` until that constant carries an entry for the minor, which only `--bump preminor` can reach. This is what `-pre.1` was spent on.
- **CHANGELOG entry for `v2.23.0-pre.3`**, written before this cut rather than after it. `release.py` stubs an entry for the version it is tagging and the ratchet exempts only that one, so the previous release must be described first — the omission that burnt `v2.22.0-pre.4`. Verified rather than assumed: with `VERSION` set to `2.23.0-pre.4` and the stub still in place, the ratchet fails with `['v2.23.0-pre.3'] != []` (LDM-#1756).
- **The MAC interface probe announces itself** instead of pausing silently (LDM-#1780). It is an SSH round trip the operator did not ask for, and registering a node that is currently stopped — a legitimate thing to do — pays the full connect timeout: measured 6s to 16s against an unroutable host. A silent ten-second pause is indistinguishable from a hang. A reachable node answers in 1-2s.
- **The E2E suite asserts that restored search settings are stripped** (LDM-#1786). LDM-#1773's strip shipped with unit tests driving the real methods, but nothing exercised it through the binary. The suite now seeds a search property LDM never emits, plus a non-search canary, before the snapshot, and asserts after the restore that the search key is gone from **both** cascade layers while the canary survives in both — both layers because stripping only the layer-2 copy promotes the key to a layer-5 customisation that outranks everything, which was the first draft's bug. Observed to fail against `v2.23.0-pre.3` (pre-fix) and pass against `-pre.4`, against the real published binaries rather than from source.
- **`agent_push.sh` refuses a branch cut from release history** (LDM-#1801). Creating a feature branch while standing on `release/*` inherits every release commit, so the PR arrives as tens of files and conflicts on files the change never touched. It is documented, with the two commands that catch it, and it happened twice anyway — most recently reaching `pr-sprawl-check` as 24 files in a session where those commands had been run before every other PR that day. The signal is commit reachability, not file names: a commit in `origin/master..HEAD` that is also on a release branch can only have arrived that way, whereas matching filenames would misfire on a legitimate CHANGELOG edit. It prints the rebuild recipe, because resolving the conflicts merges the release commits a second time.

### Unchanged, and deliberately so

- **The MAC comparison itself still runs on `run`, `start` and `restart`.** It is a local `docker inspect`, it is free, and it is the refusal path LDM-#1798 made reachable -- dropping it to save an SSH call would have undone the fix that prompted this. There is an explicit test that switching the cross-check off does not take the exit `3` with it.
- **A loopback host is still treated as a node that may need its MAC pinned.** A change to skip the check for any loopback address was written and then **rejected before merging**: on AWS a target's host can be a loopback address while the Docker daemon is genuinely remote -- an SSH tunnel or an nginx front end -- and that node needs its pin. Configuring a MAC is the statement of intent, and `is_local_host` answers a routing question, not that one.

## [v2.23.0-pre.8] - 2026-09-18

**No change to the binary.** `-pre.7` and `-pre.8` differ only in the E2E
verification scripts. It exists so that a new assertion is exercised on a
pre-release tag rather than first running on the stable one.

### Added

- **The E2E suite now asserts that the MAC pin's refusal actually fires** (LDM-#1808). That branch had **never executed in the feature's life**: LDM-#1798 established it was unreachable by any supported command, because `mac_address` is part of the compose service spec, so `ldm run` recreates the container whenever it changes and the two values always agree. Exit `3` was in the documented contract and in `-pre.4`'s CHANGELOG, and had never once fired. The suite now pins a MAC, boots, changes only the *configured* value, runs `ldm restart`, and requires exit `3` naming both addresses. It needs **no remote node and no licence**, and takes about 40 seconds: a target named anything other than `local` and pointed at `127.0.0.1` is checked (`configured_mac` skips only the reserved name) while compose drives the local daemon. Observed to FAIL against `v2.23.0-pre.5`, where `restart` performs no check and exits 0, before being committed.

### Why this needed its own pre-release

`--promote` tags **`master`**, not the release branch, so a script-only change on
`master` ships in the stable release regardless of which pre-release was
verified. This assertion boots and tears down a container inside a suite that
already juggles ports and projects, and it had never run there. Left alone it
would have executed for the first time during the **stable** tag's CI, across
five distros -- the worst place to discover a problem. The Promotion Delta Gate
would not have caught it either: that gate diffs `ldm_core/`, and this is
`scripts/`.

## [v2.23.0-pre.7] - 2026-09-18

A single measured change. `-pre.6` and `-pre.7` differ only in whether an SSH
round trip happens on `start` and `restart`; the licence path, activation and the
MAC refusal are identical between them.

### Added

- **`ldm start --verify-mac` / `ldm restart --verify-mac`** (LDM-#1804): opts into checking the pinned MAC against the node's own interfaces. It is **off by default on these two commands** because that check is an SSH round trip, and it was measured turning a 2.9s restart into 4.3s -- 48%, unconditionally, on a hot command. That cost was never a considered trade: LDM-#1798 added the check and only its *failure* path was ever exercised, because a mismatch refuses before the cross-check runs, so the success path went unmeasured until it was timed against a real node. It remains **on by default for `ldm run`**, where 1.4s is noise against a multi-minute boot and the container is being created. Little is lost by the new default -- a wrong pin is already caught once at `ldm target add` (LDM-#1780), where a typo is cheapest to fix and costs one round trip rather than one per restart; `--verify-mac` covers the narrower case of a node whose interfaces changed after it was registered.

### Unchanged, and deliberately so

- **The MAC comparison itself still runs on `run`, `start` and `restart`.** It is a local `docker inspect`, it is free, and it is the refusal path LDM-#1798 made reachable -- dropping it to save an SSH call would have undone the fix that prompted this. There is an explicit test that switching the cross-check off does not take the exit `3` with it.
- **A loopback host is still treated as a node that may need its MAC pinned.** A change to skip the check for any loopback address was written and then **rejected before merging**: on AWS a target's host can be a loopback address while the Docker daemon is genuinely remote -- an SSH tunnel or an nginx front end -- and that node needs its pin. Configuring a MAC is the statement of intent, and `is_local_host` answers a routing question, not that one.

## [v2.23.0-pre.6] - 2026-09-18

**Everything here came out of verifying `-pre.5` on a real remote node.** The MAC
pin worked; what did not work was the machinery that exists to tell you when it
does not. Two of the three fixes below close branches that had never executed in
the feature's life.

### Fixed

- **The MAC pin's refusal could not be reached by any supported command** (LDM-#1798). `_verify_pinned_mac` ran only in the `ldm run` pipeline — which is the one path where a mismatch cannot occur, because `mac_address` is part of the compose *service spec*, so changing the configured value makes compose recreate the container by itself. Measured: a changed pin followed by `ldm run` with no `ldm rm` produced a container created seconds earlier carrying the *new* address. Meanwhile `ldm start` and `ldm restart` — the routes that genuinely leave a stale container — never ran the check at all. So exit `3` was in the documented contract, described in `-pre.4`'s CHANGELOG, and unreachable. The check now lives in `ldm_core/runtime/mac_pin.py` and runs after `start` and `restart` too, and the refusal has now fired on a real node for the first time. Its recovery hint is also caller-specific: from `start`/`restart` a plain `ldm run` recreates the container, so the previous `ldm rm && ldm run` was destructive advice for a problem that does not need it.
- **A wrong-but-applied pin passed silently** (LDM-#1798). The check compared the container's MAC against the *configured* one and never consulted the node, so a MAC belonging to no interface satisfied it perfectly — and Liferay then logged `MAC address matching failed` and served the Activation page, which is the exact LDM-#1752 symptom this check exists to prevent. After a match, the configured value is now checked against the node's interfaces and **warns** when it is on none of them. It warns rather than refuses for LDM-#1780's reason: Liferay validates against the licence, not the host, so a licence bound to a MAC that is not a current NIC is legitimate, if unusual.
- **`--dry-run` inspected a container it never created** (LDM-#1799). The guard read `context.get("dry_run")`; nothing writes that key, and the rest of the pipeline reads `manager.dry_run`. So the guard never fired and a dry run against a pinned node warned that it could not read the MAC of a container that did not exist.
- **A target's SSH user was stored twice and the copies drifted silently** (LDM-#1797). `~/.ldmrc` holds `user`; the Docker context holds `ssh://<user>@<host>`. `ldm target add` writes both, and nothing afterwards kept them in step. Found live: a node's context dialled a user nobody had configured, so every command through it failed with `Permission denied (publickey)` while `ldm target ls` showed a correct configuration. `ldm doctor` now reports the divergence, naming both users and the repair.
- **`ldm target add` erased the fields you did not re-pass** (LDM-#1797). It rebuilt the node from only the flags given, so the obvious repair for the drift above — re-running `add` with the right `--user` — reported success and **silently destroyed the MAC pin**, after which Liferay refused the licence. Sharper than it looks, because LDM-#1789 exists specifically to detect a dropped pin and this dropped one using the documented command during routine maintenance. `add` on an existing node now merges: an omitted flag keeps the stored value, a flag passed empty clears it, and the update says both what changed and what it kept.

### Internal

- **`agent_push.sh` refuses a branch cut from release history** (LDM-#1801). Creating a feature branch while standing on `release/*` inherits every release commit, so the PR arrives as tens of files and conflicts on files the change never touched. It is documented, with the two commands that catch it, and it happened twice anyway — most recently reaching `pr-sprawl-check` as 24 files in a session where those commands had been run before every other PR that day. The signal is commit reachability, not file names: a commit in `origin/master..HEAD` that is also on a release branch can only have arrived that way, whereas matching filenames would misfire on a legitimate CHANGELOG edit. It prints the rebuild recipe, because resolving the conflicts merges the release commits a second time.

## [v2.23.0-pre.5] - 2026-09-18

**The build the stable release is cut from.** `-pre.4` was verified on three remote nodes,
two with a MAC-bound licence; this closes every remaining actionable issue so the final
verification happens once, against what ships.

### Added

- **A package pin now records a claim, not just a version** (LDM-#1791). `tag` in an `.ldmp` manifest, and `liferay.workspace.product` in a workspace, are facts about how a package was *built*, and every consumer reads them as statements about what it *supports*. Those are different, and nothing distinguished them — so a consumer deviating from the pin could not tell whether they were doing something the publisher had tested and rejected, something nobody had tried, or something fine. A package can now declare a **ceiling** ("tested above this and it failed"), which is enforced with an explicit, recorded override, because packages get fixed and a consumer may know more than the publisher did. Everything else defaults to **no claim**, announced visibly when the tag is resolved rather than left silent — a field defaulting to anything reassuring would recreate LDM-#1782, which is silence being read as success. Worth stating plainly, because the whole design follows from it: **there is no such thing as a stale pin.** A package legitimately pins an older line because a later one was tried and failed, or because nobody has had time to qualify one. The pin is the statement of what is known to work.
- **`ldm doctor` detects a MAC pin an older client dropped** (LDM-#1789). Compose runs client-side, so a node configured with a MAC gets no pin at all if the binary that rendered the compose file predates the feature — silently, and with the node's configuration looking correct throughout.

### Fixed

- **A site-initializer client extension present at first boot never initialised its site** (LDM-#1779). `ldm import` moved every `client-extensions/*.zip` into `osgi/client-extensions/`, which for a site initializer is the wrong moment: its bundle tracker opens before the built-in `welcome`/`cms` initializers have created the Guest site's layouts, and `ServiceContextFactory` needs one — so it threw a `NullPointerException` in `PortalImpl.getCanonicalURL` while the portal went on logging `STARTED`. Nothing surfaced it; the site was simply never initialised. The same artifact dropped into the already-running portal initialises in about 100 ms, so LDM now stages a site-initializer zip and deploys it once the portal is ready. Detection keys on `Liferay-Client-Extension-Site-Initializer` in the built zip's `WEB-INF/liferay-plugin-package.properties` — the header the extender itself tracks — and deliberately not on `client-extension.yaml`, which declares `type: siteInitializer` but is a *source* descriptor that is not present in the built artifact at all. A zip that cannot be read is treated as **not** a site initializer: deferring something LDM failed to identify would change the deployment moment for extensions that are fine where they are. Found while building the LDM-#1745 harness, on a live DXP `2026.q3.0`.
- **A failed boot exited zero, and the run did not say what it had booted** (LDM-#1790). Automation could not distinguish a healthy start from a timeout, and a report of either named neither the LDM version nor the tag it resolved — nor whether that tag came from a flag, a workspace pin or discovery. That last distinction is what made LDM-#1782 expensive to diagnose: green runs had been qualifying one product line while declaring another, and nothing in the output showed it.

### Internal

- **The E2E suite asserts that restored search settings are stripped** (LDM-#1786). LDM-#1773's strip shipped with unit tests driving the real methods, but nothing exercised it through the binary. The suite now seeds a search property LDM never emits, plus a non-search canary, before the snapshot, and asserts after the restore that the search key is gone from **both** cascade layers while the canary survives in both — both layers because stripping only the layer-2 copy promotes the key to a layer-5 customisation that outranks everything, which was the first draft's bug. Observed to fail against `v2.23.0-pre.3` (pre-fix) and pass against `-pre.4`, against the real published binaries rather than from source.

## [v2.23.0-pre.4] - 2026-09-17

**The build the remote-node verification runs against.** `-pre.3` was verified in CI but
never on a node; this carries the shipped-code work that was briefly deferred to `v2.23.1`
and then pulled forward, so the verification happens once, against what will ship.

### Fixed

- **A wrong `--mac-address` was pinned faithfully and failed silently** (LDM-#1780). There are two ways the MAC pin fails and only one was guarded. `_verify_pinned_mac` compares the *container's* MAC against the *configured* one, so a typo satisfies it perfectly: LDM pins the wrong address, both values agree, the check passes, and Liferay then refuses the licence — leaving the operator with the original LDM-#1752 symptom (healthy container, `License registered` in the log, Activation page instead of Sign In) about twenty minutes after making the mistake. `target add` now reads the node's `/sys/class/net/*/address` over the SSH round trip LDM already makes and **warns** when the configured value matches none of them, naming each interface so the right one can be picked. It warns rather than refuses, because Liferay validates the container's MAC against the licence and does not care what the host's interfaces are — a licence bound to a MAC that is not a current NIC is legitimate, if unusual. A node that cannot be reached stays silent: unreachable is not wrong. Measured against a real node: a wrong MAC warns and names `docker0` and `ens5`, the host NIC is silent, `docker0` is silent (it *is* an interface), and upper case is silent (normalised). Reported by the AICA team from the `-pre.3` run, where it cost two CI runs.
- **An OOM kill was reported as a health-check timeout** (LDM-#1773). LDM printed *"Timed out waiting for Liferay to become healthy"* after eight minutes while `docker inspect` said `OOMKilled: true` and the log said `Killed  start_liferay.sh`. Those send you to opposite places — one says wait longer or look at the application, the other says this machine does not have enough memory. Neither ending of the wait could report it: the JVM is killed while the entrypoint survives, so the container stays up and never becomes healthy, and `ExitCode` is `0` because the entrypoint then exits cleanly, so nothing in the container's state contradicted the message. Both endings now read `{{.State.OOMKilled}}` from the node the project actually runs on. An unreadable flag stays "could not ask" rather than becoming either claim.
- **An imported package silently overrode the resolved search mode** (LDM-#1773). A project that resolved to shared search rendered a stack running an embedded Elasticsearch *inside* the Liferay container as well, whose sidecar JVM defaults to `-Xmx2g` — enough to be OOM-killed on an 8 GB machine sized for a 3 GB ceiling, which is how both halves of this issue were found. Two routes did it: `custom_env`, which `composer` appends *after* the shared-search block so Compose resolves the duplicate to the later entry; and the packaged `portal-ext.properties`, where `module.framework.properties.*` is the highest-precedence route into that configuration. LDM now strips the search settings it owns from both on import and **says what it removed and where it came from**. Search topology is a property of the consumer's machine, like `jdbc.default.url` and `virtual.hosts.valid.hosts`, which `import` already regenerates. Worth noting for package publishers: you no longer need to sanitise search settings out of a package, and if you set one deliberately the announcement is where you will see it discarded.
- **The Promotion Delta Gate diffed the wrong ref** (LDM-#1777). It runs immediately after the "promotion must be run from a `release/` branch" guard, so `HEAD` is the release branch — while `create_and_push_tag` checks out `master` and tags **that**. A commit merged to `master` and never backported therefore shipped in the stable tag while the gate reported a clean delta, which is the exact failure the gate exists to prevent arriving by another route. It now compares the verified tag against both refs and names which one carries each file, because the remedy differs: a master-only file wants a backport, a branch-only file wants another pre-release. It also reports the commits `master` carries that the release branch does not, on every run — reported rather than refused, because the live example was test-only and a gate that fires on a correct configuration gets disabled.

### Internal

- **CHANGELOG entry for `v2.23.0-pre.3`**, written before this cut rather than after it. `release.py` stubs an entry for the version it is tagging and the ratchet exempts only that one, so the previous release must be described first — the omission that burnt `v2.22.0-pre.4`. Verified rather than assumed: with `VERSION` set to `2.23.0-pre.4` and the stub still in place, the ratchet fails with `['v2.23.0-pre.3'] != []` (LDM-#1756).
- **The MAC interface probe announces itself** instead of pausing silently (LDM-#1780). It is an SSH round trip the operator did not ask for, and registering a node that is currently stopped — a legitimate thing to do — pays the full connect timeout: measured 6s to 16s against an unroutable host. A silent ten-second pause is indistinguishable from a hang. A reachable node answers in 1-2s.

## [v2.23.0-pre.3] - 2026-09-17

**The first build in this cycle that can actually exercise the MAC pin.** `-pre.2`
could not: `--mac-address` was parsed and then never passed to the handler, so every
node added with it recorded an empty string. Use this build or later for the remote-node
verification.

Alongside that, four release-hardening mechanisms, written after the maintainer asked what
more could be automated "to prevent burning too many tags". Each replaces something someone
had to remember with something that refuses.

### Fixed

- **`--mac-address` now reaches the handler.** The flag was declared and parsed, and then never passed on, so `cmd_target_add` stored `""`. `target add` reported success and `~/.ldmrc` carried the key with an empty value — a node configured with `-pre.2` has no pin at all. Found by the maintainer running the released binary; CI was green throughout, because both tests for the feature asserted the flag was *declared* and that the docs named it, and neither followed the value to storage. The regression test now drives `_build_command_map` and invokes the real lambda, rather than calling `cmd_target_add` with the arguments the dispatch was supposed to supply (LDM-#1759).

### Added

- **The release contracts are checked *before* the tag exists** (LDM-#1758). `release.py` runs the CHANGELOG ratchet and the architectural-contract tests before creating a tag, and aborts saying the number is still available. Both tags burnt in the previous cycle — `v2.22.0-pre.4` and `v2.23.0-pre.1` — failed preconditions that already had fast tests; they simply were not run at the moment the decision was made. Tags are immutable, so the cost of finding out afterwards is a version number that can never be reclaimed.
- **The published release is verified, not just the build** (LDM-#1768). `scripts/verify_published_release.py --tag X` downloads a release and asserts what a *user* finds: every asset present, every checksum matching, and the manifest's claims true. Validated against real published history rather than fixtures — it reports 4 problems on `v2.22.0-pre.7`, 5 on `-pre.5`, and passes `v2.23.0-pre.2`. Four defects in the previous cycle were invisible to green CI and surfaced only by downloading the release.
- **The Promotion Delta Gate is a check, not a documented rule** (LDM-#1765). `--promote` diffs `ldm_core/` against the last `v*-pre.*` tag and refuses when stable would ship code no pre-release ever verified. `constants.py`, `resources/ldm.1` and `/tests/` are excluded — version stamps and files that do not ship. `--allow-promotion-delta` is the deliberate opt-out. Hit promoting `v2.22.0`, where four commits merged after the verification and shipped in stable.
- **`agent_push.sh` refuses to commit onto `master` or `release/*`** unless `LDM_ALLOW_PROTECTED_BRANCH=1` (LDM-#1764). Four branch mistakes were made in a single day.

### Internal

- **The E2E suite asserts `--mac-address` is actually persisted** (LDM-#1771), rather than that the flag exists. This is the assertion whose absence let LDM-#1759 ship.
- **`RELEASE_ANNOUNCEMENTS` precondition documented** (LDM-#1761): the first cut of any new minor fails `test_release_announcements_contract` until that constant carries an entry for the minor, which only `--bump preminor` can reach. This is what `-pre.1` was spent on.

## [v2.23.0-pre.2] - 2026-09-16

The first *published* cut of the `v2.23.0` cycle. `-pre.1` was tagged but published
nothing, so this carries that entire change set -- the MAC pinning work described under
`-pre.1` -- plus the `RELEASE_ANNOUNCEMENTS` entry that unblocked it.

**It cannot exercise its own headline feature.** `ldm target add --mac-address` is
accepted and parsed, and then never passed to the handler, so the value is stored as an
empty string and no pin is ever written into the compose file (LDM-#1759). A node added
with this build reports success and records nothing. Use `-pre.3` or later for the
remote-node verification; there is nothing to test here. Found by the maintainer running
the released binary: CI was green, and both tests for the feature asserted the flag was
*declared* rather than following the value to storage.

### Fixed

- **`RELEASE_ANNOUNCEMENTS` carries the `v2.23` entry**, which is what `-pre.1` was spent on: `test_release_announcements_contract` fails the first cut of any new minor until that entry exists, and that path is reachable only through `--bump preminor`/`--premajor` -- `--bump beta` reuses a minor that already has one, so the contract had never fired since it was written (LDM-#1756).

## [v2.23.0-pre.1] - 2026-09-16

Opened the `v2.23.0` cycle with the MAC pinning work. **Published nothing**: the first cut
of a new minor fails `test_release_announcements_contract` until `RELEASE_ANNOUNCEMENTS`
carries an entry for that minor, which only `--bump preminor` can hit -- `--bump beta`
reuses a minor that already has one. The same change set ships in `v2.23.0-pre.2`.

### Added

- **`ldm target add --mac-address`**: pin the Liferay container to a node's NIC address so a MAC-bound licence activates. Measured on `node-a` with `liferay/dxp:2026.q3.0`: the container recreated identically except for the MAC took validation from "MAC address matching failed" to passed, and the portal from the DXP Activation page to the Sign In form. Without a pin the container takes a bridge address and the failure is silent -- healthy container, `License registered` in the log, and a portal that will not sign in. Configured per node and never inferred: a node shows `ens5` beside `docker0` and `br-*`, all plausible and one licensed (LDM-#1752).
- **The pin is verified, not assumed**: after start LDM reads the container's MAC back and refuses (exit 3) when it is not the configured one, naming both values and stating that a recreate is required. Writing `mac_address` into the compose file is a request -- a toolchain that ignores the form, a container created before the value changed, and a wrongly chosen interface all present identically, and one check covers all three (LDM-#1752).

### Internal

- **Promotion Delta Gate** added to `release-orchestration`: before `--promote`, diff the shipped code between the verified pre-release tag and HEAD. Every other gate guards the road *to* a pre-release; nothing guarded the gap between verifying one and promoting it, and four commits landed in `v2.22.0` after its `-pre.9` verification -- found by asking afterwards rather than by any check (LDM-#1754).

## [v2.22.0] - 2026-09-16

### Added

- **Workspace Product Pin**: `ldm run` now compares the tag it resolved against the linked workspace's `liferay.workspace.product` and warns when they disagree, offering the pinned tag interactively and proceeding under `-y`. A shared OSGi fragment/override bundle carries `Import-Package` ranges bound to one product line, so a bundle built for `dxp-2026.q3.0` does not resolve on `2026.q3.2` -- and the failure surfaces as an unresolved bundle in the OSGi log at boot, a long way from the tag decision that caused it. Silent on an explicit `-t`, on agreement, and where the workspace has no pin (LDM-#1658).
- **Removal is no longer silent or irreversible by accident**: `ldm rm --delete` asks before removing anything, naming the project's size and whether a snapshot exists -- `ldm snapshot` is the real undo for database state, and nothing surfaced that at the moment of deletion. It then archives `meta`, `files/`, `osgi/configs/` and `routes/` to `~/.ldm/removed/<project>-<timestamp>.tar.gz` before deleting: ~20 KB against 1.1 GB of reproducible `osgi/`, so the delete still frees the space. Database and admin passwords are **removed** from that archive by default; `--keep-credentials` or `ldm config set tombstone_keep_credentials true` keeps them, and says that securing the file becomes yours (LDM-#1703).
- **`ldm link --no-monitor` and `--no-run`**: link a workspace without leaving a file watcher running, or without booting it. `cmd_link` previously ended in a watcher that ran until Ctrl-C, so the command could not be scripted -- or asserted on, which is why LDM-#1684's verification had to be deferred (LDM-#1689).
- **`verification-bundle.zip` is published per release**: `docs/TESTING.md` told a verifier to `curl` a single script, and the suite also needs `common/` -- the DXP activation key and the Elasticsearch configuration. Without it LDM emits a *warning*, not a failure, so the run completed, exited 0 and reported success having applied neither. Every assertion genuinely passed; they tested a smaller system than the report claimed. That is the LDM-#1662 family one layer quieter: there a *failed* run was reported as passed, here a *degraded* one. The bundle also fixes a second hazard -- `LDM_REF` is derived from whichever binary is on `PATH`, so the script could come from a different release than the binary under test; published per tag, the pairing is structural. The builder refuses to produce a bundle missing any required member, because a quiet omission would recreate the original hole while looking like the fix for it (LDM-#1718).
- **`scripts/install_verification.sh` / `.ps1`**: one command stages the whole E2E suite -- fetches the bundle for a tag, verifies every checksum, unpacks so `common/` sits beside the script, sets the executable bit, and fetches and checksums the matching binary. It deliberately does **not** install the binary onto `PATH` (that needs elevation, and a verification helper making a machine-wide change silently is a surprise) and cannot invent an activation key (LDM-#1735).
- **The installer is published as a release asset** and covered by the release `checksums.txt`. Without that it existed only in a checkout, which defeats its purpose: a release should be verifiable from its published artifacts alone, the way a user does it. It is staged **before** the checksums are generated -- staged after, it would ship unchecksummed (LDM-#1735).
- **The installer verifies itself** against the release it is staging, before downloading anything else, so the bootstrap is no longer the one unverified link in a chain that checksums everything else. A mismatch **warns** rather than fails -- reusing one installer across releases is legitimate -- and a release predating the asset passes quietly rather than complaining about its own absence (LDM-#1735).
- **Activation-key discovery**: the key lives in a `common/` folder on each machine, relative to where the suite is run, so the installer looks there before asking. It checks the target's own `common/` first, then `./common/`. Requiring a flag for something already on disk in a known place is one more thing to remember, and forgetting it fails **silently** -- LDM only warns, the suite exits 0, and reports success having verified an unlicensed DXP (LDM-#1740).

### Fixed

- **Liferay Cloud Import**: importing or linking an LCP workspace copied **none** of its standalone services and read its code from the repository root rather than the nested `liferay/` workspace, where an LCP repository keeps nothing. Detection ran through a `hasattr` guard naming a method that has never existed at any commit, so it was permanently false; the service scan it gated was also walking one level *above* the repository, so repointing detection alone would still have found nothing. `--cloud-project` was declared on four commands and read by none, with `handlers/cloud.py` falling through to the project directory name -- so `lcp` commands ran against a guessed project. A non-interactive import that cannot determine the ID now refuses with exit `2` rather than guessing (LDM-#1681).
- **Workspace Product Tag**: an imported or linked workspace recorded no `tag` at all, so tag resolution fell through to discovery and the project booted whatever line that returned. The workspace's own `liferay.workspace.product` is read again, along with the portal/DXP flag that decides the image repository. Unlike the original, an explicit `-t` now wins over the pin -- an explicit tag is a decision, not an accident, which is the same rule LDM-#1658 applies (LDM-#1693).
- **Linked Workspace Path**: `ldm link` stopped recording the workspace it linked to, so `ldm monitor <project>` with no path argument refused, and `ldm snapshot` silently dropped the workspace's git origin. `ldm link` itself kept working, which is why this stayed quiet -- it is re-attaching the watcher afterwards that failed (LDM-#1684).
- **Import Rollback**: a failed import into an **existing** project now restores the artifact directories it had already overwritten, instead of leaving them half-written. A brand-new project was always cleaned up; an existing one never was (LDM-#1677).
- **Logging Output**: `logging` records are routed into the trace log at `~/.ldm/last-command.log` instead of raw stderr, so library output no longer interleaves with LDM's own console rendering (LDM-#1669).
- **Workspace OSGi configuration was never applied**: a workspace's `configs/<env>/` was copied wholesale into `osgi/configs/`, putting everything one environment-directory too deep -- `osgi/configs/local/osgi/configs/x.config`, where Liferay scans `osgi/configs/*.config`. `ls <project>/osgi/configs/*.config` matched nothing. `--target-env` was ignored with it, so every environment was copied rather than the chosen one, and the workspace's `portal-ext.properties` reached nowhere the portal reads. Properties are now **merged** into the project's file rather than copied over it, so LDM's own generated values survive (LDM-#1692).
- **`ldm run --dry-run` reported a healthy host as broken**: it always failed with `FATAL: VOLUME MOUNTING IS BROKEN` and told the user to stop and reconfigure Colima. The check writes a sentinel and probes it from a container; under dry run the sentinel goes to the dry-run VFS and the container is announced rather than started, so it compared a token never written against a probe that never ran. A second defect was hiding behind it -- with the check skipped, a dry run reached the readiness poll for the first time and waited the full `--timeout` for a container that was never started (LDM-#1704, LDM-#1712).
- **Three declared flags did nothing**: `--env` is published in the CLI reference and was read by no code at all, though `composer.py` still consumed `meta["custom_env"]` and `ldm config env` still wrote it -- only the flag-to-meta step was missing. `--gogo-port` had a live consumer and no producer. `--mount-logs` has neither, and is now reported as the no-op it is rather than silently ignored. `ldm_version` is stamped into an imported project again, and the Gradle JVM check is called again (LDM-#1695).
- **The linked workspace path is recorded**: `ldm link` stopped writing `workspace_path`, so `ldm monitor <project>` with no path refused and `ldm snapshot` silently dropped the workspace's git origin (LDM-#1684).
- **`LDM Release E2E` had never passed**: the job installs no JDK, and `ubuntu-latest` ships 17 while `ldm import` requires 21 -- so every `ldm import` in the suite died before doing anything, on six consecutive releases including the v2.21.1 stable. The failure never said "Java": it surfaced as a manifest-parse assertion, which was that check working correctly but phrased in terms of the manifest (LDM-#1701).
- **The removal archive ignored `LDM_HOME`**: `tombstone_dir()` used `Path.home()`, so `sudo ldm rm --delete` wrote to root's home where the user would never find it, and tests could not isolate the store -- eight archives were found in a developer's real `~/.ldm/removed` (LDM-#1715).
- **Fresh clones failed five healthy tests**: `ldm_core/ui_colors.py` is generated and gitignored, so a new clone or `git worktree` lacked it, `ui.py` fell back to empty colour codes, and tests asserting ANSI output failed on strings differing only by escapes nobody can see (LDM-#1707).
- **A macOS runner with no Docker was reported as a failure**: the best-effort platform job was permanently red for an environment nobody had verified either way. Skip is now a third state, distinct from both pass and fail, and its report is written outside the `verify-*` glob deliberately -- `sync_compatibility.py` derives status from report *content*, not filename, so a skip report inside that glob would have been ingested as a pass (LDM-#1720).
- **The port pre-flight asked the wrong machine**: `ldm --target <node> run` refused on a port conflict detected on the *operator's laptop*, naming a local PID and telling the user to free a local port -- none of which bears on whether the node can bind it. It was wrong in both directions: unable to see the node, it also **cleared** ports genuinely taken there, and the conflict resurfaced later as a container that would not start. `DockerService.published_host_ports`, `is_running` and `container_publishing_port` had all accepted a target since remote nodes shipped; the call sites simply never passed one. The socket probe stays local-only deliberately -- measured against a real node, a port held by a running container *times out* rather than connecting, because the security group drops it, so a probe there reports "free" for a port that is in use (LDM-#1727).
- **`--fragment-patch-timeout` was a retry count, not a timeout**: it is documented, named and announced as a budget in seconds, then converted to `timeout // 5` retries with the `sleep(5)` *inside* the loop next to the HTTP calls. Nothing measured elapsed time, so the real cost was `retries x (request latency + 5s)` -- a floor rather than a ceiling, widening exactly when the API is slow, which is the case the budget exists to bound. Both loops took the full count independently, doubling it again, and the macOS external-drive bump makes the default 180 retries *per loop*. Observed: `ldm run` still polling after **27 minutes** against a nominal 900s budget with Liferay healthy throughout. Now a real `time.monotonic()` deadline, shared by both loops (LDM-#1728).
- **The wait was also silent**: the per-attempt messages were `UI.detail`, which is gated behind INFO_MODE/VERBOSE, so a default run printed nothing at all for the entire poll -- indistinguishable from a hang, and diagnosing it needed a stack sample. There is now a visible line each minute naming the remaining budget (LDM-#1728).
- **The verification bundle claimed to carry a DXP activation key it cannot contain**: `MANIFEST.txt` stated that `common/` carries the activation key, while listing its own contents -- showing no key -- immediately underneath. It never can: `.gitignore` excludes `common/activation-key-*.xml` because the key is licensed, so no CI checkout has one to package. LDM-#1718 built the bundle precisely because a run without `common/` applies neither the key nor the search configuration, LDM only *warns*, and the suite still exits 0 reporting success. The bundle closes that for the search configuration; for the licensed half it does not, and saying otherwise told a verifier the gap was closed when it was open. The manifest now declares the absence and says how to supply a key. No test caught it because `collect()` walks the filesystem rather than git, and a developer's checkout has the key sitting there untracked -- so the test verified the developer's machine, not the artifact users download (LDM-#1733).
- **A newer macOS was recorded as Tahoe, overwriting its verification report**: `sync_compatibility.py` mapped the Darwin kernel with an open-ended `>= 25`, so *every* macOS after Tahoe was labelled Tahoe -- `darwin27` and `darwin40` alike. The label becomes the **slug**, so a Golden Gate run canonicalised onto the existing Tahoe report and was ingested as a re-verification of it: one row where there should be two, the new OS appearing verified when it was not, and the old one's evidence overwritten by a different machine's run. Underneath it, the report took its platform from `$OSTYPE`, which bash bakes in at *compile* time -- measured on a macOS 27.0 machine, `$OSTYPE` said `darwin26.0` while `uname -r` said `27.0.0`. Reports now carry `macos-<productVersion> <arch>` from `sw_vers`, which the parser matches ahead of any kernel guess, and an unmapped kernel renders distinctly rather than borrowing the newest known name (LDM-#1737).
- **The architecture nearly went with it**: the Architecture column is derived from the same platform string via `arm64`/`aarch64` plus a hardcoded `darwin25` hint, so replacing the `$OSTYPE` token without adding `uname -m` relabelled every Apple Silicon run as Apple Intel -- a different wrong row in place of the one being fixed. Caught by running the parser, not by reading it (LDM-#1737).
- **Commits pushed to a branch whose PR had already merged were silently lost**: two reached no branch anyone would merge. The push succeeded, `agent_push.sh` printed its success banner, and CI stayed green because there was nothing new to test. The first symptom was `v2.22.0-pre.7` publishing without `install_verification.sh`, found only by listing the release's assets. The wrapper now warns when the branch's PR is `MERGED`/`CLOSED` -- after the push, never fatal, and naming the remedy (LDM-#1740).

### Internal

- **Rollback Allowlist**: narrowed to the one real gap, and the stage-ownership rule it rests on is now asserted rather than described (LDM-#1643).
- **`hasattr` Ratchet**: a dead `hasattr`-guarded branch removed, and an AST check added that fails when such a guard names something defined nowhere under `ldm_core`. `hasattr` around a call is uniquely quiet -- no `AttributeError`, no failing test, nothing for a linter to object to -- and two instances survived a God Object decomposition, a pipeline refactor and a shim cleanup between them. The allowlist is now **empty** (LDM-#1679, LDM-#1681).
- **E2E Coverage**: `scripts/verify_e2e_refactor.{sh,ps1}` gain assertions for the cloud import, the cloud project ID refusal and the workspace product pin. Each was run against the pre-fix commit and observed to fail before being committed; a test that has never failed has not been shown to test anything. The `ldm link` assertion for LDM-#1684 is deliberately deferred and tracked, because `cmd_link` ends in a watcher that never returns (LDM-#1690, LDM-#1689).
- **Environment Setup**: the testing-and-ci skill pointed at `.pytest_venv/bin/pre-commit`, a console script endpoint protection deletes by name, in a venv the developer skill says is not a safe fallback. It now points at `scripts/setup_pre_commit.sh`, which has existed since July and was referenced nowhere (LDM-#1687).
- **Fragment-override harness**: `scripts/verify_fragment_override.py` builds its own fragment collection, overrides its configuration and records what `element_id` actually is -- the one genuinely unverified thing in LDM-#1618, and the measurement that decides whether the module rung can ever fire. Deliberately outside the default gate: it needs a Liferay boot and content it creates over HTTP (LDM-#1714).
- **E2E coverage**: assertions added for the cloud import, the cloud project-ID refusal, the workspace product pin, the product tag and the linked workspace path, in both halves of the verification pair. Each was run against the pre-fix code and observed to fail before being committed -- in one case by constructing a state that does not exist in history, because the obvious pre-fix commit failed for the wrong reason (LDM-#1690, LDM-#1689).
- **Dependencies**: `mcp` 2.1.1 -> 2.2.0 and `ruff` 0.16.6 -> 0.16.7. The `mcp` bump needed a third pin site Dependabot does not know about, which the LDM-#1483 guard caught.
- **Fragment harness**: creates its own page rather than requiring one placed by hand, fetches the per-DXP-line module jar, and gained `--node` to run against a registered compute node and `--search-mode` defaulting to `sidecar` -- a shared Global Search node is infrastructure a throwaway verification project should not have to provision (LDM-#1719).
- **`jira-tracker` skill retired** in favour of the `github-jira-sync` plugin: one mechanism for raising and tracking upstream issues rather than two that could disagree.
- **The fragment-override module rung was verified, and cannot fire**: LDM-#1618 asked for the measurement its own docstring said was missing (*"may not be a `fragmentEntryLinkId` at all ... confirm against a live instance"*). It is not one. On DXP 2026.q1.7-lts the Headless page-element `id` is a **UUID** (`6f4d9b77-4a14-a5dc-74b8-e0ef4dcee23c`), while the `fragmententrylink` rows behind the same page are numeric (`33693`); `PageElement.id` is declared `string` in the schema, and the module's own source takes `@PathParam("fragmentEntryLinkId") long`. A UUID cannot coerce, so JAX-RS answers 404 before the method body runs -- the rung has never fired once since it shipped. It is **kept**, not deleted: it routes through `FragmentEntryLinkLocalService`, so cache invalidation, model listeners and indexing all happen, none of which the SQL fallback can do. What changed is that LDM no longer spends a request proving the id is the wrong shape. The other two rungs stay, upstream-blocked and tracked by #883 (LDM-#1618).
- **The fragment harness stopped producing a false negative**: it reported `No page element carried the fragment key` -- clean, plausible and wrong, and a message four independent faults each produce. Fixed: the page payload went to headless-admin-site carrying headless-delivery's schema (`400 The property "title" is not defined in SitePage.`); `friendlyUrlPath` needs a leading slash; and the fixture's `fragmentEntryKey` was ignored by Liferay, which derives the key from `name`, so the harness matched a key that never existed. A fourth is worked around: the collection is deployed during `ldm import`, before resource permissions exist, and the deploy throws `NoSuchResourcePermissionException` while Liferay still logs *"Deployed ... successfully"* -- leaving `fragmententry` empty. It is now redeployed after boot (LDM-#1729).
- **And one that cannot be fixed**: there is no Headless endpoint that creates a page element. `POST .../site-pages` accepts nested `pageElements`, returns 2xx and discards them -- confirmed as zero `fragmententrylink` rows, with both the bare and collection-qualified key; delivery `PUT` is 405; the admin-site element `PUT` needs an element that already exists. #883 records the same wall from the other side. A page carrying a fragment must come from a site initializer or the UI, which is precisely the scenario the override feature is *for*. The harness now reads the page back, treats that as the authority rather than the create status, and says so plainly (LDM-#1729).
- **CHANGELOG entries for `v2.22.0-pre.3` and `v2.22.0-pre.4`**: `release.py` stubs an entry for the version it is cutting and the ratchet exempts only that one, so the *previous* release must be described before the next cut. `pre.3` was left a stub, which passed locally -- it was still the exempt "being released" version at the time -- and failed in CI once `pre.4` became current. Tags are immutable, so `pre.4` is burnt rather than re-cut (LDM-#1699).
- **Convention recorded**: name a macOS release by its project/code name wherever one exists -- "Golden Gate", not "macOS 27" -- keyed on the product version. Stated beside the table it governs, because that is where someone adding the next version will be looking (LDM-#1737).
- **The installer cleans up after itself**: the bundle archive is removed once its contents are extracted **and verified**, and `checksums.txt` once the binary hash matches. Ordering is deliberate -- a failed checksum is exactly when the archive is worth keeping, being the evidence of what arrived. `SHA256SUMS` and `MANIFEST.txt` stay, since one re-checks the extracted files and the other records what the release does not contain (LDM-#1741).
- **The installer cleans up after itself**: the bundle archive is removed once its contents are extracted **and verified**, and `checksums.txt` once the binary hash matches. Ordering is deliberate -- a failed checksum is exactly when the archive is worth keeping, being the evidence of what arrived. `SHA256SUMS` and `MANIFEST.txt` stay: one re-checks the extracted files, the other records what the release does not contain (LDM-#1741).

## [v2.22.0-pre.9] - 2026-09-16

The pre-release the v2.22.0 stable was verified against, across six environments: macOS 27
Golden Gate (Colima), macOS 26 Tahoe (OrbStack), Fedora 44, WSL2, and Windows 11 under both
PowerShell 5.1 and 7.

### Internal

- **The installer cleans up after itself**: the bundle archive is removed once its contents are extracted **and verified**, and `checksums.txt` once the binary hash matches. Ordering is deliberate -- a failed checksum is exactly when the archive is worth keeping, being the evidence of what arrived. `SHA256SUMS` and `MANIFEST.txt` stay: one re-checks the extracted files, the other records what the release does not contain (LDM-#1741).

## [v2.22.0-pre.8] - 2026-09-16

The first release whose verification installer is actually reachable. `v2.22.0-pre.7`
shipped the installer in the repository but not in the release, so the documented download
404'd.

### Added

- **The installer is published as a release asset** and covered by the release `checksums.txt`. Without that it existed only in a checkout, which defeats its purpose: a release should be verifiable from its published artifacts alone, the way a user does it. It is staged **before** the checksums are generated -- staged after, it would ship unchecksummed (LDM-#1735).
- **The installer verifies itself** against the release it is staging, before downloading anything else, so the bootstrap is no longer the one unverified link in a chain that checksums everything else. A mismatch **warns** rather than fails -- reusing one installer across releases is legitimate -- and a release predating the asset passes quietly rather than complaining about its own absence (LDM-#1735).
- **Activation-key discovery**: the key lives in a `common/` folder on each machine, relative to where the suite is run, so the installer looks there before asking. It checks the target's own `common/` first, then `./common/`. Requiring a flag for something already on disk in a known place is one more thing to remember, and forgetting it fails **silently** -- LDM only warns, the suite exits 0, and reports success having verified an unlicensed DXP (LDM-#1740).

### Fixed

- **Commits pushed to a branch whose PR had already merged were silently lost**: two reached no branch anyone would merge. The push succeeded, `agent_push.sh` printed its success banner, and CI stayed green because there was nothing new to test. The first symptom was `v2.22.0-pre.7` publishing without `install_verification.sh`, found only by listing the release's assets. The wrapper now warns when the branch's PR is `MERGED`/`CLOSED` -- after the push, never fatal, and naming the remedy (LDM-#1740).

### Internal

- **The installer cleans up after itself**: the bundle archive is removed once its contents are extracted **and verified**, and `checksums.txt` once the binary hash matches. Ordering is deliberate -- a failed checksum is exactly when the archive is worth keeping, being the evidence of what arrived. `SHA256SUMS` and `MANIFEST.txt` stay, since one re-checks the extracted files and the other records what the release does not contain (LDM-#1741).

## [v2.22.0-pre.7] - 2026-09-16

The macOS labelling fix, and the first installer -- though the installer is **not usable
from this release**: the commits publishing it as a release asset were lost to a merge (see
`v2.22.0-pre.8`), so it exists only in the repository here. Verify with `-pre.8`.

### Added

- **`scripts/install_verification.sh` / `.ps1`**: one command stages the whole E2E suite -- fetches the bundle for a tag, verifies every checksum, unpacks so `common/` sits beside the script, sets the executable bit, and fetches and checksums the matching binary. It deliberately does **not** install the binary onto `PATH` (that needs elevation, and a verification helper making a machine-wide change silently is a surprise) and cannot invent an activation key (LDM-#1735).

### Fixed

- **A newer macOS was recorded as Tahoe, overwriting its verification report**: `sync_compatibility.py` mapped the Darwin kernel with an open-ended `>= 25`, so *every* macOS after Tahoe was labelled Tahoe -- `darwin27` and `darwin40` alike. The label becomes the **slug**, so a Golden Gate run canonicalised onto the existing Tahoe report and was ingested as a re-verification of it: one row where there should be two, the new OS appearing verified when it was not, and the old one's evidence overwritten by a different machine's run. Underneath it, the report took its platform from `$OSTYPE`, which bash bakes in at *compile* time -- measured on a macOS 27.0 machine, `$OSTYPE` said `darwin26.0` while `uname -r` said `27.0.0`. Reports now carry `macos-<productVersion> <arch>` from `sw_vers`, which the parser matches ahead of any kernel guess, and an unmapped kernel renders distinctly rather than borrowing the newest known name (LDM-#1737).
- **The architecture nearly went with it**: the Architecture column is derived from the same platform string via `arm64`/`aarch64` plus a hardcoded `darwin25` hint, so replacing the `$OSTYPE` token without adding `uname -m` relabelled every Apple Silicon run as Apple Intel -- a different wrong row in place of the one being fixed. Caught by running the parser, not by reading it (LDM-#1737).

### Internal

- **Convention recorded**: name a macOS release by its project/code name wherever one exists -- "Golden Gate", not "macOS 27" -- keyed on the product version. Stated beside the table it governs, because that is where someone adding the next version will be looking (LDM-#1737).

## [v2.22.0-pre.6] - 2026-09-15

Adds the bundle-manifest honesty fix. Everything else in the cycle is unchanged from
`v2.22.0-pre.5`.

### Fixed

- **The verification bundle claimed to carry a DXP activation key it cannot contain**: `MANIFEST.txt` stated that `common/` carries the activation key, while listing its own contents -- showing no key -- immediately underneath. It never can: `.gitignore` excludes `common/activation-key-*.xml` because the key is licensed, so no CI checkout has one to package. LDM-#1718 built the bundle precisely because a run without `common/` applies neither the key nor the search configuration, LDM only *warns*, and the suite still exits 0 reporting success. The bundle closes that for the search configuration; for the licensed half it does not, and saying otherwise told a verifier the gap was closed when it was open. The manifest now declares the absence and says how to supply a key. No test caught it because `collect()` walks the filesystem rather than git, and a developer's checkout has the key sitting there untracked -- so the test verified the developer's machine, not the artifact users download (LDM-#1733).

## [v2.22.0-pre.5] - 2026-09-14

Carries the `v2.22.0-pre.4` change set -- that tag published nothing, because its own CI
failed the CHANGELOG ratchet -- plus the CHANGELOG entries whose absence caused it. See
the `v2.22.0-pre.4` entry below for what the fixes actually are.

### Internal

- **CHANGELOG entries for `v2.22.0-pre.3` and `v2.22.0-pre.4`**: `release.py` stubs an entry for the version it is cutting and the ratchet exempts only that one, so the *previous* release must be described before the next cut. `pre.3` was left a stub, which passed locally -- it was still the exempt "being released" version at the time -- and failed in CI once `pre.4` became current. Tags are immutable, so `pre.4` is burnt rather than re-cut (LDM-#1699).

## [v2.22.0-pre.4] - 2026-09-14

Three defects found by *using* LDM rather than by reading it -- each one silent, and two of
them the reason another one took so long to find. Tagged but never published: its own CI
failed the CHANGELOG ratchet, because `v2.22.0-pre.3` below was left an empty stub. The
same change set ships in `v2.22.0-pre.5`.

### Fixed

- **The port pre-flight asked the wrong machine**: `ldm --target <node> run` refused on a port conflict detected on the *operator's laptop*, naming a local PID and telling the user to free a local port -- none of which bears on whether the node can bind it. It was wrong in both directions: unable to see the node, it also **cleared** ports genuinely taken there, and the conflict resurfaced later as a container that would not start. `DockerService.published_host_ports`, `is_running` and `container_publishing_port` had all accepted a target since remote nodes shipped; the call sites simply never passed one. The socket probe stays local-only deliberately -- measured against a real node, a port held by a running container *times out* rather than connecting, because the security group drops it, so a probe there reports "free" for a port that is in use (LDM-#1727).
- **`--fragment-patch-timeout` was a retry count, not a timeout**: it is documented, named and announced as a budget in seconds, then converted to `timeout // 5` retries with the `sleep(5)` *inside* the loop next to the HTTP calls. Nothing measured elapsed time, so the real cost was `retries x (request latency + 5s)` -- a floor rather than a ceiling, widening exactly when the API is slow, which is the case the budget exists to bound. Both loops took the full count independently, doubling it again, and the macOS external-drive bump makes the default 180 retries *per loop*. Observed: `ldm run` still polling after **27 minutes** against a nominal 900s budget with Liferay healthy throughout. Now a real `time.monotonic()` deadline, shared by both loops (LDM-#1728).
- **The wait was also silent**: the per-attempt messages were `UI.detail`, which is gated behind INFO_MODE/VERBOSE, so a default run printed nothing at all for the entire poll -- indistinguishable from a hang, and diagnosing it needed a stack sample. There is now a visible line each minute naming the remaining budget (LDM-#1728).

### Internal

- **The fragment-override module rung was verified, and cannot fire**: LDM-#1618 asked for the measurement its own docstring said was missing (*"may not be a `fragmentEntryLinkId` at all ... confirm against a live instance"*). It is not one. On DXP 2026.q1.7-lts the Headless page-element `id` is a **UUID** (`6f4d9b77-4a14-a5dc-74b8-e0ef4dcee23c`), while the `fragmententrylink` rows behind the same page are numeric (`33693`); `PageElement.id` is declared `string` in the schema, and the module's own source takes `@PathParam("fragmentEntryLinkId") long`. A UUID cannot coerce, so JAX-RS answers 404 before the method body runs -- the rung has never fired once since it shipped. It is **kept**, not deleted: it routes through `FragmentEntryLinkLocalService`, so cache invalidation, model listeners and indexing all happen, none of which the SQL fallback can do. What changed is that LDM no longer spends a request proving the id is the wrong shape. The other two rungs stay, upstream-blocked and tracked by #883 (LDM-#1618).
- **The fragment harness stopped producing a false negative**: it reported `No page element carried the fragment key` -- clean, plausible and wrong, and a message four independent faults each produce. Fixed: the page payload went to headless-admin-site carrying headless-delivery's schema (`400 The property "title" is not defined in SitePage.`); `friendlyUrlPath` needs a leading slash; and the fixture's `fragmentEntryKey` was ignored by Liferay, which derives the key from `name`, so the harness matched a key that never existed. A fourth is worked around: the collection is deployed during `ldm import`, before resource permissions exist, and the deploy throws `NoSuchResourcePermissionException` while Liferay still logs *"Deployed ... successfully"* -- leaving `fragmententry` empty. It is now redeployed after boot (LDM-#1729).
- **And one that cannot be fixed**: there is no Headless endpoint that creates a page element. `POST .../site-pages` accepts nested `pageElements`, returns 2xx and discards them -- confirmed as zero `fragmententrylink` rows, with both the bare and collection-qualified key; delivery `PUT` is 405; the admin-site element `PUT` needs an element that already exists. #883 records the same wall from the other side. A page carrying a fragment must come from a site initializer or the UI, which is precisely the scenario the override feature is *for*. The harness now reads the page back, treats that as the authority rather than the create status, and says so plainly (LDM-#1729).

## [v2.22.0-pre.3] - 2026-09-14

Mostly about the verification suite being able to tell the truth: what it ships with, and
what it reports when it cannot run.

### Added

- **`verification-bundle.zip` is published per release**: `docs/TESTING.md` told a verifier to `curl` a single script, and the suite also needs `common/` -- the DXP activation key and the Elasticsearch configuration. Without it LDM emits a *warning*, not a failure, so the run completed, exited 0 and reported success having applied neither. Every assertion genuinely passed; they tested a smaller system than the report claimed. That is the LDM-#1662 family one layer quieter: there a *failed* run was reported as passed, here a *degraded* one. The bundle also fixes a second hazard -- `LDM_REF` is derived from whichever binary is on `PATH`, so the script could come from a different release than the binary under test; published per tag, the pairing is structural. The builder refuses to produce a bundle missing any required member, because a quiet omission would recreate the original hole while looking like the fix for it (LDM-#1718).

### Fixed

- **A macOS runner with no Docker was reported as a failure**: the best-effort platform job was permanently red for an environment nobody had verified either way. Skip is now a third state, distinct from both pass and fail, and its report is written outside the `verify-*` glob deliberately -- `sync_compatibility.py` derives status from report *content*, not filename, so a skip report inside that glob would have been ingested as a pass (LDM-#1720).

### Internal

- **Fragment harness**: creates its own page rather than requiring one placed by hand, fetches the per-DXP-line module jar, and gained `--node` to run against a registered compute node and `--search-mode` defaulting to `sidecar` -- a shared Global Search node is infrastructure a throwaway verification project should not have to provision (LDM-#1719).
- **`jira-tracker` skill retired** in favour of the `github-jira-sync` plugin: one mechanism for raising and tracking upstream issues rather than two that could disagree.

## [v2.22.0-pre.2] - 2026-09-14

Carries everything in `v2.22.0-pre.1` plus the rest of the PR #497 family, the removal
safety work, and the first `LDM Release E2E` run that could actually pass.

The `[Unreleased]` items below this entry were folded into it -- they describe work that is
in this pre-release.

### Added

- **Removal is no longer silent or irreversible by accident**: `ldm rm --delete` asks before removing anything, naming the project's size and whether a snapshot exists -- `ldm snapshot` is the real undo for database state, and nothing surfaced that at the moment of deletion. It then archives `meta`, `files/`, `osgi/configs/` and `routes/` to `~/.ldm/removed/<project>-<timestamp>.tar.gz` before deleting: ~20 KB against 1.1 GB of reproducible `osgi/`, so the delete still frees the space. Database and admin passwords are **removed** from that archive by default; `--keep-credentials` or `ldm config set tombstone_keep_credentials true` keeps them, and says that securing the file becomes yours (LDM-#1703).
- **`ldm link --no-monitor` and `--no-run`**: link a workspace without leaving a file watcher running, or without booting it. `cmd_link` previously ended in a watcher that ran until Ctrl-C, so the command could not be scripted -- or asserted on, which is why LDM-#1684's verification had to be deferred (LDM-#1689).

### Fixed

- **Workspace OSGi configuration was never applied**: a workspace's `configs/<env>/` was copied wholesale into `osgi/configs/`, putting everything one environment-directory too deep -- `osgi/configs/local/osgi/configs/x.config`, where Liferay scans `osgi/configs/*.config`. `ls <project>/osgi/configs/*.config` matched nothing. `--target-env` was ignored with it, so every environment was copied rather than the chosen one, and the workspace's `portal-ext.properties` reached nowhere the portal reads. Properties are now **merged** into the project's file rather than copied over it, so LDM's own generated values survive (LDM-#1692).
- **`ldm run --dry-run` reported a healthy host as broken**: it always failed with `FATAL: VOLUME MOUNTING IS BROKEN` and told the user to stop and reconfigure Colima. The check writes a sentinel and probes it from a container; under dry run the sentinel goes to the dry-run VFS and the container is announced rather than started, so it compared a token never written against a probe that never ran. A second defect was hiding behind it -- with the check skipped, a dry run reached the readiness poll for the first time and waited the full `--timeout` for a container that was never started (LDM-#1704, LDM-#1712).
- **Three declared flags did nothing**: `--env` is published in the CLI reference and was read by no code at all, though `composer.py` still consumed `meta["custom_env"]` and `ldm config env` still wrote it -- only the flag-to-meta step was missing. `--gogo-port` had a live consumer and no producer. `--mount-logs` has neither, and is now reported as the no-op it is rather than silently ignored. `ldm_version` is stamped into an imported project again, and the Gradle JVM check is called again (LDM-#1695).
- **The linked workspace path is recorded**: `ldm link` stopped writing `workspace_path`, so `ldm monitor <project>` with no path refused and `ldm snapshot` silently dropped the workspace's git origin (LDM-#1684).
- **`LDM Release E2E` had never passed**: the job installs no JDK, and `ubuntu-latest` ships 17 while `ldm import` requires 21 -- so every `ldm import` in the suite died before doing anything, on six consecutive releases including the v2.21.1 stable. The failure never said "Java": it surfaced as a manifest-parse assertion, which was that check working correctly but phrased in terms of the manifest (LDM-#1701).
- **The removal archive ignored `LDM_HOME`**: `tombstone_dir()` used `Path.home()`, so `sudo ldm rm --delete` wrote to root's home where the user would never find it, and tests could not isolate the store -- eight archives were found in a developer's real `~/.ldm/removed` (LDM-#1715).
- **Fresh clones failed five healthy tests**: `ldm_core/ui_colors.py` is generated and gitignored, so a new clone or `git worktree` lacked it, `ui.py` fell back to empty colour codes, and tests asserting ANSI output failed on strings differing only by escapes nobody can see (LDM-#1707).

### Internal

- **Fragment-override harness**: `scripts/verify_fragment_override.py` builds its own fragment collection, overrides its configuration and records what `element_id` actually is -- the one genuinely unverified thing in LDM-#1618, and the measurement that decides whether the module rung can ever fire. Deliberately outside the default gate: it needs a Liferay boot and content it creates over HTTP (LDM-#1714).
- **E2E coverage**: assertions added for the cloud import, the cloud project-ID refusal, the workspace product pin, the product tag and the linked workspace path, in both halves of the verification pair. Each was run against the pre-fix code and observed to fail before being committed -- in one case by constructing a state that does not exist in history, because the obvious pre-fix commit failed for the wrong reason (LDM-#1690, LDM-#1689).
- **Dependencies**: `mcp` 2.1.1 -> 2.2.0 and `ruff` 0.16.6 -> 0.16.7. The `mcp` bump needed a third pin site Dependabot does not know about, which the LDM-#1483 guard caught.

## [v2.22.0-pre.1] - 2026-09-14

Five of the six user-visible items in this release are **restorations**. A single commit --
`ba24c012`, "Refactor cmd_import into modular ImportPipeline" (PR #497, 2026-07-10) --
rebuilt a `project_meta` literal and a workspace-path derivation from scratch and silently
dropped fields on the way. Nothing failed, no test went red, and the losses shipped for
two months. They were found one at a time while fixing the first, then enumerated
mechanically so the set could be closed rather than kept being stumbled into (LDM-#1695).

### Added

- **Workspace Product Pin**: `ldm run` now compares the tag it resolved against the linked workspace's `liferay.workspace.product` and warns when they disagree, offering the pinned tag interactively and proceeding under `-y`. A shared OSGi fragment/override bundle carries `Import-Package` ranges bound to one product line, so a bundle built for `dxp-2026.q3.0` does not resolve on `2026.q3.2` -- and the failure surfaces as an unresolved bundle in the OSGi log at boot, a long way from the tag decision that caused it. Silent on an explicit `-t`, on agreement, and where the workspace has no pin (LDM-#1658).

### Fixed

- **Liferay Cloud Import**: importing or linking an LCP workspace copied **none** of its standalone services and read its code from the repository root rather than the nested `liferay/` workspace, where an LCP repository keeps nothing. Detection ran through a `hasattr` guard naming a method that has never existed at any commit, so it was permanently false; the service scan it gated was also walking one level *above* the repository, so repointing detection alone would still have found nothing. `--cloud-project` was declared on four commands and read by none, with `handlers/cloud.py` falling through to the project directory name -- so `lcp` commands ran against a guessed project. A non-interactive import that cannot determine the ID now refuses with exit `2` rather than guessing (LDM-#1681).
- **Workspace Product Tag**: an imported or linked workspace recorded no `tag` at all, so tag resolution fell through to discovery and the project booted whatever line that returned. The workspace's own `liferay.workspace.product` is read again, along with the portal/DXP flag that decides the image repository. Unlike the original, an explicit `-t` now wins over the pin -- an explicit tag is a decision, not an accident, which is the same rule LDM-#1658 applies (LDM-#1693).
- **Linked Workspace Path**: `ldm link` stopped recording the workspace it linked to, so `ldm monitor <project>` with no path argument refused, and `ldm snapshot` silently dropped the workspace's git origin. `ldm link` itself kept working, which is why this stayed quiet -- it is re-attaching the watcher afterwards that failed (LDM-#1684).
- **Import Rollback**: a failed import into an **existing** project now restores the artifact directories it had already overwritten, instead of leaving them half-written. A brand-new project was always cleaned up; an existing one never was (LDM-#1677).
- **Logging Output**: `logging` records are routed into the trace log at `~/.ldm/last-command.log` instead of raw stderr, so library output no longer interleaves with LDM's own console rendering (LDM-#1669).

### Internal

- **Rollback Allowlist**: narrowed to the one real gap, and the stage-ownership rule it rests on is now asserted rather than described (LDM-#1643).
- **`hasattr` Ratchet**: a dead `hasattr`-guarded branch removed, and an AST check added that fails when such a guard names something defined nowhere under `ldm_core`. `hasattr` around a call is uniquely quiet -- no `AttributeError`, no failing test, nothing for a linter to object to -- and two instances survived a God Object decomposition, a pipeline refactor and a shim cleanup between them. The allowlist is now **empty** (LDM-#1679, LDM-#1681).
- **E2E Coverage**: `scripts/verify_e2e_refactor.{sh,ps1}` gain assertions for the cloud import, the cloud project ID refusal and the workspace product pin. Each was run against the pre-fix commit and observed to fail before being committed; a test that has never failed has not been shown to test anything. The `ldm link` assertion for LDM-#1684 is deliberately deferred and tracked, because `cmd_link` ends in a watcher that never returns (LDM-#1690, LDM-#1689).
- **Environment Setup**: the testing-and-ci skill pointed at `.pytest_venv/bin/pre-commit`, a console script endpoint protection deletes by name, in a venv the developer skill says is not a safe fallback. It now points at `scripts/setup_pre_commit.sh`, which has existed since July and was referenced nowhere (LDM-#1687).

## [v2.21.1] - 2026-09-11

### Added

- **Package Manifest Verification**: `ldm import` now verifies a local or downloaded `.ldmp` manifest before acting on it, and both E2E verification scripts assert the refusal (LDM-#1621).
- **Tag Discovery Canary**: A scheduled workflow exercises tag discovery against the live Docker Hub registry every Monday, so a systemic upstream outage is detectable. Every unit test of discovery mocks the registry, so nothing previously observed a real failure (LDM-#1650).

### Changed

- **Verification Reporting**: A failed platform verification now fails its job. Previously the Windows and macOS arms swallowed the verify script's exit status and reported success while uploading a failure report, manufacturing coverage that did not exist.
- **Compatibility Matrix**: Each Linux distribution gets its own row, every Linux verification arm is published rather than two of five, and the Provider column is derived from the declared environment label.
- **Platform Verification**: Every arm of the multi-OS verification workflow now installs JDK 21; previously none did, which is why the matrix was red on all arms from 2026-09-07 (LDM-#1659).
- **Platform Verification Split**: the Windows arms are removed (GitHub-hosted Windows runners run Windows containers, so a Linux image can never start there) and macOS moves to a separate best-effort workflow, leaving the Linux workflow -- the one that publishes the compatibility matrix -- meaningfully green or red. Windows coverage remains the manually verified PowerShell 5.1 / 7 / WSL2 runs (LDM-#1662).
- **Release Notes**: a patch release now carries its own upgrade-banner highlights instead of repeating the minor series', and the man page documents the full value sets for `--database-mode` and `--search-mode` (LDM-#1663, LDM-#1664).

### Fixed

- **Tag Discovery**: Discovery asked Docker Hub for its *oldest* tags rather than its newest, so `latest`, `--tag-latest`, `qr`, `u`, `nightly` and every `--portal` lookup resolved to a years-old image. This is the principal reason to take this release (LDM-#1647).
- **Stale Tag Fallback**: The bundled `.product_info.json` fallback was two and a half years out of date and contained no quarterly releases, so a discovery failure fell back to an unusable list (LDM-#1648).
- **Withdrawn Tags**: `--release-type u` resolved to `7.4.13-u999`, an upstream placeholder tag whose images are not served. Withdrawn tags are now skipped (LDM-#1649).
- **Rollback on Fatal Error**: A pipeline stage calling `UI.die` bypassed rollback entirely, because `SystemExit` is not an `Exception`. Rollback now runs and the original exit code is preserved (LDM-#1630).
- **Idempotent No-Op**: Exit code 5 -- returned when a non-interactive `ldm run`/`ldm up` finds the project already running -- triggered a rollback as though the run had failed (LDM-#1636).
- **Stage-Owned Rollback**: Each import stage now owns the rollback of the filesystem state it creates, instead of one stage hosting another's cleanup (LDM-#1635).
- **Meta File Validation**: `read_meta` now refuses a meta file that is in neither supported format, rather than silently returning an empty mapping (LDM-#1629).
- **`ldm db stop` Diagnostics**: A failure now names the container and the cause instead of exiting quietly (LDM-#1615).
- **Cascading Default Writes**: A cascading-default write that nothing would ever read is refused rather than silently accepted, and the configuration documentation no longer names paths and command scopes that do not exist (LDM-#1651).
- **Report Header Parsing**: Every verification-report header capture is bounded to its own line, so a blank `Platform:` no longer absorbs the header beneath it (LDM-#1633).
- **Windows PowerShell 5.1**: The verification report's `Platform:` header was empty on Windows PowerShell 5.1, because `$PSVersionTable.OS` arrived in PowerShell 6 (LDM-#1639).
- **Java Version Detection**: `_check_java_version` and the Gradle JVM check required a dotted component, so a General Availability JDK string with none -- `openjdk version "25"` -- matched nothing and was reported as a version *mismatch* for a JDK newer than required (LDM-#1660).
- **Controlled Refusals No Longer Look Like Crashes**: a deliberate `UI.die` inside a pipeline stage printed a full Python traceback on top of its own message, so a clean refusal -- a missing JDK, a port already in use -- was presented to the user as a crash. Introduced in this cycle by LDM-#1630 and not present in v2.21.0 (LDM-#1668).
- **Release Tagging**: the CHANGELOG ratchet introduced in LDM-#1663 had no exemption for the version being released. Because `scripts/release.py` writes the entry stub, commits it and pushes the tag in a single run, the check could never be satisfied at tag time -- it failed `lint-and-test`, which `build` and then `release` depend on, so **`v2.21.1-pre.3` published no binaries**. The rule is now "one release behind": the entry for the current version is exempt, every earlier entry must be populated (LDM-#1673).

### Internal

- **Test Isolation**: `test_fragments.py` mocked the wrong transport, so its tests could open real sockets to a Liferay running on localhost. The full test gate went from 19m40s to roughly 7m as a result (LDM-#1644).
- **Manifest Recovery**: The package-listing recovery path is now driven through a real import rather than asserted in isolation (LDM-#1588).

## [v2.21.1-pre.4] - 2026-09-11

Carries everything in `v2.21.1-pre.3`, which published no release assets (see below).

### Fixed

- **Release Tagging**: the CHANGELOG ratchet introduced in LDM-#1663 had no exemption for the version being released. Because `scripts/release.py` writes the entry stub, commits it and pushes the tag in a single run, the check could never be satisfied at tag time -- it failed `lint-and-test`, which `build` and then `release` depend on, so **`v2.21.1-pre.3` published no binaries**. The rule is now "one release behind": the entry for the current version is exempt, every earlier entry must be populated (LDM-#1673).

## [v2.21.1-pre.3] - 2026-09-11

### Fixed

- **Controlled Refusals No Longer Look Like Crashes**: a deliberate `UI.die` inside a pipeline stage printed a full Python traceback on top of its own message, so a clean refusal -- a missing JDK, a port already in use -- was presented to the user as a crash. Introduced in this cycle by LDM-#1630 and not present in v2.21.0 (LDM-#1668).

### Changed

- **Platform Verification Split**: the Windows arms are removed (GitHub-hosted Windows runners run Windows containers, so a Linux image can never start there) and macOS moves to a separate best-effort workflow, leaving the Linux workflow -- the one that publishes the compatibility matrix -- meaningfully green or red. Windows coverage remains the manually verified PowerShell 5.1 / 7 / WSL2 runs (LDM-#1662).
- **Release Notes**: a patch release now carries its own upgrade-banner highlights instead of repeating the minor series', and the man page documents the full value sets for `--database-mode` and `--search-mode` (LDM-#1663, LDM-#1664).

## [v2.21.1-pre.2] - 2026-09-11

### Fixed

- **Java Version Detection**: `_check_java_version` and the Gradle JVM check required a dotted component, so a General Availability JDK string with none -- `openjdk version "25"` -- matched nothing and was reported as a version *mismatch* for a JDK newer than required (LDM-#1660).

### Changed

- **Platform Verification**: Every arm of the multi-OS verification workflow now installs JDK 21; previously none did, which is why the matrix was red on all arms from 2026-09-07 (LDM-#1659).

## [v2.21.1-pre.1] - 2026-09-10

### Added

- **Package Manifest Verification**: `ldm import` now verifies a local or downloaded `.ldmp` manifest before acting on it, and both E2E verification scripts assert the refusal (LDM-#1621).
- **Tag Discovery Canary**: A scheduled workflow exercises tag discovery against the live Docker Hub registry every Monday, so a systemic upstream outage is detectable. Every unit test of discovery mocks the registry, so nothing previously observed a real failure (LDM-#1650).

### Fixed

- **Tag Discovery**: Discovery asked Docker Hub for its *oldest* tags rather than its newest, so `latest`, `--tag-latest`, `qr`, `u`, `nightly` and every `--portal` lookup resolved to a years-old image. This is the principal reason to take this release (LDM-#1647).
- **Stale Tag Fallback**: The bundled `.product_info.json` fallback was two and a half years out of date and contained no quarterly releases, so a discovery failure fell back to an unusable list (LDM-#1648).
- **Withdrawn Tags**: `--release-type u` resolved to `7.4.13-u999`, an upstream placeholder tag whose images are not served. Withdrawn tags are now skipped (LDM-#1649).
- **Rollback on Fatal Error**: A pipeline stage calling `UI.die` bypassed rollback entirely, because `SystemExit` is not an `Exception`. Rollback now runs and the original exit code is preserved (LDM-#1630).
- **Idempotent No-Op**: Exit code 5 -- returned when a non-interactive `ldm run`/`ldm up` finds the project already running -- triggered a rollback as though the run had failed (LDM-#1636).
- **Stage-Owned Rollback**: Each import stage now owns the rollback of the filesystem state it creates, instead of one stage hosting another's cleanup (LDM-#1635).
- **Meta File Validation**: `read_meta` now refuses a meta file that is in neither supported format, rather than silently returning an empty mapping (LDM-#1629).
- **`ldm db stop` Diagnostics**: A failure now names the container and the cause instead of exiting quietly (LDM-#1615).
- **Cascading Default Writes**: A cascading-default write that nothing would ever read is refused rather than silently accepted, and the configuration documentation no longer names paths and command scopes that do not exist (LDM-#1651).
- **Report Header Parsing**: Every verification-report header capture is bounded to its own line, so a blank `Platform:` no longer absorbs the header beneath it (LDM-#1633).
- **Windows PowerShell 5.1**: The verification report's `Platform:` header was empty on Windows PowerShell 5.1, because `$PSVersionTable.OS` arrived in PowerShell 6 (LDM-#1639).

### Changed

- **Verification Reporting**: A failed platform verification now fails its job. Previously the Windows and macOS arms swallowed the verify script's exit status and reported success while uploading a failure report, manufacturing coverage that did not exist.
- **Compatibility Matrix**: Each Linux distribution gets its own row, every Linux verification arm is published rather than two of five, and the Provider column is derived from the declared environment label.

### Internal

- **Test Isolation**: `test_fragments.py` mocked the wrong transport, so its tests could open real sockets to a Liferay running on localhost. The full test gate went from 19m40s to roughly 7m as a result (LDM-#1644).
- **Manifest Recovery**: The package-listing recovery path is now driven through a real import rather than asserted in isolation (LDM-#1588).

## [v2.21.0] - 2026-09-06

### Added

-

## [v2.21.0-pre.2] - 2026-09-03

### Added

-

## [v2.21.0-pre.1] - 2026-09-03

### Added

-

## [v2.20.0] - 2026-09-02

### Added

-

## [v2.20.0-pre.6] - 2026-09-02

### Added

-

## [v2.20.0-pre.5] - 2026-09-02

### Added

-

## [v2.20.0-pre.4] - 2026-09-02

### Added

-

## [v2.20.0-pre.3] - 2026-09-01

### Added

-

## [v2.20.0-pre.2] - 2026-09-01

### Added

-

## [v2.20.0-pre.1] - 2026-09-01

### Added

-

## [v2.19.0] - 2026-08-31

### Added

-

## [v2.19.0-pre.3] - 2026-08-31

### Added

-

## [v2.19.0-pre.2] - 2026-08-31

### Added

-

## [v2.19.0-pre.1] - 2026-08-29

### Added

-

## [v2.18.0] - 2026-08-28

### Added

-

## [v2.18.0-pre.11] - 2026-08-28

### Added

-

## [v2.18.0-pre.10] - 2026-08-27

### Added

-

## [v2.18.0-pre.9] - 2026-08-27

### Added

-

## [v2.18.0-pre.8] - 2026-08-27

### Added

-

## [v2.18.0-pre.7] - 2026-08-27

### Added

-

## [v2.18.0-pre.6] - 2026-08-27

### Added

-

## [v2.18.0-pre.5] - 2026-08-27

### Added

-

## [v2.18.0-pre.4] - 2026-08-27

### Added

-

## [v2.18.0-pre.3] - 2026-08-27

### Added

-

## [v2.18.0-pre.2] - 2026-08-27

### Added

-

## [v2.18.0-pre.1] - 2026-08-26

### Added

-

## [v2.17.0] - 2026-08-25

### Added

-

## [v2.17.0-pre.3] - 2026-08-25

### Added

-

## [v2.17.0-pre.2] - 2026-08-25

### Added

-

## [v2.17.0-pre.1] - 2026-08-24

### Added

-

## [v2.16.0] - 2026-08-24

### Added

-

## [v2.16.0-pre.3] - 2026-08-24

### Added

-

## [v2.16.0-pre.2] - 2026-08-23

### Added

-

## [v2.16.0-pre.1] - 2026-08-22

### Added

-

## [v2.15.33] - 2026-08-21

### Added

-

## [v2.15.33-pre.3] - 2026-08-21

### Added

-

## [v2.15.33-pre.2] - 2026-08-21

### Added

-

## [v2.15.33-pre.1] - 2026-08-21

### Added

-

## [v2.15.32] - 2026-08-21

### Added

-

## [v2.15.32-pre.1] - 2026-08-21

### Added

-

## [v2.15.31] - 2026-08-20

### Added

-

## [v2.15.31-pre.1] - 2026-08-20

### Added

-

## [v2.15.30] - 2026-08-20

### Added

-

## [v2.15.30-pre.19] - 2026-08-20

### Added

-

## [v2.15.30-pre.18] - 2026-08-20

### Added

-

## [v2.15.30-pre.17] - 2026-08-20

### Added

-

## [v2.15.30-pre.16] - 2026-08-20

### Added

-

## [v2.15.30-pre.15] - 2026-08-20

### Added

-

## [v2.15.30-pre.14] - 2026-08-20

### Added

-

## [v2.15.30-pre.13] - 2026-08-20

### Added

-

## [v2.15.30-pre.12] - 2026-08-20

### Added

-

## [v2.15.30-pre.11] - 2026-08-20

### Added

-

## [v2.15.30-pre.10] - 2026-08-20

### Added

-

## [v2.15.30-pre.9] - 2026-08-20

### Added

-

## [v2.15.30-pre.8] - 2026-08-19

### Added

-

## [v2.15.30-pre.7] - 2026-08-19

### Added

-

## [v2.15.30-pre.6] - 2026-08-19

### Added

-

## [v2.15.30-pre.5] - 2026-08-19

### Added

-

## [v2.15.30-pre.4] - 2026-08-19

### Added

-

## [v2.15.30-pre.3] - 2026-08-19

### Added

-

## [v2.15.30-pre.2] - 2026-08-19

### Added

-

## [v2.15.30-pre.1] - 2026-08-19

### Added

-

## [v2.15.29] - 2026-08-19

### Added

-

## [v2.15.29-pre.18] - 2026-08-18

### Added

-

## [v2.15.29-pre.17] - 2026-08-18

### Added

-

## [v2.15.29-pre.16] - 2026-08-18

### Added

-

## [v2.15.29-pre.15] - 2026-08-18

### Added

-

## [v2.15.29-pre.14] - 2026-08-18

### Added

-

## [v2.15.29-pre.13] - 2026-08-18

### Added

-

## [v2.15.29-pre.12] - 2026-08-18

### Added

-

## [v2.15.29-pre.11] - 2026-08-18

### Added

-

## [v2.15.29-pre.10] - 2026-08-18

### Added

-

## [v2.15.29-pre.9] - 2026-08-18

### Added

-

## [v2.15.29-pre.8] - 2026-08-18

### Added

-

## [v2.15.29-pre.7] - 2026-08-18

### Added

-

## [v2.15.29-pre.6] - 2026-08-18

### Added

-

## [v2.15.29-pre.5] - 2026-08-18

### Added

-

## [v2.15.29-pre.4] - 2026-08-18

### Added

-

## [v2.15.29-pre.3] - 2026-08-18

### Added

-

## [v2.15.29-pre.2] - 2026-08-18

### Added

-

## [v2.15.29-pre.1] - 2026-08-18

### Added

-

## [v2.15.28] - 2026-08-18

### Added

-

## [v2.15.28-pre.6] - 2026-08-18

### Added

-

## [v2.15.28-pre.5] - 2026-08-18

### Added

-

## [v2.15.28-pre.4] - 2026-08-15

### Added

-

## [v2.15.28-pre.3] - 2026-08-14

### Added

-

## [v2.15.28-pre.2] - 2026-08-14

### Added

-

## [v2.15.28-pre.1] - 2026-08-14

### Added

-

## [v2.15.27] - 2026-08-11

### Added

-

## [v2.15.27-pre.4] - 2026-08-11

### Added

-

## [v2.15.27-pre.3] - 2026-08-10

### Added

-

## [v2.15.27-pre.2] - 2026-08-10

### Added

-

## [v2.15.27-pre.1] - 2026-08-07

### Added

-

## [v2.15.26] - 2026-08-07

### Added

-

## [v2.15.26-pre.10] - 2026-08-06

### Added

-

## [v2.15.26-pre.9] - 2026-08-06

### Added

-

## [v2.15.26-pre.8] - 2026-08-05

### Added

-

## [v2.15.26-pre.7] - 2026-08-05

### Added

-

## [v2.15.26-pre.6] - 2026-08-04

### Added

-

## [v2.15.26-pre.5] - 2026-08-04

### Added

-

## [v2.15.26-pre.4] - 2026-08-04

### Added

-

## [v2.15.26-pre.3] - 2026-08-04

### Added

-

## [v2.15.26-pre.2] - 2026-08-03

### Added

-

## [v2.15.26-pre.1] - 2026-08-03

### Added

-

## [v2.15.25] - 2026-08-03

### Added

-

## [v2.15.25-pre.14] - 2026-07-31

### Added

-

## [v2.15.25-pre.13] - 2026-07-31

### Added

-

## [v2.15.25-pre.12] - 2026-07-31

### Added

-

## [v2.15.25-pre.11] - 2026-07-31

### Added

-

## [v2.15.25-pre.10] - 2026-07-31

### Added

-

## [v2.15.25-pre.9] - 2026-07-30

### Added

-

## [v2.15.25-pre.8] - 2026-07-30

### Added

-

## [v2.15.25-pre.7] - 2026-07-30

### Added

-

## [v2.15.25-pre.6] - 2026-07-30

### Added

-

## [v2.15.25-pre.5] - 2026-07-30

### Added

-

## [v2.15.25-pre.4] - 2026-07-29

### Added

-

## [v2.15.25-pre.3] - 2026-07-29

### Added

-

## [v2.15.25-pre.1] - 2026-07-29

### Added

-

## [v2.15.23] - 2026-07-29

### Added

-

## [v2.15.23-pre.9] - 2026-07-29

### Added

-

## [v2.15.23-pre.8] - 2026-07-28

### Added

-

## [v2.15.23-pre.7] - 2026-07-28

### Added

-

## [v2.15.23-pre.6] - 2026-07-28

### Added

-

## [v2.15.23-pre.5] - 2026-07-28

### Added

-

## [v2.15.23-pre.4] - 2026-07-27

### Added

-

## [v2.15.23-pre.3] - 2026-07-27

### Added

-

## [v2.15.23-pre.2] - 2026-07-27

### Added

-

## [v2.15.23-pre.1] - 2026-07-27

### Added

-

## [v2.15.22] - 2026-07-27

### Added

-

## [v2.15.22-pre.25] - 2026-07-26

### Added

-

## [v2.15.22-pre.24] - 2026-07-26

### Added

-

## [v2.15.22-pre.14] - 2026-07-23

### Added

-

## [v2.15.22-pre.13] - 2026-07-23

### Added

-

## [v2.15.22-pre.12] - 2026-07-23

### Added

-

## [v2.15.22-pre.11] - 2026-07-23

### Added

-

## [v2.15.22-pre.10] - 2026-07-23

### Added

-

## [v2.15.22-pre.9] - 2026-07-23

### Added

-

## [v2.15.22-pre.8] - 2026-07-22

### Added

-

## [v2.15.22-pre.7] - 2026-07-22

### Added

-

## [v2.15.22-pre.6] - 2026-07-22

### Added

-

## [v2.15.22-pre.5] - 2026-07-22

### Added

-

## [v2.15.22-pre.4] - 2026-07-22

### Added

-

## [v2.15.22-pre.3] - 2026-07-22

### Added

-

## [v2.15.22-pre.2] - 2026-07-22

### Added

-

## [v2.15.22-pre.1] - 2026-07-21

### Added

-

## [v2.15.21] - 2026-07-21

### Added

-

## [v2.15.21-pre.2] - 2026-07-21

### Added

-

## [v2.15.21-pre.1] - 2026-07-21

### Added

-

## [v2.15.20] - 2026-07-20

### Added

-

## [v2.15.19-pre.8] - 2026-07-20

### Added

-

## [v2.15.19-pre.8] - 2026-07-20

### Added

-

## [v2.15.19-pre.7] - 2026-07-20

### Added

-

## [v2.15.19-pre.5] - 2026-07-19

### Added

-

## [v2.15.19-pre.4] - 2026-07-17

### Added

-

## [v2.15.19-pre.3] - 2026-07-17

### Added

-

## [v2.15.19-pre.2] - 2026-07-17

### Added

-

## [v2.15.19-pre.1] - 2026-07-16

### Added

-

## [v2.15.18] - 2026-07-16

### Added

-

## [v2.15.18-pre.12] - 2026-07-16

### Added

-

## [v2.15.18-pre.11] - 2026-07-16

### Added

-

## [v2.15.16-pre.11] - 2026-07-14

### Fixed

- **PowerShell 5.1 Compatibility**: Set `$ErrorActionPreference = "Continue"` in the E2E verification script to prevent fatal `NativeCommandError` exceptions on Windows PowerShell 5.1 when LDM or Docker writes to stderr.
- **PowerShell String Parsing**: Fixed a variable reference parse error in the verification script where `$LASTEXITCODE:` was incorrectly interpreted as a drive reference; replaced with `${LASTEXITCODE}:`.
- **Windows Port Checks**: Updated `infra-setup` to check wildcard IP `0.0.0.0` for port availability on Windows, resolving false-positive port conflict errors when Docker Desktop binds on all interfaces.

## [v2.15.16-pre.10] - 2026-07-13

### Added

- **`ldm link` Subcommand** (Issue #547): Introduced `ldm link` as the new canonical command for linking a local Liferay Workspace to an LDM project. The previous `ldm init-from` command is now a supported legacy alias.
- **`ldm clone` Subcommand** (Issue #548): Introduced `ldm clone` for cloning a remote Git repository and initializing an LDM project in one step. `ldm import` is now restricted to `.ldmp` data packages only.
- **Post-Upgrade Release Notes Banner** (Issue #550): After a successful `ldm system upgrade`, LDM now displays a "What's New" banner summarising key changes in the new version on the next command run.

### Fixed

- **SSH Git URL Compatibility**: Resolved a URL parsing issue where SSH-style Git URLs (e.g., `git@github.com:org/repo.git`) were incorrectly rejected during `ldm clone`.
- **Non-TTY Banner Check**: The post-upgrade banner is now suppressed in non-interactive (headless) environments to avoid corrupting CI output.
- **Windows Path Resolution Safety**: Fixed edge cases where Windows-style path separators caused workspace path resolution failures.

## [v2.15.16-pre.9] - 2026-07-13

### Fixed

- **Snapshot Failure Handling**: `ldm snapshot` and `ldm package` now cleanly fail and remove partial/empty output files when the underlying database dump command exits with a non-zero code, preventing corrupted snapshots from being silently retained.

## [v2.15.16-pre.8] - 2026-07-13

### Fixed

- **E2E PowerShell Cleanup**: Wrapped all E2E verification script cleanup steps in a dedicated `Invoke-Cleanup` helper function to prevent native command exceptions from aborting cleanup on Windows.

## [v2.15.16-pre.7] - 2026-07-13

### Fixed

- **Windows File Locking Typo**: Corrected a `msvcrt` locking mode attribute typo (`LK_NBND` → `LK_NBLCK`) that caused intermittent file lock failures on Windows during concurrent operations.
- **E2E Script Encoding**: Saved `verify_e2e_refactor.ps1` with UTF-8 BOM encoding to ensure correct parsing by Windows PowerShell 5.1.

## [v2.15.16-pre.6] - 2026-07-13

### Fixed

- **WSL Deadlock Resolution**: Added a configurable `run_command` timeout and resolved WSL-specific process deadlocks caused by blocking stdin reads in subprocess calls.
- **PowerShell 5.1 Compatibility**: Disabled `$PSNativeCommandUseErrorActionPreference` in the E2E verification script for Windows PowerShell 5.1 compatibility.

## [v2.15.16-pre.5] - 2026-07-13

### Fixed

- **Database Data Loss Prevention**: Fixed a critical vulnerability where stopping a project while a database volume snapshot was in progress could result in partial or corrupted data. LDM now coordinates a safe shutdown before any volume dehydration.

### Added

- **`ldm db start` / `ldm start` Alias**: Added `ldm db start` to start only the database container without booting the full Liferay stack. The bare `ldm start` keyword is also routed as an alias.
- **E2E Property Override Cascade Checks**: Extended the E2E verification suite to validate the 5-layer properties override cascade, `--reset-properties`, and `ldm db query` behaviours.

## [v2.15.16-pre.4] - 2026-07-10

### Added

- **Extended E2E Test Coverage**: Added unit and E2E tests for log export, `ldm wait` milestone reporting, and trace log (`last-command.log`) integration.

## [v2.15.16-pre.3] - 2026-07-10

### Changed

- **Dependency Bumps**: Updated `psutil`, `keyring`, `mypy`, `ruff`, and `mkdocs-material` to latest compatible versions. Updated GitHub Actions dependencies.

## [v2.15.16-pre.2] - 2026-07-10

### Added

- **Improved Wait UX and Milestone Reporting**: `ldm wait` now displays progressive milestone markers (Container Health → OSGi Ready → HTTP Ready) with elapsed time, giving clear feedback during long Liferay startup sequences.

## [v2.15.16-pre.1] - 2026-07-10

### Added

- **Global `last-command.log` Trace File**: LDM now writes a persistent `last-command.log` trace file capturing the full output of the most recent command. This file is included in diagnostic bundles (`ldm system doctor --bundle`) to aid support and debugging.

## [v2.15.15] - 2026-07-08

### Added

-

## [v2.15.14] - 2026-07-08

### Added

-

## [v2.15.13] - 2026-07-08

### Added

-

## [v2.15.12] - 2026-07-08

### Added

-

## [v2.15.11] - 2026-07-08

### Added

-

## [v2.15.10] - 2026-07-08

### Added

-

## [v2.15.9] - 2026-07-08

### Added

-

## [v2.15.8] - 2026-07-08

### Added

-

## [v2.15.7] - 2026-07-08

### Added

-

## [v2.15.6] - 2026-07-08

### Added

-

## [v2.15.5] - 2026-07-08

### Added

-

## [v2.15.4] - 2026-07-07

### Added

-

## [v2.15.3] - 2026-07-07

### Added

-

## [v2.15.2] - 2026-07-07

### Added

-

## [v2.15.1] - 2026-07-07

### Added

-

## [v2.15.0] - 2026-07-07

### Added

-

## [v2.14.4] - 2026-07-07

### Added

-

## [v2.14.3] - 2026-07-07

### Added

-

## [v2.14.2] - 2026-07-07

### Added

-

## [v2.14.1] - 2026-07-07

### Added

-

## [v2.14.0] - 2026-07-06

### Added

-

## [v2.13.0] - 2026-07-06

### Added

-

## [v2.12.2] - 2026-07-06

### Added

-

## [v2.12.1] - 2026-07-06

### Added

-

## [v2.12.0] - 2026-07-06

### Added

-

## [v2.11.85] - 2026-07-03

### Added

-

## [v2.11.84] - 2026-07-03

### Added

-

## [v2.11.83] - 2026-07-03

### Added

-

## [v2.11.82] - 2026-07-03

### Added

-

## [v2.11.81] - 2026-07-02

### Added

-

## [v2.11.80] - 2026-07-02

### Added

-

## [v2.11.79] - 2026-07-02

### Added

-

## [v2.11.78] - 2026-07-02

### Added

-

## [v2.11.77] - 2026-07-02

### Added

-

## [v2.11.76] - 2026-07-02

### Added

-

## [v2.11.74] - 2026-07-01

### Added

-

## [v2.11.73] - 2026-07-01

### Added

-

## [v2.11.72] - 2026-07-01

### Added

-

## [v2.11.71] - 2026-07-01

### Added

-

## [v2.11.70] - 2026-07-01

### Added

-

## [v2.11.69-pre.4] - 2026-06-30

### Added

-

## [v2.11.69-pre.3] - 2026-06-30

### Added

- Added Shared Database Mode (`use_shared_db`) supporting `--global` setting to host multiple projects on a single database container.
- Throttled database connection pool sizes (`maxActive=15`, `minIdle=2`, `maxIdle=5`) to lower default stack RAM footprints.
- Capped Elasticsearch memory allocation (512MB heap limit) and constrained CPU threads (`processors=1`).
- Implemented SHA256-based smart cache volume hydration to bypass redundant document library asset extractions.
- Added comprehensive technical walkthrough documentation in `docs/explanation/faq.md` covering resource optimization, pre-baked seed packages, and sharing tunnels.

### Fixed

- Resolved missing `manager` attribute bug in `ldm fix-hosts` command.

## [v2.11.68] - 2026-06-29

### Added

-

## [v2.11.67] - 2026-06-29

### Added

-

## [v2.11.66] - 2026-06-29

### Added

-

## [v2.11.65] - 2026-06-29

### Added

-

## [v2.11.64] - 2026-06-29

### Added

-

## [v2.11.63] - 2026-06-29

### Added

-

## [v2.11.62] - 2026-06-29

### Added

-

## [v2.11.61] - 2026-06-29

### Added

-

## [v2.11.60] - 2026-06-29

### Added

-

## [v2.11.59] - 2026-06-26

### Added

-

## [v2.11.58] - 2026-06-26

### Added

-

## [v2.11.57] - 2026-06-26

### Added

-

## [v2.11.56] - 2026-06-26

### Added

-

## [v2.11.55] - 2026-06-25

### Added

-

## [v2.11.54] - 2026-06-25

### Added

-

## [v2.11.53] - 2026-06-25

### Added

-

## [v2.11.52] - 2026-06-24

### Added

- Added support for immediate search reindexing on running containers via OSGi Gogo telnet command.

## [v2.11.51] - 2026-06-24

### Added

-

## [v2.11.50] - 2026-06-24

### Added

-

## [v2.11.49] - 2026-06-24

### Added

-

## [v2.11.48] - 2026-06-24

### Added

-

## [v2.11.47] - 2026-06-24

### Added

-

## [v2.11.46] - 2026-06-24

### Added

-

## [v2.11.45] - 2026-06-24

### Added

-

## [v2.11.44] - 2026-06-24

### Added

-

## [v2.11.43] - 2026-06-24

### Added

-

## [v2.11.42] - 2026-06-24

### Added

-

## [v2.11.41] - 2026-06-23

### Added

-

## [v2.11.40] - 2026-06-23

### Added

-

## [v2.11.39] - 2026-06-23

### Added

-

## [v2.11.38] - 2026-06-23

### Added

-

## [v2.11.37] - 2026-06-23

### Added

- Added automated resolution for project registry collisions, including auto-cleaning stale paths, interactive prompts, and the `--overwrite-registry` CLI flag.

## [v2.11.35] - 2026-06-23

### Added

- Added `--auto-install-lfr-tunnel` command-line argument and `lfr_tunnel_bin` / `lfr_tunnel_install_cmd` settings to configure custom paths or commands for the `lfr-tunnel` binary.
- Added mapping and propagation of global configuration preferred admin user details (e.g. `admin_password`, `admin_first_name`, etc.) directly into target `portal-ext.properties`.

### Fixed

- Fixed `--tag-latest` and `--tag-prefix` to correctly override the project's locally stored metadata tag during run commands.
- Fixed subprocess invocation to use `encoding="utf-8"`, preventing `UnicodeDecodeError` exceptions on Windows environments under non-UTF-8 locale encodings.

## [v2.11.34] - 2026-06-23

### Added

- Added `--leave-running` option for the `import` command to keep the running project active and abort the import cleanly.

### Changed

- Automatically stop running projects in non-interactive/yes (`-y`) mode during `import` commands.

## [v2.11.33] - 2026-06-23

### Added

- Added warning check when running LDM commands directly from the Home directory (CWD is `~`) to prevent folder clutter.
- Documented database container online requirements for `.ldmp` package exports (with AICA CI case study details in `DATA_MANAGEMENT.md`).
- Consolidated `--stop-running` flag support from the pre-release.

## [v2.11.32] - 2026-06-23

### Added

- Skipped due to pre-squash release tag mismatch.

## [v2.11.32-pre.1] - 2026-06-23

### Added

- Added `--stop-running` flag to `ldm import` command to automatically stop a running instance.

## [v2.11.31] - 2026-06-22

### Added

- Support for custom quickstart templates overrides via `~/.ldm_templates.json`.
- Automatic tunnel sharing exposure under `ldm import` when the `--share` flag is passed.
- Robust unit test coverage for package commands and template overrides.

### Fixed

- Typo in workspace quickstart test patching (`AssetsService` -> `AssetService`).
- Mock manager sharing helper verification in unit tests.
- Standalone package export command (`ldm package`) snapshot listing and dynamic test path assertions.

## [v2.11.21] - 2026-06-20

### Added

-

## [v2.11.20] - 2026-06-20

### Added

- Added explicit container naming (e.g. `[project_name]-lfr-tunnel`) for the `lfr-tunnel-docker` sidecar service to improve clean container teardown.
- Persisted `tunnel_container_name` in project metadata and included it in the `ldm status` diagnostics display.

## [v2.11.19] - 2026-06-20

### Added

- Added automatic Liferay portal proxy configuration (`web.server.host`, `web.server.https.port`, and `web.server.protocol` in `portal-ext.properties`) when sharing a project via standard tunnel.

### Fixed

- Added automatic cleanup of previous `portal-ext.properties` proxy/tunnel overrides when neither sharing nor SSL proxy is active.

## [v2.11.18] - 2026-06-20

### Added

- Added `--share-inspector` option to `ldm run` command.
- Added `--inspector` option to `ldm share start` subcommand.

### Changed

- Made the tunnel inspector dashboard opt-in and bound it to `127.0.0.1` inside the container by default (no exposed port `4040` unless opted in).
- Cleaned the local host-side `.env` configuration files of the `LFT_INSPECTOR_BIND` setting.

## [v2.11.17] - 2026-06-19

### Added

- Mapped port `4040` for the `lfr-tunnel` container sidecar to allow host machine access to the web inspector dashboard.
- Added support and automatic `.env` initialization for `LFT_INSPECTOR_BIND` binding address overrides.

## [v2.11.16] - 2026-06-19

### Added

- Added support for resolving and printing public tunnel URLs when using share/expose providers.
- Added support for `.env` overrides (`LFT_SUBDOMAIN`, `LFT_CLIENT_TOKEN`, and `LFT_SERVER_URL`) for the tunnel container.

## [v2.11.15] - 2026-06-19

### Added

- **Custom share image flags**: Added `--share-image` (to `ldm run`) and `--image` (to `ldm share start`) CLI flags to specify custom tunnel Docker image sources.

### Fixed

- **lfr-tunnel Docker image namespace**: Updated default sidecar namespace from `peterrichards` to `peterjrichards` to match the official container repository.

## [v2.11.14] - 2026-06-19

### Added

- **Integrated lfr-tunnel-docker Compose Service**: Added support for running the containerized `lfr-tunnel` client as a service sidecar directly inside the generated `docker-compose.yml` stack.
- **EDR & SentinelOne Bypass**: Encapsulating the client inside the Docker runtime space prevents host-native Go binary blockages.
- **Resource Optimization**: Imposed minimal CPU (`0.10` limits, `0.05` reservations) and memory (`50M` limits, `20M` reservations) constraints on the sidecar service.
- **Host Header & Redirection**: Directly routes external subdomain traffic internally to Tomcat at `http://liferay:8080`, facilitating correct absolute URL redirects.

## [v2.11.9] - 2026-06-15

### Fixed

- Resolved LDM self-upgrade failures due to unauthenticated GitHub API rate limiting by implementing a fallback check via HTML redirect.

## [v2.11.5] - 2026-06-10

### Added

- **lfr-tunnel Integration**: Integrated `lfr-tunnel` host-side Go client for wildcard subdomain routing (`*.lfr-demo.se` and `*.lfr-demo.online`).
- **Unified Tunnel Provider Namespace**: Added `ldm share` subcommands (`start`, `status`, `stop`) to manage sharing tunnels under a single interface.
- **Automated Container Sharing**: Integrated `--share`, `--share-subdomain`, and `--share-provider` flags into `ldm run` to automatically boot the sharing tunnel once Liferay is healthy.
- **Expose Legacy Support**: Mapped the legacy `--expose` flag as a backward-compatible alias for `--share --share-provider ngrok`.

## [v2.11.4] - 2026-06-10

### Added

- **Directory Deletion Safety Validator**: Integrated JIT validation in `safe_rmtree` to prevent accidental deletion of git repository roots, system directories, CWD, user home directories, and LDM source files.
- **Ngrok Tunneling Integration**: Embedded Ngrok tunneling directly into the local LDM stack to facilitate seamless remote testing of client extensions (#27).
- **Secrets Prevention Scanner**: Configured pre-commit secrets detection with Yelp's `detect-secrets` hook and baseline configurations (#36).
- **OSGi State Persistence**: Added support for persisting OSGi state across container lifecycles (#28).

### Fixed

- **CWD FileNotFoundError Bug**: Resolved a CLI crash when running commands (like `ldm list`) inside a directory that has been deleted.
- **CSP Compliance**: Removed inline styles and `<style>` tags from the developer dashboard to prevent Content Security Policy violations (#37).

## [v2.11.4-pre.1] - 2026-06-04

### Added

-

## [v2.11.3] - 2026-06-04

### Added

- **Video Showcase**: Added a new video showcase to the documentation (`docs/showcase/`) featuring HTML5 video demonstrations of Fast Provisioning, Cloud Hydration, and Snapshots & Restoration with full text transcripts for SEO and accessibility (Fixes #21).

### Fixed

- **Port Allocation Conflict**: Resolved a bug in the proxy infrastructure where fallback logic could mistakenly assign the same available port (e.g., 1024) to multiple services (like HTTP and HTTPS) if the host's ports were already occupied and the first fallback port had not yet been bound (Fixes #21).

## [v2.11.2] - 2026-06-03

### Fixed

- **Windows PowerShell Input Prompt Hang**: Refactored `UI.ask` to use native `input(prompt)` on Windows (`sys.platform == "win32"`) with a clean ASCII-only fallback prompt, preventing console host queue blocking and allowing user inputs and Ctrl+C abort sequences to process correctly in PowerShell and cmd.exe.

## [v2.11.1] - 2026-06-03

### Fixed

- **Windows Console Unicode Output**: Added `isinstance(str)` guard to `UI._print` encoding pre-check to prevent `TypeError` when stdout is mocked, and ensures emoji symbols (e.g. `❌`) fall back to ASCII equivalents (`[X]`) on consoles that cannot encode UTF-8.
- **`system fix-hosts` CLI Registration**: Registered the missing `fix-hosts` subcommand under `system_subparsers` in the CLI parser. Previously, `ldm system fix-hosts --help` caused argparse to exit with code 2, failing the WSL2 E2E Sudo Guard verification.
- **SIGPIPE Broken Pipe Traceback**: Restored the default OS-level `SIGPIPE` signal handler (`SIG_DFL`) on Unix/macOS at startup. Python's override was causing `BrokenPipeError: [Errno 32] Broken pipe` tracebacks when `ldm` output was piped to tools like `grep -q` that exit early.
- **Pre-commit Hook Python Resolution**: Added `scripts/run_python.sh` portable resolver so pre-commit hooks use `.venv/bin/python3` when available (local dev) and fall back to system `python3` (CI), preventing hook failures caused by Homebrew Python taking priority on macOS.

## [v2.11.0] - 2026-06-03

### Added

- Proactive remote Liferay tag validation against the releases.json endpoint.
- Automated cleanup of remote pre-release tags upon pull request merge.

## [v2.11.0-pre.2] - 2026-06-03

### Added

- Documented branching and tagging rules in CONTRIBUTING.md.

## [v2.11.0-pre.1] - 2026-06-02

### Added

- **CLI Namespacing**: Restructured flat commands into logical namespaces (`ldm infra`, `ldm cloud`, `ldm config`, `ldm system`) for improved discoverability. All legacy flat commands remain fully supported as transparent aliases (e.g. `ldm prune` → `ldm system prune`).
- **`--open` switch on `ldm run`**: Automatically launches the project URL in your system browser after startup completes.
- **`--scale` switch on `ldm run`**: Boot a scaled multi-replica stack in a single command (e.g. `ldm run demo --scale liferay=2`), bypassing the separate `ldm scale` step.
- **`ldm logs --instance N` / `-i N`**: Target a specific replica of a scaled service directly (e.g. `ldm logs demo liferay --instance 2`). Routes to `docker logs` for exact container targeting.
- **Container naming pattern in metadata**: `ldm scale` now persists `container_name_pattern_{service}` to project metadata, enabling O(1) replica name resolution without a `docker ps` lookup.
- **Updated man page and CLI reference**: Full documentation of all namespaced commands, new switches, backward-compatibility table, and `--instance` usage guide.

## [v2.10.27] - 2026-06-02

### Changed

- Moved fine-grained inner-loop file sync, monitoring, archiving, and database wiping logs to `UI.detail` (visible only via `--verbose`/`-v`) to streamline CLI Developer Experience (DX).

## [v2.10.26] - 2026-06-02

### Added

- Added a dedicated third-party tool dependencies guide ([THIRD_PARTY_TOOLS.md](./docs/reference/third_party_tools.md)) detailing mandatory/optional status, purposes, and impacts of missing dependencies.

### Changed

- Deprecated legacy `nc`/`ncat` (netcat/nmap) diagnostic checks and retired related warnings and installation instructions, as log-level sync is now handled natively via Log4j2 file hot-reloading.

## [v2.10.25] - 2026-06-02

### Added

- **Liferay Cloud Golden Path Hydration**: Automated database extraction, flattening, SQL scrubbing, and volume synchronization.
- **PostgreSQL Restoration Hardening**: Complete wipe mechanism including Large Objects and UNIX socket retries, and high-performance streaming database import.
- **Self-Tuning JVM & Search Indexing**: Automated code cache and heap scaling during reindexing, and real-time indexing progress spinner.
- **Smart Store Detection**: Automatically detects and switches between FileSystemStore and AdvancedFileSystemStore configurations.
- **Smart Volume Naming**: Bypasses Docker Compose prefixing lag and naming mismatches via explicit Named Volume properties.
- **CI/CD Hardening**: Configured shellcheck using system binary to ensure stable GitHub Action runs.
- **Local Dev Hardening**: Added `/modern-intranet/` to gitignore to prevent accidental credential and database leaks.

## [v2.10.24] - 2026-06-01

### Added

-

## [v2.10.23] - 2026-06-01

### Added

-

## [v2.10.22] - 2026-06-01

### Added

-

## [v2.10.21] - 2026-06-01

### Added

-

## [v2.10.20] - 2026-06-01

### Added

-

## [v2.10.19] - 2026-06-01

### Added

-

## [v2.10.18] - 2026-06-01

### Added

-

## [v2.10.17] - 2026-06-01

### Added

-

## [v2.10.16] - 2026-06-01

### Added

-

## [v2.10.15] - 2026-06-01

### Added

-

## [v2.10.14] - 2026-06-01

### Added

-

## [v2.10.13] - 2026-06-01

### Added

-

## [v2.10.12] - 2026-06-01

### Added

-

## [v2.10.11] - 2026-06-01

### Added

-

## [v2.10.10] - 2026-06-01

### Added

-

## [v2.10.9] - 2026-06-01

### Added

-

## [v2.10.8] - 2026-06-01

### Added

-

## [v2.10.7] - 2026-06-01

### Added

-

## [v2.10.6] - 2026-06-01

### Added

-

## [v2.10.5] - 2026-06-01

### Added

-

## [v2.10.4] - 2026-06-01

### Added

-

## [v2.10.3] - 2026-06-01

### Added

-

## [v2.10.2] - 2026-06-01

### Added

-

## [v2.10.1] - 2026-06-01

### Added

-

## [v2.10.0] - 2026-05-31

### Added

-

## [v2.9.9] - 2026-05-31

### Added

-

## [v2.9.8] - 2026-05-31

### Added

-

## [v2.9.7] - 2026-05-31

### Added

-

## [v2.9.6] - 2026-05-31

### Added

-

## [v2.9.5] - 2026-05-31

### Added

-

## [v2.9.4] - 2026-05-31

### Added

-

## [v2.9.3] - 2026-05-31

### Added

-

## [v2.9.2] - 2026-05-31

### Added

-

## [v2.9.1] - 2026-05-31

### Added

-

## [v2.9.0] - 2026-05-31

### Added

-

## [v2.8.39] - 2026-05-29

### Added

-

## [v2.8.38] - 2026-05-28

### Added

-

## [v2.8.37] - 2026-05-28

### Added

-

## [v2.8.36] - 2026-05-27

### Added

-

## [v2.8.35] - 2026-05-27

### Added

-

## [v2.8.34] - 2026-05-27

### Added

-

## [v2.8.33] - 2026-05-27

### Added

-

## [v2.8.32] - 2026-05-27

### Added

-

## [v2.8.31] - 2026-05-27

### Added

-

## [v2.8.30] - 2026-05-27

### Added

-

## [v2.8.29] - 2026-05-27

### Added

-

## [v2.8.28] - 2026-05-27

### Added

-

## [v2.8.27] - 2026-05-27

### Added

-

## [v2.8.26] - 2026-05-27

### Added

-

## [v2.8.25] - 2026-05-27

### Added

-

## [v2.8.24] - 2026-05-27

### Added

-

## [v2.8.23] - 2026-05-27

### Added

-

## [v2.8.22] - 2026-05-27

### Added

-

## [v2.8.21] - 2026-05-27

### Added

-

## [v2.8.20] - 2026-05-27

### Added

-

## [v2.8.19] - 2026-05-27

### Added

-

## [v2.8.18] - 2026-05-27

### Added

-

## [2.7.28] - 2026-05-21

### Fixed

- **Port Mapping Verification**: Fixed a hardcoded port issue in the terminal output where LDM would always report `http://localhost:8080` for local access, even when a custom `--port` (like `8082` in E2E tests) was configured.

## [2.7.27] - 2026-05-21

### Fixed

- **E2E Script Adjustments**: Updated the verification script to skip the behavioral sudo guard check in CI, matching LDM's CI root allowance.
- **Workflow Dependencies**: Added `which` to the Fedora verification job to support script-level path discovery.

## [2.7.26] - 2026-05-21

### Fixed

- **CI Test Stability**: Updated security policy tests to correctly account for the `GITHUB_ACTIONS` environment, fixing a false-positive failure in CI.
- **Workflow Resilience**: Hardened system dependency installation in the verification workflow. Now uses `python3-full` and `hostname` to ensure all platforms have necessary tools for automated testing.

## [2.7.25] - 2026-05-21

### Fixed

- **CI Root Execution**: LDM now automatically allows root execution when `GITHUB_ACTIONS=true` is detected. This prevents security warnings from corrupting output slugs in CI environments.
- **Workflow Dependencies**: Added missing system packages (`python3-venv`, `hostname`) to the new verification workflow to ensure smooth execution on Fedora and Ubuntu runners.

## [2.7.24] - 2026-05-21

### Fixed

- **JVM Argument Deduplication**: Fixed a critical bug in the JVM options parser that caused `-Xms` (initial heap) and `-Xmx` (max heap) to collide, resulting in JVM initialization failures in resource-constrained environments.

## [2.7.23] - 2026-05-21

### Added

- **Lean JVM Profile**: Introduced a resource-optimized JVM profile (2GB heap) for constrained environments.
- **Automatic CI Optimization**: LDM now automatically switches to the Lean profile when it detects a GitHub Actions environment, ensuring reliable Liferay boots on standard 7GB runners.
- **`--lean` Flag**: Added a manual flag to `run` and `import` for users on low-memory local machines.

## [2.7.22] - 2026-05-21

### Fixed

- **Intelligent `ldm env`**: Fixed a discrepancy where hitting "Enter" at the environment prompt would save but not apply shell variables.
- **Unattended Environment Sync**: Enabled `ldm env <project> -y` to automatically synchronize all passthrough shell variables (e.g. AI keys) without requiring explicit arguments, significantly easing CI automation.

## [2.7.21] - 2026-05-21

### Fixed

- **Polished DNS Output**: Cleaned up the pre-flight hostname verification to suppress redundant manual fix suggestions when multiple subdomains are missing. LDM now provides a concise, unified summary before offering the automated `/etc/hosts` fix.

## [2.7.20] - 2026-05-21

### Fixed

- **Polished Upgrade Errors**: Improved the error handling in `ldm upgrade` to provide user-friendly messages when elevated privilege requests fail, replacing raw command strings with actionable advice.

## [2.7.19] - 2026-05-21

### Added

- **Comprehensive Project Rollback**: Enhanced the atomic initialization logic to ensure failed brand-new projects are not only deleted from disk but also removed from the global registry.
- **Improved Workspace Cleanup**: `ldm import` now proactively cleans up the temporary extraction directory and its parent `.ldm_temp` folder on completion or failure.

## [2.7.18] - 2026-05-21

### Added

- **Atomic Project Initialization**: Implemented a "Commit/Rollback" pattern for `ldm run` and `ldm import`. If a brand-new project fails to initialize (e.g., due to DNS errors or build failures), LDM now automatically cleans up the half-baked directory to prevent inconsistent project states.
- Enhanced `ldm import` with the shared **Intelligent Subdomain Fixing** engine, ensuring consistency with the `run` command.

## [2.7.17] - 2026-05-21

### Fixed

- Fixed `ldm fix-hosts` to correctly fallback to treating the target as a direct hostname if no matching project is found.
- Hardened `_apply_hosts_fix` to prevent adding empty configuration blocks to `/etc/hosts`.
- Improved `check_hostname` to verify that domains resolve to local IPs, preventing false-positive resolution reports for remote addresses.

## [2.7.16] - 2026-05-21

### Fixed

- Fixed `ldm scale` command failing in non-interactive environments when the project was already running.

## [2.7.15] - 2026-05-21

### Documentation

- Formally documented the **Environment Variable Forwarding** logic in `README.md`, covering `LDM_` prefix stripping, automatic AI passthrough, and service-specific targeting.
- Documented the **Automatic Volume Hardening** behavior for macOS external drives.

## [2.7.14] - 2026-05-21

### Changed

- **Refactored Environment Forwarding**: Consolidated global and service-specific variable logic. LDM now supports:
  - **`LDM_` Strip-Forwarding**: Global variables (e.g. `LDM_VAR=xxx`) are forwarded to all containers with the prefix removed (`VAR=xxx`).
  - **Unified Passthrough**: Liferay Cloud and AI provider keys (`OPENAI_`, `GEMINI_`, etc.) are automatically forwarded as-is.
  - **Custom Passthrough**: Users can now extend the passthrough list by setting `LDM_FORWARD_PREFIXES` (comma-separated) on the host.

## [2.7.13] - 2026-05-21

### Added

- **Flexible `ldm deploy`**: Now accepts optional specific services or file paths (JAR, WAR, ZIP). ZIP files are intelligently handled as either Client Extensions or OSGi Fragments.
- **Dedicated `ldm wait` Command**: Standardized way to block scripts until Liferay is responding to HTTP requests.
- **Automatic Volume Hardening**: Proactively detects macOS `/Volumes/` paths and enables `--internal-state` for reliable OSGi file locking.
- **Automatic AI Environment Forwarding**: Host variables starting with `OPENAI_`, `GEMINI_`, `ANTHROPIC_`, or `MISTRAL_` are now automatically available inside all project containers.
- **Automatic Non-Interactive Hosts Fix**: When running with `-y`, LDM now attempts to fix missing `/etc/hosts` entries automatically using `sudo -n`.
- **Smarter Subdomain Fixing**: `ldm fix-hosts` and pre-flight checks now scan for active client extensions and include their required subdomains in the resolution check.

### Fixed

- **AutoDeployScanner Permissions**: Resolved "Unable to write" errors on Linux by ensuring the `osgi/` directory tree is included in proactive permission reclamation.
- **Zero-Race Atomic Deployment**: All file deployments now use hidden staging files with proactive permission fixups before the final atomic rename.
- **Developer Guardrails**: Pass-through for `-y/--non-interactive` to bypass internal developer mode prompts while maintaining protection for unattended CI environments.

## [2.7.11] - 2026-05-21

### Added

- **Smarter Subdomain Fixing**: Enhanced `ldm fix-hosts` and pre-flight checks to automatically identify and fix missing client extension subdomains. LDM now scans projects for active extensions and ensures every required URL resolves to 127.0.0.1 before starting.
- Updated documentation to clarify that LDM handles the entire project DNS tree (main host + wildcards/subdomains) automatically.

## [2.7.10] - 2026-05-21

### Fixed

- Implemented universal permission fixup (`chmod 666` and `chown 1000:1000`) for all file deployment operations on Unix. This definitively resolves the "Unable to write" errors in Liferay's `AutoDeployScanner` when LDM is running as root (e.g. in CI or with sudo).

## [2.7.9] - 2026-05-21

### Fixed

- Enabled true non-interactive execution for commands requiring elevation (`fix-hosts`, `upgrade`) on Linux and macOS. By passing `-y/--non-interactive`, LDM now uses `sudo -n` to suppress password prompts and fail fast if a password is required.

## [2.7.8] - 2026-05-21

### Documentation

- Formally documented the **Client Extension Routing & Wildcard SSL** logic in `README.md`.
- Reorganized the `README.md` to move the `LDM_COMMON_DIR` section under "Configuration Files" for better logical flow.

## [2.7.7] - 2026-05-21

### Documentation

- Formally documented the **Zero-Race Atomic Deployment Strategy** in `docs/LDM_ARCHITECTURE.md`, detailing the staging and permission fixup pattern.

## [2.7.6] - 2026-05-21

### Fixed

- Hardened atomic deployment logic by ensuring Unix permission fixups occur on hidden staging files *before* they are moved into Liferay's scanner path. This eliminates the race condition where `AutoDeployScanner` could see a file before its ownership was handed off to the `liferay` user.

## [2.7.4] - 2026-05-21

### Fixed

- Fixed permission errors (`Unable to write [file.zip]`) in `AutoDeployScanner` on Linux host environments (e.g. GitHub Actions) by ensuring the `osgi` directory is targeted during proactive volume permission reclamation.

## [2.7.3] - 2026-05-21

### Fixed

- Fixed port check conflict where `ldm import` would start a project and `ldm run` would fail.
- Added runtime state-awareness checks to commands (run, import) to prevent unexpected container collisions.
- Enabled non-interactive bypass for internal developer utility prompts.

## [v2.7.2-beta.40] - 2026-05-18

### Fixed

- **Enhanced Readiness Detection**: Updated `ldm run` and E2E scripts to monitor Liferay logs for the Tomcat "Server startup" marker. This provides a faster and more reliable signal that Liferay is ready for access, especially in CI environments where the Docker healthcheck status may be significantly delayed.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-08-04* | *Last Reviewed: 2026-07-09*
