# UniFi-RRDtool

**[See the live demo](https://lindb88.github.io/UniFi-RRDtool/)**: the real
pages, with made-up numbers.

[![The overview page of the demo](demo/overview.png)](https://lindb88.github.io/UniFi-RRDtool/)

rrdtool graphs for a UniFi gateway, served by Apache on Debian 13 or by
httpd on OpenBSD.

One standalone Python script, run from cron every 5 minutes, reads the
gateway through the UniFi Network API, stores the values in an RRD file and
draws nine graphs:

- **Bandwidth**: WAN download and upload in bits/s, with current, average
  and peak, and the total data (GB) for the period shown
  If you tell it your internet speed (the installer asks, e.g. `250/250`),
  the graph also shows your line's limit as a dashed line (once traffic
  gets near it; the axis follows your traffic) and how much of
  it you use, on average and at peak, in percent.
- **Access points**: traffic through each UniFi access point in bits/s,
  stacked, with current, average, peak and total GB per AP for the period.
  Labelled with the AP names from UniFi; a new AP is added automatically.
- **Data usage**: WAN download and upload per hour (day page) or per day
  (month, quarter and year pages), with totals. A box at the top shows
  today, yesterday, this month and last month. Counted exactly from the
  gateway's WAN counters from the moment you install; earlier days are
  estimated (see below) and marked with `~`.
- **CPU**: total CPU usage in %
- **Memory**: used vs total
- **Clients**: wired, wireless and VPN (VPN server clients and Teleport),
  stacked
- **PoE**: watts per PoE port, stacked, with the total as a line, the
  switch's budget as a dashed line and the energy (kWh) used over the
  period. Ports are labelled with the name you gave them in UniFi.
  Switches without PoE are skipped.
- **Blocked flows**: blocked traffic per 5 minutes from Insights > Flows,
  stacked by risk level (low, medium, high) with a total line, and the total
  count for the period.
- **Internet latency**: average ping time from this server to `1.1.1.1`
  (5 pings each run), with packet loss. Set `PING_TARGET` to ping something
  else, or to nothing to use UniFi's own figure, which is a long average
  and hardly moves.
- **Internet availability**: green while the internet is up, red while it's
  down, with availability % and UniFi's count of connection drops for the
  period
- **Top apps**: traffic by category (Streaming, Web, Social, Games, Calls &
  messaging, File transfer/P2P, Network protocols, Unknown, Other), stacked,
  with average bits/s and total GB per category. Needs Traffic
  Identification (DPI) turned on in UniFi. It counts all traffic the
  gateway identifies, also between your own networks, so it can be more
  than what goes over the internet line.
Above the graphs, a status box shows how many UniFi devices you have
(gateways, switches, access points) and the ports on all of them: total,
used (link up) and free.

The main page (`index.html`) is an overview with a card per section
(Network, Servers, IKEA). Each section has day, month, quarter and year
pages.

## Install

On the Debian server (Debian 12 or 13):

```
su -                                   # become root (the dash matters)
curl -L https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/hardening.tar.gz | tar xz
cd UniFi-RRDtool-hardening
sh install.sh
```

No git needed: that downloads the files as one archive (`wget -qO-` works
instead of `curl -L`; on OpenBSD `ftp -o - URL | tar xzf -`). Or copy
`UniFi-RRDtool.tar.gz` over with scp and unpack it with `tar xzf`.

The installer asks for the router's address, the API key, a page title,
your internet speed and (optionally) the IKEA hub. Make the API key first
in UniFi Network under **Settings > Control Plane > Integrations**. Every
answer is checked; a wrong one is asked again.

Everything else is automatic: it installs rrdtool and Apache if they're
missing, creates the `unifi-rrd` user and folders, fetches the router's
certificate fingerprint, tests the connection, sets up cron and Apache, and
draws the first graphs. It ends with a health check. At the end it prints
the page address, e.g. `http://192.168.1.10/router/`.

**Upgrading:** download the archive again the same way (into a new or
empty folder), then run `install.sh` again. Your
settings, API key, collected data and Apache config are kept. The new
script is tested before it replaces the running one: if the test fails,
the old version keeps running. The Apache config is only written on the
first install, so your own changes stay; if the shipped one has changed,
the installer shows how to compare them.

**Changing settings:** run `install.sh --reconfigure` (only the settings it
asks about change; the rest of the file is left as it is), or edit
`/etc/unifi-rrd/unifi-rrd.conf` directly. The script checks every setting
when it starts and stops with a clear message if one is wrong.

**Internet speed:** `INTERNET_DOWN_MBIT` and `INTERNET_UP_MBIT` (0 = not set).

The Apache config allows only private (LAN) addresses, so the pages are not
public unless you change that in `/etc/apache2/conf-available/unifi-rrd.conf`.
It also refuses data files (`.json`, `.rrd`, `.state`, `.log`, backups,
temporary files) and sends security headers (no framing, no scripts, no
outside content). The graphs fill in as data arrives: the bandwidth line
needs two runs (10 minutes) before it shows anything.

## Install on OpenBSD

```
ftp -o - https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/hardening.tar.gz | tar xzf -
doas sh UniFi-RRDtool-hardening/install-openbsd.sh
```

(To move an existing installation here with its history, see *Moving to
another server*.)

(`install.sh` also works: on OpenBSD it hands over to `install-openbsd.sh`.)
It asks the same questions and then:

- installs `python3` and `rrdtool` with `pkg_add`
- creates the `_unifirrd` user, `/var/db/unifi-rrd` for the data and
  `/var/www/unifi-rrd` for the pages
- installs a cron job in `_unifirrd`'s crontab (`crontab -u _unifirrd -l`)
- **httpd:** if there is no `/etc/httpd.conf`, writes one that serves the
  pages at `/router/` and starts httpd. If you already have one, it is
  left alone, and the installer prints the two `location` blocks to paste
  into your `server` block (then `rcctl reload httpd`).

httpd can't limit by address the way Apache's `Require ip` does, so to keep
the pages on your LAN, block port 80 from outside in `pf.conf`.

Settings are in `/etc/unifi-rrd/unifi-rrd.conf`, as on Debian. Upgrade with
downloading the archive again and running the installer again.

## A collector at home and the pages on a VPS

The UniFi console, the IKEA hub, Proxmox and the virtual servers at home
are only reachable at home, but the pages can live on a VPS, at their own
address. Then two machines share the work:

- **The collector** (at home, `ROLE = collector`) reads UniFi, IKEA and
  Proxmox, its own CPU, memory, disks and temperatures, and polls the
  servers on the home LAN with dashagent (`MACHINE` lines). After each run
  it sends its data folder to the VPS with rsync over SSH. It draws no
  graphs and has no pages, and it only ever connects out.
- **The display machine** (the VPS, `ROLE = display`) receives that data,
  polls the servers on the internet itself (`MACHINE` lines), fetches the
  electricity prices, and draws every graph and page. Its Servers page
  shows itself, the collector, the Proxmox host, the servers at home, and
  the servers it polls.

Nothing at home is reachable from the internet. On the VPS, the collector
logs in as `unifi-rrd-in`, whose key can only run `rrsync` write-only into
`/var/lib/unifi-rrd/home` (no shell, no reading, no deleting). The VPS
holds no UniFi API key, IKEA token or Proxmox token. If it doesn't hear
from home, `--health` and the page footer say since when.

Both need Debian 12 or newer (rsync 3.2.4+, for `rrsync`), and the same
kind of CPU (amd64 on both, say): the collector sends the RRD files as they
are.

**Setting it up.** The example:

| Machine | Where | Role |
| --- | --- | --- |
| willow | VPS1, Debian | the display machine: `status.example.net`, polls rowan, electricity |
| rowan | VPS2, OpenBSD | a server, polled by willow |
| hazel | VM on oak, Debian | the collector: UniFi, IKEA, oak (Proxmox), holly |
| oak | home, Proxmox | read by hazel through the Proxmox API |
| holly | VM on oak, OpenBSD | a server, polled by hazel over the LAN |

As root:

1. **DNS:** an A record `status` in the example.net zone, pointing at willow.
   Behind Cloudflare's proxy: *DNS only* (grey cloud) while certbot gets
   the certificate in step 3.

2. **On hazel:** update (this also takes over willow, rowan and the prices
   from the Dashboard project), and export what willow takes over:

   ```
   curl -L https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/hardening.tar.gz | tar xz
   cd UniFi-RRDtool-hardening
   sh install.sh
   unifi-rrd.py --export /root/unifi-rrd-export.tar.gz
   scp /root/unifi-rrd-export.tar.gz root@willow:
   ```

3. **On willow:**

   ```
   curl -L https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/hardening.tar.gz | tar xz
   cd UniFi-RRDtool-hardening
   sh install.sh --display --import /root/unifi-rrd-export.tar.gz
   ```

   It asks for the web address (`status.example.net`) and offers an HTTPS
   certificate (certbot, renews by itself). `--import --display` takes the
   electricity history, rowan (its history, its `MACHINE` line and the SSH
   key it accepts: willow polls it from now on), and willow's own history
   as a polled server, which becomes its "this server" graphs (found by its
   host name). It takes no UniFi, IKEA or Proxmox keys.

4. **On hazel:** make it the collector:

   ```
   sh install.sh --collector
   ```

   It asks about Proxmox (once: oak's address and a read-only API token;
   see *Proxmox VE*), for willow's receiving login
   (`unifi-rrd-in@status.example.net`, with `:port` if SSH isn't on 22), and
   which of its servers stay with hazel: answer `none` (willow and rowan
   are willow's now; holly comes in step 6). It hands the prices to willow
   and prints a line like
   `sh install.sh --allow-collector 'ssh-ed25519 AAAA... unifi-rrd@hazel'`.

5. **On willow:** run that line, in the UniFi-RRDtool-hardening folder. Then press
   Enter on hazel: the installer tests a send, and from then on every run
   sends.

6. **On hazel:** add holly (Go builds the agent; `-b doas` on OpenBSD):

   ```
   apt install golang-go
   agent/build.sh
   agent/deploy-agent.sh -b doas -s holly -t holly admin@HOLLY-LAN-ADDRESS
   ```

7. **Finish:** on hazel, send old links on to the new address, in the
   Apache site that serves example.net, and delete the export file on both
   machines:

   ```
   Redirect permanent /router/ https://status.example.net/
   ```

   willow no longer needs the agent it ran for the Dashboard:
   `userdel _dashboard` and `rm /usr/local/bin/dashagent /etc/dashagent.conf`
   there close that login. Then remove the Dashboard on hazel (see *Moving
   from the Dashboard project*).

A server's title is the end of its `MACHINE` line (`MACHINE = vps2
ssh://... rowan` shows "rowan"); keep the id (`vps2`), or its history
starts over.

The pages fill in on willow within 5 minutes of the first send. Check with
`runuser -u unifi-rrd -- unifi-rrd.py --check` on either machine: on hazel
it also tries a send (`--dry-run`); on willow it shows when the last data
from home came, and polls rowan.

To change willow's address or hazel's target later, run the same command
with `--reconfigure` added.

### A password from the internet, none from home

On the display machine, once its site works:

    sh install.sh --protect

It asks for a user name and password, and from then on the pages need them,
except from home. Then update the collector too, so that it reports home.

- **Home's address** is kept up to date by itself: the collector sends the
  gateway's internet address (from the UniFi health report) and the /64 of
  its own IPv6 address with the data, and `home-access.py` (root, every 5
  minutes) writes them to `/etc/apache2/unifi-rrd-home.conf`. Only public
  addresses are accepted. If no report has come for an hour, home needs the
  password too. Another VLAN has another IPv6 /64, so it gets the question.
  Everyone who shares home's internet address (guests on its Wi-Fi, a VPN
  that ends at home) gets in without the password.
- **Cloudflare:** the visitor's address is read from `CF-Connecting-IP`,
  only on connections from Cloudflare's own addresses. The pages are sent
  with `Cache-Control: private, no-store`, so that Cloudflare doesn't hand
  out cached graphs; purge its cache once after turning this on.
- **Users:** `htpasswd -B /etc/apache2/unifi-rrd.htpasswd NAME`.
- The site files are backed up as `*.bak-DATE` next to the originals.
- **Bans:** 3 wrong passwords within an hour and that address is refused for
  1 hour, then 2, 4, 8, ... up to 30 days, by fail2ban (jail `unifi-rrd`,
  installed if missing; a new install leaves SSH alone). Apache does the
  refusing, not the firewall, which only sees Cloudflare. See the bans:
  `fail2ban-client status unifi-rrd`; let one in: `fail2ban-client set
  unifi-rrd unbanip ADDRESS`. fail2ban's memory of past bans is raised to
  30 days for all its jails. Each IPv6 address counts by itself, and one
  visitor can have many, so choose a long password anyway.

## A public page with live numbers (optional)

    sh install.sh --homepage example.net

puts `homepage/index.html` on another site of the same Apache (its old
`index.html` is saved in `/var/backups/unifi-rrd`) and writes
`live/now.json` there every 5 minutes. That file is public and holds only
"server 1", "server 2" and so on, whether each is up, its uptime and its
CPU, memory and disk use, and from the network whether the internet is up,
its latency, data used (whole GB), the gateway's uptime and PoE power. Not
clients, devices, ports in use, blocked flows or the current speed.
`public_status()` picks them one by one. Remove
the `PUBLIC_FILE` line from the settings to stop. The page is one file with
its font inside. Edit `homepage/index.src.html` and run `homepage/build.py`,
or edit the installed `index.html`: updates don't touch it.

## Moving to another server (e.g. from Debian to OpenBSD)

Everything moves with its history: graphs, data usage, records, settings,
the API key and tokens, and the SSH key for the other servers. The old
server's own graphs (CPU, memory, disks, network, uptime) carry on as a
monitored server named after it; its temperatures are kept in a file but
not shown, as for other servers.

On the old server (hazel), as root:

```
sh install.sh                                   # the new version (see Install); takes over from the Dashboard first
runuser -u unifi-rrd -- unifi-rrd.py --check    # VPS 1, VPS 2 and the prices should answer
rm /etc/cron.d/unifi-rrd                        # stop collecting here
unifi-rrd.py --export /root/unifi-rrd-export.tar.gz
scp /root/unifi-rrd-export.tar.gz admin@openbsd-box:
```

The archive holds the API key and the SSH key: it is readable only by
root; delete it on both servers when you're done. `--export` waits for a
running poll to finish; data collected after it stays on the old server
(stop the cron job first, as above, so there is nothing).

On the new server (OpenBSD), as root:

```
ftp -o - https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/hardening.tar.gz | tar xzf -
doas sh UniFi-RRDtool-hardening/install-openbsd.sh --import /home/admin/unifi-rrd-export.tar.gz
```

`--import` restores every RRD from its dump with the new server's own
rrdtool (so a different OS, rrdtool version or CPU doesn't matter), writes
the settings with the new data folder (`/var/db/unifi-rrd`), and leaves
out the settings that only fit the old server (`SERVER_INTERFACES`,
`SERVER_DISKS`, `DASHBOARD_DATA`: commented, not deleted). It refuses to
run into an installation that already has data or settings, so it can't
overwrite anything. The installer then goes on as an upgrade: it keeps
the imported settings and asks only about anything missing.

Then put the old server on the Servers page, so its graphs carry on (Go is
needed to build the agent):

```
pkg_add go
UniFi-RRDtool-hardening/agent/build.sh
doas UniFi-RRDtool-hardening/agent/deploy-agent.sh -s hazel -t hazel admin@hazel.lan
```

The id after `-s` must be the old server's short host name (the one
`--import` printed), so it continues the history.

**The address: status.example.net.** The installer asks for the web address
(`SITE_NAME`). With one, httpd serves the pages at the site's root
(`https://status.example.net/`), and the installer offers a free Let's
Encrypt certificate with OpenBSD's `acme-client`, renewed by root's
crontab. On the LAN the pages are also at `http://<the box's address>/`.
For that to work from outside:

1. **DNS**: an A record `status` in the example.net zone, pointing at your
   public address.
2. **Port forwarding** in UniFi (*Settings > Security > Port Forwarding*,
   or *Firewall & Security* in newer versions): TCP 80 and 443 to the
   OpenBSD box.
3. **Cloudflare** (example.net is behind it): either keep the record
   *DNS only* (grey cloud) and use the Let's Encrypt certificate, or
   proxy it (orange cloud). If you proxy it, set the record to *DNS only*
   while `acme-client` gets the first certificate, and set SSL/TLS to
   *Full (strict)*. Or skip `acme-client` and install a Cloudflare
   *Origin certificate* in the same two files
   (`/etc/ssl/status.example.net.fullchain.pem`,
   `/etc/ssl/private/status.example.net.key`), with the TLS block from
   `/etc/httpd.conf`'s example below.

Old links to `example.net/router/` can go on to the new address from
hazel's Apache, in the site that serves example.net:

```
Redirect permanent /router/ https://status.example.net/
```

The installer writes `/etc/httpd.conf` only when there is none. If you
already have one, it prints the `server` block to add. The TLS block it
writes with a certificate:

```
server "status.example.net" {
	listen on * tls port 443
	tls {
		certificate "/etc/ssl/status.example.net.fullchain.pem"
		key "/etc/ssl/private/status.example.net.key"
	}
	root "/unifi-rrd"
	directory index "index.html"
	location "*.tmp" { block return 404 }
}
```

To set or change the address later: `install-openbsd.sh --reconfigure`
(an existing `/etc/httpd.conf` is not changed; edit it and run
`rcctl reload httpd`).

When everything works, remove the old installation's files on the old
server (`/var/lib/unifi-rrd`, `/var/www/unifi-rrd`, `/etc/unifi-rrd`,
`/usr/local/bin/unifi-rrd.py`, and `a2disconf unifi-rrd`).

## Checking that it works

As root on Debian (on OpenBSD: `doas -u _unifirrd unifi-rrd.py ...`):

```
runuser -u unifi-rrd -- unifi-rrd.py --health   # exit 0 = ok, 1 = warnings, 2 = problems
runuser -u unifi-rrd -- unifi-rrd.py --check    # fetch once, print a summary, write nothing
```

`--health` reads `health.json` (written by every run) and checks that the
last run is recent, which parts are failing and since when, that every RRD
file is being updated, that the graphs are fresh, and that the API key and
settings are not readable by other users.

Each run logs to `/var/lib/unifi-rrd/unifi-rrd.log` (`/var/db/unifi-rrd` on
OpenBSD; 1 MB, 3 old files kept): files created, settings tuned, recoveries,
and every failure with its reason. API keys and tokens are never logged.

A run is split into parts (UniFi, flows, top apps, data usage, server,
IKEA, graphs, and so on). One failing part doesn't stop the others. cron
mails root only when a part starts failing or works again, not every five
minutes. The page footer only says that the last poll failed; the reason is
in the log and in `--health`, not on the page.

Run the script as the service user, not as root: as root it refuses to run
(set `UNIFI_RRD_ALLOW_ROOT=1` if you really mean it), so that files root
creates can't lock the service user out later.

## Tests

```
python3 -m unittest discover -s tests -v
```

The tests use a mocked UniFi API, a local HTTPS server with a throwaway
certificate, temporary folders and a fake rrdtool (`tests/fake_rrdtool.py`)
that can be told to fail, so they never touch a real gateway or your data.
If the real rrdtool is installed, one more test creates every RRD and draws
every graph with it.

## Server page

A **Server** page (named after the machine, e.g. "hazel") shows the machine
the dashboard runs on: a status box with uptime, CPU, memory, disk and the
hottest temperature, and graphs for

- **Uptime** in days, dropping to zero at each reboot, with the uptime now,
  the longest in the period shown and the longest ever recorded (with its
  dates). The record starts with the uptime the server has when you install.
- **CPU** use in %
- **Memory** used vs total
- **Disk space** used in % per disk
- **Network traffic** per network interface, in (solid) and out (dashed),
  with totals
- **Temperature** per sensor (CPU package, NVMe drives and so on, when the
  machine has sensors)

It works on Debian (`/proc`, `/sys`) and OpenBSD (`sysctl`, `vmstat`, `df`,
`netstat`). Physical network interfaces and real disks are found
automatically; to choose, set `SERVER_INTERFACES` (e.g. `eth0 wg0`) or
`SERVER_DISKS` (e.g. `/ /home`) in `/etc/unifi-rrd/unifi-rrd.conf`. Set
`SERVER_PAGE = 0` to turn the page off.

### Other servers, over SSH

The page becomes **Servers** when you add other machines. Each one runs
`dashagent`, a small agent (in `agent/`, from the old Dashboard project)
behind a locked-down `_dashboard` login whose SSH key can only run the
agent. Every 5 minutes unifi-rrd logs in, reads the agent's report and
shows a status box with uptime (and the longest), CPU and load, memory and
disk, a line with the services the agent watches and whether OS updates are
waiting, and graphs for uptime, CPU, memory, disk space and network
traffic. CPU use and network rates are averages over the 5 minutes between
two reports. OS updates are checked once an hour (`apt-get -s` on Debian,
`syspatch -c` on OpenBSD); the page only says whether updates are waiting,
not how many or which (`--check` shows the numbers). A server that can't be
reached is shown as offline; the reason is in the log and `--health`, not
on the page.

Add a server with the agent's deploy script (it installs the agent there,
sets up the `_dashboard` login and adds the line for you), see
[`agent/README.md`](agent/README.md):

```
agent/build.sh
agent/deploy-agent.sh -p 4022 -s vps1 -t "VPS 1" admin@willow.example.net
```

or add a line by hand to `/etc/unifi-rrd/unifi-rrd.conf`, one per server,
in the order shown:

```
MACHINE = vps1 ssh://_dashboard@willow.example.net:4022 VPS 1
MACHINE = vps2 _dashboard@rowan.example.net VPS 2
```

The SSH key, known hosts and an optional ssh `config` are in
`/var/lib/unifi-rrd/.ssh/` (`/var/db/unifi-rrd/.ssh/` on OpenBSD).
Temperatures are only shown for this machine (dashagent doesn't report
them).

With more than one machine, the Servers page starts with **Uptime, all
servers**: one line per machine with its uptime now, its longest in the
period shown and its longest ever recorded.

## Web requests per site

The Servers page has one graph, *Web requests, all sites*, with requests
per minute for every website on every server, stacked. A site that runs on
more than one server is shown once per server, as "site (server)".

- **This machine (Apache), from 2.16:** `install.sh` adds
  `conf-available/unifi-rrd-hosts.conf`, a `GlobalLog` that writes one line
  per request on every site with only two things: the site that answered and
  the name the visitor asked for (no addresses, no pages). Requests count for
  the name asked for if one of the enabled sites has it as `ServerName` or
  `ServerAlias` (or it is `SITE_NAME`), so sites that share a config or a log
  are told apart; `www.x` counts as `x`; anything else (scanners asking for
  the IP address) counts as "other".
- **This machine (Apache), without that log:** the sites are found in
  `/etc/apache2/sites-enabled` (each site's `CustomLog`, and
  `other_vhosts_access.log`, whose lines begin with the site's name).
  `install.sh` lets `unifi-rrd` read `/var/log/apache2` with an ACL (the
  `acl` package), and nothing else in the `adm` group's logs.
- **This machine (OpenBSD httpd):** `/var/www/logs/access.log`, whose lines
  begin with the site's name.
- **Other servers:** dashagent 0.10 counts the lines in httpd's
  `/var/www/logs/access.log` and sends the counts with its report. Other
  logs: `weblog /var/www/logs/other.log [domain]` in its config (only under
  `/var/www/logs` on OpenBSD; the agent's sandbox allows nothing else).
- **The collector at home** counts its own Apache and sends the counts with
  the rest of the data.

Each log is read from where the last run stopped, so each line is read only
once, and counting starts at the first run (old lines are not counted). A
rotated log is noticed and read from the start. `WEB_LOGS = off` in
`unifi-rrd.conf` turns it off; `WEB_LOGS = /path/a.log=example.com
/path/b.log` names the logs instead (with `=domain`, every line in that file
counts for that site; without it, each line begins with the site's name).
Only the counts are kept: no addresses, paths or other parts of the lines.

## Blocked packets

The Servers page has one graph, *Blocked packets, all servers*: the packets
each server's firewall dropped or rejected, per minute, stacked.

- **Debian (ufw):** reading the firewall's counters needs root, so
  `install.sh` installs `/usr/local/lib/unifi-rrd/firewall-count` and runs it
  as root from `/etc/cron.d/unifi-rrd`, a minute before each run. It adds up
  the packets counted by every filter chain whose policy is DROP (ufw's
  "deny incoming") and by every DROP or REJECT rule, for IPv4 and IPv6, and
  writes only that number to `/var/lib/unifi-rrd-firewall/blocked.json`. The
  folder is root's, so `unifi-rrd` can read the number but can't make root
  write anywhere else.
- **OpenBSD (pf), through dashagent 0.11:** a doas rule allows `_dashboard`
  exactly `pfctl -vsr`; the agent adds up the packets of the `block` rules
  (rules in anchors aren't counted) and sends only the sum.

Broadcasts are left out: on a home network they are other devices
announcing themselves (Plex, UniFi discovery, printers), not anything aimed
at the server. With ufw that is what it drops through its skip-to-policy
chains (broadcasts, NetBIOS, SMB, DHCP). With pf, block rules aimed at
broadcast addresses are skipped, so add this near the top of `pf.conf` on a
machine on a LAN:

    block drop in quick to { 255.255.255.255, (egress:broadcast) }

The counters start at zero when the rules are reloaded (`ufw reload`,
`pfctl -f`); the graph shows no value for that one run instead of a spike.

## Electricity prices (optional)

An **Electricity** page with the Swedish spot price for your price area
(SE1 to SE4) from [elprisetjustnu.se](https://www.elprisetjustnu.se/) (Nord
Pool day-ahead prices, free, no key), in öre/kWh, excl. VAT, energy tax and
grid fees:

- **Now**, **Today** (average, cheapest and dearest hour) and **Tomorrow**
  (published around 13:00)
- **Today and tomorrow**: the prices in 15-minute steps, with a line at the
  current time
- **Records**: the cheapest and dearest hour this year and since November
  2022 (hourly averages, as the market had until October 2025)
- The usual **day, month, quarter and year** graphs; the longer ones show
  each interval's lowest, average and highest price

Set it with `install.sh --reconfigure` or `ELECTRICITY_ZONE = SE1`. On the
first runs the history back to November 2022 (the oldest the service has)
is fetched 20 days per run, so the longer graphs and the records fill in
over about three hours. Each day is fetched once; the raw prices are kept
for a few days in `elpris/`, each day's cheapest and dearest hour in
`electricity-se1-days.json`.

## Moving from the Dashboard project

`install.sh` takes over from the [Dashboard](https://github.com/lindb88/Dashboard)
project when it finds `/etc/dashboard/collector.conf`: it adds a `MACHINE`
line for every `server ... ssh ...` line, copies the Dashboard collector's
SSH key and known hosts (the servers already accept that key, so nothing
changes on them) and offers its electricity price area. The graphs and
their history carry on: the RRD files are the same as when the Dashboard's
files were read. Both run side by side until you remove the Dashboard.

When the Servers and Electricity pages work (check with
`runuser -u unifi-rrd -- unifi-rrd.py --check`), remove the Dashboard, as
root:

```
systemctl disable --now dashcollector
rm /etc/systemd/system/dashcollector.service
systemctl daemon-reload
a2dissite dashboard && systemctl reload apache2     # if its site was enabled
rm -r /var/www/dashboard /etc/dashboard
rm /usr/local/bin/dashcollector /usr/local/bin/dashagent /etc/dashagent.conf
userdel -r dashboard                                # and /var/lib/dashboard with it
```

The agents on the other servers, and their `_dashboard` logins, stay: this
project uses them.

## Proxmox VE (optional)

A **Proxmox** page with the Proxmox server (or every node of a cluster) and
its virtual machines and containers. Read-only: it uses an API token that
can only look.

At the top: tables of the hosts (CPU, memory, root disk, uptime), the
guests (ID, name, VM or container, host, running or not, CPU, memory,
uptime) and the storage (used, in red from 90%). Then the graphs:

- **Host CPU**, **Host memory** (used, with the installed memory dashed) and
  **Host network** (in and out) per host
- **Guests running**: how many guests run, and how many are stopped
- **Guest CPU** (in cores, stacked), **Guest memory**, **Guest network**
  (download + upload) and **Guest disk I/O** (read + write), one colour per
  guest, with total GB for the period
- **Storage**: % used per storage

A guest that's been deleted drops out of a graph's legend once it's older
than the period shown; its history stays. Templates are left out. The
overview page gets a Proxmox card with each host, how many guests run, and
any storage that is over 90% full.

**Set up:** run `install.sh --reconfigure` (or upgrade with `install.sh`:
it asks about Proxmox once). It asks for the server's address, shows its
certificate fingerprint to compare with Proxmox (*node > System >
Certificates*), and asks for an API token. Make the token on the Proxmox
server, as root:

```
pveum user add unifi-rrd@pve --comment 'rrd graphs, read-only'
pveum acl modify / --users unifi-rrd@pve --roles PVEAuditor
pveum user token add unifi-rrd@pve graphs --privsep 0
```

`PVEAuditor` is Proxmox's read-only role. With `--privsep 0` the token has
exactly the user's rights, so it can read but never change anything. Paste
the token as `unifi-rrd@pve!graphs=<value>`. It is saved in
`/etc/unifi-rrd/proxmox.token`, readable only by root and the service user.

Settings: `PROXMOX_HOST` (port 8006 unless you give one),
`PROXMOX_TOKEN_FILE` and `PROXMOX_FINGERPRINT`. If your Proxmox uses a
certificate from a public CA (Let's Encrypt via ACME), its fingerprint
changes at every renewal: set `PROXMOX_FINGERPRINT = system` to check it
the normal way instead. Empty `PROXMOX_HOST` turns the section off and
removes its pages.

Data: one call to `/cluster/resources` per run for every host, guest and
storage, plus one `/nodes/<node>/rrddata` call per host for its network
traffic (Proxmox's own one-minute averages). Both are part of Proxmox's
documented API. Kept in `pve-*.rrd` next to the other RRDs.

## IKEA DIRIGERA (optional)

If you have an IKEA DIRIGERA hub, the dashboard can also show your IKEA
devices. It is **read-only**: after pairing, the script only ever sends
`GET /v1/devices` to the hub. It never switches or changes anything.

The installer asks for the hub's address (press Enter to skip). It then
pairs: when asked, press the action button on the bottom of the hub and
then Enter. To pair later, or again:

```
unifi-rrd.py --pair-dirigera 192.168.1.50      # as root
```

This saves a token in `/etc/unifi-rrd/dirigera.token` and adds
`DIRIGERA_HUB`, `DIRIGERA_FINGERPRINT` and `DIRIGERA_TOKEN_FILE` to the
settings. The hub has a self-signed certificate, so its fingerprint is
pinned like the router's.

The IKEA devices get their own pages, `ikea.html` (day), `ikea-month.html`,
`ikea-quarter.html` and `ikea-year.html`, reached with the **Network | IKEA**
buttons at the top. The network pages stay network-only.

What you get, for the devices you have:

- **IKEA devices table** at the top of the IKEA pages: every device with
  its room, type, state (on, off or offline) and reading (power,
  brightness, temperature, humidity, air quality, battery; a battery at 15%
  or less is red)
- **IKEA lights and plugs on**: how many are switched on over time
- **IKEA power**: watts per energy-measuring plug (such as INSPELNING),
  stacked, with a total line and the kWh used over the period
- **Temperature**, **Humidity**, **PM2.5**, **CO2** and **VOC index**: one
  line per sensor (TIMMERFLOTTE, VINDSTYRKA, ALPSTUGA and similar).
  The hub lists many products as several devices (TIMMERFLOTTE as
  temperature and humidity, GRILLPLATS as a plug and a power meter); they
  are shown as one, with the name and room chosen in the app

Graphs only appear once there is data for them. The hub's API is not an
official IKEA API (it was worked out by the community), so a hub firmware
update could change it; the UniFi graphs keep working if that happens. If
pairing times out, check that your network's MTU is 1500.

## How it works

- **Data**: one call to the integration API for the sites and clients, and
  one call to the classic `stat/device` endpoint for the WAN byte counters
  (all `wanN` ports added together), CPU, memory, uptime and PoE watts
  (added up over every port with PoE on). The API key is
  read-only. Every request checks the console's certificate against
  `FINGERPRINT`.
- **RRD** (`/var/lib/unifi-rrd/router.rrd`), 5-minute step. WAN counters are
  stored as `DERIVE` with a minimum of 0, so a gateway reboot (counters back
  to zero) leaves a short gap and no false spike. Kept: 5-minute values for 2
  days, 30-minute for 35 days, 2-hour for 100 days and daily for 2 years,
  each as average and maximum.
- **PoE** is kept in its own file, `/var/lib/unifi-rrd/poe.rrd`, with the
  same steps. The budget comes from the switch; if it reports none,
  `POE_BUDGET` at the top of the script (60 W) is used.
- **Data usage** is counted from the WAN byte counters on every run
  (`usage.rrd`, and per day in `usage-days.json`). Cloud Gateways keep no
  WAN usage history of their own (their `stat/report` usage reports are
  empty), so for the days before you installed, the script uses the only
  history they keep: Traffic Identification. That measures the clients'
  traffic as the gateway recognised it, not the WAN port, and usually sees
  only part of it (often about half: encrypted and unrecognised traffic is
  missed). So it is first compared, day by day, with what the script itself
  counted on the WAN over its first 3 full days. If the share it sees is
  steady (the highest day at most 30% above the lowest, and between 25% and
  150% overall, with or without the "Network protocols" category, which is
  often traffic inside your own network), up to a year of earlier days is
  filled in, scaled up by that share (`usage-history.rrd`) and marked `~`;
  otherwise nothing is filled in and the reason is shown. Filling in runs a
  little each run, so it can take half an hour, and starts after 3 full
  days of counting. To start data usage again, delete `usage.state`: the old files are kept as
  `*.bak-DATE` copies, not deleted. If `usage.state` is damaged, the days
  counted so far are kept and counting goes on from the next run.
- **Access points** are kept in `aps.rrd` as bytes per second per AP,
  names in `ap-names.json`. Many APs (for example the U6-LR and UAP-AC-Lite)
  report no byte totals at the top level, so the script uses a running
  total from the AP's SSIDs or uplink when there is one, and the AP's own
  live rate (`bytes-r`) otherwise.
- **PoE per port** is kept in `poe-ports.rrd`, with the port names in
  `poe-ports.json`. A port that starts giving PoE later is added to the
  file automatically (`rrdtool tune`).
- **Flows** come from the same internal endpoint the Flows page uses
  (`/v2/api/site/<site>/traffic-flows`). It is not part of UniFi's official
  API, so a UniFi Network update could change it; the other graphs keep
  working if it does. Each run counts the flows logged since the previous
  run (minus the last minute, which is still being written), one query per
  risk level. The console keeps only about a day of flows, so the RRD
  (`flows.rrd`) holds the long history.
- **Internet** (`internet.rrd`): from `stat/health` each run. If the
  gateway itself can't be reached, nothing is recorded (a gap, not "down").
- **Top apps** (`apps.rrd`): from `/v2/api/site/<site>/traffic`, the same
  internal endpoint the UniFi UI uses. The console counts traffic in
  5-minute buckets; each run reads every finished bucket not read yet (up to
  an hour after a gap), so nothing is counted twice. Lags 5 to 10 minutes.
- **Totals**: the GB figure under the bandwidth graph is the average rate
  summed over the period shown (rrdtool `TOTAL`); 1 GB = 1,000,000,000 bytes.
- **Settings** live in `/etc/unifi-rrd/unifi-rrd.conf` (`CONSOLE`,
  `FINGERPRINT`, `API_KEY_FILE`, `TITLE`, `POE_BUDGET`, and optionally
  `GRAPH_WIDTH`, `GRAPH_HEIGHT`, `RRD_FILE`, `POE_RRD_FILE`, `WEB_DIR`,
  `INTERNET_DOWN_MBIT`, `INTERNET_UP_MBIT`, `PING_TARGET`, `DIRIGERA_HUB`,
  `DASHBOARD_DATA`, server settings). The file and the API key are readable
  only by root and the `unifi-rrd` group, outside the web folder.
  `unifi-rrd.py --validate SETTING VALUE` checks a single value.
- **Security:** every request to the console checks its certificate
  against `FINGERPRINT`; there is no way to turn that off. Answers larger
  than 5 MB, redirects, and lists that don't page through correctly are
  refused. Page titles, device names and machine names are escaped on the
  pages, and the Dashboard files are read only from inside `DASHBOARD_DATA`.
- **Redraws**: day graphs every run, month every 30 minutes, quarter every 2
  hours, year every 6 hours. `unifi-rrd.py --graphs` redraws everything now.
- If a poll fails, the graphs are still redrawn (with a gap) and the
  failure is logged (see *Checking that it works*).
- **No double counting.** Flows, top apps, data usage and access points
  each continue from the last time stored in their RRD file. A run saves
  its progress only after the RRD write succeeded, so a failed write is
  retried next run, and a run that stops halfway counts nothing twice.
  State files are written to a temporary file and renamed, so a crash
  leaves the old or the new file, never half of one. After a long gap
  (more than a few hours) flows and apps start again from now instead of
  putting the whole gap into one value.
- **Several sites:** clients, counters and PoE are added up over all sites.
  The internet counts as down if any site's gateway reports it down, up if
  at least one reports it up and none down, and unknown (a gap) if a site
  can't be read.
- **Bad values** from the API (negative, not a number, out of range) are
  stored as unknown, never as zero. The WAN counters have an upper limit of
  10 Gbit/s, so a glitch can't draw a huge spike, and if the set of WAN ports
  changes (a second WAN added) one sample is skipped instead of jumping.
- **Older RRD files** are upgraded in place with `rrdtool tune` (new data
  sources, upper limits); they are never deleted or recreated.
- **HTTPS for the pages:** the pages are plain HTTP on your LAN by default.
  To use HTTPS, enable it in Apache as for any other site (`a2enmod ssl`
  and a certificate, e.g. from your own CA or Let's Encrypt); nothing in
  this project needs changing.

## Files

| File | Installed as |
| --- | --- |
| `install.sh` | (run once; not installed) |
| `install-openbsd.sh` | (run once on OpenBSD; not installed) |
| `unifi-rrd.py` | `/usr/local/bin/unifi-rrd.py` |
| `unifi-rrd.cron` | `/etc/cron.d/unifi-rrd` |
| `apache-unifi-rrd.conf` | `/etc/apache2/conf-available/unifi-rrd.conf` |
| `agent/` | built with `agent/build.sh`, installed on other servers by `agent/deploy-agent.sh` |
| `tests/` | (not installed) |

## License

MIT, see `LICENSE`.

## The demo

`demo/make_demo.py FOLDER` builds the demo: it runs the real script over a
year of invented numbers (a home, three servers, their sites and electricity
prices) and reads nothing from your network. It needs rrdtool and the DejaVu
fonts and takes a couple of minutes. The result is on the `gh-pages` branch.
