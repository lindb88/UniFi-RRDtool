//go:build linux

package agent

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// checkUpdates simulates a full upgrade with apt-get. Simulation needs no
// root and changes nothing; locking and cache files are switched off so it
// also works for the unprivileged agent user and under systemd's read-only
// file system. It only sees what the local package lists know, so their age
// is reported too.
func checkUpdates() (*Updates, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/apt-get", "-s",
		"-o", "Debug::NoLocking=1",
		"-o", "Dir::Cache::pkgcache=",
		"-o", "Dir::Cache::srcpkgcache=",
		"dist-upgrade")
	cmd.Env = append(os.Environ(), "LC_ALL=C", "DEBIAN_FRONTEND=noninteractive")
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		if msg := lastErrLine(stderr.String()); msg != "" {
			return nil, fmt.Errorf("apt-get: %s", msg)
		}
		return nil, fmt.Errorf("apt-get: %w", err)
	}

	u := &Updates{Kind: "apt", Items: []string{}}
	security := 0
	for _, line := range strings.Split(string(out), "\n") {
		// "Inst libc6 [2.41-12] (2.41-12+deb13u1 Debian-Security:13/stable-security [amd64])"
		if !strings.HasPrefix(line, "Inst ") {
			continue
		}
		f := strings.Fields(line)
		if len(f) < 2 {
			continue
		}
		u.Available++
		if strings.Contains(line, "-security") {
			security++
		}
		if len(u.Items) < maxUpdateItems {
			u.Items = append(u.Items, f[1])
		}
	}
	u.Security = &security

	if t, ok := aptListsTime(); ok {
		s := t.UTC().Format(time.RFC3339)
		u.ListsUpdated = &s
	}
	return u, nil
}

// aptListsTime returns when the package lists were last downloaded: the
// newest Release or InRelease file apt keeps.
func aptListsTime() (time.Time, bool) {
	files, _ := filepath.Glob("/var/lib/apt/lists/*Release")
	var newest time.Time
	for _, f := range files {
		if fi, err := os.Stat(f); err == nil && fi.ModTime().After(newest) {
			newest = fi.ModTime()
		}
	}
	return newest, !newest.IsZero()
}

func lastErrLine(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		if l := strings.TrimSpace(lines[i]); l != "" {
			return l
		}
	}
	return ""
}
