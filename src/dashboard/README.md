# Dashboard (layer 5)

Streamlit + Plotly app for the 10 decision-support features (report section 3.5)
and the recommended actions built on top of them (feature 11).

## Run

All commands run from the repository root.

### First time only: set up the environment

```bash
python3.12 -m venv .venv          # needs Python 3.10+ (macOS system python3 is 3.9)
bash scripts/setup_venv.sh        # installs requirements.txt into .venv
cp .env.example .env              # then edit values if needed
```

`setup_venv.sh` only creates `.venv` when it is missing, so creating it first
with `python3.12` makes sure the right Python version is used.

### Every time: run the dashboard

```bash
.venv/bin/streamlit run src/dashboard/app.py
```

Or activate the environment once per terminal, then call commands directly:

```bash
source .venv/bin/activate
streamlit run src/dashboard/app.py
pytest tests/test_dashboard.py    # dashboard tests
```

For a headless Windows run, set `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false` and
`STREAMLIT_SERVER_HEADLESS=true` to avoid the first-run email prompt. Use the
matching CLI flags in `scripts/docker-entrypoint.sh` when running a container.

BigQuery queries use a dry-run estimate before execution. `BQ_MAX_QUERY_BYTES`
(default 134217728 bytes) is the hard per-query ceiling, also set in dbt
profiles. Actual scans are appended to `build/bigquery_usage.jsonl`; monthly
project-wide usage is read with `python scripts/report_bigquery_usage.py`.

Streamlit prints the URL (default http://localhost:8501). Stop it with `Ctrl+C`.
Code changes are picked up when you click **Rerun** in the app or press `R`;
restart the command if a changed module is not reloaded.

### Re-run `setup_venv.sh` only when

- `requirements.txt` changed (e.g. after `git pull` added a package), or
- `.venv` was deleted or is broken (an `import` error for a listed package).

`DASHBOARD_DATA_SOURCE` in `.env` picks the data:

| Value | Reads | Needs |
|---|---|---|
| `mock` (default) | Synthetic data from `mock.py` | Nothing |
| `bigquery` | `core.fct_sessions` + dims, `marts.fct_product_channel_daily` + dims | `GCP_PROJECT_ID`, `gcloud auth application-default login`, warehouse built by `scripts/rebuild_warehouse.sh` |

## Management views

The sidebar has four management tabs: **Tất cả**, **CMO**, **Manager**, and
**Specialist**. They filter only the navigation pages, not access control; the
shared filters remain available to every role.

- **CMO**: Tổng quan, So sánh, Chất lượng kênh, Cảnh báo,
  Gợi ý hành động, Mô phỏng, Truy vết.
- **Manager**: So sánh, Chất lượng kênh, Chi tiết, Cảnh báo,
  Gợi ý hành động, Mô phỏng, Truy vết.
- **Specialist**: Phễu, Chi tiết, Phân khúc, Gợi ý hành động, Truy vết.

Gợi ý hành động is the only page whose content depends on the role
(`PageContext.role`): it shows the recommendations meant for that role.

Choosing a new role opens that role's first visible page. The selected role
is restored with the same value across Streamlit reruns, including a temporary
`None` widget state during navigation. The sidebar groups the visible links under headings
(`NAV_SECTIONS`: Phân tích, Theo dõi & kế hoạch, Kiểm chứng; Tổng quan has none) and
hides a heading when the role sees none of its pages. Definitions are centralized in
`src/dashboard/roles.py`, with tests in `tests/test_dashboard_roles.py` and
`tests/test_dashboard_management_ui.py`.

## Layout

| File | Role |
|---|---|
| `app.py` | Entry point: loads data once (`st.cache_data`), draws the sidebar filters, page navigation |
| `config.py` | Settings from `.env`, channel/device value lists |
| `data.py` | **Only** module that reads data. Defines the session and product frame schemas and the BigQuery SQL |
| `mock.py` | Deterministic mock data with the same schema (92 days, 18 days without `add_to_cart`) |
| `kpi.py` | Pure-pandas KPI formulas, mirroring `src/kpi/kpi_dictionary.yaml` |
| `filters.py` | Feature 2: filter state, `apply_filters`, sidebar widgets |
| `formatting.py` | Vietnamese number format, chart palette (light/dark slots, fixed colour per channel) and styling |
| `../../.streamlit/config.toml` | Theme: Inter font, light and dark colours, chart palette. Read from the working directory, so run the app from the repository root |
| `context.py` | `PageContext` handed to every page |
| `analysis/` | Pure-pandas logic per feature (`compare.py`, `channel_quality.py`, `funnel.py`, `drilldown.py`, `segments.py`, `alerts.py`, `recommendations.py`, `scenario.py`, `trace.py`), unit tested |
| `views/overview.py` | Feature 1: executive overview: KPI tiles with sparklines, trend and channel cards |
| `views/compare.py` | Feature 3: groups side by side with ranking; two periods |
| `views/channel_quality.py` | Feature 4: volume vs quality quadrants |
| `views/funnel.py` | Feature 5: 6-step funnel, segments heatmap, product groups |
| `views/drilldown.py` | Feature 6: channel → source/medium → campaign, month → week → day, product group → product |
| `views/segments.py` | Feature 7: segment profiles against the average, two-dimension matrix |
| `views/alerts.py` | Feature 8: threshold alerts, latest window vs the one before |
| `views/recommendations.py` | Feature 11: recommended actions with priority, figures and a link to the page behind each |
| `views/scenario.py` | Feature 9: per-channel traffic / conversion what-if |
| `views/trace.py` | Feature 10, two layers. Business (default): plain definition, calculation in words and as an equation with real numbers, included / excluded, KPI by channel, reconciliation badge. Technical (collapsed expander): dictionary formula and SQL, lineage, source sessions, warehouse check. Executive-facing text lives in `analysis/trace.py` and is tested to contain no SQL, event or table names |

## Recommended actions

`analysis/recommendations.py` turns the output of the other analysis modules into
actions. It computes no KPI of its own, so each figure matches the page it links to
(product figures cover only days with `add_to_cart` tracking).

| Rule | Reads | Fires when (defaults in `RuleConfig`) |
|---|---|---|
| R1 alerts | `alerts.evaluate` by channel | A KPI worsens by 20% between two windows; one card per channel |
| R2 channel quality | `channel_quality.classify` | Every classified channel; within 20% of the average it stays low priority |
| R3 funnel | `funnel.weakest_step`, `step_rates_by` | The weakest step overall; a device or user type 20% under the overall step rate |
| R4 segments | `segments.segment_profile` | ≥ 10% of sessions and conversion 30% under average, or ≤ 15% and 30% above |
| R5 products | `funnel.product_stage_table` | Add-to-cart per view 30% under the overall rate, from 1,000 views |

Groups under 100 sessions are skipped, and "converts well" needs 10 purchasing sessions.
When an R1 window touches a data gap, its purchase-based alerts lose one priority level
and are marked "Cần kiểm chứng"; R2 and R4 compare groups inside one period, so they are
marked only when gap days exceed 25% of it. The wording of each action is in the
`*_ACTIONS` constants. There is no cost data, so no rule estimates return on spend.

## Rules

- The shared sidebar filters date, channel, device, country, source/medium,
  campaign, user type and product category. Product category applies only to
  product data; country and user type apply only to session KPIs. Source/medium
  and campaign are exposed on both frames through conformed dimensions.
- Pages never query BigQuery directly; they use `ctx.filtered` / `ctx.filtered_products`.
- Ratios are recomputed from numerators/denominators after filtering (`kpi.summarize`);
  never sum or average ratio columns.
- KPI names, units and formulas shown to users come from `kpi_dictionary.yaml`.
- Tables keep numeric values so a column header sorts by value: build them with
  `formatting.kpi_display_table` (units in `.attrs["units"]`, share columns as `SHARE`)
  and draw them with `formatting.show_table`, which formats numbers the Vietnamese way
  and turns shares into progress bars. Each page calls `views/common.active_filters`
  under its title, so the sidebar filters in force are always visible.
- Status colours (alerts) always come with an icon and a label, never colour alone.
- To change a feature: logic lives in `analysis/<feature>.py` (no Streamlit, unit tested in
  `tests/test_dashboard_analysis.py` or `tests/test_dashboard_<feature>.py`), the page in `views/<feature>.py` with `render(ctx)`,
  registered in `app.py`. Links between pages go through `ctx.pages[url_path]`.

## Known data limits

- The product frame has no country or user-type dimension, so those two filters
  do not apply to product figures.
- New/returning (`is_new_user_session`) relies on the `first_visit` event; users
  first seen before 2020-11-01 only appear as returning.
- Two data gaps make orders and revenue fall for data reasons: 01–10/11/2020 (every
  purchase has transaction_id `(not set)`) and 26–31/01/2021 (232 of 282 purchases lack a
  transaction_id and the source revenue nearly stops). Over the 92 days, 23 purchases have
  a NULL transaction_id and 883 have `(not set)`, so 906 purchases worth USD 31,817 are
  excluded by the valid-order rule. `kpi.data_gap_note` returns the caption pages show when
  a range touches a gap.
- In the obfuscated data the items viewed/added to cart and the items purchased are almost
  disjoint catalogues (4 of 427 viewed item_ids were sold), so the funnel has no
  per-product view → purchase rate.
