"""Zeigt, wie gut die bisherigen Urteile waren. Aufruf: python werkzeug/bilanz.py tagebuch.json"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "aktien_depot"))
import data  # noqa: E402
import messen  # noqa: E402

with open(sys.argv[1], encoding="utf-8") as f:
    book = [e for e in json.load(f)["eintraege"] if e.get("art") == "analyse"]
uni = data.universe()
m = messen.measure(book, {}, lambda *a: data.fetch(*a, may_miss=1), uni, data.ETF)
for e in book:
    x = m.get(e["id"])
    text = "noch kein Börsentag" if not x else f"seit {x['start']}: {x['jetzt']['diff']:+.1f} Punkte zum ETF, " + \
        ", ".join(f"{k} Mon. {v['diff']:+.1f}" for k, v in x["punkte"].items())
    print(f"{e['datum']} {e['urteil']:10s} {e['aktie']:10s} Chance {e.get('chance', '–')} %  {text}")
print(json.dumps(messen.summary(book, m), ensure_ascii=False, indent=1))
