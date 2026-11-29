//go:build unit

package gatewaytransport

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Wei-Shaw/sub2api/internal/config"
	"github.com/Wei-Shaw/sub2api/internal/service"
	"github.com/stretchr/testify/require"
)

const requestDiagnosticPrivate = "PRIVATE_REQUEST_DIAGNOSTIC"

// Real private HTTP, admission and TLS provider requests overlap. Capture only
// the child's stderr so other tests cannot race a process-global descriptor swap.
func TestGatewayNativeRequestDiagnosticHTTP(t *testing.T) {
	if os.Getenv("RR_NATIVE_REQUEST_DIAGNOSTIC_CHILD") == "1" {
		gatewayNativeRequestDiagnosticHTTP(t)
		gatewayNativeNVIDIARequestDiagnosticHTTP(t)
		return
	}
	child := exec.Command(os.Args[0], "-test.run=^TestGatewayNativeRequestDiagnosticHTTP$", "-test.timeout=30s")
	child.Env = append(os.Environ(), "RR_NATIVE_REQUEST_DIAGNOSTIC_CHILD=1")
	var output, diagnostics bytes.Buffer
	child.Stdout, child.Stderr = &output, &diagnostics
	require.NoError(t, child.Run(), "child stdout: %s; stderr: %s", output.String(), diagnostics.String())
	var lines [][]byte
	for _, line := range bytes.Split(bytes.TrimSpace(diagnostics.Bytes()), []byte("\n")) {
		var event struct {
			Event string `json:"event"`
		}
		if json.Unmarshal(line, &event) == nil && event.Event == "gateway_native_response_failure" {
			lines = append(lines, line)
		}
	}
	require.Len(t, lines, 3, "each admitted request emits one diagnostic")
	expected := []string{
		`{"event":"gateway_native_response_failure","phase":"http_status","request_ref":"_request:502.2","http_status":502}`,
		`{"rate_limit":{"headers":{"Retry-After":"7"}},"event":"gateway_native_response_failure","phase":"http_status","request_ref":"request-429","http_status":429}`,
		`{"event":"gateway_native_response_failure","phase":"http_status","request_ref":"nvidia-request-429","http_status":429}`,
	}
	for i, line := range lines {
		require.JSONEq(t, expected[i], string(line))
		t.Logf("native diagnostic: %s", line)
	}
	for _, private := range []string{requestDiagnosticPrivate, ownerAccount, ownerGeneration, "Authorization", "127.0.0.1"} {
		require.NotContains(t, diagnostics.String(), private)
	}
}

func gatewayNativeRequestDiagnosticHTTP(t *testing.T) {
	fixtureProviderKey = requestDiagnosticPrivate + "_KEY"
	firstHeaders := make(chan struct{})
	releaseFirst := make(chan struct{})
	var release sync.Once
	unblock := func() { release.Do(func() { close(releaseFirst) }) }
	defer unblock()
	var entries atomic.Int32
	h, server, admits, proofs := ownerIngressFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := entries.Add(1)
		if r.Header.Get("Authorization") != "Bearer "+fixtureProviderKey || r.Header.Get("X-Gateway-Request-Ref") != "" {
			t.Error("provider authority changed or private correlation escaped upstream")
		}
		var payload map[string]any
		if json.NewDecoder(r.Body).Decode(&payload) != nil || payload["input"] != requestDiagnosticPrivate {
			t.Error("native request payload changed")
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("X-Gateway-Request-Ref", requestDiagnosticPrivate+"_HEADER")
		switch n {
		case 1:
			w.Header().Set("Retry-After", "7")
			w.WriteHeader(http.StatusTooManyRequests)
			if err := http.NewResponseController(w).Flush(); err != nil {
				t.Error(err)
				return
			}
			close(firstHeaders)
			// Native releases its credential lock at headers. Hold the 429 body
			// until the overlapping 502 has returned and emitted its own reference.
			select {
			case <-releaseFirst:
			case <-r.Context().Done():
				return
			}
		case 2:
			w.WriteHeader(http.StatusBadGateway)
		default:
			t.Error("provider request was retried")
			w.WriteHeader(http.StatusInternalServerError)
		}
		_, _ = io.WriteString(w, `{"error":{"message":"`+requestDiagnosticPrivate+`"}}`)
	}))
	client := server.Client()
	client.Timeout = 10 * time.Second
	first := ownerRequest()
	first.RequestRef = "request-429"
	first.Descriptor.BaseURL = h.cfg.Profile.BaseURL
	first.Admission.Limits.Concurrency = 2
	first.Payload = json.RawMessage(`{"model":"fixture-model","input":"` + requestDiagnosticPrivate + `","store":false,"stream":true,"service_tier":"default"}`)
	firstDone := make(chan ownerHTTPResult, 1)
	go func() { firstDone <- ownerPOST(client, server.URL, "", fixtureExecutionToken, first) }()
	select {
	case <-firstHeaders:
	case <-time.After(5 * time.Second):
		t.Fatal("first provider request did not return headers")
	}
	second := first
	second.RequestRef = "_request:502.2"
	result := ownerPOST(client, server.URL, "", fixtureExecutionToken, second)
	require.NoError(t, result.err)
	require.Equal(t, http.StatusOK, result.code)
	require.Empty(t, result.body, "provider error bodies must not reach the private caller")
	unblock()
	select {
	case result = <-firstDone:
		require.NoError(t, result.err)
		require.Equal(t, http.StatusOK, result.code)
		require.Empty(t, result.body)
	case <-time.After(5 * time.Second):
		t.Fatal("first provider request did not finish")
	}
	for i := 0; i < 2; i++ {
		select {
		case proof := <-proofs:
			read := ownerPOST(client, server.URL, "/read-owner", fixtureExecutionToken, ownerClosureRequest{Proof: proof})
			require.NoError(t, read.err)
			require.Equal(t, http.StatusAccepted, read.code)
			require.Equal(t, proof.RequestRef, read.receipt.RequestRef)
			require.Equal(t, "effect_unknown", read.receipt.Effect)
			require.True(t, read.receipt.Lifetime.Entered)
			require.True(t, read.receipt.Lifetime.ForwardingReturned)
			require.True(t, read.receipt.Lifetime.BodyClosed)
			require.False(t, read.receipt.Lifetime.Completed)
			require.False(t, read.receipt.Acknowledged)
		case <-time.After(time.Second):
			t.Fatal("missing admitted request proof")
		}
	}
	invalid := first
	invalid.RequestRef = strings.Repeat("x", 129)
	result = ownerPOST(client, server.URL, "", fixtureExecutionToken, invalid)
	require.NoError(t, result.err)
	require.Equal(t, http.StatusBadRequest, result.code)
	require.EqualValues(t, 2, entries.Load())
	require.EqualValues(t, 2, admits.Load())
}

// The NVIDIA profile keeps its real fixed origin and Chat bridge. Only the
// fixture's DialContext maps that approved host to a controlled local TLS peer.
func gatewayNativeNVIDIARequestDiagnosticHTTP(t *testing.T) {
	var entries atomic.Int32
	provider := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		entries.Add(1)
		if r.Host != "integrate.api.nvidia.com" || r.URL.Path != "/v1/chat/completions" ||
			r.Header.Get("Authorization") != "Bearer "+fixtureProviderKey || r.Header.Get("X-Gateway-Request-Ref") != "" {
			t.Error("NVIDIA private request authority or endpoint changed")
		}
		body, err := io.ReadAll(r.Body)
		if err != nil || !bytes.Contains(body, []byte(requestDiagnosticPrivate)) {
			t.Error("NVIDIA bridge lost the request input")
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("X-Gateway-Request-Ref", requestDiagnosticPrivate+"_HEADER")
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = io.WriteString(w, `{"error":{"message":"`+requestDiagnosticPrivate+`"}}`)
	}))
	defer provider.Close()
	local := provider.Client().Transport.(*http.Transport).Clone()
	local.Proxy = nil
	local.TLSClientConfig.ServerName = "example.com"
	local.DialContext = func(ctx context.Context, network, address string) (net.Conn, error) {
		if address != "integrate.api.nvidia.com:443" {
			return nil, errDenied
		}
		return (&net.Dialer{}).DialContext(ctx, network, provider.Listener.Addr().String())
	}
	defer local.CloseIdleConnections()
	h, server, admits, proofs := ownerIngressFixture(t, http.NotFoundHandler(), func(cfg *Config, repo *ownerFixtureRepo) {
		// The primary MiMo mount remains required; NVIDIA is its independent tuple.
		nvidia := cfg.Profile
		nvidia.Profile = service.GatewayNVIDIABuildChatProfile
		nvidia.BaseURL = service.GatewayNVIDIABuildBaseURL
		nvidia.Model = service.GatewayNVIDIABuildAnchorModel
		cfg.NVIDIA = &nvidia
		repo.row.Credentials["base_url"] = nvidia.BaseURL
		repo.row.Extra[service.GatewayProfileExtraKey] = nvidia.Profile
		repo.row.Extra[service.GatewayModelExtraKey] = nvidia.Model
		repo.row.Extra["openai_responses_mode"] = "force_chat_completions"
		repo.row.Extra["openai_passthrough"] = false
		upstream, err := service.NewGatewayNativeLifetimeUpstream(&ownerFixtureHTTP{client: &http.Client{Transport: local}})
		require.NoError(t, err)
		cfg.Gateway = service.NewOpenAIGatewayService(repo, nil, nil, nil, nil, nil, nil,
			&config.Config{Security: config.SecurityConfig{URLAllowlist: config.URLAllowlistConfig{Enabled: false}}},
			nil, nil, nil, nil, nil, upstream, nil, nil, nil, nil, nil, nil, nil, nil)
	})
	profile, configured := h.NVIDIAProfile()
	require.True(t, configured)
	input := ownerRequest()
	input.RequestRef = "nvidia-request-429"
	input.Admission.ProfileID = profile.Profile
	input.Descriptor.Profile, input.Descriptor.BaseURL, input.Descriptor.Model = profile.Profile, profile.BaseURL, profile.Model
	input.Payload = json.RawMessage(`{"model":"` + profile.Model + `","input":"` + requestDiagnosticPrivate + `","store":false,"stream":true,"service_tier":"default"}`)
	result := ownerPOST(server.Client(), server.URL, "", fixtureExecutionToken, input)
	require.NoError(t, result.err)
	require.Equal(t, http.StatusBadGateway, result.code)
	require.JSONEq(t, `{"error":{"type":"native_effect_unknown","message":"native upstream request failed"}}`, string(result.body))
	select {
	case proof := <-proofs:
		read := ownerPOST(server.Client(), server.URL, "/read-owner", fixtureExecutionToken, ownerClosureRequest{Proof: proof})
		require.NoError(t, read.err)
		require.Equal(t, http.StatusAccepted, read.code)
		require.Equal(t, input.RequestRef, read.receipt.RequestRef)
		require.Equal(t, "effect_unknown", read.receipt.Effect)
		require.True(t, read.receipt.Lifetime.Entered)
		require.True(t, read.receipt.Lifetime.ForwardingReturned)
		require.True(t, read.receipt.Lifetime.BodyClosed)
		require.False(t, read.receipt.Lifetime.Completed)
		require.False(t, read.receipt.Acknowledged)
	case <-time.After(time.Second):
		t.Fatal("missing NVIDIA admission proof")
	}
	require.EqualValues(t, 1, entries.Load())
	require.EqualValues(t, 1, admits.Load())
}
