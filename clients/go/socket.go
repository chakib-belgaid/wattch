package wattch

import (
	"os"
	"path/filepath"
)

// RunWattchSocket is the highest-priority wattch-powerd socket path: the
// root-owned runtime directory used by the systemd unit.
const RunWattchSocket = "/run/wattch/wattch-powerd.sock"

// DefaultSocketCandidates returns the wattch-powerd socket paths probed
// when no explicit path is given, in priority order:
//
//  1. /run/wattch/wattch-powerd.sock (root-owned runtime directory)
//  2. $XDG_RUNTIME_DIR/wattch/wattch-powerd.sock (user-private runtime
//     directory), when XDG_RUNTIME_DIR is set and non-empty
//
// Fine-grained energy counters are a documented side channel, so the
// daemon socket is the security boundary. Predictable paths in
// attacker-writable /tmp are never probed: an existence check cannot
// authenticate a Unix socket there. Pass such a path explicitly instead.
func DefaultSocketCandidates() []string {
	candidates := []string{RunWattchSocket}
	if runtimeDir := os.Getenv("XDG_RUNTIME_DIR"); runtimeDir != "" {
		candidates = append(candidates, filepath.Join(runtimeDir, "wattch", "wattch-powerd.sock"))
	}
	return candidates
}

// DefaultSocketPath returns the first existing candidate of
// [DefaultSocketCandidates], or the highest-priority one when none exists.
// Connecting to a missing path fails with a [*ConnectionError] naming it.
func DefaultSocketPath() string {
	return firstExisting(DefaultSocketCandidates(), pathExists)
}

func firstExisting(candidates []string, exists func(string) bool) string {
	for _, candidate := range candidates {
		if exists(candidate) {
			return candidate
		}
	}
	return candidates[0]
}

func pathExists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}
