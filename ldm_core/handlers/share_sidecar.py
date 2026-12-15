"""Which gateway variable the lfr-tunnel-docker sidecar gets (LDM-#2536).

The published image has no gateway built in (its build sets no
DefaultServerURL), so a sidecar given none exits with "No tunnel server
configured". Until now LDM always gave it `LFT_CLIENT_SERVER`, which PINS the
client: no region election and no failover.

`LFT_CLIENT_BOOTSTRAP` names the gateway to start from and keeps both. The
first image that reads it is `lfr-tunnel:v1.52.12` -- confirmed with the
lfr-tunnel maintainers on 2026-11-25; v1.52.11 ignores it and would exit with
no gateway. From v1.52.12 the client refuses `LFT_CLIENT_BOOTSTRAP` together
with any pinning variable, so exactly one is ever set.

**An unparseable tag keeps `LFT_CLIENT_SERVER`.** That covers `:latest` (the
default image), an untagged name and a digest. `:latest` follows the newest
release, but nothing at compose time says which release that is: the compose
file is written before the image is pulled, and `pull_policy: always` can
replace a local copy with a newer one -- or a mirror can serve an older one.
`LFT_CLIENT_SERVER` works on every image; `LFT_CLIENT_BOOTSTRAP` on an older
one does not start.

**LDM-#2542: `:latest` is resolved by probing the image.** `ldm share start`
runs the image's own `-version` before it regenerates the compose file, and
records the answer beside the image it came from (`SHARE_IMAGE_VERSION_KEY`,
`SHARE_IMAGE_PROBED_KEY`). That probe reads the local copy; `pull_policy:
always` can only replace it with the registry's newer one, so a version that
reads bootstrap stays one that does. The record applies only while the image
is the one probed: a different `--share-image` falls back to its tag.
"""

from __future__ import annotations

import re

from ldm_core.utils import version_to_tuple

#: The first lfr-tunnel image that reads LFT_CLIENT_BOOTSTRAP.
MIN_BOOTSTRAP_IMAGE_VERSION = "1.52.12"

#: Project meta: the version `share start` probed, and the image it probed.
SHARE_IMAGE_VERSION_KEY = "share_image_version"
SHARE_IMAGE_PROBED_KEY = "share_image_probed"

_TAG_VERSION = re.compile(r"^v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)$")


def image_tag_version(image: str | None) -> str | None:
    """The release an image reference names by its tag, or None.

    ``peterjrichards/lfr-tunnel:v1.52.12`` gives ``1.52.12``. None for
    ``:latest``, no tag, a digest (``@sha256:...``), or any tag that is not a
    version. A registry port (``host:5000/img``) is not a tag: the tag is only
    what follows the last ``:`` after the last ``/``.
    """
    if not isinstance(image, str) or not image.strip() or "@" in image:
        return None
    last = image.strip().rsplit("/", 1)[-1]
    if ":" not in last:
        return None
    match = _TAG_VERSION.match(last.rsplit(":", 1)[1])
    return match.group(1) if match else None


def image_version(image: str | None, meta: dict | None = None) -> str | None:
    """The release ``image`` is known to be: its tag, else a probe of it.

    A tag that names a version wins. Otherwise the version `share start`
    probed is used, but only when it was probed from this same image.
    """
    tagged = image_tag_version(image)
    if tagged:
        return tagged
    meta = meta or {}
    probed = meta.get(SHARE_IMAGE_VERSION_KEY)
    if probed and image and meta.get(SHARE_IMAGE_PROBED_KEY) == image:
        return str(probed)
    return None


def image_reads_bootstrap(image: str | None, meta: dict | None = None) -> bool:
    """True when ``image`` is known to read LFT_CLIENT_BOOTSTRAP."""
    version = image_version(image, meta)
    if not version:
        return False
    return version_to_tuple(version) >= version_to_tuple(MIN_BOOTSTRAP_IMAGE_VERSION)


def sidecar_gateway_env(
    image: str | None, gateway_url: str, pinned: bool, meta: dict | None = None
) -> str:
    """The one gateway variable for the sidecar's environment.

    ``pinned`` means the user asked for this gateway (a pin variable in LDM's
    environment, or a known gateway named on this invocation) -- that stays a
    pin on every image. Otherwise an image known to read it gets
    ``LFT_CLIENT_BOOTSTRAP``, and everything else ``LFT_CLIENT_SERVER``.
    """
    if not pinned and image_reads_bootstrap(image, meta):
        return f"LFT_CLIENT_BOOTSTRAP={gateway_url}"
    return f"LFT_CLIENT_SERVER={gateway_url}"


def record_probed_image_version(
    meta: dict, image: str | None, version: str | None
) -> None:
    """Record what `share start` probed ``image`` to be, or forget it.

    A failed probe clears any earlier record rather than leaving a version
    that may belong to a different copy of the image.
    """
    if image and version:
        meta[SHARE_IMAGE_VERSION_KEY] = version
        meta[SHARE_IMAGE_PROBED_KEY] = image
    else:
        meta.pop(SHARE_IMAGE_VERSION_KEY, None)
        meta.pop(SHARE_IMAGE_PROBED_KEY, None)
