"""Historische Verbrauchsfeatures für die Day-Ahead-Lastprognose.

Für eine Zielstunde tau (UTC) eines Gebäudes:
    consumption_lag_168h          = Verbrauch(tau - 168 h)   (gleiche Stunde, Vorwoche)
    consumption_lag_336h          = Verbrauch(tau - 336 h)   (gleiche Stunde, vor zwei Wochen)
    consumption_mean_4w_same_hour = Mittelwert von Verbrauch(tau - L), L in {168, 336, 504, 672} h,
                                    NUR wenn alle vier Werte vorhanden sind (sonst leer)
    consumption_lag_count_4w      = Anzahl vorhandener Werte unter diesen vier (0-4)

Zeitliche Verfügbarkeit: BDG2-Stundenwerte werden konservativ als Intervall
[t, t + 1 h) interpretiert; ein Wert ist erst nach t + 1 h bekannt. Prognose
am Vortag 12:00 für Horizonte 12-35 h: Die jüngste benötigte Stunde liegt
168 h vor der Zielstunde, also mindestens 133 h vor dem Prognosezeitpunkt.
Ein lag_24h wäre unzulässig (Nachmittagsstunden noch unbekannt).

Berechnung je Gebäude über exakte Zeitstempel (keine Zeilenverschiebung),
damit Lücken oder Gebäudewechsel keine falschen Werte erzeugen. Fehlende
Quellwerte bleiben leer; es wird nichts aufgefüllt, insbesondere nicht mit
zukünftigen Werten. In den ersten Wochen 2016 fehlt die Vorgeschichte, weil
BDG2 erst am 01.01.2016 beginnt.
"""

import pandas as pd

LAG_HOURS = (168, 336, 504, 672)
FEATURE_COLUMNS = [
    "consumption_lag_168h",
    "consumption_lag_336h",
    "consumption_mean_4w_same_hour",
    "consumption_lag_count_4w",
]


def consumption_lag_features(energy: pd.DataFrame) -> pd.DataFrame:
    """energy: building_id, timestamp (UTC), consumption -> Features je Zeile."""
    base = energy[["building_id", "timestamp", "consumption"]]
    if base.duplicated(["building_id", "timestamp"]).any():
        raise ValueError("energy: doppelte Gebäude-Zeit-Schlüssel")
    result = base[["building_id", "timestamp"]].copy()
    lagged = {}
    for hours in LAG_HOURS:
        source = base.assign(timestamp=base["timestamp"] + pd.Timedelta(hours=hours))
        merged = result.merge(source, on=["building_id", "timestamp"], how="left")
        lagged[hours] = merged["consumption"].to_numpy()

    lags = pd.DataFrame({h: lagged[h] for h in LAG_HOURS})
    result["consumption_lag_168h"] = lagged[168]
    result["consumption_lag_336h"] = lagged[336]
    count = lags.notna().sum(axis=1).astype("int64")
    result["consumption_mean_4w_same_hour"] = lags.mean(axis=1).where(count == len(LAG_HOURS))
    result["consumption_lag_count_4w"] = count.to_numpy()
    return result
