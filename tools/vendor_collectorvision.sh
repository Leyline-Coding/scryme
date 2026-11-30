#!/usr/bin/env bash
# Re-create backend/src/static/vendor/collectorvision from pinned upstream sources.
#
# The web scanner (/scan) runs CollectorVision's scanner worker and catalog client (AGPL-3.0) on
# ONNX Runtime Web (MIT). This script is the only way those files should change: bump a pin below,
# run it, review the diff, and update static/vendor/NOTICE.md and src/scanner_assets.py to match.
#
#   COLLECTORVISION_COMMIT  upstream commit the JavaScript is taken from
#   ORT_VERSION             onnxruntime-web release; must equal ORT_VERSION in scanner_assets.py,
#                           which downloads the matching .wasm binary at run time
#
# scryme.patch holds the local changes (documented in NOTICE.md). If it stops applying after a
# bump, the upstream code moved: re-make the same two changes by hand and regenerate the patch.
set -euo pipefail

COLLECTORVISION_COMMIT="5b562f4ec62fed6938891c4f2209426ff5a07c0a"
ORT_VERSION="1.24.3"
ORT_TARBALL_SHA256="d521349a11a1f6012ce6b21fcdafce310b3111bbb7552a1d1f7dcb2714b76d78"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/backend/src/static/vendor/collectorvision"
RAW="https://raw.githubusercontent.com/HanClinto/CollectorVision/$COLLECTORVISION_COMMIT"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fetch() { curl --silent --show-error --fail --location --output "$2" "$1"; }

mkdir -p "$DEST/lib" "$DEST/vendor/onnxruntime-web"

fetch "$RAW/examples/web_scanner/scanner.worker.mjs" "$DEST/scanner.worker.mjs"
fetch "$RAW/examples/web_scanner/lib/collectorvision-catalog-v2.mjs" \
      "$DEST/lib/collectorvision-catalog-v2.mjs"
fetch "$RAW/LICENSE" "$DEST/LICENSE"

patch --directory "$DEST" --strip 1 --no-backup-if-mismatch < "$DEST/scryme.patch"

# Upstream stamps a build id into its module URLs at deploy time to defeat stale caches; the pinned
# commit serves the same purpose here.
sed -i "s/__BUILD_ID__/${COLLECTORVISION_COMMIT:0:12}/g" \
    "$DEST/scanner.worker.mjs" "$DEST/lib/collectorvision-catalog-v2.mjs"

fetch "https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-$ORT_VERSION.tgz" "$WORK/ort.tgz"
echo "$ORT_TARBALL_SHA256  $WORK/ort.tgz" | sha256sum --check --quiet
tar --extract --gzip --file "$WORK/ort.tgz" --directory "$WORK" \
    package/dist/ort.webgpu.min.mjs package/dist/ort-wasm-simd-threaded.asyncify.mjs
cp "$WORK/package/dist/ort.webgpu.min.mjs" \
   "$WORK/package/dist/ort-wasm-simd-threaded.asyncify.mjs" "$DEST/vendor/onnxruntime-web/"

echo "Vendored CollectorVision $COLLECTORVISION_COMMIT and onnxruntime-web $ORT_VERSION into $DEST"
