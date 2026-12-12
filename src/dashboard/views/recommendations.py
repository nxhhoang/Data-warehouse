"""Feature 11 — Recommended actions: what the other pages' findings suggest
doing next, most urgent first, each with its figures and a link to check them."""

import streamlit as st

from src.dashboard.analysis import alerts as al
from src.dashboard.analysis import recommendations as rc
from src.dashboard.context import PageContext
from src.dashboard.filters import USER_TYPES, apply_filters
from src.dashboard.views.common import active_filters, data_gap_badge

WINDOWS = {"7 ngày": 7, "14 ngày": 14, "28 ngày": 28}
# Colour always comes with an icon and the priority's name
PRIORITY_BADGES = {
    rc.HIGH: ":red-badge[:material/priority_high: Ưu tiên cao]",
    rc.MEDIUM: ":orange-badge[:material/flag: Ưu tiên trung bình]",
    rc.LOW: ":gray-badge[:material/low_priority: Ưu tiên thấp]",
}
GAP_BADGE = ":orange-badge[:material/warning: Cần kiểm chứng]"


def _config(ctx: PageContext) -> rc.RuleConfig:
    """Thresholds of the rules, editable in a collapsed panel."""
    base = rc.RuleConfig()

    def percent(column, label: str, default: float, key: str, help: str) -> float:
        return column.slider(label, 5, 100, int(round(default * 100)), step=5, format="%d%%",
                             key=key, help=help) / 100

    with st.expander("Ngưỡng của luật", icon=":material/tune:"):
        c1, c2, c3, c4 = st.columns(4)
        return rc.RuleConfig(
            min_sessions=int(c1.number_input(
                "Số phiên tối thiểu", 10, 10_000, base.min_sessions, step=50, key="gy_min",
                help="Nhóm có ít phiên hơn mức này không được đưa ra gợi ý.")),
            alert_change=percent(
                c2, "Biến động giữa hai kỳ từ", ctx.settings.alert_threshold, "gy_change",
                "Chỉ số của kênh xấu đi ít nhất mức này so với kỳ trước."),
            step_gap=percent(
                c3, "Hụt ở bước phễu từ", base.step_gap, "gy_step",
                "Tỷ lệ qua một bước của phân khúc thấp hơn mức chung ít nhất mức này."),
            segment_gap=percent(
                c4, "Phân khúc lệch từ", base.segment_gap, "gy_segment",
                "Tỷ lệ chuyển đổi của phân khúc lệch khỏi trung bình ít nhất mức này."),
        )


def _open_source(ctx: PageContext, rec: rc.Recommendation, path: str, cfg: rc.RuleConfig,
                 window: str) -> None:
    """Switch to the page behind a card, set up to show the same figures."""
    state = {}
    if path == "canh-bao":
        percent = int(round(cfg.alert_change * 100))
        state = {"al_group": "Kênh", "al_window": window, "al_min": cfg.min_sessions,
                 "al_drop": percent, "al_rise": percent}
    elif path == "chat-luong-kenh":
        state = {"cq_dim": "Kênh", "cq_metric": "conversion_rate"}
    elif rec.dimension in rc.SEGMENT_DIMENSIONS:
        key = {"pheu": "fn_dim", "phan-khuc": "sg_dim", "so-sanh": "cmp_dim"}[path]
        state = {key: rc.SEGMENT_DIMENSIONS[rec.dimension]}
    st.session_state.update(state)
    st.switch_page(ctx.pages[path])


def _card(ctx: PageContext, rec: rc.Recommendation, cfg: rc.RuleConfig, window: str) -> None:
    with st.container(border=True, height="stretch"):
        badges = [PRIORITY_BADGES[rec.priority], f":gray-badge[{rec.topic}]"]
        st.markdown(" ".join(badges + ([GAP_BADGE] if rec.data_gap else [])))
        # Escaped: two dollar amounts on a line would otherwise render as LaTeX
        lines = "\n".join(f"- {line}" for line in rec.evidence).replace("$", r"\$")
        st.markdown(f"**{rec.title}**\n\n{lines}")
        st.markdown(f"**Nên làm:** {rec.action}")
        path = next((p for p in rec.pages if p in ctx.pages), None)
        if path and st.button(f"Xem ở {ctx.pages[path].title}", type="tertiary",
                              icon=":material/arrow_forward:",
                              key=f"gy_open_{rec.rule_id}_{rec.dimension}_{rec.subject}"):
            _open_source(ctx, rec, path, cfg, window)


def _cards(ctx: PageContext, recs: list[rc.Recommendation], cfg: rc.RuleConfig,
           window: str) -> None:
    """Two cards per row, read left to right."""
    for i in range(0, len(recs), 2):
        for column, rec in zip(st.columns(2, gap="small"), recs[i:i + 2]):
            with column:
                _card(ctx, rec, cfg, window)


def render(ctx: PageContext) -> None:
    """Draw the recommended actions page."""
    st.title("Gợi ý hành động")
    active_filters(ctx)
    sessions, f = ctx.sessions, ctx.filters
    df = ctx.filtered
    if df.empty:
        st.warning("Không có phiên nào khớp bộ lọc hiện tại.")
        return

    left, right = st.columns(2)
    window = left.segmented_control(
        "So sánh biến động theo", list(WINDOWS), default="7 ngày", key="gy_window",
        help="Các ngày cuối của kỳ đang lọc so với số ngày tương ứng ngay trước đó.") or "7 ngày"
    cfg = _config(ctx)

    windows = al.windows(f.end, WINDOWS[window])
    comparable = windows[0][0] >= sessions["session_date"].min()
    frames = tuple(apply_filters(sessions, f.with_dates(*w)) for w in windows) if comparable else None
    recs = rc.for_role(rc.build(df, rc.tracked_products(ctx.filtered_products, sessions),
                                (f.start, f.end), frames, windows if comparable else None, cfg),
                       ctx.role)

    topics = [t for t in rc.TOPICS if any(r.topic == t for r in recs)]
    if len(topics) > 1:
        chosen = right.pills("Chủ đề", topics, selection_mode="multi", key="gy_topics",
                             help="Không chọn chủ đề nào nghĩa là xem tất cả.")
        recs = [r for r in recs if not chosen or r.topic in chosen]

    if not comparable:
        st.info("Chưa đủ dữ liệu cho kỳ trước nên không có gợi ý về biến động. Chọn ngày kết "
                "thúc muộn hơn hoặc cửa sổ ngắn hơn.")
    if any(r.data_gap for r in recs):
        data_gap_badge((f.start, f.end), *(windows if comparable else ()),
                       extra="Gợi ý dựa trên giao dịch của các ngày này bị hạ một mức ưu tiên.")
    if any(r.topic == rc.PRODUCT for r in recs) and (f.countries or f.user_type != USER_TYPES[0]):
        st.caption("Gợi ý về sản phẩm không áp dụng bộ lọc quốc gia và loại người dùng.")

    for column, priority in zip(st.columns(3), rc.PRIORITIES):
        column.metric(f"Ưu tiên {priority.lower()}", sum(r.priority == priority for r in recs),
                      border=True)
    if not recs:
        st.success("Không có điểm nào vượt ngưỡng của các luật trong kỳ này.",
                   icon=":material/check_circle:")
        return

    main = [r for r in recs if r.priority != rc.LOW]
    minor = [r for r in recs if r.priority == rc.LOW]
    _cards(ctx, main, cfg, window)
    if minor:
        with st.expander(f"Ưu tiên thấp ({len(minor)})", expanded=not main):
            _cards(ctx, minor, cfg, window)
    st.caption("Gợi ý sinh từ các luật cố định trên số liệu đang lọc: chúng chỉ ra nơi cần kiểm "
               "tra, không kết luận nguyên nhân. Dữ liệu không có chi phí quảng cáo.")
