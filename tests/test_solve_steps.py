# -*- coding: utf-8 -*-
"""
test_solve_steps.py
-------------------
solve_steps.py (the stepped solve of the Phase 7 deploy and its check) on hand-made
data: the gap of a step and its share of the load, the three behaviours of the check,
the columns of the step table, the line of the iteration limit and its place before the
Solve line, the parts of a Master.dss, the setting reader, and a solve driven through a
stub engine: the cut copy that is compiled, one Solve per step, the lines after the
Solve line, an engine error on a step, and a round solve that fails on a step.

Run directly (no pytest needed): python tests/test_solve_steps.py
Or under pytest: pytest tests/test_solve_steps.py
"""
import csv
import math
import os
import re
import sys
import tempfile

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "7_circuit_instantiation", "deployer_modules"))
import solve_steps  # noqa: E402
from solve_steps import (STEP_COLUMNS, STEP_TABLE, STEPPED_MASTER, check, limit_line, master_parts,  # noqa: E402
                         report_lines, settings, solve_master, solve_values, step_row, with_lines_before_solve,
                         write_table)

DEPLOY = os.path.join(REPO_ROOT, "7_circuit_instantiation", "power_flow_sim_daily_EV_STO_DG_deploy.py")
MASTER = ["Clear\n", "New Circuit.c1 bus1=b1\n", "Redirect Lines.dss\n", "Set MaxControlIter=10000\n",
          "Solve mode=daily stepsize=15m number=4\n", "! a comment\n", "Export Monitors m1\n", "\n",
          "Export Monitors m2\n"]


def _stops(fn, *args):
    try:
        fn(*args)
    except SystemExit as e:
        return e.code == 1
    return False


def _rows(spec):
    """Step rows from (converged, load kW, gap kW): source = load + gap, no losses."""
    return [step_row(i, conv, 5, 1, load + gap, 0.0, load, 0.0) for i, (conv, load, gap) in enumerate(spec, start=1)]


# ---------------------------------------------------------------- the gap
def test_gap_is_source_minus_elements_minus_losses():
    r = step_row(7, True, 4, 1, source_kw=1000.0, losses_kw=30.0, load_kw=1100.0, other_kw=-135.0)
    assert math.isclose(r["gap_kw"], 1000.0 - (1100.0 - 135.0) - 30.0)   # 5 kW
    assert math.isclose(r["gap_share_pct"], 100.0 * 5.0 / 1100.0)
    assert r["converged"] == 1 and r["step"] == 7


def test_gap_sign_and_share_of_a_runaway_step():
    # a step whose losses run away: the gap is negative and its share is its absolute value
    r = step_row(2, False, 15, 1, source_kw=-3503.0, losses_kw=18797227010.0, load_kw=1532237445.0,
                 other_kw=-643806579.0)
    assert r["gap_kw"] < 0
    assert math.isclose(r["gap_share_pct"], 100.0 * abs(r["gap_kw"]) / 1532237445.0)
    assert r["gap_share_pct"] > 100.0


def test_no_load_gives_no_share():
    assert step_row(1, True, 3, 1, 10.0, 1.0, 0.0, 9.0)["gap_share_pct"] is None


def test_value_not_finite_or_missing_is_not_converged():
    for bad in (float("nan"), float("inf"), None):
        r = step_row(1, True, 3, 1, bad, 1.0, 100.0, 0.0)
        assert r["converged"] == 0 and r["gap_kw"] is None and r["gap_share_pct"] is None


# ---------------------------------------------------------------- the check
SPEC = [(True, 1000.0, 0.001),    # 1 converged
        (False, 1000.0, 0.5),     # 2 flagged, gap 0.05 percent of the load
        (False, 1000.0, 20.0),    # 3 flagged, gap 2 percent of the load
        (True, 1000.0, 0.002)]    # 4 converged


def test_check_flagged_fails_every_flagged_step():
    rows = _rows(SPEC)
    out = check(rows, "flagged", 0.1)
    assert out == {"passed": False, "failed": [2, 3], "flagged": [2, 3]}
    assert [r["fails_check"] for r in rows] == [0, 1, 1, 0]


def test_check_gap_fails_a_flagged_step_above_the_share_only():
    rows = _rows(SPEC)
    out = check(rows, "gap", 0.1)
    assert out == {"passed": False, "failed": [3], "flagged": [2, 3]}
    assert [r["fails_check"] for r in rows] == [0, 0, 1, 0]
    # within the share: counted, the solve passes
    rows = _rows(SPEC[:2] + SPEC[3:])
    assert check(rows, "gap", 0.1) == {"passed": True, "failed": [], "flagged": [2]}
    # a converged step is never failed by its gap
    rows = _rows([(True, 1000.0, 50.0)])
    assert check(rows, "gap", 0.1)["passed"] is True
    # a flagged step with no share (no load, or a value not finite) fails
    rows = [step_row(1, False, 15, 1, 5.0, 0.0, 0.0, 0.0), step_row(2, True, 15, 1, float("nan"), 0.0, 9.0, 0.0)]
    assert check(rows, "gap", 0.1)["failed"] == [1, 2]


def test_check_off_passes_or_fails_by_the_last_step():
    rows = _rows(SPEC)
    out = check(rows, "off", 0.1)
    assert out == {"passed": True, "failed": [], "flagged": [2, 3]}
    assert [r["fails_check"] for r in rows] == [0, 0, 0, 0]
    assert check(_rows(SPEC[:3]), "off", 0.1)["passed"] is False   # the last step is flagged
    assert check([], "off", 0.1)["passed"] is False and check([], "gap", 0.1)["passed"] is False


def test_report_lines():
    rows = _rows(SPEC)
    lines = report_lines("the first solve", check(rows, "gap", 0.1), "gap", 0.1, "t.csv", len(rows))
    assert len(lines) == 2
    assert lines[0].startswith("Solve check -> the first solve: 1 of 4 steps not converged and not failed")
    assert "first step 2" in lines[0] and "t.csv" in lines[0]
    assert lines[1].startswith("[FAIL] the first solve: 1 of 4 steps failed the solve check")
    assert "first step 3" in lines[1] and "t.csv" in lines[1] and "behaviour gap" in lines[1]
    assert report_lines("s", check(_rows(SPEC[:1]), "gap", 0.1), "gap", 0.1, "t.csv", 1) == []
    off = report_lines("s", check(_rows(SPEC[:3]), "off", 0.1), "off", 0.1, "t.csv", 3)
    assert off[-1].startswith("[FAIL] s: not converged after the last step")


# ---------------------------------------------------------------- the table
def test_table_columns_and_rows():
    assert STEP_COLUMNS == ["step", "converged", "iterations", "control_iterations", "source_kw", "losses_kw",
                            "load_kw", "other_kw", "gap_kw", "gap_share_pct", "fails_check"]
    rows = _rows(SPEC) + [step_row(5, False, None, None, None, None, None, None)]
    check(rows, "gap", 0.1)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, STEP_TABLE)
        write_table(path, rows)
        with open(path, newline="", encoding="utf-8") as f:
            read = list(csv.DictReader(f))
    assert list(read[0].keys()) == STEP_COLUMNS and len(read) == 5
    assert [r["step"] for r in read] == ["1", "2", "3", "4", "5"]
    assert [r["fails_check"] for r in read] == ["0", "0", "1", "0", "1"]
    assert read[4]["gap_kw"] == "" and read[4]["converged"] == "0"
    assert math.isclose(float(read[2]["gap_share_pct"]), 2.0)


# ---------------------------------------------------------------- the lines of Master.dss
def test_limit_line_present_and_absent():
    assert limit_line(100) == "Set maxiterations=100\n"
    assert limit_line(None) is None


def test_limit_line_is_placed_before_the_solve_line():
    out = with_lines_before_solve(MASTER, [limit_line(100)])
    at = out.index("Set maxiterations=100\n")
    assert out[at + 1] == "Solve mode=daily stepsize=15m number=4\n"
    assert out[at - 1] == "Set MaxControlIter=10000\n"
    assert [ln for ln in out if ln != "Set maxiterations=100\n"] == MASTER
    assert with_lines_before_solve(MASTER, []) == MASTER      # empty: the file is as it was
    assert with_lines_before_solve(["Clear\n"], ["x\n"]) == ["Clear\n", "x\n"]


def test_master_parts_and_solve_values():
    head, solve_line, tail = master_parts(MASTER)
    assert head == MASTER[:4] and solve_line == MASTER[4] and tail == MASTER[5:]
    assert solve_values(solve_line) == ("15m", 4, 900.0)
    assert solve_values("solve Mode=Daily number=672 stepsize=1h\n") == ("1h", 672, 3600.0)
    for bad in ("Solve\n", "Solve mode=yearly stepsize=15m number=35040\n", "Solve mode=daily number=96\n"):
        try:
            solve_values(bad)
            raise AssertionError(f"expected ValueError for {bad!r}")
        except ValueError:
            pass
    try:
        master_parts(["Clear\n"])
        raise AssertionError("expected ValueError without a Solve line")
    except ValueError:
        pass


# ---------------------------------------------------------------- the settings
def test_settings_of_the_repository_file():
    with open(os.path.join(REPO_ROOT, "pipeline_config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    got = settings(cfg)
    assert got["behaviour"] == "gap" and got["gap_share_pct"] == 0.1 and got["max_iterations"] is None


def test_settings_values_and_stops():
    def cfg(**block):
        return {"solve_check": dict({"behaviour": "gap", "gap_share_pct": 0.1, "max_iterations": None}, **block),
                "protection_devices": "operate"}
    assert settings(cfg(behaviour="flagged", max_iterations=100))["max_iterations"] == 100
    assert settings(cfg(behaviour=False))["behaviour"] == "off"   # off without quotes
    assert settings(cfg(behaviour="off"))["behaviour"] == "off"
    assert _stops(settings, {})
    for bad in ({"behaviour": "strict"}, {"gap_share_pct": -1}, {"gap_share_pct": "0.1"}, {"gap_share_pct": None},
                {"max_iterations": 0}, {"max_iterations": 2.5}, {"max_iterations": "100"}, {"max_iterations": True}):
        assert _stops(settings, cfg(**bad)), bad


# ---------------------------------------------------------------- a stub engine
class _StubText:
    def __init__(self, engine):
        self._engine = engine
        self.Result = ""

    @property
    def Command(self):
        return ""

    @Command.setter
    def Command(self, cmd):
        self._engine.commands.append(cmd)
        m = re.match(r'(?i)^compile\s+"(.+)"$', cmd)
        if m:
            with open(m.group(1), encoding="utf-8") as f:
                self._engine.compiled = f.readlines()


class _StubElement:
    def __init__(self, circuit):
        self._circuit = circuit

    @property
    def Name(self):
        return self._circuit.names[self._circuit.active]


class _StubSolution:
    def __init__(self, circuit):
        self._circuit = circuit

    def Solve(self):
        c = self._circuit
        c.step += 1
        if c.step in c.raises:
            raise RuntimeError("engine error")

    @property
    def Converged(self):
        return self._circuit.script[self._circuit.step - 1][0]

    @property
    def Iterations(self):
        return 15 if not self.Converged else 4

    @property
    def ControlIterations(self):
        return 1


class _StubCircuit:
    """Two loads, one PVSystem, one line. script: per step (converged, load kW each,
    PV kW out, line losses kW, gap kW)."""
    names = ["Vsource.source", "Line.l1", "Load.a", "Load.b", "PVSystem.pv", "Monitor.m1"]
    pc = [2, 3, 4]

    def __init__(self, script, raises=()):
        self.script, self.raises = script, set(raises)
        self.step, self.active, self._at = 0, 0, -1
        self.Solution = _StubSolution(self)
        self.ActiveCktElement = _StubElement(self)

    @property
    def AllElementNames(self):
        return list(self.names)

    def FirstPCElement(self):
        self._at = 0
        self.active = self.pc[0]
        return 1

    def NextPCElement(self):
        self._at += 1
        if self._at >= len(self.pc):
            return 0
        self.active = self.pc[self._at]
        return self._at + 1

    @property
    def AllElementLosses(self):
        _, load, pv, loss, _ = self.script[self.step - 1]
        return [0.0, 0.0, loss, 0.1, load, 1.0, load, 1.0, -pv, 0.0, 0.0, 0.0]

    @property
    def TotalPower(self):
        _, load, pv, loss, gap = self.script[self.step - 1]
        return [-(2 * load - pv + loss + gap), -5.0]

    @property
    def Losses(self):
        return [1000.0 * self.script[self.step - 1][3], 100.0]


class _StubEngine:
    def __init__(self, script, raises=()):
        self.commands, self.compiled = [], None
        self.Text = _StubText(self)
        self.ActiveCircuit = _StubCircuit(script, raises)


def _master(tmp):
    path = os.path.join(tmp, "Master.dss")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(MASTER)
    return path


SCRIPT = [(True, 50.0, 20.0, 2.0, 0.001), (False, 50.0, 20.0, 2.0, 0.02), (False, 50.0, 0.0, 900.0, -700.0),
          (True, 60.0, 0.0, 3.0, 0.0)]


def test_solve_master_steps_the_horizon_and_runs_the_export_lines():
    with tempfile.TemporaryDirectory() as tmp:
        path = _master(tmp)
        engine = _StubEngine(SCRIPT)
        circuit, rows, step_seconds = solve_master(engine, path)
        # the cut copy: the lines before the Solve line and the daily mode, one step per Solve
        assert engine.compiled == MASTER[:4] + ["Set mode=daily stepsize=15m number=1\n"]
        assert not os.path.exists(os.path.join(tmp, STEPPED_MASTER))
        with open(path, encoding="utf-8") as f:
            assert f.readlines() == MASTER                      # Master.dss keeps its Solve line
    assert circuit is engine.ActiveCircuit and circuit.step == 4 and step_seconds == 900.0
    assert engine.commands[1:] == ["Export Monitors m1", "Export Monitors m2"]
    assert [r["step"] for r in rows] == [1, 2, 3, 4]
    assert [r["converged"] for r in rows] == [1, 0, 0, 1]
    assert [r["iterations"] for r in rows] == [4, 15, 15, 4]
    assert [r["load_kw"] for r in rows] == [100.0, 100.0, 100.0, 120.0]
    assert [r["other_kw"] for r in rows] == [-20.0, -20.0, 0.0, 0.0]
    assert [r["losses_kw"] for r in rows] == [2.0, 2.0, 900.0, 3.0]
    for r, (_, _, _, _, gap) in zip(rows, SCRIPT):
        assert math.isclose(r["gap_kw"], gap, abs_tol=1e-9)
    out = check(rows, "gap", 0.1)
    assert out == {"passed": False, "failed": [3], "flagged": [2, 3]}


def test_solve_master_counts_an_engine_error_as_not_converged():
    with tempfile.TemporaryDirectory() as tmp:
        engine = _StubEngine(SCRIPT[:1] * 4, raises=[2])
        _, rows, _ = solve_master(engine, _master(tmp))
    assert [r["converged"] for r in rows] == [1, 0, 1, 1]
    assert rows[1]["gap_kw"] is None
    assert check(rows, "gap", 0.1)["failed"] == [2] and check(rows, "flagged", 0.1)["failed"] == [2]
    assert check(rows, "off", 0.1)["passed"] is True


def test_round_solve_that_fails_on_a_step_is_undone():
    """A network growth round: the stub engine gives a step that fails the check, so the
    solve does not pass, its report is a [WARN] line where the first solve prints
    [FAIL], and the deploy undoes the step on that result."""
    with tempfile.TemporaryDirectory() as tmp:
        _, rows, _ = solve_master(_StubEngine(SCRIPT), _master(tmp))
    summary = check(rows, "gap", 0.1)
    assert summary["passed"] is False
    with open(DEPLOY, encoding="utf-8") as f:
        deploy = f.read()
    # the round solve goes through the stepped solve and is not fatal
    assert 'solve_circuit(master_dss_path, "the solve of a network growth round", fatal=False)' in deploy
    assert 'print(line if fatal else line.replace("[FAIL]", "[WARN]", 1))' in deploy
    # a solve that does not pass undoes the step: the files of the last solve come back
    undo = deploy[deploy.index("        new_circuit, solved = solve()\n        if not solved:"):]
    undo = undo[:undo.index("            return False")]
    for needed in ("os.remove(os.path.join(OUT_DIR, fn))", "shutil.copy2(os.path.join(last_dir, fn), "
                   "os.path.join(OUT_DIR, fn))", "shutil.rmtree(round_dir)", "the step is undone"):
        assert needed in undo, needed
    # no solve of the deploy reads the flag once after a Compile any more
    assert "Solution.Converged)" not in deploy and deploy.count("solve_circuit(") == 5


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"[PASS] {name}")
    print(f"\n{len(tests)} passed")
