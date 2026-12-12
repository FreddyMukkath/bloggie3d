#!/usr/bin/env bash
# Build the Bloggie-patched x264 for THIS machine (Linux x86_64, macOS arm64/x86_64).
#
#   ./build_x264.sh
#
# Uses the bundled source snapshot src/x264-master.tar.bz2 (the exact version the patch
# was made against) + bin/x264-bloggie-intra.patch, and installs
#   bin/x264-bloggie-<uname -s>-<uname -m>     e.g. x264-bloggie-Darwin-arm64
# which convert.py picks automatically. Nothing is installed system-wide.
#
# The patch removes intra Plane prediction (16x16 + chroma) and the six diagonal 4x4
# modes from x264's mode search: the Sony Bloggie MHS-FS3's hardware decoder can only
# reconstruct V / H / DC prediction, like its own encoder emits.
#
# Requirements:  a C compiler + make  (macOS: xcode-select --install)
#                x86_64 only: nasm for the fast assembly (Linux: sudo apt install nasm;
#                Intel Mac: brew install nasm). Apple Silicon needs nothing extra: x264's
#                ARM NEON assembly is built by the normal compiler toolchain.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG="$(uname -s)-$(uname -m)"
OUT="${BLOGGIE_X264_OUT:-$HERE/bin/x264-bloggie-$TAG}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/x264-bloggie-build.XXXXXX")"
trap 'rm -rf "${WORK:?}"' EXIT

echo "== building patched x264 for $TAG in $WORK"
tar -xjf "$HERE/src/x264-master.tar.bz2" -C "$WORK"
cd "$WORK/x264-master"
patch -p0 --forward < "$HERE/bin/x264-bloggie-intra.patch"
grep -q "Bloggie" encoder/analyse.c || { echo "patch did not apply"; exit 1; }

ASM=""
if [ "$(uname -m)" = "x86_64" ] && ! command -v nasm >/dev/null; then
    echo "!! nasm not found: building WITHOUT assembly (about 3x slower). Install nasm for speed."
    ASM="--disable-asm"
fi
./configure $ASM --disable-opencl --disable-lavf --disable-ffms --disable-gpac \
            --disable-lsmash --disable-swscale --disable-interlaced \
            --bit-depth=8 --chroma-format=420 | grep -E "^(platform|asm|bit depth):"
JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"
make -j"$JOBS" >/dev/null
mkdir -p "$HERE/bin"
cp x264 "$OUT"
chmod +x "$OUT"
echo "== installed $OUT"
"$OUT" --version | head -1
