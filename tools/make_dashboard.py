"""Generates grafana/dashboards/power.json."""
import json
import pathlib

DS = {"type": "prometheus", "uid": "vm"}
SEL = '{name=~"$socket"}'
panels = []

def target(expr, legend="", ref="A", instant=False, **kw):
    return {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend,
            "instant": instant, "range": not instant, **kw}

def panel(kind, title, x, y, w, h, targets, unit=None, decimals=None, defaults=None,
          options=None, overrides=None, **extra):
    d = {"color": {"mode": "fixed", "fixedColor": "text"}, **(defaults or {})}
    if unit:
        d["unit"] = unit
    if decimals is not None:
        d["decimals"] = decimals
    panels.append({"id": len(panels) + 1, "type": kind, "title": title, "datasource": DS,
                   "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
                   "fieldConfig": {"defaults": d, "overrides": overrides or []},
                   "options": options or {}, **extra})

STAT = {"colorMode": "none", "graphMode": "none", "textMode": "value",
        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
def stat(title, x, w, expr, unit, dec, **kw):
    panel("stat", title, x, 0, w, 4, [target(expr, instant=True)], unit, dec, options=STAT, **kw)

# 0 when a socket does not answer, or when nothing was recorded for 2 minutes
UP = f"(max by (name) (last_over_time(socket_up{SEL}[2m])) or 0 * max by (name) (last_over_time(socket_up{SEL}[1d])))"
KWH = f"sum(increase(socket_energy_wh_total{SEL}[$__range])) / 1000"
stat("Power now", 0, 5, f"sum(socket_power_watts{SEL})", "suffix: W", 0)
stat("Today", 5, 5, KWH, "kwatth", 2, timeFrom="now/d", hideTimeOverride=True)
stat("This month", 10, 5, KWH, "kwatth", 1, timeFrom="now/M", hideTimeOverride=True)
stat("Cost this month", 15, 5, f"{KWH} * $price", "none", 2, timeFrom="now/M", hideTimeOverride=True)
stat("Sockets offline", 20, 4, f"count({UP} == 0) or vector(0)", "none", 0,
     defaults={"color": {"mode": "thresholds"}, "thresholds": {"mode": "absolute", "steps": [
         {"color": "text", "value": None}, {"color": "orange", "value": 1}]}})
panels[-1]["options"] = {**STAT, "colorMode": "value"}

BY_NAME = {"mode": "palette-classic"}   # distinct colors; the by-name variant repeats them
LEGEND = {"displayMode": "table", "placement": "right", "showLegend": True}
LINE = {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 0, "showPoints": "never",
        "spanNulls": 60000, "lineInterpolation": "linear"}
TIP = {"mode": "multi", "sort": "desc"}
panel("timeseries", "Power by socket", 0, 4, 24, 10,
      [target(f"avg by (name) (avg_over_time(socket_power_watts{SEL}[$__interval]))", "{{name}}")],
      "watt", 1, defaults={"color": BY_NAME, "min": 0, "custom": LINE},
      options={"legend": {**LEGEND, "calcs": ["mean", "max"]}, "tooltip": TIP})

SMALL_LEGEND = {**LEGEND, "placement": "bottom"}   # half-width panels: keep the plot wide
panel("timeseries", "Voltage by socket", 0, 14, 12, 10,
      [target(f"avg by (name) (avg_over_time(socket_voltage_volts{SEL}[$__interval]))", "{{name}}")],
      "volt", 1, defaults={"color": BY_NAME, "custom": LINE},   # no min 0: mains sits near 230 V
      options={"legend": {**SMALL_LEGEND, "calcs": ["min", "mean", "max"]}, "tooltip": TIP})
panel("timeseries", "Current by socket", 12, 14, 12, 10,
      [target(f"avg by (name) (avg_over_time(socket_current_amps{SEL}[$__interval]))", "{{name}}")],
      "amp", None, defaults={"color": BY_NAME, "min": 0, "custom": LINE},
      options={"legend": {**SMALL_LEGEND, "calcs": ["mean", "max"]}, "tooltip": TIP})

panel("timeseries", "Energy per day, last 30 days", 0, 24, 24, 9,
      # offset -1d: label each bar with the day it covers, not the day it ended
      [target(f"sum by (name) (increase(socket_energy_wh_total{SEL}[1d] offset -1d)) / 1000", "{{name}}", interval="1d")],
      "kwatth", 2, timeFrom="now-30d/d", hideTimeOverride=True,
      defaults={"color": BY_NAME, "min": 0, "custom": {
          "drawStyle": "bars", "fillOpacity": 90, "lineWidth": 0, "barAlignment": 1, "barWidthFactor": 0.7,
          "showPoints": "never", "stacking": {"mode": "normal", "group": "A"}}},
      options={"legend": {**LEGEND, "calcs": ["sum"]}, "tooltip": TIP})

cols = [("Now", f"sum by (name) (socket_power_watts{SEL})", "suffix: W", 1),
        ("Voltage", f"avg by (name) (socket_voltage_volts{SEL})", "volt", 1),
        ("Current", f"sum by (name) (socket_current_amps{SEL})", "suffix: A", 2),
        ("Last 24 h", f"sum by (name) (increase(socket_energy_wh_total{SEL}[24h])) / 1000", "suffix: kWh", 2),
        ("Last 30 days", f"sum by (name) (increase(socket_energy_wh_total{SEL}[30d])) / 1000", "suffix: kWh", 2),
        ("Cost, 30 days", f"sum by (name) (increase(socket_energy_wh_total{SEL}[30d])) / 1000 * $price", "none", 2),
        ("Online", f"{UP}", "none", 0)]
ov = []
for i, (title, _, unit, dec) in enumerate(cols):
    props = [{"id": "displayName", "value": title}, {"id": "unit", "value": unit}, {"id": "decimals", "value": dec}]
    if title == "Online":
        props.append({"id": "mappings", "value": [{"type": "value", "options": {
            "0": {"text": "No", "color": "orange"}, "1": {"text": "Yes"}}}]})
    ov.append({"matcher": {"id": "byName", "options": f"Value #{chr(65+i)}"}, "properties": props})
ov.append({"matcher": {"id": "byName", "options": "name"}, "properties": [{"id": "displayName", "value": "Socket"}]})
panel("table", "Sockets", 0, 33, 24, 10,
      [target(e, ref=chr(65+i), instant=True, format="table") for i, (_, e, _, _) in enumerate(cols)],
      overrides=ov, options={"showHeader": True, "cellHeight": "sm"},
      transformations=[{"id": "merge", "options": {}},
                       {"id": "organize", "options": {"excludeByName": {"Time": True},
                        "indexByName": {"name": 0, **{f"Value #{chr(65+i)}": i + 1 for i in range(len(cols))}}}}])

dash = {
    "uid": "plugwatt", "title": "Plugwatt", "tags": ["energy"], "schemaVersion": 41,
    "editable": True, "refresh": "10s", "time": {"from": "now-6h", "to": "now"}, "timezone": "browser",
    "graphTooltip": 1,
    "templating": {"list": [
        {"name": "socket", "label": "Socket", "type": "query", "datasource": DS, "refresh": 2,
         "query": {"query": "label_values(socket_up, name)", "refId": "v"}, "sort": 5,
         "definition": "label_values(socket_up, name)",
         "multi": True, "includeAll": True, "allValue": ".+", "current": {"text": ["All"], "value": ["$__all"]}},
        {"name": "price", "label": "Price per kWh", "type": "textbox", "query": "0.30",
         "current": {"text": "0.30", "value": "0.30"}}]},
    "panels": panels}
out = pathlib.Path(__file__).parent.parent / "grafana/dashboards/power.json"
out.write_text(json.dumps(dash, indent=2) + "\n")
