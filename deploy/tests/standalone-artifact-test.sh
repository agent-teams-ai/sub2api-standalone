#!/usr/bin/env bash
# Wrong source/version/bytes or absent artifacts must preserve the previous binary.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
WORK=$(mktemp -d)
first_pid=""
cleanup() {
    if [ -n "$first_pid" ]; then
        touch "$WORK/install/release-update"
        wait "$first_pid" || true
    fi
    rm -rf "$WORK"
}
trap cleanup EXIT
export FIXTURE_DIR="$WORK/fixtures" CURL_LOG="$WORK/curl.log"
mkdir -p "$FIXTURE_DIR" "$WORK/bin" "$WORK/install"
REVISION=1111111111111111111111111111111111111111
export SUB2API_SOURCE_REVISION="$REVISION" SUB2API_DISTRIBUTION=standalone
cat > "$WORK/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -eu
out= url=
while [ "$#" -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift 2 ;;
        https://*) url=$1; shift ;;
        *) shift ;;
    esac
done
printf '%s\n' "$url" >> "$CURL_LOG"
case "$url" in
    https://github.com/agent-teams-ai/sub2api-standalone/releases/download/v1.2.3/sub2api_1.2.3_linux_amd64.tar.gz) cp "$FIXTURE_DIR/archive" "$out" ;;
    https://github.com/agent-teams-ai/sub2api-standalone/releases/download/v1.2.3/checksums.txt) cp "$FIXTURE_DIR/checksums" "$out" ;;
    https://api.github.com/repos/agent-teams-ai/sub2api-standalone/releases/tags/v1.2.3) printf 200 ;;
    *) exit 22 ;;
esac
EOF
chmod +x "$WORK/bin/curl"
export PATH="$WORK/bin:$PATH"
make_archive() {
    printf '#!/bin/sh\necho "diagnostic 2026.12.26"\necho "2026/12/26 14:12:34 Sub2API %s (commit: %s, built: fixture)" >&2\n' "$1" "$2" > "$FIXTURE_DIR/sub2api"
    chmod +x "$FIXTURE_DIR/sub2api"
    tar -czf "$FIXTURE_DIR/archive" -C "$FIXTURE_DIR" sub2api
    printf '%s  sub2api_1.2.3_linux_amd64.tar.gz\n' "$(shasum -a 256 "$FIXTURE_DIR/archive" | awk '{print $1}')" > "$FIXTURE_DIR/checksums"
}
reset_install() {
    printf old-binary > "$WORK/install/sub2api"
    printf standalone > "$WORK/install/.distribution"
}
run_install() {
    bash -c 'source <(sed "\$d" "$1"); INSTALL_DIR=$2; OS=linux; ARCH=${TEST_ARCH:-amd64}; LATEST_VERSION=v1.2.3; download_and_extract' bash "$ROOT/deploy/install.sh" "$WORK/install"
}
reject_preserving() {
    if run_install > "$WORK/result" 2>&1; then
        echo "Accepted invalid archive: $1" >&2; exit 1
    fi
    [ "$(cat "$WORK/install/sub2api")" = old-binary ] || { echo "Changed prior install: $1" >&2; exit 1; }
    [ ! -e "$WORK/install/sub2api.new" ] || exit 1
}
# prepare_download is deliberately called under || by its caller. A failed
# temporary directory must still stop before any network download or root write.
reset_install
: > "$CURL_LOG"
if bash -c '
    source <(sed "\$d" "$1")
    INSTALL_DIR=$2; OS=linux; ARCH=amd64; LATEST_VERSION=v1.2.3
    mktemp() { return 1; }
    download_and_extract || exit 1
' bash "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/mktemp-output" 2>&1; then
    echo 'Accepted temporary-directory failure' >&2; exit 1
fi
[ ! -s "$CURL_LOG" ] || { echo 'Downloaded after temporary-directory failure' >&2; exit 1; }
[ "$(cat "$WORK/install/sub2api")" = old-binary ]
make_archive 1.2.3 "$REVISION"
reset_install
rm "$WORK/install/sub2api"
run_install >/dev/null
"$WORK/install/sub2api" --version 2>&1 | grep -Fq "commit: $REVISION,"
if run_install > "$WORK/fresh-repeat" 2>&1; then echo 'Fresh path overwrote an existing installation' >&2; exit 1; fi
"$WORK/install/sub2api" --version 2>&1 | grep -Fq "commit: $REVISION,"
[ ! -e "$WORK/install/.sub2api-update.lock" ]
reported_version=$(bash -c 'source <(sed "\$d" "$1"); INSTALL_DIR=$2; get_current_version' bash "$ROOT/deploy/install.sh" "$WORK/install")
[ "$reported_version" = 1.2.3 ] || { echo "Dated stderr version parsed as $reported_version" >&2; exit 1; }
if bash -c '
    source <(sed "\$d" "$1")
    INSTALL_DIR=$2; LANG_CHOICE=en
    get_latest_version() { return 1; }
    upgrade
' bash "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/current-version-output" 2>&1; then exit 1; fi
grep -Fq 'Current version: 1.2.3' "$WORK/current-version-output"
grep -Fq '/sub2api-standalone/releases/download/v1.2.3/' "$CURL_LOG"
if grep -q 'Wei-Shaw' "$CURL_LOG"; then echo 'Upstream fallback' >&2; exit 1; fi
reset_install
rm "$FIXTURE_DIR/checksums"
reject_preserving 'missing checksums'
make_archive 1.2.3 "$REVISION"
printf corrupt >> "$FIXTURE_DIR/archive"
reject_preserving 'wrong bytes'
make_archive 9.9.9 "$REVISION"
reject_preserving 'wrong binary version'
make_archive 1.2.3 2222222222222222222222222222222222222222
reject_preserving 'wrong binary source'
make_archive 1.2.3 "$REVISION"
cat "$FIXTURE_DIR/checksums" >> "$FIXTURE_DIR/duplicate"
cat "$FIXTURE_DIR/duplicate" >> "$FIXTURE_DIR/checksums"
reject_preserving 'duplicate checksum row'
rm "$FIXTURE_DIR/archive"
reject_preserving 'missing platform archive'
make_archive 1.2.3 "$REVISION"
TEST_ARCH=s390x reject_preserving 'unsupported platform'
if bash -c 'source <(sed "\$d" "$1"); INSTALL_DIR=$2; get_latest_version' bash "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/no-release" 2>&1; then
    echo 'Selected implicit Standalone latest' >&2; exit 1
fi
grep -Fq 'No implicit Standalone artifact' "$WORK/no-release"
[ "$(cat "$WORK/install/sub2api")" = old-binary ]
# An unrecorded existing install requires an explicit selection; a recorded one rejects a switch.
rm "$WORK/install/.distribution"
if SUB2API_DISTRIBUTION= bash -c 'source <(sed "\$d" "$1"); INSTALL_DIR=$2; select_distribution' bash "$ROOT/deploy/install.sh" "$WORK/install" >/dev/null 2>&1; then exit 1; fi
printf upstream > "$WORK/install/.distribution"
if run_install >/dev/null 2>&1; then echo 'Changed recorded source' >&2; exit 1; fi
# Exercise the real upgrade ordering and recovery route with an isolated service adapter.
reset_install
make_archive 1.2.3 "$REVISION"
export SERVICE_LOG="$WORK/service.log"
if bash -c '
    source <(sed "\$d" "$1")
    INSTALL_DIR=$2; OS=linux; ARCH=amd64
    chown() { :; }
    sleep() { :; }
    systemctl() {
        printf "%s\n" "$*" >> "$SERVICE_LOG"
        if [ "$1" = start ] && [ ! -e "$INSTALL_DIR/start-failed" ]; then
            touch "$INSTALL_DIR/start-failed"; return 1
        fi
        return 0
    }
    install_version v1.2.3
' bash "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/recovery-output" 2>&1; then
    echo 'Reported successful upgrade after start failure' >&2; exit 1
fi
[ "$(cat "$WORK/install/sub2api")" = old-binary ]
grep -Fq 'restored previous binary' "$WORK/recovery-output"
[ "$(grep -c '^start sub2api$' "$SERVICE_LOG")" -eq 2 ]
reset_install
printf invalid > "$FIXTURE_DIR/checksums"
: > "$SERVICE_LOG"
if bash -c '
    source <(sed "\$d" "$1")
    INSTALL_DIR=$2; OS=linux; ARCH=amd64
    systemctl() { printf "%s\n" "$*" >> "$SERVICE_LOG"; }
    install_version v1.2.3
' bash "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/order-output" 2>&1; then exit 1; fi
[ ! -s "$SERVICE_LOG" ] || { echo 'Stopped prior service before archive verification' >&2; exit 1; }
[ "$(cat "$WORK/install/sub2api")" = old-binary ]
# Inject each fallible phase through the actual installer transaction. These
# adapters model a service process, while copies/permissions/renames use real files.
cat > "$WORK/transaction-check.sh" <<'EOF'
#!/usr/bin/env bash
source <(sed "\$d" "$1")
INSTALL_DIR=$2; OS=linux; ARCH=amd64
log() { printf '%s\n' "$1" >> "$SERVICE_LOG"; }
fail_once() {
    [ "$FAIL_POINT" = "$1" ] && [ ! -f "$INSTALL_DIR/fault-used" ] || return 1
    touch "$INSTALL_DIR/fault-used"
    return 0
}
cp() {
    local phase=copy target="${!#}"
    case "$target" in
        */binary.new) phase=stage-copy ;;
        */previous) phase=backup-copy ;;
        */previous.distribution) phase=record-backup ;;
    esac
    log "$phase"
    if fail_once "$phase"; then return 1; fi
    command cp "$@"
}
chmod() {
    if [[ "${!#}" == */binary.new ]]; then
        log stage-chmod
        if fail_once stage-chmod; then return 1; fi
    fi
    command chmod "$@"
}
chown() {
    log stage-chown
    if [ "${HOLD_UPDATE:-}" = yes ]; then
        touch "$INSTALL_DIR/holding-update"
        while [ ! -e "$INSTALL_DIR/release-update" ]; do /bin/sleep 0.05; done
    fi
    if fail_once stage-chown; then return 1; fi
    # The fixture has no system service identity; file custody stays with the test user.
}
mv() {
    local phase=restore
    case "$2" in
        */binary.new) phase=rename-binary ;;
        */distribution.new) phase=rename-record ;;
    esac
    log "$phase"
    if fail_once "$phase"; then return 1; fi
    command mv "$@" || return 1
    if [ "$phase" = rename-record ] && [ "$FAIL_POINT" = interrupt-after-rename ]; then kill -TERM "$BASHPID"; fi
}
sleep() { :; }
systemctl() {
    case "$1" in
        is-active)
            if [ -e "$INSTALL_DIR/started-new" ] && fail_once readiness; then
                printf inactive > "$INSTALL_DIR/service-state"
            fi
            [ "$(cat "$INSTALL_DIR/service-state")" = active ] || return 3 ;;
        stop)
            log stop
            printf inactive > "$INSTALL_DIR/service-state"
            if [ "$FAIL_POINT" = interrupt ]; then kill -TERM "$BASHPID"; fi
            if fail_once stop; then return 1; fi ;;
        start)
            log start
            printf active > "$INSTALL_DIR/service-state"
            if grep -q Sub2API "$INSTALL_DIR/sub2api"; then touch "$INSTALL_DIR/started-new"; fi
            if fail_once start; then printf inactive > "$INSTALL_DIR/service-state"; return 1; fi ;;
        *) return 1 ;;
    esac
}
if [ -n "${CALLER_KIND:-}" ]; then
    check_root() { :; }
    detect_platform() { :; }
    check_dependencies() { :; }
    select_language() { :; }
    get_latest_version() { LATEST_VERSION=v1.2.3; }
    prepare_download() { select_distribution; TEMP_DIR="$FIXTURE_DIR"; }
    if [ "$CALLER_KIND" = default ]; then main; else main install; fi
else
    install_version v1.2.3
fi
EOF
make_archive 1.2.3 "$REVISION"
for point in stage-copy stage-chmod stage-chown backup-copy record-backup stop rename-binary rename-record start readiness; do
    reset_install
    rm -f "$WORK/install/fault-used" "$WORK/install/started-new"
    printf active > "$WORK/install/service-state"
    : > "$SERVICE_LOG"
    if FAIL_POINT="$point" bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/failure-$point" 2>&1; then
        echo "Reported successful update after $point failure" >&2; exit 1
    fi
    [ "$(cat "$WORK/install/sub2api")" = old-binary ]
    [ "$(cat "$WORK/install/.distribution")" = standalone ]
    [ "$(cat "$WORK/install/service-state")" = active ]
    case "$point" in
        stage-*|backup-copy|record-backup)
            ! grep -q '^stop$' "$SERVICE_LOG" || { echo "Stopped service before $point completed" >&2; exit 1; } ;;
        *)
            # Stopping is permitted only after all required preparation succeeded.
            awk '/^stage-copy$|^stage-chmod$|^stage-chown$|^backup-copy$|^record-backup$/ { prepared++ } /^stop$/ { if (prepared != 5) exit 1; exit }' "$SERVICE_LOG" ;;
    esac
done
# Inactive services remain inactive, including when a first source record fails.
for point in rename-record none; do
    reset_install
    rm -f "$WORK/install/.distribution" "$WORK/install/fault-used" "$WORK/install/started-new"
    printf inactive > "$WORK/install/service-state"
    : > "$SERVICE_LOG"
    if FAIL_POINT="$point" bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/inactive-$point" 2>&1; then
        [ "$point" = none ] || exit 1
    else
        [ "$point" != none ] || exit 1
        [ "$(cat "$WORK/install/sub2api")" = old-binary ]
        [ ! -e "$WORK/install/.distribution" ]
    fi
    [ "$(cat "$WORK/install/service-state")" = inactive ]
    ! grep -Eq '^(stop|start)$' "$SERVICE_LOG"
done
# Existing explicit upstream installs must reach the same guarded transaction
# from both install spellings, rather than the fresh-install replacement path.
for caller in default install; do
    reset_install
    printf upstream > "$WORK/install/.distribution"
    rm -f "$WORK/install/fault-used" "$WORK/install/started-new"
    printf active > "$WORK/install/service-state"
    : > "$SERVICE_LOG"
    if SUB2API_DISTRIBUTION=upstream CALLER_KIND="$caller" FAIL_POINT=stage-chown bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/caller-$caller" 2>&1; then
        echo "Existing $caller caller bypassed guarded upgrade" >&2; exit 1
    fi
    grep -q '^stage-chown$' "$SERVICE_LOG"
    ! grep -Eq '^(stop|start)$' "$SERVICE_LOG"
    [ "$(cat "$WORK/install/sub2api")" = old-binary ]
    [ "$(cat "$WORK/install/.distribution")" = upstream ]
    [ "$(cat "$WORK/install/service-state")" = active ]
done
# Empty Go-held locks and a concurrent CLI both exclude a second writer.
reset_install
mkdir "$WORK/install/.sub2api-update.lock"
: > "$SERVICE_LOG"
if FAIL_POINT=none bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/held-lock-output" 2>&1; then exit 1; fi
grep -q 'Installation is locked' "$WORK/held-lock-output"
[ ! -s "$SERVICE_LOG" ]
rmdir "$WORK/install/.sub2api-update.lock"
rm -f "$WORK/install/holding-update" "$WORK/install/release-update" "$WORK/install/fault-used" "$WORK/install/started-new"
printf active > "$WORK/install/service-state"
HOLD_UPDATE=yes FAIL_POINT=none bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/concurrent-first" 2>&1 &
first_pid=$!
for attempt in {1..100}; do
    [ ! -e "$WORK/install/holding-update" ] || break
    /bin/sleep 0.05
done
[ -e "$WORK/install/holding-update" ] || { echo 'First update never reached held stage' >&2; exit 1; }
if FAIL_POINT=none bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/concurrent-second" 2>&1; then exit 1; fi
grep -q 'Installation is locked' "$WORK/concurrent-second"
touch "$WORK/install/release-update"
wait "$first_pid"
first_pid=""
[ ! -e "$WORK/install/.sub2api-update.lock" ]
# Interrupted mutation keeps the original active state and refuses a blind retry.
reset_install
rm -f "$WORK/install/fault-used" "$WORK/install/started-new"
printf active > "$WORK/install/service-state"
: > "$SERVICE_LOG"
if FAIL_POINT=interrupt bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/interrupted-output" 2>&1; then exit 1; fi
lock="$WORK/install/.sub2api-update.lock"
[ -f "$lock/owner" ] && [ -f "$lock/pending" ]
grep -Fxq was_active=true "$lock/pending"
transaction=$(cat "$lock/owner")
[ "$(cat "$transaction/previous")" = old-binary ]
[ "$(cat "$WORK/install/service-state")" = inactive ]
if FAIL_POINT=none bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/interrupted-retry" 2>&1; then exit 1; fi
grep -q 'Installation is locked' "$WORK/interrupted-retry"
[ "$(grep -c '^stop$' "$SERVICE_LOG")" -eq 1 ]
# Only this fixture's owner performs manual recovery; there is no takeover API.
rm "$lock/pending" "$lock/owner"
rmdir "$lock"
printf active > "$WORK/install/service-state"
# An interruption after both renames must also refuse the same-version shortcut.
reset_install
rm -f "$WORK/install/fault-used" "$WORK/install/started-new"
printf active > "$WORK/install/service-state"
if FAIL_POINT=interrupt-after-rename bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/interrupted-renamed" 2>&1; then exit 1; fi
[ "$(cat "$WORK/install/service-state")" = inactive ]
if FAIL_POINT=none bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/interrupted-same-version" 2>&1; then exit 1; fi
grep -q 'Installation is locked' "$WORK/interrupted-same-version"
lock="$WORK/install/.sub2api-update.lock"
rm "$lock/pending" "$lock/owner"
rmdir "$lock"
# Preserve a legacy API backup without exposing it as the CLI's predecessor.
for point in rename-record none; do
    reset_install
    printf stale-api-backup > "$WORK/install/sub2api.backup"
    rm -f "$WORK/install/fault-used" "$WORK/install/started-new"
    printf active > "$WORK/install/service-state"
    if FAIL_POINT="$point" bash "$WORK/transaction-check.sh" "$ROOT/deploy/install.sh" "$WORK/install" > "$WORK/backup-$point" 2>&1; then
        [ "$point" = none ] || exit 1
        [ ! -e "$WORK/install/sub2api.backup" ]
        transaction=$(sed -n 's/.*Backup retained: \(.*\)\/previous.*/\1/p' "$WORK/backup-$point")
        [ "$(cat "$transaction/previous-api-backup")" = stale-api-backup ]
        [ "$(cat "$transaction/previous")" = old-binary ]
    else
        [ "$point" != none ] || exit 1
        [ "$(cat "$WORK/install/sub2api.backup")" = stale-api-backup ]
        [ "$(cat "$WORK/install/sub2api")" = old-binary ]
    fi
    [ ! -e "$WORK/install/.sub2api-update.lock" ]
done
# A source record changed after an anonymous download is not authority to relabel
# those bytes. Both placement routes must refuse before copying or stopping.
make_archive 1.2.3 "$REVISION"
for route in existing fresh; do
    reset_install
    [ "$route" != fresh ] || rm "$WORK/install/sub2api"
    : > "$SERVICE_LOG"
    if SUB2API_DISTRIBUTION= bash -c '
        source <(sed "\$d" "$1")
        INSTALL_DIR=$2; OS=linux; ARCH=amd64; LATEST_VERSION=v1.2.3
        prepare_download || exit 1
        printf upstream > "$INSTALL_DIR/.distribution"
        cp() { printf copy >> "$SERVICE_LOG"; command cp "$@"; }
        systemctl() { printf service >> "$SERVICE_LOG"; return 0; }
        chown() { :; }
        if [ "$3" = fresh ]; then install_prepared_binary; else replace_installed_binary; fi
    ' bash "$ROOT/deploy/install.sh" "$WORK/install" "$route" > "$WORK/source-race-$route" 2>&1; then
        echo "Relabeled downloaded bytes after source change: $route" >&2; exit 1
    fi
    grep -q 'Release source changed after download' "$WORK/source-race-$route"
    [ ! -s "$SERVICE_LOG" ]
    [ "$(cat "$WORK/install/.distribution")" = upstream ]
    if [ "$route" = fresh ]; then [ ! -e "$WORK/install/sub2api" ]; else [ "$(cat "$WORK/install/sub2api")" = old-binary ]; fi
    [ ! -e "$WORK/install/.sub2api-update.lock" ]
done
printf 'Standalone archive integrity, source race, update exclusion, interrupted refusal and predecessor checks passed.\n'
