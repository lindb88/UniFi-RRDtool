// Package agent gathers raw system statistics on the machine it runs on.
// The output format is described in docs/agent.md.
package agent

import (
	"os"
	"runtime"
	"time"
)

// Schema is the version of the agent output format.
const Schema = 1

// Version is the release, set at build time from the VERSION file
// (go build -ldflags "-X dashagent/internal/agent.Version=...").
var Version = "dev"

// Report is what the agent prints. Counters are raw and cumulative; the
// collector turns them into rates by comparing two reports.
type Report struct {
	AgentSchema   int        `json:"agent_schema"`
	AgentVersion  string     `json:"agent_version"`
	Time          string     `json:"time"`
	Hostname      string     `json:"hostname,omitempty"`
	OS            OSInfo     `json:"os"`
	Arch          string     `json:"arch"`
	UptimeSeconds *float64   `json:"uptime_seconds"`
	Load          []float64  `json:"load"`
	CPU           *CPU       `json:"cpu"`
	Memory        *Usage     `json:"memory"`
	Swap          *Usage     `json:"swap"`
	Disks         []Disk     `json:"disks"`
	Network       []NetIface `json:"network"`
	Services      []Service  `json:"services"`
	Web           []WebCount `json:"web"`
	Firewall      *Firewall  `json:"firewall"`
	Errors        []string   `json:"errors"`
}

type OSInfo struct {
	Name    string `json:"name"`
	Version string `json:"version"`
	Kernel  string `json:"kernel"`
}

// CPU holds cumulative tick counters summed over all CPUs.
type CPU struct {
	Count      int    `json:"count"`
	TotalTicks uint64 `json:"total_ticks"`
	IdleTicks  uint64 `json:"idle_ticks"`
}

type Usage struct {
	TotalBytes uint64 `json:"total_bytes"`
	UsedBytes  uint64 `json:"used_bytes"`
}

type Disk struct {
	Mount      string `json:"mount"`
	FSType     string `json:"fstype,omitempty"`
	TotalBytes uint64 `json:"total_bytes"`
	UsedBytes  uint64 `json:"used_bytes"`
}

// NetIface holds cumulative byte counters for one interface.
type NetIface struct {
	Interface string `json:"interface"`
	RxBytes   uint64 `json:"rx_bytes"`
	TxBytes   uint64 `json:"tx_bytes"`
}

type Service struct {
	Name  string `json:"name"`
	State string `json:"state"`
}

// Updates describes pending OS updates.
type Updates struct {
	Kind         string   `json:"kind"`          // "apt" or "syspatch"
	Available    int      `json:"available"`     // pending updates or patches
	Security     *int     `json:"security"`      // apt: how many come from the security archive
	Items        []string `json:"items"`         // package or patch names (at most maxUpdateItems)
	ListsUpdated *string  `json:"lists_updated"` // apt: when the package lists were last refreshed
}

// UpdatesReport is what "dashagent -updates" prints.
type UpdatesReport struct {
	AgentSchema  int      `json:"agent_schema"`
	AgentVersion string   `json:"agent_version"`
	Time         string   `json:"time"`
	Updates      *Updates `json:"updates"`
	Error        string   `json:"error,omitempty"`
}

const maxUpdateItems = 200

// CheckUpdates asks the OS which updates are pending. It is slower than
// Collect (seconds, and on OpenBSD a network request), so the collector
// calls it far less often.
func CheckUpdates() *UpdatesReport {
	r := &UpdatesReport{
		AgentSchema:  Schema,
		AgentVersion: Version,
		Time:         time.Now().UTC().Format(time.RFC3339Nano),
	}
	u, err := checkUpdates()
	if err != nil {
		r.Error = err.Error()
	} else {
		r.Updates = u
	}
	return r
}

// Collect gathers everything it can. A failure in one area is recorded in
// Errors and doesn't stop the rest.
func Collect(cfg Config) *Report {
	r := &Report{
		AgentSchema:  Schema,
		AgentVersion: Version,
		Time:         time.Now().UTC().Format(time.RFC3339Nano),
		Arch:         runtime.GOARCH,
		Load:         []float64{},
		Disks:        []Disk{},
		Network:      []NetIface{},
		Services:     []Service{},
		Web:          []WebCount{},
		Errors:       []string{},
	}
	if h, err := os.Hostname(); err == nil {
		r.Hostname = h
	} else {
		r.addErr("hostname", err)
	}

	collectOS(r, cfg)

	for _, s := range cfg.Services {
		state, err := serviceState(s.Unit)
		if err != nil {
			r.addErr("service "+s.Unit, err)
		}
		r.Services = append(r.Services, Service{Name: s.Name, State: state})
	}
	collectWeb(r, cfg)
	collectFirewall(r)
	return r
}

func (r *Report) addErr(what string, err error) {
	r.Errors = append(r.Errors, what+": "+err.Error())
}
