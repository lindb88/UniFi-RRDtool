# How it works

Details for the curious. To install, see the [README](../README.md).

## Every five minutes

cron starts `unifi-rrd.py` as the user `unifi-rrd` (`_unifirrd` on OpenBSD).
It reads each source, stores the values, draws the graphs and writes the
pages. Each source is a part of its own: if one fails, the others go on, and
the graph gets a gap.

Day graphs are drawn on every run, month every 30 minutes, quarter every 2
hours and year every 6 hours. `unifi-rrd.py --graphs` draws them all now.

The script refuses to run as root, so that no file ends up out of the service
user's reach. Set `UNIFI_RRD_ALLOW_ROOT=1` if you really mean it.

## How long values are kept

The files are made at full size and never grow. Each keeps averages and peaks:

| Values | Kept for |
| --- | --- |
| 5 minutes | 2 days |
| 30 minutes | 35 days |
| 2 hours | 100 days |
| 1 day | 2 years |

1 GB is 1,000,000,000 bytes everywhere.

## Network

| Graph | Where it comes from |
| --- | --- |
| Bandwidth | The byte counters of the gateway's internet ports, added together. With your line's speed set, also how much of it you use. |
| Data usage | The same counters, per hour and day. |
| Access points | Each access point's byte total, or its own live rate if it reports no total. |
| CPU, memory | The gateway. |
| Clients | Wired, wireless and VPN (VPN server and Teleport). |
| PoE | Watts per port, labelled with the port names in UniFi. |
| Blocked flows | *Insights > Flows*, by risk level. |
| Latency | Five pings to `1.1.1.1` from this machine. |
| Availability | UniFi's own view of the internet connection. |
| Top apps | Traffic Identification, by category. It counts traffic between your own networks too, so it can be more than what goes over the internet. |

**Data usage before you installed.** Cloud Gateways keep no history of
internet usage. After three full days, the script compares its own count with
Traffic Identification for the same days. If that sees a steady share of the
traffic, up to a year of earlier days is estimated from it and marked `~`.
Otherwise nothing is filled in, and the page says why.

**Several UniFi sites** are added together. The internet counts as down if any
site is down.

**Strange values.** A value that can't be right is stored as unknown, not as
zero. A gateway that restarts leaves a gap, not a spike. A run that stops
halfway counts nothing twice.

## Servers

This machine's network ports and disks are found by themselves
(`SERVER_INTERFACES` and `SERVER_DISKS` choose others). Other servers report
through [dashagent](../agent/README.md). Pending system updates are looked for
once an hour; the page says whether there are any, not how many.

### Web requests per site

- **This machine, Debian:** the installer adds a small Apache log
  (`unifi-rrd-hosts.conf`) with one line per request: the site that answered
  and the name the visitor asked for. No addresses, no pages. `www.example.net`
  counts as `example.net`, and names that aren't yours count as "other".
- **OpenBSD, this machine or others:** the start of each line in httpd's
  `/var/www/logs/access.log`.
- **Other logs on other servers:** `weblog` lines in the agent's settings.

Only the number of requests is kept. Counting starts at the first run.
`WEB_LOGS = off` turns it off.

### Blocked packets

- **This machine, Debian:** packets dropped or rejected by ufw or iptables.
  Only root may read those counters, so a small root job
  (`firewall-count.sh`) writes the total to a file, and nothing else.
- **OpenBSD, through the agent:** packets caught by pf's `block` rules. Rules
  in anchors aren't counted.

Broadcasts are left out, since they are other devices on the network
announcing themselves. For pf, that takes a rule of their own near the top of
`/etc/pf.conf`:

```
block drop in quick to { 255.255.255.255, (egress:broadcast) }
```

## Proxmox

One call per run for all hosts, guests and storage, and one per host for its
network traffic, both from Proxmox's documented API. With a certificate from a
public authority, set `PROXMOX_FINGERPRINT = system`, since its fingerprint
changes at every renewal.

## IKEA

One call per run (`GET /v1/devices`). The hub lists some products as several
devices, such as a plug and its power meter; they are shown as one, with the
name and room from the app. A battery at 15% or less is red.

## Electricity

Prices for the next day are published around 13:00. The records are hourly
averages.

## Two machines

After each run, the collector sends its data folder with rsync over SSH to
`/var/lib/unifi-rrd/home` on the display. Its key can only run `rrsync`,
write-only, in that folder. The display runs a minute after the collector.
If nothing arrives, the pages and `--health` say since when.

To change the address or where the data is sent, run the same command again
with `--reconfigure` added.

### The password

- **Home gets in without it.** The collector sends home's public addresses,
  and a root job (`home-access.py`) puts them in Apache's rule. If nothing has
  arrived for an hour, home needs the password too. Everyone who shares your
  internet connection gets in, guests included.
- **Users:** `htpasswd -B /etc/apache2/unifi-rrd.htpasswd NAME`
- **Bans** last 1 hour, then 2, 4, 8 and so on, at most 30 days. fail2ban
  keeps count and Apache refuses the visitor. See them with
  `fail2ban-client status unifi-rrd`; let someone in with
  `fail2ban-client set unifi-rrd unbanip ADDRESS`.
- **Cloudflare:** the visitor's real address is only believed on connections
  from Cloudflare's own addresses.
- One visitor can have many IPv6 addresses, so choose a long password.

### The public page

`live/now.json` holds only this: "server 1", "server 2" and so on, whether
each is up, its uptime and its CPU, memory and disk use; whether the internet
is up, its latency, data used in whole GB, the gateway's uptime and PoE power.
Remove `PUBLIC_FILE` from the settings to stop it.

## Settings

In `/etc/unifi-rrd/unifi-rrd.conf`, as `NAME = value`. Every setting is checked
at each run, and a wrong one stops it with a clear message.

| Setting | Meaning |
| --- | --- |
| `CONSOLE`, `FINGERPRINT`, `API_KEY_FILE` | The gateway, its certificate and the file with the API key |
| `TITLE` | The title of the pages |
| `INTERNET_DOWN_MBIT`, `INTERNET_UP_MBIT` | Your line's speed; 0 = not set |
| `PING_TARGET` | What to ping for latency; empty = UniFi's own figure |
| `POE_BUDGET` | Watts, if the switch reports none |
| `SERVER_PAGE` | 0 = no Servers page |
| `SERVER_INTERFACES`, `SERVER_DISKS` | What to show of this machine; empty = found by itself |
| `MACHINE` | Another server, one line each: `ID LOGIN TITLE` |
| `WEB_LOGS` | Logs to count requests in; empty = found by itself, `off` = none |
| `PROXMOX_HOST`, `PROXMOX_TOKEN_FILE`, `PROXMOX_FINGERPRINT` | Proxmox; empty host = off |
| `DIRIGERA_HUB`, `DIRIGERA_TOKEN_FILE`, `DIRIGERA_FINGERPRINT` | The IKEA hub; empty hub = off |
| `ELECTRICITY_ZONE` | SE1 to SE4; empty = off |
| `SITE_NAME` | The pages' own web address |
| `ROLE`, `DATA_DIR`, `PUSH_TO` | Two machines |
| `PUBLIC_FILE` | The public page's numbers |
| `GRAPH_WIDTH`, `GRAPH_HEIGHT` | Size of the graphs in pixels |

A `MACHINE` line looks like this, with `ssh://` when there is a port. Keep the
id (here `web`), since the history is stored under it:

```
MACHINE = web ssh://_dashboard@web.example.net:2222 Web server
```
