"""
Pydantic v2 schemas for request validation and response serialisation.
"""

from typing import Optional
from pydantic import BaseModel, Field, field_validator, model_validator


class WorkloadInput(BaseModel):
    deployment: str = Field(..., min_length=1, description="Deployment name")
    cpu_request: int = Field(..., gt=0, description="CPU request in millicores")
    cpu_usage_avg: int = Field(..., ge=0, description="Average CPU usage in millicores")
    memory_request: int = Field(..., gt=0, description="Memory request in MB")
    memory_usage_avg: int = Field(..., ge=0, description="Average memory usage in MB")

    @field_validator("deployment")
    @classmethod
    def deployment_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("deployment name must not be blank")
        return v.strip()

    @model_validator(mode="after")
    def usage_not_exceed_absurd_multiplier(self) -> "WorkloadInput":
        """Warn-style guard: usage > 3× request is suspicious data."""
        if self.cpu_usage_avg > self.cpu_request * 3:
            raise ValueError(
                f"cpu_usage_avg ({self.cpu_usage_avg}) is more than 3× "
                f"cpu_request ({self.cpu_request}) — looks like bad data"
            )
        if self.memory_usage_avg > self.memory_request * 3:
            raise ValueError(
                f"memory_usage_avg ({self.memory_usage_avg}) is more than 3× "
                f"memory_request ({self.memory_request}) — looks like bad data"
            )
        return self


class OptimizationResponse(BaseModel):
    deployment: str
    recommended_cpu: Optional[int] = Field(None, description="Recommended CPU in millicores")
    recommended_memory: Optional[int] = Field(None, description="Recommended memory in MB")
    cpu_status: str = Field(..., description="overprovisioned | underprovisioned | ok")
    memory_status: str
    reason: str
    savings_cpu_pct: Optional[float] = Field(None, description="Estimated CPU savings %")
    savings_memory_pct: Optional[float] = Field(None, description="Estimated memory savings %")


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
