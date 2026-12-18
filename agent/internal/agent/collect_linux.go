//go:build linux

package agent

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func collectOS(r *Report, cfg Config) {
	r.OS = linuxOS(r)

	if b, err := os.ReadFile("/proc/uptime"); err != nil {
		r.addErr("uptime", err)
	} else if f := strings.Fields(string(b)); len(f) > 0 {
		if v, err := strconv.ParseFloat(f[0], 64); err == nil {
			r.UptimeSeconds = &v
		}
	}

	if b, err := os.ReadFile("/proc/loadavg"); err != nil {
		r.addErr("load", err)
	} else {
		f := strings.Fields(string(b))
		for i := 0; i < 3 && i < len(f); i++ {
			v, err := strconv.ParseFloat(f[i], 64)
			if err != nil {
				r.addErr("load", err)
				r.Load = []float64{}
				break
			}
			r.Load = append(r.Load, v)
		}
	}

	if cpu, err := linuxCPU(); err != nil {
		r.addErr("cpu", err)
	} else {
		r.CPU = cpu
	}

	if mem, swap, err := linuxMemory(); err != nil {
		r.addErr("memory", err)
	} else {
		r.Memory, r.Swap = mem, swap
	}

	r.Disks = linuxDisks(r, cfg.Disks)
	r.Network = linuxNetwork(r, cfg.Interfaces)
}

func linuxOS(r *Report) OSInfo {
	info := OSInfo{Name: "Linux"}
	b, err := os.ReadFile("/etc/os-release")
	if err != nil {
		b, err = os.ReadFile("/usr/lib/os-release")
	}
	if err != nil {
		r.addErr("os-release", err)
	} else {
		sc := bufio.NewScanner(bytes.NewReader(b))
		for sc.Scan() {
			k, v, ok := strings.Cut(sc.Text(), "=")
			if !ok {
				continue
			}
			v = strings.Trim(strings.TrimSpace(v), `"'`)
			switch k {
			case "NAME":
				info.Name = v
			case "VERSION_ID":
				info.Version = v
			}
		}
	}
	if b, err := os.ReadFile("/proc/sys/kernel/osrelease"); err == nil {
		info.Kernel = strings.TrimSpace(string(b))
	}
	return info
}

// linuxCPU reads the aggregate "cpu" line of /proc/stat:
// user nice system idle iowait irq softirq steal guest guest_nice.
// Guest time is already included in user, so only the first 8 are summed.
// Idle counts idle + iowait, matching what top shows as not busy.
func linuxCPU() (*CPU, error) {
	f, err := os.Open("/proc/stat")
	if err != nil {
		return nil, err
	}
	defer f.Close()

	cpu := &CPU{}
	found := false
	sc := bufio.NewScanner(f)
	// The "intr" line can exceed the default 64 KiB on large machines.
	sc.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	for sc.Scan() {
		line := sc.Text()
		if !strings.HasPrefix(line, "cpu") {
			continue
		}
		fields := strings.Fields(line)
		if fields[0] == "cpu" {
			if len(fields) < 5 {
				return nil, errors.New("unexpected /proc/stat format")
			}
			vals := make([]uint64, 0, len(fields)-1)
			for _, s := range fields[1:] {
				v, err := strconv.ParseUint(s, 10, 64)
				if err != nil {
					return nil, fmt.Errorf("parsing /proc/stat: %w", err)
				}
				vals = append(vals, v)
			}
			for i := 0; i < len(vals) && i < 8; i++ {
				cpu.TotalTicks += vals[i]
			}
			cpu.IdleTicks = vals[3]
			if len(vals) > 4 {
				cpu.IdleTicks += vals[4]
			}
			found = true
		} else if len(fields[0]) > 3 && fields[0][3] >= '0' && fields[0][3] <= '9' {
			cpu.Count++
		}
	}
	if err := sc.Err(); err != nil {
		return nil, err
	}
	if !found {
		return nil, errors.New("no cpu line in /proc/stat")
	}
	return cpu, nil
}

// linuxMemory reports used memory as MemTotal - MemAvailable: memory that
// can't be handed to new programs without swapping. Cache doesn't count.
func linuxMemory() (*Usage, *Usage, error) {
	f, err := os.Open("/proc/meminfo")
	if err != nil {
		return nil, nil, err
	}
	defer f.Close()

	vals := map[string]uint64{}
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		k, rest, ok := strings.Cut(sc.Text(), ":")
		if !ok {
			continue
		}
		fields := strings.Fields(rest)
		if len(fields) == 0 {
			continue
		}
		v, err := strconv.ParseUint(fields[0], 10, 64)
		if err != nil {
			continue
		}
		if len(fields) > 1 && fields[1] == "kB" {
			v *= 1024
		}
		vals[k] = v
	}
	if err := sc.Err(); err != nil {
		return nil, nil, err
	}

	total, ok := vals["MemTotal"]
	if !ok {
		return nil, nil, errors.New("no MemTotal in /proc/meminfo")
	}
	avail, ok := vals["MemAvailable"]
	if !ok {
		avail = vals["MemFree"] + vals["Buffers"] + vals["Cached"]
	}
	if avail > total {
		avail = total
	}
	mem := &Usage{TotalBytes: total, UsedBytes: total - avail}

	swap := &Usage{TotalBytes: vals["SwapTotal"]}
	if free := vals["SwapFree"]; free <= swap.TotalBytes {
		swap.UsedBytes = swap.TotalBytes - free
	}
	return mem, swap, nil
}

type mount struct {
	device, path, fstype string
}

func linuxMounts() ([]mount, error) {
	b, err := os.ReadFile("/proc/self/mounts")
	if err != nil {
		return nil, err
	}
	var out []mount
	for _, line := range strings.Split(string(b), "\n") {
		f := strings.Fields(line)
		if len(f) < 3 {
			continue
		}
		out = append(out, mount{device: unescapeMount(f[0]), path: unescapeMount(f[1]), fstype: f[2]})
	}
	return out, nil
}

// Filesystems shown by default. Pseudo and temporary filesystems (tmpfs,
// overlay, squashfs, proc, ...) are left out.
var diskFSTypes = map[string]bool{
	"ext2": true, "ext3": true, "ext4": true, "xfs": true, "btrfs": true,
	"zfs": true, "f2fs": true, "jfs": true, "reiserfs": true, "bcachefs": true,
	"vfat": true, "exfat": true, "ntfs": true, "ntfs3": true, "fuseblk": true,
}

func linuxDisks(r *Report, wanted []string) []Disk {
	disks := []Disk{}
	mounts, err := linuxMounts()
	if err != nil {
		r.addErr("mounts", err)
	}
	fstype := map[string]string{}
	for _, m := range mounts {
		fstype[m.path] = m.fstype
	}

	var paths []string
	if len(wanted) > 0 {
		paths = wanted
	} else {
		seen := map[string]bool{}
		for _, m := range mounts {
			// Bind mounts and btrfs subvolumes repeat a device; show it once.
			if !diskFSTypes[m.fstype] || seen[m.device] {
				continue
			}
			seen[m.device] = true
			paths = append(paths, m.path)
		}
	}

	for _, p := range paths {
		d, err := statDisk(p)
		if err != nil {
			r.addErr("disk "+p, err)
			continue
		}
		d.FSType = fstype[p]
		disks = append(disks, d)
	}
	return disks
}

// statDisk reports usage the way df does: total is the space ordinary users
// can use (reserved root blocks excluded), so the percentage matches df.
func statDisk(path string) (Disk, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return Disk{}, err
	}
	bs := uint64(st.Frsize)
	if bs == 0 {
		bs = uint64(st.Bsize)
	}
	var usedBlocks uint64
	if st.Blocks > st.Bfree {
		usedBlocks = st.Blocks - st.Bfree
	}
	used := usedBlocks * bs
	return Disk{Mount: path, TotalBytes: used + st.Bavail*bs, UsedBytes: used}, nil
}

// unescapeMount decodes the octal escapes (\040 for a space, etc.) used in
// /proc/self/mounts.
func unescapeMount(s string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) && isOctal(s[i+1]) && isOctal(s[i+2]) && isOctal(s[i+3]) {
			b.WriteByte((s[i+1]-'0')<<6 | (s[i+2]-'0')<<3 | (s[i+3] - '0'))
			i += 3
			continue
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

func isOctal(c byte) bool { return c >= '0' && c <= '7' }

// Interfaces hidden by default: loopback plus container and VM plumbing.
var skipIfacePrefixes = []string{"veth", "docker", "br-", "virbr", "vnet"}

func skipIface(name string) bool {
	if name == "lo" {
		return true
	}
	for _, p := range skipIfacePrefixes {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}

func linuxNetwork(r *Report, wanted []string) []NetIface {
	out := []NetIface{}
	b, err := os.ReadFile("/proc/net/dev")
	if err != nil {
		r.addErr("network", err)
		return out
	}

	all := map[string]NetIface{}
	var order []string
	for _, line := range strings.Split(string(b), "\n") {
		name, rest, ok := strings.Cut(line, ":")
		if !ok {
			continue // the two header lines have no colon
		}
		name = strings.TrimSpace(name)
		f := strings.Fields(rest)
		if len(f) < 9 {
			continue
		}
		rx, err1 := strconv.ParseUint(f[0], 10, 64)
		tx, err2 := strconv.ParseUint(f[8], 10, 64)
		if err1 != nil || err2 != nil {
			continue
		}
		all[name] = NetIface{Interface: name, RxBytes: rx, TxBytes: tx}
		order = append(order, name)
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

// serviceState asks systemd whether a unit is running. "systemctl is-active"
// exits non-zero for inactive units, so the exit status alone isn't an error.
func serviceState(unit string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "systemctl", "is-active", "--", unit).Output()
	var exitErr *exec.ExitError
	if err != nil && !errors.As(err, &exitErr) {
		return "unknown", err
	}
	switch strings.TrimSpace(string(out)) {
	case "active", "reloading", "refreshing":
		return "running", nil
	case "inactive", "failed":
		return "stopped", nil
	default:
		return "unknown", nil
	}
}
