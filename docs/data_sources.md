# Data sources

Three settings of `pipeline_config.yaml` read third-party files that the repository
does not hold: `ev_cars: session_rows`, `ev_cars: nhts_days` and
`ev_control: offpeak_start`. A default run reads none of them.

`prepare_data.py` downloads these files into folders outside the repository and checks
each one against `configs/data_manifest.yaml`. The manifest holds, for every file, its
source URL, its commit or label, its SHA-256 and its terms. The folders are
`nhts_extract_dir`, `ev_profiles_dir` and `tariffs_dir` in `configs/local.yaml`
(README, "Prerequisites for a cold clone").

This page lists each source, what the repository downloads from it, and the terms
found on the source's own pages. The pages were read on 2026-12-01.

## 2017 National Household Travel Survey

- Publisher: U.S. Department of Transportation, Federal Highway Administration.
- URL: https://nhts.ornl.gov/assets/2016/download/Csv.zip, the CSV files of the 2017
  survey. The NHTS downloads page is https://nhts.ornl.gov/downloads. The codebook is
  at https://nhts.ornl.gov/assets/codebook.pdf.
- Version: the download carries no version name. The manifest pins the archive by its
  size and SHA-256.
- What the repository downloads: `Csv.zip`. `prepare_data.py` unpacks `hhpub.csv`,
  `vehpub.csv` and `trippub.csv` to a temporary folder.
  `7_circuit_instantiation/build_nhts_extract.py` then builds four extracts of
  vehicle-days into `nhts_extract_dir`: `NC_nhts2017_vehicle_days.csv`,
  `NC_nhts2017_vehicle_days_weekend.csv`, `TX_nhts2017_vehicle_days.csv` and
  `TX_nhts2017_vehicle_days_weekend.csv`. The rules of the extract are in the
  docstring of that script.
- Read by: `ev_cars: nhts_days` (weekday extracts, and weekend extracts with
  `horizon_days` above 1) and `ev_cars: session_rows` (weekday extracts).
- Terms: the NHTS pages state no licence and no terms for passing the files on. The
  repository does not redistribute the files; download them from the URL above.
- Citation: NHTS asks users of its data to acknowledge the source, where possible with
  a formal citation. The request is on https://nhts.ornl.gov/downloads and in
  `Citation.docx` inside `Csv.zip`. The citation is: U.S. Department of
  Transportation, Federal Highway Administration, 2017 National Household Travel
  Survey, http://nhts.ornl.gov.

## Team-Nando EV-Demand-Profiles

- Publisher: The University of Melbourne. The profiles come from the Electric Nation
  trial of home charging in the United Kingdom.
- URL: https://github.com/Team-Nando/EV-Demand-Profiles.
- Commit: `348e141`. The manifest and `check_curve.source` in
  `7_circuit_instantiation/data_ev_cars/ev_inputs.yaml` hold the full commit id, and
  the download URLs of the manifest name that commit.
- What the repository downloads: two files of the folder
  `Diversified EV Profiles/without Daily Plug-in Factor/csv files (spreadsheet)/`,
  `Weekday - Level 2 - Diversified (Median) of 100 EVs.csv` and
  `Weekday - Level 2 - Diversified (75th percentile) of 100 EVs.csv`.
  `prepare_data.py` writes them to `ev_profiles_dir/without_daily_plug_in_factor/`.
- Read by: `ev_cars: session_rows`, as the check curve named in `ev_inputs.yaml`.
- Terms: the source repository holds no licence file at this commit, and GitHub
  reports no licence for it. Its README says that the profiles "can be used by
  distribution companies, consultancies, researchers, students or any other interested
  party". The repository does not redistribute the files; download them from the URL
  above.

## OpenEI U.S. Utility Rate Database

- Publisher: OpenEI (Open Energy Information), developed and maintained by the National
  Laboratory of the Rockies with funding from the U.S. Department of Energy.
- URL: https://openei.org/wiki/Utility_Rate_Database. The API documentation is at
  https://openei.org/services/doc/rest/util_rates/?version=7.
- Labels: each rate is one record, named by its label.
  - NC: `6998c33ad3c1f5b8140d5ab2`, Duke Energy Carolinas, LLC, "RT (Residential
    Service Time of Use)", https://apps.openei.org/IURDB/rate/view/6998c33ad3c1f5b8140d5ab2.
  - TX: `68b7ac90f9265971c2050c50`, Austin Energy, "Residential Time-of-Use Pilot
    Program", https://apps.openei.org/IURDB/rate/view/68b7ac90f9265971c2050c50.
- What the repository downloads: `prepare_data.py` requests each record from the API,
  version 7, with `detail=full` and `getpage=<label>`, and writes it to `tariffs_dir`
  as `NC_urdb_rate.json` and `TX_urdb_rate.json` with its source URL, the request
  without the key, and the fetch time. The request needs an OpenEI API key, free at
  https://openei.org/services/api/signup/; `openei_api_key_file` in
  `configs/local.yaml` names a text file that holds it. The manifest pins each rate by
  the SHA-256 of its rate record, so a record that OpenEI changes stops the script.
- Read by: `ev_control: offpeak_start`.
- Terms: the OpenEI pages state: "Content is available under Creative Commons Zero
  unless otherwise noted." The line is at the foot of
  https://openei.org/wiki/Utility_Rate_Database and of each rate page. The OpenEI Terms
  of Use are at https://openei.org/wiki/OpenEI:General_disclaimer. The repository does
  not redistribute the files; fetch them from the API.
