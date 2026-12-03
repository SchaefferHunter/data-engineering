"""Finaler Day-Ahead-Trainingskorpus (corpus/day_ahead_corpus.parquet).

Baut auf dem unveränderten Referenzexport training_corpus.parquet auf und
ergänzt Prognosezeitpunkt/-horizont, historische Verbrauchsfeatures,
alternative Wetterfeatures (Analog, Klimatologie) sowie Provenienz- und
Qualitätsmerkmale. Gleiches Veröffentlichungsmuster wie export_parquet:
temporäre Datei -> Prüfung -> SHA-256 -> atomarer Ersatz -> Manifest.

Perfect Prog: ERA5 (era5_*) bleibt das primäre Wetterfeature für das
Training. Analog-/Klimatologieprognosen (analog_*, climatology_*) sind
rückwirkend berechnete Ersatzprognosen, keine archivierten operationellen
Vorhersagen, und ersetzen ERA5 im Training nicht.
"""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import duckdb
import pandas as pd

from src.config import FORECAST_ISSUE_HOUR_LOCAL, FORECAST_PARAMS
from src.transform.consumption_features import LAG_HOURS, consumption_lag_features

VARIABLES = ["air_temperature", "relative_humidity", "shortwave_radiation"]
LAG_FEATURES = ["consumption_lag_168h", "consumption_lag_336h", "consumption_mean_4w_same_hour"]
CALENDAR = ["local_hour", "local_weekday", "is_weekend", "is_holiday"]
METADATA = ["primaryspaceusage", "sqm"]
ERA5 = [f"era5_{v}" for v in VARIABLES]
ANALOG = [f"analog_{v}" for v in VARIABLES]
CLIMATOLOGY = [f"climatology_{v}" for v in VARIABLES]

COLUMN_ROLES = {
    "identifier": ["building_id", "site_id", "target_time", "issue_time", "horizon_hours"],
    "building_metadata": METADATA,
    "calendar_feature": CALENDAR,
    "consumption_feature": LAG_FEATURES,
    "primary_weather_feature_perfect_prog": ERA5,
    "alternative_weather_feature": ANALOG + CLIMATOLOGY,
    "target": ["consumption"],
    "quality_metadata": [
        "consumption_lag_count_4w", "primary_weather_source", "analog_observation_source",
        "analog_method_used", "analog_is_fallback", "analog_archive_years", "analog_n_analogs",
        "climatology_archive_years", "split", "has_target", "has_full_consumption_history",
        "is_trainable",
    ],
}
BASE_FEATURES = METADATA + CALENDAR + LAG_FEATURES
FEATURE_SETS = {
    "perfect_prog": {
        "features": BASE_FEATURES + ERA5,
        "description": "Training mit ERA5 als primären Wetterfeatures (Perfect Prog). "
                       "Im Betrieb werden ERA5-Werte durch externe Vorhersagen ersetzt.",
    },
    "alternative_weather_analog": {
        "features": BASE_FEATURES + ANALOG,
        "description": "Wetterbezogene Untersuchungen mit rückwirkend berechneten Analogprognosen.",
    },
    "alternative_weather_climatology": {
        "features": BASE_FEATURES + CLIMATOLOGY,
        "description": "Wetterbezogene Untersuchungen mit Klimatologieprognosen.",
    },
    "weather_independent": {
        "features": BASE_FEATURES,
        "description": "Wetterunabhängiges Training nur mit Verbrauchs-, Kalender- und "
                       "Gebäudemerkmalen.",
    },
}


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def export_day_ahead_corpus(db_path: Path, training_path: Path, *, provenance: dict | None = None) -> dict:
    db_path, training_path = Path(db_path).resolve(), Path(training_path).resolve()
    export_path = db_path.parent / "day_ahead_corpus.parquet"
    manifest_path = db_path.parent / "day_ahead_corpus.manifest.json"
    run_id = uuid4().hex
    temp_path = export_path.parent / f".day_ahead_corpus_{run_id}.tmp.parquet"
    temp_manifest = export_path.parent / f".day_ahead_corpus_{run_id}.tmp.manifest.json"
    training_sha_before = _sha256(training_path)

    try:
        with duckdb.connect(str(db_path), read_only=True) as con:
            con.execute("SET TimeZone = 'UTC'")
            energy = con.execute(
                "SELECT building_id, timestamp, consumption FROM energy").df()
            energy["timestamp"] = pd.to_datetime(energy["timestamp"], utc=True)
            con.register("lag_features", consumption_lag_features(energy))
            training_sql = training_path.as_posix().replace("'", "''")
            temp_sql = temp_path.as_posix().replace("'", "''")
            con.execute(f"""
                COPY (
                    WITH clim AS (
                        SELECT site_id, issue_time, target_time, horizon_hours,
                               air_temperature AS climatology_air_temperature,
                               relative_humidity AS climatology_relative_humidity,
                               shortwave_radiation AS climatology_shortwave_radiation,
                               archive_years AS climatology_archive_years
                        FROM weather_forecast WHERE requested_method = 'climatology'
                    ),
                    analog AS (
                        SELECT site_id, target_time,
                               air_temperature AS analog_air_temperature,
                               relative_humidity AS analog_relative_humidity,
                               shortwave_radiation AS analog_shortwave_radiation,
                               method AS analog_method_used,
                               is_fallback AS analog_is_fallback,
                               archive_years AS analog_archive_years,
                               n_analogs AS analog_n_analogs
                        FROM weather_forecast WHERE requested_method = 'analog'
                    ),
                    joined AS (
                        SELECT
                            t.building_id, t.site_id, t.timestamp AS target_time,
                            c.issue_time, c.horizon_hours,
                            t.primaryspaceusage, t.sqm,
                            t.local_hour, t.local_weekday, t.is_weekend, t.is_holiday,
                            l.consumption_lag_168h, l.consumption_lag_336h,
                            l.consumption_mean_4w_same_hour, l.consumption_lag_count_4w,
                            t.air_temperature AS era5_air_temperature,
                            t.relative_humidity AS era5_relative_humidity,
                            t.shortwave_radiation AS era5_shortwave_radiation,
                            a.analog_air_temperature, a.analog_relative_humidity,
                            a.analog_shortwave_radiation,
                            c.climatology_air_temperature, c.climatology_relative_humidity,
                            c.climatology_shortwave_radiation,
                            t.consumption,
                            'era5_reanalysis' AS primary_weather_source,
                            'era5_simulated_observation' AS analog_observation_source,
                            a.analog_method_used, a.analog_is_fallback,
                            a.analog_archive_years, a.analog_n_analogs,
                            c.climatology_archive_years,
                            t.split,
                            t.consumption IS NOT NULL AS has_target,
                            (l.consumption_lag_168h IS NOT NULL
                             AND l.consumption_lag_336h IS NOT NULL
                             AND l.consumption_mean_4w_same_hour IS NOT NULL)
                                AS has_full_consumption_history
                        FROM read_parquet('{training_sql}') AS t
                        LEFT JOIN lag_features AS l
                          ON l.building_id = t.building_id AND l.timestamp = t.timestamp
                        LEFT JOIN clim AS c
                          ON c.site_id = t.site_id AND c.target_time = t.timestamp
                        LEFT JOIN analog AS a
                          ON a.site_id = t.site_id AND a.target_time = t.timestamp
                    )
                    SELECT *, (has_target AND has_full_consumption_history) AS is_trainable
                    FROM joined
                    ORDER BY building_id, target_time
                )
                TO '{temp_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """)
            summary = _validate(con, temp_path, training_path)
            con.execute("SELECT * FROM read_parquet(?) LIMIT 0", [str(temp_path)])
            columns = [c[0] for c in con.description]

        expected = [c for cols in COLUMN_ROLES.values() for c in cols]
        if sorted(columns) != sorted(expected) or len(columns) != len(expected):
            raise ValueError("day_ahead_corpus: Spalten entsprechen nicht dem Datenwörterbuch")
        if _sha256(training_path) != training_sha_before:
            raise ValueError("Referenzexport training_corpus.parquet wurde verändert")

        checksum = _sha256(temp_path)
        os.replace(temp_path, export_path)
        created_at = datetime.now(timezone.utc)
        manifest = {
            "version": f"{created_at:%Y%m%dT%H%M%SZ}-{checksum[:12]}",
            "created_at_utc": created_at.isoformat(),
            "parquet_file": export_path.name,
            "sha256": checksum,
            "based_on": {"file": training_path.name, "sha256": training_sha_before},
            **summary,
            "columns": columns,
            "column_roles": COLUMN_ROLES,
            "feature_sets": FEATURE_SETS,
            "forecast_parameters": FORECAST_PARAMS,
            "notes": {
                "perfect_prog": "ERA5 des Zieltags ist im historischen Training rückblickend "
                                "bekannt; operativ stehen nur fehlerbehaftete Vorhersagen zur "
                                "Verfügung. Eine Lastprognose-Evaluation mit ERA5-Eingabe ist "
                                "daher keine realitätsgetreue Bewertung der operativen Güte.",
                "substitute_forecasts": "analog_* und climatology_* sind rückwirkend "
                                        "berechnete Ersatzprognosen, keine archivierten "
                                        "operationellen Wettervorhersagen.",
                "analog_observations": "Das Analog-Suchfenster nutzt vergangene ERA5-Werte; "
                                       "dies simuliert zeitnah verfügbare Beobachtungen.",
                "timestamp_semantics": "Verbrauchswerte gelten konservativ für [t, t+1h) und "
                                       "sind erst ab t+1h bekannt.",
                "missing_lags": "Fehlende Verbrauchs-Lags (v. a. erste vier Wochen 2016, "
                                "Messlücken) bleiben leer; keine Imputation. "
                                "is_trainable kennzeichnet die unmittelbar trainierbare Teilmenge.",
                "four_week_mean": "consumption_mean_4w_same_hour wird nur gebildet, wenn alle vier "
                                  "Ursprungswerte (-168/-336/-504/-672 h) vorhanden sind; fehlt "
                                  "einer, bleibt der Wert leer (kein Mittel aus 1-3 Werten). "
                                  "consumption_lag_count_4w zeigt die Anzahl vorhandener Werte.",
            },
            "provenance": provenance or {},
        }
        temp_manifest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                 encoding="utf-8")
        os.replace(temp_manifest, manifest_path)
        return {"path": str(export_path), "manifest_path": str(manifest_path),
                "sha256": checksum, **summary}
    finally:
        temp_path.unlink(missing_ok=True)
        temp_manifest.unlink(missing_ok=True)


def _validate(con, temp_path: Path, training_path: Path) -> dict:
    """Prüfregeln D1-D10 des Day-Ahead-Korpus; Abbruch bei jedem Verstoß."""
    # Views erlauben keine Parameter; nur der selbst erzeugte Pfad wird eingebettet.
    temp_sql = temp_path.as_posix().replace("'", "''")
    con.execute(f"CREATE OR REPLACE TEMP VIEW corpus AS SELECT * FROM read_parquet('{temp_sql}')")
    one = lambda sql, *p: con.execute(sql, list(p)).fetchone()[0]  # noqa: E731
    checks = {}
    rows = one("SELECT COUNT(*) FROM corpus")
    checks["rows_match_reference"] = rows == one(
        "SELECT COUNT(*) FROM read_parquet(?)", str(training_path))
    checks["unique_building_target"] = one(
        "SELECT COUNT(*) FROM (SELECT building_id, target_time FROM corpus "
        "GROUP BY ALL HAVING COUNT(*) > 1)") == 0
    # Prognosezeitpunkt: Vortag 12:00 lokal, Horizont 12-35 h
    checks["issue_time_and_horizon"] = one(f"""
        SELECT COUNT(*) FROM corpus AS c JOIN site AS s ON s.site_id = c.site_id
        WHERE c.issue_time IS NULL
           OR date_part('hour', timezone(s.iana_timezone, c.issue_time)) <> {FORECAST_ISSUE_HOUR_LOCAL}
           OR CAST(timezone(s.iana_timezone, c.target_time) AS DATE)
              - CAST(timezone(s.iana_timezone, c.issue_time) AS DATE) <> 1
           OR c.horizon_hours NOT BETWEEN 12 AND 35""") == 0
    # Zeitliche Verfügbarkeit: Quellintervall [tau-L, tau-L+1h) endet vor/zum Prognosezeitpunkt
    checks["lags_available_at_issue_time"] = all(
        one(f"SELECT COUNT(*) FROM corpus WHERE target_time - INTERVAL {h - 1} HOUR > issue_time") == 0
        for h in LAG_HOURS)
    # Unabhängige SQL-Gegenprobe der pandas-Lags (je Gebäude, exakter Zeitstempel)
    lag_mismatch = 0
    for h in (168, 336):
        lag_mismatch += one(f"""
            SELECT COUNT(*) FROM corpus AS c
            LEFT JOIN energy AS e
              ON e.building_id = c.building_id AND e.timestamp = c.target_time - INTERVAL {h} HOUR
            WHERE c.consumption_lag_{h}h IS DISTINCT FROM e.consumption""")
    lag_mismatch += one("""
        SELECT COUNT(*) FROM corpus AS c
        LEFT JOIN energy e1 ON e1.building_id = c.building_id AND e1.timestamp = c.target_time - INTERVAL 168 HOUR
        LEFT JOIN energy e2 ON e2.building_id = c.building_id AND e2.timestamp = c.target_time - INTERVAL 336 HOUR
        LEFT JOIN energy e3 ON e3.building_id = c.building_id AND e3.timestamp = c.target_time - INTERVAL 504 HOUR
        LEFT JOIN energy e4 ON e4.building_id = c.building_id AND e4.timestamp = c.target_time - INTERVAL 672 HOUR
        WHERE abs(coalesce(c.consumption_mean_4w_same_hour, -1)
                  - coalesce((e1.consumption + e2.consumption + e3.consumption + e4.consumption) / 4, -1)) > 1e-9""")
    checks["lags_match_independent_sql"] = lag_mismatch == 0
    # Primäre Wetterfeatures = ERA5-Tabelle weather; Ersatzprognosen vollständig
    checks["era5_equals_weather_table"] = one("""
        SELECT COUNT(*) FROM corpus AS c LEFT JOIN weather AS w
          ON w.site_id = c.site_id AND w.timestamp = c.target_time
        WHERE c.era5_air_temperature IS DISTINCT FROM w.air_temperature
           OR c.era5_relative_humidity IS DISTINCT FROM w.relative_humidity
           OR c.era5_shortwave_radiation IS DISTINCT FROM w.shortwave_radiation""") == 0
    checks["alternative_weather_complete"] = one(f"""
        SELECT COUNT(*) FROM corpus WHERE {' OR '.join(f'{c} IS NULL' for c in ANALOG + CLIMATOLOGY + ERA5)}
           OR analog_method_used NOT IN ('analog', 'climatology')
           OR analog_is_fallback <> (analog_method_used = 'climatology')""") == 0
    checks["target_matches_energy"] = one("""
        SELECT COUNT(*) FROM corpus AS c LEFT JOIN energy AS e
          ON e.building_id = c.building_id AND e.timestamp = c.target_time
        WHERE c.consumption IS DISTINCT FROM e.consumption""") == 0

    checks = {k: bool(v) for k, v in checks.items()}
    failed = [k for k, v in checks.items() if not v]
    if failed:
        raise ValueError(f"day_ahead_corpus: Prüfungen fehlgeschlagen {failed}")

    missing = {c: int(one(f"SELECT COUNT(*) FROM corpus WHERE {c} IS NULL")) for c in LAG_FEATURES}
    trainable = dict(con.execute(
        "SELECT split, COUNT(*) FILTER (WHERE is_trainable) FROM corpus GROUP BY split ORDER BY split"
    ).fetchall())
    # Exklusive Aufschlüsselung der nicht trainierbaren Zeilen. Anlaufphase:
    # die ersten max(LAG_HOURS) = 672 h nach Korpusbeginn (BDG2 beginnt 2016).
    startup = f"target_time < (SELECT MIN(target_time) FROM corpus) + INTERVAL {max(LAG_HOURS)} HOUR"
    breakdown = con.execute(f"""
        SELECT
            COUNT(*) FILTER (WHERE {startup}),
            COUNT(*) FILTER (WHERE NOT ({startup}) AND NOT has_full_consumption_history AND has_target),
            COUNT(*) FILTER (WHERE NOT ({startup}) AND has_full_consumption_history AND NOT has_target),
            COUNT(*) FILTER (WHERE NOT ({startup}) AND NOT has_full_consumption_history AND NOT has_target),
            COUNT(*) FILTER (WHERE {startup} AND NOT has_target)
        FROM corpus WHERE NOT is_trainable""").fetchone()
    non_trainable = {
        "startup_phase_first_672h": int(breakdown[0]),
        "measurement_gaps_in_lag_sources_only": int(breakdown[1]),
        "missing_target_only": int(breakdown[2]),
        "measurement_gaps_and_missing_target": int(breakdown[3]),
        "startup_rows_also_missing_target": int(breakdown[4]),
    }
    if sum(list(non_trainable.values())[:4]) != one("SELECT COUNT(*) FROM corpus WHERE NOT is_trainable"):
        raise ValueError("day_ahead_corpus: Aufschlüsselung nicht trainierbarer Zeilen unvollständig")
    return {
        "rows": int(rows),
        "missing_lag_values": missing,
        "rows_without_target": int(one("SELECT COUNT(*) FROM corpus WHERE NOT has_target")),
        "rows_without_full_consumption_history": int(
            one("SELECT COUNT(*) FROM corpus WHERE NOT has_full_consumption_history")),
        "trainable_rows": int(one("SELECT COUNT(*) FROM corpus WHERE is_trainable")),
        "trainable_rows_by_split": {k: int(v) for k, v in trainable.items()},
        "non_trainable_breakdown": non_trainable,
        "analog_fallback_rows": int(one("SELECT COUNT(*) FROM corpus WHERE analog_is_fallback")),
        "checks": checks,
    }
