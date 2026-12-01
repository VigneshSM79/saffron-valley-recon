"""Saffron Valley Foods - November collections, receivables and Friday pay list.

READ-ONLY: this page never moves money and never posts to Tally.
Run locally:  streamlit run app.py
"""
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from recon.engine import run_all

ROOT = Path(__file__).parent
DATA = ROOT / "data"

st.set_page_config(page_title="Saffron Valley Foods - Money In / Money Out", layout="wide")

# --------------------------------------------------------------- inputs
SLOTS = {
    "Bank statements (Northstar CSV / Coastal PDF or CSV)": ("bank", True, ["csv", "pdf"]),
    "Tally sales register (sales_register_tally_export.csv)": ("tally", False, ["csv"]),
    "Branch invoices (PDF) or branch_invoices_manual.csv": ("branch_invoices", True, ["pdf", "csv"]),
    "Customer master (customer_master.csv)": ("masters", False, ["csv"]),
    "Credit notes (credit_notes.csv)": ("receivables", False, ["csv"]),
    "Vendor master / MSME updates (CSV)": ("masters", True, ["csv"]),
    "Open vendor bills (ap_open_bills.csv)": ("payables", False, ["csv"]),
}

with st.sidebar:
    st.header("Change an input")
    st.caption("The page reads the files in the repo's `data/` folder. Upload a file here to "
               "add or replace one (same file name replaces it) and every table recalculates. "
               "Uploads last for your browser session only; to make a change permanent, commit "
               "the file to `data/` on GitHub and the app redeploys by itself.")
    uploads = {}
    for label, (folder, multi, types) in SLOTS.items():
        files = st.file_uploader(label, type=types, accept_multiple_files=True, key=label)
        if files:
            uploads.setdefault(folder, []).extend(files)
    settings = json.loads((DATA / "settings.json").read_text())
    st.header("Settings")
    as_of = st.date_input("Receivables as of", pd.Timestamp(settings["as_of_date"]))
    run_date = st.date_input("Payment run date (Friday)", pd.Timestamp(settings["payment_run_date"]))
    bal = st.number_input("Northstar balance on run day (blank = last statement balance)",
                          value=None, step=10000.0, format="%.2f")
    floor = st.number_input("Minimum balance to keep in Northstar (salaries)",
                            value=float(settings["min_balance_payment_account"]), step=100000.0)


def _fingerprint():
    h = hashlib.sha256()
    for folder, files in sorted(uploads.items()):
        for f in files:
            h.update(folder.encode() + f.name.encode() + f.getvalue())
    h.update(f"{as_of}{run_date}{bal}{floor}".encode())
    return h.hexdigest()


@st.cache_data(show_spinner="Matching every bank line...")
def compute(fp: str):
    tmp = Path(tempfile.mkdtemp()) / "data"
    shutil.copytree(DATA, tmp)
    for folder, files in uploads.items():
        for f in files:
            (tmp / folder / Path(f.name).name).write_bytes(f.getvalue())
    s = json.loads((tmp / "settings.json").read_text())
    s["as_of_date"] = str(as_of)
    s["payment_run_date"] = str(run_date)
    s["next_payment_run_date"] = str(pd.Timestamp(run_date) + pd.Timedelta(days=7))
    s["payment_account_opening_balance"] = bal
    s["min_balance_payment_account"] = floor
    (tmp / "settings.json").write_text(json.dumps(s))
    out = run_all(tmp)
    out.pop("items")
    return out


try:
    out = compute(_fingerprint())
except Exception as e:  # show the problem instead of a blank page
    st.error(f"Could not read the inputs: {e}. Check the uploaded file has the same columns as the original.")
    st.stop()

h, m, ag, cust = out["headline"], out["matches"], out["ageing"], out["customers"]


def inr(x):
    x = float(x)
    neg = x < 0
    x = abs(round(x))
    s = str(int(x))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "Rs " + s


# --------------------------------------------------------------- header
st.title("Saffron Valley Foods - Money in, money out")
st.info("**Read-only.** This page never moves money and never posts to Tally. "
        "It shows what matched, what needs a person and why. A person approves every action.")

c = st.columns(5)
c[0].metric("Bank credits in Nov", h["bank_credits"])
c[1].metric("Matched automatically", f"{h['auto_matched']} of {h['customer_receipts']}",
            help="Customer receipts only. Interest, refunds, own transfers and the bounced cheque are excluded.")
c[2].metric("Need a person", h["needs_person"])
c[3].metric(f"Customers owe us ({h['as_of']})", inr(h["gross_receivable"]),
            help="All open invoices incl. branch invoices not yet in Tally.")
c[4].metric("After customer credits", inr(h["net_receivable"]),
            delta=f"-{inr(h['unapplied_credits'])} unapplied", delta_color="off")

with st.expander("Why this differs from the team's Rs 15.4 lakh"):
    st.markdown(f"""
The team's **Rs 15,40,800** is exactly *every Tally invoice* (with INV-1027 counted twice)
*minus every Northstar deposit from 1 to 27 Nov*. That method:

- counts the **duplicate INV-1027** (+Rs 63,000)
- treats **bank interest** and the **GST refund** as customer payments
- treats the **bounced cheque** as received, and Patil's **double payment** as paying other bills
- **misses Coastal bank** completely (Rs 3,63,400 of customer receipts) and the **28-30 Nov** receipts
- **misses the 4 Nagpur branch invoices** that are not in Tally yet

Invoice by invoice, customers owe **{inr(h['gross_receivable'])}** as of {h['as_of']}.
Of that, **{inr(h['disputed'])}** is in dispute (Metro's unapproved credit note, Godavari's late discount).
Patil & Sons holds **{inr(h['unapplied_credits'])}** of our money from paying one invoice twice.
So the number is **lower** than the team's, not higher.
""")

tabs = st.tabs(["Every bank credit", "Needs a person", "Who owes what", "Stop supplying?",
                "Friday pay list (proposal)", "DSO target", "Data problems found"])

STATUS_ICON = {"Matched": "✅ Matched", "Needs a person": "🟡 Needs a person",
               "Not customer money": "⚪ Not customer money",
               "Reversed (cheque bounced)": "🔴 Reversed (cheque bounced)"}

with tabs[0]:
    st.subheader("Every November bank credit, both banks")
    view = m.copy()
    view["status"] = view["status"].map(STATUS_ICON).fillna(view["status"])
    pick = st.multiselect("Show", list(STATUS_ICON.values()), default=list(STATUS_ICON.values()))
    view = view[view["status"].isin(pick)]
    st.dataframe(view[["txn_date", "bank", "bank_ref", "description", "amount", "status",
                       "customer_name", "applied_detail", "tds_amount", "discount_amount",
                       "unapplied_amount", "match_rule", "reason", "suggested_action"]],
                 hide_index=True, use_container_width=True,
                 column_config={"amount": st.column_config.NumberColumn(format="%.2f"),
                                "reason": st.column_config.TextColumn(width="large")})
    st.download_button("Download matches.csv", m.to_csv(index=False), "matches.csv", "text/csv")

with tabs[1]:
    st.subheader("Only these need a human decision")
    rv = m[m["status"] == "Needs a person"]
    if rv.empty:
        st.success("Nothing needs a person.")
    for _, r in rv.iterrows():
        with st.container(border=True):
            st.markdown(f"**{r['bank_ref']} · {r['txn_date']} · {r['customer_name']} · {inr(r['amount'])}**")
            st.markdown(f"*Why:* {r['reason']}")
            st.markdown(f"*Suggested:* {r['suggested_action']}")
    todo = m[(m["status"] == "Matched") & m["suggested_action"].fillna("").ne("")]
    if not todo.empty:
        st.markdown("**Matched, but a follow-up is needed in Tally**")
        st.dataframe(todo[["bank_ref", "customer_name", "matched_invoices", "suggested_action"]],
                     hide_index=True, use_container_width=True)

with tabs[2]:
    st.subheader(f"Who owes what as of {h['as_of']}")
    buckets = ["Not due", "1-30 days overdue", "31-60 days overdue", "61-90 days overdue", "90+ days overdue"]
    inv = ag[ag["document_type"] == "Invoice"]
    piv = inv.pivot_table(index="customer_name", columns="ageing_bucket", values="open_amount",
                          aggfunc="sum", fill_value=0).reindex(columns=buckets, fill_value=0)
    piv["Total"] = piv.sum(axis=1)
    piv = piv.sort_values("Total", ascending=False)
    piv.loc["TOTAL"] = piv.sum()
    st.dataframe(piv.style.format("{:,.0f}"), use_container_width=True)
    st.markdown("**Invoice by invoice** (unapplied customer credits shown as negative)")
    st.dataframe(ag, hide_index=True, use_container_width=True)
    st.download_button("Download ageing.csv", ag.to_csv(index=False), "ageing.csv", "text/csv")

with tabs[3]:
    st.subheader("Which distributors to stop supplying from Monday")
    st.caption("A recommendation only - Sales and the CFO decide. Rule: undisputed amount more than "
               "30 days past due -> hold new supply (key accounts go to the CFO first). "
               "A bounced cheque this month -> supply only against cleared funds.")
    st.dataframe(cust, hide_index=True, use_container_width=True)

with tabs[4]:
    ps, pr = out["payment_summary"], out["payment_run"]
    st.subheader(f"Proposed vendor payments for {run_date:%A %d %b %Y}")
    st.warning("**Proposal only - nothing is paid.** A person reviews this list and uploads it to the bank. "
               "Never paid: unapproved, duplicate or already-paid bills, and any vendor whose bank account "
               "changed until confirmed by phone.")
    k = st.columns(4)
    k[0].metric("Northstar balance used", inr(ps["opening_balance"]), help=ps["opening_balance_basis"])
    k[1].metric("Pay this Friday", inr(ps["total_to_pay"]))
    k[2].metric("Balance after run", inr(ps["closing_balance_after_run"]),
                delta=f"floor {inr(ps['minimum_balance'])}", delta_color="off")
    k[3].metric("Held (fraud check / approval)", inr(ps["held_amount"]))
    st.dataframe(pr, hide_index=True, use_container_width=True,
                 column_config={"reason": st.column_config.TextColumn(width="large")})
    st.download_button("Download friday_payment_run.csv", pr.to_csv(index=False),
                       "friday_payment_run.csv", "text/csv")
    st.markdown("""
**Rules used, in order**
1. Never pay: not approved, duplicate, already paid in the bank statement, or bank details changed without a phone check.
2. MSME vendors are paid by **min(agreed terms, 45 days)** - MSMED Act s.15. Late = compound interest at 3x RBI rate (s.16) and, for micro and small suppliers, the expense is disallowed for tax until paid (Income Tax s.43B(h)). Unknown MSME status is treated as MSME.
3. Take every early-payment discount, on the last run before it expires.
4. Everyone else is paid on the last run before the **agreed** due date - never early, never late. Stretching past agreed terms *is* paying late, so 60 days needs renegotiated terms, not silent delay.
5. Keep the minimum balance in Northstar; if cash is short, MSME and overdue bills go first.
6. Short deliveries are paid for what was received.
""")

with tabs[5]:
    d = out["dso"]
    st.subheader("Can DSO go from 36 to 25 days by 31 December?")
    st.markdown(f"""
- Measured invoice by invoice, receivables are **{inr(d['receivables'])}** against
  **{inr(d['credit_sales_in_window'])}** of credit sales in the last {d['window_days']} days.
  That is a DSO of about **{d['dso_days']} days** on this method (the 36 reported to the board
  was likely worked out differently - worth agreeing one method before Wednesday).
- To be at **25 days** with the same sales, receivables would have to fall to about
  **{inr(d['receivables_needed_for_target'])}**: roughly **{inr(d['extra_collection_needed'])}**
  collected on top of normal collections, within one month.
- Metro alone holds {inr(cust.loc[cust['customer_code']=='C03','total_open'].sum())} and has 60-day terms;
  its biggest invoice is not even due until 1 Jan.
- **I can't honestly confirm a 30% cut by 31 December.** What this tool does is make the
  levers visible: chase the overdue list weekly, settle the disputes, stop supply to
  customers over 30 days past due, and review credit terms (60-day key accounts dominate DSO).
""")

with tabs[6]:
    st.subheader("Problems found in the input data")
    for i in out["data_issues"]:
        st.markdown(f"- {i}")
    st.caption("Full list of assumptions: DECISIONS.md in the repository.")
