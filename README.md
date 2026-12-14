# UniFi-RRDtool

rrdtool graphs for a UniFi gateway, served by Apache on Debian 13 or by
httpd on OpenBSD.

One standalone Python script, run from cron every 5 minutes, reads the
gateway through the UniFi Network API, stores the values in an RRD file and
draws nine graphs:

- **Bandwidth**: WAN download and upload in bits/s, with current, average
  and peak, and the total data (GB) for the period shown
  If you tell it your internet speed (the installer asks, e.g. `250/250`),
  the graph also shows your line's limit as a dashed line and how much of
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
- **Internet latency**: ping time to the internet as UniFi measures it (ms),
  with average and peak
- **Internet availability**: green while the internet is up, red while it's
  down, with availability % and UniFi's count of connection drops for the
  period
- **Top apps**: traffic by category (Streaming, Web, Social, Games, Calls &
  messaging, File transfer/P2P, Network protocols, Unknown, Other), stacked,
  with average bits/s and total GB per category. Needs Traffic
  Identification (DPI) turned on in UniFi.

Above the graphs, a status box shows how many UniFi devices you have
(gateways, switches, access points) and the ports on all of them: total,
used (link up) and free.

The main page (`index.html`) shows the last day. It links to the month,
quarter and year pages.

## Install

On the Debian server:

```
git clone https://github.com/lindb88/UniFi-RRDtool.git
su -                                   # become root (the dash matters)
sh /home/YOU/UniFi-RRDtool/install.sh  # the folder you cloned into
```

The installer asks three things: the router's address, the API key and a
page title. Make the API key first in UniFi Network under
**Settings > Control Plane > Integrations**.

Everything else is automatic: it installs rrdtool and Apache if they're
missing, creates the `unifi-rrd` user and folders, fetches the router's
certificate fingerprint, tests the connection, sets up cron and Apache, and
draws the first graphs. At the end it prints the page address, e.g.
`http://192.168.1.10/router/`.

**Upgrading:** `git pull` in the folder, then run `install.sh` again. Your
settings, API key, collected data and Apache config are kept: the
Apache config is only written on the first install, so your own changes
to it stay.

**Internet speed:** set `INTERNET_DOWN_MBIT` and `INTERNET_UP_MBIT` in
`/etc/unifi-rrd/unifi-rrd.conf` (0 = not set), or run `install.sh
--reconfigure`.

**Changing settings:** run `install.sh --reconfigure`, or edit
`/etc/unifi-rrd/unifi-rrd.conf` directly.

The Apache config allows only private (LAN) addresses; edit
`/etc/apache2/conf-available/unifi-rrd.conf` to change that. The graphs
fill in as data arrives: the bandwidth line needs two runs (10 minutes)
before it shows anything.

## Install on OpenBSD

```
git clone https://github.com/lindb88/UniFi-RRDtool.git
doas sh UniFi-RRDtool/install-openbsd.sh
```

(`install.sh` also works: on OpenBSD it hands over to `install-openbsd.sh`.)
It asks the same three questions and then:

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
`git pull` and running the installer again.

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

What you get, for the devices you have:

- **IKEA devices table** at the top of each page: every device with its
  room, type, state (on, off or offline), reading (power, brightness,
  temperature, humidity, air quality) and battery (red at 15% or less)
- **IKEA lights and plugs on**: how many are switched on over time
- **IKEA power**: watts per energy-measuring plug (such as INSPELNING),
  stacked, with a total line and the kWh used over the period
- **Temperature**, **Humidity**, **PM2.5**, **CO2** and **VOC index**: one
  line per sensor (TIMMERFLOTTE, VINDSTYRKA, ALPSTUGA and similar)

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
  traffic as the gateway recognised it, not the WAN port, so it is first
  compared with what the script itself has counted over its first full day
  (the same hours on both sides). If the two are within 80–125% of each other, up to a year of earlier days is filled
  in, scaled by their ratio (`usage-history.rrd`); otherwise nothing is
  filled in and the reason is shown. Filling in runs a little each run, so
  it can take half an hour, and starts after a full day of counting. To redo it, delete `usage.state`.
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
  `GRAPH_WIDTH`, `GRAPH_HEIGHT`, `RRD_FILE`, `POE_RRD_FILE`, `WEB_DIR`).
- **Redraws**: day graphs every run, month every 30 minutes, quarter every 2
  hours, year every 6 hours. `unifi-rrd.py --graphs` redraws everything now.
- If a poll fails, the graphs are still redrawn (with a gap), the page
  footer says what went wrong, and cron mails the error to root.

## Files

| File | Installed as |
| --- | --- |
| `install.sh` | (run once; not installed) |
| `install-openbsd.sh` | (run once on OpenBSD; not installed) |
| `unifi-rrd.py` | `/usr/local/bin/unifi-rrd.py` |
| `unifi-rrd.cron` | `/etc/cron.d/unifi-rrd` |
| `apache-unifi-rrd.conf` | `/etc/apache2/conf-available/unifi-rrd.conf` |

## License

MIT, see `LICENSE`.
