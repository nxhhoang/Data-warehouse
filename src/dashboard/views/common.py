"""Small display pieces shared by several pages."""

import pandas as pd
import streamlit as st

from src.dashboard import kpi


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
