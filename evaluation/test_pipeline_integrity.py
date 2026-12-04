"""1.1 Completeness & accuracy of the Extract -> Transform -> Load chain.

Checks, in order:

A. Existing unit/integration tests of the pipeline (reused from tests/).
B. Offline fixture run of the real Beam pipeline (9 events) and the accounting
   rule of scripts/verify_replay_output.py: expected = valid + dropped + DLQ.
C. 92-day replay checkpoints (build/replay92/done/*.json): the same rule per
   day, and per-day agreement Public source -> checkpoint -> Raw table ->
   core.fct_events.
D. Layer-to-layer reconciliation Raw -> Staging -> Core -> Marts -> KPI views
   (events, sessions, orders, revenue, item rows).
E. Primary-key uniqueness and foreign-key integrity of facts/dimensions.
F. Live ``dbt test`` (5 singular tests).

Output: results/pipeline_integrity.json, results/replay92_days.csv,
results/layer_reconciliation.csv.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import _common as c
from scripts.verify_replay_output import validate_replay_outputs

P, RAW = c.PROJECT, f"{c.RAW_PROJECT}.{c.RAW_DATASET}"
FIXTURE = c.REPO_ROOT / "tests" / "fixtures" / "ga4_events_sample.jsonl"


def run_beam_file(input_file, out_dir, window=600):
    """Run src/pipeline/dataflow_pipeline.py in file (batch) mode; return seconds."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    cmd = [c.python_for_beam(), "src/pipeline/dataflow_pipeline.py",
           f"--input_file={input_file}", "--output_dir", str(out_dir),
           "--dedup_window_sec", str(window), "--project=local-project",
           # Same runner as scripts/run_emulator_replay.sh; the plain DirectRunner
           # of Beam 2.78 switches to PrismRunner and downloads a binary.
           "--use_bundle_direct_runner", "--runner=DirectRunner"]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, cwd=c.REPO_ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-3000:])
    return round(time.perf_counter() - t0, 2)


def part_a():
    return c.run_pytest(["tests/test_pipeline_transforms.py", "tests/test_replay_output.py",
                         "tests/test_raw_load.py", "tests/test_collect_broker_replay.py",
                         "tests/test_publisher.py", "tests/test_replay_script.py",
                         "tests/test_item_revenue_reconciliation_sql.py",
                         "tests/test_report_kpi_sql.py"], "pipeline")


def part_b():
    out = c.WORK_DIR / "fixture_out"
    seconds = run_beam_file(FIXTURE, out)
    summary = validate_replay_outputs(out, 9)
    quality = [json.loads(line) for p in out.glob("quality_log*.jsonl")
               for line in p.read_text().splitlines() if line.strip()]
    dead = [json.loads(line) for p in out.glob("dead_letter*.jsonl")
            for line in p.read_text().splitlines() if line.strip()]
    summary.update({
        "input": str(FIXTURE.relative_to(c.REPO_ROOT)),
        "seconds": seconds,
        "quality_rules": sorted(q["rule_name"] for q in quality),
        "dead_letter_reasons": sorted(d["error"] for d in dead),
        # Values documented in report/text/danh-gia.tex for this fixture
        "expected_documented": {"valid": 4, "dead_letter": 2, "quality_log_rows": 4},
    })
    summary["status"] = c.status(summary["complete"] and summary["valid_events"] == 4
                                 and summary["dead_letter_events"] == 2 and len(quality) == 4)
    return summary


def part_c():
    done = sorted((c.REPLAY92_DIR / "done").glob("*.json"))
    days = {p.stem: json.loads(p.read_text()) for p in done}
    public = {r["table_id"].replace("events_", ""): int(r["row_count"])
              for r in c.table_metadata("ga4_obfuscated_sample_ecommerce", "bigquery-public-data")
              if r["table_id"].startswith("events_")}
    raw = {r["table_id"].replace("events_", ""): int(r["row_count"])
           for r in c.table_metadata(c.RAW_DATASET, c.RAW_PROJECT)}
    fct, _ = c.query(f"SELECT FORMAT_DATE('%Y%m%d', event_date) AS d, COUNT(*) AS n "
                     f"FROM `{P}.core.fct_events` GROUP BY 1", purpose="eval_integrity_fct_by_day")
    fct = dict(zip(fct["d"], fct["n"].astype(int)))
    rows, all_ok = [], True
    for day in sorted(public):
        cp = days.get(day, {})
        exp, val = cp.get("expected_events"), cp.get("valid_events")
        drop, dlq = cp.get("dropped_quality_events"), cp.get("dead_letter_events")
        ok = (cp.get("complete") is True and exp == public[day] and exp == val + drop + dlq
              and raw.get(day) == val and fct.get(day) == val)
        all_ok &= ok
        rows.append({"day": day, "public_rows": public[day], "expected": exp, "valid": val,
                     "dropped": drop, "dead_letter": dlq, "raw_rows": raw.get(day),
                     "fct_events_rows": fct.get(day), "status": c.status(ok)})
    c.save_csv("replay92_days", rows)
    tot = {k: sum((r[k] or 0) for r in rows)
           for k in ("public_rows", "expected", "valid", "dropped", "dead_letter",
                     "raw_rows", "fct_events_rows")}
    months = {}
    for r in rows:
        m = months.setdefault(r["day"][:6], {"days": 0, "expected": 0, "valid": 0,
                                             "dropped": 0, "dead_letter": 0})
        m["days"] += 1
        for k in ("expected", "valid", "dropped", "dead_letter"):
            m[k] += r[k] or 0
    return {"days_checked": len(rows), "days_with_checkpoint": len(days),
            "days_pass": sum(r["status"] == "PASS" for r in rows),
            "totals": tot, "by_month": months, "status": c.status(all_ok and len(rows) == 92)}


def part_d():
    """Same business quantity measured at every layer must agree."""
    q = {}
    q["raw_events"] = sum(int(r["row_count"]) for r in c.table_metadata(c.RAW_DATASET, c.RAW_PROJECT))
    q["stg_events"] = int(c.scalar(f"SELECT COUNT(*) FROM `{P}.staging.stg_ga4_events`",
                                   purpose="eval_integrity_stg_events"))
    df, _ = c.query(f"SELECT COUNT(*) n, COUNT(DISTINCT CONCAT(user_pseudo_id,'|',transaction_id)) k, "
                    f"SUM(revenue_usd) rev FROM `{P}.staging.stg_valid_orders`",
                    purpose="eval_integrity_stg_orders")
    q["stg_valid_orders"], q["stg_valid_order_keys"], q["stg_revenue"] = int(df.n[0]), int(df.k[0]), float(df.rev[0])
    df, _ = c.query(f"""
        SELECT (SELECT COUNT(*) FROM `{P}.core.fct_events`) fct_events,
               (SELECT COUNT(DISTINCT session_id) FROM `{P}.core.fct_events`) fct_events_sessions,
               (SELECT COUNT(*) FROM `{P}.core.fct_sessions`) fct_sessions,
               (SELECT SUM(order_count) FROM `{P}.core.fct_sessions`) fct_sessions_orders,
               (SELECT SUM(revenue_usd) FROM `{P}.core.fct_sessions`) fct_sessions_revenue,
               (SELECT COUNTIF(has_purchase=1) FROM `{P}.core.fct_sessions`) sessions_with_purchase,
               (SELECT COUNT(DISTINCT CONCAT(CAST(user_key AS STRING),'|',transaction_id)) FROM `{P}.core.fct_purchase_items`) fct_items_orders,
               (SELECT SUM(item_revenue_usd) FROM `{P}.core.fct_purchase_items`) fct_item_revenue,
               (SELECT SUM(sessions) FROM `{P}.marts.fct_daily_ecommerce`) mart_sessions,
               (SELECT SUM(orders) FROM `{P}.marts.fct_daily_ecommerce`) mart_orders,
               (SELECT SUM(revenue_usd) FROM `{P}.marts.fct_daily_ecommerce`) mart_revenue,
               (SELECT SUM(sessions_with_purchase) FROM `{P}.marts.fct_daily_ecommerce`) mart_purchasing_sessions,
               (SELECT SUM(item_revenue_usd) FROM `{P}.marts.fct_product_performance`) mart_item_revenue,
               (SELECT SUM(event_count) FROM `{P}.marts.fct_event_counts`) mart_event_counts,
               (SELECT SUM(sessions) FROM `{P}.kpi.v_kpi_conversion_revenue`) kpi_sessions,
               (SELECT SUM(orders) FROM `{P}.kpi.v_kpi_conversion_revenue`) kpi_orders,
               (SELECT SUM(revenue_usd) FROM `{P}.kpi.v_kpi_conversion_revenue`) kpi_revenue,
               (SELECT SUM(total_sessions) FROM `{P}.kpi.v_kpi_funnel`) kpi_funnel_sessions,
               (SELECT SUM(sessions) FROM `{P}.kpi.v_kpi_traffic_engagement`) kpi_traffic_sessions
    """, purpose="eval_integrity_layers")
    q.update({k: (float(v) if "revenue" in k else int(v)) for k, v in df.iloc[0].items()})

    def chk(measure, layers, tol=0.0):
        vals = [q[k] for k in layers]
        ok = max(vals) - min(vals) <= tol
        return {"measure": measure, **{k: round(q[k], 2) for k in layers},
                "status": c.status(ok)}

    checks = [
        chk("events: raw -> staging -> fct_events -> mart_event_counts",
            ["raw_events", "stg_events", "fct_events", "mart_event_counts"]),
        chk("sessions: fct_events -> fct_sessions -> marts -> 3 KPI views",
            ["fct_events_sessions", "fct_sessions", "mart_sessions", "kpi_sessions",
             "kpi_funnel_sessions", "kpi_traffic_sessions"]),
        chk("valid orders: staging -> fct_sessions -> fct_purchase_items -> mart -> KPI",
            ["stg_valid_orders", "stg_valid_order_keys", "fct_sessions_orders",
             "fct_items_orders", "mart_orders", "kpi_orders"]),
        chk("purchasing sessions: fct_sessions -> mart",
            ["sessions_with_purchase", "mart_purchasing_sessions"]),
        chk("order revenue USD: staging -> fct_sessions -> mart -> KPI",
            ["stg_revenue", "fct_sessions_revenue", "mart_revenue", "kpi_revenue"], tol=0.01),
        chk("item revenue USD: fct_purchase_items -> mart_product_performance",
            ["fct_item_revenue", "mart_item_revenue"], tol=0.01),
    ]
    c.save_csv("layer_reconciliation", [{"measure": k["measure"], "status": k["status"],
                                         "values": json.dumps({x: y for x, y in k.items()
                                                               if x not in ("measure", "status")})}
                                        for k in checks])
    return {"values": q, "checks": checks,
            "status": c.status(all(k["status"] == "PASS" for k in checks))}


PK_CHECKS = [
    ("core.fct_events", "event_id"), ("core.fct_sessions", "session_id"),
    ("core.fct_item_events", "item_event_id"), ("core.fct_purchase_items", "purchase_item_id"),
    ("core.dim_date", "date_key"), ("core.dim_user", "user_key"), ("core.dim_user", "user_pseudo_id"),
    ("core.dim_product", "product_key"), ("core.dim_traffic_source", "traffic_source_key"),
    ("core.dim_device", "device_key"), ("core.dim_geo", "geo_key"), ("core.dim_page", "page_key"),
    ("core.dim_event", "event_key"),
]
FK_CHECKS = {
    "core.fct_sessions": [("date_key", "dim_date"), ("user_key", "dim_user"),
                          ("device_key", "dim_device"), ("geo_key", "dim_geo"),
                          ("landing_page_key", "dim_page", "page_key"),
                          ("session_source_key", "dim_traffic_source", "traffic_source_key"),
                          ("user_source_key", "dim_traffic_source", "traffic_source_key")],
    "core.fct_events": [("date_key", "dim_date"), ("event_key", "dim_event"),
                        ("user_key", "dim_user"), ("device_key", "dim_device"),
                        ("geo_key", "dim_geo"), ("page_key", "dim_page"),
                        ("traffic_source_key", "dim_traffic_source")],
    "core.fct_purchase_items": [("date_key", "dim_date"), ("user_key", "dim_user"),
                                ("product_key", "dim_product"), ("device_key", "dim_device"),
                                ("geo_key", "dim_geo"),
                                ("traffic_source_key", "dim_traffic_source")],
    "core.fct_item_events": [("date_key", "dim_date"), ("event_key", "dim_event"),
                             ("product_key", "dim_product"), ("user_key", "dim_user")],
}


def part_e():
    pk_rows = []
    sel = ",\n".join(f"(SELECT COUNT(*) - COUNT(DISTINCT {col}) FROM `{P}.{t}`) AS d{i},"
                     f"(SELECT COUNTIF({col} IS NULL) FROM `{P}.{t}`) AS n{i},"
                     f"(SELECT COUNT(*) FROM `{P}.{t}`) AS r{i}"
                     for i, (t, col) in enumerate(PK_CHECKS))
    df, _ = c.query(f"SELECT {sel}", purpose="eval_integrity_pk")
    for i, (t, col) in enumerate(PK_CHECKS):
        dup, nul, rows = int(df[f"d{i}"][0]), int(df[f"n{i}"][0]), int(df[f"r{i}"][0])
        pk_rows.append({"table": t, "key": col, "rows": rows, "duplicate_keys": dup,
                        "null_keys": nul, "status": c.status(dup == 0 and nul == 0)})
    fk_rows = []
    for fact, rels in FK_CHECKS.items():
        joins, counts = [], []
        for i, rel in enumerate(rels):
            col, dim = rel[0], rel[1]
            dim_col = rel[2] if len(rel) > 2 else col
            joins.append(f"LEFT JOIN (SELECT DISTINCT {dim_col} AS k FROM `{P}.core.{dim}`) j{i} "
                         f"ON f.{col} = j{i}.k")
            counts.append(f"COUNTIF(j{i}.k IS NULL) AS o{i}, COUNTIF(f.{col} = -1) AS u{i}")
        df, _ = c.query(f"SELECT COUNT(*) AS total, {', '.join(counts)} FROM `{P}.{fact}` f "
                        + " ".join(joins), purpose="eval_integrity_fk")
        total = int(df.total[0])
        for i, rel in enumerate(rels):
            orphans, unknown = int(df[f"o{i}"][0]), int(df[f"u{i}"][0])
            fk_rows.append({"fact": fact, "fk": rel[0], "dimension": rel[1], "rows": total,
                            "orphans": orphans, "unknown_member_rows": unknown,
                            "unknown_pct": round(100 * unknown / total, 3) if total else 0,
                            "status": c.status(orphans == 0)})
    return {"primary_keys": pk_rows, "foreign_keys": fk_rows,
            "status": c.status(all(r["status"] == "PASS" for r in pk_rows + fk_rows))}


def part_f():
    env = dict(os.environ, DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    wh = c.REPO_ROOT / "src" / "warehouse"
    t0 = time.perf_counter()
    proc = subprocess.run([c.dbt_executable(), "test", "--profiles-dir", "."], cwd=wh,
                          env=env, capture_output=True, text=True)
    elapsed = round(time.perf_counter() - t0, 2)
    results = []
    rr = wh / "target" / "run_results.json"
    if rr.exists():
        data = json.loads(rr.read_text())
        for r in data["results"]:
            results.append({"test": r["unique_id"].split(".")[-1], "status": r["status"].upper(),
                            "failures": r.get("failures"), "seconds": round(r["execution_time"], 2)})
        shutil.copy(rr, c.RESULTS_DIR / "dbt_test_run_results.json")
    ok = proc.returncode == 0 and results and all(r["status"] == "PASS" for r in results)
    return {"elapsed_s": elapsed, "tests": results, "status": c.status(bool(ok)),
            "stdout_tail": proc.stdout[-1500:]}


def main():
    report = {"environment": c.environment_info()}
    for name, fn in (("A_existing_tests", part_a), ("B_fixture_accounting", part_b),
                     ("C_replay92_checkpoints", part_c), ("D_layer_reconciliation", part_d),
                     ("E_keys", part_e), ("F_dbt_test", part_f)):
        print(f"== {name}")
        try:
            report[name] = fn()
        except Exception as exc:  # keep going; record the failure
            report[name] = {"status": "ERROR", "error": str(exc)[:2000]}
        print(f"   -> {report[name].get('status')}")
    c.save_json("pipeline_integrity", report)


if __name__ == "__main__":
    main()
