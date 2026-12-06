#!/usr/bin/env bash
set -euxo pipefail

TARBALL="${1:?usage: smoke-test.sh <hathor-web-linux-x64.tar.gz>}"
export DEBIAN_FRONTEND=noninteractive

apt-get update -qq
apt-get install -y -qq postgresql postgresql-contrib curl xz-utils ca-certificates libicu74
pg_ctlcluster 16 main start

rm -rf /tmp/hathor-src /tmp/hathor-app /tmp/hathor-data /tmp/hathor-media /etc/hathor
mkdir -p /tmp/hathor-src
tar -xf "$TARBALL" -C /tmp/hathor-src --strip-components=1
cd /tmp/hathor-src

bash install-web.sh --no-service --yes --strict-tools \
    --data-dir /tmp/hathor-data \
    --app-dir /tmp/hathor-app \
    --songs-dir /tmp/hathor-media/songs \
    --podcasts-dir /tmp/hathor-media/podcasts

test -x /tmp/hathor-data/tools/ffmpeg
test -x /tmp/hathor-data/tools/ffprobe
test -x /tmp/hathor-data/tools/yt-dlp
/tmp/hathor-data/tools/ffmpeg -version >/dev/null
/tmp/hathor-data/tools/yt-dlp --version >/dev/null

set -a
# shellcheck source=/dev/null
. /etc/hathor/hathor.env
set +a
/tmp/hathor-app/Hathor.Api >/tmp/hathor-app.log 2>&1 &
pid=$!
ready=0
for _ in $(seq 1 90); do
    if curl -fsS http://127.0.0.1:5051/api/health/ready >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
if [[ "$ready" != "1" ]]; then
    cat /tmp/hathor-app.log
    exit 1
fi
curl -fsS http://127.0.0.1:5051/api/health/ready >/dev/null
kill "$pid"
wait "$pid" || true

bash /tmp/hathor-app/install-web.sh --uninstall --yes --no-service --remove-db \
    --data-dir /tmp/hathor-data \
    --app-dir /tmp/hathor-app \
    --songs-dir /tmp/hathor-media/songs \
    --podcasts-dir /tmp/hathor-media/podcasts

test ! -d /tmp/hathor-app
test ! -d /tmp/hathor-data
test ! -f /etc/hathor/hathor.env
test -d /tmp/hathor-media/songs
db_exists="$(runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='hathor'")"
if [[ "$db_exists" == "1" ]]; then
    echo "database was not removed" >&2
    exit 1
fi
echo "LINUX INSTALLER SMOKE PASS"
