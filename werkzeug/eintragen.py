"""Prüft neue Einträge streng und hängt sie an das Tagebuch an.

Aufruf: python werkzeug/eintragen.py tagebuch.json --lauf "Was wurde heute geprüft?" [neue.json]
neue.json enthält eine Liste von Einträgen, siehe AUFTRAG.md.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "aktien_depot"))
import data  # noqa: E402
import ideen  # noqa: E402

a = argparse.ArgumentParser()
a.add_argument("tagebuch")
a.add_argument("neue", nargs="?")
a.add_argument("--lauf", required=True)
a = a.parse_args()
with open(a.tagebuch, encoding="utf-8") as f:
    book = json.load(f)
now, uni = datetime.now(ZoneInfo("Europe/Berlin")), data.universe()
known = {e["id"] for e in book["eintraege"]}
new = []
if a.neue:
    with open(a.neue, encoding="utf-8") as f:
        new = json.load(f)
for e in new:
    e["datum"] = now.strftime("%Y-%m-%d")       # immer der echte Tag, nie rückdatiert
    e["id"] = f"{now:%Y%m%d-%H%M}-{e.get('aktie')}-{e.get('art')}"
    try:
        e = ideen.check(e, uni, data.ETF)
    except ValueError as x:
        sys.exit(f"Nichts gespeichert. Fehler bei {e.get('aktie')}: {x}")
    if e["id"] in known:
        sys.exit(f"Nichts gespeichert. {e['id']} gibt es schon")
    known.add(e["id"])
    book["eintraege"].append(e)
book["laeufe"] = (book["laeufe"] + [{"zeit": now.strftime("%Y-%m-%d %H:%M"), "text": a.lauf[:1500]}])[-250:]
with open(a.tagebuch, "w", encoding="utf-8") as f:
    json.dump(book, f, ensure_ascii=False, indent=1)
print(f"{len(new)} Einträge gespeichert")
