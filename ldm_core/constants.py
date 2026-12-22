import os
from pathlib import Path

# --- Constants & Configuration ---
# LDM_MAGIC_VERSION: 2.28.1-pre.2
VERSION = "2.28.1-pre.2"

# Release commit v2.11.30


BUILD_INFO = None
IMAGE_NAME_DXP = "liferay/dxp"
IMAGE_NAME_PORTAL = "liferay/portal"
API_BASE_DXP = "https://hub.docker.com/v2/repositories/liferay/dxp/tags?page_size=200&ordering=name"
API_BASE_PORTAL = "https://hub.docker.com/v2/repositories/liferay/portal/tags?page_size=200&ordering=name"
# LDM-#1648: the tag-discovery fallback used to read
# `releases-cdn.liferay.com/tools/workspace/.product_info.json`, which stopped
# at DXP 7.4-u112 / Portal 7.4-ga112 in early 2024 and lists no quarterly
# release at all -- it could never answer the lookups that matter. This is the
# same document `resolve_liferay_docker_tag` already consumes, and every entry's
# `url` ends in exactly the Docker tag.
LIFERAY_RELEASES_JSON_URL = "https://releases.liferay.com/releases.json"

# --- Repository & External URLs ---
REPO_OWNER = os.getenv("LDM_REPO_OWNER", "peterrichards-lr")
REPO_NAME = os.getenv("LDM_REPO_NAME", "liferay-docker-manager")
GITHUB_REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
GITHUB_API_URL = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}"
GITHUB_RAW_URL = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/master"
GITHUB_DOCS_URL = f"{GITHUB_REPO_URL}/blob/master/docs"

CX_SAMPLES_REPO_URL = f"https://github.com/{REPO_OWNER}/ldm-cx-samples"
LCP_CLI_DOWNLOAD_URL = (
    "https://customer.liferay.com/downloads/-/download/liferay-cloud-cli"
)

# --- Default Project Data ---
DEFAULT_ADMIN_EMAIL = "test@liferay.com"
DEFAULT_ADMIN_PASSWORD = "test"  # pragma: allowlist secret

META_VERSION = "2"
MIN_META_VERSION = 2
PROJECT_META_FILE = "meta"
REGISTRY_FILE = "registry.json"
TAG_PATTERN = r"^(dxp-|portal-)?\d{4}\.q[1-4]\.\d+(-u\d+|-lts)?$"

# --- Tag Discovery (LDM-#1647) ---
# TAG_PATTERN above only accepts the quarterly naming scheme, which is correct
# for validating a modern tag but leaves two whole families unresolvable by
# `discover_latest_tag`: the legacy `7.4.13-uNNN` update releases (594 of them
# on liferay/dxp) and portal's `7.4.3.132-ga132` GA releases -- and
# `liferay/portal` carries *no* quarterly tags at all, so before these
# patterns every `--portal` discovery returned nothing.
LEGACY_TAG_PATTERN = r"^(dxp-|portal-)?\d+\.\d+\.\d+(\.\d+)?(-u\d+|-ga\d+|-sp\d+)?$"

# The floating nightly tag (`7.4.13.nightly`), not the thousands of decorated
# builds beside it (`7.4.13.nightly-slim-d10.0.85-20260909193502`).
NIGHTLY_TAG_PATTERN = r"^(dxp-|portal-)?[\d.]+\.nightly$"

# Docker Hub caps `page_size` at 100 regardless of what we ask for, so this is
# a 1200-tag ceiling. It is sized to enumerate a whole *filtered* family in one
# sweep -- 186 `-lts`, 594 `-u`, 602 quarterly, 667 portal tags today -- which
# is what makes the local natural sort authoritative rather than dependent on
# the order the registry happens to return.
#
# Raised from 8 (800 tags) by LDM-#1650, whose canary measures the margin: the
# unfiltered portal sweep was already at 83% of the old ceiling and the
# quarterly sweep at 75%. Crossing it degrades silently -- the sweep still
# returns tags, just not all of them -- which is how `lts` sat one growth spurt
# away from the failure `any` had already hit. Costs nothing for a family that
# fits, since paging stops when the registry reports no `next` page.
TAG_DISCOVERY_MAX_PAGES = 12

# LDM-#1649: `liferay/dxp` carries a `7.4.13-u999` placeholder (pushed
# 2025-05-14, one amd64-only image, `tag_status: inactive`) that outranks the
# real newest update release `7.4.13-u152` on any version sort. The winner of
# a legacy `-uNNN` lookup is therefore checked against the registry, and this
# bounds how far down the ranking that check will walk.
MAX_INACTIVE_TAG_CHECKS = 3
SCRIPT_DIR = Path(__file__).parent.parent.resolve()
ELASTICSEARCH_VERSION = "8.19.1"
ELASTICSEARCH7_VERSION = "7.17.24"
TRAEFIK_VERSION = "v3.6.1"
SOCAT_IMAGE = "alpine/socat"

# --- Network Operation Timeouts (LDM-#1332) ---
# Bounds for operations that reach the network or the Docker daemon and can
# otherwise hang indefinitely. #1306 made BaseHandler.run_command forward a
# timeout, but several call sites bypass it and go straight to subprocess, so
# they must be bounded explicitly.
#
# Generous rather than tight: the point is to distinguish "slow" from "wedged",
# not to cap legitimate work. A ~1GB image pull is slow; an unreachable
# registry is unbounded.
IMAGE_INSPECT_TIMEOUT = 60  # local daemon query; should be near-instant
IMAGE_PULL_TIMEOUT = 1800  # 30 min -- a large image over a slow link
GIT_CLONE_TIMEOUT = 900  # 15 min -- a large workspace repository
PIP_INSTALL_TIMEOUT = 600  # 10 min -- plugin/completion dependency installs

# --- Release Announcements Mapping ---
# Maps major.minor or exact version keys to lists of (cmd, description) tuples.
RELEASE_ANNOUNCEMENTS = {
    # LDM-#1663: a patch needs its OWN key, or the banner shows no
    # announcements for it (LDM-#2412); `release.py --promote` refuses a
    # stable X.Y.Z (Z > 0) without one.
    "2.28.1": [
        (
            "Client extensions follow their zip and routes",
            "'ldm deploy', 'ldm run' and 'ldm wait' restart only the extension "
            "whose zip or routes changed, so it has current OAuth2 credentials.",
        ),
        (
            "'ldm restart --apply' and a kept portal-ext user section",
            "Regenerate configuration on restart; LDM never edits below the "
            "user-section marker in portal-ext.properties.",
        ),
        (
            "Seeds start faster on Docker's classic image store",
            "A seed's OSGi state is no longer discarded there, saving about "
            "4 minutes on a new project.",
        ),
    ],
    "2.28": [
        (
            "LDM installs into ~/liferay/ldm, with no sudo",
            "install.sh / install.ps1 put a self-contained build there. It runs "
            "on its own bundled Python and unpacks nothing to ~/.shiv or %TEMP%.",
        ),
        (
            "'ldm upgrade' moves older installs there",
            "A /usr/local/bin/ldm becomes a link to the new install, asking for "
            "your password at most once. Later upgrades need none.",
        ),
    ],
    "2.27.7": [
        (
            "Custom share domains on the Docker sidecar",
            "'ldm share start --provider lfr-tunnel-docker --domain' works "
            "with lfr-tunnel v1.52.12 or later.",
        ),
        (
            "Unreserved subdomains are caught before the tunnel starts",
            "With lfr-tunnel v1.52.13 or later, 'ldm share start' checks the "
            "name first and says if it must be reserved in the portal.",
        ),
        (
            "The lean profile leaves Liferay more old-generation heap",
            "A 675 MB young generation instead of the image's 1536 MB.",
        ),
    ],
    "2.27.6": [
        (
            "Remove modules and client extensions with 'ldm undeploy'",
            "The reverse of 'ldm deploy': by name or --all, with --cx-only "
            "and --modules-only to narrow it. Liferay is not restarted.",
        ),
        (
            "'ldm stop' no longer kills Liferay",
            "Liferay gets three minutes to shut down cleanly instead of "
            "Docker's 10 seconds. Applies after the next 'ldm run'.",
        ),
        (
            "Share uses your latest lfr-tunnel login",
            "~/.lfr-tunnel/token now outranks the keyring copy; "
            "'ldm share token' shows which source is used.",
        ),
    ],
    "2.27.5": [
        (
            "Restored projects no longer hang at startup",
            "'ldm snapshot' stops Liferay while it copies the OSGi state, so a "
            "restore no longer waits for ever on the theme bundles.",
        ),
        (
            "Snapshots of a stopped project keep their database",
            "'ldm snapshot' starts a stopped database for the dump instead of "
            "silently leaving it out.",
        ),
        (
            "Search restores report only indices that stay dead",
            "'ldm restore' waits for every shard and re-checks before calling "
            "an index dead.",
        ),
    ],
    "2.27.4": [
        (
            "Out-of-memory extensions are reported",
            "'ldm run', 'ldm wait' and 'ldm doctor' name a client extension "
            "killed for exceeding its LCP.json memory, and say where to raise it.",
        ),
        (
            "Object and workflow actions reach their microservice",
            "OAuth client extensions are given the extension's container "
            "address, so Liferay's calls no longer loop back to itself.",
        ),
        (
            "--jvm-* flags apply to existing projects",
            "A tuning flag on a later 'ldm run' recalculates the JVM "
            "arguments instead of being ignored.",
        ),
        (
            "Fewer stalled boots under --lean",
            "The lean profile no longer caps the JVM code cache at 48 MB.",
        ),
    ],
    "2.27.3": [
        (
            "Site-initializer timeouts name the missing site",
            "The warning lists the sites that never finished or never "
            "started, and saves a thread dump of the portal to logs/.",
        ),
        (
            "Fragment overrides already in place say so",
            "They are no longer reported as applied.",
        ),
        (
            "A quick start that ends with a running Liferay",
            "The README and the First 5 Minutes tutorial go from install to "
            "a running DXP in three commands.",
        ),
    ],
    "2.27.2": [
        (
            "Samples and packages come up complete",
            "Batch extensions and deploy/ fragment collections are held back "
            "until the portal is up, so objects get their APIs and the "
            "collections exist.",
        ),
        (
            "Fragment overrides write only on change",
            "A run no longer rewrites a page that already carries them.",
        ),
        (
            "Clearer share and validation messages",
            "The share tip names the port; stock static extensions are no "
            "longer reported for having no external port.",
        ),
    ],
    "2.27.1": [
        (
            "ldm doctor checks the macOS and Linux binary",
            "The Executable Integrity row now verifies the release binary "
            "against checksums.txt instead of reporting it as Source.",
        ),
        (
            "ldm system upgrade --beta finds every release",
            "A release GitHub's list leaves out is found through its tag.",
        ),
        (
            "Clearer ldm share start failures",
            "Says the address is not live, and whether the project is "
            "stopped, still starting or not answering.",
        ),
    ],
    "2.27": [
        (
            "<project>.localhost needs no sudo",
            "Name a project <project>.localhost and it resolves with no "
            "hosts-file edit and no sudo. mkcert is set up only when a "
            "project first uses SSL.",
        ),
        (
            "ldm share start --domain <your-domain>",
            "Share one project on a custom domain registered to you "
            "(Liferay Tunnel v1.52.12 or later). A refusal quotes the gateway.",
        ),
        (
            "Static client extensions get no container",
            "Themes, favicons, CSS, spritemaps and custom elements are served "
            "by the portal; only real services get a sidecar.",
        ),
        (
            "--json on info, doctor and share status",
            "Machine-readable output, and exit code 6 when a step needs "
            "privileges under -y.",
        ),
    ],
    "2.26.16": [
        (
            "ldm package --stateless",
            "Package assets only and deploy them onto a new vanilla instance "
            "on import, with no database, search or volume restore.",
        ),
        (
            "ldm target status shows free disk",
            "A remote run now warns when the node has under 3 GB free, and "
            "target status shows a DISK FREE column.",
        ),
        (
            "Fragment overrides reach the live page",
            "The Headless page-element update writes the published page, and a "
            "refusal is a warning with Liferay's reason, not a silent SQL fallback.",
        ),
    ],
    "2.26.15": [
        (
            "ldm system prune is safe on a shared remote node",
            "Against a remote target, prune no longer treats projects started "
            "from other machines as orphans; it skips the container, search "
            "snapshot and helper sweeps there with a warning.",
        ),
        (
            "ldm quickstart works on a fresh machine again",
            "Shared search now creates the liferay-net network itself, so the "
            "first quickstart no longer fails with exit code 125.",
        ),
        (
            "Licences under files/ stay out of a package",
            "ldm package now also leaves out keys and .lpkg products placed "
            "under files/, and lists the scripts/ it ships.",
        ),
    ],
    "2.26.14": [
        (
            "Your edits to a shared .config are now kept",
            "LDM no longer overwrites a project's edited copy of a common/ "
            ".config on every run; it warns when a newer version was held "
            "back. To have common/ always win, as before: "
            "ldm defaults common_config_policy overwrite",
        ),
        (
            "Linux: ~/.ldm/common settings now reach your projects",
            "A workspace common/ under /home/ was treated as global and hid "
            "~/.ldm/common/portal-ext.properties. Its keys now apply, and its "
            "!important keys win over workspace values.",
        ),
        (
            "Packages carry portal patches; a fixed container hostname",
            "An .ldmp now ships portal-patches/ and import refuses the wrong "
            "Liferay quarter. ldm run --container-hostname gives host-locked "
            "Marketplace keys a hostname that survives recreation.",
        ),
    ],
    "2.26.13": [
        (
            "ldm package leaves your licences and credentials out",
            "A package no longer ships DXP or Marketplace activation keys, "
            ".lpkg products, or routes/ (client-extension OAuth secrets). "
            "It names each file it leaves out; --include-marketplace keeps "
            ".lpkg products when their licence allows it.",
        ),
        (
            "ldm quickstart works on a machine with no shared search yet",
            "A restore now sets up shared search first instead of stopping "
            "with exit code 3 on a fresh machine or CI runner.",
        ),
        (
            "ldm wait and ldm db query report failures honestly",
            "ldm wait on a stopped project exits 1 at once, and a rejected "
            "db query exits 1 with the database's error instead of printing "
            "nothing. An empty result prints (0 rows).",
        ),
    ],
    "2.26.12": [
        (
            "ldm wait survives a sleeping laptop or a paused Docker VM",
            "Time the host or Docker VM spent suspended no longer counts "
            "toward the readiness timeout. LDM warns once, naming how long "
            "the suspension lasted, instead of reporting a failed boot.",
        ),
        (
            "ldm doctor warns when a microservice cannot find its OAuth apps",
            "A config-node microservice whose LCP.json does not set "
            "LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES now gets a "
            "warning with the exact line to add, from doctor and from import.",
        ),
        (
            "Windows: a PYI-10120 error after upgrading is harmless",
            "If the upgrade window reported 'Failed to load Python DLL', the "
            "upgrade itself succeeded. It came from the previous version's "
            "updater, and upgrades from this version on no longer show it.",
        ),
    ],
    "2.26.11": [
        (
            "Security: ldm share start publishes the project you asked for",
            "Without --ports, the tunnel client could pick another project on "
            "8080, or LDM's own proxy, and publish it under this project's "
            "URL. LDM now always shares the project's own port and prints "
            "which port it shares.",
        ),
        (
            "Sharing works on any port, and sign-in no longer goes to 127.0.0.1",
            "ldm share start --ports kept failing for a project not on 8080, "
            "and signing in through the tunnel redirected to "
            "https://127.0.0.1/. Both are fixed for the native lfr-tunnel "
            "client.",
        ),
        (
            "Restores clear the previous build's search data",
            "With shared search stopped, a restore or quickstart --replace "
            "kept the old documents. It now starts shared search first, or "
            "stops with exit code 3 before changing anything.",
        ),
        (
            "A search index that cannot answer fails the command",
            "ldm run, ldm wait and ldm restore now exit with code 3, naming "
            "the index and the fix, instead of reporting a ready portal whose "
            "search-backed lists are empty.",
        ),
    ],
    "2.26.9": [
        (
            "Security: the ldm binary is writable only by its owner",
            "Upgrades from v2.7.6 to v2.26.8 left ldm writable by every local "
            "account on macOS and Linux, so anyone on the machine could "
            "replace it (GHSA-cq82-rxm7-vw5c). This release removes that "
            "access on its first run, and upgrades now install it with mode "
            "755.",
        ),
        (
            "No more :8080 in the DXP domain behind Traefik",
            "Liferay published Tomcat's port in the domain client extensions "
            "read. On 2026.q1.14-lts to 2026.q3, ldm run now installs a "
            "bundle that removes it.",
        ),
        (
            "An expired GITHUB_PAT no longer blocks public downloads",
            "When GitHub rejects the token, LDM warns once and retries "
            "anonymously, so quickstarts, seeds and the update check still "
            "work.",
        ),
    ],
    "2.26.8": [
        (
            "Restoring a snapshot no longer touches another project's search",
            "A restore brought back the search settings of the project that "
            "took the snapshot, and a project's search operations also "
            "matched any project whose name started with its own. Either "
            "could empty another project's search index. Both are fixed, "
            "for snapshots, restores and 'ldm reset global-search'.",
        ),
        (
            "ldm fork works",
            "Every fork failed, and the copy kept the source's identity. A "
            "fork now gets its own UUID, container, index prefix and root, "
            "and says which search settings it dropped.",
        ),
        (
            "jvm_tiered_stop_at_level=false works on macOS and Windows",
            "The flag was always on there, slowing authenticated headless "
            "requests by about 1.7 seconds each. Run 'ldm stop' and then "
            "'ldm run' to apply it to a running project.",
        ),
        (
            "Windows upgrades run in their own window",
            "The updater no longer shares the PowerShell console, reports "
            "what it is doing, and no longer kills other ldm.exe processes. "
            "On macOS and Linux, old builds in ~/.shiv are cleaned up.",
        ),
    ],
    "2.26.7": [
        (
            "Settings LDM prepares for Liferay now reach it",
            "Since v2.7.2 the environment the run pipeline built for the "
            "Liferay container was silently dropped. '--upgrade-db' did "
            "nothing, and the virtual host introduced in v2.26.6 never took "
            "effect, so a custom-host project published localhost:8080 to its "
            "client extensions. Behind the HTTPS proxy, Liferay now also "
            "honours the forwarded protocol and port, so OAuth redirect URIs "
            "use https.",
        ),
        (
            "Recreating shared search no longer deletes every index",
            "A recreated search container lost its analysis plugins, refused "
            "to load existing indexes, and the automatic repair then wiped "
            "the shared data. Plugins now persist in "
            "~/.ldm/infra/search/plugins-<version>, and a missing plugin is "
            "reported instead of repaired by deletion.",
        ),
        (
            "ldm quickstart is safer and more capable",
            "It refuses to replace an existing project unless told to "
            "(--replace), '--share' starts the stack instead of exiting, "
            "templates from ~/.ldm_templates.json work, and a project created "
            "from an .ldmp follows your database and search defaults.",
        ),
        (
            "ldm node power works in the installed binary",
            "Every subcommand failed because its utility was never shipped. "
            "It now runs inside ldm, with no built-in nodes: configure yours "
            "in ~/.ldmrc or ~/.ldm/node-power-config.json.",
        ),
    ],
    "2.26.5": [
        (
            "A port Windows had reserved is no longer offered to Docker",
            "Windows refuses a bind inside a WinNAT-reserved range with the "
            "same error an unprivileged process gets below port 1024, and LDM "
            "treated both the same way -- falling back to asking whether "
            "anything was listening. Nothing ever listens on a reserved port, "
            "so it was reported free, written into the project metadata as a "
            "client extension's host port, and handed to Docker, which "
            "refused it. LDM was diagnosing a port it had chosen itself. "
            "Above 1024 a refused bind now means unavailable. A port stored "
            "earlier is re-examined too: reserved ranges move when the host "
            "or WinNAT restarts, so a port recorded on a day it was free "
            "could fall inside a reservation later and fail every run "
            "thereafter with no remedy but hand-editing metadata.",
        ),
        (
            "Two ways a reset or restore could leave data behind",
            "'ldm reset <project> all' reported success while leaving the "
            "database volume intact, so the project showed 'Not Created' and "
            "the surviving data stayed invisible until the next start quietly "
            "booted it -- and 'reset <project> db', a documented target, did "
            "nothing at all. Separately, restoring a snapshot that carries no "
            "search snapshot left the previous build's documents in place "
            "beside the replaced database; one report found 189 orphaned "
            "entries for classes that no longer existed. Clearing the indices "
            "is now a property of restoring rather than of having something "
            "to put back.",
        ),
    ],
    "2.26.4": [
        (
            "'ldm rm --delete' now clears the node's copy too",
            "A project that runs on a target node kept its directory THERE "
            "when you deleted it, and that directory is mounted back into the "
            "next container -- so configuration written weeks earlier could "
            "present itself to a fresh run as current. One report traced "
            "OAuth redirect URIs pointing at localhost to a config tree three "
            "weeks old. The delete now reaches the node as well. It names the "
            "node and the path before asking, says what it removed, and "
            "refuses an unsafe project name outright.",
        ),
    ],
    "2.26.3": [
        (
            "A stalled bring-up now fails instead of hanging for ever",
            "'docker compose up' was the one call LDM placed no bound on, so "
            "a bring-up that stopped making progress produced no error and no "
            "end -- it simply stopped being watched. One report ran 106 "
            "minutes before being cancelled. It now exits 124 with the "
            "command named after 30 minutes, which is far above any "
            "legitimate cold pull or build. Set LDM_BRINGUP_TIMEOUT to raise "
            "it, or to 0 to remove the bound entirely.",
        ),
    ],
    "2.26.2": [
        (
            "Liferay is no longer declared dead while it is still starting",
            "v2.26.0 made client-extension and custom-service containers "
            "depend on Liferay being healthy -- and LDM had never written a "
            "healthcheck for Liferay, so the image's default applied: a 10 "
            "second start period and three retries, meaning twelve seconds "
            "of unresponsiveness marked a working portal unhealthy. On a slow "
            "boot, compose then killed the stack with 'dependency failed to "
            "start', blaming Liferay for something that was not its fault. "
            "LDM now writes a healthcheck with a start period matching the "
            "boot budget it already waits for. A fast boot is not delayed: a "
            "probe that succeeds during the start period marks the container "
            "healthy immediately.",
        ),
    ],
    # LDM-#1663: a patch needs its OWN key. The banner resolves its text with
    # cli.resolve_release_announcements, which falls back to the series key
    # only for an X.Y.0 release (LDM-#2412), so without this a v2.26.1 user
    # is told nothing about the release they are actually taking.
    "2.26.1": [
        (
            "A reserved Windows port no longer costs you WSL",
            "The v2.26.0 tip for a port Windows has reserved recommended "
            "restarting WinNAT without saying that this disrupts WSL2 and "
            "the Docker Desktop WSL2 backend -- so following it to fix a "
            "Docker problem could take Docker down on the way. Restarting "
            "Docker Desktop is now offered first as the safe remedy, and the "
            "WinNAT route carries its cost and the 'wsl --shutdown' needed "
            "to recover.",
        ),
    ],
    "2.26": [
        (
            "Client extensions receive their own config tree",
            "A client extension declares TWO config trees in its LCP.json and "
            "reads both -- LIFERAY_ROUTES_DXP and "
            "LIFERAY_ROUTES_CLIENT_EXTENSION. LDM forwarded the second "
            "variable straight out of your LCP.json and mounted nothing at "
            "it, so every extension was pointed at a path containing nothing. "
            "That tree is where Liferay publishes per-extension config, "
            "including the OAuth2 credentials it generates when it registers "
            "your extension's application. LDM now starts Liferay with "
            "UMASK=0022, so it publishes that tree 755/644 rather than the "
            "750/640 Tomcat's default gave, and your extension can read it "
            "whatever uid its image runs as (LDM-#1944)",
        ),
        (
            "Custom services join the shared config space",
            "A custom_containers service now receives the routes subtree, the "
            "LIFERAY_LXC_DXP domain variables and a route back to the Docker "
            "host, the same as a client extension. It previously received "
            "none of them, so it could not read anything Liferay published "
            "and could not resolve the project host. Anything you declared "
            "yourself always wins -- a volume, variable or depends_on you set "
            "is never replaced",
        ),
        (
            "Extensions wait for Liferay to be serving",
            "BEHAVIOUR CHANGE: client-extension and custom-service containers "
            "now start only once Liferay is healthy, resolved against the "
            "liferay/dxp image's own healthcheck on /c/portal/layout -- so "
            "'serving pages', not merely 'process started'. They previously "
            "started concurrently with a boot that takes minutes and read an "
            "empty config tree. Your extension container will appear later "
            "than before; deploying its artifact is unchanged and still "
            "happens immediately",
        ),
        (
            "A Docker host that runs out of disk says so",
            "A failure caused by a full Docker host now names the remedy "
            "('ldm system prune --images') instead of surfacing the raw "
            "error, which read as a corrupt download or a broken image",
        ),
        (
            "Credential-shaped variables stay out of containers",
            "Host environment variables whose names look like secrets are "
            "withheld from containers on every route, not just some. Where a "
            "variable is genuinely needed, an explicit '!' negation "
            "re-admits it and the decision is announced rather than silent",
        ),
        (
            "The ROI claim is gone",
            "'LDM first-boot seeding saved you 14m 0s of manual work' was a "
            "hardcoded constant, printed identically whether seeding took "
            "twenty seconds from a warm cache or ten minutes from a fresh "
            "download. It was never measured, so it has been removed along "
            "with 'ldm system roi' rather than reworded",
        ),
    ],
    "2.25": [
        (
            "ldm config revert [project]",
            "Returns an existing project's LDM configuration to the resolved "
            "defaults. Five settings are refused by default, because the value "
            "is not the whole of the decision -- host_name is written into "
            "Liferay's virtualhost table, and db_type, database_mode and "
            "search_mode each point at data or indices that live where that "
            "choice put them. Reverting the value does not move them, so LDM "
            "names the reason and asks for '--force-key <key>' rather than "
            "leaving a project whose config and whose actual state disagree",
        ),
        (
            "ldm config defaults --reset-all",
            "Returns every customised cascading default to convention in one "
            "command, instead of removing 23 keys one at a time. Applies to "
            "NEW projects only -- a project that has already run froze its "
            "settings into its own meta, which is what 'ldm config revert' is "
            "for",
        ),
        (
            "A remote node that is still booting is waited for",
            "sshd accepts a TCP connection on port 22 seconds before it will "
            "authenticate, so a node ~15s into a cold boot was reported as "
            "stopped or re-addressed. A transport failure is now retried for "
            "up to 30s (LDM_SSH_READY_TIMEOUT=0 disables it). BEHAVIOUR "
            "CHANGE: a genuinely stopped node now takes up to 30s to report "
            "instead of failing instantly. Each failure reason also carries "
            "its own advice now -- refused credentials no longer suggests your "
            "IP has changed",
        ),
        (
            "ldm list distinguishes 'Not Created' from 'Stopped'",
            "A project whose containers were removed but whose volumes survive "
            "reported 'Stopped', which sent users to 'ldm start' -- a command "
            "that can only start containers that already exist. It now reports "
            "'Not Created' and 'ldm start' names 'ldm run' instead of "
            "surfacing Docker's own wording. NOTE: 'ldm list --json' can now "
            'return "Not Created" in the status field',
        ),
    ],
    "2.24": [
        (
            "ldm run --container <name>",
            "Name a project's containers explicitly instead of deriving the name "
            "from its directory. The value is sanitised on the way in, because "
            "the compose builder sanitises before stamping ownership labels "
            "while prune matches the stored value raw -- a mismatch would make "
            "prune offer a live project's containers as orphans. Refused on a "
            "project that already exists, where changing it would rename every "
            "container and orphan its volumes",
        ),
        (
            "--force is now off unless you pass it",
            "It had been permanently ON for 54 commands: a shared parser object "
            "lost its option strings, and argparse treats such an action as a "
            "positional that always fires. Every guard reading it was disabled, "
            "and 'ldm system upgrade --force' was prefix-matched into "
            "'--force-downgrade', performing a forced downgrade",
        ),
        (
            "ldm guide",
            "Now prints the precedence LDM actually implements -- five levels, "
            "CLI down to convention -- and recommends 'ldm defaults', not the "
            "'ldm config set' form that LDM refuses for a cascading key",
        ),
    ],
    "2.15": [
        (
            "ldm target <subcmd>",
            "Multi-node compute target management (add/ls/use/status)",
        ),
        (
            "ldm run --node <target>",
            "Deploy & manage projects on remote Docker compute nodes",
        ),
        (
            "ldm system prune",
            "Reclaim orphaned database containers & system assets",
        ),
        ("ldm link <path>", "Linked workspaces local integration (replaces init-from)"),
        ("ldm clone <url>", "Clone and setup a remote Git workspace repository"),
    ],
    "2.16": [
        (
            "myproject/portal-patches/",
            "Overlay patched core JARs onto osgi/portal on every boot",
        ),
        (
            "ldm run --force-portal-patches",
            "Apply portal patches despite a Liferay release-line mismatch",
        ),
        ("ldm run --vanilla", "Start a completely fresh Liferay, bypassing all seeds"),
        (
            "ldm run --nightly",
            "Target the latest Liferay DXP nightly build from Docker Hub",
        ),
        ("ldm prune", "Reclaim LDM's own named volumes via ownership labels"),
    ],
    "2.17": [
        (
            "ldm run --vanilla",
            "Now an intent flag: rejects --samples/--snapshot instead of "
            "silently contradicting them",
        ),
        (
            "Non-ASCII project names",
            "Name a project in any script; metadata keeps it verbatim while "
            "Docker gets a transcoded ASCII name",
        ),
        (
            "Bounded Docker probes",
            "A stalled pull or wedged mount now fails with a diagnosis "
            "instead of hanging silently",
        ),
    ],
    "2.18": [
        (
            "ldm run --search-mode shared",
            "Shared Elasticsearch now works end to end: the flag is honoured, "
            "the global service is provisioned, and index names match",
        ),
        (
            "Remote node awareness",
            "Commands say which projects target a remote node before waiting "
            "on one, instead of appearing to hang",
        ),
        (
            "Unreachable node diagnosis",
            "An SSH failure names the node, user and cause instead of printing "
            "a raw HTTP/SSH blob",
        ),
        (
            "ldm info",
            "Reports the container and database names actually in effect, "
            "sanitised exactly as Docker sees them",
        ),
        (
            "ldm stop/start/restart/down --all",
            "One unreachable project no longer abandons every project after it",
        ),
    ],
    # LDM-#1681 / #1684 / #1677 are restorations rather than new features: PR
    # #497's ImportPipeline refactor rebuilt a `project_meta` literal and a
    # `workspace_root` derivation from scratch and silently dropped fields on
    # the way. They are announced because the user-visible effect is new to
    # them -- a cloud import that copied nothing has been copying nothing since
    # 2026-07-10.
    "2.23": [
        (
            "ldm target add --mac-address",
            "Pin the Liferay container to a node's NIC address so a MAC-bound licence activates: without it the container takes a bridge address, validation fails, and the portal serves the Activation page rather than Sign In -- with a healthy container and 'License registered' in the log, so nothing looks wrong",
        ),
        (
            "ldm run --target <node>",
            "After start, the container's MAC is read back and the run refuses if it is not the one configured -- writing the value into the compose file is a request, not a guarantee, and a version that ignores it would fail silently",
        ),
    ],
    "2.22": [
        (
            "ldm link <lcp-workspace>",
            "Liferay Cloud workspaces import again: standalone services are copied into the project, and code is read from <repo>/liferay rather than the repository root",
        ),
        (
            "ldm link --cloud-project <id>",
            "The flag is honoured instead of ignored; with no ID available a non-interactive run now refuses (exit 2) rather than guessing from the directory name",
        ),
        (
            "ldm run",
            "Warns when the resolved tag disagrees with the linked workspace's liferay.workspace.product, and offers the pinned tag -- an OSGi bundle built for another product line fails to resolve at boot, far from the tag decision",
        ),
        (
            "ldm link <workspace>",
            "The workspace's own liferay.workspace.product pin becomes the project's tag again, so a linked project boots the line it was built for instead of whatever discovery returns",
        ),
        (
            "ldm monitor <project>",
            "A linked project remembers its workspace again, so re-attaching the watcher no longer needs the path spelled out",
        ),
        (
            "ldm import",
            "A failed import into an existing project restores the artifact directories it had overwritten, instead of leaving them half-written",
        ),
        (
            "ldm rm --delete",
            "Now asks before removing anything, naming the size and whether a snapshot exists -- and archives the project's configuration to ~/.ldm/removed first, with credentials removed unless you pass --keep-credentials",
        ),
        (
            "ldm run --dry-run",
            "Previews the whole command instead of stopping three phases in with a FATAL mount error on a healthy host",
        ),
    ],
    "2.21": [
        (
            "ldm run --database-mode <mode>",
            "Choose who owns the database independently of the engine: "
            "isolated (a container per project), shared (one global container "
            "per engine), external (someone else's server) or embedded "
            "(in-JVM, Hypersonic only). 'external' used to occupy the engine "
            "slot, which discarded the engine and left the dialect and driver "
            "unset",
        ),
        (
            "ldm config database-mode shared",
            "Offered once, on first project creation, with the saving stated: "
            "one database container for every project instead of roughly "
            "120 MB each. The shared engine is configurable rather than "
            "implicitly PostgreSQL",
        ),
        (
            "ldm doctor",
            "Reports the lfr-tunnel client -- its version and when it was "
            "last installed or upgraded -- for whichever binary 'ldm share' "
            "would actually use",
        ),
        (
            "ldm quickstart <package>",
            "A package whose manifest claims client extensions but lists none "
            "is corrected from the package's own contents instead of refused, "
            "and the access URL printed at the end is the one that serves",
        ),
        (
            "ldm share",
            "Leaves gateway selection and port discovery to the lfr-tunnel "
            "client instead of pinning them, so region election and failover "
            "work again; a client too old for the gateway is explained rather "
            "than dumped as a raw fatal",
        ),
    ],
    # LDM-#1663: keyed on the exact patch version, not the "2.21" minor series.
    # Before LDM-#2412 the banner fell back to the series for any version
    # without an exact key, so a v2.21.0 -> v2.21.1 upgrade re-printed the
    # five v2.21.0 feature highlights and said nothing about the release the
    # user was actually taking.
    #
    # cli.resolve_release_announcements now strips a "-pre.N" suffix before
    # looking up, so a "2.21.1-pre.N" build shows this entry too, and falls
    # back to the series only for an X.Y.0 release.
    "2.21.1": [
        (
            "ldm run --tag-latest",
            "Tag discovery asked Docker Hub for its OLDEST tags, so this "
            "resolved to a years-old image. 'latest', 'qr', 'u', 'nightly' "
            "and every --portal lookup were wrong the same way and are fixed",
        ),
        (
            "ldm run --release-type u",
            "No longer resolves to 7.4.13-u999, an upstream placeholder tag "
            "whose images are not served; withdrawn tags are skipped",
        ),
        (
            "ldm import",
            "A stage that fails now rolls back the filesystem state it "
            "created, and an idempotent no-op no longer rolls back as though "
            "it had failed",
        ),
        (
            "ldm db stop",
            "A failure names the container and the cause instead of exiting quietly",
        ),
        (
            "ldm run (Java gate)",
            "A GA JDK version string with no dotted component -- openjdk "
            'version "25" -- is read correctly instead of being reported '
            "as too old",
        ),
    ],
    "2.20": [
        (
            "ldm ai",
            "Opens an interactive troubleshooting session when given no "
            "question, keeping context between follow-ups instead of starting "
            "fresh each time",
        ),
        (
            "ldm run <project>",
            "Projects named with non-ASCII characters now boot: their volumes "
            "were addressed by the verbatim name while Docker held the "
            "transcoded one, so the seed never reached the container",
        ),
        (
            "ldm doctor",
            "Reports a seeded project as seeded -- the flag was written and "
            "then overwritten later in the same run, so a freshly seeded "
            "project showed as vanilla",
        ),
        (
            "ldm completion",
            "Explains what to add to your shell profile, and where: anything "
            "that re-runs compinit afterwards discards the registration",
        ),
        (
            "ldm prune",
            "Reclaims LDM's own throwaway helper containers, which are now "
            "labelled and so can be told apart from anything you started",
        ),
    ],
    "2.19": [
        (
            "ldm run --db mysql --database-mode shared",
            "Shared MySQL/MariaDB: one database cluster serving every project, "
            "alongside the existing PostgreSQL support",
        ),
        (
            "ldm run --jvm-heap-max 8g",
            "Tune one JVM setting without losing the rest -- heap, metaspace "
            "and young generation are overridable per project, per user or on "
            "the command line, and anything you leave unset stays adaptive",
        ),
        (
            "ldm info",
            "Shows the JVM arguments actually in effect and which layer each "
            "value came from, so a surprising heap size is traceable",
        ),
        (
            "ldm doctor",
            "Checks the host filesystem as well as Docker's own: Docker can "
            "report ample space while the disk backing it is full",
        ),
        (
            "ldm rm --delete",
            "Removes the project's volumes rather than leaving them for "
            "'ldm prune', including when the compose file has already gone",
        ),
    ],
}

# --- Global Infrastructure ---
INFRA_SERVICES = [
    ("liferay-proxy-global", "SSL Proxy (Traefik)"),
    ("liferay-search-global", "Search (ES)"),
    ("liferay-docker-proxy", "macOS Socket Bridge"),
]

# LDM-#2457: Docker Compose project names no LDM project may take. A
# project's compose file sets `name:` to its sanitized name, so a project with
# the infra stack's name would SHARE that Compose project: its `up
# --remove-orphans` removes Traefik, and the next infra `up --remove-orphans`
# removes the project.
#
# LDM-#2244: the infra stack runs as `-p ldm-infra` (`INFRA_COMPOSE_PROJECT`
# in handlers/infra.py). `resources` -- the name Compose derived from
# `ldm_core/resources/` before any `-p` was passed -- stays reserved while
# stacks started by an older LDM may still carry it; LDM migrates such a stack
# on the next `infra setup` or `infra down`.
RESERVED_COMPOSE_PROJECT_NAMES = frozenset({"ldm-infra", "resources"})

# --- Orchestration Configuration ---
RUN_ATTRS = [
    "tag",
    "tag_prefix",
    "project",
    "container",
    "follow",
    "release_type",
    "db",
    "jdbc_username",
    "jdbc_password",
    "recreate_db",
    "port",
    "host_network",
    "host_name",
    "disable_zip64",
    "delete_state",
    "remove_after",
    "portal",
    "refresh",
    "ssl",
    "force_ssl",
    "timeout",
    "rebuild",
    "env",
    "vars",
    "service",
    "remove",
    "import_env",
    "no_stop",
    "pg_host",
    "pg_port",
    "my_host",
    "my_port",
    "files_only",
    "index",
    "checkpoint",
    "sidecar",
    "feature",
    "internal_state",
    "no_up",
    "no_wait",
    "mount_logs",
    "gogo_port",
    "jvm_args",
    # LDM-#1449: per-setting tuning overrides. Persisted so a project keeps the
    # tuning it was created with, rather than silently re-resolving from
    # whatever the machine's config says on a later run.
    "jvm_heap_min",
    "jvm_heap_max",
    "jvm_metaspace",
    "jvm_new_size",
    "jvm_tiered_stop_at_level",
    "no_vol_cache",
    "no_jvm_verify",
    "no_tld_skip",
    "no_seed",
    "vanilla",
    "seeded",
    "seed_version",
    "seed_config",
    "samples",
    "service_scale",
    "env_type",
    "cpu_limit",
    "mem_limit",
    "bundle",
    "category",
    "level",
    "list",
    "url",
    "env_id",
    "list_envs",
    "list_backups",
    "download",
    "restore",
    "sync_env",
    "logs",
    "volumes",
    "delete",
    "infra",
    "all_projects",
    "fix_hosts",
    "scale",
    "no_osgi_seed",
]

# --- Seeded State Configuration ---
# Increment this version whenever the logic for generating seeds changes
# (e.g. DB schema changes, driver updates, or hardening logic).
# LDM-#1514: the tag used when a package does not declare one and there is
# nothing to ask. Previously spelled literally in importer.py, quickstart.py
# and assets.py, which is three places to update and two to forget.
FALLBACK_LIFERAY_TAG = "2026.q1.4-lts"

SEED_VERSION = "2"

# --- Sample Extension Hashes (SHA-256) ---
SAMPLE_HASHES: dict[str, dict[str, str]] = {
    "client-extensions": {
        # "liferay-meridian-theme-css.zip": "23ace3256bdf52e0f36e518857b1e21fc4d72cddc86817ee65493a15804bbb66",
        # "liferay-meridian-theme-spritemap.zip": "d615e2db87065ffb9ee699aa9f83cc14b37c209bd33a9ab7d7d5f43cf275c15a",
        # "modern-intranet-language-batch-cx.zip": "3df5b1c6469e42e328c2622b029c02f5ac71a512ed2b97359afc18cd86d4730e",
        # "responsive-menus-language-batch-cx.zip": "27b5a27ed7834fdab61e94d0070114f9809ac20df073ccda7ee02fc54cb7f16a",
    },
    "deploy": {
        # "modern-intranet-collection-min.zip": "09a4c6723c84c481a98df5550cab93abd0daf4eef38f5729038c57c4afa8434a",
        # "responsive-menus-collection-min.zip": "0e8c697ae1d8693e1750d5ced68e2c012c5378c9e6b03243b27f10d18f44f5f0",
    },
    "snapshots": {
        # Reserved for pre-configured demonstration states
    },
}


# Characters NFKD cannot transcode correctly, shared by `sanitize_id` (Docker
# names) and `UI.to_ascii_readable` (console fallback) so the two agree on what
# a name degrades to (LDM-#1308, LDM-#1484).
#
# Two groups, two reasons:
#  1. German umlauts and Eszett DO decompose under NFKD, but to the wrong thing
#     for German -- NFKD gives "u" for "ü" where the convention is "ue".
#  2. Stroked and barred letters do NOT decompose at all. "ł" (U+0142) is an
#     atomic codepoint, so NFKD leaves it and an ASCII step then drops it --
#     "Żółć" silently became "Zoc", losing a letter.
ASCII_TRANSCODE_MAP = {
    # German convention (NFKD would strip rather than expand these)
    "ä": "ae",
    "Ä": "AE",
    "ö": "oe",
    "Ö": "OE",
    "ü": "ue",
    "Ü": "UE",
    "ß": "ss",
    # Atomic stroked/barred letters -- NFKD cannot decompose these, so
    # without an explicit mapping they vanish.
    "ł": "l",
    "Ł": "L",
    "đ": "d",
    "Đ": "D",
    "ø": "o",
    "Ø": "O",
    "ð": "d",
    "Ð": "D",
    "þ": "th",
    "Þ": "TH",
    "ħ": "h",
    "Ħ": "H",
    "ŧ": "t",
    "Ŧ": "T",
}

# LDM-#2506: the published lfr-tunnel Docker image. One name, because share.py
# carried a misspelt copy (`peterrichards`) for its default image and its
# upgrade hint while the composer and CLI help had the right one -- and the
# version check that pulls it swallows every failure, so the typo silently
# disabled that check for the sidecar.
LFR_TUNNEL_IMAGE = "peterjrichards/lfr-tunnel"
LFR_TUNNEL_IMAGE_LATEST = f"{LFR_TUNNEL_IMAGE}:latest"

# LDM-#2667 / LDM-#2697: seconds Liferay is given to shut down before Docker
# SIGKILLs it. Docker's default is 10 s; a clean shutdown -- Equinox writing its
# OSGi state -- can take longer, and the kill can tear the state in the
# project's `-state` volume. Used as the liferay service's `stop_grace_period`
# (every compose stop/down/restart) and as the snapshot's own `stop -t`.
LIFERAY_STOP_GRACE_SECONDS = 180

# LDM-#2730: a line in a project's `files/portal-ext.properties` that starts a
# user section. LDM never rewrites, reorders or adds anything at or below it,
# and never writes a key the section sets anywhere in the file: Liferay reads a
# repeated key as a list. The first marker is the Liferay Workspace
# accelerators' own (`setup/sync-configs.sh`), accepted as-is so those
# repositories need not change; the second is LDM's.
PORTAL_EXT_USER_SECTION_MARKERS = (
    "# >>> synced from Liferay Workspace configs/ (do not edit below this line) <<<",
    "# >>> ldm: user section (LDM does not edit below this line) <<<",
)
