# Install on macOS

## LDM v2.28.0 and later (recommended)

Run the installer as your normal user -- **no `sudo`**:

```bash
curl -fsSL https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.sh | sh
```

It installs LDM into `~/liferay/ldm` (an existing `~/Liferay` folder is used
as it is, never renamed), choosing the Apple Silicon or Intel build
automatically. Everything LDM runs -- the launcher, its own
bundled Python and its libraries -- stays in that folder, so the host needs no
Python of its own. The download is checked against the release's
`checksums.txt` before anything is installed.

It then puts `ldm` on your `PATH`: through a link in `~/.local/bin` when that
folder is already on your `PATH`, otherwise by adding a clearly marked block to
your shell profile (`~/.zshrc`, `~/.bashrc`, or `~/.profile`). Open a new
terminal, then check the install:

```bash
ldm --version
ldm doctor
```

Running the installer again upgrades or repairs the install. The new version is
downloaded and unpacked inside the install, in `~/liferay/ldm/.staging`, then
swapped in, and the old one is put back if anything fails. Nothing is
downloaded to `/tmp`, so endpoint-protection exclusions for `~/liferay/ldm`
cover the downloads too; `ldm upgrade` stages there as well, and `.staging` is
removed when the installer finishes. If an older `ldm` (for example
`/usr/local/bin/ldm`) would still run first, the installer warns and shows how
to remove it.

Options go after `sh -s --`:

```bash
# A specific release, or a pre-release
curl -fsSL https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.sh | sh -s -- --version v2.28.0

# See what it would do, change nothing
curl -fsSL https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.sh | sh -s -- --dry-run
```

| Option | Effect |
| --- | --- |
| `--version vX.Y.Z` | Install this release (default: the latest). |
| `--archive FILE` `--checksums FILE` | Install from an archive and `checksums.txt` you downloaded yourself (offline installs). |
| `--base-url URL` | Download from a mirror that holds the release assets. |
| `--prefix DIR` | Install somewhere other than `~/liferay/ldm`. |
| `--no-path` | Leave `PATH`, shell profiles and `~/.local/bin` alone. |
| `--dry-run` | Print the plan and exit. |

The installer refuses to run as root or under `sudo`.

## Earlier versions (before v2.28.0)

> [!WARNING]
> **Single-file downloads are unsupported.** The single-file builds
> (`ldm-macos-arm64`, `ldm-macos-x86_64`, `ldm-linux` and `ldm-windows.exe`)
> are no longer supported, and they stop being published at the end of
> January 2027. Use the installer above. If you already run one,
> `ldm upgrade` moves it into `~/liferay/ldm` (`ldm upgrade --repair` when it
> is already the latest version).

Releases before v2.28.0 ship a single-file binary. Copy and run the block
specific to your environment:

### macOS (Apple Silicon)

```bash
sudo curl -L https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/ldm-macos-arm64 -o /usr/local/bin/ldm
sudo chmod +x /usr/local/bin/ldm
ldm --version
```

### macOS (Apple Intel)

```bash
sudo curl -L https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/ldm-macos-x86_64 -o /usr/local/bin/ldm
sudo chmod +x /usr/local/bin/ldm
ldm --version
```

### Linux / WSL2 (Native Linux)

```bash
sudo curl -L https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/ldm-linux -o /usr/local/bin/ldm
sudo chmod +x /usr/local/bin/ldm
ldm --version
```

> [!IMPORTANT]
> **macOS/Linux Runtime Requirement (before v2.28.0):** These single-file binaries for macOS and Linux require **Python 3.10 or higher** installed on the host machine. If running `ldm --version` fails with a traceback (e.g. `TypeError: unsupported operand type(s) for |`), please install or update Python (on macOS, you can run `brew install python@3.12`).

<!-- -->

**Using [Homebrew](https://brew.sh/):**

```bash

# Install the Docker CLI and OpenSSL
brew install docker docker-compose openssl
```

**Using [MacPorts](https://www.macports.org/):**

```bash

# Install the Docker CLI and OpenSSL
sudo port install docker docker-compose openssl
```

## Advanced: Local HTTPS (optional)

`mkcert` is **not** needed for the default setup: projects run at
`http://localhost:8080` or `http://<project>.localhost` with no certificate.
It is needed only when a project uses SSL -- `--ssl`, or a custom domain such
as `acme.demo`, which enables SSL by default. LDM offers to set it up the first
time that happens, or you can install it yourself now. See
[Networking & DNS](../reference/networking.md#local-https-mkcert).

```bash
brew install mkcert nss
mkcert -install   # adds a local CA to your trust store; may ask for your password
```

With MacPorts: `sudo port install mkcert nss`, then `mkcert -install`.

> [!TIP]
>
> **WSL2 Users:** Run the installer (or, before v2.28.0, use the `ldm-linux` binary) inside your WSL terminal. For local HTTPS, install `mkcert` inside the Linux environment (`sudo apt update && sudo apt install mkcert libnss3-tools`).
>
> **Seamless WSL SSL (Green Lock):** To make your Windows browser (Edge/Chrome) trust LDM certificates generated inside WSL, you must share the Root CA:
>
> 1. In **PowerShell**, find your Windows CA path: `mkcert -CAROOT`
> 2. In **WSL**, point to that path by adding this to your `.bashrc` or `.zshrc`:
>    `export CAROOT="/mnt/c/Users/<your_user>/AppData/Local/mkcert"`
> 3. Run `mkcert -install` inside WSL. This links the Linux environment to the Windows-trusted authority.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-23* | *Last Reviewed: 2026-12-23*
