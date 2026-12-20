import json

from app.core.config import PUBLIC_NAMES, SECRET_NAMES, settings
from app.services import store


def public():
    return {
        "endpoint": settings.get("AZURE_OPENAI_ENDPOINT", ""),
        "deployment": settings.get("AZURE_OPENAI_DEPLOYMENT", ""),
        "ai_configured": bool(settings.get("AZURE_OPENAI_API_KEY")),
        "netsuite_mcp_configured": bool(settings.get("NETSUITE_MCP_TOKEN")),
        "netsuite_rest_configured": all(
            settings.get(k)
            for k in [
                "NETSUITE_ACCOUNT_ID",
                "NETSUITE_CONSUMER_KEY",
                "NETSUITE_CONSUMER_SECRET",
                "NETSUITE_TOKEN_ID",
                "NETSUITE_TOKEN_SECRET",
            ]
        ),
        "writes_enabled": settings.get("NETSUITE_WRITES_ENABLED") == "true",
        "account_id": settings.get("NETSUITE_ACCOUNT_ID", ""),
        "environment": settings.get("NETSUITE_ENVIRONMENT", "sandbox"),
        "secret_store": "Azure Key Vault",
        "credential_editing": settings.get("HUB_TESTING") == "1"
        or settings.get("KEY_VAULT_ALLOW_SET") == "true",
        "input_price": settings.get("INPUT_PRICE_PER_MILLION"),
        "output_price": settings.get("OUTPUT_PRICE_PER_MILLION"),
    }


def update(values):
    unknown = set(values) - PUBLIC_NAMES - set(SECRET_NAMES)
    if unknown:
        raise ValueError("Unsupported integration setting.")
    # Financial write enablement remains a deployment-owner setting, never an AI tool.
    if {"NETSUITE_WRITES_ENABLED", "NETSUITE_ALLOW_PRODUCTION_POSTING"} & set(values):
        raise ValueError("Financial write enablement must be configured by the deployment owner.")
    if values.get("AZURE_OPENAI_ENDPOINT"):
        from app.services.provider import responses_url

        responses_url(values["AZURE_OPENAI_ENDPOINT"])
    for name in [
        "INPUT_PRICE_PER_MILLION",
        "CACHED_INPUT_PRICE_PER_MILLION",
        "OUTPUT_PRICE_PER_MILLION",
    ]:
        if name in values and values[name] is not None:
            from decimal import Decimal

            price = Decimal(str(values[name]))
            if not price.is_finite() or price < 0:
                raise ValueError("Token prices must be nonnegative finite numbers.")
    for name, value in values.items():
        if name in SECRET_NAMES and value:
            settings.set_secret(name, str(value).strip())
    with store.connect() as db:
        row = db.execute("SELECT payload FROM settings WHERE id='integrations'").fetchone()
        current = json.loads(row["payload"]) if row else {}
        current.update(
            {k: str(v) for k, v in values.items() if k in PUBLIC_NAMES and v is not None}
        )
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES('integrations',?)", (json.dumps(current),)
        )
    return public()
