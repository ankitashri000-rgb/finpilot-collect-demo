import uuid

from app.services import store


def log_run(
    user_id,
    agent_id,
    agent_name,
    api_requests,
    outcome,
    outcome_detail="",
    llm_tokens=0,
    llm_cost_inr=0,
):
    run_id = "run-" + uuid.uuid4().hex[:12]
    with store.connect() as db:
        store.audit(
            db,
            user_id,
            "agent.run",
            {
                "id": run_id,
                "agent_id": agent_id,
                "agent_name": agent_name,
                "api_requests": api_requests,
                "outcome": outcome,
                "outcome_detail": outcome_detail,
                "llm_tokens": llm_tokens,
                "llm_cost_inr": llm_cost_inr,
            },
        )
    return run_id
