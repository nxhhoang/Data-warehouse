"""Feature 11 — recommended actions from business rules (pure pandas).

Each rule reads the output of an existing analysis module (alerts, channel
quality, funnel, segments, product stages) and turns a finding into "what to
check or do next", with the figures behind it. KPIs are never recomputed here,
so every figure matches the page a recommendation links to.

The rules say where to look; they do not diagnose causes. There is no cost
data, so nothing here is about return on spend.
"""

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from src.dashboard import kpi
from src.dashboard.analysis import alerts as al
from src.dashboard.analysis import channel_quality as cq
from src.dashboard.analysis import funnel, segments
from src.dashboard.formatting import fmt_delta, fmt_value

HIGH, MEDIUM, LOW = "Cao", "Trung bình", "Thấp"
PRIORITIES = (HIGH, MEDIUM, LOW)

CHANNEL, FUNNEL, SEGMENT, PRODUCT = "Kênh", "Phễu", "Phân khúc", "Sản phẩm"
TOPICS = (CHANNEL, FUNNEL, SEGMENT, PRODUCT)

# Sessions the warehouse could not attribute to a channel or a device
UNKNOWN = "Unknown"

ALERT_ACTIONS = {
    "Tỷ lệ chuyển đổi giảm":
        "Kiểm tra trang đích và các thay đổi gần đây của chiến dịch trên kênh này.",
    "Doanh thu giảm":
        "Tách nguyên nhân: do ít phiên hơn, ít người mua hơn hay giá trị đơn thấp hơn.",
    "Số phiên giảm":
        "Kiểm tra các nguồn dẫn khách của kênh này: chiến dịch đang chạy, thứ hạng tìm kiếm, "
        "liên kết.",
    "Tỷ lệ rời bỏ giỏ hàng tăng":
        "Rà soát bước thanh toán: phí vận chuyển, phương thức thanh toán, lỗi trên trang.",
    al.SPIKE_RULE:
        "Kiểm tra nguồn truy cập mới và mức phù hợp của đối tượng trước khi mở rộng thêm.",
}

# Keyed by the step the sessions fail to reach (funnel.Step.label)
STEP_ACTIONS = {
    "Thêm vào giỏ":
        "Cải thiện trang sản phẩm: ảnh, giá, mô tả và vị trí nút thêm vào giỏ.",
    "Bắt đầu thanh toán":
        "Đơn giản hóa giỏ hàng và nhắc lại sản phẩm còn trong giỏ.",
    "Thông tin giao hàng":
        "Hiện phí và thời gian giao hàng sớm hơn, rút gọn biểu mẫu địa chỉ.",
    "Thông tin thanh toán":
        "Hiện tổng tiền sớm hơn và thêm phương thức thanh toán quen thuộc.",
    "Mua hàng":
        "Kiểm tra lỗi thanh toán và bổ sung thông tin bảo đảm ở bước xác nhận.",
}

SEGMENT_DIMENSIONS = {"device_category": "Thiết bị", "user_type": "Người dùng mới/cũ"}
SEGMENT_ACTIONS = {
    "Người dùng mới":
        "Giúp khách lần đầu ra quyết định: ưu đãi đơn đầu tiên, chính sách đổi trả, đánh giá.",
    "Người dùng cũ":
        "Tìm hiểu vì sao khách quay lại mà chưa mua: giá, tồn kho, sản phẩm đã xem trước đó.",
}
DEVICE_ACTION = "Đi thử toàn bộ luồng mua hàng trên thiết bị này: tốc độ tải, bố cục, biểu mẫu."
EXPAND_ACTION = "Thử mở rộng tiếp cận nhóm này và theo dõi xem chuyển đổi có giữ được không."
TAGGING_ACTION = "Kiểm tra gắn thẻ nguồn (UTM) để biết các phiên này đến từ kênh nào."
PRODUCT_ACTION = "Rà soát trang của nhóm này: ảnh, giá, mô tả, tình trạng còn hàng."


@dataclass(frozen=True)
class RuleConfig:
    """Thresholds of the rules; shares and gaps are fractions (0.2 = 20%)."""

    min_sessions: int = 100       # smaller groups give no recommendation
    alert_change: float = 0.2     # period-over-period drop / rise worth a card
    alert_spike: float = 0.5      # traffic rise with no conversion gain
    big_share: float = 0.2        # a weak group this large is high priority
    quality_gap: float = 0.2      # channels closer to the average than this stay low priority
    min_purchases: int = 10       # "converts well" needs this many purchasing sessions
    step_gap: float = 0.2         # step rate this far below the overall rate
    segment_gap: float = 0.3      # conversion this far from the average
    weak_share: float = 0.1       # weak segments below this share are ignored
    strong_share: float = 0.15    # strong segments above this share are not "untapped"
    product_gap: float = 0.3      # add-to-cart per view this far below the overall
    min_views: int = 1000         # product groups with fewer views are ignored
    product_share: float = 0.05   # weak product group this large is medium priority
    max_products: int = 3
    gap_share: float = 0.25       # share of data-gap days that makes a period unreliable


@dataclass(frozen=True)
class Recommendation:
    """One card of the page.

    Attributes
    ----------
    rule_id : str
        'alert', 'quadrant', 'funnel', 'funnel_segment', 'segment' or 'product'.
    topic : str
        One of :data:`TOPICS`.
    subject : str
        The group concerned (channel, step, segment, product group).
    priority : str
        One of :data:`PRIORITIES`.
    title, action : str
        The finding, and what to do about it.
    evidence : tuple of str
        Formatted figures that triggered the rule.
    pages : tuple of str
        URL paths of the pages showing the figures, best first; a role may
        not see all of them.
    roles : frozenset of str
        Management roles the recommendation is meant for.
    score : float
        Size of the gap, used to order cards of equal priority.
    data_gap : bool
        True when missing transactions may explain the finding.
    dimension : str
        Session column ``subject`` belongs to, empty when there is none.
    """

    rule_id: str
    topic: str
    subject: str
    priority: str
    title: str
    action: str
    evidence: tuple[str, ...]
    pages: tuple[str, ...]
    roles: frozenset
    score: float = 0.0
    data_gap: bool = False
    dimension: str = ""


BUSINESS = frozenset({"cmo", "manager"})
OPERATIONS = frozenset({"manager", "specialist"})
CONTENT = frozenset({"specialist"})


# ---------- data gaps ----------

def touches_gap(start: pd.Timestamp, end: pd.Timestamp) -> bool:
    """True when [start, end] overlaps a period without valid transactions."""
    return kpi.data_gap_note(start, end) is not None


def gap_share(start: pd.Timestamp, end: pd.Timestamp) -> float:
    """Share of the days of [start, end] that fall in a data gap."""
    days = (end - start).days + 1
    lost = sum(max(0, (min(end, last) - max(start, first)).days + 1)
               for first, last, _ in kpi.DATA_GAPS)
    return lost / days if days > 0 else 0.0


def _lower(priority: str) -> str:
    return PRIORITIES[min(PRIORITIES.index(priority) + 1, len(PRIORITIES) - 1)]


def _flag_gap(rec: Recommendation) -> Recommendation:
    return replace(rec, priority=_lower(rec.priority), data_gap=True)


def _pct(value: float) -> str:
    return fmt_value(value, "%")


def _share(value: float) -> str:
    return fmt_value(value, "%") + " số phiên"


# ---------- rules ----------

def from_alerts(previous: pd.DataFrame, current: pd.DataFrame, cfg: RuleConfig,
                gap: bool = False) -> list[Recommendation]:
    """R1: one card per channel whose KPIs crossed the alert thresholds.

    Several alerts of a channel share one card: they usually have one cause.
    With ``gap`` the alerts that depend on purchases lose one priority level,
    and the card leads with an alert that does not, when there is one.
    """
    thresholds = al.Thresholds(cfg.alert_change, cfg.alert_change, cfg.alert_spike)
    table = al.evaluate(previous, current, "channel_group", thresholds, cfg.min_sessions,
                        funnel.tracked_days_only(previous), funnel.tracked_days_only(current))
    out = []
    for channel, rows in table.groupby("group", sort=False):
        items = []
        for row in rows.itertuples():
            priority = HIGH if row.severity == al.SERIOUS else MEDIUM
            # Every rule but the plain session drop compares purchases
            doubtful = gap and row.rule != "Số phiên giảm"
            items.append((_lower(priority) if doubtful else priority, doubtful, row))
        items.sort(key=lambda i: (PRIORITIES.index(i[0]), i[1], -abs(i[2].change)))
        priority, _, lead = items[0]
        if channel == UNKNOWN:  # a tagging question, not a channel losing customers
            priority = _lower(priority)
        evidence = tuple(
            f"{kpi.label(r.kpi_id)}: {fmt_value(r.previous, kpi.unit(r.kpi_id))} → "
            f"{fmt_value(r.current, kpi.unit(r.kpi_id))} ({fmt_delta(r.change)})"
            + (" · cần kiểm chứng" if doubtful else "")
            for _, doubtful, r in items)
        more = f" và {len(items) - 1} cảnh báo khác" if len(items) > 1 else ""
        out.append(Recommendation(
            "alert", CHANNEL, channel, priority, f"{channel}: {_lead_in(lead.rule)}{more}",
            TAGGING_ACTION if channel == UNKNOWN else ALERT_ACTIONS[lead.rule],
            evidence, ("canh-bao",), BUSINESS,
            score=abs(lead.change), data_gap=any(d for _, d, _ in items),
            dimension="channel_group"))
    return out


def _lead_in(text: str) -> str:
    return text[:1].lower() + text[1:]


def from_channel_quality(df: pd.DataFrame, cfg: RuleConfig) -> list[Recommendation]:
    """R2: the quadrant of each channel, with the advice of the quality page."""
    table, _, average = cq.classify(df, "channel_group", "conversion_rate", cfg.min_sessions)
    if table.empty or pd.isna(average):
        return []
    table = table[table["quadrant"] != cq.SMALL]
    if len(table) < 2:  # a single channel is its own average
        return []
    out = []
    for row in table.itertuples():
        unknown = row.channel_group == UNKNOWN
        if unknown and row.quadrant in (cq.CORE, cq.NICHE):
            continue
        if row.quadrant == cq.NICHE and not _enough_purchases(row.conversion_rate, row.sessions, cfg):
            continue
        distance = _gap(row.conversion_rate, average)
        if row.quadrant not in (cq.LEAKY, cq.NICHE) or distance < cfg.quality_gap:
            priority = LOW
        elif row.quadrant == cq.LEAKY and row.session_share >= cfg.big_share and not unknown:
            priority = HIGH
        else:
            priority = MEDIUM
        action = {cq.NICHE: EXPAND_ACTION}.get(row.quadrant, cq.ADVICE[row.quadrant] + ".")
        out.append(Recommendation(
            "quadrant", CHANNEL, row.channel_group, priority,
            f"{row.channel_group}: {_lead_in(row.quadrant)}",
            TAGGING_ACTION if unknown else action,
            (f"Quy mô: {fmt_value(row.sessions, 'phiên')} phiên, {_share(row.session_share)}",
             f"{kpi.label('conversion_rate')}: {_pct(row.conversion_rate)}, "
             f"trung bình {_pct(average)}"),
            ("chat-luong-kenh",), BUSINESS,
            score=distance, dimension="channel_group"))
    return out


def _enough_purchases(conversion_rate: float, sessions: int, cfg: RuleConfig) -> bool:
    return round(conversion_rate * sessions) >= cfg.min_purchases


def _gap(value: float, reference: float) -> float:
    """Distance to the reference, capped so a tiny strong group cannot dominate."""
    change = kpi.relative_change(value, reference)
    return 0.0 if pd.isna(change) else min(abs(change), 1.0)


def from_funnel(df: pd.DataFrame, cfg: RuleConfig) -> list[Recommendation]:
    """R3: the weakest step overall, and each segment's step furthest below the overall rate.

    ``df`` is restricted to days with add_to_cart tracking, the default of the
    funnel page. A step counts only when enough sessions reached the one before.
    """
    df = funnel.tracked_days_only(df)
    if df.empty:
        return []
    table = funnel.funnel_table(df)
    table.loc[table["sessions"].shift() < cfg.min_sessions, "step_rate"] = np.nan
    out = []
    weakest = funnel.weakest_step(table)
    if weakest is not None and weakest["drop_rate"] > 0:
        before = table.loc[weakest.name - 1]
        out.append(Recommendation(
            # Some step is always the lowest, so this alone is never high priority
            "funnel", FUNNEL, weakest["label"], MEDIUM,
            f"Phễu mất nhiều phiên nhất ở bước {before['label']} → {weakest['label']}",
            STEP_ACTIONS[weakest["label"]],
            (f"{fmt_value(before['sessions'], 'phiên')} phiên có bước {before['label']}, "
             f"{fmt_value(weakest['sessions'], 'phiên')} phiên có bước {weakest['label']}",
             f"Tỷ lệ rời bỏ: {_pct(weakest['drop_rate'])}"),
            ("pheu",), OPERATIONS, score=float(weakest["drop_rate"])))

    overall = table.set_index("label")["step_rate"]
    for by in SEGMENT_DIMENSIONS:
        rates = funnel.step_rates_by(df, by, cfg.min_sessions)
        total_views = df["has_view_item"].sum()
        for segment, row in rates.iterrows():
            if segment == UNKNOWN:
                continue
            part = df[df[by] == segment]
            gaps = {}
            for before, step in zip(funnel.STEPS, funnel.STEPS[1:]):
                if part[before.flag].sum() >= cfg.min_sessions:
                    gaps[step.label] = kpi.relative_change(row[step.label], overall[step.label])
            gaps = {label: g for label, g in gaps.items() if g <= -cfg.step_gap}
            if not gaps:
                continue
            step = min(gaps, key=gaps.get)
            share = row["view_sessions"] / total_views
            out.append(Recommendation(
                "funnel_segment", FUNNEL, segment, HIGH if share >= cfg.big_share else MEDIUM,
                f"{segment}: hụt ở bước {step} so với mức chung", STEP_ACTIONS[step],
                (f"Tỷ lệ qua bước {step}: {_pct(row[step])}, mức chung {_pct(overall[step])} "
                 f"({fmt_delta(gaps[step])})",
                 f"Nhóm này chiếm {_pct(share)} số phiên xem sản phẩm"),
                ("pheu",), OPERATIONS, score=abs(gaps[step]), dimension=by))
    return out


def from_segments(df: pd.DataFrame, cfg: RuleConfig) -> list[Recommendation]:
    """R4: large segments that convert poorly and small ones that convert well.

    Engagement level is left out on purpose: people who buy stay longer, so it
    is a result of the visit, not something to act on.
    """
    out = []
    for by in SEGMENT_DIMENSIONS:
        table = segments.segment_profile(df, by)
        if table.empty:
            continue
        average = kpi.summarize(df)["conversion_rate"]
        for row in table.to_dict("records"):
            name, share, index = row[by], row["session_share"], row["cr_index"]
            if name == UNKNOWN or row["sessions"] < cfg.min_sessions or pd.isna(index):
                continue
            if share >= cfg.weak_share and index <= 1 - cfg.segment_gap:
                title = f"{name}: nhiều phiên nhưng chuyển đổi thấp"
                action = SEGMENT_ACTIONS.get(name, DEVICE_ACTION)
                priority = HIGH if share >= cfg.big_share else MEDIUM
            elif (share <= cfg.strong_share and index >= 1 + cfg.segment_gap
                  and _enough_purchases(row["conversion_rate"], row["sessions"], cfg)):
                title = f"{name}: ít phiên nhưng chuyển đổi tốt"
                action, priority = EXPAND_ACTION, MEDIUM
            else:
                continue
            out.append(Recommendation(
                "segment", SEGMENT, name, priority, title, action,
                (f"Quy mô: {fmt_value(row['sessions'], 'phiên')} phiên, {_share(share)}",
                 f"{kpi.label('conversion_rate')}: {_pct(row['conversion_rate'])}, "
                 f"trung bình {_pct(average)}"),
                ("phan-khuc", "so-sanh"), OPERATIONS, score=min(abs(index - 1), 1.0),
                dimension=by))
    return out


def tracked_products(products: pd.DataFrame, sessions: pd.DataFrame) -> pd.DataFrame:
    """Product rows on days with add_to_cart tracking (the flag lives on sessions)."""
    days = funnel.tracked_days_only(sessions)["session_date"].unique()
    return products[products["date"].isin(days)]


def from_products(products: pd.DataFrame, cfg: RuleConfig) -> list[Recommendation]:
    """R5: product groups viewed a lot but rarely added to the cart.

    ``products`` must come from :func:`tracked_products`. Purchases are not
    used: viewed and purchased items are almost disjoint catalogues.
    """
    if products.empty:
        return []
    table = funnel.product_stage_table(products)
    table = table[(table["item_view_events"] >= cfg.min_views) & (table.index != UNKNOWN)]
    views, carts = table["item_view_events"], table["item_add_to_cart_events"]
    if len(table) < 2 or not carts.sum():
        return []
    overall = carts.sum() / views.sum()
    table = table.assign(rate=carts / views, share=views / views.sum())
    weak = table[table["rate"] <= (1 - cfg.product_gap) * overall]
    weak = weak.sort_values("item_view_events", ascending=False).head(cfg.max_products)
    return [Recommendation(
        "product", PRODUCT, name, MEDIUM if row["share"] >= cfg.product_share else LOW,
        f"{name}: được xem nhiều nhưng ít vào giỏ", PRODUCT_ACTION,
        (f"{fmt_value(row['item_view_events'], 'lượt')} lượt xem, "
         f"{fmt_value(row['item_add_to_cart_events'], 'lượt')} lượt thêm giỏ "
         "(các ngày có ghi nhận thêm giỏ)",
         f"Lượt thêm giỏ trên lượt xem: {_pct(row['rate'])}, mức chung {_pct(overall)}"),
        ("pheu",), CONTENT, score=1 - row["rate"] / overall)
        for name, row in weak.iterrows()]


# ---------- assembly ----------

def build(current: pd.DataFrame, products: pd.DataFrame, period: al.Window,
          alert_frames: tuple[pd.DataFrame, pd.DataFrame] | None = None,
          alert_windows: tuple[al.Window, al.Window] | None = None,
          cfg: RuleConfig = RuleConfig()) -> list[Recommendation]:
    """Every recommendation, most urgent first.

    Parameters
    ----------
    current : pandas.DataFrame
        Sessions of the filtered period (rules R2 to R4).
    products : pandas.DataFrame
        Filtered product rows, from :func:`tracked_products` (rule R5).
    period : tuple of pandas.Timestamp
        First and last day of the filtered period.
    alert_frames, alert_windows : tuple, optional
        (previous, current) session frames and their date windows (rule R1);
        leave out when there is no earlier window to compare with.
    cfg : RuleConfig, optional
        Thresholds.

    Notes
    -----
    Comparing two windows breaks as soon as one touches a data gap. Comparing
    groups inside one period does not, since a gap hits every group alike;
    those rules are only marked when gap days exceed ``cfg.gap_share``.
    """
    out = []
    if alert_frames and alert_windows:
        gap = any(touches_gap(*window) for window in alert_windows)
        out += from_alerts(*alert_frames, cfg, gap)
    if not current.empty:
        grouped = from_channel_quality(current, cfg) + from_segments(current, cfg)
        if gap_share(*period) > cfg.gap_share:
            grouped = [_flag_gap(rec) for rec in grouped]
        out += grouped + from_funnel(current, cfg)
    out += from_products(products, cfg)
    return sorted(out, key=lambda r: (PRIORITIES.index(r.priority), r.data_gap, -r.score))


def for_role(recs: list[Recommendation], role: str) -> list[Recommendation]:
    """Recommendations meant for a management role; 'all' keeps every one."""
    return list(recs) if role == "all" else [r for r in recs if role in r.roles]
