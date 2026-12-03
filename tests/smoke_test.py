"""Kleiner Integrations-/Abbruchtest mit 1 synthetischen Fox-Gebäude.

Aufruf im Projektroot: python -m tests.smoke_test
Die Dateien werden in einem temporären Verzeichnis erstellt.
Teil 2 prüft die Erweiterung um eine synthetische 30-Jahres-Wetterhistorie.
"""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pandas as pd

from src.config import (
    HISTORY_LOCAL_END,
    HISTORY_LOCAL_START,
    expected_hours,
    local_window_utc,
    study_window_utc,
    EXPECTED_HOURS,
)
from src.load.export import export_parquet
from src.load.pipeline import rebuild_database


def main():
    start, end = study_window_utc("Fox")
    timestamps = pd.date_range(start, end, freq="h")
    assert len(timestamps) == EXPECTED_HOURS

    sites = pd.DataFrame({
        "site_id": ["Fox"], "lat": [33.424425], "long": [-111.92814],
        "timezone": ["US/Mountain"]  # wird bewusst ignoriert
    })
    buildings = pd.DataFrame({
        "building_id": ["Fox_test_1"], "site_id": ["Fox"],
        "primaryspaceusage": ["Office"], "sqm": [100.0]
    })
    energy = pd.DataFrame({
        "building_id": ["Fox_test_1"] * len(timestamps),
        "timestamp": timestamps,
        "consumption": [1.5] * (len(timestamps) - 1) + [float("nan")]
    })
    weather = pd.DataFrame({
        "site_id": ["Fox"] * len(timestamps), "timestamp": timestamps,
        "air_temperature": [10.0] * len(timestamps),
        "relative_humidity": [40.0] * len(timestamps),
        "shortwave_radiation": [0.0] * len(timestamps)
    })

    with TemporaryDirectory() as temp:
        target = Path(temp) / "corpus" / "energy.duckdb"
        result = rebuild_database(sites, buildings, energy, weather, target_path=target)
        assert result == {"site": 1, "building": 1, "energy": 17544, "weather": 17544}
        with duckdb.connect(str(target), read_only=True) as con:
            con.execute("SET TimeZone='UTC'")
            before = con.execute("SELECT COUNT(*), COUNT(consumption) FROM energy").fetchone()
        assert before == (17544, 17543), before

        bad_buildings = buildings.copy()
        bad_buildings.loc[0, "sqm"] = 0  # Validierung muss abbrechen
        try:
            rebuild_database(sites, bad_buildings, energy, weather, target_path=target)
        except ValueError:
            pass
        else:
            raise AssertionError("Ungültige Gebäudefläche wurde akzeptiert")

        with duckdb.connect(str(target), read_only=True) as con:
            after = con.execute("SELECT COUNT(*), COUNT(consumption) FROM energy").fetchone()
        assert after == before, "Die veröffentlichte DB wurde bei Fehler verändert"
        assert not list(target.parent.glob("*.building.duckdb")), "Stagingdatei übrig"
        print("OK: Neuaufbau erfolgreich; Abbruch erhält alte DB und entfernt Staging")

    weather_history_part(sites, buildings, energy, weather)
    weather_forecast_part(sites, buildings, energy)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def weather_history_part(sites, buildings, energy, weather):
    """Neuaufbau mit synthetischer 30-Jahres-Historie (Abschnitt 10.2)."""
    start, end = local_window_utc("Fox", HISTORY_LOCAL_START, HISTORY_LOCAL_END)
    stamps = pd.date_range(start, end, freq="h", inclusive="left")
    hours = expected_hours(start, end)
    assert len(stamps) == hours == 262_968
    history = pd.DataFrame({
        "site_id": "Fox", "timestamp": stamps,
        "air_temperature": 15.0, "relative_humidity": 50.0, "shortwave_radiation": 100.0,
    })

    with TemporaryDirectory() as temp:
        without = Path(temp) / "ohne" / "energy.duckdb"
        target = Path(temp) / "mit" / "energy.duckdb"
        rebuild_database(sites, buildings, energy, weather, target_path=without)
        counts = rebuild_database(
            sites, buildings, energy, weather, target_path=target, weather_history=history
        )
        assert counts["weather_history"] == hours, counts

        with duckdb.connect(str(target), read_only=True) as con:
            con.execute("SET TimeZone='UTC'")
            schema = con.execute("""
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_name = 'weather_history' ORDER BY ordinal_position
            """).fetchall()
            constraints = {
                row[0] for row in con.execute("""
                    SELECT constraint_type FROM duckdb_constraints()
                    WHERE table_name = 'weather_history'
                """).fetchall()
            }
            # Vergleich in SQL (keine Rückgabe von TIMESTAMPTZ nach Python nötig)
            overlapping = con.execute(
                "SELECT COUNT(*) FROM weather_history WHERE timestamp >= CAST(? AS TIMESTAMPTZ)",
                [study_window_utc("Fox")[0].isoformat()],
            ).fetchone()[0]
        assert schema == [
            ("site_id", "VARCHAR", "NO"),
            ("timestamp", "TIMESTAMP WITH TIME ZONE", "NO"),
            ("air_temperature", "DOUBLE", "NO"),
            ("relative_humidity", "DOUBLE", "NO"),
            ("shortwave_radiation", "DOUBLE", "NO"),
        ], schema
        assert {"PRIMARY KEY", "FOREIGN KEY"} <= constraints, constraints
        assert overlapping == 0, overlapping

        # Bestehende Korpuserstellung unverändert: Export mit und ohne
        # Historie muss byte-identisch sein.
        export_without = export_parquet(without)
        export_with = export_parquet(target)
        assert export_with["sha256"] == export_without["sha256"]
        assert sha256(Path(export_with["path"])) == sha256(Path(export_without["path"]))

        # Fehler in der Historie: veröffentlichte DB bleibt unverändert.
        before = sha256(target)
        bad_history = history.copy()
        bad_history.loc[10, "relative_humidity"] = 150.0
        try:
            rebuild_database(
                sites, buildings, energy, weather,
                target_path=target, weather_history=bad_history,
            )
        except ValueError:
            pass
        else:
            raise AssertionError("Ungültige Wetterhistorie wurde akzeptiert")
        assert sha256(target) == before, "Veröffentlichte DB wurde bei Fehler verändert"
        assert not list(target.parent.glob("*.building.duckdb")), "Stagingdatei übrig"
        print(
            f"OK: Wetterhistorie {hours} Zeilen, Schema/PK/FK korrekt, Export unverändert, "
            "fehlerhafte Historie lässt veröffentlichte DB unverändert"
        )


def weather_forecast_part(sites, buildings, energy):
    """Neuaufbau mit Ersatzwetterprognosen (synthetische, variable Wetterdaten)."""
    from src.config import FORECAST_PARAMS
    from src.forecast.forecasts import build_forecasts
    from src.validation.weather_forecast import validate_weather_forecasts
    from tests.test_weather_forecast import synthetic_weather

    history = synthetic_weather(HISTORY_LOCAL_START, HISTORY_LOCAL_END, seed=1)
    weather = synthetic_weather("2016-01-01", "2018-01-01", seed=2)
    forecasts, analogs, info = build_forecasts(
        "Fox", history, pd.concat([history, weather], ignore_index=True)
    )
    k = FORECAST_PARAMS["analog"]["n_analogs"]
    validate_weather_forecasts(forecasts, analogs, site_id="Fox", n_analogs=k,
                               cutoff=pd.Timestamp(info["cutoff_utc"]))

    with TemporaryDirectory() as temp:
        without = Path(temp) / "ohne" / "energy.duckdb"
        target = Path(temp) / "mit" / "energy.duckdb"
        rebuild_database(sites, buildings, energy, weather, target_path=without,
                         weather_history=history)
        counts = rebuild_database(sites, buildings, energy, weather, target_path=target,
                                  weather_history=history, weather_forecast=(forecasts, analogs))
        assert counts["weather_forecast"] == 2 * EXPECTED_HOURS, counts
        assert counts["weather_forecast_analogs"] == 731 * k, counts

        with duckdb.connect(str(target), read_only=True) as con:
            columns = con.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name = 'weather_forecast' ORDER BY ordinal_position
            """).fetchall()
            constraints = con.execute("""
                SELECT table_name, constraint_type FROM duckdb_constraints()
                WHERE table_name IN ('weather_forecast', 'weather_forecast_analogs')
                  AND constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
            """).fetchall()
            fallbacks = con.execute(
                "SELECT COUNT(*) FROM weather_forecast WHERE is_fallback").fetchone()[0]
        assert [c[0] for c in columns][:7] == [
            "site_id", "requested_method", "method", "is_fallback",
            "issue_time", "target_time", "horizon_hours"], columns
        assert len(set(constraints)) == 4, constraints   # PK + FK für beide Tabellen
        assert fallbacks == 0

        # Bestehende Korpuserstellung unverändert (Export mit/ohne Prognosen)
        assert export_parquet(target)["sha256"] == export_parquet(without)["sha256"]

        # Finaler Day-Ahead-Korpus; Referenzexport bleibt byte-identisch
        from src.load.day_ahead_export import COLUMN_ROLES, export_day_ahead_corpus
        training = target.parent / "training_corpus.parquet"
        reference_hash = sha256(training)
        day_ahead = export_day_ahead_corpus(target, training)
        assert sha256(training) == reference_hash
        assert day_ahead["rows"] == EXPECTED_HOURS and all(day_ahead["checks"].values())
        assert day_ahead["missing_lag_values"]["consumption_lag_168h"] >= 168   # erste Woche
        columns = pd.read_parquet(day_ahead["path"]).columns
        assert set(columns) == {c for cols in COLUMN_ROLES.values() for c in cols}
        assert {"era5_air_temperature", "analog_air_temperature"} <= set(columns)
        assert "air_temperature" not in columns     # primär/alternativ eindeutig benannt

        # Fehlerhafte Prognose: veröffentlichte DB bleibt unverändert
        before = sha256(target)
        broken = forecasts.copy()
        broken.loc[0, "air_temperature"] = float("nan")
        try:
            rebuild_database(sites, buildings, energy, weather, target_path=target,
                             weather_history=history, weather_forecast=(broken, analogs))
        except ValueError:
            pass
        else:
            raise AssertionError("Fehlerhafte Prognose wurde akzeptiert")
        assert sha256(target) == before, "Veröffentlichte DB wurde bei Fehler verändert"
        assert not list(target.parent.glob("*.building.duckdb")), "Stagingdatei übrig"
        print(
            f"OK: Ersatzprognosen {counts['weather_forecast']} Zeilen + "
            f"{counts['weather_forecast_analogs']} Analoge, PK/FK korrekt, Export unverändert, "
            "fehlerhafte Prognose lässt veröffentlichte DB unverändert"
        )


if __name__ == "__main__":
    main()
