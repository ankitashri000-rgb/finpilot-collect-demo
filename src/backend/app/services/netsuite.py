"""Single NetSuite adapter: real REST/SuiteQL requests, no simulated successes."""

import csv
import hashlib
import io
import os

from requests_oauthlib import OAuth1

from app.core.config import settings

_FIELDS = (
    "account_id",
    "consumer_key",
    "consumer_secret",
    "token_id",
    "token_secret",
    "environment",
    "mcp_token",
)
_ENV = {
    "account_id": "NETSUITE_ACCOUNT_ID",
    "consumer_key": "NETSUITE_CONSUMER_KEY",
    "consumer_secret": "NETSUITE_CONSUMER_SECRET",
    "token_id": "NETSUITE_TOKEN_ID",
    "token_secret": "NETSUITE_TOKEN_SECRET",
    "environment": "NETSUITE_ENVIRONMENT",
    "mcp_token": "NETSUITE_MCP_TOKEN",
}


def load_settings():
    return {k: settings.get(v, "sandbox" if k == "environment" else "") for k, v in _ENV.items()}


def save_settings(data):
    from app.services.integrations import update

    update({_ENV[k]: v for k, v in data.items() if k in _ENV and v and "•" not in v})
    return settings_status()


def settings_status():
    s = load_settings()
    return {
        "account_id": s.get("account_id", ""),
        "environment": s.get("environment", "sandbox"),
        "rest_configured": all(s.get(k) for k in _FIELDS[:5]),
        "mcp_configured": bool(s.get("mcp_token")),
        "writes_enabled": settings.get("NETSUITE_WRITES_ENABLED") == "true",
    }


def _request(method, path, *, payload=None, query=False, credentials=None):
    s = load_settings() if credentials is None else credentials
    if not all(s.get(k) for k in _FIELDS[:5]):
        raise ValueError(
            "NetSuite is not configured. An administrator must add the account credentials in Settings."
        )
    account = s["account_id"].replace("_", "-").lower()
    if not account.replace("-", "").isalnum():
        raise ValueError("Invalid NetSuite account ID.")
    base = f"https://{account}.suitetalk.api.netsuite.com/services/rest/"
    url = base + ("query/v1/" if query else "record/v1/") + path.lstrip("/")
    auth = OAuth1(
        s["consumer_key"],
        s["consumer_secret"],
        s["token_id"],
        s["token_secret"],
        realm=s["account_id"],
        signature_method="HMAC-SHA256",
    )
    # requests-oauthlib signs the exact URL, including pagination parameters.
    import requests

    resp = requests.request(
        method,
        url,
        json=payload,
        auth=auth,
        headers={
            "Prefer": "transient" if query else "return=representation",
            "Accept": "application/json",
        },
        timeout=30,
    )
    if resp.status_code >= 400:
        raise ValueError(
            f"NetSuite rejected the request (HTTP {resp.status_code}). Check account permissions and record validation in NetSuite."
        )
    result = resp.json() if resp.content else {}
    location = resp.headers.get("Location", "")
    if location:
        result["_record_id"] = location.rstrip("/").split("/")[-1]
    return result


def read_source():
    s = load_settings()
    return (
        "Oracle NetSuite REST / SuiteQL"
        if all(s.get(k) for k in _FIELDS[:5])
        else "Oracle NetSuite QuickStart (read-only)"
        if s.get("mcp_token")
        else "NetSuite (not configured)"
    )


def connection_status():
    s = load_settings()
    try:
        if all(s.get(k) for k in _FIELDS[:5]):
            _request(
                "POST",
                "suiteql?limit=1",
                payload={"q": "SELECT id FROM transaction WHERE type='CustInvc'"},
                query=True,
            )
        elif s.get("mcp_token"):
            from app.services.quickstart import connection

            with connection(s["mcp_token"]) as client:
                client.initialize()
        else:
            return {
                "connected": False,
                "error": "NetSuite credentials are not configured.",
                "source": read_source(),
            }
        return {"connected": True, "source": read_source(), "read_only": True}
    except Exception:
        return {
            "connected": False,
            "error": "NetSuite connection failed. Verify the configured account credentials and token permissions.",
            "source": read_source(),
        }


def requests_error():
    import requests

    return requests.RequestException


def demo_read_enabled():
    return os.getenv("FINPILOT_NETSUITE_DEMO_READ") in {"quickstart", "rest"}


def demo_invoice_read():
    """Prove a live NetSuite read without returning or staging customer data."""
    if not demo_read_enabled():
        raise ValueError("The NetSuite demo read is disabled.")
    if os.getenv("FINPILOT_NETSUITE_DEMO_READ") == "rest":
        credentials = {
            key: settings.get(_ENV[key], demo_netsuite_read=True) for key in _FIELDS[:5]
        }
        if not all(credentials.values()):
            raise ValueError("Configure approved NetSuite REST credentials for the demo read.")
        source = "Oracle NetSuite REST / SuiteQL"
        page = _request(
            "POST",
            "suiteql?limit=3",
            payload={"q": "SELECT id FROM transaction WHERE type='CustInvc' ORDER BY id"},
            query=True,
            credentials=credentials,
        )
        records = page.get("items")
    else:
        from app.services.quickstart import connection

        token = settings.get("NETSUITE_MCP_TOKEN", demo_netsuite_read=True)
        if not token:
            raise ValueError("Configure an approved NetSuite QuickStart read token.")
        source = "Oracle NetSuite QuickStart / MCP"
        with connection(token) as client:
            client.initialize()
            page = client.call("list_records", {"recordType": "Invoice", "limit": 3, "offset": 0})
        records = page.get("records") if isinstance(page, dict) else None
    if not isinstance(records, list) or len(records) > 3:
        raise ValueError("NetSuite returned an invalid invoice sample.")
    return {"source": source, "sample_count": len(records)}


def _fetch_suiteql_invoice_records(date_from=None, date_to=None, currency=None, customer=None):
    sql = """SELECT t.id, t.tranid AS invoice_number, t.entity AS customer_id,
    BUILTIN.DF(t.entity) AS customer_name, TO_CHAR(t.duedate, 'YYYY-MM-DD') AS due_date,
    t.foreignamountunpaid AS open_amount, c.symbol AS currency
    FROM transaction t JOIN currency c ON c.id=t.currency
    WHERE t.type='CustInvc' AND t.foreignamountunpaid > 0 ORDER BY t.id"""
    rows = []
    offset = 0
    while True:
        page = _request(
            "POST", f"suiteql?limit=1000&offset={offset}", payload={"q": sql}, query=True
        )
        for r in page.get("items", []):
            if date_from and r.get("due_date", "") < date_from:
                continue
            if date_to and r.get("due_date", "") > date_to:
                continue
            if currency and r.get("currency", "").upper() != currency.upper():
                continue
            if customer and customer.lower() not in r.get("customer_name", "").lower():
                continue
            rows.append(r)
        if not page.get("hasMore"):
            break
        offset += 1000
        if offset >= 100000:
            raise ValueError(
                "Invoice fetch exceeded 100,000 records. Narrow the source account scope."
            )
    return rows


def fetch_invoice_records(date_from=None, date_to=None, currency=None, customer=None):
    settings = load_settings()
    if all(settings.get(k) for k in _FIELDS[:5]):
        return _fetch_suiteql_invoice_records(date_from, date_to, currency, customer)
    if not settings.get("mcp_token"):
        raise ValueError("Configure NetSuite REST credentials or a read-only QuickStart token.")
    from decimal import Decimal

    from app.services.quickstart import connection, list_all

    def fields(record):
        return record.get("fieldValues") or {}

    def identity(value):
        return str(value.get("id", "")) if isinstance(value, dict) else str(value or "")

    with connection(settings["mcp_token"]) as client:
        client.initialize()
        currencies = {
            str(r["id"]): fields(r).get("symbol", "") for r in list_all(client, "Currency")
        }
        customers = {
            str(r["id"]): fields(r).get("companyName") or fields(r).get("name") or str(r["id"])
            for r in list_all(client, "Customer")
        }
        records = list_all(client, "Invoice")
    output = []
    for record in records:
        f = fields(record)
        if f.get("draft") is True:
            continue
        if f.get("amountDue") is None:
            raise ValueError(
                "QuickStart invoice is missing its current amountDue; refusing to substitute the invoice total."
            )
        amount = Decimal(str(f["amountDue"]))
        if not amount.is_finite():
            raise ValueError("QuickStart returned a non-finite open balance.")
        if amount <= 0:
            continue
        customer_id = identity(f.get("customer") or f.get("entity"))
        code = currencies.get(identity(f.get("currency")), "")
        if not customer_id or len(code) != 3 or not code.isalpha():
            raise ValueError("QuickStart customer/currency identity could not be verified.")
        name = customers.get(customer_id, customer_id)
        due = str(f.get("dueDate") or "")[:10]
        if date_from and due < date_from:
            continue
        if date_to and due > date_to:
            continue
        if currency and code.upper() != currency.upper():
            continue
        if customer and customer.lower() not in name.lower():
            continue
        # QuickStart IDs belong to this external workspace, not a verified SuiteTalk account.
        output.append(
            {
                "id": str(record["id"]),
                "invoice_number": str(f.get("entryId") or f.get("displayId") or record["id"]),
                "customer_id": customer_id,
                "customer_name": name,
                "due_date": due,
                "open_amount": str(amount),
                "currency": code.upper(),
                "posting_eligible": False,
                "source": "quickstart",
            }
        )
    return output


def fetch_open_invoices(**filters):
    rows = fetch_invoice_records(**filters)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "invoice_id",
            "customer",
            "open_amount",
            "due_date",
            "currency",
            "customer_id",
            "netsuite_id",
        ]
    )
    for r in rows:
        w.writerow(
            [
                r["invoice_number"],
                r["customer_name"],
                r["open_amount"],
                r["due_date"],
                r["currency"],
                r["customer_id"],
                r["id"] if r.get("source") != "quickstart" else "",
            ]
        )
    return out.getvalue()


def validate_post(proposal, invoices):
    if settings.get("NETSUITE_WRITES_ENABLED") != "true":
        raise ValueError(
            "NetSuite writes are disabled. Enable NETSUITE_WRITES_ENABLED after sandbox validation."
        )
    configuration = load_settings()
    if not settings_status()["rest_configured"]:
        raise ValueError("NetSuite credentials are not configured.")
    if (
        configuration.get("environment") == "production"
        or "_SB" not in configuration.get("account_id", "").upper()
    ) and settings.get("NETSUITE_ALLOW_PRODUCTION_POSTING") != "true":
        raise ValueError(
            "Production financial posting requires NETSUITE_ALLOW_PRODUCTION_POSTING=true."
        )
    if not settings.get("NETSUITE_PAYMENT_ACCOUNT_ID"):
        raise ValueError(
            "NETSUITE_PAYMENT_ACCOUNT_ID must identify the controller-approved cash/bank account."
        )
    if float(proposal.get("tds_withheld_inr", 0)) > 0:
        raise ValueError(
            "TDS proposals require an approved receivable/journal process. Export for manual posting; no automatic settlement."
        )
    if not invoices or any(not i.get("netsuite_id") for i in invoices):
        raise ValueError(
            "NetSuite internal invoice IDs are required. Load invoices from NetSuite before posting."
        )


def post_proposal(proposal, invoices):
    validate_post(proposal, invoices)
    # Verify customer and current balances immediately before writing.
    verified = [_request("GET", f"invoice/{i['netsuite_id']}") for i in invoices]
    entities = {str(v.get("entity", {}).get("id", "")) for v in verified}
    currencies = {str(v.get("currency", {}).get("id", "")) for v in verified}
    if len(entities) != 1 or "" in entities or len(currencies) != 1 or "" in currencies:
        raise ValueError("NetSuite invoice customer/currency identity could not be verified.")
    currency_record = _request("GET", f"currency/{next(iter(currencies))}")
    if any(i["currency"] != str(currency_record.get("symbol", "")).upper() for i in invoices):
        raise ValueError("Invoice currency does not match the verified NetSuite currency code.")
    from decimal import Decimal

    for inv, live in zip(invoices, verified, strict=True):
        if str(live["entity"]["id"]) != str(inv["customer_id"]):
            raise ValueError("Invoice customer ID does not match NetSuite. Refresh source data.")
        balance = live.get("amountRemaining")
        if balance is None or Decimal(str(balance)) != Decimal(str(inv["amount_inr"])):
            raise ValueError("Invoice balance changed in NetSuite. Refresh and reconcile again.")
    external = "O2C-" + hashlib.sha256(proposal["bank_transaction_id"].encode()).hexdigest()[:32]
    payload = {
        "externalId": external,
        "account": {"id": settings.get("NETSUITE_PAYMENT_ACCOUNT_ID")},
        "customer": {"id": next(iter(entities))},
        "currency": {"id": next(iter(currencies))},
        "payment": float(proposal["net_cash_applied_inr"]),
        "autoApply": False,
        "memo": f"Controller-approved {proposal['proposal_id']}",
        "apply": {
            "items": [
                {"doc": {"id": i["netsuite_id"]}, "apply": True, "amount": float(i["amount_inr"])}
                for i in invoices
            ]
        },
    }
    # Stable external ID prevents an uncertain/repeated request creating another payment.
    result = _request("POST", "customerPayment", payload=payload)
    record_id = str(result.get("id") or result.get("_record_id") or "")
    if not record_id:
        raise ValueError(
            "NetSuite did not return a payment ID. Posting is unconfirmed; reconcile the external reference before retrying."
        )
    return {"ns_id": record_id, "external_id": external}
