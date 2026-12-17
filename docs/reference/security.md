# LDM Security Posture & Disclosures

Liferay Docker Manager (LDM) is designed strictly for **local development and demonstration (sandbox)** use. To provide a professional, platform-agnostic experience across macOS, Windows, and Linux, certain intentional security tradeoffs have been made.

## 1. Intentional Network Bindings (0.0.0.0)

LDM binds certain infrastructure components to `0.0.0.0` (all interfaces) instead of `127.0.0.1` (localhost) in specific scenarios:

- **macOS Multi-IP Loopback**: On macOS (Silicon and Intel), Traefik is bound to `0.0.0.0` to ensure that custom hostnames (e.g., `mysite.local`) correctly route back to the Docker containers.
- **Gogo Shell Exposure**: To allow telnet access to the Liferay OSGi console, the Gogo shell listener is bound to `0.0.0.0` inside the container network.
- **Wildcard Port Verification**: When checking if a port is available on the host (in `check_port`), LDM binds a test socket to the address it was asked about -- `0.0.0.0` for the shared infrastructure ports, so that a conflict on any local interface is caught rather than only the one LDM happens to probe. This prevents port allocation conflicts when starting proxy and database containers. The bind test alone is **not** sufficient, and previously this entry claimed a guarantee it does not have: Windows permits a bind to `127.0.0.1:P` to succeed while another socket holds `0.0.0.0:P`, which is exactly how Docker Desktop publishes a container port. LDM-#1417 therefore added a connect probe that runs *before* the bind and treats a reachable listener as conclusive. That probe makes an outbound connection to the port under test and closes it immediately -- it never listens, so it adds no exposure of its own.

**Not among them: client extension services.** A service client extension on a project without SSL publishes a host port so a browser on this machine can reach it. That port is bound where Liferay's own port is -- the project host name's resolved address, or `127.0.0.1` -- never `0.0.0.0`. Until LDM-#2581 it was `0.0.0.0`, which exposed extensions that take object and workflow action calls, and hold OAuth credentials, to the whole local network while the portal stayed on loopback. To publish them more widely on purpose, set `bind_ip` in the project's meta.

**Mitigation**: These bindings are only active while the LDM stack is running. In a standard home/office network, this exposure is limited to the local subnet. Users requiring stricter isolation should use a firewall or VPN.

## 2. Ignored Security Scans (Bandit/Audit Disclosures)

The LDM CI pipeline runs Bandit security scans. We explicitly ignore the following warnings to maintain core functionality:

| Code | Intent & Disclosure |
| :--- | :--- |
| **B103** | Permissive permissions. Used in `cmd_upgrade` to ensure the newly downloaded binary is executable, and -- separately and more broadly -- to make container-shared bind mounts writable by the uid the container runs as. (This entry previously also credited `migrate_layout`; `c91c5123` removed the `chmod` from that method in May 2026, so it no longer sets permissions at all -- see LDM-#1917.) See *Bind-Mount Permissions* below for why the latter is `777` and where. **Mitigation**: All calls are wrapped in `try...except` and LDM prioritizes standard user ownership. |
| **B104** | Hardcoded bind to all interfaces. Required for macOS loopback, Gogo shell access, host port availability checks (especially on Windows WSL2/Hyper-V), and infrastructure setup. |
| **B105** | Hardcoded passwords or tokens. Used for default local development database passwords (e.g., `test`) and transient mount verification tokens. **Mitigation**: These are only used in isolated sandbox environments and are not intended for production secrets. |
| **B108** | Hardcoded /tmp directory. Used only for transient mount verification tokens. |
| **B110 / B112** | `try...except pass/continue` patterns. Used in loops (e.g., tag discovery, project scanning) and cleanup routines where a single failure should not abort the entire operation. |
| **B202** | Tar `extractall` operations. Used for snapshots and samples. **Mitigation**: LDM uses a mandatory `is_within_root` validation before every extraction to prevent Zip Slip / Path Traversal attacks. |
| **B324** | Use of MD5 hashing. Used in `cloud-fetch` for ETag verification and non-cryptographic file integrity checks. |
| **B602 / B603** | Subprocess execution with shell or without absolute paths. Used for complex piping during database snapshots, Windows bridge logic, and rendering the local man page (`cmd_man`). **Mitigation**: Commands are hardcoded or constructed from strictly sanitized internal identifiers. |
| **B604** | Function call with `shell=True`. Used in `is_completion_enabled`, `cmd_completion`, and `cmd_man` to interact with shell builtins and render the local man page. **Mitigation**: All command strings are hardcoded and contain no user-supplied input. |
| **B605** | Start process with a shell. Used in `cmd_log_level` to pipe Gogo shell commands via `nc` for dynamic log adjustment. **Mitigation**: The command string is hardcoded and only sanitized level/category strings are interpolated. |
| **CVE-2026-4539** | Pygments vulnerability. Ignored as LDM only uses Pygments for local console highlighting, posing no remote risk. |

### CodeQL Disclosures (GitHub code scanning)

CodeQL runs on **advanced setup** (LDM-#2438):
`.github/workflows/codeql.yml` analyses `python` and `actions` with the
default query suite, on pushes and pull requests to `master` and weekly.

The python analysis adds a small local query pack,
`.github/codeql/ldm-python-queries/`, configured by
`.github/codeql/codeql-config-python.yml`. Its job is to teach the two
clear-text rules that `UI.redact` and `UI._redact_command_line` sanitize what
they return. Default setup could not do that, because the rules' `Sanitizer`
classes have no models-as-data hook. Without the pack, every trace-log write
was reported as sensitive data in clear text and had to be dismissed by hand.

- The stock `py/clear-text-storage-sensitive-data` and
  `py/clear-text-logging-sensitive-data` queries are excluded. They are
  replaced by copies with the ids `py/ldm-clear-text-storage-sensitive-data`
  and `py/ldm-clear-text-logging-sensitive-data`. The copies carry their own
  ids because a query filter matching the stock ids would also remove them.
- Only the **return value** of a redaction call is trusted. The argument stays
  tainted, so writing the unredacted value is still reported.
- The sanitizer is tied to class `UI` in `ldm_core/ui.py`. If either method is
  renamed or moved, it matches nothing and the alerts come back.
- The logging copy skips sinks under `ldm_core/tests/`.
  `test_trace_log_redaction.py` logs a fake secret on purpose to prove it is
  masked, so an alert there would only report the test working.

Alerts that are correct as rules but wrong in context are dismissed with a
reason, and recorded here so the dismissal is reviewable rather than
invisible.

| Alert | Rule | Location | Disclosure |
| :--- | :--- | :--- | :--- |
| **58** | `py/bind-socket-all-network-interfaces` | `ldm_core/tests/test_base.py` | A test binds a real `0.0.0.0` listener on an ephemeral port (`0`) inside a `with` block that closes it. **The wildcard bind is the assertion, not an oversight**: LDM-#1417 was `check_port` failing to see a `0.0.0.0` listener while probing `127.0.0.1` on Windows, so binding loopback here would delete the behaviour under test. The docstring records why it is deliberately unmocked -- "the bug lived in the gap between what the mocks assumed and what the OS actually does". |

Suppressions are also marked inline with `# codeql[<rule-id>]` next to the
code, so the justification travels with the line rather than living only in a
dismissal on GitHub.

## 3. Bind-Mount Permissions on Container-Shared Trees

LDM applies `chmod 777` to the project and infrastructure directories it
bind-mounts into containers. This is deliberate, it is not a leftover, and
LDM-#1507 audited every site that does it. The reasoning is recorded in full
on `reclaim_volume_permissions()` in `ldm_core/utils.py` and restated in a
comment at each call site; the summary is:

- The containers LDM runs write to these trees as **uid 1000** -- the official
  `elasticsearch:8.x` image (`liferay-search-global`, started with no
  `--user`), and the Liferay image's Tomcat/Equinox process.
- The host user is not uid 1000. It is 501 on macOS and typically 1001 on
  Linux CI.
- A bind mount performs **no uid translation on native Linux**. LDM's
  permission reclamation chowns to the host uid, so at `750` the container is
  locked out of a tree it must read *and* write. `770` and `775` do not help
  either: the container uid is not in the host user's group, so the "other"
  class is the only one both parties fall into.

This was established the hard way. LDM-#599 hardened the reclamation default
from `777` to `750`; that broke Elasticsearch and Liferay on native Linux, and
LDM-#645 ("restore native linux cross-container mapping") re-widened the
affected sites one release later. Tightening one of them again reproduces that
regression. macOS and Windows hide the problem, because Docker Desktop's
virtiofs/gRPC-FUSE mounts present files as the host user regardless of mode --
which is why LDM-#599 shipped before anyone noticed.

**Scope**: the widening is confined to per-project and per-infrastructure
directories under the project root and `~/.ldm/infra`, plus the Elasticsearch
data and snapshot repositories. It is never applied to LDM's own configuration
or credentials: `~/.ldm/config` is `700` and the files inside it, including
target tokens, are `600`.

The per-directory detail differs by code path and this paragraph used to gloss
it as "data, state, logs, deploy, osgi, files, configs", which read as a
specification of behaviour that does not hold (LDM-#1942):

| tree | pre-boot | snapshot reclaim |
|---|---|---|
| `deploy`, `files`, `configs`, `logs`, `modules` | widened | uid 1000, `777` |
| `marketplace` | not widened | uid 1000, `777` (since LDM-#1941) |
| `data`, `state` | widened | **host uid, `755`** -- deliberately not `777`, because LDM-388 showed `777` broke Elasticsearch on restore |
| `routes` | widened | **not reclaimed** |
| `scripts` | not widened | not reclaimed |
| `osgi/client-extensions` (`cx`), `client-extensions` (`ce_dir`) | `cx` widened | **neither reclaimed** |

`osgi` in the old wording was a gloss over three different answers:
`osgi/state` takes the host-uid `755` treatment, `osgi/marketplace` joined the
`777` set only with LDM-#1941, and `osgi/client-extensions` is not reclaimed at
all.

Whether the two client-extension trees *should* be reclaimed is open on
LDM-#1942 and is deliberately not guessed at: one of them is the developer's own
git-managed source, which this code would chown away.

**Mitigation**: `750` remains the default of `reclaim_volume_permissions()`, so
any future caller with no container on the other side of the mount gets least
privilege without asking. Widening is opt-in per call site and each opt-in
carries a comment naming the container and uid it exists for. As stated at the
top of this document, LDM is a local development tool; these directories hold
sandbox project data on a developer machine, not production data.

## 4. Hardened Command & Data Processing

Following our commitment to local security, the following hardening measures are implemented:

- **Native Command Piping**: Database restore and snapshot operations now use native OS-level process piping (stdin/stdout) instead of `shell=True`. This eliminates the risk of shell injection while maintaining performance for large database dumps.
- **XXE Protection**: Liferay XML license parsing uses a regex-based extraction layer instead of a standard XML parser. This provides absolute immunity to XML External Entity (XXE) attacks.
- **Identifier Sanitization**: All project IDs, container names, and environment identifiers are strictly sanitized to allow only alphanumeric characters, preventing malicious path or command injection via project metadata.
- **Snapshot Integrity Verification**: LDM generates SHA-256 checksums for all project snapshots. During recovery or import, the tool validates the archive against this checksum to detect accidental corruption or accidental tampering. Note that this provides *integrity* (data validity) but not *authenticity* (proof of origin), as the checksum files are stored alongside the data in the local filesystem.

## 5. Sensitive Data Masking (Log Redaction)

LDM implements a proactive redaction layer to prevent the accidental logging of sensitive information in clear-text.

- **Automatic Redaction**: Common sensitive keys (e.g., `PASSWORD`, `SECRET`, `TOKEN`, `AUTH`) are automatically masked with `[REDACTED]` in all command execution logs and verbose output.
- **Local Focus**: While LDM is a sandbox tool and developers are responsible for their local environment, this measure ensures that even when sharing logs for troubleshooting, sensitive credentials remain protected.

## 6. SSL Trust (mkcert)

LDM uses `mkcert` to provide a "Green Lock" experience for projects that use SSL. This requires installing a local Certificate Authority (CA) on your machine. It is optional: projects on `localhost` or `*.localhost` run over HTTP without it, and LDM sets it up only when a project first needs SSL, asking first (LDM-#2515).

- **Risk**: If your private CA key is compromised, an attacker could spoof websites on your local machine.
- **Mitigation**: LDM stores certificates in `~/liferay-docker-certs`. Ensure this directory is kept private.

## 7. Sudo & Internalized Elevation

To keep everything in your home folder owned by you, **LDM refuses to run with the `sudo` prefix or as `root`, for every command.** Until v2.28.0, `ldm system upgrade` and `ldm system fix-hosts` were exempt. Neither needs to be: both ask for elevation themselves for the one step that needs it. From v2.28.0, LDM is installed in a folder you own (`~/liferay/ldm`), so running it as root would run code any process of yours can change with root's privileges (LDM-#2520).

Three overrides allow root, for containers and CI images where root is the only user: the environment variable `LDM_ALLOW_ROOT=true`, running under GitHub Actions (`GITHUB_ACTIONS=true`), or a file named `.ldm_allow_root` beside LDM's code. Use them only where there is no other account.

The tool utilizes a "Just-in-Time" elevation strategy. It runs as your standard user and only invokes `sudo` internally for specific system-level operations:

- **`ldm fix-hosts`**: Requests elevation to append entries to `/etc/hosts`. On Windows the edit runs in an elevated PowerShell (UAC prompt) that LDM waits for; the script is passed as `-EncodedCommand`, so nothing in it is reinterpreted on the way, and its exit code decides success.
- **`ldm upgrade`**: From v2.28.0 an upgrade needs no elevation: it installs into `~/liferay/ldm`. Moving an older install there asks once, to replace a root-owned `/usr/local/bin/ldm` with a symlink to the new install. Upgrading to a release before v2.28.0 still requests elevation to replace a binary in a system path such as `/usr/local/bin`.

This ensures that all project data and temporary files remain owned by your local user, preventing permission-related lockouts.

## 8. Secrets Prevention & Commit Gates

LDM integrates Yelp's `detect-secrets` scanner into its pre-commit hook suite to block credentials, API keys, and passwords from ever being committed.

- **Baseline Exceptions**: Legacy false positives or mock credentials required for unit testing are documented in `.secrets.baseline` (containing hashed values of the ignored strings) so they do not block development.
- **Manual Scanning**: To scan all tracked files in the workspace at any time:

  ```bash
  .venv/bin/python3 -m pre_commit run detect-secrets --all-files
  ```

- **Release commits**: `scripts/release.py` lets `.secrets.baseline` into a
  bump or promote commit only when it differs from `HEAD` in nothing but
  `line_number` and `generated_at` -- the drift caused by adding lines above a
  recorded finding. Any other change refuses the release, so a newly recorded
  secret can never ride a release commit (LDM-#2512).
- **Updating Exceptions**: If a new safe mock key is flagged as a false positive, append it to the baseline:

  ```bash
  detect-secrets scan --baseline .secrets.baseline
  ```

### 💡 Reusing Secrets Prevention in Other Projects

To implement equivalent commit-blocking gates in your other repositories:

#### Option A: Yelp's `detect-secrets` (Python/Baseline approach)

Excellent for projects that already use Python or where you want a baseline file to manage exceptions. Add this to your `.pre-commit-config.yaml`:

```yaml
  - repo: https://github.com/Yelp/detect-secrets
    rev: v1.5.0
    hooks:
      - id: detect-secrets
        args: ['--baseline', '.secrets.baseline']
```

Generate the baseline file initially via `detect-secrets scan > .secrets.baseline` and track it in git.

#### Option B: Gitleaks (Compiled Go Binary / Fingerprint approach)

A fast, single-binary alternative that requires no Python runtime. Add this to your `.pre-commit-config.yaml`:

```yaml
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.18.2
    hooks:
      - id: gitleaks
```

To ignore mock keys or false positives, create a `.gitleaksignore` file in the root of the project to catalog exceptions by fingerprint or commit hash:

```ini
# .gitleaksignore
# Add mock tokens or hashes here to prevent them from blocking commits.
# Format: [fingerprint_hash] OR [commit_hash]
f7e5b56e5e4e6e94fe5de5424e66fef84be863f385
```

---

**LDM is not a production orchestrator.** Never use LDM to host publicly accessible Liferay instances or sensitive production data.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-17* | *Last Reviewed: 2026-12-17*
