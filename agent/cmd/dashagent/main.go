// dashagent prints this machine's statistics as JSON and exits.
// The collector runs it locally or over SSH; see docs/agent.md.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"

	"dashagent/internal/agent"
)

func main() {
	configPath := flag.String("config", "/etc/dashagent.conf", "path to the agent config file")
	showVersion := flag.Bool("version", false, "print the version and exit")
	updates := flag.Bool("updates", false, "report pending OS updates instead of statistics")
	flag.Parse()

	if *showVersion {
		fmt.Println(agent.Version)
		return
	}

	// Over SSH the forced command ignores what the collector asks to run,
	// but sshd passes it along in SSH_ORIGINAL_COMMAND. Only the exact word
	// "updates" means anything; everything else gets the normal report.
	if os.Getenv("SSH_ORIGINAL_COMMAND") == "updates" {
		*updates = true
	}

	// On OpenBSD: pledge and unveil before touching any file.
	if err := agent.Sandbox(*configPath); err != nil {
		fmt.Fprintln(os.Stderr, "dashagent:", err)
		os.Exit(1)
	}

	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")

	if *updates {
		if err := enc.Encode(agent.CheckUpdates()); err != nil {
			fmt.Fprintln(os.Stderr, "dashagent:", err)
			os.Exit(1)
		}
		return
	}

	cfg, err := agent.LoadConfig(*configPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, "dashagent:", err)
		os.Exit(1)
	}
	if err := enc.Encode(agent.Collect(cfg)); err != nil {
		fmt.Fprintln(os.Stderr, "dashagent:", err)
		os.Exit(1)
	}
}
