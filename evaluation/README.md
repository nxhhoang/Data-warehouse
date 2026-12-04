# Evaluation suite

This folder evaluates the system along the three aspects of the report's **Evaluation** section. The results are in [EVALUATION.md](EVALUATION.md), and [PROPOSAL.md](PROPOSAL.md) proposes a rewrite of `report/text/danh-gia.tex`.

| Script | Aspect | What it does | Main outputs |
|---|---|---|---|
| `test_pipeline_integrity.py` | 1.1 Completeness & accuracy | Re-runs the existing pipeline tests. Runs the fixture through the real Beam pipeline. Checks the 92 replay checkpoints against the public source, raw and `fct_events`. Reconciles every layer. Checks PK/FK. Runs `dbt test`. | `results/pipeline_integrity.json`, `replay92_days.csv`, `layer_reconciliation.csv` |
| `test_data_cleaning.py` | 1.2 Data cleaning | Runs 22 dirty-record test cases through the real pipeline. Measures placeholder→NULL normalisation, the purchase-validity path, Unknown-member rates and outliers (IQR, z-score). | `results/data_cleaning.json`, `data_cleaning_cases.csv`, `fixtures/dirty_events.jsonl` |
| `benchmark_etl.py` | 1.3 ETL performance | Times and stage-splits the 92-day replay. Measures DirectRunner scaling (1k–113k real events, peak RSS), a BigQuery load job (into a scratch dataset it deletes afterwards) and `dbt run --full-refresh`. Records the retry incidents. | `results/etl_performance.json`, `replay92_timing.csv`, `directrunner_scaling.csv`, `dbt_run_models.csv` |
| `benchmark_queries.py` | 2.1 OLAP response time | Runs 6 OLAP queries × Raw/Core/Mart/KPI-view layers: 3 runs each, cache off, with latency, bytes and a cross-layer result check. Also reports storage against the Sandbox limit. | `results/query_benchmark.json/.csv` |
| `benchmark_scalability.py` | 2.2 Scalability | Runs Q1–Q3 over 1, 7, 31 and 92-day windows and times the dashboard's in-memory filtering over the same windows. | `results/scalability.json`, `scalability_queries.csv` |
| `verify_business_kpis.py` | 3.1 Business scenarios | 13 test cases for CMO, Manager and Specialist. Each one computes the answer through the dashboard code and through independent SQL, then compares the two. | `results/business_scenarios.json`, `business_test_cases.csv` |
| `test_dashboard_usability.py` | 3.2 Usability | Re-runs the existing dashboard tests. Measures the cold load from BigQuery. Renders all 9 pages with AppTest. Checks roles, filters, drill-down/roll-up, what-if, alerts, trace and the CSV export. | `results/dashboard_usability.json`, `usability_test_cases.csv` |
| `make_charts.py` | figures | Builds the PNG figures from `results/`. | `figures/*.png` |

`_common.py` holds the shared helpers: `.env` loading, the CA bundle, a BigQuery wrapper that dry-runs every query first and logs it to `results/bigquery_usage.jsonl`, and the result writers.

## Run

Requirements:

- `.env` with `GCP_PROJECT_ID`, `BQ_RAW_PROJECT` and `BQ_RAW_DATASET=marketing_dss_raw`.
- `gcloud auth application-default login`.
- A Python interpreter with `apache-beam[gcp]`, `google-cloud-bigquery`, `pandas`, `pyarrow`, `db-dtypes`, `streamlit`, `plotly`, `matplotlib` and `pytest`.
- dbt in `.venv`.

```bash
bash evaluation/run_all.sh
```

A single step can be run on its own, for example `python evaluation/benchmark_queries.py`. `verify_business_kpis.py` and `benchmark_scalability.py` reuse the dashboard frames that `test_dashboard_usability.py` caches in `work/`; if the cache is missing, they load the frames themselves.

Cost: one full run scans about 55–60 GiB on BigQuery (measured: 36 GiB of queries plus about 20.5 GiB for `dbt run --full-refresh`), which is about 6% of the Sandbox free tier of 1 TiB/month. The project guard of 128 MiB per query stays in force for warehouse, mart and dashboard queries. Only the raw baseline queries and the full-period integrity checks use the evaluation ceiling `EVAL_MAX_QUERY_BYTES` (default 2 GiB), and every job is dry-run first.

Side effects:

- `benchmark_etl.py` runs `dbt run --full-refresh`, which rebuilds the same tables from the same raw data.
- `benchmark_etl.py` creates the dataset `eval_scratch_etl` and deletes it again.
- Nothing is pushed or committed.

`work/` holds large intermediate files (exported events, Beam outputs, parquet frames) and is not shipped.
