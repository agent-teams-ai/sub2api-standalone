package service

import (
	"context"
	"regexp"
)

type gatewayNativeRequestReferenceKey struct{}

var gatewayNativeRequestReferencePattern = regexp.MustCompile("^[a-zA-Z0-9_.:-]{1,128}$")

// WithGatewayNativeRequestReference binds the validated private ingress reference
// for diagnostics only. Never populate it from provider headers, bodies or errors.
func WithGatewayNativeRequestReference(ctx context.Context, ref string) context.Context {
	if !gatewayNativeRequestReferencePattern.MatchString(ref) {
		ref = ""
	}
	return context.WithValue(ctx, gatewayNativeRequestReferenceKey{}, ref)
}

func gatewayNativeRequestReference(ctx context.Context) string {
	ref, _ := ctx.Value(gatewayNativeRequestReferenceKey{}).(string)
	return ref
}
