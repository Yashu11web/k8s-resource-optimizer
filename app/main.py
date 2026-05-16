"""
FastAPI application – Kubernetes Resource Optimization API.

Endpoints
---------
GET  /healthz              liveness probe
GET  /metrics              Prometheus metrics
POST /optimize             analyse a list of workloads
POST /optimize/file        upload a JSON file of workloads
"""

import json
import logging
import time
from typing import Any

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import (
    Counter,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    multiprocess,
    REGISTRY,
)

from app.optimizer import WorkloadMetrics, analyze_all
from app.schemas import WorkloadInput, OptimizationResponse, HealthResponse

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
logger = logging.getLogger("k8s-optimizer")

# ── Prometheus metrics ────────────────────────────────────────────────────────
REQUEST_COUNT = Counter(
    "optimizer_requests_total",
    "Total number of /optimize requests",
    ["endpoint", "status"],
)
REQUEST_LATENCY = Histogram(
    "optimizer_request_duration_seconds",
    "Latency of /optimize requests",
    ["endpoint"],
)
WORKLOADS_ANALYZED = Counter(
    "optimizer_workloads_analyzed_total",
    "Total number of individual workloads analyzed",
)
OVERPROVISIONED_CPU = Counter(
    "optimizer_overprovisioned_cpu_total",
    "Workloads flagged as CPU overprovisioned",
)
OVERPROVISIONED_MEM = Counter(
    "optimizer_overprovisioned_memory_total",
    "Workloads flagged as memory overprovisioned",
)

# ── App ───────────────────────────────────────────────────────────────────────
VERSION = "1.0.0"

app = FastAPI(
    title="K8s Resource Optimizer",
    description=(
        "Analyses Kubernetes workload CPU and memory usage "
        "and recommends right-sized resource requests."
    ),
    version=VERSION,
)


# ── Middleware ────────────────────────────────────────────────────────────────
@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    duration = time.perf_counter() - start
    endpoint = request.url.path
    REQUEST_LATENCY.labels(endpoint=endpoint).observe(duration)
    REQUEST_COUNT.labels(endpoint=endpoint, status=response.status_code).inc()
    return response


# ── Helpers ───────────────────────────────────────────────────────────────────
def _to_metrics(item: WorkloadInput) -> WorkloadMetrics:
    return WorkloadMetrics(
        deployment=item.deployment,
        cpu_request=item.cpu_request,
        cpu_usage_avg=item.cpu_usage_avg,
        memory_request=item.memory_request,
        memory_usage_avg=item.memory_usage_avg,
    )


def _run_analysis(inputs: list[WorkloadInput]) -> list[dict[str, Any]]:
    metrics = [_to_metrics(i) for i in inputs]
    results = analyze_all(metrics)

    output = []
    for r in results:
        WORKLOADS_ANALYZED.inc()
        if r.cpu_status == "overprovisioned":
            OVERPROVISIONED_CPU.inc()
        if r.memory_status == "overprovisioned":
            OVERPROVISIONED_MEM.inc()
        output.append(OptimizationResponse(**r.__dict__).model_dump(exclude_none=False))

    logger.info("Analyzed %d workload(s)", len(results))
    return output


# ── Routes ────────────────────────────────────────────────────────────────────
@app.get("/healthz", response_model=HealthResponse, tags=["ops"])
def healthz():
    """Liveness / readiness probe."""
    return HealthResponse(status="ok", version=VERSION)


@app.get("/metrics", response_class=PlainTextResponse, tags=["ops"])
def metrics():
    """Prometheus metrics scrape endpoint."""
    return PlainTextResponse(
        generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST
    )


@app.post(
    "/optimize",
    response_model=list[OptimizationResponse],
    tags=["optimization"],
    summary="Analyse workload metrics and return recommendations",
)
def optimize(workloads: list[WorkloadInput]):
    """
    Accepts a JSON array of workload metrics and returns
    resource optimisation recommendations for overprovisioned workloads.
    """
    if not workloads:
        raise HTTPException(status_code=422, detail="Workload list must not be empty")
    return _run_analysis(workloads)


@app.post(
    "/optimize/file",
    response_model=list[OptimizationResponse],
    tags=["optimization"],
    summary="Upload a JSON file of workload metrics",
)
async def optimize_file(file: UploadFile = File(...)):
    """Upload a `.json` file containing an array of workload metrics."""
    if not file.filename.endswith(".json"):
        raise HTTPException(status_code=415, detail="Only .json files are accepted")

    raw = await file.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}") from exc

    if not isinstance(data, list):
        raise HTTPException(status_code=422, detail="JSON root must be an array")

    try:
        workloads = [WorkloadInput(**item) for item in data]
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return _run_analysis(workloads)
