"""Unit tests for the recommended actions (feature 11).

Pure pandas, no Streamlit or GCP. Run from the repository root:
    pytest tests/test_dashboard_recommendations.py
"""

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("yaml")

from src.dashboard import kpi  # noqa: E402
from src.dashboard.analysis import alerts as al  # noqa: E402
from src.dashboard.analysis import channel_quality as cq  # noqa: E402
from src.dashboard.analysis import funnel  # noqa: E402
from src.dashboard.analysis import recommendations as rc  # noqa: E402
from src.dashboard.config import Settings  # noqa: E402
from src.dashboard.data import (PRODUCT_COLUMNS, SESSION_COLUMNS, coerce,  # noqa: E402
                                derive_session_columns, load_products, load_sessions)
from src.dashboard.roles import ROLE_PAGES  # noqa: E402

CFG = rc.RuleConfig()
STRINGS = ("channel_group", "source", "medium", "campaign", "attribution_basis",
           "device_category", "operating_system", "continent", "country", "landing_page_type")
# Two weeks clear of both data gaps, and the last two weeks of the data
CLEAN = al.windows(pd.Timestamp("2020-12-20"), 7)
GAP = al.windows(pd.Timestamp("2021-01-31"), 7)


def _sessions(*groups):
    """Session frame from (count, overrides) pairs; unspecified measures are 0."""
    rows = []
    for count, overrides in groups:
        for _ in range(count):
            row = {c: 0 for c in SESSION_COLUMNS}
            row.update({c: "Unknown" for c in STRINGS})
            row.update(session_id=f"s{len(rows)}", user_key=len(rows), session_date="2020-12-10",
                       is_weekend=False, is_holiday_season=False, is_add_to_cart_tracked=True,
                       is_new_user=False, revenue_usd=0.0, user_session_number=1)
            row.update(overrides)
            rows.append(row)
    return derive_session_columns(coerce(pd.DataFrame(rows), SESSION_COLUMNS))


def _buy(**overrides):
    return {"has_purchase": 1, "order_count": 1, "revenue_usd": 50.0, **overrides}


def _channel(name, sessions, purchases):
    return [(sessions - purchases, {"channel_group": name}),
            (purchases, _buy(channel_group=name))]


def _products(*rows):
    frame = []
    for category, views, carts in rows:
        row = {c: 0 for c in PRODUCT_COLUMNS}
        row.update(date="2020-12-10", item_id=category, item_name=category, item_brand="b",
                   item_category=category, channel_group="Direct", device_category="desktop",
                   source_medium="a / b", campaign="c", item_revenue_usd=0.0,
                   item_view_events=views, item_add_to_cart_events=carts)
        frame.append(row)
    return coerce(pd.DataFrame(frame), PRODUCT_COLUMNS)


def _by_subject(recs):
    return {r.subject: r for r in recs}


# ---------- R1 alerts ----------

def test_alerts_of_one_channel_share_one_card():
    before = _sessions(*_channel("Email", 400, 40), *_channel("Direct", 400, 40))
    after = _sessions(*_channel("Email", 200, 5), *_channel("Direct", 400, 40))
    recs = rc.from_alerts(before, after, CFG)
    assert [r.subject for r in recs] == ["Email"]
    assert recs[0].priority == rc.HIGH
    assert not recs[0].data_gap
    # Sessions, conversion and revenue all fell: three figures behind one card
    assert len(recs[0].evidence) == 3
    assert any("400 → 200" in line for line in recs[0].evidence)


def test_alerts_quiet_when_nothing_moves():
    frame = _sessions(*_channel("Email", 400, 40))
    assert rc.from_alerts(frame, frame, CFG) == []


def test_warning_is_medium_and_serious_is_high():
    before = _sessions(*_channel("Email", 1000, 100))
    assert rc.from_alerts(before, _sessions(*_channel("Email", 1000, 75)), CFG)[0].priority == rc.MEDIUM
    assert rc.from_alerts(before, _sessions(*_channel("Email", 1000, 50)), CFG)[0].priority == rc.HIGH


def test_gap_lowers_purchase_alerts_and_leads_with_the_reliable_one():
    before = _sessions(*_channel("Email", 400, 40))
    purchases_only = rc.from_alerts(before, _sessions(*_channel("Email", 400, 0)), CFG, gap=True)
    assert purchases_only[0].priority == rc.MEDIUM
    assert purchases_only[0].data_gap

    with_traffic = rc.from_alerts(before, _sessions(*_channel("Email", 200, 0)), CFG, gap=True)
    assert with_traffic[0].priority == rc.HIGH
    assert "số phiên giảm" in with_traffic[0].title
    assert "cần kiểm chứng" not in with_traffic[0].evidence[0]
    assert all("cần kiểm chứng" in line for line in with_traffic[0].evidence[1:])


def test_unknown_channel_alert_is_lowered_and_asks_for_tagging():
    before = _sessions(*_channel("Unknown", 400, 40))
    recs = rc.from_alerts(before, _sessions(*_channel("Unknown", 200, 20)), CFG)
    assert (recs[0].priority, recs[0].action) == (rc.MEDIUM, rc.TAGGING_ACTION)


def test_every_alert_rule_and_funnel_step_has_an_action():
    assert set(rc.ALERT_ACTIONS) == {r.name for r in al.RULES} | {al.SPIKE_RULE}
    assert set(rc.STEP_ACTIONS) == {s.label for s in funnel.STEPS if s.rate_kpi}


# ---------- R2 channel quality ----------

def test_quadrants_set_priority_and_reuse_the_page_advice():
    recs = _by_subject(rc.from_channel_quality(_sessions(
        *_channel("Direct", 2000, 10), *_channel("Referral", 1500, 120),
        *_channel("Email", 200, 20), *_channel("Display", 150, 1),
        *_channel("Affiliate", 50, 25)), CFG))
    assert recs["Direct"].priority == rc.HIGH
    assert recs["Direct"].action.startswith(cq.ADVICE[cq.LEAKY])
    assert recs["Email"].priority == rc.MEDIUM
    assert recs["Email"].action == rc.EXPAND_ACTION
    assert recs["Referral"].priority == rc.LOW
    assert recs["Display"].priority == rc.LOW
    assert "Affiliate" not in recs  # under min_sessions


def test_channel_close_to_the_average_stays_low_priority():
    recs = _by_subject(rc.from_channel_quality(_sessions(
        *_channel("Direct", 2000, 98), *_channel("Referral", 1500, 77)), CFG))
    assert recs["Direct"].priority == rc.LOW


def test_small_channel_needs_enough_purchases_to_be_worth_expanding():
    frame = _sessions(*_channel("Direct", 2000, 20), *_channel("Referral", 1000, 10),
                      *_channel("Email", 120, 3))
    assert "Email" not in _by_subject(rc.from_channel_quality(frame, CFG))


def test_unknown_channel_gets_tagging_advice():
    recs = _by_subject(rc.from_channel_quality(_sessions(
        *_channel("Unknown", 2000, 5), *_channel("Referral", 1500, 120)), CFG))
    assert recs["Unknown"].action == rc.TAGGING_ACTION
    assert recs["Unknown"].priority == rc.MEDIUM


def test_single_channel_is_not_compared_with_itself():
    assert rc.from_channel_quality(_sessions(*_channel("Direct", 500, 5)), CFG) == []


# ---------- R3 funnel ----------

def test_weakest_step_matches_the_funnel_page():
    df = _sessions((600, {"has_view_item": 1}), (400, {"has_view_item": 1, "has_add_to_cart": 1}))
    recs = rc.from_funnel(df, CFG)
    # 400 carts and no checkout: the lowest rate is the step into checkout
    assert recs[0].subject == funnel.weakest_step(funnel.funnel_table(df))["label"]
    assert recs[0].subject == "Bắt đầu thanh toán"
    assert recs[0].priority == rc.MEDIUM


def test_funnel_step_with_too_few_sessions_is_ignored():
    df = _sessions((500, {"has_view_item": 1}), (50, {"has_view_item": 1, "has_add_to_cart": 1}))
    assert [r.subject for r in rc.from_funnel(df, CFG)] == ["Thêm vào giỏ"]


def test_device_below_the_overall_step_rate():
    view, cart = {"has_view_item": 1}, {"has_view_item": 1, "has_add_to_cart": 1}
    df = _sessions((200, {**view, "device_category": "desktop"}),
                   (200, {**cart, "device_category": "desktop"}),
                   (360, {**view, "device_category": "mobile"}),
                   (40, {**cart, "device_category": "mobile"}))
    recs = [r for r in rc.from_funnel(df, CFG) if r.rule_id == "funnel_segment"]
    assert [(r.subject, r.priority, r.dimension) for r in recs] == [
        ("mobile", rc.HIGH, "device_category")]
    assert "Thêm vào giỏ" in recs[0].title


def test_funnel_without_tracked_days():
    assert rc.from_funnel(_sessions((200, {"has_view_item": 1, "is_add_to_cart_tracked": False})),
                          CFG) == []


# ---------- R4 segments ----------

def test_weak_large_and_strong_small_segments():
    recs = _by_subject(rc.from_segments(_sessions(
        (1000, {"device_category": "mobile"}),
        (960, {"device_category": "desktop"}), (40, _buy(device_category="desktop")),
        (180, {"device_category": "tablet"}), (20, _buy(device_category="tablet"))), CFG))
    assert recs["mobile"].priority == rc.HIGH
    assert recs["tablet"].action == rc.EXPAND_ACTION
    assert "desktop" not in recs


def test_segments_without_any_purchase_give_nothing():
    assert rc.from_segments(_sessions((300, {"device_category": "mobile"}),
                                      (300, {"device_category": "desktop"})), CFG) == []


# ---------- R5 products ----------

def test_product_group_with_low_add_to_cart():
    recs = rc.from_products(_products(("Bags", 5000, 200), ("Hats", 50000, 15000),
                                      ("Tiny", 100, 0)), CFG)
    assert [(r.subject, r.priority) for r in recs] == [("Bags", rc.MEDIUM)]


def test_products_empty_or_without_carts():
    assert rc.from_products(_products(("Bags", 5000, 0), ("Hats", 5000, 0)), CFG) == []
    assert rc.from_products(_products(("Bags", 5000, 10)).head(0), CFG) == []


def test_tracked_products_drops_untracked_days():
    sessions = _sessions((1, {}), (1, {"session_date": "2020-12-11", "is_add_to_cart_tracked": False}))
    products = _products(("Bags", 10, 1), ("Hats", 10, 1))
    products.loc[1, "date"] = pd.Timestamp("2020-12-11")
    assert list(rc.tracked_products(products, sessions)["item_category"]) == ["Bags"]


# ---------- R6 data gaps ----------

def test_gap_share_counts_gap_days():
    day = pd.Timestamp
    assert rc.gap_share(day("2021-01-22"), day("2021-01-31")) == pytest.approx(0.6)
    assert rc.gap_share(day("2020-11-01"), day("2021-01-31")) == pytest.approx(16 / 92)
    assert rc.gap_share(*CLEAN[1]) == 0
    assert rc.touches_gap(*GAP[1]) and not rc.touches_gap(*CLEAN[1])


def test_build_marks_group_rules_only_when_gap_days_weigh_enough():
    df = _sessions(*_channel("Direct", 2000, 10), *_channel("Referral", 1500, 120))
    none = _products(("Bags", 1, 1)).head(0)

    def direct(start, end):
        return _by_subject(rc.build(df, none, (pd.Timestamp(start), pd.Timestamp(end))))["Direct"]

    whole, last_days = direct("2020-11-01", "2021-01-31"), direct("2021-01-20", "2021-01-31")
    assert (whole.priority, whole.data_gap) == (rc.HIGH, False)
    assert (last_days.priority, last_days.data_gap) == (rc.MEDIUM, True)


# ---------- assembly ----------

@pytest.fixture(scope="module")
def mock_recs():
    settings = Settings("mock", "", 0.2)
    sessions, products = load_sessions(settings), load_products(settings)
    frames = tuple(sessions[sessions["session_date"].between(*w)] for w in GAP)
    period = (sessions["session_date"].min(), sessions["session_date"].max())
    return rc.build(sessions, rc.tracked_products(products, sessions), period, frames, GAP)


def test_build_orders_by_priority_then_reliability(mock_recs):
    order = [(rc.PRIORITIES.index(r.priority), r.data_gap) for r in mock_recs]
    assert mock_recs and order == sorted(order)


def test_build_survives_empty_frames():
    empty = _sessions((1, {})).head(0)
    none = _products(("Bags", 1, 1)).head(0)
    assert rc.build(empty, none, CLEAN[1], (empty, empty), CLEAN) == []


def test_cards_are_complete_and_readable(mock_recs):
    for rec in mock_recs:
        assert rec.topic in rc.TOPICS and rec.action and rec.evidence
        text = " ".join((rec.title, rec.action, *rec.evidence))
        assert "nan" not in text and "—" not in text and "has_" not in text


def test_for_role_filters_and_every_card_can_be_checked(mock_recs):
    assert rc.for_role(mock_recs, "all") == mock_recs
    assert all(r.rule_id not in ("product", "funnel") for r in rc.for_role(mock_recs, "cmo"))
    assert all(r.topic != rc.CHANNEL for r in rc.for_role(mock_recs, "specialist"))
    for rec in mock_recs:
        # At least one of the roles a card is for can open a page showing its figures
        assert any(set(rec.pages) & ROLE_PAGES[role] for role in rec.roles)


def test_figures_match_the_kpi_module():
    df = _sessions(*_channel("Direct", 2000, 10), *_channel("Referral", 1500, 120))
    rec = _by_subject(rc.from_channel_quality(df, CFG))["Direct"]
    rate = kpi.summarize(df[df["channel_group"] == "Direct"])["conversion_rate"]
    assert rc.fmt_value(rate, "%") in rec.evidence[1]


# ---------- page ----------

def _page(role, start, end):
    """Script run by AppTest: the page alone, on mock data, without navigation."""
    import pandas as pd

    from src.dashboard.config import Settings
    from src.dashboard.context import PageContext
    from src.dashboard.data import load_products, load_sessions
    from src.dashboard.filters import Filters
    from src.dashboard.views import recommendations

    settings = Settings("mock", "", 0.2)
    recommendations.render(PageContext(
        settings, load_sessions(settings), load_products(settings),
        Filters(pd.Timestamp(start), pd.Timestamp(end)), role=role))


def _run_page(role="all", start="2020-11-01", end="2021-01-31"):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_page, args=(role, start, end), default_timeout=60).run()
    assert len(app.exception) == 0
    return app


@pytest.mark.parametrize("role", ["all", "cmo", "manager", "specialist"])
def test_page_counts_match_the_rules(role, mock_recs):
    counts = [int(m.value) for m in _run_page(role).metric]
    expected = rc.for_role(mock_recs, role)
    assert counts == [sum(r.priority == p for r in expected) for p in rc.PRIORITIES]


def test_page_topic_filter_and_dollar_escaping():
    app = _run_page()
    texts = [m.value for m in app.markdown]
    assert any("\\$" in t for t in texts)
    assert not any("$" in t.replace("\\$", "") for t in texts)
    before = sum(int(m.value) for m in app.metric)
    app.pills(key="gy_topics").set_value([rc.FUNNEL]).run()
    assert len(app.exception) == 0
    assert 0 < sum(int(m.value) for m in app.metric) < before


def test_page_explains_a_missing_previous_window():
    app = _run_page(start="2020-11-01", end="2020-11-05")
    assert any("kỳ trước" in info.value for info in app.info)
