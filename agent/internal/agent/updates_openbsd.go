//go:build openbsd

package agent

import (
	"fmt"
	"os"
	"strings"
	"time"
)

const syspatchPath = "/usr/sbin/syspatch"

// checkUpdates runs "syspatch -c", which prints one line per patch that is
// available but not installed, and nothing when the system is up to date.
// syspatch needs root, so the agent goes through a doas rule that permits
// exactly this command (tools/install-agent.sh adds it). It contacts the
// mirror in /etc/installurl, hence the long timeout.
func checkUpdates() (*Updates, error) {
	var out string
	var err error
	if os.Geteuid() == 0 {
		out, err = runTimeout(90*time.Second, syspatchPath, "-c")
	} else {
		out, err = runTimeout(90*time.Second, doasPath, "-n", syspatchPath, "-c")
		if err != nil {
			err = fmt.Errorf("%v (is the doas rule for \"syspatch -c\" installed? see docs/agent.md)", err)
		}
	}
	if err != nil {
		return nil, err
	}

	u := &Updates{Kind: "syspatch", Items: []string{}}
	for _, line := range strings.Split(out, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		u.Available++
		if len(u.Items) < maxUpdateItems {
			u.Items = append(u.Items, line)
		}
	}
	return u, nil
}
