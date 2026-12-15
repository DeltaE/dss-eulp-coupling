#!/usr/bin/env python3
"""
run_case.py - Instantiation-management compatibility layer for the SMART-DS x EULP pipeline.

A "case" pins one TOPOLOGY (which SMART-DS circuit) x one DONOR (which EULP state).
Seasons (summer, winter) are preconfigured and run for every case. Scenario mixes / LHS
are intentionally OUT of scope here - they live downstream in 0_experimental_design (the
LHS) and Phase 7 (DER deployment).

This layer runs only the DETERMINISTIC instantiation chain (the proven fire-test sequence):
    pre -> 1 -> 2 -> 3 -> 4 -> growth -> 5a -> 5b -> 5d -> 5b_variants -> 5c -> 5c_variants -> 6 -> 6_variants -> mix_days -> 7a -> 7b -> 7c -> 8
It sets the PIPELINE_* environment variables the existing scripts already read
(see pipeline_utils.py) and shells out to them. No core pipeline code is modified.

Usage:
    python run_case.py --case configs/cases/NC_GSO_urban__NC.yaml --all
    python run_case.py --case configs/cases/NC_GSO_urban__NC.yaml --phase pre
    python run_case.py --case configs/cases/NC_GSO_urban__NC.yaml --phase 5c --season summer
    python run_case.py --case configs/cases/NC_GSO_urban__NC.yaml --all --dry-run
    python run_case.py --case configs/cases/NC_GSO_urban__NC.yaml --all --settings path/to/settings

--settings names a folder of override files with the names of the repository's settings
files: topology_registry.yaml, donor_registry.yaml, defaults.yaml, local.yaml,
pipeline_config.yaml and growth.yaml. Each file holds only the keys it changes and is
merged over the repository's file: mappings merge key by key, any other value replaces the
repository's. pipeline_config.yaml takes no key path the repository's file lacks,
defaults.yaml no new top-level key, growth.yaml (merged over configs/growth.yaml) no key
path outside its two maps keyed by topology or feeder. The phases read the merged
pipeline_config.yaml and growth.yaml through PIPELINE_SETTINGS_DIR; resolved_case.yaml and
<run_dir>/settings/ record the overrides.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is required: pip install pyyaml")

REPO_ROOT = Path(__file__).resolve().parent
CONFIG_DIR = REPO_ROOT / "configs"
sys.path.insert(0, str(REPO_ROOT / "7_circuit_instantiation"))
from heating_split import is_baseline_only
from pipeline_utils import load_mixes
from pipeline_utils import (SETTINGS_ENV, check_settings_dir, merge_settings, read_settings_file,
                            settings_key_paths)
from pipeline_utils import GIVEN_DAYS_FILE, read_given_days, uses_mix_days
from pipeline_utils import building_assignment
from pipeline_utils import horizon_days
from pipeline_utils import growth_on, growth_settings, load_growth
import baseline_review


def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _with_settings(base: dict, settings, name: str) -> dict:
    """base with the settings file <name> of the --settings folder merged over it."""
    override = read_settings_file(settings, name) if settings else None
    return base if override is None else merge_settings(base, override, name)


def _git_info() -> dict:
    def _run(args):
        try:
            return subprocess.check_output(
                ["git", *args], cwd=REPO_ROOT, stderr=subprocess.DEVNULL
            ).decode().strip()
        except Exception:
            return "unknown"

    return {"branch": _run(["rev-parse", "--abbrev-ref", "HEAD"]),
            "commit": _run(["rev-parse", "HEAD"])}


def _subst(value: str, ctx: dict) -> str:
    for key, val in ctx.items():
        value = value.replace("{" + key + "}", str(val))
    return value


def resolve_case(case_path: Path, settings=None) -> dict:
    """Merge case + registries + defaults + local into one resolved dict. Each configs/
    file has the settings file of the same name (--settings folder) merged over it."""
    case = _load_yaml(case_path)
    topo_reg = _with_settings(_load_yaml(CONFIG_DIR / "topology_registry.yaml"), settings,
                              "topology_registry.yaml")["topologies"]
    donor_reg = _with_settings(_load_yaml(CONFIG_DIR / "donor_registry.yaml"), settings,
                               "donor_registry.yaml")["donors"]
    defaults = _with_settings(_load_yaml(CONFIG_DIR / "defaults.yaml"), settings, "defaults.yaml")

    local_path = CONFIG_DIR / "local.yaml"
    settings_local = bool(settings) and (Path(settings) / "local.yaml").is_file()
    if not local_path.exists() and not settings_local:
        sys.exit(f"Missing {local_path}.\n"
                 f"  -> copy configs/local.yaml.example to configs/local.yaml and edit it.")
    local = _with_settings(_load_yaml(local_path) if local_path.exists() else {}, settings, "local.yaml")

    topo_id, donor_id = case["topology_id"], case["donor_id"]
    if topo_id not in topo_reg:
        sys.exit(f"Unknown topology_id '{topo_id}' (not in topology_registry.yaml).")
    if donor_id not in donor_reg:
        sys.exit(f"Unknown donor_id '{donor_id}' (not in donor_registry.yaml).")
    topo, donor = topo_reg[topo_id], donor_reg[donor_id]

    if topo.get("status") != "ready":
        sys.exit(f"Topology '{topo_id}' is status='{topo.get('status')}', not ready.\n"
                 f"  -> extract a real SMART-DS circuit, fill its paths, set status: ready.")
    if donor.get("status") != "ready":
        sys.exit(f"Donor '{donor_id}' is status='{donor.get('status')}', not ready.")

    smart_ds_base = local.get("smart_ds_base")
    if not smart_ds_base:
        sys.exit("local.yaml must define smart_ds_base.")
    eulp_metadata_root = local.get("eulp_metadata_root")
    if not eulp_metadata_root:
        sys.exit("local.yaml must define eulp_metadata_root.")
    if not Path(eulp_metadata_root).is_dir():
        sys.exit(f"eulp_metadata_root folder does not exist: {eulp_metadata_root}")
    eulp_metadata_root = Path(eulp_metadata_root).as_posix()
    pv_profile = donor.get("pv_profile") or {}
    if pv_profile.get("source") != "smartds" or not pv_profile.get("file"):
        sys.exit(f"Donor '{donor_id}' needs pv_profile with source: smartds and file: "
                 f"<path relative to smart_ds_base> in donor_registry.yaml.")
    pv_profile_file = (Path(smart_ds_base) / pv_profile["file"]).as_posix()
    topo_relpath = Path(topo["smart_ds_relpath"])
    smart_ds_root = Path(smart_ds_base) / topo_relpath
    if topo.get("circuit_folder"):
        smart_ds_root = smart_ds_root / topo["circuit_folder"]
    smart_ds_root = smart_ds_root.as_posix()
    mixes_file = defaults.get("mixes_file")
    if not mixes_file:
        sys.exit("defaults.yaml must define mixes_file.")
    mixes_file = Path(mixes_file)
    if not mixes_file.is_absolute():
        mixes_file = REPO_ROOT / mixes_file

    # Donor parquet pool is the deterministic sibling of the opendss tree:
    #   <dataset>/<morphology>/base_timeseries/opendss  ->  <dataset>/<morphology>/parquet_data
    # Co-located across GSO/AUS (confirmed: loose com_*/res_* at the parquet_data root).
    # The same physical folder feeds BOTH PIPELINE_PARQUET_ROOT (donor pool, Phase 2)
    # and PIPELINE_SMART_DS_PARQUET_ROOT (SMART-DS load parquets, Phase 6 kVAr).
    # Optional escape hatch: a topology entry may set parquet_relpath to override the
    # derived path for datasets that stage the pool elsewhere (e.g. a future SFO layout).
    parquet_relpath = topo.get("parquet_relpath")
    if parquet_relpath:
        parquet_root = (Path(smart_ds_base) / parquet_relpath).as_posix()
    else:
        parquet_root = (Path(smart_ds_base) / topo_relpath.parent.parent / "parquet_data").as_posix()

    return {
        "case_id": case.get("case_id", case_path.stem),
        "topology_id": topo_id,
        "donor_id": donor_id,
        "smart_ds_root": smart_ds_root,
        "parquet_root": parquet_root,
        "eulp_metadata_root": eulp_metadata_root,
        "mixes_file": mixes_file.resolve().as_posix(),
        "circuit_folder": topo.get("circuit_folder"),
        "donor_state": donor["donor_state"],
        "max_feeders": case.get("execution", {}).get("max_feeders", "null"),
        "eulp_download_date": donor.get("eulp_download_date"),
        "pv_profile_file": pv_profile_file,
        "seasons": defaults.get("seasons", ["summer", "winter"]),
        "phase_order": defaults.get("phase_order", []),
        "base_env": defaults.get("base_env", {}),
        "local": local,
    }


def inherited_pipeline_names() -> list:
    """The names of the PIPELINE_* variables of the caller's environment, sorted."""
    return sorted(k for k in os.environ if k.startswith("PIPELINE_"))


def build_env(resolved: dict, season: str) -> dict:
    """Compose the PIPELINE_* contract the existing scripts read (pipeline_utils.py).
    Every PIPELINE_* variable of the caller's environment is dropped first, so the phases
    see only the values set here (inherited_pipeline_names lists the dropped names)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIPELINE_")}
    env.update({k: str(v) for k, v in resolved["base_env"].items()})
    work_root = resolved["work_root"]
    env["PIPELINE_STATE"] = resolved["donor_state"]            # donor side
    env["PIPELINE_SEASON"] = season
    env["PIPELINE_WORK_ROOT"] = work_root
    env["PIPELINE_RUNS_ROOT"] = resolved["runs_root"]
    env["PIPELINE_SMART_DS_ROOT"] = resolved["smart_ds_root"]  # topology side (opendss)
    env["PIPELINE_MAX_FEEDERS"] = str(resolved["max_feeders"])
    env["PIPELINE_FEEDER_REGISTRY_PATH"] = os.path.join(work_root, "feeder_registry.json")
    # Per-topology donor pool (derived in resolve_case). Both roots coincide for
    # co-located datasets; threaded explicitly so the architectural split is preserved.
    env["PIPELINE_PARQUET_ROOT"] = resolved["parquet_root"]            # donor pool, Phase 2
    env["PIPELINE_SMART_DS_PARQUET_ROOT"] = resolved["parquet_root"]   # SMART-DS load parquets, Phase 6
    env["PIPELINE_EULP_METADATA_ROOT"] = resolved["eulp_metadata_root"]  # EULP metadata CSVs, Phase 1
    env["PIPELINE_EULP_DOWNLOAD_DATE"] = str(resolved["eulp_download_date"])  # donor registry
    env["PIPELINE_MIXES_FILE"] = resolved["mixes_file"]  # mixes_file in defaults.yaml, Phase 7a
    env["PIPELINE_PV_PROFILE_FILE"] = resolved["pv_profile_file"]  # donor pv_profile, Phase 7c
    if resolved["local"].get("evwatts_extract_dir"):  # EV WATTS extract, Phase 7 deploy (ev_cars)
        env["PIPELINE_EVWATTS_EXTRACT_DIR"] = Path(resolved["local"]["evwatts_extract_dir"]).as_posix()
    # The folders prepare_data.py fills, Phase 7 deploy (nhts_days, session_rows, offpeak_start)
    for key, name in (("nhts_extract_dir", "PIPELINE_NHTS_EXTRACT_DIR"),
                      ("ev_profiles_dir", "PIPELINE_EV_PROFILES_DIR"),
                      ("tariffs_dir", "PIPELINE_TARIFFS_DIR")):
        if resolved["local"].get(key):
            env[name] = Path(resolved["local"][key]).as_posix()
    # --settings folder; pipeline_utils.load_config merges its pipeline_config.yaml. A value
    # inherited from the caller's environment is dropped when --settings is not given.
    env.pop(SETTINGS_ENV, None)
    if resolved.get("settings"):
        env[SETTINGS_ENV] = resolved["settings"]
    return env


def run_phase(phase_id, phase_def, resolved, season, env, log, dry_run) -> bool:
    ctx = {"python": f'"{sys.executable}"',
           "smart_ds_root": resolved["smart_ds_root"],
           "max_feeders": resolved["max_feeders"],
           "work_root": resolved["work_root"],
           "state": resolved["donor_state"],
           "topology_id": resolved["topology_id"]}
    phase_env = dict(env)
    for k, v in (phase_def.get("env") or {}).items():
        phase_env[k] = _subst(str(v), ctx)

    def emit(msg):
        print(msg)
        log.write(msg + "\n")
        log.flush()

    emit(f"\n=== [{season}] PHASE {phase_id} ===")
    for step in phase_def.get("steps", []):
        if "copy" in step:
            src = _subst(step["copy"][0], ctx)
            dst = _subst(step["copy"][1], ctx)
            src_p, dst_p = Path(src), Path(dst)
            if not src_p.is_absolute():
                src_p = REPO_ROOT / src_p
            if not dst_p.is_absolute():
                dst_p = REPO_ROOT / dst_p
            if dst.endswith("/"):
                dst_p = dst_p / src_p.name
            emit(f"  copy {src} -> {dst}")
            if not dry_run:
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_p, dst_p)
        elif "cmd" in step:
            cmd = _subst(step["cmd"], ctx)
            rel_cwd = step.get("cwd", ".")
            emit(f"  run ({rel_cwd}): {cmd}")
            if not dry_run:
                # shell=True routes through cmd.exe on Windows and /bin/sh on POSIX --
                # different quoting/escaping rules for the same command string. On
                # POSIX, run the already-substituted string as an argv list instead
                # (no shell involved at all); Windows keeps its proven shell=True path.
                if os.name == "posix":
                    rc = subprocess.run(shlex.split(cmd), cwd=REPO_ROOT / rel_cwd,
                                        env=phase_env, shell=False).returncode
                else:
                    rc = subprocess.run(cmd, cwd=REPO_ROOT / rel_cwd,
                                        env=phase_env, shell=True).returncode
                if rc != 0:
                    emit(f"  !! command failed (exit {rc})")
                    return False

    for verify_args in verify_calls(phase_def, resolved):
        emit(f"  verify {' '.join(verify_args)}")
        if dry_run:
            continue
        if os.name == "posix":
            rc = subprocess.run([sys.executable, "verify_phase.py", *verify_args],
                                cwd=REPO_ROOT, env=env, shell=False).returncode
        else:
            rc = subprocess.run(f"{ctx['python']} verify_phase.py {' '.join(verify_args)}",
                                cwd=REPO_ROOT, env=env, shell=True).returncode
        if rc != 0:
            emit(f"  !! verify failed (exit {rc})")
            return False
    return True


def verify_calls(phase_def, resolved) -> list:
    """The verify_phase.py argument lists to run after a phase, in order.
    - verify: --phase <verify> once per scenario in verify_scenarios (baseline when the
      key is absent; baseline passes no --scenario).
    - verify_mix_days, under peak_day_rule per_circuit, given or per_substation: every
      phase it lists, for baseline, dm and uncontrolled, with --mix <mix> for each mix of
      the mixes file that phase mix_days writes a subtree for (uses_mix_days: every mix
      under given and per_substation, each mix that is not 100 % baseline under
      per_circuit, and every mix under per_circuit with growth on)."""
    def scenario_args(scen):
        return [] if scen == "baseline" else ["--scenario", scen]
    calls = []
    verify = phase_def.get("verify")
    if verify:
        for scen in phase_def.get("verify_scenarios", ["baseline"]):
            calls.append(["--phase", str(verify)] + scenario_args(scen))
    rule = resolved["peak_day_rule"]
    if phase_def.get("verify_mix_days") and rule in ("per_circuit", "given", "per_substation"):
        mixes = load_mixes(resolved["mixes_file"])
        for mix, mix_cfg in mixes.items():
            if not uses_mix_days(rule, is_baseline_only(mix_cfg["shares"]), resolved.get("growth_on", False)):
                continue
            for verify_phase in phase_def["verify_mix_days"]:
                for scen in ("baseline", "dm", "uncontrolled"):
                    calls.append(["--phase", str(verify_phase)] + scenario_args(scen) + ["--mix", mix])
    return calls


def write_manifest(run_dir: Path, resolved: dict, season: str) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "case_id": resolved["case_id"],
        "topology": {"topology_id": resolved["topology_id"],
                     "smart_ds_root": resolved["smart_ds_root"],
                     "circuit_folder": resolved["circuit_folder"]},
        "donor": {"donor_state": resolved["donor_state"],
                  "eulp_download_date": resolved["eulp_download_date"],
                  "pv_profile_file": resolved["pv_profile_file"],
                  "season": season},
        "git": _git_info(),
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    if resolved.get("settings"):
        manifest["settings"] = {"folder": resolved["settings"], "files": resolved["settings_files"]}
        (run_dir / "settings").mkdir(exist_ok=True)
        for name in resolved["settings_files"]:
            shutil.copy2(Path(resolved["settings"]) / name, run_dir / "settings" / name)
    if resolved.get("building_list"):
        # building_assignment given: the caller's list, beside the copies of the settings files
        manifest["building_assignment"] = {"mode": "given", "file": resolved["building_list"]}
        (run_dir / "settings").mkdir(exist_ok=True)
        shutil.copy2(resolved["building_list"], run_dir / "settings" / Path(resolved["building_list"]).name)
    with open(run_dir / "resolved_case.yaml", "w", encoding="utf-8") as fh:
        yaml.safe_dump(manifest, fh, sort_keys=False)


def prepare_work_root(work_root: str) -> None:
    for rel_path in [
        "1_data_provenance/outputs/pipeline_state",
        "2_circuit_matching/circuits_plain_format",
        "3_tolerance_matching",
        "4_quota_assignment",
        "5b_profile_generation/daily_parquets",
        "5c_csv_conversion",
        "5d_scenario_controls/combine_scenarios",
        "5d_scenario_controls/get_scenario_csv_controls",
        "6_kvar_preparation",
        "7_circuit_instantiation",
        "7_circuit_instantiation/profiles_use_bench",
        "8_results_analysis",
    ]:
        os.makedirs(os.path.join(work_root, rel_path), exist_ok=True)


def _check_no_spaces_in_posix_paths(resolved: dict) -> None:
    """On POSIX, phase 'cmd' strings are split with shlex.split() after
    template substitution (see run_phase()) instead of going through a shell.
    A substituted value containing a space would be mis-split into two argv
    tokens with no error, so refuse to proceed rather than run a subtly wrong
    command line."""
    if os.name != "posix":
        return
    candidates = {
        "PIPELINE_WORK_ROOT": resolved["work_root"],
        "PIPELINE_SMART_DS_ROOT": resolved["smart_ds_root"],
        "PIPELINE_PARQUET_ROOT": resolved["parquet_root"],
        "python interpreter path": sys.executable,
    }
    offenders = {k: v for k, v in candidates.items() if " " in str(v)}
    if offenders:
        detail = "\n".join(f"  {k}: {v!r}" for k, v in offenders.items())
        sys.exit(
            "Refusing to run: the following path(s) contain a space, which "
            "breaks the POSIX shlex.split() command path in run_phase():\n"
            f"{detail}\n"
            "Move the data / work root / interpreter to a space-free path."
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Run a topology x donor instantiation case.")
    ap.add_argument("--case", required=True, type=Path)
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--phase", help="single phase id (e.g. pre, 1, 5c)")
    grp.add_argument("--all", action="store_true", help="run the full deterministic phase order")
    ap.add_argument("--season", choices=["summer", "winter"], help="run one season only")
    ap.add_argument("--dry-run", action="store_true", help="print commands without executing")
    ap.add_argument("--settings", type=Path, help="folder of settings files merged over the repository's")
    args = ap.parse_args()

    settings = None
    if args.settings:
        settings = args.settings.resolve()
        settings_names = check_settings_dir(settings)
    resolved = resolve_case(args.case, settings)
    if settings:
        resolved["settings"] = settings.as_posix()
        resolved["settings_files"] = {name: settings_key_paths(read_settings_file(settings, name))
                                      for name in settings_names}
    # The scripts read peak_day_rule through pipeline_utils.load_config; a bad value
    # stops here before any phase runs.
    pipeline_config = _with_settings(_load_yaml(REPO_ROOT / "pipeline_config.yaml"), settings,
                                     "pipeline_config.yaml")
    rule = pipeline_config.get("peak_day_rule")
    if rule not in ("per_group", "per_circuit", "given", "per_substation"):
        sys.exit(f"[FAIL] peak_day_rule in pipeline_config.yaml is {rule!r}; "
                 f"expected one of per_group, per_circuit, given, per_substation.")
    # peak_day_rule given reads one day per circuit and season from
    # <settings>/given_days.csv; the file and the rule come together or not at all.
    has_given_days = bool(settings) and (settings / GIVEN_DAYS_FILE).is_file()
    if rule == "given" and not settings:
        print("[FAIL] peak_day_rule given needs --settings <folder> holding given_days.csv.")
        sys.exit(1)
    if rule == "given" and not has_given_days:
        print(f"[FAIL] peak_day_rule given: {settings.as_posix()}/{GIVEN_DAYS_FILE} not found.")
        sys.exit(1)
    if has_given_days and rule != "given":
        print(f"[FAIL] {settings.as_posix()}/{GIVEN_DAYS_FILE} is present but peak_day_rule is "
              f"{rule}; set peak_day_rule: given or remove the file.")
        sys.exit(1)
    if rule == "given":
        given_days = read_given_days(settings)
        resolved["settings_files"][GIVEN_DAYS_FILE] = sorted(
            f"{feeder} {season} {month:02d}-{day:02d}"
            for (feeder, season), (month, day) in given_days.items())
    resolved["peak_day_rule"] = rule
    # building_assignment (who chooses the buildings): a bad mode, or given without its
    # file, stops here before any phase runs. Phase 4 reads and checks the file.
    building_mode, building_list_file = building_assignment(pipeline_config, settings)
    if building_mode == "given":
        resolved["building_list"] = building_list_file.as_posix()
    # horizon_days (the window of days around the peak day): a value that is not a whole
    # number of days, 1 or above, stops here before any phase runs.
    horizon_days(pipeline_config)
    # growth.yaml (load growth over planning years): a bad value in any key stops here
    # before any phase runs. growth_years 0, the default, is growth off.
    growth = growth_settings(load_growth(settings), resolved["topology_id"])
    resolved["growth_on"] = growth_on(growth)
    # baseline_review in growth.yaml: a bad value stops here, and so does a review without
    # a mix with 100 % baseline heating, whose circuit folder gives the review its window.
    if baseline_review.review_on(growth) and baseline_review.baseline_mix(load_mixes(resolved["mixes_file"])) is None:
        print(f"[FAIL] baseline_review.mode is as_needed but {resolved['mixes_file']} holds no mix with 100 % "
              f"baseline heating; the review solves the window of such a mix.")
        sys.exit(1)
    phases =_load_yaml(CONFIG_DIR / "phases.yaml")
    seasons = [args.season] if args.season else resolved["seasons"]
    phase_ids = [args.phase] if args.phase else resolved["phase_order"]

    runs_root = Path(resolved["local"].get("runs_root", "runs"))
    if not runs_root.is_absolute():
        runs_root = REPO_ROOT / runs_root
    runs_root = runs_root.resolve()
    resolved["runs_root"] = runs_root.as_posix()
    print(f"Case {resolved['case_id']}: topology={resolved['topology_id']} "
          f"donor={resolved['donor_state']} seasons={seasons}")
    print(f"  PIPELINE_SMART_DS_ROOT={resolved['smart_ds_root']}")
    print(f"  PIPELINE_PARQUET_ROOT={resolved['parquet_root']}")
    print(f"  PIPELINE_EULP_METADATA_ROOT={resolved['eulp_metadata_root']}")
    print(f"  peak_day_rule={rule}")
    if resolved.get("building_list"):
        print(f"  building_assignment=given file={resolved['building_list']}")
    if settings:
        print(f"  settings={resolved['settings']}")
        for name, paths in resolved["settings_files"].items():
            print(f"  settings {name}: {', '.join(paths)}")

    workspaces = {season: (runs_root / resolved["case_id"] / season / "workspace").resolve()
                  for season in seasons}
    # --all checks every requested season before anything runs or is created.
    existing = [ws for ws in workspaces.values() if ws.exists()] if args.all else []
    if existing and args.dry_run:
        for ws in existing:
            print(f"  note: {ws.as_posix()} already exists; a run without --dry-run refuses it.")
    elif existing:
        sys.exit("These workspaces already exist:\n"
                 + "".join(f"  {ws.as_posix()}\n" for ws in existing)
                 + "A run always starts from an empty workspace.\n"
                 "Delete those folders to rerun these case-seasons, or run a different case.")

    overall_ok = True
    for season in seasons:
        work_root = workspaces[season]
        resolved["work_root"] = str(work_root)
        _check_no_spaces_in_posix_paths(resolved)
        print(f"  PIPELINE_WORK_ROOT={resolved['work_root']}")
        run_dir = runs_root / resolved["case_id"] / season
        env = build_env(resolved, season)
        ignored = inherited_pipeline_names()
        env_note = f"[env] ignored inherited {', '.join(ignored)}" if ignored else None
        if env_note:
            print(env_note)
        if args.dry_run:
            # A dry run writes nothing: no records, no workspace, no log.
            for key in sorted(k for k in env if k.startswith("PIPELINE_")):
                print(f"  {key}={env[key]}")
            log_file = io.StringIO()
        else:
            write_manifest(run_dir, resolved, season)
            prepare_work_root(resolved["work_root"])
            log_file = open(run_dir / "run_log.txt", "a", encoding="utf-8")
        status = {}
        with log_file as log:
            log.write(f"\n##### run {_dt.datetime.now().isoformat(timespec='seconds')} "
                      f"season={season} phases={phase_ids} dry_run={args.dry_run}\n")
            if env_note:
                log.write(env_note + "\n")
            for pid in phase_ids:
                if pid not in phases:
                    log.write(f"  (no definition for phase {pid}, skipping)\n")
                    status[pid] = "undefined"
                    continue
                ok = run_phase(pid, phases[pid], resolved, season, env, log, args.dry_run)
                status[pid] = "ok" if ok else "failed"
                if not ok:
                    overall_ok = False
                    break
        if args.dry_run:
            print(f"[{season}] dry run: nothing written")
            continue
        with open(run_dir / "phase_status.json", "w", encoding="utf-8") as fh:
            json.dump(status, fh, indent=2)
        print(f"[{season}] status: {status}  ->  {run_dir}")

    sys.exit(0 if overall_ok else 1)


if __name__ == "__main__":
    main()
