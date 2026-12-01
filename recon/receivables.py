"""Money coming in: match every bank credit to invoices, then age what is left.

Rules are general (no transaction is hard-coded). Every decision writes a plain
English reason so a person can check it. Nothing here posts to Tally or moves
money - outputs are files for a person to approve.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

import pandas as pd

STATUS_MATCHED = "Matched"
STATUS_REVIEW = "Needs a person"
STATUS_NOT_CUSTOMER = "Not customer money"
STATUS_REVERSED = "Reversed (cheque bounced)"

_STOP = {"PVT", "PRIVATE", "LTD", "LIMITED", "LLP", "CO", "COMPANY", "AND", "THE", "MS"}
_SYN = {"SRI": "SHREE", "SHRI": "SHREE", "ENT": "ENTERPRISES", "ENTS": "ENTERPRISES",
        "DISTRIBUTOR": "DISTRIBUTORS", "DIST": "DISTRIBUTION"}
_GENERIC_CONTACT = {"ACCOUNTS", "PAYABLE", "DESK", "PAYMENTS", "VENDOR", "FINANCE"}


def _tokens(text: str) -> list[str]:
    t = re.sub(r"[^A-Z0-9]+", " ", text.upper().replace("&", " AND "))
    return [_SYN.get(w, w) for w in t.split()]


def _name_tokens(name: str) -> set[str]:
    return {w for w in _tokens(name) if w not in _STOP}


def invoice_refs(description: str) -> list[str]:
    d = description.upper()
    refs = [f"INV-{int(n):04d}" for n in re.findall(r"\bINV[\s-]*(\d{3,4})\b", d)]
    refs += [f"NGP-{int(n):04d}" for n in re.findall(r"\bNGP[\s-]*(\d{1,4})\b", d)]
    return list(dict.fromkeys(refs))


# ----------------------------------------------------------------- parties
class PartyBook:
    """Who is who: customer records grouped by GSTIN, plus aliases and contacts."""

    def __init__(self, customers: pd.DataFrame):
        self.c = customers.set_index("Customer Code")
        self.patterns = []  # (party, tokens, kind, label)
        for code, r in self.c.iterrows():
            party = r["party"]
            self.patterns.append((party, _name_tokens(r["Customer Name"]), "name", r["Customer Name"]))
            m = re.search(r"group company of (.+)", r["Notes"], re.I)
            if m:
                alias = m.group(1).strip().rstrip(".")
                self.patterns.append((party, _name_tokens(alias), "group company", alias))
        self.contacts = []
        for code, r in self.c.iterrows():
            toks = _tokens(r["Contact Person"])
            if len(toks) >= 2 and not (set(toks) & _GENERIC_CONTACT):
                self.contacts.append((r["party"], toks[0], toks[-1], r["Contact Person"]))
        self.by_gstin = {r["GSTIN"]: r["party"] for _, r in self.c.iterrows()}

    def name(self, party: str) -> str:
        return self.c.loc[party, "Customer Name"] if party in self.c.index else party

    def credit_days(self, party: str) -> int | None:
        return int(self.c.loc[party, "Credit Days"]) if party in self.c.index else None

    def notes(self, party: str) -> str:
        return self.c.loc[party, "Notes"] if party in self.c.index else ""

    def identify(self, description: str) -> tuple[str | None, str]:
        """Return (party, how we know). None if not sure."""
        desc = set(_tokens(description))
        full = {}
        for party, toks, kind, label in self.patterns:
            if toks and toks <= desc:
                # longer names win (more specific)
                if party not in full or len(toks) > full[party][0]:
                    full[party] = (len(toks), kind, label)
        if len(full) == 1:
            party, (_, kind, label) = next(iter(full.items()))
            if kind == "name":
                return party, f"payer name matches customer '{label}'"
            return party, f"payer '{label}' is the {kind} of {self.name(party)} (per customer master notes)"
        if len(full) > 1:
            best = max(v[0] for v in full.values())
            top = [p for p, v in full.items() if v[0] == best]
            if len(top) == 1:
                return top[0], f"payer name matches customer '{full[top[0]][2]}'"
            return None, "payer name fits more than one customer: " + ", ".join(self.name(p) for p in top)
        hits = []
        for party, first, last, label in self.contacts:
            if (first in desc and (last in desc or last[0] in desc)) or (first[0] in desc and last in desc):
                hits.append((party, label))
        if len({h[0] for h in hits}) == 1:
            party, label = hits[0]
            return party, (f"payer looks like {label}, the contact person of {self.name(party)} "
                           "(paid from a personal account)")
        return None, "payer name not found in customer master"


# ------------------------------------------------------------------ invoices
@dataclass
class OpenItem:
    inv: str
    party: str
    party_name: str
    date: pd.Timestamp
    taxable: float
    printed_total: float
    expected: float              # what the customer should pay (after approved CNs)
    source: str
    in_tally: bool
    applied: float = 0.0
    tds: float = 0.0
    discount: float = 0.0
    disputed: float = 0.0
    notes: list = field(default_factory=list)
    paid_by: list = field(default_factory=list)

    @property
    def remaining(self) -> float:
        return round(self.expected - self.applied - self.tds - self.discount, 2)


def build_open_items(sales, branch, credit_notes, book: PartyBook):
    items: dict[str, OpenItem] = {}
    unknown = []
    frames = [sales] + ([branch] if branch is not None and len(branch) else [])
    for df in frames:
        for _, r in df.iterrows():
            party = book.by_gstin.get(r["Party GSTIN"])
            notes = []
            if party is None:
                party = f"NEW:{r['Party Name']}"
                notes.append("customer not in customer master")
                if not r.get("gstin_valid", True):
                    notes.append(f"buyer GSTIN '{r['Party GSTIN']}' is invalid")
                unknown.append(r["Voucher No"])
            total = float(r.get("computed_total", r["Invoice Total"]))
            if abs(total - float(r["Invoice Total"])) > 0.5:
                notes.append(f"printed total Rs {r['Invoice Total']:,.0f} is wrong; taxable + GST = Rs {total:,.0f}")
            if not r["in_tally"]:
                notes.append("not in Tally yet - branch invoice must be booked")
            items[r["Voucher No"]] = OpenItem(
                inv=r["Voucher No"], party=party,
                party_name=book.name(party) if not party.startswith("NEW:") else r["Party Name"],
                date=r["date"], taxable=float(r["Taxable Value"]), printed_total=float(r["Invoice Total"]),
                expected=total, source=r["source"], in_tally=bool(r["in_tally"]), notes=notes)
    for _, cn in credit_notes.iterrows():
        it = items.get(cn["Against Invoice"])
        if it is None:
            continue
        if cn["approved"]:
            it.expected = round(it.expected - cn["amount"], 2)
            it.notes.append(f"approved credit note {cn['CN No']} Rs {cn['amount']:,.0f} ({cn['Reason']})")
    return items


# ------------------------------------------------------------------ matching
@dataclass
class CreditResult:
    bank: str
    date: pd.Timestamp
    ref: str
    description: str
    amount: float
    status: str = ""
    party: str = ""
    party_name: str = ""
    allocations: list = field(default_factory=list)   # (inv, amount)
    tds: float = 0.0
    discount: float = 0.0
    unapplied: float = 0.0
    rule: str = ""
    reasons: list = field(default_factory=list)
    action: str = ""
    pending: bool = False


def _close(a, b, tol):
    return abs(a - b) <= tol


def _discount_terms(notes: str):
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+)\s*net\s*(\d+)", notes, re.I)
    return (float(m.group(1)), int(m.group(2))) if m else None


def _explain_short(it: OpenItem, diff: float, pay_date, book, credit_notes, settings):
    tol = settings["amount_tolerance"]
    for r in settings["tds_rates"]:
        if _close(diff, round(it.taxable * r, 2), tol):
            return "tds", f"short Rs {diff:,.2f} = TDS at {r*100:g}% of taxable value (customer pays this to the government for us)"
    terms = _discount_terms(book.notes(it.party))
    if terms:
        pct, days = terms
        if _close(diff, round(it.expected * pct / 100, 2), tol):
            age = (pay_date - it.date).days
            if age <= days:
                return "discount_ok", f"short Rs {diff:,.2f} = {pct:g}% early-payment discount, paid in {age} days (allowed within {days})"
            return "discount_late", (f"customer took the {pct:g}% early-payment discount (Rs {diff:,.2f}) but paid after "
                                     f"{age} days; discount only allowed within {days} days")
    cn = credit_notes[(credit_notes["Against Invoice"] == it.inv) & (~credit_notes["approved"])]
    for _, c in cn.iterrows():
        if _close(diff, c["amount"], tol):
            return "unapproved_cn", (f"customer deducted Rs {diff:,.2f} using credit note {c['CN No']} ({c['Reason']}), "
                                     "which nobody approved - so it does not count")
    return None, f"paid Rs {diff:,.2f} less than due, no rule explains it"


def _apply(res: CreditResult, it: OpenItem, amt: float):
    amt = round(amt, 2)
    it.applied = round(it.applied + amt, 2)
    it.paid_by.append(f"{res.bank} {res.ref}")
    res.allocations.append((it.inv, amt))
    for n in it.notes:
        if n.startswith("approved credit note") or n.startswith("printed total"):
            res.reasons.append(f"{it.inv}: {n}")
    if not it.in_tally:
        res.reasons.append(f"{it.inv} is a branch invoice not yet in Tally")
        todo = f"Book {it.inv} in Tally (branch invoice) so this receipt can be posted"
        res.action = f"{res.action}; {todo}" if res.action else todo


def _subset_match(amount, candidates, tol, max_size=6):
    """Find the unique set of open invoices that adds up to the amount."""
    found = []
    cands = candidates[:15]
    for k in range(1, min(max_size, len(cands)) + 1):
        for combo in itertools.combinations(cands, k):
            if _close(sum(c.remaining for c in combo), amount, tol):
                found.append(combo)
        if found:
            break
    return found


def _settle_invoice(res, it, pay_date, book, credit_notes, settings, amount):
    """Apply one payment to one invoice, explaining any difference."""
    tol = settings["amount_tolerance"]
    due = it.remaining
    if _close(amount, due, tol):
        _apply(res, it, amount)
        return STATUS_MATCHED, "exact amount"
    if amount > due:
        _apply(res, it, due)
        res.unapplied = round(amount - due, 2)
        return STATUS_REVIEW, f"paid Rs {res.unapplied:,.2f} more than due on {it.inv} - extra kept as customer credit"
    diff = round(due - amount, 2)
    kind, why = _explain_short(it, diff, pay_date, book, credit_notes, settings)
    _apply(res, it, amount)
    res.reasons.append(why)
    if kind == "tds":
        it.tds = round(it.tds + diff, 2); res.tds = diff
        return STATUS_MATCHED, "invoice + TDS"
    if kind == "discount_ok":
        it.discount = round(it.discount + diff, 2); res.discount = diff
        return STATUS_MATCHED, "invoice + early-payment discount"
    if kind in ("discount_late", "unapproved_cn"):
        it.disputed = round(it.disputed + diff, 2)
        it.notes.append(why)
        res.action = f"Decide: accept the Rs {diff:,.0f} deduction (raise approved credit note) or chase customer for it"
        return STATUS_REVIEW, "short payment - deduction not allowed"
    res.pending = True
    return STATUS_REVIEW, "part payment"


def match_credits(bank, items: dict, book: PartyBook, credit_notes, settings):
    tol = settings["amount_tolerance"]
    own = settings["own_account_numbers"]
    debits = bank[bank["debit"] > 0]
    results: list[CreditResult] = []

    for _, b in bank[bank["credit"] > 0].iterrows():
        d = b["description"]
        du = d.upper()
        res = CreditResult(bank=b["bank"], date=b["date"], ref=b["ref"], description=d, amount=b["credit"])
        results.append(res)

        # 1. money that is not from customers
        if du.startswith("INT CR") or "INTEREST" in du:
            res.status, res.rule = STATUS_NOT_CUSTOMER, "bank interest"
            res.reasons.append("interest paid by the bank - other income, not a customer payment")
            continue
        if any(acct in du for acct in own) or "SWEEP" in du or re.search(r"\bTRF\b", du):
            res.status, res.rule = STATUS_NOT_CUSTOMER, "transfer between own accounts"
            res.reasons.append("moving money between Saffron's own bank accounts is not a collection")
            continue
        if "REFUND" in du and ("GST" in du or "CBIC" in du or "TAX" in du):
            res.status, res.rule = STATUS_NOT_CUSTOMER, "tax refund"
            res.reasons.append("GST refund from the government - not a customer payment")
            continue

        party, how = book.identify(d)
        refs = invoice_refs(d)
        if party is None and refs:
            owners = {items[r].party for r in refs if r in items}
            if len(owners) == 1:
                party = owners.pop()
                how = f"payer name not recognised; invoice number {', '.join(refs)} belongs to {book.name(party)}"
        if party:
            res.party, res.party_name = party, book.name(party) if not party.startswith("NEW:") else party[4:]
            res.reasons.append(how)

        # 2. bounced cheque: a later debit 'CHQ RTN-<no>' for the same amount reverses it
        chq = re.search(r"CHQ\s*(?:DEP\s*)?[-\s]*(\d{4,})", du)
        if chq and "REPAY" not in du:
            rtn = debits[debits["description"].str.upper().str.contains(f"CHQ RTN-{chq.group(1)}")
                         & (debits["debit"].sub(b["credit"]).abs() <= tol) & (debits["date"] >= b["date"])]
            if len(rtn):
                r0 = rtn.iloc[0]
                res.status, res.rule = STATUS_REVERSED, "cheque bounced"
                res.reasons.append(f"cheque {chq.group(1)} bounced on {r0['date']:%d-%b} ({r0['ref']}: "
                                   f"{r0['description']}) - money never arrived")
                res.action = "None for this line. Watch this customer: bounced cheque this month."
                fee = debits[debits["description"].str.upper().str.contains("CHQ RTN CHARGES")
                             & (debits["date"] == r0["date"])]
                if len(fee):
                    res.action += (f" Recover the Rs {fee['debit'].sum():,.0f} bounce charges the bank "
                                   f"took ({fee['ref'].iloc[0]}) from the customer.")
                continue

        if not party:
            res.status, res.rule = STATUS_REVIEW, "unknown payer"
            res.action = "Find out who paid (ask bank for remitter details) before applying"
            continue

        open_for_party = sorted([i for i in items.values() if i.party == party and i.remaining > tol],
                                key=lambda i: i.date)

        # 3. the bank line quotes invoice numbers
        valid_refs = [r for r in refs if r in items]
        wrong_party = [r for r in valid_refs if items[r].party != party]
        own_refs = [r for r in valid_refs if items[r].party == party]
        if wrong_party:
            res.reasons.append(f"quoted {', '.join(wrong_party)} but that invoice belongs to "
                               f"{', '.join(items[r].party_name for r in wrong_party)} - reference ignored")
        unknown_refs = [r for r in refs if r not in items]
        if unknown_refs:
            res.reasons.append(f"quoted {', '.join(unknown_refs)} which is not in Tally or branch invoices")

        if own_refs:
            already_paid = [r for r in own_refs if items[r].remaining <= tol]
            if already_paid and len(already_paid) == len(own_refs):
                res.status, res.rule = STATUS_REVIEW, "duplicate payment"
                res.unapplied = res.amount
                prev = "; ".join(sorted({p for r in already_paid for p in items[r].paid_by}))
                res.reasons.append(f"{', '.join(already_paid)} was already fully paid by {prev} - "
                                   "this looks like the same invoice paid twice")
                res.action = (f"Call {res.party_name}: refund Rs {res.amount:,.0f} or adjust it against their "
                              "next invoices. Held as customer credit until then.")
                continue
            targets = [items[r] for r in own_refs if items[r].remaining > tol]
            if len(targets) == 1:
                res.status, res.rule = _settle_invoice(res, targets[0], b["date"], book, credit_notes,
                                                       settings, res.amount)
                res.rule = "invoice number on bank line + " + res.rule
                continue
            due = sum(t.remaining for t in targets)
            if _close(due, res.amount, tol):
                for t in targets:
                    _apply(res, t, t.remaining)
                res.status, res.rule = STATUS_MATCHED, "invoice numbers on bank line + exact total"
                continue
            # fall through to amount matching below

        # 4. no usable reference: match by amount among this customer's open invoices
        combos = _subset_match(res.amount, open_for_party, tol)
        if len(combos) == 1:
            combo = combos[0]
            for t in combo:
                _apply(res, t, t.remaining)
            res.status = STATUS_MATCHED
            res.rule = ("exact amount of one open invoice" if len(combo) == 1
                        else f"exact total of {len(combo)} open invoices")
            if wrong_party:
                res.reasons.append("matched on payer + exact amount instead")
            continue
        if len(combos) > 1:
            res.status, res.rule = STATUS_REVIEW, "more than one possible match"
            res.reasons.append("amount fits several invoice combinations: " +
                               " | ".join("+".join(t.inv for t in c) for c in combos[:4]))
            res.action = "Ask customer for the remittance advice"
            continue
        res.status, res.rule, res.pending = STATUS_REVIEW, "no invoice fits this amount", True

    _second_pass(results, items, settings)
    for res in results:
        if res.status == STATUS_REVIEW and not res.action:
            if res.allocations and res.pending:
                inv = res.allocations[-1][0]
                res.action = f"Confirm with customer: Rs {items[inv].remaining:,.0f} still open on {inv}"
            elif res.pending:
                res.unapplied = res.amount
                res.action = "Ask customer which invoice this pays; held as customer credit meanwhile"
    return results


def _second_pass(results, items, settings):
    """Payments in parts: unexplained payments from the same customer that
    together clear an invoice (e.g. a UPI part payment + a 'balance' NEFT)."""
    tol = settings["amount_tolerance"]
    loose = [r for r in results if r.pending and not r.allocations]
    for it in sorted(items.values(), key=lambda i: i.date):
        if it.remaining <= tol:
            continue
        cands = [r for r in loose if r.party == it.party and r.pending]
        for k in range(1, min(4, len(cands)) + 1):
            hit = next((c for c in itertools.combinations(cands, k)
                        if _close(sum(x.amount for x in c), it.remaining, tol)), None)
            if hit:
                for r in hit:
                    _apply(r, it, r.amount)
                    r.pending = False
                    r.status, r.rule = STATUS_MATCHED, "paid in parts"
                break
    for r in results:
        if r.allocations and r.pending:
            inv = r.allocations[-1][0]
            it = items[inv]
            if it.remaining <= tol:
                r.pending = False
                r.status, r.rule = STATUS_MATCHED, "invoice paid in parts"
                r.reasons = [x for x in r.reasons if "no rule explains" not in x]
                others = [p for p in it.paid_by if p != f"{r.bank} {r.ref}"]
                r.reasons.append(f"together with {', '.join(others)} this clears {inv}")
    for r in results:
        if r.rule == "paid in parts":
            inv = r.allocations[0][0]
            others = [p for p in items[inv].paid_by if p != f"{r.bank} {r.ref}"]
            r.reasons.append(f"part payment of {inv}; together with {', '.join(others)} it clears the invoice")


def matches_table(results) -> pd.DataFrame:
    rows = []
    for r in results:
        rows.append({
            "bank": r.bank, "txn_date": r.date.strftime("%Y-%m-%d"), "bank_ref": r.ref,
            "description": r.description, "amount": r.amount, "status": r.status,
            "needs_person": "Yes" if r.status == STATUS_REVIEW else "No",
            "customer_code": r.party if not r.party.startswith("NEW:") else "",
            "customer_name": r.party_name,
            "matched_invoices": "; ".join(i for i, _ in r.allocations),
            "applied_detail": "; ".join(f"{i}={a:,.2f}" for i, a in r.allocations),
            "applied_amount": round(sum(a for _, a in r.allocations), 2),
            "tds_amount": r.tds, "discount_amount": r.discount, "unapplied_amount": r.unapplied,
            "match_rule": r.rule, "reason": " | ".join(r.reasons), "suggested_action": r.action,
        })
    return pd.DataFrame(rows)


# -------------------------------------------------------------------- ageing
def _bucket(days_past_due: int) -> str:
    if days_past_due <= 0:
        return "Not due"
    if days_past_due <= 30:
        return "1-30 days overdue"
    if days_past_due <= 60:
        return "31-60 days overdue"
    if days_past_due <= 90:
        return "61-90 days overdue"
    return "90+ days overdue"


def ageing_table(items: dict, results, book: PartyBook, settings) -> pd.DataFrame:
    as_of = pd.Timestamp(settings["as_of_date"])
    tol = settings["amount_tolerance"]
    rows = []
    for it in sorted(items.values(), key=lambda i: (i.party_name, i.date)):
        if it.remaining <= tol or it.date > as_of:
            continue
        cd = book.credit_days(it.party)
        due = it.date + pd.Timedelta(days=cd) if cd is not None else it.date
        dpd = (as_of - due).days
        status = "Open"
        if it.disputed > tol:
            status = "Disputed" if _close(it.disputed, it.remaining, tol) else "Open (part disputed)"
        if it.party.startswith("NEW:"):
            status = "Unverified customer"
        rows.append({
            "customer_code": "" if it.party.startswith("NEW:") else it.party,
            "customer_name": it.party_name, "document": it.inv, "document_type": "Invoice",
            "source": it.source, "doc_date": it.date.strftime("%Y-%m-%d"),
            "credit_days": cd, "due_date": due.strftime("%Y-%m-%d"),
            "invoice_amount": it.printed_total, "amount_due_after_credit_notes": it.expected,
            "received": round(it.applied, 2), "tds_deducted": it.tds, "discount_allowed": it.discount,
            "open_amount": it.remaining, "disputed_amount": round(it.disputed, 2),
            "days_since_invoice": (as_of - it.date).days, "days_past_due": max(dpd, 0),
            "ageing_bucket": _bucket(dpd), "status": status,
            "notes": "; ".join(it.notes),
        })
    for r in results:
        if r.unapplied > tol and r.party:
            rows.append({
                "customer_code": r.party, "customer_name": r.party_name,
                "document": f"{r.bank} {r.ref}", "document_type": "Unapplied payment (customer credit)",
                "source": r.bank, "doc_date": r.date.strftime("%Y-%m-%d"), "credit_days": None,
                "due_date": None, "invoice_amount": 0.0, "amount_due_after_credit_notes": 0.0,
                "received": r.unapplied, "tds_deducted": 0.0, "discount_allowed": 0.0,
                "open_amount": -r.unapplied, "disputed_amount": 0.0,
                "days_since_invoice": (as_of - r.date).days, "days_past_due": 0,
                "ageing_bucket": "Credit", "status": "Unapplied", "notes": r.rule + ": " + " | ".join(r.reasons),
            })
    return pd.DataFrame(rows)


def customer_summary(ageing: pd.DataFrame, results, book: PartyBook, settings) -> pd.DataFrame:
    stop_days = settings["stop_supply_days_past_due"]
    bounced = {r.party for r in results if r.status == STATUS_REVERSED and r.party}
    out = []
    for (code, name), g in ageing.groupby(["customer_code", "customer_name"], dropna=False):
        inv = g[g["document_type"] == "Invoice"]
        undisputed = inv["open_amount"] - inv["disputed_amount"]
        overdue_undisp = undisputed[inv["days_past_due"] > 0].sum()
        worst = inv.loc[undisputed > 1, "days_past_due"].max() if (undisputed > 1).any() else 0
        credit = -g.loc[g["document_type"] != "Invoice", "open_amount"].sum()
        notes = book.notes(code) if code else ""
        flags = []
        if code in bounced:
            flags.append("cheque bounced in November")
        if credit > 0:
            flags.append(f"holds Rs {credit:,.0f} of our money as unapplied credit")
        if inv["disputed_amount"].sum() > 0:
            flags.append(f"Rs {inv['disputed_amount'].sum():,.0f} in dispute")
        if not code:
            flags.append("not in customer master / GSTIN invalid")
        if not code:
            rec = "Verify customer exists before next supply"
        elif credit > 0 and credit >= overdue_undisp:
            rec = (f"Settle credit: with customer's OK, use their Rs {credit:,.0f} credit against open "
                   "invoices and refund the rest")
        elif worst > stop_days:
            rec = ("HOLD new supply until overdue is paid" if "key account" not in notes.lower()
                   else "ESCALATE to CFO: key account, overdue > 30 days - CFO decides on hold")
        elif worst > 0 or code in bounced:
            rec = "Chase this week; supply on advance/cleared funds only if cheque bounced" if code in bounced else "Chase this week"
        elif inv["disputed_amount"].sum() > 0:
            rec = "Resolve dispute"
        else:
            rec = "OK to supply"
        out.append({
            "customer_code": code, "customer_name": name,
            "total_open": round(inv["open_amount"].sum(), 2),
            "overdue_undisputed": round(overdue_undisp, 2),
            "disputed": round(inv["disputed_amount"].sum(), 2),
            "unapplied_credit": round(credit, 2) + 0.0,
            "net_owed": round(inv["open_amount"].sum() - credit, 2),
            "worst_days_past_due": int(worst) if pd.notna(worst) else 0,
            "supply_recommendation": rec, "flags": "; ".join(flags),
        })
    df = pd.DataFrame(out)
    order = {"HOLD": 0, "ESCA": 0, "Veri": 1, "Sett": 2, "Chas": 2, "Reso": 3, "OK t": 4}
    df["_o"] = df["supply_recommendation"].str[:4].map(order).fillna(5)
    return df.sort_values(["_o", "net_owed"], ascending=[True, False]).drop(columns="_o").reset_index(drop=True)


def dso_view(items: dict, ageing: pd.DataFrame, settings, window_days: int = 91) -> dict:
    as_of = pd.Timestamp(settings["as_of_date"])
    start = as_of - pd.Timedelta(days=window_days - 1)
    sales = sum(i.printed_total for i in items.values() if start <= i.date <= as_of)
    ar = ageing.loc[ageing["document_type"] == "Invoice", "open_amount"].sum()
    dso = ar / sales * window_days if sales else 0
    target = 25
    ar_needed = sales / window_days * target
    return {"window_days": window_days, "credit_sales_in_window": round(sales, 2),
            "receivables": round(ar, 2), "dso_days": round(dso, 1),
            "target_dso": target, "receivables_needed_for_target": round(ar_needed, 2),
            "extra_collection_needed": round(max(ar - ar_needed, 0), 2)}
