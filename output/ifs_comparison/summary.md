# Vergleich ERA5 und ECMWF IFS

> Bewertet wird nur die Qualität der Wetter-Ersatzprognosen, keine Lastprognose.

- IFS-Archiv: `data/raw/open_meteo_ecmwf_ifs/Fox/20261203T092614403571Z.raw.json` (Modell `ecmwf_ifs`, Abruf 2026-12-03T09:26:14.403571+00:00, SHA-256 `0d12b1d7a4b65e6f…`)
- Gemeinsamer Zeitraum (UTC): 2017-01-01T00:00:00+00:00 bis 2018-01-01T06:00:00+00:00
- Rückblickender Archivabruf; die damalige Echtzeit-Verfügbarkeit der IFS-Werte ist dadurch nicht belegt.

## 1. Modellunterschiede (IFS − ERA5)
| variable | hours | mae | rmse | bias_ifs_minus_era5 | correlation |
|---|---|---|---|---|---|
| air_temperature | 8767 | 1.050 | 1.397 | 0.030 | 0.990 |
| relative_humidity | 8767 | 4.642 | 6.694 | 0.540 | 0.954 |
| shortwave_radiation | 8767 | 15.304 | 42.885 | -6.973 | 0.991 |

## 2. Alle Verfahren auf denselben Zielstunden (inkl. ERA5- vs. IFS-Suchfenster)
Identische ERA5-Referenzbasis und Parameter (auf 2016 gewählt). **Alle vier Zeilen beruhen auf denselben 362 Zieltagen (8688 Zielstunden) 2017**; 3 Zieltage zu Jahresbeginn sind ausgeschlossen, weil ihr Suchfenster vor dem IFS-Beginn (01.01.2017) liegt (keine Modellmischung).

| variant | air_temperature_mae | air_temperature_rmse | air_temperature_nrmse | relative_humidity_mae | relative_humidity_rmse | relative_humidity_nrmse | shortwave_radiation_mae | shortwave_radiation_rmse | shortwave_radiation_nrmse | score |
|---|---|---|---|---|---|---|---|---|---|---|
| climatology | 2.663 | 3.327 | 0.327 | 12.888 | 16.583 | 0.773 | 24.215 | 56.040 | 0.174 | 0.425 |
| persistence | 2.220 | 3.018 | 0.297 | 8.382 | 12.076 | 0.563 | 26.201 | 69.746 | 0.217 | 0.359 |
| analog_era5_input | 2.012 | 2.622 | 0.258 | 7.407 | 10.237 | 0.477 | 24.339 | 55.595 | 0.173 | 0.303 |
| analog_ifs_input | 2.094 | 2.682 | 0.264 | 7.691 | 10.582 | 0.493 | 25.449 | 56.570 | 0.176 | 0.311 |

RMSE-Änderung durch IFS-Eingabe (positiv = schlechter): air_temperature: +0.060, relative_humidity: +0.345, shortwave_radiation: +0.975

Skill Analog (IFS-Eingabe) gegenüber Klimatologie: air_temperature: +0.194, relative_humidity: +0.362, shortwave_radiation: -0.009

Mittlerer Anteil identischer Analogtage: 42.0%

Diagramme: `model_bias_by_hour.png`, `analog_rmse_by_horizon.png`.
