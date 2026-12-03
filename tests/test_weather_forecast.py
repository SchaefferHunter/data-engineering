"""Unit-Tests für die Ersatzwetterprognosen (Klimatologie, Analogverfahren).

Synthetische Daten, keine Datenbank- oder Netzwerkzugriffe.
Aufruf im Projektverzeichnis: python -m tests.test_weather_forecast
(alle Tests: python -m tests.run_all)
"""

import numpy as np
import pandas as pd

from src.config import EXPECTED_HOURS, local_window_utc, study_window_utc
from src.forecast.climatology import climatology_forecast
from src.forecast.common import (
    forecast_schedule,
    reference_basis,
    seasonal_distance,
    standardization,
)
from src.forecast.forecasts import build_forecasts
from src.validation.weather_forecast import validate_weather_forecasts

SITE = "Fox"
VARS = ["air_temperature", "relative_humidity", "shortwave_radiation"]
PARAMS = {
    "climatology": {"archive_years": 3, "seasonal_window_days": 30},
    "analog": {"archive_years": 3, "seasonal_window_days": 30, "window_hours": 48, "n_analogs": 3},
}
TARGETS = {"target_start": "2016-01-01", "target_end": "2016-01-11"}   # 10 Zieltage


def synthetic_weather(local_start: str, local_end: str, seed: int = 0) -> pd.DataFrame:
    """Plausible Stundenwerte mit Jahres-/Tagesgang und Zufallsanteil (Fox)."""
    start, end = local_window_utc(SITE, local_start, local_end)
    stamps = pd.date_range(start, end, freq="h", inclusive="left")
    local = stamps.tz_convert("America/Phoenix")
    doy, hour = local.dayofyear.to_numpy(), local.hour.to_numpy()
    rng = np.random.default_rng(seed)
    temperature = (20 + 10 * np.sin(2 * np.pi * (doy - 100) / 365)
                   + 5 * np.sin(2 * np.pi * (hour - 9) / 24) + rng.normal(0, 2, len(stamps)))
    humidity = np.clip(40 - (temperature - 20) + rng.normal(0, 5, len(stamps)), 0, 100)
    radiation = np.maximum(0, 900 * np.sin(np.pi * (hour - 6) / 12)) * rng.uniform(0.6, 1, len(stamps))
    return pd.DataFrame({
        "site_id": SITE, "timestamp": stamps, "air_temperature": temperature,
        "relative_humidity": humidity, "shortwave_radiation": radiation,
    })


def scenario(seed: int = 0):
    history = synthetic_weather("2013-01-01", "2016-01-01", seed)
    weather = synthetic_weather("2016-01-01", "2016-02-01", seed + 1)
    return history, pd.concat([history, weather], ignore_index=True)


def expect_error(function, *args, **kwargs) -> str:
    try:
        function(*args, **kwargs)
    except ValueError as error:
        return str(error)
    raise AssertionError(f"{function.__name__} hätte ValueError auslösen müssen")


def run_and_validate(history, observations, *, regular=True):
    forecasts, analogs, info = build_forecasts(SITE, history, observations, params=PARAMS, **TARGETS)
    summary = validate_weather_forecasts(
        forecasts, analogs, site_id=SITE, n_analogs=3, cutoff=pd.Timestamp(info["cutoff_utc"]),
        expect_complete_observations=regular, **TARGETS,
    )
    return forecasts, analogs, info, summary


# --- Zeitlogik ------------------------------------------------------------------

def test_01_seasonal_distance_year_end_and_leap_day():
    dates = np.array(["2015-12-20", "2015-02-28", "2015-03-01", "1990-01-02"], dtype="datetime64[D]")
    assert seasonal_distance(dates[:1], "2016-01-05")[0] == 16          # über Jahreswechsel
    assert list(seasonal_distance(dates[1:3], "2016-02-29")) == [0, 1]  # 29.02. -> 28.02.
    assert seasonal_distance(dates[3:], "2017-12-31")[0] == 2


def test_02_issue_and_target_times():
    schedule, targets = forecast_schedule(SITE)
    assert len(schedule) == 731
    assert str(schedule["issue_time"].iloc[0]) == "2015-12-31 19:00:00+00:00"   # 12:00 lokal
    first = targets.loc[targets["issue_time"] == schedule["issue_time"].iloc[0]]
    assert str(first["target_time"].iloc[0]) == "2016-01-01 07:00:00+00:00"     # 00:00 lokal
    assert list(first["horizon_hours"]) == list(range(12, 36))
    start, end = study_window_utc(SITE)
    grid = pd.date_range(start, end, freq="h")
    assert len(targets) == EXPECTED_HOURS and pd.DatetimeIndex(targets["target_time"]).equals(grid)


def test_03_daylight_saving_site_is_rejected():
    assert "Sommerzeit" in expect_error(forecast_schedule, "Hog")


# --- Referenzbasis und Klimatologie ------------------------------------------

def test_04_reference_basis_cutoff_complete_days_and_archive_length():
    history, _ = scenario()
    cutoff = pd.Timestamp("2015-12-31 19:00", tz="UTC")       # 12:00 lokal
    reference = reference_basis(history, SITE, cutoff, archive_years=2)
    assert reference["timestamp"].max() < cutoff
    assert str(reference["local_date"].max().date()) == "2015-12-30"   # Teiltag entfernt
    assert reference["local_date"].dt.year.min() == 2014               # letzte 2 Jahre
    assert "nicht verfügbar" in expect_error(reference_basis, history, SITE, cutoff, 5)


def test_05_climatology_mean_per_local_hour_and_season():
    history, _ = scenario()
    local = history["timestamp"].dt.tz_convert("America/Phoenix")
    winter = local.dt.month.isin([11, 12, 1, 2])
    history["air_temperature"] = np.where(winter, 10.0, 100.0) + local.dt.hour
    cutoff = pd.Timestamp("2015-12-31 19:00", tz="UTC")
    reference = reference_basis(history, SITE, cutoff, archive_years=3)
    schedule = pd.DataFrame({"target_date": [pd.Timestamp("2016-01-10")]})
    forecast = climatology_forecast(reference, schedule, seasonal_window_days=30)
    assert np.allclose(forecast[0, :, 0], 10.0 + np.arange(24))        # nur Wintertage, je Stunde
    wide = climatology_forecast(reference, schedule, seasonal_window_days=90)
    assert (wide[0, :, 0] > forecast[0, :, 0]).all()                   # Fenster wirkt


def test_06_standardization_only_from_admissible_data():
    history, _ = scenario()
    cutoff = pd.Timestamp("2015-12-31 19:00", tz="UTC")
    mean, std = standardization(reference_basis(history, SITE, cutoff, 3))
    manipulated = history.copy()
    manipulated.loc[manipulated["timestamp"] >= cutoff, VARS] = 1e6    # "Zukunft"
    mean2, std2 = standardization(reference_basis(manipulated, SITE, cutoff, 3))
    assert np.allclose(mean, mean2) and np.allclose(std, std2)


# --- Analogverfahren ---------------------------------------------------------

def test_07_analog_finds_planted_pattern():
    history, observations = scenario()
    params = {**PARAMS, "analog": {**PARAMS["analog"], "n_analogs": 1}}
    # Suchmuster der Prognose vom 04.01.2016 = Muster des Kandidaten 05.01.2015
    issue = pd.Timestamp("2016-01-04 12:00").tz_localize("America/Phoenix").tz_convert("UTC")
    candidate = pd.Timestamp("2015-01-05 12:00").tz_localize("America/Phoenix").tz_convert("UTC")
    hist = history.set_index("timestamp")
    obs = observations.set_index("timestamp")
    for offset in range(1, 49):
        obs.loc[issue - pd.Timedelta(hours=offset), VARS] = hist.loc[candidate - pd.Timedelta(hours=offset), VARS]
    forecasts, analogs, _ = build_forecasts(SITE, history, obs.reset_index(), params=params, **TARGETS)
    chosen = analogs.loc[analogs["issue_time"] == issue].iloc[0]
    assert chosen["analog_issue_time"] == candidate and chosen["rmse"] < 1e-9
    predicted = forecasts.loc[(forecasts["requested_method"] == "analog")
                              & (forecasts["issue_time"] == issue), VARS].to_numpy()
    next_day = hist.loc[candidate + pd.Timedelta(hours=12): candidate + pd.Timedelta(hours=35), VARS]
    assert np.allclose(predicted, next_day.to_numpy())                 # Folgetag des Analogs


def test_08_parameters_are_configurable():
    history, observations = scenario()
    params = {**PARAMS, "analog": {**PARAMS["analog"], "n_analogs": 5, "window_hours": 24}}
    forecasts, analogs, _ = build_forecasts(SITE, history, observations, params=params, **TARGETS)
    assert len(analogs) == 10 * 5 and analogs.groupby("issue_time").size().eq(5).all()
    regular = forecasts.loc[forecasts["requested_method"] == "analog"]
    assert set(regular["analog_window_hours"]) == {24} and set(regular["n_analogs"]) == {5}


def test_09_regular_case_without_leakage():
    history, observations = scenario()
    forecasts, analogs, info, summary = run_and_validate(history, observations)
    cutoff = pd.Timestamp(info["cutoff_utc"])
    assert summary["fallback_issues"] == 0 and all(summary["checks"].values())
    assert (analogs["analog_issue_time"] + pd.Timedelta(hours=35) < cutoff).all()
    assert (forecasts["requested_method"] == forecasts["method"]).all()


def test_10_missing_observations_trigger_labelled_fallback():
    history, observations = scenario()
    issue = pd.Timestamp("2016-01-05 12:00").tz_localize("America/Phoenix").tz_convert("UTC")
    outage = observations.loc[observations["timestamp"] != issue - pd.Timedelta(hours=3)]
    forecasts, analogs, info = build_forecasts(SITE, history, outage, params=PARAMS, **TARGETS)
    fallback = forecasts.loc[forecasts["is_fallback"]]
    # Das 48-h-Fenster überspannt zwei Tage: Die fehlende Stunde betrifft die
    # Prognosen vom 05.01. und vom 06.01.
    affected = {issue, issue + pd.Timedelta(days=1)}
    assert set(fallback["issue_time"]) == affected and len(fallback) == 48
    assert (fallback["method"] == "climatology").all()                 # nie als Analog ausgewiesen
    assert (fallback["requested_method"] == "analog").all()
    assert fallback[["analog_window_hours", "n_analogs"]].isna().all().all()
    assert not affected & set(analogs["issue_time"])
    clim = forecasts.loc[(forecasts["requested_method"] == "climatology")
                         & forecasts["issue_time"].isin(affected)]
    assert np.allclose(fallback.sort_values(["issue_time", "target_time"])[VARS].to_numpy(),
                       clim.sort_values(["issue_time", "target_time"])[VARS].to_numpy())
    args = dict(site_id=SITE, n_analogs=3, cutoff=pd.Timestamp(info["cutoff_utc"]), **TARGETS)
    assert "fallback_matches_mode" in expect_error(validate_weather_forecasts, forecasts, analogs, **args)
    summary = validate_weather_forecasts(forecasts, analogs, expect_complete_observations=False, **args)
    assert summary["fallback_issues"] == 2 and summary["mode"] == "simulated_outage"


def test_11_validation_rejects_defects():
    history, observations = scenario()
    forecasts, analogs, info, _ = run_and_validate(history, observations)
    args = dict(site_id=SITE, n_analogs=3, cutoff=pd.Timestamp(info["cutoff_utc"]), **TARGETS)

    broken = forecasts.copy()
    broken.loc[5, "air_temperature"] = np.nan
    assert "finite_values" in expect_error(validate_weather_forecasts, broken, analogs, **args)

    assert "analog_target_grid" in expect_error(
        validate_weather_forecasts, forecasts.drop(index=forecasts.index[-1]), analogs, **args)

    leaking = analogs.copy()
    leaking.loc[0, "analog_issue_time"] = pd.Timestamp(info["cutoff_utc"])   # Zukunft
    assert "analogs_before_cutoff" in expect_error(validate_weather_forecasts, forecasts, leaking, **args)

    mislabelled = forecasts.copy()
    first_analog = mislabelled.index[mislabelled["requested_method"] == "analog"][0]
    mislabelled.loc[first_analog, "is_fallback"] = True                 # Fallback als Analog
    assert "analog_labels" in expect_error(validate_weather_forecasts, mislabelled, analogs, **args)


ALL_TESTS = [obj for name, obj in dict(globals()).items() if name.startswith("test_")]


def run() -> int:
    for test in ALL_TESTS:
        test()
        print("OK:", test.__name__)
    return len(ALL_TESTS)


if __name__ == "__main__":
    print(f"{run()} Tests erfolgreich")
