package agent

import (
	"bufio"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"strings"
)

// ServiceSpec is one service to watch.
type ServiceSpec struct {
	Unit string // name the OS service manager uses (systemd unit, rc.d script)
	Name string // name shown on the dashboard
}

// Config is read from /etc/dashagent.conf. Every part is optional.
type Config struct {
	Services   []ServiceSpec
	Disks      []string // empty: all real filesystems
	Interfaces []string // empty: all except loopback and virtual bridges
	WebLogs    []WebLog // empty: OpenBSD httpd's /var/www/logs/access.log if it exists
}

// LoadConfig reads the config file. A missing file is not an error: the
// agent then reports everything except services.
func LoadConfig(path string) (Config, error) {
	var cfg Config
	f, err := os.Open(path)
	if errors.Is(err, fs.ErrNotExist) {
		return cfg, nil
	}
	if err != nil {
		return cfg, err
	}
	defer f.Close()

	sc := bufio.NewScanner(f)
	for n := 1; sc.Scan(); n++ {
		line := sc.Text()
		if i := strings.IndexByte(line, '#'); i >= 0 {
			line = line[:i]
		}
		fields := strings.Fields(line)
		if len(fields) == 0 {
			continue
		}
		if len(fields) > 1 && strings.HasPrefix(fields[1], "-") {
			return cfg, fmt.Errorf("%s:%d: values must not start with \"-\"", path, n)
		}
		switch fields[0] {
		case "service":
			if len(fields) < 2 || len(fields) > 3 {
				return cfg, fmt.Errorf("%s:%d: expected \"service <unit> [display name]\"", path, n)
			}
			s := ServiceSpec{Unit: fields[1], Name: fields[1]}
			if len(fields) == 3 {
				s.Name = fields[2]
			}
			cfg.Services = append(cfg.Services, s)
		case "disk":
			if len(fields) != 2 {
				return cfg, fmt.Errorf("%s:%d: expected \"disk <mount point>\"", path, n)
			}
			cfg.Disks = append(cfg.Disks, fields[1])
		case "interface":
			if len(fields) != 2 {
				return cfg, fmt.Errorf("%s:%d: expected \"interface <name>\"", path, n)
			}
			cfg.Interfaces = append(cfg.Interfaces, fields[1])
		case "weblog":
			if len(fields) < 2 || len(fields) > 3 || !strings.HasPrefix(fields[1], "/") {
				return cfg, fmt.Errorf("%s:%d: expected \"weblog <absolute path> [domain]\"", path, n)
			}
			l := WebLog{Path: fields[1]}
			if len(fields) == 3 {
				l.Domain = strings.ToLower(fields[2])
			}
			cfg.WebLogs = append(cfg.WebLogs, l)
		default:
			return cfg, fmt.Errorf("%s:%d: unknown keyword %q", path, n, fields[0])
		}
	}
	return cfg, sc.Err()
}
