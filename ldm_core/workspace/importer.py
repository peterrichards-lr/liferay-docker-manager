import os
import re
import shutil
import tarfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    pass
from ldm_core.constants import FALLBACK_LIFERAY_TAG, GIT_CLONE_TIMEOUT, VERSION
from ldm_core.pipelines.base import die_if_the_pipeline_failed
from ldm_core.snapshot.archive import (
    CLIENT_EXTENSION_SOURCES,
    OSGI_MODULE_SOURCES,
    describe_publisher_material,
    find_publisher_material,
    scan_member_names,
)
from ldm_core.snapshot.package_kind import PACKAGE_KIND_KEY, STATELESS, is_stateless
from ldm_core.utils import (
    calculate_sha256,
    is_within_root,
)


def _handle_dry_run(self, source_path, should_project_name):
    from ldm_core.utils import UI

    project_name = should_project_name
    if not project_name:
        parsed = self._parse_github_repo(source_path)
        if parsed:
            project_name = parsed[1]
        else:
            project_name = source_path.split("/")[-1]
            if project_name.endswith(".git"):
                project_name = project_name[:-4]
            if project_name.endswith(".zip") or project_name.endswith(".ldmp"):
                project_name = project_name.split(".")[0]

    if not project_name:
        project_name = "demo-project"

    UI.detail(
        f"{UI.BYELLOW}[DRY RUN] Would import workspace:{UI.COLOR_OFF} {source_path} -> project: {project_name}"
    )
    project_path = self.manager.detect_project_path(project_name, for_init=True)
    project_meta = {
        "project_name": project_name,
        "container_name": project_name,
        "port": "8080",
        "ssl": "false",
        "host_name": "localhost",
        "tag": FALLBACK_LIFERAY_TAG,
        "db_type": "postgresql",
        "ldm_version": VERSION,
    }
    self.manager.write_meta(project_path, project_meta)
    return project_name


def _download_remote_archive(
    self,
    source_path,
    is_init_from,
    should_project_name,
    should_clone_only,
    should_no_run,
):
    import requests

    from ldm_core.utils import UI

    temp_dir = (
        Path.cwd() / ".ldm_temp" / f"download_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    temp_dir.mkdir(parents=True, exist_ok=True)
    archive_name = (
        source_path.split("?")[0].split("#")[0].split("/")[-1] or "download.ldmp"
    )
    archive_name = Path(archive_name).name
    local_path = (temp_dir / archive_name).resolve()

    if not is_within_root(local_path, temp_dir):
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        UI.die("Security Violation: Invalid remote archive path.")

    UI.detail(f"Downloading remote archive: {source_path}...")
    try:
        response = requests.get(source_path, stream=True, timeout=30)
        response.raise_for_status()
        with open(local_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
    except Exception as e:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        UI.die(f"Failed to download remote archive: {e}")

    # Download signature if enabled
    verify_enabled = getattr(self.manager.args, "verify", True)
    if verify_enabled:
        sha_url = source_path + ".sha256"
        try:
            sha_resp = requests.get(sha_url, timeout=10)
            if sha_resp.status_code == 200:
                sha_name = f"{local_path.name}.sha256"
                sha_path = (temp_dir / sha_name).resolve()
                if is_within_root(sha_path, temp_dir):
                    sha_path.write_text(sha_resp.text.strip())
                    UI.detail("Downloaded checksum signature.")
                else:
                    UI.warning(
                        "Security Warning: Signature file containment check failed."
                    )
        except Exception:
            pass

    try:
        return self.cmd_import(
            str(local_path),
            is_init_from=is_init_from,
            is_internal=True,
            project_id=should_project_name,
            clone_only=should_clone_only,
            no_run=should_no_run,
        )
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)


class UnansweredReleaseLookup(NamedTuple):
    """Why the GitHub release lookup produced no answer (LDM-#2364).

    Distinct from "answered, no package": the caller must not report a missing
    package on the strength of a request GitHub never answered.
    """

    reason: str
    tip: str | None
    exit_code: int


def _rate_limit_reset(response):
    """`X-RateLimit-Reset` (epoch seconds) as local HH:MM, or None."""
    headers = getattr(response, "headers", None) or {}
    try:
        reset = int(str(headers.get("X-RateLimit-Reset")))
        return datetime.fromtimestamp(reset).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _credential_precedence_note(source):
    """`get_github_token()` reads GITHUB_PAT, then GITHUB_TOKEN, then the gh
    CLI, so setting a lower one does nothing while a higher one is set."""
    if source == "GITHUB_PAT":
        return (
            " LDM uses GITHUB_PAT ahead of GITHUB_TOKEN and the gh CLI, so "
            "setting either of those has no effect while GITHUB_PAT is set."
        )
    if source == "GITHUB_TOKEN":
        return (
            " LDM uses GITHUB_TOKEN ahead of the gh CLI, so 'gh auth login' "
            "has no effect while GITHUB_TOKEN is set."
        )
    return ""


def _unanswered_lookup(api_resp, github_token):
    """Classify a non-200, non-404 release lookup (LDM-#2364).

    Exit codes follow the architecture skill's contract: a refused credential
    is an authentication error (2); a rate limit or any other unanswered
    request is an external API failure (3), as for Docker Hub tag discovery.
    """
    from ldm_core.utils import (
        _rejected_credential_sources,
        github_credential_advice,
        github_token_source,
    )

    status = api_resp.status_code
    headers = getattr(api_resp, "headers", None) or {}
    # `github_get` goes anonymous first (LDM-#2382), so no token back no longer
    # implies a rejection: the credential may simply never have been needed.
    # Only a source `github_get` recorded as rejected counts.
    source = None if github_token else github_token_source()
    rejected = source if source in _rejected_credential_sources else None

    if status == 401:
        tip = (
            f"GitHub rejected the credential from {rejected}. "
            f"{github_credential_advice(rejected)}."
            f"{_credential_precedence_note(rejected)}"
            if rejected
            else "Check the repository URL and your GitHub credentials."
        )
        return UnansweredReleaseLookup("GitHub refused the request (HTTP 401)", tip, 2)

    is_rate_limited = status == 429 or (
        status == 403
        and (not github_token or str(headers.get("X-RateLimit-Remaining")) == "0")
    )
    if is_rate_limited:
        reset = _rate_limit_reset(api_resp)
        reason = "GitHub API rate limit exceeded" + (
            f" (resets at {reset})" if reset else ""
        )
        if rejected:
            tip = (
                f"GitHub rejected the credential from {rejected}, so the lookup "
                "ran anonymously, under the lower anonymous limit. "
                f"{github_credential_advice(rejected)}."
                f"{_credential_precedence_note(rejected)}"
            )
        elif github_token:
            tip = "Wait for the limit to reset, then run the command again."
        else:
            tip = (
                "Wait for the limit to reset, or set GITHUB_PAT or GITHUB_TOKEN "
                "(or run 'gh auth login') to raise it."
            )
        return UnansweredReleaseLookup(reason, tip, 3)

    if status == 403:
        # A 403 WITH an Authorization header is usually SSO enforcement or an
        # insufficient scope. Asserting "rate limit" sends the user away to
        # wait out something that will never clear (LDM-#2098).
        src = github_token_source() or "your environment"
        return UnansweredReleaseLookup(
            f"GitHub refused the credential from {src} (HTTP 403)",
            "With a credential present this is usually SSO enforcement or a "
            f"missing scope rather than a rate limit. Authorize {src} for the "
            f"organization's SSO, or replace it.{_credential_precedence_note(src)}",
            2,
        )

    return UnansweredReleaseLookup(f"GitHub answered HTTP {status}", None, 3)


#: LDM-#2610: lets the verify scripts serve a fake release from a local web
#: server, so quickstart-from-a-URL is tested without the public internet.
GITHUB_API_OVERRIDE_ENV = "LDM_GITHUB_API_URL"
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def github_api_base():
    """``(base, overridden)`` for the release lookup.

    The override is a test hook, so it is honoured only for a loopback
    address: a stray value can never redirect `ldm quickstart` to another
    machine. Anything else is ignored, with a warning.
    """
    from urllib.parse import urlparse

    from ldm_core.utils import UI

    default = "https://api.github.com"
    raw = os.environ.get(GITHUB_API_OVERRIDE_ENV, "").strip()
    if not raw:
        return default, False
    host = urlparse(raw).hostname or ""
    if host not in _LOOPBACK_HOSTS:
        UI.warning(
            f"Ignoring {GITHUB_API_OVERRIDE_ENV}={raw}: only a loopback address "
            "(127.0.0.1, localhost) is accepted."
        )
        return default, False
    UI.warning(
        f"Using {raw} instead of GitHub for the release lookup ({GITHUB_API_OVERRIDE_ENV})."
    )
    return raw.rstrip("/"), True


def _check_github_release_for_package(self, owner, repo, source_path):
    """Look up the latest release's .ldmp.

    Returns ``(has_ldmp, ldmp_asset, sha_asset, github_token, unanswered)``.
    ``unanswered`` is None when GitHub answered -- with or without a package,
    a 404 meaning no release -- and an `UnansweredReleaseLookup` when it did
    not (LDM-#2364), so the caller never reports a missing package it could
    not see.
    """
    from ldm_core.utils import UI, github_get

    github_token = None
    has_ldmp = False
    ldmp_asset = None
    sha_asset = None
    unanswered = None

    base, overridden = github_api_base()
    api_url = f"{base}/repos/{owner}/{repo}/releases/latest"
    try:
        if overridden:
            # LDM-#2610: a local test server is never sent a credential, and
            # neither are the asset downloads that follow (token stays None).
            import requests

            api_resp = requests.get(api_url, timeout=20)
        else:
            # LDM-#2382: anonymous first, with the credential added for a 404
            # (a private repository) or a rate limit. Reports which credential,
            # if any, the lookup succeeded with, so the download below reuses it.
            api_resp, github_token = github_get(api_url, timeout=20)
        if api_resp.status_code == 200:
            release_data = api_resp.json()
            assets = release_data.get("assets", [])
            for asset in assets:
                name = asset.get("name", "")
                if name.endswith(".ldmp"):
                    ldmp_asset = asset
                elif name.endswith(".ldmp.sha256"):
                    sha_asset = asset
            if ldmp_asset and sha_asset:
                asset_size = ldmp_asset.get("size", 0)
                if asset_size > 10240:
                    has_ldmp = True
                else:
                    UI.die(
                        f"Remote LDM package '{ldmp_asset.get('name')}' is too small ({asset_size} bytes) "
                        f"and appears to be empty/vanilla. To clone the workspace code directly, please use: 'ldm clone {source_path}'"
                    )
        elif api_resp.status_code == 404:
            # Answered: the repository has no release.
            UI.debug("GitHub API returned 404: no release")
        else:
            # LDM-#2098 / LDM-#2364: 401, 403, 429 and the rest were all
            # reported as "no package" by the caller.
            unanswered = _unanswered_lookup(api_resp, github_token)
    except Exception as e:
        UI.debug(f"GitHub Release API query failed: {e}")
        unanswered = UnansweredReleaseLookup(f"the request failed ({e})", None, 3)

    return has_ldmp, ldmp_asset, sha_asset, github_token, unanswered


def _download_ldm_package_assets(
    self, ldmp_asset, sha_asset, github_token, temp_pkg_dir
):
    import requests

    from ldm_core.utils import UI

    ldmp_name = Path(ldmp_asset["name"]).name  # type: ignore[index]
    sha_name = Path(sha_asset["name"]).name  # type: ignore[index]

    ldmp_path = (temp_pkg_dir / ldmp_name).resolve()
    sha_path = (temp_pkg_dir / sha_name).resolve()

    if not is_within_root(ldmp_path, temp_pkg_dir) or not is_within_root(
        sha_path, temp_pkg_dir
    ):
        if temp_pkg_dir.exists():
            shutil.rmtree(temp_pkg_dir)
        UI.die("Security Violation: Invalid package asset name.")

    UI.detail(f"Downloading LDM package: {ldmp_name}...")
    try:
        headers_dl = {"Accept": "application/octet-stream"}
        if github_token:
            headers_dl["Authorization"] = f"token {github_token}"

        dl_url = ldmp_asset["url"]  # type: ignore[index]
        r = requests.get(dl_url, headers=headers_dl, stream=True, timeout=60)
        r.raise_for_status()
        with open(ldmp_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)

        dl_sha_url = sha_asset["url"]  # type: ignore[index]
        r_sha = requests.get(dl_sha_url, headers=headers_dl, timeout=20)
        r_sha.raise_for_status()
        sha_path.write_text(r_sha.text.strip())
    except Exception as e:
        if temp_pkg_dir.exists():
            shutil.rmtree(temp_pkg_dir)
        UI.die(f"Failed to download LDM Package assets: {e}")

    actual_sha = calculate_sha256(ldmp_path)
    expected_sha = sha_path.read_text().strip().split()[0]

    if actual_sha != expected_sha:
        if temp_pkg_dir.exists():
            shutil.rmtree(temp_pkg_dir)
        UI.die("Security Violation: SHA-256 verification failed.")

    UI.success("LDM package checksum verified successfully.")
    return ldmp_path


def _extract_ldm_package(self, ldmp_path, temp_extract_dir, temp_pkg_dir):
    from ldm_core.utils import UI

    UI.detail("Extracting LDM package...")
    try:
        with tarfile.open(ldmp_path, "r:gz") as tar:
            from ldm_core.utils import safe_extract

            safe_extract(tar, temp_extract_dir)
    except Exception as e:
        if temp_pkg_dir.exists():
            shutil.rmtree(temp_pkg_dir)
        if temp_extract_dir.exists():
            shutil.rmtree(temp_extract_dir)
        UI.die(f"Failed to extract LDM package: {e}")


def _discard_package_temp(*scratch_dirs):
    """Remove the scratch directories used while verifying a package.

    LDM-#1522: this pair was repeated verbatim at every rejection point in
    _verify_ldm_package_manifest. Extracted when adding the parse-failure
    rejection pushed that function past the complexity limit -- five copies of
    a cleanup is also five chances to forget one on a new failure path, which
    would leave an extracted archive behind on a rejected package.

    LDM-#1621: variadic because the two callers hold different numbers of
    scratch directories -- the release-asset path has a download dir and an
    extraction dir, the import pipeline only the extraction dir.
    """
    for scratch in scratch_dirs:
        if scratch is not None and Path(scratch).exists():
            shutil.rmtree(scratch)


def _recover_listing_from_payload(temp_extract_dir, sources):
    """What the package actually ships for one manifest category.

    LDM-#1579: reads member NAMES from files.tar.gz without extracting it. At
    this point in the import only the outer package has been unpacked --
    temp_extract_dir holds meta, files.tar.gz and its checksum; the project
    tree does not exist on disk until cmd_restore() runs much later.

    Returns [] when the payload is missing or unreadable, so a caller cannot
    mistake "could not look" for "looked and found nothing".
    """
    payload = temp_extract_dir / "files.tar.gz"
    if not payload.exists():
        return []
    try:
        with tarfile.open(payload, "r:gz") as tar:
            names = tar.getnames()
    except Exception:
        return []
    return scan_member_names(names, sources)


def warn_publisher_material(temp_extract_dir):
    """Warns when a package carries its publisher's licences or routes.

    LDM-#2443, LDM-#2446: `ldm package` leaves them out since v2.26.13, so
    this is what a package built before that still contains. Warn rather than
    refuse: the import itself is sound, and the consumer needs to know to bring
    their own licence and not to trust the shipped routes.
    """
    from ldm_core.utils import UI

    payload = temp_extract_dir / "files.tar.gz"
    if not payload.exists():
        return
    try:
        found = find_publisher_material(payload)
    except Exception:
        return
    if not found:
        return
    UI.warning(
        "This package contains material that belongs to whoever built it, "
        "not to you. Packages made with LDM v2.26.13 or later leave it out:"
    )
    for line in describe_publisher_material(found):
        UI.warning(f"  - {line}")
    UI.warning(
        "Use your own licence (put the key in the project's deploy/ folder). "
        "Liferay rewrites routes/ for your instance when it starts."
    )


def check_package_portal_patches(manager, manifest):
    """Refuses a package whose portal patches cannot boot here (LDM-#2444).

    Runs before the project is created, against the tag the import will hand
    to `ldm run`: an explicit `--tag` (quickstart), else the package's own,
    else the user's default. When `--tag-latest`, `--tag-prefix` or
    `--nightly` leaves that to discovery, the tag is not known yet, and the
    check is left to `ldm run`, which makes it before any Liferay container is
    created.
    """
    from ldm_core.runtime.portal_patches import refuse_incompatible_package_patches
    from ldm_core.utils import UI

    entries = manifest.get("portal_patches")
    if not entries or not isinstance(entries, list):
        return

    args = manager.args

    def _given(name):
        # `is True` / a real string, so an unset attribute on a mocked or
        # partially populated namespace never reads as a flag the user passed.
        value = getattr(args, name, None)
        return value is True or (isinstance(value, str) and bool(value))

    if any(_given(flag) for flag in ("tag_latest", "tag_prefix", "nightly", "master")):
        UI.detail(
            "Portal patch compatibility will be checked when the tag is "
            "discovered, before Liferay starts."
        )
        return

    tag = getattr(args, "tag", None) if _given("tag") else None
    tag = tag or manifest.get("tag")
    if not tag:
        defaults = getattr(manager, "defaults", None)
        tag = defaults.get("tag") if isinstance(defaults, dict) else None
    if not tag:
        return

    refuse_incompatible_package_patches(
        manager,
        entries,
        re.sub(r"^(dxp|portal)-", "", str(tag)),
        force=getattr(args, "force_portal_patches", False) is True,
    )


def parse_package_manifest(manager, temp_extract_dir, *scratch_dirs):
    """The manifest of an .ldmp, read strictly, or a refusal.

    LDM-#1621: split out of _verify_ldm_package_manifest so the import
    pipeline's PackageVerificationStage holds a local or downloaded package to
    the same parse as one fetched from a GitHub release. Before that split the
    pipeline read the manifest with the non-strict read_meta, so an unparseable
    one degraded to {} and the import reported success having silently dropped
    the package's `tag` and `db_type` -- measured: a manifest with trailing
    lines after the closing brace imported to a project carrying neither key,
    which is exactly the LDM-#1522 report reproduced on the other input.
    """
    from ldm_core.utils import UI, MetaReadError

    manifest_file = temp_extract_dir / "meta"
    if not manifest_file.exists():
        _discard_package_temp(*scratch_dirs)
        UI.die("Invalid LDM Package: Missing manifest 'meta' file.")

    # LDM-#1522: read strictly. read_meta degrades an unparseable file to {},
    # which is right for a project directory -- a missing meta there is normal
    # -- and wrong here. Every check below is a control on an untrusted archive,
    # and an empty dict satisfies the db_type check vacuously (`if db_type and
    # ...` is false when the key is missing). The origin check does still die on
    # the absent value, so the path failed closed, but by accident of ordering
    # rather than because anything distinguished "says nothing" from "could not
    # be read". Reported against a real .ldmp whose manifest was valid JSON with
    # trailing lines after the closing brace: tag, db_type and github_repository
    # were all present in the file and all silently discarded.
    try:
        return manager.read_meta(temp_extract_dir, strict=True) or {}
    except MetaReadError as e:
        _discard_package_temp(*scratch_dirs)
        UI.die(f"Invalid LDM Package: manifest 'meta' could not be parsed. {e}")
        return {}  # unreachable; UI.die exits, but keeps the type honest


def reconcile_package_listings(temp_extract_dir, manifest, *scratch_dirs, refuse):
    """Correct, or object to, a manifest that claims a category and lists none.

    Mutates `manifest` in place when the listing is recovered from the payload.

    LDM-#1621: `refuse` is the difference between the two inputs, and it is a
    deliberate asymmetry rather than an oversight. On the release-asset path
    (refuse=True) an unrecoverable contradiction is fatal, which is what
    LDM-#1568 decided. On the import pipeline (refuse=False) it warns: the
    listing keys are consumed only by `ldm snapshot` listing output and the
    dashboard, never by cmd_restore, so a local package claiming a category it
    neither lists nor ships still restores correctly today -- measured -- and
    refusing it would break a working import over a cosmetic manifest defect.
    The recovery half runs on both paths, and breaks nobody either way.
    """
    from ldm_core.utils import UI

    # LDM-#1568: a manifest that claims to include something and then lists
    # nothing is not a package we can honour. Importing it produced a project
    # that looked installed and was not -- the AICA package shipped six client
    # extensions under osgi/client-extensions/ and listed zero, so the
    # site-level setup silently did nothing.
    #
    # Refuse rather than half-install. The generator that produced the
    # contradiction is fixed in the same change (snapshot/archive.py), so a
    # package rebuilt with this version cannot trip this.
    for flag, listing, label, sources in (
        (
            "includes_client_extensions",
            "client_extensions",
            "client extensions",
            CLIENT_EXTENSION_SOURCES,
        ),
        (
            "includes_osgi_modules",
            "osgi_modules",
            "OSGi modules",
            OSGI_MODULE_SOURCES,
        ),
    ):
        claims = str(manifest.get(flag, "false")).lower() == "true"
        listed = str(manifest.get(listing, "") or "").strip()
        if not claims or listed:
            continue

        # LDM-#1579: recover before refusing. The archives the manifest fails
        # to list are in the payload and discoverable, so refusing strands the
        # user on a re-publish by whoever built the package -- the published
        # AICA package sets includes_client_extensions true with an empty
        # listing, and #1568 turned that into a hard failure of
        # `ldm quickstart aica` for everyone.
        #
        # This corrects a wrong manifest from the package's own contents; it is
        # not the half-install #1568 set out to prevent.
        recovered = _recover_listing_from_payload(temp_extract_dir, sources)
        if recovered:
            manifest[listing] = ",".join(recovered)
            UI.warning(
                f"Package manifest claims {label} but lists none. "
                f"Recovered {len(recovered)} from the package contents."
            )
            continue

        contradiction = (
            f"'{flag}' is true but '{listing}' is empty, and the package "
            f"ships no {label} either."
        )
        rebuild = (
            "Rebuild the package with 'ldm snapshot' on this version "
            "of LDM, which derives both fields from one scan."
        )
        if not refuse:
            UI.warning(f"Package manifest is self-contradictory: {contradiction}")
            UI.detail(rebuild)
            continue

        _discard_package_temp(*scratch_dirs)
        UI.die(
            "Invalid LDM package: the manifest is self-contradictory.",
            details=f"Caused by: {contradiction}",
            tip=rebuild,
        )


def _verify_ldm_package_manifest(self, temp_extract_dir, temp_pkg_dir, owner, repo):
    """Every manifest control, for a package fetched from a GitHub release.

    LDM-#1621: the parse and the listing reconciliation are shared with the
    import pipeline; the db_type and origin checks below are not. db_type is
    already enforced by ProjectSetupStage on that path, and the origin checks
    have nothing to compare against there -- see PackageVerificationStage.
    """
    from ldm_core.utils import UI

    manifest = parse_package_manifest(
        self.manager, temp_extract_dir, temp_pkg_dir, temp_extract_dir
    )
    reconcile_package_listings(
        temp_extract_dir, manifest, temp_pkg_dir, temp_extract_dir, refuse=True
    )
    warn_publisher_material(temp_extract_dir)

    from ldm_core.utils import DB_ENGINES

    db_type = manifest.get("db_type")
    if db_type and db_type not in DB_ENGINES:
        _discard_package_temp(temp_pkg_dir, temp_extract_dir)
        UI.die(f"Unsupported database type '{db_type}' in LDM package manifest.")

    github_repo_manifest = manifest.get("github_repository")
    if not github_repo_manifest:
        _discard_package_temp(temp_pkg_dir, temp_extract_dir)
        UI.die("Security Violation: Manifest is missing 'github_repository' attribute.")

    if github_repo_manifest.lower() != f"{owner}/{repo}".lower():  # type: ignore[union-attr]
        _discard_package_temp(temp_pkg_dir, temp_extract_dir)
        UI.die("Security Violation: Repository origin mismatch.")

    return manifest


def apply_package_container_hostname(manifest, project_meta) -> None:
    """Carry the package's container hostname into the project (LDM-#2445).

    The package wins over what the project already had, as `host_name` does;
    `import` and `quickstart` take no `--container-hostname`, so the consumer
    overrides it afterwards with `ldm config container-hostname` or
    `ldm run --container-hostname`. A package is untrusted input, so a value
    `ldm run` would refuse is reported and not written -- otherwise the first
    `ldm run` after the import dies on it.
    """
    from ldm_core.runtime import container_hostname as ch
    from ldm_core.utils import UI

    packaged = manifest.get(ch.META_KEY)
    if not packaged:
        return
    if not ch.validate(packaged):
        UI.warning(
            f"The package's container hostname '{packaged}' is not valid and "
            "was not applied (LDM-#2445). Set one with "
            "'ldm config container-hostname <name>' if the package needs it."
        )
        return
    project_meta[ch.META_KEY] = packaged


def apply_package_kind(manifest, project_meta) -> None:
    """Record a stateless package in the project (LDM-#2493).

    Quickstart reads it to boot the project vanilla, without a seed. Nothing
    is written for a stateful package, as before; a project replaced by one
    loses the marker a previous stateless import left.
    """
    if is_stateless(manifest):
        project_meta[PACKAGE_KIND_KEY] = STATELESS
    else:
        project_meta.pop(PACKAGE_KIND_KEY, None)


def mark_imported_package(
    project_meta, *, is_new_project, is_replacement, resolve_afresh
) -> None:
    """The meta keys every `.ldmp` import writes, whichever path imported it.

    LDM-#2639: there are two import paths -- this module's
    `_hydrate_ldm_package_to_project` (a GitHub release, quickstart) and
    `pipelines/import_pipeline.ProjectSetupStage` (a local file) -- and only
    the first set these. A local import therefore booted with its `deploy/`
    fragment collections in place (LDM-#2619's failure), no licence warning
    and no creation announcement. One helper, so the two cannot drift again.
    """
    # Read by `is_restored_from_package` for the imported-without-a-licence
    # warning at `ldm run` and in doctor.
    project_meta["restored_from_package"] = "true"
    if not (is_new_project or is_replacement):
        return
    from ldm_core.pipelines.run import (
        CREATION_ANNOUNCEMENT_PENDING,
        CREATION_MODES_KEPT,
        FIRST_BOOT_PENDING,
    )

    # The run pipeline announces a new project's infrastructure when it sees
    # no meta -- which this project already has by its first boot. The marker
    # carries "new" across to that boot (LDM-#2163's announcement must ship
    # with the mode change, or the change is silent and the isolated-mode tip
    # goes quiet with it).
    project_meta[CREATION_ANNOUNCEMENT_PENDING] = (
        "true" if resolve_afresh else CREATION_MODES_KEPT
    )
    # LDM-#2614: its portal has not booted yet.
    project_meta[FIRST_BOOT_PENDING] = "true"


def _hydrate_ldm_package_to_project(
    self, project_path, project_name, manifest, temp_extract_dir, created_from=None
):
    from ldm_core.utils import UI, resolve_meta_file_path

    # LDM-#2267: decided before anything below writes meta. A project this
    # import creates gets the version that created it, exactly as LDM-#2163
    # gave `init`/`run` -- without it `resolve_infrastructure_mode` reads the
    # project as pre-2.14.0 and sends it to isolated/sidecar whatever the
    # user's defaults say, which is what every quickstart project got. An
    # existing project is deliberately NOT back-filled, for #2163's reason:
    # its on-disk data is isolated, and a version would flip it to shared.
    is_new_project = not resolve_meta_file_path(project_path).exists()

    paths = self.manager.setup_paths(project_path)
    for p in [v for v in paths.values() if isinstance(v, Path) and not v.suffix]:
        p.mkdir(parents=True, exist_ok=True)
    self.manager.verify_runtime_environment(paths)

    project_meta = self.manager.read_meta(project_path) or {}
    if manifest.get("tag"):
        project_meta["tag"] = manifest["tag"]
    if manifest.get("db_type"):
        project_meta["db_type"] = manifest["db_type"]

    from ldm_core.utils import sanitize_id

    safe_container_name = sanitize_id(project_name)

    # LDM-#2513: a flag or manifest host name is normalised (a bare `myproj`
    # becomes `myproj.localhost`); the stored one is not -- no silent rewrites.
    # LDM-#2514: only a custom domain defaults to SSL.
    from ldm_core.hostnames import auto_ssl_default, normalize_host_name_or_die

    final_host_name = (
        normalize_host_name_or_die(getattr(self.manager.args, "host_name", None))
        or normalize_host_name_or_die(manifest.get("host_name"))
        or project_meta.get("host_name")
        or "localhost"
    )
    ssl_arg = getattr(self.manager.args, "ssl", None)
    if ssl_arg is not None:
        final_ssl = str(ssl_arg).lower()
    elif getattr(self.manager.args, "host_name", None) is not None:
        final_ssl = str(auto_ssl_default(final_host_name)).lower()
    else:
        manifest_ssl = manifest.get("ssl")
        if manifest_ssl is not None:
            final_ssl = str(manifest_ssl).lower()
        else:
            final_ssl = str(project_meta.get("ssl") or "false").lower()

    project_meta.update(
        {
            "project_name": project_name,
            "container_name": safe_container_name,
            "port": str(
                getattr(self.manager.args, "port", None)
                or project_meta.get("port")
                or 8080
            ),
            "ssl": final_ssl,
            "host_name": final_host_name,
            "package_includes_database": str(
                manifest.get("includes_database", "false")
            ).lower(),
        }
    )
    apply_package_container_hostname(manifest, project_meta)
    apply_package_kind(manifest, project_meta)
    # LDM-#2779: `last_run` is retired in favour of `last_started_at`.
    project_meta.pop("last_run", None)
    # LDM-#2778: once, for a project this import creates. A replaced project
    # was created earlier and keeps its own record.
    if is_new_project:
        from ldm_core.provenance import created_via, package_origin, stamp_creation

        stamp_creation(
            project_meta,
            self.manager,
            via=created_via(self.manager, "import"),
            created_from=created_from
            or package_origin(manifest.get("github_repository") or project_name),
        )
    # LDM-#2275: `quickstart --replace` (or a confirmed prompt) over an
    # existing project. #2163's reason not to back-fill -- the data on disk is
    # isolated -- does not hold here: the restore below resets the project,
    # deleting that data. So a project with no `ldm_version` (the #2267
    # signature) is treated as new, and its recorded modes are dropped, or the
    # resolver would keep returning them. A versioned project keeps its modes.
    is_replacement = (
        not is_new_project and getattr(self.manager.args, "replace", False) is True
    )
    resolve_afresh = is_new_project or (
        is_replacement and not project_meta.get("ldm_version")
    )
    if resolve_afresh:
        project_meta["ldm_version"] = VERSION
        for key in ("database_mode", "search_mode", "use_shared_search"):
            project_meta.pop(key, None)
    mark_imported_package(
        project_meta,
        is_new_project=is_new_project,
        is_replacement=is_replacement,
        resolve_afresh=resolve_afresh,
    )
    self.manager.write_meta(project_path, project_meta)

    UI.detail(
        "Deploying the assets of a stateless LDM package..."
        if is_stateless(manifest)
        else "Restoring database and volume assets from LDM package..."
    )
    self.manager._skip_git_check = True
    try:
        self.manager.snapshot.cmd_restore(
            project_name, backup_dir=temp_extract_dir, no_run=True
        )
    finally:
        if hasattr(self.manager, "_skip_git_check"):
            delattr(self.manager, "_skip_git_check")
    UI.success(f"Project created at: {project_path}")


def _apply_package_tag(self, manifest, is_quickstart):
    """Settle the Liferay tag from the package, before anything can ask for it.

    LDM-#1514: quickstart carried a fallback for a package that declares no tag
    -- warn, default, pause briefly so the user can cancel -- and it was dead
    code. The prompt that pre-empted it is ConfigResolutionStage._resolve_tag
    (pipelines/run.py), which runs inside cmd_import well before quickstart
    reaches its own `if not tag:` at workspace/quickstart.py.

    _resolve_tag reads `manager.args.tag or project_meta.get("tag") or
    manager.defaults.get("tag")` and only prompts when all three are empty, so
    settling one here is enough to keep it quiet. It cannot simply be told not
    to ask: every ordinary `ldm run` shares that code, and there the question is
    the right one.

    An explicit --tag still wins; this only fills a vacuum.
    """
    from ldm_core.utils import UI

    if getattr(self.manager.args, "tag", None):
        return

    manifest_tag = manifest.get("tag")
    if manifest_tag:
        self.manager.args.tag = manifest_tag
        UI.detail(f"Using Liferay tag declared by the package: {manifest_tag}")
        return

    # No tag in the manifest. For quickstart the whole contract is one command,
    # so warn and carry on rather than stopping to ask. For a plain import the
    # prompt is left alone: an interactive user may well want to choose, and
    # removing a question is not something to do to them silently.
    if not is_quickstart:
        return

    self.manager.args.tag = FALLBACK_LIFERAY_TAG
    UI.warning(
        f"Package manifest declares no 'tag'. Falling back to {FALLBACK_LIFERAY_TAG}."
    )
    UI.detail("Pass --tag to choose a different Liferay version.")
    UI.interruptible_pause(3, "Press CTRL+C to cancel ")


def _import_ldm_package(
    self,
    ldmp_asset,
    sha_asset,
    owner,
    repo,
    github_token,
    should_project_name,
    should_no_run,
):
    from ldm_core.utils import UI

    project_name = should_project_name
    if not project_name:
        project_name = repo
        if self.manager.non_interactive:
            UI.detail(f"Using default project name: {project_name}")
        else:
            project_name = UI.ask("Project Name", project_name)

    project_path = self.manager.detect_project_path(project_name, for_init=True)
    self.manager.check_uncommitted_changes(project_path)
    self._ensure_stopped(project_name, project_path)

    temp_pkg_dir = (
        Path.cwd() / ".ldm_temp" / f"package_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    temp_pkg_dir.mkdir(parents=True, exist_ok=True)

    try:
        ldmp_path = _download_ldm_package_assets(
            self, ldmp_asset, sha_asset, github_token, temp_pkg_dir
        )

        temp_extract_dir = (
            Path.cwd()
            / ".ldm_temp"
            / f"extract_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        )
        temp_extract_dir.mkdir(parents=True, exist_ok=True)

        try:
            _extract_ldm_package(self, ldmp_path, temp_extract_dir, temp_pkg_dir)
            manifest = _verify_ldm_package_manifest(
                self, temp_extract_dir, temp_pkg_dir, owner, repo
            )

            # LDM-#1514: settle the tag here, where the manifest has just been
            # parsed and validated, and before any pipeline stage can ask.
            _apply_package_tag(
                self,
                manifest,
                getattr(self.manager.args, "command", "") == "quickstart",
            )
            # LDM-#2444: after the tag is settled, before the project exists.
            check_package_portal_patches(self.manager, manifest)
            from ldm_core.provenance import package_origin, release_tag_from_asset

            _hydrate_ldm_package_to_project(
                self,
                project_path,
                project_name,
                manifest,
                temp_extract_dir,
                created_from=package_origin(
                    f"{owner}/{repo}", release_tag_from_asset(ldmp_asset)
                ),
            )

            if not should_no_run and manifest.get("includes_database") in [
                True,
                "true",
            ]:
                die_if_the_pipeline_failed(
                    self.manager.runtime.cmd_run(
                        project_id=project_name, is_restart=True
                    ),
                    "The package was imported, but starting it",
                )
                # LDM-#2446: once booted, when the client IDs Liferay wrote
                # exist.
                from ldm_core.snapshot.oauth_clients import (
                    warn_unresolved_oauth_clients,
                )

                warn_unresolved_oauth_clients(self.manager, project_name)
        finally:
            if temp_extract_dir.exists():
                shutil.rmtree(temp_extract_dir)
    finally:
        if temp_pkg_dir.exists():
            shutil.rmtree(temp_pkg_dir)

    return project_name


def _resolve_clone_project_name(self, source_path, parsed, should_project_name):
    from ldm_core.utils import UI

    project_name = should_project_name
    if not project_name:
        if parsed:
            project_name = parsed[1]
        else:
            project_name = source_path.split("/")[-1]
            if project_name.endswith(".git"):
                project_name = project_name[:-4]

        if self.manager.non_interactive:
            UI.detail(f"Using default project name: {project_name}")
        else:
            project_name = UI.ask("Project Name", project_name)
    return project_name


def _execute_git_clone(self, source_path, temp_git_dir):
    import os
    import subprocess

    from ldm_core.utils import UI

    UI.detail(f"Cloning remote repository: {source_path}...")
    if source_path.startswith("git@"):
        UI.detail("Using SSH protocol for clone. Assumes SSH agent or key is loaded.")
    elif source_path.startswith("https://"):
        from urllib.parse import urlparse

        is_github = False
        try:
            parsed_url = urlparse(source_path)
            if parsed_url.netloc in ("github.com", "www.github.com"):
                is_github = True
        except Exception:
            pass

        if (
            is_github
            and "GITHUB_TOKEN" not in os.environ
            and "GITHUB_PAT" not in os.environ
        ):
            UI.detail(
                "Note: GITHUB_TOKEN/GITHUB_PAT environment variable is not set. If this is a private repository, cloning may fail."
            )

    try:
        # LDM-#1332: bounded. This bypasses BaseHandler.run_command, so the
        # timeout forwarding added in #1306 cannot reach it. A clone against an
        # unreachable host, or one waiting on a credential prompt that will
        # never be answered, otherwise hangs with no output.
        res = subprocess.run(
            ["git", "clone", "--", source_path, str(temp_git_dir)],
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_CLONE_TIMEOUT,
        )
        if res.returncode != 0:
            stderr = res.stderr or ""
            if (
                "Permission denied (publickey)" in stderr
                or "Repository not found" in stderr
            ):
                if source_path.startswith("git@"):
                    UI.die(
                        f"Git clone failed: Authentication error.\nDetails: {stderr.strip()}\nGuide: Please configure your SSH keys."
                    )
                else:
                    UI.die(
                        f"Git clone failed: Authentication error.\nDetails: {stderr.strip()}\nGuide: Please export a valid GITHUB_TOKEN or GITHUB_PAT."
                    )
            else:
                UI.die(f"Git clone failed:\n{stderr.strip()}")
    except Exception as e:
        UI.die(f"Failed to execute git clone: {e}")


def _clone_remote_repository(
    self, source_path, should_project_name, should_clone_only, should_no_run, parsed
):
    from ldm_core.utils import UI

    if not should_clone_only:
        UI.die(
            "No compiled LDM Package (.ldmp) found in GitHub Releases. To clone the workspace code directly, please use: 'ldm clone <repository-url>'"
        )

    project_name = _resolve_clone_project_name(
        self, source_path, parsed, should_project_name
    )

    project_path = self.manager.detect_project_path(project_name, for_init=True)
    self.manager.check_uncommitted_changes(project_path)
    self._ensure_stopped(project_name, project_path)

    temp_git_dir = (
        Path.cwd() / ".ldm_temp" / f"clone_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    temp_git_dir.mkdir(parents=True, exist_ok=True)

    try:
        _execute_git_clone(self, source_path, temp_git_dir)
        self.cmd_import(
            str(temp_git_dir),
            is_init_from=False,
            is_internal=True,
            project_id=project_name,
            clone_only=should_clone_only,
            no_run=True,
        )
    finally:
        if temp_git_dir.exists():
            shutil.rmtree(temp_git_dir)

    if not should_no_run:
        die_if_the_pipeline_failed(
            self.manager.runtime.cmd_run(project_id=project_name, is_restart=True),
            "The repository was cloned, but starting the project",
        )

    return project_name


def cmd_import(
    self,
    source_path,
    is_init_from=False,
    is_internal=False,
    project_id=None,
    clone_only=None,
    no_run=None,
):
    from ldm_core.utils import UI

    # Resolve parameters to avoid mutating manager.args directly
    should_project_name = (
        project_id
        or getattr(self.manager.args, "project", None)
        or getattr(self.manager.args, "project_flag", None)
    )
    # LDM-#2457: an explicit name is refused before anything is downloaded or
    # cloned. A name derived from the source is refused where the project path
    # is resolved (`detect_project_path(..., for_init=True)`).
    from ldm_core.utils import refuse_reserved_project_name

    refuse_reserved_project_name(should_project_name)
    should_clone_only = (
        clone_only
        if clone_only is not None
        else getattr(self.manager.args, "clone_only", False)
    )
    should_no_run = (
        no_run if no_run is not None else getattr(self.manager.args, "no_run", False)
    )

    is_remote = (
        source_path.startswith(("http://", "https://", "git@")) or "://" in source_path
    )
    if not is_remote:
        try:
            source_p = Path(source_path).resolve()
            if (
                source_p.is_dir()
                and not is_init_from
                and not is_internal
                and not self.manager.non_interactive
            ):
                UI.die(
                    "Error: To integrate a local Liferay Workspace, please use: 'ldm link <workspace-path>'"
                )
        except Exception:
            pass

    is_dry_run = os.environ.get("LDM_DRY_RUN", "").lower() == "true"
    if is_dry_run:
        return _handle_dry_run(self, source_path, should_project_name)

    # Remote URL check (http://, https://, git@)
    if source_path.startswith(("http://", "https://", "git@")):
        clean_url = source_path.split("?")[0].split("#")[0].lower()
        is_archive_url = any(
            clean_url.endswith(suffix)
            for suffix in [".zip", ".tgz", ".gz", ".tar", ".ldmp"]
        )

        if is_archive_url:
            return _download_remote_archive(
                self,
                source_path,
                is_init_from,
                should_project_name,
                should_clone_only,
                should_no_run,
            )
        # Git URL / GitHub Repo URL
        parsed = self._parse_github_repo(source_path)

        has_ldmp = False
        ldmp_asset = None
        sha_asset = None
        owner, repo = None, None
        github_token = None
        unanswered = None

        if parsed and not should_clone_only:
            owner, repo = parsed
            has_ldmp, ldmp_asset, sha_asset, github_token, unanswered = (
                _check_github_release_for_package(self, owner, repo, source_path)
            )

        if unanswered:
            # LDM-#2364: the lookup runs only on the package path, which never
            # falls back to a clone, so this stops -- before anything is
            # replaced -- and says the question went unanswered, rather than
            # that the package is absent.
            UI.die(
                f"Could not query GitHub Releases for {owner}/{repo}: "
                f"{unanswered.reason}. Whether it has an LDM Package (.ldmp) "
                "is unknown.",
                tip=unanswered.tip,
                exit_code=unanswered.exit_code,
            )

        if has_ldmp:
            return _import_ldm_package(
                self,
                ldmp_asset,
                sha_asset,
                owner,
                repo,
                github_token,
                should_project_name,
                should_no_run,
            )

        return _clone_remote_repository(
            self,
            source_path,
            should_project_name,
            should_clone_only,
            should_no_run,
            parsed,
        )

    # --- Delegate to ImportPipeline for local file/dir execution ---
    from ldm_core.pipelines.import_pipeline import (
        ImportPipeline,
        ImportPipelineContext,
    )

    project_name = should_project_name

    context = ImportPipelineContext(
        manager=self.manager,
        source_path=source_path,
        project_name=project_name,
        is_init_from=is_init_from,
        no_run=should_no_run,
    )
    pipeline = ImportPipeline()
    die_if_the_pipeline_failed(pipeline.run(context), "Import")

    return context.get("project_name")


def cmd_link(self, source_path):
    """Initialize project with a persistent link to a source workspace and start monitoring."""
    from ldm_core.utils import UI

    try:
        source = Path(source_path).resolve()
        is_valid_dir = source.exists() and source.is_dir()
    except Exception:
        is_valid_dir = False

    if not is_valid_dir:
        UI.die(
            "Error: Source path to link must be a local Liferay Workspace directory."
        )

    project_name = self.cmd_import(str(source), is_init_from=True)

    # LDM-#1689: `cmd_monitor` ends in `while True: time.sleep(1)`, so `ldm
    # link` never returns until Ctrl-C. That is right for the usual case -- you
    # link a workspace in order to watch it -- but it makes the command
    # impossible to assert on, which is why the E2E check for LDM-#1684's
    # `workspace_path` had to be deferred and tracked instead of written.
    #
    # It is also useful in its own right: recording the link without leaving a
    # watcher running is a reasonable thing to want, in a script or otherwise.
    # The link is persisted either way, so `ldm monitor <project>` attaches
    # later with no path argument.
    if getattr(self.manager.args, "no_monitor", False):
        UI.success(f"Linked '{project_name}' to {source}.")
        UI.hint(
            f"Run 'ldm monitor {project_name}' to start watching for changes, "
            f"or 'ldm logs -f {project_name}' to tail logs."
        )
        return project_name

    self.cmd_monitor(str(source), project_id=project_name)
    # LDM-#1508: project_name is resolved just above.
    UI.hint(
        f"Run 'ldm logs -f {project_name}' to monitor client extension hot-reloading."
    )
    return project_name


def cmd_clone(self, source_path):
    """Clone a remote Git repository workspace and initialize it."""
    from ldm_core.utils import UI

    is_remote = (
        source_path.startswith(("http://", "https://", "git@")) or "://" in source_path
    )
    if not is_remote:
        UI.die("Error: Source path to clone must be a valid Git repository URL.")

    return self.cmd_import(source_path, clone_only=True)


def cmd_init_from(self, source_path):
    """Deprecated: Initialize project from workspace."""
    from ldm_core.utils import UI

    UI.warning(
        "Deprecation Warning: 'ldm init-from' is deprecated. Please use: 'ldm link <workspace-path>' instead."
    )
    return self.cmd_link(source_path)


def _parse_github_repo(self, url: str) -> tuple[str, str] | None:
    if not url:
        return None
    url = url.strip().split("?")[0].split("#")[0]

    # Handle SSH format: git@github.com:owner/repo.git
    if url.startswith("git@github.com:"):
        path = url.split("git@github.com:", 1)[1]
        if path.endswith(".git"):
            path = path[:-4]
        subparts = [p for p in path.split("/") if p]
        if len(subparts) >= 2:
            return subparts[0], subparts[1]
        return None

    # Handle HTTP/HTTPS format: https://github.com/owner/repo or https://github.com/owner/repo/tree/master
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.hostname in (
            "github.com",
            "www.github.com",
        ):
            path = parsed.path
            if path.endswith(".git"):
                path = path[:-4]
            subparts = [p for p in path.split("/") if p]
            if len(subparts) >= 2:
                return subparts[0], subparts[1]
    except Exception:
        pass
    return None


def cmd_validate(self, project_id=None):
    """Runs the Pre-Flight Client Extension Analyzer against the workspace."""
    root = self.manager.detect_project_path(project_id)
    if not root:
        return
    from ldm_core.handlers.validation import ClientExtensionAnalyzer

    if ClientExtensionAnalyzer.analyze_workspace(root):
        from ldm_core.utils import UI

        UI.success("Validation passed. Client extensions appear structurally sound.")
    else:
        from ldm_core.utils import UI

        UI.error("Validation failed. See warnings above.")
