"""24-stündige saisonale Persistenz (nur wissenschaftliches Vergleichsverfahren).

Nachträglich ergänzter Methodenvergleich; NICHT Teil der produktiven
Fallback-Hierarchie.

Für jede Zielstunde wird der zuletzt bekannte Wert derselben lokalen
Tagesstunde aus dem letzten vollständigen 24-h-Fenster vor dem
Prognosezeitpunkt verwendet, also aus [issue - 24 h, issue):

    Quelle(tau) = tau - 24 h,  falls tau - 24 h < issue   (Zielstunden 00-11 Uhr)
                  tau - 48 h,  sonst                       (Zielstunden 12-23 Uhr)

Beispiel (Prognose 12:00 am Tag D): 08:00 am Tag D+1 <- 08:00 am Tag D;
15:00 am Tag D+1 <- 15:00 am Tag D-1, weil 15:00 am Tag D zum
Prognosezeitpunkt noch nicht bekannt ist.
"""

import numpy as np
import pandas as pd

from src.validation.weather_history import VARIABLES


def persistence_source_times(targets: pd.DataFrame) -> pd.Series:
    """Quellzeitpunkt je Zielstunde; liegt per Konstruktion vor dem Prognosezeitpunkt."""
    one_day = targets["target_time"] - pd.Timedelta(hours=24)
    two_days = targets["target_time"] - pd.Timedelta(hours=48)
    return one_day.where(one_day < targets["issue_time"], two_days)


def persistence_forecast(observations: pd.DataFrame, targets: pd.DataFrame) -> pd.DataFrame:
    """Persistenzprognose je Zielstunde; NaN, wenn die Quellstunde fehlt."""
    source = persistence_source_times(targets)
    if not (source < targets["issue_time"]).all():
        raise ValueError("Persistenz würde Werte nach dem Prognosezeitpunkt verwenden")
    known = observations.drop_duplicates("timestamp").set_index("timestamp")[VARIABLES]
    values = known.reindex(source).to_numpy(dtype=float)
    result = targets[["issue_time", "target_time", "horizon_hours"]].copy()
    result[VARIABLES] = values
    result["source_time"] = source.to_numpy()
    result["available"] = ~np.isnan(values).any(axis=1)
    return result
