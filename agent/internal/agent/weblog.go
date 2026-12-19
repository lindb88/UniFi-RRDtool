package agent

import (
	"bufio"
	"fmt"
	"os"
	"sort"
	"strings"
)

// WebCount is the number of requests to one domain in the web server's
// current access log(s). It counts up until the log is rotated; the
// collector turns it into requests per minute (a drop means a rotation).
type WebCount struct {
	Domain   string `json:"domain"`
	Requests uint64 `json:"requests"`
}

// WebLog is a "weblog" line from the config: a log file, and the domain its
// lines belong to (empty: the first word of each line, as OpenBSD httpd and
// Apache's vhost_combined format write it).
type WebLog struct {
	Path   string
	Domain string
}

// OpenBSD httpd's default log, used when the config names none. The
// sandbox lets the agent read /var/www/logs.
var defaultWebLogs = []string{"/var/www/logs/access.log"}

const maxWebLog = 512 << 20 // larger: not read (rotate it more often)

func collectWeb(r *Report, cfg Config) {
	logs := cfg.WebLogs
	if len(logs) == 0 {
		for _, p := range defaultWebLogs {
			if _, err := os.Stat(p); err == nil {
				logs = append(logs, WebLog{Path: p})
			}
		}
	}
	counts := map[string]uint64{}
	for _, l := range logs {
		if err := countWebLog(l, counts); err != nil {
			r.addErr("weblog "+l.Path, err)
		}
	}
	for d, n := range counts {
		r.Web = append(r.Web, WebCount{Domain: d, Requests: n})
	}
	sort.Slice(r.Web, func(i, j int) bool { return r.Web[i].Domain < r.Web[j].Domain })
}

func countWebLog(l WebLog, counts map[string]uint64) error {
	f, err := os.Open(l.Path)
	if err != nil {
		return err
	}
	defer f.Close()
	if st, err := f.Stat(); err == nil && st.Size() > maxWebLog {
		return fmt.Errorf("larger than %d MB; not counted", maxWebLog>>20)
	}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64<<10), 1<<20)
	for sc.Scan() {
		d := l.Domain
		if d == "" {
			d = WebDomain(sc.Text())
		}
		if d != "" {
			counts[d]++
		}
	}
	return sc.Err()
}

// WebDomain is the domain at the start of a log line: "example.com 192.0.2.1
// - - [...]" (OpenBSD httpd) or "example.com:443 192.0.2.1 ..." (Apache's
// vhost_combined). Anything that isn't a plain host name counts as "other".
func WebDomain(line string) string {
	word, _, _ := strings.Cut(line, " ")
	if word == "" {
		return ""
	}
	if host, port, ok := strings.Cut(word, ":"); ok && port != "" && strings.Trim(port, "0123456789") == "" {
		word = host
	}
	word = strings.ToLower(word)
	if len(word) > 253 || strings.Trim(word, "abcdefghijklmnopqrstuvwxyz0123456789.-_") != "" {
		return "other"
	}
	return word
}
