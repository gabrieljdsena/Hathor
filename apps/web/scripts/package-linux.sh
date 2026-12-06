#!/usr/bin/env bash
# Build a self-contained Hathor web release for Linux.
# Produces artifacts/web/hathor-web-<version>-<runtime>/ plus a .tar.gz.
#
#   ./scripts/package-linux.sh
#   RUNTIME=linux-arm64 ./scripts/package-linux.sh
#   SKIP_FRONTEND=1 ./scripts/package-linux.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION_PATH="$ROOT/version.json"
FRONTEND="$ROOT/frontend/hathor-web"
WWWROOT="$ROOT/src/Hathor.Api/wwwroot"
ARTIFACTS="$ROOT/artifacts/web"
RUNTIME="${RUNTIME:-linux-x64}"
SKIP_FRONTEND="${SKIP_FRONTEND:-0}"

if [[ ! -f "$VERSION_PATH" ]]; then
    echo "Missing version file: $VERSION_PATH" >&2
    exit 1
fi

VERSION_NAME="$(sed -n 's/.*"versionName"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$VERSION_PATH" | head -n1)"
VERSION_CODE="$(sed -n 's/.*"versionCode"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$VERSION_PATH" | head -n1)"
if [[ -z "$VERSION_NAME" || -z "$VERSION_CODE" ]]; then
    echo "Could not read versionCode/versionName from $VERSION_PATH" >&2
    exit 1
fi
if [[ ! "$VERSION_NAME" =~ ^[0-9A-Za-z][0-9A-Za-z._-]*$ ]]; then
    echo "Invalid versionName: $VERSION_NAME" >&2
    exit 1
fi

OUT_DIR="$ARTIFACTS/hathor-web-$VERSION_NAME-$RUNTIME"
TARBALL="$OUT_DIR.tar.gz"

if [[ "$SKIP_FRONTEND" != "1" ]]; then
    echo "[package] frontend (npm run build)"
    pushd "$FRONTEND" >/dev/null
    if [[ ! -d node_modules ]]; then
        npm ci
    fi
    npm run build
    popd >/dev/null

    echo "[package] refreshing API wwwroot"
    rm -rf "$WWWROOT"
    mkdir -p "$WWWROOT"
    cp -a "$FRONTEND/dist/." "$WWWROOT/"
fi

if [[ ! -f "$WWWROOT/index.html" ]]; then
    echo "Frontend output missing at $WWWROOT. Run without SKIP_FRONTEND=1." >&2
    exit 1
fi

echo "[package] publishing self-contained $RUNTIME"
rm -rf "$OUT_DIR"
mkdir -p "$ARTIFACTS"
dotnet publish "$ROOT/src/Hathor.Api/Hathor.Api.csproj" \
    -c Release \
    -r "$RUNTIME" \
    --self-contained true \
    -p:PublishSingleFile=false \
    -p:PublishTrimmed=false \
    -p:DebugType=None \
    -p:DebugSymbols=false \
    -o "$OUT_DIR"

cp "$VERSION_PATH" "$OUT_DIR/version.json"
cat > "$OUT_DIR/appsettings.Production.json" <<EOF
{
  "ApiInfo": {
    "Version": "$VERSION_NAME"
  }
}
EOF

echo "[package] adding Linux installer assets"
install -m 0755 "$ROOT/installer/linux/install-web.sh" "$OUT_DIR/install-web.sh"
install -m 0644 "$ROOT/installer/linux/hathor-web.service" "$OUT_DIR/hathor-web.service"
install -m 0644 "$ROOT/installer/tools.json" "$OUT_DIR/tools.json"
install -m 0644 "$ROOT/installer/THIRD_PARTY_NOTICES.md" "$OUT_DIR/THIRD_PARTY_NOTICES.md"
install -m 0755 "$OUT_DIR/Hathor.Api" "$OUT_DIR/Hathor.Api.tmp"
mv "$OUT_DIR/Hathor.Api.tmp" "$OUT_DIR/Hathor.Api"

echo "[package] packing tarball"
rm -f "$TARBALL"
tar --mode='u+rwx,go+rx' -C "$ARTIFACTS" -czf "$TARBALL" "$(basename "$OUT_DIR")"
(
    cd "$ARTIFACTS"
    sha256sum "$(basename "$TARBALL")" | awk '{ sub(/^\*/, "", $2); print $1"  "$2 }' > "$(basename "$TARBALL").sha256"
)

SIZE="$(stat -c%s "$TARBALL")"
SHA="$(cut -d' ' -f1 "$TARBALL.sha256")"
echo
echo "Version:  $VERSION_CODE / $VERSION_NAME"
echo "Package:  $TARBALL"
echo "Size:     $SIZE bytes"
echo "SHA-256:  $SHA"
