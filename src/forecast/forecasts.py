"""Erzeugung beider Ersatzwetterprognosen als Tabellen.

Zwei Prognoseströme (requested_method):
- "climatology": immer Klimatologie.
- "analog": Analogverfahren; ist es mangels vollständiger Beobachtungen
  nicht anwendbar, wird ersatzweise die Klimatologie verwendet und
  EINDEUTIG gekennzeichnet (method="climatology", is_fallback=True,
  Analogparameter leer). Ein Fallback gilt nie als Analogprognose.
"""

import numpy as np
import pandas as pd

from src.config import FORECAST_PARAMS
from src.forecast.analog import analog_forecast
from src.forecast.climatology import climatology_forecast
from src.forecast.common import forecast_schedule, reference_basis, standardization
from src.validation.weather_history import VARIABLES

FORECAST_COLUMNS = [
    "site_id", "requested_method", "method", "is_fallback",
    "issue_time", "target_time", "horizon_hours",
    *VARIABLES,
    "archive_years", "seasonal_window_days", "analog_window_hours", "n_analogs",
]
ANALOG_COLUMNS = ["site_id", "issue_time", "rank", "analog_issue_time", "rmse"]


def _stream(targets, values, *, site_id, requested, method, fallback, params) -> pd.DataFrame:
    frame = targets[["issue_time", "target_time", "horizon_hours"]].copy()
    frame[VARIABLES] = values.reshape(-1, len(VARIABLES))
    frame.insert(0, "site_id", site_id)
    frame.insert(1, "requested_method", requested)
    frame.insert(2, "method", method)
    frame.insert(3, "is_fallback", fallback)
    frame["archive_years"] = params["archive_years"]
    frame["seasonal_window_days"] = params["seasonal_window_days"]
    # Analogparameter nur bei Analogprognosen, sonst leer (NULL)
    is_analog = method == "analog"
    for column, key in (("analog_window_hours", "window_hours"), ("n_analogs", "n_analogs")):
        frame[column] = pd.array(
            [params[key] if is_analog else pd.NA] * len(frame), dtype="Int64"
        )
    return frame


def build_forecasts(
    site_id: str,
    history: pd.DataFrame,
    observations: pd.DataFrame,
    *,
    params: dict = FORECAST_PARAMS,
    target_start: str | None = None,
    target_end: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Beide Prognoseströme für alle Zieltage; dazu gewählte Analoge und Infos."""
    schedule_args = {k: v for k, v in (("target_start", target_start), ("target_end", target_end)) if v}
    schedule, targets = forecast_schedule(site_id, **schedule_args)
    cutoff = schedule["issue_time"].min()   # Stichtag: erster Prognosezeitpunkt

    clim_params, analog_params = params["climatology"], params["analog"]
    clim_reference = reference_basis(history, site_id, cutoff, clim_params["archive_years"])
    climatology = climatology_forecast(
        clim_reference, schedule, seasonal_window_days=clim_params["seasonal_window_days"]
    )

    analog_reference = reference_basis(history, site_id, cutoff, analog_params["archive_years"])
    mean, std = standardization(analog_reference)
    analog, available, analogs = analog_forecast(
        analog_reference, observations, schedule,
        mean=mean, std=std,
        seasonal_window_days=analog_params["seasonal_window_days"],
        window_hours=analog_params["window_hours"],
        n_analogs=analog_params["n_analogs"],
    )

    clim_rows = _stream(targets, climatology, site_id=site_id, requested="climatology",
                        method="climatology", fallback=False, params=clim_params)
    analog_rows = _stream(targets, np.where(available[:, None, None], analog, climatology),
                          site_id=site_id, requested="analog", method="analog",
                          fallback=False, params=analog_params)
    # Fallback-Prognosen: Klimatologie-Werte UND Klimatologie-Kennzeichnung
    fallback_issues = set(schedule.loc[~available, "issue_time"])
    is_fallback = analog_rows["issue_time"].isin(fallback_issues)
    analog_rows.loc[is_fallback, "method"] = "climatology"
    analog_rows.loc[is_fallback, "is_fallback"] = True
    analog_rows.loc[is_fallback, "archive_years"] = clim_params["archive_years"]
    analog_rows.loc[is_fallback, "seasonal_window_days"] = clim_params["seasonal_window_days"]
    analog_rows.loc[is_fallback, ["analog_window_hours", "n_analogs"]] = pd.NA

    forecasts = pd.concat([clim_rows, analog_rows], ignore_index=True)[FORECAST_COLUMNS]
    analogs.insert(0, "site_id", site_id)

    info = {
        "cutoff_utc": cutoff.isoformat(),
        "issues": int(len(schedule)),
        "target_hours_per_method": int(len(targets)),
        "fallback_issues": int((~available).sum()),
        "climatology_reference": _period(clim_reference),
        "analog_reference": _period(analog_reference),
        "standardization": {
            v: {"mean": float(m), "std": float(s)} for v, m, s in zip(VARIABLES, mean, std)
        },
        "params": params,
    }
    return forecasts, analogs[ANALOG_COLUMNS], info


def _period(reference: pd.DataFrame) -> dict:
    return {
        "first_local_day": str(reference["local_date"].min().date()),
        "last_local_day": str(reference["local_date"].max().date()),
        "hours": int(len(reference)),
    }
