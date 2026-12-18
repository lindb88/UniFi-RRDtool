# UniFi-RRDtool

rrdtool graphs for a UniFi gateway, served by Apache on Debian 13 or by
httpd on OpenBSD.

One standalone Python script, run from cron every 5 minutes, reads the
gateway through the UniFi Network API, stores the values in an RRD file and
draws nine graphs:

- **Bandwidth**: WAN download and upload in bits/s, with current, average
  and peak, and the total data (GB) for the period shown
- **CPU**: total CPU usage in %
- **Memory**: used vs total
- **Clients**: wired and wireless, stacked
- **PoE**: total watts drawn from the PoE switch, with its budget as a
  dashed line and the energy (kWh) used over the period. Switches without
  PoE are skipped.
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

**Changing settings:** run `install.sh --reconfigure`, or edit
`/etc/unifi-rrd/unifi-rrd.conf` directly.

The Apache config allows only private (LAN) addresses; edit
`/etc/apache2/conf-available/unifi-rrd.conf` to change that. The graphs
fill in as data arrives: the bandwidth line needs two runs (10 minutes)
before it shows anything.

## Install on OpenBSD

On the OpenBSD server, as root (`su -` or `doas -s`):

```
pkg_add git
git clone https://github.com/lindb88/UniFi-RRDtool.git
sh UniFi-RRDtool/install-openbsd.sh
```

It asks the same three things as `install.sh`, then installs rrdtool,
python3 and the DejaVu fonts with `pkg_add`, creates the `_unifirrd` user,
keeps the data in `/var/db/unifi-rrd` and the pages in
`/var/www/htdocs/unifi-rrd`, puts the cron job in `_unifirrd`'s crontab
(`crontab -u _unifirrd -l`) and adds a `server "router.home.arpa"` block to
`/etc/httpd.conf`, then enables and reloads httpd. Use another name with
`SITE_NAME=router.example.lan sh install-openbsd.sh`, and add the name to
your local DNS or `/etc/hosts`. Settings are in the same place as on
Debian, `/etc/unifi-rrd/unifi-rrd.conf`; `--reconfigure` works the same.

httpd has no address filter like Apache's `Require ip`, so keep the site on
the LAN with pf. For example, in `/etc/pf.conf`:

```
block in proto tcp to port 80
pass in proto tcp from { 10/8 172.16/12 192.168/16 } to port 80
```

then `pfctl -f /etc/pf.conf`.

### Moving from Debian

On the old Debian server, as root, from the cloned folder (after a
`git pull`):

```
sh export-data.sh                        # writes unifi-rrd-export.tgz
scp unifi-rrd-export.tgz you@openbsd-host:
```

Then on OpenBSD:

```
sh UniFi-RRDtool/install-openbsd.sh --import ~you/unifi-rrd-export.tgz
rm ~you/unifi-rrd-export.tgz             # it holds your API key
```

The RRD files travel as XML (`rrdtool dump`/`restore`), so the history
moves even between CPUs or rrdtool versions; the settings and API key come
along, with the paths changed for OpenBSD. Stop the Debian cron job
(`rm /etc/cron.d/unifi-rrd`) once the new graphs look right, so the two
don't both poll the console. Run the import soon after the export: the gap
in between shows as a gap in the graphs.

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
| `export-data.sh` | (run on the old server when moving; not installed) |
| `openbsd-httpd.conf` | a block in `/etc/httpd.conf` (OpenBSD) |
| `unifi-rrd.py` | `/usr/local/bin/unifi-rrd.py` |
| `unifi-rrd.cron` | `/etc/cron.d/unifi-rrd` |
| `apache-unifi-rrd.conf` | `/etc/apache2/conf-available/unifi-rrd.conf` |

## License

MIT, see `LICENSE`.
