"""Wächter: beobachtet Märkte und Schlagzeilen ohne KI und startet bei Auffälligem die Analyse."""
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

MARKETS = {
    "BZ=F": "Rohöl (Brent)", "NG=F": "Erdgas", "GC=F": "Gold", "HG=F": "Kupfer", "ZW=F": "Weizen",
    "^STOXX50E": "Aktien Europa", "^GSPC": "Aktien USA", "^VIX": "Angstindex VIX", "EURUSD=X": "Euro in Dollar",
    "EXV1.DE": "Banken Europa", "EXH1.DE": "Öl und Gas Europa", "EXV6.DE": "Rohstoffe Europa",
    "EXV3.DE": "Technik Europa", "EXV4.DE": "Gesundheit Europa", "EXV5.DE": "Autos Europa",
    "EXV7.DE": "Chemie Europa", "EXV9.DE": "Reisen Europa", "EXH9.DE": "Versorger Europa", "EXH4.DE": "Industrie Europa",
    "XLE": "Energie USA", "XLF": "Finanzen USA", "XLK": "Technik USA", "XLV": "Gesundheit USA", "XLI": "Industrie USA",
    "XLU": "Versorger USA", "XLB": "Rohstoffe USA", "ITA": "Rüstung USA", "SMH": "Chips", "URA": "Uran", "TAN": "Solar"}
FEEDS = [
    ("tagesschau", "https://www.tagesschau.de/wirtschaft/index~rss2.xml"),
    ("tagesschau", "https://www.tagesschau.de/ausland/index~rss2.xml"),
    ("spiegel", "https://www.spiegel.de/wirtschaft/index.rss"), ("spiegel", "https://www.spiegel.de/politik/index.rss"),
    ("zeit", "https://newsfeed.zeit.de/wirtschaft/index"), ("faz", "https://www.faz.net/rss/aktuell/wirtschaft/"),
    ("n-tv", "https://www.n-tv.de/wirtschaft/rss"), ("handelsblatt", "https://www.handelsblatt.com/contentexport/feed/finanzen"),
    ("sz", "https://rss.sueddeutsche.de/rss/Wirtschaft"), ("welt", "https://www.welt.de/feeds/section/wirtschaft.rss"),
    ("manager magazin", "https://www.manager-magazin.de/finanzen/index.rss")]
SIGMA = 3.5             # so ungewöhnlich muss eine Tagesbewegung sein, gemessen an den letzten 60 Tagen
PAPERS = 5              # so viele Medien müssen ein neues Thema gleichzeitig aufgreifen
LEARN = timedelta(days=2)
WINDOW, MEMORY = timedelta(hours=4), timedelta(days=7)
MUTE = timedelta(days=3)
MAX_PER_DAY, GAP = 2, timedelta(hours=2)
KEEP, RETRY = timedelta(hours=24), timedelta(minutes=55)
FIRE = re.compile(r"https://api\.anthropic\.com/v1/claude_code/routines/[\w-]{5,80}/fire")
COMMON = set("""Millionen Milliarden Prozent Deutschland Deutsche Deutschen Deutscher Europa Unternehmen Konzern
Regierung Präsident Bundesregierung Wirtschaft Aktien Aktie Börse Anleger Montag Dienstag Mittwoch Donnerstag Freitag
Samstag Sonntag Januar Februar März April Juni Juli August September Oktober November Dezember Menschen Jahre Jahren
Jahres Kritik Streit Zahlen Preise Kosten Kunden Warum Dieser Diese Dieses Einen Einer Keine Nicht Gegen Unter Nach
Wegen Trotz Ticker Newsblog Liveblog Überblick Interview Kommentar Analyse Podcast Neujahr Silvester Weihnachten""".split())


def new_state(now):
    return {"since": now.isoformat(), "words": {}, "muted": {}, "events": [], "checked": None,
            "waiting": {}, "woken": {}, "retry": None}


def headlines():
    """[(Medium, Überschrift)]. Einzelne ausgefallene Quellen werden übersprungen."""
    out = []
    for name, url in FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "aktien-depot"})
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read(3_000_000)
            if b"<!ENTITY" in raw:      # Schutz vor präparierten XML-Dateien
                continue
            for item in ET.fromstring(raw).iter("item"):
                out.append((name, (item.findtext("title") or "").strip()[:200]))
        except (OSError, ET.ParseError, ValueError):
            continue
    return out


def news_events(st, items, now):
    """Themen, die plötzlich in vielen Medien stehen und vorher keine Rolle spielten."""
    seen, titles = {}, {}
    for paper, title in items:
        for w in set(re.findall(r"\b[A-ZÄÖÜ][A-Za-zÄÖÜäöüß]{4,}", title)) - COMMON:
            seen.setdefault(w, set()).add(paper)
            titles.setdefault(w, []).append(title)
    out, words = [], st["words"]
    learning = now - datetime.fromisoformat(st["since"]) < LEARN
    for w, papers in seen.items():
        old = words.setdefault(w, {})
        for p in papers:
            old.setdefault(p, now.isoformat())      # wann das Medium das Wort zuerst brachte
        fresh = [p for p, t in old.items() if now - datetime.fromisoformat(t) <= WINDOW and p in papers]
        before = [p for p, t in old.items() if now - datetime.fromisoformat(t) > WINDOW]
        if not learning and len(fresh) >= PAPERS and len(before) <= 1:
            out.append((f"news:{w}", f"Neues Thema „{w}“ in {len(papers)} Medien gleichzeitig. Schlagzeilen: "
                        + " / ".join(list(dict.fromkeys(titles[w]))[:4])))
    for w in list(words):       # Vergessen, was seit einer Woche niemand mehr erwähnt
        if w not in seen and all(now - datetime.fromisoformat(t) > MEMORY for t in words[w].values()):
            del words[w]
    # Mehrere Wörter aus denselben Schlagzeilen sind ein Thema
    best, used = [], set()
    for key, text in sorted(out, key=lambda e: -len(seen[e[0][5:]])):
        mine = set(titles[key[5:]])
        if not mine & used:
            best.append((key, text))
        used |= mine
    return best


def market_events(close, names):
    """Ungewöhnliche Tagesbewegungen. close: Tagesschlusskurse, letzte Zeile ist der laufende Tag."""
    out = []
    for t in close:
        c = close[t].dropna()
        if len(c) < 62 or c.index[-1] != close.index[-1]:
            continue
        r = c.pct_change()
        s = r.iloc[-61:-1].std()
        if s > 0 and abs(r.iloc[-1]) > SIGMA * s:
            move = f"{r.iloc[-1] * 100:+.1f}".replace(".", ",")
            out.append((f"markt:{t}", abs(r.iloc[-1]) / s, f"{names[t]} bewegt sich heute um {move} %, "
                        f"das ist {abs(r.iloc[-1]) / s:.0f}-mal so viel wie üblich."))
    return [(k, text) for k, _, text in sorted(out, key=lambda e: -e[1])]


def wake_events(watches, prices, woken, today):
    """Beobachtungen, deren Kursmarke oder Termin erreicht ist. Jede Marke meldet sich nur einmal."""
    out = []
    num = lambda v: f"{v:.2f}".replace(".", ",")
    for w in watches:
        k, hit = w["wecker"], []
        p = prices.get(w["aktie"])
        if p and "kurs_unter" in k and p <= k["kurs_unter"]:
            hit.append(("unter", f"Der Kurs ist mit {num(p)} unter die Marke {num(k['kurs_unter'])} gefallen."))
        if p and "kurs_ueber" in k and p >= k["kurs_ueber"]:
            hit.append(("ueber", f"Der Kurs ist mit {num(p)} über die Marke {num(k['kurs_ueber'])} gestiegen."))
        if "termin" in k and today >= k["termin"]:
            hit.append(("termin", f"Der vorgemerkte Termin {k['termin']} ist erreicht."))
        for what, text in hit:
            key = f"wecker:{w['id']}:{what}"
            if key not in woken:
                out.append((key, f"Beobachtete Aktie {w['name']} ({w['aktie']}): {text} Wir warten auf: {w['ausloeser']}"))
    return out


def queue(st, events, now):
    """Merkt neue Ereignisse vor. Was nach einem Tag nicht gestartet werden konnte, verfällt."""
    age = lambda t: now - datetime.fromisoformat(t)
    st["muted"] = {k: t for k, t in st["muted"].items() if age(t) < MUTE}
    st["woken"] = {k: t for k, t in st["woken"].items() if age(t) < timedelta(days=400)}
    lost = [w["text"] for w in st["waiting"].values() if age(w["zeit"]) >= KEEP]
    st["waiting"] = {k: w for k, w in st["waiting"].items() if age(w["zeit"]) < KEEP}
    for k, text in events:
        if k not in st["muted"] and k not in st["woken"]:
            st["waiting"].setdefault(k, {"text": text, "zeit": now.isoformat()})
    return lost


def ready(st, now):
    """Darf jetzt gestartet werden? Gibt (Kennungen, Text) zurück, sonst ([], "")."""
    fired = [datetime.fromisoformat(e["zeit"]) for e in st["events"] if e["gestartet"]]
    if not st["waiting"] or sum(t.date() == now.date() for t in fired) >= MAX_PER_DAY or \
            (fired and now - max(fired) < GAP) or (st["retry"] and now < datetime.fromisoformat(st["retry"])):
        return [], ""
    # Beobachtungen zuerst, sie wurden bewusst vorgemerkt
    keys = sorted(st["waiting"], key=lambda k: not k.startswith("wecker:"))[:4]
    return keys, " ".join(st["waiting"][k]["text"][:700] for k in keys)


def settle(st, keys, ok, now):
    """Nach dem Startversuch: Erledigtes stumm schalten, Fehlgeschlagenes in einer Stunde wiederholen."""
    st["retry"] = None if ok else (now + RETRY).isoformat()
    for k in keys if ok else []:
        del st["waiting"][k]
        st["woken" if k.startswith("wecker:") else "muted"][k] = now.isoformat()


def fire(url, token, text):
    """Startet die Analyse in Claude. Gibt (geklappt, Erklärung) zurück."""
    if not url or not token:
        return False, "Claude ist noch nicht verbunden."
    if not FIRE.fullmatch(url):
        return False, "Die Claude-Adresse in den App-Einstellungen stimmt nicht."
    req = urllib.request.Request(url, json.dumps({"text": text}).encode(), {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "anthropic-version": "2023-06-01", "anthropic-beta": "experimental-cc-routine-2026-04-01"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read(100_000)
        return True, "Analyse gestartet."
    except urllib.error.HTTPError as e:
        why = {401: "Der Schlüssel ist falsch oder abgelaufen.", 404: "Die Aufgabe gibt es nicht mehr.",
               429: "Das Nutzungslimit ist erreicht."}.get(e.code, f"Fehler {e.code}.")
        return False, f"Claude hat abgelehnt: {why}"
    except OSError:
        return False, "Claude war nicht erreichbar."
