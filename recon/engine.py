"""One call that reads a data folder and returns every result table."""
from __future__ import annotations

from pathlib import Path

from . import loaders as L
from . import payables as P
from . import receivables as R


def run_all(data_dir: str | Path) -> dict:
    data_dir = Path(data_dir)
    settings = L.load_settings(data_dir)
    customers = L.load_customers(data_dir)
    sales, sales_issues = L.load_sales_register(data_dir)
    branch, branch_issues = L.load_branch_invoices(data_dir)
    cns = L.load_credit_notes(data_dir)
    bank = L.load_bank(data_dir)
    vendors = L.load_vendors(data_dir)
    bills = L.load_ap_bills(data_dir)

    book = R.PartyBook(customers)
    items = R.build_open_items(sales, branch, cns, book)
    results = R.match_credits(bank, items, book, cns, settings)
    matches = R.matches_table(results)
    ageing = R.ageing_table(items, results, book, settings)
    summary = R.customer_summary(ageing, results, book, settings)
    dso = R.dso_view(items, ageing, settings)
    run, run_summary = P.payment_run(bills, vendors, bank, settings)

    data_issues = list(sales_issues) + list(branch_issues)
    for _, c in customers[customers["duplicate_of"] != ""].iterrows():
        m = customers.set_index("Customer Code").loc[c["duplicate_of"]]
        data_issues.append(
            f"{c['Customer Code']} '{c['Customer Name']}' has the same GSTIN as {c['duplicate_of']} "
            f"'{m['Customer Name']}' - same company. Credit days differ ({c['Credit Days']} vs "
            f"{m['Credit Days']}); using {m['Credit Days']} from the original record {c['duplicate_of']}.")
    for _, c in cns[~cns["approved"]].iterrows():
        data_issues.append(f"Credit note {c['CN No']} (Rs {c['amount']:,.0f}, {c['Customer Code']}, "
                           f"{c['Against Invoice']}) has no approver - ignored, as instructed.")
    for _, v in vendors[vendors["msme_source"] != "vendor master"].iterrows():
        data_issues.append(f"{v['Vendor Name']}: MSME status set to '{v['MSME (Udyam)']}' from CFO email; "
                           "Purchase must update the vendor master.")

    credits = matches
    cust = credits[credits["status"].isin([R.STATUS_MATCHED, R.STATUS_REVIEW])]
    headline = {
        "as_of": settings["as_of_date"],
        "bank_credits": len(credits),
        "customer_receipts": len(cust),
        "auto_matched": int((credits["status"] == R.STATUS_MATCHED).sum()),
        "needs_person": int((credits["status"] == R.STATUS_REVIEW).sum()),
        "not_customer": int((credits["status"] == R.STATUS_NOT_CUSTOMER).sum()),
        "reversed": int((credits["status"] == R.STATUS_REVERSED).sum()),
        "gross_receivable": round(ageing.loc[ageing["document_type"] == "Invoice", "open_amount"].sum(), 2),
        "unapplied_credits": round(-ageing.loc[ageing["document_type"] != "Invoice", "open_amount"].sum(), 2),
        "disputed": round(ageing["disputed_amount"].sum(), 2),
        "tds_receivable": round(sum(i.tds for i in items.values()), 2),
    }
    headline["net_receivable"] = round(headline["gross_receivable"] - headline["unapplied_credits"], 2)
    return {"settings": settings, "matches": matches, "ageing": ageing, "customers": summary,
            "dso": dso, "payment_run": run, "payment_summary": run_summary,
            "data_issues": data_issues, "headline": headline, "bank": bank, "items": items}
