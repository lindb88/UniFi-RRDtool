//go:build !openbsd

package agent

// Sandbox is a no-op where pledge and unveil don't exist. On Linux the
// agent already runs as an unprivileged user behind a forced-command key.
func Sandbox(configPath string) error {
	return nil
}
