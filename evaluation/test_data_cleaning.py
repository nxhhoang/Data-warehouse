"""1.2 Data cleaning & anomaly handling.

A. Dirty-record test cases: builds evaluation/fixtures/dirty_events.jsonl
   (one record per defect, identified by ``case-XX`` in user_pseudo_id) and runs
   it through the real Beam pipeline (src/pipeline/dataflow_pipeline.py, file
   mode). Each case has an expected outcome (valid / dead_letter / dropped +
   rule) that is compared with the actual output.
B. Source -> raw normalisation on the 92 days: placeholder values
   ('(not set)', '<Other>', '(data deleted)', '') in the public source versus
   NULLs in the raw tables, and missing ga_session_id.
C. Purchase validity: how the 92-day purchase events become 4,466 valid orders.
D. Unknown-member mapping rates in core.fct_sessions / item facts.
E. Outliers (IQR, z-score) on order value, item price and quantity.

Output: results/data_cleaning.json, results/data_cleaning_cases.csv
"""

from __future__ import annotations

import copy
import json

import numpy as np

import _common as c
from scripts.verify_replay_output import validate_replay_outputs
from test_pipeline_integrity import run_beam_file

P, RAW, SRC = c.PROJECT, f"{c.RAW_PROJECT}.{c.RAW_DATASET}", c.SOURCE_DATASET
PLACEHOLDERS = ("(not set)", "<Other>", "(data deleted)", "")

BASE = {
    "event_date": "20201218", "event_timestamp": "1608278400000000",
    "event_name": "page_view", "event_bundle_sequence_id": "1",
    "user_pseudo_id": "", "user_first_touch_timestamp": "1608200000000000",
    "event_params": [{"key": "ga_session_id", "value": {"int_value": "5001"}},
                     {"key": "page_title", "value": {"string_value": "Home"}}],
    "device": {"category": "desktop", "operating_system": "Windows",
               "web_info": {"browser": "Chrome"}},
    "geo": {"continent": "Americas", "country": "United States", "city": "New York"},
    "traffic_source": {"source": "google", "medium": "organic", "name": "(organic)"},
    "ecommerce": {}, "items": [],
}


def ev(case, ts_offset=0, **changes):
    e = copy.deepcopy(BASE)
    e["user_pseudo_id"] = f"case-{case}"
    e["event_timestamp"] = str(int(BASE["event_timestamp"]) + ts_offset * 1_000_000)
    for k, v in changes.items():
        if v is _DROP:
            e.pop(k, None)
        else:
            e[k] = v
    return e


_DROP = object()


def purchase(case, txn, revenue, ts_offset=0):
    return ev(case, ts_offset, event_name="purchase",
              ecommerce={"transaction_id": txn, "purchase_revenue_in_usd": revenue,
                         "total_item_quantity": "1"},
              items=[{"item_id": "GGOEGAAX0037", "item_name": "Sticker",
                      "quantity": "1", "price_in_usd": 5.0, "item_revenue_in_usd": 5.0}])


def build_cases():
    """(case id, description, raw line, expected outcome, expected rule/check)."""
    cases = []

    def add(cid, desc, record, outcome, rule=None, check=None):
        line = record if isinstance(record, str) else json.dumps(record)
        cases.append({"case": cid, "description": desc, "line": line,
                      "expected": outcome, "rule": rule, "check": check})

    add("01", "Valid page_view (control)", ev("01", 1), "valid")
    add("02", "Malformed JSON (truncated line)",
        '{"event_date": "20201218", "user_pseudo_id": "case-02", "event_name": ',
        "dead_letter", "json_parse")
    add("03", "JSON array instead of an object", '["case-03", "page_view"]',
        "dead_letter", "json_parse")
    add("04", "Missing event_date", ev("04", 4, event_date=_DROP), "dead_letter",
        "missing_or_invalid: event_date")
    add("05", "event_date in wrong format (YYYY-MM-DD)", ev("05", 5, event_date="2020-12-18"),
        "dead_letter", "missing_or_invalid: event_date")
    add("06", "event_date not numeric", ev("06", 6, event_date="2020121X"),
        "dead_letter", "missing_or_invalid: event_date")
    add("07", "Missing event_name", ev("07", 7, event_name=None), "dead_letter",
        "missing_or_invalid: event_name/event_timestamp")
    add("08", "Missing event_timestamp", ev("08", 8, event_timestamp=_DROP), "dead_letter",
        "missing_or_invalid: event_name/event_timestamp")
    add("09", "Purchase without transaction_id", purchase("09", None, 25.0, 9),
        "dropped", "purchase_without_transaction_id")
    add("10", "Purchase with placeholder transaction_id '(not set)'",
        purchase("10", "(not set)", 25.0, 10), "dropped", "purchase_without_transaction_id")
    add("11", "Purchase with placeholder transaction_id '<Other>'",
        purchase("11", "<Other>", 25.0, 11), "dropped", "purchase_without_transaction_id")
    add("12", "Purchase with revenue = 0", purchase("12", "T-case-12", 0, 12),
        "dropped", "negative_or_zero_revenue")
    add("13", "Purchase with negative revenue (outlier/refund)",
        purchase("13", "T-case-13", -40.0, 13), "dropped", "negative_or_zero_revenue")
    add("14", "Purchase with NULL revenue", purchase("14", "T-case-14", None, 14),
        "dropped", "negative_or_zero_revenue")
    add("15", "Valid purchase (control)", purchase("15", "T-case-15", 42.5, 15), "valid")
    add("16", "No ga_session_id -> kept, logged, Unknown member later",
        ev("16", 16, event_name="scroll",
           event_params=[{"key": "page_title", "value": {"string_value": "Home"}}]),
        "valid", "missing_session_id", "session_logged")
    add("17", "Placeholders in geo/traffic/device fields",
        ev("17", 17, geo={"continent": "(not set)", "country": "<Other>", "city": ""},
           traffic_source={"source": "(data deleted)", "medium": "(not set)", "name": "<Other>"}),
        "valid", None, "placeholders_nulled")
    add("18", "Numbers sent as strings / non-numeric int_value",
        ev("18", 18, event_params=[{"key": "ga_session_id", "value": {"int_value": "5018"}},
                                   {"key": "engagement_time_msec", "value": {"int_value": "abc"}}]),
        "valid", None, "types_coerced")
    add("19", "Missing nested structures (no params/items/device/geo)",
        ev("19", 19, event_name="user_engagement", event_params=_DROP, items=_DROP,
           device=_DROP, geo=_DROP, traffic_source=_DROP, ecommerce=_DROP),
        "valid", "missing_session_id", "structures_filled")
    dup = ev("20", 20, event_bundle_sequence_id="20")
    add("20a", "Exact duplicate event: first copy", dup, "valid")
    add("20b", "Exact duplicate event: second copy (same key)", dup, "dropped", "duplicate_event")
    add("21", "Same user/time/name but different bundle id (not a duplicate)",
        ev("20", 20, event_bundle_sequence_id="21"), "valid", None, "not_duplicate")
    return cases


def part_a():
    cases = build_cases()
    path = c.FIXTURES_DIR / "dirty_events.jsonl"
    path.write_text("\n".join(x["line"] for x in cases) + "\n", encoding="utf-8")
    out = c.WORK_DIR / "dirty_out"
    seconds = run_beam_file(path, out)
    accounting = validate_replay_outputs(out, len(cases))

    def read(pattern):
        return [json.loads(line) for p in out.glob(pattern)
                for line in p.read_text().splitlines() if line.strip()]

    valid, dead, quality = read("events*.jsonl"), read("dead_letter*.jsonl"), read("quality_log*.jsonl")
    by_user = {}
    for e in valid:
        by_user.setdefault(e.get("user_pseudo_id"), []).append(e)

    rows = []
    for x in cases:
        cid = x["case"]
        user = "case-20" if cid == "21" else f"case-{cid[:2]}"
        actual, detail = "missing", ""
        dl = [d for d in dead if f"case-{cid[:2]}" in d["payload"]]
        q_user = [q for q in quality if user in (q.get("detail") or "")]
        if x["expected"] == "dead_letter":
            if dl:
                actual, detail = "dead_letter", dl[0]["error"][:60]
            ok = bool(dl) and x["rule"].split(":")[0] in dl[0]["error"] and user not in by_user
        elif cid == "20b":
            kept = by_user.get("case-20", [])
            dups = [q for q in quality if q["rule_name"] == "duplicate_event"]
            actual = "dropped" if dups else "valid"
            detail = f"duplicate_event logged={sum(q['affected_rows'] for q in dups)}"
            ok = len(dups) == 1 and dups[0]["affected_rows"] == 1 and \
                sum(1 for e in kept if e["event_bundle_sequence_id"] == 20) == 1
        elif x["expected"] == "dropped":
            rule_hit = [q for q in quality if q["rule_name"] == x["rule"] and
                        (user in q["detail"] or f"T-{user}" in q["detail"])]
            actual = "dropped" if rule_hit and user not in by_user else (
                "valid" if user in by_user else "missing")
            detail = rule_hit[0]["rule_name"] if rule_hit else ""
            ok = bool(rule_hit) and user not in by_user
        else:  # expected valid
            events = by_user.get(user, [])
            actual = "valid" if events else ("dead_letter" if dl else "missing")
            e = events[0] if events else {}
            ok = bool(events)
            chk = x["check"]
            if chk == "session_logged" or cid == "19":
                hit = [q for q in quality if q["rule_name"] == "missing_session_id"
                       and q["detail"] == f"event_name={e.get('event_name')}"]
                ok &= bool(hit) and hit[0]["action"] == "use_unknown_dimension"
                detail = "missing_session_id logged (use_unknown_dimension)" if hit else "not logged"
            if chk == "placeholders_nulled":
                g, t = e.get("geo", {}), e.get("traffic_source", {})
                nulled = [g.get("continent"), g.get("country"), g.get("city"),
                          t.get("source"), t.get("medium"), t.get("name")]
                ok &= all(v is None for v in nulled)
                detail = f"{sum(v is None for v in nulled)}/6 placeholders -> NULL"
            if chk == "types_coerced":
                params = {p["key"]: p["value"].get("int_value") for p in e.get("event_params", [])}
                ok &= (isinstance(e.get("event_timestamp"), int) and params.get("ga_session_id") == 5018
                       and params.get("engagement_time_msec") is None)
                detail = "timestamp/int_value -> INT64, 'abc' -> NULL"
            if chk == "structures_filled":
                ok &= all(k in e for k in ("event_params", "items", "geo", "traffic_source", "ecommerce"))
                detail += "; empty event_params/items/geo/ecommerce added"
            if chk == "not_duplicate":
                ok &= len(events) == 2
                detail = f"{len(events)} events kept for case-20 user (bundle 20 and 21)"
            if not detail:
                detail = "kept"
        rows.append({"case": cid, "input_defect": x["description"],
                     "expected": x["expected"] + (f" ({x['rule']})" if x["rule"] else ""),
                     "actual": actual + (f" ({detail})" if detail else ""),
                     "status": c.status(ok)})
    c.save_csv("data_cleaning_cases", rows)
    return {"fixture": str(path.relative_to(c.REPO_ROOT)), "records": len(cases),
            "seconds": seconds, "accounting": accounting, "cases": rows,
            "quality_log_rows": len(quality),
            "status": c.status(accounting["complete"] and all(r["status"] == "PASS" for r in rows))}


def _ph(col):
    return f"COUNTIF({col} IS NULL OR {col} IN ('(not set)', '<Other>', '(data deleted)', ''))"


def part_b():
    cols = {"geo.continent": "geo.continent", "geo.country": "geo.country",
            "geo.city": "geo.city", "device.category": "device.category",
            "device.operating_system": "device.operating_system",
            "traffic_source.source": "traffic_source.source",
            "traffic_source.medium": "traffic_source.medium",
            "traffic_source.name": "traffic_source.name"}
    src_sel = ", ".join(f"{_ph(v)} AS `{k.replace('.', '__')}`" for k, v in cols.items())
    raw_sel = ", ".join(f"COUNTIF({v} IS NULL) AS `{k.replace('.', '__')}`" for k, v in cols.items())
    src, _ = c.query(f"SELECT COUNT(*) AS total, {src_sel} FROM `{SRC}.events_*` "
                     f"WHERE _TABLE_SUFFIX BETWEEN '20201101' AND '20210131'",
                     purpose="eval_cleaning_source_placeholders")
    raw, _ = c.query(f"SELECT COUNT(*) AS total, {raw_sel}, "
                     f"COUNTIF((SELECT value.int_value FROM UNNEST(event_params) "
                     f"WHERE key='ga_session_id') IS NULL) AS missing_session_id "
                     f"FROM `{RAW}.events_*`", purpose="eval_cleaning_raw_nulls")
    rows = []
    st, rt = int(src.total[0]), int(raw.total[0])
    for k in cols:
        key = k.replace(".", "__")
        s, r = int(src[key][0]), int(raw[key][0])
        rows.append({"field": k, "source_null_or_placeholder_rows": s,
                     "source_pct": round(100 * s / st, 2), "raw_null_rows": r,
                     "raw_pct": round(100 * r / rt, 2),
                     # raw lacks the 906 dropped events, so counts may differ slightly
                     "status": c.status(abs(s - r) <= 906)})
    return {"source_events": st, "raw_events": rt,
            "missing_session_id_raw": int(raw.missing_session_id[0]),
            "fields": rows, "status": c.status(all(r["status"] == "PASS" for r in rows))}


def part_c():
    df, _ = c.query(f"""
        WITH p AS (
          SELECT user_pseudo_id, event_timestamp, ecommerce.transaction_id AS txn,
                 ecommerce.purchase_revenue_in_usd AS rev
          FROM `{SRC}.events_*`
          WHERE _TABLE_SUFFIX BETWEEN '20201101' AND '20210131' AND event_name = 'purchase')
        SELECT COUNT(*) AS purchase_events,
          COUNTIF(txn IS NULL) AS txn_null,
          COUNTIF(TRIM(txn) = '(not set)') AS txn_not_set,
          COUNTIF(TRIM(txn) = '<Other>') AS txn_other,
          COUNTIF(TRIM(txn) = '(data deleted)') AS txn_data_deleted,
          COUNTIF(TRIM(txn) = '') AS txn_empty,
          COUNTIF(txn IS NULL OR TRIM(txn) IN ('(not set)', '<Other>', '(data deleted)', '')) AS bad_txn,
          COUNTIF(NOT (txn IS NULL OR TRIM(txn) IN ('(not set)', '<Other>', '(data deleted)', ''))
                  AND (rev IS NULL OR rev <= 0)) AS bad_revenue,
          SUM(IF(txn IS NULL OR TRIM(txn) IN ('(not set)', '<Other>', '(data deleted)', ''), rev, 0)) AS bad_txn_revenue
        FROM p""", purpose="eval_cleaning_purchases_source")
    src = {k: (float(v) if "revenue" in k else int(v)) for k, v in df.iloc[0].items()}
    raw, _ = c.query(f"""
        SELECT COUNT(*) AS raw_purchase_events,
               COUNT(DISTINCT CONCAT(user_pseudo_id, '|', ecommerce.transaction_id)) AS raw_distinct_orders
        FROM `{RAW}.events_*` WHERE event_name = 'purchase'""", purpose="eval_cleaning_purchases_raw")
    raw = {k: int(v) for k, v in raw.iloc[0].items()}
    integ = json.loads((c.RESULTS_DIR / "pipeline_integrity.json").read_text())
    dropped = integ["C_replay92_checkpoints"]["totals"]["dropped"]
    valid_orders = integ["D_layer_reconciliation"]["values"]["stg_valid_orders"]
    funnel = [
        {"step": "Purchase events in public source", "rows": src["purchase_events"]},
        {"step": "Dropped by pipeline: transaction_id missing/placeholder", "rows": src["bad_txn"]},
        {"step": "Dropped by pipeline: revenue NULL or <= 0", "rows": src["bad_revenue"]},
        {"step": "Dropped by pipeline (checkpoint total)", "rows": dropped},
        {"step": "Purchase events loaded to raw", "rows": raw["raw_purchase_events"]},
        {"step": "Removed by staging dedup (same user + transaction)",
         "rows": raw["raw_purchase_events"] - raw["raw_distinct_orders"]},
        {"step": "Valid orders (stg_valid_orders)", "rows": valid_orders},
    ]
    txn_parts = sum(src[k] for k in ("txn_null", "txn_not_set", "txn_other",
                                     "txn_data_deleted", "txn_empty"))
    ok = (txn_parts == src["bad_txn"]
          and src["bad_txn"] + src["bad_revenue"] == dropped
          and src["purchase_events"] - dropped == raw["raw_purchase_events"]
          and raw["raw_distinct_orders"] == valid_orders)
    return {"source": src, "raw": raw, "funnel": funnel,
            "excluded_revenue_usd_bad_txn": round(src["bad_txn_revenue"], 2),
            "status": c.status(ok)}


def part_d():
    df, _ = c.query(f"""
        SELECT COUNT(*) AS sessions,
          COUNTIF(ts.channel_group = 'Unknown') AS channel_unknown,
          COUNTIF(ts.is_unassigned) AS source_unassigned,
          COUNTIF(ts.source = 'Unknown') AS source_unknown,
          COUNTIF(g.country = 'Unknown') AS country_unknown,
          COUNTIF(g.city = 'Unknown') AS city_unknown,
          COUNTIF(d.device_category = 'Unknown') AS device_unknown,
          COUNTIF(s.landing_page_key = -1) AS landing_page_unknown,
          COUNTIF(s.attribution_basis != 'session') AS user_level_attribution
        FROM `{P}.core.fct_sessions` s
        JOIN `{P}.core.dim_traffic_source` ts ON s.session_source_key = ts.traffic_source_key
        JOIN `{P}.core.dim_geo` g ON s.geo_key = g.geo_key
        JOIN `{P}.core.dim_device` d ON s.device_key = d.device_key""",
                    purpose="eval_cleaning_unknown_members")
    r = {k: int(v) for k, v in df.iloc[0].items()}
    n = r.pop("sessions")
    rows = [{"attribute": k, "sessions": v, "pct": round(100 * v / n, 2)} for k, v in r.items()]
    item, _ = c.query(f"SELECT COUNT(*) AS n, COUNTIF(product_key = -1) AS unk "
                      f"FROM `{P}.core.fct_item_events`", purpose="eval_cleaning_unknown_items")
    rows.append({"attribute": "item_events with unknown product (key -1)",
                 "item_events": int(item.unk[0]),
                 "pct": round(100 * int(item.unk[0]) / int(item.n[0]), 3)})
    return {"sessions": n, "rows": rows, "status": "INFO"}


def _iqr(values: np.ndarray, label: str) -> dict:
    q1, q3 = np.percentile(values, [25, 75])
    iqr = q3 - q1
    upper, lower = q3 + 1.5 * iqr, q1 - 1.5 * iqr
    z = (values - values.mean()) / values.std(ddof=0)
    return {"measure": label, "n": int(len(values)), "min": round(float(values.min()), 2),
            "median": round(float(np.median(values)), 2), "p99": round(float(np.percentile(values, 99)), 2),
            "max": round(float(values.max()), 2), "iqr_upper_fence": round(float(upper), 2),
            "iqr_outliers": int(((values > upper) | (values < lower)).sum()),
            "iqr_outlier_pct": round(100 * float(((values > upper) | (values < lower)).mean()), 2),
            "z_gt_3": int((np.abs(z) > 3).sum()), "non_positive": int((values <= 0).sum())}


def part_e():
    orders, _ = c.query(f"SELECT revenue_usd FROM `{P}.staging.stg_valid_orders`",
                        purpose="eval_cleaning_outliers_orders")
    items, _ = c.query(f"SELECT price_usd, quantity, item_revenue_usd "
                       f"FROM `{P}.core.fct_purchase_items`", purpose="eval_cleaning_outliers_items")
    sessions, _ = c.query(f"SELECT engagement_time_msec/1000 AS engagement_s, event_count "
                          f"FROM `{P}.core.fct_sessions`", purpose="eval_cleaning_outliers_sessions")
    rows = [
        _iqr(orders.revenue_usd.astype(float).to_numpy(), "order revenue (USD)"),
        _iqr(items.price_usd.astype(float).fillna(0).to_numpy(), "item price (USD)"),
        _iqr(items.quantity.astype(float).fillna(0).to_numpy(), "item quantity"),
        _iqr(sessions.engagement_s.astype(float).fillna(0).to_numpy(), "session engagement (s)"),
        _iqr(sessions.event_count.astype(float).to_numpy(), "events per session"),
    ]
    return {"rows": rows, "status": "INFO",
            "policy": "Outliers are kept: they are valid transactions/sessions. Only revenue <= 0 "
                      "and missing transaction ids are rejected (config/quality_rules.yaml)."}


def main():
    report = {"environment": c.environment_info()}
    for name, fn in (("A_dirty_cases", part_a), ("B_placeholder_normalisation", part_b),
                     ("C_purchase_validity", part_c), ("D_unknown_members", part_d),
                     ("E_outliers", part_e)):
        print(f"== {name}")
        try:
            report[name] = fn()
        except Exception as exc:
            import traceback
            report[name] = {"status": "ERROR", "error": traceback.format_exc()[-2000:]}
        print(f"   -> {report[name].get('status')}")
    c.save_json("data_cleaning", report)


if __name__ == "__main__":
    main()
