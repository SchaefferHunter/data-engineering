"""Bereitstellung stündlicher Wetterprognosen für den Folgetag (Fallback-Steuerung).

Getrennt von der historischen Batch-ETL (main.py ruft keine APIs auf).

Priorität 1 – externe Wettervorhersage (Open-Meteo Forecast-API), wenn für
              alle 24 Zielstunden gültige Werte aller drei Variablen vorliegen.
Priorität 2 – Analogverfahren mit dem 48-h-Suchfenster [issue - 48 h, issue):
              zuerst ERA5 (wenn tatsächlich schon vollständig verfügbar),
              sonst ECMWF IFS. Ein Fenster stammt immer vollständig aus EINEM
              Modell (keine Modellmischung).
Priorität 3 – historische Klimatologie aus der lokalen ERA5-Referenzbasis
              (keine externe Schnittstelle nötig).
Ist auch die Klimatologie nicht ausführbar, bricht die Bereitstellung mit
WeatherProvisionError kontrolliert ab. Ein wetterunabhängiger Feature-Satz
(day_ahead_corpus) ist davon fachlich getrennt.

Datenleckage: Suchfenster und Referenzbasis enthalten nur Stunden vor dem
Prognosezeitpunkt.

Verfügbarkeit zum Prognosezeitpunkt (mode="operational", Standard):
Externe Vorhersage und Suchfenster (ERA5/IFS) gelten nur dann als verfügbar,
wenn sie spätestens RETRIEVAL_TOLERANCE nach dem Prognosezeitpunkt
abgerufen werden. Bei späterem Abruf ist ihre frühere Verfügbarkeit nicht
nachgewiesen; sie werden als nicht verfügbar behandelt, die Steuerung geht
zur nächsten Stufe über und der Grund wird protokolliert.
mode="demonstration" (nur Demo): verspätet abgerufene Daten werden genutzt,
aber ausdrücklich als nicht operativ zulässig gekennzeichnet.
"""

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from src.config import FORECAST_ISSUE_HOUR_LOCAL, FORECAST_PARAMS, SITE_CONFIG
from src.extract.open_meteo import API_TIMEZONE, ARCHIVE_URL, HOURLY_VARIABLES, IFS_MODEL, WEATHER_MODEL
from src.forecast.analog import analog_forecast
from src.forecast.climatology import climatology_forecast
from src.forecast.common import forecast_schedule, reference_basis, site_timezone, standardization
from src.validation.weather_history import VARIABLES

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OBSERVATION_MODELS = (WEATHER_MODEL, IFS_MODEL)   # Reihenfolge = Priorität im Suchfenster
API_TO_COLUMN = dict(zip(HOURLY_VARIABLES, VARIABLES))
RANGES = {"air_temperature": (-60, 60), "relative_humidity": (0, 100), "shortwave_radiation": (0, 1500)}
REQUEST_ERRORS = (requests.RequestException, ValueError, KeyError, TypeError)
# Ausführungstoleranz: Ein Abruf, der zum Prognosezeitpunkt gestartet wird,
# dauert Sekunden; Abrufe innerhalb dieser Spanne gelten als rechtzeitig.
RETRIEVAL_TOLERANCE = pd.Timedelta(minutes=15)
MODES = ("operational", "demonstration")

log = logging.getLogger("weather_provider")


class WeatherProvisionError(RuntimeError):
    """Keine gültigen Wetterdaten bereitstellbar (auch Klimatologie nicht)."""


@dataclass
class WeatherProvision:
    site_id: str
    issue_time: pd.Timestamp
    retrieved_at: pd.Timestamp
    method: str                 # external_forecast | analog | climatology
    source: str
    weather_model: str
    observation_model: str | None
    fallback_reasons: list[str]
    data: pd.DataFrame          # target_time, horizon_hours, 3 Variablen
    notes: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    mode: str = "operational"

    def summary(self) -> dict:
        return {
            "site_id": self.site_id,
            "issue_time_utc": self.issue_time.isoformat(),
            "retrieved_at_utc": self.retrieved_at.isoformat(),
            "method": self.method,
            "source": self.source,
            "weather_model": self.weather_model,
            "observation_model": self.observation_model,
            "mode": self.mode,
            "fallback_reasons": self.fallback_reasons,
            "notes": self.notes,
            "first_target_utc": self.data["target_time"].min().isoformat(),
            "last_target_utc": self.data["target_time"].max().isoformat(),
            "target_hours": int(len(self.data)),
            "archived_responses": self.archived,
        }


def next_day_targets(site_id: str, issue_time: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Zeitplan und 24 Zielstunden für einen Prognosezeitpunkt (12:00 lokal)."""
    local = issue_time.tz_convert(site_timezone(site_id))
    if (local.hour, local.minute) != (FORECAST_ISSUE_HOUR_LOCAL, 0):
        raise ValueError(f"Prognosezeitpunkt muss {FORECAST_ISSUE_HOUR_LOCAL}:00 lokal sein: {local}")
    target_date = (local.tz_localize(None).normalize() + pd.Timedelta(days=1)).date()
    return forecast_schedule(site_id, str(target_date), str(target_date + pd.Timedelta(days=1)))


def check_hourly(frame: pd.DataFrame, expected: pd.DatetimeIndex) -> str | None:
    """None, wenn alle erwarteten Stunden mit gültigen Werten vorliegen; sonst Grund."""
    part = frame.drop_duplicates("timestamp").set_index("timestamp").reindex(expected)
    values = part[VARIABLES]
    missing = int(values.isna().any(axis=1).sum())
    if missing:
        return f"{missing} von {len(expected)} Stunden fehlen oder sind unvollständig"
    if not np.isfinite(values.to_numpy(dtype=float)).all():
        return "unendliche Werte"
    for column, (low, high) in RANGES.items():
        if not values[column].between(low, high).all():
            return f"{column} außerhalb [{low}, {high}]"
    return None


def _request_hourly(url, params, *, http_get, archive_dir, label, archived) -> pd.DataFrame:
    """API-Abruf; Originalantwort optional mit SHA-256 archivieren."""
    response = http_get(url, params=params, timeout=30)
    response.raise_for_status()
    body = response.json()
    retrieved = datetime.now(timezone.utc)
    if archive_dir is not None:
        archive_dir = Path(archive_dir)
        archive_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{retrieved:%Y%m%dT%H%M%S%fZ}_{label}"
        raw = archive_dir / f"{stem}.raw.json"
        raw.write_bytes(response.content)
        (archive_dir / f"{stem}.metadata.json").write_text(json.dumps({
            "url": getattr(response, "url", url), "params": params, "label": label,
            "retrieved_at": retrieved.isoformat(),
            "sha256": hashlib.sha256(response.content).hexdigest(),
        }, indent=2), encoding="utf-8")
        archived.append(raw.as_posix())
    frame = pd.DataFrame(body["hourly"]).rename(columns={"time": "timestamp", **API_TO_COLUMN})
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    for column in VARIABLES:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")   # null -> NaN
    return frame[["timestamp", *VARIABLES]]


def _date_params(site_id: str, times: pd.DatetimeIndex) -> dict:
    config = SITE_CONFIG[site_id]
    return {
        "latitude": config["latitude"], "longitude": config["longitude"],
        "hourly": list(HOURLY_VARIABLES), "timezone": API_TIMEZONE,
        "start_date": str(times.min().date()), "end_date": str(times.max().date()),
    }


def provide_day_ahead_weather(
    site_id: str,
    issue_time,
    history: pd.DataFrame,
    *,
    http_get=requests.get,
    now=None,
    archive_dir: Path | None = None,
    params: dict = FORECAST_PARAMS,
    mode: str = "operational",
    retrieval_tolerance: pd.Timedelta = RETRIEVAL_TOLERANCE,
) -> WeatherProvision:
    if mode not in MODES:
        raise ValueError(f"Unbekannter Modus {mode!r}; erlaubt: {MODES}")
    issue_time = pd.Timestamp(issue_time).tz_convert("UTC")
    now = pd.Timestamp(now or datetime.now(timezone.utc)).tz_convert("UTC")
    if issue_time > now:
        raise ValueError("Prognosezeitpunkt liegt in der Zukunft")
    schedule, targets = next_day_targets(site_id, issue_time)
    target_times = pd.DatetimeIndex(targets["target_time"])
    reasons, archived, notes = [], [], []
    delay_hours = (now - issue_time) / pd.Timedelta(hours=1)
    late = (now - issue_time) > retrieval_tolerance

    def timing_blocks(label: str) -> bool:
        """True, wenn die Quelle wegen verspätetem Abruf nicht verwendet werden darf."""
        if not late:
            return False
        if mode == "operational":
            reasons.append(
                f"{label}: Abruf {delay_hours:.1f} h nach dem Prognosezeitpunkt, frühere "
                "Verfügbarkeit nicht nachgewiesen – als nicht verfügbar behandelt")
            log.warning("Fallback: %s", reasons[-1])
            return True
        notes.append(f"{label}: Abruf {delay_hours:.1f} h nach dem Prognosezeitpunkt – nur "
                     "Demonstration, im operativen Modus nicht zulässig.")
        return False

    def finish(method, source, model, observation_model, values) -> WeatherProvision:
        data = targets[["target_time", "horizon_hours"]].copy()
        data[VARIABLES] = values
        problem = check_hourly(data.rename(columns={"target_time": "timestamp"}), target_times)
        if problem:
            raise ValueError(f"{method}: Ergebnis ungültig ({problem})")
        log.info("Wetterbereitstellung %s: Verfahren=%s, Quelle=%s, Modell=%s, Gründe=%s",
                 issue_time.isoformat(), method, source, model, reasons or "-")
        return WeatherProvision(site_id, issue_time, now, method, source, model, observation_model,
                                list(reasons), data, notes, archived, mode)

    # Priorität 1: externe Wettervorhersage
    if not timing_blocks("Externe Vorhersage"):
        try:
            forecast = _request_hourly(FORECAST_URL, _date_params(site_id, target_times),
                                       http_get=http_get, archive_dir=archive_dir,
                                       label="forecast", archived=archived)
            problem = check_hourly(forecast, target_times)
            if problem is None:
                values = forecast.set_index("timestamp").reindex(target_times)[VARIABLES].to_numpy()
                return finish("external_forecast", "Open-Meteo Forecast-API", "best_match",
                              None, values)
            reasons.append(f"Externe Vorhersage unvollständig: {problem}")
        except REQUEST_ERRORS as error:
            reasons.append(f"Externe Vorhersage nicht verfügbar: {type(error).__name__}: {error}")
        log.warning("Fallback: %s", reasons[-1])

    # Priorität 2: Analogverfahren; Suchfenster [issue - L, issue) aus EINEM Modell
    analog = params["analog"]
    window = pd.date_range(issue_time - pd.Timedelta(hours=analog["window_hours"]),
                           periods=analog["window_hours"], freq="h")
    for model in OBSERVATION_MODELS:
        if timing_blocks(f"Suchfenster {model}"):
            continue
        try:
            observed = _request_hourly(ARCHIVE_URL, {**_date_params(site_id, window), "models": model},
                                       http_get=http_get, archive_dir=archive_dir,
                                       label=f"window_{model}", archived=archived)
            observed = observed.loc[observed["timestamp"].isin(window)]   # nur Stunden < issue
            problem = check_hourly(observed, window)
            if problem:
                reasons.append(f"Suchfenster {model} unvollständig: {problem}")
                log.warning("Fallback: %s", reasons[-1])
                continue
            reference = reference_basis(history, site_id, issue_time, analog["archive_years"])
            mean, std = standardization(reference)
            values, available, _ = analog_forecast(
                reference, observed.assign(site_id=site_id), schedule, mean=mean, std=std,
                seasonal_window_days=analog["seasonal_window_days"],
                window_hours=analog["window_hours"], n_analogs=analog["n_analogs"])
            if not available[0]:
                raise ValueError("Analogverfahren nicht anwendbar")
            return finish("analog", f"Analogverfahren (Suchfenster {model}, Referenz ERA5)",
                          "era5_reference", model, values[0])
        except REQUEST_ERRORS as error:
            reasons.append(f"Suchfenster {model} nicht verfügbar: {type(error).__name__}: {error}")
            log.warning("Fallback: %s", reasons[-1])

    # Priorität 3: Klimatologie (nur lokale Referenzbasis)
    try:
        clim = params["climatology"]
        reference = reference_basis(history, site_id, issue_time, clim["archive_years"])
        values = climatology_forecast(reference, schedule,
                                      seasonal_window_days=clim["seasonal_window_days"])
        return finish("climatology", "Historische Klimatologie (lokal)", "era5_reference",
                      None, values[0])
    except Exception as error:   # jede Ursache -> kontrollierter Abbruch
        reasons.append(f"Klimatologie nicht ausführbar: {type(error).__name__}: {error}")
        log.error("Wetterbereitstellung abgebrochen: %s", reasons)
        raise WeatherProvisionError(
            "Keine gültigen Wetterdaten bereitstellbar: " + " | ".join(reasons)) from error
