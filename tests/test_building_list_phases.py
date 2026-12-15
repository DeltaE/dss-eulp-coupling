# -*- coding: utf-8 -*-
"""
Tests of a building list given by the caller in the phases after Phase 4
(building_assignment in pipeline_config.yaml, building_list.py): the map and recipe rows of
Phase 5b with their REAL_LOAD_COUNT, the profile files of Phase 5c, the Loads.dss and
LoadShapes.dss that the growth phase, phase mix_days and Phase 7b read, the kvar ratio of
Phase 6, and the growth phase with a business's listed building and with a building new
to the feeder. The phase scripts run in subprocesses on the made-up work folders of
test_building_list.py. No pipeline run, no EULP data.
"""

import json
import os
import subprocess
import sys

import pandas as pd
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import building_list as bl  # noqa: E402
import test_growth  # noqa: E402
from test_building_list import (F1_LOADS, F1_SHAPES, F2_LOADS, SELECT, STATE, SUMMARY, _case, _cfg,  # noqa: E402
                                _rows, _run, _shape_line)

SCALE = os.path.join(REPO_ROOT, "5b_profile_generation", "scale_feeder_curves_impl.py")
TO_CSV = os.path.join(REPO_ROOT, "5c_csv_conversion", "parquet_to_csv.py")
GROWTH = os.path.join(REPO_ROOT, "growth_plan.py")
ENERGY = "out.electricity.total.energy_consumption"


# ---------------------------------------------------------------------------
# Phases 5b and 5c
# ---------------------------------------------------------------------------
def test_three_buildings_give_three_names_three_profile_files_and_one_map_row_each(tmp_path):
    work, env, list_path = _case(tmp_path)
    proc = _run(SELECT, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    table = _rows(work / "4_quota_assignment" / f"{STATE}_building_assignment.csv")
    assert sorted({r["loadshape"] for r in table if r["Feeder"] == "f1" and r["shape"] == "res_1.parquet"}) == \
        ["res_kw_1b10_pu", "res_kw_1b11_pu", "res_kw_1b12_pu"]

    # Phase 5b: one map row per feeder, loadshape and building
    proc = _run(SCALE, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    bldg_map = _rows(work / "5b_profile_generation" / f"{STATE}_parquet_and_bldgs.csv")
    rows = [(r["Feeder"], r["Yearly_Type"], r["Yearly_Number"], r["Parquet_Name"], str(int(float(r["bldg_id"]))),
             r["Count_of_Load_Name"], r["REAL_LOAD_COUNT"], r["Parquet_File"]) for r in bldg_map]
    assert sorted(rows) == sorted([
        ("f1", "res", "1b10", "res_1b10.parquet", "10", "4", "2", "10-0.parquet"),
        ("f1", "res", "1b11", "res_1b11.parquet", "11", "4", "2", "11-0.parquet"),
        ("f1", "res", "1b12", "res_1b12.parquet", "12", "2", "1", "12-0.parquet"),
        ("f1", "res", "2", "res_2.parquet", "20", "2", "1", "20-0.parquet"),
        ("f1", "com", "11", "com_11.parquet", "700", "3", "3", "700-0.parquet"),
        ("f1", "com", "10", "com_10.parquet", "600", "1", "1", "600-0.parquet"),
        ("f2", "res", "1", "res_1.parquet", "12", "4", "2", "12-0.parquet"),
        ("f2", "com", "11", "com_11.parquet", "701", "1", "1", "701-0.parquet")])
    assert len({(r[0], r[1], r[2]) for r in rows}) == len(rows)          # building_of finds exactly one row
    recipe = _rows(work / "5b_profile_generation" / f"{STATE}_required_parquets_per_feeder.csv")
    assert {(r["Feeder"], r["Parquet_File"]): r["REAL_LOAD_COUNT"] for r in recipe} == {
        ("f1", "10-0.parquet"): "2", ("f1", "11-0.parquet"): "2", ("f1", "12-0.parquet"): "1",
        ("f1", "20-0.parquet"): "1", ("f1", "700-0.parquet"): "3", ("f1", "600-0.parquet"): "1",
        ("f2", "12-0.parquet"): "2", ("f2", "701-0.parquet"): "1"}

    # Phase 5c: one profile file per loadshape name
    for feeder, season in (("f1", "winter"), ("f2", "winter")):
        folder = work / "5b_profile_generation" / "daily_parquets" / f"{STATE}_{feeder}_{season}"
        folder.mkdir(parents=True)
        for r in bldg_map:
            if r["Feeder"] == feeder:
                stamps = pd.date_range("2018-01-05", periods=96, freq="15min")
                pd.DataFrame({"timestamp": stamps, ENERGY: [int(float(r["bldg_id"])) / 4.0] * 96}).to_parquet(
                    folder / r["Parquet_File"], index=False)
    proc = _run(TO_CSV, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = work / "5c_csv_conversion"
    assert sorted(os.listdir(out / f"{STATE}_circuit_1_winter")) == [
        "com_kw_10_pu.csv", "com_kw_11_pu.csv", "res_kw_1b10_pu.csv", "res_kw_1b11_pu.csv", "res_kw_1b12_pu.csv",
        "res_kw_2_pu.csv"]
    assert sorted(os.listdir(out / f"{STATE}_circuit_2_winter")) == ["com_kw_11_pu.csv", "res_kw_1_pu.csv"]
    # each file is its own building's curve; com_kw_11_pu is another building on each feeder
    first = {name: (out / folder / name).read_text().split()[0]
             for folder in (f"{STATE}_circuit_1_winter", f"{STATE}_circuit_2_winter")
             for name in os.listdir(out / folder) if folder.endswith("1_winter") or name.startswith("com")}
    assert (out / f"{STATE}_circuit_1_winter" / "res_kw_1b11_pu.csv").read_text().split()[0] == "11.0000"
    assert (out / f"{STATE}_circuit_1_winter" / "com_kw_11_pu.csv").read_text().split()[0] == "700.0000"
    assert first["com_kw_11_pu.csv"] == "701.0000"


def test_real_load_count_of_a_shape_whose_count_differs_from_its_customers(tmp_path):
    summary = [(f, p, t, n, 9 if (f, t, n) == ("f1", "res", 1) else c, 4 if (f, t, n) == ("f1", "res", 1) else r)
               for f, p, t, n, c, r in SUMMARY]
    work, env, _ = _case(tmp_path, summary=summary)
    assert _run(SELECT, env).returncode == 0
    proc = _run(SCALE, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    bldg_map = _rows(work / "5b_profile_generation" / f"{STATE}_parquet_and_bldgs.csv")
    counts = {(r["Feeder"], r["Parquet_Name"]): (r["Count_of_Load_Name"], r["REAL_LOAD_COUNT"]) for r in bldg_map}
    # the shape's REAL_LOAD_COUNT 4 times the building's count over the 5 customers of the shape
    assert counts[("f1", "res_1b10.parquet")] == ("3.6", "1.6")
    assert counts[("f1", "res_1b11.parquet")] == ("3.6", "1.6")
    assert counts[("f1", "res_1b12.parquet")] == ("1.8", "0.8")
    # a shape with one building keeps its value as written
    assert counts[("f1", "com_11.parquet")] == ("3", "3") and counts[("f2", "res_1.parquet")] == ("4", "2")
    recipe = {(r["Feeder"], r["Parquet_File"]): r["REAL_LOAD_COUNT"]
              for r in _rows(work / "5b_profile_generation" / f"{STATE}_required_parquets_per_feeder.csv")}
    assert recipe[("f1", "10-0.parquet")] == "1.6" and recipe[("f1", "700-0.parquet")] == "3"
    assert abs(sum(float(v) for (f, _), v in recipe.items() if f == "f1") - 9.0) < 1e-12


# ---------------------------------------------------------------------------
# The feeder files as the growth phase, phase mix_days and Phase 7b read them
# ---------------------------------------------------------------------------
def test_loads_and_loadshapes_carry_each_customers_loadshape(tmp_path, monkeypatch):
    work, env, _ = _case(tmp_path)
    assert _run(SELECT, env).returncode == 0
    cfg = _cfg(env, monkeypatch)
    assert bl.given(cfg)
    lines = F1_LOADS.splitlines(keepends=True)
    new = bl.loads_lines(cfg, "f1", lines)
    changed = [(old, now) for old, now in zip(lines, new) if old != now]
    assert len(changed) == 10 and len(new) == len(lines)
    assert all(now == old.replace("yearly=res_kw_1_pu", f"yearly=res_kw_1b{b}_pu")
               for (old, now), b in zip(changed, [10, 10, 10, 10, 11, 11, 11, 11, 12, 12]))
    assert bl.loads_text(cfg, "f1", F1_LOADS) == "".join(new)
    # a feeder without a shape with several buildings: the lines themselves
    f2_lines = F2_LOADS.splitlines(keepends=True)
    assert bl.loads_lines(cfg, "f2", f2_lines) is f2_lines and bl.loads_text(cfg, "f2", F2_LOADS) is F2_LOADS
    shapes = bl.loadshape_lines(cfg, "f1", F1_SHAPES.splitlines(keepends=True))
    assert [ln.split()[1] for ln in shapes if ln.strip()] == [
        "Loadshape.res_kw_1b10_pu", "Loadshape.res_kw_1b11_pu", "Loadshape.res_kw_1b12_pu", "Loadshape.res_kw_2_pu",
        "Loadshape.com_kw_11_pu", "Loadshape.com_kw_10_pu", "Loadshape.com_kw_13_pu"]
    assert shapes[1] == ("New Loadshape.res_kw_1b11_pu npts= 35040 interval=0.25 mult = (file=../profiles/"
                         "res_kw_1b11_pu.csv) qmult = (file=../profiles/res_kvar_1b11_pu.csv)\n")
    base_to_daily = {"load_a": {"res_kw_1_pu"}, "load_e": {"res_kw_1_pu"}, "load_g": {"com_kw_11_pu"}}
    assert bl.customer_shapes(cfg, "f1", base_to_daily) == {
        "load_a": {"res_kw_1b10_pu"}, "load_e": {"res_kw_1b12_pu"}, "load_g": {"com_kw_11_pu"}}
    assert bl.customer_shapes(cfg, "f2", base_to_daily) is base_to_daily
    # the kvar ratio of a building's loadshape is that of its SMART-DS shape
    assert bl.shape_parquet(cfg, "res_1b11.parquet") == "res_1.parquet"
    assert bl.shape_parquet(cfg, "res_1.parquet") == "res_1.parquet"
    assert bl.shape_parquet(cfg, "com_g77.parquet") == "com_g77.parquet"

    # Phase 7b: the copy in the circuit folder, with its line endings; an untouched feeder is not written
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "Loads.dss").write_bytes(F1_LOADS.replace("\n", "\r\n").encode("utf-8"))
    (copy / "LoadShapes.dss").write_bytes(F1_SHAPES.encode("utf-8"))
    bl.relabel_folder(cfg, "f1", copy)
    assert (copy / "Loads.dss").read_bytes() == "".join(new).replace("\n", "\r\n").encode("utf-8")
    assert (copy / "LoadShapes.dss").read_bytes() == "".join(shapes).encode("utf-8")
    (copy / "Loads.dss").write_bytes(F2_LOADS.encode("utf-8"))
    before = os.stat(copy / "Loads.dss").st_mtime_ns
    bl.relabel_folder(cfg, "f2", copy)
    assert os.stat(copy / "Loads.dss").st_mtime_ns == before


# ---------------------------------------------------------------------------
# The growth phase
# ---------------------------------------------------------------------------
GROWTH_LOADS = test_growth.LOADS.replace("yearly=com_kw_12_pu", "yearly=com_kw_11_pu")
GROWTH_SHAPES = "".join(_shape_line(s) for s in ("res_kw_1_pu", "res_kw_2_pu", "com_kw_10_pu", "com_kw_11_pu"))
GROWTH_SUMMARY = [("f1", "1", "res", 1, 4, 2), ("f1", "1", "res", 2, 2, 1), ("f1", "3", "com", 10, 1, 1),
                  ("f1", "3", "com", 11, 2, 2)]
# load_c1 takes building 700 and load_c2 building 701, two buildings of the shape com_11
GROWTH_LIST = [("f1", "res_1.parquet", "res", 10, 2), ("f1", "res_2.parquet", "res", 20, 1),
               ("f1", "com_10.parquet", "com", 600, 1), ("f1", "com_11.parquet", "com", 701, 1),
               ("f1", "com_11.parquet", "com", 700, 1)]


def _growth_case(root, named):
    work, env, _ = _case(root, GROWTH_LIST, GROWTH_SUMMARY, feeders=(("f1", GROWTH_LOADS, GROWTH_SHAPES),))
    feeder = root / "sds" / "sub" / "f1"
    for name, key in (("Lines.dss", "lines.dss"), ("Transformers.dss", "transformers.dss"), ("Master.dss", "master.dss"),
                      ("LineCodes.dss", "linecodes.dss"), ("Buscoords.dss", "buscoords.dss")):
        (feeder / name).write_text(test_growth.TEXTS[key], encoding="utf-8", newline="\n")
    (root / "settings" / "growth.yaml").write_text(yaml.safe_dump({
        "growth_years": 5, "network_growth": {"mode": "off"},
        "named_loads": [{"feeder": "f1", "type": t, "count": 1, "year": 1} for t in named]}), encoding="utf-8")
    proc = _run(SELECT, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return work, env


def test_the_growth_phase_reads_the_listed_building_of_a_business(tmp_path):
    work, env = _growth_case(tmp_path, ["SmallOffice", "Warehouse"])
    proc = subprocess.run([sys.executable, GROWTH, "--topology-id", "any"], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    with open(work / "growth" / "growth_plan.json", encoding="utf-8") as f:
        plan = json.load(f)["feeders"]["f1"]
    named = {r["type"]: r for r in _rows(work / "growth" / "growth_named_loads.csv")}
    # a business takes the building the list gives it: an office is building 700 on load_c1's
    # own loadshape or 701 on load_c2's, never the shape's SMART-DS name
    office = named["SmallOffice"]
    assert office["new_to_feeder"] == "0"
    assert (office["bldg_id"], office["loadshape"]) in (("700", "com_kw_11b700_pu"), ("701", "com_kw_11b701_pu"))
    assert (named["Warehouse"]["bldg_id"], named["Warehouse"]["loadshape"]) == ("600", "com_kw_10_pu")
    customers = {r["name"]: r for r in _rows(work / "growth" / "growth_customers.csv")}
    assert customers[office["name"]]["building"] == office["bldg_id"]
    # every Load line of the plan is on a loadshape of the customer table or of the SMART-DS feeder
    table = {r["customer"]: r["loadshape"] for r in _rows(work / "4_quota_assignment" / f"{STATE}_building_assignment.csv")}
    assert table["load_c1"] == "com_kw_11b700_pu" and table["load_c2"] == "com_kw_11b701_pu"
    for unit in plan["units"]:
        for c in unit["customers"]:
            if unit["kind"] != "named":      # a copy takes the loadshape, and so the building, of its template
                assert c["shape"] == table[c["template"]]
        for ld in unit["loads"]:
            assert ld["yearly"] in set(table.values())


def test_a_named_load_with_a_building_new_to_the_feeder_keeps_its_own_row(tmp_path):
    work, env = _growth_case(tmp_path, ["Hospital"])
    proc = subprocess.run([sys.executable, GROWTH, "--topology-id", "any"], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    named = _rows(work / "growth" / "growth_named_loads.csv")[0]
    assert (named["bldg_id"], named["new_to_feeder"], named["loadshape"]) == ("900", "1", "com_kw_g900_pu")
    final = _rows(work / "4_quota_assignment" / f"{STATE}_final_commercial.csv")
    assert [(r["Chosen_Parquet"], r["bldg_id"]) for r in final] == [
        ("com_10.parquet", "600"), ("com_11b700.parquet", "700"), ("com_11b701.parquet", "701"),
        ("com_g900.parquet", "900")]
    summary = _rows(work / "parsed_loads_SUMMARY.csv")
    assert (summary[-1]["Parquet_Name"], summary[-1]["REAL_LOAD_COUNT"]) == ("com_g900.parquet", "0")
    # the list has no row for it, and the customer table none either
    table = _rows(work / "4_quota_assignment" / f"{STATE}_building_assignment.csv")
    assert "900" not in {r["bldg_id"] for r in table} and len(table) == 6
    # Phase 5b keeps the row of the new building beside the rows of the listed ones
    proc = _run(SCALE, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    bldg_map = {r["Parquet_Name"]: (str(int(float(r["bldg_id"]))), r["REAL_LOAD_COUNT"])
                for r in _rows(work / "5b_profile_generation" / f"{STATE}_parquet_and_bldgs.csv")}
    assert bldg_map == {"res_1.parquet": ("10", "2"), "res_2.parquet": ("20", "1"), "com_10.parquet": ("600", "1"),
                        "com_11b700.parquet": ("700", "1"), "com_11b701.parquet": ("701", "1"),
                        "com_g900.parquet": ("900", "0")}
