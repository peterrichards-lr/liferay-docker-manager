#!/bin/sh
# Install LDM (Liferay Docker Manager) into a folder you own -- no sudo (LDM-#2511).
#
#   curl -fsSL https://github.com/peterrichards-lr/liferay-docker-manager/releases/latest/download/install.sh | sh
#   curl -fsSL <same url> | sh -s -- --version v2.28.0
#
# For LDM v2.28.0 and later. It downloads the release archive for this machine,
# checks it against the release's checksums.txt, unpacks it into ~/liferay/ldm
# (an existing ~/Liferay is reused, never renamed) and puts ldm on your PATH.
# Running it again upgrades or repairs the install in place, atomically.
#
# Options:
#   --version vX.Y.Z      install this release (default: the latest)
#   --archive FILE        install from a downloaded archive (needs --checksums)
#   --checksums FILE      checksums.txt to verify against (default: downloaded)
#   --base-url URL        folder holding the release assets (mirrors, tests)
#   --prefix DIR          install folder (default: ~/liferay/ldm)
#   --no-path             do not touch PATH, shell profiles or ~/.local/bin
#   --dry-run             say what would happen, change nothing
#   -h, --help            show this help
#
# Environment:
#   LDM_INSTALL_SKIP_RUN_CHECK=1   do not run the unpacked `ldm --version`
#                                  before swapping it in.
#   LDM_INSTALL_TEST_UID, LDM_INSTALL_TEST_UNAME_S, LDM_INSTALL_TEST_UNAME_M,
#   LDM_INSTALL_TEST_LIBC          TEST-ONLY overrides for `id -u`, `uname -s`,
#                                  `uname -m` and the C library (glibc|musl),
#                                  so the refusals can be tested on any host.
#   LDM_INSTALL_TEST_FAIL_SWAP=1   TEST-ONLY: fail after the current install is
#                                  moved aside, to prove it is put back.
#                                  Never set any of these for a real install.
#
# Parity: scripts/install.ps1 is the Windows twin; keep the two in step.

set -eu

REPO_RELEASES="https://github.com/peterrichards-lr/liferay-docker-manager/releases"
RC_BEGIN="# >>> ldm installer >>>"
RC_END="# <<< ldm installer <<<"

VERSION=""
ARCHIVE=""
CHECKSUMS=""
BASE_URL=""
PREFIX=""
NO_PATH=0
DRY_RUN=0

say() { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF_USAGE'
Install LDM into a folder you own, without sudo (LDM v2.28.0 and later).

Usage: install.sh [options]
  --version vX.Y.Z   install this release (default: the latest)
  --archive FILE     install from a downloaded archive (needs --checksums)
  --checksums FILE   checksums.txt to verify against (default: downloaded)
  --base-url URL     folder holding the release assets (mirrors, tests)
  --prefix DIR       install folder (default: ~/liferay/ldm)
  --no-path          do not touch PATH, shell profiles or ~/.local/bin
  --dry-run          say what would happen, change nothing
  -h, --help         show this help
EOF_USAGE
}

need_arg() {
  [ "$#" -ge 2 ] && [ -n "$2" ] || die "$1 needs a value."
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --version) need_arg "$@"; VERSION=$2; shift 2 ;;
    --version=*) VERSION=${1#*=}; shift ;;
    --archive) need_arg "$@"; ARCHIVE=$2; shift 2 ;;
    --archive=*) ARCHIVE=${1#*=}; shift ;;
    --checksums) need_arg "$@"; CHECKSUMS=$2; shift 2 ;;
    --checksums=*) CHECKSUMS=${1#*=}; shift ;;
    --base-url) need_arg "$@"; BASE_URL=$2; shift 2 ;;
    --base-url=*) BASE_URL=${1#*=}; shift ;;
    --prefix) need_arg "$@"; PREFIX=$2; shift 2 ;;
    --prefix=*) PREFIX=${1#*=}; shift ;;
    --no-path) NO_PATH=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (see --help)." ;;
  esac
done

# --- Who and where -----------------------------------------------------------

UID_NOW=${LDM_INSTALL_TEST_UID:-$(id -u)}
if [ "$UID_NOW" = 0 ]; then
  die "Do not run this installer as root or with sudo. LDM installs into your own home folder and needs no administrator rights. Run it again as your normal user."
fi

[ -n "${HOME:-}" ] && [ -d "$HOME" ] || die "HOME is not set to an existing folder."

OS_NAME=${LDM_INSTALL_TEST_UNAME_S:-$(uname -s)}
ARCH_NAME=${LDM_INSTALL_TEST_UNAME_M:-$(uname -m)}

case "$OS_NAME" in
  Darwin)
    # An arm64 Mac running this shell under Rosetta reports x86_64; the native
    # build is the right one there.
    if [ -z "${LDM_INSTALL_TEST_UNAME_M:-}" ] && [ "$ARCH_NAME" = x86_64 ] \
       && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" = 1 ]; then
      ARCH_NAME=arm64
    fi
    case "$ARCH_NAME" in
      arm64|aarch64) ASSET="ldm-macos-arm64.tar.gz" ;;
      x86_64|amd64) ASSET="ldm-macos-x86_64.tar.gz" ;;
      *) die "Unsupported macOS architecture: $ARCH_NAME. LDM ships for arm64 and x86_64." ;;
    esac
    ;;
  Linux)
    LIBC=${LDM_INSTALL_TEST_LIBC:-}
    if [ -z "$LIBC" ]; then
      LIBC=glibc
      if ls /lib/ld-musl-* >/dev/null 2>&1 || (ldd --version 2>&1 | grep -qi musl); then
        LIBC=musl
      fi
    fi
    if [ "$LIBC" = musl ]; then
      die "This Linux uses the musl C library (for example Alpine). LDM's Linux build needs glibc. Use a glibc distribution (Debian, Ubuntu, Fedora, ...) or install LDM from source with pip."
    fi
    case "$ARCH_NAME" in
      x86_64|amd64) ASSET="ldm-linux-x86_64.tar.gz" ;;
      aarch64|arm64) ASSET="ldm-linux-aarch64.tar.gz" ;;
      *) die "Unsupported Linux architecture: $ARCH_NAME. LDM ships for x86_64 and aarch64." ;;
    esac
    ;;
  *)
    die "Unsupported operating system: $OS_NAME. This installer is for macOS and Linux (including WSL2); on Windows use install.ps1."
    ;;
esac

# --- Version and sources -----------------------------------------------------

if [ -n "$VERSION" ]; then
  case "$VERSION" in
    v*) ;;
    *) VERSION="v$VERSION" ;;
  esac
  case "$VERSION" in
    v[0-9]*.[0-9]*.[0-9]*) ;;
    *) die "--version must look like v2.28.0 or v2.28.0-pre.1, not '$VERSION'." ;;
  esac
  case "${VERSION#v}" in
    *[!0-9A-Za-z.-]*) die "--version contains unexpected characters: '$VERSION'." ;;
  esac
fi

if [ -n "$ARCHIVE" ] && [ -z "$CHECKSUMS" ]; then
  die "--archive needs --checksums too: the archive is only installed once it matches checksums.txt."
fi
if [ -n "$ARCHIVE" ] && [ ! -f "$ARCHIVE" ]; then
  die "Archive not found: $ARCHIVE"
fi
if [ -n "$CHECKSUMS" ] && [ ! -f "$CHECKSUMS" ]; then
  die "Checksums file not found: $CHECKSUMS"
fi

if [ -z "$BASE_URL" ]; then
  if [ -n "$VERSION" ]; then
    BASE_URL="$REPO_RELEASES/download/$VERSION"
  else
    BASE_URL="$REPO_RELEASES/latest/download"
  fi
fi
BASE_URL=${BASE_URL%/}

# --- Install folder ----------------------------------------------------------

# The liferay folder as it is stored in HOME. An existing folder whose name
# differs only in case (~/Liferay) is reused and never renamed: on a
# case-insensitive disk it is the same folder anyway, and other tools and
# documents may refer to it by that name.
liferay_dir() {
  _found=""
  for _entry in "$HOME"/*; do
    [ -d "$_entry" ] || continue
    _base=${_entry##*/}
    if [ "$_base" = liferay ]; then
      _found=liferay
      break
    fi
    if [ -z "$_found" ] && [ "$(printf '%s' "$_base" | tr '[:upper:]' '[:lower:]')" = liferay ]; then
      _found=$_base
    fi
  done
  printf '%s\n' "${_found:-liferay}"
}

if [ -z "$PREFIX" ]; then
  PREFIX="$HOME/$(liferay_dir)/ldm"
fi
case "$PREFIX" in
  /*) ;;
  *) PREFIX="$(pwd)/$PREFIX" ;;
esac
PREFIX=${PREFIX%/}
[ -n "$PREFIX" ] && [ "$PREFIX" != "$HOME" ] || die "Refusing to install into '$PREFIX'."
PARENT=$(dirname "$PREFIX")
BIN_DIR="$PREFIX/bin"
LOCAL_BIN="$HOME/.local/bin"

# An existing folder at the prefix is replaced wholesale, so it must be an LDM
# install (or empty). Anything else is the user's and is left alone.
if [ -e "$PREFIX" ] && [ ! -d "$PREFIX" ]; then
  die "$PREFIX exists and is not a folder."
fi
if [ -d "$PREFIX" ] && [ -n "$(ls -A "$PREFIX" 2>/dev/null)" ] \
   && [ ! -f "$PREFIX/BUILD.json" ] && [ ! -f "$PREFIX/bin/ldm" ] && [ ! -f "$PREFIX/ldm" ]; then
  die "$PREFIX is not empty and does not look like an LDM install. Choose another --prefix, or move its contents away."
fi

# --- PATH plan ---------------------------------------------------------------

on_path() {
  case ":${PATH:-}:" in
    *":$1:"*) return 0 ;;
    *) return 1 ;;
  esac
}

# How ldm reaches PATH: link (into ~/.local/bin), rc (profile block), none.
# The ~/.local/bin link is ours to (re)write only when it is absent or already
# points at this install: a pipx or pip --user ldm there is left alone.
link_is_ours() {
  [ ! -e "$LOCAL_BIN/ldm" ] && [ ! -L "$LOCAL_BIN/ldm" ] && return 0
  [ -L "$LOCAL_BIN/ldm" ] && [ "$(readlink "$LOCAL_BIN/ldm")" = "$BIN_DIR/ldm" ]
}

PATH_MODE=none
RC1=""
RC2=""
if [ "$NO_PATH" = 0 ]; then
  if [ -d "$LOCAL_BIN" ] && on_path "$LOCAL_BIN" && link_is_ours; then
    PATH_MODE="link"
  else
    PATH_MODE=rc
    case "${SHELL:-}" in
      */zsh) RC1="$HOME/.zshrc" ;;
      */bash)
        RC1="$HOME/.bashrc"
        if [ "$OS_NAME" = Darwin ]; then
          # macOS terminals start login shells, which read the first of these
          # that exists. Creating .bash_profile would hide an existing .profile.
          if [ -f "$HOME/.bash_profile" ]; then
            RC2="$HOME/.bash_profile"
          elif [ -f "$HOME/.bash_login" ]; then
            RC2="$HOME/.bash_login"
          else
            RC2="$HOME/.profile"
          fi
        fi
        ;;
      *) RC1="$HOME/.profile" ;;
    esac
  fi
fi

say "LDM installer"
say "  Platform : $OS_NAME $ARCH_NAME -> $ASSET"
say "  Release  : ${VERSION:-latest}"
if [ -n "$ARCHIVE" ]; then
  say "  Archive  : $ARCHIVE"
else
  say "  Source   : $BASE_URL/$ASSET"
fi
say "  Checksums: ${CHECKSUMS:-$BASE_URL/checksums.txt}"
say "  Install  : $PREFIX"
case "$PATH_MODE" in
  link) say "  PATH     : link $LOCAL_BIN/ldm -> $BIN_DIR/ldm" ;;
  rc) say "  PATH     : add $BIN_DIR to $RC1${RC2:+ and $RC2}" ;;
  none) say "  PATH     : unchanged (--no-path)" ;;
esac

if [ "$DRY_RUN" = 1 ]; then
  say ""
  say "Dry run: nothing was downloaded or changed."
  exit 0
fi

# --- Tools -------------------------------------------------------------------

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    die "Neither sha256sum nor shasum is available to verify the download."
  fi
}

fetch() {
  # fetch URL DEST
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 2 -o "$2" "$1" || die "Download failed: $1"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$2" "$1" || die "Download failed: $1"
  else
    die "Neither curl nor wget is available to download LDM."
  fi
  [ -s "$2" ] || die "Downloaded an empty file from $1"
}

# --- Stage -------------------------------------------------------------------

mkdir -p "$PARENT" || die "Could not create $PARENT."
STAGE=$(mktemp -d "$PARENT/.ldm-install.XXXXXX") || die "Could not create a staging folder in $PARENT."
BACKUP="$STAGE/previous"
SWAPPING=0

cleanup() {
  _rc=$?
  if [ "$SWAPPING" = 1 ] && [ -d "$BACKUP" ]; then
    # Interrupted mid-swap: put the previous install back.
    if [ -e "$PREFIX" ]; then
      rm -rf "$PREFIX" 2>/dev/null || true
    fi
    if mv "$BACKUP" "$PREFIX" 2>/dev/null; then
      printf 'The previous install at %s was restored.\n' "$PREFIX" >&2
    else
      printf 'ERROR: could not restore the previous install; it is at %s\n' "$BACKUP" >&2
      exit "${_rc:-1}"
    fi
  fi
  rm -rf "$STAGE" 2>/dev/null || true
  exit "$_rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir "$STAGE/download" "$STAGE/unpack"

if [ -n "$ARCHIVE" ]; then
  ARCHIVE_FILE=$ARCHIVE
else
  ARCHIVE_FILE="$STAGE/download/$ASSET"
  say ""
  say "Downloading $ASSET ..."
  fetch "$BASE_URL/$ASSET" "$ARCHIVE_FILE"
fi
if [ -n "$CHECKSUMS" ]; then
  CHECKSUMS_FILE=$CHECKSUMS
else
  CHECKSUMS_FILE="$STAGE/download/checksums.txt"
  fetch "$BASE_URL/checksums.txt" "$CHECKSUMS_FILE"
fi

# --- Verify ------------------------------------------------------------------

# Entry for NAME in sha256sum format ("<hex>  NAME", or "<hex> *NAME").
checksum_entry() {
  awk -v n="$1" '$2 == n || $2 == "*" n { print tolower($1) }' "$CHECKSUMS_FILE"
}

ENTRY_NAME=$ASSET
ARCHIVE_BASE=${ARCHIVE_FILE##*/}
if [ -n "$ARCHIVE" ] && [ "$ARCHIVE_BASE" != "$ASSET" ] && [ -n "$(checksum_entry "$ARCHIVE_BASE")" ]; then
  die "$ARCHIVE_BASE is not the build for this machine; it needs $ASSET."
fi
EXPECTED=$(checksum_entry "$ENTRY_NAME")
[ -n "$EXPECTED" ] || die "checksums.txt has no entry for $ENTRY_NAME. Nothing was installed."
[ "$(printf '%s\n' "$EXPECTED" | wc -l | tr -d ' ')" = 1 ] || die "checksums.txt has more than one entry for $ENTRY_NAME. Nothing was installed."
ACTUAL=$(sha256_of "$ARCHIVE_FILE" | tr '[:upper:]' '[:lower:]')
if [ "$ACTUAL" != "$EXPECTED" ]; then
  die "Checksum mismatch for $ENTRY_NAME (expected $EXPECTED, got $ACTUAL). Nothing was installed."
fi
say "Verified SHA-256 of $ENTRY_NAME."

# --- Unpack ------------------------------------------------------------------

tar -xzf "$ARCHIVE_FILE" -C "$STAGE/unpack" || die "Could not unpack $ARCHIVE_BASE."
NEW="$STAGE/unpack/ldm"
TOP=$(ls -A "$STAGE/unpack")
[ "$TOP" = ldm ] && [ -d "$NEW" ] || die "$ARCHIVE_BASE does not contain a single ldm/ folder. Nothing was installed."
[ -f "$NEW/bin/ldm" ] || die "$ARCHIVE_BASE has no ldm/bin/ldm. Nothing was installed."
[ -f "$NEW/BUILD.json" ] || die "$ARCHIVE_BASE has no ldm/BUILD.json. Nothing was installed."

if [ "$OS_NAME" = Darwin ] && command -v xattr >/dev/null 2>&1; then
  # A browser-downloaded --archive carries the quarantine flag into every file.
  xattr -dr com.apple.quarantine "$NEW" 2>/dev/null || true
fi

BUILD_VERSION=$(sed -n 's/.*"ldm"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$NEW/BUILD.json" | head -n 1)
if [ -n "$VERSION" ] && [ -n "$BUILD_VERSION" ] && [ "${BUILD_VERSION#v}" != "${VERSION#v}" ]; then
  die "The archive is LDM $BUILD_VERSION, not the requested $VERSION. Nothing was installed."
fi

if [ "${LDM_INSTALL_SKIP_RUN_CHECK:-0}" != 1 ]; then
  if ! "$NEW/bin/ldm" --version >/dev/null 2>&1; then
    die "The unpacked ldm did not start (ldm --version failed). Nothing was installed."
  fi
fi

# --- Swap --------------------------------------------------------------------

SWAPPING=1
if [ -e "$PREFIX" ]; then
  mv "$PREFIX" "$BACKUP" || die "Could not move the current install aside. Is ldm running?"
fi
[ "${LDM_INSTALL_TEST_FAIL_SWAP:-0}" != 1 ] || die "Simulated failure during the swap (LDM_INSTALL_TEST_FAIL_SWAP)."
mv "$NEW" "$PREFIX" || die "Could not move the new install into place."
SWAPPING=0
rm -rf "$BACKUP" 2>/dev/null || true
say "Installed LDM ${BUILD_VERSION:-} into $PREFIX"

# --- PATH --------------------------------------------------------------------

PATH_NOTE=""
case "$PATH_MODE" in
  link)
    ln -sfn "$BIN_DIR/ldm" "$LOCAL_BIN/ldm"
    say "Linked $LOCAL_BIN/ldm -> $BIN_DIR/ldm"
    ;;
  rc)
    case "$BIN_DIR" in
      *[\"\$\`\\]*)
        PATH_NOTE="manual"
        warn "$BIN_DIR contains characters that cannot be written safely to a shell profile."
        ;;
      *)
        for rc in "$RC1" "$RC2"; do
          [ -n "$rc" ] || continue
          if [ -f "$rc" ] && grep -qF "$RC_BEGIN" "$rc" 2>/dev/null; then
            if grep -qF "\"$BIN_DIR\"" "$rc" 2>/dev/null; then
              say "$rc already puts $BIN_DIR on PATH."
            else
              warn "$rc already has an LDM installer block for another folder; it was left as it is. Edit it to use $BIN_DIR."
            fi
            continue
          fi
          {
            printf '\n%s\n' "$RC_BEGIN"
            printf '%s\n' "# Added by the LDM installer. Delete this block to undo it."
            # shellcheck disable=SC2016  # $PATH is for the profile to expand, not this script
            printf 'case ":$PATH:" in *":%s:"*) ;; *) export PATH="%s:$PATH" ;; esac\n' "$BIN_DIR" "$BIN_DIR"
            printf '%s\n' "$RC_END"
          } >>"$rc" || { warn "Could not write to $rc."; PATH_NOTE="manual"; continue; }
          say "Added $BIN_DIR to PATH in $rc"
          PATH_NOTE="restart"
        done
        ;;
    esac
    ;;
esac

# --- Other copies on PATH ----------------------------------------------------

case "$PATH_MODE" in
  rc) EFFECTIVE_PATH="$BIN_DIR:${PATH:-}" ;;
  *) EFFECTIVE_PATH=${PATH:-} ;;
esac
FIRST=""
_ifs=$IFS
IFS=:
for _dir in $EFFECTIVE_PATH; do
  [ -n "$_dir" ] || continue
  # A link to this install's launcher counts whatever its mode: it is this
  # install, and the launcher it points at may not be in place yet.
  if { [ -x "$_dir/ldm" ] && [ ! -d "$_dir/ldm" ]; } ||
    { [ -L "$_dir/ldm" ] && [ "$(readlink "$_dir/ldm")" = "$BIN_DIR/ldm" ]; }; then
    FIRST="$_dir/ldm"
    break
  fi
done
IFS=$_ifs
# Whether the first `ldm` on PATH already runs this install: the launcher
# itself, or a link to it such as the one `ldm upgrade` leaves at an older
# install's path. Then there is nothing for the user to add to PATH.
REACHES=0
if [ -n "$FIRST" ]; then
  if [ "$FIRST" = "$BIN_DIR/ldm" ] || { [ -L "$FIRST" ] && [ "$(readlink "$FIRST")" = "$BIN_DIR/ldm" ]; }; then
    REACHES=1
  fi
fi
if [ -n "$FIRST" ] && [ "$REACHES" = 0 ]; then
  warn "$FIRST comes first on your PATH, so 'ldm' will still run that copy, not this install."
  say "  Remove it to use this install (it may need your password if it is root-owned):"
  say "    rm $FIRST"
fi

# --- Next step ---------------------------------------------------------------

say ""
case "$PATH_MODE:$PATH_NOTE" in
  rc:restart)
    say "Open a new terminal, or run this in the current one:"
    say "    export PATH=\"$BIN_DIR:\$PATH\""
    ;;
  rc:manual|none:*)
    if [ "$REACHES" = 1 ]; then
      say "'ldm' on your PATH ($FIRST) already runs this install."
    else
      say "To use ldm, put $BIN_DIR on your PATH, for example:"
      say "    export PATH=\"$BIN_DIR:\$PATH\""
    fi
    ;;
esac
say "Then check the install with:  ldm doctor"
