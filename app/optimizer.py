"""
Core Kubernetes resource optimization engine.

Recommendation logic:
- Overprovisioned: usage < 50% of request → recommend with safety buffer
- Underprovisioned: usage > 90% of request → flag but don't downsize
- Otherwise: keep as-is
"""

from dataclasses import dataclass
from typing import Optional

# ── Tuneable constants ────────────────────────────────────────────────────────
OVERPROVISION_CPU_THRESHOLD = 0.50      # flag if avg usage < 50% of request
OVERPROVISION_MEM_THRESHOLD = 0.50
UNDERPROVISION_CPU_THRESHOLD = 0.90     # flag if avg usage > 90% of request
UNDERPROVISION_MEM_THRESHOLD = 0.90

CPU_SAFETY_BUFFER = 0.60               # recommended = avg * 1.60  (60% headroom)
MEM_SAFETY_BUFFER = 1.50               # recommended = avg * 1.50  (50% headroom)

MIN_CPU_MILLICORES = 50                # never recommend below this
MIN_MEMORY_MB = 64                     # never recommend below this
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class WorkloadMetrics:
    deployment: str
    cpu_request: int        # millicores
    cpu_usage_avg: int      # millicores
    memory_request: int     # MB
    memory_usage_avg: int   # MB


@dataclass
class OptimizationResult:
    deployment: str
    recommended_cpu: Optional[int]
    recommended_memory: Optional[int]
    cpu_status: str         # "overprovisioned" | "underprovisioned" | "ok"
    memory_status: str
    reason: str
    savings_cpu_pct: Optional[float]
    savings_memory_pct: Optional[float]


def _pct(usage: int, request: int) -> float:
    """Usage as a fraction of request. Guards against divide-by-zero."""
    return usage / request if request > 0 else 1.0


def _cpu_status(ratio: float) -> str:
    if ratio < OVERPROVISION_CPU_THRESHOLD:
        return "overprovisioned"
    if ratio > UNDERPROVISION_CPU_THRESHOLD:
        return "underprovisioned"
    return "ok"


def _mem_status(ratio: float) -> str:
    if ratio < OVERPROVISION_MEM_THRESHOLD:
        return "overprovisioned"
    if ratio > UNDERPROVISION_MEM_THRESHOLD:
        return "underprovisioned"
    return "ok"


def _savings_pct(current: int, recommended: int) -> float:
    """Percentage reduction (positive = savings, negative = increase)."""
    return round((1 - recommended / current) * 100, 1) if current > 0 else 0.0


def analyze(metrics: WorkloadMetrics) -> OptimizationResult:
    """
    Analyse a single workload and return an OptimizationResult.

    Recommendation strategy
    -----------------------
    CPU  overprovisioned → ceil(avg * CPU_SAFETY_BUFFER), min MIN_CPU_MILLICORES
    MEM  overprovisioned → ceil(avg * MEM_SAFETY_BUFFER), min MIN_MEMORY_MB
    Underprovisioned     → keep current request (caller should scale up manually)
    OK                   → no change recommended
    """
    cpu_ratio = _pct(metrics.cpu_usage_avg, metrics.cpu_request)
    mem_ratio = _pct(metrics.memory_usage_avg, metrics.memory_request)

    cpu_st = _cpu_status(cpu_ratio)
    mem_st = _mem_status(mem_ratio)

    reasons = []
    rec_cpu: Optional[int] = None
    rec_mem: Optional[int] = None
    savings_cpu: Optional[float] = None
    savings_mem: Optional[float] = None

    # ── CPU recommendation ────────────────────────────────────────────────────
    if cpu_st == "overprovisioned":
        rec_cpu = max(
            round(metrics.cpu_usage_avg * CPU_SAFETY_BUFFER),
            MIN_CPU_MILLICORES,
        )
        savings_cpu = _savings_pct(metrics.cpu_request, rec_cpu)
        reasons.append(
            f"CPU usage is only {cpu_ratio:.0%} of request "
            f"({metrics.cpu_usage_avg}m / {metrics.cpu_request}m); "
            f"recommend {rec_cpu}m (saves ~{savings_cpu}%)"
        )
    elif cpu_st == "underprovisioned":
        reasons.append(
            f"CPU usage is {cpu_ratio:.0%} of request — risk of throttling; "
            "consider increasing CPU request"
        )
    else:
        reasons.append("CPU utilisation within acceptable range")

    # ── Memory recommendation ────────────────────────────────────────────────
    if mem_st == "overprovisioned":
        rec_mem = max(
            round(metrics.memory_usage_avg * MEM_SAFETY_BUFFER),
            MIN_MEMORY_MB,
        )
        savings_mem = _savings_pct(metrics.memory_request, rec_mem)
        reasons.append(
            f"Memory usage is only {mem_ratio:.0%} of request "
            f"({metrics.memory_usage_avg}MB / {metrics.memory_request}MB); "
            f"recommend {rec_mem}MB (saves ~{savings_mem}%)"
        )
    elif mem_st == "underprovisioned":
        reasons.append(
            f"Memory usage is {mem_ratio:.0%} of request — OOM risk; "
            "consider increasing memory request"
        )
    else:
        reasons.append("Memory utilisation within acceptable range")

    return OptimizationResult(
        deployment=metrics.deployment,
        recommended_cpu=rec_cpu,
        recommended_memory=rec_mem,
        cpu_status=cpu_st,
        memory_status=mem_st,
        reason=" | ".join(reasons),
        savings_cpu_pct=savings_cpu,
        savings_memory_pct=savings_mem,
    )


def analyze_all(workloads: list[WorkloadMetrics]) -> list[OptimizationResult]:
    return [analyze(w) for w in workloads]
