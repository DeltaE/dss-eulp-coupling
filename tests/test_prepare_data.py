# -*- coding: utf-8 -*-
"""
test_prepare_data.py
--------------------
prepare_data.py and configs/data_manifest.yaml on temporary folders, with no network:
the manifest against the files of release v1.0.0 (read from the tag through git), the
pinned URLs and labels, the rules for a file in place, a download with another hash,
the source copies, a missing key, the API key in the output, and the folders inside
the repository. Also the three folders in run_case.build_env, the readers of the
Phase 7 scripts, and build_nhts_extract.py with --csv-dir and --out-dir on small
hand-made tables.

Run under pytest: pytest tests/test_prepare_data.py
"""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest
import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

RELEASE = "v1.0.0"
PHASE7 = "7_circuit_instantiation"
# where release v1.0.0 tracked the files of each configs/local.yaml key
RELEASE_FOLDERS = {"nhts_extract_dir": f"{PHASE7}/data_ev_cars", "ev_profiles_dir": f"{PHASE7}/data_ev",
                   "tariffs_dir": f"{PHASE7}/data_tariffs"}
DEPLOY = os.path.join(REPO_ROOT, PHASE7, "power_flow_sim_daily_EV_STO_DG_deploy.py")
KEY = "MADEUPKEY0123456789"


def _module():
    import prepare_data
    return prepare_data


def _manifest():
    with open(os.path.join(REPO_ROOT, "configs", "data_manifest.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def _entries(manifest):
    return [e for part in ("nhts", "ev_profiles", "tariffs") for e in manifest[part]["files"]]


def _release_file(key, name):
    """The bytes of a file as release v1.0.0 tracked it; skips the test when git or the
    tag is not available (a source archive or a shallow clone)."""
    proc = subprocess.run(["git", "-C", REPO_ROOT, "show", f"{RELEASE}:{RELEASE_FOLDERS[key]}/{name}"],
                          capture_output=True)
    if proc.returncode != 0:
        pytest.skip(f"git cannot read tag {RELEASE} in this copy of the repository")
    return proc.stdout


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _run(local, manifest, parts):
    """prepare_data.run with its output captured. Returns (exit code, output)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = _module().run(local, manifest, parts)
    return code, out.getvalue()


def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("no request is expected")
    monkeypatch.setattr(_module(), "download", refuse)
    monkeypatch.setattr(_module(), "get_json", refuse)


def _small_manifest():
    """A manifest of made-up files: two EV profiles, two extracts and one rate."""
    rate = {"label": "abc", "energyratestructure": [[{"rate": 0.1}]]}
    return {
        "ev_profiles": {"files": [
            {"key": "ev_profiles_dir", "file": "without_daily_plug_in_factor/a b.csv",
             "url": "https://example.org/a%20b.csv", "sha256": _sha(b"profile a\n")},
            {"key": "ev_profiles_dir", "file": "without_daily_plug_in_factor/c.csv",
             "url": "https://example.org/c.csv", "sha256": _sha(b"profile c\n")}]},
        "nhts": {"archive": {"file": "Csv.zip", "url": "https://example.org/Csv.zip", "sha256": _sha(b"zip"),
                             "members": ["hhpub.csv", "vehpub.csv", "trippub.csv"]},
                 "files": [{"key": "nhts_extract_dir", "file": "NC_days.csv", "sha256": _sha(b"nc\n")},
                           {"key": "nhts_extract_dir", "file": "TX_days.csv", "sha256": _sha(b"tx\n")}]},
        "tariffs": {"api_url": "https://example.org/utility_rates", "files": [
            {"key": "tariffs_dir", "file": "NC_urdb_rate.json", "state": "NC", "label": "abc",
             "source_url": "https://example.org/rate/view/abc",
             "rate_record_sha256": _module().rate_record_hash(rate)}]},
    }, rate


def _put(folder, name, data):
    path = os.path.join(folder, *name.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _read(path):
    with open(path, "rb") as f:
        return f.read()


# ---------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------
def test_manifest_lists_eight_files_and_the_archive():
    manifest = _manifest()
    entries = _entries(manifest)
    assert len(entries) == 8
    assert [e["key"] for e in entries] == ["nhts_extract_dir"] * 4 + ["ev_profiles_dir"] * 2 + ["tariffs_dir"] * 2
    for e in entries + [manifest["nhts"]["archive"]]:
        assert re.fullmatch(r"[0-9a-f]{64}", e["sha256"]) and e["bytes"] > 0 and e["terms"]
        assert (e.get("url") or e.get("source_url")).startswith("https://")
    assert manifest["nhts"]["archive"]["members"] == ["hhpub.csv", "vehpub.csv", "trippub.csv"]
    assert len({e["sha256"] for e in entries}) == 8


def test_manifest_hashes_equal_the_files_of_the_release():
    """The eight hashes and sizes of the manifest are those of the files that release
    v1.0.0 tracked."""
    for e in _entries(_manifest()):
        data = _release_file(e["key"], e["file"])
        assert _sha(data) == e["sha256"], e["file"]
        assert len(data) == e["bytes"], e["file"]


def test_rate_record_hashes_equal_the_files_of_the_release():
    """rate_record_sha256 is the hash of the rate record of each rate file of release
    v1.0.0, and each label and source URL is the one of that record."""
    for e in _manifest()["tariffs"]["files"]:
        saved = json.loads(_release_file(e["key"], e["file"]).decode("utf-8"))
        assert _module().rate_record_hash(saved["rate"]) == e["rate_record_sha256"]
        assert saved["rate"]["label"] == e["label"]
        assert saved["source_url"] == e["source_url"]


def test_manifest_pins_the_ev_profiles_and_the_rate_labels():
    """The two EV profile URLs hold the commit that ev_inputs.yaml names as the source
    of the check curve, and each rate is named by its label."""
    manifest = _manifest()
    with open(os.path.join(REPO_ROOT, PHASE7, "data_ev_cars", "ev_inputs.yaml"), encoding="utf-8") as f:
        curve = yaml.safe_load(f)["check_curve"]
    commit = re.search(r"commit ([0-9a-f]{40})", curve["source"]).group(1)
    files = manifest["ev_profiles"]["files"]
    assert [e["file"] for e in files] == [f"{curve['folder']}/{curve['typical']}", f"{curve['folder']}/{curve['stress']}"]
    for e in files:
        assert e["commit"] == commit
        assert e["url"].startswith(f"https://raw.githubusercontent.com/Team-Nando/EV-Demand-Profiles/{commit}/")
    rates = manifest["tariffs"]["files"]
    assert [e["state"] for e in rates] == ["NC", "TX"]
    for e in rates:
        assert re.fullmatch(r"[0-9a-f]{24}", e["label"]) and e["source_url"].endswith("/" + e["label"])
        assert e["file"] == f"{e['state']}_urdb_rate.json"
    assert manifest["tariffs"]["api_url"] == "https://api.openei.org/utility_rates"


def test_rate_record_hash_ignores_the_layout_of_the_file():
    rate = {"b": [1, 2.5, None], "a": {"z": "x", "y": True}}
    again = json.loads(json.dumps(rate, indent=4, sort_keys=False))
    module = _module()
    assert module.rate_record_hash(rate) == module.rate_record_hash(again)
    assert module.rate_record_hash(rate) != module.rate_record_hash(dict(rate, b=[1, 2.5]))
    text = json.dumps(rate, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert module.rate_record_hash(rate) == _sha(text.encode("utf-8"))


# ---------------------------------------------------------------------------
# The rules of prepare_data.py
# ---------------------------------------------------------------------------
def test_file_in_place_with_another_hash_stops_and_is_kept(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    manifest, _ = _small_manifest()
    folder = str(tmp_path / "ev_profiles")
    wrong = _put(folder, "without_daily_plug_in_factor/a b.csv", b"something else\n")
    stamp = os.stat(wrong).st_mtime_ns
    code, out = _run({"ev_profiles_dir": folder}, manifest, ["ev_profiles"])
    assert code == 1
    assert "[FAIL]" in out and _sha(b"something else\n") in out and _sha(b"profile a\n") in out
    assert _read(wrong) == b"something else\n" and os.stat(wrong).st_mtime_ns == stamp
    assert not os.path.exists(os.path.join(folder, "without_daily_plug_in_factor", "c.csv"))


def test_file_in_place_with_the_manifest_hash_is_left_alone(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    manifest, rate = _small_manifest()
    local = {"ev_profiles_dir": str(tmp_path / "ev"), "nhts_extract_dir": str(tmp_path / "nhts"),
             "tariffs_dir": str(tmp_path / "tariffs")}
    paths = [_put(local["ev_profiles_dir"], "without_daily_plug_in_factor/a b.csv", b"profile a\n"),
             _put(local["ev_profiles_dir"], "without_daily_plug_in_factor/c.csv", b"profile c\n"),
             _put(local["nhts_extract_dir"], "NC_days.csv", b"nc\n"),
             _put(local["nhts_extract_dir"], "TX_days.csv", b"tx\n"),
             _put(local["tariffs_dir"], "NC_urdb_rate.json",
                  json.dumps({"rate": rate, "fetched_utc": "another time"}, indent=3).encode("utf-8"))]
    before = [(os.stat(p).st_mtime_ns, _read(p)) for p in paths]
    code, out = _run(local, manifest, ["ev_profiles", "nhts", "tariffs"])
    assert code == 0, out
    assert out.count("[OK] in place") == 5 and "[FAIL]" not in out
    assert [(os.stat(p).st_mtime_ns, _read(p)) for p in paths] == before


def test_tariff_in_place_with_another_rate_stops_and_is_kept(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    manifest, rate = _small_manifest()
    folder = str(tmp_path / "tariffs")
    other = json.dumps({"rate": dict(rate, label="other")}).encode("utf-8")
    path = _put(folder, "NC_urdb_rate.json", other)
    code, out = _run({"tariffs_dir": folder}, manifest, ["tariffs"])
    assert code == 1 and "[FAIL]" in out and manifest["tariffs"]["files"][0]["rate_record_sha256"] in out
    assert _read(path) == other


def test_download_with_another_hash_stops_and_names_the_source(tmp_path, monkeypatch):
    module = _module()
    manifest, _ = _small_manifest()
    local = {"ev_profiles_dir": str(tmp_path / "ev"), "third_party_sources_dir": str(tmp_path / "sources")}

    def changed(url, path):
        with open(path, "wb") as f:
            f.write(b"the source changed\n")
    monkeypatch.setattr(module, "download", changed)
    code, out = _run(local, manifest, ["ev_profiles"])
    assert code == 1
    assert "[FAIL] The download from https://example.org/a%20b.csv has another hash" in out
    assert _sha(b"the source changed\n") in out and _sha(b"profile a\n") in out
    assert not os.path.exists(local["ev_profiles_dir"]) or not os.listdir(local["ev_profiles_dir"])
    assert not os.path.exists(local["third_party_sources_dir"])


def test_download_is_placed_and_saved_as_a_source_copy(tmp_path, monkeypatch):
    module = _module()
    manifest, _ = _small_manifest()
    local = {"ev_profiles_dir": str(tmp_path / "ev"), "third_party_sources_dir": str(tmp_path / "sources")}
    body = {"https://example.org/a%20b.csv": b"profile a\n", "https://example.org/c.csv": b"profile c\n"}
    asked = []

    def serve(url, path):
        asked.append(url)
        with open(path, "wb") as f:
            f.write(body[url])
    monkeypatch.setattr(module, "download", serve)
    code, out = _run(local, manifest, ["ev_profiles"])
    assert code == 0, out
    assert asked == list(body)
    assert _read(os.path.join(local["ev_profiles_dir"], "without_daily_plug_in_factor", "a b.csv")) == b"profile a\n"
    assert _read(os.path.join(local["third_party_sources_dir"], "a b.csv")) == b"profile a\n"
    assert _read(os.path.join(local["third_party_sources_dir"], "c.csv")) == b"profile c\n"


def test_source_copy_with_the_manifest_hash_replaces_the_download(tmp_path, monkeypatch):
    module = _module()
    manifest, rate = _small_manifest()
    sources = str(tmp_path / "sources")
    local = {"ev_profiles_dir": str(tmp_path / "ev"), "tariffs_dir": str(tmp_path / "tariffs"),
             "third_party_sources_dir": sources}
    _put(sources, "a b.csv", b"profile a\n")
    _put(sources, "c.csv", b"not the file of the manifest\n")
    saved = json.dumps({"rate": rate, "source_url": "u", "fetched_utc": "t"}).encode("utf-8")
    _put(sources, "NC_urdb_rate.json", saved)
    asked = []

    def serve(url, path):
        asked.append(url)
        with open(path, "wb") as f:
            f.write(b"profile c\n")
    monkeypatch.setattr(module, "download", serve)
    monkeypatch.setattr(module, "get_json", lambda url: (_ for _ in ()).throw(AssertionError("no request")))
    code, out = _run(local, manifest, ["ev_profiles", "tariffs"])
    assert code == 0, out
    assert asked == ["https://example.org/c.csv"]
    # the source copy with another hash is not overwritten
    assert _read(os.path.join(sources, "c.csv")) == b"not the file of the manifest\n" and "[WARN]" in out
    assert _read(os.path.join(local["tariffs_dir"], "NC_urdb_rate.json")) == saved


def test_missing_key_stops_only_its_part(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    manifest, _ = _small_manifest()
    folder = str(tmp_path / "ev")
    _put(folder, "without_daily_plug_in_factor/a b.csv", b"profile a\n")
    _put(folder, "without_daily_plug_in_factor/c.csv", b"profile c\n")
    code, out = _run({"ev_profiles_dir": folder}, manifest, ["ev_profiles", "nhts", "tariffs"])
    assert code == 1
    assert out.count("[OK] in place") == 2
    assert "[FAIL] nhts_extract_dir is not set in configs/local.yaml." in out
    assert "[FAIL] tariffs_dir is not set in configs/local.yaml." in out
    assert "ev_profiles_dir is not set" not in out
    assert "stopped in nhts, tariffs." in out
    code, out = _run({"ev_profiles_dir": folder}, manifest, ["ev_profiles"])
    assert code == 0 and "[FAIL]" not in out


def test_rate_without_a_key_file_stops_the_fetch_only(tmp_path, monkeypatch):
    """The rate needs the key only when it has to be fetched."""
    _no_network(monkeypatch)
    manifest, rate = _small_manifest()
    folder = str(tmp_path / "tariffs")
    code, out = _run({"tariffs_dir": folder}, manifest, ["tariffs"])
    assert code == 1 and "[FAIL] openei_api_key_file is not set in configs/local.yaml." in out
    _put(folder, "NC_urdb_rate.json", json.dumps({"rate": rate}).encode("utf-8"))
    code, out = _run({"tariffs_dir": folder}, manifest, ["tariffs"])
    assert code == 0 and "[FAIL]" not in out


def test_api_key_is_never_printed_or_written(tmp_path, monkeypatch):
    module = _module()
    manifest, rate = _small_manifest()
    key_file = _put(str(tmp_path), "key.txt", (KEY + "\n").encode("utf-8"))
    local = {"tariffs_dir": str(tmp_path / "tariffs"), "openei_api_key_file": key_file,
             "third_party_sources_dir": str(tmp_path / "sources")}
    asked = []

    def refuse(url):
        asked.append(url)
        raise RuntimeError(f"403 Client Error: Forbidden for url: {url}")
    monkeypatch.setattr(module, "get_json", refuse)
    code, out = _run(local, manifest, ["tariffs"])
    assert code == 1 and KEY in asked[0] and "getpage=abc" in asked[0] and "detail=full" in asked[0]
    assert KEY not in out and "api_key=REMOVED" in out and "[FAIL] Request failed" in out

    # a rate with another record stops and writes nothing
    monkeypatch.setattr(module, "get_json", lambda url: {"items": [dict(rate, label="other")]})
    code, out = _run(local, manifest, ["tariffs"])
    assert code == 1 and KEY not in out and "has another rate-record hash" in out
    assert not os.listdir(local["tariffs_dir"])

    monkeypatch.setattr(module, "get_json", lambda url: {"items": [rate]})
    code, out = _run(local, manifest, ["tariffs"])
    assert code == 0, out
    assert KEY not in out
    for folder in (local["tariffs_dir"], local["third_party_sources_dir"]):
        text = _read(os.path.join(folder, "NC_urdb_rate.json")).decode("utf-8")
        saved = json.loads(text)
        assert KEY not in text and "api_key=REMOVED" in saved["api_request"]
        assert saved["rate"] == rate and saved["source_url"] == "https://example.org/rate/view/abc"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", saved["fetched_utc"])


def test_folder_inside_the_repository_is_refused(monkeypatch):
    _no_network(monkeypatch)
    manifest, _ = _small_manifest()
    inside = os.path.join(REPO_ROOT, PHASE7, "data_ev")
    code, out = _run({"ev_profiles_dir": inside}, manifest, ["ev_profiles"])
    assert code == 1 and "is inside the repository" in out
    assert not os.path.exists(inside)
    outside = tempfile.mkdtemp()
    try:
        _put(outside, "without_daily_plug_in_factor/a b.csv", b"profile a\n")
        _put(outside, "without_daily_plug_in_factor/c.csv", b"profile c\n")
        local = {"ev_profiles_dir": outside, "third_party_sources_dir": os.path.join(REPO_ROOT, "sources")}
        code, out = _run(local, manifest, ["ev_profiles"])
        assert code == 1 and "third_party_sources_dir" in out and "is inside the repository" in out
    finally:
        shutil.rmtree(outside)


def test_only_argument():
    module = _module()
    proc = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "prepare_data.py"), "--only", "other"],
                          capture_output=True, text=True)
    assert proc.returncode == 2 and "invalid choice" in proc.stderr
    assert sorted(module.PARTS) == ["ev_profiles", "nhts", "tariffs"] == sorted(module.PART_KEYS)


# ---------------------------------------------------------------------------
# The three folders in run_case.py and in the Phase 7 scripts
# ---------------------------------------------------------------------------
NEW_VARIABLES = {"nhts_extract_dir": "PIPELINE_NHTS_EXTRACT_DIR", "ev_profiles_dir": "PIPELINE_EV_PROFILES_DIR",
                 "tariffs_dir": "PIPELINE_TARIFFS_DIR"}


def _build_env(local):
    import run_case
    resolved = {"base_env": {"PYTHONHASHSEED": "0"}, "work_root": "ws", "donor_state": "NC",
                "runs_root": "runs", "smart_ds_root": "sds", "max_feeders": "null",
                "parquet_root": "pq", "eulp_metadata_root": "meta", "eulp_download_date": "2025-03-30",
                "mixes_file": "mixes.yaml", "pv_profile_file": "pv.csv", "local": local}
    return run_case.build_env(resolved, "summer")


def test_build_env_sets_no_new_variable_without_the_keys():
    env = _build_env({})
    assert not [name for name in NEW_VARIABLES.values() if name in env]
    env = _build_env({"third_party_sources_dir": "sources", "openei_api_key_file": "key.txt"})
    assert not [name for name in NEW_VARIABLES.values() if name in env]
    assert "PIPELINE_THIRD_PARTY_SOURCES_DIR" not in env


def test_build_env_passes_the_three_folders():
    env = _build_env({"nhts_extract_dir": "a/nhts", "ev_profiles_dir": "a/ev", "tariffs_dir": "a/tariffs"})
    assert env["PIPELINE_NHTS_EXTRACT_DIR"] == "a/nhts"
    assert env["PIPELINE_EV_PROFILES_DIR"] == "a/ev"
    assert env["PIPELINE_TARIFFS_DIR"] == "a/tariffs"
    env = _build_env({"tariffs_dir": "a/tariffs"})
    assert env["PIPELINE_TARIFFS_DIR"] == "a/tariffs" and "PIPELINE_NHTS_EXTRACT_DIR" not in env


def test_load_config_maps_the_three_folders(monkeypatch):
    from pipeline_utils import RUN_VALUES, load_config
    for key, name in NEW_VARIABLES.items():
        assert RUN_VALUES[key] == name
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("PIPELINE_SETTINGS_DIR", raising=False)
    assert not [key for key in NEW_VARIABLES if key in load_config()]
    monkeypatch.setenv("PIPELINE_TARIFFS_DIR", "a/tariffs")
    cfg = load_config()
    assert cfg["tariffs_dir"] == "a/tariffs" and "nhts_extract_dir" not in cfg


def test_phase7_scripts_read_the_three_folders():
    """The deploy reads the extracts, the check curve and the tariffs from the three
    folders and names prepare_data.py when one is missing; no Phase 7 script reads or
    copies the folders the release tracked."""
    with open(DEPLOY, encoding="utf-8") as f:
        deploy = f.read()
    for key in NEW_VARIABLES:
        assert f'CFG["{key}"] if "{key}" in CFG else None' in deploy
        assert f"needs {key} in configs/local.yaml" in deploy
    assert deploy.split('"""', 2)[2].count("(prepare_data.py)") == 5
    assert '"data_tariffs"' not in deploy and "fetch_tou_rates.py first" not in deploy
    assert 'os.path.join(ROOT, "data_ev_cars", NHTS_EXTRACT_FILE' not in deploy
    assert "process_vehicle_data(ev_profiles_dir," in deploy
    for name in (os.path.join(PHASE7, "instantiate_circuits.py"), "bridge_phase5c_to_phase7.py"):
        with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
            code = [line for line in f.read().split('"""', 2)[2].splitlines() if not line.lstrip().startswith("#")]
        assert not [line for line in code if "data_ev" in line and "data_ev_cars" not in line], name
    with open(os.path.join(REPO_ROOT, PHASE7, "data_ev_cars", "ev_inputs.yaml"), encoding="utf-8") as f:
        assert yaml.safe_load(f)["check_curve"]["folder"] == "without_daily_plug_in_factor"


def test_check_curve_is_read_under_the_profiles_folder(tmp_path):
    sys.path.insert(0, os.path.join(REPO_ROOT, PHASE7, "deployer_modules"))
    from pfs_ev_base_profiles import process_vehicle_data
    rows = "".join(f"{i},{float(i // 15)}\n" for i in range(1440))
    _put(str(tmp_path), "without_daily_plug_in_factor/curve.csv", (",kW\n" + rows).encode("utf-8"))
    curve = process_vehicle_data(str(tmp_path), "without_daily_plug_in_factor", "curve.csv")
    assert curve == [float(i) for i in range(96)]


# ---------------------------------------------------------------------------
# build_nhts_extract.py with --csv-dir and --out-dir
# ---------------------------------------------------------------------------
def _nhts_tables(folder):
    _put(folder, "hhpub.csv", b"HOUSEID,TDAYDATE\n1,201704\n2,201705\n")
    _put(folder, "vehpub.csv", b"HOUSEID,VEHID,VEHTYPE,HHSTATE,TRAVDAY,WTHHFIN\n"
                               b"1,01,01,NC,02,10.5\n1,02,01,NC,07,10.5\n2,01,02,TX,03,20.25\n2,02,03,TX,01,20.25\n")
    _put(folder, "trippub.csv", b"HOUSEID,VEHID,STRTTIME,ENDTIME,WHYFROM,WHYTO,DRVR_FLG,TRPMILES\n"
                                b"1,01,0800,0830,01,03,01,10\n1,01,1700,1730,03,01,01,10\n"
                                b"2,01,0900,0915,01,04,01,5\n2,01,1200,1215,04,01,01,5\n")


def _build_nhts(*args):
    script = os.path.join(REPO_ROOT, PHASE7, "build_nhts_extract.py")
    return subprocess.run([sys.executable, script, *args], capture_output=True, text=True, cwd=REPO_ROOT)


def test_build_nhts_extract_writes_to_the_output_folder_only(tmp_path):
    """Both day types go to --out-dir with LF line ends and the build record; the tracked
    record nhts2017_extract.yaml keeps its bytes."""
    src, out = str(tmp_path / "csv"), str(tmp_path / "out")
    _nhts_tables(src)
    record = os.path.join(REPO_ROOT, PHASE7, "data_ev_cars", "nhts2017_extract.yaml")
    before = _read(record)
    for day_type in ("weekday", "weekend"):
        proc = _build_nhts("--day-type", day_type, "--csv-dir", src, "--out-dir", out)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _read(record) == before
    assert sorted(os.listdir(out)) == ["NC_nhts2017_vehicle_days.csv", "NC_nhts2017_vehicle_days_weekend.csv",
                                       "TX_nhts2017_vehicle_days.csv", "TX_nhts2017_vehicle_days_weekend.csv",
                                       "nhts2017_extract.yaml"]
    for name in os.listdir(out):
        if name.endswith(".csv"):
            assert b"\r" not in _read(os.path.join(out, name)), name
    lines = _read(os.path.join(out, "NC_nhts2017_vehicle_days.csv")).decode("utf-8").split("\n")
    assert len(lines) == 3 and lines[2] == ""
    assert lines[1] == "1,1,201704,02,10.5,i,1050,480,870,20,2,0,1,510,510:510"
    with open(os.path.join(out, "nhts2017_extract.yaml"), encoding="utf-8") as f:
        built = yaml.safe_load(f)
    assert built["rows_per_state_and_class"]["TX"] == {"i": 1, "ii": 0, "iii": 0, "iv": 0}
    assert built["weekend"]["rows_per_state_and_class"]["NC"] == {"i": 0, "ii": 1, "iii": 0, "iv": 0}


def test_build_nhts_extract_refuses_a_folder_inside_the_repository(tmp_path):
    src = str(tmp_path / "csv")
    _nhts_tables(src)
    inside = os.path.join(REPO_ROOT, PHASE7, "data_ev_cars", "made_up_output")
    proc = _build_nhts("--csv-dir", src, "--out-dir", inside)
    assert proc.returncode == 1 and "[FAIL]" in proc.stdout and "inside the repository" in proc.stdout
    assert not os.path.exists(inside)
