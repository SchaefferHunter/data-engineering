"""Unit-Tests: Verbrauchsfeatures, Persistenz und Modellparameter beim Abruf.

Aufruf im Projektverzeichnis: python -m tests.test_day_ahead
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

import src.extract.open_meteo as open_meteo
from src.forecast.common import forecast_schedule
from src.forecast.persistence import persistence_forecast, persistence_source_times
from src.transform.consumption_features import consumption_lag_features


def energy_frame():
    """Zwei Gebäude, 6 Wochen; Wert kodiert Gebäude und Stundenindex."""
    stamps = pd.date_range("2016-01-01 07:00", periods=42 * 24, freq="h", tz="UTC")
    frames = []
    for offset, building in ((0, "A"), (100_000, "B")):
        frames.append(pd.DataFrame({"building_id": building, "timestamp": stamps,
                                    "consumption": offset + np.arange(len(stamps), dtype=float)}))
    return pd.concat(frames, ignore_index=True)


def test_01_lags_per_building_exact_hours():
    energy = energy_frame()
    features = consumption_lag_features(energy).set_index(["building_id", "timestamp"])
    t = pd.Timestamp("2016-01-01 07:00", tz="UTC") + pd.Timedelta(hours=800)
    row_a, row_b = features.loc[("A", t)], features.loc[("B", t)]
    assert row_a["consumption_lag_168h"] == 800 - 168 and row_a["consumption_lag_336h"] == 800 - 336
    assert row_b["consumption_lag_168h"] == 100_000 + 800 - 168      # keine Gebäudevermischung
    assert row_a["consumption_mean_4w_same_hour"] == np.mean([800 - h for h in (168, 336, 504, 672)])
    assert row_a["consumption_lag_count_4w"] == 4


def test_02_start_of_period_has_no_history():
    features = consumption_lag_features(energy_frame())
    a = features.loc[features["building_id"] == "A"].reset_index(drop=True)
    assert a.loc[:167, "consumption_lag_168h"].isna().all()           # erste Woche
    assert a.loc[168, "consumption_lag_168h"] == 0
    assert a.loc[:671, "consumption_mean_4w_same_hour"].isna().all()  # erste vier Wochen
    assert a.loc[672, "consumption_mean_4w_same_hour"] == np.mean([504, 336, 168, 0])


def test_03_gaps_stay_empty_without_imputation():
    energy = energy_frame()
    gap_time = pd.Timestamp("2016-01-01 07:00", tz="UTC") + pd.Timedelta(hours=100)
    energy.loc[(energy["building_id"] == "A") & (energy["timestamp"] == gap_time), "consumption"] = np.nan
    removed = energy.loc[~((energy["building_id"] == "A")
                           & (energy["timestamp"] == gap_time + pd.Timedelta(hours=1)))]
    features = consumption_lag_features(removed).set_index(["building_id", "timestamp"])
    assert np.isnan(features.loc[("A", gap_time + pd.Timedelta(hours=168)), "consumption_lag_168h"])
    assert np.isnan(features.loc[("A", gap_time + pd.Timedelta(hours=169)), "consumption_lag_168h"])
    row = features.loc[("A", gap_time + pd.Timedelta(hours=672))]
    assert row["consumption_lag_count_4w"] == 3 and np.isnan(row["consumption_mean_4w_same_hour"])


def test_04_lags_available_at_issue_time():
    _, targets = forecast_schedule("Fox")
    # Quellintervall [tau - L, tau - L + 1 h) muss spätestens zum Prognosezeitpunkt enden
    for hours in (168, 336, 504, 672):
        end_of_source = targets["target_time"] - pd.Timedelta(hours=hours - 1)
        assert (end_of_source <= targets["issue_time"]).all(), hours
    # Ein lag_24h wäre für Nachmittagsstunden unzulässig
    assert not (targets["target_time"] - pd.Timedelta(hours=23) <= targets["issue_time"]).all()


def test_05_persistence_uses_only_known_hours():
    _, targets = forecast_schedule("Fox", "2016-01-05", "2016-01-06")
    source = persistence_source_times(targets)
    assert (source < targets["issue_time"]).all()
    local = source.dt.tz_convert("America/Phoenix")
    assert str(local.iloc[8]) == "2016-01-04 08:00:00-07:00"    # 08:00 <- Prognosetag
    assert str(local.iloc[15]) == "2016-01-03 15:00:00-07:00"   # 15:00 <- Vortag
    observations = pd.DataFrame({"timestamp": source, "air_temperature": 1.0,
                                 "relative_humidity": 2.0, "shortwave_radiation": 3.0})
    result = persistence_forecast(observations.iloc[1:], targets)
    assert result["available"].sum() == 23 and not result["available"].iloc[0]


def test_06_extract_weather_model_parameter_and_archive():
    class Response:
        url = "https://example.invalid"
        content = json.dumps({"hourly": {"time": []}}).encode()

        def raise_for_status(self):
            pass

        def json(self):
            return json.loads(self.content)

    original = open_meteo.PROJECT_ROOT
    with TemporaryDirectory() as temp:
        open_meteo.PROJECT_ROOT = Path(temp)       # nie ins echte Datenverzeichnis schreiben
        try:
            seen = {}
            path = open_meteo.extract_weather(
                1.0, 2.0, "2017-01-01", "2017-01-02", site_id="Fox", model="ecmwf_ifs",
                http_get=lambda url, params, timeout: seen.update(params) or Response())
            assert seen["models"] == "ecmwf_ifs"
            assert path.parent == Path(temp) / "data" / "raw" / "open_meteo_ecmwf_ifs" / "Fox"
            assert open_meteo.verify_weather_archive(path, "Fox", "ecmwf_ifs")["params"]["models"] == "ecmwf_ifs"
            try:
                open_meteo.verify_weather_archive(path, "Fox", "era5")
            except ValueError:
                pass
            else:
                raise AssertionError("Falsches Modell wurde akzeptiert")
        finally:
            open_meteo.PROJECT_ROOT = original


ALL_TESTS = [obj for name, obj in dict(globals()).items() if name.startswith("test_")]


def run() -> int:
    for test in ALL_TESTS:
        test()
        print("OK:", test.__name__)
    return len(ALL_TESTS)


if __name__ == "__main__":
    print(f"{run()} Tests erfolgreich")
