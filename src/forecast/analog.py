"""Analogverfahren (Analog Forecasting).

1. Suchmuster: die letzten L Stunden vor dem Prognosezeitpunkt (Standard 48),
   Stunden [issue - L, issue), d. h. ohne die Stunde des Prognosezeitpunkts.
2. Standardisierung je Variable v mit Werten der Referenzbasis:
       z = (x - mu_v) / sigma_v
3. Kandidaten: historische Tage c im Saisonfenster (+-W Tage um den
   Prognosetag), deren Suchmuster und Folgetag vollständig in der
   Referenzbasis (also vor dem Stichtag) liegen.
4. Ähnlichkeit: RMSE über alle L x 3 standardisierten Werte
       RMSE(c) = sqrt( 1/(3L) * Summe_{s,v} (z_aktuell(s,v) - z_c(s,v))^2 )
5. Prognose: stündlicher Mittelwert der Folgetage der k ähnlichsten
   Kandidaten (Originaleinheiten). Bei Gleichstand gewinnt der frühere Tag.

Die "aktuellen" Werte der letzten L Stunden stammen aus ERA5 und simulieren
lediglich zeitnah verfügbare Wetterbeobachtungen; ERA5 steht im operativen
Betrieb nicht unmittelbar zur Verfügung. Fehlt eine dieser Stunden, ist das
Verfahren für diese Prognose nicht anwendbar (available = False).
"""

import numpy as np
import pandas as pd

from src.config import FORECAST_ISSUE_HOUR_LOCAL
from src.forecast.common import HOURS_PER_DAY, daily_array, seasonal_distance
from src.validation.weather_history import VARIABLES


def analog_forecast(
    reference: pd.DataFrame,
    observations: pd.DataFrame,
    schedule: pd.DataFrame,
    *,
    mean: np.ndarray,
    std: np.ndarray,
    seasonal_window_days: int,
    window_hours: int,
    n_analogs: int,
) -> tuple[np.ndarray, np.ndarray, pd.DataFrame]:
    """Rückgabe: Prognosen (n x 24 x 3, NaN wenn nicht verfügbar),
    Verfügbarkeit je Prognose (bool) und die gewählten Analoge."""
    values = reference[VARIABLES].to_numpy(dtype=float)
    z_reference = (values - mean) / std
    dates, _ = daily_array(reference)

    # Referenz ist lückenlos und beginnt lokal um 00:00: Tag i beginnt bei
    # Index 24*i, sein Prognosezeitpunkt liegt bei 24*i + 12, sein Folgetag
    # umfasst die Indizes 24*(i+1) ... 24*(i+1)+23.
    day_start = np.arange(len(dates)) * HOURS_PER_DAY
    candidate_issue = day_start + FORECAST_ISSUE_HOUR_LOCAL
    usable = (candidate_issue - window_hours >= 0) & (
        day_start + 2 * HOURS_PER_DAY <= len(values)
    )
    window_index = candidate_issue[:, None] + np.arange(-window_hours, 0)
    target_index = day_start[:, None] + HOURS_PER_DAY + np.arange(HOURS_PER_DAY)
    window_index = np.where(usable[:, None], window_index, 0)
    target_index = np.where(usable[:, None], target_index, 0)
    candidate_windows = z_reference[window_index]          # Kandidaten x L x 3
    candidate_targets = values[target_index]               # Kandidaten x 24 x 3
    candidate_times = reference["timestamp"].to_numpy()[np.where(usable, candidate_issue, 0)]

    # Beobachtungen auf ein lückenloses Stundenraster bringen (Lücken -> NaN)
    obs = observations.drop_duplicates("timestamp").set_index("timestamp")[VARIABLES]
    obs = obs.reindex(pd.date_range(obs.index.min(), obs.index.max(), freq="h"))

    forecasts = np.full((len(schedule), HOURS_PER_DAY, len(VARIABLES)), np.nan)
    available = np.zeros(len(schedule), dtype=bool)
    selections = []
    for i, (target_date, issue_time) in enumerate(
        zip(schedule["target_date"], schedule["issue_time"])
    ):
        window = obs.reindex(
            pd.date_range(issue_time - pd.Timedelta(hours=window_hours), periods=window_hours, freq="h")
        ).to_numpy(dtype=float)
        if np.isnan(window).any():
            continue  # keine vollständigen Beobachtungen -> Fallback beim Aufrufer
        z_window = (window - mean) / std

        issue_date = target_date - pd.Timedelta(days=1)
        mask = usable & (seasonal_distance(dates, issue_date) <= seasonal_window_days)
        if mask.sum() < n_analogs:
            raise ValueError(f"Zu wenige Analogkandidaten für {issue_date.date()}")
        rmse = np.sqrt(((candidate_windows[mask] - z_window) ** 2).mean(axis=(1, 2)))
        best = np.argsort(rmse, kind="stable")[:n_analogs]   # Gleichstand: früherer Tag
        forecasts[i] = candidate_targets[mask][best].mean(axis=0)
        available[i] = True
        for rank, position in enumerate(best, start=1):
            selections.append((issue_time, rank, candidate_times[mask][position], rmse[position]))

    analogs = pd.DataFrame(selections, columns=["issue_time", "rank", "analog_issue_time", "rmse"])
    if not analogs.empty:
        analogs["analog_issue_time"] = pd.to_datetime(analogs["analog_issue_time"], utc=True)
    return forecasts, available, analogs
