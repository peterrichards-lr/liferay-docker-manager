import os
import subprocess  # nosec B404 - used to run this repository's own generator
import sys
from pathlib import Path

import pytest


def pytest_configure(config):
    """Generates ldm_core/ui_colors.py before collection if it is missing.

    LDM-#1707. That module is produced by scripts/sync_colors.py and is
    gitignored, so a fresh clone -- and every `git worktree add`, which starts
    with no ignored files at all -- does not have it. Without it the
    `from ldm_core.ui_colors import UIColors` in ui.py raises ImportError and
    falls back to the stub whose every colour is the empty string.

    Five tests hardcode ANSI escapes in their expected strings, so they then
    fail on output that differs only by invisible characters. pytest prints
    both, they look identical, and nothing mentions colours. The plausible
    reactions are all wrong: conclude master is red, "fix" five healthy tests
    to match uncoloured output, or hunt a regression that is not there.

    Generating it here rather than only in setup_pre_commit.sh is deliberate:
    the failure is a property of running the suite, so the suite is where it
    should be impossible. A generator that cannot run is reported rather than
    swallowed -- silently continuing would restore the very ambiguity this
    exists to remove.
    """
    colors = Path(__file__).resolve().parents[2] / "ldm_core" / "ui_colors.py"
    if colors.exists():
        return

    generator = colors.parents[1] / "scripts" / "sync_colors.py"
    if not generator.exists():
        return

    try:
        subprocess.run(  # nosec B603 - fixed argv, repository-local script
            [sys.executable, str(generator)],
            cwd=str(generator.parent.parent),
            check=True,
            capture_output=True,
            timeout=60,
        )
    except (subprocess.SubprocessError, OSError) as e:
        raise pytest.UsageError(
            f"ldm_core/ui_colors.py is missing and could not be generated ({e}). "
            "Run scripts/sync_colors.py before the suite: without it, ui.py "
            "falls back to empty colour codes and tests asserting ANSI output "
            "fail on invisible characters (LDM-#1707)."
        ) from e


@pytest.fixture(autouse=True)
def isolate_ci_environment(monkeypatch):
    """Runs every test as if it were NOT on CI (LDM-#1468).

    `GITHUB_ACTIONS` changes real behaviour in five places, and every one is
    invisible to a test that does not think to look:

    - `handlers/composer.py` applies the **lean JVM profile** -- different heap,
      metaspace and compiler level.
    - `cli.py` **permits running as root**, bypassing the guard.
    - `manager.py` flags the run as CI.
    - `utils.py` **skips the OS keyring**, on both read and write.

    Each is deliberate. The consequence is not: a test that does not control the
    variable asserts one thing locally and something else on CI, passing in both
    while exercising different code.

    Caught three times in this repository. The byte-identical golden table in
    `test_tuning_cascade.py` compared `lean=False` rows against output that was
    lean -- a table whose entire purpose is detecting drift in that behaviour,
    and which could never have passed on CI. `test_tuning_provenance.py` then
    attributed every value to `profile (lean)`, collapsing the distinctions it
    exists to check.

    Before this fixture, six test files each solved it independently in five
    different ways: `patch.dict` to "false", clearing a set of CI variables,
    popping it from a subprocess environment, and two local helpers. That is a
    fixture wanting to exist.

    A test that needs CI behaviour opts in explicitly -- see
    `TestImplicitLeanOnCI` in `test_tuning_cascade.py`, which patches the
    variable back on and asserts the lean profile is applied. Same shape as
    `isolate_ldm_home` (#1342) and `block_real_docker` (#1409): the environment
    must not silently change what the suite tests.
    """
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture(autouse=True)
def no_real_tunnel_client(monkeypatch):
    """Hides the developer's own lfr-tunnel client from every test (LDM-#1899).

    ``ShareService._resolve_existing_binary`` consults ``LDM_LFR_TUNNEL_BIN``
    and ``LFR_TUNNEL_BIN`` before anything derived from the home directory, and
    it *executes* whatever it resolves in order to read a version. A developer
    with the variable exported -- which is the documented way to point LDM at a
    client -- therefore had `ldm doctor`'s tests launch their real binary on
    every suite run.

    Two ``test_diagnostics`` tests did exactly that. They patched
    ``ldm_core.utils.get_actual_home`` and were still defeated twice over:
    ``share.py`` imports that function **by value** so the patch never reached
    it, and the environment variable outranks the home path regardless.

    Tests that want a value set it themselves with ``patch.dict``; this only
    removes the ambient one. ``PATH`` is deliberately left alone -- it is load
    bearing for finding ``bash``, ``tar`` and ``pwsh`` -- so a test reaching
    the resolver must still neutralise ``shutil.which``.
    """
    monkeypatch.delenv("LDM_LFR_TUNNEL_BIN", raising=False)
    monkeypatch.delenv("LFR_TUNNEL_BIN", raising=False)


@pytest.fixture(autouse=True)
def no_real_default_credentials_probe(request, monkeypatch):
    """Keeps the share guard's sign-in probe off the network (LDM-#2712).

    ``cmd_start`` runs ``assert_default_credentials_acceptable``, which signs in
    to the project's URL with a real ``urlopen``. Every test reaching a share
    start therefore depended on the machine: with a local Liferay on 8080 --
    LDM's default port -- the probe signed in, the guard refused, and seven
    ``test_share_start_messages`` tests died with SystemExit.

    The stand-in answers None, "cannot be told", which is what a free port
    gave. ``test_share_default_credentials`` exercises the real probe with
    ``urlopen`` faked, so it keeps the original.
    """
    if request.module.__name__.endswith("test_share_default_credentials"):
        return
    monkeypatch.setattr(
        "ldm_core.handlers.share_credentials.default_credentials_work",
        lambda *_a, **_k: None,
    )


@pytest.fixture(autouse=True)
def suppress_browser():
    """Globally suppresses browser launching during tests."""
    os.environ["LDM_TEST_MODE"] = "true"
    yield
    # We don't necessarily need to unset it as it's just for the test process


@pytest.fixture(autouse=True)
def clear_dry_run_vfs():
    """Ensures that the dry-run VFS is cleared before and after each test."""
    from ldm_core.utils import reset_dry_run_vfs

    reset_dry_run_vfs()
    yield
    reset_dry_run_vfs()


@pytest.fixture(autouse=True)
def reset_singletons(monkeypatch):
    """Resets UI and Benchmarker class singletons to prevent state pollution.

    Also the privileged-step state (LDM-#2517): a step deferred by one test --
    any non-interactive hosts cleanup whose `sudo -n` fails -- would otherwise
    turn the next test's successful dispatch into exit 6. LDM_JSON is cleared
    for the same reason: exported by a developer, it adds stdout lines.
    """
    from ldm_core import privileged
    from ldm_core.ui import UI
    from ldm_core.utils import Benchmarker

    monkeypatch.delenv(privileged.JSON_ENV_VAR, raising=False)
    UI.reset()
    Benchmarker.reset()
    privileged.reset()
    yield
    UI.reset()
    Benchmarker.reset()
    privileged.reset()


@pytest.fixture(autouse=True)
def no_ssh_ready_wait(monkeypatch):
    """Disables the LDM-#1863 transport retry for every test by default.

    The retry waits up to 30 real seconds for a remote node to finish booting.
    That is right in production and wrong in a suite: any test that reaches a
    remote-context failure would pay it silently. One already did --
    ``test_the_user_sees_a_diagnosis_and_not_the_blob`` went from instant to
    30s the moment the retry landed, and a future test hitting that path would
    have inherited the same cost with nothing pointing at the cause.

    Tests that mean to exercise the retry set the variable themselves; an
    explicit ``patch.dict`` overrides this fixture for the duration.
    """
    monkeypatch.setenv("LDM_SSH_READY_TIMEOUT", "0")


@pytest.fixture(autouse=True)
def isolate_ldm_home(tmp_path_factory, monkeypatch):
    """Points LDM_HOME at a temp directory for every test (#1342).

    Without this the suite wrote to the developer's real ``~/.ldm``:

    - project reconciliation registered pytest tempdirs as real projects, so
      ``ldm list`` grew entries like ``tmpb8i0z_zm`` after every run;
    - ``last-command.log`` was overwritten, destroying the trace of whatever
      the developer last ran -- the exact artefact needed to diagnose it.

    ``LDM_HOME`` is the only lever available: ``get_actual_home()`` rebuilds
    ``/Users/<user>`` from ``SUDO_USER``/``USER`` on macOS and ignores ``HOME``
    entirely (see #1349).

    Tests that patch ``get_actual_home`` themselves are unaffected, since a
    patch replaces the function and it never consults the environment.

    This does NOT isolate Docker: ``DockerService`` reaches the real daemon
    regardless of the filesystem, which has to be patched at the call site.
    That remainder is what ``block_real_docker`` below now enforces (#1409).
    """
    monkeypatch.setenv("LDM_HOME", str(tmp_path_factory.mktemp("ldm-home")))


@pytest.fixture(autouse=True)
def isolate_lfr_tunnel_hooks(tmp_path_factory, monkeypatch):
    """Redirects LDM-#2507's hook registration away from the real home.

    `ldm share start` now merges LDM's lifecycle hooks into the client's
    `~/.lfr-tunnel/config.yaml` and drops a marker in `~/.ldm`. LDM_HOME above
    would cover both -- except that many share tests run under
    ``patch.dict(os.environ, {}, clear=True)``, which removes LDM_HOME with
    everything else, and every one of them reaches `cmd_start`. Patching the
    single seam both paths come from holds regardless of the environment.
    Tests about registration itself read the same seam to find the files.
    """
    base = tmp_path_factory.mktemp("lfr-tunnel-hooks")
    paths = (base / ".lfr-tunnel" / "config.yaml", base / ".ldm" / "hooks-marker")
    monkeypatch.setattr("ldm_core.handlers.share.lfr_tunnel_hook_paths", lambda: paths)


# --- LDM-#1409: the Docker boundary -----------------------------------------

_DOCKER_BINARIES = frozenset(
    {"docker", "docker.exe", "docker-compose", "docker-compose.exe"}
)

#: Binaries an endpoint-protection agent watches for by name. Spawning one from
#: a test -- even a stub the test wrote seconds earlier -- presents to the agent
#: as that binary launching from a non-whitelisted path, which is the signature
#: it acts on.
#:
#: LDM-#1898: a test added to prove *LDM never executes an unapproved binary*
#: wrote a ``chmod +x`` script named ``lfr-tunnel`` into a ``TemporaryDirectory``
#: and let the real ``_get_installed_version`` run it. Every ``pytest`` run, and
#: so every ``scripts/agent_push.sh``, spawned it; SentinelOne killed the
#: developer's terminal twice. The prohibition was already written down in
#: ``.agents/skills/testing-and-ci``, and in the offending module's own
#: docstring. Nothing enforced it.
#:
#: The interception point below already ran on every test. It was only ever
#: asked about Docker.
_PROTECTED_BINARIES = frozenset(
    {
        "lfr-tunnel",
        "lfr-tunnel.exe",
        "lfr-tunneld",
        "ldm",
        "ldm.exe",
        "ldm.cmd",
    }
)


def _argv_parts(cmd) -> list[str] | None:
    """Normalises a ``subprocess`` command into argv, or None if it is neither
    a sequence nor a string."""
    if isinstance(cmd, (list, tuple)):
        return [str(c) for c in cmd]
    if isinstance(cmd, str):
        import shlex

        try:
            return shlex.split(cmd)
        except ValueError:
            return cmd.split()
    return None


def _basename_in(cmd, names) -> str | None:
    """Returns the command text if argv[0]'s basename is in ``names``.

    Matches on the **basename** of argv[0], not on a substring of the whole
    command. A substring test looks equivalent and is not: this repository's
    own checkout path contains ``liferay-docker-manager``, so
    ``python .../liferay_docker.py`` matches "docker" and is reported as a
    daemon call. Measured while writing this guard -- 4 of 335 recorded hits
    were that false positive.
    """
    parts = _argv_parts(cmd)
    if not parts:
        return None

    from pathlib import Path as _Path

    if _Path(parts[0]).name in names:
        return " ".join(parts)
    return None


def _docker_argv(cmd) -> str | None:
    """Returns the command text if ``cmd`` invokes the Docker CLI, else None."""
    return _basename_in(cmd, _DOCKER_BINARIES)


def _protected_argv(cmd) -> str | None:
    """Returns the command text if ``cmd`` spawns a protected binary, else None.

    Shares ``_docker_argv``'s basename matching, and for the same reason: this
    repository's own checkout path contains ``liferay-docker-manager``, so a
    substring test over the whole command would match half the suite.

    **This sees only spawns issued from Python.** A binary exec'd by a child
    shell -- ``subprocess.run(["bash", "-c", script])`` where *script* then runs
    it -- is invisible here, because the argv crossing this seam is ``bash``.
    That is a real limit, not an oversight: it is why LDM-#1899 also had to
    rename the stub in ``test_verify_scripts.py`` rather than rely on this
    guard. Do not read a passing suite as proof that nothing was spawned.
    """
    return _basename_in(cmd, _PROTECTED_BINARIES)


def _patch_in_every_importer(monkeypatch, defining_module, attr, replacement):
    """Replaces ``attr`` in the module that defines it *and* in every module
    that imported it by value.

    ``from ldm_core.utils import get_compose_cmd`` binds the function object
    into the importing module's namespace, so patching only
    ``ldm_core.utils.get_compose_cmd`` leaves ten other modules holding the
    original. Rebinding the name wherever it points at the same object is the
    only way to cover them without naming each one and having the list rot.
    """
    import importlib
    import sys

    original = getattr(importlib.import_module(defining_module), attr)
    for module in list(sys.modules.values()):
        if module is None:
            continue
        try:
            if getattr(module, attr, None) is original:
                monkeypatch.setattr(module, attr, replacement, raising=False)
        except Exception:
            # A module whose attributes cannot be read (lazy or C extension)
            # cannot be holding a Python function reference anyway.
            continue


@pytest.fixture(autouse=True)
def stub_docker_environment_probes(request, monkeypatch):
    """Answers "what does this machine have?" without asking it (#1409).

    Two helpers in ``ldm_core/utils.py`` shell out purely to discover the
    environment, and both are reached constantly and incidentally:

    - ``get_compose_cmd()`` runs ``docker compose version`` -- on **every
      call**, with no caching, from ten modules.
    - ``get_docker_socket_path()`` runs ``docker context inspect``, inside a
      bare ``except Exception`` that hides whatever it did.

    Neither carries test value: no assertion in this suite depends on which
    Compose binary the developer happens to have. They were simply the most
    frequent way the suite reached the daemon -- 22 of the 117 measured calls
    were ``docker compose version`` alone.

    A test that wants to exercise the discovery logic itself patches these
    back, or marks itself ``needs_docker``.
    """
    if request.node.get_closest_marker("needs_docker"):
        return

    _patch_in_every_importer(
        monkeypatch, "ldm_core.utils", "get_compose_cmd", lambda: ["docker", "compose"]
    )
    _patch_in_every_importer(
        monkeypatch,
        "ldm_core.utils",
        "get_docker_socket_path",
        lambda: "/var/run/docker.sock",
    )

    # `reclaim_volume_permissions()` mutates the filesystem via
    # `docker run --rm ... alpine chown/chmod`, and is reached from ~20 call
    # sites across snapshot/, pipelines/ and handlers/.
    #
    # It is gated behind `platform.system() == "linux"` (pipelines/run.py:1818),
    # so it is invisible to a macOS measurement and fires on every Linux CI run
    # -- three tests reached the daemon through it while this suite measured
    # zero. A platform-gated Docker call is the one offender a single-platform
    # baseline cannot see; see docs/TESTING.md.
    #
    # Every call site imports it *inside* the function, so the name is
    # re-resolved from `ldm_core.utils` at call time -- patching the importing
    # module would do nothing, and patching the source module reaches all of
    # them. True is the success path callers branch on.
    if not request.node.get_closest_marker("exercises_docker_helper"):
        _patch_in_every_importer(
            monkeypatch,
            "ldm_core.utils",
            "reclaim_volume_permissions",
            lambda *_a, **_k: True,
        )

    # DockerService is LDM's Docker facade: every static on it
    # (is_running/exists/get_status/inspect/stop/rm/start/logs/exec/...) funnels
    # through the module-scope `run_command` imported in docker_service.py.
    # That single name is how 26 of the 36 remaining offenders reached the
    # daemon, asking the developer's machine questions like
    # `docker ps -q -f name=^liferay-search-global$`.
    #
    # Stubbing it here rather than in 26 tests across 12 files is deliberate:
    # the boundary belongs at the facade, and a per-test patch is a thing to
    # forget -- #1365 fixed exactly one of these by hand and the other ten in
    # the same file survived another eight months.
    #
    # "" is the honest default: no container, not running, no such context.
    # A test that needs a different answer patches the DockerService method it
    # cares about, which replaces the method outright and is unaffected by this.
    def _no_docker(*_args, **_kwargs):
        return ""

    monkeypatch.setattr("ldm_core.docker_service.run_command", _no_docker, raising=True)


@pytest.fixture(autouse=True)
def block_real_docker(request, monkeypatch):
    """Fails any test that reaches the real Docker daemon (#1409).

    Measured before this existed: **117 Docker invocations from 74 tests** in a
    single run of ``ldm_core/tests``. Among them a unit test running
    ``docker exec`` inside the developer's own ``liferay-search-global``, four
    doing ``docker rm -f liferay-proxy-global``, and one creating a real
    ``wsl`` Docker context pointing at ``ssh://dev@192.168.1.10``.

    Two design points, both from measurement rather than from reading:

    - **The hook belongs at the ``subprocess`` boundary, not at
      ``CommandRunner``.** Of those 117 calls only 81 went through
      ``CommandRunner.run``; the other 36 come from the ~20 places in
      ``ldm_core/{snapshot,runtime,workspace}`` that call ``subprocess``
      directly. A guard on the wrapper alone would police two thirds of the
      problem and report success.
    - **It intercepts, it does not mock.** ``docs/TESTING.md`` warns that
      globally replacing stdlib machinery corrupts unrelated tests. Anything
      that is not the Docker CLI is passed straight through to the real
      function untouched; only a Docker argv is stopped.

    A test that genuinely needs the daemon marks itself::

        @pytest.mark.needs_docker

    and is then allowed through. Run without them via ``-m "not needs_docker"``.
    """
    needs_docker = bool(request.node.get_closest_marker("needs_docker"))
    allow_protected = bool(request.node.get_closest_marker("spawns_protected_binary"))
    if needs_docker and allow_protected:
        # Nothing left to police for this test.
        return

    import subprocess

    real_run = subprocess.run
    real_popen = subprocess.Popen

    def _fail(cmd):
        pytest.fail(
            "This test reached the real Docker daemon (LDM-#1409).\n"
            f"    test:    {request.node.nodeid}\n"
            f"    command: {_docker_argv(cmd)}\n"
            "\n"
            "Tests must not touch the machine's containers, volumes or "
            "contexts. Patch at the call site -- note that DockerService's "
            "static methods call a module-scope run_command, so patching the "
            "manager's copy does not reach them (see test_infra.py, #1365).\n"
            "If the test genuinely requires a daemon, mark it "
            "@pytest.mark.needs_docker.",
            pytrace=False,
        )

    def _fail_protected(cmd):
        pytest.fail(
            "This test spawned a protected binary (LDM-#1898/#1899).\n"
            f"    test:    {request.node.nodeid}\n"
            f"    command: {_protected_argv(cmd)}\n"
            "\n"
            "Endpoint protection watches these names and acts on a launch "
            "from a non-whitelisted path -- it does not care that the file is "
            "a stub this test wrote seconds ago. It has killed the "
            "developer's terminal mid-session.\n"
            "\n"
            "Record at the call that WOULD spawn instead; the observation is "
            "strictly better, because you capture the exact argv:\n"
            "\n"
            "    def _record(self, argv, **_kw):\n"
            "        self.invoked.append(str(argv[0]))\n"
            "        return subprocess.CompletedProcess(argv, 0, out, '')\n"
            "\n"
            "    with patch('ldm_core.handlers.share.subprocess.run', "
            "self._record):\n"
            "        ...\n"
            "\n"
            "Keep stub files real -- .exists() and .resolve() must be genuinely "
            "observed -- but do not chmod them executable, and name them "
            "something no agent watches for. If a test genuinely must spawn "
            "one, mark it @pytest.mark.spawns_protected_binary and say why.",
            pytrace=False,
        )

    def guarded_run(cmd, *args, **kwargs):
        if not needs_docker and _docker_argv(cmd):
            _fail(cmd)
        if not allow_protected and _protected_argv(cmd):
            _fail_protected(cmd)
        return real_run(cmd, *args, **kwargs)

    class GuardedPopen(real_popen):  # type: ignore[misc,valid-type]
        def __init__(self, cmd, *args, **kwargs):
            if not needs_docker and _docker_argv(cmd):
                _fail(cmd)
            if not allow_protected and _protected_argv(cmd):
                _fail_protected(cmd)
            super().__init__(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)
