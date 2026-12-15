# -*- coding: utf-8 -*-
"""
Tests of the baseline review (baseline_review.py, baseline_review in configs/growth.yaml)
on small made-up feeders written by the test: the block and its checks; what "off"
leaves alone; the no-adoption circuit of the data year; the review of one feeder with a
stub in the place of the deploy and its engine (an item built, no step applies, a failed
solve undone); the items on every circuit folder before its first solve; the limits
table and the table of customers still below the band; the hooks of the deploy, of phase
growth, of phase pre and of Phase 8. No OpenDSS and no SMART-DS data.

Run under pytest: pytest tests/test_baseline_review.py
"""
import csv
import json
import os
import subprocess
import sys

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "7_circuit_instantiation"))
sys.path.insert(0, os.path.join(REPO_ROOT, "7_circuit_instantiation", "deployer_modules"))
import baseline_review as br  # noqa: E402
import network_growth as ng  # noqa: E402
import smartds_repairs as sr  # noqa: E402
from pipeline_utils import SETTINGS_ENV, growth_settings, load_growth  # noqa: E402

DEPLOY = os.path.join(REPO_ROOT, "7_circuit_instantiation", "power_flow_sim_daily_EV_STO_DG_deploy.py")
FEEDER, FOLDER = "sub_x--f1", "sub_x_circuit_1_base"
MASTER = ("Clear\n\nNew Circuit.feeder_x bus1=src pu=1.03 basekV=12.47 R1=1e-05 X1=1e-05\n\n"
          "Redirect LineCodes.dss\nRedirect Lines.dss\nRedirect Transformers.dss\nRedirect LoadShapes.dss\n"
          "Redirect Loads.dss\nnew monitor.m1 element=Line.m1x mode=0\nnew monitor.m2 element=Line.m1x mode=1\n"
          "new energymeter.m3 Line.m1x\n\nSet Voltagebases=[0.12, 0.208, 7.2, 12.47]\n\nCalcvoltagebases\n\n"
          "Solve mode=yearly stepsize=15m number=35040\nExport monitors m1\nExport monitors m2\n")
LINECODES = ("New Linecode.3P_OH_A nphases=3 r1=0.3 x1=0.4 units=km normamps=100.0\n"
             "New Linecode.3P_OH_B nphases=3 r1=0.2 x1=0.3 units=km normamps=300.0\n"
             "New Linecode.1P_OH_S nphases=1 r1=0.9 x1=0.5 units=km normamps=80.0\n")
LINES = ("New Line.m1x Units=m Length=200.0 bus1=src.1.2.3 bus2=b1.1.2.3 switch=n enabled=y phases=3 Linecode=3P_OH_A\n"
         "New Line.m2x Units=m Length=300.0 bus1=b1.1.2.3 bus2=b2.1.2.3 switch=n enabled=y phases=3 Linecode=3P_OH_A\n"
         "New Line.s1x Units=m Length=30.0 bus1=lv1.1 bus2=c1.1 switch=n enabled=y phases=1 Linecode=1P_OH_S\n")
TRANSFORMERS = ("New Transformer.t1x phases=1 windings=2 wdg=1 conn=wye Kv=7.2 kva=25.0 bus=b2.1 "
                "wdg=2 conn=wye Kv=0.12 kva=25.0 bus=lv1.1\n")
LOADS_ORIGINAL = ("New Load.load_a_1 conn=wye bus1=c1.1 kV=0.12 model=1 kW=3.0 kvar=1.0 phases=1 yearly=res_kw_1_pu\n"
                  "New Load.load_a_2 conn=wye bus1=c1.1 kV=0.12 model=1 kW=1.0 kvar=1.0 phases=1 yearly=res_kw_1_pu\n")
LOADS = ("New Load.load_a_1 conn=wye bus1=c1.1 kV=0.12 model=1 kW=0.75 kvar=0.5 phases=1 daily=res_kw_1_pu\n"
         "New Load.load_a_2 conn=wye bus1=c1.1 kV=0.12 model=1 kW=0.25 kvar=0.5 phases=1 daily=res_kw_1_pu\n")
LOADSHAPES = ("New Loadshape.res_kw_1_pu npts=96 interval=0.25 mult=(file=../profiles_use_bench/" + FOLDER +
              "/res_kw_1_pu.csv) qmult=(file=../profiles_use_bench/" + FOLDER + "/res_kvar_1_pu.csv)\n")
ASSIGN = {"heating": {"seed": 5}, "ev": {"perc": 0.1, "lvl2_perc": 0.8, "seed": 5, "effective_seed": 9},
          "pv": {"seed": 5, "residential": {"perc": 0.05, "hosts": ["load_a"]}, "commercial": {"hosts": []}},
          "storage": {"seed": 5, "storage_hosts": "x", "residential": {"hosts": ["load_a"]},
                      "commercial": {"hosts": []}},
          "ev_loads_uncontrolled": ["load_a"], "ev_loads_controlled": [], "ev_loads": ["load_a"],
          "storage_targets": ["load_a"], "pv_targets": ["load_a"], "season": "winter",
          "growth": {"growth_years": 5, "new_customers": ["load_a_gh1"]}}
ITEM = {"feeder": FEEDER, "mix": "base", "step": "reconductor", "line": "m2x", "linecode": "3P_OH_B", "circuits": 1}
CATALOG = {"feeders": {FEEDER: {"lines": {"3|mv|OH": [
    {"linecode": "3P_OH_A", "normamps": 100.0, "statement": LINECODES.splitlines()[0]},
    {"linecode": "3P_OH_B", "normamps": 300.0, "statement": LINECODES.splitlines()[1]}]}, "transformers": {}}},
    "substation": {"transformers": [{"name": "sub_t1", "kva": 20000.0}],
                   "regcontrol": {"vreg": 123.6, "band": 2.0, "ptratio": 60.0}}}
LIMIT_HEAD = ["limit", "setting", "elements_checked", "elements_over", "worst_element", "worst_value", "worst_step",
              "worst_date"]
ROUND_HEAD = ["round", "step", "items", "converged", "voltage_low_over", "line_over", "transformer_over", "note"]


def growth(text=""):
    """The checked growth settings: the tracked file with the keys of text over it."""
    raw = load_growth("")
    for key, value in (yaml.safe_load(text) or {}).items():
        raw[key] = dict(raw[key], **value) if isinstance(value, dict) else value
    return growth_settings(raw)


def stops(fn, *args):
    with pytest.raises(SystemExit) as e:
        fn(*args)
    return e.value.code


def write(folder, texts):
    os.makedirs(folder, exist_ok=True)
    for name, text in texts.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8", newline="") as f:
            f.write(text)


def feeder_files(lines=LINES, loads=LOADS):
    return {"Master.dss": MASTER, "LineCodes.dss": LINECODES, "Lines.dss": lines, "Transformers.dss": TRANSFORMERS,
            "Loads.dss": loads, "Loads_original.dss": LOADS_ORIGINAL, "LoadShapes.dss": LOADSHAPES,
            "LoadShapes_original.dss": "x\n"}


def workspace(tmp_path, mixes=("base", "mixed"), **kw):
    """A work root after instantiate_circuits.py: one feeder, one circuit folder per mix."""
    ws = tmp_path / "ws"
    root = ws / "7_circuit_instantiation"
    for mix in mixes:
        folder = root / f"sub_x_circuit_1_{mix}"
        write(folder / FEEDER, feeder_files(**kw))
        write(folder, {"scenario_assignments.json": json.dumps(ASSIGN), br.RUNNER: "# the deploy\n"})
        write(root / "profiles_use_bench" / f"sub_x_circuit_1_{mix}", {"res_kw_1_pu.csv": "1\n", "res_kvar_1_pu.csv": "1\n"})
    return ws, root


# ---------------------------------------------------------------- the block and its checks
def test_tracked_block_is_off():
    with open(os.path.join(REPO_ROOT, "configs", "growth.yaml"), encoding="utf-8") as f:
        block = yaml.safe_load(f)["baseline_review"]
    assert block == {"mode": "off", "voltage_band": "range_b", "max_rounds": 50}
    g = growth()
    assert br.settings(g) == {"mode": "off", "voltage_band": "range_b", "max_rounds": 50, "band": [0.9167, 1.0583]}
    assert br.review_on(g) is False
    on = growth("baseline_review: {mode: as_needed, voltage_band: range_a, max_rounds: 3.0}")
    assert br.settings(on) == {"mode": "as_needed", "voltage_band": "range_a", "max_rounds": 3, "band": [0.95, 1.05]}
    assert br.review_on(on) is True


@pytest.mark.parametrize("text, key", [
    ("baseline_review: {mode: off}", "mode"),                # off without quotes is a boolean
    ("baseline_review: {mode: planned}", "mode"),
    ("baseline_review: {voltage_band: repository}", "voltage_band"),
    ("baseline_review: {voltage_band: [0.9, 1.1]}", "voltage_band"),
    ("baseline_review: {max_rounds: -1}", "max_rounds"),
    ("baseline_review: {max_rounds: 2.5}", "max_rounds"),
    ("baseline_review: {max_rounds: true}", "max_rounds"),
    ("baseline_review: 5", "baseline_review is"),
])
def test_every_bad_value_of_the_block_stops(text, key, capsys):
    assert stops(br.settings, growth(text)) == 1
    out = capsys.readouterr().out
    assert out.startswith("[FAIL] growth.yaml: baseline_review") and key in out


def test_the_baseline_mix_is_the_first_mix_with_baseline_heating_only():
    mixes = {"a": {"shares": {"baseline": 0.5, "dm": 0.5, "un": 0.0}},
             "b": {"shares": {"baseline": 1.0, "dm": 0.0, "un": 0.0}},
             "c": {"shares": {"baseline": 1.0, "dm": 0.0, "un": 0.0}}}
    assert br.baseline_mix(mixes) == "b"
    assert br.baseline_mix({"a": mixes["a"]}) is None


# ---------------------------------------------------------------- "off" leaves everything alone
def test_off_prints_one_line_and_writes_nothing(tmp_path):
    env = dict(os.environ, PIPELINE_WORK_ROOT=str(tmp_path), PYTHONIOENCODING="utf-8")
    env.pop(SETTINGS_ENV, None)
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "baseline_review.py")], cwd=REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == '[review] baseline_review.mode is "off": no baseline review, nothing written.'
    assert list(tmp_path.iterdir()) == []


def test_off_keeps_the_deploy_and_the_phases_as_they_were():
    with open(DEPLOY, encoding="utf-8") as f:
        deploy = f.read()
    # every review branch of the deploy hangs on the key of scenario_assignments.json
    assert 'REVIEW = ASSIGN.get("baseline_review")' in deploy
    for line in deploy.splitlines():
        if "REVIEW" in line and not line.lstrip().startswith("#") and "REVIEW = ASSIGN" not in line:
            assert "REVIEW is not None" in line or "REVIEW is None" in line or 'REVIEW["' in line, line
    with open(os.path.join(REPO_ROOT, "configs", "phases.yaml"), encoding="utf-8") as f:
        steps = [s.get("cmd") for s in yaml.safe_load(f)["7b"]["steps"]]
    assert steps == ["{python} instantiate_circuits.py", "{python} baseline_review.py"]


def test_phase_growth_writes_the_catalog_alone_for_the_review(tmp_path):
    """With growth off and the review on, phase growth writes network_catalog.json and
    nothing else; with both off it writes nothing (tests/test_growth.py)."""
    staged = tmp_path / "staged" / "sub_x"
    write(staged / FEEDER, {k: v for k, v in feeder_files(loads=LOADS_ORIGINAL).items() if "_original" not in k})
    write(staged, {"Transformers.dss": "New Transformer.sub_t1 phases=3 windings=2 wdg=1 conn=delta Kv=69.0 "
                                       "kva=20000.0 bus=hv wdg=2 conn=wye Kv=12.47 kva=20000.0 bus=mv\n",
                   "Regulators.dss": "New RegControl.sub_r1 transformer=sub_t1 winding=2 ptratio=60.0 band=2.0 "
                                     "vreg=123.6\n"})
    ws = tmp_path / "ws"
    os.makedirs(ws)
    registry = tmp_path / "feeder_registry.json"
    registry.write_text(json.dumps({"feeders": [{"circuit_id": 1, "circuit": "circuit_1", "substation": "sub_x",
                                                 "feeder_name": FEEDER, "original_path": FEEDER + "/",
                                                 "flat_dir": "f1/"}],
                                    "circuit_name_map": {FEEDER: "circuit_1"}}), encoding="utf-8")
    settings = tmp_path / "settings"
    write(settings, {"growth.yaml": "baseline_review:\n  mode: as_needed\n"})
    env = dict(os.environ, PIPELINE_WORK_ROOT=str(ws), PIPELINE_SMART_DS_ROOT=staged.as_posix(),
               PIPELINE_FEEDER_REGISTRY_PATH=registry.as_posix(), PIPELINE_MAX_FEEDERS="null", PIPELINE_STATE="NC",
               PYTHONIOENCODING="utf-8")
    env[SETTINGS_ENV] = settings.as_posix()
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "growth_plan.py"), "--topology-id", "any"],
                       cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.splitlines()[0] == ("[growth] growth_years is 0: growth is off; baseline_review.mode is "
                                        "as_needed, so phase growth writes the catalog and nothing else.")
    assert [x.name for x in ws.iterdir()] == ["growth"]
    assert [x.name for x in (ws / "growth").iterdir()] == ["network_catalog.json"]
    catalog = json.loads((ws / "growth" / "network_catalog.json").read_text(encoding="utf-8"))
    assert catalog["substation"]["regcontrol"] == {"vreg": 123.6, "band": 2.0, "ptratio": 60.0}
    assert [e["linecode"] for e in catalog["feeders"][FEEDER]["lines"]["3|mv|OH"]] == ["3P_OH_A"]


def test_the_review_makes_phase_pre_need_the_regcontrol():
    assert sr.regcontrol_need(growth()) is None
    assert sr.regcontrol_need(growth("baseline_review: {mode: as_needed}")) == "network_growth.steps holds regulator"
    assert sr.regcontrol_need(growth("baseline_review: {mode: as_needed}\n"
                                     "network_growth: {steps: [reconductor]}")) is None


def test_phase8_reads_the_heads_for_the_review():
    with open(os.path.join(REPO_ROOT, "8_results_analysis", "aggregate_m1_m2_with_circuits.py"),
              encoding="utf-8") as f:
        text = f.read()
    block = text[text.index('        heads = [(1, "")]'):text.index("        if NETWORK_GROWTH:\n            # Network")]
    assert "if REVIEW:" in block and "heads = planning_limits.head_lines(" in block
    assert "if growth_on(GROWTH) or REVIEW:" in text and "REVIEW = review_on(GROWTH)" in text


# ---------------------------------------------------------------- the no-adoption circuit
def test_loads_of_the_data_year():
    assert br.normalised_loads(LOADS_ORIGINAL.splitlines(keepends=True)) == LOADS.splitlines(keepends=True)


def test_data_year_feeder_takes_growth_out(tmp_path):
    grown_lines = LINES + "\nNew Line.m9x_gb1 Units=m Length=50.0 bus1=b2.1.2.3 bus2=g1.1.2.3 phases=3 Linecode=3P_OH_A\n"
    grown_loads = LOADS.replace("kW=0.75", "kW=0.9") + \
        "\nNew Load.load_a_gh1_1 conn=wye bus1=c9.1 kV=0.12 model=1 kW=0.7 kvar=0.4 phases=1 daily=res_kw_1_pu\n"
    source = tmp_path / "staged"
    write(source, {k: v for k, v in feeder_files(loads=LOADS_ORIGINAL).items() if "_original" not in k})
    before = {n: (source / n).read_bytes() for n in os.listdir(source)}
    dst = tmp_path / "copy"
    write(dst, feeder_files(lines=grown_lines, loads=grown_loads))
    br.data_year_feeder(str(dst), str(source), FEEDER, True)
    assert (dst / "Lines.dss").read_text(encoding="utf-8") == LINES              # no new line
    assert (dst / "Loads.dss").read_text(encoding="utf-8") == LOADS              # no factor, no new customer
    assert (dst / "LoadShapes.dss").read_text(encoding="utf-8") == LOADSHAPES    # the profiles of the circuit folder
    assert {n: (source / n).read_bytes() for n in os.listdir(source)} == before  # the staged files are not written


def test_assignments_of_the_no_adoption_circuit():
    out = br.review_assignments(ASSIGN, {"band": [0.9167, 1.0583], "max_rounds": 5})
    assert out["baseline_review"] == {"band": [0.9167, 1.0583], "max_rounds": 5} and "growth" not in out
    assert out["ev_loads_uncontrolled"] == out["ev_loads_controlled"] == out["ev_loads"] == []
    assert out["storage_targets"] == out["pv_targets"] == []
    assert out["pv"]["residential"] == {"perc": 0.05, "hosts": []} and out["storage"]["residential"] == {"hosts": []}
    assert out["ev"]["lvl2_perc"] == 0.8 and out["season"] == "winter" and out["storage"]["storage_hosts"] == "x"
    assert ASSIGN["pv"]["residential"]["hosts"] == ["load_a"]                    # the source is not changed


# ---------------------------------------------------------------- the tables
def limit_rows(low_over, low_worst, line_over, tr_over):
    return {"voltage_low": {"setting": "0.9167 pu", "elements_checked": "40", "elements_over": str(low_over),
                            "worst_element": "load_w_1", "worst_value": str(low_worst)},
            "line": {"setting": "100 percent of normamps", "elements_checked": "30", "elements_over": str(line_over),
                     "worst_element": "m2x", "worst_value": "130.5"},
            "head": {"setting": "h", "elements_checked": "1", "elements_over": "0", "worst_element": "m1x",
                     "worst_value": "80.0"},
            "head_phase": {"setting": "p", "elements_checked": "1", "elements_over": "0", "worst_element": "m1x",
                           "worst_value": "85.0"},
            "transformer": {"setting": "100 percent of kVA", "elements_checked": "9", "elements_over": str(tr_over),
                            "worst_element": "t1x", "worst_value": "99.0"}}


def test_reasons():
    built = [{"round": "0", "step": "", "converged": "1", "note": ""},
             {"round": "1", "step": "reconductor", "converged": "1", "note": "no regulator: n"}]
    assert br.reason(built, 5) == "no step applied: no regulator: n"
    assert br.reason(built[:1], 5) == "no step applied"
    assert br.reason(built, 1) == "rounds ended: max_rounds is 1"
    assert br.reason(built[:1], 0) == "rounds ended: max_rounds is 0"
    undone = built + [{"round": "2", "step": "regulator", "converged": "0", "note": "x"}]
    assert br.reason(undone, 5) == ("solve check failed: the solve after regulator in round 2 failed and the step "
                                    "was undone")


def test_limits_table_on_made_up_values():
    before, after = limit_rows(7, 0.81, 3, 2), limit_rows(2, 0.9, 0, 0)
    rows = br.limits_table(before, after, 0.9167, 0.95, {f"c{i}": 0.9 for i in range(12)},
                           {"c1": 0.9, "c2": 0.91, "c3": 0.93, "c4": 0.94}, "no step applied", range_b_low=0.9167,
                           under_b_before={f"c{i}": 0.9 for i in range(7)}, under_b_after={"c1": 0.9, "c2": 0.91})
    by = {r["limit"]: r for r in rows}
    assert [r["limit"] for r in rows] == ["customers_below_band", "customers_below_range_a", "customers_below_range_b",
                                          "line", "head", "head_phase", "transformer"]
    assert (by["customers_below_band"]["before"], by["customers_below_band"]["after"]) == (7, 2)
    assert by["customers_below_band"]["reason"] == "no step applied" and by["customers_below_band"]["checked"] == "40"
    assert (by["customers_below_range_a"]["before"], by["customers_below_range_a"]["after"]) == (12, 4)
    assert by["customers_below_range_a"]["worst_element"] == "c1" and by["customers_below_range_a"]["worst_value"] == 0.9
    assert by["customers_below_range_a"]["reason"] == ("2 within the review's band: counted, not repaired; 2 below it: "
                                                       "no step applied")
    assert (by["line"]["before"], by["line"]["after"], by["line"]["reason"]) == (3, 0, "")
    assert (by["transformer"]["before"], by["transformer"]["after"]) == (2, 0)
    # every customer within the review's band: counted, not repaired, and no reason on the band row
    rows = br.limits_table(before, limit_rows(0, 0.93, 1, 0), 0.9167, 0.95, {"c1": 0.9}, {"c3": 0.93}, "rounds ended")
    by = {r["limit"]: r for r in rows}
    assert by["customers_below_band"]["reason"] == "" and by["line"]["reason"] == "rounds ended"
    assert by["customers_below_range_a"]["reason"] == "1 within the review's band: counted, not repaired"


def test_limits_table_counts_range_b_under_a_range_a_band():
    before, after = limit_rows(12, 0.81, 0, 0), limit_rows(3, 0.9, 0, 0)
    why = {row: f"why {row}" for row in br.LIMIT_KEYS}
    under_after = {"c1": 0.91, "c2": 0.9, "c3": 0.93}
    rows = br.limits_table(before, after, 0.95, 0.95, {f"c{i}": 0.9 for i in range(12)}, under_after, why, None, 0.9167,
                           {f"c{i}": 0.9 for i in range(7)}, {"c1": 0.91, "c2": 0.9})
    by = {r["limit"]: r for r in rows}
    assert [r["limit"] for r in rows][:3] == ["customers_below_band", "customers_below_range_a",
                                              "customers_below_range_b"]
    assert (by["customers_below_band"]["before"], by["customers_below_band"]["after"]) == (12, 3)
    assert by["customers_below_range_b"] == {
        "limit": "customers_below_range_b", "setting": "0.9167 pu", "checked": "40", "before": 7, "after": 2,
        "worst_element": "c2", "worst_value": 0.9, "reason": "why customers_below_band"}
    # none below Range B after the review: no element, the lowest voltage of the feeder and no reason
    rows = br.limits_table(before, limit_rows(1, 0.93, 0, 0), 0.95, 0.95, {"c1": 0.9}, {"c3": 0.93}, why, None, 0.9167,
                           {"c1": 0.9}, {})
    row = {r["limit"]: r for r in rows}["customers_below_range_b"]
    assert (row["before"], row["after"], row["worst_element"]) == (1, 0, "")
    assert (row["worst_value"], row["reason"]) == ("0.93", "")


def test_customers_still_below_the_band():
    net = ng.read_network("\n".join([MASTER, LINECODES, LINES, TRANSFORMERS, LOADS]))
    rows = br.unmet_rows(net, {"load_a_1": 0.88, "load_a_2": 0.9}, 0.9167, "no step applied")
    assert rows == [{"customer": "load_a", "lowest_voltage_pu": 0.88, "highest_voltage_pu": "",
                     "service_transformer": "t1x", "nearest_line": "s1x", "reason": "no step applied"}]
    assert br.unmet_rows(net, {"load_a_1": 0.93}, 0.9167, "x") == []


# ---------------------------------------------------------------- the review of one feeder
def stub_deploy(scenario, band=(0.9167, 1.0583)):
    """A stub in the place of the deploy and its engine: it writes what the deploy leaves
    in ModifiedCircuitData/ for one of three courses of the rounds."""
    def run(folder, log):
        with open(os.path.join(folder, "scenario_assignments.json"), encoding="utf-8") as f:
            assign = json.load(f)
        assert assign["baseline_review"] == {"band": list(band), "max_rounds": 50}
        assert assign["ev_loads"] == [] and "growth" not in assign and os.path.isfile(os.path.join(folder, br.RUNNER))
        assert os.path.isfile(os.path.join(folder, "..", "profiles_use_bench", FOLDER, "res_kw_1_pu.csv"))
        mcd = os.path.join(folder, "ModifiedCircuitData")
        texts = {n: t for n, t in br.feeder_texts(os.path.join(folder, FEEDER)).items()}
        rounds = [dict(zip(ROUND_HEAD, ["0", "", 0, 1, 1, 1, 0, ""]))]
        first, last, items, low_first, low_last = limit_rows(1, 0.9, 1, 0), limit_rows(1, 0.9, 1, 0), [], 0.9, 0.9
        if scenario == "built":
            write(os.path.join(mcd, "round_0"), texts)
            changed, _ = ng.apply_items(texts, [dict(ITEM)], CATALOG["feeders"][FEEDER], CATALOG["substation"], None)
            texts.update(changed)
            items, last, low_last = [dict(ITEM, round=1)], limit_rows(0, 0.93, 0, 0), 0.93
            rounds.append(dict(zip(ROUND_HEAD, ["1", "reconductor", 1, 1, 0, 0, 0, ""])))
        elif scenario == "undone":
            rounds.append(dict(zip(ROUND_HEAD, ["1", "reconductor", 1, 0, "", "", "", "no convergence after "
                                                "reconductor: the step is undone"])))
        else:
            rounds[0]["note"] = "no regulator: the substation folder holds no RegControl"
        write(mcd, texts)
        for where, rows, low in ((os.path.join(mcd, "round_0"), first, low_first), (mcd, last, low_last)):
            if where.endswith("round_0") and scenario != "built":
                continue
            with open(os.path.join(where, "planning_limits.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=LIMIT_HEAD, extrasaction="ignore")
                w.writeheader()
                w.writerows(dict(r, limit=k) for k, r in rows.items())
            write(where, {"load_voltage_loads.csv": f"load,bus,v_pu_min,v_pu_max,ev_leg\n"
                                                    f"load_a_1,c1,{low},1.02,False\nload_a_2,c1,0.97,1.03,False\n"})
        with open(os.path.join(mcd, "network_growth_rounds.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=ROUND_HEAD)
            w.writeheader()
            w.writerows(rounds)
        write(mcd, {"network_growth.csv": "round,step,element\n" + ("1,reconductor,m2x\n" if items else ""),
                    "baseline_review_express.json": json.dumps({"linecode": "3P_OH_A", "normamps": 100.0})})
        ng.write_built(os.path.join(mcd, ng.BUILT_FILE), items)
        log.write("stub\n")
        return 0
    return run


def review(tmp_path, monkeypatch, scenario, text="baseline_review: {mode: as_needed}"):
    ws, root = workspace(tmp_path)
    monkeypatch.setenv("PIPELINE_WORK_ROOT", str(ws))
    monkeypatch.setattr(br, "run_deploy", stub_deploy(scenario))
    g = growth(text)
    os.makedirs(ws / br.FOLDER)
    with open(ws / br.FOLDER / "run_log.txt", "w", encoding="utf-8") as log:
        lines = br.review_feeder(FEEDER, str(tmp_path / "staged"), {"smartds_repairs": True}, g, br.settings(g),
                                 "base", CATALOG, log)
    return ws, root, lines


def test_review_builds_an_item_and_every_circuit_folder_starts_from_it(tmp_path, monkeypatch):
    ws, root, lines = review(tmp_path, monkeypatch, "built")
    out = ws / br.FOLDER / FOLDER
    assert yaml.safe_load((out / br.BUILT_FILE).read_text(encoding="utf-8")) == [dict(ITEM, mix="all")]
    assert (out / br.ITEMS_FILE).read_text(encoding="utf-8") == "round,step,element\n1,reconductor,m2x\n"
    assert (out / br.ROUNDS_FILE).read_text(encoding="utf-8").splitlines()[2].startswith("1,reconductor,1,1,0,0,0")
    limits = {r["limit"]: r for r in csv.DictReader(open(out / br.LIMITS_FILE, encoding="utf-8"))}
    assert (limits["customers_below_band"]["before"], limits["customers_below_band"]["after"]) == ("1", "0")
    assert (limits["line"]["before"], limits["line"]["after"], limits["line"]["reason"]) == ("1", "0", "")
    assert (limits["customers_below_range_a"]["before"], limits["customers_below_range_a"]["after"]) == ("1", "1")
    assert limits["customers_below_range_a"]["reason"] == "1 within the review's band: counted, not repaired"
    assert (out / br.UNMET_FILE).read_text(encoding="utf-8") == ",".join(br.UNMET_COLUMNS) + "\n"
    # the items are in the feeder files of every circuit folder, and no folder has been solved
    for mix in ("base", "mixed"):
        folder = root / f"sub_x_circuit_1_{mix}"
        assert "New Line.m2x" in (folder / FEEDER / "Lines.dss").read_text(encoding="utf-8")
        assert "Linecode=3P_OH_B" in (folder / FEEDER / "Lines.dss").read_text(encoding="utf-8").splitlines()[1]
        assert (folder / FEEDER / "Loads.dss").read_text(encoding="utf-8") == LOADS
        assert not (folder / "ModifiedCircuitData").exists()
        rows = list(csv.DictReader(open(folder / br.ITEMS_FILE, encoding="utf-8")))
        assert [(r["step"], r["element"], r["was"], r["now"]) for r in rows] == [("reconductor", "m2x", "3P_OH_A",
                                                                                  "3P_OH_B")]
    assert lines == [f"[review] {FEEDER}: 1 items built in 1 rounds, applied to 2 circuit folders; customers below "
                     f"0.9167 pu 1 -> 0; customers below 0.95 pu 1 -> 1; lines over 1 -> 0; heads over 0 -> 0; heads "
                     f"over by phase 0 -> 0; transformers over 0 -> 0; tables in {out.as_posix()}"]
    # a second review of the same circuit folders stops
    assert stops(br.apply_to_folder, str(root / FOLDER), FEEDER, [dict(ITEM)], CATALOG["feeders"][FEEDER],
                 CATALOG["substation"], None) == 1


@pytest.mark.parametrize("name, band, levels", [("range_b", (0.9167, 1.0583), ["0.9167", "0.95"]),
                                                ("range_a", (0.95, 1.05), ["0.95", "0.9167"])])
def test_the_review_line_names_each_level_once(tmp_path, monkeypatch, name, band, levels):
    ws, root = workspace(tmp_path)
    monkeypatch.setenv("PIPELINE_WORK_ROOT", str(ws))
    monkeypatch.setattr(br, "run_deploy", stub_deploy("built", band))
    g = growth(f"baseline_review: {{mode: as_needed, voltage_band: {name}}}")
    os.makedirs(ws / br.FOLDER)
    with open(ws / br.FOLDER / "run_log.txt", "w", encoding="utf-8") as log:
        line = br.review_feeder(FEEDER, str(tmp_path / "staged"), {"smartds_repairs": True}, g, br.settings(g), "base",
                                CATALOG, log)[0]
    parts = [p for p in line.split("; ") if p.startswith("customers below ")]
    assert [p.split()[2] for p in parts] == levels                                 # the band's level first, each once
    assert "customers below 0.9167 pu 1 -> 0" in parts
    rows = {r["limit"]: r for r in csv.DictReader(open(ws / br.FOLDER / FOLDER / br.LIMITS_FILE, encoding="utf-8"))}
    row = rows["customers_below_range_b"]
    assert (row["setting"], row["before"], row["after"], row["reason"]) == ("0.9167 pu", "1", "0", "")


def test_review_where_no_step_applies_goes_on_with_a_warning(tmp_path, monkeypatch):
    ws, root, lines = review(tmp_path, monkeypatch, "none")
    out = ws / br.FOLDER / FOLDER
    why = "no step applied: no regulator: the substation folder holds no RegControl"
    assert (out / br.BUILT_FILE).read_text(encoding="utf-8") == "[]\n"
    unmet = list(csv.DictReader(open(out / br.UNMET_FILE, encoding="utf-8")))
    assert unmet == [{"customer": "load_a", "lowest_voltage_pu": "0.9", "highest_voltage_pu": "1.03",
                      "service_transformer": "t1x", "nearest_line": "s1x", "reason": why}]
    limits = {r["limit"]: r for r in csv.DictReader(open(out / br.LIMITS_FILE, encoding="utf-8"))}
    assert (limits["customers_below_band"]["after"], limits["customers_below_band"]["reason"]) == ("1", why)
    assert limits["line"]["reason"] == why
    assert lines[1] == (f"[WARN] baseline review: {FEEDER}: 1 customers still below 0.9167 pu, lowest 0.9 pu at load_a "
                        f"({why}); they are listed in {br.UNMET_FILE} and the run goes on.")
    assert lines[2].startswith(f"[WARN] baseline review: {FEEDER}: limit line still over after the review: 1 of 30")
    for mix in ("base", "mixed"):                                                # nothing built: the files stand
        assert (root / f"sub_x_circuit_1_{mix}" / FEEDER / "Lines.dss").read_text(encoding="utf-8") == LINES


def test_review_with_a_failed_solve_undone(tmp_path, monkeypatch):
    ws, root, lines = review(tmp_path, monkeypatch, "undone")
    limits = {r["limit"]: r for r in csv.DictReader(open(ws / br.FOLDER / FOLDER / br.LIMITS_FILE, encoding="utf-8"))}
    assert limits["customers_below_band"]["reason"] == ("solve check failed: the solve after reconductor in round 1 "
                                                        "failed and the step was undone")
    assert lines[0].startswith(f"[review] {FEEDER}: 0 items built in 0 rounds")
    assert (root / FOLDER / FEEDER / "Lines.dss").read_text(encoding="utf-8") == LINES


def test_review_stops_on_a_failed_deploy_and_on_a_missing_folder(tmp_path, monkeypatch, capsys):
    ws, root = workspace(tmp_path)
    monkeypatch.setenv("PIPELINE_WORK_ROOT", str(ws))
    monkeypatch.setattr(br, "run_deploy", lambda folder, log: 1)
    g = growth("baseline_review: {mode: as_needed}")
    args = (FEEDER, "", {"smartds_repairs": True}, g, br.settings(g))
    assert stops(br.review_feeder, *args, "base", CATALOG, None) == 1
    assert "the deploy of the no-adoption circuit" in capsys.readouterr().out
    assert stops(br.review_feeder, *args, "other", CATALOG, None) == 1
    assert "has no circuit folder of the mix other" in capsys.readouterr().out


def test_the_review_rounds_of_the_deploy():
    """The deploy runs the rounds of the review with the review's band and rounds, no
    planned round and the steps of network growth as they are; a customer between the two
    bands calls a regulator only under the narrower band."""
    with open(DEPLOY, encoding="utf-8") as f:
        deploy = f.read()
    rounds = deploy[deploy.index("def network_growth_rounds(tables):"):deploy.index("# ---------------- Compile & Solve")]
    for needed in ('ng = dict(ng, mode="as_needed", max_rounds=int(REVIEW["max_rounds"]))',
                   'low = float(REVIEW["band"][0])', "if REVIEW is None else []",
                   'write_text(os.path.join(OUT_DIR, "baseline_review_express.json"), json.dumps(express))'):
        assert needed in rounds, needed
    assert "if GROWTH is not None or REVIEW is not None:\n            # Load growth: the loading tables" in deploy
    assert ng.customers_under({"load_a_1": 0.93, "load_a_2": 0.97}, 0.9167) == {}
    assert ng.customers_under({"load_a_1": 0.93, "load_a_2": 0.97}, 0.95) == {"load_a": 0.93}


# ---------------------------------------------------------------- a reason per limit and per customer
def test_reasons_per_limit_and_per_customer():
    rounds = [{"round": "0", "step": "", "converged": "1", "note": "no regulator: n"}]
    # without the file of the deploy every row takes the reason of the rounds table
    limits, customers = br.reasons(None, rounds, 5)
    assert set(limits) == set(br.LIMIT_KEYS) and set(limits.values()) == {"no step applied: no regulator: n"}
    assert customers == {}
    why = {"end": "none", "step": None,
           "limits": {"voltage_low": "no step applies: a", "voltage_high": "no step applies: b", "line": ""},
           "points": {"load_a": "no step applies: c", "reg_x": "no step applies: d"}}
    limits, customers = br.reasons(why, rounds, 5)
    assert limits["customers_below_band"] == "no step applies: a" and limits["customers_above_band"] == "no step applies: b"
    assert limits["line"] == "no step applied: no regulator: n" == limits["regulator_tap"]   # empty or absent
    assert customers == {"load_a": "no step applies: c", "reg_x": "no step applies: d"}

    net = ng.read_network("\n".join([MASTER, LINECODES, LINES, TRANSFORMERS, LOADS]))
    low = {"load_a_1": 0.88, "load_a_2": 0.9}
    high = {"load_a_1": 1.0, "load_a_2": 1.07}
    # a customer below the band and above it at other steps is one row; its reason is its own
    rows = br.unmet_rows(net, low, 0.9167, customers, high, 1.0583, limits)
    assert rows == [{"customer": "load_a", "lowest_voltage_pu": 0.88, "highest_voltage_pu": 1.07,
                     "service_transformer": "t1x", "nearest_line": "s1x", "reason": "no step applies: c"}]
    # a customer that is only above the band comes after, and one the file does not hold takes the reason of
    # its row of the limits table
    rows = br.unmet_rows(net, {"load_a_1": 0.93, "load_a_2": 0.95}, 0.9167, {}, high, 1.0583, limits)
    assert rows == [{"customer": "load_a", "lowest_voltage_pu": 0.93, "highest_voltage_pu": 1.07,
                     "service_transformer": "t1x", "nearest_line": "s1x", "reason": "no step applies: b"}]
    assert br.unmet_rows(net, low, 0.9167, {}, high, 1.0583, limits)[0]["reason"] == "no step applies: a"
    assert br.unmet_rows(net, {"load_a_1": 0.93}, 0.9167, {}, {"load_a_1": 1.04}, 1.0583, limits) == []


def test_limits_table_with_the_high_side_and_the_taps():
    before, after = limit_rows(7, 0.81, 3, 2), limit_rows(2, 0.9, 0, 0)
    for rows, over, tap in ((before, "0", "1"), (after, "3", "2")):
        rows["voltage_high"] = {"setting": "1.0583 pu", "elements_checked": "40", "elements_over": over,
                                "worst_element": "load_h_1", "worst_value": "1.07"}
        rows["regulator_tap"] = {"setting": "a step at a tap limit", "elements_checked": "4", "elements_over": tap,
                                 "worst_element": "reg_x", "worst_value": "5"}
    why = {row: f"why {row}" for row in br.LIMIT_KEYS}
    rows = br.limits_table(before, after, 0.9167, 0.95, {"c1": 0.9}, {"c1": 0.9, "c3": 0.93}, why, 1.0583)
    assert [r["limit"] for r in rows] == ["customers_below_band", "customers_below_range_a", "customers_above_band",
                                          "line", "head", "head_phase", "transformer", "regulator_tap"]
    by = {r["limit"]: r for r in rows}
    assert by["customers_below_band"]["reason"] == "why customers_below_band"
    assert by["customers_below_range_a"]["reason"] == ("1 within the review's band: counted, not repaired; 1 below "
                                                       "it: why customers_below_band")
    assert (by["customers_above_band"]["setting"], by["customers_above_band"]["before"],
            by["customers_above_band"]["after"], by["customers_above_band"]["reason"]) == \
        ("1.0583 pu", 0, 3, "why customers_above_band")
    assert (by["regulator_tap"]["before"], by["regulator_tap"]["after"], by["regulator_tap"]["worst_element"],
            by["regulator_tap"]["reason"]) == (1, 2, "reg_x", "why regulator_tap")
    assert by["line"]["reason"] == "" and by["transformer"]["reason"] == ""
    # a first solve of an earlier version holds no row of the taps: the count before stays empty
    del before["regulator_tap"]
    by = {r["limit"]: r for r in br.limits_table(before, after, 0.9167, 0.95, {}, {}, why, 1.0583)}
    assert by["regulator_tap"]["before"] == "" and by["regulator_tap"]["after"] == 2


def test_review_takes_its_reasons_from_the_deploy(tmp_path, monkeypatch):
    stub = stub_deploy("none")

    def run(folder, log):
        code = stub(folder, log)
        mcd = os.path.join(folder, "ModifiedCircuitData")
        write(mcd, {br.WHY_FILE: json.dumps({
            "end": "none", "step": None,
            "limits": {"voltage_low": "no step applies: the regulator step says x", "line": "no step applies: y"},
            "points": {"load_a": "no step applies: its own reason"}})})
        return code
    ws, root = workspace(tmp_path)
    monkeypatch.setenv("PIPELINE_WORK_ROOT", str(ws))
    monkeypatch.setattr(br, "run_deploy", run)
    g = growth("baseline_review: {mode: as_needed}")
    os.makedirs(ws / br.FOLDER)
    with open(ws / br.FOLDER / "run_log.txt", "w", encoding="utf-8") as log:
        lines = br.review_feeder(FEEDER, str(tmp_path / "staged"), {"smartds_repairs": True}, g, br.settings(g),
                                 "base", CATALOG, log)
    out = ws / br.FOLDER / FOLDER
    unmet = list(csv.DictReader(open(out / br.UNMET_FILE, encoding="utf-8")))
    assert [(r["customer"], r["reason"]) for r in unmet] == [("load_a", "no step applies: its own reason")]
    limits = {r["limit"]: r for r in csv.DictReader(open(out / br.LIMITS_FILE, encoding="utf-8"))}
    assert limits["customers_below_band"]["reason"] == "no step applies: the regulator step says x"
    assert limits["line"]["reason"] == "no step applies: y"
    assert lines[1] == (f"[WARN] baseline review: {FEEDER}: 1 customers still below 0.9167 pu, lowest 0.9 pu at load_a "
                        f"(no step applies: its own reason); they are listed in {br.UNMET_FILE} and the run goes on.")
    assert lines[2].endswith("(no step applies: y).")


def test_the_deploy_tells_how_the_rounds_ended():
    with open(os.path.join(REPO_ROOT, "7_circuit_instantiation", br.RUNNER), encoding="utf-8") as f:
        deploy = f.read()
    # the tap Monitors, the regulator table and the voltages reach network growth
    assert "tap_text, TAP_MONITORS = planning_limits.tap_monitor_lines(LOADING_NET, REGCONTROLS)" in deploy
    assert 'os.path.join(OUT_DIR, "loading_regulators.csv")' in deploy
    assert 'tables["regulators"], tables["load_max"], tables["band"][1])' in deploy
    assert "network_growth.apply_items(texts, items, catalog, substation, express, ng)" in deploy
    assert '"regulator_tap")' in deploy[deploy.index("ROUND_LIMITS = "):deploy.index("ROUND_COLUMNS = ")]
    # no step applies: the notes go to the rounds table; max_rounds used: one more test of the steps
    end = deploy[deploy.index("    used, end = 0, None"):deploy.index("    shutil.rmtree(last_dir, ignore_errors=True)\n\n")]
    assert '["no step applies"] + notes' in end and "step, items, notes = find_step(fatal=False)" in end
    assert 'network_growth.end_reason("rounds", ng, step, len(items))' in end
    assert '"baseline_review_why.json"' in end and "network_growth.point_reasons(" in end
    assert 'end = ("solve", step, len(items))' in end
