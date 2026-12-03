"""Load: Ersatzwetterprognosen und gewählte Analoge laden.

Getrennt von den ERA5-Reanalysedaten (weather, weather_history).
Schlüssel, Pflichtwerte und Fremdschlüssel prüft insert_frame.
"""

from pathlib import Path

import pandas as pd

from src.forecast.forecasts import ANALOG_COLUMNS, FORECAST_COLUMNS
from src.load.common import insert_frame
from src.validation.weather_history import VARIABLES


def load_weather_forecast(db_path: Path, forecasts: pd.DataFrame, analogs: pd.DataFrame) -> None:
    for frame, column in ((forecasts, "issue_time"), (forecasts, "target_time"),
                          (analogs, "issue_time"), (analogs, "analog_issue_time")):
        dtype = frame[column].dtype
        if not isinstance(dtype, pd.DatetimeTZDtype) or str(frame[column].dt.tz) != "UTC":
            raise ValueError(f"{column} muss timezone-aware und UTC sein")
    df = forecasts[FORECAST_COLUMNS].copy()
    for column in VARIABLES:
        df[column] = pd.to_numeric(df[column], errors="raise").astype("float64")

    insert_frame(
        db_path, "weather_forecast", df,
        columns=FORECAST_COLUMNS,
        keys=["site_id", "requested_method", "issue_time", "target_time"],
        non_null=[c for c in FORECAST_COLUMNS if c not in ("analog_window_hours", "n_analogs")],
        references={"site_id": ("site", "site_id")},
    )
    if not analogs.empty:
        insert_frame(
            db_path, "weather_forecast_analogs", analogs[ANALOG_COLUMNS],
            columns=ANALOG_COLUMNS,
            keys=["site_id", "issue_time", "rank"],
            non_null=ANALOG_COLUMNS,
            references={"site_id": ("site", "site_id")},
        )
