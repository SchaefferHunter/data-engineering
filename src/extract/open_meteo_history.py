"""Extract: Jahresweiser Abruf und Archivierung der ERA5-Wetterhistorie.

Eigenständig ausführbar (getrennt von main.py), im Projektverzeichnis:
python -m src.extract.open_meteo_history --site Fox

Ablage je lokalem Kalenderjahr:
data/raw/open_meteo_history/<Standort>/<Jahr>/response.raw.json      (Originalantwort)
data/raw/open_meteo_history/<Standort>/<Jahr>/response.metadata.json (Herkunft, SHA-256)

Wiederanlauf: Vorhandene Jahre werden geprüft und übersprungen; fehlende
Jahre werden nachgeholt. Beschädigte oder inkonsistente Archive führen zum
Abbruch und werden nie überschrieben. Jedes Jahr wird zuerst in einen
temporären Ordner geschrieben und erst danach per Umbenennung atomar
veröffentlicht – ein unterbrochener Abruf erscheint daher nie als Archiv.
"""

import argparse
import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd
import requests

from src.config import (
    HISTORY_LOCAL_END,
    HISTORY_LOCAL_START,
    SITE_CONFIG,
    history_years,
    local_window_utc,
)
from src.extract.open_meteo import API_TIMEZONE, ARCHIVE_URL, HOURLY_VARIABLES, WEATHER_MODEL

HISTORY_ROOT = Path(__file__).resolve().parents[2] / "data" / "raw" / "open_meteo_history"
RAW_FILE = "response.raw.json"
METADATA_FILE = "response.metadata.json"

# Ein Jahr (367 UTC-Tage, 3 Variablen) zählt bei Open-Meteo anteilig als
# ca. 26 API-Aufrufe (Gewichtung ab 2 Wochen Zeitraum). Mit 5 s Pause bleiben
# wir deutlich unter dem Limit von 600 gewichteten Aufrufen pro Minute.
REQUEST_PAUSE_SECONDS = 5


class ArchiveError(ValueError):
    """Ein veröffentlichtes Jahresarchiv ist unvollständig oder inkonsistent."""


def year_window_utc(site_id: str, year: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Halboffenes UTC-Fenster eines lokalen Kalenderjahres."""
    return local_window_utc(site_id, f"{year}-01-01 00:00:00", f"{year + 1}-01-01 00:00:00")


def expected_params(site_id: str, year: int) -> dict:
    """Soll-Abrufparameter eines Jahresabschnitts (auch für die Archivprüfung)."""
    config = SITE_CONFIG.get(site_id, {})
    if "latitude" not in config or "longitude" not in config:
        raise ValueError(f"Für Standort {site_id!r} sind keine Koordinaten konfiguriert")
    start, end = year_window_utc(site_id, year)
    # Die API liefert ganze UTC-Kalendertage. Abgefragt werden der Tag der
    # ersten und der Tag der letzten Stunde (end ist exklusiv, daher -1 h).
    # Fox 1986: 1986-01-01 07:00 bis 1987-01-01 06:00 UTC
    #           -> start_date 1986-01-01, end_date 1987-01-01.
    return {
        "latitude": config["latitude"],
        "longitude": config["longitude"],
        "start_date": start.date().isoformat(),
        "end_date": (end - pd.Timedelta(hours=1)).date().isoformat(),
        "hourly": list(HOURLY_VARIABLES),
        "models": WEATHER_MODEL,
        "timezone": API_TIMEZONE,
    }


def verify_year_archive(directory: Path, site_id: str, year: int) -> dict:
    """Prüft ein veröffentlichtes Jahresarchiv; gibt die Metadaten zurück.

    Abbruch, wenn Dateien fehlen, die SHA-256 nicht stimmt oder Standort,
    Jahr bzw. Abrufparameter nicht den Vorgaben entsprechen.
    """
    raw_path, metadata_path = directory / RAW_FILE, directory / METADATA_FILE
    if not raw_path.is_file() or not metadata_path.is_file():
        raise ArchiveError(
            f"Jahresarchiv {year} unvollständig ({directory}). "
            "Bitte prüfen und den Ordner ggf. manuell entfernen."
        )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ArchiveError(f"Jahresarchiv {year}: Metadaten nicht lesbar ({error})") from error

    if hashlib.sha256(raw_path.read_bytes()).hexdigest() != metadata.get("sha256"):
        raise ArchiveError(f"Jahresarchiv {year}: SHA-256-Prüfsumme stimmt nicht")
    if metadata.get("site_id") != site_id or metadata.get("local_year") != year:
        raise ArchiveError(f"Jahresarchiv {year}: Standort oder Jahr in den Metadaten falsch")
    if metadata.get("params") != expected_params(site_id, year):
        raise ArchiveError(
            f"Jahresarchiv {year}: Abrufparameter weichen von den Vorgaben ab "
            "(Koordinaten, Zeitraum, Variablen, Modell oder Zeitzone)"
        )
    return metadata


def _fetch_and_publish(site_id: str, year: int, site_dir: Path, http_get) -> None:
    """Ein Jahr abrufen und atomar als Archivordner veröffentlichen."""
    params = expected_params(site_id, year)
    response = http_get(ARCHIVE_URL, params=params, timeout=120)
    response.raise_for_status()
    response.json()  # Abbruch, falls die Antwort kein gültiges JSON ist

    raw_bytes = response.content
    start, end = year_window_utc(site_id, year)
    metadata = {
        "site_id": site_id,
        "local_year": year,
        "local_start": f"{year}-01-01T00:00:00",
        "local_end_exclusive": f"{year + 1}-01-01T00:00:00",
        "utc_start": start.isoformat(),
        "utc_end_exclusive": end.isoformat(),
        "url": response.url,
        "params": params,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
    }

    temp_dir = site_dir / f".tmp-{year}-{uuid4().hex}"
    temp_dir.mkdir()
    try:
        (temp_dir / RAW_FILE).write_bytes(raw_bytes)
        (temp_dir / METADATA_FILE).write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        # Atomare Veröffentlichung: Der Jahresordner existiert erst, wenn
        # beide Dateien vollständig geschrieben sind.
        os.replace(temp_dir, site_dir / str(year))
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir)


def fetch_weather_history(
    site_id: str,
    *,
    root: Path = HISTORY_ROOT,
    local_start: str = HISTORY_LOCAL_START,
    local_end: str = HISTORY_LOCAL_END,
    http_get=requests.get,
    pause_seconds: float = REQUEST_PAUSE_SECONDS,
) -> dict:
    """Ruft alle fehlenden Jahresabschnitte ab; vorhandene werden geprüft."""
    years = history_years(local_start, local_end)
    site_dir = Path(root) / site_id
    site_dir.mkdir(parents=True, exist_ok=True)

    # Reste abgebrochener Läufe sind nie veröffentlicht und können weg.
    for stale in site_dir.glob(".tmp-*"):
        shutil.rmtree(stale)

    fetched, skipped = [], []
    for year in years:
        year_dir = site_dir / str(year)
        if year_dir.exists():
            verify_year_archive(year_dir, site_id, year)  # Abbruch bei Defekt
            skipped.append(year)
            continue
        if fetched and pause_seconds:
            time.sleep(pause_seconds)  # Rate-Limit der API respektieren
        _fetch_and_publish(site_id, year, site_dir, http_get)
        verify_year_archive(year_dir, site_id, year)
        fetched.append(year)
        print(f"Jahr {year} archiviert")

    return {"site_id": site_id, "years": years, "fetched": fetched, "skipped": skipped}


def main() -> None:
    parser = argparse.ArgumentParser(description="ERA5-Wetterhistorie jahresweise archivieren")
    parser.add_argument("--site", required=True, choices=sorted(SITE_CONFIG))
    args = parser.parse_args()
    result = fetch_weather_history(args.site)
    print(
        f"Fertig: {len(result['years'])} Jahre, "
        f"{len(result['fetched'])} neu abgerufen, {len(result['skipped'])} bereits vorhanden"
    )


if __name__ == "__main__":
    main()
