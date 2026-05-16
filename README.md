# K8s Resource Optimizer

A lightweight REST API (and CLI tool) that analyses Kubernetes workload CPU and memory metrics and recommends right-sized resource requests — avoiding both overprovisioning waste and underprovisioning risk.

---

## Table of Contents

- [How It Works](#how-it-works)
- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Running the API](#running-the-api)
- [CLI Usage](#cli-usage)
- [Docker](#docker)
- [Kubernetes Deployment](#kubernetes-deployment)
- [Running Tests](#running-tests)
- [API Reference](#api-reference)
- [Configuration](#configuration)
- [Assumptions & Design Decisions](#assumptions--design-decisions)
- [Extending to Real Clusters at Scale](#extending-to-real-clusters-at-scale)

---

## How It Works

```
Input JSON  →  Validate  →  Analyze  →  Recommend  →  Output JSON
```

### Recommendation Logic

| Condition | CPU/Mem ratio | Action |
|---|---|---|
| **Overprovisioned** | usage < 50% of request | Recommend `avg × safety_buffer` (floor-capped) |
| **Underprovisioned** | usage > 90% of request | Flag risk, no auto-increase |
| **OK** | 50–90% | No change |

Safety buffers prevent aggressive downsizing:
- **CPU**: recommended = `avg_usage × 1.60` (60% headroom for spikes)
- **Memory**: recommended = `avg_usage × 1.50` (50% headroom to avoid OOM kills)

Minimum floors: `50m` CPU, `64MB` memory — we never recommend below these.

---

## Project Structure

```
k8s-optimizer/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI app, routes, Prometheus middleware
│   ├── optimizer.py     # Core analysis engine (pure functions)
│   └── schemas.py       # Pydantic v2 request/response models
├── tests/
│   └── test_optimizer.py
├── k8s/
│   └── deployment.yaml  # Namespace, Deployment, Service, HPA
├── cli.py               # CLI entrypoint
├── sample_input.json
├── requirements.txt
├── Dockerfile
└── README.md
```

---

## Quick Start

### Prerequisites
- Python 3.12+
- pip

### Install

```bash
git clone <your-repo-url>
cd k8s-optimizer

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

---

## Running the API

```bash
uvicorn app.main:app --reload --port 8080
```

Interactive docs: http://localhost:8080/docs  
Redoc: http://localhost:8080/redoc

### Example Request

```bash
curl -X POST http://localhost:8080/optimize \
  -H "Content-Type: application/json" \
  -d @sample_input.json | python -m json.tool
```

### Example Response

```json
[
  {
    "deployment": "api-service",
    "recommended_cpu": 108,
    "recommended_memory": 1050,
    "cpu_status": "overprovisioned",
    "memory_status": "overprovisioned",
    "reason": "CPU usage is only 18% of request (180m / 1000m); recommend 108m (saves ~89.2%) | Memory usage is only 34% of request (700MB / 2048MB); recommend 1050MB (saves ~48.7%)",
    "savings_cpu_pct": 89.2,
    "savings_memory_pct": 48.7
  },
  {
    "deployment": "worker-service",
    "recommended_cpu": null,
    "recommended_memory": null,
    "cpu_status": "underprovisioned",
    "memory_status": "underprovisioned",
    "reason": "CPU usage is 90% of request — risk of throttling; consider increasing CPU request | Memory usage is 88% of request — OOM risk; consider increasing memory request",
    "savings_cpu_pct": null,
    "savings_memory_pct": null
  }
]
```

---

## CLI Usage

```bash
# Analyse a file, print to stdout
python cli.py sample_input.json

# Write results to a file
python cli.py sample_input.json --output results.json

# Only show workloads with at least one recommendation
python cli.py sample_input.json --only-flagged

# Pipe from stdin
cat sample_input.json | python cli.py -
```

---

## Docker

### Build

```bash
docker build -t k8s-optimizer:1.0.0 .
```

### Run

```bash
docker run -p 8080:8080 k8s-optimizer:1.0.0
```

### CLI via Docker

```bash
docker run --rm -v $(pwd)/sample_input.json:/data/input.json \
  k8s-optimizer:1.0.0 python cli.py /data/input.json
```

---

## Kubernetes Deployment

```bash
kubectl apply -f k8s/deployment.yaml

# Check rollout
kubectl rollout status deployment/k8s-optimizer -n k8s-optimizer

# Port-forward for local testing
kubectl port-forward svc/k8s-optimizer 8080:80 -n k8s-optimizer
```

The manifest includes:
- **Namespace** isolation
- **ConfigMap** for tuneable thresholds
- **Deployment** with liveness/readiness probes, resource limits, non-root user
- **Service** (ClusterIP)
- **HPA** (2–6 replicas, target 70% CPU)
- **Prometheus scrape annotations**

---

## Running Tests

```bash
pytest tests/ -v
```

Expected output: all tests pass across optimizer logic, schema validation, API endpoints, file upload, health, and metrics.

---

## API Reference

| Method | Path | Description |
|---|---|---|
| `GET` | `/healthz` | Liveness/readiness probe |
| `GET` | `/metrics` | Prometheus metrics |
| `POST` | `/optimize` | Analyse JSON array of workloads |
| `POST` | `/optimize/file` | Upload a `.json` metrics file |

Full interactive docs available at `/docs` when the server is running.

---

## Configuration

Thresholds are defined as constants in `app/optimizer.py` and can be overridden via environment variables or a ConfigMap in Kubernetes:

| Variable | Default | Description |
|---|---|---|
| `OVERPROVISION_CPU_THRESHOLD` | `0.50` | Flag CPU if usage < this fraction of request |
| `OVERPROVISION_MEM_THRESHOLD` | `0.50` | Flag memory if usage < this fraction of request |
| `UNDERPROVISION_CPU_THRESHOLD` | `0.90` | Flag CPU if usage > this fraction of request |
| `UNDERPROVISION_MEM_THRESHOLD` | `0.90` | Flag memory if usage > this fraction of request |
| `CPU_SAFETY_BUFFER` | `1.60` | Multiplier on avg usage for CPU recommendation |
| `MEM_SAFETY_BUFFER` | `1.50` | Multiplier on avg usage for memory recommendation |
| `MIN_CPU_MILLICORES` | `50` | Floor for any CPU recommendation |
| `MIN_MEMORY_MB` | `64` | Floor for any memory recommendation |

---

## Assumptions & Design Decisions

1. **Input units**: CPU in millicores (m), memory in MB — as is standard in Kubernetes manifests.
2. **Average usage only**: The input provides `*_usage_avg`. In production, p95/p99 would be better; we compensate with safety buffers.
3. **No auto-increase for underprovisioned**: Automatically raising requests could break scheduling and budgets. We flag the risk and let operators decide.
4. **Safety buffers over exact ratios**: A spike-unaware recommendation (e.g. `new = avg * 1.1`) would cause frequent OOM kills or CPU throttling. The 50–60% headroom accounts for typical burst patterns.
5. **Input sanity check**: We reject `usage > 3× request` as suspicious data rather than silently processing it.
6. **Stateless API**: Each request is fully self-contained. No database, no persistent state — easy to scale horizontally.

---

## Extending to Real Clusters at Scale

### 1. Metrics Collection
Replace static JSON input with live data from:
- **Kubernetes Metrics Server** → `kubectl top pods` equivalent via the `metrics.k8s.io` API
- **Prometheus + kube-state-metrics** → richer historical data, percentile-based analysis (p95 CPU, p99 memory)
- **VPA (Vertical Pod Autoscaler)** in recommendation mode → can be a data source or a peer system

### 2. Kubernetes API Integration
Use the official Python client (`kubernetes` library) to:
- Watch Deployment/StatefulSet objects via informers
- Read current resource requests/limits
- Apply recommendations as patches automatically (or via admission webhooks)

### 3. Percentile-Based Recommendations
Average usage is a weak signal. A production system should use:
- **p95 CPU** for the safety ceiling (avoids throttling during bursts)
- **p99 memory** for OOM risk assessment
- Rolling windows (7d, 30d) to capture periodic spikes

### 4. Multi-Cluster Support
- Deploy the optimizer as a central service that federates metrics from multiple clusters via **Thanos** or **Victoria Metrics**
- Use cluster labels in the response schema to route recommendations

### 5. Automated Application
- Integrate as a **Kubernetes Admission Webhook** (MutatingAdmissionWebhook) to intercept Deployment creates/updates
- Or run as a **CronJob** that proposes changes as GitHub PRs to Helm values files

### 6. Reliability
- Add persistent storage (PostgreSQL) for historical recommendation tracking and audit logs
- Use a message queue (Kafka / NATS) for async analysis of large cluster workloads
- Add rate limiting and authentication (API key / mTLS) for multi-tenant use
