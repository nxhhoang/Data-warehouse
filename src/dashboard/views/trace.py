"""Feature 10 — Number traceability, in two layers.

Business layer (default view, for executives): what the KPI means, how it is
calculated in words and as an equation with the real numbers, what it
includes and leaves out, and how each channel contributes. No SQL, event or
table names appear here.

Technical layer (collapsed, for analysts): the dictionary formula, the
lineage path, the source sessions and an independent recomputation on the
warehouse. A successful recomputation also shows as a badge at the top.
"""

import plotly.express as px
import streamlit as st

from src.dashboard import kpi
from src.dashboard.analysis import trace
from src.dashboard.context import PageContext
from src.dashboard.data import run_query
from src.dashboard.filters import apply_filters
from src.dashboard.formatting import NEUTRAL, fmt_delta, fmt_value, style_figure
from src.dashboard.views.common import data_gap_badge, filter_parts

# Set by other pages (e.g. the overview's "Truy vết" button) before switching here
REQUEST_KEY = "trace_kpi"
CHECKS_KEY = "tv_checks"
SHOWN_RECORDS = 200


def _filter_summary(ctx: PageContext) -> str:
    f = ctx.filters
    return " · ".join([f"{f.start:%d/%m/%Y} – {f.end:%d/%m/%Y}", *filter_parts(f)])


def _part_value(label: str, value) -> str:
    return fmt_value(value, "USD" if "USD" in label else "x", whole_usd=True)

def _quality_notes(ctx: PageContext, kpi_id: str) -> list[str]:
    notes = list(kpi.kpi_dictionary()[kpi_id].get("caveats", []))
    order_note = kpi.data_gap_note(ctx.filters.start, ctx.filters.end)
    if order_note and kpi_id in kpi.ORDER_KPIS:
        notes.append(order_note)
    if kpi_id in kpi.CART_DEPENDENT and not any("18/92" in n for n in notes):
        notes.append("add_to_cart vắng mặt trong 18/92 ngày; tỷ lệ phụ thuộc giỏ hàng bị méo "
                     "nếu khoảng thời gian có các ngày đó.")
    if kpi_id in ("orders", "revenue_usd", "aov_usd", "conversion_rate"):
        notes.append("Giao dịch hợp lệ: purchase có transaction_id khác NULL/'(not set)', doanh "
                     "thu > 0, khử trùng theo (user_pseudo_id, transaction_id). Quy tắc này loại "
                     "906 purchase có transaction_id NULL hoặc placeholder, gồm 23 NULL và 883 "
                     "'(not set)' (31.817 USD) trong 92 ngày.")
    return notes


def _check_key(ctx: PageContext, kpi_id: str) -> tuple:
    return kpi_id, repr(ctx.filters)


def _run_check(ctx: PageContext, kpi_id: str, parts: dict, sql: str, params: list) -> None:
    """Button callback: recompute on BigQuery, keep the outcome for the badge."""
    try:
        row = run_query(ctx.settings, sql, params).iloc[0]
    except Exception as exc:  # shown in the analyst tab, never as a badge
        result = {"error": str(exc)}
    else:
        checks = [("Tử số" if parts["denominator"] else "Giá trị",
                   parts["numerator"][1], row["numerator"])]
        if parts["denominator"]:
            checks.append(("Mẫu số", parts["denominator"][1], row["denominator"]))
        ok = all(abs(float(dash) - float(dw)) <= 0.01 for _, dash, dw in checks)
        result = {"ok": ok, "checks": checks}
    st.session_state.setdefault(CHECKS_KEY, {})[_check_key(ctx, kpi_id)] = result


def _badges(ctx: PageContext, kpi_id: str) -> None:
    sessions = ctx.sessions["session_date"]
    with st.container(horizontal=True, gap="small"):
        st.badge(f"Dữ liệu {sessions.min():%d/%m/%Y} – {sessions.max():%d/%m/%Y}",
                 icon=":material/calendar_month:", color="gray",
                 help="Bộ dữ liệu mẫu thương mại điện tử của Google Analytics 4.")
        result = st.session_state.get(CHECKS_KEY, {}).get(_check_key(ctx, kpi_id), {})
        if result.get("ok") is True:
            st.badge("Đã đối soát với kho dữ liệu", icon=":material/verified:", color="green",
                     help="Tính lại trực tiếp từ kho dữ liệu cho cùng bộ lọc và ra cùng kết quả.")
        elif result.get("ok") is False:
            st.badge("Lệch so với kho dữ liệu", icon=":material/error:", color="red",
                     help="Xem thẻ Đối soát trong phần Chi tiết kỹ thuật.")
        if kpi_id in kpi.ORDER_KPIS:
            data_gap_badge((ctx.filters.start, ctx.filters.end))


def _headline(ctx: PageContext, kpi_id: str, parts: dict) -> None:
    meta = kpi.kpi_dictionary()[kpi_id]
    f = ctx.filters
    prev_start, prev_end = kpi.previous_period(f.start, f.end)
    delta = None
    if prev_start >= ctx.sessions["session_date"].min():
        before = apply_filters(ctx.sessions, f.with_dates(prev_start, prev_end))
        delta = fmt_delta(kpi.relative_change(parts["value"],
                                              trace.components(before, kpi_id)["value"]))
    with st.container(border=True):
        left, right = st.columns([1, 2], gap="medium")
        left.metric(meta["name"], fmt_value(parts["value"], meta["unit"]),
                    delta=delta, delta_description="so với kỳ trước" if delta else None)
        with right:
            st.markdown("**Chỉ số này là gì?**")
            st.markdown(trace.DEFINITIONS[kpi_id])
            st.caption(f"Phạm vi: {_filter_summary(ctx)}")


def _equation(kpi_id: str, parts: dict) -> None:
    meta = kpi.kpi_dictionary()[kpi_id]
    with st.container(border=True):
        st.markdown("**Cách tính**")
        st.markdown(trace.calculation_words(kpi_id))
        if not parts["denominator"]:
            return
        (num_label, num), (den_label, den) = parts["numerator"], parts["denominator"]
        one_minus = parts["shape"] == "one_minus_ratio"
        cols = st.columns([4, 1, 4, 1, 4], vertical_alignment="center")
        cols[0].metric(num_label, _part_value(num_label, num), border=True)
        cols[1].markdown("### ÷", text_alignment="center")
        cols[2].metric(den_label, _part_value(den_label, den), border=True)
        cols[3].markdown("### " + ("→" if one_minus else "="), text_alignment="center")
        cols[4].metric(f"100% − tỷ lệ = {meta['name'].lower()}" if one_minus else meta["name"],
                       fmt_value(parts["value"], meta["unit"]), border=True)


def _scope(kpi_id: str) -> None:
    lists = trace.scope(kpi_id)
    with st.container(border=True):
        left, right = st.columns(2, gap="medium")
        with left:
            st.markdown("**Bao gồm**")
            st.markdown("\n".join(f"- {line}" for line in lists["included"]))
        with right:
            st.markdown("**Không bao gồm**")
            st.markdown("\n".join(f"- {line}" for line in lists["excluded"])
                        or "Không loại trừ dữ liệu nào.")
        for note in lists["notes"]:
            st.markdown(f":orange[:material/info:] {note}")


def _by_channel(df, kpi_id: str, overall: float) -> None:
    meta = kpi.kpi_dictionary()[kpi_id]
    table = kpi.breakdown(df, "channel_group").sort_values(kpi_id)
    unit = meta["unit"]
    fig = px.bar(table, x=kpi_id, y="channel_group", orientation="h",
                 text=table[kpi_id].map(
                     lambda v: fmt_value(v, unit, whole_usd=kpi_id == "revenue_usd")))
    fig.update_traces(textposition="outside", cliponaxis=False,
                      hovertemplate="%{y}: %{text}<extra></extra>")
    fig.update_layout(hovermode="closest")
    fig.update_xaxes(range=[0, max(table[kpi_id].max(), overall) * 1.3 or 1],
                     showticklabels=False)
    if trace.COMPONENTS[kpi_id][2] != "value":  # a rate: compare each channel with the whole
        fig.add_vline(x=overall, line=dict(color=NEUTRAL, width=1, dash="dot"),
                      annotation_text=f"Toàn bộ {fmt_value(overall, unit)}",
                      annotation_position="top", annotation_font=dict(color=NEUTRAL, size=11))
    fig = style_figure(fig, height=80 + 34 * len(table))
    fig.update_layout(margin=dict(t=28))  # room for the reference line's label
    with st.container(border=True):
        st.markdown(f"**{meta['name']} theo kênh**")
        st.plotly_chart(fig, width="stretch")


def _technical(ctx: PageContext, kpi_id: str, df, parts: dict) -> None:
    meta = kpi.kpi_dictionary()[kpi_id]
    with st.expander("Chi tiết kỹ thuật (dành cho phân tích viên)", icon=":material/code:"):
        formula, lineage, records_tab, check = st.tabs(
            ["Công thức", "Luồng dữ liệu", "Bản ghi nguồn", "Đối soát với kho"])
        with formula:
            st.markdown(f"**Nhóm:** {meta['group']}  \n**Định nghĩa:** {meta['formula_text']}")
            st.code(meta["sql_formula"], language="sql")
            notes = list(meta.get("caveats", []))
            if kpi_id in ("orders", "revenue_usd", "aov_usd", "conversion_rate"):
                notes.append("Giao dịch hợp lệ: purchase có transaction_id khác NULL/'(not set)', "
                             "doanh thu > 0, khử trùng theo (user_pseudo_id, transaction_id).")
            st.markdown("\n".join(f"- {n}" for n in notes))
        with lineage:
            st.graphviz_chart(trace.lineage_dot(kpi_id), width="stretch")
        with records_tab:
            records = trace.source_records(df, kpi_id)
            st.caption(f"{fmt_value(len(records), 'phiên')} phiên tạo nên con số này.")
            shown = records.head(SHOWN_RECORDS).assign(
                session_date=lambda d: d["session_date"].dt.strftime("%d/%m/%Y"))
            st.dataframe(shown, hide_index=True, width="stretch")
            csv = records.assign(session_date=records["session_date"].dt.date).to_csv(index=False)
            st.download_button("Tải toàn bộ bản ghi (CSV)", csv.encode("utf-8"),
                               file_name=f"truy_vet_{kpi_id}.csv", mime="text/csv",
                               icon=":material/download:")
        with check:
            _check_tab(ctx, kpi_id, parts)


def _check_tab(ctx: PageContext, kpi_id: str, parts: dict) -> None:
    sql, params = trace.verification_sql(kpi_id, ctx.filters,
                                         ctx.settings.project_id or "<project>")
    st.code(sql, language="sql")
    st.caption("Tham số: " + ", ".join(f"@{n} = {v}" for n, _, v in params))
    if ctx.settings.data_source != "bigquery":
        st.info("Đối chiếu trực tiếp với kho chỉ chạy ở chế độ DASHBOARD_DATA_SOURCE=bigquery.")
        return
    st.button("Chạy đối chiếu trên BigQuery", icon=":material/fact_check:",
              on_click=_run_check, args=(ctx, kpi_id, parts, sql, params))
    result = st.session_state.get(CHECKS_KEY, {}).get(_check_key(ctx, kpi_id))
    if not result:
        return
    if "error" in result:
        st.error(f"Không chạy được truy vấn: {result['error']}", icon=":material/error:")
        return
    for label, dash, dw in result["checks"]:
        st.write(f"{label}: dashboard **{fmt_value(float(dash), 'x')}** · "
                 f"kho **{fmt_value(float(dw), 'x')}**")
    if result["ok"]:
        st.success("Khớp: con số trên dashboard bằng kết quả tính trực tiếp từ kho.",
                   icon=":material/check_circle:")
    else:
        st.error("Lệch giữa dashboard và kho, cần kiểm tra lại dữ liệu đã tải hoặc bộ lọc.",
                 icon=":material/error:")


def render(ctx: PageContext) -> None:
    """Draw the traceability page."""
    st.title("Truy vết số liệu")
    ids = trace.traceable_kpis()
    if REQUEST_KEY in st.session_state:
        st.session_state["tv_kpi"] = st.session_state.pop(REQUEST_KEY)
    kpi_id = st.selectbox("Chỉ số", ids, format_func=kpi.label, key="tv_kpi", width=360)
    df = ctx.filtered
    if df.empty:
        st.warning("Không có phiên nào khớp bộ lọc hiện tại.")
        return
    parts = trace.components(df, kpi_id)

    _badges(ctx, kpi_id)
    _headline(ctx, kpi_id, parts)
    _equation(kpi_id, parts)
    left, right = st.columns(2, gap="small")
    with left:
        _scope(kpi_id)
    with right:
        _by_channel(df, kpi_id, parts["value"])
    _technical(ctx, kpi_id, df, parts)
