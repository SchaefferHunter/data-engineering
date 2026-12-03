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
| Analogverfahren | 2.007 | 2.615 | 0.257 | 7.388 | 10.212 | 0.476 | 24.354 | 55.585 | 0.173 | 0.302 |

**Skill-Score** (1 − RMSE Analog / RMSE Klimatologie; > 0 bedeutet Mehrwert):

| Temperatur | Luftfeuchte | Strahlung | Score (nRMSE) |
|---|---|---|---|
| +0.214 | +0.389 | +0.015 | +0.293 |

Anteil der Testtage, an denen das Analogverfahren besser war: 77.0%

### RMSE nach Monat (2017)
| Monat | air_temperature Analogverfahren | air_temperature Klimatologie | relative_humidity Analogverfahren | relative_humidity Klimatologie | shortwave_radiation Analogverfahren | shortwave_radiation Klimatologie |
|---|---|---|---|---|---|---|
| 1 | 2.15 | 3.09 | 11.21 | 23.75 | 65.63 | 79.93 |
| 2 | 2.84 | 3.63 | 15.70 | 22.47 | 84.65 | 90.43 |
| 3 | 2.94 | 4.05 | 11.93 | 13.72 | 68.75 | 49.68 |
| 4 | 2.40 | 2.69 | 7.25 | 6.16 | 36.71 | 28.67 |
| 5 | 3.83 | 4.30 | 8.27 | 11.11 | 40.60 | 41.80 |
| 6 | 2.43 | 3.63 | 5.71 | 7.64 | 27.44 | 33.61 |
| 7 | 2.34 | 3.10 | 11.14 | 21.03 | 83.03 | 88.29 |
| 8 | 1.93 | 2.44 | 11.06 | 14.25 | 65.47 | 65.19 |
| 9 | 2.33 | 3.13 | 8.75 | 13.44 | 48.37 | 48.80 |
| 10 | 2.54 | 2.75 | 8.91 | 15.62 | 27.53 | 30.85 |
| 11 | 2.24 | 3.51 | 7.94 | 15.55 | 39.04 | 36.23 |
| 12 | 2.88 | 3.10 | 11.21 | 23.79 | 38.92 | 32.31 |

Diagramme: `validation_grid.png`, `test_rmse_by_horizon.png`, `test_rmse_by_month.png`, `test_skill.png`.

Gespeicherte Prognosen (main.py) stimmen mit der Neuberechnung überein: True
