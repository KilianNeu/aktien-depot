"""Hilfe für die tägliche Suche: auffällige Kursreaktionen und Stand der offenen Ideen.

Aufruf: python werkzeug/signale.py [tagebuch.json]
"""
import json
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "aktien_depot"))
import data  # noqa: E402


def main():
    uni, today = data.universe(), data.last_complete_day()
    names = [t for t in uni if t != data.ETF]
    p = data.fetch(names, (today - pd.DateOffset(months=14)).strftime("%Y-%m-%d"), uni)
    c = p["close"]
    c = c[c.notna().sum(axis=1) > 300]
    r = c.ffill(limit=5).pct_change(fill_method=None)
    region = pd.Series({t: uni[t]["region"] for t in c})
    x = r.copy()
    for g in region.unique():
        cols = region.index[region == g]
        x[cols] = r[cols].sub(r[cols].median(axis=1), axis=0)
    z = x / x.rolling(120, min_periods=60).std().shift(1)
    v = p["volume"].reindex(c.index)
    vr = v / v.rolling(60, min_periods=30).median().shift(1)
    turnover = (v * c).rolling(60, min_periods=30).median()
    s200 = c.ffill().rolling(200, min_periods=150).mean()
    print("Letzter Börsentag:", c.index[-1].date())
    hits = []
    for d in c.index[-2:]:
        for t in c:
            if z.at[d, t] > 3 and vr.at[d, t] > 2 and turnover.at[d, t] > 1e6 or z.at[d, t] < -5 and vr.at[d, t] > 3:
                hits.append((d.date(), t, x.at[d, t] * 100, vr.at[d, t], c.at[d, t] > s200.at[d, t]))
    print(f"\nAuffällige Reaktionen der letzten zwei Börsentage ({len(hits)}), Bewegung gegenüber dem Markt:")
    for d, t, m, q, up in sorted(hits, key=lambda h: -abs(h[2]))[:30]:
        print(f"{d}  {t:10s} {uni[t]['name'][:32]:32s} {m:+6.1f} %  Volumen {q:4.1f}x  "
              f"{'über' if up else 'unter'} 200-Tage-Schnitt  {uni[t]['branche']}")
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        with open(sys.argv[1], encoding="utf-8") as f:
            book = json.load(f)["eintraege"]
        closed = {e["aktie"]: e["datum"] for e in book if e.get("art") == "verkauf"}
        print("\nOffene Ideen und Beobachtungen:")
        for e in book:
            t = e.get("aktie")
            if e.get("urteil") in ("kaufen", "beobachten") and closed.get(t, "") < e["datum"] and t in c:
                k = c[t].dropna()
                old = k[:e["datum"]]
                print(f"{e['urteil']:10s} {t:10s} {uni[t]['name'][:28]:28s} seit {e['datum']}: "
                      f"{(k.iloc[-1] / (old.iloc[-1] if len(old) else k.iloc[0]) - 1) * 100:+.1f} %  These: {e['these'][:90]}")


main()
