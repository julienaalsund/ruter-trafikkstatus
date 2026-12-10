# Trafikkstatus-dashbord (Ruter, data fra Entur)

## Start
1. Åpne PowerShell i denne mappen (`C:\Users\kh3163\Documents\IOSS`)
2. Kjør: `python server.py`
3. Åpne http://localhost:8000 i nettleseren, og trykk F11 for fullskjerm.

Serveren henter nye data fra Entur hvert minutt. Siden skaleres selv til skjermstørrelsen (laget for 1920×1080).
Stopp serveren med Ctrl+C.

## Legge siden ut på nett (Render, gratis, med passord)
Serveren kjører hos Render og henter koden fra GitHub. Passordet ligger bare hos Render, aldri i koden.

**1. Legg koden i et privat GitHub-repo**
1. Gå til https://github.com/new, kall repoet f.eks. `ruter-trafikkstatus`, velg **Private** og trykk *Create repository*.
2. Åpne PowerShell i denne mappen og kjør (bytt ut `BRUKERNAVN`):
   ```
   git init
   git add .
   git commit -m "Trafikkstatus-dashbord"
   git branch -M main
   git remote add origin https://github.com/BRUKERNAVN/ruter-trafikkstatus.git
   git push -u origin main
   ```
   `.gitignore` sørger for at bildene (`*.png`) og `__pycache__` ikke blir med.
   Sjekk på GitHub at repoet har `index.html`, `server.py`, `render.yaml`, `requirements.txt`, `.gitignore` og `LES_MEG.md`.

**2. Opprett tjenesten hos Render**
1. Gå til https://render.com og registrer deg med *GitHub*-knappen.
2. Velg **New → Blueprint**, koble til GitHub og gi Render tilgang til bare `ruter-trafikkstatus`.
3. Velg repoet. Render leser `render.yaml` og ber deg fylle ut **DASHBOARD_PASSWORD**: skriv inn et langt passord (minst 12 tegn).
4. Trykk *Apply* / *Deploy*. Etter et par minutter står adressen øverst på tjenesten, f.eks. `https://ruter-trafikkstatus.onrender.com`.

**3. Bruk**
- Åpne adressen og skriv inn passordet på innloggingssiden (bare passord, ikke brukernavn).
  Du forblir innlogget på den nettleseren: innloggingen fornyes hver gang siden åpnes, så den går i praksis ikke ut.
  (Nettlesere godtar maks 400 dager, så bare en nettleser som ikke har åpnet siden på over ett år må logge inn igjen.)
- Logg ut: gå til `/logout` bak adressen.
- Gi kollegaer adressen og passordet, gjerne i to forskjellige meldinger.
- Arbeidsvisning: legg til `/#arbeidsvisning` bak adressen.
- Første henting etter oppstart tar ca. ett minutt før tallene vises.

**Oppdatere og endre**
- Ny versjon: `git add .`, `git commit -m "…"`, `git push`. Render bygger og starter på nytt av seg selv.
- Bytte passord: Render → tjenesten → *Environment* → endre `DASHBOARD_PASSWORD` → *Save*. Tjenesten starter på nytt,
  og alle blir logget ut (også storskjermer), så de må skrive inn det nye passordet.
- Lokalt (`python server.py`) er det ikke passord, og siden er bare tilgjengelig fra din egen maskin.

**Greit å vite om gratisnivået**
- Har ingen vært innom på 15 minutter, sover tjenesten, og neste besøk tar 30–60 sekunder (pluss ett minutt før tallene kommer).
  En storskjerm som står på holder den våken.
- Gratisnivået dekker én tjeneste døgnet rundt (750 timer i måneden).

## Hvor tallene kommer fra
- **% i rute**: alle holdeplasspasseringer den siste timen (Entur SIRI-ET, `datasetId=RUT`). En passering er i rute når
  - faktisk avgang er mindre enn 3 min etter planlagt avgang, og
  - den ikke er «kjørt for tidlig», det vil si faktisk avgang mer enn 15 sek før planlagt avgang.
  På siste holdeplass finnes ingen avgang, der brukes ankomsttid (og tidlig ankomst er greit). Passeringer uten faktisk tid telles ikke.
- **T-bane og båt (usikker)**: sanntidsdataene fra Entur er ikke helt til å stole på. Tallet viser det Entur leverer, men vises stiplet, svakere og merket «usikker».
- **Bybuss / regionbuss**: linjefargen i Enturs linjeregister. Rød (`#E60000`) = bybuss, grønn (`#76A300`) = regionbuss.
- **Avvik**: Ruters avviksmeldinger (Entur SIRI-SX). «Pågående» = gyldig nå, «Kommende» = starter senere. Lukkede meldinger vises ikke.
- **Vises på**: antall holdeplasser der kunden ser meldingen. Meldinger som bare er koblet til en linje
  vises på alle linjens holdeplasser. Står det «43 av 57 stopp på linjen», er meldingen koblet til 43 av linjens 57 holdeplasser.

## Visningen
Ruter lager ofte én sak som Entur sender som flere meldinger, én per linje (saksnummer …-1, -2, -3 med samme tekst).
Disse slås sammen til én rad med alle linjemerkene og «N meldinger», og totalene teller saker.
I detaljpanelet vises det som er likt én gang, og under «Meldingene i saken» står det som er ulikt for hver melding.

Siden viser seks felt samtidig, med opptil 5 meldinger i hvert:
- **Sist opprettet**: pågående og kommende, nyeste først (opprettelsestid fra Entur).
- **Vises på flest holdeplasser**: pågående meldinger som dekker minst 2/3 av linjens holdeplasser, flest stopp først.
- **Vises ikke på noen holdeplasser**: meldinger som ikke er koblet til noen holdeplass (de kan fortsatt vises i appen eller i kjøretøy).
- **Ender snarest**: pågående meldinger med sluttid, den som slutter først øverst.
- **Starter snarest**: kommende meldinger, den som starter først øverst.
- **I rute** (nede til høyre): % i rute siste time for T-bane, trikk, bybuss, regionbuss og båt. Kan byttes til
  **Flest saker nå** (de 5 linjene og holdeplassene med flest pågående saker) med `SIXTH_PANEL`.

Nederst i hvert felt står totalen: «Opprettet i dag» for Sist opprettet, «Ender i dag» for Ender snarest, og «Totalt» for de andre.

Pågående meldinger uten sluttid som har vært aktive i over 7 dager får rød merkelapp.

## Sjekk mot sanntid
Meldinger som gjelder én bestemt avgang, for eksempel «Avgangen er ca. 22 minutter forsinket», sjekkes hvert minutt
mot sanntidsdataene fra Entur (SIRI-ET). Forsinkelsen leses ut av teksten («ca. 22 minutter») og sammenlignes med
forventet forsinkelse ved neste stopp. Det gir varsel når
- **kjørt inn**: meldingen sier forsinket, men avgangen er nå under 3 min forsinket
- **stemmer ikke**: forsinkelsen avviker med minst 5 min og minst 40 % fra det meldingen oppgir
- **ferdig kjørt**: avgangen har kjørt siste stopp, men meldingen er fortsatt aktiv
- **kansellert**: avgangen er innstilt, men meldingen sier bare forsinket

«Kjørt inn» og «stemmer ikke» sjekkes bare når avgangen har passert minst ett stopp. Før start er forventet tid som regel bare
rutetiden, så det er ingenting å sammenligne med. Da står det «Ikke startet – kan ikke sjekkes mot sanntid ennå».

Varslene vises i en avlang rød stripe over feltene, bare når noe ikke stemmer (Storskjerm viser maks 3,
Arbeidsvisning alle, og der kan du klikke på dem), og som ⚠-merkelapp på radene. I detaljpanelet viser boksen «Sanntid» forsinkelsen nå, sist passerte og neste stopp.

For avganger med sanntid viser stoppemønsteret rutetid, faktisk tid (passerte stopp, ✓) eller forventet tid, og avviket:
grønt når avgangen er i rute, gult fra 3 min, og rødt fra 5 min eller når den går for tidlig. Innstilte stopp er gjennomstreket.
Linjen «🚌 Her nå» står mellom sist passerte og neste stopp, og stoppemønsteret er åpent når avgangen kjører.
På kartet vises bussen, og strekningen den har kjørt er mørkere blå. Posisjonen er **beregnet** ut fra stopp og tider, ikke GPS.
Grensene endres øverst i `server.py` (`RT_CAUGHT_UP_MIN`, `RT_MISMATCH_MIN`, `RT_MISMATCH_SHARE`).

## Storskjerm og Arbeidsvisning
Siden starter alltid i **Storskjerm** (laget for 1920×1080, men strekkes så den fyller hele skjermen; blar ikke). Musepekeren vises når musa beveges, og skjules igjen etter 3 sek uten bevegelse (`CURSOR_HIDE_MS` i `index.html`).
Bytt med bryteren øverst til høyre, eller åpne **http://localhost:8000/#arbeidsvisning** direkte (fint som bokmerke på laptop).

I **Arbeidsvisning**:
- tilpasser siden seg skjermstørrelsen og kan rulles
- blar du 5 og 5 i hvert felt med ▲ ▼
- klikker du på en melding for å åpne detaljpanelet til høyre (det legger seg over feltet «Flest saker nå»). Panelet viser:
  - et lite oversiktskart med holdeplassene som har meldingen, og målestokk. Gjelder meldingen én avgang, vises ruten i blått.
    Kartrutene er grå kart fra Kartverket og hentes av nettleseren. Uten nett vises bare prikkene.
  - beskrivelse, detaljer og råd til reisende
  - linjer, og for meldinger om én avgang: linje, avgangstid, fra/mot og hele stoppemønsteret med de berørte stoppene uthevet
    (slått opp i JourneyPlanner, siden Entur ikke kobler slike meldinger til en linje)
  - alle gyldighetsperioder og holdeplassene den vises på, i den rekkefølgen meldingen oppgir dem
  - opprettet, type, alvorlighet, årsak, status, kilde, nøkkelord, aktør og saksnummer
  - engelsk og nynorsk tekst under «Andre språk»
- klikker du på en driftsart i «I rute» (f.eks. Bybuss) for å se turene bak tallet, for siste time:
  - **Fordeling av avvik**: hvor mange passeringer som var for tidlige, under 1 min, 1–3, 3–5, 5–10 og over 10 min forsinket
  - **Datakvalitet**: andelen passeringer med nøyaktig 0 s avvik, med samme avvik som stoppet før, og passeringer uten faktisk tid.
    Høye andeler tyder på at tidene ikke er målt på hvert stopp (typisk for T-bane).
  - **Per linje**: turer, passeringer, % i rute og snittforsinkelse, dårligst først
  - **Turer**: dårligst først, 15 om gangen med ▲ ▼. Åpner du en tur, ser du plan, faktisk/forventet tid og avvik i sekunder for hvert stopp.
    Stopp som ikke telles med (utenfor siste time eller uten faktisk tid), er svakere.
  - Tallene regnes ut av de samme sanntidsdataene som prosenten (serveradressene `/api/punct?cat=…` og `/api/trip?ref=…`).
- lukker du panelet med × eller Esc
- drar du i venstre kant av panelet for å gjøre det bredere eller smalere. Toppen med klokke og bryter krymper med, og bredden huskes til neste gang.
- flytter du kartet ved å dra i det, og zoomer med + / − eller musehjulet. ⟲ viser alle holdeplassene igjen.
- legger innholdet i panelet seg i bokser i flere kolonner når panelet er bredt nok, så mest mulig får plass uten å rulle

Siden oppdateres fortsatt hvert 30. sekund, og den åpne meldingen og sidene du har bladd til beholdes.

## Innstillinger (øverst i scriptet i `index.html`)
- `SHOW_CARDS = false`: de store boksene med «% i rute» øverst er skjult. Sett til `true` for å vise dem igjen (da vises 3 meldinger per felt).
- `SIXTH_PANEL = "irute"`: feltet nede til høyre viser % i rute. Sett til `"saker"` for å vise «Flest saker nå» igjen.
- `UNSURE = ["metro", "water"]`: transportmidler med usikre sanntidsdata (vises stiplet og svakere).
- `WIDE_SHARE = 2 / 3`: terskelen for «Vises på flest holdeplasser».
- `OLD_DAYS = 7`: når en melding uten sluttid regnes som gammel.
