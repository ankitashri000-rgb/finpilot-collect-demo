"""Single configuration boundary. Production secrets come from Azure Key Vault."""

import json
import os
import time

SECRET_NAMES = {
    "AZURE_OPENAI_API_KEY": "ai-key",
    "NETSUITE_MCP_TOKEN": "netsuite-mcp-token",
    "NETSUITE_CONSUMER_KEY": "ns-consumer-key",
    "NETSUITE_CONSUMER_SECRET": "ns-consumer-secret",
    "NETSUITE_TOKEN_ID": "ns-token-id",
    "NETSUITE_TOKEN_SECRET": "ns-token-secret",
    "BOOTSTRAP_ADMIN_PASSWORD": "admin-password",
    "CREDENTIAL_ENCRYPTION_KEY": "encryption-key",
    "TEAMS_WEBHOOK_URL": "teams-webhook-url",
    "CREATIO_SQL_PASSWORD": "creatio-sql-password",
}
PUBLIC_NAMES = {
    "AZURE_OPENAI_ENDPOINT",
    "AZURE_OPENAI_DEPLOYMENT",
    "NETSUITE_ACCOUNT_ID",
    "NETSUITE_ENVIRONMENT",
    "NETSUITE_PAYMENT_ACCOUNT_ID",
    "NETSUITE_WRITES_ENABLED",
    "NETSUITE_ALLOW_PRODUCTION_POSTING",
    "INPUT_PRICE_PER_MILLION",
    "CACHED_INPUT_PRICE_PER_MILLION",
    "OUTPUT_PRICE_PER_MILLION",
}
DEMO_NETSUITE_READ_SETTINGS = {
    "NETSUITE_ACCOUNT_ID",
    "NETSUITE_CONSUMER_KEY",
    "NETSUITE_CONSUMER_SECRET",
    "NETSUITE_TOKEN_ID",
    "NETSUITE_TOKEN_SECRET",
    "NETSUITE_MCP_TOKEN",
}
FALLBACK_TOKEN_LIMIT = 200000


def default_token_limit():
    """Monthly token budget for users without an explicit limit (env DEFAULT_TOKEN_LIMIT)."""
    try:
        value = int(str(os.getenv("DEFAULT_TOKEN_LIMIT", "")).strip())
    except ValueError:
        return FALLBACK_TOKEN_LIMIT
    return value if value > 0 else FALLBACK_TOKEN_LIMIT


class Settings:
    def __init__(self):
        self.cache = {}
        self._test_secrets = {}
        self._vault = None

    def vault(self):
        if self._vault is None:
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.secrets import SecretClient

            self._vault = SecretClient(
                vault_url=os.environ["KEY_VAULT_URL"], credential=DefaultAzureCredential()
            )
        return self._vault

    def get(self, name, default=None, *, demo_netsuite_read=False):
        if (
            os.getenv("FINPILOT_SYNTHETIC_DEMO") == "1"
            and name.startswith("NETSUITE_")
            and not (
                demo_netsuite_read
                and os.getenv("FINPILOT_NETSUITE_DEMO_READ") in {"quickstart", "rest"}
                and name in DEMO_NETSUITE_READ_SETTINGS
            )
        ):
            return default
        if name in SECRET_NAMES:
            if os.getenv("HUB_TESTING") == "1":
                return self._test_secrets.get(name, os.getenv(name, default))
            if os.getenv("KEY_VAULT_URL"):
                cached = self.cache.get(name)
                if cached and cached[0] > time.time():
                    return cached[1]
                try:
                    value = (
                        self.vault()
                        .get_secret(
                            os.getenv("KEY_VAULT_SECRET_PREFIX", "crh-agent-") + SECRET_NAMES[name]
                        )
                        .value
                    )
                except Exception as exc:
                    from azure.core.exceptions import ResourceNotFoundError

                    if isinstance(exc, ResourceNotFoundError):
                        return default
                    raise RuntimeError("The secure credential store is unavailable.") from exc
                if value == "__UNCONFIGURED__":
                    value = default
                self.cache[name] = (time.time() + 60, value)
                return value
            return os.getenv(name, default)  # Explicit local-development environment only.
        if name in PUBLIC_NAMES:
            try:
                from app.services.store import connect

                with connect() as db:
                    row = db.execute(
                        "SELECT payload FROM settings WHERE id='integrations'"
                    ).fetchone()
                if row and name in json.loads(row["payload"]):
                    return json.loads(row["payload"])[name]
            except Exception:
                pass
        return os.getenv(name, default)

    def set_secret(self, name, value):
        if name not in SECRET_NAMES:
            raise ValueError("Unknown secret setting.")
        if os.getenv("HUB_TESTING") == "1":
            self._test_secrets[name] = value
        elif os.getenv("KEY_VAULT_URL") and os.getenv("KEY_VAULT_ALLOW_SET") == "true":
            self.vault().set_secret(
                os.getenv("KEY_VAULT_SECRET_PREFIX", "crh-agent-") + SECRET_NAMES[name], value
            )
        else:
            raise ValueError(
                "Credentials are managed by the deployment owner in Azure Key Vault. App secret editing is disabled by tenant policy."
            )
        self.cache.pop(name, None)

    def __getattr__(self, name):
        return self.get(name)


settings = Settings()
