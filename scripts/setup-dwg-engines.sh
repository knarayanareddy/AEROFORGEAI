#!/usr/bin/env bash
# Install optional real DWG converters for AeroForge under a user-owned folder.
#
# No converter binary is bundled in the repository. This script downloads the
# pinned ODA File Converter AppImage and builds GNU LibreDWG from the pinned
# source release. Run it on Linux x86-64:
#
#   scripts/setup-dwg-engines.sh
#   scripts/setup-dwg-engines.sh --oda-only
#   scripts/setup-dwg-engines.sh --libredwg-only
#
# Environment:
#   AEROFORGE_DWG_TOOLS_DIR  install root (default: ~/.local/share/aeroforge/dwg-engines)
#   AEROFORGE_BUILD_JOBS     LibreDWG make jobs (default: nproc; use 1 on low-memory machines)
#   AEROFORGE_KEEP_DWG_BUILD set to 1 to keep the LibreDWG build directory
set -euo pipefail

ODA_URL="https://www.opendesign.com/guestfiles/get?filename=ODAFileConverter_QT6_lnxX64_11dll.AppImage"
ODA_SHA256="1a6dfa8e944ff544957df73b752db32129721a98fc7897f272783634a47760ce"
LIBREDWG_VERSION="0.15"
LIBREDWG_URL="https://github.com/LibreDWG/libredwg/releases/download/${LIBREDWG_VERSION}/libredwg-${LIBREDWG_VERSION}.tar.gz"
LIBREDWG_SHA256="916801cc25e5a549ce3d64819c5e37d50e326169294783284d4b03a354cf5bee"

MODE="all"
case "${1:-}" in
  --oda-only) MODE="oda" ;;
  --libredwg-only) MODE="libredwg" ;;
  --help|-h)
    awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"
    exit 0
    ;;
  "") ;;
  *)
    echo "Unknown option: $1" >&2
    echo "Use --help for usage." >&2
    exit 2
    ;;
esac

TOOLS_DIR="${AEROFORGE_DWG_TOOLS_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/aeroforge/dwg-engines}"

for tool in curl tar make gcc sha256sum install; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing required command: $tool" >&2
    exit 1
  fi
done

verify_sha256() {
  local path="$1"
  local expected="$2"
  printf '%s  %s\n' "$expected" "$path" | sha256sum -c - >/dev/null
}

mkdir -p "$TOOLS_DIR/downloads" "$TOOLS_DIR/oda" "$TOOLS_DIR/libredwg/bin"
ODA_APP="$TOOLS_DIR/oda/ODAFileConverter.AppImage"
LIBREDWG_BIN="$TOOLS_DIR/libredwg/bin/dxf2dwg"

if [ "$MODE" != "libredwg" ]; then
  if [ ! -f "$ODA_APP" ] || ! verify_sha256 "$ODA_APP" "$ODA_SHA256" 2>/dev/null; then
    echo "Downloading ODA File Converter 27.11 AppImage..."
    tmp="$ODA_APP.download.$$"
    curl -fL --retry 2 --max-time 300 -o "$tmp" "$ODA_URL"
    verify_sha256 "$tmp" "$ODA_SHA256"
    mv "$tmp" "$ODA_APP"
    chmod 0755 "$ODA_APP"
  fi
  echo "ODA File Converter ready: $ODA_APP"
  if ! command -v xvfb-run >/dev/null 2>&1; then
    echo "WARNING: xvfb-run is missing. ODA needs an X display in headless jobs." >&2
    echo "Install it, for example on Ubuntu:" >&2
    echo "  sudo apt-get install -y xvfb libgl1 libglx-mesa0 libgl1-mesa-dri libegl1 libopengl0 libx11-xcb1 libxcb-cursor0" >&2
  fi
fi

if [ "$MODE" != "oda" ]; then
  tarball="$TOOLS_DIR/downloads/libredwg-${LIBREDWG_VERSION}.tar.gz"
  if [ ! -f "$tarball" ] || ! verify_sha256 "$tarball" "$LIBREDWG_SHA256" 2>/dev/null; then
    echo "Downloading GNU LibreDWG ${LIBREDWG_VERSION} source..."
    tmp="$tarball.download.$$"
    curl -fL --retry 2 --max-time 300 -o "$tmp" "$LIBREDWG_URL"
    verify_sha256 "$tmp" "$LIBREDWG_SHA256"
    mv "$tmp" "$tarball"
  fi
  build_root="$TOOLS_DIR/build/libredwg-${LIBREDWG_VERSION}"
  rm -rf "$build_root"
  mkdir -p "$build_root"
  echo "Building GNU LibreDWG ${LIBREDWG_VERSION} in $build_root..."
  tar -xzf "$tarball" -C "$build_root" --strip-components=1
  jobs="${AEROFORGE_BUILD_JOBS:-$(nproc 2>/dev/null || echo 1)}"
  (
    cd "$build_root"
    ./configure --prefix="$TOOLS_DIR/libredwg" --disable-bindings --disable-docs --disable-shared >configure.log 2>&1
    make -j"$jobs" >build.log 2>&1
    install -m 0755 programs/dxf2dwg programs/dwg2dxf "$TOOLS_DIR/libredwg/bin/"
  )
  if [ "${AEROFORGE_KEEP_DWG_BUILD:-0}" != "1" ]; then
    rm -rf "$build_root"
  fi
  echo "GNU LibreDWG ready: $LIBREDWG_BIN"
fi

ENV_FILE="$TOOLS_DIR/env.sh"
{
  echo "# Source this file to load the optional AeroForge DWG engines."
  if [ -x "$ODA_APP" ]; then
    echo "export AEROFORGE_TEST_ODA=\"$ODA_APP\""
    echo "export AEROFORGE_DWG_CONVERTER=\"$ODA_APP\""
  fi
  if [ -x "$LIBREDWG_BIN" ]; then
    echo "export AEROFORGE_TEST_LIBREDWG=\"$LIBREDWG_BIN\""
    echo "export PATH=\"$TOOLS_DIR/libredwg/bin:\$PATH\""
  fi
} >"$ENV_FILE"

echo
echo "Installed optional DWG engines under: $TOOLS_DIR"
echo "Load test variables with: source $ENV_FILE"
echo "To use LibreDWG instead of ODA for drawings:"
echo "  export AEROFORGE_DWG_CONVERTER=\"$LIBREDWG_BIN\""
