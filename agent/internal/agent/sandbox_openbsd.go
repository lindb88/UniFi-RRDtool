//go:build openbsd

package agent

import (
	"fmt"

	"golang.org/x/sys/unix"
)

// Sandbox limits the agent with unveil(2) and pledge(2). Afterwards it can
// read only its config file and httpd's logs (to count requests per domain;
// "weblog" lines must point there), run only the base-system tools it uses,
// and make no network connections or file changes. Programs it runs start
// fresh: unveil does not carry across exec, and their promises are not
// restricted, so rcctl and doas work normally.
func Sandbox(configPath string) error {
	paths := []struct{ path, perm string }{
		{configPath, "r"},
		{"/var/www/logs", "r"},
		{"/dev/null", "r"},
		{"/etc/localtime", "r"},
		{"/usr/share/zoneinfo", "r"},
		{sysctlPath, "x"},
		{vmstatPath, "x"},
		{dfPath, "x"},
		{netstatPath, "x"},
		{rcctlPath, "x"},
		{doasPath, "x"},
		{syspatchPath, "x"},
		{pfctlPath, "x"},
		{"/bin/ksh", "x"}, // rcctl is a ksh script
		{"/bin/sh", "x"},
	}
	for _, p := range paths {
		if err := unix.Unveil(p.path, p.perm); err != nil {
			return fmt.Errorf("unveil %s: %w", p.path, err)
		}
	}
	if err := unix.UnveilBlock(); err != nil {
		return fmt.Errorf("unveil: %w", err)
	}
	// proc + exec: start the tools above and stop them on timeout.
	if err := unix.PledgePromises("stdio rpath proc exec"); err != nil {
		return fmt.Errorf("pledge: %w", err)
	}
	return nil
}
