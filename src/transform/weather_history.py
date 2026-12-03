"""Transform: Jahresarchive der Wetterhistorie zu einer Zeitreihe zusammenführen.

Liest ausschließlich archivierte Rohdaten (keine API-Aufrufe). Jede
Jahresdatei wird vor dem Lesen geprüft (Vollständigkeit, SHA-256,
Abrufparameter) und dann auf ihr exaktes UTC-Fenster zugeschnitten.
Duplikate oder Lücken innerhalb der Fenster werden NICHT bereinigt,
sondern anschließend von der Validierung als Fehler gemeldet.
"""

from pathlib import Path

import pandas as pd

from src.config import HISTORY_LOCAL_END, HISTORY_LOCAL_START, history_years
from src.extract.open_meteo_history import (
    RAW_FILE,
    verify_year_archive,
    year_window_utc,
)
from src.transform.weather import transform_weather


def read_weather_history(
    site_id: str,
    history_dir: Path,
    *,
    local_start: str = HISTORY_LOCAL_START,
    local_end: str = HISTORY_LOCAL_END,
) -> tuple[pd.DataFrame, list[dict]]:
    """Gibt die zusammengeführte Historie und die geprüften Archive zurück."""
    history_dir = Path(history_dir)
    years = history_years(local_start, local_end)

    missing = [year for year in years if not (history_dir / str(year)).is_dir()]
    if missing:
        raise ValueError(
            f"Wetterhistorie unvollständig: {len(missing)} von {len(years)} "
            f"Jahresarchiven fehlen ({missing[:5]}{' ...' if len(missing) > 5 else ''}). "
            "Abruf mit 'python -m src.extract.open_meteo_history --site "
            f"{site_id}' nachholen."
        )

    frames, archives = [], []
    for year in years:
        year_dir = history_dir / str(year)
        metadata = verify_year_archive(year_dir, site_id, year)
        frame = transform_weather(year_dir / RAW_FILE)  # bestehende Transformation

        # Die API liefert ganze UTC-Kalendertage; überzählige Stunden an den
        # Jahresgrenzen fallen weg (Fox: 7 h am Anfang, 17 h am Ende).
        start, end = year_window_utc(site_id, year)
        frame = frame.loc[(frame["timestamp"] >= start) & (frame["timestamp"] < end)]

        frames.append(frame)
        archives.append({
            "year": year,
            "path": year_dir / RAW_FILE,
            "sha256": metadata["sha256"],
        })

    history = (
        pd.concat(frames, ignore_index=True)
        .sort_values(["site_id", "timestamp"], kind="stable")
        .reset_index(drop=True)
    )
    return history, archives
