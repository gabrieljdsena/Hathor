#!/usr/bin/env bash
set -euo pipefail

REPO="gabrieljdsena/Hathor"
APP_NAME="Hathor Web"
DEFAULT_APP_DIR="/opt/hathor"
DEFAULT_DATA_DIR="/var/lib/hathor"
DEFAULT_CONFIG_DIR="/etc/hathor"
DEFAULT_SERVICE_NAME="hathor"
DEFAULT_USER="hathor"
DEFAULT_GROUP="hathor"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$DEFAULT_APP_DIR"
DATA_DIR="$DEFAULT_DATA_DIR"
CONFIG_DIR="$DEFAULT_CONFIG_DIR"
SERVICE_NAME="$DEFAULT_SERVICE_NAME"
SERVICE_USER="$DEFAULT_USER"
SERVICE_GROUP="$DEFAULT_GROUP"
ENV_FILE="$CONFIG_DIR/hathor.env"
STATE_FILE="$CONFIG_DIR/install.conf"
UNIT_FILE="/etc/systemd/system/$SERVICE_NAME.service"
PORT="5051"
DB_MODE="local"
DB_HOST="127.0.0.1"
DB_PORT="5432"
DB_NAME="hathor"
DB_USER="hathor"
DB_PASSWORD=""
JWT_KEY=""
ALLOW_LAN="1"
SKIP_TOOLS="0"
STRICT_TOOLS="0"
ASSUME_YES="0"
MODE="install"
TARBALL=""
VERSION=""
ASSISTANT_URL=""
ASSISTANT_TOKEN=""
REMOVE_DB="1"
REMOVE_TOOLS="1"
REMOVE_MEDIA="0"
REMOVE_POSTGRES_PACKAGE="0"
NO_SERVICE="0"
TEMP_DIR=""
SRC_DIR=""
PKG_MGR=""
SONGS_DIR=""
PODCASTS_DIR=""

say() { printf '%s\n' "$*"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

cleanup() {
    if [[ -n "${TEMP_DIR:-}" && -d "$TEMP_DIR" ]]; then
        rm -rf "$TEMP_DIR"
    fi
}
trap cleanup EXIT

usage() {
    cat <<'EOF'
Hathor Web Linux installer

Usage:
  install-web.sh [options]
  install-web.sh --update [options]
  install-web.sh --uninstall [options]

Options:
  --local-db              Install/use a local PostgreSQL server (default).
  --external-db           Use an existing PostgreSQL server.
  --db-host HOST          External database host.
  --db-port PORT          Database port (default 5432).
  --db-name NAME          Database name (default hathor).
  --db-user USER          Database user (default hathor).
  --db-password PASS      Database password.
  --port PORT             Hathor HTTP port (default 5051).
  --data-dir DIR          Data directory (default /var/lib/hathor).
  --songs-dir DIR         Songs directory.
  --podcasts-dir DIR      Podcasts directory.
  --app-dir DIR           Application directory (default /opt/hathor).
  --service-name NAME     systemd service name (default hathor).
  --lan                   Allow LAN access (default).
  --no-lan                Bind to localhost only.
  --skip-tools            Do not download FFmpeg/yt-dlp.
  --strict-tools          Fail when media tool downloads fail.
  --assistant-url URL     Optional AI DJ assistant URL.
  --assistant-token TOKEN Optional AI DJ assistant token.
  --version VERSION       Release version, e.g. 1.0.0 or web-v1.0.0.
  --tarball FILE          Install/update from a local release tarball.
  --update                Download and install the latest web release.
  --uninstall             Remove Hathor Web.
  --keep-db               Keep the local PostgreSQL database on uninstall.
  --remove-db             Remove the local PostgreSQL database on uninstall (default).
  --keep-tools            Keep FFmpeg/yt-dlp on uninstall.
  --remove-tools          Remove FFmpeg/yt-dlp on uninstall (default).
  --remove-media          Remove songs and podcasts folders on uninstall.
  --remove-postgres-package
                          Purge the PostgreSQL packages on uninstall (dangerous).
  --no-service            Install files/database without creating a systemd service.
  --yes                   Assume yes for prompts.
  -h, --help              Show this help.
EOF
}

require_root() {
    [[ $EUID -eq 0 ]] || die "Run as root (for example: sudo bash install-web.sh)."
}

ask() {
    local prompt="$1"
    if [[ "$ASSUME_YES" == "1" ]]; then
        return 0
    fi
    local answer
    printf '%s [Y/n] ' "$prompt"
    read -r answer || answer=""
    case "${answer:-y}" in
        y|Y|yes|YES|"") return 0 ;;
        *) return 1 ;;
    esac
}

assert_safe_path() {
    local path="$1" label="$2"
    [[ -n "$path" && "$path" == /* ]] || die "$label must be an absolute path."
    case "$path" in
        /|/var|/var/lib|/etc|/opt|/usr|/home|/root|/tmp)
            die "$label is not a safe directory: $path"
            ;;
        /var/lib/postgresql|/var/lib/postgresql/*|/var/lib/pgsql|/var/lib/pgsql/*|/var/lib/mysql|/var/lib/mysql/*|/var/lib/docker|/var/lib/docker/*|/var/lib/systemd|/var/lib/systemd/*)
            die "$label is not a safe directory: $path"
            ;;
    esac
}

random_secret() {
    local value
    value="$(head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 64)"
    [[ -n "$value" ]] || die "Could not generate a random secret."
    printf '%s' "$value"
}

sql_escape() {
    local value="$1"
    printf '%s' "${value//\'/\'\'}"
}

env_escape() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '%s' "$value"
}

state_get() {
    local key="$1"
    [[ -f "$STATE_FILE" ]] || return 0
    sed -n "s/^${key}=//p" "$STATE_FILE" | head -n 1
}

read_env() {
    local key="$1"
    [[ -f "$ENV_FILE" ]] || return 0
    local value
    value="$(grep -m1 "^${key}=" "$ENV_FILE" 2>/dev/null || true)"
    value="${value#*=}"
    value="${value%\"}"
    value="${value#\"}"
    printf '%s' "$value"
}

load_state() {
    [[ -f "$STATE_FILE" ]] || return 0
    local value
    value="$(state_get DB_MODE)"; [[ -n "$value" ]] && DB_MODE="$value"
    value="$(state_get DB_HOST)"; [[ -n "$value" ]] && DB_HOST="$value"
    value="$(state_get DB_PORT)"; [[ -n "$value" ]] && DB_PORT="$value"
    value="$(state_get DB_NAME)"; [[ -n "$value" ]] && DB_NAME="$value"
    value="$(state_get DB_USER)"; [[ -n "$value" ]] && DB_USER="$value"
    value="$(state_get PORT)"; [[ -n "$value" ]] && PORT="$value"
    value="$(state_get ALLOW_LAN)"; [[ -n "$value" ]] && ALLOW_LAN="$value"
    value="$(state_get DATA_DIR)"; [[ -n "$value" ]] && DATA_DIR="$value"
    value="$(state_get APP_DIR)"; [[ -n "$value" ]] && APP_DIR="$value"
    value="$(state_get SONGS_DIR)"; [[ -n "$value" ]] && SONGS_DIR="$value"
    value="$(state_get PODCASTS_DIR)"; [[ -n "$value" ]] && PODCASTS_DIR="$value"
    value="$(state_get SERVICE_NAME)"; [[ -n "$value" ]] && SERVICE_NAME="$value"
    value="$(state_get SERVICE_USER)"; [[ -n "$value" ]] && SERVICE_USER="$value"
    value="$(state_get SERVICE_GROUP)"; [[ -n "$value" ]] && SERVICE_GROUP="$value"
    value="$(state_get NO_SERVICE)"; [[ -n "$value" ]] && NO_SERVICE="$value"
}

parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --local-db) DB_MODE="local" ;;
            --external-db) DB_MODE="external" ;;
            --db-host) shift; DB_HOST="${1:?missing value for --db-host}" ;;
            --db-port) shift; DB_PORT="${1:?missing value for --db-port}" ;;
            --db-name) shift; DB_NAME="${1:?missing value for --db-name}" ;;
            --db-user) shift; DB_USER="${1:?missing value for --db-user}" ;;
            --db-password) shift; DB_PASSWORD="${1:?missing value for --db-password}" ;;
            --port) shift; PORT="${1:?missing value for --port}" ;;
            --data-dir) shift; DATA_DIR="${1:?missing value for --data-dir}" ;;
            --songs-dir) shift; SONGS_DIR="${1:?missing value for --songs-dir}" ;;
            --podcasts-dir) shift; PODCASTS_DIR="${1:?missing value for --podcasts-dir}" ;;
            --app-dir) shift; APP_DIR="${1:?missing value for --app-dir}" ;;
            --service-name) shift; SERVICE_NAME="${1:?missing value for --service-name}" ;;
            --lan) ALLOW_LAN="1" ;;
            --no-lan) ALLOW_LAN="0" ;;
            --skip-tools) SKIP_TOOLS="1" ;;
            --strict-tools) STRICT_TOOLS="1" ;;
            --assistant-url) shift; ASSISTANT_URL="${1:?missing value for --assistant-url}" ;;
            --assistant-token) shift; ASSISTANT_TOKEN="${1:?missing value for --assistant-token}" ;;
            --version) shift; VERSION="${1:?missing value for --version}" ;;
            --tarball) shift; TARBALL="${1:?missing value for --tarball}" ;;
            --update) MODE="update" ;;
            --uninstall) MODE="uninstall" ;;
            --keep-db) REMOVE_DB="0" ;;
            --remove-db) REMOVE_DB="1" ;;
            --keep-tools) REMOVE_TOOLS="0" ;;
            --remove-tools) REMOVE_TOOLS="1" ;;
            --remove-media) REMOVE_MEDIA="1" ;;
            --remove-postgres-package) REMOVE_POSTGRES_PACKAGE="1" ;;
            --no-service) NO_SERVICE="1" ;;
            --yes) ASSUME_YES="1" ;;
            -h|--help) usage; exit 0 ;;
            *) die "Unknown option: $1 (use --help)" ;;
        esac
        shift
    done
    ENV_FILE="$CONFIG_DIR/hathor.env"
    STATE_FILE="$CONFIG_DIR/install.conf"
    UNIT_FILE="/etc/systemd/system/$SERVICE_NAME.service"
    [[ -n "$SONGS_DIR" ]] || SONGS_DIR="$DATA_DIR/library/songs"
    [[ -n "$PODCASTS_DIR" ]] || PODCASTS_DIR="$DATA_DIR/library/podcasts"
}

detect_package_manager() {
    if have apt-get; then PKG_MGR="apt"
    elif have dnf; then PKG_MGR="dnf"
    elif have pacman; then PKG_MGR="pacman"
    else PKG_MGR=""
    fi
}

install_packages() {
    local packages=("$@")
    [[ ${#packages[@]} -gt 0 ]] || return 0
    case "$PKG_MGR" in
        apt)
            apt-get update -qq
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${packages[@]}"
            ;;
        dnf)
            dnf install -y -q "${packages[@]}"
            ;;
        pacman)
            pacman -Sy --noconfirm --needed "${packages[@]}"
            ;;
        *)
            die "Unsupported package manager. Install these packages manually: ${packages[*]}"
            ;;
    esac
}

ensure_base_tools() {
    local missing=()
    for cmd in curl tar sha256sum; do
        have "$cmd" || missing+=("$cmd")
    done
    have xz || missing+=("xz")
    if [[ ${#missing[@]} -gt 0 ]]; then
        case "$PKG_MGR" in
            apt) install_packages curl tar xz-utils ca-certificates coreutils ;;
            dnf) install_packages curl tar xz ca-certificates coreutils ;;
            pacman) install_packages curl tar xz ca-certificates coreutils ;;
            *) die "Missing required tools: ${missing[*]}" ;;
        esac
    fi
}

ensure_postgres_packages() {
    if [[ "$DB_MODE" != "local" ]]; then
        return 0
    fi
    if ! have psql || ! have pg_isready; then
        case "$PKG_MGR" in
            apt) install_packages postgresql postgresql-contrib ;;
            dnf) install_packages postgresql-server postgresql-contrib ;;
            pacman) install_packages postgresql ;;
            *) die "PostgreSQL is not installed and no supported package manager was found." ;;
        esac
    fi
    if have postgresql-setup && [[ ! -f /var/lib/pgsql/data/PG_VERSION ]]; then
        postgresql-setup --initdb || true
    fi
    if have initdb && [[ ! -f /var/lib/postgres/data/PG_VERSION && -d /var/lib/postgres ]]; then
        install -d -o postgres -g postgres -m 0700 /var/lib/postgres/data
        runuser -u postgres -- initdb -D /var/lib/postgres/data || true
    fi
    if have systemctl; then
        systemctl enable --now postgresql 2>/dev/null || systemctl start postgresql 2>/dev/null || true
    fi
    local tries=0
    while ! pg_isready -h 127.0.0.1 -p "$DB_PORT" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [[ $tries -ge 60 ]]; then
            die "PostgreSQL did not become ready on port $DB_PORT."
        fi
        sleep 1
    done
}

as_postgres() {
    if have runuser; then
        runuser -u postgres -- "$@"
    else
        su -s /bin/sh postgres -c "$(printf '%q ' "$@")"
    fi
}

psql_admin() {
    as_postgres psql -p "$DB_PORT" -v ON_ERROR_STOP=1 "$@"
}

validate_identifier() {
    local value="$1" label="$2"
    [[ "$value" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die "$label must be a simple SQL identifier."
}

ensure_local_database() {
    validate_identifier "$DB_NAME" "Database name"
    validate_identifier "$DB_USER" "Database user"
    local escaped_password
    escaped_password="$(sql_escape "$DB_PASSWORD")"
    local role_exists db_exists
    role_exists="$(psql_admin -tAc "SELECT 1 FROM pg_roles WHERE rolname = '$DB_USER'" | tr -d '[:space:]')"
    if [[ "$role_exists" == "1" ]]; then
        psql_admin -c "ALTER ROLE \"$DB_USER\" WITH LOGIN PASSWORD '$escaped_password'" >/dev/null
    else
        psql_admin -c "CREATE ROLE \"$DB_USER\" LOGIN PASSWORD '$escaped_password'" >/dev/null
    fi
    db_exists="$(psql_admin -tAc "SELECT 1 FROM pg_database WHERE datname = '$DB_NAME'" | tr -d '[:space:]')"
    if [[ "$db_exists" != "1" ]]; then
        psql_admin -c "CREATE DATABASE \"$DB_NAME\" OWNER \"$DB_USER\"" >/dev/null
    fi
    psql_admin -d "$DB_NAME" -c 'CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;' >/dev/null
}

test_external_database() {
    [[ -n "$DB_HOST" && -n "$DB_PORT" && -n "$DB_NAME" && -n "$DB_USER" ]] || die "External database settings are incomplete."
    if ! timeout 5 bash -c "cat < /dev/null > /dev/tcp/$DB_HOST/$DB_PORT" 2>/dev/null; then
        die "Could not reach PostgreSQL at $DB_HOST:$DB_PORT."
    fi
    if have psql; then
        if ! PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 -c 'SELECT 1' >/dev/null 2>&1; then
            warn "Could not verify external database credentials for $DB_NAME; the service will validate them at startup."
        fi
    fi
}

write_env() {
    local urls
    if [[ "$ALLOW_LAN" == "1" ]]; then
        urls="http://0.0.0.0:$PORT"
    else
        urls="http://127.0.0.1:$PORT"
    fi
    local connection="Host=$DB_HOST;Port=$DB_PORT;Database=$DB_NAME;Username=$DB_USER"
    local version="$1"
    local temp
    temp="$(mktemp)"
    {
        printf 'ASPNETCORE_ENVIRONMENT="Production"\n'
        printf 'ASPNETCORE_URLS="%s"\n' "$(env_escape "$urls")"
        printf 'JWT_KEY="%s"\n' "$(env_escape "$JWT_KEY")"
        printf 'HATHOR_DB_PASSWORD="%s"\n' "$(env_escape "$DB_PASSWORD")"
        printf 'HATHOR_LOGS_DB_PASSWORD="%s"\n' "$(env_escape "$DB_PASSWORD")"
        printf 'Database__ConnectionString="%s"\n' "$(env_escape "$connection")"
        printf 'Database__StorageRoot="%s"\n' "$(env_escape "$DATA_DIR/data")"
        printf 'Library__SongsPath="%s"\n' "$(env_escape "$SONGS_DIR")"
        printf 'Library__PodcastsPath="%s"\n' "$(env_escape "$PODCASTS_DIR")"
        printf 'MobileApp__ApkDirectory="%s"\n' "$(env_escape "$DATA_DIR/apk")"
        printf 'DesktopApp__PackageDirectory="%s"\n' "$(env_escape "$DATA_DIR/desktop")"
        printf 'Logging__ConnectionString="%s"\n' "$(env_escape "$connection")"
        printf 'Hathor__LogDirectory="%s"\n' "$(env_escape "$DATA_DIR/logs")"
        printf 'ApiInfo__Version="%s"\n' "$(env_escape "$version")"
        if [[ -n "$ASSISTANT_URL" ]]; then printf 'AiDj__AssistantBaseUrl="%s"\n' "$(env_escape "$ASSISTANT_URL")"; fi
        if [[ -n "$ASSISTANT_TOKEN" ]]; then printf 'AiDj__Token="%s"\n' "$(env_escape "$ASSISTANT_TOKEN")"; fi
    } > "$temp"
    install -m 0600 -o root -g root "$temp" "$ENV_FILE"
    rm -f "$temp"
}

write_state() {
    local temp
    temp="$(mktemp)"
    {
        printf 'DB_MODE=%s\n' "$DB_MODE"
        printf 'DB_HOST=%s\n' "$DB_HOST"
        printf 'DB_PORT=%s\n' "$DB_PORT"
        printf 'DB_NAME=%s\n' "$DB_NAME"
        printf 'DB_USER=%s\n' "$DB_USER"
        printf 'PORT=%s\n' "$PORT"
        printf 'ALLOW_LAN=%s\n' "$ALLOW_LAN"
        printf 'DATA_DIR=%s\n' "$DATA_DIR"
        printf 'APP_DIR=%s\n' "$APP_DIR"
        printf 'SONGS_DIR=%s\n' "$SONGS_DIR"
        printf 'PODCASTS_DIR=%s\n' "$PODCASTS_DIR"
        printf 'SERVICE_NAME=%s\n' "$SERVICE_NAME"
        printf 'SERVICE_USER=%s\n' "$SERVICE_USER"
        printf 'SERVICE_GROUP=%s\n' "$SERVICE_GROUP"
        printf 'NO_SERVICE=%s\n' "$NO_SERVICE"
    } > "$temp"
    install -m 0600 -o root -g root "$temp" "$STATE_FILE"
    rm -f "$temp"
}

ensure_user_and_dirs() {
    if ! getent group "$SERVICE_GROUP" >/dev/null 2>&1; then
        groupadd --system "$SERVICE_GROUP"
    fi
    if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
        useradd --system --gid "$SERVICE_GROUP" --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
    fi
    install -d -o root -g root -m 0755 "$APP_DIR" "$CONFIG_DIR"
    install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0750 "$DATA_DIR" "$DATA_DIR/data" "$DATA_DIR/logs" "$DATA_DIR/tools" "$DATA_DIR/apk" "$DATA_DIR/desktop"
    install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0750 "$SONGS_DIR" "$PODCASTS_DIR"
}

download_verify() {
    local url="$1" output="$2" expected="$3"
    curl -fL --retry 3 --connect-timeout 15 -o "$output" "$url" || return 1
    local actual
    actual="$(sha256sum "$output" | awk '{print $1}')"
    [[ "$actual" == "$expected" ]] || return 1
}

json_value() {
    local section="$1" key="$2" file="$3"
    sed -n "/\"$section\"[[:space:]]*:/,/}/p" "$file" | sed -n "s/.*\"$key\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
}

install_media_tools() {
    [[ "$SKIP_TOOLS" == "1" ]] && return 0
    local tools_json="$SRC_DIR/tools.json"
    [[ -f "$tools_json" ]] || tools_json="$SCRIPT_DIR/tools.json"
    if [[ ! -f "$tools_json" ]]; then
        warn "tools.json not found; skipping media tools."
        return 0
    fi
    local tools_dir="$DATA_DIR/tools"
    local ffmpeg="$tools_dir/ffmpeg"
    local ffprobe="$tools_dir/ffprobe"
    local ytdlp="$tools_dir/yt-dlp"
    if [[ -x "$ffmpeg" && -x "$ffprobe" && -x "$ytdlp" ]]; then
        say "[tools] media tools already installed"
        return 0
    fi
    local temp
    temp="$(mktemp -d)"
    local failed=0
    if [[ ! -x "$ffmpeg" || ! -x "$ffprobe" ]]; then
        local url sha
        url="$(json_value ffmpegLinux url "$tools_json")"
        sha="$(json_value ffmpegLinux sha256 "$tools_json")"
        if [[ -n "$url" && -n "$sha" ]]; then
            say "[tools] downloading FFmpeg"
            if download_verify "$url" "$temp/ffmpeg.tar.xz" "$sha"; then
                tar -xJf "$temp/ffmpeg.tar.xz" -C "$temp" || failed=1
                local source_ffmpeg source_ffprobe
                source_ffmpeg="$(find "$temp" -type f -name ffmpeg | head -n 1)"
                source_ffprobe="$(find "$temp" -type f -name ffprobe | head -n 1)"
                if [[ -n "$source_ffmpeg" && -n "$source_ffprobe" ]]; then
                    install -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$source_ffmpeg" "$ffmpeg"
                    install -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$source_ffprobe" "$ffprobe"
                else
                    failed=1
                fi
            else
                failed=1
            fi
        else
            failed=1
        fi
    fi
    if [[ ! -x "$ytdlp" ]]; then
        local url sha
        url="$(json_value ytDlpLinux url "$tools_json")"
        sha="$(json_value ytDlpLinux sha256 "$tools_json")"
        if [[ -n "$url" && -n "$sha" ]]; then
            say "[tools] downloading yt-dlp"
            if download_verify "$url" "$temp/yt-dlp" "$sha"; then
                install -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$temp/yt-dlp" "$ytdlp"
            else
                failed=1
            fi
        else
            failed=1
        fi
    fi
    rm -rf "$temp"
    if [[ $failed -ne 0 ]]; then
        if [[ "$STRICT_TOOLS" == "1" ]]; then
            die "Media tool installation failed."
        fi
        warn "Media tool installation failed; download them later from Settings."
    fi
}

find_app_dir() {
    local root="$1"
    if [[ -f "$root/Hathor.Api" ]]; then
        printf '%s' "$root"
        return 0
    fi
    local candidate
    candidate="$(find "$root" -maxdepth 3 -type f -name Hathor.Api -print -quit 2>/dev/null || true)"
    [[ -n "$candidate" ]] || return 1
    dirname "$candidate"
}

prepare_local_tarball() {
    [[ -f "$TARBALL" ]] || die "Tarball not found: $TARBALL"
    if [[ -f "$TARBALL.sha256" ]]; then
        (cd "$(dirname "$TARBALL")" && sha256sum -c "$(basename "$TARBALL").sha256") || die "Tarball checksum failed."
    fi
    TEMP_DIR="$(mktemp -d)"
    tar -xf "$TARBALL" -C "$TEMP_DIR" || die "Could not extract $TARBALL"
    SRC_DIR="$(find_app_dir "$TEMP_DIR")" || die "Hathor.Api not found in $TARBALL"
}

download_latest_release() {
    local tag="$VERSION"
    if [[ -z "$tag" ]]; then
        local releases
        releases="$(curl -fsSL "https://api.github.com/repos/$REPO/releases?per_page=50")" || die "Could not query GitHub releases."
        tag="$(printf '%s' "$releases" | grep -o '"tag_name": *"web-v[^"]*"' | head -n 1 | sed -E 's/.*"(web-v[^"]*)".*/\1/')"
    elif [[ "$tag" != web-v* ]]; then
        tag="web-v$tag"
    fi
    [[ -n "$tag" ]] || die "No web release was found."
    local version="${tag#web-v}"
    local asset="hathor-web-$version-linux-x64.tar.gz"
    local base="https://github.com/$REPO/releases/download/$tag"
    TEMP_DIR="$(mktemp -d)"
    say "[release] downloading $tag"
    curl -fL --retry 3 --connect-timeout 15 -o "$TEMP_DIR/$asset" "$base/$asset" || die "Could not download $asset"
    if curl -fsSL -o "$TEMP_DIR/SHA256SUMS.txt" "$base/SHA256SUMS.txt"; then
        (cd "$TEMP_DIR" && grep " $asset$" SHA256SUMS.txt | sha256sum -c -) || die "Release checksum failed."
    else
        warn "SHA256SUMS.txt not available for $tag."
    fi
    tar -xf "$TEMP_DIR/$asset" -C "$TEMP_DIR" || die "Could not extract $asset"
    SRC_DIR="$(find_app_dir "$TEMP_DIR")" || die "Hathor.Api not found in $asset"
}

prepare_source() {
    if [[ -n "$TARBALL" ]]; then
        prepare_local_tarball
        return 0
    fi
    if [[ "$MODE" == "update" || ! -f "$SCRIPT_DIR/Hathor.Api" ]]; then
        download_latest_release
        return 0
    fi
    SRC_DIR="$SCRIPT_DIR"
}

app_version() {
    local version_file="$SRC_DIR/version.json"
    [[ -f "$version_file" ]] || { printf '0.0.0'; return 0; }
    sed -n 's/.*"versionName"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$version_file" | head -n 1
}

install_app_files() {
    [[ -f "$SRC_DIR/Hathor.Api" ]] || die "Hathor.Api not found in $SRC_DIR"
    [[ -f "$SRC_DIR/wwwroot/index.html" ]] || die "Frontend files not found in $SRC_DIR"
    if have systemctl; then
        systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    fi
    rm -rf "$APP_DIR"
    install -d -o root -g root -m 0755 "$APP_DIR"
    cp -a "$SRC_DIR/." "$APP_DIR/"
    rm -f "$APP_DIR/appsettings.Secrets.json"
    chown -R root:root "$APP_DIR"
    chmod 0755 "$APP_DIR/Hathor.Api"
}

write_unit() {
    local template="$SRC_DIR/hathor-web.service"
    [[ -f "$template" ]] || template="$SCRIPT_DIR/hathor-web.service"
    [[ -f "$template" ]] || die "hathor-web.service template not found."
    local temp
    temp="$(mktemp)"
    sed \
        -e "s|@USER@|$SERVICE_USER|g" \
        -e "s|@GROUP@|$SERVICE_GROUP|g" \
        -e "s|@APP_DIR@|$APP_DIR|g" \
        -e "s|@ENV_FILE@|$ENV_FILE|g" \
        -e "s|@DATA_DIR@|$DATA_DIR|g" \
        -e "s|@SONGS_DIR@|$SONGS_DIR|g" \
        -e "s|@PODCASTS_DIR@|$PODCASTS_DIR|g" \
        "$template" > "$temp"
    install -m 0644 -o root -g root "$temp" "$UNIT_FILE"
    rm -f "$temp"
    systemctl daemon-reload
}

wait_for_health() {
    local tries=0
    while ! curl -fsS "http://127.0.0.1:$PORT/api/health/ready" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [[ $tries -ge 90 ]]; then
            journalctl -u "$SERVICE_NAME" -n 80 --no-pager 2>/dev/null || true
            die "Hathor did not become ready on port $PORT."
        fi
        sleep 2
    done
}

start_service() {
    systemctl enable "$SERVICE_NAME" >/dev/null
    systemctl restart "$SERVICE_NAME"
    wait_for_health
}

configure_firewall() {
    if [[ "$ALLOW_LAN" != "1" ]]; then
        remove_firewall_rule
        return 0
    fi
    if have ufw && [[ "$(ufw status 2>/dev/null)" == *"Status: active"* ]]; then
        ufw allow "$PORT/tcp" >/dev/null
        say "[firewall] allowed TCP $PORT via ufw"
    elif have firewall-cmd && systemctl is-active --quiet firewalld 2>/dev/null; then
        firewall-cmd --permanent --add-port="$PORT/tcp" >/dev/null
        firewall-cmd --reload >/dev/null
        say "[firewall] allowed TCP $PORT via firewalld"
    else
        warn "No active ufw/firewalld rule was added; open TCP $PORT if LAN access is needed."
    fi
}

remove_firewall_rule() {
    if have ufw; then
        ufw delete allow "$PORT/tcp" >/dev/null 2>&1 || true
    fi
    if have firewall-cmd && systemctl is-active --quiet firewalld 2>/dev/null; then
        firewall-cmd --permanent --remove-port="$PORT/tcp" >/dev/null 2>&1 || true
        firewall-cmd --reload >/dev/null 2>&1 || true
    fi
}

drop_local_database() {
    [[ "$DB_MODE" == "local" ]] || return 0
    if ! have psql; then
        warn "psql is not installed; local database was not removed."
        return 0
    fi
    if have systemctl; then
        systemctl start postgresql 2>/dev/null || true
    fi
    psql_admin -d postgres -c "DROP DATABASE IF EXISTS \"$DB_NAME\"" >/dev/null 2>&1 || warn "Could not drop database $DB_NAME."
    psql_admin -d postgres -c "DROP ROLE IF EXISTS \"$DB_USER\"" >/dev/null 2>&1 || warn "Could not drop role $DB_USER."
}

remove_data() {
    rm -rf "$DATA_DIR/data" "$DATA_DIR/logs" "$DATA_DIR/apk" "$DATA_DIR/desktop"
    if [[ "$REMOVE_TOOLS" == "1" ]]; then
        rm -rf "$DATA_DIR/tools"
    fi
    if [[ "$REMOVE_MEDIA" == "1" ]]; then
        assert_safe_path "$SONGS_DIR" "Songs directory"
        assert_safe_path "$PODCASTS_DIR" "Podcasts directory"
        rm -rf "$SONGS_DIR" "$PODCASTS_DIR"
    fi
    if [[ -d "$DATA_DIR" ]] && [[ -z "$(find "$DATA_DIR" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]]; then
        rmdir "$DATA_DIR" 2>/dev/null || true
    fi
}

remove_service_user_if_unused() {
    if [[ -d "$DATA_DIR" ]]; then
        return 0
    fi
    if id -u "$SERVICE_USER" >/dev/null 2>&1; then
        userdel "$SERVICE_USER" 2>/dev/null || true
    fi
    if getent group "$SERVICE_GROUP" >/dev/null 2>&1; then
        groupdel "$SERVICE_GROUP" 2>/dev/null || true
    fi
}

remove_postgres_packages() {
    [[ "$REMOVE_POSTGRES_PACKAGE" == "1" ]] || return 0
    [[ "$DB_MODE" == "local" ]] || return 0
    ask "Remove the PostgreSQL packages? This can affect other databases on this machine." || return 0
    case "$PKG_MGR" in
        apt) DEBIAN_FRONTEND=noninteractive apt-get purge -y postgresql postgresql-contrib || true ;;
        dnf) dnf remove -y postgresql-server postgresql-contrib || true ;;
        pacman) pacman -Rns --noconfirm postgresql || true ;;
        *) warn "No supported package manager; PostgreSQL packages were not removed." ;;
    esac
}

install_or_update() {
    require_root
    assert_safe_path "$APP_DIR" "Application directory"
    assert_safe_path "$DATA_DIR" "Data directory"
    assert_safe_path "$SONGS_DIR" "Songs directory"
    assert_safe_path "$PODCASTS_DIR" "Podcasts directory"
    [[ "$PORT" =~ ^[0-9]+$ ]] || die "Invalid HTTP port: $PORT"
    detect_package_manager
    ensure_base_tools
    prepare_source
    local version
    version="$(app_version)"
    if [[ -z "$version" ]]; then die "Could not read version.json."; fi
    if [[ -z "$JWT_KEY" ]]; then JWT_KEY="$(read_env JWT_KEY)"; fi
    if [[ -z "$JWT_KEY" ]]; then JWT_KEY="$(random_secret)"; fi
    if [[ -z "$DB_PASSWORD" ]]; then DB_PASSWORD="$(read_env HATHOR_DB_PASSWORD)"; fi
    if [[ -z "$ASSISTANT_URL" ]]; then ASSISTANT_URL="$(read_env AiDj__AssistantBaseUrl)"; fi
    if [[ -z "$ASSISTANT_TOKEN" ]]; then ASSISTANT_TOKEN="$(read_env AiDj__Token)"; fi
    if [[ "$DB_MODE" == "local" ]]; then
        if [[ -z "$DB_PASSWORD" ]]; then DB_PASSWORD="$(random_secret)"; fi
        ensure_postgres_packages
    else
        if [[ -z "$DB_PASSWORD" ]]; then die "An external database password is required."; fi
        test_external_database
    fi
    ensure_user_and_dirs
    if [[ "$DB_MODE" == "local" ]]; then
        ensure_local_database
    fi
    install_app_files
    write_env "$version"
    write_state
    install_media_tools
    if [[ "$NO_SERVICE" != "1" ]]; then
        write_unit
        configure_firewall
        start_service
    fi
    say ""
    say "$APP_NAME installed."
    say "  URL:      http://127.0.0.1:$PORT"
    say "  Service:  $SERVICE_NAME"
    say "  App:      $APP_DIR"
    say "  Data:     $DATA_DIR"
    say "  Config:   $ENV_FILE"
    if [[ "$NO_SERVICE" == "1" ]]; then
        say "  Service setup skipped (--no-service)."
    fi
}

uninstall() {
    require_root
    assert_safe_path "$DATA_DIR" "Data directory"
    assert_safe_path "$APP_DIR" "Application directory"
    assert_safe_path "$SONGS_DIR" "Songs directory"
    assert_safe_path "$PODCASTS_DIR" "Podcasts directory"
    if ! ask "Remove Hathor Web from this machine?"; then
        say "Cancelled."
        return 0
    fi
    if [[ "$NO_SERVICE" != "1" ]] && have systemctl; then
        systemctl stop "$SERVICE_NAME" 2>/dev/null || true
        systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    fi
    rm -f "$UNIT_FILE"
    if [[ "$NO_SERVICE" != "1" ]] && have systemctl; then systemctl daemon-reload 2>/dev/null || true; fi
    remove_firewall_rule
    if [[ "$DB_MODE" == "local" && "$REMOVE_DB" == "1" ]]; then
        drop_local_database
    fi
    rm -rf "$APP_DIR"
    rm -f "$ENV_FILE" "$STATE_FILE"
    rmdir "$CONFIG_DIR" 2>/dev/null || true
    remove_data
    remove_service_user_if_unused
    remove_postgres_packages
    say "Hathor Web removed."
}

main() {
    detect_package_manager
    load_state
    parse_args "$@"
    case "$MODE" in
        install|update) install_or_update ;;
        uninstall) uninstall ;;
        *) die "Unknown mode: $MODE" ;;
    esac
}

main "$@"
