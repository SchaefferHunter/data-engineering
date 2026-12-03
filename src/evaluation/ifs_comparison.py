"""Vergleich ERA5 vs. ECMWF IFS und Auswirkung auf das Analogverfahren.

Aufruf im Projektverzeichnis (nach main.py und archiviertem IFS-Abruf):
python -m src.evaluation.ifs_comparison

1. Modellunterschiede: IFS gegen ERA5 im gemeinsamen Zeitraum (ab 2017,
   dem Beginn der IFS-Daten bei Open-Meteo) – MAE, RMSE, Bias (IFS - ERA5).
2. Analogverfahren einmal mit ERA5, einmal mit IFS als Eingabe für das
   48-h-Suchfenster; identische ERA5-Referenzbasis und unveränderte
   FORECAST_PARAMS (gewählt auf 2016). Vergleich auf identischen Zielstunden
   2017 gegen ERA5; Modelle werden im Suchfenster nicht gemischt.

Verfügbarkeit: Ein heutiger Archivabruf zeigt nur die rückblickende
Verfügbarkeit. Ob diese IFS-Werte zum damaligen Prognosezeitpunkt bereits
vorlagen, ist damit nicht belegt.
"""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from src.config import FORECAST_PARAMS, TEST_YEAR  # noqa: E402
from src.evaluation.forecast_evaluation import (  # noqa: E402
    LABELS, ROOT, load_inputs, metrics, table, with_errors,
)
from src.extract.open_meteo import IFS_MODEL, archive_directory, verify_weather_archive  # noqa: E402
from src.forecast.common import forecast_schedule, reference_basis, site_timezone  # noqa: E402
from src.forecast.forecasts import build_forecasts  # noqa: E402
from src.forecast.persistence import persistence_forecast  # noqa: E402
from src.transform.weather import transform_weather  # noqa: E402
from src.validation.weather_history import VARIABLES  # noqa: E402

OUTPUT_DIR = ROOT / "output" / "ifs_comparison"


def latest_ifs_archive(site_id: str) -> tuple[pd.DataFrame, dict, Path]:
    candidates = sorted(archive_directory(site_id, IFS_MODEL).glob("*.raw.json"))
    if not candidates:
        raise FileNotFoundError("Kein archivierter IFS-Abruf vorhanden")
    raw_path = candidates[-1]
    metadata = verify_weather_archive(raw_path, site_id, IFS_MODEL)
    return transform_weather(raw_path), metadata, raw_path


def model_differences(era5: pd.DataFrame, ifs: pd.DataFrame, site_id: str) -> tuple:
    both = era5.merge(ifs, on="timestamp", suffixes=("_era5", "_ifs")).dropna()
    local = both["timestamp"].dt.tz_convert(site_timezone(site_id))
    rows, by_hour = [], []
    for v in VARIABLES:
        diff = both[f"{v}_ifs"] - both[f"{v}_era5"]
        rows.append({
            "variable": v, "hours": len(both),
            "mae": float(diff.abs().mean()), "rmse": float(np.sqrt((diff ** 2).mean())),
            "bias_ifs_minus_era5": float(diff.mean()),
            "correlation": float(both[f"{v}_ifs"].corr(both[f"{v}_era5"])),
        })
        by_hour.append(diff.groupby(local.dt.hour).mean().rename(v))
    period = (both["timestamp"].min().isoformat(), both["timestamp"].max().isoformat())
    return pd.DataFrame(rows), pd.concat(by_hour, axis=1), period


def analog_overlap(analogs_a: pd.DataFrame, analogs_b: pd.DataFrame, issues: set) -> float:
    """Mittlerer Anteil gleicher Analogtage je Prognose (0 = keine, 1 = identisch)."""
    a = analogs_a.groupby("issue_time")["analog_issue_time"].apply(set)
    b = analogs_b.groupby("issue_time")["analog_issue_time"].apply(set)
    shares = [len(a[i] & b[i]) / len(a[i]) for i in issues]
    return float(np.mean(shares))


def run(site_id: str = "Fox", db_path: Path = ROOT / "corpus" / "energy.duckdb",
        output_dir: Path = OUTPUT_DIR) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    history, weather = load_inputs(db_path, site_id)
    ifs, ifs_metadata, ifs_path = latest_ifs_archive(site_id)
    era5_all = pd.concat([history, weather], ignore_index=True)

    # 1) Modellunterschiede im gemeinsamen Zeitraum
    differences, bias_by_hour, period = model_differences(
        weather[["timestamp", *VARIABLES]], ifs[["timestamp", *VARIABLES]], site_id)

    # 2) Analogverfahren mit ERA5- bzw. IFS-Suchfenster (keine Modellmischung)
    era5_run, era5_analogs, _ = build_forecasts(site_id, history, era5_all)
    ifs_run, ifs_analogs, info = build_forecasts(site_id, history, ifs)
    truth = weather[["timestamp", *VARIABLES]]
    local_year = lambda f: f["target_time"].dt.tz_convert(site_timezone(site_id)).dt.year  # noqa: E731
    ifs_ok = ifs_run.loc[(ifs_run["requested_method"] == "analog") & ~ifs_run["is_fallback"]
                         & (local_year(ifs_run) == TEST_YEAR)]
    common = set(ifs_ok["target_time"])
    issues = set(ifs_ok["issue_time"])
    excluded_days = int(
        ifs_run.loc[(ifs_run["requested_method"] == "analog") & (local_year(ifs_run) == TEST_YEAR)
                    & ifs_run["is_fallback"], "issue_time"].nunique())

    schedule, all_targets = forecast_schedule(site_id)
    reference30 = reference_basis(history, site_id, schedule["issue_time"].min(), 30)
    sigma = {v: float(reference30[v].std(ddof=0)) for v in VARIABLES}

    # Persistenz (ERA5) auf denselben Zielstunden: alle Verfahren auf identischer Basis
    persistence = persistence_forecast(era5_all, all_targets.loc[all_targets["target_time"].isin(common)])
    if not persistence["available"].all():
        raise ValueError("Persistenz: Quellstunden fehlen")
    variants = {
        "climatology": era5_run.loc[era5_run["requested_method"] == "climatology"],
        "persistence": persistence.drop(columns=["source_time", "available"]).assign(
            site_id=site_id, requested_method="persistence", method="persistence", is_fallback=False),
        "analog_era5_input": era5_run.loc[era5_run["requested_method"] == "analog"],
        "analog_ifs_input": ifs_run.loc[ifs_run["requested_method"] == "analog"],
    }
    scored = {}
    for name, frame in variants.items():
        part = frame.loc[frame["target_time"].isin(common)]
        if set(part["target_time"]) != common or len(part) != len(common) or part["is_fallback"].any():
            raise ValueError(f"{name}: nicht auf identischen Zielstunden vergleichbar")
        scored[name] = with_errors(part, truth, site_id)
    comparison = pd.DataFrame([{"variant": n, **metrics(f, sigma)} for n, f in scored.items()])
    rmse = comparison.set_index("variant")
    delta = {v: float(rmse.loc["analog_ifs_input", f"{v}_rmse"] - rmse.loc["analog_era5_input", f"{v}_rmse"])
             for v in VARIABLES}
    skill_ifs_vs_clim = {v: float(1 - rmse.loc["analog_ifs_input", f"{v}_rmse"]
                                  / rmse.loc["climatology", f"{v}_rmse"]) for v in VARIABLES}
    overlap = analog_overlap(era5_analogs, ifs_analogs, issues)
    horizon = pd.concat([
        f.groupby("horizon_hours").apply(
            lambda d: pd.Series({v: np.sqrt((d[f"{v}_error"] ** 2).mean()) for v in VARIABLES}),
            include_groups=False).assign(variant=n)
        for n, f in scored.items()
    ]).reset_index()

    differences.to_csv(output_dir / "model_differences.csv", index=False)
    bias_by_hour.to_csv(output_dir / "model_bias_by_local_hour.csv")
    comparison.to_csv(output_dir / "analog_input_comparison.csv", index=False)
    horizon.to_csv(output_dir / "analog_input_rmse_by_horizon.csv", index=False)
    plot(bias_by_hour, horizon, output_dir)

    result = {
        "site_id": site_id,
        "ifs_archive": ifs_path.relative_to(ROOT).as_posix(),
        "ifs_archive_sha256": ifs_metadata["sha256"],
        "ifs_retrieved_at": ifs_metadata["fetched_at"],
        "ifs_model": ifs_metadata["params"]["models"],
        "common_period_utc": period,
        "test_year": TEST_YEAR,
        "compared_target_hours": len(common),
        "compared_target_days": len(common) // 24,
        "identical_target_hours_all_variants": True,   # geprüft (Abbruch sonst)
        "excluded_target_days_ifs_window_incomplete": excluded_days,
        "parameters": FORECAST_PARAMS,
        "rmse_change_ifs_minus_era5_input": delta,
        "skill_analog_ifs_input_vs_climatology": skill_ifs_vs_clim,
        "mean_share_identical_analog_days": overlap,
        "availability_note": "Rückblickender Archivabruf; die damalige Echtzeit-Verfügbarkeit "
                             "der IFS-Werte ist dadurch nicht belegt.",
    }
    (output_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                                           encoding="utf-8")
    write_summary(output_dir, result, differences, comparison)
    return result


def plot(bias_by_hour: pd.DataFrame, horizon: pd.DataFrame, output_dir: Path) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(13, 3.6))
    for ax, v in zip(axes, VARIABLES):
        ax.bar(bias_by_hour.index, bias_by_hour[v], color="#9467bd")
        ax.axhline(0, color="black", linewidth=0.8)
        ax.set(title=f"Bias IFS − ERA5: {LABELS[v]}", xlabel="lokale Stunde")
        ax.grid(alpha=0.3, axis="y")
    fig.suptitle(f"Modellunterschiede {TEST_YEAR} (Standort Fox)")
    fig.tight_layout()
    fig.savefig(output_dir / "model_bias_by_hour.png", dpi=150)
    plt.close(fig)

    styles = {"persistence": ("#ff7f0e", "-.", "Persistenz (24 h)"),
              "analog_era5_input": ("#1f77b4", "-", "Analog, Eingabe ERA5"),
              "analog_ifs_input": ("#2ca02c", "--", "Analog, Eingabe IFS"),
              "climatology": ("#7a7a7a", ":", "Klimatologie")}
    fig, axes = plt.subplots(1, 3, figsize=(13, 3.8))
    for ax, v in zip(axes, VARIABLES):
        for name, (color, line, label) in styles.items():
            part = horizon.loc[horizon["variant"] == name]
            ax.plot(part["horizon_hours"], part[v], line, color=color, label=label)
        ax.set(title=f"RMSE {LABELS[v]}", xlabel="Prognosehorizont [h]")
        ax.grid(alpha=0.3)
    axes[0].legend()
    fig.suptitle(f"Analogverfahren mit ERA5- vs. IFS-Suchfenster ({TEST_YEAR}, gegen ERA5)")
    fig.tight_layout()
    fig.savefig(output_dir / "analog_rmse_by_horizon.png", dpi=150)
    plt.close(fig)


def write_summary(output_dir: Path, result: dict, differences, comparison) -> None:
    lines = [
        "# Vergleich ERA5 und ECMWF IFS",
        "",
        "> Bewertet wird nur die Qualität der Wetter-Ersatzprognosen, keine Lastprognose.",
        "",
        f"- IFS-Archiv: `{result['ifs_archive']}` (Modell `{result['ifs_model']}`, "
        f"Abruf {result['ifs_retrieved_at']}, SHA-256 `{result['ifs_archive_sha256'][:16]}…`)",
        f"- Gemeinsamer Zeitraum (UTC): {result['common_period_utc'][0]} bis "
        f"{result['common_period_utc'][1]}",
        f"- {result['availability_note']}",
        "",
        "## 1. Modellunterschiede (IFS − ERA5)",
        table(differences),
        "",
        "## 2. Alle Verfahren auf denselben Zielstunden (inkl. ERA5- vs. IFS-Suchfenster)",
        f"Identische ERA5-Referenzbasis und Parameter (auf 2016 gewählt). **Alle vier Zeilen "
        f"beruhen auf denselben {result['compared_target_days']} Zieltagen "
        f"({result['compared_target_hours']} Zielstunden) {result['test_year']}**; "
        f"{result['excluded_target_days_ifs_window_incomplete']} Zieltage zu Jahresbeginn sind "
        "ausgeschlossen, weil ihr Suchfenster vor dem IFS-Beginn (01.01.2017) liegt "
        "(keine Modellmischung).",
        "",
        table(comparison),
        "",
        "RMSE-Änderung durch IFS-Eingabe (positiv = schlechter): " + ", ".join(
            f"{v}: {d:+.3f}" for v, d in result["rmse_change_ifs_minus_era5_input"].items()),
        "",
        "Skill Analog (IFS-Eingabe) gegenüber Klimatologie: " + ", ".join(
            f"{v}: {s:+.3f}" for v, s in result["skill_analog_ifs_input_vs_climatology"].items()),
        "",
        f"Mittlerer Anteil identischer Analogtage: {result['mean_share_identical_analog_days']:.1%}",
        "",
        "Diagramme: `model_bias_by_hour.png`, `analog_rmse_by_horizon.png`.",
    ]
    (output_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, ensure_ascii=False))
