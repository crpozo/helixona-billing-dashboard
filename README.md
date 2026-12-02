# Helixona Company Overview

Static, single-page overview of claim-level finances, built from the eClinicalWorks
report **361.05 – Financial Analysis at Claim Level – Detail**. Designed to be served
from GitHub Pages (no backend, no build step).

- `index.html` – the dashboard (filters by period, payer, provider, service; light/dark).
- `data.js` – aggregated figures generated from the eCW export. **No patient names,
  account numbers or claim numbers are included** – only sums per service month ×
  payer × provider × visit type × status code × aging bucket.
- `scripts/build_data.py` – regenerates `data.js` from a new export.

## Refreshing the numbers

1. In eCW, export report 361.05 (claim-level detail) and, optionally, report 31.01 (aging summary) to Excel.
2. Run (needs Python 3 and `openpyxl`):

   ```bash
   python3 scripts/build_data.py "path/to/361.05 - Financial Analysis at Claim Level - Detail.xlsx" --as-of 2026-10-20 --aging "path/to/31.01 - Aging Summary Analysis Report.xlsx" --out data.js
   ```

3. Commit `data.js` and push. GitHub Pages redeploys automatically.

Three more eCW reports feed their own whole-practice sections: 31.01 Aging Summary (`--aging`), 13.07 Visit
Counts (`--visits`) and 36.22 Claim Level Denials (`--denials`). To refresh only those and keep the claim
figures already in `data.js`, leave the 361.05 export out:

```bash
python3 scripts/build_data.py --aging "31.01 - Aging Summary Analysis Report.xlsx" --visits "13.07 - Visit Counts.xlsx" --denials "36.22 - Claim Level Denials.xlsx" --reports-as-of 2026-11-15 --out data.js
```

`--reports-as-of` is the day the reports were run (these exports carry no run date). Only totals per payer,
visit status and visit type are written.

Do **not** commit the Excel export itself: it contains patient names and account numbers.

## Publishing on GitHub Pages

Push these files to the `main` branch of the Pages repository, then in
*Settings → Pages* choose *Deploy from a branch*, branch `main`, folder `/ (root)`.

## Private site on Helixona's AWS account

`aws/` holds everything needed to run this dashboard inside Helixona's own AWS account: the page behind a sign-in,
an upload page where staff drop the eCW exports (the figures refresh on their own with the same scripts described
above), and the Monday e-mail sent by a schedule. It is tested locally and **not deployed yet**. How it works, what
is needed first and the three commands to deploy it are in [aws/README.md](aws/README.md).

## Inquiries (admissions tracker)

The Marketing / Inquiries tab is fed by the admissions tracker, the workbook the patient advisor keeps (one row per
inquiry on the sheet "Patient Info"). `scripts/build_tracker.py` turns it into `inquiries.js`:

```bash
python3 scripts/build_tracker.py "MF Patient Tracker.xlsx" --out inquiries.js
```

The workbook holds names, phones, e-mails and notes. None of that leaves the script: `inquiries.js` carries counts
only (by month, by outcome, by referral source, by step reached). The copy of `inquiries.js` in this repository is
empty on purpose; the real one lives only on the private site, where the tracker is dropped on the upload page.

## Insurance checks (SharePoint scans)

`checks.js` holds aggregated figures from the insurance-check reconciliation feed (the
checks server reads the scanned checks in SharePoint, the Insurance Check Tracker, the Blue
Shield payment list and eCW). To refresh it:

```bash
curl -sS -p -x "$HTTPS_PROXY" http://<checks-server>:5050/api/checks -o checks.json
python3 scripts/build_checks.py checks.json --out checks.js
```

Only per-payer x month x verdict totals are written: no check numbers, patient names or
file names. Do not commit `checks.json`.

## Unlocked and unbilled claims

`build_data.py` counts each claim once (eCW writes one row per claim and responsible payer) and adds an
`openWork` block to `data.js`: claims whose visit note is not locked, and claims with no charge, by week,
team, payer and service, without patient identity. The dashboard shows them at the top.

For the claim-by-claim list with patient names and claim numbers, build the private workbook. It must not
be committed (`*.xlsx` is ignored):

```bash
python3 scripts/build_worklist.py "361.05 - Financial Analysis at Claim Level - Detail.xlsx" --out worklist.xlsx
```

## Tabs

The page is one file (`index.html`) organised in tabs; every card can be collapsed.

| Tab | What it holds | Source |
|---|---|---|
| Billing | Key figures, where the open balance stands (funnel by payer response and by eCW status code), unlocked and unbilled claims, billed vs. collected, payers, every service with its no-charge count, aging, denials | eCW 361.05, 31.01, 36.22 |
| Appointments | Scheduled, attended, billed and waiting to be billed by visit type, with a filter by kind (IV infusions, EBOO, new patient exams...); new patient exams by coverage; volume by month | eCW 13.07 and 361.05 |
| Finance | Income, money out and net by month, quarter or year with change vs. previous period and vs. last year; year to date; bank deposits and reconciliation; QuickBooks profit and loss | bank statements, `checks.js`, `finance.js` (QuickBooks, not loaded yet) |
| Marketing / Inquiries | Inquiries by month and outcome, steps completed up to the first appointment, referral sources with their approval rate, and who is asking (insurance, county, level, priority); advertising return is not connected | admissions tracker |
| New patients & 9-month program | Progress of patients through the Assessment & Plan steps; program approval and sign-up are not in eCW | eCW 13.07 and 361.05 |

### QuickBooks (`finance.js`)

On the private site QuickBooks is connected once (see [aws/README.md](aws/README.md), "Connections") and the three
reports arrive by themselves: Profit and Loss, Balance Sheet and the A/R aging summary. `scripts/build_finance.py`
turns the reports, as QuickBooks' reports interface returns them, into `finance.js`:

```bash
python3 scripts/build_finance.py --pl ProfitAndLoss.json --balance BalanceSheet.json --aging AgedReceivables.json --out finance.js
```

### The shape of `finance.js`

The Finance tab renders `window.FINANCE_DATA` when it is defined. Once the first QuickBooks export is converted, save it as `finance.js` and add `<script src="finance.js"></script>` next to `checks.js` in `index.html`:

```js
window.FINANCE_DATA = { source: "QuickBooks Profit and Loss", basis: "Cash", asOf: "2026-12-01",
  months: ["2026-01", "2026-02"],            // one entry per month, oldest first
  lines: [ { name: "Income", head: 1 },      // section title, no values
           { name: "4010 Insurance Revenue", depth: 1, values: [0, 0] },
           { name: "Total Income", total: 1, values: [0, 0] },
           { name: "6000 Payroll and Benefits", depth: 1, cost: 1, values: [0, 0] },   // cost: an increase is shown as bad
           { name: "Net Income", total: 1, diff: 1, values: [0, 0] } ] };              // diff: change shown in dollars
```

Source report: QuickBooks > Reports > Profit and Loss, Accounting method **Cash**, Display columns by **Months**.
Until it is loaded the tab shows the same questions from the bank statements, where money out is one total per month.

