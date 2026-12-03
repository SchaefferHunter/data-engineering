"""Gemeinsame Bausteine der Ersatzwetterprognosen.

Begriffe:
- Prognosezeitpunkt (issue_time): Tag D, 12:00 lokal (in UTC gespeichert).
- Zieltag: D+1, alle 24 lokalen Stunden (Horizont 12-35 h).
- Stichtag (cutoff): erster Prognosezeitpunkt eines Laufs. Die historische
  Referenzbasis enthält nur vollständige lokale Tage VOR dem Stichtag.
  Da alle Prognosezeitpunkte >= Stichtag sind, nutzen Klimatologie,
  Standardisierung und Analogsuche ausschließlich zeitlich zulässige Daten.
"""

import calendar

import numpy as np
import pandas as pd

from src.config import (
    FORECAST_ISSUE_HOUR_LOCAL,
    FORECAST_TARGET_LOCAL_END,
    FORECAST_TARGET_LOCAL_START,
    SITE_CONFIG,
)
from src.validation.weather_history import VARIABLES

HOURS_PER_DAY = 24


def site_timezone(site_id: str) -> str:
    if site_id not in SITE_CONFIG:
        raise ValueError(f"Standort nicht konfiguriert: {site_id!r}")
    return SITE_CONFIG[site_id]["iana_timezone"]


def forecast_schedule(
    site_id: str,
    target_start: str = FORECAST_TARGET_LOCAL_START,
    target_end: str = FORECAST_TARGET_LOCAL_END,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Prognosezeitpunkte und Zielstunden für alle Zieltage [start, end).

    Rückgabe:
    schedule: je Prognose target_date (lokaler Zieltag) und issue_time (UTC)
    targets:  je Zielstunde issue_time, target_time (UTC), horizon_hours, local_hour
    """
    tz = site_timezone(site_id)
    target_dates = pd.date_range(target_start, target_end, freq="D", inclusive="left")
    if target_dates.empty:
        raise ValueError("Keine Zieltage im angegebenen Zeitraum")

    issue_local = target_dates - pd.Timedelta(days=1) + pd.Timedelta(hours=FORECAST_ISSUE_HOUR_LOCAL)
    issue_times = issue_local.tz_localize(tz).tz_convert("UTC")

    rows = []
    for target_date, issue_time in zip(target_dates, issue_times):
        # Bei Sommerzeit hätte ein lokaler Tag 23 oder 25 Stunden. Das ist für
        # diesen Entwicklungsschritt bewusst nicht unterstützt (Fox: keine Sommerzeit).
        midnight = target_date.tz_localize(tz).tz_convert("UTC")
        next_midnight = (target_date + pd.Timedelta(days=1)).tz_localize(tz).tz_convert("UTC")
        if next_midnight - midnight != pd.Timedelta(hours=HOURS_PER_DAY):
            raise ValueError(
                f"Lokaler Tag {target_date.date()} hat nicht 24 Stunden "
                f"(Sommerzeit in {tz}); nicht unterstützt."
            )
        target_times = midnight + pd.to_timedelta(range(HOURS_PER_DAY), unit="h")
        for hour, target_time in enumerate(target_times):
            rows.append((issue_time, target_time, hour))

    targets = pd.DataFrame(rows, columns=["issue_time", "target_time", "local_hour"])
    targets["horizon_hours"] = (
        (targets["target_time"] - targets["issue_time"]) / pd.Timedelta(hours=1)
    ).astype(int)
    schedule = pd.DataFrame({"target_date": target_dates, "issue_time": issue_times})
    return schedule, targets


def reference_basis(
    history: pd.DataFrame, site_id: str, cutoff: pd.Timestamp, archive_years: int
) -> pd.DataFrame:
    """Zeitlich zulässige historische Referenzbasis.

    - nur Stunden vor dem Stichtag (cutoff),
    - nur vollständige lokale Tage (24 Stunden),
    - nur die letzten `archive_years` lokalen Kalenderjahre.
    Ergebnis ist eine lückenlose, chronologische Stundenreihe ab lokal 00:00.
    """
    tz = site_timezone(site_id)
    frame = history.loc[
        (history["site_id"] == site_id) & (history["timestamp"] < cutoff)
    ].sort_values("timestamp")
    local = frame["timestamp"].dt.tz_convert(tz).dt.tz_localize(None)
    frame = frame.assign(local_date=local.dt.normalize(), local_hour=local.dt.hour)

    hours_per_day = frame.groupby("local_date")["timestamp"].transform("size")
    frame = frame.loc[hours_per_day == HOURS_PER_DAY]

    years = frame["local_date"].dt.year
    last_year = int(years.max())
    first_year = last_year - archive_years + 1
    if first_year < int(years.min()):
        raise ValueError(
            f"Archivlänge {archive_years} Jahre nicht verfügbar "
            f"(Referenz {int(years.min())}-{last_year})"
        )
    frame = frame.loc[years >= first_year].reset_index(drop=True)

    steps = frame["timestamp"].diff().dropna()
    if not (steps == pd.Timedelta(hours=1)).all():
        raise ValueError("Referenzbasis ist keine lückenlose Stundenreihe")
    if frame[VARIABLES].isna().any().any():
        raise ValueError("Referenzbasis enthält fehlende Werte")
    return frame


def daily_array(reference: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Lokale Tage und Werte als Array (Tage x 24 Stunden x Variablen)."""
    dates = reference["local_date"].to_numpy(dtype="datetime64[D]")[::HOURS_PER_DAY]
    values = reference[VARIABLES].to_numpy(dtype=float).reshape(-1, HOURS_PER_DAY, len(VARIABLES))
    return dates, values


def seasonal_distance(dates: np.ndarray, anchor) -> np.ndarray:
    """Kalendertage zwischen jedem Datum und dem Monat/Tag des Ankers.

    Der Anker wird ins Jahr des Datums sowie ins Vor- und Folgejahr
    übertragen; der kleinste Abstand zählt (Jahreswechsel: 20.12. und 05.01.
    liegen 16 Tage auseinander). Der 29.02. wird in Nicht-Schaltjahren auf den
    28.02. abgebildet.
    """
    dates = np.asarray(dates, dtype="datetime64[D]")
    anchor = pd.Timestamp(anchor)
    years = dates.astype("datetime64[Y]").astype(int) + 1970
    low, high = int(years.min()) - 1, int(years.max()) + 1

    def anchor_in(year: int) -> np.datetime64:
        day = anchor.day
        if anchor.month == 2 and day == 29 and not calendar.isleap(year):
            day = 28
        return np.datetime64(f"{year:04d}-{anchor.month:02d}-{day:02d}")

    table = np.array([anchor_in(y) for y in range(low, high + 1)], dtype="datetime64[D]")
    distance = None
    for shift in (-1, 0, 1):
        days = np.abs((dates - table[years + shift - low]).astype(int))
        distance = days if distance is None else np.minimum(distance, days)
    return distance


def standardization(reference: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Mittelwert und Standardabweichung je Variable aus der Referenzbasis.

    z = (x - Mittelwert) / Standardabweichung; nur zeitlich zulässige Daten.
    """
    values = reference[VARIABLES].to_numpy(dtype=float)
    mean, std = values.mean(axis=0), values.std(axis=0)
    if (std <= 0).any():
        raise ValueError("Standardabweichung 0: Standardisierung nicht möglich")
    return mean, std
