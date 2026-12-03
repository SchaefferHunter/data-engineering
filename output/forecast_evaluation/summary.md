# Evaluation der Ersatzwetterprognosen

> Bewertet wird ausschließlich die Qualität der **Wetter-Ersatzprognosen** gegen ERA5-Reanalysedaten – **nicht** die Qualität einer späteren Lastprognose.

## Aufbau
- Prognose täglich 12:00 lokal für die 24 Stunden des Folgetags (Horizont 12–35 h).
- Referenzbasis: ERA5 1986–2015, nur vollständige Tage vor dem Stichtag 2015-12-31T19:00:00+00:00 (erster Prognosezeitpunkt).
- Die vergangenen 48 h des Analogverfahrens stammen aus ERA5 und **simulieren** zeitnah verfügbare Beobachtungen; ERA5 ist operativ nicht sofort verfügbar.
- Parameterwahl nur auf 2016, Test nur auf 2017 mit den gewählten Konfigurationen; identische Zielstunden (8760 je Verfahren), kein Fallback im Testzeitraum.
- Kriterium: mittlerer normierter RMSE (RMSE / Standardabweichung der 30-jährigen Referenz, gemittelt über Temperatur, Luftfeuchte, Strahlung).

## Validierung 2016 (Parameterwahl)
| method | archive_years | n_analogs | score | air_temperature_rmse | relative_humidity_rmse | shortwave_radiation_rmse |
|---|---|---|---|---|---|---|
| Klimatologie | 5 | – | 0.408 | 3.319 | 15.175 | 61.227 |
| Analogverfahren | 5 | 3 | 0.379 | 3.203 | 13.065 | 68.995 |
| Analogverfahren | 5 | 5 | 0.362 | 3.013 | 12.559 | 65.577 |
| Analogverfahren | 5 | 10 | 0.353 | 2.892 | 12.385 | 63.726 |
| Klimatologie | 10 | – | 0.410 | 3.346 | 15.244 | 61.362 |
| Analogverfahren | 10 | 3 | 0.376 | 3.054 | 13.132 | 68.947 |
| Analogverfahren | 10 | 5 | 0.354 | 2.892 | 12.317 | 65.356 |
| Analogverfahren | 10 | 10 | 0.345 | 2.777 | 12.134 | 62.840 |
| Klimatologie | 15 | – | 0.417 | 3.398 | 15.578 | 61.713 |
| Analogverfahren | 15 | 3 | 0.373 | 3.021 | 13.036 | 68.711 |
| Analogverfahren | 15 | 5 | 0.353 | 2.896 | 12.288 | 65.248 |
| Analogverfahren | 15 | 10 | 0.339 | 2.761 | 11.859 | 62.204 |
| Klimatologie | 30 | – | 0.423 | 3.489 | 15.725 | 61.792 |
| Analogverfahren | 30 | 3 | 0.362 | 2.886 | 12.706 | 67.536 |
| Analogverfahren | 30 | 5 | 0.348 | 2.810 | 12.229 | 63.731 |
| Analogverfahren | 30 | 10 | 0.331 | 2.684 | 11.600 | 61.001 |

**Gewählt:** Klimatologie 5 Jahre; Analogverfahren 30 Jahre, k = 10. Konfiguration in `src/config.py` entspricht der Auswahl: ja.

## Test 2017 (unabhängige Evaluation)
| Verfahren | air_temperature_mae | air_temperature_rmse | air_temperature_nrmse | relative_humidity_mae | relative_humidity_rmse | relative_humidity_nrmse | shortwave_radiation_mae | shortwave_radiation_rmse | shortwave_radiation_nrmse | score |
|---|---|---|---|---|---|---|---|---|---|---|
| Klimatologie | 2.663 | 3.326 | 0.327 | 13.003 | 16.713 | 0.779 | 24.394 | 56.433 | 0.176 | 0.427 |
| Persistenz (24 h) | 2.222 | 3.019 | 0.297 | 8.427 | 12.118 | 0.565 | 26.318 | 69.886 | 0.217 | 0.360 |
| Analogverfahren | 2.007 | 2.615 | 0.257 | 7.388 | 10.212 | 0.476 | 24.354 | 55.585 | 0.173 | 0.302 |

Die **Persistenz (24 h)** wurde nachträglich als sehr einfache Vergleichsbasis ergänzt (letztes vollständiges 24-h-Fenster vor dem Prognosezeitpunkt, je lokaler Stunde). Sie beeinflusst die Parameterwahl nicht und ist kein Teil der produktiven Fallback-Hierarchie.

**Skill-Scores** (1 − RMSE Verfahren / RMSE Referenz; > 0: Verfahren besser):

| vergleich | air_temperature | relative_humidity | shortwave_radiation | score |
|---|---|---|---|---|
| analog vs. climatology | 0.214 | 0.389 | 0.015 | 0.293 |
| analog vs. persistence | 0.134 | 0.157 | 0.205 | 0.160 |
| persistence vs. climatology | 0.093 | 0.275 | -0.238 | 0.158 |

Anteil der Testtage mit kleinerem Tages-Score: analog besser als climatology: 77.0%; analog besser als persistence: 61.6%; persistence besser als climatology: 66.3%

### RMSE nach Monat (2017)
| Monat | air_temperature Analogverfahren | air_temperature Klimatologie | air_temperature Persistenz (24 h) | relative_humidity Analogverfahren | relative_humidity Klimatologie | relative_humidity Persistenz (24 h) | shortwave_radiation Analogverfahren | shortwave_radiation Klimatologie | shortwave_radiation Persistenz (24 h) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 2.15 | 3.09 | 2.56 | 11.21 | 23.75 | 14.09 | 65.63 | 79.93 | 86.12 |
| 2 | 2.84 | 3.63 | 3.40 | 15.70 | 22.47 | 18.67 | 84.65 | 90.43 | 110.32 |
| 3 | 2.94 | 4.05 | 3.44 | 11.93 | 13.72 | 12.83 | 68.75 | 49.68 | 83.56 |
| 4 | 2.40 | 2.69 | 3.34 | 7.25 | 6.16 | 8.07 | 36.71 | 28.67 | 44.00 |
| 5 | 3.83 | 4.30 | 4.61 | 8.27 | 11.11 | 9.51 | 40.60 | 41.80 | 48.13 |
| 6 | 2.43 | 3.63 | 2.33 | 5.71 | 7.64 | 5.66 | 27.44 | 33.61 | 30.74 |
| 7 | 2.34 | 3.10 | 2.99 | 11.14 | 21.03 | 14.25 | 83.03 | 88.29 | 110.68 |
| 8 | 1.93 | 2.44 | 2.39 | 11.06 | 14.25 | 14.40 | 65.47 | 65.19 | 87.22 |
| 9 | 2.33 | 3.13 | 2.73 | 8.75 | 13.44 | 11.56 | 48.37 | 48.80 | 53.61 |
| 10 | 2.54 | 2.75 | 2.35 | 8.91 | 15.62 | 9.27 | 27.53 | 30.85 | 21.90 |
| 11 | 2.24 | 3.51 | 2.08 | 7.94 | 15.55 | 9.42 | 39.04 | 36.23 | 43.35 |
| 12 | 2.88 | 3.10 | 3.08 | 11.21 | 23.79 | 12.45 | 38.92 | 32.31 | 45.54 |

Diagramme: `validation_grid.png`, `test_rmse_by_horizon.png`, `test_rmse_by_month.png`, `test_skill.png`.

Gespeicherte Prognosen (main.py) stimmen mit der Neuberechnung überein: True
