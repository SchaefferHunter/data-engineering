"""Historische Klimatologie (Baseline-Ersatzprognose).

Für einen Zieltag t und jede lokale Stunde h:

    Prognose(t, h, v) = Mittelwert von x(d, h, v)
                        über alle historischen Tage d mit Saisonabstand(d, t) <= W

x(d, h, v): Wert der Variable v am historischen Tag d zur lokalen Stunde h,
W: saisonales Fenster in Tagen (Standard 30). Benötigt keine aktuellen
Wetterbeobachtungen und ist daher immer als Ersatzverfahren verfügbar.
"""

import numpy as np
import pandas as pd

from src.forecast.common import daily_array, seasonal_distance


def climatology_forecast(
    reference: pd.DataFrame, schedule: pd.DataFrame, *, seasonal_window_days: int
) -> np.ndarray:
    """Prognosewerte als Array (Prognosen x 24 Stunden x Variablen)."""
    dates, days = daily_array(reference)
    forecasts = np.empty((len(schedule), days.shape[1], days.shape[2]))
    for i, target_date in enumerate(schedule["target_date"]):
        in_season = seasonal_distance(dates, target_date) <= seasonal_window_days
        if not in_season.any():
            raise ValueError(f"Keine historischen Tage im Saisonfenster für {target_date.date()}")
        forecasts[i] = days[in_season].mean(axis=0)
    return forecasts
