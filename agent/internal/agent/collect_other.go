//go:build !linux && !openbsd

package agent

import (
	"errors"
	"runtime"
)

// Placeholder for operating systems without a collector yet (FreeBSD comes
// in Phase 6). Add the OS to the build tag above when its file exists.

var errUnsupported = errors.New("the agent does not support " + runtime.GOOS + " yet")

func collectOS(r *Report, cfg Config) {
	r.addErr("collect", errUnsupported)
}

func serviceState(unit string) (string, error) {
	return "unknown", errUnsupported
}

func checkUpdates() (*Updates, error) {
	return nil, errUnsupported
}
