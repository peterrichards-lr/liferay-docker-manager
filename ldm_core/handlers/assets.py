import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import requests

from ldm_core.constants import (
    CX_SAMPLES_REPO_URL,
    FALLBACK_LIFERAY_TAG,
    GITHUB_API_URL,
    GITHUB_REPO_URL,
)
from ldm_core.ui import UI
from ldm_core.utils import get_actual_home, safe_extract

# Reference for reliable mocking in tests
exists_fn = os.path.exists

#: The release asset `--samples` downloads from ldm-cx-samples.
SAMPLES_ASSET = "ldm-cx-samples.ldmp"
#: LDM-#2491: which release `samples_latest.ldmp` came from, and its digest.
SAMPLES_CACHE_STATE = "samples_latest.json"


def _read_json(path):
    """A JSON object from `path`, or {} when absent or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


#: How long a second LDM process waits for another preparing the samples
#: cache: a download is ~50MB+ and its extraction follows.
SAMPLES_LOCK_WAIT_SECONDS = 900


def _samples_cache_lock(cache_dir, wait_seconds=SAMPLES_LOCK_WAIT_SECONDS):
    """Hold the samples cache for one process, or None on timeout (LDM-#2576).

    Two `ldm init --samples` at once shared fixed scratch paths
    (`temp_extract_samples`, `<destination>.partial`) and each began by
    deleting them, so one deleted the other's extraction mid-way. A waiting
    lock serialises the download and extraction; the second run then finds
    the pack in place and uses it.
    """
    from ldm_core.utils import FileLock

    lock = FileLock(Path(cache_dir) / ".samples.lock")
    try:
        lock.acquire(retries=1)
        return lock
    except RuntimeError:
        pass
    UI.info("Waiting for another LDM process to finish preparing the sample pack...")
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            lock.acquire(retries=1)
            return lock
        except RuntimeError:
            time.sleep(1)
    return None


def samples_package_file(samples_root):
    """Where the extracted pack at `samples_root` records its origin.

    LDM-#2492: a sibling, not a child. `sync_samples` copies everything under
    the samples root into the project, so the manifest cannot live there.
    """
    samples_root = Path(samples_root)
    return samples_root.with_name(f"{samples_root.name}.package.json")


def read_samples_package(samples_root):
    """`{"release_tag": ..., "manifest": {...}}` for an extracted pack, or {}."""
    return _read_json(samples_package_file(samples_root))


def read_samples_manifest(samples_root):
    """The package manifest of the samples at `samples_root`, or {}.

    LDM-#2492. The manifest recorded beside an extracted pack. A samples root
    with none -- `LDM_SAMPLES_PATH`, a source checkout, or a pack extracted
    before LDM-#2492 -- falls back to a `meta` inside it, read as the JSON a
    package manifest is.
    """
    recorded = read_samples_package(samples_root).get("manifest")
    if isinstance(recorded, dict):
        return recorded
    return _read_json(Path(samples_root) / "meta")


class AssetService:
    """Specialized service for 'Offline First' asset management (Seeds, Samples)."""

    def __init__(self, manager=None):
        self.manager = manager

    def _fetch_seed(self, tag, db_type, search_mode, paths, assume_yes=False):  # noqa: C901, PLR0911, PLR0912, PLR0915
        """Discovers and downloads a pre-warmed seed from GitHub Releases with Offline-First logic."""
        from ldm_core.constants import SEED_VERSION

        tag_name = "seeded-states"
        seed_filename = f"seeded-{tag}-{db_type}-{search_mode}-v{SEED_VERSION}.tar.gz"
        repo_url = GITHUB_REPO_URL
        download_url = f"{repo_url}/releases/download/{tag_name}/{seed_filename}"

        # LDM-#2164: the mode is part of the NAME, and only `-shared-` has ever
        # been published -- 21 assets on the `seeded-states` release, none of
        # them sidecar. So `--sidecar` asked for a file that does not exist and
        # was told "No seed found for tag", which reads as "this tag has no
        # seed" and is not what happened. The project then built its schema
        # from scratch.
        #
        # Who this reaches is narrower than it first looks, and the original
        # issue overstated it. `_ensure_seeded` derives the seed's mode from
        # `args.sidecar` and the tag age (below), NOT from the mode the project
        # resolves to -- so a no-flag project on a current tag asks for the
        # shared name and finds it, even though it will run sidecar. Only an
        # explicit `--sidecar`, or a pre-2025 tag, reaches the missing name.
        #
        # No timing is quoted here deliberately. The 9m57s and 9m31s originally
        # cited were measured on runs that DID bootstrap from the shared seed
        # (`Seed cached: seeded-2026.q3.7-postgresql-shared-v2.tar.gz`), on a
        # Windows host with Docker Desktop allocated 7.6 GB; the 2m37s was a
        # different machine. They measure the host, not this defect, and the
        # cost of a missing seed on a like-for-like host has not been measured.
        #
        # The shared seed works in a sidecar project -- four of them on that
        # machine took it and booted normally -- and LDM already strips search
        # settings that do not match the resolved mode (LDM-#1773/#1786). So
        # the fallback is to the variant that exists rather than to no seed at
        # all. The mode-specific name is still tried first, so publishing
        # sidecar seeds later needs no change here.
        fallback_filename = f"seeded-{tag}-{db_type}-shared-v{SEED_VERSION}.tar.gz"
        seed_candidates = [seed_filename]
        if fallback_filename != seed_filename:
            seed_candidates.append(fallback_filename)

        UI.detail(
            f"Checking for pre-warmed seed: {UI.CYAN}{seed_filename}{UI.COLOR_OFF}"
        )

        # LDM-#2382: seeds are public release assets, so the download carries
        # no credential. The API lookup in _resolve_seed_url adds one only if
        # GitHub rate-limits it.
        headers: dict[str, str] = {}

        actual_home = get_actual_home()
        cache_dir = actual_home / ".ldm" / "seeds"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached_seed = cache_dir / seed_filename

        # A seed cached under either name is still a seed. Without this, a
        # machine that had already downloaded the shared variant would
        # re-resolve and re-download it under the sidecar name.
        for candidate in seed_candidates:
            if os.path.exists(cache_dir / candidate):
                seed_filename = candidate
                cached_seed = cache_dir / candidate
                download_url = f"{repo_url}/releases/download/{tag_name}/{candidate}"
                break

        tmp_path = None
        if os.path.exists(cached_seed):
            UI.detail(f"Using cached seed: {seed_filename}")
            tmp_path = cached_seed
        else:
            # LDM-#1534: establish that a seed EXISTS before asking whether to
            # download it. The prompt used to come first and the HEAD/API
            # lookup after, so a tag with no published seed produced a question
            # whose answer could not change anything -- "y" and "n" both ended
            # at "No seed found for tag", one of them after a pointless round
            # trip. Same reasoning as LDM-#1074 in _ensure_seeded below, which
            # skips the lookup for nightly/master rather than prompting for a
            # seed that can never exist.
            resolved_url = None
            for candidate in seed_candidates:
                candidate_url = f"{repo_url}/releases/download/{tag_name}/{candidate}"
                resolved_url = self._resolve_seed_url(
                    candidate_url,
                    tag,
                    tag_name,
                    candidate,
                    headers,
                    warn=(candidate == seed_candidates[-1]),
                )
                if resolved_url:
                    if candidate != seed_filename:
                        UI.detail(
                            f"No '{search_mode}' seed is published for {tag}; "
                            f"using the shared one, which carries the same "
                            f"database and OSGi state (LDM-#2164)."
                        )
                    seed_filename = candidate
                    cached_seed = cache_dir / candidate
                    break
            if not resolved_url:
                return False
            download_url = resolved_url

            # LDM-#1535: quickstart declares the answer rather than asking it.
            # Bootstrapping a known accelerator with one command is the whole
            # contract; a seed for a project that has no database is not a
            # decision the user is being asked to weigh in on.
            #
            # Ordered after the #1534 resolution deliberately: assume_yes
            # declares the ANSWER, it does not assert the seed exists. A
            # declared yes for a seed that was never published must still stop
            # here rather than proceed to a download that cannot happen.
            if not assume_yes and not UI.confirm(
                f"Project seed not found in cache. Download pre-warmed {tag} seed?",
                "Y",
            ):
                return False

            try:
                temp_download = cache_dir / f"{seed_filename}.download"
                try:
                    response = requests.get(
                        download_url, headers=headers, stream=True, timeout=30
                    )
                    response.raise_for_status()
                    total_size = int(response.headers.get("content-length", 0))

                    downloaded = 0
                    from ldm_core.utils import Benchmarker

                    with Benchmarker.measure_download():
                        with open(temp_download, "wb") as f:
                            for chunk in response.iter_content(chunk_size=8192 * 1024):
                                if chunk:
                                    f.write(chunk)
                                    downloaded += len(chunk)
                                    if total_size:
                                        percent = int((downloaded / total_size) * 100)
                                        sys.stdout.write(
                                            f"\rDownloading: [{percent}%] {UI.format_size(downloaded)} / {UI.format_size(total_size)}"
                                        )
                                        sys.stdout.flush()
                    print()
                    shutil.move(str(temp_download), str(cached_seed))
                    tmp_path = cached_seed
                    UI.success(f"Seed cached: {seed_filename}")
                except Exception as e:
                    if temp_download.exists():
                        temp_download.unlink()
                    UI.warning(f"Seed download failed: {e}")
                    return False
            except Exception as e:
                UI.warning(f"LDM is working offline or seed is unreachable ({e})")
                return False

        if not tmp_path or not tmp_path.exists():
            return False

        try:
            handler = self.manager.snapshot
            self.manager.verify_runtime_environment(paths)

            if getattr(self.manager.args, "no_osgi_seed", False):
                UI.debug("User opted out of OSGi state seeding.")

            UI.detail("Bootstrapping project from seed...")
            # LDM-#1322: SnapshotService COMPOSES its sub-services
            # (self.archive = ArchiveSnapshotService(self)) rather than
            # inheriting them, and _extract_snapshot_archive is defined only on
            # ArchiveSnapshotService. Calling it on the parent raised
            # AttributeError unconditionally -- there is no __getattr__
            # fallback -- so seeding could never succeed. Every `ldm init`
            # downloaded the ~1GB seed, failed to extract it, fell back to a
            # vanilla initialization, and still reported that seeding had saved
            # the user 14 minutes.
            # LDM-#2764: the seed's tag, so the OSGi state is checked against
            # the image this project will run, not `latest`.
            handler.archive._extract_snapshot_archive(
                tmp_path, paths, meta_defaults={"tag": tag}
            )

            success_msg = "Project bootstrapped from seed."
            if getattr(handler.volumes, "osgi_state_discarded", False):
                success_msg = (
                    "Project bootstrapped from seed (database only; Liferay "
                    "rebuilds the OSGi state on first start)."
                )
            elif not getattr(self.manager.args, "no_osgi_seed", False):
                success_msg = "Project bootstrapped from seed (including OSGi state)."
            UI.success(success_msg)
            return True
        except (AttributeError, TypeError):
            # LDM-#1322: a programming error is not a runtime condition. The
            # handler below exists to tolerate a corrupt, truncated or
            # unreadable archive; absorbing a wrong method name into the same
            # warning is what let this survive undetected. Re-raise so it fails
            # loudly and a test can catch it.
            raise
        except Exception as e:
            UI.warning(f"Failed to extract bootstrap seed: {e}")
            UI.detail("Continuing with fresh/vanilla initialization...")
            UI.interruptible_pause(5, "Press CTRL+C to cancel ")
            # LDM-#1322: False, not True. The caller in pipelines/run.py reads
            # this return value as "the project WAS seeded":
            #
            #     if is_new_project and manager.assets._ensure_seeded(...):
            #         project_meta["seeded"] = "true"
            #
            # Returning True from the failure path marked an unseeded project
            # as seeded. It also printed a "saved you 14m 0s" claim, which
            # LDM-#1924 has since removed outright as unmeasured. The run still
            # continues -- the caller simply skips the seeded bookkeeping, and
            # the warning above already told the user what happened.
            return False

    def _resolve_seed_url(
        self, download_url, tag, tag_name, seed_filename, headers, warn=True
    ):
        """Return a usable download URL for the seed, or None if there is none.

        LDM-#1534: split out of _fetch_seed so that availability is settled
        BEFORE the user is asked to approve a download. Every failure path
        warns and returns None, and the caller does not prompt -- asking about
        a seed that cannot be fetched makes "y" and "n" reach the same place.

        Network failure returns None too: unreachable is indistinguishable from
        absent for the purpose of the question, and the caller has nothing to
        offer either way.
        """
        try:
            head_res = requests.head(download_url, allow_redirects=True, timeout=10)

            if head_res.status_code != 200:
                # LDM-#2347: github_get supplies the credential and retries
                # without it on a 401, which used to hide whether a seed
                # existed behind "Failed to fetch release info: HTTP 401".
                from ldm_core.utils import github_get

                public = {k: v for k, v in headers.items() if k != "Authorization"}
                api_url = f"{GITHUB_API_URL}/releases/tags/{tag_name}"
                api_res, _ = github_get(api_url, headers=public, timeout=10)

                if api_res.status_code != 200:
                    api_url = f"{GITHUB_API_URL}/releases"
                    api_res, _ = github_get(api_url, headers=public, timeout=10)

                if api_res.status_code == 200:
                    data = api_res.json()
                    releases = data if isinstance(data, list) else [data]
                    target_release = next(
                        (
                            r
                            for r in releases
                            if r.get("tag_name") == tag_name
                            or r.get("name") == tag_name
                        ),
                        None,
                    )
                    if target_release:
                        asset = next(
                            (
                                a
                                for a in target_release.get("assets", [])
                                if a.get("name") == seed_filename
                            ),
                            None,
                        )
                        if asset:
                            download_url = asset.get("browser_download_url")
                        else:
                            # LDM-#2164: only the LAST candidate announces
                            # absence. An earlier one failing means "not in
                            # this mode", which is not what the user needs to
                            # hear when the fallback is about to succeed.
                            if warn:
                                UI.warning(f"No seed found for tag: {tag}")
                            return None
                    else:
                        UI.warning(f"Release not found for tag: {tag_name}")
                        return None
                else:
                    UI.warning(
                        f"Failed to fetch release info: HTTP {api_res.status_code}"
                    )
                    return None
        except Exception as e:
            UI.warning(f"LDM is working offline or seed is unreachable ({e})")
            return None

        return download_url

    def _ensure_seeded(self, tag, db_type, paths):
        """Helper to ensure a project is bootstrapped from a seed if available and appropriate."""
        if getattr(self.manager.args, "no_seed", False) or getattr(
            self.manager.args, "vanilla", False
        ):
            return False

        # LDM-#1074: pre-warmed seeds are only ever generated for quarterly/
        # LTS tags (see scripts/get_release_tags.py, which drives
        # generate-seeded-states.yml) -- nightly/master builds change too
        # often for a seed to exist, so skip the lookup entirely instead of
        # prompting for, then failing to find, a seed that can never exist.
        # Same nightly/master detection ConfigResolutionStage._resolve_tag()
        # already uses upstream, rather than re-parsing the tag string.
        if getattr(self.manager.args, "nightly", False) or getattr(
            self.manager.args, "master", False
        ):
            UI.detail(
                "Skipping pre-warmed seed lookup for nightly/master builds -- "
                "these builds change too often for a seed to exist."
            )
            return False

        sidecar_flag = getattr(self.manager.args, "sidecar", False)
        search_mode = (
            "sidecar"
            if sidecar_flag or self.manager.parse_version(tag) < (2025, 1, 0)
            else "shared"
        )

        seed_start = time.time()
        if self._fetch_seed(tag, db_type or "hypersonic", search_mode, paths):
            if self.manager.verbose:
                duration_str = UI.format_duration(time.time() - seed_start)
                UI.debug(f"Seed fetch & extraction took: {duration_str}")
            return True
        return False

    def latest_samples_release_tag(self):
        """The tag `releases/latest` of ldm-cx-samples points at, or None.

        LDM-#2491. Read from the redirect GitHub answers with -- the way
        `utils.py` finds LDM's own latest release -- so it costs no API rate
        limit. None means unknown: offline, or GitHub did not answer as
        expected. Callers treat unknown as "keep what is cached".
        """
        try:
            response = requests.head(
                f"{CX_SAMPLES_REPO_URL}/releases/latest",
                headers={"User-Agent": "ldm-cli"},
                timeout=5,
                allow_redirects=False,
            )
        except Exception as e:
            UI.debug(f"Could not look up the latest samples release: {e}")
            return None
        location = str(response.headers.get("Location", "") or "")
        if response.status_code in (301, 302, 303, 307, 308) and (
            "/releases/tag/" in location
        ):
            return location.rsplit("/releases/tag/", maxsplit=1)[-1].strip("/") or None
        return None

    def samples_update_available(self, destination):
        """The newer release tag to refresh `destination` to, or None.

        LDM-#2491: None when the extracted pack is from the latest release,
        and when the latest release cannot be learned -- offline first, so a
        cache is never discarded for want of a network. An extraction that
        recorded no release (made before LDM-#2491) counts as out of date.
        """
        latest = self.latest_samples_release_tag()
        if not latest:
            return None
        recorded = read_samples_package(destination).get("release_tag")
        return None if recorded == latest else latest

    def _published_samples_sha256(self, base_url):
        """The digest in the release's `.sha256`, or None if there is none.

        Published checksum files may hold a bare digest with no filename, or
        `sha256sum` output; either way the digest is the first 64 hex
        characters.
        """
        try:
            response = requests.get(
                f"{base_url}/{SAMPLES_ASSET}.sha256",
                headers={"User-Agent": "ldm-cli"},
                timeout=15,
            )
            if response.status_code != 200:
                return None
            match = re.match(r"\s*([0-9a-fA-F]{64})", response.text or "")
        except Exception as e:
            UI.debug(f"Could not fetch the samples checksum: {e}")
            return None
        return match.group(1).lower() if match else None

    def _download_samples_pack(self, release_tag, cache_dir, cached_zip):
        """Downloads the pack into `cached_zip`, verified. True on success.

        The pack is fetched from the release `release_tag` names, so the pack
        and its checksum come from the same release even if `latest` moves
        meanwhile; with no tag known it falls back to `releases/latest`. On
        any failure `cached_zip` is left as it was.
        """
        if release_tag:
            base_url = f"{CX_SAMPLES_REPO_URL}/releases/download/{release_tag}"
        else:
            base_url = f"{CX_SAMPLES_REPO_URL}/releases/latest/download"
        url = f"{base_url}/{SAMPLES_ASSET}"
        partial = cache_dir / "samples_latest.ldmp.download"

        try:
            UI.debug(f"Attempting to download samples from: {url}")
            response = requests.get(
                url, headers={"User-Agent": "ldm-cli"}, timeout=15, stream=True
            )
            if response.status_code != 200:
                raise RuntimeError(f"HTTP {response.status_code}")

            from ldm_core.utils import Benchmarker

            with Benchmarker.measure_download():
                with open(partial, "wb") as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        f.write(chunk)
        except Exception as e:
            UI.warning(f"LDM is working offline or samples are unreachable ({e})")
            partial.unlink(missing_ok=True)
            return False

        from ldm_core.utils import calculate_sha256

        actual = calculate_sha256(partial)
        expected = self._published_samples_sha256(base_url)
        if expected is None:
            UI.warning(
                f"No published checksum ({SAMPLES_ASSET}.sha256) could be read, "
                "so the sample pack was not verified."
            )
        elif actual != expected:
            partial.unlink(missing_ok=True)
            UI.error(
                "Integrity check failed for the downloaded sample pack.\n"
                f"Expected: {expected}\n"
                f"Actual:   {actual}"
            )
            return False

        shutil.move(str(partial), str(cached_zip))
        _write_json(
            cache_dir / SAMPLES_CACHE_STATE,
            {"release_tag": release_tag, "sha256": actual},
        )
        UI.success(
            f"Samples cached: {cached_zip.name}"
            + (f" ({release_tag})" if release_tag else "")
        )
        return True

    def download_samples(self, version, destination, release_tag=None):
        """Downloads and extracts the samples pack, offline first.

        LDM-#2491: the cached pack is reused only while it is from the latest
        release; when `releases/latest` has moved it is downloaded again, and
        verified against the release's `.sha256`. With no network the cached
        pack is used as it is. `release_tag` is the latest tag when the caller
        has already looked it up.

        LDM-#2492: the package manifest (`meta`, JSON) is kept beside the
        extracted files, never inside them -- `sync_samples` copies the whole
        extracted tree into the project.
        """
        cache_dir = get_actual_home() / ".ldm" / "references" / "samples"
        cache_dir.mkdir(parents=True, exist_ok=True)
        lock = _samples_cache_lock(cache_dir)
        if lock is None:
            UI.error("Timed out waiting for another LDM process preparing samples.")
            return False
        try:
            return self._prepare_samples(cache_dir, destination, release_tag)
        finally:
            lock.release()

    def _prepare_samples(self, cache_dir, destination, release_tag):
        """`download_samples`, run while holding the samples cache lock."""
        import tarfile

        cached_zip = cache_dir / "samples_latest.ldmp"

        latest = release_tag or self.latest_samples_release_tag()
        cached_tag = _read_json(cache_dir / SAMPLES_CACHE_STATE).get("release_tag")
        has_cache = os.path.exists(cached_zip)

        if has_cache and (not latest or cached_tag == latest):
            UI.detail(f"Using cached samples: {cached_zip.name}")
        elif not self._download_samples_pack(latest, cache_dir, cached_zip):
            if not has_cache:
                UI.error(
                    "The '--samples' workflow requires a download if assets are not cached."
                )
                return False
            UI.warning(f"Keeping the cached sample pack: {cached_zip.name}")
        pack_tag = _read_json(cache_dir / SAMPLES_CACHE_STATE).get("release_tag")

        # LDM-#2576: a run that waited for the lock may find the release it
        # was about to install already in place. Extracting it again would
        # delete the tree the other run is about to copy from.
        installed = _read_json(samples_package_file(destination)).get("release_tag")
        if pack_tag and installed == pack_tag and Path(destination).is_dir():
            UI.detail(f"Sample pack {pack_tag} is already extracted.")
            return True

        extract_temp = cache_dir / "temp_extract_samples"
        staged = destination.with_name(f"{destination.name}.partial")
        try:
            UI.detail("Extracting samples...")
            for scratch in (extract_temp, staged):
                if scratch.exists():
                    shutil.rmtree(scratch)
            extract_temp.mkdir(parents=True)
            staged.mkdir(parents=True)

            # Step 1: Extract the outer .ldmp package
            with tarfile.open(cached_zip, "r:gz") as tar_ref:
                safe_extract(tar_ref, extract_temp)

            files_tar = extract_temp / "files.tar.gz"
            if not files_tar.exists():
                raise FileNotFoundError("files.tar.gz not found inside .ldmp package")

            # Step 2: Extract the inner assets. Into a fresh directory that
            # then replaces the old one, so a refreshed pack leaves nothing of
            # the previous release behind and a failure leaves it intact.
            with tarfile.open(files_tar, "r:gz") as inner_tar:
                safe_extract(inner_tar, staged)

            manifest = _read_json(extract_temp / "meta")
            if destination.exists():
                shutil.rmtree(destination)
            staged.rename(destination)
            _write_json(
                samples_package_file(destination),
                {"release_tag": pack_tag, "manifest": manifest},
            )

            UI.success("Sample pack ready.")
            return True
        except Exception as e:
            UI.error(f"Failed to extract samples: {e}")
            return False
        finally:
            for scratch in (extract_temp, staged):
                if scratch.exists():
                    shutil.rmtree(scratch, ignore_errors=True)

    def prompt_for_tag(self):
        """Prompts the user to select or enter a Liferay tag."""
        from ldm_core.constants import API_BASE_DXP
        from ldm_core.utils import discover_latest_tag

        UI.detail("Discovering default Liferay tag...")
        default_tag = (
            discover_latest_tag(
                API_BASE_DXP,
                release_type="lts",
                verbose=self.manager.verbose if self.manager else False,
            )
            or FALLBACK_LIFERAY_TAG
        )

        ans = UI.ask(
            "Release type (lts|u|qr|nightly|master|latest), prefix, or specific tag",
            default_tag,
        )

        if ans == default_tag:
            return default_tag
        if ans.lower() in ["any", "latest", "u", "lts", "qr", "nightly", "master"]:
            release_type = "any" if ans.lower() == "latest" else ans.lower()
            resolved = discover_latest_tag(
                API_BASE_DXP,
                release_type=release_type,
                verbose=self.manager.verbose if self.manager else False,
            )
            if not resolved:
                UI.die(f"Could not find any tags for release type: {ans}")
            return resolved
        return ans

    def cmd_list_seeds(self):
        """Fetches and displays the list of available pre-warmed database seeds."""
        url = f"{GITHUB_API_URL}/releases/tags/seeded-states"
        UI.detail("Querying GitHub for available seeds...")

        try:
            response = requests.get(url, headers={"User-Agent": "ldm-cli"}, timeout=10)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as e:
            UI.error(f"Failed to fetch available seeds from GitHub: {e}")
            return False

        assets = data.get("assets", [])
        if not assets:
            UI.warning("No pre-warmed seeds found.")
            return True

        import re

        tags = set()
        for asset in assets:
            name = asset.get("name", "")
            match = re.search(r"^seeded-(.*?)-(?:postgresql|mysql|hypersonic)-", name)
            if match:
                tags.add(match.group(1))

        if not tags:
            UI.warning("No valid seed packages found.")
            return True

        UI.success("\nAvailable Pre-Warmed Liferay Seeds:")
        for tag in sorted(tags, reverse=True):
            UI.detail(f"  • {tag}")

        return True
