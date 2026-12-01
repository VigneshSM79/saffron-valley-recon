"""Money going out: a PROPOSED Friday payment run.

This never pays anyone. It writes a ranked list with a reason per bill, for a
person to approve and upload to the bank. Rules, in order:

1. Never pay: bills not approved, duplicate bills, bills already paid
   (found in the bank statement), and any vendor whose bank details changed
   recently until someone confirms the change by phone.
2. MSME (Udyam) vendors: legal due date = bill date + min(agreed terms, 45 days)
   (MSMED Act 2006, s.15). Late payment costs compound interest at 3x the RBI
   bank rate (s.16) and the expense is disallowed for income tax until paid
   (Income Tax Act s.43B(h)). Vendors whose MSME status is unknown are treated
   as MSME until Purchase confirms.
3. Early-payment discounts: pay on the last run before the discount expires.
4. Everyone else: pay on the run just before the agreed due date - never
   early, never late. Stretching past agreed terms *is* paying late.
5. Pay only from the payment account while keeping the minimum balance
   (Rs 10 lakh in Northstar for salaries). If cash is short, MSME and
   overdue bills go first.
6. Short deliveries (GRN) are paid only for what was received.
"""
from __future__ import annotations

import re

import pandas as pd

from .receivables import _name_tokens, _tokens


def _compact(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _domain(s: str) -> str:
    m = re.search(r"@([A-Za-z0-9.-]+)", s or "")
    return m.group(1).lower() if m else ""


def _discount(text: str):
    m = re.search(r"(\d+(?:\.\d+)?)\s*%.*?within\s*(\d+)\s*day", text or "", re.I)
    return (float(m.group(1)), int(m.group(2))) if m else None


def _run_on_or_before(day: pd.Timestamp, run_date: pd.Timestamp) -> pd.Timestamp:
    """Last weekly run (same weekday as run_date) on or before `day`."""
    if day <= run_date:
        return run_date
    return run_date + pd.Timedelta(days=7 * ((day - run_date).days // 7))


def payment_run(bills, vendors, bank, settings) -> tuple[pd.DataFrame, dict]:
    run = pd.Timestamp(settings["payment_run_date"])
    next_run = pd.Timestamp(settings["next_payment_run_date"])
    msme_cap = settings["msme_max_days"]
    tol = settings["amount_tolerance"]
    vend = vendors.set_index("Vendor Code")
    debits = bank[bank["debit"] > 0]

    seen_invoice = {}
    rows = []
    for _, b in bills.sort_values("bill_date").iterrows():
        v = vend.loc[b["Vendor Code"]]
        notes, action, pay_amt, disc_amt = [], None, b["amount"], 0.0
        is_msme = bool(v["is_msme"]) or bool(v["msme_unknown"])
        msme_label = "Yes" if v["is_msme"] else ("Unknown - treated as MSME" if v["msme_unknown"] else "No")
        terms = int(v["terms"])
        legal_days = min(terms, msme_cap) if is_msme else terms
        due = b["bill_date"] + pd.Timedelta(days=legal_days)
        if is_msme and terms > msme_cap:
            notes.append(f"agreed terms {terms} days exceed the MSME legal limit; due in {msme_cap} days")

        key = (b["Vendor Code"], _compact(b["Vendor Invoice No"]))
        if key in seen_invoice:
            action = "DO NOT PAY"
            notes.insert(0, f"duplicate of {seen_invoice[key]} (same vendor invoice {b['Vendor Invoice No']})")
        else:
            seen_invoice[key] = b["Bill No"]

        if action is None:
            vt = _name_tokens(v["Vendor Name"])
            refs = [_compact(x) for x in (b["PO No"], b["Vendor Invoice No"]) if x]
            for _, d in debits.iterrows():
                if vt <= set(_tokens(d["description"])) and abs(d["debit"] - b["amount"]) <= tol \
                        and any(r and r in _compact(d["description"]) for r in refs):
                    action = "DO NOT PAY"
                    notes.insert(0, f"already paid on {d['date']:%d-%b-%Y} ({d['bank']} {d['ref']}: {d['description']})")
                    break

        if action is None and not b["Approved By"]:
            action = "HOLD"
            notes.insert(0, "bill not approved by anyone - get approval first")

        changed = v["Bank Details Changed On"]
        if action is None and changed:
            via = v["Change Requested Via"]
            msg = f"vendor bank account changed on {changed} via '{via}'"
            src, real = _domain(via), _domain(v["Accounts Email"])
            if src and real and src != real:
                msg += (f" - the request came from '{src}', NOT the vendor's registered domain '{real}'. "
                        "This looks like invoice fraud")
            old = re.search(r"old A/c ending (\d+)", via or "", re.I)
            if old and old.group(1) != str(v["Bank A/c (last 4)"]):
                msg += (f". The vendor master ALREADY shows the new account ending {v['Bank A/c (last 4)']} "
                        f"(old verified account ends {old.group(1)}) - anyone paying from the master today "
                        "would pay the new account. Revert the master until the change is confirmed")
            action = "HOLD"
            notes.insert(0, msg + ". Call the vendor on a known phone number (not from that email) "
                         "to confirm before paying anything")

        grn = re.search(r"(\d+)\s*of\s*(\d+)", b["GRN Note"] or "")
        if grn:
            got, ordered = int(grn.group(1)), int(grn.group(2))
            if got < ordered:
                pay_amt = round(b["amount"] * got / ordered, 2)
                notes.append(f"only {got} of {ordered} received (GRN) - pay Rs {pay_amt:,.0f}, "
                             f"raise debit note for Rs {b['amount'] - pay_amt:,.0f}")

        disc = _discount(v["Early Pay Discount"])
        disc_deadline = None
        if disc:
            disc_deadline = b["bill_date"] + pd.Timedelta(days=disc[1])

        priority = 9
        if action is None:
            if disc and run <= disc_deadline < next_run:
                disc_amt = round(pay_amt * disc[0] / 100, 2)
                pay_amt = round(pay_amt - disc_amt, 2)
                action, priority = "PAY", 3
                notes.append(f"take {disc[0]:g}% early-payment discount (saves Rs {disc_amt:,.0f}); "
                             f"discount ends {disc_deadline:%d-%b}, next run {next_run:%d-%b} is too late")
            elif disc and run <= disc_deadline:
                action = f"PAY ON {_run_on_or_before(disc_deadline, run):%d-%b-%Y}"
                notes.append(f"discount still open until {disc_deadline:%d-%b}; pay on a later run to keep cash longer")
            elif due <= run:
                action = "PAY"
                priority = 1 if is_msme else 4
                as_of = pd.Timestamp(settings["as_of_date"])
                if as_of < due < run:
                    notes.append(f"falls due {due:%d-%b-%Y}, BEFORE this Friday - release it off-cycle on "
                                 "the due date if possible; otherwise it is paid late on Friday")
                else:
                    notes.append(f"{'MSME - ' if is_msme else ''}overdue since {due:%d-%b-%Y}" if due < run
                                 else "due on the run date")
            elif due < next_run:
                action, priority = "PAY", 2 if is_msme else 5
                notes.append(f"due {due:%d-%b-%Y}, before the next run - pay now to avoid paying late")
            else:
                action = f"PAY ON {_run_on_or_before(due, run):%d-%b-%Y}"
                notes.append(f"due {due:%d-%b-%Y}; not paid early to keep cash (on time, never late)")
        elif action == "HOLD" and is_msme and due < run:
            notes.append(f"MSME bill overdue since {due:%d-%b-%Y}: interest at 3x RBI rate is running - "
                         "resolve the hold urgently")

        if is_msme and due < run and action in ("PAY", "HOLD"):
            notes.append("late MSME payment: interest under MSMED Act s.16 and tax disallowance "
                         "under s.43B(h) for micro/small suppliers if unpaid at year end")

        rows.append({
            "run_date": run.strftime("%Y-%m-%d"), "bill_no": b["Bill No"], "vendor_code": b["Vendor Code"],
            "vendor_name": v["Vendor Name"], "vendor_invoice_no": b["Vendor Invoice No"],
            "po_no": b["PO No"], "msme": msme_label, "bill_date": b["bill_date"].strftime("%Y-%m-%d"),
            "agreed_terms_days": terms, "due_date": due.strftime("%Y-%m-%d"),
            "days_overdue_on_run_date": max((run - due).days, 0),
            "bill_amount": b["amount"], "discount_taken": disc_amt,
            "amount_to_pay": pay_amt if action == "PAY" else 0.0,
            "action": action, "priority": priority,
            "pay_from": settings["payment_account"] if action == "PAY" else "",
            "vendor_bank_ac_last4": v["Bank A/c (last 4)"] if action == "PAY" else "",
            "approved_by": b["Approved By"], "reason": "; ".join(notes),
        })

    df = pd.DataFrame(rows)

    # cash check against the minimum balance
    pay_acct = settings["payment_account"]
    acct = bank[bank["bank"] == pay_acct]
    opening = settings.get("payment_account_opening_balance")
    if opening is None:
        opening = float(acct.sort_values(["date", "ref"]).iloc[-1]["balance"]) if len(acct) else 0.0
        bal_note = f"latest {pay_acct} closing balance in the statements ({acct['date'].max():%d-%b-%Y})"
    else:
        bal_note = "balance entered in settings"
    floor = settings["min_balance_payment_account"]
    available = opening - floor
    df = df.sort_values(["priority", "due_date"]).reset_index(drop=True)
    running = opening
    after = []
    for i, r in df.iterrows():
        if r["action"] == "PAY":
            if running - r["amount_to_pay"] < floor:
                df.at[i, "action"] = "DEFER - not enough cash above minimum balance"
                df.at[i, "reason"] += "; deferred: paying would take the account below the minimum balance"
                df.at[i, "amount_to_pay"] = 0.0
            else:
                running -= r["amount_to_pay"]
        after.append(round(running, 2) if df.at[i, "action"] == "PAY" else None)
    df["balance_after_payment"] = after
    pay_mask = df["action"] == "PAY"
    df.insert(0, "pay_order", "")
    df.loc[pay_mask, "pay_order"] = [str(i) for i in range(1, int(pay_mask.sum()) + 1)]
    pay_rows = df[pay_mask]
    summary = {
        "payment_account": pay_acct, "opening_balance": round(opening, 2), "opening_balance_basis": bal_note,
        "minimum_balance": floor, "available_to_pay": round(available, 2),
        "total_to_pay": round(pay_rows["amount_to_pay"].sum(), 2),
        "closing_balance_after_run": round(running, 2),
        "discounts_taken": round(pay_rows["discount_taken"].sum(), 2),
        "held_amount": round(df.loc[df["action"] == "HOLD", "bill_amount"].sum(), 2),
    }
    return df, summary
