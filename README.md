# plugwatt

Local power monitoring for Tuya-based smart sockets (sold as Hombli, and under many other
brands), with a ready-made Grafana dashboard.

    sockets --LAN--> collector --push--> VictoriaMetrics <-- Grafana

- Readings come straight from the sockets over your network, every 10 seconds.
- Power, voltage, current, on/off state, and energy calculated from them.
- Dashboard: power now, energy today and this month, cost, power, voltage and current
  over time, energy per day, a table of all sockets.
- New sockets are found with one command; changed IP addresses are picked up by themselves.
- Small: about 50 MB for the collector, 65 MB for VictoriaMetrics, 300 MB for Grafana.

> Not affiliated with, endorsed by or supported by Tuya or Hombli. Product names are used
> only to say what this works with.

## Requirements

- Linux with Docker and Docker Compose, on the same network as the sockets. A VM needs a
  *bridged* network adapter, otherwise it cannot hear the sockets' broadcasts.
- Sockets paired in the Tuya Smart or Smart Life app. Sockets that use Tuya protocol
  3.1 to 3.5 should work; tested with 3.3.

## Install

    cp .env.example .env && chmod 600 .env    # fill in both passwords, PUID and PGID
    chmod 700 data && chmod 750 tls
    docker compose up -d --build

Grafana is at http://<host>:3000, user `admin`.

## Link your Tuya account

Each socket encrypts its data with its own local key, which only your Tuya account knows.
Link the account once, in one of two ways. The cloud is used only to fetch names and keys,
never for readings.

### Option A: QR code (quick, unofficial)

    docker compose run --rm collector login

Enter the user code from the app (Me > settings, top right > Account and Security >
User Code), then scan the QR code with the app and confirm.

Tuya only offers this login to apps it has registered, so this uses the public client ID
of Home Assistant's Tuya integration, as other open-source tools do. That is not
sanctioned by Tuya and may stop working at any time. If it does, use option B.

### Option B: Tuya developer account (official)

1. Create a free account at [iot.tuya.com](https://iot.tuya.com) and a cloud project
   (Smart Home), in the data center that matches your app account's region.
2. In the project, link your app account: Devices > Link App Account, then scan the code
   with the app.
3. Copy the project's Access ID and Access Secret.

Tuya's site changes often; the
[tinytuya setup guide](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys)
shows the current steps in detail. Then:

    docker compose run --rm collector login-dev --region eu \
        --api-key <ACCESS_ID> --api-secret <ACCESS_SECRET> --device-id <ANY_DEVICE_ID>

Regions: `eu`, `us`, `cn`, `in`, `sg` and a few more. Tuya's free cloud trial expires
after a while; it is only needed when you run `discover`, not for collecting.

## Add sockets

After linking, and each time you pair a new socket in the app:

    docker compose run --rm collector discover

It lists every device in the account and adds those that measure power. The running
collector picks up the changes by itself.

Then log out:

    docker compose run --rm collector logout

The saved login can control every device in your Tuya account, from anywhere, while
collecting needs only the sockets' local keys. `logout` revokes it at Tuya, so copies in
backups stop working too, and deletes it. Next time you pair a socket, run `login` again
before `discover`.

Other commands:

    docker compose run --rm collector list
    docker compose run --rm collector read      # one live reading per socket
    docker compose run --rm collector add --name Desk --id <ID> --key <LOCAL_KEY>

To stop recording a socket, set `"enabled": false` in `data/sockets.json`.

## Good to know

- `data/` holds the sockets' local keys (and your Tuya login, until you log out), and
  `tls/` the HTTPS key: keep both private. Anyone with a socket's key can switch it from
  your network.
- Pairing a socket again changes its key: run `discover` afterwards.
- Energy is calculated from the power readings, so nothing is counted while the collector
  is off. History stored in the Tuya app is not imported.
- If the database is down, readings are kept in memory and sent later.
- Set your electricity price at the top of the dashboard (the default 0.30 is a
  placeholder). Colours follow the order of the sockets, so filtering can change them.

## Move to another machine

On the old machine:

    tools/backup.sh && docker compose down

Clone this project on the new machine, copy the archive over, and run
`tools/restore.sh <archive>`. History, dashboards, login and sockets all come along.
If the user that owns the folder has a different ID there, adjust `PUID` and `PGID`
in `.env` and run `docker compose up -d`.

## Collector on a separate machine

On the database machine set `VM_BIND=0.0.0.0` and run
`docker compose up -d victoriametrics grafana`. On the other one set
`VM_URL=http://<database-host>:8428` and run `docker compose up -d --build --no-deps collector`.
Use the same `VM_PASSWORD` on both. The connection is plain HTTP, so only do this on a
network you trust.

## HTTPS

Grafana can serve HTTPS itself; `tools/tls.sh` does the certificate work. Pick one way:

**With your own CA** (company, home lab, or any CA your devices already trust):

    tools/tls.sh csr                        # key + request for this machine's name and IP
    tools/tls.sh csr grafana.home.lan 10.0.0.5   # or for the names you choose

Send `tls/pending.csr` to the CA and ask for a TLS server certificate. Then:

    tools/tls.sh import server.crt ca-chain.crt    # PEM or DER (.cer)
    tools/tls.sh import-pfx server.pfx             # or a .pfx/.p12 with key and chain

The chain file holds the intermediate certificate(s) and, if you have it, the root.

**Without a CA:**

    tools/tls.sh local-ca

This creates a private CA that can only vouch for this machine's names (so its key is
useless for any other site), and a certificate from it. Trust `tls/ca.crt` once on each
device that opens Grafana, and compare the fingerprint the command prints:

- Windows: double-click it > Install Certificate > Local Machine > Trusted Root
  Certification Authorities.
- macOS: open it in Keychain Access (System), then set it to Always Trust.
- Linux: `sudo cp ca.crt /usr/local/share/ca-certificates/plugwatt.crt && sudo update-ca-certificates`.
- Firefox uses its own list: Settings > Privacy & Security > Certificates > View
  Certificates > Authorities > Import.
- Android and iOS: install it as a CA certificate in the security settings (iOS also needs
  it switched on under General > About > Certificate Trust Settings).

**Either way:** every import is checked first (key, chain, names, expiry). Grafana is
restarted with it, and the previous certificate is put back if Grafana does not come up.
Grafana then serves `https://<name>:3000` with TLS 1.2 or newer, plain HTTP stops, and
login cookies are only sent over HTTPS.

    tools/tls.sh status      # certificate, names, days left (also shown by tools/update.sh)
    tools/tls.sh disable     # back to plain HTTP; tools/tls.sh enable switches it on again

Renew before it expires: for your CA, run `csr` and `import` again (the running
certificate keeps working meanwhile); for the private CA, run `local-ca` again (devices
keep trusting it as long as the names stay the same). For port 443 instead of 3000, set
`GRAFANA_PORT=443` in `.env` and run `docker compose up -d`.

## Updates and backups

    tools/update.sh             # which newer versions exist
    tools/update.sh apply       # back up, then rebuild and restart with the latest patches

Run `apply` every month or so: it picks up security fixes for the collector's base
image (Debian and Python). Newer versions of the other parts are never installed by
surprise; to take one:

- **VictoriaMetrics or Grafana:** change the version in `compose.yml`, then run
  `tools/update.sh apply`. Read Grafana's release notes before a new major version.
- **Python packages:** change `collector/requirements.in`, run `tools/lock.sh` (pins every
  package with a checksum), then `tools/update.sh apply`.
- **This project:** `git pull`, then `tools/update.sh apply`.

Backups on their own:

    tools/backup.sh             # writes backups/plugwatt-<date>.tar.gz
    tools/restore.sh <archive>  # also works on a new machine, after cloning this project

A backup holds the history, Grafana's settings, the socket list, the Tuya login, the TLS
files and `.env`, so it contains passwords and keys: store it as carefully as `data/`. The stack is
stopped for a few seconds while it is written. `update.sh apply` keeps every backup it
makes; delete old ones from `backups/` now and then.

## Security

What is in place:

- Readings stay on your network; the collector opens no network ports, and it never uses
  the Tuya login.
- The database and Grafana require passwords. Passwords and keys live only in `.env`,
  `data/` and `backups/`, all private to your user and ignored by Git.
- Containers run with read-only system files, no Linux privileges, and (except the
  database) as an unprivileged user.
- Every Python package is pinned and checked against its checksum when the image is built.
- With HTTPS on, TLS 1.2 or newer only, and cookies limited to HTTPS. The private CA
  can only vouch for this machine's names.
- Grafana runs with a strict content security policy, no sign-up, no anonymous access,
  and no sharing of snapshots outside your network.

What is up to you:

- **Log out after adding sockets** (see [Add sockets](#add-sockets)). Only scan a Tuya QR
  code that you started yourself: approving one starts a login for whoever made it. The
  user code alone gives no access.
- **Grafana uses plain HTTP until you set up [HTTPS](#https)**; until then, anyone able
  to watch your network can read the password. Either way, keep it off the internet.
- **Docker bypasses most host firewalls** (ufw, firewalld) for published ports. Use
  `GRAFANA_BIND` rather than a firewall rule to limit who can reach Grafana.
- **Being in the `docker` group is equivalent to root** on that machine.
- `GRAFANA_PASSWORD` is only used the first time Grafana starts. Change it later in
  Grafana itself, or with
  `docker compose exec grafana grafana cli admin reset-admin-password <new-password>`.
- **Tuya's local protocol is only as strong as the socket firmware.** Anyone with a
  socket's key, or with control of your network, can switch that socket.
- The collector needs the host network to hear the sockets' broadcasts.

To report a security problem, see [SECURITY.md](SECURITY.md).

## Metrics

All carry the labels `id` and `name`.

| Metric | Unit |
|---|---|
| `socket_power_watts` | W |
| `socket_voltage_volts` | V |
| `socket_current_amps` | A |
| `socket_switch_on` | 1 on, 0 off |
| `socket_energy_wh_total` | Wh, counter |
| `socket_up` | 1 answering, 0 not |

## Develop

Without Docker:

    python3 -m venv .venv && .venv/bin/pip install -r collector/requirements.txt
    .venv/bin/python collector/collector.py --help

The dashboard is generated: edit `tools/make_dashboard.py` and run it, or edit it in
Grafana and export it to `grafana/dashboards/power.json`.

The development environment above uses `collector/requirements.txt` as well, so it gets
the same checked packages as the image.

Every push and pull request runs `.github/workflows/check.yml`: linters, the package
audit, and a start of the whole stack. Dependabot proposes version updates monthly
and security fixes as soon as they are published.

## Licence

MIT, see [LICENSE](LICENSE). Uses [tinytuya](https://github.com/jasonacox/tinytuya),
[tuya-device-sharing-sdk](https://github.com/tuya/tuya-device-sharing-sdk),
[VictoriaMetrics](https://victoriametrics.com) and [Grafana](https://grafana.com), each
under its own licence.
