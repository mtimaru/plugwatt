#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Local power collector for Tuya-based smart sockets (Hombli and others).

Readings come straight from the sockets over the LAN. The Tuya cloud is only
contacted by `login`, `login-dev` and `discover`, to fetch names and local keys.

  login [USER_CODE] link your Tuya Smart / Smart Life account with a QR code
  login-dev         or link it through a Tuya developer (IoT Platform) project
  logout            revoke and delete the saved login (collecting keeps working)
  discover          find sockets on the LAN and add the ones that measure power
  add               add one socket by hand
  list / read       show configured sockets / take one reading from each
  run               poll forever and push readings to VictoriaMetrics
"""
import argparse
import base64
import collections
import getpass
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.parse
import urllib.request

import tinytuya

log = logging.getLogger("collector")

DATA_DIR = os.environ.get("DATA_DIR", "./data")
VM_URL = os.environ.get("VM_URL", "http://127.0.0.1:8428").rstrip("/")
VM_AUTH = (os.environ.get("VM_USER", "plugwatt"), os.environ.get("VM_PASSWORD", ""))
INTERVAL = float(os.environ.get("POLL_INTERVAL", "10"))
PUSH_INTERVAL = float(os.environ.get("PUSH_INTERVAL", "10"))
RESCAN_INTERVAL = float(os.environ.get("RESCAN_INTERVAL", "300"))
BUFFER_LINES = int(os.environ.get("BUFFER_LINES", "200000"))  # kept if the DB is down

if urllib.parse.urlsplit(VM_URL).scheme not in ("http", "https"):
    sys.exit(f"VM_URL must start with http:// or https://, not {VM_URL!r}")

SOCKETS = os.path.join(DATA_DIR, "sockets.json")  # contains local keys: keep private
SESSION = os.path.join(DATA_DIR, "session.json")  # Tuya login: keep private
ENERGY = os.path.join(DATA_DIR, "energy.json")

# The QR login is offered only to clients Tuya has registered. These are the
# public identifiers of Home Assistant's Tuya integration: an unofficial use,
# which Tuya may block at any time. `login-dev` is the official alternative.
CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
SCHEMA = "haauthorize"

# Usual layout of a Tuya metering socket: field -> [data point, multiplier].
# `discover` replaces it with the layout Tuya publishes for the exact model.
DEFAULT_DPS = {"switch": [1, 1], "current": [18, 0.001], "power": [19, 0.1], "voltage": [20, 0.1]}
CODES = {
    "switch": "switch", "switch_1": "switch",
    "cur_current": "current", "cur_power": "power", "cur_voltage": "voltage",
}
METRICS = {
    "power": "socket_power_watts", "voltage": "socket_voltage_volts",
    "current": "socket_current_amps", "switch": "socket_switch_on",
}


# ---------------------------------------------------------------- files

def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, obj):
    """Atomic write, readable by the owner only."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- sockets

def scan():
    """Listen for Tuya broadcasts. Returns {device id: {"ip", "version"}}."""
    found = tinytuya.deviceScan(verbose=False, color=False, poll=False, byID=True)
    return {
        dev_id: {"ip": d["ip"], "version": str(d.get("version") or "3.3")}
        for dev_id, d in found.items() if d.get("ip")
    }


def connect(dev_id, cfg):
    d = tinytuya.OutletDevice(
        dev_id, cfg["ip"], cfg["key"], version=float(cfg.get("version", 3.3)))
    d.set_socketPersistent(True)
    d.set_socketTimeout(5)
    d.set_socketRetryLimit(1)
    return d


def decode(dps, layout):
    """Raw data points -> {"power": watts, "voltage": V, "current": A, "switch": 0/1}."""
    out = {}
    for field, (dp, mult) in layout.items():
        value = dps.get(str(dp))
        if value is not None:
            out[field] = round(float(value) * mult, 4)
    return out


def poll(device, layout):
    """One reading. Raises OSError if the socket did not answer with power data."""
    # Many plugs refresh their meter only when asked, so ask before reading. Firmware
    # differs in how it answers (push, empty reply, nothing), so don't wait for long.
    meter = [dp for f, (dp, _) in layout.items() if f != "switch"]
    device.updatedps(meter, nowait=True)
    device.set_socketTimeout(0.5)
    replies = [device.receive()]
    device.set_socketTimeout(5)
    replies.append(device.status())
    dps = {}
    for reply in replies:
        if isinstance(reply, dict):
            dps.update(reply.get("dps") or {})
    values = decode(dps, layout)
    if "power" not in values:
        raise OSError(next((f"{r['Error']} ({r.get('Err')})" for r in reversed(replies)
                            if isinstance(r, dict) and "Error" in r), "no power data"))
    return values


# ---------------------------------------------------------------- Tuya account

def refuse_if_linked():
    if os.path.exists(SESSION):
        sys.exit("An account is already linked. Run `logout` first, so that the old login is revoked.")


def cmd_login(args):
    import segno
    from tuya_sharing import LoginControl

    refuse_if_linked()
    args.user_code = (args.user_code or input("User code from the app: ")).strip()
    control = LoginControl()
    res = control.qr_code(CLIENT_ID, SCHEMA, args.user_code)
    if not res.get("success"):
        sys.exit(f"Tuya refused the user code: {res.get('msg', res)}")
    token = res["result"]["qrcode"]
    qr = segno.make(f"tuyaSmart--qrLogin?token={token}")
    if args.png:
        qr.save(args.png, scale=10, border=4)
        print(f"QR code saved to {args.png}")
    else:
        qr.terminal(compact=True)
    print("Scan it with the Tuya Smart / Smart Life app and confirm. Waiting...", flush=True)
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        ok, info = control.login_result(token, CLIENT_ID, args.user_code)
        if ok:
            save(SESSION, {
                "user_code": args.user_code,
                "terminal_id": info["terminal_id"],
                "endpoint": info["endpoint"],
                "token": {k: info[k] for k in
                          ("t", "uid", "expire_time", "access_token", "refresh_token")},
            })
            print("Account linked. Next: discover")
            return
        time.sleep(2)
    sys.exit("Timed out waiting for the scan. Run login again for a new code.")


def cmd_login_dev(args):
    refuse_if_linked()
    # Asked for rather than taken from the command line, which ends up in shell history.
    args.api_secret = args.api_secret or getpass.getpass("Access Secret: ")
    cloud = tinytuya.Cloud(apiRegion=args.region, apiKey=args.api_key,
                           apiSecret=args.api_secret, apiDeviceID=args.device_id)
    if cloud.error:
        sys.exit(f"Tuya refused the login: {cloud.error.get('Payload') or cloud.error}")
    devices = cloud.getdevices()
    if not isinstance(devices, list):
        sys.exit(f"Logged in, but could not list devices: {devices.get('Payload') or devices}")
    save(SESSION, {"type": "iot", "region": args.region, "api_key": args.api_key,
                   "api_secret": args.api_secret, "device_id": args.device_id})
    print(f"Account linked, {len(devices)} device(s) visible. Next: discover")


def cmd_logout(args):
    session = load(SESSION, None)
    if not session:
        print("No account linked: nothing to do.")
        return
    if session.get("type") == "iot":
        print("Deleted the developer project credentials. They remain valid at Tuya: to revoke\n"
              "them, reset the Access Secret in your project on iot.tuya.com.")
    else:
        from tuya_sharing import Manager
        manager = Manager(CLIENT_ID, session["user_code"], session["terminal_id"],
                          session["endpoint"], session["token"])
        try:
            # Same call as the library's unload(), but checked: unload() ignores HTTP errors.
            api = manager.customer_api
            api.refresh_access_token_if_need()
            res = api.post("/v1.0/m/token/terminal/expire", None,
                           {"accessToken": api.token_info.access_token,
                            "terminalId": session["terminal_id"]})
            if not (res and res.get("success")):
                raise RuntimeError(f"unexpected answer: {res}")
            print("Login revoked at Tuya: this copy, and any in backups, no longer work.")
        except Exception as e:
            if not args.force:
                sys.exit(f"Tuya did not confirm the logout ({e}). Nothing deleted; try again,\n"
                         "or use --force to delete the local copy anyway.")
            print(f"Tuya did not confirm the logout ({e}); deleting the local copy anyway.")
    os.remove(SESSION)
    print("Saved login deleted. The collector keeps running; use `login` before the next `discover`.")


def make_layout(points):
    """{dp: (status code, value description)} -> meter layout, or None without a meter."""
    layout = {}
    for dp, (code, desc) in points.items():
        field = CODES.get(code)
        if not field:
            continue
        if isinstance(desc, str):
            try:
                desc = json.loads(desc)
            except ValueError:
                desc = {}
        desc = desc if isinstance(desc, dict) else {}
        mult = 1
        if field != "switch":
            default = {"current": 0, "power": 1, "voltage": 1}[field]
            mult = 10 ** -int(desc.get("scale", default))
            if field == "current" and desc.get("unit", "mA") != "A":
                mult /= 1000
        layout[field] = [int(dp), mult]
    return layout if "power" in layout else None


def cloud_devices():
    """Devices in the linked account: [{"id", "name", "key", "layout"}], or None if not linked."""
    session = load(SESSION, None)
    if not session:
        return None
    if session.get("type") == "iot":
        cloud = tinytuya.Cloud(apiRegion=session["region"], apiKey=session["api_key"],
                               apiSecret=session["api_secret"], apiDeviceID=session["device_id"])
        devices = cloud.getdevices(include_map=True)
        if not isinstance(devices, list):
            sys.exit(f"Could not list devices: {devices.get('Payload') or devices}")
        return [{"id": d["id"], "name": d.get("name") or d["id"], "key": d.get("key", ""),
                 "layout": make_layout({dp: (m.get("code"), m.get("values"))
                                        for dp, m in (d.get("mapping") or {}).items()
                                        if str(dp).isdigit()})}
                for d in devices]

    from tuya_sharing import Manager, SharingTokenListener

    class Keep(SharingTokenListener):
        def update_token(self, token_info):
            session["token"] = token_info
            save(SESSION, session)

    manager = Manager(CLIENT_ID, session["user_code"], session["terminal_id"],
                      session["endpoint"], session["token"], Keep())
    manager.update_device_cache()
    out = []
    for d in manager.device_map.values():
        points = {dp: (item.get("status_code"), (item.get("config_item") or {}).get("valueDesc"))
                  for dp, item in (d.local_strategy or {}).items()}
        layout = make_layout(points)
        has_meter = "cur_power" in (d.status or {}) or "cur_power" in (d.status_range or {})
        if has_meter and layout is None:
            layout = dict(DEFAULT_DPS)  # meter present, but no local layout published
        out.append({"id": d.id, "name": d.name, "key": d.local_key,
                    "layout": layout if has_meter else None})
    return out


# ---------------------------------------------------------------- commands

def cmd_discover(args):
    sockets = load(SOCKETS, {})
    cloud = cloud_devices()
    if cloud is None:
        print("No account linked (see `login` or `login-dev`): only updating addresses of known sockets.\n")
    print("Scanning the network (about 20 s)...", flush=True)
    lan = scan()
    rows, seen = [], set()
    for dev in cloud or []:
        dev_id, layout = dev["id"], dev["layout"]
        seen.add(dev_id)
        if layout is None:
            rows.append((dev["name"], dev_id, lan.get(dev_id, {}).get("ip", "-"), "skipped, no power meter"))
            continue
        old = sockets.get(dev_id)
        new = {"name": dev["name"], "key": dev["key"], "dps": layout, "enabled": True,
               "ip": "", "version": "3.3"}
        if old:
            new.update({k: old[k] for k in ("enabled", "ip", "version") if k in old})
        new.update(lan.get(dev_id, {}))
        status = "new" if not old else "updated" if new != old else "unchanged"
        if dev_id not in lan:
            status += ", not seen on this network"
        sockets[dev_id] = new
        rows.append((dev["name"], dev_id, new["ip"] or "-", status))
    for dev_id, where in lan.items():
        if dev_id in seen:
            continue
        if dev_id in sockets:
            sockets[dev_id].update(where)
            rows.append((sockets[dev_id]["name"], dev_id, where["ip"], "address checked"))
        else:
            rows.append(("?", dev_id, where["ip"], "on the LAN, key unknown"))
    for row in sorted(rows, key=lambda r: r[0].lower()):
        print("{:<28.28} {:<24} {:<16} {}".format(*row))
    if args.dry_run:
        print("\nDry run: nothing saved.")
    else:
        save(SOCKETS, sockets)
        print(f"\n{len(sockets)} socket(s) configured. A running collector picks this up by itself.")
        if cloud is not None:
            print("Done adding sockets? `logout` removes the saved Tuya login, which can control\n"
                  "every device in your account. Collecting does not need it.")


def cmd_add(args):
    args.key = args.key or getpass.getpass("Local key: ")
    sockets = load(SOCKETS, {})
    where = {"ip": args.ip, "version": args.version}
    if not args.ip:
        print("Looking for the socket on the network...", flush=True)
        where = scan().get(args.id) or sys.exit("Not found on the network, pass --ip.")
    sockets[args.id] = {"name": args.name, "key": args.key, "dps": dict(DEFAULT_DPS),
                        "enabled": True, **where}
    save(SOCKETS, sockets)
    print(f"Added {args.name} at {where['ip']}")


def cmd_list(_args):
    for dev_id, s in load(SOCKETS, {}).items():
        print("{:<28.28} {:<24} {:<16} v{} {}".format(
            s["name"], dev_id, s["ip"] or "-", s["version"],
            "" if s.get("enabled", True) else "(disabled)"))


def cmd_read(_args):
    for dev_id, s in load(SOCKETS, {}).items():
        device = None
        try:
            if not s["ip"]:
                raise OSError("no address yet, run discover")
            device = connect(dev_id, s)
            v = poll(device, s["dps"])
            print(f"{s['name']:<28.28} " + "  ".join(f"{k}={x:g}" for k, x in v.items()))
        except Exception as e:
            print(f"{s['name']:<28.28} failed: {e}")
        finally:
            if device:
                device.close()


# ---------------------------------------------------------------- daemon

def esc(text):
    """Label value for the Prometheus text format; names come from the cloud, so sanitize."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return text.replace("\\", r"\\").replace('"', r'\"')


class Collector:
    def __init__(self):
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.lines = collections.deque(maxlen=BUFFER_LINES)
        self.energy = load(ENERGY, {})  # device id -> total Wh
        self.workers = {}               # device id -> (config, stop event, thread)
        self.offline = set()            # energy and offline are shared with the workers: use lock
        self.last_scan = time.time()

    def emit(self, dev_id, name, metrics, ts):
        labels = f'{{id="{dev_id}",name="{esc(name)}"}}'
        with self.lock:
            for metric, value in metrics.items():
                self.lines.append(f"{metric}{labels} {value:g} {int(ts * 1000)}"
                                  if metric != "socket_energy_wh_total"
                                  else f"{metric}{labels} {value:.4f} {int(ts * 1000)}")

    def work(self, dev_id, cfg, stop):
        """Poll one socket until told to stop."""
        device, last, name = None, None, cfg["name"]
        while not stop.is_set():
            started = time.time()
            try:
                if device is None:
                    if not cfg["ip"]:
                        raise OSError("address unknown")
                    device = connect(dev_id, cfg)
                v = poll(device, cfg["dps"])
                now = time.time()
                with self.lock:
                    if last is None or dev_id in self.offline:
                        log.info("%s: online at %s, %.1f W", name, cfg["ip"], v["power"])
                    # Integrate power over time. Skip long gaps rather than guess.
                    total = self.energy.setdefault(dev_id, 0.0)
                    if last and now - last[0] <= max(60, 3 * INTERVAL):
                        total += (v["power"] + last[1]) / 2 * (now - last[0]) / 3600
                        self.energy[dev_id] = total
                    self.offline.discard(dev_id)
                last = (now, v["power"])
                metrics = {METRICS[k]: x for k, x in v.items()}
                self.emit(dev_id, name, {**metrics, "socket_energy_wh_total": total,
                                         "socket_up": 1}, now)
            except Exception as e:
                with self.lock:
                    if dev_id not in self.offline:
                        log.warning("%s: not answering at %s: %s", name, cfg["ip"] or "-", e)
                    self.offline.add(dev_id)
                self.emit(dev_id, name, {"socket_up": 0}, time.time())
                if device:
                    device.close()
                device = None
            stop.wait(max(0.5, INTERVAL - (time.time() - started)))
        if device:
            device.close()

    def sync(self):
        """Start, restart or stop workers so that they match sockets.json."""
        try:
            wanted = {i: s for i, s in load(SOCKETS, {}).items() if s.get("enabled", True)}
        except ValueError as e:
            log.error("sockets.json is not valid JSON, keeping current sockets: %s", e)
            return
        for dev_id, (cfg, stop, thread) in list(self.workers.items()):
            if wanted.get(dev_id) != cfg:
                stop.set()
                thread.join(20)
                del self.workers[dev_id]
                with self.lock:
                    self.offline.discard(dev_id)
        for dev_id, cfg in wanted.items():
            if dev_id not in self.workers:
                stop = threading.Event()
                t = threading.Thread(target=self.work, args=(dev_id, cfg, stop), daemon=True)
                self.workers[dev_id] = (cfg, stop, t)
                t.start()

    def rescan(self):
        """A socket went quiet: check whether its address changed."""
        self.last_scan = time.time()
        lan, sockets = scan(), load(SOCKETS, {})
        changed = False
        with self.lock:
            offline = list(self.offline)
        for dev_id in offline:
            if dev_id in lan and dev_id in sockets:
                if any(sockets[dev_id].get(k) != x for k, x in lan[dev_id].items()):
                    log.info("%s: moved to %s", sockets[dev_id]["name"], lan[dev_id]["ip"])
                    sockets[dev_id].update(lan[dev_id])
                    changed = True
        if changed:
            save(SOCKETS, sockets)

    def push(self):
        """Send buffered readings. They stay buffered if the database is down."""
        while True:
            with self.lock:
                batch = [self.lines[i] for i in range(min(len(self.lines), 5000))]
            if not batch:
                return True
            req = urllib.request.Request(f"{VM_URL}/api/v1/import/prometheus",  # noqa: S310 (scheme checked at startup)
                                         data=("\n".join(batch) + "\n").encode())
            if VM_AUTH[1]:
                token = base64.b64encode(":".join(VM_AUTH).encode()).decode()
                req.add_header("Authorization", f"Basic {token}")
            try:
                urllib.request.urlopen(req, timeout=10).close()  # noqa: S310
            except OSError as e:
                return e
            with self.lock:
                sent = set(batch)
                while self.lines and self.lines[0] in sent:
                    self.lines.popleft()

    def run(self):
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: self.stop.set())
        log.info("polling every %gs, pushing to %s", INTERVAL, VM_URL)
        mtime, db_ok, saved = None, True, time.time()
        while not self.stop.is_set():
            current = os.path.getmtime(SOCKETS) if os.path.exists(SOCKETS) else 0
            if current != mtime:
                mtime = current
                self.sync()
                log.info("%d socket(s) active%s", len(self.workers),
                         "" if self.workers else ", run `discover` or `add`")
            self.stop.wait(PUSH_INTERVAL)
            result = self.push()
            if (result is True) != db_ok:
                db_ok = result is True
                log.info("database reachable again") if db_ok else \
                    log.warning("database unreachable, buffering readings: %s", result)
            if time.time() - saved >= 60:
                self.save_energy()
                saved = time.time()
            if self.offline and time.time() - self.last_scan >= RESCAN_INTERVAL:
                try:
                    self.rescan()
                except Exception as e:
                    log.warning("network scan failed: %s", e)
        for _, stop, _ in self.workers.values():
            stop.set()
        for _, _, thread in self.workers.values():
            thread.join(6)
        self.save_energy()
        self.push()

    def save_energy(self):
        with self.lock:
            energy = dict(self.energy)
        save(ENERGY, energy)


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("tinytuya").setLevel(logging.ERROR)
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("login")
    c.add_argument("user_code", nargs="?", help="asked for if left out")
    c.add_argument("--png", help="save the QR code as an image instead of printing it")
    c.add_argument("--timeout", type=int, default=180)
    c = sub.add_parser("login-dev", help="link through a Tuya IoT Platform project")
    c.add_argument("--region", required=True, help="data center: eu, us, cn, in, sg, ...")
    c.add_argument("--api-key", required=True, help="the project's Access ID")
    c.add_argument("--api-secret", help="the project's Access Secret (asked for if left out)")
    c.add_argument("--device-id", required=True, help="ID of any one of your devices")
    c = sub.add_parser("logout", help="revoke and delete the saved Tuya login")
    c.add_argument("--force", action="store_true", help="delete the local copy even if Tuya does not answer")
    c = sub.add_parser("discover")
    c.add_argument("--dry-run", action="store_true")
    c = sub.add_parser("add")
    for a in ("--name", "--id"):
        c.add_argument(a, required=True)
    c.add_argument("--key", help="the socket's local key (asked for if left out)")
    c.add_argument("--ip")
    c.add_argument("--version", default="3.3")
    for name in ("list", "read", "run"):
        sub.add_parser(name)
    args = p.parse_args()
    if args.cmd == "run":
        Collector().run()
    else:
        try:
            globals()[f"cmd_{args.cmd.replace('-', '_')}"](args)
        except PermissionError as e:
            sys.exit(f"No access to {e.filename}. Was it created by another user, such as root?")


if __name__ == "__main__":
    main()
