"""Qualitaetsbericht eines bereits erzeugten BDG2-/Open-Meteo-Korpus.

Der Bericht wird aus dem tatsaechlichen DuckDB-Inhalt, der Gebaeudeauswahl
und den Ergebnissen der Wetterpruefung erstellt. Es werden keine Messwerte
geaendert. Die JSON-Datei wird erst nach erfolgreicher Erstellung ersetzt.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import duckdb
import pandas as pd

from src.config import EXPECTED_HOURS


def create_quality_report(
    db_path: Path,
    selection: pd.DataFrame,
    weather_validation: dict,
    weather_coverage: dict,
    export_result: dict,
    *,
    output_path: Path | None = None,
    weather_history: dict | None = None,
    weather_forecast: dict | None = None,
    day_ahead_corpus: dict | None = None,
) -> dict:
    """Erzeugt output/quality_report.json nach einem erfolgreichen Export."""
    db_path = Path(db_path).resolve()
    if output_path is None:
        output_path = db_path.parent.parent / "output" / "quality_report.json"
    output_path = Path(output_path).resolve()

    required = {"building_id", "selected", "completeness_total"}
    if missing := required.difference(selection.columns):
        raise ValueError(f"Gebaeudeauswahl unvollstaendig: {sorted(missing)}")

    selected_count = int(selection["selected"].sum())
    excluded = selection.loc[~selection["selected"], "building_id"].tolist()

    with duckdb.connect(str(db_path), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        site_rows = con.execute("""
            SELECT site_id, iana_timezone, source_utc_offset_hours
            FROM site ORDER BY site_id
        """).fetchall()
        building_count = con.execute("SELECT COUNT(*) FROM building").fetchone()[0]
        (energy_rows, missing_energy, min_utc, max_utc) = con.execute("""
            SELECT COUNT(*), COUNT(*) - COUNT(consumption),
                   MIN(timestamp), MAX(timestamp)
            FROM energy
        """).fetchone()
        weather_rows = con.execute("SELECT COUNT(*) FROM weather").fetchone()[0]
        weather_nulls = con.execute("""
            SELECT COUNT(*) FILTER (
                WHERE air_temperature IS NULL
                   OR relative_humidity IS NULL
                   OR shortwave_radiation IS NULL
            ) FROM weather
        """).fetchone()[0]
        by_building = con.execute("""
            SELECT building_id, COUNT(*) AS hours,
                   COUNT(consumption) AS valid_values,
                   COUNT(*) - COUNT(consumption) AS missing_values,
                   ROUND(100.0 * COUNT(consumption) / COUNT(*), 4)
                       AS completeness_pct
            FROM energy
            GROUP BY building_id
            ORDER BY missing_values DESC, building_id
        """).fetchall()
        # Nullverbrauch je Gebäude: Anzahl, Anzahl zusammenhängender Phasen
        # und längste Phase (gaps and islands). NULL unterbricht eine Phase.
        zero_runs = con.execute("""
            WITH flagged AS (
                SELECT building_id, timestamp,
                       COALESCE(consumption = 0, FALSE) AS is_zero
                FROM energy
            ),
            grouped AS (
                SELECT building_id, is_zero,
                       row_number() OVER (PARTITION BY building_id ORDER BY timestamp)
                     - row_number() OVER (PARTITION BY building_id, is_zero
                                          ORDER BY timestamp) AS island
                FROM flagged
            ),
            runs AS (
                SELECT building_id, island, COUNT(*) AS run_hours
                FROM grouped
                WHERE is_zero
                GROUP BY building_id, island
            )
            SELECT building_id,
                   CAST(SUM(run_hours) AS BIGINT) AS zero_values,
                   CAST(COUNT(*) AS BIGINT) AS zero_runs,
                   CAST(MAX(run_hours) AS BIGINT) AS longest_zero_run_hours
            FROM runs
            GROUP BY building_id
            ORDER BY zero_values DESC, building_id
        """).fetchall()

    if not site_rows or len(site_rows) != 1:
        raise ValueError("Dieser Bericht unterstuetzt einen Standort pro Lauf.")
    if building_count != selected_count or len(by_building) != selected_count:
        raise ValueError("Gebaeudeanzahl weicht von der Selektion ab.")
    if energy_rows != selected_count * EXPECTED_HOURS:
        raise ValueError("Stromdatensaetze entsprechen nicht dem erwarteten Stundenraster.")
    if any(hours != EXPECTED_HOURS for _, hours, *_ in by_building):
        raise ValueError("Mindestens ein Gebaeude hat eine unvollstaendige Stundenachse.")
    if weather_rows != EXPECTED_HOURS or weather_nulls:
        raise ValueError("Wetter-Zeitachse oder Wetterwerte sind unvollstaendig.")
    if int(export_result["rows"]) != energy_rows:
        raise ValueError("Parquet- und DuckDB-Zeilenanzahl unterscheiden sich.")
    if int(export_result["missing_consumption"]) != missing_energy:
        raise ValueError("Parquet und DuckDB haben unterschiedliche Verbrauchsluecken.")
    if sum(export_result["split_counts"].values()) != energy_rows:
        raise ValueError("Die Train/Test-Zeilenzahlen sind unplausibel.")

    building_details = [
        {
            "building_id": building_id,
            "hours": int(hours),
            "valid_values": int(valid),
            "missing_values": int(missing),
            "completeness_percent": float(pct),
        }
        for building_id, hours, valid, missing, pct in by_building
    ]
    top_five_missing = sum(b["missing_values"] for b in building_details[:5])

    zero_details = [
        {
            "building_id": building_id,
            "zero_values": int(zeros),
            "zero_runs": int(runs),
            "longest_zero_run_hours": int(longest),
        }
        for building_id, zeros, runs, longest in zero_runs
    ]
    zero_total = sum(z["zero_values"] for z in zero_details)
    # Ab 24 h ununterbrochenem Nullverbrauch ist ein Messausfall wahrscheinlicher
    # als echter Stillstand. Die Werte werden nur gekennzeichnet, nicht geändert.
    long_zero_threshold = 24
    long_zero_buildings = [
        z["building_id"] for z in zero_details
        if z["longest_zero_run_hours"] >= long_zero_threshold
    ]
    site_id, iana_zone, source_offset = site_rows[0]

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "site_id": site_id,
        "time_assumption": {
            "source_utc_offset_hours": int(source_offset),
            "calendar_iana_timezone": iana_zone,
        },
        "selection": {
            "criteria": {"completeness_total_min": 0.95, "completeness_per_year_min": 0.90},
            "candidate_buildings": int(len(selection)),
            "selected_buildings": selected_count,
            "excluded_buildings": len(excluded),
            "excluded_building_ids": excluded,
        },
        "electricity": {
            "rows": int(energy_rows),
            "expected_hours_per_building": int(EXPECTED_HOURS),
            "missing_consumption": int(missing_energy),
            "completeness_percent": round(100 * (energy_rows - missing_energy) / energy_rows, 4),
            "first_timestamp_utc": min_utc.isoformat(),
            "last_timestamp_utc": max_utc.isoformat(),
            "five_buildings_with_most_missing_values": building_details[:5],
            "missing_values_in_five_weakest_buildings": int(top_five_missing),
            "share_of_all_missing_percent": round(100 * top_five_missing / missing_energy, 2)
            if missing_energy else 0.0,
            "all_selected_buildings": building_details,
        },
        "zero_consumption": {
            "zero_values": int(zero_total),
            "share_of_rows_percent": round(100 * zero_total / energy_rows, 4),
            "buildings_with_zero_values": len(zero_details),
            "long_zero_run_threshold_hours": long_zero_threshold,
            "buildings_with_long_zero_runs": len(long_zero_buildings),
            "building_ids_with_long_zero_runs": long_zero_buildings,
            "five_buildings_with_most_zero_values": zero_details[:5],
            "handling": "unveraendert im Korpus; nur dokumentiert, keine Korrektur",
            "all_buildings_with_zero_values": zero_details,
        },
        "weather": {
            "raw_archive_rows": int(weather_validation["rows"]),
            "rows_in_database": int(weather_rows),
            "missing_complete_weather_records_in_database": int(weather_nulls),
            "raw_duplicates": int(weather_validation["duplicates"]),
            "raw_invalid_hourly_intervals": int(weather_validation["invalid_intervals"]),
            "raw_invalid_humidity": int(weather_validation["invalid_humidity"]),
            "raw_negative_radiation": int(weather_validation["negative_radiation"]),
            "raw_missing_values": {
                key: int(value) for key, value in weather_validation["missing_values"].items()
            },
            "coverage_checked": True,
        },
        "release": {
            "parquet_path": export_result["path"],
            "manifest_path": export_result["manifest_path"],
            "parquet_sha256": export_result["sha256"],
            "split_counts": export_result["split_counts"],
        },
    }

    # Die erwartete Abdeckung wurde bereits vor dem Datenbankaufbau validiert.
    # Die beiden Fehlerzaehler werden trotzdem im Bericht dokumentiert.
    for key in ("missing_timestamps", "unexpected_timestamps"):
        value = weather_coverage[key]
        report["weather"][key] = len(value) if isinstance(value, (list, tuple, set)) else int(value)

    if weather_history is not None:
        # Zeilenzahl zusätzlich aus der veröffentlichten Datenbank bestätigen.
        with duckdb.connect(str(db_path), read_only=True) as con:
            history_rows = con.execute("SELECT COUNT(*) FROM weather_history").fetchone()[0]
        if history_rows != weather_history["expected_hours"]:
            raise ValueError("weather_history: Zeilenzahl in der Datenbank weicht ab.")
        report["weather_history"] = {
            "source": "Open-Meteo Archive-API",
            "weather_model": "ERA5 (Reanalyse, keine historische Vorhersage)",
            "rows_in_database": int(history_rows),
            **weather_history,
        }

    if weather_forecast is not None:
        with duckdb.connect(str(db_path), read_only=True) as con:
            forecast_rows = con.execute("SELECT COUNT(*) FROM weather_forecast").fetchone()[0]
            analog_rows = con.execute("SELECT COUNT(*) FROM weather_forecast_analogs").fetchone()[0]
        if forecast_rows != sum(weather_forecast["rows"].values()) or (
            analog_rows != weather_forecast["analog_rows"]
        ):
            raise ValueError("weather_forecast: Zeilenzahl in der Datenbank weicht ab.")
        report["weather_forecast"] = {
            "purpose": "Ersatzwetterprognosen; bewertet wird nur die Wetterqualität, "
                       "keine Lastprognose",
            "observation_note": "Vergangene ERA5-Werte simulieren zeitnah verfügbare "
                                "Beobachtungen; ERA5 ist operativ nicht sofort verfügbar.",
            "rows_in_database": int(forecast_rows),
            "analog_rows_in_database": int(analog_rows),
            **weather_forecast,
        }

    if day_ahead_corpus is not None:
        if int(day_ahead_corpus["rows"]) != energy_rows:
            raise ValueError("day_ahead_corpus: Zeilenzahl weicht vom Stromverbrauch ab.")
        report["day_ahead_corpus"] = {
            "parquet_path": day_ahead_corpus["path"],
            "manifest_path": day_ahead_corpus["manifest_path"],
            "parquet_sha256": day_ahead_corpus["sha256"],
            "perfect_prog_note": "era5_* sind die primären Wetterfeatures; analog_*/climatology_* "
                                 "sind rückwirkend berechnete Ersatzprognosen.",
            **{k: v for k, v in day_ahead_corpus.items()
               if k not in ("path", "manifest_path", "sha256")},
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_name(f".{output_path.stem}.{uuid4().hex}.tmp.json")
    try:
        temp_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, output_path)
    finally:
        temp_path.unlink(missing_ok=True)

    return {
        "path": str(output_path),
        "selected_buildings": selected_count,
        "completeness_percent": report["electricity"]["completeness_percent"],
        "missing_consumption": int(missing_energy),
        "weakest_building": building_details[0]["building_id"],
        "zero_values": int(zero_total),
        "buildings_with_long_zero_runs": len(long_zero_buildings),
        "weather_history_rows": (
            report["weather_history"]["rows_in_database"] if weather_history else None
        ),
        "weather_forecast_rows": (
            report["weather_forecast"]["rows_in_database"] if weather_forecast else None
        ),
        "day_ahead_trainable_rows": (
            day_ahead_corpus["trainable_rows"] if day_ahead_corpus else None
        ),
    }
