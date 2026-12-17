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
- **T-bane og båt (usikker)**: vi vet ikke sikkert hvilket tog eller hvilken båt som kjører hvilken tur. Sanntiden lages ved at
  de som kjører, kobles til den turen i ruteplanen de mest sannsynlig hører til. Ved store forsinkelser er det vanskeligere å gjette
  riktig tur, og da blir tallene og varslene mer usikre. Derfor vises de stiplet, svakere og merket «usikker».
- **Bybuss / regionbuss**: linjefargen i Enturs linjeregister. Rød (`#E60000`) = bybuss, grønn (`#76A300`) = regionbuss.
- **Avvik**: Ruters avviksmeldinger (Entur SIRI-SX). «Pågående» = gyldig nå, «Kommende» = starter senere. Lukkede meldinger vises ikke.
- **Vises på**: antall holdeplasser der kunden ser meldingen. Meldinger som bare er koblet til en linje
  vises på alle linjens holdeplasser. Står det «43 av 57 stopp på linjen», er meldingen koblet til 43 av linjens 57 holdeplasser.

## Visningen
Ruter lager ofte én sak som Entur sender som flere meldinger, én per linje (saksnummer …-1, -2, -3 med samme tekst).
Disse slås sammen til én rad med alle linjemerkene og «N meldinger», og totalene teller saker.
I detaljpanelet vises det som er likt én gang, og under «Meldingene i saken» står det som er ulikt for hver melding.

Øverst ligger tre felt. I Storskjerm viser de så mange meldinger som får plass:
- **Sist opprettet (siste 12 timer)**: pågående og kommende meldinger opprettet de siste 12 timene, nyeste først
  (opprettelsestid fra Entur), uansett når de starter eller slutter.
- **Avsluttes snarest (neste 12 timer)**: pågående meldinger som slutter innen 12 timer, den som slutter først øverst.
- **Starter snarest (neste 12 timer)**: kommende meldinger som starter innen 12 timer, den som starter først øverst.

Langvarige meldinger og meldinger som starter langt fram, er ikke operative nå og vises derfor ikke i «Avsluttes snarest» og
«Starter snarest» (de dukker opp når de kommer innenfor 12 timer). Tallene øverst følger grensen og er de samme som i feltene:
«pågående» er meldinger som avsluttes innen grensen, og «kommende» er meldinger som starter innen grensen (f.eks. «20 pågående (12 t)»).
Med «Ingen grense» vises alle pågående og kommende.

Grensen på 12 timer gjelder alltid i Storskjerm (`HORIZON_HOURS` i `index.html`, 0 = ingen grense).
I Arbeidsvisning velger du grensen selv i **Tidsgrense** øverst: 6, 12, 24 eller 48 timer, eller «Ingen grense».
Valget huskes per nettleser, og standard er `HORIZON_HOURS`.

Under dem, over hele bredden, ligger **I rute**: % i rute siste time for T-bane, trikk, bybuss, regionbuss og båt.
Med `SIXTH_PANEL = "saker"` står **Flest saker nå** der i stedet (de 5 linjene og holdeplassene med flest pågående saker).

Disse to feltene er skjult. Sett `SHOW_WIDE_NONE = true` for å få dem tilbake, i den gamle 3×2-oppstillingen med 5 meldinger per felt:
- **Vises på flest holdeplasser**: pågående meldinger som dekker minst 2/3 av linjens holdeplasser, flest stopp først.
- **Vises ikke på noen holdeplasser**: meldinger som ikke er koblet til noen holdeplass (de kan fortsatt vises i appen eller i kjøretøy).

Helt til høyre på hver melding står RuterLogg-nummeret, for eksempel **RL 78889** for `RUT:SituationNumber:2026-78889-1`.
Sammenslåtte saker viser sakens felles nummer. Meldinger uten slikt nummer (for eksempel `SM-…`) får ikke noe RL-nummer.

Nederst i hvert felt står **Totalt**: hvor mange meldinger feltet har, med samme tidsgrense som feltet, også de som ikke får plass på skjermen.
(Tall for «i dag» ble prøvd først, også som dagstotal fra midnatt. Dagstotalen ble bare riktig for timene serveren var våken, og på Render er den ofte ikke det.)

**Statistikksiden `/statistikk`** (f.eks. http://localhost:8000/statistikk) er ikke lenket fra dashbordet, så adressen må skrives inn.
Den er bak samme innlogging som dashbordet, og etter innlogging kommer man tilbake til statistikken. Siden oppdaterer seg selv hvert minutt.
- **Nå:** pågående og kommende avvik, åpne API-meldinger, varsler akkurat nå per type, og «I rute» per driftsart siste time.
- **Bruk i dag:** tid i bruk (minutter med minst én dashbordside åpen), minutter serveren var våken, unike nettlesere (totalt, Storskjerm og Arbeidsvisning),
  klikk på avvik, klikk på RL-lenker, og nye avvik som dukket opp mens serveren var våken.
  «Serveren våken» er alltid minst like mye som «tid i bruk». Den tar også med de ca. 15 minuttene Render venter før tjenesten sovner,
  tid med bare statistikksiden åpen, og lokal kjøring uten at noen ser på.
- **Hvor klikker folk?** Klikk i Arbeidsvisning per sted, i dag og de siste 30 dagene: rød stripe, lilla stripe, Sist opprettet, Avsluttes snarest,
  Starter snarest, de skjulte feltene, «I rute», Om varslene og Tilbakemelding. Et nytt klikk på meldingen som allerede er åpen, telles ikke.
- **RL-lenker:** klikk på RuterLogg-lenker i Arbeidsvisning, fordelt på rad i et felt, rød stripe og detaljpanel. Midtklikk og Ctrl+klikk telles også.
  De telles ikke som «klikk på avvik».
- **API-meldinger:** hvor stor andel av klikkene på avvik som er på API-meldinger, sammenlignet med andelen API-meldinger blant de åpne meldingene.
- **Bruk dag for dag** (siste 30 dager): søyler for tid i bruk, unike nettlesere og klikk, og en tabell.

Bruken telles **anonymt**. Hver nettleser får en tilfeldig ID i `localStorage` (`bid`), som sendes med hver henting av `/api/data` (`?b=…&m=work|big`)
og med klikk (`POST /api/event`). Serveren lagrer bare en hash av ID-en. Ingen navn, IP-adresser e.l. lagres.
Samme person på to nettlesere telles to ganger. Koden står under «bruksstatistikk» i `server.py`.

**Lagring:** `usage_stats.json` og `bruk_per_dag.csv` (semikolon, åpnes rett i Excel) i prosjektmappa. Ingen av dem ligger i git.
På Render forsvinner filene når tjenesten sover eller starter på nytt. For å beholde historikken der kan den lagres i en **GitHub Gist**.
Det bruker ingen ekstra Render-timer.
1. Lag en hemmelig gist på https://gist.github.com med en fil som heter `trafikkstatus_bruk.json` og innholdet `{}`. Opprett den.
   Gist-ID-en er den lange koden sist i adressen.
2. Lag en token: GitHub → Settings → Developer settings → Personal access tokens → *Tokens (classic)* → *Generate new token*.
   Kryss bare av for **gist**. Kopier tokenen.
3. På Render → tjenesten → *Environment*: legg inn `GIST_ID` og `GIST_TOKEN`, og lagre.

Serveren henter historikken fra gisten ved oppstart. Den lagrer dit hvert 10. minutt, ved midnatt og når Render stopper tjenesten.
Nederst på statistikksiden står det om gisten er i bruk. Hemmelige gists er ikke lenket noe sted, men alle som har lenka, kan se dem.
Innholdet er bare tall og anonyme hasher.

**CSV:** «Last ned bruk (CSV)» på statistikksiden virker når man er logget inn. Uten innlogging kan fila lastes ned fra
**`/statistikk.csv?nokkel=<STATS_KEY>`**, hvis miljøvariabelen `STATS_KEY` er satt (på Render under *Environment*; lokalt f.eks. `$env:STATS_KEY = "..."`
i PowerShell før `python server.py`). Med feil nøkkel, og uten innlogging, svarer adressen «404».

Pågående meldinger uten sluttid som har vært aktive i over 7 dager får rød merkelapp.

## Connect Bus
Connect Bus kan opprette avviksmeldinger automatisk via API, uten at noen hos oss får beskjed.
Entur viser ikke direkte hvordan en melding kom inn, men meldinger via API har **ikke RuterLogg-nummer**:
de har saksnummer på formen `RUT:SituationNumber:SM-<uuid>` i stedet for `RUT:SituationNumber:2026-78889-1`.
(Sjekket 14. des. 2026: alle meldinger uten RL-nummer gjaldt Connect Bus-linjer, og meldinger med RL-nummer fantes også på
Connect Bus-linjene, altså manuelle. Grunnlaget var lite, så følg med på om det fortsatt stemmer.)
- Merkelappen **API** står på meldinger som gjelder minst én linje i `connect_bus_lines.txt` **og** mangler
  RL-nummer. Manuelle meldinger med RL-nummer på de samme linjene merkes ikke. I detaljpanelet står det at meldingen trolig
  er opprettet automatisk.
- **Storskjerm**: raden lyser gult de første 2 minuttene etter at dashbordet så den første gang (`CB_GLOW_MS` i `index.html`).
  Meldinger som fantes da serveren startet, lyser ikke.
- **Arbeidsvisning**: meldinger opprettet i dag lyser gult til du har klikket på dem. «Sett» huskes per nettleser.
- Nederst til høyre: antall **åpne** API-meldinger opprettet i dag, akkurat nå. Meldinger som allerede er lukket, er ikke med.
  (`cb_api_seen.json` fra en tidligere versjon brukes ikke lenger og kan slettes.)
  Meldinger som både kommer og forsvinner mens serveren sover eller er nede, kan ikke telles. Det samme gjelder
  avsluttede meldinger der Entur ikke lenger oppgir linje eller avgang før serveren rakk å se dem.
- Endre linjene i `connect_bus_lines.txt` (én per rad, `#` = kommentar). Fila leses på nytt når den lagres.
  Linjer som ikke finnes hos Ruter, gir en advarsel i PowerShell-vinduet.

## Sjekk mot sanntid
Meldinger som gjelder én bestemt avgang, for eksempel «Avgangen er ca. 22 minutter forsinket», sjekkes hvert minutt
mot sanntidsdataene fra Entur (SIRI-ET). Forsinkelsen leses ut av teksten («ca. 22 minutter») og sammenlignes med
forventet forsinkelse ved neste stopp. Det gir varsel når
- **kjørt inn**: meldingen sier forsinket, men avgangen er nå under 3 min forsinket
- **stemmer ikke**: forsinkelsen avviker med minst 5 min og minst 40 % fra det meldingen oppgir
- **ferdig kjørt**: avgangen har kjørt siste stopp, men meldingen er fortsatt aktiv
- **kansellert**: avgangen er innstilt, men meldingen sier bare forsinket
- **kjører likevel**: meldingen sier innstilt (innstilt, kansellert, utgår, kjøres ikke), men avgangen har passert stopp.
  Nevner meldingen holdeplasser (delvis innstilt), teller bare passerte stopp blant dem.

«Kjørt inn» og «stemmer ikke» sjekkes bare når avgangen har passert minst ett stopp. Før start er forventet tid som regel bare
rutetiden, så det er ingenting å sammenligne med. Da står det «Ikke startet – kan ikke sjekkes mot sanntid ennå».

Varslene vises i en avlang rød stripe over feltene, bare når noe ikke stemmer (Storskjerm viser maks 3,
Arbeidsvisning alle, og der kan du klikke på dem), og som ⚠-merkelapp på radene. I detaljpanelet viser boksen «Sanntid» forsinkelsen nå, sist passerte og neste stopp.

For avganger med sanntid viser stoppemønsteret rutetid, faktisk tid (passerte stopp, ✓) eller forventet tid, og avviket:
grønt når avgangen er i rute, gult fra 3 min, og rødt fra 5 min eller når den går for tidlig. Innstilte stopp er gjennomstreket.
Er forventet tid passert (med 2 min slingring) uten at avgangen har vært på stoppet, henger sanntiden etter. Da er tiden overstreket,
og avviket står som «≥ +17 min», altså minst tiden siden rutetiden, i stedet for det sanntiden sier (f.eks. +4 min).
Gjelder både meldinger og varsler. Grensen er `STALE_GRACE_MIN` i `index.html`.
Linjen «🚌 Her nå» står mellom sist passerte og neste stopp, og stoppemønsteret er åpent når avgangen kjører.
På kartet vises bussen, og strekningen den har kjørt er mørkere blå. Posisjonen er **beregnet** ut fra stopp og tider, ikke GPS.
Sier meldingen **mer** forsinkelse enn sanntid viser («kjørt inn», eller «stemmer ikke» med lavere sanntid), ventes det med varselet:
- de første 15 min etter at meldingen er opprettet eller sist endret (`RT_FRESH_MIN`), og
- så lenge forsinkelsen øker, dvs. minst 3 min økning de siste 10 min (`RT_GROWING_MIN`, `RT_GROWING_WINDOW_MIN`).

Grunnen er at trafikkledere ofte melder forventet forsinkelse før den vises i sanntid. Eksempel: en buss som sto og ventet på strøing.
Meldingen sa 45 min, mens sanntiden bare viste 17, fordi sanntiden henger etter mens bussen står. Sier meldingen **mindre** enn sanntid, varsles det med en gang.
Forsinkelsen huskes bare i minnet. Rett etter omstart har serveren ingen historikk, og da kan et slikt varsel komme de første minuttene.
Grensene endres øverst i `server.py` (`RT_CAUGHT_UP_MIN`, `RT_MISMATCH_MIN`, `RT_MISMATCH_SHARE`, `RT_FRESH_MIN`, `RT_GROWING_MIN`, `RT_GROWING_WINDOW_MIN`).

## Avganger som mangler avviksmelding
Den røde stripa varsler også om avganger som trolig burde hatt en avviksmelding, men ikke har det:
- **Forsinket til start**: avgangen har ikke gått fra første stopp, planlagt avgang er passert med minst 15 min, og
  - avgangen har **ikke fått ny tid** (forventet avgang fra første stopp er lik planen), eller
  - den **nye tiden er passert** (med 2 min slingring) uten at avgangen har kjørt.
  Har avgangen fått en ny tid som ikke er passert ennå, varsles det bare når den nye tiden er **20 min eller mer** etter planen
  (da også før planlagt avgang). Grensene: `MISS_FOLLOWUP_MIN`, `MISS_ACUTE_MIN`, `NEW_TIME_MIN`, `NEW_TIME_GRACE_MIN` i `server.py`.
- **Innstilt**: avgangen er innstilt (varsles fra 60 min før planlagt avgang).
- **Ingen sanntid**: planlagt avgang er passert med 15 min, men avgangen har ingen sanntid i JourneyPlanner. Enten kjører ikke bussen,
  eller så er den ikke logget på vognløpet («sanntidsfeil ute av drift»). Sjekkes hvert 2. minutt for startholdeplassene til
  avganger som har sendt sanntid, og bare for linjer som har sendt sanntid, så linjer uten sanntid ikke gir falske varsler.
  Ruter sender ingen kjøretøyposisjoner til Entur, så en buss som kjører på feil vognløp kan ikke ses direkte.

**Dempede varsler** (knappen «Varsler: alle / dempet» i toppfeltet, både Storskjerm og Arbeidsvisning):
vises maks `DAMP_MAX` (10) varsler i den røde og lilla stripa til sammen, de viktigste først. Ingen kategori er skjermet. Stripa viser «N dempet»,
og i Arbeidsvisning kan man klikke på det for å se alle. Viktigst først (`alertTier` i `index.html`), og innen samme nivå størst forsinkelse:
1. Ingen sanntid
2. Stemmer ikke med sanntid
3. Innstilt avgang uten melding
4. Ikke startet, over 20 min etter planen (Mangler avviksmelding)
5. Ikke startet, 15–20 min (Følg opp med operatør)
6. Rekker trolig ikke neste tur

Forsinkelser **underveis** (avgangen har startet) varsles ikke. Det ble fjernet 15.12. fordi det ga for mange varsler.

Varslene sorteres også slik uten demping, så Storskjermens «maks 3 per linje» viser de viktigste. Valget huskes i nettleseren.
`?varsler=dempet` i adressen (f.eks. `http://localhost:8000/?varsler=dempet`) demper alltid, nyttig for storskjermer.

**Markere varsler som sett** (bare Arbeidsvisning): hold musa over et varsel i den røde eller lilla stripa og klikk **✓**, eller åpne varselet
og bruk boksen «Vurdert? Marker som sett» med grunn (Snakket med operatør, Melding kommer, Trenger ikke melding, Annet) og en kommentar på maks 200 tegn.
- Markeringen er **felles for alle**: varselet skjules i stripa på alle skjermer, også Storskjerm, som bare viser «✓ N sett».
  I Arbeidsvisning ligger sette varsler under «✓ Sett (N)» i en egen grå stripe nederst, under både den røde og den lilla (klikk for å folde ut), med grunn og kommentar.
- Den gjelder så lenge varselet finnes, også om det blir mer alvorlig. «Vis igjen» i detaljpanelet angrer.
  Når varselet har vært borte i 2 timer, slettes markeringen.
- Hvem som markerte lagres **ikke**. Kommentaren er synlig for alle, så det skal ikke skrives navn eller personopplysninger.
- Nøkler: `miss:<tur-id>` for avganger og `rt:<meldings-id>` for meldinger som ikke stemmer med sanntid. `POST /api/seen` og `POST /api/unseen`
  (krever innlogging), og `/api/data` sender med `seen`. Markeringene lagres sammen med bruksstatistikken (`usage_stats.json` og gisten).
- Hver markering logges med tidspunkt, type, linje, avgang, varselteksten, grunn, kommentar og minutter fra varselet kom til det ble markert.
  Loggen vises under **«Vurderte varsler»** på statistikksiden (siste 30 dager) og kan lastes ned som CSV: `/statistikk.csv?type=vurderinger`
  (også med `&nokkel=<STATS_KEY>`). Den beholdes i 90 dager. Angrede markeringer står gjennomstreket.
- «Minutter til markert» regnes fra serveren først så varselet. Har serveren sovet eller startet på nytt, blir tallet for lavt.

- **Rekker trolig ikke neste tur** (egen lilla boks under den røde): når en buss er logget på, står kjøretøyet (`VehicleRef`)
  også på turene det skal kjøre etterpå, ca. 30 min fram. Ventes bussen fram på siste stopp minst 20 min etter at neste tur
  skal gå, varsles neste tur. Klikk på varselet for å se **Nåværende tur** og **Neste tur**, med begge på kartet
  (nåværende i blått med beregnet bussposisjon, neste lilla og stiplet). Par som er umulige etter planen (forrige tur slutter etter at neste skal starte) hoppes over.
  Grensen er `NEXT_TRIP_LATE_MIN` i `server.py`. Ses bare når bussen er logget på. Bytter operatøren buss, vises det først når
  den nye bussen logger på. Ruter legger ikke ut planlagte vognløp til Entur (`vehicleAssignment` er tom i JourneyPlanner).

Fram til 20 min etter planlagt avgang står det **«Følg opp med operatør»**. Etter det, og alltid for innstilte avganger,
står det **«Mangler avviksmelding»** (mørkere rødt). Varselet forsvinner når avgangen starter, får sanntid,
får en avviksmelding eller er ferdig etter planen. En avviksmelding teller når den gjelder avgangen (også når den står som kommende, fordi slike meldinger ofte
gjelder fra avgangstiden), eller når den er aktiv og gjelder hele linjen: uten holdeplasser, eller med alle holdeplassene på linjen (Ruter legger ofte inn alle,
f.eks. «Linje 75C er innstilt»). Meldinger på bare noen av holdeplassene teller ikke.
I Arbeidsvisning kan du klikke på varselet for å se hvorfor, kjøretøy, tur-ID og stoppene.
Grensene endres øverst i `server.py` (`MISS_FOLLOWUP_MIN`, `MISS_ACUTE_MIN`, `CANCEL_AHEAD_MIN`, `NORT_CHECK_SECONDS`).

## Storskjerm og Arbeidsvisning
Siden starter alltid i **Storskjerm** (laget for 1920×1080, men strekkes så den fyller hele skjermen; blar ikke). Musepekeren vises når musa beveges, og skjules igjen etter 3 sek uten bevegelse (`CURSOR_HIDE_MS` i `index.html`).
Bytt med bryteren øverst til høyre, eller åpne **http://localhost:8000/#arbeidsvisning** direkte (fint som bokmerke på laptop).

I **Arbeidsvisning**:
- velger du tidsgrensen for de tre feltene øverst i **Tidsgrense** (se «Visningen»)
- kan siden rulles når det er mange varsler. Feltene beholder en minstehøyde (600 px), så de ikke blir klemt av den røde stripa.
- bytter du mellom lyst og mørkt tema med **☀ Lyst / ☾ Mørkt** øverst. Valget huskes per nettleser, og mørkt er standard.
  Storskjerm er alltid mørk. Fargene for begge temaene står som variabler øverst i `<style>` i `index.html`
  (`:root` for mørkt, `html:has(body.work.light)` for lyst). I lyst tema vises kartet uten mørkning.
- åpner **✉ Tilbakemelding** (øverst) et panel med kontaktinformasjon (`FEEDBACK_NAME`, `FEEDBACK_EMAIL` øverst i scriptet):
  - **Send e-post** åpner e-postprogrammet med ferdig emne og kopi til `FEEDBACK_CC`. Teksten har med tidspunkt, tidsgrense, tema og meldingen som var åpen.
  - **Chat i Teams** åpner en chat i Teams, og **Kopier e-post** kopierer adressen.
  - **Ta med skjermbilde** (på som standard, kan fjernes): «Ta skjermbilde» ber nettleseren om å dele fanen, tar bilde av siden slik
    den var før Tilbakemelding ble åpnet, og kopierer det til utklippstavla. Lim det inn i e-posten med Ctrl+V, eller last det ned.
    En e-postlenke kan ikke legge ved filer, derfor må bildet limes inn. Virker i Chrome og Edge. I andre nettlesere vises ikke valget.
- tilpasser siden seg skjermstørrelsen. På bred skjerm (tre kolonner) fyller den vinduet: «I rute» ligger nederst, og feltene viser så mange meldinger per side som får plass. På smalere skjerm kan siden rulles, og det vises 5 per side.
- blar du side for side i hvert felt med ▲ ▼
- åpner **ⓘ Om varslene** (øverst) en forklaring av hva varslene fanger opp og ikke
- klikker du på en melding for å åpne detaljpanelet til høyre. Panelet viser:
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

## Brukerveileder (`veileder/`)
- `Brukerveileder.pdf`: veileder for driftsoperatører og andre, med skjermbilder.
- `Brukerveileder-video.webm`: kort video som klikker seg gjennom Arbeidsvisning (spilles av i Chrome, Edge og Windows Mediaspiller).
- Alt lages av `veileder/lag_veileder.py` med **demodata** (ikke ekte drift). Teksten står i `veileder/brukerveileder.html`.
  Endrer du dashbordet, kjør `python veileder/lag_veileder.py` på nytt (eller med `bilder`, `pdf` eller `video` for bare én del).
  Krever Playwright på din egen maskin: `python -m pip install playwright` og `python -m playwright install ffmpeg`. Bruker installert Chrome.
- Demodataene (`veileder/demo/data`) lages av `veileder/demo/lag_demodata.py` fra et øyeblikksbilde av Enturs data (`veileder/demo/grunnlag`).
  RL-numrene er oppdiktet, og varslene er lagt til så alle typene vises. Klokka i demoen står fast på 15. des. 2026 kl. 13:15.
- Skjermbildene havner i `veileder/bilder/` og kommer ikke med i git (`*.png` i `.gitignore`), men de ligger inne i PDF-en.

## Utviklingslogg (`utvikling/`)
- `Utviklingslogg.pdf`: hva som er laget 4.–15. des., hvorfor, hva som er testet, og hvilke behov og begrensninger det har avdekket.
  Ment som underlag (brukertesting av behov) hvis dette skal inn i interne systemer. Teksten står i `utvikling/utviklingslogg.html`.
- `python utvikling/lag_utviklingslogg.py` tar bilder av eldre versjoner fra git (én om gangen, med dagens Entur-data) og lager PDF-en.
  `python utvikling/lag_utviklingslogg.py pdf` lager bare PDF-en på nytt. Bildene i `utvikling/bilder/` er ikke med i git.

## Innstillinger (øverst i scriptet i `index.html`)
- `SHOW_CARDS = false`: de store boksene med «% i rute» øverst er skjult. Sett til `true` for å vise dem igjen (da vises 3 meldinger per felt).
- `SHOW_WIDE_NONE = false`: «Vises på flest holdeplasser» og «Vises ikke på noen holdeplasser» er skjult. `true` gir dem og den gamle oppstillingen tilbake.
- `SIXTH_PANEL = "irute"`: raden nederst viser % i rute. Sett til `"saker"` for å vise «Flest saker nå» igjen.
- `UNSURE = ["metro", "water"]`: transportmidler med usikre sanntidsdata (vises stiplet og svakere).
- `WIDE_SHARE = 2 / 3`: terskelen for «Vises på flest holdeplasser».
- `OLD_DAYS = 7`: når en melding uten sluttid regnes som gammel.
- `HORIZON_HOURS = 12`: grensen i Storskjerm, og standard i Arbeidsvisning. «Sist opprettet» viser meldinger opprettet de siste
  så mange timene, «Avsluttes snarest» og «Starter snarest» meldinger som slutter / starter innen så mange timer (0 = alle).
