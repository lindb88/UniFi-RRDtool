# UniFi-RRDtool

Graphs of your home network and servers, drawn with rrdtool: a UniFi
gateway, servers running Debian or OpenBSD, Proxmox, IKEA smart home devices
and Swedish electricity prices. It runs on your own machine and only reads;
it never changes anything in UniFi, Proxmox or your home.

**[See the live demo](https://lindb88.github.io/UniFi-RRDtool/)** (the real
pages, with made-up numbers)

[![The overview page of the demo](demo/overview.png)](https://lindb88.github.io/UniFi-RRDtool/)

- One Python script, run by cron every 5 minutes. No database, no extra
  Python packages, no JavaScript.
- Day, month, quarter and year for every graph, in files that never grow.
- The pages are only open to your own network until you decide otherwise.

## What it shows

| Page | Graphs | Needs |
| --- | --- | --- |
| **Network** | bandwidth, access points, data usage, CPU, memory, clients, PoE per port, blocked flows, latency, availability, top apps | a UniFi gateway |
| **Servers** | uptime, CPU, memory, disks, network and temperature of this machine; the same (except temperature) for others; web requests per site; blocked packets | nothing for this machine, a small agent on the others |
| **Proxmox** | hosts, virtual machines, containers and storage | an API token (optional) |
| **Electricity** | spot price now, today, tomorrow and since 2022, SE1 to SE4 | nothing (optional) |
| **IKEA** | lights and plugs, power, temperature, humidity, air quality | a DIRIGERA hub (optional) |

An overview page sums it all up.

## Before you start

- **A machine that is always on**, on the same network as the gateway:
  Debian 12 or 13, or OpenBSD. A small virtual machine or a Raspberry Pi is
  enough.
- **A UniFi OS console** (a Cloud Gateway, Dream Machine or similar) and an
  API key: in UniFi Network, *Settings > Control Plane > Integrations*.
- For **Top apps**: Traffic Identification turned on in UniFi.

## Install on Debian

As root (`su -`):

```
curl -L https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/main.tar.gz | tar xz
cd UniFi-RRDtool-main
sh install.sh
```

It asks for the gateway's address, the API key and a page title. IKEA,
Proxmox, electricity prices and your internet speed are optional: press
Enter to skip them, and add them later.

The rest is automatic: it installs rrdtool and Apache, creates a user of its
own (`unifi-rrd`), remembers the gateway's certificate, tests the
connection and draws the first graphs. At the end it prints the address of
the pages, such as `http://192.168.1.10/router/`.

The graphs need two runs (10 minutes) before the first lines appear.

## Install on OpenBSD

```
ftp -o - https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/main.tar.gz | tar xzf -
doas sh UniFi-RRDtool-main/install-openbsd.sh
```

It asks the same questions and uses httpd. If you already have an
`/etc/httpd.conf`, it is left alone and the installer prints what to add.
httpd can't limit the pages to your own network, so block port 80 from
outside in `pf.conf`.

If you give the pages a web address of their own, the installer offers a free
Let's Encrypt certificate.

## After the install

| To | Run, as root |
| --- | --- |
| see that everything works | `runuser -u unifi-rrd -- unifi-rrd.py --health` |
| fetch once and show the values, saving nothing | `runuser -u unifi-rrd -- unifi-rrd.py --check` |
| change the answers you gave, or add IKEA, Proxmox or prices | `sh install.sh --reconfigure` |

On OpenBSD, use `doas -u _unifirrd unifi-rrd.py ...` and
`install-openbsd.sh`.

| | Debian | OpenBSD |
| --- | --- | --- |
| Settings | `/etc/unifi-rrd/unifi-rrd.conf` | the same |
| Data and log | `/var/lib/unifi-rrd` | `/var/db/unifi-rrd` |
| Pages | `/var/www/unifi-rrd` | the same |

If something stops working, cron mails root once, and once more when it works
again. The reason is in `unifi-rrd.log` in the data folder and in `--health`.

## Update to the latest version

On Debian, as root:

```
curl -L https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/main.tar.gz | tar xz
cd UniFi-RRDtool-main
sh install.sh
```

On OpenBSD:

```
ftp -o - https://github.com/lindb88/UniFi-RRDtool/archive/refs/heads/main.tar.gz | tar xzf -
doas sh UniFi-RRDtool-main/install-openbsd.sh
```

Your settings, keys and history are kept, and it only asks about things that
are new. The new version is tested first: if the test fails, the old one keeps
running. `unifi-rrd.py --version` shows which version you have.

With two machines, update both. To update the agent on other servers, build it
and install it again, this time without `-s`:

```
agent/build.sh
agent/deploy-agent.sh admin@web.example.net
```

## Optional parts

### Other servers

Each server runs `dashagent`, a small program that is only started over SSH,
by a login that can do nothing else. It never listens on the network. On the
machine with the graphs, as root (it needs Go 1.24: `apt install golang-go`
on Debian 13, `pkg_add go` on OpenBSD):

```
agent/build.sh
agent/deploy-agent.sh -s web -t "Web server" admin@web.example.net
```

`admin` is your own login on that server. Add `-p 2222` for another SSH port,
and `-b sudo` or `-b doas` if you don't become root with `su`. The server
shows up on the Servers page after the next run. More in
[agent/README.md](agent/README.md).

### Proxmox

Make a read-only token on the Proxmox server, as root:

```
pveum user add unifi-rrd@pve --comment 'rrd graphs, read-only'
pveum acl modify / --users unifi-rrd@pve --roles PVEAuditor
pveum user token add unifi-rrd@pve graphs --privsep 0
```

The last command prints a value. Run `sh install.sh --reconfigure`, give the
server's address and paste the token as `unifi-rrd@pve!graphs=VALUE`.

### IKEA

Run `sh install.sh --reconfigure`, give the address of the DIRIGERA hub, and
press the action button under the hub when asked. If pairing times out, check
that your network's MTU is 1500.

### Electricity prices

Run `sh install.sh --reconfigure` and give your price area (SE1 to SE4). The
prices are in öre/kWh, before VAT, energy tax and grid fees, from
[elprisetjustnu.se](https://www.elprisetjustnu.se/). The history back to
November 2022 fills in over about three hours.

## A collector at home and the pages on a VPS

To reach the pages from anywhere without opening anything at home, use two
Debian machines (12 or newer, with the same kind of processor):

- **The collector**, at home, reads UniFi, IKEA, Proxmox and the servers at
  home, and sends the numbers out over SSH every 5 minutes.
- **The display**, a VPS, draws the pages. It never gets your UniFi, IKEA
  or Proxmox keys, and the collector's login there can only write to one
  folder.

1. Point a DNS name, such as `status.example.net`, at the VPS. If you use
   Cloudflare, set it to *DNS only* until the certificate is in place.

2. **On the VPS**, download as above, and then:

   ```
   sh install.sh --display
   ```

   It asks for the web address and offers a free certificate.

3. **At home**, download as above, and then:

   ```
   sh install.sh --collector
   ```

   It asks for the gateway and the rest, and then for the VPS:
   `unifi-rrd-in@status.example.net` (add `:2222` for another SSH port). It
   prints a line that starts with `sh install.sh --allow-collector` and waits.

4. **On the VPS**, run that line in the same folder. Then press Enter at home.

5. **On the VPS**, ask visitors for a password:

   ```
   sh install.sh --protect
   ```

   Until you do this, the pages are open to everyone. Your home gets in
   without the password, also when its address changes. Three wrong passwords
   within an hour give a one-hour ban, and each new ban is twice as long. If
   you use Cloudflare, purge its cache once afterwards.

Add servers at home from the collector, and servers on the internet from the
VPS.

### A small public page

`sh install.sh --homepage example.net` on the VPS puts a simple page on
another of its sites, with live numbers but no names: "server 1", "server 2",
and whether the internet at home is up. The page in `homepage/` is the
author's own, so change the title and links in the installed `index.html`.

## Security

- It only reads: from the gateway, the hub and Proxmox.
- Every connection to the gateway, the hub and Proxmox checks the
  certificate, and that can't be turned off.
- The API key and tokens are readable only by root and the service user, and
  are never logged or put on a page.
- The pages contain no scripts and load nothing from other sites. Data files
  are refused by the web server.
- On Debian, only private addresses get in, unless you give the pages a web
  address of their own (`--display`).

UniFi's flows and top apps, and everything from the IKEA hub, come from
interfaces that aren't official. An update there may break those graphs; the
others keep working.

## Remove it

On Debian, as root. This deletes the history too:

```
rm /etc/cron.d/unifi-rrd
a2disconf unifi-rrd unifi-rrd-hosts; systemctl reload apache2
rm -r /usr/local/bin/unifi-rrd.py /usr/local/lib/unifi-rrd /etc/unifi-rrd
rm -r /var/lib/unifi-rrd /var/lib/unifi-rrd-firewall /var/www/unifi-rrd
userdel unifi-rrd
```

## More

- [How it works](docs/how-it-works.md): what is measured and how, and all
  the settings
- [The agent](agent/README.md) for other servers
- Tests: `python3 -m unittest discover -s tests`. They use a pretend gateway
  and never touch a real one.
- The demo is built by `demo/make_demo.py FOLDER`, which runs the real script
  over a year of invented numbers.

MIT license, see [LICENSE](LICENSE).
