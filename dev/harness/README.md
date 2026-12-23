# Panel-Harness

Lädt das echte `essensplaner-panel.js` mit einem nachgebauten `hass` – ohne Home Assistant.
Die Antworten der Websocket-Befehle und Dienste stammen aus `data.json`, das `make_dump.py`
aus einer Test-Instanz mit erfundenen Daten (Musterstadt, 12345) aufzeichnet. Nur für die
Entwicklung: HACS liefert ausschließlich `custom_components/` aus.

```bash
pip install -r requirements_test.txt          # einmalig (wie für die Tests)
python dev/harness/make_dump.py               # data.json neu erzeugen (ca. 5 s)
node dev/harness/shot.js --tab shopping --out /tmp/einkauf.png        # Handy, dunkel, 2x
node dev/harness/shot.js --device desktop --theme light --tab plan \
     --do "text:Lasagne" --out /tmp/plan.png  # Schritte: click: text: fill: press: wait: eval: shot:
```

`shot.js` braucht Playwright mit Chromium (`npm i -g playwright`), meldet Konsolenfehler und
horizontalen Überlauf (Exit-Code 1) und listet Aufrufe ohne aufgezeichnete Antwort.

Im Browser: `python -m http.server 8765` im Repository starten und
`http://localhost:8765/dev/harness/index.html?theme=dark&admin=1&user=Alex&tab=plan` öffnen
(weitere Parameter: `sidebar=1`, `pref.<schlüssel>=<wert>`, `now=real`, `keep=1`,
`stockask=0` – „Vor dem Einräumen auswählen“ aus: alles Abgehakte liegt schon im Vorrat;
`rests=1` – „Gestern gekocht?“, ein Rezept auf Probe, Portionen im Vorrat;
`ready=1` – fertiges Essen im Vorrat und im Rezeptbuch, „Neue Rezepte prüfen“ mit
Vorschlägen, einem Link-Import und Korrekturen; in `shot.js` als `--query ready=1`).
`window.harness` zeigt Aufrufe (`calls`, `services`, `unmocked`, `toasts`) und löst mit
`harness.fire("shopping")` ein Änderungsereignis aus.

Neue Websocket-Befehle oder Dienste des Panels: in `make_dump.py` (`_record`) aufzeichnen –
Befehle, die etwas ändern, mit `_change()` (jede Antwort ist „Dump + diese eine Änderung“);
was sich im Speicher ändern soll, bekommt in `index.html` einen Eintrag in `SERVICE_HANDLERS`
bzw. `WS_HANDLERS`. Der Vorrat (1.8) wird dort aus seinen Zeilen neu gruppiert wie in
`inventory.py` (Gruppen, Mindestbestand, was auf „🏠 Einräumen“ wartet).
`data.json` wird nicht eingecheckt – nach Änderungen am Backend einfach neu erzeugen.
