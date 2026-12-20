"""AI Evaluation Framework: Measure and track AI quality metrics.

Enables:
- Signal accuracy measurement (did LLM classify correctly?)
- Draft quality assessment (would you send this draft?)
- Hallucination detection (did LLM invent facts?)
- Collections effectiveness (did draft lead to payment?)
- Model versioning and A/B testing
"""

import json
import uuid
from datetime import datetime, UTC
from decimal import Decimal
from typing import Optional

from app.services import store


# Metric type definitions
METRIC_TYPES = {
    "signal_accuracy": {
        "description": "Did LLM classify email signal correctly?",
        "range": (0, 1),
        "scale": "binary (0=wrong, 1=correct) or continuous",
        "examples": [
            "LLM said 'payment_advice' but email was 'dispute' (accuracy=0)",
            "LLM said 'payment_claim' and email confirmed payment (accuracy=1)",
        ],
    },
    "draft_quality": {
        "description": "Would you send this draft email?",
        "range": (1, 5),
        "scale": "1=never, 2=reluctant, 3=ok, 4=good, 5=excellent",
        "examples": [
            "1 = Draft is rude or threatening",
            "3 = Draft is acceptable, standard template",
            "5 = Draft is personalized and professional",
        ],
    },
    "hallucination_score": {
        "description": "Did draft reference facts not in email/invoice?",
        "range": (0, 1),
        "scale": "0=no hallucinations, 1=severe hallucinations",
        "examples": [
            "0 = Draft only mentions invoices from actual list",
            "0.5 = Draft mentions one invoice that doesn't exist",
            "1 = Draft invents customer details or amounts",
        ],
    },
    "collections_effectiveness": {
        "description": "Did draft action lead to payment?",
        "range": (0, 1),
        "scale": "binary (0=no payment, 1=payment received)",
        "examples": [
            "0 = Sent draft, customer ignored it",
            "1 = Sent draft, customer paid within 7 days",
        ],
    },
}


def record_metric(
    user_id: str,
    run_id: str,
    metric_type: str,
    score: float,
    *,
    signal_id: Optional[str] = None,
    draft_id: Optional[str] = None,
    feedback_text: Optional[str] = None,
    reviewer_id: Optional[str] = None,
    model_version: Optional[str] = None,
) -> dict:
    """Record a single evaluation metric.
    
    Args:
        user_id: User who ran the agent
        run_id: Collections run being evaluated
        metric_type: One of METRIC_TYPES (signal_accuracy, draft_quality, etc.)
        score: Numeric score (range depends on metric_type)
        signal_id: ID of signal being evaluated (if signal_accuracy)
        draft_id: ID of draft being evaluated (if draft_quality)
        feedback_text: Human reviewer's comments
        reviewer_id: Who reviewed this metric (email or ID)
        model_version: Which model version generated this result
        
    Returns:
        dict with metric details
        
    Raises:
        ValueError: If metric_type invalid or score out of range
    """
    if metric_type not in METRIC_TYPES:
        raise ValueError(f"Unknown metric_type. Valid: {list(METRIC_TYPES.keys())}")
    
    metric_def = METRIC_TYPES[metric_type]
    min_score, max_score = metric_def["range"]
    
    if not (min_score <= score <= max_score):
        raise ValueError(
            f"{metric_type} score must be in range {metric_def['range']}. Got {score}"
        )
    
    metric_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).isoformat()
    
    with store.connect() as db:
        db.execute(
            """INSERT INTO evaluation_metrics 
               (id, created_at, user_id, run_id, signal_id, draft_id, metric_type, 
                score, feedback_text, reviewer_id, human_reviewed, model_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                metric_id,
                created_at,
                user_id,
                run_id,
                signal_id,
                draft_id,
                metric_type,
                score,
                feedback_text,
                reviewer_id,
                reviewer_id is not None,  # human_reviewed = True if reviewer_id provided
                model_version,
            ),
        )
        store.audit(
            db,
            user_id,
            "evaluation.metric_recorded",
            {
                "metric_id": metric_id,
                "metric_type": metric_type,
                "score": score,
                "run_id": run_id,
            },
        )
    
    return {
        "metric_id": metric_id,
        "metric_type": metric_type,
        "score": score,
        "created_at": created_at,
        "reviewer_id": reviewer_id,
    }


def get_metrics_summary(
    metric_type: str,
    days_back: int = 30,
    min_reviews: int = 1,
) -> dict:
    """Get summary statistics for a metric type.
    
    Args:
        metric_type: One of METRIC_TYPES
        days_back: Include metrics from last N days
        min_reviews: Only include if N+ human reviews
        
    Returns:
        dict with summary statistics
    """
    if metric_type not in METRIC_TYPES:
        raise ValueError(f"Unknown metric_type. Valid: {list(METRIC_TYPES.keys())}")
    
    with store.connect() as db:
        rows = db.execute(
            """SELECT score, human_reviewed, model_version, created_at
               FROM evaluation_metrics
               WHERE metric_type = ? 
               AND human_reviewed = TRUE
               AND datetime(created_at) > datetime('now', ? || ' days')
               ORDER BY created_at DESC""",
            (metric_type, -days_back),
        ).fetchall()
    
    if not rows:
        return {
            "metric_type": metric_type,
            "count": 0,
            "average_score": None,
            "trend": "insufficient_data",
        }
    
    scores = [row["score"] for row in rows]
    avg_score = sum(scores) / len(scores)
    
    # Trend detection (is quality improving or degrading?)
    if len(scores) >= 10:
        first_half = scores[: len(scores) // 2]
        second_half = scores[len(scores) // 2 :]
        first_avg = sum(first_half) / len(first_half)
        second_avg = sum(second_half) / len(second_half)
        
        if second_avg > first_avg + 0.1:
            trend = "improving"
        elif second_avg < first_avg - 0.1:
            trend = "degrading"
        else:
            trend = "stable"
    else:
        trend = "insufficient_data"
    
    # Group by model version
    by_model = {}
    for row in rows:
        model = row["model_version"] or "unknown"
        if model not in by_model:
            by_model[model] = []
        by_model[model].append(row["score"])
    
    model_stats = {
        model: {
            "count": len(scores),
            "average": sum(scores) / len(scores),
        }
        for model, scores in by_model.items()
    }
    
    return {
        "metric_type": metric_type,
        "count": len(scores),
        "average_score": round(avg_score, 3),
        "min_score": min(scores),
        "max_score": max(scores),
        "trend": trend,
        "by_model": model_stats,
        "last_30_days": len(scores),
    }


def get_quality_baseline(
    metric_type: str,
    min_threshold: float = 0.5,
) -> dict:
    """Get baseline quality metrics for decision making.
    
    Used to determine if agent quality is acceptable for production.
    """
    summary = get_metrics_summary(metric_type, days_back=30)
    
    if summary["count"] < 5:
        return {
            "ready_for_production": False,
            "reason": f"Insufficient data ({summary['count']} reviews, need 5+)",
            "current_score": summary["average_score"],
        }
    
    avg_score = summary["average_score"]
    if metric_type == "draft_quality":
        # For 1-5 scale, 3.5+ is acceptable
        passing = avg_score >= 3.5
    else:
        # For 0-1 scale, threshold is specified
        passing = avg_score >= min_threshold
    
    return {
        "ready_for_production": passing,
        "metric_type": metric_type,
        "average_score": avg_score,
        "threshold": 3.5 if metric_type == "draft_quality" else min_threshold,
        "trend": summary["trend"],
        "reviews_count": summary["count"],
    }


def record_model_version(
    model_name: str,
    deployment_date: str,
    status: str,
    created_by: str,
    prompt_template: Optional[str] = None,
    config: Optional[dict] = None,
    metadata: Optional[dict] = None,
) -> dict:
    """Record a model version for tracking and A/B testing.
    
    Args:
        model_name: e.g., "gpt-4-turbo-v1"
        deployment_date: ISO format date
        status: "canary", "active", "deprecated", "rollback"
        created_by: User/team that deployed
        prompt_template: Full prompt text (optional)
        config: Model config (temperature, etc.)
        metadata: Additional metadata (description, test_results, etc.)
        
    Returns:
        dict with version details
    """
    version_id = uuid.uuid4().hex
    created_at = datetime.now(UTC).isoformat()
    
    with store.connect() as db:
        db.execute(
            """INSERT INTO model_versions
               (id, created_at, model_name, deployment_date, status, 
                prompt_template, config, metadata, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                version_id,
                created_at,
                model_name,
                deployment_date,
                status,
                prompt_template,
                json.dumps(config or {}),
                json.dumps(metadata or {}),
                created_by,
            ),
        )
        store.audit(
            db,
            created_by,
            "model.version_recorded",
            {
                "model_id": version_id,
                "model_name": model_name,
                "status": status,
            },
        )
    
    return {
        "model_id": version_id,
        "model_name": model_name,
        "status": status,
        "created_at": created_at,
    }


def get_active_model_version() -> Optional[dict]:
    """Get the currently active model version."""
    with store.connect() as db:
        row = db.execute(
            """SELECT * FROM model_versions
               WHERE status = 'active'
               ORDER BY created_at DESC
               LIMIT 1"""
        ).fetchone()
    
    if not row:
        return None
    
    return {
        "model_id": row["id"],
        "model_name": row["model_name"],
        "deployment_date": row["deployment_date"],
        "status": row["status"],
        "created_by": row["created_by"],
        "config": json.loads(row["config"]),
    }


def compare_model_versions(model_id_1: str, model_id_2: str, metric_type: str) -> dict:
    """Compare quality metrics between two model versions."""
    with store.connect() as db:
        rows_1 = db.execute(
            """SELECT score FROM evaluation_metrics
               WHERE model_version = ? AND metric_type = ? AND human_reviewed = TRUE""",
            (model_id_1, metric_type),
        ).fetchall()
        
        rows_2 = db.execute(
            """SELECT score FROM evaluation_metrics
               WHERE model_version = ? AND metric_type = ? AND human_reviewed = TRUE""",
            (model_id_2, metric_type),
        ).fetchall()
    
    scores_1 = [row["score"] for row in rows_1]
    scores_2 = [row["score"] for row in rows_2]
    
    if not scores_1 or not scores_2:
        return {
            "error": "Insufficient data for comparison",
            "model_1_count": len(scores_1),
            "model_2_count": len(scores_2),
        }
    
    avg_1 = sum(scores_1) / len(scores_1)
    avg_2 = sum(scores_2) / len(scores_2)
    
    return {
        "metric_type": metric_type,
        "model_1": {
            "average_score": round(avg_1, 3),
            "count": len(scores_1),
        },
        "model_2": {
            "average_score": round(avg_2, 3),
            "count": len(scores_2),
        },
        "winner": "model_1" if avg_1 > avg_2 else "model_2" if avg_2 > avg_1 else "tie",
        "difference": round(abs(avg_1 - avg_2), 3),
    }
