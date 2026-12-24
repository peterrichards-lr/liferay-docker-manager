#!/bin/bash
set -e

# Comprehensive E2E Binary Verification for LDM
# Target: Verifies the INSTALLED binary, not the source code.
# Optimized for macOS (Intel/Silicon) and Linux.

# LDM-#1011: version this script itself (kept in sync with ldm_core/constants.py
# by scripts/release.py on every bump) so a locally-held copy can be checked
# against what actually shipped, rather than guessing from a file mtime -- git
# checkout/pull doesn't preserve original commit timestamps.
# LDM_MAGIC_VERSION: 2.28.2-pre.4
SCRIPT_VERSION="2.28.2-pre.4"

TEST_PORT="${LDM_TEST_PORT}"
if [ -z "$TEST_PORT" ]; then
    TEST_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("", 0)); print(s.getsockname()[1]); s.close()')
fi
export TEST_PORT

PROJECT_NAME="ldm-smoke-test-${TEST_PORT}"
COLLISION_PROJECT="collision-test-${TEST_PORT}"
TAG_VAL_PROJECT="tag-val-test-${TEST_PORT}"
TARGET_TEST_NODE="e2e-target-${TEST_PORT}"
ANNOUNCE_TEST_NODE="announce-node-${TEST_PORT}"
ANNOUNCE_TEST_PROJ="announce-proj-${TEST_PORT}"
SSHFAIL_TEST_NODE="sshfail-node-${TEST_PORT}"
SSHFAIL_TEST_PROJ="sshfail-proj-${TEST_PORT}"
PORTCONFLICT_PROJ="portconflict-${TEST_PORT}"
PORT_HOLDER="ldm-e2e-port-holder-${TEST_PORT}"
LDMP_REFUSAL_PROJECT="ldmp-refusal-${TEST_PORT}"
PORTLESS_PROJECT="portless-redirect-${TEST_PORT}"
CLOUD_IMPORT_PROJECT="cloud-import-${TEST_PORT}"
CLOUD_NOID_PROJECT="cloud-noid-${TEST_PORT}"
PRODUCT_PIN_PROJECT="product-pin-${TEST_PORT}"
LINKED_WS_PROJECT="linked-ws-${TEST_PORT}"
# Kibana publishes this host port unconditionally (composer.py
# _build_kibana_service). It is the LDM-#1350 lever -- see that check below.
KIBANA_HOST_PORT=5601

KEEP_ARTIFACTS=false
# LDM-#1438: opt-in, never the default. Images are shared between projects and
# expensive to re-pull -- the same reasoning LDM-#1414 used to exclude them from
# project teardown. Worth having for a machine dedicated to verification, where
# the accumulation is the whole problem.
PRUNE_AFTER=false
# LDM-#2214: reap the images this run PULLED and the volumes it created, by
# diffing an inventory taken before anything was pulled against one taken at
# the end. On by default -- the diff is what makes that safe, where
# --prune-after is not: anything already on the host is in the start
# inventory and is never touched, so a warm 5 GB DXP cache survives and so
# does a concurrent project's data. --keep-pulled opts out, for iterating on
# the same images back to back.
KEEP_PULLED=false
ALLOW_VERSION_MISMATCH=false
# LDM-#2241: an unrecognised argument is REFUSED, not ignored.
#
# This was a sequence of independent equality tests with no catch-all, so
# anything unrecognised was silently discarded and the run proceeded as though
# the flag had never been typed. `--keep` is used at exactly one moment -- when
# a run has failed and someone wants the wreckage preserved -- and that is the
# one time the artefacts cannot be recreated, because a re-run draws a new
# random TEST_PORT and a fresh project. So a mistyped `-keep` destroyed the
# only copy of the evidence the flag exists to protect, and the person found
# out roughly two hours later, once teardown had already run.
#
# `-keep` is one character from `--keep`, and single-dash long options are
# accepted by enough tools (`-version`, `-help`) that typing it is not
# unreasonable.
for arg in "$@"; do
    case "$arg" in
        -k|--keep)
            KEEP_ARTIFACTS=true
            ;;
        --prune-after)
            PRUNE_AFTER=true
            ;;
        --keep-pulled)
            KEEP_PULLED=true
            ;;
        --allow-version-mismatch)
            ALLOW_VERSION_MISMATCH=true
            ;;
        *)
            echo "❌ ERROR: unknown argument '${arg}'." >&2
            echo "   Accepted: -k|--keep, --prune-after, --keep-pulled, --allow-version-mismatch" >&2
            echo "   Nothing has run yet, so nothing was lost -- fix the argument and re-run." >&2
            exit 1
            ;;
    esac
done
if [ "$KEEP_ARTIFACTS" = true ] && [ "$PRUNE_AFTER" = true ]; then
    echo "❌ ERROR: --keep and --prune-after contradict each other." >&2
    echo "   --keep preserves this run's artefacts; --prune-after removes unused" >&2
    echo "   Docker resources. Pick one." >&2
    exit 1
fi

# LDM-#1975: which slices of this suite to run.
#
# The whole script takes 22m20s -- measured on run 35862407660, the last green
# full run. The ~40 minutes people quote is the tag-push path, most of which is
# release-e2e.yml's deliberate 15 minute debounce rather than this script.
#
# Until now the only thing that ran it was
# .github/workflows/release-e2e.yml on `push: tags` -- that is, AFTER a version
# number had already been burnt. Every client-extension and
# routes regression of this cycle (LDM-#1944, #1918, #1928, #1962, #1969) was
# therefore caught by the suite meant to prevent it, one tag too late.
#
# A pull request cannot afford 22 minutes. It can afford the part that observes
# the Liferay/Docker boundary: boot a portal, deploy a client extension, and
# assert that the routes trees LDM mounts are the ones Liferay actually writes
# to. That is the `boundary` section, and it is what
# .github/workflows/pr-boundary-e2e.yml runs on a path filter.
#
# The sections, in the order they appear below:
#
#   guardrails  CLI refusals, compute targets, port diagnosis. No portal.
#   boundary    the portal umask and published-config permissions, plus the
#               client-extension deploy, the generated CX services and the
#               routes mount assertions (LDM-#1944/#1918/#1928/#1923/#1573).
#   project     the remaining assertions against the booted portal.
#   extras      portal patches, non-ASCII naming, shared database and search.
#
# Everything OUTSIDE a section always runs -- environment prep, image pull,
# infra setup, provisioning and booting the portal, teardown and the report --
# because every section needs it. That is also why a slice does not cost in
# proportion to the checks it keeps: the Liferay boot is a fixed cost that no
# selection can skip, and it dominates a short slice.
#
# A typo must not silently verify nothing, so an unknown name is refused rather
# than treated as "matches no section".
# Where this script lives, resolved before anything cds into a workspace.
# The suite spends most of its life inside a temporary project directory, so a
# relative path to a sibling helper stops resolving after the first cd.
E2E_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

LDM_E2E_SECTIONS="${LDM_E2E_SECTIONS:-all}"
IFS=',' read -r -a _REQUESTED_SECTIONS <<< "$LDM_E2E_SECTIONS"
for _requested in "${_REQUESTED_SECTIONS[@]}"; do
    case "$_requested" in
        all | guardrails | boundary | project | extras) ;;
        *)
            echo "❌ ERROR: unknown LDM_E2E_SECTIONS entry '${_requested}'." >&2
            echo "   Known sections: all, guardrails, boundary, project, extras." >&2
            exit 1
            ;;
    esac
done
unset _requested _REQUESTED_SECTIONS

# Named, like print_version_banner below, so it can be exercised in a test
# without a full Docker/ldm E2E run (ldm_core/tests/test_verify_scripts.py).
section_enabled() {
    case ",${LDM_E2E_SECTIONS}," in
        *,all,*) return 0 ;;
        *",$1,"*) return 0 ;;
        *) return 1 ;;
    esac
}

# LDM-#1942: record the uid this suite runs as.
#
# The snapshot reclaim chowns trees to uid 1000. On a runner that IS uid 1000
# that call changes nothing, so any assertion about it passes whether the code
# works or not -- the same false-pass shape as `& 0o044` against `umask 0027`.
#
# So the uid is a PRECONDITION for verifying LDM-#1942 at all, and until now it
# was never recorded: nothing in this suite printed it, and nobody could say
# from an artifact whether a reclaim assertion had meant anything.
#
# Printed unconditionally rather than asserted, because the correct uid is
# whatever the host happens to use. The point is that a reader can tell.
E2E_RUN_UID="$(id -u)"
E2E_RUN_GID="$(id -g)"
echo "ℹ  Running as uid=${E2E_RUN_UID} gid=${E2E_RUN_GID} ($(id -un))"
if [ "$E2E_RUN_UID" = "1000" ]; then
    echo "⚠  This host runs as uid 1000, the same uid the snapshot reclaim"
    echo "   chowns to. Any assertion about that reclaim is UNVERIFIABLE here"
    echo "   -- it would pass whether or not the code works (LDM-#1942)."
fi

echo "⚡ Starting Standalone Binary Verification on Port ${TEST_PORT}..."
if [ "$LDM_E2E_SECTIONS" != "all" ]; then
    echo "⚠  PARTIAL RUN: sections ${LDM_E2E_SECTIONS}. This is not a full verification."
fi

# Store the original directory for final report placement
ORIGINAL_PWD=$(pwd)

LDM_WORKSPACE_DIR_NAME="e2e-work-dir-${TEST_PORT}"
export LDM_WORKSPACE="${LDM_WORKSPACE:-${ORIGINAL_PWD}/${LDM_WORKSPACE_DIR_NAME}}"
export LDM_COMMON_DIR="${LDM_WORKSPACE}/common"

# Determine the binary command
LDM_CMD="ldm"
if ! command -v "$LDM_CMD" &>/dev/null; then
    echo "❌ ERROR: 'ldm' binary not found in PATH."
    echo "Please ensure LDM is installed and in your PATH."
    exit 1
fi

# Unique filename based on machine identity
HOSTNAME=$(hostname)
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
RESULTS_FILE_TMP="${ORIGINAL_PWD}/.ldm-verify-tmp-${TIMESTAMP}.txt"

# Platform detection
PLATFORM_INFO="$OSTYPE"
if [[ "$OSTYPE" == "linux"* ]] && [ -f /etc/os-release ]; then
    DISTRO=$(grep "^PRETTY_NAME=" /etc/os-release | cut -d'=' -f2 | tr -d '"')
    PLATFORM_INFO="${DISTRO:-$OSTYPE}"
elif [[ "$OSTYPE" == "darwin"* ]] && command -v sw_vers >/dev/null 2>&1; then
    # LDM-#1737: `$OSTYPE` is baked into bash at COMPILE time, not read at
    # runtime, so it reports the version bash was built on. Measured on a
    # macOS 27.0 machine: OSTYPE said `darwin26.0` while `uname -r` said
    # 27.0.0 -- the report was wrong before anything else touched it, and the
    # host OS column is the whole point of the compatibility matrix.
    #
    # `macos-<version>` is also the form sync_compatibility.py matches FIRST,
    # ahead of its darwin heuristic, so a report in this shape needs no
    # guesswork to place.
    # The architecture must stay in the string. sync_compatibility.py reads
    # `arm64`/`aarch64` out of it to fill the Architecture column, and its
    # remaining hint is a hardcoded `"darwin25" in p_low` -- so dropping the
    # OSTYPE token without adding `uname -m` would silently relabel every
    # Apple Silicon run as Apple Intel. Caught by a test, not by review.
    MACOS_VERSION=$(sw_vers -productVersion 2>/dev/null)
    [ -n "$MACOS_VERSION" ] && PLATFORM_INFO="macos-${MACOS_VERSION} $(uname -m)"
fi

INSTALLED_VERSION_RAW=$("$LDM_CMD" --version 2>/dev/null || echo "unknown")

# LDM-#1614: let the caller declare which environment this run represents.
#
# scripts/sync_compatibility.py derives the compatibility-matrix row from the
# report's CONTENT, and it only recognises Fedora and Ubuntu by name -- every
# other distro fell through to a generic "Linux Workstation / Linux". The five
# verify-linux CI jobs run each distro as a container on one ubuntu-latest
# host, so Debian, Rocky and Alpine all resolved to the same canonical report
# name and each silently overwrote the previous: three genuine passes went in,
# one row came out, and it misidentified itself.
#
# The workflow already knows the answer as `matrix.distro`, so it passes it in
# here rather than having the sync tool guess from a PRETTY_NAME it may not
# recognise (or, on a minimal image, may not have at all). Emitted as its own
# header line so it survives into the committed report, the way the version
# headers do -- a value only present in the runner's environment would not.
#
# Kept as a named function for the same reason as print_version_banner below:
# so it can be executed in a test without a full Docker/ldm E2E run
# (ldm_core/tests/test_verify_scripts.py).
print_env_label_line() {
    local label="${1:-}"
    if [ -n "$label" ]; then
        echo "Env Label:    $label"
    fi
}

# LDM-#1909: WHO ran this. A GitHub-hosted container and a developer's machine
# are different environments -- different kernels, storage drivers and Docker
# versions -- and sharing one matrix row means the later run silently replaces
# the earlier. Named for the same reason as print_env_label_line: so it can be
# tested without a full E2E run (ldm_core/tests/test_verify_scripts.py).
print_run_context_line() {
    local context="${1:-}"
    if [ -z "$context" ]; then
        if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
            context="ci"
        else
            context="workstation"
        fi
    fi
    echo "Run Context:  $context"
}

# LDM-#2646: keep the host awake for the run, and let it sleep again on ANY
# exit. A full run takes an hour or more and verification machines were going
# to sleep part-way through; a sleeping host suspends the Docker VM, so the run
# failed or stalled for a reason that had nothing to do with LDM (compare
# LDM-#2413), and the report was not a real verdict.
#
# Both inhibitors are tied to THIS script's PID ($$): caffeinate's -w and
# tail's --pid end them when the script ends, even on a SIGKILL that skips the
# EXIT trap. stop_keep_awake, called last in cleanup_test_projects, releases
# them explicitly on every exit the trap does see, clean or failed.
#
# Best-effort: a missing or refused inhibitor (no logind session, SSH without
# polkit, WSL without systemd) never fails the run. The outcome goes in the
# report header, so a reader knows whether the run was protected. System
# sleep only -- the display may still sleep and the screen may lock.
KEEP_AWAKE_PID=""
KEEP_AWAKE_STATUS="not attempted"
start_keep_awake() {
    local tool
    case "$(uname -s)" in
        Darwin)
            if ! command -v caffeinate >/dev/null 2>&1; then
                KEEP_AWAKE_STATUS="unavailable (caffeinate not found) -- the host may sleep during the run"
                return 0
            fi
            tool="caffeinate"
            caffeinate -i -w "$$" >/dev/null 2>&1 &
            ;;
        Linux)
            if ! command -v systemd-inhibit >/dev/null 2>&1; then
                KEEP_AWAKE_STATUS="unavailable (systemd-inhibit not found) -- the host may sleep during the run"
                return 0
            fi
            tool="systemd-inhibit"
            systemd-inhibit --what=idle:sleep --who="LDM verification" \
                --why="LDM E2E verification run in progress" --mode=block \
                tail --pid="$$" -f /dev/null >/dev/null 2>&1 &
            ;;
        *)
            KEEP_AWAKE_STATUS="unavailable (no inhibitor for $(uname -s)) -- the host may sleep during the run"
            return 0
            ;;
    esac
    KEEP_AWAKE_PID=$!
    # A refused inhibitor exits at once; one that holds stays running.
    sleep 1
    if kill -0 "$KEEP_AWAKE_PID" 2>/dev/null; then
        KEEP_AWAKE_STATUS="active ($tool; released on exit)"
    else
        KEEP_AWAKE_PID=""
        KEEP_AWAKE_STATUS="unavailable ($tool refused) -- the host may sleep during the run"
    fi
    # WSL: this holds the Linux side only. The Windows host sleeps on its own
    # terms and takes the WSL VM with it.
    if grep -qi microsoft /proc/version 2>/dev/null; then
        KEEP_AWAKE_STATUS="$KEEP_AWAKE_STATUS; WSL: the Windows host's own sleep is not covered"
    fi
}
stop_keep_awake() {
    if [ -n "$KEEP_AWAKE_PID" ]; then
        kill "$KEEP_AWAKE_PID" 2>/dev/null || true
        wait "$KEEP_AWAKE_PID" 2>/dev/null || true
        KEEP_AWAKE_PID=""
    fi
}

# LDM-#2650: a progress bar pinned to the bottom row of the terminal, so a
# run that prints hundreds of lines over an hour shows at a glance how far it
# has got. The console output is unchanged: everything still scrolls, inside a
# scroll region that stops one row short of the bottom.
#
# Written to the terminal itself, never to stdout, so it cannot reach the
# report, `tee`, or a `{ ... } > file` block. Off when stdout is not a
# terminal (CI, piped), when TERM is dumb, or with LDM_VERIFY_NO_PROGRESS=1.
# LDM_VERIFY_PROGRESS_TTY names the device to draw on; the tests point it at a
# file, which also skips the terminal check.
#
# progress_phase records every milestone whether or not a bar is drawn, and
# the EXIT trap writes them to the report as "Phase timings". The percentages
# are each phase's average share of the six v2.27.2-pre.6 runs (LDM-#2656);
# re-tune them from those timings when the phases change.
PROGRESS_ENABLED=false
PROGRESS_PCT=0
PROGRESS_LABEL="Preparing"
PROGRESS_START=$(date +%s)
PROGRESS_LOG=()
PROGRESS_FD_OPEN=false
progress_init() {
    local tty="${LDM_VERIFY_PROGRESS_TTY:-/dev/tty}"
    [ "${LDM_VERIFY_NO_PROGRESS:-}" = "1" ] && return 0
    if [ -z "${LDM_VERIFY_PROGRESS_TTY:-}" ]; then
        [ -t 1 ] || return 0
        case "${TERM:-dumb}" in dumb | "") return 0 ;; esac
    fi
    # shellcheck disable=SC2093
    { exec 9>"$tty"; } 2>/dev/null || return 0
    PROGRESS_FD_OPEN=true
    PROGRESS_ENABLED=true
    progress_region
    trap 'progress_region' WINCH
    progress_draw
}
progress_size() {
    # stty asks the terminal itself; tput inside $( ) sees a pipe on stdout
    # and can answer with terminfo's 24x80 instead of the real window.
    local size
    size=$(stty size <"${LDM_VERIFY_PROGRESS_TTY:-/dev/tty}" 2>/dev/null || true)
    PROGRESS_ROWS="${size% *}"
    PROGRESS_COLS="${size#* }"
    if [ -z "$size" ]; then
        PROGRESS_ROWS=$(tput lines 2>/dev/null || echo "${LINES:-24}")
        PROGRESS_COLS=$(tput cols 2>/dev/null || echo "${COLUMNS:-80}")
    fi
    case "$PROGRESS_ROWS" in '' | *[!0-9]*) PROGRESS_ROWS=24 ;; esac
    case "$PROGRESS_COLS" in '' | *[!0-9]*) PROGRESS_COLS=80 ;; esac
}
progress_region() {
    "$PROGRESS_ENABLED" || return 0
    progress_size
    # A newline then up one, so the cursor is never on the row being taken;
    # DECSTBM homes the cursor, hence the save/restore (ESC 7 / ESC 8) around
    # it. \e7 rather than \0337: printf would read the latter as octal 337.
    printf '\n\033[1A\e7\033[1;%dr\e8' "$((PROGRESS_ROWS - 1))" >&9
    progress_draw
}
progress_draw() {
    "$PROGRESS_ENABLED" || return 0
    progress_size
    local width=20 filled bar="" i elapsed line
    filled=$((PROGRESS_PCT * width / 100))
    for ((i = 0; i < width; i++)); do
        if [ "$i" -lt "$filled" ]; then bar="${bar}#"; else bar="${bar}-"; fi
    done
    elapsed=$(($(date +%s) - PROGRESS_START))
    line=$(printf '[%s] %3d%%  %s   %dm%02ds' "$bar" "$PROGRESS_PCT" "$PROGRESS_LABEL" \
        "$((elapsed / 60))" "$((elapsed % 60))")
    line="${line:0:$((PROGRESS_COLS - 1))}"
    printf '\e7\033[%d;1H\033[2K%s\e8' "$PROGRESS_ROWS" "$line" >&9
}
progress_phase() {
    PROGRESS_PCT="$1"
    PROGRESS_LABEL="$2"
    PROGRESS_LOG+=("$(date +%s)|$1|$2")
    check_close
    progress_draw
}
progress_end() {
    if "$PROGRESS_ENABLED"; then
        progress_size
        # Give the row back: clear the bar, drop the scroll region, and leave
        # the cursor on the bottom row so the shell prompt lands below.
        printf '\e7\033[%d;1H\033[2K\e8\033[r\033[%d;1H' "$PROGRESS_ROWS" "$PROGRESS_ROWS" >&9
        PROGRESS_ENABLED=false
        trap - WINCH
    fi
    if "$PROGRESS_FD_OPEN"; then
        exec 9>&-
        PROGRESS_FD_OPEN=false
    fi
}
# LDM-#2662: the Guardrails phase is about a quarter of a run, and its phase
# timing cannot say which of its ~40 checks takes the time. check_step prints
# a check's ">> ..." heading and records when it began; the next heading, or
# the next milestone, ends it. `if` rather than `&&`: under `set -e` a false
# test as a function's last command would end the run.
CHECK_LOG=()
check_step() {
    CHECK_LOG+=("$(date +%s)|$1")
    echo ">> $1..."
}
check_close() {
    local n=${#CHECK_LOG[@]}
    if [ "$n" -gt 0 ] && [ -n "${CHECK_LOG[$((n - 1))]#*|}" ]; then
        CHECK_LOG+=("$(date +%s)|")
    fi
    return 0
}
# The "Guardrails check timings" footer, in run order.
check_timings() {
    local n=${#CHECK_LOG[@]} i start label next took
    [ "$n" -gt 0 ] || return 0
    echo ""
    echo "Guardrails check timings (LDM-#2662):"
    for ((i = 0; i < n; i++)); do
        start="${CHECK_LOG[$i]%%|*}"
        label="${CHECK_LOG[$i]#*|}"
        # An empty label is the end marker a milestone wrote.
        if [ -z "$label" ]; then continue; fi
        if [ $((i + 1)) -lt "$n" ]; then
            next="${CHECK_LOG[$((i + 1))]%%|*}"
        else
            next=$(date +%s)
        fi
        took=$((next - start))
        printf '  %3dm%02ds  %s\n' "$((took / 60))" "$((took % 60))" "$label"
    done
}
# The "Phase timings" footer: each milestone and how long the run spent in it.
progress_timings() {
    local n=${#PROGRESS_LOG[@]} i entry start pct label next took
    [ "$n" -gt 0 ] || return 0
    echo ""
    echo "Phase timings (LDM-#2650):"
    for ((i = 0; i < n; i++)); do
        entry="${PROGRESS_LOG[$i]}"
        start="${entry%%|*}"
        pct="${entry#*|}"
        label="${pct#*|}"
        pct="${pct%%|*}"
        if [ $((i + 1)) -lt "$n" ]; then
            next="${PROGRESS_LOG[$((i + 1))]%%|*}"
        else
            next=$(date +%s)
        fi
        took=$((next - start))
        printf '  %3d%%  %3dm%02ds  %s\n' "$pct" "$((took / 60))" "$((took % 60))" "$label"
    done
    took=$(($(date +%s) - PROGRESS_START))
    printf '  total %dm%02ds\n' "$((took / 60))" "$((took % 60))"
}

start_keep_awake
progress_init
progress_phase 0 "Preparing the environment"

{
    echo "=== LDM BINARY VERIFICATION REPORT ==="
    echo "Timestamp:    $(date)"
    echo "Hostname:     $HOSTNAME"
    echo "Platform:     $PLATFORM_INFO"
    print_env_label_line "${LDM_ENV_LABEL:-}"
    print_run_context_line "${LDM_RUN_CONTEXT:-}"
    # LDM-#1975: a partial run declares itself IN THE REPORT. The report is the
    # artefact that is archived and read afterwards, and a warning 200 lines up
    # the scroll does not survive into it -- the same reasoning the LDM-#1529
    # version-mismatch gate is built on.
    if [ "$LDM_E2E_SECTIONS" != "all" ]; then
        echo "Sections:     $LDM_E2E_SECTIONS (PARTIAL RUN -- not a full verification)"
    fi
    echo "Binary:       $(which "$LDM_CMD")"
    echo "Keep-awake:   $KEEP_AWAKE_STATUS"
} >"$RESULTS_FILE_TMP"

# LDM-#1058: extracted into a named function (still in this same file --
# the real verification workflow copies just this one file onto test rigs
# with no git checkout and no accompanying lib/ directory, see #1049, so
# splitting this into a separate sourced file would break that) so it can be
# tested in isolation (see ldm_core/tests/test_verify_scripts.py) without
# needing a full E2E Docker/ldm run. This logic has had 3 real bugs this
# cycle already (#1047, #1049, #1058).
print_version_banner() {
    local installed_version_raw="$1"
    local installed_version
    installed_version=$(echo "$installed_version_raw" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.]+)?' | head -1)

    echo "Version:      $installed_version_raw"
    echo "Script Ver:   $SCRIPT_VERSION"

    if [ -n "$installed_version" ] && [ "$installed_version" != "$SCRIPT_VERSION" ]; then
        # LDM-#1529: a mismatched run answers a question nobody asked. It
        # exercises THIS binary with THAT version's assertions, so a check
        # added for the new version is absent while the report looks complete,
        # and a check removed in it still runs and can fail for a reason that
        # no longer applies. The report is then committed as a permanent
        # record under the Honesty Rule, and a warning 200 lines up the scroll
        # does not survive into the file the way the version headers do.
        #
        # Verifying a deliberately older or newer binary remains possible --
        # it just has to be declared rather than assumed from silence.
        if [ "$ALLOW_VERSION_MISMATCH" = true ]; then
            echo "⚠️  Version mismatch ACCEPTED via --allow-version-mismatch:"
            echo "   script v$SCRIPT_VERSION vs installed ldm v$installed_version."
            echo "   This report deliberately verifies a different binary than the script targets."
        else
            echo "❌ ERROR: this script (v$SCRIPT_VERSION) does not match the installed ldm binary (v$installed_version)."
            echo "   Refusing to run: the report would claim to verify one version while exercising another."
            # LDM-#1049: the real verification workflow copies this script onto
            # plain test rigs with no git checkout at all (upgrade the target
            # machine via `ldm system upgrade --beta`, copy the script over, run
            # it) -- `git checkout` is useless advice there. A raw-file download
            # keyed to the installed binary's own version needs no git and
            # resolves correctly whether that binary is stable or pre-release.
            #
            # LDM-#1613: for a `-pre.N` binary that key must be the RELEASE
            # BRANCH, not the tag. Tags are immutable under the Burn Rule, so a
            # harness fix landed after the tag was cut is unreachable from the
            # tag URL forever -- the hint would serve the broken script for
            # ever. Hit for real on #1610/#1612: the PowerShell 5.1 parse fix
            # was on release/v2.21.0 and master, but v2.21.0-pre.2 contained
            # none of it. release/vX.Y.Z is the only ref carrying both the fix
            # and the matching SCRIPT_VERSION stamp that sync_compatibility.py
            # requires. A stable version's tag is immutable BY DESIGN -- it is
            # exactly what shipped -- so that case keeps the tag, which also
            # matters because release/vX.Y.Z is deleted once the version is
            # promoted: the branch exists exactly while `-pre.N` builds are in
            # flight, which is exactly when this hint is reached.
            #
            # raw.githubusercontent.com resolves a slashed ref in this position
            # (verified: 200 for a `fix/...` branch); scripts/manage_target_nodes.py
            # already relies on the same `release/vX.Y.Z` URL form.
            local repull_ref="v$installed_version"
            case "$installed_version" in
                *-pre.*) repull_ref="release/v${installed_version%%-pre.*}" ;;
            esac
            echo "   re-pull this script: curl -fsSL \"https://raw.githubusercontent.com/peterrichards-lr/liferay-docker-manager/$repull_ref/scripts/verify_e2e_refactor.sh\" -o scripts/verify_e2e_refactor.sh"
            echo "   or, if the mismatch is deliberate, re-run with --allow-version-mismatch"
        fi
    fi
}

# LDM-#1011 follow-up: tee (not just write) the version lines so both the
# installed binary version and this script's own SCRIPT_VERSION are visible
# on the console as the run starts, not only inside the report afterward.
print_version_banner "$INSTALLED_VERSION_RAW" | tee -a "$RESULTS_FILE_TMP"

# LDM-#1529: the banner is piped to `tee`, so its exit status is tee's and a
# `return 1` inside it would be silently discarded -- the same pipeline trap
# that hides a failing command behind a successful `| tail`. The decision is
# therefore made here, outside the pipeline, using the same comparison.
# Same extraction the banner uses at line ~109 -- deliberately identical, so
# the gate and the version it prints can never disagree.
_installed_for_gate=$(echo "$INSTALLED_VERSION_RAW" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.]+)?' | head -1)
if [ -n "$_installed_for_gate" ] \
   && [ "$_installed_for_gate" != "unknown" ] \
   && [ "$_installed_for_gate" != "$SCRIPT_VERSION" ] \
   && [ "$ALLOW_VERSION_MISMATCH" != true ]; then
    echo "" >&2
    echo "❌ Refusing to run: script v$SCRIPT_VERSION vs installed ldm v$_installed_for_gate." >&2
    echo "   A report from a mismatched run claims to verify one version while" >&2
    echo "   exercising another, and it is committed as a permanent record." >&2
    echo "   Re-pull the script for the installed binary, or pass" >&2
    echo "   --allow-version-mismatch if the difference is deliberate." >&2
    exit 1
fi

# LDM-#2142: record the WSL version when this run is inside WSL.
#
# The native-WSL2 compatibility-matrix row published a WSL version that no
# report contained: sync_compatibility.py had nowhere to read it from, so it
# came from a hardcoded constant -- correct only until the lab machine
# upgraded, which it did mid-cycle (2.4.4 -> 3.0.3.0) with nothing to notice.
#
# Pure, so it can be exercised in a test without WSL: $1 is the text of
# /proc/version, $2 the output of `wsl.exe --version`. Emits nothing outside
# WSL, so every other platform's report is unchanged. Inside WSL it always
# emits the line, with `unknown` when the version cannot be read (interop
# disabled, or an inbox WSL whose wsl.exe has no --version), so a report that
# could not tell is distinguishable from one that predates this line.
#
# `wsl.exe --version` puts the WSL version on its FIRST line. The label is
# localised, so the version is taken as the first dotted number on that line
# rather than by matching "WSL version:". Its output is UTF-16LE; the caller
# strips the NULs and carriage returns before it reaches here.
print_wsl_version_line() {
    local proc_version="${1:-}" wsl_out="${2:-}"
    case "$proc_version" in
        *[Mm]icrosoft*) ;;
        *) return 0 ;;
    esac
    local first ver
    first=$(printf '%s\n' "$wsl_out" | tr -d '\r' | grep -v '^[[:space:]]*$' | head -1)
    ver=$(printf '%s\n' "$first" | grep -oE '[0-9]+(\.[0-9]+)+' | head -1)
    echo "WSL:       ${ver:-unknown}"
}

# Gathered here rather than inside the function so the function stays pure.
# `wsl.exe` is reached through interop; it is bounded where `timeout` exists,
# because a wedged interop call must not stall the report header.
WSL_PROC_VERSION=$(cat /proc/version 2>/dev/null || true)
WSL_EXE_OUTPUT=""
case "$WSL_PROC_VERSION" in
    *[Mm]icrosoft*)
        if command -v wsl.exe >/dev/null 2>&1; then
            if command -v timeout >/dev/null 2>&1; then
                WSL_EXE_OUTPUT=$(timeout 15 wsl.exe --version 2>/dev/null | tr -d '\000\r' || true)
            else
                WSL_EXE_OUTPUT=$(wsl.exe --version 2>/dev/null | tr -d '\000\r' || true)
            fi
        fi
        ;;
esac

{
    if command -v docker &>/dev/null; then
        echo "Docker:    $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo "running")"
        if docker compose version &>/dev/null; then
            echo "Compose:   $(docker compose version --short 2>/dev/null || echo "detected")"
        fi
    fi
    print_wsl_version_line "$WSL_PROC_VERSION" "$WSL_EXE_OUTPUT"
    echo ""
} >>"$RESULTS_FILE_TMP"

# Helpers
get_hash() {
    if command -v md5sum >/dev/null 2>&1; then echo "$1" | md5sum | cut -c1-8
    elif command -v md5 >/dev/null 2>&1; then echo "$1" | md5 | cut -c1-8
    else date +%s | cut -c5-12; fi
}

# LDM-#2216: capture the container that actually failed, and say what state
# it was in.
#
# Three defects this replaces, each of which looked like it worked:
#
#   * `${PROJECT_NAME}-db-1` never matched anything. LDM sets an explicit
#     `container_name`, so the database is `<project>-db` -- compose only
#     appends `-1` when it is left to name the container itself. Database
#     logs had therefore never been captured, on any platform, since this
#     helper was written.
#   * `${ROUNDTRIP_PROJECT}` was absent. When the round trip was what failed,
#     the dump emitted the SOURCE project's logs under a correct-looking
#     heading -- in the pre.8 macOS report, stamped an hour before the
#     failure they were supposed to explain.
#   * `docker ps -a | grep -q "$container"` matched on a SUBSTRING, so
#     `${PROJECT_NAME}` was satisfied by `${PROJECT_NAME}-roundtrip`. The
#     guard passed, `docker logs` then resolved the exact name only, and the
#     mismatch was invisible.
#
# The state line matters as much as the logs. A boot that compose aborts with
# "dependency failed to start ... is unhealthy" leaves nothing in the logs
# saying so -- the portal is mid-boot and perfectly happy. `OOMKilled` and the
# failing streak are what distinguish a host that ran out of memory from a
# genuine boot failure, and that distinction decides whether a fix belongs in
# a script or in `ldm_core`.
# LDM-#2221: the capture takes its container NAMES as arguments, because the
# finalizer is too late for some of them.
#
# LDM-#2216 added the round-trip project to the finalizer's list and it never
# once matched: the round trip removes its own project six lines after
# reporting the failure, and the finalizer runs at the end of the script. Three
# reports on three platforms carried the heading and no round-trip container,
# which reads exactly like "it was never created". A caller that is about to
# destroy something captures it itself, first.
# LDM-#2667: a restart that hangs on "Waiting on startup required bundles"
# leaves nothing in the log saying WHAT is waiting -- the same line repeats
# once a minute until the wait times out. Two things answer it, and both are
# gone once the container is removed, so they are taken here, while it still
# runs: the OSGi state the boot read (when was it last written, and how much
# of it is there), and the threads that are blocked. Only for a container that
# is running AND logged the hang, so every other failure report is unchanged.
# The in-container command carries no double quotes: the PowerShell twin
# passes the same string to `docker exec`, and Windows PowerShell 5.1 strips
# embedded quotes from native arguments.
# shellcheck disable=SC2016 # expanded inside the container, not here
OSGI_STATE_PROBE='cd /opt/liferay/osgi/state && echo files=$(find . -type f | wc -l) size_kb=$(du -sk . | cut -f1) && find . -type f -exec ls -l --time-style=full-iso {} + | sort -k6,7 -r | head -5'
capture_startup_hang() {
    # `local`: the caller loops over `container`, and bash variables are global.
    local hung="$1"
    [ "$(docker inspect --format '{{.State.Running}}' "$hung" 2>/dev/null)" = "true" ] || return 0
    docker logs "$hung" 2>&1 | grep -q 'Waiting on startup required bundles' || return 0
    echo "   OSGi state, newest files first (LDM-#2667):"
    docker exec "$hung" sh -c "$OSGI_STATE_PROBE" 2>&1 | head -n 10 | sed 's/^/     /'
    echo "   thread dump: main, WAB, theme and Equinox threads (LDM-#2667):"
    # Paragraph mode: jcmd separates threads with a blank line.
    docker exec "$hung" jcmd org.apache.catalina.startup.Bootstrap Thread.print 2>&1 \
        | awk 'BEGIN { RS = ""; ORS = "\n\n" } /^"main"|WabGenerator|theme|Start Level|Equinox/' \
        | head -n 300 | sed 's/^/     /'
}

capture_container_diagnostics() {
    for container in "$@"; do
        # -qxF: exact whole line, literal. An unanchored match is what let a
        # project name be satisfied by its own round-trip sibling.
        if docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qxF "$container"; then
            # One redirect for the group (SC2129), not four for the parts.
            {
                echo ">> Logs for $container:"
                docker inspect --format \
                    '   state={{.State.Status}} exit={{.State.ExitCode}} oom-killed={{.State.OOMKilled}} health={{if .State.Health}}{{.State.Health.Status}} failing-streak={{.State.Health.FailingStreak}}{{else}}none{{end}}' \
                    "$container" 2>&1
                # The healthcheck's own output, which `docker logs` never
                # carries. Docker retains the last five probes; truncated so a
                # chatty probe cannot bury the logs underneath it.
                docker inspect --format \
                    '{{if .State.Health}}{{range .State.Health.Log}}   probe exit={{.ExitCode}}: {{.Output}}
{{end}}{{end}}' "$container" 2>/dev/null | head -c 2000
                # LDM-#2290: the FIRST errors, not only the tail. A boot that
                # hangs ends in a wall of stack frames, so the last 50 lines
                # held no exception message at all -- an OrbStack round-trip
                # failure could not be diagnosed from its own report. Messages
                # and their causes come first; frames ("at ...") are dropped.
                echo "   first errors:"
                docker logs "$container" 2>&1 \
                    | grep -E 'ERROR|FATAL|Exception|Caused by' \
                    | grep -vE '^[[:space:]]+at ' \
                    | head -n 25 | cut -c1-400 | sed 's/^/     /'
                capture_startup_hang "$container"
                echo "   last 50 lines:"
                docker logs "$container" --tail 50 2>&1
            } >> "$RESULTS_FILE_TMP"
        fi
    done
}

capture_logs_on_failure() {
    echo -e "\n--- FAILURE DEBUG LOGS ---" >> "$RESULTS_FILE_TMP"
    # The round-trip project is deliberately NOT here: by the time this runs it
    # has been removed, and the round trip captures it at the point of failure.
    capture_container_diagnostics \
        liferay-proxy-global liferay-search-global \
        "${PROJECT_NAME}" "${PROJECT_NAME}-db"
}

# LDM-#1255: Liferay writes its OSGi runtime state (state, modules, configs,
# marketplace, client-extensions, log4j) into the bind-mounted workspace as the
# *container's* UID. On Linux and WSL that ownership is preserved on the host,
# so the invoking user cannot unlink those directories and a plain `rm -rf`
# fails -- previously in silence, leaving an undeletable work dir behind.
#
# LDM already solves this internally: safe_rmtree() retries after
# reclaim_volume_permissions(), which fixes ownership via a throwaway
# container. This applies the same mechanism to the script's own fallback.
remove_workspace_dir() {
    local target="$1"
    [ -d "$target" ] || return 0

    if rm -rf "$target" 2>/dev/null && [ ! -d "$target" ]; then
        return 0
    fi

    local parent base
    parent="$(cd "$(dirname "$target")" && pwd)"
    base="$(basename "$target")"

    echo "ℹ  Permission denied removing ${target}; reclaiming ownership via container..."
    docker run --rm -v "${parent}:/target" alpine:3 rm -rf "/target/${base}" >/dev/null 2>&1 || true

    if [ -d "$target" ]; then
        echo "⚠  Could not remove ${target}. Remove it manually with:"
        echo "     docker run --rm -v \"${parent}:/target\" alpine:3 rm -rf \"/target/${base}\""
        return 1
    fi
    return 0
}

# LDM-#1383: the artefacts of the two checks below are torn down inline as
# soon as each check finishes, and again from the exit trap. Leaving a Docker
# context behind is not merely untidy: every later `ldm list`/`ldm status` in
# this suite would then resolve `docker --context` against an unroutable
# TEST-NET-1 address and block on an SSH connect timeout, turning one failed
# check into a suite that appears to hang.
# LDM-#2131: named here, above the trap helper that removes them, so a run
# killed part-way cleans up as well as one that completes.
ROUNDTRIP_PROJECT="${PROJECT_NAME}-roundtrip"
ROUNDTRIP_PKG_DIR="${LDM_WORKSPACE}/.ldm-roundtrip-pkg"

cleanup_1383_artifacts() {
    "$LDM_CMD" -y target rm "$ANNOUNCE_TEST_NODE" >/dev/null 2>&1 || true
    docker context rm "$ANNOUNCE_TEST_NODE" >/dev/null 2>&1 || true
    "$LDM_CMD" -y rm "$ANNOUNCE_TEST_PROJ" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${ANNOUNCE_TEST_PROJ}"
    docker rm -f "$PORT_HOLDER" >/dev/null 2>&1 || true
    "$LDM_CMD" -y rm "$PORTCONFLICT_PROJ" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${PORTCONFLICT_PROJ}"
    # LDM-#1621: verify_ldmp_manifest_refusal tears its own fixture down before
    # it asserts, so this only matters if the run is killed between the import
    # and that cleanup. Nothing is created when the control is working.
    "$LDM_CMD" -y rm "$LDMP_REFUSAL_PROJECT" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${LDMP_REFUSAL_PROJECT}" "${LDM_WORKSPACE:?}/.ldm_temp"
    # LDM-#2175: verify_portless_redirect_rewrite removes its own project; this
    # is for a run killed part-way through it.
    "$LDM_CMD" -y rm "$PORTLESS_PROJECT" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${PORTLESS_PROJECT}" "${LDM_WORKSPACE:?}/${PORTLESS_PROJECT}-cx-src"
    # LDM-#2131: the round trip's own artefacts. The package is ~1 GB, so a
    # run killed between packing and the teardown below would leave a
    # gigabyte behind on a machine that may already be short of space.
    "$LDM_CMD" -y rm "$ROUNDTRIP_PROJECT" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${ROUNDTRIP_PROJECT}" "${ROUNDTRIP_PKG_DIR:-/nonexistent}"
}

# LDM-#2111: anything the EXIT trap says must reach the report, not just the
# console. The trap runs on both sides of report finalisation, so this writes
# to whichever file currently exists: RESULTS_FILE_TMP before the move,
# FINAL_REPORT_PATH after it.
#
# This is not cosmetic. "Other LDM projects are running ... Skipping global
# infrastructure cleanup" was printed on three verification runs and recorded
# on none -- it is the line that explains why the proxy survived on 8443, and
# having it would have identified LDM-#2112 immediately.
trap_report() {
    if [ -n "${RESULTS_FILE_TMP:-}" ] && [ -f "$RESULTS_FILE_TMP" ]; then
        echo "$1" | tee -a "$RESULTS_FILE_TMP"
    elif [ -n "${FINAL_REPORT_PATH:-}" ] && [ -f "$FINAL_REPORT_PATH" ]; then
        echo "$1" | tee -a "$FINAL_REPORT_PATH"
    else
        echo "$1"
    fi
}

# LDM-#2121: the running LDM projects other than the one named.
#
# `ldm list --json` is authoritative about what is an LDM project; `docker ps`
# is authoritative only about what is a container, which is why matching names
# against a hand-maintained pattern drifted the moment the suite grew two more
# services.
pick_free_port() {
    # LDM-#2136: the suite asked for a hardcoded 8443 and then DEMANDED 8443.
    # When something already holds it, LDM detects the conflict and selects
    # 8444 -- correct, documented behaviour, the same mechanism that prints
    # "Global HTTP proxy port 80 is in use on the host. Using 81 instead."
    # The check had no branch for that and exited 1, reporting a product
    # failure that had not happened. It aborted the WSL2 verification of
    # v2.26.5-pre.5 at section 2, on a host where ports 80 and 18080 are
    # permanently held by a non-Docker listener.
    #
    # So ask for a port that is free RIGHT NOW and assert on that one. The
    # assertion stays strict on purpose: asserting merely "whatever LDM
    # reported" would pass if LDM ignored --ssl-port altogether, which is the
    # thing being verified. If LDM moves off a port that was free moments
    # before, that is still a failure and still exits 1.
    local preferred="$1"
    local py="${VENV_PYTHON:-}"
    if [ -z "$py" ] || [ ! -x "$py" ]; then
        py=$(command -v python3 2>/dev/null || true)
    fi
    if [ -z "$py" ]; then
        echo "$preferred"
        return 0
    fi
    "$py" -c 'import socket, sys
pref = int(sys.argv[1])
s = socket.socket()
try:
    s.bind(("", pref))
    port = pref
except OSError:
    s.close()
    s = socket.socket()
    s.bind(("", 0))
    port = s.getsockname()[1]
print(port)
s.close()' "$preferred" 2>/dev/null || echo "$preferred"
}

list_running_projects_except() {
    local mine="$1"

    # The EXIT trap is registered long before VENV_PYTHON is assigned, so an
    # early failure reaches this with no interpreter. Falling back to the
    # system python3 covers that; if even that is missing, the answer is
    # UNKNOWN and must not be read as "nothing else is running" -- that would
    # tear down the shared proxy and search node on the strength of a question
    # that was never asked. The caller treats any non-empty value as "skip",
    # so the sentinel fails safe in the same direction the old grep did.
    local py="${VENV_PYTHON:-}"
    if [ -z "$py" ] || [ ! -x "$py" ]; then
        py=$(command -v python3 2>/dev/null || true)
    fi
    if [ -z "$py" ]; then
        echo "__unknown__"
        return 0
    fi

    "$LDM_CMD" list --json 2>/dev/null \
        | "$py" -c 'import json,sys
mine = sys.argv[1]
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
print(" ".join(
    r.get("project", "?") for r in rows
    if str(r.get("status", "")).lower() == "running"
    and r.get("project") != mine
))' "$mine" 2>/dev/null || true
}

restore_shared_infrastructure() {
    # LDM-#2112: called at the very END of the trap, after this run's project
    # has been torn down. The first version ran at the TOP and was refused on
    # every platform: `ldm infra setup --force-recreate` declines while LDM
    # projects are running, the suite's own project was still up, and `-y` is
    # --non-interactive, not --force. The failure went only to the console
    # (LDM-#2111), so three verification runs reported pass with the proxy
    # still on 8443.
    #
    # `_report` appends to the finished report as well, because the report is
    # finalised earlier in the trap than this can safely run. A restore that
    # cannot be seen in the artifact is how this hid.

    # LDM-#2100 / LDM-#2103: shared state this suite changed, put back from
    # the EXIT trap so an early exit cannot skip it. Both defects were the
    # same shape -- cleanup that was correct on the happy path and absent on
    # the paths that actually leave the machine dirty.
    if [ -n "${ORIGINAL_SSL_PORT:-}" ]; then
        local current
        current=$(docker inspect liferay-proxy-global \
            --format '{{(index (index .NetworkSettings.Ports "443/tcp") 0).HostPort}}' \
            2>/dev/null | tr -d '\r')
        if [ -n "$current" ] && [ "$current" != "$ORIGINAL_SSL_PORT" ]; then
            trap_report "ℹ  Restoring the global proxy to SSL port ${ORIGINAL_SSL_PORT} (was ${current})."
            # --force as well as -y: -y is --non-interactive, and the
            # recreate guard honours --force only. Anything still running at
            # this point is not this suite's.
            if "$LDM_CMD" -y --force infra setup --ssl-port "$ORIGINAL_SSL_PORT" \
                --force-recreate >/dev/null 2>&1; then
                local now
                now=$(docker inspect liferay-proxy-global \
                    --format '{{(index (index .NetworkSettings.Ports "443/tcp") 0).HostPort}}' \
                    2>/dev/null | tr -d '\r')
                if [ "$now" = "$ORIGINAL_SSL_PORT" ]; then
                    trap_report "✅ Global proxy restored to SSL port ${ORIGINAL_SSL_PORT}."
                else
                    trap_report "⚠️  Restore reported success but the proxy is on '${now:-none}', not ${ORIGINAL_SSL_PORT}."
                fi
            else
                trap_report "⚠️  Could not restore the global proxy to port ${ORIGINAL_SSL_PORT}; run 'ldm infra setup --ssl-port ${ORIGINAL_SSL_PORT} --force-recreate' by hand."
            fi
        fi
    fi

    # LDM-#2103: the shared-DB boot check removes this inline at the end of
    # its own function, which covers its failure paths but not an abort
    # between creating the directory and reaching that line. Swept by
    # prefix, which is safe because the prefix is the suite's own.
    if [ -n "${LDM_WORKSPACE:-}" ]; then
        rm -rf "${LDM_WORKSPACE:?}"/sharedboot-* 2>/dev/null || true
    fi
}

cleanup_test_projects() {
    local EXIT_CODE=$?
    set +e
    progress_phase 99 "Cleaning up"

    # LDM-#1436: leave the project directory before asking LDM to delete it.
    #
    # The run `cd`s into "$LDM_WORKSPACE/$PROJECT_NAME" (see the standalone
    # project section) and never returns, so this EXIT trap fired with the shell
    # still inside the directory it was about to remove. LDM refused, correctly:
    #
    #   Safety Violation: Cannot delete current working directory or its parent:
    #   .../e2e-work-dir-59746/ldm-smoke-test-59746
    #
    # That guard is right and must not be worked around -- deleting the shell's
    # own cwd leaves the caller in a directory that no longer exists. The script
    # is what was wrong.
    #
    # This failed on pre.8, pre.9 and pre.10 including runs that otherwise
    # passed, and the cause stayed unknown for three release cycles because the
    # output was discarded (#1255 recovered the exit code, #1440 the message).
    # The message is what identified it, on the first run that printed one.
    cd "$ORIGINAL_PWD" 2>/dev/null || cd / || true

    # LDM-#2761: a pass is something the run REACHES, not the absence of an
    # error code. A run stopped during "Preparing isolated test environment"
    # arrived here with $? = 0 and wrote a -pass report although no assertion
    # had run -- and a -pass report is what sync_compatibility.py reads. So an
    # exit that never reached the last line is a failure, whatever $? says.
    if [ "$EXIT_CODE" -eq 0 ] && [ "${E2E_REACHED_END:-false}" != true ]; then
        EXIT_CODE=1
        trap_report "!!! The run stopped before its last check (killed or interrupted?), so it is not a pass (LDM-#2761) !!!"
    fi

    local status="pass"
    if [ $EXIT_CODE -ne 0 ]; then
        status="fail"
        capture_logs_on_failure
        trap_report "!!! VERIFICATION FAILED (Exit Code: $EXIT_CODE) !!!"
    fi

    local env_slug
    env_slug=$("$LDM_CMD" system doctor --slug 2>/dev/null | tr -d '\r' | tr ' ' '-')
    local final_name
    final_name="verify-${env_slug:-unknown}-${TIMESTAMP}-${status}.txt"
    
    if [ -d "${LDM_WORKSPACE_DIR_NAME}/${PROJECT_NAME}/test-results" ]; then
        cp -r "${LDM_WORKSPACE_DIR_NAME}/${PROJECT_NAME}/test-results" "${ORIGINAL_PWD}/" 2>/dev/null || true
    fi

    if [ "$status" == "pass" ] && [ -f "$RESULTS_FILE_TMP" ]; then
        # LDM-#1975: "ALL" is a claim about coverage, so only a full run makes it.
        if [ "$LDM_E2E_SECTIONS" = "all" ]; then
            echo -e "\n🎯 ALL E2E VERIFICATIONS PASSED!" >> "$RESULTS_FILE_TMP"
        else
            echo -e "\n🎯 E2E SECTIONS PASSED: ${LDM_E2E_SECTIONS} (PARTIAL RUN)" >> "$RESULTS_FILE_TMP"
        fi
    fi

    if [ -f "$RESULTS_FILE_TMP" ]; then
        mv "$RESULTS_FILE_TMP" "${ORIGINAL_PWD}/${final_name}"
        # LDM-#2112: the late restore appends here, the report having already
        # been finalised by this point.
        FINAL_REPORT_PATH="${ORIGINAL_PWD}/${final_name}"
        # LDM-#1486: the marker must follow $status. This printed a green
        # tick on a FAILING run -- "✅ Verification Complete (fail)" -- and the
        # tail of the output is what a human actually reads.
        if [ "$status" == "pass" ]; then
            echo -e "\n✅ Verification Complete ($status)\n📊 Results: $final_name"
        else
            echo -e "\n\033[0;31m❌ Verification FAILED ($status)\033[0m\n📊 Results: $final_name"
        fi
        # LDM-#1975: only a FULL run is archived. references/verification-results
        # is what scripts/sync_compatibility.py builds the compatibility matrix
        # from, and a slice that ran two of the suite's areas would land there
        # indistinguishable from a run that checked everything.
        if [ "$status" == "pass" ] && [ "$LDM_E2E_SECTIONS" = "all" ]; then
            mkdir -p "${ORIGINAL_PWD}/references/verification-results"
            cp "${ORIGINAL_PWD}/${final_name}" "${ORIGINAL_PWD}/references/verification-results/" 2>/dev/null || true
        fi
    fi

    cleanup_1383_artifacts

    if [ "$KEEP_ARTIFACTS" != "true" ]; then
        # LDM-#2121: ask LDM which PROJECTS are running, not `docker ps` which
        # containers exist.
        #
        # The exclusion list named `${PROJECT_NAME}` and `${PROJECT_NAME}-db-1`
        # and nothing else, but a run also creates `${PROJECT_NAME}-db`,
        # `${PROJECT_NAME}-syntheticsvc` and `${PROJECT_NAME}-derivedsvc`. So
        # the suite saw its own containers as "other projects",
        # `other_containers` was never empty, and the global cleanup was
        # skipped on EVERY run -- including on a machine with nothing else on
        # it. Both pre.4 reports show exactly that, and both passed.
        #
        # The LDM-#2085 pre-flight already asks the right question of the right
        # source, and its comment even names this call site as the one that
        # does not. Same question, same source, asked twice.
        local other_containers
        other_containers=$(list_running_projects_except "$PROJECT_NAME")
        if [ -z "${other_containers// /}" ]; then
            trap_report "ℹ  No other LDM projects running. Cleaning up global infrastructure..."
            docker rm -f liferay-proxy-global liferay-search-global liferay-docker-proxy 2>/dev/null || true
        else
            trap_report "ℹ  Other LDM projects are running (${other_containers//$'\n'/, }). Skipping global infrastructure cleanup."
        fi

        # LDM-#1255: do not discard the result. Previously this was
        # `>/dev/null 2>&1 || true`, which swallowed stdout, stderr *and* the
        # exit code -- so a failed project removal was completely invisible and
        # only surfaced later as an undeletable directory.
        #
        # LDM-#1436: that recovered the exit code but still discarded *why*, via
        # `>/dev/null 2>&1`. The removal has failed at the end of every run
        # across pre.8, pre.9 and pre.10 -- including runs that otherwise
        # reported ALL E2E VERIFICATIONS PASSED -- and three release cycles
        # later nobody knows the cause, because the output was thrown away.
        # Capture it and print it, so the next investigation does not start
        # exactly where the last one did.
        local rm_out rm_rc
        set +e
        rm_out=$(LDM_WORKSPACE="${LDM_WORKSPACE}" "$LDM_CMD" -y rm "${PROJECT_NAME}" --delete 2>&1)
        rm_rc=$?
        # LDM-#2761: no `set -e` here. This trap runs under the `set +e` it
        # opens with; turning errexit back on made the first failing command
        # after this point (e.g. `docker_free_gb` before it is defined, on a
        # run killed during preparation) abort the rest of the teardown.
        # LDM-#2035: a run that died before provisioning never created the
        # project, so `rm` correctly reports it missing. Calling that a failure,
        # and claiming the directory may remain, invents a second problem on
        # top of the real one. Evidenced rather than assumed: LDM says missing
        # AND no container carries the name. Anything else falls through to the
        # warning, which is LDM-#1436's signal and must not be swallowed.
        local rm_leftover
        rm_leftover=$(docker ps -a --filter "name=${PROJECT_NAME}" \
            --format '{{.Names}}  {{.Status}}' 2>/dev/null || true)
        if [ "$rm_rc" -ne 0 ] && printf '%s' "$rm_out" | grep -q "not found" \
           && [ -z "$rm_leftover" ]; then
            trap_report "ℹ  No project to remove: the run ended before '${PROJECT_NAME}' was created, and no container carries its name."
        elif [ "$rm_rc" -ne 0 ]; then
            trap_report "⚠  'ldm rm ${PROJECT_NAME} --delete' failed (exit ${rm_rc}); the project directory may remain."
            if [ -n "$rm_out" ]; then
                trap_report "   LDM said:"
                trap_report "$(printf '%s\n' "$rm_out" | sed 's/^/     /')"
            else
                trap_report "   LDM produced no output, which is itself a finding."
            fi
            # The stack still being up is the leading hypothesis (LDM-#1436);
            # record it either way rather than asking the reader to re-run.
            trap_report "   Containers still present for this project:"
            trap_report "$(printf '%s\n' "$rm_leftover" | sed 's/^/     /')"
        fi

        # LDM-#2084: remove every image compose built for THIS run.
        #
        # Scoped to the run's own project name, which carries the random test
        # port, so it cannot match another project, another developer's work,
        # or a base image like liferay/dxp. That scoping is why this is safe
        # as a DEFAULT, where `--prune-after` is not: `docker system prune -af
        # --volumes` reclaims machine-wide and would re-cost a 5 GB Liferay
        # pull on the next run.
        #
        # Reported rather than silent: a cleanup that removes nothing should
        # be visible, because that is exactly how the rmi above failed
        # unnoticed for so long.
        local built_images
        built_images=$(docker images -q --filter "reference=${PROJECT_NAME}-*" 2>/dev/null | sort -u)
        if [ -n "$built_images" ]; then
            local built_count
            built_count=$(printf '%s\n' "$built_images" | grep -c . || true)
            trap_report "ℹ  Removing ${built_count} image(s) built by this run..."
            # shellcheck disable=SC2086
            docker rmi -f $built_images >/dev/null 2>&1 || true
        fi

        # LDM-#2214: remove what this run PULLED and the volumes it created.
        #
        # The delta is the whole design. Anything in the start inventory was
        # on this host before the run and is left alone, so a warm
        # liferay/dxp cache survives -- which is the objection that keeps
        # --prune-after off by default, answered. A concurrent project's
        # volumes were also there at the start, so they survive too;
        # `docker system prune` cannot make that distinction.
        #
        # ONLY ON A PASS. A failed run is about to be re-run, and
        # re-downloading DXP before every diagnosis would make the failure
        # more expensive to investigate than to live with.
        #
        # No `-f`. A forced removal would untag an image a running container
        # is still using; without it Docker simply refuses, which is the
        # correct outcome and is reported below rather than hidden.
        if [ "$status" = "pass" ] && [ "$KEEP_PULLED" != true ]; then
            local end_images end_volumes new_images new_volumes
            end_images="${TMPDIR:-/tmp}/ldm-verify-images-end-$$.txt"
            end_volumes="${TMPDIR:-/tmp}/ldm-verify-volumes-end-$$.txt"
            docker image ls -q --no-trunc 2>/dev/null | sort -u > "$end_images" || true
            docker volume ls --format '{{.Name}}' 2>/dev/null | sort -u > "$end_volumes" || true

            new_images=$(comm -13 "$INVENTORY_START_IMAGES" "$end_images" 2>/dev/null || true)
            new_volumes=$(comm -13 "$INVENTORY_START_VOLUMES" "$end_volumes" 2>/dev/null || true)

            if [ -n "$new_volumes" ]; then
                local vol_count
                vol_count=$(printf '%s\n' "$new_volumes" | grep -c . || true)
                trap_report "ℹ  Removing ${vol_count} volume(s) created by this run..."
                printf '%s\n' "$new_volumes" | while IFS= read -r vol; do
                    [ -n "$vol" ] && docker volume rm "$vol" >/dev/null 2>&1 || true
                done
            fi

            if [ -n "$new_images" ]; then
                local img_count
                img_count=$(printf '%s\n' "$new_images" | grep -c . || true)
                trap_report "ℹ  Removing ${img_count} image(s) pulled by this run..."
                printf '%s\n' "$new_images" | while IFS= read -r img; do
                    [ -n "$img" ] && docker rmi "$img" >/dev/null 2>&1 || true
                done
            fi

            # Honest about what it actually did, in the style of the block
            # above: a reap that removes nothing should be visible, because
            # that is exactly how the rmi above failed unnoticed for so long.
            local left_images left_volumes
            docker image ls -q --no-trunc 2>/dev/null | sort -u > "$end_images" || true
            docker volume ls --format '{{.Name}}' 2>/dev/null | sort -u > "$end_volumes" || true
            left_images=$(comm -13 "$INVENTORY_START_IMAGES" "$end_images" 2>/dev/null | grep -c . || true)
            left_volumes=$(comm -13 "$INVENTORY_START_VOLUMES" "$end_volumes" 2>/dev/null | grep -c . || true)
            if [ "${left_images:-0}" -gt 0 ] || [ "${left_volumes:-0}" -gt 0 ]; then
                trap_report "ℹ  Still present after the reap: ${left_images} image(s), ${left_volumes} volume(s) -- in use, or removed by something else."
            fi
            rm -f "$end_images" "$end_volumes"
        elif [ "$KEEP_PULLED" = true ]; then
            trap_report "ℹ  --keep-pulled: leaving this run's pulled images and created volumes in place."
        else
            trap_report "ℹ  Run failed: keeping this run's pulled images and created volumes for the re-run."
        fi
        rm -f "$INVENTORY_START_IMAGES" "$INVENTORY_START_VOLUMES"

        if [ "$PRUNE_AFTER" = true ]; then
            # Deliberately after the project removal above, so the project's own
            # volumes are already gone and this only reclaims what nothing else
            # owns. Reported, not silent: a prune that removes 50 GB should say
            # so, and one that removes nothing tells you the leak is elsewhere.
            trap_report "ℹ  --prune-after: reclaiming unused Docker resources..."
            trap_report "$(docker system prune -af --volumes 2>&1 | tail -2)" || true
        fi

        # LDM-#1438: report what this run cost, so growth is visible per run
        # rather than discovered at 100% capacity three platforms later.
        local end_docker end_host
        # Defined further down; a run stopped before then has no start figure.
        end_docker=$(declare -F docker_free_gb >/dev/null && docker_free_gb)
        end_host=$(declare -F host_free_gb >/dev/null && host_free_gb)
        if [ -n "$end_docker" ] && [ -n "${DISK_START_DOCKER_GB:-}" ]; then
            local used_docker=$((DISK_START_DOCKER_GB - end_docker))
            local used_host=0
            [ -n "$end_host" ] && [ -n "${DISK_START_HOST_GB:-}" ] &&
                used_host=$((DISK_START_HOST_GB - end_host))
            # Negative means the run reclaimed more than it consumed, which is
            # the outcome to hope for -- say so rather than printing "-3 GB".
            if [ "$used_docker" -lt 0 ]; then
                trap_report "ℹ  Disk: reclaimed $((0 - used_docker)) GB in Docker; ${end_docker} GB now free (host: ${end_host:-?} GB)."
            else
                trap_report "ℹ  Disk: this run consumed ${used_docker} GB in Docker and ${used_host} GB on the host; ${end_docker} GB now free (host: ${end_host:-?} GB)."
            fi
        fi

        # Keep the venv if we are in the repository for developer convenience, otherwise delete
        if [ ! -f "pyproject.toml" ]; then
            remove_workspace_dir "${LDM_WORKSPACE}"
        fi
    fi

    # LDM-#2112: LAST, after this run's project has been torn down above.
    # Running it at the TOP of this trap is what made it fail on all three
    # platforms: the recreate is refused while LDM projects are running.
    restore_shared_infrastructure

    # LDM-#2646: after everything else, so the teardown above is protected too.
    stop_keep_awake

    # LDM-#2650: the phase timings go in the report, then the terminal row
    # is given back. Last, so the bar covered the teardown as well.
    progress_timings | while IFS= read -r line; do trap_report "$line"; done
    check_timings | while IFS= read -r line; do trap_report "$line"; done
    # LDM-#2761: then exit with the verdict, so the script's exit status says
    # what the report's name says -- without it a run turned into a failure
    # above still exited 0.
    progress_end
    exit "$EXIT_CODE"
}

# LDM-#2761: set by the script's last statement, and nowhere else.
E2E_REACHED_END=false
trap cleanup_test_projects EXIT
# LDM-#2761: a signal is a failure with the conventional code, never a pass.
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

log_and_run() {
    progress_draw
    echo ">> $1" | tee -a "$RESULTS_FILE_TMP"
    shift
    local tmp_out
    tmp_out=$(mktemp)

    # We use PIPESTATUS to catch failure of the command even when piped to tee
    # PIPESTATUS[0] is the exit code of the first command in the pipe ($@)
    "$@" 2>&1 | tee "$tmp_out"
    local exit_code=${PIPESTATUS[0]}

    cat "$tmp_out" >> "$RESULTS_FILE_TMP"

    if [ "$exit_code" -ne 0 ]; then
        echo "❌ ERROR: Command failed with exit code $exit_code." | tee -a "$RESULTS_FILE_TMP"
        run_log_and_run_on_fail
        exit 1
    fi

    if grep -Ei "FATAL|❌|ERROR:" "$tmp_out" | grep -vEi "not found|already in sync|ℹ|>>" > /dev/null; then
        echo "❌ ERROR: Critical failure marker detected in output." | tee -a "$RESULTS_FILE_TMP"
        run_log_and_run_on_fail
        exit 1
    fi
}

# LDM-#2696: an optional diagnosis for the NEXT log_and_run step to run if it
# fails, before log_and_run exits. Set it immediately before the step and clear
# it immediately after. Best-effort: the hook's own failure is swallowed, so it
# can never mask the step's failure or change the exit status (still 1).
LOG_AND_RUN_ON_FAIL=""
run_log_and_run_on_fail() {
    if [ -n "$LOG_AND_RUN_ON_FAIL" ]; then
        "$LOG_AND_RUN_ON_FAIL" || true
    fi
}
# LDM-#1327: a verification verdict must reach the REPORT, not just the console.
#
# Until now no check's success line did. `log_and_run` tee'd the step header and
# the command's own output into $RESULTS_FILE_TMP, but every "verified" line in
# this suite was a bare `echo` -- so the durable record showed which steps ran
# and what ldm printed, never which assertions actually passed. The entire
# verdict lived in the `-pass` suffix of the filename, derived from the script's
# exit code, which meant a reader had to know that this script aborts on failure
# to interpret its own report.
#
# Failure paths already tee; it was only success that was invisible.
report_ok() {
    echo "$1" | tee -a "$RESULTS_FILE_TMP"
}

# LDM-#1975: assert a client-extension fixture has the shape real ones have.
#
# The invariants, why each one exists, and the measurements behind them live in
# scripts/check_cx_fixture_realism.py. That logic is a file rather than a
# heredoc for two reasons: this suite and its PowerShell twin both build CX
# fixtures and must apply the SAME check -- the two have already drifted once,
# when a .ps1 edit silently dropped a check the .sh kept (LDM-#1982) -- and a
# real module is covered by ruff and mypy, which a heredoc never is.
#
# The short version: a fixture that is unrealistic in the right way disarms
# every assertion downstream of it while still passing, which is how LDM-#1944
# survived 74 green port assertions.
assert_cx_fixture_realistic() {
    local label="$1"
    local fixture_dir="$2"

    # Captured rather than piped: `if cmd | tee` reports tee's exit status, so
    # the guard would pass unconditionally. On success there is no output.
    local realism_output=""
    if realism_output="$("$VENV_PYTHON" \
            "${E2E_SCRIPT_DIR}/check_cx_fixture_realism.py" \
            "$label" "$fixture_dir" 2>&1)"; then
        return 0
    fi
    printf '%s\n' "$realism_output" | tee -a "$RESULTS_FILE_TMP"

    echo "❌ ERROR: the '${label}' CX fixture does not hold the invariants every real client extension holds, so the assertions that follow it prove less than they appear to (LDM-#1975)." | tee -a "$RESULTS_FILE_TMP"
    return 1
}

# LDM-#1428: name what is holding a port when a port check cannot proceed.
#
# Two sources are queried, and BOTH are needed, because neither can answer the
# question alone:
#
#   docker ps --filter publish=  is the only thing that names a CONTAINER.
#   lsof/ss/netstat              is the only thing that sees a NON-container
#                                holder (a stray service, an unrelated tunnel).
#
# The native tool never names the container, because a published port is held
# on the host by the runtime's forwarder. Measured on Colima: a container
# publishing 5601 shows up as `ssh` (the Lima SSH mux), PID owned by the user.
# Docker Desktop shows com.docker.backend, native Linux docker-proxy, WSL2
# wslrelay. Printing that alone sends the operator chasing a process that is
# working perfectly -- so a known forwarder is labelled as such and the reader
# is pointed back at the Docker line.
diagnose_port_holder() {
    local port="$1"
    echo "🔎 What is holding port ${port}?" | tee -a "$RESULTS_FILE_TMP"

    local containers=""
    if command -v docker >/dev/null 2>&1; then
        containers=$(docker ps --filter "publish=${port}" \
            --format '{{.Names}}  {{.Image}}  {{.Ports}}' 2>/dev/null || true)
    fi
    if [ -n "$containers" ]; then
        echo "   Container(s) publishing ${port}:" | tee -a "$RESULTS_FILE_TMP"
        echo "$containers" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
    else
        echo "   No running container publishes ${port}." | tee -a "$RESULTS_FILE_TMP"
    fi

    local native=""
    if command -v lsof >/dev/null 2>&1; then
        native=$(lsof -nP -iTCP:"${port}" -sTCP:LISTEN 2>/dev/null | tail -n +2 || true)
    elif command -v ss >/dev/null 2>&1; then
        native=$(ss -lptnH "sport = :${port}" 2>/dev/null || true)
    elif command -v netstat >/dev/null 2>&1; then
        native=$(netstat -anv 2>/dev/null | grep -E "[.:]${port} .*LISTEN" || true)
    fi

    if [ -z "$native" ]; then
        echo "   No host process found listening on ${port}." | tee -a "$RESULTS_FILE_TMP"
        echo "   (No native tool available, or the holder is not visible to this user.)" | tee -a "$RESULTS_FILE_TMP"
        return 0
    fi

    echo "   Host process(es) listening on ${port}:" | tee -a "$RESULTS_FILE_TMP"
    echo "$native" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"

    # A runtime forwarder is not the culprit -- it is how a container publishes.
    if echo "$native" | grep -Eq '(^|[^a-zA-Z])(ssh|docker-proxy|com\.docker\.backend|vpnkit|wslrelay|qemu)'; then
        echo "   ℹ  That is a container-runtime port forwarder, not the owner." | tee -a "$RESULTS_FILE_TMP"
        if [ -n "$containers" ]; then
            echo "      The container named above is what actually holds ${port}." | tee -a "$RESULTS_FILE_TMP"
        else
            echo "      A container in another Docker context may hold ${port};" | tee -a "$RESULTS_FILE_TMP"
            echo "      try: docker context ls, then docker ps --filter publish=${port}" | tee -a "$RESULTS_FILE_TMP"
        fi
    fi
}

# LDM-#2696: `infra setup` failed. Its usual cause in the multi-OS verification
# is that liferay-proxy-global cannot bind the host SSL port ("address already
# in use"), and nothing recorded what held it. Name the holder, and list every
# container, so the next occurrence explains itself. The port is the one
# `infra setup` binds without --ssl-port: LDM_SSL_PORT, else 443
# (infra-compose.yml). Hooked via LOG_AND_RUN_ON_FAIL; best-effort.
diagnose_infra_setup_failure() {
    local ssl_port="${LDM_SSL_PORT:-443}"
    case "$ssl_port" in
        ''|*[!0-9]*) ssl_port=443 ;;
    esac
    diagnose_port_holder "$ssl_port" || true
    echo "🔎 docker ps -a:" | tee -a "$RESULTS_FILE_TMP"
    if command -v docker >/dev/null 2>&1; then
        docker ps -a 2>&1 | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP" || true
    else
        echo "     (docker not found on PATH)" | tee -a "$RESULTS_FILE_TMP"
    fi
}

# --- Execution ---

# 0. Dependencies & Virtual Environment
# We use a virtual environment to avoid PEP 668 'externally-managed-environment' errors.
TEST_VENV="${LDM_WORKSPACE}/.verify-venv"
mkdir -p "$LDM_WORKSPACE"

echo "ℹ  Preparing isolated test environment..."
if [ ! -d "$TEST_VENV" ]; then
    python3 -m venv "$TEST_VENV"
fi

# Determine venv binaries
VENV_PYTHON="${TEST_VENV}/bin/python3"

# LDM-#1599: probe HTTP without curl.
#
# Alpine ships no curl, and `curl ... || echo "000"` cannot tell "nothing
# answered" from "the tool is missing" -- so the LDM-#1574 assertion failed on
# Alpine against a URL that was serving perfectly well, and burned
# v2.21.0-pre.1. The venv python is created at the top of this script (line
# ~497) and is present on every platform this runs on, which curl is not.
http_status() {
    "$VENV_PYTHON" - "$1" <<'PYEOF' 2>/dev/null || echo "000"
import sys, urllib.error, urllib.request

try:
    with urllib.request.urlopen(sys.argv[1], timeout=30) as response:
        print(response.status)
except urllib.error.HTTPError as exc:
    print(exc.code)
except Exception:
    print("000")
PYEOF
}

# LDM-#2541: ask until the portal serves, for a bounded period.
#
# One request was the whole of the round-trip serve check, and on an OrbStack
# host it read '000' against a copy Docker reported healthy -- a run that
# passed unchanged an hour later. A single slow first render should not read
# as "does not serve". Only 200/302 stops the loop early; anything else is
# retried until the budget is spent, and the LAST status is printed either
# way, so the caller's assertion stays exactly as strict as before.
#
# Usage: http_status_until_serving <url> [budget-seconds] [pause-seconds]
# Each attempt can itself take up to http_status's 30 s timeout, so the worst
# case is the budget plus one attempt.
http_status_until_serving() {
    local url="$1" budget="${2:-180}" pause="${3:-10}"
    local deadline status
    deadline=$(($(date +%s) + budget))
    while :; do
        status=$(http_status "$url")
        case "$status" in
            200 | 302) break ;;
        esac
        [ "$(date +%s)" -ge "$deadline" ] && break
        sleep "$pause"
    done
    printf '%s\n' "$status"
}
VENV_PIP="${TEST_VENV}/bin/pip"
VENV_PYTEST="${TEST_VENV}/bin/pytest"

# Install dependencies into venv
if [ ! -f "$VENV_PYTEST" ]; then
    if [ ! -f "$VENV_PIP" ]; then
        echo ">> pip is missing from the virtual environment (common on Debian/Ubuntu). Bootstrapping pip..."
        curl -sS https://bootstrap.pypa.io/get-pip.py | "$VENV_PYTHON"
    fi

    echo ">> Installing test dependencies into virtual environment..."
    "$VENV_PIP" install pytest requests PyYAML --quiet --disable-pip-version-check
fi

# 1. Cleanup & Setup
# LDM-#2371: the project only. The SHARED infra is cleared further down, once
# the running-projects pre-flight has passed -- see PRE_RUN_INFRA_RESET.
"$LDM_CMD" -y rm "${PROJECT_NAME}" --delete >/dev/null 2>&1 || true
export LDM_WORKSPACE

# LDM-#1419: clear leftovers from a PREVIOUS run before starting.
#
# The port holder is named per-run (ldm-e2e-port-holder-<port>), and only that
# run's cleanup removes it. A run killed mid-flight -- which happened repeatedly
# while chasing the restore hang (#1410) -- leaves a container publishing 5601
# that no later run will ever touch, so the next run sees "Port 5601 is already
# in use" during work that has nothing to do with the port-conflict check.
#
# Sweeping by prefix rather than exact name is the point: this run cannot know
# what its predecessors were called.
STALE=$(docker ps -aq --filter "name=^ldm-e2e-port-holder-" 2>/dev/null || true)
if [ -n "$STALE" ]; then
    echo "ℹ  Removing $(echo "$STALE" | wc -l | tr -d ' ') leftover port holder(s) from a previous run..."
    echo "$STALE" | xargs -r docker rm -f >/dev/null 2>&1 || true
fi

# Likewise any kibana container left by an interrupted port-conflict check -- it
# publishes 5601 and would fail the next run for the wrong reason.
STALE_KIBANA=$(docker ps -aq --filter "name=portconflict-" 2>/dev/null || true)
if [ -n "$STALE_KIBANA" ]; then
    echo "$STALE_KIBANA" | xargs -r docker rm -f >/dev/null 2>&1 || true
fi

# LDM-#1419: record whether the global database pre-existed, so the #1400 check
# can put the machine back as it found it. `ldm db start` PROVISIONS the
# container when absent, and only stops it afterwards -- so a machine that never
# had one is left with a stopped liferay-db-global it did not ask for.
DB_GLOBAL_PREEXISTED=false
if docker ps -aq --filter "name=^liferay-db-global$" 2>/dev/null | grep -q .; then
    DB_GLOBAL_PREEXISTED=true
fi

# LDM-#2656: refuse at the start when another container holds port 5433.
#
# `ldm db start` provisions liferay-db-global publishing host port 5433, so
# any other running container on 5433 fails the LDM-#1400 check roughly 25
# minutes in, for a reason unrelated to LDM (the v2.27.2-pre.6 Colima run:
# another project's database). Only containers are checked -- that is what
# this script can see without guessing -- and liferay-db-global itself is
# expected to hold the port.
db_port_holders() {
    docker ps --format '{{.Names}}|{{.Ports}}' 2>/dev/null \
        | awk -F'|' '$1 != "liferay-db-global" && $2 ~ /:5433->/ { print $1 }'
}
DB_PORT_HOLDERS=$(db_port_holders | tr '\n' ' ' | sed 's/ *$//')
if [ -n "$DB_PORT_HOLDERS" ]; then
    {
        echo "❌ ERROR: host port 5433 is held by: ${DB_PORT_HOLDERS} (LDM-#2656)."
        echo "   'ldm db start' publishes the global PostgreSQL database on 5433, so its check"
        echo "   would fail part-way through the run for a reason unrelated to LDM."
        echo "   Stop it, or move it to another port, then re-run:"
        for holder in $DB_PORT_HOLDERS; do
            echo "     docker stop ${holder}"
        done
        echo "   Refusing before pulling anything, so no half-finished report is written."
    } | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#1406: refuse to start without room to finish.
#
# A run that exhausts the disk fails somewhere in the middle, and surfaces as
# whatever broke first -- a PostgreSQL PANIC, an Elasticsearch write block, a
# truncated image layer -- rather than as "you are out of disk". The report it
# produces then reads as a defect finding, and a verification report is the
# project's honest record of what was tested.
#
# Asked of DOCKER, not the host. On Docker Desktop/Colima/OrbStack the engine's
# storage lives inside a VM with its own, far smaller disk; a host-side `df`
# would pass on exactly the machines most likely to fail. Measured on one
# developer machine mid-verification: host 109.2 GB free, Docker VM 12.5 GB.
# This is the same reasoning as Doctor._check_absolute_disk_space (LDM-#1095),
# and using `docker run alpine df` keeps the .sh and .ps1 implementations
# identical rather than needing two host-specific ones.
#
# LDM-#1430: the floor was 10 GB and the gate is `-lt`, so exactly 10 GB passed
# -- and then the run died mid-snapshot with ENOSPC on a machine that had just
# been pruned. The images alone are ~7.5 GB (liferay/dxp ~5.3, postgres ~0.7,
# elasticsearch ~1.5) before the running stack grows, and the snapshot then
# writes a database dump plus a tar of every payload directory on top of that.
# 10 GB covered the pull and nothing after it.
#
# Override with LDM_VERIFY_MIN_DISK_GB when you know better than this default.
MIN_DISK_GB="${LDM_VERIFY_MIN_DISK_GB:-15}"

# LDM-#1430: a single up-front check cannot cover a run whose disk usage peaks
# late. Between the pre-flight and the snapshot the run pulls two large images,
# starts the stack, deploys a bundle and generates logs -- so the headroom at
# the check says little about the headroom at peak. This is therefore a
# function, called again before the snapshot phase.
#
# $1 = GB required, $2 = label for the message, $3 = "fatal" or "warn"
# LDM-#1435: the volume that actually backs the engine, not $HOME. Storage is
# often relocated -- on one developer machine ~/.colima is a symlink to an
# external drive, where the home volume showed 154 GB free and the volume Docker
# really uses showed 480 GB. Mirrors _ENGINE_STORAGE_PATHS in
# ldm_core/diagnostics/doctor.py.
engine_storage_path() {
    local candidate
    for candidate in "$HOME/.colima" "$HOME/.docker/desktop" "$HOME/.orbstack" \
                     /var/lib/docker; do
        if [ -e "$candidate" ]; then
            printf '%s' "$candidate"
            return 0
        fi
    done
    printf '%s' "$HOME"
}

host_free_gb() {
    command -v df >/dev/null 2>&1 || return 0
    df -Pk "$(engine_storage_path)" 2>/dev/null | awk 'NR==2 {print int($4/1024/1024)}'
}

docker_free_gb() {
    local kb
    kb=$(docker run --rm alpine df -P -k / 2>/dev/null | awk 'NR==2 {print $4}')
    [ -n "$kb" ] && echo $((kb / 1024 / 1024))
}

check_docker_disk() {
    local need="$1" label="$2" mode="${3:-fatal}"
    echo "ℹ  Checking Docker has room ${label} (need ${need} GB)..."
    local free_kb free_gb
    free_kb=$(docker run --rm alpine df -P -k / 2>/dev/null | awk 'NR==2 {print $4}')
    if [ -z "$free_kb" ]; then
        echo "⚠️  Could not determine Docker's free space; continuing without the check." | tee -a "$RESULTS_FILE_TMP"
        return 0
    fi
    free_gb=$((free_kb / 1024 / 1024))

    # LDM-#1435: Docker's figure is only half the picture. Its disk is usually a
    # sparse image on the host filesystem, so what it reports is a promise the
    # host may be unable to keep. Measured on a developer machine at one moment:
    # Docker reported 77.9 GB free while the host volume had 2.8 GB at 100%
    # capacity -- the pre-flight passed and the run died with ENOSPC (#1430).
    #
    # Neither view is sufficient alone: Docker-only misses host exhaustion,
    # host-only misses the VM limit that #1406 was written for. So check both,
    # and say which one is short.
    # Measure the volume that actually backs the engine, not $HOME. Storage is
    # often relocated: on one developer machine ~/.colima is a symlink to an
    # external drive, where the home volume showed 154 GB free and the volume
    # Docker really uses showed 480 GB. Checking $HOME there would fail a run
    # that had ample space. Mirrors _ENGINE_STORAGE_PATHS in diagnostics/doctor.py.
    local host_free_gb=""
    host_free_gb=$(host_free_gb)
    if [ -n "$host_free_gb" ] && [ "$host_free_gb" -lt "$need" ]; then
        echo "❌ ERROR: not enough space on the HOST filesystem ${label}." | tee -a "$RESULTS_FILE_TMP"
        echo "   Docker reports ${free_gb} GB free, but the host has only ${host_free_gb} GB." | tee -a "$RESULTS_FILE_TMP"
        echo "   Docker's disk is a sparse image on that volume, so its figure is a" | tee -a "$RESULTS_FILE_TMP"
        echo "   promise the host cannot keep -- the run would die with ENOSPC." | tee -a "$RESULTS_FILE_TMP"
        echo "" | tee -a "$RESULTS_FILE_TMP"
        if [ "$mode" = "warn" ]; then
            return 1
        fi
        exit 1
    fi

    # LDM-#2240: a PASSING check reaches the report too, not just the console.
    # Only the failure branches used to, so "how much room did this run start
    # with" could not be read off a report -- and these figures are what ruled
    # disk out as the cause of the OrbStack round-trip failure.
    if [ "$free_gb" -ge "$need" ]; then
        if [ -n "$host_free_gb" ]; then
            echo "✅ Docker has room ${label}: ${free_gb} GB free, need ${need} GB (host: ${host_free_gb} GB)." | tee -a "$RESULTS_FILE_TMP"
        else
            echo "✅ Docker has room ${label}: ${free_gb} GB free, need ${need} GB." | tee -a "$RESULTS_FILE_TMP"
        fi
        return 0
    fi

    echo "❌ ERROR: not enough disk space ${label}." | tee -a "$RESULTS_FILE_TMP"
    echo "   Docker has ${free_gb} GB free; this needs about ${need} GB." | tee -a "$RESULTS_FILE_TMP"
    echo "   (The host may report far more -- Docker's storage is inside its own VM.)" | tee -a "$RESULTS_FILE_TMP"
    echo "" | tee -a "$RESULTS_FILE_TMP"
    echo "   Free some space, then re-run:" | tee -a "$RESULTS_FILE_TMP"
    echo "     ldm prune --seeds --samples     # clears the seed and sample caches; asks before removing volumes and images" | tee -a "$RESULTS_FILE_TMP"
    echo "     ldm prune --all                 # removes without asking, except project DATA volumes and hosts entries" | tee -a "$RESULTS_FILE_TMP"
    echo "     docker system prune -a          # everything Docker considers unused, including STOPPED containers" | tee -a "$RESULTS_FILE_TMP"
    echo "" | tee -a "$RESULTS_FILE_TMP"
    if [ "$mode" = "warn" ]; then
        return 1
    fi
    echo "   Refusing before pulling anything, so no half-finished report is written." | tee -a "$RESULTS_FILE_TMP"
    exit 1
}

check_docker_disk "$MIN_DISK_GB" "to finish"

# LDM-#1438: record the starting figures so the run can report what it consumed.
#
# Disk exhaustion broke verification on three platforms in the v2.18.0 cycle, on
# machines whose only workload was this script -- and it was invisible until a
# run died at 100% capacity. The pre-flight printed free space once, at the
# start, and never mentioned it again, so a run that consumed 4 GB and reclaimed
# none looked identical to one that cleaned up perfectly.
DISK_START_DOCKER_GB=$(docker_free_gb)
DISK_START_HOST_GB=$(host_free_gb)

# LDM-#2214: what Docker already had, so the cleanup can remove only what THIS
# run added. Taken here, beside the disk figures and BEFORE anything is
# pulled, for the same reason those are: the question "what did this run
# cost?" cannot be answered from the end state alone.
#
# Images by full ID, never by tag. A tag the run merely re-pointed is not a
# download, and a re-pulled tag whose digest was already present must not be
# reaped -- an ID is the only identifier that distinguishes those.
#
# Files rather than variables: `comm` needs sorted input and both inventories
# can be empty, which a `printf '%s\n' "$var"` round trip turns into a single
# blank line that then compares as a phantom entry.
INVENTORY_START_IMAGES="${TMPDIR:-/tmp}/ldm-verify-images-$$.txt"
INVENTORY_START_VOLUMES="${TMPDIR:-/tmp}/ldm-verify-volumes-$$.txt"
docker image ls -q --no-trunc 2>/dev/null | sort -u > "$INVENTORY_START_IMAGES" || true
docker volume ls --format '{{.Name}}' 2>/dev/null | sort -u > "$INVENTORY_START_VOLUMES" || true

# LDM-#2085: refuse to run while another LDM project is live.
#
# This suite reconfigures GLOBAL infrastructure -- the shared proxy and the
# shared search node -- which other projects on this machine are using. Two
# things follow, and the second is the reason this is a refusal rather than a
# warning:
#
#   * `ldm infra setup` will not recreate the SSL proxy while projects are
#     running (handlers/infra.py). The run fails at that section, two minutes
#     and two image pulls in, having already changed global state.
#
#   * If Elasticsearch misses its readiness window, LDM's automatic "search
#     volume repair" DELETES the shared search data directory -- every
#     project's index, not just this suite's. Observed 2026-10-07: a live
#     project's index destroyed silently while it continued reporting
#     healthy, because its healthcheck is an HTTP probe that never touches
#     search. That is LDM-#2083, and until it is guarded on its own side this
#     is the only thing standing in front of it.
#
# Checked against `ldm list --json`, which is authoritative about LDM
# projects. The cleanup path greps `docker ps` instead, which also matches
# unrelated containers -- there were three on the reporting machine.
#
# Before the image pulls deliberately: this should cost ten seconds, not two
# pulls and a mutated global proxy.
RUNNING_PROJECTS=$("$LDM_CMD" list --json 2>/dev/null \
    | "$VENV_PYTHON" -c 'import json,sys
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
print(" ".join(r.get("project", "?") for r in rows if str(r.get("status", "")).lower() == "running"))' 2>/dev/null || true)

if [ -n "${RUNNING_PROJECTS// /}" ]; then
    echo "❌ ERROR: other LDM projects are running: ${RUNNING_PROJECTS}" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "   This suite reconfigures the SHARED proxy and search node, which those" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "   projects are using. Two things can happen, and the second is why this" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "   refuses rather than warns:" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "     * 'ldm infra setup' will refuse to recreate the SSL proxy while they" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "       run, so the suite fails partway through anyway." | tee -a "$RESULTS_FILE_TMP" >&2
    echo "     * if Elasticsearch misses its readiness window, LDM wipes the SHARED" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "       search data directory -- destroying those projects' indexes," | tee -a "$RESULTS_FILE_TMP" >&2
    echo "       silently, while they continue to report healthy (LDM-#2083)." | tee -a "$RESULTS_FILE_TMP" >&2
    echo "" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "   Stop them first, then re-run:" | tee -a "$RESULTS_FILE_TMP" >&2
    for _p in ${RUNNING_PROJECTS}; do
        echo "       ldm stop ${_p}" | tee -a "$RESULTS_FILE_TMP" >&2
    done
    echo "" | tee -a "$RESULTS_FILE_TMP" >&2
    echo "   They will reindex on their next boot if their index was already lost." | tee -a "$RESULTS_FILE_TMP" >&2
    exit 1
fi

# PRE_RUN_INFRA_RESET (LDM-#2371): clear a previous run's shared infra --
# e.g. a proxy a killed run left on 8443, which `infra setup` below would
# otherwise adopt (LDM-#1568). This was `--infra` on the project cleanup at
# step 1, which ran ~220 lines BEFORE the pre-flight above: on 2026-11-13 it
# took the proxy and search node away from a running project, and the
# pre-flight then correctly refused a run that had already done the damage.
# Here it can only run once nothing else is using them.
"$LDM_CMD" -y infra down >/dev/null 2>&1 || true

# Pre-pull large images to avoid containerd lease timeouts during the timed E2E run
echo "ℹ  Pre-pulling required Docker images..."
docker pull liferay/dxp:2026.q1.7-lts --quiet
docker pull postgres:16.2 --quiet

progress_phase 2 "Global infrastructure"
LOG_AND_RUN_ON_FAIL=diagnose_infra_setup_failure
log_and_run "Initializing Infrastructure" "$LDM_CMD" -y infra setup --search
LOG_AND_RUN_ON_FAIL=""

# LDM-#2244: the global infra containers are labelled as LDM's. `infra setup
# --search` has just succeeded, so liferay-search-global is running here and
# must carry `infra_container_labels("search")` (handlers/infra.py). The proxy
# is the infra Compose stack, which must run as project `ldm-infra`, not
# `resources` (the directory holding infra-compose.yml). PRE_RUN_INFRA_RESET
# above removed both containers, so these were created by the binary under
# test, not adopted from an older LDM. Labels are read as JSON and matched with
# their quotes, so a key or value cannot match a prefix.
echo ">> Verifying the global infra containers carry LDM's labels (LDM-#2244)..."
INFRA_SEARCH_LABELS=$(docker inspect --format '{{json .Config.Labels}}' liferay-search-global 2>&1) || true
if printf '%s' "$INFRA_SEARCH_LABELS" | grep -qF '"com.liferay.ldm.managed":"true"' \
        && printf '%s' "$INFRA_SEARCH_LABELS" | grep -qF '"com.liferay.ldm.infra":"search"'; then
    report_ok "✅ liferay-search-global carries com.liferay.ldm.managed=true and com.liferay.ldm.infra=search (LDM-#2244)."
else
    echo "❌ ERROR: liferay-search-global lacks LDM's infra labels (LDM-#2244). Its labels: ${INFRA_SEARCH_LABELS}" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
if [ "$(docker inspect --format '{{.State.Running}}' liferay-proxy-global 2>/dev/null)" = "true" ]; then
    INFRA_PROXY_LABELS=$(docker inspect --format '{{json .Config.Labels}}' liferay-proxy-global 2>&1) || true
    if printf '%s' "$INFRA_PROXY_LABELS" | grep -qF '"com.docker.compose.project":"ldm-infra"'; then
        report_ok "✅ liferay-proxy-global runs as Compose project 'ldm-infra' (LDM-#2244)."
    else
        echo "❌ ERROR: liferay-proxy-global is not Compose project 'ldm-infra' -- 'resources' is the pre-#2244 name (LDM-#2244). Its labels: ${INFRA_PROXY_LABELS}" | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi
else
    echo "⚠️  SKIPPED (not run): liferay-proxy-global is not running, so its Compose project label was NOT evaluated (LDM-#2244). This is not a pass." | tee -a "$RESULTS_FILE_TMP"
fi

# LDM-#1975 section: guardrails -- CLI refusals, compute targets, port
# diagnosis. None of it needs a booted portal and none of it observes the
# Liferay/Docker boundary, so a change to mount or compose generation gains
# nothing from it. Body deliberately not re-indented; see section_enabled above.
if section_enabled guardrails; then
progress_phase 4 "Guardrails"
# LDM-#2100: `liferay-proxy-global` is global by name and by effect, and
# this check moves it to a non-standard port. Nothing put it back, and
# because LDM adopts the RUNNING container's ports when --force-recreate is
# absent (LDM-#1568), every project created on the machine afterwards
# inherited 8443 -- indefinitely, with no stale config value to find.
# Reported from a quickstart that came up on https://<host>:8443 with 443
# free, and reproduced on a second machine within the hour.
#
# Recorded BEFORE the change and restored from the EXIT trap, not inline:
# the suite exits from dozens of points between here and the end, and an
# inline restore would be skipped by exactly the failing runs that leave
# the machine mutated.
# LDM-#2121: read the port LDM would CHOOSE, not the port the machine happens
# to be on.
#
# This used to `docker inspect` the live proxy. On a machine already polluted
# by an earlier run the proxy was ALREADY on 8443 when the capture happened, so
# the restore compared 8443 against 8443, correctly concluded there was nothing
# to do, and left the machine exactly as wrong as it found it. The restore did
# nothing precisely when it was most needed, and both reporting machines had
# been on 8443 since earlier pre-release runs.
#
# A live container cannot distinguish a deliberate choice from this bug's own
# residue. LDM's own answer can: `handlers/infra.py` resolves the proxy's SSL
# port from --ssl-port, else LDM_SSL_PORT, else 443. There is no persisted
# global default, so that is the whole of the intent.
ORIGINAL_SSL_PORT="${LDM_SSL_PORT:-443}"
case "$ORIGINAL_SSL_PORT" in
    ''|*[!0-9]*) ORIGINAL_SSL_PORT=443 ;;
esac
export ORIGINAL_SSL_PORT

check_step "Verifying Custom SSL Port & Recreate"
# LDM-#2136: resolved immediately before the check, not at the top of the run
# -- the image pulls sit in between, and a port free then can be taken by now.
SSL_TEST_PORT=$(pick_free_port 8443)
export SSL_TEST_PORT
log_and_run "Custom SSL Port Setup" "$LDM_CMD" -y infra setup --ssl-port "$SSL_TEST_PORT" --force-recreate
if docker inspect liferay-proxy-global | grep -qF "\"HostPort\": \"${SSL_TEST_PORT}\""; then
    report_ok "✅ Custom SSL Port & Recreate verified (port ${SSL_TEST_PORT})."
else
    echo "❌ ERROR: Traefik proxy was not recreated on custom port ${SSL_TEST_PORT}!" && exit 1
fi


# 2. Guardrails
check_step "Verifying Dev Guardrails"
DEV_GUARD_OUT=$(env CI=true "$LDM_CMD" system version --bump patch 2>&1 || true)
if echo "$DEV_GUARD_OUT" | grep -qE "Error: Developer utility requires LDM_DEV_MODE=true|Action restricted"; then
    report_ok "✅ Dev Guardrails verified."
else
    echo "❌ ERROR: Dev Guardrails failed. Output was: $DEV_GUARD_OUT" && exit 1
fi

# LDM-#2477: `ldm dev-setup --help` must print usage and exit 0 -- help, not a
# setup run. Run from an empty temp dir, which must still be empty afterwards.
check_step "Verifying 'ldm dev-setup --help' prints usage (LDM-#2477)"
DEV_SETUP_HELP_DIR=$(mktemp -d)
DEV_SETUP_HELP_RC=0
DEV_SETUP_HELP_OUT=$(cd "$DEV_SETUP_HELP_DIR" && "$LDM_CMD" dev-setup --help </dev/null 2>&1) || DEV_SETUP_HELP_RC=$?
DEV_SETUP_HELP_LEFT=$(ls -A "$DEV_SETUP_HELP_DIR")
rm -rf "$DEV_SETUP_HELP_DIR"
if [ "$DEV_SETUP_HELP_RC" -eq 0 ] && printf '%s\n' "$DEV_SETUP_HELP_OUT" | grep -qF "usage:" \
        && [ -z "$DEV_SETUP_HELP_LEFT" ]; then
    report_ok "✅ 'ldm dev-setup --help' exits 0 with usage and creates nothing (LDM-#2477)."
else
    echo "❌ ERROR: 'ldm dev-setup --help' exited ${DEV_SETUP_HELP_RC}, or printed no 'usage:', or created files: '${DEV_SETUP_HELP_LEFT}' (LDM-#2477)." | tee -a "$RESULTS_FILE_TMP"
    printf '%s\n' "--- what it said ---" "$DEV_SETUP_HELP_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#1621: a local .ldmp whose manifest cannot be parsed must be refused.
#
# Until #1621, manifest verification was reachable from exactly one input -- a
# GitHub repo URL whose latest release carries a .ldmp -- and the API host is
# hardcoded, so LDM-#1588 recorded the whole area as un-assertable from this
# script. That is no longer true for the parse control: it needs no network, no
# release, and no Docker beyond what is already running, because the refusal
# happens in PackageVerificationStage, before ProjectSetupStage creates
# anything. A tarball this function builds itself is the entire fixture.
#
# What it is protecting: the manifest is where `tag` and `db_type` come from.
# An unreadable one used to import "successfully" and silently drop both, so
# the database dump was restored into whichever engine the defaults picked.
#
# Kept as a named function for the same reason as print_version_banner above --
# so it can be executed without a full Docker/ldm E2E run
# (ldm_core/tests/test_verify_scripts.py).
# LDM-#1681: a Liferay Cloud workspace import copies its standalone services,
# and reads code out of the NESTED workspace.
#
# Why this is worth an E2E check rather than only the unit tests: the regression
# it guards ran for two months with a green suite, because `is_cloud` was read
# through a `hasattr` guard naming a method that has never existed. Nothing
# failed -- the branch simply never executed. Only an assertion on the resulting
# project directory can tell "the cloud block ran" from "the cloud block was
# skipped", and that is exactly what no test was making.
#
# The fixture is a directory tree this function builds itself: no Liferay, no
# LCP account, no network. `--no-run` stops before any container starts, and the
# import is driven with `-y import <dir>` rather than `ldm link`, because
# `cmd_link` ends in `cmd_monitor`, whose `while True: sleep(1)` never returns.
#
# Four assertions, because each can fail independently and three of them did:
#   1. the service directory is copied         (the reported symptom)
#   2. infrastructure directories are NOT      (the scan must stay selective;
#      `backup/` carries its own LCP.json + Dockerfile, so a naive walk takes it)
#   3. `cloud_project_id` is recorded          (--cloud-project was inert, and
#      handlers/cloud.py silently guessed from the directory name)
#   4. the workspace's product pin becomes  (LDM-#1693; without it a linked
#      the project tag                        workspace records no tag at all
#                                             and boots whatever discovery picks)
#   5. `liferay/deploy/<marker>` reaches      (proves the nested-workspace
#      `<project>/deploy/`                     descent; without it the import
#      reads an empty repository root and copies nothing at all, which is the
#      failure the other three cannot see)
#
# Assertion 5 deliberately uses `deploy` rather than `configs`. Both prove the
# descent, but `workspace_root/configs` is copied wholesale into
# `osgi/configs/<env>/` -- a path Liferay never scans, tracked as LDM-#1692.
# Asserting on that would pin a defect in place and break when it is fixed.
#
# Observed against v2.21.1 + the fix on 2026-09-13: `✅ Imported 1 standalone
# Liferay Cloud service(s).`, services/webcrawler present, backup/ absent,
# cloud_project_id=lctverifyproj, deploy/ldm-descent-marker.txt present. Run
# again against 32bea3f3, where it correctly failed on assertion 1.
#
# Named, like verify_ldmp_manifest_refusal above, so it can be exercised without
# a full run (ldm_core/tests/test_verify_scripts.py).
# LDM-#1684 / LDM-#1689: a linked project records the workspace it came from.
#
# This is the assertion LDM-#1689 was opened to track. It could not be written
# because `cmd_link` ended in `cmd_monitor`, whose `while True: sleep(1)` never
# returns -- the command could not complete, so nothing could be asserted after
# it. `--no-monitor` (LDM-#1689) and `--no-run` make it finish.
#
# What it guards: `workspace_path` was dropped from the import's `project_meta`
# literal by PR #497 and written by nothing for two months, so
# `ldm monitor <project>` with no path refused and `ldm snapshot` silently lost
# the workspace's git origin. `ldm link` itself kept working, which is why it
# stayed quiet -- it is re-attaching the watcher afterwards that failed.
#
# The monitor half is deliberately NOT asserted here. `cmd_monitor` is a
# watcher by nature, so checking it in a linear script means backgrounding a
# process and killing it on a timer -- a duration this script does not own,
# which is what LDM-#1444 refused to do for an `ssh` client. It is covered by
# `ldm_core/tests/test_link_no_monitor.py` instead.
#
# Observed: `ldm -y link ./ws linked --no-monitor --no-run` exits 0 in ~46s and
# records the path. Before LDM-#1689 the same command never returned at all.
verify_linked_workspace_path() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local project_name="$3"

    local src="${work_dir}/linked-workspace-src"
    rm -rf "$src"
    mkdir -p "${src}/configs/local"
    printf '%s\n' 'liferay.workspace.product=dxp-2026.q1.7' \
        >"${src}/gradle.properties"

    local out code
    out=$(cd "$work_dir" && "$ldm_cmd" -y link "./linked-workspace-src" "$project_name" --no-monitor --no-run 2>&1) && code=0 || code=$?

    local meta="${work_dir}/${project_name}/meta"
    local failure=""
    if [ "$code" -ne 0 ]; then
        failure="ldm link exited ${code}"
    elif [ ! -f "$meta" ]; then
        failure="no project meta was written"
    elif ! grep -q '"workspace_path"' "$meta" 2>/dev/null; then
        failure="meta records no workspace_path -- ldm monitor <project> will refuse"
    elif ! grep -q 'linked-workspace-src' "$meta" 2>/dev/null; then
        failure="workspace_path is present but does not point at the linked source"
    fi

    "$ldm_cmd" -y rm "$project_name" --delete >/dev/null 2>&1 || true
    rm -rf "$src" "${work_dir:?}/${project_name:?}" "${work_dir:?}/.ldm_temp"

    if [ -n "$failure" ]; then
        echo "❌ ERROR: ${failure} (LDM-#1684/#1689)."
        echo "   Output was: ${out}"
        return 1
    fi

    echo "✅ Linked workspace recorded: ldm link completes with --no-monitor and meta carries workspace_path (LDM-#1684/#1689)."
    return 0
}

verify_cloud_workspace_import() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local project_name="$3"
    local noid_project="$4"

    local repo="${work_dir}/lcp-workspace-src"
    local noid_repo="${work_dir}/lcp-noid-src"

    rm -rf "$repo" "$noid_repo"
    mkdir -p "${repo}/liferay/configs/local" "${repo}/liferay/deploy" \
        "${repo}/webcrawler" "${repo}/backup"

    # The Liferay Workspace, nested under `liferay/` as an LCP repository keeps it.
    printf '%s\n' '{"id": "liferay"}' >"${repo}/liferay/LCP.json"
    printf '%s\n' 'liferay.workspace.product=dxp-2026.q1.7' \
        >"${repo}/liferay/gradle.properties"
    printf '%s\n' 'a=1' >"${repo}/liferay/configs/local/portal-ext.properties"
    # The descent marker. `deploy` is the mapping to assert on, NOT `configs`:
    # `workspace_root/deploy` -> `<project>/deploy` is correct and unambiguous,
    # whereas `configs` is copied wholesale into `osgi/configs/<env>/`, which is
    # its own bug (LDM-#1692). Asserting on that would pin the defect.
    printf '%s\n' 'marker' >"${repo}/liferay/deploy/ldm-descent-marker.txt"

    # The repository-root LCP.json is where the cloud project ID comes from.
    printf '%s\n' '{"id": "lctverifyproj"}' >"${repo}/LCP.json"

    # A standalone service: a sibling of `liferay/` with both marker files.
    printf '%s\n' '{"id": "webcrawler"}' >"${repo}/webcrawler/LCP.json"
    printf '%s\n' 'FROM alpine' >"${repo}/webcrawler/Dockerfile"

    # Infrastructure, deliberately service-shaped. Must NOT be imported.
    printf '%s\n' '{"id": "backup"}' >"${repo}/backup/LCP.json"
    printf '%s\n' 'FROM alpine' >"${repo}/backup/Dockerfile"

    local out code
    out=$(cd "$work_dir" && "$ldm_cmd" -y import "./lcp-workspace-src" "$project_name" --no-run 2>&1) && code=0 || code=$?

    local project_dir="${work_dir}/${project_name}"
    local services_dir="${project_dir}/services"
    local failure=""

    if [ "$code" -ne 0 ]; then
        failure="the cloud import exited ${code}"
    elif [ ! -d "${services_dir}/webcrawler" ]; then
        failure="services/webcrawler was not copied -- the cloud block did not run"
    elif [ -d "${services_dir}/backup" ]; then
        failure="services/backup WAS copied -- an infrastructure directory was imported as a service"
    elif ! grep -q '"cloud_project_id"' "${project_dir}/meta" 2>/dev/null; then
        failure="meta records no cloud_project_id -- the root LCP.json id was not read"
    elif ! grep -q 'lctverifyproj' "${project_dir}/meta" 2>/dev/null; then
        failure="cloud_project_id is present but is not the root LCP.json id"
    elif ! grep -q '2026\.q1\.7' "${project_dir}/meta" 2>/dev/null; then
        # LDM-#1693: the fixture's liferay/gradle.properties pins
        # dxp-2026.q1.7, so the import must record it as the project tag.
        # Matched on the bare version rather than the full tag because the
        # resolved form is `2026.q1.7-lts` online and `2026.q1.7` when
        # releases.liferay.com cannot be reached -- both are correct, and the
        # assertion must not depend on the network being up.
        failure="no tag derived from liferay.workspace.product -- the workspace pin was not read"
    elif [ ! -f "${project_dir}/deploy/ldm-descent-marker.txt" ]; then
        failure="deploy/ldm-descent-marker.txt is absent -- code was read from the repository root, not <repo>/liferay"
    fi

    # Teardown before asserting, so a failed assertion leaves nothing behind.
    "$ldm_cmd" -y rm "$project_name" --delete >/dev/null 2>&1 || true
    rm -rf "$repo" "${work_dir:?}/${project_name:?}" "${work_dir:?}/.ldm_temp"

    if [ -n "$failure" ]; then
        echo "❌ ERROR: ${failure} (LDM-#1681)."
        echo "   Output was: ${out}"
        return 1
    fi

    # The second half: with no --cloud-project and no root LCP.json id, a
    # non-interactive run must REFUSE rather than guess. The pre-refactor code
    # did; PR #497 dropped it, and handlers/cloud.py then ran `lcp` commands
    # against the project directory name with no warning. Exit 2 is the
    # authentication/permission code in LDM's contract.
    mkdir -p "${noid_repo}/liferay" "${noid_repo}/svc"
    printf '%s\n' '{"id": "liferay"}' >"${noid_repo}/liferay/LCP.json"
    printf '%s\n' 'liferay.workspace.product=dxp-2026.q1.7' \
        >"${noid_repo}/liferay/gradle.properties"
    printf '%s\n' '{"id": "svc"}' >"${noid_repo}/svc/LCP.json"
    printf '%s\n' 'FROM alpine' >"${noid_repo}/svc/Dockerfile"

    local noid_out noid_code
    noid_out=$(cd "$work_dir" && "$ldm_cmd" -y import "./lcp-noid-src" "$noid_project" --no-run 2>&1) && noid_code=0 || noid_code=$?

    "$ldm_cmd" -y rm "$noid_project" --delete >/dev/null 2>&1 || true
    rm -rf "$noid_repo" "${work_dir:?}/${noid_project:?}" "${work_dir:?}/.ldm_temp"

    # Code AND reason. Exit 2 alone is weak -- an LCP login failure is also 2.
    if [ "$noid_code" -ne 2 ]; then
        echo "❌ ERROR: expected exit 2 for a cloud import with no determinable project ID, got ${noid_code} (LDM-#1681)."
        echo "   Output was: ${noid_out}"
        return 1
    fi
    if ! echo "$noid_out" | grep -q -- "--cloud-project"; then
        echo "❌ ERROR: the cloud import exited 2, but not for the missing project ID (LDM-#1681)."
        echo "   Output was: ${noid_out}"
        return 1
    fi

    echo "✅ Cloud workspace import verified: services copied, infrastructure skipped, cloud project ID recorded, code read from <repo>/liferay, and an undeterminable ID refused with exit 2 (LDM-#1681)."
    return 0
}

# LDM-#1658: booting a product line the linked workspace did not ask for is
# reported, not silent.
#
# `liferay.workspace.product` was write-only -- `ldm set-version` wrote it and
# `_resolve_tag` never read it back. This asserts all three states, because the
# silences are the half that can regress into noise: a warning that fires on
# every run is worse than none, and an explicit `-t` must never be
# second-guessed.
#
# No Liferay: `ldm init` scaffolds and stops, which is far enough to run
# ConfigResolutionStage where the check lives.
#
# Observed against v2.21.1 + the fix on 2026-09-13: the mismatch warned and
# exited 0; `-t 2026.q3.2` and an agreeing pin each produced zero warning lines.
verify_workspace_product_pin() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local project_name="$3"

    local project_dir="${work_dir}/${project_name}"
    local needle='pins liferay.workspace.product'

    rm -rf "$project_dir"
    mkdir -p "${project_dir}/files"
    printf '{"tag": "2026.q3.2", "container_name": "%s", "port": 8123, "db_type": "postgresql"}\n' \
        "$project_name" >"${project_dir}/meta"

    _pin_warning_count() {
        # A pin that disagrees with the tag being run.
        printf '%s\n' "$1" >"${project_dir}/gradle.properties"
        shift
        local out
        out=$(cd "$work_dir" && "$ldm_cmd" -y init "$project_name" "$@" 2>&1)
        echo "$out" | grep -c -- "$needle" || true
    }

    local mismatch silenced_by_tag agreeing
    mismatch=$(_pin_warning_count 'liferay.workspace.product=dxp-2026.q1.7')
    silenced_by_tag=$(_pin_warning_count 'liferay.workspace.product=dxp-2026.q1.7' -t 2026.q3.2)
    agreeing=$(_pin_warning_count 'liferay.workspace.product=dxp-2026.q3.2')

    unset -f _pin_warning_count
    "$ldm_cmd" -y rm "$project_name" --delete >/dev/null 2>&1 || true
    rm -rf "$project_dir"

    if [ "$mismatch" -lt 1 ]; then
        echo "❌ ERROR: a workspace pinned to dxp-2026.q1.7 booted 2026.q3.2 with no warning (LDM-#1658)."
        return 1
    fi
    if [ "$silenced_by_tag" -ne 0 ]; then
        echo "❌ ERROR: an explicit -t was second-guessed against the workspace pin (LDM-#1658)."
        echo "   An explicit tag is a decision, not an accident."
        return 1
    fi
    if [ "$agreeing" -ne 0 ]; then
        echo "❌ ERROR: a pin that AGREES with the resolved tag still warned (LDM-#1658)."
        return 1
    fi

    echo "✅ Workspace product pin verified: a mismatch warns and proceeds, an explicit -t and an agreeing pin stay silent (LDM-#1658)."
    return 0
}

# LDM-#2175 / #2264: a portless localhost OAuth redirect is rewritten.
#
# The rewriter's guard accepted any URI containing `localhost` while its
# substitution required `localhost:<digits>`, so `http://localhost/...` was
# admitted and returned unchanged -- silently, and without the buildTimestamp
# bump that forces Liferay to re-read the block. The fix makes the port
# optional.
#
# Asserts only that the redirect now carries A port. Which port is a separate
# question, and not the one #2175 answered.
#
# Its own throwaway project, written from a meta file and never booted, so it
# cannot change the extension set the main project's assertions count.
# Measured at ~6s per `run --no-up`, with no image pull.
verify_portless_redirect_rewrite() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local project_name="$3"

    local proj_dir="${work_dir}/${project_name}"
    local cx_name="e2e-portless-oauth"
    local cx_src="${work_dir}/${project_name}-cx-src/${cx_name}"
    local deployed="${proj_dir}/osgi/client-extensions/${cx_name}.zip"
    local fail=""
    local deploy_redirects=""
    local read_redirects="
import sys, zipfile
text = zipfile.ZipFile(sys.argv[1]).read('client-extension.yaml').decode()
print('\n'.join(l.strip().lstrip('-').strip() for l in text.splitlines()
                 if '/o/oauth2/redirect' in l))
"

    rm -rf "$proj_dir" "${work_dir:?}/${project_name}-cx-src"
    mkdir -p "$proj_dir" "$cx_src"
    printf '{"tag": "2026.q1.7-lts", "container_name": "%s", "port": 8095, "db_type": "hypersonic"}\n' \
        "$project_name" > "${proj_dir}/meta"

    printf '%s\n' "${cx_name}:" \
        '    homePageURL: http://localhost' \
        '    name: E2E Portless OAuth' \
        '    redirectURIs:' \
        '        - http://localhost/o/oauth2/redirect' \
        '    type: oAuthApplicationUserAgent' > "${cx_src}/client-extension.yaml"
    printf '{\n    "id": "e2eportlessoauth",\n    "kind": "Deployment"\n}\n' > "${cx_src}/LCP.json"

    if ! assert_cx_fixture_realistic "$cx_name" "$cx_src" >/dev/null; then
        fail="the fixture is not shaped like a real client extension (LDM-#1975)"
    elif ! "$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${proj_dir}/${cx_name}" "$cx_src"; then
        fail="could not zip the fixture"
    elif ! (cd "$proj_dir" && "$ldm_cmd" -y run . --no-up --no-seed >/dev/null 2>&1); then
        fail="'ldm run --no-up' failed on the throwaway project"
    elif ! (cd "$proj_dir" && "$ldm_cmd" -y deploy . "${cx_name}.zip" >/dev/null 2>&1); then
        fail="'ldm deploy' refused the fixture"
    # LDM-#2707: read the zip BEFORE the second run. `ldm deploy` itself must
    # write the addresses; the run below rewrites them too, so a read after it
    # cannot tell a deploy that skipped the rewrite from one that did it.
    elif ! deploy_redirects=$("$VENV_PYTHON" -c "$read_redirects" "$deployed" 2>&1); then
        fail="could not read ${deployed} after the deploy: ${deploy_redirects}"
    elif ! (cd "$proj_dir" && "$ldm_cmd" -y run . --no-up --no-seed >/dev/null 2>&1); then
        fail="'ldm run --no-up' failed after the deploy"
    fi

    local redirects=""
    if [ -z "$fail" ]; then
        redirects=$("$VENV_PYTHON" -c "$read_redirects" "$deployed" 2>&1) || fail="could not read ${deployed}: ${redirects}"
    fi

    (cd "$work_dir" && "$ldm_cmd" -y rm "$project_name" --delete >/dev/null 2>&1) || true
    rm -rf "${proj_dir:?}" "${work_dir:?}/${project_name}-cx-src"

    if [ -n "$fail" ]; then
        echo "❌ ERROR: portless redirect check could not run: ${fail} (LDM-#2175)."
        return 1
    fi
    if ! printf '%s\n' "$redirects" | grep -qE '^http://localhost:[0-9]+/o/oauth2/redirect$'; then
        echo "❌ ERROR: the portless OAuth redirect was not rewritten -- deployed value(s): ${redirects:-<none>} (LDM-#2175)."
        return 1
    fi
    if ! printf '%s\n' "$deploy_redirects" | grep -qE '^http://localhost:[0-9]+/o/oauth2/redirect$'; then
        echo "❌ ERROR: 'ldm deploy' did not rewrite the OAuth redirect; only the next 'ldm run' did -- value(s) after the deploy: ${deploy_redirects:-<none>} (LDM-#2707)."
        return 1
    fi
    echo "✅ Portless OAuth redirect rewritten on deploy: http://localhost/o/oauth2/redirect -> ${redirects} (LDM-#2175, LDM-#2707)."
}

verify_ldmp_manifest_refusal() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local project_name="$3"
    # Which corruption to build. Defaults to the LDM-#1522 shape so the
    # existing three-argument callers are unchanged.
    local shape="${4:-trailing-junk}"

    local pkg_src="${work_dir}/ldmp-manifest-src"
    local ldmp="${work_dir}/bad-manifest.ldmp"

    rm -rf "$pkg_src" "$ldmp"
    mkdir -p "${pkg_src}/payload"

    # Built with tar/printf rather than the venv python so the fixture has no
    # dependency of its own.
    if [ "$shape" = "html-error-page" ]; then
        # LDM-#1629: a download that 404s and is saved without a status check.
        # This one does NOT start with `{`, so it never reached json.loads --
        # it fell through to the legacy flat parser, which skipped every line
        # without an `=` and handed back {}. strict=True raised nothing and
        # the package imported. Distinct from the shape below, which json.loads
        # always rejected, so it is a separate run rather than a variant.
        printf '%s\n' '<html><head><title>404 Not Found</title></head></html>' \
            >"${pkg_src}/meta"
    else
        # Valid JSON followed by a trailing line after the closing brace: the
        # exact shape LDM-#1522 was reported against, and the one read_meta's
        # non-strict path degrades to {}.
        printf '%s\n%s\n' \
            '{"tag":"7.4.13-u108","db_type":"mysql","github_repository":"acme/widget"}' \
            'trailing junk' >"${pkg_src}/meta"
    fi
    echo "SELECT 1;" >"${pkg_src}/payload/dump.sql"
    tar -czf "${pkg_src}/files.tar.gz" -C "${pkg_src}/payload" dump.sql || return 1
    tar -czf "$ldmp" -C "$pkg_src" meta files.tar.gz || return 1

    local out code
    out=$(cd "$work_dir" && "$ldm_cmd" -y import "$ldmp" "$project_name" --no-run 2>&1) && code=0 || code=$?

    # Cleanup BEFORE asserting, so a failed assertion leaves nothing behind
    # either. When the control is working there is no project to remove: the
    # refusal precedes both the project directory and the registry entry
    # (measured -- registry.json stays byte-identical and never mentions the
    # name). The `ldm rm` and the rmdir are for the case this check exists to
    # catch: against a binary without #1621 the import runs on into
    # ProjectSetupStage and a project IS created (observed). The empty
    # .ldm_temp shell the pipeline leaves in the CWD is ours to remove too --
    # the extraction directory inside it is already gone, discarded by the
    # refusal itself. LDM-#1630 made that true of every refusal, not just this
    # one: `Pipeline.run` now rolls back on the SystemExit that UI.die raises,
    # so the db_type refusal in ProjectSetupStage no longer leaves
    # .ldm_temp/import_<ts>/ behind either.
    "$ldm_cmd" -y rm "$project_name" --delete >/dev/null 2>&1 || true
    rm -rf "$pkg_src" "$ldmp" "${work_dir:?}/.ldm_temp" "${work_dir:?}/${project_name:?}"

    # The exit code AND the reason, because either alone is weak. Exit 1 is the
    # validation code in LDM's contract, but almost anything that goes wrong
    # this early also exits 1 -- observed for real while writing this: against a
    # binary without #1621 the same package reached verify_runtime_environment
    # and exited 1 on "VOLUME MOUNTING IS BROKEN", which a bare code check would
    # have called a pass.
    if [ "$code" -ne 1 ]; then
        echo "❌ ERROR: expected exit 1 (validation) for an unparseable .ldmp manifest (${shape}), got ${code}."
        echo "   Output was: ${out}"
        return 1
    fi
    if ! echo "$out" | grep -q "manifest 'meta' could not be parsed"; then
        echo "❌ ERROR: the .ldmp was refused with exit 1, but not for the manifest parse (${shape})."
        echo "   Output was: ${out}"
        return 1
    fi

    echo "✅ Unparseable .ldmp manifest refused (${shape}; exit 1, before any project was created)."
    return 0
}

# LDM-#1651: `ldm config set` writes the ROOT of ~/.ldmrc, while every
# cascading default is read from its `defaults` block whenever that block
# exists (`DefaultsManager._load`). A key set the first way therefore landed
# where nothing reads it, and `ldm config` listed it back afterwards, so it
# looked applied. Both halves are asserted here: the cascading key is refused
# with the working command named, and a non-cascading key still writes, because
# a guard that swallowed those would be its own regression.
#
# Runs against an isolated LDM_HOME on purpose. The failure being checked for is
# a SUCCESSFUL write, so against a binary without the guard this would otherwise
# modify the operator's real ~/.ldmrc -- and this suite runs against the real
# home everywhere else.
verify_config_reset_and_revert() {
    # LDM-#1853 / LDM-#1854: the two ways back to the defaults. Both are pure
    # configuration operations -- no Docker, no remote node, no boot -- so they
    # are fully within this script's control.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/revert-home"
    rm -rf "$iso_home"
    mkdir -p "$iso_home" || return 1

    # --- LDM-#1853: --reset-all clears every customised default ------------
    LDM_HOME="$iso_home" "$ldm_cmd" config defaults port 9099 >/dev/null 2>&1
    LDM_HOME="$iso_home" "$ldm_cmd" config defaults release_type quarterly >/dev/null 2>&1

    local reset_code
    LDM_HOME="$iso_home" "$ldm_cmd" -y config defaults --reset-all >/dev/null 2>&1 \
        && reset_code=0 || reset_code=$?
    if [ "$reset_code" -ne 0 ]; then
        echo "❌ ERROR: 'config defaults --reset-all' exited ${reset_code}, expected 0."
        return 1
    fi
    if LDM_HOME="$iso_home" "$ldm_cmd" config defaults 2>&1 | grep -qE '9099|quarterly'; then
        echo "❌ ERROR: --reset-all left a customised default behind."
        return 1
    fi

    # Running it again is an idempotent no-op: exit 5, not 0 and not 1.
    local noop_code
    LDM_HOME="$iso_home" "$ldm_cmd" -y config defaults --reset-all >/dev/null 2>&1 \
        && noop_code=0 || noop_code=$?
    if [ "$noop_code" -ne 5 ]; then
        echo "❌ ERROR: a second --reset-all exited ${noop_code}, expected 5 (no-op)."
        return 1
    fi

    # --- LDM-#1854: revert refuses state-bearing keys ----------------------
    local proj="${work_dir}/revert-proj"
    rm -rf "$proj"
    mkdir -p "$proj" || return 1
    cat > "${proj}/meta" <<'META'
{"project_name":"revert-proj","container_name":"revert-proj","port":9099,
 "host_name":"custom.example.com","release_type":"quarterly"}
META

    local rev_out rev_code
    rev_out=$(LDM_HOME="$iso_home" "$ldm_cmd" -y config revert "$proj" 2>&1) && rev_code=0 || rev_code=$?
    if [ "$rev_code" -ne 0 ]; then
        echo "❌ ERROR: 'config revert' exited ${rev_code}, expected 0."
        echo "   Output was: $rev_out"
        return 1
    fi
    # A safe key went back; a state-bearing one did not, and said why.
    if ! grep -qF '"release_type": "lts"' "${proj}/meta"; then
        echo "❌ ERROR: revert did not return release_type to the default."
        return 1
    fi
    if ! grep -qF '"host_name": "custom.example.com"' "${proj}/meta"; then
        echo "❌ ERROR: revert changed host_name, which is state-bearing and must be refused."
        return 1
    fi
    case "$rev_out" in
        *virtualhost*) : ;;
        *) echo "❌ ERROR: the refusal did not say WHY host_name was kept."
           echo "   Output was: $rev_out"
           return 1 ;;
    esac

    # --force-key reverts the named one.
    LDM_HOME="$iso_home" "$ldm_cmd" -y config revert "$proj" --force-key host_name >/dev/null 2>&1
    if grep -qF '"host_name": "custom.example.com"' "${proj}/meta"; then
        echo "❌ ERROR: '--force-key host_name' did not revert it."
        return 1
    fi

    rm -rf "$iso_home" "$proj"
    echo "✅ Config reset-all and revert verified, including the state-bearing refusal (LDM-#1853/#1854)."
    return 0
}

# LDM-#2138: the offline slice of `ldm ai`. The conversation itself needs a
# third-party API, a 60-second timeout and a secret, so it is deliberately NOT
# asserted -- a gate that goes red for a Google outage trains everyone to ignore
# red. What is asserted needs nothing outside this script's control:
#
#   1. `ldm ai --help` exits 0.
#   2. bare `ldm -y ai` is not an argparse error (the LDM-#1505 regression: a
#      required positional made the bare form the one that could not work). It
#      is refused by cmd_ai with "needs a question", exit 1.
#   3. `ldm -y ai <question>` with no key fails cleanly and RETURNS: -y makes
#      UI.ask return its default, so _get_gemini_val reaches UI.die before any
#      network call. The aistudio URL must be printed first (LDM-#1971).
#
# Isolated LDM_HOME, like the config guards below: an operator with a real
# gemini_api_key in ~/.ldmrc would otherwise sail past the key prompt and call
# Google, turning a deterministic check into a network one on exactly the
# machines most likely to have a key. stdin is /dev/null and the call is
# bounded, so a regression that prompts fails the check instead of hanging the
# suite. Output shapes observed from source with an empty LDM_HOME.
verify_ai_offline() {
    local ldm_cmd="$1"
    local work_dir="$2"
    local limit="${3:-60}"

    local iso_home="${work_dir}/ai-offline-home"
    rm -rf "$iso_home"
    mkdir -p "$iso_home" || return 1

    local help_code
    LDM_HOME="$iso_home" "$ldm_cmd" ai --help </dev/null >/dev/null 2>&1 \
        && help_code=0 || help_code=$?
    if [ "$help_code" -ne 0 ]; then
        rm -rf "$iso_home"
        echo "❌ ERROR: 'ldm ai --help' exited ${help_code}, expected 0."
        return 1
    fi

    local bare_out bare_code
    bare_out=$(LDM_HOME="$iso_home" "$ldm_cmd" -y ai </dev/null 2>&1) \
        && bare_code=0 || bare_code=$?
    if [ "$bare_code" -eq 2 ] || echo "$bare_out" | grep -qF "arguments are required"; then
        rm -rf "$iso_home"
        echo "❌ ERROR: bare 'ldm -y ai' is an argparse error (exit ${bare_code}); the query positional must be optional (LDM-#1505)."
        echo "   Output was: ${bare_out}"
        return 1
    fi
    if [ "$bare_code" -ne 1 ] || ! echo "$bare_out" | grep -qF "needs a question"; then
        rm -rf "$iso_home"
        echo "❌ ERROR: bare 'ldm -y ai' should refuse with 'needs a question' and exit 1; got exit ${bare_code}."
        echo "   Output was: ${bare_out}"
        return 1
    fi

    # Bounded: run in the background and give up after $limit seconds.
    local key_log="${iso_home}/ai-no-key.log"
    LDM_HOME="$iso_home" "$ldm_cmd" -y ai status </dev/null >"$key_log" 2>&1 &
    local pid=$! waited=0
    while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$limit" ]; do
        sleep 1
        waited=$((waited + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
        echo "❌ ERROR: 'ldm -y ai <question>' with no key did not return within ${limit}s -- it is prompting or calling the network (LDM-#2138)."
        echo "   Output was: $(cat "$key_log" 2>/dev/null)"
        rm -rf "$iso_home"
        return 1
    fi
    local key_code
    wait "$pid" && key_code=0 || key_code=$?
    local key_out
    key_out=$(cat "$key_log" 2>/dev/null)
    rm -rf "$iso_home"

    if [ "$key_code" -eq 0 ]; then
        echo "❌ ERROR: 'ldm -y ai <question>' with no key exited 0; it must fail when no key is configured."
        echo "   Output was: ${key_out}"
        return 1
    fi
    if ! echo "$key_out" | grep -qF "aistudio.google.com/app/apikey"; then
        echo "❌ ERROR: 'ldm -y ai <question>' with no key did not print where to get one (aistudio.google.com/app/apikey, LDM-#1971)."
        echo "   Output was: ${key_out}"
        return 1
    fi
    if ! echo "$key_out" | grep -qF "API Key is required"; then
        echo "❌ ERROR: 'ldm -y ai <question>' with no key failed (exit ${key_code}) but not at the key check."
        echo "   Output was: ${key_out}"
        return 1
    fi

    echo "✅ 'ldm ai' offline slice verified: --help exits 0, bare form refuses without an argparse error, no-key run returns with the key URL (LDM-#2138)."
    return 0
}

verify_cascading_default_guard() {
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/ldmrc-guard-home"
    rm -rf "$iso_home"
    mkdir -p "$iso_home" || return 1

    local out code
    out=$(LDM_HOME="$iso_home" "$ldm_cmd" config set port 8081 2>&1) && code=0 || code=$?
    local wrote_after_refusal="no"
    [ -f "${iso_home}/.ldmrc" ] && wrote_after_refusal="yes"

    if [ "$code" -eq 0 ]; then
        rm -rf "$iso_home"
        echo "❌ ERROR: 'ldm config set port 8081' reported success. It writes the root of ~/.ldmrc, which the defaults resolver ignores, so the value has no effect (LDM-#1651)."
        echo "   Output was: $out"
        return 1
    fi
    if ! echo "$out" | grep -q "ldm defaults port 8081"; then
        rm -rf "$iso_home"
        echo "❌ ERROR: the write was refused but the message did not name the command that works ('ldm defaults port 8081')."
        echo "   Output was: $out"
        return 1
    fi
    if [ "$wrote_after_refusal" = "yes" ]; then
        rm -rf "$iso_home"
        echo "❌ ERROR: the write was refused but ~/.ldmrc was still created."
        return 1
    fi

    # The other half: a key the defaults resolver does not own must still write.
    local plain_out plain_code
    plain_out=$(LDM_HOME="$iso_home" "$ldm_cmd" config set share_domain e2e.example.com 2>&1) && plain_code=0 || plain_code=$?
    local plain_written="no"
    if [ -f "${iso_home}/.ldmrc" ] && grep -q "e2e.example.com" "${iso_home}/.ldmrc"; then
        plain_written="yes"
    fi
    rm -rf "$iso_home"

    if [ "$plain_code" -ne 0 ] || [ "$plain_written" != "yes" ]; then
        echo "❌ ERROR: 'ldm config set share_domain' should still write ~/.ldmrc (exit ${plain_code}, written=${plain_written}). The guard is too broad."
        echo "   Output was: $plain_out"
        return 1
    fi

    echo "✅ Cascading default write refused with the working command named; non-cascading keys still write."
    return 0
}

# LDM-#1771: `--mac-address` (LDM-#1752) is the v2.23.0 cycle's headline
# feature, and it shipped in v2.23.0-pre.2 parsed and then discarded --
# `cmd_target_add` stored "", `target add` reported success, and ~/.ldmrc
# carried the key with an empty value (LDM-#1759). Nothing local caught it:
# the unit tests asserted the flag was DECLARED and that the docs named it,
# neither followed the value to storage, and this suite had no MAC assertion
# at all. It was found by the maintainer running the released binary.
#
# The pin actually working needs a licensed remote node and is tracked on
# LDM-#1756. Persistence needs nothing, and persistence is the half that broke.
#
# Runs against an isolated LDM_HOME on purpose: this registers a target, and
# the suite runs against the operator's real home everywhere else. The host is
# TEST-NET-1 (RFC 5737, permanently unroutable) and the Docker context that
# `target add` creates is removed immediately, so nothing dials out.
verify_config_answers_from_the_deciding_store() {
    # LDM-#2174: `ldm config` is two stores behind one command name -- the
    # document root of ~/.ldmrc, which `config set` writes, and the `defaults`
    # block, which `config defaults` writes and which
    # DefaultsManager.get_resolved reads. That resolver is what every
    # project-creation decision consults.
    #
    # `_load` returns data["defaults"] whenever that key is present, so a
    # top-level value is invisible to it. The fixture below carries the
    # CONFLICT shape on purpose: a test written against a tidy config cannot
    # see this defect at all.
    #
    # Measured against the pre-fix binary (38ee1ee3~1): `config get
    # database_mode` answered `shared` while every project got `isolated` --
    # the command reported the opposite of what the system did -- and the
    # listing printed the whole block as one collapsed value with the
    # credential inside it verbatim.
    #
    # Isolated LDM_HOME, like the two guards above: the fixture is a
    # deliberately broken ~/.ldmrc and must never be the operator's.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/config-store-home"
    rm -rf "$iso_home"
    mkdir -p "$iso_home" || return 1
    printf '%s\n' '{"defaults": {"database_mode": "isolated", "ngrok_authtoken": "e2e-secret-value"}, "database_mode": "shared"}' > "${iso_home}/.ldmrc"

    local answered
    answered=$(LDM_HOME="$iso_home" "$ldm_cmd" config get database_mode 2>/dev/null | tr -d '\r' | grep -v '^[[:space:]]*$' | tail -1)
    if [ "$answered" != "isolated" ]; then
        echo "❌ ERROR: 'config get database_mode' answered '${answered}', expected 'isolated' (LDM-#2174)."
        echo "     The defaults block is what DefaultsManager resolves, so the top-level"
        echo "     value is inert. Reporting it reports the opposite of what every"
        echo "     project on this machine actually gets."
        rm -rf "$iso_home"
        return 1
    fi

    local listing
    listing=$(LDM_HOME="$iso_home" "$ldm_cmd" config 2>&1)
    case "$listing" in
        *e2e-secret-value*)
            echo "❌ ERROR: 'ldm config' printed a credential from inside the defaults block verbatim (LDM-#2174)."
            echo "     LDM-#1970 masks credential-shaped KEY NAMES, and 'defaults' is not one,"
            echo "     so collapsing the block prints everything inside it unmasked."
            rm -rf "$iso_home"
            return 1
            ;;
    esac
    case "$listing" in
        *shadowed*) ;;
        *)
            echo "❌ ERROR: 'ldm config' did not mark the top-level 'database_mode' as shadowed (LDM-#2174)."
            echo "     Both values are listed, so without the marker the reader cannot tell"
            echo "     which of the two the system uses."
            rm -rf "$iso_home"
            return 1
            ;;
    esac

    rm -rf "$iso_home"
    echo "✅ 'ldm config' answers from the deciding store, expands the defaults block and redacts inside it (LDM-#2174)."
    return 0
}

verify_mac_address_persisted() {
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/mac-pin-home"
    local node="ldm-macpin-check"
    local mac="02:42:ac:11:00:99"

    rm -rf "$iso_home"
    mkdir -p "$iso_home" || return 1

    local out code
    out=$(LDM_HOME="$iso_home" "$ldm_cmd" -y target add "$node" \
        --host 192.0.2.12 --mac-address "$mac" 2>&1) && code=0 || code=$?
    docker context rm "$node" >/dev/null 2>&1 || true

    if [ "$code" -ne 0 ]; then
        rm -rf "$iso_home"
        echo "❌ ERROR: 'ldm target add --mac-address' exited ${code}."
        echo "   Output was: $out"
        return 1
    fi

    if [ ! -f "${iso_home}/.ldmrc" ]; then
        rm -rf "$iso_home"
        echo "❌ ERROR: 'ldm target add' reported success but wrote no ~/.ldmrc."
        echo "   Output was: $out"
        return 1
    fi

    if ! grep -qi "$mac" "${iso_home}/.ldmrc"; then
        echo "❌ ERROR: 'ldm target add --mac-address ${mac}' reported success, but the value is absent from ~/.ldmrc."
        echo "   The flag is parsed and discarded, so the MAC pin cannot be exercised at all (LDM-#1759)."
        echo "   Stored configuration was:"
        sed -n '1,40p' "${iso_home}/.ldmrc" | sed 's/^/     /'
        rm -rf "$iso_home"
        return 1
    fi

    rm -rf "$iso_home"
    echo "✅ 'target add --mac-address' persists the value to ~/.ldmrc (LDM-#1759)."
    return 0
}

check_step "Verifying the cascading-default write guard (LDM-#1651)"
if CASCADING_GUARD_OUT=$(verify_cascading_default_guard "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$CASCADING_GUARD_OUT"
else
    echo "$CASCADING_GUARD_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying config reset-all and revert (LDM-#1853/#1854)"
if CONFIG_REVERT_OUT=$(verify_config_reset_and_revert "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$CONFIG_REVERT_OUT"
else
    echo "$CONFIG_REVERT_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying 'ldm config' answers from the store that decides (LDM-#2174)"
if CONFIG_STORE_OUT=$(verify_config_answers_from_the_deciding_store "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$CONFIG_STORE_OUT"
else
    echo "$CONFIG_STORE_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying the offline slice of 'ldm ai' (LDM-#2138)"
if AI_OFFLINE_OUT=$(verify_ai_offline "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$AI_OFFLINE_OUT"
else
    echo "$AI_OFFLINE_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#1808: exercise the MAC pin's REFUSAL, which had never executed.
#
# LDM-#1798 established that exit 3 was unreachable by any supported command:
# `mac_address` is part of the compose service spec, so `ldm run` recreates the
# container whenever it changes and the values always agree. `ldm restart` is
# the route that leaves a stale container, and as of that fix it is where the
# check runs.
#
# No remote node and no licence are needed. A target named anything other than
# `local`, pointed at 127.0.0.1, is checked (`configured_mac` skips only the
# reserved name) while compose drives the LOCAL daemon (`is_local_host`). That
# combination is deliberate and load-bearing -- a proposal to skip the check for
# any loopback host was rejected under LDM-#1804, because on AWS a loopback
# address can front a genuinely remote daemon through an SSH tunnel or nginx.
#
# `--no-wait` is what makes this ~40s rather than a full boot: the container
# only has to exist for its MAC to be readable.
verify_force_is_not_a_positional() {
    # LDM-#1835. `--force` was declared once on a shared parent parser and
    # `parents=` copies action REFERENCES, so a `conflict_handler="resolve"`
    # child that redeclared `-f` or `--force` emptied `option_strings` on the
    # object all 103 subparsers held. argparse renders such an action as a
    # POSITIONAL -- and a positional with nargs=0 always matches, so `force`
    # was True on every invocation of 54 commands with no flag passed. Every
    # guard reading `args.force` was disabled.
    #
    # This asserts the VISIBLE symptom: `--force` renders as an option, not as
    # a bare `force`. It does not assert the parsed value -- there is no CLI
    # surface that prints it, and the guards it gates only fire on paths this
    # script cannot reach safely (forcing a downgrade, bypassing a failed
    # verification). `test_force_is_not_always_on.py` covers the parse; this
    # covers what a user can see, on the real binary.
    local ldm_cmd="$1"
    local out

    out=$("$ldm_cmd" run --help 2>&1) || true

    # Argparse indents an option entry by exactly two spaces; a WRAPPED
    # description line is indented far deeper (24). `--jvm-tiered-stop-at-level`
    # has a description beginning "Force -XX:TieredStopAtLevel=1 ...", so a
    # loose `^[[:space:]]+force` matched that continuation line and reported a
    # defect that was not there. Anchor on the exact indent, and keep the match
    # case-sensitive -- the dest is lowercase `force`, the prose is `Force`.
    if printf '%s\n' "$out" | grep -q '^  force[[:space:]]'; then
        echo "❌ ERROR: 'ldm run --help' renders --force as a bare positional."
        echo "   That is LDM-#1835: the flag is not merely mis-rendered, it is"
        echo "   permanently ON for every command that shares the parent parser."
        echo "   --- the offending line ---"
        printf '%s\n' "$out" | grep '^  force[[:space:]]' | while IFS= read -r l; do
            echo "   | ${l}"
        done
        return 1
    fi

    if ! printf '%s\n' "$out" | grep -q -- '--force'; then
        echo "❌ ERROR: 'ldm run --help' does not mention --force at all."
        echo "   Expected it as an option; the flag may have been removed."
        return 1
    fi

    echo "✅ '--force' renders as an option, not an always-firing positional (LDM-#1835)."
    return 0
}

verify_container_name_honoured() {
    # LDM-#1836. `-c/--container` was accepted and read by nothing: the project
    # was named after its directory instead, silently.
    #
    # The value is stored SANITISED, and that is what this asserts. composer.py
    # runs the name through sanitize_id() before stamping the ownership labels,
    # while prune.py reads meta["container_name"] raw to decide which projects
    # are live. A raw value would be labelled as one string and matched as
    # another, and prune would offer a LIVE project's containers as orphans.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/cname-home"
    local run_dir="${work_dir}/cname-work"
    local proj="ldmcname"
    local requested="LDM Cname"
    local expected="LDM-Cname"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    _cname_teardown() {
        (cd "$run_dir" 2>/dev/null && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y >/dev/null 2>&1)
        rm -rf "$iso_home" "$run_dir"
    }

    # --no-up: the meta write is what is under test, so booting Liferay would
    # cost minutes for no additional signal.
    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" \
        -c "$requested" --no-up -y 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _cname_teardown
        echo "❌ ERROR: 'ldm run --container' exited ${code}."
        echo "   Output was: $out"
        return 1
    fi

    local meta_file
    meta_file=$(find "$run_dir" -maxdepth 3 -name meta -type f 2>/dev/null | head -1)
    if [ -z "$meta_file" ]; then
        _cname_teardown
        echo "❌ ERROR: no project 'meta' file was written under ${run_dir}."
        return 1
    fi

    local stored
    stored=$(grep -E '^[[:space:]]*"?container_name"?[[:space:]]*[:=]' "$meta_file" 2>/dev/null \
        | head -1 | sed -E 's/.*[:=][[:space:]]*"?([^",]*)"?.*/\1/' | tr -d '[:space:]')

    if [ -z "$stored" ]; then
        _cname_teardown
        echo "❌ ERROR: meta carries no container_name -- '--container' was ignored (LDM-#1836)."
        echo "   --- meta was ---"
        sed -n '1,20p' "$meta_file" | while IFS= read -r l; do echo "   | ${l}"; done
        return 1
    fi

    if [ "$stored" = "$requested" ]; then
        _cname_teardown
        echo "❌ ERROR: container_name was stored RAW as '${stored}'."
        echo "   composer sanitises before labelling and prune matches raw, so a"
        echo "   live project would be offered as an orphan (LDM-#1836)."
        return 1
    fi

    if [ "$stored" != "$expected" ]; then
        _cname_teardown
        echo "❌ ERROR: expected container_name '${expected}', got '${stored}'."
        return 1
    fi

    # LDM-#1836 second half: a bulk project_meta.update() reset container_name
    # to the project id AFTER the flag was honoured, while db_container_name --
    # derived earlier and absent from that dict -- kept the flag's value. The
    # result was a Liferay container named after the directory and a database
    # container named after the flag. Assert they agree, or that passes unseen.
    local stored_db
    stored_db=$(grep -E '^[[:space:]]*"?db_container_name"?[[:space:]]*[:=]' "$meta_file" 2>/dev/null \
        | head -1 | sed -E 's/.*[:=][[:space:]]*"?([^",]*)"?.*/\1/' | tr -d '[:space:]')
    if [ "$stored_db" != "${expected}-db" ]; then
        _cname_teardown
        echo "❌ ERROR: split naming -- container_name '${stored}' but db_container_name '${stored_db}' (LDM-#1836)."
        return 1
    fi

    _cname_teardown
    echo "✅ '--container' is honoured and stored sanitised as '${expected}' (LDM-#1836)."
    return 0
}

verify_guide_precedence() {
    # LDM-#1824. `ldm guide` advertised three precedence levels, one of which
    # (.ldm/config.json) does not exist, omitted the project meta file, and
    # recommended `ldm config set database_mode` -- which LDM refuses, because
    # `ldm config set` writes where the defaults resolver never looks.
    #
    # It is step 1 of docs/tutorials/first_5_minutes.md, so it was the first
    # thing a new user saw.
    local ldm_cmd="$1"
    local out

    # `-y` is required, not cosmetic. guide.py resolves
    # `non_interactive = args.non_interactive or not sys.stdin.isatty()`, so on
    # a real terminal `ldm guide` enters an input() menu loop and blocks
    # forever. It only appeared to work when first written because the test
    # harness had no tty.
    out=$("$ldm_cmd" -y guide 2>&1) || true

    if printf '%s\n' "$out" | grep -q '\.ldm/config\.json'; then
        echo "❌ ERROR: 'ldm guide' still names .ldm/config.json as a precedence level."
        echo "   No such cascade level exists (LDM-#1824)."
        return 1
    fi

    if printf '%s\n' "$out" | grep -qE 'ldm config set[[:space:]]+database_mode'; then
        echo "❌ ERROR: 'ldm guide' recommends 'ldm config set database_mode',"
        echo "   which LDM refuses for any cascading default (LDM-#1824)."
        return 1
    fi

    if ! printf '%s\n' "$out" | grep -q 'ldm defaults'; then
        echo "❌ ERROR: 'ldm guide' offers no working way to set a default."
        return 1
    fi

    echo "✅ 'ldm guide' describes the real precedence and a command that works (LDM-#1824)."
    return 0
}

verify_init_accepts_tag_prefix() {
    # LDM-#2168. `ldm init --tag-prefix 2026.q3` was refused with
    # `unrecognized arguments: --tag-prefix 2026.q3`, so the command a new user
    # reaches for first could not scope tag discovery to a release line.
    #
    # Asserted as a PARSE, with nothing run: a sentinel option no parser knows
    # rides along, so argparse refuses before `cmd_init` runs and names every
    # argument it did not recognise. A fixed binary names only the sentinel; a
    # broken one names `--tag-prefix 2026.q3` with it. A real `ldm init` would
    # scaffold a project and resolve the prefix against the network for no
    # extra signal -- `test_init_tag_prefix.py` covers the value reaching
    # discovery. Observed on 2026-11-18 against the fix and against a copy with
    # the one `init.add_argument("--tag-prefix", ...)` line removed.
    local ldm_cmd="$1"
    local sentinel="--ldm-e2e-not-an-option"
    local out code

    out=$("$ldm_cmd" init ldm-e2e-tag-prefix --tag-prefix 2026.q3 "$sentinel" 2>&1) && code=0 || code=$?

    local refused
    refused=$(printf '%s\n' "$out" | grep -F 'unrecognized arguments:' | head -1)
    if [ "$code" -ne 2 ] || [ -z "$refused" ] || ! printf '%s\n' "$refused" | grep -qF -- "$sentinel"; then
        echo "❌ ERROR: 'ldm init ... ${sentinel}' did not fail at the parser (exit ${code}), so the parse of --tag-prefix could not be observed."
        echo "   Output was: $(printf '%s\n' "$out" | tail -3)"
        return 1
    fi
    if printf '%s\n' "$refused" | grep -qF -- '--tag-prefix'; then
        echo "❌ ERROR: 'ldm init' does not accept --tag-prefix (LDM-#2168)."
        echo "   | ${refused}"
        return 1
    fi

    echo "✅ 'ldm init' accepts --tag-prefix; the parser refused only the sentinel (LDM-#2168)."
    return 0
}

verify_config_env_refuses_other_service() {
    # LDM-#2384. `ldm config env -s <service> KEY=VAL` parsed `-s` and then
    # dropped it, so the variable was written into custom_env -- which the
    # composer applies to the LIFERAY container only. The fix refuses any
    # service but Liferay, before the project is even resolved.
    #
    # Asserted on all three things a user depends on: exit 1, the refusal
    # naming the service (exit 1 alone also means "Docker not accessible" --
    # the first observation of this check got exactly that), and the project's
    # meta left byte-for-byte unchanged. Observed on 2026-11-18 against the fix
    # and against a copy with the refusal disabled, which wrote the key into
    # custom_env and exited for an unrelated reason.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/envsvc-home"
    local proj_dir="${work_dir}/envsvc-proj"
    local probe_var="LDM_E2E_2384_PROBE"

    rm -rf "$iso_home" "$proj_dir"
    mkdir -p "$iso_home" "$proj_dir" || return 1
    printf '%s' '{"container_name": "envsvc-proj", "tag": "2026.q1.7-lts", "custom_env": "{\"EXISTING\": \"1\"}"}' >"${proj_dir}/meta"
    cp "${proj_dir}/meta" "${iso_home}/meta.before"

    # PYTHONFAULTHANDLER: a fatal error at interpreter shutdown (exit 134 on
    # debian, 2026-11-18) printed only its last lines; this dumps every
    # thread's stack so the next one names its cause.
    local out code
    out=$(cd "$proj_dir" && PYTHONFAULTHANDLER=1 LDM_HOME="$iso_home" "$ldm_cmd" -y --no-color config env -s my-ext "${probe_var}=1" 2>&1) && code=0 || code=$?

    # Compared in the shell, never with cmp: rockylinux:9 ships without
    # diffutils, so `cmp` was "command not found" (127) and `! cmp` reported a
    # change that never happened. The trailing `x` keeps a trailing newline
    # from being stripped by the substitution.
    local meta_now meta_before
    meta_now="$(cat "${proj_dir}/meta" 2>/dev/null; printf x)"
    meta_before="$(cat "${iso_home}/meta.before" 2>/dev/null; printf x)"

    local verdict=""
    if [ "$code" -ne 1 ]; then
        verdict="'ldm config env -s my-ext' exited ${code}; expected 1 (LDM-#2384)."
        [ "$code" -gt 128 ] && verdict="${verdict} That is signal $((code - 128)) -- the process was killed or aborted, not refused."
    elif ! printf '%s\n' "$out" | grep -qF "cannot target service 'my-ext'"; then
        verdict="'ldm config env -s my-ext' exited 1, but not for the service refusal (LDM-#2384)."
    elif [ "$meta_now" != "$meta_before" ]; then
        verdict="'ldm config env -s my-ext' refused, yet the project's meta changed (LDM-#2384)."
    fi

    if [ -n "$verdict" ]; then
        # Everything needed to diagnose it, before the fixture is removed.
        echo "❌ ERROR: ${verdict}"
        echo "   Full output was:"
        printf '%s\n' "$out" | sed 's/^/   | /'
        if [ "$meta_now" != "$meta_before" ]; then
            echo "   meta before: ${meta_before%x}"
            echo "   meta after:  ${meta_now%x}"
        fi
        if [ -f "${iso_home}/.ldm/last-command.log" ]; then
            echo "   last-command.log (tail):"
            tail -40 "${iso_home}/.ldm/last-command.log" | sed 's/^/   | /'
        fi
        rm -rf "$iso_home" "$proj_dir"
        return 1
    fi
    rm -rf "$iso_home" "$proj_dir"
    echo "✅ 'ldm config env -s <non-liferay service>' is refused with exit 1 and nothing is written (LDM-#2384)."
    return 0
}

verify_doctor_warns_missing_oauth_erc_list() {
    # LDM-#2407. config-node's `lxcConfig.oauthApplication(erc)` resolves only
    # ERCs listed in LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES, which
    # only the extension author writes (in LCP.json), and config-node 0.4.1
    # throws an unhelpful TypeError without it. `ldm doctor` now warns.
    #
    # Static fixture, no boot: doctor reads the project from the working
    # directory and walks it for LCP.json whether or not anything runs. Its
    # exit code is NOT asserted -- a throwaway project with no compose file or
    # licence fails other doctor checks by design. Asserted instead: the warn
    # row, the hint carrying the exact line to add (`--detailed` prints hints),
    # and silence once the variable is present, so the row is about THIS gap
    # and not something every microservice trips. Observed on 2026-11-18
    # against the fix and against a copy with the check disabled.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/ercdoc-home"
    local proj_dir="${work_dir}/ercdoc-proj"
    local cx="${proj_dir}/client-extensions/svc"
    local var="LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES"

    rm -rf "$iso_home" "$proj_dir"
    mkdir -p "$iso_home" "$cx" || return 1
    printf '%s' '{"container_name": "ercdoc-proj", "tag": "2026.q1.7-lts"}' >"${proj_dir}/meta"
    cat >"${cx}/client-extension.yaml" <<'YAML'
svc-oahs:
    .serviceAddress: localhost:3001
    name: Svc Headless Server
    scopes:
        -   Liferay.Headless.Delivery.everything
    type: oAuthApplicationHeadlessServer
YAML
    printf '%s' '{"id": "svc", "kind": "Deployment", "env": {}}' >"${cx}/LCP.json"
    printf 'FROM node:22\n' >"${cx}/Dockerfile"
    printf '%s' '{"dependencies": {"@rotty3000/config-node": "^0.4.1"}}' >"${cx}/package.json"

    local out quiet verdict=""
    out=$(cd "$proj_dir" && LDM_HOME="$iso_home" "$ldm_cmd" --no-color doctor --detailed 2>&1) || true

    if ! printf '%s\n' "$out" | grep 'OAuth ERC List' | grep -qF 'Missing (client-extensions/svc)'; then
        verdict="'ldm doctor' did not warn that client-extensions/svc's LCP.json lacks ${var} (LDM-#2407)."
    elif ! printf '%s\n' "$out" | grep -qF "\"${var}\": \"svc-oahs\""; then
        verdict="'ldm doctor' warned, but its hint does not carry the line to add (LDM-#2407)."
    else
        printf '%s' "{\"id\": \"svc\", \"kind\": \"Deployment\", \"env\": {\"${var}\": \"svc-oahs\"}}" >"${cx}/LCP.json"
        quiet=$(cd "$proj_dir" && LDM_HOME="$iso_home" "$ldm_cmd" --no-color doctor --detailed 2>&1) || true
        if printf '%s\n' "$quiet" | grep -qF 'OAuth ERC List'; then
            verdict="'ldm doctor' still warns once LCP.json lists the ERC, so the warning is not specific (LDM-#2407)."
            out="$quiet"
        fi
    fi

    rm -rf "$iso_home" "$proj_dir"
    if [ -n "$verdict" ]; then
        echo "❌ ERROR: ${verdict}"
        echo "   doctor said: $(printf '%s\n' "$out" | grep -E 'OAuth|ERC|Traceback|Error' | head -5)"
        return 1
    fi
    echo "✅ 'ldm doctor' warns for a config-node microservice whose LCP.json lacks ${var}, and is quiet once it is set (LDM-#2407)."
    return 0
}

verify_mac_pin_refusal() {
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    local boot_port
    boot_port=$(pick_free_port 8080)
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/mac-refusal-home"
    local run_dir="${work_dir}/mac-refusal-work"
    local node="ldm-macrefuse-node"
    local proj="ldmmacrefuse"
    local mac_a="02:aa:bb:cc:dd:01"
    local mac_b="02:aa:bb:cc:dd:02"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    _macrefuse_teardown() {
        (cd "$run_dir" 2>/dev/null && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y >/dev/null 2>&1)
        docker rm -f "$proj" "${proj}-db" >/dev/null 2>&1
        rm -rf "$iso_home" "$run_dir"
    }

    local out code
    out=$(LDM_HOME="$iso_home" "$ldm_cmd" -y target add "$node" \
        --host 127.0.0.1 --mac-address "$mac_a" 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _macrefuse_teardown
        echo "❌ ERROR: could not register the pinned target (exit ${code})."
        echo "   Output was: $out"
        return 1
    fi

    # Boot far enough for the container to exist; its MAC is readable from
    # creation, so waiting for Liferay would cost minutes for no extra signal.
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" \
        --node "$node" -y -t 2026.q1.7-lts --no-wait --port "$boot_port" 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _macrefuse_teardown
        echo "❌ ERROR: could not start the pinned project (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    local actual
    actual=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.MacAddress}}{{end}}' "$proj" 2>/dev/null)
    if [ "$actual" != "$mac_a" ]; then
        _macrefuse_teardown
        echo "❌ ERROR: the container did not take the pinned MAC (got '${actual}', wanted ${mac_a})."
        echo "   Compose accepted the request but the toolchain did not honour it (LDM-#1752)."
        return 1
    fi

    # Change what is CONFIGURED, leaving the running container alone. This is
    # the only way to make the two disagree -- `ldm run` would recreate it.
    LDM_HOME="$iso_home" "$ldm_cmd" target add "$node" --mac-address "$mac_b" \
        >/dev/null 2>&1 || true
    if ! grep -qi "$mac_b" "${iso_home}/.ldmrc" 2>/dev/null; then
        _macrefuse_teardown
        echo "❌ ERROR: could not change the configured MAC to ${mac_b}."
        return 1
    fi

    local restart_out restart_code
    restart_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" restart "$proj" 2>&1) \
        && restart_code=0 || restart_code=$?

    _macrefuse_teardown

    if [ "$restart_code" -ne 3 ]; then
        echo "❌ ERROR: 'ldm restart' exited ${restart_code}; the MAC refusal did not fire."
        echo "   The container carries ${mac_a} while ${mac_b} is configured, so this must"
        echo "   exit 3. Left unchecked it boots healthy, logs 'License registered' and"
        echo "   serves the DXP Activation page instead of Sign In (LDM-#1752/#1798)."
        echo "   Output was: $(echo "$restart_out" | tail -5)"
        return 1
    fi
    if ! echo "$restart_out" | grep -qi "$mac_a" || ! echo "$restart_out" | grep -qi "$mac_b"; then
        echo "❌ ERROR: the refusal did not name both the actual and configured MAC."
        echo "   Output was: $(echo "$restart_out" | tail -5)"
        return 1
    fi

    echo "✅ A stale container's MAC is refused with exit 3, naming both values (LDM-#1798)."
    return 0
}

verify_containers_removed_volumes_intact() {
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    local boot_port
    boot_port=$(pick_free_port 8080)
    # LDM-#1873: end-to-end coverage for LDM-#1870's fix. `ldm list` used to
    # report a project whose containers were removed entirely (e.g. `docker
    # rm`, volumes intact) as merely "Stopped" -- indistinguishable from a
    # project that just needs `ldm start`. `ldm start` then reached `docker
    # compose start`, which only starts EXISTING containers and never creates
    # them, surfacing compose's own raw "service ... has no container to
    # start" error instead of refusing up front.
    #
    # This drives the real repro against real Docker: boot a project, `docker
    # rm -f` its containers directly, and assert `ldm list` now reports "Not
    # Created" (not "Stopped"), `ldm start` refuses with exit 1 naming `ldm
    # run`, and `ldm run` recreates the stack from the surviving named volume
    # with no data loss -- proven by a marker file written into the data
    # volume before removal and read back after recreation, not merely by the
    # absence of a crash.
    #
    # `--no-wait` is what keeps this to about a minute rather than a full
    # Liferay boot: the container only has to exist (and its data volume be
    # mountable) for the repro to be exercised -- same reasoning as
    # verify_mac_pin_refusal above.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/notcreated-home"
    local run_dir="${work_dir}/notcreated-work"
    local proj="ldmcontainersgone"
    local marker_path="/opt/liferay/data/.ldm-e2e-marker"
    local marker_val="e2e-${TEST_PORT:-notcreated}"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    _notcreated_teardown() {
        (cd "$run_dir" 2>/dev/null && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y >/dev/null 2>&1)
        docker rm -f "$proj" "${proj}-db" >/dev/null 2>&1
        rm -rf "$iso_home" "$run_dir"
    }

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" \
        -y -t 2026.q1.7-lts --no-wait --port "$boot_port" 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _notcreated_teardown
        echo "❌ ERROR: could not start the project (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    local waited=0
    while [ "$waited" -lt 30 ]; do
        if docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done
    if ! docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _notcreated_teardown
        echo "❌ ERROR: the app container never came up after 'ldm run' -- cannot exercise the removal repro."
        return 1
    fi

    local wrote=false
    for _ in $(seq 1 15); do
        if docker exec "$proj" sh -c "echo '${marker_val}' > '${marker_path}'" >/dev/null 2>&1; then
            wrote=true
            break
        fi
        sleep 1
    done
    if [ "$wrote" != true ]; then
        _notcreated_teardown
        echo "❌ ERROR: could not write the data-volume marker before removal; cannot prove data survival."
        return 1
    fi

    # The repro itself: remove the containers directly, exactly as a manual
    # `docker rm` cleanup (or a daemon losing its state) would. The named
    # volumes are untouched -- only `docker volume rm` removes those.
    docker rm -f "$proj" "${proj}-db" >/dev/null 2>&1

    if docker ps -a --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _notcreated_teardown
        echo "❌ ERROR: 'docker rm -f' did not actually remove the container; the repro state was never reached."
        return 1
    fi

    # 1. LDM-#1870: `ldm list` must report "Not Created", not "Stopped".
    local list_out
    list_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" list 2>&1)
    if ! echo "$list_out" | grep -qF "Not Created"; then
        _notcreated_teardown
        echo "❌ ERROR: 'ldm list' did not report 'Not Created' for a project whose containers were removed (LDM-#1870)."
        echo "   Output was:"
        # Parameter expansion, not `| sed` (SC2001). Bash-only, which this
        # script already is.
        echo "     ${list_out//$'\n'/$'\n'     }"
        return 1
    fi
    if echo "$list_out" | grep -qF "Stopped"; then
        _notcreated_teardown
        echo "❌ ERROR: 'ldm list' still reports 'Stopped' for a project with no containers at all --"
        echo "   indistinguishable from one that merely needs 'ldm start' (LDM-#1870)."
        echo "   Output was:"
        # Parameter expansion, not `| sed` (SC2001). Bash-only, which this
        # script already is.
        echo "     ${list_out//$'\n'/$'\n'     }"
        return 1
    fi

    # 2. LDM-#1870: `ldm start` must refuse up front (exit 1) naming `ldm
    #    run`, rather than letting `docker compose start` surface its own raw
    #    error.
    local start_out start_code
    start_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" start "$proj" 2>&1) \
        && start_code=0 || start_code=$?
    if [ "$start_code" -ne 1 ]; then
        _notcreated_teardown
        echo "❌ ERROR: 'ldm start' exited ${start_code} for a project with no containers; expected 1 (LDM-#1870)."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi
    if ! echo "$start_out" | grep -qF "ldm run"; then
        _notcreated_teardown
        echo "❌ ERROR: 'ldm start' refused but did not name 'ldm run' (LDM-#1870)."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi

    # 3. `ldm run` must recreate the stack from the surviving named volume --
    #    no data loss.
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" \
        -y -t 2026.q1.7-lts --no-wait --port "$boot_port" 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _notcreated_teardown
        echo "❌ ERROR: 'ldm run' could not recreate '${proj}' after its containers were removed (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    waited=0
    while [ "$waited" -lt 30 ]; do
        if docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done

    local marker_read=""
    for _ in $(seq 1 15); do
        marker_read=$(docker exec "$proj" cat "$marker_path" 2>/dev/null || true)
        [ -n "$marker_read" ] && break
        sleep 1
    done
    marker_read=$(echo "$marker_read" | tr -d '[:space:]')

    if [ "$marker_read" != "$marker_val" ]; then
        _notcreated_teardown
        echo "❌ ERROR: the data-volume marker did not survive recreation (got '${marker_read}', wanted '${marker_val}')."
        echo "   'ldm run' recreated the container against a FRESH volume instead of the surviving one -- data loss."
        return 1
    fi

    _notcreated_teardown
    echo "✅ Removed containers report 'Not Created' (not 'Stopped'), 'ldm start' refuses naming 'ldm run' (exit 1), and 'ldm run' recreates from the surviving volume with no data loss (LDM-#1870/#1873)."
    return 0
}

verify_stop_hint_and_start_confirmation() {
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    local boot_port
    boot_port=$(pick_free_port 8080)
    # LDM-#1937: the complement of verify_containers_removed_volumes_intact
    # above. That function covers containers that were REMOVED, where `ldm
    # start` cannot help and must refuse naming `ldm run`. This one covers
    # containers that were merely STOPPED, which is the state `ldm stop`
    # itself leaves behind -- `cmd_stop` runs `docker compose stop`, so the
    # containers still exist and `ldm start` (a plain `docker compose start`)
    # boots them again.
    #
    # Two defects compounded there, and both were invisible to this suite:
    #
    #   1. The stop hint named `ldm run`, which re-runs validation, compose
    #      regeneration and the whole orchestration pipeline for the same
    #      result. Correct advice for the REMOVED state (LDM-#1870), wrong
    #      immediately after a stop we performed ourselves.
    #   2. `ldm start` emitted only `UI.detail`, which prints nothing unless
    #      `--info`/`--verbose` is set, so a successful start produced no
    #      output at all -- and `ldm run` became the habit because it was the
    #      only one of the two that visibly did anything.
    #
    # Both are about what reaches a terminal, so both are asserted against
    # real captured output at DEFAULT verbosity. Neither `--info` nor
    # `--verbose` may be passed below: under either one the old `UI.detail`
    # line printed too, and the regression would pass unnoticed.
    #
    # `--no-wait` keeps this to about a minute: the containers only have to
    # exist and be startable, which is the whole of the state under test.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/stophint-home"
    local run_dir="${work_dir}/stophint-work"
    local proj="ldmstophint"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    _stophint_teardown() {
        (cd "$run_dir" 2>/dev/null && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y >/dev/null 2>&1)
        docker rm -f "$proj" "${proj}-db" >/dev/null 2>&1
        rm -rf "$iso_home" "$run_dir"
    }

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" \
        -y -t 2026.q1.7-lts --no-wait --port "$boot_port" 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        _stophint_teardown
        echo "❌ ERROR: could not start the project (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    local waited=0
    while [ "$waited" -lt 30 ]; do
        if docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done
    if ! docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _stophint_teardown
        echo "❌ ERROR: the app container never came up after 'ldm run' -- cannot exercise the stop/start cycle."
        return 1
    fi

    # 1. LDM-#1937: the stop hint must name `ldm start`, not `ldm run`.
    local stop_out stop_code
    stop_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" -y stop "$proj" 2>&1) \
        && stop_code=0 || stop_code=$?
    if [ "$stop_code" -ne 0 ]; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm stop' exited ${stop_code} for a running project; expected 0."
        echo "   Output was: $(echo "$stop_out" | tail -5)"
        return 1
    fi
    if ! echo "$stop_out" | grep -qF "ldm start"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm stop' did not close with a hint naming 'ldm start' (LDM-#1937)."
        echo "   The containers it just stopped still exist, so 'ldm start' is the cheapest correct next command."
        echo "   Output was: $(echo "$stop_out" | tail -5)"
        return 1
    fi
    if echo "$stop_out" | grep -qF "ldm run"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm stop' still steers the user at 'ldm run' (LDM-#1937)."
        echo "   That re-runs validation, compose regeneration and the whole orchestration"
        echo "   pipeline to achieve what 'docker compose start' already would."
        echo "   Output was: $(echo "$stop_out" | tail -5)"
        return 1
    fi

    # 2. The premise the hint rests on: stopped is not removed. If `ldm stop`
    #    ever removed containers the hint above would be actively wrong, and
    #    nothing else in this suite would notice.
    if ! docker ps -a --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm stop' REMOVED the container rather than stopping it (LDM-#1937)."
        echo "   The 'ldm start' hint it printed would then be wrong -- that is the LDM-#1870 state."
        return 1
    fi
    if docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm stop' returned 0 but the container is still running."
        return 1
    fi

    # 3. LDM-#1937: `ldm start` must say, at default verbosity, that it
    #    worked. Asserted on captured stdout rather than on an exit code,
    #    because the defect was exactly a success that exited 0 in silence.
    local start_out start_code
    start_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" start "$proj" 2>&1) \
        && start_code=0 || start_code=$?
    if [ "$start_code" -ne 0 ]; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' exited ${start_code} for a stopped-but-present project; expected 0."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi
    if [ -z "$(echo "$start_out" | tr -d '[:space:]')" ]; then
        _stophint_teardown
        echo "❌ ERROR: a successful 'ldm start' printed NOTHING at default verbosity (LDM-#1937)."
        echo "   'UI.detail' is gated behind --info/--verbose, so the user got no evidence it had worked."
        return 1
    fi
    if ! echo "$start_out" | grep -qiF "started"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' did not confirm the project started (LDM-#1937)."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi
    if ! echo "$start_out" | grep -qF "$proj"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' confirmed success without naming the project (LDM-#1937)."
        echo "   With --all that leaves the user unable to tell which projects started."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi
    if ! echo "$start_out" | grep -qF "Next step:"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' did not close with a next-step hint (LDM-#1937)."
        echo "   'stop' closed with one and 'start' did not, which is half of why 'ldm run' became the habit."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi
    if ! echo "$start_out" | grep -qF "ldm status"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' closed with a hint that does not name 'ldm status' (LDM-#1937)."
        echo "   Output was: $(echo "$start_out" | tail -5)"
        return 1
    fi

    # 4. And it must actually have started the container, not merely said so.
    waited=0
    while [ "$waited" -lt 30 ]; do
        if docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done
    if ! docker ps --filter "name=^${proj}$" --format '{{.Names}}' 2>/dev/null | grep -qF "$proj"; then
        _stophint_teardown
        echo "❌ ERROR: 'ldm start' reported success but the container is not running (LDM-#1937)."
        echo "   The success line is emitted after the pinned-MAC check precisely so it cannot lie."
        return 1
    fi

    _stophint_teardown
    echo "✅ 'ldm stop' leaves containers present and names 'ldm start' (not 'ldm run'), and 'ldm start' confirms success with a next-step hint at default verbosity (LDM-#1937)."
    return 0
}

verify_local_delete_stays_local() {
    # LDM-#2077: `--delete` now removes the project directory ON THE NODE as
    # well as locally. A LOCAL project must never reach that path --
    # `remove_project_from_target` returns None when the target is local, and
    # a regression in that guard would attempt an ssh for every local user,
    # which is the majority of them.
    #
    # The suite already runs `--delete` dozens of times, so the local path is
    # exercised. Exercised is not asserted: nothing checked that it stayed
    # local, and a teardown that quietly tried to reach a node would still
    # have torn the project down.
    #
    # Anchored on "on node '", which appears in exactly three places in
    # ldm_core, all of them the node-removal code. A bare "node" would match
    # unrelated output.
    #
    # --no-up: the deletion is what is under test, so booting Liferay would
    # cost minutes for no additional signal.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/localdel-home"
    local run_dir="${work_dir}/localdel-work"
    local proj="ldmlocaldel"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" --no-up -y 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: could not create the local project (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    # Where LDM actually put it. --delete's whole promise is that this stops
    # existing, and until LDM-#2077 nothing in either suite asserted that --
    # the 34 other `--delete` calls here are teardowns, which succeed whether
    # or not the directory goes. That is the same shape as the defect itself:
    # a promise nobody checked.
    local proj_dir
    proj_dir=$(find "$run_dir" -maxdepth 2 -type d -name "$proj" 2>/dev/null | head -1)
    if [ -z "$proj_dir" ] || [ ! -d "$proj_dir" ]; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: no project directory was created under ${run_dir}; nothing to delete."
        return 1
    fi

    local del_out del_code
    del_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y 2>&1) && del_code=0 || del_code=$?

    local dir_survived=0
    [ -d "$proj_dir" ] && dir_survived=1
    rm -rf "$iso_home" "$run_dir"

    if [ "$del_code" -ne 0 ]; then
        echo "❌ ERROR: 'ldm rm --delete' on a LOCAL project exited ${del_code}."
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi

    if [ "$dir_survived" -eq 1 ]; then
        echo "❌ ERROR: '--delete' left the project directory behind (LDM-#2077)."
        echo "   ${proj_dir} still exists. The flag's help says it will"
        echo "   \"permanently delete its directory from disk\"."
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi

    if echo "$del_out" | grep -qF "on node '"; then
        echo "❌ ERROR: a local project's deletion announced a node removal (LDM-#2077)."
        echo "   remove_project_from_target must return early when the target is"
        echo "   local; this output means it did not."
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi

    echo "✅ '--delete' removed the project directory, and stayed local."
    return 0
}

verify_teardown_spares_prefixed_project() {
    # LDM-#2777: removing a project must never touch another project whose
    # name merely starts with the same prefix. Teardown swept leftovers with
    # `name=^/<p>-` (containers) and `name=^<p>-` (volumes), so `ldm rm demo
    # --delete` destroyed `demo-staging`'s containers AND its database volume,
    # while the confirmation named only `demo`.
    #
    # No Liferay boot: both projects are created with --no-up, and each gets
    # a stopped container and volumes carrying exactly the labels LDM stamps
    # (`com.liferay.ldm.project`, `com.docker.compose.project`). That is the
    # state teardown sees on a real machine, at a fraction of the cost, and
    # the sibling's resources are what the old prefix sweep removed.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/pfx-home"
    local run_dir="${work_dir}/pfx-work"
    local proj="ldmpfx${TEST_PORT}"
    local sibling="${proj}-staging"

    _pfx_cleanup() {
        docker rm -f "$proj" "$sibling" >/dev/null 2>&1 || true
        local s
        for s in data state db-db-data; do
            docker volume rm -f "${proj}-${s}" "${sibling}-${s}" >/dev/null 2>&1 || true
        done
        rm -rf "$iso_home" "$run_dir"
    }
    _pfx_cleanup
    mkdir -p "$iso_home" "$run_dir" || return 1

    local name out code
    for name in "$proj" "$sibling"; do
        out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$name" --no-up -y 2>&1) && code=0 || code=$?
        if [ "$code" -ne 0 ]; then
            _pfx_cleanup
            echo "❌ ERROR: could not create project '${name}' (exit ${code})."
            echo "   Output was: $(echo "$out" | tail -5)"
            return 1
        fi
        local s
        for s in data state db-db-data; do
            docker volume create \
                --label "com.liferay.ldm.project=${name}" \
                --label "com.liferay.ldm.managed=true" \
                "${name}-${s}" >/dev/null || { _pfx_cleanup; echo "❌ ERROR: could not create volume ${name}-${s}."; return 1; }
        done
        docker create --name "$name" \
            --label "com.liferay.ldm.project=${name}" \
            --label "com.docker.compose.project=${name}" \
            alpine:3 true >/dev/null || { _pfx_cleanup; echo "❌ ERROR: could not create container ${name}."; return 1; }
    done

    # LDM-#2778: a project LDM creates records it, once. `ldm run --no-up`
    # is a real creation path, unlike the smoke project's hand-written meta.
    local created_out
    created_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" info "$proj" --json --meta </dev/null 2>/dev/null || true)
    if ! "$VENV_PYTHON" -c "
import json, sys
from datetime import datetime
meta = json.loads(sys.stdin.read()).get('meta') or {}
for key in ('created_at', 'created_by', 'created_on'):
    assert meta.get(key), key + ' missing'
assert meta.get('created_via') == 'run', 'created_via is not run: ' + repr(meta.get('created_via'))
assert datetime.fromisoformat(meta['created_at']).tzinfo is not None, 'created_at has no timezone'
" <<< "$created_out"; then
        _pfx_cleanup
        echo "❌ ERROR: a project created by 'ldm run --no-up' carries no creation record (LDM-#2778)."
        echo "   Output was: $(echo "$created_out" | tail -15)"
        return 1
    fi

    local del_out del_code
    del_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y 2>&1) && del_code=0 || del_code=$?

    local lost=() kept=() s
    docker container inspect "$sibling" >/dev/null 2>&1 || lost+=("container ${sibling}")
    for s in data state db-db-data; do
        docker volume inspect "${sibling}-${s}" >/dev/null 2>&1 || lost+=("volume ${sibling}-${s}")
        docker volume inspect "${proj}-${s}" >/dev/null 2>&1 && kept+=("volume ${proj}-${s}")
    done
    docker container inspect "$proj" >/dev/null 2>&1 && kept+=("container ${proj}")

    (cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" rm "$sibling" --delete -y >/dev/null 2>&1) || true
    _pfx_cleanup

    if [ "$del_code" -ne 0 ]; then
        echo "❌ ERROR: 'ldm rm ${proj} --delete -y' exited ${del_code}."
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi
    if [ "${#lost[@]}" -gt 0 ]; then
        echo "❌ ERROR: removing '${proj}' destroyed another project's resources (LDM-#2777):"
        printf '     %s\n' "${lost[@]}"
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi
    if [ "${#kept[@]}" -gt 0 ]; then
        echo "❌ ERROR: 'ldm rm ${proj} --delete' left its own resources behind:"
        printf '     %s\n' "${kept[@]}"
        echo "   Output was: $(echo "$del_out" | tail -8)"
        return 1
    fi

    echo "✅ '--delete' removed '${proj}' and left '${sibling}' untouched (LDM-#2777); a created project records its creation (LDM-#2778)."
    return 0
}

verify_node_delete_announces_and_degrades() {
    # LDM-#2080: the LOCAL half of `--delete` is asserted above; the NODE
    # half was not, because the suite has no node and deliberately requires
    # none.
    #
    # It does not need one. A project whose meta names an unregistered
    # target resolves, by config.py's own fallback, to
    # TargetNode(name=X, host=X) -- so the whole node path runs: the
    # announcement, the teardown degradation, remote path construction, the
    # ssh attempt, the failure branch, and the local removal that must still
    # happen. Only a SUCCESSFUL remote rm is out of reach, and that needs a
    # second machine.
    #
    # An unresolvable `.invalid` hostname is used deliberately rather than a
    # TEST-NET-1 address: DNS failure is immediate and depends on nothing,
    # where a TEST-NET-1 connect costs the ConnectTimeout and depends on host
    # routing.
    #
    # This check was WRITTEN and RUN against a real binary before being
    # committed, which is how LDM-#2096 was found -- until that fix the
    # command exited 1 at teardown and this could never have passed. It is
    # also only safe since LDM-#2094 bounded the ssh; before it a prompt
    # could hang the suite, which is the hazard cleanup_1383_artifacts'
    # own comment warns about.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/nodedel-home"
    local run_dir="${work_dir}/nodedel-work"
    local proj="ldmnodedel"
    local node="ldm-no-such-node-${TEST_PORT}.invalid"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" run "$proj" --no-up -y 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: could not create the project for the node-delete check (exit ${code})."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    local proj_dir="${run_dir}/${proj}"
    local meta_file="${proj_dir}/meta"
    if [ ! -f "$meta_file" ]; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: no meta file at ${meta_file}; cannot point the project at a node."
        return 1
    fi

    # read_meta accepts JSON or key=value, so both are handled rather than
    # assumed -- the file LDM actually writes is what the command reads.
    if ! "$VENV_PYTHON" -c "
import json, sys
path, node = sys.argv[1], sys.argv[2]
with open(path, encoding='utf-8') as fh:
    content = fh.read().strip()
if content.startswith('{'):
    meta = json.loads(content)
    meta['target'] = node
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, indent=2)
else:
    lines = [ln for ln in content.splitlines() if not ln.strip().startswith('target=')]
    lines.append('target=' + node)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
" "$meta_file" "$node"; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: could not write the target into ${meta_file}."
        return 1
    fi

    # LDM-#2117: ask LDM what it RESOLVED, not what we wrote.
    #
    # This used to grep the meta file for the node name. On Windows the
    # bytes were present and that guard passed while LDM could not parse
    # the document at all (a BOM defeated read_meta's format sniff), so the
    # check asserted a node removal against a project LDM considered LOCAL.
    # Reading the file is testing the test; reading `ldm list --json` is
    # testing the thing under test. Kept in both halves so they cannot
    # drift.
    local seen_target
    seen_target=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" list --json 2>/dev/null \
        | "$VENV_PYTHON" -c 'import json,sys
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
print(next((r.get("target", "") for r in rows if r.get("project") == sys.argv[1]), ""))' "$proj" 2>/dev/null || true)
    if [ "$seen_target" != "$node" ]; then
        rm -rf "$iso_home" "$run_dir"
        echo "❌ ERROR: LDM does not see '${proj}' as targeting the node (LDM-#2117)."
        echo "   wrote: ${node}"
        echo "   LDM resolved: '${seen_target}'"
        echo "   The check would be vacuous -- it would assert a node removal on a LOCAL project."
        return 1
    fi

    local del_out del_code
    del_out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y 2>&1) && del_code=0 || del_code=$?

    local dir_survived=0
    [ -d "$proj_dir" ] && dir_survived=1
    rm -rf "$iso_home" "$run_dir"

    # 1. LDM-#2096: an unreachable node must not make the project
    #    unremovable. This exited 1 before that fix.
    if [ "$del_code" -ne 0 ]; then
        echo "❌ ERROR: 'ldm rm --delete' against an unreachable node exited ${del_code} (LDM-#2096)."
        echo "   An unreachable node must warn and continue, not fail the removal."
        echo "   Output was: $(echo "$del_out" | tail -10)"
        return 1
    fi

    # 2. LDM-#2077: the node removal announces itself, naming the node.
    #    Anchored on "on node '" exactly as the local check anchors its
    #    NEGATIVE, so the two cannot drift apart.
    if ! echo "$del_out" | grep -qF "on node '${node}'"; then
        echo "❌ ERROR: the node removal did not announce itself (LDM-#2077)."
        echo "   Expected a line naming: on node '${node}'"
        echo "   A removal that leaves no trace is how the original defect hid."
        echo "   Output was: $(echo "$del_out" | tail -10)"
        return 1
    fi

    # 3. It degraded rather than raising, and said the directory survives.
    if ! echo "$del_out" | grep -qi "could not remove"; then
        echo "❌ ERROR: an unreachable node produced no warning (LDM-#2077)."
        echo "   Success and failure must not be distinguishable only by silence."
        echo "   Output was: $(echo "$del_out" | tail -10)"
        return 1
    fi

    # 4. The LOCAL removal still happened.
    if [ "$dir_survived" -eq 1 ]; then
        echo "❌ ERROR: an unreachable node left the LOCAL directory behind (LDM-#2077)."
        echo "   ${proj_dir} still exists."
        echo "   Output was: $(echo "$del_out" | tail -10)"
        return 1
    fi

    echo "✅ A node-targeted '--delete' announces the node, degrades on an unreachable one, and still removes locally."
    return 0
}

verify_bringup_timeout_is_read_by_the_binary() {
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    local boot_port
    boot_port=$(pick_free_port 8080)
    # LDM-#2064: the bound on the stack bring-up is overridable, and the
    # override has to be read by the SHIPPED binary. A unit test can prove the
    # resolver behaves; only this can prove the value reaches it through the
    # real CLI.
    #
    # A MALFORMED value is used deliberately, not `0`. Both warn and both
    # exercise the same read path, but `0` removes the bound -- which would
    # leave THIS run unbounded, reinstating inside the verification suite the
    # exact hang the guard exists to prevent. A malformed value warns and then
    # falls back to the default, so the bring-up stays bounded throughout.
    #
    # Two things are asserted, and the first matters as much as the second: a
    # typo in an environment variable must not stop a stack starting.
    #
    # `--no-wait` keeps this to about a minute. The bound applies to `compose
    # up`, which has already run by the time the containers exist, so waiting
    # for Liferay to boot would add minutes and no signal.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/bringup-home"
    local run_dir="${work_dir}/bringup-work"
    local proj="ldmbringup"

    rm -rf "$iso_home" "$run_dir"
    mkdir -p "$iso_home" "$run_dir" || return 1

    # LDM-#2800: the names are the suite's own. A run stopped part-way through
    # this check leaves ldmbringup-* volumes carrying the old project's UUID,
    # and the next run's new project is then rightly refused ("Starting now
    # would boot on that project's data"). Clear them before and after.
    _bringup_purge() {
        docker ps -a --format '{{.Names}}' 2>/dev/null | grep -E "^${proj}(-|\$)" \
            | while read -r c; do docker rm -f "$c" >/dev/null 2>&1; done
        docker volume ls --format '{{.Name}}' 2>/dev/null | grep -E "^${proj}-" \
            | while read -r v; do docker volume rm -f "$v" >/dev/null 2>&1; done
    }

    _bringup_teardown() {
        (cd "$run_dir" 2>/dev/null && LDM_HOME="$iso_home" "$ldm_cmd" rm "$proj" --delete -y >/dev/null 2>&1)
        _bringup_purge
        rm -rf "$iso_home" "$run_dir"
    }

    _bringup_purge

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" LDM_BRINGUP_TIMEOUT="not-a-number" \
        "$ldm_cmd" run "$proj" -y -t 2026.q1.7-lts --no-wait --port "$boot_port" 2>&1) && code=0 || code=$?

    if [ "$code" -ne 0 ]; then
        _bringup_teardown
        echo "❌ ERROR: a malformed LDM_BRINGUP_TIMEOUT failed the run (exit ${code})."
        echo "   It must warn and fall back to the default, not abort: a typo in"
        echo "   an environment variable should never stop a stack starting."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    if ! echo "$out" | grep -qF "Malformed LDM_BRINGUP_TIMEOUT"; then
        _bringup_teardown
        echo "❌ ERROR: a malformed LDM_BRINGUP_TIMEOUT produced no warning (LDM-#2064)."
        echo "   Either the binary never read the variable, or it read it silently."
        echo "   Either way the documented override cannot be relied on."
        echo "   Output was: $(echo "$out" | tail -10)"
        return 1
    fi

    _bringup_teardown
    echo "✅ LDM_BRINGUP_TIMEOUT is read by the binary: a malformed value warns and falls back."
    return 0
}

# --- LDM-#2109: the search-wipe guard (LDM-#2083) ---------------------------
verify_search_wipe_guard() {
    # LDM-#2083 guards the automatic search volume repair, which deletes the
    # SHARED search data directory: it refuses while other projects run,
    # `--force` overrides that, and the failing container's logs are saved
    # before `docker rm -f` takes them. The repair is reached only when a
    # NEWLY CREATED Elasticsearch misses its readiness window, so this needs
    # three things it controls:
    #
    #   * LDM_SEARCH_READY_TIMEOUT (LDM-#2109). `0` probes nothing, so the
    #     window is missed on every machine -- the refusal needs nothing more.
    #     The `--force` run uses `5`: one probe the instant the container
    #     starts, then one 5s sleep. The log capture needs that sleep, because
    #     at `0` it runs before Elasticsearch has written a line.
    #   * an isolated LDM_HOME, so the data being wiped is this check's own
    #     (`~/.ldm/infra/search/data`) and never the machine's real index;
    #   * a "running project" it owns: a hand-written meta whose
    #     container_name is a running alpine container, which is all
    #     scan_running_projects asks of one. The suite cannot use its own
    #     project for this -- it refuses to start while one runs (LDM-#2085).
    #
    # The repair is only on the creation path, hence the `docker rm -f` of the
    # global search container before each run. The real one is put back at the
    # end, on its real data, which this check never touches.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/searchwipe-home"
    local proj="ldmsearchwipe"
    local proj_dir="${work_dir}/${proj}"
    local search_dir="${iso_home}/.ldm/infra/search"
    local canary="${search_dir}/data/ldm-e2e-2109-canary"

    _searchwipe_teardown() {
        docker rm -f "$proj" liferay-search-global >/dev/null 2>&1
        rm -rf "$proj_dir"
        remove_workspace_dir "$iso_home" >&2
        # Back on the real LDM_HOME, the real data, and the default window.
        # Only after the stand-in is gone, so nothing here can be refused.
        if ! "$ldm_cmd" -y infra setup --search >/dev/null 2>&1; then
            echo "❌ ERROR: could not restore the global search container after the LDM-#2083 check; run 'ldm infra setup --search' by hand."
            return 1
        fi
    }

    docker rm -f "$proj" liferay-search-global >/dev/null 2>&1
    rm -rf "$proj_dir"
    # A leftover home could hold an earlier run's failure log, which would
    # satisfy the capture check below without this run capturing anything.
    if ! remove_workspace_dir "$iso_home" >&2; then
        echo "❌ ERROR: could not clear ${iso_home}; the LDM-#2083 guard was NOT evaluated and this is not a skip."
        return 1
    fi
    mkdir -p "$proj_dir" "${search_dir}/data" || return 1
    printf '{"project_name": "%s", "container_name": "%s"}\n' "$proj" "$proj" > "${proj_dir}/meta"
    echo "canary" > "$canary"
    if ! docker run -d --name "$proj" alpine sleep 600 >/dev/null 2>&1; then
        _searchwipe_teardown
        echo "❌ ERROR: could not start the stand-in running project '${proj}'; the LDM-#2083 guard was NOT evaluated and this is not a skip."
        return 1
    fi

    # 1. A project is running, so the wipe is refused: exit 3, the project
    #    named with how to stop it, and nothing deleted or captured.
    local out code
    out=$(LDM_HOME="$iso_home" LDM_SEARCH_READY_TIMEOUT=0 \
        "$ldm_cmd" -y infra setup --search 2>&1) && code=0 || code=$?
    if [ "$code" -ne 3 ] \
        || ! echo "$out" | grep -qF "Refusing to wipe the shared search data while other LDM projects are running" \
        || ! echo "$out" | grep -qF "ldm stop ${proj}"; then
        _searchwipe_teardown
        echo "❌ ERROR: the search repair was not refused while '${proj}' ran (exit ${code}, expected 3) (LDM-#2083)."
        echo "   Output was: $(echo "$out" | tail -15)"
        return 1
    fi
    if [ ! -f "$canary" ] || echo "$out" | grep -qF "Attempting automatic search volume repair"; then
        _searchwipe_teardown
        echo "❌ ERROR: the refusal was printed, but the search data was wiped anyway (LDM-#2083)."
        return 1
    fi
    # The refusal comes before the capture, so a log here would mean the
    # capture check below cannot tell this run's from it.
    if [ -n "$(find "$search_dir" -maxdepth 1 -name 'search-failure-*.log' 2>/dev/null)" ]; then
        _searchwipe_teardown
        echo "❌ ERROR: a search failure log exists after a refused repair; the refusal must precede the capture (LDM-#2083)."
        return 1
    fi

    # 2. --force proceeds. Exit 3 is still expected: the window applies to
    #    every restart too, so the repair runs at each of its two attempts and
    #    then gives up with "failed to start after 2 restart attempts".
    docker rm -f liferay-search-global >/dev/null 2>&1
    out=$(LDM_HOME="$iso_home" LDM_SEARCH_READY_TIMEOUT=5 \
        "$ldm_cmd" -y --force infra setup --search 2>&1) && code=0 || code=$?
    if [ "$code" -ne 3 ] || ! echo "$out" | grep -qF -- "--force given: deleting the SHARED search data at"; then
        _searchwipe_teardown
        echo "❌ ERROR: --force did not take the repair past the refusal (exit ${code}, expected 3) (LDM-#2083)."
        echo "   Output was: $(echo "$out" | tail -15)"
        return 1
    fi
    if [ -f "$canary" ]; then
        _searchwipe_teardown
        echo "❌ ERROR: --force announced the wipe but the search data is still there (LDM-#2083)."
        return 1
    fi

    # 3. The evidence is kept: a non-empty log beside the data directory, and
    #    saved BEFORE the repair is announced -- the removal follows that line.
    local saved_at repair_at log_file
    saved_at=$(echo "$out" | grep -nF "Saved the failing container's logs to" | head -n 1 | cut -d: -f1)
    repair_at=$(echo "$out" | grep -nF "Attempting automatic search volume repair" | head -n 1 | cut -d: -f1)
    log_file=$(find "$search_dir" -maxdepth 1 -name 'search-failure-*.log' -size +0c 2>/dev/null | head -n 1)
    if [ -z "$log_file" ] || [ -z "$saved_at" ] || [ -z "$repair_at" ] || [ "$saved_at" -ge "$repair_at" ]; then
        _searchwipe_teardown
        echo "❌ ERROR: the failing search container's logs were not captured before its removal (LDM-#2083)."
        echo "   log file: '${log_file}', saved at line '${saved_at}', repair at line '${repair_at}'."
        echo "   Output was: $(echo "$out" | tail -15)"
        return 1
    fi

    _searchwipe_teardown || return 1
    echo "✅ The search wipe is refused while a project runs, --force overrides it, and the failing container's logs are saved first (LDM-#2083/#2109)."
    return 0
}
# --- end LDM-#2109 ----------------------------------------------------------

verify_ssl_renewal_reissues() {
    # The certificate directory and the renewal command, both asserted because
    # `docs/TROUBLESHOOTING.md` told Windows/WSL users to
    # `rm -rf ~/.ldm/infra/certs` -- a path that has never existed anywhere in
    # this repository. The delete silently removed nothing, LDM reused the
    # certificates already on disk, and a correctly-set `CAROOT` therefore
    # looked like it had done nothing at all. Reported from a real WSL setup,
    # where it cost an afternoon and was diagnosed as "mkcert keeps using the
    # Linux CA" when the certificates were simply never replaced.
    #
    # `ldm renew-ssl` is the supported path and it does the whole job: it
    # unlinks `<host>.pem`/`<host>-key.pem` from `<home>/liferay-docker-certs`
    # and re-issues against whatever CA is currently in effect.
    #
    # Isolated via `LDM_HOME`, which `get_actual_home()` honours (LDM-#1349) --
    # so this never touches the developer's real certificate store.
    local ldm_cmd="$1"
    local work_dir="$2"

    local iso_home="${work_dir}/ssl-home"
    local run_dir="${work_dir}/ssl-work/sslproj"
    local host="sslprobe.test"

    if ! command -v mkcert >/dev/null 2>&1; then
        # Announced, not silently passed: without mkcert there is no CA to
        # issue from and the assertion below would be vacuous.
        echo "⚠️  SKIPPED (not run): mkcert is not installed, so SSL renewal cannot be exercised."
        return 0
    fi

    rm -rf "$iso_home" "${work_dir}/ssl-work"
    mkdir -p "$iso_home" "$run_dir" || return 1
    printf '{"tag":"2026.q1.7-lts","container_name":"sslproj","port":18099,"db_type":"postgresql","host_name":"%s"}' "$host" > "${run_dir}/meta"

    local cert_dir="${iso_home}/liferay-docker-certs"
    local cert="${cert_dir}/${host}.pem"
    local key="${cert_dir}/${host}-key.pem"

    local out code
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" renew-ssl 2>&1) && code=0 || code=$?
    if [ "$code" -ne 0 ]; then
        rm -rf "$iso_home" "${work_dir}/ssl-work"
        echo "❌ ERROR: 'ldm renew-ssl' exited ${code}."
        echo "   Output was: $(echo "$out" | tail -5)"
        return 1
    fi

    # 1. The directory the documentation names must be the one LDM uses.
    if [ ! -f "$cert" ] || [ ! -f "$key" ]; then
        rm -rf "$iso_home" "${work_dir}/ssl-work"
        echo "❌ ERROR: 'ldm renew-ssl' did not produce ${host}.pem and ${host}-key.pem in <home>/liferay-docker-certs."
        echo "   Found: $(find "$cert_dir" -maxdepth 1 -type f -exec basename {} \; 2>/dev/null | tr '\n' ' ')"
        echo "   docs/TROUBLESHOOTING.md tells WSL users where to find these; if the location moves, that guidance silently stops working."
        return 1
    fi

    # 2. The path the documentation USED to name must stay absent. If a
    #    `.ldm/infra/certs` ever appears, the old instructions become right
    #    again and this assertion should be revisited rather than deleted.
    if [ -d "${iso_home}/.ldm/infra/certs" ]; then
        rm -rf "$iso_home" "${work_dir}/ssl-work"
        echo "❌ ERROR: certificates now also live in .ldm/infra/certs -- docs/TROUBLESHOOTING.md and this check both assume they do not."
        return 1
    fi

    # 3. Renewal must actually RE-ISSUE. A no-op would leave a WSL user with
    #    Linux-CA-signed certificates after every documented remedy, which is
    #    exactly the reported symptom.
    local serial_before serial_after
    serial_before=$(openssl x509 -in "$cert" -noout -serial 2>/dev/null)
    out=$(cd "$run_dir" && LDM_HOME="$iso_home" "$ldm_cmd" renew-ssl 2>&1) && code=0 || code=$?
    serial_after=$(openssl x509 -in "$cert" -noout -serial 2>/dev/null)

    if [ -z "$serial_before" ] || [ "$serial_before" = "$serial_after" ]; then
        rm -rf "$iso_home" "${work_dir}/ssl-work"
        echo "❌ ERROR: 'ldm renew-ssl' did not re-issue the certificate (serial unchanged: ${serial_before:-unreadable})."
        echo "   A renewal that silently no-ops is indistinguishable from the LDM-#1944-era"
        echo "   WSL report, where the remedy appeared to run and the old certificate stayed."
        return 1
    fi

    rm -rf "$iso_home" "${work_dir}/ssl-work"
    echo "✅ 'ldm renew-ssl' re-issues into <home>/liferay-docker-certs (serial changes), and .ldm/infra/certs is not used."
    return 0
}

check_step "Verifying SSL renewal re-issues into the documented directory (LDM-#1958)"
if SSLRENEW_OUT=$(verify_ssl_renewal_reissues "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$SSLRENEW_OUT"
else
    echo "$SSLRENEW_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying --mac-address is persisted (LDM-#1759/#1771)"
if MAC_PIN_OUT=$(verify_mac_address_persisted "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$MAC_PIN_OUT"
else
    echo "$MAC_PIN_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying the MAC pin's refusal fires (LDM-#1798/#1808)"
if MAC_REFUSAL_OUT=$(verify_mac_pin_refusal "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$MAC_REFUSAL_OUT"
else
    echo "$MAC_REFUSAL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying containers-removed-volumes-intact end-to-end (LDM-#1870/#1873)"
if NOTCREATED_OUT=$(verify_containers_removed_volumes_intact "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$NOTCREATED_OUT"
else
    echo "$NOTCREATED_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying the stop hint and the start confirmation (LDM-#1937)"
if STOPHINT_OUT=$(verify_stop_hint_and_start_confirmation "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$STOPHINT_OUT"
else
    echo "$STOPHINT_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying a local --delete stays local (LDM-#2077)"
if LOCALDEL_OUT=$(verify_local_delete_stays_local "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$LOCALDEL_OUT"
else
    echo "$LOCALDEL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying --delete spares a project with a longer name (LDM-#2777)"
if PFXDEL_OUT=$(verify_teardown_spares_prefixed_project "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$PFXDEL_OUT"
else
    echo "$PFXDEL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying a node-targeted --delete announces and degrades (LDM-#2080)"
if NODEDEL_OUT=$(verify_node_delete_announces_and_degrades "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$NODEDEL_OUT"
else
    echo "$NODEDEL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying LDM_BRINGUP_TIMEOUT is read by the binary (LDM-#2064)"
if BRINGUP_TMO_OUT=$(verify_bringup_timeout_is_read_by_the_binary "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$BRINGUP_TMO_OUT"
else
    echo "$BRINGUP_TMO_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# --- LDM-#2109: the search-wipe guard (LDM-#2083) ---------------------------
check_step "Verifying the search wipe is guarded (LDM-#2083/#2109)"
if SEARCHWIPE_OUT=$(verify_search_wipe_guard "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$SEARCHWIPE_OUT"
else
    echo "$SEARCHWIPE_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
# --- end LDM-#2109 ----------------------------------------------------------

check_step "Verifying --force is not an always-firing positional (LDM-#1835)"
if FORCE_POS_OUT=$(verify_force_is_not_a_positional "$LDM_CMD"); then
    report_ok "$FORCE_POS_OUT"
else
    echo "$FORCE_POS_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying --container is honoured and sanitised (LDM-#1836)"
if CNAME_OUT=$(verify_container_name_honoured "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$CNAME_OUT"
else
    echo "$CNAME_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying 'ldm guide' precedence output (LDM-#1824)"
if GUIDE_OUT=$(verify_guide_precedence "$LDM_CMD"); then
    report_ok "$GUIDE_OUT"
else
    echo "$GUIDE_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying 'ldm init' accepts --tag-prefix (LDM-#2168)"
if INIT_TAG_PREFIX_OUT=$(verify_init_accepts_tag_prefix "$LDM_CMD"); then
    report_ok "$INIT_TAG_PREFIX_OUT"
else
    echo "$INIT_TAG_PREFIX_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying 'ldm config env -s <service>' refuses rather than writing to Liferay (LDM-#2384)"
if ENV_SVC_OUT=$(verify_config_env_refuses_other_service "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$ENV_SVC_OUT"
else
    echo "$ENV_SVC_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying 'ldm doctor' warns on a missing OAuth ERC list (LDM-#2407)"
if ERC_DOCTOR_OUT=$(verify_doctor_warns_missing_oauth_erc_list "$LDM_CMD" "$LDM_WORKSPACE"); then
    report_ok "$ERC_DOCTOR_OUT"
else
    echo "$ERC_DOCTOR_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying the linked workspace path is recorded (LDM-#1684/#1689)"
if LINKED_WS_OUT=$(verify_linked_workspace_path "$LDM_CMD" "$LDM_WORKSPACE" "$LINKED_WS_PROJECT"); then
    report_ok "$LINKED_WS_OUT"
else
    echo "$LINKED_WS_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying Liferay Cloud workspace import (LDM-#1681)"
if CLOUD_IMPORT_OUT=$(verify_cloud_workspace_import "$LDM_CMD" "$LDM_WORKSPACE" "$CLOUD_IMPORT_PROJECT" "$CLOUD_NOID_PROJECT"); then
    report_ok "$CLOUD_IMPORT_OUT"
else
    echo "$CLOUD_IMPORT_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying the workspace product-pin mismatch warning (LDM-#1658)"
if PRODUCT_PIN_OUT=$(verify_workspace_product_pin "$LDM_CMD" "$LDM_WORKSPACE" "$PRODUCT_PIN_PROJECT"); then
    report_ok "$PRODUCT_PIN_OUT"
else
    echo "$PRODUCT_PIN_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying local .ldmp manifest verification (LDM-#1621)"
if LDMP_REFUSAL_OUT=$(verify_ldmp_manifest_refusal "$LDM_CMD" "$LDM_WORKSPACE" "$LDMP_REFUSAL_PROJECT"); then
    report_ok "$LDMP_REFUSAL_OUT"
else
    echo "$LDMP_REFUSAL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#1629: the same refusal, on the manifest shape the strict read used to
# miss entirely. Run separately rather than folded into the check above because
# the two corruptions take different branches of read_meta -- the one above
# fails in json.loads, this one has to be caught by the flat parser -- so a
# single fixture cannot cover both.
check_step "Verifying the .ldmp manifest refusal on a saved HTTP error page (LDM-#1629)"
if LDMP_HTML_REFUSAL_OUT=$(verify_ldmp_manifest_refusal "$LDM_CMD" "$LDM_WORKSPACE" "$LDMP_REFUSAL_PROJECT" "html-error-page"); then
    report_ok "$LDMP_HTML_REFUSAL_OUT"
else
    echo "$LDMP_HTML_REFUSAL_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying a portless localhost OAuth redirect is rewritten (LDM-#2175)"
if PORTLESS_OUT=$(verify_portless_redirect_rewrite "$LDM_CMD" "$LDM_WORKSPACE" "$PORTLESS_PROJECT"); then
    report_ok "$PORTLESS_OUT"
else
    echo "$PORTLESS_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

check_step "Verifying Sudo Guard (Behavioral)"
if [ "$GITHUB_ACTIONS" = "true" ]; then
    echo "⚠️  Skipping behavioral Sudo Guard check (Sudo allowed in CI)."
elif [[ "$OSTYPE" == "linux"* ]] && command -v unshare &>/dev/null; then
    # unshare -r runs the command as simulated root (UID 0) in a new namespace
    SUDO_BLOCK_OUT=$(unshare -r "$LDM_CMD" system version 2>&1 || true)
    if echo "$SUDO_BLOCK_OUT" | grep -q "Do not run LDM with 'sudo'"; then
        report_ok "✅ Sudo Guard verified (Blocked 'version')."

        # LDM-#2520: no command is exempt any more. fix-hosts elevates its
        # own write, so it must be refused as root like everything else.
        # Captured first: under pipefail, ldm's exit 1 for the refusal would
        # fail a `| grep -q` pipeline even when the message matched.
        FIXHOSTS_ROOT_OUT=$(unshare -r "$LDM_CMD" system fix-hosts 2>&1 || true)
        if echo "$FIXHOSTS_ROOT_OUT" | grep -q "Do not run LDM with 'sudo'"; then
            report_ok "✅ Sudo Guard verified (Blocked 'fix-hosts' too, LDM-#2520)."
        else
            echo "❌ ERROR: Sudo Guard let 'fix-hosts' run as root (LDM-#2520)." | tee -a "$RESULTS_FILE_TMP" && exit 1
        fi
    else
        # If unshare failed for other reasons (e.g. namespaces disabled), skip gracefully
        if echo "$SUDO_BLOCK_OUT" | grep -q "unshare: "; then
             echo "⚠️  Skipping behavioral Sudo Guard check (unshare simulation failed: $SUDO_BLOCK_OUT)."
        else
             echo "❌ ERROR: Sudo Guard failed to block simulated root execution." && exit 1
        fi
    fi
else
    echo "⚠️  Skipping behavioral Sudo Guard check (unshare not available or not Linux)."
fi

check_step "Verifying System Tray (GUI)"
if [[ "$OSTYPE" == "linux"* ]] && [ -z "$DISPLAY" ]; then
    echo "⚠️  Skipping System Tray check (DISPLAY not set on Linux)."
else
    # Launch ldm tray in background
    "$LDM_CMD" tray > tray.log 2>&1 &
    TRAY_PID=$!
    
    # Wait to see if it crashes
    sleep 5
    if kill -0 $TRAY_PID 2>/dev/null; then
        report_ok "✅ System Tray application started successfully and remained alive."
        disown $TRAY_PID 2>/dev/null || true
        kill $TRAY_PID 2>/dev/null || true
    else
        # To the report, not only the console: v2.28.0-pre.2's macOS tray
        # failure left the report with no reason at all.
        echo "❌ ERROR: System Tray application crashed or failed to start." | tee -a "$RESULTS_FILE_TMP"
        { echo "--- tray.log ---"; cat tray.log; echo "--- end ---"; } | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi
fi

check_step "Verifying ldm doctor Dependency Integrity"
DOCTOR_OUT=$("$LDM_CMD" doctor --detailed --skip-project 2>&1 || true)
if echo "$DOCTOR_OUT" | grep -q "Dependency Integrity"; then
    if echo "$DOCTOR_OUT" | grep -Ei "Dependency Integrity.*(❌|Failed|Missing)"; then
        echo "❌ ERROR: ldm doctor Dependency Integrity check failed:" | tee -a "$RESULTS_FILE_TMP"
        echo "$DOCTOR_OUT" | grep -i "Dependency Integrity" | tee -a "$RESULTS_FILE_TMP"
        exit 1
    else
        report_ok "✅ ldm doctor Dependency Integrity verified." | tee -a "$RESULTS_FILE_TMP"
    fi
else
    echo "⚠️  Skipping Dependency Integrity check (binary install — no requirements.txt found)."
fi

check_step "Verifying Project Collision Detection"
# Use --no-seed to avoid 1GB download for a simple collision test
if ! "$LDM_CMD" -y run "${COLLISION_PROJECT}" --tag 2026.q1.4-lts --port 8099 --no-wait --no-up --no-seed > col_init.log 2>&1; then
    echo "❌ ERROR: Failed to initialize collision-test project." | tee -a "$RESULTS_FILE_TMP"
    tee -a "$RESULTS_FILE_TMP" < col_init.log
    exit 1
fi

mkdir -p "${COLLISION_PROJECT}/nested"
if (cd "${COLLISION_PROJECT}/nested" && echo "n" | env -u GITHUB_ACTIONS -u CI -u GITLAB_CI LDM_ALLOW_ROOT=true "$LDM_CMD" run "./${COLLISION_PROJECT}" --port 8099 --no-wait --no-up --no-seed 2>&1 | grep -qE "Project collision|already registered"); then
    report_ok "✅ Project Collision verified."
else
    echo "❌ ERROR: Collision detection failed." | tee -a "$RESULTS_FILE_TMP"
    # Print the log of the failed second run for debugging
    (cd "${COLLISION_PROJECT}/nested" && echo "n" | env -u GITHUB_ACTIONS -u CI -u GITLAB_CI LDM_ALLOW_ROOT=true "$LDM_CMD" run "./${COLLISION_PROJECT}" --port 8099 --no-wait --no-up --no-seed 2>&1) | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
"$LDM_CMD" -y rm "${COLLISION_PROJECT}" --delete >/dev/null 2>&1 && rm -rf "${COLLISION_PROJECT}" col_init.log

check_step "Verifying Tag Validation Guardrail"
TAG_WARN_OUT=$("$LDM_CMD" -y run "${TAG_VAL_PROJECT}" --tag invalid-tag --port 8099 --no-wait --no-up --no-seed 2>&1 || true)
if echo "$TAG_WARN_OUT" | grep -q "not listed in official Liferay releases"; then
    report_ok "✅ Tag Validation Guardrail verified."
else
    echo "❌ ERROR: Tag Validation Guardrail failed. Output was: $TAG_WARN_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
"$LDM_CMD" -y rm "${TAG_VAL_PROJECT}" --delete >/dev/null 2>&1 && rm -rf "${TAG_VAL_PROJECT}"

check_step "Verifying Nightly & Master Build Flags (--nightly / --master)"
NIGHTLY_TEST_PROJ="nightly-test-${TEST_PORT}"
MASTER_TEST_PROJ="master-test-${TEST_PORT}"

"$LDM_CMD" -y run "${NIGHTLY_TEST_PROJ}" --nightly --port 8098 --no-wait --no-up >/dev/null 2>&1
if grep -q "nightly" "${NIGHTLY_TEST_PROJ}/meta"; then
    report_ok "✅ --nightly flag resolution verified."
else
    echo "❌ ERROR: --nightly flag resolution failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
"$LDM_CMD" -y rm "${NIGHTLY_TEST_PROJ}" --delete >/dev/null 2>&1 && rm -rf "${NIGHTLY_TEST_PROJ}"

"$LDM_CMD" -y run "${MASTER_TEST_PROJ}" --master --port 8097 --no-wait --no-up >/dev/null 2>&1
if grep -q "nightly" "${MASTER_TEST_PROJ}/meta"; then
    report_ok "✅ --master flag alias verified."
else
    echo "❌ ERROR: --master flag alias failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
"$LDM_CMD" -y rm "${MASTER_TEST_PROJ}" --delete >/dev/null 2>&1 && rm -rf "${MASTER_TEST_PROJ}"

check_step "Verifying Compute Target Management & Connectivity Probe"
log_and_run "Target List" "$LDM_CMD" target ls
log_and_run "Target Status (Local)" "$LDM_CMD" target status local

check_step "Testing Target CRUD Cycle"
log_and_run "Target Add (Mock Node)" "$LDM_CMD" target add "$TARGET_TEST_NODE" --host 127.0.0.1
if "$LDM_CMD" target ls | grep -q "$TARGET_TEST_NODE"; then
    report_ok "✅ Target registration verified."
else
    echo "❌ ERROR: Target $TARGET_TEST_NODE not found in registry." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
log_and_run "Target Remove (Mock Node)" "$LDM_CMD" target rm "$TARGET_TEST_NODE"

check_step "Testing Loopback Subnet Target Registration & Local Context Resolution"
LOOPBACK_TEST_NODE="loopback-node-${TEST_PORT}"
log_and_run "Target Add (127.0.0.2 Loopback)" "$LDM_CMD" target add "$LOOPBACK_TEST_NODE" --host 127.0.0.2
if "$LDM_CMD" target ls | grep -q "$LOOPBACK_TEST_NODE"; then
    report_ok "✅ Loopback target registration verified."
else
    echo "❌ ERROR: Target $LOOPBACK_TEST_NODE not found in registry." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
log_and_run "Target Status (Loopback Node)" "$LDM_CMD" target status "$LOOPBACK_TEST_NODE"
log_and_run "Target Remove (Loopback Node)" "$LDM_CMD" target rm "$LOOPBACK_TEST_NODE"

# --- LDM-#1383: E2E cover for the v2.18.0 remote-node / port-conflict UX ----
#
# #1341, #1345 and #1350 shipped with unit tests only, each deferred on the
# same principle: an assertion must depend on nothing the script cannot
# control. That principle stands. What #1383 got wrong was assuming the only
# way to satisfy it was a real remote node and a real timing race. All three
# have a deterministic lever that touches no network at all.
#
# #1345 was the last holdout (#1398). It was thought to need a real failing
# connection whose duration the script does not own -- but "connection refused"
# on a port *this script picks and leaves closed* is refused on every machine,
# instantly. Measured end to end at 0.33s. See the third check below.

check_step "Verifying Remote Compute Node Announcement (LDM-#1341)"
#
# No remote node is needed. announce_remote_targets() (ldm_core/utils.py)
# decides remoteness via DockerService.get_docker_cmd_prefix(), which consults
# only the LDM target registry -- name != "local" AND host outside
# 127.0.0.0/8 -- and never checks that the Docker context actually exists.
#
# So: register a target on TEST-NET-1 (RFC 5737, permanently unroutable),
# delete the Docker context that `target add` created, and point a project at
# it. The project is classified remote and therefore announced, while
# `docker --context` fails instantly with "context not found" rather than
# opening an SSH connection. Measured end to end at 0s.
#
# Observed to fail against the unfixed code before being committed: at
# cfcde7c9^ (the commit before #1341) announce_remote_targets does not exist
# and `ldm list` prints no such line, so this check is not vacuous.
mkdir -p "${LDM_WORKSPACE}/${ANNOUNCE_TEST_PROJ}/files"
cat > "${LDM_WORKSPACE}/${ANNOUNCE_TEST_PROJ}/meta" <<EOF
{"tag": "2026.q1.7-lts", "container_name": "${ANNOUNCE_TEST_PROJ}", "port": 8099, "db_type": "postgresql", "target": "${ANNOUNCE_TEST_NODE}"}
EOF
log_and_run "Target Add (TEST-NET-1 Remote Node)" "$LDM_CMD" -y target add "$ANNOUNCE_TEST_NODE" --host 192.0.2.10
# Plain rm first, then -f, which removes a context even while it is in use.
# Docker's own message is kept: a refusal here used to say nothing about why.
ANNOUNCE_CTX_RM=$(docker context rm "$ANNOUNCE_TEST_NODE" 2>&1) \
    || ANNOUNCE_CTX_RM=$(docker context rm -f "$ANNOUNCE_TEST_NODE" 2>&1) || true

# Refuse to continue rather than hang: with the context still present, the
# `ldm list` below would dial 192.0.2.10 over SSH and block.
if docker context ls --format '{{.Name}}' 2>/dev/null | grep -qx "$ANNOUNCE_TEST_NODE"; then
    echo "❌ ERROR: could not remove Docker context '${ANNOUNCE_TEST_NODE}'." | tee -a "$RESULTS_FILE_TMP"
    echo "   docker context rm said: ${ANNOUNCE_CTX_RM:-<nothing>}" | tee -a "$RESULTS_FILE_TMP"
    echo "   Current context: $(docker context show 2>&1)" | tee -a "$RESULTS_FILE_TMP"
    echo "   Refusing to continue: 'ldm list' would block on an SSH connect to 192.0.2.10." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi

ANNOUNCE_OUT=$("$LDM_CMD" list 2>&1 || true)
echo "$ANNOUNCE_OUT" | tee -a "$RESULTS_FILE_TMP"
if echo "$ANNOUNCE_OUT" | grep -q "a remote compute node" &&
    echo "$ANNOUNCE_OUT" | grep -q "${ANNOUNCE_TEST_PROJ} -> ${ANNOUNCE_TEST_NODE}"; then
    report_ok "✅ Remote compute node announced up front, naming project -> node (LDM-#1341)."
else
    echo "❌ ERROR: 'ldm list' did not announce the remote node before resolving it." | tee -a "$RESULTS_FILE_TMP"
    echo "   Expected a line naming '${ANNOUNCE_TEST_PROJ} -> ${ANNOUNCE_TEST_NODE}'." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi

# LDM-#1093: --json is a machine-readable contract, so the announcement is
# deliberately suppressed there. Asserted because a future edit that moves the
# announcement earlier would silently corrupt every --json consumer.
ANNOUNCE_JSON_OUT=$("$LDM_CMD" list --json 2>&1 || true)
if echo "$ANNOUNCE_JSON_OUT" | grep -q "a remote compute node"; then
    echo "❌ ERROR: the remote-node announcement leaked into 'ldm list --json'." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi
report_ok "✅ Announcement correctly suppressed under --json (LDM-#1093)."

# --- LDM-#1398 / #1345: an unreachable node gets a diagnosis, not a raw blob ---
#
# #1383 deferred this one on "needs a real remote node", and #1398 kept it
# tracked because every honest trigger had a duration the script does not own:
# a TEST-NET-1 SSH timeout is set by the host network stack, a `.invalid`
# hostname depends on the resolver, and "connection refused" was thought to
# require a host with no sshd.
#
# That last assumption was the way in. Refused-on-port-22 depends on whether the
# machine runs sshd -- but a port *this script picks and leaves closed* is
# refused on every machine, instantly, with no network dependency at all.
# Measured end to end at 0.87s on macOS/Colima.
#
# The context must EXIST and point somewhere closed. That is the difference from
# the #1341 check above, which deletes the context so `docker --context` fails
# with "context not found" before any SSH is attempted. Here SSH is genuinely
# attempted and genuinely refused, which is the only way to exercise
# diagnose_remote_context_failure() -- the thing under test IS the failure.
#
# A compose file must be present, or `compose stop` exits on "no configuration
# file provided" before it ever dials.
#
# Observed to fail against the unfixed code before being committed: at
# cfcde7c9^ diagnose_remote_context_failure does not exist, and this path printed
# `Command failed (Exit 1)` followed by the whole HTTP/SSH blob -- the
# docker.example.com placeholder and the URL-encoded label filter. So the
# assertion below is not vacuous.
echo "▶ Verifying Unreachable Node Diagnosis (LDM-#1345)..."

# LDM-#1444: this check needs an ssh client, and Alpine ships none.
#
# The whole point is that SSH is genuinely attempted and genuinely refused --
# that is the only way to exercise diagnose_remote_context_failure, because the
# thing under test IS the failure. With no `ssh` on PATH, Docker's connection
# helper fails to *invoke* it rather than failing to connect, so the stderr is
# `executable file not found` and neither the phrase table nor the
# `connect to host <h> port <p>` regex matches. LDM then falls back to its
# generic "could not be reached", which is correct behaviour for an
# unrecognised failure -- and the assertion reads it as a regression.
#
# Observed on Alpine 3.24.1 against v2.18.0-pre.11: both parsers missed at once,
# and `--user` was absent from the tip. That is the signature of a failure that
# was never an ssh failure.
#
# An ssh client is a dependency this script does not control, which is exactly
# the principle LDM-#1383 set out and this check violated -- it was verified on
# macOS only, the same single-platform blind spot that produced LDM-#1425.
if ! command -v ssh >/dev/null 2>&1; then
    report_ok "⚠️  Skipping the LDM-#1345 diagnosis check: no ssh client on PATH."
    report_ok "   Docker's connection helper cannot attempt a connection without one,"
    report_ok "   so the failure would not be an SSH failure and the assertion would"
    report_ok "   be measuring the wrong thing (LDM-#1444)."
else

SSHFAIL_PORT=$("$VENV_PYTHON" -c "
import socket
s = socket.socket()
s.bind(('127.0.0.1', 0))
print(s.getsockname()[1])
s.close()
")

mkdir -p "${LDM_WORKSPACE}/${SSHFAIL_TEST_PROJ}/files"
cat > "${LDM_WORKSPACE}/${SSHFAIL_TEST_PROJ}/meta" <<EOF
{"tag": "2026.q1.7-lts", "container_name": "${SSHFAIL_TEST_PROJ}", "port": 8098, "db_type": "postgresql", "target": "${SSHFAIL_TEST_NODE}"}
EOF
# `compose stop` needs a compose file to get as far as dialling the node.
cat > "${LDM_WORKSPACE}/${SSHFAIL_TEST_PROJ}/docker-compose.yml" <<'EOF'
services:
  placeholder:
    image: alpine
    command: sleep 1
EOF

"$LDM_CMD" -y target add "$SSHFAIL_TEST_NODE" --host 192.0.2.11 --user nobody >/dev/null 2>&1 || true
docker context rm -f "$SSHFAIL_TEST_NODE" >/dev/null 2>&1 || true
docker context create "$SSHFAIL_TEST_NODE" \
    --docker "host=ssh://nobody@127.0.0.1:${SSHFAIL_PORT}" >/dev/null 2>&1 || true

# Refuse to guess: if the port is not actually closed, the run below would
# behave differently and the assertion would be measuring nothing.
if "$VENV_PYTHON" -c "
import socket, sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(('127.0.0.1', ${SSHFAIL_PORT})) == 0 else 1)
" 2>/dev/null; then
    echo "❌ ERROR: port ${SSHFAIL_PORT} was expected to be closed but something is listening." | tee -a "$RESULTS_FILE_TMP"
    diagnose_port_holder "${SSHFAIL_PORT}"
    exit 1
fi

set +e
SSHFAIL_OUT=$("$LDM_CMD" -y stop "${LDM_WORKSPACE}/${SSHFAIL_TEST_PROJ}" 2>&1)
set -e
echo "$SSHFAIL_OUT" | tee -a "$RESULTS_FILE_TMP"

if ! echo "$SSHFAIL_OUT" | grep -q "Cannot reach compute node '${SSHFAIL_TEST_NODE}'"; then
    echo "❌ ERROR: no diagnosis naming the unreachable node (LDM-#1345)." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
if ! echo "$SSHFAIL_OUT" | grep -q "refused the connection"; then
    echo "❌ ERROR: the diagnosis did not name the cause (LDM-#1345)." | tee -a "$RESULTS_FILE_TMP"
    echo "   A diagnosis that says only 'unreachable' is the blob it replaced." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
# The whole point is that the raw blob is NOT shown at default verbosity.
if echo "$SSHFAIL_OUT" | grep -q "docker.example.com"; then
    echo "❌ ERROR: the raw HTTP/SSH blob leaked through (LDM-#1345)." | tee -a "$RESULTS_FILE_TMP"
    echo "   docker.example.com is a placeholder host that looks alarming and is" | tee -a "$RESULTS_FILE_TMP"
    echo "   not real; hiding it behind --verbose is what #1345 was for." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

docker context rm -f "$SSHFAIL_TEST_NODE" >/dev/null 2>&1 || true
"$LDM_CMD" -y target rm "$SSHFAIL_TEST_NODE" >/dev/null 2>&1 || true
remove_workspace_dir "${LDM_WORKSPACE}/${SSHFAIL_TEST_PROJ}"
report_ok "✅ Unreachable node diagnosed by name and cause, with no raw blob (LDM-#1345)."
fi
cleanup_1383_artifacts

check_step "Verifying Late Port Conflict Guidance (LDM-#1350)"
#
# The late check in ComposerStage fires when a port written into the generated
# docker-compose.yml is taken by the time compose validation runs. #1383
# assumed reproducing it meant racing the seed download that sits between the
# pre-flight check and this one. It does not: the pre-flight only covers the
# Liferay port and custom_containers, so any *other* compose-published port
# reaches the late check with no race whatsoever.
#
# Kibana is the lever -- _build_kibana_service publishes a hardcoded 5601 and
# the pre-flight never looks at it. Enabling it via meta costs nothing: the
# run dies at the port check, several stages before anything is started, so no
# Kibana container is ever created and no image is pulled.
#
# Note this cannot be done with the Liferay port instead. Under -y the
# pre-flight calls UI.die() on a taken port (handlers/base.py) and exits 1
# long before ComposerStage -- observed. The obvious "bind 8080 and run"
# approach asserts the wrong check.
#
# Observed to fail against the unfixed code: at d5749b38^ the same conflict
# prints "Please stop the service currently using port 5601" and no tip. The
# exit code was already 4 before #1350 (from #996), so the tip -- not the exit
# code -- is what makes this check non-vacuous. Both are asserted.
docker rm -f "$PORT_HOLDER" >/dev/null 2>&1 || true

# LDM-#1428: this check needs to be the ONLY thing holding the port. If
# something else already has it, our holder silently fails to start, the
# connect probe below still succeeds against the foreign listener, and the
# assertion then passes for entirely the wrong reason. Detect that up front
# and name the holder.
if "$VENV_PYTHON" -c "
import socket, sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(('127.0.0.1', ${KIBANA_HOST_PORT})) == 0 else 1)
" 2>/dev/null; then
    echo "❌ ERROR: port ${KIBANA_HOST_PORT} is already in use before the LDM-#1350 check starts." | tee -a "$RESULTS_FILE_TMP"
    echo "   This check must own the port; a foreign listener would make it pass for the wrong reason." | tee -a "$RESULTS_FILE_TMP"
    diagnose_port_holder "${KIBANA_HOST_PORT}"
    cleanup_1383_artifacts
    exit 1
fi

docker run -d --name "$PORT_HOLDER" -p "${KIBANA_HOST_PORT}:80" alpine sleep 300 >/dev/null 2>&1 || true

# `docker run -d` returns before the published port is necessarily accepting
# connections, and LDM's check_port() treats a refused connect as "free". Wait
# for the bind to actually be live rather than assuming it.
PORT_HELD=false
for _ in $(seq 1 30); do
    if "$VENV_PYTHON" -c "
import socket, sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(('127.0.0.1', ${KIBANA_HOST_PORT})) == 0 else 1)
" 2>/dev/null; then
        PORT_HELD=true
        break
    fi
    sleep 1
done

if [ "$PORT_HELD" != "true" ]; then
    echo "❌ ERROR: could not occupy port ${KIBANA_HOST_PORT}; the LDM-#1350 check cannot run." | tee -a "$RESULTS_FILE_TMP"
    echo "   Refusing to skip silently: an assertion that quietly stops running is worse than a red one." | tee -a "$RESULTS_FILE_TMP"
    # LDM-#1428: say what holds it, rather than leaving the operator to work it
    # out per-OS. Most often this is a leftover container from an interrupted
    # run, but it can equally be something unrelated to LDM entirely.
    diagnose_port_holder "${KIBANA_HOST_PORT}"
    cleanup_1383_artifacts
    exit 1
fi

mkdir -p "${LDM_WORKSPACE}/${PORTCONFLICT_PROJ}/files"
cat > "${LDM_WORKSPACE}/${PORTCONFLICT_PROJ}/meta" <<EOF
{"tag": "2026.q1.7-lts", "container_name": "${PORTCONFLICT_PROJ}", "port": 8097, "db_type": "postgresql", "search_kibana_enabled": "true"}
EOF

set +e
PORTCONFLICT_OUT=$("$LDM_CMD" -y run "${LDM_WORKSPACE}/${PORTCONFLICT_PROJ}" --no-wait 2>&1)
PORTCONFLICT_RC=$?
set -e
echo "$PORTCONFLICT_OUT" | tee -a "$RESULTS_FILE_TMP"

if [ "$PORTCONFLICT_RC" -ne 4 ]; then
    echo "❌ ERROR: late port conflict exited ${PORTCONFLICT_RC}, expected 4 (Orchestration/Deployment Error)." | tee -a "$RESULTS_FILE_TMP"
    # LDM-#1428: exit 1 here means LDM did not detect the conflict and Docker
    # hit it instead. The question that decides whether that is an LDM bug or a
    # broken fixture is "was the port actually held?" -- so answer it, in the
    # report, at the moment of failure. Without this the report says only that
    # the exit code was wrong.
    diagnose_port_holder "${KIBANA_HOST_PORT}"
    cleanup_1383_artifacts
    exit 1
fi
if ! echo "$PORTCONFLICT_OUT" | grep -q "Port conflict detected: Port ${KIBANA_HOST_PORT}"; then
    echo "❌ ERROR: no port-conflict message naming port ${KIBANA_HOST_PORT}." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi
# LDM-#1397: this deliberately uses a FIXED-port service (kibana publishes a
# literal 5601 in the compose builder), so the correct tip is *not* the
# next-free-port promise. #1350 originally emitted that promise for every
# service, which was false here -- a re-run regenerates the same literal and
# fails identically. Asserting the promise would now re-enshrine that bug.
if ! echo "$PORTCONFLICT_OUT" | grep -Eq "has a fixed port"; then
    echo "❌ ERROR: the tip did not say the port is fixed (LDM-#1397)." | tee -a "$RESULTS_FILE_TMP"
    echo "   kibana's port is a literal in the compose builder, so a re-run cannot" | tee -a "$RESULTS_FILE_TMP"
    echo "   move it. Promising a re-run would send the user round a loop that" | tee -a "$RESULTS_FILE_TMP"
    echo "   cannot terminate." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi
if echo "$PORTCONFLICT_OUT" | grep -Eq "the pre-flight check will select port [0-9]+ instead"; then
    echo "❌ ERROR: the tip promised a pre-flight re-select for a fixed-port service (LDM-#1397)." | tee -a "$RESULTS_FILE_TMP"
    cleanup_1383_artifacts
    exit 1
fi
report_ok "✅ Late port conflict exits 4 and gives honest advice for a fixed-port service (LDM-#1350/#1397)."
cleanup_1383_artifacts

# LDM-#1345 (diagnose an SSH failure instead of dumping the connect blob) is
# deliberately NOT asserted here; the deferral stays tracked in #1398, the
# successor issue opened when #1383 was closed.
#
# Unlike the two checks above, its trigger cannot be faked: the diagnosis is
# produced from real `ssh`/`docker context` stderr, so provoking it means
# actually attempting and failing a connection. Every honest trigger has a
# duration this script does not own -- a TEST-NET-1 address fails via a
# connect timeout set by the host network stack, a `.invalid` hostname depends
# on the resolver, and "connection refused" depends on whether the machine
# happens to run sshd. An assertion whose runtime is decided by the network is
# the flaky release-gate check #1383 exists to avoid.
#
# It is covered by TestRemoteContextFailureDiagnosis in
# ldm_core/tests/test_utils.py, which drives the real diagnosis function with
# captured stderr from a genuine failure, plus an integration test over the
# real CommandRunner path that was confirmed to fail against the unfixed
# wiring.

REMOTE_HOST="${LDM_TEST_REMOTE_HOST:-${LDM_REMOTE_TARGET}}"
if [ -n "$REMOTE_HOST" ]; then
    check_step "Probing Remote Compute Target ($REMOTE_HOST)"
    REMOTE_NODE_NAME="remote-${TARGET_TEST_NODE}"
    log_and_run "Target Add (Remote Host)" "$LDM_CMD" target add "$REMOTE_NODE_NAME" --host "$REMOTE_HOST"
    REMOTE_STATUS_OUT=$("$LDM_CMD" target status "$REMOTE_NODE_NAME" 2>&1 || true)
    echo "$REMOTE_STATUS_OUT" | tee -a "$RESULTS_FILE_TMP"
    if echo "$REMOTE_STATUS_OUT" | grep -q "ONLINE"; then
        report_ok "✅ Remote Target Probe verified (ONLINE)."
    else
        echo "⚠️  Remote Target Probe returned OFFLINE or unreachable for $REMOTE_HOST."
    fi
    "$LDM_CMD" target rm "$REMOTE_NODE_NAME" >/dev/null 2>&1 || true
fi
fi # LDM-#1975 end section: guardrails

# 3. Project Run
# LDM-#1302: a leftover project from a previous run sends `ldm run` down the
# `already exists -> reconfigure` path instead of a fresh provision. That path
# then reaches verify_runtime_environment()'s `docker run ... alpine` mount
# probe, which has no timeout -- so a stalled pull or wedged mount hangs
# indefinitely with nothing printed. Observed on WSL2 during v2.16.0-pre.3.
#
# The name is stable whenever LDM_TEST_PORT is exported, so this recurs on any
# machine where an earlier run died -- which happened repeatedly this cycle. A
# fresh CI runner never hits it, so the reconfigure path is effectively
# untested. Removing here makes re-runs idempotent; the suite already deletes
# this project on exit, so doing it on entry is consistent, not destructive.
if "$LDM_CMD" list 2>/dev/null | grep -q "${PROJECT_NAME}"; then
    echo "⚠  Test project '${PROJECT_NAME}' already exists (leftover from a failed run)."
    echo "   Removing it so this run provisions cleanly rather than reconfiguring."
    "$LDM_CMD" -y rm "${PROJECT_NAME}" --delete >/dev/null 2>&1 || true
    rm -rf "${LDM_WORKSPACE:?}/${PROJECT_NAME}"
    if "$LDM_CMD" list 2>/dev/null | grep -q "${PROJECT_NAME}"; then
        echo "❌ ERROR: could not remove pre-existing project '${PROJECT_NAME}'." | tee -a "$RESULTS_FILE_TMP"
        echo "   Refusing to continue: reconfiguring a stale project is the path that hangs." | tee -a "$RESULTS_FILE_TMP"
        echo "   Remove it manually with: ${LDM_CMD} -y rm ${PROJECT_NAME} --delete" | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi
    report_ok "✅ Pre-existing test project removed."
fi

echo "ℹ  Provisioning standalone test project..."
mkdir -p "$LDM_WORKSPACE/${PROJECT_NAME}/files"
cd "$LDM_WORKSPACE/${PROJECT_NAME}"
echo "{\"tag\": \"2026.q1.7-lts\", \"container_name\": \"${PROJECT_NAME}\", \"port\": ${TEST_PORT}, \"db_type\": \"postgresql\"}" > meta

progress_phase 32 "Booting the test project"
log_and_run "Running LDM Project" "$LDM_CMD" -y run . --no-wait

# Wait for Health
echo "ℹ  Waiting for Liferay health..."
if ! "$LDM_CMD" -y wait . --timeout 600; then
    echo "❌ ERROR: Liferay failed to become healthy. Dumping logs..." | tee -a "$RESULTS_FILE_TMP"
    docker logs "${PROJECT_NAME}" --tail 300
    exit 1
fi

# LDM-#2243: every named volume this project owns must carry its ownership
# labels.
#
# Docker applies volume labels at CREATION and at no other time. Declaring
# them in compose for a volume that already exists is inert -- measured:
# `docker volume inspect` still reports `map[]`. A volume created without them
# therefore never acquires them, is invisible to `ldm prune` forever, and the
# defect is permanent rather than merely untidy.
#
# Nothing in this suite had ever inspected a volume. The defect reached a
# maintainer's Docker Desktop volume list (`ldmnodedel-data`, Labels: null)
# rather than any check here, because snapshot/volumes.py created volumes by a
# second route that never passed through the composer.
#
# The volumes are DISCOVERED rather than named. Their names come from
# `sanitize_id(host_side)` of each compose mount, so a hardcoded
# `<project>-data` would silently find nothing -- and a check that asserts
# over an empty set is the failure this gate exists to catch.
#
# `role` is asserted to EQUAL what volume_role() would return, not merely to
# be present: `unknown` is the safe default, so a regression classifying every
# volume as unknown would satisfy a presence check while making `ldm prune`
# reclaim nothing.
echo ">> Verifying volume ownership labels (LDM-#2243)..."
VOL_LABELS_OK=true
VOL_LABELS_SEEN=0
for vol in $(docker volume ls --quiet --filter "name=^${PROJECT_NAME}-" 2>/dev/null); do
    VOL_LABELS_SEEN=$((VOL_LABELS_SEEN + 1))

    # Mirrors volume_role() in ldm_core/utils.py: -data before any broader
    # match, so `<project>-db-db-data` is classified data, not unknown.
    case "$vol" in
        *-data) vol_expected_role="data" ;;
        *-state) vol_expected_role="state" ;;
        *) vol_expected_role="unknown" ;;
    esac

    vol_owner=$(docker volume inspect "$vol" --format '{{index .Labels "com.liferay.ldm.project"}}' 2>/dev/null)
    vol_managed=$(docker volume inspect "$vol" --format '{{index .Labels "com.liferay.ldm.managed"}}' 2>/dev/null)
    vol_role=$(docker volume inspect "$vol" --format '{{index .Labels "com.liferay.ldm.role"}}' 2>/dev/null)

    if [ "$vol_owner" != "$PROJECT_NAME" ]; then
        echo "❌ ERROR: volume '${vol}' does not name '${PROJECT_NAME}' as its owner (LDM-#2243)." | tee -a "$RESULTS_FILE_TMP"
        echo "     com.liferay.ldm.project = '${vol_owner}'" | tee -a "$RESULTS_FILE_TMP"
        VOL_LABELS_OK=false
    fi
    if [ "$vol_managed" != "true" ]; then
        echo "❌ ERROR: volume '${vol}' is not marked LDM-managed (LDM-#2243)." | tee -a "$RESULTS_FILE_TMP"
        echo "     com.liferay.ldm.managed = '${vol_managed}'" | tee -a "$RESULTS_FILE_TMP"
        VOL_LABELS_OK=false
    fi
    if [ "$vol_role" != "$vol_expected_role" ]; then
        echo "❌ ERROR: volume '${vol}' is classified '${vol_role}', expected '${vol_expected_role}' (LDM-#2243)." | tee -a "$RESULTS_FILE_TMP"
        echo "     'unknown' is the safe default, so ldm prune would reclaim nothing." | tee -a "$RESULTS_FILE_TMP"
        VOL_LABELS_OK=false
    fi
done
if [ "$VOL_LABELS_SEEN" -eq 0 ]; then
    echo "⚠️  SKIPPED (not run): no named volumes found for '${PROJECT_NAME}', so labels were NOT evaluated. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
elif [ "$VOL_LABELS_OK" = true ]; then
    report_ok "✅ All ${VOL_LABELS_SEEN} named volume(s) carry ownership labels naming '${PROJECT_NAME}' with the right role (LDM-#2243)."
else
    exit 1
fi

# LDM-#1975 section: boundary (1 of 2) -- what the portal actually wrote, and
# whether a client extension can read it. This half needs the booted portal but
# not the client extension, so it runs before the CX is staged.
if section_enabled boundary; then
# LDM-#1944: the running portal's umask, read from the container's own /proc.
#
# Liferay runs under Tomcat, and `catalina.sh` sets `UMASK="0027"` unless the
# variable is already set:
#
#     if [ -z "$UMASK" ]; then
#         UMASK="0027"
#     fi
#     umask $UMASK
#
# 0027 is 750 on directories and 640 on files, so every config tree Liferay
# publishes under `routes/` was readable only by uid 1000 -- and a client
# extension runs as whatever uid its own image declares, so it was refused
# with `Permission denied` on the tree holding its OAuth2 credentials.
#
# Asserted against the LIVE process rather than against the compose file. A
# compose-level check proves LDM emitted a variable; it cannot prove Tomcat
# honoured it, and the `[ -z "$UMASK" ]` guard is the only reason it does.
#
# `/proc/<pid>/status` is read INSIDE the container, so this is valid on a
# macOS or Windows host too -- it reports the Linux process's umask, not
# anything about the host filesystem. That matters because the resulting FILE
# modes cannot be checked here: Docker Desktop presents bind-mounted files as
# the host user regardless of mode (LDM-#1946).
echo ">> Verifying the portal runs with a readable umask (LDM-#1944)..."
UMASK_RAW=$(docker exec "$PROJECT_NAME" sh -c '
for p in /proc/[0-9]*; do
    if grep -qa catalina "$p/cmdline" 2>/dev/null; then
        grep -i "^Umask" "$p/status" 2>/dev/null && exit 0
    fi
done
exit 1' 2>/dev/null)
UMASK_VAL=$(echo "$UMASK_RAW" | awk '{print $2}' | tr -d '[:space:]')
if [ -z "$UMASK_VAL" ]; then
    echo "❌ ERROR: could not read the portal process umask from /proc (LDM-#1944)." | tee -a "$RESULTS_FILE_TMP"
    echo "   No process matching 'catalina' was found in container '${PROJECT_NAME}'."
    echo "   This assertion must not be skipped silently -- it is the only check that"
    echo "   proves Tomcat honoured the UMASK variable rather than defaulting to 0027."
    exit 1
fi
# The resulting file mode, not the literal value: any umask that leaves OTHER
# unable to read reproduces LDM-#1944, so the assertion is on the outcome
# rather than on the one value we happen to set.
#
# Other-read specifically, NOT group-read. A client extension runs as whatever
# uid its own image declares and is not in Liferay's group, so group-read buys
# it nothing -- umask 0027 gives 640, which HAS group-read and is exactly the
# bug. A check for `& 0044` would pass against it.
UMASK_FILE_MODE=$("$VENV_PYTHON" -c "print(0o666 & ~int('${UMASK_VAL}', 8))")
if [ "$((UMASK_FILE_MODE & 0004))" -eq 0 ]; then
    echo "❌ ERROR: the portal runs with umask ${UMASK_VAL}, so files it creates are mode $(printf '%o' "$UMASK_FILE_MODE") -- unreadable to any uid but its own (LDM-#1944)." | tee -a "$RESULTS_FILE_TMP"
    echo "   A client extension runs as whatever uid its own image declares, so it"
    echo "   cannot read routes/default/<ext-id> and never receives its OAuth2"
    echo "   credentials. catalina.sh defaults UMASK to 0027; LDM must override it."
    exit 1
fi
report_ok "✅ The portal runs with umask ${UMASK_VAL}, so the config trees it publishes are readable by a client extension (LDM-#1944)."

fi # LDM-#1975 end section: boundary (1 of 2)

# LDM-#1975 section: project -- the remaining assertions against the booted
# portal. Real checks, but none of them observes a mount or a generated compose
# file, which is what a boundary slice exists to watch.
if section_enabled project; then
# LDM-#1509: the project above was seeded -- it is provisioned without
# --no-seed and the run reports "Project bootstrapped from seed". Assert LDM
# still SAYS so afterwards.
#
# It did not. The seeding stage rebound project_meta locally, the pipeline
# context kept the pre-seed dict, and three later write_meta calls dropped
# `seeded` and `seed_version` again -- so `ldm doctor` reported a genuinely
# seeded project as "Vanilla (Not Seeded)" while the same run had printed
# "saved you 14m 0s". The write to disk was always correct and was overwritten
# afterwards, which is why nothing noticed.
#
# This assertion could never pass here, and failed every run from v2.20.0-pre.1
# onward. The project a few lines above is created by hand-writing `meta`, so
# `ldm run` reports "already exists and this command will reconfigure it" and
# `is_new_project` is False. pipelines/run.py gates seeding on exactly that:
#
#     if is_new_project and manager.assets._ensure_seeded(tag, db_type, paths):
#
# so nothing ever seeds, `doctor` correctly says "Vanilla (Not Seeded)", and the
# check calls that a failure. There was no seeding activity anywhere in the logs.
#
# Making it pass here would mean a genuine first-boot seed -- a ~1GB download on
# five distros per release -- and the cheap alternative of pre-writing
# `"seeded": "true"` into the meta above proves nothing: the pipeline reads meta
# BEFORE seeding, so a flag already present survives trivially without ever
# exercising the rebind that broke.
#
# LDM-#1516 answer for this feature: config-only here, deliberately. What
# catches a regression downstream is
# ldm_core/tests/test_seeded_flag_survives_behaviour.py, which runs
# EnvironmentSetupStage against a real temp project, then writes the context
# back three times exactly as the later stages do, and asserts the flag is still
# on disk. Removing the LDM-#1509 refresh fails it.
#
# LDM-#2610 (item 6, "a first-boot seed or a recorded decision why it stays
# CI-only") re-examined this on 2026-12-07 and kept it: the reasons above still
# hold, and this note is the recorded decision. An opt-in seed check was
# considered and dropped -- a check no verification run enables proves nothing.
echo "ℹ  Seeded-flag survival (LDM-#1509) is covered by test_seeded_flag_survives_behaviour.py --"
echo "   it cannot be exercised here without a real first-boot seed download."

# Hot Deploy
progress_phase 39 "Deploy, snapshot and restore"
echo ">> Deploying Test OSGi Bundle..."
mkdir -p "delayed-deploy"
# Use a minimal OSGi bundle which the Liferay AutoDeployer natively supports
"$VENV_PYTHON" -c "
import zipfile
with zipfile.ZipFile('delayed-deploy/test-bundle.jar', 'w') as zf:
    zf.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nBundle-ManifestVersion: 2\nBundle-Name: Test Bundle\nBundle-SymbolicName: com.liferay.test.bundle\nBundle-Version: 1.0.0\n')
"

# Fix host-side directory permissions for Linux/WSL2 host access (via Docker)
mkdir -p deploy logs
echo "ℹ  Adjusting host-side permissions on deploy/logs for WSL2/Linux bind mounts..."
chmod -R 777 deploy logs 2>/dev/null || docker run --rm -v "$(pwd):/workspace" alpine chmod -R 777 /workspace/deploy /workspace/logs 2>/dev/null || true

# We test hot-deploy via the LDM deploy command
log_and_run "Deploying artifact" "$LDM_CMD" -y deploy . "delayed-deploy/test-bundle.jar"
echo ">> Waiting for auto-deploy processing (up to 10m; WSL2 filesystem sync may introduce slight delays)..."

# Verify Hot Deploy via Logs with a polling loop
HOT_DEPLOY_SUCCESS=false
for _ in {1..60}; do
    if docker logs "${PROJECT_NAME}" --tail 200 2>&1 | grep -q "STARTED com.liferay.test.bundle"; then
        report_ok "✅ Hot Deploy verified." | tee -a "$RESULTS_FILE_TMP"
        HOT_DEPLOY_SUCCESS=true
        break
    fi
    printf "." && sleep 10
done

if [ "$HOT_DEPLOY_SUCCESS" = false ]; then
    echo -e "\n❌ ERROR: Hot Deploy failed. Test Bundle did not start." | tee -a "$RESULTS_FILE_TMP"
    docker logs "${PROJECT_NAME}" --tail 100
    exit 1
fi
echo ""

# Integrity
# LDM-#1430: the snapshot is the disk-hungry phase -- a database dump plus a tar
# of every payload directory, written uncompressed-in-flight on top of two large
# images and a running stack. This is where the OrbStack run died with ENOSPC
# after passing the up-front check. Failing at a named check beats failing
# inside tar; 5 GB is the headroom the snapshot itself needs, not the run total.
if ! check_docker_disk 5 "for the snapshot" warn; then
    echo "❌ ERROR: refusing to start the snapshot without room to finish it." | tee -a "$RESULTS_FILE_TMP"
    echo "   Continuing would fail inside tar, and a snapshot that cannot write" | tee -a "$RESULTS_FILE_TMP"
    echo "   its payload is not a snapshot (see LDM-#1429)." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#1786 / LDM-#1773: seed a search property LDM never emits, plus a
# non-search canary, so the restore below can be asserted to strip the one and
# keep the other. Written BEFORE the snapshot so both travel inside it.
#
# `sidecarDebug` rather than `operationMode`, deliberately. `cmd_restore` calls
# `cmd_run(..., no_up=True)` after the strip, which runs
# `_resolve_properties_cascade`, and in SIDECAR mode LDM legitimately
# regenerates `operationMode`, `sidecarHttpPort`, `sidecarTransportTcpPort`,
# `transportTcpPort` and `sidecarNetworkHost`. Asserting on any of those would
# pass or fail according to the mode this project happens to resolve to, which
# is not the property under test. `sidecarDebug` shares the stripped prefix and
# is never regenerated, so the assertion holds in either mode.
SEARCH_STRIP_KEY="module.framework.properties.com.liferay.portal.search.elasticsearch7.configuration.ElasticsearchConfiguration.sidecarDebug"
SEARCH_STRIP_CANARY="ldm.e2e.search.canary"
{
    echo "${SEARCH_STRIP_KEY}=true"
    echo "${SEARCH_STRIP_CANARY}=kept"
} >> files/portal-ext.properties

log_and_run "Creating Snapshot" "$LDM_CMD" -y snapshot --name "Binary-Verify"
# LDM-#2667: a snapshot of a running project stops Liferay, so its OSGi state is
# not copied while Equinox is writing it, and must start it again afterwards.
if [ "$(docker inspect -f '{{.State.Running}}' "${PROJECT_NAME}" 2>/dev/null)" = "true" ]; then
    report_ok "✅ Liferay is running again after the snapshot." | tee -a "$RESULTS_FILE_TMP"
else
    echo "❌ ERROR: the snapshot left Liferay stopped (LDM-#2667)." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
LATEST_DIR=$(find snapshots -maxdepth 1 -mindepth 1 -type d -print0 | xargs -0 ls -td | head -n 1)
SHA_FILE="${LATEST_DIR}/files.tar.gz.sha256"
echo "CORRUPTED" > "$SHA_FILE"
if "$LDM_CMD" -y restore --latest 2>&1 | grep -q "Integrity check failed"; then
    report_ok "✅ Integrity check verified."
else
    echo "❌ ERROR: Integrity check failed to block corruption." && exit 1
fi
log_and_run "Bypassing Integrity" "$LDM_CMD" -y restore --latest --no-verify

# LDM-#1786: the restored portal-ext lands in BOTH ends of the cascade -- layer
# 5 where it sits, and a copy at `.liferay-docker/ldmp-portal-ext.properties` as
# layer 2. Stripping only the layer-2 copy achieves nothing, because the key
# then stops matching the baseline and is promoted to a layer-5 customisation,
# which outranks every other layer. That was the first draft's bug, so BOTH
# files are asserted here.
#
# The canary half is not decoration: a strip broad enough to take the
# publisher's own properties with it would be a worse regression than the one
# being fixed, and nothing else in this suite would notice.
echo ">> Verifying restored search settings are stripped (LDM-#1773/#1786)..."
SEARCH_STRIP_L5="files/portal-ext.properties"
SEARCH_STRIP_L2=".liferay-docker/ldmp-portal-ext.properties"
SEARCH_STRIP_FAILED=false

if [ ! -f "$SEARCH_STRIP_L2" ]; then
    echo "❌ ERROR: the restore wrote no ${SEARCH_STRIP_L2}." | tee -a "$RESULTS_FILE_TMP"
    echo "   Layer 2 of the properties cascade is missing, so nothing was stripped." | tee -a "$RESULTS_FILE_TMP"
    SEARCH_STRIP_FAILED=true
fi

for _pe in "$SEARCH_STRIP_L5" "$SEARCH_STRIP_L2"; do
    [ -f "$_pe" ] || continue
    if grep -q "$SEARCH_STRIP_KEY" "$_pe"; then
        echo "❌ ERROR: ${_pe} still carries the restored search setting." | tee -a "$RESULTS_FILE_TMP"
        echo "   A package built on a --sidecar machine would therefore start an" | tee -a "$RESULTS_FILE_TMP"
        echo "   embedded Elasticsearch alongside the shared one (LDM-#1773)." | tee -a "$RESULTS_FILE_TMP"
        SEARCH_STRIP_FAILED=true
    fi
    if ! grep -q "$SEARCH_STRIP_CANARY" "$_pe"; then
        echo "❌ ERROR: ${_pe} lost the non-search canary '${SEARCH_STRIP_CANARY}'." | tee -a "$RESULTS_FILE_TMP"
        echo "   The strip is too broad -- it is discarding the publisher's own" | tee -a "$RESULTS_FILE_TMP"
        echo "   properties, not just the search settings LDM owns." | tee -a "$RESULTS_FILE_TMP"
        SEARCH_STRIP_FAILED=true
    fi
done

if [ "$SEARCH_STRIP_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ Restored search settings stripped from both cascade layers; publisher properties kept."

progress_phase 48 "Share, config and output checks"
echo ">> Verifying Legacy Command Translation..."
if "$LDM_CMD" doctor --help >/dev/null && "$LDM_CMD" infra-setup --help >/dev/null; then
    report_ok "✅ Legacy command translation verified."
else
    echo "❌ ERROR: Legacy command translation failed." && exit 1
fi

# LDM-#2009: a tunnel to a project that is not running used to be started in
# full and then fail in the gateway's vocabulary -- "Downstream Offline: Local
# target port 8080 is not responsive" -- after a domain had been resolved, a
# binary ensured, its version checked against the gateway, a token fetched and
# a subdomain leased. The refusal is now local and arrives before any of that,
# which is also what makes it assertable here: no client, no token, no
# gateway, no network.
echo ">> Verifying Share Refuses a Stopped Project..."
SHARE_STOPPED_DIR="${LDM_WORKSPACE}/share-stopped-${TEST_PORT}"
SHARE_STOPPED_HOME="${SHARE_STOPPED_DIR}/home"
SHARE_STOPPED_PROJ="${SHARE_STOPPED_DIR}/share-stopped"
rm -rf "$SHARE_STOPPED_DIR"
mkdir -p "$SHARE_STOPPED_HOME" "$SHARE_STOPPED_PROJ"
# A container name that cannot collide with anything on the runner, so
# "unknown" here means "does not exist" rather than "someone else's".
printf '%s\n' "{\"container_name\": \"share-stopped-never-started-${TEST_PORT}\", \"project_name\": \"share-stopped\", \"host_name\": \"localhost\", \"port\": 8080, \"db_type\": \"postgresql\"}" > "${SHARE_STOPPED_PROJ}/meta"
: > "${SHARE_STOPPED_PROJ}/.liferay-docker"

SHARE_STOPPED_OUT=$(cd "$SHARE_STOPPED_PROJ" && LDM_HOME="$SHARE_STOPPED_HOME" "$LDM_CMD" \
    share start -y --no-color --subdomain e2e-stopped --domain lfr-demo.se 2>&1) && SHARE_STOPPED_RC=0 || SHARE_STOPPED_RC=$?
SHARE_STOPPED_FAILED=false

if [ "$SHARE_STOPPED_RC" -ne 3 ]; then
    echo "❌ ERROR: 'share start' against a stopped project exited ${SHARE_STOPPED_RC}, expected 3 (infrastructure)." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_STOPPED_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_STOPPED_FAILED=true
fi
if ! echo "$SHARE_STOPPED_OUT" | grep -q "is not running"; then
    echo "❌ ERROR: 'share start' against a stopped project did not say the project is not running." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_STOPPED_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_STOPPED_FAILED=true
fi
if ! echo "$SHARE_STOPPED_OUT" | grep -q "ldm start share-stopped"; then
    echo "❌ ERROR: the refusal did not name the command that fixes it." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_STOPPED_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_STOPPED_FAILED=true
fi
# The whole point of the placement: nothing was acquired on the way to the
# refusal. Both markers below are emitted only once a tunnel has actually
# been started, so neither can appear in a refusal.
#
# They are matched instead of the obvious "Downstream Offline", because the
# refusal's own wording QUOTES that phrase to explain what it is pre-empting
# -- the first version of this check matched LDM's explanation of the symptom
# and failed against correct output.
if echo "$SHARE_STOPPED_OUT" | grep -qE "Tunnel healthcheck failed|Starting lfr-tunnel in the background"; then
    echo "❌ ERROR: the refusal came after the tunnel was started instead of before it." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_STOPPED_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_STOPPED_FAILED=true
fi

if [ "$SHARE_STOPPED_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ Share refuses a stopped project locally, before any client, token or gateway work."

# LDM-#2191: '--domain default' must displace a stored custom domain.
#
# share_domain is sticky -- it lives in the project's meta AND in ~/.ldmrc --
# so `share start --subdomain X` silently reused a custom domain pinned at
# some point in the past. `--domain` could name a DIFFERENT domain but had no
# way to name the standard one, leaving the user to edit meta by hand.
#
# Assertable with no tunnel, token, gateway or DNS: resolve_share_config()
# runs BEFORE the not-running refusal, so the domain decision is made and
# announced by the time the command exits 3.
#
# --dry-run is a safety interlock, not a convenience. resolve_share_config()
# runs BEFORE the dry-run short-circuit, so the domain note asserted below is
# still printed, but no client, token or tunnel can be reached. Without it, a
# fixture that is ever mis-detected makes `share start` fall through to its
# normal path and raise a REAL tunnel -- observed while developing this check.
#
# The CONTROL run is load-bearing. Without it, a fixture whose meta were
# ignored for any other reason would satisfy the negative assertion vacuously
# -- the exact shape of a check that cannot fail.
echo ">> Verifying '--domain default' displaces a stored custom domain (LDM-#2191)..."
SHARE_DOM_DIR="${LDM_WORKSPACE}/share-domain-${TEST_PORT}"
SHARE_DOM_HOME="${SHARE_DOM_DIR}/home"
SHARE_DOM_PROJ="${SHARE_DOM_DIR}/share-dom"
rm -rf "$SHARE_DOM_DIR"
mkdir -p "$SHARE_DOM_HOME" "$SHARE_DOM_PROJ"
printf '%s\n' "{\"container_name\": \"share-dom-never-started-${TEST_PORT}\", \"project_name\": \"share-dom\", \"host_name\": \"localhost\", \"port\": 8080, \"db_type\": \"postgresql\", \"share_domain\": \"dev.example.com\"}" > "${SHARE_DOM_PROJ}/meta"
: > "${SHARE_DOM_PROJ}/.liferay-docker"
SHARE_DOM_FAILED=false

SHARE_DOM_CTL=$(cd "$SHARE_DOM_PROJ" && LDM_HOME="$SHARE_DOM_HOME" "$LDM_CMD" \
    share start -y --no-color --dry-run --subdomain e2e-ctl 2>&1) || true
if ! echo "$SHARE_DOM_CTL" | grep -qF "dev.example.com"; then
    echo "❌ ERROR: the control run did not use the stored custom domain, so the fixture proves nothing (LDM-#2191)." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_DOM_CTL" | tee -a "$RESULTS_FILE_TMP"
    SHARE_DOM_FAILED=true
fi

SHARE_DOM_DEF=$(cd "$SHARE_DOM_PROJ" && LDM_HOME="$SHARE_DOM_HOME" "$LDM_CMD" \
    share start -y --no-color --dry-run --subdomain e2e-def --domain default 2>&1) || true
# Asserted POSITIVELY, on the gateway actually chosen. A bare
# `! grep dev.example.com` passes against the unfixed code too, because an
# unrecognised sentinel is taken as a literal vanity domain -- the resolved
# host becomes `e2e-def.default`, which also fails to contain the stored
# domain. Measured: the negative-only form passed a neuter probe against
# share.py from 10bc5a65~1, i.e. it was a check that could not fail.
if ! echo "$SHARE_DOM_DEF" | grep -qF "e2e-def.lfr-demo.online"; then
    echo "❌ ERROR: '--domain default' did not resolve to the standard gateway (LDM-#2191)." | tee -a "$RESULTS_FILE_TMP"
    echo "     Expected the public URL to name 'e2e-def.lfr-demo.online', the first" | tee -a "$RESULTS_FILE_TMP"
    echo "     of the known base domains. An unfixed build treats 'default' as a" | tee -a "$RESULTS_FILE_TMP"
    echo "     vanity domain and resolves 'e2e-def.default' instead." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_DOM_DEF" | tee -a "$RESULTS_FILE_TMP"
    SHARE_DOM_FAILED=true
fi
if echo "$SHARE_DOM_DEF" | grep -qF "dev.example.com"; then
    echo "❌ ERROR: '--domain default' still used the stored custom domain 'dev.example.com' (LDM-#2191)." | tee -a "$RESULTS_FILE_TMP"
    echo "     The domain is sticky in the project meta and in ~/.ldmrc, and before" | tee -a "$RESULTS_FILE_TMP"
    echo "     this there was no way to ask for the standard gateway short of" | tee -a "$RESULTS_FILE_TMP"
    echo "     editing one of them by hand." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_DOM_DEF" | tee -a "$RESULTS_FILE_TMP"
    SHARE_DOM_FAILED=true
fi

rm -rf "$SHARE_DOM_DIR"
if [ "$SHARE_DOM_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ '--domain default' displaces a stored custom domain; without it the stored one is still used (LDM-#2191)."

echo ">> Verifying Share Command Layout..."
if "$LDM_CMD" share --help >/dev/null && \
   "$LDM_CMD" share start --help >/dev/null && \
   "$LDM_CMD" share status --help >/dev/null && \
   "$LDM_CMD" share stop --help >/dev/null; then
    report_ok "✅ Share command layout verified."
else
    echo "❌ ERROR: Share command layout verification failed." && exit 1
fi

# LDM-#2008: the block above proves only that four subcommands parse. Every
# decision the reported failure turned on -- which subdomain, which base
# domain, which public URL, which gateway -- is taken before the client is
# invoked, and `--dry-run` reaches all of it with no binary, no token, no
# gateway and no DNS.
#
# Deliberately NOT a live tunnel. That would import five dependencies this
# script cannot control (the gateway, DNS, a token, a leasable subdomain and a
# client version the gateway may refuse), and a release verification that can
# go red for reasons unrelated to the release is worse than no check. Gating
# such a test on `lfr-tunnel` being on PATH would be worse still: it would
# skip on every CI runner, for ever, and report green.
echo ">> Verifying Share Dry-Run Resolution..."
SHARE_DRYRUN_DIR="${LDM_WORKSPACE}/share-dryrun-${TEST_PORT}"
SHARE_DRYRUN_HOME="${SHARE_DRYRUN_DIR}/home"
SHARE_DRYRUN_PROJ="${SHARE_DRYRUN_DIR}/share-dryrun"
rm -rf "$SHARE_DRYRUN_DIR"
mkdir -p "$SHARE_DRYRUN_HOME" "$SHARE_DRYRUN_PROJ"
printf '%s\n' '{"container_name": "share-dryrun", "project_name": "share-dryrun", "host_name": "localhost", "port": 8080, "db_type": "postgresql"}' > "${SHARE_DRYRUN_PROJ}/meta"
: > "${SHARE_DRYRUN_PROJ}/.liferay-docker"

SHARE_DRYRUN_FAILED=false

share_dry_run() {
    (cd "$SHARE_DRYRUN_PROJ" && LDM_HOME="$SHARE_DRYRUN_HOME" "$LDM_CMD" \
        share start --dry-run -y --no-color "$@" 2>&1)
}

share_dryrun_fail() {
    echo "❌ ERROR: $1" | tee -a "$RESULTS_FILE_TMP"
    echo "$2" | tee -a "$RESULTS_FILE_TMP"
    SHARE_DRYRUN_FAILED=true
}

# 1. A bare base domain: the two values combine exactly as supplied.
SHARE_OUT=$(share_dry_run --subdomain peters --domain lfr-demo.se) || true
if ! echo "$SHARE_OUT" | grep -q "https://peters.lfr-demo.se"; then
    share_dryrun_fail "'share start --subdomain peters --domain lfr-demo.se' did not resolve to https://peters.lfr-demo.se." "$SHARE_OUT"
fi

# 2. A host ON a known base domain. This is what a user pastes, and it used to
#    be classified as a vanity domain -- doubling the label into
#    peters.peters.lfr-demo.se and printing portal-registration advice that
#    does not apply to a subdomain the gateway leases.
SHARE_OUT=$(share_dry_run --domain peters.lfr-demo.se) || true
if ! echo "$SHARE_OUT" | grep -q "https://peters.lfr-demo.se"; then
    share_dryrun_fail "'--domain peters.lfr-demo.se' did not resolve to https://peters.lfr-demo.se." "$SHARE_OUT"
fi
if echo "$SHARE_OUT" | grep -q "Custom domains must be registered"; then
    share_dryrun_fail "a host on a known tunnel base domain was reported as a custom vanity domain." "$SHARE_OUT"
fi

# 2b. The same host WITH the matching --subdomain. Two things at once: the
#     pair agrees so it must not be refused as a conflict, and this is the
#     shape in which the doubled label is actually observable -- without
#     --subdomain the fallback supplies the project name and the symptom
#     reads as share-dryrun.peters.lfr-demo.se instead, which the assertion
#     below would miss.
SHARE_OUT=$(share_dry_run --subdomain peters --domain peters.lfr-demo.se) && SHARE_RC=0 || SHARE_RC=$?
if [ "$SHARE_RC" -ne 0 ]; then
    share_dryrun_fail "a --subdomain matching the share domain's own subdomain was refused as a conflict." "$SHARE_OUT"
fi
if echo "$SHARE_OUT" | grep -q "peters\.peters"; then
    share_dryrun_fail "'--domain peters.lfr-demo.se' doubled the subdomain label (LDM-#2008)." "$SHARE_OUT"
fi

# 3. The same value in the form it is actually handed over in.
SHARE_OUT=$(share_dry_run --url https://peters.lfr-demo.se/) || true
if ! echo "$SHARE_OUT" | grep -q "https://peters.lfr-demo.se"; then
    share_dryrun_fail "'--url https://peters.lfr-demo.se/' did not resolve to https://peters.lfr-demo.se." "$SHARE_OUT"
fi

# 4. A genuine vanity domain must still be called one (LDM-#1038).
SHARE_OUT=$(share_dry_run --subdomain peters --domain dev.example.invalid) || true
if ! echo "$SHARE_OUT" | grep -q "Custom domains must be registered"; then
    share_dryrun_fail "a custom vanity domain no longer warns about portal registration (LDM-#1038)." "$SHARE_OUT"
fi

# 5. Two subdomains that disagree are refused, not silently resolved: picking
#    one is how a tunnel comes up on an address nobody asked for.
SHARE_OUT=$(share_dry_run --subdomain other --domain peters.lfr-demo.se) && SHARE_RC=0 || SHARE_RC=$?
if [ "$SHARE_RC" -eq 0 ]; then
    share_dryrun_fail "a conflicting --subdomain and share domain exited 0 instead of refusing." "$SHARE_OUT"
fi
if ! echo "$SHARE_OUT" | grep -q "Conflicting subdomains"; then
    share_dryrun_fail "a conflicting --subdomain and share domain did not say so." "$SHARE_OUT"
fi

# 6. A dry run resolves; it must not write. This wrote share_domain into the
#    project meta, which made --dry-run a way to pin a project's domain.
if grep -q "share_domain" "${SHARE_DRYRUN_PROJ}/meta"; then
    share_dryrun_fail "'share start --dry-run' wrote share_domain into the project meta." "$(cat "${SHARE_DRYRUN_PROJ}/meta")"
fi

# 7. LDM-#2015: a dry run must not reach the gateway either. The advertised
#    domain list is fetched and cached only on a real run, so a cache file
#    under this isolated home would mean --dry-run had gone to the network.
if ls "${SHARE_DRYRUN_HOME}/.ldm/cache/"supported-domains-*.json >/dev/null 2>&1; then
    share_dryrun_fail "'share start --dry-run' fetched the gateway domain list (LDM-#2015)." "$(ls -1 "${SHARE_DRYRUN_HOME}/.ldm/cache/" 2>&1)"
fi

# 8. LDM-#2019: the address is not enough -- say where each half came from.
#    Printing only what it resolved to leaves "why that one?" to a code read,
#    which is what the original report cost.
SHARE_OUT=$(share_dry_run --subdomain peters --domain lfr-demo.se) || true
if ! echo "$SHARE_OUT" | grep -q "subdomain 'peters' from the command line"; then
    share_dryrun_fail "the resolved subdomain's source was not named (LDM-#2019)." "$SHARE_OUT"
fi
if ! echo "$SHARE_OUT" | grep -q "domain 'lfr-demo.se' from --domain"; then
    share_dryrun_fail "the resolved domain's source was not named (LDM-#2019)." "$SHARE_OUT"
fi

# 8b. LDM-#2397/#2398: a known project shares ITS port, named explicitly --
#     left to the client, discovery can publish another project on 8080 --
#     and the client keeps the public Host header, without which Liferay
#     redirects sign-in to https://127.0.0.1/. -v for the composed command.
#     A Liferay Cloud LCP.json naming another port sits in the project: its
#     ports are objects and container-side, and LDM used to pass them as
#     `{'port': 9999, ...}` ahead of the project's own port (LDM-#2397).
mkdir -p "${SHARE_DRYRUN_PROJ}/liferay"
printf '%s\n' '{"id": "liferay", "ports": [{"port": 9999, "external": false}]}' > "${SHARE_DRYRUN_PROJ}/liferay/LCP.json"
SHARE_OUT=$(share_dry_run -v --subdomain peters) || true
if ! echo "$SHARE_OUT" | grep -qF -- "lfr-tunnel -background -preserve-host -ports 8080 -subdomain peters"; then
    share_dryrun_fail "a known project's tunnel did not pass -preserve-host and the project's own -ports (LDM-#2397, #2398)." "$SHARE_OUT"
fi
if ! echo "$SHARE_OUT" | grep -qF "local port 8080 from project 'share-dryrun'"; then
    share_dryrun_fail "'share start' did not say which port it shares (LDM-#2397)." "$SHARE_OUT"
fi

# 9. The reported case, end to end: a domain nobody typed on the command
#    line, arriving from a machine-wide pin. A SEPARATE home, so the stored
#    value cannot leak into the checks above.
SHARE_PIN_HOME="${SHARE_DRYRUN_DIR}/pinned-home"
rm -rf "$SHARE_PIN_HOME"
mkdir -p "$SHARE_PIN_HOME"
printf '%s' '{"share_domain": "dev.example.invalid"}' > "${SHARE_PIN_HOME}/.ldmrc"
SHARE_OUT=$( (cd "$SHARE_DRYRUN_PROJ" && LDM_HOME="$SHARE_PIN_HOME" "$LDM_CMD" \
    share start --dry-run -y --no-color --subdomain peters 2>&1) ) || true
if ! echo "$SHARE_OUT" | grep -q "domain 'dev.example.invalid' from ~/.ldmrc"; then
    share_dryrun_fail "a domain taken from ~/.ldmrc did not say so -- the exact confusion LDM-#2019 exists to remove." "$SHARE_OUT"
fi

if [ "$SHARE_DRYRUN_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ Share dry-run resolution verified (base domain, host-on-base, --url, vanity domain, conflict refusal, no meta write, no gateway fetch, address provenance)."

# LDM-#2015: the section above proves a dry run does NOT fetch. This one
# proves the fetched list is actually consumed -- that a domain LDM was never
# compiled with is learned from the gateway and classified as a base domain.
#
# The cache is seeded by hand rather than by reaching the network, so the
# check is deterministic and runs offline. The cache key is a sha256 of the
# gateway URL, mirroring _supported_domains_cache_path().
echo ">> Verifying Gateway-Advertised Domains..."
GW_DIR="${LDM_WORKSPACE}/share-gateway-${TEST_PORT}"
GW_HOME="${GW_DIR}/home"
GW_PROJ="${GW_DIR}/share-gateway"
rm -rf "$GW_DIR"
mkdir -p "${GW_HOME}/.ldm/cache" "$GW_PROJ"
printf '%s\n' '{"container_name": "share-gateway", "project_name": "share-gateway", "host_name": "localhost", "port": 8080, "db_type": "postgresql"}' > "${GW_PROJ}/meta"
: > "${GW_PROJ}/.liferay-docker"

GW_FAILED=false
GW_URL="https://tunnel.lfr-demo.online"
GW_KEY=$(python3 -c "import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:16])" "$GW_URL")
GW_CACHE="${GW_HOME}/.ldm/cache/supported-domains-${GW_KEY}.json"

gw_share() {
    (cd "$GW_PROJ" && LDM_HOME="$GW_HOME" "$LDM_CMD" \
        share start --dry-run -y --no-color --domain peters.lfr-demo.dev 2>&1)
}

# Negative control FIRST, with no cache present. Without it this section
# could pass for the wrong reason -- if the assertion below never read the
# cache at all, it would still need lfr-demo.dev to be unknown beforehand to
# prove anything.
GW_BEFORE=$(gw_share) || true
if ! echo "$GW_BEFORE" | grep -q "Custom domains must be registered"; then
    echo "❌ ERROR: control failed -- 'lfr-demo.dev' was already known before the cache was seeded, so the check below proves nothing." | tee -a "$RESULTS_FILE_TMP"
    echo "$GW_BEFORE" | tee -a "$RESULTS_FILE_TMP"
    GW_FAILED=true
fi

# Deliberately OMITS lfr-demo.se, which IS in the built-in seed. If the
# advertised list replaced the seed rather than extending it, the seed-
# survival assertion below would then fail -- with lfr-demo.se present here
# it could not fail however the merge was implemented.
printf '%s' '["lfr-demo.online", "lfr-demo.dev"]' > "$GW_CACHE"

GW_AFTER=$(gw_share) || true
if ! echo "$GW_AFTER" | grep -q "https://peters.lfr-demo.dev"; then
    echo "❌ ERROR: an advertised domain was not used to classify a host on it (LDM-#2015)." | tee -a "$RESULTS_FILE_TMP"
    echo "$GW_AFTER" | tee -a "$RESULTS_FILE_TMP"
    GW_FAILED=true
fi
if echo "$GW_AFTER" | grep -q "Custom domains must be registered"; then
    echo "❌ ERROR: a gateway-advertised domain was still reported as a custom vanity domain (LDM-#2015)." | tee -a "$RESULTS_FILE_TMP"
    echo "$GW_AFTER" | tee -a "$RESULTS_FILE_TMP"
    GW_FAILED=true
fi
# The seed must survive: the advertised list extends it, never replaces it.
# Substituting would flip the default gateway, since the live gateways
# advertise the seed pair in the opposite order.
GW_SEED_OUT=$( (cd "$GW_PROJ" && LDM_HOME="$GW_HOME" "$LDM_CMD" share start --dry-run -y --no-color --domain peters.lfr-demo.se 2>&1) ) || true
if ! echo "$GW_SEED_OUT" | grep -q "https://peters.lfr-demo.se"; then
    echo "❌ ERROR: a seed domain stopped resolving once the gateway list was cached (LDM-#2015)." | tee -a "$RESULTS_FILE_TMP"
    echo "$GW_SEED_OUT" | tee -a "$RESULTS_FILE_TMP"
    GW_FAILED=true
fi

if [ "$GW_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ Gateway-advertised domains are consumed, extend the seed, and do not displace it."

# LDM-#2015: a live, unauthenticated contract check. NON-FATAL by design.
# LDM depends on this field, so its disappearance is worth knowing at once --
# but LDM falls back to its seed and keeps working, so it is not a reason to
# block a release. A gateway outage during release verification must not.
echo ">> Checking the gateway still advertises supported_domains (non-fatal)..."
GW_LIVE=$(python3 - <<'PYGW' 2>/dev/null || true
import json, urllib.request
try:
    with urllib.request.urlopen(
        "https://tunnel.lfr-demo.online/api/version", timeout=10
    ) as r:
        d = json.loads(r.read().decode())
    v = d.get("supported_domains")
    print(",".join(v) if isinstance(v, list) and v else "MISSING")
except Exception:
    print("UNREACHABLE")
PYGW
)
if [ "$GW_LIVE" = "UNREACHABLE" ] || [ -z "$GW_LIVE" ]; then
    echo "⚠️  Could not reach the gateway; supported_domains contract not checked."
elif [ "$GW_LIVE" = "MISSING" ]; then
    echo "⚠️  WARNING: the gateway no longer advertises 'supported_domains' (LDM-#2015)." | tee -a "$RESULTS_FILE_TMP"
    echo "   LDM falls back to its built-in seed, so nothing is broken -- but the" | tee -a "$RESULTS_FILE_TMP"
    echo "   list is correct by luck again. Check lfr-tunnel before relying on it." | tee -a "$RESULTS_FILE_TMP"
else
    report_ok "✅ Gateway still advertises supported_domains: ${GW_LIVE}"
fi

# LDM-#2010: `ldm start --share --share-subdomain peters` was "unrecognized
# arguments" -- the flags existed on `run` only, and `run` RECONFIGURES, which
# is what someone sharing an already-configured project does not want.
#
# Both checks below are free: the first reads --help, the second exercises a
# refusal that happens before any project is touched.
echo ">> Verifying Share Flags on 'ldm start'..."
SHARE_START_FAILED=false

SHARE_START_HELP=$("$LDM_CMD" start --help 2>&1)
for _flag in --share --share-subdomain --share-domain --share-url --share-provider; do
    if ! echo "$SHARE_START_HELP" | grep -q -- "$_flag"; then
        echo "❌ ERROR: 'ldm start --help' does not offer ${_flag} (LDM-#2010)." | tee -a "$RESULTS_FILE_TMP"
        SHARE_START_FAILED=true
    fi
done

# A tunnel leases one subdomain and forwards to one target, so this
# combination is refused -- up front, before any project is started.
SHARE_ALL_OUT=$("$LDM_CMD" start --all --share --share-subdomain e2e-all -y --no-color 2>&1) && SHARE_ALL_RC=0 || SHARE_ALL_RC=$?
if [ "$SHARE_ALL_RC" -eq 0 ]; then
    echo "❌ ERROR: 'ldm start --all --share' exited 0 instead of refusing." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_ALL_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_START_FAILED=true
fi
if ! echo "$SHARE_ALL_OUT" | grep -q -- "--share cannot be combined with --all"; then
    echo "❌ ERROR: 'ldm start --all --share' did not explain why it refused." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_ALL_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_START_FAILED=true
fi
# argparse rejects an unknown option with this exact wording, which is what
# the flags not being declared looked like. Asserted explicitly so a
# regression reads as itself rather than as one of the checks above.
if echo "$SHARE_ALL_OUT" | grep -q "unrecognized arguments"; then
    echo "❌ ERROR: 'ldm start' still does not declare the share flags (LDM-#2010)." | tee -a "$RESULTS_FILE_TMP"
    echo "$SHARE_ALL_OUT" | tee -a "$RESULTS_FILE_TMP"
    SHARE_START_FAILED=true
fi

if [ "$SHARE_START_FAILED" = true ]; then
    exit 1
fi
report_ok "✅ 'ldm start' accepts the share flags and refuses --share with --all."

# UX & Scaling
echo ">> Verifying Cascading Defaults..."
"$LDM_CMD" config defaults test_key test_value >/dev/null
if "$LDM_CMD" config defaults | grep -q "test_key.*test_value.*User"; then
    report_ok "✅ Set User Default verified."
else
    echo "❌ ERROR: Set User Default failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
"$LDM_CMD" config defaults --remove test_key >/dev/null
if ! "$LDM_CMD" config defaults | grep -q "test_key.*test_value.*User"; then
    report_ok "✅ Remove User Default verified."
else
    echo "❌ ERROR: Remove User Default failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

echo ">> Verifying Env Sync..."
"$LDM_CMD" config env . TEST_SECRET=supersecret123 >/dev/null
if grep -q "TEST_SECRET=supersecret123" docker-compose.yml; then echo "✅ Env Sync verified."; else echo "❌ ERROR: Env Sync validation failed." && exit 1; fi

echo ">> Verifying Redaction..."
if "$LDM_CMD" status REDACT_SECRET=hidden 2>&1 | grep -q "REDACT_SECRET=\[REDACTED\]"; then echo "✅ Redaction verified."; else echo "❌ ERROR: Redaction validation failed." && exit 1; fi

echo ">> Verifying Scaling..."
log_and_run "Scaling Liferay" "$LDM_CMD" -y scale . liferay=3 --no-run
if grep -Eq "scale_liferay.*3" meta; then echo "✅ Scaling verified."; else echo "❌ ERROR: Scaling validation failed." && exit 1; fi

# Scale is 3, so --instance 4 should be invalid, and --instance 2 should look for the container
if "$LDM_CMD" logs . --instance 4 2>&1 | grep -q "Invalid instance index 4" && \
   "$LDM_CMD" logs . --instance 2 2>&1 | grep -q "Container '${PROJECT_NAME}-liferay-2' not found"; then
    report_ok "✅ logs --instance routing verified."
else
    echo "❌ ERROR: logs --instance routing validation failed." && exit 1
fi

echo ">> Verifying Trace Log and Logs Export..."
if [ -f "$HOME/.ldm/last-command.log" ]; then
    report_ok "✅ Trace Log (last-command.log) verified."
else
    echo "❌ ERROR: Trace Log file missing." && exit 1
fi

log_and_run "Scaling Liferay back to 1 for logs export check" "$LDM_CMD" -y scale . liferay=1 --no-run
log_and_run "Starting project for logs export check" "$LDM_CMD" -y run . --no-wait
log_and_run "Exporting project logs" "$LDM_CMD" logs . --export
EXPORT_FILE=""
for f in *.log; do
    if [ -f "$f" ]; then
        EXPORT_FILE="$f"
        break
    fi
done
if [ -n "$EXPORT_FILE" ]; then
    report_ok "✅ Logs Export verified ($EXPORT_FILE)."
    rm "$EXPORT_FILE"
else
    echo "❌ ERROR: Logs Export file not generated." && exit 1
fi

echo ">> Verifying ldm start UX fast-fail..."
START_FAIL_OUT=$("$LDM_CMD" start fake-non-existent-project 2>&1 || true)
if echo "$START_FAIL_OUT" | grep -q "Project not found or not initialized"; then
    report_ok "✅ ldm start fast-fail verified."
else
    echo "❌ ERROR: ldm start fast-fail message not found. Output was: $START_FAIL_OUT" && exit 1
fi

echo ">> Verifying ldm run reconfigure UX message..."
RUN_RECONFIG_OUT=$("$LDM_CMD" -y run . --no-wait --info 2>&1 || true)
if echo "$RUN_RECONFIG_OUT" | grep -q "already exists and this command will reconfigure it"; then
    report_ok "✅ ldm run reconfigure UX message verified."
else
    echo "❌ ERROR: ldm run reconfigure message not found. Output was: $RUN_RECONFIG_OUT" && exit 1
fi

echo ">> Verifying Safe SELECT SQL Query..."
DB_QUERY_OUT=$("$LDM_CMD" db query . -s "SELECT 1 as test_val;" --allow-db-query 2>&1 || true)
if echo "$DB_QUERY_OUT" | grep -q "test_val"; then
    report_ok "✅ Safe SELECT SQL Query verified."
else
    echo "❌ ERROR: Safe SELECT SQL Query failed. Output was: $DB_QUERY_OUT" && exit 1
fi

echo ">> Verifying Properties Override Cascade & Reset..."
log_and_run "Stopping project to release file locks" "$LDM_CMD" -y stop .
mkdir -p "$LDM_WORKSPACE/common"
echo "test.override.prop=456" > "$LDM_WORKSPACE/common/portal-ext.properties"
echo "test.override.prop=123 # !important" >> files/portal-ext.properties
log_and_run "Rebuilding properties" "$LDM_CMD" config rebuild-properties .
# LDM-#1860: fixed-string, like the reset assertion below. The dots in a
# properties key are regex wildcards to plain grep.
if grep -qF "test.override.prop=123" files/portal-ext.properties; then
    report_ok "✅ Properties Override Cascade verified (rebuild)."
else
    echo "❌ ERROR: Properties Override Cascade rebuild failed." && exit 1
fi

log_and_run "Resetting properties" "$LDM_CMD" config reset-properties .
# LDM-#1858: both greps are FIXED-STRING and carry the full key. The negative
# used to be a bare `grep -q "123"`, which matches anywhere in the file -- and
# the generated properties carry
#   jdbc.default.url=jdbc:postgresql://<project>-db:5432/lportal
# where the project is `ldm-smoke-test-<TEST_PORT>`. Any port containing the
# digits 123 (61233, 12345, 41230 ...) therefore failed a passing reset. It cost
# a macOS verification run on v2.24.0-pre.2 at port 61233, and was invisible
# whenever the random port happened not to contain them.
if grep -qF "test.override.prop=456" files/portal-ext.properties \
    && ! grep -qF "test.override.prop=123" files/portal-ext.properties; then
    report_ok "✅ Properties Override Reset verified."
else
    echo "❌ ERROR: Properties Override Reset failed." && exit 1
fi

# Clean up temporary test files
rm -rf "$LDM_WORKSPACE/common"

echo ">> Verifying --json Output Schemas (#1091 / #1115)..."
# NB stderr is deliberately NOT merged into these captures: `2>&1` would fold any
# warning into the payload and make json.loads() fail, reporting a schema break
# that never happened.
LIST_JSON_OUT=$("$LDM_CMD" list --json 2>/dev/null || true)
if "$VENV_PYTHON" -c "
import json, sys
data = json.loads(sys.stdin.read())
assert isinstance(data, list), 'list --json must return array'
# Must NOT be vacuous: a project exists at this point in the run, so an empty
# array means the contract is broken, not that there is nothing to check.
assert data, 'list --json returned an empty array; expected the test project'
for item in data:
    for key in ('http_ready', 'http_status', 'db_unhealthy'):
        assert key in item, f'{key} missing from list --json entry {item.get(\"project\")!r}'
" <<< "$LIST_JSON_OUT"; then
    report_ok "✅ ldm list --json schema verified."
else
    echo "❌ ERROR: ldm list --json schema verification failed. Output: $LIST_JSON_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# `status --json` is shaped differently from `list --json` (see
# ldm_core/diagnostics/info.py: run_status vs run_list). It returns an object
# with `infrastructure` and `projects`, and the health keys live on each entry
# in `projects` -- not at the top level. It also does NOT emit `db_unhealthy`,
# which is a `list`-only field.
STATUS_JSON_OUT=$("$LDM_CMD" status . --json 2>/dev/null || true)
if "$VENV_PYTHON" -c "
import json, sys
data = json.loads(sys.stdin.read())
assert isinstance(data, dict), 'status --json must return an object'
assert 'projects' in data, 'projects missing from status --json'
projects = data['projects']
assert isinstance(projects, list), 'status --json projects must be an array'
assert projects, 'status --json returned no projects; expected the test project'
for item in projects:
    for key in ('http_ready', 'http_status'):
        assert key in item, f'{key} missing from status --json project {item.get(\"project\")!r}'
" <<< "$STATUS_JSON_OUT"; then
    report_ok "✅ ldm status --json schema verified."
else
    echo "❌ ERROR: ldm status --json schema verification failed. Output: $STATUS_JSON_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2525: `info --json` is one object about THIS project, with the
# documented keys (docs/reference/json_output.md) and no credentials.
INFO_JSON_OUT=$("$LDM_CMD" info . --json </dev/null 2>/dev/null || true)
if "$VENV_PYTHON" -c "
import json, os, sys
data = json.loads(sys.stdin.read())
assert isinstance(data, dict), 'info --json must return an object'
assert data.get('schema_version') == 1, f'schema_version is {data.get(\"schema_version\")!r}'
for key in ('project', 'path', 'id', 'target', 'status', 'running', 'host_name',
            'port', 'ssl', 'url', 'container', 'share', 'extensions'):
    assert key in data, f'{key} missing from info --json'
assert os.path.realpath(data['path']) == os.path.realpath(sys.argv[1]), f'info --json path is {data[\"path\"]!r}'
assert isinstance(data['running'], bool), 'running must be a boolean'
assert isinstance(data['extensions'], list), 'extensions must be an array'
assert 'credentials' not in data, 'info --json must not carry credentials'
" "$PWD" <<< "$INFO_JSON_OUT"; then
    report_ok "✅ ldm info --json schema verified (LDM-#2525)."
else
    echo "❌ ERROR: ldm info --json schema verification failed. Output: $INFO_JSON_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2780/#2779: `info --json --meta` passes the project's meta through,
# filtered. This project was started by this run, so it must carry its last
# start, with a timezone-aware timestamp, and none of the secrets the filter
# exists to drop.
#
# Not its creation record: the suite writes this project's meta by hand
# (see "Provisioning standalone test project"), so LDM never created it and
# rightly stamps no created_* fields. LDM-#2778 is asserted on a project LDM
# does create, in verify_teardown_spares_prefixed_project.
INFO_META_OUT=$("$LDM_CMD" info . --json --meta </dev/null 2>/dev/null || true)
if "$VENV_PYTHON" -c "
import json, sys
from datetime import datetime
data = json.loads(sys.stdin.read())
meta = data.get('meta')
assert isinstance(meta, dict), 'info --json --meta has no meta object'
for key in ('last_started_at', 'last_started_by'):
    assert meta.get(key), f'{key} missing from --meta'
assert datetime.fromisoformat(meta['last_started_at']).tzinfo is not None, 'last_started_at has no timezone'
for key in ('credentials', 'custom_env', 'last_run'):
    assert key not in meta, f'{key} must not be in --meta'
for key in meta:
    low = key.lower()
    assert not any(w in low for w in ('password', 'secret', 'token')), f'{key} leaked into --meta'
assert 'meta' not in json.loads(sys.argv[1]), 'plain --json must not carry meta'
" "$INFO_JSON_OUT" <<< "$INFO_META_OUT"; then
    report_ok "✅ ldm info --json --meta carries the last-start record, and no secrets (LDM-#2780/#2779)."
else
    echo "❌ ERROR: ldm info --json --meta verification failed. Output: $INFO_META_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2525: `doctor --json` run where no project is in scope, with stdin
# closed -- as a CI job runs it. It must not stop at the project picker
# (v2.27.0-pre.2 printed 'Aborted.', exited 130 and emitted no JSON), and its
# exit code must agree with its own status: 1 only when a check failed.
DOCTOR_JSON_DIR=$(mktemp -d)
set +e
DOCTOR_JSON_OUT=$(cd "$DOCTOR_JSON_DIR" && "$LDM_CMD" doctor --json </dev/null 2>/dev/null)
DOCTOR_JSON_EXIT=$?
set -e
rm -rf "$DOCTOR_JSON_DIR"
if "$VENV_PYTHON" -c "
import json, sys
data = json.loads(sys.stdin.read())
assert isinstance(data, dict), 'doctor --json must return an object'
assert data.get('schema_version') == 1, f'schema_version is {data.get(\"schema_version\")!r}'
assert data['status'] in ('pass', 'warn', 'fail'), f'status is {data[\"status\"]!r}'
checks = data['checks']
assert checks, 'doctor --json listed no checks'
assert data['summary']['total'] == len(checks), 'summary total does not match checks'
for c in checks:
    for key in ('name', 'subsystem', 'status', 'detail'):
        assert key in c, f'{key} missing from check {c.get(\"name\")!r}'
want = 1 if data['status'] == 'fail' else 0
assert int(sys.argv[1]) == want, f'exit {sys.argv[1]} with status {data[\"status\"]!r}; expected {want}'
" "$DOCTOR_JSON_EXIT" <<< "$DOCTOR_JSON_OUT"; then
    report_ok "✅ ldm doctor --json schema and exit code verified, no prompt with stdin closed (LDM-#2525)."
else
    echo "❌ ERROR: ldm doctor --json verification failed (exit $DOCTOR_JSON_EXIT). Output: $DOCTOR_JSON_OUT" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

echo ">> Verifying Idempotent Exit Code 5 (#1094)..."
# Exit 5 is only returned in non-interactive mode (ldm_core/pipelines/run.py:371);
# interactively LDM prompts instead, so `-y` is required.
#
# The project is STOPPED at this point -- "Stopping project to release file
# locks" above shuts it down and nothing restarts it. So the first `up`
# legitimately starts it and returns 0; the idempotent contract only applies to
# a second invocation, when the project is genuinely already running. Asserting
# 5 on the first call fails on every platform, and tolerating "5 or 0" instead
# would verify nothing at all, since 0 is the only value the first call can
# return.
log_and_run "Starting project for idempotency check" "$LDM_CMD" -y up .
set +e
"$LDM_CMD" -y up . >/dev/null 2>&1
UP_EXIT_CODE=$?
set -e
if [ "$UP_EXIT_CODE" -eq 5 ]; then
    report_ok "✅ Idempotent Exit Code 5 verified."
else
    echo "❌ ERROR: expected exit code 5 (Idempotent No-Op) from 'ldm -y up' on an already-running project, got $UP_EXIT_CODE." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

echo ">> Verifying the reported access URL is the one that serves (LDM-#1574)..."
# LDM-#1574: three code paths disagreed about a project's access URL, so
# quickstart printed one that was dead. resolve_access_url()
# (handlers/composer.py) is now the single resolver, and `status --json`
# reports what it returns (diagnostics/info.py:780).
#
# Placement is load-bearing. `"url": url if project_running else None`, so the
# same assertion against a STOPPED project reads None and proves nothing --
# which is exactly how the exit-5 assertion above was wrong for two burned
# tags. The idempotency check immediately above leaves the project running,
# and that is the only reason this can see a URL at all.
#
# Asserting that the URL RESPONDS, rather than that it equals some string we
# rebuild here: a rebuilt expectation would just restate the resolver and pass
# whatever it produced. A dead URL answers 000, which is the defect.
STATUS_URL=$("$LDM_CMD" status . --json 2>/dev/null | "$VENV_PYTHON" -c "
import json, sys
try:
    data = json.loads(sys.stdin.read())
except Exception:
    sys.exit(0)
for p in data.get('projects', []):
    if p.get('url'):
        print(p['url'])
        break
" || true)

if [ -z "$STATUS_URL" ]; then
    echo "❌ ERROR: status --json reported no access URL for a RUNNING project (LDM-#1574)." | tee -a "$RESULTS_FILE_TMP"
    "$LDM_CMD" status . --json 2>&1 | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

URL_CODE=$(http_status "$STATUS_URL")
case "$URL_CODE" in
    2*|3*)
        report_ok "✅ Reported access URL serves: ${STATUS_URL} -> HTTP ${URL_CODE} (LDM-#1574)."
        ;;
    *)
        echo "❌ ERROR: LDM reports an access URL that does not serve: ${STATUS_URL} -> HTTP ${URL_CODE} (LDM-#1574)." | tee -a "$RESULTS_FILE_TMP"
        echo "   000 means nothing answered -- the dead-URL defect this check exists for." | tee -a "$RESULTS_FILE_TMP"
        exit 1
        ;;
esac
fi # LDM-#1975 end section: project


# LDM-#1975 section: boundary (2 of 2) -- the client-extension deploy, the
# services LDM generates for it, the routes tree it scaffolds on the host, and
# the assertion that Liferay's own routes directories are the ones LDM mounted.
# This is the block that would have caught LDM-#1944, #1918, #1928 and #1962
# before a tag was cut rather than after.
if section_enabled boundary; then
progress_phase 56 "Client extensions"
echo ">> Verifying Client Extension deploy & staging (#1257 / #1262)..."
# LDM-#1262: this check previously passed a *directory* (`deploy . synthetic-cx/`).
# `cmd_deploy` only recognises trailing arguments that are existing *files* with a
# known extension (.jar/.war -> osgi/modules, .zip -> the CX sync); anything else
# falls through to the service-name branch and becomes `docker compose up -d
# synthetic-cx/`, which fails because no such service exists. A client extension
# is deployed as a ZIP, not a directory.
#
# Verified against the real command before landing (LDM-#1262): the ZIP form
# performs the documented 3-step sync in
# ldm_core/workspace/hydration.py:_sync_cx_artifact --
#   1. copy   ZIP -> client-extensions/<name>.zip
#   2. expand     -> client-extensions/<stem>/
#   3. MOVE   ZIP -> osgi/client-extensions/<name>.zip
# Step 3 is a move, so the intermediate copy must be gone afterwards. Asserting
# that is what distinguishes a completed sync from one that only got through
# step 1 -- the removed block asserted neither, while claiming "Staging" in its
# heading.
CX_NAME="synthetic-cx"
rm -rf "cx-build" "${CX_NAME}.zip"
mkdir -p "cx-build/${CX_NAME}"
cat > "cx-build/${CX_NAME}/client-extension.yaml" <<CXEOF
${CX_NAME}:
    name: Synthetic CX
    type: customElement
    url: ${CX_NAME}.js
CXEOF
echo 'console.log("synthetic");' > "cx-build/${CX_NAME}/${CX_NAME}.js"
"$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${CX_NAME}" "cx-build/${CX_NAME}"

log_and_run "Deploying Synthetic CX" "$LDM_CMD" -y deploy . "${CX_NAME}.zip"

CX_STAGED=true
if [ ! -f "osgi/client-extensions/${CX_NAME}.zip" ]; then
    echo "❌ ERROR: CX was not staged to osgi/client-extensions/${CX_NAME}.zip." | tee -a "$RESULTS_FILE_TMP"
    CX_STAGED=false
fi
if [ ! -f "client-extensions/${CX_NAME}/client-extension.yaml" ]; then
    echo "❌ ERROR: CX was not expanded to client-extensions/${CX_NAME}/." | tee -a "$RESULTS_FILE_TMP"
    CX_STAGED=false
fi
if [ -f "client-extensions/${CX_NAME}.zip" ]; then
    echo "❌ ERROR: intermediate client-extensions/${CX_NAME}.zip still present -- step 3 (move to osgi/client-extensions) did not complete." | tee -a "$RESULTS_FILE_TMP"
    CX_STAGED=false
fi

if [ "$CX_STAGED" = true ]; then
    report_ok "✅ Client Extension deploy & staging verified."
else
    echo "-- client-extensions/ --"; ls -la "client-extensions" 2>&1 || true
    echo "-- osgi/client-extensions/ --"; ls -la "osgi/client-extensions" 2>&1 || true
    exit 1
fi

# LDM-#2654: `ldm undeploy` is the reverse of the deploy above. A SECOND,
# throwaway extension is deployed and undeployed, because later checks rely on
# synthetic-cx staying deployed -- and that gives the scoping assertion for
# free: undeploying one extension must leave the other in place. Observed
# before landing: both the expanded folder and the deployed zip go, exit 0.
UNDEPLOY_CX="undeploy-cx"
rm -rf "cx-build/${UNDEPLOY_CX}" "${UNDEPLOY_CX}.zip"
mkdir -p "cx-build/${UNDEPLOY_CX}"
cat > "cx-build/${UNDEPLOY_CX}/client-extension.yaml" <<CXEOF
${UNDEPLOY_CX}:
    name: Undeploy CX
    type: customElement
    url: ${UNDEPLOY_CX}.js
CXEOF
echo 'console.log("undeploy");' > "cx-build/${UNDEPLOY_CX}/${UNDEPLOY_CX}.js"
"$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${UNDEPLOY_CX}" "cx-build/${UNDEPLOY_CX}"
log_and_run "Deploying ${UNDEPLOY_CX}" "$LDM_CMD" -y deploy . "${UNDEPLOY_CX}.zip"
log_and_run "Undeploying ${UNDEPLOY_CX}" "$LDM_CMD" -y undeploy . "${UNDEPLOY_CX}"

UNDEPLOYED=true
for left in "osgi/client-extensions/${UNDEPLOY_CX}.zip" "client-extensions/${UNDEPLOY_CX}" "client-extensions/${UNDEPLOY_CX}.zip"; do
    if [ -e "$left" ]; then
        echo "❌ ERROR: 'ldm undeploy' left ${left} behind." | tee -a "$RESULTS_FILE_TMP"
        UNDEPLOYED=false
    fi
done
if [ ! -f "osgi/client-extensions/${CX_NAME}.zip" ] || [ ! -d "client-extensions/${CX_NAME}" ]; then
    echo "❌ ERROR: 'ldm undeploy ${UNDEPLOY_CX}' also removed ${CX_NAME}." | tee -a "$RESULTS_FILE_TMP"
    UNDEPLOYED=false
fi
if [ "$UNDEPLOYED" = true ]; then
    report_ok "✅ Client Extension undeploy verified (LDM-#2654)."
else
    echo "-- client-extensions/ --"; ls -la "client-extensions" 2>&1 || true
    echo "-- osgi/client-extensions/ --"; ls -la "osgi/client-extensions" 2>&1 || true
    exit 1
fi
rm -f "${UNDEPLOY_CX}.zip"

rm -rf "cx-build"

# LDM-#1918: a client-extension SERVICE, and what the generated compose says
# about it.
#
# The suite has always deployed a `customElement` extension, which is NOT a
# service -- `is_service` requires a Dockerfile in the zip -- so no compose
# service was ever produced and nothing ever asserted on one. Seven working
# behaviours were dropped in the stack.py -> composer.py refactor and shipped
# broken for roughly 25 releases, until an external team reported that their
# extension could not find Liferay.
#
# Every assertion below reads the generated docker-compose.yml. None needs a
# boot: they are all compose-generation facts, which is exactly what was lost.
echo ">> Verifying a client-extension SERVICE is generated correctly (LDM-#1918)..."
CXSVC_NAME="synthetic-svc"
# LDM-#1975: the identifiers and the port below are drawn from the real corpus
# rather than invented. Measured across all 16 samples in ldm-cx-samples:
#
#   * the LCP.json id differs from the directory name in 16 of 16 -- it is the
#     directory with the hyphens dropped. ZERO samples have the two equal.
#   * each of the four services declares its own container port (3001, 3002,
#     3003, 3004). NONE of them uses 8080.
#
# This fixture used to do the opposite of both, and each was load-bearing for
# a defect that reached a release:
#
#   * id == directory is one of the two conditions under which LDM-#1944
#     cannot manifest, because it makes "mount the id" and "mount the
#     projectName" produce the same string.
#   * 8080 is exactly `_resolve_container_port`'s fallback, so a fixture on
#     8080 cannot distinguish "read the declared port" from "failed to read
#     it and returned the default" -- which is what LDM-#1996 was.
#
# `assert_cx_fixture_realistic` enforces both against every CX fixture here.
CXSVC_ID="syntheticsvc"
CXSVC_PORT="3001"
CXSVC_OK=true
rm -rf "cxsvc-build" "${CXSVC_NAME}.zip"

# LDM-#1928: the host side. The mounts above are only half the mechanism --
# Docker creates a missing bind-mount source itself, as an empty root-owned
# directory, so a subtree LDM never scaffolds is one the user cannot write to
# and Liferay may not populate. `migrate_layout` scaffolded routes/default/dxp
# until it was accidentally unwired (LDM-#1917); the composer now derives the
# whole set from the compose it just generated.
# LDM-#1928: a CUSTOM service is part of the project too, and had none of the
# shared space -- no routes, no LXC variables, no route back to the host and
# no wait for Liferay. Nothing in this suite exercised custom_containers at
# all, so the whole branch shipped unverified.
echo ">> Verifying a custom service joins the shared config space (LDM-#1928)..."
CUSTOMSVC_OK=true
"$VENV_PYTHON" - <<'CUSTOM_META_PY'
import json
import pathlib

meta_path = pathlib.Path("meta")
meta = json.loads(meta_path.read_text())
meta["custom_containers"] = [
    {"service_name": "synthetic-custom", "image": "alpine:latest"}
]
meta_path.write_text(json.dumps(meta))
CUSTOM_META_PY
"$LDM_CMD" -y run . --no-up --no-seed >/dev/null 2>&1 || true

if ! "$VENV_PYTHON" - <<'CUSTOM_PY'
import pathlib
import sys

import yaml

compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith("synthetic-custom")), None)
if svc is None:
    print("ERROR: no compose service for the custom container.")
    print("  services present: " + ", ".join(services))
    sys.exit(1)

fails = []
vols = svc.get("volumes") or []
if not [v for v in vols if ":/etc/liferay/lxc/dxp-metadata" in v]:
    fails.append("a custom service gets no routes mount, so it cannot read "
                 "anything Liferay publishes: %s" % vols)

env = svc.get("environment") or []
if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_MAIN_DOMAIN=")]:
    fails.append("LIFERAY_LXC_DXP_MAIN_DOMAIN absent from a custom service: %s" % env)

if not svc.get("extra_hosts"):
    fails.append("extra_hosts absent -- a custom service cannot resolve the "
                 "project host back to the Docker host")

deps = svc.get("depends_on") or {}
if not [d for d in (deps if isinstance(deps, (list, tuple)) else list(deps))
        if "liferay" in str(d)]:
    fails.append("a custom service does not wait for Liferay: %s" % deps)

for f in fails:
    print("ERROR: %s" % f)
sys.exit(1 if fails else 0)
CUSTOM_PY
then
    echo "❌ ERROR: a custom service is missing the shared config space (LDM-#1928)." | tee -a "$RESULTS_FILE_TMP"
    CUSTOMSVC_OK=false
fi
if [ "$CUSTOMSVC_OK" = true ]; then
    report_ok "✅ Custom service joins the shared config space: routes mounted, LXC domain supplied, host resolvable, waits for Liferay (LDM-#1928)."
fi
mkdir -p "cxsvc-build/${CXSVC_NAME}"
cat > "cxsvc-build/${CXSVC_NAME}/client-extension.yaml" <<CXSVCEOF
${CXSVC_NAME}:
    .serviceAddress: localhost:${CXSVC_PORT}
    .serviceScheme: http
    name: Synthetic CX Service
    type: microservice
${CXSVC_NAME}-oauth:
    name: Synthetic CX OAuth
    type: oAuthApplicationHeadlessServer
    scopes:
        - Liferay.Headless.Admin.User.everything
CXSVCEOF
# LDM-#1944: an `oAuthApplicationHeadlessServer` is what makes Liferay publish
# a per-extension routes tree at all. Without one, `BaseConfigurationFactory`
# never runs, no `ext.lxc.liferay.com/projectName` label is set, and
# `RoutesPortalK8sConfigMapModifier` never creates the directory -- so a
# fixture declaring only `type: microservice` can never observe the pairing
# between the directory Liferay creates and the one LDM mounts.
#
# That is the whole reason this bug survived four wrong diagnoses: every
# assertion we had looked at LDM's side of the boundary only.
# LDM-#1962: every real client extension carries an LCP.json -- every sample
# in ldm-cx-samples has one beside its client-extension.yaml. LDM now refuses
# to deploy a service extension without one, so a fixture lacking it is
# rejected and quarantined, exactly as intended.
#
# That refusal caught this fixture on the first master run after the fix
# landed, which is the guard doing its job on our own unrealistic test data.
cat > "cxsvc-build/${CXSVC_NAME}/LCP.json" <<CXSVCLCP
{
    "id": "${CXSVC_ID}",
    "memory": 512,
    "kind": "Deployment",
    "loadBalancer": {
        "targetPort": ${CXSVC_PORT}
    },
    "ports": [
        {
            "external": true,
            "port": ${CXSVC_PORT}
        }
    ],
    "readinessProbe": {
        "httpGet": {
            "path": "/ready",
            "port": ${CXSVC_PORT}
        },
        "initialDelaySeconds": 5,
        "timeoutSeconds": 5
    }
}
CXSVCLCP
cat > "cxsvc-build/${CXSVC_NAME}/${CXSVC_NAME}.client-extension-config.json" <<CXSVCCFG
{
    "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~${CXSVC_NAME}": {
        ".serviceAddress": "localhost:${CXSVC_PORT}",
        ".serviceScheme": "http",
        ":configurator:policy": "force",
        "baseURL": "\${portalURL}/o/${CXSVC_NAME}",
        "buildTimestamp": 1797849230772,
        "description": "",
        "dxp.lxc.liferay.com.virtualInstanceId": "default",
        "homePageURL": "http://localhost:${CXSVC_PORT}",
        "name": "Synthetic CX OAuth",
        "projectId": "${CXSVC_ID}",
        "projectName": "${CXSVC_NAME}",
        "properties": [],
        "scopes": ["Liferay.Headless.Admin.User.everything.read"],
        "sourceCodeURL": "",
        "type": "oAuthApplicationHeadlessServer",
        "typeSettings": [".serviceAddress=localhost:${CXSVC_PORT}", ".serviceScheme=http"],
        "webContextPath": "/${CXSVC_NAME}"
    }
}
CXSVCCFG
mkdir -p "cxsvc-build/${CXSVC_NAME}/WEB-INF"
printf 'Bundle-SymbolicName=%s\nmodule-group-id=liferay\nname=%s\n' "$CXSVC_ID" "$CXSVC_NAME" \
    > "cxsvc-build/${CXSVC_NAME}/WEB-INF/liferay-plugin-package.properties"
# LDM-#2743: the shape a Liferay Workspace build writes, measured against DXP
# 2026.q1.16-lts on 2026-12-21. Without WEB-INF/liferay-plugin-package.
# properties Liferay refused the zip ("The moduleId /<name>-client-extension/
# 7.4.13/war is not correct"); without the full attribute set it could not
# build the OAuth2 configuration ("Unable to create snapshot class"). Either
# way no application existed, routes/default/<projectName> stayed EMPTY, and
# nothing that depends on Liferay publishing credentials could be observed.
# The Dockerfile is what makes it a service rather than a static extension.
#
# LDM-#1911: it also carries application code at /opt/liferay/routes, the way a
# real extension does -- liferay/node-runner images `COPY . /opt/liferay`, so
# that path holds the extension's OWN route handlers (16 .cjs files on the
# deployment that reported this). A fixture without them cannot be shadowed,
# so the runtime check below would pass against the very mount that broke a
# live container.
cat > "cxsvc-build/${CXSVC_NAME}/Dockerfile" <<'CXSVC_DOCKERFILE'
FROM alpine
RUN mkdir -p /opt/liferay/routes
RUN printf 'module.exports = () => "alive";\n' > /opt/liferay/routes/app.cjs
RUN printf '#!/bin/sh\nread -r _request\nprintf "HTTP/1.0 200 OK\\r\\nContent-Length: 6\\r\\n\\r\\nready\\n"\n' > /respond && chmod +x /respond
CMD ["nc", "-lk", "-p", "PORT_PLACEHOLDER", "-e", "/respond"]
CXSVC_DOCKERFILE
sed -i.bak "s/PORT_PLACEHOLDER/${CXSVC_PORT}/" "cxsvc-build/${CXSVC_NAME}/Dockerfile"
rm -f "cxsvc-build/${CXSVC_NAME}/Dockerfile.bak"
# LDM-#2610 / #2591: the image above SERVES, on its declared port, so the readinessProbe
# above can pass. Stock alpine has no curl -- #2591's case, so the healthcheck
# must fall through to wget -- and no httpd applet either (that is
# busybox-extras, which would need the internet to install). `nc -lk -e` runs
# a two-line responder per connection; measured answering wget on 2026-12-07.
# The heredoc is quoted so the responder's backslashes survive; the port is filled
# in afterwards.
# The fixture is checked BEFORE it is zipped: every assertion after this
# point is only as good as the data it runs against (LDM-#1975).
if ! assert_cx_fixture_realistic "$CXSVC_NAME" "cxsvc-build/${CXSVC_NAME}"; then
    CXSVC_OK=false
fi
"$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${CXSVC_NAME}" "cxsvc-build/${CXSVC_NAME}"

log_and_run "Deploying CX service" "$LDM_CMD" -y deploy . "${CXSVC_NAME}.zip"
"$LDM_CMD" -y run . --no-up --no-seed >/dev/null 2>&1 || true

# LDM-#1928/#1917: the host-side scaffold.
#
# Docker creates a missing bind-mount source itself, as an empty ROOT-OWNED
# directory, so every subtree the compose mounts has to exist first.
#
# Placed AFTER the deploy and the compose regeneration above, which is the fix
# for a real ordering bug: this check used to sit ~140 lines earlier, before
# the fixture was even written. `routes/default/<ext>` is derived by
# `_scaffold_routes_tree` from the compose it has just generated, so it cannot
# exist until an extension is IN that compose. The assertion was therefore
# failing on every run for a reason that had nothing to do with the behaviour
# it was testing, and the suite was red for other reasons long enough that
# nobody separated them.
#
# `routes/default/dxp` is different: since LDM-#1917 re-wired `migrate_layout`
# it is created unconditionally on every run, extensions or not. Both are
# asserted here so the two creators stay distinguishable -- if `dxp` ever goes
# missing, that is the scaffold; if `<ext>` goes missing, that is the compose
# derivation.
echo ">> Verifying the routes tree is scaffolded on the host (LDM-#1928)..."
ROUTES_OK=true
for d in "routes/default/dxp" "routes/default/${CXSVC_NAME}"; do
    if [ ! -d "$d" ]; then
        echo "❌ ERROR: ${d} was not created, so Docker will auto-create it as an empty root-owned directory (LDM-#1928/#1917)." | tee -a "$RESULTS_FILE_TMP"
        ROUTES_OK=false
    fi
done
if [ "$ROUTES_OK" = true ]; then
    report_ok "✅ Routes tree scaffolded on the host: routes/default/dxp and routes/default/${CXSVC_NAME} (LDM-#1928)."
fi


if ! "$VENV_PYTHON" - "$CXSVC_NAME" "$CXSVC_ID" <<'CXSVC_PY'
import sys, pathlib, yaml
name = sys.argv[1]
# LDM-#1975: the compose service is named from the LCP.json id, while the
# routes tree is named from projectName. Now that the fixture declares the two
# differently -- as all 16 real samples do -- this lookup has to say which one
# it means. It matched on `name` for as long as the fixture made them equal,
# which is precisely why that equality hid LDM-#1944.
ext_id = sys.argv[2]
compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith(ext_id)), None)
if svc is None:
    print(f"ERROR: no compose service for the '{name}' client extension "
          f"(looked for a service ending '{ext_id}').")
    print("  services present: " + ", ".join(services))
    sys.exit(1)

fails = []
vols = svc.get("volumes") or []
# LDM-#1944: ONE mount, at the virtual-instance tree. Both config trees are
# addressed as subdirectories of it, through the variables the extension reads.
#
# The leaf mounts this replaced were at the RIGHT paths and still failed: a
# bind mount resolves its source inode once, at container-create time, and
# Liferay deletes and recreates routes/default/<projectName> after that.
anchor_mounts = [v for v in vols if v.endswith(":/etc/liferay/lxc/routes")]
if not anchor_mounts:
    fails.append("the routes tree is not mounted at /etc/liferay/lxc/routes, "
                 "so neither config tree resolves (LDM-#1944): %s" % vols)
elif not [v for v in anchor_mounts
          if v[: -len(":/etc/liferay/lxc/routes")].endswith("/routes/default")]:
    fails.append("the anchored mount is not routes/default. A leaf goes stale "
                 "when Liferay recreates it (LDM-#1944), and `routes` itself "
                 "would expose every other virtual instance: %s" % anchor_mounts)
if [v for v in vols if v.endswith(":/opt/liferay/routes") or ":/opt/liferay/routes:" in v]:
    fails.append("mounted over /opt/liferay/routes, which for a node-runner "
                 "extension is the application's own code -- the container "
                 "will not start (LDM-#1911): %s" % vols)
if [v for v in vols if "/workspace/routes" in v]:
    fails.append(f"routes mounted at /workspace/routes, which nothing writes to: {vols}")

env = svc.get("environment") or []
if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_MAIN_DOMAIN=")]:
    fails.append("LIFERAY_LXC_DXP_MAIN_DOMAIN absent -- lxcConfig.dxpMainDomain() "
                 f"cannot resolve Liferay: {env}")

if not svc.get("extra_hosts"):
    fails.append("extra_hosts absent -- the extension cannot resolve the project host")

if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_DOMAINS=")]:
    fails.append("LIFERAY_LXC_DXP_DOMAINS absent: %s" % env)

# LDM-#1928: the extension needs BOTH config trees. It declares both in its
# LCP.json and reads both. LDM forwarded LIFERAY_ROUTES_CLIENT_EXTENSION out of
# LCP.json and mounted nothing at it, so every extension was pointed at a path
# containing nothing -- and that tree is where Liferay publishes the OAuth2
# credentials it generates.
#
# LDM-#1944 changed WHERE the answer lives. LDM now SETS both variables, to
# paths inside the single anchored mount, overriding the extension's own
# declaration -- LDM owns the mount layout and the extension cannot know it.
# So the pairing is checked between the variables and the mount, rather than
# between two mounts and two constants.
anchor_target = "/etc/liferay/lxc/routes"
declared = {}
for entry in env:
    key, _, value = str(entry).partition("=")
    if key in ("LIFERAY_ROUTES_DXP", "LIFERAY_ROUTES_CLIENT_EXTENSION"):
        declared[key] = value

for var in ("LIFERAY_ROUTES_DXP", "LIFERAY_ROUTES_CLIENT_EXTENSION"):
    value = declared.get(var)
    if not value:
        fails.append("%s is not set, so the extension cannot resolve that "
                     "config tree (LDM-#1944): %s" % (var, env))
    elif not value.startswith(anchor_target + "/"):
        fails.append("%s=%s is outside the mounted tree at %s, so nothing is "
                     "mounted at it (LDM-#1944)" % (var, value, anchor_target))

# Per-extension, not the shared dxp tree: Liferay publishes each extension's
# config under its own projectName.
ext_value = declared.get("LIFERAY_ROUTES_CLIENT_EXTENSION", "")
if ext_value and not ext_value.endswith("/%s" % name):
    fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION=%s is not this extension's "
                 "own subtree (expected to end /%s), so it would read another "
                 "extension's config" % (ext_value, name))
if declared.get("LIFERAY_ROUTES_DXP", "").endswith("/%s" % name):
    fails.append("LIFERAY_ROUTES_DXP points at the per-extension tree rather "
                 "than the shared dxp one: %s" % declared)

# LDM-#1928: the tree is written by Liferay at boot, so an extension that
# starts first reads an empty directory. Nothing gated these before.
deps = svc.get("depends_on") or {}
dep_names = deps if isinstance(deps, (list, tuple)) else list(deps)
if not [d for d in dep_names if "liferay" in str(d)]:
    fails.append("the extension does not wait for Liferay, so it starts "
                 "concurrently with a boot that takes minutes and reads an "
                 "empty config tree (LDM-#1928): %s" % deps)
elif isinstance(deps, dict):
    cond = (deps.get("liferay") or {}).get("condition")
    if cond != "service_healthy":
        fails.append("the extension waits on liferay with condition %r, not "
                     "service_healthy -- 'started' is not 'serving', and the "
                     "liferay image's own healthcheck curls /c/portal/layout "
                     "(LDM-#1928)" % cond)

# The Liferay side of the shared volume, and the marketplace mount, are the
# other two LDM-#1918 losses. Read from the same compose file.
liferay = next(
    (v for k, v in services.items() if k == "liferay" or k.endswith("-liferay")),
    None,
) or services.get("liferay")
if liferay is None:
    fails.append("no liferay service in the compose file to check mounts against")
else:
    lv = liferay.get("volumes") or []
    if not [v for v in lv if ":/opt/liferay/routes" in v]:
        fails.append("Liferay does not mount routes at /opt/liferay/routes, so "
                     "nothing it writes reaches the extension: %s" % lv)
    if not [v for v in lv if ":/opt/liferay/osgi/marketplace" in v]:
        fails.append("osgi/marketplace is not mounted -- an .lpkg dropped there "
                     "is silently ignored: %s" % lv)

for f in fails:
    print(f"ERROR: {f}")
sys.exit(1 if fails else 0)
CXSVC_PY
then
    echo "❌ ERROR: client-extension service definition is wrong (LDM-#1918)." | tee -a "$RESULTS_FILE_TMP"
    CXSVC_OK=false
fi

# LDM-#1911: everything above is a compose-generation fact, and that was not
# enough. PR #1919 shipped a mount that satisfied every compose-level check
# this suite had and broke the container at runtime; it was found by an
# external team running it for real, not here. The negative assertion above
# now pins that ONE path, which protects against the exact repeat and nothing
# else -- a mount wrong in some way nobody has thought of yet still reaches a
# user first.
#
# So look inside the container. One build, one run, no Liferay boot and no
# dependencies: if any mount hides the extension's own code, its app.cjs is
# gone. Measured both ways before being committed -- against the correct
# anchored routes mount the file is visible; against the pre-#1925
# /opt/liferay/routes mount it is not.
if [ "$CXSVC_OK" = true ]; then
    CXSVC_SERVICE=$("$VENV_PYTHON" - "$CXSVC_ID" <<'CXSVC_SVCNAME_PY'
import pathlib
import sys

import yaml

# LDM-#1975: keyed on the LCP.json id, not the directory name -- see the note
# on the compose lookup above.
ext_id = sys.argv[1]
compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
print(next((k for k in services if k.endswith(ext_id)), ""))
CXSVC_SVCNAME_PY
)
    if [ -z "$CXSVC_SERVICE" ]; then
        echo "❌ ERROR: could not resolve the client-extension service name from docker-compose.yml." | tee -a "$RESULTS_FILE_TMP"
        CXSVC_OK=false
    elif ! docker compose build "$CXSVC_SERVICE" >/dev/null 2>&1; then
        echo "❌ ERROR: the client-extension service image would not build, so LDM's mounts cannot be checked against it (LDM-#1911)." | tee -a "$RESULTS_FILE_TMP"
        CXSVC_OK=false
    elif ! docker compose run --rm --no-deps --entrypoint sh "$CXSVC_SERVICE" \
            -c 'test -f /opt/liferay/routes/app.cjs' >/dev/null 2>&1; then
        echo "❌ ERROR: the extension's own code at /opt/liferay/routes is not visible inside its container -- an LDM mount is shadowing the application (LDM-#1911)." | tee -a "$RESULTS_FILE_TMP"
        CXSVC_OK=false
    fi
    # LDM-#2610 / #2591: everything above runs the image once and looks inside
    # it. Nothing STARTED the service as LDM declares it, so its healthcheck --
    # the one LDM maps from the readinessProbe, which on an image without curl
    # was never healthy (#2591) and lost the extension its Traefik route --
    # had never run in this suite. Started beside the running portal, and
    # healthy within LDM's own defaults: the mapper does not read Liferay
    # Cloud's timing fields, so it applies a 30s interval and a 60s start
    # period, and 120s covers the first check comfortably.
    if [ "$CXSVC_OK" = true ]; then
        if ! CXSVC_UP_OUT=$(docker compose up -d --no-deps "$CXSVC_SERVICE" 2>&1); then
            echo "❌ ERROR: the client-extension service would not start as LDM declares it (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "$CXSVC_UP_OUT" | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        else
            CXSVC_CONTAINER=$(docker compose ps -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
            CXSVC_HEALTH=""
            for _ in $(seq 1 24); do
                CXSVC_HEALTH=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CXSVC_CONTAINER" 2>/dev/null || echo missing)
                case "$CXSVC_HEALTH" in healthy | none | missing) break ;; esac
                sleep 5
            done
            if [ "$CXSVC_HEALTH" = "healthy" ]; then
                report_ok "✅ The client-extension service started beside the portal and passed the healthcheck LDM mapped from its readinessProbe, on an image without curl (LDM-#2610/#2591)."
            else
                echo "❌ ERROR: the client-extension service's health is '${CXSVC_HEALTH}', not healthy, within 120s (LDM-#2610/#2591)." | tee -a "$RESULTS_FILE_TMP"
                docker inspect -f '{{json .State.Health}}' "$CXSVC_CONTAINER" 2>&1 | tee -a "$RESULTS_FILE_TMP"
                CXSVC_OK=false
            fi
        fi
    fi

    # LDM-#2747: on an HTTP project the extension reaches Liferay by the
    # Liferay container's name. Exercised from inside the running extension:
    # the JWKS is what Liferay's Spring Boot library fetches at startup, and it
    # answers only when both halves of the fix hold -- the address, and
    # Liferay accepting that name as a valid host. Before the fix the routes'
    # `localhost:8080` reached the Docker host, where nothing answered.
    if [ "$CXSVC_OK" = true ]; then
        CXSVC_DXP=$(docker exec "$CXSVC_CONTAINER" printenv COM_LIFERAY_LXC_DXP_MAINDOMAIN 2>/dev/null || true)
        if [ "$CXSVC_DXP" != "${PROJECT_NAME}:8080" ]; then
            echo "❌ ERROR: the extension's COM_LIFERAY_LXC_DXP_MAINDOMAIN is '${CXSVC_DXP}', not '${PROJECT_NAME}:8080', so it cannot reach Liferay on an HTTP project (LDM-#2747)." | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        elif ! {
            # Retried: earlier sections restart Liferay, and right after a
            # restart the portal answers before /o/oauth2 is registered, with
            # a 404 (observed in CI). A refused host would be a 500.
            CXSVC_JWKS_OK=false
            for _ in $(seq 1 24); do
                if docker exec "$CXSVC_CONTAINER" wget -qO- "http://${CXSVC_DXP}/o/oauth2/jwks" 2>/dev/null | grep -q '"keys"'; then
                    CXSVC_JWKS_OK=true
                    break
                fi
                sleep 5
            done
            [ "$CXSVC_JWKS_OK" = true ]
        }; then
            echo "❌ ERROR: the extension could not fetch Liferay's JWKS from http://${CXSVC_DXP}/o/oauth2/jwks within 120s (LDM-#2747)." | tee -a "$RESULTS_FILE_TMP"
            docker exec "$CXSVC_CONTAINER" wget -S -O /dev/null "http://${CXSVC_DXP}/o/oauth2/jwks" 2>&1 | tail -5 | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        else
            report_ok "✅ The extension reaches Liferay at ${CXSVC_DXP} and fetches its JWKS: the address and the valid host both hold (LDM-#2747)."
        fi
    fi

    # LDM-#2743: re-deploying the zip rebuilds and recreates THIS container
    # only, and only once Liferay has re-published its routes. Liferay deletes
    # the tree on a re-deploy and rewrites it seconds later, so an extension
    # recreated in that gap starts with no credentials. Liferay must not be
    # touched at all.
    if [ "$CXSVC_OK" = true ]; then
        CXSVC_OLD_IMAGE=$(docker compose images -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
        CXSVC_LR_BEFORE=$(docker inspect -f '{{.State.StartedAt}}' "$PROJECT_NAME" 2>/dev/null || true)
        CXSVC_BEFORE=$(docker inspect -f '{{.State.StartedAt}}' "$CXSVC_CONTAINER" 2>/dev/null || true)
        date > "cxsvc-build/${CXSVC_NAME}/redeploy-marker.txt"
        rm -f "${CXSVC_NAME}.zip"
        "$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${CXSVC_NAME}" "cxsvc-build/${CXSVC_NAME}"
        CXSVC_REDEPLOY_OUT=$("$LDM_CMD" -y deploy . "${CXSVC_NAME}.zip" 2>&1) || true
        CXSVC_CONTAINER=$(docker compose ps -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
        CXSVC_LR_AFTER=$(docker inspect -f '{{.State.StartedAt}}' "$PROJECT_NAME" 2>/dev/null || true)
        CXSVC_AFTER=$(docker inspect -f '{{.State.StartedAt}}' "$CXSVC_CONTAINER" 2>/dev/null || true)
        CXSVC_REDEPLOY_FAIL=""
        if ! printf '%s\n' "$CXSVC_REDEPLOY_OUT" | grep -qF "Rebuilding and recreating '${CXSVC_SERVICE}'"; then
            CXSVC_REDEPLOY_FAIL="'ldm deploy' did not say it was recreating '${CXSVC_SERVICE}'"
        elif [ -z "$CXSVC_AFTER" ] || [ "$CXSVC_AFTER" = "$CXSVC_BEFORE" ]; then
            CXSVC_REDEPLOY_FAIL="the extension's container was not recreated"
        elif [ "$CXSVC_LR_AFTER" != "$CXSVC_LR_BEFORE" ]; then
            CXSVC_REDEPLOY_FAIL="Liferay was restarted too (${CXSVC_LR_BEFORE} -> ${CXSVC_LR_AFTER})"
        elif ! CXSVC_ORDER=$("$VENV_PYTHON" - "$CXSVC_AFTER" "routes/default/${CXSVC_NAME}" <<'CXSVC_ORDER_PY'
import datetime, pathlib, re, sys

stamp, tree = sys.argv[1], pathlib.Path(sys.argv[2])
m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$", stamp)
started = datetime.datetime.fromisoformat(
    m.group(1) + (m.group(2) or ".0")[:7] + "+00:00"
).timestamp()
files = [p for p in tree.rglob("*") if p.is_file()]
if not files:
    print("the routes tree is empty after the re-deploy")
    sys.exit(1)
written = max(p.stat().st_mtime for p in files)
# One second for file-time granularity; the gap this guards is ~10 s.
if started < written - 1.0:
    print(f"the container started {written - started:.1f}s before Liferay finished writing its routes")
    sys.exit(1)
CXSVC_ORDER_PY
        ); then
            CXSVC_REDEPLOY_FAIL="$CXSVC_ORDER"
        fi
        if [ -n "$CXSVC_REDEPLOY_FAIL" ]; then
            echo "❌ ERROR: re-deploying the extension's zip: ${CXSVC_REDEPLOY_FAIL} (LDM-#2743)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "--- what 'ldm deploy' said ---" "$CXSVC_REDEPLOY_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        else
            report_ok "✅ Re-deploying the zip recreated only '${CXSVC_SERVICE}', after Liferay re-published its routes; Liferay was not restarted (LDM-#2743)."
        fi
        # The rebuild left the previous image untagged; remove it as below.
        CXSVC_NEW_IMAGE=$(docker compose images -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
        if [ -n "$CXSVC_OLD_IMAGE" ] && [ "$CXSVC_OLD_IMAGE" != "$CXSVC_NEW_IMAGE" ]; then
            docker rmi -f "$CXSVC_OLD_IMAGE" >/dev/null 2>&1 || true
        fi
    fi

    # LDM-#2743: `ldm wait` restarts an extension that started before Liferay
    # last wrote its routes. Liferay creates an extension's OAuth2 apps after
    # it reports healthy, so after `ldm restart` the extension can start
    # first and run without credentials. Staged by touching the tree inside
    # Liferay, as its owner, which is what a re-publish does to it.
    if [ "$CXSVC_OK" = true ]; then
        docker exec "$PROJECT_NAME" sh -c "find /opt/liferay/routes/default/${CXSVC_NAME} -type f -exec touch {} +" >/dev/null 2>&1 || true
        CXSVC_WAIT_OUT=$("$LDM_CMD" wait . --timeout 600 2>&1) || true
        CXSVC_WAIT_AGAIN=$("$LDM_CMD" wait . --timeout 600 2>&1) || true
        if ! printf '%s\n' "$CXSVC_WAIT_OUT" | grep -qF "Restarting '${CXSVC_SERVICE}'"; then
            echo "❌ ERROR: 'ldm wait' did not restart '${CXSVC_SERVICE}', which started before its routes were last written (LDM-#2743)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "--- what 'ldm wait' said ---" "$CXSVC_WAIT_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        elif printf '%s\n' "$CXSVC_WAIT_AGAIN" | grep -qF "Restarting '"; then
            echo "❌ ERROR: a second 'ldm wait' restarted an extension again, so the check does not settle (LDM-#2743)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "$CXSVC_WAIT_AGAIN" | tee -a "$RESULTS_FILE_TMP"
            CXSVC_OK=false
        else
            report_ok "✅ 'ldm wait' restarted the extension that started before its routes, and a second wait left it alone (LDM-#2743)."
        fi
        CXSVC_CONTAINER=$(docker compose ps -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
    fi

    # LDM-#2084: ask compose for the image ID BEFORE removing the container.
    #
    # This used to be `docker rmi -f "${CXSVC_SERVICE}:latest"`, which targets
    # a name compose has never produced: it builds `<project>-<service>`, so
    # the real image is `ldm-smoke-test-<PORT>-syntheticsvc:latest`. The rmi
    # therefore matched nothing on every run since it was written, and
    # `|| true` swallowed the failure -- measured on a developer machine as
    # three orphaned images from three past runs, each anchoring its own build
    # cache, inside 29 GB of reclaimable images.
    #
    # The ID is taken from compose rather than reconstructed, because the
    # reconstruction is what broke: compose changed `_` to `-` between v1 and
    # v2 and would break a hand-built name again.
    CXSVC_IMAGE_ID=$(docker compose images -q "$CXSVC_SERVICE" 2>/dev/null | head -1)
    docker compose rm -fsv "$CXSVC_SERVICE" >/dev/null 2>&1 || true
    if [ -n "$CXSVC_IMAGE_ID" ]; then
        docker rmi -f "$CXSVC_IMAGE_ID" >/dev/null 2>&1 || true
    fi
fi

if [ "$CXSVC_OK" = true ]; then
    report_ok "✅ Client-extension service: routes anchored at /etc/liferay/lxc/routes with both trees addressed inside it (not over the app), domain supplied, host resolvable, and the extension's own /opt/liferay/routes code still visible inside the running container (LDM-#1911/#1918/#1944)."
else
    # The .ps1 half throws here; this half only skipped the line above, so a
    # failing check in this block never failed the run (observed in CI on
    # 2026-12-21: "❌ ERROR" in the log, "Verification Complete (pass)").
    echo "❌ ERROR: the client-extension service checks above failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
rm -rf "cxsvc-build" "${CXSVC_NAME}.zip"

# LDM-#1987/#1969: no two services may publish the same host port.
#
# This is a COMPOSE-LEVEL assertion, and its absence is why LDM-#1969 survived
# four attempted fixes. Nothing in this suite ever read the generated port
# mappings; the only signal was a container failing to bind, which happens in
# the `extras` section, minutes later, and reads as a Docker error rather than
# a compose defect. So the boundary slice that exists to catch this class could
# not have caught this member of it.
#
# The defect it pins: the port `_resolve_and_persist_cx_port` deduplicates was
# never reaching the composer -- `scan_client_extensions` resolves its own copy
# of the meta, and the composer held the pipeline's -- so every client
# extension fell through to the same default and two of them published
# `0.0.0.0:8080:8080`.
#
# Deliberately general rather than client-extension specific: Docker cannot
# bind one host port twice for ANY pair of services, so a duplicate anywhere in
# the file is a defect whatever produced it.
echo ">> Verifying no two services publish the same host port (LDM-#1987/#1969)..."
if ! "$VENV_PYTHON" - <<'PORTDUP_PY'
import collections
import pathlib
import sys

import yaml

compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text()) or {}
seen = collections.defaultdict(list)
for name, svc in (compose.get("services") or {}).items():
    for spec in (svc or {}).get("ports") or []:
        if isinstance(spec, dict):
            published = spec.get("published")
            if published is None:
                continue
            host_port = str(published)
        else:
            # "ip:host:container", "host:container", or a bare "container".
            parts = str(spec).split(":")
            if len(parts) >= 3:
                host_port = parts[-2]
            elif len(parts) == 2:
                host_port = parts[0]
            else:
                continue
        host_port = host_port.split("/")[0].strip()
        if host_port:
            seen[host_port].append(name)

dupes = {p: n for p, n in seen.items() if len(set(n)) > 1}
if dupes:
    for port, names in sorted(dupes.items()):
        print(f"ERROR: host port {port} is published by {', '.join(sorted(set(names)))}")
    sys.exit(1)

print("  %d distinct host port(s) published, no duplicates." % len(seen))
sys.exit(0)
PORTDUP_PY
then
    echo "❌ ERROR: two services publish the same host port (LDM-#1987/#1969)." | tee -a "$RESULTS_FILE_TMP"
    echo "   Docker cannot bind one host port twice, so the second container fails" | tee -a "$RESULTS_FILE_TMP"
    echo "   to start with 'port is already allocated'. If these are client" | tee -a "$RESULTS_FILE_TMP"
    echo "   extensions, the resolved port is not reaching the composer." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
report_ok "✅ No two services publish the same host port (LDM-#1987/#1969)."

# LDM-#1944: the pairing. Does the directory Liferay CREATES match the one LDM
# MOUNTS?
#
# This is the assertion that was missing, and its absence is why the issue
# survived four wrong diagnoses. Every check we had looked at one side of the
# boundary: LDM's compose said what it mounted, and nothing compared that to
# what Liferay actually published. The failure is silent in both directions --
# `_scaffold_routes_tree` creates whatever the compose declares, so a wrong
# name yields a real, empty, READABLE directory sitting beside the populated
# one. It reads as "the tree is empty", which is indistinguishable from "the
# extension was refused" in any log.
#
# Liferay names the directory from `ext.lxc.liferay.com/projectName`, which it
# takes from the extension's own `client-extension-config.json`. LDM used to
# derive it from the `LCP.json` id, and those differ for essentially every
# extension -- the id drops the hyphens the directory keeps.
#
# The fixtures make this DISCRIMINATING, which matters more than it sounds.
# `synthetic-svc` declares an LCP.json id equal to its projectName, so for that
# extension the two candidate names coincide and the assertion cannot tell a
# fixed LDM from a broken one. `derived-svc` declares `derivedsvc` against a
# projectName of `derived-svc`, and carries its own OAuth application so
# Liferay actually publishes a tree for it -- so if LDM ever reverts to
# mounting the id, Liferay's `derived-svc` directory is unmounted and this
# fails. A pairing check against matching names proves nothing.
#
# The check is deliberately phrased as a SUBSET rule rather than an equality:
# every directory Liferay publishes must be one LDM mounted. That catches the
# mismatch whatever the naming convention turns out to be, without this script
# having to re-derive Liferay's rules.
echo ">> Verifying Liferay's routes directories are the ones LDM mounted (LDM-#1944)..."
PAIRING_ROUTES="${LDM_WORKSPACE}/${PROJECT_NAME}/routes/default"

# Liferay publishes the tree from the client-extension config lifecycle, which
# runs after the artifact is processed -- not instantly. Bounded wait, then
# report what was found either way.
PAIRING_WAITED=0
while [ "$PAIRING_WAITED" -lt 180 ]; do
    if [ -n "$(find "$PAIRING_ROUTES" -mindepth 1 -maxdepth 1 -type d ! -name dxp 2>/dev/null | head -1)" ]; then
        break
    fi
    sleep 5
    PAIRING_WAITED=$((PAIRING_WAITED + 5))
done

PAIRING_PUBLISHED=$(find "$PAIRING_ROUTES" -mindepth 1 -maxdepth 1 -type d ! -name dxp -exec basename {} \; 2>/dev/null | sort)

if [ -z "$PAIRING_PUBLISHED" ]; then
    # Announced, never a silent pass. An empty tree here means the assertion
    # had nothing to compare -- most likely the OAuth application was not
    # registered, so Liferay never reached the code that creates the
    # directory. That is worth knowing; it is not evidence the paths agree.
    echo "⚠️  SKIPPED (not run): Liferay published no per-extension routes directory within ${PAIRING_WAITED}s." | tee -a "$RESULTS_FILE_TMP"
    echo "   Nothing to pair against, so LDM-#1944 was NOT verified on this run." | tee -a "$RESULTS_FILE_TMP"
    echo "   Expected the oAuthApplicationHeadlessServer in the fixture to drive BaseConfigurationFactory." | tee -a "$RESULTS_FILE_TMP"
else
    PAIRING_MOUNTED=$("$VENV_PYTHON" - <<'PAIRING_PY'
import pathlib

import yaml

# LDM-#1944: which per-extension directory each service is ADDRESSED at.
#
# This used to split mount sources on "/routes/default/". Since the mount was
# anchored at routes/default that yields nothing -- the source IS that path --
# so the check would have failed every run while being trivially satisfiable.
#
# The question it exists to answer is unchanged and still sharp: LDM tells the
# extension to read a named subdirectory, and Liferay publishes a named
# directory. If the two names differ the extension reads a real, empty,
# readable directory while Liferay fills a different one beside it, which is
# exactly LDM-#1944 and does not fail loudly anywhere.
#
# Reading the variable rather than the mount is also STRICTER than before: it
# checks what the extension is actually told, not merely what is visible to it.
# Under the anchored mount everything under routes/default is visible, so a
# mount-only check could no longer distinguish right from wrong at all.
ANCHOR = "/etc/liferay/lxc/routes"

compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
names = set()
for svc in (compose.get("services") or {}).values():
    # The anchor must be present, or the variable below names a path inside a
    # mount that does not exist.
    anchored = [
        spec
        for spec in (svc.get("volumes") or [])
        if str(
            spec.get("target") if isinstance(spec, dict) else str(spec).split(":")[-1]
        )
        == ANCHOR
    ]
    if not anchored:
        continue
    for entry in svc.get("environment") or []:
        key, _, value = str(entry).partition("=")
        if key != "LIFERAY_ROUTES_CLIENT_EXTENSION":
            continue
        if not value.startswith(ANCHOR + "/"):
            continue
        leaf = value[len(ANCHOR) + 1 :].strip("/")
        if leaf and leaf != "dxp":
            names.add(leaf)
print("\n".join(sorted(names)))
PAIRING_PY
)
    PAIRING_UNMOUNTED=""
    for d in $PAIRING_PUBLISHED; do
        if ! echo "$PAIRING_MOUNTED" | grep -qx "$d"; then
            PAIRING_UNMOUNTED="${PAIRING_UNMOUNTED} ${d}"
        fi
    done

    if [ -n "$PAIRING_UNMOUNTED" ]; then
        echo "❌ ERROR: Liferay published routes directories that LDM does not mount (LDM-#1944)." | tee -a "$RESULTS_FILE_TMP"
        echo "   Liferay created :$(echo "$PAIRING_PUBLISHED" | tr '\n' ' ')" | tee -a "$RESULTS_FILE_TMP"
        echo "   LDM addressed   :$(echo "$PAIRING_MOUNTED" | tr '\n' ' ')" | tee -a "$RESULTS_FILE_TMP"
        echo "   Unmounted       :${PAIRING_UNMOUNTED}" | tee -a "$RESULTS_FILE_TMP"
        echo "   The extension reads a real, empty, readable directory while Liferay fills" | tee -a "$RESULTS_FILE_TMP"
        echo "   a different one beside it. Liferay names it from projectName in the" | tee -a "$RESULTS_FILE_TMP"
        echo "   extension's client-extension-config.json, NOT from the LCP.json id." | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi

    report_ok "✅ Every routes directory Liferay published ($(echo "$PAIRING_PUBLISHED" | tr '\n' ' ')) is one LDM points an extension at, inside the anchored mount (LDM-#1944)."
fi

# LDM-#1928/#1923: the fixture above declares NO LCP.json, so `ext["env"]` is
# empty and `_extension_routes_mounts` takes its `or` fallback every time. The
# constants happen to be right, so every assertion passes -- and the DERIVED
# branch, which is the one a real extension actually takes, has never once
# been executed by this suite.
#
# That is the shape of failure this file exists to stop. LDM-#1911 shipped
# because the fixture was `FROM alpine` with nothing at /opt/liferay/routes,
# so the mount that broke a live container could not be observed here; an
# external team found it instead. A fixture that declares nothing cannot
# observe a derivation that only fires when something is declared.
#
# So: a second extension that declares both trees at NON-standard paths. If
# the code silently used the constants, the mounts below would carry
# /etc/liferay/lxc/... and these assertions fail. The composer's own docstring
# records why this matters -- "an extension that declares nothing still gets
# the constant, so the constant can still be wrong a fourth time".
#
# Compose generation only: no build and no run. The derivation is a
# compose-level fact, and the runtime half is already covered above.
echo ">> Verifying LDM OVERRIDES the routes paths an extension declares (LDM-#1944)..."
CXDERIV_NAME="derived-svc"
# LDM-#1944: a real extension carries TWO identifiers and they are not the
# same string -- the LCP.json id drops the hyphens the directory keeps
# (`ecopulseheadlessauth` against `ecopulse-headless-auth`). Liferay names the
# routes tree from `projectName`; LDM used to mount the id, which binds a
# directory Liferay never writes to. Declaring them differently here is what
# makes the assertion below able to tell the two apart at all.
CXDERIV_ID="derivedsvc"
# LDM-#1975: a distinct port from synthetic-svc, and not 8080 -- see
# assert_cx_fixture_realistic. The real services run on 3001-3004.
CXDERIV_PORT="3002"
CXDERIV_OK=true
CXDERIV_DXP="/opt/custom/lxc/dxp-tree"
CXDERIV_EXT="/opt/custom/lxc/ext-tree"
rm -rf "cxderiv-build" "${CXDERIV_NAME}.zip"
mkdir -p "cxderiv-build/${CXDERIV_NAME}"
cat > "cxderiv-build/${CXDERIV_NAME}/client-extension.yaml" <<CXDERIVEOF
${CXDERIV_NAME}:
    .serviceAddress: ${CXDERIV_NAME}:8080
    name: Derived Routes CX
    type: microservice
${CXDERIV_NAME}-oauth:
    name: Derived Routes CX OAuth
    type: oAuthApplicationHeadlessServer
    .serviceAddress: localhost:8080
    .serviceScheme: http
    scopes:
        - Liferay.Headless.Admin.User.everything
CXDERIVEOF
# The declaration under test. A real client extension carries exactly this
# pair and reads both -- the paths here are deliberately NOT the constants.
cat > "cxderiv-build/${CXDERIV_NAME}/LCP.json" <<CXDERIVLCP
{
    "id": "${CXDERIV_ID}",
    "memory": 512,
    "loadBalancer": {
        "targetPort": ${CXDERIV_PORT}
    },
    "ports": [
        {
            "external": true,
            "port": ${CXDERIV_PORT}
        }
    ],
    "env": {
        "LIFERAY_ROUTES_DXP": "${CXDERIV_DXP}",
        "LIFERAY_ROUTES_CLIENT_EXTENSION": "${CXDERIV_EXT}"
    }
}
CXDERIVLCP
# LDM-#1944: what the Liferay CX build emits, carrying BOTH identifiers. This
# is the file Liferay's own chain reads `projectName` from before publishing
# it as the `ext.lxc.liferay.com/projectName` label, which
# `RoutesPortalK8sConfigMapModifier` then resolves the directory from.
cat > "cxderiv-build/${CXDERIV_NAME}/${CXDERIV_NAME}.client-extension-config.json" <<CXDERIVCFG
{
    "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~${CXDERIV_NAME}": {
        "projectId": "${CXDERIV_ID}",
        "projectName": "${CXDERIV_NAME}"
    }
}
CXDERIVCFG
cat > "cxderiv-build/${CXDERIV_NAME}/Dockerfile" <<'CXDERIV_DOCKERFILE'
FROM alpine
CMD ["sleep", "3600"]
CXDERIV_DOCKERFILE
if ! assert_cx_fixture_realistic "$CXDERIV_NAME" "cxderiv-build/${CXDERIV_NAME}"; then
    CXDERIV_OK=false
fi
"$VENV_PYTHON" -c "
import shutil, sys
shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])
" "${CXDERIV_NAME}" "cxderiv-build/${CXDERIV_NAME}"

log_and_run "Deploying derived-routes CX" "$LDM_CMD" -y deploy . "${CXDERIV_NAME}.zip"
"$LDM_CMD" -y run . --no-up --no-seed >/dev/null 2>&1 || true

if ! "$VENV_PYTHON" - "$CXDERIV_ID" "$CXDERIV_DXP" "$CXDERIV_EXT" "$CXDERIV_NAME" <<'CXDERIV_PY'
import sys
import pathlib

import yaml

name, dxp_target, ext_target = sys.argv[1], sys.argv[2], sys.argv[3]
project_name = sys.argv[4]
compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith(name)), None)
if svc is None:
    print(f"ERROR: no compose service for the '{name}' client extension.")
    print("  services present: " + ", ".join(services))
    sys.exit(1)

fails = []
vols = svc.get("volumes") or []
env = svc.get("environment") or []
ANCHOR = "/etc/liferay/lxc/routes"

# LDM-#1944 INVERTED what this fixture was written to prove.
#
# It declares non-standard paths in its LCP.json, and used to assert LDM
# mounted the trees THERE -- LDM-#1923 option 4, "the declaration wins". That
# was right while each tree was mounted at its own leaf.
#
# It is wrong now. A leaf bind mount resolves its source inode once, at
# container-create time, and Liferay deletes and recreates
# routes/default/<projectName> after that, so the container reads an orphaned
# empty directory for the rest of its life. The fix anchors ONE mount above
# the leaf, which means LDM owns the layout and the extension cannot know it:
# honouring a declared path would point it at somewhere nothing is mounted.
#
# So the fixture now proves the opposite, and it is still the sharpest test in
# this file, because it is the only extension here that declares anything at
# all. A version of LDM that quietly resumed honouring the declaration would
# pass every other assertion in this suite.
declared = {}
for entry in env:
    key, _, value = str(entry).partition("=")
    if key in ("LIFERAY_ROUTES_DXP", "LIFERAY_ROUTES_CLIENT_EXTENSION"):
        declared[key] = value

# Nothing may be mounted at the declared paths -- that is the pre-#1944 shape.
for target in (dxp_target, ext_target):
    if [v for v in vols if v.endswith(":" + target)]:
        fails.append("mounted at the LCP.json-declared path %s. Since "
                     "LDM-#1944 the mount is anchored at %s and LDM sets the "
                     "variables instead; a leaf mount there goes stale when "
                     "Liferay recreates the directory: %s"
                     % (target, ANCHOR, vols))

# Nor at the old constants: that was the ORIGINAL bug this fixture caught.
for constant in ("/etc/liferay/lxc/dxp-metadata", "/etc/liferay/lxc/ext-init-metadata"):
    if [v for v in vols if v.endswith(":" + constant)]:
        fails.append("mounted at the old constant %s, which nothing addresses "
                     "any more (LDM-#1944): %s" % (constant, vols))

# The anchor is present, and it is routes/default.
anchor_mounts = [v for v in vols if v.endswith(":" + ANCHOR)]
if not anchor_mounts:
    fails.append("no mount at %s, so neither config tree resolves "
                 "(LDM-#1944): %s" % (ANCHOR, vols))
elif not [v for v in anchor_mounts
          if v[: -len(":/etc/liferay/lxc/routes")].endswith("/routes/default")]:
    fails.append("the anchored mount is not routes/default -- a leaf goes "
                 "stale, and `routes` itself would expose every other virtual "
                 "instance: %s" % anchor_mounts)

# LDM's values override the declaration, and land inside the anchor.
for var, was in (
    ("LIFERAY_ROUTES_DXP", dxp_target),
    ("LIFERAY_ROUTES_CLIENT_EXTENSION", ext_target),
):
    value = declared.get(var)
    if not value:
        fails.append("%s is not set, so the extension cannot resolve that "
                     "tree: %s" % (var, env))
    elif value == was:
        fails.append("%s is still the LCP.json-declared %s. LDM must override "
                     "it, because nothing is mounted there under the anchored "
                     "layout (LDM-#1944)." % (var, was))
    elif not value.startswith(ANCHOR + "/"):
        fails.append("%s=%s is outside the anchored mount at %s, so nothing "
                     "is mounted at it (LDM-#1944)" % (var, value, ANCHOR))

# LDM-#1944's first half, unchanged by the anchoring: the subtree is named
# from projectName, NOT the LCP.json id. Liferay resolves the directory from
# the ext.lxc.liferay.com/projectName label, which comes from the built
# client-extension-config.json. Using the id names a directory Liferay never
# writes to -- and it does not fail loudly, because the scaffold creates it
# and the extension reads it empty.
ext_value = declared.get("LIFERAY_ROUTES_CLIENT_EXTENSION", "")
if ext_value.startswith(ANCHOR + "/"):
    leaf = ext_value[len(ANCHOR) + 1 :].strip("/")
    if leaf == name:
        fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION uses the LCP.json id %r "
                     "instead of the projectName %r -- a directory Liferay "
                     "never writes to (LDM-#1944)" % (name, project_name))
    elif leaf != project_name:
        fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION points at %r, but "
                     "Liferay publishes under the projectName %r (LDM-#1944)"
                     % (leaf, project_name))

for f in fails:
    print(f"ERROR: {f}")
sys.exit(1 if fails else 0)
CXDERIV_PY
then
    echo "❌ ERROR: the anchored routes mount is wrong for an extension that declares its own paths (LDM-#1944)." | tee -a "$RESULTS_FILE_TMP"
    CXDERIV_OK=false
fi

if [ "$CXDERIV_OK" = true ]; then
    report_ok "✅ LDM overrides the extension's declared routes paths (${CXDERIV_DXP}, ${CXDERIV_EXT}) and addresses both trees inside the anchored routes/default mount, under the projectName (LDM-#1944)."
else
    exit 1
fi
rm -rf "cxderiv-build" "${CXDERIV_NAME}.zip"


echo ">> Verifying snapshot manifest lists the extensions it claims (LDM-#1573)..."
# LDM-#1573: has_cx and cx_list scanned DIFFERENT directory sets -- has_cx
# looked in cx/, deploy/ and the build dir, cx_list only in the build dir. A
# project whose extensions live in osgi/client-extensions/ therefore produced
# a manifest claiming includes_client_extensions "true" with
# client_extensions "". The published AICA package still has that shape.
#
# This is non-vacuous BECAUSE of the CX deploy above: it leaves
# osgi/client-extensions/${CX_NAME}.zip staged, which is precisely the
# directory the old cx_list did not scan. Without that file both fields read
# false-and-empty, agree trivially, and the check proves nothing. Confirmed
# both ways against a real `ldm snapshot` before landing: with the archive the
# manifest reads true/"synthetic-cx.zip", and with it removed false/"" -- so
# the assertion is sensitive to the thing it measures.
#
# --files-only skips the database dump: this asserts a filesystem scan, and a
# dump would add minutes and a database dependency for nothing.
log_and_run "Snapshot for manifest consistency" "$LDM_CMD" -y snapshot . -n cx-manifest-check --files-only

SNAP_META=$(find snapshots -maxdepth 2 -name meta 2>/dev/null | sort | tail -1)
if [ -z "$SNAP_META" ]; then
    echo "❌ ERROR: no snapshot manifest was produced (LDM-#1573)." | tee -a "$RESULTS_FILE_TMP"
    find snapshots -maxdepth 2 2>&1 | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

if "$VENV_PYTHON" -c "
import json, sys
m = json.load(open(sys.argv[1]))
inc = str(m.get('includes_client_extensions', '')).lower()
lst = str(m.get('client_extensions', '') or '')
assert inc == 'true', f'includes_client_extensions is {inc!r}, but a CX is staged'
assert sys.argv[2] in lst, f'client_extensions is {lst!r} and omits {sys.argv[2]!r}'
" "$SNAP_META" "${CX_NAME}.zip"; then
    report_ok "✅ Snapshot manifest lists the client extension it claims (LDM-#1573)."
else
    echo "❌ ERROR: snapshot manifest claims client extensions it does not list (LDM-#1573)." | tee -a "$RESULTS_FILE_TMP"
    echo "   manifest: $SNAP_META" | tee -a "$RESULTS_FILE_TMP"
    grep -E "client_extensions" "$SNAP_META" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2042: this assertion lives HERE, at the end of the section, after every
# client-extension deploy -- not beside the umask check where it used to sit.
#
# It ran immediately after the health wait and announced "Expected the dxp tree
# to be published once the healthcheck curled /c/portal/layout". That is not
# when Liferay publishes. Measured on Windows: LDM scaffolds routes/default/dxp
# at 18:36 and Liferay writes the four com.liferay.lxc.dxp.* files into it at
# 18:52 -- three minutes after the synthetic extension was deployed, in the
# same minute as the derived-routes one.
#
# That coincidence was read as "the deploy triggers publication". It does not:
# the Fedora 44 report finds all four files 81 lines BEFORE its first CX
# deploy, and a vanilla Fedora project with no extension publishes them during
# boot. What is established is that publication happens during boot and that
# Windows is later than Linux. The trigger is not. Asserting after the deploys
# is correct either way, which is why this placement stands.
#
# This half passed on Linux and macOS throughout, which is luck rather than
# correctness: it was equally misplaced here and happened to find a published
# tree. The PowerShell half skipped on every Windows run, and that skip was
# investigated three times as a platform defect before anyone read the
# timestamps (LDM-#2042).
#
# A wait belongs here, where it waits on the event that matters. In the old
# position the gap was sixteen minutes, which is not a timeout to hold a suite
# open for.
FSPERM_WAITED=0
while [ "$FSPERM_WAITED" -lt 180 ]; do
    if [ -n "$(find "${LDM_WORKSPACE}/${PROJECT_NAME}/routes" -type f -print -quit 2>/dev/null)" ]; then
        break
    fi
    sleep 5
    FSPERM_WAITED=$((FSPERM_WAITED + 5))
done

# LDM-#1946 / LDM-#1944: the modes that actually landed on disk.
#
# This is the third and last layer of the LDM-#1944 assertion, and the only
# one that looks at a real file:
#
#   1. a unit test asserts LDM emits a umask granting other-read
#   2. the /proc check above asserts Tomcat HONOURED it
#   3. this asserts the resulting files are actually readable
#
# Layers 1 and 2 can both pass while the filesystem quietly discards the mode,
# which is the whole of LDM-#1946: `reclaim_volume_permissions` answers "did
# the docker run execute", not "did the mode change", and returns success on
# exFAT/FAT32 with `noowners` where the mode is left untouched.
#
# So probe the filesystem FIRST. On one that does not honour modes, a `stat`
# here proves nothing in either direction -- it can report a mode nothing set.
# Reporting a pass there would relocate LDM-#1946's defect into this script,
# so the probe failing is announced loudly and the assertion is recorded as
# NOT RUN rather than as satisfied.
#
# This DOES run on macOS, and that is measured, not assumed. Docker Desktop
# rewrites OWNERSHIP, not the mode bits: a file written by a container at
# umask 0027 reads back 640 on an APFS host, and 644 at umask 0022. What macOS
# cannot show is the CONSEQUENCE -- each container is handed ownership of what
# it mounts, so a second container at an unrelated uid reads a 640 file
# happily and the refusal never reproduces. That asymmetry is why LDM-#1944
# was reported by an external team on DXP Cloud and never seen locally: the
# mode is visible here, the failure is not.
echo ">> Verifying the published config trees are readable on disk (LDM-#1944/#1946)..."
FSPERM_PROBE="${LDM_WORKSPACE}/${PROJECT_NAME}/.ldm-mode-probe"
rm -f "$FSPERM_PROBE"
: > "$FSPERM_PROBE"
chmod 640 "$FSPERM_PROBE" 2>/dev/null || true
# GNU `stat -c` FIRST, BSD `stat -f` second. The other order is broken on
# Linux: `-f` there means `--file-system`, so `stat -f '%Lp'` SUCCEEDS with
# filesystem information, the `||` never fires, and the readback is a block of
# text rather than a mode. Observed on a real CI run reporting
# "this filesystem does not honour chmod" against ext4, which does -- the
# announce-don't-pass design stopped it being a false green, but the check had
# never once actually run.
FSPERM_READBACK=$(stat -c '%a' "$FSPERM_PROBE" 2>/dev/null || stat -f '%Lp' "$FSPERM_PROBE" 2>/dev/null)
rm -f "$FSPERM_PROBE"

if [ "$FSPERM_READBACK" != "640" ]; then
    # Not a failure of LDM. Announce it so a green run is never mistaken for
    # evidence that the permissions were checked.
    echo "⚠️  SKIPPED (not run): this filesystem does not honour chmod -- probed 640, read back '${FSPERM_READBACK:-unreadable}'." | tee -a "$RESULTS_FILE_TMP"
    echo "   exFAT/FAT32 mounted 'noowners' behave this way; so, in general, does Windows." | tee -a "$RESULTS_FILE_TMP"
    echo "   The LDM-#1944 file-mode assertion was NOT evaluated on this run." | tee -a "$RESULTS_FILE_TMP"
else
    # Liferay writes these, not LDM. The healthcheck curls /c/portal/layout,
    # which is what triggers `_updateDXPRoutes`, so by the time `ldm wait`
    # returned the dxp tree has been published.
    #
    # The FILES are the target, not the directory: LDM scaffolds
    # `routes/default/dxp` itself, so its mode is LDM's doing, while the files
    # inside carry Liferay's umask -- and those are what an extension reads.
    FSPERM_BAD=""
    FSPERM_SEEN=0
    # Process substitution, not a pipe: a pipe puts the loop in a subshell and
    # the two counters below would be discarded, leaving the assertion unable
    # to fail. `-print0`/`read -d ""` so a path containing whitespace cannot
    # split into two filenames. Bash-only, which this script already is.
    while IFS= read -r -d '' f; do
        FSPERM_SEEN=$((FSPERM_SEEN + 1))
        mode=$(stat -c '%a' "$f" 2>/dev/null || stat -f '%Lp' "$f" 2>/dev/null)
        # Other-read, not group-read. A client extension runs as whatever uid
        # its own image declares and is not in Liferay's group, so 640 -- which
        # HAS group read -- is exactly the bug.
        if [ "$((0$mode & 0004))" -eq 0 ]; then
            FSPERM_BAD="${FSPERM_BAD}\n     ${mode}  ${f}"
        fi
    done < <(find "${LDM_WORKSPACE}/${PROJECT_NAME}/routes" -type f -print0 2>/dev/null)

    if [ -n "$FSPERM_BAD" ]; then
        echo "❌ ERROR: Liferay published config files that a client extension cannot read (LDM-#1944)." | tee -a "$RESULTS_FILE_TMP"
        # shellcheck disable=SC2059
        printf "$FSPERM_BAD\n" | tee -a "$RESULTS_FILE_TMP"
        echo "   catalina.sh defaults UMASK to 0027 (files 640). LDM sets UMASK=0022 on the" | tee -a "$RESULTS_FILE_TMP"
        echo "   Liferay service so these land 644; if they are 640 the override did not take." | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi

    if [ "$FSPERM_SEEN" -eq 0 ]; then
        # Not a pass. Liferay publishes the dxp tree once the portal has served
        # a request, and the healthcheck does exactly that -- so an empty tree
        # here means the assertion had nothing to assert on.
        echo "⚠️  SKIPPED (not run): no files under routes/ after ${FSPERM_WAITED}s, with every client extension in this run already deployed." | tee -a "$RESULTS_FILE_TMP"
        echo "   Liferay publishes the dxp tree during boot, so by here it should exist (LDM-#2042)." | tee -a "$RESULTS_FILE_TMP"
    else
        report_ok "✅ All ${FSPERM_SEEN} published config file(s) under routes/ are readable by a client extension (LDM-#1944/#1946)."
    fi
fi

# LDM-#2154: the three assertions above WALK this tree and never read it.
# Scaffolding (#1928), mount anchoring (#1944) and readability (#1946) all
# passed against a tree whose domain was wrong -- measured 2026-10-13, where a
# project configured `--host-name aica-e2e.demo` published `localhost:8080`
# and every existing check was satisfied. An extension reading that is sent to
# localhost, and the portal registers its OAuth redirect URIs against the same
# wrong value.
#
# The check is a shared module rather than a heredoc so the two halves cannot
# drift (LDM-#1982) and so ruff and mypy cover it. It records every published
# value in the report whether it passes or fails, which is what the reporting
# team asked for: the value was previously only inferable from a failure.
echo ">> Verifying WHAT Liferay published into the dxp tree, not just that it exists (LDM-#2154)..."
DXP_DOMAIN_RC=0
# Captured, not piped: `cmd | tee` reports tee's status, and the exit code IS
# the verdict here -- 0 asserted, 1 disagreement, 2 nothing to evaluate.
DXP_DOMAIN_OUT=$("$VENV_PYTHON" \
    "${E2E_SCRIPT_DIR}/check_published_dxp_domain.py" \
    "${LDM_WORKSPACE}/${PROJECT_NAME}" 2>&1) || DXP_DOMAIN_RC=$?
printf '%s\n' "$DXP_DOMAIN_OUT" | tee -a "$RESULTS_FILE_TMP"
if [ "$DXP_DOMAIN_RC" -eq 0 ]; then
    report_ok "✅ The portal published the configured host name into routes/default/dxp (LDM-#2154)."
elif [ "$DXP_DOMAIN_RC" -eq 3 ]; then
    echo "⚠️  SKIPPED (not run): the published DXP domain was NOT evaluated -- see the reason above. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
elif [ "$DXP_DOMAIN_RC" -eq 1 ]; then
    echo "❌ ERROR: the portal published a DXP main domain that is not the host name LDM was configured with (LDM-#2154)." | tee -a "$RESULTS_FILE_TMP"
    exit 1
else
    # Not a product verdict: the check itself did not run. Distinguished from
    # the skip above deliberately -- `python` exits 2 when it cannot open the
    # checker, and reporting that as either a pass or a skip is how a check
    # that silently stopped running survives (LDM-#2135).
    echo "❌ ERROR: the published-domain check could not run (exit ${DXP_DOMAIN_RC}). The assertion was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2169: the suite has booted Liferay many times and never read what LDM
# recorded ABOUT the boot. Four of five startup milestones matched nothing in a
# real 2026.q3.7 log and the suite could not have noticed -- the same shape as
# LDM-#2154, where three assertions walked the dxp tree without reading it.
#
# Asserted from startup-status.json, which LDM writes on EVERY boot, rather
# than from the --benchmark output: an assertion that only runs under a flag is
# one more thing that silently does not run (LDM-#2135).
#
# LDM-#2172: the same file must carry `docker_allocation`, the figures the heap
# was sized from. `cmd_wait` reads them with every exception suppressed, so a
# broken seam writes null silently; the checker demands them of a ready boot.
echo ">> Verifying LDM recorded the phases of the boot it just performed (LDM-#2169)..."
PHASES_RC=0
PHASES_OUT=$("$VENV_PYTHON" \
    "${E2E_SCRIPT_DIR}/check_startup_phases.py" \
    "${LDM_WORKSPACE}/${PROJECT_NAME}" 2>&1) || PHASES_RC=$?
printf '%s\n' "$PHASES_OUT" | tee -a "$RESULTS_FILE_TMP"
if [ "$PHASES_RC" -eq 0 ]; then
    report_ok "✅ LDM recorded a decomposable startup phase breakdown (LDM-#2169), with the Docker allocation beside it (LDM-#2172)."
elif [ "$PHASES_RC" -eq 3 ]; then
    echo "⚠️  SKIPPED (not run): the startup phases were NOT evaluated -- see the reason above. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
elif [ "$PHASES_RC" -eq 1 ]; then
    echo "❌ ERROR: LDM did not record usable startup phases, or the Docker allocation, for this boot (LDM-#2169/#2172)." | tee -a "$RESULTS_FILE_TMP"
    exit 1
else
    echo "❌ ERROR: the startup-phase check could not run (exit ${PHASES_RC}). The assertion was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

fi # LDM-#1975 end section: boundary (2 of 2)

# LDM-#1975 section: extras -- portal patch overlay, non-ASCII naming, shared
# database and shared search. Each of these boots or rebuilds another stack,
# which is where most of the suite's wall-clock time goes.
if section_enabled extras; then
# LDM-#2730/#2731: `ldm restart --apply` regenerates the configuration the way
# `ldm run` does and recreates the containers, keeping what the user wrote
# below the portal-ext.properties user-section marker. Placed first in this
# section because the patch checks below recreate the containers anyway, so it
# costs no extra boot; and before the patch overlay exists, which an
# unforced recreate would refuse.
echo ">> Verifying 'ldm restart --apply' keeps the portal-ext user section (LDM-#2730/#2731)..."
APPLY_KEY="ldm.e2e.user.section.kept"
APPLY_LINE="${APPLY_KEY}=port-${TEST_PORT}"
printf '\n%s\n%s\n' "# >>> ldm: user section (LDM does not edit below this line) <<<" "$APPLY_LINE" >> files/portal-ext.properties
APPLY_LR_BEFORE=$(docker inspect -f '{{.State.StartedAt}}' "$PROJECT_NAME" 2>/dev/null || true)
APPLY_RC=0
APPLY_OUT=$("$LDM_CMD" -y restart . --apply 2>&1) || APPLY_RC=$?
APPLY_FAIL=""
if [ "$APPLY_RC" -ne 0 ]; then
    APPLY_FAIL="'ldm restart --apply' exited ${APPLY_RC}"
elif ! grep -qxF "$APPLY_LINE" files/portal-ext.properties; then
    APPLY_FAIL="the user-section line was removed from files/portal-ext.properties"
elif [ "$(docker inspect -f '{{.State.StartedAt}}' "$PROJECT_NAME" 2>/dev/null || true)" = "$APPLY_LR_BEFORE" ]; then
    APPLY_FAIL="Liferay's container was not recreated"
else
    # The image copies /mnt/liferay/files into /opt/liferay as it starts.
    APPLY_SEEN=false
    for _ in $(seq 1 30); do
        if docker exec "$PROJECT_NAME" grep -qxF "$APPLY_LINE" /opt/liferay/portal-ext.properties 2>/dev/null; then
            APPLY_SEEN=true
            break
        fi
        sleep 2
    done
    if [ "$APPLY_SEEN" != true ]; then
        APPLY_FAIL="the recreated Liferay does not have the user-section line in /opt/liferay/portal-ext.properties"
    fi
fi
if [ -n "$APPLY_FAIL" ]; then
    echo "❌ ERROR: ${APPLY_FAIL} (LDM-#2730/#2731)." | tee -a "$RESULTS_FILE_TMP"
    printf '%s\n' "--- what 'ldm restart --apply' said ---" "$APPLY_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
report_ok "✅ 'ldm restart --apply' regenerated the configuration, recreated Liferay, and kept the portal-ext user section (LDM-#2730/#2731)."

progress_phase 61 "Portal patch overlay"
echo ">> Verifying Portal Patch Overlay (#1264)..."
# The patch JAR is SYNTHETIC and deliberately inert. It is a valid OSGi bundle
# -- unique Bundle-SymbolicName, no Import-Package, no Export-Package, no
# activator -- so OSGi resolves it and it then does nothing. Its name does not
# match any real core JAR, so it REPLACES nothing and cannot alter Liferay's
# behaviour; it is purely additive, and carries a marker file that makes its
# presence unambiguous.
#
# That choice also buys a free assertion. copy_patches_into() probes each patch
# for upstream existence (`docker cp <container>:<target> -`, which fails for a
# missing path) and refuses to copy a JAR that is not already in the image,
# because a patch whose target was removed upstream is sharper than a merely
# stale one. So the synthetic JAR MUST be refused without
# --force-portal-patches, and applied with it. Both directions are checked.
#
# The two assertions after that are the two defects live testing found in #1264
# and that reading the code did not catch:
#
#   1. `docker cp` preserves the host file's mode and stamps the host UID. A
#      mode-600 patch landed as `-rw------- 501 root` beside its
#      `-rw-r--r-- liferay liferay` neighbours; Liferay runs as uid 1000 and
#      could not read it, so OSGi failed to resolve that one bundle WHILE THE
#      CONTAINER STILL BOOTED AND REPORTED HEALTHY -- exactly the silent
#      failure this feature exists to remove. _world_readable() stages a 644
#      copy to fix it, so a 600 JAR on the host must still land readable.
#
#   2. `ldm start`/`ldm restart` bypass the run pipeline and build their own
#      compose commands. Their plain forms are safe, but --force-recreate
#      replaces the container and would silently drop every patch, leaving a
#      developer debugging against a JAR they believe they replaced.
#
# A sidecar manifest is written explicitly rather than letting LDM create one:
# load_or_create_sidecar() stamps `introduced_in` with the CURRENT tag on first
# sight, which would make a version-mismatch abort untestable and mask a real
# regression in classify_version_change().
PATCH_JAR_NAME="ldm-verify-noop-patch.jar"
PATCH_DIR="portal-patches"
PATCH_TAG=$("$VENV_PYTHON" -c "
import json,sys
print(json.load(open('meta', encoding='utf-8')).get('tag',''))
")
rm -rf "$PATCH_DIR"
mkdir -p "$PATCH_DIR"

"$VENV_PYTHON" -c "
import sys, zipfile
path = sys.argv[1]
manifest = (
    'Manifest-Version: 1.0\r\n'
    'Bundle-ManifestVersion: 2\r\n'
    'Bundle-SymbolicName: com.liferay.ldm.verify.noop\r\n'
    'Bundle-Name: LDM Verification No-Op Patch\r\n'
    'Bundle-Version: 1.0.0\r\n'
    '\r\n'
)
with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
    z.writestr('META-INF/MANIFEST.MF', manifest)
    z.writestr('ldm-verify-marker.txt', 'LDM_PORTAL_PATCH_MARKER\n')
" "${PATCH_DIR}/${PATCH_JAR_NAME}"

"$VENV_PYTHON" -c "
import json, sys
json.dump({'jira': 'LDM-1264', 'introduced_in': sys.argv[1],
           'max_version': None, 'fail_on_mismatch': False},
          open(sys.argv[2], 'w', encoding='utf-8'), indent=2)
" "$PATCH_TAG" "${PATCH_DIR}/${PATCH_JAR_NAME}.json"

PATCH_HOST_SHA=$("$VENV_PYTHON" -c "
import hashlib,sys
print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())
" "${PATCH_DIR}/${PATCH_JAR_NAME}")

PATCH_OK=true
CONTAINER_PORTAL="/opt/liferay/osgi/portal"
PATCH_TARGET="${CONTAINER_PORTAL}/${PATCH_JAR_NAME}"

# 1. A patch absent upstream must be REFUSED without --force-portal-patches.
set +e
"$LDM_CMD" -y restart . --force-recreate >/dev/null 2>&1
PATCH_REFUSE_RC=$?
set -e
if [ "$PATCH_REFUSE_RC" -eq 0 ]; then
    echo "❌ ERROR: a patch absent from ${CONTAINER_PORTAL} was applied without --force-portal-patches." | tee -a "$RESULTS_FILE_TMP"
    PATCH_OK=false
fi

# 2. With the flag it applies. Mode 600 on the host deliberately exercises
#    _world_readable(): the container must still be able to read it.
chmod 600 "${PATCH_DIR}/${PATCH_JAR_NAME}"
log_and_run "Applying portal patch" "$LDM_CMD" -y restart . --force-recreate --force-portal-patches

if ! docker exec "${PROJECT_NAME}" test -f "${PATCH_TARGET}" 2>/dev/null; then
    echo "❌ ERROR: patch JAR not present at ${PATCH_TARGET} inside the container." | tee -a "$RESULTS_FILE_TMP"
    docker exec "${PROJECT_NAME}" ls -la "${CONTAINER_PORTAL}" 2>&1 | head -5
    PATCH_OK=false
else
    # Content must match the host file exactly -- a truncated or empty copy
    # would still satisfy a mere existence check.
    PATCH_IN_SHA=$(docker exec "${PROJECT_NAME}" sha256sum "${PATCH_TARGET}" 2>/dev/null | awk '{print $1}')
    if [ "$PATCH_IN_SHA" != "$PATCH_HOST_SHA" ]; then
        echo "❌ ERROR: patch JAR content differs inside the container." | tee -a "$RESULTS_FILE_TMP"
        echo "   host: ${PATCH_HOST_SHA}" | tee -a "$RESULTS_FILE_TMP"
        echo "   container: ${PATCH_IN_SHA}" | tee -a "$RESULTS_FILE_TMP"
        PATCH_OK=false
    fi

    # The #1264 silent failure: readable by Liferay (uid 1000), not just present.
    if ! docker exec -u 1000 "${PROJECT_NAME}" test -r "${PATCH_TARGET}" 2>/dev/null; then
        echo "❌ ERROR: patch JAR is not readable by uid 1000 -- OSGi would fail to resolve it while the container still booted healthy (#1264)." | tee -a "$RESULTS_FILE_TMP"
        docker exec "${PROJECT_NAME}" ls -l "${PATCH_TARGET}" 2>&1 | head -2
        PATCH_OK=false
    fi
fi

# 3. --force-recreate replaces the container; the patch must survive it.
if [ "$PATCH_OK" = true ]; then
    log_and_run "Re-creating with patches" "$LDM_CMD" -y restart . --force-recreate --force-portal-patches
    if ! docker exec "${PROJECT_NAME}" test -f "${PATCH_TARGET}" 2>/dev/null; then
        echo "❌ ERROR: patch JAR was dropped by 'restart --force-recreate' (#1264)." | tee -a "$RESULTS_FILE_TMP"
        PATCH_OK=false
    fi
fi

rm -rf "$PATCH_DIR"

if [ "$PATCH_OK" = true ]; then
    report_ok "✅ Portal patch overlay verified (refused without --force, applied and readable with it, survives --force-recreate)."
else
    echo "❌ ERROR: portal patch overlay verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

progress_phase 65 "Naming, shared modes and labels"
echo ">> Verifying non-ASCII project naming (#1307 / #1308 / #1321)..."
# Design intent: the project metadata records the name the user chose,
# VERBATIM, while Docker receives a transcoded ASCII name. Both halves are
# asserted. Checking only the Docker name would pass even if the real name were
# being destroyed on the way in; checking only the metadata would pass even if
# Compose were handed a name it cannot use.
#
# Why these three names specifically:
#   Zolc          every character is non-ASCII. This is the #1307 case -- the
#                 sanitized name came out EMPTY and Compose refused to start
#                 with "project name must not be empty". Its stroked l (U+0142)
#                 is #1308: NFKD cannot decompose it, so before the explicit
#                 mapping it vanished silently instead of transcoding to "l".
#   Kaesespaetzle German umlauts EXPAND (ae) rather than being stripped, so a
#                 naive "drop anything non-ASCII" regression would still pass a
#                 length check but fail here.
#   Duoc          Vietnamese stacked diacritics -- multiple combining marks on
#                 one base character.
#
# --no-up so nothing boots, --no-seed so no ~1GB archive is fetched; the name is
# resolved long before either matters, which keeps this block to a few seconds.
#
# Assertions read the meta JSON and the Compose file rather than the directory
# name: macOS normalises filenames to NFD, so comparing the on-disk name is not
# portable across the platforms this script must pass on.
# Projects are created in a NESTED sub-directory, deliberately.
#
# find_dxp_roots() scans with iterdir(), i.e. exactly one level deep, so a
# project at <workspace>/naming-<port>/<name> cannot be found by the directory
# scan -- it is reachable only through the global registry. That makes this
# block assert two things at once: that the name survives round-trip, and that
# the project was actually REGISTERED (LDM-#1324).
#
# Flattening these into $LDM_WORKSPACE would make the assertion pass off the
# one-level scan alone and silently stop testing registration, which is the
# defect this suite found on Windows in the first place.
#
# Names are prefixed so they cannot collide with a real project. The prefix is
# ASCII and passes through sanitize_id() unchanged, so the expected Docker name
# is derived rather than guessed.
NAMING_PREFIX="test-naming-"
NAMING_WORKDIR="${LDM_WORKSPACE}/naming-${TEST_PORT}"
rm -rf "$NAMING_WORKDIR"
mkdir -p "$NAMING_WORKDIR"

naming_check() {
    local raw="${NAMING_PREFIX}$1"
    local expected_docker="${NAMING_PREFIX}$2"
    local dir="${NAMING_WORKDIR}/${raw}"
    local rc

    # Pre-clean, following the #1302 pattern: a leftover project from a failed
    # run makes LDM reconfigure rather than provision, which is the path that
    # hangs rather than failing.
    "$LDM_CMD" -y rm "${raw}" --delete >/dev/null 2>&1 || true

    set +e
    ( cd "$NAMING_WORKDIR" && "$LDM_CMD" -y init "${raw}" --no-up --no-seed ) >/dev/null 2>&1
    rc=$?
    set -e
    if [ "$rc" -ne 0 ]; then
        echo "❌ ERROR: 'ldm init ${raw}' failed with exit ${rc}." | tee -a "$RESULTS_FILE_TMP"
        return 1
    fi

    if [ ! -f "${dir}/meta" ]; then
        echo "❌ ERROR: no meta written for '${raw}'; expected ${dir}/meta." | tee -a "$RESULTS_FILE_TMP"
        return 1
    fi

    # The metadata half. `meta` is JSON, so the name is stored escaped
    # (Ż...) -- it must be parsed, not grepped, or the assertion silently
    # compares against the escape sequence instead of the character.
    if ! "$VENV_PYTHON" -c "
import json, sys
raw = sys.argv[1]
meta = json.load(open(sys.argv[2], encoding='utf-8'))
for key in ('project_name', 'container_name', 'liferay_container_name'):
    got = meta.get(key)
    assert got == raw, f'meta[{key!r}] is {got!r}, expected the verbatim {raw!r}'
" "$raw" "${dir}/meta"; then
        echo "❌ ERROR: metadata did not record '${raw}' verbatim." | tee -a "$RESULTS_FILE_TMP"
        echo "-- meta --"; head -40 "${dir}/meta" 2>&1
        return 1
    fi

    # The Docker half. #1307 added the explicit top-level `name:`; without it
    # Compose derives the project name from the directory and refuses to start.
    if ! "$VENV_PYTHON" -c "
import sys
expected = sys.argv[1]
name = None
for line in open(sys.argv[2], encoding='utf-8'):
    if line.startswith('name:'):
        name = line.split(':', 1)[1].strip()
        break
assert name is not None, 'docker-compose.yml has no top-level name: key (#1307)'
assert name, 'Compose project name is empty -- the #1307 failure exactly'
assert name.isascii(), f'Compose project name {name!r} is not ASCII; Docker will reject it'
assert name == expected, f'Compose project name is {name!r}, expected {expected!r}'
" "$expected_docker" "${dir}/docker-compose.yml"; then
        echo "❌ ERROR: Compose project name wrong for '${raw}' (expected '${expected_docker}')." | tee -a "$RESULTS_FILE_TMP"
        echo "-- docker-compose.yml (head) --"; head -5 "${dir}/docker-compose.yml" 2>&1
        return 1
    fi

    # The registry must show the real name back to the user, not the transcoded
    # one -- that is the whole point of keeping both.
    if ! "$LDM_CMD" list 2>/dev/null | grep -q -- "${raw}"; then
        echo "❌ ERROR: 'ldm list' does not show '${raw}'." | tee -a "$RESULTS_FILE_TMP"
        "$LDM_CMD" list 2>&1 | head -20
        return 1
    fi

    # LDM-#1351: `ldm info` must report the name APPLIED to each thing, because
    # the Provisioned Containers block exists to be pasted into `docker logs` /
    # `docker exec`. It used to print the verbatim metadata values, offering
    # container names that do not exist. Asserted on the command's OUTPUT rather
    # than on generated files: this is the contract a user consumes, and it is
    # the half the file-level assertions cannot see.
    #
    # No boot required -- these values are all resolved by `init`.
    info_out=$("$LDM_CMD" info "${raw}" 2>&1) || true

    # LDM-#1452: the same console-capability guard as the PowerShell twin.
    #
    # This passes today only because macOS and Linux terminals are UTF-8. It is
    # the identical assertion that cannot pass on Windows PowerShell 5.1, where
    # the console flattens non-ASCII to "?" before anything can compare it --
    # so guard it here too rather than leaving a latent trap for the first
    # non-UTF-8 locale this runs in.
    if ! printf '%s' "$raw" | iconv -f UTF-8 -t "$(locale charmap 2>/dev/null || echo UTF-8)" >/dev/null 2>&1; then
        report_ok "⚠️  Skipping the verbatim-name check for '${raw}': this locale cannot represent it (LDM-#1452)."
        report_ok "   'ldm list --json' above already asserted the name is stored and reported correctly."
        return 0
    fi

    # The heading keeps the verbatim name: that is what the user typed.
    if ! printf '%s' "$info_out" | grep -q -- "${raw}"; then
        echo "❌ ERROR: 'ldm info ${raw}' does not show the verbatim project name." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "$info_out" | head -20
        return 1
    fi

    # Every Docker-facing row must carry the transcoded name, and must NOT
    # carry the verbatim one -- a name Docker cannot resolve.
    if ! "$VENV_PYTHON" -c "
import sys

raw, expected, out = sys.argv[1], sys.argv[2], sys.argv[3]
rows = [
    line
    for line in out.splitlines()
    if any(k in line for k in ('Liferay:', 'Database:', 'Tunnel:'))
]
assert rows, 'ldm info printed no Provisioned Containers rows'

for line in rows:
    assert raw not in line, (
        'ldm info offers a container name Docker does not have (#1351): %r' % line.strip()
    )

liferay = [line for line in rows if 'Liferay:' in line]
assert liferay, 'no Liferay row in ldm info output'
assert expected in liferay[0], (
    'Liferay row is %r, expected the transcoded name %r' % (liferay[0].strip(), expected)
)
" "${raw}" "${expected_docker}" "$info_out"; then
        echo "❌ ERROR: 'ldm info ${raw}' reported names that are not in effect." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "$info_out" | sed -n '1,16p'
        return 1
    fi

    report_ok "   ✅ ${raw} -> ${expected_docker}"
    "$LDM_CMD" -y rm "${raw}" --delete >/dev/null 2>&1 || true
    return 0
}

NAMING_OK=true
naming_check "Żółć" "Zolc" || NAMING_OK=false
naming_check "Käsespätzle" "Kaesespaetzle" || NAMING_OK=false
naming_check "Được" "Duoc" || NAMING_OK=false

rm -rf "$NAMING_WORKDIR"

if [ "$NAMING_OK" = true ]; then
    report_ok "✅ Non-ASCII project naming verified (metadata verbatim, Docker transcoded)."
else
    echo "❌ ERROR: non-ASCII project naming verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi


echo ">> Verifying shared database mode (#1359 / #1354 / #1361)..."
# Every assertion here is derivable from `init --no-up --no-seed`, so the whole
# block costs seconds and boots nothing.
#
# It exists because this combination was completely broken and no test noticed:
# the composer tests set `database_mode` in META, which both call sites read,
# while the CLI flag lands in ARGS, which only one read. The two then disagreed
# within a single run -- no database service was emitted, yet the liferay
# service still declared `depends_on: <project>-db` -- so `docker compose
# config` rejected the file and `ldm run --database-mode shared` failed for
# every project. The untested axis was the one users take.
#
# The name is capitalised deliberately. The derived database name is lowercased
# (#1354) because PostgreSQL folds an unquoted CREATE DATABASE; an all-lowercase
# fixture would assert nothing about that.
SHARED_DB_NAME="TestSharedDb"
SHARED_DB_WORKDIR="${LDM_WORKSPACE}/shareddb-${TEST_PORT}"
rm -rf "$SHARED_DB_WORKDIR"
mkdir -p "$SHARED_DB_WORKDIR"
SHARED_DB_OK=true

"$LDM_CMD" -y rm "$SHARED_DB_NAME" --delete >/dev/null 2>&1 || true

set +e
( cd "$SHARED_DB_WORKDIR" && "$LDM_CMD" -y init "$SHARED_DB_NAME" \
    --no-up --no-seed --database-mode shared --db postgresql ) >/dev/null 2>&1
SHARED_DB_RC=$?
set -e

SHARED_DB_DIR="${SHARED_DB_WORKDIR}/${SHARED_DB_NAME}"
if [ "$SHARED_DB_RC" -ne 0 ]; then
    # This is the #1359 signature: compose refuses a file whose liferay service
    # depends on a database service that shared mode deliberately did not emit.
    echo "❌ ERROR: 'ldm init --database-mode shared' failed with exit ${SHARED_DB_RC}." | tee -a "$RESULTS_FILE_TMP"
    SHARED_DB_OK=false
elif ! "$VENV_PYTHON" -c "
import json, sys
import yaml

compose_path, meta_path, props_path = sys.argv[1:4]

compose = yaml.safe_load(open(compose_path, encoding='utf-8')) or {}
services = compose.get('services') or {}
defined = set(services)
for name, conf in services.items():
    deps = conf.get('depends_on') or []
    if isinstance(deps, dict):
        deps = list(deps)
    for dep in deps:
        assert dep in defined, (
            f'service {name!r} depends on undefined service {dep!r} -- '
            'docker compose will refuse this file (#1359)'
        )

meta = json.load(open(meta_path, encoding='utf-8'))
mode = meta.get('database_mode')
assert mode == 'shared', (
    'meta database_mode is %r, expected shared -- later commands will resolve '
    'the mode from defaults instead (#1359)' % (mode,)
)

url = ''
for line in open(props_path, encoding='utf-8'):
    if line.startswith('jdbc.default.url'):
        url = line.split('=', 1)[1].strip()
        break
assert url, 'no jdbc.default.url written'
assert 'liferay-db-global' in url, (
    f'JDBC URL {url!r} does not target the shared cluster -- the CLI flag was '
    'not honoured by _inject_liferay_db_env (#1359)'
)
db_part = url.rsplit('/', 1)[-1]
assert db_part == db_part.lower(), (
    f'shared database name {db_part!r} is not lowercase; PostgreSQL folds an '
    'unquoted CREATE DATABASE, so this name can never be connected to (#1354)'
)
" "${SHARED_DB_DIR}/docker-compose.yml" "${SHARED_DB_DIR}/meta" "${SHARED_DB_DIR}/files/portal-ext.properties"; then
    echo "❌ ERROR: shared database mode produced an inconsistent project." | tee -a "$RESULTS_FILE_TMP"
    SHARED_DB_OK=false
fi

"$LDM_CMD" -y rm "$SHARED_DB_NAME" --delete >/dev/null 2>&1 || true

# #1361: shared mode now supports MySQL/MariaDB, so this block asserts the
# inverse of what it did between #1360 and #1361 -- the combination used to
# exit 1 deliberately, because the only global container was `postgres:<ver>`
# while the MariaDB URL aimed at port 3306 of it.
#
# Mirrors the PostgreSQL block above rather than merely checking exit 0: an
# accepted flag that still emitted `liferay-db-global` in a `jdbc:mariadb://`
# URL is exactly the #1357 defect, and would pass an exit-code-only check.
SHARED_DB_MYSQL_NAME="${SHARED_DB_NAME}Mysql"
"$LDM_CMD" -y rm "$SHARED_DB_MYSQL_NAME" --delete >/dev/null 2>&1 || true
set +e
( cd "$SHARED_DB_WORKDIR" && "$LDM_CMD" -y init "$SHARED_DB_MYSQL_NAME" \
    --no-up --no-seed --database-mode shared --db mysql ) >/dev/null 2>&1
SHARED_DB_MYSQL_RC=$?
set -e
SHARED_DB_MYSQL_DIR="${SHARED_DB_WORKDIR}/${SHARED_DB_MYSQL_NAME}"
if [ "$SHARED_DB_MYSQL_RC" -ne 0 ]; then
    echo "❌ ERROR: '--database-mode shared --db mysql' failed with exit ${SHARED_DB_MYSQL_RC}; it is supported since #1361." | tee -a "$RESULTS_FILE_TMP"
    SHARED_DB_OK=false
elif ! "$VENV_PYTHON" -c "
import json, sys
import yaml

compose_path, meta_path, props_path = sys.argv[1:4]

compose = yaml.safe_load(open(compose_path, encoding='utf-8')) or {}
services = compose.get('services') or {}
defined = set(services)
for name, conf in services.items():
    deps = conf.get('depends_on') or []
    if isinstance(deps, dict):
        deps = list(deps)
    for dep in deps:
        assert dep in defined, (
            f'service {name!r} depends on undefined service {dep!r} -- '
            'docker compose will refuse this file (#1359)'
        )

meta = json.load(open(meta_path, encoding='utf-8'))
assert meta.get('database_mode') == 'shared', (
    'meta database_mode is %r, expected shared (#1359)'
    % (meta.get('database_mode'),)
)

url = ''
for line in open(props_path, encoding='utf-8'):
    if line.startswith('jdbc.default.url'):
        url = line.split('=', 1)[1].strip()
        break
assert url, 'no jdbc.default.url written'
assert url.startswith('jdbc:mariadb://'), (
    f'JDBC URL {url!r} is not a MariaDB URL; --db mysql was not honoured'
)
assert 'liferay-db-mysql-global:3306' in url, (
    f'JDBC URL {url!r} does not target the global MySQL container -- if it '
    'names liferay-db-global it is aiming a MariaDB driver at the PostgreSQL '
    'container, which is the #1357 defect (#1361)'
)
db_part = url.split('/')[-1].split('?')[0]
assert db_part == db_part.lower(), (
    f'shared database name {db_part!r} is not lowercase; MySQL is '
    'case-sensitive on Linux, so this name may never be connectable (#1354)'
)
" "${SHARED_DB_MYSQL_DIR}/docker-compose.yml" "${SHARED_DB_MYSQL_DIR}/meta" "${SHARED_DB_MYSQL_DIR}/files/portal-ext.properties"; then
    echo "❌ ERROR: shared MySQL database mode produced an inconsistent project (#1361)." | tee -a "$RESULTS_FILE_TMP"
    SHARED_DB_OK=false
fi
"$LDM_CMD" -y rm "$SHARED_DB_MYSQL_NAME" --delete >/dev/null 2>&1 || true

rm -rf "$SHARED_DB_WORKDIR"

if [ "$SHARED_DB_OK" = true ]; then
    report_ok "✅ Shared database mode verified (valid compose, shared URL, lowercase name, PostgreSQL + MySQL)."
else
    echo "❌ ERROR: shared database mode verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi


# LDM-#1494: everything above is derivable from the GENERATED CONFIG. It proves
# the compose file is valid and the JDBC URL points at the right container, and
# nothing more -- no shared MySQL had ever been STARTED, on any platform, in CI
# or on real hardware. The headline feature of 2.19 was verified only as far as
# "the configuration looks right".
#
# This boots one for real. It is gated to CI deliberately: it costs minutes,
# and the manual round runs on six platforms where that would be paid six times
# over. CI has a Docker daemon, runs on every tag, and can absorb it.
#
# Not silent when skipped -- an assertion that quietly stops running is what
# LDM-#1383 and the guards elsewhere in this script exist to prevent.
# LDM-#1494 / LDM-#1499: everything above is derivable from the GENERATED
# CONFIG. It proves the compose file is valid and the JDBC URL points at the
# right container, and nothing more -- no shared stack had ever been STARTED,
# on any platform, in CI or on real hardware.
#
# This boots one for real, per engine. It is gated to CI deliberately: it costs
# minutes, and the manual round runs on six platforms where that would be paid
# six times over. CI has a Docker daemon, runs on every tag, and can absorb it.
#
# Not silent when skipped -- an assertion that quietly stops running is what
# LDM-#1383 and the guards elsewhere in this script exist to prevent.
#
# Both engines run, sequentially in one job. PostgreSQL matters at least as
# much as MySQL: setup_global_database resolves db_type=None to PostgreSQL, so
# it is the DEFAULT shared engine and the path most shared-mode users are on.
# MySQL got a boot test for being new and visibly unproven; Postgres escaped
# the same scrutiny by being older, which is not evidence (LDM-#1499).
#
# Sequential, not parallel, and deliberately so: a mixed fleet provisions both
# globals (see setup_global_database's docstring), so running one after the
# other also covers them coexisting without interfering.
verify_shared_db_boots() {
    local engine="$1" global_container="$2" label="$3"
    shift 3
    local list_cmd=("$@")

    local proj="sharedboot-${engine}-${TEST_PORT}"
    local dir="${LDM_WORKSPACE}/${proj}"
    local port
    case "$engine" in
        mysql) port=$((TEST_PORT + 3)) ;;
        *)     port=$((TEST_PORT + 4)) ;;
    esac
    local ok=true

    "$LDM_CMD" -y rm "$proj" --delete >/dev/null 2>&1 || true
    rm -rf "$dir"
    mkdir -p "$dir"

    # LDM-#1545: --info unmasks UI.detail, which is suppressed by default and is
    # exactly where infrastructure provisioning narrates itself ("Ensuring global
    # database service is running...", "Initializing Global Database (MySQL)
    # container..."). Without it the captured log says almost nothing about the
    # step that fails here.
    set +e
    ( cd "$dir" && "$LDM_CMD" -y run "$proj" \
        --db "$engine" --database-mode shared --port "$port" --info ) \
        > "${dir}/boot.log" 2>&1
    local rc=$?
    set -e

    if [ "$rc" -ne 0 ]; then
        echo "❌ ERROR: 'ldm run --db ${engine} --database-mode shared' exited ${rc}." | tee -a "$RESULTS_FILE_TMP"
        ok=false
    fi

    # 1. The global container for THIS engine is running. One global per engine
    #    (LDM-#1361), provisioned lazily, so its absence means the run never
    #    reached the shared path at all.
    if [ "$ok" = true ]; then
        if ! docker ps --filter "name=^${global_container}$" --format '{{.Names}}' | grep -q .; then
            echo "❌ ERROR: ${global_container} is not running after a shared ${label} run." | tee -a "$RESULTS_FILE_TMP"
            docker ps -a --filter "name=${global_container}" | tee -a "$RESULTS_FILE_TMP"
            ok=false
        fi
    fi

    # 2. The per-project database was created INSIDE the global container. This
    #    is the assertion the config-level checks cannot make: it proves the
    #    CREATE DATABASE ran against the shared instance.
    if [ "$ok" = true ]; then
        local expected db_list
        # LDM-#1552: this assertion could not fail. `echo` appends a newline
        # which `tr -c` turned into `_`, so the pattern was
        # `sharedboot_mysql_8082_` -- with a trailing underscore that the real
        # name `lportal_sharedboot_mysql_8082` never matches. The `|lportal`
        # alternative then always matched, because the global is created with
        # MYSQL_DATABASE=lportal (handlers/infra.py) and PostgreSQL likewise has
        # an lportal database. So it passed against a global where the project
        # database had never been created -- the one thing it exists to prove.
        #
        # printf, not echo, so no newline enters the name; the full name is
        # built the way utils.shared_database_name builds it
        # (`lportal_` + sanitized id with - as _), and matched as a fixed
        # string so no regex metacharacter can widen it again.
        expected="lportal_$(printf '%s' "$proj" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_' '_')"
        db_list=$(docker exec "$global_container" "${list_cmd[@]}" 2>/dev/null || true)
        if ! printf '%s' "$db_list" | grep -qiF "$expected"; then
            echo "❌ ERROR: no per-project database inside ${global_container}." | tee -a "$RESULTS_FILE_TMP"
            echo "   expected something matching '${expected}'; found:" | tee -a "$RESULTS_FILE_TMP"
            echo "$db_list" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
            ok=false
        fi
    fi

    # 3. Liferay reached ready and serves HTTP -- i.e. it CONNECTED. A wrong
    #    dialect or driver fails here, and nowhere earlier.
    if [ "$ok" = true ]; then
        if ! grep -qE "Liferay ready|is responding to HTTP" "${dir}/boot.log"; then
            local code
            code=$(http_status "http://localhost:${port}")
            if [ "$code" != "200" ]; then
                echo "❌ ERROR: Liferay did not come up against the shared ${label} (HTTP ${code})." | tee -a "$RESULTS_FILE_TMP"
                ok=false
            fi
        fi
    fi

    # LDM-#1545: dump the captured output on EVERY failure, not only a non-zero
    # exit. The CI failure that motivated this was rc == 0 with a missing global
    # container -- the case where the log is the only evidence, and the only case
    # that discarded it. Emitted here because the cleanup below deletes the file.
    if [ "$ok" != true ]; then
        echo "--- ${label} boot.log (last 80 lines) ---" | tee -a "$RESULTS_FILE_TMP"
        tail -80 "${dir}/boot.log" | tee -a "$RESULTS_FILE_TMP"
        echo "--- end ${label} boot.log ---" | tee -a "$RESULTS_FILE_TMP"
    fi

    "$LDM_CMD" -y rm "$proj" --delete >/dev/null 2>&1 || true
    rm -rf "$dir"

    if [ "$ok" = true ]; then
        report_ok "✅ A shared ${label} stack boots: global container up, project database created inside it, Liferay connected."
        return 0
    fi
    echo "❌ ERROR: shared ${label} boot verification failed." | tee -a "$RESULTS_FILE_TMP"
    return 1
}

echo ">> Verifying shared database stacks actually boot (LDM-#1494 / LDM-#1499)..."
if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
    report_ok "⚠️  Skipped: CI-only. Booting shared stacks costs minutes, and the"
    report_ok "    config-level assertions above already ran on this platform."
else
    verify_shared_db_boots mysql "liferay-db-mysql-global" "MySQL" \
        mysql -uroot -ptest -N -e 'SHOW DATABASES;' || exit 1
    verify_shared_db_boots postgresql "liferay-db-global" "PostgreSQL" \
        psql -U lportal -d lportal -tAc 'SELECT datname FROM pg_database;' || exit 1
fi

# LDM-#1513: the non-ASCII naming check above runs `init --no-up --no-seed` and
# says so -- "the name is resolved long before either matters". True for what it
# proves, and it is why LDM-#1512 shipped: the bug only appears once a VOLUME is
# written.
#
# meta keeps the name VERBATIM and Docker gets the transcoded one (#1307/#1308),
# so `Saarbrücken` in meta is `Saarbruecken` in the daemon. snapshot/volumes.py
# used the metadata value directly, addressed a volume that does not exist,
# created an empty one, and the seed never reached the volume Liferay mounts --
# a readiness timeout twenty lines after the real warning.
#
# One name, not three: the transcoding rules are already covered above. This is
# about the boot path. Żółć is the sharpest case -- "ł" is the atomic codepoint
# NFKD cannot decompose.
echo ">> Verifying a non-ASCII project actually boots (LDM-#1513)..."
if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
    report_ok "⚠️  Skipped: CI-only. Booting costs minutes, and the config-level"
    report_ok "    naming assertions above already ran on this platform."
else
    NA_RAW="naming-boot-Żółć"
    NA_SAFE="naming-boot-Zolc"
    NA_DIR="${LDM_WORKSPACE}/${NA_RAW}"
    NA_PORT=$((TEST_PORT + 5))
    NA_OK=true

    "$LDM_CMD" -y rm "$NA_RAW" --delete >/dev/null 2>&1 || true
    rm -rf "$NA_DIR"
    mkdir -p "$NA_DIR"

    set +e
    ( cd "$NA_DIR" && "$LDM_CMD" -y run "$NA_RAW" --port "$NA_PORT" ) \
        > "${NA_DIR}/boot.log" 2>&1
    NA_RC=$?
    set -e

    if [ "$NA_RC" -ne 0 ]; then
        echo "❌ ERROR: booting '${NA_RAW}' exited ${NA_RC}." | tee -a "$RESULTS_FILE_TMP"
        tail -40 "${NA_DIR}/boot.log" | tee -a "$RESULTS_FILE_TMP"
        NA_OK=false
    fi

    # 1. The volume sync must not have failed. This is the LDM-#1512 signature:
    #    a warning that is the real cause, twenty lines before the timeout.
    if [ "$NA_OK" = true ] && grep -q "Failed to sync volume" "${NA_DIR}/boot.log"; then
        echo "❌ ERROR: volume sync failed for a non-ASCII project (LDM-#1512)." | tee -a "$RESULTS_FILE_TMP"
        grep "Failed to sync volume" "${NA_DIR}/boot.log" | tee -a "$RESULTS_FILE_TMP"
        NA_OK=false
    fi

    # 2. Docker holds the TRANSCODED volumes, and they are not empty. An empty
    #    one is what addressing the wrong name produced.
    if [ "$NA_OK" = true ]; then
        for suffix in data state; do
            if ! docker volume ls --format '{{.Name}}' | grep -qx "${NA_SAFE}-${suffix}"; then
                echo "❌ ERROR: expected volume ${NA_SAFE}-${suffix} does not exist." | tee -a "$RESULTS_FILE_TMP"
                docker volume ls --format '  {{.Name}}' | grep -i "naming-boot" | tee -a "$RESULTS_FILE_TMP"
                NA_OK=false
            fi
        done
    fi

    # 3. Liferay reached ready -- what actually failed when the seed was
    #    stranded on the host.
    if [ "$NA_OK" = true ] && ! grep -qE "Liferay ready|is responding to HTTP" "${NA_DIR}/boot.log"; then
        echo "❌ ERROR: Liferay did not come up for a non-ASCII project." | tee -a "$RESULTS_FILE_TMP"
        tail -40 "${NA_DIR}/boot.log" | tee -a "$RESULTS_FILE_TMP"
        NA_OK=false
    fi

    # 3a. LDM-#1893: `ldm wait` had NO end-to-end coverage at all, despite
    #     owning the only HTTP probe in the codebase and having had its URL
    #     resolution changed twice (LDM-#1223 to follow the target node,
    #     LDM-#1891 to allow an override). Both landed on unit tests alone.
    #
    #     Hung off this project rather than booting another: `ldm wait` needs a
    #     genuinely ready Liferay, because it polls container and log readiness
    #     before it ever reaches the HTTP probe. This is the one place a fully
    #     booted project already exists, so the cost is ~30s rather than a
    #     second boot. It must run BEFORE the `ldm stop` below.
    if [ "$NA_OK" = true ]; then
        if ! "$LDM_CMD" -y wait "$NA_RAW" --timeout 120 > "${NA_DIR}/wait.log" 2>&1; then
            echo "❌ ERROR: 'ldm wait' failed against a ready project (LDM-#1223)." | tee -a "$RESULTS_FILE_TMP"
            tail -20 "${NA_DIR}/wait.log" | tee -a "$RESULTS_FILE_TMP"
            NA_OK=false
        fi
    fi

    # 3b. LDM-#1891: --probe-url must REPLACE the derived URL, not be ignored.
    #     Pointed somewhere nothing listens, so it fails closed: without the
    #     override the probe would reach the real project and succeed, and the
    #     assertion would pass while proving nothing.
    if [ "$NA_OK" = true ]; then
        probe_out=$("$LDM_CMD" -y wait "$NA_RAW" --probe-url http://127.0.0.1:1 \
            --timeout 30 2>&1) && probe_rc=0 || probe_rc=$?
        if [ "$probe_rc" -eq 0 ]; then
            echo "❌ ERROR: 'ldm wait --probe-url http://127.0.0.1:1' succeeded -- the override was ignored (LDM-#1891)." | tee -a "$RESULTS_FILE_TMP"
            NA_OK=false
        elif ! printf '%s' "$probe_out" | grep -qF "http://127.0.0.1:1"; then
            echo "❌ ERROR: the failure did not name the supplied --probe-url (LDM-#1891)." | tee -a "$RESULTS_FILE_TMP"
            echo "     ${probe_out//$'\n'/$'\n'     }" | tee -a "$RESULTS_FILE_TMP"
            NA_OK=false
        fi
    fi

    # 4. `ldm stop` must find the container. workspace/utils.py had the same
    #    bug: it looked up the verbatim name the daemon does not hold.
    if [ "$NA_OK" = true ]; then
        "$LDM_CMD" -y stop "$NA_RAW" > "${NA_DIR}/stop.log" 2>&1 || true
        if docker ps --format '{{.Names}}' | grep -qx "$NA_SAFE"; then
            echo "❌ ERROR: 'ldm stop ${NA_RAW}' left the container running (LDM-#1512)." | tee -a "$RESULTS_FILE_TMP"
            tail -20 "${NA_DIR}/stop.log" | tee -a "$RESULTS_FILE_TMP"
            NA_OK=false
        fi
    fi

    "$LDM_CMD" -y rm "$NA_RAW" --delete >/dev/null 2>&1 || true
    rm -rf "$NA_DIR"

    if [ "$NA_OK" = true ]; then
        report_ok "✅ A non-ASCII project boots: transcoded volumes populated, Liferay ready, stop resolves the container."
    else
        echo "❌ ERROR: non-ASCII boot verification failed." | tee -a "$RESULTS_FILE_TMP"
        exit 1
    fi
fi


echo ">> Verifying 'ldm db start' / 'ldm db stop' (LDM-#1400)..."
# These were dead in every release up to v2.18.0-pre.4: both built
# `docker compose -f infra-compose.yml start db`, but that file defines only
# `traefik` -- there is no `db` service, and the global database is created by
# a bare `docker run`. It matters because cmd_reset_admin tells shared-DB users
# to run `ldm db start`, so LDM directed people into a command that could not
# work. Fully within this script's control: no boot, no timing dependency.
DB_GLOBAL="liferay-db-global"
DB_CMD_OK=true
DB_CMD_LOG="${LDM_WORKSPACE}/db-cmd-${TIMESTAMP}.log"
mkdir -p "$LDM_WORKSPACE"

# LDM-#1615: capture the output. Both invocations below used to run
# `>/dev/null 2>&1`, and `UI.error` writes every LDM failure message -- the
# message, the `Details:` line and the `Tip:` line -- to STDERR
# (ldm_core/ui.py). So the LDM-#1603 instrumentation added specifically to
# explain these failures went to /dev/null even when it fired, and three
# `ldm db stop` failures in the containerised CI matrix produced no evidence
# whatsoever. Discarding stderr made every occurrence undiagnosable regardless
# of how well instrumented LDM was.
#
# The exit CODE is evidence in its own right, so it is reported too. Per
# .agents/skills/ldm-architecture/SKILL.md and the paths audited in LDM-#1615:
#   3   the LDM-#1547 start/stop guard tripped (cmd_start/cmd_stop UI.die)
#   1   cli.py's catch-all `An unexpected error occurred.`
#   124 a run_command timeout with check=True
#   127 command not found
#   130 interrupted
db_cmd_failed() {
    # $1 = command label, $2 = exit code
    {
        echo "❌ ERROR: '$1' exited non-zero (LDM-#1400)."
        echo "   exit code: $2 (LDM-#1615: 3=start/stop guard, 1=unexpected exception, 124=timeout, 130=interrupt)"
        echo "   --- ldm stdout+stderr ---"
        if [ -s "$DB_CMD_LOG" ]; then
            sed 's/^/   | /' "$DB_CMD_LOG"
        else
            echo "   | (ldm produced no output on either stream)"
        fi
        echo "   --- ldm trace log (commands it ran, and their stderr) ---"
        if [ -f "${LDM_HOME:-$HOME}/.ldm/last-command.log" ]; then
            sed 's/^/   | /' "${LDM_HOME:-$HOME}/.ldm/last-command.log"
        else
            echo "   | (no trace log at ${LDM_HOME:-$HOME}/.ldm/last-command.log)"
        fi
        echo "   --- docker's own view of ${DB_GLOBAL} ---"
        docker inspect "$DB_GLOBAL" \
            --format '   | status={{.State.Status}} exitcode={{.State.ExitCode}} oomkilled={{.State.OOMKilled}} error={{.State.Error}} finished={{.State.FinishedAt}}' 2>&1 \
            || echo "   | (docker inspect failed)"
    } | tee -a "$RESULTS_FILE_TMP"
}

set +e
"$LDM_CMD" -y db start > "$DB_CMD_LOG" 2>&1
DB_START_RC=$?
set -e

if [ "$DB_START_RC" -ne 0 ]; then
    db_cmd_failed "ldm db start" "$DB_START_RC"
    DB_CMD_OK=false
elif ! docker ps --filter "name=^${DB_GLOBAL}$" --format '{{.Names}}' | grep -q "$DB_GLOBAL"; then
    echo "❌ ERROR: 'ldm db start' returned 0 but ${DB_GLOBAL} is not running." | tee -a "$RESULTS_FILE_TMP"
    echo "   A silent success is what made the original breakage hard to notice." | tee -a "$RESULTS_FILE_TMP"
    DB_CMD_OK=false
fi

# Idempotence: a second start must not fail, and must say something. A command
# that succeeds silently is indistinguishable from one that did nothing.
if [ "$DB_CMD_OK" = true ]; then
    # LDM-#1615: `set -e` is in force, so a non-zero second `db start` used to
    # abort the whole script here -- before the check below could say anything
    # about it. Capture the code and let the assertion report.
    set +e
    DB_AGAIN_OUT=$("$LDM_CMD" -y db start 2>&1)
    DB_AGAIN_RC=$?
    set -e
    if [ "$DB_AGAIN_RC" -ne 0 ]; then
        printf '%s\n' "$DB_AGAIN_OUT" > "$DB_CMD_LOG"
        db_cmd_failed "ldm db start (second, idempotence)" "$DB_AGAIN_RC"
        DB_CMD_OK=false
    elif ! echo "$DB_AGAIN_OUT" | grep -qi "already running"; then
        {
            echo "❌ ERROR: a second 'ldm db start' did not report the container was already running."
            # LDM-#1615: it said *something* -- print it. Asserting on output
            # and then not showing it on failure is the same blind spot the
            # `>/dev/null 2>&1` invocations had.
            echo "   --- what it said instead ---"
            printf '%s\n' "$DB_AGAIN_OUT" | while IFS= read -r db_again_line; do
                echo "   | ${db_again_line}"
            done
        } | tee -a "$RESULTS_FILE_TMP"
        DB_CMD_OK=false
    fi
fi

if [ "$DB_CMD_OK" = true ]; then
    # LDM-#1615: this is the invocation that has failed three times in the CI
    # matrix (v2.21.0-pre.2 debian, then the v2.21.0 tag on ubuntu, both
    # passing on a re-run with no code change). Do not discard its output.
    set +e
    "$LDM_CMD" -y db stop > "$DB_CMD_LOG" 2>&1
    DB_STOP_RC=$?
    set -e

    if [ "$DB_STOP_RC" -ne 0 ]; then
        db_cmd_failed "ldm db stop" "$DB_STOP_RC"
        DB_CMD_OK=false
    elif docker ps --filter "name=^${DB_GLOBAL}$" --format '{{.Names}}' | grep -q "$DB_GLOBAL"; then
        echo "❌ ERROR: 'ldm db stop' returned 0 but ${DB_GLOBAL} is still running." | tee -a "$RESULTS_FILE_TMP"
        DB_CMD_OK=false
    fi
fi

# LDM-#1419: leave the machine as we found it. If this check provisioned the
# global database, remove it -- including its volume, which would otherwise
# survive as an orphan (see #1414).
#
# LDM-#1615: this runs BEFORE the verdict and OUTSIDE it, unconditionally, and
# must stay that way. The PowerShell half had the same cleanup nested inside
# its success branch, so a FAILED Windows verification leaked the container and
# its volume -- and a failed run is precisely when the machine most needs
# putting back, since the operator is about to re-run. Parity between the two
# halves was being maintained by habit; it had already drifted here.
if [ "$DB_GLOBAL_PREEXISTED" = false ]; then
    echo "ℹ  Removing the global database this check provisioned..."
    docker rm -f "$DB_GLOBAL" >/dev/null 2>&1 || true
    docker volume rm liferay-db-global-data >/dev/null 2>&1 || true
fi

if [ "$DB_CMD_OK" = true ]; then
    report_ok "✅ 'ldm db start'/'db stop' drive the real global container, idempotently (LDM-#1400)."
else
    echo "❌ ERROR: shared database start/stop verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi


echo ">> Verifying project UUID ownership labels (LDM-#1393 / #1395)..."
# Ownership was labelled by NAME, which is only as stable as the name: a renamed
# project's volumes keep the old label and belong to nothing, so `ldm prune`
# reports live resources as orphans. Artefact inspection only -- generated by
# `init --no-up --no-seed`, nothing booted.
UUID_DIR="${LDM_WORKSPACE}/uuidcheck-${TEST_PORT}"
mkdir -p "$UUID_DIR"
UUID_OK=true

if ! ( cd "$UUID_DIR" && "$LDM_CMD" -y init UuidCheck --no-up --no-seed ) >/dev/null 2>&1; then
    echo "❌ ERROR: 'ldm init' failed; the LDM-#1393 check cannot run." | tee -a "$RESULTS_FILE_TMP"
    UUID_OK=false
else
    PROJ_META="${UUID_DIR}/UuidCheck/meta"
    PROJ_UUID=$("$VENV_PYTHON" -c "
import json, sys
print(json.load(open(sys.argv[1], encoding='utf-8')).get('uuid', ''))
" "$PROJ_META")
    if [ -z "$PROJ_UUID" ]; then
        echo "❌ ERROR: the project meta carries no uuid (LDM-#1393)." | tee -a "$RESULTS_FILE_TMP"
        UUID_OK=false
    elif ! "$VENV_PYTHON" -c "
import sys, yaml
compose, want = sys.argv[1], sys.argv[2]
c = yaml.safe_load(open(compose, encoding='utf-8'))
label = 'com.liferay.ldm.project.uuid'

for name, svc in (c.get('services') or {}).items():
    labels = [str(x) for x in (svc.get('labels') or [])]
    assert f'{label}={want}' in labels, (
        f'service {name!r} is not labelled with the project uuid -- prune matches '
        'owners by name, so a renamed project would look like an orphan (#1395)'
    )

for vname, vdef in (c.get('volumes') or {}).items():
    got = ((vdef or {}).get('labels') or {}).get(label)
    assert got == want, (
        f'volume {vname!r} carries {got!r}, expected the project uuid (#1395)'
    )
" "${UUID_DIR}/UuidCheck/docker-compose.yml" "$PROJ_UUID"; then
        UUID_OK=false
    fi

    # LDM-#2163: the same freshly-created meta must carry the version that
    # created it. Asserted HERE because this project is genuinely new --
    # is_new_project is `not any(meta/.liferay-docker.meta/.ldm.meta exists)`,
    # and the suite's main test project has its meta written by hand before
    # `ldm run`, so it is correctly NOT stamped and would fail this check.
    #
    # The consequence is what is pinned, not the key: ldm_version was written
    # by `import` and by nothing else, so projects created by init/run fell
    # below the 2.14.0 guard and were handed legacy isolated/sidecar
    # infrastructure on the day they were made, with nothing saying so.
    if ! "$VENV_PYTHON" -c "
import json, sys
meta = json.load(open(sys.argv[1], encoding='utf-8'))
got = meta.get('ldm_version') or ''
assert got, (
    'a project created by ldm init carries no ldm_version. '
    'resolve_infrastructure_mode defaults a missing value to 0.0.0 and sends '
    'anything below 2.14.0 to the legacy isolated/sidecar modes, so a project '
    'created TODAY is treated as pre-dating the shared model (#2163)'
)
parts = tuple(int(p) for p in got.split('-')[0].split('.')[:3])
assert parts >= (2, 14, 0), (
    'meta carries ldm_version %r, below the 2.14.0 legacy threshold -- the '
    'guard this stamp exists to defeat would still fire (#2163)' % (got,)
)
" "$PROJ_META"; then
        UUID_OK=false
    fi
fi

rm -rf "$UUID_DIR"

if [ "$UUID_OK" = true ]; then
    report_ok "✅ Every service and volume carries the project UUID ownership label (LDM-#1393/#1395)."
else
    echo "❌ ERROR: project UUID label verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi


echo ">> Verifying shared search mode (#1362 / #1363 / #1353)..."
# Derivable from `init --no-up --no-seed`: no boot, nothing outside this
# script's control. Deliberately NOT asserting that Liferay indexes into the
# shared cluster: that needs a boot plus indexing, and the wait is externally
# timed (measured: indices appeared 15s after health, but health itself takes
# minutes). Asserting it would make this suite fail for reasons unrelated to
# the change under test.
#
# Three bugs, each of which hid the others:
#   #1362  `--search-mode shared` was ignored -- the flag produced a sidecar
#   #1363  `ldm run` never provisioned the global cluster
#   #1353  the LIFERAY_ELASTICSEARCH* env vars do not reach Liferay at all;
#          the OSGi .config is the mechanism that works
SHARED_SEARCH_NAME="TestSharedSearch"
SHARED_SEARCH_WORKDIR="${LDM_WORKSPACE}/sharedsearch-${TEST_PORT}"
rm -rf "$SHARED_SEARCH_WORKDIR"
mkdir -p "$SHARED_SEARCH_WORKDIR"
SHARED_SEARCH_OK=true

"$LDM_CMD" -y rm "$SHARED_SEARCH_NAME" --delete >/dev/null 2>&1 || true

set +e
( cd "$SHARED_SEARCH_WORKDIR" && "$LDM_CMD" -y init "$SHARED_SEARCH_NAME" \
    --no-up --no-seed --search-mode shared ) >/dev/null 2>&1
SHARED_SEARCH_RC=$?
set -e

SHARED_SEARCH_DIR="${SHARED_SEARCH_WORKDIR}/${SHARED_SEARCH_NAME}"
if [ "$SHARED_SEARCH_RC" -ne 0 ]; then
    echo "❌ ERROR: 'ldm init --search-mode shared' failed with exit ${SHARED_SEARCH_RC}." | tee -a "$RESULTS_FILE_TMP"
    SHARED_SEARCH_OK=false
elif ! "$VENV_PYTHON" -c "
import json, sys
from pathlib import Path

root = Path(sys.argv[1])

meta = json.loads((root / 'meta').read_text(encoding='utf-8'))
assert meta.get('search_mode') == 'shared', (
    'meta search_mode is %r, expected shared -- the CLI flag was ignored (#1362)'
    % (meta.get('search_mode'),)
)

configs_dir = root / 'osgi' / 'configs'
configs = sorted(configs_dir.glob('*ElasticsearchConfiguration.config'))
assert configs, (
    'no ElasticsearchConfiguration.config written; the LIFERAY_ELASTICSEARCH* '
    'env vars alone do not configure Liferay (#1353)'
)

# LDM-#1418: there can be BOTH an elasticsearch7 and an elasticsearch8 config.
# The common/ baseline ships one per major version, and LDM writes the one
# matching the project's tag. This used to read configs[0] -- alphabetically the
# es7 file -- which for a modern (ES8) project is the inert baseline copy, so the
# assertion tested a file the project never uses. It passed only on machines with
# no common/ folder, where LDM's own file was the sole match.
#
# Take the highest major version present: that is the one a current tag uses.
def _major(path):
    marker = 'elasticsearch'
    tail = path.name.split(marker, 1)[1]
    digits = ''
    for ch in tail:
        if not ch.isdigit():
            break
        digits += ch
    return int(digits or 0)

active = max(configs, key=_major)
body = active.read_text(encoding='utf-8')
assert 'productionModeEnabled=B' in body, body

# LDM-#1418: the shared cluster address is valid in EITHER shape --
# networkHostAddresses inline in this file, or a remoteClusterConnectionId
# pointing at a sibling ElasticsearchConnectionConfiguration that carries it.
# Both reach the same cluster; asserting only the inline form rejected a correct
# project.
sibling = configs_dir / active.name.replace(
    'ElasticsearchConfiguration', 'ElasticsearchConnectionConfiguration'
)
address_sources = [body]
if sibling.exists():
    address_sources.append(sibling.read_text(encoding='utf-8'))
assert any('liferay-search-global:9200' in text for text in address_sources), (
    'neither %s nor its connection config points at the shared cluster'
    % (active.name,)
)

prefix = [l for l in body.splitlines() if l.startswith('indexNamePrefix')]
assert prefix, body
value = prefix[0].split('=', 1)[1].strip().strip(chr(34))
assert value == value.lower(), (
    'indexNamePrefix %r is not lowercase; Liferay lowercases it, so a '
    'mixed-case value cannot match the indices it creates' % (value,)
)

compose = (root / 'docker-compose.yml').read_text(encoding='utf-8')
assert 'osgi/configs:/opt/liferay/osgi/configs' in compose, (
    'osgi/configs is not mounted, so the config cannot reach Liferay (#1364)'
)
" "$SHARED_SEARCH_DIR"; then
    echo "❌ ERROR: shared search mode produced an inconsistent project." | tee -a "$RESULTS_FILE_TMP"
    SHARED_SEARCH_OK=false
fi

"$LDM_CMD" -y rm "$SHARED_SEARCH_NAME" --delete >/dev/null 2>&1 || true
rm -rf "$SHARED_SEARCH_WORKDIR"

if [ "$SHARED_SEARCH_OK" = true ]; then
    report_ok "✅ Shared search mode verified (flag honoured, mode persisted, OSGi config written and mounted)."
else
    echo "❌ ERROR: shared search mode verification failed." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi
# LDM-#2131: a .ldmp ROUND TRIP -- pack this project, import the result under a
# new name, boot it, and assert it serves.
#
# Every other .ldmp assertion in this suite is refusal testing: an unparseable
# manifest and a saved HTTP error page, both asserting LDM correctly REFUSES a
# bad package. Nothing packed a project and imported it back, so nothing in the
# verification record could contradict a report that the path was broken.
#
# It was broken. Performing this round trip by hand found LDM-#2159: the local
# integrity check compared the whole first line of the `.sha256` -- digest AND
# filename -- against a bare digest, so no package `ldm package` produced could
# ever be imported. It failed as a REFUSAL, which is why refusal testing could
# not see it.
#
# Measured on macOS/Colima 2026-10-13: the package is ~1 GB and takes about a
# minute; import, restore and boot about four more.
progress_phase 68 ".ldmp round trip"
echo ">> Verifying a .ldmp round trip: pack, import, boot, serve (LDM-#2131)..."
ROUNDTRIP_PORT=$((TEST_PORT + 6))
ROUNDTRIP_OK=true
# LDM-#2372: the env-leak verdict is kept APART from ROUNDTRIP_OK. A leak must
# fail the run, but must not skip the `ldm reset all` check below (LDM-#2118),
# which ROUNDTRIP_OK gates and which is a separate assertion about the product.
ROUNDTRIP_ENV_OK=true
ROUNDTRIP_BOOTED=false
# LDM-#2200: the populated pre_readiness_seconds verdict, kept apart from
# ROUNDTRIP_OK for the same reason as ROUNDTRIP_ENV_OK -- it must fail the run
# without skipping the reset check that ROUNDTRIP_OK gates.
ROUNDTRIP_TIMING_OK=true
ROUNDTRIP_BOOT_WALL=""
# LDM-#2610: the first-boot hold-back verdict, kept apart from ROUNDTRIP_OK for
# the same reason -- it fails the run without skipping the reset check.
ROUNDTRIP_FIRSTBOOT_OK=true

# LDM-#2610: a project's directory, asked of LDM rather than assumed. `ldm
# import` places a project beside the working directory, not under
# LDM_WORKSPACE, and a guessed path failed a check on every platform at
# v2.26.10-pre.2 (LDM-#2372). Prints nothing when LDM does not know it.
ldm_project_dir() {
    "$LDM_CMD" list --json 2>/dev/null | "$VENV_PYTHON" -c 'import json,sys
want = sys.argv[1]
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
print(next((r.get("path") or "" for r in rows if r.get("project") == want), ""))' "$1" 2>/dev/null || true
}

# LDM-#2610: run one first_boot_fixtures.py check and record its verdict in
# ROUNDTRIP_FIRSTBOOT_OK. $1 names what was checked; the rest are its arguments.
# The helper is shared with the PowerShell half, so the two cannot drift.
roundtrip_firstboot_check() {
    local what="$1"
    shift
    local rc=0 out
    out=$("$VENV_PYTHON" "${E2E_SCRIPT_DIR}/first_boot_fixtures.py" "$@" 2>&1) || rc=$?
    printf '%s\n' "$out" | tee -a "$RESULTS_FILE_TMP"
    if [ "$rc" -eq 0 ]; then
        report_ok "✅ ${what} (LDM-#2610)."
    else
        echo "❌ ERROR: ${what} -- not as it should be; the reasons are above (LDM-#2610, exit ${rc})." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_FIRSTBOOT_OK=false
    fi
}

# LDM-#2372: run the shared env-leak checker and record its verdict in
# ROUNDTRIP_ENV_OK, never in ROUNDTRIP_OK. $1 names what was checked; the rest
# are the checker's arguments.
roundtrip_env_check() {
    local what="$1"
    shift
    local rc=0 out
    out=$("$VENV_PYTHON" "${E2E_SCRIPT_DIR}/check_roundtrip_env_leak.py" "$@" 2>&1) || rc=$?
    printf '%s\n' "$out" | tee -a "$RESULTS_FILE_TMP"
    if [ "$rc" -eq 0 ]; then
        report_ok "✅ ${what} carries none of the publisher's rendered environment (LDM-#2370)."
    elif [ "$rc" -eq 1 ]; then
        echo "❌ ERROR: ${what} carries LDM's own rendered environment -- the keys are named above (LDM-#2370)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    else
        # Not a product verdict: the check itself did not run. It is only
        # called when its artefact exists, so there is no skip here.
        echo "❌ ERROR: the env-leak check of ${what} could not run (exit ${rc}). LDM-#2370 was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    fi
}

# LDM-#2240: re-check the disk before the round trip, as LDM-#1430 does before
# the snapshot. The round trip runs late, writes a ~1 GB package, extracts it
# again on import and boots a second stack's database and search data -- the
# second most disk-hungry phase in the script, and the up-front pre-flight says
# little about headroom this far into a run. 5 GB is the snapshot's figure,
# because the package IS a snapshot plus its tar; it is not a measured peak.
# Warn mode, then refuse here, for the snapshot's reason: a named check beats a
# boot that dies of ENOSPC and reads as a product defect.
if ! check_docker_disk 5 "for the .ldmp round trip" warn; then
    echo "❌ ERROR: refusing to start the .ldmp round trip without room to finish it (LDM-#2240)." | tee -a "$RESULTS_FILE_TMP"
    echo "   It packs, imports and boots a second copy of the project; a failure" | tee -a "$RESULTS_FILE_TMP"
    echo "   part-way through would read as an LDM defect rather than a full disk." | tee -a "$RESULTS_FILE_TMP"
    exit 1
fi

# LDM-#2245: stop the source before booting the imported copy.
#
# LDM-#2610: stopped BEFORE packaging, not after. The first-boot fixtures
# below put a fragment collection in deploy/, and a running portal consumes
# deploy/ within seconds -- so it would race `ldm package`. Packaging a
# stopped project was measured working on 2026-12-07 (it starts the database
# for the dump itself).
#
# This is the only point in the suite where two complete Liferay stacks would
# run at once, and it is new in v2.26.6-pre.1 -- every earlier version peaked
# at one. On an 8 GB machine the second stack never became healthy: ten
# consecutive probes at `Health check exceeded timeout (1m0s)`, against a
# first stack that had been ready in 58s.
#
# This is NOT the cause of those failures. LDM-#2247 established that the
# shared Elasticsearch was RED with 17 unassigned primaries, so the restored
# stack was retrying against a cluster that would never go yellow. Reducing
# the peak is still right -- verifying a round trip should not need two
# portals at once -- but it is hygiene, not the fix.
#
# Safe here: nothing in the round trip needs the source RUNNING. The only
# later uses of ${PROJECT_NAME} are the package call, the .ldmp path and an
# error string; the PowerShell twin adds a `docker images` filter, which reads
# image names rather than containers.
#
# A failed stop WARNS rather than failing the run: both stacks up is the old
# behaviour, which is worse but not a verification error.
if [ "$ROUNDTRIP_OK" = true ]; then
    if ROUNDTRIP_STOP_OUT=$("$LDM_CMD" -y stop "$PROJECT_NAME" 2>&1); then
        echo "ℹ  Stopped '${PROJECT_NAME}' so the imported copy boots alone (LDM-#2245)." | tee -a "$RESULTS_FILE_TMP"
    else
        echo "⚠️  Could not stop '${PROJECT_NAME}' before the round trip (LDM-#2245); both stacks will run." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "$ROUNDTRIP_STOP_OUT" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
    fi
fi

# LDM-#2610: what AICA's package carries -- a batch extension, a site
# initializer, a fragment collection in deploy/ and fragment overrides -- so
# the round trip carries it too. LDM's side is asserted: the package holds
# them, the import parks them, the copy's first boot deploys them in order.
# Liferay importing them is the same on every OS and is checked in CI by
# the fragment-override CI harness and the ldm-cx-samples boots.
if [ "$ROUNDTRIP_OK" = true ]; then
    if ! FIXTURE_OUT=$("$VENV_PYTHON" "${E2E_SCRIPT_DIR}/first_boot_fixtures.py" \
            build "${LDM_WORKSPACE}/${PROJECT_NAME}" 2>&1); then
        echo "❌ ERROR: could not build the first-boot fixtures (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "$FIXTURE_OUT" | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_FIRSTBOOT_OK=false
    fi
fi

rm -rf "$ROUNDTRIP_PKG_DIR"
mkdir -p "$ROUNDTRIP_PKG_DIR"

# `--repo` is REQUIRED: with no git origin to resolve, `ldm package` builds the
# snapshot and then refuses without it. The value is only recorded in the
# manifest as `github_repository`, so a synthetic one keeps this offline.
# `--use-latest` is deliberately NOT passed -- it resolves a tag from GitHub
# releases, which would make this a network test.
# LDM-#2208: output CAPTURED, not discarded. These three calls sent stdout and
# stderr to /dev/null, so a round-trip failure after a multi-hour run said only
# THAT it failed. The import failure on Windows PowerShell 5.1 at
# v2.26.6-pre.7 had to be reproduced by hand because of it, and the canned
# "the integrity check is the first suspect" hint below is a guess written when
# the check was authored, not a diagnosis of the run.
if ! ROUNDTRIP_PKG_OUT=$("$LDM_CMD" -y package "$PROJECT_NAME" -o "$ROUNDTRIP_PKG_DIR" \
        --repo ldm-e2e/roundtrip 2>&1); then
    echo "❌ ERROR: 'ldm package' failed, so the round trip could not start (LDM-#2131)." | tee -a "$RESULTS_FILE_TMP"
    printf '%s\n' "--- what 'ldm package' said ---" "$ROUNDTRIP_PKG_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
    ROUNDTRIP_OK=false
fi

ROUNDTRIP_PKG="${ROUNDTRIP_PKG_DIR}/${PROJECT_NAME}.ldmp"
if [ "$ROUNDTRIP_OK" = true ] && [ ! -f "$ROUNDTRIP_PKG" ]; then
    echo "❌ ERROR: 'ldm package' reported success but produced no ${PROJECT_NAME}.ldmp." | tee -a "$RESULTS_FILE_TMP"
    ROUNDTRIP_OK=false
fi
# LDM-#2372: the CAPTURE side of LDM-#2370, checked on the package itself.
# The copy checks further down read the project AFTER restore, and the #2370
# fix strips LDM's keys on restore as well, so on the copy a clean package and
# a dirty one cleaned on import look the same. The checker streams the .ldmp
# to its top-level `meta` and extracts nothing. Here ROUNDTRIP_OK still means
# exactly "the package was produced", which is the artefact this needs.
if [ "$ROUNDTRIP_OK" = true ]; then
    roundtrip_env_check "The package ${PROJECT_NAME}.ldmp" --package "$ROUNDTRIP_PKG"
fi
# LDM-#2359: the package must not carry LDM's own portal-workaround bundle.
# `ldm run` places it in osgi/modules, and v2.26.9's `ldm package` shipped it
# inside AICA's .ldmp, where AICA's release gate refused it as "shipped but not
# built". The same checker streams the .ldmp once, reading the payload's osgi
# block and meta's osgi_modules list, and extracts nothing. It compares against
# the SOURCE project's osgi/modules: with no bundle there to leave out (the
# source's tag is outside every workaround window) a clean package proves
# nothing, and that is reported as SKIPPED, not as a pass. The verdict goes in
# ROUNDTRIP_ENV_OK with the env leak -- both are things a package must not
# carry, and neither may skip the reset check that ROUNDTRIP_OK gates.
if [ "$ROUNDTRIP_OK" = true ]; then
    ROUNDTRIP_BUNDLE_RC=0
    ROUNDTRIP_BUNDLE_OUT=$("$VENV_PYTHON" "${E2E_SCRIPT_DIR}/check_roundtrip_env_leak.py" \
        --package-bundles "$ROUNDTRIP_PKG" "${LDM_WORKSPACE}/${PROJECT_NAME}" 2>&1) || ROUNDTRIP_BUNDLE_RC=$?
    printf '%s\n' "$ROUNDTRIP_BUNDLE_OUT" | tee -a "$RESULTS_FILE_TMP"
    if [ "$ROUNDTRIP_BUNDLE_RC" -eq 0 ]; then
        report_ok "✅ The package ${PROJECT_NAME}.ldmp leaves out LDM's own portal-workaround bundle (LDM-#2359)."
    elif [ "$ROUNDTRIP_BUNDLE_RC" -eq 3 ]; then
        echo "⚠️  SKIPPED (not run): LDM-#2359 was NOT evaluated -- see the reason above. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
    elif [ "$ROUNDTRIP_BUNDLE_RC" -eq 1 ]; then
        echo "❌ ERROR: the package ${PROJECT_NAME}.ldmp carries LDM's own portal-workaround bundle -- named above (LDM-#2359)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    else
        echo "❌ ERROR: the bundle check of ${PROJECT_NAME}.ldmp could not run (exit ${ROUNDTRIP_BUNDLE_RC}). LDM-#2359 was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    fi
fi
# The sidecar checksum is the artefact LDM-#2159 was about: it exists, it is
# correct, and the importer could not read it.
if [ "$ROUNDTRIP_OK" = true ] && [ ! -f "${ROUNDTRIP_PKG}.sha256" ]; then
    echo "❌ ERROR: the package carries no .sha256, so its integrity cannot be verified on import." | tee -a "$RESULTS_FILE_TMP"
    ROUNDTRIP_OK=false
fi

# LDM-#2493 / LDM-#2445: package KINDS. `ldm package --stateless` builds an
# assets-only package -- no database dump, no data/, no osgi/state, no search
# backup -- that declares `package_kind: stateless`. Packed here, while the
# source still exists (it is stopped below), into a directory INSIDE
# ROUNDTRIP_PKG_DIR so the trap cleanup removes it on a killed run too. The
# stateful package above is read as well: a regression that made EVERY package
# stateless would otherwise pass. The stateful read also asserts the manifest
# carries the `container_hostname` KEY (LDM-#2445) -- config-level and
# deliberately presence-only: the value is null for this project, and applying
# it on import is unit-tested. Verdicts go in ROUNDTRIP_ENV_OK, never
# ROUNDTRIP_OK, so none of this stops the round trip below from proceeding.
roundtrip_kind_check() {
    local what="$1"
    shift
    local rc=0 out
    out=$("$VENV_PYTHON" "${E2E_SCRIPT_DIR}/check_roundtrip_env_leak.py" "$@" 2>&1) || rc=$?
    printf '%s\n' "$out" | tee -a "$RESULTS_FILE_TMP"
    if [ "$rc" -eq 0 ]; then
        report_ok "✅ ${what} is the package kind it should be (LDM-#2493/#2445)."
    elif [ "$rc" -eq 1 ]; then
        echo "❌ ERROR: ${what} is not the package kind it should be -- the reason is above (LDM-#2493/#2445)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    else
        echo "❌ ERROR: the package-kind check of ${what} could not run (exit ${rc}). LDM-#2493 was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    fi
}
if [ "$ROUNDTRIP_OK" = true ]; then
    roundtrip_kind_check "The stateful package ${PROJECT_NAME}.ldmp" --stateful-manifest "$ROUNDTRIP_PKG"
fi
if [ "$ROUNDTRIP_OK" = true ]; then
    roundtrip_firstboot_check "The package ${PROJECT_NAME}.ldmp carries the first-boot fixtures, and its fragment overrides once" \
        check-package "$ROUNDTRIP_PKG"
fi
ROUNDTRIP_STATELESS_DIR="${ROUNDTRIP_PKG_DIR}/stateless"
mkdir -p "$ROUNDTRIP_STATELESS_DIR"
if ! ROUNDTRIP_STATELESS_OUT=$("$LDM_CMD" -y package "$PROJECT_NAME" --stateless \
        -o "$ROUNDTRIP_STATELESS_DIR" --repo ldm-e2e/roundtrip 2>&1); then
    echo "❌ ERROR: 'ldm package --stateless' failed (LDM-#2493)." | tee -a "$RESULTS_FILE_TMP"
    printf '%s\n' "--- what 'ldm package --stateless' said ---" "$ROUNDTRIP_STATELESS_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
    ROUNDTRIP_ENV_OK=false
elif [ ! -f "${ROUNDTRIP_STATELESS_DIR}/${PROJECT_NAME}.ldmp" ]; then
    echo "❌ ERROR: 'ldm package --stateless' reported success but produced no ${PROJECT_NAME}.ldmp (LDM-#2493)." | tee -a "$RESULTS_FILE_TMP"
    ROUNDTRIP_ENV_OK=false
else
    roundtrip_kind_check "The --stateless package ${PROJECT_NAME}.ldmp" \
        --stateless-package "${ROUNDTRIP_STATELESS_DIR}/${PROJECT_NAME}.ldmp"
fi
rm -rf "$ROUNDTRIP_STATELESS_DIR"

# `--no-run` and an explicit port: the package carries the SOURCE project's
# port, and that project is still running here -- it is stopped further down,
# immediately before the copy boots (LDM-#2245) -- so an import that booted
# would die on a port conflict. The explicit port is kept regardless of that
# stop: the copy must not depend on the source having gone away. Split so a
# failed import and a failed boot are distinguishable rather than one opaque
# failure.
if [ "$ROUNDTRIP_OK" = true ]; then
    if ! ROUNDTRIP_IMPORT_OUT=$("$LDM_CMD" -y import "$ROUNDTRIP_PKG" "$ROUNDTRIP_PROJECT" \
            --port "$ROUNDTRIP_PORT" --no-run 2>&1); then
        echo "❌ ERROR: 'ldm import' refused a package LDM itself produced (LDM-#2159/#2131)." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "--- what 'ldm import' said ---" "$ROUNDTRIP_IMPORT_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
        # Reported alongside the real error, never instead of it. The checksum
        # is ONE candidate; the lines above say which it actually was.
        echo "   If that names the checksum: 'ldm package' writes '<digest>  <filename>' (LDM-#2159)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_OK=false
    fi
fi

# LDM-#2639 / #2610: before the boot, because after it "the marker was cleared"
# cannot tell a cleared marker from one that was never set -- which is exactly
# what a local import produced until #2639.
if [ "$ROUNDTRIP_OK" = true ]; then
    roundtrip_firstboot_check "The local import marked '${ROUNDTRIP_PROJECT}' for a first boot and parked its extensions" \
        check-import "$(ldm_project_dir "$ROUNDTRIP_PROJECT")"
fi

# LDM-#2610: the same package imported by REPOSITORY URL, the path
# `ldm quickstart` takes once it has resolved a template -- the GitHub release
# lookup, the asset downloads and the checksum. It needs the internet and a
# release this suite does not own, so `LDM_GITHUB_API_URL` points the lookup at
# scripts/fake_github_release.py on loopback instead. `--no-run`: the boot is
# the local copy's job below; this asserts the download and the import.
#
# `ldm quickstart` itself is not run: its templates come from
# ~/.ldm_templates.json, and this suite must not write the user's home.
ROUNDTRIP_URL_PROJECT="${PROJECT_NAME}-urlimport"
if [ "$ROUNDTRIP_OK" = true ]; then
    URL_DIR="${ROUNDTRIP_PKG_DIR}/fake-release"
    mkdir -p "$URL_DIR"
    "$VENV_PYTHON" "${E2E_SCRIPT_DIR}/fake_github_release.py" "$ROUNDTRIP_PKG" ldm-e2e/roundtrip \
        --port-file "${URL_DIR}/port" --log "${URL_DIR}/requests.log" &
    URL_SERVER_PID=$!
    # Up to 30s: an interpreter's first start on a busy machine can take a
    # while (a 10s wait failed once on macOS for v2.28.0-pre.1).
    for _ in $(seq 1 150); do
        [ -s "${URL_DIR}/port" ] && break
        sleep 0.2
    done
    if [ ! -s "${URL_DIR}/port" ]; then
        echo "❌ ERROR: the fake release server did not start, so the import by URL was NOT evaluated (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_FIRSTBOOT_OK=false
    else
        URL_API="http://127.0.0.1:$(cat "${URL_DIR}/port")"
        if ! URL_IMPORT_OUT=$(LDM_GITHUB_API_URL="$URL_API" "$LDM_CMD" -y import \
                https://github.com/ldm-e2e/roundtrip "$ROUNDTRIP_URL_PROJECT" \
                --port $((TEST_PORT + 7)) --no-run 2>&1); then
            echo "❌ ERROR: 'ldm import <repository-url>' failed against a release LDM itself packed (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "--- what 'ldm import' said ---" "$URL_IMPORT_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
            ROUNDTRIP_FIRSTBOOT_OK=false
        else
            # The import must have come HERE: a lookup that went to the real
            # GitHub would 404 on this repository and could still succeed by
            # some other route, which would make the check vacuous.
            URL_MISSING=""
            for want in "GET /repos/ldm-e2e/roundtrip/releases/latest" \
                        "GET /assets/${PROJECT_NAME}.ldmp" \
                        "GET /assets/${PROJECT_NAME}.ldmp.sha256"; do
                grep -qxF "$want" "${URL_DIR}/requests.log" || URL_MISSING="${URL_MISSING} '${want}'"
            done
            if [ -n "$URL_MISSING" ]; then
                echo "❌ ERROR: the import by URL never asked the fake release for:${URL_MISSING} (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
                ROUNDTRIP_FIRSTBOOT_OK=false
            else
                report_ok "✅ 'ldm import <repository-url>' looked up the release, downloaded the package and its checksum, and imported it (LDM-#2610)."
            fi
            roundtrip_firstboot_check "The import by URL marked '${ROUNDTRIP_URL_PROJECT}' for a first boot and parked its extensions" \
                check-import "$(ldm_project_dir "$ROUNDTRIP_URL_PROJECT")"
        fi
    fi
    kill "$URL_SERVER_PID" 2>/dev/null || true
    wait "$URL_SERVER_PID" 2>/dev/null || true
    URL_PROJECT_DIR=$(ldm_project_dir "$ROUNDTRIP_URL_PROJECT")
    "$LDM_CMD" -y rm "$ROUNDTRIP_URL_PROJECT" --delete >/dev/null 2>&1 || true
    if [ -n "$URL_PROJECT_DIR" ] && [ -d "$URL_PROJECT_DIR" ]; then
        rm -rf "$URL_PROJECT_DIR"
    fi
fi

if [ "$ROUNDTRIP_OK" = true ]; then
    # LDM-#2200: timed, so the span LDM records can be reconciled with it.
    ROUNDTRIP_BOOT_T0=$(date +%s)
    if ! ROUNDTRIP_BOOT_OUT=$("$LDM_CMD" -y run "$ROUNDTRIP_PROJECT" --port "$ROUNDTRIP_PORT" 2>&1); then
        echo "❌ ERROR: the imported project did not boot (LDM-#2131)." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "--- what 'ldm run' said ---" "$ROUNDTRIP_BOOT_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_OK=false
    else
        ROUNDTRIP_BOOTED=true
        ROUNDTRIP_BOOT_WALL=$(( $(date +%s) - ROUNDTRIP_BOOT_T0 ))
    fi
fi

# LDM-#2610: the copy's first boot held the fixtures back and deployed them,
# in order, once the portal was ready. Read from what 'ldm run' printed and
# from the copy's tree afterwards.
if [ "$ROUNDTRIP_BOOTED" = true ]; then
    printf '%s\n' "$ROUNDTRIP_BOOT_OUT" > "${ROUNDTRIP_PKG_DIR}/copy-run.txt"
    roundtrip_firstboot_check "The copy's first boot held back the batch, fragment collection and site initializer, then deployed them in order" \
        check-boot "$(ldm_project_dir "$ROUNDTRIP_PROJECT")" "${ROUNDTRIP_PKG_DIR}/copy-run.txt"
    # LDM-#2610: Liferay itself read the static extension and the .config. Both
    # are processed while the portal starts, so their log lines are there by
    # the time 'ldm run' returns -- measured on 2026-12-07: 'STARTED
    # ldmverifystatic_<version>', and the interpolation plugin's 'Replaced
    # value of configuration property ... for PID <the .config's PID>'.
    docker logs "$ROUNDTRIP_PROJECT" > "${ROUNDTRIP_PKG_DIR}/copy-portal.log" 2>&1 || true
    roundtrip_firstboot_check "Liferay registered the static extension and applied the .config from osgi/configs" \
        check-log "${ROUNDTRIP_PKG_DIR}/copy-portal.log"
fi

# Serving is the assertion. `ldm run` returning 0 already means LDM believes it
# is ready; this asks the portal itself, independently, which is the whole
# difference between "the command succeeded" and "the demo works".
#
# LDM-#2541: retried for up to ROUNDTRIP_SERVE_BUDGET seconds, and a failure
# carries its own evidence -- the port mapping Docker holds and a verbose curl
# -- so the next '000' can be told apart from a refused port or a hung render
# without a re-run.
ROUNDTRIP_SERVE_BUDGET=180
if [ "$ROUNDTRIP_OK" = true ]; then
    ROUNDTRIP_URL="http://localhost:${ROUNDTRIP_PORT}/c/portal/layout"
    ROUNDTRIP_STATUS=$(http_status_until_serving "$ROUNDTRIP_URL" "$ROUNDTRIP_SERVE_BUDGET" 10)
    case "$ROUNDTRIP_STATUS" in
        200 | 302)
            report_ok "✅ .ldmp round trip verified: packed, imported as '${ROUNDTRIP_PROJECT}', booted and serving HTTP ${ROUNDTRIP_STATUS} on ${ROUNDTRIP_PORT} (LDM-#2131)."
            ;;
        *)
            echo "❌ ERROR: the imported project booted but does not serve -- HTTP '${ROUNDTRIP_STATUS}' on port ${ROUNDTRIP_PORT} (LDM-#2131)." | tee -a "$RESULTS_FILE_TMP"
            {
                echo "   Retried for ${ROUNDTRIP_SERVE_BUDGET}s; the last status was '${ROUNDTRIP_STATUS}' (LDM-#2541)."
                echo "--- docker port ${ROUNDTRIP_PROJECT} ---"
                docker port "$ROUNDTRIP_PROJECT" 2>&1 || true
                if command -v curl >/dev/null 2>&1; then
                    echo "--- curl -sv --max-time 10 ${ROUNDTRIP_URL} ---"
                    curl -sv --max-time 10 -o /dev/null "$ROUNDTRIP_URL" 2>&1 || true
                else
                    echo "--- curl is not installed; no verbose probe ---"
                fi
                echo "--- end ---"
            } | tee -a "$RESULTS_FILE_TMP"
            ROUNDTRIP_OK=false
            ;;
    esac
fi

# LDM-#2372: the RESTORE side -- the copy must not carry the PUBLISHER'S
# rendered environment.
#
# LDM-#2370: `ldm package` captured every LIFERAY_* key of the source's
# rendered compose -- the virtual host, the log4j file, the upgrade flag --
# into the package's custom_env, and import replayed them as if the publisher
# had declared them. Source and copy both run on localhost here, so a leaked
# virtual host has the value the copy would render anyway and the serve check
# above passes regardless. The shared checker asserts the two things that are
# visible whatever the host: no key duplicated in the copy's liferay
# environment, and no LDM-rendered key in the copy's custom_env.
# The suite declares only TEST_SECRET via `ldm config env`, which LDM never
# renders, so a duplicate here is never the source's own doing.
#
# Run whenever the copy BOOTED, even if it then failed to serve, because the
# compose file it reads is the one `ldm run` rendered. Before the state
# capture and reset below, which tear the stack down.
#
# The copy's directory is asked of LDM, not assumed. `ldm import` places a
# project where `detect_project_path` resolves it -- beside the working
# directory, not under LDM_WORKSPACE -- and a guessed path made this check
# exit 4 on every platform at v2.26.10-pre.2 (LDM-#2372).
if [ "$ROUNDTRIP_BOOTED" = true ]; then
    ROUNDTRIP_COPY_DIR=$("$LDM_CMD" list --json 2>/dev/null | "$VENV_PYTHON" -c 'import json,sys
want = sys.argv[1]
try:
    rows = json.load(sys.stdin)
except Exception:
    rows = []
print(next((r.get("path") or "" for r in rows if r.get("project") == want), ""))' "$ROUNDTRIP_PROJECT" 2>/dev/null || true)
    if [ -z "$ROUNDTRIP_COPY_DIR" ]; then
        echo "❌ ERROR: 'ldm list --json' did not report a path for '${ROUNDTRIP_PROJECT}', so its env-leak check could not run. LDM-#2370 was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_ENV_OK=false
    else
        roundtrip_env_check "The imported copy '${ROUNDTRIP_PROJECT}'" "$ROUNDTRIP_COPY_DIR"
    fi
fi

# LDM-#2200: a POPULATED pre_readiness_seconds, asserted end to end.
#
# Every other boot in this suite is `ldm run --no-wait` followed by `ldm wait`,
# and `cmd_wait` passes no total_start, so the span it records is null --
# correctly (LDM-#2199). The branch that computes a real span,
# `start_time - float(total_start)` in runtime/readiness.py, is reached only by
# a plain `ldm run`, which passes the pipeline context's total_start. This is
# the suite's one such boot, so it is the only place that branch can be seen
# producing a figure from a real Liferay.
#
# Asserted: the boot recorded status "ready", pre_readiness_seconds is a
# positive number, and pre_readiness_seconds + elapsed_seconds (the readiness
# wait) does not exceed the wall-clock time this script measured around the
# command. It may be well UNDER it -- work after readiness (headless patches,
# held-back site initializers) and interpreter start are outside both figures
# -- so no lower bound is asserted. The 2 s of slack covers whole-second
# `date` readings; elapsed_seconds is truncated, so it never adds to the sum.
#
# Only in a full verification: the round trip is not in the boundary slice, so
# this runs once per release cycle rather than once per pull request.
# Named so it can be exercised without a full E2E run.
check_roundtrip_pre_readiness() {
    local status_file="$1" wall="$2"
    "$VENV_PYTHON" -c '
import json, sys
path, wall = sys.argv[1], int(sys.argv[2])
try:
    with open(path, encoding="utf-8") as fh:
        st = json.load(fh)
except (OSError, ValueError) as exc:
    print("ERROR: could not read %s (%s); LDM writes it on every boot that waits for readiness." % (path, exc))
    sys.exit(1)
status = st.get("status")
pre = st.get("pre_readiness_seconds")
elapsed = st.get("elapsed_seconds")
print("   recorded: status=%r pre_readiness_seconds=%r elapsed_seconds=%r; measured wall clock %ss" % (status, pre, elapsed, wall))
if status != "ready":
    print("ERROR: the boot recorded status %r, expected ready." % (status,))
    sys.exit(1)
def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)
if not is_num(pre) or pre <= 0:
    print("ERROR: a plain ldm run recorded pre_readiness_seconds as %r; it passes total_start, so it must be a positive number (LDM-#2181/#2200)." % (pre,))
    sys.exit(1)
if not is_num(elapsed) or elapsed < 0:
    print("ERROR: elapsed_seconds is %r, not a duration." % (elapsed,))
    sys.exit(1)
if pre + elapsed > wall + 2:
    print("ERROR: pre_readiness_seconds + elapsed_seconds = %.1fs, more than the %ss the command took; the figures do not reconcile with the wall clock (LDM-#2181)." % (pre + elapsed, wall))
    sys.exit(1)
' "$status_file" "$wall"
}

if [ "$ROUNDTRIP_OK" = true ]; then
    echo ">> Verifying the round trip's plain 'ldm run' recorded the span before readiness (LDM-#2200)..."
    if [ -z "${ROUNDTRIP_COPY_DIR:-}" ] || [ -z "$ROUNDTRIP_BOOT_WALL" ]; then
        echo "❌ ERROR: the imported copy's directory or boot time is unknown, so pre_readiness_seconds could not be checked. LDM-#2200 was NOT evaluated and this is not a skip." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_TIMING_OK=false
    else
        PRE_READINESS_RC=0
        PRE_READINESS_OUT=$(check_roundtrip_pre_readiness \
            "${ROUNDTRIP_COPY_DIR}/.liferay-docker/startup-status.json" "$ROUNDTRIP_BOOT_WALL" 2>&1) \
            || PRE_READINESS_RC=$?
        printf '%s\n' "$PRE_READINESS_OUT" | tee -a "$RESULTS_FILE_TMP"
        if [ "$PRE_READINESS_RC" -eq 0 ]; then
            report_ok "✅ A plain 'ldm run' recorded a positive pre_readiness_seconds that reconciles with the wall clock (LDM-#2200)."
        else
            echo "❌ ERROR: the round trip's 'ldm run' did not record a usable pre_readiness_seconds (LDM-#2200)." | tee -a "$RESULTS_FILE_TMP"
            ROUNDTRIP_TIMING_OK=false
        fi
    fi
fi

# LDM-#2610: a custom host name with SSL. Every other boot in this suite is
# localhost over HTTP, so the hosts-file write, the certificate and the SSL
# proxy route -- what AICA's quickstart (`--host-name aica.demo`) depends on,
# and where Windows differs most -- had never run. The copy is reconfigured
# in place: one restart, no extra boot.
#
# A `.test` name, not `*.localhost`: those resolve without an entry
# (LDM-#2513), which would skip the very write this checks. Writing the hosts
# file needs elevation. Non-interactive on macOS/Linux, LDM tries `sudo -n`
# and, when that is refused, exits 6 naming the command (LDM-#2517) -- so an
# unelevated run is reported as SKIPPED, never hung on a password and never
# passed. On Windows and WSL LDM raises a UAC prompt; approve it.
#
# The HTTPS probe trusts mkcert's own CA and nothing else, so it also proves
# the certificate was issued locally for this host.
#
# It does not follow redirects: a 302 is a pass in itself, and following one
# to a URL Liferay built for another port would turn a pass into a failure.
# A connection failure prints "000 <reason>", so the report says WHY nothing
# answered -- a bare 000 cost a diagnosis on v2.27.2-pre.4.
https_status_until_serving() {
    local url="$1" cafile="$2" budget="${3:-180}" pause="${4:-10}"
    local deadline status
    deadline=$(($(date +%s) + budget))
    while :; do
        status=$("$VENV_PYTHON" - "$url" "$cafile" <<'PYEOF' 2>/dev/null || echo "000"
import ssl, sys, urllib.error, urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


ctx = ssl.create_default_context(cafile=sys.argv[2])
opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=ctx))
try:
    with opener.open(sys.argv[1], timeout=30) as response:
        print(response.status)
except urllib.error.HTTPError as exc:
    print(exc.code)
except Exception as exc:
    print("000", f"{type(exc).__name__}: {exc}")
PYEOF
)
        case "${status%% *}" in 200 | 302) break ;; esac
        [ "$(date +%s)" -ge "$deadline" ] && break
        sleep "$pause"
    done
    echo "$status"
}
ROUNDTRIP_SSL_HOST="ldmrt${TEST_PORT}.test"
ROUNDTRIP_SSL_WRITTEN=false
if grep -qi microsoft /proc/version 2>/dev/null; then
    ROUNDTRIP_HOSTS_FILE="/mnt/c/Windows/System32/drivers/etc/hosts"
else
    ROUNDTRIP_HOSTS_FILE="/etc/hosts"
fi
if [ "$ROUNDTRIP_OK" = true ] && [ "$ROUNDTRIP_BOOTED" = true ]; then
    progress_phase 96 "Custom host with SSL"
    echo ">> Verifying a custom host name with SSL on the copy (LDM-#2610)..."
    if ! command -v mkcert >/dev/null 2>&1; then
        echo "⚠️  SKIPPED (not run): mkcert is not installed, so a host with SSL cannot be served. LDM-#2610's SSL check was NOT evaluated. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
    else
        # Stopped first: `ldm -y run` on a RUNNING project is the documented
        # idempotent no-op (exit 5) and applies nothing -- observed here on
        # 2026-12-07 before this stop was added.
        "$LDM_CMD" -y stop "$ROUNDTRIP_PROJECT" >/dev/null 2>&1 || true
        SSL_RC=0
        SSL_OUT=$("$LDM_CMD" -y run "$ROUNDTRIP_PROJECT" --host-name "$ROUNDTRIP_SSL_HOST" --ssl 2>&1) || SSL_RC=$?
        if [ "$SSL_RC" -eq 6 ]; then
            # The refusal is itself LDM-#2517's contract: exit 6 AND the command.
            if printf '%s' "$SSL_OUT" | grep -qF "$ROUNDTRIP_HOSTS_FILE"; then
                echo "⚠️  SKIPPED (not run): writing ${ROUNDTRIP_HOSTS_FILE} needs elevation this run does not have; LDM exited 6 and named the command (LDM-#2517). LDM-#2610's SSL check was NOT evaluated. This is not a pass." | tee -a "$RESULTS_FILE_TMP"
            else
                echo "❌ ERROR: LDM exited 6 for the hosts write but did not name ${ROUNDTRIP_HOSTS_FILE} (LDM-#2517)." | tee -a "$RESULTS_FILE_TMP"
                printf '%s\n' "--- what 'ldm run' said ---" "$SSL_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
                ROUNDTRIP_FIRSTBOOT_OK=false
            fi
        elif [ "$SSL_RC" -ne 0 ]; then
            echo "❌ ERROR: reconfiguring the copy with --host-name ${ROUNDTRIP_SSL_HOST} --ssl failed (exit ${SSL_RC}, LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
            printf '%s\n' "--- what 'ldm run' said ---" "$SSL_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
            ROUNDTRIP_FIRSTBOOT_OK=false
        else
            if grep -Eq "^127\.0\.0\.1[[:space:]]+${ROUNDTRIP_SSL_HOST//./\\.}([[:space:]]|$)" "$ROUNDTRIP_HOSTS_FILE"; then
                ROUNDTRIP_SSL_WRITTEN=true
                report_ok "✅ LDM wrote ${ROUNDTRIP_SSL_HOST} into ${ROUNDTRIP_HOSTS_FILE} (LDM-#2610)."
            else
                echo "❌ ERROR: 'ldm run' succeeded but ${ROUNDTRIP_HOSTS_FILE} has no entry for ${ROUNDTRIP_SSL_HOST} (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
                ROUNDTRIP_FIRSTBOOT_OK=false
            fi
            SSL_CA="$(mkcert -CAROOT 2>/dev/null)/rootCA.pem"
            # The proxy's PUBLISHED port, read now, not an assumed 443: the
            # Custom SSL Port check moved it (to $SSL_TEST_PORT) and it is only
            # put back by the EXIT trap. Probing 443 found nothing there on
            # v2.27.2-pre.4 -- the first platform to evaluate this step.
            SSL_PROXY_PORT=$(docker inspect liferay-proxy-global \
                --format '{{(index (index .NetworkSettings.Ports "443/tcp") 0).HostPort}}' 2>/dev/null || true)
            SSL_URL="https://${ROUNDTRIP_SSL_HOST}:${SSL_PROXY_PORT:-443}"
            SSL_STATUS=$(https_status_until_serving "${SSL_URL}/c/portal/layout" "$SSL_CA" 180 10)
            case "${SSL_STATUS%% *}" in
                200 | 302)
                    report_ok "✅ The copy serves HTTP ${SSL_STATUS} at ${SSL_URL}, with a certificate from the local CA, through the SSL proxy (LDM-#2610)."
                    ;;
                *)
                    echo "❌ ERROR: ${SSL_URL} answered '${SSL_STATUS}', not 200/302, within 180s (LDM-#2610)." | tee -a "$RESULTS_FILE_TMP"
                    ROUNDTRIP_FIRSTBOOT_OK=false
                    ;;
            esac
        fi
    fi
fi

# LDM-#2221: captured BEFORE the removal below, which is the whole point.
# A failed boot, or a portal that never answers, leaves containers whose STATE
# says why -- oom-killed, the health status, the failing streak and the
# healthcheck's own output. None of that is in `docker logs`, and none of it
# survives `ldm rm`.
if [ "$ROUNDTRIP_OK" != true ]; then
    {
        echo ""
        echo "--- ROUND TRIP CONTAINER STATE (captured before cleanup) ---"
    } >> "$RESULTS_FILE_TMP"
    capture_container_diagnostics \
        "${ROUNDTRIP_PROJECT}" "${ROUNDTRIP_PROJECT}-db" \
        "${ROUNDTRIP_PROJECT}-derivedsvc" "${ROUNDTRIP_PROJECT}-syntheticsvc"
fi

# LDM-#2118 / #2131: `ldm reset <project> all` removes the database volume.
#
# Before #2118 it reported success and left `<project>-db-db-data` behind, so
# the next start booted the old data. The round-trip project is the one place
# this is cheap: it is disposable, and it has just booted its own PostgreSQL,
# so the volume is real rather than staged. Placed AFTER the state capture
# above, because the reset tears the stack down.
#
# Only when the round trip passed. No volume means there is nothing to
# assert, which is reported as SKIPPED, never as a pass.
if [ "$ROUNDTRIP_OK" = true ]; then
    RESET_VOLUME="${ROUNDTRIP_PROJECT}-db-db-data"
    if [ -z "$(docker volume ls -q -f "name=^${RESET_VOLUME}$")" ]; then
        echo "⚠️  SKIPPED (not run): ${RESET_VOLUME} does not exist, so 'ldm reset all' was NOT evaluated. This is not a pass (LDM-#2118)." | tee -a "$RESULTS_FILE_TMP"
    elif ! RESET_OUT=$("$LDM_CMD" -y reset "$ROUNDTRIP_PROJECT" all 2>&1); then
        echo "❌ ERROR: 'ldm reset ${ROUNDTRIP_PROJECT} all' failed (LDM-#2118)." | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "--- what 'ldm reset' said ---" "$RESET_OUT" "--- end ---" | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_OK=false
    elif [ -n "$(docker volume ls -q -f "name=^${RESET_VOLUME}$")" ]; then
        echo "❌ ERROR: 'ldm reset ${ROUNDTRIP_PROJECT} all' reported success and left the database volume ${RESET_VOLUME} (LDM-#2118)." | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_OK=false
    else
        report_ok "✅ 'ldm reset all' removed the database volume ${RESET_VOLUME} (LDM-#2118)."
    fi
fi

# Removed whether or not it passed: ~1 GB per run, across six environments.
# LDM-#2610: --clean-hosts, and when this run wrote a hosts entry it must be
# gone afterwards -- a verification that leaves the machine's hosts file
# changed is not one to run six times.
"$LDM_CMD" -y rm "$ROUNDTRIP_PROJECT" --delete --clean-hosts >/dev/null 2>&1 || true
rm -rf "${LDM_WORKSPACE:?}/${ROUNDTRIP_PROJECT}" "$ROUNDTRIP_PKG_DIR"
if [ "$ROUNDTRIP_SSL_WRITTEN" = true ]; then
    # LDM-#2648: LDM now waits for the elevated Windows edit and reports its
    # exit code, so the entry must be gone the moment 'ldm rm' returns -- and
    # so must its extension subdomains (syntheticsvc.<host> outlived the
    # v2.27.2-pre.5 Windows run, because only unresolved ones were removed).
    if RT_HOSTS_LEFT=$(grep -E "^127\.0\.0\.1[[:space:]]+([^[:space:]]+\.)?${ROUNDTRIP_SSL_HOST//./\\.}([[:space:]]|$)" "$ROUNDTRIP_HOSTS_FILE"); then
        echo "❌ ERROR: 'ldm rm --clean-hosts' left entries for ${ROUNDTRIP_SSL_HOST} in ${ROUNDTRIP_HOSTS_FILE} (LDM-#2610/#2648):" | tee -a "$RESULTS_FILE_TMP"
        printf '%s\n' "$RT_HOSTS_LEFT" | sed 's/^/     /' | tee -a "$RESULTS_FILE_TMP"
        ROUNDTRIP_FIRSTBOOT_OK=false
    else
        report_ok "✅ 'ldm rm --clean-hosts' removed ${ROUNDTRIP_SSL_HOST} from ${ROUNDTRIP_HOSTS_FILE} (LDM-#2610)."
    fi
fi

# LDM-#2372: an env leak fails the run too, but only here, after the reset
# check has had its turn. So does an LDM-#2359 bundle in the package.
if [ "$ROUNDTRIP_OK" != true ] || [ "$ROUNDTRIP_ENV_OK" != true ] \
   || [ "$ROUNDTRIP_TIMING_OK" != true ] || [ "$ROUNDTRIP_FIRSTBOOT_OK" != true ]; then
    exit 1
fi


fi # LDM-#1975 end section: extras


# Final
progress_phase 98 "Final status"
log_and_run "Checking Status" "$LDM_CMD" -y status

# Clean up any potential orphans from the run
"$LDM_CMD" -y system prune >/dev/null 2>&1 || true

if [ "$LDM_E2E_SECTIONS" = "all" ]; then
    echo -e "\n🎯 ALL E2E VERIFICATIONS PASSED!"
else
    echo -e "\n🎯 E2E SECTIONS PASSED: ${LDM_E2E_SECTIONS} (PARTIAL RUN)"
fi

# LDM-#2761: the only place this is set. The EXIT trap records a pass only
# when it is true, so a run that is killed or falls out early cannot.
E2E_REACHED_END=true
