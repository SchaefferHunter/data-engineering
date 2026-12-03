import pandas as pd

def transform_buildings(
    metadata: pd.DataFrame,
    building_ids: list[str]
) -> pd.DataFrame:

    metadata_filtered = metadata[
        metadata["building_id"].isin(building_ids)
    ]

    columns = ["building_id", "site_id", "primaryspaceusage", "sqm"]

    return metadata_filtered[columns].copy()