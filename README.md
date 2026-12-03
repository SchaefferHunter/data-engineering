# Datenkorpus für die Lastprognose von Gebäuden

Batch-ETL-Pipeline aus der Studienarbeit im Modul *Data Engineering* (OTH Regensburg).
Sie führt stündliche Stromverbrauchsdaten des Standorts **Fox** aus dem
Building Data Genome Project 2 (BDG2) mit Wetterdaten von Open-Meteo (ERA5)
zusammen. Das Ergebnis ist eine DuckDB-Datenbank und ein versionierter
Parquet-Trainingskorpus.

## Installation

```bash
pip install -r requirements.txt
```

Getestet mit Python 3.12 unter Windows 11.

## Eingabedaten

| Datei | Herkunft | Versioniert |
|---|---|---|
| `data/electricity.csv`, `data/metadata.csv`, `data/weather.csv` | BDG2, separat herunterladen | nein (groß) |
| `data/raw/open_meteo/Fox/*.raw.json` + `*.metadata.json` | Open-Meteo-Archivabruf mit SHA-256 | ja |
| `data/raw/open_meteo_history/Fox/<Jahr>/response.*.json` | ERA5-Wetterhistorie 1986–2015, ein Archiv je Jahr | ja (ca. 8 MB) |
| `data/raw/open_meteo_ecmwf_ifs/Fox/*.raw.json` + `*.metadata.json` | ECMWF IFS 2017 (Modellvergleich) | ja |

Ein neuer Wetterabruf erfolgt bewusst getrennt von der Pipeline über
`src/extract/open_meteo.py::extract_weather`.

## Wetterhistorie (ERA5, 1986–2015)

Zusätzlich zum Korpuswetter 2016–2017 enthält die Datenbank eine 30-jährige
stündliche Wetterhistorie für Fox in der Tabelle `weather_history`. Sie dient
als **Referenzbasis für spätere Ersatzwetterverfahren** (historische
Klimatologie, Analogverfahren), falls zum Prognosezeitpunkt keine externe
Wettervorhersage verfügbar ist. Diese Verfahren, ihre Evaluation und die
Berücksichtigung der tatsächlichen Datenverfügbarkeit zum Prognosezeitpunkt
sind **nicht** Teil dieses Entwicklungsschritts. Die Historie wird noch nicht
mit den Stromdaten verknüpft und verändert den Trainingskorpus nicht.

> **Wichtig:** ERA5 ist eine **Reanalyse**, also eine nachträgliche,
> modellgestützte Rekonstruktion des tatsächlichen Wetters. Es handelt sich
> **nicht** um historische Wettervorhersagen.

**Datenquelle:** Open-Meteo Archive-API, Modell `era5`, Zeitzone `UTC`,
Variablen `temperature_2m`, `relative_humidity_2m`, `shortwave_radiation`,
Koordinaten aus `SITE_CONFIG` (identisch zum Korpus-Wetterabruf).

**Zeitraum:** lokal 01.01.1986 00:00 bis 01.01.2016 00:00 (exklusiv), bei
festem Versatz UTC−7 also 01.01.1986 07:00 bis 01.01.2016 06:00 UTC. Das
ergibt **262.968 Stunden** in 30 Jahresarchiven. Zeitraum, Stunden- und
Jahreszahl werden aus `HISTORY_LOCAL_START`/`HISTORY_LOCAL_END` in
`src/config.py` abgeleitet und lassen sich dort ändern (ganze Kalenderjahre).
Die Historie endet unmittelbar vor dem Korpuszeitraum; eine Überschneidung
mit `weather` wird geprüft und führt zum Abbruch.

**Warum 30 Jahre?** Die Dauer orientiert sich an den 30-jährigen Zeiträumen
klimatologischer Normalwerte (WMO, 2017: *WMO Guidelines on the Calculation
of Climate Normals*, WMO-No. 1203). 1986–2015 ist **keine** offizielle
WMO-Standardnormalperiode, sondern ein daran angelehnter Referenzzeitraum,
der vollständig vor dem Korpuszeitraum liegt. Die WMO schreibt keine
Archivlänge für Analogverfahren vor; die Eignung der Archivlänge (z. B. 5,
10, 15 oder 30 Jahre aus derselben Datenbasis) wird erst in einer späteren
Iteration empirisch untersucht.

### Abruf (einmalig, getrennt von der Pipeline)

```bash
python -m src.extract.open_meteo_history --site Fox
```

- Ein API-Aufruf je lokalem Kalenderjahr. Die API liefert ganze UTC-Tage;
  die überzähligen Stunden bleiben im Archiv und werden erst beim
  Transformieren abgeschnitten.
- Ablage je Jahr: `response.raw.json` (unveränderte Antwort) und
  `response.metadata.json` (URL, Parameter, Jahr, UTC-Fenster,
  Abrufzeitpunkt, SHA-256).
- **Unterbrochener Abruf:** Jedes Jahr wird erst in einen temporären Ordner
  geschrieben und dann atomar umbenannt; halbe Jahre entstehen nicht. Ein
  erneuter Aufruf prüft vorhandene Jahre (Dateien, SHA-256, Parameter) und
  holt nur fehlende nach. Beschädigte oder inkonsistente Archive werden nie
  überschrieben: Der Abruf bricht mit einer Meldung ab; der betroffene
  Jahresordner muss dann bewusst manuell entfernt werden.
- **API-Limits:** Lange Zeiträume zählen bei Open-Meteo anteilig als mehrere
  Aufrufe (ein Jahr ≈ 26). Zwischen den Jahren werden 5 s pausiert, um unter
  600 gewichteten Aufrufen pro Minute zu bleiben. Die kostenlose API ist nur
  für nicht-kommerzielle Nutzung freigegeben.

### Verarbeitung in der Pipeline

`main.py` liest die Historie ausschließlich aus dem Archiv (Standard:
`data/raw/open_meteo_history/<site>`, änderbar mit `--weather-history-dir`)
und ist ohne vollständiges Archiv nicht lauffähig (Fail-Fast). Vor dem
Veröffentlichen der Datenbank werden geprüft: Archivintegrität (SHA-256),
Herkunft (Standort, ERA5, UTC, Variablen, Koordinaten), Vollständigkeit
aller Jahresarchive, vollständiges Stundenraster (Mengenvergleich statt nur
Zeilenzahl), Eindeutigkeit, fehlende und unendliche Werte, Luftfeuchte
0–100 %, Strahlung ≥ 0, zeitliche Trennung vom Korpus und die Zuordnung zum
Standort. Werte werden nie interpoliert oder ersetzt. Die Archiv-Prüfsummen
stehen im Manifest, die Prüfergebnisse im Qualitätsbericht
(Abschnitt `weather_history`).

## Ersatzwetterprognosen (Klimatologie und Analogverfahren)

Falls zum Prognosezeitpunkt keine externe Wettervorhersage verfügbar ist,
erzeugt die Pipeline zwei Ersatzprognosen für Temperatur, relative
Luftfeuchte und Globalstrahlung. Sie werden in `weather_forecast`
gespeichert – getrennt von den ERA5-Reanalysedaten – und noch **nicht** mit
den Stromdaten verknüpft; `training_corpus.parquet` bleibt unverändert.
Es wird kein Lastprognosemodell entwickelt.

**Zeitlogik:** Prognose täglich um 12:00 lokal (Tag D) für alle 24 Stunden
des Folgetags D+1 (Horizont 12–35 h), für alle Zieltage 2016–2017
(731 Prognosen, 17.544 Zielstunden je Verfahren).

**Datenleckage:** Stichtag ist der erste Prognosezeitpunkt (31.12.2015,
12:00 lokal). Die Referenzbasis enthält nur vollständige lokale Tage aus
`weather_history` vor diesem Stichtag. Klimatologie-Mittelwerte,
Standardisierungsparameter und Analog-Kandidaten samt deren Folgetagen
stammen ausschließlich daraus; jede spätere Prognose nutzt somit nur
zeitlich zulässige Information.

### Formeln

- **Saisonfenster:** Ein historischer Tag d gehört zum Fenster des Tages t,
  wenn sein Kalenderabstand zu Monat/Tag von t höchstens W Tage beträgt
  (über den Jahreswechsel; 29.02. → 28.02. in Nicht-Schaltjahren). Standard W = 30.
- **Klimatologie:** Prognose(t, h, v) = Mittelwert von x(d, h, v) über alle
  Tage d im Saisonfenster von t (h = lokale Stunde, v = Variable).
- **Standardisierung:** z = (x − μ_v) / σ_v, μ_v und σ_v aus der Referenzbasis.
- **Ähnlichkeit (Analog):** Für die letzten L = 48 Stunden vor dem
  Prognosezeitpunkt (ohne die Stunde 12:00 selbst):
  RMSE(c) = √( 1/(3L) · Σ_s Σ_v (z_aktuell(s, v) − z_c(s, v))² ).
  Kandidaten c: Tage im Saisonfenster des Prognosetags, deren Muster und
  Folgetag vollständig in der Referenzbasis liegen.
- **Analogprognose:** Mittelwert der Folgetage der k ähnlichsten Kandidaten
  (Originaleinheiten); bei Gleichstand gewinnt der frühere Tag.
- **Evaluation** (e = Prognose − ERA5, n Zielstunden):
  MAE_v = 1/n · Σ|e|; RMSE_v = √(1/n · Σe²);
  nRMSE_v = RMSE_v / σ_v (σ_v der 30-jährigen Referenz);
  Score = Mittelwert der nRMSE_v über die drei Variablen;
  Skill_v = 1 − RMSE_v(Analog) / RMSE_v(Klimatologie), > 0 = Mehrwert.

### Beobachtungen und Fallback

Die vergangenen 48 Stunden stammen aus ERA5 und **simulieren** zeitnah
verfügbare Wetterbeobachtungen; ERA5 selbst steht im operativen Betrieb
nicht unmittelbar zur Verfügung. Fehlt eine dieser Stunden, wird für die
angeforderte Analogprognose ersatzweise die Klimatologie verwendet und
eindeutig gekennzeichnet: `requested_method = 'analog'`,
`method = 'climatology'`, `is_fallback = TRUE`, Analogparameter leer. Ein
Fallback wird nie als Analogprognose ausgewiesen. Die Klimatologie benötigt
keine Beobachtungen und ist immer verfügbar. Die Prüfregeln unterscheiden
den Regelfall (kein Fallback erlaubt) vom simulierten Ausfall.

### Parameterwahl und Evaluation

```bash
python -m src.evaluation.forecast_evaluation    # nach main.py
```

Bewertet wird ausschließlich die Qualität der **Wetter-Ersatzprognosen**
gegen ERA5 2016–2017, nicht die einer späteren Lastprognose. Varianten
(Archivlänge 5/10/15/30 Jahre, k = 3/5/10) werden nur auf den Zieltagen 2016
verglichen; das vorab festgelegte Kriterium ist der Score. Die gewählten
Parameter stehen in `FORECAST_PARAMS` (`src/config.py`); 2017 wird nur mit
diesen Konfigurationen und auf identischen Zielstunden ausgewertet.
Ergebnisse, Tabellen und Diagramme: `output/forecast_evaluation/`
(`summary.md`). Die Evaluation prüft außerdem, dass die in der Datenbank
gespeicherten Prognosen der Neuberechnung entsprechen.

Nachträglich ergänzt wurde eine **24-stündige saisonale Persistenz** als
zusätzliche Vergleichsbasis (Wert derselben lokalen Stunde aus dem letzten
vollständigen 24-h-Fenster vor dem Prognosezeitpunkt; 15:00 des Zieltags ←
15:00 des Vortags der Prognose, weil 15:00 am Prognosetag noch unbekannt ist).
Sie ändert keine Parameterwahl und ist kein Teil der Fallback-Hierarchie.
Testjahr 2017: Das Analogverfahren ist besser als Persistenz und
Klimatologie (Skill gegenüber Persistenz +0,13 / +0,16 / +0,21 für
Temperatur / Luftfeuchte / Strahlung); die Persistenz schlägt die
Klimatologie bei Temperatur und Luftfeuchte, nicht aber bei der Strahlung.

## Perfect Prog

Für das spätere Training eines Lastprognosemodells sind die ERA5-Werte des
Zieltags (`era5_*`) die primären Wetterfeatures; im operativen Betrieb werden
sie durch externe Wettervorhersagen ersetzt. Analogverfahren und
Klimatologie sind nur Ersatzverfahren bei fehlenden Vorhersagen und ersetzen
ERA5 im Training nicht. **Einschränkung:** Im historischen Training ist das
Wetter des Zieltags rückblickend bekannt, operativ nur fehlerbehaftet
vorhergesagt. Eine Lastprognose-Evaluation mit ERA5 als Eingabe ist daher
keine realitätsgetreue Evaluation der operativen Prognosegüte.

## ERA5 und ECMWF IFS

ERA5 ist bei Open-Meteo erst mit ca. 5 Tagen Verzug verfügbar (Abruf
03.12.2026: letzte gültige Stunde 27.11.2026 23:00) und daher für das
48-h-Suchfenster im Betrieb ungeeignet. Alternative ist **ECMWF IFS**
(`models=ecmwf_ifs`, 9 km) über dieselbe Archive-API: laut Dokumentation und
eigenem Abruf ab 01.01.2017 und ohne Verzug verfügbar (enthält sogar Stunden
nach dem Abrufzeitpunkt aus Kurzfristvorhersagen), alle drei Variablen in
denselben Einheiten (°C, %, W/m², Strahlung als Mittel der vorangehenden
Stunde). Der bestehende Abruf ist dafür um den Parameter `model` erweitert;
IFS-Archive liegen in `data/raw/open_meteo_ecmwf_ifs/<site>/` mit Metadaten,
Modell, Abrufzeitpunkt und SHA-256.

```bash
python -m src.evaluation.ifs_comparison    # Vergleich ERA5/IFS (nach main.py)
```

Ergebnis 2017 (`output/ifs_comparison/summary.md`): IFS − ERA5 RMSE
1,40 °C / 6,7 % / 42,9 W/m², Bias +0,03 °C / +0,5 % / −7,0 W/m². Mit
IFS-Suchfenster (gleiche ERA5-Referenz, gleiche Parameter) steigt der RMSE
der Analogprognosen nur leicht. Dieser Vergleich und die dortige Tabelle
aller Verfahren beruhen auf denselben **362 Zieltagen** (8.688 identische
Zielstunden; die ersten 3 Zieltage 2017 fehlen, weil ihr Suchfenster vor dem
IFS-Beginn liegt) – die übrige Evaluation auf 365 Tagen:
(+0,06 °C / +0,35 % / +0,98 W/m²); Vorteil gegenüber der Klimatologie bleibt
bei Temperatur und Luftfeuchte erhalten. Ein heutiger Archivabruf belegt
nicht, dass IFS-Werte damals zum Prognosezeitpunkt verfügbar waren.

## Fallback-Steuerung (operative Bereitstellung)

`src/operational/weather_provider.py::provide_day_ahead_weather` liefert die
24 Stunden des Folgetags für einen Prognosezeitpunkt (12:00 lokal) – getrennt
von `main.py`:

1. **Externe Vorhersage** (Open-Meteo Forecast-API), falls alle 24 Stunden
   und drei Variablen gültig sind.
2. **Analogverfahren**: 48-h-Suchfenster vor dem Prognosezeitpunkt zuerst aus
   ERA5, falls tatsächlich vollständig, sonst vollständig aus IFS (keine
   Mischung der Modelle).
3. **Klimatologie** aus der lokalen ERA5-Referenzbasis (ohne API).
4. Sonst kontrollierter Abbruch (`WeatherProvisionError`).

Erfasst werden Verfahren, Quelle, Wettermodell, Suchfenster-Modell,
Fallback-Gründe, Prognose-, Ziel- und Abrufzeitpunkt; API-Antworten werden
mit SHA-256 archiviert. Im regulären Modus (`mode="operational"`) gelten
Vorhersage und Suchfenster nur als verfügbar, wenn sie spätestens 15 Minuten
nach dem Prognosezeitpunkt abgerufen werden; bei späterem Abruf ist ihre
frühere Verfügbarkeit nicht nachgewiesen, sie werden als nicht verfügbar
behandelt (Grund protokolliert). Die Demo nutzt dafür ausdrücklich den
gekennzeichneten Demonstrationsmodus (Szenario 1b zeigt den operativen Modus). Demonstration (echte Abrufe plus simulierte
Ausfälle, keine Lastprognose):

```bash
python -m src.operational.demo     # Bericht: output/operational_demo/demo_report.json
```

## Day-Ahead-Trainingskorpus

`corpus/day_ahead_corpus.parquet` (Manifest `day_ahead_corpus.manifest.json`)
ist der finale Korpus; `training_corpus.parquet` bleibt als unveränderte
Referenzversion erhalten. Eine Zeile je Gebäude und Zielstunde (2.350.896).

| Rolle | Spalten |
|---|---|
| Identifikation | `building_id`, `site_id`, `target_time`, `issue_time`, `horizon_hours` |
| Gebäudemetadaten | `primaryspaceusage`, `sqm` |
| Kalender | `local_hour`, `local_weekday`, `is_weekend`, `is_holiday` |
| Verbrauchsfeatures | `consumption_lag_168h`, `consumption_lag_336h`, `consumption_mean_4w_same_hour` |
| Primäre Wetterfeatures (Perfect Prog) | `era5_air_temperature`, `era5_relative_humidity`, `era5_shortwave_radiation` |
| Alternative Wetterfeatures | `analog_*`, `climatology_*` (je drei Variablen) |
| Zielvariable | `consumption` |
| Qualität/Provenienz | `consumption_lag_count_4w`, `primary_weather_source`, `analog_observation_source`, `analog_method_used`, `analog_is_fallback`, `analog_archive_years`, `analog_n_analogs`, `climatology_archive_years`, `split`, `has_target`, `has_full_consumption_history`, `is_trainable` |

**Verbrauchsfeatures:** Lags von 168 h und 336 h sowie das Mittel aus
168/336/504/672 h (nur wenn alle vier vorhanden), je Gebäude über exakte
Zeitstempel. Verbrauchswerte gelten konservativ für `[t, t+1 h)`; die jüngste
benötigte Stunde liegt mindestens 133 h vor dem Prognosezeitpunkt. Ein
`lag_24h` wäre unzulässig. Fehlende Lags bleiben leer (keine Imputation):
24.238 / 46.673 / 94.693 Zeilen. Das Vierwochenmittel entsteht nur, wenn
alle vier Ursprungswerte vorhanden sind (sonst leer;
`consumption_lag_count_4w` zeigt die Anzahl). Vollständiger Korpus = alle
Zeilen; unmittelbar trainierbar (`is_trainable`) = 2.255.304 Zeilen. Die
95.592 übrigen Zeilen: 90.048 Anlaufphase (erste 672 h), 4.003 Messlücken in
Lag-Quellwerten, 899 nur fehlender Zielwert, 642 beides (Details:
`docs/betriebskonzept.md`, Manifest `non_trainable_breakdown`).

**Drei Nutzungsmöglichkeiten** (im Manifest unter `feature_sets`):

1. **Perfect-Prog-Training:** Gebäude, Kalender, Verbrauchs-Lags, `era5_*`.
2. **Wetterbezogene Untersuchungen:** dieselben Merkmale mit `analog_*` oder
   `climatology_*` anstelle von `era5_*`.
3. **Wetterunabhängiges Training:** nur Gebäude, Kalender, Verbrauchs-Lags.

Nicht alle Spalten sind gemeinsame Modelleingaben. Die Ersatzprognosen
2016–2017 sind rückwirkend berechnet und keine archivierten operationellen
Vorhersagen; ihr Analog-Suchfenster nutzt vergangene ERA5-Werte und
simuliert damit zeitnah verfügbare Beobachtungen. Ein ausführliches
Betriebskonzept steht in [`docs/betriebskonzept.md`](docs/betriebskonzept.md).

## Bezug zu Design Science Research und den vier Vs

Das Artefakt ist die Datenpipeline samt Korpus und Fallback-Steuerung. Es
wurde iterativ entwickelt (Korpus → Wetterhistorie → Ersatzprognosen →
Day-Ahead-Korpus und Fallback), jede Iteration mit festgelegten
Abnahmekriterien, Tests und Rückwärtskompatibilitätsnachweis
(byte-identischer Referenzexport). Evaluiert wurden die Datenqualität und die
Wetter-Ersatzprognosen – nicht die Lastprognose. Relevant sind vor allem
**Veracity** (Zeitzonen, Lücken, Nullphasen, Reanalyse vs. Vorhersage,
Leckage), **Variety** (CSV, mehrere JSON-Quellen und Wettermodelle) und
**Velocity** in der operativen Bereitstellung (ERA5-Verzug, IFS ohne Verzug);
**Volume** ist mit rund 2,35 Mio. Zeilen je Tabelle unkritisch.

## Ausführung

```bash
python main.py --site Fox --weather-raw data/raw/open_meteo/Fox/20261112T134659694282Z.raw.json
python -m src.evaluation.forecast_evaluation   # Ersatzprognosen inkl. Persistenz
python -m src.evaluation.ifs_comparison        # ERA5 vs. IFS
python -m src.operational.demo                 # Fallback-Demonstration (echte API)
```

Ergebnisse:

| Datei | Inhalt |
|---|---|
| `corpus/energy.duckdb` | normalisierte Tabellen `site`, `building`, `energy`, `weather` sowie `weather_history` (ERA5 1986–2015), `weather_forecast` (Ersatzprognosen) und `weather_forecast_analogs` (gewählte Analogtage) |
| `corpus/training_corpus.parquet` | Trainingstabelle mit Kalendermerkmalen und Spalte `split` (`train` = 2016, `test` = 2017) |
| `corpus/training_corpus.manifest.json` | Release-Manifest: Version, Zeilenzahlen, SHA-256, Eingabe-Prüfsummen, Git-Commit |
| `corpus/day_ahead_corpus.parquet` + `.manifest.json` | finaler Day-Ahead-Korpus mit Rollen, Feature-Sätzen, Prüfergebnissen |
| `output/quality_report.json` | Qualitätsbericht (Auswahl, Lücken, Nullphasen, Wetter) |
| `output/logs/run_*.log` | Laufprotokoll je Ausführung, auch im Fehlerfall |

Datenbank und Export werden bei jedem Lauf vollständig neu aufgebaut und erst
nach erfolgreicher Prüfung atomar ersetzt. Mit den Versionen aus
`requirements.txt` entsteht ein byte-identischer Parquet-Export.

## Tests und Benchmark

```bash
python -m tests.run_all        # reguläre Testausführung: alle folgenden Tests
python -m tests.test_units     # Unit-Tests (Zeitversatz, Wide->Long, Auswahlregeln)
python -m tests.test_weather_history  # Wetterhistorie: Abruf, Zuschnitt, Prüfregeln (ohne Netzwerk)
python -m tests.test_weather_forecast # Ersatzprognosen: Zeitlogik, Verfahren, Fallback, Leckage
python -m tests.test_day_ahead        # Verbrauchs-Lags, Persistenz, Modellparameter beim Abruf
python -m tests.test_operational      # Fallback-Steuerung mit simulierten API-Ausfällen
python -m tests.smoke_test     # Integrationstest: Neuaufbau, Historie, Abbruchverhalten
python -m src.load.benchmark --site Fox --weather-raw data/raw/open_meteo/Fox/20261112T134659694282Z.raw.json --repeats 5
```

## Projektstruktur

```
main.py              Einstiegspunkt der Pipeline
src/config.py        Zeitannahmen je Standort (Quellversatz, IANA-Zeitzone)
src/extract/         Open-Meteo-Abruf mit Archivierung
src/transform/       Standorte, Gebäude, Strom (Wide->Long, UTC), Wetter
src/validation/      Auswahlregeln, Wetterprüfung, Qualitätsbericht
src/forecast/        Ersatzwetterprognosen (Klimatologie, Analog, Persistenz)
src/evaluation/      Evaluation der Ersatzprognosen, Vergleich ERA5/IFS
src/operational/     Fallback-Steuerung und Demonstration (API, getrennt von main.py)
docs/                Betriebskonzept
src/load/            Schema, Loader, Neuaufbau, Parquet-Export, Benchmark
tests/               Unit- und Integrationstests
notebooks/           Data Profiling und Entwicklungsprotokoll
```

## Datenquellen

- Miller et al. (2020): *The Building Data Genome Project 2*, Scientific Data 7, 368.
- Open-Meteo Historical Weather API (ERA5-Reanalyse), Lizenz CC BY 4.0;
  Zippenfenig, P. (2023): *Open-Meteo.com Weather API*, Zenodo,
  https://doi.org/10.5281/ZENODO.7970649.
- ERA5: Hersbach, H. et al. (2023): *ERA5 hourly data on single levels from
  1940 to present*, ECMWF, https://doi.org/10.24381/cds.adbb2d47.
  Generated using Copernicus Climate Change Service information.
  Die archivierten Rohdaten werden unverändert weitergegeben; Änderungen
  (Zuschnitt, Umbenennung der Spalten) erfolgen nur in der Pipeline.
