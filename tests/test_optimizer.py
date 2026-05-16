"""
Unit tests for the K8s Resource Optimizer.

Run with:
    pytest tests/ -v
"""

import json
import pytest
from fastapi.testclient import TestClient

from app.optimizer import (
    WorkloadMetrics,
    analyze,
    analyze_all,
    CPU_SAFETY_BUFFER,
    MEM_SAFETY_BUFFER,
    MIN_CPU_MILLICORES,
    MIN_MEMORY_MB,
)
from app.schemas import WorkloadInput
from app.main import app

client = TestClient(app)


# ═══════════════════════════════════════════════════════════════════════════════
# Helper
# ═══════════════════════════════════════════════════════════════════════════════

def make_metrics(**kwargs) -> WorkloadMetrics:
    defaults = dict(
        deployment="test-svc",
        cpu_request=1000,
        cpu_usage_avg=100,
        memory_request=2048,
        memory_usage_avg=200,
    )
    defaults.update(kwargs)
    return WorkloadMetrics(**defaults)


# ═══════════════════════════════════════════════════════════════════════════════
# optimizer.py
# ═══════════════════════════════════════════════════════════════════════════════

class TestAnalyzeOverprovisioned:
    def test_cpu_flagged_when_usage_below_threshold(self):
        m = make_metrics(cpu_request=1000, cpu_usage_avg=100)  # 10%
        r = analyze(m)
        assert r.cpu_status == "overprovisioned"
        assert r.recommended_cpu is not None

    def test_memory_flagged_when_usage_below_threshold(self):
        m = make_metrics(memory_request=2048, memory_usage_avg=100)  # ~5%
        r = analyze(m)
        assert r.memory_status == "overprovisioned"
        assert r.recommended_memory is not None

    def test_recommended_cpu_applies_safety_buffer(self):
        avg = 100
        m = make_metrics(cpu_request=1000, cpu_usage_avg=avg)
        r = analyze(m)
        expected = max(round(avg * CPU_SAFETY_BUFFER), MIN_CPU_MILLICORES)
        assert r.recommended_cpu == expected

    def test_recommended_memory_applies_safety_buffer(self):
        avg = 200
        m = make_metrics(memory_request=2048, memory_usage_avg=avg)
        r = analyze(m)
        expected = max(round(avg * MEM_SAFETY_BUFFER), MIN_MEMORY_MB)
        assert r.recommended_memory == expected

    def test_savings_pct_is_positive(self):
        m = make_metrics(cpu_request=1000, cpu_usage_avg=100)
        r = analyze(m)
        assert r.savings_cpu_pct is not None and r.savings_cpu_pct > 0


class TestAnalyzeUnderprovisioned:
    def test_cpu_flagged_when_usage_above_threshold(self):
        m = make_metrics(cpu_request=500, cpu_usage_avg=480)  # 96%
        r = analyze(m)
        assert r.cpu_status == "underprovisioned"
        assert r.recommended_cpu is None  # we don't auto-increase

    def test_memory_flagged_when_usage_above_threshold(self):
        m = make_metrics(memory_request=1024, memory_usage_avg=980)  # 95.7%
        r = analyze(m)
        assert r.memory_status == "underprovisioned"
        assert r.recommended_memory is None

    def test_reason_mentions_risk(self):
        m = make_metrics(cpu_request=500, cpu_usage_avg=480)
        r = analyze(m)
        assert "throttling" in r.reason.lower() or "risk" in r.reason.lower()


class TestAnalyzeOk:
    def test_cpu_ok_when_usage_in_range(self):
        m = make_metrics(cpu_request=1000, cpu_usage_avg=650)  # 65%
        r = analyze(m)
        assert r.cpu_status == "ok"
        assert r.recommended_cpu is None

    def test_memory_ok_when_usage_in_range(self):
        m = make_metrics(memory_request=2048, memory_usage_avg=1300)  # 63%
        r = analyze(m)
        assert r.memory_status == "ok"
        assert r.recommended_memory is None


class TestMinimumFloors:
    def test_cpu_never_below_minimum(self):
        m = make_metrics(cpu_request=1000, cpu_usage_avg=1)
        r = analyze(m)
        assert r.recommended_cpu >= MIN_CPU_MILLICORES

    def test_memory_never_below_minimum(self):
        m = make_metrics(memory_request=2048, memory_usage_avg=1)
        r = analyze(m)
        assert r.recommended_memory >= MIN_MEMORY_MB


class TestAnalyzeAll:
    def test_returns_result_for_every_workload(self):
        workloads = [
            make_metrics(deployment="a", cpu_usage_avg=100),
            make_metrics(deployment="b", cpu_usage_avg=600),
            make_metrics(deployment="c", cpu_usage_avg=950),
        ]
        results = analyze_all(workloads)
        assert len(results) == 3
        assert [r.deployment for r in results] == ["a", "b", "c"]

    def test_empty_list_returns_empty(self):
        assert analyze_all([]) == []


# ═══════════════════════════════════════════════════════════════════════════════
# schemas.py
# ═══════════════════════════════════════════════════════════════════════════════

class TestWorkloadInputValidation:
    def test_valid_input_passes(self):
        w = WorkloadInput(
            deployment="api",
            cpu_request=1000,
            cpu_usage_avg=200,
            memory_request=2048,
            memory_usage_avg=512,
        )
        assert w.deployment == "api"

    def test_blank_deployment_raises(self):
        with pytest.raises(Exception):
            WorkloadInput(
                deployment="   ",
                cpu_request=1000,
                cpu_usage_avg=200,
                memory_request=2048,
                memory_usage_avg=512,
            )

    def test_zero_cpu_request_raises(self):
        with pytest.raises(Exception):
            WorkloadInput(
                deployment="svc",
                cpu_request=0,
                cpu_usage_avg=100,
                memory_request=1024,
                memory_usage_avg=200,
            )

    def test_negative_usage_raises(self):
        with pytest.raises(Exception):
            WorkloadInput(
                deployment="svc",
                cpu_request=500,
                cpu_usage_avg=-1,
                memory_request=1024,
                memory_usage_avg=200,
            )

    def test_absurd_usage_ratio_raises(self):
        with pytest.raises(Exception):
            WorkloadInput(
                deployment="svc",
                cpu_request=100,
                cpu_usage_avg=500,   # 5× — suspicious
                memory_request=1024,
                memory_usage_avg=200,
            )


# ═══════════════════════════════════════════════════════════════════════════════
# API – /optimize
# ═══════════════════════════════════════════════════════════════════════════════

SAMPLE_PAYLOAD = [
    {
        "deployment": "api-service",
        "cpu_request": 1000,
        "cpu_usage_avg": 180,
        "memory_request": 2048,
        "memory_usage_avg": 700,
    },
    {
        "deployment": "worker-service",
        "cpu_request": 500,
        "cpu_usage_avg": 450,
        "memory_request": 1024,
        "memory_usage_avg": 900,
    },
]


class TestOptimizeEndpoint:
    def test_returns_200_with_valid_payload(self):
        resp = client.post("/optimize", json=SAMPLE_PAYLOAD)
        assert resp.status_code == 200

    def test_response_length_matches_input(self):
        resp = client.post("/optimize", json=SAMPLE_PAYLOAD)
        assert len(resp.json()) == len(SAMPLE_PAYLOAD)

    def test_overprovisioned_workload_has_recommendation(self):
        resp = client.post("/optimize", json=SAMPLE_PAYLOAD)
        api = next(r for r in resp.json() if r["deployment"] == "api-service")
        assert api["recommended_cpu"] is not None
        assert api["cpu_status"] == "overprovisioned"

    def test_underprovisioned_worker_no_cpu_recommendation(self):
        resp = client.post("/optimize", json=SAMPLE_PAYLOAD)
        worker = next(r for r in resp.json() if r["deployment"] == "worker-service")
        assert worker["recommended_cpu"] is None
        assert worker["cpu_status"] == "underprovisioned"

    def test_empty_list_returns_422(self):
        resp = client.post("/optimize", json=[])
        assert resp.status_code == 422

    def test_missing_field_returns_422(self):
        resp = client.post("/optimize", json=[{"deployment": "svc"}])
        assert resp.status_code == 422

    def test_non_array_returns_422(self):
        resp = client.post("/optimize", json={"deployment": "svc"})
        assert resp.status_code == 422


class TestFileUploadEndpoint:
    def test_valid_json_file_returns_200(self):
        content = json.dumps(SAMPLE_PAYLOAD).encode()
        resp = client.post(
            "/optimize/file",
            files={"file": ("metrics.json", content, "application/json")},
        )
        assert resp.status_code == 200

    def test_non_json_file_returns_415(self):
        resp = client.post(
            "/optimize/file",
            files={"file": ("metrics.csv", b"a,b,c", "text/csv")},
        )
        assert resp.status_code == 415

    def test_invalid_json_returns_400(self):
        resp = client.post(
            "/optimize/file",
            files={"file": ("bad.json", b"NOT JSON", "application/json")},
        )
        assert resp.status_code == 400


class TestHealthEndpoint:
    def test_healthz_returns_ok(self):
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_healthz_returns_version(self):
        resp = client.get("/healthz")
        assert "version" in resp.json()


class TestMetricsEndpoint:
    def test_metrics_returns_prometheus_format(self):
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "optimizer_requests_total" in resp.text
