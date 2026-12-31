"""Webserver und täglicher Ablauf des Übungsdepots."""
import json
import logging
import os
import threading
import time

import numpy as np
import pandas as pd
from flask import Flask, abort, jsonify, request, send_from_directory

import data
import engine

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(data.HERE, "daten"))
INGRESS = os.environ.get("INGRESS") == "1"      # läuft hinter Home Assistant
INGRESS_IP = "172.30.32.2"
RETRY = 2 * 3600
KINDS = ("trend", "etf", "zufall")
UNI = data.universe()

log = logging.getLogger("depot")
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20_000
lock = threading.RLock()         # schützt box["d"]
refresh_lock = threading.Lock()  # höchstens ein Kursabruf gleichzeitig
box = {"d": None, "scan": None, "missing": [], "note": "", "busy": "Startet …", "ok": False,
       "loaded_for": None, "tried": 0.0, "detail": {}}


def path(name):
    return os.path.join(DATA_DIR, name)


def write(name, obj):
    with open(path(name + ".neu"), "w", encoding="utf-8") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path(name + ".neu"), path(name))


def fresh(cfg):
    return {"version": 2, "cfg": cfg, "depots": {k: engine.new_depot(cfg) for k in KINDS},
            "next_select": None, "hold": None, "paused": False, "profit": {}}


def load():
    os.makedirs(DATA_DIR, exist_ok=True)
    d = None
    if os.path.exists(path("depot.json")):
        with open(path("depot.json"), encoding="utf-8") as f:
            d = json.load(f)
        if d.get("version") != 2:       # Stand der ersten Programmversion aufheben, neu beginnen
            os.replace(path("depot.json"), path("depot-version1.json"))
            d = None
    if d:
        d["cfg"] = engine.clean_settings(d["cfg"])
    box["d"] = d or fresh(dict(engine.DEFAULTS))
    if not d:
        write("depot.json", box["d"])
    if os.path.exists(path("scan.json")):
        with open(path("scan.json"), encoding="utf-8") as f:
            box["scan"] = json.load(f)


def needed(d):
    t = {data.ETF}
    for st in d["depots"].values():
        t |= set(st["pos"]) | {o["t"] for o in st["orders"]}
    return t


def next_date(day):
    """Nächster Auswahltermin: 1. Januar oder 1. Juli, mindestens 60 Tage entfernt."""
    first = pd.Timestamp(day) + pd.Timedelta(days=60)
    for y in (first.year, first.year + 1):
        for m in (1, 7):
            if pd.Timestamp(y, m, 1) >= first:
                return f"{y}-{m:02d}-01"


def process(d, prices, today):
    """Neue Börsentage in allen drei Depots nachrechnen. Gibt False zurück, wenn gewartet wird."""
    mkt = engine.Market(prices["open"], prices["close"], prices["div"])
    last = d["depots"]["trend"]["last_day"]
    note = ""
    if last:
        odd = data.suspicious(prices, last, needed(d))
        if odd:
            d["hold"] = d["hold"] or today
            names = ", ".join(UNI[t]["name"] for t in odd)
            if (pd.Timestamp(today) - pd.Timestamp(d["hold"])).days < 3:
                box["note"] = f"Ungewöhnlicher Kurssprung bei {names}. Das Depot wartet bis zu 3 Tage auf eine Korrektur."
                return False
            note = f"Der Kurssprung bei {names} wurde nach 3 Tagen übernommen."
    d["hold"] = None
    todo = [len(mkt.dates) - 1] if last is None else [i for i, x in enumerate(mkt.dates) if x > last]
    for kind, st in d["depots"].items():
        engine.apply_splits(st, prices["splits"])
        for i in todo:
            engine.step(st, d["cfg"], mkt, i, d["paused"], data.ETF if kind == "etf" else None)
    box["note"] = note
    return True


def do_scan(day):
    """Alle Aktien laden und nach Trend sortieren."""
    box["busy"] = "Lädt Kurse aller 1.500 Aktien, das dauert einige Minuten …"
    names = [t for t in UNI if t != data.ETF]
    p = data.fetch(names, (pd.Timestamp(day) - pd.DateOffset(months=20)).strftime("%Y-%m-%d"), UNI)
    mkt = engine.Market(p["open"], p["close"], p["div"], p["volume"])
    i = len(mkt.dates) - 1
    rank, tradable = engine.ranking(mkt, i)
    place, rows = {t: n + 1 for n, t in enumerate(rank)}, {}
    for t, j in mkt.col.items():
        c = mkt.raw[:, j][np.isfinite(mkt.raw[:, j])]
        if len(c):
            rows[t] = {"price": float(c[-1]), "place": place.get(t), "trade": t in tradable,
                       "mom": float(c[-22] / c[-253] - 1) * 100 if len(c) > 252 else None,
                       "up": bool(c[-1] > c[-200:].mean()) if len(c) >= 200 else None}
    return {"day": mkt.dates[i], "rank": rank, "tradable": tradable, "rows": rows}


def do_select(d, scan):
    box["busy"] = "Prüft die Gewinne der Kandidaten …"
    limit = (pd.Timestamp(scan["day"]) - pd.Timedelta(days=60)).strftime("%Y-%m-%d")

    def profit(t):
        p = d["profit"].get(t)
        if not p or p[0] < limit or p[1] is None:
            p = d["profit"][t] = [scan["day"], data.makes_profit(t)]
        return p[1]

    sells = engine.select(d["depots"]["trend"], d["cfg"], scan["rank"], lambda t: UNI[t]["branche"], profit)
    engine.select_random(d["depots"]["zufall"], d["cfg"], scan["tradable"], sells, scan["day"])
    d["next_select"] = next_date(scan["day"])


def refresh(force=False):
    if not refresh_lock.acquire(blocking=False):
        return
    try:
        day = str(data.last_complete_day().date())
        if not force and (box["loaded_for"] == day or time.time() - box["tried"] < RETRY):
            return
        box["tried"] = time.time()
        box["busy"] = "Lädt Kurse …"
        with lock:      # auf einer Kopie rechnen: ganz oder gar nicht
            base = box["d"]
            d = json.loads(json.dumps(base))
        last = d["depots"]["trend"]["last_day"] or day
        names = {t for t in needed(d) if t in UNI}
        prices = data.fetch(names, (pd.Timestamp(last) - pd.Timedelta(days=20)).strftime("%Y-%m-%d"), UNI)
        going = process(d, prices, day)
        if not commit(base, d):
            return
        due = going and not d["paused"] and (d["next_select"] is None or day >= d["next_select"])
        old = box["scan"]
        behind = old and old["day"] < d["depots"]["trend"]["last_day"]
        if not old or (due and behind) or (pd.Timestamp(day) - pd.Timestamp(old["day"])).days >= 7:
            box["scan"] = do_scan(day)
            write("scan.json", box["scan"])
        if due:
            base, d = d, json.loads(json.dumps(d))
            do_select(d, box["scan"])
            if not commit(base, d):
                return
        box.update(loaded_for=day, ok=True, missing=prices["missing"])
        log.info("Kurse bis %s verarbeitet", d["depots"]["trend"]["last_day"])
    except Exception as e:
        log.exception("Kursabruf fehlgeschlagen")
        box.update(ok=False, note=f"Kursabruf fehlgeschlagen, neuer Versuch in 2 Stunden: {e}")
    finally:
        box["busy"] = ""
        refresh_lock.release()


def commit(base, d):
    """Übernehmen, falls inzwischen niemand etwas geändert hat. Sonst gleich noch einmal rechnen."""
    with lock:
        if box["d"] is not base:
            box.update(tried=0.0, loaded_for=None)
            return False
        box["d"] = d
        write("depot.json", d)
        return True


def change(fn):
    with lock:
        d = json.loads(json.dumps(box["d"]))
        d = fn(d) or d
        write("depot.json", d)
        box["d"] = d
    return jsonify(ok=True)


def worker():
    while True:
        refresh()
        time.sleep(60)


@app.before_request
def guard():
    if INGRESS and request.remote_addr not in (INGRESS_IP, "127.0.0.1"):
        abort(403)
    # Eigener Header: fremde Webseiten können ihn nicht unbemerkt mitschicken
    if request.method == "POST" and request.headers.get("X-Depot") != "1":
        abort(403)


@app.errorhandler(ValueError)
def bad(e):
    return jsonify(error=str(e)), 400


@app.get("/")
def index():
    return send_from_directory(data.HERE, "index.html", max_age=0)


@app.get("/health")
def health():
    return "ok"


def info(t):
    u = UNI.get(t, {})
    return {"t": t, "name": u.get("name", t), "region": u.get("region", ""), "sector": u.get("branche", "")}


@app.get("/api/status")
def status():
    d, scan = box["d"], box["scan"]
    st, rows = d["depots"]["trend"], (scan or {}).get("rows", {})
    pos = []
    for t, p in st["pos"].items():
        v = engine.worth(p)
        pos.append({**info(t), "qty": p["qty"], "value": v, "gain": v - p["cost"], "since": p["since"],
                    "pct": (v / p["cost"] - 1) * 100, "place": rows.get(t, {}).get("place")})
    pos.sort(key=lambda p: -p["value"])
    comp = {k: {"equity": s["equity"], "net": engine.after_tax(s, d["cfg"], engine.ETF_SHARE if k == "etf" else 1.0),
                "perf": s["index"] - 100, "fees": s["fees"], "taxes": s["taxes"], "count": len(s["trades"]),
                "low": min(engine.np.array([c[1] for c in s["curve"]] or [100]) /
                           engine.np.maximum.accumulate([c[1] for c in s["curve"]] or [100])) * 100 - 100}
            for k, s in d["depots"].items()}
    return jsonify(ok=box["ok"], busy=box["busy"], note=box["note"], paused=d["paused"], cfg=d["cfg"],
                   missing=[info(t)["name"] for t in box["missing"]], limits=engine.LIMITS,
                   day=st["last_day"], equity=st["equity"], cash=st["cash"], paid_in=st["paid_in"],
                   fees=st["fees"], taxes=st["taxes"], dividends=st["dividends"], pos=pos, comp=comp,
                   orders=[{**o, **info(o["t"])} for o in st["orders"]],
                   trades=[{**o, **info(o["t"])} for o in st["trades"][-200:][::-1]],
                   next_select=d["next_select"], scan_day=(scan or {}).get("day"),
                   days=[c[0] for c in st["curve"]],
                   lines={k: [c[1] for c in s["curve"]] for k, s in d["depots"].items()})


@app.get("/api/stocks")
def stocks():
    d, scan = box["d"], box["scan"] or {"rows": {}, "day": None}
    held = set(d["depots"]["trend"]["pos"])
    out = [{**info(t), **r, "held": t in held, "profit": d["profit"].get(t, [0, None])[1]}
           for t, r in scan["rows"].items()]
    out.sort(key=lambda r: (r["place"] or 9999, r["name"]))
    return jsonify(day=scan["day"], rows=out)


@app.get("/api/stock/<t>")
def stock(t):
    if t not in UNI:
        abort(404)
    today, d = str(data.last_complete_day().date()), box["d"]
    hit = box["detail"].get(t)
    if not hit or hit["for"] != today:
        p = data.fetch([t], (pd.Timestamp(today) - pd.DateOffset(months=34)).strftime("%Y-%m-%d"), UNI)
        c = p["close"][t].dropna()
        avg = c.rolling(200).mean()
        c, avg = c[-504:], avg[-504:]
        hit = {"for": today, "days": [x.strftime("%Y-%m-%d") for x in c.index],
               "price": [round(float(x), 3) for x in c],
               "avg": [None if np.isnan(x) else round(float(x), 3) for x in avg]}
        if len(box["detail"]) > 200:
            box["detail"].clear()
        box["detail"][t] = hit
    r = (box["scan"] or {"rows": {}})["rows"].get(t, {})
    profit = d["profit"].get(t, [0, None])[1]
    if profit is None:
        profit = data.makes_profit(t)
    st = d["depots"]["trend"]
    held, cfg, why = t in st["pos"], d["cfg"], ""
    if t == data.ETF:
        why = "Dient nur als Vergleich."
    elif held:
        why = next((x["why"] for x in reversed(st["trades"]) if x["t"] == t and x["side"] == "buy"
                    and "aufstocken" not in x["why"]), "")
    elif any(o["t"] == t for o in st["orders"]):
        why = "Kauf ist für den nächsten Börsentag geplant."
    elif not r.get("trade"):
        why = "Nicht handelbar: zu wenig Umsatz, zu kurze Historie oder laufende Übernahme."
    elif not r.get("place"):
        why = "Kein Aufwärtstrend."
    elif profit is False:
        why = "Die Firma macht Verlust."
    elif r["place"] > cfg["positions"]:
        why = f"Platz {r['place']} reicht nicht für die besten {cfg['positions']}."
    else:
        why = "Guter Platz, aber die Branche ist schon voll oder die Auswahl war früher."
    return jsonify(**info(t), **{k: hit[k] for k in ("days", "price", "avg")}, place=r.get("place"),
                   mom=r.get("mom"), profit=profit, held=held, why=why,
                   trades=[{"day": x["day"], "side": x["side"]} for x in st["trades"] if x["t"] == t])


@app.post("/api/pause")
def pause():
    on = bool(request.get_json().get("on"))

    def fn(d):
        d["paused"] = on
        if on:
            for s in d["depots"].values():
                s["orders"] = []
    if not on:
        box["loaded_for"], box["tried"] = None, 0.0
    return change(fn)


@app.post("/api/settings")
def settings():
    cfg = engine.clean_settings(request.get_json())

    def fn(d):      # Startkapital zählt nur bei einem Neustart
        d["cfg"] = {**cfg, "start_capital": d["cfg"]["start_capital"]}
    return change(fn)


@app.post("/api/reset")
def reset():
    cfg = engine.clean_settings(request.get_json())
    with lock:
        write("depot-vorher.json", box["d"])
        r = change(lambda d: fresh(cfg))
    box.update(loaded_for=None, tried=0.0)
    return r


@app.post("/api/refresh")
def do_refresh():
    if time.time() - box["tried"] < 60:     # Yahoo nicht mit Anfragen überhäufen
        raise ValueError("Bitte eine Minute warten")
    box.update(loaded_for=None, tried=0.0)
    return jsonify(ok=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    load()
    threading.Thread(target=worker, daemon=True).start()
    from waitress import serve
    # Ohne Home Assistant nur auf diesem Rechner erreichbar, da es keinen eigenen Login gibt
    host, port = ("0.0.0.0" if INGRESS else "127.0.0.1"), int(os.environ.get("PORT", "8099"))
    log.info("Depot läuft auf Port %s", port)
    serve(app, host=host, port=port, threads=6)
