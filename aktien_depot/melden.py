"""Technik-Protokoll und Warnungen über Home Assistant."""
import json
import os
import threading
import urllib.request

API = "http://supervisor/core/api/"
KEEP = 1000
lock = threading.Lock()


def add(log, now, kind, text, ok=True):
    """Hängt eine Zeile an. Wiederholt sich dieselbe Meldung, wird nur gezählt."""
    t, text = now.isoformat(timespec="minutes"), str(text)[:500]
    same = next((x for x in log[::-1] if x["art"] == kind), None)
    if same and same["text"] == text and same["zeit"][:10] == t[:10]:
        same.update(bis=t, n=same["n"] + 1)
    else:
        log.append({"zeit": t, "bis": t, "n": 1, "art": kind, "text": text, "ok": ok})
    del log[:-KEEP]


def call(path, body=None):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise OSError("keine Verbindung zu Home Assistant")
    req = urllib.request.Request(API + path, None if body is None else json.dumps(body).encode(),
                                 {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read(5_000_000) or b"null")


def phones():
    """Alle Handys mit der Home-Assistant-App."""
    for d in call("services"):
        if d.get("domain") == "notify":
            return sorted(s for s in d.get("services", {}) if s.startswith("mobile_app_"))
    return []


def target(found, wanted):
    """Welches Handy? Bei mehreren Handys im Haushalt nie raten."""
    wanted = wanted.removeprefix("notify.")
    if wanted:
        return wanted if wanted in found else None
    return found[0] if len(found) == 1 else None


def send(title, text, wanted, key):
    """Zeigt die Meldung in Home Assistant und schickt sie ans Handy. Gibt (angekommen, Erklärung) zurück."""
    try:
        call("services/persistent_notification/create",
             {"title": title, "message": text, "notification_id": "aktien_depot_" + key.split(":")[0]})
    except (OSError, ValueError) as e:
        return False, f"Home Assistant war nicht erreichbar: {e}"
    try:
        found = phones()
        phone = target(found, wanted)
        if phone:
            call("services/notify/" + phone, {"title": title, "message": text})
            return True, f"Ans Handy geschickt ({phone})."
    except (OSError, ValueError) as e:
        return True, f"Nur in Home Assistant angezeigt, das Handy war nicht erreichbar: {e}"
    if wanted:
        why = f"das eingetragene Handy gibt es nicht. Gefunden: {', '.join(found) or 'keins'}"
    elif found:
        why = f"es gibt mehrere Handys. Trage eins davon in der Konfiguration der App ein: {', '.join(found)}"
    else:
        why = "es ist kein Handy mit der Home-Assistant-App verbunden"
    return True, f"Nur in Home Assistant angezeigt, {why}."
