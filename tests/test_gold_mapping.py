from decimal import Decimal

import pandas as pd
import pytest

from scripts.gold_reconciliation import (
    ROOT,
    _month_start,
    prepare_billing,
    prepare_customers,
    prepare_usage,
    read_silver_snapshot,
)

SILVER = ROOT / "silver_cleansed"


def _decimal_sum(values):
    return sum((Decimal(str(value)) for value in values), Decimal("0"))


def test_customer_source_keys_and_crm_statuses_are_preserved():
    _, customer_df, _, _ = read_silver_snapshot(SILVER)
    rows = prepare_customers(customer_df)

    assert len(rows) == len(customer_df)
    assert len({row[0] for row in rows}) == len(customer_df)
    for source, target in zip(customer_df.to_dict(orient="records"), rows):
        assert target[0] == int(source["customer_key"])
        if not bool(source["in_crm"]):
            assert target[7] == "NO_CRM_RECORD"
        elif pd.notna(source["status"]) and str(source["status"]).strip():
            assert target[7] == str(source["status"]).strip().upper()
        else:
            assert target[7] == "UNKNOWN"
    assert sum(row[3] is None for row in rows) == int(customer_df["api_key"].isna().sum())


def test_usage_joins_use_customer_key_and_conserve_silver_totals():
    _, customer_df, usage_df, _ = read_silver_snapshot(SILVER)
    customer_keys = {row[0] for row in prepare_customers(customer_df)}
    rows = prepare_usage(usage_df, customer_keys)

    assert len(rows) == len(usage_df)
    assert all(row[0] in customer_keys for row in rows)
    assert sum(row[2] for row in rows) == int(usage_df["total_calls"].sum())
    assert sum((row[3] for row in rows), Decimal("0")) == _decimal_sum(usage_df["expected_usage_charge"])


def test_invoices_are_preserved_and_usage_reconciliation_excludes_subscription_fee():
    _, customer_df, _, billing_df = read_silver_snapshot(SILVER)
    customer_keys = {row[0] for row in prepare_customers(customer_df)}
    rows = prepare_billing(billing_df, customer_keys)

    assert len(rows) == len(billing_df)
    assert len({row[0] for row in rows}) == len(billing_df)
    # Billing tuple: invoice_id, customer_key, billing_period, invoice_date,
    # subscription_fee, usage_charge_invoiced.
    first_source = billing_df.iloc[0]
    assert rows[0][0] == str(first_source["invoice_id"])
    assert rows[0][4] == Decimal(str(first_source["subscription_fee"]))
    assert rows[0][5] == Decimal(str(first_source["usage_charge_invoiced"]))
    assert sum((row[5] for row in rows), Decimal("0")) == _decimal_sum(billing_df["usage_charge_invoiced"])
    assert sum((row[4] for row in rows), Decimal("0")) == _decimal_sum(billing_df["subscription_fee"])


def test_billing_period_is_read_from_billing_month_not_invoice_date():
    _, customer_df, _, billing_df = read_silver_snapshot(SILVER)
    customer_keys = {row[0] for row in prepare_customers(customer_df)}
    rows = prepare_billing(billing_df, customer_keys)

    source = billing_df.iloc[0]
    expected_period = _month_start(source["billing_month"], "billing_month")
    assert rows[0][2] == expected_period
    assert rows[0][3].isoformat() == str(source["invoice_date"])


def test_unmapped_customer_reference_fails_instead_of_silently_dropping_row():
    frame = pd.DataFrame([{
        "invoice_id": "INV-UNKNOWN", "customer_key": "999999", "billing_month": "2026-03",
        "invoice_date": "2026-04-02", "subscription_fee": "100.00", "usage_charge_invoiced": "1.25",
    }])
    with pytest.raises(ValueError, match="absent from Silver dim_customer"):
        prepare_billing(frame, {1001})


def test_month_start_normalization():
    assert _month_start("2026-03", "period").isoformat() == "2026-03-01"
    assert _month_start("2026-03-31", "period").isoformat() == "2026-03-01"
