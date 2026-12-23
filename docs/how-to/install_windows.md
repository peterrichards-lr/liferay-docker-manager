# Install on Windows

## LDM v2.28.0 and later (recommended)

Open a **normal (non-elevated) PowerShell** -- no Administrator rights are
needed, and the installer refuses to run elevated -- and run:

```powershell
irm https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.ps1 | iex
```

It installs LDM into `%USERPROFILE%\liferay\ldm` (an existing
`%USERPROFILE%\Liferay` folder is used as it is, never renamed), checks the
download against the release's `checksums.txt`, and puts that folder first on
your **user** `PATH`. `ldm` works in the same window straight away; other open
terminals need restarting. Then check the install:

```powershell
ldm --version
ldm doctor
```

LDM runs entirely from that folder: nothing is unpacked to `%TEMP%` when it
starts. Running the installer again upgrades or repairs the install: the new
version is downloaded and unpacked inside the install, in
`%USERPROFILE%\liferay\ldm\.staging`, then swapped in, and the old one is put
back if anything fails. Nothing is downloaded to `%TEMP%`, so
endpoint-protection exclusions for the install folder cover the downloads too;
`ldm upgrade` stages there as well, and `.staging` is removed when the
installer finishes. Close any running `ldm` first. If an older `ldm.exe`
would still run first -- one on the machine `PATH`, which Windows searches
before the user `PATH` -- the installer warns and shows how to remove it. A copy
from the earlier instructions below, in `%USERPROFILE%\bin`, is simply no
longer first and can be deleted.

To pass options, run the script as a script block:

```powershell
# A specific release, or a pre-release
& ([scriptblock]::Create((irm https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.ps1))) -Version v2.28.0

# See what it would do, change nothing
& ([scriptblock]::Create((irm https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.ps1))) -DryRun
```

| Option | Effect |
| --- | --- |
| `-Version vX.Y.Z` | Install this release (default: the latest). |
| `-Archive FILE -Checksums FILE` | Install from `ldm-windows.zip` and `checksums.txt` you downloaded yourself (offline installs). |
| `-BaseUrl URL` | Download from a mirror that holds the release assets. |
| `-Prefix DIR` | Install somewhere other than `%USERPROFILE%\liferay\ldm`. |
| `-NoPath` | Leave the user `PATH` alone. |
| `-DryRun` | Print the plan and exit. |

## Earlier versions (before v2.28.0)

> [!WARNING]
> **Single-file downloads are unsupported.** The single-file builds
> (`ldm-macos-arm64`, `ldm-macos-x86_64`, `ldm-linux` and `ldm-windows.exe`)
> are no longer supported, and they stop being published at the end of
> January 2027. Use the installer above. If you already run one,
> `ldm upgrade` moves it into `~/liferay/ldm` (`ldm upgrade --repair` when it
> is already the latest version).

Releases before v2.28.0 ship a single `ldm-windows.exe`. Open PowerShell as an Administrator and run:

```powershell
# Create a bin folder if it doesn't exist
New-Item -ItemType Directory -Force -Path "$HOME\bin"

# Download the executable
Invoke-WebRequest -Uri "https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/ldm-windows.exe" -OutFile "$HOME\bin\ldm.exe"

# Add to your User PATH (one-time setup)
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";$HOME\bin", "User")

# Verify (in a new terminal window)
ldm --version
```

---

Windows does not include all the optional developer tools by default.

> [!IMPORTANT]
> **Terminal Encoding:** Older Windows consoles (cmd.exe / PowerShell 5) may have trouble displaying Unicode symbols (●, ✅). LDM **v2.4.26-beta.37+** automatically detects these terminals and switches to safe ASCII fallbacks. For the best experience, we recommend using **Windows Terminal**.

## 1. Enable Telnet Client (Administrator PowerShell)

Open PowerShell **as an Administrator** to enable Telnet (required for OSGi Gogo Shell access):

```powershell
Enable-WindowsOptionalFeature -Online -FeatureName TelnetClient
```

### 2. Install OpenSSL (Chocolatey or Scoop)

LDM uses `openssl` for certificate checks in `ldm doctor`. You can use either Chocolatey or Scoop.

**Option A: Chocolatey** (Requires Administrator PowerShell)

```powershell
choco install openssl
```

**Option B: Scoop** (Run as a Standard User!)
_Note: Scoop refuses to run as Administrator. Run these in a standard, non-elevated PowerShell:_

```powershell
# 1. Install Scoop (The Package Manager)
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser; iwr -useb get.scoop.sh | iex

# 2. Install Git (Required for Scoop Buckets and OpenSSL)
scoop install git

# 3. Install OpenSSL
# Note: We use openssl-mingw instead of the default openssl to bypass a broken 
# global Scoop dependency (innounp 404 error) that affects the standard installer.
scoop install openssl-mingw
```

### 3. Advanced: Local HTTPS (optional)

`mkcert` is **not** needed for the default setup: projects run at
`http://localhost:8080` or `http://<project>.localhost` with no certificate.
It is needed only when a project uses SSL -- `--ssl`, or a custom domain such
as `acme.demo`, which enables SSL by default. LDM offers to set it up the first
time that happens (via Scoop when it is installed), or you can install it
yourself now. See
[Networking & DNS](../reference/networking.md#local-https-mkcert).

With Chocolatey (Administrator PowerShell):

```powershell
choco install mkcert
mkcert -install
```

With Scoop (standard PowerShell), then initialise the trust store from an **Administrator PowerShell**:

```powershell
scoop bucket add extras
scoop install mkcert
# Then, as Administrator:
mkcert -install
```

## Windows reserved port ranges

Windows reserves blocks of TCP ports, usually for Hyper-V or WSL via WinNAT.
A bind inside one fails with a message that reads like a permissions problem
and is not:

```text
ports are not available: exposing port TCP 0.0.0.0:3001 -> 127.0.0.1:0:
listen tcp4 0.0.0.0:3001: bind: An attempt was made to access a socket in a
way forbidden by its access permissions.
```

Nothing is listening on a reserved port, so every "what is using this port"
check comes back empty. List the ranges with:

```powershell
netsh interface ipv4 show excludedportrange protocol=tcp
```

**LDM allocates around these automatically.** Ports it chooses itself -- the
host ports of client-extension services, and the proxy ports -- skip reserved
ranges, and a stored port that has since fallen inside one is replaced rather
than reused. The ranges move when the host or WinNAT restarts, so this is
re-checked on each run rather than decided once.

A port you pin _explicitly_ is still yours to choose, so `--port` or
`--ssl-port` pointing into a reserved range will still fail. Pick another, or
free the range: restarting Docker Desktop usually does it and is the safe
option. Restarting WinNAT (`net stop winnat` then `net start winnat`, from an
elevated prompt) also works but disrupts WSL2 and the Docker Desktop WSL2
backend -- run `wsl --shutdown` afterwards to restore them.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-23* | *Last Reviewed: 2026-12-23*
