"""Shared helpers for the evaluation suite.

Every evaluation script imports this module first. It

- puts the repository root on ``sys.path`` so ``src.*`` and ``scripts.*`` import;
- loads ``.env`` without overriding variables already exported in the shell;
- points Python and gRPC at the corporate CA bundle when ``.venv/ca-bundle.pem``
  exists (see AGENT.local.md; harmless elsewhere);
- wraps BigQuery queries with the project's dry-run guard
  (``src.extract.bigquery_usage.prepare_query``) and measures latency/bytes;
- writes JSON/CSV results under ``evaluation/results``.
"""

from __future__ import annotations

import csv
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
RESULTS_DIR = EVAL_DIR / "results"
FIGURES_DIR = EVAL_DIR / "figures"
FIXTURES_DIR = EVAL_DIR / "fixtures"
WORK_DIR = EVAL_DIR / "work"          # large intermediate files, not shipped
USAGE_LOG = RESULTS_DIR / "bigquery_usage.jsonl"
REPLAY92_DIR = REPO_ROOT / "build" / "replay92"

for _d in (RESULTS_DIR, FIGURES_DIR, FIXTURES_DIR, WORK_DIR):
    _d.mkdir(parents=True, exist_ok=True)

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_CA = REPO_ROOT / ".venv" / "ca-bundle.pem"
if _CA.exists():
    for _var in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH"):
        os.environ.setdefault(_var, str(_CA))

from src.extract.publisher import load_env_file  # noqa: E402

load_env_file(REPO_ROOT / ".env")

PROJECT = os.environ.get("GCP_PROJECT_ID", "")
RAW_PROJECT = (os.environ.get("BQ_RAW_PROJECT") or PROJECT).strip()
RAW_DATASET = (os.environ.get("BQ_RAW_DATASET") or "marketing_dss_raw").strip()
SOURCE_DATASET = os.environ.get(
    "BQ_SOURCE_DATASET", "bigquery-public-data.ga4_obfuscated_sample_ecommerce")

MIB = 1024 ** 2
GIB = 1024 ** 3
# The project's per-query guard. Warehouse/mart queries must stay below it.
PROJECT_GUARD_BYTES = int(os.environ.get("BQ_MAX_QUERY_BYTES", str(128 * MIB)))
# Evaluation-only ceiling, used for full-period integrity checks and the raw
# baseline queries. Every job is still dry-run first and logged.
EVAL_MAX_BYTES = int(os.environ.get("EVAL_MAX_QUERY_BYTES", str(2 * GIB)))

PERIOD_START = "2020-11-01"
PERIOD_END = "2021-01-31"
BENCH_DAY = "2020-12-18"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def python_for_beam() -> str:
    """Interpreter that has apache_beam (the current one when it imports)."""
    try:
        import apache_beam  # noqa: F401
        return sys.executable
    except ImportError:
        candidate = REPLAY92_DIR / "venv-beam" / "bin" / "python"
        if candidate.exists():
            return str(candidate)
        raise SystemExit("apache_beam is not installed; see evaluation/README.md")


def dbt_executable() -> str:
    for candidate in (REPO_ROOT / ".venv" / "bin" / "dbt", Path(sys.executable).parent / "dbt"):
        if candidate.exists():
            return str(candidate)
    return "dbt"


def environment_info() -> dict:
    info = {
        "recorded_at": now_iso(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
    }
    try:
        if platform.system() == "Darwin":
            info["cpu"] = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
            info["ram_gib"] = round(int(subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"], text=True)) / GIB, 1)
    except Exception:  # pragma: no cover - informational only
        pass
    for mod in ("apache_beam", "google.cloud.bigquery", "pandas", "streamlit"):
        try:
            m = __import__(mod, fromlist=["__version__"])
            info[mod] = getattr(m, "__version__", "?")
        except Exception:
            info[mod] = "not installed"
    return info


# --------------------------------------------------------------------------- #
# BigQuery
# --------------------------------------------------------------------------- #
_CLIENT = None


def client():
    global _CLIENT
    if _CLIENT is None:
        if not PROJECT:
            raise SystemExit("GCP_PROJECT_ID is empty; fill .env first")
        from google.cloud import bigquery
        _CLIENT = bigquery.Client(project=PROJECT)
    return _CLIENT


def _params(params):
    from google.cloud import bigquery
    out = []
    for name, typ, value in params or []:
        if isinstance(value, list):
            out.append(bigquery.ArrayQueryParameter(name, typ, value))
        else:
            out.append(bigquery.ScalarQueryParameter(name, typ, value))
    return out


def dry_run_bytes(sql: str, params=None) -> int:
    from google.cloud import bigquery
    cfg = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False,
                                  query_parameters=_params(params))
    return int(client().query(sql, job_config=cfg).total_bytes_processed or 0)


def query(sql: str, params=None, purpose: str = "evaluation",
          max_bytes: int = EVAL_MAX_BYTES, use_cache: bool = False):
    """Run ``sql`` behind the dry-run guard.

    Same guard as ``src.extract.bigquery_usage.prepare_query`` (dry-run, refuse
    above ``max_bytes``, ``maximum_bytes_billed`` on the real job), but the
    dry-run is timed separately so that ``latency_s`` is only submit -> last
    row, as a dashboard user would wait for it.

    Returns
    -------
    (pandas.DataFrame, dict)
        Result rows and job metrics (latency_s wall clock from submit to the
        last row, guard_s for the dry-run, server_ms from job start/end,
        bytes processed/billed).
    """
    from google.cloud import bigquery
    from src.extract.bigquery_usage import record_job

    qp = _params(params)
    t0 = time.perf_counter()
    dry = client().query(sql, job_config=bigquery.QueryJobConfig(
        dry_run=True, use_query_cache=False, query_parameters=qp))
    guard_s = time.perf_counter() - t0
    record_job(dry, f"{purpose}_dry_run", USAGE_LOG)
    estimate = int(dry.total_bytes_processed or 0)
    if estimate > max_bytes:
        raise ValueError(f"{purpose}: needs {estimate / MIB:.1f} MiB, above {max_bytes / MIB:.0f} MiB")
    t1 = time.perf_counter()
    job = client().query(sql, job_config=bigquery.QueryJobConfig(
        query_parameters=qp, maximum_bytes_billed=max_bytes, use_query_cache=use_cache))
    try:
        df = job.to_dataframe(create_bqstorage_client=False)
        latency = time.perf_counter() - t1
    finally:
        record_job(job, purpose, USAGE_LOG)
    server_ms = None
    if job.started and job.ended:
        server_ms = round((job.ended - job.started).total_seconds() * 1000)
    return df, {
        "latency_s": round(latency, 3),
        "guard_s": round(guard_s, 3),
        "server_ms": server_ms,
        "bytes_processed": int(job.total_bytes_processed or 0),
        "bytes_billed": int(job.total_bytes_billed or 0),
        "slot_ms": int(job.slot_millis or 0),
        "cache_hit": bool(job.cache_hit),
        "rows": len(df),
    }


def scalar(sql: str, params=None, purpose: str = "evaluation", max_bytes: int = EVAL_MAX_BYTES):
    df, _ = query(sql, params, purpose, max_bytes)
    return df.iloc[0, 0] if len(df) else None


def timed_runs(sql: str, params=None, purpose="benchmark", runs=3, max_bytes=EVAL_MAX_BYTES):
    """Execute ``runs`` times without cache; return median metrics and all latencies."""
    latencies, server, guards, metrics = [], [], [], None
    for _ in range(runs):
        _, m = query(sql, params, purpose, max_bytes, use_cache=False)
        latencies.append(m["latency_s"])
        guards.append(m["guard_s"])
        if m["server_ms"] is not None:
            server.append(m["server_ms"])
        metrics = m
    metrics = dict(metrics)
    metrics["latency_s_runs"] = latencies
    metrics["latency_s_median"] = round(statistics.median(latencies), 3)
    metrics["server_ms_median"] = round(statistics.median(server)) if server else None
    metrics["guard_s_median"] = round(statistics.median(guards), 3)
    return metrics


def table_metadata(dataset: str, project: str | None = None) -> list[dict]:
    """Row count and size of every table in a dataset (metadata, ~free)."""
    project = project or PROJECT
    df, _ = query(f"SELECT table_id, row_count, size_bytes, type "
                  f"FROM `{project}.{dataset}.__TABLES__` ORDER BY table_id",
                  purpose="eval_metadata", max_bytes=PROJECT_GUARD_BYTES)
    return df.to_dict("records")


# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #
def _default(o):
    try:
        import numpy as np
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        if isinstance(o, np.bool_):
            return bool(o)
    except ImportError:
        pass
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


def save_json(name: str, obj) -> Path:
    path = RESULTS_DIR / f"{name}.json"
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=_default) + "\n",
                    encoding="utf-8")
    print(f"[saved] {path.relative_to(REPO_ROOT)}")
    return path


def save_csv(name: str, rows: list[dict]) -> Path:
    path = RESULTS_DIR / f"{name}.csv"
    if rows:
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    print(f"[saved] {path.relative_to(REPO_ROOT)}")
    return path


def status(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def md_table(rows: list[dict], columns: list[str] | None = None) -> str:
    if not rows:
        return "_(no rows)_"
    columns = columns or list(rows[0].keys())
    out = ["| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(r.get(c, "")) for c in columns) + " |")
    return "\n".join(out)


def run_pytest(paths: list[str], name: str) -> dict:
    """Run existing pytest files, return pass/fail counts (reuse of tests/)."""
    junit = WORK_DIR / f"pytest_{name}.xml"
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"--junitxml={junit}", *paths],
        cwd=REPO_ROOT, capture_output=True, text=True)
    elapsed = round(time.perf_counter() - t0, 2)
    import xml.etree.ElementTree as ET
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    if junit.exists():
        root = ET.parse(junit).getroot()
        suites = [root] if root.tag == "testsuite" else list(root)
        for s in suites:
            for k in counts:
                counts[k] += int(s.get(k, 0))
    counts["passed"] = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    counts["elapsed_s"] = elapsed
    counts["files"] = paths
    counts["status"] = status(proc.returncode == 0)
    if proc.returncode != 0:
        counts["tail"] = proc.stdout[-2000:]
    return counts


# --------------------------------------------------------------------------- #
# Dashboard data (same loader and SQL as the Streamlit app)
# --------------------------------------------------------------------------- #
def dashboard_settings(source: str = "bigquery"):
    from src.dashboard.config import Settings
    return Settings(data_source=source, project_id=PROJECT, alert_threshold=0.2,
                    max_query_bytes=PROJECT_GUARD_BYTES, usage_log=USAGE_LOG)


def dashboard_frames(force: bool = False):
    """Return (sessions, products, info). Loaded from BigQuery once, then cached
    under work/ so later scripts reuse the same snapshot. ``info`` holds the
    cold-load timings measured when the frames were actually fetched."""
    import pandas as pd
    from src.dashboard.data import load_products, load_sessions

    s_path, p_path = WORK_DIR / "sessions.parquet", WORK_DIR / "products.parquet"
    info_path = WORK_DIR / "frames_info.json"
    if not force and s_path.exists() and p_path.exists() and info_path.exists():
        return pd.read_parquet(s_path), pd.read_parquet(p_path), json.loads(info_path.read_text())
    settings = dashboard_settings()
    t0 = time.perf_counter()
    sessions = load_sessions(settings)
    t1 = time.perf_counter()
    products = load_products(settings)
    t2 = time.perf_counter()
    info = {"sessions_rows": len(sessions), "products_rows": len(products),
            "sessions_load_s": round(t1 - t0, 2), "products_load_s": round(t2 - t1, 2),
            "sessions_mem_mib": round(sessions.memory_usage(deep=True).sum() / MIB, 1),
            "products_mem_mib": round(products.memory_usage(deep=True).sum() / MIB, 1),
            "loaded_at": now_iso()}
    sessions.to_parquet(s_path)
    products.to_parquet(p_path)
    info_path.write_text(json.dumps(info, indent=2))
    return sessions, products, info


def median_time(fn, repeats: int = 5) -> float:
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return round(statistics.median(times) * 1000, 1)   # milliseconds
