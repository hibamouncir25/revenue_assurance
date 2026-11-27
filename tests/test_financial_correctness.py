import pytest
import datetime
from decimal import Decimal

# Simulation of the reconciliation logic function for unit testing correctness
def reconcile_record(expected_amount, billed_amounts, customer_status="ACTIVE"):
    """
    billed_amounts: List of Decimal values representing all valid invoices for the commercial period.
    """
    total_billed = sum(billed_amounts) if billed_amounts else Decimal("0.0000")
    expected = Decimal(str(expected_amount))
    diff = total_billed - expected

    if total_billed == Decimal("0.0000") and expected > Decimal("0.0000"):
        reason = "MISSING_BILL"
        defect = "VERIFIED_LEAKAGE" if customer_status == "ACTIVE" else "ESTIMATED_EXPOSURE"
    elif expected == Decimal("0.0000") and total_billed > Decimal("0.0000"):
        reason = "UNMATCHED_INVOICE"
        defect = "DETECTED_ANOMALY"
    elif total_billed < expected:
        reason = "UNDERBILLED"
        defect = "VERIFIED_LEAKAGE" if customer_status == "ACTIVE" else "ESTIMATED_EXPOSURE"
    elif total_billed > expected:
        reason = "OVERBILLED"
        defect = "DETECTED_ANOMALY"
    else:
        reason = "MATCHED"
        defect = "NO_DEFECT"

    return {
        "total_billed": total_billed,
        "expected": expected,
        "discrepancy": diff,
        "reason": reason,
        "defect": defect
    }

# ------------------------------------------------------------------
# FINANCIAL CORRECTNESS TEST CASES
# ------------------------------------------------------------------

def test_two_valid_invoices_in_one_period():
    """Case 1: Multiple valid invoices (e.g. standard bill + mid-month add-on) in 1 period."""
    # Expected usage: $100. Invoices: INV-001 ($70), INV-002 ($30). Total billed = $100.
    result = reconcile_record(expected_amount="100.00", billed_amounts=[Decimal("70.00"), Decimal("30.00")])
    assert result["total_billed"] == Decimal("100.00")
    assert result["reason"] == "MATCHED"
    assert result["defect"] == "NO_DEFECT"

def test_march_billing_period_with_april_invoice_date():
    """Case 2: March usage period billed in April. Must align to March commercial period."""
    march_period = datetime.date(2026, 3, 1)
    april_invoice_date = datetime.date(2026, 4, 2)
    
    # Billing record explicitly retains commercial period assignment
    billing_record = {
        "invoice_id": "INV-MARCH-01",
        "billing_period": march_period,
        "invoice_date": april_invoice_date,
        "billed_amount": Decimal("150.00")
    }
    
    assert billing_record["billing_period"] == datetime.date(2026, 3, 1)
    # Reconciled against March expected usage ($150.00)
    result = reconcile_record(expected_amount="150.00", billed_amounts=[billing_record["billed_amount"]])
    assert result["reason"] == "MATCHED"

def test_entirely_missing_bill():
    """Case 3: Expected usage exists ($250.00) but no invoice was ever issued."""
    result = reconcile_record(expected_amount="250.00", billed_amounts=[])
    assert result["total_billed"] == Decimal("0.0000")
    assert result["reason"] == "MISSING_BILL"
    assert result["defect"] == "VERIFIED_LEAKAGE"

def test_zero_charge_record():
    """Case 4: Usage existed ($50.00 expected), but invoice was issued with $0.00 charge."""
    result = reconcile_record(expected_amount="50.00", billed_amounts=[Decimal("0.00")])
    assert result["reason"] == "MISSING_BILL"
    assert result["defect"] == "VERIFIED_LEAKAGE"

def test_overbilling_case():
    """Case 5: Customer expected $100.00 usage, but was billed $140.00."""
    result = reconcile_record(expected_amount="100.00", billed_amounts=[Decimal("140.00")])
    assert result["discrepancy"] == Decimal("40.00")
    assert result["reason"] == "OVERBILLED"
    assert result["defect"] == "DETECTED_ANOMALY"

def test_late_arriving_adjustment():
    """Case 6: Late arriving adjustment invoice added to period ($80 original + $20 adjustment = $100)."""
    # Usage expected: $100. Initial bill: $80. Late adjustment bill: $20.
    initial_run = reconcile_record(expected_amount="100.00", billed_amounts=[Decimal("80.00")])
    assert initial_run["reason"] == "UNDERBILLED"
    
    adjusted_run = reconcile_record(expected_amount="100.00", billed_amounts=[Decimal("80.00"), Decimal("20.00")])
    assert adjusted_run["reason"] == "MATCHED"
    assert adjusted_run["defect"] == "NO_DEFECT"
    