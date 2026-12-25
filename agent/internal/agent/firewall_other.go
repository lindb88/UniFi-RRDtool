//go:build !openbsd

package agent

// On Linux unifi-rrd counts ufw's blocked packets itself, on the machine
// it runs on; the agent leaves "firewall" empty.
func collectFirewall(r *Report) {}
