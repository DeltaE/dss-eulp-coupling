# -*- coding: utf-8 -*-
"""
Created on Sat Apr  5 16:56:09 2025

@author: luisfernando
"""

# -*- coding: utf-8 -*-
"""
Script 2b: For each original Parquet from 'needed_parquets.pkl', 
extract KW/KVAR ratio for the specific timestamps we used in daily slices.

We'll store ratio arrays (and the associated timestamps) in 'kvar_ratios.pkl'.
"""

import os
import pickle
import pyarrow.parquet as pq
import pandas as pd
import numpy as np
import sys
import time
from pathlib import Path

START_PROCESS = time.time()

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(REPO_ROOT))
from pipeline_utils import load_config, resolve_config_path, resolve_day_path, resolve_work_path
from pipeline_utils import STEPS_PER_DAY, horizon_days
from pipeline_utils import growth_on, growth_settings, load_growth, read_growth_plan
import building_list

cfg = load_config()
# Steps of every daily slice: 96 per day of the window (horizon_days in pipeline_config.yaml)
N_STEPS = STEPS_PER_DAY * horizon_days(cfg)

# --- PATCHED: --scenario CLI flag ---
SCENARIO = ""  # baseline unless --scenario is given
for _i, _arg in enumerate(sys.argv):
    if _arg == "--scenario" and _i + 1 < len(sys.argv):
        SCENARIO = sys.argv[_i + 1]
        break
_scen_suffix = f"_{SCENARIO}" if SCENARIO else ""
print(f"\n  Scenario: '{SCENARIO or 'baseline'}'  (suffix: '{_scen_suffix}')")
# --- END PATCH ---

# Adjust these paths:
needed_parquets_path = resolve_work_path("6_kvar_preparation", "needed_parquets.pkl")
# needed_parquets.pkl does not depend on the day; the timestamps and the ratios do
# (resolve_day_path: the mix subtree when PIPELINE_MIX is set, phase mix_days).
timestamp_pickle      = resolve_day_path("5c_csv_conversion", f"folder_timestamps{_scen_suffix}.pkl")
original_parquet_dir = resolve_config_path(cfg["smart_ds_parquet_root"])
kvar_ratios_output    = resolve_day_path("6_kvar_preparation", f"kvar_ratios{_scen_suffix}.pkl")

print(f"Using SMART-DS source parquet root: {original_parquet_dir}")
print(f"Reading timestamps from: {timestamp_pickle}")
print(f"Will write ratios to:    {kvar_ratios_output}")

# Columns in original Parquet representing real & reactive energy (kWh / kvarh)
REAL_COL    = "total_site_electricity_kw"
REACTIVE_COL= "total_site_electricity_kvar"

# 1) Load the needed Parquet list
with open(needed_parquets_path, "rb") as f:
    needed_parquets = pickle.load(f)

print(f"Loaded {len(needed_parquets)} needed Parquets from {needed_parquets_path}")

# 2) Load the folder_timestamps from Script #1
with open(timestamp_pickle, "rb") as f:
    folder_timestamps_raw = pickle.load(f)
print(f"Loaded folder_timestamps from {timestamp_pickle}")

# 3) Convert to a simplified version: one time_list per folder  # NEW
folder_timestamps = {}
for folder_name, file_dict in folder_timestamps_raw.items():  # NEW
    try:
        some_list = list(file_dict.values())[0]  # Take any of the values, assuming all are the same  # NEW
        folder_timestamps[folder_name] = some_list  # NEW
    except Exception as e:
        print(f"⚠️ Could not extract timestamps from {folder_name}: {e}", file=sys.stderr)  # NEW
        sys.exit(1)
        # continue  # NEW

# Load growth (growth.yaml): a building new to a feeder has no SMART-DS parquet. Its
# loadshape takes one constant ratio of kvar to kW at every step, per circuit, from the
# plan of phase growth: {Parquet_Name: {circuit: ratio}}.
GROWTH_RATIOS = {}
_growth = growth_settings(load_growth())
if growth_on(_growth):
    for _circuit, _ratios in read_growth_plan(_growth, "Phase 6")["kvar_ratios"].items():
        for _name, _ratio in _ratios.items():
            GROWTH_RATIOS.setdefault(_name, {})[_circuit] = float(_ratio)

# 4) Prepare to store results
#    kvar_ratios[ "com_12774.parquet" ] = { "some_folder": { "timestamps": [...], "ratios": [...] }, ... }
kvar_ratios = {}

# 5) Main processing loop  # MODIFIED
# for i, (folder_name, time_list) in enumerate(folder_timestamps.items()):  # ✅ same loop
for folder_name, time_list in folder_timestamps.items():  # MODIFIED
    #if i > 0:  # ✅ only allow first iteration
    #    break
    print(f"\n📁 Processing folder: {folder_name}")  # NEW

    for parquet_file in needed_parquets:  # MODIFIED
        if parquet_file in GROWTH_RATIOS:
            # the ratio of this folder's circuit; a circuit that does not use the
            # building takes the first, which no load of it reads
            by_circuit = GROWTH_RATIOS[parquet_file]
            ratio = next((r for c, r in by_circuit.items() if folder_name.startswith(f"{cfg['state']}_{c}_")),
                         next(iter(by_circuit.values())))
            kvar_ratios.setdefault(parquet_file, {})[folder_name] = [ratio] * N_STEPS
            continue
        # building_assignment given: a building of a shape with several buildings takes the ratio of its shape
        full_parquet_path = os.path.join(original_parquet_dir, building_list.shape_parquet(cfg, parquet_file))

        # print('what is the path?')
        # sys.exit()

        if not os.path.exists(full_parquet_path):
            print(f"⚠️ Missing {full_parquet_path}, skipping.", file=sys.stderr)
            sys.exit(1)
            # continue

        try:
            table = pq.read_table(full_parquet_path, columns=["Time", REAL_COL, REACTIVE_COL])
            df_orig = table.to_pandas()

            # print('what are the columns of this dataframe?')
            # sys.exit()

        except Exception as e:
            print(f"⚠️ Error reading {full_parquet_path}: {e}", file=sys.stderr)
            sys.exit(1)
            # continue

        # Optional debug check
        # print(df_orig.columns.tolist()); sys.exit()

        if REAL_COL not in df_orig.columns or REACTIVE_COL not in df_orig.columns:
            print(f"⚠️ {REAL_COL} or {REACTIVE_COL} missing in {parquet_file}, skipping.", file=sys.stderr)
            sys.exit(1)
            # continue
        if "Time" not in df_orig.columns:
            print(f"⚠️ 'timestamp' missing in {parquet_file}, skipping.", file=sys.stderr)
            sys.exit(1)
            # continue

        # df_orig["Time"] = pd.to_datetime(df_orig["Time"])

        # If there's an extra ":00" at the end of the timestamp, fix it
        df_orig["Time"] = df_orig["Time"].astype(str).str.replace(r":\d{2}$", "", regex=True)  # ✅ Remove extra :00
        df_orig["Time"] = pd.to_datetime(df_orig["Time"], errors='coerce')  # ✅ Parse, allow NaT

        arr_ratio = []
        n_missing = 0

        # Ensure time_list is datetime
        time_series = pd.to_datetime(time_list)

        # Filter only the rows with matching timestamps
        df_filtered = df_orig[df_orig["Time"].isin(time_series)].copy()

        # Set index to Time for faster lookup
        df_filtered.set_index("Time", inplace=True)

        # Reindex to match original time_series order, fill missing with NaN
        df_filtered = df_filtered.reindex(time_series)

        # Calculate ratio safely
        ratios = np.where(
            (df_filtered[REAL_COL].abs() > 1e-9) & (~df_filtered[REAL_COL].isna()),
            df_filtered[REACTIVE_COL] / df_filtered[REAL_COL],
            0.0
        )

        arr_ratio = ratios.tolist()
        n_missing = df_filtered[REAL_COL].isna().sum()

        if len(arr_ratio) != N_STEPS or n_missing > 0:
            print('⚠️ Something is odd!', file=sys.stderr)
            sys.exit(1)

        if parquet_file not in kvar_ratios:
            kvar_ratios[parquet_file] = {}
        kvar_ratios[parquet_file][folder_name] = arr_ratio

        # kvar_ratios[parquet_file][folder_name] = {
        #    "timestamps": time_list,
        #    "ratios": arr_ratio
        #}

        if n_missing:
            print(f"   ⚠️ {n_missing} timestamps missing in {parquet_file} for {folder_name}.", file=sys.stderr)
            sys.exit(1)

# 6) Store result
with open(kvar_ratios_output, "wb") as f:
    pickle.dump(kvar_ratios, f)

print(f"\n✅ Stored ratio data in {kvar_ratios_output}")

END_PROCESS = time.time()
print(f"⏱️  Total time: {END_PROCESS - START_PROCESS:.2f} seconds")

END_PROCESS = time.time()
TIME_ELAPSED = -START_PROCESS + END_PROCESS
print(str(TIME_ELAPSED) + ' seconds /', str(TIME_ELAPSED/60) + ' minutes.')
