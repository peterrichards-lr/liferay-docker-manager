#!/usr/bin/env python3
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

# Add project root to sys.path
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))


def run_cmd(cmd, cwd=project_root, check=True, capture=False, env=None):
    """Helper to run a shell command."""
    res = subprocess.run(
        cmd, cwd=str(cwd), capture_output=capture, text=True, check=False, env=env
    )
    if check and res.returncode != 0:
        print(f"Error executing command: {' '.join(cmd)}")
        if capture:
            print(res.stderr)
        sys.exit(res.returncode)
    return res


def call_github_api(url_path, method="GET", data=None):
    token = os.environ.get("GITHUB_PAT")
    if not token:
        # Try to read token from osxkeychain if not in env
        try:
            res = subprocess.run(
                ["git", "credential", "fill"],
                input="protocol=https\nhost=github.com\n",
                capture_output=True,
                text=True,
                check=False,
            )
            for line in res.stdout.splitlines():
                if line.startswith("password="):
                    token = line.split("=", 1)[1].strip()
                    break
        except Exception:
            pass

    if not token:
        print("Error: GITHUB_PAT or keychain credential not found.")
        sys.exit(1)

    url = f"https://api.github.com/repos/peterrichards-lr/liferay-docker-manager{url_path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(data).encode("utf-8") if data else None,
        headers={
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Antigravity-Release-Script",
        },
        method=method,
    )
    if data:
        req.add_header("Content-Type", "application/json")

    with urllib.request.urlopen(req) as response:
        return json.loads(response.read().decode("utf-8"))


def api_get_pr_number(branch_name):
    try:
        res = call_github_api(f"/pulls?head=peterrichards-lr:{branch_name}&state=open")
        if res:
            return res[0]["number"]
    except Exception as e:
        print(f"API Error finding PR for branch {branch_name}: {e}")
    return None


def api_merge_pr(pr_number):
    try:
        call_github_api(
            f"/pulls/{pr_number}/merge",
            method="PUT",
            data={"merge_method": "squash"},
        )
        return True
    except Exception as e:
        print(f"API Error merging PR #{pr_number}: {e}")
    return False


def api_delete_branch(branch_name):
    try:
        call_github_api(f"/git/refs/heads/{branch_name}", method="DELETE")
        return True
    except Exception as e:
        print(f"API Error deleting branch {branch_name}: {e}")
    return False


def api_get_pr_state(pr_number):
    try:
        res = call_github_api(f"/pulls/{pr_number}")
        return res.get("state")
    except Exception as e:
        print(f"API Error getting PR state: {e}")
    return "UNKNOWN"


def get_pr_number(branch_name):
    try:
        res = subprocess.run(
            ["gh", "pr", "view", "--json", "number"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            return json.loads(res.stdout).get("number")
    except Exception:
        pass
    return api_get_pr_number(branch_name)


def merge_pr(pr_number, branch_name):
    try:
        res = subprocess.run(
            [
                "gh",
                "pr",
                "merge",
                str(pr_number),
                "--auto",
                "--squash",
                "--delete-branch",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            print("🎉 Release PR successfully merged / set to auto-merge via gh CLI.")
            return True
    except Exception:
        pass
    print("Falling back to GitHub API for merging...")
    if api_merge_pr(pr_number):
        print(f"PR #{pr_number} squash merged via API.")
        api_delete_branch(branch_name)
        return True
    return False


def get_pr_state(pr_number):
    try:
        res = subprocess.run(
            ["gh", "pr", "view", str(pr_number), "--json", "state"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            return json.loads(res.stdout).get("state")
    except Exception:
        pass
    return api_get_pr_state(pr_number)


# Mirrors the default in scripts/agent_push.sh. Only `bump-docs-timestamps` is
# skipped, and deliberately: it rewrites every markdown file's `Last Updated`
# footer on any --all-files run, which would otherwise sweep dozens of unrelated
# docs into the release commit.
#
# LDM-#1246: `actionlint`, `semgrep` and `detect-secrets` used to be skipped here
# too, on the grounds that their binaries "may only be installed in CI". That was
# wrong -- all three are `repo:`-based hooks, so pre-commit provisions its own
# isolated environment for each and nothing need be installed locally. Measured
# on a clean machine including one-time provisioning: detect-secrets 3s,
# actionlint 6s, semgrep 21s, all passing. Two security scanners were being
# skipped on every release for no reason.
PRE_COMMIT_SKIP = "bump-docs-timestamps"


def resolve_pre_commit_cmd():
    """Returns the argv prefix that runs pre-commit, or None if it is unavailable.

    LDM-#1244: this resolves pre-commit as an importable *module* rather than
    probing for the generated `.venv/bin/pre-commit` console script. Those
    wrappers are not reliably present -- endpoint protection removes them by
    name after installation, leaving the package itself fully functional -- so
    testing for the file answered the wrong question. When it answered "no",
    the caller fell through to a much weaker `./lint.sh` gate without saying so.
    """
    import shutil

    if os.name == "nt":
        venv_python = project_root / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = project_root / ".venv" / "bin" / "python3"

    for python_bin in (venv_python, Path(sys.executable)):
        if not python_bin.exists():
            continue
        probe = subprocess.run(
            [str(python_bin), "-c", "import pre_commit"],
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            return [str(python_bin), "-m", "pre_commit"]

    # A console script genuinely on PATH remains acceptable; it was only the
    # unconditional `.venv/bin/` file probe that was unsafe.
    on_path = shutil.which("pre-commit")
    return [on_path] if on_path else None


def abort_release(branch_name, delete_branch_on_failure, exit_code):
    """Returns to master, discards the release branch, and exits."""
    run_cmd(["git", "checkout", "master"], check=False)
    if delete_branch_on_failure and branch_name != "master":
        run_cmd(["git", "branch", "-D", branch_name], check=False)
    sys.exit(exit_code)


def run_pre_commit_checks(branch_name, delete_branch_on_failure=True):
    print("Running code formatting and lint checks...")

    pre_commit_cmd = resolve_pre_commit_cmd()
    if not pre_commit_cmd:
        # LDM-#1244: never silently downgrade the release gate. `./lint.sh` does
        # not run check-version-sync, gitleaks, mypy, check-cli-drift,
        # validate-compose, deptry or shellcheck, and it auto-fixes rather than
        # validates -- so accepting it here let a release be cut, and the working
        # tree rewritten, behind a green "quality gate passed" message.
        print(
            "\n❌ Error: the pre-commit quality gate is unavailable, so this release "
            "cannot be verified. Aborting.\n"
            "   Install it into the project virtual environment and retry:\n"
            "       ldm dev-setup\n"
            "   or: .venv/bin/python3 -m pip install pre-commit\n"
            "   Refusing to fall back to ./lint.sh, which does not check version "
            "synchronization or run gitleaks/mypy (see LDM-#1244)."
        )
        abort_release(branch_name, delete_branch_on_failure, 1)

    env = os.environ.copy()
    env.setdefault("SKIP", PRE_COMMIT_SKIP)

    print(f"Running pre-commit quality gate checks via {' '.join(pre_commit_cmd)}...")
    res = run_cmd(
        [*pre_commit_cmd, "run", "--all-files"], check=False, capture=True, env=env
    )
    if res.returncode != 0:
        print(
            f"\n❌ Error: Pre-commit quality gate checks failed. Please resolve lint issues before release:\n{res.stdout}\n{res.stderr or ''}"
        )
        abort_release(branch_name, delete_branch_on_failure, res.returncode)
    print("✅ Pre-commit quality gate checks passed.")

    run_release_contract_checks(branch_name, delete_branch_on_failure)


# LDM-#1758: the tests that guard the metadata this script is about to WRITE.
# Kept to the two that fail on release metadata specifically -- the whole suite
# is what the tag's CI is for, and running it here would make every cut
# materially slower without protecting against this failure any better.
RELEASE_CONTRACT_TESTS = (
    "ldm_core/tests/test_changelog_is_populated.py",
    "ldm_core/tests/test_architectural_contracts.py",
)


def run_release_contract_checks(branch_name, delete_branch_on_failure=True):
    """Refuse before tagging when release metadata will fail the tag's own CI.

    LDM-#1758. Two tags were burnt in two cycles to the same shape: a
    precondition CI enforces, discovered only after the tag was pushed and
    therefore made immutable by the Burn Rule.

        v2.22.0  -pre.4  CHANGELOG ratchet -- the PREVIOUS release must be
                         described before the next cut
        v2.23.0  -pre.1  RELEASE_ANNOUNCEMENTS must carry an entry for the
                         active minor

    Both are enforced by tests that already existed and take ~34s together.
    `release.py` bumps, commits, tags and pushes, and only then does CI run --
    so by the time either failure is visible the number is spent, nothing has
    published, and recovery means a fresh cut.

    The announcements contract is the sharper case: it is reachable only via
    `--bump preminor`/`--premajor`, since `beta` reuses a minor that already
    has an entry. Documentation alone would leave it for whoever next opens a
    minor, months later, having never seen it fail.
    """
    import shutil

    python_bin = shutil.which("python3") or sys.executable
    venv_python = Path(".venv") / "bin" / "python3"
    if venv_python.exists():
        python_bin = str(venv_python)

    print("Running release contract checks (CHANGELOG, announcements)...")
    res = run_cmd(
        [
            python_bin,
            "-m",
            "pytest",
            "-q",
            "--no-header",
            "-p",
            "no:cacheprovider",
            "--no-cov",
            *RELEASE_CONTRACT_TESTS,
        ],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        print(
            "\n❌ Error: release contract checks failed. NOT tagging -- the version "
            "number is still available.\n"
            "   These guard the metadata this release is about to write, and the "
            "tag's CI would fail on them:\n"
            f"{res.stdout}\n{res.stderr or ''}\n"
            "   Common causes:\n"
            "   - the PREVIOUS release has an empty CHANGELOG stub (write it first)\n"
            "   - opening a new minor without a RELEASE_ANNOUNCEMENTS entry for it"
        )
        abort_release(branch_name, delete_branch_on_failure, res.returncode)
    print("✅ Release contract checks passed.")


# LDM-#2512: a patch release adds its RELEASE_ANNOUNCEMENTS entry to
# ldm_core/constants.py, which moves the line numbers `.secrets.baseline`
# records, and detect-secrets rewrites the baseline to match. That rewrite is
# release metadata like any other -- but a baseline can also record a NEW
# secret, and one of those must never ride a release commit. So it is allowed
# only when nothing changed except these two keys.
DETECTOR_BASELINE = ".secrets.baseline"
DETECTOR_BASELINE_VOLATILE_KEYS = frozenset({"line_number", "generated_at"})


def _without_volatile_keys(node):
    """`node` with every line_number/generated_at removed, lists order-free."""
    if isinstance(node, dict):
        return {
            key: _without_volatile_keys(value)
            for key, value in node.items()
            if key not in DETECTOR_BASELINE_VOLATILE_KEYS
        }
    if isinstance(node, list):
        # A line shift can reorder a file's entries, which is not a change.
        return sorted(
            (_without_volatile_keys(item) for item in node),
            key=lambda item: json.dumps(item, sort_keys=True),
        )
    return node


def baseline_drift_only(head_text, work_text):
    """True when two baselines differ in nothing but line_number/generated_at."""
    try:
        head, work = json.loads(head_text), json.loads(work_text)
    except ValueError:
        return False
    return _without_volatile_keys(head) == _without_volatile_keys(work)


def check_detector_baseline():
    """Whether `.secrets.baseline` should be staged with the release commit.

    False when it is unchanged. True when its only changes are line-number
    drift. Anything else -- a new or removed finding, a deleted or unparsable
    baseline -- refuses the release.
    """
    status = run_cmd(
        ["git", "status", "--porcelain", "--", DETECTOR_BASELINE], capture=True
    ).stdout.strip()
    if not status:
        return False

    head = run_cmd(
        ["git", "show", f"HEAD:{DETECTOR_BASELINE}"], capture=True, check=False
    )
    work_path = project_root / DETECTOR_BASELINE
    work_text = work_path.read_text(encoding="utf-8") if work_path.exists() else ""
    if head.returncode == 0 and baseline_drift_only(head.stdout, work_text):
        print(
            f"✅ {DETECTOR_BASELINE} changed only in line_number/generated_at; "
            "it will be committed with the release."
        )
        return True

    print(
        f"\n❌ Error: {DETECTOR_BASELINE} has changes beyond line-number drift.\n"
        "   A release commit may carry the baseline only when nothing but its\n"
        "   line_number and generated_at values moved -- anything else could be a\n"
        "   newly recorded secret, which must never ride a release commit.\n"
        f"   Review it with `git diff {DETECTOR_BASELINE}`, land it in its own PR,\n"
        "   then retry the release."
    )
    sys.exit(1)


def check_promotion_delta(allow_delta=False):
    """Is stable the software that was actually verified? (LDM-#1765)

    Every other gate guards the road TO a pre-release. Nothing guarded the gap
    between verifying one and promoting it -- and work keeps landing on
    `master` during the days a verification takes.

    Hit promoting v2.22.0: four commits merged after the `-pre.9` verification
    and shipped in stable, one of them 91 lines of
    `ldm_core/diagnostics/info.py`. It was judged acceptable, but it was found
    by the maintainer asking afterwards rather than by any check -- and the
    answer was not obvious, because three of the four were tooling and docs.

    `constants.py` and `resources/ldm.1` are version stamps and always differ;
    anything else under `ldm_core/` ships in the binary whatever its subject
    matter. Tests are excluded: they do not ship.

    LDM-#1754 recorded this as a rule in the release skill. A rule that fires
    once per release, months apart, is not one anyone retains -- hence the check.

    ## Both refs, because the tag does not land where the gate stood (LDM-#1777)

    The gate runs straight after the "promotion must be run from a `release/`
    branch" guard, so `HEAD` is the RELEASE BRANCH. `create_and_push_tag` then
    checks out `master` and tags THAT. They are different refs, and a commit
    merged to `master` but never backported into the release branch therefore
    ships in the stable tag while a `HEAD`-only diff reports nothing -- the
    exact failure this gate exists to prevent, arriving by another route.

    Demonstrated live during the v2.23.0 cycle: `2224d81d` sat on `master` and
    not on `release/v2.23.0`. It was test-only, so nothing shipped; the gate
    would have been equally silent had it been `pipelines/run.py`.

    So the verified tag is compared against BOTH refs and the results unioned,
    which is what the tagged tree will actually contain. The issue also offered
    refusing outright whenever `origin/master` is not an ancestor of `HEAD`.
    That is rejected deliberately: it would have refused the promotion above,
    where nothing was wrong, and a gate that fires on a correct configuration
    gets disabled. The backport gap is REPORTED instead, on every run.
    """
    version_stamps = {"ldm_core/constants.py", "ldm_core/resources/ldm.1"}

    run_cmd(["git", "fetch", "--tags", "origin"], check=False)
    run_cmd(["git", "fetch", "origin", "master"], check=False)
    tags = run_cmd(
        ["git", "tag", "--list", "v*-pre.*", "--sort=-creatordate"],
        capture=True,
        check=False,
    ).stdout.split()
    if not tags:
        print("ℹ️  No pre-release tag to compare against; skipping the delta check.")
        return

    verified_tag = tags[0]

    # An unresolvable `origin/master` must not pass quietly as "no delta":
    # half a gate reporting success is how LDM-#1774 happened.
    have_master = (
        run_cmd(
            ["git", "rev-parse", "--verify", "--quiet", "origin/master"],
            capture=True,
            check=False,
        ).returncode
        == 0
    )
    if not have_master:
        print(
            "⚠️  Could not resolve 'origin/master'; the delta below covers this "
            "branch ONLY, and --promote tags master (LDM-#1777)."
        )

    refs = [("HEAD", "this branch")] + (
        [("origin/master", "master")] if have_master else []
    )

    origins = {}
    for ref, label in refs:
        changed = run_cmd(
            ["git", "diff", "--name-only", verified_tag, ref, "--", "ldm_core/"],
            capture=True,
            check=False,
        ).stdout.split()
        for f in changed:
            if f and "/tests/" not in f and f not in version_stamps:
                origins.setdefault(f, set()).add(label)

    shipped = sorted(origins)

    # Reported whether or not anything shipped: the operator should see the
    # backport gap even when today's commits happen to be harmless.
    if have_master:
        ahead = run_cmd(
            ["git", "log", "--oneline", "origin/master", "^HEAD"],
            capture=True,
            check=False,
        ).stdout.strip()
        if ahead:
            listing = "\n".join(f"     {line}" for line in ahead.splitlines())
            print(
                f"\nℹ️  master carries {len(ahead.splitlines())} commit(s) this release "
                f"branch does not, and --promote tags master:\n{listing}"
            )

    if not shipped:
        print(f"✅ Promotion delta: only version stamps changed since {verified_tag}.")
        return

    listing = "\n".join(f"     {f}  [{', '.join(sorted(origins[f]))}]" for f in shipped)
    print(
        f"\n⚠️  Promotion delta: {len(shipped)} shipped file(s) changed since "
        f"{verified_tag}, the verified pre-release:\n{listing}\n"
        "\n   Stable would NOT be the software that was verified."
    )
    if allow_delta:
        print(
            "   Proceeding: --allow-promotion-delta was passed. Record this in "
            "the CHANGELOG so the release says plainly what changed after "
            "verification."
        )
        return

    print(
        "\n   Decide deliberately rather than discover it afterwards:\n"
        "   - accept it, re-run with --allow-promotion-delta, and say so in\n"
        "     the CHANGELOG; or\n"
        "   - cut another pre-release and re-verify -- required when the change\n"
        "     touches orchestration, which is what the E2E suite exercises.\n"
    )
    sys.exit(1)


# LDM-#2686: the macOS binaries are cross-packaged on the Linux build leg, so
# that leg is the build a tag needs. Gating on the macOS runner instead made a
# runner shortage block the cut, for a job the release no longer waits on.
MACOS_CHECK_NAME = "build (ubuntu-latest)"


def classify_macos_runs(runs):
    """What the macOS build check runs on one commit say (LDM-#2644).

    `runs` is a list of (status, conclusion, url) as GitHub's check-runs API
    reports them. Returns (state, url):

    - "success": a run passed; the commit builds on macOS.
    - "failure": every run has finished and one failed; refuse.
    - "pending": a run is queued or in progress; wait for it.
    - "none": nothing usable -- no run, or only skipped/cancelled ones (a
      docs-only change skips the build; a newer push cancels it). Dispatch.

    A success outranks a failure: a re-run that passed settles the question.
    """
    for status, conclusion, url in runs:
        if status == "completed" and conclusion == "success":
            return "success", url
    for status, _conclusion, url in runs:
        if status != "completed":
            return "pending", url
    for _status, conclusion, url in runs:
        if conclusion in ("failure", "timed_out", "startup_failure", "action_required"):
            return "failure", url
    return "none", None


def macos_check_runs(sha):
    """(status, conclusion, url) for every macOS build check run on `sha`."""
    res = run_cmd(
        [
            "gh",
            "api",
            "-X",
            "GET",
            f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs",
            "-f",
            f"check_name={MACOS_CHECK_NAME}",
            "--jq",
            '.check_runs[] | [.status, (.conclusion // ""), .html_url] | @tsv',
        ],
        capture=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    runs = []
    for line in res.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) == 3:
            runs.append(tuple(fields))
    return runs


def ensure_macos_build(
    branch,
    sha,
    timeout_s=None,
    interval_s=30,
    get_runs=None,
    dispatch=None,
    sleep=None,
    now=None,
):
    """Refuse to tag a commit that has not built on macOS (LDM-#2644).

    MACOS_CHECK_NAME -- the build leg that produces the macOS binaries -- is
    required by the tag's `release` job. When a PR's build never ran, a break
    was first seen by the tag's CI -- after release.py had pushed a
    protected tag that can never be reused. This runs BEFORE the bump, so a
    refusal spends nothing: no commit, no tag, no version number.

    Waits for a queued or running build; dispatches CI on `branch` when there
    is none. A runner shortage then costs time, not a version.
    LDM_RELEASE_SKIP_MACOS_CHECK=1 skips it, loudly, for an emergency.
    """
    import time

    if os.environ.get("LDM_RELEASE_SKIP_MACOS_CHECK") == "1":
        print(
            "⚠️  LDM_RELEASE_SKIP_MACOS_CHECK=1: tagging WITHOUT a confirmed macOS "
            "build (LDM-#2644). A macOS break will burn this version."
        )
        return True
    get_runs = get_runs or macos_check_runs
    dispatch = dispatch or (
        lambda ref: (
            run_cmd(["gh", "workflow", "run", "ci.yml", "--ref", ref]).returncode == 0
        )
    )
    sleep = sleep or time.sleep
    now = now or time.monotonic
    if timeout_s is None:
        timeout_s = int(os.environ.get("LDM_RELEASE_MACOS_TIMEOUT_MIN", "90")) * 60

    print(f"Checking for a macOS build of {sha[:12]} before tagging (LDM-#2644)...")
    deadline = now() + timeout_s
    dispatched = False
    announced = None
    while True:
        runs = get_runs(sha)
        if runs is None:
            print(
                "❌ Could not read the commit's check runs from GitHub (gh api failed)."
            )
            return False
        state, url = classify_macos_runs(runs)
        if state == "success":
            print(f"✅ macOS build passed on {sha[:12]}: {url}")
            return True
        if state == "failure":
            print(f"❌ The macOS build failed on {sha[:12]}: {url}")
            print("   Fix it before releasing; nothing has been bumped or tagged.")
            return False
        if state == "none" and not dispatched:
            print(f"ℹ  No macOS build on {sha[:12]}; dispatching CI on '{branch}'...")
            if not dispatch(branch):
                print("❌ Could not dispatch CI (gh workflow run failed).")
                return False
            dispatched = True
        elif state == "pending" and announced != url:
            print(f"ℹ  Waiting for the macOS build: {url}")
            announced = url
        if now() >= deadline:
            print(
                f"❌ No macOS build result for {sha[:12]} within "
                f"{timeout_s // 60} minutes. Nothing has been bumped or tagged; "
                "re-run when a runner is free (LDM_RELEASE_MACOS_TIMEOUT_MIN "
                "sets the wait)."
            )
            return False
        sleep(interval_s)


def require_macos_build(branch):
    """ensure_macos_build for the pushed head of `branch`, or exit."""
    run_cmd(["git", "fetch", "origin", branch], check=False)
    head = run_cmd(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
    remote = run_cmd(
        ["git", "rev-parse", f"origin/{branch}"], capture=True, check=False
    ).stdout.strip()
    if head != remote:
        print(
            f"❌ HEAD ({head[:12]}) is not the pushed head of origin/{branch} "
            f"({remote[:12] or 'missing'}). Push it first: the macOS check "
            "(LDM-#2644) can only see commits GitHub has."
        )
        sys.exit(1)
    if not ensure_macos_build(branch, head):
        sys.exit(1)


def poll_pr_merge(pr_num):
    print("Waiting for PR checks to pass and merge to complete...")
    import time

    while True:
        state = get_pr_state(pr_num)
        if state == "MERGED":
            print(f"\n🎉 PR #{pr_num} successfully merged!")
            break
        if state == "CLOSED":
            print(f"\n❌ PR #{pr_num} was closed without merging!")
            sys.exit(1)
        sys.stdout.write(".")
        sys.stdout.flush()
        time.sleep(15)


def minor_series_of(version):
    """The RELEASE_ANNOUNCEMENTS key for a version: '2.19.0-pre.1' -> '2.19'.

    Any pre-release suffix is dropped first, so a cut and the stable it later
    promotes to resolve to the same key.
    """
    base = version.split("-", 1)[0]
    parts = base.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else base


def check_release_announcements(version, announcements):
    """Is a "what's new" panel registered for the series being CUT (LDM-#1477)?

    Returns (ok, message). Takes the version explicitly rather than reading it,
    because the bug this replaces was one of timing: the check ran against the
    version read before the bump, so `--bump preminor` confirmed the series
    that had already shipped and could never fail for the series being
    released. Passing the target in makes the preminor case testable without a
    live cut -- the same reasoning `classify_stable_promotion` records below.

    A missing key is a warning, not an error: a release should not be blocked
    on release-note copy.
    """
    series = minor_series_of(version)
    if series in announcements:
        count = len(announcements[series])
        return True, (
            f"✅ Verified release announcements key for '{series}' series "
            f"({count} highlights registered)."
        )
    return False, (
        f"⚠️  Warning: RELEASE_ANNOUNCEMENTS in constants.py is missing key for "
        f"minor series '{series}'. Please update constants.py!"
    )


def check_patch_announcement_for_promotion(version, announcements):
    """Does the stable patch being PROMOTED have its own entry (LDM-#1663, #2412)?

    Returns (ok, message). `version` is the version being promoted, with or
    without its "-pre.N" suffix -- the stable it becomes is the base.

    The upgrade banner falls back to the "X.Y" key only for an X.Y.0 release
    (`cli.resolve_release_announcements`), so a stable X.Y.Z with Z > 0 and no
    "X.Y.Z" key would upgrade every user silently. v2.26.10 shipped exactly
    so, and at the time the fallback showed them 2.26.0's notes as new.

    Unlike `check_release_announcements` this is a refusal, not a warning:
    promotion is the last point at which the entry can still be added, and
    after the tag the Burn Rule makes the shipped banner permanent. X.Y.0 is
    covered by the series key, which that check and the LDM-#1758 contract
    test already guard.
    """
    base = version.split("-", 1)[0]
    parts = base.split(".")
    if len(parts) != 3 or parts[2] == "0":
        return (
            True,
            f"✅ '{base}' is not a patch release; no patch announcement required.",
        )
    if announcements.get(base):
        return True, (
            f"✅ Verified release announcements key for patch '{base}' "
            f"({len(announcements[base])} highlights registered)."
        )
    return False, (
        f"❌ Error: RELEASE_ANNOUNCEMENTS in constants.py has no entry for "
        f"'{base}'. A patch release needs its own key (LDM-#1663), or its "
        f"upgrade banner announces nothing. Add one before promoting."
    )


def print_behaviour_coverage_gate(previous_tag):
    """Print the LDM-#1516 gate: exercised, or only its config asserted?

    Every other automatable gate is enforced in this script -- pre-commit for
    the Pre-Flight gate, check_release_announcements, assert_versions_consistent_at.
    This one cannot be automated, because it is a judgement about whether a test
    means what it appears to mean. What CAN be automated is asking it out loud at
    the moment it matters, so it does not depend on somebody remembering to open
    the skill file -- which is the same failure mode it exists to prevent
    (see AGENTS.md on LDM-#1288).

    Deliberately non-blocking: an unattended run must not hang waiting for input.
    """
    changes = []
    if previous_tag:
        log = run_cmd(
            ["git", "log", "--oneline", f"{previous_tag}..HEAD"],
            capture=True,
            check=False,
        )
        if log and log.returncode == 0:
            changes = [
                line
                for line in log.stdout.strip().splitlines()
                if line and "[release]" not in line
            ]

    print("")
    print("=" * 72)
    print("  Behaviour Coverage Gate -- LDM-#1516")
    print("")
    if changes:
        print(f"  Landed since {previous_tag}:")
        for line in changes[:20]:
            print(f"    {line}")
        if len(changes) > 20:
            print(f"    ... and {len(changes) - 20} more")
    else:
        print(
            f"  (no non-release commits found since {previous_tag or 'the last tag'})"
        )
    print("")
    print("  For each: is there a test that EXERCISES it, or only one")
    print("  asserting its configuration?")
    print("")
    print("    exercised            -- a test runs it and asserts the outcome")
    print("    config-only          -- say why, and what catches it downstream")
    print("    not covered          -- raise it BEFORE the cut, not after")
    print("")
    print("  Config-only is often right. It has to be a recorded choice,")
    print("  not the default nobody noticed. Six shipped bugs had that shape.")
    print("=" * 72)
    print("")


def classify_stable_promotion(tag_exists, master_has_version):
    """Decides what an already-stable version means during --promote (LDM-#1329).

    An already-stable version is not automatically an error. It is also what an
    INTERRUPTED promotion looks like: --promote bumps to stable, pushes, merges
    the tracking PR, waits for the merge, then tags. If the process dies during
    that wait, the bump and merge have already happened -- GitHub completes the
    merge on its own -- leaving master carrying a stable VERSION with no tag, so
    no release is built while constants.py claims the version shipped.

    Returns one of:
      "already_released" -- the tag exists; nothing to do
      "resume_tag"       -- merged but untagged; finish by tagging only
      "not_promotable"   -- master does not carry this version; a real error

    Kept pure so all three cases are testable without a live promotion, which
    is the reason this bug survived: the interrupted path could not be
    exercised.
    """
    if tag_exists:
        return "already_released"
    if master_has_version:
        return "resume_tag"
    return "not_promotable"


def assert_versions_consistent_at(ref, tag_name):
    """Refuse to tag a commit whose version files disagree (LDM-#1498).

    The quality gate runs BEFORE the bump, so it validates the files as they
    were, not as they will be tagged. Nothing re-checked between the rewrite
    and `git tag` on any path.

    That is how v2.19.0-pre.2 was tagged with constants.py at pre.2 and
    ldm_core/resources/ldm.1 at pre.1: the man page was rewritten but never
    staged (#1491). CI caught it, but only after the tag existed -- build and
    release were skipped, the tag shipped with no binaries, and under the Burn
    Rule the number was spent.

    Checks `ref`, not the working tree, and that distinction is the whole
    point: in that run the working tree was entirely consistent. Only the
    commit was wrong.

    Exits non-zero rather than raising, matching the script's other gates.
    """
    print(f"Verifying version consistency at {ref} before tagging {tag_name}...")
    res = run_cmd(
        [
            sys.executable,
            str(project_root / "scripts" / "check_version_sync.py"),
            "--ref",
            ref,
        ],
        check=False,
        capture=True,
    )
    output = (res.stdout or "") + (res.stderr or "")
    print(output.rstrip())
    if res.returncode != 0:
        print(
            f"\n\u274c Refusing to create {tag_name}: the commit being tagged has "
            "inconsistent version files."
        )
        print(
            "   Fix and re-commit before tagging -- a tag cannot be moved or "
            "deleted (the Burn Rule)."
        )
        sys.exit(1)


def create_and_push_tag(version):
    print("\nChecking out master locally and pulling latest changes...")
    run_cmd(["git", "checkout", "master"])
    run_cmd(["git", "pull", "origin", "master"])

    tag_name = f"v{version}"
    assert_versions_consistent_at("HEAD", tag_name)
    print(f"Creating release tag: {tag_name}...")
    run_cmd(["git", "tag", "-d", tag_name], check=False)
    run_cmd(["git", "tag", "-a", tag_name, "-m", f"Release {tag_name}"])

    print("Pushing release tag to remote origin...")
    run_cmd(["git", "push", "origin", tag_name])
    print(
        f"🎉 Release {tag_name} successfully tagged and pushed! Release run triggered on GitHub."
    )


def next_preview_number(issue):
    """Returns the next unused sequence number for this issue's previews."""
    run_cmd(["git", "fetch", "--tags", "origin"], check=False)
    res = run_cmd(["git", "tag", "-l", f"preview-{issue}.*"], capture=True)
    highest = 0
    for line in res.stdout.splitlines():
        suffix = line.strip().rsplit(".", 1)[-1]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return highest + 1


def run_preview(issue, project_root):
    """Publishes a disposable, issue-linked preview build (LDM-#1265).

    Deliberately does NOT bump the project's version, create a release branch,
    open a tracking PR, or advance the pre-release chain. It exists so an idea
    that may be abandoned can be validated on real binaries without consuming a
    `-pre.N` number that can never be reclaimed under the Burn Rule.

    The tag is `preview-<issue>.<n>` rather than `v...` on purpose: the
    `Protect Release Tags` ruleset targets `refs/tags/v[0-9]*.[0-9]*.[0-9]*`, so
    a `v`-prefixed preview would be permanently undeletable, defeating the point.

    The version marking commit is created on a detached HEAD and never pushed to
    any branch -- only the tag is pushed. Deleting the tag therefore removes the
    build, the release and the commit's reachability in one step.
    """
    status_res = run_cmd(["git", "status", "--porcelain"], capture=True)
    if status_res.stdout.strip():
        print("❌ Error: working tree is not clean. Commit or stash first.")
        sys.exit(1)

    base_res = run_cmd(
        [
            sys.executable,
            str(project_root / "liferay_docker.py"),
            "system",
            "version",
            "--print",
            "-y",
        ],
        capture=True,
    )
    base_version = base_res.stdout.strip().split("-", 1)[0]

    seq = next_preview_number(issue)
    tag_name = f"preview-{issue}.{seq}"
    # A dash, never a plus. `2.15.33+preview.1265.1` parses to (2,15,33,1265),
    # and 1265 > the 999 assigned to a stable release -- so a `+` form would
    # rank ABOVE the very release it is previewing. The dash form is
    # (2,15,33,2,1265), safely below stable, so a preview user is still
    # correctly offered the upgrade back to a real release.
    preview_version = f"{base_version}-preview.{issue}.{seq}"

    source_branch = run_cmd(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], capture=True
    ).stdout.strip()
    print(f"Building preview {tag_name} from '{source_branch}' (base v{base_version})")

    run_pre_commit_checks(source_branch, delete_branch_on_failure=False)

    # Detach so the version marking never lands on the source branch.
    run_cmd(["git", "checkout", "--detach"])
    try:
        run_cmd(
            [
                sys.executable,
                str(project_root / "liferay_docker.py"),
                "system",
                "version",
                "--set",
                preview_version,
                "-y",
            ]
        )
        run_cmd(
            [
                "git",
                "add",
                "CHANGELOG.md",
                "ldm_core/constants.py",
                "pyproject.toml",
                "scripts/verify_e2e_refactor.sh",
                "scripts/verify_e2e_refactor.ps1",
                "ldm_core/resources/ldm.1",
            ]
        )
        run_cmd(
            ["git", "commit", "-m", f"chore(preview): {tag_name} for issue #{issue}"]
        )
        assert_versions_consistent_at("HEAD", tag_name)
        run_cmd(["git", "tag", "-a", tag_name, "-m", f"Preview build for #{issue}"])
        run_cmd(["git", "push", "origin", tag_name])
    finally:
        # Return the developer to exactly where they started, whatever happened.
        run_cmd(["git", "checkout", source_branch], check=False)

    print(f"\n🧪 Preview {tag_name} pushed (reports as v{preview_version}).")
    print("   It is a pre-release, is never offered by 'ldm upgrade', and does")
    print("   not appear in the pre-release chain.")
    print(f"   When finished:  git push --delete origin {tag_name}")
    print(f"                   gh release delete {tag_name} --yes")


def main():  # noqa: C901, PLR0912, PLR0915
    parser = argparse.ArgumentParser(description="Automated Release Script")
    parser.add_argument(
        "--bump",
        choices=["major", "minor", "patch", "beta", "preminor", "premajor"],
        default="patch",
        help=(
            "SemVer increment type (default: patch). 'beta' opens or continues a "
            "pre-release cycle for the next PATCH; 'preminor'/'premajor' open one "
            "for the next MINOR/MAJOR (LDM-#1291), after which 'beta' continues it."
        ),
    )
    parser.add_argument(
        "--promote",
        action="store_true",
        help="Promote the current pre-release/beta branch to a stable release",
    )
    parser.add_argument(
        "--allow-promotion-delta",
        action="store_true",
        help=(
            "Promote even though shipped code changed since the verified "
            "pre-release. Record the delta in the CHANGELOG (LDM-#1765)"
        ),
    )
    parser.add_argument(
        "--issue",
        help="Associated GitHub Issue or Epic number (e.g. 1204)",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help=(
            "Publish a disposable, issue-linked preview build (LDM-#1265). "
            "Requires --issue. Does not bump the version, create a branch or "
            "PR, or advance the pre-release chain; the tag is deletable and is "
            "never offered by 'ldm upgrade'."
        ),
    )
    args = parser.parse_args()

    if args.preview:
        if not args.issue:
            print("❌ Error: --preview requires --issue <number>.")
            print("   A preview build is tied to the idea it is validating; an")
            print("   untethered disposable tag is not traceable to anything.")
            sys.exit(1)
        if args.promote:
            print("❌ Error: --preview cannot be combined with --promote.")
            print("   Previews are deliberately outside the release chain and")
            print("   are never promoted -- cut a real pre-release instead.")
            sys.exit(1)
        run_preview(args.issue, project_root)
        return

    # 1. Fetch latest changes from master
    print("Fetching latest from master...")
    run_cmd(["git", "fetch", "origin", "master"])

    # Resolve current branch
    branch_res = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture=True)
    current_branch = branch_res.stdout.strip()
    print(f"Current branch: {current_branch}")

    if args.promote:
        # Handle promotion logic
        if not current_branch.startswith("release/"):
            print("❌ Error: Promotion must be run from a 'release/' branch.")
            sys.exit(1)

        # LDM-#1765: before anything is bumped or tagged.
        check_promotion_delta(allow_delta=getattr(args, "allow_promotion_delta", False))

        # Get current version from constants.py to verify it is a pre-release
        ver_res = run_cmd(
            [
                sys.executable,
                str(project_root / "liferay_docker.py"),
                "system",
                "version",
                "--print",
                "-y",
            ],
            capture=True,
        )
        current_version = ver_res.stdout.strip()
        if "-" not in current_version:
            # LDM-#1329: an already-stable version is not automatically an
            # error -- it is also what an INTERRUPTED promotion looks like.
            #
            # --promote does its work in order: bump to stable, push, merge the
            # tracking PR, wait for the merge, then tag. If the process dies
            # during that wait, the bump and the merge have already happened
            # and GitHub completes the merge on its own. `master` is then
            # carrying a stable VERSION with no tag, so no release is built and
            # no assets are published -- while constants.py claims the version
            # shipped. Hit on 2026-08-25 promoting v2.17.0; recovery required
            # tagging by hand, which this script exists to avoid.
            #
            # Refusing outright left no supported way to finish. Distinguish
            # the three cases instead, keeping the burn-protection that matters:
            # this never bumps a second time, it only completes the tagging.
            tag_name = f"v{current_version}"
            run_cmd(["git", "fetch", "--tags", "origin"], check=False)
            tag_exists = bool(
                run_cmd(
                    ["git", "ls-remote", "--tags", "origin", tag_name],
                    capture=True,
                    check=False,
                ).stdout.strip()
            )

            master_version = run_cmd(
                ["git", "show", "origin/master:ldm_core/constants.py"],
                capture=True,
                check=False,
            ).stdout

            master_has_version = f'VERSION = "{current_version}"' in master_version

            outcome = classify_stable_promotion(tag_exists, master_has_version)

            if outcome == "already_released":
                print(f"✅ {tag_name} is already tagged and released; nothing to do.")
                sys.exit(0)

            if outcome == "resume_tag":
                print(
                    f"ℹ  Version '{current_version}' is already stable and merged to "
                    "master, but no tag exists -- a previous --promote was "
                    "interrupted after the merge and before tagging (LDM-#1329)."
                )
                print("Resuming: creating and pushing the release tag only.")
                create_and_push_tag(current_version)
                return

            print(
                f"❌ Error: Current version '{current_version}' is already stable. Cannot promote."
            )
            print(
                "   master does not carry this version, so this is not an "
                "interrupted promotion. Cut a new pre-release cycle instead."
            )
            sys.exit(1)

        # LDM-#2412: refuse BEFORE the bump, while nothing is spent.
        from ldm_core.constants import RELEASE_ANNOUNCEMENTS

        patch_ok, patch_msg = check_patch_announcement_for_promotion(
            current_version, RELEASE_ANNOUNCEMENTS
        )
        print(patch_msg)
        if not patch_ok:
            sys.exit(1)

        # LDM-#2644: before the bump, while nothing is spent.
        require_macos_build(current_branch)

        print(
            f"Promoting pre-release branch {current_branch} (version {current_version}) to stable..."
        )

        # Bump the version using ldm system version --promote
        run_cmd(
            [
                sys.executable,
                str(project_root / "liferay_docker.py"),
                "system",
                "version",
                "--promote",
                "-y",
            ]
        )

        # Get the promoted version
        ver_res2 = run_cmd(
            [
                sys.executable,
                str(project_root / "liferay_docker.py"),
                "system",
                "version",
                "--print",
                "-y",
            ],
            capture=True,
        )
        new_version = ver_res2.stdout.strip()
        print(f"Promoted to stable version: {new_version}")

        # Regenerate the compatibility table now that VERSION is the new
        # stable release. sync_compatibility.py checks each report's own
        # recorded pre-release version against HEAD (see
        # get_promotable_stable_version() there) and only displays it under
        # the new stable version if nothing outside docs/version-metadata
        # changed since that report's tag -- so a promote that happens to
        # carry real code changes can't silently overstate what was
        # verified. Not gated behind any state passed from here: the same
        # check runs identically (and reaches the same answer) on any later,
        # unrelated re-sync too.
        print("Regenerating compatibility table for the promoted version...")
        run_cmd(
            [sys.executable, str(project_root / "scripts" / "sync_compatibility.py")],
            check=False,
        )

        # Add, commit, and push
        print("Staging and committing promoted version...")
        run_cmd(
            [
                "git",
                "add",
                "GEMINI.md",
                "CHANGELOG.md",
                "ldm_core/constants.py",
                "pyproject.toml",
                "scripts/release.py",
                # LDM-#1011: _apply_version_update() (ldm_core/handlers/dev.py)
                # also bumps these two files' embedded SCRIPT_VERSION on every
                # version change -- omitting them here left that bump
                # perpetually uncommitted/unstaged after every promote run,
                # silently drifting out of sync with the version it just
                # promoted to (caught before it ever bit a real promote).
                #
                # LDM-#1491: ldm.1 joined that same stamping table in LDM-#1482
                # and was omitted from these lists, reproducing the identical
                # bug one file along -- v2.19.0-pre.2 shipped a man page
                # reading 2.19.0-pre.1. ANYTHING added to files_to_update in
                # _apply_version_update must be added to all THREE git-add
                # lists here (preview, promote, standard) or it is written to
                # the working tree and never committed.
                "scripts/verify_e2e_refactor.sh",
                "scripts/verify_e2e_refactor.ps1",
                "ldm_core/resources/ldm.1",
                # Compatibility table regenerated above.
                "docs/reference/compatibility.md",
                "docs/TESTING.md",
            ]
        )
        # LDM-#2512: staged only when its diff is line-number drift; refuses
        # otherwise.
        if check_detector_baseline():
            run_cmd(["git", "add", DETECTOR_BASELINE])
        commit_msg = f"chore(release): promote version to v{new_version} [release]"
        run_cmd(["git", "commit", "-m", commit_msg, "--no-verify"])

        print("Pushing promoted version to origin...")
        run_cmd(["git", "push", "origin", "HEAD"])

        # Merge the PR
        pr_num = get_pr_number(current_branch)
        if not pr_num:
            print(
                f"❌ Error: Could not find open Pull Request for branch {current_branch}."
            )
            sys.exit(1)

        print(f"Merging PR #{pr_num}...")
        if not merge_pr(pr_num, current_branch):
            print("❌ Error: Failed to merge the PR.")
            sys.exit(1)

        # Poll for merge completion
        poll_pr_merge(pr_num)

        # Create tag on master
        create_and_push_tag(new_version)
        return

    # Standard Release (non-promote)
    # 2. Check for uncommitted/untracked files
    status_res = run_cmd(["git", "status", "--porcelain"], capture=True)
    status_lines = status_res.stdout.splitlines()

    allowed_patterns = [
        re.compile(r"^.*\.md$", re.IGNORECASE),
        re.compile(r"^ldm_core/constants\.py$"),
        re.compile(r"^pyproject\.toml$"),
        re.compile(r"^GEMINI\.md$"),
        re.compile(r"^CHANGELOG\.md$"),
    ]

    unallowed_files = []
    for line in status_lines:
        if not line.strip():
            continue
        path_part = line[3:].strip().strip('"')
        if path_part == DETECTOR_BASELINE:
            # LDM-#2512: allowed only as line-number drift; exits otherwise.
            check_detector_baseline()
            continue
        allowed = False
        for pattern in allowed_patterns:
            if pattern.match(path_part) or path_part.endswith(".md"):
                allowed = True
                break
        if not allowed:
            unallowed_files.append(path_part)

    if unallowed_files:
        print(
            "\n❌ Error: Uncommitted changes detected in non-version/non-documentation files:"
        )
        for f in unallowed_files:
            print(f"  - {f}")
        print("\nAbort release. Please stash or commit these changes first.")
        sys.exit(1)

    print("✅ Workspace contains only documentation and version configuration files.")

    # LDM-#983: a bump can either start a brand-new release cycle (from
    # master) or continue an already-open pre-release cycle (from its
    # existing release/vX.Y.Z-pre.N branch). Continuing on the existing
    # branch -- instead of always cutting a fresh release/vX.Y.Z-pre.{N+1}
    # branch and PR -- is what keeps every beta increment off master: only
    # `--promote` (below) is ever allowed to merge into master.
    is_continuing_release = current_branch.startswith("release/")

    if current_branch != "master" and not is_continuing_release:
        print(
            "❌ Error: Releases must be initiated from the 'master' branch (to start "
            "a new cycle) or from an existing 'release/*' pre-release branch (to "
            "continue one)."
        )
        sys.exit(1)

    if is_continuing_release and args.bump not in ("beta", "pre"):
        print(
            f"❌ Error: --bump {args.bump} is not valid while continuing an existing "
            f"release branch ('{current_branch}'). Continuing a cycle only accepts "
            "--bump beta; use --promote to finish it, or switch to 'master' to start "
            f"a fresh --bump {args.bump} cycle."
        )
        sys.exit(1)

    if is_continuing_release:
        print(f"Continuing existing pre-release cycle on '{current_branch}'...")
        run_cmd(["git", "pull", "origin", current_branch])
    else:
        print("Pulling latest from master...")
        run_cmd(["git", "pull", "origin", "master"])
    # 3. Quality Gate check: Format and Lint
    run_pre_commit_checks(
        current_branch, delete_branch_on_failure=not is_continuing_release
    )

    # LDM-#2644: confirm a macOS build of the commit being released, before
    # the bump, while a refusal spends nothing.
    require_macos_build(current_branch)

    # 4. Bump the version using ldm system version
    # Retrieve current version before bump
    ver_res_before = run_cmd(
        [
            sys.executable,
            str(project_root / "liferay_docker.py"),
            "system",
            "version",
            "--print",
            "-y",
        ],
        capture=True,
    )
    current_version = ver_res_before.stdout.strip()
    parts = current_version.split("-", 1)
    base_version = parts[0]

    tag_check = run_cmd(["git", "tag", "-l", f"v{base_version}"], capture=True)
    if tag_check.stdout.strip():
        if args.bump in ["beta", "pre"]:
            base_parts = list(map(int, base_version.split(".")))
            while len(base_parts) < 3:
                base_parts.append(0)
            major, minor, patch = base_parts
            next_version = f"{major}.{minor}.{patch + 1}-pre.1"
            print(
                f"⚠️  Warning: Stable tag v{base_version} already exists. Auto-starting next cycle: {next_version}"
            )
            run_cmd(
                [
                    sys.executable,
                    str(project_root / "liferay_docker.py"),
                    "system",
                    "version",
                    "--set",
                    next_version,
                    "-y",
                ]
            )
        elif args.bump == "patch":
            print(
                f"❌ Error: Tag v{base_version} already exists. Cannot release duplicate stable version."
            )
            sys.exit(1)
        else:
            print(f"Bumping version with logic: {args.bump}...")
            run_cmd(
                [
                    sys.executable,
                    str(project_root / "liferay_docker.py"),
                    "system",
                    "version",
                    "--bump",
                    args.bump,
                    "-y",
                ]
            )
    else:
        print(f"Bumping version with logic: {args.bump}...")
        run_cmd(
            [
                sys.executable,
                str(project_root / "liferay_docker.py"),
                "system",
                "version",
                "--bump",
                args.bump,
                "-y",
            ]
        )

    # 5. Get the bumped version
    ver_res = run_cmd(
        [
            sys.executable,
            str(project_root / "liferay_docker.py"),
            "system",
            "version",
            "--print",
            "-y",
        ],
        capture=True,
    )
    new_version = ver_res.stdout.strip()
    print(f"Bumped to new version: {new_version}")

    # Checked here rather than before the bump: only now is the series being
    # released actually known (LDM-#1477).
    from ldm_core.constants import RELEASE_ANNOUNCEMENTS

    _, announcements_msg = check_release_announcements(
        new_version, RELEASE_ANNOUNCEMENTS
    )
    print(announcements_msg)

    # LDM-#1516: ask the behaviour-coverage question here, while the cut can
    # still be abandoned cheaply -- after this point the branch and tag exist,
    # and the Burn Rule makes the version number unrecoverable.
    print_behaviour_coverage_gate(f"v{current_version}")

    # 6. Create the release branch for a new cycle, or stay on the existing
    # one when continuing an already-open pre-release cycle (LDM-#983: this
    # is what lets multiple beta increments land without ever touching
    # master -- only `--promote` merges).
    if is_continuing_release:
        release_branch = current_branch
        print(f"Reusing existing release branch: {release_branch}")
    else:
        target_base = new_version.split("-")[0]
        release_branch = f"release/v{target_base}"
        print(f"Creating generic release branch: {release_branch}...")
        run_cmd(["git", "checkout", "-b", release_branch])

    # 7. Quality Gate & Commit
    run_pre_commit_checks(current_branch, delete_branch_on_failure=False)

    print("Staging and committing files...")
    run_cmd(
        [
            "git",
            "add",
            "GEMINI.md",
            "CHANGELOG.md",
            "ldm_core/constants.py",
            "pyproject.toml",
            # LDM-#1011: kept in sync with the --promote branch's git-add list
            # above -- see the comment there.
            "scripts/verify_e2e_refactor.sh",
            "scripts/verify_e2e_refactor.ps1",
            "ldm_core/resources/ldm.1",
        ]
    )
    # LDM-#2512: re-checked here, after the quality gate, so the content
    # committed is the content that was judged.
    if check_detector_baseline():
        run_cmd(["git", "add", DETECTOR_BASELINE])

    status_res2 = run_cmd(["git", "status", "--porcelain"], capture=True)
    for line in status_res2.stdout.splitlines():
        if not line.strip():
            continue
        path_part = line[3:].strip().strip('"')
        if path_part.endswith(".md"):
            run_cmd(["git", "add", path_part])

    commit_msg = f"chore(release): bump version to v{new_version} [release]"
    run_cmd(["git", "commit", "-m", commit_msg, "--no-verify"])

    print("Pushing to origin...")
    run_cmd(["git", "push", "origin", "HEAD"])

    # 8. Reuse the existing open tracking PR when continuing a cycle already
    # in progress, otherwise create a new one via gh CLI (with API fallback).
    pr_base = "master"
    pr_head = release_branch

    base_release_version = new_version.split("-")[0]
    pr_title = (
        f"chore(release): release tracking PR for v{base_release_version} [release]"
        if "-" in new_version
        else commit_msg
    )

    if is_continuing_release:
        existing_pr_num = get_pr_number(release_branch)
        if not existing_pr_num:
            print(
                f"❌ Error: Could not find an open tracking PR for branch {release_branch}. "
                "It may have been merged or closed already -- if this cycle is done, "
                "there's nothing to continue; start a fresh one from master instead."
            )
            sys.exit(1)
        pr_url = f"https://github.com/peterrichards-lr/liferay-docker-manager/pull/{existing_pr_num}"
        print(f"Reusing existing tracking PR: {pr_url}")
    else:
        closes_line = f"\n\nCloses #{args.issue}" if args.issue else ""
        pr_body = (
            f"Automated release bump to v{new_version}.{closes_line}"
            if "-" not in new_version
            else (
                f"Pre-release tracking PR for v{new_version}.{closes_line}\n\n"
                "**Do not merge this PR manually.** It stays open and keeps "
                "collecting commits (further `--bump beta` cycles, fixes, "
                "verification results) for the duration of this pre-release "
                "cycle. Merging it as-is would land an unpromoted pre-release "
                "version directly on master.\n\n"
                "When testing confirms this pre-release is ready to ship, run "
                "`python3 scripts/release.py --promote` from the "
                f"`{release_branch}` branch instead -- it bumps the version to "
                "stable, commits that, and *then* merges this PR automatically."
            )
        )

        # Try gh first
        pr_url = None
        try:
            pr_cmd = [
                "gh",
                "pr",
                "create",
                "--base",
                pr_base,
                "--head",
                pr_head,
                "--title",
                pr_title,
                "--body",
                pr_body,
            ]
            pr_res = run_cmd(pr_cmd, capture=True)
            pr_url = pr_res.stdout.strip()
        except Exception:
            pass

        if not pr_url:
            print("Falling back to GitHub API for PR creation...")
            try:
                res_data = call_github_api(
                    "/pulls",
                    method="POST",
                    data={
                        "title": commit_msg,
                        "head": pr_head,
                        "base": pr_base,
                        "body": pr_body,
                    },
                )
                pr_url = res_data["html_url"]
            except Exception as e:
                print("❌ Error creating PR via API:", e)
                sys.exit(1)

        print(f"PR Created: {pr_url}")

    pr_num = pr_url.split("/")[-1]

    if not is_continuing_release and not args.issue:
        # LDM-#1005: release/promote PRs aren't tied to a tracked issue --
        # label them so the mandatory issue-link-check (see #987) doesn't
        # fail on every single release cycle, requiring manual intervention.
        try:
            run_cmd(
                ["gh", "pr", "edit", str(pr_num), "--add-label", "no-issue-needed"],
                check=False,
            )
        except Exception as e:
            print(f"⚠️  Could not label PR #{pr_num} as no-issue-needed: {e}")

    # If pre-release, tag directly on the branch and exit
    if "-" in new_version:
        tag_name = f"v{new_version}"
        print(
            f"Pre-release detected. Tagging directly on the release branch: {tag_name}..."
        )
        # LDM-#1498: this is the path that burnt v2.19.0-pre.2.
        assert_versions_consistent_at("HEAD", tag_name)
        run_cmd(["git", "tag", "-d", tag_name], check=False)
        run_cmd(["git", "tag", "-a", tag_name, "-m", f"Release {tag_name}"])
        print("Pushing release tag to remote origin...")
        run_cmd(["git", "push", "origin", tag_name])
        print(
            f"🎉 Pre-release {tag_name} successfully tagged and pushed on branch '{release_branch}'!\n"
            f"The tracking PR is open at {pr_url} for testing. Close/merge it to promote when ready."
        )
        return

    # 9. Auto-merge the PR
    print(f"Merging PR #{pr_num}...")
    if not merge_pr(pr_num, release_branch):
        print("❌ Error: Failed to merge PR.")
        sys.exit(1)

    # 10. Poll for PR to be merged
    poll_pr_merge(pr_num)

    # 11. Tag on master
    create_and_push_tag(new_version)


if __name__ == "__main__":
    main()
