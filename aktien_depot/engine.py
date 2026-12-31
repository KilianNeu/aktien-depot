"""Handelslogik des Übungsdepots. Reine Rechnung: kein Netz, kein Broker, kein echtes Geld.

Ablauf je Börsentag: Dividenden -> geplante Orders zum heutigen Eröffnungskurs -> Bewertung
zum Schlusskurs. Zweimal im Jahr wird nach dem Schlusskurs neu ausgewählt, gehandelt wird
frühestens am nächsten Börsentag. So nutzt keine Entscheidung Kurse aus der Zukunft.
"""
import random

import numpy as np

TAX = 0.25 * 1.055  # Abgeltungsteuer + Soli, ohne Kirchensteuer
ETF_SHARE = 0.7     # bei Aktien-ETFs sind 30 % des Gewinns steuerfrei
DEFAULTS = {"start_capital": 10000.0, "monthly": 0.0, "positions": 20, "keep_rank": 80,
            "stop_loss": 0.0, "fee": 1.0, "spread": 0.2, "allowance": 1000.0}
LIMITS = {"start_capital": (1000, 10_000_000), "monthly": (0, 100_000), "positions": (5, 50),
          "keep_rank": (5, 300), "stop_loss": (0, 90), "fee": (0, 100), "spread": (0, 5),
          "allowance": (0, 2000)}
MIN_ORDER = 50.0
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
            "last_day": None, "fees": 0.0, "taxes": 0.0, "dividends": 0.0,
            "tax": {"year": None, "gains": 0.0, "carry": 0.0, "div": 0.0, "booked": 0.0}}


def _tax_year(st, day):
    t = st["tax"]
    if t["year"] != day[:4]:
        if t["year"] is not None:
            t["carry"] = min(0.0, t["gains"] + t["carry"])  # Aktienverluste wandern ins neue Jahr
        t.update(year=day[:4], gains=0.0, div=0.0, booked=0.0)


def _due(st, cfg, extra=0.0):
    """Steuer des laufenden Jahres. Aktienverluste mindern nur Aktiengewinne, keine Dividenden."""
    t = st["tax"]
    base = max(0.0, t["gains"] + extra + t["carry"]) + t["div"]
    return max(0.0, base - cfg["allowance"]) * TAX


def _book_tax(st, cfg):
    due = _due(st, cfg)
    diff = due - st["tax"]["booked"]
    st["tax"]["booked"] = due
    st["cash"] -= diff
    st["taxes"] += diff


def after_tax(st, cfg, share=1.0):
    """Was übrig bliebe, wenn heute alles verkauft würde."""
    gain = st["equity"] - st["cash"] - sum(p["cost"] for p in st["pos"].values())
    return st["equity"] - (_due(st, cfg, gain * share) - st["tax"]["booked"])


def _execute(st, cfg, mkt, i):
    day, left, slip = mkt.dates[i], [], cfg["spread"] / 100
    for o in sorted(st["orders"], key=lambda o: o["side"] == "buy"):
        j = mkt.col.get(o["t"])
        px = mkt.open[i, j] if j is not None and np.isfinite(mkt.raw[i, j]) else np.nan
        sell = o["side"] == "sell"
        blocked = not sell and (min(o["eur"], st["cash"]) < MIN_ORDER or
                                (o["t"] not in st["pos"] and len(st["pos"]) >= cfg["positions"]))
        if not (np.isfinite(px) and px > 0) or blocked:
            o["age"] = o.get("age", 0) + 1
            if sell or o["age"] < ORDER_DAYS:
                left.append(o)
            continue
        if sell:
            p = st["pos"].get(o["t"])
            if not p:
                continue
            qty, price, cost = p["qty"] * o["part"], px * (1 - slip), p["cost"] * o["part"]
            gain = qty * price - cfg["fee"] - cost
            st["cash"] += qty * price - cfg["fee"]
            p["qty"] -= qty
            p["cost"] -= cost
            if o["part"] >= 1:
                del st["pos"][o["t"]]
            st["tax"]["gains"] += gain
            _book_tax(st, cfg)
        else:
            amount, price, gain = min(o["eur"], st["cash"]), px * (1 + slip), None
            qty = (amount - cfg["fee"]) / price
            st["cash"] -= amount
            p = st["pos"].setdefault(o["t"], {"qty": 0.0, "cost": 0.0, "since": day})
            p["qty"] += qty
            p["cost"] += amount
        st["fees"] += cfg["fee"]
        st["trades"].append({"day": day, "t": o["t"], "side": o["side"], "qty": float(qty),
                             "price": float(price), "gain": gain, "why": o["why"]})
    st["orders"] = left


def worth(p):
    return p["qty"] * p.get("last", p["cost"] / p["qty"])


def step(st, cfg, mkt, i, paused=False, etf=None):
    """Verarbeitet genau einen Börsentag. Mit `etf` wird jede Einzahlung in den ETF gesteckt."""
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
            st["tax"]["div"] += d
            _book_tax(st, cfg)
    if paused:
        st["orders"] = []
    _execute(st, cfg, mkt, i)
    for t, p in st["pos"].items():
        j = mkt.col.get(t)
        if j is not None and np.isfinite(mkt.close[i, j]):
            p["last"] = float(mkt.close[i, j])
    before = st["equity"]
    st["equity"] = float(st["cash"] + sum(worth(p) for p in st["pos"].values()))
    if before > 0:
        st["index"] = float(st["index"] * (st["equity"] - flow) / before)
    if not paused:
        waiting = {o["t"] for o in st["orders"]}
        if etf and st["cash"] >= MIN_ORDER and etf not in waiting:
            st["orders"].append({"t": etf, "side": "buy", "eur": st["cash"], "why": "ETF kaufen und halten"})
        elif cfg["stop_loss"] and not etf:
            for t, p in st["pos"].items():
                if worth(p) < p["cost"] * (1 - cfg["stop_loss"] / 100) and t not in waiting:
                    st["orders"].append({"t": t, "side": "sell", "part": 1.0, "why": "Stop-Loss erreicht"})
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


def select_random(st, cfg, tradable, sells, seed):
    """Vergleichsdepot: gleich viele Wechsel wie die Trend-Regel, aber gewürfelt."""
    rng = random.Random(seed)
    held = sorted(st["pos"])
    drop = {t: "Nicht mehr handelbar" for t in held if t not in tradable}
    rest = [t for t in held if t not in drop]
    for t in rng.sample(rest, min(len(rest), max(0, sells - len(drop)))):
        drop[t] = "Zufall"
    free = cfg["positions"] - (len(held) - len(drop))
    pool = [t for t in tradable if t not in st["pos"]]
    _rebalance(st, cfg, drop, [(t, "Zufall") for t in rng.sample(pool, min(free, len(pool)))])


def apply_splits(st, splits):
    """splits: [(Tag, Aktie, Faktor)]. Die Kurse sind schon bereinigt, der Bestand noch nicht."""
    for day, t, f in splits:
        if st["last_day"] and day > st["last_day"] and t in st["pos"] and f > 0:
            st["pos"][t]["qty"] *= f
            if "last" in st["pos"][t]:
                st["pos"][t]["last"] /= f
