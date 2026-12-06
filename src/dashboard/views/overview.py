"""Feature 1 — Executive overview: headline KPIs vs the previous period,
trend by day/week/month, and the breakdown by channel."""

import pandas as pd
import plotly.express as px
import streamlit as st

from src.dashboard import kpi
from src.dashboard.context import PageContext
from src.dashboard.filters import apply_filters
from src.dashboard.formatting import (fmt_delta, fmt_value, kpi_display_table, show_table,
                                      style_figure)
from src.dashboard.views.common import active_filters, data_gap_badge

HEADLINE_KPIS = ("sessions", "users", "conversion_rate", "orders", "revenue_usd", "aov_usd")
TABLE_KPIS = ("sessions", "users", "conversion_rate", "orders", "revenue_usd",
              "revenue_per_session_usd", "revenue_share_total")
# Trend and channel cards sit side by side; the chart heights keep them level
TREND_HEIGHT = 330
CHANNEL_HEIGHT = 400

_label, _unit = kpi.label, kpi.unit


def _daily(df: pd.DataFrame) -> pd.DataFrame:
    """Every headline KPI per day, for the sparklines (one summarize per day)."""
    days = {day: kpi.summarize(part) for day, part in df.groupby("session_date", sort=True)}
    return pd.DataFrame.from_dict(days, orient="index")


def _tile_value(kpi_id: str, value) -> str:
    # Whole dollars for revenue: the cents push it past the tile width
    return fmt_value(value, _unit(kpi_id), whole_usd=kpi_id == "revenue_usd")


def _render_headline(ctx: PageContext, df: pd.DataFrame) -> None:
    f = ctx.filters
    current = kpi.summarize(df)
    prev_start, prev_end = kpi.previous_period(f.start, f.end)
    has_previous = prev_start >= ctx.sessions["session_date"].min()
    previous = (kpi.summarize(apply_filters(ctx.sessions, f.with_dates(prev_start, prev_end)))
                if has_previous else {})
    st.caption(f"{f.start:%d/%m/%Y} – {f.end:%d/%m/%Y} · " + (
        f"so với {prev_start:%d/%m/%Y} – {prev_end:%d/%m/%Y}" if has_previous
        else "chưa có kỳ trước để so sánh"))

    daily = _daily(df)
    grid = st.grid(3, gap="small")
    for kpi_id in HEADLINE_KPIS:
        delta = fmt_delta(kpi.relative_change(current[kpi_id], previous.get(kpi_id)))
        grid.metric(
            _label(kpi_id), _tile_value(kpi_id, current[kpi_id]),
            delta=delta, delta_description="so với kỳ trước" if delta else None,
            chart_data=daily[kpi_id].tolist(), chart_type="area", border=True,
            help=kpi.kpi_dictionary()[kpi_id]["formula_text"],
        )


def _render_trend(ctx: PageContext, df: pd.DataFrame) -> None:
    title, action = st.columns([3, 1], vertical_alignment="center")
    title.markdown("**Xu hướng**")
    left, right = st.columns([3, 2], vertical_alignment="bottom")
    options = list(kpi.summarize(df.head(0)).keys())
    kpi_id = left.selectbox("Chỉ số", options, index=options.index("revenue_usd"),
                            format_func=_label, key="ov_trend_kpi")
    grain = right.segmented_control("Theo", list(kpi.GRAINS), default="Ngày",
                                    key="ov_trend_grain") or "Ngày"
    # Feature 10: open the traceability page on the KPI being looked at
    trace_page = ctx.pages.get("truy-vet")
    with action.container(horizontal=True, horizontal_alignment="right"):
        clicked = trace_page and st.button(
            "Truy vết", key="ov_trace", icon=":material/manage_search:", type="tertiary",
            help="Chỉ số này được tính thế nào và từ dữ liệu nào")
    if clicked:
        st.session_state["trace_kpi"] = kpi_id
        st.switch_page(trace_page)

    series = kpi.time_series(df, kpi_id, grain)
    fig = px.line(series, x="period", y="value", markers=grain != "Ngày")
    fig.update_traces(line=dict(width=2), connectgaps=False,
                      hovertemplate="%{y}<extra></extra>", name=_label(kpi_id))
    fig.update_xaxes(tickformat="%d/%m/%Y" if grain == "Tháng" else "%d/%m",
                     hoverformat="%d/%m/%Y")
    if _unit(kpi_id) == "%":
        fig.update_yaxes(tickformat=".1%")
    st.plotly_chart(style_figure(fig, height=TREND_HEIGHT), width="stretch")
    if kpi_id in kpi.ORDER_KPIS:
        data_gap_badge((df["session_date"].min(), df["session_date"].max()))


def _render_channel_bars(table: pd.DataFrame) -> None:
    st.markdown(f"**{_label('revenue_usd')} theo kênh**")
    bars = table.sort_values("revenue_usd")
    fig = px.bar(bars, x="revenue_usd", y="channel_group", orientation="h",
                 text=bars["revenue_usd"].map(lambda v: fmt_value(v, "USD", whole_usd=True)))
    fig.update_traces(textposition="outside", cliponaxis=False,
                      hovertemplate="%{y}: %{text}<extra></extra>")
    fig.update_layout(hovermode="closest")
    fig.update_xaxes(range=[0, bars["revenue_usd"].max() * 1.3 or 1], showticklabels=False)
    st.plotly_chart(style_figure(fig, height=CHANNEL_HEIGHT), width="stretch")


def render(ctx: PageContext) -> None:
    """Draw the overview page."""
    st.title("Tổng quan điều hành")
    active_filters(ctx, dates=False)
    df = ctx.filtered
    if df.empty:
        st.warning("Không có phiên nào khớp bộ lọc hiện tại.")
        return

    _render_headline(ctx, df)
    table = kpi.breakdown(df, "channel_group")
    trend, channels = st.columns([3, 2], gap="small")
    with trend.container(border=True):
        _render_trend(ctx, df)
    with channels.container(border=True):
        _render_channel_bars(table)
    with st.container(border=True):
        st.markdown("**Hiệu suất theo kênh**")
        show_table(kpi_display_table(table, "channel_group", "Kênh", TABLE_KPIS))
