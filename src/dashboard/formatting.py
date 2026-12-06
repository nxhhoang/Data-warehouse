"""Number formatting (Vietnamese style: 1.234,5) and chart styling."""

import math

# Categorical slots in a fixed order: the dataviz reference palette, which
# passes the colour-blind and contrast checks in both modes. Dark is its own
# set of steps, not an automatic flip. Keep in sync with chartCategoricalColors
# in .streamlit/config.toml.
#
# A single-series chart sets no colour at all: Streamlit's Plotly theme gives
# it slot 1 of the active mode. Only charts with several series read these.
SERIES_LIGHT = ("#257de0", "#f47230", "#00b894", "#f2a600",
                "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
SERIES_DARK = ("#338ced", "#e76624", "#00a888", "#d28e05",
               "#e24d8b", "#0aac23", "#9887ef", "#eb6263")
# Mid grey readable on both surfaces (3.5:1 on white, 5.0:1 on #191919)
NEUTRAL = "#8a8986"
SURFACES = {"light": "#ffffff", "dark": "#191919"}

# Colour follows the entity, never its rank: a channel keeps its slot whatever
# the filter. The three largest channels take slots 1-3, the only slots that
# stay distinguishable in a scatter where every pair can sit side by side.
# Eight slots for nine named channels: Organic Social (absent from the
# warehouse data) shares the neutral grey with Unknown.
CHANNEL_SLOTS = {
    "Organic Search": 0,
    "Referral": 1,
    "Direct": 2,
    "Paid Search": 3,
    "Email": 4,
    "Affiliate": 5,
    "Display": 6,
    "Paid Social": 7,
}


def theme_mode() -> str:
    """'dark' or 'light': the theme the viewer's browser is showing."""
    try:
        import streamlit as st

        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:  # bare mode (tests, scripts): no browser theme
        return "light"


def series() -> tuple[str, ...]:
    """Categorical slots for the active theme."""
    return SERIES_DARK if theme_mode() == "dark" else SERIES_LIGHT


def surface() -> str:
    """Chart surface of the active theme (used for the ring around marks)."""
    return SURFACES[theme_mode()]


def channel_colors(channels) -> dict:
    """channel -> colour for the active theme; channels without a slot get NEUTRAL."""
    slots = series()
    return {c: slots[CHANNEL_SLOTS[c]] if c in CHANNEL_SLOTS else NEUTRAL for c in channels}


def _vn(number: float, decimals: int) -> str:
    """Format with '.' thousands and ',' decimal separators."""
    text = f"{number:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_value(value: float, unit: str, whole_usd: bool = False) -> str:
    """Format a KPI value according to its dictionary ``unit``.

    ``whole_usd`` drops the cents, for large amounts in narrow tiles and labels.
    """
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    if unit == "%":
        return _vn(value * 100, 2) + "%"
    if unit.startswith("USD"):
        return "$" + _vn(value, 0 if whole_usd else 2)
    if float(value).is_integer():
        return _vn(value, 0)
    return _vn(value, 2)


def fmt_delta(change: float) -> str | None:
    """Relative change for st.metric, or None when there is no comparison."""
    # No arrow for "no change": a +0,0% in green reads as growth
    if change is None or math.isnan(change) or abs(change) < 0.0005:
        return None
    return ("+" if change >= 0 else "") + _vn(change * 100, 1) + "%"


def fmt_signed_usd(value: float) -> str:
    """Signed USD amount; float noise under half a cent prints as $0,00 without a sign."""
    if abs(value) < 0.005:
        return fmt_value(0.0, "USD")
    return ("+" if value > 0 else "−") + fmt_value(abs(value), "USD")


# Unit marker for a 0–1 share: drawn as a bar in tables instead of as text
SHARE = "share"


def kpi_display_table(table, key_col: str, key_label: str, kpi_ids, extra=None, labels=None):
    """Copy of ``table`` with KPI columns renamed for :func:`show_table`.

    Values stay numeric so a click on a column header sorts by value, not by
    the text; :func:`show_table` formats them. Each KPI column's unit is kept
    in ``.attrs["units"]`` (display name -> unit), which pandas carries through
    insert, rename and column assignment.

    Parameters
    ----------
    table : pandas.DataFrame
        Must contain ``key_col`` and every id of ``kpi_ids``.
    key_col, key_label : str
        Grouping column and its display name.
    kpi_ids : iterable of str
        KPI ids (dictionary) to show, in order.
    extra : dict, optional
        Other column -> display name, appended unformatted.
    labels : dict, optional
        KPI id -> display name replacing the dictionary name.
    """
    from src.dashboard import kpi

    extra, labels = extra or {}, labels or {}
    names = {k: labels.get(k, kpi.label(k)) for k in kpi_ids}
    shown = table[[key_col, *kpi_ids, *extra]].copy()
    shown = shown.rename(columns={key_col: key_label, **names, **extra})
    shown.attrs["units"] = {names[k]: SHARE if k == "revenue_share_total" else kpi.unit(k)
                            for k in kpi_ids}
    return shown


def show_table(df, **kwargs):
    """st.dataframe of ``df`` with Vietnamese number display that still sorts by value.

    Columns listed in ``df.attrs["units"]`` are formatted with :func:`fmt_value`
    (or with the callable given as their unit); :data:`SHARE` columns become
    progress bars. Other keyword arguments go to st.dataframe.
    """
    import streamlit as st

    units = {c: u for c, u in df.attrs.get("units", {}).items() if c in df.columns}
    formats = {c: u if callable(u) else (lambda v, u=u: fmt_value(v, u))
               for c, u in units.items() if u != SHARE}
    config = {c: st.column_config.ProgressColumn(min_value=0.0, max_value=1.0, format="percent")
              for c, u in units.items() if u == SHARE}
    config.update(kwargs.pop("column_config", None) or {})
    kwargs.setdefault("hide_index", True)
    kwargs.setdefault("width", "stretch")
    return st.dataframe(df.style.format(formats, na_rep="—"), column_config=config, **kwargs)


def style_figure(fig, height: int = 360):
    """Recessive axes/grid, thin marks, unified hover; returns ``fig``."""
    fig.update_layout(
        height=height,
        margin=dict(l=8, r=8, t=8, b=8),
        hovermode="x unified",
        showlegend=False,
        separators=",.",
    )
    fig.update_xaxes(showgrid=False, title=None)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.18)", zeroline=False, title=None)
    return fig
