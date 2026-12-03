"""Unit-Tests der Fallback-Steuerung (ohne Netzwerk; API simuliert).

Aufruf im Projektverzeichnis: python -m tests.test_operational
"""

import json

import pandas as pd
import requests

from src.extract.open_meteo import ARCHIVE_URL
from src.operational.weather_provider import (
    FORECAST_URL, WeatherProvisionError, check_hourly, provide_day_ahead_weather,
)
from tests.test_weather_forecast import PARAMS, SITE, synthetic_weather

HISTORY = synthetic_weather("2013-01-01", "2016-01-01", seed=3)
ISSUE = pd.Timestamp("2016-01-10 12:00").tz_localize("America/Phoenix").tz_convert("UTC")
NOW = ISSUE   # Abruf zum Prognosezeitpunkt


class FakeResponse:
    def __init__(self, body, status=200):
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.url, self.status = "https://example.invalid", status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"HTTP {self.status}")

    def json(self):
        return json.loads(self.content)


def hourly_body(start_date, end_date, *, drop_hours=0, humidity=40.0, null_from=None):
    times = pd.date_range(start_date, f"{end_date} 23:00", freq="h", tz="UTC")
    body = {"hourly": {"time": [t.strftime("%Y-%m-%dT%H:%M") for t in times],
                       "temperature_2m": [15.0] * len(times),
                       "relative_humidity_2m": [humidity] * len(times),
                       "shortwave_radiation": [100.0] * len(times)}}
    for name in ("temperature_2m", "relative_humidity_2m", "shortwave_radiation"):
        values = body["hourly"][name]
        for i, t in enumerate(times):
            if i < drop_hours or (null_from is not None and t >= null_from):
                values[i] = None
    return body


def fake_api(forecast="ok", era5="ok", ifs="ok", calls=None):
    """Verhalten je Quelle: ok | down | http500 | badjson | incomplete | humidity150 | future_null."""
    def http_get(url, params, timeout):
        source = "forecast" if url == FORECAST_URL else params["models"]
        if calls is not None:
            calls.append(source)
        mode = {"forecast": forecast, "era5": era5, "ecmwf_ifs": ifs}[source]
        if mode == "down":
            raise requests.ConnectionError("simuliert")
        if mode == "http500":
            return FakeResponse({}, status=500)
        if mode == "badjson":
            return FakeResponse(b"<html>kein JSON</html>")
        options = {"incomplete": {"drop_hours": 30}, "humidity150": {"humidity": 150.0},
                   "future_null": {"null_from": ISSUE}}.get(mode, {})
        return FakeResponse(hourly_body(params["start_date"], params["end_date"], **options))
    return http_get


def provide(http_get, history=HISTORY, **kwargs):
    return provide_day_ahead_weather(SITE, ISSUE, history, http_get=http_get, now=NOW,
                                     params=PARAMS, **kwargs)


def expect(function, error, *args, **kwargs) -> str:
    try:
        function(*args, **kwargs)
    except error as raised:
        return str(raised)
    raise AssertionError(f"{error.__name__} erwartet")


def test_01_external_forecast_has_priority():
    calls = []
    result = provide(fake_api(calls=calls))
    assert result.method == "external_forecast" and result.fallback_reasons == []
    assert calls == ["forecast"] and len(result.data) == 24
    assert list(result.data["horizon_hours"]) == list(range(12, 36))


def test_02_incomplete_forecast_uses_analog_with_era5():
    result = provide(fake_api(forecast="incomplete"))
    assert result.method == "analog" and result.observation_model == "era5"
    assert "unvollständig" in result.fallback_reasons[0]


def test_03_incomplete_era5_switches_completely_to_ifs():
    calls = []
    result = provide(fake_api(forecast="down", era5="incomplete", calls=calls), )
    assert result.method == "analog" and result.observation_model == "ecmwf_ifs"
    assert calls == ["forecast", "era5", "ecmwf_ifs"]           # keine Modellmischung
    assert any("era5" in r for r in result.fallback_reasons)


def test_04_api_errors_are_handled():
    for mode in ("down", "http500", "badjson"):
        result = provide(fake_api(forecast=mode, era5=mode, ifs="ok"))
        assert result.method == "analog" and result.observation_model == "ecmwf_ifs", mode
        assert len(result.fallback_reasons) == 2, result.fallback_reasons


def test_05_all_sources_unavailable_use_climatology():
    result = provide(fake_api(forecast="down", era5="down", ifs="down"))
    assert result.method == "climatology" and len(result.fallback_reasons) == 3
    assert result.data[["air_temperature", "relative_humidity", "shortwave_radiation"]].notna().all().all()


def test_06_broken_reference_aborts_controlled():
    broken = HISTORY.copy()
    broken["air_temperature"] = float("nan")
    message = expect(provide, WeatherProvisionError, fake_api(forecast="down", era5="down", ifs="down"),
                     history=broken)
    assert "Klimatologie nicht ausführbar" in message


def test_07_window_uses_only_hours_before_issue():
    # Werte ab dem Prognosezeitpunkt fehlen: das Suchfenster bleibt trotzdem vollständig
    result = provide(fake_api(forecast="down", era5="future_null"))
    assert result.method == "analog" and result.observation_model == "era5"


def test_08_value_ranges_are_checked():
    result = provide(fake_api(forecast="humidity150"))
    assert result.method == "analog" and "außerhalb" in result.fallback_reasons[0]


def test_09_invalid_issue_times_rejected():
    assert "12:00" in expect(provide_day_ahead_weather, ValueError, SITE,
                             ISSUE + pd.Timedelta(hours=1), HISTORY, now=NOW + pd.Timedelta(hours=2))
    assert "Zukunft" in expect(provide_day_ahead_weather, ValueError, SITE, ISSUE, HISTORY,
                               now=ISSUE - pd.Timedelta(hours=1))


def test_10_late_retrieval_is_unavailable_in_operational_mode():
    # Abruf 5 h nach dem Prognosezeitpunkt: Vorhersage und Suchfenster (ERA5,
    # IFS) gelten als nicht verfügbar -> Klimatologie; keine API wird genutzt.
    calls = []
    result = provide_day_ahead_weather(SITE, ISSUE, HISTORY, http_get=fake_api(calls=calls),
                                       params=PARAMS, now=ISSUE + pd.Timedelta(hours=5))
    assert result.method == "climatology" and result.mode == "operational"
    assert calls == [] and len(result.fallback_reasons) == 3
    assert all("frühere Verfügbarkeit nicht nachgewiesen" in r for r in result.fallback_reasons)


def test_12_retrieval_within_tolerance_counts_as_available():
    result = provide_day_ahead_weather(SITE, ISSUE, HISTORY, http_get=fake_api(), params=PARAMS,
                                       now=ISSUE + pd.Timedelta(minutes=10))
    assert result.method == "external_forecast" and result.notes == []


def test_13_late_ifs_window_is_not_used_operationally():
    # Vorhersage ausgefallen, Abruf 1 h zu spät: auch IFS-Fenster unzulässig
    result = provide_day_ahead_weather(SITE, ISSUE, HISTORY, http_get=fake_api(forecast="down"),
                                       params=PARAMS, now=ISSUE + pd.Timedelta(hours=1))
    assert result.method == "climatology"
    assert any("Suchfenster ecmwf_ifs" in r for r in result.fallback_reasons)


def test_14_demonstration_mode_flags_late_retrieval():
    result = provide_day_ahead_weather(SITE, ISSUE, HISTORY, http_get=fake_api(), params=PARAMS,
                                       now=ISSUE + pd.Timedelta(hours=5), mode="demonstration")
    assert result.method == "external_forecast" and "nur Demonstration" in result.notes[0]
    assert "Unbekannter Modus" in expect(provide_day_ahead_weather, ValueError, SITE, ISSUE,
                                         HISTORY, now=NOW, mode="live")


def test_11_check_hourly_detects_gaps():
    times = pd.date_range("2016-01-01", periods=24, freq="h", tz="UTC")
    frame = pd.DataFrame({"timestamp": times[:-1], "air_temperature": 1.0,
                          "relative_humidity": 50.0, "shortwave_radiation": 0.0})
    assert "1 von 24" in check_hourly(frame, times)
    assert ARCHIVE_URL.startswith("https://")


ALL_TESTS = [obj for name, obj in dict(globals()).items() if name.startswith("test_")]


def run() -> int:
    for test in ALL_TESTS:
        test()
        print("OK:", test.__name__)
    return len(ALL_TESTS)


if __name__ == "__main__":
    print(f"{run()} Tests erfolgreich")
