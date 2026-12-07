"""Feature 10 — number traceability (pure pandas, plus SQL text for BigQuery).

For a KPI under the current filters this module gives two layers:

* business: a plain-language definition, the calculation in words, what is
  included and excluded, and the numerator and denominator behind the value
  (no SQL, event or table names: executives read this part);
* technical: the source sessions, the lineage path from kpi_dictionary.yaml,
  and a SQL query that recomputes the same components straight from the
  Core layer for an independent check.
"""

import pandas as pd

from src.dashboard import kpi
from src.dashboard.filters import USER_TYPES, Filters

# Base measures of kpi.totals: business label (shown to executives, so no event
# or column names), session-level condition of the sessions that contribute to
# it, and the SQL expression over core.fct_sessions (technical layer only).
BASE = {
    "sessions": ("Số phiên", None, "COUNT(*)"),
    "users": ("Số người dùng", None, "COUNT(DISTINCT s.user_key)"),
    "new_users": ("Số người dùng mới", "is_new_user",
                  "COUNT(DISTINCT IF(u.is_new_user, s.user_key, NULL))"),
    "engaged_sessions": ("Phiên có tương tác", "is_engaged", "SUM(s.is_engaged)"),
    "page_views": ("Lượt xem trang", "page_view_count", "SUM(s.page_view_count)"),
    "view_item_events": ("Lượt xem sản phẩm", "view_item_count", "SUM(s.view_item_count)"),
    "s_view": ("Phiên có xem sản phẩm", "has_view_item", "SUM(s.has_view_item)"),
    "s_cart": ("Phiên có thêm vào giỏ", "has_add_to_cart", "SUM(s.has_add_to_cart)"),
    "s_checkout": ("Phiên bắt đầu thanh toán", "has_begin_checkout", "SUM(s.has_begin_checkout)"),
    "s_ship": ("Phiên điền thông tin giao hàng", "has_add_shipping_info",
               "SUM(s.has_add_shipping_info)"),
    "s_pay": ("Phiên điền thông tin thanh toán", "has_add_payment_info",
              "SUM(s.has_add_payment_info)"),
    "s_buy": ("Phiên có đơn hàng", "has_purchase", "SUM(s.has_purchase)"),
    "s_cart_buy": ("Phiên thêm vào giỏ và có đơn hàng", "has_add_to_cart",
                   "COUNTIF(s.has_add_to_cart = 1 AND s.has_purchase = 1)"),
    "s_pay_buy": ("Phiên điền thông tin thanh toán và có đơn hàng", "has_add_payment_info",
                  "COUNTIF(s.has_add_payment_info = 1 AND s.has_purchase = 1)"),
    "orders": ("Số đơn hàng", "order_count", "SUM(s.order_count)"),
    "revenue_usd": ("Doanh thu (USD)", "order_count", "SUM(s.revenue_usd)"),
}
ORDER_KEYS = {"s_buy", "s_cart_buy", "s_pay_buy", "orders", "revenue_usd"}
FUNNEL_KEYS = {"s_view", "s_cart", "s_checkout", "s_ship", "s_pay"}

# One sentence per KPI, in the reader's words (the GA4 "what it is" style).
DEFINITIONS = {
    "users": "Số người khác nhau đã ghé cửa hàng trực tuyến; một người ghé nhiều lần vẫn "
             "chỉ tính một.",
    "sessions": "Số lượt truy cập: mỗi lần một người vào cửa hàng và xem liên tục được tính "
                "là một phiên.",
    "sessions_per_user": "Trung bình mỗi người dùng ghé cửa hàng bao nhiêu lần trong kỳ.",
    "page_views": "Tổng số lần các trang của cửa hàng được mở.",
    "engagement_rate": "Phần trăm lượt truy cập mà khách thật sự tương tác (ở lại đủ lâu, xem "
                       "nhiều trang hoặc thực hiện một hành động) thay vì rời đi ngay.",
    "new_user_rate": "Phần trăm người dùng ghé cửa hàng lần đầu tiên.",
    "view_item_events": "Tổng số lần khách mở trang chi tiết của một sản phẩm.",
    "add_to_cart_rate": "Trong các lượt truy cập có xem sản phẩm, phần trăm có thêm sản phẩm "
                        "vào giỏ.",
    "begin_checkout_rate": "Trong các lượt truy cập có thêm vào giỏ, phần trăm bắt đầu "
                           "thanh toán.",
    "shipping_info_rate": "Trong các lượt bắt đầu thanh toán, phần trăm điền thông tin "
                          "giao hàng.",
    "payment_info_rate": "Trong các lượt đã điền thông tin giao hàng, phần trăm điền thông "
                         "tin thanh toán.",
    "purchase_completion_rate": "Trong các lượt đã điền thông tin thanh toán, phần trăm hoàn "
                                "tất đơn hàng.",
    "cart_abandonment_rate": "Trong các lượt truy cập có thêm vào giỏ, phần trăm rời đi mà "
                             "không đặt hàng.",
    "orders": "Số đơn hàng hợp lệ khách đã đặt.",
    "conversion_rate": "Phần trăm lượt truy cập kết thúc bằng ít nhất một đơn hàng.",
    "revenue_usd": "Tổng số tiền khách đã thanh toán cho các đơn hàng hợp lệ, tính bằng USD.",
    "aov_usd": "Trung bình mỗi đơn hàng mang về bao nhiêu tiền.",
    "revenue_per_session_usd": "Trung bình mỗi lượt truy cập mang về bao nhiêu doanh thu.",
    "revenue_per_user_usd": "Trung bình mỗi người dùng mang về bao nhiêu doanh thu.",
}

# KPI id -> (numerator, denominator or None, formula shape)
COMPONENTS = {
    "users": ("users", None, "value"),
    "sessions": ("sessions", None, "value"),
    "sessions_per_user": ("sessions", "users", "ratio"),
    "page_views": ("page_views", None, "value"),
    "engagement_rate": ("engaged_sessions", "sessions", "ratio"),
    "new_user_rate": ("new_users", "users", "ratio"),
    "view_item_events": ("view_item_events", None, "value"),
    "add_to_cart_rate": ("s_cart", "s_view", "ratio"),
    "begin_checkout_rate": ("s_checkout", "s_cart", "ratio"),
    "shipping_info_rate": ("s_ship", "s_checkout", "ratio"),
    "payment_info_rate": ("s_pay", "s_ship", "ratio"),
    "purchase_completion_rate": ("s_pay_buy", "s_pay", "ratio"),
    "cart_abandonment_rate": ("s_cart_buy", "s_cart", "one_minus_ratio"),
    "orders": ("orders", None, "value"),
    "conversion_rate": ("s_buy", "sessions", "ratio"),
    "revenue_usd": ("revenue_usd", None, "value"),
    "aov_usd": ("revenue_usd", "orders", "ratio"),
    "revenue_per_session_usd": ("revenue_usd", "sessions", "ratio"),
    "revenue_per_user_usd": ("revenue_usd", "users", "ratio"),
}

RECORD_COLUMNS = ("session_id", "session_date", "channel_group", "source_medium", "campaign",
                  "device_category", "country", "user_type")


def traceable_kpis() -> list[str]:
    """KPI ids that can be traced, in dictionary order."""
    return [k for k in kpi.kpi_dictionary() if k in COMPONENTS]


def components(df: pd.DataFrame, kpi_id: str) -> dict:
    """Numerator, denominator and recomputed value of ``kpi_id`` for ``df``.

    Returns
    -------
    dict
        ``numerator`` and ``denominator`` as (label, value) (denominator None
        for plain counts), ``shape`` and ``value`` (equal to kpi.summarize).
    """
    num_key, den_key, shape = COMPONENTS[kpi_id]
    t = kpi.totals(df)
    num = t[num_key]
    den = t[den_key] if den_key else None
    if shape == "value":
        value = num
    else:
        ratio = num / den if den else float("nan")
        value = 1 - ratio if shape == "one_minus_ratio" else ratio
    return {
        "numerator": (BASE[num_key][0], num),
        "denominator": (BASE[den_key][0], den) if den_key else None,
        "shape": shape,
        "value": value,
    }


def source_records(df: pd.DataFrame, kpi_id: str) -> pd.DataFrame:
    """Sessions behind the KPI: the denominator's population (or the numerator's
    for plain counts), largest revenue first.

    For a rate this is every session the rate is measured over, with the
    numerator flag as a column, so the numerator is the count of 1s.
    """
    num_key, den_key, _ = COMPONENTS[kpi_id]
    population = BASE[den_key or num_key][1]
    rows = df if population is None else df[df[population] > 0]
    flags = [BASE[k][1] for k in (num_key, den_key) if k and BASE[k][1]]
    cols = [*RECORD_COLUMNS, *dict.fromkeys(flags), "order_count", "revenue_usd"]
    cols = list(dict.fromkeys(c for c in cols if c in rows.columns))
    return rows.sort_values(["revenue_usd", "session_id"], ascending=[False, True])[cols]


def calculation_words(kpi_id: str) -> str:
    """The calculation as a sentence, e.g. 'Doanh thu chia cho số đơn hàng'."""
    num_key, den_key, shape = COMPONENTS[kpi_id]
    num = BASE[num_key][0].removesuffix(" (USD)")
    if shape == "value":
        if num_key == "revenue_usd":
            return "Cộng số tiền của mọi đơn hàng hợp lệ."
        return f"Đếm trực tiếp: {num.lower()}."
    den = BASE[den_key][0].lower()
    if shape == "one_minus_ratio":
        return f"100% trừ đi tỷ lệ {num.lower()} trên {den}."
    return f"{num} chia cho {den}."


def scope(kpi_id: str) -> dict[str, list[str]]:
    """What the value counts, what it leaves out, and how to read it.

    Returns
    -------
    dict
        ``included``, ``excluded`` and ``notes``: plain sentences for
        executives (no SQL, event or table names).
    """
    num_key, den_key, _ = COMPONENTS[kpi_id]
    keys = {num_key, den_key} - {None}
    included, excluded, notes = [], [], []
    if keys & ({"sessions", "engaged_sessions", "s_buy", "s_cart_buy", "s_pay_buy"} | FUNNEL_KEYS):
        included.append("Mọi lượt truy cập khớp bộ lọc, kể cả lượt không rõ nguồn "
                        "(nhóm Unknown).")
    if keys & {"users", "new_users"}:
        included.append("Mỗi người dùng chỉ tính một lần, dù ghé nhiều lần hay dùng nhiều "
                        "thiết bị trong cùng ngày.")
    if keys & {"page_views", "view_item_events"}:
        included.append("Mỗi lần mở trang đều được tính, kể cả mở lại cùng một trang.")
    if keys & FUNNEL_KEYS:
        included.append("Mỗi bước được tính theo lượt truy cập: lượt nào làm bước đó ít nhất "
                        "một lần thì tính một.")
    if keys & ORDER_KEYS:
        included.append("Đơn hàng có mã giao dịch và giá trị lớn hơn 0; đơn ghi nhận trùng "
                        "chỉ tính một lần.")
        excluded.append("883 lượt mua thiếu mã giao dịch (31.817 USD trong 92 ngày), vì không "
                        "xác định được đó là đơn hàng nào.")
    if "revenue_usd" in keys:
        excluded.append("Tiền hoàn trả và giá vốn: dữ liệu không có, nên đây là doanh thu, "
                        "chưa phải lợi nhuận.")
    if keys & {"new_users"}:
        notes.append("Người dùng đã ghé trước 01/11/2020 không được nhận diện là người dùng mới.")
    if kpi_id in kpi.CART_DEPENDENT:
        notes.append("Thao tác thêm vào giỏ không được ghi nhận trong 18/92 ngày; khoảng thời "
                     "gian chứa các ngày đó làm tỷ lệ này lệch.")
    return {"included": included, "excluded": excluded, "notes": notes}


def lineage(kpi_id: str) -> list[tuple[str, str]]:
    """(layer, objects) from source to dashboard, read from kpi_dictionary.yaml."""
    meta = kpi.kpi_dictionary()[kpi_id]
    num_key, den_key, _ = COMPONENTS[kpi_id]
    uses_orders = {"s_buy", "s_cart_buy", "s_pay_buy", "orders", "revenue_usd"} & {num_key, den_key}
    staging = "stg_ga4_events" + (" + stg_valid_orders" if uses_orders else "")
    return [
        ("Nguồn", meta["raw_source"]),
        ("Staging", staging),
        ("Core", " + ".join(meta["core_tables"])),
        ("Mart / KPI", meta["mart_table"]),
        ("Dashboard", f"kpi.summarize → {kpi_id}"),
    ]


def lineage_dot(kpi_id: str) -> str:
    """Graphviz DOT of the lineage path, left to right."""
    steps = lineage(kpi_id)
    nodes = "\n".join(
        f'  n{i} [label="{layer}\\n{obj.replace(chr(34), chr(39))}"];' for i, (layer, obj) in enumerate(steps))
    edges = " -> ".join(f"n{i}" for i in range(len(steps)))
    return ("digraph lineage {\n  rankdir=LR; bgcolor=transparent;\n"
            '  node [shape=box, style="rounded", fontname="sans-serif", fontsize=11];\n'
            f"{nodes}\n  {edges};\n}}")


def verification_sql(kpi_id: str, filters: Filters, project: str) -> tuple[str, list[tuple]]:
    """SQL recomputing the KPI's components from the Core layer with the same filters.

    Returns
    -------
    sql : str
        Standard SQL with named parameters.
    params : list of tuple
        (name, BigQuery type, value) for bigquery.ScalarQueryParameter /
        ArrayQueryParameter (list values are arrays).
    """
    num_key, den_key, _ = COMPONENTS[kpi_id]
    select = [f"{BASE[num_key][2]} AS numerator"]
    if den_key:
        select.append(f"{BASE[den_key][2]} AS denominator")
    where = ["d.full_date BETWEEN @start_date AND @end_date"]
    params: list[tuple] = [("start_date", "DATE", filters.start.date()),
                           ("end_date", "DATE", filters.end.date())]
    for column, values, name in (("ts.channel_group", filters.channels, "channels"),
                                 ("dev.device_category", filters.devices, "devices"),
                                 ("geo.country", filters.countries, "countries"),
                                 ("ts.campaign", filters.campaigns, "campaigns")):
        if values:
            where.append(f"{column} IN UNNEST(@{name})")
            params.append((name, "STRING", list(values)))
    if filters.source_mediums:
        where.append("CONCAT(ts.source, ' / ', ts.medium) IN UNNEST(@source_mediums)")
        params.append(("source_mediums", "STRING", list(filters.source_mediums)))
    if filters.user_type == USER_TYPES[1]:
        where.append("s.is_new_user_session = 1")
    elif filters.user_type == USER_TYPES[2]:
        where.append("s.is_new_user_session = 0")
    sql = f"""SELECT
    {(',' + chr(10) + '    ').join(select)}
FROM `{project}.core.fct_sessions` s
JOIN `{project}.core.dim_date` d ON s.date_key = d.date_key
JOIN `{project}.core.dim_traffic_source` ts ON s.session_source_key = ts.traffic_source_key
JOIN `{project}.core.dim_device` dev ON s.device_key = dev.device_key
JOIN `{project}.core.dim_geo` geo ON s.geo_key = geo.geo_key
JOIN `{project}.core.dim_user` u ON s.user_key = u.user_key
WHERE {(chr(10) + '  AND ').join(where)}"""
    return sql, params
