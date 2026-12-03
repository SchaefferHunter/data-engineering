"""Unit-Tests für Abruf, Transformation und Validierung der Wetterhistorie.

Keine echten API-Aufrufe: Eine Fake-Antwort erzeugt synthetische
Open-Meteo-Daten. Alle Dateien liegen in temporären Verzeichnissen.

Aufruf im Projektverzeichnis: python -m tests.test_weather_history
(alle Tests: python -m tests.run_all)
"""

import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from src.config import expected_hours, history_years, local_window_utc
from src.extract.open_meteo_history import (
    METADATA_FILE,
    RAW_FILE,
    ArchiveError,
    expected_params,
    fetch_weather_history,
    year_window_utc,
)
from src.transform.weather_history import read_weather_history
from src.validation.weather_history import validate_weather_history

SITE = "Fox"


# --- Hilfsmittel ------------------------------------------------------------

class FakeResponse:
    """Minimaler Ersatz für requests.Response mit synthetischen Wetterdaten."""

    def __init__(self, params: dict):
        times = pd.date_range(
            params["start_date"], f"{params['end_date']} 23:00", freq="h"
        )  # ganze UTC-Kalendertage wie die echte API
        body = {
            "latitude": params["latitude"],
            "longitude": params["longitude"],
            "hourly": {
                "time": [t.strftime("%Y-%m-%dT%H:%M") for t in times],
                "temperature_2m": [20.0] * len(times),
                "relative_humidity_2m": [40] * len(times),
                "shortwave_radiation": [0.0] * len(times),
            },
        }
        self.content = json.dumps(body).encode("utf-8")
        self.url = "https://example.invalid/archive"

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.content)


class FakeApi:
    """Zählt Aufrufe; kann ab einem bestimmten Aufruf einen Fehler auslösen."""

    def __init__(self, fail_on_call: int | None = None):
        self.calls = 0
        self.fail_on_call = fail_on_call

    def __call__(self, url, params, timeout):
        self.calls += 1
        if self.fail_on_call == self.calls:
            raise ConnectionError("simulierter Netzwerkabbruch")
        return FakeResponse(params)


def fetch(root: Path, start: str, end: str, api: FakeApi | None = None) -> dict:
    return fetch_weather_history(
        SITE, root=root, local_start=start, local_end=end,
        http_get=api or FakeApi(), pause_seconds=0,
    )


def synthetic_history(start: str, end: str) -> pd.DataFrame:
    """Gültige Historie für einen lokalen Zeitraum (direkt als DataFrame)."""
    utc_start, utc_end = local_window_utc(SITE, start, end)
    stamps = pd.date_range(utc_start, utc_end, freq="h", inclusive="left")
    return pd.DataFrame({
        "site_id": SITE, "timestamp": stamps,
        "air_temperature": 15.0, "relative_humidity": 50.0, "shortwave_radiation": 100.0,
    })


def expect_error(function, *args, error=ValueError, **kwargs) -> str:
    try:
        function(*args, **kwargs)
    except error as raised:
        return str(raised)
    raise AssertionError(f"{function.__name__} hätte {error.__name__} auslösen müssen")


# Kleiner Testzeitraum vor dem Korpus, inklusive Schaltjahr 2012.
START, END = "2011-01-01 00:00:00", "2013-01-01 00:00:00"


# --- 1-4: Zeitlogik, Zuschneiden, Zusammenführen -------------------------------

def test_01_utc_window_from_local_period():
    start, end = local_window_utc(SITE, "1986-01-01 00:00:00", "2016-01-01 00:00:00")
    assert str(start) == "1986-01-01 07:00:00+00:00"
    assert str(end - pd.Timedelta(hours=1)) == "2016-01-01 06:00:00+00:00"  # letzte Stunde
    assert expected_hours(start, end) == 262_968
    assert len(history_years("1986-01-01 00:00:00", "2016-01-01 00:00:00")) == 30


def test_02_year_boundaries_and_leap_years():
    s2012, e2012 = year_window_utc(SITE, 2012)
    s2013, e2013 = year_window_utc(SITE, 2013)
    assert expected_hours(s2012, e2012) == 8_784  # Schaltjahr
    assert expected_hours(s2013, e2013) == 8_760
    assert e2012 == s2013                          # lückenlos aneinander
    params = expected_params(SITE, 2012)
    assert (params["start_date"], params["end_date"]) == ("2012-01-01", "2013-01-01")


def test_03_cropping_removes_extra_utc_hours():
    with TemporaryDirectory() as temp:
        fetch(Path(temp), "2013-01-01 00:00:00", "2014-01-01 00:00:00")
        raw = json.loads((Path(temp) / SITE / "2013" / RAW_FILE).read_text())
        assert len(raw["hourly"]["time"]) == 366 * 24  # Archiv bleibt unverändert
        history, _ = read_weather_history(
            SITE, Path(temp) / SITE,
            local_start="2013-01-01 00:00:00", local_end="2014-01-01 00:00:00",
        )
        assert len(history) == 8_760
        assert str(history["timestamp"].min()) == "2013-01-01 07:00:00+00:00"
        assert str(history["timestamp"].max()) == "2014-01-01 06:00:00+00:00"


def test_04_merge_multiple_year_archives():
    with TemporaryDirectory() as temp:
        fetch(Path(temp), START, END)
        history, archives = read_weather_history(
            SITE, Path(temp) / SITE, local_start=START, local_end=END
        )
        assert [a["year"] for a in archives] == [2011, 2012]
        assert len(history) == 8_760 + 8_784
        assert history["timestamp"].is_monotonic_increasing
        summary = validate_weather_history(
            history, site_id=SITE, local_start=START, local_end=END, archives=archives
        )
        assert all(summary["checks"].values())
        # Zusammenfassung muss für den Qualitätsbericht JSON-serialisierbar sein
        assert all(type(v) is bool for v in summary["checks"].values())
        json.dumps(summary)


# --- 5-9: Abbruch bei Qualitätsverstößen -------------------------------------

def test_05_gap_in_hour_grid():
    history = synthetic_history(START, END).drop(index=100)
    message = expect_error(validate_weather_history, history, site_id=SITE,
                           local_start=START, local_end=END)
    assert "complete_hour_grid" in message


def test_06_duplicate_timestamps_even_if_count_matches():
    history = synthetic_history(START, END)
    # Eine Stunde fehlt, eine andere ist doppelt: Zeilenzahl bleibt korrekt.
    history = pd.concat([history.drop(index=100), history.iloc[[200]]], ignore_index=True)
    assert len(history) == 8_760 + 8_784
    message = expect_error(validate_weather_history, history, site_id=SITE,
                           local_start=START, local_end=END)
    assert "no_duplicates" in message and "complete_hour_grid" in message


def test_07_missing_weather_values():
    history = synthetic_history(START, END)
    history.loc[5, "air_temperature"] = float("nan")
    message = expect_error(validate_weather_history, history, site_id=SITE,
                           local_start=START, local_end=END)
    assert "no_missing_values" in message


def test_08_invalid_value_ranges():
    history = synthetic_history(START, END)
    history.loc[5, "relative_humidity"] = 101.0
    history.loc[6, "shortwave_radiation"] = -1.0
    history.loc[7, "air_temperature"] = float("inf")
    message = expect_error(validate_weather_history, history, site_id=SITE,
                           local_start=START, local_end=END)
    for check in ("humidity_0_to_100", "radiation_non_negative", "finite_values"):
        assert check in message, check


def test_09_overlap_with_corpus_period():
    # Ein Zeitraum bis 2017 reicht in den Korpuszeitraum (ab 2016) hinein.
    start, end = "2015-01-01 00:00:00", "2017-01-01 00:00:00"
    message = expect_error(validate_weather_history, synthetic_history(start, end),
                           site_id=SITE, local_start=start, local_end=end)
    assert "no_overlap_with_corpus" in message


# --- 10-14: Archivprüfung und Wiederanlauf -----------------------------------

def test_10_wrong_sha256_aborts_and_is_not_overwritten():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        fetch(root, START, END)
        raw_path = root / SITE / "2011" / RAW_FILE
        raw_path.write_bytes(raw_path.read_bytes() + b" ")
        tampered = raw_path.read_bytes()
        assert "SHA-256" in expect_error(read_weather_history, SITE, root / SITE,
                                         local_start=START, local_end=END)
        assert "SHA-256" in expect_error(fetch, root, START, END, error=ArchiveError)
        assert raw_path.read_bytes() == tampered  # nicht stillschweigend überschrieben


def test_11_inconsistent_request_parameters():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        fetch(root, START, END)
        metadata_path = root / SITE / "2012" / METADATA_FILE
        metadata = json.loads(metadata_path.read_text())
        metadata["params"]["models"] = "best_match"
        metadata_path.write_text(json.dumps(metadata))
        assert "Abrufparameter" in expect_error(read_weather_history, SITE, root / SITE,
                                                local_start=START, local_end=END)
        assert "Abrufparameter" in expect_error(fetch, root, START, END, error=ArchiveError)


def test_12_missing_or_incomplete_year_archives():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        fetch(root, START, END)
        (root / SITE / "2012" / METADATA_FILE).unlink()   # unvollständig
        assert "unvollständig" in expect_error(fetch, root, START, END, error=ArchiveError)
        assert (root / SITE / "2012" / RAW_FILE).exists()  # nicht überschrieben
        shutil.rmtree(root / SITE / "2012")                 # fehlt ganz
        assert "fehlen" in expect_error(read_weather_history, SITE, root / SITE,
                                        local_start=START, local_end=END)


def test_13_resume_skips_verified_years():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        api = FakeApi()
        assert fetch(root, START, END, api)["fetched"] == [2011, 2012]
        assert api.calls == 2
        second = fetch(root, START, END, api)
        assert second["skipped"] == [2011, 2012] and api.calls == 2  # kein neuer Aufruf
        shutil.rmtree(root / SITE / "2011")
        assert fetch(root, START, END, api)["fetched"] == [2011]
        assert api.calls == 3


def test_14_interrupted_fetch_leaves_no_partial_archive():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        expect_error(fetch, root, START, END, FakeApi(fail_on_call=2), error=ConnectionError)
        published = sorted(p.name for p in (root / SITE).iterdir())
        assert published == ["2011"], published  # kein halbes Jahr 2012
        assert fetch(root, START, END)["fetched"] == [2012]  # Wiederanlauf


ALL_TESTS = [obj for name, obj in dict(globals()).items() if name.startswith("test_")]


def run() -> int:
    for test in ALL_TESTS:
        test()
        print("OK:", test.__name__)
    return len(ALL_TESTS)


if __name__ == "__main__":
    print(f"{run()} Tests erfolgreich")
