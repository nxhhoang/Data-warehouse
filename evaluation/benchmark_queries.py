"""2.1 OLAP query response time and resource use (full 92-day period).

The same analytical question is answered from up to four layers:

- Raw   : marketing_dss_raw.events_* (nested GA4 events, 4.29 M rows, date-sharded)
- Core  : core star schema (fct_sessions / fct_purchase_items + dimensions)
- Mart  : marts.* pre-aggregated tables
- KPI   : kpi.v_kpi_* views (what Looker Studio CSVs are exported from)

Queries (OLAP operation in brackets):
Q1 daily sessions/orders/revenue [roll-up to day]
Q2 channel comparison: sessions, CR, revenue, AOV [slice by channel]
Q3 six-step funnel by device [dice by device]
Q4 top-20 products by item revenue [drill-down category -> product]
Q5 month x channel with subtotals [ROLLUP]
Q6 country x device conversion [slice & dice, core only]

Every query: dry-run first, cache disabled, 3 runs, median latency; bytes
processed/billed from the job. Results of the same question are compared
across layers. Also records storage per dataset against the Sandbox 10 GiB cap.

Output: results/query_benchmark.json, results/query_benchmark.csv
"""

from __future__ import annotations

import _common as c

P, RAW = c.PROJECT, f"{c.RAW_PROJECT}.{c.RAW_DATASET}"
RUNS = 3

SESSION_KEY = ("CONCAT(user_pseudo_id, '_', CAST((SELECT value.int_value FROM UNNEST(event_params) "
               "WHERE key = 'ga_session_id' LIMIT 1) AS STRING))")
VALID_TXN = ("ecommerce.transaction_id IS NOT NULL AND TRIM(ecommerce.transaction_id) NOT IN "
             "('(not set)', '<Other>', '(data deleted)', '') AND ecommerce.purchase_revenue_in_usd > 0")


def raw_range(start="20201101", end="20210131"):
    return f"`{RAW}.events_*` WHERE _TABLE_SUFFIX BETWEEN '{start}' AND '{end}'"


def date_filter(alias="d", start="2020-11-01", end="2021-01-31"):
    return f"{alias}.full_date BETWEEN '{start}' AND '{end}'"


def queries(start="2020-11-01", end="2021-01-31"):
    s, e = start.replace("-", ""), end.replace("-", "")
    df = date_filter("d", start, end)
    return {
        "Q1 Daily overview": {
            "op": "Roll-up (event -> session -> day)",
            "Raw": f"""
                WITH orders AS (
                  SELECT event_date, user_pseudo_id, ecommerce.transaction_id AS txn,
                         ecommerce.purchase_revenue_in_usd AS rev
                  FROM {raw_range(s, e)} AND event_name = 'purchase' AND {VALID_TXN}
                  QUALIFY ROW_NUMBER() OVER (PARTITION BY user_pseudo_id, ecommerce.transaction_id
                          ORDER BY event_timestamp, event_bundle_sequence_id) = 1),
                sessions AS (
                  SELECT {SESSION_KEY} AS sid, MIN(event_date) AS event_date
                  FROM {raw_range(s, e)} GROUP BY sid)
                SELECT s.event_date, s.sessions, o.orders, o.revenue
                FROM (SELECT event_date, COUNT(*) sessions FROM sessions GROUP BY 1) s
                LEFT JOIN (SELECT event_date, COUNT(*) orders, SUM(rev) revenue FROM orders GROUP BY 1) o
                USING (event_date) ORDER BY 1""",
            "Core": f"""
                SELECT d.full_date, COUNT(*) sessions, SUM(s.order_count) orders, SUM(s.revenue_usd) revenue
                FROM `{P}.core.fct_sessions` s JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY 1""",
            "Mart": f"""
                SELECT d.full_date, SUM(sessions) sessions, SUM(orders) orders, SUM(revenue_usd) revenue
                FROM `{P}.marts.fct_daily_ecommerce` m JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY 1""",
            "KPI view": f"""
                SELECT event_date, SUM(sessions) sessions, SUM(orders) orders, SUM(revenue_usd) revenue
                FROM `{P}.kpi.v_kpi_conversion_revenue`
                WHERE event_date BETWEEN '{start}' AND '{end}' GROUP BY 1 ORDER BY 1""",
        },
        "Q2 Channel comparison": {
            "op": "Slice by channel + derived KPIs",
            "Core": f"""
                SELECT ts.channel_group, COUNT(*) sessions,
                       SAFE_DIVIDE(COUNTIF(s.has_purchase = 1), COUNT(*)) cr,
                       SUM(s.revenue_usd) revenue, SAFE_DIVIDE(SUM(s.revenue_usd), SUM(s.order_count)) aov
                FROM `{P}.core.fct_sessions` s
                JOIN `{P}.core.dim_traffic_source` ts ON s.session_source_key = ts.traffic_source_key
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY revenue DESC""",
            "Mart": f"""
                SELECT ts.channel_group, SUM(sessions) sessions,
                       SAFE_DIVIDE(SUM(sessions_with_purchase), SUM(sessions)) cr,
                       SUM(revenue_usd) revenue, SAFE_DIVIDE(SUM(revenue_usd), SUM(orders)) aov
                FROM `{P}.marts.fct_daily_ecommerce` m
                JOIN `{P}.core.dim_traffic_source` ts ON m.session_source_key = ts.traffic_source_key
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY revenue DESC""",
            "KPI view": f"""
                SELECT channel_group, SUM(sessions) sessions,
                       SAFE_DIVIDE(SUM(purchasing_sessions), SUM(sessions)) cr,
                       SUM(revenue_usd) revenue, SAFE_DIVIDE(SUM(revenue_usd), SUM(orders)) aov
                FROM `{P}.kpi.v_kpi_conversion_revenue`
                WHERE event_date BETWEEN '{start}' AND '{end}' GROUP BY 1 ORDER BY revenue DESC""",
        },
        "Q3 Funnel by device": {
            "op": "Dice by device, 6 funnel steps",
            "Raw": f"""
                WITH ev AS (SELECT device.category AS device, {SESSION_KEY} AS sid, event_name,
                                   ({VALID_TXN}) AS valid_purchase
                            FROM {raw_range(s, e)}
                            AND event_name IN ('view_item','add_to_cart','begin_checkout',
                                               'add_shipping_info','add_payment_info','purchase'))
                SELECT device,
                  COUNT(DISTINCT IF(event_name='view_item', sid, NULL)) view_item,
                  COUNT(DISTINCT IF(event_name='add_to_cart', sid, NULL)) add_to_cart,
                  COUNT(DISTINCT IF(event_name='begin_checkout', sid, NULL)) begin_checkout,
                  COUNT(DISTINCT IF(event_name='add_shipping_info', sid, NULL)) shipping,
                  COUNT(DISTINCT IF(event_name='add_payment_info', sid, NULL)) payment,
                  COUNT(DISTINCT IF(event_name='purchase' AND valid_purchase, sid, NULL)) purchase
                FROM ev GROUP BY 1 ORDER BY 1""",
            "Core": f"""
                SELECT dev.device_category device, SUM(has_view_item) view_item,
                  SUM(has_add_to_cart) add_to_cart, SUM(has_begin_checkout) begin_checkout,
                  SUM(has_add_shipping_info) shipping, SUM(has_add_payment_info) payment,
                  SUM(has_purchase) purchase
                FROM `{P}.core.fct_sessions` s JOIN `{P}.core.dim_device` dev USING (device_key)
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY 1""",
            "Mart": f"""
                SELECT dev.device_category device, SUM(sessions_with_view_item) view_item,
                  SUM(sessions_with_add_to_cart) add_to_cart, SUM(sessions_with_begin_checkout) begin_checkout,
                  SUM(sessions_with_add_shipping_info) shipping, SUM(sessions_with_add_payment_info) payment,
                  SUM(sessions_with_purchase) purchase
                FROM `{P}.marts.fct_daily_ecommerce` m JOIN `{P}.core.dim_device` dev USING (device_key)
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1 ORDER BY 1""",
            "KPI view": f"""
                SELECT device_category device, SUM(sessions_with_view_item) view_item,
                  SUM(sessions_with_add_to_cart) add_to_cart, SUM(sessions_with_begin_checkout) begin_checkout,
                  SUM(sessions_with_add_shipping_info) shipping, SUM(sessions_with_add_payment_info) payment,
                  SUM(sessions_with_purchase) purchase
                FROM `{P}.kpi.v_kpi_funnel`
                WHERE event_date BETWEEN '{start}' AND '{end}' GROUP BY 1 ORDER BY 1""",
        },
        "Q4 Top products": {
            "op": "Drill-down category -> product",
            "Raw": f"""
                WITH orders AS (
                  SELECT items FROM {raw_range(s, e)} AND event_name = 'purchase' AND {VALID_TXN}
                  QUALIFY ROW_NUMBER() OVER (PARTITION BY user_pseudo_id, ecommerce.transaction_id
                          ORDER BY event_timestamp, event_bundle_sequence_id) = 1)
                SELECT it.item_category, it.item_name, SUM(it.quantity) units,
                       SUM(IF(it.item_revenue_in_usd > 0, it.item_revenue_in_usd,
                              it.price_in_usd * it.quantity)) revenue
                FROM orders, UNNEST(items) it GROUP BY 1, 2 ORDER BY revenue DESC LIMIT 20""",
            "Core": f"""
                SELECT p.item_category, p.item_name, SUM(f.quantity) units, SUM(f.item_revenue_usd) revenue
                FROM `{P}.core.fct_purchase_items` f JOIN `{P}.core.dim_product` p USING (product_key)
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1, 2 ORDER BY revenue DESC LIMIT 20""",
            "Mart": f"""
                SELECT p.item_category, p.item_name, SUM(units_sold) units, SUM(item_revenue_usd) revenue
                FROM `{P}.marts.fct_product_performance` f JOIN `{P}.core.dim_product` p USING (product_key)
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1, 2 ORDER BY revenue DESC LIMIT 20""",
        },
        "Q5 Month x channel ROLLUP": {
            "op": "ROLLUP with subtotals",
            "Core": f"""
                SELECT d.year_month, ts.channel_group, COUNT(*) sessions, SUM(s.revenue_usd) revenue
                FROM `{P}.core.fct_sessions` s
                JOIN `{P}.core.dim_traffic_source` ts ON s.session_source_key = ts.traffic_source_key
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY ROLLUP (d.year_month, ts.channel_group) ORDER BY 1, 2""",
            "Mart": f"""
                SELECT d.year_month, ts.channel_group, SUM(sessions) sessions, SUM(revenue_usd) revenue
                FROM `{P}.marts.fct_daily_ecommerce` m
                JOIN `{P}.core.dim_traffic_source` ts ON m.session_source_key = ts.traffic_source_key
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY ROLLUP (d.year_month, ts.channel_group) ORDER BY 1, 2""",
        },
        "Q6 Country x device CR": {
            "op": "Slice & dice on two dimensions",
            "Core": f"""
                SELECT g.country, dev.device_category, COUNT(*) sessions,
                       SAFE_DIVIDE(COUNTIF(s.has_purchase = 1), COUNT(*)) cr
                FROM `{P}.core.fct_sessions` s JOIN `{P}.core.dim_geo` g USING (geo_key)
                JOIN `{P}.core.dim_device` dev USING (device_key)
                JOIN `{P}.core.dim_date` d USING (date_key)
                WHERE {df} GROUP BY 1, 2 HAVING sessions >= 100 ORDER BY sessions DESC LIMIT 20""",
        },
    }


def _totals(df, cols):
    return {k: round(float(df[k].fillna(0).sum()), 2) for k in cols if k in df.columns}


def run(start="2020-11-01", end="2021-01-31", runs=RUNS, layers=None, label="92 days"):
    rows, consistency = [], []
    for qname, spec in queries(start, end).items():
        totals = {}
        for layer, sql in spec.items():
            if layer == "op" or (layers and layer not in layers):
                continue
            est = c.dry_run_bytes(sql)
            limit = c.PROJECT_GUARD_BYTES if layer != "Raw" else c.EVAL_MAX_BYTES
            row = {"window": label, "query": qname, "olap_op": spec["op"], "layer": layer,
                   "dry_run_mib": round(est / c.MIB, 2),
                   "within_project_guard_128MiB": est <= c.PROJECT_GUARD_BYTES}
            if est > limit:
                row.update({"latency_s_median": None, "note": f"skipped: above {limit / c.MIB:.0f} MiB"})
                rows.append(row)
                continue
            m = c.timed_runs(sql, purpose=f"eval_query_{qname[:2]}_{layer}", runs=runs, max_bytes=limit)
            df, _ = c.query(sql, purpose=f"eval_query_{qname[:2]}_{layer}_result", max_bytes=limit,
                            use_cache=True)
            totals[layer] = _totals(df, ["sessions", "orders", "revenue", "view_item", "add_to_cart",
                                         "begin_checkout", "shipping", "payment", "purchase", "units"])
            row.update({"latency_s_median": m["latency_s_median"],
                        "latency_s_runs": m["latency_s_runs"],
                        "server_ms_median": m["server_ms_median"],
                        "dry_run_guard_s_median": m["guard_s_median"],
                        "bytes_processed_mib": round(m["bytes_processed"] / c.MIB, 2),
                        "bytes_billed_mib": round(m["bytes_billed"] / c.MIB, 2),
                        "slot_ms": m["slot_ms"], "result_rows": m["rows"],
                        "under_3s": m["latency_s_median"] < 3.0})
            rows.append(row)
            print(f"   {label:>8} {qname:<28} {layer:<8} {row['latency_s_median']:>6}s "
                  f"{row['bytes_processed_mib']:>9} MiB")
        # Top-N lists group by product name; names are harmonised in dim_product,
        # so only full-population queries are compared across layers.
        if len(totals) > 1 and not qname.startswith("Q4"):
            ref_layer = "Mart" if "Mart" in totals else next(iter(totals))
            ref = totals[ref_layer]
            for layer, t in totals.items():
                diff = {k: round(t[k] - ref[k], 2) for k in ref if k in t and abs(t[k] - ref[k]) > 0.01}
                consistency.append({"window": label, "query": qname, "layer": layer,
                                    "reference": ref_layer, "totals": t, "differences": diff,
                                    "status": c.status(not diff)})
    return rows, consistency


def storage():
    out = []
    for ds, proj in (("marketing_dss_raw", c.RAW_PROJECT), ("core", c.PROJECT),
                     ("marts", c.PROJECT), ("staging", c.PROJECT), ("kpi", c.PROJECT)):
        meta = c.table_metadata(ds, proj)
        out.append({"dataset": ds, "objects": len(meta),
                    "rows": int(sum(int(m["row_count"]) for m in meta)),
                    "size_mib": round(sum(int(m["size_bytes"]) for m in meta) / c.MIB, 1)})
    total = sum(r["size_mib"] for r in out)
    return {"datasets": out, "total_mib": round(total, 1), "sandbox_limit_gib": 10,
            "used_pct_of_10GiB": round(100 * total / 10240, 1)}


def main():
    rows, consistency = run()
    c.save_csv("query_benchmark", rows)
    by_layer = {}
    for r in rows:
        if r.get("latency_s_median") is None:
            continue
        b = by_layer.setdefault(r["layer"], {"queries": 0, "latency": [], "mib": []})
        b["queries"] += 1
        b["latency"].append(r["latency_s_median"])
        b["mib"].append(r["bytes_processed_mib"])
    summary = {k: {"queries": v["queries"],
                   "median_latency_s": round(sorted(v["latency"])[len(v["latency"]) // 2], 3),
                   "max_latency_s": max(v["latency"]),
                   "mean_mib": round(sum(v["mib"]) / len(v["mib"]), 2),
                   "max_mib": max(v["mib"])} for k, v in by_layer.items()}
    non_raw = [r for r in rows if r["layer"] != "Raw" and r.get("latency_s_median") is not None]
    c.save_json("query_benchmark", {
        "environment": c.environment_info(), "runs_per_query": RUNS, "cache": "disabled",
        "rows": rows, "by_layer": summary, "consistency": consistency,
        "storage": storage(),
        "status": c.status(all(r["under_3s"] and r["within_project_guard_128MiB"] for r in non_raw)
                           and all(x["status"] == "PASS" for x in consistency)),
    })


if __name__ == "__main__":
    main()
