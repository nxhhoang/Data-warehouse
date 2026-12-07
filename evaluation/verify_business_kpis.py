"""3.1 Business scenario / use-case testing for the three decision makers of section 2.

Each test case computes the answer twice:

- **App**: the dashboard's own code path (src/dashboard: data.load_* with the
  BigQuery source, filters, kpi, analysis/*) on the same frames the Streamlit
  pages use;
- **SQL**: an independent query on the warehouse (core / marts / kpi views).

The case passes when both agree (amounts within 0.01 USD, rates within 1e-9,
counts exactly) and the expected business property holds.

S1 CMO (strategic)                - period KPIs, channel revenue share, monthly
                                    trend, order vs item revenue grain.
S2 Digital Marketing Manager      - channel quality quadrants, ranking, month-
   (tactical)                       over-month alerts, what-if scenario.
S3 E-commerce & Content           - funnel bottleneck, funnel by device, top
   Specialist (operational)         product categories, data-gap days, KPI trace.

Output: results/business_scenarios.json, results/business_test_cases.csv
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

import _common as c
from src.dashboard import kpi
from src.dashboard.analysis import alerts, channel_quality, compare, drilldown, funnel, scenario, trace
from src.dashboard.filters import Filters, apply_filters, apply_product_filters

P = c.PROJECT
CASES: list[dict] = []


def close(a, b, tol):
    if a is None or b is None:
        return False
    if isinstance(a, float) and math.isnan(a):
        return isinstance(b, float) and math.isnan(b)
    return abs(float(a) - float(b)) <= tol


def case(scenario_id, cid, question, inp, expected, actual, ok, evidence=None):
    CASES.append({"scenario": scenario_id, "case": cid, "question": question, "input": inp,
                  "expected": expected, "actual": actual, "status": c.status(bool(ok)),
                  "evidence": evidence or {}})
    print(f"   {cid}: {c.status(bool(ok))}  {actual[:110]}")


def fmt_usd(x):
    return f"{x:,.2f} USD"


def pct(x):
    return f"{100 * x:.3f}%"


# ---------------------------------------------------------------- S1 CMO
def s1(sessions, products, full):
    df = apply_filters(sessions, full)
    app = kpi.summarize(df)
    sql, _ = c.query(f"""
        SELECT COUNT(*) sessions, COUNT(DISTINCT user_key) users, SUM(order_count) orders,
               SUM(revenue_usd) revenue, COUNTIF(has_purchase = 1) buyers
        FROM `{P}.core.fct_sessions` WHERE date_key > 0""", purpose="eval_bs_s1_totals")
    r = sql.iloc[0]
    sql_kpi = {"sessions": int(r.sessions), "users": int(r.users), "orders": int(r.orders),
               "revenue_usd": float(r.revenue), "conversion_rate": r.buyers / r.sessions,
               "aov_usd": float(r.revenue) / r.orders}
    ok = all(close(app[k], v, 0.01 if "usd" in k else 1e-9) for k, v in sql_kpi.items())
    case("S1", "TC1.1", "CMO: kết quả kinh doanh toàn kỳ 92 ngày là bao nhiêu?",
         "Bộ lọc mặc định 01/11/2020–31/01/2021, mọi kênh/thiết bị",
         "Thẻ KPI = SQL trên core.fct_sessions (sai số 0,01 USD)",
         f"{app['sessions']:,} phiên, {app['users']:,} người dùng, {app['orders']:,} đơn, "
         f"{fmt_usd(app['revenue_usd'])}, CR {pct(app['conversion_rate'])}, AOV {fmt_usd(app['aov_usd'])}",
         ok, {"app": app, "sql": sql_kpi})

    bd = kpi.breakdown(df, "channel_group").sort_values("revenue_usd", ascending=False)
    sql, _ = c.query(f"""
        SELECT channel_group, SUM(revenue_usd) revenue, SUM(sessions) sessions
        FROM `{P}.kpi.v_kpi_conversion_revenue` GROUP BY 1 ORDER BY revenue DESC""",
                     purpose="eval_bs_s1_channels")
    sql["share"] = sql.revenue / sql.revenue.sum()
    merged = bd.merge(sql, on="channel_group", how="outer")
    ok = (merged.revenue_usd.sub(merged.revenue).abs().max() <= 0.01
          and merged.revenue_share_total.sub(merged.share).abs().max() <= 1e-9
          and bd.iloc[0].channel_group == sql.iloc[0].channel_group)
    top = bd.iloc[0]
    case("S1", "TC1.2", "CMO: kênh nào đóng góp doanh thu lớn nhất?",
         "Tổng quan → phần hiệu suất theo kênh",
         "Cùng kênh dẫn đầu và cùng tỷ trọng doanh thu như kpi.v_kpi_conversion_revenue",
         f"{top.channel_group}: {fmt_usd(top.revenue_usd)} ({pct(top.revenue_share_total)} doanh thu), "
         f"{len(bd)} kênh khớp SQL", ok,
         {"app": bd[["channel_group", "sessions", "revenue_usd", "revenue_share_total",
                     "conversion_rate"]].to_dict("records"),
          "sql": sql.to_dict("records")})

    ts = kpi.time_series(df, "revenue_usd", "Tháng")
    sql, _ = c.query(f"""
        SELECT d.year_month, SUM(m.revenue_usd) revenue, SUM(m.orders) orders, SUM(m.sessions) sessions
        FROM `{P}.marts.fct_daily_ecommerce` m JOIN `{P}.core.dim_date` d USING (date_key)
        GROUP BY 1 ORDER BY 1""", purpose="eval_bs_s1_months")
    ok = len(ts) == len(sql) and np.allclose(ts.value.to_numpy(float), sql.revenue.to_numpy(float), atol=0.01)
    best = ts.loc[ts.value.idxmax()]
    case("S1", "TC1.3", "CMO: tháng nào có doanh thu cao nhất?", "Xu hướng doanh thu, grain = Tháng",
         "Chuỗi tháng trên dashboard = marts.fct_daily_ecommerce theo year_month",
         f"Tháng {best.period:%m/%Y} cao nhất ({fmt_usd(best.value)}); "
         + ", ".join(f"{p:%m/%Y}: {v:,.0f}" for p, v in zip(ts.period, ts.value)), ok,
         {"app": ts.to_dict("records"), "sql": sql.to_dict("records")})

    gap, _ = c.query(f"""
        WITH items AS (SELECT user_key, transaction_id, SUM(item_revenue_usd) item_rev
                       FROM `{P}.core.fct_purchase_items` GROUP BY 1, 2),
        orders AS (SELECT u.user_key, o.transaction_id, o.revenue_usd
                   FROM `{P}.staging.stg_valid_orders` o
                   JOIN `{P}.core.dim_user` u USING (user_pseudo_id))
        SELECT SUM(o.revenue_usd) order_rev, SUM(i.item_rev) item_rev,
               COUNTIF(ABS(o.revenue_usd - COALESCE(i.item_rev, 0)) > 0.01) txn_with_gap,
               COUNT(*) txn, MAX(ABS(o.revenue_usd - COALESCE(i.item_rev, 0))) max_gap
        FROM orders o LEFT JOIN items i USING (user_key, transaction_id)""",
                     purpose="eval_bs_s1_grain")
    g = gap.iloc[0]
    item_total = float(products.item_revenue_usd.sum())
    ok = close(app["revenue_usd"], g.order_rev, 0.01) and close(item_total, g.item_rev, 0.01)
    case("S1", "TC1.4", "CMO: vì sao doanh thu đơn hàng khác doanh thu sản phẩm?",
         "So sánh thẻ Doanh thu (Tổng quan) với tổng item revenue (Phễu → theo nhóm sản phẩm)",
         "Hai grain khác nhau; chênh lệch giải thích được theo từng giao dịch",
         f"Đơn: {fmt_usd(g.order_rev)}; item: {fmt_usd(item_total)}; chênh "
         f"{fmt_usd(g.order_rev - item_total)} nằm ở {int(g.txn_with_gap):,}/{int(g.txn):,} giao dịch, "
         f"lệch lớn nhất {g.max_gap:,.0f} USD (làm tròn độc lập trong dữ liệu GA4)", ok,
         {"sql": g.to_dict()})


# ---------------------------------------------------------------- S2 Manager
def s2(sessions, full):
    df = apply_filters(sessions, full)
    table, vcut, qcut = channel_quality.classify(df, "channel_group", "conversion_rate")
    sql, _ = c.query(f"""
        SELECT ts.channel_group, SUM(sessions) sessions,
               SUM(sessions_with_purchase) buyers, SUM(revenue_usd) revenue
        FROM `{P}.marts.fct_daily_ecommerce` m
        JOIN `{P}.core.dim_traffic_source` ts ON m.session_source_key = ts.traffic_source_key
        GROUP BY 1""", purpose="eval_bs_s2_quality")
    sql["cr"] = sql.buyers / sql.sessions
    overall = sql.buyers.sum() / sql.sessions.sum()
    elig = sql[sql.sessions >= 100]
    med = float(elig.sessions.median())
    sql["quadrant"] = np.select(
        [sql.sessions < 100, (sql.sessions >= med) & (sql.cr >= overall),
         (sql.sessions >= med) & (sql.cr < overall), (sql.sessions < med) & (sql.cr >= overall)],
        [channel_quality.SMALL, channel_quality.CORE, channel_quality.LEAKY, channel_quality.NICHE],
        default=channel_quality.WEAK)
    m = table.merge(sql[["channel_group", "quadrant", "cr"]], on="channel_group", suffixes=("", "_sql"))
    ok = (close(vcut, med, 1e-9) and close(qcut, overall, 1e-12)
          and (m.quadrant == m.quadrant_sql).all() and len(m) == len(sql))
    leaky = table[table.quadrant == channel_quality.LEAKY].channel_group.tolist()
    niche = table[table.quadrant == channel_quality.NICHE].channel_group.tolist()
    case("S2", "TC2.1", "Manager: kênh nào nhiều traffic nhưng ít chuyển đổi, kênh nào nhỏ nhưng chuyển đổi tốt?",
         "Chất lượng kênh, KPI chất lượng = conversion rate, ngưỡng mẫu 100 phiên",
         "Ngưỡng (trung vị phiên, CR chung) và góc phần tư của từng kênh khớp tính toán độc lập từ mart",
         f"Ngưỡng: {vcut:,.0f} phiên, CR {pct(qcut)}. 'Nhiều truy cập, ít chuyển đổi': {', '.join(leaky) or '—'}; "
         f"'Ít truy cập, chuyển đổi tốt': {', '.join(niche) or '—'}", ok,
         {"app": table[["channel_group", "sessions", "conversion_rate", "quadrant"]].to_dict("records"),
          "sql": sql[["channel_group", "sessions", "cr", "quadrant"]].to_dict("records")})

    groups = df.channel_group.dropna().unique().tolist()
    ranked = compare.compare_groups(df, "channel_group", groups, "revenue_per_session_usd")
    sql["rps"] = sql.revenue / sql.sessions
    rps_sql = sql.set_index("channel_group").rps
    big = ranked[~ranked.small_sample].revenue_per_session_usd.to_numpy(float)
    # Ties (e.g. channels with 0 revenue) may come in any order, so check the
    # values per channel and that the ranking is monotone, not the exact list.
    ok = (all(close(v, rps_sql[g], 1e-9) for g, v in
              zip(ranked.channel_group, ranked.revenue_per_session_usd))
          and bool(np.all(np.diff(big) <= 1e-12)) and len(ranked) == len(sql))
    case("S2", "TC2.2", "Manager: xếp hạng kênh theo doanh thu/phiên",
         "So sánh hiệu suất → So sánh nhóm, tiêu chí = revenue/session",
         "Thứ hạng giống thứ hạng SQL (nhóm < 100 phiên xếp sau)",
         " > ".join(f"{g} ({v:.2f})" for g, v in zip(ranked.channel_group[:5],
                                                     ranked.revenue_per_session_usd[:5])) + " …", ok,
         {"app": ranked[["rank", "channel_group", "sessions", "revenue_per_session_usd",
                         "small_sample"]].to_dict("records")})

    prev_f = Filters(start=pd.Timestamp("2020-12-01"), end=pd.Timestamp("2020-12-31"))
    cur_f = Filters(start=pd.Timestamp("2021-01-01"), end=pd.Timestamp("2021-01-31"))
    prev, cur = apply_filters(sessions, prev_f), apply_filters(sessions, cur_f)
    alert_tab = alerts.evaluate(prev, cur, "channel_group", alerts.Thresholds(drop=0.2, rise=0.2, spike=0.5),
                                cart_previous=funnel.tracked_days_only(prev),
                                cart_current=funnel.tracked_days_only(cur))
    sql, _ = c.query(f"""
        SELECT ts.channel_group, d.year_month, SUM(sessions) sessions,
               SUM(sessions_with_purchase) buyers, SUM(revenue_usd) revenue
        FROM `{P}.marts.fct_daily_ecommerce` m
        JOIN `{P}.core.dim_traffic_source` ts ON m.session_source_key = ts.traffic_source_key
        JOIN `{P}.core.dim_date` d USING (date_key)
        WHERE d.year_month IN ('2020-12', '2021-01') GROUP BY 1, 2""", purpose="eval_bs_s2_alerts")
    piv = sql.pivot(index="channel_group", columns="year_month")
    checked, bad = 0, 0
    for _, a in alert_tab.iterrows():
        if a.kpi_id not in ("sessions", "revenue_usd", "conversion_rate"):
            continue
        g = a.group
        if a.kpi_id == "conversion_rate":
            b, n = (piv.loc[g, ("buyers", "2020-12")] / piv.loc[g, ("sessions", "2020-12")],
                    piv.loc[g, ("buyers", "2021-01")] / piv.loc[g, ("sessions", "2021-01")])
        else:
            col = "sessions" if a.kpi_id == "sessions" else "revenue"
            b, n = piv.loc[g, (col, "2020-12")], piv.loc[g, (col, "2021-01")]
        checked += 1
        bad += not (close(a.previous, b, 0.01) and close(a.current, n, 0.01))
    ok = checked > 0 and bad == 0
    top_alerts = [f"{a.group}: {a.rule} {a.change:+.0%} ({a.severity})" for _, a in alert_tab.head(4).iterrows()]
    case("S2", "TC2.3", "Manager: kênh nào suy giảm mạnh tháng 01/2021 so với 12/2020?",
         "Cảnh báo theo ngưỡng: giảm ≥ 20%, rời giỏ tăng ≥ 20%, spike ≥ 50%",
         "Mỗi cảnh báo có giá trị hai kỳ khớp SQL theo tháng",
         f"{len(alert_tab)} cảnh báo, {checked} giá trị đối chiếu SQL khớp. " + "; ".join(top_alerts), ok,
         {"alerts": alert_tab.to_dict("records")})

    base = scenario.baseline(df, "channel_group")
    target = base.iloc[0].channel_group
    sim = scenario.simulate(base, "channel_group", {target: 0.2}, {})
    tot = scenario.totals(sim)
    full_sql, _ = c.query(f"""
        SELECT ts.channel_group, SUM(sessions) sessions, SUM(sessions_with_purchase) buyers,
               SUM(orders) orders, SUM(revenue_usd) revenue
        FROM `{P}.marts.fct_daily_ecommerce` m
        JOIN `{P}.core.dim_traffic_source` ts ON m.session_source_key = ts.traffic_source_key
        GROUP BY 1""", purpose="eval_bs_s2_whatif")
    t = full_sql.set_index("channel_group").loc[target]
    expect_orders = t.sessions * 1.2 * (t.buyers / t.sessions) * (t.orders / t.buyers)
    expect_rev = expect_orders * (t.revenue / t.orders)
    delta_rev = expect_rev - t.revenue
    ok = (close(sim.set_index("channel_group").loc[target, "revenue_new"], expect_rev, 0.01)
          and close(tot["revenue_new"] - tot["revenue"], delta_rev, 0.01))
    case("S2", "TC2.4", f"Manager: nếu lưu lượng kênh {target} tăng 20% thì doanh thu tăng bao nhiêu?",
         f"Mô phỏng kịch bản: traffic {target} +20%, CR giữ nguyên",
         "Doanh thu mới = S(1+t)·CR·(đơn/phiên mua)·AOV, tính độc lập từ mart",
         f"Doanh thu {target}: {fmt_usd(t.revenue)} → {fmt_usd(expect_rev)} "
         f"(+{fmt_usd(delta_rev)}); tổng toàn kỳ +{100 * delta_rev / tot['revenue']:.2f}%", ok,
         {"target": target, "expected_revenue": expect_rev})


# ---------------------------------------------------------------- S3 Specialist
def s3(sessions, products, full):
    df = funnel.tracked_days_only(apply_filters(sessions, full))
    tab = funnel.funnel_table(df)
    weak = funnel.weakest_step(tab)
    sql, _ = c.query(f"""
        SELECT SUM(sessions_with_view_item) v, SUM(sessions_with_add_to_cart) a,
               SUM(sessions_with_begin_checkout) b, SUM(sessions_with_add_shipping_info) s,
               SUM(sessions_with_add_payment_info) p, SUM(sessions_payment_and_purchase) pp
        FROM `{P}.kpi.v_kpi_funnel` WHERE is_add_to_cart_tracked""", purpose="eval_bs_s3_funnel")
    r = sql.iloc[0]
    sql_rates = [r.a / r.v, r.b / r.a, r.s / r.b, r.p / r.s, r.pp / r.p]
    app_rates = tab.step_rate.dropna().tolist()
    ok = len(app_rates) == 5 and all(close(x, y, 1e-9) for x, y in zip(app_rates, sql_rates))
    case("S3", "TC3.1", "Specialist: khách hàng rời phễu nhiều nhất ở bước nào?",
         "Phễu chuyển đổi, chỉ các ngày có add_to_cart (74/92 ngày)",
         "5 tỷ lệ chuyển bước = kpi.v_kpi_funnel; bước yếu nhất là bước có step_rate nhỏ nhất",
         f"Yếu nhất: → {weak.label} ({pct(weak.step_rate)} đi tiếp, rơi {pct(weak.drop_rate)}). "
         + " | ".join(f"{l}: {pct(v)}" for l, v in zip(tab.label[1:], app_rates)), ok,
         {"app": tab.to_dict("records"), "sql_rates": sql_rates})

    by_dev = funnel.step_rates_by(df, "device_category")
    all_dev = funnel.step_rates_by(df, "device_category", min_sessions=0)
    sqld, _ = c.query(f"""
        SELECT device_category, SUM(sessions_with_view_item) v, SUM(sessions_with_add_to_cart) a,
               SUM(total_sessions) n, SUM(sessions_with_purchase) buy
        FROM `{P}.kpi.v_kpi_funnel` WHERE is_add_to_cart_tracked GROUP BY 1""", purpose="eval_bs_s3_device")
    sqld = sqld.set_index("device_category")
    weighted_cr = all_dev["sessions_with_purchase"].sum() / all_dev["total_sessions"].sum()
    sql_weighted_cr = sqld["buy"].sum() / sqld["n"].sum()
    overall_cr = kpi.summarize(df)["conversion_rate"]
    ok = (all(close(by_dev.loc[d, funnel.STEPS[1].label], sqld.loc[d, "a"] / sqld.loc[d, "v"], 1e-9)
              and close(by_dev.loc[d, "conversion_rate"], sqld.loc[d, "buy"] / sqld.loc[d, "n"], 1e-9)
              for d in by_dev.index)
          and close(weighted_cr, sql_weighted_cr, 1e-9)
          and close(weighted_cr, overall_cr, 1e-9))
    case("S3", "TC3.2", "Specialist: thiết bị nào chuyển đổi kém hơn ở bước thêm giỏ?",
         "Phễu → chia theo thiết bị (74 ngày có add_to_cart)",
         "Tỷ lệ add-to-cart và CR theo thiết bị = SQL; weighted CR trên cùng 74 ngày",
         "; ".join(f"{d}: add-to-cart {pct(by_dev.loc[d, funnel.STEPS[1].label])}, CR "
                   f"{pct(by_dev.loc[d, 'conversion_rate'])}" for d in by_dev.index)
         + f"; weighted CR 74 ngày = {pct(weighted_cr)}", ok,
         {"app": by_dev.reset_index().to_dict("records"),
          "weighted_cr_74_days": weighted_cr, "sql_weighted_cr_74_days": sql_weighted_cr})

    h = drilldown.HIERARCHIES[2]
    prod = apply_product_filters(products, full)
    lvl0 = drilldown.level_table(prod, h, ())
    top_cat = lvl0.iloc[0].key
    lvl1 = drilldown.level_table(prod, h, (top_cat,))
    sqlp, _ = c.query(f"""
        SELECT p.item_category, SUM(item_revenue_usd) revenue, SUM(units_sold) units
        FROM `{P}.marts.fct_product_performance` f JOIN `{P}.core.dim_product` p USING (product_key)
        GROUP BY 1 ORDER BY revenue DESC""", purpose="eval_bs_s3_products")
    ok = (sqlp.iloc[0].item_category == top_cat
          and close(lvl0.iloc[0].item_revenue_usd, sqlp.iloc[0].revenue, 0.01)
          and close(lvl1.item_revenue_usd.sum(), lvl0.iloc[0].item_revenue_usd, 0.01))
    case("S3", "TC3.3", "Specialist: nhóm sản phẩm và sản phẩm nào bán chạy nhất?",
         "Phân tích chi tiết → Nhóm sản phẩm → Sản phẩm (drill-down)",
         "Nhóm dẫn đầu = SQL trên fct_product_performance; tổng con = giá trị nút cha (roll-up)",
         f"{top_cat}: {fmt_usd(lvl0.iloc[0].item_revenue_usd)} ({pct(lvl0.iloc[0].revenue_share)}); "
         f"sản phẩm đầu: {lvl1.iloc[0].key} ({fmt_usd(lvl1.iloc[0].item_revenue_usd)})", ok,
         {"categories": lvl0.head(10).to_dict("records"), "top_products": lvl1.head(5).to_dict("records")})

    daily = kpi.time_series(apply_filters(sessions, full), "orders", "Ngày")
    zero = daily[daily.value == 0].period
    sqlz, _ = c.query(f"""
        SELECT d.full_date FROM `{P}.marts.fct_daily_ecommerce` m JOIN `{P}.core.dim_date` d USING (date_key)
        GROUP BY 1 HAVING SUM(orders) = 0 ORDER BY 1""", purpose="eval_bs_s3_gaps")
    sql_zero = pd.to_datetime(sqlz.full_date)
    rev = kpi.time_series(apply_filters(sessions, full), "revenue_usd", "Ngày").set_index("period").value
    late = rev.loc["2021-01-26":"2021-01-31"]
    normal = rev.loc["2020-11-11":"2021-01-25"]
    note = kpi.data_gap_note(pd.Timestamp("2020-11-01"), pd.Timestamp("2021-01-31"))
    ok = (list(zero) == list(sql_zero) and len(zero) > 0
          # every zero-order day must lie inside a data gap documented in kpi.DATA_GAPS
          and all(any(first <= d <= last for first, last, _ in kpi.DATA_GAPS) for d in zero)
          and late.mean() < 0.25 * normal.median() and note is not None)
    case("S3", "TC3.4", "Vận hành: ngày nào doanh thu bất thường, do kinh doanh hay do dữ liệu?",
         "Xu hướng theo ngày (đơn hàng, doanh thu) + ghi chú khoảng thiếu dữ liệu",
         "Phát hiện các ngày 0 đơn (khớp SQL) và đoạn cuối kỳ sụt mạnh; dashboard gắn ghi chú data gap",
         f"{len(zero)} ngày 0 đơn ({', '.join(f'{d:%d/%m}' for d in zero[:2])}…{zero.iloc[-2]:%d/%m}, "
         f"{zero.iloc[-1]:%d/%m/%Y}), đều nằm trong 2 khoảng data gap; 26–31/01/2021 trung bình "
         f"{late.mean():,.0f} USD/ngày so với trung vị {normal.median():,.0f} USD/ngày; ghi chú hiển thị", ok,
         {"zero_order_days": [f"{d:%Y-%m-%d}" for d in zero]})

    f = Filters(start=pd.Timestamp("2020-12-01"), end=pd.Timestamp("2020-12-31"),
                channels=("Organic Search",), devices=("mobile",))
    sub = apply_filters(sessions, f)
    comp = trace.components(sub, "conversion_rate")
    sql_text, params = trace.verification_sql("conversion_rate", f, P)
    vdf, _ = c.query(sql_text, params, purpose="eval_bs_s3_trace", max_bytes=c.PROJECT_GUARD_BYTES)
    v = vdf.iloc[0]
    ok = (int(v.numerator) == comp["numerator"][1] and int(v.denominator) == comp["denominator"][1]
          and close(comp["value"], kpi.summarize(sub)["conversion_rate"], 1e-12))
    case("S3", "TC3.5", "Mọi vai trò: con số CR trên dashboard lấy từ đâu, có khớp kho không?",
         "Truy vết số liệu: CR, 12/2020, Organic Search, mobile",
         "Tử số/mẫu số trên UI = SQL kiểm chứng trên Core với cùng bộ lọc",
         f"{comp['numerator'][1]:,}/{comp['denominator'][1]:,} = {pct(comp['value'])}; "
         f"SQL {int(v.numerator):,}/{int(v.denominator):,}", ok)


def main():
    sessions, products, info = c.dashboard_frames()
    full = Filters(start=pd.Timestamp(c.PERIOD_START), end=pd.Timestamp(c.PERIOD_END))
    for name, fn, args in (("S1", s1, (sessions, products, full)), ("S2", s2, (sessions, full)),
                           ("S3", s3, (sessions, products, full))):
        print(f"== {name}")
        try:
            fn(*args)
        except Exception:
            import traceback
            CASES.append({"scenario": name, "case": f"{name}-ERROR", "question": "", "input": "",
                          "expected": "", "actual": traceback.format_exc()[-1500:], "status": "ERROR"})
            print(traceback.format_exc()[-1500:])
    c.save_csv("business_test_cases", [{k: v for k, v in x.items() if k != "evidence"} for x in CASES])
    c.save_json("business_scenarios", {
        "environment": c.environment_info(), "frames": info, "cases": CASES,
        "passed": sum(x["status"] == "PASS" for x in CASES), "total": len(CASES),
        "status": c.status(all(x["status"] == "PASS" for x in CASES))})


if __name__ == "__main__":
    main()
