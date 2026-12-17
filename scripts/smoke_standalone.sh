#!/usr/bin/env bash
# Smoke-test a self-contained macOS/Linux archive (LDM-#2714, #2537).
#
#   scripts/smoke_standalone.sh <ldm-<target>.tar.gz> <expected version>
#
# Unpacks it the way the installer will (one `ldm/` folder), into a path with
# a space, and runs it through a symlink, as a PATH entry such as
# ~/.local/bin/ldm -> ~/liferay/ldm/bin/ldm would. Asserts the output, not just
# the exit status (LDM-#1437), and asserts the build's two promises: the
# interpreter is the bundled one, and nothing is unpacked to ~/.shiv.
set -euo pipefail

archive="$1"
expected="$2"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
install_dir="$work/liferay home"
mkdir -p "$install_dir" "$work/path"

tar -xzf "$archive" -C "$install_dir"
root="$install_dir/ldm"
ln -s "$root/bin/ldm" "$work/path/ldm"

# How many ldm_* extractions ~/.shiv holds. A fresh runner has no ~/.shiv at
# all, and a bare `find` on it fails the pipeline under pipefail, ending the
# script silently before any check runs.
shiv_count() {
    if [ -d "$HOME/.shiv" ]; then
        find "$HOME/.shiv" -maxdepth 1 -name 'ldm_*' | wc -l | tr -d ' '
    else
        echo 0
    fi
}

shiv_before="$(shiv_count)"

out="$("$work/path/ldm" --version 2>/dev/null || true)"
if ! printf '%s' "$out" | grep -qF -- "$expected"; then
    echo "::error::$archive: 'ldm --version' printed '$out', expected it to contain '$expected'."
    exit 1
fi
echo "  ldm --version -> $out"

# The process must be the bundled interpreter, not one found on PATH.
exe="$("$root/python/bin/python3" -I -c 'import sys; print(sys.executable)')"
case "$exe" in
    "$root"/python/*) echo "  interpreter -> $exe" ;;
    *)
        echo "::error::$archive: sys.executable is '$exe', not inside '$root/python'."
        exit 1
        ;;
esac
loaded="$("$root/python/bin/python3" -I -c 'import ldm_core, os; print(os.path.realpath(ldm_core.__file__))')"
case "$loaded" in
    "$(cd "$root" && pwd -P)"/python/*) echo "  ldm_core -> $loaded" ;;
    *)
        echo "::error::$archive: ldm_core was imported from '$loaded', outside the archive."
        exit 1
        ;;
esac

# The tray's macOS backend: pystray imports PyObjC's AppKit and Quartz. The
# build installs them by name because pip skips `sys_platform == "darwin"`
# markers when cross-installing from Linux -- v2.28.0-pre.2 shipped without
# them and the tray could not start.
if [ "$(uname -s)" = Darwin ]; then
    if ! "$root/python/bin/python3" -I -c 'import objc, AppKit, Quartz, pystray' 2>&1; then
        echo "::error::$archive: the bundled Python cannot import PyObjC and pystray, so 'ldm tray' cannot start."
        exit 1
    fi
    echo "  tray backend -> PyObjC and pystray import"
fi

(cd "$work" && "$work/path/ldm" init test-project-standalone -y --no-up)

shiv_after="$(shiv_count)"
if [ "$shiv_after" != "$shiv_before" ]; then
    echo "::error::$archive: running it added an ldm_* extraction to ~/.shiv ($shiv_before -> $shiv_after)."
    exit 1
fi
echo "  ~/.shiv untouched ($shiv_after ldm_* entries)"
