"""Lager demodata til brukerveilederen.

Grunnlaget (grunnlag/) er et øyeblikksbilde av dashbordets egne API-svar (åpne data fra Entur, 15. des. 2026 ca. kl. 13:15).
Her gjøres det om til et oppdiktet, men realistisk eksempel:
  - alle RL-numre er byttet ut med oppdiktede
  - én melding får feil oppgitt forsinkelse («Stemmer ikke med sanntid»)
  - det legges til eksempler på alle varseltypene i den røde og den lilla stripa
Resultatet skrives til data/ og brukes av ../lag_veileder.py. Klokka i demoen er DEMO_NOW.

Kjør: python veileder/demo/lag_demodata.py
"""
import copy, glob, json, os, re
from datetime import datetime, timedelta, timezone

HER = os.path.dirname(os.path.abspath(__file__))
INN, UT = os.path.join(HER, "grunnlag"), os.path.join(HER, "data")
TZ = timezone(timedelta(hours=1))
DEMO_NOW = datetime(2026, 12, 15, 13, 15, 40, tzinfo=TZ)


def les(navn):
    with open(os.path.join(INN, navn), encoding="utf-8") as f:
        return json.load(f)


def iso(t):
    return t.isoformat() if t else None


def pt(s):
    return datetime.fromisoformat(s) if s else None


def hm(t):
    return t.astimezone(TZ).strftime("%H:%M")


d = les("data.json")["data"]
d["updated"] = iso((DEMO_NOW - timedelta(seconds=20)).astimezone(timezone.utc))
by_id = {m["id"]: m for m in d["active"] + d["upcoming"]}


def finn(slutt):
    return next(m for m in d["active"] if m["id"].endswith(slutt))


def skift_rt(rt, start, delay, now=DEMO_NOW):
    """Flytter en tur (realtime-objekt) så første rutetid blir `start`, med `delay` min avvik, og passert = sanntid <= now."""
    calls = rt["calls"]
    a0 = pt(calls[0][1])
    for c in calls:
        a = start + (pt(c[1]) - a0)
        tm = a + timedelta(minutes=delay)
        c[1], c[2], c[3], c[4], c[5] = iso(a), iso(tm), float(delay), tm <= now, False
    rec = [c for c in calls if c[4]]
    nxt = next((c for c in calls if not c[4]), None)
    rt.update(status="running" if rec and nxt else "notstarted" if not rec else "finished",
              delay=float(delay), passed=len(rec), total=len(calls))
    q = lambda c, r: {"quay": None, "name": c[0], "aimed": c[1], "time": c[2], "delay": c[3], "recorded": r, "cancelled": False}
    rt["last"] = q(rec[-1], True) if rec else None
    rt["next"] = q(nxt, False) if nxt else None
    return rt


# --- 1. Linje 60: meldingen sier ca. 10 min, sanntid viser ca. 17 min -> «Stemmer ikke med sanntid»
m60 = finn("79244-1")
m60["summary"] = "Avgangen er ca. 10 minutter forsinket"
m60["description"] = "Avgangen fra Vippetangen kl. 12:47 i retning Tonsenhagen er ca. 10 minutter forsinket. Dette skyldes kø."
m60["otherLangs"]["EN"] = {"summary": "Departure delayed by approximately 10 minutes",
                           "description": "The service from Vippetangen at 12:47 towards Tonsenhagen is approximately 10 minutes delayed due to congestion."}
m60.get("otherLangs", {}).pop("NN", None)
rt60 = m60["realtime"][0]
rt60["stated"] = 10
dl = round(rt60["delay"])
rt60.update(flag="mismatch", short=f"sanntid {dl} min", text=f"Stemmer ikke: {dl} min forsinket nå – meldingen sier ca. 10 min")
m60["rtFlag"] = {"kind": "mismatch", "text": rt60["text"], "short": rt60["short"]}

# --- 2. Linje 23: meldingen sier ca. 21 min, turen er underveis. Samme buss skal kjøre neste tur -> «Rekker trolig ikke neste tur»
m23 = finn("79245-1")
start23 = datetime(2026, 12, 15, 12, 34, tzinfo=TZ)
rt23 = skift_rt(m23["realtime"][0], start23, 24)
m23["summary"] = "Avgangen er ca. 21 minutter forsinket"
m23["description"] = "Avgangen fra Simensbråten kl. 12:34 i retning Lysakerlokket er ca. 21 minutter forsinket. Dette skyldes driftsmessige forhold."
m23["start"], m23["end"] = iso(start23), iso(start23 + timedelta(minutes=75))
m23["periods"] = [{"start": m23["start"], "end": m23["end"]}]
m23["created"] = iso(datetime(2026, 12, 15, 12, 49, 12, tzinfo=TZ))
m23["firstSeen"] = None
j23 = m23["journeys"][0]
j23["dep"] = hm(start23)
for jc, rc in zip(j23["calls"], rt23["calls"]):
    jc[1] = hm(pt(rc[1]))
aimed_end = pt(rt23["calls"][-1][1])
exp_end = pt(rt23["calls"][-1][2])
dep_b = aimed_end + timedelta(minutes=4)
rev = list(reversed(rt23["calls"]))
nexttrip = {
    "ref": "RUT:ServiceJourney:demo-23-lysaker", "kind": "nexttrip", "level": "followup", "line": j23["line"], "reason": None,
    "dep": iso(dep_b), "since": round((DEMO_NOW - dep_b).total_seconds() / 60, 1),
    "delay": round((exp_end - dep_b).total_seconds() / 60, 1), "expected": None, "vehicle": "1214",
    "prev": {"ref": rt23["ref"], "line": j23["line"], "aimedEnd": iso(aimed_end), "expectedEnd": iso(exp_end), "to": "Lysakerlokket",
             "rt": {k: copy.deepcopy(rt23[k]) for k in ("status", "delay", "passed", "total", "calls")} | {
                 "last": rt23["last"] and {"name": rt23["last"]["name"], "time": rt23["last"]["time"], "delay": rt23["last"]["delay"]},
                 "next": rt23["next"] and {"name": rt23["next"]["name"], "time": rt23["next"]["time"], "aimed": rt23["next"]["aimed"]},
                 "flag": None, "stated": None}},
    "route": [[c[0], c[7], c[8]] for c in rev],
    # neste tur går samme vei tilbake, med samme kjøretid mellom stoppene
    "calls": [[c[0], iso(dep_b + (aimed_end - pt(c[1]))), None, False, False] for c in rev],
}
for c in nexttrip["prev"]["rt"]["calls"]:
    c[6] = False

# --- 3. Linje 515: Connect Bus-melding via API, nettopp kommet inn (lyser gult)
mcb = finn("3baf92ed5ba8e6")
mcb["created"] = iso(DEMO_NOW - timedelta(minutes=1, seconds=10))
mcb["firstSeen"] = iso((DEMO_NOW - timedelta(seconds=40)).astimezone(timezone.utc))

# --- 4. Linje 515 en tidligere avgang: 24 min forsinket underveis, uten melding -> «Mangler avviksmelding»
rt515 = skift_rt(copy.deepcopy(mcb["realtime"][0]), datetime(2026, 12, 15, 12, 30, tzinfo=TZ), 24)
nxt = rt515["next"]
enroute = {
    "ref": "RUT:ServiceJourney:demo-515-enroute", "kind": "enroute", "level": "missing", "line": mcb["lines"][0], "reason": None,
    "nextStop": nxt["name"], "dep": rt515["calls"][0][1], "since": round((DEMO_NOW - pt(rt515["calls"][0][1])).total_seconds() / 60, 1),
    "delay": 24.0, "expected": None, "vehicle": "6037",
    "rt": {"status": "running", "delay": 24.0, "passed": rt515["passed"], "total": rt515["total"],
           "last": {"name": rt515["last"]["name"], "time": rt515["last"]["time"], "delay": 24.0},
           "next": {"name": nxt["name"], "time": nxt["time"], "aimed": nxt["aimed"]},
           "calls": [c[:6] + [False] + c[7:] for c in rt515["calls"]], "flag": None, "stated": None},
    "calls": [[c[0], c[1], c[2], c[4], False] for c in rt515["calls"]],
}


# --- 5. Avganger uten sanntid / innstilt / forsinket til start (stoppnavn og rutetider fra ekte turer)
def tur(fil, start):
    fil = os.path.basename(next(f for f in glob.glob(os.path.join(INN, "trips", "*.json")) if f.endswith(fil)))
    t = les(os.path.join("trips", fil))["data"]
    a0 = pt(t["calls"][0][1])
    return t["line"], [[c[0], iso(start + (pt(c[1]) - a0))] for c in t["calls"]]


def varsel(fil, start, kind, level, **x):
    line, calls = tur(fil, start)
    line = {k: line[k] for k in ("code", "colour", "textColour")}
    since = round((DEMO_NOW - start).total_seconds() / 60, 1)
    return {"ref": f"RUT:ServiceJourney:demo-{line['code']}-{kind}", "kind": kind, "level": level, "line": line,
            "reason": x.get("reason"), "nextStop": None, "dep": iso(start), "since": since, "delay": x.get("delay"),
            "expected": x.get("expected"), "vehicle": x.get("vehicle"),
            "calls": [[n, a, None, False, kind == "cancelled"] for n, a in calls], "from": calls[0][0], "to": calls[-1][0]}


nort365 = varsel("b90ff33.json", datetime(2026, 12, 15, 12, 51, tzinfo=TZ), "nort", "missing")
canc31 = varsel("e8c3d4b.json", datetime(2026, 12, 15, 13, 32, tzinfo=TZ), "cancelled", "missing", vehicle=None)
s25 = datetime(2026, 12, 15, 13, 2, tzinfo=TZ)
late25 = varsel("1d92b66.json", s25, "late", "followup", reason="notime", delay=round((DEMO_NOW - s25).total_seconds() / 60, 1),
                expected=iso(s25), vehicle="2251")
for m in (enroute,):
    m["from"], m["to"] = m["calls"][0][0], m["calls"][-1][0]
nexttrip["from"], nexttrip["to"] = nexttrip["calls"][0][0], nexttrip["calls"][-1][0]

d["missing"] = sorted([nort365, canc31, late25, enroute, nexttrip],
                      key=lambda m: ({"missing": 0, "followup": 1}[m["level"]], -m["since"]))
d["connectBusCreated"] = [[m["id"], m["created"]] for m in d["active"] + d["upcoming"] if m.get("connectBus")]

# --- 6. Oppdiktede RL-numre
txt = json.dumps({"data": d, "error": None}, ensure_ascii=False)
txt = re.sub(r"SituationNumber:2026-(\d{5})", lambda m: f"SituationNumber:2026-{int(m.group(1)) - 35000}", txt)

os.makedirs(os.path.join(UT, "trips"), exist_ok=True)
with open(os.path.join(UT, "data.json"), "w", encoding="utf-8") as f:
    f.write(txt)
for p in glob.glob(os.path.join(INN, "punct_*.json")) + glob.glob(os.path.join(INN, "trips", "*.json")):
    rel = os.path.relpath(p, INN)
    with open(p, encoding="utf-8") as f, open(os.path.join(UT, rel), "w", encoding="utf-8") as g:
        g.write(f.read())
print("Demodata skrevet til", UT, "– klokke", DEMO_NOW.isoformat())
