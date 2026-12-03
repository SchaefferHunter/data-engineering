# Betriebskonzept: Datenpipeline und Day-Ahead-Datenkorpus (Standort Fox)

> Untersucht und bereitgestellt werden ausschließlich die Datenpipeline, der
> Datenkorpus und die Wetter-Ersatzprognosen. Es wurde **kein**
> Lastprognosemodell trainiert und **keine** Lastprognosegüte evaluiert.

## 1. Zwei getrennte Betriebsarten

| | Historischer Trainingskorpus (Batch) | Bereitstellung aktueller Eingabedaten (operativ) |
|---|---|---|
| Einstieg | `python main.py …` | `src/operational/weather_provider.py` (Demo: `python -m src.operational.demo`) |
| Datenquellen | ausschließlich archivierte Rohdaten (BDG2, ERA5-Archive) | Open-Meteo Forecast-API, Archive-API (ERA5, IFS), lokale ERA5-Referenzbasis |
| API-Aufrufe | keine | ja (mit Fehlerbehandlung und Fallback) |
| Ergebnis | `corpus/energy.duckdb`, `training_corpus.parquet` (Referenz), `day_ahead_corpus.parquet` | 24 Stunden Wetterwerte für den Folgetag mit Provenienz |
| Reproduzierbarkeit | byte-identisch bei gleichen Eingaben und Versionen | nicht reproduzierbar (Live-Daten); Antworten werden archiviert |

## 2. Datenfluss der Batch-ETL-Pipeline

```
Extract (separat, archiviert, SHA-256)
  data/electricity.csv, metadata.csv            BDG2-Verbrauch und Gebäude
  data/raw/open_meteo/Fox/                      ERA5 2016–2017 (Korpuswetter)
  data/raw/open_meteo_history/Fox/<Jahr>/       ERA5 1986–2015 (Referenzbasis)
  data/raw/open_meteo_ecmwf_ifs/Fox/            IFS 2017 (nur Modellvergleich)
        │
Transform + Validierung (main.py, Fail-Fast)
  Gebäudeauswahl, UTC-Harmonisierung, Wide→Long, Prüfregeln Q/H/P
  Ersatzprognosen Klimatologie + Analog (Stichtag gegen Leckage)
        │
Load (eine Stagingdatei, atomarer Ersatz)
  site, building, energy, weather, weather_history,
  weather_forecast, weather_forecast_analogs
        │
Export (temporär → Prüfung → SHA-256 → atomarer Ersatz → Manifest)
  training_corpus.parquet   (Referenzversion, unverändert seit Iteration 1)
  day_ahead_corpus.parquet  (finaler Korpus, Prüfregeln D1–D8)
        │
Qualitätsbericht + Laufprotokoll (output/)
```

## 3. Datenquellen und zeitliche Verfügbarkeit

Geprüft mit echten Abrufen am 03.12.2026, ca. 09:15 UTC:

| Quelle | Inhalt | Verfügbarkeit | Rolle |
|---|---|---|---|
| ERA5 (Reanalyse) | Rekonstruktion des tatsächlichen Wetters | ab 1940; **ca. 5,4 Tage Verzug** (letzte gültige Stunde 27.11.2026 23:00) | Referenzbasis, primäre Trainingsfeatures (Perfect Prog), Evaluationswahrheit |
| ECMWF IFS (`ecmwf_ifs`, 9 km) | aus Modellläufen (0/6/12/18 UTC) zusammengesetzt | ab **01.01.2017**; ohne Verzug, enthält sogar Stunden nach „jetzt“ (Kurzfristvorhersage) | Ersatzquelle für das 48-h-Analog-Suchfenster |
| Open-Meteo Forecast-API (`best_match`) | externe Wettervorhersage | bis 16 Tage voraus | Priorität 1 im Betrieb |

Ein heutiger Archivabruf belegt nur die **rückblickende** Verfügbarkeit;
ob IFS-Werte zu einem historischen Prognosezeitpunkt schon vorlagen, ist
damit nicht bewiesen. Deshalb werden im Suchfenster nur Stunden **vor** dem
Prognosezeitpunkt verwendet.

## 4. Perfect Prog und seine Einschränkung

Für das spätere Training sind die ERA5-Werte des Zieltags (`era5_*`) die
primären Wetterfeatures; im Betrieb werden sie durch externe Vorhersagen
ersetzt. Analog- und Klimatologieprognosen sind reine Ersatzverfahren.

**Einschränkung:** Im historischen Training ist das Wetter des Zieltags
rückblickend bekannt; operativ stehen nur fehlerbehaftete Vorhersagen zur
Verfügung. Eine Lastprognose-Evaluation mit ERA5 als Eingabe wäre daher
**keine realitätsgetreue** Evaluation der operativen Prognosegüte.

## 5. Fallback-Hierarchie (operativ)

| Priorität | Verfahren | Bedingung | Kennzeichnung |
|---|---|---|---|
| 1 | Externe Vorhersage | alle 24 Zielstunden, 3 Variablen gültig | `method=external_forecast`, Modell `best_match` |
| 2 | Analogverfahren | 48 Stunden `[issue−48 h, issue)` vollständig aus **einem** Modell: erst ERA5, sonst IFS | `method=analog`, `observation_model=era5/ecmwf_ifs` |
| 3 | Klimatologie | lokale Referenzbasis gültig | `method=climatology` |
| – | Abbruch | auch Klimatologie nicht möglich | `WeatherProvisionError` |

Geprüft werden vor der Auswahl: HTTP-Fehler, Zeitüberschreitung, ungültiges
JSON, fehlende Stunden, Wertebereiche. Jeder Fallback-Grund wird in der
Rückgabe und im Protokoll festgehalten; Antworten werden mit SHA-256
archiviert. Die Persistenz ist **kein** Teil dieser Hierarchie.

**Verfügbarkeit zum Prognosezeitpunkt (regulärer operativer Modus):**
Externe Vorhersage und Suchfenster (ERA5 und IFS) gelten nur als verfügbar,
wenn sie spätestens 15 Minuten (Ausführungstoleranz) nach dem
Prognosezeitpunkt abgerufen werden. Bei späterem Abruf ist ihre frühere
Verfügbarkeit nicht nachgewiesen: Sie werden als nicht verfügbar behandelt,
nicht abgerufen, die Steuerung geht zur nächsten Stufe über, und der Grund
wird protokolliert. Ein verspäteter Aufruf endet daher bei der
Klimatologie. Nur der Demonstrationsmodus (`mode="demonstration"`, in der
Demo) nutzt verspätet abgerufene Daten und kennzeichnet sie als operativ
unzulässig; Szenario 1b der Demo zeigt den operativen Modus.

## 6. Historische Verbrauchsfeatures

| Spalte | Definition |
|---|---|
| `consumption_lag_168h` | Verbrauch derselben Stunde vor 7 Tagen |
| `consumption_lag_336h` | Verbrauch derselben Stunde vor 14 Tagen |
| `consumption_mean_4w_same_hour` | Mittel aus −168/−336/−504/−672 h, nur wenn alle vier vorhanden |
| `consumption_lag_count_4w` | Anzahl vorhandener Werte (0–4) |

Verbrauchswerte gelten konservativ für das Intervall `[t, t+1 h)` und sind
erst ab `t+1 h` bekannt. Bei Prognose am Vortag 12:00 und Horizont 12–35 h
liegt die jüngste benötigte Stunde mindestens 133 h vor dem
Prognosezeitpunkt. Ein `lag_24h` ist unzulässig. Berechnung je Gebäude über
exakte Zeitstempel; Lücken bleiben leer (keine Imputation). Fehlende Lags:
24.238 / 46.673 / 94.693 Zeilen (v. a. Anlaufphase Januar 2016).

**Vierwochenmittel bei einzelnen fehlenden Ursprungswerten:** Das Mittel
wird nur gebildet, wenn alle vier Ursprungswerte (−168/−336/−504/−672 h)
vorhanden sind. Fehlt auch nur einer, bleibt es leer; ein Mittel aus 1–3
Werten wird bewusst nicht gebildet, damit alle Werte dieselbe Bedeutung
haben. `consumption_lag_count_4w` zeigt, wie viele Werte vorhanden waren.
Außerhalb der Anlaufphase betrifft das 4.645 Zeilen (vorhandene Werte:
0 → 153, 1 → 224, 2 → 636, 3 → 3.632).

**Unmittelbar trainierbare Teilmenge:** `is_trainable` = Zielwert vorhanden
und alle drei Verbrauchsfeatures vorhanden: 2.255.304 von 2.350.896 Zeilen.
Die 95.592 nicht trainierbaren Zeilen setzen sich exklusiv zusammen aus:

| Ursache | Zeilen |
|---|---|
| Anlaufphase (erste 672 h ab 01.01.2016 lokal; 134 Gebäude × 672 h) | 90.048 |
| Messlücken in den Lag-Quellwerten (Zielwert vorhanden) | 4.003 |
| nur fehlender Zielwert (Lags vollständig) | 899 |
| Messlücken in Lag-Quellwerten **und** fehlender Zielwert | 642 |
| **Summe** | **95.592** |

Von den 1.793 fehlenden Zielwerten liegen 252 in der Anlaufphase
(252 + 899 + 642 = 1.793). Messlückenbedingte Ausschlüsse betreffen
133 der 134 Gebäude. Die Aufschlüsselung steht reproduzierbar im Manifest
(`non_trainable_breakdown`).

## 7. Feature-Sätze des finalen Korpus

| Feature-Satz | Eingangsfeatures | Zweck |
|---|---|---|
| `perfect_prog` | Gebäude + Kalender + Verbrauchs-Lags + `era5_*` | Training mit primären Wetterfeatures |
| `alternative_weather_analog` | … + `analog_*` | wetterbezogene Untersuchungen |
| `alternative_weather_climatology` | … + `climatology_*` | wetterbezogene Untersuchungen |
| `weather_independent` | Gebäude + Kalender + Verbrauchs-Lags | Lastprognose ohne Wetterdaten |

Rollen und Feature-Sätze stehen maschinenlesbar in
`corpus/day_ahead_corpus.manifest.json`. Nicht alle Spalten sind
gemeinsame Modelleingaben.

## 8. Ergebnisse der Wetter-Ersatzprognosen (Testjahr 2017)

**Tabelle A – alle 365 Zieltage 2017** (`output/forecast_evaluation/`):

| Verfahren | RMSE Temperatur | RMSE Luftfeuchte | RMSE Strahlung | Score (nRMSE) |
|---|---|---|---|---|
| Klimatologie (5 J.) | 3,33 °C | 16,7 % | 56,4 W/m² | 0,427 |
| Persistenz 24 h (nachträglich) | 3,02 °C | 12,1 % | 69,9 W/m² | 0,360 |
| Analog (30 J., k = 10), ERA5-Suchfenster | 2,62 °C | 10,2 % | 55,6 W/m² | 0,302 |

**Tabelle B – alle Verfahren auf denselben 362 Zieltagen 2017**
(8.688 identische Zielstunden; die ersten 3 Zieltage fehlen, weil ihr
Suchfenster vor dem IFS-Beginn am 01.01.2017 liegt; `output/ifs_comparison/`):

| Verfahren | RMSE Temperatur | RMSE Luftfeuchte | RMSE Strahlung | Score (nRMSE) |
|---|---|---|---|---|
| Klimatologie (5 J.) | 3,33 °C | 16,6 % | 56,0 W/m² | 0,425 |
| Persistenz 24 h (nachträglich) | 3,02 °C | 12,1 % | 69,7 W/m² | 0,359 |
| Analog, ERA5-Suchfenster | 2,62 °C | 10,2 % | 55,6 W/m² | 0,303 |
| Analog, IFS-Suchfenster | 2,68 °C | 10,6 % | 56,6 W/m² | 0,311 |

Der direkte Vergleich ERA5- vs. IFS-Suchfenster beruht ausschließlich auf
identischen Zielstunden (im Code geprüft, sonst Abbruch).

## 9. Fehlerbehandlung, Wiederanlauf, Integrität

- Fail-Fast in allen Prüfregeln; Datenbank und Exporte werden nur nach
  erfolgreicher Prüfung atomar ersetzt (der Qualitätsbericht entsteht nach
  dem Export).
- Historienabruf wiederanlauffähig (geprüfte Jahre werden übersprungen).
- SHA-256 für alle Rohdaten, Exporte und demonstrierten API-Antworten;
  Manifeste enthalten Eingabe-Prüfsummen und Git-Commit.

## 10. Aktualisierung und Einschränkungen

**Aktualisierung:** neue Rohdaten archivieren, `main.py` neu ausführen
(vollständiger Neuaufbau); Parameter der Ersatzverfahren nur auf einem
Validierungszeitraum neu wählen (`python -m src.evaluation.forecast_evaluation`).

**Einschränkungen:**

- Analog-Evaluation mit ERA5 als „Beobachtung“ ist optimistisch.
- IFS-Vergleich nur für 2017 und nur rückblickend abgerufen.
- Ersatzprognosen 2016–2017 sind rückwirkend berechnet, keine archivierten
  operationellen Vorhersagen.
- Ein Standort, keine Sommerzeit-Unterstützung, kein Signifikanztest.
- k = 10 liegt am Rand des untersuchten Gitters.
- Zeitstempelsemantik der BDG2-Werte nicht dokumentiert (konservative Annahme).
- Die Ausführungstoleranz von 15 Minuten im operativen Modus ist eine
  festgelegte Konvention, kein Nachweis der Verfügbarkeit.
