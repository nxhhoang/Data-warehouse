"""Small display pieces shared by several pages."""

import pandas as pd
import streamlit as st

from src.dashboard import kpi
from src.dashboard.filters import USER_TYPES, Filters


def data_gap_badge(*periods: tuple[pd.Timestamp, pd.Timestamp], extra: str = "") -> None:
    """One short badge naming the data gaps the periods touch; details in its tooltip.

    Draws nothing when no period overlaps a gap (see ``kpi.DATA_GAPS``).

    Parameters
    ----------
    *periods : tuple of pandas.Timestamp
        (start, end) ranges shown on the page.
    extra : str, optional
        Sentence appended to the tooltip, e.g. what the gap means for this page.
    """
    gaps = [(text.split(":", 1)[0], text) for first, last, text in kpi.DATA_GAPS
            if any(not (start > last or end < first) for start, end in periods)]
    if not gaps:
        return
    st.badge("Thiếu dữ liệu giao dịch " + ", ".join(label for label, _ in gaps),
             icon=":material/warning:", color="orange",
             help="\n\n".join([text for _, text in gaps] + ([extra] if extra else [])))


def filter_parts(f: Filters) -> list[str]:
    """Readable pieces for every non-date filter that is set."""
    parts = [f"{label}: {', '.join(values)}" for label, values in (
        ("Kênh", f.channels), ("Thiết bị", f.devices), ("Quốc gia", f.countries),
        ("Nguồn / medium", f.source_mediums), ("Chiến dịch", f.campaigns),
        ("Nhóm sản phẩm", f.product_categories)) if values]
    if f.user_type != USER_TYPES[0]:
        parts.append(f.user_type)
    return parts


def active_filters(ctx, dates: bool = True) -> None:
    """One muted line under the page title listing the sidebar filters in force.

    Draws nothing when no filter narrows the data. ``dates=False`` leaves the
    date range out, for pages that already state it.
    """
    f = ctx.filters
    parts = filter_parts(f)
    days = ctx.sessions["session_date"]
    if dates and (f.start, f.end) != (days.min(), days.max()):
        parts.insert(0, f"{f.start:%d/%m/%Y} – {f.end:%d/%m/%Y}")
    if parts:
        st.caption(":material/filter_alt: Đang lọc: " + " · ".join(parts))
