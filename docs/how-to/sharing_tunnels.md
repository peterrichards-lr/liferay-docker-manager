# Sharing & Tunnels: Exposing Liferay to the Internet

LDM provides a unified interface (`ldm share`) to securely expose your local Liferay environment or containers to the public internet. This is essential for:

- Testing external webhooks (e.g., payment gateways, external CI pipelines).
- Integrating with SaaS services that require a callback URL.
- Sharing your local development environment with colleagues or clients.

---

## Sharing Providers

LDM supports two distinct tunneling providers:

### 1. lfr-tunnel (Default)

`lfr-tunnel` is a lightweight, host-side Go client that routes traffic from public wildcard subdomains (`*.lfr-demo.se` and `*.lfr-demo.online`) directly to your local ports.

- **Pros**: Runs natively on the host, lowest CPU overhead, supports wildcard routing.
- **Requirements**: an installed `lfr-tunnel` client. LDM does not install
  or update one -- the client is distributed by its own project and upgrades
  itself (`lfr-tunnel -upgrade`). LDM looks for it, in order, at
  `LDM_LFR_TUNNEL_BIN` (or `LFR_TUNNEL_BIN`), `lfr_tunnel_bin` in `~/.ldmrc`,
  the endpoint-protection-approved location `~/liferay/lfr-tunnel/lfr-tunnel`
  (`%USERPROFILE%\liferay\lfr-tunnel\lfr-tunnel.exe` on Windows), your
  `PATH`, and finally the legacy `~/.ldm/bin`. If none is found,
  `ldm share start` stops with `No lfr-tunnel client found.` and gives the
  installer command.
- **LDM never runs a client from anywhere else** (LDM-#2562). A copy on `PATH`
  or in `~/.ldm/bin` is used only if it *is* the approved binary (a symlink
  to it). Any other copy -- an old `runningpoc\bin` install, a Homebrew or
  Scoop copy -- is named and skipped, never executed, not even to read its
  version: running it is what endpoint protection blocks. LDM prints the
  installer command (`curl -fsSL https://tunnel.lfr-demo.se/install.sh | sh`,
  or `irm https://tunnel.lfr-demo.se/install.ps1 | iex` on Windows) and links
  lfr-tunnel's guide to
  [moving an older install](https://github.com/peterrichards-lr/lfr-tunnel/blob/master/docs/infosec.md#moving-an-older-install).
  `ldm doctor` reports the same without running anything, and also warns when
  a stray copy earlier on `PATH` would shadow a good install in your shell.
  Its `lfr-tunnel Client` row names the path of the client it found (LDM-#2577).
- **An explicit override still runs.** `LDM_LFR_TUNNEL_BIN` or `lfr_tunnel_bin`
  pointing outside the approved location is your choice, and is used with a
  warning -- legitimate on a machine without Liferay's endpoint protection.

> [!WARNING]
> **EDR / SentinelOne Quarantine:** Corporate endpoint protection (such as SentinelOne) may quarantine an `lfr-tunnel` binary it does not recognise. Install the client with its own installer to `~/liferay/lfr-tunnel/lfr-tunnel` -- the path endpoint protection is configured to allow -- rather than anywhere else. LDM never runs a different binary it finds on `PATH` or in the legacy `~/.ldm/bin`; it names it and moves on.
>
> **The Solution:** If you cannot install a host binary at all, use the **`lfr-tunnel-docker`** (Zero-Install) provider instead. It runs the exact same client inside the isolated project Docker Compose network, bypassing host-level EDR checks entirely. Set it via `--share-provider lfr-tunnel-docker` on startup:
>
> ```bash
> ldm run <project> --share --share-provider lfr-tunnel-docker --share-subdomain pjrtest
> ```

### 2. lfr-tunnel-docker (Zero-Install)

Runs the exact same `lfr-tunnel` client, but completely isolated as a service sidecar inside your project's `docker-compose.yml` stack.

- **Pros**: 100% immune to SentinelOne/EDR host-level alerts that block unknown Go binaries on macOS/Windows. Runs in sync with the project's lifecycle (`ldm run` / `ldm stop`), requiring zero manual background process management.
- **Resource Constraints**: Optimized to consume absolute minimal resources (CPU is restricted to a maximum of `0.10` cores with `0.05` reservations, and memory is bound to a maximum of `50M` with `20M` reservations).
- **Direct Tomcat Bypass**: Directly connects to the `liferay` container internally on Tomcat's port `8080` (rather than routing through the Traefik proxy), which resolves Host header/Virtual Host url conflicts for external redirect services.
- **Image**: `peterjrichards/lfr-tunnel:latest` unless you pass `--share-image`.
- **Token**: never written to the project. The compose file names
  `LFT_CLIENT_TOKEN` without a value, and LDM supplies it from wherever
  `ldm share` found it (see [Authentication](#authentication-for-liferay-tunnel-lfr-tunnel))
  through the environment when it starts
  the stack. A project's `.env` used to carry the token in plain text; LDM
  removes that line the next time it configures the sidecar, and says so.
  Starting the sidecar with a bare `docker compose up` therefore needs
  `LFT_CLIENT_TOKEN` exported in your shell.
- **Gateway**: not pinned, so the client elects the nearest gateway and fails
  over -- the same rule as the native client (see *Pinning a gateway* below).
  That needs an image of v1.52.12 or later, which reads `LFT_CLIENT_BOOTSTRAP`.
  For `:latest`, whose release the tag does not say, `share start` asks the
  image (`docker run --rm <image> -version`) before writing the compose file
  and records the answer in the project. An older image, or one whose version
  cannot be read, is given `LFT_CLIENT_SERVER` instead, which works on every
  image but pins it (LDM-#2542). The address `share start` prints is the one
  the sidecar registered in the region it elected, read from the sidecar
  itself (LDM-#2570).
- **Start and stop**: `share start` gives `docker compose up` five minutes,
  pull included, and stops it with a message naming what it was waiting for
  instead of waiting for ever. `share stop` says when there was no tunnel
  container to remove (LDM-#2600).

#### Conceptual Flow

```text
  Public User
      │ (HTTPS via leased subdomain: e.g., my-subdomain.lfr-demo.se)
      ▼
  VPS Server Gateway (lfr-tunneld)
      │ (WebSockets over TCP)
      ▼
  lfr-tunnel Client (Docker Sidecar Service in Project Network)
      │ (Bypasses local Nginx/Traefik proxy completely)
      ▼ (Internal Docker Network Routing)
  liferay Container (Tomcat Port 8080)
```

### 3. ngrok

`ngrok` runs as a sidecar container inside your project's Docker Compose stack, creating a secure tunnel to ngrok's edge servers.

- **Pros**: Fully self-contained, isolated within the project stack.
- **Requirements**: Requires a free ngrok account and Auth Token.

---

## Direct CLI Usage (`ldm share`)

You can manage tunnels at any time using the `ldm share` command group.

### Start a Tunnel

To share a running project context:

```bash
ldm share start [project] --provider lfr-tunnel --subdomain my-subdomain --ports 8080
```

- If `--provider` is omitted, LDM defaults to `lfr-tunnel`.
- If `--domain` is omitted, the client picks a gateway itself by latency and
  fails over automatically if that gateway goes down. Naming a known gateway
  with `--domain` **pins** it, which disables both — useful when you need a
  specific region, but the tunnel will stay down for the duration if that
  gateway stops. LDM warns when a run is pinned.
- If `--subdomain` is omitted, it defaults to the subdomain carried by
  `--domain` (see *What `--domain` accepts* below), and failing that to the
  project name.
- LDM prints the address it is about to claim before it connects, **and where
  each half of it came from**:

  ```text
  ℹ  Will share at: https://peters.lfr-demo.se
  ℹ    subdomain 'peters' from the command line, domain 'lfr-demo.se' from --domain
  ```

  The second line matters more than it looks. The resolution order is a flag,
  then the project's `meta`, then `~/.ldmrc`, then a prompt, then LDM's
  default -- and two of those are written by LDM itself, so a value can be in
  play that nobody remembers choosing. A domain arriving from a machine-wide
  pin now says so:

  ```text
  ℹ    subdomain 'peters' from the command line, domain 'dev.example.com' from ~/.ldmrc
  ```

- That first line is a plan, not a result: the address is live only once
  `🌍 Public Tunnel Active` is printed. If the tunnel fails, LDM says
  `Nothing was shared: <address> is not live` (LDM-#2552). When the gateway
  reports `Downstream Offline` -- nothing answered on the project's port --
  LDM also says what the project is doing: not running (`ldm start`), Liferay
  still starting (wait for `ldm status`), failing its healthcheck
  (`ldm logs`), or running with nothing on that port. In that last case it
  names the port the project publishes, or says it publishes none when it is
  an SSL project served through LDM's proxy (LDM-#2551, LDM-#2604). A stopped
  project is refused before any tunnel starts.

- If `--ports` is omitted, LDM shares the project's own port -- the `port` in
  its `meta`, 8080 unless you chose another -- and says so:

  ```text
  ℹ    local port 8095 from project 'my-project'
  ```

  An SSL project on a custom host is the exception: LDM serves it through its
  proxy only and publishes no local port, so `share start` refuses it rather
  than share a port that may belong to another project. Share it with the
  lfr-tunnel-docker provider (which reaches Liferay inside Docker), run it
  with `--no-ssl`, or name a port with `--ports` (LDM-#2567).

  Name `--ports` to share anything else, such as a client extension
  alongside Liferay (`--ports 8095,3000`). A project's `LCP.json` is not
  used: the ports it lists are the container's, not the host port LDM
  published.

  Only when no project is found does LDM look further: first for an
  `LCP.json` in the current directory, taking each entry's `port`, then the
  tunnel client auto-discovers what to expose. Discovery considers any
  running Liferay or LDM container on host port 80, 443, 8080 or 3000, so it
  can pick a *different* project, or LDM's own proxy -- which is why LDM no
  longer relies on it for a project it knows (LDM-#2397).

- **The tunnel is judged healthy by the port you asked for.** LDM waits for
  the client to report the tunnel connected, authenticated and leased. If the
  client still calls it unhealthy only because of its destination, LDM checks
  the first port you named:
  - lfr-tunnel releases before the strict `-ports` change always checked 8080,
    whatever `--ports` said. So a project on another port failed with "Local
    target port 8080 is not responsive", and LDM stopped a working tunnel.
  - Later releases check every port. A secondary port that is still starting,
    such as a client extension, is now a warning naming it, not a failed share.

- **A name that must be reserved is refused before the client starts.** With
  lfr-tunnel v1.52.13 or later, LDM first runs `lfr-tunnel check-subdomain
  <name>`. When the name is free but must be reserved in the portal first, or
  your reservation quota is full, it stops there and says so, instead of
  starting the client and reporting the gateway's 403. A name that is taken
  (perhaps by this project's own running tunnel) or an answer that does not
  come leaves the start to report as before (LDM-#2553).

- **On Windows the tunnel outlives the terminal.** The client is started
  detached from LDM's console, so closing the terminal no longer ends the
  share (LDM-#2554).

- The client is started with `-preserve-host`, so Liferay sees the public
  host name. Without it, Liferay saw `127.0.0.1` and sent sign-in redirects
  to `https://127.0.0.1/` (LDM-#2398). The `lfr-tunnel-docker` sidecar has
  always done this.

- **A connected tunnel is not stopped because a lookup missed it.** If
  `-status-json` does not report the tunnel but the client's inspector says
  it is connected and healthy under this subdomain, LDM warns and keeps the
  share. When the inspector that answered belongs to another tunnel, the
  failure says so ("Status Lookup Failed") instead of the old, contradictory
  "Connection state is 'connected'" (LDM-#2503).

- **A `*.localhost` host name is this machine.** The client is given
  `-target-host` only for a project whose `host_name` is a real host: for
  `localhost` and for any `*.localhost` name (loopback by RFC 6761) it dials
  `127.0.0.1`, where LDM publishes the port. Such a name also does not let the
  native provider through for a project on a remote node.

### Default admin credentials

A shared instance is on the public internet. Before a tunnel starts, LDM checks
whether the instance still accepts the default admin login
(`test@liferay.com` with the default password) -- one authenticated request to
the instance's own Headless API. If it does, anyone with the URL can sign in as
an administrator, so LDM asks before sharing it. Under `-y` it refuses, with
exit code `1`, and nothing is shared.

Change the administrator's password in the portal, or say you mean it:

```bash
ldm share start --allow-default-credentials
ldm start my-project --share --allow-default-credentials
```

The check applies however the share starts: `share start`, and `run`, `start`,
`import` or `quickstart` with `--share`. If LDM cannot reach the instance to
check, it warns and shares. `--dry-run` skips the check.

With the `lfr-tunnel-docker` provider the tunnel is a sidecar in the project's
stack, and it is held back when the stack starts: the containers come up
without it, the check runs once the portal answers, and only then is the
sidecar started. A refusal leaves it stopped, so the instance is never public.
A plain `ldm start` (without `--share`) does not restart the sidecar either;
it says so, and `ldm share start <project>` shares the project again.

### What `--domain` accepts

`--domain` takes three different kinds of value, and LDM tells them apart
rather than requiring you to know which is which:

| You pass | LDM reads it as | Result |
| :--- | :--- | :--- |
| `lfr-demo.se` | a known gateway base domain | `<subdomain>.lfr-demo.se`, gateway pinned |
| `peters.lfr-demo.se` | a host **on** a known base domain | subdomain `peters` on `lfr-demo.se`, gateway pinned |
| `dev.example.com` | a custom domain | `dev.example.com` itself, for this project only -- see below |
| `default` | the standard gateway | `<subdomain>.lfr-demo.online`, ignoring any stored domain |

### Custom domains

A custom domain is a hostname you own, pointed at the gateway with a CNAME
record and registered to you in the Liferay Tunnel portal. Liferay Tunnel
serves it as the **whole** public hostname -- nothing is prepended -- and one
live tunnel holds it at a time. The default quota is one custom domain per
user.

```bash
ldm share start my-project --domain dev.example.com
```

```text
ℹ  Will share at: https://dev.example.com
```

What LDM does with it (LDM-#2503):

- **It is per project.** LDM passes `-domain dev.example.com` to the client
  and records the domain in the project's meta (`share_custom_domain`), so a
  later `ldm share start my-project` or `ldm run --share` asks for it again.
  `--domain default` (or a gateway domain) clears it.
- **It is never taken from shared configuration.** A custom domain in
  `~/.ldmrc`, or one an earlier LDM copied into a project's `share_domain`,
  would have every project ask for the same domain. LDM warns that it is not
  using it, and the share comes up on `<subdomain>.<default gateway>`. Name it
  with `--domain` on the one project that should have it.
- **A second project is warned, not refused.** If another project also stores
  the same custom domain, `share start` names it before starting: only one of
  them can be shared at a time. If that other share is live, the gateway
  refuses this one, and LDM says which project is the likely holder.
- **Liferay is configured for it.** `web.server.host` is the custom domain,
  and it is added to `virtual.hosts.valid.hosts`.
- **The address comes from the client.** The subdomain is still passed, so
  `-status-json -subdomain <subdomain>` finds the tunnel; the public URL is
  read from its `public_urls`, never composed.
- **Refusals are explained, not timed out.** The client's `-background` start
  exits within about 20 seconds when the gateway refuses, and LDM reports the
  cause with the gateway's own line: the domain is already in use by another
  tunnel (409), registered to someone else or in quarantine (409), not
  registered to you (403), or over your custom-domain quota (403). A refused
  share leaves the project's settings as they were, so the next share does not
  request the refused domain again (LDM-#2569). One custom domain serves one
  tunnel: to share two projects at once, register a second custom domain and
  pass it with `--domain`.

Requirements:

- **lfr-tunnel v1.52.12 or later.** Older clients write a custom-domain
  tunnel's status under an empty name, so `-status-json` cannot find it and the
  health check would stop a working tunnel -- what happened in v2.26.16-pre.1.
  LDM refuses a custom domain on an older client, before writing anything to
  the project, and tells you to run `lfr-tunnel -upgrade`.
- **On `lfr-tunnel-docker`, an image of v1.52.12 or later** (LDM-#2543). LDM
  asks the image its version before writing anything, and refuses an older
  one, or one whose version it cannot read: an older image ignores
  `LFT_CLIENT_CUSTOM_DOMAIN` and would share on the gateway's address instead.
  The sidecar's refusals arrive as a container exit, so LDM reads them from the
  container's log and explains them as above.

### Asking for the standard gateway

The domain is **sticky**. LDM records it in the project's meta, so a custom
domain set once is reused by every later `ldm share start` for that project --
including one where you only passed `--subdomain`:

```bash
ldm share start my-project --subdomain peters
#  -> still uses the custom domain set weeks ago
```

Pass `default` (or `standard`) to ask for the standard gateway instead:

```bash
ldm share start my-project --subdomain peters --domain default
```

This also **replaces the domain stored for that project**, and clears its
custom domain, so subsequent runs use the standard gateway too. It does not
alter `~/.ldmrc`; the project's own value takes precedence over it either way.

### When the tunnel came up somewhere else

LDM announces a public URL before the tunnel starts and resolves the real one
afterwards, so when those differ it says so rather than leaving two
contradictory URLs on screen (LDM-#2191):

```text
✅  🌍 Public Tunnel Active: https://peters.lfr-demo.se
⚠️  The tunnel came up on https://peters.lfr-demo.se, not the
    https://dev.example.com announced above. Use the address on this line.
```

An unregistered custom domain no longer falls back silently: LDM requests it
with `-domain`, and the gateway's refusal fails the share with its reason --
see [Custom domains](#custom-domains).

If you already have the URL, pass it whole and let LDM take it apart:

```bash
ldm share start my-project --url https://peters.lfr-demo.se
```

`--url` is shorthand for `--subdomain` plus `--domain`; pass one or the other,
not both. If `--subdomain` and the subdomain implied by `--domain` disagree,
LDM refuses rather than picking one for you.

### Where the known base domains come from

LDM ships with `lfr-demo.online` and `lfr-demo.se` as a **seed**, and extends
it with whatever the gateway says it answers on. On a real `ldm share start`
LDM reads `supported_domains` from the gateway's unauthenticated
`/api/version` endpoint and caches it for 24 hours, so a domain added to the
hosted gateways is picked up without an LDM release.

Three properties are deliberate:

- **The seed is extended, not replaced.** The advertised list is the set of
  names a gateway answers on and carries no preference; the seed's *order*
  decides which gateway LDM defaults to. The live gateways advertise the seed
  pair in the opposite order, so substituting one for the other would quietly
  change your default gateway.
- **`--dry-run` never fetches.** The list is refreshed only on a real run, so
  `ldm share start --dry-run` resolves a subdomain, a domain and a public URL
  with no client, no token and no network.
- **A gateway that advertises nothing changes nothing.** An older gateway, or
  one whose operator has declined to publish the list, simply leaves the seed
  in place.

`tunnel_base_domains`, a JSON list in `~/.ldmrc`, still **replaces** the lot
and suppresses the fetch entirely. That remains the mechanism for a
self-hosted Liferay Tunnel gateway, whose names LDM has no way to discover --
the fetch goes to the gateway the seed names, or to an explicitly pinned one
(`LFT_SERVER_URL` -- see below).

### Pinning a gateway

By default the native client is not pinned: it elects the nearest gateway and
fails over if it stops. Pinning is an explicit opt-out of both, and LDM pins it
only when you ask for it:

- a known gateway named on the command line (`--domain lfr-demo.se`, or
  `--share-domain` on `ldm run`), or
- `LFT_SERVER_URL`, `LFT_CLIENT_SERVER` or `LFT_SERVER` set in the environment
  LDM runs in.

A domain merely remembered in a project's `meta` or in `~/.ldmrc` is not a
request, and LDM warns whenever a run is pinned.

The `lfr-tunnel-docker` sidecar is always given a gateway: the one you
pinned, else the one its share domain resolves to. The published image has no
gateway built in, so a sidecar with none exits at startup. Which variable
carries it depends on the image tag (LDM-#2536):

| Sidecar image | Not pinned | Pinned |
| :--- | :--- | :--- |
| tagged `v1.52.12` or later | `LFT_CLIENT_BOOTSTRAP` -- elects a region, fails over | `LFT_CLIENT_SERVER` |
| tagged earlier | `LFT_CLIENT_SERVER` | `LFT_CLIENT_SERVER` |
| `:latest`, untagged or a digest | `LFT_CLIENT_SERVER` | `LFT_CLIENT_SERVER` |

Never both: the client refuses that combination. `:latest` (the default) is
treated as unknown because the compose file is written before the image is
pulled, and an older image ignores `LFT_CLIENT_BOOTSTRAP` and would start
with no gateway at all. Resolving the release behind `:latest` so the default
image gets failover too is tracked in LDM-#2542. For failover today, pin a
release tag:

```bash
ldm share start my-project --provider lfr-tunnel-docker \
  --image peterjrichards/lfr-tunnel:v1.52.12
```

LDM no longer writes `LFT_SERVER_URL` to the project's `.env`, and removes a
line left by an earlier version (LDM-#2505).

> [!NOTE]
> Answering the interactive "Choose sharing domain" prompt stores your answer
> in `~/.ldmrc` as a **machine-wide** default, and `ldm share start` then
> copies the resolved value into each project's `meta`. Resolution order is
> the flag, then the project `meta`, then `~/.ldmrc` -- so clearing the global
> value alone will not change a project that has already been shared once.
> The provenance line printed beside the public URL names whichever of these
> answered, so you do not have to work it out.

### Check Tunnel Status

To inspect the active tunnel and retrieve its public URL:

```bash
ldm share status [project]
```

For a script or an agent, `--json` prints the public URL as a stable object,
and only reads: it never installs a client or prompts. The schema is in
[Machine-Readable Output](../reference/json_output.md#ldm-share-status-json).

```bash
ldm share status [project] --json
```

It reports only this project's tunnel. Port 4040 belongs to whichever tunnel
started first, so when the tunnel answering there is another project's, LDM
asks the client for this project's own instead (LDM-#2568).
A client that answers that no tunnel runs for this project gives
`"active": false` (LDM-#2573).

`ldm share status` reports the same provenance as `ldm share start`, because
it is where you look when an address has already surprised you:

```text
  ● Subdomain: peters
  ● Address from: subdomain 'peters' from the live tunnel, domain 'lfr-demo.se' from ~/.ldmrc
```

The subdomain is attributed to whichever answered -- the live tunnel, the
project's `meta`, or the project name -- and the domain to the first of the
flag, the project's `meta` or `~/.ldmrc` that holds one.

`status` resolves nothing and writes nothing. It will not prompt for a domain
the way `share start` does, and will not persist one to `~/.ldmrc`, so reading
the status can never change what the next share does.

### When a native tunnel fails

LDM prints the client's background log, and names the file and when it was
last written, so a stale log cannot pass for the current one:

```text
ℹ  Tunnel log: /Users/you/.lfr-tunnel/logs/client-peters.log (last modified 2026-11-24 10:02:11)
```

It reads the path the client announces on start (`[Client] Logs: <path>`)
first, then `~/.lfr-tunnel/logs/client-<subdomain>.log`, then the
pre-move `~/.lfr-tunnel/client-<subdomain>.log` written by older clients
(LDM-#2502).

### Client below the gateway's minimum version

If the client is older than the gateway's `min_version`, LDM warns and
carries on. The gateway gives each user a grace period with an old client;
once that ends the gateway refuses the connection, and LDM explains the
refusal and how to upgrade (`lfr-tunnel -upgrade`, or `docker pull
peterjrichards/lfr-tunnel` for the sidecar) (LDM-#2504).

### Lifecycle hooks

The first native `ldm share start` registers LDM's lifecycle hooks in the
client's `~/.lfr-tunnel/config.yaml`, so `ldm tunnel-event` hears when a
gateway is about to stop or has failed over, and says it did so. It merges
rather than overwrites: a hook you have already set is left exactly as it is,
a file LDM cannot parse is not touched, and it happens once -- remove a hook
afterwards and it stays removed (LDM-#2507).

On Windows, if the client log shows a hook failing with
`Failed to load Python DLL ... _MEI...\python313.dll`, the client was started
by an `ldm.exe` that handed it its own temporary folder, which was deleted when
that `ldm.exe` exited. Every hook failed this way, so LDM never heard about a
failover on Windows. LDM now starts the client without that hand-over
(LDM-#2708). A client started by an older LDM keeps the old environment until
it is restarted: run `ldm share stop` and `ldm share start` once after
upgrading.

### Stop a Tunnel

To terminate the active sharing session:

```bash
ldm share stop [project]
```

---

## Automatic Run Integration (`ldm run --share`)

Instead of starting the tunnel manually, you can tell LDM to automatically boot the sharing tunnel as soon as your Liferay container becomes healthy using the `--share` flag:

```bash
ldm run my-project --share --share-subdomain custom-sub --share-provider lfr-tunnel
```

### Sharing without reconfiguring (`ldm start --share`)

`ldm run` reconfigures the project before booting it -- it regenerates the
compose file, re-resolves dependency versions and re-applies configuration.
For a project that is already configured and simply needs to be up and shared,
that is more than you asked for, and anything that fails in the reconfigure
stops you sharing at all.

`ldm start` boots the existing containers without reconfiguring, and takes the
same share flags:

```bash
ldm start my-project --share --share-url https://peters.lfr-demo.se
```

Sharing is auxiliary to the start: the project comes up, and then it is
shared. `ldm start --share` is `ldm start` followed by `ldm share start` --
it saves the second command rather than changing what either one does, and
the tunnel opens only once every container has started.

`--share` cannot be combined with `--all`: a tunnel leases one subdomain and
forwards to one target, and the refusal arrives before anything is started.

### Default Subdomain

Without `--share-subdomain`, LDM derives one from the project name. A DNS label may contain only lowercase ASCII letters, digits and hyphens, so the derived value is normalised accordingly -- it is not simply the project name:

| Project | Derived subdomain |
| :--- | :--- |
| `my-project` | `my-project` |
| `My_Project` | `my-project` |
| `Saarbrücken` | `saarbruecken` |
| `poc.client` | `poc-client` |

Underscores and dots become hyphens, the result is lowercased and truncated to 63 characters, and leading or trailing hyphens are removed. If nothing usable remains, no default is sent and the provider assigns one -- pass `--share-subdomain` explicitly if you need a specific name.

This is stricter than the sanitisation applied to Docker container names, which permits `_`, `.` and mixed case.

### Expose Alias (Ngrok Legacy)

For backward compatibility, the `--expose` flag remains supported and behaves as an alias for `--share --share-provider ngrok`:

```bash
ldm run my-project --expose
```

---

## Toggling Routing Modes (`ldm config ssl-mode`)

When developing with LDM, you may want to toggle your project network routing between:

- **Local Hosts-based SSL Mode**: Testing offline over HTTPS on a local name (by default `https://my-project.localhost`, which needs no `/etc/hosts` entry; a custom domain mapped in `/etc/hosts` also works), with certificates managed via `mkcert`.
- **Public Share Tunnel Mode**: Exposing Liferay publicly via a leased subdomain on a secure tunnel gateway (e.g. `https://my-project.lfr-demo.online`).

Manually updating Liferay virtual hosts, rebuilding project properties, and updating environment config files inside your client extensions can be error-prone. LDM automates this using the `ssl-mode` command:

```bash
ldm config ssl-mode <hosts | share> [project] [--subdomain <subdomain>] [--domain <domain>] [--no-restart]
```

### Modes

#### 1. Hosts Mode (`hosts`)

- Switches the project's metadata `ssl` parameter to `true`.
- Sets the project's `host_name` to `<project_name>.localhost` (or retains your custom local domain). A `.localhost` name resolves to loopback with no `/etc/hosts` entry, so the switch needs no `sudo` (LDM-#2513); it was `<project_name>.local` before.
- Surgically searches for and updates all local `.env` files (e.g., `LIFERAY_URL`, `LIFERAY_PORTAL_URL`, `AICA_LIFERAY_URL`) to point to `https://<project_name>.localhost`.
- Rebuilds project properties so Liferay aligns its internal virtual host settings.

#### 2. Share Mode (`share`)

- Switches the project's metadata `ssl` parameter to `false` (since SSL termination happens at the public tunnel edge).
- Sets `host_name` to `localhost`.
- Configures your optional `--subdomain` (defaults to project name) and `--domain` (defaults to `lfr-demo.online`).
- Surgically searches for and updates all local `.env` files to point to the public tunnel URL (e.g. `https://<subdomain>.<domain>`).
- Rebuilds project properties so Liferay maps internal endpoints to the public gateway URL.

> [!WARNING]
>
> **Container Stack Downtime Warning:**
>
> Changing routing modes modifies Traefik reverse-proxy bindings, project metadata, and `portal-ext.properties`. By default, if the project container stack is currently running, changing the routing mode will **briefly stop and restart** the container stack to apply the changes (causing a short downtime of the Liferay instance).
>
> If you prefer to change the configuration offline or manually manage the container lifecycle later, pass the **`--no-restart`** flag:
>
> ```bash
> ldm config ssl-mode hosts my-project --no-restart
> ```

---

## Authentication for Liferay Tunnel (lfr-tunnel)

The Liferay Tunnel (`lfr-tunnel` or `lfr-tunnel-docker`) requires a Client Token to authenticate with the server gateway. LDM looks for this token in the following order of priority:

1. **Environment Variable**: `LFT_CLIENT_TOKEN` (highest priority). Useful for CI/CD or automated scripts:

   ```bash
   export LFT_CLIENT_TOKEN="your_lfr_tunnel_token"
   ```

   Only a variable set in the shell that runs `ldm` counts. LDM also hands
   the token to the client (and the Docker sidecar) as `LFT_CLIENT_TOKEN`,
   whichever source it came from, so the client's own messages name that
   variable even when your shell has none -- LDM's message names the real
   source.

2. **Token File**: A flat text file containing only the token, at
   `~/.lfr-tunnel/token`. This is the file `lfr-tunnel login` writes, so a
   token you replace with `lfr-tunnel login` is the one `ldm share` uses next.
   When the OS keyring holds a different token, LDM updates the keyring from
   this file.
3. **OS Keyring**: service `liferay-docker-manager`, user `lfr_tunnel_token`
   (macOS Keychain, Windows Credential Manager, or the Secret Service on
   Linux). Set `LDM_NO_KEYRING=1` to skip it.
4. **LDM Global Config**: Stored in `~/.ldmrc` under the `lfr_tunnel_token` key.
5. **Interactive Prompt**: If no token is found, LDM prompts for one and saves
   it to `~/.lfr-tunnel/token`, the OS keyring and `~/.ldmrc`.

Before LDM-#2705 the keyring came before `~/.lfr-tunnel/token`. A token
replaced with `lfr-tunnel login` was then ignored in favour of the copy LDM had
saved to the keyring on first use, and every share failed with a 401.

### Which token is in use, and replacing a refused one

`ldm share token` names the source `ldm share` would use (never the token
itself). Add `-v` to any `ldm share start` to see the same line as the tunnel
starts.

When the gateway refuses the token (`401 Unauthorized`), LDM's message names
where it came from and how to replace it:

| Source | Replace it with |
|--------|-----------------|
| `LFT_CLIENT_TOKEN` in your shell | Change or unset the variable. |
| `~/.lfr-tunnel/token` | `lfr-tunnel login` |
| OS keyring | `ldm share token --reset`, then `lfr-tunnel login` |
| `~/.ldmrc` | Edit the `lfr_tunnel_token` key, or `ldm share token --reset` |

To remove a stale token LDM stored, run one command:

```bash
ldm share token --reset
```

It deletes LDM's own copies -- the OS keyring entry and the
`lfr_tunnel_token` key in `~/.ldmrc` -- and leaves `~/.lfr-tunnel/token`, which
belongs to the client, in place. If the keyring cannot be reached (for
example with `LDM_NO_KEYRING=1`), remove the entry by hand: on Windows,
`cmdkey /delete:liferay-docker-manager`.

### Securing the Liferay Tunnel Personal Access Token (PAT)

Because `LFT_CLIENT_TOKEN` grants access to tunnel your local environments, it should be stored securely on your machine.

#### Option 1: The Restricted Secrets File (Recommended)

This approach stores the token in a startup configuration file but restricts its POSIX/Windows ACL permissions so other users or unauthorized local processes cannot read it.

##### On Linux / macOS (Zsh & Bash)

1. **Create the restricted directory and file:**

   ```bash
   mkdir -p ~/.config/lfr
   touch ~/.config/lfr/secrets
   chmod 600 ~/.config/lfr/secrets
   ```

   *(The `chmod 600` command ensures only the owner can read or write to this file).*

2. **Add the token variable to the file:**

   ```bash
   echo 'export LFT_CLIENT_TOKEN="your_actual_token_here"' >> ~/.config/lfr/secrets
   ```

3. **Source it on shell startup:**

   Add this to the bottom of your `~/.zshrc` or `~/.bashrc`:

   ```bash
   [ -f ~/.config/lfr/secrets ] && source ~/.config/lfr/secrets
   ```

##### On Windows (PowerShell)

1. **Create the secret file and restrict its ACLs:**

   Run these commands in PowerShell to create the file and strip away all permissions except for your explicit user account:

   ```powershell
   # Create the directory and file
   New-Item -ItemType Directory -Path "$HOME\.config\lfr" -Force
   $SecretFile = New-Item -ItemType File -Path "$HOME\.config\lfr\secrets.ps1" -Force

   # Restrict permissions so ONLY you can access it
   $Acl = Get-Acl $SecretFile.FullName
   $Acl.SetAccessRuleProtection($true, $false) # Break inheritance
   $User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
   $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule($User, "FullControl", "Allow")
   $Acl.AddAccessRule($Rule)
   Set-Acl $SecretFile.FullName $Acl
   ```

2. **Add the token to the file:**

   ```powershell
   Set-Content -Path "$HOME\.config\lfr\secrets.ps1" -Value '$env:LFT_CLIENT_TOKEN="your_actual_token_here"'
   ```

3. **Load the secret automatically on startup:**

   Open your PowerShell profile (create it if missing via `New-Item -Type File -Path $PROFILE -Force`):

   ```powershell
   notepad $PROFILE
   ```

   Add this line to it:

   ```powershell
   if (Test-Path "$HOME\.config\lfr\secrets.ps1") { . "$HOME\.config\lfr\secrets.ps1" }
   ```

#### Option 2: The OS Credential Manager Route (Alternative)

This approach stores the token in the OS native credential store (encrypted at rest).

##### On Linux (Secret Service API / GNOME Keyring)

1. **Store the token:**

   ```bash
   secret-tool store --label="LFT Token" lfr tunnel_token
   # You will be securely prompted to enter the token
   ```

2. **Retrieve it automatically on shell startup:**

   Add this to your `~/.bashrc` or `~/.zshrc`:

   ```bash
   export LFT_CLIENT_TOKEN=$(secret-tool lookup lfr tunnel_token)
   ```

##### On Windows (Credential Manager)

1. **Store the token:**

   ```powershell
   cmdkey /generic:"LFT_CLIENT_TOKEN" /user:"$env:USERNAME" /pass:"your_actual_token_here"
   ```

2. **Retrieve it in your `$PROFILE`:**

   Since retrieving generic credentials in plain text via PowerShell can be verbose, the **Restricted Secrets File** approach (Option 1) is generally recommended for Windows CLI environments.

---

## Authentication for Ngrok

Ngrok requires an Auth Token to bind custom host headers and use HTTPS upstreams. The first time you use ngrok, LDM will prompt you for your Auth Token:

1. Sign up or log in at [dashboard.ngrok.com](https://dashboard.ngrok.com/).
2. Navigate to **Getting Started** -> **Your Authtoken**.
3. Paste the token into the LDM prompt.

LDM will save this token securely in your global configuration (`~/.ldmrc`), so you will never be prompted for it again across any of your projects.

---

## Tunnel Inspector Dashboard

The Liferay Tunnel container exposes a local web-based Inspector Dashboard. This dashboard allows you to view active tunnels, request/response traffic, and WebSocket latency.

### Accessing the Dashboard

When running with `lfr-tunnel-docker` as your provider, LDM automatically maps port `4040` of the sidecar container to your host machine:

- **Dashboard URL**: [http://localhost:4040](http://localhost:4040)

### Custom Inspector Host Binding (`LFT_INSPECTOR_BIND`)

By default, when running inside Docker, the tunnel client binds to `0.0.0.0:4040` to ensure port forwarding works out-of-the-box. When running natively outside Docker, it binds only to `127.0.0.1:4040` for local security.

You can customize the network interfaces the dashboard binds to by setting the `LFT_INSPECTOR_BIND` environment variable in your local `.env` file:

```env
# Bind the inspector dashboard to loopback only (inside container)
LFT_INSPECTOR_BIND=127.0.0.1

# Bind to all interfaces (default inside Docker)
LFT_INSPECTOR_BIND=0.0.0.0
```

---

## Remote Compute Node Tunneling (Zero Inbound Port Security)

When deploying LDM projects to remote cloud compute nodes (e.g. AWS EC2, DigitalOcean, or Azure VMs) via Multi-Node Orchestration (`ldm target`), running an outbound tunnel sidecar provides a powerful security advantage:

### Closing Inbound HTTP/HTTPS Firewall Ports

1. **Outbound Connection**: The `lfr-tunnel-docker` sidecar container running on the remote compute node establishes an **outbound encrypted WebSocket connection** to a public gateway (`*.lfr.live` / `*.lfr-demo.online`).
2. **Firewall Lockdown**: Because traffic flows through an outbound socket, **you do NOT need to open Inbound HTTP (80) or HTTPS (443) ports** in your cloud Security Group / Firewall.
3. **Control Plane Only**: The compute node's Security Group only requires **Inbound Port 22 (SSH)** open (restricted to your developer IP / VPN) for orchestrator CLI commands (`ldm target`).

```bash
# Run project on remote compute node with outbound tunneling enabled
ldm run my-project --target prod-aws --share --share-provider lfr-tunnel-docker --share-subdomain my-remote-demo
```

---

## Handling SaaS Callbacks (The Host Header)

By default, the sharing tunnels rewrite the `Host` header to match your project's `--host-name` (e.g., `forge.demo`). This ensures that Traefik knows how to route the request to your specific Liferay container.

However, because Liferay "thinks" it is running at `forge.demo`, it may dynamically generate callback URLs or pagination links using `forge.demo` instead of your public tunnel domain (e.g., `custom-sub.lfr-demo.se`). Since external SaaS services cannot resolve `forge.demo`, those links will fail.

### How to Fix This

If your SaaS integration requires Liferay to generate fully qualified URLs (e.g., OAuth redirects), you must temporarily tell Liferay to treat the public tunnel URL as its primary domain:

1. Log into Liferay as an administrator.
2. Go to **Control Panel** -> **Instance Settings** -> **Instance Configuration**.
3. Under **Virtual Host**, enter your public tunnel domain (e.g., `custom-sub.lfr-demo.se` or `a1b2c3d4.ngrok.app`).
4. Save the configuration.

Liferay will now generate all callback URLs using the public tunnel address.

---

## 🛠️ LDM Sharing Command-Line Switches

When starting or running projects via LDM, you can configure the sharing behavior using the following CLI flags:

### 1. Stack Execution Flags (`ldm run`)

- **`--share`**: Enables automatic sharing. Starts a tunnel when the Liferay container reaches a healthy state.
- **`--share-provider <lfr-tunnel | lfr-tunnel-docker | ngrok>`**: Selects the sharing engine. (Defaults to `lfr-tunnel` host mode).
- **`--share-subdomain <name>`**: Specifies a custom subdomain (e.g., `pjrtest`). If omitted, defaults to the project name.
- **`--share-image <image>`**: Overrides the sidecar Docker image (useful for testing custom tunnel builds).
- **`--share-inspector`**: Maps the tunnel's local web dashboard to host port `4040` (allows visiting [http://localhost:4040](http://localhost:4040)).

### 2. Standalone Share Flags (`ldm share start`)

- **`--provider <lfr-tunnel | lfr-tunnel-docker | ngrok>`**: Explicitly selects the provider.
- **`--subdomain <name>`**: Requests a specific subdomain.
- **`--domain <domain>`**: A known gateway base domain, a host on one, or a
  custom domain for this project -- see *What `--domain` accepts* and
  [Custom domains](#custom-domains) above.
- **`--url <url>`**: The public URL to claim, e.g.
  `https://peters.lfr-demo.se`. Shorthand for `--subdomain` and `--domain`
  together.
- **`--ports <ports>`**: The local ports to share (e.g. `--ports 8080,3000`). Defaults to the project's own port.
- **`--image <image>`**: Overrides sidecar Docker image.
- **`--inspector`**: Exposes the Web Inspector Dashboard on host port `4040`.

---

## 🚀 Advanced `lfr-tunnel` Binary Switches (Go Client Native Flags)

If you are running the `lfr-tunnel` Go executable directly or writing custom scripts outside LDM's standard workflow, the native client binary supports the following switches:

### 1. Connection & Routing

- **`-server <url>`**: Specifies the `lfr-tunneld` gateway VPS URL (e.g. `-server https://tunnel.lfr-demo.se`).
- **`-token <auth-token>`**: Authenticates client credentials against the gateway.
- **`-subdomain <prefix>`**: Requests a prefix for public wildcard access (e.g. `-subdomain pjrtest`).
- **`-ports <port,port,...>`**: Comma-separated downstream local ports to bind/expose (e.g., `-ports 8080,3000`).
- **`-target-host <host/ip>`**: Points the tunnel upstream destination to a specific IP or hostname (defaults to `localhost`).
- **`-preserve-host`**: Ingests incoming Host headers down the socket directly instead of rewriting them to target host.

### 2. Dashboard & Security

- **`-inspector-port <port>`**: Sets a custom port to run the web inspector dashboard on (defaults to `4040`).
  - *Example:* `lfr-tunnel -ports 8080 -inspector-port 4045` runs dashboard on [http://localhost:4045](http://localhost:4045).
- **`-basic-auth <user:pass>`**: Activates basic authentication on the public HTTPS endpoints to protect your shared sandbox environment from unauthorized public access.
- **`-rate-limit <req/sec>`**: Restricts the maximum throughput routed down the tunnel to protect local servers (0 = unlimited).
- **`-add-header "Name: Value"`**: Automatically injects standard HTTP headers into downstream packets (e.g. `-add-header "X-Bypass-CORS: true"`).

### 3. Background Daemon Control

- **`-background`**: Fork/daemonize the client process into the background. Output is written to `~/.lfr-tunnel/logs/client-<subdomain>.log` (clients before the log move wrote `~/.lfr-tunnel/client-<subdomain>.log`), and the client prints the path as `[Client] Logs: <path>`.
- **`-status`**: Introspects and outputs the running status/PID of the background daemon.
- **`-stop`**: Sends a shutdown signal (`SIGINT`) to clean up and close the background tunnel daemon.
- **`-upgrade`**: Self-upgrades the client to its latest release.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-15* | *Last Reviewed: 2026-12-15*
