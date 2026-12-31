import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json
import numpy as np, pandas as pd, pytest
import app as A, data, engine as E

CFG = {**E.DEFAULTS, "spread": 0, "allowance": 0}
N = [t for t in data.universe() if t != data.ETF][:60]

def fake(days=700, seed=3, names=N):
    rng = np.random.default_rng(seed); ix = pd.bdate_range(end="2026-12-30", periods=days); k = len(names)
    c = 50 * np.exp(np.cumsum(rng.normal(.0004, .015, (days, k)) + rng.normal(0, .0008, k), axis=0))
    f = lambda a: pd.DataFrame(a, ix, names); c = f(c)
    c = c.mask(rng.random(c.shape) < .01); o = c * (1 + rng.normal(0, .004, c.shape)); d = c * 0; d.iloc[::90] = .3
    return {"open": o, "close": c, "div": d.fillna(0), "volume": f(np.full((days, k), 1e6)), "splits": [], "missing": []}

def mk(close, div=None):
    ix = pd.bdate_range("2020-01-01", periods=len(next(iter(close.values())))); c = pd.DataFrame(close, ix, dtype=float)
    return E.Market(c, c, c * 0 if div is None else pd.DataFrame(div, ix, dtype=float))

def test_kauf_verkauf_steuer_auf_den_cent():
    m = mk({"A": [100, 100, 150]}); s = E.new_depot(CFG); E.step(s, CFG, m, 0)
    s["orders"] = [{"t": "A", "side": "buy", "eur": 1001, "why": ""}]; E.step(s, CFG, m, 1)
    assert s["pos"]["A"]["qty"] == pytest.approx(10) and s["cash"] == pytest.approx(8999)
    s["orders"] = [{"t": "A", "side": "sell", "part": 1, "why": ""}]
    vor = E.after_tax({**s, "equity": s["cash"] + 1500}, CFG); E.step(s, CFG, m, 2)
    gain = 1499 - 1001
    assert s["cash"] == pytest.approx(8999 + 1499 - gain * E.TAX) and vor == pytest.approx(10499 - 499 * E.TAX)

def test_verlusttoepfe():
    s = E.new_depot(CFG); c = {**CFG, "allowance": 1000}; E._tax_year(s, "2020-05-01")
    s["tax"]["gains"] = 3000; E._book_tax(s, c); assert s["taxes"] == pytest.approx(2000 * E.TAX)
    s["tax"]["gains"] = -500; s["tax"]["div"] = 1500; E._book_tax(s, c); assert s["taxes"] == pytest.approx(500 * E.TAX)
    E._tax_year(s, "2021-01-04"); s["tax"]["gains"] = 1700; E._book_tax(s, c); assert s["taxes"] == pytest.approx(700 * E.TAX)

def test_ranking_kennt_keine_zukunft_und_filtert():
    p = fake(); f = lambda n: E.Market(*(p[k][:n] for k in ("open", "close", "div", "volume")))
    assert E.ranking(f(500), 499) == E.ranking(f(700), 499)
    rank, tradable = E.ranking(f(700), 699); assert rank and set(rank) <= set(tradable)
    p["volume"][rank[0]] = 10; p["close"].iloc[-25:, p["close"].columns.get_loc(rank[1])] = 77.0
    r2, _ = E.ranking(f(700), 699); assert rank[0] not in r2 and rank[1] not in r2

def test_buchhaltung_und_grenzen_ueber_jahre():
    p = fake(1500); m = E.Market(*(p[k] for k in ("open", "close", "div", "volume"))); cfg = {**E.DEFAULTS, "monthly": 200, "stop_loss": 20}
    sec = lambda t: str(N.index(t) % 5)
    for kind in ("trend", "zufall"):
        s = E.new_depot(cfg)
        for i in range(300, 1500):
            E.step(s, cfg, m, i); assert s["cash"] >= -1e-6 and len(s["pos"]) <= 20
            if i % 125 == 50:
                rank, tr = E.ranking(m, i)
                E.select(s, cfg, rank, sec, lambda t: t != N[0]) if kind == "trend" else E.select_random(s, cfg, tr, 4, i)
                if kind == "trend":
                    bought = [o["t"] for o in s["orders"] if o["side"] == "buy"]; assert N[0] not in bought
                    out = {o["t"] for o in s["orders"] if o["side"] == "sell" and o["part"] >= 1}
                    final = (set(s["pos"]) - out) | set(bought); assert max(sum(sec(t) == str(k) for t in final) for k in range(5)) <= 5
        flow = sum(t["qty"] * t["price"] * (1 if t["side"] == "sell" else -1) for t in s["trades"])
        assert len(s["trades"]) > 20
        assert s["cash"] == pytest.approx(s["paid_in"] + flow - s["fees"] - s["taxes"] + s["dividends"], abs=1e-6)

def test_kauf_wartet_wenn_boerse_zu():
    m = mk({"A": [100, np.nan, np.nan, 100], "B": [5, 5, 5, 5]}); s = E.new_depot(CFG); E.step(s, CFG, m, 0)
    s["orders"] = [{"t": "A", "side": "buy", "eur": 500, "why": ""}]
    for i in (1, 2): E.step(s, CFG, m, i); assert s["orders"] and not s["pos"]
    E.step(s, CFG, m, 3); assert "A" in s["pos"]

def test_waehrung_split_und_feiertag():
    ix = pd.bdate_range("2024-01-01", periods=6); u = {"X.L": {"waehrung": "GBp"}, "Y": {"waehrung": "USD"}}; c = {}
    for t, v in (("X.L", 800.), ("Y", 110.), ("EURGBP=X", .8), ("EURUSD=X", 1.1)):
        for f in ("Open", "Close"): c[(f, t)] = v
        c[("Volume", t)] = 0. if "=" in t else 100.; c[("Dividends", t)] = 0.; c[("Stock Splits", t)] = 0.
    raw = pd.DataFrame(c, ix); raw.columns = pd.MultiIndex.from_tuples(raw.columns)
    raw.loc[ix[3], ("Volume", "Y")] = 0; raw.loc[ix[2], ("Dividends", "X.L")] = 8.; raw.loc[ix[4], ("Stock Splits", "Y")] = 2.
    p = data.prepare(raw, ["X.L", "Y"], u, ix[4])
    assert len(p["close"]) == 5 and p["close"]["X.L"].iloc[0] == pytest.approx(10) and p["close"]["Y"].iloc[0] == pytest.approx(100)
    assert np.isnan(p["close"]["Y"].iloc[3]) and p["div"]["X.L"].iloc[2] == pytest.approx(.1) and p["splits"] == [("2024-01-05", "Y", 2.0)]
    s = E.new_depot(CFG); s["last_day"] = "2024-01-04"; s["pos"]["Y"] = {"qty": 10, "cost": 1, "since": "", "last": 100}
    E.apply_splits(s, p["splits"]); assert E.worth(s["pos"]["Y"]) == 1000

def test_termine():
    assert A.next_date("2026-12-30") == "2027-07-01" and A.next_date("2027-07-01") == "2028-01-01" and A.next_date("2027-04-20") == "2027-07-01"

@pytest.fixture
def web(tmp_path, monkeypatch):
    p = fake(names=N + [data.ETF]); clock = {"d": "2026-11-02"}
    def fetch(tickers, start, uni):
        return {k: (v.loc[start:clock["d"], list(tickers)] if isinstance(v, pd.DataFrame) else v) for k, v in p.items()}
    monkeypatch.setattr(A, "DATA_DIR", str(tmp_path)); monkeypatch.setattr(data, "fetch", fetch)
    monkeypatch.setattr(A, "UNI", {t: data.universe()[t] for t in N + [data.ETF]})
    monkeypatch.setattr(data, "makes_profit", lambda t: True); monkeypatch.setattr(data, "last_complete_day", lambda: pd.Timestamp(clock["d"]))
    A.box.update(d=None, scan=None, loaded_for=None, tried=0., note="", detail={}); A.load()
    def go(day): clock["d"] = day; A.box.update(tried=0., loaded_for=None); A.refresh(); assert A.box["ok"], A.box["note"]
    return go, A.app.test_client()

def test_ablauf_im_server(web):
    go, c = web; h = {"X-Depot": "1"}; go("2026-11-02"); r = c.get("/api/status").json
    assert r["orders"] and not r["pos"] and r["next_select"] == "2027-07-01" or r["next_select"] == "2027-01-01"
    go("2026-11-06"); r = c.get("/api/status").json; assert len(r["pos"]) >= 15 and r["comp"]["etf"]["count"] == 1 and len(r["lines"]["zufall"]) == len(r["days"])
    a = json.dumps(A.box["d"]["depots"]); A.load(); assert json.dumps(A.box["d"]["depots"]) == a
    t = r["pos"][0]["t"]; x = c.get("/api/stock/" + t).json; assert x["held"] and x["why"].startswith("Platz") and x["trades"]
    assert len(c.get("/api/stocks").json["rows"]) == 60 and c.get("/api/stock/quatsch").status_code == 404
    assert c.post("/api/pause", json={"on": True}).status_code == 403
    c.post("/api/pause", json={"on": True}, headers=h); go("2026-11-20"); assert c.get("/api/status").json["paused"]
    assert c.post("/api/settings", json={"positions": 999}, headers=h).status_code == 400
    c.post("/api/reset", json={**E.DEFAULTS, "start_capital": 5000}, headers=h); assert c.get("/api/status").json["equity"] == 5000

def test_nachholen_gleich_taeglich(web):
    go, c = web; go("2026-11-02"); s = json.dumps(A.box["d"])
    for d in pd.bdate_range("2026-11-03", "2026-12-10"): go(str(d.date()))
    a = [c_[2] for c_ in A.box["d"]["depots"]["trend"]["curve"]]
    A.box["d"] = json.loads(s); go("2026-12-10"); b = [c_[2] for c_ in A.box["d"]["depots"]["trend"]["curve"]]
    assert a == pytest.approx(b, abs=.02)

def test_nur_home_assistant_darf_rein(web, monkeypatch):
    monkeypatch.setattr(A, "INGRESS", True); c = web[1]
    assert c.get("/", environ_base={"REMOTE_ADDR": "172.30.33.9"}).status_code == 403
    assert c.get("/", environ_base={"REMOTE_ADDR": A.INGRESS_IP}).status_code == 200
