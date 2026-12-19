package agent

import (
	"strconv"
	"strings"
)

// Firewall is how many packets the firewall has blocked since its rules
// were loaded. The count only grows; a reload starts it again from zero.
type Firewall struct {
	Kind    string `json:"kind"` // "pf"
	Blocked uint64 `json:"blocked"`
}

// PfBlocked adds up the packet counters of the block rules in the output of
// "pfctl -vsr": each rule is followed by a line with its counters,
//
//	block return in on egress proto tcp from any to any port 23
//	  [ Evaluations: 3218      Packets: 12        Bytes: 640         States: 0     ]
//
// A packet counts for the last rule that matched it, so a block rule's
// packets are the packets it blocked. ok is false if there were no rules.
//
// Block rules aimed at broadcast addresses are left out, so that a rule like
//
//	block drop in quick to { 255.255.255.255, (egress:broadcast) }
//
// keeps the LAN's chatter (Plex, UniFi discovery, ...) out of the count.
func PfBlocked(out string) (blocked uint64, ok bool) {
	inBlock := false
	for _, line := range strings.Split(out, "\n") {
		t := strings.TrimSpace(line)
		if t == "" {
			continue
		}
		if !strings.HasPrefix(t, "[") {
			ok = true
			inBlock = strings.HasPrefix(t, "block ") && !broadcastRule(t)
			continue
		}
		if !inBlock {
			continue
		}
		f := strings.Fields(strings.Trim(t, "[] "))
		for i := 0; i+1 < len(f); i++ {
			if f[i] == "Packets:" {
				if n, err := strconv.ParseUint(f[i+1], 10, 64); err == nil {
					blocked += n
				}
				inBlock = false // only the first counter line
				break
			}
		}
	}
	return blocked, ok
}

// broadcastRule reports whether a rule is aimed only at broadcast addresses.
func broadcastRule(rule string) bool {
	_, to, ok := strings.Cut(rule, " to ")
	if !ok {
		return false
	}
	f := strings.Fields(to)
	return len(f) > 0 && (f[0] == "255.255.255.255" || strings.HasSuffix(f[0], ":broadcast)"))
}
