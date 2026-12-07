#!/usr/bin/env python3
"""Fixtures and checks for the first-boot hold-back, shared by both verify scripts.

LDM-#2610. AICA's quickstart package carries a batch client extension, a site
initializer, fragment collections and `.ldm/fragment-overrides.json`. What
happens to those on a project's first boot is host-side LDM code -- moving
zips into and out of `.ldm/deferred-*`, packing them, restoring them, and
deploying them in order once the portal is ready -- so it is exactly the code
that can break on one OS and not another. Before this, neither verify script
exercised any of it.

What is checked here is LDM's side only. Whether Liferay then imports the
batch, builds the site or applies the override is the same on every OS, needs
a licensed DXP to observe on the page, and depends on durations this suite
does not own; `scripts/fragment_override_harness.py` checks that in CI, on
Linux, and the ldm-cx-samples CI boots check the rest.

One file for both halves, as `check_cx_fixture_realism.py` is, so the `.sh`
and `.ps1` cannot drift apart (LDM-#1982).

Usage:
    first_boot_fixtures.py build <project_dir>
    first_boot_fixtures.py check-package <file.ldmp>
    first_boot_fixtures.py check-import <project_dir>
    first_boot_fixtures.py check-boot <project_dir> <run_output_file>
    first_boot_fixtures.py check-log <portal_log_file>

Each check prints one `OK:` line per assertion that held and one `ERROR:` line
per one that did not, and exits 1 if any failed.
"""

from __future__ import annotations

import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The site initializer and the overrides come from the CI harness, whose
# schema was measured on a live DXP (LDM-#1729, LDM-#1745). Reused, not copied,
# so a fix to one is a fix to both.
import fragment_override_harness as harness

BATCH_NAME = "ldm-verify-batch"
SITE_INITIALIZER_NAME = harness.CX_NAME
FRAGMENTS_NAME = "ldm-verify-fragments"
OVERRIDES_REL = ".ldm/fragment-overrides.json"

STATIC_NAME = "ldm-verify-static"
STATIC_ZIP = f"{STATIC_NAME}.zip"
STATIC_BSN = STATIC_NAME.replace("-", "")
# A factory instance of the configuration a client extension's OAuth2
# application uses. Interpolated values in it make Liferay's
# InterpolationConfigurationPlugin log a line naming this PID when it applies
# the file -- the only log of a `.config` being read. Observed on DXP
# 2026.q1.7-lts for the batch fixture's own OAuth2 configuration.
CONFIG_PID = (
    "com.liferay.oauth2.provider.configuration."
    "OAuth2ProviderApplicationHeadlessServerConfiguration~ldm-verify-config"
)
CONFIG_REL = f"osgi/configs/{CONFIG_PID}.config"

BATCH_ZIP = f"{BATCH_NAME}.zip"
SITE_INITIALIZER_ZIP = f"{SITE_INITIALIZER_NAME}.zip"
FRAGMENTS_ZIP = f"{FRAGMENTS_NAME}.zip"

# What `deploy_pending` prints (ldm_core/workspace/site_initializers.py), in
# the order it must print them: batch first so the objects get their REST
# endpoints (LDM-#2614), fragment collections next so the initializer's pages
# can use them (LDM-#2619), the initializer last.
DEPLOY_LINES = (
    (
        "Deploying batch client extension(s) held back from the first boot:",
        BATCH_ZIP,
    ),
    (
        "Deploying fragment collection(s) held back from the first boot:",
        FRAGMENTS_ZIP,
    ),
    (
        "Deploying site initializer(s) held back from the first boot:",
        SITE_INITIALIZER_ZIP,
    ),
)

# Distinct from the site initializer's own collection, so the two imports
# cannot be mistaken for each other in the portal log.
DEPLOY_COLLECTION_KEY = "ldm-verify-deploy-collection"
DEPLOY_FRAGMENT_KEY = "ldm-verify-deploy-fragment"


def build_batch(target: Path) -> Path:
    """A built batch extension, laid out as AICA's is.

    `ai-commerce-accelerator-batch.zip` carries `LCP.json` (kind Job), the
    `<name>.client-extension-config.json`, `WEB-INF/liferay-plugin-package.properties`
    with `Liferay-Client-Extension-Batch=batch/`, and the data files -- no
    Dockerfile. One data file importing a single language key: the smallest
    import that still runs a real batch task, and one that touches nothing
    else in the portal. Its shape is the language batches liferay-fragments
    ships (`pulse-language-batch-cx.zip`).
    """
    ext_id = BATCH_NAME.replace("-", "")
    oauth_erc = f"{BATCH_NAME}-oauth-application-headless-server"
    lcp = {
        "cpu": 0.2,
        "env": {
            "LIFERAY_BATCH_OAUTH_APP_ERC": oauth_erc,
            "LIFERAY_ROUTES_CLIENT_EXTENSION": "/etc/liferay/lxc/ext-init-metadata",
            "LIFERAY_ROUTES_DXP": "/etc/liferay/lxc/dxp-metadata",
        },
        "environments": {"infra": {"deploy": False}},
        "id": ext_id,
        "kind": "Job",
        "memory": 300,
        "scale": 1,
    }
    config = {
        f"com.liferay.oauth2.provider.configuration.OAuth2ProviderApplicationHeadlessServerConfiguration~{oauth_erc}": {
            ".serviceAddress": "localhost:8080",
            ".serviceScheme": "http",
            ":configurator:policy": "force",
            "baseURL": f"${{portalURL}}/o/{BATCH_NAME}",
            "description": "",
            "dxp.lxc.liferay.com.virtualInstanceId": "default",
            "homePageURL": "$[conf:.serviceScheme]://$[conf:.serviceAddress]",
            "name": "LDM Verify Batch OAuth Application Headless Server",
            "projectId": ext_id,
            "projectName": BATCH_NAME,
            "properties": [],
            "scopes": [
                "Liferay.Headless.Batch.Engine.everything",
                "Liferay.Message.Admin.REST.everything",
            ],
            "sourceCodeURL": "",
            "type": "oAuthApplicationHeadlessServer",
            "typeSettings": [
                ".serviceAddress=localhost:8080",
                ".serviceScheme=http",
            ],
            "webContextPath": f"/{BATCH_NAME}",
        }
    }
    data = {
        "configuration": {
            "className": "com.liferay.portal.language.rest.dto.v1_0.Message",
            "parameters": {
                "containsHeaders": "true",
                "importStrategy": "ON_ERROR_CONTINUE",
                "updateStrategy": "UPDATE",
            },
            "taskItemDelegateName": "DEFAULT",
        },
        "items": [
            {
                "key": "ldm.verify.first-boot",
                "languageId": "en_US",
                "value": "LDM first-boot verification",
            }
        ],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("LCP.json", json.dumps(lcp, indent=2))
        archive.writestr(
            f"{BATCH_NAME}.client-extension-config.json", json.dumps(config, indent=2)
        )
        archive.writestr(
            "WEB-INF/liferay-plugin-package.properties",
            f"Bundle-SymbolicName={ext_id}\n"
            "Liferay-Client-Extension-Batch=batch/\n"
            "module-group-id=liferay\n"
            f"name={BATCH_NAME}\n",
        )
        archive.writestr(
            "batch/01-ldm-verify-language.batch-engine-data.json",
            json.dumps(data, indent=2),
        )
    return target


def build_fragment_collection(target: Path) -> Path:
    """A fragment-collection export, laid out as liferay-fragments' are.

    `<collection>/collection.json`, `<collection>/<fragment>/fragment.json`
    plus its files, and `liferay-deploy-fragments.json` at the root -- the
    shape of `content-pre2026q1-min.zip`, which Liferay's
    `FragmentFileInstaller` takes from `deploy/`.
    """
    collection = DEPLOY_COLLECTION_KEY
    fragment = f"{collection}/{DEPLOY_FRAGMENT_KEY}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            f"{collection}/collection.json",
            json.dumps({"description": "", "name": "LDM Verify Deploy"}, indent=2),
        )
        archive.writestr(
            f"{fragment}/fragment.json",
            json.dumps(
                {
                    "cssPath": "index.css",
                    "htmlPath": "index.html",
                    "jsPath": "index.js",
                    "name": "LDM Verify Deploy Fragment",
                    "type": "component",
                },
                indent=2,
            ),
        )
        archive.writestr(
            f"{fragment}/index.html", '<div class="ldm-verify-deploy">LDM</div>\n'
        )
        archive.writestr(f"{fragment}/index.css", ".ldm-verify-deploy {}\n")
        archive.writestr(f"{fragment}/index.js", "")
        archive.writestr(
            "liferay-deploy-fragments.json",
            json.dumps({"companyWebId": "liferay.com"}, indent=2),
        )
    return target


def build_static(target: Path) -> Path:
    """A built static (frontend) extension, laid out as AICA's is.

    `ai-commerce-accelerator-frontend.zip` carries `static/`, the
    `CETConfiguration` JSON, `LCP.json` and `WEB-INF/liferay-plugin-package.properties`
    with `Liferay-Client-Extension-Frontend=static/`. The LCP.json is the stock
    static shape -- a CDN load balancer and no ports -- because a declared port
    brings an extension's container back (LDM-#2607). Liferay registers it as
    a bundle and logs `STARTED ldmverifystatic_<version>`.
    """
    config = {
        f"com.liferay.client.extension.type.configuration.CETConfiguration~{STATIC_NAME}-global-css": {
            ":configurator:policy": "force",
            "baseURL": f"${{portalURL}}/o/{STATIC_NAME}",
            "description": "",
            "dxp.lxc.liferay.com.virtualInstanceId": "default",
            "name": "LDM Verify Static Global CSS",
            "projectId": STATIC_BSN,
            "projectName": STATIC_NAME,
            "properties": [],
            "sourceCodeURL": "",
            "type": "globalCSS",
            "typeSettings": [f"url={STATIC_NAME}.css"],
            "webContextPath": f"/{STATIC_NAME}",
        }
    }
    lcp = {
        "cpu": 0.05,
        "environments": {"infra": {"deploy": False}},
        "id": STATIC_BSN,
        "kind": "Deployment",
        "loadBalancer": {"cdn": True, "targetPort": 80},
        "memory": 50,
        "scale": 1,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"static/{STATIC_NAME}.css", ".ldm-verify-static {}\n")
        archive.writestr(
            f"{STATIC_NAME}.client-extension-config.json", json.dumps(config, indent=2)
        )
        archive.writestr("LCP.json", json.dumps(lcp, indent=2))
        archive.writestr(
            "WEB-INF/liferay-plugin-package.properties",
            f"Bundle-SymbolicName={STATIC_BSN}\n"
            "Liferay-Client-Extension-Frontend=static/\n"
            "module-group-id=liferay\n"
            f"name={STATIC_NAME}\n",
        )
    return target


def build_config(target: Path) -> Path:
    """A `.config` whose application Liferay logs (see CONFIG_PID)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        '.serviceAddress="localhost:8080"\n'
        '.serviceScheme="http"\n'
        'baseURL="http://localhost:8080/o/ldm-verify-config"\n'
        'dxp.lxc.liferay.com.virtualInstanceId="default"\n'
        'homePageURL="$[conf:.serviceScheme]://$[conf:.serviceAddress]"\n'
        'name="LDM Verify Config"\n'
        'projectId="ldmverifyconfig"\n'
        'projectName="ldm-verify-config"\n'
        'scopes=["Liferay.Headless.Admin.User.everything"]\n'
        'type="oAuthApplicationHeadlessServer"\n',
        encoding="utf-8",
    )
    return target


def build(project_dir: Path) -> None:
    """Write all four fixtures into a project, where a user's would be."""
    cx_dir = project_dir / "osgi" / "client-extensions"
    build_batch(cx_dir / BATCH_ZIP)

    scratch = project_dir / ".ldm-verify-fixture"
    content = harness.build_site_initializer(scratch)
    harness.package_site_initializer(content, cx_dir / SITE_INITIALIZER_ZIP)
    for path in sorted(scratch.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    scratch.rmdir()

    build_fragment_collection(project_dir / "deploy" / FRAGMENTS_ZIP)
    harness.build_overrides(project_dir / OVERRIDES_REL)
    build_static(cx_dir / STATIC_ZIP)
    build_config(project_dir / CONFIG_REL)


class Report:
    def __init__(self) -> None:
        self.failed = False

    def ok(self, text: str) -> None:
        print(f"OK: {text}")

    def error(self, text: str) -> None:
        print(f"ERROR: {text}")
        self.failed = True

    def check(self, condition: bool, ok: str, error: str) -> None:
        if condition:
            self.ok(ok)
        else:
            self.error(error)


def payload_names(package: Path) -> list[str]:
    """Every member name in the package's `files.tar.gz`, streamed."""
    with tarfile.open(package, mode="r|gz") as tar:
        for member in tar:
            if member.isfile() and member.name.removeprefix("./") == "files.tar.gz":
                handle = tar.extractfile(member)
                if handle is None:
                    break
                with tarfile.open(fileobj=handle, mode="r|gz") as payload:
                    return [m.name.removeprefix("./") for m in payload]
    raise ValueError(f"{package} has no top-level files.tar.gz")


def check_package(package: Path) -> Report:
    """The package carries every fixture, and the overrides exactly once."""
    report = Report()
    try:
        names = payload_names(package)
    except (OSError, tarfile.TarError, EOFError, ValueError) as exc:
        report.error(f"cannot read {package}: {exc}")
        return report

    def carried(name: str) -> bool:
        return any(n.endswith("/" + name) or n == name for n in names)

    for zip_name in (BATCH_ZIP, SITE_INITIALIZER_ZIP):
        report.check(
            carried(zip_name),
            f"the package carries {zip_name}",
            f"the package does not carry {zip_name}, so an import of it has no "
            "client extension to hold back",
        )
    report.check(
        f"deploy/{FRAGMENTS_ZIP}" in names,
        f"the package carries deploy/{FRAGMENTS_ZIP}",
        f"the package does not carry deploy/{FRAGMENTS_ZIP} (LDM-#2619)",
    )
    for zip_name in (STATIC_ZIP,):
        report.check(
            carried(zip_name),
            f"the package carries {zip_name}",
            f"the package does not carry {zip_name}",
        )
    report.check(
        CONFIG_REL in names,
        f"the package carries {CONFIG_REL}",
        f"the package does not carry {CONFIG_REL}",
    )
    count = names.count(OVERRIDES_REL)
    report.check(
        count == 1,
        f"the package carries {OVERRIDES_REL} once",
        f"the package carries {OVERRIDES_REL} {count} time(s), not once (LDM-#2608)",
    )
    return report


def _positions(output: str) -> list[int]:
    found = []
    for heading, zip_name in DEPLOY_LINES:
        pos = -1
        for line_start, line in _lines_with_offsets(output):
            if heading in line and zip_name in line:
                pos = line_start
                break
        found.append(pos)
    return found


def _lines_with_offsets(text: str):
    offset = 0
    for line in text.splitlines(keepends=True):
        yield offset, line
        offset += len(line)


def check_import(project_dir: Path) -> Report:
    """Straight after `ldm import --no-run`: the copy is marked for a first boot.

    LDM-#2639: a local `.ldmp` import set none of these, so the first boot
    held back nothing from `deploy/`. Checked here, before the boot, because
    after it "the marker was cleared" cannot tell a cleared marker from one
    that was never set -- the first experiment passed that check vacuously.
    """
    report = Report()
    try:
        meta = json.loads((project_dir / "meta").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.error(f"cannot read {project_dir}/meta: {exc}")
        return report
    for key in ("first_boot_pending", "restored_from_package"):
        report.check(
            str(meta.get(key, "")).lower() == "true",
            f"the import marked the project {key}",
            f"the import did not set {key} (LDM-#2639), so the first boot will "
            "not hold back the package's deploy/ fragment collections",
        )
    parked = project_dir / ".ldm" / "deferred-client-extensions"
    for zip_name in (BATCH_ZIP, SITE_INITIALIZER_ZIP):
        report.check(
            (parked / zip_name).is_file(),
            f"the import parked {zip_name}",
            f"the import did not park {zip_name} in .ldm/deferred-client-extensions",
        )
    report.check(
        (project_dir / OVERRIDES_REL).is_file(),
        f"the import restored {OVERRIDES_REL}",
        f"the import did not restore {OVERRIDES_REL}",
    )
    return report


def check_boot(project_dir: Path, output: str) -> Report:
    """The imported copy held the fixtures back, then deployed them in order."""
    report = Report()
    # Without this, "the deferred dirs are empty" passes against a project that
    # was never created -- observed on the first experiment, where the import
    # had failed and every absence read as success.
    if not (project_dir / "meta").is_file():
        report.error(f"{project_dir} is not an LDM project (no meta); nothing to check")
        return report

    positions = _positions(output)
    for (heading, zip_name), pos in zip(DEPLOY_LINES, positions, strict=True):
        report.check(
            pos >= 0,
            f"'ldm run' deployed {zip_name} once the portal was ready",
            f"'ldm run' never printed \"{heading} ...{zip_name}\", so {zip_name} "
            "was not held back from the first boot",
        )
    if all(p >= 0 for p in positions):
        report.check(
            positions == sorted(positions),
            "batch, then fragment collection, then site initializer",
            "the held-back extensions were deployed out of order; batch must come "
            "first (LDM-#2614) and fragment collections before the site "
            "initializer (LDM-#2619)",
        )

    for rel in (".ldm/deferred-client-extensions", ".ldm/deferred-deploy"):
        left = sorted(p.name for p in (project_dir / rel).glob("*.zip"))
        report.check(
            not left,
            f"{rel} is empty after the boot",
            f"{rel} still holds {', '.join(left)} after the boot",
        )

    cx_dir = project_dir / "osgi" / "client-extensions"
    for zip_name in (BATCH_ZIP, SITE_INITIALIZER_ZIP):
        report.check(
            (cx_dir / zip_name).is_file(),
            f"osgi/client-extensions/{zip_name} is in place after the boot",
            f"osgi/client-extensions/{zip_name} is missing after the boot",
        )

    try:
        meta = json.loads((project_dir / "meta").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.error(f"cannot read the copy's meta: {exc}")
    else:
        report.check(
            "first_boot_pending" not in meta,
            "the first-boot marker was cleared",
            "meta still carries first_boot_pending after a completed first boot",
        )

    overrides = project_dir / OVERRIDES_REL
    expected = {harness.FRAGMENT_KEY: {harness.FIELD_NAME: harness.OVERRIDE_VALUE}}
    try:
        restored = json.loads(overrides.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.error(f"{OVERRIDES_REL} was not restored: {exc}")
    else:
        report.check(
            restored == expected,
            f"{OVERRIDES_REL} was restored unchanged",
            f"{OVERRIDES_REL} was restored with different content: {restored!r}",
        )
    return report


def check_log(log: str) -> Report:
    """Liferay read the static extension and the `.config` during the boot.

    Both are processed while the portal starts, so by the time `ldm run`
    returns their lines are in the log: no wait, and no dependence on a
    duration this suite does not own.
    """
    report = Report()
    report.check(
        re.search(rf"BundleStartStopLogger\b[^\]]*\]\s*STARTED {STATIC_BSN}_", log)
        is not None,
        f"Liferay started the static extension ({STATIC_BSN})",
        f"Liferay never logged 'STARTED {STATIC_BSN}_...', so the static "
        "extension in osgi/client-extensions was not registered",
    )
    report.check(
        f"for PID {CONFIG_PID}" in log,
        f"Liferay applied {CONFIG_REL}",
        f"Liferay never logged applying {CONFIG_PID}, so the .config in "
        "osgi/configs did not reach it",
    )
    return report


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "build":
        build(Path(argv[2]))
        return 0
    if len(argv) == 3 and argv[1] == "check-package":
        return 1 if check_package(Path(argv[2])).failed else 0
    if len(argv) == 3 and argv[1] == "check-log":
        log = Path(argv[2]).read_text(encoding="utf-8", errors="replace")
        return 1 if check_log(log).failed else 0
    if len(argv) == 3 and argv[1] == "check-import":
        return 1 if check_import(Path(argv[2])).failed else 0
    if len(argv) == 4 and argv[1] == "check-boot":
        output = Path(argv[3]).read_text(encoding="utf-8", errors="replace")
        return 1 if check_boot(Path(argv[2]), output).failed else 0
    print(__doc__.split("Usage:")[1].split("Each check")[0], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
