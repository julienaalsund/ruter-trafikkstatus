"""
Trafikkstatus-dashbord – henter sanntidsdata for Ruter fra Entur hvert minutt.

Start:  python server.py
Åpne:   http://localhost:8000

På nett (f.eks. Render) styres serveren med miljøvariabler:
  PORT                 porten tjenesten skal lytte på (settes av Render). Når den er satt, lyttes det på alle adresser.
  DASHBOARD_PASSWORD   passord for siden (egen innloggingsside, bare passord). Ikke satt = ingen innlogging (lokalt).
  ET_CLIENT_NAME       navnet serveren oppgir til Entur
  STATS_KEY            nøkkel for å laste ned statistikken: /statistikk.csv?nokkel=<STATS_KEY>. Ikke satt = adressen finnes ikke.

Kilder (åpne API-er, ingen nøkkel):
  - SIRI-ET  (avganger/forsinkelser): https://api.entur.io/realtime/v1/rest/et?datasetId=RUT
  - SIRI-SX  (avviksmeldinger):        https://api.entur.io/realtime/v1/rest/sx?datasetId=RUT
  - JourneyPlanner v3 GraphQL (linjer, farger, holdeplassnavn)
"""

import gzip
import hashlib
import hmac
import http.cookies
import json
import os
import re
import threading
import time
import traceback
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

PORT = int(os.environ.get("PORT", "8000"))
# Lokalt: bare denne maskinen. På nett (PORT satt av vertstjenesten): alle adresser.
HOST = os.environ.get("HOST") or ("0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD") or None
STATS_KEY = (os.environ.get("STATS_KEY") or "").strip().strip('"\'') or None   # nøkkel til /statistikk.csv?nokkel=... (uten nøkkel: adressen finnes ikke)
# Innlogging: cookien er en HMAC av passordet (ikke passordet selv), så den blir ugyldig når passordet byttes.
LOGIN_COOKIE = "ts_login"
LOGIN_TOKEN = hmac.new(PASSWORD.encode(), b"trafikkstatus-login-v1", hashlib.sha256).hexdigest() if PASSWORD else None
LOGIN_MAX_AGE = 400 * 86400   # nettlesere godtar maks 400 dager; fornyes ved hvert besøk, så den går i praksis ikke ut
REFRESH_SECONDS = 60
LINES_REFRESH_SECONDS = 6 * 3600
CLIENT_NAME = os.environ.get("ET_CLIENT_NAME") or "local-trafikkstatus-dashboard"  # Entur ber om ET-Client-Name
ON_TIME_LIMIT_S = 180  # "i rute" = under 3 min forsinket ved avgang
EARLY_LIMIT_S = 15     # avgang mer enn 15 sek før planlagt = kjørt for tidlig
WINDOW_MINUTES = 60    # punktlighet regnes over passeringer siste time

# Sjekk av avvikmeldinger mot sanntid (meldinger koblet til én bestemt avgang)
RT_CAUGHT_UP_MIN = 3      # "kjørt inn": meldingen sier forsinket, men sanntid viser under 3 min
RT_MISMATCH_MIN = 5       # "stemmer ikke": avvik på minst 5 min ...
RT_MISMATCH_SHARE = 0.4   # ... og minst 40 % av forsinkelsen meldingen oppgir

# Avganger som mangler avviksmelding
MISS_FOLLOWUP_MIN = 15    # forsinket til start minst så mye: "Følg opp med operatør"
MISS_ACUTE_MIN = 20       # så lenge etter planlagt avgang uten melding: "Mangler avviksmelding"
NORT_CHECK_SECONDS = 120  # hvor ofte avganger uten sanntid sjekkes i JourneyPlanner
CANCEL_AHEAD_MIN = 60     # innstilte avganger varsles fra så lenge før planlagt avgang
NEW_TIME_MIN = 1          # forventet avgang fra første stopp minst så mye etter planen = avgangen har fått ny tid
NEW_TIME_GRACE_MIN = 2    # den nye tiden regnes som passert så lenge etter, uten at avgangen har kjørt
NEXT_TRIP_LATE_MIN = 20   # "rekker trolig ikke neste tur": forrige tur ventes fram minst så lenge etter at neste tur skal gå

ET_URL = "https://api.entur.io/realtime/v1/rest/et?datasetId=RUT"
SX_URL = "https://api.entur.io/realtime/v1/rest/sx?datasetId=RUT"
GQL_URL = "https://api.entur.io/journey-planner/v3/graphql"

NS = "{http://www.siri.org.uk/siri}"
HERE = Path(__file__).resolve().parent

CATEGORIES = [
    ("metro", "T-bane", "#EC700C"),
    ("tram", "Trikk", "#0B91EF"),
    ("citybus", "Bybuss", "#E60000"),
    ("regionbus", "Regionbuss", "#76A300"),
    ("water", "Båt", "#682C88"),
]

state = {"data": None, "error": None}
lines_cache = {"lines": {}, "fetched": 0}
stop_name_cache = {}  # quay-id -> holdeplassnavn
stop_coord = {}       # holdeplassnavn -> [lat, lon] (bare reserve: flere holdeplasser kan ha samme navn)
quay_coord = {}       # quay-id -> [lat, lon] (til kartet)
line_coord = {}       # linje-id -> {holdeplassnavn: [lat, lon]} for holdeplassene på linjen
journey_cache = {}    # ServiceJourney-id -> (hentet-tid, info)


# ---------------------------------------------------------------- henting

def http_get(url, data=None, headers=None, timeout=60):
    h = {"ET-Client-Name": CLIENT_NAME, "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return body


def graphql(query, variables=None):
    payload = json.dumps({"query": query, "variables": variables or {}}).encode()
    body = http_get(GQL_URL, data=payload, headers={"Content-Type": "application/json"})
    return json.loads(body)["data"]


def category_for(mode, colour):
    if mode == "metro":
        return "metro"
    if mode == "tram":
        return "tram"
    if mode == "water":
        return "water"
    if mode == "bus":
        c = (colour or "").upper()
        if c == "E60000":
            return "citybus"
        if c == "76A300":
            return "regionbus"
    return None


def refresh_lines():
    if time.time() - lines_cache["fetched"] < LINES_REFRESH_SECONDS and lines_cache["lines"]:
        return
    data = graphql(
        '{ lines(authorities:["RUT:Authority:RUT"]) '
        "{ id publicCode transportMode presentation { colour textColour } } }"
    )
    out = {}
    for l in data["lines"]:
        pres = l.get("presentation") or {}
        colour = pres.get("colour")
        out[l["id"]] = {
            "code": l["publicCode"],
            "mode": l["transportMode"],
            "category": category_for(l["transportMode"], colour),
            "colour": "#" + colour if colour else "#5A6270",
            "textColour": "#" + pres["textColour"] if pres.get("textColour") else "#FFFFFF",
        }
    lines_cache["lines"] = out
    lines_cache["fetched"] = time.time()


def remember_quay(q):
    """Lagrer navn (og koordinat) for en quay fra JourneyPlanner. Returnerer navnet."""
    name = (q.get("stopPlace") or {}).get("name") or q.get("name")
    stop_name_cache[q["id"]] = name
    if q.get("latitude") is not None:
        coord = [round(q["latitude"], 5), round(q["longitude"], 5)]
        quay_coord[q["id"]] = coord
        if name and name not in stop_coord:
            stop_coord[name] = coord
    return name


def coord_for(quay, name=None):
    """Koordinat for en quay. Navnet brukes bare hvis quay-en mangler koordinat."""
    return quay_coord.get(quay) or (stop_coord.get(name) if name else None)


def resolve_journeys(journey_ids):
    """Linje, avgangstid og stoppmønster for avganger (ServiceJourney). Caches i 6 timer."""
    lines = lines_cache["lines"]
    missing = [j for j in journey_ids
               if j not in journey_cache or time.time() - journey_cache[j][0] > LINES_REFRESH_SECONDS]
    fields = ("{ line { id } passingTimes { quay { id name latitude longitude stopPlace { name } } "
              "departure { time } arrival { time } destinationDisplay { frontText } } }")
    for i in range(0, len(missing), 20):
        chunk = missing[i:i + 20]
        try:
            q = "query(" + ",".join(f"$j{k}:String!" for k in range(len(chunk))) + "){" + \
                " ".join(f"j{k}: serviceJourney(id:$j{k}) {fields}" for k in range(len(chunk))) + "}"
            data = graphql(q, {f"j{k}": jid for k, jid in enumerate(chunk)})
            for k, jid in enumerate(chunk):
                sj = data.get(f"j{k}")
                if not sj:
                    journey_cache[jid] = (time.time(), None)
                    continue
                calls = []
                for pt in sj.get("passingTimes") or []:
                    qd = pt.get("quay") or {}
                    name = remember_quay(qd) if qd.get("id") else None
                    t = (pt.get("departure") or {}).get("time") or (pt.get("arrival") or {}).get("time") or ""
                    calls.append({"quay": qd.get("id"), "name": name, "time": t[:5]})
                pts = sj.get("passingTimes") or []
                dest = ((pts[0].get("destinationDisplay") or {}).get("frontText") if pts else None)
                lid = (sj.get("line") or {}).get("id")
                journey_cache[jid] = (time.time(), {
                    "lineId": lid if lid in lines else None,
                    "from": calls[0]["name"] if calls else None,
                    "to": dest or (calls[-1]["name"] if calls else None),
                    "dep": calls[0]["time"] if calls else None,
                    "calls": calls,
                })
        except Exception:
            traceback.print_exc()
    return {j: journey_cache[j][1] for j in journey_ids if j in journey_cache}


def resolve_stop_names(quay_ids):
    missing = [q for q in quay_ids if q not in stop_name_cache]
    for i in range(0, len(missing), 200):
        chunk = missing[i:i + 200]
        try:
            data = graphql(
                "query($ids:[String]){ quays(ids:$ids){ id name latitude longitude stopPlace { name } } }",
                {"ids": chunk},
            )
            for q in data.get("quays") or []:
                if q:
                    remember_quay(q)
        except Exception:
            traceback.print_exc()
        for q in chunk:
            stop_name_cache.setdefault(q, None)


# ---------------------------------------------------------------- Connect Bus

CB_FILE = HERE / "connect_bus_lines.txt"
cb_cache = {"mtime": None, "codes": set()}
first_seen = {}          # meldings-id -> første gang serveren så den (ISO-tid)
first_seen_ready = False # første henting etter oppstart: alt som finnes, regnes som "sett før"
# API-meldinger serveren har sett (id -> opprettet), også de Entur ikke lenger sender, så telleren nederst
# blir en dagstotal fra midnatt til midnatt. Lagres i fil så den overlever omstart (ikke på Render: der er disken ikke fast).
CB_SEEN_FILE = HERE / "cb_api_seen.json"
CB_SEEN_KEEP = timedelta(days=2)


def load_cb_seen():
    try:
        return {k: v for k, v in json.loads(CB_SEEN_FILE.read_text(encoding="utf-8")).items() if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


cb_seen = load_cb_seen()


def connect_bus_lines():
    """Linjenumrene i connect_bus_lines.txt. Leses på nytt når fila endres. Én linje per rad, # = kommentar."""
    try:
        mtime = CB_FILE.stat().st_mtime
    except OSError:
        return set()
    if mtime != cb_cache["mtime"]:
        codes = set()
        for row in CB_FILE.read_text(encoding="utf-8").splitlines():
            row = row.split("#", 1)[0]
            codes |= {c for c in re.split(r"[\s,;]+", row) if c}
        known = {l["code"] for l in lines_cache["lines"].values()}
        unknown = sorted(codes - known) if known else []
        if unknown:
            print(f"Advarsel: {CB_FILE.name} har linjer som ikke finnes hos Ruter: {', '.join(unknown)}", flush=True)
        cb_cache.update(mtime=mtime, codes=codes)
    return cb_cache["codes"]


RL_NUMBER_RE = re.compile(r"SituationNumber:\d{4}-\d+")   # RuterLogg-saksnummer, f.eks. RUT:SituationNumber:2026-78889-1


def mark_connect_bus(situations, sx_xml, now):
    """Merker meldinger som trolig er kommet inn via API fra Connect Bus: på en Connect Bus-linje og uten
    RuterLogg-nummer (f.eks. SM-<uuid>). Manuelle meldinger med RL-nummer merkes ikke.
    Husker når meldingene ble sett første gang, og lister API-meldingene (også avsluttede) til telleren nederst."""
    global first_seen_ready
    cb = connect_bus_lines()
    for sit in situations:
        sit["connectBus"] = bool(cb & {l["code"] for l in sit["lines"]}) and not RL_NUMBER_RE.search(sit["id"] or "")
        if sit["id"] not in first_seen:
            first_seen[sit["id"]] = now.isoformat() if first_seen_ready else None
        sit["firstSeen"] = first_seen[sit["id"]]
    first_seen_ready = True

    lines = lines_cache["lines"]
    out = []
    for s in ET.fromstring(sx_xml).iter(NS + "PtSituationElement"):
        sid, created = text(s, "SituationNumber"), text(s, "CreationTime")
        if not sid or not created or RL_NUMBER_RE.search(sid):
            continue
        codes = {lines[e.text]["code"] for e in s.iter(NS + "LineRef") if e.text in lines}
        if not codes & cb:
            refs = [e.text for e in s.iter(NS + "VehicleJourneyRef") if e.text]
            for j in resolve_journeys(refs).values() if refs else []:
                if j and j["lineId"] in lines:
                    codes.add(lines[j["lineId"]]["code"])
        if codes & cb:
            out.append([sid, created])   # API-meldinger har unik ID (SM-<uuid>), så hver melding telles

    # husk dem, også etter at Entur slutter å sende dem, og rydd bort de eldre enn CB_SEEN_KEEP
    changed = False
    for sid, created in out:
        if cb_seen.get(sid) != created:
            cb_seen[sid], changed = created, True
    for sid, created in list(cb_seen.items()):
        t = parse_time(created)
        if not t or now - t > CB_SEEN_KEEP:
            del cb_seen[sid]
            changed = True
    if changed:
        try:
            tmp = CB_SEEN_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(cb_seen, ensure_ascii=False), encoding="utf-8")
            tmp.replace(CB_SEEN_FILE)
        except OSError as e:
            print(f"Kunne ikke lagre {CB_SEEN_FILE.name}: {e}", flush=True)
    return [[sid, created] for sid, created in cb_seen.items()]


# ---------------------------------------------------------------- avvik i dag (dagstellere med historikk)
# Teller avviksmeldinger per døgn (norsk tid, midnatt til midnatt), også de Entur ikke lenger sender:
#   created - opprettet i dag, started - startet i dag (aktiv nå, start i dag), ended - avsluttet i dag (var aktiv, er ikke lenger det:
#   utløpt eller lukket før tiden). Hver melding (saksnummer) telles én gang. Ved midnatt flyttes tallene til historikken.
# Lagres i fil så det overlever omstart (ikke på Render: der er disken ikke fast). Mens serveren er nede, telles ingenting.
DAY_FILE = HERE / "day_counts.json"
STATS_CSV = HERE / "avvik_per_dag.csv"   # én rad per dag, for statistikk. Vises ikke på siden.


def oslo_day(dt):
    """Dato i norsk tid (YYYY-MM-DD). Sommertid fra siste søndag i mars til siste søndag i oktober, kl. 01 UTC.
    Regnes ut selv, fordi Python på Windows ofte mangler tidssonedata."""
    dt = dt.astimezone(timezone.utc)
    def last_sunday(month):
        d = datetime(dt.year, month + 1, 1, 1, tzinfo=timezone.utc) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    offset = 2 if last_sunday(3) <= dt < last_sunday(10) else 1
    return (dt + timedelta(hours=offset)).date().isoformat()


def load_day_counts():
    try:
        d = json.loads(DAY_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("day"), str):
            return {"day": d["day"], "created": set(d.get("created", [])), "started": set(d.get("started", [])),
                    "ended": set(d.get("ended", [])), "active": set(d.get("active", [])), "history": dict(d.get("history", {}))}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


day_counts = load_day_counts()


def api_count(day):
    return sum(1 for c in cb_seen.values() if (t := parse_time(c)) and oslo_day(t) == day)


def update_day_counts(situations, now):
    global day_counts
    today = oslo_day(now)
    active_now = {s["id"] for s in situations if s["status"] == "active" and s["id"]}
    dc = day_counts
    if dc is None:
        dc = day_counts = {"day": today, "created": set(), "started": set(), "ended": set(), "active": active_now, "history": {}}
    if dc["day"] != today:   # ny dag: lagre gårsdagen i historikken og begynn på nytt
        dc["history"][dc["day"]] = {"created": len(dc["created"]), "started": len(dc["started"]),
                                    "ended": len(dc["ended"]), "api": api_count(dc["day"])}
        dc.update(day=today, created=set(), started=set(), ended=set())
    for s in situations:
        sid = s["id"]
        if not sid:
            continue
        if s["created"] and oslo_day(parse_time(s["created"])) == today:
            dc["created"].add(sid)
        if s["status"] == "active" and s["start"] and oslo_day(parse_time(s["start"])) == today:
            dc["started"].add(sid)
    dc["ended"] |= dc["active"] - active_now
    dc["ended"] -= active_now          # kom den tilbake (f.eks. et hull i dataene), er den ikke avsluttet likevel
    dc["active"] = active_now
    try:
        tmp = DAY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: sorted(v) if isinstance(v, set) else v for k, v in dc.items()}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(DAY_FILE)
    except OSError as e:
        print(f"Kunne ikke lagre {DAY_FILE.name}: {e}", flush=True)
    today_row = {"created": len(dc["created"]), "started": len(dc["started"]), "ended": len(dc["ended"]), "api": api_count(today)}
    stats["csv"] = stats_csv(dc["history"] | {today: today_row})
    try:
        tmp = STATS_CSV.with_suffix(".tmp")
        tmp.write_text(stats["csv"], encoding="utf-8-sig")   # med BOM, så Excel leser æøå riktig
        tmp.replace(STATS_CSV)
    except OSError as e:
        print(f"Kunne ikke lagre {STATS_CSV.name}: {e}", flush=True)
    return {"day": today, **today_row}


stats = {"csv": None}


def stats_csv(days):
    """Semikolon-separert (norsk Excel), eldste dag først. Dagens rad oppdateres hvert minutt."""
    rows = ["dato;opprettet;startet;avsluttet;api"]
    for d, v in sorted(days.items()):
        rows.append(f"{d};{v.get('created', '')};{v.get('started', '')};{v.get('ended', '')};{v.get('api', '')}")
    return "\r\n".join(rows) + "\r\n"


line_stops_cache = {}  # linje-id -> (hentet-tid, sett med holdeplassnavn)


def stops_on_line(line_id):
    """Alle holdeplasser (navn) linjen betjener, fra JourneyPlanner. Caches i 6 timer."""
    cached = line_stops_cache.get(line_id)
    if cached and time.time() - cached[0] < LINES_REFRESH_SECONDS:
        return cached[1]
    names = set()
    try:
        data = graphql(
            "query($id:ID!){ line(id:$id){ quays { id name latitude longitude stopPlace { name } } } }",
            {"id": line_id},
        )
        coords = {}
        for q in (data.get("line") or {}).get("quays") or []:
            name = remember_quay(q)
            if name:
                names.add(name)
                if q["id"] in quay_coord:
                    coords.setdefault(name, quay_coord[q["id"]])
        line_coord[line_id] = coords
    except Exception:
        traceback.print_exc()
        if cached:
            return cached[1]
    line_stops_cache[line_id] = (time.time(), names)
    return names


def parse_time(s):
    if not s:
        return None
    s = s.strip()
    # Python takler maks 6 desimaler i sekunder
    if "." in s:
        head, rest = s.split(".", 1)
        frac = ""
        i = 0
        while i < len(rest) and rest[i].isdigit():
            frac += rest[i]
            i += 1
        s = head + "." + frac[:6].ljust(6, "0") + rest[i:]
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def text(el, tag):
    e = el.find(NS + tag)
    return e.text if e is not None and e.text else None


# ---------------------------------------------------------------- avganger

def compute_punctuality(et_xml, now):
    """
    Punktlighet per holdeplasspassering siste time:
      - forsinkelse måles på avgang (faktisk vs planlagt avgangstid;
        ankomsttid brukes bare på siste holdeplass, der det ikke finnes avgang)
      - i rute  = under 3 min forsinket OG ikke kjørt for tidlig
      - kjørt for tidlig = avgang mer enn 15 sek før planlagt avgang
    """
    lines = lines_cache["lines"]
    root = ET.fromstring(et_xml)
    window_start = now - timedelta(minutes=WINDOW_MINUTES)
    stats = {k: {"total": 0, "ontime": 0, "early": 0} for k, _, _ in CATEGORIES}
    trips = {k: [] for k, _, _ in CATEGORIES}   # turene bak tallene (til detaljpanelet)

    for evj in root.iter(NS + "EstimatedVehicleJourney"):
        line_id = text(evj, "LineRef") or ""
        line = lines.get(line_id)
        if not line or not line["category"]:
            continue
        if text(evj, "Cancellation") == "true":
            continue
        recorded = evj.find(NS + "RecordedCalls")
        if recorded is None:
            continue
        st = stats[line["category"]]
        ref_el = evj.find(f"{NS}FramedVehicleJourneyRef/{NS}DatedVehicleJourneyRef")
        trip = {"ref": ref_el.text if ref_el is not None else None, "lineId": line_id, "calls": []}
        tc = trip["calls"]

        for c in recorded:
            if text(c, "Cancellation") == "true":
                tc.append({"quay": text(c, "StopPointRef"), "aimed": None, "real": None, "delay": None,
                           "recorded": True, "counted": False, "cancelled": True, "missing": False, "early": False})
                continue
            act_arr = parse_time(text(c, "ActualArrivalTime"))
            aim_arr = parse_time(text(c, "AimedArrivalTime"))
            act_dep = parse_time(text(c, "ActualDepartureTime"))
            aim_dep = parse_time(text(c, "AimedDepartureTime"))

            is_dep = bool(act_dep and aim_dep)
            call = {"quay": text(c, "StopPointRef"), "aimed": aim_dep or aim_arr, "real": None, "delay": None,
                    "recorded": True, "counted": False, "cancelled": False, "missing": False, "early": False}
            tc.append(call)
            if is_dep:
                when, delay = act_dep, (act_dep - aim_dep).total_seconds()
            elif act_arr and aim_arr:
                # siste holdeplass har ingen avgang – bruk ankomst der
                when, delay = act_arr, (act_arr - aim_arr).total_seconds()
            else:
                # ingen faktisk tid registrert for passeringen
                call["missing"] = bool(call["aimed"] and window_start <= call["aimed"] <= now)
                continue
            call.update(real=when, delay=delay)
            if not (window_start <= when <= now):
                continue

            # å ankomme tidlig til siste holdeplass er ikke "kjørt for tidlig"
            early = is_dep and delay < -EARLY_LIMIT_S
            call.update(counted=True, early=early)
            st["total"] += 1
            if early:
                st["early"] += 1
            elif delay < ON_TIME_LIMIT_S:
                st["ontime"] += 1

        estimated = evj.find(NS + "EstimatedCalls")
        for c in (estimated if estimated is not None else []):
            aim = parse_time(text(c, "AimedDepartureTime") or text(c, "AimedArrivalTime"))
            exp = parse_time(text(c, "ExpectedDepartureTime") or text(c, "ExpectedArrivalTime"))
            tc.append({"quay": text(c, "StopPointRef"), "aimed": aim, "real": exp,
                       "delay": (exp - aim).total_seconds() if aim and exp else None,
                       "recorded": False, "counted": False, "cancelled": text(c, "Cancellation") == "true",
                       "missing": False, "early": False})
        if trip["ref"] and any(x["counted"] for x in tc):
            trips[line["category"]].append(trip)

    state["trips"] = trips
    state["trips_updated"] = now.isoformat()
    return stats


# ---------------------------------------------------------------- turene bak «I rute» (detaljpanelet)

def delay_bucket(x):
    if x["early"]:
        return 0
    d = x["delay"]
    for i, limit in enumerate((60, ON_TIME_LIMIT_S, 300, 600), start=1):
        if d < limit:
            return i
    return 5


def punct_detail(cat):
    """Oversikt over turene bak «% i rute» for én driftsart, regnet ut fra siste henting av SIRI-ET."""
    all_trips = (state.get("trips") or {}).get(cat)
    if all_trips is None:
        return None
    lines = lines_cache["lines"]
    resolve_stop_names([q for t in all_trips for q in (t["calls"][0]["quay"], t["calls"][-1]["quay"]) if q])
    hist = [0] * 6
    quality = {"n": 0, "zero": 0, "same": 0, "missing": 0}
    per_line, out = {}, []
    for t in all_trips:
        cs = t["calls"]
        counted = [x for x in cs if x["counted"]]
        ontime = sum(1 for x in counted if not x["early"] and x["delay"] < ON_TIME_LIMIT_S)
        early = sum(1 for x in counted if x["early"])
        prev = None
        for x in cs:
            if x["recorded"] and x["missing"]:
                quality["missing"] += 1
            if x["counted"]:
                hist[delay_bucket(x)] += 1
                quality["n"] += 1
                quality["zero"] += x["delay"] == 0
                quality["same"] += prev is not None and prev["delay"] is not None and prev["delay"] == x["delay"]
            if x["recorded"] and not x["cancelled"]:
                prev = x
        line = lines.get(t["lineId"]) or {}
        pl = per_line.setdefault(t["lineId"], {"line": line, "trips": 0, "n": 0, "ontime": 0, "delaySum": 0.0})
        pl["trips"] += 1
        pl["n"] += len(counted)
        pl["ontime"] += ontime
        pl["delaySum"] += sum(x["delay"] for x in counted)
        first, last = cs[0], cs[-1]
        out.append({
            "ref": t["ref"], "line": line,
            "dep": first["aimed"].isoformat() if first["aimed"] else None,
            "from": stop_name_cache.get(first["quay"]), "to": stop_name_cache.get(last["quay"]),
            "n": len(counted), "ontime": ontime, "early": early,
            "pct": round(100 * ontime / len(counted)),
            "max": round(max(x["delay"] for x in counted) / 60, 1),
            "done": all(x["recorded"] for x in cs),
        })
    out.sort(key=lambda x: (x["pct"], -x["max"]))
    line_rows = [{"line": v["line"], "trips": v["trips"], "n": v["n"],
                  "pct": round(100 * v["ontime"] / v["n"]) if v["n"] else None,
                  "avg": round(v["delaySum"] / v["n"] / 60, 1) if v["n"] else None} for v in per_line.values()]
    line_rows.sort(key=lambda x: (x["pct"] if x["pct"] is not None else 101, -(x["avg"] or 0)))
    n = sum(hist)
    return {"cat": cat, "updated": state.get("trips_updated"), "n": n,
            "ontime": hist[1] + hist[2], "early": hist[0], "hist": hist,
            "quality": quality, "lines": line_rows, "trips": out}


def trip_detail(ref):
    """Stopp for stopp for én tur: plan, faktisk/forventet tid og avvik."""
    for cat, trips in (state.get("trips") or {}).items():
        for t in trips:
            if t["ref"] == ref:
                resolve_stop_names([x["quay"] for x in t["calls"] if x["quay"]])
                iso = lambda d: d.isoformat() if d else None
                return {"ref": ref, "cat": cat, "line": lines_cache["lines"].get(t["lineId"]),
                        "calls": [[stop_name_cache.get(x["quay"]) or x["quay"], iso(x["aimed"]), iso(x["real"]),
                                   None if x["delay"] is None else round(x["delay"]),
                                   x["recorded"], x["counted"], x["cancelled"], x["early"]] for x in t["calls"]]}
    return None


# ---------------------------------------------------------------- avvik

def lang_text(el, tag):
    vals = el.findall(NS + tag)
    for v in vals:
        if (v.get("{http://www.w3.org/XML/1998/namespace}lang") or "").upper() in ("NO", "NB", "NOR"):
            return (v.text or "").strip()
    return (vals[0].text or "").strip() if vals else ""


def other_langs(el):
    """Engelsk/nynorsk (og andre språk) for oppsummering, beskrivelse, detaljer og råd."""
    out = {}
    for tag, key in (("Summary", "summary"), ("Description", "description"), ("Detail", "detail"), ("Advice", "advice")):
        for v in el.findall(NS + tag):
            lang = (v.get("{http://www.w3.org/XML/1998/namespace}lang") or "").upper()
            if lang and lang not in ("NO", "NB", "NOR") and (v.text or "").strip():
                out.setdefault(lang, {})[key] = v.text.strip()
    return out


def parse_situations(sx_xml, now):
    lines = lines_cache["lines"]
    root = ET.fromstring(sx_xml)
    situations = []
    all_quays = set()
    all_journeys = set()

    for s in root.iter(NS + "PtSituationElement"):
        if (text(s, "Progress") or "").lower() == "closed":
            continue
        periods = []
        for vp in s.findall(NS + "ValidityPeriod"):
            st = parse_time(text(vp, "StartTime"))
            en = parse_time(text(vp, "EndTime"))
            periods.append((st, en))
        if not periods:
            periods = [(None, None)]
        # velg perioden som gjelder nå, ellers neste kommende
        current = next((p for p in periods if (p[0] is None or p[0] <= now) and (p[1] is None or p[1] > now)), None)
        upcoming = sorted([p for p in periods if p[0] and p[0] > now], key=lambda p: p[0])
        if current:
            status, period = "active", current
        elif upcoming:
            status, period = "upcoming", upcoming[0]
        else:
            continue  # utløpt

        def safe_time(tag):
            try:
                return parse_time(text(s, tag))
            except ValueError:
                return None
        created = safe_time("CreationTime")
        versioned = safe_time("VersionedAtTime")

        line_ids, quays, journeys = [], [], []
        affects = s.find(NS + "Affects")
        if affects is not None:
            for lr in affects.iter(NS + "LineRef"):
                if lr.text and lr.text not in line_ids:
                    line_ids.append(lr.text)
            for sp in affects.iter(NS + "StopPointRef"):   # i rekkefølgen meldingen oppgir dem
                if sp.text and sp.text not in quays:
                    quays.append(sp.text)
            for vj in affects.iter(NS + "VehicleJourneyRef"):
                if vj.text and vj.text not in journeys:
                    journeys.append(vj.text)
        all_quays |= set(quays)
        all_journeys |= set(journeys)
        src = s.find(NS + "Source")
        reason = text(s, "UndefinedReason")

        line_objs = []
        cats = set()
        for lid in line_ids:
            l = lines.get(lid)
            if l:
                line_objs.append({"code": l["code"], "colour": l["colour"], "textColour": l["textColour"]})
                if l["category"]:
                    cats.add(l["category"])

        situations.append({
            "id": text(s, "SituationNumber"),
            "summary": lang_text(s, "Summary"),
            "created": created.isoformat() if created else None,
            "versioned": versioned.isoformat() if versioned else None,
            "description": lang_text(s, "Description"),
            "advice": lang_text(s, "Advice"),
            "detail": lang_text(s, "Detail"),
            "severity": text(s, "Severity"),
            "reportType": text(s, "ReportType"),
            "progress": text(s, "Progress"),
            "source": text(src, "SourceType") if src is not None else None,
            "participant": text(s, "ParticipantRef"),
            "keywords": text(s, "Keywords"),
            "reason": reason if reason and reason != "null" else None,
            "otherLangs": other_langs(s),
            "journeyRefs": journeys,
            "periods": [{"start": a.isoformat() if a else None, "end": b.isoformat() if b else None}
                        for a, b in sorted(periods, key=lambda p: p[0] or datetime.min.replace(tzinfo=timezone.utc))],
            "status": status,
            "start": period[0].isoformat() if period[0] else None,
            "end": period[1].isoformat() if period[1] else None,
            "lines": line_objs,
            "lineIds": [lid for lid in line_ids if lid in lines],
            "categories": sorted(cats),
            "quays": quays,
        })

    resolve_stop_names(sorted(all_quays))
    jinfo = resolve_journeys(sorted(all_journeys))
    for sit in situations:
        ordered = []
        for q in sit["quays"]:
            n = stop_name_cache.get(q)
            if n and n not in ordered:
                ordered.append(n)
        names = set(ordered)

        # Avganger: linje, tid og stoppmønster (berørte stopp markert)
        affected = set(sit["quays"])
        sit["journeys"] = []
        for jid in sit["journeyRefs"]:
            j = jinfo.get(jid)
            if not j:
                continue
            l = lines.get(j["lineId"]) if j["lineId"] else None
            lobj = {"code": l["code"], "colour": l["colour"], "textColour": l["textColour"]} if l else None
            if lobj and all(x["code"] != lobj["code"] for x in sit["lines"]):
                sit["lines"].append(lobj)
                if l["category"] and l["category"] not in sit["categories"]:
                    sit["categories"] = sorted(sit["categories"] + [l["category"]])
            sit["journeys"].append({
                "ref": jid,
                "line": lobj, "dep": j["dep"], "from": j["from"], "to": j["to"],
                "calls": [[c["name"], c["time"], *(coord_for(c["quay"], c["name"]) or [None, None]),
                           c["quay"] in affected] for c in j["calls"]],
            })
        del sit["journeyRefs"]
        # Alle holdeplasser på de berørte linjene (unionen hvis flere linjer)
        line_names = set()
        for lid in sit["lineIds"]:
            line_names |= stops_on_line(lid)
        if not names and line_names:
            # Meldingen er koblet til linjen uten bestemte holdeplasser:
            # kunden ser den på alle holdeplassene på linjen.
            names = set(line_names)
        sit["stops"] = ordered if ordered else sorted(names)
        # Koordinater fra holdeplass-ID-ene i meldingen, ikke fra navnet (to holdeplasser kan hete det samme)
        if ordered:
            seen, sit["coords"] = set(), []
            for q in sit["quays"]:
                n, c = stop_name_cache.get(q), quay_coord.get(q)
                if n and c and n not in seen:
                    seen.add(n)
                    sit["coords"].append([n] + c)
        else:
            lc = {}
            for lid in sit["lineIds"]:
                for n, c in line_coord.get(lid, {}).items():
                    lc.setdefault(n, c)
            sit["coords"] = [[n] + (lc.get(n) or stop_coord[n]) for n in sit["stops"] if n in lc or n in stop_coord]
        sit["lineStopTotal"] = len(line_names) if line_names else None
        sit["stopsOnLine"] = len(names & line_names) if line_names else None
        sit["wholeLine"] = bool(line_names) and line_names <= names
        del sit["lineIds"]   # "quays" beholdes til sanntidssjekken (sendes ikke til siden)
    return situations


# ---------------------------------------------------------------- sanntidssjekk

STATED_DELAY_RE = re.compile(r"(\d+)\s*min\w*\.?\s+forsinket", re.IGNORECASE)
# meldingen sier at avgangen er innstilt (brukes til «kjører likevel»)
CANCEL_WORD_RE = re.compile(r"\b(innstil\w*|kanseller\w*|utgår|kjøres ikke)\b", re.IGNORECASE)


def check_realtime(et_xml, situations, now):
    """
    Sammenligner meldinger som gjelder én bestemt avgang med sanntid (SIRI-ET):
      caughtup  - meldingen sier forsinket, men avgangen er nå under RT_CAUGHT_UP_MIN min forsinket
      mismatch  - forsinkelsen i meldingen avviker tydelig fra sanntid
      finished  - avgangen har kjørt siste stopp, men meldingen er fortsatt aktiv
      cancelled - avgangen er innstilt, men meldingen sier bare forsinket
      runs      - meldingen sier innstilt, men avgangen har passert (berørte) stopp
    """
    root = ET.fromstring(et_xml)
    index = {}
    for evj in root.iter(NS + "EstimatedVehicleJourney"):
        ref = evj.find(f"{NS}FramedVehicleJourneyRef/{NS}DatedVehicleJourneyRef")
        if ref is not None and ref.text:
            index[ref.text] = evj

    def call_info(c, recorded):
        aimed = parse_time(text(c, "AimedDepartureTime") or text(c, "AimedArrivalTime"))
        if recorded:
            seen = parse_time(text(c, "ActualDepartureTime") or text(c, "ActualArrivalTime")
                              or text(c, "ExpectedDepartureTime") or text(c, "ExpectedArrivalTime"))
        else:
            seen = parse_time(text(c, "ExpectedDepartureTime") or text(c, "ExpectedArrivalTime"))
        quay = text(c, "StopPointRef")
        return {
            "quay": quay, "name": stop_name_cache.get(quay),
            "aimed": aimed.isoformat() if aimed else None,
            "time": seen.isoformat() if seen else None,
            "delay": round((seen - aimed).total_seconds() / 60, 1) if aimed and seen else None,
            "recorded": recorded,
            "cancelled": text(c, "Cancellation") == "true",
        }

    for sit in situations:
        sit["realtime"], sit["rtFlag"] = [], None
        if not sit.get("journeys"):
            continue
        m = STATED_DELAY_RE.search(sit["summary"] + " " + (sit.get("description") or ""))
        stated = int(m.group(1)) if m else None
        about_delay = stated is not None or "forsink" in sit["summary"].lower()
        about_cancel = bool(CANCEL_WORD_RE.search(sit["summary"] + " " + (sit.get("description") or "")))
        affected = set(sit.get("quays") or [])
        for j in sit["journeys"]:
            evj = index.get(j["ref"])
            rt = {"ref": j["ref"], "stated": stated, "flag": None, "text": None, "short": None}
            if evj is None:
                rt["status"] = "none"
                sit["realtime"].append(rt)
                continue
            rc_el, ec_el = evj.find(NS + "RecordedCalls"), evj.find(NS + "EstimatedCalls")
            rec = [call_info(c, True) for c in (list(rc_el) if rc_el is not None else [])]
            est = [call_info(c, False) for c in (list(ec_el) if ec_el is not None else [])]
            calls = rec + est
            # navn på quays vi ikke har sett før
            missing = [c["quay"] for c in calls if c["quay"] and not c["name"]]
            if missing:
                resolve_stop_names(missing)
                for c in calls:
                    c["name"] = c["name"] or stop_name_cache.get(c["quay"])
            cancelled = text(evj, "Cancellation") == "true"
            finished = not est and bool(rec)
            ref_call = est[0] if est else (rec[-1] if rec else None)
            delay = ref_call["delay"] if ref_call else None
            rt.update({
                "status": "cancelled" if cancelled else "finished" if finished else "running" if rec else "notstarted",
                "delay": delay,
                "passed": len(rec), "total": len(calls),
                "last": rec[-1] if rec else None,
                "next": est[0] if est else None,
                "affected": [c for c in calls if c["quay"] in affected] if affected else [],
                # hele stoppemønsteret med sanntid: [navn, rute, sanntid, avvik, passert, innstilt, berørt, lat, lon]
                "calls": [[c["name"], c["aimed"], c["time"], c["delay"], c["recorded"], c["cancelled"],
                           c["quay"] in affected, *(coord_for(c["quay"], c["name"]) or [None, None])] for c in calls],
            })
            if cancelled and about_delay:
                rt.update(flag="cancelled", short="kansellert", text="Kansellert: avgangen er innstilt, men meldingen sier bare forsinket")
            elif about_cancel and not cancelled and sit["status"] == "active" and (
                    ran := [c for c in rec if not c["cancelled"] and (not affected or c["quay"] in affected)]):
                # meldingen sier innstilt, men avgangen har passert stopp (bare de berørte stoppene når meldingen nevner noen)
                rt.update(flag="runs", short="kjører likevel",
                          text=f"Kjører likevel: meldingen sier innstilt, men avgangen har passert {len(ran)} "
                               f"{'berørt ' if affected else ''}stopp (sist {ran[-1]['name'] or '?'})")
            elif finished and sit["status"] == "active":
                rt.update(flag="finished", short="ferdig kjørt",
                          text="Ferdig kjørt: avgangen har kjørt siste stopp, men meldingen er fortsatt aktiv")
            elif stated is not None and delay is not None and rec and not finished:
                # bare når avgangen har passert minst ett stopp: før start er "forventet" som regel bare rutetiden
                if delay < RT_CAUGHT_UP_MIN <= stated:
                    rt.update(flag="caughtup", short=f"kjørt inn · {delay:.0f} min",
                              text=f"Kjørt inn: {delay:.0f} min forsinket nå – meldingen sier ca. {stated} min")
                elif abs(delay - stated) >= max(RT_MISMATCH_MIN, RT_MISMATCH_SHARE * stated):
                    rt.update(flag="mismatch", short=f"sanntid {delay:.0f} min",
                              text=f"Stemmer ikke: {delay:.0f} min forsinket nå – meldingen sier ca. {stated} min")
            sit["realtime"].append(rt)
            if rt["flag"] and not sit["rtFlag"]:
                sit["rtFlag"] = {"kind": rt["flag"], "text": rt["text"], "short": rt["short"]}


# ---------------------------------------------------------------- avganger som mangler avviksmelding

nort_state = {"checked": 0, "candidates": []}   # avganger uten sanntid fra JourneyPlanner (sjekkes hvert NORT_CHECK_SECONDS)
nort_detail = {}       # ServiceJourney-id -> stopp med tider fra JourneyPlanner
first_quays = set()    # startholdeplasser for avganger som har sendt sanntid (samles fra SIRI-ET)
rt_lines = set()       # linjer som har sendt sanntid (bare de sjekkes for "ingen sanntid")


def covered_by_message(situations):
    """Avganger og linjer som har en avviksmelding: meldinger på avgangen (aktive eller kommende – de gjelder ofte først
    fra avgangstiden), eller aktive meldinger på hele linjen (uten holdeplasser)."""
    journeys, lines = set(), set()
    for sit in situations:
        for j in sit.get("journeys") or []:
            journeys.add(j["ref"])
        if sit["status"] != "active":
            continue
        if not sit.get("quays") and not sit.get("journeys"):
            lines |= {l["code"] for l in sit["lines"]}
    return journeys, lines


def check_nort(et_refs, now):
    """Avganger som etter planen skulle ha startet, men ikke har sanntid (JourneyPlanner realtime=false)."""
    if time.time() - nort_state["checked"] < NORT_CHECK_SECONDS:
        return
    nort_state["checked"] = time.time()
    start = (now - timedelta(minutes=90)).isoformat()
    fields = ("{ estimatedCalls(startTime:$s, timeRange:%d, numberOfDepartures:60, includeCancelledTrips:true) "
              "{ realtime cancellation stopPositionInPattern aimedDepartureTime serviceJourney { id line { id } } } }"
              % ((90 - MISS_FOLLOWUP_MIN) * 60))
    quays, found = sorted(first_quays), {}
    for i in range(0, len(quays), 40):
        chunk = quays[i:i + 40]
        try:
            q = "query($s:DateTime!){" + " ".join(f'q{k}: quay(id:"{qid}") {fields}' for k, qid in enumerate(chunk)) + "}"
            data = graphql(q, {"s": start})
        except Exception:
            traceback.print_exc()
            continue
        for k in range(len(chunk)):
            for e in (data.get(f"q{k}") or {}).get("estimatedCalls") or []:
                sj = e.get("serviceJourney") or {}
                if e.get("stopPositionInPattern") != 0 or e.get("realtime") or e.get("cancellation"):
                    continue
                if not sj.get("id") or sj["id"] in et_refs or (sj.get("line") or {}).get("id") not in rt_lines:
                    continue
                found[sj["id"]] = {"ref": sj["id"], "lineId": sj["line"]["id"], "aimed": e["aimedDepartureTime"]}
    nort_state["candidates"] = list(found.values())
    # stoppene for nye kandidater
    for c in nort_state["candidates"]:
        if c["ref"] in nort_detail:
            continue
        try:
            d = graphql("query($id:String!){ serviceJourney(id:$id){ estimatedCalls { quay { id name } "
                        "aimedDepartureTime aimedArrivalTime expectedDepartureTime realtime cancellation } } }", {"id": c["ref"]})
            nort_detail[c["ref"]] = ((d.get("serviceJourney") or {}).get("estimatedCalls")) or []
        except Exception:
            traceback.print_exc()


def missing_messages(et_xml, situations, now):
    """
    Avganger som trolig burde hatt en avviksmelding, men ikke har det:
      late       - ikke startet, og minst MISS_FOLLOWUP_MIN min etter planlagt avgang, når avgangen ikke har fått ny tid
                   eller den nye tiden er passert (med NEW_TIME_GRACE_MIN). Ny tid som ikke er passert gir varsel bare når
                   den er minst MISS_ACUTE_MIN min etter planen.  reason: notime | passed | bigdelay
      cancelled  - innstilt avgang
      nort       - planlagt avgang passert med minst MISS_FOLLOWUP_MIN min, men ingen sanntid (mulig "sanntid ute av drift")
      nexttrip   - samme kjøretøy (VehicleRef) kjører en tur som ventes fram for sent til at det rekker sin neste tur
                   (fram minst NEXT_TRIP_LATE_MIN min etter at neste tur skal gå). Alltid "followup".
    level: "followup" (Følg opp med operatør) eller "missing" (Mangler avviksmelding: over MISS_ACUTE_MIN min etter planlagt avgang,
    og alltid for innstilte avganger).
    """
    lines = lines_cache["lines"]
    cov_journeys, cov_lines = covered_by_message(situations)
    root = ET.fromstring(et_xml)
    out, et_refs, need_names = [], set(), set()

    def lobj(line_id):
        l = lines.get(line_id)
        return {"code": l["code"], "colour": l["colour"], "textColour": l["textColour"]} if l else None

    def ci(c, recorded):
        a = parse_time(text(c, "AimedDepartureTime") or text(c, "AimedArrivalTime"))
        e = parse_time((text(c, "ActualDepartureTime") or text(c, "ActualArrivalTime")) if recorded else None) or \
            parse_time(text(c, "ExpectedDepartureTime") or text(c, "ExpectedArrivalTime"))
        q = text(c, "StopPointRef")
        need_names.add(q)
        return [q, a.isoformat() if a else None, e.isoformat() if e else None, recorded, text(c, "Cancellation") == "true"]

    by_vehicle = {}   # kjøretøy -> turene det står på i sanntid (for «rekker trolig ikke neste tur»)

    def rtc(c, recorded):
        """[quay, rute, sanntid, avvik (min), passert, innstilt] for nåværende tur"""
        a = parse_time(text(c, "AimedDepartureTime") or text(c, "AimedArrivalTime"))
        tm = parse_time((text(c, "ActualDepartureTime") or text(c, "ActualArrivalTime")) if recorded else None) or \
            parse_time(text(c, "ExpectedDepartureTime") or text(c, "ExpectedArrivalTime"))
        q = text(c, "StopPointRef")
        need_names.add(q)
        return [q, a.isoformat() if a else None, tm.isoformat() if tm else None,
                round((tm - a).total_seconds() / 60, 1) if a and tm else None, recorded, text(c, "Cancellation") == "true"]

    for evj in root.iter(NS + "EstimatedVehicleJourney"):
        line_id = text(evj, "LineRef") or ""
        ref_el = evj.find(f"{NS}FramedVehicleJourneyRef/{NS}DatedVehicleJourneyRef")
        ref = ref_el.text if ref_el is not None else None
        if not ref or line_id not in lines:
            continue
        et_refs.add(ref)
        rc_el, ec_el = evj.find(NS + "RecordedCalls"), evj.find(NS + "EstimatedCalls")
        rec = list(rc_el) if rc_el is not None else []
        est = list(ec_el) if ec_el is not None else []
        calls = rec + est
        if not calls:
            continue
        rt_lines.add(line_id)
        first_quays.add(text(calls[0], "StopPointRef"))
        veh = text(evj, "VehicleRef")
        if veh and text(evj, "Cancellation") != "true":
            l0 = calls[-1]
            by_vehicle.setdefault(veh, []).append({
                "ref": ref, "lineId": line_id, "rec": rec, "est": est,
                "a0": parse_time(text(calls[0], "AimedDepartureTime") or text(calls[0], "AimedArrivalTime")),
                "a1": parse_time(text(l0, "AimedArrivalTime") or text(l0, "AimedDepartureTime")),
                "e1": parse_time(text(l0, "ExpectedArrivalTime") or text(l0, "ExpectedDepartureTime")
                                 or text(l0, "AimedArrivalTime") or text(l0, "AimedDepartureTime")),
                "to": text(l0, "StopPointRef")})
        if ref in cov_journeys or lines[line_id]["code"] in cov_lines:
            continue
        f, last = calls[0], calls[-1]
        aimed = parse_time(text(f, "AimedDepartureTime") or text(f, "AimedArrivalTime"))
        end = parse_time(text(last, "AimedArrivalTime") or text(last, "AimedDepartureTime"))
        if not aimed or (end and end < now):
            continue
        since = (now - aimed).total_seconds() / 60
        if text(evj, "Cancellation") == "true":
            if since < -CANCEL_AHEAD_MIN:
                continue
            kind, level, delay = "cancelled", "missing", None
        else:
            if rec:
                continue   # har startet: forsinkelser underveis varsles ikke (fjernet 15.12. – for mange varsler)
        if text(evj, "Cancellation") != "true" and not rec:
            expected = parse_time(text(f, "ExpectedDepartureTime") or text(f, "ExpectedArrivalTime"))
            new_late = (expected - aimed).total_seconds() / 60 if expected else 0
            if new_late < NEW_TIME_MIN:                       # ingen ny tid
                reason, delay = "notime", since
            elif now < expected + timedelta(minutes=NEW_TIME_GRACE_MIN):
                reason, delay = "bigdelay", new_late          # ny tid, ikke passert: bare varsel ved stor forsinkelse
                if new_late < MISS_ACUTE_MIN:
                    continue
            else:
                reason, delay = "passed", since               # ny tid passert uten at avgangen har kjørt
            if delay < MISS_FOLLOWUP_MIN:
                continue
            kind = "late"
            level = "missing" if since >= MISS_ACUTE_MIN else "followup"

        out.append({"ref": ref, "kind": kind, "level": level, "line": lobj(line_id), "reason": reason if kind == "late" else None,
                    "dep": aimed.isoformat(), "since": round(since, 1), "delay": None if delay is None else round(delay, 1),
                    "expected": calls and (text(f, "ExpectedDepartureTime") or None),
                    "vehicle": text(evj, "VehicleRef"),
                    "calls": [ci(c, True) for c in rec] + [ci(c, False) for c in est]})

    # rekker trolig ikke neste tur: kjøretøyet kjører nå, og står også på en tur som ikke har startet
    alerted = {m["ref"] for m in out}
    for veh, trips in by_vehicle.items():
        trips.sort(key=lambda x: x["a0"] or now)
        for A, B in zip(trips, trips[1:]):
            if not (A["rec"] and A["est"]) or B["rec"] or not A["e1"] or not B["a0"]:
                continue   # A må være underveis, B ikke startet
            if A["a1"] and A["a1"] > B["a0"]:
                continue   # umulig etter planen (A slutter etter at B skal starte): kjøretøy-ID-en på B stemmer trolig ikke
            if B["ref"] in alerted or B["ref"] in cov_journeys or lines[B["lineId"]]["code"] in cov_lines:
                continue
            late = (A["e1"] - B["a0"]).total_seconds() / 60      # > 0: forrige tur ventes fram etter at neste skal gå
            if late < NEXT_TRIP_LATE_MIN:
                continue
            need_names.add(A["to"])
            out.append({"ref": B["ref"], "kind": "nexttrip", "level": "followup", "line": lobj(B["lineId"]), "reason": None,
                        "dep": B["a0"].isoformat(), "since": round((now - B["a0"]).total_seconds() / 60, 1),
                        "delay": round(late, 1), "expected": None, "vehicle": veh,
                        "prev": {"ref": A["ref"], "line": lobj(A["lineId"]), "aimedEnd": A["a1"] and A["a1"].isoformat(),
                                 "expectedEnd": A["e1"].isoformat(), "to": A["to"],
                                 "calls": [rtc(c, True) for c in A["rec"]] + [rtc(c, False) for c in A["est"]]},
                        "_quays": [text(c, "StopPointRef") for c in B["rec"] + B["est"]],
                        "calls": [ci(c, True) for c in B["rec"]] + [ci(c, False) for c in B["est"]]})

    # avganger uten sanntid (JourneyPlanner)
    try:
        check_nort(et_refs, now)
    except Exception:
        traceback.print_exc()
    for c in nort_state["candidates"]:
        if c["ref"] in et_refs or c["ref"] in cov_journeys or (lines.get(c["lineId"]) or {}).get("code") in cov_lines:
            continue
        aimed = parse_time(c["aimed"])
        since = (now - aimed).total_seconds() / 60
        det = nort_detail.get(c["ref"]) or []
        end = parse_time((det[-1].get("aimedArrivalTime") or det[-1].get("aimedDepartureTime")) if det else None)
        if since < MISS_FOLLOWUP_MIN or (end and end < now) or (not end and since > 90):
            continue
        if any(x.get("realtime") for x in det):
            continue   # har fått sanntid siden sist
        for x in det:
            remember_quay({"id": x["quay"]["id"], "name": x["quay"]["name"]})
        out.append({"ref": c["ref"], "kind": "nort", "level": "missing" if since >= MISS_ACUTE_MIN else "followup",
                    "line": lobj(c["lineId"]), "dep": aimed.isoformat(), "since": round(since, 1), "delay": None,
                    "expected": None, "vehicle": None,
                    "calls": [[x["quay"]["id"], x.get("aimedDepartureTime") or x.get("aimedArrivalTime"), None, False,
                               bool(x.get("cancellation"))] for x in det]})

    resolve_stop_names(sorted(q for q in need_names if q))
    for m in out:
        for c in m["calls"]:
            c[0] = stop_name_cache.get(c[0]) or c[0]
        m["from"] = m["calls"][0][0] if m["calls"] else None
        m["to"] = m["calls"][-1][0] if m["calls"] else None
        if m.get("prev"):
            pv = m["prev"]
            pv["to"] = stop_name_cache.get(pv["to"]) or pv["to"]
            # nåværende tur: [navn, rute, sanntid, avvik, passert, innstilt, berørt, lat, lon]
            calls = [[stop_name_cache.get(q) or q, a, tm, d, r, x, False, *(coord_for(q, stop_name_cache.get(q)) or [None, None])]
                     for q, a, tm, d, r, x in pv.pop("calls")]
            rec = [c for c in calls if c[4]]
            nxt = next((c for c in calls if not c[4]), None)
            ref_call = nxt or (rec[-1] if rec else None)
            pv["rt"] = {"status": "running", "delay": ref_call[3] if ref_call else None, "passed": len(rec), "total": len(calls),
                        "last": rec and {"name": rec[-1][0], "time": rec[-1][2], "delay": rec[-1][3]} or None,
                        "next": nxt and {"name": nxt[0], "time": nxt[2], "aimed": nxt[1]} or None,
                        "calls": calls, "flag": None, "stated": None}
            # neste tur: [navn, lat, lon] for kartet
            m["route"] = [[stop_name_cache.get(q) or q, *(coord_for(q, stop_name_cache.get(q)) or [None, None])]
                          for q in m.pop("_quays", [])]
    order = {"missing": 0, "followup": 1}
    out.sort(key=lambda m: (order[m["level"]], -m["since"]))
    return out


# ---------------------------------------------------------------- samle

def build():
    refresh_lines()
    now = datetime.now(timezone.utc)
    et_xml = http_get(ET_URL)
    sx_xml = http_get(SX_URL)
    punct = compute_punctuality(et_xml, now)
    situations = parse_situations(sx_xml, now)
    check_realtime(et_xml, situations, now)
    cb_created = mark_connect_bus(situations, sx_xml, now)
    day_stats = update_day_counts(situations, now)
    missing = missing_messages(et_xml, situations, now)

    active = [s for s in situations if s["status"] == "active"]
    upcoming = [s for s in situations if s["status"] == "upcoming"]

    cards = []
    for key, label, colour in CATEGORIES:
        p = punct[key]
        pct = round(100 * p["ontime"] / p["total"]) if p["total"] else None
        cards.append({
            "key": key, "label": label, "colour": colour,
            "percent": pct, "passings": p["total"], "early": p["early"],
            "activeDeviations": sum(1 for s in active if key in s["categories"]),
            "upcomingDeviations": sum(1 for s in upcoming if key in s["categories"]),
        })

    # Saker med flest berørte holdeplasser
    # Alle aktive saker, flest holdeplasser først (siden blar gjennom dem)
    top = sorted(active, key=lambda s: len(s["stops"]), reverse=True)

    # Én sak kan komme som flere meldinger (én per linje, saksnr. ...-1, -2 ... med samme tekst):
    # tell hver sak én gang per linje/holdeplass.
    def case_key(s):
        return ((s["id"] or "").rsplit("-", 1)[0], s["summary"])
    line_cases, stop_cases, line_obj = {}, {}, {}
    for s in active:
        for l in s["lines"]:
            line_obj[l["code"]] = l
            line_cases.setdefault(l["code"], set()).add(case_key(s))
        for name in s["stops"]:
            stop_cases.setdefault(name, set()).add(case_key(s))
    line_counts = {c: {"line": line_obj[c], "count": len(v)} for c, v in line_cases.items()}
    stop_counts = {n: len(v) for n, v in stop_cases.items()}
    top_lines = sorted(line_counts.values(), key=lambda x: -x["count"])[:5]
    top_stops = sorted(stop_counts.items(), key=lambda x: -x[1])[:5]

    def slim(s):
        keys = ("id", "summary", "created", "versioned", "description", "advice", "detail", "severity", "reportType", "periods",
                "progress", "source", "participant", "keywords", "reason", "otherLangs", "journeys", "coords",
                "realtime", "rtFlag", "start", "end", "lines", "stops", "lineStopTotal", "stopsOnLine", "wholeLine",
                "connectBus", "firstSeen")
        return {k: s[k] for k in keys} | {"stopCount": len(s["stops"])}

    # Pågående: nærmest ferdig først, deretter de uten sluttid (eldste først).
    # Da havner både "snart ferdig" og "ingen slutt satt" lett synlige for opprydding.
    def active_key(s):
        if s["end"]:
            return (0, parse_time(s["end"]).timestamp())
        return (1, parse_time(s["start"]).timestamp() if s["start"] else 0)

    active_sorted = sorted(active, key=active_key)
    upcoming_sorted = sorted(upcoming, key=lambda s: s["start"])

    return {
        "updated": now.isoformat(),
        "cards": cards,
        "activeCount": len(active),
        "upcomingCount": len(upcoming),
        "top": [slim(s) for s in top],
        "topLines": [{"line": x["line"], "count": x["count"]} for x in top_lines],
        "topStops": [{"name": n, "count": c} for n, c in top_stops],
        "active": [slim(s) for s in active_sorted],
        "upcoming": [slim(s) for s in upcoming_sorted],
        "connectBusCreated": cb_created,
        "dayStats": day_stats,             # avvik i dag: opprettet, startet, avsluttet, API (historikken ligger bare i avvik_per_dag.csv)
        "missing": missing,               # avganger som trolig mangler avviksmelding   # [saksnøkkel, opprettet] – siden teller dem som er opprettet i dag
    }


def worker():
    while True:
        t0 = time.time()
        try:
            state["data"] = build()
            state["error"] = None
            print(f"[{datetime.now():%H:%M:%S}] oppdatert på {time.time() - t0:.1f}s")
        except Exception as e:
            state["error"] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        time.sleep(max(5, REFRESH_SECONDS - (time.time() - t0)))


LOGIN_HTML = """<!DOCTYPE html>
<html lang="no"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Trafikkstatus – logg inn</title>
<style>
  * { box-sizing: border-box; margin: 0; }
  body { min-height: 100vh; display: flex; align-items: center; justify-content: center; background: #16181d; color: #e8eaed;
         font-family: "Segoe UI", system-ui, sans-serif; }
  form { background: #22262e; border-radius: 10px; padding: 32px 36px; width: min(360px, 92vw); display: flex; flex-direction: column; gap: 14px;
         border-top: 4px solid #3b9eff; }
  h1 { font-size: 20px; font-weight: 600; }
  label { font-size: 14px; color: #9aa1ad; }
  input[type=password] { font: inherit; font-size: 17px; padding: 10px 12px; border-radius: 6px; border: 1px solid #3a404b; background: #16181d; color: #e8eaed; }
  input[type=password]:focus { outline: 2px solid #3b9eff; border-color: transparent; }
  button { font: inherit; font-size: 16px; font-weight: 600; padding: 10px; border: 0; border-radius: 6px; background: #3b9eff; color: #0b1726; cursor: pointer; }
  button:hover { background: #62b1ff; }
  .err { color: #ff7a70; font-size: 14px; }
</style></head>
<body><form method="post" action="/login">
  <h1>Trafikkstatus og avviksmeldinger</h1>
  <label for="pw">Passord</label>
  <input id="pw" type="password" name="password" autocomplete="current-password" autofocus required>
  {{ERROR}}
  <input type="hidden" name="next" id="next">
  <button type="submit">Logg inn</button>
</form>
<script>document.getElementById("next").value = location.hash;</script>
</body></html>
"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---- innlogging (bare passord) ----
    def logged_in(self):
        if not PASSWORD:
            return True
        try:
            c = http.cookies.SimpleCookie(self.headers.get("Cookie") or "")
        except http.cookies.CookieError:
            return False
        m = c.get(LOGIN_COOKIE)
        return bool(m) and hmac.compare_digest(m.value.encode(), LOGIN_TOKEN.encode())

    def login_cookie(self, value, max_age):
        secure = "; Secure" if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else ""
        return f"{LOGIN_COOKIE}={value}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Lax{secure}"

    def redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header("Location", to)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def login_page(self, error=False, status=200):
        body = LOGIN_HTML.replace("{{ERROR}}", '<p class="err">Feil passord</p>' if error else "").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/login" or not PASSWORD:
            return self.send_error(405)
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        given = (form.get("password") or [""])[0]
        nxt = (form.get("next") or [""])[0]
        nxt = nxt if re.fullmatch(r"#[A-Za-z0-9_-]{0,40}", nxt) else ""   # bare f.eks. #arbeidsvisning
        if hmac.compare_digest(given.encode(), PASSWORD.encode()):
            return self.redirect("/" + nxt, self.login_cookie(LOGIN_TOKEN, LOGIN_MAX_AGE))
        time.sleep(1)  # bremser gjetting av passord
        self.login_page(error=True, status=401)

    def do_HEAD(self):
        # bare helsesjekken svarer på HEAD; filer serveres aldri utenom do_GET
        if self.path == "/healthz":
            self.send_response(200)
            self.end_headers()
        else:
            self.send_error(405)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/healthz":   # for vertstjenestens helsesjekk, uten passord og uten data
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if url.path == "/statistikk.csv":
            # skjult: bare med riktig nøkkel (STATS_KEY), ellers som om adressen ikke finnes. Krever ikke innlogging.
            # nøkkelen sammenlignes både som vanlig dekodet (+ = mellomrom) og bokstavelig (+ = +), så tegn som + i nøkkelen virker
            raw = next((v for k, _, v in (x.partition("=") for x in url.query.split("&")) if k == "nokkel"), "")
            keys = {(urllib.parse.parse_qs(url.query).get("nokkel") or [""])[0].strip(), urllib.parse.unquote(raw).strip()}
            if not STATS_KEY or not any(hmac.compare_digest(k.encode(), STATS_KEY.encode()) for k in keys):
                return self.send_error(404)
            if not stats["csv"]:   # riktig nøkkel, men første henting etter oppstart er ikke ferdig
                body = "Statistikken er ikke klar ennå (serveren har nettopp startet). Prøv igjen om et minutt.".encode("utf-8")
                self.send_response(503)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Retry-After", "60")
                self.end_headers()
                self.wfile.write(body)
                return
            body = ("\ufeff" + stats["csv"]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=avvik_per_dag.csv")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/login":
            return self.redirect("/") if self.logged_in() else self.login_page()
        if url.path == "/logout":
            return self.redirect("/login", self.login_cookie("", 0))
        if not self.logged_in():
            if url.path.startswith("/api/"):
                return self.send_json({"error": "login"}, 401)
            return self.redirect("/login")   # nettleseren tar med #arbeidsvisning videre
        qs = urllib.parse.parse_qs(url.query)
        if url.path == "/api/punct":
            d = punct_detail((qs.get("cat") or [""])[0])
            return self.send_json({"data": d} if d else {"error": "ukjent driftsart eller ingen data ennå"}, 200 if d else 404)
        if url.path == "/api/trip":
            d = trip_detail((qs.get("ref") or [""])[0])
            return self.send_json({"data": d} if d else {"error": "turen finnes ikke i siste time"}, 200 if d else 404)
        if self.path.startswith("/api/data"):
            body = json.dumps({"data": state["data"], "error": state["error"]}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path in ("/", "/index.html"):   # url.path: tåler ?underveis=0 o.l.
            if PASSWORD:
                # fornyer innloggingen ved hvert besøk, så den ikke går ut så lenge siden brukes
                body = (HERE / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Set-Cookie", self.login_cookie(LOGIN_TOKEN, LOGIN_MAX_AGE))
                self.end_headers()
                self.wfile.write(body)
                return
            self.path = "/index.html"
            return super().do_GET()
        self.send_error(404)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    print(f"Dashbord: http://localhost:{PORT}" + ("  (passordbeskyttet)" if PASSWORD else ""), flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
