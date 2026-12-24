<#
.SYNOPSIS
    Install LDM (Liferay Docker Manager) into a folder you own -- no
    Administrator rights needed (LDM-#2511). For LDM v2.28.0 and later.

.DESCRIPTION
    Downloads ldm-windows.zip for the requested release, checks it against the
    release's checksums.txt, unpacks it into %USERPROFILE%\liferay\ldm (an
    existing %USERPROFILE%\Liferay is reused, never renamed) and puts that
    folder first on your user PATH. Running it again upgrades or repairs the
    install in place: the new folder is staged inside the install, in
    .staging, and swapped in, and the old one is put back if anything fails.
    Nothing is downloaded to %TEMP% (LDM-#2787).

      irm https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.ps1 | iex

    With options:

      & ([scriptblock]::Create((irm <same url>))) -Version v2.28.0

    Environment:
      LDM_INSTALL_SKIP_RUN_CHECK=1   do not run the unpacked `ldm.exe --version`
                                     before swapping it in.
      LDM_INSTALL_TEST_ADMIN, LDM_INSTALL_TEST_PLATFORM, LDM_INSTALL_TEST_ARCH,
      LDM_INSTALL_TEST_USER_PATH_FILE
                                     TEST-ONLY overrides (elevation, OS,
                                     processor architecture, and a file standing
                                     in for the user PATH in the registry), so
                                     the script can be tested on any host.
      LDM_INSTALL_TEST_FAIL_SWAP=1   TEST-ONLY: fail after the current install
                                     is moved aside, to prove it is put back.
                                     Never set any of these for a real install.

    Parity: scripts/install.sh is the macOS/Linux twin; keep the two in step.
    This file must stay pure ASCII and Windows PowerShell 5.1 compatible.

.PARAMETER Version
    Release to install, e.g. v2.28.0 or v2.28.0-pre.1. Default: the latest.
.PARAMETER Archive
    Install from a downloaded ldm-windows.zip (needs -Checksums).
.PARAMETER Checksums
    checksums.txt to verify against. Default: downloaded with the archive.
.PARAMETER BaseUrl
    Folder holding the release assets (mirrors, tests).
.PARAMETER Prefix
    Install folder. Default: %USERPROFILE%\liferay\ldm.
.PARAMETER NoPath
    Do not change the user PATH.
.PARAMETER DryRun
    Say what would happen, change nothing.
#>
param(
    [string]$Version = '',
    [string]$Archive = '',
    [string]$Checksums = '',
    [string]$BaseUrl = '',
    [string]$Prefix = '',
    [switch]$NoPath,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

# `throw` rather than `exit`: under `irm ... | iex`, exit would close the
# user's PowerShell window. Run as a file, an uncaught throw exits with 1.
function Stop-Install {
    param([string]$Message)
    Write-Host "ERROR: $Message" -ForegroundColor Red
    throw "LDM install failed: $Message"
}

$RepoReleases = 'https://github.com/peterrichards-lr/liferay-docker-manager/releases'
$Asset = 'ldm-windows.zip'

# --- Who and where -----------------------------------------------------------

$Platform = $env:LDM_INSTALL_TEST_PLATFORM
if (-not $Platform) {
    if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) { $Platform = 'windows' } else { $Platform = 'other' }
}
if ($Platform -ne 'windows') {
    Stop-Install 'This installer is for Windows. On macOS, Linux or WSL2 use install.sh.'
}

if ($env:LDM_INSTALL_TEST_ADMIN) {
    $IsAdmin = ($env:LDM_INSTALL_TEST_ADMIN -eq '1')
} else {
    $IsAdmin = $false
    try {
        $Principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        $IsAdmin = $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        $IsAdmin = $false
    }
}
if ($IsAdmin) {
    Stop-Install 'Do not run this installer as Administrator. LDM installs into your own profile folder and needs no elevation. Run it again from a normal (non-elevated) PowerShell.'
}

$Arch = $env:LDM_INSTALL_TEST_ARCH
if (-not $Arch) {
    $Arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $Arch) { $Arch = $env:PROCESSOR_ARCHITECTURE }
}
if (@('AMD64', 'ARM64') -notcontains ([string]$Arch).ToUpper()) {
    Stop-Install "Unsupported processor architecture: $Arch. LDM for Windows needs 64-bit Windows (x64, or ARM64 through emulation)."
}

$UserHome = $env:USERPROFILE
if (-not $UserHome) { $UserHome = $HOME }
if (-not $UserHome -or -not (Test-Path -LiteralPath $UserHome -PathType Container)) {
    Stop-Install 'USERPROFILE is not set to an existing folder.'
}

# --- Version and sources -----------------------------------------------------

if ($Version) {
    if (-not $Version.StartsWith('v')) { $Version = "v$Version" }
    if ($Version -cnotmatch '^v[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.-]*$') {
        Stop-Install "-Version must look like v2.28.0 or v2.28.0-pre.1, not '$Version'."
    }
}
if ($Archive -and -not $Checksums) {
    Stop-Install '-Archive needs -Checksums too: the archive is only installed once it matches checksums.txt.'
}
if ($Archive -and -not (Test-Path -LiteralPath $Archive -PathType Leaf)) {
    Stop-Install "Archive not found: $Archive"
}
if ($Checksums -and -not (Test-Path -LiteralPath $Checksums -PathType Leaf)) {
    Stop-Install "Checksums file not found: $Checksums"
}
if (-not $BaseUrl) {
    if ($Version) { $BaseUrl = "$RepoReleases/download/$Version" } else { $BaseUrl = "$RepoReleases/latest/download" }
}
$BaseUrl = $BaseUrl.TrimEnd('/')

# --- Install folder ----------------------------------------------------------

# The liferay folder as it is stored in the profile. An existing folder whose
# name differs only in case (Liferay) is reused and never renamed.
function Get-LiferayDirName {
    param([string]$Root)
    $Found = ''
    foreach ($Dir in @(Get-ChildItem -LiteralPath $Root -Force -ErrorAction SilentlyContinue | Where-Object { $_.PSIsContainer })) {
        if ($Dir.Name -ceq 'liferay') { return 'liferay' }
        if (-not $Found -and $Dir.Name -ieq 'liferay') { $Found = $Dir.Name }
    }
    if ($Found) { return $Found }
    return 'liferay'
}

if (-not $Prefix) {
    $Prefix = Join-Path (Join-Path $UserHome (Get-LiferayDirName -Root $UserHome)) 'ldm'
}
# Resolved against the PowerShell location, as a user typing a relative path expects.
$Prefix = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Prefix).TrimEnd('\', '/')
if ($Prefix -ieq $UserHome.TrimEnd('\', '/')) { Stop-Install "Refusing to install into '$Prefix'." }
$Parent = Split-Path -Parent $Prefix
$ExePath = Join-Path $Prefix 'ldm.exe'

if ((Test-Path -LiteralPath $Prefix) -and -not (Test-Path -LiteralPath $Prefix -PathType Container)) {
    Stop-Install "$Prefix exists and is not a folder."
}
# Its .staging folder does not count: an interrupted install, or `ldm upgrade`
# migrating a single-file install, leaves a prefix holding only that.
if (Test-Path -LiteralPath $Prefix -PathType Container) {
    $Existing = @(Get-ChildItem -LiteralPath $Prefix -Force | Where-Object { $_.Name -cne '.staging' })
    if ($Existing.Count -gt 0 -and -not (Test-Path -LiteralPath $ExePath) -and -not (Test-Path -LiteralPath (Join-Path $Prefix 'BUILD.json'))) {
        Stop-Install "$Prefix is not empty and does not look like an LDM install. Choose another -Prefix, or move its contents away."
    }
}

# --- PATH helpers ------------------------------------------------------------

function Get-UserPathValue {
    if ($env:LDM_INSTALL_TEST_USER_PATH_FILE) {
        if (Test-Path -LiteralPath $env:LDM_INSTALL_TEST_USER_PATH_FILE) {
            return [string](Get-Content -Raw -LiteralPath $env:LDM_INSTALL_TEST_USER_PATH_FILE).Trim()
        }
        return ''
    }
    $Value = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $Value) { return '' }
    return $Value
}

function Set-UserPathValue {
    param([string]$Value)
    if ($env:LDM_INSTALL_TEST_USER_PATH_FILE) {
        Set-Content -LiteralPath $env:LDM_INSTALL_TEST_USER_PATH_FILE -Value $Value -NoNewline
        return
    }
    [Environment]::SetEnvironmentVariable('Path', $Value, 'User')
}

# Entry by entry, never by substring: C:\x\ldm must not match C:\x\ldm2.
function Test-PathEntry {
    param([string]$PathValue, [string]$Dir)
    foreach ($Entry in ($PathValue -split ';')) {
        if ($Entry -and ($Entry.TrimEnd('\') -ieq $Dir.TrimEnd('\'))) { return $true }
    }
    return $false
}

function Set-PathFirst {
    param([string]$PathValue, [string]$Dir)
    $Kept = @()
    foreach ($Entry in ($PathValue -split ';')) {
        if ([string]::IsNullOrWhiteSpace($Entry)) { continue }
        if ($Entry.TrimEnd('\') -ieq $Dir.TrimEnd('\')) { continue }
        $Kept += $Entry
    }
    if ($Kept.Count -eq 0) { return $Dir }
    return ($Dir + ';' + ($Kept -join ';'))
}

Write-Host 'LDM installer'
Write-Host "  Platform : Windows $Arch -> $Asset"
if ($Version) { Write-Host "  Release  : $Version" } else { Write-Host '  Release  : latest' }
if ($Archive) { Write-Host "  Archive  : $Archive" } else { Write-Host "  Source   : $BaseUrl/$Asset" }
if ($Checksums) { Write-Host "  Checksums: $Checksums" } else { Write-Host "  Checksums: $BaseUrl/checksums.txt" }
Write-Host "  Install  : $Prefix"
if ($NoPath) { Write-Host '  PATH     : unchanged (-NoPath)' } else { Write-Host "  PATH     : put $Prefix first on the user PATH" }

if ($DryRun) {
    Write-Host ''
    Write-Host 'Dry run: nothing was downloaded or changed.'
    return
}

# --- Tools -------------------------------------------------------------------

function Get-Remote {
    param([string]$Url, [string]$Destination)
    try {
        if ($Url -like 'file://*') {
            Copy-Item -LiteralPath ([Uri]$Url).LocalPath -Destination $Destination
        } else {
            # Windows PowerShell 5.1 does not offer TLS 1.2 by default.
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            $Saved = $ProgressPreference
            $ProgressPreference = 'SilentlyContinue'
            try {
                Invoke-WebRequest -Uri $Url -OutFile $Destination -UseBasicParsing
            } finally {
                $ProgressPreference = $Saved
            }
        }
    } catch {
        Stop-Install "Download failed: $Url ($($_.Exception.Message))"
    }
    if (-not (Test-Path -LiteralPath $Destination) -or (Get-Item -LiteralPath $Destination).Length -eq 0) {
        Stop-Install "Downloaded an empty file from $Url"
    }
}

# Entries for Name in sha256sum format ("<hex>  NAME", or "<hex> *NAME").
function Get-Sha256Hex {
    # Not Get-FileHash. In Windows PowerShell 5.1 that is a script function in
    # Microsoft.PowerShell.Utility, and 'ldm upgrade' started from PowerShell 7
    # hands 5.1 a PSModulePath that lists PowerShell 7's module folders first.
    # 5.1 then loads PowerShell 7's copy of the module, which has no such
    # function, and the upgrade stopped with "The term 'Get-FileHash' is not
    # recognized". Older LDMs launch upgrades that way, and this script is the
    # part every upgrade downloads fresh, so the fix has to live here.
    param([string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try { $bytes = $sha.ComputeHash($stream) } finally { $stream.Dispose() }
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

function Get-ChecksumEntry {
    param([string]$File, [string]$Name)
    $Found = @()
    foreach ($Line in (Get-Content -LiteralPath $File)) {
        $Parts = @(([string]$Line).Trim() -split '\s+')
        if ($Parts.Count -lt 2) { continue }
        if ($Parts[1] -ceq $Name -or $Parts[1] -ceq ('*' + $Name)) { $Found += $Parts[0].ToLowerInvariant() }
    }
    return , $Found
}

# --- Stage -------------------------------------------------------------------
#
# LDM-#2787: every download and the unpacked tree are staged in
# $Prefix\.staging, never in %TEMP%, where endpoint protection may quarantine
# them, and never beside the install. A fresh install creates $Prefix first so
# that it has somewhere to stage.

$StagingRoot = Join-Path $Prefix '.staging'
$CreatedPrefix = $false
$Stage = ''
$Hold = ''
$Backup = ''
$KeepBackup = $false
$Swapping = $false
$Succeeded = $false

try {
    if (-not (Test-Path -LiteralPath $Prefix)) {
        New-Item -ItemType Directory -Force -Path $Prefix | Out-Null
        $CreatedPrefix = $true
    }
    if (-not (Test-Path -LiteralPath $StagingRoot)) {
        New-Item -ItemType Directory -Force -Path $StagingRoot | Out-Null
    }
    # An interrupted run may have left its folder behind; it must not get in
    # the way. Only installer runs (install.*) are cleared: `ldm upgrade` keeps
    # the installer that is running now in an upgrade-* folder beside them.
    foreach ($Old in @(Get-ChildItem -LiteralPath $StagingRoot -Force | Where-Object { $_.Name -clike 'install.*' })) {
        Remove-Item -LiteralPath $Old.FullName -Recurse -Force -ErrorAction SilentlyContinue
    }
    $StageName = 'install.' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $Stage = Join-Path $StagingRoot $StageName
    New-Item -ItemType Directory -Path $Stage | Out-Null

    New-Item -ItemType Directory -Path (Join-Path $Stage 'download') | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $Stage 'unpack') | Out-Null

    if ($Archive) {
        $ArchiveFile = (Resolve-Path -LiteralPath $Archive).Path
    } else {
        $ArchiveFile = Join-Path (Join-Path $Stage 'download') $Asset
        Write-Host ''
        Write-Host "Downloading $Asset ..."
        Get-Remote -Url "$BaseUrl/$Asset" -Destination $ArchiveFile
    }
    if ($Checksums) {
        $ChecksumsFile = (Resolve-Path -LiteralPath $Checksums).Path
    } else {
        $ChecksumsFile = Join-Path (Join-Path $Stage 'download') 'checksums.txt'
        Get-Remote -Url "$BaseUrl/checksums.txt" -Destination $ChecksumsFile
    }

    # --- Verify --------------------------------------------------------------

    $ArchiveBase = Split-Path -Leaf $ArchiveFile
    if ($Archive -and ($ArchiveBase -cne $Asset) -and (Get-ChecksumEntry -File $ChecksumsFile -Name $ArchiveBase).Count -gt 0) {
        Stop-Install "$ArchiveBase is not the build for this machine; it needs $Asset."
    }
    $Expected = Get-ChecksumEntry -File $ChecksumsFile -Name $Asset
    if ($Expected.Count -eq 0) { Stop-Install "checksums.txt has no entry for $Asset. Nothing was installed." }
    if ($Expected.Count -gt 1) { Stop-Install "checksums.txt has more than one entry for $Asset. Nothing was installed." }
    $Actual = Get-Sha256Hex -Path $ArchiveFile
    if ($Actual -ne $Expected[0]) {
        Stop-Install "Checksum mismatch for $Asset (expected $($Expected[0]), got $Actual). Nothing was installed."
    }
    Write-Host "Verified SHA-256 of $Asset."

    # --- Unpack --------------------------------------------------------------

    # Not Expand-Archive, for the reason Get-Sha256Hex avoids Get-FileHash: an
    # upgrade started from PowerShell 7 can hand 5.1 PowerShell 7's copy of
    # Microsoft.PowerShell.Archive, which calls a three-argument
    # ZipFile.ExtractToDirectory that .NET Framework lacks ("Cannot find an
    # overload for ExtractToDirectory and the argument count: 3"). The
    # two-argument form exists in both, and refuses entries that would land
    # outside $Unpack.
    $Unpack = Join-Path $Stage 'unpack'
    try {
        if (-not ('System.IO.Compression.ZipFile' -as [type])) {
            [void][System.Reflection.Assembly]::LoadWithPartialName('System.IO.Compression.FileSystem')
        }
        [System.IO.Compression.ZipFile]::ExtractToDirectory($ArchiveFile, $Unpack)
    } catch {
        Stop-Install "Could not unpack ${ArchiveBase}: $($_.Exception.Message)"
    }
    $Top = @(Get-ChildItem -LiteralPath $Unpack -Force)
    $New = Join-Path $Unpack 'ldm'
    if ($Top.Count -ne 1 -or $Top[0].Name -cne 'ldm' -or -not $Top[0].PSIsContainer) {
        Stop-Install "$ArchiveBase does not contain a single ldm\ folder. Nothing was installed."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $New 'ldm.exe') -PathType Leaf)) {
        Stop-Install "$ArchiveBase has no ldm\ldm.exe. Nothing was installed."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $New '_internal') -PathType Container)) {
        Stop-Install "$ArchiveBase has no ldm\_internal folder. Nothing was installed."
    }

    # A browser-downloaded -Archive carries the mark of the web into every file.
    if ($Platform -eq 'windows' -and (Get-Command Unblock-File -ErrorAction SilentlyContinue) -and -not $env:LDM_INSTALL_TEST_PLATFORM) {
        Get-ChildItem -LiteralPath $New -Recurse -File | Unblock-File -ErrorAction SilentlyContinue
    }

    $BuildVersion = ''
    $BuildJson = Join-Path $New 'BUILD.json'
    if (Test-Path -LiteralPath $BuildJson) {
        try { $BuildVersion = [string]((Get-Content -Raw -LiteralPath $BuildJson | ConvertFrom-Json).ldm) } catch { $BuildVersion = '' }
    }
    if ($Version -and $BuildVersion -and ($BuildVersion.TrimStart('v') -ne $Version.TrimStart('v'))) {
        Stop-Install "The archive is LDM $BuildVersion, not the requested $Version. Nothing was installed."
    }

    if ($env:LDM_INSTALL_SKIP_RUN_CHECK -ne '1') {
        $NewExe = Join-Path $New 'ldm.exe'
        & $NewExe --version *> $null
        if ($LASTEXITCODE -ne 0) {
            Stop-Install 'The unpacked ldm.exe did not start (ldm --version failed). Nothing was installed.'
        }
    }

    # --- Swap ----------------------------------------------------------------
    #
    # The new tree is staged INSIDE the folder it replaces, so it cannot simply
    # be renamed over it. Two renames, as before .staging moved inside
    # (LDM-#2787):
    #   1. $Prefix -- with .staging, and the new tree in it -- is renamed to
    #      $Parent\.ldm-previous.*\ldm;
    #   2. the new tree is renamed out of there to $Prefix.
    # Only then is the previous install deleted, and this run's staging folder
    # with it, so the new install starts without a .staging folder. The new
    # tree is complete before step 1, and a failure after it puts the previous
    # install back. Windows cannot rename a folder a running program has open,
    # so step 1 fails, and nothing changes, while any ldm.exe is running -- as
    # it did when the stage was beside the install. Renaming the folder aside,
    # rather than moving its contents one by one, keeps the window without an
    # ldm.exe to the instant between the two renames. The download is deleted
    # first: only the unpacked tree, which becomes the install, ever leaves
    # .staging, and only by a rename.

    Remove-Item -LiteralPath (Join-Path $Stage 'download') -Recurse -Force -ErrorAction SilentlyContinue
    $Hold = Join-Path $Parent ('.ldm-previous.' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $Hold | Out-Null
    $Backup = Join-Path $Hold 'ldm'
    $Swapping = $true
    try {
        Move-Item -LiteralPath $Prefix -Destination $Backup
    } catch {
        Stop-Install "Could not move the current install aside. Close every running ldm and try again. ($($_.Exception.Message))"
    }
    if ($env:LDM_INSTALL_TEST_FAIL_SWAP -eq '1') {
        Stop-Install 'Simulated failure during the swap (LDM_INSTALL_TEST_FAIL_SWAP).'
    }
    $Moved = Join-Path (Join-Path (Join-Path (Join-Path $Backup '.staging') $StageName) 'unpack') 'ldm'
    try {
        Move-Item -LiteralPath $Moved -Destination $Prefix
    } catch {
        Stop-Install "Could not move the new install into place. ($($_.Exception.Message))"
    }
    $Swapping = $false
    $Succeeded = $true
} finally {
    if ($Swapping -and $Backup -and (Test-Path -LiteralPath $Backup)) {
        if (Test-Path -LiteralPath $Prefix) { Remove-Item -LiteralPath $Prefix -Recurse -Force -ErrorAction SilentlyContinue }
        try {
            Move-Item -LiteralPath $Backup -Destination $Prefix
            if (-not $CreatedPrefix) { Write-Host "The previous install at $Prefix was restored." }
        } catch {
            Write-Host "ERROR: could not restore the previous install; it is at $Backup" -ForegroundColor Red
            $KeepBackup = $true
        }
    }
    if (-not $KeepBackup) {
        # After a swap this holds the previous install; otherwise it is empty.
        if ($Hold -and (Test-Path -LiteralPath $Hold)) {
            Remove-Item -LiteralPath $Hold -Recurse -Force -ErrorAction SilentlyContinue
        }
        if ($Stage -and (Test-Path -LiteralPath $Stage)) {
            Remove-Item -LiteralPath $Stage -Recurse -Force -ErrorAction SilentlyContinue
        }
        # Only when empty: an `ldm upgrade` folder may still be in there.
        if ((Test-Path -LiteralPath $StagingRoot) -and @(Get-ChildItem -LiteralPath $StagingRoot -Force).Count -eq 0) {
            Remove-Item -LiteralPath $StagingRoot -Force -ErrorAction SilentlyContinue
        }
        if ($CreatedPrefix -and (Test-Path -LiteralPath $Prefix) -and @(Get-ChildItem -LiteralPath $Prefix -Force).Count -eq 0) {
            Remove-Item -LiteralPath $Prefix -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($BuildVersion) { Write-Host "Installed LDM $BuildVersion into $Prefix" } else { Write-Host "Installed LDM into $Prefix" }

# --- PATH --------------------------------------------------------------------

$PathChanged = $false
if (-not $NoPath) {
    $UserPath = Get-UserPathValue
    $NewUserPath = Set-PathFirst -PathValue $UserPath -Dir $Prefix
    if ($NewUserPath -ne $UserPath) {
        Set-UserPathValue -Value $NewUserPath
        Write-Host "Put $Prefix first on your user PATH."
        $PathChanged = $true
    } else {
        Write-Host "$Prefix is already first on your user PATH."
    }
    # This session too, so `ldm` works straight away.
    $env:Path = Set-PathFirst -PathValue $env:Path -Dir $Prefix
}

# --- Other copies on PATH ----------------------------------------------------

# Windows searches the machine PATH before the user PATH, so a copy there wins
# over this install even though it is first on the user PATH.
$MachinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if ($null -eq $MachinePath) { $MachinePath = '' }
if ($NoPath) { $Effective = $env:Path } else { $Effective = $MachinePath + ';' + (Get-UserPathValue) }
$First = ''
foreach ($Dir in ($Effective -split ';')) {
    if ([string]::IsNullOrWhiteSpace($Dir)) { continue }
    try { $Candidate = [IO.Path]::Combine($Dir, 'ldm.exe') } catch { continue }
    if (Test-Path -LiteralPath $Candidate -PathType Leaf) { $First = $Candidate; break }
}
if ($First -and ($First -ine $ExePath)) {
    Write-Host "WARNING: $First comes first on your PATH, so 'ldm' will still run that copy, not this install." -ForegroundColor Yellow
    Write-Host '  Remove it to use this install:'
    Write-Host "    Remove-Item '$First'"
}

# --- Next step ---------------------------------------------------------------

Write-Host ''
if ($NoPath -and $First -and ($First -ieq $ExePath)) {
    # An upgrade runs with -NoPath, and the install is usually on PATH already.
    Write-Host "'ldm' on your PATH ($First) already runs this install."
} elseif ($NoPath) {
    Write-Host "To use ldm, put $Prefix on your PATH."
} elseif ($PathChanged) {
    Write-Host 'Other open terminals need restarting to see the new PATH.'
}
Write-Host 'Then check the install with:  ldm doctor'
