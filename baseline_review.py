# -*- coding: utf-8 -*-
"""
baseline_review.py
------------------
The baseline review (baseline_review in configs/growth.yaml): the network of each feeder
is grown once, on its no-adoption circuit of the data year, before any mix is solved.
What the review builds becomes the starting network of every circuit folder of the
feeder, and goes to tables of its own, apart from the network growth of the mixes.

Phase 7b runs this file as its second step, after instantiate_circuits.py, from the
repository root with the PIPELINE_* variables set:
    python baseline_review.py
Under baseline_review.mode "off" (the default) it prints one line, reads nothing and
writes nothing.

Under as_needed, for each feeder of the case:
1. The no-adoption circuit. Its folder is <work_root>/baseline_review/<circuit folder>/,
   named as the feeder's circuit folder of the first mix of the mixes file with 100 %
   baseline heating (the baseline mix). It holds the feeder as Phase 7b made it for that
   mix, so the building profiles are those of baseline heating on the day and window of
   that circuit folder, with no EV, no PV and no storage host (review_assignments). With
   load growth on, the load is that of the data year: the SMART-DS files of the feeder
   are copied again and repaired as Phase 7b repairs them, and Loads.dss is written
   again from Loads_original.dss without a growth factor (data_year_feeder), so the
   circuit holds no new customer.
2. The solve and the rounds. The Phase 7 deploy runs in that folder. The key
   baseline_review of scenario_assignments.json makes it test the planning limits with
   the review's band and run the as-needed rounds of network growth with the steps,
   order, catalog, sizing_percent, regulator_units and max_item_count of
   network_growth, up to the review's max_rounds, with no planned round. A failed first
   solve ends the run with [FAIL]. A failed solve of a round undoes its step and ends
   the rounds, as in network growth. The deploy leaves baseline_review_why.json: how the
   rounds ended, and the reason of every limit and of every customer outside the band
   (network_growth.limit_reasons and point_reasons).
3. The tables, in that folder: baseline_review_rounds.csv, baseline_review_items.csv and
   baseline_review_built.yaml (the rounds, the items and the built items of the deploy,
   the built items with mix all), baseline_review_limits.csv (limits_table) and
   baseline_review_unmet.csv (unmet_rows), each with a reason per limit and per
   customer.
4. The items are applied to the feeder's .dss files of every circuit folder of the feeder
   (network_growth.apply_items on <circuit>/<feeder>/), so every solve of Phase 7c starts
   from the reviewed network. <circuit>/baseline_review_items.csv lists what was applied.

One line per feeder gives the items built and the counts before and after. A limit the
steps cannot clear never stops the run: [WARN] lines per feeder give the customers still
outside the review's band and every limit still over, each with its reason, and the run
goes on with the reviewed network.

Stops with [FAIL] (exit 1): a bad value in the block; no mix with 100 % baseline heating
in the mixes file; a feeder without the circuit folder of that mix; a missing catalog
(phase growth writes <work_root>/growth/network_catalog.json when the review is on); a
circuit folder that already holds baseline_review_items.csv; a deploy of the no-adoption
circuit that exits with an error; an item that cannot be built on a circuit folder.
"""
import csv
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))
from pipeline_utils import (growth_on, growth_settings, load_config, load_growth, load_mixes, resolve_config_path,
                            resolve_work_path, smartds_repairs_on, work_mixes_file)

MODES = ("off", "as_needed")
BANDS = ("range_a", "range_b")
FOLDER = "baseline_review"           # under the work root, one folder per feeder inside
KEY = "baseline_review"              # of growth.yaml and of scenario_assignments.json
RUNNER = "power_flow_sim_daily_EV_STO_DG_deploy.py"
ROUNDS_FILE, ITEMS_FILE, BUILT_FILE = "baseline_review_rounds.csv", "baseline_review_items.csv", \
    "baseline_review_built.yaml"
LIMITS_FILE, UNMET_FILE, EXPRESS_FILE = "baseline_review_limits.csv", "baseline_review_unmet.csv", \
    "baseline_review_express.json"
WHY_FILE = "baseline_review_why.json"  # written by the deploy: how the rounds ended, and the reasons
LIMIT_COLUMNS = ["limit", "setting", "checked", "before", "after", "worst_element", "worst_value", "reason"]
UNMET_COLUMNS = ["customer", "lowest_voltage_pu", "highest_voltage_pu", "service_transformer", "nearest_line",
                 "reason"]
# The limit of planning_limits.csv behind each row of baseline_review_limits.csv
LIMIT_KEYS = {"customers_below_band": "voltage_low", "customers_above_band": "voltage_high", "line": "line",
              "head": "head", "head_phase": "head_phase", "transformer": "transformer",
              "regulator_tap": "regulator_tap"}
APPLIED_COLUMNS = ["step", "element", "was", "now", "count_before", "count", "length_m", "kva"]
_NUM = r"\s*[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"


def _fail(message):
    print(f"[FAIL] baseline review: {message}")
    sys.exit(1)


# ---------------------------------------------------------------------------
# The settings
# ---------------------------------------------------------------------------
def settings(g):
    """The checked block baseline_review of the merged growth settings g: {mode,
    voltage_band, max_rounds, band ([low, high] per unit of voltage_band in
    planning_limits.voltage_bands)}. A bad value prints one [FAIL] line that names the
    key, the value and the accepted values, and exits 1."""
    def bad(key, value, expected):
        print(f"[FAIL] growth.yaml: baseline_review.{key} is {value!r}; expected {expected}.")
        sys.exit(1)
    block = g.get(KEY)
    if not isinstance(block, dict):
        print(f"[FAIL] growth.yaml: baseline_review is {block!r}; expected a map with mode, voltage_band and "
              f"max_rounds.")
        sys.exit(1)
    mode = block.get("mode")
    # off without quotes loads as a boolean in YAML: the value is read as text
    if not (isinstance(mode, str) and mode in MODES):
        bad("mode", mode, 'one of "off" (in quotes), as_needed')
    band = block.get("voltage_band")
    if not (isinstance(band, str) and band in BANDS):
        bad("voltage_band", band, "one of " + ", ".join(BANDS))
    rounds = block.get("max_rounds")
    if isinstance(rounds, float) and rounds.is_integer():
        rounds = int(rounds)
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 0:
        bad("max_rounds", block.get("max_rounds"), "a whole number, 0 or above")
    low, high = g["planning_limits"]["voltage_bands"][band]
    return {"mode": mode, "voltage_band": band, "max_rounds": rounds, "band": [float(low), float(high)]}


def review_on(g):
    """True when the checked growth settings g ask for the baseline review."""
    return settings(g)["mode"] != "off"


def baseline_mix(mixes):
    """The name of the first mix of mixes ({name: {shares, ...}}, in file order) with
    100 % baseline heating, or None. The review solves the window of that mix's circuit
    folder."""
    sys.path.insert(0, str(REPO_ROOT / "7_circuit_instantiation"))
    from heating_split import is_baseline_only
    return next((name for name, mix in mixes.items() if is_baseline_only(mix["shares"])), None)


# ---------------------------------------------------------------------------
# The no-adoption circuit
# ---------------------------------------------------------------------------
def normalised_loads(lines):
    """Loads.dss of a circuit folder without load growth, from the lines of
    Loads_original.dss, as Phase 7b writes it: yearly= becomes daily=, and the kW and
    kvar of each Load line are its share of its customer's SMART-DS kW and kvar
    (heating_split.line_shares)."""
    sys.path.insert(0, str(REPO_ROOT / "7_circuit_instantiation"))
    from heating_split import line_shares
    shares, _ = line_shares(lines)
    out = []
    for line in lines:
        if line.lower().startswith("new load."):
            if "yearly=" in line:
                line = re.sub(r"yearly=", "daily=", line, flags=re.IGNORECASE)
            name = re.search(r"New\s+Load\.(\S+)", line, flags=re.IGNORECASE).group(1)
            kw, kvar = shares[name]
            if "kW=" in line:
                line = re.sub(r"kW=" + _NUM, f"kW={format(kw, '.10g')}", line)
            if "kvar=" in line:
                line = re.sub(r"kvar=" + _NUM, f"kvar={format(kvar, '.10g')}", line)
        out.append(line)
    return out


def data_year_feeder(dst, source, feeder_name, repairs):
    """Take load growth out of dst, a copy of the feeder folder of a circuit folder made
    with growth on. Every .dss file of source (the SMART-DS feeder folder) other than
    Loads.dss and LoadShapes.dss replaces its copy, and is repaired as Phase 7b repairs
    it when repairs is true; Loads.dss is written again from Loads_original.dss
    (normalised_loads). LoadShapes.dss stays: a loadshape of a new customer is then
    defined and unused. The staged files of source are never written."""
    import smartds_repairs
    keep = ("loads.dss", "loadshapes.dss")
    for name in sorted(os.listdir(source)):
        if name.lower().endswith(".dss") and name.lower() not in keep and os.path.isfile(os.path.join(source, name)):
            shutil.copy2(os.path.join(source, name), os.path.join(dst, name))
    if repairs:
        smartds_repairs.repair_folder(dst, feeder_name)
    names = {name.lower(): name for name in os.listdir(dst)}
    if "loads_original.dss" not in names or "loads.dss" not in names:
        _fail(f"{dst} holds no Loads.dss with its Loads_original.dss; run Phase 7b again.")
    with open(os.path.join(dst, names["loads_original.dss"]), encoding="utf-8") as f:
        lines = normalised_loads(f.readlines())
    with open(os.path.join(dst, names["loads.dss"]), "w", encoding="utf-8") as f:
        f.writelines(lines)


def review_assignments(assign, review):
    """scenario_assignments.json of the no-adoption circuit: that of the baseline mix's
    circuit folder (assign) with no EV, PV or storage host, without the key growth, and
    with the key baseline_review: {band: [low, high], max_rounds}."""
    out = {k: v for k, v in assign.items() if k != "growth"}
    for key in ("ev_loads_uncontrolled", "ev_loads_controlled", "ev_loads", "storage_targets", "pv_targets"):
        out[key] = []
    for kind in ("pv", "storage"):
        out[kind] = {k: (dict(v, hosts=[]) if isinstance(v, dict) and "hosts" in v else v)
                     for k, v in (assign.get(kind) or {}).items()}
    out[KEY] = {"band": list(review["band"]), "max_rounds": review["max_rounds"]}
    return out


# ---------------------------------------------------------------------------
# The tables
# ---------------------------------------------------------------------------
def _csv_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _load_min(path):
    """{load: lowest voltage} of a load_voltage_loads.csv, EV legs left out."""
    return {r["load"]: float(r["v_pu_min"]) for r in _csv_rows(path) if r["ev_leg"].strip().lower() != "true"}


def _load_max(path):
    """{load: highest voltage} of a load_voltage_loads.csv, EV legs left out."""
    return {r["load"]: float(r["v_pu_max"]) for r in _csv_rows(path) if r["ev_leg"].strip().lower() != "true"}


def _over(load_max, high):
    """{customer: highest voltage} of the customers with a Load line above high
    (network_growth.customers_over)."""
    out = {}
    for load, v in load_max.items():
        if v > high:
            base = re.sub(r"_[0-9]+$", "", load)
            out[base] = max(v, out.get(base, v))
    return out


def _under(load_min, low):
    """{customer: lowest voltage} of the customers with a Load line below low; a
    customer is a load name without its _<n> leg suffix (network_growth.customers_under)."""
    out = {}
    for load, v in load_min.items():
        if v < low:
            base = re.sub(r"_[0-9]+$", "", load)
            out[base] = min(v, out.get(base, v))
    return out


def reason(rounds, max_rounds):
    """Why a limit is still over after the review, from the rows of the rounds table
    (round, step, converged, note): the solve check failed (the last row is a round that
    was undone), the rounds ended (max_rounds rounds were used), or no step applied, with
    the notes of the steps."""
    last = rounds[-1]
    if str(last["converged"]) == "0":
        return f"solve check failed: the solve after {last['step']} in round {last['round']} failed and the step " \
               f"was undone"
    used = sum(1 for r in rounds if str(r["round"]).isdigit() and str(r["round"]) != "0")
    if used >= max_rounds:
        return f"rounds ended: max_rounds is {max_rounds}"
    return "no step applied" + (f": {last['note']}" if last.get("note") else "")


def reasons(why, rounds, max_rounds):
    """({row of baseline_review_limits.csv: why it is still over}, {customer: why it is
    still outside the band}). why: the content of baseline_review_why.json, {limits:
    {limit of planning_limits.csv: reason}, points: {customer: reason}}; a limit it does
    not hold, and every limit when why is None, takes reason(rounds, max_rounds). A
    customer it does not hold takes the reason of its limit (unmet_rows)."""
    fallback = reason(rounds, max_rounds)
    limits = (why or {}).get("limits") or {}
    return ({row: limits.get(key) or fallback for row, key in LIMIT_KEYS.items()},
            dict((why or {}).get("points") or {}))


def limits_table(before, after, low, range_a_low, under_before, under_after, why, high=None, range_b_low=None,
                 under_b_before=None, under_b_after=None):
    """The rows of baseline_review_limits.csv. before and after: {limit: row of
    planning_limits.csv} of the first solve and of the last. low and high: the low and
    high value of the review's band; under_before and under_after: {customer: lowest
    voltage} below range_a_low, the low value of Range A; under_b_before and under_b_after:
    the same below range_b_low, the low value of Range B. Rows: customers_below_band,
    customers_below_range_a, customers_below_range_b (with range_b_low, under both bands),
    customers_above_band (with high), line, head, head_phase, transformer and
    regulator_tap (the regulators that spent a step at a tap limit, when
    planning_limits.csv holds the row), each with the count before, the count after, the
    worst element and value after and, when the limit is still over, why: one text for
    every row, or {row: text} (reasons). A customer below Range A and within the review's
    band is counted and not repaired. A customer below Range B is below the review's band
    under both bands, so its row takes the reason of customers_below_band."""
    def count(row):
        return int(float(row["elements_over"]))
    if not isinstance(why, dict):
        why = {row: why for row in LIMIT_KEYS}
    rows = []
    v = after["voltage_low"]
    rows.append({"limit": "customers_below_band", "setting": f"{low} pu", "checked": v["elements_checked"],
                 "before": count(before["voltage_low"]), "after": count(v), "worst_element": v["worst_element"],
                 "worst_value": v["worst_value"], "reason": why["customers_below_band"] if count(v) else ""})
    worst = min(under_after, key=lambda c: (under_after[c], c)) if under_after else ""
    within = sum(1 for value in under_after.values() if value >= low)
    note = ""
    if under_after:
        note = f"{within} within the review's band: counted, not repaired"
        if within < len(under_after):
            note += f"; {len(under_after) - within} below it: {why['customers_below_band']}"
    rows.append({"limit": "customers_below_range_a", "setting": f"{range_a_low} pu", "checked": v["elements_checked"],
                 "before": len(under_before), "after": len(under_after), "worst_element": worst,
                 "worst_value": under_after[worst] if worst else v["worst_value"], "reason": note})
    if range_b_low is not None:
        worst = min(under_b_after, key=lambda c: (under_b_after[c], c)) if under_b_after else ""
        rows.append({"limit": "customers_below_range_b", "setting": f"{range_b_low} pu",
                     "checked": v["elements_checked"], "before": len(under_b_before), "after": len(under_b_after),
                     "worst_element": worst, "worst_value": under_b_after[worst] if worst else v["worst_value"],
                     "reason": why["customers_below_band"] if under_b_after else ""})
    if high is not None and "voltage_high" in after:
        h = after["voltage_high"]
        rows.append({"limit": "customers_above_band", "setting": f"{high} pu", "checked": h["elements_checked"],
                     "before": count(before["voltage_high"]) if "voltage_high" in before else "",
                     "after": count(h),
                     "worst_element": h["worst_element"], "worst_value": h["worst_value"],
                     "reason": why["customers_above_band"] if count(h) else ""})
    for limit in ("line", "head", "head_phase", "transformer", "regulator_tap"):
        if limit not in after:
            continue
        a = after[limit]
        rows.append({"limit": limit, "setting": a["setting"], "checked": a["elements_checked"],
                     "before": count(before[limit]) if limit in before else "", "after": count(a),
                     "worst_element": a["worst_element"], "worst_value": a["worst_value"],
                     "reason": why[limit] if count(a) else ""})
    return rows


def unmet_rows(net, load_min, low, why, load_max=None, high=None, limits=None):
    """The rows of baseline_review_unmet.csv: each customer of net (network_growth.read_network
    of the reviewed circuit) with a Load line below low after the review, the lowest
    first, then, with load_max and high, each customer with a Load line above high, the
    highest first: its lowest and highest voltage, its service transformer (the first
    transformer above its bus that is no voltage regulator), the line nearest it (the
    first line above its bus) and why: one text for every customer, or {customer: text}
    (reasons), a customer it does not hold taking the reason of the row
    customers_below_band or customers_above_band of limits ({row: text})."""
    import growth
    rows = []
    under = _under(load_min, low)
    over = _over(load_max, high) if load_max is not None and high is not None else {}
    tops = _over(load_max, float("-inf")) if load_max is not None else {}
    lows = _under(load_min, float("inf"))
    order = sorted(under.items(), key=lambda t: (t[1], t[0])) + sorted(
        ((c, v) for c, v in over.items() if c not in under), key=lambda t: (-t[1], t[0]))
    for customer, value in order:
        line = transformer = ""
        entry = net["customers"].get(customer) or net["customers"].get(customer.lower())
        bus = entry["buses"][0] if entry and entry["buses"] else None
        while bus is not None and bus != net["source"]:
            step = net["parent"].get(bus)
            if step is None:
                break
            if step[0] == "line" and not line:
                line = step[1]["name"]
            if step[0] == "transformer" and not growth.is_regulator(step[1]):
                transformer = step[1]["name"]
                break
            bus = step[2]
        rows.append({"customer": customer, "lowest_voltage_pu": lows.get(customer, value),
                     "highest_voltage_pu": tops.get(customer, ""), "service_transformer": transformer,
                     "nearest_line": line, "reason": why if not isinstance(why, dict) else (
                         why.get(customer) or (limits or {}).get(
                             "customers_below_band" if customer in under else "customers_above_band", ""))})
    return rows


def _write(path, rows, columns):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# The items on the circuit folders
# ---------------------------------------------------------------------------
def feeder_texts(folder):
    """{file name: text} of the .dss files of a feeder folder of a circuit folder, the
    *_original* backups left out, line endings kept."""
    texts = {}
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith(".dss") and "_original" not in name.lower():
            with open(os.path.join(folder, name), encoding="utf-8", newline="") as f:
                texts[name] = f.read()
    return texts


def apply_to_folder(circuit_dir, feeder_name, items, catalog, substation, express, ng=None):
    """Build items on <circuit_dir>/<feeder_name>/ (network_growth.apply_items, with ng,
    the block network_growth of the growth settings, for the unit of a line regulator)
    and write <circuit_dir>/baseline_review_items.csv, one row per item. Returns the
    rows."""
    import network_growth
    table = os.path.join(circuit_dir, ITEMS_FILE)
    if os.path.exists(table):
        _fail(f"{table} exists: the items of the review are already in this circuit folder; run Phase 7b again.")
    folder = os.path.join(circuit_dir, feeder_name)
    try:
        changed, rows = network_growth.apply_items(feeder_texts(folder), [dict(i) for i in items], catalog,
                                                   substation, express, ng)
    except network_growth.NetworkGrowthError as e:
        _fail(f"{os.path.basename(circuit_dir)}: {e}.")
    for name, text in changed.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8", newline="") as f:
            f.write(text)
    _write(table, rows, APPLIED_COLUMNS)
    return rows


# ---------------------------------------------------------------------------
# The review of one feeder
# ---------------------------------------------------------------------------
def circuit_folders(root, feeder_name):
    """{mix: circuit folder name} of the circuit folders of feeder_name under root
    (<work_root>/7_circuit_instantiation): the folders <substation>_circuit_<n>_<mix> that
    hold the sub-folder feeder_name."""
    out = {}
    for name in sorted(os.listdir(root)):
        m = re.match(r"^.*_circuit_\d+_(.+)$", name)
        if m and os.path.isdir(os.path.join(root, name, feeder_name)):
            out[m.group(1)] = name
    return out


def run_deploy(folder, log):
    """Run the deploy in folder, its lines printed and written to log. Returns its exit
    code."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("DSS_NO_FORMS", "1")
    proc = subprocess.Popen([sys.executable, "-u", RUNNER], cwd=folder, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1, encoding="utf-8",
                            errors="replace")
    for line in proc.stdout:
        text = f"[{FOLDER}] {line}"
        try:
            print(text, end="")
        except UnicodeEncodeError:
            sys.stdout.write(text.encode("ascii", "ignore").decode("ascii"))
        log.write(text)
    return proc.wait()


def review_feeder(feeder_name, source, cfg, g, review, mix, catalog, log):
    """The review of one feeder (module docstring, steps 1 to 4). source: its SMART-DS
    feeder folder. Returns the line of the run log."""
    import network_growth
    root = resolve_work_path("7_circuit_instantiation")
    folders = circuit_folders(root, feeder_name)
    if mix not in folders:
        _fail(f"feeder {feeder_name} has no circuit folder of the mix {mix} in {root}; run Phase 7b again.")
    if feeder_name not in catalog["feeders"]:
        _fail(f"the catalog holds no feeder {feeder_name}; run phase growth again.")
    name = folders[mix]
    base = os.path.join(root, name)
    out = resolve_work_path(FOLDER, name)
    # 1. the no-adoption circuit of the data year, its profiles and its assignments
    os.makedirs(out)
    shutil.copytree(os.path.join(base, feeder_name), os.path.join(out, feeder_name))
    if growth_on(g):
        data_year_feeder(os.path.join(out, feeder_name), source, feeder_name, smartds_repairs_on(cfg))
    shutil.copytree(os.path.join(root, "profiles_use_bench", name),
                    resolve_work_path(FOLDER, "profiles_use_bench", name))
    with open(os.path.join(base, "scenario_assignments.json"), encoding="utf-8") as f:
        assign = review_assignments(json.load(f), review)
    with open(os.path.join(out, "scenario_assignments.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(assign, indent=2))
    shutil.copy2(os.path.join(base, RUNNER), os.path.join(out, RUNNER))
    # 2. the solve and the rounds
    code = run_deploy(out, log)
    if code != 0:
        _fail(f"the deploy of the no-adoption circuit of feeder {feeder_name} ended with exit code {code} in {out}.")
    # 3. the tables
    mcd = os.path.join(out, "ModifiedCircuitData")
    first = os.path.join(mcd, "round_0") if os.path.isdir(os.path.join(mcd, "round_0")) else mcd
    rounds = _csv_rows(os.path.join(mcd, "network_growth_rounds.csv"))
    shutil.copy2(os.path.join(mcd, "network_growth_rounds.csv"), os.path.join(out, ROUNDS_FILE))
    shutil.copy2(os.path.join(mcd, "network_growth.csv"), os.path.join(out, ITEMS_FILE))
    items = [{k: v for k, v in dict(item, mix="all").items() if k != "round"}
             for item in network_growth.read_built(os.path.join(mcd, network_growth.BUILT_FILE))]
    network_growth.write_built(os.path.join(out, BUILT_FILE), items)
    low, high = review["band"]
    range_a_low = float(g["planning_limits"]["voltage_bands"]["range_a"][0])
    range_b_low = float(g["planning_limits"]["voltage_bands"]["range_b"][0])
    before = {r["limit"]: r for r in _csv_rows(os.path.join(first, "planning_limits.csv"))}
    after = {r["limit"]: r for r in _csv_rows(os.path.join(mcd, "planning_limits.csv"))}
    min_before = _load_min(os.path.join(first, "load_voltage_loads.csv"))
    min_after = _load_min(os.path.join(mcd, "load_voltage_loads.csv"))
    max_after = _load_max(os.path.join(mcd, "load_voltage_loads.csv"))
    why = None
    if os.path.isfile(os.path.join(mcd, WHY_FILE)):
        with open(os.path.join(mcd, WHY_FILE), encoding="utf-8") as f:
            why = json.load(f)
    why_limits, why_customers = reasons(why, rounds, review["max_rounds"])
    limits = limits_table(before, after, low, range_a_low, _under(min_before, range_a_low),
                          _under(min_after, range_a_low), why_limits, high, range_b_low,
                          _under(min_before, range_b_low), _under(min_after, range_b_low))
    _write(os.path.join(out, LIMITS_FILE), limits, LIMIT_COLUMNS)
    net = network_growth.read_network("\n".join(feeder_texts(mcd).values()))
    unmet = unmet_rows(net, min_after, low, why_customers, max_after, high, why_limits)
    _write(os.path.join(out, UNMET_FILE), unmet, UNMET_COLUMNS)
    # 4. the items on every circuit folder of the feeder
    with open(os.path.join(mcd, EXPRESS_FILE), encoding="utf-8") as f:
        express = json.load(f)
    for folder in sorted(folders.values()):
        apply_to_folder(os.path.join(root, folder), feeder_name, items, catalog["feeders"][feeder_name],
                        catalog["substation"], express, g["network_growth"])
    used = sum(1 for r in rounds if str(r["round"]).isdigit() and str(r["round"]) != "0" and str(r["converged"]) == "1")
    by = {r["limit"]: r for r in limits}
    # the band's low value, then each of Range A and Range B that is not the band's: no level is printed twice
    below_levels = [("customers_below_band", low)] + [
        (key, value) for key, value in (("customers_below_range_a", range_a_low),
                                        ("customers_below_range_b", range_b_low)) if value != low]
    line = (f"[review] {feeder_name}: {len(items)} items built in {used} rounds, applied to {len(folders)} circuit "
            f"folders; " + "; ".join(f"{label} {by[key]['before']} -> {by[key]['after']}" for key, label in (
                *((key, f"customers below {value} pu") for key, value in below_levels),
                ("customers_above_band", f"customers above {high} pu"), ("line", "lines over"),
                ("head", "heads over"), ("head_phase", "heads over by phase"), ("transformer", "transformers over"),
                ("regulator_tap", "regulators at a tap limit")) if key in by)
            + f"; tables in {Path(out).as_posix()}")
    lines = [line]
    below = [r for r in unmet if r["lowest_voltage_pu"] < low]
    if below:
        lines.append(f"[WARN] baseline review: {feeder_name}: {len(below)} customers still below {low} pu, lowest "
                     f"{below[0]['lowest_voltage_pu']:.6g} pu at {below[0]['customer']} ({below[0]['reason']}); they "
                     f"are listed in {UNMET_FILE} and the run goes on.")
    above = unmet[len(below):]
    if above:
        lines.append(f"[WARN] baseline review: {feeder_name}: {len(above)} customers above {high} pu, highest "
                     f"{above[0]['highest_voltage_pu']:.6g} pu at {above[0]['customer']} ({above[0]['reason']}); they "
                     f"are listed in {UNMET_FILE} and the run goes on.")
    for key in ("line", "head", "head_phase", "transformer", "regulator_tap"):
        if key in by and by[key]["after"]:
            lines.append(f"[WARN] baseline review: {feeder_name}: limit {key} still over after the review: "
                         f"{by[key]['after']} of {by[key]['checked']}, worst {by[key]['worst_element']} "
                         f"({why_limits[key]}).")
    return lines


def main():
    g = growth_settings(load_growth())
    review = settings(g)
    if review["mode"] == "off":
        print('[review] baseline_review.mode is "off": no baseline review, nothing written.')
        return 0
    import smartds_repairs
    cfg = load_config()
    mixes_file = work_mixes_file(resolve_work_path("7_circuit_instantiation"))
    mix = baseline_mix(load_mixes(mixes_file))
    if mix is None:
        _fail(f"{mixes_file} holds no mix with 100 % baseline heating; the review solves the window of such a mix.")
    catalog_path = resolve_work_path("growth", "network_catalog.json")
    if not os.path.isfile(catalog_path):
        _fail(f"{catalog_path} is missing; run phase growth again (it writes the catalog when the review is on).")
    with open(catalog_path, encoding="utf-8") as f:
        catalog = json.load(f)
    out = resolve_work_path(FOLDER)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    lines = []
    with open(os.path.join(out, "run_log.txt"), "w", encoding="utf-8", buffering=1) as log:
        print(f"[review] baseline review: mode {review['mode']}, band {review['voltage_band']} {review['band']}, "
              f"max_rounds {review['max_rounds']}, baseline mix {mix}")
        for feeder_name, source in smartds_repairs.case_feeders(cfg):
            for line in review_feeder(feeder_name, source, cfg, g, review, mix, catalog, log):
                print(line)
                log.write(line + "\n")
                lines.append(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
