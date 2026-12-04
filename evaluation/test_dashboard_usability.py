"""3.2 Usability & interactivity of the Streamlit DSS on real BigQuery data.

U0  existing dashboard test suites (tests/test_dashboard*.py, CSV export).
U1  cold data load from BigQuery (same SQL/loader as the app).
U2  every one of the 9 pages rendered with streamlit.testing AppTest on the
    real data: render time, exceptions, page title.
U3  role-based navigation (CMO / Manager / Specialist homes and page links).
U4  multi-dimensional filters: consistency and latency.
U5  drill-down / roll-up: children add up to their parent (3 hierarchies).
U6  what-if simulation: zero change = baseline, linearity, CR cap.
U7  threshold alerts: lower thresholds never produce fewer alerts.
U8  traceability: numerator/denominator of several KPIs re-checked on Core.
U9  Looker Studio CSV export for one week (3 KPI views).

Output: results/dashboard_usability.json, results/usability_test_cases.csv
"""

from __future__ import annotations

import json
import os
import shutil
import time

import numpy as np
import pandas as pd

import _common as c

os.environ["DASHBOARD_DATA_SOURCE"] = "bigquery"
os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
os.environ["STREAMLIT_SERVER_HEADLESS"] = "true"
os.environ["BQ_USAGE_LOG"] = str(c.USAGE_LOG)

from src.dashboard import kpi  # noqa: E402
from src.dashboard.analysis import alerts, drilldown, scenario, trace  # noqa: E402
from src.dashboard.filters import Filters, apply_filters  # noqa: E402
from src.dashboard.roles import PAGE_URLS  # noqa: E402

APP = c.REPO_ROOT / "src" / "dashboard" / "app.py"
CASES: list[dict] = []
PAGE_TITLES = {
    "tong-quan": "Tổng quan", "so-sanh": "So sánh hiệu suất", "chat-luong-kenh": "Chất lượng kênh",
    "pheu": "Phễu chuyển đổi", "chi-tiet": "Phân tích chi tiết", "phan-khuc": "Phân khúc khách hàng",
    "canh-bao": "Cảnh báo theo ngưỡng", "mo-phong": "Mô phỏng kịch bản", "truy-vet": "Truy vết số liệu",
}


def case(cid, feature, action, expected, actual, ok, ms=None):
    CASES.append({"case": cid, "feature": feature, "action": action, "expected": expected,
                  "actual": actual, "time_ms": ms, "status": c.status(bool(ok))})
    print(f"   {cid}: {c.status(bool(ok))} {actual[:100]}")


def u0():
    r = c.run_pytest(["tests/test_dashboard.py", "tests/test_dashboard_analysis.py",
                      "tests/test_dashboard_edge_cases.py", "tests/test_dashboard_management_ui.py",
                      "tests/test_dashboard_roles.py", "tests/test_export_kpi_csv.py"], "dashboard")
    case("U0", "Bộ test dashboard có sẵn (mock)", "pytest 6 file test dashboard + export CSV",
         "Tất cả pass", f"{r['passed']}/{r['tests']} pass trong {r['elapsed_s']} s", r["status"] == "PASS")
    return r


def u1():
    sessions, products, info = c.dashboard_frames(force=True)
    total = info["sessions_load_s"] + info["products_load_s"]
    case("U1", "Tải dữ liệu lần đầu (cold) từ BigQuery",
         "load_sessions + load_products (SQL của app, guard 128 MiB)",
         "Tải xong < 30 s, đủ 360.129 phiên", f"{total:.1f} s ({info['sessions_rows']:,} phiên, "
         f"{info['products_rows']:,} dòng sản phẩm; RAM frame {info['sessions_mem_mib'] + info['products_mem_mib']:.0f} MiB)",
         total < 30 and info["sessions_rows"] == 360_129, round(total * 1000))
    return sessions, products, info


def u2():
    from streamlit.testing.v1 import AppTest
    from streamlit.util import calc_hash
    rows = []
    at = AppTest.from_file(str(APP), default_timeout=180)
    at.session_state["management_role"] = "all"
    t0 = time.perf_counter()
    at.run()
    first = time.perf_counter() - t0
    rows.append({"page": "tong-quan (first run, cold cache)", "seconds": round(first, 2),
                 "exceptions": len(at.exception), "title": [t.value for t in at.title]})
    for url in PAGE_URLS:
        at._page_hash = calc_hash(url)          # st.Page hashes its url_path
        t0 = time.perf_counter()
        at.run()
        sec = time.perf_counter() - t0
        rows.append({"page": url, "seconds": round(sec, 2), "exceptions": len(at.exception),
                     "errors": [str(e.value)[:200] for e in at.error],
                     "title": [t.value for t in at.title], "charts": len(at.get("plotly_chart")),
                     "dataframes": len(at.dataframe), "metrics": len(at.metric)})
    ok_pages = [r for r in rows[1:] if r["exceptions"] == 0 and r["title"]]
    warm = [r["seconds"] for r in rows[1:]]
    case("U2", "Hiển thị 9 trang trên dữ liệu thật",
         "AppTest: chạy app (cache lạnh) rồi mở lần lượt 9 trang",
         "9/9 trang có tiêu đề, 0 exception; trang (cache ấm) < 5 s",
         f"{len(ok_pages)}/9 trang OK; lần đầu {first:.1f} s; mỗi trang {min(warm):.2f}–{max(warm):.2f} s "
         f"(trung vị {np.median(warm):.2f} s)", len(ok_pages) == 9 and max(warm) < 5,
         round(float(np.median(warm)) * 1000))
    return rows


def u3():
    from streamlit.testing.v1 import AppTest
    expect = {"cmo": ("Tổng quan điều hành", 6), "manager": ("So sánh hiệu suất", 6),
              "specialist": ("Phễu chuyển đổi", 4), "all": ("Tổng quan điều hành", 9)}
    got, ok = {}, True
    for role, (title, links) in expect.items():
        at = AppTest.from_file(str(APP), default_timeout=180)
        at.session_state["management_role"] = role
        at.run()
        titles = [t.value for t in at.title]
        got[role] = {"title": titles, "links": len(at.sidebar.page_link)}
        ok &= titles == [title] and len(at.sidebar.page_link) == links and not at.exception
    case("U3", "Điều hướng theo vai trò", "Chọn CMO / Manager / Specialist / Tất cả",
         "Trang chủ đúng vai trò; 6/6/4/9 liên kết trang",
         "; ".join(f"{r}: {v['title'][0] if v['title'] else '—'} ({v['links']} trang)" for r, v in got.items()), ok)
    return got


def u4(sessions):
    f = Filters(start=pd.Timestamp("2020-12-01"), end=pd.Timestamp("2020-12-31"),
                channels=("Organic Search", "Direct"), devices=("mobile", "desktop"),
                countries=("United States",), user_type="Người dùng mới")
    ms = c.median_time(lambda: kpi.summarize(apply_filters(sessions, f)))
    sub = apply_filters(sessions, f)
    parts = sum(len(apply_filters(sessions, Filters(start=f.start, end=f.end, channels=(ch,),
                                                     devices=f.devices, countries=f.countries,
                                                     user_type=f.user_type)))
                for ch in f.channels)
    ok = (len(sub) == parts and sub.channel_group.isin(f.channels).all()
          and sub.device_category.isin(f.devices).all() and (sub.is_new_user_session == 1).all()
          and sub.session_date.between(f.start, f.end).all())
    s = kpi.summarize(sub)
    case("U4", "Bộ lọc đa chiều", "12/2020 × {Organic Search, Direct} × {mobile, desktop} × US × người dùng mới",
         "Chỉ giữ đúng các phiên thỏa mọi điều kiện; tổng theo từng kênh = tổng chung; < 500 ms",
         f"{len(sub):,} phiên, CR {100 * s['conversion_rate']:.2f}%, doanh thu {s['revenue_usd']:,.0f} USD; "
         f"lọc + tính KPI {ms} ms", ok and ms < 500, ms)


def u5(sessions, products):
    full = Filters(start=pd.Timestamp(c.PERIOD_START), end=pd.Timestamp(c.PERIOD_END))
    df = apply_filters(sessions, full)
    results = []
    # channel -> source/medium -> campaign
    h = drilldown.HIERARCHIES[0]
    t0 = time.perf_counter()
    l0 = drilldown.level_table(df, h, ())
    ch = l0.iloc[0].key
    l1 = drilldown.level_table(df, h, (ch,))
    sm = l1.iloc[0].key
    l2 = drilldown.level_table(df, h, (ch, sm))
    ms = round((time.perf_counter() - t0) * 1000, 1)
    ok1 = (l1.sessions.sum() == l0.iloc[0].sessions and l2.sessions.sum() == l1.iloc[0].sessions
           and abs(l1.revenue_usd.sum() - l0.iloc[0].revenue_usd) < 0.01
           and abs(l0.sessions.sum() - len(df)) == 0)
    results.append(f"Kênh→Nguồn→Chiến dịch ({ch} → {sm}: {len(l2)} chiến dịch)")
    # month -> week -> day
    h = drilldown.HIERARCHIES[1]
    prep = drilldown.prepare(df, h)
    m0 = drilldown.level_table(prep, h, ())
    month = m0.iloc[1].key
    w1 = drilldown.level_table(prep, h, (month,))
    week = w1.iloc[1].key
    d2 = drilldown.level_table(prep, h, (month, week))
    ok2 = (w1.sessions.sum() == m0.iloc[1].sessions and d2.sessions.sum() == w1.iloc[1].sessions
           and abs(w1.revenue_usd.sum() - m0.iloc[1].revenue_usd) < 0.01)
    results.append(f"Tháng→Tuần→Ngày ({month:%m/%Y}: {len(w1)} tuần, tuần {week:%d/%m}: {len(d2)} ngày)")
    # category -> product
    h = drilldown.HIERARCHIES[2]
    p0 = drilldown.level_table(products, h, ())
    p1 = drilldown.level_table(products, h, (p0.iloc[0].key,))
    ok3 = (abs(p1.item_revenue_usd.sum() - p0.iloc[0].item_revenue_usd) < 0.01
           and abs(p0.item_revenue_usd.sum() - products.item_revenue_usd.sum()) < 0.01)
    results.append(f"Nhóm SP→SP ({p0.iloc[0].key}: {len(p1)} SP)")
    case("U5", "Drill-down / roll-up (3 phân cấp)",
         "Khoan sâu nút lớn nhất mỗi cấp, rồi cộng ngược lên",
         "Tổng các nút con = nút cha (phiên, doanh thu) ở mọi cấp",
         "; ".join(results) + f"; kênh 3 cấp {ms} ms", ok1 and ok2 and ok3, ms)


def u6(sessions):
    full = Filters(start=pd.Timestamp(c.PERIOD_START), end=pd.Timestamp(c.PERIOD_END))
    base = scenario.baseline(apply_filters(sessions, full))
    zero = scenario.totals(scenario.simulate(base, "channel_group", {}, {}))
    groups = base.channel_group.tolist()
    up = scenario.totals(scenario.simulate(base, "channel_group", {g: 0.1 for g in groups}, {}))
    capped = scenario.simulate(base, "channel_group", {}, {g: 100.0 for g in groups})
    ok = (abs(zero["revenue_new"] - zero["revenue"]) < 0.01 and abs(zero["orders_new"] - zero["orders"]) < 1e-6
          and abs(up["revenue_new"] / up["revenue"] - 1.1) < 1e-9
          and (capped.conversion_rate_new <= 1).all())
    case("U6", "Mô phỏng what-if", "Giả định 0%; +10% traffic mọi kênh; CR ×101",
         "0% = hiện trạng; +10% traffic → +10% doanh thu (CR, AOV giữ nguyên); CR mới ≤ 100%",
         f"0% → chênh {zero['revenue_new'] - zero['revenue']:.2f} USD; +10% → doanh thu ×"
         f"{up['revenue_new'] / up['revenue']:.4f}; CR tối đa sau cap {capped.conversion_rate_new.max():.2f}", ok)


def u7(sessions):
    prev = apply_filters(sessions, Filters(start=pd.Timestamp("2020-12-01"), end=pd.Timestamp("2020-12-31")))
    cur = apply_filters(sessions, Filters(start=pd.Timestamp("2021-01-01"), end=pd.Timestamp("2021-01-31")))
    counts = {}
    for t in (0.1, 0.2, 0.4):
        counts[t] = len(alerts.evaluate(prev, cur, "channel_group", alerts.Thresholds(drop=t, rise=t, spike=t)))
    ms = c.median_time(lambda: alerts.evaluate(prev, cur, "channel_group", alerts.Thresholds()), repeats=3)
    ok = counts[0.1] >= counts[0.2] >= counts[0.4]
    case("U7", "Cảnh báo theo ngưỡng (người dùng chỉnh)", "12/2020 → 01/2021 theo kênh, ngưỡng 10% / 20% / 40%",
         "Ngưỡng thấp hơn không cho ít cảnh báo hơn; phản hồi < 1 s",
         f"Số cảnh báo: 10% → {counts[0.1]}, 20% → {counts[0.2]}, 40% → {counts[0.4]}; {ms} ms",
         ok and ms < 1000, ms)


def u8(sessions):
    f = Filters(start=pd.Timestamp("2021-01-01"), end=pd.Timestamp("2021-01-15"), devices=("desktop",))
    sub = apply_filters(sessions, f)
    out, ok = [], True
    for k in ("revenue_usd", "aov_usd", "engagement_rate", "add_to_cart_rate"):
        comp = trace.components(sub, k)
        sql, params = trace.verification_sql(k, f, c.PROJECT)
        df, _ = c.query(sql, params, purpose="eval_usability_trace", max_bytes=c.PROJECT_GUARD_BYTES)
        num = float(df.numerator[0])
        den = float(df.denominator[0]) if "denominator" in df else None
        match = abs(num - float(comp["numerator"][1])) < 0.01 and (
            den is None or abs(den - float(comp["denominator"][1])) < 0.01)
        ok &= match
        out.append(f"{k} {'khớp' if match else 'LỆCH'}")
    case("U8", "Truy vết số liệu", "4 KPI, 01–15/01/2021, desktop: so tử/mẫu UI với SQL Core",
         "Tử số và mẫu số khớp SQL kiểm chứng", "; ".join(out), ok)


def u9():
    from scripts.export_kpi_csv import export_snapshots
    out = c.WORK_DIR / "looker_csv"
    if out.exists():
        shutil.rmtree(out)
    t0 = time.perf_counter()
    manifest = export_snapshots(c.client(), c.PROJECT, out, "2020-12-12", "2020-12-18",
                                c.PROJECT_GUARD_BYTES, usage_log=c.USAGE_LOG)
    sec = time.perf_counter() - t0
    files = sorted(out.glob("*.csv"))
    rows = {p.stem: sum(1 for _ in p.open()) - 1 for p in files}
    ok = len(files) == 3 and all(v > 0 for v in rows.values())
    case("U9", "Xuất CSV cho Looker Studio", "export_kpi_csv: 12–18/12/2020, 3 KPI view",
         "3 file CSV có dữ liệu, kiểm tra ngày/schema, guard 128 MiB",
         ", ".join(f"{k}: {v} dòng" for k, v in rows.items()) + f"; {sec:.1f} s", ok, round(sec * 1000))
    return {"rows": rows, "manifest": manifest}


def main():
    report = {"environment": c.environment_info()}
    report["U0_existing_tests"] = u0()
    sessions, products, info = u1()
    report["U1_frames"] = info
    for name, fn, args in (("U2_pages", u2, ()), ("U3_roles", u3, ()), ("U4", u4, (sessions,)),
                           ("U5", u5, (sessions, products)), ("U6", u6, (sessions,)),
                           ("U7", u7, (sessions,)), ("U8", u8, (sessions,)), ("U9_csv", u9, ())):
        print(f"== {name}")
        try:
            res = fn(*args)
            if res is not None:
                report[name] = res
        except Exception:
            import traceback
            tb = traceback.format_exc()[-1500:]
            CASES.append({"case": name, "feature": name, "action": "", "expected": "",
                          "actual": tb, "time_ms": None, "status": "ERROR"})
            print(tb)
    report["cases"] = CASES
    report["passed"] = sum(x["status"] == "PASS" for x in CASES)
    report["total"] = len(CASES)
    c.save_csv("usability_test_cases", CASES)
    c.save_json("dashboard_usability", report)


if __name__ == "__main__":
    main()
