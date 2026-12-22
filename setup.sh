#!/usr/bin/env bash
# Prepare the local A7C II Tools workspace without tracking large binary assets in git.
#
# Usage:
#   ./setup.sh            Hydrate Python env, macOS host tools, and pinned Release assets
#   ./setup.sh check      Read-only environment & asset health check (touches nothing)
#   ./setup.sh --all      Also fetch optional full-res comparison gallery & Windows sources
#
# Never opens USB or accesses a camera.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"

ASSETS_TAG="${A7C2_ASSETS_TAG:-assets-v3.11}"
ASSETS_REPO="${A7C2_ASSETS_REPO:-tizee/a7c2-tools}"
ASSETS_URL="${A7C2_ASSETS_URL:-https://github.com/${ASSETS_REPO}/releases/download/${ASSETS_TAG}}"

# Pinned SHA-256 digests from Release assets-v3.11/SHA256SUMS.txt
SHA_LOOKS="4421ebd1d5a1e664b6bc814ea2ce8ab79d5cfbd714fe81bd69d45c9bd1953017"
SHA_PORTRAIT="1d85e65ed7b94652723a773aff56c9ad79303ac85e5268957d7957da81570bd8"
SHA_SSH="a42bd6ffa045a9412d55b974d79ea6509692d3744d780fb9921f262d8e74c759"
SHA_WIN_SRC="fd8ea0c90c99c240b52b080bbe7a45d4fdd68c8e1ae4c9fe4881c2cbad191b3d"
SHA_GALLERY="b45fad11ba05a783e891d5a670db66d1eb3298b13a70a48424dc5bc74e78f7eb"

# Custom-look compiler calibration data (copied from upstream v3.20 app bundle), pinned separately.
COMPILER_TAG="${A7C2_COMPILER_ASSETS_TAG:-assets-v3.17}"
COMPILER_URL="${A7C2_COMPILER_ASSETS_URL:-https://github.com/${ASSETS_REPO}/releases/download/${COMPILER_TAG}}"
SHA_COMPILER="13491471534e1433abe9f2be5d20254064df52b7285b61faba9a2215331d4949"
COMPILER_FILES="src/looks/looktool/r5fit/data/context.npz src/looks/looktool/r5fit/data/inputs.npz src/looks/assets/cube-dcp-base.dcp"

MODE="setup"
INCLUDE_ALL=0
for arg in "$@"; do
  case "$arg" in
    check) MODE="check" ;;
    --all) INCLUDE_ALL=1 ;;
    -h|--help)
      sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

say() { printf '[%s] %s\n' "$(date +%T)" "$*"; }
ok()  { printf '  ✓ %s\n' "$*"; }
bad() { printf '  ✗ %s\n      → %s\n' "$1" "$2"; MISSING=$((MISSING + 1)); }

sha256_file() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    sha256sum "$1" | awk '{print $1}'
  fi
}

fetch_verified_tar() {
  local archive="$1" expected_sha="$2" target_dir="$3" base_url="${4:-$ASSETS_URL}"
  local tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/a7c2-setup.XXXXXX")"
  trap 'rm -rf "$tmp"' RETURN
  say "Downloading $archive ..."
  curl -fsSL --retry 3 "${base_url}/${archive}" -o "$tmp/$archive"
  local actual_sha
  actual_sha="$(sha256_file "$tmp/$archive")"
  if [ "$actual_sha" != "$expected_sha" ]; then
    echo "ERROR: SHA-256 mismatch for $archive (expected $expected_sha, got $actual_sha)" >&2
    exit 1
  fi
  mkdir -p "$target_dir"
  tar -xzf "$tmp/$archive" -C "$target_dir"
  ok "$archive verified and extracted -> $target_dir"
}

compiler_data_present() {
  local f
  for f in $COMPILER_FILES; do [ -f "$f" ] || return 1; done
}

check_python_runtime() {
  [ -x "$HERE/.venv/bin/python" ] || return 1
  "$HERE/.venv/bin/python" -c "
import keystone, unicorn, capstone, ziglang, libusb_package, PySide6, scipy
from Cryptodome.Cipher import AES
ks = keystone.Ks(keystone.KS_ARCH_ARM64, keystone.KS_MODE_LITTLE_ENDIAN)
assert ks.asm('mov x0, 1')[1] == 1
" >/dev/null 2>&1
}

check_all() {
  MISSING=0
  say "1. Host tools"
  if command -v uv >/dev/null 2>&1; then
    ok "uv ($(uv --version))"
  else
    bad "uv not found" "Install uv: https://docs.astral.sh/uv/"
  fi

  if [ "$(uname -s)" = "Darwin" ]; then
    if [ -x src/desktopapp/assets/image-tools/debugfs ] && [ -x src/desktopapp/assets/image-tools/e2fsck ]; then
      ok "macOS image tools (debugfs, e2fsck)"
    else
      bad "macOS debugfs/e2fsck missing" "brew install e2fsprogs && ./setup.sh"
    fi
  fi

  say "2. Python environment (.venv)"
  if check_python_runtime; then
    ok ".venv Python 3.11 + native runtime deps (PySide6, keystone, unicorn, capstone, ziglang, libusb, scipy)"
  else
    bad ".venv missing or incomplete (or libkeystone.dylib missing)" "Run ./setup.sh"
  fi

  say "3. External Release assets (${ASSETS_REPO}@${ASSETS_TAG})"
  if [ -f desktop-assets/presets/default-six-v1/slot1.a7look ] && [ -f desktop-assets/presets/default-six-v1/slot6.a7look ]; then
    ok "Default six Creative Looks (desktop-assets/presets/default-six-v1/)"
  else
    bad "Default six Creative Looks missing" "Run ./setup.sh"
  fi

  if [ -f src/desktopapp/assets/m4-602-portrait/image_00_23_IPSX.uxc ] && [ -f src/desktopapp/assets/m4-602-portrait/image_02_23_IPSX.uxc ]; then
    ok "Portrait UI resources (src/desktopapp/assets/m4-602-portrait/)"
  else
    bad "Portrait UI resources missing" "Run ./setup.sh"
  fi

  if [ -x desktop-assets/ssh/dropbear ] && [ -f desktop-assets/ssh/password.hash ]; then
    ok "SSH Dropbear ARM64 assets (desktop-assets/ssh/)"
  else
    bad "SSH Dropbear assets missing" "Run ./setup.sh"
  fi

  if compiler_data_present; then
    ok "Look compiler calibration data (${COMPILER_TAG}: context.npz, inputs.npz, cube-dcp-base.dcp)"
  else
    bad "Look compiler calibration data missing (custom A7Look generation unavailable)" "Run ./setup.sh"
  fi

  if [ "$MISSING" -ne 0 ]; then
    printf '\n%d item(s) missing. Run ./setup.sh to prepare the workspace.\n' "$MISSING"
    return 1
  fi
  printf '\nAll checks passed. Launch desktop app with: .venv/bin/python desktop.py\n'
  return 0
}

if [ "$MODE" = "check" ]; then
  check_all
  exit $?
fi

command -v uv >/dev/null 2>&1 || { echo "ERROR: uv is required. Install from https://docs.astral.sh/uv/" >&2; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "ERROR: curl is required." >&2; exit 1; }

# 1. Python 3.11 venv + full desktop runtime deps
if [ ! -x "$HERE/.venv/bin/python" ]; then
  say "Creating .venv (Python 3.11)..."
  uv venv --python 3.11 .venv
fi

if ! check_python_runtime; then
  say "Installing desktop runtime + test dependencies into .venv..."
  uv pip install --python .venv/bin/python -r desktop-requirements.txt pytest==8.3.5
  if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then
    ks_dir="$HERE/.venv/lib/python3.11/site-packages/keystone"
    if [ ! -e "$ks_dir/libkeystone.dylib" ]; then
      if command -v brew >/dev/null 2>&1 && [ -f "$(brew --prefix keystone 2>/dev/null || true)/lib/libkeystone.dylib" ]; then
        ln -sf "$(brew --prefix keystone)/lib/libkeystone.dylib" "$ks_dir/libkeystone.dylib"
        ok "Linked Homebrew arm64 libkeystone.dylib"
      else
        echo "ERROR: libkeystone.dylib missing on macOS arm64. Run: brew install keystone && ./setup.sh" >&2
        exit 1
      fi
    fi
  fi
fi

# 2. macOS ext2 image-tools (debugfs, e2fsck)
if [ "$(uname -s)" = "Darwin" ]; then
  if [ ! -x src/desktopapp/assets/image-tools/debugfs ] || [ ! -x src/desktopapp/assets/image-tools/e2fsck ]; then
    e2_prefix="$(brew --prefix e2fsprogs 2>/dev/null || true)"
    if [ -n "$e2_prefix" ] && [ -x "$e2_prefix/sbin/debugfs" ] && [ -x "$e2_prefix/sbin/e2fsck" ]; then
      mkdir -p src/desktopapp/assets/image-tools
      cp "$e2_prefix/sbin/debugfs" "$e2_prefix/sbin/e2fsck" src/desktopapp/assets/image-tools/
      chmod +x src/desktopapp/assets/image-tools/debugfs src/desktopapp/assets/image-tools/e2fsck
      ok "Copied debugfs and e2fsck from Homebrew e2fsprogs"
    else
      echo "ERROR: macOS debugfs/e2fsck missing. Run: brew install e2fsprogs && ./setup.sh" >&2
      exit 1
    fi
  fi
fi

# 3. External runtime assets from pinned Release
if [ ! -f desktop-assets/presets/default-six-v1/slot1.a7look ] || [ ! -f desktop-assets/presets/default-six-v1/slot6.a7look ]; then
  fetch_verified_tar "a7c2-default-six-looks-v3.11.tar.gz" "$SHA_LOOKS" "desktop-assets/presets"
fi

if [ ! -f src/desktopapp/assets/m4-602-portrait/image_00_23_IPSX.uxc ] || [ ! -f src/desktopapp/assets/m4-602-portrait/image_02_23_IPSX.uxc ]; then
  fetch_verified_tar "a7c2-portrait-resources-m4-602.tar.gz" "$SHA_PORTRAIT" "src/desktopapp/assets"
fi

if [ ! -x desktop-assets/ssh/dropbear ] || [ ! -f desktop-assets/ssh/password.hash ]; then
  fetch_verified_tar "a7c2-ssh-dropbear-arm64.tar.gz" "$SHA_SSH" "desktop-assets"
  chmod +x desktop-assets/ssh/dropbear
fi

if ! compiler_data_present; then
  fetch_verified_tar "a7c2-look-compiler-data.tar.gz" "$SHA_COMPILER" "." "$COMPILER_URL"
fi

if [ "$INCLUDE_ALL" = "1" ]; then
  if [ ! -d docs/images/film-comparison ]; then
    fetch_verified_tar "a7c2-film-comparisons.tar.gz" "$SHA_GALLERY" "docs/images"
  fi
  if [ ! -d src/desktopapp/assets/image-tools/sources ]; then
    fetch_verified_tar "a7c2-windows-image-tools-sources.tar.gz" "$SHA_WIN_SRC" "src/desktopapp/assets/image-tools"
  fi
fi

# 4. Final offline verification
say "Verifying hydrated assets and runtime..."
PYTHONPATH=src:src/looks "$HERE/.venv/bin/python" -c "
from desktopapp import imageedit, presets, portraitresources
imageedit.check_environment()
resolved = presets.resolve({'preset_pack': 'default-six-v1'})
assert len(resolved['looks']) == 6
assert len(portraitresources.targets()) == 3
print('  ✓ Offline asset contracts passed (6 looks, 3 portrait banks, image tools)')
"
check_all
