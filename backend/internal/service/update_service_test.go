//go:build unit

package service

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

type updateServiceCacheStub struct {
	data string
}

func (s *updateServiceCacheStub) GetUpdateInfo(context.Context) (string, error) {
	if s.data == "" {
		return "", errors.New("cache miss")
	}
	return s.data, nil
}

func (s *updateServiceCacheStub) SetUpdateInfo(_ context.Context, data string, _ time.Duration) error {
	s.data = data
	return nil
}

type updateServiceGitHubClientStub struct {
	release        *GitHubRelease
	recentReleases []*GitHubRelease
	recentErr      error
	latestErr      error
	repo           string
	archive        []byte
	checksums      []byte
	downloadErr    error
}

func (s *updateServiceGitHubClientStub) FetchLatestRelease(_ context.Context, repo string) (*GitHubRelease, error) {
	s.repo = repo
	return s.release, s.latestErr
}

func (s *updateServiceGitHubClientStub) FetchRecentReleases(context.Context, string, int) ([]*GitHubRelease, error) {
	return s.recentReleases, s.recentErr
}

func (s *updateServiceGitHubClientStub) DownloadFile(_ context.Context, _ string, dest string, _ int64) error {
	if s.downloadErr != nil {
		return s.downloadErr
	}
	return os.WriteFile(dest, s.archive, 0600)
}

func (s *updateServiceGitHubClientStub) FetchChecksumFile(context.Context, string) ([]byte, error) {
	return s.checksums, nil
}

// Test the binary installer independently of the runner's container environment.
func newBinaryUpdateTestService(cache UpdateCache, client GitHubReleaseClient, version, buildType string) *UpdateService {
	svc := NewUpdateService(cache, client, version, buildType)
	svc.updateMode = "binary"
	svc.explicitSource = true
	return svc
}

func TestUpdateServicePerformUpdateNoUpdateReturnsSentinel(t *testing.T) {
	svc := newBinaryUpdateTestService(
		&updateServiceCacheStub{},
		&updateServiceGitHubClientStub{
			release: &GitHubRelease{
				TagName: "v0.1.132",
				Name:    "v0.1.132",
				HTMLURL: "https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v0.1.132",
			},
		},
		"0.1.132",
		"release",
	)

	err := svc.PerformUpdate(context.Background())

	require.Error(t, err)
	require.True(t, errors.Is(err, ErrNoUpdateAvailable))
	require.ErrorIs(t, err, ErrNoUpdateAvailable)
}

func newRollbackTestService(current string, releases []*GitHubRelease) *UpdateService {
	for _, release := range releases {
		release.HTMLURL = "https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/" + release.TagName
		for _, asset := range updateTestAssets(strings.TrimPrefix(release.TagName, "v"), []byte("fixture")) {
			release.Assets = append(release.Assets, GitHubAsset{Name: asset.Name, BrowserDownloadURL: asset.DownloadURL, Size: asset.Size})
		}
	}
	return newBinaryUpdateTestService(
		&updateServiceCacheStub{},
		&updateServiceGitHubClientStub{recentReleases: releases},
		current,
		"release",
	)
}

func TestUpdateServiceListRollbackVersionsFiltersAndCaps(t *testing.T) {
	releases := []*GitHubRelease{
		{TagName: "v0.1.148", PublishedAt: "2026-07-09T00:00:00Z"},                       // newer than current: excluded
		{TagName: "v0.1.147", PublishedAt: "2026-07-08T00:00:00Z"},                       // current: excluded
		{TagName: "v0.1.146-rc1", PublishedAt: "2026-07-07T12:00:00Z", Prerelease: true}, // prerelease: excluded
		{TagName: "v0.1.146", PublishedAt: "2026-07-07T00:00:00Z"},
		{TagName: "v0.1.145", PublishedAt: "2026-07-06T00:00:00Z", Draft: true}, // draft: excluded
		{TagName: "v0.1.144", PublishedAt: "2026-07-05T00:00:00Z"},
		{TagName: "v0.1.144", PublishedAt: "2026-07-05T00:00:00Z"}, // duplicate: excluded
		{TagName: "v0.1.143", PublishedAt: "2026-07-04T00:00:00Z"},
		{TagName: "v0.1.142", PublishedAt: "2026-07-03T00:00:00Z"}, // beyond cap of 3: excluded
	}
	svc := newRollbackTestService("0.1.147", releases)

	versions, err := svc.ListRollbackVersions(context.Background())

	require.NoError(t, err)
	require.Len(t, versions, 3)
	require.Equal(t, "0.1.146", versions[0].Version)
	require.Equal(t, "0.1.144", versions[1].Version)
	require.Equal(t, "0.1.143", versions[2].Version)
}

func TestUpdateServiceListRollbackVersionsSortsUnorderedInput(t *testing.T) {
	releases := []*GitHubRelease{
		{TagName: "v0.1.144"},
		{TagName: "v0.1.146"},
		{TagName: "v0.1.145"},
	}
	svc := newRollbackTestService("0.1.147", releases)

	versions, err := svc.ListRollbackVersions(context.Background())

	require.NoError(t, err)
	require.Len(t, versions, 3)
	require.Equal(t, "0.1.146", versions[0].Version)
	require.Equal(t, "0.1.145", versions[1].Version)
	require.Equal(t, "0.1.144", versions[2].Version)
}

func TestUpdateServiceListRollbackVersionsEmptyWhenNoneOlder(t *testing.T) {
	releases := []*GitHubRelease{
		{TagName: "v0.1.147"},
		{TagName: "v0.1.148"},
	}
	svc := newRollbackTestService("0.1.147", releases)

	versions, err := svc.ListRollbackVersions(context.Background())

	require.NoError(t, err)
	require.Empty(t, versions)
}

func TestUpdateServiceListRollbackVersionsPropagatesFetchError(t *testing.T) {
	svc := newBinaryUpdateTestService(
		&updateServiceCacheStub{},
		&updateServiceGitHubClientStub{recentErr: errors.New("github unavailable")},
		"0.1.147",
		"release",
	)

	_, err := svc.ListRollbackVersions(context.Background())

	require.Error(t, err)
	require.Contains(t, err.Error(), "github unavailable")
}

func TestUpdateServiceRollbackToVersionRejectsDisallowedTargets(t *testing.T) {
	releases := []*GitHubRelease{
		{TagName: "v0.1.148"},
		{TagName: "v0.1.147"},
		{TagName: "v0.1.146"},
		{TagName: "v0.1.145"},
		{TagName: "v0.1.144"},
		{TagName: "v0.1.143"},
		{TagName: "v0.1.142"},
	}
	svc := newRollbackTestService("0.1.147", releases)

	for _, target := range []string{
		"",         // empty
		"0.1.147",  // current version
		"v0.1.147", // current version with prefix
		"0.1.148",  // newer than current
		"0.1.142",  // older than the 3 most recent
		"9.9.9",    // nonexistent
	} {
		err := svc.RollbackToVersion(context.Background(), target)
		require.ErrorIs(t, err, ErrRollbackVersionNotAllowed, "target %q should be rejected", target)
	}
}

func TestUpdateServiceRollbackToVersionAcceptsVPrefix(t *testing.T) {
	// The target passes artifact admission and fails at downloaded size verification,
	// proving the v-prefixed version itself was accepted.
	releases := []*GitHubRelease{
		{TagName: "v0.1.147"},
		{TagName: "v0.1.146"},
	}
	svc := newRollbackTestService("0.1.147", releases)

	err := svc.RollbackToVersion(context.Background(), "v0.1.146")

	require.Error(t, err)
	require.NotErrorIs(t, err, ErrRollbackVersionNotAllowed)
	require.Contains(t, err.Error(), "archive size does not match")
}

func updateTestAssets(version string, archive []byte) []Asset {
	name := fmt.Sprintf("sub2api_%s_%s_%s.tar.gz", version, runtime.GOOS, runtime.GOARCH)
	prefix := "https://github.com/agent-teams-ai/sub2api-standalone/releases/download/v" + version + "/"
	return []Asset{
		{Name: name, DownloadURL: prefix + name, Size: int64(len(archive))},
		{Name: "checksums.txt", DownloadURL: prefix + "checksums.txt", Size: 100},
	}
}

func TestUpdateServiceDistributionNeverFallsBack(t *testing.T) {
	for _, distribution := range []string{"", "upstream", "invalid"} {
		t.Run(distribution, func(t *testing.T) {
			t.Setenv("SUB2API_DISTRIBUTION", distribution)
			client := &updateServiceGitHubClientStub{latestErr: errors.New("no published release")}
			svc := NewUpdateService(&updateServiceCacheStub{}, client, "0.1.1", "release")
			info, err := svc.CheckUpdate(context.Background(), true)
			require.NoError(t, err)
			require.False(t, info.HasUpdate)
			require.NotEmpty(t, info.Warning)
			expected := githubRepo
			if distribution == "upstream" {
				expected = upstreamRepo
			}
			if distribution == "invalid" {
				expected = ""
			}
			require.Equal(t, expected, client.repo)
		})
	}
}

func TestUpdateServiceContainerRefusesMutations(t *testing.T) {
	t.Setenv("SUB2API_MANAGED_CONTAINER", "true")
	svc := NewUpdateService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	require.Equal(t, "container", svc.updateMode)
	require.ErrorIs(t, svc.PerformUpdate(context.Background()), ErrUpdateManagedExternally)
	require.ErrorIs(t, svc.Rollback(), ErrUpdateManagedExternally)
	require.ErrorIs(t, svc.RollbackToVersion(context.Background(), "0.1.0"), ErrUpdateManagedExternally)
	info, err := svc.CheckUpdate(context.Background(), true)
	require.NoError(t, err)
	require.Equal(t, "container", info.UpdateMode)
	require.Contains(t, info.Warning, "no stable release")
}

func TestUpdateServiceRejectsWrongSourceAndIncompleteRelease(t *testing.T) {
	for _, scenario := range []string{"empty", "platform", "source", "version", "checksum", "duplicate", "invalid-version"} {
		t.Run(scenario, func(t *testing.T) {
			assets := updateTestAssets("0.1.2", []byte("archive"))
			version := "0.1.2"
			switch scenario {
			case "empty":
				assets = nil
			case "platform":
				assets[0].Name = "sub2api_0.1.2_unknown_arch.tar.gz"
			case "source":
				assets[0].DownloadURL = "https://github.com/Wei-Shaw/sub2api/releases/download/v0.1.2/" + assets[0].Name
			case "version":
				assets[0].DownloadURL = "https://github.com/agent-teams-ai/sub2api-standalone/releases/download/v0.1.3/" + assets[0].Name
			case "checksum":
				assets = assets[:1]
			case "duplicate":
				assets = append(assets, assets[0])
			case "invalid-version":
				version = "latest"
			}
			svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
			_, _, err := svc.releaseAssets(version, assets)
			require.Error(t, err)
		})
	}
}

func TestUpdateServiceCacheCannotSelectUpstream(t *testing.T) {
	cache := &updateServiceCacheStub{}
	upstream := newBinaryUpdateTestService(cache, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	upstream.repository = upstreamRepo
	upstream.saveToCache(context.Background(), &UpdateInfo{LatestVersion: "99.0.0"})
	client := &updateServiceGitHubClientStub{latestErr: errors.New("standalone not published")}
	standalone := newBinaryUpdateTestService(cache, client, "0.1.1", "release")
	info, err := standalone.CheckUpdate(context.Background(), false)
	require.NoError(t, err)
	require.False(t, info.HasUpdate)
	require.Equal(t, githubRepo, client.repo)
}

func TestUpdateServiceInstallVerifiesBeforeReplacingPreviousBinary(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("binary archive updates are not supported on Windows")
	}
	for _, scenario := range []string{"valid", "prior-backup", "checksum", "truncated", "wrong-version", "download"} {
		t.Run(scenario, func(t *testing.T) {
			version := "0.1.2"
			if scenario == "wrong-version" {
				version = "0.1.3"
			}
			binary := []byte("#!/bin/sh\necho 'Sub2API " + version + " (commit: fixture, built: test)'\n")
			var buf bytes.Buffer
			gz := gzip.NewWriter(&buf)
			tw := tar.NewWriter(gz)
			require.NoError(t, tw.WriteHeader(&tar.Header{Name: "sub2api", Mode: 0755, Size: int64(len(binary))}))
			_, err := tw.Write(binary)
			require.NoError(t, err)
			require.NoError(t, tw.Close())
			require.NoError(t, gz.Close())
			archive := buf.Bytes()
			if scenario == "truncated" {
				archive = archive[:len(archive)/2]
			}
			assets := updateTestAssets("0.1.2", archive)
			checksums := []byte(fmt.Sprintf("%x  %s\n", sha256.Sum256(archive), assets[0].Name))
			if scenario == "checksum" {
				checksums = []byte("bad-checksum  " + assets[0].Name)
			}
			client := &updateServiceGitHubClientStub{archive: archive, checksums: checksums}
			if scenario == "download" {
				client.downloadErr = errors.New("network interrupted")
			}
			svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, client, "0.1.1", "release")
			target := filepath.Join(t.TempDir(), "sub2api")
			require.NoError(t, os.WriteFile(target, []byte("previous-installation"), 0755))
			if scenario == "prior-backup" {
				require.NoError(t, os.WriteFile(target+".backup", []byte("older-user-backup"), 0755))
			}
			err = svc.installReleaseAssets(context.Background(), "0.1.2", assets, target)
			installed, readErr := os.ReadFile(target)
			require.NoError(t, readErr)
			if scenario == "valid" || scenario == "prior-backup" {
				require.NoError(t, err)
				require.Equal(t, binary, installed)
				backup, err := os.ReadFile(target + ".backup")
				require.NoError(t, err)
				require.Equal(t, "previous-installation", string(backup))
				if scenario == "prior-backup" {
					archives, err := filepath.Glob(filepath.Join(filepath.Dir(target), ".sub2api-backup-*", "previous.backup"))
					require.NoError(t, err)
					require.Len(t, archives, 1)
					older, err := os.ReadFile(archives[0])
					require.NoError(t, err)
					require.Equal(t, "older-user-backup", string(older))
				}
			} else {
				require.Error(t, err)
				require.Equal(t, "previous-installation", string(installed))
				require.NoFileExists(t, target+".backup")
			}
		})
	}
}

func TestUpdateServiceRejectsForeignReleaseAtInstalledVersion(t *testing.T) {
	t.Setenv("SUB2API_DISTRIBUTION", "standalone")
	svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{release: &GitHubRelease{
		TagName: "v0.1.1", HTMLURL: "https://github.com/Wei-Shaw/sub2api/releases/tag/v0.1.1",
	}}, "0.1.1", "release")
	info, err := svc.CheckUpdate(context.Background(), true)
	require.NoError(t, err)
	require.False(t, info.HasUpdate)
	require.Contains(t, info.Warning, "release source does not match")
	require.Nil(t, info.ReleaseInfo)
}

func TestUpdateServiceRetainsInstallerDistribution(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	require.NoError(t, os.WriteFile(target, []byte("fixture"), 0755))
	require.Equal(t, "", recordedDistribution(target))
	record := filepath.Join(filepath.Dir(target), ".distribution")
	for _, value := range []string{"upstream", "standalone", "invalid", ""} {
		require.NoError(t, os.WriteFile(record, []byte(value+"\n"), 0600))
		expected := value
		if value == "" {
			expected = "invalid"
		}
		require.Equal(t, expected, recordedDistribution(target))
	}
}

func TestUpdateServiceRollbackListsOnlyInstallableArtifacts(t *testing.T) {
	releases := []*GitHubRelease{}
	for i, scenario := range []string{"simple", "platform", "source", "checksum", "valid"} {
		version := fmt.Sprintf("0.1.%d", 9-i)
		r := &GitHubRelease{TagName: "v" + version, HTMLURL: "https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v" + version}
		assets := updateTestAssets(version, []byte("fixture"))
		switch scenario {
		case "simple":
			assets = nil
		case "platform":
			assets[0].Name = "unsupported-platform.tar.gz"
		case "source":
			r.HTMLURL = "https://github.com/Wei-Shaw/sub2api/releases/tag/v" + version
		case "checksum":
			assets = assets[:1]
		}
		for _, a := range assets {
			r.Assets = append(r.Assets, GitHubAsset{Name: a.Name, BrowserDownloadURL: a.DownloadURL, Size: a.Size})
		}
		releases = append(releases, r)
	}
	svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{recentReleases: releases}, "0.1.10", "release")
	versions, err := svc.ListRollbackVersions(context.Background())
	require.NoError(t, err)
	require.Equal(t, []RollbackVersion{{Version: "0.1.5", HTMLURL: "https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v0.1.5"}}, versions)
}

func TestUpdateServiceUnavailableCacheNeverOffersUpdate(t *testing.T) {
	svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{latestErr: errors.New("catalog unavailable")}, "0.1.1", "release")
	svc.saveToCache(context.Background(), &UpdateInfo{LatestVersion: "0.1.2"})
	info, err := svc.CheckUpdate(context.Background(), true)
	require.NoError(t, err)
	require.True(t, info.Cached)
	require.False(t, info.HasUpdate)
	require.Contains(t, info.Warning, "catalog unavailable")
}

func TestUpdateServiceContainerCachesAvailabilityWithoutFailureWarning(t *testing.T) {
	t.Setenv("SUB2API_MANAGED_CONTAINER", "true")
	// A container-only release has no installable binary assets.
	release := &GitHubRelease{TagName: "v0.1.2", HTMLURL: "https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v0.1.2"}
	svc := NewUpdateService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{release: release}, "0.1.1", "release")
	for _, force := range []bool{true, false} {
		info, err := svc.CheckUpdate(context.Background(), force)
		require.NoError(t, err)
		require.True(t, info.HasUpdate)
		require.Empty(t, info.Warning)
		require.Equal(t, "container", info.UpdateMode)
		require.Equal(t, !force, info.Cached)
	}
}

func TestUpdateServiceInstallationLockPreservesPendingOwner(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	release, err := acquireInstallationUpdateLock(target)
	require.NoError(t, err)
	_, err = acquireInstallationUpdateLock(target)
	require.ErrorIs(t, err, ErrUpdateInstallationLocked)
	pending := filepath.Join(filepath.Dir(target), ".sub2api-update.lock", "pending")
	require.NoError(t, os.WriteFile(pending, []byte("host recovery evidence"), 0600))
	require.ErrorContains(t, release(), "operator recovery")
	retained, err := os.ReadFile(pending)
	require.NoError(t, err)
	require.Equal(t, "host recovery evidence", string(retained))
	_, err = acquireInstallationUpdateLock(target)
	require.ErrorIs(t, err, ErrUpdateInstallationLocked)
}

func TestUpdateServiceInstallationLockClosesItsOwnScope(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	release, err := acquireInstallationUpdateLock(target)
	require.NoError(t, err)
	require.NoError(t, release())
	nextRelease, err := acquireInstallationUpdateLock(target)
	require.NoError(t, err)
	require.NoError(t, release())
	_, err = acquireInstallationUpdateLock(target)
	require.ErrorIs(t, err, ErrUpdateInstallationLocked)
	require.NoError(t, nextRelease())
}

func TestUpdateServiceInstallRefusesHostLockBeforeChangingBinary(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	require.NoError(t, os.WriteFile(target, []byte("previous-installation"), 0755))
	lock := filepath.Join(filepath.Dir(target), ".sub2api-update.lock")
	require.NoError(t, os.Mkdir(lock, 0700))
	require.NoError(t, os.WriteFile(filepath.Join(lock, "pending"), []byte("host transaction"), 0600))
	svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	err := svc.installReleaseAssets(context.Background(), "0.1.2", updateTestAssets("0.1.2", []byte("fixture")), target)
	require.ErrorIs(t, err, ErrUpdateInstallationLocked)
	binary, err := os.ReadFile(target)
	require.NoError(t, err)
	require.Equal(t, "previous-installation", string(binary))
	pending, err := os.ReadFile(filepath.Join(lock, "pending"))
	require.NoError(t, err)
	require.Equal(t, "host transaction", string(pending))
}

func TestUpdateServiceInstallRefusesChangedDistributionAfterLock(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	require.NoError(t, os.WriteFile(target, []byte("previous-installation"), 0755))
	svc := newBinaryUpdateTestService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	record := filepath.Join(filepath.Dir(target), ".distribution")
	require.NoError(t, os.WriteFile(record, []byte("upstream\n"), 0600))
	err := svc.installReleaseAssets(context.Background(), "0.1.2", updateTestAssets("0.1.2", []byte("fixture")), target)
	require.ErrorIs(t, err, ErrUpdateSourceChanged)
	binary, err := os.ReadFile(target)
	require.NoError(t, err)
	require.Equal(t, "previous-installation", string(binary))
	selected, err := os.ReadFile(record)
	require.NoError(t, err)
	require.Equal(t, "upstream\n", string(selected))
	require.NoDirExists(t, filepath.Join(filepath.Dir(target), ".sub2api-update.lock"))
}

func TestUpdateServiceUnrecordedInstallationRequiresExplicitSource(t *testing.T) {
	target := filepath.Join(t.TempDir(), "sub2api")
	require.NoError(t, os.WriteFile(target, []byte("previous-installation"), 0755))
	t.Setenv("SUB2API_DISTRIBUTION", "")
	svc := NewUpdateService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	err := svc.installReleaseAssets(context.Background(), "0.1.2", updateTestAssets("0.1.2", []byte("fixture")), target)
	require.ErrorIs(t, err, ErrUpdateSourceRequired)
	require.NoDirExists(t, filepath.Join(filepath.Dir(target), ".sub2api-update.lock"))

	t.Setenv("SUB2API_DISTRIBUTION", "standalone")
	svc = NewUpdateService(&updateServiceCacheStub{}, &updateServiceGitHubClientStub{}, "0.1.1", "release")
	require.NoError(t, svc.validateInstallationDistribution(target))
}
