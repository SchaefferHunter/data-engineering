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

## Ausführung

```bash
python main.py --site Fox --weather-raw data/raw/open_meteo/Fox/20261112T134659694282Z.raw.json
```

Ergebnisse:

| Datei | Inhalt |
|---|---|
| `corpus/energy.duckdb` | normalisierte Tabellen `site`, `building`, `energy`, `weather` sowie `weather_history` (ERA5 1986–2015), `weather_forecast` (Ersatzprognosen) und `weather_forecast_analogs` (gewählte Analogtage) |
| `corpus/training_corpus.parquet` | Trainingstabelle mit Kalendermerkmalen und Spalte `split` (`train` = 2016, `test` = 2017) |
| `corpus/training_corpus.manifest.json` | Release-Manifest: Version, Zeilenzahlen, SHA-256, Eingabe-Prüfsummen, Git-Commit |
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
src/forecast/        Ersatzwetterprognosen (Klimatologie, Analogverfahren)
src/evaluation/      Evaluation der Ersatzprognosen (Tabellen, Diagramme)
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
