"""Validierung der Ersatzwetterprognosen (Regeln P1-P12).

Zwei Prüfmodi:
- Regelfall (expect_complete_observations=True): Beobachtungen vollständig,
  daher darf KEIN Fallback auftreten; jede angeforderte Analogprognose muss
  tatsächlich eine Analogprognose sein.
- Simulierter Ausfall (False): Fallbacks sind erlaubt, müssen aber eindeutig
  als Klimatologie gekennzeichnet sein und exakt den Klimatologiewerten
  entsprechen.
"""

import numpy as np
import pandas as pd

from src.config import FORECAST_ISSUE_HOUR_LOCAL
from src.forecast.common import forecast_schedule, site_timezone
from src.forecast.forecasts import ANALOG_COLUMNS, FORECAST_COLUMNS
from src.validation.weather_history import VARIABLES

KEY = ["issue_time", "target_time"]
# Letzte Zielstunde (23:00 des Folgetags) relativ zum Prognosezeitpunkt
LAST_HORIZON = 24 - FORECAST_ISSUE_HOUR_LOCAL + 23


def validate_weather_forecasts(
    forecasts: pd.DataFrame,
    analogs: pd.DataFrame,
    *,
    site_id: str,
    n_analogs: int,
    cutoff: pd.Timestamp,
    expect_complete_observations: bool = True,
    target_start: str | None = None,
    target_end: str | None = None,
) -> dict:
    for frame, columns, name in (
        (forecasts, FORECAST_COLUMNS, "weather_forecast"),
        (analogs, ANALOG_COLUMNS, "weather_forecast_analogs"),
    ):
        missing = set(columns) - set(frame.columns)
        if missing:
            raise ValueError(f"{name}: fehlende Spalten {sorted(missing)}")
    args = {k: v for k, v in (("target_start", target_start), ("target_end", target_end)) if v}
    schedule, targets = forecast_schedule(site_id, **args)
    expected_targets = pd.DatetimeIndex(targets["target_time"])
    tz = site_timezone(site_id)
    checks: dict[str, bool] = {}

    streams = {m: forecasts.loc[forecasts["requested_method"] == m] for m in ("climatology", "analog")}
    checks["both_methods_present"] = all(len(s) for s in streams.values()) and set(
        forecasts["requested_method"]) == set(streams)
    checks["site_reference"] = set(forecasts["site_id"]) == {site_id}

    # P1-P4 Zeitraster: gleiche Zielstunden für beide Verfahren, je Prognose
    # 24 Stunden des Folgetags, Prognosezeitpunkt 12:00 lokal, Horizont 12-35 h
    for method, stream in streams.items():
        issue_local = stream["issue_time"].dt.tz_convert(tz).dt.tz_localize(None)
        target_local = stream["target_time"].dt.tz_convert(tz).dt.tz_localize(None)
        checks[f"{method}_unique_keys"] = not stream.duplicated(KEY).any()
        checks[f"{method}_target_grid"] = (
            len(stream) == len(expected_targets)
            and pd.DatetimeIndex(stream["target_time"]).sort_values().equals(expected_targets.sort_values())
        )
        checks[f"{method}_24h_per_issue"] = bool(
            (stream.groupby("issue_time").size() == 24).all()
            and set(stream["issue_time"]) == set(schedule["issue_time"])
        )
        checks[f"{method}_issue_time_and_horizon"] = bool(
            (issue_local.dt.hour == FORECAST_ISSUE_HOUR_LOCAL).all()
            and (target_local.dt.normalize() - issue_local.dt.normalize() == pd.Timedelta(days=1)).all()
            and stream["horizon_hours"].between(24 - FORECAST_ISSUE_HOUR_LOCAL, LAST_HORIZON).all()
        )
    checks["identical_target_hours"] = set(streams["climatology"]["target_time"]) == set(
        streams["analog"]["target_time"])

    # P5 Werte: vollständig, endlich, physikalisch plausibel
    values = forecasts[VARIABLES].to_numpy(dtype=float)
    checks["finite_values"] = bool(np.isfinite(values).all())
    checks["humidity_0_to_100"] = bool(forecasts["relative_humidity"].between(0, 100).all())
    checks["radiation_non_negative"] = bool((forecasts["shortwave_radiation"] >= 0).all())

    # P6-P8 Kennzeichnung: Klimatologie bleibt Klimatologie; ein Fallback ist
    # nie eine Analogprognose und entspricht exakt der Klimatologie
    clim, analog = streams["climatology"], streams["analog"]
    checks["climatology_labels"] = bool(
        (clim["method"] == "climatology").all() and (~clim["is_fallback"]).all()
        and clim[["analog_window_hours", "n_analogs"]].isna().all().all()
    )
    fallback = analog.loc[analog["is_fallback"]]
    regular = analog.loc[~analog["is_fallback"]]
    checks["analog_labels"] = bool(
        (regular["method"] == "analog").all()
        and regular[["analog_window_hours", "n_analogs"]].notna().all().all()
        and (fallback["method"] == "climatology").all()
        and fallback[["analog_window_hours", "n_analogs"]].isna().all().all()
    )
    merged = fallback.merge(clim, on=KEY, suffixes=("", "_clim"))
    checks["fallback_equals_climatology"] = len(merged) == len(fallback) and bool(np.allclose(
        merged[VARIABLES].to_numpy(dtype=float),
        merged[[f"{v}_clim" for v in VARIABLES]].to_numpy(dtype=float),
    ))
    fallback_issues = int(fallback["issue_time"].nunique())
    checks["fallback_matches_mode"] = (
        fallback_issues == 0 if expect_complete_observations else fallback_issues > 0
    )

    # P9-P12 Analoge: genau k je Analogprognose, keine für Fallbacks,
    # Folgetage der Analoge vollständig vor dem Stichtag (kein Datenleck)
    analog_issues = set(regular["issue_time"])
    per_issue = analogs.groupby("issue_time")["rank"].apply(lambda r: sorted(r.tolist()))
    checks["analogs_per_issue"] = set(analogs["issue_time"]) == analog_issues and all(
        ranks == list(range(1, n_analogs + 1)) for ranks in per_issue
    )
    last_analog_target = analogs["analog_issue_time"] + pd.Timedelta(hours=LAST_HORIZON)
    checks["analogs_before_cutoff"] = bool(
        (last_analog_target < cutoff).all() and cutoff <= forecasts["issue_time"].min()
    )
    checks["analog_rmse_valid"] = bool(np.isfinite(analogs["rmse"]).all() and (analogs["rmse"] >= 0).all())

    checks = {name: bool(ok) for name, ok in checks.items()}
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise ValueError(
            f"Ersatzwetterprognosen {site_id}: Prüfungen fehlgeschlagen {failed} "
            f"(Fallback-Prognosen: {fallback_issues}, Modus: "
            f"{'Regelfall' if expect_complete_observations else 'simulierter Ausfall'})"
        )

    return {
        "mode": "regular" if expect_complete_observations else "simulated_outage",
        "issues": int(len(schedule)),
        "target_hours_per_method": int(len(expected_targets)),
        "rows": {m: int(len(s)) for m, s in streams.items()},
        "fallback_issues": fallback_issues,
        "analog_rows": int(len(analogs)),
        "latest_analog_target_utc": (
            last_analog_target.max().isoformat() if len(analogs) else None
        ),
        "cutoff_utc": cutoff.isoformat(),
        "checks": checks,
    }
