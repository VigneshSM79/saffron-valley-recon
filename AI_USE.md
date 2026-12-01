# AI_USE.md - how I used AI

I used **Claude Code** (Anthropic, model Claude Opus 5.5) as a pair engineer for the whole
evening, in one session on my laptop.

## What the AI did

- **Understanding the brief:** explained the two emails, then drafted my first message to
  Meera (the plan, the files I needed, and questions with default answers). I reviewed it,
  asked for changes, and sent it through the form myself.
- **Reading the data:** read every file in Meera's Drive folder (through the Google Drive
  connector and the Chrome extension), including the Coastal PDF and the branch invoices.
  For the image-only scan NGP-0091 it used Drive's OCR text. That row is marked "keyed by
  Claude, not verified" in `branch_invoices_manual.csv`.
- **Finding the traps:** went through the data line by line and listed the problems:
  bounced cheque, duplicate payment, wrong invoice reference, unapproved credit note, late
  discount, wrong invoice total, duplicate Tally row, duplicate customer, look-alike-domain
  bank change, already-paid and duplicate vendor bills. I checked each one against the raw files.
- **Writing the code:** wrote the Python (`recon/`, `app.py`, `run.py`), the 16 tests and
  the first drafts of README.md and DECISIONS.md.
- **Testing:** ran the tests, ran the app headless and in my browser, and fixed the bugs it found
  (for example, an interest line containing "SWEEP" was first classed as a transfer).
- **Explaining the team's number:** tested hypotheses until one reproduced Rs 15,40,800 exactly.

## What I decided and checked myself

- **What to build first:** receivables before payables, read-only, and proposals instead of
  automatic payment or posting.
- **Pushing back on Meera:** the "no" decisions (100% automation, Tally posting, auto-pay,
  stretching MSMEs to 60 days, the DSO promise). The AI flagged the MSME law. I agreed it
  belongs in the answer.
- **The judgment calls in DECISIONS.md section 5:** Shree Balaji 30 days, treating unknown MSME
  as MSME, holding Sharma, the stop-supply rule.
- **Every number in the Loom and DECISIONS.md:** I checked these against the output files.

## Where AI should not be trusted here

- The keyed scan (NGP-0091) and any OCR'd document need a human check.
- The matching rules are deterministic Python, with no AI at run time. So the same inputs always
  give the same answer, and every match has a written reason a person can audit. I chose this on
  purpose for a finance control.
