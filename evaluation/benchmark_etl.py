"""1.3 ETL performance & resilience.

A. 92-day streaming replay (Publisher -> Pub/Sub Emulator -> collector ->
   DirectRunner -> verify -> raw load), one day per batch: per-day duration
   parsed from build/replay92/logs, stage breakdown from the BigQuery usage log
   (setup = start -> extract dry-run; extract_publish = query rows streamed to the
   emulator, recorded when the publisher's row generator ends; collect_transform_
   verify_load = collector, DirectRunner, accounting gate, raw load job;
   teardown = after the load job until the driver reports the day),
   linear fit duration ~ events, throughput and a 1-million-event estimate.
B. Transform stage alone: the real Beam pipeline (file mode, BundleBasedDirectRunner)
   on real events of 18/12/2020 exported from the raw table, at 1k, 10k, 56.7k
   and 113k events, with wall time and peak RSS (/usr/bin/time -l on macOS,
   /usr/bin/time -v on Linux).
C. Load stage alone: BigQuery load job of the 1-day pipeline output into a
   scratch dataset created and deleted by this script.
D. Warehouse stage: ``dbt run --full-refresh`` (full load of 19 models) with
   per-model timings from target/run_results.json.
E. Resilience: failed attempts and how they were recovered (from the logs).

Output: results/etl_performance.json, results/replay92_timing.csv,
results/directrunner_scaling.csv, results/dbt_run_models.csv
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone

import numpy as np

import _common as c
from test_pipeline_integrity import run_beam_file  # noqa: F401  (same runner flags)

LOGS = c.REPLAY92_DIR / "logs"
TZ = timezone(timedelta(hours=7))
SCRATCH_DATASET = "eval_scratch_etl"


# --------------------------------------------------------------------------- A
def _parse_driver(path, start_date):
    """Return {day: {'start': datetime, 'seconds': int, 'attempt': n}} and failures."""
    day_rows, failures, current = {}, [], start_date
    last_clock = None
    for line in path.read_text(errors="replace").splitlines():
        m = re.match(r"\[(\d{8})\] attempt (\d) started (\d\d):(\d\d):(\d\d)", line)
        if m:
            h, mi, s = map(int, m.group(3, 4, 5))
            clock = h * 3600 + mi * 60 + s
            if last_clock is not None and clock < last_clock:
                current += timedelta(days=1)
            last_clock = clock
            start = datetime(current.year, current.month, current.day, h, mi, s, tzinfo=TZ)
            day_rows.setdefault(m.group(1), {})["start"] = start
            day_rows[m.group(1)]["attempt"] = int(m.group(2))
            continue
        m = re.match(r"\[(\d{8})\] OK in (\d+)s", line)
        if m:
            day_rows[m.group(1)]["seconds"] = int(m.group(2))
            continue
        m = re.match(r"\[(\d{8})\] attempt (\d) FAILED after (\d+)s", line)
        if m:
            failures.append({"day": m.group(1), "attempt": int(m.group(2)),
                             "seconds": int(m.group(3)), "driver_log": path.name})
    return day_rows, failures


def part_a():
    run1, fail1 = _parse_driver(LOGS / "all.run1.out", datetime(2026, 12, 2))
    run2, fail2 = _parse_driver(LOGS / "all.out", datetime(2026, 12, 2))
    days = {}
    for d, v in run1.items():
        if "seconds" in v:
            days[d] = v
    for d, v in run2.items():
        if "seconds" in v:
            days[d] = v
    usage = [json.loads(line) for line in (LOGS / "bigquery_usage.jsonl").read_text().splitlines()
             if line.strip()]
    for u in usage:
        u["t"] = datetime.fromisoformat(u["recorded_at"])
    checkpoints = {p.stem: json.loads(p.read_text()) for p in (c.REPLAY92_DIR / "done").glob("*.json")}
    rows = []
    for day, v in sorted(days.items()):
        start = v["start"]
        end = start + timedelta(seconds=v["seconds"])
        win = [u for u in usage if start <= u["t"] <= end + timedelta(seconds=2)]
        t_dry = next((u["t"] for u in win if u["purpose"] == "source_extract_dry_run"), None)
        t_ext = next((u for u in win if u["purpose"] == "source_extract"), None)
        # the previous day's load record can land a few seconds into this window
        t_load = next((u["t"] for u in win if u["purpose"] == "raw_load"
                       and t_ext and u["t"] >= t_ext["t"]), None)
        cp = checkpoints[day]
        row = {"day": day, "events": cp["expected_events"], "valid": cp["valid_events"],
               "seconds": v["seconds"], "attempt": v["attempt"],
               "events_per_s": round(cp["expected_events"] / v["seconds"], 1),
               "extract_bytes_mib": round(t_ext["total_bytes_processed"] / c.MIB, 2) if t_ext else None}
        if t_dry and t_ext and t_load:
            row.update({
                "setup_s": round((t_dry - start).total_seconds(), 1),
                "extract_publish_s": round((t_ext["t"] - t_dry).total_seconds(), 1),
                "collect_transform_verify_load_s": round((t_load - t_ext["t"]).total_seconds(), 1),
                "teardown_s": max(0.0, round((end - t_load).total_seconds(), 1)),
            })
        rows.append(row)
    c.save_csv("replay92_timing", rows)
    ev = np.array([r["events"] for r in rows], float)
    sec = np.array([r["seconds"] for r in rows], float)
    slope, intercept = np.polyfit(ev, sec, 1)
    pred = slope * ev + intercept
    r2 = 1 - ((sec - pred) ** 2).sum() / ((sec - sec.mean()) ** 2).sum()
    stage_cols = ("setup_s", "extract_publish_s", "collect_transform_verify_load_s", "teardown_s")
    staged = [r for r in rows if "setup_s" in r]
    stage_mean = {k: round(float(np.mean([r[k] for r in staged])), 1) for k in stage_cols}
    total_events = int(sum(cp["expected_events"] for cp in checkpoints.values()))
    total_seconds = int(sec.sum())
    slowest = max(rows, key=lambda r: r["seconds"])
    fastest = min(rows, key=lambda r: r["seconds"])
    return {
        "days_with_timing": len(rows),
        "days_without_timing": sorted(set(checkpoints) - set(days)),
        "events_timed": int(ev.sum()), "seconds_timed": total_seconds,
        "hours_timed": round(total_seconds / 3600, 2),
        "events_all_92_days": total_events,
        "mean_seconds_per_day": round(float(sec.mean()), 1),
        "median_seconds_per_day": round(float(np.median(sec)), 1),
        "overall_events_per_s": round(float(ev.sum() / sec.sum()), 1),
        "slowest_day": slowest, "fastest_day": fastest,
        "fit_seconds_per_1k_events": round(slope * 1000, 3),
        "fit_fixed_overhead_s": round(intercept, 1), "fit_r2": round(float(r2), 3),
        "estimate_1M_events_single_batch_s": round(slope * 1e6 + intercept),
        "estimate_1M_events_at_observed_rate_s": round(1e6 / (ev.sum() / sec.sum())),
        "stage_mean_seconds": stage_mean, "days_with_stage_breakdown": len(staged),
        "status": "INFO",
    }


# --------------------------------------------------------------------------- B
def _export_day_events():
    path = c.WORK_DIR / "raw_events_20201218.jsonl"
    if path.exists() and path.stat().st_size > 0:
        return path
    df, m = c.query(f"SELECT TO_JSON_STRING(t) AS j FROM "
                    f"`{c.RAW_PROJECT}.{c.RAW_DATASET}.events_20201218` t "
                    f"ORDER BY event_timestamp", purpose="eval_etl_export_day",
                    max_bytes=c.PROJECT_GUARD_BYTES)
    path.write_text("\n".join(df.j) + "\n", encoding="utf-8")
    print(f"[export] {len(df)} events, {m['bytes_processed'] / c.MIB:.1f} MiB scanned")
    return path


def _make_input(base_lines, n):
    """First n events; beyond one day, copies get a new user id (not duplicates)."""
    out = []
    copy = 0
    while len(out) < n:
        for line in base_lines:
            if len(out) >= n:
                break
            if copy:
                e = json.loads(line)
                e["user_pseudo_id"] = f"{e.get('user_pseudo_id')}-copy{copy}"
                line = json.dumps(e)
            out.append(line)
        copy += 1
    path = c.WORK_DIR / f"beam_input_{n}.jsonl"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def _timed_beam(input_file, out_dir):
    if out_dir.exists():
        shutil.rmtree(out_dir)
    flag = "-l" if platform.system() == "Darwin" else "-v"
    cmd = ["/usr/bin/time", flag, c.python_for_beam(), "src/pipeline/dataflow_pipeline.py",
           f"--input_file={input_file}", "--output_dir", str(out_dir),
           "--dedup_window_sec", "600", "--project=local-project",
           "--use_bundle_direct_runner", "--runner=DirectRunner"]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=c.REPO_ROOT, capture_output=True, text=True)
    wall = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-2000:])
    rss = None
    m = re.search(r"(\d+)\s+maximum resident set size", proc.stderr)
    if m:
        rss = int(m.group(1)) / c.MIB          # macOS reports bytes
    m = re.search(r"Maximum resident set size \(kbytes\): (\d+)", proc.stderr)
    if m:
        rss = int(m.group(1)) / 1024           # Linux reports KiB
    return round(wall, 2), round(rss, 1) if rss else None


def part_b(sizes=(1_000, 10_000, 56_741, 113_482)):
    from scripts.verify_replay_output import validate_replay_outputs
    base = _export_day_events().read_text().splitlines()
    rows = []
    for n in sizes:
        inp = _make_input(base, n)
        out = c.WORK_DIR / f"beam_out_{n}"
        wall, rss = _timed_beam(inp, out)
        acc = validate_replay_outputs(out, n)
        rows.append({"events": n, "seconds": wall, "events_per_s": round(n / wall, 1),
                     "peak_rss_mib": rss, "valid": acc["valid_events"],
                     "dropped": acc["dropped_quality_events"], "dead_letter": acc["dead_letter_events"],
                     "accounting": c.status(acc["complete"])})
        print(f"   beam {n:>7} events: {wall:6.1f}s, peak RSS {rss} MiB, {acc['complete']}")
    c.save_csv("directrunner_scaling", rows)
    ev = np.array([r["events"] for r in rows], float)
    sec = np.array([r["seconds"] for r in rows], float)
    slope, intercept = np.polyfit(ev, sec, 1)
    predicted = slope * ev + intercept
    ss_res = float(np.sum((sec - predicted) ** 2))
    ss_tot = float(np.sum((sec - sec.mean()) ** 2))
    r2 = 1 - ss_res / ss_tot if ss_tot else 1.0
    return {"rows": rows, "fit_seconds_per_1k_events": round(slope * 1000, 3),
            "fit_fixed_overhead_s": round(intercept, 1),
            "fit_r2": round(r2, 4),
            "estimate_1M_events_s": round(slope * 1e6 + intercept),
            "status": c.status(all(r["accounting"] == "PASS" for r in rows))}


# --------------------------------------------------------------------------- C
def part_c():
    from google.api_core.exceptions import NotFound
    from scripts.load_raw_to_bigquery import load_from_jsonl
    client = c.client()
    ds = f"{c.PROJECT}.{SCRATCH_DATASET}"
    try:
        client.get_dataset(ds)
        return {"status": "SKIPPED", "reason": f"{ds} already exists; not touching it"}
    except NotFound:
        pass
    out = c.WORK_DIR / "beam_out_56741"
    if not out.exists():
        return {"status": "SKIPPED", "reason": "run part B first"}
    try:
        t0 = time.perf_counter()
        stats = load_from_jsonl(out, c.PROJECT, SCRATCH_DATASET, usage_log=c.USAGE_LOG)
        seconds = round(time.perf_counter() - t0, 2)
        table = client.get_table(f"{ds}.events_20201218")
        result = {"events_loaded": sum(stats.values()), "seconds_incl_dataset_create": seconds,
                  "table_rows": table.num_rows, "table_mib": round(table.num_bytes / c.MIB, 2),
                  "events_per_s": round(sum(stats.values()) / seconds, 1),
                  "status": c.status(table.num_rows == 56_741)}
    finally:
        client.delete_dataset(ds, delete_contents=True, not_found_ok=True)
    result["scratch_dataset_deleted"] = True
    return result


# --------------------------------------------------------------------------- D
def part_d():
    wh = c.REPO_ROOT / "src" / "warehouse"
    env = dict(os.environ, DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    t0 = time.perf_counter()
    proc = subprocess.run([c.dbt_executable(), "run", "--full-refresh", "--profiles-dir", "."],
                          cwd=wh, env=env, capture_output=True, text=True)
    wall = round(time.perf_counter() - t0, 2)
    rr = json.loads((wh / "target" / "run_results.json").read_text())
    shutil.copy(wh / "target" / "run_results.json", c.RESULTS_DIR / "dbt_run_results.json")
    rows = []
    for r in rr["results"]:
        name = r["unique_id"].split(".")[-1]
        layer = "staging" if name.startswith("stg_") else (
            "marts" if name in ("fct_daily_ecommerce", "fct_event_counts",
                                "fct_product_channel_daily", "fct_product_performance") else "core")
        resp = r.get("adapter_response") or {}
        rows.append({"model": name, "layer": layer, "status": r["status"].upper(),
                     "seconds": round(r["execution_time"], 2),
                     "bytes_processed_mib": round((resp.get("bytes_processed") or 0) / c.MIB, 1),
                     "rows_affected": resp.get("rows_affected")})
    c.save_csv("dbt_run_models", rows)
    by_layer = {}
    for r in rows:
        b = by_layer.setdefault(r["layer"], {"models": 0, "seconds_sum": 0.0, "bytes_mib": 0.0})
        b["models"] += 1
        b["seconds_sum"] = round(b["seconds_sum"] + r["seconds"], 2)
        b["bytes_mib"] = round(b["bytes_mib"] + r["bytes_processed_mib"], 1)
    return {"command": "dbt run --full-refresh", "wall_s": wall,
            "dbt_elapsed_s": round(rr.get("elapsed_time", 0), 2),
            "models": len(rows), "models_pass": sum(r["status"] == "SUCCESS" for r in rows),
            "by_layer": by_layer, "slowest": sorted(rows, key=lambda r: -r["seconds"])[:3],
            "load_strategy": "full refresh (table materialisation); raw layer is appended per day",
            "status": c.status(proc.returncode == 0)}


# --------------------------------------------------------------------------- E
def part_e():
    _, fail1 = _parse_driver(LOGS / "all.run1.out", datetime(2026, 12, 2))
    _, fail2 = _parse_driver(LOGS / "all.out", datetime(2026, 12, 2))
    events = [
        {"day": "20201101", "what": "attempts 1-2 stopped at start: publisher ImportError "
         "(google.cloud.pubsub_v1 missing in the venv)", "recovery": "installed a Beam/Pub/Sub venv, "
         "re-ran the day manually; checkpoint 31,272 = 31,258 + 14 + 0", "automatic": False},
        {"day": "20201124", "what": "attempt 1 failed after 309 s, attempt 2 after 258 s: collector "
         "'504 Deadline Exceeded' on pull/ack", "recovery": "root cause = ~25 orphan emulators on port "
         "8085 (watch_resources.py cannot stop processes on macOS). Killed orphans, added cleanup to "
         "the driver, re-ran: OK in 181 s", "automatic": False},
        {"day": "20201125", "what": "attempt 1 failed after 1,161 s ('503 failed to connect' "
         "after the 600 s client retry); attempt 2 interrupted for the fix", "recovery":
         "same fix, re-ran: OK in 171 s", "automatic": False},
    ]
    return {"driver_failures": fail1 + fail2, "incidents": events,
            "in_code_retries": "publisher retries publish errors and routes to the DLQ topic; "
                               "collector retries pull/ack before failing; the day driver retries a "
                               "failed day once. A failed day is never loaded (verify gate), so no "
                               "partial table exists.",
            "status": "INFO"}


def main():
    report = {"environment": c.environment_info()}
    for name, fn in (("A_replay92", part_a), ("B_transform_directrunner", part_b),
                     ("C_load_bigquery", part_c), ("D_dbt_full_refresh", part_d),
                     ("E_resilience", part_e)):
        print(f"== {name}")
        try:
            report[name] = fn()
        except Exception:
            import traceback
            report[name] = {"status": "ERROR", "error": traceback.format_exc()[-2500:]}
        print(f"   -> {report[name].get('status')}")
    c.save_json("etl_performance", report)


if __name__ == "__main__":
    main()
