# NYC multimodal coverage: data capture

Citi Bike station availability every 15 minutes, plus the MTA static GTFS feeds
(subway and all bus feeds, including MTA Bus Company), checked daily.

* `citibike-YYYY-Www` releases: one Parquet file per slot. `slot_utc` is the planned
  time, `captured_utc` the actual time, `captured_ny` the New York local time.
* `gtfs-mta` release: each distinct version of each feed, named by content hash.
* `data-gbfs-nyc-20260817-20260824` release: the August 2026 attempt. It is irregular
  (97 captures in the week of 24 to 30 August) and is not used for the analysis.

To change the end date, edit `CAPTURE_END` in `.github/workflows/capture.yml`.
