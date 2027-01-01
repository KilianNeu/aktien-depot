import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import json
import numpy as np, pandas as pd, pytest
from datetime import datetime
import app as A, data, engine as E, ideen as I, melden as L, messen as M, waechter as W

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

X = data.ETF
def eintrag(**k):
    t = "Das ist ein ausreichend langer Beispieltext."
    return {"art": "analyse", "id": "i1", "datum": "2026-11-05", "aktie": N[0], "urteil": "kaufen", "anteil": 10,
            **{f: t for f in I.TEXTS["analyse"]}, "quellen": [{"titel": "a", "url": "https://a.de/1"}, {"titel": "b", "url": "https://b.de/1"}], **k}

def test_idee_hin_und_zurueck_auf_den_cent():
    m = mk({X: [100] * 5, "A": [50, 50, 50, 75, 75]}); c = {**CFG, "etf_spread": 0.1, "spread": 0.2}; s = E.new_depot(c)
    E.step(s, c, m, 0, X, True); E.step(s, c, m, 1, X, True)
    q0 = 9999 / 100.1; assert s["pos"][X]["qty"] == pytest.approx(q0) and s["cash"] == pytest.approx(0)
    assert E.plan_buy(s, c, X, "A", 10, "i", "w", "2020-01-03") == pytest.approx(s["equity"] * .1); eur = s["orders"][0]["eur"]
    E.step(s, c, m, 2, X, True)
    assert s["fees"] == 3 and s["pos"]["A"]["cost"] == pytest.approx(eur) and s["cash"] == pytest.approx(0, abs=1e-6)
    qa = (eur - 1) / 50.1; assert s["pos"]["A"]["qty"] == pytest.approx(qa)
    vorher = E.after_tax(s, c, X); E.plan_sell(s, "i", "These erledigt"); E.step(s, c, m, 3, X, True)
    gain = qa * 75 * .998 - 1 - eur; t = s["trades"][-1]
    assert t["gain"] == pytest.approx(gain) and t["why"] == "These erledigt" and t["fee"] == 1 and t["slip"] == pytest.approx(qa * 75 * .002)
    lost = s["trades"][1]["gain"] * .7; assert s["taxes"] == pytest.approx((gain + lost) * E.TAX)
    E.step(s, c, m, 4, X, True); assert "A" not in s["pos"] and s["cash"] == pytest.approx(0) and s["fees"] == 5
    assert vorher < s["equity"] + 1000

def test_verlusttoepfe_getrennt():
    s = E.new_depot(CFG); c = {**CFG, "allowance": 0}; E._tax_year(s, "2020-05-01"); T = s["tax"]
    T["stock"] = -500; T["other"] = 300; E._book_tax(s, c); assert s["taxes"] == pytest.approx(300 * E.TAX)     # Aktienverlust hilft ETF nicht
    T["stock"] = 500; T["other"] = -300; E._book_tax(s, c); assert s["taxes"] == pytest.approx(200 * E.TAX)     # umgekehrt schon
    T["stock"] = -500; E._book_tax(s, c); assert s["taxes"] == pytest.approx(0)
    E._tax_year(s, "2021-01-04"); assert T["stock_carry"] == -500 and T["other_carry"] == -300

def test_obergrenze_notbremse_und_pruefung():
    m = mk({X: [100] * 4, "A": [50, 50, 50, 37], "B": [9] * 4, "C": [9] * 4}); s = E.new_depot(CFG)
    E.step(s, CFG, m, 0, X, True); E.step(s, CFG, m, 1, X, True)
    assert E.plan_buy(s, CFG, X, "A", 20, "a", "", "") and E.plan_buy(s, CFG, X, "B", 20, "b", "", "") and not E.plan_buy(s, CFG, X, "C", 20, "c", "", "")
    E.step(s, CFG, m, 2, X, True); assert not E.exits(s, CFG, "2020-01-03")
    E.step(s, CFG, m, 3, X, True); r = E.exits(s, CFG, "2020-01-06"); assert len(r) == 1 and r[0][0] == "a" and "Notbremse: 26" in r[0][1]
    assert {i for i, _ in E.exits(s, CFG, "2020-07-20")} == {"a", "b"}

def test_buchhaltung_mit_vielen_ideen():
    p = fake(900, names=N + [X]); m = E.Market(*(p[k] for k in ("open", "close", "div", "volume"))); c = {**E.DEFAULTS, "monthly": 150}
    s = E.new_depot(c); rng = np.random.default_rng(1)
    for i in range(300, 900):
        E.step(s, c, m, i, X, True); assert s["cash"] >= -30        # Steuer kann kurz vor dem Umschichten fällig werden
        for k, w in E.exits(s, c, m.dates[i]): E.plan_sell(s, k, w)
        if i % 9 == 0:
            t = N[rng.integers(60)]
            if t not in s["pos"] and not any(o["t"] == t for o in s["orders"]): E.plan_buy(s, c, X, t, 10, f"{i}", "", m.dates[i])
        if i % 31 == 0:
            k = [q["idea"] for q in s["pos"].values() if q.get("idea")]
            if k: E.plan_sell(s, k[0], "")
        assert E.ideas_value(s, X) < .75 * s["equity"]
    f = sum(t["qty"] * t["price"] * (1 if t["side"] == "sell" else -1) for t in s["trades"]); assert len(s["trades"]) > 80
    assert s["cash"] == pytest.approx(s["paid_in"] + f - s["fees"] - s["taxes"] + s["dividends"], abs=1e-6)
    assert all(t["why"] is not None for t in s["trades"])

def test_ranking_kennt_keine_zukunft_und_filtert():
    p = fake(); f = lambda n: E.Market(*(p[k][:n] for k in ("open", "close", "div", "volume")))
    assert E.ranking(f(500), 499) == E.ranking(f(700), 499)
    rank, tradable = E.ranking(f(700), 699); assert rank and set(rank) <= set(tradable)
    p["volume"][rank[0]] = 10; p["close"].iloc[-25:, p["close"].columns.get_loc(rank[1])] = 77.0
    r2, _ = E.ranking(f(700), 699); assert rank[0] not in r2 and rank[1] not in r2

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


def test_eintraege_werden_streng_geprueft():
    ok = lambda **k: I.check(eintrag(**k), data.universe(), X); ok()
    for bad in (dict(aktie="GIBTSNICHT"), dict(aktie=X), dict(anteil=50), dict(these="kurz"), dict(urteil="ja"), dict(art="x"), dict(urteil="beobachten"),
                dict(quellen=[{"url": "https://a.de/1"}, {"url": "https://a.de/2"}]), dict(quellen=[{"url": "javascript:alert(1)"}])):
        with pytest.raises(ValueError): ok(**bad)

def test_erste_moegliche_eroeffnung():
    f = lambda h, m, r: I.first_open(datetime(2026, 11, 5, h, m), r)
    assert f(8, 30, "Europa") == "2026-11-05" and f(8, 56, "Europa") == "2026-11-06" and f(9, 30, "Europa") == "2026-11-06"
    assert f(9, 30, "USA") == "2026-11-05" and f(15, 26, "USA") == "2026-11-06"

@pytest.fixture
def web(tmp_path, monkeypatch):
    p = fake(names=N + [X]); clock = {"d": "2026-11-04"}; book = {"eintraege": [], "laeufe": []}
    def fetch(tickers, start, uni, may_miss=0):
        return {k: (v.loc[start:clock["d"], list(tickers)] if isinstance(v, pd.DataFrame) else v) for k, v in p.items()}
    class Now(datetime):
        @classmethod
        def now(cls, tz=None): return datetime.fromisoformat(clock["d"] + "T08:20") + pd.Timedelta(days=1)
    monkeypatch.setattr(A, "datetime", Now); monkeypatch.setattr(A, "read_journal", lambda: json.loads(json.dumps(book)))
    monkeypatch.setattr(A, "berlin", lambda: Now.now().replace(tzinfo=None)); monkeypatch.setattr(A, "DATA_DIR", str(tmp_path)); monkeypatch.setattr(data, "fetch", fetch)
    monkeypatch.setattr(A, "UNI", {t: data.universe()[t] for t in N + [X]})
    monkeypatch.setattr(data, "makes_profit", lambda t: True); monkeypatch.setattr(data, "last_complete_day", lambda: pd.Timestamp(clock["d"]))
    A.box.update(d=None, scan=None, loaded_for=None, tried=0., note="", idea_note="", detail={}); A.load()
    def go(day=None, poll=True):
        if day: clock["d"] = day; A.box.update(tried=0., loaded_for=None); A.refresh(); assert A.box["ok"], A.box["note"]
        if poll: A.poll(True); assert not A.box["idea_note"], A.box["idea_note"]
    return go, A.app.test_client(), book

def test_ganzer_ablauf_mit_dokumentation(web):
    go, c, book = web; S = lambda: c.get("/api/status").json; go("2026-11-04"); r = S()
    assert [o["t"] for o in r["orders"]] == [X] and r["comp"]["trend"]["equity"] == 10000
    go("2026-11-05"); book["eintraege"] += [eintrag(datum="2026-11-06"), eintrag(id="i2", urteil="nein", aktie=N[1]), eintrag(id="i3", anteil=99), eintrag(id="alt", aktie=N[2], datum="2026-10-01")]
    book["laeufe"].append({"zeit": "2026-11-06 08:12", "text": "Drei Firmen geprüft"}); go(); go(); r = S()
    assert [j["status"] for j in r["journal"][::-1]] == ["umgesetzt", "nein", "ungültig", "abgelehnt"] and r["runs"][0]["text"].startswith("Drei")
    assert "rund" in r["journal"][-1]["note"] and [o["t"] for o in r["orders"]] == [N[0]]
    go("2026-11-06"); r = S(); assert {p["t"] for p in r["pos"]} == {X, N[0]} and r["trades"][0]["these"]
    luck = A.box["d"]["depots"]["zufall"]["pos"]; assert len(luck) == 2 and [p["idea"] for t, p in luck.items() if t != X] == ["i1"]
    book["eintraege"].append({"art": "verkauf", "id": "v1", "datum": "2026-11-12", "aktie": N[0], "grund": "Der Auftrag wurde storniert.", "quellen": []})
    go("2026-11-11"); go("2026-11-13"); r = S(); assert [p["t"] for p in r["pos"]] == [X] and list(A.box["d"]["depots"]["zufall"]["pos"]) == [X]
    t = next(t for t in r["trades"] if t["side"] == "sell" and not t["etf"]); assert t["why"] == "Der Auftrag wurde storniert." and t["gain"] is not None
    x = c.get("/api/tagebuch.csv").get_data(as_text=True); assert "storniert" in x and "https://a.de/1" in x and x.count("\n") >= 10
    a = json.dumps(A.box["d"]); A.load(); assert json.dumps(A.box["d"]) == a
    assert c.get("/api/stock/" + N[0]).json["journal"] == ["v1", "i1"] and c.get("/api/stock/quatsch").status_code == 404

def test_nachholen_gleich_taeglich(web):
    go, c, book = web; go("2026-11-02"); go("2026-11-03"); book["eintraege"].append(eintrag(datum="2026-11-04")); go(); s = json.dumps(A.box["d"])
    for d in pd.bdate_range("2026-11-04", "2026-12-10"): go(str(d.date()))
    w = lambda: {k: [x[2] for x in v["curve"]] for k, v in A.box["d"]["depots"].items()}
    a = w(); A.box["d"] = json.loads(s); go("2026-12-10"); b = w()
    for k in a: assert a[k] == pytest.approx(b[k], abs=.02)

def test_schutz_pause_neustart(web, monkeypatch):
    go, c, book = web; h = {"X-Depot": "1"}; go("2026-11-04"); assert c.post("/api/pause", json={"on": True}).status_code == 403
    c.post("/api/pause", json={"on": True}, headers=h); book["eintraege"].append(eintrag()); go("2026-11-05"); assert not A.box["d"]["journal"] and not A.box["d"]["depots"]["ideen"]["pos"]
    assert c.post("/api/settings", json={"stop": 999}, headers=h).status_code == 400
    c.post("/api/reset", json={**E.DEFAULTS, "start_capital": 5000}, headers=h); assert c.get("/api/status").json["equity"] == 5000
    monkeypatch.setattr(A, "INGRESS", True)
    assert c.get("/", environ_base={"REMOTE_ADDR": "172.30.33.9"}).status_code == 403 and c.get("/", environ_base={"REMOTE_ADDR": A.INGRESS_IP}).status_code == 200

def test_split_zaehlt_nur_einmal(web, monkeypatch):
    go, c, book = web; go("2026-11-02"); go("2026-11-03"); q = A.box["d"]["depots"]["etf"]["pos"][X]["qty"]; old = data.fetch
    monkeypatch.setattr(data, "fetch", lambda *a: {**old(*a), "splits": [("2026-11-04", X, 2.0), ("2026-11-09", X, 2.0)]})
    for d in ("2026-11-04", "2026-11-05", "2026-11-06"): go(d)
    assert A.box["d"]["depots"]["etf"]["pos"][X]["qty"] == pytest.approx(2 * q)

def test_tabelle_ohne_formeln(web):
    go, c, book = web; go("2026-11-04"); book["eintraege"].append(eintrag(urteil="nein", these="=HYPERLINK(1) boese Formel")); go()
    x = c.get("/api/tagebuch.csv").get_data(as_text=True); assert ";'=HYPERLINK" in x and ";';" not in x

def test_waechter_nachrichten():
    t0 = datetime(2026, 11, 2, 8); st = W.new_state(t0); P = ["a", "b", "c", "d", "e", "f"]
    f = lambda h, *it: [k for k, _ in W.news_events(st, [(p, t) for p, t in it], t0 + pd.Timedelta(hours=h))]
    assert not f(0, *[(p, "Zölle belasten Stahl") for p in P])                      # lernt noch
    assert not f(60, *[(p, "Neue Zölle geplant") for p in P])                       # Thema ist schon bekannt
    assert not f(61, *[(p, "Kanalsperre trifft Reeder") for p in P[:4]])            # zu wenige Medien
    assert len(f(62, *[(p, "Kanalsperre trifft Reeder") for p in P])) == 1          # ein Thema, nicht drei
    assert not f(90, *[(p, "Kanalsperre dauert an") for p in P])

def test_waechter_maerkte_und_limits():
    ix = pd.bdate_range(end="2026-11-02", periods=80); r = np.tile([.01, -.01], 40); c = pd.DataFrame({"X": 100 * np.cumprod(1 + r), "Y": 100 * np.cumprod(1 + r)}, ix)
    c.iloc[-1, 0] = c.iloc[-2, 0] * 1.06; e = W.market_events(c, {"X": "Öl", "Y": "Gold"}); assert [k for k, _ in e] == ["markt:X"] and "+6,0 %" in e[0][1]
    now = datetime(2026, 11, 2, 10); st = W.new_state(now); at = lambda h: now + pd.Timedelta(hours=h)
    def go(h, *ks, ok=True):
        W.queue(st, [(k, "Text " + k) for k in ks], at(h)); keys, text = W.ready(st, at(h))
        if keys: W.settle(st, keys, ok, at(h)); st["events"].append({"zeit": at(h).isoformat(), "text": text, "gestartet": ok, "hinweis": ""})
        return keys
    assert go(0, "a") == ["a"] and not go(1, "a", "b") and go(3) == ["b"] and not go(8, "c") and go(23) == ["c"]      # Wartendes geht nicht verloren
    assert not go(30, "a") and go(80, "a") == ["a"]

def test_fehlgeschlagener_start_wird_wiederholt():
    now = datetime(2026, 11, 2, 10); st = W.new_state(now); at = lambda h: now + pd.Timedelta(hours=h)
    W.queue(st, [("markt:HG=F", "Kupfer")], at(0)); k, _ = W.ready(st, at(0)); W.settle(st, k, False, at(0))
    assert not W.ready(st, at(.5))[0] and W.ready(st, at(1))[0] == ["markt:HG=F"] and not st["muted"]
    assert W.queue(st, [], at(25)) == ["Kupfer"] and not st["waiting"]

def test_wecker():
    w = [{"id": "x", "aktie": "FCX", "name": "Freeport", "ausloeser": "Zahlen", "wecker": {"kurs_unter": 51.0, "termin": "2027-01-22"}}]
    f = lambda p, d, done=(): [k for k, _ in W.wake_events(w, p, done, d)]
    assert not f({"FCX": 56.3}, "2027-01-21") and f({"FCX": 50.9}, "2027-01-21") == ["wecker:x:unter"] and f({}, "2027-01-25") == ["wecker:x:termin"]
    assert not f({"FCX": 50.9}, "2027-01-21", {"wecker:x:unter": ""})
    now = datetime(2027, 1, 22, 9); st = W.new_state(now); ev = W.wake_events(w, {}, {}, "2027-01-22")
    W.queue(st, [("news:y", "Y")] + ev, now); k, t = W.ready(st, now); assert k[0] == "wecker:x:termin"; W.settle(st, k, True, now)
    W.queue(st, W.wake_events(w, {}, st["woken"], "2027-02-22"), now + pd.Timedelta(days=31)); assert not st["waiting"]
    b = eintrag(urteil="beobachten", ausloeser="Die Quartalszahlen", chance=50, wecker={"termin": "2027-01-22"}); c = lambda **k: I.check({**b, **k}, data.universe(), X, new=True); c()
    for bad in (dict(chance=None), dict(chance=50.5), dict(chance=99), dict(chance=True), dict(wecker=None), dict(wecker={}), dict(wecker={"termin": "2026-11-05"}), dict(wecker={"termin": "bald"}), dict(wecker={"kurs_unter": -1})):
        with pytest.raises(ValueError): c(**bad)
    j = [c(), c(id="neu", urteil="nein")]; assert I.watches(j[:1], "2026-12-01") and not I.watches(j, "2026-12-01") and not I.watches(j[:1], "2028-01-01")

def test_messung_gegen_etf():
    ix = pd.bdate_range("2026-11-02", "2027-11-30"); n = len(ix); f = lambda a, b: pd.DataFrame({N[0]: a, X: b}, ix, dtype=float)
    i0 = ix.get_loc("2026-11-06"); a = np.where(np.arange(n) < i0, 50, 100.); b = np.full(n, 200.); cut = ix.get_indexer([pd.Timestamp("2026-12-06")], "pad")[0]; a[cut:] = 110; b[cut:] = 210
    d = np.zeros(n); d[i0] = 5; d[i0 + 1] = 2; p = {"open": f(a, b), "close": f(a, b), "div": f(d, np.zeros(n))}; u = data.universe()
    e = eintrag(id="20261105-1200-A-analyse"); day = {"d": "2026-12-08"}
    def fetch(t, since, uni): return {k: v.loc[since:day["d"], t] for k, v in p.items()}
    r = M.measure([e], {}, fetch, u, X)[e["id"]]; assert r["start"] == "2026-11-06" and not r["punkte"] and r["jetzt"]["aktie"] == pytest.approx(12.2)   # Sprung davor zählt nicht, Dividende schon
    day["d"] = "2026-12-31"; m = M.measure([e], {e["id"]: r}, fetch, u, X); q = m[e["id"]]["punkte"]["1"]; assert q["etf"] == 5 and q["diff"] == pytest.approx(7.2)
    p["close"][N[0]] *= 2; day["d"] = "2027-11-30"; m = M.measure([e], m, fetch, u, X); assert m[e["id"]]["punkte"]["1"] == q and set(m[e["id"]]["punkte"]) == {"1", "3", "6", "12"}
    assert M.measure([e], m, None, u, X) == m                                     # fertig gemessen, kein Abruf mehr
    k = [{**e, "chance": 60}, {**e, "id": "20261109-1200-A-analyse", "chance": 60}]; m[k[1]["id"]] = m[e["id"]]
    s = M.summary(k, m); assert s["fertig"] == 1 and s["sicherheit"][2] == {"gruppe": "über 55 %", "n": 1, "gesagt": 60, "echt": 100} and s["urteile"][0]["monate"][6]["besser"] == 1

def test_handy_wird_nie_geraten(monkeypatch):
    assert L.target(["mobile_app_a"], "") == "mobile_app_a" and L.target(["mobile_app_a", "mobile_app_b"], "") is None and L.target(["mobile_app_a", "mobile_app_b"], "notify.mobile_app_b") == "mobile_app_b"
    sent = []; monkeypatch.setattr(L, "call", lambda p, b=None: sent.append(p) or [{"domain": "notify", "services": {"mobile_app_a": {}, "notify": {}}}])
    assert L.send("t", "x", "", "k:1") == (True, "Ans Handy geschickt (mobile_app_a).") and sent[-1] == "services/notify/mobile_app_a"
    assert "gibt es nicht" in L.send("t", "x", "mobile_app_z", "k")[1]
    log = []; [L.add(log, datetime(2026, 11, 2, h), "a", "gleich") for h in (1, 2)]; L.add(log, datetime(2026, 11, 2, 3), "a", "neu"); assert [x["n"] for x in log] == [2, 1]

def test_warnungen(web, monkeypatch):
    go, c, book = web; go("2026-11-04"); now = A.berlin().replace(hour=11); ks = lambda t=now: [k.split(":")[0] for k, _, _ in A.checks(t)]
    A.box["start"] = A.box["journal_ok"] = now - pd.Timedelta(hours=2); A.box["watch"]["checked"] = now.isoformat(); assert ks() == ["suche"] and not ks(now.replace(hour=9))
    book["laeufe"].append({"zeit": "2026-11-05 08:14", "text": "ok"}); go(); assert not ks()
    A.box["watch"]["events"] = [{"zeit": "2026-11-05T08:30:10", "gestartet": True, "text": "", "hinweis": ""}]; assert ks() == ["start"]
    book["laeufe"].append({"zeit": "2026-11-05 08:33", "text": "ok"}); go(); assert not ks()
    book["laeufe"].pop(0); go(); assert ks() == ["suche"]                       # nur der Wächter hat etwas geliefert
    A.box["start"] = A.box["journal_ok"] = now - pd.Timedelta(hours=9); A.box["watch"]["checked"] = (now - pd.Timedelta(hours=4)).isoformat(); A.box["loaded_for"] = "2026-11-03"
    assert {"kurse", "tagebuch", "waechter"} <= set(ks()); sent = []; monkeypatch.setattr(A, "berlin", lambda: now); monkeypatch.setattr(L, "send", lambda *a: sent.append(a) or (True, "ok")); A.box["checked"] = 0; A.check_all(); k = len(sent); A.box["checked"] = 0; A.check_all(); assert k and len(sent) == k

def test_alte_staende_bleiben_und_chance_kommt_nach(web, tmp_path):
    go, c, book = web; go("2026-11-04"); e = eintrag(urteil="beobachten", ausloeser="Die Quartalszahlen", datum="2026-11-05"); book["eintraege"].append(e); go()
    (tmp_path / "waechter.json").write_text(json.dumps({"since": "2026-11-01T00:00:00", "words": {"Öl": {}}, "muted": {}, "events": [], "checked": None})); A.load(); assert A.box["watch"]["words"] and A.box["watch"]["waiting"] == {}
    e.update(wecker={"termin": "2027-01-22"}, these="Eine nachträglich geänderte These"); go()
    r = c.get("/api/status").json; assert "geändert" not in r["journal"][0]["these"]; assert r["watch"]["list"][0]["wecker"] == {"termin": "2027-01-22"} and r["journal"][0]["urteil"] == "beobachten"
    go("2026-11-05"); go("2026-11-16"); A.judge(); assert c.get("/api/status").json["journal"][0]["mess"]["start"] >= "2026-11-05"; assert "nachgemessen" in c.get("/api/protokoll.txt").get_data(as_text=True)
    (tmp_path / "protokoll.json").write_text("{kaputt"); A.load(); assert A.box["d"]["journal"]

def test_waechter_startet_claude_und_verraet_nichts(web, monkeypatch, tmp_path):
    go, c, book = web; go("2026-11-04"); h = {"X-Depot": "1"}; sent = []
    assert c.get("/api/status").json["watch"]["connected"] is False
    assert not c.post("/api/waechter/test", json={}, headers=h).json["ok"]; assert c.post("/api/waechter/test", json={}, headers=h).status_code == 400
    A.box["watch"]["events"] = []; (tmp_path / "options.json").write_text(json.dumps({"claude_adresse": "https://api.anthropic.com/v1/claude_code/routines/trig_abc123/fire", "claude_schluessel": "geheim123"}))
    class R:
        def __enter__(s): return s
        def __exit__(s, *a): pass
        def read(s, n=0): return b"{}"
    monkeypatch.setattr(W.urllib.request, "urlopen", lambda r, timeout: sent.append(r) or R())
    monkeypatch.setattr(W, "headlines", lambda: []); monkeypatch.setattr(W, "news_events", lambda *a: [("news:x", "Großes Ereignis")]); monkeypatch.setattr(A, "markets", lambda extra: (pd.DataFrame(), {}, {}))
    A.watch(); A.watch(); assert len(sent) == 1 and json.loads(sent[0].data) == {"text": "Großes Ereignis"} and sent[0].headers["Authorization"] == "Bearer geheim123"
    x = c.get("/api/status"); assert x.json["watch"]["events"][0]["gestartet"] and "geheim" not in x.get_data(as_text=True)
    assert not W.fire("https://boese.de/v1/claude_code/routines/trig_abc123/fire", "geheim123", "x")[0] and len(sent) == 1
