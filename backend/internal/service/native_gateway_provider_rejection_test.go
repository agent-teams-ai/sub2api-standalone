//go:build unit

package service

import (
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

// The rejection line must say what the provider refused without carrying any
// request value, prompt, credential or free provider text.
func TestGatewayNativeProviderRejectionLineNeverExportsContent(t *testing.T) {
	const prompt = "PRIVATE_PROMPT_SENTINEL"
	const secret = "sk-or-v1-0123456789abcdef0123456789abcdef"
	const nvidiaKey = "nvapi-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
	a := &Account{
		Platform:    PlatformOpenAI,
		Type:        AccountTypeAPIKey,
		Credentials: map[string]any{"api_key": secret},
		Extra:       map[string]any{GatewayProfileExtraKey: GatewayOpenRouterResponsesProfile},
	}
	request := []byte(`{"model":"meta-llama/llama-3.3-70b-instruct:free","input":[{"role":"user","content":"` + prompt + `"}],` +
		`"instructions":"` + prompt + `","stream":true,"tools":[{"type":"function","name":"` + prompt + `"},{"type":"function","name":"b"}],` +
		`"reasoning":{"effort":"high"},"text":{"format":{"type":"json_schema"}},"metadata":{"k":"` + secret + `"},"` + prompt + `_field":1,` +
		`"bad key \"x":1}`)
	ctx := WithGatewayNativeRequestReference(context.Background(), "_request:diag.1")

	decode := func(t *testing.T, line []byte) map[string]any {
		t.Helper()
		require.NotNil(t, line)
		require.Less(t, len(line), 4096, "the Gateway drops stderr records above 4096 bytes")
		for _, private := range []string{prompt, secret, nvidiaKey, "Authorization", "high", "json_schema"} {
			require.NotContains(t, string(line), private)
		}
		var event map[string]any
		require.NoError(t, json.Unmarshal(line, &event))
		return event
	}

	t.Run("public error identifiers and request shape", func(t *testing.T) {
		errorBody := []byte(`{"error":{"code":400,"type":"invalid_request_error","param":"tools[0].name","message":"Invalid value for tools: unsupported schema","metadata":{"provider_name":"DeepInfra","raw":"` + prompt + `"}}}`)
		event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "meta-llama/llama-3.3-70b-instruct:free", 400, request, errorBody, ""))
		require.Equal(t, gatewayNativeRejectionEvent, event["event"])
		require.Equal(t, "_request:diag.1", event["request_ref"])
		require.Equal(t, GatewayOpenRouterResponsesProfile, event["provider"])
		require.Equal(t, "meta-llama/llama-3.3-70b-instruct:free", event["upstream_model"])
		require.Equal(t, "responses", event["endpoint_kind"])
		require.EqualValues(t, 400, event["http_status"])
		require.Equal(t, "invalid_request_error", event["provider_error_type"])
		require.Equal(t, "400", event["provider_error_code"])
		require.Equal(t, "tools", event["provider_error_param"], "only the public first segment of a parameter path")
		require.Equal(t, "invalid value for tools: unsupported schema", event["provider_error_message"])
		require.Equal(t, "DeepInfra", event["provider_error_upstream_name"])
		require.Equal(t, []any{"input", "instructions", "metadata", "model", "other", "reasoning", "stream", "text", "tools"}, event["request_fields"])
		require.Equal(t, true, event["tools_present"])
		require.EqualValues(t, 2, event["tools_count"])
		require.Equal(t, true, event["stream"])
		require.EqualValues(t, len(request), event["request_bytes"])
		require.Equal(t, true, event["reasoning_present"])
		require.Equal(t, true, event["response_format_present"])
	})

	t.Run("unsafe provider text is dropped or redacted", func(t *testing.T) {
		for _, errorBody := range []string{
			`{"error":{"message":"Prompt was: {\"content\":\"` + prompt + `\"}","code":"` + secret + `","type":"` + prompt + ` with spaces"}}`,
			`{"error":{"message":"invalid key ` + nvidiaKey + `","param":"` + strings.Repeat("a", 121) + `"}}`,
			`{"error":{"message":"rejected \"` + prompt + `\" because it is unsafe?"}}`,
			`{"error":{"message":"line one\n` + prompt + `"}}`,
			`{"detail":"Bearer ` + secret + `"}`,
			"<html>" + prompt + "</html>",
		} {
			line := gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointChatCompletions, "model", 422, request, []byte(errorBody), "")
			event := decode(t, line)
			require.NotContains(t, event, "provider_error_message")
			for _, field := range []string{"provider_error_type", "provider_error_code", "provider_error_param"} {
				if value, ok := event[field]; ok {
					require.Equal(t, "redacted", value)
				}
			}
		}
	})

	t.Run("nvidia cloud function deployment state stays readable", func(t *testing.T) {
		errorBody := []byte(`{"status":400,"title":"Bad Request","detail":"Function id '87ea0ddc-cff1-4bca-bf8b-3bd98a35ddd0': DEGRADED function cannot be invoked"}`)
		event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request, errorBody, ""))
		require.Equal(t, "function id '*': degraded function cannot be invoked", event["provider_error_message"])
		require.NotContains(t, event["provider_error_message"], "87ea0ddc")
	})

	t.Run("echoed values inside a plain sentence are masked", func(t *testing.T) {
		errorBody := []byte(`{"error":{"message":"Unsupported parameter: 'prompt_cache_retention'. ` + prompt + ` MiMo model x9z rejected"}}`)
		event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request, errorBody, ""))
		require.Equal(t, "unsupported parameter: 'prompt_cache_retention'. * * model * *", event["provider_error_message"])
		// Ordinary lowercase private words and numbers are masked, never exported.
		event = decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request,
			[]byte(`{"error":{"message":"please review my secret payroll file 4711 because the model is invalid"}}`), ""))
		require.Equal(t, "* * * * * * * * the model is invalid", event["provider_error_message"])
		for _, private := range []string{"please", "review", "secret", "payroll", "file", "4711", "because"} {
			require.NotContains(t, event["provider_error_message"], private)
		}
		event = decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request, []byte(`{"error":{"message":"`+prompt+`"}}`), ""))
		require.NotContains(t, event, "provider_error_message", "a message with no provider wording is dropped")
	})

	t.Run("caller-chosen nested names never escape through message or param", func(t *testing.T) {
		const nested = "metadata.patient_ssn_123_45_6789"
		for _, errorBody := range []string{
			`{"error":{"message":"invalid parameter ` + nested + ` is not allowed","param":"` + nested + `"}}`,
			`{"error":{"message":"unknown field input[0].private_note","param":"input[0].private_note"}}`,
		} {
			event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request, []byte(errorBody), ""))
			for _, private := range []string{"patient", "ssn", "6789", "private_note", "[0]"} {
				require.NotContains(t, event["provider_error_message"], private)
				require.NotContains(t, event["provider_error_param"], private)
			}
		}
		event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request,
			[]byte(`{"error":{"message":"invalid parameter `+nested+` is not allowed","param":"`+nested+`"}}`), ""))
		require.Equal(t, "metadata", event["provider_error_param"])
		require.Equal(t, "invalid parameter metadata is not allowed", event["provider_error_message"])
		event = decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request,
			[]byte(`{"error":{"param":"patient_ssn","type":"`+prompt+`","code":"Mixed_Case"}}`), ""))
		require.Equal(t, "redacted", event["provider_error_param"], "unknown top-level names are not exported")
		require.Equal(t, "redacted", event["provider_error_type"])
		require.Equal(t, "redacted", event["provider_error_code"])
	})

	t.Run("long safe message is cut and non-errors emit nothing", func(t *testing.T) {
		message := strings.Repeat("too many tools in request. ", 20)
		event := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointChatCompletions, "model", 503, request, []byte(`{"error":{"message":"`+message+`"}}`), ""))
		require.LessOrEqual(t, len(event["provider_error_message"].(string)), gatewayNativeRejectionMessageLimit)
		require.Nil(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 302, request, nil, ""))
		gzipped := decode(t, gatewayNativeProviderRejectionLine(ctx, a, gatewayNativeEndpointResponses, "model", 400, request, []byte(`{"error":{"code":"x"}}`), "gzip"))
		require.NotContains(t, gzipped, "provider_error_code")
	})
}

// A stalled provider error body must not hold the dispatch: the diagnostic
// read is interrupted at the idle bound and keeps only the bytes already read.
func TestGatewayNativeReadRejectionBodyIsTimeBounded(t *testing.T) {
	reader, writer := io.Pipe()
	go func() { _, _ = writer.Write([]byte(`{"error":`)) }()
	ctx := WithGatewayNativeProviderReadIdle(context.Background(), 50*time.Millisecond)
	start := time.Now()
	prefix, body := gatewayNativeReadRejectionBody(ctx, reader, func() { _ = reader.CloseWithError(io.ErrClosedPipe) })
	require.Less(t, time.Since(start), 2*time.Second)
	require.Equal(t, `{"error":`, string(prefix))
	require.NoError(t, body.Close())
}
