# Standalone installation and updates

The organization source is [agent-teams-ai/sub2api-standalone](https://github.com/agent-teams-ai/sub2api-standalone). Its canonical registry package is `ghcr.io/agent-teams-ai/sub2api`.

## Verified release

[Standalone 0.2.24](https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v0.2.24) contains archives for Linux amd64 and arm64, macOS amd64 and arm64, and Windows amd64. All five archives use source commit `39bcf8abfca4e98227639cc6d7f57725533d3c5f`. [Account Gateway #141](https://github.com/agent-teams-ai/account-gateway/pull/141) uses that same commit.

The multi-architecture container image is pending. The [release workflow](https://github.com/agent-teams-ai/sub2api-standalone/actions/runs/52063473171) staged amd64 in the private GHCR package. GHCR returned HTTP 403 during the arm64 push, so the version index is absent. Keep the current verified image for an existing container installation. For a fresh test, use the release archive or the source build below.

## Build from the release source

Use the exact release source for a reproducible TEST build.

```bash
SOURCE_REVISION=39bcf8abfca4e98227639cc6d7f57725533d3c5f
git clone https://github.com/agent-teams-ai/sub2api-standalone.git
cd sub2api-standalone
git checkout --detach "$SOURCE_REVISION"
test "$(git rev-parse HEAD)" = "$SOURCE_REVISION"
docker build --build-arg COMMIT="$SOURCE_REVISION" \
  --label org.opencontainers.image.source=https://github.com/agent-teams-ai/sub2api-standalone \
  -t sub2api-source:"$SOURCE_REVISION" .
```

Use the checked-out toolchain pins and Dockerfile. This builds local bytes without publishing or changing a running installation. Record the resulting local image ID and actual source SHA; qualify the native Gateway behavior separately. A local source image is not a verified registry digest. To run that local build in a disposable TEST environment, keep its Compose file in a separate test directory, select the explicit local image, set `SUB2API_MANAGED_CONTAINER=true`, and supply disposable PostgreSQL/Redis data. Do not replace an existing deployment's image.

## Install a verified image

Only after the release owner supplies a readable digest built from the accepted source SHA, set `SUB2API_SOURCE_REVISION` to that full SHA and `SUB2API_IMAGE` to `ghcr.io/agent-teams-ai/sub2api@sha256:` followed by the verified 64-digit digest. The examples deliberately contain no invented digest.

From that exact source checkout, in a **new empty deployment directory**, run `bash /path/to/that/checkout/deploy/docker-deploy.sh` with those two variables exported. It fetches Compose and environment templates from the same immutable Standalone revision. Missing/invalid digest, missing revision, failed downloads or existing deployment paths cause refusal. It does not start containers. Review the generated mode-600 `.env`, then run `docker compose config` and `docker compose up -d` when deployment is authorized.

For manual Compose, copy `deploy/.env.example` and the selected Compose file from the same checkout, set the same image and revision explicitly, and review `docker compose config` before startup. For Apple container, run `deploy/apple-container.sh init`, edit its `.env` with the verified digest in `SUB2API_IMAGE`, then follow the [Apple operator guide](../deploy/APPLE_CONTAINER.md). Organization preparation validates the canonical digest; an operator-selected local source image remains a separate TEST scenario.

Retain the previous verified digest and a compatible database/data backup. Organization container dashboards cannot replace or roll back the binary; the container owner selects the image. Image rollback cannot undo database migrations.

## Install a verified archive

Obtain the exact Standalone release version, its accepted full source SHA, the platform archive and `checksums.txt` from the same Standalone release. No release, missing platform, missing/duplicate checksum or mismatch means no available supported build; do not use an upstream file instead.

On a Linux systemd host, use Bash 4+ from the exact source checkout.

```bash
SELECTED_VERSION=0.2.24
SUB2API_SOURCE_REVISION=39bcf8abfca4e98227639cc6d7f57725533d3c5f
sudo env SUB2API_DISTRIBUTION=standalone SUB2API_SOURCE_REVISION="$SUB2API_SOURCE_REVISION" \
  bash deploy/install.sh install -v "$SELECTED_VERSION"
```

The installer fetches only Standalone URLs, verifies the exact checksum row and bytes, checks the binary's reported version and full source commit, then installs it. It stages the new binary, ownership and source record and backs up the old binary and record before stopping the previous service. A failed mutation or bounded service-start confirmation restores both and the previous active/inactive state. The service check observes the systemd process state; it does not establish HTTP readiness or application E2E. Successful upgrades retain the backup directory reported by the installer; incomplete recovery retains it for operator repair. The source record prevents a later implicit source change. Preserve the checksum, version and commit with deployment evidence. Updating or rolling back a Standalone archive requires the same explicit version/source selection.

The host installer and binary dashboard mutations share `.sub2api-update.lock` beside the executable. A held lock is never reclaimed automatically. An interrupted CLI update retains `owner` and `pending` records with its transaction path and original service state; a retry refuses even when the installed version already matches the requested version. The operator must inspect the installed bytes/source record, retained predecessor and actual unit state, reconcile or restore the interrupted operation, and verify the result before removing only the owned records and empty lock. Do not delete recovery evidence or guess that an inactive unit was intentionally stopped. This lock coordinates supported update writers, not arbitrary filesystem edits or the separate destructive uninstall procedure.

A successful CLI upgrade retains any older adjacent `sub2api.backup` in the reported transaction as `previous-api-backup`, alongside the immediate predecessor `previous`. It no longer exposes the older backup as the dashboard's unversioned predecessor. A handled failed upgrade restores the prior adjacent backup unchanged. Use an eligible explicit release version or operator recovery from the retained CLI unit for a host-managed rollback.

Dashboard updates likewise retain an older adjacent backup in a `.sub2api-backup-*` directory before creating the immediate `.backup` predecessor. Incomplete file restoration leaves the shared lock for operator repair. Backup retention is operator-owned; these workflows do not silently delete previous backup bytes.

Only artifacts from the exact source qualified by the current CI and Gateway lanes are supported for the organization path. Checksums and version/source metadata alone do not establish the update-owner behavior. Pre-S1 historical source/archives are not qualified for this deployment or rollback model; the release owner must compare preparation and the tag target to the accepted source before publication. This first publication has no qualified historical release to offer as a fallback.

## Existing upstream installations

Keep the prior image, repository and configuration. Do not run deployment preparation over existing files. An unrecorded existing binary requires an explicit selection of its current distribution before modification. `SUB2API_DISTRIBUTION=upstream` selects `Wei-Shaw/sub2api`; it is never an error fallback. An existing Apple `.env` with an explicit `weishaw/sub2api` image and no distribution remains upstream. For migrated Compose files set `SUB2API_DISTRIBUTION=upstream` and `SUB2API_IMAGE` to the previous explicit upstream reference. This does not establish organization-engine compatibility.

The legacy upstream examples in the README remain upstream-only. Organization instructions never claim that upstream releases contain custom Gateway changes. See the [migration history](standalone-repository-migration.md) for retained source and review evidence.

## Dashboard update ownership

The dashboard and its backend use Standalone releases by default. The installer records the distribution in `.distribution` beside the binary; a missing environment selection retains that record, and a conflicting selection refuses. `SUB2API_DISTRIBUTION=upstream` remains an explicit upstream-only path. Cached release information includes its source, so a former upstream cache cannot select an organization update.

A missing release, foreign release URL, missing platform archive, absent checksum, incomplete download or mismatched executable version leaves the existing binary in place and reports unavailable update information. Archive updates require an exact platform/version filename and checksum from the same selected repository and version. Container images declare `SUB2API_MANAGED_CONTAINER=true`; Docker/Podman marker files also identify managed containers. The backend refuses dashboard update and both rollback operations there, including direct API calls. The dashboard links this guide instead of suggesting an upstream installation. Source builds are rebuilt from the chosen revision by their deployment owner.

This preserves the existing whole-binary update boundary and restart requirement. It does not adopt a module runtime or claim independently replaceable application features. A reusable release package was considered: image identity and artifact admission are Standalone product policy, while existing release helpers already own their mechanical build/provenance checks. A separate package would add a versioned dependency without a second policy consumer; these bounded changes remain with that owner.
