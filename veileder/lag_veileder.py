"""Lager brukerveilederen: skjermbilder, PDF og video, med demodata (ikke ekte drift).

Krever Playwright (bare på egen maskin, ikke på Render):
    python -m pip install playwright
    python -m playwright install ffmpeg
Bruker Chrome som er installert på maskinen.

Kjør fra mappen IOSS:
    python veileder/lag_veileder.py            # alt
    python veileder/lag_veileder.py bilder     # bare skjermbilder
    python veileder/lag_veileder.py pdf        # bare PDF (bruker eksisterende bilder)
    python veileder/lag_veileder.py video      # bare video

Demodataene ligger i demo/data og lages med demo/lag_demodata.py.
"""
import json, os, shutil, sys, threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from playwright.sync_api import sync_playwright

HER = os.path.dirname(os.path.abspath(__file__))
ROT = os.path.dirname(HER)
DATA = os.path.join(HER, "demo", "data")
BILDER = os.path.join(HER, "bilder")
PORT = 8765
URL = f"http://127.0.0.1:{PORT}/"
DEMO_NOW = datetime(2026, 12, 15, 13, 15, 40, tzinfo=timezone(timedelta(hours=1)))


# ---------------------------------------------------------------- demoserver: index.html + demodata på de samme adressene som server.py
class Demo(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json; charset=utf-8", code=200):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def fil(self, *p):
        with open(os.path.join(*p), "rb") as f:
            return f.read()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            return self.send(self.fil(ROT, "index.html"), "text/html; charset=utf-8")
        if u.path == "/api/data":
            return self.send(self.fil(DATA, "data.json"))
        if u.path == "/api/punct":
            return self.send(self.fil(DATA, f"punct_{q.get('cat', [''])[0]}.json"))
        if u.path == "/api/trip":
            ref = q.get("ref", [""])[0].split(":")[-1]
            p = os.path.join(DATA, "trips", ref + ".json")
            if os.path.exists(p):
                return self.send(self.fil(p))
            return self.send(json.dumps({"data": None, "error": "ukjent tur"}), code=404)
        if u.path.startswith("/veileder/"):
            p = os.path.normpath(os.path.join(ROT, u.path.lstrip("/")))
            if p.startswith(HER) and os.path.isfile(p):
                ct = {".png": "image/png", ".html": "text/html; charset=utf-8", ".css": "text/css"}.get(os.path.splitext(p)[1], "application/octet-stream")
                return self.send(self.fil(p), ct)
        self.send("ikke funnet", "text/plain", 404)


def start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Demo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------- hjelpere i siden
MARK_JS = r"""
(marks) => {
  document.querySelectorAll('.vg-mark, .vg-box').forEach(e => e.remove());
  for (const m of marks) {
    const el = typeof m.sel === 'string' ? document.querySelector(m.sel) : null;
    if (!el) { console.warn('fant ikke', m.sel); continue; }
    const r = el.getBoundingClientRect();
    if (m.box !== false) {
      const b = document.createElement('div'); b.className = 'vg-box';
      Object.assign(b.style, {position:'fixed', left:(r.left-4)+'px', top:(r.top-4)+'px', width:(r.width+8)+'px', height:(r.height+8)+'px',
        border:'3px solid #ffcc00', borderRadius:'8px', zIndex: 99998, pointerEvents:'none', boxShadow:'0 0 0 2px rgba(0,0,0,.5)'});
      document.body.appendChild(b);
    }
    const c = document.createElement('div'); c.className = 'vg-mark'; c.textContent = m.n;
    const pos = m.pos || 'tl';
    const x = pos.includes('r') ? r.right - 6 : pos.includes('c') ? r.left + r.width / 2 - 17 : r.left - 22;
    const y = pos.includes('b') ? r.bottom - 6 : pos.includes('m') ? r.top + r.height / 2 - 17 : r.top - 22;
    Object.assign(c.style, {position:'fixed', left:(x + (m.dx||0))+'px', top:(y + (m.dy||0))+'px', width:'34px', height:'34px', borderRadius:'50%',
      background:'#ffcc00', color:'#111', font:'700 20px/34px Segoe UI, Arial', textAlign:'center', zIndex: 99999,
      boxShadow:'0 2px 6px rgba(0,0,0,.6)', pointerEvents:'none'});
    document.body.appendChild(c);
  }
}
"""

CURSOR_JS = r"""
(() => {
  if (window.__vgCursor) return; window.__vgCursor = 1;
  const c = document.createElement('div');
  Object.assign(c.style, {position:'fixed', left:'-50px', top:'-50px', width:'22px', height:'22px', borderRadius:'50%', zIndex: 100000,
    background:'rgba(255,204,0,.55)', border:'2px solid #ffcc00', pointerEvents:'none', transform:'translate(-50%,-50%)', transition:'width .15s, height .15s'});
  document.documentElement.appendChild(c);
  addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
  addEventListener('mousedown', () => { c.style.width = c.style.height = '34px'; }, true);
  addEventListener('mouseup', () => { c.style.width = c.style.height = '22px'; }, true);
  const cap = document.createElement('div'); cap.id = 'vgCap';
  Object.assign(cap.style, {position:'fixed', left:'50%', bottom:'28px', transform:'translateX(-50%)', maxWidth:'78%', zIndex: 100001,
    background:'rgba(10,12,16,.88)', color:'#fff', font:'600 24px/1.35 Segoe UI, Arial', padding:'14px 26px', borderRadius:'12px',
    boxShadow:'0 6px 24px rgba(0,0,0,.5)', textAlign:'center', pointerEvents:'none', display:'none', border:'2px solid #ffcc00'});
  document.documentElement.appendChild(cap);
  window.__vgCaption = t => { cap.style.display = t ? 'block' : 'none'; cap.innerHTML = t || ''; };
})()
"""


def ny_side(browser, w, h, hash_="", theme=None, video=None):
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1, locale="nb-NO", timezone_id="Europe/Oslo",
                              record_video_dir=video, record_video_size={"width": w, "height": h} if video else None)
    page = ctx.new_page()
    page.clock.set_fixed_time(DEMO_NOW)
    init = "localStorage.clear();" + (f"localStorage.setItem('theme','{theme}');" if theme else "")
    page.add_init_script(f"if (!sessionStorage.getItem('vg')) {{ sessionStorage.setItem('vg','1'); {init} }}")
    page.goto(URL + hash_)
    page.wait_for_selector("#vNew .dv")
    page.wait_for_timeout(800)
    return ctx, page


def mark(page, marks):
    page.evaluate(MARK_JS, marks)


def unmark(page):
    page.evaluate("document.querySelectorAll('.vg-mark, .vg-box').forEach(e => e.remove())")


def shot(page, navn, clip=None, sel=None, pad=0):
    p = os.path.join(BILDER, navn + ".png")
    if sel:
        bb = page.locator(sel).first.bounding_box()
        clip = {"x": max(0, bb["x"] - pad), "y": max(0, bb["y"] - pad), "width": bb["width"] + 2 * pad, "height": bb["height"] + 2 * pad}
    page.screenshot(path=p, clip=clip)
    print("  bilde", navn)


def klikk(page, sel, vent=900):
    page.locator(sel).first.click()
    page.wait_for_timeout(vent)


def vent_kart(page):
    try:
        page.wait_for_function("[...document.querySelectorAll('#drawer .map img')].every(i => i.complete)", timeout=8000)
    except Exception:
        pass
    page.wait_for_timeout(600)


# ---------------------------------------------------------------- skjermbilder
def lag_bilder(browser):
    os.makedirs(BILDER, exist_ok=True)
    print("Storskjerm")
    ctx, p = ny_side(browser, 1920, 1080)
    shot(p, "storskjerm")
    mark(p, [
        {"sel": "#actPill", "n": "1", "pos": "tl"},
        {"sel": "#rtBar", "n": "2", "pos": "tl"},
        {"sel": "#ntBar", "n": "3", "pos": "tl"},
        {"sel": "#vNew", "n": "4", "pos": "tl", "box": False, "dy": -40},
        {"sel": "#vEnd", "n": "5", "pos": "tl", "box": False, "dy": -40},
        {"sel": "#vStart", "n": "6", "pos": "tl", "box": False, "dy": -40},
        {"sel": "#pPunct", "n": "7", "pos": "tl"},
        {"sel": "#toggle", "n": "8", "pos": "tl"},
        {"sel": "#updated", "n": "9", "pos": "tl"},
        {"sel": "footer .cbcount", "n": "10", "pos": "tl"},
    ])
    shot(p, "storskjerm-merket")
    unmark(p)
    shot(p, "rodstripe", sel="#rtBar", pad=6)
    shot(p, "lillastripe", sel="#ntBar", pad=6)
    shot(p, "felt-sist-opprettet", sel=".grid > .panel:nth-child(1)", pad=4)
    shot(p, "irute", sel="#pPunct", pad=4)
    shot(p, "topp", sel="header", pad=0)
    ctx.close()

    print("Arbeidsvisning (mørkt)")
    ctx, p = ny_side(browser, 1680, 1000, "#arbeidsvisning")
    shot(p, "arbeidsvisning")
    mark(p, [
        {"sel": "[data-info]", "n": "1", "pos": "tl"},
        {"sel": "[data-feedback]", "n": "2", "pos": "tl"},
        {"sel": "#themeBtn", "n": "3", "pos": "tl"},
        {"sel": ".hzsel", "n": "4", "pos": "tl"},
        {"sel": "#toggle", "n": "5", "pos": "tl"},
        {"sel": "#nvStart", "n": "6", "pos": "tl"},
    ])
    shot(p, "arbeidsvisning-merket", clip={"x": 0, "y": 0, "width": 1680, "height": 470})
    unmark(p)

    # En melding-rad med forklaring
    row = "#vNew .dv:has(.rtw)"
    mark(p, [
        {"sel": row + " .badges", "n": "1", "pos": "tl"},
        {"sel": row + " .t .s", "n": "2", "pos": "tl", "dy": -6},
        {"sel": row + " .rtw", "n": "3", "pos": "tr", "dy": -12},
        {"sel": row + " .rl", "n": "4", "pos": "tr", "dy": -12},
        {"sel": row + " .m .tag", "n": "5", "pos": "bl"},
        {"sel": row + " .m .hi", "n": "6", "pos": "br", "dx": -30},
        {"sel": row + " .m .right", "n": "7", "pos": "br"},
    ])
    shot(p, "melding-rad", sel=row, pad=30)
    unmark(p)
    shot(p, "connect-bus-rad", sel="#vNew .dv.cbnew", pad=8)

    # Detaljpanel: melding som ikke stemmer med sanntid (linje 60)
    print("Detaljpaneler")
    klikk(p, "#vNew .dv:has(.rtw)", 1500)
    vent_kart(p)
    shot(p, "detalj-melding")
    shot(p, "detalj-melding-panel", sel="#drawer")
    # Rød stripe: forsinket underveis (515) og ingen sanntid (365)
    klikk(p, "#rtBar .rti[data-id*='enroute']", 1500)
    vent_kart(p)
    shot(p, "detalj-underveis")
    shot(p, "detalj-underveis-panel", sel="#drawer")
    klikk(p, "#rtBar .rti[data-id*='nort']", 1200)
    shot(p, "detalj-ingen-sanntid")
    shot(p, "detalj-ingen-sanntid-panel", sel="#drawer")
    klikk(p, "#ntBar .rti", 1500)
    vent_kart(p)
    shot(p, "detalj-neste-tur")
    shot(p, "detalj-neste-tur-panel", sel="#drawer")
    # I rute: bybuss
    klikk(p, ".pr[data-cat='citybus']", 2000)
    shot(p, "detalj-irute")
    shot(p, "detalj-irute-panel", sel="#drawer")
    p.locator("#drawer details[data-ref]").first.evaluate("d => d.open = true")
    p.wait_for_timeout(1500)
    p.locator("#drawer details[data-ref]").first.evaluate("d => d.scrollIntoView({block: 'start'})")
    p.wait_for_timeout(400)
    shot(p, "detalj-irute-tur")
    shot(p, "detalj-irute-tur-panel", sel="#drawer")
    klikk(p, "[data-info]", 900)
    shot(p, "om-varslene")
    shot(p, "om-varslene-panel", sel="#drawer")
    klikk(p, "[data-feedback]", 900)
    shot(p, "tilbakemelding")
    shot(p, "tilbakemelding-panel", sel="#drawer")
    ctx.close()

    print("Arbeidsvisning (lyst)")
    ctx, p = ny_side(browser, 1680, 1000, "#arbeidsvisning", theme="light")
    klikk(p, "#vNew .dv:has(.rtw)", 1500)
    vent_kart(p)
    shot(p, "lyst-tema")
    shot(p, "lyst-tema-panel", sel="#drawer")
    ctx.close()


# ---------------------------------------------------------------- video
def lag_video(browser):
    tmp = os.path.join(HER, "_video_tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    W, H = 1600, 900
    ctx, p = ny_side(browser, W, H, "#arbeidsvisning", video=tmp)
    p.evaluate(CURSOR_JS)
    def cap(t, ms=4200):
        """Vis tekstlinje i ms millisekunder, og skjul den før neste steg"""
        p.evaluate("t => window.__vgCaption(t)", t)
        p.wait_for_timeout(ms)
        p.evaluate("() => window.__vgCaption('')")
        p.wait_for_timeout(250)

    def til(sel, ms=900):
        bb = p.locator(sel).first.bounding_box()
        p.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2, steps=25)
        p.wait_for_timeout(ms)

    def trykk(sel, ms=1800):
        til(sel, 500)
        p.locator(sel).first.click()
        p.wait_for_timeout(ms)

    p.mouse.move(W / 2, H / 2)
    cap("Trafikkstatus og avviksmeldinger – en rask omvisning i Arbeidsvisning<br><span style='font-weight:400;font-size:19px'>Eksempeldata, ikke ekte drift</span>", 4500)
    cap("Alt du ser er <b>åpne data fra Entur</b>: avviksmeldinger og sanntid.<br>Ikke RuterLogg eller andre interne verktøy.", 5000)
    til("#rtBar", 600)
    cap("Den røde stripa: avganger som trolig mangler avviksmelding, og meldinger som ikke stemmer med sanntid", 4500)
    trykk("#rtBar .rti[data-id*='enroute']", 1200)
    vent_kart(p)
    cap("Klikk på et varsel for å se hvorfor. Her: bussen er 24 min forsinket underveis, og det finnes ingen melding.", 5200)
    p.locator("#drawer .db").evaluate("e => e.scrollBy({top: 260, behavior: 'smooth'})")
    cap("Kartet viser beregnet posisjon (ikke GPS). Stoppemønsteret viser rutetid, sanntid og avvik.", 4800)
    trykk("#ntBar .rti", 1200)
    vent_kart(p)
    cap("Den lilla stripa: bussen rekker trolig ikke neste tur. Blått = nåværende tur, lilla = neste tur.", 5200)
    til("#vNew", 500)
    cap("Feltene: Sist opprettet, Avsluttes snarest og Starter snarest", 3800)
    trykk("#vNew .dv:has(.rtw)", 1200)
    vent_kart(p)
    cap("⚠-merket: meldingen sier ca. 10 min, men sanntid viser 17 min. Sjekk og oppdater meldingen i RuterLogg.", 5500)
    trykk("#hzSel", 600)
    p.keyboard.press("Escape")
    p.select_option("#hzSel", "24")
    p.wait_for_timeout(800)
    cap("Tidsgrense: velg hvor langt fram (og tilbake) feltene skal vise. Storskjerm bruker alltid 12 timer.", 4800)
    p.select_option("#hzSel", "12")
    trykk(".pr[data-cat='citybus']", 1800)
    cap("Klikk på en driftsart i «I rute» for å se fordeling, linjer og turene bak tallet", 4800)
    p.locator("#drawer details[data-ref]").first.evaluate("d => d.open = true")
    p.wait_for_timeout(800)
    p.locator("#drawer details[data-ref]").first.evaluate("d => d.scrollIntoView({behavior: 'smooth', block: 'start'})")
    cap("Åpne en tur for å se plan, faktisk tid og avvik på hvert stopp", 4500)
    trykk("#themeBtn", 1000)
    cap("☀ Lyst / ☾ Mørkt: bytt tema i Arbeidsvisning. Storskjerm er alltid mørk.", 4200)
    trykk("#themeBtn", 700)
    trykk("[data-feedback]", 1000)
    cap("✉ Tilbakemelding: send e-post (gjerne med skjermbilde) eller chat i Teams", 4500)
    trykk("[data-info]", 1000)
    cap("ⓘ Om varslene forklarer hva varslene fanger opp – og ikke", 4000)
    trykk("#dClose", 600)
    cap("Husk: varslene er tips. <b>Sjekk alltid i interne verktøy</b> før du handler.", 5000)
    cap("", 600)
    video = p.video
    ctx.close()
    ut = os.path.join(HER, "Brukerveileder-video.webm")
    if os.path.exists(ut):
        os.remove(ut)
    raw = os.path.join(tmp, "raa.webm")
    video.save_as(raw)
    # Komprimer med Playwrights egen ffmpeg (VP9). Uten den brukes råfila (mye større).
    import glob, subprocess
    ff = sorted(glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright", "ffmpeg-*", "ffmpeg*.exe")))
    if ff:
        subprocess.run([ff[-1], "-hide_banner", "-loglevel", "error", "-y", "-i", raw, "-c:v", "libvpx-vp9", "-crf", "38", "-b:v", "0",
                        "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", ut], check=True)
    else:
        shutil.copy(raw, ut)
    shutil.rmtree(tmp, ignore_errors=True)
    print("Video:", ut)


# ---------------------------------------------------------------- PDF
def lag_pdf(browser):
    ctx = browser.new_context()
    p = ctx.new_page()
    p.goto(URL + "veileder/brukerveileder.html")
    p.wait_for_load_state("networkidle")
    ut = os.path.join(HER, "Brukerveileder.pdf")
    p.pdf(path=ut, format="A4", print_background=True, margin={"top": "14mm", "bottom": "16mm", "left": "14mm", "right": "14mm"},
          display_header_footer=True, header_template="<span></span>",
          footer_template="<div style='width:100%;font-size:8px;color:#888;padding:0 14mm;display:flex;justify-content:space-between'>"
                          "<span>Trafikkstatus og avviksmeldinger – brukerveileder</span><span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>")
    ctx.close()
    print("PDF:", ut)


if __name__ == "__main__":
    hva = sys.argv[1:] or ["bilder", "pdf", "video"]
    srv = start_server()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        if "bilder" in hva:
            lag_bilder(browser)
        if "pdf" in hva:
            lag_pdf(browser)
        if "video" in hva:
            lag_video(browser)
        browser.close()
    srv.shutdown()
