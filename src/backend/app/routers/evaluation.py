"""Evaluation API endpoints: Record and retrieve AI quality metrics."""

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional

from app.dependencies import current_user
from app.services import evaluation

router = APIRouter(prefix="/api/eval", tags=["evaluation"])


# Request Models
class RecordMetricRequest(BaseModel):
    """Record a single evaluation metric."""
    
    run_id: str = Field(..., description="Collections run ID being evaluated")
    metric_type: str = Field(
        ...,
        description="Type of metric: signal_accuracy, draft_quality, hallucination_score, collections_effectiveness",
    )
    score: float = Field(
        ...,
        ge=0,
        le=1,
        description="Score (0-1 scale, or 1-5 for draft_quality)",
    )
    signal_id: Optional[str] = Field(None, description="Signal ID if evaluating signal_accuracy")
    draft_id: Optional[str] = Field(None, description="Draft ID if evaluating draft_quality")
    feedback_text: Optional[str] = Field(None, description="Reviewer's comments")
    model_version: Optional[str] = Field(None, description="Which model version generated this")


class RecordModelVersionRequest(BaseModel):
    """Record a new model version for A/B testing."""
    
    model_name: str = Field(..., description="e.g., 'gpt-4-turbo-v2'")
    deployment_date: str = Field(..., description="ISO format date")
    status: str = Field(..., description="canary, active, deprecated, or rollback")
    prompt_template: Optional[str] = Field(None, description="Full prompt text")
    config: Optional[dict] = Field(None, description="Model config (temperature, etc.)")
    metadata: Optional[dict] = Field(None, description="Additional metadata")


# Endpoints
@router.post("/metric")
async def record_metric(
    request: RecordMetricRequest,
    user: dict = Depends(current_user),
) -> dict:
    """Record an evaluation metric for an AI-generated result.
    
    Used to track signal accuracy, draft quality, hallucinations, and collections effectiveness.
    """
    try:
        result = evaluation.record_metric(
            user_id=user["id"],
            run_id=request.run_id,
            metric_type=request.metric_type,
            score=request.score,
            signal_id=request.signal_id,
            draft_id=request.draft_id,
            feedback_text=request.feedback_text,
            reviewer_id=user["id"],
            model_version=request.model_version,
        )
        return {"status": "recorded", "metric": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/metrics/{metric_type}/summary")
async def get_metric_summary(
    metric_type: str,
    days_back: int = 30,
    user: dict = Depends(current_user),
) -> dict:
    """Get summary statistics for a metric type.
    
    Returns:
    - count: Number of human reviews
    - average_score: Mean score
    - trend: "improving", "degrading", or "stable"
    - by_model: Breakdown by model version
    """
    try:
        summary = evaluation.get_metrics_summary(metric_type, days_back=days_back)
        return {"metric_type": metric_type, "summary": summary}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/baseline/{metric_type}")
async def get_quality_baseline(
    metric_type: str,
    user: dict = Depends(current_user),
) -> dict:
    """Check if AI quality meets production baseline.
    
    Returns:
    - ready_for_production: Boolean
    - average_score: Current average
    - threshold: Required threshold
    - trend: Quality trend
    """
    try:
        baseline = evaluation.get_quality_baseline(metric_type)
        return baseline
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/model-version")
async def record_model_version(
    request: RecordModelVersionRequest,
    user: dict = Depends(current_user),
) -> dict:
    """Record a new model version for versioning and A/B testing."""
    try:
        result = evaluation.record_model_version(
            model_name=request.model_name,
            deployment_date=request.deployment_date,
            status=request.status,
            created_by=user["id"],
            prompt_template=request.prompt_template,
            config=request.config,
            metadata=request.metadata,
        )
        return {"status": "recorded", "model_version": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/model-version/active")
async def get_active_model(
    user: dict = Depends(current_user),
) -> dict:
    """Get the currently active model version."""
    model = evaluation.get_active_model_version()
    if not model:
        raise HTTPException(status_code=404, detail="No active model version found")
    return {"model_version": model}


@router.get("/compare/{model_id_1}/{model_id_2}")
async def compare_models(
    model_id_1: str,
    model_id_2: str,
    metric_type: str = "draft_quality",
    user: dict = Depends(current_user),
) -> dict:
    """Compare quality metrics between two model versions for A/B testing."""
    try:
        comparison = evaluation.compare_model_versions(model_id_1, model_id_2, metric_type)
        return {"comparison": comparison}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/health")
async def health_check() -> dict:
    """Check evaluation framework health."""
    return {
        "status": "healthy",
        "metric_types": list(evaluation.METRIC_TYPES.keys()),
        "description": "AI Evaluation Framework for FinPilot Collect",
    }
