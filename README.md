# plugwatt

Local power monitoring for Tuya-based smart sockets (sold as Hombli, and under many other
brands), with a ready-made Grafana dashboard.

    sockets --LAN--> collector --push--> VictoriaMetrics <-- Grafana

- Readings come straight from the sockets over your network, every 10 seconds.
- Power, voltage, current, on/off state, and energy calculated from them.
- Dashboard: power now, energy today and this month, cost, energy per day, a table of all sockets.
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

    cp .env.example .env        # set GRAFANA_PASSWORD, PUID and PGID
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
collector picks up the changes by itself. Other commands:

    docker compose run --rm collector list
    docker compose run --rm collector read      # one live reading per socket
    docker compose run --rm collector add --name Desk --id <ID> --key <LOCAL_KEY>

To stop recording a socket, set `"enabled": false` in `data/sockets.json`.

## Good to know

- `data/` holds the local keys and your Tuya login. Anyone with a key can switch that
  socket from your network, so keep the folder private.
- Pairing a socket again changes its key: run `discover` afterwards.
- Energy is calculated from the power readings, so nothing is counted while the collector
  is off. History stored in the Tuya app is not imported.
- If the database is down, readings are kept in memory and sent later.
- Set your electricity price at the top of the dashboard (the default 0.30 is a
  placeholder). Colours follow the order of the sockets, so filtering can change them.

## Move to another machine

Stop it first, so that two collectors don't poll the same sockets:

    docker compose down

Copy the folder, including the hidden `.env` and `data/`. On the new machine set `PUID`
and `PGID` in `.env` to the owner of `data/`, then run `docker compose up -d --build`.
Login and sockets come along. The recorded history does not: it lives in the Docker
volume `plugwatt_vm-data`.

## Collector on a separate machine

On the database machine set `VM_BIND=0.0.0.0` and run
`docker compose up -d victoriametrics grafana`. On the other one set
`VM_URL=http://<database-host>:8428` and run `docker compose up -d --build --no-deps collector`.
VictoriaMetrics has no login, so only do this on a network you trust.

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

## Licence

MIT, see [LICENSE](LICENSE). Uses [tinytuya](https://github.com/jasonacox/tinytuya),
[tuya-device-sharing-sdk](https://github.com/tuya/tuya-device-sharing-sdk),
[VictoriaMetrics](https://victoriametrics.com) and [Grafana](https://grafana.com), each
under its own licence.
