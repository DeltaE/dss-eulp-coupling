# -*- coding: utf-8 -*-
"""
Tests of the substation check of phase pre (smartds_repairs.py --substation) on small
made-up substation folders written by the test: a folder with transformers and a
RegControl, a folder without a RegControl under a setting that needs it and under one
that does not, and an empty folder. No OpenDSS and no SMART-DS data.

Run under pytest: pytest tests/test_substation_check.py
"""
import os
import subprocess
import sys

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
import smartds_repairs as sr  # noqa: E402
from pipeline_utils import SETTINGS_ENV, growth_settings, load_growth  # noqa: E402

TRANSFORMERS = ("New Transformer.sub_t1 phases=3 windings=2 wdg=1 conn=delta Kv=69.0 kva=20000.0 bus=hv "
                "wdg=2 conn=wye Kv=12.47 kva=20000.0 bus=mv XHL=7.0\n\n"
                "New Transformer.sub_t2 phases=3 windings=2 wdg=1 conn=delta Kv=69.0 kva=16000.0 bus=hv "
                "wdg=2 conn=wye Kv=12.47 kva=16000.0 bus=mv2 XHL=7.0\n")
REGULATORS = "New RegControl.sub_r1 transformer=sub_t1 winding=2 ptratio=60.0 band=2.0 vreg = 123.6\n"
NO_PTRATIO = "New RegControl.sub_r1 transformer=sub_t1 winding=2 band=2.0 vreg = 123.6\n"
GROWTH_ON = "growth_years: 5\n"
NO_REGULATOR_STEP = ("growth_years: 5\nnetwork_growth:\n  steps: [new_feeder, reconductor]\n"
                     "  new_feeder_regulator: none\n")
FEEDER_COPY = "growth_years: 5\nnetwork_growth:\n  steps: [new_feeder, reconductor]\n"
GROWTH_MODE_OFF = 'growth_years: 5\nnetwork_growth:\n  mode: "off"\n'


def run(tmp_path, files, growth=None):
    """(exit code, printed lines, substation folder) of the check on a folder with files."""
    folder = tmp_path / "staged" / "sub_x"
    os.makedirs(folder / "sub_x--f1")
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    env = dict(os.environ, PIPELINE_SMART_DS_ROOT=folder.as_posix(), PIPELINE_MAX_FEEDERS="null",
               PYTHONIOENCODING="utf-8")
    env.pop(SETTINGS_ENV, None)
    if growth:
        settings = tmp_path / "settings"
        os.makedirs(settings)
        (settings / "growth.yaml").write_text(growth, encoding="utf-8")
        env[SETTINGS_ENV] = settings.as_posix()
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "smartds_repairs.py"), "--topology-id", "T",
                        "--substation"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout.splitlines(), folder.as_posix()


@pytest.mark.parametrize("growth", [None, GROWTH_ON])
def test_a_folder_with_transformers_and_a_regcontrol_prints_one_line(tmp_path, growth):
    code, out, folder = run(tmp_path, {"Transformers.dss": TRANSFORMERS, "Regulators.dss": REGULATORS}, growth)
    assert code == 0
    assert out == [f"[substation] {folder}: Transformers with a kVA: 2 (20000, 16000 kVA); RegControl vreg 123.6, "
                   f"band 2, ptratio 60."]


@pytest.mark.parametrize("growth, setting", [
    (GROWTH_ON, "network_growth.steps holds regulator"),
    (FEEDER_COPY, "network_growth.steps holds new_feeder under new_feeder_regulator: copy")])
def test_no_regcontrol_stops_under_a_setting_that_needs_it(tmp_path, growth, setting):
    code, out, folder = run(tmp_path, {"Transformers.dss": TRANSFORMERS}, growth)
    assert code == 1
    fails = [ln for ln in out if ln.startswith("[FAIL]")]
    assert len(fails) == 1 and len(out) == 1
    assert folder in fails[0] and "no RegControl with vreg, band and ptratio" in fails[0] and setting in fails[0]


@pytest.mark.parametrize("growth", [None, NO_REGULATOR_STEP, GROWTH_MODE_OFF])
def test_no_regcontrol_warns_under_a_setting_that_does_not_need_it(tmp_path, growth):
    code, out, folder = run(tmp_path, {"Transformers.dss": TRANSFORMERS}, growth)
    assert code == 0
    assert len(out) == 1 and out[0].startswith(f"[WARN] substation folder {folder} holds no RegControl with vreg, "
                                               f"band and ptratio")
    assert "; Transformers with a kVA: 2 (20000, 16000 kVA). " in out[0]


def test_a_regcontrol_without_ptratio_is_no_regcontrol(tmp_path):
    code, out, _ = run(tmp_path, {"Transformers.dss": TRANSFORMERS, "Regulators.dss": NO_PTRATIO}, GROWTH_ON)
    assert code == 1 and "no RegControl with vreg, band and ptratio" in out[0]


@pytest.mark.parametrize("growth", [None, GROWTH_ON])
def test_an_empty_folder_stops_in_every_run(tmp_path, growth):
    code, out, folder = run(tmp_path, {}, growth)
    assert code == 1
    assert out[0].startswith(f"[FAIL] substation folder {folder} holds no Transformer with a kVA")
    # the RegControl line follows: a stop with growth and the regulator step, a warning without
    assert out[1].startswith("[FAIL]" if growth else "[WARN]") and "no RegControl" in out[1]
    assert len(out) == 2


def test_a_missing_folder_stops(tmp_path):
    env = dict(os.environ, PIPELINE_SMART_DS_ROOT=(tmp_path / "none").as_posix(), PIPELINE_MAX_FEEDERS="null",
               PYTHONIOENCODING="utf-8")
    env.pop(SETTINGS_ENV, None)
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "smartds_repairs.py"), "--topology-id", "T",
                        "--substation"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 1 and "holds no Transformer with a kVA" in p.stdout


def test_the_setting_that_needs_the_regcontrol():
    def g(text):
        raw = load_growth("")
        override = yaml.safe_load(text) or {}
        raw = dict(raw, **{k: v for k, v in override.items() if k != "network_growth"})
        raw["network_growth"] = dict(raw["network_growth"], **override.get("network_growth", {}))
        return growth_settings(raw)
    assert sr.regcontrol_need(g("")) is None                      # growth off
    assert sr.regcontrol_need(g(GROWTH_ON)) == "network_growth.steps holds regulator"
    assert sr.regcontrol_need(g(GROWTH_MODE_OFF)) is None
    assert sr.regcontrol_need(g(NO_REGULATOR_STEP)) is None
    assert sr.regcontrol_need(g(FEEDER_COPY)) == \
        "network_growth.steps holds new_feeder under new_feeder_regulator: copy"


def test_phase_pre_runs_the_check():
    with open(os.path.join(REPO_ROOT, "configs", "phases.yaml"), encoding="utf-8") as f:
        steps = yaml.safe_load(f)["pre"]["steps"]
    assert [s["cmd"] for s in steps if "--substation" in s.get("cmd", "")] == [
        "{python} smartds_repairs.py --topology-id {topology_id} --substation"]
