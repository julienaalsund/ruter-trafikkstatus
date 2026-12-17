"""
Trafikkstatus-dashbord – henter sanntidsdata for Ruter fra Entur hvert minutt.

Start:  python server.py
Åpne:   http://localhost:8000

På nett (f.eks. Render) styres serveren med miljøvariabler:
  PORT                 porten tjenesten skal lytte på (settes av Render). Når den er satt, lyttes det på alle adresser.
  DASHBOARD_PASSWORD   passord for siden (egen innloggingsside, bare passord). Ikke satt = ingen innlogging (lokalt).
  ET_CLIENT_NAME       navnet serveren oppgir til Entur
  STATS_KEY            nøkkel for å laste ned bruksstatistikken: /statistikk.csv?nokkel=<STATS_KEY>. Ikke satt = bare innlogget.
  GIST_TOKEN, GIST_ID  lagrer bruksstatistikken i en GitHub Gist, så den overlever at Render sover eller starter på nytt.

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
import signal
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
# Meldinger som oppgir MER forsinkelse enn sanntid viser (kjørt inn / sanntid lavere) varsles ikke når meldingen kan være et
# varsel om det som kommer: f.eks. en buss som står og venter (strøing), der sanntiden henger etter og forsinkelsen vokser.
RT_FRESH_MIN = 15         # ... de første 15 min etter at meldingen er opprettet eller sist endret
RT_GROWING_WINDOW_MIN = 10  # ... eller når forsinkelsen har økt med minst RT_GROWING_MIN min de siste 10 min
RT_GROWING_MIN = 3
delay_hist = {}           # tur-id -> [(tid, forsinkelse)] siste RT_GROWING_WINDOW_MIN min (bare i minnet)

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
    Husker når meldingene ble sett første gang."""
    global first_seen_ready
    cb = connect_bus_lines()
    for sit in situations:
        sit["connectBus"] = bool(cb & {l["code"] for l in sit["lines"]}) and not RL_NUMBER_RE.search(sit["id"] or "")
        if sit["id"] not in first_seen:
            first_seen[sit["id"]] = now.isoformat() if first_seen_ready else None
        sit["firstSeen"] = first_seen[sit["id"]]
    first_seen_ready = True



# ---------------------------------------------------------------- bruksstatistikk (/statistikk)
# Teller hvordan dashbordet brukes, per døgn (norsk tid). Bare mens serveren er våken, og det er poenget: tallene gjelder bruken.
#   minutesUp   - minutter serveren har hentet data          minutesUsed - minutter minst én side var åpen
#   browsers    - unike nettlesere (tilfeldig ID i nettleseren, lagret som hash) · browsersBig / browsersWork per visning
#   newDev      - nye avviksmeldinger som dukket opp mens serveren var våken
#   clicks      - klikk på avvik og varsler per sted (Arbeidsvisning) · clicksApi - hvorav på API-meldinger
#                 og klikk på RuterLogg-lenker (rl_list, rl_red, rl_drawer) · clicksRl - sum RL-klikk
#   apiOpen     - snitt andel API-meldinger blant de åpne meldingene (til sammenligning med klikkene)
# Ingen navn, IP-adresser e.l. lagres. Lagres i usage_stats.json, og i en GitHub Gist hvis GIST_TOKEN og GIST_ID er satt,
# så historikken overlever at Render sover eller starter på nytt (Render har ikke fast disk).
USAGE_FILE = HERE / "usage_stats.json"
USAGE_CSV = HERE / "bruk_per_dag.csv"
GIST_TOKEN = (os.environ.get("GIST_TOKEN") or "").strip() or None
GIST_ID = (os.environ.get("GIST_ID") or "").strip() or None
GIST_FILE = "trafikkstatus_bruk.json"
GIST_SAVE_SECONDS = 600
CLICK_SOURCES = ["red", "purple", "new", "end", "start", "wide", "none", "top", "punct", "info", "feedback", "rl_list", "rl_red", "rl_drawer"]
RL_SOURCES = ("rl_list", "rl_red", "rl_drawer")   # klikk på RuterLogg-lenker: i raden i et felt, i den røde stripa, i detaljpanelet
NOT_MSG = ("punct", "info", "feedback") + RL_SOURCES   # klikk som ikke åpner et avvik
usage_lock = threading.Lock()
usage = {"day": None, "today": None, "history": {}, "seen": {}, "reviews": [], "dirty": False, "savedGist": 0.0}


def oslo_day(dt):
    """Dato i norsk tid (YYYY-MM-DD). Sommertid fra siste søndag i mars til siste søndag i oktober, kl. 01 UTC.
    Regnes ut selv, fordi Python på Windows ofte mangler tidssonedata."""
    dt = dt.astimezone(timezone.utc)
    def last_sunday(month):
        d = datetime(dt.year, month + 1, 1, 1, tzinfo=timezone.utc) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    offset = 2 if last_sunday(3) <= dt < last_sunday(10) else 1
    local = dt + timedelta(hours=offset)
    return local.date().isoformat(), local.hour * 60 + local.minute


def empty_day():
    return {"minutesUp": set(), "minutesUsed": set(), "browsers": set(), "browsersBig": set(), "browsersWork": set(),
            "newDev": set(), "clicks": {}, "clicksApi": 0, "apiOpenSum": 0.0, "apiOpenN": 0}


def day_summary(d):
    """Én dag som tall (til historikken, CSV og /api/stats)."""
    clicks = {k: d["clicks"].get(k, 0) for k in CLICK_SOURCES if d["clicks"].get(k)}
    msg_clicks = sum(v for k, v in d["clicks"].items() if k not in NOT_MSG)   # bare klikk på avviksmeldinger og varsler
    return {"minutesUp": len(d["minutesUp"]), "minutesUsed": len(d["minutesUsed"]), "browsers": len(d["browsers"]),
            "browsersBig": len(d["browsersBig"]), "browsersWork": len(d["browsersWork"]), "newDev": len(d["newDev"]),
            "clicks": clicks, "clicksMsg": msg_clicks, "clicksApi": d["clicksApi"], "clicksRl": sum(d["clicks"].get(k, 0) for k in RL_SOURCES),
            "apiOpenPct": round(100 * d["apiOpenSum"] / d["apiOpenN"], 1) if d["apiOpenN"] else None}


def usage_json():
    t = usage["today"]
    return {"day": usage["day"], "today": {k: sorted(v) if isinstance(v, set) else v for k, v in t.items()} if t else None,
            "history": usage["history"], "seen": usage["seen"], "reviews": usage["reviews"]}


def usage_restore(d):
    if not isinstance(d, dict) or not isinstance(d.get("history", {}), dict):
        return False
    usage["history"] = dict(d.get("history") or {})
    usage["seen"] = dict(d.get("seen") or {})
    usage["reviews"] = list(d.get("reviews") or [])
    usage["day"], usage["today"] = d.get("day"), None
    if d.get("today"):
        t = empty_day()
        for k, v in d["today"].items():
            if k in t:
                t[k] = set(v) if isinstance(t[k], set) else v
        usage["today"] = t
    return True


def gist_request(method, body=None):
    req = urllib.request.Request(f"https://api.github.com/gists/{GIST_ID}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json",
                                          "User-Agent": "trafikkstatus-dashboard", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def usage_load():
    """Ved oppstart: fra gisten hvis den er satt opp (overlever Render-omstart), ellers fra fila."""
    if GIST_TOKEN and GIST_ID:
        try:
            f = gist_request("GET")["files"].get(GIST_FILE)
            if f and f.get("content") and usage_restore(json.loads(f["content"])):
                print(f"Bruksstatistikk hentet fra gist ({len(usage['history'])} dager)", flush=True)
                return
        except Exception as e:
            print(f"Kunne ikke hente bruksstatistikk fra gist: {type(e).__name__}: {e}", flush=True)
    try:
        usage_restore(json.loads(USAGE_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass


def usage_save(force_gist=False):
    """Lagrer til fil (og CSV) hver gang, til gisten hvert GIST_SAVE_SECONDS sekund, ved ny dag og når serveren stoppes."""
    with usage_lock:
        if not usage["dirty"] and not force_gist:
            return
        text_json = json.dumps(usage_json(), ensure_ascii=False)
        csv = usage_csv()
        usage["dirty"] = False
    for path, content, enc in ((USAGE_FILE, text_json, "utf-8"), (USAGE_CSV, csv, "utf-8-sig")):
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(content, encoding=enc)
            tmp.replace(path)
        except OSError as e:
            print(f"Kunne ikke lagre {path.name}: {e}", flush=True)
    if GIST_TOKEN and GIST_ID and (force_gist or time.time() - usage["savedGist"] >= GIST_SAVE_SECONDS):
        try:
            gist_request("PATCH", {"files": {GIST_FILE: {"content": text_json}}})
            usage["savedGist"] = time.time()
        except Exception as e:
            print(f"Kunne ikke lagre bruksstatistikk i gist: {type(e).__name__}: {e}", flush=True)


def usage_today(now=None):
    """Dagens teller. Ved ny dag flyttes gårsdagen til historikken (som tall), og gisten oppdateres."""
    day, minute = oslo_day(now or datetime.now(timezone.utc))
    rolled = False
    if usage["day"] != day:
        if usage["day"] and usage["today"]:
            usage["history"][usage["day"]] = day_summary(usage["today"])
            rolled = True
        usage["day"], usage["today"] = day, empty_day()
    return usage["today"], minute, rolled


def usage_tick(situations, now):
    """Fra hver henting: minutt serveren var våken, nye meldinger, og andelen API-meldinger blant de åpne."""
    with usage_lock:
        t, minute, rolled = usage_today(now)
        t["minutesUp"].add(minute)
        day = usage["day"]
        for s in situations:
            if s["firstSeen"] and oslo_day(parse_time(s["firstSeen"]))[0] == day:
                t["newDev"].add(s["id"])
        if situations:
            t["apiOpenSum"] += sum(1 for s in situations if s["connectBus"]) / len(situations)
            t["apiOpenN"] += 1
        usage["dirty"] = True
    usage_save(force_gist=rolled)


def browser_hash(b):
    return hashlib.sha256(("trafikkstatus:" + b).encode()).hexdigest()[:16] if b and len(b) <= 64 else None


def usage_seen(b, mode):
    """Fra /api/data (hvert minutt fra hver åpen side): nettleser og visning."""
    h = browser_hash(b)
    with usage_lock:
        t, minute, _ = usage_today()
        t["minutesUsed"].add(minute)
        if h:
            t["browsers"].add(h)
            (t["browsersWork"] if mode == "work" else t["browsersBig"]).add(h)
        usage["dirty"] = True


def usage_click(b, src, api):
    if src not in CLICK_SOURCES:
        return
    h = browser_hash(b)
    with usage_lock:
        t, minute, _ = usage_today()
        t["clicks"][src] = t["clicks"].get(src, 0) + 1
        if api and src not in NOT_MSG:
            t["clicksApi"] += 1
        if h:
            t["browsers"].add(h)
            t["browsersWork"].add(h)
        usage["dirty"] = True


def usage_csv():
    """Semikolon-separert (norsk Excel), eldste dag først, dagens rad sist (oppdateres hvert minutt)."""
    days = dict(usage["history"])
    if usage["today"]:
        days[usage["day"]] = day_summary(usage["today"])
    num = lambda x: "" if x is None else str(x).replace(".", ",")
    rows = ["dato;minutter_oppe;minutter_i_bruk;nettlesere;storskjerm;arbeidsvisning;nye_avvik;klikk_avvik;klikk_api;klikk_rl;api_andel_aapne_pst;"
            + ";".join(f"klikk_{k}" for k in CLICK_SOURCES)]
    for d, v in sorted(days.items()):
        rows.append(";".join([d] + [num(v.get(k)) for k in ("minutesUp", "minutesUsed", "browsers", "browsersBig", "browsersWork",
                                                             "newDev", "clicksMsg", "clicksApi", "clicksRl", "apiOpenPct")]
                             + [num((v.get("clicks") or {}).get(k, 0)) for k in CLICK_SOURCES]))
    return "\r\n".join(rows) + "\r\n"


# ---------------------------------------------------------------- «sett»-markering av varsler (felles for alle brukere)
# Et varsel i den røde eller lilla stripa kan markeres som sett, med grunn og kort kommentar. Det skjules da for alle (også Storskjerm)
# og vises under «Sett». Hver markering logges til «Vurderte varsler» på /statistikk, med teksten på varselet og hvor lenge det
# hadde stått før noen markerte det. Det lagres ikke hvem som markerte. Lagres sammen med bruksstatistikken (fil og gist).
#   nøkler: "miss:<tur-id>" (mangler melding / følg opp / neste tur) og "rt:<meldings-id>" (stemmer ikke med sanntid)
SEEN_REASONS = {"operator": "Snakket med operatør", "coming": "Melding kommer", "noneed": "Trenger ikke melding", "other": "Annet", "": ""}
SEEN_COMMENT_MAX = 200
SEEN_GONE_KEEP = timedelta(hours=2)    # markeringen beholdes så lenge etter at varselet forsvant (om det kommer tilbake)
REVIEWS_KEEP = timedelta(days=90)
alert_first = {}                       # varselnøkkel -> første gang serveren så varselet (ISO), bare i minnet


def clean_text(s, n):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(s or "")).strip()[:n]


def alert_keys_tick(missing, situations, now):
    """Fra hver henting: når hvert varsel først ble sett, og opprydding i markeringer for varsler som er borte."""
    keys = {"miss:" + m["ref"] for m in missing} | {"rt:" + s["id"] for s in situations if s.get("rtFlag")}
    iso = now.isoformat()
    for k in keys:
        alert_first.setdefault(k, iso)
    for k in [k for k in alert_first if k not in keys]:
        del alert_first[k]
    with usage_lock:
        for k, v in list(usage["seen"].items()):
            if k in keys:
                v.pop("goneAt", None)
            elif not v.get("goneAt"):
                v["goneAt"] = iso
            elif now - parse_time(v["goneAt"]) > SEEN_GONE_KEEP:
                del usage["seen"][k]
        cut = now - REVIEWS_KEEP
        usage["reviews"] = [r for r in usage["reviews"] if (parse_time(r.get("at")) or now) >= cut]
        usage["dirty"] = True


def seen_mark(ev):
    key = clean_text(ev.get("key"), 160)
    if not re.fullmatch(r"(miss|rt):[\w:.\-]+", key):
        return False
    reason = ev.get("reason") if ev.get("reason") in SEEN_REASONS else ""
    comment = clean_text(ev.get("comment"), SEEN_COMMENT_MAX)
    info = ev.get("info") if isinstance(ev.get("info"), dict) else {}
    now = datetime.now(timezone.utc)
    first = alert_first.get(key)
    entry = {"at": now.isoformat(), "key": key, "reason": reason, "comment": comment, "alertAt": first,
             "minutes": round((now - parse_time(first)).total_seconds() / 60) if first else None,
             **{k: clean_text(info.get(k), 200) for k in ("type", "line", "dep", "text")}}
    with usage_lock:
        usage["seen"][key] = {"at": entry["at"], "reason": reason, "comment": comment}
        usage["reviews"].append(entry)
        usage["dirty"] = True
    return True


def seen_undo(ev):
    key = clean_text(ev.get("key"), 160)
    with usage_lock:
        if usage["seen"].pop(key, None) is None:
            return False
        for r in reversed(usage["reviews"]):
            if r.get("key") == key and not r.get("undoneAt"):
                r["undoneAt"] = datetime.now(timezone.utc).isoformat()   # «Vis igjen»: markeringen angres, men blir stående i loggen
                break
        usage["dirty"] = True
    return True


def seen_public():
    with usage_lock:
        return {k: {"at": v["at"], "reason": v["reason"], "reasonText": SEEN_REASONS.get(v["reason"], ""), "comment": v["comment"]}
                for k, v in usage["seen"].items()}


def reviews_csv():
    rows = ["markert;varsel_kom;minutter_til_markert;type;linje;avgang;varseltekst;grunn;kommentar;angret"]
    q = lambda x: '"' + str(x or "").replace('"', '""') + '"'
    def local(x):   # norsk tid, «YYYY-MM-DD HH:MM»
        t = parse_time(x)
        if not t:
            return ""
        d, m = oslo_day(t)
        return f"{d} {m // 60:02d}:{m % 60:02d}"
    for r in usage["reviews"]:
        rows.append(";".join([local(r.get("at")), local(r.get("alertAt")),
                              str(r.get("minutes") if r.get("minutes") is not None else ""), q(r.get("type")), q(r.get("line")),
                              q(r.get("dep")), q(r.get("text")), q(SEEN_REASONS.get(r.get("reason"), "")), q(r.get("comment")),
                              "ja" if r.get("undoneAt") else ""]))
    return "\r\n".join(rows) + "\r\n"


def stats_snapshot():
    """Til /statistikk: nå (fra siste henting), bruk i dag og bruk dag for dag (nyeste først)."""
    d = state["data"] or {}
    miss = d.get("missing") or []
    open_msgs = (d.get("active") or []) + (d.get("upcoming") or [])
    now = {
        "updated": d.get("updated"), "active": d.get("activeCount"), "upcoming": d.get("upcomingCount"),
        "api": sum(1 for s in open_msgs if s.get("connectBus")),
        "alerts": {"missing": sum(1 for m in miss if m["level"] == "missing"),
                   "followup": sum(1 for m in miss if m["level"] == "followup" and m["kind"] != "nexttrip"),
                   "rtflag": sum(1 for s in open_msgs if s.get("rtFlag")),
                   "nexttrip": sum(1 for m in miss if m["kind"] == "nexttrip")},
        "cards": [{k: c[k] for k in ("key", "label", "colour", "percent", "passings")} for c in d.get("cards") or []],
    }
    with usage_lock:
        today = {"day": usage["day"], **day_summary(usage["today"])} if usage["today"] else None
        hist = [{"day": k, **v} for k, v in sorted(usage["history"].items(), reverse=True)]
        cut = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        reviews = [dict(r, reasonText=SEEN_REASONS.get(r.get("reason"), "")) for r in usage["reviews"] if r.get("at", "") >= cut][::-1]
    return {"now": now, "today": today, "history": hist, "reviews": reviews, "gist": bool(GIST_TOKEN and GIST_ID), "error": state["error"]}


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
    Sier meldingen MER enn sanntid, varsles det ikke de første RT_FRESH_MIN min etter at meldingen ble opprettet/endret,
    eller mens forsinkelsen øker (minst RT_GROWING_MIN min siste RT_GROWING_WINDOW_MIN min). Sier den mindre, varsles det med en gang.
      finished  - avgangen har kjørt siste stopp, men meldingen er fortsatt aktiv
      cancelled - avgangen er innstilt, men meldingen sier bare forsinket
      runs      - meldingen sier innstilt, men avgangen har passert (berørte) stopp
    """
    root = ET.fromstring(et_xml)
    index = {}
    window = now - timedelta(minutes=RT_GROWING_WINDOW_MIN)
    for ref in [r for r, h in delay_hist.items() if not h or h[-1][0] < window]:
        del delay_hist[ref]   # turer som ikke er sjekket på en stund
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
                h = delay_hist.setdefault(j["ref"], [])
                h.append((now, delay))
                h[:] = [x for x in h if x[0] >= window]
                growing = delay - min(d for _, d in h) >= RT_GROWING_MIN      # bussen mister fortsatt tid
                changed = [t for t in (parse_time(sit.get("created")), parse_time(sit.get("versioned"))) if t]
                fresh = bool(changed) and now - max(changed) < timedelta(minutes=RT_FRESH_MIN)
                if delay < stated and (growing or fresh):
                    pass   # meldingen sier mer enn sanntid ennå viser, og kan godt ende med å stemme: vent
                elif delay < RT_CAUGHT_UP_MIN <= stated:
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
    fra avgangstiden), eller aktive meldinger på hele linjen. En linjemelding gjelder hele linjen når den
      1. ikke har holdeplasser, eller
      2. har alle holdeplassene på linjen (wholeLine). Ruter legger ofte inn alle holdeplassene, f.eks. «Linje 75C er innstilt».
    En melding på bare noen holdeplasser (f.eks. én stengt holdeplass) dekker ikke avgangene."""
    journeys, lines = set(), set()
    for sit in situations:
        for j in sit.get("journeys") or []:
            journeys.add(j["ref"])
        if sit["status"] != "active" or sit.get("journeys"):
            continue
        if not sit.get("quays") or sit.get("wholeLine"):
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
    mark_connect_bus(situations, sx_xml, now)
    missing = missing_messages(et_xml, situations, now)
    usage_tick(situations, now)
    alert_keys_tick(missing, situations, now)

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
        if urllib.parse.urlparse(self.path).path in ("/api/seen", "/api/unseen"):   # «sett»-markering av varsler
            if not self.logged_in():
                return self.send_json({"error": "login"}, 401)
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            try:
                ev = json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
            except ValueError:
                ev = {}
            ok = isinstance(ev, dict) and (seen_mark(ev) if self.path.startswith("/api/seen") else seen_undo(ev))
            if ok:
                threading.Thread(target=usage_save, daemon=True).start()
            return self.send_json({"ok": bool(ok), "seen": seen_public()}, 200 if ok else 400)
        if urllib.parse.urlparse(self.path).path == "/api/event":   # bruksstatistikk: klikk fra Arbeidsvisning
            if not self.logged_in():
                return self.send_json({"error": "login"}, 401)
            n = min(int(self.headers.get("Content-Length") or 0), 2048)
            try:
                ev = json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
                usage_click(str(ev.get("b") or ""), str(ev.get("src") or ""), bool(ev.get("api")))
            except (ValueError, AttributeError):
                pass
            self.send_response(204)
            self.end_headers()
            return
        if urllib.parse.urlparse(self.path).path != "/login" or not PASSWORD:
            return self.send_error(405)
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        given = (form.get("password") or [""])[0]
        nxt = (form.get("next") or [""])[0]
        nxt = nxt if re.fullmatch(r"#[A-Za-z0-9_-]{0,40}", nxt) else ""   # bare f.eks. #arbeidsvisning
        if hmac.compare_digest(given.encode(), PASSWORD.encode()):
            to = "/statistikk" if nxt == "#statistikk" else "/" + nxt
            return self.redirect(to, self.login_cookie(LOGIN_TOKEN, LOGIN_MAX_AGE))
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
            key_ok = bool(STATS_KEY) and any(hmac.compare_digest(k.encode(), STATS_KEY.encode()) for k in keys)
            if not key_ok and not self.logged_in():   # innlogget (eller lokalt uten passord) kan laste ned uten nøkkel
                return self.send_error(404)
            if not usage["day"]:   # riktig nøkkel, men første henting etter oppstart er ikke ferdig
                body = "Statistikken er ikke klar ennå (serveren har nettopp startet). Prøv igjen om et minutt.".encode("utf-8")
                self.send_response(503)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Retry-After", "60")
                self.end_headers()
                self.wfile.write(body)
                return
            reviews = (urllib.parse.parse_qs(url.query).get("type") or [""])[0] == "vurderinger"   # ?type=vurderinger: vurderte varsler
            with usage_lock:
                body = ("\ufeff" + (reviews_csv() if reviews else usage_csv())).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f"attachment; filename={'vurderte_varsler' if reviews else 'bruk_per_dag'}.csv")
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
            if url.path == "/statistikk":
                return self.redirect("/login#statistikk")   # tilbake til statistikken etter innlogging
            return self.redirect("/login")   # nettleseren tar med #arbeidsvisning videre
        if url.path == "/statistikk":   # statistikkside, ikke lenket fra dashbordet
            body = (HERE / "statistikk.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if PASSWORD:
                self.send_header("Set-Cookie", self.login_cookie(LOGIN_TOKEN, LOGIN_MAX_AGE))
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/api/stats":
            return self.send_json({"data": stats_snapshot()}, 200)
        qs = urllib.parse.parse_qs(url.query)
        if url.path == "/api/punct":
            d = punct_detail((qs.get("cat") or [""])[0])
            return self.send_json({"data": d} if d else {"error": "ukjent driftsart eller ingen data ennå"}, 200 if d else 404)
        if url.path == "/api/trip":
            d = trip_detail((qs.get("ref") or [""])[0])
            return self.send_json({"data": d} if d else {"error": "turen finnes ikke i siste time"}, 200 if d else 404)
        if self.path.startswith("/api/data"):
            usage_seen((qs.get("b") or [""])[0], (qs.get("m") or [""])[0])   # bruksstatistikk: nettleser og visning
            body = json.dumps({"data": state["data"], "error": state["error"], "seen": seen_public()}, ensure_ascii=False).encode()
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


def usage_saver():
    while True:   # lagrer bruksstatistikken jevnlig også når ingen henting skjer (f.eks. bare klikk)
        time.sleep(60)
        usage_save()


def on_stop(signum, frame):
    usage_save(force_gist=True)   # Render sender SIGTERM før tjenesten stoppes eller sovner
    raise SystemExit(0)


if __name__ == "__main__":
    usage_load()
    signal.signal(signal.SIGTERM, on_stop)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=usage_saver, daemon=True).start()
    print(f"Dashbord: http://localhost:{PORT}" + ("  (passordbeskyttet)" if PASSWORD else ""), flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
