"""Checks the tricky cases in the November data. Run: python -m pytest -q"""
import shutil
from pathlib import Path

import pandas as pd
import pytest

from recon.engine import run_all
from recon.loaders import gstin_is_valid
from recon.receivables import invoice_refs

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="module")
def out():
    return run_all(DATA)


def row(out, ref):
    m = out["matches"]
    return m[m["bank_ref"] == ref].iloc[0]


def test_refs():
    assert invoice_refs("NEFT CR-VIDARBHA TRADING CO-INV0988 REPAY") == ["INV-0988"]
    assert invoice_refs("NEFT PATIL AND SONS NGP-91") == ["NGP-0091"]
    assert invoice_refs("KM INV 1017") == ["INV-1017"]


def test_gstin():
    assert gstin_is_valid("27AAJFS2231K1Z3")
    assert not gstin_is_valid("27AABFW1234K1Z")


def test_every_credit_has_a_status(out):
    assert out["matches"]["status"].ne("").all()


def test_non_customer_money_excluded(out):
    for ref in ["NSB-006", "NSB-018", "CSB-005"]:
        assert row(out, ref)["status"] == "Not customer money"


def test_bounced_cheque_reversed_and_repayment_matched(out):
    assert row(out, "NSB-005")["status"].startswith("Reversed")
    assert row(out, "NSB-019")["matched_invoices"] == "INV-0988"


def test_one_payment_three_invoices(out):
    assert row(out, "NSB-008")["matched_invoices"] == "INV-1007; INV-1008; INV-1033"


def test_tds_and_discounts(out):
    assert row(out, "NSB-009")["tds_amount"] == 250
    assert row(out, "NSB-014")["status"] == "Matched"          # discount within 10 days
    assert row(out, "NSB-003")["status"] == "Needs a person"   # discount taken late


def test_duplicate_payment_held_as_credit(out):
    r = row(out, "NSB-013")
    assert r["status"] == "Needs a person" and r["unapplied_amount"] == 73500


def test_wrong_invoice_reference_corrected(out):
    assert row(out, "NSB-016")["matched_invoices"] == "INV-1034"


def test_unapproved_credit_note_is_disputed(out):
    a = out["ageing"]
    assert a.loc[a["document"] == "INV-0995", "disputed_amount"].iloc[0] == 105000


def test_paid_in_parts(out):
    assert row(out, "NSB-012")["status"] == "Matched"
    assert row(out, "NSB-020")["status"] == "Matched"


def test_branch_invoice_total_corrected(out):
    assert row(out, "CSB-003")["status"] == "Matched"


def test_tally_duplicate_counted_once(out):
    a = out["ageing"]
    assert (a["document"] == "INV-1027").sum() == 1


def test_receivable_total(out):
    assert out["headline"]["gross_receivable"] == 1356390.0


def test_payment_run_safety(out):
    p = out["payment_run"].set_index("bill_no")
    assert p.loc["B-503", "action"] == "DO NOT PAY"   # already paid
    assert p.loc["B-512", "action"] == "DO NOT PAY"   # already paid
    assert p.loc["B-509", "action"] == "DO NOT PAY"   # duplicate bill
    assert p.loc["B-510", "action"] == "HOLD"         # not approved
    assert p.loc["B-506", "action"] == "HOLD"         # bank change from look-alike domain
    assert p.loc["B-513", "amount_to_pay"] == 69000   # 46 of 50 bags
    assert p.loc["B-515", "amount_to_pay"] == 235200  # 2% discount
    s = out["payment_summary"]
    assert s["closing_balance_after_run"] >= s["minimum_balance"]


def test_new_input_changes_result(tmp_path):
    """Drop a new bank line in and the output changes - no code edits."""
    d = tmp_path / "data"
    shutil.copytree(DATA, d)
    extra = d / "bank" / "northstar_extra.csv"
    extra.write_text("Txn Date,Description,Ref No,Value Date,Withdrawal Amt,Deposit Amt,Closing Balance\n"
                     "30/11/2026,NEFT CR-KAVERI MART LLP-INV1041,NSB-099,30/11/2026,,67200.00,1927950.55\n")
    out2 = run_all(d)
    assert out2["headline"]["gross_receivable"] == 1356390.0 - 67200
