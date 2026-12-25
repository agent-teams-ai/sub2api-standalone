package service

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"regexp"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/tidwall/gjson"
)

// Provider rejection diagnostics answer "what did the provider refuse" without
// exporting request or provider content. Only fixed facts, field NAMES and
// short provider identifiers that pass a strict whitelist reach stderr.
// Values, prompts, headers, credentials and free provider text never do.
const (
	gatewayNativeRejectionEvent        = "gateway_native_provider_rejection"
	gatewayNativeRejectionBodyLimit    = 8193
	gatewayNativeRejectionTokenLimit   = 120
	gatewayNativeRejectionMessageLimit = 160
	gatewayNativeRejectionRedacted     = "redacted"
	// The diagnostic read never waits longer than this, nor longer than the
	// configured provider idle bound.
	gatewayNativeRejectionReadTimeout = 5 * time.Second

	gatewayNativeEndpointResponses       = "responses"
	gatewayNativeEndpointChatCompletions = "chat_completions"
)

var (
	gatewayNativeRejectionToken = regexp.MustCompile(`^[A-Za-z0-9_.:/-]+$`)
	// Provider error type/code are protocol identifiers: lowercase only, so
	// mixed-case echoed values and sentinels cannot pass.
	gatewayNativeRejectionErrorToken = regexp.MustCompile(`^[a-z0-9_.:/-]+$`)
	// Plain sentences only: no quotes, braces, angle brackets, backslashes or
	// control characters, so JSON fragments and markup cannot pass.
	gatewayNativeRejectionMessage = regexp.MustCompile(`^[A-Za-z0-9 _.,:;/()'=\[\]-]+$`)
	// A long uninterrupted alphanumeric run looks like a key, token or opaque id.
	gatewayNativeRejectionOpaqueRun = regexp.MustCompile(`[A-Za-z0-9]{20,}`)
	// Well-known credential prefixes at a word start.
	gatewayNativeRejectionCredential = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])(?:sk-|nvapi-|bearer)`)
)

// Request field names are exported only from the public OpenAI Responses and
// Chat Completions top-level parameter sets; any other name becomes "other".
var gatewayNativeRejectionKnownFields = func() map[string]bool {
	known := make(map[string]bool)
	for _, name := range []string{
		"model", "input", "instructions", "messages", "stream", "stream_options", "tools", "tool_choice",
		"parallel_tool_calls", "reasoning", "reasoning_effort", "text", "response_format", "include", "store",
		"previous_response_id", "conversation", "prompt", "prompt_cache_key", "prompt_cache_retention",
		"service_tier", "max_output_tokens", "max_tokens", "max_completion_tokens", "max_tool_calls",
		"temperature", "top_p", "top_k", "top_logprobs", "logprobs", "logit_bias", "frequency_penalty",
		"presence_penalty", "repetition_penalty", "min_p", "seed", "stop", "n", "user", "metadata",
		"safety_identifier", "truncation", "background", "context_management", "modalities", "audio",
		"prediction", "web_search_options", "functions", "function_call", "chat_template_kwargs",
		"thinking", "enable_thinking", "provider", "models", "route", "transforms", "plugins", "usage",
		"verbosity",
	} {
		known[name] = true
	}
	return known
}()

type gatewayNativeProviderRejection struct {
	Event                     string   `json:"event"`
	RequestRef                string   `json:"request_ref,omitempty"`
	Provider                  string   `json:"provider"`
	Platform                  string   `json:"platform,omitempty"`
	UpstreamModel             string   `json:"upstream_model,omitempty"`
	EndpointKind              string   `json:"endpoint_kind"`
	HTTPStatus                int      `json:"http_status"`
	ProviderErrorType         string   `json:"provider_error_type,omitempty"`
	ProviderErrorCode         string   `json:"provider_error_code,omitempty"`
	ProviderErrorParam        string   `json:"provider_error_param,omitempty"`
	ProviderErrorMessage      string   `json:"provider_error_message,omitempty"`
	ProviderErrorUpstreamName string   `json:"provider_error_upstream_name,omitempty"`
	RequestFields             []string `json:"request_fields"`
	ToolsPresent              bool     `json:"tools_present"`
	ToolsCount                int      `json:"tools_count"`
	Stream                    bool     `json:"stream"`
	RequestBytes              int      `json:"request_bytes"`
	ReasoningPresent          bool     `json:"reasoning_present"`
	ResponseFormatPresent     bool     `json:"response_format_present"`
}

// gatewayNativeSafeToken keeps a short identifier such as an error code or
// model id. Anything else becomes the fixed redaction marker.
func gatewayNativeSafeToken(value string) string {
	value = strings.TrimSpace(value)
	if value == "" {
		return ""
	}
	if len(value) > gatewayNativeRejectionTokenLimit || !gatewayNativeRejectionToken.MatchString(value) || gatewayNativeLooksSecret(value) {
		return gatewayNativeRejectionRedacted
	}
	return value
}

// gatewayNativeSafeMessage never exports free provider text. The WHOLE message
// must pass the plain-sentence charset; then each word is kept only if it is a
// fixed protocol term or a public request parameter path, and every other word
// (including numbers) is masked as "*". A message with no kept term is dropped.
func gatewayNativeSafeMessage(value string) string {
	value = strings.TrimSpace(value)
	if len(value) > gatewayNativeRejectionBodyLimit || !gatewayNativeRejectionMessage.MatchString(value) || gatewayNativeLooksSecret(value) {
		return ""
	}
	words := strings.Fields(value)
	kept := 0
	for i, word := range words {
		core := strings.Trim(word, ".,:;()'=")
		if core == "" {
			continue
		}
		start := strings.Index(word, core)
		replacement := "*"
		if lower := strings.ToLower(core); gatewayNativeRejectionTerms[lower] {
			replacement = lower
		} else if field := gatewayNativeRejectionPublicField(core); field != "" {
			replacement = field // only the public first segment, never nested names.
		}
		if replacement != "*" {
			kept++
		}
		words[i] = word[:start] + replacement + word[start+len(core):]
	}
	if kept == 0 {
		return ""
	}
	value = strings.Join(words, " ")
	if len(value) > gatewayNativeRejectionMessageLimit { // ASCII only after the whitelist.
		value = strings.TrimSpace(value[:gatewayNativeRejectionMessageLimit])
	}
	return value
}

// Fixed protocol vocabulary that may appear in a masked provider message.
var gatewayNativeRejectionTerms = func() map[string]bool {
	terms := make(map[string]bool)
	for _, term := range []string{
		"invalid", "unsupported", "unknown", "missing", "required", "require", "requires", "parameter", "parameters",
		"param", "argument", "field", "fields", "property", "value", "type", "format", "schema", "json", "json_schema",
		"json_object", "not", "allowed", "not_allowed", "supported", "support", "permitted", "expected", "must", "be",
		"is", "are", "was", "only", "a", "an", "the", "for", "in", "of", "or", "and", "with", "to", "no", "too",
		"long", "too_long", "large", "many", "exceeds", "exceeded", "maximum", "minimum", "limit", "length", "context",
		"token", "tokens", "rate", "rate_limit", "quota", "insufficient", "credits", "billing", "model", "models",
		"provider", "providers", "endpoint", "mode", "tool", "tools", "function", "functions", "tool_choice", "stream",
		"streaming", "reasoning", "response_format", "structured", "output", "input", "message", "messages", "role",
		"content", "request", "error", "bad", "server", "internal", "unavailable", "overloaded", "timeout", "busy",
		"available", "found", "exist", "does", "unauthorized", "forbidden", "authentication", "key", "access",
		"denied", "disabled", "enabled", "deprecated", "empty", "duplicate", "malformed", "unrecognized",
		// NVIDIA Cloud Functions deployment states, e.g. "Function id '<uuid>':
		// DEGRADED function cannot be invoked". Here "function" is the hosted
		// model deployment, not a request tool.
		"id", "version", "degraded", "active", "inactive", "cannot", "invoked",
	} {
		terms[term] = true
	}
	return terms
}()

// gatewayNativeRejectionPublicField returns the first segment of a parameter
// path when it is a public top-level request field; caller-chosen nested names
// and indexes are never returned.
func gatewayNativeRejectionPublicField(path string) string {
	if !gatewayNativeErrorParameterPath.MatchString(path) {
		return ""
	}
	field := strings.FieldsFunc(path, func(c rune) bool { return c == '.' || c == '[' })[0]
	if !gatewayNativeRejectionKnownFields[field] {
		return ""
	}
	return field
}

// gatewayNativeSafeErrorToken keeps a lowercase provider error identifier.
func gatewayNativeSafeErrorToken(value string) string {
	value = strings.TrimSpace(value)
	if value == "" {
		return ""
	}
	if len(value) > gatewayNativeRejectionTokenLimit || !gatewayNativeRejectionErrorToken.MatchString(value) || gatewayNativeLooksSecret(value) {
		return gatewayNativeRejectionRedacted
	}
	return value
}

func gatewayNativeLooksSecret(value string) bool {
	return gatewayNativeRejectionOpaqueRun.MatchString(value) || gatewayNativeRejectionCredential.MatchString(value)
}

// gatewayNativeProviderErrorFacts reads only the documented protocol paths of
// a provider error envelope: error.{type,code,param,message} (root, nested in
// a failed response, or flat) and OpenRouter's error.metadata.provider_name.
func gatewayNativeProviderErrorFacts(event *gatewayNativeProviderRejection, body []byte, encoding string) {
	if encoding = strings.TrimSpace(encoding); encoding != "" && !strings.EqualFold(encoding, "identity") {
		return
	}
	if len(body) >= gatewayNativeRejectionBodyLimit || !utf8.Valid(body) {
		return
	}
	if !json.Valid(body) {
		payload, _, ok := gatewayNativeHTTPErrorSSE(body)
		if !ok {
			return
		}
		body = payload
	}
	root := gjson.ParseBytes(body)
	if !root.IsObject() {
		return
	}
	selected := root.Get("error")
	if !selected.IsObject() {
		selected = root.Get("response.error")
	}
	if !selected.IsObject() {
		selected = root
	}
	text := func(field gjson.Result) string {
		switch field.Type {
		case gjson.String:
			return field.Str
		case gjson.Number:
			return field.Raw
		}
		return ""
	}
	event.ProviderErrorType = gatewayNativeSafeErrorToken(text(selected.Get("type")))
	event.ProviderErrorCode = gatewayNativeSafeErrorToken(text(selected.Get("code")))
	if param := strings.TrimSpace(text(selected.Get("param"))); param != "" {
		event.ProviderErrorParam = gatewayNativeRejectionPublicField(param)
		if event.ProviderErrorParam == "" {
			event.ProviderErrorParam = gatewayNativeRejectionRedacted
		}
	}
	message := selected.Get("message")
	if message.Type != gjson.String {
		message = root.Get("detail") // NVIDIA/FastAPI style flat detail string.
	}
	if message.Type == gjson.String {
		event.ProviderErrorMessage = gatewayNativeSafeMessage(message.Str)
	}
	if name := selected.Get("metadata.provider_name"); name.Type == gjson.String {
		event.ProviderErrorUpstreamName = gatewayNativeSafeToken(name.Str)
	}
}

// gatewayNativeRequestFacts reports top-level field names and fixed booleans
// and counts for the request actually sent upstream. It never reads values.
func gatewayNativeRequestFacts(event *gatewayNativeProviderRejection, body []byte) {
	event.RequestBytes = len(body)
	event.RequestFields = []string{}
	root := gjson.ParseBytes(body)
	if !json.Valid(body) || !root.IsObject() {
		return
	}
	seen := make(map[string]bool)
	root.ForEach(func(key, _ gjson.Result) bool {
		name := key.Str
		if !gatewayNativeRejectionKnownFields[name] {
			name = "other" // caller-chosen names are never exported.
		}
		seen[name] = true
		return true
	})
	for name := range seen {
		event.RequestFields = append(event.RequestFields, name)
	}
	sort.Strings(event.RequestFields)
	present := func(path string) bool {
		value := root.Get(path)
		return value.Exists() && value.Type != gjson.Null
	}
	if tools := root.Get("tools"); tools.IsArray() {
		event.ToolsCount = len(tools.Array())
	}
	event.ToolsPresent = event.ToolsCount > 0
	event.Stream = root.Get("stream").Type == gjson.True
	event.ReasoningPresent = present("reasoning") || present("reasoning_effort")
	event.ResponseFormatPresent = present("response_format") || present("text.format")
}

// gatewayNativeReadRejectionBody captures a bounded prefix of a failing
// response and returns a body that replays it, so existing classifiers see the
// same bytes and the physical body still closes exactly once. The read is
// time-bounded: on expiry abort interrupts the blocked read (by cancelling the
// upstream request or closing the body) and only the bytes read so far are used.
func gatewayNativeReadRejectionBody(ctx context.Context, body io.ReadCloser, abort func()) ([]byte, io.ReadCloser) {
	if body == nil {
		return nil, body
	}
	timeout := gatewayNativeRejectionReadTimeout
	if idle, _ := ctx.Value(gatewayNativeProviderReadIdleKey{}).(time.Duration); idle > 0 && idle < timeout {
		timeout = idle
	}
	timer := time.AfterFunc(timeout, abort)
	prefix, _ := io.ReadAll(io.LimitReader(body, gatewayNativeRejectionBodyLimit))
	timer.Stop()
	return prefix, struct {
		io.Reader
		io.Closer
	}{io.MultiReader(bytes.NewReader(prefix), body), body}
}

// emitGatewayNativeProviderRejection writes one bounded line for a provider
// 4xx/5xx. It is diagnostic only and never alters dispatch or settlement.
func emitGatewayNativeProviderRejection(ctx context.Context, a *Account, endpointKind, upstreamModel string, status int, requestBody, errorBody []byte, encoding string) {
	if line := gatewayNativeProviderRejectionLine(ctx, a, endpointKind, upstreamModel, status, requestBody, errorBody, encoding); line != nil {
		_, _ = fmt.Fprintln(os.Stderr, string(line))
	}
}

func gatewayNativeProviderRejectionLine(ctx context.Context, a *Account, endpointKind, upstreamModel string, status int, requestBody, errorBody []byte, encoding string) []byte {
	if status < 400 || status > 599 || a == nil {
		return nil
	}
	event := gatewayNativeProviderRejection{
		Event:         gatewayNativeRejectionEvent,
		RequestRef:    gatewayNativeRequestReference(ctx),
		Provider:      gatewayNativeSafeToken(fmt.Sprint(a.Extra[GatewayProfileExtraKey])),
		Platform:      gatewayNativeSafeToken(a.Platform),
		UpstreamModel: gatewayNativeSafeToken(upstreamModel),
		EndpointKind:  endpointKind,
		HTTPStatus:    status,
	}
	if event.Provider == "" || a.Extra[GatewayProfileExtraKey] == nil {
		event.Provider = "unknown"
	}
	gatewayNativeRequestFacts(&event, requestBody)
	gatewayNativeProviderErrorFacts(&event, errorBody, encoding)
	line, err := json.Marshal(event)
	if err != nil {
		return nil
	}
	return line
}
