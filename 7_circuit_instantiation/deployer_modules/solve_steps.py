# -*- coding: utf-8 -*-
"""
solve_steps.py
--------------
The solve of one Master.dss of the Phase 7 deploy, one time step per call, and what is
read after it. Every solve of the deploy goes through solve_master: the first solve,
the EV base solve, a storage view solve and the solve of each network growth round.

The solve. Master.dss keeps its line "Solve mode=daily stepsize=<s> number=<n>", so the
kept file still solves the whole horizon when compiled alone. solve_master compiles
the lines before that line, sets the same mode and step size with number=1, calls
Solution.Solve() n times, and then runs the lines after the Solve line (the Export
lines). After every step it reads the converged flag, the iterations, the control
iterations, the power of the sources, the losses and the power into every power
conversion element.

The gap of a step, in kW: source power minus the power into all power conversion
elements minus the losses. A solved step balances, so its gap is near 0. gap_share_pct
is the absolute gap as a percent of the power into the loads of that step. A step whose
solve raises an error, or whose values are not finite, counts as not converged.

The check (solve_check in pipeline_config.yaml), three behaviours:
- flagged: a step the engine flags as not converged fails the solve.
- gap: a flagged step fails the solve when its gap is above gap_share_pct of the step's
  load; flagged steps within it are counted and reported.
- off: steps are recorded and reported, and the solve passes or fails by the flag after
  the last step.

The table: STEP_TABLE beside the solve's Master.dss, one row per step, STEP_COLUMNS.

Protection devices. After a solve, operated lists every Fuse, Recloser and Relay with
an entry in the engine's event log or an open state. protection_lines gives the
commands that disable every object of the three classes the circuit holds
(protection_devices hold in pipeline_config.yaml). A disabled element is removed from
the circuit solution, https://opendss.epri.com/Enabled.html , so it does not operate.
"""
import csv
import math
import os
import re
import sys

STEP_TABLE = "solve_steps.csv"
STEP_COLUMNS = ["step", "converged", "iterations", "control_iterations", "source_kw", "losses_kw", "load_kw",
                "other_kw", "gap_kw", "gap_share_pct", "fails_check"]
BEHAVIOURS = ("flagged", "gap", "off")
PROTECTION = ("operate", "hold")
PROTECTION_CLASSES = ("Fuse", "Recloser", "Relay")
# The cut copy of Master.dss that solve_master compiles; removed after the Compile.
STEPPED_MASTER = "Master_stepped.dss"
# ASSUMPTION: a load under 0.01 per unit, one percent of its nominal voltage, is without
# supply. A load that is supplied at a low voltage stays well above this value.
DEAD_PU = 0.01

_SOLVE_RE = re.compile(r"(?i)^\s*solve\b")
_STEPSIZE_RE = re.compile(r"(?i)\bstepsize\s*=\s*(\S+)")
_NUMBER_RE = re.compile(r"(?i)\bnumber\s*=\s*(\d+)")
_DAILY_RE = re.compile(r"(?i)\bmode\s*=\s*daily\b")
_EVENT_RE = re.compile(r"(?i)hour\s*=\s*(-?\d+)\s*,\s*sec\s*=\s*([\d.]+)\s*,.*?element\s*=\s*([^,]+?)\s*,"
                       r"\s*action\s*=\s*(.*)$")
_STEP_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0}


def _fail(key, value, expected):
    print(f"[FAIL] {key} in pipeline_config.yaml is {value!r}; expected {expected}.")
    sys.exit(1)


def settings(cfg):
    """solve_check and protection_devices of the loaded pipeline_config.yaml, as
    {behaviour, gap_share_pct, max_iterations, protection}. max_iterations is a whole
    number above 0 or None (the key left empty). A missing or unknown value prints
    [FAIL] and exits 1."""
    block = cfg.get("solve_check")
    if not isinstance(block, dict):
        _fail("solve_check", block, "a block with behaviour, gap_share_pct and max_iterations")
    behaviour = block.get("behaviour")
    if behaviour is False:  # off without quotes is a boolean in YAML
        behaviour = "off"
    if behaviour not in BEHAVIOURS:
        _fail("solve_check.behaviour", behaviour, "one of " + ", ".join(BEHAVIOURS))
    share = block.get("gap_share_pct")
    if isinstance(share, bool) or not isinstance(share, (int, float)) or not share >= 0:
        _fail("solve_check.gap_share_pct", share, "a number, 0 or above")
    limit = block.get("max_iterations")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        _fail("solve_check.max_iterations", limit, "a whole number above 0, or empty")
    protection = cfg.get("protection_devices")
    if protection not in PROTECTION:
        _fail("protection_devices", protection, "one of " + ", ".join(PROTECTION))
    return {"behaviour": behaviour, "gap_share_pct": float(share), "max_iterations": limit,
            "protection": protection}


# ---------------------------------------------------------------------------
# The gap and the check
# ---------------------------------------------------------------------------
def step_row(step, converged, iterations, control_iterations, source_kw, losses_kw, load_kw, other_kw):
    """One row of the step table, without fails_check. gap_kw = source_kw - (load_kw +
    other_kw) - losses_kw; gap_share_pct = 100 x |gap_kw| / load_kw, None when load_kw is
    not above 0. A value that is missing or not finite makes the step not converged."""
    values = (source_kw, losses_kw, load_kw, other_kw)
    finite = all(v is not None and math.isfinite(v) for v in values)
    gap = source_kw - (load_kw + other_kw) - losses_kw if finite else None
    if gap is not None and not math.isfinite(gap):
        gap, finite = None, False
    share = 100.0 * abs(gap) / load_kw if gap is not None and load_kw > 0 else None
    return {"step": step, "converged": int(bool(converged) and finite), "iterations": iterations,
            "control_iterations": control_iterations, "source_kw": source_kw, "losses_kw": losses_kw,
            "load_kw": load_kw, "other_kw": other_kw, "gap_kw": gap, "gap_share_pct": share}


def check(rows, behaviour, gap_share_pct):
    """Set fails_check (0 or 1) on every row and return {passed, failed, flagged}:
    failed and flagged are lists of steps. flagged: every step not converged. Under
    flagged every flagged step fails. Under gap a flagged step fails when its
    gap_share_pct is above gap_share_pct or is None. Under off no step fails, and passed
    is the converged flag of the last step. Under flagged and gap, passed means no step
    failed. No rows: not passed."""
    flagged = [r["step"] for r in rows if not r["converged"]]
    for r in rows:
        if behaviour == "flagged":
            fails = not r["converged"]
        elif behaviour == "gap":
            fails = not r["converged"] and (r["gap_share_pct"] is None or r["gap_share_pct"] > gap_share_pct)
        else:
            fails = False
        r["fails_check"] = int(fails)
    failed = [r["step"] for r in rows if r["fails_check"]]
    if behaviour == "off":
        passed = bool(rows) and bool(rows[-1]["converged"])
    else:
        passed = bool(rows) and not failed
    return {"passed": passed, "failed": failed, "flagged": flagged}


def report_lines(name, summary, behaviour, gap_share_pct, table_path, steps):
    """The console lines of one solve: one line for the steps counted and not failed
    (flagged steps that pass the check), and one [FAIL] line when the solve fails, with
    the count of failed steps, the first of them and the path of the step table."""
    out = []
    counted = [s for s in summary["flagged"] if s not in set(summary["failed"])]
    if counted:
        why = f"each within {gap_share_pct:g} percent of its load" if behaviour == "gap" else "solve_check off"
        out.append(f"Solve check -> {name}: {len(counted)} of {steps} steps not converged and not failed "
                   f"({why}); first step {counted[0]}; table {table_path}")
    if not summary["passed"]:
        if summary["failed"]:
            out.append(f"[FAIL] {name}: {len(summary['failed'])} of {steps} steps failed the solve check "
                       f"(solve_check.behaviour {behaviour}); first step {summary['failed'][0]}; table {table_path}")
        else:
            out.append(f"[FAIL] {name}: not converged after the last step (solve_check.behaviour {behaviour}); "
                       f"table {table_path}")
    return out


def write_table(path, rows):
    """Write the step table: STEP_COLUMNS, one row per step, an empty cell for None."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=STEP_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in STEP_COLUMNS})


# ---------------------------------------------------------------------------
# The lines of Master.dss
# ---------------------------------------------------------------------------
def master_parts(lines):
    """(head, solve line, tail) of the lines of a Master.dss: the lines before its first
    Solve line, that line, and the lines after it. ValueError when there is no Solve
    line."""
    for i, ln in enumerate(lines):
        if _SOLVE_RE.match(ln):
            return lines[:i], ln, lines[i + 1:]
    raise ValueError("no Solve line")


def solve_values(solve_line):
    """(stepsize text, number of steps, seconds per step) of a line "Solve mode=daily
    stepsize=<s> number=<n>". ValueError when the line is not of that form."""
    size, number = _STEPSIZE_RE.search(solve_line), _NUMBER_RE.search(solve_line)
    if not _DAILY_RE.search(solve_line) or not size or not number:
        raise ValueError(f"not a daily Solve line with stepsize and number: {solve_line.strip()}")
    text = size.group(1)
    m = re.match(r"(?i)^([\d.]+)([smh]?)$", text)
    if not m:
        raise ValueError(f"stepsize not understood: {text}")
    seconds = float(m.group(1)) * _STEP_UNITS[m.group(2).lower() or "s"]
    return text, int(number.group(1)), seconds


def with_lines_before_solve(lines, extra):
    """The lines of a Master.dss with the lines of extra inserted just before its first
    Solve line, at the end when there is none."""
    at = next((i for i, ln in enumerate(lines) if _SOLVE_RE.match(ln)), len(lines))
    return lines[:at] + list(extra) + lines[at:]


def limit_line(max_iterations):
    """The line that sets the engine's iteration limit, or None when max_iterations is
    None: no line is written and the engine keeps its default."""
    return None if max_iterations is None else f"Set maxiterations={int(max_iterations)}\n"


def protection_devices(texts):
    """["<Class>.<name>"] of every Fuse, Recloser and Relay that the .dss texts define,
    in their order."""
    out = []
    for text in texts:
        for m in re.finditer(r"(?im)^\s*new\s+(fuse|recloser|relay)\.(\S+)", text):
            cls = next(c for c in PROTECTION_CLASSES if c.lower() == m.group(1).lower())
            out.append(f"{cls}.{m.group(2)}")
    return out


def protection_lines(texts):
    """The commands that disable every Fuse, Recloser and Relay, one line per class,
    only for a class the .dss texts hold."""
    held = {d.split(".", 1)[0] for d in protection_devices(texts)}
    return [f"BatchEdit {cls}..* enabled=no\n" for cls in PROTECTION_CLASSES if cls in held]


# ---------------------------------------------------------------------------
# The event log
# ---------------------------------------------------------------------------
def parse_event(line):
    """{hour, second, element, action} of one line of the engine's event log
    ("Hour=11, Sec=1800, ControlIter=2, Element=Fuse.f1, Action=PHASE 1 BLOWN"), or None
    for a line of another form."""
    m = _EVENT_RE.search(str(line))
    if not m:
        return None
    return {"hour": int(m.group(1)), "second": float(m.group(2)), "element": m.group(3).strip(),
            "action": m.group(4).strip()}


def event_step(hour, second, step_seconds):
    """The step, from 1, whose end is at hour and second of the solve."""
    return int(round((hour * 3600.0 + second) / step_seconds))


def operated(event_lines, states, step_seconds):
    """[{device, action, step}] of the protection devices that operated, in the order of
    their first event, then the devices that are open with no event. event_lines: the
    engine's event log. states: {"<Class>.<name>": the text of its state property}. A
    device counts when the log holds an entry of its class or its state holds "open".
    action joins the device's distinct actions; step is that of its first event, None
    without one."""
    by = {}
    for line in event_lines:
        ev = parse_event(line)
        if ev is None or ev["element"].split(".", 1)[0].lower() not in {c.lower() for c in PROTECTION_CLASSES}:
            continue
        rec = by.setdefault(ev["element"].lower(), {"device": ev["element"], "actions": [],
                                                    "step": event_step(ev["hour"], ev["second"], step_seconds)})
        if ev["action"] not in rec["actions"]:
            rec["actions"].append(ev["action"])
    for device, state in states.items():
        if "open" in str(state).lower() and device.lower() not in by:
            by[device.lower()] = {"device": device, "actions": ["open after the last step"], "step": None}
    return [{"device": r["device"], "action": "; ".join(r["actions"]), "step": r["step"]} for r in by.values()]


def warn_lines(name, devices, dead_loads):
    """One [WARN] line per operated device (operated): the device, its action, the step
    and the count of loads under DEAD_PU after the last step."""
    return [f"[WARN] {name}: {d['device']} operated ({d['action']}) at "
            f"{'step ' + str(d['step']) if d['step'] is not None else 'an unknown step'}; "
            f"{dead_loads} loads are under {DEAD_PU:g} per unit after the last step."
            for d in devices]


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------
def _pc_index(circuit):
    """(indices of the power conversion elements in AllElementNames, the mask of the
    loads among them)."""
    index = {str(n).lower(): k for k, n in enumerate(circuit.AllElementNames)}
    pc, loads = [], []
    i = circuit.FirstPCElement()
    while i > 0:
        name = str(circuit.ActiveCktElement.Name).lower()
        pc.append(index[name])
        loads.append(name.startswith("load."))
        i = circuit.NextPCElement()
    return pc, loads


def read_step(circuit, step, pc, loads):
    """The row of the step just solved (step_row). The power into a power conversion
    element is the kW of its entry in AllElementLosses, the sum of the power into its
    terminals."""
    sol = circuit.Solution
    kw = list(circuit.AllElementLosses)[0::2]
    load_kw = math.fsum(float(kw[k]) for k, is_load in zip(pc, loads) if is_load)
    other_kw = math.fsum(float(kw[k]) for k, is_load in zip(pc, loads) if not is_load)
    return step_row(step, bool(sol.Converged), int(sol.Iterations), int(sol.ControlIterations),
                    -float(list(circuit.TotalPower)[0]), float(list(circuit.Losses)[0]) / 1000.0, load_kw, other_kw)


def solve_master(engine, master_path):
    """Compile master_path up to its Solve line, solve its horizon one step per
    Solution.Solve(), run the lines after the Solve line, and return (circuit, rows,
    seconds per step): rows are the step rows without fails_check. The cut copy
    STEPPED_MASTER is written beside master_path for the Compile and removed after it. A
    step whose solve raises an error gets a row with no values, not converged."""
    with open(master_path, "r", encoding="utf-8") as f:
        head, solve_line, tail = master_parts(f.readlines())
    stepsize, number, step_seconds = solve_values(solve_line)
    cut = os.path.join(os.path.dirname(master_path), STEPPED_MASTER)
    with open(cut, "w", encoding="utf-8") as f:
        f.writelines(head + [f"Set mode=daily stepsize={stepsize} number=1\n"])
    try:
        engine.Text.Command = f'Compile "{cut}"'
    finally:
        os.remove(cut)
    circuit = engine.ActiveCircuit
    pc, loads = _pc_index(circuit)
    rows = []
    for step in range(1, number + 1):
        try:
            circuit.Solution.Solve()
            rows.append(read_step(circuit, step, pc, loads))
        except Exception as e:  # an engine error: the step is not converged
            print(f"[WARN] step {step} of {master_path} raised {type(e).__name__}: {e}")
            rows.append(step_row(step, False, None, None, None, None, None, None))
    for ln in tail:
        command = ln.strip()
        if command and not command.startswith("!") and not command.startswith("//"):
            engine.Text.Command = command
    return circuit, rows, step_seconds


def read_operated(engine, circuit, devices, step_seconds):
    """operated for a solved circuit: the event log of its Solution and the state
    property of each device of devices (protection_devices)."""
    states = {}
    for device in devices:
        try:
            engine.Text.Command = f"? {device}.state"
            states[device] = str(engine.Text.Result)
        except Exception:  # an engine without the state property: the event log decides
            states[device] = ""
    return operated([str(s) for s in (circuit.Solution.EventLog or [])], states, step_seconds)


def dead_loads(circuit, skip=()):
    """The count of loads whose every node is under DEAD_PU, read from the node voltages
    of the engine after the last step. skip: load names left out (lower case)."""
    pu = {str(n).lower(): float(v) for n, v in zip(circuit.AllNodeNames, circuit.AllBusVmagPu)}
    by_bus = {}
    for node in pu:
        by_bus.setdefault(node.split(".")[0], []).append(node)
    count = 0
    for name in [str(n) for n in circuit.Loads.AllNames]:
        if name.lower() in skip or name.lower() == "none":
            continue
        circuit.SetActiveElement(f"Load.{name}")
        parts = str(circuit.ActiveCktElement.BusNames[0]).lower().split(".")
        nodes = [f"{parts[0]}.{n}" for n in parts[1:] if n != "0"] or by_bus.get(parts[0], [])
        volts = [pu[n] for n in nodes if n in pu]
        if volts and max(volts) < DEAD_PU:
            count += 1
    return count
