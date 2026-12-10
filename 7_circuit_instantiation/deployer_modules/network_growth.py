# -*- coding: utf-8 -*-
"""
network_growth.py
-----------------
Network growth driven by the planning limits (network_growth in configs/growth.yaml), as
functions that need no OpenDSS. Load growth grows the load of a planning year; network
growth is expansion (a new feeder from the substation) and reinforcement (a rebuilt
line or second circuits, a replaced or parallel service transformer, a line voltage
regulator), with phase rebalancing as a first step that builds nothing. The planning
limits tell the run when the network has to grow. The run reports quantities, no costs.

The Phase 7 deploy solves the grown circuit as built (round 0), then, up to max_rounds
times, tests the limits on the last solve, applies the first step that applies and
solves again. This module holds the rules; the deploy holds the loop and the solves.

- The catalog (inventory, build_catalog, substation_record): the LineCodes and the
  transformer ratings a step may use, read from SMART-DS feeder folders by phase growth.
- The network (read_network): growth.read_feeder on the .dss files of
  ModifiedCircuitData. A regulator (growth.is_regulator: a SMART-DS voltage regulator
  or a line regulator of network growth) is crossed like a line, so the buses behind it
  stay at medium voltage. A regulator is never a service transformer and a head on a
  regulator is no line to rebuild (head_groups, next_step). A SMART-DS regulator over its
  limit may take a larger rating (regulator_rating_items), and a head on a regulator may
  get a new feeder under new_feeder_regulator copy or none (new_feeder_choice).
- The tests (lines_over, transformers_over, head_groups, customers_under,
  customers_over) and the places the voltage steps answer (voltage_points): the
  customers outside the band and the regulators at their highest tap.
- The steps (next_step): rebalance_moves, new_feeder_choice, reconductor_items,
  transformer_items, regulator_rating_items, and the steps called by voltage,
  regulator_choice, voltage_reconductor_items, voltage_feeder_choice and
  voltage_secondary_items. Each returns items in the built format; a step called by
  voltage builds regulator, reconductor and new_feeder items.
- The reasons (limit_reasons, point_reasons): why a limit or a customer is still
  outside after the rounds, from the notes of the steps that built nothing.
- The statements (apply_items): what each item writes into the .dss files.
- The built format (read_built, write_built) and the substation units
  (substation_units).

Nothing is drawn: every choice is computed from the last solve, the catalog and the
settings, with ties broken by element name.

ASSUMPTION: the steps run in the fixed order of the settings, capacity before voltage,
so the result is a rule-based plan and no least-cost plan; another order builds other
equipment.
"""

import math
import re

import yaml

import growth
from growth import _ARRAY_BUS, _BUSES_VALUE, _PROP_RE, _logical_lines
from planning_limits import SHORT_LINE_M, TAP_MAX_DEFAULT, TAP_MIN_DEFAULT, head_classes, head_lines

STEPS = ("new_feeder", "reconductor", "service_transformer", "regulator_rating", "regulator")
ITEM_STEPS = ("rebalance_phases",) + STEPS
# The steps of network_growth.steps that build no item of their own name: they are called
# by voltage, and their items are reconductor and new_feeder items.
VOLTAGE_STEPS = ("voltage_reconductor", "voltage_feeder", "voltage_secondary")
BUILT_FILE = "network_growth_built.yaml"
CATALOG_FILE = "network_catalog.json"

# Impedance values of a line regulator, one single-phase two-winding transformer per
# phase: XHL 0.01 percent and %LoadLoss 0.01, the values of the regulator of the IEEE 13
# node test case distributed with OpenDSS,
# https://github.com/dss-extensions/electricdss-tst/blob/master/Version8/Distrib/IEEETestCases/13Bus/IEEE13Nodeckt.dss
# ASSUMPTION: a line regulator takes those two values, the load current of a catalogue
# unit (regulator_unit; the ampacity of its line without a catalogue), the vreg
# and band of the substation regulator of its SMART-DS topology, and that regulator's
# ptratio when it is within REGULATOR_TOLERANCE of the unit's own winding kV x 1000 /
# PT_BASE_VOLTS, else that value, with the OpenDSS default taps and delays and no
# line-drop compensation. A regulator with line-drop compensation holds a different
# voltage downstream.
REGULATOR_XHL = 0.01
REGULATOR_LOADLOSS = 0.01
# ASSUMPTION: a ptratio more than 1 percent from the unit's own value is of another
# voltage basis. The release writes full-precision ratios, so a 1 percent margin passes
# every value that differs only by rounding (60.0 against 59.996) and catches a wrong
# voltage basis (60.0 against 120.28 on a 25 kV system).
REGULATOR_TOLERANCE = 0.01
# The regulator voltage a ptratio gives at the winding voltage: 120 V, the default vreg
# (vreg times ptratio gives the winding voltage, https://opendss.epri.com/Properties23.html;
# ptratio 60 on a 12.47 kV system, https://opendss.epri.com/RegControl.html).
PT_BASE_VOLTS = 120.0
VOLTS_PER_KV = 1000.0  # the SI prefix kilo, https://www.bipm.org/en/measurement-units/si-prefixes
# The taps of a line regulator, which is written with the OpenDSS defaults: 32 taps
# between MinTap 0.90 and MaxTap 1.10, 16 to raise and 16 to lower,
# https://opendss.epri.com/Properties16.html
REGULATOR_TAPS = 32
REGULATOR_TAP_STEP = (TAP_MAX_DEFAULT - TAP_MIN_DEFAULT) / REGULATOR_TAPS
# ASSUMPTION: a line regulator is built only where it reaches its band four taps, 2.5
# percent, short of its last tap at the lowest and the highest input voltage of the last
# solve. The reserve covers the change of its input voltage once it is built, since the
# load behind it then sees another voltage. With less reserve a regulator can end at its
# last tap after it is built; with more, fewer lines qualify.
REGULATOR_RESERVE_TAPS = 4

_NEW_RE = re.compile(r"(?i)^\s*new\s+(\w+)\.(\S+)")
_BUS_TOKEN = re.compile(r"(?i)(?<![\w%])(bus1|bus2|bus)(\s*=\s*)(\S+)")
_NG_SUFFIX = re.compile(r"_ng(\d+)$")
_REG_NAME = re.compile(r"(?i)^ngreg(\d+)_(\d+)$")
_REG_BUS = re.compile(r"_ngreg\d+$")
_EXPRESS = "ng_express_"


class NetworkGrowthError(Exception):
    """An item cannot be built. The calling script prints [FAIL] and exits 1."""


# ---------------------------------------------------------------------------
# Names and small helpers
# ---------------------------------------------------------------------------
def construction(code):
    """OH, UG or the empty text for a LineCode name.
    ASSUMPTION: SMART-DS names a LineCode with _OH_ for overhead and _UG_ for underground
    construction; a name with neither shows no construction, and a line of such a code
    is never rebuilt with another code. A feeder with other names gets second circuits
    where a larger code would do."""
    low = code.lower()
    return "OH" if "_oh_" in low else ("UG" if "_ug_" in low else "")


def line_key(phases, level, code):
    """The catalog class of a line: <phases>|<mv or lv>|<OH, UG or empty>."""
    return f"{phases}|{level}|{construction(code)}"


def transformer_key(tr):
    """The catalog class of a transformer (growth.read_feeder): <phases>|<kV of each
    winding, joined by commas>."""
    return f"{tr['phases']}|{','.join(repr(float(w[2])) for w in tr['windings'])}"


def is_regulator(name):
    """True for the name of a transformer of a line regulator built by network growth
    (it numbers the next one; growth.is_regulator tells any regulator)."""
    return bool(_REG_NAME.match(name))


def base_name(name):
    """The element a second circuit or parallel unit <name>_ng<j> belongs to."""
    return _NG_SUFFIX.sub("", name)


def _nodes(spec, phases):
    """The phase nodes of a bus value as written (a.1.2.3 -> [1, 2, 3]); 1 to phases
    when none is written. Node 0 is left out."""
    parts = [int(p) for p in str(spec).split(".")[1:] if p.isdigit() and int(p) != 0]
    return parts or list(range(1, int(phases) + 1))


def _swap_node(spec, old, new):
    bare, *nodes = spec.split(".")
    return ".".join([bare] + [str(new) if n == str(old) else n for n in nodes])


def _level(net, ln):
    return "mv" if ln["b1"] in net["mv"] and ln["b2"] in net["mv"] else "lv"


# ---------------------------------------------------------------------------
# The network
# ---------------------------------------------------------------------------
def read_network(text):
    """growth.read_feeder on text, the .dss files of one circuit joined. Its
    medium-voltage buses (mv) are also reached across every regulator
    (growth.is_regulator), those network growth built included, so a line beyond a
    regulator stays a medium-voltage line."""
    net = growth.read_feeder({key: text for key in ("lines.dss", "transformers.dss", "loads.dss", "master.dss",
                                                    "linecodes.dss", "buscoords.dss")})
    for ln in net["lines"]:  # the LineCode as written in the Line statement
        ln["text_code"] = (re.search(r"(?i)\blinecode\s*=\s*(\S+)", ln["text"]) or [None, ""])[1]
    net["line_of"] = {ln["name"].lower(): ln for ln in net["lines"]}
    net["transformer_of"] = {tr["name"].lower(): tr for tr in net["transformers"]}
    return net


def phase_table(net, currents):
    """{line, lower case: {phase node: amps}} from {line, lower case: [amps of each
    conductor of terminal 1]}: conductor i of a line is on the i-th node of its bus1."""
    out = {}
    for name, amps in currents.items():
        ln = net["line_of"].get(name)
        if ln is not None:
            out[name] = dict(zip(_nodes(ln["bus1"], ln["phases"]), amps))
    return out


def orientation(net, ln):
    """(upstream bus, downstream bus) of a line of the tree walked from the source bus;
    None for a disabled line or one that closes a loop (a second circuit takes the
    orientation of the line beside it)."""
    for up, down in ((ln["b1"], ln["b2"]), (ln["b2"], ln["b1"])):
        step = net["parent"].get(down)
        if step is not None and step[2] == up and (step[1] is ln or (step[0] == "line" and ln["enabled"])):
            return up, down
    return None


def circuits(net, ln):
    """The enabled lines of the branch of ln: ln and every line between the same two
    buses (its second circuits, or the line they were added to), the line whose name
    carries no _ng<j> suffix first."""
    pair = {ln["b1"], ln["b2"]}
    members = [x for x in net["lines"] if x["enabled"] and {x["b1"], x["b2"]} == pair]
    return sorted(members, key=lambda x: (base_name(x["name"].lower()) != x["name"].lower(), x["name"].lower()))


def mv_path(net, bus):
    """The lines from the source bus to the medium-voltage bus bus, source side first,
    passing a regulator (growth.is_regulator); None when the walk crosses another
    transformer."""
    out = []
    while bus != net["source"]:
        step = net["parent"].get(bus)
        if step is None or (step[0] != "line" and not growth.is_regulator(step[1])):
            return None
        if step[0] == "line":
            out.append(step[1])
        bus = step[2]
    return out[::-1]


def path_length_m(net, bus):
    """The length (m) of mv_path to bus; None without a path."""
    path = mv_path(net, bus)
    return None if path is None else sum(ln["length_m"] for ln in path)


# ---------------------------------------------------------------------------
# The catalog
# ---------------------------------------------------------------------------
def inventory(texts):
    """What one SMART-DS feeder folder gives a catalog. texts: {file name, lower case:
    text} as growth.read_feeder takes them. Returns
    - uses: {line_key: [LineCode, lower case]} of the enabled lines longer than 1 m, the
      level by the medium-voltage set of growth.read_feeder (a regulator is crossed);
    - linecodes: {LineCode, lower case: {linecode (as written), normamps, statement}} of
      every rated LineCode the folder defines;
    - transformers: {transformer_key: [{kva, statement}]}, one statement per rating, the
      first in file order."""
    net = growth.read_feeder(texts)
    codes = {}
    for st in _logical_lines(texts.get("linecodes.dss", "")):
        m = re.match(r"(?i)^new\s+linecode\.(\S+)", st)
        if not m:
            continue
        d = {k.lower(): v for k, v in _PROP_RE.findall(st)}
        if "normamps" in d:
            codes.setdefault(m.group(1).lower(), {"linecode": m.group(1), "normamps": float(d["normamps"]),
                                                  "statement": st})
    uses = {}
    for ln in net["lines"]:
        if ln["enabled"] and ln["length_m"] > SHORT_LINE_M and ln["linecode"] in codes:
            uses.setdefault(line_key(ln["phases"], _level(net, ln), ln["linecode"]), set()).add(ln["linecode"])
    transformers = {}
    for tr in net["transformers"]:
        kva = tr["windings"][0][3] if tr["windings"] else None
        if kva and all(w[2] is not None for w in tr["windings"]):
            ratings = transformers.setdefault(transformer_key(tr), [])
            if all(r["kva"] != kva for r in ratings):
                ratings.append({"kva": float(kva), "statement": tr["text"]})
    return {"uses": {key: sorted(names) for key, names in uses.items()}, "linecodes": codes,
            "transformers": transformers}


def build_catalog(own, others):
    """The catalog of one circuit. own: the inventory of its own feeder folder; others:
    the inventories of the other feeder folders of the scope, in sorted folder order.
    Returns {"lines": {line_key: [{linecode, normamps, statement}], by normamps then
    name}, "transformers": {transformer_key: [{kva, statement}], by kVA}}. A LineCode is
    in a class when a line longer than 1 m of any folder of the scope uses it there. A
    statement comes from the circuit's own feeder when it defines the name or rating,
    else from the first folder in sorted order that does."""
    scope = [own] + list(others)
    lines, transformers = {}, {}
    for inv in scope:
        for key, names in inv["uses"].items():
            for name in names:
                entry = next((x["linecodes"][name] for x in scope if name in x["linecodes"]), None)
                if entry is not None:
                    lines.setdefault(key, {})[name] = entry
        for key, ratings in inv["transformers"].items():
            for r in ratings:
                transformers.setdefault(key, {}).setdefault(r["kva"], r)
    return {"lines": {key: sorted(v.values(), key=lambda e: (e["normamps"], e["linecode"].lower()))
                      for key, v in sorted(lines.items())},
            "transformers": {key: [v[kva] for kva in sorted(v)] for key, v in sorted(transformers.items())}}


def substation_record(texts):
    """The substation of a topology from the .dss texts of its substation folder:
    {"transformers": [{name, kva}], "regcontrol": {vreg, band, ptratio} of its first
    RegControl, or None}."""
    net = growth.read_feeder({"transformers.dss": texts.get("transformers.dss", ""),
                              "master.dss": "New Circuit.x bus1=x"})
    units = [{"name": tr["name"], "kva": float(tr["windings"][0][3])} for tr in net["transformers"]
             if tr["windings"] and tr["windings"][0][3]]
    reg = None
    for name in sorted(texts):
        for st in _logical_lines(texts[name]):
            if re.match(r"(?i)^new\s+regcontrol\.", st) and reg is None:
                d = {k.lower(): v for k, v in _PROP_RE.findall(st)}
                if all(k in d for k in ("vreg", "band", "ptratio")):
                    reg = {k: float(d[k]) for k in ("vreg", "band", "ptratio")}
    return {"transformers": units, "regcontrol": reg}


def substation_units(record, peak_kva, over, sizing_percent, build):
    """The unit columns of one row of substation_limits.csv, as records (the power flow
    is unchanged): units_existing and unit_kva (the transformers of the substation
    folder; a new unit copies the largest), units_in_all = ceil(peak_kva / (unit_kva x
    sizing_percent / 100)), at least units_existing, when the row is over its limit,
    else units_existing; units_added the difference. With build false (mode "off")
    units_in_all and units_added stay empty.
    ASSUMPTION: a new substation unit copies the largest transformer of the substation
    folder and takes the same substation_limit_percent and sizing_percent; the
    substation transformer is in no solved circuit, so its losses and its regulator are
    outside the power flow."""
    ratings = [u["kva"] for u in (record or {}).get("transformers", [])]
    out = {"units_existing": len(ratings), "unit_kva": max(ratings) if ratings else None,
           "units_in_all": None, "units_added": None}
    if build and ratings:
        total = len(ratings)
        if over:
            total = max(total, int(math.ceil(peak_kva / (max(ratings) * sizing_percent / 100.0))))
        out.update({"units_in_all": total, "units_added": total - len(ratings)})
    return out


# ---------------------------------------------------------------------------
# The tests on the last solve
# ---------------------------------------------------------------------------
def lines_over(line_rows, limit):
    """The rows of planning_limits.line_rows over limit percent of the normamps of their
    LineCode. A line of 1 m or less, a disabled line and a line without a rating are
    never tested."""
    return [r for r in line_rows if r["enabled"] and not r["short"] and r["loading_percent"] is not None
            and r["loading_percent"] > limit]


def transformers_over(transformer_rows, limit):
    """The rows of planning_limits.transformer_rows over limit percent of their kVA."""
    return [r for r in transformer_rows if r["loading_percent"] is not None and r["loading_percent"] > limit]


def customers_over(load_max, high):
    """{customer: highest voltage} of the customers with any step of any Load line above
    high. load_max: {load name: highest per-unit voltage over all steps}, EV legs left
    out; a customer is a load name without its _<n> leg suffix."""
    out = {}
    for load, v in (load_max or {}).items():
        if v > high:
            base = growth._base(load)
            out[base] = max(v, out.get(base, v))
    return out


def customers_under(load_min, low):
    """{customer: lowest voltage} of the customers with any step of any Load line below
    low. load_min: {load name: lowest per-unit voltage over all steps}, EV legs left out;
    a customer is a load name without its _<n> leg suffix."""
    out = {}
    for load, v in load_min.items():
        if v < low:
            base = growth._base(load)
            out[base] = min(v, out.get(base, v))
    return out


def head_measure(row, metric):
    """The measure of a head row (planning_limits.head_rows) in percent: under
    largest_phase its largest phase current over the normamps of its LineCode, under
    three_phase_kva its kVA over normamps x base kV x sqrt(3)."""
    return row["phase_percent"] if metric == "largest_phase" else row["kva_percent"]


def head_groups(net, head_rows, phase_amps, metric):
    """The heads as groups, one per pair of buses: a head line with its second circuits
    carries its current over several lines, and the group is tested as one element with
    the summed current and the summed rating. Each: k (the lowest head number), heads
    (their numbers), lines (their names), code (LineCode of the first), up, down (the
    bus the group feeds), normamps (summed), step (the step of the largest phase current
    of the first), amps ({node: summed amps at that step}), percent (the highest measure
    of its heads). head_rows: planning_limits.head_rows; phase_amps: {head number: {line,
    lower case: {node: amps}}} at each head's step. A head without a rating or outside
    the tree is left out.
    A head on a regulator (growth.is_regulator) is a group of its own with regulator
    True: up is the bus of its first winding, down the bus of its second winding, code
    None, and its normamps and amps those of its row (amps_1 to amps_3)."""
    groups = {}
    for row in sorted(head_rows, key=lambda r: r["head"]):
        ln = net["line_of"].get(str(row["line"]).lower())
        tr = None if ln else net["transformer_of"].get(str(row["line"]).lower())
        if tr is not None and growth.is_regulator(tr):
            up, down = tr["windings"][0][1], tr["windings"][1][1]
            step = net["parent"].get(down)
            if step is None or step[1] is not tr or not row["normamps"] or head_measure(row, metric) is None:
                continue
            groups[(up, down)] = {"k": row["head"], "heads": [row["head"]], "lines": [tr["name"]], "code": None,
                                  "up": up, "down": down, "normamps": row["normamps"], "step": row["phase_step"],
                                  "percent": head_measure(row, metric), "regulator": True,
                                  "amps": {p: row[f"amps_{p}"] or 0.0 for p in (1, 2, 3)}}
            continue
        way = orientation(net, ln) if ln else None
        if way is None or not row["normamps"] or head_measure(row, metric) is None:
            continue
        g = groups.setdefault(way, {"k": row["head"], "heads": [], "lines": [], "code": ln["linecode"],
                                    "up": way[0], "down": way[1], "normamps": 0.0, "step": row["phase_step"],
                                    "percent": 0.0})
        g["heads"].append(row["head"])
        g["lines"].append(ln["name"])
        g["normamps"] += row["normamps"]
        g["percent"] = max(g["percent"], head_measure(row, metric))
    out = sorted(groups.values(), key=lambda g: g["k"])
    for g in out:
        if g.get("regulator"):
            continue
        at = phase_amps[g["k"]]
        g["amps"] = {p: sum(at.get(name.lower(), {}).get(p, 0.0) for name in g["lines"]) for p in (1, 2, 3)}
    return out


def _larger_codes(catalog, row):
    """The catalog codes of the class of a line row with a larger normamps, by normamps
    then name; none for a construction that is not shown."""
    if not construction(row["linecode"]) or not row["normamps"]:
        return []
    return [e for e in catalog["lines"].get(line_key(row["phases"], row["level"], row["linecode"]), [])
            if e["normamps"] > row["normamps"]]


def _fed_by(net, group):
    """The buses fed by a head group: its downstream bus and everything below it."""
    return set(growth.subtree(net, group["down"]))


# ---------------------------------------------------------------------------
# Step: phase rebalancing
# ---------------------------------------------------------------------------
def single_phase_laterals(net):
    """The laterals a rebalancing may move: those of growth.find_laterals whose
    medium-voltage lines are all single-phase on one phase node, a lateral that holds a
    regulator left out (a move rewrites bus=, bus1= and bus2= values only, and a
    regulator statement may name its buses with buses=). Each lateral gains node,
    mv_lines, first (its first line) and firsts (the names of the first line and of its
    second circuits, which together carry the lateral's current)."""
    out = []
    for lat in growth.find_laterals(net):
        if lat["regulator"]:
            continue
        mv_lines = [ln for ln in lat["lines"] if ln["b1"] in net["mv"] and ln["b2"] in net["mv"]]
        nodes = {tuple(_nodes(ln["bus1"], ln["phases"])) for ln in mv_lines}
        if mv_lines and all(ln["phases"] == 1 for ln in mv_lines) and len(nodes) == 1 and len(next(iter(nodes))) == 1:
            out.append(dict(lat, node=next(iter(nodes))[0], mv_lines=mv_lines, first=lat["lines"][0],
                            firsts=[x["name"] for x in circuits(net, lat["lines"][0])]))
    return out


def rebalance_moves(net, groups, phase_amps):
    """The laterals to move, as items {step, lateral, to_phase}. Per head group, at the
    step of its largest phase current, with the candidates the single-phase laterals it
    feeds and c the current of a lateral's first line at that step: take the heaviest
    phase H and the lightest phase L of the head; among the laterals on H, move to L the
    one with the smallest max(I_H - c, I_L + c), the first root bus on a tie, when that
    lowers the largest of the three head phase currents; repeat until no move does. The
    arithmetic adds current magnitudes; the solve that follows gives the result.
    ASSUMPTION: a single-phase lateral can be moved to another phase at its tap with no
    change to its lines or transformers. The rule moves whole laterals only and balances
    the head at its peak step, so other steps of the window can end less balanced."""
    items = []
    for g in groups:
        fed = _fed_by(net, g)
        amps = dict(g["amps"])
        at = phase_amps[g["k"]]
        laterals = []
        for lat in single_phase_laterals(net):
            if lat["tap"] in fed:
                c = sum(at.get(name.lower(), {}).get(lat["node"], 0.0) for name in lat["firsts"])
                if c:
                    laterals.append({"root": lat["root"], "node": lat["node"], "from": lat["node"], "c": c})
        while True:
            heavy = max(sorted(amps), key=lambda p: amps[p])
            light = min(sorted(amps), key=lambda p: amps[p])
            other = max(amps[p] for p in amps if p not in (heavy, light)) if len(amps) > 2 else 0.0
            best = None
            for lat in sorted(laterals, key=lambda x: x["root"]):
                if lat["node"] != heavy:
                    continue
                value = max(amps[heavy] - lat["c"], amps[light] + lat["c"])
                if max(value, other) < amps[heavy] and (best is None or value < best[0]):
                    best = (value, lat)
            if best is None or heavy == light:
                break
            lat = best[1]
            amps[heavy] -= lat["c"]
            amps[light] += lat["c"]
            lat["node"] = light
        for lat in sorted(laterals, key=lambda x: x["root"]):
            if lat["node"] != lat["from"]:
                items.append({"step": "rebalance_phases", "lateral": lat["root"], "to_phase": lat["node"],
                              "_peak": lat["c"], "_detail": f"head {g['k']} step {g['step']} from phase {lat['from']}"})
    return items


# ---------------------------------------------------------------------------
# Step: a new feeder
# ---------------------------------------------------------------------------
def watched_lines(text):
    """The lines, lower case, that a CapControl or a StorageController watches (element=
    or monitoredobj=Line.<name>). Such a line is never the open point of a new feeder."""
    out = set()
    for st in _logical_lines(text):
        if re.match(r"(?i)^new\s+(capcontrol|storagecontroller|regcontrol)\.", st):
            out.update(m.lower() for m in re.findall(r"(?i)\b(?:element|monitoredobj)\s*=\s*line\.(\S+)", st))
    return out


def _open_points(net, fed, at, head_names, watched, kind):
    """The candidates of a new feeder among the lines of fed, the buses a head group
    feeds: the closed three-phase medium-voltage lines, the head lines (head_names, lower
    case) and the lines a control watches (watched) left out, whose upstream bus is in
    fed; under kind switch only those with switch=y or a length of SHORT_LINE_M or less,
    under kind bus every one, each standing for the bus it feeds. A line with second
    circuits is one candidate with the sum of their currents. Each: line, up, down, amps
    ({phase node: amps} at the head's step, from at: {line, lower case: {node: amps}}) and
    length (the length of the path from the source bus to down)."""
    found = []
    for ln in net["lines"]:
        low = ln["name"].lower()
        if (not ln["enabled"] or ln["phases"] != 3 or _level(net, ln) != "mv" or low in head_names
                or low in watched):
            continue
        if kind == "switch" and not (ln["switch"] or ln["length_m"] <= SHORT_LINE_M):
            continue
        way = orientation(net, ln)
        members = circuits(net, ln)
        if way is None or way[0] not in fed or members[0] is not ln:
            continue
        total = {p: sum(at.get(x["name"].lower(), {}).get(p, 0.0) for x in members) for p in (1, 2, 3)}
        found.append({"line": ln["name"], "up": way[0], "down": way[1], "amps": total,
                      "length": path_length_m(net, way[1]) or 0.0})
    return found


def new_feeder_choice(net, groups, line_rows, phase_amps, catalog, ng, limits, express, state, watched=()):
    """One new feeder, as ([item], [note]). The step applies to a head group that is
    over its limit while the catalog holds no larger code for its line, or that feeds a
    stuck line: a three-phase medium-voltage line longer than 1 m over its limit with no
    larger code of its phases, level and construction. With several such groups the one
    with the highest measure is taken. At the step of its largest phase current:
    1. What must be lost on phase p: the largest, over the head (when over) and the
       stuck lines, of the element's current on p less its limit percent of its normamps,
       floor 0.
    2. Candidates under open_point switch: the closed three-phase medium-voltage lines
       the head feeds with switch=y or a length of 1 m or less, the head lines and the
       lines a control watches left out (a line with second circuits is one candidate
       with the sum of their currents), that lie beyond every stuck line and whose
       current on every phase is at least what must be lost on it. With no candidate,
       the stuck line farthest from the source bus leaves the set and the search runs
       again, until candidates exist or the set is empty; an empty set with a head that
       is not over gives no candidate.
    3. The candidates whose largest phase current is at most sizing_percent of the
       normamps of the express LineCode; if none, those within head_limit_percent. The
       choice has the smallest max(largest phase of the old head after the transfer over
       its normamps, largest phase of the new head over its normamps); on a tie the
       shorter express line, then the name.
    Under switch a head without a choice is left out from then on (state no_feeder) and
    its stuck lines go to the reconductor step. Under switch_then_bus the search runs
    again over the three-phase medium-voltage buses the head feeds, each standing for
    the line that feeds it; if none passes step 3, the candidate of step 2 with the
    smallest max of step 3 is taken whatever the limits (the buses beyond the stuck
    lines when step 2 has none), and a later round may build another feeder. Under bus
    the candidates are the buses from the start.
    express: {linecode, normamps} of the head line of round 0, the code of every express
    line; when head 1 is a regulator, regulator_express under new_feeder_regulator copy
    or none, else None. The step never applies to any head when express is None, nor to
    a head on a regulator under new_feeder_regulator skip. Under copy and none a head on a
    regulator qualifies as a head line does, over its limit while the catalog holds no
    larger rating of its class (transformer_key), or feeding a stuck line; under copy a
    head regulator without a RegControl gives a note. A head regulator over its limit
    while the catalog holds a larger rating of its class, with no stuck line and
    regulator_rating not in ng["steps"], gives a note, once per circuit folder (state
    noted, the key of regulator_notes), also when the step returns no item.
    ASSUMPTION: the new feeder is one express line of the head's LineCode along the
    existing route from the substation bus to the open point, and it serves nothing on
    the way. A real route can be longer, and the voltage beyond the open point then
    lower."""
    notes = []
    head_names = {name.lower() for g in groups for name in g["lines"]}
    over_rows = lines_over(line_rows, limits["line_limit_percent"])
    stuck_rows = [r for r in over_rows if r["phases"] == 3 and r["level"] == "mv"
                  and r["line"].lower() not in head_names and not _larger_codes(catalog, r)]
    qualified = []
    for g in groups:
        # a head on a regulator gets no new feeder under new_feeder_regulator skip (express
        # is then None when head 1 is one); its stuck lines go to the reconductor step
        if express is None or (g.get("regulator") and ng.get("new_feeder_regulator", "skip") == "skip"):
            continue
        if any(name.lower() in state["no_feeder"] for name in g["lines"]):
            continue
        fed = _fed_by(net, g)
        if g.get("regulator"):
            tr = net["transformer_of"][g["lines"][0].lower()]
            larger = [e for e in catalog["transformers"].get(transformer_key(tr), [])
                      if e["kva"] > (tr["windings"][0][3] or 0.0)]
            head_over = g["percent"] > limits["head_limit_percent"] and not larger
        else:
            head_row = {"linecode": g["code"], "normamps": g["normamps"] / len(g["lines"]), "phases": 3, "level": "mv"}
            head_over = g["percent"] > limits["head_limit_percent"] and not _larger_codes(catalog, head_row)
        stuck = []
        for r in stuck_rows:
            ln = net["line_of"][r["line"].lower()]
            way = orientation(net, ln)
            if way is not None and way[0] in fed:
                stuck.append({"line": ln["name"], "down": way[1], "normamps": r["normamps"],
                              "far": path_length_m(net, way[1]) or 0.0})
        if head_over or stuck:
            qualified.append((g, head_over, stuck))
        elif g.get("regulator") and g["percent"] > limits["head_limit_percent"] \
                and "regulator_rating" not in ng["steps"] \
                and ("head", g["lines"][0].lower()) not in state.setdefault("noted", set()):
            # over its limit with a larger rating of its class, and no step acts on it
            state["noted"].add(("head", g["lines"][0].lower()))
            notes.append(f"head {g['k']} is the regulator {g['lines'][0]} at {g['percent']:.6g} percent, over "
                         f"head_limit_percent; the catalog holds a larger rating of its class {transformer_key(tr)} "
                         f"and regulator_rating is not in steps, so no new feeder is built and nothing is rebuilt "
                         f"at the head")
    if not qualified:
        return [], notes
    g, head_over, stuck = max(qualified, key=lambda t: (t[0]["percent"], -t[0]["k"]))
    at = phase_amps[g["k"]]
    fed = _fed_by(net, g)

    def amps_of(name):
        return {p: at.get(name.lower(), {}).get(p, 0.0) for p in (1, 2, 3)}

    def candidates(kind):
        return _open_points(net, fed, at, head_names, watched, kind)

    def search(kind):
        """(step 2 candidates, those beyond the stuck set, the stuck set left, need)."""
        pool, left = candidates(kind), sorted(stuck, key=lambda s: (-s["far"], s["line"]))
        while True:
            need = {p: 0.0 for p in (1, 2, 3)}
            if head_over:
                for p in need:
                    need[p] = max(need[p], g["amps"][p] - limits["head_limit_percent"] / 100.0 * g["normamps"])
            for s in left:
                a = amps_of(s["line"])
                for p in need:
                    need[p] = max(need[p], a[p] - limits["line_limit_percent"] / 100.0 * s["normamps"])
            below = [set(growth.subtree(net, s["down"])) for s in left]
            beyond = [c for c in pool if all(c["up"] in b for b in below)]
            found = [c for c in beyond if all(c["amps"][p] >= need[p] for p in need)]
            if found or not left:
                break
            left = left[1:]
        if not left and not head_over:
            found, beyond = [], []
        return found, beyond, left, need

    def score(c):
        return max(max(g["amps"][p] - c["amps"][p] for p in (1, 2, 3)) / g["normamps"],
                   max(c["amps"].values()) / express["normamps"])

    def pick(found, any_limit=False):
        for label, percent in (("sizing", ng["sizing_percent"]), ("limit", limits["head_limit_percent"])):
            kept = [c for c in found if max(c["amps"].values()) <= percent / 100.0 * express["normamps"]]
            if kept:
                return min(kept, key=lambda c: (score(c), c["length"], c["line"])), label
        if any_limit and found:
            return min(found, key=lambda c: (score(c), c["length"], c["line"])), "any"
        return None, ""

    choice = kind = label = None
    kinds = {"switch": ("switch",), "switch_then_bus": ("switch", "bus"), "bus": ("bus",)}[ng["open_point"]]
    for kind in kinds:
        found, beyond, left, need = search(kind)
        choice, label = pick(found)
        if choice is None and kind == "bus":
            choice, label = pick(found or beyond, any_limit=True)
        if choice is not None:
            break
    if choice is None:
        state["no_feeder"].update(name.lower() for name in g["lines"])
        notes.append(f"no {'switch' if kinds == ('switch',) else 'open point'} qualifies for head {g['k']} "
                     f"({g['lines'][0]})")
        return [], notes
    detail = {"head": g["k"], "step": g["step"], "head_amps": [round(g["amps"][p], 3) for p in (1, 2, 3)],
              "need": [round(need[p], 3) for p in (1, 2, 3)],
              "amps": [round(choice["amps"][p], 3) for p in (1, 2, 3)], "kind": kind, "set": label,
              "candidates": len(found), "stuck": [s["line"] for s in sorted(stuck, key=lambda s: s["line"])],
              "kept": [s["line"] for s in sorted(left, key=lambda s: s["line"])], "head_over": int(head_over)}
    item = {"step": "new_feeder", "_peak": max(g["amps"].values()),
            "_detail": ";".join(f"{k}={v}" for k, v in detail.items())}
    item.update({"open": choice["line"]} if kind == "switch" else {"cut_bus": choice["down"]})
    if g.get("regulator") and express.get("regulator") == "copy" and not express.get("regcontrol"):
        notes.append(f"head {g['k']}: the head regulator {express.get('head', '')} has no RegControl; the regulator "
                     f"copied for the new feeder has none")
    return [item], notes


def regulator_express(net, head_row, mode, text):
    """express of a circuit whose head 1 is a regulator, under new_feeder_regulator mode
    copy or none: {linecode, normamps, regulator (mode), head (the regulator's name),
    regcontrol (the name of the first RegControl that names it, None when none does)}.
    linecode: the LineCode, as written, of the enabled three-phase line whose upstream bus
    (orientation) is the regulator's winding-2 bus with the largest normamps, the first
    name on a tie. normamps: under copy that of head_row (the head 1 row of heads.csv;
    the copied regulator is the new head), under none that of the LineCode. head_row:
    planning_limits.head_rows; text: the .dss files of the circuit joined. None when head 1
    is no regulator, when no such line has a rated LineCode, or under copy when head_row
    has no normamps."""
    tr = net["transformer_of"].get(str(head_row["line"]).lower())
    if tr is None or not growth.is_regulator(tr):
        return None
    down, found = tr["windings"][1][1], []
    for ln in net["lines"]:
        code = net["linecodes"].get(ln["linecode"]) or {}
        way = orientation(net, ln)
        if ln["enabled"] and ln["phases"] == 3 and way is not None and way[0] == down and code.get("normamps"):
            found.append((-code["normamps"], ln["name"].lower(), ln))
    if not found:
        return None
    amps, _, ln = min(found, key=lambda t: t[:2])
    normamps = head_row["normamps"] if mode == "copy" else -amps
    if not normamps:
        return None
    regcontrol = next((rc["name"] for rc in growth.read_regcontrols({"all": text})
                       if rc["transformer"].lower() == tr["name"].lower()), None)
    return {"linecode": ln["text_code"], "normamps": normamps, "regulator": mode, "head": tr["name"],
            "regcontrol": regcontrol}


# ---------------------------------------------------------------------------
# Steps: rebuilt lines and service transformers
# ---------------------------------------------------------------------------
def _groups_of(rows, key):
    """{base name, lower case: [rows]} of the rows whose element is the base element or
    one of its second circuits or parallel units <base>_ng<j>, the base first."""
    names = {r[key].lower() for r in rows}
    out = {}
    for r in rows:
        low = r[key].lower()
        base = base_name(low)
        out.setdefault(base if base in names else low, []).append(r)
    for members in out.values():
        members.sort(key=lambda r: (r[key].lower() != base_name(r[key].lower()), r[key].lower()))
    return out


def item_bound(ng):
    """network_growth.max_item_count: the largest count of circuits or units one item may
    ask for, a whole number above 0, or None (the key empty or absent: no bound). Any
    other value raises NetworkGrowthError."""
    bound = ng.get("max_item_count")
    if bound is None:
        return None
    if isinstance(bound, bool) or not isinstance(bound, (int, float)) or bound != int(bound) or bound < 1:
        raise NetworkGrowthError(f"network_growth.max_item_count in growth.yaml is {bound!r}; expected a whole "
                                 f"number above 0, or null")
    return int(bound)


def _over_bound(kind, element, count, noun, bound, peak=None, unit="", step=None):
    """Raise NetworkGrowthError when count is above bound (None: no bound). The message
    names the element, the count, the bound, the peak and its step."""
    if bound is None or count <= bound:
        return
    cause = f"peak {peak:.6g} {unit} at step {step}" if peak is not None else "a planned item, no peak"
    raise NetworkGrowthError(f"{kind} {element} asks for {count} {noun}, above network_growth.max_item_count "
                             f"{bound} ({cause}); nothing is built in this round")


def bound_planned(items, bound):
    """The bound on the items of carry_forward and planned: a reconductor item with more
    circuits, or a service_transformer item with more units, than bound raises
    NetworkGrowthError."""
    for item in items:
        if item.get("step") == "reconductor":
            _over_bound("line", item.get("line"), int(item.get("circuits") or 0), "circuits", bound)
        elif item.get("step") == "service_transformer":
            _over_bound("transformer", item.get("transformer"), int(item.get("units") or 0), "units", bound)


def reconductor_items(net, groups, line_rows, catalog, ng, limits):
    """The lines to rebuild, as items {step, line, linecode, circuits}: every line over
    its limit and every head over its limit. For a line with peak current I (its largest
    phase, over all steps): among the catalog codes of its phases, level and
    construction with a larger normamps, the smallest whose normamps x sizing_percent /
    100 is at or above I; if none, the largest when I is within line_limit_percent of
    its normamps. The line keeps its length and buses. If no code passes (none is
    larger, none is large enough, or the construction is not shown): second circuits.
    The line takes the largest code available to it (its own when none is larger) and n
    circuits in all, n = ceil(I / (normamps x sizing_percent / 100)), the added ones
    named <line>_ng<j>. A line that already has second circuits is taken with them: I is
    the largest of their currents for the choice of a code, and their sum for n. An n
    above max_item_count (item_bound) raises NetworkGrowthError."""
    limit, sizing = limits["line_limit_percent"], ng["sizing_percent"] / 100.0
    over = {r["line"].lower() for r in lines_over(line_rows, limit)}
    for g in groups:
        if g["percent"] > limits["head_limit_percent"]:
            over.update(name.lower() for name in g["lines"])
    items = []
    for base, members in sorted(_groups_of([r for r in line_rows if r["enabled"]], "line").items()):
        row = members[0]
        if (not any(r["line"].lower() in over for r in members) or row["short"] or not row["normamps"]
                or any(r["peak_amps"] is None for r in members)):
            continue
        peak, total = max(r["peak_amps"] for r in members), sum(r["peak_amps"] for r in members)
        larger = _larger_codes(catalog, row)
        fits = [e for e in larger if e["normamps"] * sizing >= peak]
        if fits:
            code, circuits = fits[0], len(members)
        elif larger and peak <= limit / 100.0 * larger[-1]["normamps"]:
            code, circuits = larger[-1], len(members)
        else:
            code = larger[-1] if larger else {"linecode": net["line_of"][base]["text_code"], "normamps": row["normamps"]}
            circuits = max(len(members), int(math.ceil(total / (code["normamps"] * sizing))))
            _over_bound("line", row["line"], circuits, "circuits", item_bound(ng), peak, "A",
                        max(members, key=lambda r: r["peak_amps"]).get("peak_step"))
        if code["linecode"].lower() == row["linecode"] and circuits == len(members):
            continue
        items.append({"step": "reconductor", "line": row["line"], "linecode": code["linecode"], "circuits": circuits,
                      "_peak": peak, "_detail": f"circuits_before={len(members)};sum_amps={total:.6g}"})
    return items


def transformer_items(net, transformer_rows, catalog, ng, limits):
    """The service transformers to replace, as items {step, transformer, kva, units}:
    every transformer over its limit, every regulator (growth.is_regulator) left out. For
    a transformer with peak kVA S: among the catalog ratings of its phases and winding
    voltages above its kVA, the smallest with kVA x sizing_percent / 100 at or above S;
    if none, the largest when S is within transformer_limit_percent of it. If no rating
    passes: the largest rating available to it (its own when none is larger) and n units
    in all, n = ceil(S / (kVA x sizing_percent / 100)), the added ones named
    <transformer>_ng<j>. A transformer that already has parallel units is taken with
    them: S is the largest of their peaks for the choice of a rating, and their sum for
    n. An n above max_item_count (item_bound) raises NetworkGrowthError."""
    limit, sizing = limits["transformer_limit_percent"], ng["sizing_percent"] / 100.0
    over = {r["transformer"].lower() for r in transformers_over(transformer_rows, limit)}
    items = []
    rows = [r for r in transformer_rows if not growth.is_regulator(net["transformer_of"][r["transformer"].lower()])]
    for base, members in sorted(_groups_of(rows, "transformer").items()):
        row = members[0]
        if (not any(r["transformer"].lower() in over for r in members) or not row["kva"]
                or any(r["peak_kva"] is None for r in members)):
            continue
        peak, total = max(r["peak_kva"] for r in members), sum(r["peak_kva"] for r in members)
        larger = [e["kva"] for e in catalog["transformers"].get(transformer_key(net["transformer_of"][base]), [])
                  if e["kva"] > row["kva"]]
        fits = [k for k in larger if k * sizing >= peak]
        if fits:
            kva, units = fits[0], len(members)
        elif larger and peak <= limit / 100.0 * larger[-1]:
            kva, units = larger[-1], len(members)
        else:
            kva = larger[-1] if larger else row["kva"]
            units = max(len(members), int(math.ceil(total / (kva * sizing))))
            _over_bound("transformer", row["transformer"], units, "units", item_bound(ng), peak, "kVA",
                        max(members, key=lambda r: r["peak_kva"]).get("peak_step"))
        if kva == row["kva"] and units == len(members):
            continue
        items.append({"step": "service_transformer", "transformer": row["transformer"], "kva": kva, "units": units,
                      "_peak": peak, "_detail": f"units_before={len(members)};sum_kva={total:.6g}"})
    return items


def regulator_rating_items(net, groups, transformer_rows, catalog, ng, limits, state):
    """The SMART-DS regulators to replace by a larger rating, as ([items {step,
    transformer, kva}], [notes]). A candidate is a regulator (growth.is_regulator) that
    network growth did not build (is_regulator of its name false). It qualifies when its
    row of transformer_rows is over transformer_limit_percent, or when it is the element
    of a head group on a regulator whose measure is over head_limit_percent. For a
    regulator with peak kVA S (its row's peak_kva): among the catalog ratings of its
    class (transformer_key) above its own kVA, the smallest whose kVA x sizing_percent /
    100 is at or above S; if none, the largest when S is within transformer_limit_percent
    of it. The regulator keeps its name, its buses and its RegControl. If no rating
    passes, nothing is built, and a note names the regulator, its percent and its class,
    once per circuit folder (state noted).
    ASSUMPTION: a regulator is never paralleled, because two regulators in parallel need
    coordinated controls the release does not give."""
    limit, sizing = limits["transformer_limit_percent"], ng["sizing_percent"] / 100.0
    heads = {g["lines"][0].lower(): g["percent"] for g in groups
             if g.get("regulator") and g["percent"] > limits["head_limit_percent"]}
    items, notes, noted = [], [], state.setdefault("noted", set())
    for row in sorted(transformer_rows, key=lambda r: r["transformer"].lower()):
        low = row["transformer"].lower()
        tr = net["transformer_of"].get(low)
        if tr is None or not growth.is_regulator(tr) or is_regulator(tr["name"]) or not row["kva"] \
                or row["peak_kva"] is None:
            continue
        over = row["loading_percent"] is not None and row["loading_percent"] > limit
        if not over and low not in heads:
            continue
        peak = row["peak_kva"]
        larger = [e["kva"] for e in catalog["transformers"].get(transformer_key(tr), []) if e["kva"] > row["kva"]]
        fits = [k for k in larger if k * sizing >= peak]
        if fits:
            kva = fits[0]
        elif larger and peak <= limit / 100.0 * larger[-1]:
            kva = larger[-1]
        else:
            key = ("rating", low)
            if key not in noted:
                noted.add(key)
                percent, which = (row["loading_percent"], "transformer_limit_percent") if over else \
                    (heads[low], "head_limit_percent")
                notes.append(f"the regulator {row['transformer']} is at {percent:.6g} percent, over {which}; the "
                             f"catalog holds no larger rating of its class {transformer_key(tr)} that carries it, "
                             f"and a regulator is not paralleled")
            continue
        items.append({"step": "regulator_rating", "transformer": row["transformer"], "kva": kva, "_peak": peak,
                      "_detail": f"class={transformer_key(tr)}"})
    return items, notes


# ---------------------------------------------------------------------------
# The places the voltage steps answer
# ---------------------------------------------------------------------------
def customer_path(net, customer):
    """The medium-voltage lines from the source bus to customer (a base name of
    net["customers"]): to its service transformer primary, or to its own bus at medium
    voltage. None when it has no such path."""
    c = net["customers"].get(customer)
    bus = c["buses"][0] if c and c["buses"] else None
    while bus is not None and bus not in net["mv"]:
        step = net["parent"].get(bus)
        bus = step[2] if step else None
    return mv_path(net, bus) if bus is not None else None


def bus_voltages(line_rows, key="v_min_pu"):
    """{bus: lowest voltage over all steps, per unit} of the buses where an enabled
    medium-voltage line starts (its bus1), from the v_min_pu of planning_limits.line_rows;
    under key v_max_pu the highest. Empty when the rows hold no voltage."""
    out, pick = {}, (min if key == "v_min_pu" else max)
    for r in line_rows or ():
        v = r.get(key)
        if v is not None and r["enabled"]:
            out[r["bus1"]] = pick(v, out.get(r["bus1"], v))
    return out


def _end_voltage(volts, rows_by, ln, bus, key="v_min_pu"):
    """The lowest voltage at bus, an end of line ln (the highest under key v_max_pu, with
    volts read under the same key): that of bus when a monitored line starts there
    (bus_voltages), else that of terminal 1 of ln, its other end one span away. None
    without either."""
    if bus in volts:
        return volts[bus]
    return (rows_by.get(ln["name"].lower()) or {}).get(key)


def tap_holders(taps):
    """The regulators, lower case, that spent a step at their highest tap (taps: the rows
    of planning_limits.regulator_rows). At full boost a regulator passes a higher input
    voltage on to what it feeds; below it, it takes the gain back."""
    return {r["regulator"].lower() for r in taps or () if r["steps_at_high"]}


def voltage_points(net, under, line_rows, taps, low, over=None):
    """The places the voltage steps answer, customers first, each list by name:
    - every customer under the band (under: {customer: lowest voltage}) or above it
      (over: {customer: highest voltage}, customers_over) with a medium-voltage path of
      at least one line (customer_path);
    - every regulator that spent a step at its highest tap (tap_holders) and whose
      first-winding bus has such a path (mv_path): it has no reserve, and the voltage
      that reaches it is too low for its range.
    Each point: name, kind (customer or regulator), bus (a customer's first bus, a
    regulator's first-winding bus), path (its medium-voltage lines, source side first),
    under (False for a customer that is only above the band, which the regulator step
    alone answers), high (the highest voltage of a customer above the band, else None),
    value (the customer's lowest voltage, or its highest when it is only above the band;
    the regulator's lowest input voltage), mv (the
    lowest voltage at the medium-voltage end of its path, _end_voltage; None when the
    rows hold no voltage) and side: lv for a customer that loses more voltage behind its
    service transformer (mv less its lowest voltage) than on the way to it (the lowest
    voltage at the source bus less mv), and whose medium-voltage end is at or above low,
    the low value of the band; mv for every other point.
    ASSUMPTION: a customer under the band is answered on the side that loses more
    voltage, and on the medium-voltage side whenever the medium-voltage end of its path
    is itself under the band. A utility that allots a fixed share of the band to the
    service transformer and the secondary would draw the line elsewhere, and call the
    medium-voltage steps for other customers."""
    rows_by = {r["line"].lower(): r for r in line_rows or ()}
    volts = bus_voltages(line_rows)
    source = volts.get(net["source"])
    points, over = [], (over or {})
    for customer in sorted(set(under) | set(over)):
        path = customer_path(net, customer)
        way = orientation(net, path[-1]) if path else None
        if way is None:
            continue
        mv = _end_voltage(volts, rows_by, path[-1], way[1])
        low_side = customer in under
        behind = (low_side and mv is not None and source is not None and mv >= low
                  and mv - under[customer] > source - mv)
        points.append({"name": customer, "kind": "customer", "bus": net["customers"][customer]["buses"][0],
                       "path": path, "under": low_side, "high": over.get(customer),
                       "value": under[customer] if low_side else over[customer], "mv": mv,
                       "side": "lv" if behind else "mv"})
    for name in sorted(tap_holders(taps)):
        tr = net["transformer_of"].get(name)
        bus = tr["windings"][0][1] if tr is not None and tr["windings"] else None
        path = mv_path(net, bus) if bus is not None else None
        if not path:
            continue
        mv = _end_voltage(volts, rows_by, path[-1], bus)
        points.append({"name": tr["name"], "kind": "regulator", "bus": bus, "path": path, "under": True,
                       "high": None, "value": mv, "mv": mv, "side": "mv"})
    return points


def _count_text(points):
    """'<n> customers under the band' and, when there are any, '<k> above it' and '<m>
    regulators at their highest tap', for a note."""
    customers = sum(1 for p in points if p["kind"] == "customer" and p["under"])
    above = sum(1 for p in points if p["kind"] == "customer" and p["high"] is not None)
    regulators = sum(1 for p in points if p["kind"] == "regulator")
    return " and ".join([f"{customers} customers under the band"] + ([f"{above} above it"] if above else [])
                        + ([f"{regulators} regulators at their highest tap"] if regulators else []))


# ---------------------------------------------------------------------------
# Step: a line voltage regulator
# ---------------------------------------------------------------------------
def regulator_units(ng, kv):
    """(class kV, [load amps, ascending]) of the catalogue units a line regulator with
    windings of kv (kV to ground) may take: the class of network_growth.regulator_units
    with the lowest kv at or above kv / (1 + REGULATOR_TOLERANCE). (None, []) when no
    class is high enough. None when ng is None or the key is null or absent: no
    catalogue, and a regulator takes the ampacity of its line. Any other value raises
    NetworkGrowthError.
    ASSUMPTION: a winding voltage up to 1 percent above the voltage of a class is of
    that class (25 kV / sqrt(3) is 14.43 kV, against the 14.4 kV class of 24.94 kV
    circuits). A wider margin would put a circuit on units rated below its voltage."""
    units = (ng or {}).get("regulator_units")
    if units is None:
        return None
    ok = isinstance(units, list) and all(
        isinstance(u, dict) and set(u) == {"kv", "amps"} and isinstance(u["kv"], (int, float))
        and not isinstance(u["kv"], bool) and u["kv"] > 0 and isinstance(u["amps"], list) and u["amps"]
        and all(isinstance(a, (int, float)) and not isinstance(a, bool) and a > 0 for a in u["amps"]) for u in units)
    if not ok:
        raise NetworkGrowthError(f"network_growth.regulator_units in growth.yaml is {units!r}; expected null or a "
                                 f"list of {{kv: a number above 0, amps: a list of numbers above 0}}")
    for u in sorted(units, key=lambda u: u["kv"]):
        if u["kv"] * (1.0 + REGULATOR_TOLERANCE) >= kv:
            return float(u["kv"]), sorted(float(a) for a in u["amps"])
    return None, []


def _regulator_amps(net, ln, way):
    """The amps a line regulator on ln, the first circuit of its branch, stands for: the
    summed normamps of the circuits of the branch; on a line of SHORT_LINE_M or less (a
    switch, fuse or recloser) the largest of that sum and, for each branch at either end
    bus, the summed normamps of its medium-voltage lines longer than SHORT_LINE_M."""
    amps = sum((net["linecodes"].get(m["linecode"]) or {}).get("normamps") or 0.0 for m in circuits(net, ln))
    if ln["length_m"] <= SHORT_LINE_M:
        pair = {ln["b1"], ln["b2"]}
        branches = {}
        for x in net["lines"]:
            ends = frozenset((x["b1"], x["b2"]))
            if (x["enabled"] and ends != pair and ends & set(way) and x["length_m"] > SHORT_LINE_M
                    and _level(net, x) == "mv"):
                branches[ends] = branches.get(ends, 0.0) + \
                    ((net["linecodes"].get(x["linecode"]) or {}).get("normamps") or 0.0)
        amps = max([amps] + list(branches.values()))
    return amps


def regulator_unit(ng, amps, kv):
    """(amps of the unit, class kV) for a line regulator that stands for amps
    (_regulator_amps) with windings of kv: the smallest unit of its class
    (regulator_units) at or above amps, else the largest. (amps, None) without a
    catalogue; (None, None) when the catalogue holds no class for kv."""
    units = regulator_units(ng, kv)
    if units is None:
        return amps, None
    cls, ratings = units
    if not ratings:
        return None, None
    return next((a for a in ratings if a >= amps), ratings[-1]), cls


def _regulator_ptratio(reg, kv):
    """The ptratio of a line regulator with windings of kv: that of the substation
    RegControl reg when it is within REGULATOR_TOLERANCE of kv x VOLTS_PER_KV /
    PT_BASE_VOLTS, else that value."""
    own = kv * VOLTS_PER_KV / PT_BASE_VOLTS
    return reg["ptratio"] if abs(reg["ptratio"] / own - 1.0) <= REGULATOR_TOLERANCE else own


# ASSUMPTION: the notes of the regulator step name the three largest groups of customers it
# tested and count the others. More notes make the rounds table hard to read; the reason
# of every customer is in state["why"].
REGULATOR_NOTE_GROUPS = 3


def _regulator_line(net, g, ln, cluster, rows_by, volts, holders, substation, ng):
    """(item, reason, kind) for a line regulator on ln for cluster, points of head group
    g that all lie behind ln (the rules are in regulator_choice). item is None with the
    reason the line does not qualify and its kind: place (rule 1, or a line without a
    rating), between (rule 2), class (no class of units for the voltage), current (rule
    3) or voltage (rules 4 and 5)."""
    base = circuits(net, ln)[0]
    up, down = orientation(net, base)
    feed = net["parent"].get(up)
    if up == net["source"]:
        return None, f"{base['name']} starts at the source bus, which the substation regulates", "place"
    if _REG_BUS.search(up) or (feed is not None and feed[0] == "transformer" and growth.is_regulator(feed[1])):
        name = feed[1]["name"] if feed is not None and feed[0] == "transformer" else up
        return None, f"{base['name']} starts at the bus of the regulator {name}", "place"
    behind = {}
    for p in cluster:
        bus, met = p["bus"], None
        while bus != down:
            kind, element, bus = net["parent"][bus]
            if kind == "transformer" and growth.is_regulator(element) and element["name"].lower() not in holders:
                met = element["name"]
        if met is not None:
            behind.setdefault(met, []).append(p)
    if behind:
        reg = next(iter(behind))
        return None, (f"no line regulator on {base['name']}, since the regulator {reg} sits between that line and "
                      f"{len(behind[reg])} of the customers under the band"), "between"
    kv = net["base_kv"] / math.sqrt(3.0) if net["base_kv"] else None
    amps = _regulator_amps(net, base, (up, down))
    if not kv or not amps:
        return None, f"{base['name']} has no rating, or the circuit has no base kV", "place"
    unit, cls = regulator_unit(ng, amps, kv)
    if unit is None:
        return None, f"regulator_units holds no class for windings of {kv:.6g} kV", "class"
    peaks = [(rows_by.get(m["name"].lower()) or {}).get("peak_amps") for m in circuits(net, base)]
    if unit < amps and peaks and all(x is not None for x in peaks) \
            and sum(peaks) > ng["sizing_percent"] / 100.0 * unit:
        return None, (f"{base['name']} carries {sum(peaks):.6g} A at its peak, above sizing_percent of the "
                      f"{unit:g} A of the largest unit of the {cls:g} kV class"), "current"
    reg = substation["regcontrol"]
    v_in = _end_voltage(volts, rows_by, base, up)
    if v_in is not None:
        edge = (reg["vreg"] - reg["band"] / 2.0) * _regulator_ptratio(reg, kv) / (kv * VOLTS_PER_KV)
        if v_in * (TAP_MAX_DEFAULT - REGULATOR_RESERVE_TAPS * REGULATOR_TAP_STEP) < edge:
            return None, (f"{base['name']} has {v_in:.4f} pu at its lowest, and a regulator there reaches "
                          f"{edge:.4f} pu, the low edge of its band, with fewer than {REGULATOR_RESERVE_TAPS} taps "
                          f"of reserve"), "voltage"
    above = [p for p in cluster if p["high"] is not None]
    if above:
        # a regulator for customers above the band has to lower the voltage that reaches it
        top = (reg["vreg"] + reg["band"] / 2.0) * _regulator_ptratio(reg, kv) / (kv * VOLTS_PER_KV)
        v_high = _end_voltage(bus_voltages(rows_by.values(), "v_max_pu"), rows_by, base, up, "v_max_pu")
        if v_high is not None and v_high <= top and len(above) == len(cluster):
            return None, (f"{base['name']} has {v_high:.4f} pu at its highest, within the band of a regulator "
                          f"there, so the rise is behind it"), "voltage"
        if v_high is not None and v_high * (TAP_MIN_DEFAULT + REGULATOR_RESERVE_TAPS * REGULATOR_TAP_STEP) > top:
            return None, (f"{base['name']} has {v_high:.4f} pu at its highest, and a regulator there reaches "
                          f"{top:.4f} pu, the high edge of its band, with fewer than {REGULATOR_RESERVE_TAPS} taps "
                          f"of reserve"), "voltage"
    customers = sum(1 for p in cluster if p["kind"] == "customer" and p["under"])
    regulators = sum(1 for p in cluster if p["kind"] == "regulator")
    values = [p["value"] for p in cluster if p["under"] and p["value"] is not None] or [p["high"] for p in above]
    detail = f"head {g['k']};customers={customers}"
    if above:
        detail += f";customers_above={len(above)}"
    if regulators:
        detail += f";regulators_at_highest_tap={regulators}"
    return {"step": "regulator", "line": base["name"], "_peak": min(values) if values else "",
            "_detail": detail}, "", ""


def regulator_choice(net, groups, under, substation, line_rows=None, taps=None, ng=None, low=None, why=None,
                     deep=False, over=None):
    """One line regulator, as ([item], [note]). The regulator is built at the upstream
    end of its line: a new bus, the upstream end of the line and of its second circuits
    moved to it, and per phase one single-phase two-winding transformer
    (_apply_regulator). A line with second circuits is named by the line they were added
    to, and the regulator takes them all.
    The step answers the points on the medium-voltage side (voltage_points with under,
    over, line_rows, taps and low; without low every customer under the band is on that
    side): the customers under the band that lose more voltage before their service
    transformer than behind it, the customers above the band, and the regulators at their
    highest tap. Per head group, the points it feeds; the group with the most is taken
    first, the first head on a tie. The points of a head are tested as groups, the
    largest first, then the first name: all of them, then the points behind each branch
    where their paths part, and so on down the tree. For a group, the lines on the path
    of every one of its points (customer_path) are tested from the deepest to the head,
    and the first that qualifies takes the regulator. A line does not qualify
    1. when it starts at the source bus, or at the bus of a regulator (one network growth
       built, or growth.is_regulator);
    2. when a regulator that is not at its highest tap (tap_holders) sits between the
       line and a point of the group: that regulator takes the gain back. The walk from
       each point's bus up to the downstream bus of the line meets it. No line above
       qualifies for that group either;
    3. when the largest unit of its class (regulator_unit) is rated below the ampacity
       the regulator stands for (_regulator_amps) and the summed peak current of the
       line's circuits is above sizing_percent of that unit (line_rows; not tested
       without ng or without a peak);
    4. when the lowest voltage at its upstream end (_end_voltage), times TAP_MAX_DEFAULT
       less REGULATOR_RESERVE_TAPS tap steps, is below the low edge of the band of the
       substation RegControl, (vreg - band / 2) x ptratio / the winding volts: the
       regulator would have too little reserve (not tested when the rows hold no voltage);
    5. for a group that holds customers above the band, when the highest voltage at its
       upstream end, times TAP_MIN_DEFAULT plus REGULATOR_RESERVE_TAPS tap steps, is
       above the high edge of that band, (vreg + band / 2) x ptratio / the winding volts;
       and, for a group of such customers alone, when that highest voltage is within the
       high edge, since the regulator would not lower it.
    A group that got no regulator because of 3, 4 or 5 is not divided: lines that carry
    too much current, or too low a voltage, for a regulator are answered upstream, by the
    steps that move load. Under deep such a group is divided as well; next_step asks for
    it when no step applies. A substation folder without a RegControl makes the step not
    apply. The notes name, for the REGULATOR_NOTE_GROUPS largest groups that got no
    regulator, the deepest line tested and why it does not qualify, and count the other
    groups. why, when given, takes {point name: the reason of the smallest group it was
    tested in}."""
    points = voltage_points(net, under, line_rows, taps, float("inf") if low is None else low, over)
    if not points:
        return [], []
    if not substation.get("regcontrol"):
        return [], ["no regulator: the substation folder holds no RegControl"]
    why = {} if why is None else why
    mv_points = [p for p in points if p["side"] == "mv"]
    if not mv_points:
        note = (f"no line regulator: the {len(points)} customers under the band lose more voltage behind their "
                f"service transformer than on the way to it")
        why.update({p["name"]: note for p in points})
        return [], [note]
    rows_by = {r["line"].lower(): r for r in line_rows or ()}
    volts, holders = bus_voltages(line_rows), tap_holders(taps)
    counted = []
    for g in groups:
        fed = _fed_by(net, g)
        pts = [p for p in mv_points if (orientation(net, p["path"][0]) or (None, None))[1] in fed]
        if pts:
            counted.append((g, pts))
    notes = []
    for g, pts in sorted(counted, key=lambda t: (-len(t[1]), t[0]["k"])):
        queue, failed = [pts], []
        while queue:
            queue.sort(key=lambda c: (-len(c), min(p["name"] for p in c)))
            cluster = queue.pop(0)
            names = [[ln["name"] for ln in p["path"]] for p in cluster]
            n = 0
            while n < min(len(x) for x in names) and all(x[n] == names[0][n] for x in names):
                n += 1
            first, kinds = "", set()
            for ln in reversed(cluster[0]["path"][:n]):
                item, reason, kind = _regulator_line(net, g, ln, cluster, rows_by, volts, holders, substation, ng)
                if item is not None:
                    more = len(failed) - REGULATOR_NOTE_GROUPS
                    return [item], notes + failed[:REGULATOR_NOTE_GROUPS] + (
                        [f"head {g['k']}: {more} more groups of customers got no line regulator"] if more > 0 else [])
                first = first or reason
                kinds.add(kind)
                if kind in ("between", "class"):
                    break
            text = f"head {g['k']}: no line regulator for {_count_text(cluster)}: {first or 'no line on their path'}"
            if first.startswith("no line regulator on"):  # the note of a regulator in between, as before
                text = f"head {g['k']}: {first}"
            failed.append(text)
            why.update({p["name"]: text for p in cluster})
            parts = {}
            for p in cluster:
                if len(p["path"]) > n:
                    parts.setdefault(p["path"][n]["name"], []).append(p)
            # a group whose lines carry too much current, or too low a voltage, for a
            # regulator is answered upstream, by the steps that move load; its parts are
            # tested only under deep
            if (deep or not kinds & {"current", "voltage"}) and parts and (
                    len(parts) > 1 or sum(len(v) for v in parts.values()) < len(cluster)):
                queue.extend(parts.values())
        more = len(failed) - REGULATOR_NOTE_GROUPS
        notes.extend(failed[:REGULATOR_NOTE_GROUPS] + (
            [f"head {g['k']}: {more} more groups of customers got no line regulator"] if more > 0 else []))
    return [], notes


# ---------------------------------------------------------------------------
# Steps: lines rebuilt for voltage
# ---------------------------------------------------------------------------
def _z_per_m(code):
    """The magnitude of the positive-sequence impedance, ohm per metre, of a LineCode
    record of growth.read_linecodes (its z1 over the metres of its length unit, as
    growth.path_impedance reads it). None without a record or a z1."""
    if not code or code.get("z1") is None:
        return None
    return abs(code["z1"]) / growth.UNIT_M.get(code["units"], 1.0)


def _service_lines(net, bus):
    """(the low-voltage lines from bus up to its service transformer, the customer's side
    first; the volts to ground of the transformer winding on that side: its kV x
    VOLTS_PER_KV, over sqrt(3) for a three-phase transformer). ([], None) for a bus at
    medium voltage or without a service transformer above it."""
    lines = []
    while bus not in net["mv"]:
        step = net["parent"].get(bus)
        if step is None:
            return [], None
        kind, element, up = step
        if kind == "line":
            lines.append(element)
        elif not growth.is_regulator(element):
            kv = next((w[2] for w in element["windings"] if w[1] == bus), None)
            if not kv:
                return [], None
            return lines, kv * VOLTS_PER_KV / (math.sqrt(3.0) if element["phases"] == 3 else 1.0)
        bus = up
    return [], None


def _lines_for_voltage(net, cases, line_rows, catalog, ng, label, side, why):
    """The rule of voltage_reconductor_items and voltage_secondary_items, as (items,
    notes). cases: [(point, what it lacks in per unit, its lines, the volts to ground of
    those lines)]; label: the step, for the notes; side: medium or low, the level whose
    lines the step rebuilds, low also allowing second circuits.
    Lines of SHORT_LINE_M or less, lines without a peak current and lines whose LineCode
    gives no impedance are left out. A line with second circuits is taken with them. What
    a line can take, one after the other:
    1. the catalog code of its phases, level and construction with the lowest
       positive-sequence impedance magnitude (_z_per_m), among those with at least its
       normamps and a lower impedance than its own (the smaller normamps, then the name,
       on a tie);
    2. under side low, one more circuit of its code at a time, up to max_item_count
       circuits in all (item_bound).
    The gain of each is estimated in per unit: the summed peak current of the line's
    circuits x the fall of the impedance of the branch (ohm per metre x length over the
    count of circuits) over the volts to ground of the line. The arithmetic multiplies
    magnitudes; the solve that follows gives the result.
    A customer whose lines, with everything they can take, gain less than it lacks is
    left out: nothing is built that the estimate does not show to close the gap. One note
    counts such customers and gives the values of the lowest, and why takes {customer:
    reason}. For the others: until every one is covered, the line with the largest next
    gain per metre among the lines of the customers not yet covered takes it (the first
    name on a tie), and the gain comes off what every customer behind that line lacks."""
    rows_by = {r["line"].lower(): r for r in line_rows or ()}
    bound = item_bound(ng)
    more = side == "low"
    lines, plans = {}, []

    def line_record(ln, volts):
        base = circuits(net, ln)[0]
        key = base["name"].lower()
        if key in lines:
            return key if lines[key] is not None else None
        lines[key] = None
        members = circuits(net, base)
        peaks = [(rows_by.get(m["name"].lower()) or {}).get("peak_amps") for m in members]
        own = net["linecodes"].get(base["linecode"]) or {}
        z = _z_per_m(own)
        if base["length_m"] <= SHORT_LINE_M or z is None or not volts or any(x is None for x in peaks):
            return None
        better = []
        if construction(base["linecode"]) and own.get("normamps"):
            for e in catalog["lines"].get(line_key(base["phases"], _level(net, base), base["linecode"]), []):
                ze = _z_per_m(growth.read_linecodes(e["statement"]).get(e["linecode"].lower()))
                if e["normamps"] >= own["normamps"] and ze is not None and ze < z:
                    better.append((ze, e["normamps"], e["linecode"].lower(), e["linecode"]))
        lines[key] = {"base": base, "scale": sum(peaks) * base["length_m"] / volts, "amps": sum(peaks), "z": z,
                      "n": len(members), "n0": len(members), "code": base["text_code"],
                      "swap": min(better) if better else None, "gain": 0.0, "plans": []}
        return key

    def next_gain(rec):
        """(gain in per unit, new z, new n, new code) of what the line takes next."""
        if rec["swap"] is not None:
            return rec["scale"] * (rec["z"] - rec["swap"][0]) / rec["n"], rec["swap"][0], rec["n"], rec["swap"][3]
        if more and (bound is None or rec["n"] + 1 <= bound):
            return (rec["scale"] * rec["z"] * (1.0 / rec["n"] - 1.0 / (rec["n"] + 1)), rec["z"], rec["n"] + 1,
                    rec["code"])
        return None

    def reach(rec):
        """Everything the line can still gain, per unit."""
        z = rec["swap"][0] if rec["swap"] is not None else rec["z"]
        if more:  # circuits up to the bound; without a bound the whole drop
            last = 0.0 if bound is None else z / max(bound, rec["n"])
        else:
            last = z / rec["n"]
        return rec["scale"] * (rec["z"] / rec["n"] - last)

    for point, lack, path, volts in cases:
        keys = [k for k in (line_record(ln, volts) for ln in path) if k is not None]
        plans.append({"point": point, "lack": lack, "keys": list(dict.fromkeys(keys))})
    notes, covered, left_out = [], [], []
    for plan in plans:
        plan["reach"] = sum(reach(lines[k]) for k in plan["keys"])
        (covered if plan["reach"] >= plan["lack"] else left_out).append(plan)
    for plan in left_out:
        why[plan["point"]["name"]] = (f"{label}: the {side}-voltage lines of its path gain {plan['reach']:.4f} pu of "
                                      f"the {plan['lack']:.4f} pu it lacks")
    if left_out:
        worst = min(left_out, key=lambda t: (t["point"]["value"], t["point"]["name"]))
        notes.append(f"{label}: {len(left_out)} customers under the band are not covered; for the lowest, "
                     f"{worst['point']['name']} at {worst['point']['value']:.4f} pu, the {side}-voltage lines of its "
                     f"path gain {worst['reach']:.4f} pu of the {worst['lack']:.4f} pu it lacks")
    for plan in covered:
        for k in plan["keys"]:
            lines[k]["plans"].append(plan)
    while True:
        best = None
        for k in sorted({k for plan in covered if plan["lack"] > 0 for k in plan["keys"]}):
            step = next_gain(lines[k])
            if step is not None and step[0] > 0:
                rate = step[0] / lines[k]["base"]["length_m"]
                if best is None or rate > best[0]:
                    best = (rate, k, step)
        if best is None:
            break
        _, k, (gain, z, n, code) = best
        rec = lines[k]
        rec.update({"z": z, "n": n, "code": code, "swap": None, "gain": rec["gain"] + gain})
        for plan in rec["plans"]:
            plan["lack"] -= gain
    items = []
    for k in sorted(lines):
        rec = lines[k]
        if rec is not None and rec["gain"] > 0:
            items.append({"step": "reconductor", "line": rec["base"]["name"], "linecode": rec["code"],
                          "circuits": rec["n"], "_peak": rec["amps"],
                          "_detail": f"for voltage;circuits_before={rec['n0']};gain_pu={rec['gain']:.6g}"})
    return items, notes


def voltage_reconductor_items(net, points, line_rows, catalog, ng, low, why=None):
    """The medium-voltage lines to rebuild for voltage, as ([reconductor items], [notes]).
    The step answers the customers of points on the medium-voltage side (voltage_points):
    each lacks low less the lowest voltage at the medium-voltage end of its path, and its
    lines are the medium-voltage lines of that path. A line takes the catalog code of its
    class with the lowest impedance and keeps its count of circuits; the rule is
    _lines_for_voltage with side medium.
    ASSUMPTION: a second circuit for voltage is built on low-voltage lines only
    (voltage_secondary_items). A second circuit along a medium-voltage path is a new
    circuit, which the step voltage_feeder builds from the substation; allowing it here
    would double a trunk span by span."""
    kv = net["base_kv"] / math.sqrt(3.0) if net["base_kv"] else None
    cases = [(p, low - p["mv"], p["path"], kv * VOLTS_PER_KV if kv else None) for p in points
             if p["kind"] == "customer" and p["under"] and p["side"] == "mv" and p["mv"] is not None
             and p["mv"] < low]
    return _lines_for_voltage(net, cases, line_rows, catalog, ng, "voltage_reconductor", "medium",
                              {} if why is None else why)


def voltage_secondary_items(net, points, line_rows, catalog, ng, low, why=None):
    """The low-voltage lines to rebuild for voltage, as ([reconductor items], [notes]).
    The step answers every customer of points (voltage_points), on either side: each
    lacks low less its lowest voltage, and its lines are the low-voltage lines from its
    service transformer to its bus (_service_lines). A line takes the catalog code of its
    class with the lowest impedance, then second circuits; the rule is _lines_for_voltage
    with side low. The step is the last of the order: the steps before it move the
    voltage that reaches a service transformer."""
    cases = []
    for p in points:
        if p["kind"] == "customer" and p["under"]:
            path, volts = _service_lines(net, p["bus"])
            if path:
                cases.append((p, low - p["value"], path, volts))
    return _lines_for_voltage(net, cases, line_rows, catalog, ng, "voltage_secondary", "low",
                              {} if why is None else why)


# ---------------------------------------------------------------------------
# Step: a new feeder for voltage
# ---------------------------------------------------------------------------
def voltage_feeder_choice(net, groups, points, line_rows, phase_amps, ng, limits, express, watched=(), why=None):
    """One new feeder called by voltage, as ([item], [note]): a new_feeder item, built as
    every new feeder is (_apply_new_feeder). The step answers the points on the
    medium-voltage side (voltage_points). Per head group, the points it feeds; the group
    with the most is taken first, the first head on a tie. A head on a regulator is left
    out under new_feeder_regulator skip, and every head when express is None. At the step
    of the head's largest phase current:
    1. Candidates: the open points of new_feeder_choice under open_point (_open_points),
       switch before bus under switch_then_bus, that carry current.
    2. The estimate of the voltage at the open point once the express line feeds it: the
       lowest voltage at the source bus (bus_voltages), less the candidate's largest
       phase current x the positive-sequence impedance magnitude of the express LineCode
       (_z_per_m) x the length of the express line, over the circuit's base kV / sqrt(3) x
       VOLTS_PER_KV. A candidate stays when at least one of the head's points lies behind
       it and the estimate is above the lowest voltage the open point has now
       (_end_voltage): the transfer has to move a point, and must not lower the voltage
       of what it moves. The arithmetic multiplies magnitudes; the solve that follows
       gives the result.
    3. Of those, the candidates whose largest phase current is at most sizing_percent of
       the normamps of the express LineCode; if none, those within head_limit_percent.
       The choice moves the most points; on a tie it has the smallest max(largest phase
       of the old head after the transfer over its normamps, largest phase of the new
       head over its normamps), as in new_feeder_choice, then the shorter express line,
       then the name.
    A head without a choice gets a note, and the next head is tried. why, when given,
    takes {point name: that note}.
    ASSUMPTION: among the open points that raise the voltage of what they move, the one
    that moves the most customers under the band and regulators at their highest tap is
    taken. A choice by the largest estimated gain would favour short express lines to
    small groups."""
    notes, why = [], ({} if why is None else why)
    pts = [p for p in points if p["side"] == "mv" and p["under"]]
    if not pts:
        return [], notes
    rows_by = {r["line"].lower(): r for r in line_rows or ()}
    volts = bus_voltages(line_rows)
    kv = net["base_kv"] / math.sqrt(3.0) if net["base_kv"] else None
    z = _z_per_m(net["linecodes"].get(str((express or {}).get("linecode", "")).lower()))
    source = volts.get(net["source"])
    if express is None or z is None or not kv or source is None:
        note = ("no new feeder for voltage: " + (
            "no express LineCode on this circuit" if express is None else
            "the express LineCode gives no impedance, the circuit no base kV or the source bus no voltage"))
        why.update({p["name"]: note for p in pts})
        return [], [note]
    head_names = {name.lower() for g in groups for name in g["lines"]}
    counted = []
    for g in groups:
        fed = _fed_by(net, g)
        mine = [p for p in pts if (orientation(net, p["path"][0]) or (None, None))[1] in fed]
        if mine:
            counted.append((g, fed, mine))
    kinds = {"switch": ("switch",), "switch_then_bus": ("switch", "bus"), "bus": ("bus",)}[ng["open_point"]]
    for g, fed, mine in sorted(counted, key=lambda t: (-len(t[2]), t[0]["k"])):
        if g.get("regulator") and ng.get("new_feeder_regulator", "skip") == "skip":
            note = (f"head {g['k']}: no new feeder for voltage, since the head is the regulator {g['lines'][0]} and "
                    f"new_feeder_regulator is skip")
            notes.append(note)
            why.update({p["name"]: note for p in mine})
            continue
        at = phase_amps[g["k"]]

        def score(c):
            return max(max(g["amps"][p] - c["amps"][p] for p in (1, 2, 3)) / g["normamps"],
                       max(c["amps"].values()) / express["normamps"])

        choice = kind = label = None
        tested = raised = 0
        for kind in kinds:
            kept = []
            for c in _open_points(net, fed, at, head_names, watched, kind):
                peak = max(c["amps"].values())
                if peak <= 0:
                    continue
                tested += 1
                estimate = source - peak * z * c["length"] / (kv * VOLTS_PER_KV)
                now = _end_voltage(volts, rows_by, net["line_of"][c["line"].lower()], c["down"])
                below = set(growth.subtree(net, c["down"]))
                moved = sum(1 for p in mine if p["bus"] in below)
                if now is not None and estimate > now and moved:
                    kept.append(dict(c, estimate=estimate, now=now, moved=moved))
            raised += len(kept)
            for label, percent in (("sizing", ng["sizing_percent"]), ("limit", limits["head_limit_percent"])):
                fits = [c for c in kept if max(c["amps"].values()) <= percent / 100.0 * express["normamps"]]
                if fits:
                    choice = min(fits, key=lambda c: (-c["moved"], score(c), c["length"], c["line"]))
                    break
            if choice is not None:
                break
        if choice is None:
            note = (f"head {g['k']}: no new feeder for voltage for {_count_text(mine)}: of {tested} open points, "
                    f"{raised} hold such a point and would have a higher voltage behind an express line, and none "
                    f"of those is within head_limit_percent of the express LineCode")
            notes.append(note)
            why.update({p["name"]: note for p in mine})
            continue
        detail = {"for": "voltage", "head": g["k"], "step": g["step"],
                  "amps": [round(choice["amps"][p], 3) for p in (1, 2, 3)], "kind": kind, "set": label,
                  "estimate_pu": round(choice["estimate"], 4), "now_pu": round(choice["now"], 4),
                  "candidates": tested, "points": len(mine), "moved": choice["moved"]}
        item = {"step": "new_feeder", "_peak": max(g["amps"].values()),
                "_detail": ";".join(f"{k}={v}" for k, v in detail.items())}
        item.update({"open": choice["line"]} if kind == "switch" else {"cut_bus": choice["down"]})
        return [item], notes
    return [], notes


# ---------------------------------------------------------------------------
# The order of the steps
# ---------------------------------------------------------------------------
def new_state():
    """What one circuit folder remembers across its rounds: rebalanced (the rebalancing
    ran), no_feeder (the head lines, lower case, without an open point), noted (the
    pairs (head or transformer, regulator name in lower case) whose note
    regulator_notes has given), and from the last next_step: notes ({step: the notes it
    gave}) and why ({customer or regulator: [the reason of each voltage step that built
    nothing for it]})."""
    return {"rebalanced": False, "no_feeder": set(), "noted": set(), "notes": {}, "why": {}}


def regulator_notes(net, groups, transformer_rows, limits, state, ng=None):
    """The notes on regulators over their limit, each once per circuit folder (state
    noted). A head group on a regulator over head_limit_percent, when no step of ng can
    act on it: new_feeder is not in ng["steps"] or new_feeder_regulator is skip, and
    regulator_rating is not in ng["steps"]. A regulator over transformer_limit_percent
    that network growth built, or any regulator when regulator_rating is not in
    ng["steps"]. ng None gives the notes of a run without either step."""
    steps = (ng or {}).get("steps", ())
    rating = "regulator_rating" in steps
    feeder = "new_feeder" in steps and (ng or {}).get("new_feeder_regulator", "skip") != "skip"
    notes, noted = [], state.setdefault("noted", set())
    for g in groups:
        key = ("head", g["lines"][0].lower())
        if g.get("regulator") and g["percent"] > limits["head_limit_percent"] and not (feeder or rating) \
                and key not in noted:
            noted.add(key)
            notes.append(f"head {g['k']} is the regulator {g['lines'][0]} at {g['percent']:.6g} percent, over "
                         f"head_limit_percent; no new feeder is built and nothing is rebuilt at the head")
    for r in transformers_over(transformer_rows, limits["transformer_limit_percent"]):
        key = ("transformer", r["transformer"].lower())
        tr = net["transformer_of"][key[1]]
        if growth.is_regulator(tr) and (is_regulator(tr["name"]) or not rating) and key not in noted:
            noted.add(key)
            notes.append(f"the regulator {r['transformer']} is at {r['loading_percent']:.6g} percent of its kVA, over "
                         f"transformer_limit_percent; a regulator is not a service transformer and is not replaced")
    return notes


def next_step(net, head_rows, line_rows, transformer_rows, phase_amps, load_min, catalog, substation, ng, limits,
              low, express, state, watched=(), taps=None, load_max=None, high=None):
    """(step, items, notes): the first step that applies on the last solve, in this
    order: rebalance_phases when it is true and has not run in this circuit folder (it
    applies when a head or a three-phase medium-voltage line longer than 1 m is over its
    limit), then the steps of ng["steps"] in their order: new_feeder (one per round),
    reconductor (every line over its limit), service_transformer (every transformer
    over its limit), regulator_rating (every SMART-DS regulator over its limit),
    regulator (one per round), voltage_reconductor and voltage_secondary (every line
    their estimate calls for) and voltage_feeder (one per round). The last four answer
    the voltage points (voltage_points): the customers under low, with load_max and high
    the customers above high (the regulator step alone), and with taps (the rows of
    planning_limits.regulator_rows) the regulators at their highest tap. When no step
    applies, the regulator step is asked once more under deep (regulator_choice). step is
    None when no step applies.
    notes start with regulator_notes. Every step that was tested and built nothing adds
    its reason, its own notes or, without one, a line that says what it found nothing
    of. state["notes"] holds the notes by step and state["why"] the reasons of each
    voltage point, for limit_reasons and point_reasons."""
    groups = head_groups(net, head_rows, phase_amps, ng["head_metric"])
    notes = regulator_notes(net, groups, transformer_rows, limits, state, ng)
    under = customers_under(load_min, low)
    over = customers_over(load_max, high) if high is not None else {}
    by_step = state["notes"] = {}
    why = state["why"] = {}
    over_lines = lines_over(line_rows, limits["line_limit_percent"])
    over_heads = [g for g in groups if g["percent"] > limits["head_limit_percent"]]

    def tested(step, more, idle):
        """The notes of a step that built nothing: its own, else idle."""
        more = list(more) or [f"{step}: {idle}"]
        by_step[step] = more
        notes.extend(n for n in more if n not in notes)

    def reasons(mine):
        for name, text in mine.items():
            why.setdefault(name, []).append(text)

    if ng["rebalance_phases"] and not state["rebalanced"]:
        if over_heads or any(r["phases"] == 3 and r["level"] == "mv" for r in over_lines):
            items = rebalance_moves(net, groups, phase_amps)
            if items:
                state["rebalanced"] = True
                return "rebalance_phases", items, notes
            tested("rebalance_phases", [], "no move of a single-phase lateral lowers the largest phase current of "
                                           "a head")
        else:
            tested("rebalance_phases", [], "no head and no three-phase medium-voltage line is over its limit")
    points = None
    for step in ng["steps"]:
        mine = {}
        if step in VOLTAGE_STEPS and points is None:
            points = voltage_points(net, under, line_rows, taps, low, over)
        if step == "new_feeder":
            items, more = new_feeder_choice(net, groups, line_rows, phase_amps, catalog, ng, limits, express, state,
                                            watched)
            idle = "no head qualifies: none is over head_limit_percent without a larger LineCode or feeds a " \
                   "stuck line, or it was left out in an earlier round"
        elif step == "reconductor":
            items, more = reconductor_items(net, groups, line_rows, catalog, ng, limits), []
            idle = "no line and no head is over its limit" if not (over_lines or over_heads) else \
                f"the {len(over_lines)} lines and {len(over_heads)} heads over their limit take no larger LineCode " \
                f"and no second circuit"
        elif step == "service_transformer":
            items, more = transformer_items(net, transformer_rows, catalog, ng, limits), []
            n = sum(1 for r in transformers_over(transformer_rows, limits["transformer_limit_percent"])
                    if not growth.is_regulator(net["transformer_of"][r["transformer"].lower()]))
            idle = "no service transformer is over transformer_limit_percent" if not n else \
                f"the {n} service transformers over transformer_limit_percent take no larger rating and no parallel unit"
        elif step == "regulator_rating":
            items, more = regulator_rating_items(net, groups, transformer_rows, catalog, ng, limits, state)
            idle = "no SMART-DS regulator is over its limit, or its note was given in an earlier round"
        elif step == "regulator":
            items, more = regulator_choice(net, groups, under, substation, line_rows, taps, ng, low, mine, over=over)
            idle = "no customer is outside the band and no regulator is at its highest tap"
        elif step == "voltage_reconductor":
            items, more = voltage_reconductor_items(net, points, line_rows, catalog, ng, low, mine)
            idle = "no customer under the band has the medium-voltage end of its path under the band"
        elif step == "voltage_secondary":
            items, more = voltage_secondary_items(net, points, line_rows, catalog, ng, low, mine)
            idle = "no customer is under the band"
        else:
            items, more = voltage_feeder_choice(net, groups, points, line_rows, phase_amps, ng, limits, express,
                                                watched, mine)
            idle = "no customer under the band on the medium-voltage side and no regulator at its highest tap"
        if items:
            notes.extend(n for n in more if n not in notes)
            return step, items, notes
        tested(step, more, idle)
        reasons(mine)
    if "regulator" in ng["steps"]:
        # no step applies: the regulator step once more, for the parts of the groups it
        # left to the steps that move load
        mine = {}
        items, more = regulator_choice(net, groups, under, substation, line_rows, taps, ng, low, mine, deep=True,
                                       over=over)
        if items:
            return "regulator", items, notes + [n for n in more if n not in notes]
    return None, [], notes


# The steps that answer each limit of planning_limits.csv, for limit_reasons.
LIMIT_STEPS = {
    "voltage_low": ("regulator", "voltage_reconductor", "voltage_feeder", "voltage_secondary"),
    "voltage_high": ("regulator",),
    "line": ("new_feeder", "reconductor"),
    "head": ("new_feeder", "reconductor", "regulator_rating"),
    "head_phase": ("new_feeder", "reconductor", "regulator_rating"),
    "transformer": ("service_transformer", "regulator_rating"),
    "regulator_tap": ("regulator", "voltage_reconductor", "voltage_feeder"),
}


def end_reason(end, ng, step=None, items=0):
    """Why the rounds ended, as text. end: rounds (max_rounds rounds were used; step is
    the step that would apply next, None when none would, and items its count of items),
    solve (the solve after step failed its check and the step was undone) or none (no
    step applies). Under none, and under rounds without a step, the text is empty: the
    notes of the steps are the reason."""
    if end == "solve":
        return f"solve check failed: the solve after {step} failed and the step was undone"
    if end == "rounds" and step is not None:
        return (f"rounds ended: max_rounds is {ng['max_rounds']}, and the step {step} still applies "
                f"({items} items)")
    return ""


def limit_reasons(end, ng, state, step=None, items=0):
    """{limit of LIMIT_STEPS: why it can still be over after the rounds}. end, step and
    items: as end_reason, whose text is the reason of every limit when it is not empty.
    Else, per limit: 'no step applies', then the notes the last next_step kept for the
    steps that answer the limit (state notes), and for each of those steps that is not
    in ng["steps"] the words '<step> is not in steps'."""
    general = end_reason(end, ng, step, items)
    out = {}
    for limit, steps in LIMIT_STEPS.items():
        if general:
            out[limit] = general
            continue
        parts = []
        for name in steps:
            if name not in ng["steps"]:
                parts.append(f"{name} is not in steps")
            else:
                parts.extend(n for n in state.get("notes", {}).get(name, []) if n not in parts)
        out[limit] = "no step applies" + (": " + "; ".join(parts) if parts else "")
    return out


def point_reasons(end, ng, state, step=None, items=0):
    """{customer or regulator: why the voltage steps built nothing for it}, for the
    points of the last next_step (state why): the text of end_reason when it is not
    empty, else 'no step applies' and the reasons the voltage steps gave for the point,
    in the order of the steps."""
    general = end_reason(end, ng, step, items)
    return {name: general or ("no step applies: " + "; ".join(texts))
            for name, texts in state.get("why", {}).items()}


# ---------------------------------------------------------------------------
# The statements an item writes
# ---------------------------------------------------------------------------
class Files:
    """The .dss files of one circuit as lists of physical lines, edited in place.
    texts: {file name: text}. text() joins every file for read_network."""

    def __init__(self, texts):
        self.lines = {name: text.splitlines(keepends=True) for name, text in texts.items()}
        self.changed = set()

    def eol(self, fname):
        """The line ending of a file: that of its first line."""
        lines = self.lines[fname]
        return "\r\n" if lines and lines[0].endswith("\r\n") else "\n"

    def elements(self):
        """{(line or transformer, name in lower case): statement} of every New Line and
        New Transformer statement."""
        out = {}
        for fname in self.lines:
            for line in self.lines[fname]:
                m = _NEW_RE.match(line)
                if m and m.group(1).lower() in ("line", "transformer"):
                    out[(m.group(1).lower(), m.group(2).lower())] = line.rstrip("\r\n")
        return out

    def text(self):
        return "\n".join("".join(self.lines[name]) for name in sorted(self.lines))

    def texts(self):
        return {name: "".join(self.lines[name]) for name in self.lines}

    def find(self, cls, name):
        """(file, index) of the New <cls>.<name> statement; None when absent."""
        for fname in sorted(self.lines):
            for i, line in enumerate(self.lines[fname]):
                m = _NEW_RE.match(line)
                if m and m.group(1).lower() == cls and m.group(2).lower() == name.lower():
                    return fname, i
        return None

    def file_of(self, cls, default):
        """The file that holds the first statement of class cls, else the file named
        default (any case); None when neither exists."""
        for fname in sorted(self.lines):
            for line in self.lines[fname]:
                m = _NEW_RE.match(line)
                if m and m.group(1).lower() == cls:
                    return fname
        return next((f for f in self.lines if f.lower() == default), None)

    def set(self, fname, index, line):
        self.lines[fname][index] = line.rstrip("\r\n") + self.eol(fname)
        self.changed.add(fname)

    def insert(self, fname, index, statements):
        eol = self.eol(fname)
        self.lines[fname][index:index] = [st + eol for st in statements]
        self.changed.add(fname)

    def append(self, fname, statements):
        lines, eol = self.lines[fname], self.eol(fname)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += eol
        lines.extend(st + eol for st in statements)
        self.changed.add(fname)


def _set_prop(line, prop, value):
    """line with prop=value in place of its prop value, appended when the line has none."""
    pattern = re.compile(rf"(?i)(?<![\w%])({re.escape(prop)}\s*=\s*)(\"[^\"]*\"|'[^']*'|\S+)")
    if pattern.search(line):
        return pattern.sub(lambda m: m.group(1) + str(value), line, count=1)
    return line.rstrip("\r\n") + f" {prop}={value}\n"


def _rename(line, cls, name):
    return re.sub(rf"(?i)^(\s*new\s+{cls}\.)\S+", lambda m: m.group(1) + name, line, count=1)


def _element(files, cls, name, item):
    found = files.find(cls, name)
    if found is None:
        raise NetworkGrowthError(f"{cls} {name} of item {public(item)} is not in the circuit")
    return found


def _add_head(files, line_name, cls="Line"):
    """Make the element <cls>.<line_name> (a Line, or the Transformer of a copied head
    regulator) a head: Monitors h<k>m1 (mode 0) and h<k>m2 (mode 1) on it after
    the Monitors of the last head in Master.dss, and their Export lines after the last
    Export of a head Monitor. Returns k. The names matter: Phase 8 finds the exports of
    head 1 by the token m1 or m2, and h<k>m1 does not match it."""
    master = next((f for f in files.lines if f.lower() == "master.dss"), None)
    if master is None:
        raise NetworkGrowthError("the circuit has no Master.dss for the Monitors of a new head")
    lines = files.lines[master]
    k = max(k for k, _ in head_lines("".join(lines))) + 1
    mon = [i for i, ln in enumerate(lines) if re.match(r"(?i)^\s*new\s+monitor\.(m2|h\d+m2)\b", ln)]
    exp = [i for i, ln in enumerate(lines) if re.match(r"(?i)^\s*export\s+monitors\s+(m2|h\d+m2)\b", ln)]
    if not mon or not exp:
        raise NetworkGrowthError("Master.dss has no Monitor m2 or no Export of it for the Monitors of a new head")
    files.insert(master, exp[-1] + 1, [f"Export monitors h{k}m1", f"Export monitors h{k}m2"])
    files.insert(master, mon[-1] + 1, [f"New Monitor.h{k}m1 element={cls}.{line_name} mode=0",
                                       f"New Monitor.h{k}m2 element={cls}.{line_name} mode=1"])
    return k


def _row(item, element, was, now, before, count, length_m="", kva=""):
    return {"step": item["step"], "element": element, "was": was, "now": now, "count_before": before,
            "count": count, "length_m": length_m, "kva": kva, "peak": item.get("_peak", ""),
            "detail": item.get("_detail", "")}


def _apply_rebalance(files, net, item):
    lat = next((x for x in single_phase_laterals(net) if x["root"] == str(item["lateral"]).lower()), None)
    if lat is None:
        raise NetworkGrowthError(f"lateral {item['lateral']} of item {public(item)} is not a single-phase "
                                 f"lateral of the circuit")
    old, new = lat["node"], int(item["to_phase"])
    buses = {b for b in lat["buses"] if b in net["mv"]}
    firsts = {name.lower() for name in lat["firsts"]}
    for fname in sorted(files.lines):
        for i, line in enumerate(files.lines[fname]):
            m = _NEW_RE.match(line)
            is_first = bool(m) and m.group(1).lower() == "line" and m.group(2).lower() in firsts

            def swap(t):
                bare = t.group(3).split(".")[0].lower()
                if bare in buses or (is_first and bare == lat["tap"]):
                    return t.group(1) + t.group(2) + _swap_node(t.group(3), old, new)
                return t.group(0)

            changed = _BUS_TOKEN.sub(swap, line)
            if changed != line:
                files.set(fname, i, changed)
    return _row(item, lat["root"], f"phase {old}", f"phase {new}", 1, 1,
                sum(ln["length_m"] for ln in lat["mv_lines"]))


def _regcontrol_line(files, transformer):
    """(file, index) of the first New RegControl line whose transformer= names
    transformer (any letter case); None when none does."""
    for fname in sorted(files.lines):
        for i, line in enumerate(files.lines[fname]):
            m = _NEW_RE.match(line)
            if m and m.group(1).lower() == "regcontrol":
                d = {k.lower(): v for k, v in _PROP_RE.findall(line)}
                if d.get("transformer", "").lower() == transformer.lower():
                    return fname, i
    return None


def _apply_new_feeder(files, net, item, express):
    """The new feeder of item. On a circuit whose head 1 is a regulator, express carries
    regulator (new_feeder_regulator; see regulator_express). Under copy the head
    regulator's statement is appended to its file as Transformer ng_express_<k>_reg,
    winding 1 on the bus of the head regulator's winding 1 as written and winding 2 on
    the new bus ng_express_<k>_bus with winding 2's nodes as written; its first RegControl,
    renamed ng_express_<k>_reg with transformer=ng_express_<k>_reg, is appended to the
    file that holds it; the new bus takes the coordinates of the source bus; the express
    line starts at ng_express_<k>_bus.1.2.3 and the Monitors of head k watch the copied
    regulator. Under none the express line starts at the source bus, as on a line head.
    Without either (skip) the item stops."""
    heads = dict(head_lines(files.text()))
    head1 = net["transformer_of"].get(str(heads.get(1, "")).lower())
    mode = None
    if head_classes(files.text()).get(1) == "transformer" and head1 is not None and growth.is_regulator(head1):
        mode = (express or {}).get("regulator")
        if mode not in ("copy", "none"):
            raise NetworkGrowthError(f"item {public(item)}: head 1 of feeder {item.get('feeder', '')} is the "
                                     f"regulator {head1['name']}; no new feeder is built on a feeder whose head is a "
                                     f"regulator")
    if "open" in item:
        ln = net["line_of"].get(str(item["open"]).lower())
        way = orientation(net, ln) if ln is not None and ln["enabled"] else None
        if way is None:
            raise NetworkGrowthError(f"line {item['open']} of item {public(item)} is not a closed line of the circuit")
        was = ln["name"]
    else:
        down = str(item["cut_bus"]).lower()
        step = net["parent"].get(down)
        if step is None or step[0] != "line":
            raise NetworkGrowthError(f"bus {item['cut_bus']} of item {public(item)} is not fed by a line of the circuit")
        ln, way = circuits(net, step[1])[0], (step[2], down)
        was = f"{ln['name']} (bus {down})"
    length = path_length_m(net, way[1])
    if length is None:
        raise NetworkGrowthError(f"the open point of item {public(item)} is not at medium voltage")
    for member in circuits(net, ln):                       # the line and its second circuits are opened
        fname, index = _element(files, "line", member["name"], item)
        files.set(fname, index, _set_prop(files.lines[fname][index], "enabled", "n"))
        for other in sorted(files.lines):                  # a Fuse on an opened line goes out with it
            for i, line in enumerate(files.lines[other]):
                if re.match(r"(?i)^\s*new\s+(fuse|recloser|relay)\.", line) and re.search(
                        rf"(?i)\bmonitoredobj\s*=\s*line\.{re.escape(member['name'])}(\s|$)", line):
                    files.set(other, i, _set_prop(line, "enabled", "n"))
    fname, index = _element(files, "line", ln["name"], item)
    k = max(k for k, _ in head_lines(files.text())) + 1
    name = f"{_EXPRESS}{k}"
    start, head = f"{net['source']}.1.2.3", ("Line", name)
    if mode == "copy":
        # the new feeder starts behind a copy of the head regulator and its RegControl
        reg, bus = f"{name}_reg", f"{name}_bus"
        rfile, rindex = _element(files, "transformer", head1["name"], item)
        spec2 = head1["windings"][1][0]
        new2 = ".".join([bus] + spec2.split(".")[1:])
        files.append(rfile, [retarget(files.lines[rfile][rindex].rstrip("\r\n"), reg,
                                      [head1["windings"][0][0], new2])])
        found = _regcontrol_line(files, head1["name"])
        if found is not None:
            cfile, cindex = found
            copied = _set_prop(_rename(files.lines[cfile][cindex], "regcontrol", reg), "transformer", reg)
            files.append(cfile, [copied.rstrip("\r\n")])
        coords = next((f for f in files.lines if f.lower() == "buscoords.dss"), None)
        if coords is not None and net["source"] in net["coords"]:
            files.append(coords, [f"{bus} {net['coords'][net['source']][0]!r} {net['coords'][net['source']][1]!r}"])
        start, head = f"{bus}.1.2.3", ("Transformer", reg)
    files.append(fname, [f"New Line.{name} Units=m Length={length!r} bus1={start} bus2={way[1]}.1.2.3 "
                         f"switch=n enabled=y phases=3 Linecode={express['linecode']}"])
    _add_head(files, head[1], head[0])
    return _row(item, name, was, express["linecode"], 0, 1, length)


def _apply_reconductor(files, net, item, catalog, heads):
    base = str(item["line"])
    ln = net["line_of"].get(base.lower())
    if ln is None:
        raise NetworkGrowthError(f"line {base} of item {public(item)} is not in the circuit")
    members = [ln] + sorted((x for x in net["lines"] if base_name(x["name"].lower()) == base.lower()
                             and x["name"].lower() != base.lower()), key=lambda x: x["name"].lower())
    code = str(item["linecode"])
    if code.lower() not in net["linecodes"]:
        entry = next((e for entries in catalog["lines"].values() for e in entries
                      if e["linecode"].lower() == code.lower()), None)
        if entry is None:
            raise NetworkGrowthError(f"LineCode {code} of item {public(item)} is not in the catalog")
        target = files.file_of("linecode", "linecodes.dss")
        if target is None:
            raise NetworkGrowthError("the circuit has no LineCodes file for a LineCode new to it")
        files.append(target, [entry["statement"]])
        code = entry["linecode"]
        # the items of one round share the network: the code is now one of the circuit's
        net["linecodes"][code.lower()] = {"normamps": entry["normamps"], "nphases": None, "z1": None,
                                          "units": "none"}
    for member in members:
        fname, index = _element(files, "line", member["name"], item)
        files.set(fname, index, _set_prop(files.lines[fname][index], "linecode", code))
    fname, index = _element(files, "line", ln["name"], item)
    circuits = int(item["circuits"])
    used = {x["name"].lower() for x in net["lines"]}
    j, added = 0, []
    while len(members) + len(added) < circuits:
        j += 1
        name = f"{ln['name']}_ng{j}"
        if name.lower() not in used:
            added.append(name)
    files.append(fname, [_rename(files.lines[fname][index], "line", name).rstrip("\r\n") for name in added])
    if ln["name"].lower() in {name.lower() for _, name in heads}:
        for name in added:
            _add_head(files, name)
    return _row(item, ln["name"], ln["text_code"], code, len(members), len(members) + len(added), ln["length_m"])


def retarget(statement, name, buses):
    """The New Transformer statement renamed to name, the bus of winding n set to
    buses[n - 1] (as written, with its nodes), winding by winding. The statement gives
    its windings as wdg=<n> ... bus=<bus>, or as one buses= array whose element n is set
    to buses[n - 1], its brackets and separators kept."""
    array = _BUSES_VALUE.search(statement)
    if array:
        found = _ARRAY_BUS.findall(array.group(2))
        if len(found) != len(buses):
            raise NetworkGrowthError(f"the catalog statement names {len(found)} winding buses; the transformer has "
                                     f"{len(buses)}")
        given = iter(buses)
        value = _ARRAY_BUS.sub(lambda m: next(given), array.group(2))
        return _rename(statement[:array.start(2)] + value + statement[array.end(2):], "transformer", name)
    out, pos, wdg, seen = [], 0, 1, set()
    for m in re.finditer(r"(?i)(?<![\w%])(wdg|bus)(\s*=\s*)(\S+)", statement):
        if m.group(1).lower() == "wdg":
            wdg = int(m.group(3))
            continue
        if not 1 <= wdg <= len(buses):
            raise NetworkGrowthError(f"the catalog statement has winding {wdg}; the transformer has {len(buses)}")
        out.append(statement[pos:m.start(3)] + buses[wdg - 1])
        pos = m.end(3)
        seen.add(wdg)
    if len(seen) != len(buses):
        raise NetworkGrowthError(f"the catalog statement names {len(seen)} winding buses; the transformer has "
                                 f"{len(buses)}")
    return _rename("".join(out) + statement[pos:], "transformer", name)


def _apply_transformer(files, net, item, catalog):
    base = str(item["transformer"])
    tr = net["transformer_of"].get(base.lower())
    if tr is None:
        raise NetworkGrowthError(f"transformer {base} of item {public(item)} is not in the circuit")
    members = [tr] + sorted((x for x in net["transformers"] if base_name(x["name"].lower()) == base.lower()
                             and x["name"].lower() != base.lower()), key=lambda x: x["name"].lower())
    kva, own = float(item["kva"]), tr["windings"][0][3]
    statement = None
    if kva != own:
        entry = next((e for e in catalog["transformers"].get(transformer_key(tr), []) if e["kva"] == kva), None)
        if entry is None:
            raise NetworkGrowthError(f"rating {kva:g} kVA of item {public(item)} is not in the catalog for "
                                     f"transformers of class {transformer_key(tr)}")
        statement = entry["statement"]
    buses = [w[0] for w in tr["windings"]]
    for member in members:
        fname, index = _element(files, "transformer", member["name"], item)
        if statement is not None:
            files.set(fname, index, retarget(statement, member["name"], buses))
    fname, index = _element(files, "transformer", tr["name"], item)
    units = int(item["units"])
    used = {x["name"].lower() for x in net["transformers"]}
    j, added = 0, []
    while len(members) + len(added) < units:
        j += 1
        name = f"{tr['name']}_ng{j}"
        if name.lower() not in used:
            added.append(name)
    files.append(fname, [_rename(files.lines[fname][index], "transformer", name).rstrip("\r\n") for name in added])
    return _row(item, tr["name"], own, kva, len(members), len(members) + len(added), "", kva)


def _apply_regulator_rating(files, net, item, catalog):
    """The catalog statement of the item's rating, retargeted to the regulator's name and
    buses (retarget), in the place of the regulator's statement. Its RegControl, which
    names the transformer, stays as it is."""
    base = str(item["transformer"])
    tr = net["transformer_of"].get(base.lower())
    if tr is None or not growth.is_regulator(tr) or is_regulator(tr["name"]):
        raise NetworkGrowthError(f"regulator {base} of item {public(item)} is not a SMART-DS regulator of the circuit")
    kva, own = float(item["kva"]), tr["windings"][0][3]
    entry = next((e for e in catalog["transformers"].get(transformer_key(tr), []) if e["kva"] == kva), None)
    if entry is None:
        raise NetworkGrowthError(f"rating {kva:g} kVA of item {public(item)} is not in the catalog for "
                                 f"transformers of class {transformer_key(tr)}")
    fname, index = _element(files, "transformer", tr["name"], item)
    files.set(fname, index, retarget(entry["statement"], tr["name"], [w[0] for w in tr["windings"]]))
    return _row(item, tr["name"], own, kva, 1, 1, "", kva)


def _apply_regulator(files, net, item, substation, ng=None):
    """The line regulator of item: per phase one single-phase two-winding transformer
    and its RegControl at the upstream end of the line. Its kVA is the amps of its unit
    (regulator_unit: the smallest catalogue unit at or above the ampacity the regulator
    stands for, _regulator_amps, else the largest; that ampacity itself without a
    catalogue, ng None or regulator_units null) x base kV / sqrt(3)."""
    reg = (substation or {}).get("regcontrol")
    if not reg:
        raise NetworkGrowthError(f"item {public(item)}: the substation folder holds no RegControl for a regulator")
    ln = net["line_of"].get(str(item["line"]).lower())
    way = orientation(net, ln) if ln is not None and ln["enabled"] else None
    if way is None or _level(net, ln) != "mv":
        raise NetworkGrowthError(f"line {item['line']} of item {public(item)} is not a closed medium-voltage line "
                                 f"of the circuit")
    up = way[0]
    code = net["linecodes"].get(ln["linecode"]) or {}
    if up == net["source"] or _REG_BUS.search(up) or not code.get("normamps") or not net["base_kv"]:
        raise NetworkGrowthError(f"line {item['line']} of item {public(item)} starts at the source bus, already "
                                 f"carries a regulator, or has no rating")
    k = 1 + max([int(_REG_NAME.match(t["name"]).group(1)) for t in net["transformers"] if is_regulator(t["name"])],
                default=0)
    members = circuits(net, ln)
    ln = members[0]
    end = "bus1" if ln["b1"] == up else "bus2"
    spec = ln[end]
    new_bus = f"{spec.split('.')[0]}_ngreg{k}"
    # the amps the regulator stands for (the circuit as read before the regulator bus is
    # added), then the unit of the catalogue
    line_amps = _regulator_amps(net, ln, way)
    kv = net["base_kv"] / math.sqrt(3.0)
    amps, cls = regulator_unit(ng, line_amps, kv)
    if amps is None:
        raise NetworkGrowthError(f"item {public(item)}: network_growth.regulator_units holds no class for windings "
                                 f"of {kv:.6g} kV")
    for member in members:                                 # the line and its second circuits
        m_end = "bus1" if member["b1"] == up else "bus2"
        fname, index = _element(files, "line", member["name"], item)
        files.set(fname, index, _set_prop(files.lines[fname][index], m_end,
                                          ".".join([new_bus] + member[m_end].split(".")[1:])))
    kva = amps * kv
    nodes = _nodes(spec, ln["phases"])
    ptratio = _regulator_ptratio(reg, kv)
    if ptratio != reg["ptratio"]:
        print(f"[growth] line regulator {', '.join(f'ngreg{k}_{p}' for p in nodes)}: the substation RegControl's "
              f"ptratio {reg['ptratio']!r} does not fit the winding of {kv:.10g} kV; ptratio {ptratio!r} written")
    statements = []
    for p in nodes:
        unit = f"ngreg{k}_{p}"
        statements.append(
            f"New Transformer.{unit} phases=1 windings=2 XHL={REGULATOR_XHL} %LoadLoss={REGULATOR_LOADLOSS} "
            f"wdg=1 conn=wye bus={spec.split('.')[0]}.{p} Kv={kv:.10g} kva={kva:.10g} "
            f"wdg=2 conn=wye bus={new_bus}.{p} Kv={kv:.10g} kva={kva:.10g}")
        statements.append(f"New RegControl.{unit} transformer={unit} winding=2 vreg={reg['vreg']!r} "
                          f"band={reg['band']!r} ptratio={ptratio!r}")
    target = files.file_of("transformer", "transformers.dss")
    if target is None:
        raise NetworkGrowthError("the circuit has no Transformers file for a regulator")
    files.append(target, statements)
    coords = next((f for f in files.lines if f.lower() == "buscoords.dss"), None)
    if coords is not None and up in net["coords"]:
        files.append(coords, [f"{new_bus} {net['coords'][up][0]!r} {net['coords'][up][1]!r}"])
    row = _row(item, ln["name"], up, new_bus, 0, len(nodes), "", kva)
    if cls is not None:
        row["detail"] = ";".join(x for x in (row["detail"], f"unit_amps={amps:g}", f"class_kv={cls:g}",
                                             f"line_amps={line_amps:g}") if x)
    return row


def apply_items(texts, items, catalog, substation, express, ng=None):
    """Write the statements of items, in order, into the .dss texts of one circuit
    ({file name: text}). Returns ({file name: new text} of the files that changed, rows):
    one row per item for network_growth.csv (step, element, was, now, count_before,
    count, length_m, kva, peak, detail) with changed, the (line or transformer, name)
    pairs whose statement the item wrote or changed. An item sees what the items before
    it built. An
    item whose element is not in the circuit, or whose code or rating is not in the
    catalog, raises NetworkGrowthError."""
    files = Files(texts)
    rows, net, last = [], None, None
    for item in items:
        step = item.get("step")
        # items of one step touch different elements; the network is read again when the
        # step changes and before every item that changes the tree
        if net is None or step != last or step not in ("reconductor", "service_transformer"):
            net = read_network(files.text())
        last = step
        before = files.elements()
        if step == "rebalance_phases":
            rows.append(_apply_rebalance(files, net, item))
        elif step == "new_feeder":
            rows.append(_apply_new_feeder(files, net, item, express))
        elif step == "reconductor":
            rows.append(_apply_reconductor(files, net, item, catalog, head_lines(files.text())))
        elif step == "service_transformer":
            rows.append(_apply_transformer(files, net, item, catalog))
        elif step == "regulator_rating":
            rows.append(_apply_regulator_rating(files, net, item, catalog))
        elif step == "regulator":
            rows.append(_apply_regulator(files, net, item, substation, ng))
        else:
            raise NetworkGrowthError(f"item {public(item)} has no known step")
        rows[-1]["changed"] = sorted(key for key, text in files.elements().items() if before.get(key) != text)
    return {name: text for name, text in files.texts().items() if name in files.changed}, rows


# ---------------------------------------------------------------------------
# The built format
# ---------------------------------------------------------------------------
def public(item):
    """item without the keys the rules keep for the tables (those that start with _)."""
    return {k: v for k, v in item.items() if not str(k).startswith("_")}


def items_for(items, feeder, mix):
    """The items of one circuit folder, in file order: those of feeder whose mix is mix
    or all."""
    return [dict(i) for i in items if i.get("feeder") == feeder and i.get("mix") in (mix, "all")]


def write_built(path, items):
    """Write items as network_growth_built.yaml: one flow mapping per item (feeder, mix,
    step, its elements, round), in the order built."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        if items:
            yaml.safe_dump([public(i) for i in items], f, default_flow_style=None, sort_keys=False, width=100000,
                           allow_unicode=True)
        else:
            f.write("[]\n")


def read_built(path):
    """The items of a network_growth_built.yaml, a list of mappings (an empty file is no
    item)."""
    with open(path, encoding="utf-8") as f:
        items = yaml.safe_load(f)
    return [dict(i) for i in (items or [])]
