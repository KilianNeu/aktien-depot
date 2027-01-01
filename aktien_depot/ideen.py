"""Prüft die Einträge der täglichen Analyse und entscheidet, was das Depot damit macht."""
import random
from datetime import datetime, timedelta
from urllib.parse import urlparse

import engine

TEXTS = {"analyse": ("ereignis", "these", "umsatz", "lieferfaehigkeit", "zahlen", "eingepreist",
                     "gegenargument", "widerlegt_wenn"),
         "verkauf": ("grund",), "halten": ("grund",)}
URTEILE = ("kaufen", "beobachten", "nein")
OPEN = {"Europa": (9, 0), "USA": (15, 30)}


def alarm(w, day):
    """Prüft die Marken einer Beobachtung: Kurs in der Währung der Börse oder ein Termin."""
    if not isinstance(w, dict) or not set(w) & {"kurs_unter", "kurs_ueber", "termin"}:
        raise ValueError("wecker braucht kurs_unter, kurs_ueber oder termin")
    out = {}
    for k in ("kurs_unter", "kurs_ueber"):
        if k in w:
            if isinstance(w[k], bool) or not isinstance(w[k], (int, float)) or not 0 < w[k] < 1e7:
                raise ValueError(f"wecker: {k} muss eine Zahl über 0 sein")
            out[k] = float(w[k])
    if "termin" in w:
        t = datetime.strptime(str(w["termin"]), "%Y-%m-%d")
        if not 0 < (t - datetime.fromisoformat(day[:10])).days <= 370:
            raise ValueError("wecker: termin muss in den nächsten 12 Monaten liegen")
        out["termin"] = t.strftime("%Y-%m-%d")
    return out


def watches(journal, today):
    """Aktive Beobachtungen: nur das neueste Urteil je Aktie zählt, höchstens ein Jahr lang."""
    old = (datetime.fromisoformat(today) - timedelta(days=370)).strftime("%Y-%m-%d")
    last = {j["aktie"]: j for j in journal if j.get("art") in TEXTS}
    return [j for j in last.values() if j.get("urteil") == "beobachten" and j.get("wecker") and j["datum"] >= old]


def check(e, uni, etf, new=False):
    """Gibt den bereinigten Eintrag zurück oder wirft ValueError mit einer verständlichen Meldung.
    new: strenger beim Eintragen. Ältere Einträge ohne Chance und Wecker bleiben lesbar."""
    if not isinstance(e, dict) or e.get("art") not in TEXTS:
        raise ValueError("art muss analyse, verkauf oder halten sein")
    out = {"art": e["art"]}
    for k in ("id", "datum", "aktie"):
        if not isinstance(e.get(k), str) or not 1 <= len(e[k]) <= 60:
            raise ValueError(f"{k} fehlt")
        out[k] = e[k]
    if out["aktie"] not in uni or out["aktie"] == etf:
        raise ValueError(f"{out['aktie']} steht nicht in der Aktienliste")
    for k in TEXTS[e["art"]]:
        if not isinstance(e.get(k), str) or not 10 <= len(e[k].strip()) <= 1500:
            raise ValueError(f"{k} braucht 10 bis 1500 Zeichen")
        out[k] = e[k].strip()
    out["quellen"] = []
    for q in e.get("quellen") or []:
        if not isinstance(q, dict) or urlparse(str(q.get("url"))).scheme != "https":
            raise ValueError("Jede Quelle braucht titel und eine https-Adresse")
        out["quellen"].append({"titel": str(q.get("titel") or q["url"])[:200], "url": str(q["url"])[:600]})
    if e["art"] == "analyse":
        if e.get("urteil") not in URTEILE:
            raise ValueError("urteil muss kaufen, beobachten oder nein sein")
        out["urteil"] = e["urteil"]
        if new or "chance" in e:
            if type(e.get("chance")) is not int or not 5 <= e["chance"] <= 95:
                raise ValueError("chance muss eine ganze Zahl von 5 bis 95 sein")
            out["chance"] = e["chance"]
        if e["urteil"] == "kaufen":
            if e.get("anteil") not in (10, 20):
                raise ValueError("anteil muss 10 oder 20 sein")
            if len({urlparse(q["url"]).hostname for q in out["quellen"]}) < 2:
                raise ValueError("Ein Kauf braucht zwei Quellen von verschiedenen Seiten")
            out["anteil"] = e["anteil"]
        if e["urteil"] == "beobachten":
            if len(str(e.get("ausloeser") or "")) < 10:
                raise ValueError("ausloeser fehlt: worauf warten wir?")
            out["ausloeser"] = str(e["ausloeser"])[:500]
            if new or "wecker" in e:
                out["wecker"] = alarm(e.get("wecker"), out["datum"])
    return out


def stamp(text):
    """Ist das eine lesbare Zeitangabe?"""
    try:
        return bool(datetime.fromisoformat(text))
    except ValueError:
        return False


def first_open(now, region):
    """Erster Tag, dessen Eröffnung sicher nach der Entscheidung liegt (now in Berliner Zeit)."""
    h, m = OPEN[region]
    early = (now + timedelta(minutes=5)).replace(tzinfo=None) < now.replace(hour=h, minute=m, second=0, tzinfo=None)
    return (now if early else now + timedelta(days=1)).strftime("%Y-%m-%d")


def apply(d, e, uni, etf, now, facts, tradable):
    """Setzt einen geprüften Eintrag um. Ändert d und gibt (Status, Erklärung) zurück."""
    st, luck, cfg, t = d["depots"]["ideen"], d["depots"]["zufall"], d["cfg"], e["aktie"]
    first, mine = first_open(now, uni[t]["region"]), (st["pos"].get(t) or {}).get("idea")
    waiting = next((o["idea"] for o in st["orders"] if o["t"] == t and o["side"] == "buy"), None)
    if e["art"] in ("verkauf", "halten"):
        if not mine and not (waiting and e["art"] == "verkauf"):
            return "abgelehnt", "Die Aktie ist nicht im Depot."
        if e["art"] == "halten":
            st["pos"][t]["review"] = engine._months(now.strftime("%Y-%m-%d"), engine.REVIEW_MONTHS)
            return "umgesetzt", "These bestätigt, nächste Prüfung in 6 Monaten."
        planned = engine.plan_sell(st, mine or waiting, e["grund"], first)
        engine.plan_sell(luck, mine or waiting, "Verkauf gleichzeitig mit der Idee", first)
        return "umgesetzt", "Verkauf zur nächsten Eröffnung geplant." if planned else "Der geplante Kauf wurde gestrichen."
    if e["urteil"] != "kaufen":
        return e["urteil"], "Kein Kauf."
    if e["datum"][:10] < (now - timedelta(days=4)).strftime("%Y-%m-%d"):
        return "abgelehnt", "Die Analyse ist älter als 4 Tage."
    if mine or waiting:
        return "abgelehnt", "Die Aktie ist schon im Depot oder ein Kauf ist geplant."
    if not facts["ok"]:
        return "abgelehnt", facts["why"]
    eur = engine.plan_buy(st, cfg, etf, t, e["anteil"], e["id"], e["these"], first)
    if not eur:
        return "abgelehnt", f"Die Obergrenze von {cfg['ideas_max']:.0f} % für Einzelaktien ist erreicht."
    pool = [x for x in tradable if x not in luck["pos"] and x != etf]
    if pool:
        pick = random.Random(e["id"]).choice(sorted(pool))
        engine.plan_buy(luck, cfg, etf, pick, e["anteil"], e["id"], "Zufallskauf zur selben Zeit", first)
    # Vier Orders: ETF verkaufen, Aktie kaufen, Aktie verkaufen, ETF kaufen
    cost = 4 * cfg["fee"] + eur * 2 * (cfg["spread"] + cfg["etf_spread"]) / 100
    return "umgesetzt", (f"Kauf für {eur:.0f} € geplant. Hin und zurück kostet das rund {cost:.0f} € (" +
                         f"{cost / eur * 100:.1f}".replace(".", ",") + " %) vor Steuern.")
