#!/bin/bash
# Prepare a new deployment from one explicitly selected source and artifact.
# Does not start containers or change an existing deployment.
set -euo pipefail

fail() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

main() {
    local distribution="${SUB2API_DISTRIBUTION:-standalone}"
    local revision="${SUB2API_SOURCE_REVISION:-}"
    local image="${SUB2API_IMAGE:-}"
    local repository
    case "$distribution" in
        standalone)
            repository=agent-teams-ai/sub2api-standalone
            [[ "$image" =~ ^ghcr\.io/agent-teams-ai/sub2api@sha256:[a-f0-9]{64}$ ]] || \
                fail 'No verified Standalone image selected. Set SUB2API_IMAGE to ghcr.io/agent-teams-ai/sub2api@sha256:<digest>. No files changed.'
            ;;
        upstream)
            repository=Wei-Shaw/sub2api
            [[ "$image" =~ ^[a-zA-Z0-9./:_@-]+$ ]] || fail 'Select an upstream image explicitly.'
            ;;
        *) fail 'SUB2API_DISTRIBUTION must be standalone or upstream.' ;;
    esac
    [[ "$revision" =~ ^[a-f0-9]{40}$ ]] || fail 'Set SUB2API_SOURCE_REVISION to the full selected source commit. No files changed.'
    for existing in docker-compose.yml .env .env.example data postgres_data redis_data; do
        [[ ! -e "$existing" ]] || fail "Existing deployment path '$existing' is preserved. Use its current source and the documented upgrade path."
    done
    command -v curl >/dev/null || fail 'curl is required.'
    command -v openssl >/dev/null || fail 'openssl is required.'
    command -v docker >/dev/null && docker compose version >/dev/null 2>&1 || fail 'Docker Compose is required to validate the prepared configuration.'

    staging=$(mktemp -d)
    trap 'rm -rf "$staging"' EXIT
    local raw="https://raw.githubusercontent.com/${repository}/${revision}/deploy"
    curl -q --fail --silent --show-error --location "$raw/docker-compose.local.yml" -o "$staging/docker-compose.yml"
    curl -q --fail --silent --show-error --location "$raw/.env.example" -o "$staging/.env.example"
    # Reject incomplete/error responses before creating local state.
    grep -q '^services:' "$staging/docker-compose.yml" || fail 'Invalid Compose template.'
    grep -q '^POSTGRES_PASSWORD=' "$staging/.env.example" || fail 'Invalid environment template.'
    if [[ "$distribution" == standalone ]]; then
        grep -Fq 'image: ${SUB2API_IMAGE:?' "$staging/docker-compose.yml" || fail 'Source template does not support explicit artifact selection.'
    fi
    local jwt totp postgres admin
    jwt=$(openssl rand -hex 32)
    totp=$(openssl rand -hex 32)
    postgres=$(openssl rand -hex 32)
    admin="admin-$(openssl rand -hex 6)@sub2api.local"
    umask 077
    # Keep unknown template options, replace only values this preparation owns.
    sed -e '/^JWT_SECRET=/d' -e '/^TOTP_ENCRYPTION_KEY=/d' \
        -e '/^POSTGRES_PASSWORD=/d' -e '/^ADMIN_EMAIL=/d' \
        -e '/^SUB2API_IMAGE=/d' -e '/^SUB2API_DISTRIBUTION=/d' \
        -e '/^SUB2API_SOURCE_REVISION=/d' "$staging/.env.example" > "$staging/.env"
    cat >> "$staging/.env" <<EOF
JWT_SECRET=$jwt
TOTP_ENCRYPTION_KEY=$totp
POSTGRES_PASSWORD=$postgres
ADMIN_EMAIL=$admin
SUB2API_IMAGE=$image
SUB2API_DISTRIBUTION=$distribution
SUB2API_SOURCE_REVISION=$revision
EOF
    docker compose --env-file "$staging/.env" -f "$staging/docker-compose.yml" config --quiet
    local configured_images
    configured_images=$(docker compose --env-file "$staging/.env" -f "$staging/docker-compose.yml" config --images)
    printf '%s\n' "$configured_images" | grep -Fxq "$image" || fail 'Compose template does not select the requested image. No files changed.'
    mv "$staging/docker-compose.yml" docker-compose.yml
    mv "$staging/.env.example" .env.example
    mv "$staging/.env" .env
    mkdir data postgres_data redis_data
    printf 'Prepared %s at %s with image %s. Secrets are in mode-600 .env.\n' "$repository" "$revision" "$image"
    printf 'Review .env, then run: docker compose up -d\n'
}
main "$@"
