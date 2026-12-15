"""Lager utviklingsloggen: skjermbilder av eldre versjoner (fra git) og PDF.

Hver versjon hentes ut med `git archive` til en midlertidig mappe og kjøres med sin egen server.py på en egen port,
med dagens ekte data fra Entur. Bildene viser altså hvordan versjonen så ut, men med dataene fra da skriptet ble kjørt.

Krever Playwright (som veilederen): python -m pip install playwright  (bruker installert Chrome)

Kjør fra mappen IOSS:
    python utvikling/lag_utviklingslogg.py           # bilder og PDF
    python utvikling/lag_utviklingslogg.py bilder    # bare bilder av versjonene
    python utvikling/lag_utviklingslogg.py bilder v5 v7   # bare noen versjoner
    python utvikling/lag_utviklingslogg.py pdf       # bare PDF
"""
import io, json, os, shutil, subprocess, sys, tarfile, tempfile, threading, time, urllib.request
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

from playwright.sync_api import sync_playwright

HER = os.path.dirname(os.path.abspath(__file__))
ROT = os.path.dirname(HER)
BILDER = os.path.join(HER, "bilder")

# commit, kort navn, om Arbeidsvisning skal tas med, og hva som skal klikkes på i Arbeidsvisning (CSS-velger)
VERSJONER = [
    ("9693fdb", "v1-forste-versjon-paa-nett", ".dv"),
    ("39e945f", "v2-varsler-og-connect-bus", "#rtBar .rti, .dv"),
    ("26f7bce", "v3-ny-oppstilling-og-rl", ".dv"),
    ("31d1203", "v4-neste-tur-og-api", "#ntBar .rti, #rtBar .rti, .dv"),
    ("db71d53", "v5-tolv-timer-og-underveis", "#rtBar .rti, .dv"),
    ("cdcca8b", "v6-lyst-tema-og-tilbakemelding", ".dv"),
    ("HEAD", "v7-naa", "#rtBar .rti, .dv"),
]
PORT0 = 8101


def hent_versjon(commit, mappe):
    data = subprocess.run(["git", "-C", ROT, "archive", commit], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        t.extractall(mappe, filter="data")


def vent_paa_data(port, frist=240):
    slutt = time.time() + frist
    while time.time() < slutt:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/data", timeout=10) as r:
                j = json.loads(r.read())
                if j.get("data"):
                    return True
        except Exception:
            pass
        time.sleep(4)
    return False


def lag_bilder(bare=None):
    """Én versjon om gangen: flere servere som henter fra Entur samtidig gir «429 Too Many Requests»."""
    os.makedirs(BILDER, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="iossversjoner-")
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="chrome")
            for i, (commit, navn, klikk) in enumerate(VERSJONER):
                if bare and not any(x in navn for x in bare):
                    continue
                d = os.path.join(tmp, navn)
                os.makedirs(d)
                hent_versjon(commit, d)
                port = PORT0 + i
                env = {k: v for k, v in os.environ.items() if k != "DASHBOARD_PASSWORD"}
                env.update(PORT=str(port), HOST="127.0.0.1", PYTHONIOENCODING="utf-8")
                pr = subprocess.Popen([sys.executable, "server.py"], cwd=d, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    print(navn, "venter på data …", flush=True)
                    if not vent_paa_data(port):
                        print("  fikk ikke data, hopper over")
                        continue
                    url = f"http://127.0.0.1:{port}/"
                    ctx = b.new_context(viewport={"width": 1920, "height": 1080}, locale="nb-NO", timezone_id="Europe/Oslo")
                    p = ctx.new_page()
                    p.goto(url)
                    p.wait_for_timeout(3500)
                    p.screenshot(path=os.path.join(BILDER, navn + "-storskjerm.png"))
                    ctx.close()
                    ctx = b.new_context(viewport={"width": 1680, "height": 1000}, locale="nb-NO", timezone_id="Europe/Oslo")
                    p = ctx.new_page()
                    p.goto(url + "#arbeidsvisning")
                    p.wait_for_timeout(3500)
                    try:
                        p.locator(klikk).first.click(timeout=3000)
                        p.wait_for_timeout(3500)
                    except Exception:
                        pass
                    p.screenshot(path=os.path.join(BILDER, navn + "-arbeidsvisning.png"))
                    ctx.close()
                    print("  bilder tatt", flush=True)
                finally:
                    pr.terminate()
                    try:
                        pr.wait(10)
                    except Exception:
                        pr.kill()
                time.sleep(20)   # skån Entur mellom versjonene
            b.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Statisk(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROT, **k)

    def log_message(self, *a):
        pass


def komprimer(b):
    """Lager mindre JPEG-kopier (bilder/*.jpg) av skjermbildene og skissene, så PDF-en ikke blir så stor."""
    kilder = [os.path.join(BILDER, f) for f in os.listdir(BILDER) if f.endswith(".png")]
    kilder += [os.path.join(ROT, f) for f in ("Skisse_av_hva_jeg_ønsker_å_lage.png", "Inspirasjon_dashboard_avviksmeldinger_fra_entur.png",
                                             "Inspirasjon_dashboard_oversikt_forsinkelse_fra_entur.png") if os.path.exists(os.path.join(ROT, f))]
    p = b.new_page()
    for k in kilder:
        navn = os.path.splitext(os.path.basename(k))[0]
        rel = os.path.relpath(k, ROT).replace(os.sep, "/")
        p.goto("http://127.0.0.1:8199/" + rel)
        data = p.evaluate("""() => { const i = document.images[0]; const w = Math.min(1600, i.naturalWidth);
            const c = document.createElement('canvas'); c.width = w; c.height = Math.round(i.naturalHeight * w / i.naturalWidth);
            c.getContext('2d').drawImage(i, 0, 0, c.width, c.height); return c.toDataURL('image/jpeg', 0.82).split(',')[1]; }""")
        import base64
        with open(os.path.join(BILDER, navn + ".jpg"), "wb") as f:
            f.write(base64.b64decode(data))
    p.close()


def lag_pdf():
    srv = ThreadingHTTPServer(("127.0.0.1", 8199), Statisk)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome")
        komprimer(b)
        p = b.new_page()
        p.goto("http://127.0.0.1:8199/utvikling/utviklingslogg.html")
        p.wait_for_load_state("networkidle")
        ut = os.path.join(HER, "Utviklingslogg.pdf")
        p.pdf(path=ut, format="A4", print_background=True, margin={"top": "14mm", "bottom": "16mm", "left": "14mm", "right": "14mm"},
              display_header_footer=True, header_template="<span></span>",
              footer_template="<div style='width:100%;font-size:8px;color:#888;padding:0 14mm;display:flex;justify-content:space-between'>"
                              "<span>Trafikkstatus og avviksmeldinger – utviklingslogg</span><span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>")
        b.close()
    srv.shutdown()
    print("PDF:", ut)


if __name__ == "__main__":
    hva = sys.argv[1:] or ["bilder", "pdf"]
    if "bilder" in hva:
        lag_bilder([x for x in hva if x.startswith("v")] or None)
    if "pdf" in hva:
        lag_pdf()
