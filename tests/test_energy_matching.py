# -*- coding: utf-8 -*-
"""
test_energy_matching.py
-----------------------
Phase 3 (3_tolerance_matching/match_smartds_parquets_impl.py) on a small made-up feeder:
two commercial and two residential load shapes, four buildings per sector. The feeder is
matched both ways: by monthly peaks (matching_basis monthly_peak, the default) and by
annual energy (annual_energy). The two bases pick different buildings, the default
equals the result of the code before the setting, the tolerance ladder and its
extension hold under annual energy, the exact and fast methods agree, and a load shape
that lacks a month takes the sum over the months it has.

Run directly (no pytest needed): python tests/test_energy_matching.py
Or under pytest: pytest tests/test_energy_matching.py
"""
import os
import sys

import numpy as np
import pandas as pd
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "3_tolerance_matching"))
import match_smartds_parquets_impl as m3  # noqa: E402

YEAR = 2018          # 8,760 hours
MONTHS = range(1, 13)


def _shape(name, kind, average_kw, peak_by_month):
    return [{"Month": m, "Monthly_Average": average_kw, "Monthly_Peak": peak_by_month[m], "Source_File": name,
             "Type": kind} for m in MONTHS]


def _matches():
    """Four load shapes. Annual energy = Monthly_Average x 8,760 h."""
    winter = (12, 1, 2)
    rows = _shape("com_1.parquet", "com", 4.0, {m: 10.0 for m in MONTHS})           # 35,040 kWh
    rows += _shape("com_2.parquet", "com", 12.0, {m: 20.0 for m in MONTHS})         # 105,120 kWh
    rows += _shape("res_1.parquet", "res", 1.0, {m: 5.0 if m in winter else 4.0 for m in MONTHS})   # 8,760 kWh
    rows += _shape("res_2.parquet", "res", 1.5, {m: 3.0 if m in winter else 6.0 for m in MONTHS})   # 13,140 kWh
    return pd.DataFrame(rows)


def _commercial():
    """bldg_id, the peak of every month (kW), the annual electricity (kWh)."""
    rows = []
    for bldg, peak, kwh in ((101, 10.2, 70000.0), (102, 14.0, 35500.0), (103, 20.5, 60000.0), (104, 26.0, 104000.0)):
        row = {"bldg_id": bldg, "State": "TX", m3.ANNUAL_KWH_COL["com"]: kwh}
        row.update({col: peak for col in m3.MONTH_TO_PEAK_COL_COM.values()})
        rows.append(row)
    return pd.DataFrame(rows)


def _residential():
    """bldg_id, winter peak, summer peak (kW), the annual electricity (kWh)."""
    return pd.DataFrame([
        {"bldg_id": b, "State": "TX", "out.electricity.winter.peak.kw": w, "out.electricity.summer.peak.kw": s,
         m3.ANNUAL_KWH_COL["res"]: kwh}
        for b, w, s, kwh in ((201, 5.1, 4.1, 15000.0), (202, 7.0, 2.0, 8800.0), (203, 3.1, 6.1, 10500.0),
                             (204, 9.0, 9.0, 13000.0))])


def _picks(rows):
    return {r["Source_File"]: (r["Matched_Buildings"], r["Tolerance"]) for r in rows}


# The result of the code before the setting, computed at commit 553410d on the frames above.
BEFORE = {
    "com": [{"Source_File": "com_1.parquet", "State": "TX", "Matched_Buildings": [101], "Tolerance": 5},
            {"Source_File": "com_2.parquet", "State": "TX", "Matched_Buildings": [103], "Tolerance": 5}],
    "res": [{"Source_File": "res_1.parquet", "State": "TX", "Matched_Buildings": [201], "Tolerance": 5},
            {"Source_File": "res_2.parquet", "State": "TX", "Matched_Buildings": [203], "Tolerance": 5}],
}


def test_default_equals_the_result_before_the_setting():
    for method in ("exact", "fast"):
        assert m3.match_commercial(_matches(), _commercial(), method) == BEFORE["com"]
        assert m3.match_residential(_matches(), _residential(), method) == BEFORE["res"]
        assert m3.match_commercial(_matches(), _commercial(), method, "monthly_peak", YEAR) == BEFORE["com"]
        assert m3.match_residential(_matches(), _residential(), method, "monthly_peak", YEAR) == BEFORE["res"]
    with open(os.path.join(REPO_ROOT, "pipeline_config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    assert m3.matching_basis(cfg) == "monthly_peak"


def test_annual_energy_picks_other_buildings():
    for method in ("exact", "fast"):
        com = _picks(m3.match_commercial(_matches(), _commercial(), method, "annual_energy", YEAR))
        res = _picks(m3.match_residential(_matches(), _residential(), method, "annual_energy", YEAR))
        # 35,500 kWh is 1.3 % from 35,040 kWh; 104,000 kWh is 1.1 % from 105,120 kWh
        assert com == {"com_1.parquet": ([102], 5), "com_2.parquet": ([104], 5)}
        # 8,800 kWh is 0.5 % from 8,760 kWh; 13,000 kWh is 1.1 % from 13,140 kWh
        assert res == {"res_1.parquet": ([202], 5), "res_2.parquet": ([204], 5)}
    before = _picks(BEFORE["com"] + BEFORE["res"])
    now = dict(com, **res)
    assert all(now[sf][0] != before[sf][0] for sf in before)       # different picks under the two values
    # the output rows keep their columns
    rows = m3.match_commercial(_matches(), _commercial(), "exact", "annual_energy", YEAR)
    assert [list(r) for r in rows] == [["Source_File", "State", "Matched_Buildings", "Tolerance"]] * 2


def test_annual_energy_reference_is_average_times_hours():
    files, kwh = m3.annual_energy_refs(_matches(), "com", YEAR)
    assert list(files) == ["com_1.parquet", "com_2.parquet"]
    assert np.allclose(kwh, [4.0 * 8760, 12.0 * 8760])
    # a leap year has 24 more hours in February
    assert np.allclose(m3.annual_energy_refs(_matches(), "com", 2020)[1], [4.0 * 8784, 12.0 * 8784])
    # months of different averages: 2 kW in January (744 h), 1 kW in the other months
    frame = _matches()
    frame.loc[(frame["Source_File"] == "res_1.parquet") & (frame["Month"] == 1), "Monthly_Average"] = 2.0
    assert np.isclose(m3.annual_energy_refs(frame, "res", YEAR)[1][0], 8760.0 + 744.0)


def test_annual_energy_tolerance_ladder_and_its_extension():
    com = _commercial()
    # the nearest building is 12 % away: the ladder reaches 15
    com[m3.ANNUAL_KWH_COL["com"]] = [39244.8, 70000.0, 60000.0, 104000.0]
    for method in ("exact", "fast"):
        assert _picks(m3.match_commercial(_matches(), com, method, "annual_energy", YEAR))["com_1.parquet"] == \
            ([101], 15)
    # the nearest building is 71 % away, past the largest commercial tolerance of 50: the next step that matches
    com[m3.ANNUAL_KWH_COL["com"]] = [60000.0, 70000.0, 180000.0, 104000.0]
    for method in ("exact", "fast"):
        assert _picks(m3.match_commercial(_matches(), com, method, "annual_energy", YEAR))["com_1.parquet"] == \
            ([101], 75)
    # several buildings inside one tolerance are all matched, in the order of the metadata
    com[m3.ANNUAL_KWH_COL["com"]] = [35500.0, 34000.0, 36000.0, 104000.0]
    assert _picks(m3.match_commercial(_matches(), com, "exact", "annual_energy", YEAR))["com_1.parquet"] == \
        ([101, 102, 103], 5)


def test_a_load_shape_that_lacks_a_month():
    frame = _matches()
    frame = frame[~((frame["Source_File"] == "com_1.parquet") & (frame["Month"] == 2))]   # no February (672 h)
    files, kwh = m3.annual_energy_refs(frame, "com", YEAR)
    assert np.isclose(kwh[0], 4.0 * (8760 - 672)) and np.isclose(kwh[1], 12.0 * 8760)
    # the monthly peak basis leaves the month out and still matches
    assert _picks(m3.match_commercial(frame, _commercial(), "exact"))["com_1.parquet"] == ([101], 5)


def test_matching_basis_values_and_stops():
    assert m3.matching_basis({"matching_basis": "annual_energy"}) == "annual_energy"
    for bad in ({}, {"matching_basis": "energy"}, {"matching_basis": None}, {"matching_basis": True}):
        try:
            m3.matching_basis(bad)
            raise AssertionError(f"expected a stop for {bad}")
        except SystemExit as e:
            assert e.code == 1


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"[PASS] {name}")
    print(f"\n{len(tests)} passed")
