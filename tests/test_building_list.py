# -*- coding: utf-8 -*-
"""
Tests of a building list given by the caller (building_assignment in pipeline_config.yaml,
building_list.py): the setting and its stops, the format of the list, the four checks with
their messages, the rule that gives each customer its building, the loadshape names, the
customer table and the final lists of Phase 4, and mode draw, under which the module writes
nothing. test_building_list_phases.py tests the later phases. Phase 4 runs in subprocesses
on small made-up work folders and feeder folders. No pipeline run, no EULP data.
"""

import csv
import json
import os
import subprocess
import sys

import pandas as pd
import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import building_list as bl  # noqa: E402
from pipeline_utils import SETTINGS_ENV, building_assignment  # noqa: E402
from test_caller_settings import _ensure_local_yaml  # noqa: E402

STATE = "TX"
HEADER = "representative,shape,sector,bldg_id,count\n"
SELECT = os.path.join(REPO_ROOT, "4_quota_assignment", "phase4_select.py")


def _load(name, bus, shape, phases=1, kw=1.0):
    return (f"New Load.{name} conn=wye bus1={bus} kV=0.12 Vminpu=0.8 Vmaxpu=1.2 model=1 kW={kw} kvar=0.2 "
            f"Phases={phases} yearly={shape}\n\n")


def _home(name, shape):
    return _load(f"{name}_1", f"{name}.1", shape) + _load(f"{name}_2", f"{name}.2", shape)


def _shape_line(shape):
    return (f"New Loadshape.{shape} npts= 35040 interval=0.25 mult = (file=../profiles/{shape}.csv) "
            f"qmult = (file=../profiles/{shape.replace('_kw_', '_kvar_')}.csv)\n\n")


# Feeder f1: five homes on res_1, one on res_2, three businesses on com_11, one on com_10 and
# one on com_13, a shape that no building matches. Feeder f2: two homes on res_1, one
# business on com_11.
F1_LOADS = ("".join(_home(f"load_{c}", "res_kw_1_pu") for c in "abcde") + _home("load_f", "res_kw_2_pu")
            + "".join(_load(f"load_{c}", f"{c}.1.2.3", "com_kw_11_pu", 3, 30.0) for c in "ghi")
            + _load("load_j", "j.1.2.3", "com_kw_10_pu", 3, 50.0) + _load("load_k", "k.1.2.3", "com_kw_13_pu", 3, 5.0))
F1_SHAPES = "".join(_shape_line(s) for s in ("res_kw_1_pu", "res_kw_2_pu", "com_kw_11_pu", "com_kw_10_pu",
                                             "com_kw_13_pu"))
F2_LOADS = _home("load_p", "res_kw_1_pu") + _home("load_q", "res_kw_1_pu") + _load("load_r", "r.1.2.3", "com_kw_11_pu", 3)
F2_SHAPES = "".join(_shape_line(s) for s in ("res_kw_1_pu", "com_kw_11_pu"))
SUMMARY = [("f1", "1", "res", 1, 10, 5), ("f1", "1", "res", 2, 2, 1), ("f1", "3", "com", 11, 3, 3),
           ("f1", "3", "com", 10, 1, 1), ("f1", "3", "com", 13, 1, 1),
           ("f2", "1", "res", 1, 4, 2), ("f2", "3", "com", 11, 1, 1)]
MATCHED = {"com": {"com_10.parquet": [600], "com_11.parquet": [700, 701, 702], "com_13.parquet": []},
           "res": {"res_1.parquet": [10, 11, 12, 13], "res_2.parquet": [20, 21]}}
# Three buildings for the five homes of res_1 on f1, rows not in bldg_id order
LIST_ROWS = [("f1", "res_1.parquet", "res", 12, 1), ("f1", "res_1.parquet", "res", 10, 2),
             ("f1", "res_1.parquet", "res", 11, 2), ("f1", "res_2.parquet", "res", 20, 1),
             ("f1", "com_11.parquet", "com", 700, 3), ("f1", "com_10.parquet", "com", 600, 1),
             ("f2", "res_1.parquet", "res", 12, 2), ("f2", "com_11.parquet", "com", 701, 1)]


def _list_text(rows):
    return HEADER + "".join(",".join(str(v) for v in r) + "\n" for r in rows)


def _case(root, rows=LIST_ROWS, summary=SUMMARY, mode="given", feeders=(("f1", F1_LOADS, F1_SHAPES),
                                                                         ("f2", F2_LOADS, F2_SHAPES))):
    """A made-up case: a SMART-DS folder with the feeders, a work folder with the files of
    phases pre to 4 that the module reads, and a settings folder with the list. Returns
    (work folder, environment of the phase scripts, the list)."""
    work, sds, settings = root / "ws", root / "sds" / "sub", root / "settings"
    meta = work / "1_data_provenance" / "outputs" / "pipeline_state"
    for sub in (meta, work / "3_tolerance_matching", work / "4_quota_assignment", work / "5b_profile_generation",
                settings):
        sub.mkdir(parents=True)
    registry = {"state": STATE, "feeders": [], "circuit_name_map": {}, "reverse_circuit_map": {}}
    for i, (name, loads, shapes) in enumerate(feeders, start=1):
        (sds / name).mkdir(parents=True)
        (sds / name / "Loads.dss").write_text(loads, encoding="utf-8", newline="\n")
        (sds / name / "LoadShapes.dss").write_text(shapes, encoding="utf-8", newline="\n")
        registry["feeders"].append({"circuit_id": i, "circuit": f"circuit_{i}", "substation": "sub",
                                    "feeder_name": name, "original_path": f"{name}/", "flat_dir": f"{name}/"})
        registry["circuit_name_map"][name] = f"circuit_{i}"
        registry["reverse_circuit_map"][f"circuit_{i}"] = name
    (work / "feeder_registry.json").write_text(json.dumps(registry), encoding="utf-8")
    pd.DataFrame([{"Feeder": f, "Phases": p, "Yearly_Type": t, "Yearly_Number": n, "Count_of_Load_Name": c,
                   "REAL_LOAD_COUNT": r, "Parquet_Name": f"{t}_{n}.parquet"} for f, p, t, n, c, r in summary]
                 ).to_csv(work / "parsed_loads_SUMMARY.csv", index=False)
    for sector, sets in MATCHED.items():
        pd.DataFrame([{"Source_File": s, "State": STATE, "Matched_Buildings": str(b), "Tolerance": 5}
                      for s, b in sets.items()]).to_csv(
            work / "3_tolerance_matching" / f"df_{sector}_matches_out_{STATE}.csv", index=False)
    com = pd.DataFrame({"bldg_id": [600, 700, 701, 702], "State": STATE,
                        "in.comstock_building_type": ["Warehouse", "SmallOffice", "SmallOffice", "RetailStandalone"],
                        "in.sqft": [9000.0, 3000.0, 3500.0, 7000.0],
                        "in.building_america_climate_zone": ["Hot-Humid"] * 4,
                        "out.electricity.total.peak_demand": [40.0, 20.0, 25.0, 60.0]})
    com.to_csv(work / "4_quota_assignment" / f"commercial_data_SELECT_STATES_FILTERED_{STATE}.csv", index=False)
    pd.concat([com, pd.DataFrame({"bldg_id": [900, 901], "State": STATE, "in.comstock_building_type": "Hospital",
                                  "in.sqft": [90000.0, 80000.0],
                                  "in.building_america_climate_zone": ["Hot-Humid", "Hot-Dry"],
                                  "out.electricity.total.peak_demand": [70.0, 75.0]})]).to_csv(
        meta / "commercial_data_SELECT_STATES.csv", index=False)
    res = pd.DataFrame({"bldg_id": [10, 11, 12, 13, 20, 21], "State": STATE,
                        "in.vacancy_status": ["Occupied"] * 5 + ["Vacant"],
                        "in.geometry_building_type_acs": "Single-Family Detached",
                        "income_group": ["Mid", "Mid", "High", "Low", "Low", "Mid"]})
    for tier in ("Low", "Mid", "High"):
        res[res["income_group"] == tier].to_csv(
            work / "4_quota_assignment" / f"residential_data_SELECT_STATES_FILTERED_{tier.lower()}_{STATE}.csv",
            index=False)
    list_path = settings / "buildings.csv"
    list_path.write_text(_list_text(rows), encoding="utf-8", newline="\n")
    block = {"building_assignment": {"mode": mode, "file": "buildings.csv" if mode == "given" else None},
             "smartds_repairs": False}
    (settings / "pipeline_config.yaml").write_text(yaml.safe_dump(block), encoding="utf-8")
    env = dict(os.environ, PIPELINE_STATE=STATE, PIPELINE_SEASON="winter", PIPELINE_WORK_ROOT=str(work),
               PIPELINE_SMART_DS_ROOT=str(sds), PIPELINE_MAX_FEEDERS="null",
               PIPELINE_FEEDER_REGISTRY_PATH=str(work / "feeder_registry.json"),
               PIPELINE_EULP_DOWNLOAD_DATE="20250330", PIPELINE_PARQUET_ROOT=str(root / "pool"),
               PYTHONIOENCODING="utf-8")
    env[SETTINGS_ENV] = str(settings)
    return work, env, list_path


def _run(script, env, *args):
    return subprocess.run([sys.executable, script, *args], cwd=os.path.dirname(script), env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)


def _rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _cfg(env, monkeypatch):
    """The loaded configuration of a made-up case, in this process."""
    for key, value in env.items():
        if key.startswith("PIPELINE_"):
            monkeypatch.setenv(key, value)
    from pipeline_utils import load_config
    return load_config()


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------
def test_tracked_default_is_draw():
    with open(os.path.join(REPO_ROOT, "pipeline_config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    assert cfg["building_assignment"] == {"mode": "draw", "file": None}
    assert building_assignment(cfg) == ("draw", None)


def test_setting_stops(tmp_path, capsys):
    def stop(block, settings=None):
        with pytest.raises(SystemExit) as e:
            building_assignment({"building_assignment": block}, settings)
        assert e.value.code == 1
        return capsys.readouterr().out

    assert "building_assignment.mode in pipeline_config.yaml is 'listed'; expected one of draw, given." in \
        stop({"mode": "listed", "file": None})
    assert "[FAIL] building_assignment.mode" in stop(None)
    assert "building_assignment.mode is given but building_assignment.file is None" in stop({"mode": "given", "file": None})
    assert "a relative path; it needs --settings <folder>" in stop({"mode": "given", "file": "b.csv"})
    assert f"[FAIL] building_assignment.file {(tmp_path / 'b.csv').as_posix()} not found." in \
        stop({"mode": "given", "file": "b.csv"}, tmp_path)
    (tmp_path / "b.csv").write_text(HEADER, encoding="utf-8")
    assert building_assignment({"building_assignment": {"mode": "given", "file": "b.csv"}}, tmp_path) == \
        ("given", tmp_path / "b.csv")
    absolute = str(tmp_path / "b.csv")
    assert building_assignment({"building_assignment": {"mode": "given", "file": absolute}}) == ("given", tmp_path / "b.csv")
    # draw does not read the file
    assert building_assignment({"building_assignment": {"mode": "draw", "file": "missing.csv"}}) == ("draw", None)


def test_dry_run_stops_on_a_missing_list_and_names_a_given_one(tmp_path):
    local_path, metadata_dir = _ensure_local_yaml()
    env = {k: v for k, v in os.environ.items() if k != SETTINGS_ENV}
    case_path = os.path.join(REPO_ROOT, "configs", "cases", "NC_GSO_urban__NC.yaml")

    def dry_run():
        return subprocess.run([sys.executable, os.path.join(REPO_ROOT, "run_case.py"), "--case", case_path, "--all",
                               "--season", "summer", "--dry-run", "--settings", str(tmp_path)],
                              cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, env=env)
    try:
        (tmp_path / "pipeline_config.yaml").write_text("building_assignment:\n  mode: given\n  file: b.csv\n",
                                                       encoding="utf-8")
        proc = dry_run()
        assert proc.returncode == 1
        assert f"[FAIL] building_assignment.file {(tmp_path / 'b.csv').resolve().as_posix()} not found." in proc.stdout
        assert "PHASE" not in proc.stdout
        (tmp_path / "b.csv").write_text(HEADER, encoding="utf-8")
        proc = dry_run()
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert f"building_assignment=given file={(tmp_path / 'b.csv').resolve().as_posix()}" in proc.stdout
        (tmp_path / "pipeline_config.yaml").write_text("building_assignment:\n  mode: both\n", encoding="utf-8")
        proc = dry_run()
        assert proc.returncode == 1 and "building_assignment.mode in pipeline_config.yaml is 'both'" in proc.stdout
    finally:
        if metadata_dir:
            os.remove(local_path)
            os.rmdir(metadata_dir)


# ---------------------------------------------------------------------------
# The list and its checks
# ---------------------------------------------------------------------------
def test_read_list_accepts_a_byte_order_mark_and_blank_rows(tmp_path):
    path = tmp_path / "b.csv"
    path.write_text(HEADER + "f1,res_1.parquet,res,10,2\n\n f1 , com_9-North.parquet , com , 700 , 1 \n",
                    encoding="utf-8-sig")
    rows, message = bl.read_list(path)
    assert message is None
    assert rows == [{"row": 2, "representative": "f1", "shape": "res_1.parquet", "sector": "res", "bldg_id": 10,
                     "count": 2},
                    {"row": 4, "representative": "f1", "shape": "com_9-North.parquet", "sector": "com",
                     "bldg_id": 700, "count": 1}]


def test_format_check_lists_every_failing_row(tmp_path):
    path = tmp_path / "b.csv"
    where = path.as_posix()
    path.write_text("feeder,shape,sector,bldg_id,count\nf1,res_1.parquet,res,10,2\n", encoding="utf-8")
    assert bl.read_list(path)[1] == (f"[FAIL] building list {where} row 1: header is 'feeder,shape,sector,bldg_id,"
                                     f"count'; expected representative,shape,sector,bldg_id,count.")
    path.write_text(HEADER, encoding="utf-8")
    assert bl.read_list(path)[1] == f"[FAIL] building list {where} has no data row."
    path.write_text(HEADER + "f1,res_1.parquet,res,10\n"            # row 2: four fields
                    "f1,res_1.parquet,hom,10,2\n"                   # row 3: sector
                    "f1,com_1.parquet,res,10,2\n"                   # row 4: sector is not the prefix of shape
                    "f1,res_1.parquet,res,10.5,2\n"                 # row 5: bldg_id
                    "f1,res_1.parquet,res,10,0\n"                   # row 6: count below 1
                    "f1,res_1.parquet,res,11,two\n"                 # row 7: count
                    ",res_1.parquet,res,11,2\n"                     # row 8: no feeder
                    "f1,res_1.parquet,res,12,2\n"
                    "f1,res_1.parquet,res,12,1\n", encoding="utf-8")  # row 10: given twice
    rows, message = bl.read_list(path)
    assert message == "\n".join([
        f"[FAIL] building list {where}: 8 row(s) fail the format check.",
        "  row 2: 4 fields; expected 5.",
        "  row 3 (feeder f1, shape res_1.parquet): sector is 'hom'; expected res or com.",
        "  row 4 (feeder f1, shape com_1.parquet): shape is 'com_1.parquet'; expected res_<number>.parquet, the "
        "sector as its prefix.",
        "  row 5 (feeder f1, shape res_1.parquet): bldg_id is '10.5'; expected a whole number.",
        "  row 6 (feeder f1, shape res_1.parquet): count is '0'; expected a whole number, 1 or more.",
        "  row 7 (feeder f1, shape res_1.parquet): count is 'two'; expected a whole number, 1 or more.",
        "  row 8 (feeder , shape res_1.parquet): representative is empty.",
        "  row 10 (feeder f1, shape res_1.parquet): bldg_id 12 is given twice for this feeder and shape, in rows 9 "
        "and 10."])
    assert [r["row"] for r in rows] == [9]


def _checked(rows, feeders=None, real=None):
    listed = [{"row": i, "representative": f, "shape": s, "sector": k, "bldg_id": b, "count": c}
              for i, (f, s, k, b, c) in enumerate(rows, start=2)]
    feeders = feeders or {"f1": bl.customers_by_shape(bl.read_customers(F1_LOADS.splitlines()))}
    matched = {shape: set(ids) for sets in MATCHED.values() for shape, ids in sets.items()}
    real = real or {(f, f"{t}_{n}.parquet"): str(r) for f, _, t, n, _, r in SUMMARY}
    return bl.check_list(listed, "b.csv", feeders, matched, real)


F1_ROWS = [r for r in LIST_ROWS if r[0] == "f1"]


def test_a_sound_list_passes_and_an_empty_matched_set_is_noted():
    messages, notes = _checked(F1_ROWS)
    assert messages == []
    assert notes == ["[building list] feeder f1, shape com_13.parquet: the matched set is empty; no row is expected "
                     "and its 1 customer(s) get no building, as under draw."]


def test_check_2_a_building_outside_the_matched_set():
    rows = [("f1", "res_1.parquet", "res", 20, 1) if r[3] == 12 else r for r in F1_ROWS] + \
        [("f1", "com_13.parquet", "com", 600, 1)]
    messages, _ = _checked(rows)
    assert messages == [
        "[FAIL] building list b.csv: 2 row(s) name a building outside the matched set of its shape "
        "(Matched_Buildings of the Phase 3 table of its sector).\n"
        "  row 2: feeder f1, shape res_1.parquet, bldg_id 20; the matched set holds 4 building(s).\n"
        "  row 8: feeder f1, shape com_13.parquet, bldg_id 600; the matched set holds 0 building(s)."]


def test_check_3_counts_that_do_not_add_up_with_the_real_load_count():
    rows = [(f, s, k, b, 2 if b == 700 else c) for f, s, k, b, c in F1_ROWS] + [("f1", "res_9.parquet", "res", 10, 1)]
    messages, _ = _checked(rows, real={("f1", "com_11.parquet"): "4", ("f1", "res_1.parquet"): "5"})
    # checks 2 to 4 are all made: the row of a shape that is not on the feeder fails two of them
    assert messages == [
        "[FAIL] building list b.csv: 1 row(s) name a building outside the matched set of its shape "
        "(Matched_Buildings of the Phase 3 table of its sector).\n"
        "  row 8: feeder f1, shape res_9.parquet, bldg_id 10; the matched set holds 0 building(s).",
        "[FAIL] building list b.csv: the counts of 2 feeder and shape pair(s) do not add up to the existing "
        "customers of the shape.\n"
        "  feeder f1, shape com_11.parquet: the counts add up to 2 over 1 row(s) (rows 6); existing customers 3; "
        "REAL_LOAD_COUNT 4.\n"
        "  feeder f1, shape res_9.parquet: the counts add up to 1 over 1 row(s) (rows 8); existing customers 0; "
        "REAL_LOAD_COUNT none."]


def test_check_4_a_shape_with_customers_and_no_row():
    messages, notes = _checked([r for r in F1_ROWS if r[1] not in ("res_2.parquet", "com_10.parquet")])
    assert messages == [
        "[FAIL] building list b.csv: 2 shape(s) with existing customers have no row for their feeder.\n"
        "  feeder f1, shape com_10.parquet: 1 existing customer(s), REAL_LOAD_COUNT 1; the matched set holds 1 "
        "building(s).\n"
        "  feeder f1, shape res_2.parquet: 1 existing customer(s), REAL_LOAD_COUNT 1; the matched set holds 2 "
        "building(s)."]
    assert len(notes) == 1 and "com_13.parquet" in notes[0]


def test_a_customer_counts_for_its_first_loadshape_in_sorted_order():
    loads = _load("load_x_1", "x.1", "res_kw_7_pu") + _load("load_x_2", "x.2", "res_kw_3_pu") + \
        _load("load_1", "y.1", "res_kw_7_pu") + _load("load_z", "z.1", "oth_kw_1_pu") + "New Load.load_w bus1=w.1\n"
    customers = bl.read_customers(loads.splitlines())
    assert customers == {"load_x": ["res_kw_3_pu", "res_kw_7_pu"], "load_z": ["oth_kw_1_pu"], "load_w": []}
    assert bl.customers_by_shape(customers) == {"res_3.parquet": ["load_x"]}
    assert "load" in bl.read_customers(loads.splitlines(), with_load=True)


# ---------------------------------------------------------------------------
# Which customer takes which building, and the loadshape names
# ---------------------------------------------------------------------------
def test_names():
    assert bl.shape_of_loadshape("res_kw_9312-North_pu") == "res_9312-North.parquet"
    assert bl.shape_of_loadshape("flat") is None
    assert bl.loadshape_of_shape("res_9312-North.parquet") == "res_kw_9312-North_pu"
    assert bl.own_loadshape("com_11.parquet", 700) == "com_kw_11b700_pu"
    assert bl.shape_of_loadshape(bl.own_loadshape("com_11.parquet", 700)) == "com_11b700.parquet"
    # the readers of loadshape names accept the name of a building
    sys.path.insert(0, os.path.join(REPO_ROOT, "7_circuit_instantiation", "deployer_modules"))
    from der_sizing import loadshape_building
    assert loadshape_building("com_kw_11b700_pu") == ("com", "11b700")
    assert "com_11b700".split("_") == ["com", "11b700"]                 # Phase 5c
    import growth_plan
    assert growth_plan.shape_parquet("com_kw_11b700_pu") == "com_11b700.parquet"
    assert not growth_plan.GROWTH_ROW.search("x,com_11b700.parquet\n")  # not a row the growth phase added


def _assigned(tmp_path, rows):
    path = tmp_path / "b.csv"
    path.write_text(_list_text(rows), encoding="utf-8")
    listed, message = bl.read_list(path)
    assert message is None
    feeders = {"f1": bl.customers_by_shape(bl.read_customers(F1_LOADS.splitlines())),
               "f2": bl.customers_by_shape(bl.read_customers(F2_LOADS.splitlines()))}
    return bl.assign_customers(listed, feeders)


def test_customers_by_name_take_buildings_by_bldg_id_whatever_the_row_order(tmp_path):
    table = _assigned(tmp_path, LIST_ROWS)
    assert table == _assigned(tmp_path, LIST_ROWS[::-1])
    assert table == _assigned(tmp_path, sorted(LIST_ROWS, key=lambda r: (r[4], r[3])))
    res_1 = [(r[1], r[4], r[5]) for r in table if r[0] == "f1" and r[2] == "res_1.parquet"]
    assert res_1 == [("load_a", 10, "res_kw_1b10_pu"), ("load_b", 10, "res_kw_1b10_pu"),
                     ("load_c", 11, "res_kw_1b11_pu"), ("load_d", 11, "res_kw_1b11_pu"),
                     ("load_e", 12, "res_kw_1b12_pu")]
    # bldg_id is sorted as a number: 9 comes before 10
    rows = [("f1", "res_1.parquet", "res", 10, 4), ("f1", "res_1.parquet", "res", 9, 1)] + \
        [r for r in LIST_ROWS if r[:2] != ("f1", "res_1.parquet")]
    assert [r[4] for r in _assigned(tmp_path, rows) if r[0] == "f1" and r[2] == "res_1.parquet"] == [9, 10, 10, 10, 10]


def test_a_shape_with_one_building_keeps_its_loadshape_name(tmp_path):
    table = _assigned(tmp_path, LIST_ROWS)
    by_customer = {(r[0], r[1]): r for r in table}
    # one building on the feeder: the SMART-DS name, whatever the other feeder does
    assert {r[5] for r in table if r[2] == "com_11.parquet"} == {"com_kw_11_pu"}
    assert by_customer[("f1", "load_g")][4] == 700 and by_customer[("f2", "load_r")][4] == 701
    assert {r[5] for r in table if r[0] == "f2" and r[2] == "res_1.parquet"} == {"res_kw_1_pu"}
    assert by_customer[("f1", "load_f")][2:] == ["res_2.parquet", "res", 20, "res_kw_2_pu"]
    # a shape without rows: no building, the SMART-DS name
    assert by_customer[("f1", "load_k")] == ["f1", "load_k", "com_13.parquet", "com", "", "com_kw_13_pu"]
    # one row per customer, by feeder and name
    assert [(r[0], r[1]) for r in table] == [("f1", f"load_{c}") for c in "abcdefghijk"] + \
        [("f2", f"load_{c}") for c in "pqr"]


def test_split_count_and_load_count():
    assert bl.split_count(6, 2, 3) == 4 and isinstance(bl.split_count(6, 2, 3), int)
    assert bl.split_count(5, 5, 5) == 5
    assert bl.split_count(4, 2, 5) == 1.6
    assert bl.split_count(7, 1, 3) == 7 / 3
    assert bl.load_count("7") == 7 and isinstance(bl.load_count(7.0), int)
    assert bl.load_count("1.6") == 1.6


# ---------------------------------------------------------------------------
# Phase 4 and the later phases, in subprocesses
# ---------------------------------------------------------------------------
def test_phase_4_stops_with_each_message_and_writes_nothing(tmp_path):
    for i, (rows, text) in enumerate([
            ([("f1", "res_1.parquet", "res", 20, 5)] + [r for r in LIST_ROWS if r[:2] != ("f1", "res_1.parquet")],
             "1 row(s) name a building outside the matched set of its shape"),
            ([(f, s, k, b, 1 if (f, b) == ("f1", 10) else c) for f, s, k, b, c in LIST_ROWS],
             "feeder f1, shape res_1.parquet: the counts add up to 4 over 3 row(s) (rows 2, 3, 4); existing "
             "customers 5; REAL_LOAD_COUNT 5."),
            ([r for r in LIST_ROWS if r[:2] != ("f2", "com_11.parquet")],
             "feeder f2, shape com_11.parquet: 1 existing customer(s), REAL_LOAD_COUNT 1; the matched set holds 3 "
             "building(s).")]):
        work, env, list_path = _case(tmp_path / str(i), rows)
        proc = _run(SELECT, env)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert f"[FAIL] building list {list_path.as_posix()}:" in proc.stdout and text in proc.stdout
        assert not any(name.startswith(f"{STATE}_") for name in os.listdir(work / "4_quota_assignment"))


def test_phase_4_writes_the_customer_table_and_the_final_lists(tmp_path):
    work, env, list_path = _case(tmp_path, LIST_ROWS + [("f9", "res_1.parquet", "res", 10, 7)])
    proc = _run(SELECT, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "rows for feeders outside this case, left out: f9 (1 row(s))" in proc.stdout
    assert "feeder f1, shape com_13.parquet: the matched set is empty" in proc.stdout
    assert ("feeder f1: 11 customers on 5 shapes, 10 with a building; shapes by number of buildings: "
            "1 building(s)=3, 3 building(s)=1; customers whose legs name more than one loadshape: 0") in proc.stdout
    table = _rows(work / "4_quota_assignment" / f"{STATE}_building_assignment.csv")
    assert list(table[0]) == bl.TABLE_COLUMNS and len(table) == 14
    assert sorted({r["loadshape"] for r in table if r["Feeder"] == "f1" and r["shape"] == "res_1.parquet"}) == \
        ["res_kw_1b10_pu", "res_kw_1b11_pu", "res_kw_1b12_pu"]
    # the final lists: one row per Parquet_Name and building
    final_res = _rows(work / "4_quota_assignment" / f"{STATE}_final_residential.csv")
    assert [(r["Chosen_Parquet"], r["bldg_id"]) for r in final_res] == [
        ("res_1.parquet", "12"), ("res_1b10.parquet", "10"), ("res_1b11.parquet", "11"), ("res_1b12.parquet", "12"),
        ("res_2.parquet", "20")]
    final_com = _rows(work / "4_quota_assignment" / f"{STATE}_final_commercial.csv")
    assert [(r["Chosen_Parquet"], r["bldg_id"]) for r in final_com] == [
        ("com_10.parquet", "600"), ("com_11.parquet", "700"), ("com_11.parquet", "701")]
    assert final_com[1]["in.comstock_building_type"] == "SmallOffice" and final_com[1]["in.sqft"] == "3000.0"


def test_a_made_name_that_is_a_loadshape_of_the_case_stops(tmp_path):
    loads = F1_LOADS + _home("load_z", "res_kw_1b10_pu")
    shapes = F1_SHAPES + _shape_line("res_kw_1b10_pu")
    work, env, list_path = _case(tmp_path, [r for r in LIST_ROWS if r[0] == "f1"],
                                 feeders=(("f1", loads, shapes),))
    proc = _run(SELECT, env)
    assert proc.returncode == 1
    assert (f"[FAIL] building list {list_path.as_posix()}: the loadshape name(s) res_kw_1b10_pu made for a building "
            f"of a shape with several buildings are loadshape names of the case already.") in proc.stdout


def test_a_leg_left_on_a_shape_with_several_buildings_stops(tmp_path):
    # load_y has a leg on res_1 and takes its building from res_0, its first loadshape
    loads = F1_LOADS + _load("load_y_1", "y.1", "res_kw_0_pu") + _load("load_y_2", "y.2", "res_kw_1_pu")
    work, env, list_path = _case(tmp_path, [r for r in LIST_ROWS if r[0] == "f1"],
                                 feeders=(("f1", loads, F1_SHAPES + _shape_line("res_kw_0_pu")),))
    proc = _run(SELECT, env)
    assert proc.returncode == 1
    assert "1 load name(s) have a Load line on a shape that the list gives several buildings" in proc.stdout
    assert "feeder f1, load name load_y: a Load line on loadshape res_kw_1_pu" in proc.stdout


# ---------------------------------------------------------------------------
# Mode draw
# ---------------------------------------------------------------------------
def test_under_draw_the_module_writes_nothing_and_changes_nothing(tmp_path, monkeypatch):
    work, env, _ = _case(tmp_path, mode="draw")
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    cfg = _cfg(env, monkeypatch)
    assert not bl.given(cfg)
    lines, base_to_daily, by_parquet = ["New Load.load_a_1 yearly=res_kw_1_pu\n"], {"load_a": {"res_kw_1_pu"}}, {}
    frames = (pd.DataFrame({"Parquet_Name": ["res_1.parquet"]}), pd.DataFrame(), pd.DataFrame())
    assert bl.loads_lines(cfg, "f1", lines) is lines
    assert bl.loadshape_lines(cfg, "f1", lines) is lines
    assert bl.loads_text(cfg, "f1", "text") == "text"
    assert bl.customer_shapes(cfg, "f1", base_to_daily) is base_to_daily
    assert bl.final_by_parquet(cfg, "f1", by_parquet, []) is by_parquet
    assert all(a is b for a, b in zip(bl.feeder_frames(cfg, "f1", *frames), frames))
    assert bl.shape_parquet(cfg, "res_1b10.parquet") == "res_1b10.parquet"
    copy = tmp_path / "sds" / "sub" / "f1"
    stamp = os.stat(copy / "Loads.dss").st_mtime_ns
    bl.relabel_folder(cfg, "f1", copy)
    assert os.stat(copy / "Loads.dss").st_mtime_ns == stamp
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before


def test_a_given_run_without_its_table_stops(tmp_path, monkeypatch, capsys):
    work, env, _ = _case(tmp_path)
    cfg = _cfg(env, monkeypatch)
    with pytest.raises(SystemExit) as e:
        bl.loads_lines(cfg, "f1", [])
    assert e.value.code == 1
    assert "is missing. Run phase 4 first." in capsys.readouterr().out
