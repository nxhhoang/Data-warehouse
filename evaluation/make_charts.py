"""Render the evaluation figures (PNG, 200 dpi) from results/*.json|csv into figures/.

Colours follow a fixed categorical order (blue, orange, aqua, yellow) so a layer
or month keeps the same colour in every figure. One y-axis per chart.
"""

from __future__ import annotations

import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import _common as c  # noqa: E402

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
LAYER_COLOR = {"Raw": SERIES[0], "Core": SERIES[1], "Mart": SERIES[2], "KPI view": SERIES[3]}

plt.rcParams.update({
    "font.size": 10, "axes.edgecolor": INK2, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlecolor": INK,
    "legend.frameon": False, "figure.dpi": 100, "savefig.dpi": 200, "savefig.bbox": "tight",
})


def save(fig, name):
    path = c.FIGURES_DIR / f"{name}.png"
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    print(f"[figure] {path.relative_to(c.REPO_ROOT)}")


def load(name):
    p = c.RESULTS_DIR / name
    if not p.exists():
        return None
    return json.loads(p.read_text()) if p.suffix == ".json" else pd.read_csv(p, dtype={"day": str})


def fig_replay():
    df = load("replay92_timing.csv")
    if df is None:
        return
    fig, ax = plt.subplots(figsize=(7, 4))
    df["month"] = df.day.str[:6]
    labels = {"202011": "11/2020", "202012": "12/2020", "202101": "01/2021"}
    for i, (m, part) in enumerate(df.groupby("month")):
        ax.scatter(part.events / 1000, part.seconds, s=36, color=SERIES[i], edgecolor="white",
                   linewidth=1, label=labels.get(m, m), zorder=3)
    k, b = np.polyfit(df.events, df.seconds, 1)
    xs = np.linspace(0, df.events.max() * 1.05, 50)
    ax.plot(xs / 1000, k * xs + b, color=INK2, linewidth=1.5, linestyle="--", zorder=2,
            label=f"fit: {k * 1000:.2f} s / 1k events + {b:.0f} s")
    ax.set_xlabel("Events in the day (thousand)")
    ax.set_ylabel("Replay time per day (s)")
    ax.set_title("Streaming replay, 91 timed days: time grows linearly with volume")
    ax.set_xlim(left=0)
    ax.set_ylim(bottom=0)
    ax.legend(loc="upper left")
    save(fig, "fig1_replay92_time_vs_events")


def fig_stages():
    etl = load("etl_performance.json")
    if not etl:
        return
    st = etl["A_replay92"]["stage_mean_seconds"]
    names = {"setup_s": "Emulator start + topic", "extract_publish_s": "Extract + publish",
             "collect_transform_verify_load_s": "Collect + Beam + verify + load",
             "teardown_s": "Stop processes"}
    fig, ax = plt.subplots(figsize=(7, 1.9))
    left = 0
    for i, (k, v) in enumerate(st.items()):
        ax.barh([0], [v], left=left, height=0.5, color=SERIES[i], edgecolor="white", linewidth=2,
                label=f"{names[k]} ({v:.1f} s)")
        left += v
    ax.set_yticks([])
    ax.set_xlabel("Mean seconds per day")
    ax.set_title(f"Where a replay day spends its time (mean {left:.0f} s)")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.55), ncol=2)
    ax.grid(axis="y", visible=False)
    save(fig, "fig2_replay_stage_breakdown")


def fig_beam():
    df = load("directrunner_scaling.csv")
    if df is None:
        return
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.6))
    x = df.events / 1000
    axes[0].plot(x, df.seconds, color=SERIES[0], marker="o", markersize=7, linewidth=2)
    axes[0].set_title("Beam DirectRunner time")
    axes[0].set_ylabel("Seconds")
    axes[1].plot(x, df.peak_rss_mib / 1024, color=SERIES[1], marker="o", markersize=7, linewidth=2)
    axes[1].set_title("Peak memory (RSS)")
    axes[1].set_ylabel("GiB")
    for ax in axes:
        ax.set_xlabel("Events (thousand)")
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)
        for xi, yi in zip(x, ax.lines[0].get_ydata()):
            ax.annotate(f"{yi:.1f}", (xi, yi), textcoords="offset points", xytext=(0, 7),
                        ha="center", color=INK, fontsize=9)
    fig.suptitle("Transform stage alone on real 18/12/2020 events (1 day = 56.7k)", color=INK,
                 fontweight="bold", y=1.04)
    save(fig, "fig3_directrunner_scaling")


def fig_queries():
    qb = load("query_benchmark.json")
    if not qb:
        return
    df = pd.DataFrame(qb["rows"]).dropna(subset=["latency_s_median"])
    qs = list(dict.fromkeys(df["query"]))
    layers = [lname for lname in LAYER_COLOR if lname in set(df.layer)]
    for metric, ylabel, name, log in (("latency_s_median", "Median latency (s), cache off", "fig4_query_latency", False),
                                      ("bytes_processed_mib", "Data scanned (MiB, log scale)", "fig5_query_bytes", True)):
        fig, ax = plt.subplots(figsize=(10.5, 4.2))
        width = 0.8 / len(layers)
        for i, layer in enumerate(layers):
            vals = [df[(df["query"] == q) & (df.layer == layer)][metric] for q in qs]
            ys = [v.iloc[0] if len(v) else np.nan for v in vals]
            ax.bar(np.arange(len(qs)) + (i - (len(layers) - 1) / 2) * width, ys, width * 0.92,
                   color=LAYER_COLOR[layer], label=layer, edgecolor="white", linewidth=1)
        if log:
            ax.set_yscale("log")
            ax.axhline(128, color=INK2, linestyle="--", linewidth=1.2)
            ax.text(len(qs) - 0.5, 140, "128 MiB project guard", ha="right", color=INK2, fontsize=9)
        else:
            ax.axhline(3, color=INK2, linestyle="--", linewidth=1.2)
            ax.text(len(qs) - 0.5, 3.1, "3 s target", ha="right", color=INK2, fontsize=9)
        ax.set_xticks(range(len(qs)))
        import textwrap
        ax.set_xticklabels([q.split(" ", 1)[0] + "\n" + "\n".join(textwrap.wrap(q.split(" ", 1)[1], 16))
                            for q in qs], fontsize=8.5)
        ax.set_ylabel(ylabel)
        ax.set_title("92-day OLAP queries by warehouse layer" + (" (scan)" if log else " (latency)"))
        ax.legend(ncol=len(layers), loc="upper center", bbox_to_anchor=(0.5, -0.22))
        ax.grid(axis="x", visible=False)
        save(fig, name)


def fig_scaling():
    df = load("scalability_queries.csv")
    if df is None:
        return
    order = ["1 day", "7 days", "31 days", "92 days"]
    days = {"1 day": 1, "7 days": 7, "31 days": 31, "92 days": 92}
    for metric, ylabel, name in (("bytes_processed_mib", "Data scanned (MiB, log)", "fig6_scalability_bytes"),
                                 ("latency_s_median", "Median latency (s)", "fig7_scalability_latency")):
        fig, ax = plt.subplots(figsize=(7, 4))
        q = df[df["query"] == "Q1 Daily overview"]
        for layer, color in LAYER_COLOR.items():
            part = q[q.layer == layer].set_index("window").reindex(order)
            if part[metric].notna().any():
                ax.plot([days[w] for w in order], part[metric], marker="o", markersize=7, linewidth=2,
                        color=color, label=layer)
        ax.set_xscale("log")
        if metric.startswith("bytes"):
            ax.set_yscale("log")
        ax.set_xticks([1, 7, 31, 92])
        ax.set_xticklabels(order)
        ax.set_xlabel("Date window of the query")
        ax.set_ylabel(ylabel)
        ax.set_title("Q1 daily overview: 1 day → 92 days")
        ax.legend(loc="upper left")
        save(fig, name)


def fig_purchase_funnel():
    dc = load("data_cleaning.json")
    if not dc or "funnel" not in dc.get("C_purchase_validity", {}):
        return
    f = dc["C_purchase_validity"]
    rows = [("Purchase events (source)", f["source"]["purchase_events"], SERIES[0]),
            ("Dropped: no valid transaction_id", f["source"]["bad_txn"], SERIES[1]),
            ("Loaded to raw", f["raw"]["raw_purchase_events"], SERIES[0]),
            ("Removed by dedup (staging)", f["raw"]["raw_purchase_events"] - f["raw"]["raw_distinct_orders"], SERIES[1]),
            ("Valid orders", f["raw"]["raw_distinct_orders"], SERIES[2])]
    fig, ax = plt.subplots(figsize=(7, 3.2))
    for i, (label, v, col) in enumerate(rows):
        ax.barh(i, v, color=col, edgecolor="white", height=0.6)
        ax.text(v + 60, i, f"{v:,}", va="center", color=INK, fontsize=9)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r[0] for r in rows])
    ax.invert_yaxis()
    ax.set_xlabel("Rows (92 days)")
    ax.set_title("From purchase events to valid orders")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, rows[0][1] * 1.15)
    save(fig, "fig8_purchase_cleaning")


def fig_daily_and_funnel():
    s_path = c.WORK_DIR / "sessions.parquet"
    if not s_path.exists():
        return
    from src.dashboard import kpi
    from src.dashboard.analysis import funnel
    sessions = pd.read_parquet(s_path)
    daily = sessions.groupby("session_date").agg(revenue=("revenue_usd", "sum"))
    fig, ax = plt.subplots(figsize=(9, 3.6))
    for first, last, _ in kpi.DATA_GAPS:
        ax.axvspan(first - pd.Timedelta(hours=12), last + pd.Timedelta(hours=12), color="#efefef", zorder=0)
    ax.plot(daily.index, daily.revenue, color=SERIES[0], linewidth=2)
    ax.text(pd.Timestamp("2020-11-05"), daily.revenue.max() * 0.92, "data gap", ha="center", color=INK2, fontsize=9)
    ax.text(pd.Timestamp("2021-01-28"), daily.revenue.max() * 0.92, "data gap", ha="center", color=INK2, fontsize=9)
    ax.set_ylabel("Valid-order revenue (USD)")
    ax.set_title("Daily revenue with the two source data gaps flagged by the dashboard")
    ax.set_ylim(bottom=0)
    save(fig, "fig9_daily_revenue_gaps")

    tab = funnel.funnel_table(funnel.tracked_days_only(sessions))
    fig, ax = plt.subplots(figsize=(9, 3.8))
    ax.bar(range(len(tab)), tab.sessions, color=SERIES[0], edgecolor="white", width=0.6)
    for i, (n, r) in enumerate(zip(tab.sessions, tab.step_rate)):
        ax.text(i, n, f"{n:,}" + ("" if pd.isna(r) else f"\n({100 * r:.1f}%)"),
                ha="center", va="bottom", color=INK, fontsize=8.5)
    ax.set_xticks(range(len(tab)))
    ax.set_xticklabels(tab.event, rotation=15, fontsize=8.5)
    ax.set_ylabel("Sessions (74 tracked days)")
    ax.set_xlabel("Step (in brackets: share of the previous step that continues)")
    weak = funnel.weakest_step(tab)
    ax.set_title(f"Six-step funnel: biggest drop is into {weak.event} "
                 f"({100 * weak.drop_rate:.1f}% lost)")
    ax.set_ylim(0, tab.sessions.max() * 1.2)
    ax.grid(axis="x", visible=False)
    save(fig, "fig10_funnel")


if __name__ == "__main__":
    for fn in (fig_replay, fig_stages, fig_beam, fig_queries, fig_scaling, fig_purchase_funnel,
               fig_daily_and_funnel):
        try:
            fn()
        except Exception as exc:  # one broken figure must not stop the rest
            print(f"[figure] {fn.__name__} failed: {exc}")
