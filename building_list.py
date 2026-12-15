# -*- coding: utf-8 -*-
"""
building_list.py
----------------
A building list given by the caller (building_assignment in pipeline_config.yaml).

Under mode draw, the default, Phase 4 draws one building per load shape and this module
does nothing: every function below returns what it is given and no file is written.

Under mode given the caller's CSV names the buildings. Phase 4 (phase4_select.py) calls
assign() in place of the draw.

The file: UTF-8 CSV, a byte order mark is accepted, header
representative,shape,sector,bldg_id,count. One row per feeder, load shape and building:
- representative: the feeder, as the feeder registry names it;
- shape: the load shape as Parquet_Name of parsed_loads_SUMMARY.csv, <type>_<number>.parquet;
- sector: res or com, the prefix of shape;
- bldg_id: the EULP building id, a whole number;
- count: how many customers of the shape on that feeder take the building, 1 or more.
Rows of a feeder outside the case are printed and left out.

The checks, each with one [FAIL] message that lists every failing row of its kind:
1. format: the header, the field count, sector, whole numbers, no row given twice;
2. every bldg_id is in Matched_Buildings of its shape in the Phase 3 table of its sector
   (<work_root>/3_tolerance_matching/df_<com|res>_matches_out_<STATE>.csv);
3. per feeder and shape the counts add up to the existing customers of the shape. A
   customer is a load name without its _<n> leg suffix, as heating_split.read_loads counts
   it; its shape is that of its first loadshape in sorted order;
4. every shape with an existing customer on a feeder of the case has rows for that feeder.
   A shape whose matched set is empty has no rows: one line is printed and Phase 4 gives
   it no building, as the draw does.
A failed format check stops at once. Checks 2 to 4 are all made before the run stops.

ASSUMPTION: within a load shape the listed buildings go to the customers in a fixed order,
customers by name and buildings by bldg_id. The list fixes how many customers of a shape
take each building; another order moves buildings between customers of the same shape on
the same feeder.

Loadshape names. When all customers of a shape on a feeder take one building they keep the
SMART-DS loadshape name <type>_kw_<number>_pu. Otherwise each building of the shape gets
the loadshape name <type>_kw_<number>b<bldg_id>_pu on that feeder (own_loadshape), with
Parquet_Name <type>_<number>b<bldg_id>.parquet. A name that equals a loadshape name of the
case stops Phase 4.

Outputs of assign(), under <work_root>/4_quota_assignment/:
- <STATE>_building_assignment.csv, one row per existing customer with a load shape, by
  feeder in case order and customer name: Feeder, customer, shape, sector, bldg_id,
  loadshape. bldg_id is empty for a customer of a shape whose matched set is empty.
- <STATE>_final_commercial.csv and <STATE>_final_residential.csv, the lists the draw
  writes: the descriptor row of each listed building with Chosen_Parquet, one row per
  Parquet_Name and building, sorted by Parquet_Name and bldg_id. A commercial row comes
  from commercial_data_SELECT_STATES_FILTERED_<STATE>.csv, a residential row from the
  first income slice that holds the building, in the order the draw reads the slices.

The later phases read the customer table through the small functions at the end of this
file: the growth phase and Phase 5b narrow the final lists to the buildings of one feeder
(final_by_parquet, feeder_frames); Phase 5b writes one map and recipe row per feeder,
loadshape and building, REAL_LOAD_COUNT of a row being the shape's REAL_LOAD_COUNT times
the building's count over the sum of the shape's counts (split_count); the growth phase,
phase mix_days and Phase 7b read each feeder's Loads.dss and LoadShapes.dss with every
customer on its own loadshape (loads_text, loads_lines, customer_shapes, loadshape_lines,
relabel_folder); Phase 6 takes the kvar ratio of a loadshape from the SMART-DS parquet of
its shape (shape_parquet). The SMART-DS files are never written.
"""

import ast
import csv
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))
from pipeline_utils import (building_assignment, load_config, load_feeder_registry, resolve_config_path,
                            resolve_work_path)

LIST_HEADER = ["representative", "shape", "sector", "bldg_id", "count"]
TABLE_COLUMNS = ["Feeder", "customer", "shape", "sector", "bldg_id", "loadshape"]
SECTORS = {"com": "commercial", "res": "residential"}
# The income slices of the residential descriptors, in the order the draw reads them
# (select_representatives_impl.py, residential_scenario mid)
RESIDENTIAL_SLICES = ("mid", "high", "low", "not_available")
_LOADSHAPE = re.compile(r"^(.+)_kw_(.+)_pu$")


def given(cfg=None):
    """True under building_assignment.mode given. cfg: the loaded pipeline_config.yaml
    (None loads it)."""
    return building_assignment(load_config() if cfg is None else cfg)[0] == "given"


def table_path(state):
    """<work_root>/4_quota_assignment/<STATE>_building_assignment.csv."""
    return resolve_work_path("4_quota_assignment", f"{state}_building_assignment.csv")


# ----------------------------------------------------------------------------------
# Names
# ----------------------------------------------------------------------------------
def shape_of_loadshape(loadshape):
    """Parquet_Name of a yearly loadshape <type>_kw_<number>_pu: <type>_<number>.parquet.
    None for any other name."""
    m = _LOADSHAPE.match(loadshape or "")
    return f"{m.group(1)}_{m.group(2)}.parquet" if m else None


def loadshape_of_shape(shape):
    """The loadshape name of a Parquet_Name <type>_<number>.parquet: <type>_kw_<number>_pu."""
    prefix, number = os.path.splitext(shape)[0].split("_", 1)
    return f"{prefix}_kw_{number}_pu"


def own_loadshape(shape, bldg_id):
    """The loadshape name of building bldg_id of a shape with several buildings:
    <type>_kw_<number>b<bldg_id>_pu."""
    prefix, number = os.path.splitext(shape)[0].split("_", 1)
    return f"{prefix}_kw_{number}b{int(bldg_id)}_pu"


def split_count(value, count, total):
    """value x count / total, the share of a building in a count of its shape: a whole
    number as an int, any other as a float."""
    value, count, total = int(value), int(count), int(total)
    if (value * count) % total == 0:
        return (value * count) // total
    return value * count / total


def load_count(value):
    """A REAL_LOAD_COUNT as read from a table: an int when it is whole, else a float."""
    number = float(value)
    return int(number) if number.is_integer() else number


# ----------------------------------------------------------------------------------
# The caller's list
# ----------------------------------------------------------------------------------
def _whole(text):
    return text.isascii() and text.isdigit()


def read_list(path):
    """The rows of the caller's list at path, as dicts with row (its number in the file,
    header is row 1), representative, shape, sector, bldg_id (int) and count (int).
    Returns (rows, message): message is None, or the one [FAIL] message of the format
    check, with every failing row."""
    where = Path(path).as_posix()
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = list(csv.reader(f))
    if not lines or lines[0] != LIST_HEADER:
        found = ",".join(lines[0]) if lines else ""
        return [], f"[FAIL] building list {where} row 1: header is {found!r}; expected {','.join(LIST_HEADER)}."
    rows, bad, seen = [], [], {}
    for number, fields in enumerate(lines[1:], start=2):
        if not fields:
            continue
        if len(fields) != len(LIST_HEADER):
            bad.append(f"row {number}: {len(fields)} fields; expected {len(LIST_HEADER)}.")
            continue
        feeder, shape, sector, bldg_id, count = (value.strip() for value in fields)
        at = f"row {number} (feeder {feeder}, shape {shape})"
        problems = []
        if not feeder:
            problems.append("representative is empty")
        if sector not in SECTORS:
            problems.append(f"sector is {sector!r}; expected res or com")
        elif not (shape.startswith(sector + "_") and shape.endswith(".parquet")
                  and os.path.splitext(shape)[0].count("_") == 1 and len(shape) > len(sector) + 9):
            problems.append(f"shape is {shape!r}; expected {sector}_<number>.parquet, the sector as its prefix")
        if not _whole(bldg_id):
            problems.append(f"bldg_id is {bldg_id!r}; expected a whole number")
        if not _whole(count) or int(count) < 1:
            problems.append(f"count is {count!r}; expected a whole number, 1 or more")
        if problems:
            bad.append(f"{at}: {'; '.join(problems)}.")
            continue
        key = (feeder, shape, int(bldg_id))
        if key in seen:
            bad.append(f"{at}: bldg_id {int(bldg_id)} is given twice for this feeder and shape, "
                       f"in rows {seen[key]} and {number}.")
            continue
        seen[key] = number
        rows.append({"row": number, "representative": feeder, "shape": shape, "sector": sector,
                     "bldg_id": int(bldg_id), "count": int(count)})
    if bad:
        return rows, (f"[FAIL] building list {where}: {len(bad)} row(s) fail the format check.\n"
                      + "\n".join("  " + text for text in bad))
    if not rows:
        return rows, f"[FAIL] building list {where} has no data row."
    return rows, None


def read_customers(lines, with_load=False):
    """The customers of one feeder from the lines of its Loads.dss, as
    heating_split.read_loads reads them: {customer: sorted yearly loadshape names}. A
    customer is a load name without its _<n> leg suffix; the name 'load' is none
    (with_load keeps it, for the loadshape names its lines use)."""
    shapes = {}
    for raw in lines:
        line = raw.strip()
        if not line.lower().startswith("new load."):
            continue
        m_name = re.search(r"New\s+Load\.(\S+)", line, flags=re.IGNORECASE)
        if not m_name:
            continue
        base = re.sub(r"_[0-9]+$", "", m_name.group(1))
        if base == "load" and not with_load:
            continue
        m_yearly = re.search(r"\byearly=(\S+)", line, flags=re.IGNORECASE)
        shapes.setdefault(base, set())
        if m_yearly:
            shapes[base].add(m_yearly.group(1).strip())
    return {base: sorted(names) for base, names in shapes.items()}


def customers_by_shape(customers):
    """{shape: sorted customers} of {customer: sorted loadshape names}: a customer counts
    for the shape of its first loadshape in sorted order. A customer without a loadshape,
    or whose first loadshape is not <res|com>_kw_<number>_pu, is left out."""
    by_shape = {}
    for base in sorted(customers):
        shape = shape_of_loadshape(customers[base][0]) if customers[base] else None
        if shape is None or shape.split("_", 1)[0] not in SECTORS:
            continue
        by_shape.setdefault(shape, []).append(base)
    return by_shape


def check_list(rows, where, feeders, matched, real_counts):
    """Checks 2 to 4 of the caller's list. rows: read_list rows of the case's feeders;
    where: the file, as printed; feeders: {feeder: {shape: sorted customers}} in case
    order; matched: {shape: set of bldg_id} of the Phase 3 tables; real_counts:
    {(feeder, shape): REAL_LOAD_COUNT}. Returns (messages, notes): one [FAIL] message per
    failed check, and one line per shape whose matched set is empty."""
    messages, notes = [], []
    outside = [r for r in rows if r["bldg_id"] not in matched.get(r["shape"], set())]
    if outside:
        messages.append(
            f"[FAIL] building list {where}: {len(outside)} row(s) name a building outside the matched set of "
            f"its shape (Matched_Buildings of the Phase 3 table of its sector).\n" + "\n".join(
                f"  row {r['row']}: feeder {r['representative']}, shape {r['shape']}, bldg_id {r['bldg_id']}; "
                f"the matched set holds {len(matched.get(r['shape'], set()))} building(s)." for r in outside))
    listed = {}
    for r in rows:
        listed.setdefault((r["representative"], r["shape"]), []).append(r)
    sums, missing = [], []
    for feeder, by_shape in feeders.items():
        for shape in sorted(set(by_shape) | {s for f, s in listed if f == feeder}):
            n = len(by_shape.get(shape, []))
            group = listed.get((feeder, shape), [])
            rlc = real_counts.get((feeder, shape), "none")
            if not group:
                if matched.get(shape):
                    missing.append(f"  feeder {feeder}, shape {shape}: {n} existing customer(s), REAL_LOAD_COUNT "
                                   f"{rlc}; the matched set holds {len(matched[shape])} building(s).")
                else:
                    notes.append(f"[building list] feeder {feeder}, shape {shape}: the matched set is empty; no row "
                                 f"is expected and its {n} customer(s) get no building, as under draw.")
                continue
            total = sum(r["count"] for r in group)
            if total != n:
                sums.append(f"  feeder {feeder}, shape {shape}: the counts add up to {total} over {len(group)} "
                            f"row(s) (rows {', '.join(str(r['row']) for r in group)}); existing customers {n}; "
                            f"REAL_LOAD_COUNT {rlc}.")
    if sums:
        messages.append(f"[FAIL] building list {where}: the counts of {len(sums)} feeder and shape pair(s) do not "
                        f"add up to the existing customers of the shape.\n" + "\n".join(sums))
    if missing:
        messages.append(f"[FAIL] building list {where}: {len(missing)} shape(s) with existing customers have no "
                        f"row for their feeder.\n" + "\n".join(missing))
    return messages, notes


def assign_customers(rows, feeders):
    """The customer table of a checked list: rows of TABLE_COLUMNS, by feeder in the order
    of feeders and customer name. Per feeder and shape the customers sorted by name take
    the buildings sorted by bldg_id as numbers: the first count customers the first
    building, and so on. A shape with one building on the feeder keeps its SMART-DS
    loadshape name; each building of a shape with several gets own_loadshape. A customer
    of a shape without rows has an empty bldg_id and its SMART-DS loadshape name."""
    listed = {}
    for r in rows:
        listed.setdefault((r["representative"], r["shape"]), []).append(r)
    table = []
    for feeder, by_shape in feeders.items():
        of_customer = {}
        for shape, customers in by_shape.items():
            group = sorted(listed.get((feeder, shape), []), key=lambda r: r["bldg_id"])
            buildings = [r["bldg_id"] for r in group for _ in range(r["count"])]
            for i, customer in enumerate(sorted(customers)):
                bldg = buildings[i] if i < len(buildings) else ""
                name = own_loadshape(shape, bldg) if len(group) > 1 else loadshape_of_shape(shape)
                of_customer[customer] = [feeder, customer, shape, shape.split("_", 1)[0], bldg, name]
        table.extend(of_customer[c] for c in sorted(of_customer))
    return table


# ----------------------------------------------------------------------------------
# Phase 4 under given
# ----------------------------------------------------------------------------------
def case_feeders(cfg):
    """The feeder folders of the case, as Phase 7b finds them."""
    registry = load_feeder_registry()
    root = resolve_config_path(cfg["smart_ds_root"])
    skip = {int(n) for n in cfg.get("skip_circuits", [])}
    feeders = []
    for entry in registry["feeders"]:
        child = root / Path(entry["original_path"])
        names = {nm.lower() for nm in os.listdir(child)} if child.is_dir() else set()
        if "loads.dss" not in names or "loadshapes.dss" not in names or int(entry["circuit_id"]) in skip:
            continue
        feeders.append(child)
    if cfg.get("max_feeders") is not None:
        feeders = feeders[:int(cfg.get("max_feeders"))]
    return feeders


def _feeder_file(folder, name):
    return next((Path(folder) / nm for nm in os.listdir(folder) if nm.lower() == name), None)


def read_matched(state):
    """{shape: set of bldg_id} of the two Phase 3 tables of the case."""
    matched = {}
    for sector in SECTORS:
        path = resolve_work_path("3_tolerance_matching", f"df_{sector}_matches_out_{state}.csv")
        if not os.path.isfile(path):
            print(f"[FAIL] building list: {path} not found. Run phase 3 first.")
            sys.exit(1)
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                matched[r["Source_File"]] = {int(b) for b in ast.literal_eval(r["Matched_Buildings"])}
    return matched


def read_real_counts():
    """{(Feeder, Parquet_Name): REAL_LOAD_COUNT as written} of parsed_loads_SUMMARY.csv."""
    with open(resolve_work_path("parsed_loads_SUMMARY.csv"), encoding="utf-8", newline="") as f:
        return {(r["Feeder"], r["Parquet_Name"]): r["REAL_LOAD_COUNT"] for r in csv.DictReader(f)}


def _descriptor_rows(sector, state, buildings):
    """({bldg_id: descriptor row}, columns) for the buildings of one sector, read as the
    draw reads them."""
    import pandas as pd
    folder = resolve_work_path("4_quota_assignment")
    if sector == "com":
        names = [f"commercial_data_SELECT_STATES_FILTERED_{state}.csv"]
    else:
        names = [f"residential_data_SELECT_STATES_FILTERED_{tier}_{state}.csv" for tier in RESIDENTIAL_SLICES]
    found, columns = {}, None
    for name in names:
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            continue
        frame = pd.read_csv(path)
        frame = frame[frame["State"] == state]
        if columns is None:
            columns = list(frame.columns)
        position = {}
        for i, bldg in enumerate(frame["bldg_id"]):
            position.setdefault(int(bldg), i)
        for bldg in buildings:
            if bldg not in found and bldg in position:
                found[bldg] = frame.iloc[position[bldg]]
    return found, columns or []


def write_final_lists(state, table):
    """Write <STATE>_final_commercial.csv and <STATE>_final_residential.csv from the
    customer table: the descriptor row of each building with Chosen_Parquet, one row per
    Parquet_Name and building. Returns {sector: row count}."""
    import pandas as pd
    written = {}
    for sector, kind in SECTORS.items():
        pairs = sorted({(shape_of_loadshape(r[5]), int(r[4])) for r in table if r[3] == sector and r[4] != ""})
        rows_of, columns = _descriptor_rows(sector, state, {bldg for _, bldg in pairs})
        lost = sorted({bldg for _, bldg in pairs} - set(rows_of))
        if lost:
            print(f"[FAIL] building list: no descriptor row of state {state} in "
                  f"{resolve_work_path('4_quota_assignment')} for the {kind} building(s) "
                  f"{', '.join(str(b) for b in lost)}.")
            sys.exit(1)
        selected = []
        for parquet_name, bldg in pairs:
            row = rows_of[bldg].copy()
            row["Chosen_Parquet"] = parquet_name
            selected.append(row)
        final = pd.DataFrame(selected) if selected else pd.DataFrame(columns=columns + ["Chosen_Parquet"])
        final.to_csv(resolve_work_path("4_quota_assignment", f"{state}_final_{kind}.csv"), index=False)
        written[sector] = len(final)
    return written


def assign():
    """Phase 4 under given: read and check the caller's list, write the customer table and
    the two final lists (module docstring). Any failed check prints its [FAIL] message and
    exits 1."""
    cfg = load_config()
    _, path = building_assignment(cfg)
    state, where = cfg["state"], Path(path).as_posix()
    rows, message = read_list(path)
    if message:
        print(message)
        sys.exit(1)
    feeder_dirs = case_feeders(cfg)
    names = [f.name for f in feeder_dirs]
    others = {}
    for r in rows:
        if r["representative"] not in names:
            others[r["representative"]] = others.get(r["representative"], 0) + 1
    if others:
        print("[building list] rows for feeders outside this case, left out: "
              + ", ".join(f"{feeder} ({n} row(s))" for feeder, n in sorted(others.items())))
    rows = [r for r in rows if r["representative"] in names]
    customers, feeders, every_line, existing = {}, {}, {}, set()
    for feeder_dir in feeder_dirs:
        with open(_feeder_file(feeder_dir, "loads.dss"), encoding="utf-8") as f:
            lines = f.readlines()
        customers[feeder_dir.name] = read_customers(lines)
        every_line[feeder_dir.name] = read_customers(lines, with_load=True)
        feeders[feeder_dir.name] = customers_by_shape(customers[feeder_dir.name])
        existing |= {name for shapes in every_line[feeder_dir.name].values() for name in shapes}
        with open(_feeder_file(feeder_dir, "loadshapes.dss"), encoding="utf-8") as f:
            existing |= set(re.findall(r"(?im)^\s*New\s+Loadshape\.(\S+)", f.read()))
    messages, notes = check_list(rows, where, feeders, read_matched(state), read_real_counts())
    for note in notes:
        print(note)
    if messages:
        print("\n".join(messages))
        sys.exit(1)
    table = assign_customers(rows, feeders)
    # A loadshape name made here must be new to the case, and no Load line may be left on
    # the SMART-DS name of a shape whose customers all moved to names of their own
    clash = sorted({r[5] for r in table if r[5] != loadshape_of_shape(r[2]) and r[5] in existing})
    if clash:
        print(f"[FAIL] building list {where}: the loadshape name(s) {', '.join(clash)} made for a building of a "
              f"shape with several buildings are loadshape names of the case already.")
        sys.exit(1)
    stranded = []
    for feeder in names:
        moved = {r[1]: loadshape_of_shape(r[2]) for r in table if r[0] == feeder and r[5] != loadshape_of_shape(r[2])}
        gone = set(moved.values())
        for customer, shapes in sorted(every_line[feeder].items()):
            for name in shapes:
                if name in gone and moved.get(customer) != name:
                    stranded.append(f"  feeder {feeder}, load name {customer}: a Load line on loadshape {name}, "
                                    f"which is not the shape its building comes from.")
    if stranded:
        print(f"[FAIL] building list {where}: {len(stranded)} load name(s) have a Load line on a shape that the "
              f"list gives several buildings, and take no building from that shape.\n" + "\n".join(stranded))
        sys.exit(1)
    out = table_path(state)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(TABLE_COLUMNS)
        writer.writerows(table)
    for feeder in names:
        mine = [r for r in table if r[0] == feeder]
        per_shape = {}
        for r in mine:
            if r[4] != "":
                per_shape.setdefault(r[2], set()).add(r[4])
        sizes = {}
        for buildings in per_shape.values():
            sizes[len(buildings)] = sizes.get(len(buildings), 0) + 1
        several = sum(1 for shapes in customers[feeder].values() if len(shapes) > 1)
        print(f"[building list] feeder {feeder}: {len(mine)} customers on {len(feeders[feeder])} shapes, "
              f"{sum(1 for r in mine if r[4] != '')} with a building; shapes by number of buildings: "
              + (", ".join(f"{k} building(s)={sizes[k]}" for k in sorted(sizes)) or "none")
              + f"; customers whose legs name more than one loadshape: {several}")
    written = write_final_lists(state, table)
    print(f"[building list] {where}: checks passed. Written: {out} ({len(table)} rows), "
          f"{state}_final_commercial.csv ({written['com']} rows), {state}_final_residential.csv "
          f"({written['res']} rows)")


# ----------------------------------------------------------------------------------
# The customer table, as the later phases read it
# ----------------------------------------------------------------------------------
_TABLES = {}


class _Table:
    """The customer table of a given run, by feeder."""

    def __init__(self, rows):
        self.swaps, self.split, self.pairs, self.split_rows = {}, {}, {}, {}
        self.names, self.origin = set(), {}
        counts = {}
        for r in rows:
            feeder, shape, loadshape = r["Feeder"], r["shape"], r["loadshape"]
            self.swaps.setdefault(feeder, {})
            self.pairs.setdefault(feeder, set())
            if r["bldg_id"] == "":
                continue
            bldg, name = int(r["bldg_id"]), shape_of_loadshape(loadshape)
            self.pairs[feeder].add((name, bldg))
            self.names.add(name)
            self.origin[name] = shape
            counts[(feeder, shape, bldg, name)] = counts.get((feeder, shape, bldg, name), 0) + 1
            smartds = loadshape_of_shape(shape)
            if loadshape != smartds:
                # customer: (its SMART-DS loadshape name, its own loadshape name)
                self.swaps[feeder][r["customer"]] = (smartds, loadshape)
        for (feeder, shape, bldg, name), count in sorted(counts.items()):
            if name != shape:
                # shape: [(Parquet_Name of the building, bldg_id, customers)], by bldg_id
                self.split_rows.setdefault(feeder, {}).setdefault(shape, []).append((name, bldg, count))
                self.split.setdefault(feeder, {}).setdefault(loadshape_of_shape(shape), []).append(
                    loadshape_of_shape(name))


def _table(cfg):
    """The customer table of the run, None under draw. A given run without the table
    prints [FAIL] and exits 1."""
    if not given(cfg):
        return None
    path = table_path(cfg["state"])
    if not os.path.isfile(path):
        print(f"[FAIL] building_assignment.mode is given but {path} is missing. Run phase 4 first.")
        sys.exit(1)
    stamp = (path, os.path.getmtime(path), os.path.getsize(path))
    if stamp not in _TABLES:
        with open(path, encoding="utf-8", newline="") as f:
            _TABLES[stamp] = _Table(list(csv.DictReader(f)))
    return _TABLES[stamp]


def _relabel_load_line(line, swaps):
    if not line.strip().lower().startswith("new load."):
        return line
    m_name = re.search(r"New\s+Load\.(\S+)", line, flags=re.IGNORECASE)
    if not m_name:
        return line
    base = re.sub(r"_[0-9]+$", "", m_name.group(1))
    if base not in swaps:
        return line
    old, new = swaps[base]
    return re.sub(rf"(?i:(\byearly=)){re.escape(old)}(?=\s|$)", lambda m: m.group(1) + new, line)


def _relabel_loadshape_lines(lines, split):
    out = []
    for line in lines:
        m = None
        if line.strip().lower().startswith("new loadshape"):
            m = re.search(r"New\s+Loadshape\.(\S+)\s", line, flags=re.IGNORECASE)
        if not m or m.group(1) not in split:
            out.append(line)
            continue
        shape = m.group(1)
        ending = "\r\n" if line.endswith("\r\n") else "\n"
        body = line.rstrip("\r\n")
        copies = [body.replace(shape, own).replace(shape.replace("_kw_", "_kvar_"), own.replace("_kw_", "_kvar_"))
                  for own in split[shape]]
        out.extend(copy + ending for copy in copies[:-1])
        out.append(copies[-1] + line[len(body):])
    return out


def loads_lines(cfg, feeder, lines):
    """The lines of a feeder's Loads.dss with every customer on its own loadshape: the
    yearly= name of a customer of a shape with several buildings becomes the loadshape
    name of its building. Under draw, and for a feeder without such a shape, lines itself."""
    table = _table(cfg)
    swaps = table.swaps.get(feeder) if table else None
    if not swaps:
        return lines
    return [_relabel_load_line(line, swaps) for line in lines]


def loads_text(cfg, feeder, text):
    """loads_lines for the text of a Loads.dss."""
    table = _table(cfg)
    if not (table and table.swaps.get(feeder)):
        return text
    return "".join(loads_lines(cfg, feeder, text.splitlines(keepends=True)))


def loadshape_lines(cfg, feeder, lines):
    """The lines of a feeder's LoadShapes.dss with the New Loadshape line of every shape
    with several buildings replaced by one line per building, in bldg_id order, each with
    the loadshape name and the two file names of its building. Under draw, and for a
    feeder without such a shape, lines itself."""
    table = _table(cfg)
    split = table.split.get(feeder) if table else None
    if not split:
        return lines
    return _relabel_loadshape_lines(list(lines), split)


def customer_shapes(cfg, feeder, base_to_daily):
    """{customer: set of loadshape names} of heating_split.read_loads with every customer
    on its own loadshape. Under draw, and for a feeder without a shape with several
    buildings, base_to_daily itself."""
    table = _table(cfg)
    swaps = table.swaps.get(feeder) if table else None
    if not swaps:
        return base_to_daily
    return {base: {swaps[base][1] if base in swaps and name == swaps[base][0] else name for name in names}
            for base, names in base_to_daily.items()}


def relabel_folder(cfg, feeder, folder):
    """Phase 7b: rewrite Loads.dss and LoadShapes.dss of the circuit folder's copy of a
    feeder as loads_lines and loadshape_lines give them, with the line endings of the
    copy. Nothing is written under draw, or when no line changes."""
    table = _table(cfg)
    if not (table and table.swaps.get(feeder)):
        return
    for name, change in (("loads.dss", loads_lines), ("loadshapes.dss", loadshape_lines)):
        path = _feeder_file(folder, name)
        if path is None:
            continue
        with open(path, encoding="utf-8", newline="") as f:
            old = f.read().splitlines(keepends=True)
        new = change(cfg, feeder, old)
        if new != old:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.writelines(new)


def final_by_parquet(cfg, feeder, by_parquet, final_rows):
    """Phase growth: {Chosen_Parquet: row} of the final commercial rows for one feeder.
    Under given a Parquet_Name may have one row per feeder: the rows kept are those of the
    buildings the customer table gives the feeder under that name, and the rows whose name
    is not in the table (a building the growth phase added). Under draw, by_parquet itself."""
    table = _table(cfg)
    if table is None:
        return by_parquet
    pairs = table.pairs.get(feeder, set())
    return {r["Chosen_Parquet"]: r for r in final_rows
            if (r["Chosen_Parquet"], int(float(r["bldg_id"]))) in pairs or r["Chosen_Parquet"] not in table.names}


def feeder_frames(cfg, feeder, df_feeder, df_commercial, df_residential):
    """Phase 5b: the pivot rows of one feeder and the two final lists as its map rows
    need them. The row of a shape with several buildings becomes one row per building, in
    bldg_id order: Yearly_Number <number>b<bldg_id>, Parquet_Name of the building, and
    Count_of_Load_Name and REAL_LOAD_COUNT as split_count gives them; a shape with one
    building keeps its row as written. The final lists are narrowed as final_by_parquet
    narrows them. Under draw, the three frames themselves."""
    table = _table(cfg)
    if table is None:
        return df_feeder, df_commercial, df_residential
    import pandas as pd
    pairs = table.pairs.get(feeder, set())

    def narrow(frame):
        keep = [(name, int(bldg)) in pairs or name not in table.names
                for name, bldg in zip(frame["Chosen_Parquet"], frame["bldg_id"])]
        return frame[pd.Series(keep, index=frame.index, dtype=bool)]

    groups = table.split_rows.get(feeder)
    if groups:
        records = []
        for record in df_feeder.to_dict("records"):
            group = groups.get(record["Parquet_Name"])
            if not group:
                records.append(record)
                continue
            total = sum(count for _, _, count in group)
            for name, bldg, count in group:
                records.append(dict(record, Yearly_Number=f"{record['Yearly_Number']}b{bldg}", Parquet_Name=name,
                                    Count_of_Load_Name=split_count(record["Count_of_Load_Name"], count, total),
                                    REAL_LOAD_COUNT=split_count(record["REAL_LOAD_COUNT"], count, total)))
        df_feeder = pd.DataFrame({column: pd.Series([record[column] for record in records], dtype=object)
                                  for column in df_feeder.columns})
        for column in df_feeder.columns:
            # a column of whole numbers stays one; a share that is not whole is kept beside them
            if all(isinstance(value, int) and not isinstance(value, bool) for value in df_feeder[column]):
                df_feeder[column] = df_feeder[column].astype("int64")
    return df_feeder, narrow(df_commercial), narrow(df_residential)


def shape_parquet(cfg, parquet_name):
    """Phase 6: the SMART-DS load parquet of a Parquet_Name: that of its shape for the
    name of a building of a shape with several buildings, else parquet_name itself."""
    table = _table(cfg)
    if table is None:
        return parquet_name
    return table.origin.get(parquet_name, parquet_name)
