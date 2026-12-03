"""Validierung der Wetterhistorie (Regeln H1-H12).

Alle Prüfungen werden ausgewertet; bei mindestens einem Verstoß folgt ein
Abbruch mit allen Fehlermeldungen (Fail-Fast vor dem Laden). Werte werden
nie korrigiert, aufgefüllt oder entfernt.
"""

import numpy as np
import pandas as pd

from src.config import (
    HISTORY_LOCAL_END,
    HISTORY_LOCAL_START,
    expected_hours,
    history_years,
    local_window_utc,
    study_window_utc,
)
from src.validation.quality import validate_weather

COLUMNS = ["site_id", "timestamp", "air_temperature", "relative_humidity", "shortwave_radiation"]
VARIABLES = COLUMNS[2:]


def validate_weather_history(
    history: pd.DataFrame,
    *,
    site_id: str,
    local_start: str = HISTORY_LOCAL_START,
    local_end: str = HISTORY_LOCAL_END,
    archives: list[dict] | None = None,
) -> dict:
    """Prüft die Historie eines Standorts und liefert eine Zusammenfassung.

    archives: geprüfte Jahresarchive aus read_weather_history. Fehlt die
    Angabe (z. B. im Loader), entfällt nur die Archiv-Vollständigkeitsprüfung.
    """
    missing_columns = set(COLUMNS) - set(history.columns)
    if missing_columns:
        raise ValueError(f"weather_history: fehlende Spalten {sorted(missing_columns)}")
    if history.empty:
        raise ValueError("weather_history: leerer Datensatz")

    start, end = local_window_utc(site_id, local_start, local_end)
    years = history_years(local_start, local_end)
    corpus_start, _ = study_window_utc(site_id)
    checks: dict[str, bool] = {}

    # H1-H3 Archivintegrität, Herkunft, Vollständigkeit: werden je Jahr in
    # verify_year_archive geprüft; hier nur noch die Anzahl der Jahre.
    if archives is not None:
        checks["archive_completeness"] = (
            sorted(a["year"] for a in archives) == years
            and all(a.get("sha256") for a in archives)
        )

    # H4 Datentypen: UTC-Zeitstempel, numerische und endliche Werte
    utc_ok = (
        isinstance(history["timestamp"].dtype, pd.DatetimeTZDtype)
        and str(history["timestamp"].dt.tz) == "UTC"
    )
    checks["utc_timestamps"] = utc_ok
    numeric_ok = all(pd.api.types.is_numeric_dtype(history[c]) for c in VARIABLES)
    checks["numeric_types"] = numeric_ok
    infinite = (
        int(np.isinf(history[VARIABLES].to_numpy(dtype=float)).sum()) if numeric_ok else -1
    )
    checks["finite_values"] = infinite == 0
    if not (utc_ok and numeric_ok):
        raise ValueError(f"weather_history: ungültige Datentypen {checks}")

    # H5 Referenzielle Zuordnung zum Standort
    sites = sorted(history["site_id"].dropna().unique())
    checks["site_reference"] = sites == [site_id] and history["site_id"].notna().all()

    # H6-H9 Bestehende Wetterprüfung wiederverwenden (Q5/Q7):
    # fehlende Werte, Duplikate, Stundenabstände, Wertebereiche
    basic = validate_weather(history)
    missing_values = {c: int(basic["missing_values"][c]) for c in VARIABLES}
    checks["no_missing_values"] = sum(missing_values.values()) == 0
    checks["no_duplicates"] = basic["duplicates"] == 0
    checks["humidity_0_to_100"] = basic["invalid_humidity"] == 0
    checks["radiation_non_negative"] = basic["negative_radiation"] == 0

    # H10 Vollständiges Stundenraster als Mengenvergleich: Eine fehlende und
    # eine doppelte Stunde würden sich bei einem reinen Zeilenzähler aufheben.
    expected_index = pd.date_range(start, end, freq="h", inclusive="left")
    actual_index = pd.DatetimeIndex(history["timestamp"].unique())
    missing_hours = expected_index.difference(actual_index)
    unexpected_hours = actual_index.difference(expected_index)
    hours = expected_hours(start, end)
    checks["complete_hour_grid"] = (
        len(missing_hours) == 0 and len(unexpected_hours) == 0
        and basic["invalid_intervals"] == 0 and len(history) == hours
    )

    # H11 Zeitliche Trennung vom Korpuszeitraum (Tabelle weather)
    checks["no_overlap_with_corpus"] = (
        end <= corpus_start and history["timestamp"].max() < corpus_start
    )

    # Einheitlich Python-bool (pandas/numpy liefern teils numpy.bool_,
    # das sich nicht als JSON in den Qualitätsbericht schreiben lässt).
    checks = {name: bool(ok) for name, ok in checks.items()}
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise ValueError(
            f"Wetterhistorie {site_id}: Prüfungen fehlgeschlagen {failed}; "
            f"fehlende Stunden={len(missing_hours)}, unerwartete Stunden={len(unexpected_hours)}, "
            f"Duplikate={basic['duplicates']}, fehlende Werte={missing_values}, "
            f"unendliche Werte={infinite}, ungültige Luftfeuchte={basic['invalid_humidity']}, "
            f"negative Strahlung={basic['negative_radiation']}, "
            f"Ende={history['timestamp'].max()} / Korpusbeginn={corpus_start}"
        )

    return {
        "site_id": site_id,
        "local_period": {"start": local_start, "end_exclusive": local_end},
        "utc_period": {
            "start": start.isoformat(),
            "last_timestamp": (end - pd.Timedelta(hours=1)).isoformat(),
            "end_exclusive": end.isoformat(),
        },
        "years": len(years),
        "expected_hours": hours,
        "actual_hours": int(len(history)),
        "missing_values": missing_values,
        "duplicates": int(basic["duplicates"]),
        "missing_hours": int(len(missing_hours)),
        "unexpected_hours": int(len(unexpected_hours)),
        "min": {c: float(history[c].min()) for c in VARIABLES},
        "max": {c: float(history[c].max()) for c in VARIABLES},
        "corpus_start_utc": corpus_start.isoformat(),
        "checks": checks,
    }
