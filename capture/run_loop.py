#!/usr/bin/env python3
"""Capture Citi Bike GBFS every 15 minutes and archive the MTA static GTFS daily.

File names carry the planned slot in UTC; captured_utc holds the actual time.
A file is written to pending/ first and removed only after its upload succeeds,
so a GitHub API failure does not lose a capture.
"""
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

API = os.environ.get("API_BASE", "https://api.github.com")
GBFS = os.environ.get("GBFS_BASE", "https://gbfs.citibikenyc.com/gbfs/en")
GTFS = os.environ.get("GTFS_BASE", "https://rrgtfsfeeds.s3.amazonaws.com")
REPO = os.environ["REPO"]
END = datetime.fromisoformat(os.environ["CAPTURE_END"])
SLOT = int(os.environ.get("SLOT_SECONDS", 900))
MAX_RUN = int(os.environ.get("MAX_RUN_SECONDS", 19500))
NY = ZoneInfo("America/New_York")
PENDING = Path("pending")
GTFS_FILES = ["gtfs_subway", "gtfs_supplemented", "gtfs_bx", "gtfs_b", "gtfs_m",
              "gtfs_q", "gtfs_si", "gtfs_busco"]
STATUS = ["station_id", "num_bikes_available", "num_ebikes_available",
          "num_bikes_disabled", "num_docks_available", "num_docks_disabled",
          "is_installed", "is_renting", "is_returning", "last_reported"]
INFO = ["station_id", "name", "lat", "lon", "capacity", "region_id"]

gh = requests.Session()
gh.headers.update({"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                   "Accept": "application/vnd.github+json"})
releases = {}


def now():
    return datetime.now(timezone.utc)


def log(msg):
    print(f"{now():%Y-%m-%dT%H:%M:%SZ} {msg}", flush=True)


def retry(fn, what, tries=4):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            log(f"WARNING {what}, attempt {i + 1}/{tries}: {e}")
            if i < tries - 1:
                time.sleep(min(5 * 2 ** i, SLOT / 10))
    return None


def get_json(url):
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    return r.json()


def snapshot(slot):
    def fetch():
        return get_json(f"{GBFS}/station_status.json"), get_json(f"{GBFS}/station_information.json")

    got = retry(fetch, "GBFS fetch")
    if got is None:
        log(f"ERROR slot {slot:%Y-%m-%d %H:%M} UTC missed")
        return
    t = now()
    status, info = got
    df = pd.DataFrame(status["data"]["stations"]).reindex(columns=STATUS)
    df["feed_last_updated"] = status.get("last_updated")
    df = df.merge(pd.DataFrame(info["data"]["stations"]).reindex(columns=INFO),
                  on="station_id", how="left")
    df["slot_utc"] = slot.isoformat()
    df["captured_utc"] = t.isoformat()
    df["captured_ny"] = t.astimezone(NY).isoformat()
    fmt = "%Y%m%d_%H%M" if SLOT >= 60 else "%Y%m%d_%H%M%S"
    df.to_parquet(PENDING / f"citibike_{slot.strftime(fmt)}_UTC.parquet", index=False)
    log(f"captured slot {slot:%Y-%m-%d %H:%M} UTC, {len(df)} stations")


def archive_gtfs():
    for name in GTFS_FILES:
        def fetch():
            r = requests.get(f"{GTFS}/{name}.zip", timeout=120)
            r.raise_for_status()
            if r.content[:2] != b"PK":
                raise ValueError("not a zip file")
            return r.content

        data = retry(fetch, name, tries=2)
        if data is None:
            log(f"ERROR {name} not archived today")
            continue
        sha = hashlib.sha256(data).hexdigest()[:10]
        # Named by content, so an unchanged feed is stored only once.
        if f"{name}_{sha}.zip" not in release("gtfs-mta")["names"]:
            (PENDING / f"{name}_{sha}.zip").write_bytes(data)
        log(f"{name}: {len(data):,} bytes, sha {sha}")


def release(tag):
    if tag in releases:
        return releases[tag]
    r = gh.get(f"{API}/repos/{REPO}/releases/tags/{tag}", timeout=30)
    if r.status_code == 404:
        r = gh.post(f"{API}/repos/{REPO}/releases", timeout=30,
                    json={"tag_name": tag, "name": tag, "body": "Automated capture."})
    r.raise_for_status()
    rel = r.json()
    names, page = set(), 1
    while True:
        a = gh.get(f"{API}/repos/{REPO}/releases/{rel['id']}/assets",
                   params={"per_page": 100, "page": page}, timeout=30)
        a.raise_for_status()
        names |= {x["name"] for x in a.json()}
        if len(a.json()) < 100:
            break
        page += 1
    releases[tag] = {"url": rel["upload_url"].split("{")[0], "names": names}
    return releases[tag]


def tag_for(name):
    """One release per ISO week, because a release holds at most 1,000 files."""
    if name.startswith("gtfs_"):
        return "gtfs-mta"
    day = datetime.strptime(name.split("_")[1], "%Y%m%d")
    y, w, _ = day.isocalendar()
    return f"citibike-{y}-W{w:02d}"


def upload_pending():
    for path in sorted(PENDING.iterdir()):
        def send():
            rel = release(tag_for(path.name))
            if path.name not in rel["names"]:
                r = gh.post(rel["url"], params={"name": path.name}, data=path.read_bytes(),
                            headers={"Content-Type": "application/octet-stream"}, timeout=180)
                if r.status_code != 422:  # 422: this name is already there
                    r.raise_for_status()
                rel["names"].add(path.name)
            return True

        if not retry(send, f"upload {path.name}", tries=2):
            return  # stays in pending/, tried again after the next slot
        path.unlink()


def safely(fn, *args):
    try:
        fn(*args)
    except Exception as e:
        log(f"ERROR {fn.__name__}: {e}")


def main():
    PENDING.mkdir(exist_ok=True)
    stop = now() + timedelta(seconds=MAX_RUN)
    slot = datetime.fromtimestamp(now().timestamp() // SLOT * SLOT, timezone.utc)
    if (now() - slot).total_seconds() > SLOT / 2:
        slot += timedelta(seconds=SLOT)
    gtfs_day = None
    while slot < END and slot < stop:
        time.sleep(max(0, (slot - now()).total_seconds()))
        safely(snapshot, slot)
        safely(upload_pending)
        if gtfs_day != now().date():
            safely(archive_gtfs)
            safely(upload_pending)
            gtfs_day = now().date()
        slot += timedelta(seconds=SLOT)
        while (now() - slot).total_seconds() > SLOT / 2:
            log(f"ERROR slot {slot:%Y-%m-%d %H:%M} UTC missed")
            slot += timedelta(seconds=SLOT)
    more = slot < END
    log(f"run finished, continue={more}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"continue={'true' if more else 'false'}\n")


if __name__ == "__main__":
    main()
