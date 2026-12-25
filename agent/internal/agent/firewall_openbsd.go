//go:build openbsd

package agent

import (
	"errors"
	"fmt"
	"os"
)

const pfctlPath = "/sbin/pfctl"

// collectFirewall reads pf's rule counters. /dev/pf is root's, so the agent
// goes through a doas rule that permits exactly "pfctl -vsr" (install-agent.sh
// adds it). Only the sum of the block rules' packets leaves the machine.
func collectFirewall(r *Report) {
	var out string
	var err error
	if os.Geteuid() == 0 {
		out, err = run(pfctlPath, "-vsr")
	} else {
		out, err = run(doasPath, "-n", pfctlPath, "-vsr")
		if err != nil {
			err = fmt.Errorf("%v (is the doas rule for \"pfctl -vsr\" installed? run deploy-agent.sh again)", err)
		}
	}
	if err != nil {
		r.addErr("firewall", err)
		return
	}
	n, ok := PfBlocked(out)
	if !ok {
		r.addErr("firewall", errors.New("pf has no rules loaded (is pf enabled?)"))
		return
	}
	r.Firewall = &Firewall{Kind: "pf", Blocked: n}
}
