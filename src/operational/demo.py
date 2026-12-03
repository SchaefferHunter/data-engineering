"""Prototypische Demonstration der Wetterdatenbereitstellung und Fallback-Steuerung.

Aufruf im Projektverzeichnis (nach main.py):
python -m src.operational.demo

Echte API-Aufrufe zeigen die grundsätzliche Verfügbarkeit; Ausfälle werden
simuliert. Es wird KEINE Lastprognose durchgeführt und kein Live-Betrieb
eingerichtet. Ergebnisse: output/operational_demo/ (Bericht + archivierte
API-Antworten mit SHA-256).
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd
import requests

from src.config import FORECAST_ISSUE_HOUR_LOCAL, SITE_CONFIG
from src.extract.open_meteo import ARCHIVE_URL, HOURLY_VARIABLES, IFS_MODEL, WEATHER_MODEL
from src.forecast.common import site_timezone
from src.operational.weather_provider import (
    FORECAST_URL, WeatherProvisionError, provide_day_ahead_weather,
)

ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT / "output" / "operational_demo"


class SimulatedResponse:
    """Antwort mit vorgegebenem Inhalt (z. B. fehlerhafte API-Antwort)."""

    def __init__(self, body: dict, url: str):
        self.content = json.dumps(body).encode("utf-8")
        self.url = url

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.content)


def simulated_api(*, forecast: str = "real", archive: str = "real"):
    """HTTP-Funktion mit wählbarem Verhalten je Schnittstelle:
    real | down (Verbindungsfehler) | timeout | incomplete (Lücken in der Antwort)."""
    def http_get(url, params, timeout):
        mode = forecast if url == FORECAST_URL else archive
        if mode == "down":
            raise requests.ConnectionError("simulierter Ausfall der Schnittstelle")
        if mode == "timeout":
            raise requests.Timeout("simulierte Zeitüberschreitung")
        response = requests.get(url, params=params, timeout=timeout)
        if mode == "incomplete":
            body = response.json()
            for name in HOURLY_VARIABLES:   # jede dritte Stunde ungültig
                body["hourly"][name] = [None if i % 3 == 0 else v
                                        for i, v in enumerate(body["hourly"][name])]
            return SimulatedResponse(body, response.url)
        return response
    return http_get


def latest_issue_time(site_id: str, now: pd.Timestamp) -> pd.Timestamp:
    """Letzter Prognosezeitpunkt (12:00 lokal) vor 'now'."""
    local_now = now.tz_convert(site_timezone(site_id))
    candidate = local_now.normalize() + pd.Timedelta(hours=FORECAST_ISSUE_HOUR_LOCAL)
    if candidate > local_now:
        candidate -= pd.Timedelta(days=1)
    return candidate.tz_convert("UTC")


def live_availability(site_id: str, now: pd.Timestamp) -> dict:
    """Tatsächliche Verfügbarkeit von ERA5 und IFS der letzten 8 Tage (echter Abruf)."""
    config = SITE_CONFIG[site_id]
    result = {}
    for model in (WEATHER_MODEL, IFS_MODEL):
        try:
            response = requests.get(ARCHIVE_URL, params={
                "latitude": config["latitude"], "longitude": config["longitude"],
                "hourly": list(HOURLY_VARIABLES), "timezone": "UTC", "models": model,
                "start_date": str((now - pd.Timedelta(days=8)).date()), "end_date": str(now.date()),
            }, timeout=30)
            response.raise_for_status()
            hourly = pd.DataFrame(response.json()["hourly"]).dropna()
            last = pd.Timestamp(hourly["time"].max(), tz="UTC") if len(hourly) else None
            result[model] = {
                "last_valid_hour_utc": last.isoformat() if last is not None else None,
                "delay_hours_vs_now": round((now - last) / pd.Timedelta(hours=1), 1) if last is not None else None,
            }
        except (requests.RequestException, ValueError, KeyError) as error:
            result[model] = {"error": f"{type(error).__name__}: {error}"}
    return result


def run(site_id: str = "Fox") -> dict:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_dir = OUTPUT_DIR / "raw"
    with duckdb.connect(str(ROOT / "corpus" / "energy.duckdb"), read_only=True) as con:
        history = con.execute("SELECT * FROM weather_history WHERE site_id = ?", [site_id]).df()
    history["timestamp"] = pd.to_datetime(history["timestamp"], utc=True)

    now = pd.Timestamp(datetime.now(timezone.utc))
    issue_time = latest_issue_time(site_id, now)
    report = {
        "generated_at_utc": now.isoformat(),
        "issue_time_utc": issue_time.isoformat(),
        "note": "Nur Datenbereitstellung, keine Lastprognose. Echte Abrufe zeigen die "
                "grundsätzliche Verfügbarkeit; Ausfälle sind simuliert. Szenarien 1-5 im "
                "Demonstrationsmodus (Abruf nach dem Prognosezeitpunkt, gekennzeichnet); "
                "1b im operativen Modus.",
        "live_availability": live_availability(site_id, now),
        "scenarios": {},
    }

    broken_history = history.copy()
    broken_history.loc[broken_history.index[-500:], "air_temperature"] = float("nan")
    scenarios = {
        "1_externe_vorhersage_verfuegbar": (simulated_api(), history),
        "2_vorhersage_aus_vergangenheitsdaten_ifs": (simulated_api(forecast="down"), history),
        "3_keine_api_klimatologie": (simulated_api(forecast="down", archive="timeout"), history),
        "4_fehlerhafte_api_antwort": (simulated_api(forecast="incomplete"), history),
        "5_fehlerhafte_referenzbasis_abbruch": (
            simulated_api(forecast="down", archive="down"), broken_history),
    }
    # Die Demo ruft Daten nach dem Prognosezeitpunkt ab. Szenarien 1-5 laufen
    # daher im Demonstrationsmodus (verspäteter Abruf gekennzeichnet); 1b zeigt
    # denselben Abruf im regulären operativen Modus (dort nicht zulässig).
    scenarios["1b_operativer_modus_verspaeteter_abruf"] = (simulated_api(), history)
    for name, (http_get, reference) in scenarios.items():
        mode = "operational" if name.startswith("1b") else "demonstration"
        try:
            provision = provide_day_ahead_weather(
                site_id, issue_time, reference, http_get=http_get, now=now,
                archive_dir=raw_dir / name, mode=mode)
            report["scenarios"][name] = {"status": "bereitgestellt", **provision.summary(),
                                         "values_mean": provision.data[
                                             ["air_temperature", "relative_humidity",
                                              "shortwave_radiation"]].mean().round(2).to_dict()}
        except WeatherProvisionError as error:
            report["scenarios"][name] = {"status": "kontrollierter Abbruch", "error": str(error)}

    report["scenarios"]["6_wetterunabhaengiger_feature_satz"] = weather_independent_features()
    (OUTPUT_DIR / "demo_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return report


def weather_independent_features() -> dict:
    """Wetterunabhängigen Feature-Satz laut Manifest aus dem Day-Ahead-Korpus bereitstellen."""
    manifest = json.loads((ROOT / "corpus" / "day_ahead_corpus.manifest.json").read_text(encoding="utf-8"))
    features = manifest["feature_sets"]["weather_independent"]["features"]
    columns = manifest["column_roles"]["identifier"] + features + ["consumption", "is_trainable"]
    frame = pd.read_parquet(ROOT / "corpus" / "day_ahead_corpus.parquet", columns=columns)
    trainable = frame.loc[frame["is_trainable"]]
    weather_columns = [c for c in frame.columns if c.startswith(("era5_", "analog_", "climatology_"))]
    return {
        "status": "bereitgestellt",
        "features": features,
        "rows_total": int(len(frame)),
        "rows_trainable": int(len(trainable)),
        "missing_values_in_trainable_features": int(trainable[features].isna().sum().sum()),
        "contains_weather_columns": bool(weather_columns),
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False, default=str))
