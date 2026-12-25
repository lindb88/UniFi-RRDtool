# dashagent

The agent that reports a remote server's statistics for the **Servers**
page. It runs on Debian and OpenBSD, behind a login of its own (`_dashboard`).

unifi-rrd logs in over SSH as `_dashboard`, whose key can only run the
agent, every 5 minutes, and once an hour asks it for pending OS updates.

## Build and deploy

On the main server, as root (needs Go 1.24: `pkg_add go` on OpenBSD,
`apt install golang-go` on Debian):

```
agent/build.sh
agent/deploy-agent.sh -p 4022 -s vps1 -t "VPS 1" admin@willow.example.net
```

`deploy-agent.sh` detects the remote OS (Debian or OpenBSD) and CPU,
uploads the right agent over SSH, runs `install-agent.sh` there as root
(`-b su`, `sudo` or `doas`), checks that the `unifi-rrd` user can log in
and, with `-s`, adds a `MACHINE` line to `/etc/unifi-rrd/unifi-rrd.conf`.
To update an agent, run both again, without `-s`. The service user's
key (`_unifirrd` on OpenBSD, `unifi-rrd` on Debian) is made on first use, in
the data folder: `/var/db/unifi-rrd/.ssh/id_ed25519` on OpenBSD,
`/var/lib/unifi-rrd/.ssh/id_ed25519` on Debian.

On the remote server the key is limited to the agent:

```
restrict,command="/usr/local/bin/dashagent" ssh-ed25519 AAAA... unifi-rrd@hazel
```

`dashagent` prints one JSON report to stdout and exits. It never listens on
the network and needs no root privileges. unifi-rrd runs it locally on
the main server and over SSH everywhere else.

## Output (agent schema 1)

The agent reports raw, cumulative counters. unifi-rrd compares two
reports to compute CPU usage and network rates, so the agent stays a simple
one-shot program and rates cover the whole polling interval.

| Field | Meaning |
| --- | --- |
| `agent_schema`, `agent_version` | Output format and release. |
| `time` | When the report was taken (RFC 3339, UTC, nanoseconds). |
| `hostname`, `os`, `arch`, `uptime_seconds`, `load` | The machine's name, system, processor type, uptime and load averages. |
| `cpu.count` | Number of CPUs. |
| `cpu.total_ticks`, `cpu.idle_ticks` | Cumulative CPU time counters, summed over all CPUs. |
| `memory`, `swap` | `total_bytes` and `used_bytes`. |
| `disks[]` | `mount`, `fstype`, `total_bytes`, `used_bytes`. |
| `network[]` | `interface`, cumulative `rx_bytes` and `tx_bytes`. |
| `services[]` | `name` and `state` (`running`, `stopped`, `unknown`). |
| `web[]` | `domain` and `requests`: lines per site in the access logs. |
| `firewall` | `kind` and `blocked`: packets blocked by pf (OpenBSD), else `null`. |
| `errors[]` | Problems with individual measurements. The rest of the report is still valid. |

## How each value is measured

| Value | Linux | OpenBSD |
| --- | --- | --- |
| CPU ticks | `/proc/stat`; idle = idle + iowait | `sysctl kern.cp_time`; idle is the last field |
| Memory used | MemTotal − MemAvailable from `/proc/meminfo` | `hw.physmem` − free pages from `vmstat -s` (kernel and buffer cache count as used, like top) |
| Swap used | SwapTotal − SwapFree | swap pages in use from `vmstat -s` |
| Disk usage | `statfs`; total = used + available to users, so the percentage matches `df` | `df -kP`; same calculation |
| Disks shown | Real filesystems from `/proc/self/mounts`, each device once | Local filesystems (`df -l`), tmpfs and mfs left out |
| Network | `/proc/net/dev`; loopback, veth, docker, br-, virbr, vnet hidden | `netstat -ibn` link lines; lo, enc, pflog, pfsync hidden |
| Services | `systemctl is-active` | `rcctl check`, retried with `doas -n` if rcctl needs root |

## Update checks

`dashagent -updates` prints a different report: pending OS updates.
Over SSH unifi-rrd requests it by asking to run `updates`; the forced
command still runs the agent, and sshd passes the word along in
`SSH_ORIGINAL_COMMAND`. Any other word gets the normal report.

| | Debian | OpenBSD |
| --- | --- | --- |
| Command | `apt-get -s dist-upgrade` (a simulation: no root, no changes, no locks) | `syspatch -c` through `doas -n` |
| Counts | packages to upgrade; security ones come from the `-security` archive | available patches |
| Needs | package lists that are kept fresh | one doas rule |

On Debian the check only sees what the local package lists know, so the
installer enables Debian's daily list refresh (`apt-daily.timer`) unless
something already does, with `APT::Periodic::Update-Package-Lists "1";` in
`/etc/apt/apt.conf.d/20dashboard-update-lists`. That downloads lists only;
it never installs anything.

On OpenBSD `syspatch` requires root. The installer adds exactly this to
`/etc/doas.conf`, after checking the result with `doas -C`:

```
permit nopass _dashboard as root cmd /usr/sbin/syspatch args -c
```

`syspatch -c` contacts the mirror in `/etc/installurl`.

## Config

`/etc/dashagent.conf`, optional. See `configs/dashagent.conf.example`.

Web requests: `web` in the report is `[{"domain": ..., "requests": ...}]`,
the number of lines per site in the access logs (the site's name begins
each line in OpenBSD httpd's default log). Without `weblog` lines the agent
reads `/var/www/logs/access.log` if it exists. `weblog <path> [domain]`
names other logs; on OpenBSD they must be under `/var/www/logs`. Only
the counts leave the machine.

Blocked packets (OpenBSD): `firewall` in the report is `{"kind": "pf",
"blocked": N}`, the packets of pf's `block` rules from `doas pfctl -vsr`
(install-agent.sh adds the doas rule for exactly that command). Elsewhere
it is `null`.

## OpenBSD: services and doas

`rcctl check` normally works without root. If the page shows a service
as unknown with an error mentioning root, allow exactly that check in
`/etc/doas.conf`, one line per service:

```
permit nopass _dashboard as root cmd /usr/sbin/rcctl args check sshd
```

Each rule permits one exact command and nothing else.
