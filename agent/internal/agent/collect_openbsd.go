//go:build openbsd

package agent

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

// Everything here uses OpenBSD base-system tools with absolute paths, so the
// agent works under SSH's forced command whatever PATH is set.
const (
	sysctlPath  = "/sbin/sysctl"
	vmstatPath  = "/usr/bin/vmstat"
	dfPath      = "/bin/df"
	netstatPath = "/usr/bin/netstat"
	rcctlPath   = "/usr/sbin/rcctl"
	doasPath    = "/usr/bin/doas"
)

// run executes a command with a 5 second timeout and returns its stdout.
// On failure the error carries the command's own message from stderr.
func run(name string, args ...string) (string, error) {
	return runTimeout(5*time.Second, name, args...)
}

func runTimeout(timeout time.Duration, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	var stdout, stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		if msg := strings.TrimSpace(stderr.String()); msg != "" {
			return stdout.String(), fmt.Errorf("%s: %s", name, msg)
		}
		return stdout.String(), fmt.Errorf("%s: %w", name, err)
	}
	return stdout.String(), nil
}

func sysctl(name string) (string, error) {
	out, err := run(sysctlPath, "-n", name)
	return strings.TrimSpace(out), err
}

func collectOS(r *Report, cfg Config) {
	r.OS = OSInfo{Name: "OpenBSD"}
	if v, err := sysctl("kern.osrelease"); err != nil {
		r.addErr("os version", err)
	} else {
		r.OS.Version = v
	}
	if v, err := sysctl("kern.version"); err == nil {
		r.OS.Kernel = kernelConfig(v)
	}

	// With -n, kern.boottime prints seconds since the epoch.
	if v, err := sysctl("kern.boottime"); err != nil {
		r.addErr("uptime", err)
	} else if secs, err := strconv.ParseInt(v, 10, 64); err != nil {
		r.addErr("uptime", err)
	} else {
		up := time.Since(time.Unix(secs, 0)).Seconds()
		r.UptimeSeconds = &up
	}

	if v, err := sysctl("vm.loadavg"); err != nil {
		r.addErr("load", err)
	} else {
		f := strings.Fields(v)
		for i := 0; i < 3 && i < len(f); i++ {
			x, err := strconv.ParseFloat(f[i], 64)
			if err != nil {
				r.addErr("load", err)
				r.Load = []float64{}
				break
			}
			r.Load = append(r.Load, x)
		}
	}

	if cpu, err := openbsdCPU(); err != nil {
		r.addErr("cpu", err)
	} else {
		r.CPU = cpu
	}

	if mem, swap, err := openbsdMemory(); err != nil {
		r.addErr("memory", err)
	} else {
		r.Memory, r.Swap = mem, swap
	}

	r.Disks = openbsdDisks(r, cfg.Disks)
	r.Network = openbsdNetwork(r, cfg.Interfaces)
}

// kernelConfig pulls the kernel config name out of kern.version, e.g.
// "OpenBSD 7.8 (GENERIC.MP) #54: ..." gives "GENERIC.MP".
func kernelConfig(version string) string {
	first, _, _ := strings.Cut(version, "\n")
	if i := strings.IndexByte(first, '('); i >= 0 {
		if j := strings.IndexByte(first[i:], ')'); j > 0 {
			return first[i+1 : i+j]
		}
	}
	return strings.TrimSpace(first)
}

// openbsdCPU reads kern.cp_time: comma-separated cumulative ticks for
// user, nice, sys, spin, intr and idle. Idle is the last field.
func openbsdCPU() (*CPU, error) {
	v, err := sysctl("kern.cp_time")
	if err != nil {
		return nil, err
	}
	parts := strings.Split(v, ",")
	if len(parts) < 5 {
		return nil, fmt.Errorf("unexpected kern.cp_time value %q", v)
	}
	cpu := &CPU{}
	for i, p := range parts {
		n, err := strconv.ParseUint(strings.TrimSpace(p), 10, 64)
		if err != nil {
			return nil, fmt.Errorf("parsing kern.cp_time: %w", err)
		}
		cpu.TotalTicks += n
		if i == len(parts)-1 {
			cpu.IdleTicks = n
		}
	}

	for _, name := range []string{"hw.ncpuonline", "hw.ncpu"} {
		if s, err := sysctl(name); err == nil {
			if n, err := strconv.Atoi(s); err == nil && n > 0 {
				cpu.Count = n
				break
			}
		}
	}
	return cpu, nil
}

// openbsdMemory uses hw.physmem for total RAM and "vmstat -s" for free pages
// and swap. Used = total - free, which counts the kernel and buffer cache as
// used, the same way top's "Real" figure does.
func openbsdMemory() (*Usage, *Usage, error) {
	out, err := run(vmstatPath, "-s")
	if err != nil {
		return nil, nil, err
	}
	vals := map[string]uint64{}
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) < 2 {
			continue
		}
		n, err := strconv.ParseUint(f[0], 10, 64)
		if err != nil {
			continue
		}
		vals[strings.Join(f[1:], " ")] = n
	}

	page := vals["bytes per page"]
	if page == 0 {
		return nil, nil, errors.New("vmstat -s: no page size")
	}
	free, ok := vals["pages free"]
	if !ok {
		return nil, nil, errors.New("vmstat -s: no free page count")
	}

	total := vals["pages managed"] * page
	if s, err := sysctl("hw.physmem"); err == nil {
		if n, err := strconv.ParseUint(s, 10, 64); err == nil && n > 0 {
			total = n
		}
	}
	freeBytes := free * page
	if freeBytes > total {
		freeBytes = total
	}
	mem := &Usage{TotalBytes: total, UsedBytes: total - freeBytes}

	swap := &Usage{TotalBytes: vals["swap pages"] * page, UsedBytes: vals["swap pages in use"] * page}
	if swap.UsedBytes > swap.TotalBytes {
		swap.UsedBytes = swap.TotalBytes
	}
	return mem, swap, nil
}

// openbsdDisks parses "df -kP" (POSIX format, 1 KiB blocks). Total is
// used + available, so the percentage matches df's capacity column.
func openbsdDisks(r *Report, wanted []string) []Disk {
	disks := []Disk{}
	args := []string{"-kP"}
	if len(wanted) > 0 {
		args = append(args, wanted...)
	} else {
		args = append(args, "-l")
	}
	out, err := run(dfPath, args...)
	if err != nil {
		// df still prints the filesystems it could read; keep those.
		r.addErr("disks", err)
	}

	seen := map[string]bool{}
	for i, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if i == 0 || len(f) < 6 {
			continue // header or blank
		}
		device := f[0]
		if len(wanted) == 0 && (device == "tmpfs" || device == "swap" || strings.HasPrefix(device, "mfs:")) {
			continue
		}
		if seen[device] {
			continue
		}
		usedK, err1 := strconv.ParseInt(f[2], 10, 64)
		availK, err2 := strconv.ParseInt(f[3], 10, 64)
		if err1 != nil || err2 != nil {
			continue
		}
		if usedK < 0 {
			usedK = 0
		}
		if availK < 0 {
			availK = 0 // FFS can dip below zero into the reserved space
		}
		seen[device] = true
		disks = append(disks, Disk{
			Mount:      strings.Join(f[5:], " "),
			FSType:     "",
			TotalBytes: uint64(usedK+availK) * 1024,
			UsedBytes:  uint64(usedK) * 1024,
		})
	}
	return disks
}

// Interfaces hidden by default: loopback and pf/IPsec pseudo-devices.
var skipIfacePrefixes = []string{"lo", "enc", "pflog", "pfsync"}

func skipIface(name string) bool {
	for _, p := range skipIfacePrefixes {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}

// openbsdNetwork parses "netstat -ibn" and uses each interface's <Link>
// line. Byte counters are the last two columns; the address column is empty
// for some interfaces, so fields are counted from the end.
func openbsdNetwork(r *Report, wanted []string) []NetIface {
	out := []NetIface{}
	text, err := run(netstatPath, "-ibn")
	if err != nil {
		r.addErr("network", err)
		return out
	}

	all := map[string]NetIface{}
	var order []string
	for _, line := range strings.Split(text, "\n") {
		f := strings.Fields(line)
		if len(f) < 5 || !strings.HasPrefix(f[2], "<Link") {
			continue
		}
		name := strings.TrimSuffix(f[0], "*") // "*" marks an interface that is down
		rx, err1 := strconv.ParseUint(f[len(f)-2], 10, 64)
		tx, err2 := strconv.ParseUint(f[len(f)-1], 10, 64)
		if err1 != nil || err2 != nil {
			continue
		}
		if _, dup := all[name]; !dup {
			order = append(order, name)
		}
		all[name] = NetIface{Interface: name, RxBytes: rx, TxBytes: tx}
	}

	if len(wanted) > 0 {
		for _, w := range wanted {
			if n, ok := all[w]; ok {
				out = append(out, n)
			} else {
				r.addErr("interface "+w, errors.New("not found"))
			}
		}
		return out
	}
	for _, name := range order {
		if !skipIface(name) {
			out = append(out, all[name])
		}
	}
	return out
}

// serviceState runs "rcctl check", which prints "name(ok)" or "name(failed)".
// If rcctl insists on root, it retries through doas -n, which only works
// with a matching rule in /etc/doas.conf (see docs/agent.md).
func serviceState(name string) (string, error) {
	state, msg := rcctlCheck(rcctlPath, "check", name)
	if state == "" && strings.Contains(msg, "root") {
		state, msg = rcctlCheck(doasPath, "-n", rcctlPath, "check", name)
	}
	if state != "" {
		return state, nil
	}
	if msg == "" {
		msg = "no answer from rcctl"
	}
	return "unknown", errors.New(msg)
}

// rcctlCheck returns "running" or "stopped", or "" plus the output if the
// answer wasn't recognised.
func rcctlCheck(name string, args ...string) (string, string) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	out, _ := exec.CommandContext(ctx, name, args...).CombinedOutput()
	text := strings.TrimSpace(string(out))
	switch {
	case strings.HasSuffix(text, "(ok)"):
		return "running", ""
	case strings.HasSuffix(text, "(failed)"):
		return "stopped", ""
	default:
		return "", text
	}
}
