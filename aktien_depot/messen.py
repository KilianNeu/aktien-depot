"""Misst nach, ob die Urteile der Analyse stimmten: Aktie gegen ETF nach 1, 3, 6 und 12 Monaten, vor Kosten."""
import re
from datetime import datetime

import numpy as np
import pandas as pd

import ideen

MONTHS = (1, 3, 6, 12)
SETTLE = pd.Timedelta(days=3)       # Werte erst festschreiben, wenn Yahoo Zeit für Korrekturen hatte
SAME = 90                           # gleiche Aktie, gleiches Urteil: erst nach so vielen Tagen ein neuer Fall
ENOUGH = 30
GROUPS = ((0, 45, "unter 45 %"), (45, 56, "45 bis 55 %"), (56, 101, "über 55 %"))


def first_day(e, uni):
    """Erste Eröffnung nach dem Urteil. Die Uhrzeit steht in der Kennung, sonst gilt der Morgen."""
    m = re.match(r"(\d{8})-(\d{4})-", e["id"])
    when = datetime.strptime(m[1] + m[2], "%Y%m%d%H%M") if m else datetime.fromisoformat(e["datum"][:10] + "T08:10")
    return ideen.first_open(when, uni[e["aktie"]]["region"])


def growth(p, t, start):
    """Wert von 1 €, angelegt zur Eröffnung am Starttag. Dividenden werden wieder angelegt."""
    c = p["close"][t][start:].ffill()
    div = p["div"][t][start:].fillna(0).copy()
    div.iloc[0] = 0         # wer am Tag des Abschlags kauft, bekommt die Dividende nicht
    return c / p["open"][t][start] * (1 + div / c).cumprod()


def measure(entries, old, fetch, uni, etf):
    """Gibt {Kennung: Messung} zurück. Einmal festgeschriebene Punkte ändern sich nicht mehr."""
    out = dict(old)
    todo = [(e, first_day(e, uni)) for e in entries if e.get("art") == "analyse" and e.get("aktie") in uni
            and str(MONTHS[-1]) not in old.get(e["id"], {}).get("punkte", {})]
    if not todo:
        return out
    since = (pd.Timestamp(min(d for _, d in todo)) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    p = fetch(sorted({e["aktie"] for e, _ in todo} | {etf}), since, uni)
    for e, first in todo:
        t = e["aktie"]
        both = (p["open"][[t, etf]].notna() & p["close"][[t, etf]].notna()).all(axis=1)
        days = both.index[both & (both.index >= pd.Timestamp(first))]
        if not len(days):
            continue
        a, b = growth(p, t, days[0]), growth(p, etf, days[0])

        def at(day):
            x, y = a[:day].iloc[-1], b[:day].iloc[-1]
            return {"aktie": round(float(x - 1) * 100, 2), "etf": round(float(y - 1) * 100, 2),
                    "diff": round(float(x - y) * 100, 2)}

        fixed = dict(old.get(e["id"], {}).get("punkte", {}))
        for m in MONTHS:
            target = days[0] + pd.DateOffset(months=m)
            if str(m) not in fixed and a.index[-1] >= target + SETTLE:
                fixed[str(m)] = at(target)
        last = p["close"][t].last_valid_index()
        out[e["id"]] = {"start": str(days[0].date()), "stand": str(a.index[-1].date()), "jetzt": at(a.index[-1]),
                        "punkte": fixed, "kurs_fehlt": bool((a.index[-1] - last).days > 10)}
    return out


def cases(entries, mess):
    """Unabhängige Fälle: dieselbe Aktie mit demselben Urteil zählt innerhalb von 90 Tagen nur einmal."""
    last, out = {}, []
    for e in sorted((e for e in entries if e.get("art") == "analyse" and e["id"] in mess), key=lambda e: mess[e["id"]]["start"]):
        key, day = (e["aktie"], e["urteil"]), pd.Timestamp(mess[e["id"]]["start"])
        if key in last and (day - last[key]).days < SAME:
            continue
        last[key] = day
        out.append((e, mess[e["id"]]))
    return out


def summary(entries, mess):
    c = cases(entries, mess)
    rows = []
    for u in ideen.URTEILE:
        mine, r = [m for e, m in c if e["urteil"] == u], {}
        for k in MONTHS:
            d = [m["punkte"][str(k)]["diff"] for m in mine if str(k) in m["punkte"]]
            r[k] = {"n": len(d), "diff": float(np.mean(d)), "besser": sum(x > 0 for x in d)} if d else {"n": 0}
        now = [m["jetzt"]["diff"] for m in mine]
        rows.append({"urteil": u, "n": len(mine), "monate": r, "jetzt": float(np.mean(now)) if now else None})
    sure = []
    for lo, hi, name in GROUPS:
        g = [(e["chance"], m["punkte"]["6"]["diff"] > 0) for e, m in c if "6" in m["punkte"] and lo <= e.get("chance", -1) < hi]
        sure.append({"gruppe": name, "n": len(g), "gesagt": float(np.mean([x for x, _ in g])) if g else None,
                     "echt": 100 * sum(y for _, y in g) / len(g) if g else None})
    return {"urteile": rows, "sicherheit": sure, "fertig": sum("6" in m["punkte"] for _, m in c), "genug": ENOUGH}
