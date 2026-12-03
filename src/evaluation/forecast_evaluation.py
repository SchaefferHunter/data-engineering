"""Evaluation der Ersatzwetterprognosen (Klimatologie vs. Analogverfahren).

Aufruf im Projektverzeichnis (nach main.py):
python -m src.evaluation.forecast_evaluation

Bewertet wird ausschließlich die Qualität der Wetter-Ersatzprognosen gegen
ERA5 2016-2017 – nicht die Qualität einer späteren Lastprognose.

Ablauf (Daten-Leckage vermeiden):
1. Validierungsjahr 2016: Varianten (Archivlänge, Anzahl Analoge) vergleichen,
   Auswahl mit dem vorab festgelegten Kriterium "mittlerer normierter RMSE".
2. Testjahr 2017: nur die gewählten Konfigurationen beider Verfahren.

Kennzahlen je Variable v (e = Prognose - ERA5, über n Zielstunden):
    MAE_v   = 1/n * Summe |e|
    RMSE_v  = sqrt( 1/n * Summe e^2 )
    nRMSE_v = RMSE_v / sigma_v     (sigma_v: Std.-Abw. der 30-jährigen Referenzbasis)
    Score   = Mittelwert von nRMSE_v über die drei Variablen (Auswahlkriterium)
    Skill_v = 1 - RMSE_v(Verfahren) / RMSE_v(Referenz)   (> 0: Verfahren besser)

Nachträglich ergänzt: 24-stündige saisonale Persistenz als zusätzliche,
sehr einfache Vergleichsbasis (nur Testjahr; ändert keine Parameterwahl).
"""

import json
from pathlib import Path

import duckdb
import matplotlib

matplotlib.use("Agg")  # Diagramme ohne Bildschirm erzeugen
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from src.config import FORECAST_GRID, FORECAST_PARAMS, TEST_YEAR, VALIDATION_YEAR  # noqa: E402
from src.forecast.common import forecast_schedule, reference_basis, site_timezone  # noqa: E402
from src.forecast.forecasts import build_forecasts  # noqa: E402
from src.forecast.persistence import persistence_forecast  # noqa: E402
from src.validation.weather_history import VARIABLES  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT / "output" / "forecast_evaluation"
LABELS = {
    "air_temperature": "Temperatur [°C]",
    "relative_humidity": "Rel. Luftfeuchte [%]",
    "shortwave_radiation": "Globalstrahlung [W/m²]",
}
METHOD_LABELS = {"climatology": "Klimatologie", "analog": "Analogverfahren",
                 "persistence": "Persistenz (24 h)"}
METHODS = ("climatology", "persistence", "analog")
COMPARISONS = (("analog", "climatology"), ("analog", "persistence"), ("persistence", "climatology"))


def load_inputs(db_path: Path, site_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    with duckdb.connect(str(db_path), read_only=True) as con:
        history = con.execute(
            "SELECT * FROM weather_history WHERE site_id = ? ORDER BY timestamp", [site_id]
        ).df()
        weather = con.execute(
            "SELECT * FROM weather WHERE site_id = ? ORDER BY timestamp", [site_id]
        ).df()
    for frame in (history, weather):
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    return history, weather


def with_errors(forecasts: pd.DataFrame, truth: pd.DataFrame, site_id: str) -> pd.DataFrame:
    """Prognosen mit ERA5-Wahrheit, Fehlern, Zieljahr und -monat (lokal)."""
    merged = forecasts.merge(
        truth.rename(columns={v: f"{v}_era5" for v in VARIABLES}),
        left_on="target_time", right_on="timestamp", how="left", validate="many_to_one",
    )
    if merged[[f"{v}_era5" for v in VARIABLES]].isna().any().any():
        raise ValueError("ERA5-Wahrheit fehlt für einzelne Zielstunden")
    for v in VARIABLES:
        merged[f"{v}_error"] = merged[v] - merged[f"{v}_era5"]
    local = merged["target_time"].dt.tz_convert(site_timezone(site_id))
    merged["target_year"] = local.dt.year
    merged["target_month"] = local.dt.month
    merged["target_day"] = local.dt.tz_localize(None).dt.normalize()
    return merged


def metrics(frame: pd.DataFrame, sigma: dict) -> dict:
    result = {}
    for v in VARIABLES:
        error = frame[f"{v}_error"]
        rmse = float(np.sqrt((error ** 2).mean()))
        result[f"{v}_mae"] = float(error.abs().mean())
        result[f"{v}_rmse"] = rmse
        result[f"{v}_nrmse"] = rmse / sigma[v]
    result["score"] = float(np.mean([result[f"{v}_nrmse"] for v in VARIABLES]))
    return result


def evaluate_grid(site_id, history, observations, truth, sigma) -> tuple[pd.DataFrame, dict]:
    """Alle Varianten berechnen; Kennzahlen NUR für das Validierungsjahr."""
    rows, cache = [], {}
    for years in FORECAST_GRID["archive_years"]:
        for k in FORECAST_GRID["n_analogs"]:
            params = {
                "climatology": {"archive_years": years,
                                "seasonal_window_days": FORECAST_PARAMS["climatology"]["seasonal_window_days"]},
                "analog": {**FORECAST_PARAMS["analog"], "archive_years": years, "n_analogs": k},
            }
            forecasts, _, _ = build_forecasts(site_id, history, observations, params=params)
            scored = with_errors(forecasts, truth, site_id)
            cache[(years, k)] = scored
            validation = scored.loc[scored["target_year"] == VALIDATION_YEAR]
            for method in ("climatology", "analog"):
                if method == "climatology" and k != FORECAST_GRID["n_analogs"][0]:
                    continue  # Klimatologie hängt nicht von k ab
                stream = validation.loc[validation["requested_method"] == method]
                rows.append({
                    "method": method, "archive_years": years,
                    "n_analogs": k if method == "analog" else None,
                    **metrics(stream, sigma),
                })
    return pd.DataFrame(rows), cache


def select(grid: pd.DataFrame, method: str) -> pd.Series:
    """Bester Score; bei Gleichstand weniger Jahre, dann weniger Analoge."""
    part = grid.loc[grid["method"] == method].copy()
    part["n_sort"] = part["n_analogs"].fillna(0)
    part["score_rounded"] = part["score"].round(6)
    return part.sort_values(["score_rounded", "archive_years", "n_sort"]).iloc[0]


def grouped_rmse(frame: pd.DataFrame, by: str) -> pd.DataFrame:
    rows = []
    for (method, key), part in frame.groupby(["requested_method", by]):
        rows.append({"method": method, by: key,
                     **{v: float(np.sqrt((part[f"{v}_error"] ** 2).mean())) for v in VARIABLES}})
    return pd.DataFrame(rows)


def daily_comparison(test: pd.DataFrame, sigma: dict, better: str = "analog",
                     reference: str = "climatology") -> float:
    """Anteil der Zieltage, an denen `better` den kleineren Tages-Score hat als `reference`."""
    daily = {}
    for method, part in test.groupby("requested_method"):
        per_day = part.groupby("target_day").apply(
            lambda d: np.mean([np.sqrt((d[f"{v}_error"] ** 2).mean()) / sigma[v] for v in VARIABLES]),
            include_groups=False,
        )
        daily[method] = per_day
    return float((daily[better] < daily[reference]).mean())


def stored_matches_recomputed(db_path, site_id, recomputed: pd.DataFrame) -> bool:
    """Gespeicherte Prognosen (main.py) == Neuberechnung mit FORECAST_PARAMS?"""
    with duckdb.connect(str(db_path), read_only=True) as con:
        stored = con.execute(
            "SELECT requested_method, issue_time, target_time, air_temperature, "
            "relative_humidity, shortwave_radiation FROM weather_forecast WHERE site_id = ?",
            [site_id],
        ).df()
    stored["issue_time"] = pd.to_datetime(stored["issue_time"], utc=True)
    stored["target_time"] = pd.to_datetime(stored["target_time"], utc=True)
    key = ["requested_method", "issue_time", "target_time"]
    merged = stored.merge(recomputed[key + VARIABLES], on=key, suffixes=("", "_new"))
    return len(merged) == len(stored) == len(recomputed) and bool(np.allclose(
        merged[VARIABLES].to_numpy(float), merged[[f"{v}_new" for v in VARIABLES]].to_numpy(float)
    ))


def plot_all(grid, by_horizon, by_month, skill, output_dir: Path) -> None:
    colors = {"climatology": "#7a7a7a", "analog": "#1f77b4", "persistence": "#ff7f0e"}

    fig, ax = plt.subplots(figsize=(8.5, 4))
    clim = grid.loc[grid["method"] == "climatology"]
    ax.plot(clim["archive_years"], clim["score"], "o--", color=colors["climatology"], label="Klimatologie")
    for k, marker in zip(FORECAST_GRID["n_analogs"], "s^D"):
        part = grid.loc[(grid["method"] == "analog") & (grid["n_analogs"] == k)]
        ax.plot(part["archive_years"], part["score"], marker + "-", label=f"Analog, k = {k}")
    ax.set(xlabel="Archivlänge [Jahre]", ylabel="mittlerer normierter RMSE",
           title=f"Validierung {VALIDATION_YEAR}: Parametervarianten (kleiner = besser)")
    ax.set_xticks(FORECAST_GRID["archive_years"])
    ax.grid(alpha=0.3)
    ax.legend(loc="center left", bbox_to_anchor=(1.01, 0.5))
    fig.tight_layout()
    fig.savefig(output_dir / "validation_grid.png", dpi=150)
    plt.close(fig)

    for frame, by, xlabel, name in (
        (by_horizon, "horizon_hours", "Prognosehorizont [h] (12 h = 00 Uhr des Zieltags)", "test_rmse_by_horizon.png"),
        (by_month, "target_month", "Monat", "test_rmse_by_month.png"),
    ):
        fig, axes = plt.subplots(1, 3, figsize=(13, 3.8))
        for ax, v in zip(axes, VARIABLES):
            for method in METHODS:
                part = frame.loc[frame["method"] == method]
                ax.plot(part[by], part[v], "o-" if by == "target_month" else "-",
                        color=colors[method], label=METHOD_LABELS[method])
            ax.set(title=f"RMSE {LABELS[v]}", xlabel=xlabel)
            ax.grid(alpha=0.3)
        axes[0].legend()
        fig.suptitle(f"Testjahr {TEST_YEAR}")
        fig.tight_layout()
        fig.savefig(output_dir / name, dpi=150)
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4))
    width = 0.27
    for i, (better, reference) in enumerate(COMPARISONS):
        values = [skill[(better, reference)][v] for v in VARIABLES]
        positions = np.arange(len(VARIABLES)) + (i - 1) * width
        ax.bar(positions, values, width, label=f"{METHOD_LABELS[better]} vs. {METHOD_LABELS[reference]}")
    ax.set_xticks(np.arange(len(VARIABLES)), [LABELS[v] for v in VARIABLES])
    ax.axhline(0, color="black", linewidth=0.8)
    ax.legend(fontsize=8)
    ax.set(ylabel="Skill-Score (> 0: erstes Verfahren besser)",
           title=f"Testjahr {TEST_YEAR}: Skill-Scores (Persistenz nachträglich ergänzt)")
    ax.grid(alpha=0.3, axis="y")
    fig.tight_layout()
    fig.savefig(output_dir / "test_skill.png", dpi=150)
    plt.close(fig)


def table(frame: pd.DataFrame, digits: int = 3) -> str:
    """Einfache Markdown-Tabelle (ohne zusätzliche Abhängigkeit)."""
    cols = list(frame.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for row in frame.itertuples(index=False):   # erhält die Datentypen je Spalte
        cells = [f"{x:.{digits}f}" if isinstance(x, float) else str(x) for x in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def run(site_id: str = "Fox", db_path: Path = ROOT / "corpus" / "energy.duckdb",
        output_dir: Path = OUTPUT_DIR) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    history, weather = load_inputs(db_path, site_id)
    truth = weather[["timestamp", *VARIABLES]]
    observations = pd.concat([history, weather], ignore_index=True)

    schedule, _ = forecast_schedule(site_id)
    cutoff = schedule["issue_time"].min()
    reference30 = reference_basis(history, site_id, cutoff, max(FORECAST_GRID["archive_years"]))
    sigma = {v: float(reference30[v].std(ddof=0)) for v in VARIABLES}

    # 1) Validierung 2016: Varianten vergleichen und auswählen
    grid, cache = evaluate_grid(site_id, history, observations, truth, sigma)
    best_clim, best_analog = select(grid, "climatology"), select(grid, "analog")
    selected = {
        "climatology": {"archive_years": int(best_clim["archive_years"]),
                        "seasonal_window_days": FORECAST_PARAMS["climatology"]["seasonal_window_days"]},
        "analog": {**FORECAST_PARAMS["analog"], "archive_years": int(best_analog["archive_years"]),
                   "n_analogs": int(best_analog["n_analogs"])},
    }

    # 2) Test 2017: gewählte Konfigurationen, identische Zielstunden
    clim_part = cache[(selected["climatology"]["archive_years"], FORECAST_GRID["n_analogs"][0])]
    analog_part = cache[(selected["analog"]["archive_years"], selected["analog"]["n_analogs"])]
    test = pd.concat([
        clim_part.loc[(clim_part["requested_method"] == "climatology") & (clim_part["target_year"] == TEST_YEAR)],
        analog_part.loc[(analog_part["requested_method"] == "analog") & (analog_part["target_year"] == TEST_YEAR)],
    ], ignore_index=True)
    targets = {m: set(p["target_time"]) for m, p in test.groupby("requested_method")}
    if targets["climatology"] != targets["analog"]:
        raise ValueError("Verfahren werden nicht auf identischen Zielstunden verglichen")
    if test["is_fallback"].any():
        raise ValueError("Fallback im Testzeitraum: Vergleich nicht unter identischen Bedingungen")

    # 2b) Persistenz – nachträglich ergänzter Vergleich, identische Zielstunden,
    #     nur Werte vor dem Prognosezeitpunkt (siehe src/forecast/persistence.py)
    _, all_targets = forecast_schedule(site_id)
    persistence = persistence_forecast(
        observations, all_targets.loc[all_targets["target_time"].isin(targets["analog"])]
    )
    if not persistence["available"].all():
        raise ValueError("Persistenz: Quellstunden fehlen im Testzeitraum")
    persistence_rows = persistence.drop(columns=["source_time", "available"]).assign(
        site_id=site_id, requested_method="persistence", method="persistence", is_fallback=False)
    test = pd.concat([test, with_errors(persistence_rows, truth, site_id)], ignore_index=True)
    targets = {m: set(p["target_time"]) for m, p in test.groupby("requested_method")}
    if not targets["persistence"] == targets["analog"] == targets["climatology"]:
        raise ValueError("Verfahren werden nicht auf identischen Zielstunden verglichen")

    overall = pd.DataFrame([
        {"method": m, **metrics(test.loc[test["requested_method"] == m], sigma)}
        for m in METHODS
    ])
    rmse = overall.set_index("method")
    skill = {}
    for better, reference in COMPARISONS:
        skill[(better, reference)] = {
            v: float(1 - rmse.loc[better, f"{v}_rmse"] / rmse.loc[reference, f"{v}_rmse"])
            for v in VARIABLES
        }
        skill[(better, reference)]["score"] = float(
            1 - rmse.loc[better, "score"] / rmse.loc[reference, "score"])
    skill_table = pd.DataFrame([
        {"vergleich": f"{better} vs. {reference}", **values}
        for (better, reference), values in skill.items()
    ])
    by_horizon = grouped_rmse(test, "horizon_hours")
    by_month = grouped_rmse(test, "target_month")
    share_days = {f"{b}_better_than_{r}": daily_comparison(test, sigma, b, r) for b, r in COMPARISONS}
    share_days_analog_better = share_days["analog_better_than_climatology"]

    # 3) Konsistenz mit den in main.py gespeicherten Prognosen
    config_matches = selected == FORECAST_PARAMS
    stored_ok = None
    if config_matches:
        recomputed = pd.concat([
            clim_part.loc[clim_part["requested_method"] == "climatology"],
            analog_part.loc[analog_part["requested_method"] == "analog"],
        ])
        stored_ok = stored_matches_recomputed(db_path, site_id, recomputed)

    grid.to_csv(output_dir / "validation_grid.csv", index=False)
    overall.to_csv(output_dir / "test_overall.csv", index=False)
    by_horizon.to_csv(output_dir / "test_rmse_by_horizon.csv", index=False)
    by_month.to_csv(output_dir / "test_rmse_by_month.csv", index=False)
    skill_table.to_csv(output_dir / "test_skill.csv", index=False)
    plot_all(grid, by_horizon, by_month, skill, output_dir)

    result = {
        "site_id": site_id,
        "validation_year": VALIDATION_YEAR,
        "test_year": TEST_YEAR,
        "cutoff_utc": cutoff.isoformat(),
        "sigma_30y": sigma,
        "selected_parameters": selected,
        "config_matches_selection": config_matches,
        "stored_forecasts_match_recomputation": stored_ok,
        "test_target_hours_per_method": len(targets["analog"]),
        "skill": {f"{b}_vs_{r}": values for (b, r), values in skill.items()},
        "share_days_analog_better": share_days_analog_better,
        "share_days": share_days,
        "persistence_note": "Persistenz nachträglich ergänzt; nur Testjahr; "
                            "nicht Teil der produktiven Fallback-Hierarchie",
    }
    (output_dir / "selected_parameters.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_summary(output_dir, result, grid, overall, by_month, skill_table)
    return result


def write_summary(output_dir: Path, result: dict, grid, overall, by_month, skill_table) -> None:
    show = overall.copy()
    show.insert(0, "Verfahren", show.pop("method").map(METHOD_LABELS))
    grid_show = grid[["method", "archive_years", "n_analogs", "score",
                      *[f"{v}_rmse" for v in VARIABLES]]].copy()
    grid_show["method"] = grid_show["method"].map(METHOD_LABELS)
    grid_show["n_analogs"] = grid_show["n_analogs"].map(lambda x: "–" if pd.isna(x) else int(x))
    month = by_month.pivot(index="target_month", columns="method", values=VARIABLES)
    month.columns = [f"{v} {METHOD_LABELS[m]}" for v, m in month.columns]
    sel = result["selected_parameters"]
    lines = [
        "# Evaluation der Ersatzwetterprognosen",
        "",
        "> Bewertet wird ausschließlich die Qualität der **Wetter-Ersatzprognosen** gegen "
        "ERA5-Reanalysedaten – **nicht** die Qualität einer späteren Lastprognose.",
        "",
        "## Aufbau",
        f"- Prognose täglich 12:00 lokal für die 24 Stunden des Folgetags (Horizont 12–35 h).",
        f"- Referenzbasis: ERA5 1986–2015, nur vollständige Tage vor dem Stichtag "
        f"{result['cutoff_utc']} (erster Prognosezeitpunkt).",
        "- Die vergangenen 48 h des Analogverfahrens stammen aus ERA5 und **simulieren** "
        "zeitnah verfügbare Beobachtungen; ERA5 ist operativ nicht sofort verfügbar.",
        f"- Parameterwahl nur auf {result['validation_year']}, Test nur auf {result['test_year']} "
        "mit den gewählten Konfigurationen; identische Zielstunden "
        f"({result['test_target_hours_per_method']} je Verfahren), kein Fallback im Testzeitraum.",
        "- Kriterium: mittlerer normierter RMSE (RMSE / Standardabweichung der 30-jährigen "
        "Referenz, gemittelt über Temperatur, Luftfeuchte, Strahlung).",
        "",
        f"## Validierung {result['validation_year']} (Parameterwahl)",
        table(grid_show),
        "",
        f"**Gewählt:** Klimatologie {sel['climatology']['archive_years']} Jahre; "
        f"Analogverfahren {sel['analog']['archive_years']} Jahre, k = {sel['analog']['n_analogs']}. "
        f"Konfiguration in `src/config.py` entspricht der Auswahl: "
        f"{'ja' if result['config_matches_selection'] else 'NEIN – bitte anpassen'}.",
        "",
        f"## Test {result['test_year']} (unabhängige Evaluation)",
        table(show),
        "",
        "Die **Persistenz (24 h)** wurde nachträglich als sehr einfache Vergleichsbasis "
        "ergänzt (letztes vollständiges 24-h-Fenster vor dem Prognosezeitpunkt, je lokaler "
        "Stunde). Sie beeinflusst die Parameterwahl nicht und ist kein Teil der produktiven "
        "Fallback-Hierarchie.",
        "",
        "**Skill-Scores** (1 − RMSE Verfahren / RMSE Referenz; > 0: Verfahren besser):",
        "",
        table(skill_table),
        "",
        "Anteil der Testtage mit kleinerem Tages-Score: " + "; ".join(
            f"{k.replace('_better_than_', ' besser als ')}: {v:.1%}"
            for k, v in result["share_days"].items()),
        "",
        f"### RMSE nach Monat ({result['test_year']})",
        table(month.reset_index().rename(columns={"target_month": "Monat"}), 2),
        "",
        "Diagramme: `validation_grid.png`, `test_rmse_by_horizon.png`, "
        "`test_rmse_by_month.png`, `test_skill.png`.",
        "",
        f"Gespeicherte Prognosen (main.py) stimmen mit der Neuberechnung überein: "
        f"{result['stored_forecasts_match_recomputation']}",
    ]
    (output_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    outcome = run()
    print(json.dumps(outcome, indent=2, ensure_ascii=False))
