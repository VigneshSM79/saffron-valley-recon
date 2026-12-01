"""Read every input file into clean pandas tables.

Each loader takes a folder (the `data/` layout described in README.md) so the
same code runs on the repo's files, on files a user uploads in the web page,
or - later - on a bank feed that drops files with the same columns.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
from pypdf import PdfReader

GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_is_valid(gstin: str) -> bool:
    """Official GSTIN check-digit test (15 chars, last char is a checksum)."""
    g = (gstin or "").strip().upper()
    if len(g) != 15 or any(c not in GSTIN_CHARS for c in g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = GSTIN_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += v // 36 + v % 36
    return GSTIN_CHARS[(36 - total % 36) % 36] == g[14]


def _read_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    df.columns = [c.strip() for c in df.columns]
    return df.apply(lambda s: s.str.strip())


def _num(s) -> float:
    s = str(s).replace(",", "").strip()
    return float(s) if s else 0.0


def load_settings(data_dir: Path) -> dict:
    return json.loads((data_dir / "settings.json").read_text())


# ----------------------------------------------------------------- customers
def load_customers(data_dir: Path) -> pd.DataFrame:
    df = _read_csv(data_dir / "masters" / "customer_master.csv")
    df["Credit Days"] = df["Credit Days"].astype(int)
    df["gstin_valid"] = df["GSTIN"].map(gstin_is_valid)
    # One legal entity = one GSTIN. Records sharing a GSTIN are the same party;
    # the earliest code is the master record (later ones were added by Sales).
    df["party"] = df.groupby("GSTIN")["Customer Code"].transform("min")
    df["duplicate_of"] = df.apply(
        lambda r: r["party"] if r["party"] != r["Customer Code"] else "", axis=1)
    return df


# ------------------------------------------------------------- sales / tally
def load_sales_register(data_dir: Path) -> tuple[pd.DataFrame, list[str]]:
    df = _read_csv(data_dir / "tally" / "sales_register_tally_export.csv")
    issues = []
    dup_mask = df.duplicated(keep="first")
    for v in df.loc[dup_mask, "Voucher No"]:
        issues.append(f"{v} appears twice in the Tally export with identical values - counted once.")
    df = df[~dup_mask].copy()
    clash = df[df.duplicated("Voucher No", keep=False)]
    for v in clash["Voucher No"].unique():
        issues.append(f"{v} appears more than once with DIFFERENT values - needs a person.")
    for c in ["Taxable Value", "CGST", "SGST", "IGST", "Invoice Total"]:
        df[c] = df[c].map(_num)
    df["date"] = pd.to_datetime(df["Date"], format="%d-%b-%Y")
    df["source"] = "Tally"
    df["in_tally"] = True
    return df, issues


# ---------------------------------------------------------- branch invoices
_INV_FIELDS = {
    "Invoice No": r"Invoice No:\s*([A-Z]+-\d+)",
    "Date": r"Date:\s*(\d{2}-\d{2}-\d{4})",
    "Bill To": r"Bill To:\s*(.+)",
    "Buyer GSTIN": r"Buyer GSTIN:\s*(\S+)",
    "Taxable Value": r"Taxable value\s*([\d,]+\.\d\d)",
    "CGST": r"CGST [\d.]+%\s*([\d,]+\.\d\d)",
    "SGST": r"SGST [\d.]+%\s*([\d,]+\.\d\d)",
    "IGST": r"IGST [\d.]+%\s*([\d,]+\.\d\d)",
    "Invoice Total": r"Invoice Total\s*([\d,]+\.\d\d)",
}


def _parse_invoice_text(text: str) -> dict:
    out = {}
    for k, pat in _INV_FIELDS.items():
        m = re.search(pat, text)
        out[k] = m.group(1).strip() if m else ""
    return out


def load_branch_invoices(data_dir: Path) -> tuple[pd.DataFrame, list[str]]:
    """Branch invoices raised outside Tally. Text PDFs are read directly; image
    scans (no text layer) must be keyed into branch_invoices_manual.csv."""
    folder = data_dir / "branch_invoices"
    rows, issues = [], []
    manual_path = folder / "branch_invoices_manual.csv"
    manual = _read_csv(manual_path) if manual_path.exists() else pd.DataFrame()
    for pdf in sorted(folder.glob("*.pdf")):
        text = "\n".join((p.extract_text() or "") for p in PdfReader(pdf).pages)
        if text.strip():
            rec = _parse_invoice_text(text)
            rec["Source"] = pdf.name
            rec["keyed_manually"] = False
        else:
            inv_guess = re.match(r"([A-Z]+-\d+)", pdf.stem)
            hit = manual[manual["Invoice No"] == inv_guess.group(1)] if inv_guess and len(manual) else []
            if len(hit) == 0:
                issues.append(f"{pdf.name} is an image scan with no text and is not keyed in "
                              "branch_invoices_manual.csv - not counted.")
                continue
            rec = hit.iloc[0].to_dict()
            rec["keyed_manually"] = True
            if not rec.get("Verified By"):
                issues.append(f"{rec['Invoice No']} was keyed by hand from an image scan "
                              "and nobody has verified it yet.")
        rows.append(rec)
    df = pd.DataFrame(rows)
    if df.empty:
        return df, issues
    for c in ["Taxable Value", "CGST", "SGST", "IGST", "Invoice Total"]:
        df[c] = df[c].map(_num)
    df["date"] = pd.to_datetime(df["Date"], format="%d-%m-%Y")
    df["computed_total"] = df["Taxable Value"] + df["CGST"] + df["SGST"] + df["IGST"]
    df["total_error"] = (df["Invoice Total"] - df["computed_total"]).round(2)
    for _, r in df[df["total_error"].abs() > 0.5].iterrows():
        issues.append(f"{r['Invoice No']}: printed total Rs {r['Invoice Total']:,.2f} but taxable + GST "
                      f"adds to Rs {r['computed_total']:,.2f}. Using the correct sum; branch must "
                      "issue a corrected invoice.")
    df["gstin_valid"] = df["Buyer GSTIN"].map(gstin_is_valid)
    df = df.rename(columns={"Invoice No": "Voucher No", "Bill To": "Party Name",
                            "Buyer GSTIN": "Party GSTIN"})
    df["source"] = "Branch (" + df["Source"] + ")"
    df["in_tally"] = False
    return df, issues


# -------------------------------------------------------------- credit notes
def load_credit_notes(data_dir: Path) -> pd.DataFrame:
    df = _read_csv(data_dir / "receivables" / "credit_notes.csv")
    df["amount"] = df["Amount (incl GST)"].map(_num)
    # Meera: only credit notes with a name in Approved By count.
    df["approved"] = df["Approved By"].str.len() > 0
    return df


# --------------------------------------------------------------------- banks
def _northstar_csv(path: Path) -> pd.DataFrame:
    df = _read_csv(path)
    return pd.DataFrame({
        "bank": "Northstar",
        "date": pd.to_datetime(df["Txn Date"], format="%d/%m/%Y"),
        "ref": df["Ref No"],
        "description": df["Description"],
        "debit": df["Withdrawal Amt"].map(_num),
        "credit": df["Deposit Amt"].map(_num),
        "balance": df["Closing Balance"].map(_num),
        "source_file": path.name,
    })


_COASTAL_LINE = re.compile(
    r"^(\d{2}/\d{2}/\d{2})\s+(.*?)\s+(CSB-\d+)\s+([\d,]+\.\d\d)\s+([\d,]+\.\d\d)\s*$")


def _coastal_pdf(path: Path) -> pd.DataFrame:
    text = "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
    m = re.search(r"Opening balance\s+([\d,]+\.\d\d)", text)
    prev = _num(m.group(1)) if m else None
    rows = []
    for line in text.splitlines():
        lm = _COASTAL_LINE.match(line.strip())
        if not lm:
            continue
        d, desc, ref, amt, bal = lm.groups()
        amt, bal = _num(amt), _num(bal)
        # The statement prints one amount per row; the balance movement tells
        # us whether it was a debit or a credit.
        is_credit = prev is None or round(bal - prev, 2) == round(amt, 2)
        rows.append({"bank": "Coastal", "date": pd.to_datetime(d, format="%d/%m/%y"),
                     "ref": ref, "description": desc,
                     "debit": 0.0 if is_credit else amt, "credit": amt if is_credit else 0.0,
                     "balance": bal, "source_file": path.name})
        prev = bal
    return pd.DataFrame(rows)


def load_bank(data_dir: Path) -> pd.DataFrame:
    """All bank lines from every statement in data/bank/. Add a file with the
    same columns (e.g. from the bank API, once it exists) and it is picked up."""
    frames = []
    for f in sorted((data_dir / "bank").iterdir()):
        name = f.name.lower()
        if name.startswith("northstar") and name.endswith(".csv"):
            frames.append(_northstar_csv(f))
        elif name.startswith("coastal") and name.endswith(".pdf"):
            frames.append(_coastal_pdf(f))
        elif name.startswith("coastal") and name.endswith(".csv"):
            df = _northstar_csv(f)
            df["bank"] = "Coastal"
            frames.append(df)
    bank = pd.concat(frames, ignore_index=True)
    # Same line delivered twice (e.g. overlapping statements) is counted once.
    bank = bank.drop_duplicates(subset=["bank", "ref", "date", "debit", "credit"])
    return bank.sort_values(["date", "bank", "ref"]).reset_index(drop=True)


# ------------------------------------------------------------------- vendors
def load_vendors(data_dir: Path) -> pd.DataFrame:
    df = _read_csv(data_dir / "masters" / "vendor_master.csv")
    upd_path = data_dir / "masters" / "vendor_msme_updates.csv"
    df["msme_source"] = "vendor master"
    if upd_path.exists():
        upd = _read_csv(upd_path).set_index("Vendor Code")
        for i, r in df.iterrows():
            if r["Vendor Code"] in upd.index:
                df.at[i, "MSME (Udyam)"] = upd.loc[r["Vendor Code"], "MSME (Udyam)"]
                df.at[i, "msme_source"] = upd.loc[r["Vendor Code"], "Source"]
    df["is_msme"] = df["MSME (Udyam)"].str.lower().str.startswith("yes")
    df["msme_unknown"] = df["MSME (Udyam)"].str.lower().str.startswith("unknown")
    df["terms"] = df["Payment Terms (days)"].astype(int)
    df["gstin_valid"] = df["GSTIN"].map(gstin_is_valid)
    return df


def load_ap_bills(data_dir: Path) -> pd.DataFrame:
    df = _read_csv(data_dir / "payables" / "ap_open_bills.csv")
    df["amount"] = df["Amount (incl GST)"].map(_num)
    df["bill_date"] = pd.to_datetime(df["Bill Date"])
    return df
