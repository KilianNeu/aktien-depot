"""Handelslogik des Übungsdepots. Reine Rechnung: kein Netz, kein Broker, kein echtes Geld.

Vier Depots laufen nebeneinander:
  ideen   ETF als Parkplatz, dazu einzelne Aktien nach einer geprüften These
  etf     nur der ETF
  zufall  wie "ideen", aber bei jedem Kauf eine gewürfelte Aktie
  trend   feste Trend-Regel, zweimal im Jahr neue Auswahl

Ablauf je Börsentag: Dividenden -> geplante Orders zum heutigen Eröffnungskurs -> Bewertung
zum Schlusskurs. Gehandelt wird immer frühestens zur nächsten Eröffnung nach der Entscheidung. So nutzt keine Entscheidung Kurse aus der Zukunft.
"""
import random

import numpy as np
import pandas as pd

TAX = 0.25 * 1.055  # Abgeltungsteuer + Soli, ohne Kirchensteuer
ETF_SHARE = 0.7     # bei Aktien-ETFs sind 30 % des Gewinns steuerfrei
DEFAULTS = {"start_capital": 10000.0, "monthly": 0.0, "positions": 20, "keep_rank": 80,
            "stop": 25.0, "ideas_max": 40.0, "fee": 1.0, "spread": 0.2, "etf_spread": 0.05,
            "allowance": 1000.0}
LIMITS = {"start_capital": (1000, 10_000_000), "monthly": (0, 100_000), "positions": (5, 50),
          "keep_rank": (5, 300), "stop": (5, 90), "ideas_max": (5, 100), "fee": (0, 100),
          "spread": (0, 5), "etf_spread": (0, 5),
          "allowance": (0, 2000)}
MIN_ORDER = 50.0
MIN_PARK = 250.0            # kleinere Beträge warten, damit die Gebühr nicht zu viel frisst
REVIEW_MONTHS, REVIEW_GRACE = 6, 14
MIN_TURNOVER = 1_000_000    # Euro Umsatz je Tag
SECTOR_MAX = 0.25
ORDER_DAYS = 5              # so viele Tage bleibt ein Kauf offen, wenn die Börse zu hat


def clean_settings(raw):
    out = dict(DEFAULTS)
    for k, (lo, hi) in LIMITS.items():
        if k in raw:
            v = float(raw[k])
            if not lo <= v <= hi:
                raise ValueError(f"{k}: erlaubt ist {lo} bis {hi}")
            out[k] = int(v) if k in ("positions", "keep_rank") else v
    if out["keep_rank"] < out["positions"]:
        raise ValueError("Die Verkaufsgrenze darf nicht kleiner sein als die Anzahl der Aktien")
    return out


class Market:
    """Kurse in Euro, splitbereinigt. Zeilen = Börsentage, Spalten = Aktien."""

    def __init__(self, open_, close, div, volume=None):
        close = close.dropna(how="all")
        self.dates = [d.strftime("%Y-%m-%d") for d in close.index]
        self.tickers = list(close.columns)
        self.col = {t: j for j, t in enumerate(self.tickers)}
        like = lambda x: x.reindex(index=close.index, columns=close.columns).to_numpy(float)
        self.open, self.raw = like(open_), close.to_numpy(float)
        self.close = close.ffill().to_numpy(float)
        self.div = np.nan_to_num(like(div))
        self.turnover = None if volume is None else like(volume) * self.raw


def ranking(mkt, i):
    """(Rangliste nach 12-Monats-Trend ohne den letzten Monat, alle handelbaren Aktien)"""
    rank, tradable = [], []
    for t, j in mkt.col.items():
        ok = np.isfinite(mkt.raw[max(0, i - 400):i + 1, j])
        c = mkt.raw[max(0, i - 400):i + 1, j][ok]
        if len(c) < 253 or not ok[-6:].any():
            continue
        if mkt.turnover is not None and not np.nanmedian(mkt.turnover[max(0, i - 60):i + 1, j]) >= MIN_TURNOVER:
            continue
        r = c[1:] / c[:-1] - 1
        if r[-20:].std() < 0.003:       # Kurs klebt fest, meist wegen einer laufenden Übernahme
            continue
        if np.abs(r[-252:]).max() > 1:  # Verdopplung an einem Tag: meist ein Datenfehler
            continue
        tradable.append(t)
        mom = c[-22] / c[-253] - 1
        if mom > 0 and c[-1] > c[-200:].mean():
            rank.append((-mom, t))
    return [t for _, t in sorted(rank)], sorted(tradable)


def new_depot(cfg):
    return {"cash": cfg["start_capital"], "paid_in": cfg["start_capital"], "pos": {}, "orders": [],
            "trades": [], "curve": [], "index": 100.0, "equity": cfg["start_capital"],
            "last_day": None, "fees": 0.0, "slip": 0.0, "taxes": 0.0, "dividends": 0.0,
            "tax": {"year": None, "stock": 0.0, "stock_carry": 0.0, "other": 0.0, "other_carry": 0.0,
                    "booked": 0.0}}


def _tax_year(st, day):
    """Verluste wandern ins neue Jahr: Aktienverluste getrennt von allen anderen."""
    t = st["tax"]
    if t["year"] != day[:4]:
        if t["year"] is not None:
            stock = t["stock"] + t["stock_carry"]
            t["stock_carry"] = min(0.0, stock)
            t["other_carry"] = min(0.0, t["other"] + t["other_carry"] + max(0.0, stock))
        t.update(year=day[:4], stock=0.0, other=0.0, booked=0.0)


def _due(st, cfg, stock=0.0, other=0.0):
    """Steuer des laufenden Jahres. Aktienverluste mindern nur Aktiengewinne."""
    t = st["tax"]
    base = max(0.0, t["stock"] + stock + t["stock_carry"]) + t["other"] + other + t["other_carry"]
    return max(0.0, base - cfg["allowance"]) * TAX


def _book_tax(st, cfg):
    due = _due(st, cfg)
    diff = due - st["tax"]["booked"]
    st["tax"]["booked"] = due
    st["cash"] -= diff
    st["taxes"] += diff
    return diff


def after_tax(st, cfg, etf):
    """Was übrig bliebe, wenn heute alles verkauft würde, nach Gebühren und Steuern."""
    stock = other = cost = 0.0
    for t, p in st["pos"].items():
        c = cfg["fee"] + worth(p) * cfg["etf_spread" if t == etf else "spread"] / 100
        gain = worth(p) - c - p["cost"]
        cost += c
        if t == etf:
            other += gain * ETF_SHARE
        else:
            stock += gain
    return st["equity"] - cost - (_due(st, cfg, stock, other) - st["tax"]["booked"])


def _price(mkt, i, t):
    j = mkt.col.get(t)
    px = mkt.open[i, j] if j is not None and np.isfinite(mkt.raw[i, j]) else np.nan
    return float(px) if np.isfinite(px) and px > 0 else None


def _sell(st, cfg, day, o, px, etf):
    p = st["pos"][o["t"]]
    slip = cfg["etf_spread" if o["t"] == etf else "spread"] / 100
    qty, cost = p["qty"] * o["part"], p["cost"] * o["part"]
    net = qty * px * (1 - slip) - cfg["fee"]
    gain = net - cost
    st["cash"] += net
    p["qty"] -= qty
    p["cost"] -= cost
    if o["part"] >= 1:
        del st["pos"][o["t"]]
    if o["t"] == etf:
        st["tax"]["other"] += gain * ETF_SHARE
    else:
        st["tax"]["stock"] += gain
    tax = _book_tax(st, cfg)
    _log(st, cfg, day, o, qty, px * (1 - slip), qty * px * slip,
         {"gain": gain, "pct": gain / cost * 100, "tax": tax, "since": p["since"], "div": p.get("div", 0.0)})


def _buy(st, cfg, day, o, px, etf, eur):
    slip = cfg["etf_spread" if o["t"] == etf else "spread"] / 100
    price = px * (1 + slip)
    qty = (eur - cfg["fee"]) / price
    st["cash"] -= eur
    p = st["pos"].setdefault(o["t"], {"qty": 0.0, "cost": 0.0, "since": day})
    p["qty"] += qty
    p["cost"] += eur
    if o.get("idea"):
        p["idea"] = o["idea"]
        p["review"] = _months(day, REVIEW_MONTHS)
    _log(st, cfg, day, o, qty, price, qty * px * slip, {"gain": None})


def _log(st, cfg, day, o, qty, price, slip, more):
    st["fees"] += cfg["fee"]
    st["slip"] += slip
    st["trades"].append({"day": day, "t": o["t"], "side": o["side"], "qty": float(qty), "price": float(price),
                         "fee": cfg["fee"], "slip": float(slip), "why": o["why"], "idea": o.get("idea"), **more})


def _months(day, n):
    return (pd.Timestamp(day) + pd.DateOffset(months=n)).strftime("%Y-%m-%d")


def _execute(st, cfg, mkt, i, etf):
    day, left = mkt.dates[i], []
    for o in sorted(st["orders"], key=lambda o: (o["side"] == "buy", o["t"] == etf)):
        if o.get("from", "") > day:
            left.append(o)
            continue
        px, sell = _price(mkt, i, o["t"]), o["side"] == "sell"
        if sell and o["t"] not in st["pos"]:
            continue
        ready = px is not None
        if ready and not sell:
            if o.get("fund"):       # Kaufpreis kommt aus dem geparkten ETF
                need, park = o["eur"] - st["cash"], _price(mkt, i, etf)
                if need > 0 and etf in st["pos"]:
                    if park is None:
                        ready = False
                    else:
                        val = st["pos"][etf]["qty"] * park * (1 - cfg["etf_spread"] / 100)
                        part = min(1.0, (need + cfg["fee"]) / val)
                        _sell(st, cfg, day, {"t": etf, "side": "sell", "part": part, "idea": o.get("idea"),
                                             "why": "Geld für neue Idee"}, park, etf)
            elif o["t"] not in st["pos"] and o["t"] != etf and len(st["pos"]) >= cfg["positions"]:
                ready = False
            ready = ready and min(o["eur"], st["cash"]) >= MIN_ORDER
        if not ready:
            o["age"] = o.get("age", 0) + 1
            if sell or o["age"] < ORDER_DAYS:
                left.append(o)
        elif sell:
            _sell(st, cfg, day, o, px, etf)
        else:
            _buy(st, cfg, day, o, px, etf, min(o["eur"], st["cash"]))
    st["orders"] = left


def worth(p):
    return p["qty"] * p.get("last", p["cost"] / p["qty"])


def step(st, cfg, mkt, i, etf, park=False, paused=False):
    """Verarbeitet genau einen Börsentag. Mit `park` liegt freies Geld im ETF."""
    day, prev = mkt.dates[i], st["last_day"]
    _tax_year(st, day)
    flow = cfg["monthly"] if prev and prev[:7] != day[:7] else 0.0
    st["cash"] += flow
    st["paid_in"] += flow
    for t, p in st["pos"].items():
        j = mkt.col.get(t)
        d = mkt.div[i, j] * p["qty"] if j is not None else 0.0
        if d > 0:
            st["cash"] += d
            st["dividends"] += d
            p["div"] = p.get("div", 0.0) + d
            st["tax"]["other"] += d
            _book_tax(st, cfg)
    if paused:
        st["orders"] = []
    _execute(st, cfg, mkt, i, etf)
    for t, p in st["pos"].items():
        j = mkt.col.get(t)
        if j is not None and np.isfinite(mkt.close[i, j]):
            p["last"] = float(mkt.close[i, j])
    before = st["equity"]
    st["equity"] = float(st["cash"] + sum(worth(p) for p in st["pos"].values()))
    if before > 0:
        st["index"] = float(st["index"] * (st["equity"] - flow) / before)
    if park and not paused and st["cash"] >= (MIN_PARK if st["pos"] else MIN_ORDER) \
            and not any(o["side"] == "buy" for o in st["orders"]):
        st["orders"].append({"t": etf, "side": "buy", "eur": st["cash"], "why": "Freies Geld im ETF parken"})
    st["curve"].append([day, round(st["index"], 4), round(st["equity"], 2)])
    st["last_day"] = day


def _rebalance(st, cfg, drop, new):
    """drop: {Aktie: Grund}, new: [(Aktie, Grund)] in Reihenfolge. Ersetzt alle offenen Orders."""
    vals = {t: worth(p) for t, p in st["pos"].items()}
    target = st["equity"] / cfg["positions"]
    orders = [{"t": t, "side": "sell", "part": 1.0, "why": w} for t, w in drop.items() if t in vals]
    orders += [{"t": t, "side": "sell", "part": 1 - target / v, "why": "Position zu groß geworden"}
               for t, v in vals.items() if t not in drop and v > 2 * target]
    selling = {o["t"] for o in orders}
    budget = st["cash"] + 0.95 * sum(vals[o["t"]] * o["part"] for o in orders)
    wish = [(t, target, w) for t, w in new]
    wish += [(t, target - v, "Position aufstocken") for t, v in vals.items()
             if t not in selling and v < 0.7 * target]
    for t, eur, why in wish:
        eur = min(eur, budget)
        if eur >= MIN_ORDER:
            budget -= eur
            orders.append({"t": t, "side": "buy", "eur": float(eur), "why": why})
    st["orders"] = orders


def select(st, cfg, rank, sector, profit):
    """Neue Auswahl. profit(t) liefert True, False oder None (unbekannt). Gibt Anzahl Verkäufe zurück."""
    place = {t: n + 1 for n, t in enumerate(rank)}
    drop = {}
    for t in st["pos"]:
        if t not in place:
            drop[t] = "Kein Aufwärtstrend mehr"
        elif place[t] > cfg["keep_rank"]:
            drop[t] = f"Nur noch Platz {place[t]}"
        elif profit(t) is False:
            drop[t] = "Firma macht Verlust"
    kept = [t for t in st["pos"] if t not in drop]
    count, cap = {}, max(1, int(cfg["positions"] * SECTOR_MAX))
    for t in kept:
        count[sector(t)] = count.get(sector(t), 0) + 1
    new = []
    for t in rank:
        if len(kept) + len(new) >= cfg["positions"]:
            break
        if t in st["pos"] or count.get(sector(t), 0) >= cap:
            continue
        ok = profit(t)
        if ok is False:
            continue
        count[sector(t)] = count.get(sector(t), 0) + 1
        new.append((t, f"Platz {place[t]} im Trend" + ("" if ok else ", Gewinn ungeprüft")))
    _rebalance(st, cfg, drop, new)
    return len(drop)


def ideas_value(st, etf):
    """Wert aller Einzelaktien samt schon geplanter Käufe."""
    return sum(worth(p) for t, p in st["pos"].items() if t != etf) + \
        sum(o["eur"] for o in st["orders"] if o["side"] == "buy" and o["t"] != etf)


def plan_buy(st, cfg, etf, t, share, idea, why, first):
    """Kauf nach einer These. Gibt den Betrag zurück oder 0, wenn die Obergrenze erreicht ist."""
    room = st["equity"] * cfg["ideas_max"] / 100 - ideas_value(st, etf)
    eur = min(st["equity"] * share / 100, room)
    if eur < st["equity"] * 0.05:
        return 0.0
    st["orders"].append({"t": t, "side": "buy", "eur": float(eur), "why": why, "idea": idea,
                         "fund": True, "from": first})
    return float(eur)


def plan_sell(st, idea, why, first=""):
    """Verkauft die Aktie zu einer Idee. Ein noch nicht ausgeführter Kauf wird gestrichen."""
    st["orders"] = [o for o in st["orders"] if not (o["side"] == "buy" and o.get("idea") == idea)]
    waiting = {o["t"] for o in st["orders"] if o["side"] == "sell"}
    for t, p in st["pos"].items():
        if p.get("idea") == idea and t not in waiting:
            st["orders"].append({"t": t, "side": "sell", "part": 1.0, "why": why, "idea": idea, "from": first})
            return True
    return False


def exits(st, cfg, day):
    """Notbremse und überfällige Prüfungen: [(Idee, Grund)]"""
    out = []
    for p in st["pos"].values():
        if not p.get("idea"):
            continue
        loss = (worth(p) / p["cost"] - 1) * 100
        late = (pd.Timestamp(p["review"]) + pd.Timedelta(days=REVIEW_GRACE)).strftime("%Y-%m-%d")
        if loss <= -cfg["stop"]:
            out.append((p["idea"], f"Notbremse: {-loss:.1f} % Verlust seit dem Kauf".replace(".", ",")))
        elif day >= late:
            out.append((p["idea"], "Die These wurde bei der Halbjahresprüfung nicht bestätigt"))
    return out


def apply_splits(st, splits):
    """splits: [(Tag, Aktie, Faktor)]. Die Kurse sind schon bereinigt, der Bestand noch nicht."""
    for day, t, f in splits:
        if st["last_day"] and day > st["last_day"] and t in st["pos"] and f > 0:
            st["pos"][t]["qty"] *= f
            if "last" in st["pos"][t]:
                st["pos"][t]["last"] /= f
