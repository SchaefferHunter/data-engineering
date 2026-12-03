
import requests
import json
import hashlib

from pathlib import Path
from datetime import datetime, timezone

# Gemeinsame Abrufparameter für Korpus-Wetter und Wetterhistorie.
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY_VARIABLES = ("temperature_2m", "relative_humidity_2m", "shortwave_radiation")
WEATHER_MODEL = "era5"
API_TIMEZONE = "UTC"
# Alternative Quelle für die jüngste Vergangenheit: ECMWF IFS (9 km), laut
# Open-Meteo ab 2017 und ohne Verzögerung verfügbar (ERA5: ca. 5 Tage Verzug).
IFS_MODEL = "ecmwf_ifs"

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def archive_directory(site_id: str, model: str = WEATHER_MODEL) -> Path:
    """ERA5 bleibt im bisherigen Ordner; andere Modelle erhalten einen eigenen."""
    name = "open_meteo" if model == WEATHER_MODEL else f"open_meteo_{model}"
    return PROJECT_ROOT / "data" / "raw" / name / site_id


def extract_weather(
    latitude: float,
    longitude: float,
    start_date: str,
    end_date: str,
    *,
    site_id: str,
    model: str = WEATHER_MODEL,
    http_get=requests.get,
) -> Path:

    url = ARCHIVE_URL

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "start_date": start_date,
        "end_date": end_date,
        "hourly": list(HOURLY_VARIABLES),
        "models": model,
        "timezone": API_TIMEZONE
    }

    # 1. API-Anfrage
    response = http_get(url, params=params, timeout=60)
    response.raise_for_status()

    # Prüfen, ob die Antwort gültiges JSON enthält
    response.json()

    # 2. Ablageverzeichnis ermitteln (ERA5 unverändert, andere Modelle getrennt)
    raw_dir = archive_directory(site_id, model)
    raw_dir.mkdir(parents=True, exist_ok=True)

    # 3. Eindeutige Kennung für den Abruf
    fetched_at = datetime.now(timezone.utc)
    run_id = fetched_at.strftime("%Y%m%dT%H%M%S%fZ")

    # 4. Originalantwort archivieren
    raw_bytes = response.content
    raw_path = raw_dir / f"{run_id}.raw.json"

    raw_path.write_bytes(raw_bytes)

    # 5. SHA-256-Prüfsumme berechnen
    checksum = hashlib.sha256(raw_bytes).hexdigest()

    # 6. Metadaten dokumentieren (Modell steht in params["models"])
    metadata = {
        "site_id": site_id,
        "url": response.url,
        "params": params,
        "fetched_at": fetched_at.isoformat(),
        "sha256": checksum
    }

    metadata_path = raw_dir / f"{run_id}.metadata.json"

    metadata_path.write_text(
        json.dumps(metadata, indent=2),
        encoding="utf-8"
    )

    # 7. Pfad zur archivierten Rohdatei zurückgeben
    return raw_path


def verify_weather_archive(raw_path: Path, site_id: str, model: str = WEATHER_MODEL) -> dict:
    """Prüft SHA-256, Standort, Modell und UTC einer archivierten Antwort."""
    raw_path = Path(raw_path)
    if not raw_path.name.endswith(".raw.json") or not raw_path.is_file():
        raise ValueError(f"Keine archivierte Open-Meteo-Rohdatei: {raw_path}")
    metadata_path = raw_path.with_name(raw_path.name.replace(".raw.json", ".metadata.json"))
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if hashlib.sha256(raw_path.read_bytes()).hexdigest() != metadata["sha256"]:
        raise ValueError(f"SHA-256-Prüfsumme stimmt nicht: {raw_path.name}")
    if metadata["site_id"] != site_id:
        raise ValueError(f"Standort im Wetterarchiv ist nicht {site_id}: {raw_path.name}")
    params = metadata["params"]
    if params.get("timezone") != API_TIMEZONE or params.get("models") != model:
        raise ValueError(f"Wetterarchiv muss {model}-Daten mit UTC enthalten: {raw_path.name}")
    return metadata
