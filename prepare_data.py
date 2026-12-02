# -*- coding: utf-8 -*-
"""
prepare_data.py
---------------
Downloads the third-party input files that the repository does not hold, into folders
outside the repository, and checks each file against configs/data_manifest.yaml.

Run once from the repository root, after configs/local.yaml names the folders:

    python prepare_data.py [--only nhts ev_profiles tariffs]

Only three settings of pipeline_config.yaml read these files: ev_cars session_rows
(the NHTS weekday extracts and the check curve), ev_cars nhts_days (the NHTS weekday
and weekend extracts) and ev_control offpeak_start (the tariffs). A default run needs
none of them.

Inputs
- configs/local.yaml: nhts_extract_dir, ev_profiles_dir and tariffs_dir, the three
  folders to fill, each outside the repository. Optional: third_party_sources_dir, a
  folder that keeps the exact source copies, and openei_api_key_file, a text file that
  holds an OpenEI API key (only read when a rate has to be fetched).
- configs/data_manifest.yaml: for every file its source, its place and its SHA-256.

Parts (--only names one or more; the default is all three)
1. ev_profiles: the two Team-Nando EV-Demand-Profiles files. Each is taken from
   third_party_sources_dir when it is there with the manifest hash, else downloaded
   from the URL of the manifest, which is pinned to one commit. Written to
   ev_profiles_dir/without_daily_plug_in_factor/.
2. nhts: the four 2017 NHTS vehicle-day extracts. Csv.zip is taken from
   third_party_sources_dir or downloaded, its hash is checked, hhpub.csv, vehpub.csv
   and trippub.csv are unpacked to a temporary folder, and
   7_circuit_instantiation/build_nhts_extract.py builds the weekday and the weekend
   extracts into a temporary folder. The four hashes are checked before any file is
   copied to nhts_extract_dir, with the build record nhts2017_extract.yaml.
3. tariffs: the two URDB rates. Each rate file is taken from third_party_sources_dir
   when the hash of its rate record matches the manifest, else the rate is fetched by
   its label from the URDB API (version 7, detail=full, getpage=<label>) with the key
   of openei_api_key_file. Written to tariffs_dir as <STATE>_urdb_rate.json with rate,
   source_url, api_request and fetched_utc. The hash of a rate record is the SHA-256 of
   json.dumps(rate, sort_keys=True, ensure_ascii=False, separators=(",", ":")) encoded
   as UTF-8.

Rules
- A file already in place with the manifest hash is left alone.
- A file in place with another hash stops its part with a [FAIL] line that prints both
  hashes. Nothing is overwritten.
- A download whose hash differs from the manifest stops its part with a [FAIL] line
  that names the source.
- A key missing from configs/local.yaml stops only the part that needs it.
- The API key is never printed, logged or written; messages show api_key=REMOVED.
- Every downloaded source is also saved into third_party_sources_dir when that key is
  set and the folder holds no file of that name.

Exit code: 1 when any part printed [FAIL], 0 otherwise.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests
import yaml

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
LOCAL_PATH = os.path.join(REPO_ROOT, "configs", "local.yaml")
MANIFEST_PATH = os.path.join(REPO_ROOT, "configs", "data_manifest.yaml")
BUILD_NHTS = os.path.join(REPO_ROOT, "7_circuit_instantiation", "build_nhts_extract.py")
PARTS = ["ev_profiles", "nhts", "tariffs"]
# the key of configs/local.yaml that names the folder of each part
PART_KEYS = {"ev_profiles": "ev_profiles_dir", "nhts": "nhts_extract_dir", "tariffs": "tariffs_dir"}
NHTS_DAY_TYPES = ["weekday", "weekend"]
NHTS_RECORD = "nhts2017_extract.yaml"
CHUNK = 1 << 20


class Stop(Exception):
    """Raised by fail(): the part that was running stops."""


def fail(message):
    print(f"[FAIL] {message}")
    raise Stop(message)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def rate_record_hash(rate):
    """The SHA-256 of a URDB rate record, whatever the layout of the file that holds it."""
    text = json.dumps(rate, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rate_file_hash(path):
    """The rate-record hash of a saved rate file, or None when it holds no rate."""
    try:
        with open(path, encoding="utf-8") as f:
            return rate_record_hash(json.load(f)["rate"])
    except (ValueError, KeyError, TypeError):
        return None


def inside_repository(folder, repo=REPO_ROOT):
    """True when folder is the repository or lies inside it; the absolute paths are
    compared part by part, in lower case."""
    parts = os.path.abspath(folder).lower().rstrip(os.sep).split(os.sep)
    repo_parts = os.path.abspath(repo).lower().rstrip(os.sep).split(os.sep)
    return parts[:len(repo_parts)] == repo_parts


def folder_of(local, key):
    """The folder that key names in configs/local.yaml; stops the part when the key is
    not set or the folder is inside the repository."""
    folder = local.get(key)
    if not folder:
        fail(f"{key} is not set in configs/local.yaml.")
    if inside_repository(folder):
        fail(f"{key} {folder} is inside the repository; set a folder outside it.")
    return folder


def sources_folder(local):
    """third_party_sources_dir, or None when it is not set."""
    folder = local.get("third_party_sources_dir")
    if folder and inside_repository(folder):
        fail(f"third_party_sources_dir {folder} is inside the repository; set a folder outside it.")
    return folder or None


def in_place(path, expected, actual):
    """True when the file at path is there with the manifest hash. Stops the part when
    it is there with another hash; False when it is missing."""
    if not os.path.exists(path):
        return False
    if actual != expected:
        fail(f"{path} is in place with another hash: found {actual}, the manifest holds {expected}. "
             f"Nothing was overwritten; move the file away and run prepare_data.py again.")
    print(f"[OK] in place: {path}")
    return True


def download(url, path):
    """Save the body of url at path."""
    with requests.get(url, stream=True, timeout=300) as resp:
        resp.raise_for_status()
        with open(path, "wb") as f:
            for block in resp.iter_content(CHUNK):
                f.write(block)


def get_json(url):
    """The JSON body of url."""
    resp = requests.get(url, timeout=120)
    resp.raise_for_status()
    return resp.json()


def keep_source(path, sources, name):
    """Save a checked source into third_party_sources_dir when no file of that name is there."""
    if not sources:
        return
    kept = os.path.join(sources, name)
    if os.path.exists(kept):
        print(f"[WARN] {kept} differs from the manifest and was left as it is.")
        return
    os.makedirs(sources, exist_ok=True)
    shutil.copyfile(path, kept)
    print(f"[OK] source copy saved: {kept}")


def source_file(name, url, expected, sources, tmp):
    """The path of a source file with the manifest hash: the copy in
    third_party_sources_dir when it has that hash, else a download into tmp."""
    if sources:
        kept = os.path.join(sources, name)
        if os.path.exists(kept) and sha256_file(kept) == expected:
            print(f"[OK] source copy: {kept}")
            return kept
    path = os.path.join(tmp, name)
    print(f"Downloading {url}")
    try:
        download(url, path)
    except Exception as e:
        fail(f"Download failed: {url}: {type(e).__name__}: {e}")
    actual = sha256_file(path)
    if actual != expected:
        fail(f"The download from {url} has another hash: found {actual}, the manifest holds {expected}.")
    keep_source(path, sources, name)
    return path


def copy_checked(src, dst, expected):
    """Copy src to dst (a file that is not there) and check the hash of the copy."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    actual = sha256_file(dst)
    if actual != expected:
        fail(f"{dst} was written with another hash: found {actual}, the manifest holds {expected}.")
    print(f"[OK] written: {dst}")


def prepare_ev_profiles(local, manifest, tmp):
    folder = folder_of(local, "ev_profiles_dir")
    sources = sources_folder(local)
    for entry in manifest["ev_profiles"]["files"]:
        dst = os.path.join(folder, *entry["file"].split("/"))
        if in_place(dst, entry["sha256"], sha256_file(dst) if os.path.exists(dst) else None):
            continue
        name = entry["file"].split("/")[-1]
        copy_checked(source_file(name, entry["url"], entry["sha256"], sources, tmp), dst, entry["sha256"])


def prepare_nhts(local, manifest, tmp):
    folder = folder_of(local, "nhts_extract_dir")
    sources = sources_folder(local)
    part = manifest["nhts"]
    missing = []
    for entry in part["files"]:
        dst = os.path.join(folder, entry["file"])
        if not in_place(dst, entry["sha256"], sha256_file(dst) if os.path.exists(dst) else None):
            missing.append(entry)
    if not missing:
        return
    archive = part["archive"]
    zip_path = source_file(archive["file"], archive["url"], archive["sha256"], sources, tmp)
    csv_dir = os.path.join(tmp, "nhts_csv")
    built = os.path.join(tmp, "nhts_built")
    with zipfile.ZipFile(zip_path) as z:
        for member in archive["members"]:
            z.extract(member, csv_dir)
    for day_type in NHTS_DAY_TYPES:
        cmd = [sys.executable, BUILD_NHTS, "--day-type", day_type, "--csv-dir", csv_dir, "--out-dir", built]
        proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
        print(proc.stdout, end="")
        if proc.returncode != 0:
            print(proc.stderr, end="")
            fail(f"build_nhts_extract.py --day-type {day_type} ended with exit code {proc.returncode}.")
    for entry in part["files"]:
        actual = sha256_file(os.path.join(built, entry["file"]))
        if actual != entry["sha256"]:
            fail(f"The extract {entry['file']} built from {archive['url']} has another hash: "
                 f"found {actual}, the manifest holds {entry['sha256']}.")
    for entry in missing:
        copy_checked(os.path.join(built, entry["file"]), os.path.join(folder, entry["file"]), entry["sha256"])
    shutil.copyfile(os.path.join(built, NHTS_RECORD), os.path.join(folder, NHTS_RECORD))
    print(f"[OK] build record: {os.path.join(folder, NHTS_RECORD)}")


def read_api_key(local):
    key_file = local.get("openei_api_key_file")
    if not key_file:
        fail("openei_api_key_file is not set in configs/local.yaml.")
    if not os.path.exists(key_file):
        fail(f"The OpenEI key file named by openei_api_key_file does not exist: {key_file}")
    with open(key_file, encoding="utf-8") as f:
        key = f.read().strip()
    if not key:
        fail(f"The OpenEI key file is empty: {key_file}")
    return key


def fetch_rate(entry, api_url, local):
    """The rate file content of one rate fetched by its label, checked against the manifest."""
    key = read_api_key(local)
    params = {"version": 7, "format": "json", "api_key": key, "detail": "full", "getpage": entry["label"]}
    shown = f"{api_url}?{urlencode(dict(params, api_key='REMOVED'))}"
    print(f"Fetching {shown}")
    try:
        data = get_json(f"{api_url}?{urlencode(params)}")
    except Exception as e:
        fail(f"Request failed: {shown}: {type(e).__name__}: {str(e).replace(key, 'REMOVED')}")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != 1:
        fail(f"Request did not return one rate: {shown}")
    rate = items[0]
    actual = rate_record_hash(rate)
    if actual != entry["rate_record_sha256"]:
        fail(f"The rate fetched from {shown} has another rate-record hash: found {actual}, "
             f"the manifest holds {entry['rate_record_sha256']}.")
    return {"source_url": entry["source_url"], "api_request": shown,
            "fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "rate": rate}


def prepare_tariffs(local, manifest, tmp):
    folder = folder_of(local, "tariffs_dir")
    sources = sources_folder(local)
    part = manifest["tariffs"]
    stopped = False
    for entry in part["files"]:
        try:
            dst = os.path.join(folder, entry["file"])
            expected = entry["rate_record_sha256"]
            if in_place(dst, expected, rate_file_hash(dst) if os.path.exists(dst) else None):
                continue
            kept = os.path.join(sources, entry["file"]) if sources else None
            os.makedirs(folder, exist_ok=True)
            if kept and os.path.exists(kept) and rate_file_hash(kept) == expected:
                print(f"[OK] source copy: {kept}")
                shutil.copyfile(kept, dst)
            else:
                out = fetch_rate(entry, part["api_url"], local)
                path = os.path.join(tmp, entry["file"])
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(out, f, indent=1, sort_keys=True)
                    f.write("\n")
                shutil.copyfile(path, dst)
                keep_source(path, sources, entry["file"])
            if rate_file_hash(dst) != expected:
                fail(f"{dst} was written with another rate-record hash; the manifest holds {expected}.")
            print(f"[OK] written: {dst}")
        except Stop:
            stopped = True
    if stopped:
        raise Stop("tariffs")


PREPARE = {"ev_profiles": prepare_ev_profiles, "nhts": prepare_nhts, "tariffs": prepare_tariffs}


def run(local, manifest, parts):
    """Run the named parts. Returns the exit code: 1 when any part stopped, 0 otherwise."""
    failed = []
    for part in PARTS:
        if part not in parts:
            continue
        print(f"--- {part} ({PART_KEYS[part]}) ---")
        with tempfile.TemporaryDirectory() as tmp:
            try:
                PREPARE[part](local, manifest, tmp)
            except Stop:
                failed.append(part)
    if failed:
        print(f"prepare_data.py: stopped in {', '.join(failed)}.")
        return 1
    print("prepare_data.py: every file is in place with the manifest hash.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Download the third-party input files and check them "
                                                 "against configs/data_manifest.yaml.")
    parser.add_argument("--only", nargs="+", choices=sorted(PARTS), default=PARTS,
                        help="the parts to prepare (default: all three)")
    args = parser.parse_args(argv)
    if not os.path.exists(LOCAL_PATH):
        print(f"[FAIL] Missing {LOCAL_PATH}. Copy configs/local.yaml.example and set the folders.")
        return 1
    with open(LOCAL_PATH, encoding="utf-8") as f:
        local = yaml.safe_load(f) or {}
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    return run(local, manifest, args.only)


if __name__ == "__main__":
    sys.exit(main())
