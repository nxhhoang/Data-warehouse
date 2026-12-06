"""2.2 Scalability: from one day (56.7 k events) to the full 92 days (4.29 M events).

A. Query layer: Q1-Q3 of benchmark_queries.py on Raw / Core / Mart / KPI views for
   windows of 1, 7, 31 and 92 days (2 runs each, cache off). Raw tables are
   date-sharded, so their scan grows with the window; core/marts are not
   partitioned (BigQuery Sandbox expiry, dbt var partition_tables=false), so
   they scan the whole table whatever the window.
B. Dashboard layer: in-memory filtering + KPI/funnel computation on the
   360 k-session frame for the same windows (median of 5).
C. Pipeline layer: collected from results/etl_performance.json (per-day replay
   and DirectRunner scaling), so this report holds one scaling table.

Output: results/scalability.json, results/scalability_queries.csv
"""

from __future__ import annotations

import json

import pandas as pd

import _common as c
from benchmark_queries import queries

WINDOWS = [("1 day", "2020-12-18", "2020-12-18"), ("7 days", "2020-12-12", "2020-12-18"),
           ("31 days", "2020-12-01", "2020-12-31"), ("92 days", "2020-11-01", "2021-01-31")]
QUERIES = ("Q1 Daily overview", "Q2 Channel comparison", "Q3 Funnel by device")


def part_a(runs=2):
    rows = []
    for label, start, end in WINDOWS:
        qs = queries(start, end)
        for qname in QUERIES:
            for layer, sql in qs[qname].items():
                if layer == "op":
                    continue
                est = c.dry_run_bytes(sql)
                m = c.timed_runs(sql, purpose=f"eval_scale_{layer}", runs=runs, max_bytes=c.EVAL_MAX_BYTES)
                rows.append({"window": label, "query": qname, "layer": layer,
                             "dry_run_mib": round(est / c.MIB, 2),
                             "bytes_processed_mib": round(m["bytes_processed"] / c.MIB, 2),
                             "latency_s_median": m["latency_s_median"],
                             "server_ms_median": m["server_ms_median"],
                             "within_128MiB": est <= c.PROJECT_GUARD_BYTES})
                print(f"   {label:>8} {qname:<24} {layer:<8} {m['latency_s_median']:>6}s "
                      f"{rows[-1]['bytes_processed_mib']:>9} MiB")
    c.save_csv("scalability_queries", rows)
    return rows


def part_b():
    from src.dashboard import kpi
    from src.dashboard.analysis import funnel
    from src.dashboard.filters import Filters, apply_filters
    sessions, products, info = c.dashboard_frames()
    rows = []
    for label, start, end in WINDOWS:
        f = Filters(start=pd.Timestamp(start), end=pd.Timestamp(end))
        sub = apply_filters(sessions, f)
        rows.append({
            "window": label, "sessions_in_window": len(sub),
            "filter_ms": c.median_time(lambda: apply_filters(sessions, f)),
            "summarize_ms": c.median_time(lambda: kpi.summarize(apply_filters(sessions, f))),
            "funnel_ms": c.median_time(lambda: funnel.funnel_table(apply_filters(sessions, f))),
            "breakdown_channel_ms": c.median_time(
                lambda: kpi.breakdown(apply_filters(sessions, f), "channel_group")),
        })
        print(f"   dashboard {label:>8}: {rows[-1]}")
    return {"frames": info, "rows": rows}


def part_c():
    path = c.RESULTS_DIR / "etl_performance.json"
    if not path.exists():
        return {"status": "SKIPPED"}
    etl = json.loads(path.read_text())
    a = etl.get("A_replay92", {})
    b = etl.get("B_transform_directrunner", {})
    timing = pd.read_csv(c.RESULTS_DIR / "replay92_timing.csv", dtype={"day": str})
    day = timing[timing.day == "20201218"].to_dict("records")
    return {
        "replay_one_day_20201218": day[0] if day else None,
        "replay_92_days": {k: a.get(k) for k in ("events_all_92_days", "seconds_timed", "hours_timed",
                                                  "overall_events_per_s", "fit_seconds_per_1k_events",
                                                  "fit_fixed_overhead_s", "fit_r2")},
        "directrunner_scaling": b.get("rows"),
    }


def main():
    report = {"environment": c.environment_info()}
    for name, fn in (("A_queries", part_a), ("B_dashboard_in_memory", part_b),
                     ("C_pipeline", part_c)):
        print(f"== {name}")
        try:
            report[name] = fn()
        except Exception:
            import traceback
            report[name] = {"status": "ERROR", "error": traceback.format_exc()[-2500:]}
    c.save_json("scalability", report)


if __name__ == "__main__":
    main()
