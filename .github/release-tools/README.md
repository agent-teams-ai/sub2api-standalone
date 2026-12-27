# Release matrix

The release workflow builds the frontend once, then runs each configured Go target on its own Linux runner. `CGO_ENABLED=0` permits cross-compilation. The target matrix is read from `.goreleaser.yaml`, including its exclusions; simple releases select Linux amd64 only.

Each build uses GoReleaser OSS in snapshot mode with the selected release version and one target. Archive naming, bundled files, Go flags and release templates remain in the existing GoReleaser configurations. Every archive is accompanied by its source commit, target, version and SHA256. The publishing job verifies the complete matrix before building images or publishing. It uses GoReleaser's `extra_files` support to publish existing archives and checksums, with builds disabled. No Pro license is needed.

The Linux/amd64 build job verifies the collected archive and manifest, extracts its regular binary and checks the actual `--version` output against the prepared version and full source commit before upload. The read-only build job runs this command in a network-disabled container with only the binary mounted. The source checkout does not persist credentials. The helper rechecks the collected bytes after execution; the publisher later verifies those same uploaded archive and manifest bytes without executing the selected application binary under publication permissions.

Binary build jobs are uncached: they neither restore nor save Actions caches, and setup-go caching remains disabled. Matrix jobs upload uniquely named artifacts. The publishing job extracts only the regular Linux binary from each verified archive and restores its executable permission before constructing Docker contexts. QEMU remains limited to runtime-image instructions. GHCR is always retained. Simple mode still publishes only the amd64 GHCR image and the simple release description.

The event commit is the only checkout for source and tooling. Preparation verifies that it is in `origin/main` history. For a dry run, dispatch on `main` with its full commit SHA as the `tag` input. If `main` advances before dispatch, preparation refuses to build the new commit. For a manual tag release, dispatch on that same tag and provide its name as the input. Helper scripts and both existing GoReleaser templates are captured from the workflow revision and passed as a run-local artifact. The templates travel as non-hidden `goreleaser.yaml` and `goreleaser.simple.yaml`, preserving the existing template bytes without requiring hidden-file inclusion. Read-only build jobs use the selected application's build configuration; the publisher requires the captured workflow templates and never falls back to a selected-source template. Missing or malformed captured templates refuse publication configuration. The workflow serializes release runs to prevent simultaneous updates to moving image tags.

Preparation owns the image identity: `ghcr.io/agent-teams-ai/sub2api` for this repository. The image builder, both GoReleaser templates and the notification renderer consume that same output; the repository and OCI source remain `agent-teams-ai/sub2api-standalone`. The preparation log records the full source SHA, shared by the application and workflow tooling. Release tags are discovery references, not verified deployment digests; use the [Standalone installation guide](../../docs/standalone-installation.md) before changing an installation.

The default `immutable_only=true` path publishes only GHCR version and version-architecture tags. It never moves `latest`, major or minor tags, contacts DockerHub, sends Telegram messages or commits to the default branch. Tag-triggered releases always use this path. Preparation rejects a request combining immutable-only or dry-run mode with `notify=true` or `sync_version_file=true`.

The explicit manual input `immutable_only=false` retains the existing channel behavior: full releases update both architectures, moving aliases and optionally DockerHub when credentials exist; simple releases update only amd64 GHCR and replace `latest`. In that channel mode, `notify=true` and `sync_version_file=true` opt into those effects separately, and both default to false. Confirm package ownership, affected moving-tag consumers and rollback before selecting it. A tag push already starts a release, so do not also dispatch the same release manually.

## Validate without publication

From accepted main:

```bash
gh workflow run release.yml --ref main \
  -f tag=<exact-source-SHA> -f dry_run=true -f simple_release=false -f immutable_only=true
```

A dry run builds all selected archives and both runtime images, verifies artifact provenance and produces the final checksum file. It exports images locally as OCI archives instead of pushing them. It skips registry logins, GitHub Release publication, DockerHub description updates, Telegram notifications and VERSION synchronization. Test the simple path separately with `simple_release=true`.

Dry-run artifacts are available in the Actions run, including `release-dry-run-report`. Compare job start/end times and GoReleaser's build duration. Binary builds are uncached, and publishing network time is not measured by dry runs.

Helper checks:

```bash
python -m pip install -r .github/release-tools/requirements-release.txt
python -m unittest discover -s .github/release-tools -p 'test_release_matrix.py'
bash -n .github/release-tools/release-images.sh
bash -n .github/release-tools/release-message.sh
```

## Historical backend in the database-upgrade smoke

The owning CI still builds the complete head release image and checks its fresh
installation and upgraded installation, including UI, login, migrations and
clean shutdown logs. The historical comparator only creates the old database,
admin and persisted configuration before that upgrade. It does not qualify an
old frontend, a complete old release image, or the separate declared rollback
image for new operation encodings.

`upgrade_comparator.py` builds the immutable base commit with its existing
nonembedded `backend/Makefile` target and exact Go pin. It records the source
revision, release linker fields and Go build information, and refuses dirty or
extra build inputs. It reuses the already-built head image by immutable image ID
only when the inherited runtime stages, backend resource preparation, relevant
global arguments, Docker context filters, entrypoint and every copied runtime
input match the base. The historical binary is mounted read-only at
`/app/sub2api`; the normal entrypoint, user, environment and upgrade volume are
retained. Any mismatch fails the smoke without rebuilding an old frontend.

The receipt becomes complete only after the existing upgraded UI, login,
migration and log checks pass. CI retains that receipt and binary/version
provenance. The binary itself is a run-local artifact, not a published release.

Run the bounded source/provenance guards with:

```sh
python -m unittest discover -s .github/release-tools -p 'test_upgrade_comparator.py'
```
