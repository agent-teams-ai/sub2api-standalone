#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/bin" "$WORK/deployment"
export TEMPLATE_ROOT="$ROOT/deploy" CURL_LOG="$WORK/curl.log"
export SUB2API_IMAGE=ghcr.io/agent-teams-ai/sub2api@sha256:1111111111111111111111111111111111111111111111111111111111111111
export DATABASE_HOST=fixture DATABASE_PASSWORD=fixture REDIS_HOST=fixture
export SUB2API_SOURCE_REVISION=2222222222222222222222222222222222222222 SUB2API_DISTRIBUTION=standalone
cat > "$WORK/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -eu
url= out=
while [ "$#" -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift 2 ;;
        https://*) url=$1; shift ;;
        *) shift ;;
    esac
done
printf '%s\n' "$url" >> "$CURL_LOG"
case "$url" in
    https://raw.githubusercontent.com/agent-teams-ai/sub2api-standalone/2222222222222222222222222222222222222222/deploy/docker-compose.local.yml)
        if [ "${FAIL_TEMPLATE:-}" = invalid ]; then
            printf 'services: [broken\n# image: ${SUB2API_IMAGE:?required}\n' > "$out"
        else
            cp "$TEMPLATE_ROOT/docker-compose.local.yml" "$out"
        fi ;;
    https://raw.githubusercontent.com/agent-teams-ai/sub2api-standalone/2222222222222222222222222222222222222222/deploy/.env.example)
        [ "${FAIL_TEMPLATE:-}" != yes ] || exit 22
        cp "$TEMPLATE_ROOT/.env.example" "$out" ;;
    *) exit 22 ;;
esac
EOF
chmod +x "$WORK/bin/curl"
export PATH="$WORK/bin:$PATH"
cd "$WORK/deployment"
reject_empty() {
    if bash "$ROOT/deploy/docker-deploy.sh" > "$WORK/output" 2>&1; then echo 'Accepted invalid deployment input' >&2; exit 1; fi
    [ -z "$(ls -A)" ] || { echo 'Changed deployment on refusal' >&2; exit 1; }
}
SUB2API_IMAGE= reject_empty
SUB2API_IMAGE=ghcr.io/agent-teams-ai/sub2api:latest reject_empty
SUB2API_IMAGE=weishaw/sub2api:latest reject_empty
SUB2API_SOURCE_REVISION=main reject_empty
FAIL_TEMPLATE=yes reject_empty
FAIL_TEMPLATE=invalid reject_empty
bash "$ROOT/deploy/docker-deploy.sh" > "$WORK/output"
grep -Fxq "SUB2API_IMAGE=$SUB2API_IMAGE" .env
grep -Fxq "SUB2API_SOURCE_REVISION=$SUB2API_SOURCE_REVISION" .env
case "$(uname -s)" in
    Darwin) mode=$(stat -f '%Lp' .env) ;;
    *) mode=$(stat -c '%a' .env) ;;
esac
[ "$mode" = 600 ]
[ "$(grep -c '/2222222222222222222222222222222222222222/deploy/' "$CURL_LOG")" -ge 2 ]
cp .env "$WORK/previous.env"
if bash "$ROOT/deploy/docker-deploy.sh" > "$WORK/output" 2>&1; then echo 'Overwrote existing deployment' >&2; exit 1; fi
cmp .env "$WORK/previous.env"
# Exercise the real Compose interpolation and selected image, without a daemon or pull.
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    printf "POSTGRES_PASSWORD=fixture\n" > "$WORK/blank.env"
    for manifest in docker-compose.yml docker-compose.local.yml docker-compose.standalone.yml; do
        docker compose --env-file .env -f "$ROOT/deploy/$manifest" config --images | grep -Fxq "$SUB2API_IMAGE"
        if SUB2API_IMAGE= docker compose --env-file "$WORK/blank.env" -f "$ROOT/deploy/$manifest" config > "$WORK/compose-output" 2>&1; then
            echo "Compose accepted an absent image: $manifest" >&2; exit 1
        fi
        grep -q 'SUB2API_IMAGE' "$WORK/compose-output" || { cat "$WORK/compose-output" >&2; exit 1; }
    done
else
    echo 'Docker Compose is required for actual configuration verification.' >&2
    exit 1
fi
printf 'Standalone template revision, artifact selection, Compose and preservation checks passed.\n'
