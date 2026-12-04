#!/usr/bin/env bash
# Run the whole evaluation suite and render the figures.
#   bash evaluation/run_all.sh            # everything (~40 min, ~60 GiB scanned on BigQuery)
#   PY=/path/to/python bash evaluation/run_all.sh
# Needs: .env with GCP_PROJECT_ID (+ BQ_RAW_*), ADC login, apache-beam, pandas,
# streamlit, matplotlib, google-cloud-bigquery in the interpreter, dbt in .venv.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
cd "$HERE"
if [ -z "${PY:-}" ]; then
  for cand in "$REPO/build/replay92/venv-beam/bin/python" "$REPO/.venv/bin/python" python3; do
    if "$cand" -c "import apache_beam, streamlit, matplotlib" 2>/dev/null; then PY="$cand"; break; fi
  done
fi
: "${PY:?no interpreter with apache_beam + streamlit + matplotlib found; set PY=}"
# Corporate proxy (see AGENT.local.md); harmless when the bundle is absent.
if [ -f "$REPO/.venv/ca-bundle.pem" ]; then
  export REQUESTS_CA_BUNDLE="$REPO/.venv/ca-bundle.pem" SSL_CERT_FILE="$REPO/.venv/ca-bundle.pem" \
         GRPC_DEFAULT_SSL_ROOTS_FILE_PATH="$REPO/.venv/ca-bundle.pem"
fi
export DBT_SEND_ANONYMOUS_USAGE_STATS=false PYTHONUNBUFFERED=1
for step in test_pipeline_integrity test_data_cleaning benchmark_etl benchmark_queries \
            benchmark_scalability verify_business_kpis test_dashboard_usability; do
  echo "=================== $step"
  "$PY" "$step.py" 2>&1 | grep -v '^\[quota\]' | tee "work/$step.log"
done
"$PY" make_charts.py
echo "Results: $HERE/results  Figures: $HERE/figures  Report: $HERE/EVALUATION.md"
