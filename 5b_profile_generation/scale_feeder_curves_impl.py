# -*- coding: utf-8 -*-
"""
Created on Mon Mar 24 00:41:05 2025

@author: luisfernando
"""

import pandas as pd
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from pipeline_utils import eulp_parquet_folder, load_config, load_feeder_registry, resolve_work_path
import building_list

START_PROCESS = time.time()
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))

cfg = load_config()
STATE = cfg['state']
SEASON = cfg['season']
DOWNLOAD_DATE = cfg['eulp_download_date']
STR_STATE = STATE
registry = load_feeder_registry()

SUMMARY_CSV = resolve_work_path("parsed_loads_SUMMARY.csv")
SUMMARY_XLSX = resolve_work_path("parsed_loads_PIVOT.xlsx")

if os.path.exists(SUMMARY_CSV):
    df_summary = pd.read_csv(SUMMARY_CSV)
elif os.path.exists(SUMMARY_XLSX):
    print("Warning: reading legacy xlsx; run generate_loads_pivot.py to produce CSV")
    df_summary = pd.read_excel(SUMMARY_XLSX, sheet_name="SUMMARY_COPY_PASTE")
else:
    raise FileNotFoundError(
        "Neither parsed_loads_SUMMARY.csv nor parsed_loads_PIVOT.xlsx found. "
        "Run: python 0_download_smartds/scan_feeders.py then generate_loads_pivot.py"
    )

if "Parquet_Name" not in df_summary.columns:
    df_summary["Parquet_Name"] = df_summary["Yearly_Type"] + "_" + df_summary["Yearly_Number"].astype(str) + ".parquet"

# Load commercial and residential mapping files
commercial_file = STR_STATE + "_final_commercial.csv"
residential_file = STR_STATE + "_final_residential.csv"
df_commercial = pd.read_csv(resolve_work_path("4_quota_assignment", commercial_file))
df_residential = pd.read_csv(resolve_work_path("4_quota_assignment", residential_file))

relevant_feeders = list(
    entry["feeder_name"]
    for entry in registry["feeders"]
)

df_filtered = df_summary[df_summary["Feeder"].isin(relevant_feeders)].copy()

# Initialize empty list to store results
merged_results = []

# Iterate over each feeder separately
for feeder in relevant_feeders:
    df_feeder = df_filtered[df_filtered["Feeder"] == feeder].copy()  # Ensure it's a copy

    # print('get here')
    # sys.exit()

    # Merge with final_commercial and final_residential to get bldg_id
    # building_assignment given: a row per building of a shape, and the final rows of this feeder's own buildings
    df_feeder, feeder_commercial, feeder_residential = building_list.feeder_frames(
        cfg, feeder, df_feeder, df_commercial, df_residential)
    commercial_merged_raw = df_feeder.merge(feeder_commercial, left_on=["Parquet_Name"], right_on=["Chosen_Parquet"], how="left")
    residential_merged_raw = df_feeder.merge(feeder_residential, left_on=["Parquet_Name"], right_on=["Chosen_Parquet"], how="left")

    # Count before dropping NaNs
    initial_commercial_rows = len(commercial_merged_raw)
    initial_residential_rows = len(residential_merged_raw)

    # Drop NaNs from critical columns
    commercial_merged = commercial_merged_raw.dropna(subset=["bldg_id"]).copy()
    residential_merged = residential_merged_raw.dropna(subset=["bldg_id"]).copy()

    # Count dropped rows
    dropped_commercial_rows = initial_commercial_rows - len(commercial_merged)
    dropped_residential_rows = initial_residential_rows - len(residential_merged)

    # Assign folder paths using `.assign()`
    commercial_merged = commercial_merged.assign(Parquet_Folder=eulp_parquet_folder(cfg, "commercial"))
    residential_merged = residential_merged.assign(Parquet_Folder=eulp_parquet_folder(cfg, "residential"))

    residential_merged_index = residential_merged.index.tolist()
    residential_merged_index_len = len(residential_merged_index)
    commercial_merged_index = commercial_merged.index.tolist()
    commercial_merged_index_len = len(commercial_merged_index)

    # Combine results
    merged_results.append(commercial_merged)
    merged_results.append(residential_merged)

    print(f"Feeder: {feeder}")
    print(f"Dropped commercial rows (residential complement): {dropped_commercial_rows} | {residential_merged_index_len}")
    print(f"Dropped residential rows (commercial complement): {dropped_residential_rows} | {commercial_merged_index_len}")
    print('\n')

    # print('check it up until here 1')
    # sys.exit()

# print('check it up until here 2')
# sys.exit()

# Concatenate all processed feeder results
df_result = pd.concat(merged_results, ignore_index=True)

# Extract parquet filename format (from bldg_id)
def extract_parquet_filename(bldg_id):
    if pd.notna(bldg_id):
        return f"{int(bldg_id)}-0.parquet"  # Convert to integer before formatting
    return None

df_result["Parquet_File"] = df_result["bldg_id"].apply(extract_parquet_filename)

# Save results of detailed merged
df_result.to_csv(
    resolve_work_path("5b_profile_generation", STR_STATE + "_parquet_and_bldgs.csv"),
    index=False,
)

# print('what happened up until here')
# sys.exit()

# Aggregate how many times each parquet file is needed per feeder
df_summary_result = df_result.groupby(["Feeder", "Parquet_Folder", "Parquet_File"])['REAL_LOAD_COUNT'].sum().reset_index()

# Save results
df_summary_result.to_csv(
    resolve_work_path("5b_profile_generation", STR_STATE + "_required_parquets_per_feeder.csv"),
    index=False,
)

END_PROCESS = time.time()
TIME_ELAPSED = -START_PROCESS + END_PROCESS
print(str(TIME_ELAPSED) + ' seconds /', str(TIME_ELAPSED/60) + ' minutes.')

