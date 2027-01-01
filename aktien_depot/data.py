"""Tageskurse und Firmengewinne laden (Yahoo Finance über yfinance, nur private Nutzung)."""
import csv
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ETF = "EUNL.DE"  # iShares Core MSCI World, thesaurierend, in Euro
HERE = os.path.dirname(os.path.abspath(__file__))


def universe():
    with open(os.path.join(HERE, "aktien.csv"), encoding="utf-8") as f:
        u = {r["kuerzel"]: r for r in csv.DictReader(f, delimiter=";")}
    u[ETF] = {"kuerzel": ETF, "name": "ETF MSCI World", "region": "Welt", "branche": "ETF", "waehrung": "EUR"}
    return u


def last_complete_day():
    """Der laufende Tag zählt erst ab 22:30 Uhr, vorher fehlen US-Schlusskurse."""
    now = datetime.now(ZoneInfo("Europe/Berlin"))
    d = now.date() if (now.hour, now.minute) >= (22, 30) else now.date() - timedelta(days=1)
    return pd.Timestamp(d)


def _download(tickers, start):
    import yfinance as yf
    parts = []
    for k in range(0, len(tickers), 150):
        if k:
            time.sleep(3)   # Yahoo nicht überlasten
        raw = yf.download(tickers[k:k + 150], start=start, auto_adjust=False, actions=True,
                          group_by="column", threads=4, progress=False)
        if raw is not None and not raw.empty:
            raw.index = pd.to_datetime(raw.index).tz_localize(None).normalize()
            parts.append(raw)
    if not parts:
        raise RuntimeError("Yahoo hat keine Kurse geliefert")
    return pd.concat(parts, axis=1).sort_index()


def fetch(tickers, start, uni, may_miss=0.15):
    """Kurse in Euro ab `start` für die genannten Aktien."""
    cur = sorted({uni[t]["waehrung"].upper() for t in tickers} - {"EUR"})
    fx = [f"EUR{c}=X" for c in cur]
    return prepare(_download(sorted(tickers) + fx, start), sorted(tickers), uni, last_complete_day(), may_miss)


def prepare(raw, tickers, uni, last_day, may_miss=0.15):
    raw = raw[raw.index <= last_day]
    field = lambda f: raw[f].reindex(columns=tickers) if f in raw else pd.DataFrame(np.nan, raw.index, tickers)
    close, open_, vol = field("Close"), field("Open"), field("Volume")
    close = close.where((close > 0) & (vol > 0))    # Feiertage füllt Yahoo teils mit altem Kurs auf
    missing = [t for t in tickers if close[t].notna().sum() == 0]
    if len(missing) > may_miss * len(tickers):
        raise RuntimeError(f"{len(missing)} von {len(tickers)} Kursen fehlen, es wird nicht gehandelt")
    rate = pd.DataFrame(1.0, raw.index, tickers)
    for t in tickers:
        c = uni[t]["waehrung"]
        if c != "EUR":
            per_euro = raw["Close"][f"EUR{c.upper()}=X"].ffill().bfill()
            if per_euro.isna().all():
                raise RuntimeError(f"Wechselkurs für {c} fehlt")
            rate[t] = per_euro * (100 if c == "GBp" else 1)
    div = field("Dividends").fillna(0)
    div = div.where(div < 0.2 * close.ffill(), 0)   # unplausible Dividenden ignorieren
    split = field("Stock Splits").fillna(0)
    splits = [(d.strftime("%Y-%m-%d"), t, float(f)) for t in tickers
              for d, f in split[t][split[t] > 0].items()]
    return {"open": open_ / rate, "close": close / rate, "div": div / rate, "volume": vol,
            "splits": splits, "missing": missing}


def suspicious(prices, since, tickers):
    """Kurssprünge über 50 % an neuen Tagen deuten oft auf Datenfehler hin."""
    c = prices["close"][[t for t in tickers if t in prices["close"]]]
    r = c.ffill().pct_change(fill_method=None)
    r = r[r.index > pd.Timestamp(since)]
    return sorted(r.columns[(r.abs() > 0.5).any()])


def makes_profit(ticker):
    """Letzter Jahresgewinn positiv? None, wenn Yahoo nichts liefert."""
    import yfinance as yf
    try:
        x = yf.Ticker(ticker).income_stmt
        v = x.loc["Net Income"].dropna()
        return bool(v.iloc[0] > 0) if len(v) else None
    except Exception:
        return None
