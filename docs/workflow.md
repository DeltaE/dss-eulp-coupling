# 3. Workflow Guide

This section describes the end-to-end workflow and provides runnable commands you can adapt.

```{admonition} Quick Start
:class: important
Adjust paths, states, and design variants as needed. Example commands assume your repo layout matches the folders below.
```

## 3.1 Repository Layout

```
dss-eulp-coupling/
├── 0_download_smartds/       # SMART-DS download and staging
├── 0_experimental_design/    # Experimental design generation
├── 1_data_provenance/        # EULP metadata
├── 2_circuit_matching/       # Circuit-building matching
├── 3_tolerance_matching/     # Feeder peak matching
├── 4_quota_assignment/       # Representative building selection
├── 5a_eulp_downloads/        # EULP data acquisition
├── 5b_profile_generation/    # Profile generation (baseline, DM, uncontrolled)
├── 5c_csv_conversion/        # OpenDSS CSV loadshapes
├── 5d_scenario_controls/     # DM and uncontrolled controls
├── 6_kvar_preparation/       # Reactive power ratios
├── 7_circuit_instantiation/  # Instantiation & simulation
└── 8_results_analysis/       # Aggregation & analysis
```

## 3.2 Phase-by-Phase

`python run_case.py --case configs/cases/<case>.yaml --all --season <season>` runs the phases below. `phase_order` in `configs/defaults.yaml` sets the order:

`pre`, `1`, `2`, `3`, `4`, `growth`, `5a`, `5b`, `5d`, `5b_variants`, `5c`, `5c_variants`, `6`, `6_variants`, `mix_days`, `7a`, `7b`, `7c`, `8`.

`configs/phases.yaml` defines the steps of each phase. `run_case.py` sets `PIPELINE_WORK_ROOT` to `<runs_root>/<case>/<season>/workspace/`, written `<ws>` below. `runs_root` comes from `configs/local.yaml` and is `runs` by default. Every phase reads and writes under `<ws>`. Before anything runs, `--all` checks the workspace of every requested season and refuses to start when any exists. Delete those folders to rerun the case-seasons. `--phase <id>` reruns one phase in the existing workspace. `--dry-run` prints the resolved variables and every command, and writes nothing.

`--all` does not run `0_experimental_design`. The mixes file is an input. Phase 7a copies the mixes file that `mixes_file` in `configs/defaults.yaml` names, the tracked `0_experimental_design/mixes_fixed.yaml`, into the workspace, and first removes any other mixes copy an earlier run left there. https://github.com/DeltaE/j-uncertainty-grid-modernisation writes the mixes file of a designed experiment.

### Phase pre: SMART-DS staging (0_download_smartds)

- `stage_circuits_plain.py --registry-only` writes `<ws>/feeder_registry.json`.
- `scan_feeders.py` writes `<ws>/parsed_loads.csv`.
- `generate_loads_pivot.py` writes `<ws>/parsed_loads_SUMMARY.csv`, one row per feeder and load shape. `Phases` lists the phase counts of the shape's loads, joined by `;` when there are several (for example `1;3`). `Count_of_Load_Name` and `REAL_LOAD_COUNT` are summed over them.
- `smartds_repairs.py --topology-id <topology_id>` runs from the repository root. It checks every feeder of the case, as Phase 7b finds them in the registry, for the defects of the SMART-DS release (README, "Repairs of the SMART-DS release"). It reads the staged files and writes nothing. It prints one `[repair]` line per statement that Phase 7b will change and one summary line with the feeders checked and the statements to repair. It prints every `[FAIL]` line and exits 1 when a feeder has a defect without a repair. The repairs apply with load growth on and off. With `smartds_repairs: false` it prints one line and reads no feeder file.
- `smartds_repairs.py --topology-id <topology_id> --substation` runs next, from the repository root, whatever `smartds_repairs` is. It checks the topology's substation folder, the folder that holds the feeder folders (README, "The substation folder"). It reads the `.dss` files of that folder and writes nothing. A folder without a Transformer with a kVA prints `[FAIL]` and exits 1 in every run. A folder without a RegControl with `vreg`, `band` and `ptratio` prints `[FAIL]` and exits 1 when network growth is on with `regulator` in `network_growth.steps`, or with `new_feeder` in the steps under `new_feeder_regulator: copy`; in any other run it prints one `[WARN]` line. A folder with both prints one line with the transformers and the RegControl values.

### Phase 1: EULP metadata (1_data_provenance)

Phase 1 runs `python -m eulp_metadata.build --cluster pipeline_state` with `PYTHONPATH=src`. Its inputs are four EULP baseline metadata CSVs under `eulp_metadata_root`: `Metadata_<ST>_Residential/<ST>_baseline_metadata_and_annual_results.csv` and `Metadata_<ST>_Commercial/<ST>_baseline_metadata_and_annual_results.csv`, for ST = NC and TX. A run reads the pair for its donor state. The residential files come from the OEDI ResStock TMY3 release 2 and the commercial files from the OEDI ComStock AMY2018 release 1, both in the 2024 End-Use Load Profiles collection. `README.md`, section "Prerequisites for a cold clone", gives the direct URLs. Phase 1 writes `residential_data_SELECT_STATES.csv`, `commercial_data_SELECT_STATES.csv`, `manifest.json` and `row_counts.csv` to `<ws>/1_data_provenance/outputs/pipeline_state/`. The manifest and the row counts give output paths relative to the runs root, with forward slashes.

### Phase 2: Circuit matching (2_circuit_matching)

1. `copy_circuits.py` copies the SMART-DS feeders to `<ws>/2_circuit_matching/circuits_plain_format/` and rewrites `<ws>/feeder_registry.json`.
2. `circuit_make_daily_list_sets.py <ws>/2_circuit_matching/circuits_plain_format` extracts the loadshape names of each circuit. Without the argument, the script reads `circuits_plain_format/` under the current folder.
3. `review_parquet_matches.py` writes `review_parquet_matches.csv`.

### Phase 3: Tolerance matching (3_tolerance_matching)

`run_case.py` copies `review_parquet_matches.csv` from Phase 2 into `<ws>/3_tolerance_matching/`. `phase3_match.py` then runs `match_smartds_parquets_impl.py`. It matches each SMART-DS loadshape to the donor's buildings by monthly peaks, in tolerance steps of 5 % up to 50 % (commercial) or 95 % (residential). With `matching_basis: annual_energy` in `pipeline_config.yaml` (default `monthly_peak`) it compares the annual energy of the loadshape, the sum over the months of `Monthly_Average` times the hours of the month, with the annual electricity of the building, in the same steps (README, "Pipeline Phases"). A loadshape that matches no building within the largest step takes the buildings of the next 5 % step that matches; the script prints a `[phase3]` line and the `Tolerance` column records the step reached.

### Phase 4: Quota assignment (4_quota_assignment)

`phase4_cleanup.py` runs `clean_up_bldgs_impl.py`. `phase4_select.py` runs `select_representatives_impl.py`. Phase 4 writes `<STATE>_final_residential.csv` and `<STATE>_final_commercial.csv`.

With `building_assignment.mode: given` in `pipeline_config.yaml` (default `draw`), `phase4_select.py` does not draw. It calls `building_list.assign()`, which reads the caller's list, checks it against the Phase 3 tables and the customers of each feeder, and writes the two final lists with the listed buildings and `<STATE>_building_assignment.csv`, one row per existing customer with its building and its loadshape name (README, "A building list given by the caller"). A failed check stops the run in Phase 4 with a `[FAIL]` message that lists every failing row. Under `draw` this file is not written.

A case with one kind of customer, only homes or only businesses, runs every phase. A sector (`res` or `com`) has no load when `<ws>/parsed_loads_SUMMARY.csv` has no row of its `Yearly_Type`. The Phase 3 match file and the Phase 4 files of that sector hold their header and no rows. The checks of Phases 3 and 4 accept zero rows for that sector only. A sector with loads and no match row, or with no matched building, stops the run at the Phase 3 or Phase 4 check with a `[FAIL]` line that names the sector.

### Phase growth: load growth plan (growth_plan.py)

`growth_plan.py` runs from the repository root with `--topology-id <topology_id>`. It reads `configs/growth.yaml` with the `growth.yaml` of the `--settings` folder merged over it (`pipeline_utils.load_growth`, `growth_settings`). With `growth_years: 0`, the default, it prints one line, writes nothing and exits 0.

With growth on it plans one planning year for every feeder of the case with the rules of `7_circuit_instantiation/deployer_modules/growth.py` (README, "Load growth over planning years"). It reads the feeder registry, each feeder's SMART-DS `.dss` files (with `smartds_repairs` true, with the repairs of `smartds_repairs.py` applied in memory, as Phase 7b repairs its copy; the staged files are never written), `<ws>/4_quota_assignment/<STATE>_final_commercial.csv` and, for a named load whose type is not in that selection, `<ws>/1_data_provenance/outputs/pipeline_state/commercial_data_SELECT_STATES.csv`. It writes `<ws>/growth/growth_plan.json` and five tables (see `docs/outputs.md`). With network growth on (`network_growth.mode` other than `"off"`) it also writes `<ws>/growth/network_catalog.json`, the LineCodes and transformer ratings a network growth step may use, read from the SMART-DS feeder folders of `network_growth.catalog`, with the transformers and the RegControl settings of the topology's substation folder; an item of `carry_forward` or `planned` whose feeder is not in the case is printed and left out. With the baseline review on (`baseline_review.mode: as_needed`) it writes the catalogue also with network growth off, and with `growth_years: 0` it writes the catalogue and nothing else.

- The plan is built year by year (`growth.plan_years`), so the plan of a longer horizon holds every unit of a shorter one. It holds, per feeder, the factor of each segment, the counts, and one unit per infill copy, block, companion or named load. A unit carries its new Line and Transformer statements, its new Load lines, its new bus coordinates and its new customers. New names are `<template name>_g<unit>`; a Load keeps its `_<n>` leg suffix last.
- A building new to a feeder is added to the lists that Phases 5a onward read, under the loadshape name `com_kw_g<bldg_id>_pu`: one row in `<STATE>_final_commercial.csv` and one row per feeder in `<ws>/parsed_loads_SUMMARY.csv` with a `REAL_LOAD_COUNT` of 0. Rows of an earlier call are removed first, and every other line of both files is kept as text.
- The later phases read the plan with `pipeline_utils.read_growth_plan`. They stop with `[FAIL]` when growth is on and the plan is missing, or when the plan records other growth settings.

### Phase 5a: EULP downloads (5a_eulp_downloads)

`run_case.py` copies the two Phase 4 final CSVs into `<ws>/5a_eulp_downloads/`. `phase5a_download_residential.py` and `phase5a_download_commercial.py` then download the EULP parquets from OEDI (open access) to the parquet data root. Under `building_assignment.mode: given` the final CSVs hold the listed buildings, so Phase 5a fetches those and skips the files already in the download folder.

### Phases 5b, 5d and 5b_variants: profile generation

- `5b` (`5b_profile_generation`): `phase5b_scale.py` runs `scale_feeder_curves_impl.py`. It reads the two Phase 4 final CSVs from `<ws>/4_quota_assignment/`. `phase5b_peak.py` runs `find_max_day_curve_impl.py --scenario baseline`. Together they build the baseline profiles. Under `building_assignment.mode: given` the map `<STATE>_parquet_and_bldgs.csv` and the recipe `<STATE>_required_parquets_per_feeder.csv` hold one row per feeder, loadshape and building: a shape whose customers take several buildings on a feeder has one row per building, under the loadshape name `<type>_kw_<number>b<bldg_id>_pu`, with its share of the shape's `REAL_LOAD_COUNT`.
- `5d` (`5d_scenario_controls`): `combine_scenarios.py` writes `<ws>/5d_scenario_controls/combine_scenarios/combined_scenarios.csv`, one row per building of the case: the buildings of the Phase 5b files `<STATE>_required_parquets_per_feeder.csv` and `<STATE>_parquet_and_bldgs.csv` that have a baseline parquet. Parquets of other buildings in the shared download folders are left out, and a missing Phase 5b file stops the phase with `[FAIL]`. `get_scenario_csv_controls.py` then reads it and selects the controls for the dm and uncontrolled variants. dm is a heat pump that keeps a fuel backup: ResStock upgrade 4, ComStock upgrade 2 or 9. A home whose `in.heating_fuel` in the Phase 1 residential metadata is `Electricity` takes ResStock upgrade 1 as its dm profile, because upgrade 4 does not apply to it. uncontrolled (un) is a heat pump with electric backup: ResStock upgrade 1, ComStock upgrade 1 or 8. The upgrade names are in the OEDI lookup files https://oedi-data-lake.s3.amazonaws.com/nrel-pds-building-stock/end-use-load-profiles-for-us-building-stock/2024/resstock_tmy3_release_2/upgrades_lookup.json and https://oedi-data-lake.s3.amazonaws.com/nrel-pds-building-stock/end-use-load-profiles-for-us-building-stock/2024/comstock_amy2018_release_1/upgrades_lookup.json.
- `5b_variants` (`5b_profile_generation`): `phase5b_variants_dm.py` and `phase5b_variants_uncontrolled.py` run `find_max_day_curve_impl.py` with `--scenario dm` and `--scenario uncontrolled`. They build the DM and uncontrolled profiles.

### Phases 5c and 5c_variants: CSV conversion (5c_csv_conversion)

`5c` runs `parquet_to_csv.py` for the baseline profiles. `5c_variants` runs it with `--scenario dm` and then with `--scenario uncontrolled`.

### Phases 6 and 6_variants: reactive power preparation (6_kvar_preparation)

- `6` runs `save_needed_sd_parquets.py`, `compute_kvar_kw_ratios.py` and `generate_kvar_csvs.py`.
- `6_variants` runs `compute_kvar_kw_ratios.py` and `generate_kvar_csvs.py` with `--scenario dm`, and then both again with `--scenario uncontrolled`.

Both phases write `_kvar_` CSVs beside the `_kw_` CSVs.

### Phase mix_days and the peak-day rules

`peak_day_rule` in `pipeline_config.yaml` sets the calendar day that each circuit is simulated on. Under `per_circuit` and `per_group`, baseline circuits run on each feeder's baseline seasonal peak day and the rule sets the day of each mixed or stress circuit.

- `per_circuit`, the default: all heating groups of a circuit run on one day, the seasonal peak day of the circuit's building load under its mix. `mix_days.py` finds that day and writes `<ws>/mix_days/<STATE>_circuit_days.csv`, `<STATE>_circuit_labels.csv` and `<STATE>_circuit_weights.csv`. For each mix that is not 100 % baseline, it reruns the day-dependent steps of 5c, 5c_variants, 6, 6_variants and 7a into `<ws>/mix_days/<mix>/`. Phases 7b and 7c then read the circuit's day and its profiles from there.
- `per_group`: each heating group (baseline, dm, uncontrolled) runs on its own seasonal peak day. `mix_days.py` prints one line and writes nothing.
- `given`: every circuit runs on the day the caller gives its feeder and season in `given_days.csv` (columns `Feeder`, `Season`, `Month`, `Day`) of the `--settings` folder, which `run_case.py` checks before any phase runs. `mix_days.py` takes that day for every mix, 100 % baseline mixes included, records it in `<ws>/mix_days/<STATE>_circuit_days.csv` with the largest value of the mix's feeder curve on it as `Peak_kW`, and writes every `<ws>/mix_days/<mix>/` subtree as under `per_circuit`; Phases 7b and 7c read every circuit's day and profiles from there. `<run_dir>/resolved_case.yaml` and `<run_dir>/settings/` record the file (README, "Peak-day rules", lists the stops).

- `per_substation`: every circuit of the case runs on one day per mix and season, the peak day of the sum of the mix curves of the case's feeders (`pipeline_utils.shared_peak_day`; the grown curves with load growth on). `mix_days.py` cuts every mix on that day as under `given`; the baseline check does not run. `Peak_kW` of a feeder's row is that feeder's own peak on the day.

With load growth on, `find_max_day_curve_impl.py --mix` builds the grown curve of each feeder under `per_circuit`: each building's weight is its `REAL_LOAD_COUNT` x (the sum of the factors of its existing loads in the group / its loads) plus the factors of its new loads in the group. Day X is the peak day of that curve. Every mix, the 100 % baseline mix included, is cut on day X and gets its `<ws>/mix_days/<mix>/` subtree, and the baseline check does not run. `given` is unchanged and `per_group` keeps its group days.

To switch, set `peak_day_rule` to `per_circuit`, `per_group`, `given` or `per_substation` before the run. `run_case.py` stops on any other value. PV follows the day the circuit runs on. After `mix_days`, `run_case.py` runs the 5b and 5c checks of `verify_phase.py` for baseline, dm and uncontrolled in each `<ws>/mix_days/<mix>/` subtree, under `per_circuit`, `given` and `per_substation` only.

### The multi-day window

`horizon_days` in `pipeline_config.yaml` (default 7; documented values 1, 7 and 14) sets the days each circuit is simulated on, as one continuous run of 96 x `horizon_days` steps. `horizon_days: 1` is the one-day run on the peak day. `run_case.py` stops with `[FAIL]` on a value that is not a whole number of days, 1 or above.

- `pipeline_utils.window_dates` gives the window of a day X: `horizon_days` consecutive dates of the 2018 calendar with day X at position ceil(`horizon_days` / 2), shifted to stay inside the season (summer 1 June to 31 August; winter 1 January to 28 February, or 1 to 31 December). It reads the season months from `find_max_day_curve_impl.py`. Every phase that needs the dates calls it on the day X it reads; no file carries the window between phases.
- Day X is found as under `peak_day_rule`. `find_max_day_curve_impl.py` then cuts each window day of every building profile as it cuts day X and joins the days in date order, in Phase 5b, in `5b_variants` and, with `--mix`, in phase `mix_days`.
- Phases 5c, 6, 6_variants and 7b carry 96 x `horizon_days` values per loadshape, and the checks of `verify_phase.py` expect that count.
- The runner writes `<circuit>/window_days.csv` and solves the window (README, "The multi-day window", "EV cars", "EV control" and "PV and storage").
- Phase 8 reads `window_days.csv` and adds `date`, `day_index` and `day_type` to each time-series row, and `day_x_first_step` and `day_x_last_step` to each summary row and to `circuit_summary.csv`.

### Phases 7a, 7b and 7c: circuit instantiation and simulation (7_circuit_instantiation)

- `7a` runs `bridge_phase5c_to_phase7.py` from the repository root. It builds the profile roots `<STATE>_4_profhp`, `<STATE>_6_profhp_dm` and `<STATE>_7_profhp_un` in `<ws>/7_circuit_instantiation/` from the Phase 5c CSVs. It copies the file in `PIPELINE_MIXES_FILE` (`mixes_file` in `configs/defaults.yaml`, the tracked `0_experimental_design/mixes_fixed.yaml`) byte for byte to `<ws>/7_circuit_instantiation/mixes.yaml`, keeping the extension of the mixes file (`.yaml`, `.yml` or `.json`), after it removes any other `mixes.yaml`, `mixes.yml` or `mixes.json` in that folder, and exits 1 when that file is missing. It prints the mix names and the expected circuit folders from that file. It checks the feeder registry at `<ws>/feeder_registry.json`.
- `7b` runs `instantiate_circuits.py`. It reads `<ws>/7_circuit_instantiation/mixes.yaml` (`mixes.yml` or `mixes.json` for a mixes file with that extension) with `pipeline_utils.load_mixes`, and stops with `[FAIL]` when that folder holds more than one of the three copies. For each feeder and mix, it prepares a circuit folder, assigns EV, PV, storage and heat pump profiles, and copies and patches the runner `power_flow_sim_daily_EV_STO_DG_deploy.py` into the folder. It writes `heating_assignment__SUMMARY.csv`, `heating_assignment__FULL.csv` and `heating_assignment__FULL.json` to `<ws>/7_circuit_instantiation/`.
  - Right after it copies a feeder into a circuit folder, it repairs that copy when `smartds_repairs` is true (README, "Repairs of the SMART-DS release"). Only `Master.dss`, `Transformers.dss` and `Regulators.dss` of the copy can change, and only the statements of the repair, so the deploy and Phase 8 read the repaired files. It prints one `[repair]` line per changed statement and writes `<circuit>/smartds_repairs.csv`, a header only when nothing changed or the repairs are off. It stops with `[FAIL]` on a defect that phase `pre` would stop on.
  - The heating split counts the unit that `heating_label_unit` in `pipeline_config.yaml` names: `building` (the default), each yearly loadshape of the feeder gets one group, with exact counts over loadshapes; `customer`, the counts are over load names and a shared loadshape keeps the group of the last load dealt. Phase `mix_days` uses the same setting.
  - It classes each load as residential (every loadshape starts `res_`), commercial (every one starts `com_`) or unclassified with `heating_split.load_segment`, prints the counts per circuit, and draws the EV hosts among the residential loads: `ev_perc` of the mix is the share of homes.
  - A loadshape without a kW or kvar CSV stops the run with `[FAIL]`, the loadshape and the circuit. `<circuit>/missing_files_report.json` is still written and is empty.
  - It splits each customer's building curve over the customer's Load lines with `heating_split.line_shares`: each line takes as kW its share of the customer's SMART-DS kW and as kvar its share of the customer's SMART-DS kvar, read from the feeder's SMART-DS `Loads.dss` (for example https://oedi-data-lake.s3.amazonaws.com/SMART-DS/v1.0/2018/GSO/urban-suburban/scenarios/base_timeseries/opendss/uhs13_1247/uhs13_1247--udt4819/Loads.dss). A customer on two 120 V legs (`<customer>_1`, `<customer>_2`) draws its building once, half on each leg. A customer whose kvar sum is 0 takes its kW shares; a customer whose kW sum is 0 stops the run with `[FAIL]`. `Loads_original.dss` in the circuit folder keeps the SMART-DS lines.
  - With load growth on it then multiplies the kW and kvar of every existing Load line by its customer's factor, appends the plan's new elements to `Lines.dss`, `Transformers.dss`, `Loads.dss`, `LoadShapes.dss` and `Buscoords.dss` of the circuit folder, draws the hosts among the new loads apart from the existing draws, and adds the key `growth` to `scenario_assignments.json`. Phase 6 gives a building new to a feeder a constant ratio of kvar to kW from the plan (`compute_kvar_kw_ratios.py`).
- `7b` then runs `baseline_review.py` from the repository root. Under `baseline_review.mode: "off"` it prints one line and writes nothing. Under `as_needed`, for each feeder, it builds the no-adoption circuit of the data year in `<ws>/baseline_review/<circuit folder of the baseline mix>/`, runs the runner there (the key `baseline_review` of that folder's `scenario_assignments.json` makes the runner test the planning limits with the review's band and run the as-needed rounds of network growth up to the review's `max_rounds`), writes the review's tables with a reason per limit and per customer, and builds the review's items on `<circuit>/<feeder>/` of every circuit folder of the feeder with `network_growth.apply_items` (README, "Baseline review"; `docs/outputs.md`). It stops with `[FAIL]` when the mixes file holds no mix with 100 % baseline heating, when the catalogue of phase `growth` is missing, when the runner of the no-adoption circuit exits with an error, or when an item cannot be built on a circuit folder.
- `7c` runs `run_circuits.py --root <ws>/7_circuit_instantiation`. It runs the patched runner in each circuit folder and logs to `<ws>/7_circuit_instantiation/run_log.txt`. No phase runs the runner in the repository folder.
- The runner solves every circuit one time step per call with `deployer_modules/solve_steps.py`: it compiles `Master.dss` up to its `Solve` line, calls the engine once per step, and then runs the Export lines. After each step it reads the converged flag, the iterations and the power gap, and it writes `solve_steps.csv` beside the solve. `solve_check` in `pipeline_config.yaml` sets when a step fails the solve (default `gap`), and `protection_devices` whether the Fuse, Recloser and Relay objects operate (the default) or are held (README, "Solve checks and protection devices"; `docs/outputs.md`). A solve that fails ends the runner with `[FAIL]`; in a network growth round it undoes the step.
- In each circuit, the runner builds one car per EV host from the source `ev_cars` names (README, "EV cars") and writes `<circuit>/EVControl/ev_cars.csv` and `ev_places.csv`. Under `evwatts_sessions` and `session_rows` it reads the EV WATTS extract in `PIPELINE_EVWATTS_EXTRACT_DIR` and stops when it is missing; under `evwatts_sessions` with `ev_work_share_case` above `low` it also reads the office extract `evwatts_office_l2_weekday.csv` there and stops when it is missing; under `nhts_days` and `session_rows` it reads `<STATE>_nhts2017_vehicle_days.csv` in `PIPELINE_NHTS_EXTRACT_DIR` and stops when it is missing; under `session_rows` it reads the check curve of `ev_inputs.yaml` in `PIPELINE_EV_PROFILES_DIR` and stops when it is missing. The work share of each group's charging cars charges at a commercial load of the circuit (README, "EV cars"). With `horizon_days` above 1 each car also draws a weekend session or vehicle-day: under `evwatts_sessions` and `session_rows` the runner reads `evwatts_residential_l2_weekend.csv` in `PIPELINE_EVWATTS_EXTRACT_DIR` and stops when it is missing, and under `nhts_days` it reads `<STATE>_nhts2017_vehicle_days_weekend.csv` in `PIPELINE_NHTS_EXTRACT_DIR` and stops when it is missing. It writes `<circuit>/EVControl/ev_car_days.csv`, one row per car and day.
- In each circuit, the runner shapes the controlled EVs with the rule `ev_control` names (README, "EV control"). Under `valley_fill_feeder`, `valley_fill_transformer` and `water_fill_feeder` it first solves the circuit without EVs in `<circuit>/EVControl/base_solve/`, places the controlled cars in order of plug-in time on a forecast of each curve, then solves the circuit with EVs in `ModifiedCircuitData/` as before. Under `offpeak_start` it spreads the schedule times around the start of the cheap period, starts each car at the later of its schedule time and its plug-in, and reads `<STATE>_urdb_rate.json` in `PIPELINE_TARIFFS_DIR` and stops when it is missing. It writes `ev_control_cars.csv` and, under the valley rules, `ev_control_curves.csv` to `<circuit>/EVControl/` (see `docs/outputs.md`). Phase 8 reads only `ModifiedCircuitData/`.
- With load growth on, the runner adds one Monitor per enabled Line and per Transformer (`Monitors_Loading.dss`) to the final solve and writes the loading tables, the heads and the planning limits with `deployer_modules/planning_limits.py` (README, "Load growth over planning years"; `docs/outputs.md`). An existing PV or storage host keeps the size of a run without growth unless `der_resize_with_growth` is `true`.
- With network growth on, that solve is round 0. The runner then applies the items of `carry_forward` and `planned` (the planned round) and, under `as_needed`, up to `max_rounds` times tests the limits on the last solve, writes the statements of the first step that applies into the `.dss` files of `ModifiedCircuitData/`, and solves `Master.dss` again in a new engine. The steps of capacity come first, then the steps called by voltage: a line regulator, medium-voltage lines rebuilt for voltage, a new feeder for voltage, and secondaries rebuilt for voltage. Every step that is tested and builds nothing gives its reason, and the note of the last round says how the rounds ended. The rules are in `deployer_modules/network_growth.py` (README, "Network growth"). Every table is written again from each solve, so `ModifiedCircuitData/` describes the final solve; `round_<round>/` keeps the solve before each step. The EV shapes and the battery schedules of round 0 are kept in every round.
- `prepare_data.py` is a setup step outside `--all`, needed only for `ev_cars` `nhts_days` or `session_rows` and for `ev_control: offpeak_start`. It fills the folders that `nhts_extract_dir`, `ev_profiles_dir` and `tariffs_dir` in `configs/local.yaml` name, outside the repository: the four NHTS extracts, built with `build_nhts_extract.py` from the downloaded `Csv.zip`, the two Team-Nando check curves, and the two URDB rates. It checks every file against `configs/data_manifest.yaml`, leaves a file that is in place with the manifest hash, and stops with `[FAIL]` on a file or a download with another hash (README, "Prerequisites for a cold clone"; `docs/data_sources.md`).
- `fetch_tou_rates.py` is a maintainer step outside `--all`. It chooses one URDB time-of-use rate per donor state and saves it to the folder that `tariffs_dir` names. It reads the OpenEI API key from the file that `openei_api_key_file` in `configs/local.yaml` names, and never prints or writes the key.
- `build_nhts_extract.py` and `build_evwatts_extract.py` are maintainer steps outside `--all`. The first writes the 2017 NHTS weekday vehicle-day extracts of NC and TX and its build record `nhts2017_extract.yaml` to the folder `nhts_extract_dir` names, outside the repository, from the folder `nhts2017_csv_dir` names; `prepare_data.py` runs it with `--csv-dir` and `--out-dir`. A vehicle-day with a driver trip faster than `nhts_max_trip_speed_mph` of `ev_inputs.yaml` is class iv, which no draw pool holds. The second writes `evwatts_residential_l2_weekday.csv` and `evwatts_extract.yaml` to the folder `evwatts_extract_dir` names, outside the repository, from the EV WATTS tables in `evwatts_raw_dir`; run a second time with `--venue office`, it writes `evwatts_office_l2_weekday.csv` and `evwatts_office_extract.yaml` there, the Business Office sessions the work cars draw from. Both take `--day-type weekend`: the first then writes the weekend vehicle-day extracts `<STATE>_nhts2017_vehicle_days_weekend.csv` and the `weekend` block of its build record; the second writes `evwatts_residential_l2_weekend.csv` (or, with `--venue office`, `evwatts_office_l2_weekend.csv`) beside the weekday extract. A run with `horizon_days` above 1 needs the residential weekend extract.

### Phase 8: results analysis

1. `aggregate_m1_m2_with_circuits.py` runs in `8_results_analysis/`. It writes `aggregate_m1.csv`, `aggregate_m2.csv` and `circuit_summary.csv` to `<ws>/7_circuit_instantiation/`. With load growth on it adds `growth_years` and the planning-limit columns, and writes `substation_limits.csv` there, with the substation units as records. With network growth on it sums the heads of a circuit into the data rows, adds `heads` and `network_growth_rounds`, and writes `network_growth_summary.csv` and the merged `network_growth_built.yaml`. The `round_<round>/` folders are left out of every count.
2. `append_experiment_results.py` runs in `8_results_analysis/`. It reads `aggregate_m2.csv`, `circuit_summary.csv` and `heating_assignment__FULL.csv` from `<ws>/7_circuit_instantiation/`. It tags every row with the season, and with `design` set to the donor state. It writes `aggregate_m2_combined.csv`, `circuit_summary_combined.csv` and `heating_assignment__FULL_combined.csv` to `<ws>/8_results_analysis/`. It also writes `load_voltage_summary.csv` there, one row per circuit folder from its `load_voltage_loads.csv` (see `docs/outputs.md`). It exits with an error when an input file is missing.

Phase 8 covers one case-season. `gather_m2_cases.py` stacks `aggregate_m2_combined.csv` from all eight case-seasons into `m2_all_cases_all_seasons.csv` in the runs root (`runs_root` in `configs/local.yaml`, `runs/` by default). `gather_m2_cases.py` reads the workspaces under the runs root. `validate_2x2.py` checks that file. It exits 1 when it finds fewer than 12 `circuit_folder` values, before it writes anything. Otherwise it writes `peaks_per_combo.csv` to the runs root. `--all` runs neither script.

## 3.3 Configuration Highlights

- **Donor states:** NC and TX (`configs/donor_registry.yaml`).
- **Topologies:** `NC_GSO_urban_uhs13_1247` and `TX_AUS_urban_p2uhs12_1247` (`configs/topology_registry.yaml`).
- **Seasons:** summer and winter (`configs/defaults.yaml`).
- **Circuit filtering:** Phase 7b skips the circuits listed in `skip_circuits` in `pipeline_config.yaml`. The list is empty, so `--all` skips no circuit.
- **Scenario mixes:** `--all` uses the three fixed mixes in `0_experimental_design/mixes_fixed.yaml`, the file that `mixes_file` in `configs/defaults.yaml` names. A designed experiment names its own mixes file there; https://github.com/DeltaE/j-uncertainty-grid-modernisation writes it.

| Mix | EV (share of homes) | Storage (share of homes and of commercial loads) | PV (share of homes and of commercial loads) | Heat pump shares (baseline / DM / uncontrolled) |
| --- | --- | --- | --- | --- |
| `baseline` | 10% | 5% | 5% | 1.0 / 0.0 / 0.0 |
| `mixed` | 20% | 10% | 10% | 0.5 / 0.3 / 0.2 |
| `stress` | 30% | 15% | 15% | 0.2 / 0.2 / 0.6 |

- **EV cars:** `ev_cars` in `pipeline_config.yaml` (default `evwatts_sessions`; also `nhts_days`, `session_rows`), `ev_home_window` (default `true`), `ev_day` (default `typical`; also `stress`, the value set of `ev_inputs.yaml`) and `ev_work_share_case` (default `moderate`; also `low`, `high`, the share of the charging cars that charge at a workplace). Main runs use the defaults. See README, "EV cars".
- **EV control:** `ev_control` in `pipeline_config.yaml` (default `valley_fill_feeder`; also `uncontrolled`, `valley_fill_transformer`, `offpeak_start`, `water_fill_feeder`) and `ev_valley_base` (default `buildings_only`; also `after_pv`). Main runs use the defaults. See README, "EV control". `ev_valley_day` (default `own_day`; also `peak_day`) sets the forecast the controlled cars see on each day of a window of more than one day.
- **Load growth and network growth:** `configs/growth.yaml` (default `growth_years: 0`, growth off). With growth on, `network_growth.mode` (default `as_needed`; also `"off"`, `planned`) sets whether the run builds what the planning limits call for, `der_resize_with_growth` (default `false`) whether existing PV and storage hosts are sized again, and `peak_day_rule: per_substation` gives all circuits of a case one window. See README, "Load growth over planning years" and "Network growth".
- **Solve checks:** `solve_check` in `pipeline_config.yaml` (`behaviour` default `gap`; also `flagged`, `"off"`; `gap_share_pct` default 0.1; `max_iterations` default empty) and `protection_devices` (default `operate`; also `hold`). `der_sizing.service_transformer_cap` (default `false`) caps a host's PV and storage at its service transformer, and `network_growth.max_item_count` in `configs/growth.yaml` (default 10) bounds the circuits or units one item may ask for. See README, "Solve checks and protection devices", "PV and storage" and "Network growth".
- **Horizon:** `horizon_days` in `pipeline_config.yaml` (default 7; documented values 1, 7 and 14). `horizon_days: 1` is the one-day run. See README, "The multi-day window".
- **PV and storage:** Phase 7b draws the PV and storage hosts per segment (homes and commercial loads) with the mix shares `pv_res_perc`, `pv_com_perc`, `storage_res_perc` and `storage_com_perc`, the `der_sizing` switches and `storage_hosts` (default `with_pv`), and writes them per segment and as `pv_targets` and `storage_targets`. The runner `power_flow_sim_daily_EV_STO_DG_deploy.py` sizes them (`pv_rule_residential` and `pv_rule_commercial`, default `roof_and_use`; `sizing_case`, default `moderate`; `roof_area_source`, default `floor_stories`; `coverage_rule_commercial`, default `lbnl`) and controls storage (`storage_rule`, default `schedule`; `storage_view`, default `feeder`; `storage_order`, default `after_cars`; `storage_measure`, default `all_placed`; `storage_layer`, default `add_kw`). Main runs use the defaults. See README, "PV and storage".

```{admonition} Tip: Storage Controller Defaults (example)
:class: tip
- PV: the lesser of the roof cap and the annual use cap (moderate entries)
- Storage: 1.0 x PV kW (0.5 above 100 kW commercial), 2 h
- Rule: `schedule`, each host's start chosen on a grid from the reserve to full (`schedule_start: best`; `best_window` chooses it over the whole window)
- Reserve: 20%; under `schedule_start: fixed` and the controller rules every battery also starts at 20%
```

## 3.4 Running with `run_case.py`

This section describes what `python run_case.py --case <case> --all` runs. `configs/phases.yaml` defines every step.

### Setup

Copy `configs/local.yaml.example` to `configs/local.yaml`. Set the machine paths: `smart_ds_base` for the SMART-DS data root and `eulp_metadata_root` for the EULP metadata data root. Both are required. Under the default `ev_cars: evwatts_sessions` and under `session_rows`, also set `evwatts_extract_dir` (README, "Prerequisites for a cold clone"). Under `ev_cars` `nhts_days` or `session_rows` and under `ev_control: offpeak_start`, also set `nhts_extract_dir`, `ev_profiles_dir` and `tariffs_dir` and run `python prepare_data.py` once.

### Configuration

`run_case.py` sets `PIPELINE_*` environment variables. The scripts read the run values only from these variables. A script that reads a run value whose variable is not set exits 1 and names the variable.

`--settings <folder>` merges a caller's settings files over the repository's files of the same names (README, "Settings from a caller"). `run_case.py` then sets `PIPELINE_SETTINGS_DIR` to the folder, and `pipeline_utils.load_config` merges its `pipeline_config.yaml` in every phase. `pipeline_utils.load_growth` merges its `growth.yaml` over `configs/growth.yaml` in the phases that read the growth settings.

| Variable | Meaning |
| --- | --- |
| `PIPELINE_STATE` | Two-letter code of the donor state, from `donor_state` in `configs/donor_registry.yaml`. It sets state-specific metadata, file names and folder prefixes. |
| `PIPELINE_SEASON` | `summer` or `winter`, from `--season` or `seasons` in `configs/defaults.yaml`. |
| `PIPELINE_WORK_ROOT` | The workspace, `<runs_root>/<case>/<season>/workspace`. |
| `PIPELINE_RUNS_ROOT` | `runs_root` from `configs/local.yaml`, absolute, with forward slashes. Phase 1 writes its output paths relative to it. |
| `PIPELINE_SMART_DS_ROOT` | Root of the SMART-DS OpenDSS feeder folders: `smart_ds_base` from `configs/local.yaml`, then `smart_ds_relpath` and `circuit_folder` from `configs/topology_registry.yaml`. The feeder registry stores paths relative to this root. |
| `PIPELINE_FEEDER_REGISTRY_PATH` | Path of the feeder registry. `run_case.py` sets it to `feeder_registry.json` in the workspace. |
| `PIPELINE_MAX_FEEDERS` | Feeder limit, from `execution.max_feeders` in the case file. The value `none` or `null` removes the limit. |
| `PIPELINE_PARQUET_ROOT` | EULP parquet pool of the topology: the `parquet_data` folder beside its OpenDSS tree under `smart_ds_base`, or `parquet_relpath` in `configs/topology_registry.yaml`. Phases 2, 5a, 5b, 5d and 5b_variants use it. |
| `PIPELINE_SMART_DS_PARQUET_ROOT` | Original SMART-DS load parquets with kW and kvar, the same folder as `PIPELINE_PARQUET_ROOT`. Phase 6 reads them. |
| `PIPELINE_EULP_METADATA_ROOT` | Folder of the four EULP baseline metadata CSVs, from `eulp_metadata_root` in `configs/local.yaml`. Phase 1 reads them. |
| `PIPELINE_EULP_DOWNLOAD_DATE` | Date stamp in the EULP download folder names, from `eulp_download_date` of the donor in `configs/donor_registry.yaml`. |
| `PIPELINE_MIXES_FILE` | Mixes file that Phase 7a copies, from `mixes_file` in `configs/defaults.yaml`, absolute, with forward slashes. |
| `PIPELINE_EVWATTS_EXTRACT_DIR` | Folder of the EV WATTS extract, from `evwatts_extract_dir` in `configs/local.yaml`; set only when that key is present. The Phase 7 deploy reads it under `ev_cars` `evwatts_sessions` and `session_rows`. |
| `PIPELINE_NHTS_EXTRACT_DIR` | Folder of the NHTS extracts, from `nhts_extract_dir` in `configs/local.yaml`; set only when that key is present. The Phase 7 deploy reads it under `ev_cars` `nhts_days` and `session_rows`. |
| `PIPELINE_EV_PROFILES_DIR` | Folder of the EV check curves, from `ev_profiles_dir` in `configs/local.yaml`; set only when that key is present. The Phase 7 deploy reads it under `ev_cars` `session_rows`. |
| `PIPELINE_TARIFFS_DIR` | Folder of the URDB rates, from `tariffs_dir` in `configs/local.yaml`; set only when that key is present. The Phase 7 deploy reads it under `ev_control` `offpeak_start`. |
| `PIPELINE_PV_PROFILE_FILE` | PV profile of the donor: `smart_ds_base` from `configs/local.yaml`, then `pv_profile.file` of the donor in `configs/donor_registry.yaml`. The Phase 7 deploy reads it. |

`pipeline_config.yaml` holds the method parameters, one top-level key each:

- `random_seed` seeds representative building selection in Phase 4.
- `skip_circuits` lists numeric `circuit_id` values that Phase 7 skips.
- `quota` sets the Phase 4 quota rules.
- `eulp_release` names the ResStock and ComStock releases that Phase 5a downloads, with their OEDI year folders `residential_year` and `commercial_year` (default 2024). A release other than 2024 `resstock_tmy3_release_2` or 2024 `comstock_amy2018_release_1` adds `_<year>_<release>` to its metadata folder and its download folder, and Phase 1 stops when that metadata folder is missing (README, "Settings from a caller").
- `der_sizing` sets the PV and storage hosts (Phase 7b), their sizes, the storage control (with `schedule_start`, default `best`: under `schedule` each host's starting energy is the one of a grid that leaves the lowest forecast maximum; `best_window` chooses it over the whole window of `horizon_days` days) and the battery standby losses (`storage_standby_case`, default `moderate`; `storage_standby_element`, default `load`, a constant-power Load beside each battery, or `idling`, the battery's `%IdlingkW`) (Phase 7 deploy) (README, "PV and storage").
- `peak_day_rule` sets the day each mixed or stress circuit runs on, or under `given` the day of every circuit from the caller (section 3.2, "Phase mix_days and the peak-day rules"; README, "Peak-day rules").
- `horizon_days` sets the days simulated around that day, the multi-day window (section 3.2, "The multi-day window"; README, "The multi-day window").
- `heating_label_unit` sets whether the heating split counts buildings or customers (section 3.2, Phase 7b; README, "Heating labels and EV hosts").
- `voltage_band` sets the band of the load voltage summaries.
- `ev_control` sets how the Phase 7 deploy shapes controlled EV charging (section 3.3; README, "EV control").
- `ev_valley_base` sets what the no-EV solve behind the valley rules holds (section 3.3; README, "EV control").
- `ev_valley_day` sets the forecast the controlled cars see on each day of a window of more than one day (section 3.3; README, "EV control").
- `ev_cars` sets where each EV car comes from (section 3.3; README, "EV cars").
- `ev_home_window` keeps controlled charging inside the time the car is plugged in at home (section 3.3; README, "EV cars").
- `ev_day` picks the typical or stress value set of `ev_inputs.yaml` (section 3.3; README, "EV cars").
- `ev_work_share_case` picks the share of the charging cars that charge at a workplace, a commercial load of the circuit (section 3.3; README, "EV cars").
- `smartds_repairs` turns on the repairs of the SMART-DS release in phase `pre`, phase `growth` and Phase 7b (README, "Repairs of the SMART-DS release").

### Phase outputs

Outputs land in `<runs_root>/<case>/<season>/workspace/`. Phase 5a writes its EULP parquets to the parquet data root.

| Phase | Scripts | Outputs |
| --- | --- | --- |
| pre | `stage_circuits_plain.py --registry-only`, `scan_feeders.py`, `generate_loads_pivot.py` | `feeder_registry.json`, `parsed_loads.csv`, `parsed_loads_SUMMARY.csv` |
| 1 | `eulp_metadata.build --cluster pipeline_state` | `commercial_data_SELECT_STATES.csv`, `residential_data_SELECT_STATES.csv`, a manifest and row counts in `1_data_provenance/outputs/pipeline_state/` |
| 2 | `copy_circuits.py`, `circuit_make_daily_list_sets.py`, `review_parquet_matches.py` | `circuits_plain_format/`, one `daily_list_set_*.pkl` per circuit, `review_parquet_matches.csv` |
| 3 | `phase3_match.py` | `df_com_matches_out_<STATE>.csv`, `df_res_matches_out_<STATE>.csv` |
| 4 | `phase4_cleanup.py`, `phase4_select.py` | Filtered metadata CSVs, building source maps, `<STATE>_final_commercial.csv`, `<STATE>_final_residential.csv` |
| growth | `growth_plan.py` | With `growth_years` above 0: `growth/growth_plan.json`, `growth_customers.csv`, `growth_blocks.csv`, `growth_named_loads.csv`, `growth_factors.csv`, `growth_summary.csv`; with network growth or the baseline review on also `growth/network_catalog.json` |
| 5a | `phase5a_download_residential.py`, `phase5a_download_commercial.py` | EULP parquet folders under the parquet data root |
| 5b | `phase5b_scale.py`, `phase5b_peak.py` | `<STATE>_parquet_and_bldgs.csv`, `<STATE>_required_parquets_per_feeder.csv`, baseline daily parquets |
| 5d | `combine_scenarios.py`, `get_scenario_csv_controls.py` | `combine_scenarios/combined_scenarios.csv`, `get_scenario_csv_controls/*_dm.csv` and `*_uncontrolled.csv` |
| 5b_variants | `phase5b_variants_dm.py`, `phase5b_variants_uncontrolled.py` | DM and uncontrolled daily parquets in `5b_profile_generation/daily_parquets/` |
| 5c | `parquet_to_csv.py` | Circuit loadshape CSV folders, `folder_timestamps.pkl`, `folder_equiv.pkl`, `folder_list_loadshapes.pkl` |
| 6 | `save_needed_sd_parquets.py`, `compute_kvar_kw_ratios.py`, `generate_kvar_csvs.py` | `needed_parquets.pkl`, `kvar_ratios.pkl`, `_kvar_` CSVs beside the `_kw_` CSVs |
| 7b | `instantiate_circuits.py`, `baseline_review.py` | Prepared circuit folders, `profiles_use_bench/`; with the baseline review on also `baseline_review/` and `baseline_review_items.csv` in each circuit folder |
| 7c | `run_circuits.py` | OpenDSS monitor CSVs and the load voltage files (`Monitors_LoadVoltage.dss`, `load_voltages.parquet`, `load_voltage_steps.csv`, `load_voltage_loads.csv`) in each circuit folder; with `horizon_days` above 1 also `window_days.csv`, `EVControl/ev_car_days.csv` and `StorageControl/storage_midnights.csv` |
| 8 | `aggregate_m1_m2_with_circuits.py`, `append_experiment_results.py` | `aggregate_m1.csv`, `aggregate_m2.csv`, `circuit_summary.csv` in `7_circuit_instantiation/`; combined CSVs and `load_voltage_summary.csv` in `8_results_analysis/` |

### Wrappers

The `phase*.py` scripts are thin wrappers around the implementation scripts.

| Wrapper | Implementation |
| --- | --- |
| `phase3_match.py` | `match_smartds_parquets_impl.py` |
| `phase4_cleanup.py` | `clean_up_bldgs_impl.py` |
| `phase4_select.py` | `select_representatives_impl.py` |
| `phase5a_download_residential.py` | `download_parquets_residential_impl.py` |
| `phase5a_download_commercial.py` | `download_parquets_commercial_impl.py` |
| `phase5b_scale.py` | `scale_feeder_curves_impl.py` |
| `phase5b_peak.py` | `find_max_day_curve_impl.py --scenario baseline` |
| `phase5b_variants_dm.py` | `find_max_day_curve_impl.py --scenario dm` |
| `phase5b_variants_uncontrolled.py` | `find_max_day_curve_impl.py --scenario uncontrolled` |

### Script notes

- `circuit_make_daily_list_sets.py` extracts the loadshape names of each circuit into a pickle.
- `review_parquet_matches.py` computes monthly statistics of the SMART-DS load parquets for matching.
- `combine_scenarios.py` produces the table that drives scenario-control selection.
- `save_needed_sd_parquets.py` lists the source parquets that Phase 6 needs.

### Handoffs

- `run_case.py` copies `review_parquet_matches.csv` from Phase 2 into `3_tolerance_matching/` before Phase 3.
- Phase 3 reads the Phase 1 metadata outputs.
- Phase 5b reads `parsed_loads_SUMMARY.csv`, the feeder registry, the Phase 4 final CSVs and the Phase 5a EULP parquets.
- Phase 5d reads the Phase 5b mapping CSVs from `5b_profile_generation/`.
- Phase 5b_variants and Phase 5c read the Phase 5d controls from `5d_scenario_controls/get_scenario_csv_controls/`.
- Phase 5c reads the daily parquets from `5b_profile_generation/daily_parquets/`.
- Phase 6 reads the Phase 5b mapping CSV, the Phase 5c CSV folders and `folder_timestamps.pkl`.
- Phase 7a copies `0_experimental_design/mixes_fixed.yaml` to `7_circuit_instantiation/mixes.yaml` in the workspace, after it removes any other `mixes.yaml`, `mixes.yml` or `mixes.json` in that folder. Phase 7b reads that copy.
- Phase 7 reads the profile roots `<STATE>_4_profhp`, `<STATE>_6_profhp_dm` and `<STATE>_7_profhp_un`. It indexes the CSVs under their `daily_csvs/` subfolders. Phase 7a builds these roots from the Phase 5c CSVs.
- Phase 8 reads the Phase 7 outputs from `7_circuit_instantiation/`.
