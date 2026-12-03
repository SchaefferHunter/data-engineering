"""DDL: immer eine neue Datenbankdatei erstellen, kein IF NOT EXISTS."""

from pathlib import Path
import duckdb


def create_database(db_path: Path, *, with_constraints: bool = True) -> Path:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if db_path.exists():
        raise FileExistsError(f"Vorläufige Datenbank existiert bereits: {db_path}")

    pk_site = ", PRIMARY KEY (site_id)" if with_constraints else ""
    pk_building = ", PRIMARY KEY (building_id)" if with_constraints else ""
    pk_energy = ", PRIMARY KEY (building_id, timestamp)" if with_constraints else ""
    pk_weather = ", PRIMARY KEY (site_id, timestamp)" if with_constraints else ""
    fk_building = ", FOREIGN KEY (site_id) REFERENCES site(site_id)" if with_constraints else ""
    fk_energy = ", FOREIGN KEY (building_id) REFERENCES building(building_id)" if with_constraints else ""
    fk_weather = ", FOREIGN KEY (site_id) REFERENCES site(site_id)" if with_constraints else ""
    pk_history = ", PRIMARY KEY (site_id, timestamp)" if with_constraints else ""
    fk_history = ", FOREIGN KEY (site_id) REFERENCES site(site_id)" if with_constraints else ""
    pk_forecast = (", PRIMARY KEY (site_id, requested_method, issue_time, target_time)"
                   if with_constraints else "")
    pk_analogs = ", PRIMARY KEY (site_id, issue_time, rank)" if with_constraints else ""
    fk_site = ", FOREIGN KEY (site_id) REFERENCES site(site_id)" if with_constraints else ""

    con = duckdb.connect(str(db_path))
    try:
        con.execute("SET TimeZone = 'UTC'")
        # Reihenfolge: site -> building -> energy -> weather
        con.execute(f"""
            CREATE TABLE site (
                site_id VARCHAR NOT NULL,
                latitude DOUBLE NOT NULL,
                longitude DOUBLE NOT NULL,
                source_utc_offset_hours SMALLINT NOT NULL,
                iana_timezone VARCHAR NOT NULL
                {pk_site}
            )
        """)
        con.execute(f"""
            CREATE TABLE building (
                building_id VARCHAR NOT NULL,
                site_id VARCHAR NOT NULL,
                primaryspaceusage VARCHAR,
                sqm DOUBLE NOT NULL
                {pk_building}{fk_building}
            )
        """)
        con.execute(f"""
            CREATE TABLE energy (
                building_id VARCHAR NOT NULL,
                timestamp TIMESTAMPTZ NOT NULL,
                consumption DOUBLE
                {pk_energy}{fk_energy}
            )
        """)
        con.execute(f"""
            CREATE TABLE weather (
                site_id VARCHAR NOT NULL,
                timestamp TIMESTAMPTZ NOT NULL,
                air_temperature DOUBLE,
                relative_humidity DOUBLE,
                shortwave_radiation DOUBLE
                {pk_weather}{fk_weather}
            )
        """)
        # ERA5-Wetterhistorie (Referenzbasis für spätere Ersatzwetterverfahren).
        # Gleiche Typen/Einheiten wie weather; Werte sind Pflicht (keine Lücken).
        con.execute(f"""
            CREATE TABLE weather_history (
                site_id VARCHAR NOT NULL,
                timestamp TIMESTAMPTZ NOT NULL,
                air_temperature DOUBLE NOT NULL,
                relative_humidity DOUBLE NOT NULL,
                shortwave_radiation DOUBLE NOT NULL
                {pk_history}{fk_history}
            )
        """)
        # Ersatzwetterprognosen, getrennt von den ERA5-Reanalysedaten.
        # requested_method: angeforderter Prognosestrom; method: tatsächlich
        # verwendetes Verfahren (Fallback: climatology + is_fallback = TRUE).
        con.execute(f"""
            CREATE TABLE weather_forecast (
                site_id VARCHAR NOT NULL,
                requested_method VARCHAR NOT NULL,
                method VARCHAR NOT NULL,
                is_fallback BOOLEAN NOT NULL,
                issue_time TIMESTAMPTZ NOT NULL,
                target_time TIMESTAMPTZ NOT NULL,
                horizon_hours SMALLINT NOT NULL,
                air_temperature DOUBLE NOT NULL,
                relative_humidity DOUBLE NOT NULL,
                shortwave_radiation DOUBLE NOT NULL,
                archive_years SMALLINT NOT NULL,
                seasonal_window_days SMALLINT NOT NULL,
                analog_window_hours SMALLINT,
                n_analogs SMALLINT
                {pk_forecast}{fk_site}
            )
        """)
        # Gewählte Analogtage je Analogprognose (Nachvollziehbarkeit, Leckageprüfung)
        con.execute(f"""
            CREATE TABLE weather_forecast_analogs (
                site_id VARCHAR NOT NULL,
                issue_time TIMESTAMPTZ NOT NULL,
                rank SMALLINT NOT NULL,
                analog_issue_time TIMESTAMPTZ NOT NULL,
                rmse DOUBLE NOT NULL
                {pk_analogs}{fk_site}
            )
        """)
    finally:
        con.close()

    return db_path
