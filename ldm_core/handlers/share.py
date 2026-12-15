import contextlib
import json
import os
import platform
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import ClassVar

from ldm_core.constants import LFR_TUNNEL_IMAGE, LFR_TUNNEL_IMAGE_LATEST
from ldm_core.docker_service import DockerService
from ldm_core.handlers.share_custom_domain import (
    CUSTOM_DOMAIN_META_KEY,
    MIN_CUSTOM_DOMAIN_CLIENT_VERSION,
    client_supports_custom_domain,
    custom_domain_refusal,
    is_loopback_host_name,
    projects_claiming_domain,
)
from ldm_core.handlers.share_sidecar import (
    image_version,
    record_probed_image_version,
)
from ldm_core.handlers.tunnel_client_path import (
    install_command as tunnel_install_command,
)
from ldm_core.ui import UI
from ldm_core.utils import (
    child_process_environment,
    dns_label,
    get_actual_home,
    is_local_host,
    run_command,
    version_to_tuple,
)

# LDM-#2191: the words that mean "the standard gateway, whatever is stored".
# `share_domain` is sticky -- it lives in the project's meta AND in ~/.ldmrc --
# so `ldm share start <project> --subdomain peters` silently reused a custom
# domain pinned at some point in the past. `--domain` could name a DIFFERENT
# domain but had no way to name the standard one, leaving the user to edit meta
# or ~/.ldmrc by hand. Neither word is a registrable domain, so neither can
# collide with a real one.
STANDARD_DOMAIN_ALIASES = ("default", "standard")


# LDM-#2507: the client lifecycle events LDM listens for, and the command the
# client runs for each (it sets LFT_EVENT; see cmd_tunnel_event).
LDM_TUNNEL_HOOK_EVENTS = (
    "warning_received",
    "stopping",
    "stopped",
    "starting",
    "started",
)
LDM_TUNNEL_HOOK_COMMAND = "ldm tunnel-event"


#: LDM-#2553: `lfr-tunnel check-subdomain` exits 3 for "free, but reserve it
#: first, or your quota is full" from this release; earlier ones exited 0.
MIN_CHECK_SUBDOMAIN_CLIENT_VERSION = "1.52.13"
CHECK_SUBDOMAIN_NOT_YET_USABLE = 3

#: LDM-#2600: how long `docker compose up -d lfr-tunnel` may take, pull included.
SIDECAR_UP_TIMEOUT_SECONDS = 300


def native_client_spawn_options(platform_name=None):
    """Extra `subprocess` options for starting the native client (LDM-#2554).

    On Windows the `-background` tunnel stayed attached to the console LDM ran
    in, so closing that terminal sent it CTRL_CLOSE_EVENT and ended the share
    (lfr-tunnel #2610). Started detached, with no console of its own to
    inherit, it outlives the terminal. Output capture is unaffected: stdout
    and stderr are still pipes. Elsewhere, nothing changes.
    """
    if (platform_name or os.name) != "nt":
        return {}
    flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    return {"creationflags": flags}


def lfr_tunnel_hook_paths():
    """`(client config.yaml, LDM's once-only marker)` for hook registration.

    One seam for both paths so the suite can redirect them together: tests
    that clear the environment also clear `LDM_HOME`, and would otherwise edit
    the developer's real `~/.lfr-tunnel/config.yaml` (see conftest).
    """
    home = get_actual_home()
    return (
        home / ".lfr-tunnel" / "config.yaml",
        home / ".ldm" / "lfr-tunnel-hooks-registered",
    )


def share_host_from_url(value):
    """The bare host from whatever the user pasted (LDM-#2008).

    `https://peters.lfr-demo.se/` is the form a tunnel URL is handed over in --
    in chat, in a ticket, in the portal -- so it is the form that gets pasted
    into `--domain`, and previously it was taken literally as a domain name.
    Strips a scheme, any credentials, a port, a path, a trailing dot and
    surrounding whitespace; lowercases, because DNS labels are
    case-insensitive and `Peters.LFR-Demo.se` must classify as the same host.

    Returns the input stripped when it holds no host at all, so a caller can
    never be handed an empty string where it expected a domain.
    """
    text = str(value or "").strip()
    if not text:
        return text
    if "//" in text:
        text = text.split("//", 1)[1]
    for separator in ("/", "?", "#"):
        text = text.split(separator, 1)[0]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    # A bracketed IPv6 literal is not a tunnel host, but splitting it on ":"
    # would silently mangle it into something that looks like one.
    if not text.startswith("[") and ":" in text:
        text = text.split(":", 1)[0]
    return text.rstrip(".").lower() or str(value).strip()


def lcp_json_ports(directory):
    """`(ports, file name)` from an LCP.json in `directory`, or `(None, None)`.

    Liferay Cloud lists ports as objects -- `[{"port": 8080, "external":
    false}]` -- so each entry's `port` is taken; a bare number is accepted too.
    Anything that is not a whole number from 1 to 65535 is skipped rather than
    passed on: the strict client (lfr-tunnel #2484) refuses a malformed
    `-ports`, and the old one silently fell back to auto-discovery.
    """
    try:
        # Matched case-insensitively, and reported by its real name: macOS
        # finds `LCP.json` when asked for `lcp.json`, Linux does not.
        candidates = sorted(
            p for p in Path(directory).iterdir() if p.name.lower() == "lcp.json"
        )
    except OSError:
        return None, None
    for candidate in candidates:
        name = candidate.name
        if not candidate.is_file():
            continue
        try:
            entries = json.loads(candidate.read_text(encoding="utf-8")).get("ports")
        except (OSError, ValueError, AttributeError):
            continue
        found = []
        for entry in entries if isinstance(entries, list) else []:
            value = entry.get("port") if isinstance(entry, dict) else entry
            if isinstance(value, bool):
                continue
            try:
                port = int(str(value).strip())
            except ValueError:
                continue
            if 1 <= port <= 65535 and port not in found:
                found.append(port)
        if found:
            return ",".join(str(p) for p in found), name
    return None, None


def is_min_version_failure(stderr, stdout=""):
    """Whether the client refused to connect because it is below the floor.

    LDM-#1575: the gateway's min_version is enforced client-side and fatally.
    Extracted so the rule can be asserted directly -- inline, the only way to
    test it was to restate it in the test, which then passes no matter what the
    code does.

    Several markers rather than one exact string: the wording comes from the
    client's own log.Fatalf, which this project neither controls nor has
    observed firing.
    """
    combined = ((stderr or "") + "\n" + (stdout or "")).lower()
    return any(
        marker in combined for marker in ("too old", "min_version", "minversion")
    )


class ShareService:
    """Service for lfr-tunnel management (downloader, start, status, stop)."""

    # LDM-#1038/#1077: the default known domains -- Liferay's own officially
    # hosted gateways. This is only ever the *default*, not a hard limit:
    # both Liferay Tunnel and LDM are open source, so a self-hosted Liferay
    # Tunnel deployment may run entirely different gateway domain(s). Real
    # runtime configuration lives in ~/.ldmrc ("tunnel_base_domains", a JSON
    # list) via get_known_tunnel_base_domains() below -- never read this
    # constant directly, it's only the fallback when nothing's configured.
    DEFAULT_TUNNEL_BASE_DOMAINS: ClassVar[list[str]] = [
        "lfr-demo.online",
        "lfr-demo.se",
    ]

    def __init__(self, manager):
        self.manager = manager
        # LDM-#1075: resolve_share_config() is legitimately called multiple
        # times across a single `ldm run --share` invocation (config
        # resolution, compose-file generation, then cmd_start itself) --
        # each call needs the resolved domain for its own purpose, but the
        # custom-domain note is purely informational and shouldn't repeat
        # every time. One flag per process (this service is a manager
        # singleton, see ldm_core/manager.py), not per call.
        self._custom_domain_note_shown = False
        # LDM-#2503: and for the warning that a custom domain found in shared
        # configuration is not being requested.
        self._ignored_custom_domain_note_shown = False
        # LDM-#1569: same one-flag-per-process reasoning as above, for the
        # note explaining that a remembered gateway domain is no longer
        # pinned.
        self._unpinned_gateway_note_shown = False
        # LDM-#2008: and again for the note saying a configured host was read
        # as subdomain + base domain.
        self._split_host_note_shown = False
        # LDM-#2019: where the resolved domain and subdomain each came from,
        # as a human-readable phrase. Recorded on the service for the same
        # reason as _derived_share_subdomain below -- resolve_share_config()
        # returns a (provider, domain) pair that four call sites and a dozen
        # test doubles depend on.
        self._share_domain_source = None
        self._subdomain_source = None
        # LDM-#2008: the subdomain recovered from a configured host such as
        # `peters.lfr-demo.se`. resolve_share_config() returns a (provider,
        # domain) PAIR and four call sites plus a dozen test doubles depend on
        # that arity, so the third value it now derives is parked here rather
        # than widening the signature. cmd_start() reads it immediately after
        # calling resolve_share_config(); nothing else should.
        self._derived_share_subdomain = None
        #: Which source the derived subdomain's host came from (LDM-#2019).
        self._derived_subdomain_from = None
        # LDM-#2706: which source _get_auth_token() resolved the tunnel token
        # from, so a 401 can name it. The resolved token is kept in memory
        # (never logged) to recognise the copy LDM itself later exports into
        # its own environment.
        self._token_source = None
        self._resolved_token = None

    # LDM-#1569: every name the lfr-tunnel client reads as an explicit
    # gateway pin. Both region election and failover are gated on
    # !isExplicitServer inside the client, so anything set here costs the
    # user latency-based gateway selection *and* survival of a scheduled
    # gateway stop. If the user set one of these themselves that's their
    # call -- LDM must neither override it nor add one of its own.
    # LDM-#2009: container states that mean the project is up enough to be
    # worth tunnelling to. `starting` and `unhealthy` are deliberately in:
    # a Liferay still booting, or one failing its own healthcheck, is a
    # legitimate thing to point a tunnel at, and refusing either would replace
    # a useful error with an unhelpful one. Everything else -- `exited`,
    # `created`, `dead`, `paused`, and the `unknown` that
    # `get_container_status()` returns for a container that does not exist --
    # means there is nothing listening.
    RUNNING_CONTAINER_STATES: ClassVar[frozenset[str]] = frozenset(
        {"running", "healthy", "starting", "unhealthy", "restarting"}
    )

    GATEWAY_PIN_ENV_VARS: ClassVar[tuple[str, ...]] = (
        "LFT_SERVER_URL",
        "LFT_CLIENT_SERVER",
        "LFT_SERVER",
    )

    def _explicit_gateway_domain(self):
        """LDM-#1569: the gateway domain the user asked for *on this
        invocation*, or None.

        Deliberately not the same question as `resolve_share_config()`. That
        one falls back to project meta and then to the global config, and
        persists whatever it lands on back into the global config -- so it
        answers "yes" for a domain picked at a prompt months ago on an
        unrelated project. Treating that as an explicit gateway request is
        what pinned every subsequent share on the machine.

        Only a domain naming a *known* gateway counts. A custom vanity
        domain is public-URL-only (#1038) and
        `resolve_tunnel_gateway_url()` maps it to the default gateway, so
        pinning on one would disable election and failover for a gateway the
        user never named.
        """
        args = getattr(self.manager, "args", None)
        for attr in ("share_domain", "domain"):
            value = getattr(args, attr, None)
            # argparse gives None when unset; non-strings are guarded the
            # same way resolve_share_config() guards them.
            if isinstance(value, str) and value:
                # LDM-#2008: classify before comparing. `peters.lfr-demo.se`
                # names a known gateway just as surely as `lfr-demo.se` does,
                # and the bare membership test said otherwise -- so a user who
                # pasted their own host got no pin, silently.
                _, base = self.split_share_host(value)
                return base if base in self.get_known_tunnel_base_domains() else None
        return None

    def _apply_gateway_pin(self, env):
        """LDM-#1569: pin the tunnel gateway only when the user explicitly
        asked for one, and never hide what pinning costs.

        Returns the pinned gateway URL, or None when topology is left to the
        client (the normal case).
        """
        preset = next((v for v in self.GATEWAY_PIN_ENV_VARS if env.get(v)), None)
        if preset:
            self._warn_gateway_pinned(env[preset], f"{preset} is set")
            return env[preset]

        domain = self._explicit_gateway_domain()
        if not domain:
            return None

        url = self.resolve_tunnel_gateway_url(domain)
        env["LFT_SERVER_URL"] = url
        self._warn_gateway_pinned(url, "requested on the command line")
        return url

    def sidecar_gateway_pin(self):
        """LDM-#2505: the gateway the Docker sidecar is pinned to, or None.

        The native path's rule (`_apply_gateway_pin`), applied to the sidecar:
        a gateway variable already in LDM's environment, or a known gateway
        named on this invocation. A domain merely remembered in meta or
        ~/.ldmrc is not a request. The sidecar used to be pinned on every
        share, because every share resolves some domain.
        """
        env = {
            name: os.environ[name]
            for name in self.GATEWAY_PIN_ENV_VARS
            if os.environ.get(name)
        }
        return self._apply_gateway_pin(env)

    @staticmethod
    def export_sidecar_token(token):
        """LDM-#2505: hand the tunnel token to `docker compose` through the
        environment of this process, which every compose invocation inherits.

        The compose file names the variable without a value, so Compose reads
        it from here; nothing is written to the project. The value comes from
        `_get_auth_token()`, in the same order as on the native path.
        """
        if token:
            os.environ["LFT_CLIENT_TOKEN"] = token

    def _warn_gateway_pinned(self, url, reason):
        """LDM-#1569: say the cost out loud. The client prints its own
        pinned-shutdown warning too; this one arrives before the tunnel
        starts, so the user can drop the pin instead of debugging a tunnel
        that never comes back after a scheduled gateway stop."""
        UI.warning(
            f"Tunnel gateway pinned to {url} ({reason}). Region election and "
            "failover are disabled while pinned -- the tunnel stays down if "
            "that gateway stops."
        )

    def _note_unpinned_gateway(self, share_domain):
        """LDM-#1569: a remembered non-default gateway domain used to pin the
        client. It no longer does, and silently dropping someone's stored
        choice is its own bug -- so say so once, and say how to get it back
        for a run that really needs it.

        Only fires for a *known* gateway domain other than the default: that
        is the only configuration whose behaviour changes here. A custom
        vanity domain never reached a gateway anyway, and the default one is
        what an unpinned client would most likely elect regardless.
        """
        if self._unpinned_gateway_note_shown or not share_domain:
            return
        if share_domain not in self.get_known_tunnel_base_domains():
            return
        if share_domain == self.get_default_tunnel_domain():
            return
        self._unpinned_gateway_note_shown = True
        UI.info(
            f"Gateway not pinned: the lfr-tunnel client picks the closest "
            f"gateway and can fail over. Pass --domain {share_domain} to pin "
            f"this run to '{share_domain}' instead (which disables both)."
        )

    def _supported_domains_cache_path(self, gateway_url):
        """Where a gateway's advertised domain list is cached (LDM-#2015).

        Keyed on the gateway URL actually fetched from, never on the domain
        being classified: two gateways can share a seed domain, and keying on
        the question rather than on the answerer would let them overwrite
        each other's list.
        """
        import hashlib

        digest = hashlib.sha256(str(gateway_url).encode("utf-8")).hexdigest()[:16]
        return get_actual_home() / ".ldm" / "cache" / f"supported-domains-{digest}.json"

    def _supported_domains_gateway_url(self):
        """Which gateway to ask. An explicit pin wins over the seed default."""
        env_pin = next(
            (os.environ[v] for v in self.GATEWAY_PIN_ENV_VARS if os.environ.get(v)),
            None,
        )
        if env_pin:
            return env_pin.rstrip("/")
        return f"https://tunnel.{self.DEFAULT_TUNNEL_BASE_DOMAINS[0]}"

    def _fetch_supported_domains(self, gateway_url):
        """The gateway's own `supported_domains`, or None (LDM-#2015).

        `GET <gateway>/api/version` is unauthenticated and answerable before
        any tunnel exists -- it is the call `lfr-tunnel -check-version`
        already makes. Server side the field resolves to `tunnel_domains`
        when that is set and to `Domains` otherwise.

        **Read this field, never a raw `tunnel_domains` value.** The two look
        interchangeable and are not: `tunnel_domains` alone is an
        issuance-time restriction, empty on most deployments, so reading it
        directly yields nothing or a narrowed set. `supported_domains` is
        that value with the correct fallback already applied.

        Returns None on any failure. Never raises.
        """
        try:
            req = urllib.request.Request(
                f"{str(gateway_url).rstrip('/')}/api/version",
                headers={"User-Agent": "LDM-Client"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:  # nosec B310
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

        domains = data.get("supported_domains") if isinstance(data, dict) else None
        if not isinstance(domains, list):
            # LDM-#2015: an older gateway, or one whose operator has declined
            # to advertise, returns no such key. Absent means "fall back",
            # NEVER "this gateway serves nothing" -- the latter would
            # classify every host as a vanity domain against every gateway
            # that has not opted in.
            return None
        cleaned = [str(d).strip().lower() for d in domains if str(d).strip()]
        return cleaned or None

    def refresh_supported_domains(self):
        """Refresh the cached gateway domain list. Network, and explicit.

        LDM-#2015: deliberately NOT called from
        `get_known_tunnel_base_domains()`. That accessor runs everywhere,
        including inside `--dry-run` and throughout the test suite, and an
        accessor that reaches the network implicitly is one that makes every
        caller depend on the internet -- five existing tests started dialling
        a live gateway the moment the fetch was put there.

        Called once from `cmd_start()` on a real run, so the cache is warm
        for the classification that follows and for every later invocation.
        """
        if getattr(self.manager, "dry_run", False):
            return
        override = self.manager.config.get_global_config().get("tunnel_base_domains")
        if isinstance(override, list) and override:
            # An explicit operator choice wins outright, so there is nothing
            # a fetch could contribute.
            return

        gateway_url = self._supported_domains_gateway_url()
        cache_file = self._supported_domains_cache_path(gateway_url)
        with contextlib.suppress(Exception):
            if (
                cache_file.exists()
                and time.time() - cache_file.stat().st_mtime < 86400  # 24 hours
            ):
                return

        fetched = self._fetch_supported_domains(gateway_url)
        if not fetched:
            return
        with contextlib.suppress(Exception):
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(fetched), encoding="utf-8")

    def _advertised_base_domains(self):
        """The cached gateway list. Reads the cache only -- never the network.

        A stale entry is served rather than discarded: the set of names a
        gateway answers on changes rarely, and an old answer beats none.
        """
        cache_file = self._supported_domains_cache_path(
            self._supported_domains_gateway_url()
        )
        with contextlib.suppress(Exception):
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, list):
                return [str(d) for d in cached if str(d).strip()]
        return []

    def get_known_tunnel_base_domains(self):
        """The gateway base domains LDM classifies against.

        LDM-#1077: "known" means a real gateway the tunnel client can dial
        into directly, as opposed to a custom vanity domain that is
        public-URL-only (#1038).

        1. `tunnel_base_domains` in ~/.ldmrc wins outright and REPLACES the
           rest -- an explicit operator choice, and the mechanism for a
           self-hosted gateway.
        2. Otherwise the built-in seed, EXTENDED by anything the gateway
           advertises that it does not already contain.
        3. The seed cannot be deleted: a base domain is needed to build the
           URL the fetch goes to, so one must be known in order to learn the
           rest. What goes away is hardcoding the COMPLETE list.

        **Extended, not replaced, and the order is load-bearing.**
        `get_default_tunnel_domain()` returns element 0, so position encodes
        which gateway LDM defaults to. The advertised list carries no such
        preference -- it is the set of names the gateway answers on, and it
        arrives in the gateway's own order. Measured: the seed is
        `["lfr-demo.online", "lfr-demo.se"]` and the live gateways advertise
        `["lfr-demo.se", "lfr-demo.online"]`, so substituting one for the
        other would silently change LDM's default gateway. Membership is what
        classification needs; order is not the gateway's to decide.
        """
        override = self.manager.config.get_global_config().get("tunnel_base_domains")
        if isinstance(override, list) and override:
            return [str(d) for d in override]

        known = list(self.DEFAULT_TUNNEL_BASE_DOMAINS)
        known.extend(d for d in self._advertised_base_domains() if d not in known)
        return known

    def split_share_host(self, value):
        """A configured share host as `(subdomain, base_domain)` (LDM-#2008).

        `share_domain` has always had to carry two different kinds of value --
        a gateway base domain and a custom vanity domain -- and LDM told them
        apart with a bare `value in get_known_tunnel_base_domains()`. That test
        has no answer for the most natural thing a user can supply: the host
        they were actually given.

        Measured on `--domain peters.lfr-demo.se`, it failed three ways at
        once. The public URL came out `https://peters.peters.lfr-demo.se`;
        the "custom domains must be registered and approved in the portal"
        note fired for a host that needs no registration; and
        `_explicit_gateway_domain()` declined to pin a gateway it should have
        recognised, so the client elected its own and the printed URL diverged
        from the leased one.

        Three cases, not two::

            lfr-demo.se         -> (None,     "lfr-demo.se")      a known base
            peters.lfr-demo.se  -> ("peters", "lfr-demo.se")      a host ON one
            dev.example.com     -> (None,     "dev.example.com")  a vanity domain

        A multi-label prefix (`a.b.lfr-demo.se`) keeps the whole prefix as the
        subdomain. The gateway owns that namespace and decides what it will
        lease; splitting further here would be inventing a rule LDM has no
        standing to invent.

        A scheme, a port, a path or a trailing dot are tolerated, because the
        thing being pasted is usually a URL -- see `share_host_from_url()`.
        """
        if not isinstance(value, str) or not value.strip():
            return None, value
        host = share_host_from_url(value)
        for base in self.get_known_tunnel_base_domains():
            if host == base:
                return None, base
            suffix = f".{base}"
            if host.endswith(suffix):
                label = host[: -len(suffix)]
                if label:
                    return label, base
        return None, host

    def get_default_tunnel_domain(self):
        """The domain to fall back to when nothing else is configured --
        always the first of the known base domains (see
        get_known_tunnel_base_domains)."""
        return self.get_known_tunnel_base_domains()[0]

    def _tunnel_portal_urls_text(self):
        """Human-readable "https://a or https://b" text for the known base
        domains, for user-facing messages."""
        return " or ".join(f"https://{d}" for d in self.get_known_tunnel_base_domains())

    def resolve_tunnel_gateway_url(self, share_domain):
        """LDM-#1077: a custom vanity domain is public-URL-only (#1038) --
        confirmed with the product owner that the tunnel *client* must
        always dial into a real Liferay gateway, never the custom domain
        itself, which the gateway doesn't operate on and will never resolve
        for. The gateway may pick an edge server by the client's
        geolocation once connected, but that negotiation happens inside the
        lfr-tunnel client/protocol itself after reaching this initial
        central server -- LDM's only job is pointing at a real, resolvable
        one.
        """
        known = self.get_known_tunnel_base_domains()
        gateway_domain = (
            share_domain if share_domain in known else self.get_default_tunnel_domain()
        )
        return f"https://tunnel.{gateway_domain}"

    #: Clients already warned about in this process, so a command that resolves
    #: the client several times says it once.
    _warned_client_paths: ClassVar[set[str]] = set()

    def _resolve_existing_binary(self, quiet=False):
        """The lfr-tunnel client LDM may use, or None. LDM-#2562.

        Order: LDM_LFR_TUNNEL_BIN, `lfr_tunnel_bin`, the EDR-excluded location,
        PATH, then legacy ~/.ldm/bin. The excluded location comes BEFORE PATH:
        a stale copy on PATH (an old runningpoc\\bin, a Homebrew install) used
        to win over a good install, and was executed -- `-version` -- just to
        find out whether it worked, which is what endpoint protection blocks.

        The decision is taken on the resolved path before anything runs
        (LDM-#1871, #1883, now for every location): a PATH or legacy candidate
        that is not the excluded binary is reported and never executed. An
        explicit override is the user's own choice and still runs, with a
        warning -- off Liferay's endpoint protection it is legitimate.

        `quiet` leaves the reporting to the caller: doctor shows it as a row
        and a hint rather than as loose warnings.
        """
        from ldm_core.handlers import tunnel_client_path as tcp

        env_value = os.environ.get("LDM_LFR_TUNNEL_BIN") or os.environ.get(
            "LFR_TUNNEL_BIN"
        )
        config_value = self.manager.config.get_global_config().get("lfr_tunnel_bin")

        for source, path in tcp.candidates(env_value, config_value):
            if not tcp.may_run(source, path):
                if not quiet:
                    self._warn_client_once(path, *tcp.refusal_text(path))
                continue
            if (
                not quiet
                and source in tcp.OVERRIDE_SOURCES
                and not tcp.is_excluded(path)
            ):
                self._warn_client_once(path, tcp.override_warning(path, source))
            if self._get_installed_version(path):
                return path
        return None

    def _warn_client_once(self, path, summary, tip=None):
        key = os.path.normcase(str(path))
        if key in ShareService._warned_client_paths:
            return
        ShareService._warned_client_paths.add(key)
        UI.warning(summary)
        if tip:
            UI.info(tip)

    def _get_binary_path(self):
        """Returns the lfr-tunnel client to use, or the excluded location.

        LDM-#1576: LDM installs nothing now, so when no client resolves this
        is only the notional path used in messages and not-found checks. It
        names the EDR-excluded location, because that is where the binary
        belongs (LDM-#2562: one source for that path).
        """
        from ldm_core.handlers import tunnel_client_path as tcp

        existing = self._resolve_existing_binary()
        if existing:
            return existing
        return tcp.excluded_client_path()

    def _get_installed_version(self, bin_path):
        """Queries the binary version by running it with -version."""
        if not bin_path.exists():
            return None
        try:
            res = subprocess.run(
                [str(bin_path), "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            output = (res.stdout or res.stderr or "").strip()
            match = re.search(r"v?(\d+\.\d+\.\d+)", output)
            if match:
                return match.group(1)
        except Exception:
            pass
        return None

    def _get_docker_installed_version(self, image, target_name: str | None = None):
        """Queries the docker image version by running it with -version."""
        try:
            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
            res = subprocess.run(
                [*docker_prefix, "run", "--rm", image, "-version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            output = (res.stdout or res.stderr or "").strip()
            match = re.search(r"v?(\d+\.\d+\.\d+)", output)
            if match:
                return match.group(1)
        except Exception:
            pass
        return None

    def _ensure_binary(self):
        """Resolves the lfr-tunnel client. LDM does not install one.

        LDM-#1576: LDM used to fetch an unsigned binary from a GitHub release,
        chmod +x it and run it, with no checksum and no signature check --
        `download_file` verifies neither. That download -> chmod -> execute
        sequence is what endpoint protection objects to, and relocating the
        destination would not have changed it.

        It was never really management either. The client self-upgrades, and
        `_verify_compatibility` already tells users to run `lfr-tunnel
        -upgrade`, so LDM owned exactly one moment -- first install -- and
        nothing after it. Following the first self-upgrade the file was no
        longer the one LDM put there.

        A user-configured `lfr_tunnel_install_cmd` is still honoured: that is
        the user's own command, involves no unsigned fetch by LDM, and is the
        migration path for anyone who relied on auto-install.
        """
        bin_path = self._get_binary_path()
        installed_ver = self._get_installed_version(bin_path)

        if installed_ver:
            return bin_path

        if getattr(self.manager, "dry_run", False):
            return bin_path

        custom_cmd = (
            os.environ.get("LDM_LFR_TUNNEL_INSTALL_CMD")
            or os.environ.get("LFR_TUNNEL_INSTALL_CMD")
            or self.manager.config.get_global_config().get("lfr_tunnel_install_cmd")
        )

        # --auto-install-lfr-tunnel still parses on every subcommand that
        # declares it and still means "do not ask me" -- deprecated, not
        # removed. With a custom command configured its behaviour is unchanged.
        # Without one there is nothing left for it to authorise, so say so
        # instead of failing silently.
        auto_install = getattr(self.manager.args, "auto_install_lfr_tunnel", False)
        if auto_install and not custom_cmd:
            UI.warning(
                "--auto-install-lfr-tunnel no longer downloads a client: LDM "
                "does not install unsigned binaries. Install lfr-tunnel "
                "yourself, or set 'lfr_tunnel_install_cmd' in ~/.ldmrc to a "
                "command that installs it."
            )

        if custom_cmd:
            authorized = auto_install
            if not authorized and not self.manager.non_interactive:
                authorized = UI.confirm(
                    f"lfr-tunnel not found. Run custom installation command "
                    f"'{custom_cmd}'? [Y/n]",
                    default="Y",
                )
            if authorized:
                UI.detail(f"Running custom installation command: {custom_cmd}")
                import shlex

                safe_cmd = shlex.split(custom_cmd)
                res = run_command(safe_cmd, check=False)
                if res is None:
                    UI.die("Custom installation command failed.", exit_code=3)

                resolved_bin = self._resolve_existing_binary()
                if resolved_bin:
                    new_ver = self._get_installed_version(resolved_bin)
                    UI.success(
                        f"lfr-tunnel v{new_ver} ready (installed via custom command)."
                    )
                    return resolved_bin
                UI.die(
                    "Ran the custom installation command, but still cannot "
                    "find an lfr-tunnel client.",
                    details=f"Command: {custom_cmd}",
                    tip=(
                        "Check that it installs onto PATH, or set "
                        "'lfr_tunnel_bin' in ~/.ldmrc to the installed path."
                    ),
                    exit_code=3,
                )

        # No client, and nothing configured to install one. There is nothing to
        # consent to, so explain rather than prompt.
        UI.die(
            "No lfr-tunnel client found.",
            details=(
                "LDM does not install one: the client self-upgrades and is "
                "distributed by its own project."
            ),
            tip=(
                f"Install it to {bin_path.parent} -- the only location "
                "endpoint protection allows (LDM-#2562) -- with:\n"
                f"        {tunnel_install_command()}\n"
                "    Already have one elsewhere? Set 'lfr_tunnel_bin' in "
                "~/.ldmrc, or the LDM_LFR_TUNNEL_BIN environment variable; "
                "LDM warns if it is outside that location.\n"
                "    Prefer not to install a host binary at all? Use the "
                "containerised provider:\n"
                "        ldm share --share-provider lfr-tunnel-docker"
            ),
            exit_code=3,
        )
        return bin_path  # unreachable; UI.die exits, but keeps the type honest

    def _verify_compatibility(self, cmd_prefix, local_version):
        """Checks the client against the remote server for minimum and latest versions."""
        if not local_version or not cmd_prefix:
            return

        try:
            res = subprocess.run(
                [*cmd_prefix, "-check-version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if res.returncode != 0 or not res.stdout:
                return

            data = json.loads(res.stdout.strip())
            latest_version = data.get("latest_version")
            min_version = data.get("min_version")

            if not latest_version or not min_version:
                return

            local_tuple = version_to_tuple(local_version)
            min_tuple = version_to_tuple(min_version)
            latest_tuple = version_to_tuple(latest_version)

            lv_str = (
                local_version if local_version.startswith("v") else f"v{local_version}"
            )
            latest_str = (
                latest_version
                if latest_version.startswith("v")
                else f"v{latest_version}"
            )

            if local_tuple < min_tuple:
                # LDM-#2504: warn, never refuse. The gateway gives each user a
                # grace period from their first registration with an old
                # client, during which the tunnel works; refusing here made
                # LDM stricter than the gateway, so an LDM user was blocked on
                # the day of a min_version raise while a direct client user
                # kept working. The refusal is the gateway's to make, and when
                # it comes is_min_version_failure() explains it.
                UI.warning(
                    f"Your Liferay Tunnel client ({lv_str}) is below the gateway's "
                    f"minimum version ({min_version}). It may keep working for a "
                    "grace period, after which the gateway will refuse it. "
                    "Upgrade with 'lfr-tunnel -upgrade' or "
                    f"'docker pull {LFR_TUNNEL_IMAGE}'."
                )
            elif local_tuple < latest_tuple:
                UI.warning(
                    f"An update is available for lfr-tunnel (Current: {lv_str}, Latest: {latest_str})"
                )
        except Exception:
            pass

    # LDM-#2705: where LDM keeps its own copy of the tunnel token.
    TOKEN_KEYRING_SERVICE = "liferay-docker-manager"
    TOKEN_KEYRING_USER = "lfr_tunnel_token"

    @staticmethod
    def _token_file_path():
        return get_actual_home() / ".lfr-tunnel" / "token"

    def _find_stored_token(self):
        """Returns `(token, source)` without prompting and without writing.

        LDM-#2705: `~/.lfr-tunnel/token` outranks the keyring. It is the only
        copy `lfr-tunnel login` updates, so a token replaced the documented way
        used to lose to the stale keyring copy LDM saved on first use -- at
        both layers, since LDM then injected that copy as LFT_CLIENT_TOKEN and
        the client ranks the variable above its own file.

        `source` is one of "env", "token_file", "keyring", "ldmrc", or None.
        """
        # 1. An explicit variable in LDM's own environment. One LDM itself
        # exported for the sidecar (export_sidecar_token) is not the user's:
        # skip it, so it is neither credited nor blamed as theirs (LDM-#2706).
        token = os.environ.get("LFT_CLIENT_TOKEN")
        if token and not self._is_own_export(token):
            return token, "env"

        # 2. ~/.lfr-tunnel/token -- what `lfr-tunnel login` writes.
        token_file = self._token_file_path()
        if token_file.exists():
            if platform.system().lower() != "windows":
                try:
                    token_file.chmod(0o600)
                except OSError:
                    pass
            with contextlib.suppress(Exception):
                token = token_file.read_text().strip()
                if token:
                    return token, "token_file"

        # 3. OS keyring
        from ldm_core.utils import get_keyring_token

        token = get_keyring_token(self.TOKEN_KEYRING_SERVICE, self.TOKEN_KEYRING_USER)
        if token:
            return token, "keyring"

        # 4. LDM global config (.ldmrc)
        config = self.manager.config.get_global_config()
        token = config.get("lfr_tunnel_token")
        if token:
            return token, "ldmrc"

        return None, None

    def _is_own_export(self, env_token):
        """True when the environment variable holds the token this process
        resolved from a stored source -- i.e. LDM put it there itself.

        Compared in memory against the token this process already holds; no
        hash is kept, since nothing here outlives the process."""
        import hmac

        resolved = getattr(self, "_resolved_token", None)
        return (
            resolved is not None
            and getattr(self, "_token_source", None) not in (None, "env")
            and hmac.compare_digest(str(env_token), resolved)
        )

    def _record_token_source(self, source, token):
        self._token_source = source
        self._resolved_token = str(token)
        UI.detail(f"Tunnel token source: {self._describe_token_source(source)}")

    def _refresh_keyring_from_file(self, token):
        """LDM-#2705: a keyring copy that differs from the token file is stale
        -- the file is what `lfr-tunnel login` replaces. Bring it in line, so
        a later run without the file does not resurrect the old token. No
        entry is created where there was none."""
        from ldm_core.utils import get_keyring_token, set_keyring_token

        stored = get_keyring_token(self.TOKEN_KEYRING_SERVICE, self.TOKEN_KEYRING_USER)
        if stored and stored != token:
            set_keyring_token(
                self.TOKEN_KEYRING_SERVICE, self.TOKEN_KEYRING_USER, token
            )
            UI.detail(
                "Updated the tunnel token in the OS keyring from "
                f"{self._token_file_path()}."
            )

    def _describe_token_source(self, source):
        """A human-readable name for a token source. Never the value."""
        home = get_actual_home()
        return {
            "env": "the LFT_CLIENT_TOKEN environment variable",
            "token_file": str(self._token_file_path()),
            "keyring": (
                f"the OS keyring ({self.TOKEN_KEYRING_SERVICE} / "
                f"{self.TOKEN_KEYRING_USER})"
            ),
            "ldmrc": f"the {self.TOKEN_KEYRING_USER} key in {home / '.ldmrc'}",
            "prompt": "the token you entered at the prompt",
        }.get(source, "an unknown source")

    def _token_source_hint(self):
        """LDM-#2706: where the refused token came from, and how to replace
        it. Names LFT_CLIENT_TOKEN only when that variable really was set in
        LDM's own environment."""
        source = getattr(self, "_token_source", None)
        token_file = self._token_file_path()
        if source == "env":
            return (
                "The token came from the LFT_CLIENT_TOKEN environment variable "
                "in LDM's environment. Replace or unset that variable."
            )
        if source in ("token_file", "prompt"):
            return (
                f"The token came from {self._describe_token_source(source)}"
                + (f" (saved to {token_file})" if source == "prompt" else "")
                + ". Replace it with `lfr-tunnel login`."
            )
        if source == "keyring":
            return (
                f"The token came from {self._describe_token_source(source)}. "
                "Clear it with `ldm share token --reset`, then run "
                f"`lfr-tunnel login` to save a new token to {token_file}."
            )
        if source == "ldmrc":
            return (
                f"The token came from {self._describe_token_source(source)}. "
                f"Replace that key, or clear it with `ldm share token --reset` "
                f"and run `lfr-tunnel login` to save a new token to {token_file}."
            )
        return (
            f"LDM reads the token from {token_file}, then the OS keyring, then "
            f"{get_actual_home() / '.ldmrc'}; `ldm share token` shows which "
            "one is in use."
        )

    def _auth_failure_reason(self, detail=None):
        detail = detail or "Gateway returned 401 Unauthorized."
        return f"Authentication Failed: {detail} {self._token_source_hint()}"

    def cmd_token(self, reset=False):
        """`ldm share token [--reset]` (LDM-#2705).

        Without `--reset`, says which source `ldm share` would use. With it,
        removes LDM's own copies -- the OS keyring entry and the `.ldmrc` key
        -- leaving `~/.lfr-tunnel/token`, which belongs to the lfr-tunnel
        client and is replaced with `lfr-tunnel login`. Never prints a token.
        """
        if not reset:
            token, source = self._find_stored_token()
            if token:
                UI.info(f"Tunnel token source: {self._describe_token_source(source)}")
            else:
                UI.info(
                    "No tunnel token is stored. `ldm share start` will ask for "
                    "one, or run `lfr-tunnel login`."
                )
            return

        from ldm_core.utils import delete_keyring_token, save_global_config_safe

        cleared = []
        if delete_keyring_token(self.TOKEN_KEYRING_SERVICE, self.TOKEN_KEYRING_USER):
            cleared.append(self._describe_token_source("keyring"))

        config = self.manager.config.get_global_config()
        if self.TOKEN_KEYRING_USER in config:
            config.pop(self.TOKEN_KEYRING_USER)
            if save_global_config_safe(get_actual_home() / ".ldmrc", config):
                cleared.append(self._describe_token_source("ldmrc"))

        if cleared:
            UI.success("Cleared the tunnel token from " + " and ".join(cleared) + ".")
        else:
            UI.info("LDM holds no copy of the tunnel token; nothing to clear.")

        token_file = self._token_file_path()
        if token_file.exists():
            UI.info(
                f"{token_file} is left in place: `ldm share` now uses it. "
                "Replace it with `lfr-tunnel login` if it is stale too."
            )
        if os.environ.get("LFT_CLIENT_TOKEN"):
            UI.warning(
                "LFT_CLIENT_TOKEN is set in this environment and outranks every "
                "stored copy. Unset it to use a stored token."
            )

    def _get_auth_token(self):
        """Retrieves the access token in priority order, prompting the user if missing.

        Records the source on `self._token_source` (LDM-#2706) rather than
        widening the return value, which the composer and a dozen test doubles
        depend on.
        """
        token, source = self._find_stored_token()
        if token:
            if source == "token_file":
                self._refresh_keyring_from_file(token)
            self._record_token_source(source, token)
            return token

        token_file = self._token_file_path()

        # Priority 5: Interactive prompt
        if not self.manager.non_interactive:
            token = UI.ask("Enter your Liferay Tunnel token (LFT_CLIENT_TOKEN)")
            if token:
                token = token.strip()

                # 1. Save in OS Keyring
                from ldm_core.utils import set_keyring_token

                set_keyring_token(
                    self.TOKEN_KEYRING_SERVICE, self.TOKEN_KEYRING_USER, token
                )

                # 2. Save securely in LDM global config
                config = self.manager.config.get_global_config()
                config["lfr_tunnel_token"] = token
                from ldm_core.utils import save_global_config_safe

                config_path = get_actual_home() / ".ldmrc"
                save_global_config_safe(config_path, config)

                # 3. Write securely to ~/.lfr-tunnel/token (for the native client)
                from ldm_core.utils import safe_write_text

                with contextlib.suppress(OSError):
                    token_file.parent.mkdir(parents=True, exist_ok=True)
                safe_write_text(token_file, token, mode=0o600)

                self._record_token_source("prompt", token)
                return token

        UI.die(
            "Liferay Tunnel token (LFT_CLIENT_TOKEN) not found. Please set LFT_CLIENT_TOKEN environment variable."
        )
        return None

    def _assert_provider_can_reach_target(self, provider, project_meta, project_id):
        """Refuses a provider that cannot reach the project's compute node (LDM-#1338).

        The two providers differ in where the tunnel runs:

        - `lfr-tunnel-docker` creates the tunnel container ON the target node
          (via `docker --context`) and reaches Liferay over the compose
          network. Correct for a remote node.
        - `lfr-tunnel` runs a binary on the invoking machine and forwards to
          `meta["host_name"]`, defaulting to localhost. `meta["target"]` is
          never consulted, so for a project on a remote node it tunnels to the
          developer's own localhost.

        That failure is silent and misattributed: the tunnel starts, a public
        URL is printed, and `share status` reports it running. Requests then
        fail -- or worse, reach whatever unrelated container the developer
        happens to have on that port, served under the project's public URL.
        Nothing in the output points at the provider, so the time goes on
        debugging the tunnel or the gateway.

        Refused rather than warned: a warning would print alongside the success
        message and the URL, which is close to what already happens.

        The escape hatch is real -- an explicitly set `host_name` the developer
        can reach makes the native provider work, because the tunnel forwards
        there instead of to localhost. So this fires only on the unambiguous
        case: remote target AND `host_name` still defaulting to localhost.
        """
        if provider != "lfr-tunnel":
            return

        target_name = (project_meta or {}).get("target")
        from ldm_core.config import get_active_target

        target = get_active_target(target_name)

        # Same predicate DockerService.get_docker_cmd_prefix() uses to decide
        # whether a target is genuinely remote -- including that all of
        # 127.0.0.0/8 counts as local. Two definitions of "is this remote"
        # disagreeing is what #1324 had to unpick for project discovery.
        if target.name == "local" or is_local_host(target.host):
            return

        host_name = (project_meta or {}).get("host_name") or "localhost"
        # LDM-#2503 review: a `*.localhost` name is loopback (RFC 6761), so it
        # points at this machine exactly as `localhost` does -- not an escape.
        if not is_loopback_host_name(host_name):
            # Explicitly pointed somewhere reachable; the native provider
            # forwards there and can legitimately work.
            return

        UI.error(
            f"Project '{project_id}' runs on compute node "
            f"'{target.name}' ({target.host}), but the native lfr-tunnel "
            "provider runs the tunnel on this machine and forwards to "
            "localhost -- it cannot reach a project on another host."
        )
        UI.info("Use the containerised provider instead:")
        UI.info("    ldm share start --provider lfr-tunnel-docker")
        UI.info("  (or set share_provider=lfr-tunnel-docker in the project's meta)")
        UI.info(
            "  If this machine can reach the node directly, setting the "
            "project's host_name to its address also works."
        )
        UI.die(
            "Refusing to start a tunnel that cannot reach the project.",
            exit_code=3,
        )

    def _assert_target_is_running(self, provider, project_meta, project_id):
        """Refuse a tunnel to a project that is not running (LDM-#2009).

        Reported as an eight-word gateway message after a full start sequence::

            Tunnel healthcheck failed: Downstream Offline: Local target port
            8080 is not responsive.

        That is accurate and close to useless. The project had no containers at
        all, which LDM could have established locally before resolving a
        domain, ensuring a binary, checking its version against the gateway,
        fetching a token, leasing a subdomain and starting a background
        process -- all of which happened first, so the answer arrived last and
        in the vocabulary of the tunnel rather than of the project.

        Refused rather than warned, for the reason
        `_assert_provider_can_reach_target()` gives: a warning prints alongside
        a public URL that will not work.

        Native provider only, matching that sibling. `lfr-tunnel-docker`
        creates its sidecar through the project's own compose run, so a
        stopped project is a normal starting point there, not an error.
        """
        if provider != "lfr-tunnel":
            return
        # A dry run resolves and prints; it never connects, so there is
        # nothing for a downstream to be offline for.
        if getattr(self.manager, "dry_run", False):
            return

        meta = project_meta or {}
        container = (
            meta.get("liferay_container_name")
            or meta.get("container_name")
            or project_id
        )
        if not container:
            return

        status = self.manager.get_container_status(
            container, target_name=meta.get("target")
        )
        if status in self.RUNNING_CONTAINER_STATES:
            return

        # "unknown" is what a missing container reports, and it is also what a
        # docker that cannot be reached reports. Both mean the same thing for
        # this decision -- nothing is serving on the port -- so they share a
        # refusal rather than being teased apart into two.
        seen = (
            "it has no containers"
            if status == "unknown"
            else f"container '{container}' reports '{status}'"
        )
        UI.die(
            f"Project '{project_id}' is not running, so there is nothing to share.",
            details=(
                f"Checked before starting a tunnel: {seen}. A tunnel would "
                "come up, publish a URL and fail every request -- which the "
                "gateway reports as 'Downstream Offline', describing the "
                "symptom rather than the cause."
            ),
            tip=f"Start it first:\n    ldm start {project_id}",
            exit_code=3,
        )

    def _downstream_offline_hint(self, err_msg, project_meta, project_id, ports):
        """What the project is doing when the gateway says 'Downstream Offline'.

        LDM-#2551. A stopped project is refused before any tunnel starts
        (`_assert_target_is_running`, LDM-#2009). That check lets a container
        that is up but still booting through, on purpose, and then the gateway
        reports only that the port did not answer -- which testers read as
        "the project isn't running". Ask the project, and name the case.

        Returns a tip for `UI.die`, or None when there is nothing to add.
        """
        if not str(err_msg or "").startswith("Downstream Offline") or not project_id:
            return None
        meta = project_meta or {}
        container = (
            meta.get("liferay_container_name")
            or meta.get("container_name")
            or project_id
        )
        target = meta.get("target")
        # State first: an exited container can keep a stale 'healthy'
        # (LDM-#2429), so health is read only for a running one.
        state = self.manager.get_container_state(container, target_name=target)
        if state not in ("running", "restarting"):
            return (
                f"Project '{project_id}' is not running (container '{container}' "
                f"reports '{state}'). Start it, then share again:\n"
                f"    ldm start {project_id}"
            )
        health = self.manager.get_container_status(container, target_name=target)
        if health == "starting":
            return (
                f"Liferay in '{project_id}' is still starting, so nothing answers "
                "on its port yet. Share again once it is ready:\n"
                f"    ldm status {project_id}"
            )
        if health == "unhealthy":
            return (
                f"Liferay in '{project_id}' is failing its healthcheck. "
                f"See why with:\n    ldm logs {project_id}"
            )
        return self._running_port_hint(meta, project_id, container, ports)

    def _running_port_hint(self, meta, project_id, container, ports):
        """`_downstream_offline_hint` for a running, healthy project."""
        port = str(ports or "8080").split(",")[0].strip()
        head = (
            f"Project '{project_id}' is running, but nothing answered on port "
            f"{port} on this machine."
        )
        # LDM-#2604: this used to send the user to `ldm status`, which shows
        # no port at all -- and an SSL project has none to show.
        if not self._publishes_direct_port(meta):
            return (
                f"{head} It publishes no local port: it is served over SSL as "
                f"https://{meta.get('host_name')} through LDM's proxy only. "
                "Run it without SSL, which publishes its port:\n"
                f"    ldm run {project_id} --no-ssl\n"
                "or name a local port that serves it with --ports."
            )
        published = str(meta.get("port") or 8080)
        if published != port:
            return (
                f"{head} The project publishes port {published}:\n"
                f"    ldm share start {project_id} --ports {published}"
            )
        return (
            f"{head} That is the port it publishes; see what Docker maps with:\n"
            f"    docker port {container}\n"
            "or name another local port with --ports."
        )

    def resolve_share_config(  # noqa: C901, PLR0912, PLR0915
        self, project_meta=None, provider=None, domain=None, domain_source=None
    ):
        """Resolves share provider and share domain, prompting the user if not configured."""
        # 1. Resolve provider
        if not provider:
            provider = getattr(self.manager.args, "share_provider", None) or getattr(
                self.manager.args, "provider", None
            )
            if provider and not isinstance(provider, str):
                provider = None
        if not provider and project_meta:
            provider = project_meta.get("share_provider")
        if not provider:
            global_config = self.manager.config.get_global_config()
            provider = global_config.get("share_provider")
        if not provider:
            if self.manager.non_interactive:
                provider = "lfr-tunnel"
            else:
                provider = UI.ask(
                    "Choose sharing provider (lfr-tunnel, lfr-tunnel-docker, ngrok)",
                    "lfr-tunnel",
                )
                if provider not in ["lfr-tunnel", "lfr-tunnel-docker", "ngrok"]:
                    provider = "lfr-tunnel"
                self.manager.config.set_global_config("share_provider", provider)

        # 2. Resolve domain. LDM-#2019: each branch also records WHERE the
        # value came from. The reported confusion was not a wrong domain --
        # it was a correct one arriving from stored state with nothing saying
        # so, and the resolution order below is invisible from the outside.
        self._share_domain_source = domain_source if domain else None
        if not domain:
            domain = getattr(self.manager.args, "share_domain", None) or getattr(
                self.manager.args, "domain", None
            )
            if domain and not isinstance(domain, str):
                domain = None
            if domain:
                self._share_domain_source = "the command line"
        # LDM-#2191: `--domain default` asks for the standard gateway. Resolved
        # here rather than in the CLI so that every caller gets it -- cmd_start,
        # `ldm run --share`, and the compose-fragment path all funnel through
        # this function, and a sentinel honoured in only one of them would be a
        # worse trap than the one it replaces.
        if (
            isinstance(domain, str)
            and domain.strip().lower() in STANDARD_DOMAIN_ALIASES
        ):
            domain = self.get_default_tunnel_domain()
            self._share_domain_source = "the command line (--domain default)"
        # LDM-#2503: a custom domain this project asked for on an earlier run
        # wins over `share_domain`, which earlier releases filled with whatever
        # domain they resolved -- see share_custom_domain.py.
        if not domain and project_meta:
            domain = project_meta.get(CUSTOM_DOMAIN_META_KEY) or project_meta.get(
                "share_domain"
            )
            if domain:
                self._share_domain_source = "this project's meta"
        if not domain:
            global_config = self.manager.config.get_global_config()
            domain = global_config.get("share_domain")
            if domain:
                self._share_domain_source = "~/.ldmrc"
        if not domain:
            if provider in ["lfr-tunnel", "lfr-tunnel-docker"]:
                known_domains = self.get_known_tunnel_base_domains()
                default_domain = known_domains[0]
                if self.manager.non_interactive:
                    domain = default_domain
                    self._share_domain_source = "LDM's default"
                else:
                    domain = UI.ask(
                        f"Choose sharing domain ({', '.join(known_domains)})",
                        default_domain,
                    )
                    if self.is_custom_share_domain(domain):
                        # LDM-#2503: a custom domain serves one project, so it
                        # is never saved for every project on the machine.
                        self._share_domain_source = (
                            "your prompt answer, for this project only"
                        )
                    else:
                        self.manager.config.set_global_config("share_domain", domain)
                        # Worth naming explicitly: this answer has just been
                        # saved to ~/.ldmrc for EVERY project on this machine.
                        self._share_domain_source = (
                            "your prompt answer, now saved to ~/.ldmrc"
                        )
            else:
                domain = ""

        # LDM-#2008: one field, three kinds of value. Normalise here, at the
        # single point every source (flag, project meta, ~/.ldmrc, prompt)
        # funnels through, so a host on a known base cannot be mistaken for a
        # vanity domain by the note below, by the gateway pin, or by the URL
        # the caller goes on to build.
        derived_subdomain, domain = self.split_share_host(domain)
        if derived_subdomain:
            self._derived_share_subdomain = derived_subdomain
            self._derived_subdomain_from = self._share_domain_source
            if not self._split_host_note_shown:
                self._split_host_note_shown = True
                UI.info(
                    f"Read '{derived_subdomain}.{domain}' as subdomain "
                    f"'{derived_subdomain}' on '{domain}'."
                )

        domain = self._set_aside_shared_custom_domain(provider, domain, project_meta)

        # LDM-#1038: a custom vanity domain silently "just works" from LDM's
        # side (LFT_SERVER_URL is built from whatever string was typed in),
        # but the gateway will only route it once it's been registered and
        # approved in the Liferay Tunnel portal. Without this note, a typo'd
        # or unregistered domain fails with nothing to explain why.
        if (
            provider in ("lfr-tunnel", "lfr-tunnel-docker")
            and domain
            and domain not in self.get_known_tunnel_base_domains()
            and not self._custom_domain_note_shown
        ):
            self._custom_domain_note_shown = True
            UI.info(
                f"Using custom domain '{domain}' for Liferay Tunnel sharing. "
                "Custom domains must be registered and approved in the Liferay "
                f"Tunnel portal ({self._tunnel_portal_urls_text()}) "
                "before they will resolve."
            )

        return provider, domain

    def _set_aside_shared_custom_domain(self, provider, domain, project_meta):
        """LDM-#2503: a custom domain is the WHOLE hostname of ONE tunnel, so it
        is requested only for the project that asked for it -- on the command
        line, or stored by such a request under share_custom_domain.

        One found anywhere else (~/.ldmrc, or a `share_domain` an earlier
        release copied into this project's meta) would have every project ask
        for the same domain; the gateway leases it to the first and refuses the
        rest. So it is set aside, said once, and the standard gateway is used.
        """
        if provider not in ("lfr-tunnel", "lfr-tunnel-docker"):
            return domain
        if not self.is_custom_share_domain(domain):
            return domain
        if self._custom_domain_is_requested(domain, project_meta):
            return domain
        ignored_from = self._share_domain_source or "configuration"
        if not self._ignored_custom_domain_note_shown:
            self._ignored_custom_domain_note_shown = True
            UI.warning(
                f"Not using custom domain '{domain}' from {ignored_from}: a "
                "custom domain serves one tunnel at a time, so LDM requests "
                "it only for a project that names it. To share this project "
                f"on it, run 'ldm share start --domain {domain}'."
            )
        self._share_domain_source = (
            f"LDM's default (custom domain in {ignored_from} not used)"
        )
        return self.get_default_tunnel_domain()

    def is_custom_share_domain(self, value):
        """True when ``value`` is a custom domain rather than a gateway's (LDM-#2503).

        Neither a known gateway base domain (`lfr-demo.se`) nor a host on one
        (`peters.lfr-demo.se`) -- those are the gateway's own namespace. The
        known list includes what the gateway advertises in
        `supported_domains`, so a base domain added server side is not taken
        for a custom one.
        """
        if not isinstance(value, str) or not value.strip():
            return False
        if value.strip().lower() in STANDARD_DOMAIN_ALIASES:
            return False
        sub, base = self.split_share_host(value)
        return (
            sub is None
            and bool(base)
            and base not in self.get_known_tunnel_base_domains()
        )

    def _custom_domain_is_requested(self, domain, project_meta):
        """Whether ``domain`` came from a per-project request (LDM-#2503)."""
        source = self._share_domain_source
        # None only when a caller passed `domain=` without naming its source,
        # i.e. handed LDM the domain to use for this call.
        if source is None or source.startswith(
            ("--", "the command line", "your prompt answer")
        ):
            return True
        stored = (project_meta or {}).get(CUSTOM_DOMAIN_META_KEY)
        return bool(stored) and share_host_from_url(stored) == domain

    def _sidecar_image(self, project_meta=None):
        """The lfr-tunnel-docker image a share of this project uses."""
        args = getattr(self.manager, "args", None)
        image = getattr(args, "share_image", None)
        if isinstance(image, str) and image:
            return image
        return (project_meta or {}).get("share_image") or LFR_TUNNEL_IMAGE_LATEST

    def project_custom_domain(self, project_meta=None):
        """The custom domain this project's share requests, or None (LDM-#2503).

        For callers that compose rather than start a tunnel -- the composer
        pins Liferay's `web.server.host` with it. A flag on this invocation
        wins, then the project's `share_custom_domain`. The Docker sidecar
        requests one only when its image is known to be new enough
        (LDM-#2543): by its tag, or by the version `share start` probed.
        """
        meta = project_meta or {}
        args = getattr(self.manager, "args", None)
        provider = getattr(args, "share_provider", None)
        if not isinstance(provider, str) or not provider:
            provider = meta.get("share_provider") or "lfr-tunnel"
        if provider == "lfr-tunnel-docker":
            if not client_supports_custom_domain(
                image_version(self._sidecar_image(meta), meta)
            ):
                return None
        elif provider != "lfr-tunnel":
            return None
        for attr in ("share_domain", "domain"):
            value = getattr(args, attr, None)
            if isinstance(value, str) and value:
                if not self.is_custom_share_domain(value):
                    return None
                return share_host_from_url(value)
        stored = meta.get(CUSTOM_DOMAIN_META_KEY)
        if self.is_custom_share_domain(stored):
            return share_host_from_url(stored)
        return None

    def _reconcile_announced_url(self, planned_url, public_url, share_domain):
        """Withdraw the planned URL when the tunnel came up somewhere else.

        LDM-#2191: `cmd_start` prints a URL composed from configuration, starts
        the tunnel, resolves the address it actually got, and prints that too.
        The two were never compared, so an unregistered custom domain falling
        back to the standard gateway -- correct behaviour -- left two
        contradictory URLs on screen and nothing saying the first had not
        happened. The user had already been handed an address that does not
        resolve.

        Same shape as LDM-#2155, #2171 and #2188: the verdict is computed and
        the earlier claim is never retracted.

        Silent when they agree, which is every ordinary share.
        """
        if not planned_url or not public_url or planned_url == public_url:
            return

        UI.warning(
            f"The tunnel came up on {public_url}, not the {planned_url} "
            "announced above. Use the address on this line."
        )

        # LDM-#2503: a custom domain is requested with `-domain` and a refusal
        # fails the share, so a tunnel serving another host is not a quiet
        # fallback -- say what was asked for and how to stop asking.
        if self.is_custom_share_domain(share_domain):
            UI.hint(
                f"'{share_domain}' is a custom domain; LDM asked the gateway for "
                "it, and it must be registered to you in the Liferay Tunnel "
                f"portal ({self._tunnel_portal_urls_text()}). Pass --domain "
                "default to use the standard gateway and clear the custom "
                "domain stored for this project."
            )

    def resolve_public_tunnel_urls(self, subdomain, project_id=None):
        """Resolves all public tunnel URLs natively or via Docker API."""
        urls: list = []
        if getattr(self.manager, "dry_run", False):
            return urls

        import json
        import subprocess

        # 1. Try Native CLI
        try:
            bin_path = self._get_binary_path()
            if bin_path and os.path.exists(bin_path):
                result = subprocess.run(
                    [str(bin_path), "-status-json", "-subdomain", subdomain],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if result.returncode == 0:
                    status_data = json.loads(result.stdout)
                    fetched = status_data.get("public_urls")
                    if fetched and isinstance(fetched, list):
                        urls.extend(fetched)
        except Exception:
            pass

        # 2. Try Docker Runtime Inspector API
        if not urls:
            try:
                host = "lfr-tunnel" if os.path.exists("/.dockerenv") else "127.0.0.1"
                req = urllib.request.Request(f"http://{host}:4040/api/info")
                with urllib.request.urlopen(req, timeout=3) as response:  # nosec B310
                    if response.status == 200:
                        data = json.loads(response.read().decode())
                        fetched = data.get("public_urls")
                        if fetched and isinstance(fetched, list):
                            urls.extend(fetched)
            except Exception:
                pass

        return urls

    def resolve_public_tunnel_url(self, subdomain, project_id=None):  # noqa: C901, PLR0912
        """Resolves the primary public tunnel URL, falling back to static generation if offline."""
        urls = self.resolve_public_tunnel_urls(subdomain, project_id)
        if urls:
            return urls[0]

        server_url = os.environ.get("LFT_SERVER_URL")
        domain = None
        from_share_config = False

        if not server_url and project_id:
            try:
                root = self.manager.detect_project_path(project_id)
                if root:
                    # Try from metadata
                    meta = self.manager.read_meta(root)
                    # LDM-#2503: a custom domain is the whole host.
                    custom = self.project_custom_domain(meta)
                    if custom:
                        return f"https://{custom}"
                    # A custom `share_domain` that is not this project's own
                    # request was never asked for, so it is not the host.
                    if (
                        meta
                        and meta.get("share_domain")
                        and not self.is_custom_share_domain(meta["share_domain"])
                    ):
                        domain = meta["share_domain"]

                    if not domain:
                        # Try from .env file
                        env_file = root / ".env"
                        if env_file.exists():
                            for line in env_file.read_text().splitlines():
                                if line.startswith("LFT_SERVER_URL="):
                                    server_url = line.split("=", 1)[1].strip()
                                    break
            except Exception:
                pass

        if not domain:
            if server_url:
                from urllib.parse import urlparse

                parsed = urlparse(server_url)
                netloc = parsed.netloc or parsed.path
                host = netloc.split(":")[0]
                if host.startswith("tunnel."):
                    domain = host[7:]
                else:
                    domain = host
            else:
                # Load from share config resolution fallback
                _, domain = self.resolve_share_config()
                from_share_config = True

        if not domain:
            domain = self.get_default_tunnel_domain()

        # LDM-#2008: the meta and the .env above are read directly, bypassing
        # resolve_share_config()'s normalisation -- so a stored
        # `peters.lfr-demo.se` produced `peters.peters.lfr-demo.se` here even
        # once the rest of the resolution had been fixed.
        _, domain = self.split_share_host(domain)

        # LDM-#2503: resolve_share_config() returns a custom domain only when
        # this invocation asked for it, and it is then the whole host. (A
        # gateway host from LFT_SERVER_URL is not, and keeps the subdomain.)
        if from_share_config and self.is_custom_share_domain(domain):
            return f"https://{domain}"

        return f"https://{subdomain}.{domain}"

    def configured_domain_source(self, project_meta=None):
        """`(domain, source)` as CONFIGURED, resolving nothing (LDM-#2019).

        `resolve_share_config()` cannot be used from `share status`: it
        prompts when nothing is configured, and a status command that asks a
        question is worse than one that says less. It also persists a prompt
        answer machine-wide, which a read-only command must never do.

        So this walks the same precedence -- flag, project meta, `~/.ldmrc`
        -- read-only, and reports `LDM's default` when none of them answered
        rather than picking the default itself.
        """
        for attr in ("share_domain", "domain"):
            value = getattr(getattr(self.manager, "args", None), attr, None)
            if isinstance(value, str) and value:
                _, base = self.split_share_host(value)
                return base, "the command line"
        # LDM-#2503: the same rule resolve_share_config() applies -- a custom
        # domain counts only as this project's own request.
        stored = (project_meta or {}).get(CUSTOM_DOMAIN_META_KEY)
        if self.is_custom_share_domain(stored):
            return share_host_from_url(stored), "this project's meta"
        stored = (project_meta or {}).get("share_domain")
        if stored and not self.is_custom_share_domain(stored):
            _, base = self.split_share_host(stored)
            return base, "this project's meta"
        stored = self.manager.config.get_global_config().get("share_domain")
        if stored and not self.is_custom_share_domain(stored):
            _, base = self.split_share_host(stored)
            return base, "~/.ldmrc"
        return self.get_default_tunnel_domain(), "LDM's default"

    def describe_status_sources(self, project_meta, subdomain, subdomain_source):
        """The provenance line for `share status`, or "" when nothing is known."""
        domain, domain_source = self.configured_domain_source(project_meta)
        parts = []
        if subdomain and subdomain_source:
            parts.append(f"subdomain '{subdomain}' from {subdomain_source}")
        if domain and domain_source:
            parts.append(f"domain '{domain}' from {domain_source}")
        return ", ".join(parts)

    def _describe_address_sources(self, subdomain, domain):
        """Where each half of the public address came from (LDM-#2019).

        Returns an empty string when neither source is known, so a caller can
        print it unconditionally without emitting a bare fragment.
        """
        parts = []
        if subdomain and self._subdomain_source:
            parts.append(f"subdomain '{subdomain}' from {self._subdomain_source}")
        if domain and self._share_domain_source:
            parts.append(f"domain '{domain}' from {self._share_domain_source}")
        return ", ".join(parts)

    def _resolve_subdomain(self, requested, project_id):
        """The subdomain to lease (LDM-#1356, LDM-#2008).

        Three sources, in order: what was asked for, what the configured share
        host implies (`peters.lfr-demo.se` -> `peters`), and the project name.

        A disagreement between the first two is refused rather than resolved.
        Either value is plausibly the intended one, and picking silently is how
        a tunnel comes up on an address the user did not expect -- which is the
        failure LDM-#2008 exists to stop, not one to relocate.

        `dns_label()` is the last resort and is stricter than `sanitize_id()`:
        it lowercases and rejects "_" and ".", both legal in a Docker name and
        illegal in a DNS label. `project_id` is the project DIRECTORY name,
        unsanitized -- a project called "Saarbrücken" asked the gateway for a
        label no DNS label may hold, and on macOS the name arrives
        NFD-decomposed, so it was not even stable across platforms.
        """
        derived = self._derived_share_subdomain
        if requested:
            self._subdomain_source = "the command line"
        elif derived:
            # The subdomain was split out of the share domain, so its source
            # is that domain's source. Named directly when that was a flag --
            # "from --url" beats "from the share domain, from --url" -- and
            # otherwise phrased so the stored location is the visible part,
            # since a stored value is what surprises people.
            origin = self._derived_subdomain_from
            if origin and origin.startswith("--"):
                self._subdomain_source = origin
            elif origin:
                self._subdomain_source = f"the share domain in {origin}"
            else:
                self._subdomain_source = "the share domain"
        else:
            self._subdomain_source = "the project name"
        if requested and derived and requested != derived:
            UI.die(
                f"Conflicting subdomains: --subdomain says '{requested}', but "
                f"the configured share domain resolves to '{derived}'.",
                details=(
                    "A share domain naming a host on a known tunnel base "
                    "domain already carries a subdomain."
                ),
                tip=f"Pass one or the other: --subdomain {requested} with a "
                f"bare base domain, or --domain {derived}.<base> on its own.",
            )
        return requested or derived or dns_label(project_id)

    def _publishes_direct_port(self, project_meta):
        """Whether the project's Liferay port is bound on the host.

        The composer's own rule (`_inject_liferay_share_env`): bound for the
        literal `localhost`, or when SSL is off. Only a definite True from the
        SSL check counts as SSL, so an unknown answer keeps the old behaviour.
        """
        host_name = project_meta.get("host_name") or "localhost"
        if host_name == "localhost":
            return True
        try:
            ssl_active = self.manager.composer._is_ssl_active(host_name, project_meta)
        except Exception:
            return True
        return ssl_active is not True

    def _sidecar_public_urls(self, container_name, subdomain, target_name=None):
        """The public URLs the lfr-tunnel sidecar actually registered; [] if unknown.

        Asked inside the container, the same query `share status` makes for
        this provider. Never raises.
        """
        if not container_name or not subdomain:
            return []
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
        try:
            res = subprocess.run(
                [
                    *docker_prefix,
                    "exec",
                    container_name,
                    "./lfr-tunnel",
                    "-status-json",
                    "-subdomain",
                    subdomain,
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            out = res.stdout if isinstance(res.stdout, str) else ""
            data = json.loads(out.strip() or "{}")
        except (subprocess.SubprocessError, OSError, ValueError):
            return []
        urls = data.get("public_urls") if isinstance(data, dict) else None
        if not isinstance(urls, list):
            return []
        return [u for u in urls if isinstance(u, str) and u]

    @staticmethod
    def _live_tunnel_is_another_projects(api_data, project_meta, root):
        """True when the tunnel answering the inspector API is not this project's.

        Only for a named project, and only when the live tunnel reports a
        subdomain to compare: without either, nothing contradicts the old
        reading, so it stands.
        """
        if root is None:
            return False
        from ldm_core.handlers.share_status_json import (
            live_tunnel_is_another_projects,
        )

        expected = project_meta.get("share_subdomain") or root.name
        return live_tunnel_is_another_projects(api_data, expected)

    def _restore_meta_after_failed_share(self, root, meta_before):
        """Put back the project's meta as it was before a share that failed.

        Never raises: the share's own error is what the user needs to see.
        """
        if root is None or meta_before is None:
            return
        try:
            self.manager.write_meta(root, meta_before)
        except Exception as e:
            UI.debug(f"Could not restore the project's meta: {e}")

    def _refuse_unpublished_port(self, project_id, project_meta, custom_domain):
        host_name = project_meta.get("host_name")
        port = project_meta.get("port") or 8080
        options = []
        if not custom_domain:
            options.append(
                "share it through the Docker sidecar, which reaches Liferay "
                f"inside Docker:\n    ldm share start {project_id} "
                "--provider lfr-tunnel-docker"
            )
        options.append(
            "run the project without SSL, which publishes its port:\n"
            f"    ldm run {project_id} --no-ssl"
        )
        options.append("or name a local port that serves it with --ports.")
        UI.die(
            f"Project '{project_id}' publishes no local port to share.",
            details=(
                f"It is served over SSL as https://{host_name} through LDM's "
                f"proxy only. Its configured port ({port}) is not published by "
                "this project, so sharing it would publish whatever else holds "
                "that port on this machine -- another project, or nothing."
            ),
            tip="\n".join(options),
            exit_code=3,
        )

    def cmd_start(  # noqa: C901, PLR0912, PLR0915
        self,
        project_id=None,
        subdomain=None,
        ports=None,
        provider=None,
        image=None,
        inspector=False,
        domain=None,
        url=None,
    ):
        """Starts the active sharing tunnel (lfr-tunnel or ngrok)."""
        # LDM-#2008: `--url` is not a second mechanism, it is the form the
        # value actually arrives in. A tunnel address is handed over as
        # `https://peters.lfr-demo.se/` -- in chat, in a ticket, in the portal
        # -- and split_share_host() already reduces that to a base domain plus
        # a subdomain, so the flag only has to route it to the same place.
        if url:
            if domain:
                UI.die(
                    "Pass --url or --domain, not both.",
                    tip=f"--url {url} already carries the domain.",
                )
            domain = url
        # LDM-#2019: which flag, not merely "a flag" -- `--url` and `--domain`
        # are different answers to "why this address?".
        domain_source = "--url" if url else ("--domain" if domain else None)
        root = self.manager.detect_project_path(project_id)
        project_id = root.name if root else None
        project_meta = self.manager.read_meta(root) if root else {}

        ports_source = "--ports" if ports else None

        # LCP.json, only when there is no LDM project. LDM-#2397 follow-up: this
        # used to run first, for the project too, and joined the entries as
        # Python reprs -- every real LCP.json lists ports as objects
        # (`[{"port": 8080, "external": false}]`), so the client got
        # `-ports "{'port': 8080, ...}"`. It silently dropped that and
        # auto-discovered, which is the wrong-project path #2397 closed; the
        # strict client (lfr-tunnel #2484) refuses it outright. A project's
        # LCP.json ports are also its CONTAINER ports, not the host port LDM
        # published, which is the project's own `port` (below, native branch).
        if not ports and not root:
            ports, lcp_name = lcp_json_ports(Path.cwd())
            if ports:
                ports_source = lcp_name
                UI.detail(f"Detected ports {ports} from {lcp_name}")

        # LDM-#2015: warm the gateway's advertised domain list before
        # anything classifies against it. Explicit rather than lazy inside
        # the accessor: that accessor runs everywhere, including under
        # --dry-run and throughout the suite, and must never reach the
        # network. No-op on a dry run, when an override is configured, and
        # when the cache is fresh.
        self.refresh_supported_domains()

        # Resolve provider and domain
        provider, share_domain = self.resolve_share_config(
            project_meta, provider=provider, domain=domain, domain_source=domain_source
        )
        # LDM-#1338: checked here, as soon as the provider is known and before
        # any binary download, version check or tunnel start -- so the refusal
        # arrives instead of a working-looking tunnel, not after one.
        self._assert_provider_can_reach_target(provider, project_meta, project_id)
        # LDM-#2009: and for the same reason -- before any binary, version
        # check, token or gateway round trip.
        self._assert_target_is_running(provider, project_meta, project_id)
        # LDM-#2526: and before anything goes public, refuse an instance that
        # still accepts the default admin login unless the user says so.
        from ldm_core.handlers.share_credentials import (
            assert_default_credentials_acceptable,
        )

        assert_default_credentials_acceptable(self.manager, project_meta)

        dry_run = bool(getattr(self.manager, "dry_run", False))

        # LDM-#2503: resolve_share_config() lets a custom domain through only
        # when this project asked for it, so whatever custom domain is left is
        # one to request.
        custom_domain = (
            share_domain if self.is_custom_share_domain(share_domain) else None
        )
        # LDM-#2543: the sidecar's image is probed once, here, when it matters
        # before anything is written; the sidecar branch below reuses it.
        sidecar_version = None
        if custom_domain and provider == "lfr-tunnel-docker" and not dry_run:
            sidecar_image = image or self._sidecar_image(project_meta)
            sidecar_version = self._get_docker_installed_version(
                sidecar_image, project_meta.get("target")
            )
            # The image reads LFT_CLIENT_CUSTOM_DOMAIN from v1.52.12, the same
            # release as the native client's -domain. An unknown version is
            # refused, before anything is written or started: an older image
            # ignores the variable and would serve the gateway's address.
            if not client_supports_custom_domain(sidecar_version):
                found = f"v{sidecar_version}" if sidecar_version else "unknown"
                UI.die(
                    f"Custom domain '{custom_domain}' needs lfr-tunnel "
                    f"v{MIN_CUSTOM_DOMAIN_CLIENT_VERSION} or later "
                    f"(image {sidecar_image}: {found}).",
                    details=(
                        "An older image ignores the custom domain and would "
                        "share the project on the gateway's address instead."
                    ),
                    tip=(
                        "Pull the current image and share again:\n"
                        f"    docker pull {LFR_TUNNEL_IMAGE_LATEST}\n"
                        "or share with the native client:\n"
                        f"    ldm share start --provider lfr-tunnel --domain {custom_domain}"
                    ),
                    exit_code=3,
                )
        # LDM-#2567: the native client dials a port on THIS machine, and an SSL
        # project publishes none -- the composer binds Liferay's port only for
        # `localhost` or without SSL, and serves the rest through the proxy
        # alone. Falling back to the meta port then published whatever else
        # held it: in the pre.5 share checks, another project's Liferay. The
        # sidecar is unaffected; it reaches Liferay inside Docker.
        if (
            provider == "lfr-tunnel"
            and not ports
            and root
            and not self._publishes_direct_port(project_meta)
        ):
            self._refuse_unpublished_port(project_id, project_meta, custom_domain)
        other_claimants: list[str] = []
        if custom_domain and not dry_run:
            # One live tunnel per custom domain. Another project holding the
            # same one is legitimate -- only one of them may be shared at a
            # time -- so this warns rather than refuses; the gateway's 409 is
            # the refusal, and it names these projects when it comes.
            other_claimants = projects_claiming_domain(
                self.manager, custom_domain, exclude_root=root
            )
            if other_claimants:
                UI.warning(
                    f"Custom domain '{custom_domain}' is also set for project(s) "
                    f"{', '.join(sorted(other_claimants))}. Only one tunnel can "
                    "hold it: if one of those is shared, the gateway refuses "
                    "this share. Stop it first with 'ldm share stop <project>'."
                )

        # LDM-#2503: the native client is resolved and version-checked BEFORE
        # anything is written to the project, so a client refused for a
        # custom domain leaves no share_custom_domain behind to be requested
        # again on the next run.
        # LDM-#2008: a dry run must not need what a real run needs. This
        # short-circuit used to sit BELOW the three calls guarded here, so
        # `--dry-run` demanded an installed client and a gateway token --
        # which meant the one path that could have been exercised in CI
        # was the one path that could not.
        bin_path = "lfr-tunnel"
        installed_ver = None
        if provider == "lfr-tunnel" and not dry_run:
            bin_path = self._ensure_binary()
            installed_ver = self._get_installed_version(bin_path)
            self._verify_compatibility([str(bin_path)], installed_ver)
            # LDM-#2503: an older client serves the domain but writes its
            # state under an empty name, so the health check below cannot
            # find a connected tunnel and stops it (v2.26.16-pre.1).
            if custom_domain and not client_supports_custom_domain(installed_ver):
                found = f"v{installed_ver}" if installed_ver else "unknown"
                UI.die(
                    f"Custom domain '{custom_domain}' needs lfr-tunnel "
                    f"v{MIN_CUSTOM_DOMAIN_CLIENT_VERSION} or later "
                    f"(this client: {found}).",
                    details=(
                        "Older clients cannot report the status of a tunnel "
                        "started with -domain, so LDM would stop it as "
                        "unhealthy."
                    ),
                    tip=f"The client upgrades itself. Run:\n    {bin_path} -upgrade",
                    exit_code=3,
                )

        # LDM-#2008: a dry run may not write the project meta. It did, which
        # made `--dry-run` a way to silently pin a project's share domain --
        # and would make the E2E section that exercises this path mutate the
        # project it runs against.
        # LDM-#2569: what the project held before this share, restored if the
        # tunnel does not come up. A refused custom domain stayed in meta and
        # was requested again by the next share of the same project.
        # LDM-#2543: a sidecar share of a custom domain too, so a refused
        # domain is not requested again by the next `ldm run`.
        restores_meta = provider == "lfr-tunnel" or (
            provider == "lfr-tunnel-docker" and bool(custom_domain)
        )
        meta_before_share = (
            dict(project_meta) if root and restores_meta and not dry_run else None
        )
        if root and share_domain and not dry_run:
            project_meta["share_domain"] = share_domain
            # LDM-#2503: the custom domain is recorded under its own key, which
            # is what marks it as this project's own request on later runs.
            # Anything else clears it -- `--domain default` included.
            if custom_domain:
                project_meta[CUSTOM_DOMAIN_META_KEY] = custom_domain
            else:
                project_meta.pop(CUSTOM_DOMAIN_META_KEY, None)
            if provider == "lfr-tunnel":
                self.manager.write_meta(root, project_meta)

        if provider == "lfr-tunnel":
            subdomain = self._resolve_subdomain(subdomain, project_id)

            # LDM-#2008: `share start` recorded the domain but not the
            # subdomain, so a later `ldm run --share` on the same project fell
            # back to the project name and came up on a different address.
            # The lfr-tunnel-docker branch below has always persisted both.
            if root and subdomain and not dry_run:
                project_meta["share_subdomain"] = subdomain
                self.manager.write_meta(root, project_meta)

            # LDM-#1569: -ports only when the user (or lcp.json above) named
            # them. Left off, the client auto-discovers -- Docker containers
            # first, then 8080/13000/3000, then the workspace's
            # client-extension ports. The old unconditional `ports or "8080"`
            # suppressed all of that, which is why a direct `lfr-tunnel` run
            # produced three tunnels where LDM produced one. LDM projects
            # routinely expose client-extension ports; those are exactly what
            # a hardcoded 8080 drops.
            #
            # LDM-#2397: but not when we already know the project. Discovery
            # takes any container named or imaged ldm/liferay/dxp on host port
            # 80/443/8080/3000 -- so a project on 8095 is never eligible, while
            # ANOTHER project on 8080 and the global proxy on 80/443 are, and
            # get published under the URL announced for this one. The
            # project's own port is what `ldm run --share` passes too.
            if not ports and root:
                ports = str(project_meta.get("port") or 8080)
                ports_source = f"project '{project_id}'"
            # LDM-#2398: without it the client rewrites Host to
            # 127.0.0.1:<port>, and Liferay -- which honours the forwarded
            # protocol and port but not the host -- redirects sign-in to
            # https://127.0.0.1/. The lfr-tunnel-docker sidecar has set
            # LFT_PRESERVE_HOST=true since #82.
            cmd = [str(bin_path), "-background", "-preserve-host"]
            if ports:
                cmd += ["-ports", str(ports)]
            if subdomain:
                cmd += ["-subdomain", subdomain]
            # LDM-#2503: the custom domain is the WHOLE public hostname. The
            # subdomain is still passed: `-status-json -subdomain` finds the
            # tunnel by it, and `-stop -subdomain` stops it.
            if custom_domain:
                cmd += ["-domain", custom_domain]

            # Pass custom target host if configured. Not for a loopback name:
            # the client already dials 127.0.0.1, which is where LDM publishes
            # the port for `localhost` and for a `*.localhost` name alike, and
            # handing it a `*.localhost` name only adds a lookup that the
            # client's resolver may not answer.
            host_name = project_meta.get("host_name", "localhost")
            target_host = (
                host_name
                if host_name and not is_loopback_host_name(host_name)
                else None
            )
            if target_host:
                cmd += ["-target-host", target_host]

            # LDM-#2008: say where this is going BEFORE going there. The
            # reported failure printed a warning naming a domain the user had
            # not asked for and never printed the address it was about to
            # claim, so the one line that would have shown the subdomain was
            # being honoured -- and the domain was not what they expected --
            # did not exist.
            #
            # Composed rather than resolved: resolve_public_tunnel_url() asks
            # the client for live status, which spawns the binary. That is
            # right after the tunnel is up and wrong before it exists.
            if custom_domain:
                planned_url = f"https://{custom_domain}"
            elif share_domain:
                planned_url = f"https://{subdomain}.{share_domain}"
            else:
                planned_url = self.resolve_public_tunnel_url(subdomain, project_id)
            # LDM-#2552: "Will share at", not "Public URL". The tunnel does not
            # exist yet, and when it then fails this line stays on screen above
            # the error, where "Public URL" read as though sharing had worked.
            UI.info(f"Will share at: {UI.CYAN}{planned_url}{UI.COLOR_OFF}")
            # LDM-#2019: and say where each half came from. Printing only the
            # resolved address answers "what" and leaves "why that one?" to a
            # code read -- which is what the reported confusion cost. The
            # resolution order (flag -> project meta -> ~/.ldmrc -> prompt ->
            # default) is invisible from outside, and two of those sources are
            # written by LDM itself.
            provenance = self._describe_address_sources(subdomain, share_domain)
            if provenance:
                UI.info(f"  {provenance}")
            # LDM-#2397: and say WHAT is being published. The reported run
            # announced the project's URL while the client was looking for
            # 8080; nothing printed the port, so nothing showed the mismatch.
            if ports:
                UI.info(f"  local port {ports} from {ports_source}")
            else:
                UI.info(
                    "  local port: none named and no project found -- "
                    "lfr-tunnel will auto-discover one; pass --ports to choose"
                )

            if dry_run:
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(cmd)}"
                )
                UI.success("Tunnel started in the background.")
                UI.success(
                    f"🌍 Public Tunnel Active: {UI.CYAN}{planned_url}{UI.COLOR_OFF}"
                )
                return

            # Fetched here rather than above so that nothing between this
            # point and the dry-run return needs a token -- and so that the
            # value reaching the environment below is unconditionally a
            # string.
            token = self._get_auth_token()

            env = child_process_environment()
            env["LFT_CLIENT_TOKEN"] = token
            env["LFR_TUNNEL_TOKEN"] = token
            # LDM-#1569: identity (token, subdomain, target host) is the
            # wrapper's business; topology (which gateway, which region,
            # failover) is the client's. LFT_SERVER_URL used to be set from
            # whatever domain resolve_share_config() landed on -- including
            # one remembered in the global config -- which pinned the client
            # and silently disabled both region election and failover.
            pinned_gateway = self._apply_gateway_pin(env)
            if not pinned_gateway:
                self._note_unpinned_gateway(share_domain)

            self._register_tunnel_hooks_once()

            # LDM-#2553: an unreserved name is refused by the gateway with a
            # 403 only after the client has started and failed. Asked first.
            if subdomain and not custom_domain:
                self._refuse_unreserved_subdomain(
                    bin_path, installed_ver, subdomain, env, meta_before_share, root
                )

            try:
                UI.detail("Starting lfr-tunnel in the background...")
                try:
                    res = subprocess.run(
                        cmd,
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                        **native_client_spawn_options(),
                    )
                    if res.returncode == 0:
                        success, err_msg = self._poll_tunnel_health(
                            subdomain,
                            domain=share_domain,
                            ports=ports,
                            target_host=target_host,
                            log_path=self.client_log_path_from_output(
                                res.stdout, res.stderr
                            ),
                            custom_domain=custom_domain,
                            other_claimants=other_claimants,
                        )
                        if success:
                            UI.success("Tunnel started in the background.")
                            public_url = self.resolve_public_tunnel_url(
                                subdomain, project_id
                            )
                            UI.success(
                                f"🌍 Public Tunnel Active: {UI.CYAN}{public_url}{UI.COLOR_OFF}"
                            )
                            self._reconcile_announced_url(
                                planned_url, public_url, share_domain
                            )
                            self._sync_gui_state(
                                "start",
                                project_id,
                                public_url,
                                int(ports) if str(ports).isdigit() else 8080,
                            )
                            if res.stdout:
                                print(res.stdout.strip())
                            # LDM-#1569: the client emits its own warning when it
                            # is started against a pinned gateway (no failover, so
                            # a scheduled gateway stop takes the tunnel down for
                            # the whole window). It goes to stderr, which the
                            # success path dropped -- the one message that
                            # explains a dead tunnel never reached the user.
                            if pinned_gateway and res.stderr:
                                print(res.stderr.strip())
                        else:
                            UI.error(f"Tunnel healthcheck failed: {err_msg}")
                            # Clean up background process
                            try:
                                stop_cmd = [str(bin_path), "-stop"]
                                if subdomain:
                                    stop_cmd += ["-subdomain", subdomain]
                                subprocess.run(
                                    stop_cmd,
                                    capture_output=True,
                                    text=True,
                                    check=False,
                                )
                            except Exception:
                                pass
                            UI.die(
                                "Unable to establish tunnel connection.",
                                # LDM-#2552: say the announced URL is not live.
                                details=f"Nothing was shared: {planned_url} is not live.",
                                tip=self._downstream_offline_hint(
                                    err_msg, project_meta, project_id, ports
                                ),
                                exit_code=3,
                            )
                    else:
                        err_out = (
                            (res.stderr or "") + "\n" + (res.stdout or "")
                        ).lower()

                        # LDM-#1575: the client enforces the gateway's min_version
                        # itself, and fatally. ensure_installed() returns as soon as
                        # ANY version is present, so whichever copy is found first
                        # is never revisited -- pinned by neglect. When the gateway
                        # raises its floor, that copy stops connecting and the user
                        # sees a raw client fatal with nothing saying why.
                        #
                        # The remedy is the same whoever installed it: the client
                        # self-upgrades (-upgrade), which is already the advice
                        # given by _verify_compatibility above. Naming an install
                        # location here would be wrong for anyone who installed it
                        # themselves, and LDM does not manage upgrades either way.
                        #
                        # Matched on several substrings rather than one exact
                        # string: the wording comes from the client's log.Fatalf,
                        # which we do not control and have not observed firing.
                        if is_min_version_failure(res.stderr, res.stdout):
                            tip = f"The client upgrades itself. Run:\n    {bin_path} -upgrade"
                            UI.die(
                                "The lfr-tunnel client is too old for this gateway.",
                                details=(
                                    "The gateway enforces a minimum client version and "
                                    "refused the connection."
                                ),
                                tip=tip,
                                exit_code=3,
                            )

                        # LDM-#2503: with `-background`, a refused custom domain
                        # exits 1 within ~20s carrying the gateway's own line. Say
                        # what it means instead of dumping the log.
                        refusal = (
                            custom_domain_refusal(
                                (res.stderr or "") + "\n" + (res.stdout or ""),
                                custom_domain,
                                other_claimants,
                            )
                            if custom_domain
                            else None
                        )
                        if refusal:
                            UI.die(
                                refusal.message,
                                details=(
                                    f"Gateway said: {refusal.gateway_line}"
                                    if refusal.gateway_line
                                    else None
                                ),
                                tip=refusal.tip,
                                exit_code=3,
                            )

                        if "is already running" in err_out:
                            UI.die(
                                f"Tunnel is already running in the background for this subdomain. "
                                f"Run 'lfr-tunnel -stop -subdomain {subdomain}' to terminate it before trying again."
                            )

                        UI.error(f"Failed to start tunnel (Exit {res.returncode})")
                        if res.stderr:
                            print(res.stderr.strip())
                        _log_file, logs_str = self._read_client_log(
                            subdomain,
                            self.client_log_path_from_output(res.stdout, res.stderr),
                        )
                        if logs_str:
                            UI.error("Tunnel Log Output:")
                            print("-" * 40)
                            print(logs_str)
                            print("-" * 40)
                        # LDM-#1548: the diagnostics above are printed first, then
                        # the run fails. Previously this fell off the end of
                        # cmd_start, so `ldm share start` exited 0 with no tunnel.
                        UI.die("Tunnel failed to start.", exit_code=3)
                except Exception as e:
                    UI.die(f"Process invocation error: {e}")
            except SystemExit:
                # LDM-#2569: every failure above ends in UI.die.
                self._restore_meta_after_failed_share(root, meta_before_share)
                raise

        elif provider == "lfr-tunnel-docker":
            if not root:
                UI.die(
                    "lfr-tunnel-docker sharing requires a project context. Run from a project directory or specify -p <project>."
                )

            # Ensure tunnel auth token is set. LDM-#2008: not under --dry-run,
            # for the same reason as the native branch above -- a dry run that
            # demands a gateway token is not a dry run.
            token = None if dry_run else self._get_auth_token()
            ports = ports or "8080"
            subdomain = self._resolve_subdomain(subdomain, project_id)

            # Set metadata
            project_meta["share"] = "true"
            project_meta["share_provider"] = "lfr-tunnel-docker"
            if subdomain:
                project_meta["share_subdomain"] = subdomain
            if ports:
                project_meta["share_ports"] = str(ports)
            if image:
                project_meta["share_image"] = image
            project_meta["share_inspector"] = "true" if inspector else "false"
            if share_domain:
                project_meta["share_domain"] = share_domain
            base_container = project_meta.get("container_name") or project_id
            project_meta["tunnel_container_name"] = f"{base_container}-lfr-tunnel"

            # Proactive Version Checking for Docker
            docker_image = image or project_meta.get(
                "share_image", LFR_TUNNEL_IMAGE_LATEST
            )
            target_name = project_meta.get("target")
            docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
            installed_ver = sidecar_version or self._get_docker_installed_version(
                docker_image, target_name
            )
            self._verify_compatibility(
                [*docker_prefix, "run", "--rm", docker_image], installed_ver
            )
            # LDM-#2542: recorded with the image it came from, so the compose
            # file written next can give an unpinned `:latest` that reads it
            # LFT_CLIENT_BOOTSTRAP (failover) rather than LFT_CLIENT_SERVER.
            record_probed_image_version(project_meta, docker_image, installed_ver)

            self.manager.write_meta(root, project_meta)

            # Regenerate compose file and boot lfr-tunnel service
            paths = self.manager.setup_paths(root)
            UI.detail("Regenerating stack configuration with lfr-tunnel sidecar...")
            self.manager.runtime.cmd_run(
                project_id=project_meta.get("container_name") or paths["root"].name,
                no_up=True,
                show_summary=False,
                paths=paths,
                project_meta=project_meta,
            )

            from ldm_core.utils import get_compose_cmd

            compose_base = get_compose_cmd()
            if not compose_base:
                UI.die("Docker Compose not found.")

            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(compose_base)} up -d lfr-tunnel"
                )
                UI.success("Tunnel container started in the background.")
                public_url = self.resolve_public_tunnel_url(subdomain, project_id)
                UI.success(
                    f"🌍 Public Tunnel Active: {UI.CYAN}{public_url}{UI.COLOR_OFF}"
                )
                return

            UI.detail("Starting lfr-tunnel container...")
            # LDM-#2505: the token reaches the sidecar from the keyring through
            # this environment; the compose file and .env no longer carry it.
            compose_env = child_process_environment()
            if token:
                compose_env["LFT_CLIENT_TOKEN"] = token
            # LDM-#2600: this call sat for over ten minutes with no container
            # created and nothing reported. Its stdin was inherited, so a hidden
            # compose prompt could wait for ever; and there was no limit.
            try:
                res = subprocess.run(
                    [*compose_base, "up", "-d", "lfr-tunnel"],
                    cwd=str(root),
                    env=compose_env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=SIDECAR_UP_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired as e:
                partial = e.stderr or e.stdout or ""
                if isinstance(partial, bytes):
                    partial = partial.decode(errors="replace")
                self._restore_meta_after_failed_share(root, meta_before_share)
                UI.die(
                    "Starting the tunnel container did not finish within "
                    f"{SIDECAR_UP_TIMEOUT_SECONDS} seconds.",
                    details=(
                        f"'{' '.join(compose_base)} up -d lfr-tunnel' was still "
                        "running, so it was stopped. It pulls "
                        f"{docker_image} first (pull_policy: always), then "
                        "creates the container."
                        + (
                            f"\nLast output:\n{partial.strip()}"
                            if partial.strip()
                            else ""
                        )
                    ),
                    tip=(
                        "Check Docker can pull the image:\n"
                        f"    docker pull {docker_image}\n"
                        "then share again. To see Compose's own output, run in "
                        f"the project folder:\n    {' '.join(compose_base)} up lfr-tunnel"
                    ),
                    exit_code=3,
                )
            if res.returncode == 0:
                container_name = (
                    project_meta.get("tunnel_container_name")
                    or f"{base_container}-lfr-tunnel"
                )
                success, err_msg = self._poll_tunnel_health(
                    subdomain,
                    container_name=container_name,
                    domain=share_domain,
                    target_name=target_name,
                    custom_domain=custom_domain,
                    other_claimants=other_claimants,
                )
                if success:
                    UI.success("Tunnel container started in the background.")
                    # LDM-#2570: the sidecar elects its region at start
                    # (LDM-#2536), so only it knows the host it registered.
                    # The static fallback below names the bootstrap host.
                    sidecar_urls = self._sidecar_public_urls(
                        container_name, subdomain, target_name
                    )
                    public_url = (
                        sidecar_urls[0]
                        if sidecar_urls
                        else self.resolve_public_tunnel_url(subdomain, project_id)
                    )
                    UI.success(
                        f"🌍 Public Tunnel Active: {UI.CYAN}{public_url}{UI.COLOR_OFF}"
                    )
                    self._sync_gui_state(
                        "start",
                        project_id,
                        public_url,
                        int(ports) if str(ports).isdigit() else 8080,
                    )
                else:
                    UI.error(f"Tunnel container healthcheck failed: {err_msg}")
                    # Remove container so we don't leave it running in unhealthy state
                    try:
                        subprocess.run(
                            [*compose_base, "rm", "-fs", "lfr-tunnel"],
                            cwd=str(root),
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                    except Exception:
                        pass
                    self._restore_meta_after_failed_share(root, meta_before_share)
                    UI.die("Unable to establish tunnel connection.", exit_code=3)
            else:
                UI.error(f"Failed to start tunnel container (Exit {res.returncode})")
                if res.stderr:
                    print(res.stderr.strip())
                # LDM-#1548: project_meta["share"] was written before the boot,
                # so exiting 0 here left the meta claiming a tunnel that does
                # not exist.
                self._restore_meta_after_failed_share(root, meta_before_share)
                UI.die("Tunnel container failed to start.", exit_code=3)

        elif provider == "ngrok":
            if not root:
                UI.die(
                    "Ngrok sharing requires a project context. Run from a project directory or specify -p <project>."
                )

            # Ensure ngrok auth token is set
            auth_token = self.manager.config.get_ngrok_auth_token()
            if not auth_token:
                UI.detail("An ngrok Auth Token is required to use the expose feature.")
                UI.detail(
                    "You can find yours at: https://dashboard.ngrok.com/get-started/your-authtoken"
                )
                if not self.manager.non_interactive:
                    auth_token = UI.ask("Enter your ngrok Auth Token")
                if auth_token:
                    self.manager.config.set_ngrok_auth_token(auth_token)
                    UI.success("Saved ngrok token to global configuration.")
                else:
                    UI.die("No token provided. Ngrok cannot be configured.")

            # Set metadata
            project_meta["share"] = "true"
            project_meta["share_provider"] = "ngrok"
            project_meta["expose"] = "true"
            if subdomain:
                project_meta["share_subdomain"] = subdomain

            self.manager.write_meta(root, project_meta)

            # Regenerate compose file and boot ngrok service
            paths = self.manager.setup_paths(root)
            UI.detail("Regenerating stack configuration with ngrok sidecar...")
            self.manager.runtime.cmd_run(
                project_id=project_meta.get("container_name") or paths["root"].name,
                no_up=True,
                show_summary=False,
                paths=paths,
                project_meta=project_meta,
            )

            from ldm_core.utils import get_compose_cmd

            compose_base = get_compose_cmd()
            if not compose_base:
                UI.die("Docker Compose not found.")

            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(compose_base)} up -d ngrok"
                )
                UI.success("Ngrok container started.")
                return

            UI.detail("Starting ngrok sidecar container...")
            res = subprocess.run(
                [*compose_base, "up", "-d", "ngrok"],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                UI.success("Ngrok container started.")
                self.manager.runtime._print_ngrok_url(
                    project_meta.get("container_name") or project_id
                )
            else:
                UI.error(f"Failed to start ngrok container (Exit {res.returncode})")
                if res.stderr:
                    print(res.stderr.strip())
                # LDM-#1548: as above -- the meta already says share=true.
                UI.die("Ngrok container failed to start.", exit_code=3)

    def _get_tunnel_api_state(self, port=4040):
        """Queries lfr-tunnel embedded client API at http://127.0.0.1:4040/api/info and /api/state."""
        results = {}
        for endpoint in ("info", "state"):
            url = f"http://127.0.0.1:{port}/api/{endpoint}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "LDM-Client"})
                with urllib.request.urlopen(req, timeout=2) as resp:  # nosec B310
                    if resp.status == 200:
                        data = resp.read().decode("utf-8")
                        results[endpoint] = json.loads(data)
            except Exception:
                pass
        return results

    def cmd_status(self, project_id=None):  # noqa: C901, PLR0912, PLR0915
        """Queries the status of the active sharing tunnel."""
        root = self.manager.detect_project_path(project_id)
        project_meta = self.manager.read_meta(root) if root else {}
        provider = project_meta.get("share_provider")

        # First attempt real-time query of lfr-tunnel embedded client API
        api_data = self._get_tunnel_api_state(4040)
        if (api_data.get("info") or api_data.get("state")) and (
            self._live_tunnel_is_another_projects(api_data, project_meta, root)
        ):
            # LDM-#2568: :4040 belongs to whichever tunnel bound it first. A
            # refused share's own client had exited, and this reported the
            # OTHER project's tunnel as this one's. The per-project lookup
            # below asks the client by subdomain instead.
            api_data = {}
        if api_data.get("info") or api_data.get("state"):
            info = api_data.get("info", {})
            state = api_data.get("state", {})

            # LDM-#2019: track WHICH of these answered. `share status` is
            # where someone looks when they are already puzzled by an
            # address, so reporting one without its origin is the same gap
            # `share start` had.
            subdomain_source = "the live tunnel"
            from ldm_core.handlers.share_status_json import live_tunnel_subdomain

            subdomain = live_tunnel_subdomain(api_data)
            if not subdomain:
                subdomain = project_meta.get("share_subdomain")
                subdomain_source = "this project's meta"
            if not subdomain:
                subdomain = project_id or (root.name if root else "tunnel")
                subdomain_source = "the project name"
            status = info.get("status") or (
                "healthy" if state.get("connected") else "disconnected"
            )
            conn_state = state.get("connection_state") or (
                info.get("connection") or {}
            ).get("state", "disconnected")
            public_urls = state.get("public_urls") or info.get("public_urls") or []
            if not public_urls and state.get("public_url"):
                public_urls = [state["public_url"]]

            UI.heading("Liferay Tunnel Status")
            UI.raw(f"  ● {UI.WHITE}Subdomain: {UI.CYAN}{subdomain}{UI.COLOR_OFF}")
            sources = self.describe_status_sources(
                project_meta, subdomain, subdomain_source
            )
            if sources:
                UI.raw(f"  ● {UI.WHITE}Address from: {UI.COLOR_OFF}{sources}")
            status_color = (
                UI.GREEN if status == "healthy" or state.get("connected") else UI.RED
            )
            UI.raw(f"  ● {UI.WHITE}Status: {status_color}{status}{UI.COLOR_OFF}")
            UI.raw(
                f"  ● {UI.WHITE}Connection State: {UI.WHITE if conn_state in ('connected', 'active') else UI.RED}{conn_state}{UI.COLOR_OFF}"
            )
            if public_urls:
                UI.raw(f"  ● {UI.WHITE}Public URLs:{UI.COLOR_OFF}")
                for url in public_urls:
                    UI.raw(f"    - {UI.GREEN}{url}{UI.COLOR_OFF}")
            UI.raw(
                f"  ● {UI.WHITE}Inspector Dashboard: {UI.CYAN}http://127.0.0.1:4040{UI.COLOR_OFF}"
            )
            UI.raw("")
            return

        if (
            provider == "ngrok"
            or str(project_meta.get("expose", "false")).lower() == "true"
        ):
            container_name = project_meta.get("container_name") or (
                root.name if root else None
            )
            if container_name:
                self.manager.runtime._print_ngrok_url(container_name)
            else:
                UI.error("No active ngrok container context found.")
        elif provider == "lfr-tunnel-docker":
            if not root:
                UI.die("lfr-tunnel-docker status requires a project context.")
            from ldm_core.utils import get_compose_cmd

            compose_base = get_compose_cmd()
            if not compose_base:
                UI.die("Docker Compose not found.")

            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(compose_base)} ps lfr-tunnel --format {{{{.Status}}}}"
                )
                UI.detail("lfr-tunnel container is running: Up 1 second")
                return

            res = subprocess.run(
                [*compose_base, "ps", "lfr-tunnel", "--format", "{{.Status}}"],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            status_output = res.stdout.strip()
            if status_output:
                UI.detail(f"lfr-tunnel container is running: {status_output}")

                # Query status-json inside the container
                subdomain = (
                    project_meta.get("share_subdomain") or project_id or root.name
                )
                container_name = (
                    project_meta.get("tunnel_container_name")
                    or f"{root.name}-lfr-tunnel"
                )
                target_name = project_meta.get("target")
                docker_prefix = DockerService.get_docker_cmd_prefix(target_name)
                json_cmd = [
                    *docker_prefix,
                    "exec",
                    container_name,
                    "./lfr-tunnel",
                    "-status-json",
                    "-subdomain",
                    subdomain,
                ]
                try:
                    json_res = subprocess.run(
                        json_cmd, capture_output=True, text=True, check=False
                    )
                    json_out = (json_res.stdout or "").strip()
                    if json_out and json_out.startswith("{") and json_out.endswith("}"):
                        data = json.loads(json_out)
                        data.get("running", False)
                        status = data.get("status", "unknown")
                        conn_state = data.get("connection_state", "disconnected")
                        public_urls = data.get("public_urls", [])

                        UI.heading("Liferay Tunnel Container Status")
                        status_color = UI.GREEN if status == "healthy" else UI.RED
                        UI.raw(
                            f"  ● {UI.WHITE}Container Name: {UI.CYAN}{container_name}{UI.COLOR_OFF}"
                        )
                        UI.raw(
                            f"  ● {UI.WHITE}Status: {status_color}{status}{UI.COLOR_OFF}"
                        )
                        UI.raw(
                            f"  ● {UI.WHITE}Connection State: {UI.WHITE if conn_state == 'connected' else UI.RED}{conn_state}{UI.COLOR_OFF}"
                        )
                        if public_urls:
                            UI.raw(f"  ● {UI.WHITE}Public URLs:{UI.COLOR_OFF}")
                            for url in public_urls:
                                UI.raw(f"    - {UI.GREEN}{url}{UI.COLOR_OFF}")
                        UI.raw("")
                        return
                except Exception:
                    pass

                # Fallback to logs if status-json fails
                logs = subprocess.run(
                    [*compose_base, "logs", "--tail", "10", "lfr-tunnel"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if logs.stdout:
                    print(logs.stdout.strip())
            else:
                UI.error("lfr-tunnel container is not running.")
        else:
            # Default to lfr-tunnel
            bin_path = self._ensure_binary()
            subdomain = (
                project_meta.get("share_subdomain")
                or project_id
                or (root.name if root else None)
            )

            if subdomain:
                cmd = [str(bin_path), "-status-json", "-subdomain", subdomain]
                if getattr(self.manager, "dry_run", False):
                    UI.detail(
                        f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(cmd)}"
                    )
                    print("Tunnel Status: Active")
                    return
                try:
                    res = subprocess.run(
                        cmd, capture_output=True, text=True, check=False
                    )
                    output = (res.stdout or "").strip()
                    if output and output.startswith("{") and output.endswith("}"):
                        data = json.loads(output)
                        data.get("running", False)
                        status = data.get("status", "unknown")
                        conn_state = data.get("connection_state", "disconnected")
                        public_urls = data.get("public_urls", [])
                        inspector_port = data.get("inspector_port", 4040)

                        UI.heading("Liferay Tunnel Status")
                        UI.raw(
                            f"  ● {UI.WHITE}Subdomain: {UI.CYAN}{subdomain}{UI.COLOR_OFF}"
                        )
                        status_color = UI.GREEN if status == "healthy" else UI.RED
                        UI.raw(
                            f"  ● {UI.WHITE}Status: {status_color}{status}{UI.COLOR_OFF}"
                        )
                        UI.raw(
                            f"  ● {UI.WHITE}Connection State: {UI.WHITE if conn_state == 'connected' else UI.RED}{conn_state}{UI.COLOR_OFF}"
                        )
                        if public_urls:
                            UI.raw(f"  ● {UI.WHITE}Public URLs:{UI.COLOR_OFF}")
                            for url in public_urls:
                                UI.raw(f"    - {UI.GREEN}{url}{UI.COLOR_OFF}")
                        UI.raw(
                            f"  ● {UI.WHITE}Inspector Dashboard: {UI.CYAN}http://localhost:{inspector_port}{UI.COLOR_OFF}"
                        )
                        UI.raw("")
                        return
                except Exception:
                    pass

            # Fallback to legacy status check
            cmd = [str(bin_path), "-status"]
            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(cmd)}"
                )
                print("Tunnel Status: Active")
                return
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if res.stdout:
                    print(res.stdout.strip())
                if res.stderr and res.returncode != 0:
                    print(res.stderr.strip())
            except Exception as e:
                UI.die(f"Process invocation error: {e}")

    def _refuse_unreserved_subdomain(
        self, bin_path, installed_ver, subdomain, env, meta_before_share, root
    ):
        """Refuse a subdomain the gateway says must be reserved first (LDM-#2553).

        `lfr-tunnel check-subdomain` exits 3 when the name is free but this
        user cannot connect with it yet: it must be reserved in the portal, or
        the reservation quota is full. Only exit 3 refuses. Exit 1 (taken)
        can be this project's own running tunnel, and 2 is an unknown answer,
        so both leave the start to report what happens, as before. Clients
        older than v1.52.13 exit 0 for that case, so they are not asked.
        """
        if not installed_ver or version_to_tuple(installed_ver) < version_to_tuple(
            MIN_CHECK_SUBDOMAIN_CLIENT_VERSION
        ):
            return
        try:
            res = subprocess.run(
                [str(bin_path), "check-subdomain", subdomain],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except Exception as e:
            UI.debug(f"check-subdomain did not run: {e}")
            return
        if res.returncode != CHECK_SUBDOMAIN_NOT_YET_USABLE:
            return
        self._restore_meta_after_failed_share(root, meta_before_share)
        UI.die(
            f"Subdomain '{subdomain}' must be reserved before you can share on it.",
            details=(res.stdout or res.stderr or "").strip() or None,
            tip=(
                f"Reserve '{subdomain}' in the tunnel portal "
                f"({self._tunnel_portal_urls_text()}), or share on one you "
                "have reserved:\n    ldm share start --subdomain <name>"
            ),
            exit_code=3,
        )

    def _tunnel_container_exists(self, project_meta, project_id):
        """True or False when Docker can say whether the sidecar exists, else None."""
        base = project_meta.get("container_name") or project_id
        name = project_meta.get("tunnel_container_name") or f"{base}-lfr-tunnel"
        try:
            prefix = DockerService.get_docker_cmd_prefix(project_meta.get("target"))
            res = subprocess.run(
                [*prefix, "container", "inspect", "-f", "{{.Id}}", name],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception:
            return None
        if res.returncode == 0:
            return True
        if "no such" in (res.stderr or "").lower():
            return False
        return None

    def cmd_stop(self, project_id=None):  # noqa: C901, PLR0912, PLR0915
        """Terminates the active sharing tunnel."""
        root = self.manager.detect_project_path(project_id)
        project_meta = self.manager.read_meta(root) if root else {}
        provider = project_meta.get("share_provider")

        if (
            provider == "ngrok"
            or str(project_meta.get("expose", "false")).lower() == "true"
        ):
            if not root:
                UI.die(
                    "Project context not found. Specify -p <project> to stop sharing."
                )

            # Disable expose in metadata
            project_meta["share"] = "false"
            project_meta["expose"] = "false"
            self.manager.write_meta(root, project_meta)

            from ldm_core.utils import get_compose_cmd

            compose_base = get_compose_cmd()
            if not compose_base:
                UI.die("Docker Compose not found.")

            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(compose_base)} rm -fs ngrok"
                )
                UI.success("Ngrok sharing stopped.")
                return

            UI.detail("Stopping ngrok sidecar container...")
            res = subprocess.run(
                [*compose_base, "rm", "-fs", "ngrok"],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                UI.success("Ngrok sharing stopped.")
            else:
                UI.error(f"Failed to stop ngrok container (Exit {res.returncode})")
                if res.stderr:
                    print(res.stderr.strip())
                # LDM-#1548: share=false is already persisted, so a silent
                # success here leaves the project still publicly exposed while
                # the meta says it is not.
                UI.die("Ngrok container failed to stop.", exit_code=3)
        elif provider == "lfr-tunnel-docker":
            if not root:
                UI.die(
                    "Project context not found. Specify -p <project> to stop sharing."
                )

            # Disable sharing in metadata
            project_meta["share"] = "false"
            self.manager.write_meta(root, project_meta)

            from ldm_core.utils import get_compose_cmd

            compose_base = get_compose_cmd()
            if not compose_base:
                UI.die("Docker Compose not found.")

            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(compose_base)} rm -fs lfr-tunnel"
                )
                UI.success("Tunnel container stopped and removed.")
                return

            # LDM-#2600: said "stopped and removed" whether or not a tunnel
            # container existed, which hid a share that never started.
            existed = self._tunnel_container_exists(project_meta, project_id)
            UI.detail("Stopping lfr-tunnel container...")
            res = subprocess.run(
                [*compose_base, "rm", "-fs", "lfr-tunnel"],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                if existed is False:
                    UI.info(
                        "No tunnel container was running. Sharing is now off "
                        "for this project."
                    )
                else:
                    UI.success("Tunnel container stopped and removed.")
                self._sync_gui_state("stop", project_id)
            else:
                UI.error(f"Failed to stop tunnel container (Exit {res.returncode})")
                if res.stderr:
                    print(res.stderr.strip())
                # LDM-#1548: as above -- the tunnel may still be live.
                UI.die("Tunnel container failed to stop.", exit_code=3)
        else:
            # Default to lfr-tunnel
            bin_path = self._ensure_binary()
            subdomain = (
                project_meta.get("share_subdomain")
                or project_id
                or (root.name if root else None)
            )
            cmd = [str(bin_path), "-stop"]
            if subdomain:
                cmd += ["-subdomain", subdomain]
            if getattr(self.manager, "dry_run", False):
                UI.detail(
                    f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(cmd)}"
                )
                UI.success("Tunnel stopped.")
                return
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if res.returncode == 0:
                    UI.success("Tunnel stopped.")
                    self._sync_gui_state("stop", project_id)
                if res.stdout:
                    print(res.stdout.strip())
                if res.stderr and res.returncode != 0:
                    print(res.stderr.strip())
            except Exception as e:
                UI.die(f"Process invocation error: {e}")

    def _sync_gui_state(
        self,
        action: str,
        project_id: str,
        public_url: str | None = None,
        target_port: int = 8080,
    ):
        """Synchronizes tunnel state with the standalone Liferay Tunnel GUI Tray App."""
        import json
        import urllib.error
        import urllib.parse
        import urllib.request

        if getattr(self.manager, "dry_run", False):
            return

        try:
            if action == "start":
                req = urllib.request.Request(
                    "http://127.0.0.1:4141/api/tunnels/sync",
                    data=json.dumps(
                        {
                            "source": "ldm",
                            "project": project_id,
                            "status": "active",
                            "target_port": target_port,
                            "public_url": public_url,
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
            elif action == "stop":
                safe_project = urllib.parse.quote(project_id or "")
                req = urllib.request.Request(
                    f"http://127.0.0.1:4141/api/tunnels/sync?project={safe_project}",
                    method="DELETE",
                )
            else:
                return

            with urllib.request.urlopen(req, timeout=1.0):  # nosec B310
                pass
        except Exception:
            # Silently ignore if the GUI app is not running
            pass

    @staticmethod
    def client_log_path_from_output(*streams):
        """The log path a `-background` start announced, or None (LDM-#2502).

        The client prints `[Client] Logs: <path>` once it has forked. Reading
        that line means LDM follows the client if the log moves again, rather
        than hardcoding where it lives today. Tolerates the line arriving
        through slog's text handler, which quotes the message and escapes its
        trailing newline.
        """
        for stream in streams:
            for line in (stream or "").splitlines():
                match = re.search(r"\[Client\] Logs:\s*(.+)", line)
                if not match:
                    continue
                path = match.group(1).strip().strip('"').strip()
                if path.endswith("\\n"):
                    path = path[:-2].rstrip()
                if path:
                    return Path(path)
        return None

    def resolve_client_log_path(self, subdomain, announced=None):
        """The native client's background log for `subdomain`, or None.

        LDM-#2502: current clients write `~/.lfr-tunnel/logs/client-<sub>.log`
        (lfr-tunnel `ClientLogPath`); the old `~/.lfr-tunnel/client-<sub>.log`
        is never written again, so reading it showed a log from weeks earlier
        or nothing. Order mirrors the client's own `ResolveClientLogPath` --
        current first, legacy only as a fallback -- with the path the client
        announced ahead of both.
        """
        base = get_actual_home() / ".lfr-tunnel"
        candidates = [
            Path(announced) if announced else None,
            base / "logs" / f"client-{subdomain}.log",
            base / f"client-{subdomain}.log",
        ]
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def _read_client_log(self, subdomain, announced=None):
        """`(path, text)` of the client log, announcing which file and how old.

        LDM-#2502: naming the file and its modification time is what stops a
        stale log passing as the current one.
        """
        log_file = self.resolve_client_log_path(subdomain, announced)
        if log_file is None:
            return None, ""
        try:
            logs_str = log_file.read_text(encoding="utf-8").strip()
        except Exception:
            return log_file, ""
        try:
            from datetime import datetime

            mtime = datetime.fromtimestamp(log_file.stat().st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        except Exception:
            mtime = "unknown"
        UI.info(f"Tunnel log: {log_file} (last modified {mtime})")
        return log_file, logs_str

    def _diagnose_dns_failure(self, logs_str, domain):
        """LDM-#1038: recognizes a DNS resolution failure against the tunnel
        gateway host and, if the domain isn't one of the known base domains,
        points at the Liferay Tunnel portal instead of leaving the user with
        a generic timeout/raw-log message that reads like the gateway itself
        is down."""
        dns_failure_markers = (
            "no such host",
            "lookup ",
            "could not resolve",
            "name or service not known",
            "server misbehaving",
            "dial tcp: lookup",
        )
        if not any(marker in logs_str.lower() for marker in dns_failure_markers):
            return None

        host = f"tunnel.{domain}" if domain else "the tunnel gateway"
        if domain and domain not in self.get_known_tunnel_base_domains():
            return (
                f"DNS Resolution Failed: Could not resolve '{host}'. "
                f"'{domain}' looks like a custom vanity domain -- it must be "
                "registered and approved in the Liferay Tunnel portal "
                f"({self._tunnel_portal_urls_text()}) before it "
                "will resolve."
            )
        return (
            f"DNS Resolution Failed: Could not resolve '{host}'. "
            "Please check your network/DNS connectivity."
        )

    def _poll_tunnel_health(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0915
        self,
        subdomain,
        container_name=None,
        timeout=10,
        domain=None,
        target_name=None,
        ports=None,
        target_host=None,
        log_path=None,
        custom_domain=None,
        other_claimants=None,
    ):
        """Polls the lfr-tunnel status to verify connection health using -status-json.

        `log_path` is the log the client announced on start (LDM-#2502); the
        standard locations are tried after it.

        `custom_domain` is the domain a native start requested with `-domain`
        (LDM-#2503); a refusal of it found in the log is reported as such
        rather than as a subdomain conflict. `other_claimants` names projects
        that store the same custom domain, for that message.

        `ports` and `target_host` are what a native start asked for. When given,
        a tunnel the client calls unhealthy only because of its destination is
        judged by the port LDM named instead -- see `_destination_is_the_only_fault`.
        """
        import time

        import requests

        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        start_time = time.time()
        UI.detail("Verifying tunnel connectivity and subdomain lease...")
        while time.time() - start_time < timeout:
            try:
                if container_name:
                    # Query inside the container using docker exec and status-json
                    cmd = [
                        *docker_prefix,
                        "exec",
                        container_name,
                        "./lfr-tunnel",
                        "-status-json",
                        "-subdomain",
                        subdomain,
                    ]
                else:
                    # Query native localhost status-json
                    bin_path = self._ensure_binary()
                    cmd = [
                        str(bin_path),
                        "-status-json",
                        "-subdomain",
                        subdomain,
                    ]

                res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                output = (res.stdout or "").strip()
                (res.stderr or "").strip()
                is_legacy = not (
                    output and output.startswith("{") and output.endswith("}")
                )

                if not is_legacy:
                    data = json.loads(output)
                    if (
                        data.get("running") is True
                        and data.get("status") == "healthy"
                        and data.get("connection_state") == "connected"
                    ):
                        return True, None
                    if (
                        ports
                        and data.get("running") is True
                        and data.get("connection_state") == "connected"
                        and self._destination_is_the_only_fault(
                            data.get("inspector_port") or 4040, ports, target_host
                        )
                    ):
                        return True, None
                # Fallback to legacy checks ONLY if legacy binary was explicitly detected
                elif is_legacy:
                    if container_name:
                        cmd_legacy = [
                            *docker_prefix,
                            "exec",
                            container_name,
                            "wget",
                            "-qO-",
                            "http://127.0.0.1:4040/api/healthz",
                        ]
                        sub_res = subprocess.run(
                            cmd_legacy, capture_output=True, text=True, check=False
                        )
                        output_legacy = (sub_res.stdout or "") + (sub_res.stderr or "")
                        if "healthy" in output_legacy:
                            return True, None
                        if "404" in output_legacy:
                            UI.warning(
                                "Legacy tunnel version detected. Skipping active health verification."
                            )
                            return True, None
                    else:
                        req_res = requests.get(
                            "http://localhost:4040/api/healthz", timeout=2
                        )
                        if req_res.status_code == 200:
                            data = req_res.json()
                            if data.get("status") == "healthy":
                                return True, None
                        elif req_res.status_code == 404:
                            UI.warning(
                                "Legacy tunnel version detected. Skipping active health verification."
                            )
                            return True, None
            except Exception:
                # Ignore connection errors during initial boot phase
                pass
            time.sleep(0.5)

        # Diagnosis fallback
        error_reason = "Tunnel connection timeout."
        try:
            if container_name:
                inspect_cmd = [
                    *docker_prefix,
                    "inspect",
                    "-f",
                    "{{.State.Running}}",
                    container_name,
                ]
                inspect_res = subprocess.run(
                    inspect_cmd, capture_output=True, text=True, check=False
                )
                is_running = (
                    inspect_res.returncode == 0 and "true" in inspect_res.stdout.lower()
                )

                info_parsed = False
                if is_running:
                    cmd = [
                        *docker_prefix,
                        "exec",
                        container_name,
                        "wget",
                        "-qO-",
                        "http://127.0.0.1:4040/api/info",
                    ]
                    sub_res = subprocess.run(
                        cmd, capture_output=True, text=True, check=False
                    )
                    if sub_res.returncode == 0:
                        try:
                            info = json.loads(sub_res.stdout)
                            # The inspector inside the container can only be
                            # this tunnel's, so its word is enough.
                            if self._info_reports_healthy_tunnel(info):
                                self._warn_status_lookup_missed(subdomain)
                                return True, None
                            error_reason = self._diagnose_tunnel_info(
                                info, subdomain, requested_ports=ports
                            )
                            info_parsed = True
                        except Exception:
                            pass

                if not info_parsed:
                    log_cmd = [*docker_prefix, "logs", "--tail", "20", container_name]
                    log_res = subprocess.run(
                        log_cmd, capture_output=True, text=True, check=False
                    )
                    logs_str = (log_res.stdout or "") + (log_res.stderr or "")
                    dns_reason = self._diagnose_dns_failure(logs_str, domain)
                    # LDM-#2543: the sidecar's refusal of a custom domain is a
                    # container exit, so it is read from the container's log
                    # with the same classifier the native start uses. Before
                    # the subdomain-conflict branch, which "already taken"
                    # would otherwise match and blame the wrong name.
                    refusal = (
                        custom_domain_refusal(logs_str, custom_domain, other_claimants)
                        if custom_domain
                        else None
                    )

                    if dns_reason:
                        error_reason = dns_reason
                    elif refusal:
                        error_reason = refusal.as_reason()
                    elif "unauthorized" in logs_str.lower() or "401" in logs_str:
                        error_reason = self._auth_failure_reason()
                    elif (
                        "conflict" in logs_str.lower()
                        or "already taken" in logs_str.lower()
                    ):
                        error_reason = f"Subdomain Conflict: Subdomain '{subdomain}' is already taken by another active tunnel."
                    elif (
                        "failed to register" in logs_str.lower()
                        or "gateway error" in logs_str.lower()
                        or "reservation" in logs_str.lower()
                        or "limit" in logs_str.lower()
                    ):
                        lines = logs_str.splitlines()
                        relevant_lines = []
                        for line in lines:
                            if any(
                                k in line.lower()
                                for k in [
                                    "error",
                                    "client",
                                    "register",
                                    "limit",
                                    "portal",
                                    "👉",
                                    "http",
                                ]
                            ):
                                relevant_lines.append(line.strip())
                        if relevant_lines:
                            error_reason = "Gateway Registration Failed:\n" + "\n".join(
                                relevant_lines
                            )
                        else:
                            error_reason = (
                                f"Gateway Registration Failed:\n{logs_str.strip()}"
                            )
                    elif logs_str.strip():
                        if is_running:
                            error_reason = f"Tunnel connection timeout. Container is running but not responsive. Last logs:\n{logs_str.strip()}"
                        else:
                            error_reason = f"Container terminated unexpectedly. Last logs:\n{logs_str.strip()}"
                    elif is_running:
                        error_reason = "Tunnel connection timeout. Container is running but logs are empty."
                    else:
                        error_reason = (
                            "Container terminated unexpectedly (no logs available)."
                        )
            else:
                # Query inspector_port first using status-json for native tunnel diagnostics fallback
                inspector_port = 4040
                info_parsed = False
                try:
                    bin_path = self._ensure_binary()
                    status_cmd = [
                        str(bin_path),
                        "-status-json",
                        "-subdomain",
                        subdomain,
                    ]
                    status_res = subprocess.run(
                        status_cmd, capture_output=True, text=True, check=False
                    )
                    status_out = (status_res.stdout or "").strip()
                    if (
                        status_out
                        and status_out.startswith("{")
                        and status_out.endswith("}")
                    ):
                        status_data = json.loads(status_out)
                        inspector_port = status_data.get("inspector_port", 4040)
                except Exception:
                    pass

                try:
                    req_res = requests.get(
                        f"http://localhost:{inspector_port}/api/info", timeout=2
                    )
                    if req_res.status_code == 200:
                        info = req_res.json()
                        # LDM-#2503: a healthy, connected tunnel is not a
                        # failure because the status lookup missed it -- that
                        # verdict stopped working tunnels in v2.26.16-pre.1.
                        # The default inspector port can belong to another
                        # tunnel, so it must name this subdomain.
                        if self._info_reports_healthy_tunnel(info, subdomain):
                            self._warn_status_lookup_missed(subdomain)
                            return True, None
                        error_reason = self._diagnose_tunnel_info(
                            info, subdomain, requested_ports=ports
                        )
                        info_parsed = True
                except Exception:
                    pass

                if not info_parsed:
                    log_file = self.resolve_client_log_path(subdomain, log_path)
                    if log_file is not None:
                        try:
                            _log_file, logs_str = self._read_client_log(
                                subdomain, log_path
                            )
                            if logs_str:
                                dns_reason = self._diagnose_dns_failure(
                                    logs_str, domain
                                )
                                # LDM-#2503: "Domain is already taken" would
                                # otherwise match the subdomain-conflict branch
                                # below and blame the wrong name.
                                refusal = (
                                    custom_domain_refusal(
                                        logs_str, custom_domain, other_claimants
                                    )
                                    if custom_domain
                                    else None
                                )
                                if dns_reason:
                                    error_reason = dns_reason
                                elif refusal:
                                    error_reason = refusal.as_reason()
                                elif (
                                    "unauthorized" in logs_str.lower()
                                    or "401" in logs_str
                                ):
                                    error_reason = self._auth_failure_reason()
                                elif (
                                    "conflict" in logs_str.lower()
                                    or "already taken" in logs_str.lower()
                                ):
                                    error_reason = f"Subdomain Conflict: Subdomain '{subdomain}' is already taken by another active tunnel."
                                elif (
                                    "failed to register" in logs_str.lower()
                                    or "gateway error" in logs_str.lower()
                                    or "reservation" in logs_str.lower()
                                    or "limit" in logs_str.lower()
                                ):
                                    lines = logs_str.splitlines()
                                    relevant_lines = []
                                    for line in lines:
                                        if any(
                                            k in line.lower()
                                            for k in [
                                                "error",
                                                "client",
                                                "register",
                                                "limit",
                                                "portal",
                                                "👉",
                                                "http",
                                            ]
                                        ):
                                            relevant_lines.append(line.strip())
                                    if relevant_lines:
                                        error_reason = (
                                            "Gateway Registration Failed:\n"
                                            + "\n".join(relevant_lines)
                                        )
                                    else:
                                        error_reason = (
                                            f"Gateway Registration Failed:\n{logs_str}"
                                        )
                                else:
                                    error_reason = f"Tunnel connection timeout. Last logs:\n{logs_str}"
                        except Exception as le:
                            error_reason = f"Tunnel connection timeout. (Unable to read logs: {le})"
        except Exception:
            pass

        return False, error_reason

    def _destination_is_the_only_fault(  # noqa: PLR0911
        self, inspector_port, ports, target_host
    ):
        """True when the tunnel is up and only its destination check failed,
        and the port LDM asked for is in fact answering.

        Two client behaviours make "unhealthy" the wrong verdict here:

        - Every released client before lfr-tunnel #2484 dials 8080 for its
          health whatever `-ports` said (`engine.DestPort` is never set from
          it). So `ldm share start --ports 8095` on a project with nothing on
          8080 never became healthy, and LDM stopped a working tunnel after
          10s, blaming "Local target port 8080" -- the reported failure.
        - The strict client dials EVERY published port, so a client extension
          still starting on a secondary port fails the whole share.

        The gateway side must still be sound -- authenticated and leased, no
        conflict -- which only `/api/info` reports. Then the new client's
        per-port report decides on the primary port (first in `-ports`); for an
        old client, which has no per-port report, LDM dials that port itself.
        """
        import socket

        import requests

        try:
            info = requests.get(
                f"http://127.0.0.1:{inspector_port}/api/info", timeout=2
            ).json()
        except Exception:
            return False
        auth = info.get("auth") or {}
        lease = info.get("subdomain") or {}
        if not auth.get("valid", False) or not lease.get("leased", False):
            return False
        if lease.get("conflict", False):
            return False

        try:
            primary = int(str(ports).split(",")[0].strip())
        except ValueError:
            return False

        dest = info.get("destination") or {}
        per_port = dest.get("ports")
        if isinstance(per_port, list):
            states: dict[int, bool] = {
                int(p["port"]): bool(p.get("responsive"))
                for p in per_port
                if isinstance(p, dict) and str(p.get("port", "")).isdigit()
            }
            if not states.get(primary, False):
                return False
            down = sorted(p for p, up in states.items() if not up)
            if down:
                UI.warning(
                    f"Not answering yet: local port(s) {', '.join(map(str, down))}. "
                    f"The tunnel is up and port {primary} is serving; the others "
                    "will work once their services start."
                )
            return True

        try:
            with socket.create_connection((target_host or "127.0.0.1", primary), 1):
                return True
        except OSError:
            return False

    def _diagnose_tunnel_info(self, info, subdomain, requested_ports=None):
        """Helper to extract clean diagnostic error messages from /api/info data."""
        auth = info.get("auth", {})
        if not auth.get("valid", True):
            msg = auth.get("error_message") or "Invalid gateway authentication token."
            return self._auth_failure_reason(msg)

        sub = info.get("subdomain", {})
        if sub.get("conflict", False) or not sub.get("leased", True):
            return f"Subdomain Conflict: Subdomain '{subdomain}' is already taken by another active tunnel."

        dest = info.get("destination") or {}
        # The strict client reports each port (lfr-tunnel #2484); name the ones
        # actually down, not the primary, which may be fine.
        per_port = dest.get("ports")
        if isinstance(per_port, list):
            down = [
                str(p.get("port"))
                for p in per_port
                if isinstance(p, dict) and not p.get("responsive", True)
            ]
            if down:
                return (
                    f"Downstream Offline: local port(s) {', '.join(down)} "
                    "not responsive."
                )
        elif not dest.get("responsive", True):
            # An old client's single `port` is always 8080 whatever `-ports`
            # said, so name what LDM asked for when it asked for something.
            port = (
                str(requested_ports).split(",")[0].strip()
                if requested_ports
                else dest.get("port", 8080)
            )
            return f"Downstream Offline: Local target port {port} is not responsive."

        conn_state = (info.get("connection") or {}).get("state", "disconnected")
        if conn_state == "connected":
            # LDM-#2503: nothing above failed and the tunnel says it is
            # connected, so the fault is the status lookup, not the tunnel.
            # This line used to read "Connection state is 'connected'" as the
            # reason a share failed -- which is how pre.1 explained stopping a
            # working tunnel.
            owner = info.get("client_subdomain") or (
                (info.get("subdomain") or {}).get("requested")
            )
            whose = (
                f" The inspector that answered belongs to '{owner}'."
                if owner and owner != subdomain
                else ""
            )
            return (
                "Status Lookup Failed: 'lfr-tunnel -status-json -subdomain "
                f"{subdomain}' never reported '{subdomain}' as running and "
                f"healthy.{whose}"
            )
        return f"Tunnel Connection Error: Connection state is '{conn_state}'."

    @staticmethod
    def _info_reports_healthy_tunnel(info, subdomain=None):
        """True when an inspector's `/api/info` describes a working tunnel.

        Connected, authenticated, leased and healthy. With ``subdomain`` the
        info must also name it, because a native client's default inspector
        port is shared by whichever tunnel bound it first.
        """
        if not isinstance(info, dict):
            return False
        if (info.get("connection") or {}).get("state") != "connected":
            return False
        if info.get("status") != "healthy":
            return False
        if subdomain is None:
            return True
        lease = info.get("subdomain") or {}
        return subdomain in (
            info.get("client_subdomain"),
            lease.get("requested"),
            lease.get("assigned"),
        )

    @staticmethod
    def _warn_status_lookup_missed(subdomain):
        UI.warning(
            f"The tunnel for '{subdomain}' is connected and healthy, but "
            f"'lfr-tunnel -status-json -subdomain {subdomain}' did not report "
            "it. Continuing; upgrade the client if 'ldm share status' cannot "
            "see it either."
        )

    def cmd_inspector(self, project_id=None, port=4040):
        """Launches a temporary port-forwarding container to expose the lfr-tunnel inspector dashboard on the specified host port."""
        root = self.manager.detect_project_path(project_id)
        if not root:
            UI.die("Project context required to find tunnel container.")

        project_meta = self.manager.read_meta(root)
        provider = project_meta.get("share_provider")

        if provider != "lfr-tunnel-docker":
            if provider == "lfr-tunnel":
                UI.die(
                    "Inspector forwarding via docker is only supported for the 'lfr-tunnel-docker' provider. "
                    "For native 'lfr-tunnel', the dashboard is already listening directly on the host (e.g. http://localhost:4040)."
                )
            UI.die(
                f"Inspector forwarding is only supported for 'lfr-tunnel-docker' provider (current: '{provider}')."
            )

        container_name = f"{root.name}-lfr-tunnel"
        target_name = project_meta.get("target")
        docker_prefix = DockerService.get_docker_cmd_prefix(target_name)

        # Check if the tunnel container is actually running
        cmd = [*docker_prefix, "inspect", "-f", "{{.State.Running}}", container_name]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or "true" not in res.stdout.lower():
            UI.die(
                f"Tunnel container '{container_name}' is not running. Please start the tunnel first "
                "(e.g. using 'ldm run --share' or 'ldm share start')."
            )

        proxy_name = f"{root.name}-lfr-tunnel-inspector-proxy"
        # In case a stale one exists, clean it up first
        subprocess.run(
            [*docker_prefix, "rm", "-f", proxy_name],
            capture_output=True,
            check=False,
        )

        proxy_cmd = [
            *docker_prefix,
            "run",
            "--rm",
            "--name",
            proxy_name,
            "--network",
            "liferay-net",
            "-p",
            f"{port}:4040",
            "alpine/socat",
            "tcp-listen:4040,fork,reuseaddr",
            f"tcp-connect:{container_name}:4040",
        ]

        if getattr(self.manager, "dry_run", False):
            UI.detail(
                f"{UI.BYELLOW}[DRY RUN] Would execute:{UI.COLOR_OFF} {' '.join(proxy_cmd)}"
            )
            return

        UI.detail(f"Forwarding local port {port} to {container_name}:4040...")
        UI.success(f"Inspector dashboard is now accessible at: http://localhost:{port}")
        UI.detail("Press Ctrl+C to stop forwarding.")

        try:
            subprocess.run(proxy_cmd, check=True)
        except KeyboardInterrupt:
            UI.detail("\nStopping port forwarding...")
            subprocess.run(
                [*docker_prefix, "stop", proxy_name],
                capture_output=True,
                check=False,
            )
            UI.success("Port forwarding stopped.")
        except subprocess.CalledProcessError as e:
            UI.error(f"Failed to start port forwarding proxy: {e}")

    def ensure_lfr_tunnel_config_hooks(self) -> list[str]:
        """Registers LDM's tunnel-event hooks in the client's config.yaml.

        Returns the hook names it added; empty when it changed nothing.

        LDM-#2507: this file belongs to the user, so it MERGES. A hook the user
        already set -- to anything -- is left exactly as it is; only absent or
        empty keys are filled. A file that does not parse, or whose `hooks:`
        is not a mapping, is not touched at all: rewriting what could not be
        read would destroy it. When there is no `hooks:` key yet, the block is
        appended as text so the user's comments and layout survive.
        """
        import yaml

        config_file, _marker = lfr_tunnel_hook_paths()
        content = ""
        data: dict = {}
        if config_file.exists():
            content = config_file.read_text(encoding="utf-8")
            try:
                loaded = yaml.safe_load(content)
            except yaml.YAMLError:
                return []
            if loaded is None:
                loaded = {}
            if not isinstance(loaded, dict):
                return []
            data = loaded

        hooks = data.get("hooks")
        if hooks is not None and not isinstance(hooks, dict):
            return []
        existing = hooks or {}
        missing = {
            event: LDM_TUNNEL_HOOK_COMMAND
            for event in LDM_TUNNEL_HOOK_EVENTS
            if not str(existing.get(event) or "").strip()
        }
        if not missing:
            return []

        if "hooks" not in data:
            block = "hooks:\n" + "".join(
                f'  {event}: "{command}"\n' for event, command in missing.items()
            )
            prefix = (
                content if not content or content.endswith("\n") else content + "\n"
            )
            new_content = prefix + block
        else:
            data["hooks"] = {**existing, **missing}
            new_content = yaml.safe_dump(
                data, default_flow_style=False, sort_keys=False
            )

        config_file.parent.mkdir(parents=True, exist_ok=True)
        config_file.write_text(new_content, encoding="utf-8")
        return list(missing)

    def _register_tunnel_hooks_once(self):
        """LDM-#2507: wire the tunnel lifecycle hooks on the first native share.

        Once, not on every start: after the first attempt a marker records it,
        so a hook the user later removes stays removed. Never fatal -- a share
        must not fail because a convenience could not be installed.
        """
        try:
            config_file, marker = lfr_tunnel_hook_paths()
            if marker.exists():
                return
            added = self.ensure_lfr_tunnel_config_hooks()
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(f"{config_file}\n", encoding="utf-8")
        except Exception as e:
            UI.detail(f"Could not register lfr-tunnel lifecycle hooks: {e}")
            return
        if added:
            kept = [e for e in LDM_TUNNEL_HOOK_EVENTS if e not in added]
            message = (
                f"Registered LDM's tunnel lifecycle hooks ({', '.join(added)}) in "
                f"{config_file}, so `ldm tunnel-event` hears gateway failovers. "
                "This happens once."
            )
            if kept:
                message += f" Your own hooks for {', '.join(kept)} were left unchanged."
            UI.info(message)

    def cmd_tunnel_event(self) -> None:
        """Subcommand 'ldm tunnel-event' handling lfr-tunnel hook protocol injected env vars."""
        event = os.environ.get("LFT_EVENT", "").strip().lower()
        node_id = os.environ.get("LFT_NODE_ID", "gateway")
        seconds_remaining = os.environ.get("LFT_SECONDS_REMAINING", "0")
        failover_region = os.environ.get("LFT_FAILOVER_REGION", "secondary")
        subdomain = os.environ.get("LFT_SUBDOMAIN", "")

        state_file = Path.home() / ".ldm" / "tunnel-status.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)

        if event == "warning_received":
            UI.warning(
                f"⚠️ Regional gateway [{node_id}] shutting down in {seconds_remaining}s. "
                f"Failover to [{failover_region}] queued."
            )
            tunnel_state = "WarningReceived"
            if hasattr(self.manager, "workspace") and hasattr(
                self.manager.workspace, "pause_background_syncs"
            ):
                self.manager.workspace.pause_background_syncs()
        elif event in ["stopping", "stopped"]:
            UI.warning(
                f"🔄 Regional gateway [{node_id}] is {event}. Tunnel state: Reconnecting."
            )
            tunnel_state = "Reconnecting"
        elif event in ["starting", "started"]:
            UI.success(
                f"✅ Regional gateway [{node_id}] is {event}. Tunnel state: Online."
            )
            tunnel_state = "Online"
            if hasattr(self.manager, "workspace") and hasattr(
                self.manager.workspace, "resume_background_syncs"
            ):
                self.manager.workspace.resume_background_syncs()
        else:
            UI.detail(
                f"ℹ Received lfr-tunnel event '{event}' from gateway [{node_id}]."
            )
            tunnel_state = event.capitalize() if event else "Unknown"

        status_data = {
            "event": event,
            "state": tunnel_state,
            "node_id": node_id,
            "seconds_remaining": seconds_remaining,
            "failover_region": failover_region,
            "subdomain": subdomain,
        }
        state_file.write_text(
            json.dumps(status_data, indent=2) + "\n", encoding="utf-8"
        )
