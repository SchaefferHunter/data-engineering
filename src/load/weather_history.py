"""Load: Wetterhistorie in die Tabelle weather_history laden.

Vor dem INSERT werden alle Prüfregeln der Historie erneut angewendet
(Schutz auch bei direktem Aufruf von rebuild_database). Schlüssel,
Pflichtwerte und Fremdschlüssel prüft zusätzlich insert_frame.
"""

from pathlib import Path

import pandas as pd

from src.load.common import insert_frame, require_utc
from src.validation.weather_history import COLUMNS, VARIABLES, validate_weather_history


def load_weather_history(db_path: Path, history: pd.DataFrame) -> None:
    missing = set(COLUMNS) - set(history.columns)
    if missing:
        raise ValueError(f"weather_history: fehlende Spalten {sorted(missing)}")
    require_utc(history)
    df = history[COLUMNS].copy()
    for column in VARIABLES:
        # Gleiche Datentypen wie Tabelle weather (DOUBLE)
        df[column] = pd.to_numeric(df[column], errors="raise").astype("float64")

    for site_id in sorted(df["site_id"].dropna().unique()):
        validate_weather_history(df.loc[df["site_id"] == site_id], site_id=site_id)

    insert_frame(
        db_path, "weather_history", df,
        columns=COLUMNS,
        keys=["site_id", "timestamp"],
        non_null=COLUMNS,
        references={"site_id": ("site", "site_id")},
    )
