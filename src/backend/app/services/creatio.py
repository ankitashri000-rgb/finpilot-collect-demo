"""Creatio CRM integration via Azure SQL YOUR-DB database.

Reads: Creatio deals (open invoices), planned payments, bank credits
Writes: Payment posting results back to the deal record
"""

import logging
import re
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal

try:
    import pyodbc
    PYODBC_AVAILABLE = True
except ImportError:
    PYODBC_AVAILABLE = False

from fastapi import HTTPException

from app.core.config import settings

logger = logging.getLogger(__name__)

# Connection string parts from environment
DRIVER = "ODBC Driver 18 for SQL Server"


def _odbc_value(value):
    return "{" + value.replace("}", "}}") + "}"


def _table(name):
    schema = settings.get("CREATIO_SQL_SCHEMA", "dbo")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", schema):
        raise ValueError("The Creatio SQL schema is invalid.")
    return f"[{schema}].[{name}]"


def _connection_string():
    """Build ODBC connection string for Azure SQL."""
    server = settings.get("CREATIO_SQL_SERVER") or "YOUR-SQL-SERVER.database.windows.net"
    database = settings.get("CREATIO_SQL_DB") or "YOUR-DB"
    user = settings.get("CREATIO_SQL_USER")
    password = settings.get("CREATIO_SQL_PASSWORD") if user else None
    if not user or not password:
        return None
    return (
        f"Driver={_odbc_value(DRIVER)};"
        f"Server={_odbc_value(f'tcp:{server},1433')};"
        f"Database={_odbc_value(database)};"
        f"Uid={_odbc_value(user)};"
        f"Pwd={_odbc_value(password)};"
        "Encrypt=yes;TrustServerCertificate=no;"
    )


def configured():
    """Check if Creatio credentials are configured."""
    return PYODBC_AVAILABLE and DRIVER in pyodbc.drivers() and bool(_connection_string())


def connect():
    """Open a connection to the Creatio database. Caller must close it."""
    connection_string = _connection_string()
    if not connection_string:
        raise ValueError("Creatio SQL credentials are not configured.")
    if not PYODBC_AVAILABLE or DRIVER not in pyodbc.drivers():
        raise ValueError("SQL Server ODBC driver is not installed.")
    for delay in (5, 10, 20, 0):
        try:
            connection = pyodbc.connect(connection_string, timeout=5)
            connection.timeout = 10
            return connection
        except pyodbc.Error as exc:
            # A paused Azure SQL database rejects the initial login while it resumes.
            code = exc.args[0] if exc.args else None
            if delay and ("40613" in str(exc) or code in {"08S01", "HYT00", "HYT01"}):
                time.sleep(delay)
                continue
            raise HTTPException(503, "Could not connect to the Creatio mock database.") from None


@contextmanager
def _reader(strict, resource):
    try:
        connection = connect()
    except (ValueError, RuntimeError, HTTPException) as exc:
        if strict:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            raise HTTPException(503, detail) from None
        logger.warning("Creatio SQL is unavailable.")
        yield None
        return
    try:
        with closing(connection):
            yield connection
    except pyodbc.Error:
        if strict:
            raise HTTPException(503, f"Could not read {resource} from the Creatio mock database.") from None
        logger.warning("Could not read %s from Creatio.", resource)


def read_deals(customer_id=None, *, strict=False):
    """Read open deals (invoices) from Creatio.
    
    Returns list of dicts with:
    - deal_id: Unique identifier
    - invoice_number: Document number
    - customer_id: Account identifier
    - customer_name: Account name
    - amount: Invoice amount
    - currency: Currency code
    - due_date: Due date (ISO format)
    - created_date: Date created
    """
    with _reader(strict, "open deals") as conn:
        if conn is None:
            return []
        cursor = conn.cursor()
        
        # Query open deals from Creatio
        query = f"""
            SELECT 
                DealId,
                DocumentNumber,
                AccountId,
                AccountName,
                Amount,
                Currency,
                DueDate,
                CreatedDate
            FROM {_table("Deals")}
            WHERE Status = 'Open'
        """
        params = []
        if customer_id:
            query += " AND AccountId = ?"
            params.append(customer_id)
        
        query += " ORDER BY DueDate"
        cursor.execute(query, params)
        
        deals = []
        for row in cursor.fetchall():
            deals.append({
                "deal_id": str(row[0]),
                "invoice_number": str(row[1]) if row[1] is not None else None,
                "customer_id": str(row[2]) if row[2] is not None else None,
                "customer_name": row[3],
                "amount": str(Decimal(str(row[4]))),
                "currency": row[5],
                "due_date": row[6].isoformat() if row[6] else None,
                "created_date": row[7].isoformat() if row[7] else None,
            })
        
        return deals
    return []


def read_payments(deal_id=None):
    """Read planned payments from Creatio.
    
    Returns list of dicts with:
    - payment_id: Unique identifier
    - deal_id: Related deal
    - amount: Payment amount
    - planned_date: Planned payment date
    - status: Payment status (Planned, Completed, etc.)
    """
    if not configured():
        logger.warning("Creatio not configured; returning empty payment list")
        return []
    
    try:
        conn = connect()
        cursor = conn.cursor()
        
        query = f"""
            SELECT 
                PaymentId,
                DealId,
                Amount,
                PlannedDate,
                Status
            FROM {_table("PlannedPayments")}
            WHERE Status != 'Cancelled'
        """
        params = []
        if deal_id:
            query += " AND DealId = ?"
            params.append(deal_id)
        
        query += " ORDER BY PlannedDate"
        cursor.execute(query, params)
        
        payments = []
        for row in cursor.fetchall():
            payments.append({
                "payment_id": row[0],
                "deal_id": row[1],
                "amount": str(Decimal(str(row[2]))),
                "planned_date": row[3].isoformat() if row[3] else None,
                "status": row[4],
            })
        
        conn.close()
        return payments
    except Exception as exc:
        logger.error(f"Error reading payments from Creatio: {exc}")
        return []


def read_bank_credits(*, strict=False):
    """Read bank credits from Creatio.
    
    Returns list of dicts with:
    - credit_id: Unique identifier
    - reference: Bank transaction reference (UTR)
    - amount: Credit amount
    - credit_date: Date credited
    - customer_id: Associated customer (if matched)
    """
    with _reader(strict, "bank credits") as conn:
        if conn is None:
            return []
        cursor = conn.cursor()
        
        query = f"""
            SELECT 
                CreditId,
                BankReference,
                Amount,
                CreditDate,
                AccountId
            FROM {_table("BankCredits")}
            WHERE Posted = 0
            ORDER BY CreditDate DESC
        """
        cursor.execute(query)
        
        credits = []
        for row in cursor.fetchall():
            credits.append({
                "credit_id": str(row[0]),
                "reference": row[1],
                "amount": str(Decimal(str(row[2]))),
                "credit_date": row[3].isoformat() if row[3] else None,
                "customer_id": str(row[4]) if row[4] is not None else None,
            })
        
        return credits
    return []


def post_payment(deal_id, payment_amount, netsuite_id, payment_date=None):
    """Post payment result back to Creatio deal.
    
    Updates the deal record with:
    - NetSuite payment ID
    - Payment date
    - Status updated to 'Paid' or partial payment tracked
    
    Returns True if successful, False otherwise.
    """
    if not configured():
        logger.warning("Creatio not configured; cannot post payment")
        return False
    
    if payment_date is None:
        payment_date = datetime.now(UTC)
    
    try:
        conn = connect()
        cursor = conn.cursor()
        
        # Update deal with payment info
        query = """
            UPDATE Deals
            SET 
                NetSuitePaymentId = ?,
                PaidAmount = PaidAmount + ?,
                LastPaymentDate = ?,
                Status = CASE 
                    WHEN (PaidAmount + ?) >= Amount THEN 'Closed'
                    ELSE 'PartialPaid'
                END
            WHERE DealId = ?
        """
        cursor.execute(query, (netsuite_id, payment_amount, payment_date, payment_amount, deal_id))
        
        # Log the posting event
        log_query = """
            INSERT INTO PaymentAudit (DealId, NetSuiteId, Amount, PostedAt, PostedBy)
            VALUES (?, ?, ?, ?, 'FinPilot')
        """
        cursor.execute(log_query, (deal_id, netsuite_id, payment_amount, payment_date))
        
        conn.commit()
        conn.close()
        logger.info(f"Posted payment {netsuite_id} for deal {deal_id}")
        return True
    except Exception as exc:
        logger.error(f"Error posting payment to Creatio: {exc}")
        return False


def health_check():
    """Test connection to Creatio database.
    
    Returns (is_healthy: bool, message: str)
    """
    try:
        read_deals(strict=True)
        read_bank_credits(strict=True)
    except HTTPException as exc:
        return False, exc.detail
    except ValueError as exc:
        return False, str(exc)
    return True, "Connected to the Azure SQL mock Creatio feed"
