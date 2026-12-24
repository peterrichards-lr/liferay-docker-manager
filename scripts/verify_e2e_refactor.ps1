# Comprehensive E2E Binary Verification for LDM (Windows Native PowerShell)
#
# LDM-#1529: `param` MUST be the first statement -- comments may precede it,
# code may not. PowerShell's PARSER accepts a later param block (and so does
# PSScriptAnalyzer), but the runtime rejects it, so a misplacement is invisible
# until the script is actually run on Windows.
# LDM-#2214: -KeepPulled opts out of reaping the images this run pulled and
# the volumes it created. The reap is on by default; see the inventory
# snapshot below for why the diff makes that safe where a machine-wide prune
# would not be.
param([switch]$AllowVersionMismatch, [switch]$KeepPulled, [switch]$Keep)

# LDM-#2241: an unrecognised argument is REFUSED, not ignored.
#
# Measured with pwsh 7.6.7, invoking this script with -File:
#
#   -keep      -> binds KeepPulled = True by PREFIX ABBREVIATION, exit 0
#   -Keep      -> binds KeepPulled = True, exit 0
#   keep       -> lands in $args, ignored, exit 0
#   -nonsense  -> lands in $args, ignored, exit 0
#
# So this half had the bash half's silent-ignore defect AND a sharper one:
# PowerShell resolves an unambiguous prefix to the full parameter name, so a
# mistyped -keep silently switched on an UNRELATED flag. Declaring [switch]
# $Keep removes that collision, because an exact match beats a prefix.
#
# LDM-#2262: -Keep is the twin of the bash half's -k/--keep (KEEP_ARTIFACTS).
# It guards the same teardown the bash half guards -- global infrastructure,
# the project removal, the built-image sweep, the pulled-image reap and the
# workspace removal -- so a failed run's containers and project survive for
# inspection. A re-run cannot recreate them: it draws a new random TEST_PORT
# and a fresh project. The LDM-#1383 artefacts are still removed, as they are
# in the bash half, because a leftover Docker context pointing at TEST-NET-1
# makes every later `ldm list` block on an SSH timeout.
#
# The bash half also refuses --keep with --prune-after. This half has no
# -PruneAfter, so there is no contradiction to refuse here.
if ($args.Count -gt 0) {
    Write-Host "[ERROR] unknown argument(s): $($args -join ', ')" -ForegroundColor Red
    Write-Host "   Accepted: -Keep, -KeepPulled, -AllowVersionMismatch" -ForegroundColor Red
    Write-Host "   Nothing has run yet, so nothing was lost -- fix the argument and re-run." -ForegroundColor Red
    exit 1
}

# Target: Verifies the INSTALLED binary, not the source code.
# Optimized for Windows Native.

# LDM-#1011: version this script itself (kept in sync with ldm_core/constants.py
# by scripts/release.py on every bump) so a locally-held copy can be checked
# against what actually shipped, rather than guessing from a file mtime -- git
# checkout/pull doesn't preserve original commit timestamps.
# LDM_MAGIC_VERSION: 2.28.1
$SCRIPT_VERSION = "2.28.1"

# LDM-#1058: extracted into a named function (still in this same file -- the
# real verification workflow copies just this one file onto test rigs with
# no git checkout and no accompanying lib/ directory, see #1049, so
# dot-sourcing a separate file would break that) so it can be tested in
# isolation (see ldm_core/tests/test_verify_scripts.py) without needing a
# full E2E Docker/ldm run. This logic has had 3 real bugs this cycle already
# (#1047, #1049, #1058).
function Get-VersionBannerLines {
    param(
        [string]$ScriptVersion,
        [string]$LdmVer
    )
    $lines = @(
        "Version:   $LdmVer"
        "Script Ver: $ScriptVersion"
    )
    if ($LdmVer -match '(\d+\.\d+\.\d+(-[a-zA-Z0-9.]+)?)') {
        $installedVersion = $Matches[1]
        if ($installedVersion -ne $ScriptVersion) {
            # LDM-#1049: the real verification workflow copies this script
            # onto plain test rigs with no git checkout at all (upgrade the
            # target machine via `ldm system upgrade --beta`, copy the script
            # over, run it) -- `git checkout` is useless advice there. A raw-
            # file download keyed to the installed binary's own version needs
            # no git and resolves correctly whether that binary is stable or
            # pre-release.
            #
            # LDM-#1613: for a `-pre.N` binary that key must be the RELEASE
            # BRANCH, not the tag. Tags are immutable under the Burn Rule, so
            # a harness fix landed after the tag was cut is unreachable from
            # the tag URL forever -- the hint would serve the broken script
            # for ever. Hit for real on #1610/#1612: the PowerShell 5.1 parse
            # fix was on release/v2.21.0 and master, but v2.21.0-pre.2
            # contained none of it. release/vX.Y.Z is the only ref carrying
            # both the fix and the matching SCRIPT_VERSION stamp that
            # sync_compatibility.py requires. A stable version's tag is
            # immutable BY DESIGN -- it is exactly what shipped -- so that
            # case keeps the tag, which also matters because release/vX.Y.Z is
            # deleted once the version is promoted: the branch exists exactly
            # while `-pre.N` builds are in flight, which is exactly when this
            # hint is reached.
            #
            # raw.githubusercontent.com resolves a slashed ref in this
            # position (verified: 200 for a `fix/...` branch);
            # scripts/manage_target_nodes.py already relies on the same
            # `release/vX.Y.Z` URL form.
            #
            # Kept in functional parity with the `repull_ref` case statement
            # in verify_e2e_refactor.sh (cross-platform parity is a hard rule).
            if ($installedVersion -like '*-pre.*') {
                $repullRef = "release/v" + (($installedVersion -split '-pre\.')[0])
            } else {
                $repullRef = "v$installedVersion"
            }
            $lines += @(
                "ERROR: this script (v$ScriptVersion) does not match the installed ldm binary (v$installedVersion)."
                "  Refusing to run: the report would claim to verify one version while exercising another."
                "  Re-pull this script: Invoke-WebRequest -Uri `"https://raw.githubusercontent.com/peterrichards-lr/liferay-docker-manager/$repullRef/scripts/verify_e2e_refactor.ps1`" -OutFile `"scripts\verify_e2e_refactor.ps1`""
            )
        }
    }
    return $lines
}

$env:PYTHONUTF8 = 1
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# LDM-#1465: also switch the CONSOLE CODE PAGE, which the two lines above do
# not.
#
# They were already present in v2.18.0-pre.11 and were not enough: that run's
# saved report contained zero non-ASCII bytes -- box borders, status glyphs and
# project names alike had been flattened to "?".
#
# The distinction is the layer:
#
#   [Console]::OutputEncoding  how PowerShell DECODES what a child process wrote
#   chcp                       the code page the child process WRITES INTO
#
# On a non-UTF-8 code page (437 and 1252 are the common defaults) the Windows
# console can substitute unrepresentable characters at write time, before
# PowerShell decodes anything -- so no amount of decoding configuration
# recovers them. `chcp 65001` is the only lever for that layer.
#
# The previous code page is restored on exit: this changes the user's console,
# not just this script's view of it.
$script:PreviousCodePage = $null
try {
    $chcpOut = & chcp.com 2>$null
    if ($chcpOut -match '(\d+)\s*$') { $script:PreviousCodePage = $Matches[1] }
    & chcp.com 65001 *> $null
} catch {
    Write-Host "[WARNING] Could not switch the console to UTF-8 (code page 65001);"
    Write-Host "          non-ASCII output may be recorded as '?' (LDM-#1465)."
}
$ErrorActionPreference = "Continue"
$PSNativeCommandUseErrorActionPreference = $false
$TEST_PORT = "8082"
if ($env:LDM_TEST_PORT) { $TEST_PORT = $env:LDM_TEST_PORT }
# LDM-#2135: this was READ in four places and assigned in none, so every
# reader got an empty string. The finalizer excluded nothing and counted
# the run's own project as somebody else's, skipping the shared teardown on
# every run; the two LDM-#1944 checks watched "<workspace>\routes" instead
# of the project directory and had therefore never run on Windows at all;
# and the LDM-#2084 image sweep filtered on "reference=-*", matching
# nothing. The literal below is the one the script already passes to
# `ldm rm`, and a test asserts the two agree so they cannot drift.
$PROJECT_NAME = "ldm-smoke-test"
$TARGET_TEST_NODE = "e2e-target-${TEST_PORT}"
$ANNOUNCE_TEST_NODE = "announce-node-${TEST_PORT}"
$ANNOUNCE_TEST_PROJ = "announce-proj-${TEST_PORT}"
$SSHFAIL_TEST_NODE = "sshfail-node-${TEST_PORT}"
$SSHFAIL_TEST_PROJ = "sshfail-proj-${TEST_PORT}"
$PORTCONFLICT_PROJ = "portconflict-${TEST_PORT}"
$PORT_HOLDER = "ldm-e2e-port-holder-${TEST_PORT}"
$LDMP_REFUSAL_PROJECT = "ldmp-refusal-${TEST_PORT}"
$PORTLESS_PROJECT = "portless-redirect-${TEST_PORT}"
# LDM-#2131: the round trip's project, named here so the finalizer can
# remove it if the run is killed part-way. Its PACKAGE directory is named
# further down, immediately after $LDM_WORKSPACE exists -- see LDM-#2197.
$ROUNDTRIP_PROJECT = "${PROJECT_NAME}-roundtrip"
$CLOUD_IMPORT_PROJECT = "cloud-import-${TEST_PORT}"
$CLOUD_NOID_PROJECT = "cloud-noid-${TEST_PORT}"
$PRODUCT_PIN_PROJECT = "product-pin-${TEST_PORT}"
$LINKED_WS_PROJECT = "linked-ws-${TEST_PORT}"
# Kibana publishes this host port unconditionally (composer.py
# _build_kibana_service). It is the LDM-#1350 lever -- see that check below.
$KIBANA_HOST_PORT = 5601
$ORIGINAL_PWD = Get-Location
$LDM_CMD = "ldm"
$Timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$RESULTS_FILE_TMP = Join-Path $ORIGINAL_PWD ".ldm-verify-tmp-${Timestamp}.txt"

# LDM-#1975: which slices of this suite to run. Parity with LDM_E2E_SECTIONS
# in verify_e2e_refactor.sh -- see the long note there for why the slice exists.
#
# In short: this suite only ran on a release tag, so every client-extension and
# routes regression was found after a version number had been burnt. A pull
# request cannot afford the whole run but can afford the `boundary` section,
# which is what .github/workflows/pr-boundary-e2e.yml runs.
#
# Sections, in the order they appear below: guardrails, boundary, project,
# extras. Everything outside a section always runs, because every section needs
# it -- the environment prep, the image pull, the infra setup, provisioning and
# booting the portal, the teardown and the report.
#
# An unknown name is refused rather than treated as "matches no section": a typo
# that silently verified nothing would be exactly the green-but-empty result
# LDM-#1611 was about.
$LDM_E2E_SECTIONS = "all"
if ($env:LDM_E2E_SECTIONS) { $LDM_E2E_SECTIONS = $env:LDM_E2E_SECTIONS }
$KNOWN_SECTIONS = @("all", "guardrails", "boundary", "project", "extras")
foreach ($requested in ($LDM_E2E_SECTIONS -split ',')) {
    if ($KNOWN_SECTIONS -notcontains $requested.Trim()) {
        Write-Host "[ERROR] unknown LDM_E2E_SECTIONS entry '$($requested.Trim())'." -ForegroundColor Red
        Write-Host "        Known sections: $($KNOWN_SECTIONS -join ', ')."
        exit 1
    }
}

# Named, like Get-VersionBannerLines above, so it can be exercised in a test
# without a full Docker/ldm E2E run (ldm_core/tests/test_verify_scripts.py).
function Test-SectionEnabled {
    param([string]$Name)
    $requested = $LDM_E2E_SECTIONS -split ',' | ForEach-Object { $_.Trim() }
    return ($requested -contains "all") -or ($requested -contains $Name)
}

# LDM-#1942: no uid probe here, and that is deliberate rather than an omission.
#
# verify_e2e_refactor.sh prints the uid it runs as, because the snapshot reclaim
# chowns trees to uid 1000 and a runner that IS uid 1000 makes every assertion
# about that reclaim pass whether the code works or not.
#
# Windows has no POSIX uid, and Docker Desktop presents bind-mounted files as
# the host user regardless of ownership -- so the reclaim is not observable on
# this platform at all, with or without a probe. Recorded here rather than left
# silent: a check missing from one script and present in the other is how
# LDM-#1982 removed a whole test without anyone noticing.
Write-Host "* Starting Standalone Binary Verification (Windows Native)..."
Write-Host "i  No uid probe on Windows: bind-mount ownership is not observable here (LDM-#1942)."
if ($LDM_E2E_SECTIONS -ne "all") {
    Write-Host "[WARNING] PARTIAL RUN: sections $LDM_E2E_SECTIONS. This is not a full verification."
}

# 0. Dependencies & Virtual Environment
$LDM_WORKSPACE = Join-Path $ORIGINAL_PWD "e2e-work-dir"
$env:LDM_WORKSPACE = $LDM_WORKSPACE
if (-not (Test-Path $LDM_WORKSPACE)) { New-Item -ItemType Directory -Path $LDM_WORKSPACE | Out-Null }

# LDM-#2197: this MUST stay below $LDM_WORKSPACE. It sat 66 lines above it,
# so `Join-Path` bound a null -Path and threw at parse-time-looking line 139
# while the run carried on -- $ROUNDTRIP_PKG_DIR stayed null until the round
# trip tried to create it ~6300 lines later, near the end of a multi-hour
# suite. The bash half had the order right (LDM_WORKSPACE then the package
# dir), so the two halves disagreed and only the Windows one was broken.
# The package is ~1 GB; the finalizer removes it by this name.
$ROUNDTRIP_PKG_DIR = Join-Path $LDM_WORKSPACE ".ldm-roundtrip-pkg"

$TEST_VENV = Join-Path $LDM_WORKSPACE ".verify-venv"
$VENV_PYTHON = Join-Path $TEST_VENV "Scripts\python.exe"
$VENV_PYTEST = Join-Path $TEST_VENV "Scripts\pytest.exe"

Write-Host "[INFO]  Preparing isolated test environment..."
if (-not (Test-Path $TEST_VENV)) {
    & python -m venv $TEST_VENV
}

if (-not (Test-Path $VENV_PYTEST)) {
    Write-Host ">> Installing test dependencies into virtual environment..."
    & $VENV_PYTHON -m pip install pytest requests PyYAML --quiet --disable-pip-version-check
}

# LDM-#1614: parity with verify_e2e_refactor.sh's print_env_label_line.
#
# Lets the caller declare which environment a run represents, so
# scripts/sync_compatibility.py does not have to infer it from a platform
# string. On Linux that inference collapsed Debian, Rocky and Alpine onto one
# compatibility-matrix row; the Windows arms are already distinguished by the
# PowerShell edition (LDM-#1563), but the mechanism has to exist in both halves
# or a labelled run on one platform silently produces an unlabelled report on
# the other.
function Get-EnvLabelLine {
    param([string]$EnvLabel)
    if ([string]::IsNullOrWhiteSpace($EnvLabel)) { return $null }
    return "Env Label: $EnvLabel"
}

# LDM-#1909: parity with print_run_context_line in the bash twin. A
# GitHub-hosted container and a developer's machine are different environments
# and must not share a matrix row.
function Get-RunContextLine {
    param([string]$RunContext)
    if ([string]::IsNullOrWhiteSpace($RunContext)) {
        if ($env:GITHUB_ACTIONS -eq "true") {
            $RunContext = "ci"
        } else {
            $RunContext = "workstation"
        }
    }
    return "Run Context: $RunContext"
}

# LDM-#2142: parity with print_wsl_version_line in the bash twin. The
# native-WSL2 matrix row published a hardcoded WSL version no report contained.
# Pure: $ProcVersion is the text of /proc/version, $WslOutput the output of
# 'wsl.exe --version'. Emits nothing outside WSL -- which includes every
# Windows-native run, where /proc/version does not exist -- so those reports are
# unchanged. Inside WSL (pwsh in a distro) it always emits the line, with
# 'unknown' when the version cannot be read. The version is the first dotted
# number on the first non-blank line, because the label is localised.
function Get-WslVersionLine {
    param([string]$ProcVersion, [string]$WslOutput)
    if ([string]::IsNullOrEmpty($ProcVersion) -or $ProcVersion -cnotmatch '[Mm]icrosoft') { return $null }
    $ver = "unknown"
    $clean = ([string]$WslOutput) -replace "`0", "" -replace "`r", ""
    $first = ($clean -split "`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
    if ($first -and $first -match '(\d+(\.\d+)+)') { $ver = $Matches[1] }
    return "WSL:       $ver"
}

# LDM-#1907: the edition is knowable only to the shell, so the script supplies
# it rather than having the CLI guess its parent process. PowerShell 5.1 and 7
# on one host otherwise produce the same slug.
function Get-SlugOsSuffix {
    param([string]$Edition)
    if ($Edition -eq "Desktop") { return "powershell-5.1" }
    return "powershell-7"
}

# LDM-#2646: keep the host awake for the run, and let it sleep again on ANY
# exit. A full run takes an hour or more and verification machines were going
# to sleep part-way through; a sleeping host suspends the Docker VM, so the run
# failed or stalled for a reason that had nothing to do with LDM (compare
# LDM-#2413), and the report was not a real verdict. Kept in step with the
# bash twin's start_keep_awake / stop_keep_awake.
#
# Windows: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) on this
# thread, cleared by Stop-KeepAwake at the end of the outer `finally`, which
# runs on a clean exit, a failure and Ctrl-C alike. Clearing it matters: run
# with `& .\verify_e2e_refactor.ps1` the host process outlives the script, and
# the flag would otherwise hold until the window closed. Windows clears it
# itself when the process ends, so a killed run cannot leave it behind.
#
# pwsh on macOS/Linux: the same tools as the bash half, tied to $PID.
#
# Best-effort: a missing or refused inhibitor never fails the run, and the
# outcome goes in the report header. System sleep only -- the display may
# still sleep and the screen may lock.
#
# The flag values are decimal on purpose: 0x80000001 is an Int32 literal in
# PowerShell, i.e. negative, and [uint32] of it throws on 5.1.
$script:KeepAwakeStatus = "not attempted"
$script:KeepAwakeWindows = $false
$script:KeepAwakeProcess = $null
function Start-KeepAwake {
    $onWindows = ($PSVersionTable.PSEdition -eq "Desktop") -or $IsWindows
    if ($onWindows) {
        try {
            if (-not ("LdmVerify.Power" -as [type])) {
                Add-Type -Namespace LdmVerify -Name Power -MemberDefinition `
                    '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
            }
            # ES_CONTINUOUS (2147483648) | ES_SYSTEM_REQUIRED (1)
            $previous = [LdmVerify.Power]::SetThreadExecutionState([uint32]2147483649)
            if ($previous -eq 0) {
                $script:KeepAwakeStatus = "unavailable (SetThreadExecutionState refused) -- the host may sleep during the run"
            } else {
                $script:KeepAwakeWindows = $true
                $script:KeepAwakeStatus = "active (SetThreadExecutionState; released on exit)"
            }
        } catch {
            $script:KeepAwakeStatus = "unavailable ($($_.Exception.Message)) -- the host may sleep during the run"
        }
        return
    }

    $tool = $null
    $toolArgs = $null
    if ($IsMacOS -and (Get-Command caffeinate -ErrorAction SilentlyContinue)) {
        $tool = "caffeinate"
        $toolArgs = @("-i", "-w", "$PID")
    } elseif ($IsLinux -and (Get-Command systemd-inhibit -ErrorAction SilentlyContinue)) {
        $tool = "systemd-inhibit"
        $toolArgs = @("--what=idle:sleep", "--who=LDM verification",
            "--why=LDM E2E verification run in progress", "--mode=block",
            "tail", "--pid=$PID", "-f", "/dev/null")
    }
    if (-not $tool) {
        $script:KeepAwakeStatus = "unavailable (no inhibitor found) -- the host may sleep during the run"
        return
    }
    try {
        # Neither tool writes anything while it holds, so no redirection.
        $proc = Start-Process -FilePath $tool -ArgumentList $toolArgs -PassThru
        # A refused inhibitor exits at once; one that holds stays running.
        Start-Sleep -Seconds 1
        if ($proc.HasExited) {
            $script:KeepAwakeStatus = "unavailable ($tool refused) -- the host may sleep during the run"
        } else {
            $script:KeepAwakeProcess = $proc
            $script:KeepAwakeStatus = "active ($tool; released on exit)"
        }
    } catch {
        $script:KeepAwakeStatus = "unavailable ($tool could not start) -- the host may sleep during the run"
    }
    # WSL: this holds the Linux side only; the Windows host sleeps on its own
    # terms and takes the WSL VM with it.
    if ((Test-Path "/proc/version") -and
        ((Get-Content -Raw "/proc/version" -ErrorAction SilentlyContinue) -match "microsoft")) {
        $script:KeepAwakeStatus += "; WSL: the Windows host's own sleep is not covered"
    }
}
function Stop-KeepAwake {
    if ($script:KeepAwakeWindows) {
        try { [void][LdmVerify.Power]::SetThreadExecutionState([uint32]2147483648) } catch { }
        $script:KeepAwakeWindows = $false
    }
    if ($script:KeepAwakeProcess) {
        try {
            if (-not $script:KeepAwakeProcess.HasExited) { $script:KeepAwakeProcess.Kill() }
        } catch { }
        $script:KeepAwakeProcess = $null
    }
}

# LDM-#2650: a progress bar, so a run that prints hundreds of lines over an
# hour shows at a glance how far it has got. The console output is unchanged.
# Write-Progress is PowerShell's own: on PowerShell 7 it draws at the bottom of
# the window, on Windows PowerShell 5.1 as a banner at the top. Kept in step
# with the bash twin's progress_phase, which pins a bar to the bottom row.
#
# Off when output is redirected (CI, piped) or with LDM_VERIFY_NO_PROGRESS=1.
# Set-ProgressPhase records every milestone either way, and the finalizer
# writes them to the report as "Phase timings". The percentages are each
# phase's average share of the six v2.27.2-pre.6 runs (LDM-#2656); re-tune
# them from those timings when the phases change.
$script:ProgressStart = Get-Date
$script:ProgressPct = 0
$script:ProgressLabel = "Preparing"
$script:ProgressLog = New-Object System.Collections.ArrayList
$script:ProgressShown = (-not $env:LDM_VERIFY_NO_PROGRESS -or $env:LDM_VERIFY_NO_PROGRESS -ne "1") -and
    -not [Console]::IsOutputRedirected
function Show-Progress {
    if (-not $script:ProgressShown) { return }
    # Local, so a caller's SilentlyContinue cannot hide the bar.
    $ProgressPreference = "Continue"
    $elapsed = (Get-Date) - $script:ProgressStart
    $status = "{0}%  {1}   {2}m{3:D2}s" -f $script:ProgressPct, $script:ProgressLabel,
        [int][math]::Floor($elapsed.TotalMinutes), $elapsed.Seconds
    Write-Progress -Id 2650 -Activity "LDM verification" -Status $status -PercentComplete $script:ProgressPct
}
function Set-ProgressPhase {
    param([int]$Percent, [string]$Label)
    $script:ProgressPct = $Percent
    $script:ProgressLabel = $Label
    [void]$script:ProgressLog.Add([pscustomobject]@{ Start = Get-Date; Percent = $Percent; Label = $Label })
    Close-Check
    Show-Progress
}
function Complete-Progress {
    if (-not $script:ProgressShown) { return }
    $ProgressPreference = "Continue"
    Write-Progress -Id 2650 -Activity "LDM verification" -Completed
    $script:ProgressShown = $false
}
# LDM-#2662: the Guardrails phase is about a quarter of a run, and its phase
# timing cannot say which of its ~40 checks takes the time. Start-Check prints
# a check's ">> ..." heading and records when it began; the next heading, or
# the next milestone, ends it. Kept in step with the bash twin's check_step.
$script:CheckLog = New-Object System.Collections.ArrayList
function Start-Check {
    param([string]$Label)
    [void]$script:CheckLog.Add([pscustomobject]@{ Start = Get-Date; Label = $Label })
    Write-Host ">> $Label..."
}
function Close-Check {
    $n = $script:CheckLog.Count
    if ($n -gt 0 -and $script:CheckLog[$n - 1].Label) {
        [void]$script:CheckLog.Add([pscustomobject]@{ Start = Get-Date; Label = "" })
    }
}
# The "Guardrails check timings" footer, in run order.
function Get-CheckTimings {
    $n = $script:CheckLog.Count
    if ($n -eq 0) { return @() }
    $lines = @("", "Guardrails check timings (LDM-#2662):")
    $now = Get-Date
    for ($i = 0; $i -lt $n; $i++) {
        $entry = $script:CheckLog[$i]
        # An empty label is the end marker a milestone wrote.
        if (-not $entry.Label) { continue }
        if ($i + 1 -lt $n) { $next = $script:CheckLog[$i + 1].Start } else { $next = $now }
        $took = $next - $entry.Start
        $lines += ("  {0,3}m{1:D2}s  {2}" -f [int][math]::Floor($took.TotalMinutes),
            $took.Seconds, $entry.Label)
    }
    return $lines
}
# The "Phase timings" footer: each milestone and how long the run spent in it.
function Get-ProgressTimings {
    $n = $script:ProgressLog.Count
    if ($n -eq 0) { return @() }
    $lines = @("", "Phase timings (LDM-#2650):")
    $now = Get-Date
    for ($i = 0; $i -lt $n; $i++) {
        $entry = $script:ProgressLog[$i]
        if ($i + 1 -lt $n) { $next = $script:ProgressLog[$i + 1].Start } else { $next = $now }
        $took = $next - $entry.Start
        $lines += ("  {0,3}%  {1,3}m{2:D2}s  {3}" -f $entry.Percent,
            [int][math]::Floor($took.TotalMinutes), $took.Seconds, $entry.Label)
    }
    $total = $now - $script:ProgressStart
    $lines += ("  total {0}m{1:D2}s" -f [int][math]::Floor($total.TotalMinutes), $total.Seconds)
    return $lines
}

Start-KeepAwake
Set-ProgressPhase 0 "Preparing the environment"

# Header
& {
    Write-Output "=== LDM BINARY VERIFICATION REPORT ==="
    Write-Output "Timestamp: $(Get-Date)"
    # LDM-#1639: $PSVersionTable.OS arrived in PowerShell 6, so on Windows
    # PowerShell 5.1 it does not exist and this line rendered as a bare
    # "Platform:" with nothing after it. The .sh half always emits a value
    # (from $OSTYPE, refined by PRETTY_NAME on Linux), so a Windows 5.1 report
    # carried strictly less than a Unix one -- and until LDM-#1633 the empty
    # field was actively harmful, because sync_compatibility.py's capture
    # crossed the newline and recorded the NEXT line as the platform.
    #
    # System.Environment has been in .NET since 1.1, so OSVersion.VersionString
    # is available on 5.1 and on 7 alike. It is preferred over
    # (Get-CimInstance Win32_OperatingSystem).Caption because it needs no
    # CIM/WMI call, which can be slow or blocked by policy on a locked-down
    # host -- and this runs in the report header, before any verification work.
    $platformInfo = $PSVersionTable.OS
    if ([string]::IsNullOrWhiteSpace($platformInfo)) {
        $platformInfo = [System.Environment]::OSVersion.VersionString
    }
    Write-Output "Platform:  $platformInfo"
    # The edition is still stated separately. It is what distinguishes the 5.1
    # row from the 7 row in the compatibility matrix, and it stays stable when
    # the host upgrades 7.6 -> 7.7 instead of spawning a row per patch release.
    # PSVersion and PSEdition both exist on 5.1 (5.1.x / Desktop) and on 7
    # (7.x / Core).
    Write-Output "PowerShell: $($PSVersionTable.PSVersion) ($($PSVersionTable.PSEdition))"
    $envLabelLine = Get-EnvLabelLine -EnvLabel $env:LDM_ENV_LABEL
    if ($envLabelLine) { Write-Output $envLabelLine }
    Write-Output (Get-RunContextLine -RunContext $env:LDM_RUN_CONTEXT)
    # LDM-#1975: a partial run declares itself IN THE REPORT. The report is the
    # artefact that is archived and read afterwards; a warning at the top of the
    # console scroll does not survive into it.
    if ($LDM_E2E_SECTIONS -ne "all") {
        Write-Output "Sections:  $LDM_E2E_SECTIONS (PARTIAL RUN -- not a full verification)"
    }

    $binaryPath = "Not Found"
    try {
        $cmdInfo = Get-Command $LDM_CMD -ErrorAction SilentlyContinue
        if ($null -ne $cmdInfo) { $binaryPath = $cmdInfo.Source }
    } catch {
        $binaryPath = "Not Found (Exception: $($_.Exception.Message))"
    }
    Write-Output "Binary:    $binaryPath"
    Write-Output "Keep-awake: $script:KeepAwakeStatus"
    
    $ldmVer = "Unknown"
    try {
        $res = & $LDM_CMD --version 2>&1
        if ($LASTEXITCODE -eq 0 -and $null -ne $res) {
            $ldmVer = ($res -join " ").Trim()
        } else {
            $errorMsg = ($res -join " ").Trim()
            $ldmVer = "Error (Exit code ${LASTEXITCODE}: $errorMsg)"
        }
    } catch {
        $ldmVer = "Unknown (Exception: $($_.Exception.Message))"
    }
    # LDM-#1011 follow-up: Write-Host bypasses the pipeline entirely (unlike
    # Write-Output, which is captured below by Out-File), so this prints the
    # version lines to the console as the run starts, in addition to them
    # still landing in the report via Write-Output.
    #
    # LDM-#1058: Get-VersionBannerLines is a named function (still in this
    # same file -- the real verification workflow copies just this one file
    # onto test rigs with no git checkout and no accompanying lib/ directory,
    # see #1049, so splitting this into a separate dot-sourced file would
    # break that) so it can be tested in isolation (see
    # ldm_core/tests/test_verify_scripts.py) without needing a full E2E
    # Docker/ldm run. This logic has had 3 real bugs this cycle already
    # (#1047, #1049, #1058).
    (Get-VersionBannerLines -ScriptVersion $SCRIPT_VERSION -LdmVer $ldmVer) | ForEach-Object {
        Write-Output $_
        Write-Host $_
    }

    # LDM-#1529: a mismatched run answers a question nobody asked -- it
    # exercises THIS binary with THAT version's assertions, so a check added
    # for the new version is absent while the report looks complete, and a
    # check removed in it still runs and can fail for a reason that no longer
    # applies. The report is then committed as a permanent record under the
    # Honesty Rule, and a warning far up the scroll does not survive into the
    # file the way the version headers do.
    #
    # Same regex Get-VersionBannerLines uses, deliberately -- the gate and the
    # version it prints must never disagree.
    if ($ldmVer -match '(\d+\.\d+\.\d+(-[a-zA-Z0-9.]+)?)') {
        $installedForGate = $Matches[1]
        if ($installedForGate -ne $SCRIPT_VERSION -and -not $AllowVersionMismatch) {
            Write-Host ""
            Write-Host "[ERROR] Refusing to run: script v$SCRIPT_VERSION vs installed ldm v$installedForGate." -ForegroundColor Red
            Write-Host "        A report from a mismatched run claims to verify one version while"
            Write-Host "        exercising another, and it is committed as a permanent record."
            Write-Host "        Re-pull the script for the installed binary, or pass"
            Write-Host "        -AllowVersionMismatch if the difference is deliberate."
            exit 1
        }
        if ($installedForGate -ne $SCRIPT_VERSION) {
            Write-Host "[WARNING] Version mismatch ACCEPTED via -AllowVersionMismatch:" -ForegroundColor Yellow
            Write-Host "          script v$SCRIPT_VERSION vs installed ldm v$installedForGate."
        }
    }


    $dockerVer = "Not Running"
    try {
        if (Get-Command docker -ErrorAction SilentlyContinue) {
            $res = & docker version --format '{{.Server.Version}}' 2>&1
            if ($LASTEXITCODE -eq 0 -and $null -ne $res) {
                $dockerVer = ($res -join " ").Trim()
            } else {
                $errorMsg = ($res -join " ").Trim()
                $dockerVer = "Not Running (Connection failed: $errorMsg)"
            }
        } else {
            $dockerVer = "Not Installed"
        }
    } catch {
        $dockerVer = "Not Running (Exception: $($_.Exception.Message))"
    }
    Write-Output "Docker:    $dockerVer"

    # LDM-#2142: only reachable when pwsh runs inside a WSL distro; on Windows
    # /proc/version does not exist and nothing is emitted.
    $wslProc = ""
    $wslOut = ""
    if (Test-Path "/proc/version") {
        $wslProc = Get-Content -Raw "/proc/version" -ErrorAction SilentlyContinue
        if ($wslProc -cmatch '[Mm]icrosoft' -and (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
            try { $wslOut = (& wsl.exe --version 2>$null) -join "`n" } catch { $wslOut = "" }
        }
    }
    $wslLine = Get-WslVersionLine -ProcVersion $wslProc -WslOutput $wslOut
    if ($wslLine) { Write-Output $wslLine }
} | Out-File -FilePath $RESULTS_FILE_TMP -Encoding utf8

function Invoke-Cleanup {
    param($cmd, $args_list)
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    try {
        if ($args_list) {
            & $cmd $args_list.Split(' ') 2>$null | Out-Null
        } else {
            & $cmd 2>$null | Out-Null
        }
    } catch {
        # ignore exceptions during cleanup
    } finally {
        $ErrorActionPreference = $oldEAP
    }
}

function Write-TrapNote {
    # LDM-#2111 / LDM-#2112: anything the finalizer says must reach the
    # report, not just the console. The finalizer runs on both sides of
    # report finalisation, so this writes to whichever file exists:
    # RESULTS_FILE_TMP before the move, FINAL_REPORT_PATH after it.
    #
    # Not cosmetic: a restore that cannot be seen in the artifact is how the
    # broken one survived three green verification runs.
    # LDM-#2238: -Color exists so the callers that used Write-Host purely to
    # colour a warning can route through here without losing the colour. The
    # colour is console-only; the report records the text either way.
    param([string]$Message, [string]$Color)
    if ($Color) { Write-Host $Message -ForegroundColor $Color } else { Write-Host $Message }
    if ($RESULTS_FILE_TMP -and (Test-Path $RESULTS_FILE_TMP)) {
        $Message | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
    } elseif ($script:FINAL_REPORT_PATH -and (Test-Path $script:FINAL_REPORT_PATH)) {
        $Message | Out-File -FilePath $script:FINAL_REPORT_PATH -Append -Encoding utf8
    }
}

function Write-FailureDebugLogs {
    # LDM-#2221: names are a PARAMETER, because the finalizer is too late for
    # some of them. LDM-#2216 put the round-trip project in the default list and
    # it never once matched -- the round trip removes its own project six lines
    # after reporting the failure, while this runs at the very end. Three
    # reports on three platforms carried the heading and no round-trip
    # container, which reads exactly like "it was never created". A caller about
    # to destroy something captures it itself, first.
    param([string[]]$Containers)

    # LDM-#2216: the bash half has captured container logs on failure since
    # LDM-#1255. This half captured NOTHING -- so a Windows failure arrived
    # with the verdict and no evidence, which is why the pre.7 round-trip
    # failure had to be reproduced by hand.
    #
    # The state line carries what the logs cannot. A boot that compose aborts
    # with "dependency failed to start ... is unhealthy" leaves no trace in
    # the log: the portal is mid-boot and perfectly content. OOMKilled and the
    # failing streak are what separate a host out of memory from a real boot
    # failure, and that decides whether the fix belongs in a script or in
    # ldm_core.
    if (-not $Containers) { Write-TrapNote "`n--- FAILURE DEBUG LOGS ---" }

    $names = @()
    try {
        $names = @(& docker ps -a --format "{{.Names}}" 2>$null)
    } catch {
        # Docker itself being gone is a legitimate reason a run failed; say so
        # rather than throwing inside the finalizer and losing the report.
        Write-TrapNote "   (could not list containers -- is Docker running?)"
        return
    }

    if (-not $Containers) {
        # Default: the long-lived containers. The round-trip project is
        # deliberately absent -- it is gone by the time this runs.
        $Containers = @(
            "liferay-proxy-global", "liferay-search-global",
            $PROJECT_NAME, "$PROJECT_NAME-db")
    }

    foreach ($container in $Containers) {

        if ([string]::IsNullOrWhiteSpace($container)) { continue }
        # -ceq, and an EXACT match. A substring test would let $PROJECT_NAME be
        # satisfied by "$PROJECT_NAME-roundtrip", which is the defect this
        # issue removed from the bash half.
        if (-not ($names | Where-Object { $_ -ceq $container })) { continue }

        Write-TrapNote ">> Logs for ${container}:"
        try {
            $state = & docker inspect --format '   state={{.State.Status}} exit={{.State.ExitCode}} oom-killed={{.State.OOMKilled}} health={{if .State.Health}}{{.State.Health.Status}} failing-streak={{.State.Health.FailingStreak}}{{else}}none{{end}}' $container 2>&1
            # LDM-#2541: piped, never positional. Passed positionally, a
            # captured array arrives as ONE object and [string] joins its lines
            # with spaces -- every multi-line capture below came out as a single
            # line, and the first-errors filter saw the whole log as one line.
            Write-TrapNote ($state | ConvertTo-LdmText)

            $probes = & docker inspect --format '{{if .State.Health}}{{range .State.Health.Log}}   probe exit={{.ExitCode}}: {{.Output}}
{{end}}{{end}}' $container 2>&1
            $probeText = $probes | ConvertTo-LdmText
            if (-not [string]::IsNullOrWhiteSpace($probeText)) {
                # Truncated: a chatty probe must not bury the logs below it.
                if ($probeText.Length -gt 2000) { $probeText = $probeText.Substring(0, 2000) }
                Write-TrapNote $probeText
            }

            # LDM-#2290: the FIRST errors, not only the tail. A boot that hangs
            # ends in a wall of stack frames, so the last 50 lines held no
            # exception message at all -- an OrbStack round-trip failure could
            # not be diagnosed from its own report. Parity with the bash twin.
            $allLogs = ((& docker logs $container 2>&1) | ConvertTo-LdmText) -split "`r?`n"
            $firstErrors = @($allLogs |
                Where-Object { $_ -cmatch 'ERROR|FATAL|Exception|Caused by' -and $_ -notmatch '^\s+at ' } |
                Select-Object -First 25 |
                ForEach-Object { if ($_.Length -gt 400) { $_.Substring(0, 400) } else { $_ } })
            Write-TrapNote "   first errors:"
            foreach ($line in $firstErrors) { Write-TrapNote "     $line" }

            # LDM-#2667: a restart that hangs on "Waiting on startup required
            # bundles" never says what is waiting. Take the OSGi state the boot
            # read and the blocked threads now, while the container still runs.
            # Parity with capture_startup_hang in the bash twin; the probe
            # string carries no double quotes because PowerShell 5.1 strips
            # them from native arguments.
            $running = (& docker inspect --format '{{.State.Running}}' $container 2>$null | ConvertTo-LdmText).Trim()
            if ($running -ceq 'true' -and ($allLogs | Where-Object { $_ -cmatch 'Waiting on startup required bundles' })) {
                $stateProbe = 'cd /opt/liferay/osgi/state && echo files=$(find . -type f | wc -l) size_kb=$(du -sk . | cut -f1) && find . -type f -exec ls -l --time-style=full-iso {} + | sort -k6,7 -r | head -5'
                Write-TrapNote "   OSGi state, newest files first (LDM-#2667):"
                $stateLines = ((& docker exec $container sh -c $stateProbe 2>&1) | ConvertTo-LdmText) -split "`r?`n" | Select-Object -First 10
                foreach ($line in $stateLines) { Write-TrapNote "     $line" }
                Write-TrapNote "   thread dump: main, WAB, theme and Equinox threads (LDM-#2667):"
                $dump = (& docker exec $container jcmd org.apache.catalina.startup.Bootstrap Thread.print 2>&1) | ConvertTo-LdmText
                # jcmd separates threads with a blank line.
                $threads = @($dump -split "(?:`r?`n){2,}" |
                    Where-Object { $_ -cmatch '^"main"|WabGenerator|theme|Start Level|Equinox' })
                $dumpLines = (($threads -join "`n`n") -split "`r?`n") | Select-Object -First 300
                foreach ($line in $dumpLines) { Write-TrapNote "     $line" }
            }

            Write-TrapNote "   last 50 lines:"
            $logs = & docker logs $container --tail 50 2>&1
            Write-TrapNote ($logs | ConvertTo-LdmText)
        } catch {
            Write-TrapNote "   (could not read $container -- $($_.Exception.Message))"
        }
    }
}

function Get-FreeSslTestPort {
    # LDM-#2136: the suite asked for a hardcoded 8443 and then DEMANDED 8443.
    # When something already holds it, LDM detects the conflict and selects
    # 8444 -- correct, documented behaviour, the same mechanism behind "Global
    # HTTP proxy port 80 is in use on the host. Using 81 instead." The check
    # had no branch for that and exited 1, reporting a product failure that had
    # not happened.
    #
    # The assertion stays strict on purpose: accepting "whatever LDM reported"
    # would pass if LDM ignored --ssl-port altogether, which is the thing being
    # verified. This only stops the check failing over a port the machine was
    # never going to give us.
    param([Parameter(Mandatory = $true)][int]$Preferred)
    foreach ($candidate in @($Preferred, 0)) {
        try {
            $listener = [System.Net.Sockets.TcpListener]::new(
                [System.Net.IPAddress]::Any, $candidate)
            $listener.Start()
            $port = $listener.LocalEndpoint.Port
            $listener.Stop()
            return $port
        } catch {
            # Occupied, or refused outright -- a Windows reserved range answers
            # a bind with EACCES (LDM-#2123), which is equally "not ours".
        }
    }
    return $Preferred
}

function Get-RunningProjectsExcept {
    # LDM-#2121: the running LDM projects other than the one named.
    #
    # `ldm list --json` is authoritative about what is an LDM project; docker
    # ps is authoritative only about what is a container, which is why a
    # hand-maintained name pattern drifted the moment the suite grew two more
    # services.
    #
    # An empty result means "nothing else is running" and licenses tearing
    # down the shared proxy and search node. A result that could not be
    # obtained must NOT say that, so a failure returns a sentinel: the caller
    # treats any non-empty value as "skip", which fails safe in the same
    # direction the old pattern did.
    #
    # LDM-#2132: the parse lives INSIDE the try, and passes -Label.
    # ConvertFrom-LdmJson takes a Mandatory -Label and ends its catch with a
    # bare `throw`, so the original `ConvertFrom-LdmJson $raw` outside the try
    # was wrong twice over: PowerShell stopped for an interactive `Label:`
    # prompt on EVERY run, and once answered, any unparseable output
    # propagated out of a function whose entire contract is that it returns a
    # sentinel instead of failing. Finalize-Verification has no handler, so
    # the throw skipped Restore-SharedInfrastructure on its last line -- the
    # exact outcome LDM-#2121 exists to prevent, reached by a different route.
    param([string]$Mine)
    try {
        $raw = ConvertTo-LdmText (& $LDM_CMD list --json 2>&1)
        $rows = ConvertFrom-LdmJson -Raw $raw -Label "list --json"
    } catch {
        return @("__unknown__")
    }
    if ($null -eq $rows) { return @("__unknown__") }
    return @(
        ConvertTo-LdmArray $rows |
            Where-Object {
                $_.status -and
                ([string]$_.status).ToLower() -eq "running" -and
                $_.project -ne $Mine
            } |
            ForEach-Object { $_.project }
    )
}

function Get-DbPortHolders {
    <#
    .SYNOPSIS
    Names of running containers, other than liferay-db-global, that publish host port 5433.

    .DESCRIPTION
    LDM-#2656: the twin of the bash db_port_holders. The template carries no
    double quotes, so Windows PowerShell 5.1 passes it to docker intact (the
    LDM-#2243 lesson).
    #>
    $lines = & docker ps --format '{{.Names}}|{{.Ports}}' 2>$null
    return @($lines | Where-Object { $_ } | ForEach-Object {
        $parts = $_ -split '\|', 2
        if ($parts[0] -ne 'liferay-db-global' -and $parts.Count -eq 2 -and $parts[1] -match ':5433->') { $parts[0] }
    })
}

function Get-ProxySslHostPort {
    <#
    .SYNOPSIS
    The host port liferay-proxy-global publishes for 443/tcp, or $null.

    .DESCRIPTION
    LDM-#2610: one JSON read, no embedded double quotes -- the LDM-#2243
    lesson again. Windows PowerShell 5.1 strips double quotes from arguments
    it passes to a native program, so the index template these three call
    sites used (indexing Ports by the quoted key 443/tcp) reached
    docker as an invalid template, the error went to 2>$null, and the port
    read as empty. On v2.27.2-pre.5 that sent the round trip's HTTPS probe to
    443 while the proxy was on 8443, and it has silently disabled the
    finalizer's proxy restore on 5.1 since LDM-#2112. pwsh 7.3+ passes the
    quotes, so it worked there.
    #>
    try {
        $json = (& docker inspect liferay-proxy-global --format '{{json .NetworkSettings.Ports}}' 2>$null | Out-String).Trim()
        if (-not $json) { return $null }
        $ports = $json | ConvertFrom-Json
        $binding = @($ports.'443/tcp')[0]
        if ($binding -and $binding.HostPort) { return [string]$binding.HostPort }
    } catch { }
    return $null
}

function Restore-SharedInfrastructure {
    # LDM-#2100 / LDM-#2103: parity with restore_shared_infrastructure in
    # verify_e2e_refactor.sh.
    #
    # `liferay-proxy-global` is global by name and by effect, and the custom
    # SSL port check moves it. Nothing put it back, and because LDM adopts
    # the RUNNING container's ports when --force-recreate is absent
    # (LDM-#1568), every project created afterwards inherited 8443 -- with
    # no stale config value to find. Restored from the finalizer, not
    # inline, because the suite exits from dozens of points in between and
    # an inline restore is skipped by exactly the failing runs that leave
    # the machine mutated.
    if ($script:ORIGINAL_SSL_PORT) {
        $current = Get-ProxySslHostPort
        if ($current -and $current -ne $script:ORIGINAL_SSL_PORT) {
            Write-TrapNote "[INFO]  Restoring the global proxy to SSL port $($script:ORIGINAL_SSL_PORT) (was $current)."
            # --force as well as -y: -y is --non-interactive, and the recreate
            # guard honours --force only (LDM-#2112).
            Invoke-Cleanup $LDM_CMD "-y --force infra setup --ssl-port $($script:ORIGINAL_SSL_PORT) --force-recreate"
            $now = Get-ProxySslHostPort
            if ($now -eq $script:ORIGINAL_SSL_PORT) {
                Write-TrapNote "[SUCCESS] Global proxy restored to SSL port $($script:ORIGINAL_SSL_PORT)."
            } else {
                Write-TrapNote "[WARN]  Could not restore the global proxy to port $($script:ORIGINAL_SSL_PORT) (it is on '$now'); run 'ldm infra setup --ssl-port $($script:ORIGINAL_SSL_PORT) --force-recreate' by hand."
            }
        }
    }

    # LDM-#2103: the shared-DB boot check removes its directory inline at
    # the end of its own function, which covers its failure paths but not an
    # abort in between. Swept by prefix, which is safe because the prefix is
    # the suite's own.
    if ($LDM_WORKSPACE) {
        Get-ChildItem -Path $LDM_WORKSPACE -Directory -Filter "sharedboot-*" `
            -ErrorAction SilentlyContinue |
            ForEach-Object {
                Remove-Item -Recurse -Force $_.FullName -ErrorAction SilentlyContinue
            }
    }
}

function Remove-Ldm1383Artifacts {
    # LDM-#1383: the artefacts of the two checks below are torn down inline as
    # soon as each check finishes, and again from Finalize-Verification.
    # Leaving a Docker context behind is not merely untidy: every later
    # `ldm list`/`ldm status` in this suite would then resolve
    # `docker --context` against an unroutable TEST-NET-1 address and block on
    # an SSH connect timeout, turning one failed check into a suite that
    # appears to hang.
    Invoke-Cleanup $LDM_CMD "-y target rm $ANNOUNCE_TEST_NODE"
    Invoke-Cleanup "docker" "context rm $ANNOUNCE_TEST_NODE"
    Invoke-Cleanup $LDM_CMD "-y rm $ANNOUNCE_TEST_PROJ --delete"
    $announceDir = Join-Path $LDM_WORKSPACE $ANNOUNCE_TEST_PROJ
    if (Test-Path $announceDir) { Remove-Item -Recurse -Force $announceDir -ErrorAction SilentlyContinue }
    Invoke-Cleanup "docker" "rm -f $PORT_HOLDER"
    Invoke-Cleanup $LDM_CMD "-y rm $PORTCONFLICT_PROJ --delete"
    $conflictDir = Join-Path $LDM_WORKSPACE $PORTCONFLICT_PROJ
    if (Test-Path $conflictDir) { Remove-Item -Recurse -Force $conflictDir -ErrorAction SilentlyContinue }
    # LDM-#1621: Test-LdmpManifestRefusal tears its own fixture down before it
    # asserts, so this only matters if the run is killed between the import and
    # that cleanup. Nothing is created when the control is working.
    Invoke-Cleanup $LDM_CMD "-y rm $LDMP_REFUSAL_PROJECT --delete"
    foreach ($stale in @((Join-Path $LDM_WORKSPACE $LDMP_REFUSAL_PROJECT), (Join-Path $LDM_WORKSPACE ".ldm_temp"))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }
    # LDM-#2175: Test-PortlessRedirectRewrite removes its own project; this is
    # for a run killed part-way through it.
    Invoke-Cleanup $LDM_CMD "-y rm $PORTLESS_PROJECT --delete"
    foreach ($stale in @((Join-Path $LDM_WORKSPACE $PORTLESS_PROJECT), (Join-Path $LDM_WORKSPACE "$PORTLESS_PROJECT-cx-src"))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }
    # LDM-#2131: parity with cleanup_1383_artifacts in the bash half. A run
    # killed between packing and the teardown would otherwise leave ~1 GB
    # behind on a machine that may already be short of space.
    Invoke-Cleanup $LDM_CMD "-y rm $ROUNDTRIP_PROJECT --delete"
    foreach ($stale in @((Join-Path $LDM_WORKSPACE $ROUNDTRIP_PROJECT), $ROUNDTRIP_PKG_DIR)) {
        if ($stale -and (Test-Path $stale)) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }
}

function Invoke-FinalizerBody {
    param($ExitCode)

    Set-ProgressPhase 99 "Cleaning up"

    # LDM-#1465: put the user's console back as we found it. `chcp 65001`
    # changes the console itself, not just this process's view of it, so
    # leaving it switched would outlive the run.
    if ($script:PreviousCodePage) {
        try { & chcp.com $script:PreviousCodePage *> $null } catch { }
    }

    # LDM-#1436: leave the project directory before asking LDM to delete it.
    #
    # The run does `Set-Location $projectDir` and does not return. The restore
    # at the bottom of the script lives in the `finally` block, which runs
    # *after* this function -- so cleanup executed with the shell still inside
    # the directory it was about to remove, and LDM refused, correctly:
    #
    #   Safety Violation: Cannot delete current working directory or its parent
    #
    # That guard must not be worked around: deleting the shell's own location
    # leaves the caller somewhere that no longer exists. Kept in step with the
    # bash twin, which had the identical defect.
    try { Set-Location $ORIGINAL_PWD -ErrorAction SilentlyContinue } catch { }

    $status = "fail"
    if ($ExitCode -eq 0) { $status = "pass" }

    # Before the slug lookup below, which shells out to ldm and can itself
    # fail: the evidence must reach the report even if finalisation does not.
    if ($status -eq "fail") { Write-FailureDebugLogs }
    
    $slug = "unknown"
    try {
        # LDM-#1907: hand the shell's own edition to the CLI rather than
        # having the CLI guess its parent process.
        $env:LDM_SLUG_OS_SUFFIX = Get-SlugOsSuffix -Edition $PSVersionTable.PSEdition
        $slugOut = & $LDM_CMD system doctor --slug 2>$null
        if ($null -ne $slugOut) {
            $slug = ($slugOut -join "-") -replace '[^a-zA-Z0-9-]', '-'
        }
    } catch {
        # ignore exceptions during finalization
    } finally {
        Remove-Item Env:\LDM_SLUG_OS_SUFFIX -ErrorAction SilentlyContinue
    }
    
    $FinalName = "verify-$slug-$Timestamp-$status.txt"
    
    if (Test-Path $RESULTS_FILE_TMP) {
        if ($status -eq "pass") {
            # LDM-#1975: "ALL" is a claim about coverage, so only a full run makes it.
            if ($LDM_E2E_SECTIONS -eq "all") {
                "`n[SUCCESS] ALL E2E VERIFICATIONS PASSED!" | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
            } else {
                "`n[SUCCESS] E2E SECTIONS PASSED: $LDM_E2E_SECTIONS (PARTIAL RUN)" | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
            }
        }
        Move-Item $RESULTS_FILE_TMP (Join-Path $ORIGINAL_PWD $FinalName) -Force
        # LDM-#2112: the late restore appends here; the report is finalised
        # before the restore can safely run.
        $script:FINAL_REPORT_PATH = (Join-Path $ORIGINAL_PWD $FinalName)
        # LDM-#1486: the marker must follow $status. This printed
        # "[SUCCESS] Verification Complete (fail)" on a failing run, and the
        # tail of the output is what a human actually reads.
        if ($status -eq "pass") {
            Write-Host "`n[SUCCESS] Verification Complete ($status)`n[RESULTS] Results: $FinalName"
        } else {
            Write-TrapNote "`n[FAILED] Verification FAILED ($status)"
            Write-Host "[RESULTS] Results: $FinalName"
        }
        # LDM-#1975: only a FULL run is archived. references\verification-results
        # is what scripts/sync_compatibility.py builds the compatibility matrix
        # from, and a slice would land there indistinguishable from a run that
        # checked everything.
        if ($status -eq "pass" -and $LDM_E2E_SECTIONS -eq "all") {
            $archiveDir = Join-Path $ORIGINAL_PWD "references\verification-results"
            if (-not (Test-Path $archiveDir)) { New-Item -ItemType Directory -Path $archiveDir | Out-Null }
            Copy-Item (Join-Path $ORIGINAL_PWD $FinalName) $archiveDir -Force
        }
    }
    Remove-Ldm1383Artifacts

    # LDM-#2262: everything below is skipped under -Keep, mirroring the bash
    # half's KEEP_ARTIFACTS guard. Remove-Ldm1383Artifacts stays above it, as
    # cleanup_1383_artifacts stays above the guard there.
    if (-not $Keep) {
        # LDM-#2113: this was UNCONDITIONAL, where the bash half has always
        # checked first. A verification run on Docker Desktop destroyed the
        # shared proxy and search node out from under any other LDM project on
        # the machine -- its containers keep running, so nothing reports a
        # failure and the symptom is a site that stops being reachable and a
        # search index served by a node that no longer exists. The same silent
        # shape as LDM-#2083.
        #
        # LDM-#2121: ask LDM which PROJECTS are running, not `docker ps` which
        # containers exist. LDM-#2113 made the two halves agree on a pattern that
        # was already wrong: it excluded $PROJECT_NAME and $PROJECT_NAME-db-1 but
        # not $PROJECT_NAME-db, -syntheticsvc or -derivedsvc, so the suite counted
        # its own containers as other projects and skipped the global cleanup on
        # every run. Mirrors the bash half, which is now the same question asked
        # of the same source.
        $otherContainers = @(Get-RunningProjectsExcept $PROJECT_NAME)
        if ($otherContainers.Count -eq 0) {
            Write-TrapNote "[INFO]  No other LDM projects running. Cleaning up global infrastructure..."
            Invoke-Cleanup "docker" "rm -f liferay-proxy-global liferay-search-global liferay-docker-proxy"
        } else {
            Write-TrapNote "[INFO]  Other LDM projects are running ($($otherContainers -join ', ')). Skipping global infrastructure cleanup."
        }

        # LDM-#1436: this used Invoke-Cleanup, which discards stdout, stderr AND the
        # exit code -- so a failed project removal was completely invisible here,
        # worse than the bash twin, which at least reported that it failed. The
        # removal has failed at the end of every run across pre.8, pre.9 and pre.10,
        # including runs that otherwise passed, and the cause is still unknown
        # because the output was thrown away. Capture and print it.
        $rmOut = (& $LDM_CMD -y rm ldm-smoke-test --delete 2>&1) -join "`n"
        $rmRc = $LASTEXITCODE
        # LDM-#2035: a run that died before provisioning never created the project,
        # so `rm` correctly reports it missing. Reporting that as a failure, with
        # "the project directory may remain", invents a second problem on top of
        # the real one and points the reader at the wrong line -- the project was
        # never there to leave behind.
        #
        # The distinction is evidenced, not assumed: LDM says it is missing AND no
        # container carries its name. If either is untrue this falls through to the
        # warning below, which is LDM-#1436's signal and must not be swallowed --
        # that fired on runs which otherwise passed, and is still unexplained.
        $rmLeftover = @(& docker ps -a --filter "name=ldm-smoke-test" --format "{{.Names}}  {{.Status}}" 2>$null)
        if ($rmRc -ne 0 -and $rmOut -cmatch "not found" -and $rmLeftover.Count -eq 0) {
            Write-TrapNote "[INFO] No project to remove: the run ended before 'ldm-smoke-test' was created, and no container carries its name."
        }
        elseif ($rmRc -ne 0) {
            Write-TrapNote "[WARNING] 'ldm rm ldm-smoke-test --delete' failed (exit $rmRc); the project directory may remain."
            if ($rmOut) {
                Write-TrapNote "          LDM said:"
                foreach ($line in ($rmOut -split "`n")) { Write-TrapNote "            $line" }
            } else {
                Write-TrapNote "          LDM produced no output, which is itself a finding."
            }
            # The stack still being up is the leading hypothesis (LDM-#1436);
            # record it either way rather than asking the reader to re-run.
            Write-TrapNote "          Containers still present for this project:"
            foreach ($line in $rmLeftover) { Write-TrapNote "            $line" }
        }

        # LDM-#1438: report what this run cost, so growth is visible per run rather
        # than discovered at 100% capacity three platforms later.
        $endDocker = Get-DockerFreeGb
        $endHost = Get-HostFreeGb
        if ($null -ne $endDocker -and $null -ne $script:DiskStartDockerGb) {
            $usedDocker = $script:DiskStartDockerGb - $endDocker
            $usedHost = 0
            if ($null -ne $endHost -and $null -ne $script:DiskStartHostGb) {
                $usedHost = $script:DiskStartHostGb - $endHost
            }
            $hostText = if ($null -ne $endHost) { "$endHost GB" } else { "unknown" }
            if ($usedDocker -lt 0) {
                # Reclaimed more than it consumed -- the outcome to hope for. Say so
                # rather than printing a negative.
                Write-TrapNote "[INFO] Disk: reclaimed $(-$usedDocker) GB in Docker; $endDocker GB now free (host: $hostText)."
            } else {
                Write-TrapNote "[INFO] Disk: this run consumed $usedDocker GB in Docker and $usedHost GB on the host; $endDocker GB now free (host: $hostText)."
            }
        }

        # Keep venv if in repo, otherwise clean up
        if (-not (Test-Path "pyproject.toml")) {
            if (Test-Path $LDM_WORKSPACE) { Remove-Item -Recurse -Force $LDM_WORKSPACE -ErrorAction SilentlyContinue }
        }
    }
}

function Finalize-Verification {
    # LDM-#2132: the restore is in a `finally`, so nothing that happens above
    # it can skip it.
    #
    # LDM-#2112 established that it must run LAST, after this run's project is
    # torn down -- the recreate is refused while LDM projects are running --
    # and being last is exactly what made it fragile. Three issues have now
    # surfaced as "the proxy restore did not run": #2112 (it ran first and was
    # refused), #2121 (it compared the polluted port against itself), and
    # #2132 (a terminating binder error above it). Each was fixed as an
    # instance; this fixes the class.
    #
    # The bash half has had this guarantee since it was written:
    # cleanup_test_projects opens with `set +e`, so no failure in the trap can
    # abort it before restore_shared_infrastructure on its last line.
    # PowerShell's $ErrorActionPreference = "Continue" covers ordinary cmdlet
    # errors but not an explicit `throw` or a terminating parameter-binding
    # error, so the two halves did not actually agree.
    #
    # The body is a separate function rather than an indented block so the
    # diff carries the change and not 165 lines of re-indentation.
    param($ExitCode)
    try {
        Invoke-FinalizerBody $ExitCode
    } finally {
        Restore-SharedInfrastructure
    }
}

function Write-RoundTripOutput {
    <#
    .SYNOPSIS
    Print what a round-trip command actually said, under a labelled banner.

    .DESCRIPTION
    LDM-#2208: the three round-trip commands piped stdout and stderr to
    Out-Null, so a failure after a multi-hour run reported only THAT it
    failed. The import failure on Windows PowerShell 5.1 at v2.26.6-pre.7 had
    to be reproduced by hand for want of these lines.

    Goes through ConvertTo-LdmText for the reason given on that function: on
    5.1 a `2>&1` merge yields ErrorRecord objects, and letting them stringify
    themselves prints
    "System.Management.Automation.RemoteException" instead of the message.

    Every line goes through Write-Verdict, so it reaches the results file as
    well as the console -- a diagnosis only visible on a terminal that has
    since been closed is the problem this fixes, not a fix for it.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][AllowNull()]$Raw
    )

    Write-Verdict "          --- what '$Label' said ---"
    # Piped, not positional: passed positionally, a captured array arrives as
    # ONE object and [string] joins its lines with spaces, so every dump came
    # out as a single line (found while adding LDM-#2541's curl evidence).
    $text = $Raw | ConvertTo-LdmText
    $any = $false
    foreach ($line in ($text -split "`n")) {
        if ($line.Trim()) {
            Write-Verdict "          $($line.TrimEnd())"
            $any = $true
        }
    }
    if (-not $any) {
        Write-Verdict "          (it printed nothing at all)"
    }
    Write-Verdict "          --- end ---"
}

function ConvertTo-LdmText {
    # LDM-#2115: a drop-in for `Out-String` when capturing a NATIVE command.
    #
    # With `2>&1`, PowerShell turns a native command's stderr into
    # ErrorRecord objects, and `Out-String` then FORMATS them -- which on
    # Windows PowerShell 5.1 (NormalView) prefixes "ldm.exe :" and HARD-WRAPS
    # the text at the console width. A phrase can therefore be split across a
    # line break, so an assertion like .Contains('ldm run') fails on a narrow
    # terminal and passes on a wide one, against the same binary emitting the
    # same correct message. Observed:
    #
    #     ldm.exe : ... Please use 'ldm
    #     run' to recreate it.
    #
    # This takes the ErrorRecord's own message instead, so no formatter runs
    # and nothing is wrapped. PowerShell 7 renders errors differently
    # (ConciseView) and does not show the fault, which is why it survived
    # every macOS and Linux run.
    #
    # Returns one string with a trailing newline, exactly as Out-String does,
    # so callers are unchanged.
    param([Parameter(ValueFromPipeline = $true)]$InputObject)

    begin { $collected = New-Object System.Collections.ArrayList }
    process {
        if ($null -eq $InputObject) { return }
        if ($InputObject -is [System.Management.Automation.ErrorRecord]) {
            [void]$collected.Add($InputObject.Exception.Message)
        } else {
            [void]$collected.Add([string]$InputObject)
        }
    }
    end {
        if ($collected.Count -eq 0) { return "" }
        return (($collected -join [Environment]::NewLine) + [Environment]::NewLine)
    }
}

function ConvertFrom-LdmJson {
    <#
    .SYNOPSIS
    Parses JSON emitted by a native command, safely on Windows PowerShell 5.1.

    .DESCRIPTION
    LDM-#1300. `& native.exe` returns a string ARRAY -- one element per line.
    PowerShell 7 accumulates piped input before parsing, but Windows PowerShell
    5.1 does not treat multi-line pipeline input the same way, which is why the
    documented idiom is `Get-Content -Raw` or an explicit join. Piping the array
    straight into ConvertFrom-Json produced an object on 5.1 that carried some
    properties and silently lacked others, reporting a schema break in `ldm`
    that did not exist.

    Joining first, and passing -InputObject rather than using the pipeline,
    removes both the per-item semantics and the array entirely. On failure it
    dumps what it actually received, so a recurrence is diagnosable from the
    run log instead of needing another round trip to the machine.
    #>
    param(
        [Parameter(Mandatory = $true)][AllowNull()]$Raw,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $joined = (@($Raw) -join "`n").Trim()
    if ([string]::IsNullOrWhiteSpace($joined)) {
        throw "$Label produced no output to parse"
    }

    try {
        return ConvertFrom-Json -InputObject $joined
    } catch {
        Write-Host "[ERROR] Could not parse $Label output as JSON." -ForegroundColor Red
        Write-Host "        PowerShell: $($PSVersionTable.PSVersion)"
        Write-Host "        Raw length: $($joined.Length) chars"
        Write-Host "--- begin raw ---"
        Write-Host $joined
        Write-Host "--- end raw ---"
        throw
    }
}

function ConvertTo-LdmArray {
    <#
    .SYNOPSIS
    Returns a parsed JSON value as a flat array of entries.

    .DESCRIPTION
    LDM-#1300. Windows PowerShell 5.1 emits a deserialized JSON array as a
    SINGLE object rather than enumerating it, so the usual `@(...)` idiom yields
    a one-element array *containing* the array. Iterating that gives the .NET
    array itself, whose properties are Count/Length/Rank/SyncRoot -- which is
    exactly what the failing Windows run reported when it looked for
    'http_ready'. PowerShell 7 enumerates, so the bug is invisible there.

    Assigning an existing array through unchanged, and wrapping only a scalar,
    is correct on both: it never double-wraps and never flattens a single entry
    into nothing.
    #>
    param([Parameter(Mandatory = $true)][AllowNull()]$Value)

    if ($null -eq $Value) { return @() }

    if ($Value -is [System.Array]) {
        # Defensive unwrap: if 5.1's PSObject wrapping produced a single-element
        # array whose only element is itself an array, that inner array is the
        # entry list. A legitimate single entry is a PSCustomObject, never an
        # array, so this cannot swallow real data.
        if ($Value.Count -eq 1 -and $Value[0] -is [System.Array]) {
            return $Value[0]
        }
        return $Value
    }

    return @($Value)
}

function Write-Verdict {
    # LDM-#1327: a verification verdict must reach the REPORT, not just the
    # console. Write-Host bypasses the pipeline entirely, so every "[SUCCESS]"
    # line in this suite was console-only and the durable record showed which
    # steps ran but never which assertions passed -- the whole verdict lived in
    # the "-pass" suffix of the filename, derived from the exit code.
    #
    # Mirrors the Get-VersionBannerLines pattern already used for the version
    # banner: print for the operator, append for the record.
    param([string]$Message)
    Write-Host $Message
    $Message | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
}

function Get-HttpStatus {
    # The PowerShell twin of http_status() in verify_e2e_refactor.sh. Returns
    # the status as a string, plus the reason when there isn't one.
    #
    # LDM-#2227: redirects are FOLLOWED here, and the absence of
    # -MaximumRedirection 0 is the fix, not an oversight.
    #
    # Refusing redirects does not hand you a 3xx response -- it raises a
    # terminating error, and the status then has to be dug out of
    # $_.Exception.Response. That dig is not version-portable. PowerShell 7 is
    # HttpClient-based and populates .Response for a blocked redirect, so it
    # reads 302. Windows PowerShell 5.1 is HttpWebRequest-based and does not,
    # so it fell through to "000" -- and `/c/portal/layout` 302-redirects an
    # anonymous GET, which is why the round trip failed on 5.1 in pre.9 while
    # the LDM-#1574 probe against `/` passed in that same run.
    #
    # The shell half never had this: urllib.request.urlopen follows redirects,
    # and both of its call sites accept the followed result. Following here is
    # what makes the two halves ask the same question.
    #
    # -TimeoutSec is mandatory -- neither shell bounds this by default and a
    # hung probe would burn a CI job rather than fail it.
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [int]$TimeoutSec = 30
    )
    $status = "000"
    $note = ""
    try {
        $resp = Invoke-WebRequest -Uri $Uri -TimeoutSec $TimeoutSec `
            -UseBasicParsing -ErrorAction Stop
        $status = [string][int]$resp.StatusCode
    }
    catch {
        # Kept whatever happens: a refused connection, a timeout and an
        # unreadable response are otherwise the same bare "000", which is
        # exactly what made pre.9's failure need a second run on another
        # shell to interpret.
        $note = $_.Exception.Message
        if ($_.Exception.Response) {
            $status = [string][int]$_.Exception.Response.StatusCode
        }
    }
    return [PSCustomObject]@{ Status = $status; Note = $note }
}

function Wait-HttpServing {
    # LDM-#2541: the PowerShell twin of http_status_until_serving() in
    # verify_e2e_refactor.sh. Asks through Get-HttpStatus until the portal
    # serves, for a bounded period.
    #
    # One request was the whole of the round-trip serve check, and on an
    # OrbStack host it read '000' against a copy Docker reported healthy -- a
    # run that passed unchanged an hour later. Only 200/302 stops the loop
    # early; anything else is retried until the budget is spent, and the LAST
    # probe is returned either way, so the caller's assertion stays exactly as
    # strict as before. Each attempt can itself take up to Get-HttpStatus's
    # 30 s timeout, so the worst case is the budget plus one attempt.
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [int]$BudgetSec = 180,
        [int]$PauseSec = 10
    )
    $deadline = (Get-Date).AddSeconds($BudgetSec)
    while ($true) {
        $probe = Get-HttpStatus -Uri $Uri
        if ($probe.Status -eq "200" -or $probe.Status -eq "302") { break }
        if ((Get-Date) -ge $deadline) { break }
        Start-Sleep -Seconds $PauseSec
    }
    return $probe
}

function Get-HostFreeGb {
    # LDM-#1435: the volume backing the engine, not the profile directory.
    try {
        $enginePath = $null
        foreach ($candidate in @(
            (Join-Path $env:USERPROFILE ".docker\desktop"),
            (Join-Path $env:USERPROFILE ".colima"),
            (Join-Path $env:USERPROFILE ".orbstack")
        )) {
            if (Test-Path $candidate) { $enginePath = $candidate; break }
        }
        if (-not $enginePath) { $enginePath = $env:USERPROFILE }
        $qualifier = (Get-Item $enginePath).PSDrive.Name
        return [math]::Floor((Get-PSDrive -Name $qualifier -ErrorAction Stop).Free / 1GB)
    } catch {
        return $null
    }
}

function Get-DockerFreeGb {
    try {
        $dfOut = docker run --rm alpine df -P -k / 2>$null
        if (-not $dfOut) { return $null }
        $fields = (($dfOut | Select-Object -Last 1) -split '\s+') | Where-Object { $_ }
        if ($fields.Count -lt 4) { return $null }
        return [math]::Floor([int64]$fields[3] / 1024 / 1024)
    } catch {
        return $null
    }
}

function Test-DockerDiskSpace {
    # LDM-#1430: a single up-front check cannot cover a run whose disk usage
    # peaks late. Between the pre-flight and the snapshot the run pulls two
    # large images, starts the stack, deploys a bundle and generates logs -- so
    # the headroom at the check says little about the headroom at peak. Hence a
    # function, called again before the snapshot phase.
    #
    # Asked of DOCKER, not the host: on Docker Desktop the engine's storage
    # lives in a VM with its own, far smaller disk, so Get-PSDrive would pass on
    # exactly the machines most likely to fail.
    #
    # Returns $true when there is room, $false when there is not. The caller
    # decides whether that is fatal.
    param([int]$NeedGb, [string]$Label)

    Write-Host "[INFO]  Checking Docker has room $Label (need $NeedGb GB)..."
    $dfOut = docker run --rm alpine df -P -k / 2>$null
    $freeKb = $null
    if ($dfOut) {
        $line = ($dfOut | Select-Object -Last 1)
        $fields = ($line -split '\s+') | Where-Object { $_ }
        if ($fields.Count -ge 4) { $freeKb = [int64]$fields[3] }
    }
    if (-not $freeKb) {
        # Reaches the report, as the bash twin's tee does.
        Write-Verdict "[WARN]  Could not determine Docker's free space; continuing without the check."
        return $true
    }

    $freeGb = [math]::Floor($freeKb / 1024 / 1024)

    # LDM-#1435: Docker's figure is only half the picture. Its disk is usually a
    # sparse image on the host filesystem, so what it reports is a promise the
    # host may be unable to keep -- measured elsewhere as Docker reporting
    # 77.9 GB free while the host volume had 2.8 GB at 100% capacity, after
    # which the run died with ENOSPC (#1430). Neither view suffices alone.
    #
    # Measured on the volume backing the engine, not the profile directory:
    # storage is often relocated. Mirrors _ENGINE_STORAGE_PATHS in
    # diagnostics/doctor.py and the bash twin.
    $hostFreeGb = Get-HostFreeGb

    if ($null -ne $hostFreeGb -and $hostFreeGb -lt $NeedGb) {
        Write-Verdict "[ERROR] Not enough space on the HOST filesystem $Label."
        Write-Verdict "        Docker reports $freeGb GB free, but the host has only $hostFreeGb GB."
        Write-Verdict "        Docker's disk is a sparse image on that volume, so its figure is a"
        Write-Verdict "        promise the host cannot keep -- the run would die with ENOSPC."
        Write-Verdict ""
        return $false
    }

    # LDM-#2240: a PASSING check reaches the report too, not just the console.
    # Only the failure branches used to (Write-Verdict), so "how much room did
    # this run start with" could not be read off a report. Parity with
    # check_docker_disk in the bash twin.
    if ($freeGb -ge $NeedGb) {
        if ($null -ne $hostFreeGb) {
            Write-Verdict "[SUCCESS] Docker has room ${Label}: $freeGb GB free, need $NeedGb GB (host: $hostFreeGb GB)."
        } else {
            Write-Verdict "[SUCCESS] Docker has room ${Label}: $freeGb GB free, need $NeedGb GB."
        }
        return $true
    }

    Write-Verdict "[ERROR] Not enough disk space $Label."
    Write-Verdict "        Docker has $freeGb GB free; this needs about $NeedGb GB."
    Write-Verdict "        (The host may report far more -- Docker's storage is inside its own VM.)"
    Write-Verdict ""
    Write-Verdict "        Free some space, then re-run:"
    Write-Verdict "          ldm prune --seeds --samples     # clears the seed and sample caches; asks before removing volumes and images"
    Write-Verdict "          ldm prune --all                 # removes without asking, except project DATA volumes and hosts entries"
    Write-Verdict "          docker system prune -a          # everything Docker considers unused, including STOPPED containers"
    Write-Verdict ""
    return $false
}

function Get-PortHolderDiagnostic {
    # LDM-#1428: name what is holding a port when a port check cannot proceed.
    #
    # Two sources are queried, and BOTH are needed, because neither can answer
    # the question alone:
    #
    #   docker ps --filter publish=   is the only thing that names a CONTAINER.
    #   Get-NetTCPConnection          is the only thing that sees a NON-container
    #                                 holder (a stray service, an unrelated tunnel).
    #
    # The native lookup never names the container, because a published port is
    # held on the host by the runtime's forwarder: com.docker.backend on Docker
    # Desktop, wslrelay/vpnkit under WSL2, docker-proxy on native Linux, and
    # ssh on Colima/Lima. Reporting that alone sends the operator chasing a
    # process that is working perfectly -- so a known forwarder is labelled as
    # such and the reader is pointed back at the Docker line.
    param([int]$Port)

    Write-Verdict "[DIAG] What is holding port ${Port}?"

    $containers = @()
    try {
        $raw = & docker ps --filter "publish=$Port" --format '{{.Names}}  {{.Image}}  {{.Ports}}' 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) { $containers = @($raw) }
    } catch { }

    if ($containers.Count -gt 0) {
        Write-Verdict "   Container(s) publishing ${Port}:"
        foreach ($c in $containers) { Write-Verdict "     $c" }
    } else {
        Write-Verdict "   No running container publishes ${Port}."
    }

    $procs = @()
    try {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
        foreach ($conn in $conns) {
            $procName = "unknown"
            try {
                $procName = (Get-Process -Id $conn.OwningProcess -ErrorAction Stop).ProcessName
            } catch { }
            $procs += "$procName (PID $($conn.OwningProcess))  $($conn.LocalAddress):$($conn.LocalPort)"
        }
    } catch {
        # Get-NetTCPConnection is absent on some editions; netstat always exists.
        try {
            $net = & netstat -ano 2>$null | Select-String ":$Port\s.*LISTENING"
            foreach ($line in $net) { $procs += $line.ToString().Trim() }
        } catch { }
    }

    if ($procs.Count -eq 0) {
        Write-Verdict "   No host process found listening on ${Port}."
        return
    }

    Write-Verdict "   Host process(es) listening on ${Port}:"
    foreach ($pr in $procs) { Write-Verdict "     $pr" }

    if ($procs -match "com\.docker|dockerd|docker-proxy|wslrelay|vpnkit|ssh") {
        Write-Verdict "   [INFO] That is a container-runtime port forwarder, not the owner."
        if ($containers.Count -gt 0) {
            Write-Verdict "          The container named above is what actually holds ${Port}."
        } else {
            Write-Verdict "          A container in another Docker context may hold ${Port};"
            Write-Verdict "          try: docker context ls, then docker ps --filter publish=$Port"
        }
    }
}

function Write-InfraSetupFailureDiagnostic {
    # LDM-#2696: 'infra setup' failed. Its usual cause in the multi-OS
    # verification is that liferay-proxy-global cannot bind the host SSL port
    # ("address already in use"), and nothing recorded what held it. Name the
    # holder, and list every container. The port is the one 'infra setup'
    # binds without --ssl-port: LDM_SSL_PORT, else 443 (infra-compose.yml).
    # Best-effort: every step swallows its own errors. Twin of
    # diagnose_infra_setup_failure in the bash half.
    $sslPort = 443
    if ($env:LDM_SSL_PORT -cmatch '^\d+$') { $sslPort = [int]$env:LDM_SSL_PORT }
    try { Get-PortHolderDiagnostic -Port $sslPort } catch { }
    Write-Verdict "[DIAG] docker ps -a:"
    try {
        $psAll = & docker ps -a 2>&1
        foreach ($line in @($psAll)) { Write-Verdict "     $line" }
    } catch {
        Write-Verdict "     (docker ps -a failed: $($_.Exception.Message))"
    }
}

# LDM-#1621: a local .ldmp whose manifest cannot be parsed must be refused.
#
# Functional twin of verify_ldmp_manifest_refusal() in verify_e2e_refactor.sh.
# Until #1621, manifest verification was reachable from exactly one input -- a
# GitHub repo URL whose latest release carries a .ldmp -- and the API host is
# hardcoded, so LDM-#1588 recorded the whole area as un-assertable from this
# script. That is no longer true for the parse control: it needs no network, no
# release, and no Docker beyond what is already running, because the refusal
# happens in PackageVerificationStage before ProjectSetupStage creates
# anything. A tarball this function builds itself is the entire fixture.
#
# What it protects: the manifest is where 'tag' and 'db_type' come from. An
# unreadable one used to import "successfully" and silently drop both, so the
# database dump was restored into whichever engine the defaults picked.
#
# The .sh half builds the archive with tar and printf; this half uses the venv
# python's tarfile instead. Same archive either way -- Windows tar is bsdtar and
# its gzip handling is not something this script can verify, whereas
# $VENV_PYTHON is created at the top of this script and is already how every
# other fixture here is built. The two paths are handed over as environment
# variables rather than interpolated into the Python source, because a Windows
# path inside a Python string literal is a pile of invalid escape sequences.
#
# Kept as a named function for the same reason as Get-VersionBannerLines above,
# so it can be executed without a full Docker/ldm E2E run
# (ldm_core/tests/test_verify_scripts.py).
function Test-ConfigResetAndRevert {
    # LDM-#1853 / LDM-#1854: the two ways back to the defaults. Both are pure
    # configuration operations -- no Docker, no remote node, no boot -- so they
    # are fully within this script's control.
    #
    # Runs against an isolated LDM_HOME: the failures being checked for include
    # a SUCCESSFUL write, which against a binary without the guard would
    # otherwise modify the operator's real ~/.ldmrc.
    param([string]$LdmCmd, [string]$WorkDir)

    $isoHome = Join-Path $WorkDir "revert-home"
    if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome }
    New-Item -ItemType Directory -Path $isoHome -Force | Out-Null
    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome

    try {
        # --- LDM-#1853: --reset-all clears every customised default --------
        & $LdmCmd config defaults port 9099 2>&1 | Out-Null
        & $LdmCmd config defaults release_type quarterly 2>&1 | Out-Null

        & $LdmCmd -y config defaults --reset-all 2>&1 | Out-Null
        $resetCode = $LASTEXITCODE
        if ($resetCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'config defaults --reset-all' exited ${resetCode}, expected 0." }
        }
        $listed = (& $LdmCmd config defaults 2>&1 | ConvertTo-LdmText)
        if ($listed.Contains("9099") -or $listed.Contains("quarterly")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: --reset-all left a customised default behind." }
        }

        # Running it again is an idempotent no-op: exit 5, not 0 and not 1.
        & $LdmCmd -y config defaults --reset-all 2>&1 | Out-Null
        $noopCode = $LASTEXITCODE
        if ($noopCode -ne 5) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a second --reset-all exited ${noopCode}, expected 5 (no-op)." }
        }

        # --- LDM-#1854: revert refuses state-bearing keys ------------------
        $proj = Join-Path $WorkDir "revert-proj"
        if (Test-Path $proj) { Remove-Item -Recurse -Force $proj }
        New-Item -ItemType Directory -Path $proj -Force | Out-Null
        $metaPath = Join-Path $proj "meta"
        $metaJson = '{"project_name":"revert-proj","container_name":"revert-proj","port":9099,"host_name":"custom.example.com","release_type":"quarterly"}'
        # UTF8Encoding($false), NOT [System.Text.Encoding]::UTF8 -- the latter
        # writes a BOM, which makes the file unparseable as JSON and had this
        # half reporting "nothing to revert" while bash passed. Caught by
        # running both, which is the only thing that catches LDM-#1855's shape.
        $noBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($metaPath, $metaJson, $noBom)

        $revOut = (& $LdmCmd -y config revert $proj 2>&1 | ConvertTo-LdmText)
        $revCode = $LASTEXITCODE
        if ($revCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'config revert' exited ${revCode}, expected 0.`n   Output was: ${revOut}" }
        }

        # Literal Contains, not -match: a properties/JSON key's dots are regex
        # wildcards and -match is case-insensitive by default (LDM-#1855/#1860).
        $metaAfter = [System.IO.File]::ReadAllText($metaPath)
        if (-not $metaAfter.Contains('"release_type": "lts"')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: revert did not return release_type to the default." }
        }
        if (-not $metaAfter.Contains('"host_name": "custom.example.com"')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: revert changed host_name, which is state-bearing and must be refused." }
        }
        if (-not $revOut.Contains("virtualhost")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the refusal did not say WHY host_name was kept.`n   Output was: ${revOut}" }
        }

        # --force-key reverts the named one.
        & $LdmCmd -y config revert $proj --force-key host_name 2>&1 | Out-Null
        $metaForced = [System.IO.File]::ReadAllText($metaPath)
        if ($metaForced.Contains('"host_name": "custom.example.com"')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: '--force-key host_name' did not revert it." }
        }

        Remove-Item -Recurse -Force $proj -ErrorAction SilentlyContinue
    } finally {
        $env:LDM_HOME = $prevHome
        Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue
    }

    return @{ Ok = $true; Message = "[SUCCESS] Config reset-all and revert verified, including the state-bearing refusal (LDM-#1853/#1854)." }
}

function Test-AiOffline {
    # LDM-#2138: the offline slice of 'ldm ai'. The conversation itself needs
    # a third-party API, a 60-second timeout and a secret, so it is
    # deliberately NOT asserted. What is asserted needs nothing outside this
    # script's control:
    #
    #   1. 'ldm ai --help' exits 0.
    #   2. bare 'ldm -y ai' is not an argparse error (LDM-#1505); cmd_ai
    #      refuses it with "needs a question", exit 1.
    #   3. 'ldm -y ai <question>' with no key fails cleanly and RETURNS: -y
    #      makes UI.ask return its default, so UI.die fires before any network
    #      call. The aistudio URL must be printed first (LDM-#1971).
    #
    # Isolated LDM_HOME: an operator with a real gemini_api_key would
    # otherwise call Google. The third call is bounded with WaitForExit, so a
    # regression that prompts fails the check instead of hanging the suite.
    # Comparisons are -cmatch / .Contains (case-SENSITIVE), matching grep -F in
    # the shell half.
    #
    # Parity with verify_ai_offline in verify_e2e_refactor.sh.
    param($LdmCmd, $WorkDir, [int]$LimitSeconds = 60)

    $isoHome = Join-Path $WorkDir "ai-offline-home"
    if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $isoHome -Force | Out-Null

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    try {
        $null = & $LdmCmd ai --help 2>&1 | ConvertTo-LdmText
        $helpCode = $LASTEXITCODE
        if ($helpCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm ai --help' exited ${helpCode}, expected 0." }
        }

        $bareOut = & $LdmCmd -y ai 2>&1 | ConvertTo-LdmText
        $bareCode = $LASTEXITCODE
        if ($bareCode -eq 2 -or $bareOut.Contains("arguments are required")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: bare 'ldm -y ai' is an argparse error (exit ${bareCode}); the query positional must be optional (LDM-#1505).`n   Output was: ${bareOut}" }
        }
        if ($bareCode -ne 1 -or -not $bareOut.Contains("needs a question")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: bare 'ldm -y ai' should refuse with 'needs a question' and exit 1; got exit ${bareCode}.`n   Output was: ${bareOut}" }
        }

        # Bounded: Start-Process so the wait can be given up on.
        $exe = $LdmCmd
        $cmdInfo = Get-Command $LdmCmd -ErrorAction SilentlyContinue
        if ($null -ne $cmdInfo -and $cmdInfo.Source) { $exe = $cmdInfo.Source }
        $outLog = Join-Path $isoHome "ai-no-key.out.log"
        $errLog = Join-Path $isoHome "ai-no-key.err.log"
        $proc = Start-Process -FilePath $exe -ArgumentList @("-y", "ai", "status") -NoNewWindow -PassThru -RedirectStandardOutput $outLog -RedirectStandardError $errLog
        # Touching Handle caches it, so ExitCode is still readable after exit.
        $null = $proc.Handle
        if (-not $proc.WaitForExit($LimitSeconds * 1000)) {
            # LDM-#2389: ldm.exe is a PyInstaller one-file build; /T stops the
            # child as well as the bootloader.
            if (Get-Command taskkill.exe -ErrorAction SilentlyContinue) {
                & taskkill.exe /T /F /PID $proc.Id 2>$null | Out-Null
            } else {
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            }
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm -y ai <question>' with no key did not return within ${LimitSeconds}s -- it is prompting or calling the network (LDM-#2138)." }
        }
        $proc.WaitForExit()
        $keyCode = $proc.ExitCode
        $keyOut = ""
        foreach ($log in @($outLog, $errLog)) {
            if (Test-Path $log) { $keyOut += (Get-Content -Raw $log -ErrorAction SilentlyContinue) }
        }
        if ($null -eq $keyOut) { $keyOut = "" }

        if ($keyCode -eq 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm -y ai <question>' with no key exited 0; it must fail when no key is configured.`n   Output was: ${keyOut}" }
        }
        if (-not $keyOut.Contains("aistudio.google.com/app/apikey")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm -y ai <question>' with no key did not print where to get one (aistudio.google.com/app/apikey, LDM-#1971).`n   Output was: ${keyOut}" }
        }
        if (-not $keyOut.Contains("API Key is required")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm -y ai <question>' with no key failed (exit ${keyCode}) but not at the key check.`n   Output was: ${keyOut}" }
        }
    } finally {
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    }

    return @{ Ok = $true; Message = "[SUCCESS] 'ldm ai' offline slice verified: --help exits 0, bare form refuses without an argparse error, no-key run returns with the key URL (LDM-#2138)." }
}

function Test-RoundTripPreReadiness {
    # LDM-#2200: a POPULATED pre_readiness_seconds, asserted end to end. Every
    # other boot in this suite is 'ldm run --no-wait' then 'ldm wait', and
    # cmd_wait passes no total_start, so its span is null -- correctly
    # (LDM-#2199). Only a plain 'ldm run' reaches the branch that computes a
    # real one, and the .ldmp round trip is the suite's one such boot.
    #
    # Asserted: status "ready", pre_readiness_seconds a positive number, and
    # pre_readiness_seconds + elapsed_seconds no more than the measured wall
    # clock plus 2 s. No lower bound: work after readiness is outside both.
    #
    # Parity with check_roundtrip_pre_readiness in verify_e2e_refactor.sh.
    # Named so it can be exercised without a full E2E run.
    param([string]$StatusFile, [int]$WallSeconds)

    $lines = @()
    try {
        $st = Get-Content -Raw -Encoding UTF8 -Path $StatusFile -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return @{ Ok = $false; Lines = @("ERROR: could not read $StatusFile ($($_.Exception.Message)); LDM writes it on every boot that waits for readiness.") }
    }
    $status = $st.status
    $pre = $st.pre_readiness_seconds
    $elapsed = $st.elapsed_seconds
    $lines += "   recorded: status=$status pre_readiness_seconds=$pre elapsed_seconds=$elapsed; measured wall clock ${WallSeconds}s"

    $isNum = {
        param($v)
        ($null -ne $v) -and -not ($v -is [bool]) -and (
            ($v -is [int]) -or ($v -is [long]) -or ($v -is [double]) -or ($v -is [decimal]))
    }
    if ($status -cne "ready") {
        return @{ Ok = $false; Lines = $lines + "ERROR: the boot recorded status '$status', expected ready." }
    }
    if (-not (& $isNum $pre) -or $pre -le 0) {
        return @{ Ok = $false; Lines = $lines + "ERROR: a plain ldm run recorded pre_readiness_seconds as '$pre'; it passes total_start, so it must be a positive number (LDM-#2181/#2200)." }
    }
    if (-not (& $isNum $elapsed) -or $elapsed -lt 0) {
        return @{ Ok = $false; Lines = $lines + "ERROR: elapsed_seconds is '$elapsed', not a duration." }
    }
    $sum = [double]$pre + [double]$elapsed
    if ($sum -gt ($WallSeconds + 2)) {
        return @{ Ok = $false; Lines = $lines + ("ERROR: pre_readiness_seconds + elapsed_seconds = {0:N1}s, more than the {1}s the command took; the figures do not reconcile with the wall clock (LDM-#2181)." -f $sum, $WallSeconds) }
    }
    return @{ Ok = $true; Lines = $lines }
}

function Test-CascadingDefaultGuard {
    # LDM-#1651: 'ldm config set' writes the ROOT of ~/.ldmrc, while every
    # cascading default is read from its 'defaults' block whenever that block
    # exists (DefaultsManager._load). A key set the first way therefore landed
    # where nothing reads it, and 'ldm config' listed it back afterwards, so it
    # looked applied. Both halves are asserted here: the cascading key is
    # refused with the working command named, and a non-cascading key still
    # writes, because a guard that swallowed those would be its own regression.
    #
    # Runs against an isolated LDM_HOME on purpose. The failure being checked
    # for is a SUCCESSFUL write, so against a binary without the guard this
    # would otherwise modify the operator's real ~/.ldmrc -- and this suite
    # runs against the real home everywhere else.
    #
    # Parity with verify_cascading_default_guard in verify_e2e_refactor.sh.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "ldmrc-guard-home"
    if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $isoHome -Force | Out-Null
    $ldmrc = Join-Path $isoHome ".ldmrc"

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    try {
        $out = & $LdmCmd config set port 8081 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
        $wroteAfterRefusal = Test-Path $ldmrc

        if ($code -eq 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm config set port 8081' reported success. It writes the root of ~/.ldmrc, which the defaults resolver ignores, so the value has no effect (LDM-#1651).`n   Output was: ${out}" }
        }
        if ($out -notmatch "ldm defaults port 8081") {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the write was refused but the message did not name the command that works ('ldm defaults port 8081').`n   Output was: ${out}" }
        }
        if ($wroteAfterRefusal) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the write was refused but ~/.ldmrc was still created." }
        }

        # The other half: a key the defaults resolver does not own must still write.
        $plainOut = & $LdmCmd config set share_domain e2e.example.com 2>&1 | ConvertTo-LdmText
        $plainCode = $LASTEXITCODE
        $plainWritten = (Test-Path $ldmrc) -and ((Get-Content -Raw $ldmrc) -cmatch "e2e.example.com")
        if ($plainCode -ne 0 -or -not $plainWritten) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm config set share_domain' should still write ~/.ldmrc (exit ${plainCode}, written=${plainWritten}). The guard is too broad.`n   Output was: ${plainOut}" }
        }
    } finally {
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    }

    return @{ Ok = $true; Message = "[SUCCESS] Cascading default write refused with the working command named; non-cascading keys still write." }
}

function Test-ConfigAnswersFromTheDecidingStore {
    # LDM-#2174: 'ldm config' is two stores behind one command name -- the
    # document root of ~/.ldmrc, which 'config set' writes, and the 'defaults'
    # block, which 'config defaults' writes and which
    # DefaultsManager.get_resolved reads. That resolver is what every
    # project-creation decision consults.
    #
    # _load returns data["defaults"] whenever that key is present, so a
    # top-level value is invisible to it. The fixture below carries the
    # CONFLICT shape on purpose: a test written against a tidy config cannot
    # see this defect at all.
    #
    # Measured against the pre-fix binary (38ee1ee3~1): 'config get
    # database_mode' answered 'shared' while every project got 'isolated' --
    # the command reported the opposite of what the system did -- and the
    # listing printed the block as one collapsed value with the credential
    # inside it verbatim.
    #
    # Isolated LDM_HOME, like the two guards above: the fixture is a
    # deliberately broken ~/.ldmrc and must never be the operator's.
    #
    # Comparisons are -cne and -clike (case-SENSITIVE). The shell half uses
    # exact string tests, and -eq/-like would let the two disagree on
    # identical correct output.
    #
    # Parity with verify_config_answers_from_the_deciding_store in
    # verify_e2e_refactor.sh.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "config-store-home"
    if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $isoHome -Force | Out-Null
    $ldmrc = Join-Path $isoHome ".ldmrc"
    # No BOM. On Windows PowerShell 5.1 `Out-File -Encoding utf8` writes one,
    # and LDM read the BOM'd file as invalid JSON: the listing came back empty
    # (no marker, so this check failed) and `config get` fell back to the
    # built-in default -- which is 'isolated', so that half passed by
    # coincidence. pwsh 7 writes no BOM. The bash half writes none either.
    [System.IO.File]::WriteAllText($ldmrc, '{"defaults": {"database_mode": "isolated", "ngrok_authtoken": "e2e-secret-value"}, "database_mode": "shared"}', (New-Object System.Text.UTF8Encoding $false))

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    try {
        $answeredRaw = (& $LdmCmd config get database_mode 2>&1 | ConvertTo-LdmText)
        $answered = ($answeredRaw -split "`n" | Where-Object { $_.Trim() } | Select-Object -Last 1)
        if ($null -ne $answered) { $answered = $answered.Trim() }
        if ($answered -cne "isolated") {
            return @{ Ok = $false; Message = "[ERROR] 'config get database_mode' answered '$answered', expected 'isolated' (LDM-#2174). The defaults block is what DefaultsManager resolves, so the top-level value is inert -- reporting it reports the opposite of what every project actually gets." }
        }

        $listing = (& $LdmCmd config 2>&1 | ConvertTo-LdmText)
        if ($listing -clike "*e2e-secret-value*") {
            return @{ Ok = $false; Message = "[ERROR] 'ldm config' printed a credential from inside the defaults block verbatim (LDM-#2174). LDM-#1970 masks credential-shaped KEY NAMES, and 'defaults' is not one." }
        }
        if (-not ($listing -clike "*shadowed*")) {
            return @{ Ok = $false; Message = "[ERROR] 'ldm config' did not mark the top-level 'database_mode' as shadowed (LDM-#2174). Both values are listed, so without the marker the reader cannot tell which one the system uses." }
        }
    }
    finally {
        $env:LDM_HOME = $prevHome
        if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    }

    return @{ Ok = $true; Message = "[SUCCESS] 'ldm config' answers from the deciding store, expands the defaults block and redacts inside it (LDM-#2174)." }
}

function Test-ForceIsNotAPositional {
    # LDM-#1835. '--force' was declared once on a shared parent parser, and
    # argparse 'parents=' copies action REFERENCES. A conflict_handler="resolve"
    # child that redeclared '-f' or '--force' emptied option_strings on the
    # object all 103 subparsers held. argparse renders such an action as a
    # POSITIONAL, and a positional with nargs=0 always matches -- so 'force'
    # was True on every invocation of 54 commands with no flag passed, which
    # disabled every guard reading args.force.
    #
    # This asserts the visible symptom on the real binary. The parsed value is
    # covered by test_force_is_not_always_on.py; the guards it gates fire only
    # on paths this script cannot reach safely (forcing a downgrade, bypassing
    # a failed verification).
    param([string]$LdmCmd)

    $out = & $LdmCmd run --help 2>&1 | ConvertTo-LdmText

    # -cmatch, not -match: PowerShell's -match is CASE-INSENSITIVE by default,
    # so it matched the wrapped description line of --jvm-tiered-stop-at-level,
    # which begins "Force -XX:TieredStopAtLevel=1 ...". The bash half used a
    # case-sensitive grep and passed, so the two halves disagreed on identical
    # output -- a parity defect, not a Windows-only bug.
    #
    # Also anchor on argparse's exact two-space option indent: a wrapped
    # description line is indented 24, so the indent alone distinguishes them.
    if ($out -cmatch '(?m)^  force\s') {
        $line = ($out -split "`n" | Where-Object { $_ -cmatch '^  force\s' } | Select-Object -First 1)
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm run --help' renders --force as a bare positional.`n   That is LDM-#1835: the flag is not merely mis-rendered, it is permanently ON`n   for every command sharing the parent parser.`n   | ${line}" }
    }

    if ($out -notmatch '--force') {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm run --help' does not mention --force at all." }
    }

    return @{ Ok = $true; Message = "[SUCCESS] '--force' renders as an option, not an always-firing positional (LDM-#1835)." }
}

function Test-ContainerNameHonoured {
    # LDM-#1836. '-c/--container' was accepted and read by nothing: the project
    # was named after its directory instead, silently.
    #
    # The value is stored SANITISED, which is what this asserts. composer.py
    # runs the name through sanitize_id() before stamping the ownership labels,
    # while prune.py reads meta["container_name"] raw to decide which projects
    # are live. A raw value would be labelled as one string and matched as
    # another, and prune would offer a LIVE project's containers as orphans.
    param([string]$LdmCmd, [string]$WorkDir)

    $isoHome = Join-Path $WorkDir 'cname-home'
    $runDir  = Join-Path $WorkDir 'cname-work'
    $proj    = 'ldmcname'
    $requested = 'LDM Cname'
    $expected  = 'LDM-Cname'

    Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $runDir | Out-Null

    $prevHome = $env:LDM_HOME
    $prevLoc  = Get-Location
    $env:LDM_HOME = $isoHome
    Set-Location $runDir

    try {
        # --no-up: the meta write is what is under test, so booting Liferay
        # would cost minutes for no additional signal.
        $out = & $LdmCmd run $proj -c $requested --no-up -y 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm run --container' exited ${LASTEXITCODE}.`n   Output was: ${out}" }
        }

        $metaFile = Get-ChildItem -Path $runDir -Filter 'meta' -Recurse -File -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $metaFile) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: no project 'meta' file was written under ${runDir}." }
        }

        $meta = Get-Content -Raw $metaFile.FullName | ConvertFrom-Json
        $stored = $meta.container_name

        if (-not $stored) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: meta carries no container_name -- '--container' was ignored (LDM-#1836)." }
        }
        if ($stored -ceq $requested) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: container_name was stored RAW as '${stored}'.`n   composer sanitises before labelling and prune matches raw, so a live`n   project would be offered as an orphan (LDM-#1836)." }
        }
        if ($stored -cne $expected) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: expected container_name '${expected}', got '${stored}'." }
        }

        # LDM-#1836 second half: a bulk project_meta.update() reset
        # container_name to the project id AFTER the flag was honoured, while
        # db_container_name -- derived earlier and absent from that dict --
        # kept the flag's value. Assert they agree, or a split-brain naming
        # passes unnoticed.
        if ($meta.db_container_name -cne "${expected}-db") {
            return @{ Ok = $false; Message = "[ERROR] ERROR: split naming -- container_name '${stored}' but db_container_name '$($meta.db_container_name)' (LDM-#1836)." }
        }

        return @{ Ok = $true; Message = "[SUCCESS] '--container' is honoured and stored sanitised as '${expected}' (LDM-#1836)." }
    }
    finally {
        Set-Location $prevLoc
        & $LdmCmd rm $proj --delete -y 2>&1 | Out-Null
        $env:LDM_HOME = $prevHome
        Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    }
}

function Test-GuidePrecedence {
    # LDM-#1824. 'ldm guide' advertised three precedence levels, one of which
    # (.ldm/config.json) does not exist, omitted the project meta file, and
    # recommended 'ldm config set database_mode' -- which LDM refuses, because
    # 'ldm config set' writes where the defaults resolver never looks. It is
    # step 1 of docs/tutorials/first_5_minutes.md.
    param([string]$LdmCmd)

    # -y is required, not cosmetic. guide.py resolves
    # `non_interactive = args.non_interactive or not sys.stdin.isatty()`, so on
    # a real terminal `ldm guide` enters an input() menu loop and blocks
    # forever. It only appeared to work when first written because the test
    # harness had no tty.
    $out = & $LdmCmd -y guide 2>&1 | ConvertTo-LdmText

    if ($out -match [regex]::Escape('.ldm/config.json')) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm guide' still names .ldm/config.json as a precedence level.`n   No such cascade level exists (LDM-#1824)." }
    }
    if ($out -match 'ldm config set\s+database_mode') {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm guide' recommends 'ldm config set database_mode', which LDM refuses for any cascading default (LDM-#1824)." }
    }
    if ($out -notmatch 'ldm defaults') {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm guide' offers no working way to set a default." }
    }

    return @{ Ok = $true; Message = "[SUCCESS] 'ldm guide' describes the real precedence and a command that works (LDM-#1824)." }
}

function Test-InitAcceptsTagPrefix {
    # LDM-#2168. 'ldm init --tag-prefix 2026.q3' was refused with
    # 'unrecognized arguments: --tag-prefix 2026.q3', so the command a new user
    # reaches for first could not scope tag discovery to a release line.
    #
    # Asserted as a PARSE, with nothing run: a sentinel option no parser knows
    # rides along, so argparse refuses before cmd_init runs and names every
    # argument it did not recognise. A fixed binary names only the sentinel; a
    # broken one names '--tag-prefix 2026.q3' with it. test_init_tag_prefix.py
    # covers the value reaching discovery. Parity with the bash half.
    param([string]$LdmCmd)

    $sentinel = '--ldm-e2e-not-an-option'
    $out = & $LdmCmd init ldm-e2e-tag-prefix --tag-prefix 2026.q3 $sentinel 2>&1 | ConvertTo-LdmText
    $code = $LASTEXITCODE

    $refused = ($out -split "`n" | Where-Object { $_.Contains('unrecognized arguments:') } | Select-Object -First 1)
    if ($code -ne 2 -or -not $refused -or -not $refused.Contains($sentinel)) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm init ... ${sentinel}' did not fail at the parser (exit ${code}), so the parse of --tag-prefix could not be observed.`n   Output was: ${out}" }
    }
    if ($refused.Contains('--tag-prefix')) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm init' does not accept --tag-prefix (LDM-#2168).`n   | ${refused}" }
    }
    return @{ Ok = $true; Message = "[SUCCESS] 'ldm init' accepts --tag-prefix; the parser refused only the sentinel (LDM-#2168)." }
}

function Test-ConfigEnvRefusesOtherService {
    # LDM-#2384. 'ldm config env -s <service> KEY=VAL' parsed -s and then
    # dropped it, so the variable was written into custom_env -- which the
    # composer applies to the LIFERAY container only. The fix refuses any
    # service but Liferay, before the project is even resolved.
    #
    # Asserted on exit 1, the refusal naming the service (exit 1 alone also
    # means "Docker not accessible"), and the project's meta left unchanged.
    # Parity with the bash half.
    param([string]$LdmCmd, [string]$WorkDir)

    $isoHome = Join-Path $WorkDir 'envsvc-home'
    $projDir = Join-Path $WorkDir 'envsvc-proj'
    $probeVar = 'LDM_E2E_2384_PROBE'

    Remove-Item -Recurse -Force $isoHome, $projDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $projDir | Out-Null
    $metaPath = Join-Path $projDir 'meta'
    $before = '{"container_name": "envsvc-proj", "tag": "2026.q1.7-lts", "custom_env": "{\"EXISTING\": \"1\"}"}'
    [System.IO.File]::WriteAllText($metaPath, $before, (New-Object System.Text.UTF8Encoding $false))

    $prevHome = $env:LDM_HOME
    $prevFault = $env:PYTHONFAULTHANDLER
    $prevLoc = Get-Location
    $env:LDM_HOME = $isoHome
    # Parity with the bash half: a fatal error at interpreter shutdown dumps
    # every thread's stack instead of only its last lines.
    $env:PYTHONFAULTHANDLER = '1'
    Set-Location $projDir
    try {
        $out = & $LdmCmd -y --no-color config env -s my-ext "${probeVar}=1" 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
    }
    finally {
        Set-Location $prevLoc
        $env:LDM_HOME = $prevHome
        $env:PYTHONFAULTHANDLER = $prevFault
    }
    $after = [System.IO.File]::ReadAllText($metaPath)
    Remove-Item -Recurse -Force $isoHome, $projDir -ErrorAction SilentlyContinue

    $verdict = $null
    if ($code -ne 1) {
        $verdict = "'ldm config env -s my-ext' exited ${code}; expected 1 (LDM-#2384)."
    }
    elseif (-not $out.Contains("cannot target service 'my-ext'")) {
        $verdict = "'ldm config env -s my-ext' exited 1, but not for the service refusal (LDM-#2384)."
    }
    elseif ($after -cne $before) {
        $verdict = "'ldm config env -s my-ext' refused, yet the project's meta changed (LDM-#2384)."
    }
    if ($verdict) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: ${verdict}`n   Output was: ${out}" }
    }
    return @{ Ok = $true; Message = "[SUCCESS] 'ldm config env -s <non-liferay service>' is refused with exit 1 and nothing is written (LDM-#2384)." }
}

function Test-DoctorWarnsMissingOAuthErcList {
    # LDM-#2407. config-node's lxcConfig.oauthApplication(erc) resolves only
    # ERCs listed in LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES, which
    # only the extension author writes (in LCP.json), and config-node 0.4.1
    # throws an unhelpful TypeError without it. 'ldm doctor' now warns.
    #
    # Static fixture, no boot: doctor reads the project from the working
    # directory and walks it for LCP.json whether or not anything runs. Its
    # exit code is NOT asserted -- a throwaway project with no compose file or
    # licence fails other doctor checks by design. Asserted: the warn row, the
    # hint carrying the exact line to add ('--detailed' prints hints), and
    # silence once the variable is present. Parity with the bash half.
    param([string]$LdmCmd, [string]$WorkDir)

    $isoHome = Join-Path $WorkDir 'ercdoc-home'
    $projDir = Join-Path $WorkDir 'ercdoc-proj'
    $cx = Join-Path (Join-Path $projDir 'client-extensions') 'svc'
    $var = 'LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES'
    $noBom = New-Object System.Text.UTF8Encoding $false

    Remove-Item -Recurse -Force $isoHome, $projDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $cx | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $projDir 'meta'), '{"container_name": "ercdoc-proj", "tag": "2026.q1.7-lts"}', $noBom)
    $yaml = "svc-oahs:`n    .serviceAddress: localhost:3001`n    name: Svc Headless Server`n    scopes:`n        -   Liferay.Headless.Delivery.everything`n    type: oAuthApplicationHeadlessServer`n"
    [System.IO.File]::WriteAllText((Join-Path $cx 'client-extension.yaml'), $yaml, $noBom)
    [System.IO.File]::WriteAllText((Join-Path $cx 'LCP.json'), '{"id": "svc", "kind": "Deployment", "env": {}}', $noBom)
    [System.IO.File]::WriteAllText((Join-Path $cx 'Dockerfile'), "FROM node:22`n", $noBom)
    [System.IO.File]::WriteAllText((Join-Path $cx 'package.json'), '{"dependencies": {"@rotty3000/config-node": "^0.4.1"}}', $noBom)

    $prevHome = $env:LDM_HOME
    $prevLoc = Get-Location
    $env:LDM_HOME = $isoHome
    Set-Location $projDir
    $verdict = $null
    try {
        $out = & $LdmCmd --no-color doctor --detailed 2>&1 | ConvertTo-LdmText
        $row = ($out -split "`n" | Where-Object { $_.Contains('OAuth ERC List') -and $_.Contains('Missing (client-extensions/svc)') } | Select-Object -First 1)
        if (-not $row) {
            $verdict = "'ldm doctor' did not warn that client-extensions/svc's LCP.json lacks ${var} (LDM-#2407)."
        }
        elseif (-not $out.Contains("`"${var}`": `"svc-oahs`"")) {
            $verdict = "'ldm doctor' warned, but its hint does not carry the line to add (LDM-#2407)."
        }
        else {
            [System.IO.File]::WriteAllText((Join-Path $cx 'LCP.json'), "{`"id`": `"svc`", `"kind`": `"Deployment`", `"env`": {`"${var}`": `"svc-oahs`"}}", $noBom)
            $quiet = & $LdmCmd --no-color doctor --detailed 2>&1 | ConvertTo-LdmText
            if ($quiet.Contains('OAuth ERC List')) {
                $verdict = "'ldm doctor' still warns once LCP.json lists the ERC, so the warning is not specific (LDM-#2407)."
                $out = $quiet
            }
        }
    }
    finally {
        Set-Location $prevLoc
        $env:LDM_HOME = $prevHome
        Remove-Item -Recurse -Force $isoHome, $projDir -ErrorAction SilentlyContinue
    }

    if ($verdict) {
        $said = ($out -split "`n" | Where-Object { $_.Contains('OAuth') -or $_.Contains('ERC') -or $_.Contains('Traceback') } | Select-Object -First 5) -join "`n   "
        return @{ Ok = $false; Message = "[ERROR] ERROR: ${verdict}`n   doctor said: ${said}" }
    }
    return @{ Ok = $true; Message = "[SUCCESS] 'ldm doctor' warns for a config-node microservice whose LCP.json lacks ${var}, and is quiet once it is set (LDM-#2407)." }
}

function Test-MacPinRefusal {
    # LDM-#1808: exercise the MAC pin's REFUSAL, which had never executed.
    #
    # LDM-#1798 established that exit 3 was unreachable by any supported
    # command: 'mac_address' is part of the compose service spec, so 'ldm run'
    # recreates the container whenever it changes and the values always agree.
    # 'ldm restart' is the route that leaves a stale container, and as of that
    # fix it is where the check runs.
    #
    # No remote node and no licence are needed. A target named anything other
    # than 'local', pointed at 127.0.0.1, is checked (configured_mac skips only
    # the reserved name) while compose drives the LOCAL daemon (is_local_host).
    # That combination is deliberate: a proposal to skip the check for any
    # loopback host was rejected under LDM-#1804, because on AWS a loopback
    # address can front a genuinely remote daemon via an SSH tunnel or nginx.
    #
    # '--no-wait' is what makes this ~40s rather than a full boot: the container
    # only has to exist for its MAC to be readable.
    #
    # Parity with verify_mac_pin_refusal in verify_e2e_refactor.sh.
    param($LdmCmd, $WorkDir)
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    $bootPort = Get-FreeSslTestPort -Preferred 8080

    $isoHome = Join-Path $WorkDir "mac-refusal-home"
    $runDir = Join-Path $WorkDir "mac-refusal-work"
    $node = "ldm-macrefuse-node"
    $proj = "ldmmacrefuse"
    $macA = "02:aa:bb:cc:dd:01"
    $macB = "02:aa:bb:cc:dd:02"

    foreach ($d in @($isoHome, $runDir)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    $startLocation = Get-Location
    try {
        $out = & $LdmCmd -y target add $node --host 127.0.0.1 --mac-address $macA 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not register the pinned target.`n   Output was: ${out}" }
        }

        Set-Location $runDir
        $out = & $LdmCmd run $proj --node $node -y -t 2026.q1.7-lts --no-wait --port $bootPort 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not start the pinned project.`n   Output was: ${out}" }
        }

        $actual = (& docker inspect -f '{{range .NetworkSettings.Networks}}{{.MacAddress}}{{end}}' $proj 2>&1 | ConvertTo-LdmText).Trim()
        if ($actual -ne $macA) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the container did not take the pinned MAC (got '${actual}', wanted ${macA}). Compose accepted the request but the toolchain did not honour it (LDM-#1752)." }
        }

        # Change what is CONFIGURED, leaving the running container alone: this
        # is the only way to make the two disagree -- 'ldm run' would recreate it.
        & $LdmCmd target add $node --mac-address $macB 2>&1 | Out-Null
        $ldmrc = Join-Path $isoHome ".ldmrc"
        if (-not ((Test-Path $ldmrc) -and ((Get-Content -Raw $ldmrc) -cmatch [regex]::Escape($macB)))) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not change the configured MAC to ${macB}." }
        }

        $restartOut = & $LdmCmd restart $proj 2>&1 | ConvertTo-LdmText
        $restartCode = $LASTEXITCODE

        if ($restartCode -ne 3) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm restart' exited ${restartCode}; the MAC refusal did not fire.`n        The container carries ${macA} while ${macB} is configured, so this must exit 3.`n        Left unchecked it boots healthy, logs 'License registered' and serves the DXP`n        Activation page instead of Sign In (LDM-#1752/#1798).`n   Output was: ${restartOut}" }
        }
        if (($restartOut -notmatch [regex]::Escape($macA)) -or ($restartOut -notmatch [regex]::Escape($macB))) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the refusal did not name both the actual and configured MAC.`n   Output was: ${restartOut}" }
        }
    } finally {
        & $LdmCmd rm $proj --delete -y 2>&1 | Out-Null
        & docker rm -f $proj "$proj-db" 2>&1 | Out-Null
        Set-Location $startLocation
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        foreach ($d in @($isoHome, $runDir)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
    }

    return @{ Ok = $true; Message = "[SUCCESS] A stale container's MAC is refused with exit 3, naming both values (LDM-#1798)." }
}

function Test-ContainersRemovedVolumesIntact {
    # LDM-#1873: end-to-end coverage for LDM-#1870's fix. 'ldm list' used to
    # report a project whose containers were removed entirely (e.g. 'docker
    # rm', volumes intact) as merely "Stopped" -- indistinguishable from a
    # project that just needs 'ldm start'. 'ldm start' then reached 'docker
    # compose start', which only starts EXISTING containers and never
    # creates them, surfacing compose's own raw "service ... has no
    # container to start" error instead of refusing up front.
    #
    # This drives the real repro against real Docker: boot a project,
    # 'docker rm -f' its containers directly, and assert 'ldm list' now
    # reports "Not Created" (not "Stopped"), 'ldm start' refuses with exit 1
    # naming 'ldm run', and 'ldm run' recreates the stack from the
    # surviving named volume with no data loss -- proven by a marker file
    # written into the data volume before removal and read back after
    # recreation, not merely by the absence of a crash.
    #
    # '--no-wait' is what keeps this to about a minute rather than a full
    # Liferay boot: the container only has to exist (and its data volume be
    # mountable) for the repro to be exercised -- same reasoning as
    # Test-MacPinRefusal above.
    #
    # Parity with verify_containers_removed_volumes_intact in
    # verify_e2e_refactor.sh.
    param([string]$LdmCmd, [string]$WorkDir)
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    $bootPort = Get-FreeSslTestPort -Preferred 8080

    $isoHome = Join-Path $WorkDir 'notcreated-home'
    $runDir  = Join-Path $WorkDir 'notcreated-work'
    $proj    = 'ldmcontainersgone'
    $markerPath = '/opt/liferay/data/.ldm-e2e-marker'
    $markerVal  = "e2e-$TEST_PORT"

    Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $runDir | Out-Null

    $prevHome = $env:LDM_HOME
    $prevLoc  = Get-Location
    $env:LDM_HOME = $isoHome
    Set-Location $runDir

    try {
        $out = & $LdmCmd run $proj -y -t 2026.q1.7-lts --no-wait --port $bootPort 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not start the project (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
        }

        $exists = $false
        for ($i = 0; $i -lt 30; $i++) {
            $running = (& docker ps --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
            if ($running.Contains($proj)) { $exists = $true; break }
            Start-Sleep -Seconds 1
        }
        if (-not $exists) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the app container never came up after 'ldm run' -- cannot exercise the removal repro." }
        }

        $wrote = $false
        for ($i = 0; $i -lt 15; $i++) {
            & docker exec $proj sh -c "echo '$markerVal' > '$markerPath'" *> $null
            if ($LASTEXITCODE -eq 0) { $wrote = $true; break }
            Start-Sleep -Seconds 1
        }
        if (-not $wrote) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not write the data-volume marker before removal; cannot prove data survival." }
        }

        # The repro itself: remove the containers directly, exactly as a
        # manual 'docker rm' cleanup (or a daemon losing its state) would.
        # The named volumes are untouched -- only 'docker volume rm' removes
        # those.
        & docker rm -f $proj "$proj-db" *> $null

        $stillThere = (& docker ps -a --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
        if ($stillThere.Contains($proj)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'docker rm -f' did not actually remove the container; the repro state was never reached." }
        }

        # 1. LDM-#1870: 'ldm list' must report "Not Created", not "Stopped".
        $listOut = & $LdmCmd list 2>&1 | ConvertTo-LdmText
        if (-not $listOut.Contains('Not Created')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm list' did not report 'Not Created' for a project whose containers were removed (LDM-#1870).`n   Output was: ${listOut}" }
        }
        if ($listOut.Contains('Stopped')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm list' still reports 'Stopped' for a project with no containers at all --`n   indistinguishable from one that merely needs 'ldm start' (LDM-#1870).`n   Output was: ${listOut}" }
        }

        # 2. LDM-#1870: 'ldm start' must refuse up front (exit 1) naming
        #    'ldm run', rather than letting 'docker compose start' surface
        #    its own raw error.
        $startOut = & $LdmCmd start $proj 2>&1 | ConvertTo-LdmText
        $startCode = $LASTEXITCODE
        if ($startCode -ne 1) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' exited ${startCode} for a project with no containers; expected 1 (LDM-#1870).`n   Output was: ${startOut}" }
        }
        if (-not $startOut.Contains('ldm run')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' refused but did not name 'ldm run' (LDM-#1870).`n   Output was: ${startOut}" }
        }

        # 3. 'ldm run' must recreate the stack from the surviving named
        #    volume -- no data loss.
        $out = & $LdmCmd run $proj -y -t 2026.q1.7-lts --no-wait --port $bootPort 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm run' could not recreate '${proj}' after its containers were removed (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
        }

        for ($i = 0; $i -lt 30; $i++) {
            $running = (& docker ps --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
            if ($running.Contains($proj)) { break }
            Start-Sleep -Seconds 1
        }

        $markerRead = ''
        for ($i = 0; $i -lt 15; $i++) {
            $markerRead = ((& docker exec $proj cat $markerPath 2>$null) -join '').Trim()
            if ($markerRead) { break }
            Start-Sleep -Seconds 1
        }

        if ($markerRead -cne $markerVal) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the data-volume marker did not survive recreation (got '${markerRead}', wanted '${markerVal}').`n   'ldm run' recreated the container against a FRESH volume instead of the surviving one -- data loss." }
        }

        return @{ Ok = $true; Message = "[SUCCESS] Removed containers report 'Not Created' (not 'Stopped'), 'ldm start' refuses naming 'ldm run' (exit 1), and 'ldm run' recreates from the surviving volume with no data loss (LDM-#1870/#1873)." }
    }
    finally {
        Set-Location $prevLoc
        & $LdmCmd rm $proj --delete -y 2>&1 | Out-Null
        & docker rm -f $proj "$proj-db" 2>&1 | Out-Null
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    }
}

function Test-LocalDeleteStaysLocal {
    # LDM-#2077: parity with verify_local_delete_stays_local in
    # verify_e2e_refactor.sh.
    #
    # '--delete' now removes the project directory ON THE NODE as well as
    # locally. A LOCAL project must never reach that path:
    # remove_project_from_target returns None when the target is local, and a
    # regression in that guard would attempt an ssh for every local user.
    #
    # The suite already runs '--delete' dozens of times, so the local path is
    # exercised. Exercised is not asserted -- a teardown that quietly tried to
    # reach a node would still have torn the project down.
    #
    # Anchored on "on node '", which appears in exactly three places in
    # ldm_core, all of them the node-removal code.
    #
    # '--no-up': the deletion is what is under test.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "localdel-home"
    $runDir = Join-Path $WorkDir "localdel-work"
    $proj = "ldmlocaldel"

    foreach ($d in @($isoHome, $runDir)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    $startLocation = Get-Location
    try {
        Set-Location $runDir
        $out = & $LdmCmd run $proj --no-up -y 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not create the local project (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
        }

        # Where LDM actually put it. '--delete's whole promise is that this
        # stops existing, and until LDM-#2077 nothing in either suite asserted
        # it -- the other 48 '--delete' calls here are teardowns, which succeed
        # whether or not the directory goes. The same shape as the defect: a
        # promise nobody checked.
        $projDir = Get-ChildItem -Path $runDir -Directory -Recurse -Depth 1 -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq $proj } | Select-Object -First 1
        if ($null -eq $projDir) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: no project directory was created under ${runDir}; nothing to delete." }
        }

        $delOut = & $LdmCmd rm $proj --delete -y 2>&1 | ConvertTo-LdmText
        $delCode = $LASTEXITCODE
        if ($delCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm rm --delete' on a LOCAL project exited ${delCode}.`n   Output was: ${delOut}" }
        }

        if (Test-Path $projDir.FullName) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: '--delete' left the project directory behind (LDM-#2077).`n        $($projDir.FullName) still exists. The flag's help says it will permanently delete its directory from disk.`n   Output was: ${delOut}" }
        }

        # -cmatch, not -match: -match is case-INSENSITIVE in PowerShell, so
        # the two suites would disagree about identical correct output.
        if ($delOut -cmatch [regex]::Escape("on node '")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a local project's deletion announced a node removal (LDM-#2077).`n        remove_project_from_target must return early when the target is local.`n   Output was: ${delOut}" }
        }
    } finally {
        Set-Location $startLocation
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        foreach ($d in @($isoHome, $runDir)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
    }

    return @{ Ok = $true; Message = "[SUCCESS] '--delete' removed the project directory, and stayed local." }
}

function Test-TeardownSparesPrefixedProject {
    # LDM-#2777: parity with verify_teardown_spares_prefixed_project in
    # verify_e2e_refactor.sh.
    #
    # Removing a project must never touch another project whose name merely
    # starts with the same prefix. Teardown swept leftovers with
    # 'name=^/<p>-' (containers) and 'name=^<p>-' (volumes), so
    # 'ldm rm demo --delete' destroyed 'demo-staging's containers AND its
    # database volume, while the confirmation named only 'demo'.
    #
    # No Liferay boot: both projects are created with --no-up, and each gets a
    # stopped container and volumes carrying exactly the labels LDM stamps.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "pfx-home"
    $runDir = Join-Path $WorkDir "pfx-work"
    $proj = "ldmpfx$TEST_PORT"
    $sibling = "$proj-staging"
    $suffixes = @("data", "state", "db-db-data")

    $cleanup = {
        & docker rm -f $proj $sibling 2>&1 | Out-Null
        foreach ($s in $suffixes) {
            & docker volume rm -f "$proj-$s" "$sibling-$s" 2>&1 | Out-Null
        }
        foreach ($d in @($isoHome, $runDir)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
    }
    & $cleanup
    foreach ($d in @($isoHome, $runDir)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    $startLocation = Get-Location
    try {
        Set-Location $runDir
        foreach ($name in @($proj, $sibling)) {
            $out = & $LdmCmd run $name --no-up -y 2>&1 | ConvertTo-LdmText
            if ($LASTEXITCODE -ne 0) {
                return @{ Ok = $false; Message = "[ERROR] ERROR: could not create project '$name' (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
            }
            foreach ($s in $suffixes) {
                & docker volume create --label "com.liferay.ldm.project=$name" --label "com.liferay.ldm.managed=true" "$name-$s" 2>&1 | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    return @{ Ok = $false; Message = "[ERROR] ERROR: could not create volume $name-$s." }
                }
            }
            & docker create --name $name --label "com.liferay.ldm.project=$name" --label "com.docker.compose.project=$name" alpine:3 true 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) {
                return @{ Ok = $false; Message = "[ERROR] ERROR: could not create container $name." }
            }
        }

        # LDM-#2778: a project LDM creates records it, once. 'ldm run --no-up'
        # is a real creation path, unlike the smoke project's hand-written meta.
        $createdRaw = $null | & $LdmCmd info $proj --json --meta 2>$null
        $createdProblem = $null
        try {
            $createdMeta = (ConvertFrom-LdmJson -Raw $createdRaw -Label "info --json --meta").meta
            if ($null -eq $createdMeta) { throw "no meta object" }
            foreach ($key in @("created_at", "created_by", "created_on")) {
                if ([string]::IsNullOrEmpty([string]$createdMeta.$key)) { throw "$key missing" }
            }
            if ([string]$createdMeta.created_via -cne "run") { throw "created_via is not run: '$($createdMeta.created_via)'" }
            # The raw string: ConvertFrom-Json on PowerShell 7 turns ISO
            # strings into DateTime and loses the offset.
            if (([string]$createdRaw) -cnotmatch '"created_at"\s*:\s*"[^"]*T[^"]*(Z|[+-]\d\d:\d\d)"') { throw "created_at has no timezone" }
        } catch {
            $createdProblem = "$_"
        }
        if ($createdProblem) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a project created by 'ldm run --no-up' carries no creation record (LDM-#2778): ${createdProblem}`n   Output was: ${createdRaw}" }
        }

        $delOut = & $LdmCmd rm $proj --delete -y 2>&1 | ConvertTo-LdmText
        $delCode = $LASTEXITCODE

        $lost = @()
        $kept = @()
        & docker container inspect $sibling 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { $lost += "container $sibling" }
        & docker container inspect $proj 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0) { $kept += "container $proj" }
        foreach ($s in $suffixes) {
            & docker volume inspect "$sibling-$s" 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { $lost += "volume $sibling-$s" }
            & docker volume inspect "$proj-$s" 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) { $kept += "volume $proj-$s" }
        }

        & $LdmCmd rm $sibling --delete -y 2>&1 | Out-Null

        if ($delCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm rm $proj --delete -y' exited ${delCode}.`n   Output was: ${delOut}" }
        }
        if ($lost.Count -gt 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: removing '$proj' destroyed another project's resources (LDM-#2777):`n     $($lost -join "`n     ")`n   Output was: ${delOut}" }
        }
        if ($kept.Count -gt 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm rm $proj --delete' left its own resources behind:`n     $($kept -join "`n     ")`n   Output was: ${delOut}" }
        }
    } finally {
        Set-Location $startLocation
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        & $cleanup
    }

    return @{ Ok = $true; Message = "[SUCCESS] '--delete' removed '$proj' and left '$sibling' untouched (LDM-#2777); a created project records its creation (LDM-#2778)." }
}

function Test-NodeDeleteAnnouncesAndDegrades {
    # LDM-#2080: parity with verify_node_delete_announces_and_degrades in
    # verify_e2e_refactor.sh.
    #
    # The LOCAL half of '--delete' is asserted above; the NODE half was not,
    # because the suite has no node and deliberately requires none.
    #
    # It does not need one. A project whose meta names an unregistered
    # target resolves, by config.py's own fallback, to
    # TargetNode(name=X, host=X) -- so the whole node path runs: the
    # announcement, the teardown degradation, remote path construction, the
    # ssh attempt, the failure branch, and the local removal that must still
    # happen. Only a SUCCESSFUL remote rm is out of reach, and that needs a
    # second machine.
    #
    # An unresolvable '.invalid' hostname is used rather than a TEST-NET-1
    # address: DNS failure is immediate and depends on nothing, where a
    # TEST-NET-1 connect costs the ConnectTimeout and depends on routing.
    #
    # Only safe since LDM-#2094 bounded that ssh, and only passable since
    # LDM-#2096 stopped an unreachable node failing the whole removal.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "nodedel-home"
    $runDir = Join-Path $WorkDir "nodedel-work"
    $proj = "ldmnodedel"
    $node = "ldm-no-such-node-${TEST_PORT}.invalid"

    foreach ($d in @($isoHome, $runDir)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    $startLocation = Get-Location
    try {
        Set-Location $runDir
        $out = & $LdmCmd run $proj --no-up -y 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not create the project for the node-delete check (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
        }

        $projDir = Join-Path $runDir $proj
        $metaFile = Join-Path $projDir "meta"
        if (-not (Test-Path $metaFile)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: no meta file at ${metaFile}; cannot point the project at a node." }
        }

        # read_meta accepts JSON or key=value, so both are handled rather
        # than assumed -- the file LDM actually writes is what it reads back.
        $metaRaw = (Get-Content -Raw -Path $metaFile).Trim()
        if ($metaRaw.StartsWith("{")) {
            $metaObj = $metaRaw | ConvertFrom-Json
            $metaObj | Add-Member -NotePropertyName "target" -NotePropertyValue $node -Force
            $metaText = ($metaObj | ConvertTo-Json -Depth 20)
        } else {
            $kept = @($metaRaw -split "`n" | Where-Object { -not $_.TrimStart().StartsWith("target=") })
            $metaText = (($kept + "target=$node") -join "`n")
        }

        # LDM-#2117: written WITHOUT a BOM, deliberately.
        #
        # `Set-Content -Encoding UTF8` emits a UTF-8 BOM on Windows
        # PowerShell 5.1 (pwsh 7 does not). read_meta picks its parser with
        # `content.strip().startswith("{")`, and str.strip() does NOT remove
        # a BOM -- so BOM-prefixed JSON took the key=value branch, no line in
        # a JSON document contains "=", and the meta came back EMPTY. The
        # target vanished, `ldm rm --delete` took the local path, and this
        # check failed against a binary that was behaving correctly.
        [System.IO.File]::WriteAllText(
            $metaFile, $metaText, (New-Object System.Text.UTF8Encoding $false))

        # LDM-#2117: ask LDM what it RESOLVED, not what we wrote.
        #
        # The previous guard grepped the file for the node name. The bytes
        # were there and it passed, while the only consumer that matters
        # could not parse the document at all. Reading the file is testing
        # the test; reading `ldm list --json` is testing the thing under
        # test.
        $seenTarget = $null
        try {
            $listRaw = & $LdmCmd list --json 2>$null | ConvertTo-LdmText
            $rows = ConvertTo-LdmArray -Value (ConvertFrom-LdmJson -Raw $listRaw -Label "list --json")
            $seenTarget = ($rows | Where-Object { $_.project -eq $proj } | Select-Object -First 1).target
        } catch {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not read 'ldm list --json' to confirm the target was applied: $($_.Exception.Message)" }
        }
        if ($seenTarget -ne $node) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: LDM does not see '${proj}' as targeting the node (LDM-#2117).`n        wrote: ${node}`n        LDM resolved: '${seenTarget}'`n        The check would be vacuous -- it would assert a node removal on a LOCAL project." }
        }

        $delOut = & $LdmCmd rm $proj --delete -y 2>&1 | ConvertTo-LdmText
        $delCode = $LASTEXITCODE

        # 1. LDM-#2096: an unreachable node must not make the project
        #    unremovable. This exited 1 before that fix.
        if ($delCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm rm --delete' against an unreachable node exited ${delCode} (LDM-#2096).`n        An unreachable node must warn and continue, not fail the removal.`n   Output was: ${delOut}" }
        }

        # 2. LDM-#2077: the node removal announces itself, naming the node.
        #    -cmatch, not -match: -match is case-INSENSITIVE in PowerShell,
        #    so the two suites would disagree about identical correct output.
        if (-not ($delOut -cmatch [regex]::Escape("on node '$node'"))) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the node removal did not announce itself (LDM-#2077).`n        Expected a line naming: on node '$node'`n        A removal that leaves no trace is how the original defect hid.`n   Output was: ${delOut}" }
        }

        # 3. It degraded rather than raising. Case-INSENSITIVE deliberately
        #    here, matching the bash half's 'grep -qi'.
        if (-not ($delOut -match [regex]::Escape("could not remove"))) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: an unreachable node produced no warning (LDM-#2077).`n        Success and failure must not be distinguishable only by silence.`n   Output was: ${delOut}" }
        }

        # 4. The LOCAL removal still happened.
        if (Test-Path $projDir) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: an unreachable node left the LOCAL directory behind (LDM-#2077).`n        ${projDir} still exists.`n   Output was: ${delOut}" }
        }
    } finally {
        Set-Location $startLocation
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        foreach ($d in @($isoHome, $runDir)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
    }

    return @{ Ok = $true; Message = "[SUCCESS] A node-targeted '--delete' announces the node, degrades on an unreachable one, and still removes locally." }
}

function Test-BringupTimeoutIsReadByTheBinary {
    # LDM-#2064: parity with verify_bringup_timeout_is_read_by_the_binary in
    # verify_e2e_refactor.sh.
    #
    # The bound on the stack bring-up is overridable, and the override has to
    # be read by the SHIPPED binary. A unit test can prove the resolver
    # behaves; only this proves the value reaches it through the real CLI.
    #
    # A MALFORMED value is used deliberately, not '0'. Both warn and both
    # exercise the same read path, but '0' removes the bound -- which would
    # leave THIS run unbounded, reinstating inside the verification suite the
    # exact hang the guard exists to prevent. A malformed value warns and then
    # falls back to the default, so the bring-up stays bounded throughout.
    #
    # '--no-wait' keeps this to about a minute: the bound applies to
    # 'compose up', which has already run by the time the containers exist.
    param($LdmCmd, $WorkDir)
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    $bootPort = Get-FreeSslTestPort -Preferred 8080

    $isoHome = Join-Path $WorkDir "bringup-home"
    $runDir = Join-Path $WorkDir "bringup-work"
    $proj = "ldmbringup"

    # LDM-#2800: the names are the suite's own. A run stopped part-way through
    # this check leaves ldmbringup-* volumes carrying the old project's UUID,
    # and the next run's new project is then rightly refused ("Starting now
    # would boot on that project's data"). Clear them before and after.
    # -cmatch: Docker names are case-sensitive.
    $purge = {
        foreach ($c in @(& docker ps -a --format '{{.Names}}' 2>$null)) {
            if ($c -cmatch "^$proj(-|$)") { & docker rm -f $c 2>&1 | Out-Null }
        }
        foreach ($v in @(& docker volume ls --format '{{.Name}}' 2>$null)) {
            if ($v -cmatch "^$proj-") { & docker volume rm -f $v 2>&1 | Out-Null }
        }
    }
    & $purge

    foreach ($d in @($isoHome, $runDir)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }

    $prevHome = $env:LDM_HOME
    $prevTimeout = $env:LDM_BRINGUP_TIMEOUT
    $env:LDM_HOME = $isoHome
    $env:LDM_BRINGUP_TIMEOUT = "not-a-number"
    $startLocation = Get-Location
    try {
        Set-Location $runDir
        $out = & $LdmCmd run $proj -y -t 2026.q1.7-lts --no-wait --port $bootPort 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a malformed LDM_BRINGUP_TIMEOUT failed the run (exit ${LASTEXITCODE}).`n        It must warn and fall back to the default, not abort: a typo in an`n        environment variable should never stop a stack starting.`n   Output was: ${out}" }
        }

        # -cmatch, not -match: -match is case-INSENSITIVE in PowerShell, so it
        # would accept a differently-cased message the shell half would reject
        # and the two suites would disagree about identical correct output.
        if ($out -cnotmatch [regex]::Escape("Malformed LDM_BRINGUP_TIMEOUT")) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a malformed LDM_BRINGUP_TIMEOUT produced no warning (LDM-#2064).`n        Either the binary never read the variable, or it read it silently.`n        Either way the documented override cannot be relied on.`n   Output was: ${out}" }
        }
    } finally {
        & $LdmCmd rm $proj --delete -y 2>&1 | Out-Null
        & $purge
        Set-Location $startLocation
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        if ($null -eq $prevTimeout) {
            Remove-Item Env:LDM_BRINGUP_TIMEOUT -ErrorAction SilentlyContinue
        } else {
            $env:LDM_BRINGUP_TIMEOUT = $prevTimeout
        }
        foreach ($d in @($isoHome, $runDir)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
    }

    return @{ Ok = $true; Message = "[SUCCESS] LDM_BRINGUP_TIMEOUT is read by the binary: a malformed value warns and falls back." }
}

# --- LDM-#2109: the search-wipe guard (LDM-#2083) ---------------------------
function Test-SearchWipeGuard {
    # LDM-#2109: parity with verify_search_wipe_guard in verify_e2e_refactor.sh,
    # which carries the full reasoning. In short: LDM_SEARCH_READY_TIMEOUT
    # makes a newly created Elasticsearch miss its window on every machine
    # ('0' for the refusal; '5' for --force, so the log capture has a 5s sleep
    # of output to read), an isolated LDM_HOME makes the wiped data this
    # check's own, and a hand-written meta naming a running alpine container
    # is the "running project" -- the suite refuses to start while a real one
    # runs (LDM-#2085). The repair is only on the creation path, hence the
    # 'docker rm -f' of the global search container before each run; the real
    # one is put back at the end, on its real data.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "searchwipe-home"
    $proj = "ldmsearchwipe"
    $projDir = Join-Path $WorkDir $proj
    # One segment per Join-Path: a literal backslash is not a separator to
    # .NET on macOS/Linux, where pwsh runs this half too.
    $searchDir = Join-Path (Join-Path (Join-Path $isoHome ".ldm") "infra") "search"
    $dataDir = Join-Path $searchDir "data"
    $canary = Join-Path $dataDir "ldm-e2e-2109-canary"
    $refusalText = "Refusing to wipe the shared search data while other LDM projects are running"
    $forceText = "--force given: deleting the SHARED search data at"
    $savedText = "Saved the failing container's logs to"
    $repairText = "Attempting automatic search volume repair"

    & docker rm -f $proj liferay-search-global 2>&1 | Out-Null
    foreach ($d in @($projDir, $isoHome)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
    }
    # A leftover home could hold an earlier run's failure log, which would
    # satisfy the capture check below without this run capturing anything.
    if (Test-Path $isoHome) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: could not clear ${isoHome}; the LDM-#2083 guard was NOT evaluated and this is not a skip." }
    }
    New-Item -ItemType Directory -Path $projDir -Force | Out-Null
    New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    # UTF8Encoding($false): a BOM makes the meta unparseable as JSON.
    $noBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $projDir "meta"), "{`"project_name`": `"$proj`", `"container_name`": `"$proj`"}", $noBom)
    [System.IO.File]::WriteAllText($canary, "canary", $noBom)

    $prevHome = $env:LDM_HOME
    $prevWindow = $env:LDM_SEARCH_READY_TIMEOUT
    $result = $null
    try {
        & docker run -d --name $proj alpine sleep 600 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: could not start the stand-in running project '${proj}'; the LDM-#2083 guard was NOT evaluated and this is not a skip." }
            return $result
        }
        $env:LDM_HOME = $isoHome

        # 1. A project is running, so the wipe is refused: exit 3, the project
        #    named with how to stop it, and nothing deleted or captured.
        $env:LDM_SEARCH_READY_TIMEOUT = "0"
        $out = & $LdmCmd -y infra setup --search 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
        # .Contains is ordinal and case-sensitive, matching grep -F in the .sh.
        if ($code -ne 3 -or -not $out.Contains($refusalText) -or -not $out.Contains("ldm stop $proj")) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: the search repair was not refused while '${proj}' ran (exit ${code}, expected 3) (LDM-#2083).`n   Output was: ${out}" }
            return $result
        }
        if (-not (Test-Path $canary) -or $out.Contains($repairText)) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: the refusal was printed, but the search data was wiped anyway (LDM-#2083)." }
            return $result
        }
        # The refusal comes before the capture, so a log here would mean the
        # capture check below cannot tell this run's from it.
        if (@(Get-ChildItem -Path $searchDir -Filter 'search-failure-*.log' -ErrorAction SilentlyContinue).Count -gt 0) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: a search failure log exists after a refused repair; the refusal must precede the capture (LDM-#2083)." }
            return $result
        }

        # 2. --force proceeds. Exit 3 is still expected: the window applies to
        #    every restart too, so the repair runs at each of its two attempts
        #    and then gives up with "failed to start after 2 restart attempts".
        & docker rm -f liferay-search-global 2>&1 | Out-Null
        $env:LDM_SEARCH_READY_TIMEOUT = "5"
        $out = & $LdmCmd -y --force infra setup --search 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
        if ($code -ne 3 -or -not $out.Contains($forceText)) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: --force did not take the repair past the refusal (exit ${code}, expected 3) (LDM-#2083).`n   Output was: ${out}" }
            return $result
        }
        if (Test-Path $canary) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: --force announced the wipe but the search data is still there (LDM-#2083)." }
            return $result
        }

        # 3. The evidence is kept: a non-empty log beside the data directory,
        #    saved BEFORE the repair is announced -- the removal follows it.
        $lines = $out -split "`r?`n"
        $savedAt = -1
        $repairAt = -1
        for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($savedAt -lt 0 -and $lines[$i].Contains($savedText)) { $savedAt = $i }
            if ($repairAt -lt 0 -and $lines[$i].Contains($repairText)) { $repairAt = $i }
        }
        $logFile = @(Get-ChildItem -Path $searchDir -Filter 'search-failure-*.log' -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 0 }) | Select-Object -First 1
        if ($null -eq $logFile -or $savedAt -lt 0 -or $repairAt -lt 0 -or $savedAt -ge $repairAt) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: the failing search container's logs were not captured before its removal (LDM-#2083).`n   log file: '${logFile}', saved at line '${savedAt}', repair at line '${repairAt}'.`n   Output was: ${out}" }
            return $result
        }

        $result = @{ Ok = $true; Message = "[SUCCESS] The search wipe is refused while a project runs, --force overrides it, and the failing container's logs are saved first (LDM-#2083/#2109)." }
    } finally {
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        if ($null -eq $prevWindow) {
            Remove-Item Env:LDM_SEARCH_READY_TIMEOUT -ErrorAction SilentlyContinue
        } else {
            $env:LDM_SEARCH_READY_TIMEOUT = $prevWindow
        }
        & docker rm -f $proj liferay-search-global 2>&1 | Out-Null
        foreach ($d in @($projDir, $isoHome)) {
            if (Test-Path $d) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
        }
        # Back on the real LDM_HOME, the real data, and the default window.
        # Only after the stand-in is gone, so nothing here can be refused.
        & $LdmCmd -y infra setup --search 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0 -and $result -and $result.Ok) {
            $result = @{ Ok = $false; Message = "[ERROR] ERROR: could not restore the global search container after the LDM-#2083 check; run 'ldm infra setup --search' by hand." }
        }
    }

    return $result
}
# --- end LDM-#2109 ----------------------------------------------------------

function Test-StopHintAndStartConfirmation {
    # LDM-#1937: the complement of Test-ContainersRemovedVolumesIntact above.
    # That function covers containers that were REMOVED, where 'ldm start'
    # cannot help and must refuse naming 'ldm run'. This one covers containers
    # that were merely STOPPED, which is the state 'ldm stop' itself leaves
    # behind -- 'cmd_stop' runs 'docker compose stop', so the containers still
    # exist and 'ldm start' (a plain 'docker compose start') boots them again.
    #
    # Two defects compounded there, and both were invisible to this suite:
    #
    #   1. The stop hint named 'ldm run', which re-runs validation, compose
    #      regeneration and the whole orchestration pipeline for the same
    #      result. Correct advice for the REMOVED state (LDM-#1870), wrong
    #      immediately after a stop we performed ourselves.
    #   2. 'ldm start' emitted only 'UI.detail', which prints nothing unless
    #      '--info'/'--verbose' is set, so a successful start produced no
    #      output at all -- and 'ldm run' became the habit because it was the
    #      only one of the two that visibly did anything.
    #
    # Both are about what reaches a terminal, so both are asserted against
    # real captured output at DEFAULT verbosity. Neither '--info' nor
    # '--verbose' may be passed below: under either one the old 'UI.detail'
    # line printed too, and the regression would pass unnoticed.
    #
    # '--no-wait' keeps this to about a minute: the containers only have to
    # exist and be startable, which is the whole of the state under test.
    #
    # Parity with verify_stop_hint_and_start_confirmation in
    # verify_e2e_refactor.sh.
    param([string]$LdmCmd, [string]$WorkDir)
    # LDM-#2539: never the default 8080 -- a host listener there makes the
    # -y pre-flight refuse, and the check reports a product failure.
    $bootPort = Get-FreeSslTestPort -Preferred 8080

    $isoHome = Join-Path $WorkDir 'stophint-home'
    $runDir  = Join-Path $WorkDir 'stophint-work'
    $proj    = 'ldmstophint'

    Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $runDir | Out-Null

    $prevHome = $env:LDM_HOME
    $prevLoc  = Get-Location
    $env:LDM_HOME = $isoHome
    Set-Location $runDir

    try {
        $out = & $LdmCmd run $proj -y -t 2026.q1.7-lts --no-wait --port $bootPort 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: could not start the project (exit ${LASTEXITCODE}).`n   Output was: ${out}" }
        }

        $exists = $false
        for ($i = 0; $i -lt 30; $i++) {
            $running = (& docker ps --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
            if ($running.Contains($proj)) { $exists = $true; break }
            Start-Sleep -Seconds 1
        }
        if (-not $exists) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: the app container never came up after 'ldm run' -- cannot exercise the stop/start cycle." }
        }

        # 1. LDM-#1937: the stop hint must name 'ldm start', not 'ldm run'.
        $stopOut = & $LdmCmd -y stop $proj 2>&1 | ConvertTo-LdmText
        $stopCode = $LASTEXITCODE
        if ($stopCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm stop' exited ${stopCode} for a running project; expected 0.`n   Output was: ${stopOut}" }
        }
        if (-not $stopOut.Contains('ldm start')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm stop' did not close with a hint naming 'ldm start' (LDM-#1937).`n   The containers it just stopped still exist, so 'ldm start' is the cheapest correct next command.`n   Output was: ${stopOut}" }
        }
        if ($stopOut.Contains('ldm run')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm stop' still steers the user at 'ldm run' (LDM-#1937).`n   That re-runs validation, compose regeneration and the whole orchestration pipeline`n   to achieve what 'docker compose start' already would.`n   Output was: ${stopOut}" }
        }

        # 2. The premise the hint rests on: stopped is not removed. If 'ldm
        #    stop' ever removed containers the hint above would be actively
        #    wrong, and nothing else in this suite would notice.
        $stillThere = (& docker ps -a --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
        if (-not $stillThere.Contains($proj)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm stop' REMOVED the container rather than stopping it (LDM-#1937).`n   The 'ldm start' hint it printed would then be wrong -- that is the LDM-#1870 state." }
        }
        $stillRunning = (& docker ps --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
        if ($stillRunning.Contains($proj)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm stop' returned 0 but the container is still running." }
        }

        # 3. LDM-#1937: 'ldm start' must say, at default verbosity, that it
        #    worked. Asserted on captured stdout rather than on an exit code,
        #    because the defect was exactly a success that exited 0 in silence.
        $startOut = & $LdmCmd start $proj 2>&1 | ConvertTo-LdmText
        $startCode = $LASTEXITCODE
        if ($startCode -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' exited ${startCode} for a stopped-but-present project; expected 0.`n   Output was: ${startOut}" }
        }
        if ([string]::IsNullOrWhiteSpace($startOut)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: a successful 'ldm start' printed NOTHING at default verbosity (LDM-#1937).`n   'UI.detail' is gated behind --info/--verbose, so the user got no evidence it had worked." }
        }
        if ($startOut -notmatch 'started') {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' did not confirm the project started (LDM-#1937).`n   Output was: ${startOut}" }
        }
        if (-not $startOut.Contains($proj)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' confirmed success without naming the project (LDM-#1937).`n   With --all that leaves the user unable to tell which projects started.`n   Output was: ${startOut}" }
        }
        if (-not $startOut.Contains('Next step:')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' did not close with a next-step hint (LDM-#1937).`n   'stop' closed with one and 'start' did not, which is half of why 'ldm run' became the habit.`n   Output was: ${startOut}" }
        }
        if (-not $startOut.Contains('ldm status')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' closed with a hint that does not name 'ldm status' (LDM-#1937).`n   Output was: ${startOut}" }
        }

        # 4. And it must actually have started the container, not merely said
        #    so.
        $restarted = $false
        for ($i = 0; $i -lt 30; $i++) {
            $running = (& docker ps --filter "name=^$proj$" --format '{{.Names}}' 2>$null) -join "`n"
            if ($running.Contains($proj)) { $restarted = $true; break }
            Start-Sleep -Seconds 1
        }
        if (-not $restarted) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm start' reported success but the container is not running (LDM-#1937).`n   The success line is emitted after the pinned-MAC check precisely so it cannot lie." }
        }

        return @{ Ok = $true; Message = "[SUCCESS] 'ldm stop' leaves containers present and names 'ldm start' (not 'ldm run'), and 'ldm start' confirms success with a next-step hint at default verbosity (LDM-#1937)." }
    }
    finally {
        Set-Location $prevLoc
        & $LdmCmd rm $proj --delete -y 2>&1 | Out-Null
        & docker rm -f $proj "$proj-db" 2>&1 | Out-Null
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        Remove-Item -Recurse -Force $isoHome, $runDir -ErrorAction SilentlyContinue
    }
}

function Test-SslRenewalReissues {
    # The certificate directory and the renewal command, both asserted because
    # 'docs/TROUBLESHOOTING.md' told Windows/WSL users to
    # 'rm -rf ~/.ldm/infra/certs' -- a path that has never existed anywhere in
    # this repository. The delete silently removed nothing, LDM reused the
    # certificates already on disk, and a correctly-set CAROOT therefore looked
    # like it had done nothing at all. Reported from a real WSL setup, where it
    # cost an afternoon and was diagnosed as "mkcert keeps using the Linux CA"
    # when the certificates were simply never replaced.
    #
    # 'ldm renew-ssl' is the supported path and does the whole job: it unlinks
    # <host>.pem/<host>-key.pem from <home>/liferay-docker-certs and re-issues
    # against whatever CA is currently in effect.
    #
    # Isolated via LDM_HOME, which get_actual_home() honours (LDM-#1349) -- so
    # this never touches the developer's real certificate store.
    #
    # Parity with verify_ssl_renewal_reissues in verify_e2e_refactor.sh.
    param([string]$LdmCmd, [string]$WorkDir)

    if (-not (Get-Command mkcert -ErrorAction SilentlyContinue)) {
        # Announced, not silently passed: without mkcert there is no CA to
        # issue from and the assertion below would be vacuous.
        return @{ Ok = $true; Message = "[WARNING] SKIPPED (not run): mkcert is not installed, so SSL renewal cannot be exercised." }
    }
    if (-not (Get-Command openssl -ErrorAction SilentlyContinue)) {
        return @{ Ok = $true; Message = "[WARNING] SKIPPED (not run): openssl is not available, so the certificate serial cannot be read." }
    }

    $isoHome = Join-Path $WorkDir 'ssl-home'
    $runDir  = Join-Path (Join-Path $WorkDir 'ssl-work') 'sslproj'
    $hostName = 'sslprobe.test'

    Remove-Item -Recurse -Force $isoHome, (Join-Path $WorkDir 'ssl-work') -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $isoHome, $runDir | Out-Null
    ('{"tag":"2026.q1.7-lts","container_name":"sslproj","port":18099,"db_type":"postgresql","host_name":"' + $hostName + '"}') |
        Out-File -FilePath (Join-Path $runDir 'meta') -Encoding ascii

    $certDir = Join-Path $isoHome 'liferay-docker-certs'
    $cert    = Join-Path $certDir "$hostName.pem"
    $key     = Join-Path $certDir "$hostName-key.pem"

    $prevHome = $env:LDM_HOME
    $prevLoc  = Get-Location
    $env:LDM_HOME = $isoHome
    Set-Location $runDir

    try {
        $out = & $LdmCmd renew-ssl 2>&1 | ConvertTo-LdmText
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm renew-ssl' exited ${LASTEXITCODE}.`n   Output was: ${out}" }
        }

        # 1. The directory the documentation names must be the one LDM uses.
        if (-not (Test-Path $cert) -or -not (Test-Path $key)) {
            $found = (Get-ChildItem $certDir -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }) -join ' '
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm renew-ssl' did not produce $hostName.pem and $hostName-key.pem in <home>/liferay-docker-certs.`n   Found: ${found}`n   docs/TROUBLESHOOTING.md tells WSL users where to find these; if the location moves, that guidance silently stops working." }
        }

        # 2. The path the documentation USED to name must stay absent.
        if (Test-Path (Join-Path $isoHome '.ldm/infra/certs')) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: certificates now also live in .ldm/infra/certs -- docs/TROUBLESHOOTING.md and this check both assume they do not." }
        }

        # 3. Renewal must actually RE-ISSUE. A no-op would leave a WSL user
        #    with Linux-CA-signed certificates after every documented remedy,
        #    which is exactly the reported symptom.
        $serialBefore = (& openssl x509 -in $cert -noout -serial 2>$null) -join ''
        & $LdmCmd renew-ssl 2>&1 | Out-Null
        $serialAfter = (& openssl x509 -in $cert -noout -serial 2>$null) -join ''

        if ([string]::IsNullOrWhiteSpace($serialBefore) -or $serialBefore -eq $serialAfter) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm renew-ssl' did not re-issue the certificate (serial unchanged: ${serialBefore}). A renewal that silently no-ops is indistinguishable from the WSL report, where the remedy appeared to run and the old certificate stayed." }
        }

        return @{ Ok = $true; Message = "[SUCCESS] 'ldm renew-ssl' re-issues into <home>/liferay-docker-certs (serial changes), and .ldm/infra/certs is not used." }
    }
    finally {
        Set-Location $prevLoc
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        Remove-Item -Recurse -Force $isoHome, (Join-Path $WorkDir 'ssl-work') -ErrorAction SilentlyContinue
    }
}

function Test-MacAddressPersisted {
    # LDM-#1771: '--mac-address' (LDM-#1752) is the v2.23.0 cycle's headline
    # feature, and it shipped in v2.23.0-pre.2 parsed and then discarded --
    # cmd_target_add stored "", 'target add' reported success, and ~/.ldmrc
    # carried the key with an empty value (LDM-#1759). Nothing local caught it:
    # the unit tests asserted the flag was DECLARED and that the docs named it,
    # neither followed the value to storage, and this suite had no MAC
    # assertion at all. It was found by the maintainer running the released
    # binary.
    #
    # The pin actually working needs a licensed remote node and is tracked on
    # LDM-#1756. Persistence needs nothing, and persistence is the half that
    # broke.
    #
    # Runs against an isolated LDM_HOME on purpose: this registers a target,
    # and the suite runs against the operator's real home everywhere else. The
    # host is TEST-NET-1 (RFC 5737, permanently unroutable) and the Docker
    # context that 'target add' creates is removed immediately, so nothing
    # dials out.
    #
    # Parity with verify_mac_address_persisted in verify_e2e_refactor.sh.
    param($LdmCmd, $WorkDir)

    $isoHome = Join-Path $WorkDir "mac-pin-home"
    $node = "ldm-macpin-check"
    $mac = "02:42:ac:11:00:99"

    if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $isoHome -Force | Out-Null
    $ldmrc = Join-Path $isoHome ".ldmrc"

    $prevHome = $env:LDM_HOME
    $env:LDM_HOME = $isoHome
    try {
        $out = & $LdmCmd -y target add $node --host 192.0.2.12 --mac-address $mac 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
        docker context rm $node 2>&1 | Out-Null

        if ($code -ne 0) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm target add --mac-address' exited ${code}.`n   Output was: ${out}" }
        }
        if (-not (Test-Path $ldmrc)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm target add' reported success but wrote no ~/.ldmrc.`n   Output was: ${out}" }
        }

        $stored = Get-Content -Raw $ldmrc
        if ($stored -notmatch [regex]::Escape($mac)) {
            return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm target add --mac-address ${mac}' reported success, but the value is absent from ~/.ldmrc.`n   The flag is parsed and discarded, so the MAC pin cannot be exercised at all (LDM-#1759).`n   Stored configuration was:`n${stored}" }
        }
    } finally {
        if ($null -eq $prevHome) {
            Remove-Item Env:LDM_HOME -ErrorAction SilentlyContinue
        } else {
            $env:LDM_HOME = $prevHome
        }
        if (Test-Path $isoHome) { Remove-Item -Recurse -Force $isoHome -ErrorAction SilentlyContinue }
    }

    return @{ Ok = $true; Message = "[SUCCESS] 'target add --mac-address' persists the value to ~/.ldmrc (LDM-#1759)." }
}

# LDM-#1681: a Liferay Cloud workspace import copies its standalone services,
# and reads code out of the NESTED workspace.
#
# Functional twin of verify_cloud_workspace_import() in verify_e2e_refactor.sh.
#
# The regression this guards ran for two months with a green unit suite, because
# 'is_cloud' was read through a hasattr guard naming a method that has never
# existed -- nothing failed, the branch simply never ran. Only an assertion on
# the resulting project directory separates "the cloud block ran" from "the
# cloud block was skipped".
#
# Fixture is a directory tree built here: no Liferay, no LCP account, no
# network. '--no-run' stops before any container starts, and the import is
# driven with 'import <dir>' rather than 'link', because cmd_link ends in
# cmd_monitor, whose 'while True: sleep(1)' never returns.
#
# Four assertions, because each fails independently and three of them did:
#   1. the service directory is copied      (the reported symptom)
#   2. infrastructure directories are NOT   (backup/ carries its own LCP.json
#      and Dockerfile, so a naive walk takes it)
#   3. cloud_project_id is recorded         (--cloud-project was inert)
#   4. liferay/deploy/<marker> reaches       (proves the nested descent; without
#      <project>/deploy/                     it the import reads an empty
#      repository root and copies nothing)
#
# Assertion 5 deliberately uses 'deploy' rather than 'configs'. Both prove the
# descent, but workspace_root/configs is copied wholesale into
# osgi/configs/<env>/ -- a path Liferay never scans, tracked as LDM-#1692.
# Asserting on that would pin a defect in place and break when it is fixed.
#
# Observed on 2026-09-13 against the fix, and against 32bea3f3 without it, where
# it correctly failed on assertion 1.
# LDM-#1684 / LDM-#1689: a linked project records the workspace it came from.
#
# Functional twin of verify_linked_workspace_path() in verify_e2e_refactor.sh.
#
# This is the assertion LDM-#1689 was opened to track. It could not be written
# because cmd_link ended in cmd_monitor, whose 'while True: sleep(1)' never
# returns -- the command could not complete, so nothing could be asserted after
# it. '--no-monitor' and '--no-run' make it finish.
#
# The monitor half is deliberately NOT asserted here: cmd_monitor is a watcher,
# so checking it in a linear script means backgrounding a process and killing it
# on a timer, a duration this script does not own (LDM-#1444). Covered by
# ldm_core/tests/test_link_no_monitor.py instead.
function Test-LinkedWorkspacePath {
    param(
        [string]$LdmCmd,
        [string]$WorkDir,
        [string]$ProjectName
    )

    $src = Join-Path $WorkDir "linked-workspace-src"
    if (Test-Path $src) { Remove-Item -Recurse -Force $src }
    New-Item -ItemType Directory -Force -Path (Join-Path $src "configs\local") | Out-Null
    Set-Content -Path (Join-Path $src "gradle.properties") `
        -Value 'liferay.workspace.product=dxp-2026.q1.7' -Encoding ascii

    $prev = Get-Location
    Set-Location $WorkDir
    try {
        $out = & $LdmCmd -y link ".\linked-workspace-src" $ProjectName --no-monitor --no-run 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
    } finally {
        Set-Location $prev
    }

    $projectDir = Join-Path $WorkDir $ProjectName
    $metaPath = Join-Path $projectDir "meta"
    $meta = if (Test-Path $metaPath) { Get-Content $metaPath -Raw } else { "" }

    $failure = ""
    if ($code -ne 0) {
        $failure = "ldm link exited ${code}"
    } elseif (-not (Test-Path $metaPath)) {
        $failure = "no project meta was written"
    } elseif ($meta -notmatch '"workspace_path"') {
        $failure = "meta records no workspace_path -- ldm monitor <project> will refuse"
    } elseif ($meta -notmatch 'linked-workspace-src') {
        $failure = "workspace_path is present but does not point at the linked source"
    }

    & $LdmCmd -y rm $ProjectName --delete *> $null
    foreach ($stale in @($src, $projectDir, (Join-Path $WorkDir ".ldm_temp"))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }

    if ($failure -ne "") {
        return @{ Ok = $false; Message = "[ERROR] ERROR: ${failure} (LDM-#1684/#1689).`n   Output was: ${out}" }
    }

    return @{ Ok = $true; Message = "[SUCCESS] Linked workspace recorded: ldm link completes with --no-monitor and meta carries workspace_path (LDM-#1684/#1689)." }
}

function Test-CloudWorkspaceImport {
    param(
        [string]$LdmCmd,
        [string]$WorkDir,
        [string]$ProjectName,
        [string]$NoIdProjectName
    )

    $repo = Join-Path $WorkDir "lcp-workspace-src"
    $noIdRepo = Join-Path $WorkDir "lcp-noid-src"
    foreach ($stale in @($repo, $noIdRepo)) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale }
    }

    foreach ($dir in @(
            (Join-Path $repo "liferay\configs\local"),
            (Join-Path $repo "liferay\deploy"),
            (Join-Path $repo "webcrawler"),
            (Join-Path $repo "backup"))) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }

    # The Liferay Workspace, nested under liferay/ as an LCP repository keeps it.
    Set-Content -Path (Join-Path $repo "liferay\LCP.json") -Value '{"id": "liferay"}' -Encoding ascii
    Set-Content -Path (Join-Path $repo "liferay\gradle.properties") -Value 'liferay.workspace.product=dxp-2026.q1.7' -Encoding ascii
    Set-Content -Path (Join-Path $repo "liferay\configs\local\portal-ext.properties") -Value 'a=1' -Encoding ascii
    # The descent marker. 'deploy' is the mapping to assert on, NOT 'configs':
    # workspace_root/deploy -> <project>/deploy is correct and unambiguous,
    # whereas 'configs' is copied wholesale into osgi/configs/<env>/, which is
    # its own bug (LDM-#1692). Asserting on that would pin the defect.
    Set-Content -Path (Join-Path $repo "liferay\deploy\ldm-descent-marker.txt") -Value 'marker' -Encoding ascii
    # The repository-root LCP.json is where the cloud project ID comes from.
    Set-Content -Path (Join-Path $repo "LCP.json") -Value '{"id": "lctverifyproj"}' -Encoding ascii
    # A standalone service: a sibling of liferay/ with both marker files.
    Set-Content -Path (Join-Path $repo "webcrawler\LCP.json") -Value '{"id": "webcrawler"}' -Encoding ascii
    Set-Content -Path (Join-Path $repo "webcrawler\Dockerfile") -Value 'FROM alpine' -Encoding ascii
    # Infrastructure, deliberately service-shaped. Must NOT be imported.
    Set-Content -Path (Join-Path $repo "backup\LCP.json") -Value '{"id": "backup"}' -Encoding ascii
    Set-Content -Path (Join-Path $repo "backup\Dockerfile") -Value 'FROM alpine' -Encoding ascii

    $prev = Get-Location
    Set-Location $WorkDir
    try {
        $out = & $LdmCmd -y import ".\lcp-workspace-src" $ProjectName --no-run 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
    } finally {
        Set-Location $prev
    }

    $projectDir = Join-Path $WorkDir $ProjectName
    $servicesDir = Join-Path $projectDir "services"
    $metaPath = Join-Path $projectDir "meta"
    $meta = if (Test-Path $metaPath) { Get-Content $metaPath -Raw } else { "" }

    $failure = ""
    if ($code -ne 0) {
        $failure = "the cloud import exited ${code}"
    } elseif (-not (Test-Path (Join-Path $servicesDir "webcrawler"))) {
        $failure = "services/webcrawler was not copied -- the cloud block did not run"
    } elseif (Test-Path (Join-Path $servicesDir "backup")) {
        $failure = "services/backup WAS copied -- an infrastructure directory was imported as a service"
    } elseif ($meta -notmatch '"cloud_project_id"') {
        $failure = "meta records no cloud_project_id -- the root LCP.json id was not read"
    } elseif ($meta -notmatch '2026\.q1\.7') {
        # LDM-#1693: the fixture's liferay/gradle.properties pins dxp-2026.q1.7,
        # so the import must record it as the project tag. Matched on the bare
        # version rather than the full tag because the resolved form is
        # '2026.q1.7-lts' online and '2026.q1.7' when releases.liferay.com
        # cannot be reached -- both correct, and the assertion must not depend
        # on the network being up.
        $failure = "no tag derived from liferay.workspace.product -- the workspace pin was not read"
    } elseif ($meta -notmatch 'lctverifyproj') {
        $failure = "cloud_project_id is present but is not the root LCP.json id"
    } elseif (-not (Test-Path (Join-Path $projectDir "deploy\ldm-descent-marker.txt"))) {
        $failure = "deploy/ldm-descent-marker.txt is absent -- code was read from the repository root, not <repo>/liferay"
    }

    # Teardown before asserting, so a failed assertion leaves nothing behind.
    & $LdmCmd -y rm $ProjectName --delete *> $null
    foreach ($stale in @($repo, $projectDir, (Join-Path $WorkDir ".ldm_temp"))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }

    if ($failure -ne "") {
        return @{ Ok = $false; Message = "[ERROR] ERROR: ${failure} (LDM-#1681).`n   Output was: ${out}" }
    }

    # The second half: with no --cloud-project and no root LCP.json id, a
    # non-interactive run must REFUSE rather than guess. The pre-refactor code
    # did; PR #497 dropped it, and handlers/cloud.py then ran 'lcp' commands
    # against the project directory name with no warning.
    foreach ($dir in @((Join-Path $noIdRepo "liferay"), (Join-Path $noIdRepo "svc"))) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    Set-Content -Path (Join-Path $noIdRepo "liferay\LCP.json") -Value '{"id": "liferay"}' -Encoding ascii
    Set-Content -Path (Join-Path $noIdRepo "liferay\gradle.properties") -Value 'liferay.workspace.product=dxp-2026.q1.7' -Encoding ascii
    Set-Content -Path (Join-Path $noIdRepo "svc\LCP.json") -Value '{"id": "svc"}' -Encoding ascii
    Set-Content -Path (Join-Path $noIdRepo "svc\Dockerfile") -Value 'FROM alpine' -Encoding ascii

    Set-Location $WorkDir
    try {
        $noIdOut = & $LdmCmd -y import ".\lcp-noid-src" $NoIdProjectName --no-run 2>&1 | ConvertTo-LdmText
        $noIdCode = $LASTEXITCODE
    } finally {
        Set-Location $prev
    }

    & $LdmCmd -y rm $NoIdProjectName --delete *> $null
    foreach ($stale in @($noIdRepo, (Join-Path $WorkDir $NoIdProjectName), (Join-Path $WorkDir ".ldm_temp"))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }

    # Code AND reason. Exit 2 alone is weak -- an LCP login failure is also 2.
    if ($noIdCode -ne 2) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: expected exit 2 for a cloud import with no determinable project ID, got ${noIdCode} (LDM-#1681).`n   Output was: ${noIdOut}" }
    }
    if ($noIdOut -notmatch "--cloud-project") {
        return @{ Ok = $false; Message = "[ERROR] ERROR: the cloud import exited 2, but not for the missing project ID (LDM-#1681).`n   Output was: ${noIdOut}" }
    }

    return @{ Ok = $true; Message = "[SUCCESS] Cloud workspace import verified: services copied, infrastructure skipped, cloud project ID recorded, code read from <repo>/liferay, and an undeterminable ID refused with exit 2 (LDM-#1681)." }
}

# LDM-#1658: booting a product line the linked workspace did not ask for is
# reported, not silent.
#
# Functional twin of verify_workspace_product_pin() in verify_e2e_refactor.sh.
#
# 'liferay.workspace.product' was write-only -- 'ldm set-version' wrote it and
# _resolve_tag never read it back. All three states are asserted, because the
# silences are the half that can regress into noise: a warning on every run is
# worse than none, and an explicit -t must never be second-guessed.
#
# No Liferay: 'ldm init' scaffolds and stops, which is far enough to reach
# ConfigResolutionStage where the check lives.
function Test-WorkspaceProductPin {
    param(
        [string]$LdmCmd,
        [string]$WorkDir,
        [string]$ProjectName
    )

    $projectDir = Join-Path $WorkDir $ProjectName
    $needle = 'pins liferay.workspace.product'

    if (Test-Path $projectDir) { Remove-Item -Recurse -Force $projectDir }
    New-Item -ItemType Directory -Force -Path (Join-Path $projectDir "files") | Out-Null
    Set-Content -Path (Join-Path $projectDir "meta") -Encoding ascii `
        -Value ('{"tag": "2026.q3.2", "container_name": "' + $ProjectName + '", "port": 8123, "db_type": "postgresql"}')

    $gradlePath = Join-Path $projectDir "gradle.properties"
    $prev = Get-Location

    function Get-PinWarningCount {
        param([string]$Pin, [string[]]$ExtraArgs = @())
        Set-Content -Path $gradlePath -Value $Pin -Encoding ascii
        Set-Location $WorkDir
        try {
            $out = & $LdmCmd -y init $ProjectName @ExtraArgs 2>&1 | ConvertTo-LdmText
        } finally {
            Set-Location $prev
        }
        return ([regex]::Matches($out, [regex]::Escape($needle))).Count
    }

    $mismatch = Get-PinWarningCount -Pin 'liferay.workspace.product=dxp-2026.q1.7'
    $silencedByTag = Get-PinWarningCount -Pin 'liferay.workspace.product=dxp-2026.q1.7' -ExtraArgs @("-t", "2026.q3.2")
    $agreeing = Get-PinWarningCount -Pin 'liferay.workspace.product=dxp-2026.q3.2'

    & $LdmCmd -y rm $ProjectName --delete *> $null
    if (Test-Path $projectDir) { Remove-Item -Recurse -Force $projectDir -ErrorAction SilentlyContinue }

    if ($mismatch -lt 1) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: a workspace pinned to dxp-2026.q1.7 booted 2026.q3.2 with no warning (LDM-#1658)." }
    }
    if ($silencedByTag -ne 0) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: an explicit -t was second-guessed against the workspace pin (LDM-#1658).`n   An explicit tag is a decision, not an accident." }
    }
    if ($agreeing -ne 0) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: a pin that AGREES with the resolved tag still warned (LDM-#1658)." }
    }

    return @{ Ok = $true; Message = "[SUCCESS] Workspace product pin verified: a mismatch warns and proceeds, an explicit -t and an agreeing pin stay silent (LDM-#1658)." }
}

function Test-LdmpManifestRefusal {
    param(
        [string]$LdmCmd,
        [string]$VenvPython,
        [string]$WorkDir,
        [string]$ProjectName,
        # Which corruption to build. Defaults to the LDM-#1522 shape so the
        # existing callers are unchanged.
        [string]$Shape = "trailing-junk"
    )

    $pkgSrc = Join-Path $WorkDir "ldmp-manifest-src"
    $ldmp = Join-Path $WorkDir "bad-manifest.ldmp"

    if (Test-Path $pkgSrc) { Remove-Item -Recurse -Force $pkgSrc }
    if (Test-Path $ldmp) { Remove-Item -Force $ldmp }

    $env:LDM_E2E_PKG_SRC = $pkgSrc
    $env:LDM_E2E_LDMP = $ldmp
    $env:LDM_E2E_MANIFEST_SHAPE = $Shape
    # Two corruptions, because they take different branches of read_meta.
    # 'trailing-junk' is valid JSON followed by a line after the closing brace
    # -- the exact shape LDM-#1522 was reported against, rejected by
    # json.loads. 'html-error-page' is a download that 404'd and was saved
    # without a status check; it does not start with '{', so it fell through to
    # the legacy flat parser, which skipped every line without an '=' and
    # handed back an empty dict -- strict raised nothing and the package
    # imported (LDM-#1629).
    & $VenvPython -c @"
import json, os, tarfile
src = os.environ['LDM_E2E_PKG_SRC']
out = os.environ['LDM_E2E_LDMP']
shape = os.environ.get('LDM_E2E_MANIFEST_SHAPE', 'trailing-junk')
os.makedirs(os.path.join(src, 'payload'), exist_ok=True)
if shape == 'html-error-page':
    manifest = '<html><head><title>404 Not Found</title></head></html>\n'
else:
    manifest = json.dumps({'tag': '7.4.13-u108', 'db_type': 'mysql',
                           'github_repository': 'acme/widget'})
    manifest = manifest + '\ntrailing junk\n'
with open(os.path.join(src, 'meta'), 'w', encoding='utf-8') as fh:
    fh.write(manifest)
dump = os.path.join(src, 'payload', 'dump.sql')
with open(dump, 'w', encoding='utf-8') as fh:
    fh.write('SELECT 1;\n')
with tarfile.open(os.path.join(src, 'files.tar.gz'), 'w:gz') as tar:
    tar.add(dump, arcname='dump.sql')
with tarfile.open(out, 'w:gz') as tar:
    for name in ('meta', 'files.tar.gz'):
        tar.add(os.path.join(src, name), arcname=name)
"@
    $buildCode = $LASTEXITCODE
    Remove-Item Env:LDM_E2E_PKG_SRC -ErrorAction SilentlyContinue
    Remove-Item Env:LDM_E2E_LDMP -ErrorAction SilentlyContinue
    Remove-Item Env:LDM_E2E_MANIFEST_SHAPE -ErrorAction SilentlyContinue
    if ($buildCode -ne 0) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: could not build the .ldmp fixture." }
    }

    $prev = Get-Location
    Set-Location $WorkDir
    try {
        $out = & $LdmCmd -y import $ldmp $ProjectName --no-run 2>&1 | ConvertTo-LdmText
        $code = $LASTEXITCODE
    } finally {
        Set-Location $prev
    }

    # Cleanup BEFORE asserting, so a failed assertion leaves nothing behind
    # either. When the control is working there is no project to remove: the
    # refusal precedes both the project directory and the registry entry
    # (measured -- registry.json stays byte-identical and never mentions the
    # name). The 'ldm rm' and the directory removal are for the case this check
    # exists to catch: against a binary without #1621 the import runs on into
    # ProjectSetupStage and a project IS created (observed). The empty
    # .ldm_temp shell the pipeline leaves in the working directory is ours to
    # remove too -- the extraction directory inside it is already gone,
    # discarded by the refusal itself. LDM-#1630 made that true of every
    # refusal, not just this one: Pipeline.run now rolls back on the SystemExit
    # that UI.die raises, so the db_type refusal in ProjectSetupStage no longer
    # leaves .ldm_temp/import_<ts>/ behind either.
    & $LdmCmd -y rm $ProjectName --delete *> $null
    foreach ($stale in @($pkgSrc, $ldmp, (Join-Path $WorkDir ".ldm_temp"), (Join-Path $WorkDir $ProjectName))) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }

    # The exit code AND the reason, because either alone is weak. Exit 1 is the
    # validation code in LDM's contract, but almost anything that goes wrong
    # this early also exits 1 -- observed for real while writing this: against a
    # binary without #1621 the same package reached verify_runtime_environment
    # and exited 1 on "VOLUME MOUNTING IS BROKEN", which a bare code check would
    # have called a pass.
    if ($code -ne 1) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: expected exit 1 (validation) for an unparseable .ldmp manifest (${Shape}), got ${code}.`n   Output was: ${out}" }
    }
    if ($out -notmatch "manifest 'meta' could not be parsed") {
        return @{ Ok = $false; Message = "[ERROR] ERROR: the .ldmp was refused with exit 1, but not for the manifest parse (${Shape}).`n   Output was: ${out}" }
    }

    return @{ Ok = $true; Message = "[SUCCESS] Unparseable .ldmp manifest refused (${Shape}; exit 1, before any project was created)." }
}

# LDM-#2175 / #2264: a portless localhost OAuth redirect is rewritten.
#
# The rewriter's guard accepted any URI containing 'localhost' while its
# substitution required 'localhost:<digits>', so 'http://localhost/...' was
# admitted and returned unchanged -- silently, and without the buildTimestamp
# bump that forces Liferay to re-read the block. The fix makes the port
# optional.
#
# Asserts only that the redirect now carries A port. Which port is a separate
# question, and not the one #2175 answered.
#
# Its own throwaway project, written from a meta file and never booted, so it
# cannot change the extension set the main project's assertions count.
# Measured at ~6s per 'run --no-up', with no image pull.
#
# Parity with verify_portless_redirect_rewrite in verify_e2e_refactor.sh.
function Test-PortlessRedirectRewrite {
    param(
        [string]$LdmCmd,
        [string]$VenvPython,
        [string]$WorkDir,
        [string]$ProjectName
    )

    $projDir = Join-Path $WorkDir $ProjectName
    $srcRoot = Join-Path $WorkDir "$ProjectName-cx-src"
    $cxName = "e2e-portless-oauth"
    $cxSrc = Join-Path $srcRoot $cxName
    $deployed = Join-Path $projDir "osgi/client-extensions/$cxName.zip"
    $fail = ""
    $deployRedirects = @()
    # The redirect URIs in the DEPLOYED zip, one per line. Read twice: after
    # 'ldm deploy' (LDM-#2707) and after the second run (LDM-#2175).
    function Read-RedirectUris {
        $env:LDM_E2E_DEPLOYED = $deployed
        try {
            & $VenvPython -c @"
import os, zipfile
text = zipfile.ZipFile(os.environ['LDM_E2E_DEPLOYED']).read('client-extension.yaml').decode()
print('\n'.join(l.strip().lstrip('-').strip() for l in text.splitlines() if '/o/oauth2/redirect' in l))
"@ 2>&1 | ForEach-Object { "$_".Trim() } | Where-Object { $_ }
        } finally {
            Remove-Item Env:LDM_E2E_DEPLOYED -ErrorAction SilentlyContinue
        }
    }

    foreach ($stale in @($projDir, $srcRoot)) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }
    New-Item -ItemType Directory -Force -Path $projDir, $cxSrc | Out-Null

    $env:LDM_E2E_PROJ_DIR = $projDir
    $env:LDM_E2E_PROJ_NAME = $ProjectName
    $env:LDM_E2E_CX_SRC = $cxSrc
    $env:LDM_E2E_CX_NAME = $cxName
    # Written by Python rather than Set-Content: Windows PowerShell 5.1 writes
    # a BOM with -Encoding UTF8, and the fixture must be byte-identical to the
    # bash half's. No literal double quote may appear in the code: 5.1 strips
    # them from a native command's argument, so the LCP.json line once ran as
    # '{\n    id: ...}' and wrote invalid JSON. json.dumps produces the bash
    # half's exact bytes without one.
    & $VenvPython -c @"
import json, os, shutil
proj, cx_src, cx = os.environ['LDM_E2E_PROJ_DIR'], os.environ['LDM_E2E_CX_SRC'], os.environ['LDM_E2E_CX_NAME']
with open(os.path.join(proj, 'meta'), 'w', encoding='utf-8', newline='\n') as fh:
    fh.write(json.dumps({'tag': '2026.q1.7-lts', 'container_name': os.environ['LDM_E2E_PROJ_NAME'],
                         'port': 8095, 'db_type': 'hypersonic'}) + '\n')
with open(os.path.join(cx_src, 'client-extension.yaml'), 'w', encoding='utf-8', newline='\n') as fh:
    fh.write(cx + ':\n'
             '    homePageURL: http://localhost\n'
             '    name: E2E Portless OAuth\n'
             '    redirectURIs:\n'
             '        - http://localhost/o/oauth2/redirect\n'
             '    type: oAuthApplicationUserAgent\n')
with open(os.path.join(cx_src, 'LCP.json'), 'w', encoding='utf-8', newline='\n') as fh:
    fh.write(json.dumps({'id': 'e2eportlessoauth', 'kind': 'Deployment'}, indent=4) + '\n')
shutil.make_archive(os.path.join(proj, cx), 'zip', cx_src)
"@
    $buildCode = $LASTEXITCODE
    foreach ($name in @("LDM_E2E_PROJ_DIR", "LDM_E2E_PROJ_NAME", "LDM_E2E_CX_SRC", "LDM_E2E_CX_NAME")) {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
    }

    if ($buildCode -ne 0) {
        $fail = "could not build the fixture"
    } else {
        & $VenvPython (Join-Path $PSScriptRoot "check_cx_fixture_realism.py") $cxName $cxSrc *> $null
        if ($LASTEXITCODE -ne 0) { $fail = "the fixture is not shaped like a real client extension (LDM-#1975)" }
    }

    $prev = Get-Location
    Set-Location $projDir
    try {
        if (-not $fail) {
            & $LdmCmd -y run . --no-up --no-seed *> $null
            if ($LASTEXITCODE -ne 0) { $fail = "'ldm run --no-up' failed on the throwaway project" }
        }
        if (-not $fail) {
            & $LdmCmd -y deploy . "$cxName.zip" *> $null
            if ($LASTEXITCODE -ne 0) { $fail = "'ldm deploy' refused the fixture" }
        }
        # LDM-#2707: read the zip BEFORE the second run. 'ldm deploy' itself
        # must write the addresses; the run below rewrites them too, so a read
        # after it cannot tell a deploy that skipped the rewrite from one that
        # did it.
        if (-not $fail) {
            $deployRedirects = @(Read-RedirectUris)
            if ($LASTEXITCODE -ne 0) { $fail = "could not read $deployed after the deploy: $($deployRedirects -join ' ')" }
        }
        if (-not $fail) {
            & $LdmCmd -y run . --no-up --no-seed *> $null
            if ($LASTEXITCODE -ne 0) { $fail = "'ldm run --no-up' failed after the deploy" }
        }
    } finally {
        Set-Location $prev
    }

    $redirects = @()
    if (-not $fail) {
        $redirects = @(Read-RedirectUris)
        if ($LASTEXITCODE -ne 0) { $fail = "could not read ${deployed}: $($redirects -join ' ')" }
    }

    Set-Location $WorkDir
    try { & $LdmCmd -y rm $ProjectName --delete *> $null } finally { Set-Location $prev }
    foreach ($stale in @($projDir, $srcRoot)) {
        if (Test-Path $stale) { Remove-Item -Recurse -Force $stale -ErrorAction SilentlyContinue }
    }

    if ($fail) {
        return @{ Ok = $false; Message = "[ERROR] ERROR: portless redirect check could not run: $fail (LDM-#2175)." }
    }
    $rewritten = @($redirects | Where-Object { $_ -cmatch '^http://localhost:[0-9]+/o/oauth2/redirect$' })
    if ($rewritten.Count -eq 0) {
        $shown = if ($redirects.Count) { $redirects -join ', ' } else { "<none>" }
        return @{ Ok = $false; Message = "[ERROR] ERROR: the portless OAuth redirect was not rewritten -- deployed value(s): $shown (LDM-#2175)." }
    }
    if (@($deployRedirects | Where-Object { $_ -cmatch '^http://localhost:[0-9]+/o/oauth2/redirect$' }).Count -eq 0) {
        $shown = if ($deployRedirects.Count) { $deployRedirects -join ', ' } else { "<none>" }
        return @{ Ok = $false; Message = "[ERROR] ERROR: 'ldm deploy' did not rewrite the OAuth redirect; only the next 'ldm run' did -- value(s) after the deploy: $shown (LDM-#2707)." }
    }
    return @{ Ok = $true; Message = "[SUCCESS] Portless OAuth redirect rewritten on deploy: http://localhost/o/oauth2/redirect -> $($rewritten -join ', ') (LDM-#2175, LDM-#2707)." }
}

function Log-AndRun {
    param($msg, $cmd, $args_list)
    Show-Progress
    Write-Host ">> $msg"
    $res = & $cmd $args_list.Split(' ') 2>&1
    $res | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
    if ($LASTEXITCODE -ne 0) { 
        Write-Host $res -ForegroundColor Red
        throw "Command failed: $msg" 
    }
}

try {
    # 1. Cleanup
    # LDM-#2371: the project only. The SHARED infra is cleared further down,
    # once the running-projects pre-flight has passed -- see
    # PRE_RUN_INFRA_RESET.
    Invoke-Cleanup $LDM_CMD "-y rm ldm-smoke-test --delete"

    # LDM-#1406: refuse to start without room to finish.
    #
    # A run that exhausts the disk fails somewhere in the middle and surfaces as
    # whatever broke first -- a PostgreSQL PANIC, an Elasticsearch write block,
    # a truncated layer -- rather than as "you are out of disk". The report then
    # reads as a defect finding, and these reports are the project's honest
    # record of what was tested.
    #
    # Asked of DOCKER, not the host. On Docker Desktop the engine's storage
    # lives in a VM with its own, far smaller disk, so Get-PSDrive would pass on
    # exactly the machines most likely to fail. Measured on one developer
    # machine: host 109.2 GB free, Docker VM 12.5 GB. Same reasoning as
    # Doctor._check_absolute_disk_space (LDM-#1095); using `docker run alpine
    # df` also keeps this identical to the .sh implementation.
    # LDM-#1430: was 10, and the gate is -lt, so exactly 10 GB passed -- then the
    # run died mid-snapshot with ENOSPC on a machine that had just been pruned.
    # The images alone are ~7.5 GB before the running stack grows, and the
    # snapshot then writes a database dump plus a tar of every payload directory
    # on top of that. 10 GB covered the pull and nothing after it.
    $minDiskGb = if ($env:LDM_VERIFY_MIN_DISK_GB) { [int]$env:LDM_VERIFY_MIN_DISK_GB } else { 15 }
    # LDM-#1419: clear leftovers from a PREVIOUS run before starting. The port
    # holder is named per-run, so only that run's cleanup removes it; a run
    # killed mid-flight leaves a container publishing 5601 that no later run
    # touches, and the next run then reports "Port 5601 is already in use"
    # during work unrelated to the port-conflict check. Sweep by prefix, because
    # this run cannot know what its predecessors were called.
    $staleHolders = docker ps -aq --filter "name=^ldm-e2e-port-holder-" 2>$null
    if ($staleHolders) {
        Write-Host "[INFO]  Removing leftover port holder(s) from a previous run..."
        $staleHolders | ForEach-Object { docker rm -f $_ 2>$null | Out-Null }
    }
    $staleConflict = docker ps -aq --filter "name=portconflict-" 2>$null
    if ($staleConflict) {
        $staleConflict | ForEach-Object { docker rm -f $_ 2>$null | Out-Null }
    }

    # LDM-#1419: record whether the global database pre-existed, so the #1400
    # check can put the machine back as it found it -- `ldm db start` provisions
    # it when absent and only stops it afterwards.
    $dbGlobalPreexisted = [bool](docker ps -aq --filter "name=^liferay-db-global$" 2>$null)

    # LDM-#2656: refuse at the start when another container holds port 5433.
    # `ldm db start` provisions liferay-db-global on host port 5433, so any
    # other running container there fails the LDM-#1400 check part-way through
    # the run, for a reason unrelated to LDM (the v2.27.2-pre.6 Colima run).
    $dbPortHolders = @(Get-DbPortHolders)
    if ($dbPortHolders.Count -gt 0) {
        Write-Host "[ERROR] ERROR: host port 5433 is held by: $($dbPortHolders -join ', ') (LDM-#2656)." -ForegroundColor Red
        Write-Host "   'ldm db start' publishes the global PostgreSQL database on 5433, so its check"
        Write-Host "   would fail part-way through the run for a reason unrelated to LDM."
        Write-Host "   Stop it, or move it to another port, then re-run:"
        foreach ($holder in $dbPortHolders) { Write-Host "     docker stop $holder" }
        throw "Host port 5433 is held by $($dbPortHolders -join ', '). Refusing before pulling anything, so no half-finished report is written."
    }

    if (-not (Test-DockerDiskSpace -NeedGb $minDiskGb -Label "to finish")) {
        throw "Insufficient Docker disk space, need $minDiskGb GB. Refusing before pulling anything, so no half-finished report is written."
    }

    # LDM-#1438: record the starting figures so the run can report what it cost.
    # Disk exhaustion broke verification on three platforms in the v2.18.0 cycle
    # and was invisible until a run died at 100% capacity -- free space was
    # printed once, at the start, and never mentioned again.
    $script:DiskStartDockerGb = Get-DockerFreeGb
    $script:DiskStartHostGb = Get-HostFreeGb

    # LDM-#2214: what Docker already had, so the cleanup removes only what
    # THIS run added. Taken here, beside the disk figures and BEFORE the
    # pre-pull below, for the same reason those are -- "what did this run
    # cost?" cannot be answered from the end state alone.
    #
    # Images by full ID, never by tag: a tag the run merely re-pointed is not
    # a download, and a re-pulled tag whose digest was already present must
    # not be reaped. The ID is the only identifier that tells those apart.
    $script:InventoryStartImages = @(
        & docker image ls -q --no-trunc 2>$null | Where-Object { $_ })
    $script:InventoryStartVolumes = @(
        & docker volume ls --format '{{.Name}}' 2>$null | Where-Object { $_ })

    # Pre-pull large images to avoid containerd lease timeouts during the timed E2E run
    # LDM-#2085: refuse to run while another LDM project is live.
    # Parity with the shell half; see it for the full reasoning.
    #
    # This suite reconfigures GLOBAL infrastructure -- the shared proxy and
    # the shared search node -- which other projects are using. 'ldm infra
    # setup' will refuse to recreate the SSL proxy while they run, so the run
    # fails partway through anyway; and if Elasticsearch misses its readiness
    # window LDM wipes the SHARED search data directory, destroying every
    # project's index silently while they keep reporting healthy (LDM-#2083).
    #
    # ConvertTo-LdmArray is not optional here: PowerShell 5.1 does not
    # enumerate a deserialized JSON array, so a bare foreach over the result
    # sees one object and this check would miss every project but the first
    # (LDM-#1300).
    $runningRaw = & $LDM_CMD list --json 2>$null | Out-String
    $runningNames = @()
    if ($runningRaw -and $runningRaw.Trim()) {
        try {
            $rows = ConvertTo-LdmArray -Value (ConvertFrom-LdmJson -Raw $runningRaw -Label "list --json")
            $runningNames = @($rows | Where-Object { "$($_.status)".ToLower() -eq "running" } |
                ForEach-Object { $_.project })
        } catch {
            # A parse failure must not block the suite: this is a courtesy
            # guard, and refusing on an unreadable list would be a new way to
            # fail. The run proceeds and hits the SSL refusal as before.
            Write-Host "[WARN]  Could not read 'ldm list --json'; skipping the running-project check." -ForegroundColor Yellow
        }
    }
    if ($runningNames.Count -gt 0) {
        Write-TrapNote "[ERROR] ERROR: other LDM projects are running: $($runningNames -join ', ')" -Color Red
        Write-TrapNote ""
        Write-TrapNote "   This suite reconfigures the SHARED proxy and search node, which those"
        Write-TrapNote "   projects are using. Two things can happen, and the second is why this"
        Write-TrapNote "   refuses rather than warns:"
        Write-TrapNote ""
        Write-TrapNote "     * 'ldm infra setup' will refuse to recreate the SSL proxy while they"
        Write-TrapNote "       run, so the suite fails partway through anyway."
        Write-TrapNote "     * if Elasticsearch misses its readiness window, LDM wipes the SHARED"
        Write-TrapNote "       search data directory -- destroying those projects' indexes,"
        Write-TrapNote "       silently, while they continue to report healthy (LDM-#2083)."
        Write-TrapNote ""
        Write-TrapNote "   Stop them first, then re-run:"
        foreach ($rp in $runningNames) { Write-TrapNote "       ldm stop $rp" }
        Write-TrapNote ""
        Write-TrapNote "   They will reindex on their next boot if their index was already lost."
        exit 1
    }

    # PRE_RUN_INFRA_RESET (LDM-#2371): parity with the shell half; see it for
    # the full reasoning. Clears a previous run's shared infra, and only once
    # the pre-flight above has established nothing else is using it.
    Invoke-Cleanup $LDM_CMD "-y infra down"

    Write-Host "[INFO]  Pre-pulling required Docker images..."
    & docker pull liferay/dxp:2026.q1.7-lts --quiet
    & docker pull postgres:16.2 --quiet

    Set-ProgressPhase 2 "Global infrastructure"
    # LDM-#2696: on failure, name what holds the SSL port and list every
    # container before the failure propagates unchanged. Parity with the
    # LOG_AND_RUN_ON_FAIL hook in the bash half.
    try {
        Log-AndRun "Initializing Infrastructure" $LDM_CMD "-y infra setup --search"
    } catch {
        try { Write-InfraSetupFailureDiagnostic } catch { }
        throw
    }

    # LDM-#2244: the global infra containers are labelled as LDM's. 'infra
    # setup --search' has just succeeded, so liferay-search-global is running
    # here and must carry infra_container_labels("search") (handlers/infra.py).
    # The proxy is the infra Compose stack, which must run as project
    # 'ldm-infra', not 'resources'. PRE_RUN_INFRA_RESET above removed both
    # containers, so these were created by the binary under test. Labels are
    # read as JSON -- a Go template naming a key would need embedded double
    # quotes, which Windows PowerShell 5.1 strips from native arguments.
    # Parity with the bash half.
    Write-Host ">> Verifying the global infra containers carry LDM's labels (LDM-#2244)..."
    $infraSearchRaw = (& docker inspect --format '{{json .Config.Labels}}' liferay-search-global 2>&1 | ConvertTo-LdmText).Trim()
    $infraSearchLabels = $null
    try { $infraSearchLabels = $infraSearchRaw | ConvertFrom-Json } catch { $infraSearchLabels = $null }
    if ($infraSearchLabels -and ($infraSearchLabels.'com.liferay.ldm.managed' -ceq "true") -and ($infraSearchLabels.'com.liferay.ldm.infra' -ceq "search")) {
        Write-Verdict "[SUCCESS] liferay-search-global carries com.liferay.ldm.managed=true and com.liferay.ldm.infra=search (LDM-#2244)."
    } else {
        Write-Verdict "[ERROR] liferay-search-global lacks LDM's infra labels (LDM-#2244). Its labels: $infraSearchRaw"
        exit 1
    }
    $infraProxyRunning = (& docker inspect --format '{{.State.Running}}' liferay-proxy-global 2>$null | ConvertTo-LdmText).Trim()
    if ($infraProxyRunning -ceq "true") {
        $infraProxyRaw = (& docker inspect --format '{{json .Config.Labels}}' liferay-proxy-global 2>&1 | ConvertTo-LdmText).Trim()
        $infraProxyLabels = $null
        try { $infraProxyLabels = $infraProxyRaw | ConvertFrom-Json } catch { $infraProxyLabels = $null }
        if ($infraProxyLabels -and ($infraProxyLabels.'com.docker.compose.project' -ceq "ldm-infra")) {
            Write-Verdict "[SUCCESS] liferay-proxy-global runs as Compose project 'ldm-infra' (LDM-#2244)."
        } else {
            Write-Verdict "[ERROR] liferay-proxy-global is not Compose project 'ldm-infra' -- 'resources' is the pre-#2244 name (LDM-#2244). Its labels: $infraProxyRaw"
            exit 1
        }
    } else {
        Write-Verdict "[WARNING] SKIPPED (not run): liferay-proxy-global is not running, so its Compose project label was NOT evaluated (LDM-#2244). This is not a pass."
    }

    # LDM-#1975 section: guardrails -- CLI refusals, compute targets, port
    # diagnosis. None of it needs a booted portal and none of it observes the
    # Liferay/Docker boundary. Body deliberately not re-indented.
    if (Test-SectionEnabled "guardrails") {
    Set-ProgressPhase 4 "Guardrails"
    # LDM-#2100: recorded BEFORE the change, restored by the finalizer.
    #
    # LDM-#2121: read the port LDM would CHOOSE, not the port the machine
    # happens to be on. This used to docker inspect the live proxy, so on a
    # machine already polluted by an earlier run it captured 8443, compared
    # 8443 against 8443 at restore time, and correctly concluded there was
    # nothing to do -- leaving the machine exactly as wrong as it found it.
    # handlers/infra.py resolves this from --ssl-port, else LDM_SSL_PORT, else
    # 443, and there is no persisted global default.
    $script:ORIGINAL_SSL_PORT = "443"
    if ($env:LDM_SSL_PORT -match '^\d+$') {
        $script:ORIGINAL_SSL_PORT = $env:LDM_SSL_PORT
    }

    Start-Check "Verifying Custom SSL Port & Recreate"
    # LDM-#2136: resolved immediately before the check, not at the top of the
    # run -- the image pulls sit in between, and a port free then can be taken
    # by now.
    $SSL_TEST_PORT = Get-FreeSslTestPort -Preferred 8443
    Log-AndRun "Custom SSL Port Setup" $LDM_CMD "-y infra setup --ssl-port $SSL_TEST_PORT --force-recreate"
    $dockerInspect = & docker inspect liferay-proxy-global
    # Built as a literal and escaped, rather than interpolated into a regex:
    # the port is a number here, but a pattern assembled by hand is how a
    # metacharacter gets into one later.
    $sslPortPattern = [regex]::Escape('"HostPort": "' + $SSL_TEST_PORT + '"')
    if ($dockerInspect -cmatch $sslPortPattern) {
        Write-Verdict "[SUCCESS] Custom SSL Port & Recreate verified (port $SSL_TEST_PORT)."
    } else {
        Write-Host "[ERROR] ERROR: Traefik proxy was not recreated on custom port $SSL_TEST_PORT!" -ForegroundColor Red
        exit 1
    }


    # 2. Guardrails
    Start-Check "Verifying Dev Guardrails"
    $env:CI = "true"
    $res = & $LDM_CMD system version --bump patch 2>&1
    $env:CI = "false"
    if ($res -cmatch "Developer utility requires LDM_DEV_MODE=true" -or $res -cmatch "Action restricted") { 
        Write-Verdict "[SUCCESS] Dev Guardrails verified."
    } else { 
        Write-Host "[ERROR] ERROR: Dev Guardrails failed! Output was: $res" -ForegroundColor Red
        exit 1
    }

    # LDM-#2477: 'ldm dev-setup --help' must print usage and exit 0 -- help,
    # not a setup run. Run from an empty temp dir, which must still be empty
    # afterwards. Parity with the bash half.
    Start-Check "Verifying 'ldm dev-setup --help' prints usage (LDM-#2477)"
    $devSetupHelpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ldm-dev-setup-help-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $devSetupHelpDir -Force | Out-Null
    Push-Location $devSetupHelpDir
    try {
        $devSetupHelpRaw = & $LDM_CMD dev-setup --help 2>&1
        $devSetupHelpRc = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    $devSetupHelpText = [string]($devSetupHelpRaw | ConvertTo-LdmText)
    $devSetupHelpLeft = (@(Get-ChildItem -Force -LiteralPath $devSetupHelpDir | ForEach-Object { $_.Name }) -join ", ")
    Remove-Item -Recurse -Force $devSetupHelpDir -ErrorAction SilentlyContinue
    if ($devSetupHelpRc -eq 0 -and $devSetupHelpText.Contains("usage:") -and -not $devSetupHelpLeft) {
        Write-Verdict "[SUCCESS] 'ldm dev-setup --help' exits 0 with usage and creates nothing (LDM-#2477)."
    } else {
        Write-Verdict "[ERROR] 'ldm dev-setup --help' exited $devSetupHelpRc, or printed no 'usage:', or created files: '$devSetupHelpLeft' (LDM-#2477)."
        Write-Verdict "--- what it said ---"
        foreach ($devSetupHelpLine in ($devSetupHelpText -split "`n")) { Write-Verdict $devSetupHelpLine.TrimEnd() }
        Write-Verdict "--- end ---"
        exit 1
    }

    Start-Check "Verifying the cascading-default write guard (LDM-#1651)"
    $cascadingGuard = Test-CascadingDefaultGuard -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($cascadingGuard.Ok) {
        Write-Verdict $cascadingGuard.Message
    } else {
        Write-TrapNote $cascadingGuard.Message -Color Red
        exit 1
    }

    Start-Check "Verifying config reset-all and revert (LDM-#1853/#1854)"
    $configRevert = Test-ConfigResetAndRevert -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($configRevert.Ok) {
        Write-Verdict $configRevert.Message
    } else {
        Write-TrapNote $configRevert.Message -Color Red
        exit 1
    }

    Start-Check "Verifying 'ldm config' answers from the store that decides (LDM-#2174)"
    $configStore = Test-ConfigAnswersFromTheDecidingStore -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($configStore.Ok) {
        Write-Verdict $configStore.Message
    } else {
        Write-TrapNote $configStore.Message -Color Red
        exit 1
    }

    Start-Check "Verifying the offline slice of 'ldm ai' (LDM-#2138)"
    $aiOffline = Test-AiOffline -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($aiOffline.Ok) {
        Write-Verdict $aiOffline.Message
    } else {
        Write-TrapNote $aiOffline.Message -Color Red
        exit 1
    }

    Start-Check "Verifying SSL renewal re-issues into the documented directory (LDM-#1958)"
    $sslRenew = Test-SslRenewalReissues -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($sslRenew.Ok) {
        Write-Verdict $sslRenew.Message
    } else {
        Write-TrapNote $sslRenew.Message -Color Red
        exit 1
    }

    Start-Check "Verifying --mac-address is persisted (LDM-#1759/#1771)"
    $macPin = Test-MacAddressPersisted -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($macPin.Ok) {
        Write-Verdict $macPin.Message
    } else {
        Write-TrapNote $macPin.Message -Color Red
        exit 1
    }

    Start-Check "Verifying the MAC pin's refusal fires (LDM-#1798/#1808)"
    $macRefusal = Test-MacPinRefusal -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($macRefusal.Ok) {
        Write-Verdict $macRefusal.Message
    } else {
        Write-TrapNote $macRefusal.Message -Color Red
        exit 1
    }

    Start-Check "Verifying containers-removed-volumes-intact end-to-end (LDM-#1870/#1873)"
    $notCreated = Test-ContainersRemovedVolumesIntact -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($notCreated.Ok) {
        Write-Verdict $notCreated.Message
    } else {
        Write-TrapNote $notCreated.Message -Color Red
        exit 1
    }

    Start-Check "Verifying the stop hint and the start confirmation (LDM-#1937)"
    $stopHint = Test-StopHintAndStartConfirmation -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($stopHint.Ok) {
        Write-Verdict $stopHint.Message
    } else {
        Write-TrapNote $stopHint.Message -Color Red
        exit 1
    }

    Start-Check "Verifying a local --delete stays local (LDM-#2077)"
    $localDel = Test-LocalDeleteStaysLocal -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($localDel.Ok) {
        Write-Verdict $localDel.Message
    } else {
        Write-TrapNote $localDel.Message -Color Red
        exit 1
    }

    Start-Check "Verifying --delete spares a project with a longer name (LDM-#2777)"
    $pfxDel = Test-TeardownSparesPrefixedProject -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($pfxDel.Ok) {
        Write-Verdict $pfxDel.Message
    } else {
        Write-TrapNote $pfxDel.Message -Color Red
        exit 1
    }

    Start-Check "Verifying a node-targeted --delete announces and degrades (LDM-#2080)"
    $nodeDel = Test-NodeDeleteAnnouncesAndDegrades -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($nodeDel.Ok) {
        Write-Verdict $nodeDel.Message
    } else {
        Write-TrapNote $nodeDel.Message -Color Red
        exit 1
    }

    Start-Check "Verifying LDM_BRINGUP_TIMEOUT is read by the binary (LDM-#2064)"
    $bringupTmo = Test-BringupTimeoutIsReadByTheBinary -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($bringupTmo.Ok) {
        Write-Verdict $bringupTmo.Message
    } else {
        Write-TrapNote $bringupTmo.Message -Color Red
        exit 1
    }

    # --- LDM-#2109: the search-wipe guard (LDM-#2083) -----------------------
    Start-Check "Verifying the search wipe is guarded (LDM-#2083/#2109)"
    $searchWipe = Test-SearchWipeGuard -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($searchWipe.Ok) {
        Write-Verdict $searchWipe.Message
    } else {
        Write-TrapNote $searchWipe.Message -Color Red
        exit 1
    }
    # --- end LDM-#2109 ------------------------------------------------------

    Start-Check "Verifying --force is not an always-firing positional (LDM-#1835)"
    $forcePos = Test-ForceIsNotAPositional -LdmCmd $LDM_CMD
    if ($forcePos.Ok) {
        Write-Verdict $forcePos.Message
    } else {
        Write-TrapNote $forcePos.Message -Color Red
        exit 1
    }

    Start-Check "Verifying --container is honoured and sanitised (LDM-#1836)"
    $cname = Test-ContainerNameHonoured -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($cname.Ok) {
        Write-Verdict $cname.Message
    } else {
        Write-TrapNote $cname.Message -Color Red
        exit 1
    }

    Start-Check "Verifying 'ldm guide' precedence output (LDM-#1824)"
    $guide = Test-GuidePrecedence -LdmCmd $LDM_CMD
    if ($guide.Ok) {
        Write-Verdict $guide.Message
    } else {
        Write-TrapNote $guide.Message -Color Red
        exit 1
    }

    Start-Check "Verifying 'ldm init' accepts --tag-prefix (LDM-#2168)"
    $initTagPrefix = Test-InitAcceptsTagPrefix -LdmCmd $LDM_CMD
    if ($initTagPrefix.Ok) {
        Write-Verdict $initTagPrefix.Message
    } else {
        Write-TrapNote $initTagPrefix.Message -Color Red
        exit 1
    }

    Start-Check "Verifying 'ldm config env -s <service>' refuses rather than writing to Liferay (LDM-#2384)"
    $envSvc = Test-ConfigEnvRefusesOtherService -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($envSvc.Ok) {
        Write-Verdict $envSvc.Message
    } else {
        Write-TrapNote $envSvc.Message -Color Red
        exit 1
    }

    Start-Check "Verifying 'ldm doctor' warns on a missing OAuth ERC list (LDM-#2407)"
    $ercDoctor = Test-DoctorWarnsMissingOAuthErcList -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE
    if ($ercDoctor.Ok) {
        Write-Verdict $ercDoctor.Message
    } else {
        Write-TrapNote $ercDoctor.Message -Color Red
        exit 1
    }

    Start-Check "Verifying the linked workspace path is recorded (LDM-#1684/#1689)"
    $linkedWs = Test-LinkedWorkspacePath -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE -ProjectName $LINKED_WS_PROJECT
    if ($linkedWs.Ok) {
        Write-Verdict $linkedWs.Message
    } else {
        Write-TrapNote $linkedWs.Message -Color Red
        exit 1
    }

    Start-Check "Verifying Liferay Cloud workspace import (LDM-#1681)"
    $cloudImport = Test-CloudWorkspaceImport -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE -ProjectName $CLOUD_IMPORT_PROJECT -NoIdProjectName $CLOUD_NOID_PROJECT
    if ($cloudImport.Ok) {
        Write-Verdict $cloudImport.Message
    } else {
        Write-TrapNote $cloudImport.Message -Color Red
        exit 1
    }

    Start-Check "Verifying the workspace product-pin mismatch warning (LDM-#1658)"
    $productPin = Test-WorkspaceProductPin -LdmCmd $LDM_CMD -WorkDir $LDM_WORKSPACE -ProjectName $PRODUCT_PIN_PROJECT
    if ($productPin.Ok) {
        Write-Verdict $productPin.Message
    } else {
        Write-TrapNote $productPin.Message -Color Red
        exit 1
    }

    Start-Check "Verifying local .ldmp manifest verification (LDM-#1621)"
    $ldmpRefusal = Test-LdmpManifestRefusal -LdmCmd $LDM_CMD -VenvPython $VENV_PYTHON -WorkDir $LDM_WORKSPACE -ProjectName $LDMP_REFUSAL_PROJECT
    if ($ldmpRefusal.Ok) {
        Write-Verdict $ldmpRefusal.Message
    } else {
        Write-TrapNote $ldmpRefusal.Message -Color Red
        exit 1
    }

    # LDM-#1629: the same refusal, on the manifest shape the strict read used
    # to miss entirely. Run separately rather than folded into the check above
    # because the two corruptions take different branches of read_meta -- the
    # one above fails in json.loads, this one has to be caught by the flat
    # parser -- so a single fixture cannot cover both.
    Start-Check "Verifying the .ldmp manifest refusal on a saved HTTP error page (LDM-#1629)"
    $ldmpHtmlRefusal = Test-LdmpManifestRefusal -LdmCmd $LDM_CMD -VenvPython $VENV_PYTHON -WorkDir $LDM_WORKSPACE -ProjectName $LDMP_REFUSAL_PROJECT -Shape "html-error-page"
    if ($ldmpHtmlRefusal.Ok) {
        Write-Verdict $ldmpHtmlRefusal.Message
    } else {
        Write-TrapNote $ldmpHtmlRefusal.Message -Color Red
        exit 1
    }

    Start-Check "Verifying a portless localhost OAuth redirect is rewritten (LDM-#2175)"
    $portless = Test-PortlessRedirectRewrite -LdmCmd $LDM_CMD -VenvPython $VENV_PYTHON -WorkDir $LDM_WORKSPACE -ProjectName $PORTLESS_PROJECT
    if ($portless.Ok) {
        Write-Verdict $portless.Message
    } else {
        Write-TrapNote $portless.Message -Color Red
        exit 1
    }

    Start-Check "Verifying Sudo Guard (Behavioral)"
    Write-Host "[WARNING]  Skipping behavioral Sudo Guard check (Sudo allowed in CI/Windows environment)."

    Start-Check "Verifying System Tray (GUI)"
    $trayProcess = Start-Process -FilePath $LDM_CMD -ArgumentList "tray" -NoNewWindow -PassThru -RedirectStandardOutput "tray.log" -RedirectStandardError "tray_err.log"
    Start-Sleep -Seconds 5
    if (-not $trayProcess.HasExited) {
        Write-Verdict "[SUCCESS] System Tray application started successfully and remained alive."
        # LDM-#2389: ldm.exe is a PyInstaller one-file build, so the PID
        # Start-Process returns is its bootloader and the tray runs in a child
        # ldm.exe. Stopping only the bootloader left that child attached to this
        # console, and 'exit' hung after every run. /T stops the whole tree.
        & taskkill.exe /T /F /PID $trayProcess.Id 2>$null | Out-Null
    } else {
        # To the report, not only the console, as the .sh twin.
        Write-Verdict "[ERROR] ERROR: System Tray application crashed or failed to start!"
        Write-Verdict "--- STDOUT ---"
        foreach ($line in @(Get-Content "tray.log" -ErrorAction SilentlyContinue)) { Write-Verdict $line }
        Write-Verdict "--- STDERR ---"
        foreach ($line in @(Get-Content "tray_err.log" -ErrorAction SilentlyContinue)) { Write-Verdict $line }
        exit 1
    }

    Start-Check "Verifying ldm doctor Dependency Integrity"
    $doctorOut = & $LDM_CMD doctor --detailed --skip-project 2>&1
    $doctorStr = ($doctorOut -join "`n")
    if ($doctorStr -cmatch "Dependency Integrity") {
        if ($doctorStr -match "Dependency Integrity.*(Failed|Missing|FAILED)") {
            Write-Host "[ERROR] ERROR: ldm doctor Dependency Integrity check failed!" -ForegroundColor Red
            $doctorOut | Where-Object { $_ -cmatch "Dependency Integrity" } | Write-Host
            Add-Content -Path $RESULTS_FILE_TMP -Value "ERROR: ldm doctor Dependency Integrity failed"
            exit 1
        } else {
            Write-Verdict "[SUCCESS] ldm doctor Dependency Integrity verified."
            Add-Content -Path $RESULTS_FILE_TMP -Value "ldm doctor Dependency Integrity: PASSED"
        }
    } else {
        Write-Host "[WARNING] Skipping Dependency Integrity check (binary install - no requirements.txt found)."
    }

    Start-Check "Verifying Project Collision Detection"
    $colRes = & $LDM_CMD -y run "collision-test" --tag "2026.q1.4-lts" --port 8099 --no-wait --no-up --no-seed 2>&1
    # Check if collision-test directory exists
    if (-not (Test-Path "collision-test")) {
        Write-Host "[ERROR] ERROR: Failed to initialize collision-test project." -ForegroundColor Red
        exit 1
    }
    New-Item -ItemType Directory -Path "collision-test/nested" -Force | Out-Null
    $nestedRes = & {
        $prev = Get-Location
        Set-Location "collision-test/nested"
        $origGA = $env:GITHUB_ACTIONS
        $origCI = $env:CI
        $origGL = $env:GITLAB_CI
        $origAR = $env:LDM_ALLOW_ROOT
        $env:GITHUB_ACTIONS = $null
        $env:CI = $null
        $env:GITLAB_CI = $null
        $env:LDM_ALLOW_ROOT = "true"
        $out = "n" | & $LDM_CMD run "./collision-test" --port 8099 --no-wait --no-up --no-seed 2>&1
        $env:GITHUB_ACTIONS = $origGA
        $env:CI = $origCI
        $env:GITLAB_CI = $origGL
        $env:LDM_ALLOW_ROOT = $origAR
        Set-Location $prev
        $out
    }
    if ($nestedRes -cmatch "Project collision" -or $nestedRes -cmatch "already registered") {
        Write-Verdict "[SUCCESS] Project Collision verified."
    } else {
        Write-Host "[ERROR] ERROR: Project Collision detection failed! Output was: $nestedRes" -ForegroundColor Red
        Invoke-Cleanup $LDM_CMD "-y rm collision-test --delete"
        exit 1
    }
    Invoke-Cleanup $LDM_CMD "-y rm collision-test --delete"
    if (Test-Path "collision-test") { Remove-Item -Recurse -Force "collision-test" }

    Start-Check "Verifying Tag Validation Guardrail"
    $tagRes = & $LDM_CMD -y run "tag-val-test" --tag "invalid-tag" --port 8099 --no-wait --no-up --no-seed 2>&1
    if ($tagRes -cmatch "not listed in official Liferay releases") {
        Write-Verdict "[SUCCESS] Tag Validation Guardrail verified."
    } else {
        Write-Host "[ERROR] ERROR: Tag Validation Guardrail failed! Output was: $tagRes" -ForegroundColor Red
        Invoke-Cleanup $LDM_CMD "-y rm tag-val-test --delete"
        exit 1
    }
    Invoke-Cleanup $LDM_CMD "-y rm tag-val-test --delete"
    if (Test-Path "tag-val-test") { Remove-Item -Recurse -Force "tag-val-test" }

    Start-Check "Verifying Compute Target Management & Connectivity Probe"
    Log-AndRun "Target List" $LDM_CMD "target ls"
    Log-AndRun "Target Status (Local)" $LDM_CMD "target status local"

    Start-Check "Testing Target CRUD Cycle"
    Log-AndRun "Target Add (Mock Node)" $LDM_CMD "target add $TARGET_TEST_NODE --host 127.0.0.1"
    $targetLsRes = & $LDM_CMD target ls 2>&1
    if ($targetLsRes -cmatch $TARGET_TEST_NODE) {
        Write-Verdict "[SUCCESS] Target registration verified."
    } else {
        Write-Host "[ERROR] ERROR: Target $TARGET_TEST_NODE not found in registry." -ForegroundColor Red
        exit 1
    }
    Log-AndRun "Target Remove (Mock Node)" $LDM_CMD "target rm $TARGET_TEST_NODE"

    Start-Check "Testing Loopback Subnet Target Registration & Local Context Resolution"
    $loopbackNode = "loopback-node-${TEST_PORT}"
    Log-AndRun "Target Add (127.0.0.2 Loopback)" $LDM_CMD "target add $loopbackNode --host 127.0.0.2"
    $loopbackLsRes = & $LDM_CMD target ls 2>&1
    if ($loopbackLsRes -cmatch $loopbackNode) {
        Write-Verdict "[SUCCESS] Loopback target registration verified."
    } else {
        Write-Host "[ERROR] ERROR: Target $loopbackNode not found in registry." -ForegroundColor Red
        exit 1
    }
    Log-AndRun "Target Status (Loopback Node)" $LDM_CMD "target status $loopbackNode"
    Log-AndRun "Target Remove (Loopback Node)" $LDM_CMD "target rm $loopbackNode"

    # --- LDM-#1383: E2E cover for the v2.18.0 remote-node / port-conflict UX
    #
    # #1341, #1345 and #1350 shipped with unit tests only, each deferred on the
    # same principle: an assertion must depend on nothing the script cannot
    # control. That principle stands. What #1383 got wrong was assuming the
    # only way to satisfy it was a real remote node and a real timing race.
    # All three have a deterministic lever that touches no network.
    #
    # #1345 was the last holdout (#1398). It was thought to need a real failing
    # connection whose duration the script does not own -- but "connection
    # refused" on a port *this script picks and leaves closed* is refused on
    # every machine, instantly. See the third check below.
    #
    # Kept in step with the bash twin (scripts/verify_e2e_refactor.sh) --
    # cross-platform script parity is a hard rule, see
    # .agents/skills/testing-and-ci/SKILL.md.

    Start-Check "Verifying Remote Compute Node Announcement (LDM-#1341)"
    #
    # No remote node is needed. announce_remote_targets() (ldm_core/utils.py)
    # decides remoteness via DockerService.get_docker_cmd_prefix(), which
    # consults only the LDM target registry -- name != "local" AND host outside
    # 127.0.0.0/8 -- and never checks that the Docker context actually exists.
    #
    # So: register a target on TEST-NET-1 (RFC 5737, permanently unroutable),
    # delete the Docker context that `target add` created, and point a project
    # at it. The project is classified remote and therefore announced, while
    # `docker --context` fails instantly with "context not found" rather than
    # opening an SSH connection. Measured end to end at 0s.
    #
    # Observed to fail against the unfixed code before being committed: at
    # cfcde7c9^ (the commit before #1341) announce_remote_targets does not
    # exist and `ldm list` prints no such line, so this check is not vacuous.
    $announceDir = Join-Path $LDM_WORKSPACE $ANNOUNCE_TEST_PROJ
    New-Item -ItemType Directory -Path (Join-Path $announceDir "files") -Force | Out-Null
    $announceMeta = '{"tag": "2026.q1.7-lts", "container_name": "' + $ANNOUNCE_TEST_PROJ + '", "port": 8099, "db_type": "postgresql", "target": "' + $ANNOUNCE_TEST_NODE + '"}'
    Set-Content -Path (Join-Path $announceDir "meta") -Value $announceMeta -Encoding ASCII

    Log-AndRun "Target Add (TEST-NET-1 Remote Node)" $LDM_CMD "-y target add $ANNOUNCE_TEST_NODE --host 192.0.2.10"
    # Plain rm first, then -f, which removes a context even while it is in
    # use. Docker's own message is kept: a refusal here used to say nothing
    # about why.
    $oldEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $ctxRmOut = (& docker context rm $ANNOUNCE_TEST_NODE 2>&1 | ForEach-Object { "$_" }) -join " "
        if ($LASTEXITCODE -ne 0) {
            $ctxRmOut = (& docker context rm -f $ANNOUNCE_TEST_NODE 2>&1 | ForEach-Object { "$_" }) -join " "
        }
        $ctxCurrent = (& docker context show 2>&1 | ForEach-Object { "$_" }) -join " "
    } finally {
        $ErrorActionPreference = $oldEAP
    }

    # Refuse to continue rather than hang: with the context still present, the
    # `ldm list` below would dial 192.0.2.10 over SSH and block.
    $ctxNames = & docker context ls --format '{{.Name}}' 2>$null
    if (($ctxNames -join "`n") -split "`n" -contains $ANNOUNCE_TEST_NODE) {
        Remove-Ldm1383Artifacts
        throw "Could not remove Docker context '$ANNOUNCE_TEST_NODE'; refusing to continue because 'ldm list' would block on an SSH connect to 192.0.2.10.`n   docker context rm said: $ctxRmOut`n   Current context: $ctxCurrent"
    }

    $announceOut = (& $LDM_CMD list 2>&1) -join "`n"
    Write-Host $announceOut
    $announceOut | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8
    if (($announceOut -cmatch "a remote compute node") -and ($announceOut -cmatch "$ANNOUNCE_TEST_PROJ -> $ANNOUNCE_TEST_NODE")) {
        Write-Verdict "[SUCCESS] Remote compute node announced up front, naming project -> node (LDM-#1341)."
    } else {
        Remove-Ldm1383Artifacts
        throw "'ldm list' did not announce the remote node before resolving it; expected a line naming '$ANNOUNCE_TEST_PROJ -> $ANNOUNCE_TEST_NODE'."
    }

    # LDM-#1093: --json is a machine-readable contract, so the announcement is
    # deliberately suppressed there. Asserted because a future edit that moves
    # the announcement earlier would silently corrupt every --json consumer.
    $announceJsonOut = (& $LDM_CMD list --json 2>&1) -join "`n"
    if ($announceJsonOut -cmatch "a remote compute node") {
        Remove-Ldm1383Artifacts
        throw "The remote-node announcement leaked into 'ldm list --json'."
    }
    Write-Verdict "[SUCCESS] Announcement correctly suppressed under --json (LDM-#1093)."

    # --- LDM-#1398 / #1345: an unreachable node gets a diagnosis, not a raw blob
    #
    # #1383 deferred this on "needs a real remote node", and #1398 kept it
    # tracked because every honest trigger had a duration the script does not
    # own: a TEST-NET-1 SSH timeout is set by the host network stack, a
    # `.invalid` hostname depends on the resolver, and "connection refused" was
    # thought to need a host with no sshd.
    #
    # That last assumption was the way in. Refused-on-port-22 depends on whether
    # the machine runs sshd -- but a port *this script picks and leaves closed*
    # is refused on every machine, instantly, with no network dependency.
    #
    # The context must EXIST and point somewhere closed. That is the difference
    # from the #1341 check above, which deletes the context so `docker --context`
    # fails with "context not found" before any SSH is attempted. Here SSH is
    # genuinely attempted and genuinely refused, which is the only way to
    # exercise diagnose_remote_context_failure -- the thing under test IS the
    # failure. A compose file must be present, or `compose stop` exits on "no
    # configuration file provided" before it ever dials.
    #
    # Observed to fail against the unfixed code before being committed: at
    # cfcde7c9^ diagnose_remote_context_failure does not exist and this path
    # printed "Command failed (Exit 1)" plus the whole HTTP/SSH blob.
    # LDM-#1444: this check needs an ssh client, and some images ship none.
    #
    # The point is that SSH is genuinely attempted and genuinely refused -- the
    # only way to exercise diagnose_remote_context_failure, since the thing under
    # test IS the failure. With no ssh on PATH, Docker's connection helper fails
    # to *invoke* it rather than failing to connect, so neither the phrase table
    # nor the "connect to host <h> port <p>" regex matches and LDM falls back to
    # its generic message -- correct behaviour that the assertion reads as a
    # regression.
    #
    # Observed on Alpine 3.24.1 against v2.18.0-pre.11. An ssh client is a
    # dependency this script does not control, which is the LDM-#1383 principle
    # this check violated.
    $sshAvailable = [bool](Get-Command ssh -ErrorAction SilentlyContinue)
    if (-not $sshAvailable) {
        Write-Verdict "[WARNING] Skipping the LDM-#1345 diagnosis check: no ssh client on PATH."
        Write-Verdict "          Docker's connection helper cannot attempt a connection without"
        Write-Verdict "          one, so the assertion would measure the wrong thing (LDM-#1444)."
    } else {
    Start-Check "Verifying Unreachable Node Diagnosis (LDM-#1345)"

    $sshFailPort = [int](& $VENV_PYTHON -c "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); print(s.getsockname()[1]); s.close()")

    $sshFailDir = Join-Path $LDM_WORKSPACE $SSHFAIL_TEST_PROJ
    New-Item -ItemType Directory -Path (Join-Path $sshFailDir "files") -Force | Out-Null
    $sshFailMeta = '{"tag": "2026.q1.7-lts", "container_name": "' + $SSHFAIL_TEST_PROJ + '", "port": 8098, "db_type": "postgresql", "target": "' + $SSHFAIL_TEST_NODE + '"}'
    Set-Content -Path (Join-Path $sshFailDir "meta") -Value $sshFailMeta -Encoding ASCII
    Set-Content -Path (Join-Path $sshFailDir "docker-compose.yml") -Encoding ASCII -Value @"
services:
  placeholder:
    image: alpine
    command: sleep 1
"@

    & $LDM_CMD -y target add $SSHFAIL_TEST_NODE --host 192.0.2.11 --user nobody *> $null
    & docker context rm -f $SSHFAIL_TEST_NODE *> $null
    & docker context create $SSHFAIL_TEST_NODE --docker "host=ssh://nobody@127.0.0.1:$sshFailPort" *> $null

    # Refuse to guess: if something is listening, the run below behaves
    # differently and the assertion measures nothing.
    & $VENV_PYTHON -c "import socket, sys; s = socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1', $sshFailPort)) == 0 else 1)" *> $null
    if ($LASTEXITCODE -eq 0) {
        Get-PortHolderDiagnostic -Port $sshFailPort
        throw "Port $sshFailPort was expected to be closed but something is listening; the LDM-#1345 check cannot run."
    }

    $sshFailOut = (& $LDM_CMD -y stop $sshFailDir 2>&1) -join "`n"
    Write-Host $sshFailOut
    $sshFailOut | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8

    if ($sshFailOut -notmatch "Cannot reach compute node '$SSHFAIL_TEST_NODE'") {
        throw "No diagnosis naming the unreachable node (LDM-#1345)."
    }
    if ($sshFailOut -notmatch "refused the connection") {
        throw "The diagnosis did not name the cause (LDM-#1345). A diagnosis that says only 'unreachable' is the blob it replaced."
    }
    if ($sshFailOut -match "docker\.example\.com") {
        throw "The raw HTTP/SSH blob leaked through (LDM-#1345). docker.example.com is a placeholder host that looks alarming and is not real; hiding it behind --verbose is what #1345 was for."
    }

    & docker context rm -f $SSHFAIL_TEST_NODE *> $null
    & $LDM_CMD -y target rm $SSHFAIL_TEST_NODE *> $null
    Remove-Item -Recurse -Force $sshFailDir -ErrorAction SilentlyContinue
    Write-Verdict "[SUCCESS] Unreachable node diagnosed by name and cause, with no raw blob (LDM-#1345)."
    }
    Remove-Ldm1383Artifacts

    Start-Check "Verifying Late Port Conflict Guidance (LDM-#1350)"
    #
    # The late check in ComposerStage fires when a port written into the
    # generated docker-compose.yml is taken by the time compose validation
    # runs. #1383 assumed reproducing it meant racing the seed download that
    # sits between the pre-flight check and this one. It does not: the
    # pre-flight only covers the Liferay port and custom_containers, so any
    # *other* compose-published port reaches the late check with no race.
    #
    # Kibana is the lever -- _build_kibana_service publishes a hardcoded 5601
    # and the pre-flight never looks at it. Enabling it via meta costs nothing:
    # the run dies at the port check, several stages before anything is
    # started, so no Kibana container is created and no image is pulled.
    #
    # Note this cannot be done with the Liferay port instead. Under -y the
    # pre-flight calls UI.die() on a taken port (handlers/base.py) and exits 1
    # long before ComposerStage -- observed. The obvious "bind 8080 and run"
    # approach asserts the wrong check.
    #
    # Observed to fail against the unfixed code: at d5749b38^ the same conflict
    # prints "Please stop the service currently using port 5601" and no tip.
    # The exit code was already 4 before #1350 (from #996), so the tip -- not
    # the exit code -- is what makes this check non-vacuous. Both are asserted.
    Invoke-Cleanup "docker" "rm -f $PORT_HOLDER"

    # LDM-#1428: this check must be the ONLY thing holding the port. If something
    # else already has it, our holder silently fails to start, the connect probe
    # below still succeeds against the foreign listener, and the assertion then
    # passes for entirely the wrong reason. Detect that up front and name it.
    & $VENV_PYTHON -c "import socket, sys; s = socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1', $KIBANA_HOST_PORT)) == 0 else 1)" *> $null
    if ($LASTEXITCODE -eq 0) {
        Get-PortHolderDiagnostic -Port $KIBANA_HOST_PORT
        Remove-Ldm1383Artifacts
        throw "Port $KIBANA_HOST_PORT is already in use before the LDM-#1350 check starts. This check must own the port; a foreign listener would make it pass for the wrong reason."
    }

    & docker run -d --name $PORT_HOLDER -p "${KIBANA_HOST_PORT}:80" alpine sleep 300 *> $null

    # `docker run -d` returns before the published port is necessarily
    # accepting connections, and LDM's check_port() treats a refused connect as
    # "free". Wait for the bind to actually be live rather than assuming it.
    $portHeld = $false
    foreach ($attempt in 1..30) {
        & $VENV_PYTHON -c "import socket, sys; s = socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1', $KIBANA_HOST_PORT)) == 0 else 1)" *> $null
        if ($LASTEXITCODE -eq 0) { $portHeld = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $portHeld) {
        # LDM-#1428: say what holds it, rather than leaving the operator to work
        # it out per-OS. Most often a leftover container from an interrupted run.
        Get-PortHolderDiagnostic -Port $KIBANA_HOST_PORT
        Remove-Ldm1383Artifacts
        throw "Could not occupy port $KIBANA_HOST_PORT, so the LDM-#1350 check cannot run. Refusing to skip silently: an assertion that quietly stops running is worse than a red one."
    }

    $conflictDir = Join-Path $LDM_WORKSPACE $PORTCONFLICT_PROJ
    New-Item -ItemType Directory -Path (Join-Path $conflictDir "files") -Force | Out-Null
    $conflictMeta = '{"tag": "2026.q1.7-lts", "container_name": "' + $PORTCONFLICT_PROJ + '", "port": 8097, "db_type": "postgresql", "search_kibana_enabled": "true"}'
    Set-Content -Path (Join-Path $conflictDir "meta") -Value $conflictMeta -Encoding ASCII

    $conflictOut = (& $LDM_CMD -y run $conflictDir --no-wait 2>&1) -join "`n"
    $conflictRc = $LASTEXITCODE
    Write-Host $conflictOut
    $conflictOut | Out-File -FilePath $RESULTS_FILE_TMP -Append -Encoding utf8

    if ($conflictRc -ne 4) {
        # LDM-#1428: exit 1 here means LDM did not detect the conflict and Docker
        # hit it instead. The question that decides whether that is an LDM bug or
        # a broken fixture is "was the port actually held?" -- so answer it, in
        # the report, at the moment of failure.
        Get-PortHolderDiagnostic -Port $KIBANA_HOST_PORT
        Remove-Ldm1383Artifacts
        throw "Late port conflict exited $conflictRc, expected 4 (Orchestration/Deployment Error)."
    }
    if ($conflictOut -notmatch "Port conflict detected: Port $KIBANA_HOST_PORT") {
        Remove-Ldm1383Artifacts
        throw "No port-conflict message naming port $KIBANA_HOST_PORT."
    }
    # LDM-#1397: kibana publishes a literal 5601 in the compose builder, so the
    # correct tip is NOT the next-free-port promise -- a re-run regenerates the
    # same literal and fails identically. Asserting the promise would re-enshrine
    # the bug #1397 fixed.
    if ($conflictOut -notmatch "has a fixed port") {
        Remove-Ldm1383Artifacts
        throw "The tip did not say the port is fixed (LDM-#1397). kibana's port is a literal in the compose builder, so a re-run cannot move it; promising one sends the user round a loop that cannot terminate."
    }
    if ($conflictOut -match "the pre-flight check will select port \d+ instead") {
        Remove-Ldm1383Artifacts
        throw "The tip promised a pre-flight re-select for a fixed-port service (LDM-#1397)."
    }
    Write-Verdict "[SUCCESS] Late port conflict exits 4 and gives honest advice for a fixed-port service (LDM-#1350/#1397)."
    Remove-Ldm1383Artifacts

    # LDM-#1345 (diagnose an SSH failure instead of dumping the connect blob)
    # is deliberately NOT asserted here; the deferral stays tracked in #1398,
    # the successor issue opened when #1383 was closed.
    #
    # Unlike the two checks above, its trigger cannot be faked: the diagnosis
    # is produced from real `ssh`/`docker context` stderr, so provoking it
    # means actually attempting and failing a connection. Every honest trigger
    # has a duration this script does not own -- a TEST-NET-1 address fails via
    # a connect timeout set by the host network stack, a `.invalid` hostname
    # depends on the resolver, and "connection refused" depends on whether the
    # machine happens to run sshd. An assertion whose runtime is decided by the
    # network is the flaky release-gate check #1383 exists to avoid.
    #
    # It is covered by TestRemoteContextFailureDiagnosis in
    # ldm_core/tests/test_utils.py, which drives the real diagnosis function
    # with captured stderr from a genuine failure, plus an integration test
    # over the real CommandRunner path that was confirmed to fail against the
    # unfixed wiring.

    $remoteHost = $env:LDM_TEST_REMOTE_HOST
    if (-not $remoteHost) { $remoteHost = $env:LDM_REMOTE_TARGET }
    if ($remoteHost) {
        Start-Check "Probing Remote Compute Target ($remoteHost)"
        $remoteNodeName = "remote-${TARGET_TEST_NODE}"
        Log-AndRun "Target Add (Remote Host)" $LDM_CMD "target add $remoteNodeName --host $remoteHost"
        $remoteStatusOut = & $LDM_CMD target status $remoteNodeName 2>&1
        Write-Host ($remoteStatusOut -join "`n")
        if ($remoteStatusOut -cmatch "ONLINE") {
            Write-Verdict "[SUCCESS] Remote Target Probe verified (ONLINE)."
        } else {
            Write-Host "[WARNING] Remote Target Probe returned OFFLINE or unreachable for $remoteHost."
        }
        & $LDM_CMD target rm $remoteNodeName > $null 2>&1
    }

    Start-Check "Verifying Nightly and Master Build Flags"
    $nightlyProj = "nightly-test-$TEST_PORT"
    & $LDM_CMD -y run $nightlyProj --nightly --port 8098 --no-wait --no-up > $null 2>&1
    $metaContent = Get-Content (Join-Path $nightlyProj "meta") -Raw 2>$null
    if ($metaContent -cmatch "nightly") {
        Write-Verdict "[SUCCESS] --nightly flag resolution verified."
    } else {
        Write-Host "[ERROR] --nightly flag resolution failed." -ForegroundColor Red
        exit 1
    }
    & $LDM_CMD -y rm $nightlyProj --delete > $null 2>&1
    Remove-Item -Recurse -Force $nightlyProj -ErrorAction SilentlyContinue

    $masterProj = "master-test-$TEST_PORT"
    & $LDM_CMD -y run $masterProj --master --port 8097 --no-wait --no-up > $null 2>&1
    $masterMetaContent = Get-Content (Join-Path $masterProj "meta") -Raw 2>$null
    if ($masterMetaContent -cmatch "nightly") {
        Write-Verdict "[SUCCESS] --master flag alias verified."
    } else {
        Write-Host "[ERROR] --master flag alias failed." -ForegroundColor Red
        exit 1
    }
    & $LDM_CMD -y rm $masterProj --delete > $null 2>&1
    Remove-Item -Recurse -Force $masterProj -ErrorAction SilentlyContinue
    } # LDM-#1975 end section: guardrails

    # 3. Project Run
    # LDM-#1302: a leftover project from a previous run sends 'ldm run' down the
    # 'already exists -> reconfigure' path instead of a fresh provision. That
    # path reaches verify_runtime_environment()'s 'docker run ... alpine' mount
    # probe, which has no timeout, so a stalled pull or wedged mount hangs
    # indefinitely with nothing printed. A fresh CI runner never hits this, so
    # the reconfigure path is effectively untested. The suite already deletes
    # this project on exit, so removing it on entry is consistent.
    $existing = & $LDM_CMD list 2>$null | Select-String -SimpleMatch "ldm-smoke-test"
    if ($existing) {
        Write-Host "[WARNING] Test project 'ldm-smoke-test' already exists (leftover from a failed run)."
        Write-Host "          Removing it so this run provisions cleanly rather than reconfiguring."
        Invoke-Cleanup $LDM_CMD "-y rm ldm-smoke-test --delete"
        $stillThere = & $LDM_CMD list 2>$null | Select-String -SimpleMatch "ldm-smoke-test"
        if ($stillThere) {
            throw ("Could not remove pre-existing project 'ldm-smoke-test'. " +
                   "Refusing to continue: reconfiguring a stale project is the path that hangs. " +
                   "Remove it manually with: ldm -y rm ldm-smoke-test --delete")
        }
        Write-Verdict "[SUCCESS] Pre-existing test project removed."
    }

    Write-Host "[INFO]  Provisioning standalone test project..."
    $projectDir = Join-Path $LDM_WORKSPACE "ldm-smoke-test"
    if (-not (Test-Path $projectDir)) { New-Item -ItemType Directory -Path $projectDir -Force | Out-Null }
    New-Item -ItemType Directory -Path (Join-Path $projectDir "files") -Force | Out-Null
    Set-Location $projectDir
    # No BOM (LDM-#2287): on Windows PowerShell 5.1 `Out-File -Encoding utf8`
    # writes one, LDM read the BOM'd meta as no metadata at all, and the
    # project ran nameless -- caught by the LDM-#2243 volume-label check.
    [System.IO.File]::WriteAllText((Join-Path (Get-Location) "meta"), '{"tag": "2026.q1.7-lts", "container_name": "ldm-smoke-test", "port": ' + $TEST_PORT + ', "db_type": "postgresql"}', (New-Object System.Text.UTF8Encoding $false))

    Set-ProgressPhase 32 "Booting the test project"
    Log-AndRun "Running LDM Project" $LDM_CMD "-y run . --no-wait"

    # Wait for Health
    Log-AndRun "Waiting for Liferay health" $LDM_CMD "-y wait . --timeout 600"

    # LDM-#2243: every named volume this project owns must carry its ownership
    # labels.
    #
    # Docker applies volume labels at CREATION and at no other time. Declaring
    # them in compose for a volume that already exists is inert -- measured:
    # 'docker volume inspect' still reports map[]. A volume created without
    # them never acquires them, is invisible to 'ldm prune' forever, and the
    # defect is permanent rather than merely untidy.
    #
    # Nothing in this suite had ever inspected a volume. The defect reached a
    # maintainer's Docker Desktop volume list (ldmnodedel-data, Labels: null)
    # rather than any check here, because snapshot/volumes.py created volumes
    # by a second route that never passed through the composer.
    #
    # The volumes are DISCOVERED rather than named: their names come from
    # sanitize_id(host_side) of each compose mount, so a hardcoded
    # '<project>-data' would silently find nothing, and a check asserting over
    # an empty set is the very failure this gate exists to catch.
    #
    # Comparisons are -cne and Ordinal (case-SENSITIVE). -ne would accept
    # 'Data' and let this half disagree with the shell half on identical
    # correct output.
    Write-Host ">> Verifying volume ownership labels (LDM-#2243)..."
    $volLabelsOk = $true
    $volLabelsSeen = 0
    $volNames = @(& docker volume ls --quiet --filter "name=^$PROJECT_NAME-" 2>$null | Where-Object { $_ })
    foreach ($vol in $volNames) {
        $volLabelsSeen++

        # Mirrors volume_role() in ldm_core/utils.py: -data before any broader
        # match, so '<project>-db-db-data' is classified data, not unknown.
        if ($vol.EndsWith("-data", [System.StringComparison]::Ordinal)) { $volExpectedRole = "data" }
        elseif ($vol.EndsWith("-state", [System.StringComparison]::Ordinal)) { $volExpectedRole = "state" }
        else { $volExpectedRole = "unknown" }

        # One JSON read, no embedded double quotes. Windows PowerShell 5.1
        # strips `"` from arguments it passes to a native program, so
        # `--format '{{index .Labels "com.liferay.ldm.project"}}'` reached
        # docker as an invalid template, the error went to 2>$null, and all
        # three labels read as empty -- a failure on volumes that were in fact
        # correctly labelled. pwsh 7.3+ passes the quotes, so it passed there.
        $volLabels = (& docker volume inspect $vol --format '{{json .Labels}}' 2>$null | Out-String) | ConvertFrom-Json
        $volOwner = [string]$volLabels.'com.liferay.ldm.project'
        $volManaged = [string]$volLabels.'com.liferay.ldm.managed'
        $volRole = [string]$volLabels.'com.liferay.ldm.role'

        if ($volOwner -cne $PROJECT_NAME) {
            Write-Verdict "[ERROR] volume '$vol' does not name '$PROJECT_NAME' as its owner (LDM-#2243)."
            Write-Verdict "     com.liferay.ldm.project = '$volOwner'"
            $volLabelsOk = $false
        }
        if ($volManaged -cne "true") {
            Write-Verdict "[ERROR] volume '$vol' is not marked LDM-managed (LDM-#2243)."
            Write-Verdict "     com.liferay.ldm.managed = '$volManaged'"
            $volLabelsOk = $false
        }
        if ($volRole -cne $volExpectedRole) {
            Write-Verdict "[ERROR] volume '$vol' is classified '$volRole', expected '$volExpectedRole' (LDM-#2243)."
            Write-Verdict "     'unknown' is the safe default, so ldm prune would reclaim nothing."
            $volLabelsOk = $false
        }
    }
    if ($volLabelsSeen -eq 0) {
        Write-Verdict "[SKIPPED] (not run) no named volumes found for '$PROJECT_NAME', so labels were NOT evaluated. This is not a pass."
    }
    elseif ($volLabelsOk) {
        Write-Verdict "[SUCCESS] All $volLabelsSeen named volume(s) carry ownership labels naming '$PROJECT_NAME' with the right role (LDM-#2243)."
    }
    else {
        exit 1
    }

    # LDM-#1975 section: boundary (1 of 2) -- what the portal actually wrote,
    # and whether a client extension can read it.
    if (Test-SectionEnabled "boundary") {
    # LDM-#1944: the running portal's umask, read from the container's own
    # /proc.
    #
    # Liferay runs under Tomcat, and 'catalina.sh' sets UMASK="0027" unless
    # the variable is already set:
    #
    #     if [ -z "$UMASK" ]; then
    #         UMASK="0027"
    #     fi
    #     umask $UMASK
    #
    # 0027 is 750 on directories and 640 on files, so every config tree
    # Liferay publishes under 'routes/' was readable only by uid 1000 -- and a
    # client extension runs as whatever uid its own image declares, so it was
    # refused with 'Permission denied' on the tree holding its OAuth2
    # credentials.
    #
    # Asserted against the LIVE process rather than against the compose file.
    # A compose-level check proves LDM emitted a variable; it cannot prove
    # Tomcat honoured it, and the '[ -z "$UMASK" ]' guard is the only reason
    # it does.
    #
    # '/proc/<pid>/status' is read INSIDE the container, so this is valid on a
    # Windows host too -- it reports the Linux process's umask, not anything
    # about the host filesystem. The resulting FILE modes cannot be checked
    # here: Docker Desktop presents bind-mounted files as the host user
    # regardless of mode (LDM-#1946).
    #
    # Parity with the LDM-#1944 block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying the portal runs with a readable umask (LDM-#1944)..."
    $umaskProbe = @'
for p in /proc/[0-9]*; do
    if grep -qa catalina "$p/cmdline" 2>/dev/null; then
        grep -i "^Umask" "$p/status" 2>/dev/null && exit 0
    fi
done
exit 1
'@
    $umaskRaw = (& docker exec ldm-smoke-test sh -c $umaskProbe 2>$null) -join "`n"
    $umaskVal = ($umaskRaw -replace '(?i)^\s*umask:\s*', '').Trim()
    if ([string]::IsNullOrWhiteSpace($umaskVal)) {
        throw "Could not read the portal process umask from /proc (LDM-#1944). No process matching 'catalina' was found in container 'ldm-smoke-test'. This assertion must not be skipped silently -- it is the only check that proves Tomcat honoured the UMASK variable rather than defaulting to 0027."
    }
    # The resulting file mode, not the literal value: any umask that leaves
    # OTHER unable to read reproduces LDM-#1944, so the assertion is on the
    # outcome rather than on the one value we happen to set.
    #
    # Other-read specifically, NOT group-read. A client extension runs as
    # whatever uid its own image declares and is not in Liferay's group, so
    # group-read buys it nothing -- umask 0027 gives 640, which HAS group-read
    # and is exactly the bug. A check for 0o44 would pass against it.
    $umaskFileMode = [Convert]::ToInt32('666', 8) -band (-bnot [Convert]::ToInt32($umaskVal, 8))
    if (($umaskFileMode -band [Convert]::ToInt32('4', 8)) -eq 0) {
        throw ("The portal runs with umask ${umaskVal}, so files it creates are mode " + [Convert]::ToString($umaskFileMode, 8) + " -- unreadable to any uid but its own (LDM-#1944). A client extension runs as whatever uid its own image declares, so it cannot read routes/default/<ext-id> and never receives its OAuth2 credentials. catalina.sh defaults UMASK to 0027; LDM must override it.")
    }
    Write-Verdict "[SUCCESS] The portal runs with umask ${umaskVal}, so the config trees it publishes are readable by a client extension (LDM-#1944)."

    } # LDM-#1975 end section: boundary (1 of 2)

    # LDM-#1975 section: project -- the remaining assertions against the booted
    # portal. Real checks, but none of them observes a mount or a generated
    # compose file, which is what a boundary slice exists to watch.
    if (Test-SectionEnabled "project") {
    # LDM-#1509: the project above was seeded -- provisioned without --no-seed,
    # and the run reports "Project bootstrapped from seed". Assert LDM still
    # SAYS so afterwards.
    #
    # It did not. The seeding stage rebound project_meta locally, the pipeline
    # context kept the pre-seed dict, and three later write_meta calls dropped
    # `seeded` and `seed_version` again -- so `ldm doctor` reported a genuinely
    # seeded project as "Vanilla (Not Seeded)" while the same run had printed
    # "saved you 14m 0s". The disk write was always correct and was overwritten
    # afterwards, which is why nothing noticed.
    #
    # Costs one command: the project is already booted here.
    # This assertion could never pass here, and failed every run from
    # v2.20.0-pre.1 onward. The project above is created by hand-writing `meta`,
    # so `ldm run` reconfigures an existing project and is_new_project is False.
    # pipelines/run.py gates seeding on exactly that, so nothing ever seeds and
    # doctor correctly reports "Vanilla (Not Seeded)".
    #
    # Pre-writing "seeded": "true" into the meta would make it green while
    # proving nothing: the pipeline reads meta BEFORE seeding, so a flag already
    # present survives without exercising the rebind that broke.
    #
    # LDM-#1516 answer: config-only here, deliberately. The regression is caught
    # by ldm_core/tests/test_seeded_flag_survives_behaviour.py, which runs
    # EnvironmentSetupStage against a real temp project and writes the context
    # back as the later stages do.
    #
    # LDM-#2610 (item 6) re-examined this on 2026-12-07 and kept it: this note
    # is the recorded decision. An opt-in seed check was considered and
    # dropped -- a check no verification run enables proves nothing. Parity
    # with the bash half.
    Write-Host "[INFO] Seeded-flag survival (LDM-#1509) is covered by test_seeded_flag_survives_behaviour.py --"
    Write-Host "       it cannot be exercised here without a real first-boot seed download."

    # Hot Deploy
    Set-ProgressPhase 39 "Deploy, snapshot and restore"
    Write-Host ">> Deploying Test OSGi Bundle..."
    New-Item -ItemType Directory -Path "delayed-deploy" -Force | Out-Null
    $zipScript = @"
import zipfile
zf = zipfile.ZipFile('delayed-deploy/test-bundle.jar', 'w')
zf.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nBundle-ManifestVersion: 2\nBundle-Name: Test Bundle\nBundle-SymbolicName: com.liferay.test.bundle\nBundle-Version: 1.0.0\n')
zf.close()
"@
    Set-Content -Path "delayed-deploy/build_bundle.py" -Value $zipScript
    & $VENV_PYTHON "delayed-deploy/build_bundle.py"

    # Secondary permission fix for Linux/WSL2 host side access (via Docker)
    & docker run --rm -v "$(Get-Location):/workspace" alpine chmod -R 777 /workspace/deploy /workspace/logs 2>$null

    Log-AndRun "Deploying artifact" $LDM_CMD "-y deploy . delayed-deploy/test-bundle.jar"
    Write-Host ">> Waiting for auto-deploy processing (up to 10m)..."

    $hotDeploySuccess = $false
    for ($i=0; $i -lt 60; $i++) {
        if ((docker logs ldm-smoke-test --tail 200 2>&1) -cmatch "STARTED com.liferay.test.bundle") {
            Write-Verdict "[SUCCESS] Hot Deploy verified."
            $hotDeploySuccess = $true
            break
        }
        Write-Host -NoNewline "."
        Start-Sleep 10
    }
    if (-not $hotDeploySuccess) {
        Write-Host "`n[ERROR] ERROR: Hot Deploy failed. Test Bundle did not start." -ForegroundColor Red
        docker logs ldm-smoke-test --tail 100
        exit 1
    }
    Write-Host ""

    # Integrity
    # LDM-#1430: the snapshot is the disk-hungry phase -- a database dump plus a
    # tar of every payload directory, on top of two large images and a running
    # stack. This is where the OrbStack run died with ENOSPC after passing the
    # up-front check. Failing at a named check beats failing inside tar; 5 GB is
    # the headroom the snapshot itself needs, not the run total.
    if (-not (Test-DockerDiskSpace -NeedGb 5 -Label "for the snapshot")) {
        Write-Verdict "[ERROR] Refusing to start the snapshot without room to finish it."
        Write-Verdict "        Continuing would fail inside tar, and a snapshot that cannot"
        Write-Verdict "        write its payload is not a snapshot (see LDM-#1429)."
        throw "Insufficient Docker disk space for the snapshot phase."
    }

    # LDM-#1786 / LDM-#1773: seed a search property LDM never emits, plus a
    # non-search canary, so the restore below can be asserted to strip the one
    # and keep the other. Written BEFORE the snapshot so both travel inside it.
    #
    # 'sidecarDebug' rather than 'operationMode', deliberately. cmd_restore
    # calls cmd_run(..., no_up=True) after the strip, which runs
    # _resolve_properties_cascade, and in SIDECAR mode LDM legitimately
    # regenerates operationMode and the sidecar ports. Asserting on those would
    # pass or fail according to the mode this project happens to resolve to,
    # which is not the property under test. 'sidecarDebug' shares the stripped
    # prefix and is never regenerated, so the assertion holds in either mode.
    #
    # Parity with verify_e2e_refactor.sh.
    $searchStripKey = "module.framework.properties.com.liferay.portal.search.elasticsearch7.configuration.ElasticsearchConfiguration.sidecarDebug"
    $searchStripCanary = "ldm.e2e.search.canary"
    Add-Content -Path "files/portal-ext.properties" -Value "$searchStripKey=true"
    Add-Content -Path "files/portal-ext.properties" -Value "$searchStripCanary=kept"

    Log-AndRun "Creating Snapshot" $LDM_CMD "-y snapshot --name Binary-Verify"
    # LDM-#2667: a snapshot of a running project stops Liferay, so its OSGi
    # state is not copied while Equinox is writing it, and must start it again.
    # Parity with verify_e2e_refactor.sh.
    $liferayRunning = ((& docker inspect --format '{{.State.Running}}' $PROJECT_NAME 2>$null) | Out-String).Trim()
    if ($liferayRunning -ceq "true") {
        Write-Verdict "[SUCCESS] Liferay is running again after the snapshot."
    } else {
        throw "The snapshot left Liferay stopped (LDM-#2667)."
    }
    $latestSnapshotDir = (Get-ChildItem snapshots | Sort LastWriteTime -Desc | Select -First 1).FullName
    $shaFile = Join-Path $latestSnapshotDir "files.tar.gz.sha256"
    "CORRUPTED" | Out-File $shaFile -Encoding utf8
    if ((& $LDM_CMD -y restore --latest 2>&1) -cmatch "Integrity check failed") { 
        Write-Verdict "[SUCCESS] Integrity check verified."
    } else { 
        throw "Integrity block failed" 
    }
    Log-AndRun "Bypassing Integrity" $LDM_CMD "-y restore --latest --no-verify"

    # LDM-#1786: the restored portal-ext lands in BOTH ends of the cascade --
    # layer 5 where it sits, and a copy at
    # .liferay-docker/ldmp-portal-ext.properties as layer 2. Stripping only the
    # layer-2 copy achieves nothing, because the key then stops matching the
    # baseline and is promoted to a layer-5 customisation, which outranks every
    # other layer. That was the first draft's bug, so BOTH files are asserted.
    #
    # The canary half is not decoration: a strip broad enough to take the
    # publisher's own properties with it would be a worse regression than the
    # one being fixed, and nothing else in this suite would notice.
    #
    # Parity with verify_e2e_refactor.sh.
    Write-Host ">> Verifying restored search settings are stripped (LDM-#1773/#1786)..."
    $searchStripL5 = "files/portal-ext.properties"
    $searchStripL2 = ".liferay-docker/ldmp-portal-ext.properties"
    $searchStripFailed = $false

    if (-not (Test-Path $searchStripL2)) {
        Write-Verdict "[ERROR] ERROR: the restore wrote no $searchStripL2."
        Write-Verdict "        Layer 2 of the properties cascade is missing, so nothing was stripped."
        $searchStripFailed = $true
    }

    foreach ($pe in @($searchStripL5, $searchStripL2)) {
        if (-not (Test-Path $pe)) { continue }
        $peText = Get-Content -Raw $pe
        if ($peText -match [regex]::Escape($searchStripKey)) {
            Write-Verdict "[ERROR] ERROR: $pe still carries the restored search setting."
            Write-Verdict "        A package built on a --sidecar machine would therefore start an"
            Write-Verdict "        embedded Elasticsearch alongside the shared one (LDM-#1773)."
            $searchStripFailed = $true
        }
        if (-not ($peText -cmatch [regex]::Escape($searchStripCanary))) {
            Write-Verdict "[ERROR] ERROR: $pe lost the non-search canary '$searchStripCanary'."
            Write-Verdict "        The strip is too broad -- it is discarding the publisher's own"
            Write-Verdict "        properties, not just the search settings LDM owns."
            $searchStripFailed = $true
        }
    }

    if ($searchStripFailed) {
        throw "Restored search settings were not stripped correctly (LDM-#1773/#1786)."
    }
    Write-Verdict "[SUCCESS] Restored search settings stripped from both cascade layers; publisher properties kept."

    # LDM-#2009: parity with verify_e2e_refactor.sh's "Share Refuses a
    # Stopped Project" section. A tunnel to a project that is not running used
    # to be started in full and then fail in the gateway's vocabulary, after a
    # domain had been resolved, a binary ensured, a token fetched and a
    # subdomain leased. The refusal is now local and arrives before any of
    # that -- which is what makes it assertable here with no client, no token
    # and no network.
    #
    # -cmatch throughout, not -match: PowerShell's -match is
    # case-INSENSITIVE, so the two halves would otherwise disagree about
    # identical correct output.
    Write-Host ">> Verifying Share Refuses a Stopped Project..."
    $shareStoppedDir = Join-Path $env:LDM_WORKSPACE "share-stopped-$TEST_PORT"
    $shareStoppedHome = Join-Path $shareStoppedDir "home"
    $shareStoppedProj = Join-Path $shareStoppedDir "share-stopped"
    Remove-Item -Recurse -Force $shareStoppedDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $shareStoppedHome -Force | Out-Null
    New-Item -ItemType Directory -Path $shareStoppedProj -Force | Out-Null
    # A container name that cannot collide with anything on the runner, so
    # "unknown" means "does not exist" rather than "someone else's".
    $shareStoppedMeta = '{"container_name": "share-stopped-never-started-' + $TEST_PORT + '", "project_name": "share-stopped", "host_name": "localhost", "port": 8080, "db_type": "postgresql"}'
    Set-Content -Path (Join-Path $shareStoppedProj "meta") -Value $shareStoppedMeta -Encoding ASCII
    Set-Content -Path (Join-Path $shareStoppedProj ".liferay-docker") -Value "" -Encoding ASCII

    $shareStoppedFailed = $false
    $shareStoppedOriginalHome = $env:LDM_HOME
    $shareStoppedOriginalLocation = Get-Location
    try {
        $env:LDM_HOME = $shareStoppedHome
        Set-Location $shareStoppedProj
        $shareStoppedOut = & $LDM_CMD share start -y --no-color --subdomain e2e-stopped --domain lfr-demo.se 2>&1 | ConvertTo-LdmText
        $shareStoppedCode = $LASTEXITCODE
    } finally {
        Set-Location $shareStoppedOriginalLocation
        $env:LDM_HOME = $shareStoppedOriginalHome
    }

    if ($shareStoppedCode -ne 3) {
        Write-Verdict "[ERROR] ERROR: 'share start' against a stopped project exited $shareStoppedCode, expected 3 (infrastructure)."
        Write-Verdict "        Output was: $shareStoppedOut"
        $shareStoppedFailed = $true
    }
    if (-not ($shareStoppedOut -cmatch "is not running")) {
        Write-Verdict "[ERROR] ERROR: 'share start' against a stopped project did not say the project is not running."
        Write-Verdict "        Output was: $shareStoppedOut"
        $shareStoppedFailed = $true
    }
    if (-not ($shareStoppedOut -cmatch "ldm start share-stopped")) {
        Write-Verdict "[ERROR] ERROR: the refusal did not name the command that fixes it."
        Write-Verdict "        Output was: $shareStoppedOut"
        $shareStoppedFailed = $true
    }
    # Both markers below appear only once a tunnel has actually been started.
    # Matched instead of the obvious "Downstream Offline", because the
    # refusal's own wording quotes that phrase to explain what it pre-empts --
    # the first version of this check matched LDM's explanation of the symptom
    # and failed against correct output.
    if ($shareStoppedOut -cmatch "Tunnel healthcheck failed|Starting lfr-tunnel in the background") {
        Write-Verdict "[ERROR] ERROR: the refusal came after the tunnel was started instead of before it."
        Write-Verdict "        Output was: $shareStoppedOut"
        $shareStoppedFailed = $true
    }

    if ($shareStoppedFailed) {
        throw "Share did not refuse a stopped project (LDM-#2009)."
    }
    Write-Verdict "[SUCCESS] Share refuses a stopped project locally, before any client, token or gateway work."

    # LDM-#2191: '--domain default' must displace a stored custom domain.
    #
    # share_domain is sticky -- it lives in the project's meta AND in ~/.ldmrc
    # -- so 'share start --subdomain X' silently reused a custom domain pinned
    # at some point in the past. '--domain' could name a DIFFERENT domain but
    # had no way to name the standard one.
    #
    # --dry-run is a safety interlock, not a convenience. resolve_share_config
    # runs BEFORE the dry-run short-circuit, so the resolved domain is still
    # announced, but no client, token or tunnel can be reached. Without it a
    # mis-detected fixture makes 'share start' fall through and raise a REAL
    # tunnel -- observed while developing this check.
    #
    # The sentinel is asserted POSITIVELY, on the gateway actually chosen. A
    # bare "does not contain dev.example.com" passes against the unfixed code
    # too, because an unrecognised sentinel is taken as a literal vanity
    # domain and resolves 'e2e-def.default'. Measured: the negative-only form
    # survived a neuter probe against share.py from 10bc5a65~1, i.e. it was a
    # check that could not fail.
    #
    # The CONTROL run is load-bearing for the same reason: without it a
    # fixture whose meta were ignored would satisfy the rest vacuously.
    #
    # Parity with the LDM-#2191 block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying '--domain default' displaces a stored custom domain (LDM-#2191)..."
    $shareDomDir = Join-Path $env:LDM_WORKSPACE "share-domain-$TEST_PORT"
    $shareDomHome = Join-Path $shareDomDir "home"
    $shareDomProj = Join-Path $shareDomDir "share-dom"
    Remove-Item -Recurse -Force $shareDomDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $shareDomHome -Force | Out-Null
    New-Item -ItemType Directory -Path $shareDomProj -Force | Out-Null
    $shareDomMeta = '{"container_name": "share-dom-never-started-' + $TEST_PORT + '", "project_name": "share-dom", "host_name": "localhost", "port": 8080, "db_type": "postgresql", "share_domain": "dev.example.com"}'
    Set-Content -Path (Join-Path $shareDomProj "meta") -Value $shareDomMeta -Encoding ASCII
    Set-Content -Path (Join-Path $shareDomProj ".liferay-docker") -Value "" -Encoding ASCII
    $shareDomFailed = $false
    $shareDomOriginalHome = $env:LDM_HOME
    $shareDomOriginalLocation = Get-Location
    try {
        $env:LDM_HOME = $shareDomHome
        Set-Location $shareDomProj
        $shareDomCtl = & $LDM_CMD share start -y --no-color --dry-run --subdomain e2e-ctl 2>&1 | ConvertTo-LdmText
        $shareDomDef = & $LDM_CMD share start -y --no-color --dry-run --subdomain e2e-def --domain default 2>&1 | ConvertTo-LdmText
    } finally {
        Set-Location $shareDomOriginalLocation
        $env:LDM_HOME = $shareDomOriginalHome
    }

    if (-not ($shareDomCtl -clike "*dev.example.com*")) {
        Write-Host "[ERROR] the control run did not use the stored custom domain, so the fixture proves nothing (LDM-#2191)." -ForegroundColor Red
        Write-Verdict $shareDomCtl
        $shareDomFailed = $true
    }
    if (-not ($shareDomDef -clike "*e2e-def.lfr-demo.online*")) {
        Write-Host "[ERROR] '--domain default' did not resolve to the standard gateway (LDM-#2191). An unfixed build treats 'default' as a vanity domain and resolves 'e2e-def.default' instead." -ForegroundColor Red
        Write-Verdict $shareDomDef
        $shareDomFailed = $true
    }
    if ($shareDomDef -clike "*dev.example.com*") {
        Write-Host "[ERROR] '--domain default' still used the stored custom domain 'dev.example.com' (LDM-#2191)." -ForegroundColor Red
        Write-Verdict $shareDomDef
        $shareDomFailed = $true
    }

    Remove-Item -Recurse -Force $shareDomDir -ErrorAction SilentlyContinue
    if ($shareDomFailed) { exit 1 }
    Write-Verdict "[SUCCESS] '--domain default' displaces a stored custom domain; without it the stored one is still used (LDM-#2191)."

    Set-ProgressPhase 48 "Share, config and output checks"
    Write-Host ">> Verifying Legacy Command Translation..."
    $legacyDoc = & $LDM_CMD doctor --help 2>&1
    $legacySetup = & $LDM_CMD infra-setup --help 2>&1
    # LDM-#2039: this asserted `-match "Usage"`, which could not fail.
    #
    # Two defects, found together. The capitalisation was wrong: argparse
    # emits a LOWERCASE "usage:" banner, and LDM's own "Usage: ldm <command>
    # [options]" lives on a different code path than these two commands take
    # -- so searching the source for the string wrongly suggested the
    # capitalised form was safe.
    #
    # The worse one is that "usage" proves nothing. If the legacy translation
    # broke, argparse would still print a usage banner, with an "invalid
    # choice" error beside it, and the assertion would still pass. It could
    # not detect the failure it exists to catch.
    #
    # Assert the TRANSLATED target instead, which is the thing under test.
    # Measured:
    #   ldm doctor --help      -> usage: ldm system doctor [-h] ...
    #   ldm infra-setup --help -> usage: ldm infra setup [-h] ...
    # A broken translation prints neither.
    if ($legacyDoc -cmatch "ldm system doctor" -and
        $legacySetup -cmatch "ldm infra setup") {
        Write-Verdict "[SUCCESS] Legacy command translation verified."
    } else {
        throw "Legacy command translation failed."
    }

    # LDM-#2008: parity with verify_e2e_refactor.sh's Share Dry-Run
    # Resolution section. Every decision the reported failure turned on --
    # which subdomain, which base domain, which public URL -- is taken before
    # the tunnel client is invoked, and --dry-run reaches all of it with no
    # binary, no token, no gateway and no DNS.
    #
    # Deliberately NOT a live tunnel, and deliberately not gated on
    # lfr-tunnel being on PATH: such a check would skip on every CI runner,
    # for ever, and report green.
    #
    # -cmatch throughout, not -match: PowerShell's -match is
    # case-INSENSITIVE, so the two halves of this suite would otherwise
    # disagree about identical correct output.
    Write-Host ">> Verifying Share Dry-Run Resolution..."
    $shareDryRunDir = Join-Path $env:LDM_WORKSPACE "share-dryrun-$TEST_PORT"
    $shareDryRunHome = Join-Path $shareDryRunDir "home"
    $shareDryRunProj = Join-Path $shareDryRunDir "share-dryrun"
    Remove-Item -Recurse -Force $shareDryRunDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $shareDryRunHome -Force | Out-Null
    New-Item -ItemType Directory -Path $shareDryRunProj -Force | Out-Null
    $shareMetaJson = '{"container_name": "share-dryrun", "project_name": "share-dryrun", "host_name": "localhost", "port": 8080, "db_type": "postgresql"}'
    Set-Content -Path (Join-Path $shareDryRunProj "meta") -Value $shareMetaJson -Encoding ASCII
    Set-Content -Path (Join-Path $shareDryRunProj ".liferay-docker") -Value "" -Encoding ASCII

    $shareDryRunFailed = $false
    $shareOriginalHome = $env:LDM_HOME
    $shareOriginalLocation = Get-Location

    function Invoke-ShareDryRun {
        param([string[]]$ShareArgs)
        $out = & $LDM_CMD share start --dry-run -y --no-color @ShareArgs 2>&1 | ConvertTo-LdmText
        return @{ Output = $out; Code = $LASTEXITCODE }
    }

    function Add-ShareDryRunFailure {
        param([string]$Message, [string]$Output)
        Write-Verdict "[ERROR] ERROR: $Message"
        Write-Verdict "        Output was: $Output"
        $script:shareDryRunFailed = $true
    }

    try {
        $env:LDM_HOME = $shareDryRunHome
        Set-Location $shareDryRunProj

        # 1. A bare base domain: the two values combine exactly as supplied.
        $r = Invoke-ShareDryRun @("--subdomain", "peters", "--domain", "lfr-demo.se")
        if (-not ($r.Output -cmatch "https://peters\.lfr-demo\.se")) {
            Add-ShareDryRunFailure "'share start --subdomain peters --domain lfr-demo.se' did not resolve to https://peters.lfr-demo.se." $r.Output
        }

        # 2. A host ON a known base domain -- what a user pastes. This was
        #    classified as a vanity domain, doubling the label and printing
        #    portal-registration advice that does not apply to a leased
        #    subdomain.
        $r = Invoke-ShareDryRun @("--domain", "peters.lfr-demo.se")
        if (-not ($r.Output -cmatch "https://peters\.lfr-demo\.se")) {
            Add-ShareDryRunFailure "'--domain peters.lfr-demo.se' did not resolve to https://peters.lfr-demo.se." $r.Output
        }
        if ($r.Output -cmatch "Custom domains must be registered") {
            Add-ShareDryRunFailure "a host on a known tunnel base domain was reported as a custom vanity domain." $r.Output
        }

        # 2b. The same host WITH the matching --subdomain. The pair agrees so
        #     it must not be refused, and this is the shape in which the
        #     doubled label is observable -- without --subdomain the fallback
        #     supplies the project name and the symptom reads as
        #     share-dryrun.peters.lfr-demo.se instead.
        $r = Invoke-ShareDryRun @("--subdomain", "peters", "--domain", "peters.lfr-demo.se")
        if ($r.Code -ne 0) {
            Add-ShareDryRunFailure "a --subdomain matching the share domain's own subdomain was refused as a conflict." $r.Output
        }
        if ($r.Output -cmatch "peters\.peters") {
            Add-ShareDryRunFailure "'--domain peters.lfr-demo.se' doubled the subdomain label (LDM-#2008)." $r.Output
        }

        # 3. The same value in the form it is actually handed over in.
        $r = Invoke-ShareDryRun @("--url", "https://peters.lfr-demo.se/")
        if (-not ($r.Output -cmatch "https://peters\.lfr-demo\.se")) {
            Add-ShareDryRunFailure "'--url https://peters.lfr-demo.se/' did not resolve to https://peters.lfr-demo.se." $r.Output
        }

        # 4. A genuine vanity domain must still be called one (LDM-#1038).
        $r = Invoke-ShareDryRun @("--subdomain", "peters", "--domain", "dev.example.invalid")
        if (-not ($r.Output -cmatch "Custom domains must be registered")) {
            Add-ShareDryRunFailure "a custom vanity domain no longer warns about portal registration (LDM-#1038)." $r.Output
        }

        # 5. Two subdomains that disagree are refused, not silently resolved.
        $r = Invoke-ShareDryRun @("--subdomain", "other", "--domain", "peters.lfr-demo.se")
        if ($r.Code -eq 0) {
            Add-ShareDryRunFailure "a conflicting --subdomain and share domain exited 0 instead of refusing." $r.Output
        }
        if (-not ($r.Output -cmatch "Conflicting subdomains")) {
            Add-ShareDryRunFailure "a conflicting --subdomain and share domain did not say so." $r.Output
        }
    } finally {
        Set-Location $shareOriginalLocation
        $env:LDM_HOME = $shareOriginalHome
    }

    # 6. A dry run resolves; it must not write. This wrote share_domain into
    #    the project meta, which made --dry-run a way to pin a project domain.
    $shareMetaAfter = Get-Content -Raw (Join-Path $shareDryRunProj "meta")
    if ($shareMetaAfter -cmatch "share_domain") {
        Add-ShareDryRunFailure "'share start --dry-run' wrote share_domain into the project meta." $shareMetaAfter
    }

    # 7. LDM-#2015: a dry run must not reach the gateway either. The
    #    advertised domain list is fetched and cached only on a real run, so
    #    a cache file under this isolated home would mean --dry-run had gone
    #    to the network.
    $shareDryRunCache = Join-Path $shareDryRunHome ".ldm/cache"
    if (Test-Path $shareDryRunCache) {
        $shareFetched = Get-ChildItem -Path $shareDryRunCache -Filter "supported-domains-*.json" -ErrorAction SilentlyContinue
        if ($shareFetched) {
            Add-ShareDryRunFailure "'share start --dry-run' fetched the gateway domain list (LDM-#2015)." ($shareFetched.Name -join ", ")
        }
    }

    # 8. LDM-#2019: the address is not enough -- say where each half came
    #    from. Printing only what it resolved to leaves "why that one?" to a
    #    code read, which is what the original report cost.
    $shareOriginalLocation = Get-Location
    $shareOriginalHome = $env:LDM_HOME
    try {
        $env:LDM_HOME = $shareDryRunHome
        Set-Location $shareDryRunProj
        $r = Invoke-ShareDryRun @("--subdomain", "peters", "--domain", "lfr-demo.se")
        if (-not ($r.Output -cmatch "subdomain 'peters' from the command line")) {
            Add-ShareDryRunFailure "the resolved subdomain's source was not named (LDM-#2019)." $r.Output
        }
        if (-not ($r.Output -cmatch [regex]::Escape("domain 'lfr-demo.se' from --domain"))) {
            Add-ShareDryRunFailure "the resolved domain's source was not named (LDM-#2019)." $r.Output
        }

        # 8b. LDM-#2397/#2398: a known project shares ITS port, named
        #     explicitly -- left to the client, discovery can publish another
        #     project on 8080 -- and the client keeps the public Host header,
        #     without which Liferay redirects sign-in to https://127.0.0.1/.
        #     -v for the composed command. A Liferay Cloud LCP.json naming
        #     another port sits in the project: its ports are objects and
        #     container-side, and LDM used to pass them as "{'port': 9999, ...}"
        #     ahead of the project's own port (LDM-#2397).
        New-Item -ItemType Directory -Path (Join-Path $shareDryRunProj "liferay") -Force | Out-Null
        Set-Content -Path (Join-Path $shareDryRunProj "liferay/LCP.json") -Value '{"id": "liferay", "ports": [{"port": 9999, "external": false}]}' -Encoding ASCII
        $rPort = Invoke-ShareDryRun @("-v", "--subdomain", "peters")
        if (-not ($rPort.Output -cmatch [regex]::Escape("lfr-tunnel -background -preserve-host -ports 8080 -subdomain peters"))) {
            Add-ShareDryRunFailure "a known project's tunnel did not pass -preserve-host and the project's own -ports (LDM-#2397, #2398)." $rPort.Output
        }
        if (-not ($rPort.Output -cmatch [regex]::Escape("local port 8080 from project 'share-dryrun'"))) {
            Add-ShareDryRunFailure "'share start' did not say which port it shares (LDM-#2397)." $rPort.Output
        }

        # 9. The reported case end to end: a domain nobody typed, arriving
        #    from a machine-wide pin. A SEPARATE home, so the stored value
        #    cannot leak into the checks above.
        $sharePinHome = Join-Path $shareDryRunDir "pinned-home"
        Remove-Item -Recurse -Force $sharePinHome -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Path $sharePinHome -Force | Out-Null
        Set-Content -Path (Join-Path $sharePinHome ".ldmrc") -Value '{"share_domain": "dev.example.invalid"}' -Encoding ASCII
        $env:LDM_HOME = $sharePinHome
        $rPin = Invoke-ShareDryRun @("--subdomain", "peters")
        if (-not ($rPin.Output -cmatch [regex]::Escape("domain 'dev.example.invalid' from ~/.ldmrc"))) {
            Add-ShareDryRunFailure "a domain taken from ~/.ldmrc did not say so -- the exact confusion LDM-#2019 exists to remove." $rPin.Output
        }
    } finally {
        Set-Location $shareOriginalLocation
        $env:LDM_HOME = $shareOriginalHome
    }

    if ($shareDryRunFailed) {
        throw "Share dry-run resolution failed (LDM-#2008)."
    }
    Write-Verdict "[SUCCESS] Share dry-run resolution verified (base domain, host-on-base, --url, vanity domain, conflict refusal, no meta write, no gateway fetch, address provenance)."

    # LDM-#2015: parity with verify_e2e_refactor.sh's "Gateway-Advertised
    # Domains" section. The section above proves a dry run does NOT fetch;
    # this one proves the fetched list is consumed -- that a domain LDM was
    # never compiled with is learned and classified as a base domain.
    #
    # The cache is seeded by hand rather than by reaching the network, so it
    # is deterministic and offline. The key is a sha256 of the gateway URL,
    # mirroring _supported_domains_cache_path().
    #
    # -cmatch throughout, not -match: PowerShell's -match is
    # case-INSENSITIVE, so the two halves would otherwise disagree about
    # identical correct output.
    Write-Host ">> Verifying Gateway-Advertised Domains..."
    $gwDir = Join-Path $env:LDM_WORKSPACE "share-gateway-$TEST_PORT"
    $gwHome = Join-Path $gwDir "home"
    $gwProj = Join-Path $gwDir "share-gateway"
    Remove-Item -Recurse -Force $gwDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path (Join-Path $gwHome ".ldm/cache") -Force | Out-Null
    New-Item -ItemType Directory -Path $gwProj -Force | Out-Null
    $gwMeta = '{"container_name": "share-gateway", "project_name": "share-gateway", "host_name": "localhost", "port": 8080, "db_type": "postgresql"}'
    Set-Content -Path (Join-Path $gwProj "meta") -Value $gwMeta -Encoding ASCII
    Set-Content -Path (Join-Path $gwProj ".liferay-docker") -Value "" -Encoding ASCII

    $gwFailed = $false
    $gwUrl = "https://tunnel.lfr-demo.online"
    $gwSha = [System.Security.Cryptography.SHA256]::Create()
    $gwBytes = [System.Text.Encoding]::UTF8.GetBytes($gwUrl)
    $gwHex = -join ($gwSha.ComputeHash($gwBytes) | ForEach-Object { $_.ToString("x2") })
    $gwCache = Join-Path $gwHome ".ldm/cache/supported-domains-$($gwHex.Substring(0,16)).json"

    $gwOriginalHome = $env:LDM_HOME
    $gwOriginalLocation = Get-Location

    function Invoke-GwShare {
        param([string]$Domain)
        return (& $LDM_CMD share start --dry-run -y --no-color --domain $Domain 2>&1 | ConvertTo-LdmText)
    }

    try {
        $env:LDM_HOME = $gwHome
        Set-Location $gwProj

        # Negative control FIRST, with no cache present. Without it this
        # section could pass for the wrong reason: the assertion below needs
        # lfr-demo.dev to be unknown beforehand to prove anything.
        $gwBefore = Invoke-GwShare "peters.lfr-demo.dev"
        if (-not ($gwBefore -cmatch "Custom domains must be registered")) {
            Write-Verdict "[ERROR] ERROR: control failed -- 'lfr-demo.dev' was already known before the cache was seeded, so the check below proves nothing."
            Write-Verdict "        Output was: $gwBefore"
            $gwFailed = $true
        }

        # Deliberately OMITS lfr-demo.se, which IS in the built-in seed. If
        # the advertised list replaced the seed rather than extending it, the
        # survival assertion below would fail -- with lfr-demo.se present
        # here it could not fail however the merge was implemented.
        Set-Content -Path $gwCache -Value '["lfr-demo.online", "lfr-demo.dev"]' -Encoding ASCII

        $gwAfter = Invoke-GwShare "peters.lfr-demo.dev"
        if (-not ($gwAfter -cmatch "https://peters\.lfr-demo\.dev")) {
            Write-Verdict "[ERROR] ERROR: an advertised domain was not used to classify a host on it (LDM-#2015)."
            Write-Verdict "        Output was: $gwAfter"
            $gwFailed = $true
        }
        if ($gwAfter -cmatch "Custom domains must be registered") {
            Write-Verdict "[ERROR] ERROR: a gateway-advertised domain was still reported as a custom vanity domain (LDM-#2015)."
            Write-Verdict "        Output was: $gwAfter"
            $gwFailed = $true
        }

        $gwSeedOut = Invoke-GwShare "peters.lfr-demo.se"
        if (-not ($gwSeedOut -cmatch "https://peters\.lfr-demo\.se")) {
            Write-Verdict "[ERROR] ERROR: a seed domain stopped resolving once the gateway list was cached (LDM-#2015)."
            Write-Verdict "        Output was: $gwSeedOut"
            $gwFailed = $true
        }
    } finally {
        Set-Location $gwOriginalLocation
        $env:LDM_HOME = $gwOriginalHome
    }

    if ($gwFailed) {
        throw "Gateway-advertised domains are not consumed correctly (LDM-#2015)."
    }
    Write-Verdict "[SUCCESS] Gateway-advertised domains are consumed, extend the seed, and do not displace it."

    # LDM-#2015: a live, unauthenticated contract check. NON-FATAL by design.
    # LDM depends on this field, so its disappearance is worth knowing at
    # once -- but LDM falls back to its seed and keeps working, so it is not
    # a reason to block a release, and a gateway outage during release
    # verification must not.
    Write-Host ">> Checking the gateway still advertises supported_domains (non-fatal)..."
    $gwLive = $null
    try {
        $gwLive = Invoke-RestMethod -Uri "https://tunnel.lfr-demo.online/api/version" -TimeoutSec 10 -ErrorAction Stop
    } catch {
        $gwLive = $null
    }
    if ($null -eq $gwLive) {
        Write-Host "[WARN] Could not reach the gateway; supported_domains contract not checked."
    } elseif (-not $gwLive.supported_domains) {
        Write-Verdict "[WARN] WARNING: the gateway no longer advertises 'supported_domains' (LDM-#2015)."
        Write-Verdict "       LDM falls back to its built-in seed, so nothing is broken -- but the"
        Write-Verdict "       list is correct by luck again. Check lfr-tunnel before relying on it."
    } else {
        Write-Verdict "[SUCCESS] Gateway still advertises supported_domains: $($gwLive.supported_domains -join ',')"
    }

    # LDM-#2010: parity with verify_e2e_refactor.sh's "Share Flags on 'ldm
    # start'" section. `ldm start --share --share-subdomain peters` was
    # "unrecognized arguments" -- the flags existed on `run` only, and `run`
    # RECONFIGURES, which is what someone sharing an already-configured
    # project does not want.
    #
    # -cmatch throughout, not -match: PowerShell's -match is
    # case-INSENSITIVE, so the two halves would otherwise disagree about
    # identical correct output.
    Write-Host ">> Verifying Share Flags on 'ldm start'..."
    $shareStartFailed = $false

    $shareStartHelp = & $LDM_CMD start --help 2>&1 | ConvertTo-LdmText
    foreach ($shareFlag in @("--share", "--share-subdomain", "--share-domain", "--share-url", "--share-provider")) {
        if (-not ($shareStartHelp -cmatch [regex]::Escape($shareFlag))) {
            Write-Verdict "[ERROR] ERROR: 'ldm start --help' does not offer $shareFlag (LDM-#2010)."
            $shareStartFailed = $true
        }
    }

    # A tunnel leases one subdomain and forwards to one target, so this
    # combination is refused -- up front, before any project is started.
    $shareAllOut = & $LDM_CMD start --all --share --share-subdomain e2e-all -y --no-color 2>&1 | ConvertTo-LdmText
    $shareAllCode = $LASTEXITCODE
    if ($shareAllCode -eq 0) {
        Write-Verdict "[ERROR] ERROR: 'ldm start --all --share' exited 0 instead of refusing."
        Write-Verdict "        Output was: $shareAllOut"
        $shareStartFailed = $true
    }
    if (-not ($shareAllOut -cmatch [regex]::Escape("--share cannot be combined with --all"))) {
        Write-Verdict "[ERROR] ERROR: 'ldm start --all --share' did not explain why it refused."
        Write-Verdict "        Output was: $shareAllOut"
        $shareStartFailed = $true
    }
    # argparse rejects an unknown option with this exact wording, which is
    # what the flags not being declared looked like. Asserted explicitly so a
    # regression reads as itself rather than as one of the checks above.
    if ($shareAllOut -cmatch "unrecognized arguments") {
        Write-Verdict "[ERROR] ERROR: 'ldm start' still does not declare the share flags (LDM-#2010)."
        Write-Verdict "        Output was: $shareAllOut"
        $shareStartFailed = $true
    }

    if ($shareStartFailed) {
        throw "'ldm start' does not accept the share flags (LDM-#2010)."
    }
    Write-Verdict "[SUCCESS] 'ldm start' accepts the share flags and refuses --share with --all."

    # UX & Defaults & Scaling
    Write-Host ">> Verifying Cascading Defaults..."
    & $LDM_CMD config defaults test_key test_value > $null 2>&1
    $defaultsOut = & $LDM_CMD config defaults 2>&1
    if ($defaultsOut -cmatch "test_key" -and $defaultsOut -cmatch "test_value" -and $defaultsOut -cmatch "User") {
        Write-Verdict "[SUCCESS] Set User Default verified."
    } else {
        throw "Set User Default failed. Output: $defaultsOut"
    }
    & $LDM_CMD config defaults --remove test_key > $null 2>&1
    $defaultsOut2 = & $LDM_CMD config defaults 2>&1
    if ($defaultsOut2 -notmatch "test_key") {
        Write-Verdict "[SUCCESS] Remove User Default verified."
    } else {
        throw "Remove User Default failed. Output: $defaultsOut2"
    }

    Write-Host ">> Verifying Env Sync..."
    & $LDM_CMD config env . TEST_SECRET=supersecret123 > $null 2>&1
    if ((Get-Content "docker-compose.yml" -Raw) -cmatch "TEST_SECRET=supersecret123") { 
        Write-Verdict "[SUCCESS] Env Sync verified."
    } else {
        throw "Env Sync verification failed."
    }

    Write-Host ">> Verifying Redaction..."
    $redactOut = & $LDM_CMD status REDACT_SECRET=hidden 2>&1
    if ($redactOut -cmatch "REDACT_SECRET=\[REDACTED\]") { 
        Write-Verdict "[SUCCESS] Redaction verified."
    } else {
        throw "Redaction verification failed. Output: $redactOut"
    }

    Write-Host ">> Verifying Scaling..."
    Log-AndRun "Scaling Liferay" $LDM_CMD "-y scale . liferay=3 --no-run"
    if ((Get-Content "meta" -Raw) -cmatch "scale_liferay.*3") { 
        Write-Verdict "[SUCCESS] Scaling verified."
    } else {
        throw "Scaling verification failed."
    }

    Write-Host ">> Verifying logs --instance..."
    $logErr4 = & $LDM_CMD logs . --instance 4 2>&1
    $logErr2 = & $LDM_CMD logs . --instance 2 2>&1
    if ($logErr4 -cmatch "Invalid instance index 4" -and $logErr2 -cmatch "Container 'ldm-smoke-test-liferay-2' not found") {
        Write-Verdict "[SUCCESS] logs --instance routing verified."
    } else {
        throw "logs --instance routing validation failed."
    }

    Write-Host ">> Verifying Trace Log and Logs Export..."
    $traceLogPath = Join-Path $HOME ".ldm/last-command.log"
    if (Test-Path $traceLogPath) {
        Write-Verdict "[SUCCESS] Trace Log (last-command.log) verified."
    } else {
        throw "Trace Log file missing."
    }

    Log-AndRun "Scaling Liferay back to 1 for logs export check" $LDM_CMD "-y scale . liferay=1 --no-run"
    Log-AndRun "Starting project for logs export check" $LDM_CMD "-y run . --no-wait"
    Log-AndRun "Exporting project logs" $LDM_CMD "logs . --export"
    $exportFiles = Resolve-Path *.log -ErrorAction SilentlyContinue
    if ($exportFiles) {
        $exportFile = $exportFiles[0].Path
        Write-Verdict "[SUCCESS] Logs Export verified ($exportFile)."
        Remove-Item $exportFile -Force
    } else {
        throw "Logs Export file not generated."
    }
    Write-Host ">> Verifying ldm start UX fast-fail..."
    $startFailOut = & $LDM_CMD start fake-non-existent-project 2>&1
    if ($startFailOut -cmatch "Project not found or not initialized") {
        Write-Verdict "[SUCCESS] ldm start fast-fail verified."
    } else {
        throw "ldm start fast-fail message not found. Output: $startFailOut"
    }

    Write-Host ">> Verifying ldm run reconfigure UX message..."
    $runReconfigOut = & $LDM_CMD -y run . --no-wait --info 2>&1
    if ($runReconfigOut -cmatch "already exists and this command will reconfigure it") {
        Write-Verdict "[SUCCESS] ldm run reconfigure UX message verified."
    } else {
        throw "ldm run reconfigure message not found. Output: $runReconfigOut"
    }

    Write-Host ">> Verifying Safe SELECT SQL Query..."
    $dbQueryOut = & $LDM_CMD db query . -s "SELECT 1 as test_val;" --allow-db-query 2>&1
    if ($dbQueryOut -cmatch "test_val") {
        Write-Verdict "[SUCCESS] Safe SELECT SQL Query verified."
    } else {
        throw "Safe SELECT SQL Query failed. Output: $dbQueryOut"
    }

    Write-Host ">> Verifying Properties Override Cascade and Reset..."
    Log-AndRun "Stopping project to release file locks" $LDM_CMD "-y stop ."
    $commonDir = Join-Path $LDM_WORKSPACE "common"
    New-Item -ItemType Directory -Force -Path $commonDir | Out-Null
    # No BOM (LDM-#2287): it would fuse onto 'test.override.prop' on PS 5.1.
    [System.IO.File]::WriteAllText((Join-Path $commonDir "portal-ext.properties"), "test.override.prop=456`r`n", (New-Object System.Text.UTF8Encoding $false))
    $pePath = Join-Path $PWD.Path "files\portal-ext.properties"
    try {
        [System.IO.File]::AppendAllText($pePath, "`ntest.override.prop=123 # !important", [System.Text.Encoding]::UTF8)
    } catch {
        Write-Warning "Failed to append to portal-ext.properties via IO.File. File may be locked. Attempting retry..."
        Start-Sleep -Seconds 2
        [System.IO.File]::AppendAllText($pePath, "`ntest.override.prop=123 # !important", [System.Text.Encoding]::UTF8)
    }
    Log-AndRun "Rebuilding properties" $LDM_CMD "config rebuild-properties ."
    
    # Safely read file content, avoiding OutOfMemoryException on corrupted/massive files
    $peContent = ""
    try {
        $peContent = [System.IO.File]::ReadAllText($pePath, [System.Text.Encoding]::UTF8)
    } catch {
        throw "Failed to read portal-ext.properties: $_"
    }

    # LDM-#1860: literal Contains, like the reset assertion below. -match is
    # a regex (dots are wildcards) and is case-insensitive by default.
    if ($peContent.Contains("test.override.prop=123")) {
        Write-Verdict "[SUCCESS] Properties Override Cascade verified (rebuild)."
    } else {
        throw "Properties Override Cascade rebuild failed."
    }

    Log-AndRun "Resetting properties" $LDM_CMD "config reset-properties ."
    try {
        $resetPE = [System.IO.File]::ReadAllText($pePath, [System.Text.Encoding]::UTF8)
    } catch {
        throw "Failed to read portal-ext.properties after reset: $_"
    }
    # LDM-#1858: .Contains() is a LITERAL comparison, and both operands carry the
    # full key. `-notmatch "123"` matched anywhere in the file, and the generated
    # properties carry jdbc.default.url=...//<project>-db:5432/lportal where the
    # project is ldm-smoke-test-<TEST_PORT>, so any port containing 123 failed a
    # passing reset. `-match` would also have read the dots as regex wildcards.
    if ($resetPE.Contains("test.override.prop=456") -and
        -not $resetPE.Contains("test.override.prop=123")) {
        Write-Verdict "[SUCCESS] Properties Override Reset verified."
    } else {
        throw "Properties Override Reset failed."
    }

    # Clean up temporary test files
    Remove-Item $commonDir -Recurse -Force -ErrorAction SilentlyContinue

    Write-Host ">> Verifying --json Output Schemas (#1091 / #1115)..."
    # stderr is deliberately discarded rather than merged: '2>&1' folds any
    # warning into the payload and makes ConvertFrom-Json fail, reporting a
    # schema break that never happened.
    $listJsonRaw = & $LDM_CMD list --json 2>$null
    try {
        $listData = ConvertTo-LdmArray -Value (ConvertFrom-LdmJson -Raw $listJsonRaw -Label "list --json")
        # Must not be vacuous: a project exists by this point in the run, so an
        # empty array means the contract is broken, not that there is nothing
        # to check.
        # LDM-#1309: @() is required. Windows PowerShell 5.1 gives a scalar no
        # .Count property (7 added it), so on a single-project machine -- the
        # normal CI case -- this vacuity guard evaluated .Count to empty,
        # compared empty -eq 0 as false, and passed without ever guarding.
        if (-not $listData -or @($listData).Count -eq 0) {
            throw "list --json returned an empty array; expected the test project"
        }
        foreach ($item in $listData) {
            foreach ($key in @("http_ready", "http_status", "db_unhealthy")) {
                if ($item.PSObject.Properties.Name -notcontains $key) {
                    $seen = ($item.PSObject.Properties.Name -join ", ")
                    throw "$key missing from list --json entry '$($item.project)' (properties present: $seen)"
                }
            }
        }
        Write-Verdict "[SUCCESS] ldm list --json schema verified."
    } catch {
        throw "ldm list --json schema verification failed: $_"
    }

    # 'status --json' is shaped differently from 'list --json' (see
    # ldm_core/diagnostics/info.py: run_status vs run_list). It returns an
    # object with 'infrastructure' and 'projects', and the health keys live on
    # each entry in 'projects' -- not at the top level. It also does NOT emit
    # 'db_unhealthy', which is a list-only field.
    $statusJsonRaw = & $LDM_CMD status . --json 2>$null
    try {
        $statusData = ConvertFrom-LdmJson -Raw $statusJsonRaw -Label "status --json"
        if ($statusData.PSObject.Properties.Name -notcontains "projects") {
            throw "projects missing from status --json"
        }
        $statusProjects = ConvertTo-LdmArray -Value $statusData.projects
        if (-not $statusProjects -or @($statusProjects).Count -eq 0) {
            throw "status --json returned no projects; expected the test project"
        }
        foreach ($item in $statusProjects) {
            foreach ($key in @("http_ready", "http_status")) {
                if ($item.PSObject.Properties.Name -notcontains $key) {
                    $seen = ($item.PSObject.Properties.Name -join ", ")
                    throw "$key missing from status --json project '$($item.project)' (properties present: $seen)"
                }
            }
        }
        Write-Verdict "[SUCCESS] ldm status --json schema verified."
    } catch {
        throw "ldm status --json schema verification failed: $_"
    }

    # LDM-#2525: 'info --json' is one object about THIS project, with the
    # documented keys (docs/reference/json_output.md) and no credentials.
    $infoJsonRaw = $null | & $LDM_CMD info . --json 2>$null
    try {
        $infoData = ConvertFrom-LdmJson -Raw $infoJsonRaw -Label "info --json"
        if ($infoData.schema_version -ne 1) {
            throw "schema_version is '$($infoData.schema_version)'"
        }
        $infoKeys = $infoData.PSObject.Properties.Name
        foreach ($key in @("project", "path", "id", "target", "status", "running", "host_name",
                           "port", "ssl", "url", "container", "share", "extensions")) {
            if ($infoKeys -notcontains $key) {
                throw "$key missing from info --json (properties present: $($infoKeys -join ', '))"
            }
        }
        $infoPath = (Resolve-Path -LiteralPath $infoData.path).ProviderPath
        $herePath = (Resolve-Path -LiteralPath (Get-Location).Path).ProviderPath
        if ($infoPath -ne $herePath) {
            throw "info --json path is '$($infoData.path)', expected '$herePath'"
        }
        if ($infoData.running -isnot [bool]) {
            throw "running must be a boolean, got '$($infoData.running)'"
        }
        if ($infoKeys -contains "credentials") {
            throw "info --json must not carry credentials"
        }
        Write-Verdict "[SUCCESS] ldm info --json schema verified (LDM-#2525)."
    } catch {
        throw "ldm info --json schema verification failed: $_"
    }

    # LDM-#2780/#2779: parity with the .sh. 'info --json --meta' passes the
    # project's meta through, filtered. This project was started by this run,
    # so it must carry its last start, with a timezone-aware timestamp, and
    # none of the secrets the filter exists to drop.
    #
    # Not its creation record: the suite writes this project's meta by hand,
    # so LDM never created it and rightly stamps no created_* fields.
    # LDM-#2778 is asserted on a project LDM does create, in
    # Test-TeardownSparesPrefixedProject.
    $infoMetaRaw = $null | & $LDM_CMD info . --json --meta 2>$null
    try {
        $metaData = ConvertFrom-LdmJson -Raw $infoMetaRaw -Label "info --json --meta"
        $meta = $metaData.meta
        if ($null -eq $meta) { throw "info --json --meta has no meta object" }
        $metaKeys = $meta.PSObject.Properties.Name
        foreach ($key in @("last_started_at", "last_started_by")) {
            if ($metaKeys -notcontains $key -or [string]::IsNullOrEmpty([string]$meta.$key)) {
                throw "$key missing from --meta (properties present: $($metaKeys -join ', '))"
            }
        }
        foreach ($key in @("last_started_at")) {
            # The raw string, not a parsed date: ConvertFrom-Json turns ISO
            # strings into DateTime on PowerShell 7 and loses the offset.
            # Joined first: a native command's output is an array of lines,
            # and -cnotmatch on an array returns the lines that do not match
            # -- never empty for pretty-printed JSON, so it always threw.
            if ((@($infoMetaRaw) -join "`n") -cnotmatch ('"' + $key + '"\s*:\s*"[^"]*T[^"]*(Z|[+-]\d\d:\d\d)"')) {
                throw "$key has no timezone"
            }
        }
        foreach ($key in @("credentials", "custom_env", "last_run")) {
            if ($metaKeys -contains $key) { throw "$key must not be in --meta" }
        }
        foreach ($key in $metaKeys) {
            if ($key -match "password|secret|token") { throw "$key leaked into --meta" }
        }
        if ($infoKeys -contains "meta") { throw "plain --json must not carry meta" }
        Write-Verdict "[SUCCESS] ldm info --json --meta carries the last-start record, and no secrets (LDM-#2780/#2779)."
    } catch {
        throw "ldm info --json --meta verification failed: $_"
    }

    # LDM-#2525: 'doctor --json' run where no project is in scope, with stdin
    # closed -- as a CI job runs it. It must not stop at the project picker
    # (v2.27.0-pre.2 printed 'Aborted.', exited 130 and emitted no JSON), and
    # its exit code must agree with its own status: 1 only when a check failed.
    $doctorJsonDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ldm-doctor-json-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $doctorJsonDir -Force | Out-Null
    Push-Location $doctorJsonDir
    try {
        $doctorJsonRaw = $null | & $LDM_CMD doctor --json 2>$null
        $doctorJsonExit = $LASTEXITCODE
    } finally {
        Pop-Location
        Remove-Item $doctorJsonDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    try {
        $doctorData = ConvertFrom-LdmJson -Raw $doctorJsonRaw -Label "doctor --json"
        if ($doctorData.schema_version -ne 1) {
            throw "schema_version is '$($doctorData.schema_version)'"
        }
        if (@("pass", "warn", "fail") -cnotcontains $doctorData.status) {
            throw "status is '$($doctorData.status)'"
        }
        $doctorChecks = ConvertTo-LdmArray -Value $doctorData.checks
        if (-not $doctorChecks -or @($doctorChecks).Count -eq 0) {
            throw "doctor --json listed no checks"
        }
        if ([int]$doctorData.summary.total -ne @($doctorChecks).Count) {
            throw "summary total $($doctorData.summary.total) does not match $(@($doctorChecks).Count) checks"
        }
        foreach ($c in $doctorChecks) {
            foreach ($key in @("name", "subsystem", "status", "detail")) {
                if ($c.PSObject.Properties.Name -notcontains $key) {
                    throw "$key missing from check '$($c.name)'"
                }
            }
        }
        $wantExit = if ($doctorData.status -ceq "fail") { 1 } else { 0 }
        if ($doctorJsonExit -ne $wantExit) {
            throw "exit $doctorJsonExit with status '$($doctorData.status)'; expected $wantExit"
        }
        Write-Verdict "[SUCCESS] ldm doctor --json schema and exit code verified, no prompt with stdin closed (LDM-#2525)."
    } catch {
        throw "ldm doctor --json verification failed (exit $doctorJsonExit): $_"
    }

    Write-Host ">> Verifying Idempotent Exit Code 5 (#1094)..."
    # Exit 5 is only returned in non-interactive mode
    # (ldm_core/pipelines/run.py:371); interactively LDM prompts instead, so
    # '-y' is required.
    #
    # The project is STOPPED at this point -- "Stopping project to release file
    # locks" above shuts it down and nothing restarts it. So the first 'up'
    # legitimately starts it and returns 0; the idempotent contract only applies
    # to a second invocation, when the project is genuinely already running.
    # Asserting 5 on the first call fails on every platform, and tolerating
    # "5 or 0" instead would verify nothing, since 0 is the only value the first
    # call can return.
    Log-AndRun "Starting project for idempotency check" $LDM_CMD "-y up ."
    & $LDM_CMD -y up . *> $null
    $upExitCode = $LASTEXITCODE
    if ($upExitCode -eq 5) {
        Write-Verdict "[SUCCESS] Idempotent Exit Code 5 verified."
    } else {
        throw "Expected exit code 5 (Idempotent No-Op) from 'ldm -y up' on an already-running project, got $upExitCode."
    }

    Write-Host ">> Verifying the reported access URL is the one that serves (LDM-#1574)..."
    # LDM-#1574: three code paths disagreed about a project's access URL, so
    # quickstart printed one that was dead. resolve_access_url()
    # (handlers/composer.py) is now the single resolver, and 'status --json'
    # reports what it returns (diagnostics/info.py:780).
    #
    # Placement is load-bearing. '"url": url if project_running else None', so
    # the same assertion against a STOPPED project reads None and proves
    # nothing -- exactly how the exit-5 assertion above was wrong for two
    # burned tags. The idempotency check above leaves the project running, and
    # that is the only reason this can see a URL at all.
    #
    # Asserting the URL RESPONDS rather than that it equals a string rebuilt
    # here: a rebuilt expectation would restate the resolver and pass whatever
    # it produced. A dead URL answers 0, which is the defect.
    # LDM-#1610: parsed with ConvertFrom-Json rather than by piping the JSON
    # into `python -c`. The Python form passed a multi-line script as a native
    # command argument, which PowerShell 5.1 does not quote reliably -- it
    # returned nothing on a real Windows run whose JSON plainly contained the
    # URL, so the check reported "no access URL" against a project that had one.
    #
    # It went unnoticed because the bash half of this pair uses a different
    # implementation and works, and because both Windows CI jobs report success
    # while failing at Docker setup (LDM-#1611), so this line had never executed
    # on Windows in CI.
    #
    # ConvertFrom-Json ships with PowerShell 3.0 and later, so it needs no venv
    # Python and behaves the same in 5.1 and 7.
    $statusUrlRaw = & $LDM_CMD status . --json 2>$null
    $statusUrl = $null
    try {
        $statusJson = ($statusUrlRaw | Out-String) | ConvertFrom-Json
        $statusUrl = ($statusJson.projects |
            Where-Object { $_.url } |
            Select-Object -First 1).url
    } catch {
        $statusUrl = $null
    }

    if ([string]::IsNullOrWhiteSpace($statusUrl)) {
        Write-Host ($statusUrlRaw | Out-String)
        throw "status --json reported no access URL for a RUNNING project (LDM-#1574)."
    }

    $statusUrl = $statusUrl.Trim()
    # LDM-#2227: follows redirects, as the shell half's `2*|3*` case already
    # did. This probe survived 5.1 only because `/` answers 200 outright; an
    # access URL that redirected would have thrown here on 5.1 and aborted the
    # whole run, for the same unreadable-exception reason the round trip hit.
    $urlProbe = Get-HttpStatus -Uri $statusUrl
    $urlCode = [int]$urlProbe.Status

    if ($urlCode -ge 200 -and $urlCode -lt 400) {
        Write-Verdict "[SUCCESS] Reported access URL serves: $statusUrl -> HTTP $urlCode (LDM-#1574)."
    } else {
        $urlNote = if ($urlProbe.Note) { " The probe reported: $($urlProbe.Note)" } else { "" }
        throw "LDM reports an access URL that does not serve: $statusUrl -> HTTP $urlCode. 0 means nothing answered -- the dead-URL defect this check exists for (LDM-#1574).$urlNote"
    }
    } # LDM-#1975 end section: project


    # LDM-#1975 section: boundary (2 of 2) -- the client-extension deploy, the
    # services LDM generates for it, the routes tree it scaffolds on the host,
    # and the assertion that Liferay's own routes directories are the ones LDM
    # mounted. This is the block that would have caught LDM-#1944, #1918, #1928
    # and #1962 before a tag was cut rather than after.
    if (Test-SectionEnabled "boundary") {
    Set-ProgressPhase 56 "Client extensions"
    Write-Host ">> Verifying Client Extension deploy & staging (#1257 / #1262)..."
    # LDM-#1262: this check previously passed a *directory*
    # ('deploy . synthetic-cx/'). cmd_deploy only recognises trailing arguments
    # that are existing *files* with a known extension (.jar/.war ->
    # osgi/modules, .zip -> the CX sync); anything else falls through to the
    # service-name branch and becomes 'docker compose up -d synthetic-cx/',
    # which fails because no such service exists. A client extension is
    # deployed as a ZIP, not a directory.
    #
    # Verified against the real command before landing (LDM-#1262): the ZIP form
    # performs the documented 3-step sync in
    # ldm_core/workspace/hydration.py:_sync_cx_artifact --
    #   1. copy   ZIP -> client-extensions/<name>.zip
    #   2. expand     -> client-extensions/<stem>/
    #   3. MOVE   ZIP -> osgi/client-extensions/<name>.zip
    # Step 3 is a move, so the intermediate copy must be gone afterwards.
    # Asserting that is what distinguishes a completed sync from one that only
    # got through step 1 -- the removed block asserted neither, while claiming
    # "Staging" in its heading.
    $cxName = "synthetic-cx"
    Remove-Item -Recurse -Force "cx-build", "$cxName.zip" -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path "cx-build/$cxName" | Out-Null
    @(
        "${cxName}:",
        "    name: Synthetic CX",
        "    type: customElement",
        "    url: $cxName.js"
    ) | Set-Content -Path "cx-build/$cxName/client-extension.yaml" -Encoding ascii
    'console.log("synthetic");' | Set-Content -Path "cx-build/$cxName/$cxName.js" -Encoding ascii
    Compress-Archive -Path "cx-build/$cxName/*" -DestinationPath "$cxName.zip" -Force

    Log-AndRun "Deploying Synthetic CX" $LDM_CMD "-y deploy . $cxName.zip"

    $cxStaged = $true
    if (-not (Test-Path "osgi/client-extensions/$cxName.zip")) {
        Write-Host "[ERROR] CX was not staged to osgi/client-extensions/$cxName.zip." -ForegroundColor Red
        $cxStaged = $false
    }
    if (-not (Test-Path "client-extensions/$cxName/client-extension.yaml")) {
        Write-Host "[ERROR] CX was not expanded to client-extensions/$cxName/." -ForegroundColor Red
        $cxStaged = $false
    }
    if (Test-Path "client-extensions/$cxName.zip") {
        Write-Host "[ERROR] intermediate client-extensions/$cxName.zip still present -- step 3 (move to osgi/client-extensions) did not complete." -ForegroundColor Red
        $cxStaged = $false
    }

    if ($cxStaged) {
        Write-Verdict "[SUCCESS] Client Extension deploy & staging verified."
    } else {
        Get-ChildItem "client-extensions" -ErrorAction SilentlyContinue | Out-String | Write-Host
        Get-ChildItem "osgi/client-extensions" -ErrorAction SilentlyContinue | Out-String | Write-Host
        throw "Client Extension deploy & staging verification failed."
    }

    # LDM-#2654: 'ldm undeploy' is the reverse of the deploy above. A SECOND,
    # throwaway extension is deployed and undeployed, because later checks rely
    # on synthetic-cx staying deployed -- and that gives the scoping assertion
    # for free: undeploying one extension must leave the other in place.
    # Observed before landing: both the expanded folder and the deployed zip
    # go, exit 0.
    $undeployCx = "undeploy-cx"
    Remove-Item -Recurse -Force "cx-build/$undeployCx", "$undeployCx.zip" -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path "cx-build/$undeployCx" | Out-Null
    @(
        "${undeployCx}:",
        "    name: Undeploy CX",
        "    type: customElement",
        "    url: $undeployCx.js"
    ) | Set-Content -Path "cx-build/$undeployCx/client-extension.yaml" -Encoding ascii
    'console.log("undeploy");' | Set-Content -Path "cx-build/$undeployCx/$undeployCx.js" -Encoding ascii
    Compress-Archive -Path "cx-build/$undeployCx/*" -DestinationPath "$undeployCx.zip" -Force
    Log-AndRun "Deploying $undeployCx" $LDM_CMD "-y deploy . $undeployCx.zip"
    Log-AndRun "Undeploying $undeployCx" $LDM_CMD "-y undeploy . $undeployCx"

    $undeployed = $true
    foreach ($left in @("osgi/client-extensions/$undeployCx.zip", "client-extensions/$undeployCx", "client-extensions/$undeployCx.zip")) {
        if (Test-Path $left) {
            Write-Host "[ERROR] 'ldm undeploy' left $left behind." -ForegroundColor Red
            $undeployed = $false
        }
    }
    if (-not (Test-Path "osgi/client-extensions/$cxName.zip") -or -not (Test-Path "client-extensions/$cxName")) {
        Write-Host "[ERROR] 'ldm undeploy $undeployCx' also removed $cxName." -ForegroundColor Red
        $undeployed = $false
    }
    if ($undeployed) {
        Write-Verdict "[SUCCESS] Client Extension undeploy verified (LDM-#2654)."
    } else {
        Get-ChildItem "client-extensions" -ErrorAction SilentlyContinue | Out-String | Write-Host
        Get-ChildItem "osgi/client-extensions" -ErrorAction SilentlyContinue | Out-String | Write-Host
        throw "Client Extension undeploy verification failed."
    }
    Remove-Item -Force "$undeployCx.zip" -ErrorAction SilentlyContinue

    Remove-Item -Recurse -Force "cx-build" -ErrorAction SilentlyContinue

    # LDM-#1918: a client-extension SERVICE, and what the generated compose
    # says about it. Parity with the bash twin.
    #
    # The suite has always deployed a customElement extension, which is NOT a
    # service -- is_service requires a Dockerfile in the zip -- so no compose
    # service was ever produced and nothing ever asserted on one. Seven working
    # behaviours were dropped in the stack.py -> composer.py refactor and
    # shipped broken for roughly 25 releases.
    #
    # Compose-generation facts only; no boot required.
    Write-Host ">> Verifying a client-extension SERVICE is generated correctly (LDM-#1918)..."
    $cxSvcName = "synthetic-svc"
    # LDM-#1975: drawn from the real corpus, not invented. Across the 16 client
    # extensions in ldm-cx-samples the LCP.json id differs from the directory
    # name in 16 of 16 (it is the directory with the hyphens dropped), and each
    # of the four services declares its own port in the 3001-3004 range. ZERO
    # have id == directory, and none uses 8080.
    #
    # Both mattered. id == directory is one of the two conditions under which
    # LDM-#1944 cannot manifest, and 8080 is _resolve_container_port's
    # fallback, so a fixture on it cannot tell a successful read from a failed
    # one (LDM-#1996). scripts/check_cx_fixture_realism.py enforces both.
    $cxSvcId = "syntheticsvc"
    $cxSvcPort = "3001"
    Remove-Item -Recurse -Force "cxsvc-build", "$cxSvcName.zip" -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path "cxsvc-build/$cxSvcName" -Force | Out-Null
    @"
${cxSvcName}:
    .serviceAddress: localhost:${cxSvcPort}
    .serviceScheme: http
    name: Synthetic CX Service
    type: microservice
"@ | Out-File -FilePath "cxsvc-build/$cxSvcName/client-extension.yaml" -Encoding ascii
    # LDM-#1944: an oAuthApplicationHeadlessServer is what makes Liferay
    # publish a per-extension routes tree at all. Without one,
    # BaseConfigurationFactory never runs, no ext.lxc.liferay.com/projectName
    # label is set, and the directory is never created -- so a fixture
    # declaring only 'type: microservice' can never observe the pairing
    # between what Liferay creates and what LDM mounts.
    @"
${cxSvcName}-oauth:
    name: Synthetic CX OAuth
    type: oAuthApplicationHeadlessServer
    scopes:
        - Liferay.Headless.Admin.User.everything
"@ | Out-File -FilePath "cxsvc-build/$cxSvcName/client-extension.yaml" -Encoding ascii -Append
    @"
{
    "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~${cxSvcName}": {
        ".serviceAddress": "localhost:${cxSvcPort}",
        ".serviceScheme": "http",
        ":configurator:policy": "force",
        "baseURL": "`${portalURL}/o/${cxSvcName}",
        "buildTimestamp": 1797849230772,
        "description": "",
        "dxp.lxc.liferay.com.virtualInstanceId": "default",
        "homePageURL": "http://localhost:${cxSvcPort}",
        "name": "Synthetic CX OAuth",
        "projectId": "${cxSvcId}",
        "projectName": "${cxSvcName}",
        "properties": [],
        "scopes": ["Liferay.Headless.Admin.User.everything.read"],
        "sourceCodeURL": "",
        "type": "oAuthApplicationHeadlessServer",
        "typeSettings": [".serviceAddress=localhost:${cxSvcPort}", ".serviceScheme=http"],
        "webContextPath": "/${cxSvcName}"
    }
}
"@ | Out-File -FilePath "cxsvc-build/$cxSvcName/$cxSvcName.client-extension-config.json" -Encoding ascii
    New-Item -ItemType Directory -Path "cxsvc-build/$cxSvcName/WEB-INF" -Force | Out-Null
    @("Bundle-SymbolicName=$cxSvcId", "module-group-id=liferay", "name=$cxSvcName") | Out-File -FilePath "cxsvc-build/$cxSvcName/WEB-INF/liferay-plugin-package.properties" -Encoding ascii
    # LDM-#2743: the shape a Liferay Workspace build writes. Without the
    # WEB-INF properties Liferay refused the zip; without the full attribute
    # set it could not build the OAuth2 configuration. Either way the routes
    # tree stayed empty. Parity with the bash half.
    # LDM-#1962: every real client extension carries an LCP.json. LDM now
    # refuses to deploy a service extension without one, so a fixture lacking
    # it is rejected and quarantined -- which is exactly what happened to this
    # fixture on the first master run after the fix landed.
    @"
{
    "id": "${cxSvcId}",
    "memory": 512,
    "kind": "Deployment",
    "loadBalancer": {
        "targetPort": ${cxSvcPort}
    },
    "ports": [
        {
            "external": true,
            "port": ${cxSvcPort}
        }
    ],
    "readinessProbe": {
        "httpGet": {
            "path": "/ready",
            "port": ${cxSvcPort}
        },
        "initialDelaySeconds": 5,
        "timeoutSeconds": 5
    }
}
"@ | Out-File -FilePath "cxsvc-build/$cxSvcName/LCP.json" -Encoding ascii

    # The Dockerfile is what makes it a service rather than a static extension.
    #
    # LDM-#1911: it also carries application code at /opt/liferay/routes, the
    # way a real extension does -- liferay/node-runner images COPY . /opt/liferay,
    # so that path holds the extension's OWN route handlers (16 .cjs files on
    # the deployment that reported this). A fixture without them cannot be
    # shadowed, so the runtime check below would pass against the very mount
    # that broke a live container.
    (@'
FROM alpine
RUN mkdir -p /opt/liferay/routes
RUN printf 'module.exports = () => "alive";\n' > /opt/liferay/routes/app.cjs
RUN printf '#!/bin/sh\nread -r _request\nprintf "HTTP/1.0 200 OK\\r\\nContent-Length: 6\\r\\n\\r\\nready\\n"\n' > /respond && chmod +x /respond
CMD ["nc", "-lk", "-p", "PORT_PLACEHOLDER", "-e", "/respond"]
'@).Replace("PORT_PLACEHOLDER", $cxSvcPort) | Out-File -FilePath "cxsvc-build/$cxSvcName/Dockerfile" -Encoding ascii
    # LDM-#2610 / #2591: the image above SERVES, on its declared port, so the
    # readinessProbe above can pass. Stock alpine has no curl -- #2591's case,
    # so the healthcheck must fall through to wget -- and no httpd applet
    # either (busybox-extras, which would need the internet). 'nc -lk -e' runs
    # a two-line responder per connection; measured answering wget on
    # 2026-12-07. Parity with the bash half.

    # The fixture is checked BEFORE it is zipped: every assertion after this
    # point is only as good as the data it runs against (LDM-#1975). The check
    # itself is shared with verify_e2e_refactor.sh so the two suites cannot
    # drift apart on it, which they have done before (LDM-#1982).
    & $VENV_PYTHON (Join-Path $PSScriptRoot "check_cx_fixture_realism.py") $cxSvcName "cxsvc-build/$cxSvcName"
    if ($LASTEXITCODE -ne 0) {
        throw "The '$cxSvcName' CX fixture does not hold the invariants every real client extension holds, so every assertion after it proves less than it appears to (LDM-#1975)."
    }
    & $VENV_PYTHON -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" $cxSvcName "cxsvc-build/$cxSvcName"
    Log-AndRun "Deploying CX service" $LDM_CMD "-y deploy . $cxSvcName.zip"
    & $LDM_CMD -y run . --no-up --no-seed 2>&1 | Out-Null

    $cxSvcCheck = @'
import sys, pathlib, yaml
name = sys.argv[1]
# LDM-#1975: the compose service is named from the LCP.json id, while the
# routes tree is named from projectName. The fixture now declares the two
# differently, as all 16 real samples do, so this lookup has to say which one
# it means. It matched on `name` for as long as the fixture made them equal --
# which is exactly why that equality hid LDM-#1944.
ext_id = sys.argv[2]
compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith(ext_id)), None)
if svc is None:
    print("ERROR: no compose service for the '%s' client extension "
          "(looked for a service ending '%s')." % (name, ext_id))
    print("  services present: " + ", ".join(services))
    sys.exit(1)

fails = []
vols = svc.get("volumes") or []
# LDM-#1944: ONE mount, at the virtual-instance tree. Both config trees are
# addressed as subdirectories of it, through the variables the extension reads.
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
    fails.append("routes mounted at /workspace/routes, which nothing writes to: %s" % vols)

env = svc.get("environment") or []
if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_MAIN_DOMAIN=")]:
    fails.append("LIFERAY_LXC_DXP_MAIN_DOMAIN absent -- lxcConfig.dxpMainDomain() "
                 "cannot resolve Liferay: %s" % env)

if not svc.get("extra_hosts"):
    fails.append("extra_hosts absent -- the extension cannot resolve the project host")

if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_DOMAINS=")]:
    fails.append("LIFERAY_LXC_DXP_DOMAINS absent: %s" % env)

# LDM-#1928: the extension needs BOTH config trees, and LDM forwarded
# LIFERAY_ROUTES_CLIENT_EXTENSION out of LCP.json while mounting nothing at it,
# so generated OAuth2 credentials could never reach the extension.
#
# LDM-#1944 changed where the answer lives: LDM now SETS both variables, to
# paths inside the single anchored mount, overriding the declaration. So the
# pairing is checked between the variables and the mount.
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
        fails.append("%s=%s is outside the mounted tree at %s (LDM-#1944)"
                     % (var, value, anchor_target))

ext_value = declared.get("LIFERAY_ROUTES_CLIENT_EXTENSION", "")
if ext_value and not ext_value.endswith("/%s" % name):
    fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION=%s is not this extension's "
                 "own subtree (expected to end /%s)" % (ext_value, name))
if declared.get("LIFERAY_ROUTES_DXP", "").endswith("/%s" % name):
    fails.append("LIFERAY_ROUTES_DXP points at the per-extension tree rather "
                 "than the shared dxp one: %s" % declared)

deps = svc.get("depends_on") or {}
dep_names = deps if isinstance(deps, (list, tuple)) else list(deps)
if not [d for d in dep_names if "liferay" in str(d)]:
    fails.append("the extension does not wait for Liferay, so it reads an "
                 "empty config tree at start (LDM-#1928): %s" % deps)
elif isinstance(deps, dict):
    cond = (deps.get("liferay") or {}).get("condition")
    if cond != "service_healthy":
        fails.append("the extension waits on liferay with condition %r, not "
                     "service_healthy (LDM-#1928)" % cond)

liferay = services.get("liferay")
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
    print("ERROR: " + f)
sys.exit(1 if fails else 0)
'@
    $cxSvcCheck | Out-File -FilePath "cxsvc-check.py" -Encoding ascii
    & $VENV_PYTHON "cxsvc-check.py" $cxSvcName $cxSvcId
    if ($LASTEXITCODE -ne 0) {
        throw "Client-extension service definition is wrong (LDM-#1918)."
    }
    # LDM-#1911: everything above is a compose-generation fact, and that was
    # not enough. PR #1919 shipped a mount that satisfied every compose-level
    # check this suite had and broke the container at runtime; it was found by
    # an external team running it for real, not here. The negative assertion
    # above pins that ONE path, which protects against the exact repeat and
    # nothing else.
    #
    # So look inside the container. One build, one run, no Liferay boot and no
    # dependencies: if any mount hides the extension's own code, its app.cjs is
    # gone. Measured both ways before being committed.
    $cxSvcService = & $VENV_PYTHON -c "import pathlib, sys, yaml; c = yaml.safe_load(pathlib.Path('docker-compose.yml').read_text()); s = c.get('services') or {}; print(next((k for k in s if k.endswith(sys.argv[1])), ''))" $cxSvcId
    if ([string]::IsNullOrWhiteSpace($cxSvcService)) {
        throw "Could not resolve the client-extension service name from docker-compose.yml (LDM-#1911)."
    }
    $cxSvcService = $cxSvcService.Trim()
    & docker compose build $cxSvcService 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "The client-extension service image would not build, so LDM's mounts cannot be checked against it (LDM-#1911)."
    }
    & docker compose run --rm --no-deps --entrypoint sh $cxSvcService -c 'test -f /opt/liferay/routes/app.cjs' 2>&1 | Out-Null
    $cxSvcShadowed = ($LASTEXITCODE -ne 0)
    # LDM-#2610 / #2591: everything above runs the image once and looks inside
    # it. Nothing STARTED the service as LDM declares it, so its healthcheck --
    # mapped from the readinessProbe, never healthy on an image without curl
    # (#2591) -- had never run in this suite. Started beside the running
    # portal; LDM's mapper applies a 30s interval and 60s start period, so
    # 120s covers the first check. Recorded here and thrown after the cleanup
    # below, as $cxSvcShadowed is. Parity with the bash half.
    $cxSvcHealth = "not started"
    $cxSvcHealthDetail = ""
    if (-not $cxSvcShadowed) {
        $cxSvcUpRaw = & docker compose up -d --no-deps $cxSvcService 2>&1
        if ($LASTEXITCODE -ne 0) {
            $cxSvcHealthDetail = ($cxSvcUpRaw | ConvertTo-LdmText)
        }
        else {
            $cxSvcContainer = (& docker compose ps -q $cxSvcService 2>$null | Select-Object -First 1)
            for ($i = 0; $i -lt 24; $i++) {
                $cxSvcHealth = (& docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' $cxSvcContainer 2>$null | ConvertTo-LdmText).Trim()
                if (-not $cxSvcHealth) { $cxSvcHealth = "missing" }
                if ($cxSvcHealth -ceq "healthy" -or $cxSvcHealth -ceq "none" -or $cxSvcHealth -ceq "missing") { break }
                Start-Sleep -Seconds 5
            }
            if ($cxSvcHealth -cne "healthy") {
                $cxSvcHealthDetail = (& docker inspect -f '{{json .State.Health}}' $cxSvcContainer 2>&1 | ConvertTo-LdmText)
            }
        }
    }
    # LDM-#2747 / LDM-#2743: three checks against the running extension,
    # recorded here and thrown after the cleanup below, as $cxSvcShadowed is.
    # Parity with the bash half.
    $cxSvcExtraFail = ""
    if ($cxSvcHealth -ceq "healthy") {
        # LDM-#2747: on an HTTP project the extension reaches Liferay by the
        # Liferay container's name; the JWKS answers only when both the address
        # and Liferay's valid-hosts entry hold.
        $cxSvcDxp = ((& docker exec $cxSvcContainer printenv COM_LIFERAY_LXC_DXP_MAINDOMAIN 2>$null) | ConvertTo-LdmText).Trim()
        if ($cxSvcDxp -cne "${PROJECT_NAME}:8080") {
            $cxSvcExtraFail = "the extension's COM_LIFERAY_LXC_DXP_MAINDOMAIN is '$cxSvcDxp', not '${PROJECT_NAME}:8080', so it cannot reach Liferay on an HTTP project (LDM-#2747)."
        }
        else {
            # Retried: earlier sections restart Liferay, and right after a
            # restart the portal answers before /o/oauth2 is registered, with
            # a 404 (observed in CI). Parity with the bash half.
            $jwks = ""
            for ($i = 0; $i -lt 24; $i++) {
                $jwks = ((& docker exec $cxSvcContainer wget -qO- "http://$cxSvcDxp/o/oauth2/jwks" 2>$null) | ConvertTo-LdmText)
                if ($jwks.Contains('"keys"')) { break }
                Start-Sleep -Seconds 5
            }
            if (-not $jwks.Contains('"keys"')) {
                $cxSvcExtraFail = "the extension could not fetch Liferay's JWKS from http://$cxSvcDxp/o/oauth2/jwks within 120s (LDM-#2747)."
            }
            else {
                Write-Verdict "[SUCCESS] The extension reaches Liferay at $cxSvcDxp and fetches its JWKS: the address and the valid host both hold (LDM-#2747)."
            }
        }

        # LDM-#2743: re-deploying the zip rebuilds and recreates THIS container
        # only, once Liferay has re-published its routes, and never Liferay.
        if (-not $cxSvcExtraFail) {
            $cxSvcOldImage = (& docker compose images -q $cxSvcService 2>$null | Select-Object -First 1)
            $lrBefore = ((& docker inspect -f '{{.State.StartedAt}}' $PROJECT_NAME 2>$null) | ConvertTo-LdmText).Trim()
            $cxBefore = ((& docker inspect -f '{{.State.StartedAt}}' $cxSvcContainer 2>$null) | ConvertTo-LdmText).Trim()
            Get-Date | Out-File -FilePath "cxsvc-build/$cxSvcName/redeploy-marker.txt" -Encoding ascii
            Remove-Item -Force "$cxSvcName.zip" -ErrorAction SilentlyContinue
            & $VENV_PYTHON -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" $cxSvcName "cxsvc-build/$cxSvcName"
            $redeployOut = ((& $LDM_CMD -y deploy . "$cxSvcName.zip" 2>&1) | ConvertTo-LdmText)
            $cxSvcContainer = (& docker compose ps -q $cxSvcService 2>$null | Select-Object -First 1)
            $lrAfter = ((& docker inspect -f '{{.State.StartedAt}}' $PROJECT_NAME 2>$null) | ConvertTo-LdmText).Trim()
            $cxAfter = ((& docker inspect -f '{{.State.StartedAt}}' $cxSvcContainer 2>$null) | ConvertTo-LdmText).Trim()
            if (-not $redeployOut.Contains("Rebuilding and recreating '$cxSvcService'")) {
                $cxSvcExtraFail = "re-deploying the zip: 'ldm deploy' did not say it was recreating '$cxSvcService' (LDM-#2743)."
            }
            elseif ((-not $cxAfter) -or ($cxAfter -ceq $cxBefore)) {
                $cxSvcExtraFail = "re-deploying the zip did not recreate the extension's container (LDM-#2743)."
            }
            elseif ($lrAfter -cne $lrBefore) {
                $cxSvcExtraFail = "re-deploying the zip restarted Liferay too ($lrBefore -> $lrAfter) (LDM-#2743)."
            }
            else {
                $orderCheck = @'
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
'@
                $orderCheck | Out-File -FilePath "cxsvc-order.py" -Encoding ascii
                $orderOut = ((& $VENV_PYTHON "cxsvc-order.py" $cxAfter "routes/default/$cxSvcName" 2>&1) | ConvertTo-LdmText)
                if ($LASTEXITCODE -ne 0) {
                    $cxSvcExtraFail = "re-deploying the zip: $orderOut (LDM-#2743)."
                }
                else {
                    Write-Verdict "[SUCCESS] Re-deploying the zip recreated only '$cxSvcService', after Liferay re-published its routes; Liferay was not restarted (LDM-#2743)."
                }
                Remove-Item -Force "cxsvc-order.py" -ErrorAction SilentlyContinue
            }
            if ($cxSvcExtraFail) {
                Write-Verdict "--- what 'ldm deploy' said ---`n$redeployOut`n--- end ---"
            }
            $cxSvcNewImage = (& docker compose images -q $cxSvcService 2>$null | Select-Object -First 1)
            if ($cxSvcOldImage -and ($cxSvcOldImage -cne $cxSvcNewImage)) {
                & docker rmi -f $cxSvcOldImage 2>&1 | Out-Null
            }
        }

        # LDM-#2743: 'ldm wait' restarts an extension that started before
        # Liferay last wrote its routes. Staged by touching the tree inside
        # Liferay, as its owner, which is what a re-publish does to it.
        if (-not $cxSvcExtraFail) {
            & docker exec $PROJECT_NAME sh -c "find /opt/liferay/routes/default/$cxSvcName -type f -exec touch {} +" 2>&1 | Out-Null
            $waitOut = ((& $LDM_CMD wait . --timeout 600 2>&1) | ConvertTo-LdmText)
            $waitAgain = ((& $LDM_CMD wait . --timeout 600 2>&1) | ConvertTo-LdmText)
            if (-not $waitOut.Contains("Restarting '$cxSvcService'")) {
                $cxSvcExtraFail = "'ldm wait' did not restart '$cxSvcService', which started before its routes were last written (LDM-#2743)."
                Write-Verdict "--- what 'ldm wait' said ---`n$waitOut`n--- end ---"
            }
            elseif ($waitAgain.Contains("Restarting '")) {
                $cxSvcExtraFail = "a second 'ldm wait' restarted an extension again, so the check does not settle (LDM-#2743)."
                Write-Verdict $waitAgain
            }
            else {
                Write-Verdict "[SUCCESS] 'ldm wait' restarted the extension that started before its routes, and a second wait left it alone (LDM-#2743)."
            }
        }
    }
    # LDM-#2084: ask compose for the image ID BEFORE removing the container.
    #
    # This used to be `docker rmi -f "${cxSvcService}:latest"`, which targets a
    # name compose has never produced: it builds `<project>-<service>`, so the
    # real image is `ldm-smoke-test-<PORT>-syntheticsvc:latest`. The rmi matched
    # nothing on every run, and the redirect swallowed the failure. The shell
    # half had the identical bug.
    #
    # The ID is taken from compose rather than rebuilt from parts, because the
    # rebuilding is what broke -- compose changed `_` to `-` between v1 and v2.
    $cxSvcImageId = (& docker compose images -q $cxSvcService 2>$null | Select-Object -First 1)
    & docker compose rm -fsv $cxSvcService 2>&1 | Out-Null
    if ($cxSvcImageId) {
        & docker rmi -f $cxSvcImageId 2>&1 | Out-Null
    }
    if ($cxSvcShadowed) {
        throw "The extension's own code at /opt/liferay/routes is not visible inside its container -- an LDM mount is shadowing the application (LDM-#1911)."
    }
    if ($cxSvcHealth -cne "healthy") {
        if ($cxSvcHealthDetail) { Write-Verdict $cxSvcHealthDetail }
        throw "The client-extension service's health is '$cxSvcHealth', not healthy, within 120s (LDM-#2610/#2591)."
    }
    if ($cxSvcExtraFail) {
        throw $cxSvcExtraFail
    }
    Write-Verdict "[SUCCESS] The client-extension service started beside the portal and passed the healthcheck LDM mapped from its readinessProbe, on an image without curl (LDM-#2610/#2591)."
    Write-Verdict "[SUCCESS] Client-extension service: routes anchored at /etc/liferay/lxc/routes with both trees addressed inside it (not over the app), domain supplied, host resolvable, and the extension's own /opt/liferay/routes code still visible inside the running container (LDM-#1911/#1918/#1944)."
    Remove-Item -Recurse -Force "cxsvc-build", "$cxSvcName.zip", "cxsvc-check.py" -ErrorAction SilentlyContinue

    # LDM-#1987/#1969: no two services may publish the same host port.
    #
    # A COMPOSE-LEVEL assertion, and its absence is why LDM-#1969 survived four
    # attempted fixes. Nothing in this suite read the generated port mappings;
    # the only signal was a container failing to bind, which happens in the
    # `extras` section and reads as a Docker error rather than a compose
    # defect.
    #
    # Deliberately general rather than client-extension specific: Docker cannot
    # bind one host port twice for ANY pair of services.
    #
    # Parity with the LDM-#1987 block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying no two services publish the same host port (LDM-#1987/#1969)..."
    @'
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
        print("ERROR: host port %s is published by %s" % (port, ", ".join(sorted(set(names)))))
    sys.exit(1)

print("  %d distinct host port(s) published, no duplicates." % len(seen))
sys.exit(0)
'@ | Out-File -FilePath "portdup-check.py" -Encoding ascii
    & $VENV_PYTHON "portdup-check.py"
    if ($LASTEXITCODE -ne 0) {
        Remove-Item -Force "portdup-check.py" -ErrorAction SilentlyContinue
        throw "Two services publish the same host port; the second container cannot bind (LDM-#1987/#1969)."
    }
    Remove-Item -Force "portdup-check.py" -ErrorAction SilentlyContinue
    Write-Verdict "[SUCCESS] No two services publish the same host port (LDM-#1987/#1969)."

    # LDM-#1944: the pairing -- does the directory Liferay CREATES match the
    # one LDM MOUNTS? This is the assertion that was missing, and its absence
    # is why the issue survived four wrong diagnoses: every check looked at
    # one side of the boundary only.
    #
    # Phrased as a SUBSET rule rather than equality: every directory Liferay
    # publishes must be one LDM mounted. That catches the mismatch whatever
    # the naming convention turns out to be.
    #
    # Parity with the LDM-#1944 pairing block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying Liferay's routes directories are the ones LDM mounted (LDM-#1944)..."
    $pairingRoutes = Join-Path (Join-Path $LDM_WORKSPACE $PROJECT_NAME) "routes/default"
    $pairingWaited = 0
    while ($pairingWaited -lt 180) {
        $found = Get-ChildItem -Path $pairingRoutes -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -ne "dxp" }
        if ($found) { break }
        Start-Sleep -Seconds 5
        $pairingWaited += 5
    }
    $pairingPublished = @(Get-ChildItem -Path $pairingRoutes -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -ne "dxp" } | ForEach-Object { $_.Name } | Sort-Object)

    if ($pairingPublished.Count -eq 0) {
        Write-Verdict "[WARNING] SKIPPED (not run): Liferay published no per-extension routes directory within ${pairingWaited}s. Nothing to pair against, so LDM-#1944 was NOT verified on this run."
    } else {
        $pairingMounted = @(& $VENV_PYTHON -c @"
import pathlib, yaml
# LDM-#1944: which per-extension directory each service is ADDRESSED at.
#
# This used to split mount sources on '/routes/default/'. Since the mount is
# anchored AT routes/default that yields nothing -- the source IS that path --
# so the check was trivially satisfiable. On Windows it was worse than useless:
# the source came from str(spec).split(':')[0], which on 'C:/Users/...' is the
# drive letter 'C', so the set was always empty, nothing was ever compared and
# the assertion passed silently (LDM-#2031).
#
# Reading the variable is also STRICTER than reading the mount: it checks what
# the extension is actually TOLD, not merely what is visible to it. Under the
# anchored mount everything below routes/default is visible, so a mount-only
# check cannot distinguish right from wrong at all.
#
# Parity with PAIRING_PY in verify_e2e_refactor.sh, which was rewritten this
# way first; this half kept the superseded version.
ANCHOR = '/etc/liferay/lxc/routes'
compose = yaml.safe_load(pathlib.Path('docker-compose.yml').read_text())
names = set()
for svc in (compose.get('services') or {}).values():
    # The anchor must be present, or the variable below names a path inside a
    # mount that does not exist. split(':')[-1] takes the CONTAINER side, so it
    # is unaffected by a Windows drive letter on the host side.
    anchored = [
        spec for spec in (svc.get('volumes') or [])
        if str(spec.get('target') if isinstance(spec, dict)
               else str(spec).split(':')[-1]) == ANCHOR
    ]
    if not anchored:
        continue
    for entry in svc.get('environment') or []:
        key, _, value = str(entry).partition('=')
        if key != 'LIFERAY_ROUTES_CLIENT_EXTENSION':
            continue
        if not value.startswith(ANCHOR + '/'):
            continue
        leaf = value[len(ANCHOR) + 1:].strip('/')
        if leaf and leaf != 'dxp':
            names.add(leaf)
print('\n'.join(sorted(names)))
"@)
        $pairingUnmounted = @($pairingPublished | Where-Object { $pairingMounted -notcontains $_ })
        if ($pairingUnmounted.Count -gt 0) {
            throw ("Liferay published routes directories that LDM does not mount (LDM-#1944). Liferay created: " +
                ($pairingPublished -join ' ') + " | LDM addressed: " + ($pairingMounted -join ' ') +
                " | Unmounted: " + ($pairingUnmounted -join ' ') +
                ". The extension reads a real, empty, readable directory while Liferay fills a different one beside it." +
                " Liferay names it from projectName in the extension's client-extension-config.json, NOT from the LCP.json id.")
        }
        Write-Verdict ("[SUCCESS] Every routes directory Liferay published (" + ($pairingPublished -join ' ') + ") is one LDM points an extension at, inside the anchored mount (LDM-#1944).")
    }

    # LDM-#1928: the host side. Docker creates a missing bind-mount source as
    # an empty root-owned directory, so a subtree LDM never scaffolds is one
    # nothing can write to.
    Write-Host ">> Verifying the routes tree is scaffolded on the host (LDM-#1928)..."
    foreach ($d in @("routes/default/dxp", "routes/default/$cxSvcName")) {
        if (-not (Test-Path $d)) {
            throw "Routes subtree '$d' was not created, so Docker will auto-create it as an empty root-owned directory (LDM-#1928/#1917)."
        }
    }
    Write-Verdict "[SUCCESS] Routes tree scaffolded on the host: routes/default/dxp and routes/default/$cxSvcName (LDM-#1928)."

    # LDM-#1928/#1923: the fixture above declares NO LCP.json, so 'ext["env"]'
    # is empty and '_extension_routes_mounts' takes its 'or' fallback every
    # time. The constants happen to be right, so every assertion passes -- and
    # the DERIVED branch, which is the one a real extension actually takes, has
    # never once been executed by this suite.
    #
    # That is the shape of failure this file exists to stop. LDM-#1911 shipped
    # because the fixture was 'FROM alpine' with nothing at /opt/liferay/routes,
    # so the mount that broke a live container could not be observed here; an
    # external team found it instead. A fixture that declares nothing cannot
    # observe a derivation that only fires when something is declared.
    #
    # So: a second extension that declares both trees at NON-standard paths. If
    # the code silently used the constants, the mounts below would carry
    # /etc/liferay/lxc/... and these assertions fail. The composer's own
    # docstring records why this matters -- "an extension that declares nothing
    # still gets the constant, so the constant can still be wrong a fourth
    # time".
    #
    # Compose generation only: no build and no run. The derivation is a
    # compose-level fact, and the runtime half is already covered above.
    #
    # Parity with the LDM-#1944 override block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying LDM OVERRIDES the routes paths an extension declares (LDM-#1944)..."
    $cxDerivName = "derived-svc"
    # LDM-#1944: a real extension carries TWO identifiers and they differ --
    # the LCP.json id drops the hyphens the directory keeps. Liferay names the
    # routes tree from projectName; mounting the id binds a directory it never
    # writes to. Declaring them differently is what lets the assertion tell
    # them apart.
    $cxDerivId = "derivedsvc"
    $cxDerivDxp  = "/opt/custom/lxc/dxp-tree"
    $cxDerivExt  = "/opt/custom/lxc/ext-tree"
    Remove-Item -Recurse -Force "cxderiv-build", "$cxDerivName.zip" -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path "cxderiv-build/$cxDerivName" -Force | Out-Null
    @"
${cxDerivName}:
    .serviceAddress: ${cxDerivName}:8080
    name: Derived Routes CX
    type: microservice
${cxDerivName}-oauth:
    name: Derived Routes CX OAuth
    type: oAuthApplicationHeadlessServer
    .serviceAddress: localhost:8080
    .serviceScheme: http
    scopes:
        - Liferay.Headless.Admin.User.everything
"@ | Out-File -FilePath "cxderiv-build/$cxDerivName/client-extension.yaml" -Encoding ascii
    # The declaration under test. A real client extension carries exactly this
    # pair and reads both -- the paths here are deliberately NOT the constants.
    @"
{
    "id": "${cxDerivId}",
    "memory": 512,
    "env": {
        "LIFERAY_ROUTES_DXP": "${cxDerivDxp}",
        "LIFERAY_ROUTES_CLIENT_EXTENSION": "${cxDerivExt}"
    }
}
"@ | Out-File -FilePath "cxderiv-build/$cxDerivName/LCP.json" -Encoding ascii
    # LDM-#1944: what the Liferay CX build emits, carrying BOTH identifiers.
    # Liferay reads projectName from here, publishes it as the
    # ext.lxc.liferay.com/projectName label, and resolves the routes directory
    # from that label.
    @"
{
    "com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~${cxDerivName}": {
        "projectId": "${cxDerivId}",
        "projectName": "${cxDerivName}"
    }
}
"@ | Out-File -FilePath "cxderiv-build/$cxDerivName/$cxDerivName.client-extension-config.json" -Encoding ascii
    @'
FROM alpine
CMD ["sleep", "3600"]
'@ | Out-File -FilePath "cxderiv-build/$cxDerivName/Dockerfile" -Encoding ascii

    & $VENV_PYTHON -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', sys.argv[2])" $cxDerivName "cxderiv-build/$cxDerivName"
    Log-AndRun "Deploying derived-routes CX" $LDM_CMD "-y deploy . $cxDerivName.zip"
    & $LDM_CMD -y run . --no-up --no-seed 2>&1 | Out-Null

    @'
import sys
import pathlib

import yaml

name, dxp_target, ext_target = sys.argv[1], sys.argv[2], sys.argv[3]
project_name = sys.argv[4]
compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith(name)), None)
if svc is None:
    print("ERROR: no compose service for the '%s' client extension." % name)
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
# was right while each tree was mounted at its own leaf, and is wrong now: a
# leaf bind mount resolves its source inode once, at container-create time,
# and Liferay recreates routes/default/<projectName> after that. LDM owns the
# layout, so honouring a declared path points the extension at nothing.
#
# Still the sharpest test here: the only extension in this suite that declares
# anything at all, so a version that quietly resumed honouring the declaration
# would pass every other assertion.
declared = {}
for entry in env:
    key, _, value = str(entry).partition("=")
    if key in ("LIFERAY_ROUTES_DXP", "LIFERAY_ROUTES_CLIENT_EXTENSION"):
        declared[key] = value

for target in (dxp_target, ext_target):
    if [v for v in vols if v.endswith(":" + target)]:
        fails.append("mounted at the LCP.json-declared path %s. Since "
                     "LDM-#1944 the mount is anchored at %s and LDM sets the "
                     "variables instead: %s" % (target, ANCHOR, vols))

for constant in ("/etc/liferay/lxc/dxp-metadata", "/etc/liferay/lxc/ext-init-metadata"):
    if [v for v in vols if v.endswith(":" + constant)]:
        fails.append("mounted at the old constant %s, which nothing addresses "
                     "any more (LDM-#1944): %s" % (constant, vols))

anchor_mounts = [v for v in vols if v.endswith(":" + ANCHOR)]
if not anchor_mounts:
    fails.append("no mount at %s, so neither config tree resolves "
                 "(LDM-#1944): %s" % (ANCHOR, vols))
elif not [v for v in anchor_mounts
          if v[: -len(":/etc/liferay/lxc/routes")].endswith("/routes/default")]:
    fails.append("the anchored mount is not routes/default -- a leaf goes "
                 "stale, and `routes` itself would expose every other virtual "
                 "instance: %s" % anchor_mounts)

for var, was in (
    ("LIFERAY_ROUTES_DXP", dxp_target),
    ("LIFERAY_ROUTES_CLIENT_EXTENSION", ext_target),
):
    value = declared.get(var)
    if not value:
        fails.append("%s is not set: %s" % (var, env))
    elif value == was:
        fails.append("%s is still the LCP.json-declared %s. LDM must override "
                     "it, because nothing is mounted there (LDM-#1944)."
                     % (var, was))
    elif not value.startswith(ANCHOR + "/"):
        fails.append("%s=%s is outside the anchored mount at %s (LDM-#1944)"
                     % (var, value, ANCHOR))

# LDM-#1944's first half, unchanged: the subtree is named from projectName,
# NOT the LCP.json id. Using the id names a directory Liferay never writes to,
# and it does not fail loudly.
ext_value = declared.get("LIFERAY_ROUTES_CLIENT_EXTENSION", "")
if ext_value.startswith(ANCHOR + "/"):
    leaf = ext_value[len(ANCHOR) + 1 :].strip("/")
    if leaf == name:
        fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION uses the LCP.json id %r "
                     "instead of the projectName %r (LDM-#1944)"
                     % (name, project_name))
    elif leaf != project_name:
        fails.append("LIFERAY_ROUTES_CLIENT_EXTENSION points at %r, but "
                     "Liferay publishes under the projectName %r (LDM-#1944)"
                     % (leaf, project_name))

for f in fails:
    print("ERROR: %s" % f)
sys.exit(1 if fails else 0)
'@ | Out-File -FilePath "cxderiv-check.py" -Encoding ascii
    & $VENV_PYTHON "cxderiv-check.py" $cxDerivId $cxDerivDxp $cxDerivExt $cxDerivName
    if ($LASTEXITCODE -ne 0) {
        throw "The anchored routes mount is wrong for an extension that declares its own paths (LDM-#1944)."
    }
    Write-Verdict "[SUCCESS] LDM overrides the extension's declared routes paths ($cxDerivDxp, $cxDerivExt) and addresses both trees inside the anchored routes/default mount, under the projectName (LDM-#1944)."
    Remove-Item -Recurse -Force "cxderiv-build", "$cxDerivName.zip", "cxderiv-check.py" -ErrorAction SilentlyContinue

    # LDM-#1928: a CUSTOM service is part of the project too. Nothing in this
    # suite exercised custom_containers at all, so the branch shipped unverified.
    Write-Host ">> Verifying a custom service joins the shared config space (LDM-#1928)..."
    @'
import json
import pathlib

meta_path = pathlib.Path("meta")
meta = json.loads(meta_path.read_text())
meta["custom_containers"] = [
    {"service_name": "synthetic-custom", "image": "alpine:latest"}
]
meta_path.write_text(json.dumps(meta))
'@ | Out-File -FilePath "custom-meta.py" -Encoding ascii
    & $VENV_PYTHON "custom-meta.py"
    & $LDM_CMD -y run . --no-up --no-seed 2>&1 | Out-Null

    @'
import pathlib
import sys

import yaml

compose = yaml.safe_load(pathlib.Path("docker-compose.yml").read_text())
services = compose.get("services") or {}
svc = next((v for k, v in services.items() if k.endswith("synthetic-custom")), None)
if svc is None:
    print("ERROR: no compose service for the custom container.")
    sys.exit(1)

fails = []
vols = svc.get("volumes") or []
# LDM-#1973/#1944: a custom service is UNCHANGED by the client-extension
# anchoring. It is an arbitrary third-party image, so everything LDM adds to it
# stays additive, and `dxp` is not the directory Liferay recreates.
if not [v for v in vols if ":/etc/liferay/lxc/dxp-metadata" in v]:
    fails.append("a custom service gets no routes mount: %s" % vols)

env = svc.get("environment") or []
if not [e for e in env if e.startswith("LIFERAY_LXC_DXP_MAIN_DOMAIN=")]:
    fails.append("LIFERAY_LXC_DXP_MAIN_DOMAIN absent from a custom service: %s" % env)

if not svc.get("extra_hosts"):
    fails.append("extra_hosts absent from a custom service")

deps = svc.get("depends_on") or {}
if not [d for d in (deps if isinstance(deps, (list, tuple)) else list(deps))
        if "liferay" in str(d)]:
    fails.append("a custom service does not wait for Liferay: %s" % deps)

for f in fails:
    print("ERROR: %s" % f)
sys.exit(1 if fails else 0)
'@ | Out-File -FilePath "custom-check.py" -Encoding ascii
    & $VENV_PYTHON "custom-check.py"
    if ($LASTEXITCODE -ne 0) {
        throw "A custom service is missing the shared config space (LDM-#1928)."
    }
    Remove-Item -Force "custom-meta.py", "custom-check.py" -ErrorAction SilentlyContinue
    Write-Verdict "[SUCCESS] Custom service joins the shared config space: routes mounted, LXC domain supplied, host resolvable, waits for Liferay (LDM-#1928)."

    Write-Host ">> Verifying snapshot manifest lists the extensions it claims (LDM-#1573)..."
    # LDM-#1573: has_cx and cx_list scanned DIFFERENT directory sets -- has_cx
    # looked in cx/, deploy/ and the build dir, cx_list only in the build dir.
    # A project whose extensions live in osgi/client-extensions/ therefore
    # produced a manifest claiming includes_client_extensions "true" with
    # client_extensions "". The published AICA package still has that shape.
    #
    # Non-vacuous BECAUSE of the CX deploy above: it leaves
    # osgi/client-extensions/$cxName.zip staged, precisely the directory the
    # old cx_list did not scan. Without that file both fields read
    # false-and-empty, agree trivially, and prove nothing. Confirmed both ways
    # against a real 'ldm snapshot' before landing: with the archive the
    # manifest reads true/"synthetic-cx.zip", without it false/"".
    #
    # --files-only skips the database dump: this asserts a filesystem scan, and
    # a dump would add minutes and a database dependency for nothing.
    Log-AndRun "Snapshot for manifest consistency" $LDM_CMD "-y snapshot . -n cx-manifest-check --files-only"

    $snapMeta = Get-ChildItem -Path "snapshots" -Recurse -Filter "meta" -ErrorAction SilentlyContinue |
        Sort-Object FullName | Select-Object -Last 1
    if (-not $snapMeta) {
        Get-ChildItem "snapshots" -ErrorAction SilentlyContinue | Out-String | Write-Host
        throw "No snapshot manifest was produced (LDM-#1573)."
    }

    & $VENV_PYTHON -c @"
import json, sys
m = json.load(open(sys.argv[1]))
inc = str(m.get('includes_client_extensions', '')).lower()
lst = str(m.get('client_extensions', '') or '')
assert inc == 'true', 'includes_client_extensions is %r, but a CX is staged' % inc
assert sys.argv[2] in lst, 'client_extensions is %r and omits %r' % (lst, sys.argv[2])
"@ $snapMeta.FullName "$cxName.zip"
    if ($LASTEXITCODE -ne 0) {
        Get-Content $snapMeta.FullName | Select-String "client_extensions" | Out-String | Write-Host
        throw "Snapshot manifest claims client extensions it does not list (LDM-#1573). Manifest: $($snapMeta.FullName)"
    }
    Write-Verdict "[SUCCESS] Snapshot manifest lists the client extension it claims (LDM-#1573)."

    # LDM-#2042: wait for the tree, at the end of the section, after every
    # client-extension deploy.
    #
    # This assertion used to sit beside the umask check, immediately after the
    # health wait, announcing "Expected the dxp tree once the healthcheck
    # curled /c/portal/layout". That is not when Liferay publishes. Measured
    # on Windows: LDM scaffolds routes/default/dxp at 18:36, and Liferay
    # writes the four com.liferay.lxc.dxp.* files into it at 18:52 -- three
    # minutes AFTER the synthetic extension was deployed, in the same minute
    # as the derived-routes one.
    #
    # That coincidence was read as "the deploy triggers publication". It does
    # not: the Fedora 44 report finds all four files 81 lines BEFORE its first
    # CX deploy, and a vanilla Fedora project with no extension at all
    # publishes them during boot. What is established is that publication
    # happens during boot and that Windows is later than Linux. The trigger
    # is not established, and asserting after the deploys is correct either
    # way -- which is why this placement stands.
    #
    # The check therefore skipped on every Windows run, and that skip was
    # investigated three times as a platform defect before anyone read the
    # timestamps. Linux and macOS passed throughout -- equally misplaced, and
    # lucky.
    #
    # A wait is right HERE, where it is waiting on the event that matters, and
    # was wrong where it was: from the health wait the gap is sixteen minutes,
    # which is not a timeout to hold a suite open for.
    $fsPermRoutes = Join-Path (Join-Path $LDM_WORKSPACE $PROJECT_NAME) "routes"
    $fsPermWaited = 0
    while ($fsPermWaited -lt 180) {
        if (@(Get-ChildItem -Recurse -File -LiteralPath $fsPermRoutes -ErrorAction SilentlyContinue).Count -gt 0) { break }
        Start-Sleep -Seconds 5
        $fsPermWaited += 5
    }

    # LDM-#1946 / LDM-#1944: the modes that actually landed on disk.
    #
    # Third and last layer of the LDM-#1944 assertion, and the only one that
    # looks at a real file:
    #
    #   1. a unit test asserts LDM emits a umask granting other-read
    #   2. the /proc check above asserts Tomcat HONOURED it
    #   3. this asserts the resulting files are actually readable
    #
    # Layers 1 and 2 can both pass while the filesystem quietly discards the
    # mode, which is the whole of LDM-#1946.
    #
    # Whether this runs on Windows is decided by the probe, not asserted here.
    # NTFS ACLs are not POSIX modes, so it very likely skips -- but that has
    # not been measured, and the sh half's equivalent assumption turned out to
    # be wrong for macOS: Docker Desktop rewrites OWNERSHIP, not the mode bits,
    # so a container writing at umask 0027 really does leave 640 on an APFS
    # host. Let the probe answer it.
    #
    # A skip is announced, never counted as a pass -- reporting a pass here
    # would relocate LDM-#1946's defect into this script.
    #
    # Parity with the LDM-#1944/#1946 block in verify_e2e_refactor.sh.
    Write-Host ">> Verifying the published config trees are readable on disk (LDM-#1944/#1946)..."
    # LDM-#2026: the probe goes to the container base64-encoded, not as a
    # literal `sh -c '...'` argument.
    #
    # Windows PowerShell 5.1 does not escape the double quotes inside an
    # argument bound for a native command, so docker.exe's own parser
    # re-split this script at its quote boundaries and `sh` got a truncated
    # `-c` payload -- the trailing words becoming positional parameters,
    # which is why $0 was `for`:
    #
    #   for: line 6: syntax error: unexpected end of file (expecting "}")
    #
    # pwsh 7 passes it intact, and CI's one PowerShell 5.1 job runs this
    # file's helper unit tests rather than this file, so the pipeline was
    # green throughout. Base64 removes the class rather than this instance:
    # the argument reaching docker.exe carries no quote, newline, `$` or `&`
    # for any parser to act on.
    #
    # The `r strip is load-bearing. A CRLF checkout would otherwise decode to
    # a script `sh` rejects, failing in a way indistinguishable from the bug
    # above.
    $fsPermProbe = @'
probe=/w/.ldm-mode-probe
: > "$probe" 2>/dev/null || exit 3
chmod 640 "$probe" 2>/dev/null
back=$(stat -c "%a" "$probe" 2>/dev/null)
rm -f "$probe"
[ "$back" != "640" ] && { echo "NOHONOUR $back"; exit 0; }
bad=""
seen=0
for f in $(find /w -type f 2>/dev/null); do
    seen=$((seen + 1))
    m=$(stat -c "%a" "$f" 2>/dev/null)
    [ "$((0$m & 0004))" -eq 0 ] && bad="$bad $m:$f"
done
echo "SEEN $seen BAD$bad"
'@
    $fsPermB64 = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes(($fsPermProbe -replace "`r", ""))
    )
    $fsPermStat = & docker run --rm -v "${fsPermRoutes}:/w" alpine sh -c "echo $fsPermB64 | base64 -d | sh" 2>&1 | ConvertTo-LdmText

    # The probe runs inside a container so the mode semantics are the mount's
    # own, not Windows'. It is the same question either way: does a chmod here
    # survive a read-back.
    if ($fsPermStat -cmatch 'NOHONOUR\s+(\S*)') {
        Write-Verdict "[WARNING] SKIPPED (not run): this filesystem does not honour chmod -- probed 640, read back '$($Matches[1])'."
        Write-Verdict "[WARNING] exFAT/FAT32 mounted 'noowners' behave this way, as does NTFS in general. The LDM-#1944 file-mode assertion was NOT evaluated on this run."
    }
    elseif ($fsPermStat -cmatch 'SEEN\s+(\d+)\s+BAD(.*)') {
        $fsPermSeen = [int]$Matches[1]
        $fsPermBad = $Matches[2].Trim()
        if ($fsPermBad) {
            throw ("Liferay published config files a client extension cannot read (LDM-#1944): $fsPermBad. catalina.sh defaults UMASK to 0027 (files 640); LDM sets UMASK=0022 so these land 644 -- if they are 640 the override did not take.")
        }
        if ($fsPermSeen -eq 0) {
            # LDM-#2042: a bare "no files" skip has now happened on three
            # consecutive Windows runs while Linux and macOS report four
            # published files, and it does not say WHICH of two very
            # different things is true:
            #
            #   the probe cannot see them -- it looks through a SECOND
            #   container, and on Docker Desktop a Windows-filesystem bind
            #   mount need not surface one container's writes to another
            #   promptly. That is a defect in this check.
            #
            #   they are not there -- Liferay's writes are not reaching the
            #   host at all. That is a defect in the product, and it means a
            #   client extension on Windows cannot read the OAuth credentials
            #   Liferay generates for it.
            #
            # Counting from the host directly separates them, costs nothing,
            # and records the answer in the report rather than requiring
            # someone to stage a boot by hand afterwards.
            $fsPermHostSeen = @(Get-ChildItem -Recurse -File -LiteralPath $fsPermRoutes -ErrorAction SilentlyContinue).Count
            if ($fsPermHostSeen -gt 0) {
                Write-Verdict "[WARNING] SKIPPED (not run): the container probe found no files under routes/, but the host has $fsPermHostSeen. The files exist; this check cannot see them through a second container's bind mount (LDM-#2042). The LDM-#1944 file-mode assertion was NOT evaluated -- the defect is in this check, not in LDM."
            } else {
                Write-Verdict "[WARNING] SKIPPED (not run): no files under routes/ after ${fsPermWaited}s, from inside a container OR on the host, with every client extension in this run already deployed. Liferay publishes the dxp tree during boot, so by here it should exist -- its absence means Liferay's published config is not reaching the host, and a client extension could not read it either (LDM-#2042)."
            }
        } else {
            Write-Verdict "[SUCCESS] All $fsPermSeen published config file(s) under routes/ are readable by a client extension (LDM-#1944/#1946)."
        }
    }
    else {
        throw "Could not probe the routes filesystem for LDM-#1944/#1946. Output was: $fsPermStat"
    }

    # LDM-#2154: parity with the bash half. The three assertions above walk
    # this tree and never read it -- scaffolding (#1928), mount anchoring
    # (#1944) and readability (#1946) all passed against a tree whose domain
    # was wrong, measured 2026-10-13 on a project configured
    # `--host-name aica-e2e.demo` that published `localhost:8080`.
    #
    # The check is the same shared module the bash half runs, so the two
    # cannot drift (LDM-#1982).
    Write-Host ">> Verifying WHAT Liferay published into the dxp tree, not just that it exists (LDM-#2154)..."
    # Captured BEFORE any pipeline: $LASTEXITCODE is the verdict (0 asserted,
    # 1 disagreement, 2 nothing to evaluate) and must be read from the native
    # call itself, not from whatever a pipeline ended with.
    $dxpDomainRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "check_published_dxp_domain.py") (Join-Path $LDM_WORKSPACE $PROJECT_NAME) 2>&1
    $dxpDomainRc = $LASTEXITCODE
    $dxpDomainText = $dxpDomainRaw | ConvertTo-LdmText
    foreach ($dxpLine in ($dxpDomainText -split "`n")) {
        if ($dxpLine.Trim()) { Write-Verdict $dxpLine.TrimEnd() }
    }
    if ($dxpDomainRc -eq 0) {
        Write-Verdict "[SUCCESS] The portal published the configured host name into routes/default/dxp (LDM-#2154)."
    }
    elseif ($dxpDomainRc -eq 3) {
        Write-Verdict "[WARNING] SKIPPED (not run): the published DXP domain was NOT evaluated -- see the reason above. This is not a pass."
    }
    elseif ($dxpDomainRc -eq 1) {
        throw "The portal published a DXP main domain that is not the host name LDM was configured with (LDM-#2154). The values are recorded above."
    }
    else {
        # Not a product verdict: the check itself did not run. `python` exits 2
        # when it cannot open the checker, and the first execution of this call
        # site reported exactly that as SKIPPED (LDM-#2135 shape).
        throw "The published-domain check could not run (exit $dxpDomainRc). The LDM-#2154 assertion was NOT evaluated, and this is not a skip."
    }

    # LDM-#2169: the suite has booted Liferay many times and never read what
    # LDM recorded ABOUT the boot. Four of five startup milestones matched
    # nothing in a real 2026.q3.7 log and the suite could not have noticed --
    # the same shape as LDM-#2154, where three assertions walked the dxp tree
    # without reading it.
    #
    # Asserted from startup-status.json, which LDM writes on EVERY boot,
    # rather than from the --benchmark output: an assertion that only runs
    # under a flag is one more thing that silently does not run (LDM-#2135).
    #
    # LDM-#2172: the same file must carry 'docker_allocation', the figures the
    # heap was sized from. cmd_wait reads them with every exception suppressed,
    # so a broken seam writes null silently; the checker demands them of a
    # ready boot. Parity with the bash half.
    Write-Verdict ">> Verifying LDM recorded the phases of the boot it just performed (LDM-#2169)..."
    $phasesRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "check_startup_phases.py") (Join-Path $LDM_WORKSPACE $PROJECT_NAME) 2>&1
    $phasesRc = $LASTEXITCODE
    $phasesText = $phasesRaw | ConvertTo-LdmText
    foreach ($phaseLine in ($phasesText -split "`n")) {
        if ($phaseLine.Trim()) { Write-Verdict $phaseLine.TrimEnd() }
    }
    if ($phasesRc -eq 0) {
        Write-Verdict "[SUCCESS] LDM recorded a decomposable startup phase breakdown (LDM-#2169), with the Docker allocation beside it (LDM-#2172)."
    }
    elseif ($phasesRc -eq 3) {
        Write-Verdict "[WARNING] SKIPPED (not run): the startup phases were NOT evaluated -- see the reason above. This is not a pass."
    }
    elseif ($phasesRc -eq 1) {
        throw "LDM did not record usable startup phases, or the Docker allocation, for this boot (LDM-#2169/#2172). What it did record is listed above."
    }
    else {
        throw "The startup-phase check could not run (exit $phasesRc). The LDM-#2169 assertion was NOT evaluated, and this is not a skip."
    }

    } # LDM-#1975 end section: boundary (2 of 2)

    # LDM-#1975 section: extras -- portal patch overlay, non-ASCII naming, shared
    # database and shared search. Each of these boots or rebuilds another stack,
    # which is where most of the suite's wall-clock time goes.
    if (Test-SectionEnabled "extras") {
    # LDM-#2730/#2731: 'ldm restart --apply' regenerates the configuration the
    # way 'ldm run' does and recreates the containers, keeping what the user
    # wrote below the portal-ext.properties user-section marker. First in this
    # section because the patch checks below recreate the containers anyway,
    # and before the patch overlay exists. Parity with the bash half.
    Write-Host ">> Verifying 'ldm restart --apply' keeps the portal-ext user section (LDM-#2730/#2731)..."
    $applyLine = "ldm.e2e.user.section.kept=port-$TEST_PORT"
    Add-Content -Path "files/portal-ext.properties" -Encoding ascii -Value @("", "# >>> ldm: user section (LDM does not edit below this line) <<<", $applyLine)
    $applyLrBefore = ((& docker inspect -f '{{.State.StartedAt}}' $PROJECT_NAME 2>$null) | ConvertTo-LdmText).Trim()
    $applyOut = ((& $LDM_CMD -y restart . --apply 2>&1) | ConvertTo-LdmText)
    $applyRc = $LASTEXITCODE
    $applyFail = ""
    if ($applyRc -ne 0) {
        $applyFail = "'ldm restart --apply' exited $applyRc"
    }
    elseif (-not ((Get-Content "files/portal-ext.properties") -ccontains $applyLine)) {
        $applyFail = "the user-section line was removed from files/portal-ext.properties"
    }
    elseif (((& docker inspect -f '{{.State.StartedAt}}' $PROJECT_NAME 2>$null) | ConvertTo-LdmText).Trim() -ceq $applyLrBefore) {
        $applyFail = "Liferay's container was not recreated"
    }
    else {
        # The image copies /mnt/liferay/files into /opt/liferay as it starts.
        $applySeen = $false
        for ($i = 0; $i -lt 30; $i++) {
            $inside = ((& docker exec $PROJECT_NAME cat /opt/liferay/portal-ext.properties 2>$null) | ConvertTo-LdmText) -split "`r?`n"
            if ($inside -ccontains $applyLine) { $applySeen = $true; break }
            Start-Sleep -Seconds 2
        }
        if (-not $applySeen) {
            $applyFail = "the recreated Liferay does not have the user-section line in /opt/liferay/portal-ext.properties"
        }
    }
    if ($applyFail) {
        Write-Verdict "--- what 'ldm restart --apply' said ---`n$applyOut`n--- end ---"
        throw "$applyFail (LDM-#2730/#2731)."
    }
    Write-Verdict "[SUCCESS] 'ldm restart --apply' regenerated the configuration, recreated Liferay, and kept the portal-ext user section (LDM-#2730/#2731)."

    Set-ProgressPhase 61 "Portal patch overlay"
    Write-Host ">> Verifying Portal Patch Overlay (#1264)..."
    # The patch JAR is SYNTHETIC and deliberately inert: a valid OSGi bundle
    # with a unique Bundle-SymbolicName, no Import-Package, no Export-Package
    # and no activator, so OSGi resolves it and it then does nothing. Its name
    # matches no real core JAR, so it REPLACES nothing and cannot alter
    # Liferay's behaviour -- it is purely additive and carries a marker file
    # that makes its presence unambiguous.
    #
    # That also buys a free assertion: copy_patches_into() probes each patch for
    # upstream existence and refuses a JAR that is not already in the image,
    # because a patch whose target was removed upstream is a sharper problem
    # than a merely stale one. So the synthetic JAR must be REFUSED without
    # --force-portal-patches and applied with it. Both directions are checked.
    #
    # The sidecar manifest is written explicitly rather than letting LDM create
    # it: load_or_create_sidecar() stamps 'introduced_in' with the CURRENT tag
    # on first sight, which would mask a regression in classify_version_change().
    #
    # NOTE: the mode-600 case from #1264 -- where docker cp preserved a host
    # file's POSIX mode and Liferay (uid 1000) could not read the result -- is
    # asserted in the .sh script only. Windows has no POSIX file modes, so
    # _world_readable()'s trigger condition cannot be reproduced from here. The
    # readability check inside the container is still made, since that runs in
    # Linux regardless of the host.
    $patchJarName = "ldm-verify-noop-patch.jar"
    $patchDir = "portal-patches"
    $containerPortal = "/opt/liferay/osgi/portal"
    $patchTarget = "$containerPortal/$patchJarName"

    $patchTag = & $VENV_PYTHON -c "import json;print(json.load(open('meta',encoding='utf-8')).get('tag',''))"

    # Read the container name from meta rather than reusing a variable from
    # elsewhere in this script. PowerShell resolves an undefined variable to
    # $null WITHOUT erroring, so a wrong name here does not fail loudly -- it
    # silently produces `docker exec  ls -la ...`, where docker takes the next
    # token as the container and reports "No such container: ls". Every
    # assertion below then fails for a reason unrelated to the feature. That is
    # exactly what happened on the first Windows run of this block.
    $patchContainer = & $VENV_PYTHON -c "import json;print(json.load(open('meta',encoding='utf-8')).get('container_name',''))"
    if ([string]::IsNullOrWhiteSpace($patchContainer)) {
        throw "Portal patch check could not determine the container name from meta."
    }
    Remove-Item -Recurse -Force $patchDir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $patchDir | Out-Null

    & $VENV_PYTHON -c @"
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
"@ "$patchDir/$patchJarName"

    & $VENV_PYTHON -c @"
import json, sys
json.dump({'jira': 'LDM-1264', 'introduced_in': sys.argv[1],
           'max_version': None, 'fail_on_mismatch': False},
          open(sys.argv[2], 'w', encoding='utf-8'), indent=2)
"@ "$patchTag" "$patchDir/$patchJarName.json"

    $patchHostSha = (Get-FileHash -Algorithm SHA256 -Path "$patchDir/$patchJarName").Hash.ToLower()
    $patchOk = $true

    # 1. Absent upstream => must be refused without --force-portal-patches.
    & $LDM_CMD -y restart . --force-recreate *> $null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[ERROR] a patch absent from $containerPortal was applied without --force-portal-patches." -ForegroundColor Red
        $patchOk = $false
    }

    # 2. With the flag it applies.
    Log-AndRun "Applying portal patch" $LDM_CMD "-y restart . --force-recreate --force-portal-patches"

    & docker exec $patchContainer test -f $patchTarget *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] patch JAR not present at $patchTarget inside the container." -ForegroundColor Red
        & docker exec $patchContainer ls -la $containerPortal 2>&1 | Select-Object -First 5 | Write-Host
        $patchOk = $false
    } else {
        # Content must match exactly -- a truncated or empty copy would still
        # satisfy a bare existence check.
        $patchInSha = (& docker exec $patchContainer sha256sum $patchTarget 2>$null) -split '\s+' | Select-Object -First 1
        if ($patchInSha -ne $patchHostSha) {
            Write-Host "[ERROR] patch JAR content differs inside the container." -ForegroundColor Red
            Write-Host "   host:      $patchHostSha"
            Write-Host "   container: $patchInSha"
            $patchOk = $false
        }

        # The #1264 silent failure: readable by Liferay's uid, not merely present.
        & docker exec -u 1000 $patchContainer test -r $patchTarget *> $null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] patch JAR is not readable by uid 1000 -- OSGi would fail to resolve it while the container still booted healthy (#1264)." -ForegroundColor Red
            & docker exec $patchContainer ls -l $patchTarget 2>&1 | Select-Object -First 2 | Write-Host
            $patchOk = $false
        }
    }

    # 3. --force-recreate replaces the container; the patch must survive it.
    if ($patchOk) {
        Log-AndRun "Re-creating with patches" $LDM_CMD "-y restart . --force-recreate --force-portal-patches"
        & docker exec $patchContainer test -f $patchTarget *> $null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] patch JAR was dropped by 'restart --force-recreate' (#1264)." -ForegroundColor Red
            $patchOk = $false
        }
    }

    Remove-Item -Recurse -Force $patchDir -ErrorAction SilentlyContinue

    if ($patchOk) {
        Write-Verdict "[SUCCESS] Portal patch overlay verified (refused without --force, applied and readable with it, survives --force-recreate)."
    } else {
        throw "Portal patch overlay verification failed."
    }

    Set-ProgressPhase 65 "Naming, shared modes and labels"
    Write-Host ">> Verifying non-ASCII project naming (#1307 / #1308 / #1321)..."
    # Design intent: the project metadata records the name the user chose,
    # VERBATIM, while Docker receives a transcoded ASCII name. Both halves are
    # asserted. Checking only the Docker name would pass even if the real name
    # were being destroyed on the way in; checking only the metadata would pass
    # even if Compose were handed a name it cannot use.
    #
    # This file must remain PURE ASCII -- enforced by the 'Check PowerShell
    # ASCII Encoding' pre-commit hook -- so every test name is built from
    # explicit codepoints rather than written literally. That is also
    # self-documenting: the codepoint is the thing under test.
    #
    #   Zolc          U+017B U+00F3 U+0142 U+0107. Every character is
    #                 non-ASCII: the #1307 case, where the sanitized name came
    #                 out EMPTY and Compose refused to start. U+0142 (stroked
    #                 l) is #1308 -- NFKD cannot decompose it, so before the
    #                 explicit mapping it vanished and "Zolc" became "Zoc".
    #   Kaesespaetzle German umlauts EXPAND to "ae" rather than being stripped.
    #   Duoc          Vietnamese stacked diacritics.
    #
    # Windows matters disproportionately here: this is where the console is not
    # reliably UTF-8 (see #1309), so a name that survives on Linux can still be
    # mangled on the way through PowerShell.
    $namingCases = @(
        @{ Raw = [string]::Join('', [char]0x017B, [char]0x00F3, [char]0x0142, [char]0x0107)
           Docker = "Zolc" },
        @{ Raw = [string]::Join('', [char]0x004B, [char]0x00E4, [char]0x0073, [char]0x0065,
                                    [char]0x0073, [char]0x0070, [char]0x00E4, [char]0x0074,
                                    [char]0x007A, [char]0x006C, [char]0x0065)
           Docker = "Kaesespaetzle" },
        @{ Raw = [string]::Join('', [char]0x0110, [char]0x01B0, [char]0x1EE3, [char]0x0063)
           Docker = "Duoc" }
    )

    # Projects are created in a NESTED sub-directory, deliberately.
    #
    # find_dxp_roots() scans with iterdir(), i.e. exactly one level deep, so a
    # project at <workspace>\naming-<port>\<name> cannot be found by the
    # directory scan -- it is reachable only through the global registry. That
    # makes this block assert two things at once: that the name survives
    # round-trip, and that the project was actually REGISTERED (LDM-#1324).
    #
    # Flattening these into $LDM_WORKSPACE would make the assertion pass off
    # the one-level scan alone and silently stop testing registration, which is
    # the defect this suite found on Windows in the first place.
    #
    # Names are prefixed so they cannot collide with a real project. The prefix
    # is ASCII and passes through sanitize_id() unchanged, so the expected
    # Docker name is derived rather than guessed.
    $namingPrefix = "test-naming-"
    $namingWorkdir = Join-Path $LDM_WORKSPACE "naming-$TEST_PORT"
    Remove-Item -Recurse -Force $namingWorkdir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $namingWorkdir | Out-Null

    $namingOk = $true
    $namingPrevious = Get-Location

    foreach ($case in $namingCases) {
        # $raw is the name under test; $projName is what is actually created.
        $raw = $namingPrefix + $case.Raw
        $expected = $namingPrefix + $case.Docker
        $projDir = Join-Path $namingWorkdir $raw

        # Pre-clean per the #1302 pattern: a leftover project makes LDM
        # reconfigure rather than provision, which is the path that hangs
        # rather than failing.
        # Invoke-Cleanup splits on spaces, so the name must NOT be quoted here
        # -- quotes would be passed through as literal characters. Safe
        # because every test name above is a single word.
        Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"

        # --no-up so nothing boots, --no-seed so no ~1GB archive is fetched;
        # the name is resolved long before either matters.
        Set-Location $namingWorkdir
        & $LDM_CMD -y init "$raw" --no-up --no-seed *> $null
        $initExit = $LASTEXITCODE
        Set-Location $namingPrevious

        if ($initExit -ne 0) {
            Write-Host "[ERROR] 'ldm init $raw' failed with exit $initExit." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        $metaPath = Join-Path $projDir "meta"
        if (-not (Test-Path $metaPath)) {
            Write-Host "[ERROR] no meta written for '$raw'; expected $metaPath." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # The metadata half. 'meta' is JSON, so the name is stored escaped
        # ("\u017b..." escapes) -- it must be PARSED, not string-matched, or the
        # assertion silently compares against the escape sequence rather than
        # the character it denotes.
        $meta = Get-Content -Raw -Path $metaPath -Encoding UTF8 | ConvertFrom-Json
        $metaOk = $true
        foreach ($key in @("project_name", "container_name", "liferay_container_name")) {
            if ($meta.$key -cne $raw) {
                Write-Host "[ERROR] meta['$key'] is '$($meta.$key)', expected the verbatim name." -ForegroundColor Red
                $metaOk = $false
            }
        }
        if (-not $metaOk) {
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # The Docker half. #1307 added the explicit top-level 'name:'; without
        # it Compose derives the project name from the directory and refuses to
        # start on a non-ASCII one.
        $composePath = Join-Path $projDir "docker-compose.yml"
        $nameLine = Select-String -Path $composePath -Pattern '^name:' | Select-Object -First 1
        if ($null -eq $nameLine) {
            Write-Host "[ERROR] docker-compose.yml has no top-level 'name:' key (#1307)." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }
        $composeName = ($nameLine.Line -split ':', 2)[1].Trim()
        if ([string]::IsNullOrWhiteSpace($composeName)) {
            Write-Host "[ERROR] Compose project name is empty -- the #1307 failure exactly." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }
        # -cne: case-sensitive. PowerShell's default comparisons are
        # case-INSENSITIVE, so -ne would accept 'zolc' for 'Zolc' and quietly
        # stop testing the transcoding's casing.
        if ($composeName -cne $expected) {
            Write-Host "[ERROR] Compose project name is '$composeName', expected '$expected'." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }
        $asciiOnly = -not ($composeName.ToCharArray() | Where-Object { [int]$_ -gt 127 })
        if (-not $asciiOnly) {
            Write-Host "[ERROR] Compose project name '$composeName' is not ASCII; Docker will reject it." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # LDM must report the REAL name back to the user, not the transcoded
        # one -- keeping both is the entire point.
        #
        # Asserted against `list --json`, never the rendered table. --json
        # bypasses the table and colour formatting entirely (#1093) and emits
        # UTF-8 JSON, whereas the table is a presentation layer: box-drawing
        # characters, ANSI colour, and column widths that truncate. Regex-
        # matching that output means the assertion depends on the console code
        # page, which on Windows PowerShell 5.1 is not reliably UTF-8. Same
        # principle already applied to `meta` above: parse the data, do not
        # string-match a rendering of it.
        $listJson = (& $LDM_CMD list --json 2>$null | Out-String)
        $listed = $null
        try {
            $listed = $listJson | ConvertFrom-Json
        } catch {
            Write-Host "[ERROR] 'ldm list --json' did not return parseable JSON for '$raw'." -ForegroundColor Red
            Write-Host $listJson
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # The entry key has varied between 'project' and 'name'; accept either
        # rather than pinning the assertion to one and failing for the wrong
        # reason if it changes.
        $listedNames = @($listed | ForEach-Object {
            if ($null -ne $_.project) { $_.project } elseif ($null -ne $_.name) { $_.name }
        })
        if ($listedNames -cnotcontains $raw) {
            Write-Host "[ERROR] 'ldm list --json' does not report '$raw'." -ForegroundColor Red
            Write-Host ("         reported: " + ($listedNames -join ", "))
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # LDM-#1351: `ldm info` must report the name APPLIED to each thing --
        # the Provisioned Containers block exists to be pasted into
        # `docker logs`/`docker exec`, and it used to print the verbatim
        # metadata values, offering names Docker cannot resolve. Asserted on the
        # command's OUTPUT, which is the contract a user consumes and the half
        # the file-level assertions cannot see. No boot needed.
        $infoOut = (& $LDM_CMD info $raw 2>&1 | ConvertTo-LdmText)

        # LDM-#1452 / LDM-#1484: this assertion depends on the name surviving
        # to the console, and it took two wrong diagnoses to find out where it
        # was being lost.
        #
        # It was first read as a console problem. [Console]::OutputEncoding and
        # PYTHONUTF8 were already set here; LDM-#1465 added `chcp 65001` as the
        # remaining console layer. The v2.19.0-pre.1 run had ALL THREE in effect
        # and still flattened the names, which ruled the console out entirely.
        #
        # The cause was LDM's own stdout encoder: on Windows it defaulted to the
        # ANSI code page, so every line took an ASCII fallback that rewrote
        # the accented names as "????". Fixed in LDM-#1484 by reconfiguring
        # stdout to UTF-8
        # in cli.main(). `ldm list --json` passed throughout both runs, which is
        # what proved the data was intact and only the rendering was broken.
        #
        # The guard below therefore probes what `ldm` EMITS, not what PowerShell
        # decodes -- see LDM-#1486. It still skips visibly rather than silently:
        # an assertion that quietly stops running is what LDM-#1383 and the
        # "refusing to skip silently" guards elsewhere here exist to prevent.
        # LDM-#1486: this used to round-trip $raw through
        # [Console]::OutputEncoding, which the script sets to UTF-8 at the top.
        # It therefore always succeeded and reported "this console can carry
        # the name" no matter what `ldm` could emit -- so it could never fire
        # for the failure it was written to guard, and gave false reassurance
        # that a passing run proved something about encoding.
        #
        # LDM-#1484 established where the flattening actually happens: in what
        # the child process ENCODES, not what PowerShell decodes. So ask the
        # child. `ldm list --json` is asserted above to contain the verbatim
        # name, and it is a separate code path from the rendered table, so a
        # mismatch here isolates the console rather than the product.
        $consoleCarriesName = $true
        try {
            $probe = (& $LDM_CMD list --json 2>$null | Out-String)
            if ($probe -notmatch [regex]::Escape($raw)) { $consoleCarriesName = $false }
        } catch {
            $consoleCarriesName = $false
        }

        if (-not $consoleCarriesName) {
            Write-Verdict "[WARNING] Skipping the verbatim-name check for '$raw': this console cannot represent it (LDM-#1452)."
            Write-Verdict "          'ldm list --json' above already asserted the name is stored and reported correctly."
        } elseif ($infoOut -notmatch [regex]::Escape($raw)) {
            Write-Host "[ERROR] 'ldm info $raw' does not show the verbatim project name." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        # Parsed in Python for parity with the bash script and to keep the
        # assertion identical across platforms.
        & $VENV_PYTHON -c @"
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
"@ $raw $expected $infoOut
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] 'ldm info $raw' reported names that are not in effect." -ForegroundColor Red
            $namingOk = $false
            Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
            continue
        }

        Write-Verdict "   [OK] $raw -> $expected"
        Invoke-Cleanup $LDM_CMD "-y rm $raw --delete"
    }

    Remove-Item -Recurse -Force $namingWorkdir -ErrorAction SilentlyContinue

    if ($namingOk) {
        Write-Verdict "[SUCCESS] Non-ASCII project naming verified (metadata verbatim, Docker transcoded)."
    } else {
        throw "Non-ASCII project naming verification failed."
    }

    # LDM-#1513: everything above runs `init --no-up --no-seed` -- the block
    # says so itself, "the name is resolved long before either matters". True
    # for what it proves, and it is exactly why LDM-#1512 shipped: the bug only
    # appears once a VOLUME is written.
    #
    # meta keeps the name VERBATIM and Docker gets the transcoded one
    # (#1307/#1308), so the raw name in meta is the transcoded one in the
    # daemon. snapshot/volumes.py used the metadata value directly, addressed a
    # volume that does not exist, created an empty one, and the seed never
    # reached the volume Liferay mounts -- a readiness timeout twenty lines
    # after the real warning.
    #
    # The name is built from codepoints, not written literally: this file must
    # stay pure ASCII for Windows PowerShell 5.1 (check-powershell-ascii). Same
    # idiom as $namingCases above. Zolc is the sharpest case -- U+0142 is the
    # atomic codepoint NFKD cannot decompose.
    #
    # CI-only: it costs minutes, and the manual round pays that per platform.
    # Never skipped silently.
    Write-Host ">> Verifying a non-ASCII project actually boots (LDM-#1513)..."
    if ($env:GITHUB_ACTIONS -ne "true") {
        Write-Verdict "[WARNING] Skipped: CI-only. Booting costs minutes, and the config-level"
        Write-Verdict "          naming assertions above already ran on this platform."
    } else {
        $naRaw  = "naming-boot-" + [string]::Join('', [char]0x017B, [char]0x00F3, [char]0x0142, [char]0x0107)
        $naSafe = "naming-boot-Zolc"
        $naDir  = Join-Path $LDM_WORKSPACE $naRaw
        # LDM-#1553: [int] is load-bearing. $TEST_PORT is a string, and
        # PowerShell's + concatenates when the left operand is a string -- so
        # this produced "80825", above the 65535 ceiling, and the only
        # boot-level check the ps1 has was running with an invalid port.
        $naPort = [int]$TEST_PORT + 5
        $naOk   = $true

        Invoke-Cleanup $LDM_CMD "-y rm $naRaw --delete"
        Remove-Item -Recurse -Force $naDir -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Force -Path $naDir | Out-Null

        # LDM-#1545: --info unmasks UI.detail, which is suppressed by default and
        # is where provisioning narrates itself ("Ensuring global database
        # service is running...", "Initializing ... container..."). Without it
        # the captured log says almost nothing about the step that failed.
        $naLog = Join-Path $naDir "boot.log"
        Push-Location $naDir
        & $LDM_CMD -y run "$naRaw" --port $naPort --info *> $naLog
        $naRc = $LASTEXITCODE
        Pop-Location

        if ($naRc -ne 0) {
            Write-Host "[ERROR] booting the non-ASCII project exited $naRc." -ForegroundColor Red
            $naOk = $false
        }

        # 1. The LDM-#1512 signature: a sync warning that is the real cause,
        #    twenty lines before the timeout that looks unrelated.
        if ($naOk -and (Select-String -Path $naLog -SimpleMatch "Failed to sync volume" -Quiet)) {
            Write-Host "[ERROR] volume sync failed for a non-ASCII project (LDM-#1512)." -ForegroundColor Red
            Select-String -Path $naLog -SimpleMatch "Failed to sync volume" | ForEach-Object { Write-Host $_ }
            $naOk = $false
        }

        # 2. Docker holds the TRANSCODED volumes. An empty or absent one is
        #    what addressing the wrong name produced.
        if ($naOk) {
            foreach ($suffix in @("data", "state")) {
                $vol = "$naSafe-$suffix"
                $found = & docker volume ls --format "{{.Name}}" 2>$null | Where-Object { $_ -eq $vol }
                if (-not $found) {
                    Write-Host "[ERROR] expected volume $vol does not exist." -ForegroundColor Red
                    $naOk = $false
                }
            }
        }

        # 3. Liferay reached ready -- what actually failed when the seed was
        #    stranded on the host.
        if ($naOk -and -not (Select-String -Path $naLog -Pattern "Liferay ready|is responding to HTTP" -Quiet)) {
            Write-Host "[ERROR] Liferay did not come up for a non-ASCII project." -ForegroundColor Red
            $naOk = $false
        }

        # 3a. LDM-#1893: `ldm wait` had NO end-to-end coverage at all, despite
        #     owning the only HTTP probe in the codebase and having had its URL
        #     resolution changed twice (LDM-#1223 to follow the target node,
        #     LDM-#1891 to allow an override). Both landed on unit tests alone.
        #
        #     Hung off this project rather than booting another: `ldm wait`
        #     needs a genuinely ready Liferay, because it polls container and
        #     log readiness before it ever reaches the HTTP probe. Must run
        #     BEFORE the `ldm stop` below.
        if ($naOk) {
            $waitLog = Join-Path $naDir "wait.log"
            & $LDM_CMD -y wait "$naRaw" --timeout 120 *> $waitLog
            if ($LASTEXITCODE -ne 0) {
                Write-Host "[ERROR] 'ldm wait' failed against a ready project (LDM-#1223)." -ForegroundColor Red
                Get-Content $waitLog -Tail 20 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
                $naOk = $false
            }
        }

        # 3b. LDM-#1891: --probe-url must REPLACE the derived URL, not be
        #     ignored. Pointed somewhere nothing listens, so it fails closed:
        #     without the override the probe would reach the real project and
        #     succeed, and the assertion would pass while proving nothing.
        #
        #     Literal .Contains, not -match: the URL has dots, which -match
        #     treats as wildcards, and -match is case-insensitive by default
        #     (LDM-#1855, LDM-#1860).
        if ($naOk) {
            $probeOut = (& $LDM_CMD -y wait "$naRaw" --probe-url "http://127.0.0.1:1" --timeout 30 2>&1 | ConvertTo-LdmText)
            $probeRc = $LASTEXITCODE
            if ($probeRc -eq 0) {
                Write-Host "[ERROR] 'ldm wait --probe-url http://127.0.0.1:1' succeeded -- the override was ignored (LDM-#1891)." -ForegroundColor Red
                $naOk = $false
            } elseif (-not $probeOut.Contains("http://127.0.0.1:1")) {
                Write-Host "[ERROR] the failure did not name the supplied --probe-url (LDM-#1891)." -ForegroundColor Red
                Write-Host $probeOut
                $naOk = $false
            }
        }

        # 4. `ldm stop` must resolve the container. workspace/utils.py had the
        #    same bug: it looked up the verbatim name the daemon does not hold.
        if ($naOk) {
            & $LDM_CMD -y stop "$naRaw" *> $null
            $stillUp = & docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -eq $naSafe }
            if ($stillUp) {
                Write-Host "[ERROR] 'ldm stop' left the non-ASCII container running (LDM-#1512)." -ForegroundColor Red
                $naOk = $false
            }
        }

        # LDM-#1545: dump the captured output on EVERY failure, not only a
        # non-zero exit. A missing volume or a container that outlived `ldm stop`
        # reported nothing but the verdict, and the log is the only evidence of
        # what the boot did. Emitted before the cleanup below deletes the file.
        if (-not $naOk) {
            Write-Host "--- non-ASCII boot.log (last 80 lines) ---"
            Get-Content $naLog -Tail 80 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
            Write-Host "--- end non-ASCII boot.log ---"
        }

        Invoke-Cleanup $LDM_CMD "-y rm $naRaw --delete"
        Remove-Item -Recurse -Force $naDir -ErrorAction SilentlyContinue

        if ($naOk) {
            Write-Verdict "[SUCCESS] A non-ASCII project boots: transcoded volumes present, Liferay ready, stop resolves the container."
        } else {
            throw "Non-ASCII boot verification failed."
        }
    }


    Write-Host ">> Verifying shared database mode (#1359 / #1354 / #1361)..."
    # Every assertion is derivable from `init --no-up --no-seed`, so this boots
    # nothing and costs seconds.
    #
    # It exists because the combination was completely broken and no unit test
    # noticed: the composer tests set database_mode in META, which both call
    # sites read, while the CLI flag lands in ARGS, which only one read. The two
    # then disagreed inside one run -- no database service was emitted, yet the
    # liferay service still declared depends_on for it -- so compose refused the
    # file for every project.
    #
    # The project name is capitalised deliberately: the derived database name is
    # lowercased (#1354) because PostgreSQL folds an unquoted CREATE DATABASE,
    # and an all-lowercase fixture would assert nothing about that.
    $sharedDbName = "TestSharedDb"
    $sharedDbWorkdir = Join-Path $env:LDM_WORKSPACE "shareddb-$TEST_PORT"
    Remove-Item -Recurse -Force $sharedDbWorkdir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $sharedDbWorkdir -Force | Out-Null
    $sharedDbOk = $true

    Invoke-Cleanup $LDM_CMD "-y rm $sharedDbName --delete"

    Push-Location $sharedDbWorkdir
    try {
        & $LDM_CMD -y init $sharedDbName --no-up --no-seed --database-mode shared --db postgresql *> $null
        $sharedDbRc = $LASTEXITCODE
    } finally {
        Pop-Location
    }

    $sharedDbDir = Join-Path $sharedDbWorkdir $sharedDbName
    if ($sharedDbRc -ne 0) {
        # The #1359 signature: compose refuses a file whose liferay service
        # depends on a database service shared mode deliberately did not emit.
        Write-Host "[ERROR] 'ldm init --database-mode shared' failed with exit $sharedDbRc." -ForegroundColor Red
        $sharedDbOk = $false
    } else {
        $composePath = Join-Path $sharedDbDir "docker-compose.yml"
        $metaPath = Join-Path $sharedDbDir "meta"
        $propsPath = Join-Path $sharedDbDir "files/portal-ext.properties"

        # Parsed in Python rather than PowerShell: 5.1 has no YAML reader, and
        # the meta name is JSON-escaped so a string match would compare against
        # the escape sequence (the same trap the naming block documents).
        & $VENV_PYTHON -c @"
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
            'service %r depends on undefined service %r -- docker compose will refuse this file (#1359)'
            % (name, dep)
        )

meta = json.load(open(meta_path, encoding='utf-8'))
assert meta.get('database_mode') == 'shared', (
    'meta database_mode is %r, expected shared -- later commands will resolve the mode from defaults (#1359)'
    % (meta.get('database_mode'),)
)

url = ''
for line in open(props_path, encoding='utf-8'):
    if line.startswith('jdbc.default.url'):
        url = line.split('=', 1)[1].strip()
        break
assert url, 'no jdbc.default.url written'
assert 'liferay-db-global' in url, (
    'JDBC URL %r does not target the shared cluster -- the CLI flag was not honoured (#1359)' % (url,)
)
db_part = url.rsplit('/', 1)[-1]
assert db_part == db_part.lower(), (
    'shared database name %r is not lowercase; PostgreSQL folds an unquoted CREATE DATABASE (#1354)'
    % (db_part,)
)
"@ $composePath $metaPath $propsPath
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] shared database mode produced an inconsistent project." -ForegroundColor Red
            $sharedDbOk = $false
        }
    }

    Invoke-Cleanup $LDM_CMD "-y rm $sharedDbName --delete"

    # #1361: shared mode now supports MySQL/MariaDB. This block asserts the
    # inverse of what it did between #1360 and #1361, when the combination
    # exited 1 because the only global container was postgres while the
    # MariaDB URL aimed at port 3306 of it.
    #
    # Mirrors the PostgreSQL block rather than checking exit 0 alone: an
    # accepted flag that still emitted liferay-db-global in a jdbc:mariadb://
    # URL is the #1357 defect, and an exit-code-only check would pass it.
    $sharedDbMysqlName = "$($sharedDbName)Mysql"
    Invoke-Cleanup $LDM_CMD "-y rm $sharedDbMysqlName --delete"

    Push-Location $sharedDbWorkdir
    try {
        & $LDM_CMD -y init $sharedDbMysqlName --no-up --no-seed --database-mode shared --db mysql *> $null
        $sharedDbMysqlRc = $LASTEXITCODE
    } finally {
        Pop-Location
    }

    $sharedDbMysqlDir = Join-Path $sharedDbWorkdir $sharedDbMysqlName
    if ($sharedDbMysqlRc -ne 0) {
        Write-Host "[ERROR] '--database-mode shared --db mysql' failed with exit $sharedDbMysqlRc; it is supported since #1361." -ForegroundColor Red
        $sharedDbOk = $false
    } else {
        $composePathMysql = Join-Path $sharedDbMysqlDir "docker-compose.yml"
        $metaPathMysql = Join-Path $sharedDbMysqlDir "meta"
        $propsPathMysql = Join-Path $sharedDbMysqlDir "files/portal-ext.properties"

        & $VENV_PYTHON -c @"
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
            'service %r depends on undefined service %r -- docker compose will refuse this file (#1359)'
            % (name, dep)
        )

meta = json.load(open(meta_path, encoding='utf-8'))
assert meta.get('database_mode') == 'shared', (
    'meta database_mode is %r, expected shared (#1359)' % (meta.get('database_mode'),)
)

url = ''
for line in open(props_path, encoding='utf-8'):
    if line.startswith('jdbc.default.url'):
        url = line.split('=', 1)[1].strip()
        break
assert url, 'no jdbc.default.url written'
assert url.startswith('jdbc:mariadb://'), (
    'JDBC URL %r is not a MariaDB URL; --db mysql was not honoured' % (url,)
)
assert 'liferay-db-mysql-global:3306' in url, (
    'JDBC URL %r does not target the global MySQL container -- if it names liferay-db-global it aims a MariaDB driver at the PostgreSQL container, the #1357 defect (#1361)'
    % (url,)
)
db_part = url.split('/')[-1].split('?')[0]
assert db_part == db_part.lower(), (
    'shared database name %r is not lowercase; MySQL is case-sensitive on Linux (#1354)'
    % (db_part,)
)
"@ $composePathMysql $metaPathMysql $propsPathMysql
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] shared MySQL database mode produced an inconsistent project (#1361)." -ForegroundColor Red
            $sharedDbOk = $false
        }
    }

    Invoke-Cleanup $LDM_CMD "-y rm $sharedDbMysqlName --delete"

    Remove-Item -Recurse -Force $sharedDbWorkdir -ErrorAction SilentlyContinue

    if ($sharedDbOk) {
        Write-Verdict "[SUCCESS] Shared database mode verified (valid compose, shared URL, lowercase name, PostgreSQL + MySQL)."
    } else {
        throw "Shared database mode verification failed."
    }


    # LDM-#1494 / LDM-#1499 / LDM-#1546: everything above is derivable from the
    # GENERATED CONFIG. It proves the compose file is valid and the JDBC URL
    # points at the right container, and nothing more -- until LDM-#1546 no
    # shared stack had ever been STARTED on Windows, in CI or on real hardware.
    # The headline feature of 2.19 was verified on this platform only as far as
    # "the configuration looks right", which is precisely the shape LDM-#1516
    # exists to catch, and precisely the shape that produced #1494 and #1499.
    #
    # This is a PORT of `verify_shared_db_boots` in verify_e2e_refactor.sh. It
    # boots one for real, per engine, and asserts the same three things the
    # bash check asserts.
    #
    # LDM-#1546, READ BEFORE TRUSTING A GREEN RESULT: unlike every other
    # assertion in this file, this block has never been observed running. It was
    # written on a machine with no Windows, no Docker and no ldm, so its first
    # real Windows run IS the observation -- until that run exists, a pass here
    # is untested code reporting on itself, not evidence. The project rule
    # (.agents/skills/testing-and-ci) is that E2E assertions are observed
    # passing before they are relied upon; this one is knowingly outstanding on
    # that, and says so rather than pretending otherwise.
    #
    # Translation notes -- what had to differ from the bash, and why. Everything
    # not listed here is a line-for-line translation:
    #
    #   * [int]$TEST_PORT. $TEST_PORT is a STRING in this script (see its
    #     assignment near the top), and PowerShell's `+` concatenates when the
    #     left operand is a string: `$TEST_PORT + 3` is "80823", not 8085. The
    #     bash `$((TEST_PORT + 3))` has no such trap.
    #   * The expected database name drops a bash artefact. There,
    #     `echo "$proj" | tr -c 'a-z0-9_' '_'` also transcodes the newline echo
    #     appends, so its pattern carries a trailing "_" that the real name
    #     (lportal_<proj>, see utils.shared_database_name) can never match --
    #     only the `lportal` alternative ever fires. This computes the same name
    #     without the artefact, so it can match MORE than the bash does, never
    #     less.
    #   * HTTP is probed with Invoke-WebRequest. `curl` is an alias for
    #     Invoke-WebRequest on Windows PowerShell 5.1, so curl's
    #     `-w '%{http_code}'` is unavailable: a non-2xx arrives as an exception
    #     carrying the status, and a refused connection as an exception with no
    #     Response at all, which is the bash "000" case. -TimeoutSec is added --
    #     neither curl nor Invoke-WebRequest bounds this by default, and a hung
    #     probe would burn a CI job rather than fail it.
    #   * Diagnostics go through Write-Verdict, not `Write-Host -ForegroundColor
    #     Red` as neighbouring blocks use. The bash tees every failure line into
    #     $RESULTS_FILE_TMP and Write-Verdict is this script's equivalent
    #     (LDM-#1327); Write-Host alone would keep the evidence out of the saved
    #     report, which is the LDM-#1545 failure mode this check was just fixed
    #     for.
    #   * The function returns $true/$false and the caller throws, where bash
    #     returns 1 and the caller does `|| exit 1`. Same net effect: the run
    #     ends failed. Matches Test-DockerDiskSpace above.
    #
    # CI-only, deliberately: booting two stacks costs minutes and the manual
    # round pays that per platform. Never skipped silently -- an assertion that
    # quietly stops running is what LDM-#1383 and the guards elsewhere in this
    # script exist to prevent.
    function Test-SharedDbBoots {
        param(
            [string]$Engine,
            [string]$GlobalContainer,
            [string]$Label,
            [string[]]$ListCmd
        )

        $proj = "sharedboot-$Engine-$TEST_PORT"
        $dir = Join-Path $LDM_WORKSPACE $proj
        if ($Engine -eq "mysql") {
            $bootPort = [int]$TEST_PORT + 3
        } else {
            $bootPort = [int]$TEST_PORT + 4
        }
        $ok = $true

        Invoke-Cleanup $LDM_CMD "-y rm $proj --delete"
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Force -Path $dir | Out-Null

        # LDM-#1545: --info. The default output tier says nothing about which
        # database the run resolved, so the one CI failure this check has ever
        # produced threw away the only evidence of what it did.
        $log = Join-Path $dir "boot.log"
        Push-Location $dir
        try {
            & $LDM_CMD -y run "$proj" --db $Engine --database-mode shared --port $bootPort --info *> $log
            $rc = $LASTEXITCODE
        } finally {
            Pop-Location
        }

        if ($rc -ne 0) {
            Write-Verdict "[ERROR] 'ldm run --db $Engine --database-mode shared' exited $rc."
            $ok = $false
        }

        # 1. The global container for THIS engine is running. One global per
        #    engine (LDM-#1361), provisioned lazily, so its absence means the
        #    run never reached the shared path at all.
        if ($ok) {
            $running = & docker ps --filter "name=^$GlobalContainer$" --format "{{.Names}}" 2>$null
            if (-not $running) {
                Write-Verdict "[ERROR] $GlobalContainer is not running after a shared $Label run."
                foreach ($line in (& docker ps -a --filter "name=$GlobalContainer" 2>$null)) {
                    Write-Verdict "     $line"
                }
                $ok = $false
            }
        }

        # 2. The per-project database was created INSIDE the global container.
        #    This is the assertion the config-level checks cannot make: it
        #    proves the CREATE DATABASE ran against the shared instance.
        if ($ok) {
            $expected = $proj.ToLower() -replace '[^a-z0-9_]', '_'
            # Splatted, not interpolated: `-e 'SHOW DATABASES;'` must reach
            # docker as ONE argv element, and a string built by hand would be
            # re-split on the space.
            $dbList = (& docker exec $GlobalContainer @ListCmd 2>$null) | Out-String
            if ($dbList -notmatch "$expected|lportal") {
                Write-Verdict "[ERROR] no per-project database inside $GlobalContainer."
                Write-Verdict "   expected something matching '$expected'; found:"
                foreach ($line in ($dbList -split "`r?`n")) {
                    Write-Verdict "     $line"
                }
                $ok = $false
            }
        }

        # 3. Liferay reached ready and serves HTTP -- i.e. it CONNECTED. A wrong
        #    dialect or driver fails here, and nowhere earlier.
        if ($ok -and -not (Select-String -Path $log -Pattern "Liferay ready|is responding to HTTP" -Quiet)) {
            $code = "000"
            try {
                $resp = Invoke-WebRequest -Uri "http://localhost:$bootPort" -UseBasicParsing -TimeoutSec 30
                $code = [string][int]$resp.StatusCode
            } catch {
                if ($_.Exception.Response) {
                    $code = [string][int]$_.Exception.Response.StatusCode
                }
            }
            if ($code -ne "200") {
                Write-Verdict "[ERROR] Liferay did not come up against the shared $Label (HTTP $code)."
                $ok = $false
            }
        }

        # LDM-#1545: dump the captured log on ANY failure, not just a non-zero
        # exit, and do it HERE -- the cleanup below deletes the directory the
        # log lives in, and a CI failure that discards its own evidence is what
        # #1545 was.
        if (-not $ok -and (Test-Path $log)) {
            Write-Verdict "     --- last 40 lines of $log ---"
            foreach ($line in (Get-Content $log -Tail 40)) {
                Write-Verdict "     $line"
            }
        }

        Invoke-Cleanup $LDM_CMD "-y rm $proj --delete"
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue

        if ($ok) {
            Write-Verdict "[SUCCESS] A shared $Label stack boots: global container up, project database created inside it, Liferay connected."
            return $true
        }
        Write-Verdict "[ERROR] shared $Label boot verification failed."
        return $false
    }

    Write-Host ">> Verifying shared database stacks actually boot (LDM-#1494 / LDM-#1499 / LDM-#1546)..."
    if ($env:GITHUB_ACTIONS -ne "true") {
        Write-Verdict "[WARNING] Skipped: CI-only. Booting shared stacks costs minutes, and the"
        Write-Verdict "          config-level assertions above already ran on this platform."
    } else {
        # Both engines, sequentially in one job. PostgreSQL matters at least as
        # much as MySQL: setup_global_database resolves db_type=None to
        # PostgreSQL, so it is the DEFAULT shared engine and the path most
        # shared-mode users are on. MySQL got a boot test for being new and
        # visibly unproven; Postgres escaped the same scrutiny by being older,
        # which is not evidence (LDM-#1499).
        #
        # Sequential, not parallel, and deliberately so: a mixed fleet
        # provisions both globals (see setup_global_database's docstring), so
        # running one after the other also covers them coexisting without
        # interfering.
        if (-not (Test-SharedDbBoots -Engine "mysql" -GlobalContainer "liferay-db-mysql-global" -Label "MySQL" `
                -ListCmd @("mysql", "-uroot", "-ptest", "-N", "-e", "SHOW DATABASES;"))) {
            throw "Shared MySQL boot verification failed."
        }
        if (-not (Test-SharedDbBoots -Engine "postgresql" -GlobalContainer "liferay-db-global" -Label "PostgreSQL" `
                -ListCmd @("psql", "-U", "lportal", "-d", "lportal", "-tAc", "SELECT datname FROM pg_database;"))) {
            throw "Shared PostgreSQL boot verification failed."
        }
    }


    Write-Host ">> Verifying 'ldm db start' / 'ldm db stop' (LDM-#1400)..."
    # Dead in every release up to v2.18.0-pre.4: both built
    # `docker compose -f infra-compose.yml start db`, but that file defines only
    # `traefik` -- there is no `db` service, and the global database is created
    # by a bare `docker run`. It matters because cmd_reset_admin tells shared-DB
    # users to run `ldm db start`, so LDM directed people into a command that
    # could not work.
    $dbGlobal = "liferay-db-global"
    $dbCmdOk = $true
    $dbCmdLog = Join-Path $LDM_WORKSPACE "db-cmd-${Timestamp}.log"
    New-Item -ItemType Directory -Path $LDM_WORKSPACE -Force | Out-Null

    # LDM-#1615: capture the output. Both invocations below used to run
    # `*> $null`, and UI.error writes every LDM failure message -- the message,
    # the "Details:" line and the "Tip:" line -- to STDERR (ldm_core/ui.py). So
    # the LDM-#1603 instrumentation added specifically to explain these
    # failures was discarded even when it fired, and three 'ldm db stop'
    # failures in the containerised CI matrix produced no evidence whatsoever.
    # Throwing stderr away made every occurrence undiagnosable regardless of
    # how well instrumented LDM was.
    #
    # The exit CODE is evidence in its own right, so it is reported too. Per
    # .agents/skills/ldm-architecture/SKILL.md and the paths audited in
    # LDM-#1615:
    #   3   the LDM-#1547 start/stop guard tripped (cmd_start/cmd_stop UI.die)
    #   1   cli.py's catch-all "An unexpected error occurred."
    #   124 a run_command timeout with check=True
    #   127 command not found
    #   130 interrupted
    #
    # Write-Verdict, not Write-Host: the diagnostic has to reach the durable
    # report the way the bash half's `tee -a` does, or the Windows artefact is
    # as empty as the Linux one was (LDM-#1327).
    function Write-DbCmdFailure {
        param(
            [string]$Label,
            [int]$ExitCode,
            [string]$LogPath,
            [string]$GlobalContainer
        )
        Write-Verdict "[ERROR] '$Label' exited non-zero (LDM-#1400)."
        Write-Verdict "   exit code: $ExitCode (LDM-#1615: 3=start/stop guard, 1=unexpected exception, 124=timeout, 130=interrupt)"
        Write-Verdict "   --- ldm stdout+stderr ---"
        if ((Test-Path $LogPath) -and ((Get-Item $LogPath).Length -gt 0)) {
            Get-Content $LogPath | ForEach-Object { Write-Verdict "   | $_" }
        } else {
            Write-Verdict "   | (ldm produced no output on either stream)"
        }
        $traceHome = if ($env:LDM_HOME) { $env:LDM_HOME } else { $env:USERPROFILE }
        $tracePath = Join-Path $traceHome ".ldm\last-command.log"
        Write-Verdict "   --- ldm trace log (commands it ran, and their stderr) ---"
        if (Test-Path $tracePath) {
            Get-Content $tracePath | ForEach-Object { Write-Verdict "   | $_" }
        } else {
            Write-Verdict "   | (no trace log at $tracePath)"
        }
        Write-Verdict "   --- docker's own view of $GlobalContainer ---"
        $inspectFmt = 'status={{.State.Status}} exitcode={{.State.ExitCode}} oomkilled={{.State.OOMKilled}} error={{.State.Error}} finished={{.State.FinishedAt}}'
        $inspect = docker inspect $GlobalContainer --format $inspectFmt 2>&1 | ConvertTo-LdmText
        Write-Verdict "   | $($inspect.Trim())"
    }

    & $LDM_CMD -y db start *> $dbCmdLog
    if ($LASTEXITCODE -ne 0) {
        Write-DbCmdFailure -Label "ldm db start" -ExitCode $LASTEXITCODE -LogPath $dbCmdLog -GlobalContainer $dbGlobal
        $dbCmdOk = $false
    } else {
        $running = docker ps --filter "name=^$dbGlobal$" --format "{{.Names}}"
        if ($running -notmatch $dbGlobal) {
            Write-Host "[ERROR] 'ldm db start' returned 0 but $dbGlobal is not running. A silent success is what made the original breakage hard to notice." -ForegroundColor Red
            $dbCmdOk = $false
        }
    }

    # Idempotence: a second start must succeed and must say something. A command
    # that succeeds silently is indistinguishable from one that did nothing.
    if ($dbCmdOk) {
        $dbAgain = & $LDM_CMD -y db start 2>&1 | ConvertTo-LdmText
        $dbAgainRc = $LASTEXITCODE
        if ($dbAgainRc -ne 0) {
            # LDM-#1615: a non-zero second start was previously indistinguishable
            # from output that merely lacked the phrase.
            $dbAgain | Out-File -FilePath $dbCmdLog -Encoding utf8
            Write-DbCmdFailure -Label "ldm db start (second, idempotence)" -ExitCode $dbAgainRc -LogPath $dbCmdLog -GlobalContainer $dbGlobal
            $dbCmdOk = $false
        } elseif ($dbAgain -notmatch "already running") {
            Write-Verdict "[ERROR] A second 'ldm db start' did not report the container was already running."
            # LDM-#1615: it said *something* -- show it. Asserting on output and
            # then not printing it on failure is the same blind spot the
            # discarded-stream invocations had.
            Write-Verdict "   --- what it said instead ---"
            ($dbAgain -split "`r?`n") | ForEach-Object { Write-Verdict "   | $_" }
            $dbCmdOk = $false
        }
    }

    if ($dbCmdOk) {
        # LDM-#1615: this is the invocation that has failed three times in the
        # CI matrix (v2.21.0-pre.2 debian, then the v2.21.0 tag on ubuntu, both
        # passing on a re-run with no code change). Do not discard its output.
        & $LDM_CMD -y db stop *> $dbCmdLog
        if ($LASTEXITCODE -ne 0) {
            Write-DbCmdFailure -Label "ldm db stop" -ExitCode $LASTEXITCODE -LogPath $dbCmdLog -GlobalContainer $dbGlobal
            $dbCmdOk = $false
        } else {
            $stillUp = docker ps --filter "name=^$dbGlobal$" --format "{{.Names}}"
            if ($stillUp -match $dbGlobal) {
                Write-Host "[ERROR] 'ldm db stop' returned 0 but $dbGlobal is still running." -ForegroundColor Red
                $dbCmdOk = $false
            }
        }
    }

    # LDM-#1419: leave the machine as we found it. If this check provisioned
    # the global database, remove it -- including its volume, which would
    # otherwise survive as an orphan (see #1414).
    #
    # LDM-#1615: this runs BEFORE the verdict and OUTSIDE it, unconditionally.
    # It used to be nested inside the success branch below, so a FAILED
    # verification leaked the container and its volume -- and a failed run is
    # precisely when the machine most needs putting back, since the operator is
    # about to re-run. The bash half has always done it unconditionally
    # (verify_e2e_refactor.sh), so this is the proven arrangement rather than a
    # third one; cross-platform parity is a hard rule in
    # .agents/skills/testing-and-ci/SKILL.md and this pair was violating it.
    if (-not $dbGlobalPreexisted) {
        Write-Host "[INFO]  Removing the global database this check provisioned..."
        docker rm -f $dbGlobal 2>$null | Out-Null
        docker volume rm liferay-db-global-data 2>$null | Out-Null
    }

    if ($dbCmdOk) {
        Write-Verdict "[SUCCESS] 'ldm db start'/'db stop' drive the real global container, idempotently (LDM-#1400)."
    } else {
        throw "Shared database start/stop verification failed."
    }

    Write-Host ">> Verifying project UUID ownership labels (LDM-#1393 / #1395)..."
    # Ownership was labelled by NAME, which is only as stable as the name: a
    # renamed project's volumes keep the old label and belong to nothing, so
    # `ldm prune` reports live resources as orphans. Artefact inspection only.
    $uuidWorkdir = Join-Path $env:LDM_WORKSPACE "uuidcheck-$TEST_PORT"
    Remove-Item -Recurse -Force $uuidWorkdir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $uuidWorkdir -Force | Out-Null
    $uuidOk = $true

    Invoke-Cleanup $LDM_CMD "-y rm UuidCheck --delete"

    Push-Location $uuidWorkdir
    try {
        & $LDM_CMD -y init UuidCheck --no-up --no-seed *> $null
        $uuidRc = $LASTEXITCODE
    } finally {
        Pop-Location
    }

    if ($uuidRc -ne 0) {
        Write-Host "[ERROR] 'ldm init' failed; the LDM-#1393 check cannot run." -ForegroundColor Red
        $uuidOk = $false
    } else {
        $uuidDir = Join-Path $uuidWorkdir "UuidCheck"
        & $VENV_PYTHON -c @"
import json, sys
import yaml

meta_path, compose_path = sys.argv[1:3]
label = 'com.liferay.ldm.project.uuid'

want = json.load(open(meta_path, encoding='utf-8')).get('uuid', '')
assert want, 'the project meta carries no uuid (#1393)'

compose = yaml.safe_load(open(compose_path, encoding='utf-8')) or {}

for name, svc in (compose.get('services') or {}).items():
    labels = [str(x) for x in (svc.get('labels') or [])]
    assert '%s=%s' % (label, want) in labels, (
        'service %r is not labelled with the project uuid -- prune matches owners '
        'by name, so a renamed project would look like an orphan (#1395)' % (name,)
    )

for vname, vdef in (compose.get('volumes') or {}).items():
    got = ((vdef or {}).get('labels') or {}).get(label)
    assert got == want, (
        'volume %r carries %r, expected the project uuid (#1395)' % (vname, got)
    )
"@ (Join-Path $uuidDir "meta") (Join-Path $uuidDir "docker-compose.yml")
        if ($LASTEXITCODE -ne 0) { $uuidOk = $false }

        # LDM-#2163: the same freshly-created meta must carry the version that
        # created it. Asserted HERE because this project is genuinely new --
        # is_new_project is "no meta/.liferay-docker.meta/.ldm.meta present",
        # and the suite's main test project has its meta written by hand
        # before 'ldm run', so it is correctly NOT stamped.
        #
        # Parity with the LDM-#2163 block in verify_e2e_refactor.sh.
        & $VENV_PYTHON -c @"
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
"@ (Join-Path $uuidDir "meta")
        if ($LASTEXITCODE -ne 0) { $uuidOk = $false }
    }

    Remove-Item -Recurse -Force $uuidWorkdir -ErrorAction SilentlyContinue

    if ($uuidOk) {
        Write-Verdict "[SUCCESS] Every service and volume carries the project UUID ownership label (LDM-#1393/#1395)."
    } else {
        throw "Project UUID label verification failed."
    }

    Write-Host ">> Verifying shared search mode (#1362 / #1363 / #1353)..."
    # Derivable from `init --no-up --no-seed`: no boot, nothing outside this
    # script's control. Deliberately NOT asserting that Liferay indexes into
    # the shared cluster -- that needs a boot plus indexing and the wait is
    # externally timed, which would fail this suite for unrelated reasons.
    $sharedSearchName = "TestSharedSearch"
    $sharedSearchWorkdir = Join-Path $env:LDM_WORKSPACE "sharedsearch-$TEST_PORT"
    Remove-Item -Recurse -Force $sharedSearchWorkdir -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $sharedSearchWorkdir -Force | Out-Null
    $sharedSearchOk = $true

    Invoke-Cleanup $LDM_CMD "-y rm $sharedSearchName --delete"

    Push-Location $sharedSearchWorkdir
    try {
        & $LDM_CMD -y init $sharedSearchName --no-up --no-seed --search-mode shared *> $null
        $sharedSearchRc = $LASTEXITCODE
    } finally {
        Pop-Location
    }

    $sharedSearchDir = Join-Path $sharedSearchWorkdir $sharedSearchName
    if ($sharedSearchRc -ne 0) {
        Write-Host "[ERROR] 'ldm init --search-mode shared' failed with exit $sharedSearchRc." -ForegroundColor Red
        $sharedSearchOk = $false
    } else {
        & $VENV_PYTHON -c @"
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

# LDM-#1418: both an elasticsearch7 and an elasticsearch8 config can exist -- the
# common/ baseline ships one per major version, and LDM writes the one matching
# the tag. Reading configs[0] took the es7 file alphabetically, which for a
# modern ES8 project is the inert baseline copy.
def _major(path):
    tail = path.name.split('elasticsearch', 1)[1]
    digits = ''
    for ch in tail:
        if not ch.isdigit():
            break
        digits += ch
    return int(digits or 0)

active = max(configs, key=_major)
body = active.read_text(encoding='utf-8')
assert 'productionModeEnabled=B' in body, body

# The address is valid inline here, or in a sibling connection config referenced
# by remoteClusterConnectionId. Both reach the same cluster.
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
"@ $sharedSearchDir
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[ERROR] shared search mode produced an inconsistent project." -ForegroundColor Red
            $sharedSearchOk = $false
        }
    }

    Invoke-Cleanup $LDM_CMD "-y rm $sharedSearchName --delete"
    Remove-Item -Recurse -Force $sharedSearchWorkdir -ErrorAction SilentlyContinue

    if ($sharedSearchOk) {
        Write-Verdict "[SUCCESS] Shared search mode verified (flag honoured, mode persisted, OSGi config written and mounted)."
    } else {
        throw "Shared search mode verification failed."
    }
    # LDM-#2131: a .ldmp ROUND TRIP -- pack this project, import the result
    # under a new name, boot it, and assert it serves. Parity with the bash
    # half; the rationale is recorded there and applies identically.
    #
    # Performing this by hand is what found LDM-#2159: the local integrity
    # check compared the whole first line of the `.sha256` -- digest AND
    # filename -- against a bare digest, so no package `ldm package` produced
    # could ever be imported. It failed as a REFUSAL, which is exactly what
    # this suite's only other .ldmp assertions test for, so refusal testing
    # could not see it.
    Set-ProgressPhase 68 ".ldmp round trip"
    Write-Host ">> Verifying a .ldmp round trip: pack, import, boot, serve (LDM-#2131)..."
    # [int] is load-bearing -- see the translation notes above. Without it
    # PowerShell concatenates: "8082" + 6 is "80826", which 'ldm import'
    # faithfully wrote into the compose file for docker to reject (LDM-#2213).
    $roundTripPort = [int]$TEST_PORT + 6
    $roundTripOk = $true
    # LDM-#2372: the env-leak verdict is kept APART from $roundTripOk. A leak
    # must fail the run, but must not skip the 'ldm reset all' check below
    # (LDM-#2118), which $roundTripOk gates. Parity with the bash half.
    $script:roundTripEnvOk = $true
    $roundTripBooted = $false
    # LDM-#2200: the populated pre_readiness_seconds verdict, kept apart from
    # $roundTripOk for the same reason as the env-leak one.
    $roundTripTimingOk = $true
    $roundTripBootWall = $null
    $roundTripCopyDir = ""
    # LDM-#2610: the first-boot hold-back verdict, kept apart from
    # $roundTripOk for the same reason. Parity with ROUNDTRIP_FIRSTBOOT_OK.
    $script:roundTripFirstBootOk = $true

    # LDM-#2610: a project's directory, asked of LDM rather than assumed.
    # 'ldm import' places a project beside the working directory, not under
    # $LDM_WORKSPACE, and a guessed path failed a check on every platform at
    # v2.26.10-pre.2 (LDM-#2372). Returns "" when LDM does not know it.
    # Parity with ldm_project_dir in verify_e2e_refactor.sh.
    function Get-LdmProjectDir {
        param([string]$Name)
        try {
            $listRaw = ConvertTo-LdmText (& $LDM_CMD list --json 2>$null)
            $listRows = ConvertFrom-LdmJson -Raw $listRaw -Label "list --json"
            $row = @($listRows) | Where-Object { $_.project -ceq $Name } | Select-Object -First 1
            if ($row -and $row.path) { return [string]$row.path }
        } catch {
            return ""
        }
        return ""
    }

    # LDM-#2610: run one first_boot_fixtures.py check and record its verdict
    # in $script:roundTripFirstBootOk. The helper is shared with the bash half,
    # so the two cannot drift. Parity with roundtrip_firstboot_check.
    function Invoke-RoundTripFirstBootCheck {
        param([string]$What, [string[]]$CheckerArgs)
        $fbRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "first_boot_fixtures.py") @CheckerArgs 2>&1
        $fbRc = $LASTEXITCODE
        $fbText = $fbRaw | ConvertTo-LdmText
        foreach ($fbLine in ($fbText -split "`n")) {
            if ($fbLine.Trim()) { Write-Verdict $fbLine.TrimEnd() }
        }
        if ($fbRc -eq 0) {
            Write-Verdict "[SUCCESS] $What (LDM-#2610)."
        }
        else {
            Write-Verdict "[ERROR] $What -- not as it should be; the reasons are above (LDM-#2610, exit $fbRc)."
            $script:roundTripFirstBootOk = $false
        }
    }

    # LDM-#2372: run the shared env-leak checker and record its verdict in
    # $script:roundTripEnvOk, never in $roundTripOk. $LASTEXITCODE is the
    # verdict and is read from the native call itself, before any pipeline.
    function Invoke-RoundTripEnvCheck {
        param([string]$What, [string[]]$CheckerArgs)
        $envRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "check_roundtrip_env_leak.py") @CheckerArgs 2>&1
        $envRc = $LASTEXITCODE
        $envText = $envRaw | ConvertTo-LdmText
        foreach ($envLine in ($envText -split "`n")) {
            if ($envLine.Trim()) { Write-Verdict $envLine.TrimEnd() }
        }
        if ($envRc -eq 0) {
            Write-Verdict "[SUCCESS] $What carries none of the publisher's rendered environment (LDM-#2370)."
        }
        elseif ($envRc -eq 1) {
            Write-Verdict "[ERROR] $What carries LDM's own rendered environment -- the keys are named above (LDM-#2370)."
            $script:roundTripEnvOk = $false
        }
        else {
            # Not a product verdict: the check itself did not run. It is only
            # called when its artefact exists, so there is no skip here.
            Write-Verdict "[ERROR] The env-leak check of $What could not run (exit $envRc). LDM-#2370 was NOT evaluated and this is not a skip."
            $script:roundTripEnvOk = $false
        }
    }

    # LDM-#2240: re-check the disk before the round trip, as LDM-#1430 does
    # before the snapshot. The round trip runs late, writes a ~1 GB package,
    # extracts it again on import and boots a second stack's database and
    # search data. 5 GB is the snapshot's figure, because the package IS a
    # snapshot plus its tar; it is not a measured peak. Parity with the bash
    # half.
    if (-not (Test-DockerDiskSpace -NeedGb 5 -Label "for the .ldmp round trip")) {
        Write-Verdict "[ERROR] Refusing to start the .ldmp round trip without room to finish it (LDM-#2240)."
        Write-Verdict "        It packs, imports and boots a second copy of the project; a failure"
        Write-Verdict "        part-way through would read as an LDM defect rather than a full disk."
        throw "Insufficient Docker disk space for the .ldmp round trip."
    }

    # LDM-#2245: stop the source before booting the imported copy.
    #
    # LDM-#2610: stopped BEFORE packaging, not after. The first-boot
    # fixtures below put a fragment collection in deploy/, and a running
    # portal consumes deploy/ within seconds -- so it would race 'ldm
    # package'. Packaging a stopped project was measured working on
    # 2026-12-07 (it starts the database for the dump itself).
    #
    # This is the only point in the suite where two complete Liferay stacks
    # would run at once, and it is new in v2.26.6-pre.1 -- every earlier
    # version peaked at one. On an 8 GB machine the second stack never became
    # healthy: ten consecutive probes at "Health check exceeded timeout
    # (1m0s)", against a first stack that had been ready in 58s.
    #
    # This is NOT the cause of those failures. LDM-#2247 established that the
    # shared Elasticsearch was RED with 17 unassigned primaries, so the
    # restored stack was retrying against a cluster that would never go
    # yellow. Reducing the peak is still right -- verifying a round trip
    # should not need two portals at once -- but it is hygiene, not the fix.
    #
    # Safe here: nothing in the round trip needs the source RUNNING. The
    # later uses of $PROJECT_NAME are the package calls, the .ldmp path,
    # an error string, and a 'docker images' filter that reads image names
    # rather than containers.
    #
    # A failed stop WARNS rather than failing the run: both stacks up is the
    # old behaviour, which is worse but not a verification error.
    #
    # Parity with the LDM-#2245 block in verify_e2e_refactor.sh.
    if ($roundTripOk) {
        $rtStopRaw = & $LDM_CMD -y stop $PROJECT_NAME 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Verdict "[INFO]  Stopped '$PROJECT_NAME' so the imported copy boots alone (LDM-#2245)."
        } else {
            Write-Verdict "[WARN]  Could not stop '$PROJECT_NAME' before the round trip (LDM-#2245); both stacks will run."
            Write-RoundTripOutput -Label "ldm stop" -Raw $rtStopRaw
        }
    }

    # LDM-#2610: what AICA's package carries -- a batch extension, a site
    # initializer, a fragment collection in deploy/ and fragment overrides --
    # so the round trip carries it too. LDM's side is asserted: the package
    # holds them, the import parks them, the copy's first boot deploys them in
    # order. Liferay importing them is the same on every OS and is checked in
    # CI by the fragment-override harness and the ldm-cx-samples boots.
    # Parity with the bash half.
    if ($roundTripOk) {
        $fixtureRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "first_boot_fixtures.py") build (Join-Path $LDM_WORKSPACE $PROJECT_NAME) 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Verdict "[ERROR] Could not build the first-boot fixtures (LDM-#2610)."
            Write-RoundTripOutput -Label "first_boot_fixtures.py build" -Raw $fixtureRaw
            $script:roundTripFirstBootOk = $false
        }
    }

    if (Test-Path $ROUNDTRIP_PKG_DIR) { Remove-Item -Recurse -Force $ROUNDTRIP_PKG_DIR -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $ROUNDTRIP_PKG_DIR -Force | Out-Null

    # `--repo` is REQUIRED: with no git origin to resolve, `ldm package` builds
    # the snapshot and then refuses without it. It is only recorded in the
    # manifest as `github_repository`, so a synthetic value keeps this offline.
    # `--use-latest` is deliberately NOT passed -- it resolves a tag from
    # GitHub releases, which would make this a network test.
    # LDM-#2208: output CAPTURED, not piped to Out-Null. These three calls
    # discarded stdout and stderr, so a round-trip failure after a multi-hour
    # run said only THAT it failed. The import failure on Windows PowerShell
    # 5.1 at v2.26.6-pre.7 had to be reproduced by hand because of it.
    #
    # ConvertTo-LdmText, as everywhere else here: 5.1 yields ErrorRecord
    # objects on the 2>&1 merge, and letting those stringify themselves gives
    # "System.Management.Automation.RemoteException" rather than the message.
    $rtPackageRaw = & $LDM_CMD -y package $PROJECT_NAME -o $ROUNDTRIP_PKG_DIR --repo ldm-e2e/roundtrip 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Verdict "[ERROR] 'ldm package' failed, so the round trip could not start (LDM-#2131)."
        Write-RoundTripOutput -Label "ldm package" -Raw $rtPackageRaw
        $roundTripOk = $false
    }

    $roundTripPkg = Join-Path $ROUNDTRIP_PKG_DIR "$PROJECT_NAME.ldmp"
    if ($roundTripOk -and -not (Test-Path $roundTripPkg)) {
        Write-Verdict "[ERROR] 'ldm package' reported success but produced no $PROJECT_NAME.ldmp."
        $roundTripOk = $false
    }
    # LDM-#2372: the CAPTURE side of LDM-#2370, checked on the package itself
    # -- the copy checks below read the project AFTER restore, where the #2370
    # restore strip hides a dirty package. The checker streams the .ldmp to
    # its top-level 'meta' and extracts nothing. Here $roundTripOk still means
    # exactly "the package was produced". Parity with the bash half.
    if ($roundTripOk) {
        Invoke-RoundTripEnvCheck -What "The package $PROJECT_NAME.ldmp" -CheckerArgs @("--package", $roundTripPkg)
    }
    # LDM-#2359: the package must not carry LDM's own portal-workaround
    # bundle. 'ldm run' places it in osgi/modules, and v2.26.9's 'ldm package'
    # shipped it inside AICA's .ldmp, where AICA's release gate refused it as
    # "shipped but not built". The same checker streams the .ldmp once and
    # extracts nothing. With no bundle in the SOURCE project's osgi/modules (its
    # tag is outside every workaround window) a clean package proves nothing,
    # and that is reported as SKIPPED, not as a pass. The verdict goes in
    # $script:roundTripEnvOk with the env leak, so neither skips the reset
    # check that $roundTripOk gates. Parity with the bash half.
    if ($roundTripOk) {
        $bundleRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "check_roundtrip_env_leak.py") --package-bundles $roundTripPkg (Join-Path $LDM_WORKSPACE $PROJECT_NAME) 2>&1
        $bundleRc = $LASTEXITCODE
        $bundleText = $bundleRaw | ConvertTo-LdmText
        foreach ($bundleLine in ($bundleText -split "`n")) {
            if ($bundleLine.Trim()) { Write-Verdict $bundleLine.TrimEnd() }
        }
        if ($bundleRc -eq 0) {
            Write-Verdict "[SUCCESS] The package $PROJECT_NAME.ldmp leaves out LDM's own portal-workaround bundle (LDM-#2359)."
        }
        elseif ($bundleRc -eq 3) {
            Write-Verdict "[WARNING] SKIPPED (not run): LDM-#2359 was NOT evaluated -- see the reason above. This is not a pass."
        }
        elseif ($bundleRc -eq 1) {
            Write-Verdict "[ERROR] The package $PROJECT_NAME.ldmp carries LDM's own portal-workaround bundle -- named above (LDM-#2359)."
            $script:roundTripEnvOk = $false
        }
        else {
            Write-Verdict "[ERROR] The bundle check of $PROJECT_NAME.ldmp could not run (exit $bundleRc). LDM-#2359 was NOT evaluated and this is not a skip."
            $script:roundTripEnvOk = $false
        }
    }
    # The sidecar checksum is the artefact LDM-#2159 was about: it exists, it
    # is correct, and the importer could not read it.
    if ($roundTripOk -and -not (Test-Path "$roundTripPkg.sha256")) {
        Write-Verdict "[ERROR] The package carries no .sha256, so its integrity cannot be verified on import."
        $roundTripOk = $false
    }

    # LDM-#2493 / LDM-#2445: package KINDS. 'ldm package --stateless' builds
    # an assets-only package -- no database dump, no data/, no osgi/state, no
    # search backup -- that declares 'package_kind: stateless'. Packed here,
    # while the source still exists (it is stopped below), into a directory
    # INSIDE $ROUNDTRIP_PKG_DIR so the cleanup removes it on a killed run too.
    # The stateful package above is read as well: a regression that made EVERY
    # package stateless would otherwise pass. The stateful read also asserts
    # the manifest carries the 'container_hostname' KEY (LDM-#2445) --
    # config-level and deliberately presence-only: the value is null for this
    # project, and applying it on import is unit-tested. Verdicts go in
    # $script:roundTripEnvOk, never $roundTripOk, so none of this stops the
    # round trip below from proceeding. Parity with the bash half.
    function Invoke-RoundTripKindCheck {
        param([string]$What, [string[]]$CheckerArgs)
        $kindRaw = & $VENV_PYTHON (Join-Path $PSScriptRoot "check_roundtrip_env_leak.py") @CheckerArgs 2>&1
        $kindRc = $LASTEXITCODE
        $kindText = $kindRaw | ConvertTo-LdmText
        foreach ($kindLine in ($kindText -split "`n")) {
            if ($kindLine.Trim()) { Write-Verdict $kindLine.TrimEnd() }
        }
        if ($kindRc -eq 0) {
            Write-Verdict "[SUCCESS] $What is the package kind it should be (LDM-#2493/#2445)."
        }
        elseif ($kindRc -eq 1) {
            Write-Verdict "[ERROR] $What is not the package kind it should be -- the reason is above (LDM-#2493/#2445)."
            $script:roundTripEnvOk = $false
        }
        else {
            Write-Verdict "[ERROR] The package-kind check of $What could not run (exit $kindRc). LDM-#2493 was NOT evaluated and this is not a skip."
            $script:roundTripEnvOk = $false
        }
    }
    if ($roundTripOk) {
        Invoke-RoundTripKindCheck -What "The stateful package $PROJECT_NAME.ldmp" -CheckerArgs @("--stateful-manifest", $roundTripPkg)
    }
    if ($roundTripOk) {
        Invoke-RoundTripFirstBootCheck -What "The package $PROJECT_NAME.ldmp carries the first-boot fixtures, and its fragment overrides once" -CheckerArgs @("check-package", $roundTripPkg)
    }
    $roundTripStatelessDir = Join-Path $ROUNDTRIP_PKG_DIR "stateless"
    New-Item -ItemType Directory -Path $roundTripStatelessDir -Force | Out-Null
    $roundTripStatelessPkg = Join-Path $roundTripStatelessDir "$PROJECT_NAME.ldmp"
    $rtStatelessRaw = & $LDM_CMD -y package $PROJECT_NAME --stateless -o $roundTripStatelessDir --repo ldm-e2e/roundtrip 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Verdict "[ERROR] 'ldm package --stateless' failed (LDM-#2493)."
        Write-RoundTripOutput -Label "ldm package --stateless" -Raw $rtStatelessRaw
        $script:roundTripEnvOk = $false
    }
    elseif (-not (Test-Path $roundTripStatelessPkg)) {
        Write-Verdict "[ERROR] 'ldm package --stateless' reported success but produced no $PROJECT_NAME.ldmp (LDM-#2493)."
        $script:roundTripEnvOk = $false
    }
    else {
        Invoke-RoundTripKindCheck -What "The --stateless package $PROJECT_NAME.ldmp" -CheckerArgs @("--stateless-package", $roundTripStatelessPkg)
    }
    if (Test-Path $roundTripStatelessDir) { Remove-Item -Recurse -Force $roundTripStatelessDir -ErrorAction SilentlyContinue }

    # `--no-run` and an explicit port: the package carries the SOURCE
    # project's port and that project is still running on it, so an import
    # that booted would die on a port conflict. Split so a failed import and a
    # failed boot are distinguishable.
    if ($roundTripOk) {
        $rtImportRaw = & $LDM_CMD -y import $roundTripPkg $ROUNDTRIP_PROJECT --port $roundTripPort --no-run 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Verdict "[ERROR] 'ldm import' refused a package LDM itself produced (LDM-#2159/#2131)."
            Write-RoundTripOutput -Label "ldm import" -Raw $rtImportRaw
            # Reported alongside the real error, never instead of it. The
            # checksum is ONE candidate; the lines above say which it was.
            Write-Verdict "          If that names the checksum: 'ldm package' writes '<digest>  <filename>' (LDM-#2159)."
            $roundTripOk = $false
        }
    }

    # LDM-#2639 / #2610: before the boot, because after it "the marker was
    # cleared" cannot tell a cleared marker from one that was never set --
    # which is exactly what a local import produced until #2639.
    if ($roundTripOk) {
        Invoke-RoundTripFirstBootCheck -What "The local import marked '$ROUNDTRIP_PROJECT' for a first boot and parked its extensions" -CheckerArgs @("check-import", (Get-LdmProjectDir -Name $ROUNDTRIP_PROJECT))
    }

    # LDM-#2610: the same package imported by REPOSITORY URL, the path
    # 'ldm quickstart' takes once it has resolved a template -- the GitHub
    # release lookup, the asset downloads and the checksum. It needs the
    # internet and a release this suite does not own, so LDM_GITHUB_API_URL
    # points the lookup at scripts/fake_github_release.py on loopback instead.
    # '--no-run': the boot is the local copy's job below.
    #
    # 'ldm quickstart' itself is not run: its templates come from
    # ~/.ldm_templates.json, and this suite must not write the user's home.
    # Parity with the bash half.
    $roundTripUrlProject = "$PROJECT_NAME-urlimport"
    if ($roundTripOk) {
        $urlDir = Join-Path $ROUNDTRIP_PKG_DIR "fake-release"
        New-Item -ItemType Directory -Path $urlDir -Force | Out-Null
        $urlPortFile = Join-Path $urlDir "port"
        $urlLog = Join-Path $urlDir "requests.log"
        $urlArgs = @(
            ('"{0}"' -f (Join-Path $PSScriptRoot "fake_github_release.py")),
            ('"{0}"' -f $roundTripPkg),
            "ldm-e2e/roundtrip",
            "--port-file", ('"{0}"' -f $urlPortFile),
            "--log", ('"{0}"' -f $urlLog)
        )
        $urlServer = Start-Process -FilePath $VENV_PYTHON -ArgumentList $urlArgs -PassThru -NoNewWindow
        # Up to 30s, as the .sh twin: a 10s wait failed once on macOS.
        for ($i = 0; $i -lt 150; $i++) {
            if ((Test-Path $urlPortFile) -and ((Get-Item $urlPortFile).Length -gt 0)) { break }
            Start-Sleep -Milliseconds 200
        }
        try {
            if (-not ((Test-Path $urlPortFile) -and ((Get-Item $urlPortFile).Length -gt 0))) {
                Write-Verdict "[ERROR] The fake release server did not start, so the import by URL was NOT evaluated (LDM-#2610)."
                $script:roundTripFirstBootOk = $false
            }
            else {
                $env:LDM_GITHUB_API_URL = "http://127.0.0.1:" + (Get-Content -Raw $urlPortFile).Trim()
                try {
                    $urlImportRaw = & $LDM_CMD -y import https://github.com/ldm-e2e/roundtrip $roundTripUrlProject --port ([int]$TEST_PORT + 7) --no-run 2>&1
                    $urlImportExit = $LASTEXITCODE
                } finally {
                    Remove-Item Env:\LDM_GITHUB_API_URL -ErrorAction SilentlyContinue
                }
                if ($urlImportExit -ne 0) {
                    Write-Verdict "[ERROR] 'ldm import <repository-url>' failed against a release LDM itself packed (LDM-#2610)."
                    Write-RoundTripOutput -Label "ldm import (by URL)" -Raw $urlImportRaw
                    $script:roundTripFirstBootOk = $false
                }
                else {
                    # The import must have come HERE: a lookup that went to the
                    # real GitHub would 404 on this repository and could still
                    # succeed by some other route, making the check vacuous.
                    # -ccontains: exact and case-sensitive, as the bash
                    # half's grep -qxF is.
                    $urlSeen = @(Get-Content $urlLog -ErrorAction SilentlyContinue)
                    $urlMissing = @()
                    foreach ($want in @(
                        "GET /repos/ldm-e2e/roundtrip/releases/latest",
                        "GET /assets/$PROJECT_NAME.ldmp",
                        "GET /assets/$PROJECT_NAME.ldmp.sha256")) {
                        if (-not ($urlSeen -ccontains $want)) { $urlMissing += "'$want'" }
                    }
                    if ($urlMissing.Count -gt 0) {
                        Write-Verdict ("[ERROR] The import by URL never asked the fake release for: " + ($urlMissing -join " ") + " (LDM-#2610).")
                        $script:roundTripFirstBootOk = $false
                    }
                    else {
                        Write-Verdict "[SUCCESS] 'ldm import <repository-url>' looked up the release, downloaded the package and its checksum, and imported it (LDM-#2610)."
                    }
                    Invoke-RoundTripFirstBootCheck -What "The import by URL marked '$roundTripUrlProject' for a first boot and parked its extensions" -CheckerArgs @("check-import", (Get-LdmProjectDir -Name $roundTripUrlProject))
                }
            }
        } finally {
            if ($urlServer -and -not $urlServer.HasExited) { Stop-Process -Id $urlServer.Id -Force -ErrorAction SilentlyContinue }
            $urlProjectDir = Get-LdmProjectDir -Name $roundTripUrlProject
            Invoke-Cleanup $LDM_CMD "-y rm $roundTripUrlProject --delete"
            if ($urlProjectDir -and (Test-Path $urlProjectDir)) { Remove-Item -Recurse -Force $urlProjectDir -ErrorAction SilentlyContinue }
        }
    }


    if ($roundTripOk) {
        # LDM-#2200: timed, so the span LDM records can be reconciled with it.
        $rtBootClock = [System.Diagnostics.Stopwatch]::StartNew()
        $rtBootRaw = & $LDM_CMD -y run $ROUNDTRIP_PROJECT --port $roundTripPort 2>&1
        $rtBootExit = $LASTEXITCODE
        $rtBootClock.Stop()
        if ($rtBootExit -ne 0) {
            Write-Verdict "[ERROR] The imported project did not boot (LDM-#2131)."
            Write-RoundTripOutput -Label "ldm run" -Raw $rtBootRaw
            $roundTripOk = $false
        }
        else {
            $roundTripBooted = $true
            $roundTripBootWall = [int][math]::Ceiling($rtBootClock.Elapsed.TotalSeconds)
        }
    }

    # LDM-#2610: the copy's first boot held the fixtures back and deployed
    # them, in order, once the portal was ready. Read from what 'ldm run'
    # printed and from the copy's tree afterwards. Parity with the bash half.
    if ($roundTripBooted) {
        $rtBootFile = Join-Path $ROUNDTRIP_PKG_DIR "copy-run.txt"
        Set-Content -Path $rtBootFile -Value ($rtBootRaw | ConvertTo-LdmText) -Encoding UTF8
        Invoke-RoundTripFirstBootCheck -What "The copy's first boot held back the batch, fragment collection and site initializer, then deployed them in order" -CheckerArgs @("check-boot", (Get-LdmProjectDir -Name $ROUNDTRIP_PROJECT), $rtBootFile)
        # LDM-#2610: Liferay itself read the static extension and the .config.
        # Both are processed while the portal starts, so their log lines are
        # there by the time 'ldm run' returns. Parity with the bash half.
        $rtPortalLog = Join-Path $ROUNDTRIP_PKG_DIR "copy-portal.log"
        Set-Content -Path $rtPortalLog -Value ((& docker logs $ROUNDTRIP_PROJECT 2>&1) | ConvertTo-LdmText) -Encoding UTF8
        Invoke-RoundTripFirstBootCheck -What "Liferay registered the static extension and applied the .config from osgi/configs" -CheckerArgs @("check-log", $rtPortalLog)
    }

    # Serving is the assertion. `ldm run` returning 0 means LDM believes it is
    # ready; this asks the portal itself, which is the difference between "the
    # command succeeded" and "the demo works".
    #
    # Invoke-WebRequest, not curl: on Windows PowerShell 5.1 `curl` is an alias
    # for it and curl's `-w '%{http_code}'` is unavailable. A non-2xx arrives
    # as an exception carrying the status; a refused connection as one with no
    # Response at all. -TimeoutSec is mandatory -- neither bounds this by
    # default and a hung probe would burn a CI job rather than fail it.
    #
    # Redirects are FOLLOWED, and that is load-bearing -- see Get-HttpStatus.
    #
    # LDM-#2541: retried for up to $roundTripServeBudget seconds, and a
    # failure carries its own evidence -- the port mapping Docker holds and a
    # verbose curl -- so the next '000' can be told apart from a refused port
    # or a hung render without a re-run. Parity with the bash half.
    $roundTripServeBudget = 180
    if ($roundTripOk) {
        $roundTripUrl = "http://localhost:$roundTripPort/c/portal/layout"
        $roundTripProbe = Wait-HttpServing -Uri $roundTripUrl -BudgetSec $roundTripServeBudget -PauseSec 10
        $roundTripStatus = $roundTripProbe.Status
        if ($roundTripStatus -eq "200" -or $roundTripStatus -eq "302") {
            Write-Verdict "[SUCCESS] .ldmp round trip verified: packed, imported as '$ROUNDTRIP_PROJECT', booted and serving HTTP $roundTripStatus on $roundTripPort (LDM-#2131)."
        }
        else {
            Write-Verdict "[ERROR] The imported project booted but does not serve -- HTTP '$roundTripStatus' on port $roundTripPort (LDM-#2131)."
            if ($roundTripProbe.Note) {
                # LDM-#2227: without this, a refused connection, a timeout and
                # a blocked redirect are all just '000' and the run has to be
                # repeated on another shell to tell them apart.
                Write-Verdict "          The probe reported: $($roundTripProbe.Note)"
            }
            Write-Verdict "          Retried for ${roundTripServeBudget}s; the last status was '$roundTripStatus' (LDM-#2541)."
            $rtPortRaw = & docker port $ROUNDTRIP_PROJECT 2>&1
            Write-RoundTripOutput -Label "docker port $ROUNDTRIP_PROJECT" -Raw $rtPortRaw
            # -CommandType Application: on Windows PowerShell 5.1 `curl` is an
            # alias for Invoke-WebRequest, which takes none of these flags.
            # Windows 10+ ships a real curl.exe, which this finds instead.
            $rtCurl = Get-Command -Name curl -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($rtCurl) {
                $rtNullDevice = if ($env:OS -eq "Windows_NT") { "NUL" } else { "/dev/null" }
                $rtCurlRaw = & $rtCurl.Source -sv --max-time 10 -o $rtNullDevice $roundTripUrl 2>&1
                Write-RoundTripOutput -Label "curl -sv --max-time 10 $roundTripUrl" -Raw $rtCurlRaw
            }
            else {
                Write-Verdict "          curl is not installed; no verbose probe."
            }
            $roundTripOk = $false
        }
    }

    # LDM-#2372: the RESTORE side -- the copy must not carry the PUBLISHER'S
    # rendered environment (LDM-#2370). Parity with the bash half, where the
    # rationale is recorded; the check is the same shared module, so the two
    # cannot drift (LDM-#1982). Run whenever the copy BOOTED, even if it then
    # failed to serve, because the compose file it reads is the one 'ldm run'
    # rendered; before the state capture and reset below.
    #
    # The copy's directory is asked of LDM, not assumed: 'ldm import' places a
    # project beside the working directory, not under LDM_WORKSPACE, and a
    # guessed path made this check exit 4 at v2.26.10-pre.2 (LDM-#2372).
    if ($roundTripBooted) {
        $roundTripCopyDir = ""
        try {
            $copyRaw = ConvertTo-LdmText (& $LDM_CMD list --json 2>$null)
            $copyRows = ConvertFrom-LdmJson -Raw $copyRaw -Label "list --json"
            $copyRow = @($copyRows) | Where-Object { $_.project -ceq $ROUNDTRIP_PROJECT } | Select-Object -First 1
            if ($copyRow -and $copyRow.path) { $roundTripCopyDir = [string]$copyRow.path }
        } catch {
            $roundTripCopyDir = ""
        }
        if (-not $roundTripCopyDir) {
            Write-Verdict "[ERROR] 'ldm list --json' did not report a path for '$ROUNDTRIP_PROJECT', so its env-leak check could not run. LDM-#2370 was NOT evaluated and this is not a skip."
            $script:roundTripEnvOk = $false
        } else {
            Invoke-RoundTripEnvCheck -What "The imported copy '$ROUNDTRIP_PROJECT'" -CheckerArgs @($roundTripCopyDir)
        }
    }

    # LDM-#2200: the round trip's plain 'ldm run' is the suite's only boot that
    # passes total_start, so it is the only place a POPULATED
    # pre_readiness_seconds can be seen. Kept apart from $roundTripOk, like the
    # env-leak verdict, so it cannot skip the reset check below. Parity with
    # the bash half, where the rationale is recorded.
    if ($roundTripOk) {
        Write-Host ">> Verifying the round trip's plain 'ldm run' recorded the span before readiness (LDM-#2200)..."
        if (-not $roundTripCopyDir -or $null -eq $roundTripBootWall) {
            Write-Verdict "[ERROR] The imported copy's directory or boot time is unknown, so pre_readiness_seconds could not be checked. LDM-#2200 was NOT evaluated and this is not a skip."
            $roundTripTimingOk = $false
        } else {
            $preReadiness = Test-RoundTripPreReadiness `
                -StatusFile (Join-Path (Join-Path $roundTripCopyDir ".liferay-docker") "startup-status.json") `
                -WallSeconds $roundTripBootWall
            foreach ($preLine in $preReadiness.Lines) { Write-Verdict $preLine }
            if ($preReadiness.Ok) {
                Write-Verdict "[SUCCESS] A plain 'ldm run' recorded a positive pre_readiness_seconds that reconciles with the wall clock (LDM-#2200)."
            } else {
                Write-Verdict "[ERROR] The round trip's 'ldm run' did not record a usable pre_readiness_seconds (LDM-#2200)."
                $roundTripTimingOk = $false
            }
        }
    }

    # LDM-#2610: a custom host name with SSL. Every other boot in this suite
    # is localhost over HTTP, so the hosts-file write, the certificate and the
    # SSL proxy route -- what AICA's quickstart ('--host-name aica.demo')
    # depends on, and where Windows differs most -- had never run. The copy is
    # reconfigured in place: one restart, no extra boot.
    #
    # A '.test' name, not '*.localhost': those resolve without an entry
    # (LDM-#2513), which would skip the very write this checks. On Windows LDM
    # raises a UAC prompt to write the hosts file -- approve it. Exit 6 means
    # LDM needs a privileged step it could not take (LDM-#2517) and is
    # reported as SKIPPED, never passed.
    #
    # The HTTPS probe trusts mkcert's own CA and nothing else, so it also
    # proves the certificate was issued locally for this host. It is the same
    # Python probe as the bash half, for parity.
    $rtSslHost = "ldmrt$TEST_PORT.test"
    $rtSslWritten = $false
    $rtHostsFile = "C:\Windows\System32\drivers\etc\hosts"
    $rtHostsPattern = '^127\.0\.0\.1\s+' + [regex]::Escape($rtSslHost) + '(\s|$)'
    if ($roundTripOk -and $roundTripBooted) {
        Set-ProgressPhase 96 "Custom host with SSL"
        Write-Host ">> Verifying a custom host name with SSL on the copy (LDM-#2610)..."
        if (-not (Get-Command mkcert -ErrorAction SilentlyContinue)) {
            Write-Verdict "[WARNING] SKIPPED (not run): mkcert is not installed, so a host with SSL cannot be served. LDM-#2610's SSL check was NOT evaluated. This is not a pass."
        }
        else {
            # Stopped first: 'ldm -y run' on a RUNNING project is the
            # documented idempotent no-op (exit 5) and applies nothing --
            # observed on 2026-12-07 before this stop was added.
            Invoke-Cleanup $LDM_CMD "-y stop $ROUNDTRIP_PROJECT"
            $sslRaw = & $LDM_CMD -y run $ROUNDTRIP_PROJECT --host-name $rtSslHost --ssl 2>&1
            $sslRc = $LASTEXITCODE
            if ($sslRc -eq 6) {
                Write-Verdict "[WARNING] SKIPPED (not run): writing the hosts file needs elevation this run does not have; LDM exited 6 (LDM-#2517). LDM-#2610's SSL check was NOT evaluated. This is not a pass."
                Write-RoundTripOutput -Label "ldm run (host + SSL)" -Raw $sslRaw
            }
            elseif ($sslRc -ne 0) {
                Write-Verdict "[ERROR] Reconfiguring the copy with --host-name $rtSslHost --ssl failed (exit $sslRc, LDM-#2610)."
                Write-RoundTripOutput -Label "ldm run (host + SSL)" -Raw $sslRaw
                $script:roundTripFirstBootOk = $false
            }
            else {
                # -cmatch: case-sensitive, as the bash half's grep -E is.
                if (@(Get-Content $rtHostsFile -ErrorAction SilentlyContinue) -cmatch $rtHostsPattern) {
                    $rtSslWritten = $true
                    Write-Verdict "[SUCCESS] LDM wrote $rtSslHost into $rtHostsFile (LDM-#2610)."
                }
                else {
                    Write-Verdict "[ERROR] 'ldm run' succeeded but $rtHostsFile has no entry for $rtSslHost (LDM-#2610). Was the UAC prompt declined?"
                    $script:roundTripFirstBootOk = $false
                }
                $sslCa = Join-Path ((& mkcert -CAROOT 2>$null | ConvertTo-LdmText).Trim()) "rootCA.pem"
                $sslProbe = @'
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
'@
                $sslProbeFile = Join-Path $ROUNDTRIP_PKG_DIR "https-probe.py"
                Set-Content -Path $sslProbeFile -Value $sslProbe -Encoding ASCII
                # The proxy's PUBLISHED port, read now, not an assumed 443: the
                # Custom SSL Port check moved it (to $SSL_TEST_PORT) and only
                # the finalizer puts it back. Probing 443 found nothing there
                # on v2.27.2-pre.4 -- the first platform to evaluate this step.
                # The probe does not follow redirects (a 302 is a pass, and
                # following one to a URL built for another port would fail
                # it), and a connection failure says why: "000 <reason>".
                $sslProxyPort = Get-ProxySslHostPort
                if (-not $sslProxyPort) {
                    # Said, not silent: a port that cannot be read is how
                    # v2.27.2-pre.5's 5.1 run probed the wrong one.
                    Write-Verdict "[WARNING] Could not read liferay-proxy-global's published SSL port; probing 443."
                    $sslProxyPort = "443"
                }
                $sslUrl = "https://${rtSslHost}:$sslProxyPort"
                $sslStatus = "000"
                $sslCode = "000"
                $sslDeadline = (Get-Date).AddSeconds(180)
                while ($true) {
                    $sslStatus = ((& $VENV_PYTHON $sslProbeFile "$sslUrl/c/portal/layout" $sslCa 2>$null) | ConvertTo-LdmText).Trim()
                    if (-not $sslStatus) { $sslStatus = "000" }
                    $sslCode = ($sslStatus -split ' ')[0]
                    if ($sslCode -ceq "200" -or $sslCode -ceq "302") { break }
                    if ((Get-Date) -ge $sslDeadline) { break }
                    Start-Sleep -Seconds 10
                }
                if ($sslCode -ceq "200" -or $sslCode -ceq "302") {
                    Write-Verdict "[SUCCESS] The copy serves HTTP $sslStatus at $sslUrl, with a certificate from the local CA, through the SSL proxy (LDM-#2610)."
                }
                else {
                    Write-Verdict "[ERROR] $sslUrl answered '$sslStatus', not 200/302, within 180s (LDM-#2610)."
                    $script:roundTripFirstBootOk = $false
                }
            }
        }
    }

    # LDM-#2221: captured BEFORE the removal below, which is the whole point.
    # A failed boot, or a portal that never answers, leaves containers whose
    # STATE says why -- oom-killed, the health status, the failing streak and
    # the healthcheck's own output. None of that is in `docker logs`, and none
    # of it survives `ldm rm`.
    if (-not $roundTripOk) {
        Write-TrapNote "`n--- ROUND TRIP CONTAINER STATE (captured before cleanup) ---"
        Write-FailureDebugLogs -Containers @(
            $ROUNDTRIP_PROJECT, "$ROUNDTRIP_PROJECT-db",
            "$ROUNDTRIP_PROJECT-derivedsvc", "$ROUNDTRIP_PROJECT-syntheticsvc")
    }

    # LDM-#2118 / #2131: 'ldm reset <project> all' removes the database volume.
    #
    # Before #2118 it reported success and left '<project>-db-db-data' behind,
    # so the next start booted the old data. The round-trip project is the one
    # place this is cheap: it is disposable, and it has just booted its own
    # PostgreSQL, so the volume is real rather than staged. Placed AFTER the
    # state capture above, because the reset tears the stack down.
    #
    # Only when the round trip passed. No volume means there is nothing to
    # assert, which is reported as SKIPPED, never as a pass.
    #
    # Parity with the LDM-#2118 block in verify_e2e_refactor.sh.
    if ($roundTripOk) {
        $resetVolume = "$ROUNDTRIP_PROJECT-db-db-data"
        $volBefore = (docker volume ls -q -f "name=^$resetVolume$" 2>$null | Out-String).Trim()
        if (-not $volBefore) {
            Write-Verdict "[SKIPPED] (not run) $resetVolume does not exist, so 'ldm reset all' was NOT evaluated. This is not a pass (LDM-#2118)."
        } else {
            $rtResetRaw = & $LDM_CMD -y reset $ROUNDTRIP_PROJECT all 2>&1
            if ($LASTEXITCODE -ne 0) {
                Write-Verdict "[ERROR] 'ldm reset $ROUNDTRIP_PROJECT all' failed (LDM-#2118)."
                Write-RoundTripOutput -Label "ldm reset" -Raw $rtResetRaw
                $roundTripOk = $false
            } else {
                $volAfter = (docker volume ls -q -f "name=^$resetVolume$" 2>$null | Out-String).Trim()
                if ($volAfter) {
                    Write-Verdict "[ERROR] 'ldm reset $ROUNDTRIP_PROJECT all' reported success and left the database volume $resetVolume (LDM-#2118)."
                    $roundTripOk = $false
                } else {
                    Write-Verdict "[SUCCESS] 'ldm reset all' removed the database volume $resetVolume (LDM-#2118)."
                }
            }
        }
    }

    # Removed whether or not it passed: ~1 GB per run, across six environments.
    # LDM-#2610: --clean-hosts, and when this run wrote a hosts entry it must
    # be gone afterwards. Parity with the bash half.
    Invoke-Cleanup $LDM_CMD "-y rm $ROUNDTRIP_PROJECT --delete --clean-hosts"
    if ($rtSslWritten) {
        # LDM-#2648: LDM now waits for the elevated edit and reports its exit
        # code, so the entry must be gone the moment 'ldm rm' returns -- and so
        # must its extension subdomains (syntheticsvc.<host> outlived the
        # v2.27.2-pre.5 run, because only unresolved ones were removed).
        # Parity with the bash half.
        $rtHostsAnyPattern = '^127\.0\.0\.1\s+(\S+\.)?' + [regex]::Escape($rtSslHost) + '(\s|$)'
        $rtHostsLeft = @(@(Get-Content $rtHostsFile -ErrorAction SilentlyContinue) -cmatch $rtHostsAnyPattern)
        if ($rtHostsLeft.Count -gt 0) {
            Write-Verdict "[ERROR] 'ldm rm --clean-hosts' left entries for $rtSslHost in $rtHostsFile (LDM-#2610/#2648):"
            foreach ($left in $rtHostsLeft) { Write-Verdict "     $left" }
            $script:roundTripFirstBootOk = $false
        }
        else {
            Write-Verdict "[SUCCESS] 'ldm rm --clean-hosts' removed $rtSslHost from $rtHostsFile (LDM-#2610)."
        }
    }
    foreach ($leftover in @((Join-Path $LDM_WORKSPACE $ROUNDTRIP_PROJECT), $ROUNDTRIP_PKG_DIR)) {
        if ($leftover -and (Test-Path $leftover)) { Remove-Item -Recurse -Force $leftover -ErrorAction SilentlyContinue }
    }

    if (-not $roundTripOk) {
        throw "The .ldmp round trip failed (LDM-#2131). The failing step is recorded above."
    }
    # LDM-#2372: an env leak fails the run too, but only here, after the reset
    # check has had its turn.
    if (-not $script:roundTripEnvOk) {
        throw "The .ldmp round-trip env-leak or bundle check failed or could not run (LDM-#2370/#2372/#2359). The reason is recorded above."
    }
    if (-not $roundTripTimingOk) {
        throw "The .ldmp round trip's pre_readiness_seconds check failed or could not run (LDM-#2200). The reason is recorded above."
    }
    if (-not $script:roundTripFirstBootOk) {
        throw "The .ldmp round trip's first-boot hold-back check failed or could not run (LDM-#2610/#2639). The reason is recorded above."
    }

    } # LDM-#1975 end section: extras


    Set-ProgressPhase 98 "Final status"
    Log-AndRun "Checking Status" $LDM_CMD "-y status"

    # Clean up any potential orphans from the run
    Invoke-Cleanup $LDM_CMD "-y system prune"

    if ($LDM_E2E_SECTIONS -eq "all") {
        Write-Host "`n[SUCCESS] ALL E2E VERIFICATIONS PASSED!"
    } else {
        Write-Host "`n[SUCCESS] E2E SECTIONS PASSED: $LDM_E2E_SECTIONS (PARTIAL RUN)"
    }
    Finalize-Verification 0
    $script:VerificationExitCode = 0
} catch {
    # Write-TrapNote, not Write-Host: the reason a run failed belongs in the
    # report, not only on a console that may already be gone.
    Write-TrapNote $_.Exception.Message -Color Red
    Finalize-Verification 1
    $script:VerificationExitCode = 1
} finally {
    # `exit 1` inside this try is not an exception: it skips the catch above
    # and lands here, so a check failing that way finalised nothing and left
    # NO report at all -- 34 sites did, including the LDM-#2174 check that
    # surfaced it on Windows PowerShell 5.1. Finalise here instead, as the
    # bash twin's EXIT trap does for every exit.
    if ($null -eq $script:VerificationExitCode) {
        Finalize-Verification 1
        $script:VerificationExitCode = 1
    }
    Set-Location $ORIGINAL_PWD

    # LDM-#2084: remove every image compose built for THIS run.
    #
    # Scoped to the run's own project name, which carries the random test port,
    # so it cannot match another project, another developer's work, or a base
    # image like liferay/dxp. That scoping is why this is safe to do always,
    # where a `docker system prune -af` would not be: a machine-wide reclaim
    # re-costs a 5 GB Liferay pull on the next run.
    #
    # Reported rather than silent. A cleanup that removes nothing should be
    # visible, because that is exactly how the rmi above failed unnoticed.
    #
    # LDM-#2262: skipped under -Keep, as in the bash half, where this sweep sits
    # inside the KEEP_ARTIFACTS guard -- a kept project's containers need them.
    try {
        if (-not $Keep) {
            $builtImages = @(& docker images -q --filter "reference=$PROJECT_NAME-*" 2>$null |
                Where-Object { $_ } | Select-Object -Unique)
            if ($builtImages.Count -gt 0) {
                Write-TrapNote "[INFO]  Removing $($builtImages.Count) image(s) built by this run..."
                & docker rmi -f @builtImages 2>&1 | Out-Null
            }
        }
    } catch {
        Write-TrapNote "[WARN]  Could not remove this run's built images: $($_.Exception.Message)" -Color Yellow
    }

    # LDM-#2214: remove what this run PULLED and the volumes it created.
    #
    # The delta is the whole design. Anything in the start inventory was on
    # this host before the run and is left alone, so a warm liferay/dxp cache
    # survives -- the objection that keeps a machine-wide prune off by
    # default, answered. A concurrent project's volumes were there at the
    # start too, so they survive; a prune cannot make that distinction.
    #
    # ONLY ON A PASS. A failed run is about to be re-run, and re-downloading
    # DXP before every diagnosis would cost more than the disk it reclaims.
    # $script:VerificationExitCode is set on BOTH paths above, before this
    # finally block runs, so it is readable here -- unlike Finalize-
    # Verification's own $status, which is local to that function.
    #
    # No -f. Forcing would untag an image a running container still uses;
    # without it Docker refuses, which is correct and is reported below.
    #
    # LDM-#2262: skipped, silently, under -Keep -- the bash half's reap is inside
    # its KEEP_ARTIFACTS guard and prints nothing either.
    try {
        if ($Keep) {
            # Nothing to reap: -Keep preserves everything this run created.
        }
        elseif ($script:VerificationExitCode -eq 0 -and -not $KeepPulled) {
            $startImages = @($script:InventoryStartImages)
            $startVolumes = @($script:InventoryStartVolumes)
            $endImages = @(& docker image ls -q --no-trunc 2>$null | Where-Object { $_ })
            $endVolumes = @(& docker volume ls --format '{{.Name}}' 2>$null | Where-Object { $_ })

            $newImages = @($endImages | Where-Object { $startImages -notcontains $_ })
            $newVolumes = @($endVolumes | Where-Object { $startVolumes -notcontains $_ })

            if ($newVolumes.Count -gt 0) {
                Write-TrapNote "[INFO]  Removing $($newVolumes.Count) volume(s) created by this run..."
                foreach ($vol in $newVolumes) { & docker volume rm $vol 2>&1 | Out-Null }
            }
            if ($newImages.Count -gt 0) {
                Write-TrapNote "[INFO]  Removing $($newImages.Count) image(s) pulled by this run..."
                foreach ($img in $newImages) { & docker rmi $img 2>&1 | Out-Null }
            }

            # Honest about what it actually did: a reap that removes nothing
            # should be visible, which is how the rmi above went unnoticed.
            $leftImages = @(@(& docker image ls -q --no-trunc 2>$null |
                Where-Object { $_ }) | Where-Object { $startImages -notcontains $_ })
            $leftVolumes = @(@(& docker volume ls --format '{{.Name}}' 2>$null |
                Where-Object { $_ }) | Where-Object { $startVolumes -notcontains $_ })
            if ($leftImages.Count -gt 0 -or $leftVolumes.Count -gt 0) {
                Write-TrapNote ("[INFO]  Still present after the reap: " +
                    "$($leftImages.Count) image(s), $($leftVolumes.Count) volume(s) " +
                    "-- in use, or removed by something else.")
            }
        }
        elseif ($KeepPulled) {
            Write-TrapNote "[INFO]  -KeepPulled: leaving this run's pulled images and created volumes in place."
        }
        else {
            Write-TrapNote "[INFO]  Run failed: keeping this run's pulled images and created volumes for the re-run."
        }
    } catch {
        Write-TrapNote "[WARN]  Could not reap this run's pulled images or volumes: $($_.Exception.Message)" -Color Yellow
    }

    # LDM-#2646: last, so the teardown above is protected too.
    Stop-KeepAwake

    # LDM-#2650: the phase timings go in the report, then the bar is cleared.
    foreach ($timingLine in (Get-ProgressTimings)) { Write-TrapNote $timingLine }
    foreach ($timingLine in (Get-CheckTimings)) { Write-TrapNote $timingLine }
    Complete-Progress
}

# LDM-#1611: exit explicitly, or a failed run reports success.
#
# `Finalize-Verification 1` writes the "-fail" report and prints
# "[FAILED] Verification FAILED (fail)", then execution falls off the end of
# the script -- and PowerShell exits 0. A caught `throw` is NOT a nonzero exit
# status: the exception was handled, so there is nothing left for the host to
# report. Measured on pwsh 7.6.5, with both `pwsh script.ps1` (the implicit
# -Command form) and `pwsh -File script.ps1`: both exited 0. There is no
# invocation form that recovers it -- only the script can report it.
#
# That is how `verify-windows` reported `success` on runs that never got past
# infrastructure setup (v2.21.0-pre.2, v2.21.0) and manufactured two cycles of
# fictional Windows coverage. The bash twin never had this defect -- it runs
# under `set -e` and its failure paths call `exit 1` directly.
#
# `exit` inside the `catch` would also work (the `finally` still runs), but
# setting a variable and exiting once, here, keeps the exit status in one
# place. The `$null` guard makes "no branch recorded an outcome" a failure
# rather than a silent pass -- the exact failure mode being fixed.
if ($null -eq $script:VerificationExitCode) { $script:VerificationExitCode = 1 }
exit $script:VerificationExitCode
