"""Webserver und täglicher Ablauf des Übungsdepots."""
import csv
import io
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from flask import Flask, Response, abort, jsonify, request, send_from_directory

import data
import engine
import ideen
import melden
import messen
import waechter

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(data.HERE, "daten"))
INGRESS = os.environ.get("INGRESS") == "1"      # läuft hinter Home Assistant
INGRESS_IP = "172.30.32.2"
RETRY = 2 * 3600
KINDS = ("ideen", "etf", "zufall", "trend")
PARK = ("ideen", "etf", "zufall")
TAGEBUCH = os.environ.get(
    "TAGEBUCH", "https://raw.githubusercontent.com/KilianNeu/aktien-depot/ideen/tagebuch.json")
POLL = 600
WATCH = 1800
UNI = data.universe()

log = logging.getLogger("depot")
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20_000
lock = threading.RLock()         # schützt box["d"]
refresh_lock = threading.Lock()  # höchstens ein Kursabruf gleichzeitig
box = {"d": None, "scan": None, "missing": [], "note": "", "busy": "Startet …", "ok": False,
       "loaded_for": None, "tried": 0.0, "detail": {}, "polled": 0.0, "idea_note": "",
       "watch": None, "watch_lock": threading.Lock(), "mess": {"for": None, "werte": {}}, "mess_tried": 0.0,
       "tech": {"log": [], "warned": {}}, "start": None, "journal_ok": None, "checked": 0.0}


def path(name):
    return os.path.join(DATA_DIR, name)


def write(name, obj):
    with open(path(name + ".neu"), "w", encoding="utf-8") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path(name + ".neu"), path(name))


def record(kind, text, ok=True, save=True):
    """Zeile ins Technik-Protokoll."""
    (log.info if ok else log.warning)("%s: %s", kind, text)
    with melden.lock:
        melden.add(box["tech"]["log"], berlin(), kind, text, ok)
        if save:
            write("protokoll.json", box["tech"])


def warn(key, title, text):
    """Warnung in Home Assistant und aufs Handy, dieselbe höchstens einmal am Tag."""
    now, seen = berlin(), box["tech"]["warned"]
    if key in seen and now - datetime.fromisoformat(seen[key]) < pd.Timedelta(hours=24):
        return
    ok, how = melden.send(title, text, option("handy"), key)
    if ok or not INGRESS:       # sonst beim nächsten Durchgang noch einmal versuchen
        box["tech"]["warned"] = {**{k: t for k, t in seen.items() if now - datetime.fromisoformat(t) < pd.Timedelta(days=7)},
                                 key: now.isoformat()}
    record("Warnung", f"{title}: {text} {how}", False)


def fresh(cfg):
    return {"version": 3, "cfg": cfg, "depots": {k: engine.new_depot(cfg) for k in KINDS},
            "next_select": None, "hold": None, "paused": False, "profit": {},
            "journal": [], "runs": []}


def load():
    os.makedirs(DATA_DIR, exist_ok=True)
    d = None
    if os.path.exists(path("depot.json")):
        with open(path("depot.json"), encoding="utf-8") as f:
            d = json.load(f)
        if d.get("version") != 3:       # Stand älterer Programmversionen aufheben, neu beginnen
            os.replace(path("depot.json"), path(f"depot-version{d.get('version', 1)}.json"))
            d = None
    if d:
        d["cfg"] = engine.clean_settings(d["cfg"])
    box["d"] = d or fresh(dict(engine.DEFAULTS))
    if not d:
        write("depot.json", box["d"])
    if os.path.exists(path("scan.json")):
        with open(path("scan.json"), encoding="utf-8") as f:
            box["scan"] = json.load(f)
    box["watch"] = waechter.new_state(berlin())
    if os.path.exists(path("waechter.json")):
        with open(path("waechter.json"), encoding="utf-8") as f:
            box["watch"].update(json.load(f))
    box.update(mess={"for": None, "werte": {}}, tech={"log": [], "warned": {}}, mess_tried=0.0, checked=0.0,
               start=berlin(), journal_ok=berlin())
    for name, key in (("messung.json", "mess"), ("protokoll.json", "tech")):
        try:
            with open(path(name), encoding="utf-8") as f:
                box[key].update(json.load(f))
        except FileNotFoundError:
            pass
        except ValueError:      # Nebendaten dürfen den Start nie verhindern
            log.warning("%s war beschädigt und beginnt neu", name)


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
    last = d["depots"]["ideen"]["last_day"]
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
    # Nur Splits bis zum letzten verarbeiteten Tag, sonst würden sie morgen noch einmal zählen
    splits = [x for x in prices["splits"] if x[0] <= mkt.dates[-1]]
    for st in d["depots"].values():
        engine.apply_splits(st, splits)
    for i in todo:
        for kind, st in d["depots"].items():
            engine.step(st, d["cfg"], mkt, i, data.ETF, kind in PARK, d["paused"])
        if not d["paused"]:
            for idea, why in engine.exits(d["depots"]["ideen"], d["cfg"], mkt.dates[i]):
                engine.plan_sell(d["depots"]["ideen"], idea, why)
                engine.plan_sell(d["depots"]["zufall"], idea, "Verkauf gleichzeitig mit der Idee")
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

    engine.select(d["depots"]["trend"], d["cfg"], scan["rank"], lambda t: UNI[t]["branche"], profit)
    d["next_select"] = next_date(scan["day"])


def refresh(force=False):
    if not refresh_lock.acquire(blocking=False):
        return
    try:
        day = str(data.last_complete_day().date())
        if not force and (box["loaded_for"] == day or time.time() - box["tried"] < RETRY):
            return
        box["tried"] = began = time.time()
        box["busy"] = "Lädt Kurse …"
        with lock:      # auf einer Kopie rechnen: ganz oder gar nicht
            base = box["d"]
            d = json.loads(json.dumps(base))
        last = d["depots"]["ideen"]["last_day"] or day
        names = {t for t in needed(d) if t in UNI}
        prices = data.fetch(names, (pd.Timestamp(last) - pd.Timedelta(days=20)).strftime("%Y-%m-%d"), UNI)
        going = process(d, prices, day)
        if not commit(base, d):
            return
        due = going and not d["paused"] and (d["next_select"] is None or day >= d["next_select"])
        old = box["scan"]
        behind = old and old["day"] < d["depots"]["ideen"]["last_day"]
        if not old or (due and behind) or (pd.Timestamp(day) - pd.Timestamp(old["day"])).days >= 7:
            box["scan"] = do_scan(day)
            write("scan.json", box["scan"])
        if due:
            base, d = d, json.loads(json.dumps(d))
            do_select(d, box["scan"])
            if not commit(base, d):
                return
        box.update(loaded_for=day, ok=True, missing=prices["missing"])
        gone = f", ohne Kurs: {', '.join(prices['missing'])}" if prices["missing"] else ""
        record("Kurse", f"Bis {d['depots']['ideen']['last_day']} verarbeitet, "
                      f"Dauer {time.time() - began:.0f} Sekunden{gone}", not gone)
    except Exception as e:
        log.exception("Kursabruf fehlgeschlagen")
        box.update(ok=False, note=f"Kursabruf fehlgeschlagen, neuer Versuch in 2 Stunden: {e}")
        record("Kurse", f"Abruf fehlgeschlagen: {e}", False)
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


def facts(t):
    """Darf die Aktie gekauft werden? Nur harte Voraussetzungen, kein Urteil über die Idee."""
    today = data.last_complete_day()
    p = data.fetch([t], (today - pd.DateOffset(months=6)).strftime("%Y-%m-%d"), UNI)
    c = p["close"][t].dropna()
    turnover = float((p["volume"][t] * p["close"][t]).dropna()[-60:].median()) if len(c) else 0
    if not len(c) or (today - c.index[-1]).days > 7:
        return {"ok": False, "why": "Für die Aktie gibt es keinen aktuellen Kurs."}
    if turnover < engine.MIN_TURNOVER:
        return {"ok": False, "why": "Die Aktie wird zu wenig gehandelt."}
    return {"ok": True, "why": "", "price": float(c.iloc[-1])}


def read_journal():
    req = urllib.request.Request(TAGEBUCH, headers={"User-Agent": "aktien-depot", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read(5_000_001)
    if len(raw) > 5_000_000:
        raise ValueError("Das Tagebuch ist zu groß")
    return json.loads(raw)


def poll(force=False):
    """Neue Einträge der täglichen Analyse abholen und umsetzen."""
    if box["d"]["paused"] or not box["d"]["depots"]["ideen"]["last_day"] or not box["scan"] or \
            (not force and time.time() - box["polled"] < POLL) or not refresh_lock.acquire(blocking=False):
        return
    try:
        box["polled"] = time.time()
        book = read_journal()
        now = datetime.now(ZoneInfo("Europe/Berlin"))
        base = box["d"]
        d = json.loads(json.dumps(base))
        known, news = {j["id"] for j in d["journal"]}, []
        for raw in book.get("eintraege", []):
            key = str(raw.get("id") if isinstance(raw, dict) else raw)[:60]
            if key in known:
                complete(d, key, raw)
                continue
            known.add(key)
            entry = {"id": key, "seen": now.strftime("%Y-%m-%d %H:%M")}
            try:
                e = ideen.check(raw, UNI, data.ETF)
                buy = e.get("urteil") == "kaufen"
                f = facts(e["aktie"]) if buy else {"ok": True}
                status, note = ideen.apply(d, e, UNI, data.ETF, now, f, box["scan"]["tradable"])
                entry.update(e, status=status, note=note, price=f.get("price"))
            except ValueError as x:
                entry.update(art="fehler", status="ungültig", note=str(x))
            d["journal"].append(entry)
            news.append(f"{entry.get('aktie', key)}: {entry['status']}")
        d["runs"] = [{"zeit": str(r.get("zeit"))[:30], "text": str(r.get("text"))[:1500]}
                     for r in book.get("laeufe", [])[-60:] if isinstance(r, dict)]
        if d["journal"] != base["journal"] or d["runs"] != base["runs"]:
            if commit(base, d):
                record("Tagebuch", "Neue Einträge: " + ", ".join(news) if news else "Neuer Lauf eingetragen")
        if box["idea_note"]:
            record("Tagebuch", "Wieder erreichbar")
        box.update(idea_note="", journal_ok=berlin())
    except Exception as e:
        record("Tagebuch", f"Nicht abrufbar: {e}", False)
        box["idea_note"] = f"Das Analyse-Tagebuch war nicht abrufbar, neuer Versuch in 10 Minuten: {e}"
    finally:
        refresh_lock.release()


def complete(d, key, raw):
    """Chance und Wecker nachtragen, falls sie beim ersten Abholen noch fehlten. Urteile ändern sich nie."""
    j = next(j for j in d["journal"] if j["id"] == key)
    if j.get("art") == "analyse" and isinstance(raw, dict) and any(k in raw and k not in j for k in ("chance", "wecker")):
        try:
            e = ideen.check(raw, UNI, data.ETF)
            j.update({k: e[k] for k in ("chance", "wecker") if k in e and k not in j})
        except ValueError:
            pass


def judge():
    """Einmal am Tag nachmessen, wie gut die Urteile waren."""
    day = box["loaded_for"]
    if not day or box["mess"]["for"] == day or time.time() - box["mess_tried"] < RETRY:
        return
    box["mess_tried"] = time.time()
    try:
        entries = [j for j in box["d"]["journal"] if j.get("art") == "analyse"]
        new = messen.measure(entries, box["mess"]["werte"], lambda *a: data.fetch(*a, may_miss=1), UNI, data.ETF)
        box["mess"] = {"for": day, "werte": new}
        write("messung.json", box["mess"])
        record("Messung", f"{len(new)} von {len(entries)} Urteilen nachgemessen")
    except Exception as e:
        log.exception("Messung fehlgeschlagen")
        record("Messung", f"Fehlgeschlagen, neuer Versuch in 2 Stunden: {e}", False)


def checks(now):
    """Läuft alles? Gibt [(Kennung, Titel, Text)] der Probleme zurück."""
    d, st, out, up = box["d"], box["watch"], [], now - box["start"]
    if d["paused"]:
        return out
    hours, held = lambda n: pd.Timedelta(hours=n), needed(d) & set(box["missing"])
    if up > hours(3) and 9 <= now.hour < 22 and box["loaded_for"] != str(data.last_complete_day().date()):
        out.append(("kurse", "Aktien-Depot: Kurse fehlen", "Die Kurse von gestern konnten bisher nicht geladen werden. Die App versucht es weiter."))
    if held:
        out.append(("aktie:" + ",".join(sorted(held)), "Aktien-Depot: Kurs fehlt", "Kein Kurs für: " + ", ".join(UNI[t]["name"] for t in sorted(held))))
    if now - box["journal_ok"] > hours(6):
        out.append(("tagebuch", "Aktien-Depot: Tagebuch nicht erreichbar", "Seit über 6 Stunden kommen keine Analysen an."))
    seen = datetime.fromisoformat(st["checked"]) if st["checked"] else box["start"]
    if min(now - seen, up) > hours(3):
        out.append(("waechter", "Aktien-Depot: Wächter steht", "Der Wächter konnte seit über 3 Stunden nichts prüfen."))
    if box["idea_note"] or not box["scan"]:     # ohne Tagebuch wären die folgenden Meldungen falsch
        return out
    runs = [datetime.fromisoformat(r["zeit"]) for r in d["runs"] if ideen.stamp(r["zeit"])]
    started = [datetime.fromisoformat(e["zeit"]) for e in st["events"] if e["gestartet"]]
    today, mine = [r for r in runs if r.date() == now.date()], [s for s in started if s.date() == now.date()]
    if now.weekday() < 5 and (now.hour, now.minute) >= (10, 30) and up > hours(1) and len(today) <= len(mine) \
            and not (today and (not mine or min(today) < min(mine))):
        out.append((f"suche:{now.date()}", "Aktien-Depot: Suche ausgefallen", "Die tägliche Suche hat heute nichts eingetragen. Schau in Claude bei den geplanten Aufgaben nach."))
    for s in started:
        if hours(2) < now - s < hours(24) and not any(r >= s.replace(second=0) for r in runs):
            out.append((f"start:{s.isoformat()}", "Aktien-Depot: Analyse ohne Ergebnis", f"Der Wächter hat um {s:%H:%M} Uhr eine Analyse gestartet, aber es kam kein Ergebnis an."))
    return out


def check_all():
    if time.time() - box["checked"] >= POLL:
        box["checked"] = time.time()
        for key, title, text in checks(berlin()):
            warn(key, title, text)


def berlin():
    return datetime.now(ZoneInfo("Europe/Berlin")).replace(tzinfo=None, microsecond=0)


def option(name):
    """Wert aus den App-Einstellungen in Home Assistant."""
    try:
        with open(path("options.json"), encoding="utf-8") as f:
            return str(json.load(f).get(name) or "").strip()
    except (OSError, ValueError):
        return ""


def secrets():
    """Adresse und Schlüssel für Claude. Gehen nie an die Oberfläche."""
    return option("claude_adresse"), option("claude_schluessel")


def markets(extra=()):
    """Tageskurse der beobachteten Märkte und der eigenen Aktien samt laufendem Tag, dazu die Kurse in `extra`."""
    import yfinance as yf
    names = {**waechter.MARKETS, **{t: f"Deine Aktie {UNI[t]['name']}" for t in box["d"]["depots"]["ideen"]["pos"]
                                    if t in UNI and t != data.ETF}}
    raw = yf.download(list({*names, *extra}), period="6mo", auto_adjust=False, progress=False, threads=4)["Close"]
    raw.index = pd.to_datetime(raw.index).tz_localize(None).normalize()
    raw = raw[raw.index <= pd.Timestamp(berlin().date())]
    recent = raw[raw.index >= pd.Timestamp(berlin().date()) - pd.Timedelta(days=5)].ffill()
    prices = {t: float(recent[t].iloc[-1]) for t in extra if t in recent and len(recent) and pd.notna(recent[t].iloc[-1])}
    return raw[[t for t in names if t in raw]], names, prices


def start_analysis(st, text, now):
    ok, why = waechter.fire(*secrets(), text)
    last = st["events"][-1] if st["events"] else None
    if last and not last["gestartet"] and last["text"] == text:     # Wiederholung, keine neue Zeile
        st["events"].pop()
    st["events"] = (st["events"] + [{"zeit": now.isoformat(), "text": text, "gestartet": ok, "hinweis": why}])[-100:]
    record("Start", why, ok)
    return ok, why


def watch():
    """Ein Durchgang des Wächters: Schlagzeilen immer, Märkte nur werktags zur Handelszeit."""
    now = berlin()
    with box["watch_lock"]:
        st = json.loads(json.dumps(box["watch"]))
        items = waechter.headlines()
        events, seen = waechter.news_events(st, items, now), f"{len({p for p, _ in items})} Medien"
        if now.weekday() < 5 and 9 <= now.hour < 22:
            watched = [{**j, "name": UNI[j["aktie"]]["name"]} for j in ideen.watches(box["d"]["journal"], str(now.date()))]
            prices = {}
            try:
                close, names, prices = markets([j["aktie"] for j in watched])
                if len(close) and close.index[-1] == pd.Timestamp(now.date()):
                    events += waechter.market_events(close, names)
                seen += f", {int(close.iloc[-1:].notna().sum().sum())} von {len(names)} Märkten"
            except Exception as e:      # Schlagzeilen und Termine trotzdem auswerten
                record("Wächter", f"Marktkurse nicht abrufbar: {e}", False)
            events += waechter.wake_events(watched, prices, st["woken"], str(now.date()))
        st["checked"] = now.isoformat()
        for text in waechter.queue(st, events, now):
            record("Wächter", f"Verfallen, weil die Analyse einen Tag lang nicht starten konnte: {text}", False)
        keys, text = ([], "") if box["d"]["paused"] or not all(secrets()) else waechter.ready(st, now)
        if text:
            ok, why = start_analysis(st, text, now)
            waechter.settle(st, keys, ok, now)
            if not ok:
                warn("starten", "Aktien-Depot: Analyse nicht gestartet", f"{why} Neuer Versuch in etwa einer Stunde.")
        write("waechter.json", st)
        box["watch"] = st
    record("Wächter", f"Geprüft: {seen}")


def watcher():
    while True:
        try:
            watch()
        except Exception as e:
            log.exception("Wächter")
            record("Wächter", f"Durchgang abgebrochen: {e}", False)
        time.sleep(WATCH)


def worker():
    while True:
        for step in (refresh, poll, judge, check_all):
            try:
                step()
            except Exception:       # ein Fehler darf den Ablauf nie beenden
                log.exception("Ablauf: %s", step.__name__)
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


def book_value(d, x):
    """Trade mit der dazugehörigen Analyse verbinden."""
    j = next((j for j in d["journal"] if j["id"] == x.get("idea") and j.get("art") == "analyse"), None)
    return {**x, **info(x["t"]), "etf": x["t"] == data.ETF, "these": j and j["these"]}


@app.get("/api/status")
def status():
    d, scan = box["d"], box["scan"]
    st, pos = d["depots"]["ideen"], []
    for t, p in st["pos"].items():
        v = engine.worth(p)
        pos.append({**info(t), "qty": p["qty"], "value": v, "gain": v - p["cost"], "since": p["since"],
                    "pct": (v / p["cost"] - 1) * 100, "etf": t == data.ETF, "idea": p.get("idea"),
                    "review": p.get("review")})
    pos.sort(key=lambda p: (p["etf"], -p["value"]))
    comp = {}
    for k, s in d["depots"].items():
        c = np.array([c[1] for c in s["curve"]] or [100.0])
        comp[k] = {"equity": s["equity"], "net": engine.after_tax(s, d["cfg"], data.ETF), "perf": s["index"] - 100,
                   "fees": s["fees"], "slip": s["slip"], "taxes": s["taxes"], "count": len(s["trades"]),
                   "low": float((c / np.maximum.accumulate(c)).min()) * 100 - 100}
    note = " ".join(x for x in (box["note"], box["idea_note"]) if x)
    return jsonify(ok=box["ok"], busy=box["busy"], note=note, paused=d["paused"], cfg=d["cfg"],
                   missing=[info(t)["name"] for t in box["missing"]], limits=engine.LIMITS,
                   day=st["last_day"], equity=st["equity"], cash=st["cash"], paid_in=st["paid_in"],
                   fees=st["fees"], slip=st["slip"], taxes=st["taxes"], dividends=st["dividends"],
                   pos=pos, comp=comp, orders=[book_value(d, o) for o in st["orders"]],
                   trades=[{**book_value(d, x), "n": n} for n, x in enumerate(st["trades"])][-300:][::-1],
                   journal=[{**j, "mess": box["mess"]["werte"].get(j["id"]), **(info(j["aktie"]) if j.get("aktie") else {})} for j in d["journal"][-300:][::-1]],
                   watch={"connected": all(secrets()), "checked": box["watch"]["checked"],
                          "events": box["watch"]["events"][-30:][::-1],
                          "waiting": [w["text"] for w in box["watch"]["waiting"].values()],
                          "list": [{**info(j["aktie"]), "id": j["id"], "wecker": j["wecker"], "ausloeser": j["ausloeser"],
                                    "gemeldet": any(k.startswith(f"wecker:{j['id']}:") for k in box["watch"]["woken"])}
                                   for j in ideen.watches(d["journal"], str(berlin().date()))]},
                   tech=box["tech"]["log"][-60:][::-1], mess=messen.summary(d["journal"], box["mess"]["werte"]),
                   runs=d["runs"][::-1], next_select=d["next_select"], scan_day=(scan or {}).get("day"),
                   days=[c[0] for c in st["curve"]],
                   lines={k: [c[1] for c in s["curve"]] for k, s in d["depots"].items()})


def de(v, n=2):
    return "" if v is None else f"{v:.{n}f}".replace(".", ",")


@app.get("/api/tagebuch.csv")
def export():
    """Alle Käufe, Verkäufe und Analysen mit Gründen, für Excel."""
    d, out = box["d"], io.StringIO()
    w = csv.writer(out, delimiter=";")
    # Führende Zeichen entschärfen, die Excel als Formel deuten würde
    safe = lambda r: ["'" + x if isinstance(x, str) and x and x[0] in "=+-@" and not x[1:2].isdigit() else x for x in r]
    w.writerow(["Datum", "Was", "Aktie", "Kürzel", "Stück", "Kurs €", "Betrag €", "Gebühr €", "Kursabstand €",
                "Gewinn nach Gebühren €", "Gewinn %", "Steuer €", "Grund", "These", "Ereignis", "Gegenargument",
                "Widerlegt wenn", "Quellen", "Chance %", *(f"Vorsprung zum ETF nach {m} Mon. (Punkte)" for m in messen.MONTHS)])
    by = {j["id"]: j for j in d["journal"]}
    rows = []
    for x in d["depots"]["ideen"]["trades"]:
        j = by.get(x.get("idea"), {})
        rows.append([x["day"], "Kauf" if x["side"] == "buy" else "Verkauf", info(x["t"])["name"], x["t"],
                     de(x["qty"], 4), de(x["price"]), de(x["qty"] * x["price"]), de(x["fee"]), de(x["slip"]),
                     de(x.get("gain")), de(x.get("pct"), 1), de(x.get("tax")), x["why"], j.get("these", ""),
                     j.get("ereignis", ""), j.get("gegenargument", ""), j.get("widerlegt_wenn", ""),
                     " | ".join(q["url"] for q in j.get("quellen", []))])
    for j in d["journal"]:
        rows.append([j["seen"][:10], f"Analyse: {j.get('urteil') or j['art']} ({j['status']})",
                     info(j["aktie"])["name"] if j.get("aktie") else "", j.get("aktie", ""), "", "", "", "", "", "",
                     "", "", j.get("grund") or j["note"], j.get("these", ""), j.get("ereignis", ""),
                     j.get("gegenargument", ""), j.get("widerlegt_wenn", ""),
                     " | ".join(q["url"] for q in j.get("quellen", [])), j.get("chance", ""),
                     *(de(box["mess"]["werte"].get(j["id"], {}).get("punkte", {}).get(str(m), {}).get("diff"), 1)
                       for m in messen.MONTHS)])
    for r in sorted(rows, key=lambda r: r[0]):
        w.writerow(safe(r))
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=aktien-tagebuch.csv"})


@app.get("/api/stocks")
def stocks():
    d, scan = box["d"], box["scan"] or {"rows": {}, "day": None}
    held = set(d["depots"]["ideen"]["pos"])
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
    if profit is None and t != data.ETF:
        profit = data.makes_profit(t)
    st = d["depots"]["ideen"]
    return jsonify(**info(t), **{k: hit[k] for k in ("days", "price", "avg")}, place=r.get("place"),
                   mom=r.get("mom"), profit=profit, held=t in st["pos"], etf=t == data.ETF,
                   journal=[j["id"] for j in d["journal"] if j.get("aktie") == t][::-1],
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


@app.post("/api/waechter/test")
def test_watch():
    if not box["watch_lock"].acquire(timeout=90):
        raise ValueError("Der Wächter arbeitet gerade, bitte gleich noch einmal versuchen")
    try:
        now, st = berlin(), json.loads(json.dumps(box["watch"]))
        if any(now - datetime.fromisoformat(e["zeit"]) < pd.Timedelta(minutes=5) for e in st["events"]):
            raise ValueError("Bitte fünf Minuten warten")
        ok, why = start_analysis(st, "TESTLAUF: Nur die Verbindung prüfen. Nichts suchen und nichts analysieren, "
                                     "nur einen Lauf „Verbindung zum Wächter klappt“ eintragen.", now)
        write("waechter.json", st)
        box["watch"] = st
    finally:
        box["watch_lock"].release()
    return jsonify(ok=ok, note=why)


@app.post("/api/melden/test")
def test_message():
    ok, how = melden.send("Aktien-Depot: Test", "So sehen Warnungen aus.", option("handy"), "test")
    record("Testmeldung", how, ok)
    return jsonify(ok=ok, note=how)


@app.get("/api/protokoll.txt")
def protocol():
    rows = [f"{x['zeit']}  {'ok    ' if x['ok'] else 'FEHLER'}  {x['art']}: {x['text']}" +
            (f" ({x['n']}-mal, zuletzt {x['bis'][11:]})" if x["n"] > 1 else "") for x in box["tech"]["log"]]
    return Response("\n".join(rows), mimetype="text/plain",
                    headers={"Content-Disposition": "attachment; filename=aktien-protokoll.txt"})


@app.post("/api/refresh")
def do_refresh():
    if time.time() - box["tried"] < 60:     # Yahoo nicht mit Anfragen überhäufen
        raise ValueError("Bitte eine Minute warten")
    box.update(loaded_for=None, tried=0.0, polled=0.0)
    return jsonify(ok=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    load()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=watcher, daemon=True).start()
    from waitress import serve
    # Ohne Home Assistant nur auf diesem Rechner erreichbar, da es keinen eigenen Login gibt
    host, port = ("0.0.0.0" if INGRESS else "127.0.0.1"), int(os.environ.get("PORT", "8099"))
    log.info("Depot läuft auf Port %s", port)
    serve(app, host=host, port=port, threads=6)
