# Changelog

## 1.11.0

- **🆕 Neue Rezepte prüfen:** Nichts kommt mehr ungeprüft ins Rezeptbuch. Rezepte aus dem Internet
  (auch per Sprache) und Vorschläge aus deinen Artikeln warten oben bei den Rezepten, bis du sie
  freigibst, änderst oder ablehnst. Art und Portionen lassen sich gleich dort antippen; was du
  ablehnst, kommt nicht wieder. Beides lässt sich dort abschalten; was du schon geändert hast, bleibt
  dabei liegen. Selbst eingetippte Rezepte kommen wie bisher direkt ins Rezeptbuch.
- **🍕 Artikel als Essen:** Tiefkühlpizza, Bistro-Baguette, Joghurt, Pudding oder Eis erkennt der
  Essensplaner jetzt selbst als Mahlzeit, Snack oder Dessert – mit den Portionen einer Packung, ganz
  ohne KI. Fertiges Essen lässt sich aus dem Artikel und aus dem Vorrat **direkt einplanen**
  (🍽️ Einplanen). Stimmt etwas nicht: Artikel → 🗂️ Einordnung → „Als Essen“. Ein Tipp auf ein
  Angebot öffnet jetzt seinen Artikel – so kommt die Pizza vom Prospekt direkt auf den Plan.
- **💶 Der richtige Preis:** Ein Rezept aus einem Artikel kostet, was genau dieser Artikel kostet – sein
  Angebot, sein normaler oder letzter bekannter Preis. Der Preis bleibt von selbst aktuell, durch
  Angebote, Onlinepreise und Kassenzettel. Was du selbst als Preis oder Angebot einträgst, geht vor.
  Beim Bearbeiten geht die Verbindung nicht mehr verloren.
- **Kein Essen für 0 €:** Fehlt ein Preis, wird er grob geschätzt und so gekennzeichnet. Nichts extra
  kostet ein Essen nur, wenn alles da ist – dann steht im Plan und im Rezept „🏠 im Vorrat“, sonst
  zeigt das Rezept, was fehlt. „Budget und Kosten“ sagt dazu, wie viele Sachen noch keinen Preis haben.
- **Einkaufsliste:** Zwei verschiedene Pizzen mit gleichem Namen sind jetzt zwei Artikel. „Produkt
  wechseln“ bleibt, auch wenn die Liste neu erstellt wird. − / + an einem Artikel mit mehreren
  Packungen rechnet den richtigen Preis.
- **Falsche Angebote behoben:** „Baguette“ bekommt nicht mehr den Preis eines Bistro-Baguettes und
  umgekehrt. Tee mit Zitrone ist keine Zitrone, Schokolade mit Ingwer kein Ingwer, und Knallerbsen
  sind keine Erbsen. Manche Rezepte kosten dadurch mehr oder weniger als bisher.
- **Falsche Mengen behoben:** „1 Pck. Lasagne“ kostet, was auf dem Kassenzettel stand, und nicht
  13 Cent. Vier Löffel Öl aus einem Angebot „je Stück“ kosten nicht mehr so viel wie 48 Flaschen,
  und ein Löffel Paprikagewürz keine 8 €.
- **Kochmodus am Handy:** „Weiter“, „Fertig“ und „Zutaten“ rutschen bei langen Rezeptnamen nicht mehr
  aus dem Bild. Ein neu gespeichertes Rezept öffnet sich jetzt zuverlässig.
- **Automatisch korrigiert:** Schon gespeicherte Rezepte aus Artikeln bekommen einmalig ihren
  Artikel und die passenden Portionen zurück. Was geändert wurde, steht bei „Neue Rezepte prüfen“.
- **Für Automationen:** `import_recipe` legt neue Rezepte jetzt zur Prüfung ab. Mit `review: false`
  kommen sie direkt ins Rezeptbuch; `add_recipe` kennt dafür `review: true`.

## 1.10.0

- **🧭 Neue Menüführung:** fünf Bereiche – Plan, Rezepte, Einkauf, Angebote und Profil. Am Handy
  liegen sie unten in Daumennähe, am PC oben in einer Zeile. Die Woche ist eine Leiste zum
  Antippen, Filter stecken hinter einem Knopf, Seltenes im Menü ⋮. Vorrat und Kassenzettel
  gehören jetzt zum Einkauf, Prospekte, Artikel und Läden zu den Angeboten, die Einstellungen
  zum Profil. Jede Seite merkt sich ihre Stelle.
  **Lieber wie bisher?** Profil → Menüführung → „Bisherig“ (zurück: ⚙️ → Menüführung). Die alte
  Ansicht ist unverändert, und die Wahl gilt nur für dieses Gerät.
- **🥩 Fleisch auf dem Plan** (Profil → Dein Plan): Egal, Ab und zu, Oft oder Fast immer. „Oft“ ist
  der Standard – etwa zwei von drei Hauptmahlzeiten sind mit Fleisch, seit 1.9.0 war es wegen
  des Preises nur noch etwa eine von drei. Was weg muss, geht weiter vor, und auch mit kleinem
  Budget bleibt Fleisch auf dem Plan: Dann gibt es eher Flammkuchen, Hackfleisch und Hähnchen
  als Braten. In der Vorschau lässt es sich unter „Anders planen“ für eine Woche ändern; dort
  steht auch, wie viele Mahlzeiten mit Fleisch sind. 🔄 und die KI halten sich daran.
  Bei Flexitarisch bleibt es bei höchstens zwei Fleischgerichten pro Woche.

## 1.9.0

**Der Planer denkt jetzt in Wochen:** zuerst nichts wegwerfen, dann der Preis, dann Abwechslung.

- **✨ Automatisch planen mit Vorschau:** Der Vorschlag zeigt, was der Einkauf an der Kasse
  kostet, was aus dem Vorrat gerettet wird und was übrig bleibt. Einzelne Gerichte lassen sich
  festhalten (📌), neu würfeln (🔄), selbst aussuchen (✏️) oder streichen (✕) – erst „Übernehmen“
  ändert den Plan. Dazu ein Motto (z. B. Asia, Mittelmeer, Ofen, Reste-Woche), vertraute oder
  neue Gerichte (Vertraut / Gemischt / Neugierig) und einmal kochen, zweimal essen.
- **Haltbarkeit zählt:** Was am Kochtag nicht mehr gut ist, wird nicht mehr eingeplant und
  wieder eingekauft. Frisches ohne Datum bekommt eine geschätzte Haltbarkeit; im Vorrat fragt
  „Noch gut?“ nach. Auch der Mindestbestand zählt Verdorbenes nicht mehr mit.
- **Preise wie an der Kasse:** Wochenkosten, Budget, Sensor und Sprache rechnen mit ganzen
  Packungen und ziehen den Vorrat ab. Das Budget kann dadurch anders aussehen als bisher.
- **🔁 Abgewandelte Gerichte:** Passt ein Tausch zu etwas, das weg muss, schlägt der Planer eine
  Variante vor („Paprika statt Tomaten“). Sie liegt auf Probe neben dem Rezeptbuch
  (Rezepte → „🧪 Auf Probe“), nach dem Essen fragt der Plan: „Ins Rezeptbuch?“
- **🤖 Rezepte erfinden** (zuerst aus, ⚙️ → 🤖 KI): Die KI erfindet Gerichte aus dem, was weg
  muss, und wandelt Rezepte nach Wunsch ab.
- **🍲 Reste:** „Gestern gekocht?“ mit Ja, Nein und Verschieben. Übrige Portionen kommen in den
  Kühl- oder Gefrierschrank und sind beim nächsten Planen eine fertige Mahlzeit. Hinweise wie
  „Koch gleich mehr Kartoffeln für Donnerstag“.
- **„Nicht gekocht“** legt die abgebuchten Zutaten zurück in den Vorrat.
- **Einkaufstage** (⚙️ → Koch- und Einkaufstage): Ein Angebot zählt, wenn es am Einkaufstag gilt.
- **Allergien und Ernährung** werden viel genauer erkannt (z. B. Camembert, Cashewkerne,
  Austernsauce, Pesto) – im ganzen Rezeptbuch, bei Resten und bei allem, was die KI erfindet.
  Manche Rezepte können dadurch neu als unpassend gelten.
- **Behoben:** Vergangene Mahlzeiten von heute werden nicht mehr verplant. Gekochtes kommt
  nicht erneut auf die Einkaufsliste; was zu Abgehaktem noch fehlt, steht wieder offen da.
  Die Liste für nächste Woche lässt stehen, was diese Woche noch isst. Abgehaktes bleibt mit
  dem bezahlten Preis in den Wochenkosten, auch wenn die Liste geleert wird. „Eier“ findet nicht
  mehr „Reis“. Stückgewichte und übliche Packungen für Frisches (keine 18 € mehr für einen
  halben Weißkohl). Veganes Hack ersetzt kein echtes und umgekehrt.
- **Datenschutz:** Die KI bekommt keine Vornamen mehr, und von frei eingetippten Texten nur noch
  die Lebensmittel – auch bei eigenen Artikeln und Angeboten. Der Abschnitt „Was die KI
  bekommt“ in der README ist richtiggestellt.

## 1.8.0

- **Vorrat in Packungen:** Anzahl × Menge je Packung („3 × 400 g Spätzle“), eine angebrochene
  Packung wird mitgeführt („+ 150 g angebrochen“). „1 Packung“ beim Verbrauchen und in
  Rezepten ist die eigene Packung. Abgehakte Einkäufe kommen mit ihrer Packung in den Vorrat.
- **Mehrere Haltbarkeitsdaten:** Gleiches am gleichen Ort steht als ein Eintrag im Vorrat,
  mit einer Zeile je Datum; zuerst wird verbraucht, was zuerst weg muss.
- **Einzelabnahme:** − / + nimmt genau eine Packung heraus bzw. legt eine dazu.
- **📌 Mindestbestand:** Fällt der Vorrat darunter, kommt der Artikel automatisch (einmal) auf
  die Einkaufsliste – mit der fehlenden Anzahl.
- **🏠 Einräumen:** Abgehakte Einkäufe lassen sich prüfen und auswählen, was mit welchem
  Datum und Ort in den Vorrat kommt; neue Einstellung „Vor dem Einräumen auswählen“.

## 1.7.2

- **KI sortieren – Menge je Durchlauf:** Bei „🤖 Artikel sortieren“ lässt sich wählen, wie
  viele Artikel ein Durchlauf nimmt (300, 1.000, 3.000 oder alle offenen). Der Fortschritt
  zeigt „x von y Artikeln fertig“, „⏹ Stopp“ beendet den Lauf nach der laufenden Anfrage –
  was sortiert ist, bleibt. Der Lauf geht in Home Assistant weiter, auch wenn die App zu ist.

## 1.7.1

- **Vorrat per Foto:** „📷 Foto“ im Vorrat – ein Foto vom Regal, vom Kühlschrank oder vom
  Einkauf; die KI-Aufgabe (z. B. Claude) listet auf, was sie erkennt, nach der Prüfung kommt
  es in den Vorrat. Es wird nur das Foto geschickt und danach gelöscht; was schon im Vorrat
  liegt, ist nicht vorausgewählt.
- **KI-Antwort abgeschnitten** („output token limit“): Artikel und Rezepte werden in
  kleineren Portionen sortiert und bei abgeschnittener Antwort automatisch mit weniger
  Einträgen erneut gefragt; die Meldung sagt, wo sich die Antwortlänge in Home Assistant
  erhöhen lässt.

## 1.7.0

Kurzfassung (ausführliche Notizen und README folgen).

- **Einkauf:** Anzahl je Artikel („2 ×“), gleiche Artikel werden zusammengefasst.
- **Ganze Packungen:** Die Planung bevorzugt Gerichte, die Packungen aufbrauchen – vor allem
  bei schnell Verderblichem; Hinweise im Wochenplan, im Gericht und im Einkauf.
- **Vorrat:** Bestand mit Lagerort und Haltbarkeit; die Einkaufsliste zieht ihn ab, Abhaken
  füllt ihn, „Gekocht“ verbraucht ihn (abschaltbar). Sprachsätze für den Vorrat.
- **Personen:** Jeder legt seinen Geschmack selbst fest; Kassenzettel für alle Nutzer.
- **Einstellungen:** neu gegliedert, Profil (Ernährung, Allergien, Küchen, Geräte, Kochtage).
- **KI:** Anbieter über Home Assistant einrichten (z. B. Anthropic mit Claude Haiku).

## 1.5.1

Rezepte nach Art und „Für einen weiteren Tag mitkochen“ (Kurzfassung, ausführliche Notizen
folgen). Datenversion 6.

- **Arten:** Mahlzeit, Frühstück, Snack, Dessert, Getränk, Beilage und Bestandteil (Saucen,
  Dips, Kräuterbutter) – nach Regeln bestimmt, im Rezept-Editor (und mit `kind` in
  `add_recipe` / `update_recipe`) selbst wählbar. Nur Mahlzeiten, Frühstück und Snacks werden
  allein eingeplant; der Rest kommt „Dazu“ zu einer Mahlzeit (`plan_meal` mit `extras`) und
  damit auf die Einkaufsliste und in die Kosten. Filter nach Art im Rezepte-Tab.
- **Reste:** „🍲 Für einen weiteren Tag mitkochen“ im Panel, `plan_leftover` und „Koch am
  Dienstag für Mittwoch mit“ – eingekauft und gerechnet wird am Kochtag für beide, die Reste
  kosten nichts.
- **Einkaufsliste:** Bleibt von einer ganzen Packung deutlich etwas übrig, steht es dabei
  („↪ 200 g übrig – z. B. für …“).

## 1.5.0

Eine Artikel-Datenbank mit echten Preisen, die Einkaufsliste mit Bild und Produkt, die Suche
über alle Läden, Prospekte aller Filialen, Anlässe mit Getränken, Saison und Fertiggerichte –
und auf Wunsch eine KI über Home Assistant. Deine Daten und Einstellungen bleiben erhalten
(Datenversion 5). Alles funktioniert ohne KI; neue Abfragen gibt es nur bei Quellen, die du
schon eingeschaltet hast. Wer den eingebauten Sprachagenten nutzt, kopiert
`custom_sentences/de/essensplaner.yaml` erneut (Anlässe, Getränke, Saison, Feiertage).
HACS-Release: `v1.5.0`.

### Update-Hinweise
- **69 neue mitgelieferte Rezepte** kommen automatisch dazu (176 statt 107): 25
  Fertiggerichte und 44 Beilagen, Vorspeisen, Desserts, Fest- und Grillgerichte, Snacks und
  Getränke für Anlässe. Gelöschte Rezepte bleiben gelöscht. **Keine Fertiggerichte?**
  „Fertiggericht“ unter ⚙️ → Allgemein → „Ausgeschlossene Zutaten“ eintragen – dann werden
  sie weder vorgeschlagen noch automatisch eingeplant (auch nicht für Anlässe), die Rezepte
  bleiben in der Sammlung.
- Beim ersten Start bekommen offene Artikel der Einkaufsliste und Rezeptzeilen, deren
  Abteilung 1.4 falsch geraten hatte, die richtige (Grillkohle ist kein Gemüse, Apfelschorle
  kein Obst, „Pizza Salami“ kein Aufschnitt …) – was du selbst gewählt hast, bleibt. Die
  Artikel-Datenbank füllt sich einmal aus dem Gespeicherten. Zurück auf 1.4 nur mit Backup.
- Neue Einstellungen mit Standard: 🤖 KI (keine), „Saison berücksichtigen“, „Anlässe im
  Wochenbudget“, „Getränkevorschläge mit Alkohol“ und „Prospekte aller Filialen“ (alle an).
  Ist marktguru an, lädt der Essensplaner damit die Prospekte aller deiner Filialen
  (höchstens 12 Anfragen je Abruf, eine Prospektliste meist 2–3× pro Woche) – abschaltbar.
- Das Wochenbudget zählt geplante Anlässe mit (abschaltbar). Die Dashboard-Karte zeigt
  Anlässe (`show_occasions: false` blendet sie aus). Nach dem Update den Browser einmal neu
  laden.

### 📦 Artikel-Datenbank
- Der Essensplaner merkt sich **jedes Produkt mit echtem Preis**, das er ohnehin sieht – je
  Kette, mit Bild (nur als Link), Marke, Packung, Normalpreis, Angebot, Grundpreis und
  Preisverlauf (bis zu 8 Preise): Angebote deiner Läden (EDEKA, ALDI-SÜD-Wochenangebote,
  marktguru), die passenden Treffer der REWE- und ALDI-SÜD-Onlinepreise und der Artikelsuche,
  Kassenzettel-Zeilen, Angebote, die du auf die Liste setzt, und eigene Artikel. **Ohne
  zusätzliche Abfrage**, nur echte Preise – nie geschätzte oder die einer anderen Kette.
- **Ein Produkt je Kette:** REWE- und ALDI-SÜD-Artikel an ihrer Artikelnummer, alle anderen
  an Marke + Name + Packung – die wöchentlich neuen Angebotsnummern von marktguru und EDEKA
  landen beim selben Produkt. Kommt die Artikelnummer später dazu, ziehen ⭐ und gemerkte
  Käufe mit. Derselbe Markenartikel bei einer anderen Kette steht als **„auch bei …“** dabei
  (nie für Eigenmarken wie ja!, Milsani, Milbona, K-Classic oder GUT&GÜNSTIG).
- **Normalpreis** in der Reihenfolge eigener Preis, Kassenzettel, REWE-/ALDI-Onlinepreis,
  Prospekt; er gilt 90 Tage („Stand …“). Eine Kassenzettel-Zeile gehört zu einem bekannten
  Produkt, wenn Zutat und Preis (±15 %) passen.
- **⭐ Lieblingsprodukt** je Zutat; was du aus einem Angebot auf die Einkaufsliste setzt,
  dort wählst oder abhakst, wird als „gewählt“ bzw. „gekauft“ gemerkt (höchstens drei
  Produkte je Zutat).
- Klein und schnell: höchstens 3000 Produkte in einer eigenen Datei
  (`.storage/essensplaner.products.<id>`, etwa 1–2 MB, höchstens alle 30 s geschrieben),
  täglich aufgeräumt (nach 120 Tagen ohne Sichtung; eigene, ⭐, gemerkte und verwendete
  Produkte und Produkte mit gültigem Angebot bleiben). Non-Food wird nicht gespeichert.
  Schaltest du marktguru, ALDI SÜD oder EDEKA aus, verschwinden ihre Angebote auch hier.
  Die Datei wird mit der Integration gelöscht; die Diagnose-Daten enthalten nur Anzahlen.
- **Eigene Artikel** mit Laden, Name, Marke, Packung, Preis, Zutat, Abteilung und Bild-Link
  (`https://…`); jeder Artikel lässt sich **„🍕 Als Rezept speichern“** (ein Fertiggericht
  mit „Nach Packungsanleitung zubereiten.“, Bild und den Kategorien „Fertiggericht“ und
  Hauptgericht, Dessert oder Snack; ein Getränk als „Getränk“).
- **Panel – neuer Tab „📦 Artikel“** (zwischen Einkaufsliste und Angeboten): Karten wie bei
  den Angeboten (Bild, Marke, Packung, Preis, durchgestrichener Normalpreis, Grundpreis,
  Laden, Herkunft des Preises, „Stand …“, 🧾 gekauft, ✍️ eigener), Läden als Chips (mehrere,
  gemerkt), Abteilungen, ⭐ Favoriten / 🏷️ Angebote / 🧾 Gekauft / ✍️ Eigene mit Anzahl,
  Lebensmittel / Drogerie & Haushalt, Suche und Sortierung (Preis, Grundpreis, Ersparnis,
  Name, zuletzt gesehen), 60 je Seite. ☆/⭐ und „➕ Auf die Einkaufsliste“ direkt auf der
  Karte. Antippen öffnet die Details: großes Bild, Preisverlauf, ⭐ je Zutat, „🔁 Auch bei …“,
  wie oft gewählt und gekauft, Als Rezept speichern, eigene Artikel bearbeiten und löschen.
  „＋ Eigener Artikel“ mit Bildvorschau.
- Neue Aktionen `search_products` und `save_product`, Websockets `essensplaner/products`,
  `product_detail`, `product_save`, `product_delete`, `product_favorite`,
  `product_alternatives` und `product_to_recipe`.

### 🛒 Einkaufsliste mit Produkten
- Jeder Artikel bekommt das **Produkt**, das du in seinem Laden kaufst – in dieser
  Reihenfolge: das Produkt der Rezeptzeile oder das, das du gewählt hast, dein **⭐
  Lieblingsprodukt**, ein dort öfter gewähltes oder gekauftes, sonst das **günstigste
  passende** für die benötigte Menge (bevorzugt das Angebot, mit dem der Artikel ohnehin
  berechnet ist). Lieblings-, gewählte und gemerkte Produkte bestimmen auch den Preis.
- Ein **⭐ Lieblingsprodukt bindet den Laden** wie „immer hier“ (Hauptladen, wenn er es oder
  denselben Markenartikel hat, sonst die Kette des Lieblingsprodukts – nur, wenn sie einer
  deiner Läden ist); „immer hier“ und eine eigene Ladenwahl gehen vor. Gemerkte Käufe binden
  keinen Laden. Ein selbst gewähltes Produkt zählt auch beim Ladenvergleich: Angebote
  anderer Produkte verschieben den Artikel dann nicht.
- **Im Panel** steht vor jedem Artikel sein Bild (sonst das Symbol der Abteilung), darunter
  Marke und Produkt mit dem Grund („⭐ Lieblingsprodukt“, „von dir gewählt“, „schon
  gekauft“ …). Antippen öffnet **„Produkt wählen“**: „🤖 Automatisch“ und die passenden
  Produkte aller Läden, günstigste für die benötigte Menge zuerst, mit „aktuell“, ⭐,
  „günstigster“ und 🏷️ – und **„⭐ Immer dieses“**. In der To-do-Liste steht „📦 Marke
  Produkt“ in der Beschreibung. Neu erstellte Listen behalten das gewählte Produkt.
- **„Artikel hinzufügen“ sucht in allen deinen Läden** – mit Bild vorne, Laden-Chip, Marke,
  Preis, Packung und Angebot, aus der Artikel-Datenbank, der Preisliste, eigenen Angeboten,
  zuletzt gekauften Artikeln und zuletzt den Richtwerten. Der Artikel selbst steht vor
  anderen Produkten („Butter“ vor „Butterkeksen“), darin das **Günstigste zuerst** (Preis je
  kg bzw. l, Stückpreise für sich, dann Packungspreis). Die Live-Suche fragt REWE, ALDI SÜD
  und marktguru gleichzeitig (je Anbieter höchstens eine Anfrage pro Sekunde). Antippen
  setzt genau dieses Produkt mit Preis und Laden auf die Liste.
- Neue Aktion `set_shopping_product` (Produkt wechseln, `remember: pick` bzw. `favorite`),
  `add_shopping_item` mit `product_id`, Websocket `essensplaner/shopping_set_product`;
  `article_search` kennt `scope: all` und `limit`. Sprache und Aktionen suchen ohne `scope`
  wie bisher im Hauptladen.

### 📰 Prospekte aller Filialen
- Mit marktguru (eigenes Risiko) und der neuen Einstellung **„Prospekte aller Filialen“**
  (an) bekommt **jede** gespeicherte Filiale ihre Prospekte als Seitenbilder – auch EDEKA und
  ALDI SÜD, aktuelle und kommende Woche. Bisher gab es Prospekte nur für Ketten ohne
  Einzelangebote (NORMA). Je Postleitzahl und Branche eine Anfrage, höchstens 12 je Abruf
  nach den Angeboten, und eine Liste nur, wenn sie fällig ist (nach 3 Tagen; sonntags und
  montags einmal, wenn die neue Woche fehlt; nach 24 Stunden ohne aktuellen Prospekt; neue
  Läden) – beim täglichen Check um 06:xx auch zwischen den Angebotsabrufen.
- **ALDI SÜD** (Einstellung „ALDI-SÜD-Preise“): fehlen die marktguru-Prospekte, kommen
  Titelbild und Link der Prospekte dieser, der nächsten und der übernächsten Woche von
  www.aldi-sued.de/prospekte (eine Anfrage; lehnt ALDI ab, 7 Tage Pause).
- Für jede Kette ein **Link zu ihrer Prospektseite** – ohne Abfrage. Geprüft wurden die
  Quellen aller Ketten (11/2026): die Nutzungsbedingungen von edeka.de untersagen das
  automatische Auslesen, Lidl hat keine eigene Einstellung, REWE und Netto lehnen die
  ehrliche Kennung ab, Rossmanns robots.txt schließt KI-Agenten aus – sie alle bekommen nur
  den Link.
- **Panel: Angebote → „📰 Prospekte“** (dritter Bereich): Kacheln mit Titelbild, Kette,
  Filialen, „gültig bis“, Seitenzahl und „nächste Woche“, Diese Woche / Nächste Woche /
  Alle, Kacheln mit Link für Ketten ohne Prospekt. Antippen öffnet den Prospekt **im
  Vollbild**: wischen, ‹ › oder Pfeiltasten, Schieberegler, nur die Seiten in der Nähe
  werden geladen, Doppeltippen oder 🔍 zoomt (große Seitenbilder), „Öffnen ↗“, Esc schließt.
- Die NORMA-Kacheln aus 1.4 nutzen dieselben Prospektlisten und fragen beim stündlichen
  „Angebote aktualisieren“ nicht mehr jedes Mal neu. Schaltest du marktguru bzw. ALDI SÜD
  aus, verschwinden ihre Prospekte sofort.
- Neue Aktion `get_leaflets`, Websocket `essensplaner/leaflets`.

### 🎉 Anlässe & Getränke
- **Anlässe** als eigener Eintrag im Wochenplan: Filmabend, Grillabend, Familienessen,
  Weihnachtsessen, Silvester, Geburtstag, Brunch, Raclette-Abend, Fondue, Party, Osteressen
  oder ein freier „Anlass“ – mit Datum, Uhrzeit (oder ganztägig), Dauer, Gästen und Kindern
  (halbe Portion) und Gängen (Vorspeise, Hauptgang, Beilagen, Dessert, Snacks, Getränke,
  Zubehör). Einträge sind Rezepte, Produkte oder Freitext mit Menge.
- **Vorschläge je Gang** nach denselben Regeln wie der Wochenplan, passend zur Vorlage und
  zur Saison; „gleich vorschlagen“ füllt Gerichte, Getränke und **Zubehör je Gäste**
  (Grillkohle 2,5 kg je 6, Popcorn, Servietten, Raclettekäse 200 g je Person …). Mengen von
  Getränken und Zubehör wachsen mit den Gästen, solange du sie nicht selbst geändert hast.
  Optional **🤖 KI-Menü**.
- **Kosten** je Anlass und im Tag des Wochenplans, im Wochenbudget (abschaltbar).
  Die **Einkaufsliste** der Woche schließt die Anlässe ihrer Tage ein; „🛒 Einkaufsliste für
  den Anlass“ (`generate_shopping_list` mit `occasion`) erzeugt eine eigene Liste und nimmt
  den Anteil aus der Wochenliste heraus; hat das Einkaufen dafür begonnen, bleibt sie
  getrennt.
- **Kalender, Sensor:** jeder Anlass ist ein Termin („🎬 Filmabend“, mit Gängen, Gästen und
  Kosten); ein neuer Termin „Anlass: Grillabend“ (auch „Feier:“, „Event:“) plant einen,
  Löschen des Termins löscht ihn. Neuer Sensor `sensor.essensplaner_next_occasion`, die
  Sensoren für heute und morgen haben das Attribut `occasions`. Der automatische Plan lässt
  die Mahlzeit frei, die ein Anlass mit Hauptgang ersetzt. Anlässe werden ein Jahr nach
  ihrem Datum gelöscht.
- **Getränke** passend zu Gericht, Anlass und Jahreszeit (Rotwein zu Braten und Wild,
  leichter Rotwein zu Pasta und Pizza, Weißwein zu Fisch und Geflügel, Silvaner zu Spargel,
  Bier zum Grillen, Riesling feinherb zu Asiatisch, Sekt zum Anstoßen, Kaffee und Kakao zum
  Dessert, Glühwein und Kinderpunsch im Advent, Hugo und Bowle im Sommer …): **immer
  mindestens zwei alkoholfreie**, mit Kindern Kindergetränke, höchstens zwei mit Alkohol und
  keine, wenn „Getränkevorschläge mit Alkohol“ aus ist. Mengen nach Gästen, Kindern und
  Dauer; Getränke im Angebot deiner Läden stehen weiter vorn. Angebote für Getränke werden
  nur für geplante Getränke gesucht (Mahlzeiten, Anlässe, Merkliste), nie für Favoriten.
- Getränke-, Beilagen-, Vorspeisen-, Dip- und Saucen-Rezepte landen **nie als Hauptgericht** im
  Wochenplan (Beilagen und Vorspeisen als Snack nur, wenn sie auch „Snack“ sind).
- **Panel:** Anlass-Karten im Tag („🎬 Filmabend · 20:00 · 👥 4 · ≈ 33 €“), „🎉 Anlass
  planen“ (Vorlage, Datum, Uhrzeit, Gäste, Kinder, auf Wunsch gleich gefüllt) und der
  **Anlass-Editor** (am Handy als ganze Seite, jede Änderung sofort gespeichert): Gänge als
  Chips, „＋ Gericht“ mit Vorschlägen und Gründen, Rezeptsuche und Freitext, weitere Gänge,
  Getränke mit „mit Alkohol“ / „alkoholfrei“, „🍷 mit Alkohol“ und „🤖 KI-Vorschläge“,
  Zubehör als Checkliste, „💡 Menü vorschlagen“ / „🤖 KI-Menü“ mit „✓ Fehlendes
  übernehmen“, Kosten, Notizen, Einkaufsliste und Löschen. Im Rezept **„🍷 Passt dazu“**,
  im Eintrag einer Mahlzeit **„🍷 Getränk hinzufügen“**; der Wochenplan zeigt die Getränke
  unter der Mahlzeit.
- Neue Aktionen `save_occasion`, `delete_occasion`, `get_occasions`, `suggest_occasion_menu`
  (`ai`, `apply`) und `suggest_drinks`; `plan_meal` mit `drinks`, `generate_shopping_list`
  mit `occasion` und `include_occasions`. Websockets `essensplaner/occasion_save`,
  `occasion_delete`, `occasion_suggest` und `drinks_suggest`; `essensplaner/data` liefert
  `occasions` und `occasion_meta`. Die Anlässe liegen in der Hauptdatei (`occasions`).

### 🍂 Saison & Fertiggerichte
- **Saisonkalender für Deutschland** (etwa 50 Obst- und Gemüsesorten, Gans, Wild, Matjes,
  Muscheln …) und die Zeiten des Jahres: Fasching, Ostern, Grillzeit, Oktoberfest,
  Martinstag, Adventszeit, Weihnachten und Silvester (Ostern und Advent berechnet). Es zählt
  nur Frisches – „Tomatenmark“, „Kürbiskerne“, „Apfelmus“ oder Dosenware nicht.
- **Alle Planungsarten** bevorzugen, was gerade Saison hat; typische Saisongerichte außerhalb
  ihrer Zeit (Spargel im November) kommen seltener. Abschaltbar mit „Saison berücksichtigen“.
  Neue Planungsart **„Saisonal“** (auch „plane die Woche saisonal“).
- **Gründe:** `suggest_recipes` und `auto_plan` nennen, warum ein Rezept passt („⭐ Favorit“,
  „🍂 Saison: Kürbis“, „🏮 Martinstag“, „🏷️ Angebot: Hackfleisch“); das Panel zeigt sie bei
  den Vorschlägen und nach dem automatischen Planen.
- **„✨ Automatisch planen“** hat den Schalter **„🤖 mit KI“** (`auto_plan` mit `ai: true`):
  die Regeln wählen die 40 passendsten Rezepte, die KI ordnet sie nur. Der Dialog schließt
  danach nicht mehr mit einer Meldung, sondern zeigt jede eingeplante Mahlzeit mit ihren
  Gründen (und, mit KI, ob sie geantwortet hat oder nach Regeln geplant wurde).
- **Panel:** Zeile „Jetzt Saison: Gans ✨, Grünkohl … 🏮 Martinstag · bald: …“ unter der
  Heute-Karte mit dem **🍂 Saisonkalender** (Monat für Monat: Obst und Gemüse – ✨ neu, ⏳ bald
  vorbei –, Zeiten des Jahres, passende Rezepte, was nicht Saison hat); 🍂-Abzeichen auf den
  Rezeptkarten, Filter „🍂 Saison“, Saison-Hinweise im Rezept.
- **25 Fertiggerichte** (TK-Pizza Salami und Margherita, TK-Lasagne, Maultaschen, Ravioli
  aus der Dose, Currywurst mit Pommes, Frühlingsrollen, Flammkuchen, Kartoffelpuffer, Chicken
  Nuggets, Bami Goreng, Kaiserschmarrn …) mit Zutaten in Prospekt-Schreibweise, damit
  Angebote wie „Wagner Steinofen Pizza Salami“ passen, und **44 Rezepte für Anlässe**
  (Kartoffelsalat, Krautsalat, Grillgemüse, Tzatziki, Apfelrotkohl, Klöße, Gänsekeulen,
  Käsefondue, Desserts, Snacks, Glühwein, Kinderpunsch, Erdbeerbowle, alkoholfreie Bowle,
  Hugo mit und ohne Alkohol, Apfelschorle, Eistee, Heiße Schokolade, Virgin Mojito …).
  Fertiggerichte werden nur halb so oft vorgeschlagen (als ⭐ Favorit normal) und nicht zwei
  Tage hintereinander.
- **Über 70 neue Richtpreise** (Bier, Sekt, Kindersekt, Glühwein, Limonade, Schorlen, Eistee,
  Saft, Tee, TK-Pizza, Maultaschen, Chips, Nachos, Popcorn, Grillkohle, Anzünder,
  Servietten, Pappteller, Raclettekäse, Gänsekeulen, Klöße …) und korrigierte Abteilungen
  (Grillkohle, Schorlen, Punsch, Snacks, Teige, Klöße, Wild, Gans, Partybedarf). „(TK)“ in
  einer Rezeptzeile heißt Tiefkühl, „1 Dose Mais“ Konserven. „Pizza Salami“ ist kein
  Salami-Angebot mehr, „Pizza-Mozzarella“ bleibt Mozzarella.
- Websocket `essensplaner/season`; `essensplaner/data` liefert `season` und
  `recipe_season`. Neues Tool `essensplaner_get_season`.

### 🤖 KI über Home Assistant (optional)
- Neuer Bereich **⚙️ → 🤖 KI**: eine **KI-Aufgabe** (`ai_task`) oder ein
  **Gesprächsagent** (`conversation`) aus Home Assistant – z. B. Claude (Integration
  Anthropic), OpenAI, Google, Ollama lokal oder mit Cloud-Modellen oder dein eigener Agent
  wie Jarvis/Hermes –, Funktionen zum An- und Abhaken (Anlässe, Getränke, Saisonplan, Kassenzettel-Fotos an;
  Produktzuordnung aus) und **„Verbindung testen“** (Zeit oder Fehler, auch vor dem
  Speichern). Der Essensplaner speichert **keine API-Schlüssel**.
- Genutzt wird die KI **nur auf Knopfdruck** („🤖 KI-Menü“, „🤖 KI-Vorschläge“, „🤖 mit KI“,
  „🤖 Mit KI auslesen“ bzw. `ai: true` in den Aktionen), eine Anfrage nach der anderen (bis
  zu 2 Minuten), dieselbe Anfrage 10 Minuten aus dem Speicher. Antworten werden gegen deine
  Rezepte geprüft und nie ungefragt übernommen; ohne KI oder bei einem Fehler gelten die
  Regeln und der Grund steht dabei.
- Einen Gesprächsagenten fragt der Essensplaner jedes Mal in einem neuen Gespräch. Während
  einer Essensplaner-Anfrage lehnen die Essensplaner-Tools ab, und jede Anfrage endet mit
  „Benutze keine Werkzeuge. Antworte nur mit JSON.“ – Jarvis ruft sich so nicht selbst auf.
  Die Sprachbefehle fragen nie die KI.
- **Datenschutz:** die KI bekommt nur Rezeptnamen und Kategorien, die Art des Anlasses (nicht
  seinen Namen), Saison- und Angebotszutaten, Monat, Gäste- und Kinderzahl und ausgeschlossene
  Zutaten – nie Notizen, Filialen, Adressen oder Kassenzettel-Texte. Die Diagnose-Daten
  zeigen nur den Zustand (eingerichtet, erreichbar, letzte Dauer), keine Fragen oder
  Antworten.
- **Kassenzettel-Fotos** brauchen weiter eine KI-Aufgabe: ohne eigene Wahl unter ⚙️ →
  Kassenzettel nimmt der Essensplaner die KI aus „🤖 KI“, wenn sie eine KI-Aufgabe ist. Ist
  die Funktion „Kassenzettel-Fotos“ ausgeschaltet, sagt „Mit KI auslesen“ das.
- Websockets `essensplaner/ai_status` und `essensplaner/ai_test` (nur Administratoren);
  `essensplaner/data` sagt allen Benutzern, welche KI-Knöpfe es gibt (`ai`, ohne Entität).

### Jarvis
- **Fünf neue Tools** (jetzt 28) mit deutschen Sätzen: `essensplaner_plan_occasion` („Plane
  einen Filmabend am Samstag für 4.“), `essensplaner_get_occasion` („Was gibt es
  Weihnachten?“), `essensplaner_edit_occasion` („Füge Kartoffelsalat zum Grillabend hinzu.“,
  „Zum Grillabend kommen 8 Personen.“), `essensplaner_suggest_drinks` („Welcher Wein passt
  zur Lasagne?“, „Was trinken wir zum Grillen?“) und `essensplaner_get_season` („Was hat
  gerade Saison?“, „Welches Gemüse hat im Mai Saison?“).
- Datumsangaben verstehen **Feiertage**: Heiligabend, Weihnachten, 1./2. Weihnachtstag,
  Silvester, Neujahr, Ostern, Ostermontag, Karfreitag, Pfingsten, Nikolaus, Valentinstag,
  Muttertag, Vatertag, Halloween (immer der nächste).
- „Wo ist Butter am günstigsten?“ nennt das Produkt hinter dem Preis („… 1,59 € (Milsani
  Butter, 250 g)“); „Setz Butter auf die Einkaufsliste“ nimmt dein ⭐ Lieblingsprodukt („dein
  Lieblingsprodukt …“); „Was kostet der Essensplan?“ nennt die Anlässe der Woche; „Plane die
  Woche saisonal“.

### Korrekturen und Kleines
- Alle Abfragen senden die Kennung `HA-Essensplaner/1.5`.
- **EDEKA:** die Nutzungsbedingungen von edeka.de untersagen inzwischen das automatische
  Auslesen ohne Zustimmung; der Schalter „EDEKA-Angebote“ und das README sagen das jetzt –
  wie marktguru nur auf eigenes Risiko und nur privat.
- Der Knopf „💡 Vorschläge“ beim Planen einer Mahlzeit war seit 1.3 unsichtbar (er lag
  außerhalb des Bildschirms) – jetzt ist er da; Zeilen und Sterne im Auswahldialog sind auf
  Touch-Geräten mindestens 40 px hoch.
- Eine schon gekochte Mahlzeit bleibt gekocht, wenn du dasselbe Gericht erneut planst (z. B.
  mit anderen Portionen oder einem Getränk).
- Die Navigation der Einstellungen markiert beim Scrollen den richtigen Bereich (sie sprang
  nach langem Scrollen zurück und konnte den letzten Bereich nie markieren).
- Bilder, die nicht laden, werden durch ein Symbol ersetzt und nicht immer wieder
  abgefragt.
- Am Handy heißt der Umschalter der Angebote „Rezepte / Läden / Prospekte“.
- Alle Felder der Aktionen haben in den Entwicklerwerkzeugen ein Beispiel oder einen
  Standardwert.

## 1.4.0

Preise und Angebote direkt von den Ketten, alle Angebote deiner Läden, Kassenzettel als echte
Ladenpreise, Drogerien als Läden – und alle Einstellungen im Panel. Deine Daten und
Einstellungen bleiben erhalten; alle neuen Online-Quellen sind aus, bis du sie einschaltest.
Wer den eingebauten Sprachagenten nutzt, kopiert `custom_sentences/de/essensplaner.yaml` erneut
(neue Ketten). HACS-Release: `v1.4.0`.

### Einstellungen im Panel
- **⚙️ oben rechts im Panel** öffnet alle Einstellungen (am Handy als ganze Seite, am PC als
  großes Fenster): Allgemein, Budget & Planung, Angebote & Preisquellen, Läden & Einkauf und
  Kassenzettel, jedes Feld mit kurzer Erklärung. Geprüft wird wie bisher (Bereiche, mindestens
  eine Mahlzeit, marktguru braucht eine Postleitzahl oder Läden mit Postleitzahl); Fehler
  stehen direkt am Feld, gespeichert werden nur geänderte Werte. Danach lädt der Essensplaner
  neu, das Panel verbindet sich von selbst wieder. Nur für Administratoren. Neue Websockets
  `essensplaner/get_settings` und `essensplaner/save_settings`.
- **„Konfigurieren“ unter Einstellungen → Geräte & Dienste** hat nur noch einen Schalter:
  „Panel in der Seitenleiste anzeigen“ – damit kommst du immer wieder an die Einstellungen.
  Alle anderen Werte bleiben beim Speichern dort unverändert. Die Einrichtung
  (Beispielrezepte, Portionen) ist gleich geblieben.
- Die neuen Quellen (EDEKA-Angebote, ALDI-SÜD-Preise, KI-Aufgabe für Kassenzettel) gibt es nur
  in den Einstellungen des Panels, ebenso REWE-Onlinepreise und marktguru (mit dem
  AGB-Hinweis direkt am Schalter). Für neue Installationen ist alles aus.
- Fehlermeldungen, Sprachantworten und Hinweise im Panel verweisen auf die Einstellungen im
  Panel statt auf „Konfigurieren“; Hinweise wie „Einschalten: ⚙️ Angebote & Preisquellen“
  öffnen den passenden Bereich.

### Drogerien als Läden
- **Rossmann, dm, Müller und Budni** gibt es als Ketten: in der Filialsuche (OpenStreetMap,
  Drogerien sind dort `shop=chemist`), beim Speichern von Hand, in den Einstellungen, per Sprache
  („Was kaufe ich bei Rossmann?“, „Was kaufe ich in der Drogerie?“, „Was hat Rossmann im
  Angebot?“) und bei Angeboten. Ein „Müller“-Leuchtengeschäft oder -Optiker wird nicht als
  Drogerie erkannt.
- Neue Abteilungen **„Drogerie & Körperpflege“** und **„Haushalt & Reinigung“** mit gut 30
  Richtwerten (Zahnpasta, Duschgel, Waschmittel in Waschladungen, Toilettenpapier in Rollen …).
  „Crème fraîche“ bleibt ein Milchprodukt.
- Bei „Hauptladen + Ausnahmen“ kommen diese Artikel in deine Drogerie; Lebensmittel nur für
  ein echtes Angebot. Eine Drogerie wird nie automatisch Hauptladen, Drogerie-Angebote
  („Babyöl“) zählen nie für Lebensmittel.
- Eine Drogerie, die in 1.3 als andere Kette gespeichert wurde (z. B. „ROSSMANN
  Drogeriemarkt“ als Marktkauf), wird beim Update auf die richtige Kette umgestellt; die
  Prospektpreise, die 1.3 dafür von Marktkauf gelernt hatte, werden verworfen (keine
  „Marktkauf“-Spalte in der Preisliste). Offene Artikel aus 1.3 wie „Toilettenpapier“ oder
  „Zahnpasta“ bekommen ihre neue Abteilung (und kommen in die Drogerie), Rezeptzeilen wie
  „1 Rolle Blätterteig“ die neue Einheit Rolle.

### Preise und Angebote direkt von den Ketten
- **ALDI-SÜD-Onlinepreise** (experimentell, Einstellung „ALDI-SÜD-Preise“ unter ⚙️ →
  Angebote & Preisquellen, standardmäßig aus): einmal pro Woche Normalpreise von der
  ALDI-SÜD-Website für deine ALDI-SÜD-Filiale (die nächste ALDI-Filiale wird über die Lage
  deiner Filiale – auf ca. 100 m gerundet – bzw. von Zuhause – auf ca. 1 km gerundet –
  bestimmt; „🔗 ALDI-Filiale verknüpfen“ / `find_aldi_stores`). Reduzierte Artikel: der Streichpreis wird als Normalpreis
  gelernt, der reduzierte Preis ist bis Samstag ein Angebot. Auch „Artikel hinzufügen“ sucht
  bei ALDI SÜD live. Die ALDI-SÜD-Wochenangebote („Wochenangebote“) sind abrufbar und kommen in
  die Angebotsübersicht.
- **EDEKA-Angebote deines Markts** (Einstellung „EDEKA-Angebote“ unter ⚙️ → Angebote &
  Preisquellen, standardmäßig aus): täglich die Prospekt-Angebote deines EDEKA-Markts von
  edeka.de – mit Packung, Grundpreis, Gültigkeit, PAYBACK-/App-Hinweis und Pfand als Hinweis.
  Passende Angebote zählen für Planung, Budget und Einkaufsliste dieser Filiale. Markt
  verknüpfen: „🔎 EDEKA-Markt suchen“ / `find_edeka_markets`, dann `save_branch` mit
  `edeka_market_id` – die Angebote werden etwa eine Minute danach geladen.
- Die Angebotsbilder lädt dein Browser von `offer-images.api.edeka` (EDEKA) bzw.
  `dm.emea.cms.aldi.cx` (ALDI SÜD), wie bisher die marktguru-Bilder von `cdn.marktguru.de`.
- `refresh_prices` kennt die Quellen `aldi` und `edeka`; neue Aktionen `find_aldi_stores` und
  `find_edeka_markets`. Beide Ketten pausieren 7 Tage, wenn sie automatische Abfragen ablehnen;
  es wird nichts umgangen.
- **REWE-Onlinepreise:** ist ein gesuchter Artikel gerade reduziert, wird der Streichpreis
  als Normalpreis gelernt und der reduzierte Preis ist bis Samstag ein Angebot deiner
  REWE-Filiale (auch unter „Alle Angebote meiner Läden“ und in der Preisliste). Eine
  öffentliche Liste aller Angebote eines REWE-Markts gibt es nicht (Bot-Prüfung) – die
  übrigen REWE-Angebote kommen weiter über marktguru oder von dir.

### Alle Angebote deiner Läden (Angebotskatalog)
- Der Essensplaner kennt jetzt **alle aktuellen und kommenden Angebote deiner gespeicherten
  Läden**, nicht nur die zu deinen Rezepten: EDEKA (dein Markt) und ALDI SÜD
  (Wochenangebote) direkt von den Ketten, die übrigen Ketten über marktguru – nur wenn du
  marktguru eingeschaltet hast. Ketten, für die marktguru nur Prospektbilder hat (oft NORMA
  oder EDEKA), bekommen die Prospektseiten als Bilder mit Link zum Prospekt.
- **Viel weniger Abfragen bei marktguru:** statt einer Suche je Zutat (bis zu ~90 am Tag) wird
  je Kette und Postleitzahl der ganze Prospekt geladen – für sechs Läden etwa 10–15 Anfragen,
  alle 3 Tage und zum neuen Prospekt (Samstag, Sonntag und Montag je einmal – REWE und Netto
  veröffentlichen die neue Woche erst am Sonntag). Ein fehlgeschlagener Abruf wird beim
  nächsten Tagesabruf wiederholt, nicht im Minutentakt. Der Abgleich mit Rezepten,
  Merkliste, Einkaufsliste und Preisliste passiert lokal – auch für das, was du nach dem
  Abruf auf die Einkaufsliste setzt, planst oder als Preis einträgst (etwa eine halbe Minute
  später, ohne neue Anfrage; ebenso beim täglichen Check und mit „Angebote aktualisieren“
  in der Sperrstunde: „Angebote neu abgeglichen“). „Angebote aktualisieren“ fragt
  höchstens einmal pro Stunde (außer deine Läden haben sich geändert). Lehnt marktguru ab,
  wird 7 Tage pausiert – auch die Live-Suche und „Artikel hinzufügen“. Schaltest du marktguru
  aus, verschwinden seine Angebote sofort.
- Angebote werden nach dem Produkt selbst zugeordnet, nicht nach Sorte oder Füllung:
  „Skyr Drink Erdbeere“ ist kein Erdbeer-Angebot, ALDIs „Apfelmus 360 g, Apfel“ kein Apfel,
  „Granatapfel“ kein Apfel, „Kräuterbutter“ keine Butter, „Kaffeemilch“ und „Buttermilch“
  keine Milch, „Geschirrreiniger“ kein WC-Reiniger; Sorten nach dem Komma sind keine eigenen
  Produkte („Buitoni Pizza, Salami oder Schinken“ ist Pizza, „Knorr Fix, Spaghetti
  Bolognese oder Lasagne“ keine Spaghetti), eine Liste von Produkten schon („Tomaten,
  Gurken oder Paprika“); gelernte Normalpreise
  stammen nur von Angeboten des Produkts selbst. Lebensmittel bei Drogerien (Kaffee, Riegel,
  Haferdrink) erscheinen unter „Lebensmittel“.
- „TK-Erbsen“, „TK-Spinat“ & Co. bekommen ihre Angebote auch, wenn „tiefgefroren“ nur in der
  Beschreibung steht (EDEKA, marktguru). Aufzählungen wie „iglo Rahm-, Würz- oder
  Blatt-Spinat“, „Birkel’s No. 1, 7-Hühnchen oder 3 Glocken Nudeln“, „Joghurt oder Pudding“
  und gefüllte Nudeln („Gefüllte Kartoffel Gnocchi“) behalten ihre Zutat. Die EDEKA-Angebote
  für Rezepte und Einkaufsliste werden genauso zugeordnet wie in der Gesamtübersicht
  („Granatäpfel“, „Ingwer Shot“, „Kondensmilch“ zählen nicht als Äpfel, Ingwer, Milch).
- Selbst eingetragene Angebote (z. B. aus dem NORMA-Prospekt) und die reduzierten Artikel von
  ALDI SÜD und REWE stehen auch unter „Alle Angebote meiner Läden“ bei ihrem Laden und in der
  Preisliste; ein mit „📌 Merken“ übernommenes Angebot erscheint dort nur einmal. Die
  Prospektseiten eines Ladens bleiben dabei sichtbar, damit du das nächste Angebot eintragen
  kannst. Ein Angebot „Butter 250 g“ gilt für Butter (250 g), nicht für eine eigene Zeile.
- **Normalpreise aus dem ganzen Prospekt:** Streichpreise, Lidls „Normalpreis: 1.35“ und die
  Streichpreise von ALDI SÜD werden für alle Artikel der Preisliste gelernt (mit
  Plausibilitätsprüfung), nicht nur für gesuchte Zutaten.
- App-Preise („mit Lidl Plus App 1,59 €“, Rossmann-Coupons, Preise nur mit App), REWE-Bonus
  und „nur online“ werden erkannt und als Hinweis gezeigt; nur-online-Angebote zählen nicht
  für Planung und Preise. Jedes Angebot hat eine Art (Lebensmittel, Getränk, Drogerie,
  Haushalt, Non-Food).
- **Preisliste:** in jeder Zelle steht zusätzlich das aktuelle Angebot dieses Ladens (nur
  Anzeige, es wird nie als Normalpreis gespeichert); jeder gespeicherte Laden ist eine
  Spalte – auch Drogerien ohne Preise.
- Ein Angebot aus der Gesamtübersicht kann direkt auf die Einkaufsliste (mit Laden, Preis und
  Packung des Angebots).
- Die Live-Suche fragt marktguru nur noch nach deinen Ketten.
- Für die Angebotsseite: neuer Websocket `essensplaner/store_offers` (Filter nach Laden,
  aktuell/kommend, Lebensmittel/Drogerie/Haushalt, Suche, „nur meine Zutaten“, Sortierung,
  Seiten). Der Katalog liegt in einer eigenen Datei (`.storage/essensplaner.catalog.<id>`)
  und wird mit der Integration gelöscht; in den Diagnose-Daten stehen nur Anzahlen.
- **marktguru nur auf eigenes Risiko:** die AGB von marktguru (Stand Februar 2026) untersagen
  das automatische Auslesen und erlauben nur die private Nutzung. Das steht jetzt deutlich
  am Schalter in den Einstellungen, in der Preisquellen-Karte und im README; marktguru ist
  nur noch eine Ergänzung zu den direkten Quellen der Ketten. Neue Installationen: aus. Wer
  marktguru schon nutzt, behält seine Einstellung.

### Kassenzettel
- **Kassenzettel speichern und die echten Preise übernehmen** (statt geschätzter Preise):
  eingefügten Text liest der Essensplaner lokal (REWE, EDEKA, Lidl, ALDI, Netto, Norma,
  Penny, Kaufland, Rossmann, dm – Mengen-, Gewichts-, Pfand-, Rabatt- und Stornozeilen),
  Fotos und PDFs optional eine **KI-Aufgabe** (AI Task) – neue Option „KI-Aufgabe für
  Kassenzettel-Fotos“, standardmäßig keine. Der KI wird nur das Bild geschickt.
- Laden und Filiale kommen aus dem Kopf des Kassenzettels (Kette, Postleitzahl, Straße),
  Abkürzungen wie „H-MILCH 1,5%“, „HACKFL.GEM.“, „BIO EIER 10ER“, „EIER BOD.10ER M“ oder
  „PASS.TOMATEN“ werden den Artikeln zugeordnet, die Packung aus der Zeile oder dem
  Ladenpreis. Unbekanntes ordnest du zu oder ignorierst es; die Zuordnung wird für die
  nächsten Kassenzettel gemerkt. Auch Text aus der Text-Erkennung am Handy, die Name und Preis
  trennt (abwechselnd oder als zwei Spalten), wird gelesen.
- Nach dem Prüfen werden die Preise **eigene Preise des Ladens** (Quelle „Kassenzettel“
  mit Datum und Verlauf, in der Preisliste „🧾 Kassenzettel 07.11.“). Ein neuerer
  Kassenzettel ersetzt einen älteren Preis, ein später eingetippter Preis bleibt. Ein
  Angebotspreis des Ladens an diesem Tag (gleiche Zutat, auf den Cent derselbe Preis und –
  wenn beide sie nennen – dieselbe Marke) wird nicht zum Normalpreis (nur Verlauf); mit
  `regular` („trotzdem als Normalpreis“) doch. „Mit Preisen löschen“ stellt den Preis davor
  wieder her (eingetippt oder älterer Kassenzettel), ebenso erneutes Speichern, wenn eine
  Zeile inzwischen als Angebot bekannt ist. Eindeutig abgekürzte Wörter („WEIZENM.“,
  „MARGAR.“, „CHAMPIGN.“, „SONNENBL.OEL“) werden zugeordnet, kurze Abkürzungen nur
  vorgeschlagen – ebenso Wörter, die der Essensplaner nur als Nebennamen eines Richtwerts
  kennt („BUTTERSCHM.“ ist Butterschmalz, keine Butter; „RAEUCHERL.“ kein Lachsfilet).
- Neue Aktionen `receipt_parse_text`, `receipt_scan`, `receipt_save`, `get_receipts` und
  `delete_receipt`; für das Panel die Websockets `essensplaner/receipts`, `receipt_parse`,
  `receipt_save`, `receipt_delete` und der Foto-Upload `/api/essensplaner/receipt_upload`
  (alles nur für Administratoren, höchstens 10 MB, JPG/PNG/WebP/PDF). Bis zu 200
  Kassenzettel in `.storage/essensplaner.receipts.<id>`, Fotos in
  `.storage/essensplaner_receipts/` – nicht im Medienordner, den jeder Benutzer durchsuchen
  kann; die KI-Aufgabe bekommt sie über eine eigene Medienquelle, die nichts auflistet.
  Beides wird mit der Integration gelöscht (andere Dateien nicht).

### Panel
- **Angebote:** Umschalter „🍽️ Für meine Rezepte“ (wie bisher) und „🏪 Alle Angebote meiner
  Läden“: Läden als Chips (mehrere wählbar, wird gemerkt), Aktuell / Ab nächster Woche / Alle,
  Lebensmittel / Drogerie & Haushalt / Alles, Suche, Sortierung (Ersparnis, Preis, Grundpreis,
  Name, Laden), Karten mit Bild, Marke, Packung, Streich- bzw. Normalpreis, App-Preis,
  PAYBACK, „nur online“, Grundpreis und Gültigkeit („ab Mo 09.11.“, „bis Sa“), „➕ Auf die
  Einkaufsliste“ (in diesen Laden) und „📌 Merken“, 60 Angebote je Seite. Läden mit nur
  Prospektbildern (z. B. NORMA) zeigen vier Seiten, „Prospekt öffnen ↗“ und „Angebot aus
  Prospekt eintragen“. Je Laden steht die Quelle (EDEKA direkt, ALDI SÜD direkt, marktguru
  inoffiziell); ist keine eingeschaltet, sagt die Seite, welche.
- **Läden & Preise:** „EDEKA-Markt suchen“ und „ALDI-Filiale verknüpfen“ an der Filiale,
  Drogerien mit 🧴-Kennzeichen, Preisquellen REWE, ALDI SÜD, EDEKA und marktguru (mit dem
  AGB-Hinweis) samt „Preise/Angebote aktualisieren“. Die Preisliste zeigt das aktuelle
  Angebot unter dem Preis („🏷️ 1,19 € bis Sa“, ohne Normalpreis „kein Normalpreis bekannt“)
  und lässt sich auf Lebensmittel bzw. Drogerie & Haushalt einschränken.
- **Kassenzettel:** neuer Bereich in „Läden & Preise“ und Knopf „🧾 Kassenzettel“ in der
  Einkaufsliste: Foto aufnehmen bzw. Foto/PDF wählen (große Fotos werden vor dem Hochladen
  verkleinert), „🤖 Mit KI auslesen“ oder Text einfügen, Prüfen mit Artikel-Auswahl,
  „ignorieren“, Packung, Preis, Laden, Datum und Summenprüfung, dann „Preise übernehmen“;
  Liste der gespeicherten Kassenzettel mit Bild, Ansicht und Löschen (mit oder ohne Preise).
- `essensplaner/store_offers` kennt die Art `nonfood` (Drogerie und Haushalt zusammen).

### Korrekturen
- Alle Abfragen senden die ehrliche Kennung `HA-Essensplaner/1.4` (marktguru und der
  Rezept-Import gaben sich bisher als Browser aus).
- marktguru-Angebote beginnen und enden am richtigen Tag (die Zeitstempel sind UTC: ein
  Angebot „ab Montag“ begann bisher schon am Sonntag); der Platzhalter „thisisnobrand123“
  erscheint nicht mehr als Marke. Angebotsbilder kommen von `cdn.marktguru.de`.
- Mehrfachpackungen in Litern („12 x 1 Liter“) werden als 12 l erkannt.
- Öffnest du das Panel nach dem Update, bevor Home Assistant neu gestartet ist, zeigt es
  „bitte neu starten“, statt die neuen Bereiche immer wieder abzufragen.
- Alle Textfelder der Aktionen haben ein Beispiel in den Entwicklerwerkzeugen.
- Verknüpft der Essensplaner die ALDI-SÜD-Filiale selbst, startet das keinen zweiten
  vollständigen Angebotsabruf (marktguru wird nicht doppelt gefragt).
- Markennamen als Artikel („Persil“, „Zewa“, „Somat“, „Tempo“, „Elmex“, „Nivea“ …) kommen in
  die Abteilungen Haushalt bzw. Drogerie – und damit bei „Hauptladen + Ausnahmen“ in die
  Drogerie („Froschschenkel“ bleibt ein Lebensmittel).

### Jarvis
- „Wo ist Butter am günstigsten?“ nennt nur echte Preise der Läden (eigene, Kassenzettel,
  gelernte, Angebote) – nie einen Richtwert als Ladenpreis oder als günstigsten. Kennt er
  nur einen Preis: „Ich kenne nur den Preis bei REWE: 2,29 €“, keinen: „Für Butter kenne ich
  noch keinen Ladenpreis (Richtwert 1,99 € für 250 g)“. `compare_prices` sortiert die Läden
  ohne eigenen Preis ans Ende, `cheapest` gilt nur unter echten Preisen, neu sind `estimate`
  und `tied`. Ein Angebot des Ladens zählt auch, wenn es teurer als der Richtwert ist (im
  Sprachvergleich und in der Laden-Auswahl ⇄). Kosten mehrere Läden gleich wenig, nennt er nur
  diese („Butter gibt es bei REWE und bei Lidl für 1,99 €. Bei Netto 2,49 €.“) – „überall“
  nur, wenn wirklich jeder Laden diesen Preis hat.
- Produktfragen zu Angeboten („Wo ist Kaffee im Angebot?“) suchen das Produkt selbst – keine
  Kaffeemaschine, kein Granatapfel für „Äpfel“, keine Butter-Spekulatius für „Butter“. Die
  Suche im Panel findet weiter jeden Text.
- „Was hat Norma im Angebot?“ sagt, wenn es für den Laden nur den Prospekt als Bilder gibt,
  wo er im Panel steht; bei EDEKA zusätzlich, dass die Einstellung „EDEKA-Angebote“ die
  einzelnen Angebote bringt.
- Neues Tool `essensplaner_set_price`: „Butter kostet bei Netto 1,79 Euro“ speichert den
  Normalpreis des Ladens (bleibt, mit der üblichen Packung; „Butter 250 g“ ist Butter in
  250 g); `essensplaner_add_offer` ist ausdrücklich für befristete Angebote. Mit den deutschen
  Sätzen auch für den eingebauten Sprachagenten (Datei erneut kopieren): der Preis endet mit
  „Euro“, „€“ oder „Cent“ („1 Euro 79“ geht auch), eine bloße Zahl nur nach „Merk dir“.
  Fragen wie „Was kostet bei Lidl 1 kg Hackfleisch?“ speichern nie einen Preis – mit „lokale
  Verarbeitung bevorzugen“ beantwortet sie der Gesprächsagent.

## 1.3.2

Die Preisquellen funktionieren wieder – deine Daten bleiben erhalten, es gibt keine neuen Optionen.

### REWE-Onlinepreise (experimentell)
- REWE hat seinen Onlineshop umgebaut: Preise kommen jetzt von `www.rewe.de/shop` und nur, wenn
  neben der Markt-ID der **Abholservice** mitgeschickt wird – ohne ihn lieferte REWE keine
  Treffer. Getestet mit echten Märkten (z. B. Butter, Milch, Eier, Hackfleisch, Spaghetti).
- **„Markt suchen“** nutzt die neue REWE-Marktsuche (die alte Adresse gibt es nicht mehr), zur
  Not die Liste der Abholmärkte.
- Eine **Pause aus 1.3.0/1.3.1** („Unerwartete Antwort … nächster Versuch ab …“) zählt nicht mehr:
  die Preise werden etwa 2½ Minuten nach dem Neustart abgerufen (danach wie bisher höchstens
  einmal pro Woche) – oder sofort mit „🔄 Preise aktualisieren“.
- Liefert ein Markt gar keine Artikel (falsche Markt-ID), heißt es jetzt klar „Der REWE-Markt …
  liefert keine Artikel – bitte … Markt suchen“, und es wird nur einen Tag pausiert.

### Filialsuche (OpenStreetMap)
- Die Suche ist **deutlich schlanker** (eine einfache Abfrage je Gebiet, die Ketten werden in
  Home Assistant erkannt) und wird vom öffentlichen Server auch zu Stoßzeiten angenommen.
- Ist der Server ausgelastet („at capacity“, 429/502/503/504, Verbindungsabbruch), wird nach
  5 und 15 Sekunden erneut gefragt, zuletzt ein Ersatzserver; jede Anfrage darf bis zu
  90 Sekunden dauern (vorher 40) – die Suche kann daher 1–3 Minuten brauchen.

## 1.3.1

Fehlerbehebungen zu 1.3.0 – deine Daten bleiben erhalten, es gibt keine neuen Optionen.

### Einkauf nach Laden
- Offene Artikel werden **automatisch neu verteilt**, wenn sich Filialen, Hauptladen, Preise,
  Angebote oder die Laden-Optionen ändern (auch nach einem Neustart und wenn ein Angebot über
  Nacht endet); „🔄 Läden neu zuordnen“ macht das weiterhin von Hand. Pausierte Filialen verlieren
  die Ladenwahl, bis sie wieder aktiv sind.
- Ein Artikel **ohne Preis im Hauptladen** (z. B. Kaffee) wandert, wenn ein anderer Laden genau
  dieses Produkt im Angebot hat – auch als Markenangebot („Jacobs Krönung“, Röstkaffee), nicht für
  „Eiskaffee“ oder „Milchkaffee“. Bei mehreren Angeboten zählt der Preis pro kg, Liter bzw. Stück,
  nicht die kleinste Packung. Ein „Eiskaffee“-Angebot im Hauptladen ist kein Preis für Kaffee und
  hält ihn dort auch nicht fest.
- **Angetippte Angebote**: Ein Angebot des Hauptladens ist keine Ladenwahl (der Artikel bleibt
  automatisch); ein Angebot eines anderen Ladens hält den Artikel dort, bis das Angebot endet.
  Gilt ein Angebot nur bei einer weiteren Filiale einer Kette (z. B. „Lidl Arbeit“ mit anderer
  Postleitzahl), landet der Artikel dort – und der Angebotspreis gilt nur in dieser Filiale.
- **„Extra-Laden lohnt sich ab“** schickt Angebote nicht mehr in den Hauptladen zurück, wenn du in
  dem Laden ohnehin einkaufst (ein Artikel dort von Hand gewählt oder „immer hier“) – sofort, wenn
  du einen Laden wählst, einen Artikel hinzufügst oder wieder „Automatisch“ einstellst.
- **„Immer in diesem Laden kaufen“** merkt sich auch eine weitere Filiale einer Kette (z. B. „Lidl
  Arbeit“ neben „Lidl Zuhause“); bisher landete das Produkt beim nächsten Mal in der ersten
  Filiale der Kette.
- Eine **eigene Notiz an einem erzeugten Artikel** (z. B. in der To-do-App von Home Assistant
  eingetragen) bleibt erhalten, wenn die Liste automatisch neu verteilt wird.
- Ein Angebot, das **erst ab heute gilt** (Prospekt der nächsten Woche, „Gültig ab“), verteilt die
  Liste kurz nach Mitternacht neu.
- Mit der Aufteilung **„Aus“** gilt ein gewählter Preis bzw. eine gewählte Packung (z. B. 500 g
  aus der Artikelsuche) wieder.
- Einträge aus 1.2 wie „Butter (2 EL + 25 g)“ behalten einen Preis in den Läden.

### Artikelsuche
- Ein Treffer des Hauptladens setzt keine feste Ladenwahl mehr; Preis und Packung werden nur für
  ladenspezifische Treffer übernommen (Angebot, Live-Treffer, eigener oder gelernter Preis).
  Live-Prospektangebote zählen als Angebot.
- Lokale und Live-Treffer stehen in einer Rangliste: Angebote des gesuchten Artikels zuerst,
  andere Produkte (Butterkekse, Erdnussbutter, Kokosmilch, Dosentomaten) danach.
- Enter fügt den getippten Text hinzu, auch wenn vorher ein Treffer markiert war.

### Jarvis
- Die Satzdatei kennt die Formulierungen der eingebauten Einkaufsliste („setzt“, „meine Liste“,
  „hinzufügen“) und eigene Filial-Bezeichnungen („Lidl Arbeit“, „Hauptladen“), auch bei
  Angebotsfragen: „Welche Angebote gibt es bei Lidl?“, „Was ist im Hauptladen im Angebot?“, „Wo ist
  Butter bei Lidl Arbeit im Angebot?“.
- Ein Angebot für den **„Hauptladen“** oder eine eigene Filial-Bezeichnung („Im Hauptladen gibt es
  Butter für 1,49 Euro“) gilt für genau diese Filiale; ein Preis für „Hauptladen“ wird der
  Ladenpreis des Hauptladens (bisher ein allgemeiner Preis für alle Läden). „Was kaufe ich immer
  bei Lidl Arbeit?“ nennt die Produkte dieser Filiale.
- „Kauf Hackfleisch bei Lidl“ findet „Rinderhackfleisch“, „Tomaten“ die „Cherrytomaten“, wenn es
  das einzige dieser Art auf der Liste ist – „Milch“ aber nicht „Buttermilch“ oder „Kokosmilch“,
  „Zucker“ nicht „Puderzucker“.
- „Kaffee kaufe ich immer bei Lidl“ klappt auch, wenn Kaffee gerade nicht auf der Liste steht.
  „Was kaufe ich immer bei Lidl?“ zählt alle gemerkten Produkte auf (Kokosmilch neben Milch) und
  merkt sich nichts für „was“.
- Mengen in Worten („zwei Liter Milch“, „einen Liter Milch“, „ein Pfund Hackfleisch“) werden als
  Zahl übernommen.
- „Erstelle die Einkaufsliste“ sagt, wie viele Artikel in welchen Laden kommen und was die
  Angebote sparen.
- „Bei Lidl gibt es Hähnchenbrust für 4,99 Euro“ ohne „bis …“: Das Angebot gilt bis zum
  kommenden Samstag (Ende der Prospektwoche), und Jarvis sagt das („gültig bis Samstag“). Bisher
  galt es für immer und schickte den Artikel dauerhaft in diesen Laden.
- Preisvergleiche ohne Menge rechnen pro kg; gesprochene Fehler ohne Sonderzeichen; ein klarer
  Hinweis, wenn die Aufteilung nach Laden aus ist.

### Preise & Angebote
- **Frische und Dosentomaten** werden auch bei Angeboten und Ladenpreisen getrennt (ebenso
  Kokos-, Butter- und Hafermilch von Milch); unter dem alten Schlüssel gespeicherte Preise werden
  beim Update umgezogen. Ein einfaches „Aldi“ folgt deiner Aldi-Filiale.
- **Eier-Angebote** werden erkannt („Frische Eier 10 Stück“, auch mit Gewichtsklasse „Größe M
  (53-63 g), 10 Stück“, „Gewichtsklasse M (53 g bis unter 63 g)“ oder „Größe L (ab 63 g)“) –
  Schoko-Eier, Eierlikör, Überraschungseier oder Eier-Nudeln nicht.
- **Gelernte Normalpreise**: Prospekt- und REWE-Preise nach Gewicht werden auch für Produkte mit
  Richtwert je Stück gelernt, wenn es das Produkt selbst ist (Baguette, Weißkohl, Hefe …) – nicht
  „Pesto Basilikum“ für einen Bund Basilikum, „Gurken-Dill“ für Dill oder „Kartoffelsalat“ für
  Salat. Nicht gelernt wird ein Stückpreis für ein Produkt mit Richtwert nach Gewicht (z. B.
  Butter), ein 100-g-Beutel für Eier oder für Produkte ohne Richtwert ein anderes Produkt
  („Eiskaffee“ für Kaffee).
- Angebote ohne Packungsgröße (per Sprache) oder mit „10 Stück“ zählen für Preise und Läden; ein
  Preis ohne Packung gilt für die übliche Packung des Ladens.
- marktguru sucht auch bis zu 10 Artikel, die du selbst auf die Liste gesetzt hast. Eine **neue
  Filiale** mit neuer Postleitzahl (oder Kette) wird etwa eine Minute nach dem Speichern
  abgefragt, nicht erst am nächsten Morgen – auch wenn gerade eine Abfrage läuft.
- Ohne Enddatum gespeicherte Angebote (aus 1.2 / 1.3.0) enden mit der laufenden Prospektwoche.
- Einen Ladenpreis setzen behält den allgemeinen eigenen Preis; eine Ladenzelle zurücksetzen
  löscht ihn nicht mehr.
- Filialsuche (OpenStreetMap), REWE-Preise und Rezeptimport lesen Antworten vollständig (Suche
  und Preise brachen teils ab); nur eine Angebotsaktualisierung zur Zeit; „Preise aktualisieren“
  für REWE frühestens 6 Stunden nach dem letzten Abruf; nach einem Neuladen der Integration
  überschreiben späte Ergebnisse nichts mehr.

### Panel
- Die Kopfzeile über „Artikel hinzufügen“ bleibt stehen (kein Durchtippen beim Scrollen).
- Angebote-Tab **„🛒 Merken“**: Mit Läden kommt das Angebot mit Preis und Packung in seinen Laden.
- Preisliste je Laden: **„＋ „…“ als Artikel anlegen“** für Artikel ohne Richtwert (z. B. Kaffee).
- Ladenwahl ⇄: Eine weitere Filiale derselben Kette zeigt die Preise der Kette (Angebote nur, wo
  sie gelten).
- **„⭐ Immer hier gekauft“** unter „Meine Läden“: die gemerkten Läden je Produkt, nach Kette
  sortiert – auch für Produkte, die gerade nicht auf der Liste stehen –, mit ✕ zum Vergessen.
- Filialsuche: Filter je Kette mit Anzahl der Treffer.
- Preistexte folgen der Reihenfolge der Preisliste: Im Laden geht ein gelernter Ladenpreis dem
  eigenen allgemeinen Preis vor.
- REWE-Markt-ID: Speichern ohne Änderung löscht die ID nicht mehr; Entfernen fragt nach.
- Auf- und zugeklappte Abschnitte im Tab „Läden & Preise“ merken sich nur echte Klicks.

### Doku
- README und Upgrade-Hinweise: Die Satzdatei übernimmt die Sätze der eingebauten Einkaufsliste;
  die Live-Artikelsuche sendet, was du tippst, an marktguru; Ladenzellen ohne Hauptladen.
- Diagnose-Daten schwärzen auch Postleitzahlen, Orte, Namen und Zonen-Namen.
- Release für diese Version: **v1.3.1**.

### Upgrade-Hinweise
- Nach dem Update Home Assistant neu starten und den Browser einmal neu laden (Strg+F5 bzw.
  App-Cache leeren). Für den eingebauten Sprachagenten ohne LLM die Datei
  `custom_sentences/de/essensplaner.yaml` erneut nach `/config/custom_sentences/de/` kopieren.
- **Achtung, Satzdatei:** Die neue Datei übernimmt die Sätze der eingebauten Einkaufsliste von
  Home Assistant („Setz Milch auf die Einkaufsliste“, „Füge Milch zu meiner Einkaufsliste
  hinzu“ …). Sie landen dann auf der Essensplaner-Liste, nicht mehr auf der eingebauten
  Einkaufsliste bzw. einer damit synchronisierten Liste. Wer das nicht möchte, löscht in der
  kopierten Datei den Block `essensplaner_add_shopping_item`.

## 1.3.0

### Neu
- **Filialen – deine Läden**: Filialen von Aldi Süd/Nord, Lidl, REWE, EDEKA, Penny, Netto, Kaufland,
  Norma, Globus und Marktkauf im neuen Panel-Tab **„🏪 Läden & Preise“** speichern – per
  **OpenStreetMap-Suche** rund um deine Zonen (Standard: Zuhause und Zonen mit „Arbeit“/„Work“ im
  Namen, z. B. `zone.home`, `zone.arbeit`, `zone.arbeit_2`), **auf dem Arbeitsweg** (Luftlinie
  Zuhause → Zone) oder **von Hand**. Die erste Filiale wird automatisch dein **Hauptladen**;
  Reihenfolge, Bezeichnung („Lidl Arbeit“) und Hauptladen lassen sich ändern.
- **Angebote je Filiale**: marktguru sucht für die Postleitzahlen deiner Filialen (bis zu 4),
  Angebote zeigen, für welche Filiale sie gelten.
- **Hauptladen + Ausnahmen**: Die Einkaufsliste kommt komplett in den Hauptladen – nur Angebote
  (ab 0,30 € Ersparnis) und Artikel, die woanders mit echtem Ladenpreis **mindestens 1,00 € oder
  20 % günstiger** sind, wandern in deine anderen Läden. Schwellen, „Extra-Laden lohnt sich ab“ und
  der Modus (Aus · Alles im Hauptladen · Hauptladen + Ausnahmen) sind einstellbar.
- **Einkaufsliste nach Laden**: Umschalter „Nach Laden | Nach Abteilung“, je Laden offene
  Artikel, Zwischensumme und Ersparnis; der Teilen-Text ist nach Laden gruppiert. In der To-do-
  Liste steht der Laden in der Beschreibung („🏪 Aldi Süd · …“).
- **Ladenwahl je Artikel** (⇄): Preise aller Läden ansehen, Laden von Hand wählen, „Automatisch“
  oder **„immer hier kaufen“**; die Wahl bleibt beim Neuerstellen der Liste erhalten.
  „🔄 Läden neu zuordnen“ verteilt alle offenen Artikel neu.
- **Preisliste je Laden**: Richtwert und die Preise von Aldi, Lidl, REWE … nebeneinander, der
  günstigste ist markiert, jede Zelle lässt sich bearbeiten. Reihenfolge je Laden: eigener
  Ladenpreis → gelernter Ladenpreis → eigener allgemeiner Preis → gelernter allgemeiner Preis →
  Richtwert.
- **Gelernte Normalpreise aus Prospekten**: Aus den Angeboten („statt 2,49 €“) lernt der
  Essensplaner den Normalpreis **je Laden**, mit **Verlauf** (bis zu 12 Einträge) und
  Plausibilitätsprüfung; gelernte Preise gelten 180 Tage.
- **REWE-Onlinepreise (experimentell, standardmäßig aus)**: Normalpreise aus dem REWE-Onlineshop
  für deine REWE-Filiale (Markt-ID über „Markt suchen“), wöchentlich. Lehnt REWE automatische
  Abfragen ab, wird 7 Tage pausiert – gelernte Preise bleiben.
- **Artikelsuche im Feld „Artikel hinzufügen“**: Beim Tippen erscheinen passende Artikel deines
  Hauptladens mit Preis, Packung und 🏷️ Angebot (aus Preisliste, Richtwerten, Angeboten und
  zuletzt gekauften Artikeln, optional live) – antippen fügt den Artikel mit Preis und Laden
  hinzu, Enter wie bisher.
- **Neue Jarvis-Befehle** (auch als LLM-Tools):
  - „Was muss ich bei Aldi kaufen?“ · „Was kaufe ich bei Lidl?“ · „Was steht für REWE auf der
    Einkaufsliste?“ → „Bei Aldi Süd kaufst du 3 Artikel für ungefähr 7,47 €: …“
  - „Wo ist Butter am günstigsten?“ · „Vergleiche die Preise für Hackfleisch.“ → „Am günstigsten
    gibt es Butter bei Lidl: 1,59 € (250 g).“ (`essensplaner_compare_prices`)
  - „Kauf die Butter bei REWE.“ · „Milch kaufe ich immer bei Lidl.“
    (`essensplaner_set_shopping_store`)
  - „Setz Butter auf die Einkaufsliste.“ · „Füge Kaffee zur Einkaufsliste hinzu.“ → mit Preis und
    Laden (`essensplaner_add_shopping_item`)
- **Neue Sensoren**: `sensor.essensplaner_shopping_stores` (Läden mit offenen Artikeln, je Laden
  Artikel, Zwischensumme und Ersparnis) und `sensor.essensplaner_shopping_total` (geschätzte
  Summe der Einkaufsliste in €).
- **Neue Aktionen**: `find_branches`, `save_branch`, `remove_branch`, `get_branches`,
  `set_shopping_store`, `assign_shopping_stores`, `compare_prices`, `get_store_prices`,
  `refresh_prices`, `find_rewe_markets`, `add_shopping_item`. Erweitert: `set_price` (Preis je
  Laden), `get_shopping_list` (Laden), `generate_shopping_list` (Antwort mit Läden),
  `refresh_offers`/`search_offers` (Postleitzahlen der Filialen).
- **Optionen, neuer Schritt „Läden & Einkauf“**: Modus und Schwellen der Aufteilung, Zonen,
  Umkreis und Arbeitsweg für die Filialsuche, REWE-Onlinepreise an/aus.

### Verbessert
- Von Hand hinzugefügte Artikel bekommen einen Preis (Hauptladen bzw. gewählter Laden); wird der
  Text eines Eintrags geändert, werden Menge und Preis neu berechnet.
- Packungsgrößen von Angeboten werden aus dem Grundpreis abgeleitet (statt pauschal 1 kg).
- Diagnose-Daten schwärzen Koordinaten, Straßen, Bezeichnungen, Entfernungen, Filial- und
  Markt-IDs.
- Schneller bei vielen Angeboten und Rezepten.
- Panel auf Handy und Tablet: alle Knöpfe und Felder sind mindestens 40 px hoch; farbige Hinweise
  (Angebot, gespart, Fehler) sind im hellen und dunklen Design besser lesbar.
- Nach einem Update ohne Neustart zeigt das Panel „bitte Home Assistant neu starten“ statt eines
  unverständlichen Fehlers.

### Behoben
- Selbst eingetragene Angebote konnten dieselbe ID bekommen (Löschen entfernte dann zwei).
- Die Option „Einkaufsliste kopieren nach“ lässt sich wieder leeren.
- **Frische und gehackte Tomaten** werden nicht mehr verwechselt: Frische Tomaten wurden mit dem
  Preis gehackter Tomaten (Dose) gerechnet, beide landeten als ein Eintrag auf der Einkaufsliste
  und ein Prospektpreis für frische Tomaten galt auch für Dosentomaten.

### Datenschutz
- Alles bleibt lokal, solange du keine Online-Funktion nutzt.
- **OpenStreetMap** (`overpass-api.de`): nur wenn du die Filialsuche startest; gesendet werden die
  auf ca. 100 m gerundeten Koordinaten deiner Zonen. Ergebnisse werden 30 Tage gespeichert,
  höchstens eine Suche alle 2 Minuten. Daten © OpenStreetMap-Mitwirkende (ODbL).
- **marktguru.de** (wie bisher, nur wenn eingeschaltet): Postleitzahlen deiner Filialen bzw. aus
  den Optionen und Suchbegriffe.
- **REWE** (nur wenn eingeschaltet): Markt-ID und Suchbegriffe an `shop.rewe.de`; „Markt suchen“
  sendet die Postleitzahl an `www.rewe.de`.

### Upgrade-Hinweise
- Die Daten werden beim ersten Start **automatisch übernommen**: eigene Preise mit Laden landen
  zusätzlich in der Preisliste dieses Ladens, Angebote bekommen ihren Laden. Filialen werden
  nicht automatisch angelegt – bis du welche speicherst, gelten wie bisher Postleitzahl und
  Supermärkte aus den Optionen, und die Einkaufsliste bleibt eine Liste wie in 1.2.
- Nach dem Update Home Assistant neu starten und den Browser einmal neu laden (Strg+F5 bzw.
  App-Cache leeren). Für den eingebauten Sprachagenten ohne LLM die Datei
  `custom_sentences/de/essensplaner.yaml` erneut nach `/config/custom_sentences/de/` kopieren.
- **Zurück auf 1.2** geht, aber Filialen, Ladenpreise und Preisverlauf gehen dabei verloren –
  vorher ein Backup machen.

## 1.2.1
- Nach einem Update werden die **neu mitgelieferten Rezepte automatisch ergänzt**
  (von dir gelöschte Rezepte bleiben gelöscht, eigene Rezepte bleiben unverändert).
- Panel → Rezepte → „Sichern & Teilen“: Knopf **„Fehlende Rezepte hinzufügen“**.

## 1.2.0

### Neu
- **107 Rezepte** statt 15: deutsche Alltagsklassiker, vegetarisch/vegan, Suppen & Eintöpfe,
  Pasta & international, Fisch, Frühstück, Kuchen & Snacks (eigene Texte). Bestehende
  Installationen holen sich fehlende Rezepte mit „Rezeptsammlung ergänzen“
  (`essensplaner.import_starter_recipes`).
- **Preise & Kosten**: Richtpreise für über 200 Zutaten (typische Discounter-Preise), eigene
  Preise, Kosten pro Rezept, Portion, Tag und Woche; Einkaufsliste mit Preis je Artikel
  (ganze Packungen) und Gesamtsumme.
- **Wochenbudget** mit Restbudget-Anzeige, Sensoren `sensor.essensplaner_week_cost` und
  `sensor.essensplaner_budget_remaining`.
- **Supermarkt-Angebote** (Aldi Süd/Nord, Lidl, REWE, EDEKA, Penny, Netto, Kaufland, Norma …):
  aktuelle **und kommende** Angebote über die (inoffizielle) marktguru.de-Suche nach
  Postleitzahl – optional, täglich automatisch – oder selbst eingetragen. Normalpreise
  werden aus den Prospekten gelernt. Sensor `sensor.essensplaner_offers`.
- **Planung mit Budget, Angeboten und Abwechslung**: Strategien *ausgewogen*, *günstig*,
  *Angebote nutzen*, *Abwechslung*; ähnliche Gerichte (z. B. zweimal Pasta) an aufeinander
  folgenden Tagen werden vermieden.
- Panel: neuer Tab **„Angebote & Budget“** (Budget-Übersicht, Angebote je Markt, Live-
  Preissuche, Angebote eintragen, Preise bearbeiten), Kosten im Wochenplan und in jedem
  Rezept, Sortierung „Günstigste zuerst“, Dialog „Woche automatisch planen“ mit Strategie.
- Jarvis: „Was kostet der Essensplan?“, „Wie viel Budget habe ich noch?“, „Welche Angebote
  gibt es diese Woche?“, „Bei Lidl gibt es Hähnchenbrust für 4,99 €“, „Plane die Woche
  günstig“, „Lösche die Einkaufsliste“.
- Neue Aktionen: `clear_shopping_list`, `import_starter_recipes`, `refresh_offers`,
  `search_offers`, `get_offers`, `add_offer`, `remove_offer`, `set_price`, `get_costs`.

### Behoben
- **Die Einkaufsliste ließ sich nicht leeren** – jetzt per Knopf „Liste leeren“, Aktion
  `essensplaner.clear_shopping_list` oder Sprachbefehl.

### Verbessert
- Zutaten mit Akzenten („Crème fraîche“) und weitere Produkte werden der richtigen
  Supermarkt-Abteilung zugeordnet; mehrdeutige Rezeptnamen („Bolognese“) bevorzugen
  Favoriten und Klassiker.
- Dashboard-Karte zeigt Wochenkosten und Budget.

## 1.1.0

### Neu
- **Kochmodus** im Panel: Vollbild, Schritt für Schritt mit großer Schrift, Zutaten zum Abhaken,
  Timer werden aus dem Text erkannt („15 Minuten köcheln“ → ⏱ Timer mit Signalton), der Bildschirm
  bleibt an, Wischen/Pfeiltasten zum Blättern, „Fertig“ merkt sich das Gericht als gekocht.
- **Dashboard-Karte** `custom:essensplaner-card` (Heute · Nächste Mahlzeit · Woche) mit
  visuellem Editor – wird automatisch geladen, keine Ressource nötig.
- **Drag & Drop** im Wochenplan, Verschieben/Tauschen auch im Dialog (für Handy).
- **„Letzte Woche übernehmen“** und Aktion `essensplaner.copy_plan`.
- **„Was kann ich kochen?“** – Rezepte nach vorhandenen Zutaten, inkl. was noch fehlt
  (`essensplaner.find_by_ingredients`, Jarvis: „Was kann ich mit Hähnchen und Reis kochen?“).
- Neue Jarvis-/Assist-Befehle: Einkaufsliste vorlesen, Mahlzeiten verschieben/tauschen,
  Kochen mit Resten.
- **Sternebewertung**, Sortierung (zuletzt/häufig gekocht, schnellste, beste Bewertung …),
  Rezept teilen.
- **Export/Import** von Rezepten (JSON) für Backup und zum Teilen.
- **Einkaufsliste**: Fortschrittsbalken, Teilen/Kopieren als Text, Aktion `get_shopping_list`.
- **Buttons** „Einkaufsliste erstellen“ und „Woche automatisch planen“ für Dashboards.
- **Blueprints**: Essens-Erinnerung (Push/Sprachausgabe) und Wochen-Routine.
- Option **„Nie vorschlagen“** (z. B. „Fisch, Pilze“) für Vorschläge und automatische Planung.
- Option **„Geplantes automatisch als gekocht zählen“** – bessere Vorschläge ohne Klicken.
- Diagnose-Daten für die Fehlersuche.

### Verbessert
- Neue Heute-Karte im Panel mit Begrüßung, nächster Mahlzeit und Vorschau auf die nächsten Tage.
- Mahlzeiten farblich unterschieden, Rezeptbilder im Wochenplan, Feinschliff für Handy & Dark Mode.
- Gesprochene Gerichte mit Artikel („die Lasagne“) werden erkannt.
- „Als gekocht markieren“ zählt dasselbe Essen nicht doppelt.

## 1.0.0
- Erste Version: Rezepte, Wochenplan, Einkaufsliste, Intents für Jarvis/Assist, Panel.
