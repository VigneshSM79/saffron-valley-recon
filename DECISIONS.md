# DECISIONS.md - what I built, what I didn't, and why

Client: Meera Iyer, CFO, Saffron Valley Foods. Board review: Wednesday 2 Dec 2026.
Time box: one evening (about 4 hours).

## 1. What I built first, and why

Meera asked for nine things. I had one evening, so I ranked them by **what the board sees on
Wednesday** and **what can lose money on Friday**.

| # | Built | Why this order |
|---|---|---|
| 1 | **Match every November bank credit (both banks) to invoices**, with a status and a plain-English reason per line | Everything else depends on it. You can't know who owes what until you know what was paid. |
| 2 | **Who owes what as of 30 Nov** (invoice-level ageing + customer summary) | This is the number Meera presents to the board on Wednesday, and she doesn't trust the current one. |
| 3 | **Friday payment run as a proposal** (`friday_payment_run.csv`) | Friday is 3 days away and the open bills include money-losing traps: 2 bills already paid, 1 duplicate, 1 likely fraud. |
| 4 | **Stop-supply recommendation** and an **honest DSO view** | Small additions once 1 and 2 existed. Both are advice only. |

All of it is in one read-only web page that recalculates when an input file changes.

## 2. Where I said "not like that" (and what I did instead)

| Meera asked | What I did | Why |
|---|---|---|
| "100% automatic matching, nobody touches it again" | **19 of 22** customer receipts match automatically. **3 go to a person**, each with the reason and a suggested action. | The 3 are real business decisions: a duplicate payment (refund or adjust?), an unapproved credit-note deduction (accept or chase?), and a discount taken late. Auto-guessing these would hide Rs 1.8 lakh of decisions. The goal is "nobody re-does the matching". It can't be "nobody ever decides". |
| "Post the receipts straight into Tally" | **Not built.** `matches.csv` is the posting list a person approves. | The brief says the tool must never post to a ledger. Next step: export a Tally XML import for approved lines only. |
| "Pay every approved vendor bill automatically from Friday" | **A proposal file**, ranked, with a reason per bill. A person uploads it to the bank. | The brief says never move money. Also, this week's list contains Rs 5.19 lakh of bills that must **not** be paid (already paid / duplicate) and Rs 2.62 lakh to a vendor whose bank details were changed by a look-alike email domain. |
| "Never pay late, take every discount, stretch everyone else to 60 days" | Pay **MSME** by min(terms, 45 days). Take discounts on the last run before they expire. Pay everyone else on the run **just before their agreed due date**: never early, never late. | Stretching an MSME past 45 days breaks the **MSMED Act 2006 s.15**. It costs compound interest at 3x the RBI rate (s.16), and the expense is **disallowed for income tax until paid (s.43B(h))**. Stretching anyone past their *agreed* terms **is** paying late, which contradicts "never pay late". To get 60 days legitimately, renegotiate terms with the large vendors. Bharat Cartons is already on 60. |
| "Cut DSO from 36 to 25 days by 31 Dec - confirm you can deliver it" | **I can't honestly confirm it.** The page shows what it would take. | Measured invoice by invoice, receivables are Rs 13.56 lakh against Rs 24.85 lakh of credit sales in the last 91 days, about 50 days on that method. Hitting 25 days means collecting roughly **Rs 6.7 lakh more than normal in one month**. Metro's largest invoice (Rs 4.73 lakh) is not even due until 1 Jan. The tool provides the levers: weekly overdue list, dispute list, stop-supply list. |
| "Make it run live on the bank API" | Built a **file adapter**: any statement dropped in `data/bank/` with the same columns is picked up. | There is no API spec yet ("soon"). When it exists, a small job writes the API data to that folder (or calls `run_all`) and nothing else changes. |
| "Which distributors do we stop supplying from Monday?" | A **recommendation** list with the rule shown. | Stopping supply is a commercial decision for Sales and the CFO. Key accounts (Metro) are escalated, not auto-stopped. |
| "Ignore the credit notes file" + "only approved ones count" | Approved CNs reduce the invoice. Unapproved ones are **ignored**. If a customer *deducted* an unapproved CN anyway, it is shown as a **dispute**. | Metro paid Rs 4.2 lakh against a Rs 5.25 lakh invoice, citing CN-0042 (no approver). Per Meera's rule, Metro still owes Rs 1.05 lakh. Sales must approve the CN or chase it. |

## 3. The numbers for the board

| | Amount |
|---|---|
| Team's figure | Rs 15,40,800 |
| **Customers owe us (open invoices, 30 Nov)** | **Rs 13,56,390** |
| of which disputed (Metro CN-0042 Rs 1,05,000 + Godavari late discount Rs 1,680) | Rs 1,06,680 |
| Customer money we hold (Patil paid INV-1012 twice) | Rs 73,500 |
| **Net** | **Rs 12,82,890** |
| TDS deducted by Deccan (claim from the government, not the customer) | Rs 430 |

**How the team got Rs 15,40,800.** It is exactly the Tally sales register total
(Rs 32,72,640, with INV-1027 counted twice) minus *every* Northstar deposit from 1 to 27 Nov
(Rs 17,31,840). That counts interest, a GST refund, a bounced cheque and a double payment as
collections. It ignores Coastal bank, the 28-30 Nov receipts and the Nagpur branch invoices.
Meera's instinct that the number is wrong is right. But the true number is **lower**, not higher.

## 4. Matching rules (in the order they run)

Every rule writes its reason into `matches.csv`. Nothing is hard-coded to a transaction.

1. **Not customer money:** bank interest, GST refunds, transfers between our own accounts
   (account numbers in `settings.json`, or SWEEP/TRF).
2. **Bounced cheque:** a credit with cheque no. X, followed by a debit `CHQ RTN-X` for the same
   amount, is reversed. A later "REPAY CHQ X" is a new payment.
3. **Who paid:** customer name tokens (SRI = SHREE, ENT = ENTERPRISES, &/AND, PVT/LTD ignored).
   Records with the **same GSTIN are one company**. "Group company of ..." in the master notes is
   an alias (Kaveri Holdings pays for Kaveri Mart). A contact person's name identifies personal
   UPI payments (RAMESH K = Ramesh Kulkarni, Om Sai).
4. **Invoice number on the bank line** (INV0988, INV 1009, NGP87, NGP-91):
   - exact amount -> matched
   - short by **TDS** (0.1/1/2/10% of taxable value) -> matched, TDS recorded
   - short by the customer's **early-payment discount** -> matched only if paid within the window, otherwise a person decides
   - short by an **unapproved credit note** -> person decides, amount shown as disputed
   - invoice **already paid** -> duplicate payment, held as customer credit
   - invoice belongs to **another customer** -> reference ignored, match by amount
5. **No usable reference:** match if the amount equals exactly one combination of that
   customer's open invoices (oldest first, up to 6 invoices). Konkan's Rs 1,40,000 = 3 invoices.
   If several combinations fit, a person decides.
6. **Paid in parts:** leftover payments from the same customer that together clear an invoice
   (UPI Rs 14,750 + "BAL INV1023" Rs 11,500 = INV-1023).
7. Anything else -> **Needs a person**, held as customer credit.

## 5. Assumptions (please correct any that are wrong)

1. **The Tally sales register = every invoice unpaid at 1 Nov, plus November sales.** There are
   no receipts before November in the files, and the November receipts pay invoices back to July
   (INV-0988), so I treat all listed invoices as open on 1 Nov.
2. **Shree Balaji credit days = 30.** C13 "Sri Balaji Traders Pvt Ltd" has the same GSTIN as C01,
   so it is the same company. C13 was added by Sales in Oct 2026 with 45 days and no approval,
   so I use the original record (30 days). This puts INV-1029 5 days overdue. With 45 it would
   not be due yet. Finance should delete C13 and confirm the terms in writing.
3. **NGP-0089 printed total is wrong.** The lines + GST add to Rs 55,020, not the printed
   Rs 57,020. Ganesh paid Rs 55,020, so I use the correct sum. The branch must issue a corrected
   invoice.
4. **NGP-0091 is an image scan.** I keyed it into `branch_invoices_manual.csv` from the scan;
   it needs a person to verify. It matches Patil's Coastal payment exactly. Note: it carries 12% GST
   while the other branch invoices are 5%. That is a tax check for the branch.
5. **NGP-0090 (Wardha Kirana Stores, Rs 21,000)** is a real receivable but the customer is not
   in the master and the GSTIN is invalid (14 characters, fails the check digit). It is shown
   as "Unverified customer". Verify before chasing or supplying again.
6. **INV-1027 appears twice in Tally** with identical values. It is counted once.
7. **TDS:** Deccan's short payments equal exactly 0.1% of taxable value (s.194Q, as its master
   note says), so they count as paid. The Rs 430 is claimed against Form 26AS, not from Deccan.
8. **Godavari's terms are "2/10 net 30".** INV-1038 was paid in 7 days, so the discount is fine.
   INV-1018 was paid in 24 days, so the Rs 1,680 discount was not earned.
9. **Payments go out from Northstar only** (Coastal is the collections account). The available
   cash is the last Northstar balance in the statements (Rs 18,60,750.55 on 30 Nov) minus the
   Rs 10 lakh floor. Anyone can type Friday morning's real balance into the page.
10. **MSME:** Nashik and Sharma are MSME (Meera's email). Kisan and Bharat are large. Rathi is
    Micro. A vendor still marked "Unknown" is treated as MSME (the safe side). Deccan Logistics
    is "No" in the master.
11. **The payment run is Friday 4 Dec 2026**, with the next run on 11 Dec. A bill is paid this Friday if
    it is overdue, falls due before the next run, or its discount ends before the next run.
12. **"Stop supplying" rule:** undisputed amount more than 30 days past due -> hold (key accounts
    escalate to the CFO). A bounced cheque this month -> supply only against cleared funds.
13. **Kisan's 2% discount** is worked out on the full bill amount including GST (Rs 2,40,000 -> Rs 4,800).
    If Kisan only allows it on the taxable value, the saving is slightly smaller. Confirm with Kisan.
14. **Vidarbha's bounced cheque** cost Rs 590 in bank charges (NSB-D009). I suggest recovering it
    from Vidarbha.
15. **s.43B(h)** (tax disallowance) applies to **micro and small** enterprises. Nashik's and Sharma's
    exact category (micro/small/medium) is not in the files. Purchase should record it.
16. **Statement integrity:** I re-added every running balance in both statements, with no gaps.
    Northstar 1 Nov opening Rs 16,00,210.55 -> 30 Nov Rs 18,60,750.55. Coastal Rs 3,12,450 -> Rs 8,75,850.
    The Rs 2,00,000 sweep out of Northstar on 28 Nov matches the Rs 2,00,000 into Coastal the same day.
17. The **Coastal PDF** prints one amount per row. Debit vs credit is decided by the running
    balance, so it works for debits too.

## 6. Friday 4 Dec proposal (summary)

| Bill | Vendor | Action | Amount | Why |
|---|---|---|---|---|
| B-513 | Rathi Chillies (MSME) | PAY | 69,000 | Overdue since 25 Nov. Only 46 of 50 bags received, so pay pro-rata and raise a debit note for 6,000 |
| B-511 | Nashik Spice Mills (MSME) | PAY | 3,18,000 | Due **2 Dec**, which is before Friday. Release it off-cycle on 2 Dec if possible |
| B-515 | Kisan Agro Oils | PAY | 2,35,200 | Take the 2% discount (saves 4,800). It expires 5 Dec |
| B-508 | Deccan Logistics | PAY | 42,500 | Overdue since 28 Nov |
| B-509 | Deccan Logistics | DO NOT PAY | - | Duplicate of B-508 (same invoice DL/1187) |
| B-503 | Nashik Spice Mills | DO NOT PAY | - | Already paid 15 Nov (NSB-D014, PO 3312) |
| B-512 | Kisan Agro Oils | DO NOT PAY | - | Already paid 28 Nov (NSB-D029, KAO541) |
| B-506, B-514 | Sharma Packaging (MSME) | HOLD | (2,62,000) | Bank account "changed" on 24 Nov by email from **sharma-packagng.in**, a look-alike of the real domain sharmapackaging.in. **The vendor master already shows the new account (ending 9921) instead of the old verified one (ending 4410)**, so a normal Friday run would have paid the fraudster. Revert the master and call Sharma on a known number. B-506 is overdue, so resolve it this week |
| B-510 | Bharat Cartons | HOLD | (1,26,000) | Not approved by anyone |

Total to pay **Rs 6,64,700**. Northstar after the run: **Rs 11,96,051**, above the Rs 10 lakh floor.

## 7. Output file columns

The hand-in form did not show a column list, so these are my choices.

- **matches.csv:** one row per November bank credit (both banks).
  Columns: bank, txn_date, bank_ref, description, amount, status, needs_person, customer_code,
  customer_name, matched_invoices, applied_detail, applied_amount, tds_amount, discount_amount,
  unapplied_amount, match_rule, reason, suggested_action.
- **ageing.csv:** one row per open invoice, plus unapplied customer credits as negative rows.
  Columns: customer_code, customer_name, document, document_type, source, doc_date, credit_days,
  due_date, invoice_amount, amount_due_after_credit_notes, received, tds_deducted,
  discount_allowed, open_amount, disputed_amount, days_since_invoice, days_past_due,
  ageing_bucket, status, notes.
- **friday_payment_run.csv:** one row per open vendor bill.
  Columns: pay_order, run_date, bill_no, vendor_code, vendor_name, vendor_invoice_no, po_no,
  msme, bill_date, agreed_terms_days, due_date, days_overdue_on_run_date, bill_amount,
  discount_taken, amount_to_pay, action, priority, pay_from, vendor_bank_ac_last4, approved_by,
  reason, balance_after_payment.
- **customer_summary.csv** (extra): per customer totals and the stop-supply recommendation.

## 8. What I would do next (in order)

1. Get Meera's answers on the 3 "needs a person" lines and assumptions 2 and 5.
2. Tally XML export of approved receipts (human-approved posting, never automatic).
3. Bank-file export of the approved Friday run (still uploaded by a person, with maker-checker).
4. A vendor bank-change control: changes are only accepted after a call-back, logged in the master.
5. Fix the masters: delete C13, add Wardha Kirana with a valid GSTIN, update MSME flags.
6. Bank API connector once the spec exists. It writes to `data/bank/`, with the same pipeline.
7. A weekly collections list per salesperson. That is the real DSO lever.
