# -*- coding: utf-8 -*-
"""
test_dss_engine_linux.py
-------------------------
Synthetic-circuit smoke test for dss_engine.py (BLOCKER 1). No SMART-DS/EULP
data needed -- builds a minimal circuit in code and solves it through the
shim, not opendssdirect directly, so it exercises the same code path
power_flow_sim_daily_EV_STO_DG_deploy.py does.

Run directly (no pytest needed): python tests/test_dss_engine_linux.py
Or under pytest: pytest tests/test_dss_engine_linux.py
"""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "7_circuit_instantiation", "deployer_modules"))

from dss_engine import _DirectCircuit, create_dss_engine  # noqa: E402
import solve_steps  # noqa: E402


def _build_and_solve(circuit_name="smoketest"):
    dss = create_dss_engine()
    dss.AllowForms = False
    dss.Start(0)
    text = dss.Text
    circuit = dss.ActiveCircuit

    text.Command = "clear"
    text.Command = f"new circuit.{circuit_name} basekv=12.47 pu=1.0 phases=3"
    text.Command = "new load.l1 bus1=sourcebus phases=3 kv=12.47 kw=100 kvar=30 model=1"
    text.Command = "set mode=daily"
    text.Command = "set stepsize=15m"
    text.Command = "set number=96"
    text.Command = "set controlmode=time"
    circuit.Solution.Solve()
    return dss, text, circuit


def test_daily_mode_96_step_converges():
    _, _, circuit = _build_and_solve()
    assert circuit.Solution.Converged is True
    assert circuit.Solution.Mode == 1           # daily
    assert circuit.Solution.Number == 96
    assert circuit.Solution.StepSize == 900.0   # 15 minutes, in seconds


def test_converged_is_real_bool_not_callable():
    """Guards BLOCKER 1's silent-bug risk: opendssdirect exposes Converged as
    a callable, so a missing pair of parens there silently returns a truthy
    bound method instead of raising. The shim exposes it as a Python
    property, making that mistake structurally impossible at call sites that
    go through this shim."""
    _, _, circuit = _build_and_solve()
    converged = circuit.Solution.Converged
    assert isinstance(converged, bool), f"expected bool, got {type(converged)}"
    assert converged is True


def test_result_reads_back_element_property():
    """.Command / .Result duck-type the COM settable-property / readable-
    property pair, matching the '? Load.x.kW' element-property query style
    the audit confirmed works identically on both backends."""
    _, text, _ = _build_and_solve(circuit_name="smoketest2")
    text.Command = "? Load.l1.kW"
    assert text.Result.strip() == "100"


class _Calls:
    """A stand-in for one opendssdirect module: every name is a function that returns
    the value set for it."""

    def __init__(self, **values):
        self._values = values

    def __getattr__(self, name):
        if name.startswith("_") or name not in self._values:
            raise AttributeError(name)
        value = self._values[name]
        return value if callable(value) else (lambda *a: value)


def test_direct_adapter_gives_what_the_stepped_solve_reads():
    """The opendssdirect adapter exposes the properties solve_steps.read_step reads, as
    values and not as bound methods. A hand-made module stands in for opendssdirect, so
    the test runs on every platform."""
    names = ["Vsource.source", "Line.l1", "Load.a", "PVSystem.pv"]
    active = {"i": 0}

    def first():
        active["i"] = 2
        return 1

    def nxt():
        active["i"] += 1
        return 0 if active["i"] >= len(names) else 1

    class _Fake:
        Solution = _Calls(Converged=1, Iterations=7, ControlIterations=2, Mode=1, Number=1, StepSize=900.0,
                          EventLog=["Hour=0, Sec=900, ControlIter=1, Element=Fuse.f1, Action=PHASE 1 BLOWN"])
        Circuit = _Calls(TotalPower=[-95.0, -10.0], Losses=[5000.0, 100.0], AllElementNames=names,
                         AllElementLosses=[0.0, 0.0, 5.0, 0.1, 100.0, 9.0, -10.0, 0.0],
                         FirstPCElement=first, NextPCElement=nxt, AllNodeNames=["a.1", "a.2"],
                         AllBusMagPu=[1.0, 0.0])
        CktElement = _Calls(Name=lambda: names[active["i"]])
        Monitors = Loads = Bus = _Calls()
    circuit = _DirectCircuit(_Fake)
    assert circuit.Solution.Iterations == 7 and circuit.Solution.ControlIterations == 2
    assert circuit.TotalPower == [-95.0, -10.0] and circuit.Losses == [5000.0, 100.0]
    assert circuit.AllElementNames == names and len(circuit.AllElementLosses) == 8
    index, loads = solve_steps._pc_index(circuit)
    assert index == [2, 3] and loads == [True, False]
    row = solve_steps.read_step(circuit, 1, index, loads)
    assert row["converged"] == 1 and row["iterations"] == 7 and row["control_iterations"] == 2
    assert row["source_kw"] == 95.0 and row["losses_kw"] == 5.0
    assert row["load_kw"] == 100.0 and row["other_kw"] == -10.0 and row["gap_kw"] == 0.0
    # what the reading of protection devices takes: the event log and the node voltages
    assert solve_steps.operated(circuit.Solution.EventLog, {}, 900.0)[0]["step"] == 1
    assert circuit.AllNodeNames == ["a.1", "a.2"] and circuit.AllBusVmagPu == [1.0, 0.0]


def test_backend_override_rejects_unknown_value():
    try:
        create_dss_engine(backend="not-a-real-backend")
        raise AssertionError("expected ValueError for an unknown backend")
    except ValueError:
        pass


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
              if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  [PASS] {name}")
    print(f"ALL {len(tests)} TESTS PASSED")
