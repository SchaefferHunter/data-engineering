"""Explizite BDG2-Zeitannahmen für die beiden Pilotstandorte.

BDG2 liefert naive Stundenlabels. Der *Quellversatz* ist NICHT dasselbe
wie die standortbezogene IANA-Zeitzone für spätere Kalendermerkmale.
"""

import pandas as pd

SITE_CONFIG = {
    "Fox": {
        "source_utc_offset_hours": -7,       # angenommene feste Quellzeit
        "iana_timezone": "America/Phoenix", # lokale Kalendermerkmale
        # Koordinaten der Open-Meteo-Abrufe; identisch zum archivierten
        # Korpus-Wetterabruf (data/raw/open_meteo/Fox/*.metadata.json).
        "latitude": 33.424425,
        "longitude": -111.92814,
    },
    "Hog": {
        "source_utc_offset_hours": -6,       # Arbeitshypothese: feste CST-Zeit
        "iana_timezone": "America/Chicago",
    },
}

LOCAL_START = "2016-01-01 00:00:00"
LOCAL_END = "2017-12-31 23:00:00"
EXPECTED_HOURS = 17_544


def study_window_utc(site_id: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Inklusive UTC-Grenzen des BDG2-Untersuchungszeitraums."""
    if site_id not in SITE_CONFIG:
        raise ValueError(f"Keine Quellzeit-Konfiguration für Standort {site_id!r}")
    offset = SITE_CONFIG[site_id]["source_utc_offset_hours"]
    # Die naiven Quell-Labels werden als Zeit auf einer festen Offset-Uhr
    # interpretiert: UTC = lokale Quellzeit - Offset.
    start = pd.Timestamp(LOCAL_START, tz="UTC") - pd.Timedelta(hours=offset)
    end = pd.Timestamp(LOCAL_END, tz="UTC") - pd.Timedelta(hours=offset)
    assert len(pd.date_range(start, end, freq="h")) == EXPECTED_HOURS
    return start, end


# ---------------------------------------------------------------------------
# Historischer Wetter-Referenzzeitraum (ERA5) für spätere Ersatzwetterverfahren.
# Lokale Kalenderzeit des Standorts, halboffen: [Beginn, Ende).
# 30 Jahre in Anlehnung an die Dauer klimatologischer Normalperioden
# (WMO-No. 1203); endet unmittelbar vor dem Korpuszeitraum 2016-2017.
# Muss auf ganzen Kalenderjahren liegen (ein Archiv je Jahr).
HISTORY_LOCAL_START = "1986-01-01 00:00:00"
HISTORY_LOCAL_END = "2016-01-01 00:00:00"   # exklusiv


def local_window_utc(
    site_id: str, local_start: str, local_end: str
) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Halboffenes UTC-Fenster [Beginn, Ende) zu einem lokalen Zeitraum.

    Lokale Zeit ist die feste Quellzeit des Standorts (ohne Sommerzeit):
    UTC = lokale Zeit - Versatz, z. B. Fox 00:00 lokal -> 07:00 UTC.
    """
    if site_id not in SITE_CONFIG:
        raise ValueError(f"Keine Quellzeit-Konfiguration für Standort {site_id!r}")
    offset = pd.Timedelta(hours=SITE_CONFIG[site_id]["source_utc_offset_hours"])
    start = pd.Timestamp(local_start, tz="UTC") - offset
    end = pd.Timestamp(local_end, tz="UTC") - offset
    if end <= start:
        raise ValueError(f"Leerer Zeitraum: {local_start} bis {local_end}")
    return start, end


def expected_hours(start: pd.Timestamp, end: pd.Timestamp) -> int:
    """Anzahl voller Stunden im halboffenen Intervall [start, end)."""
    return int((end - start) / pd.Timedelta(hours=1))


def history_years(local_start: str, local_end: str) -> list[int]:
    """Lokale Kalenderjahre des Referenzzeitraums (ein Archiv je Jahr)."""
    start, end = pd.Timestamp(local_start), pd.Timestamp(local_end)
    for name, value in (("Beginn", start), ("Ende", end)):
        if (value.month, value.day, value.hour, value.minute) != (1, 1, 0, 0):
            raise ValueError(f"{name} des Referenzzeitraums muss der 01.01. 00:00 sein")
    if end.year <= start.year:
        raise ValueError("Referenzzeitraum muss mindestens ein Jahr umfassen")
    return list(range(start.year, end.year))


# ---------------------------------------------------------------------------
# Ersatzwetterprognosen (falls keine externe Wettervorhersage verfügbar ist).
# Prognose täglich um 12:00 lokal für alle 24 Stunden des nächsten lokalen
# Tages (Horizont 12-35 h). Zieltage = Korpuszeitraum (lokal, halboffen).
FORECAST_ISSUE_HOUR_LOCAL = 12
FORECAST_TARGET_LOCAL_START = "2016-01-01"
FORECAST_TARGET_LOCAL_END = "2018-01-01"    # exklusiv
VALIDATION_YEAR = 2016   # Parameterwahl (Zieltage 2016)
TEST_YEAR = 2017         # unabhängige abschließende Evaluation (Zieltage 2017)

# Verwendete Parameter (in main.py gespeichert). Gewählt auf dem
# Validierungsjahr 2016 mit dem vorab festgelegten Kriterium "mittlerer
# normierter RMSE" (python -m src.evaluation.forecast_evaluation):
# Klimatologie 5 Jahre (Score 0,408), Analog 30 Jahre / k = 10 (Score 0,331).
# Fenster (48 h) und Saisonfenster (+-30 Tage) wurden nicht variiert.
FORECAST_PARAMS = {
    "climatology": {"archive_years": 5, "seasonal_window_days": 30},
    "analog": {
        "archive_years": 30,
        "seasonal_window_days": 30,
        "window_hours": 48,
        "n_analogs": 10,
    },
}

# Untersuchte Varianten in der Evaluation (nur Validierungsjahr).
FORECAST_GRID = {
    "archive_years": [5, 10, 15, 30],
    "n_analogs": [3, 5, 10],
}
