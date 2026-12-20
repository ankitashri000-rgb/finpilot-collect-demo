"""Tests for Creatio CRM integration."""

import pytest
from decimal import Decimal

from app.services import creatio, data_sources


def test_creatio_not_configured_by_default():
    """Creatio should not be configured without credentials."""
    assert not creatio.configured()


def test_creatio_health_check_when_not_configured():
    """Health check should fail gracefully when not configured."""
    is_healthy, message = creatio.health_check()
    assert not is_healthy
    assert "not configured" in message.lower()


def test_data_sources_defaults_to_synthetic(monkeypatch):
    """Data source should use synthetic demo data by default."""
    monkeypatch.delenv("USE_CREATIO_DATA", raising=False)
    
    invoices = data_sources.get_invoices()
    assert len(invoices) > 0  # Synthetic data has invoices
    assert all(hasattr(inv, 'invoice_number') for inv in invoices)


def test_data_sources_customers():
    """Get customers from default source."""
    customers = data_sources.get_customers()
    assert len(customers) > 0
    assert "customer_id" in customers[0]
    assert "customer_name" in customers[0]


def test_data_sources_bank_credits():
    """Get bank credits from default source."""
    credits = data_sources.get_bank_credits()
    assert len(credits) > 0
    assert all(hasattr(c, 'transaction_id') for c in credits)


def test_data_sources_health():
    """Check data source health."""
    health = data_sources.health()
    assert health["source"] in ("synthetic", "creatio")
    assert "healthy" in health
    assert "message" in health


def test_creatio_read_deals_empty_when_not_configured():
    """Reading deals should return empty list when not configured."""
    deals = creatio.read_deals()
    assert deals == []


def test_creatio_read_payments_empty_when_not_configured():
    """Reading payments should return empty list when not configured."""
    payments = creatio.read_payments()
    assert payments == []


def test_creatio_read_bank_credits_empty_when_not_configured():
    """Reading credits should return empty list when not configured."""
    credits = creatio.read_bank_credits()
    assert credits == []


def test_creatio_post_payment_fails_when_not_configured():
    """Posting payment should fail gracefully when not configured."""
    result = creatio.post_payment("deal-123", Decimal("100"), "ns-456")
    assert result is False
