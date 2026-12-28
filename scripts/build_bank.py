#!/usr/bin/env python3
"""Parse F&M Bank business-checking statement PDFs (Helixona operating account) into
an aggregated bank.json that build_data.py merges into data.js with --bank.

Usage: python3 scripts/build_bank.py <folder or files> [--merge data.js] [--out bank.json] [--detail bank_detail.json]

Two kinds of file are read:
  - the monthly statement (PDF): the reference for its month, with the money-out total;
  - the bank's "Deposit Report" (CSV), sent every week: used only for the days after the last
    statement, so the dashboard does not wait for the month to close. The next statement replaces them.

--merge starts from the bank figures already in data.js and replaces only the days the new files cover,
so the older statements do not have to be on hand.

Needs `pdftotext` (poppler) for the PDFs. Only aggregated figures (by day / source) go to --out;
--detail keeps every deposit line with its description for the private reconciliation workbook.
"""
import argparse, collections, csv, datetime, glob, json, os, re, subprocess, sys

def classify(desc):
    u = desc.upper()
    if 'ANTHEM' in u: return ('insurance', 'Anthem Blue Cross / Blue Cross CA')
    if 'NORIDIAN' in u or 'MEDICARE' in u: return ('insurance', 'Medicare Part B (Noridian)')
    if 'BLUE SHIELD' in u or 'BLUESHIELD' in u: return ('insurance', 'Blue Shield of California')
    if 'CIGNA' in u: return ('insurance', 'Cigna')
    if 'UNITED' in u or 'UHC' in u or ' UMR' in u or 'OPTUM' in u: return ('insurance', 'United / UMR')
    if 'AETNA' in u: return ('insurance', 'Aetna')
    if 'HCCLAIMPMT' in u: return ('insurance', 'Other insurer (EFT)')
    if 'GLOBAL PAYMENTS' in u: return ('patient_card', 'Card payments (Global Payments)')
    if 'REPEATMD' in u: return ('patient_other', 'RepeatMD marketplace')
    if 'FULLSCRIPT' in u: return ('other_income', 'Fullscript commissions')
    if 'FROM CHECKING' in u or 'FROM SAVINGS' in u: return ('transfer', 'Transfer from other Helixona account')
    if 'WEBBANK' in u or 'INTUIT FINANCING' in u: return ('financing', 'Loan proceeds')
    if 'INTUIT' in u or 'PAYCHEX' in u or 'CORRECTION' in u: return ('other_income', 'Refunds / corrections')
    if re.match(r'^(V?DEPOSIT|MOBILE DEPOSIT)', u): return ('checks', 'Check deposits')
    return ('other_income', 'Other credits')

CATS = [('insurance', 'Insurance EFT'), ('checks', 'Check deposits'), ('patient_card', 'Patient card payments'),
        ('patient_other', 'RepeatMD (patient purchases)'), ('other_income', 'Other income'),
        ('transfer', 'Transfers between own accounts'), ('financing', 'Loans')]

def parse(pdf):
    t = subprocess.run(['pdftotext', '-layout', pdf, '-'], capture_output=True, text=True, check=True).stdout
    m = re.search(r'Statement Dates\s+(\d{1,2})/(\d{1,2})/(\d{2,4})\s+thru\s+(\d{1,2})/(\d{1,2})/(\d{2,4})', t)
    if not m: raise SystemExit(f'no statement dates in {pdf}')
    y0 = int(m.group(3)); y0 += 2000 if y0 < 100 else 0; m0 = int(m.group(1))
    y1 = int(m.group(6)); y1 += 2000 if y1 < 100 else 0
    start, end = f'{y0}-{m0:02d}-{int(m.group(2)):02d}', f'{y1}-{int(m.group(4)):02d}-{int(m.group(5)):02d}'
    dep = re.search(r'(\d+)\s+Deposits/Credits\s+\$?([\d,]+\.\d{2})', t)
    deb = re.search(r'(\d+)\s+Checks/Debits\s+\$?([\d,]+\.\d{2})', t)
    summary = dict(month=f'{y0}-{m0:02d}', deposits_n=int(dep.group(1)), deposits=float(dep.group(2).replace(',', '')),
                   debits=float(deb.group(2).replace(',', '')) if deb else 0.0, start=start, end=end)
    rows, section, last = [], None, None
    for line in t.splitlines():
        s = line.rstrip()
        if re.match(r'\s*Deposits and Other Credits', s): section, last = 'dep', None; continue
        if re.match(r'\s*(Checks and Other Debits|Checks|Daily Balance|Service Charge Detail|Continued on next page|UPDATING YOUR CONTACT)', s): section, last = None, None; continue
        if section != 'dep': continue
        mm = re.match(r'^\s*(\d{1,2})/(\d{1,2})\s+(.*?)\s+\$?([\d,]+\.\d{2})\s*$', s)
        if mm:
            mo, d, desc, amt = int(mm.group(1)), int(mm.group(2)), mm.group(3).strip(), float(mm.group(4).replace(',', ''))
            yy = y1 if mo < m0 else y0
            last = dict(date=f'{yy}-{mo:02d}-{d:02d}', desc=desc, amount=amt); rows.append(last)
        elif last and s.strip() and len(s.strip()) < 120 and not re.search(r'\d{1,2}/\d{1,2}/\d{2,4}', s) and not re.match(r'^\s*(Date\s+Description|Business Checking|Page \d|Account No)', s):
            last['desc'] += ' | ' + s.strip()
    got = sum(r['amount'] for r in rows)
    if abs(got - summary['deposits']) > 0.01 or len(rows) != summary['deposits_n']:
        print(f'WARNING {os.path.basename(pdf)}: parsed {len(rows)} ${got:,.2f} vs statement {summary["deposits_n"]} ${summary["deposits"]:,.2f}', file=sys.stderr)
    return summary, [place(r) for r in rows]

def place(r):
    r['cat'], r['source'] = classify(r['desc'])
    dt = datetime.date.fromisoformat(r['date']); r['month'] = dt.strftime('%Y-%m'); r['week'] = (dt - datetime.timedelta(days=dt.weekday())).isoformat()
    return r

def money(v):
    v = (v or '').replace('$', '').replace(',', '').strip()
    return float(v) if v else 0.0

def parse_deposit_report(path):
    """The bank's Deposit Report: a few heading lines, one line per movement, then REPORT TOTALS. Credits only."""
    lines = list(csv.reader(open(path, encoding='utf-8-sig', newline='')))
    at = next((i for i, l in enumerate(lines) if l and l[0].strip() == 'Date' and 'CR Amount' in l), None)
    if at is None: raise SystemExit(f'{os.path.basename(path)} is not a bank Deposit Report (no "Date ... CR Amount" heading)')
    head = [h.strip() for h in lines[at]]; rows, total = [], None
    for l in lines[at + 1:]:
        if not l: continue
        rec = dict(zip(head, l))
        if l[0].strip().upper() == 'REPORT TOTALS': total = money(rec.get('CR Amount')); continue
        m = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})$', l[0].strip())
        if not m: continue
        credit = money(rec.get('CR Amount'))
        if credit <= 0: continue
        rows.append(place(dict(date=f'{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}', desc=(rec.get('Description') or '').strip(), amount=credit)))
    got = sum(r['amount'] for r in rows)
    if total is not None and abs(got - total) > 0.01:
        print(f'WARNING {os.path.basename(path)}: read ${got:,.2f} in credits vs report total ${total:,.2f}', file=sys.stderr)
    return rows

def report_span(path):
    """The days a deposit report says it covers ("Report Date(s),2026-12-20 - 2026-12-26"), or None."""
    for l in list(csv.reader(open(path, encoding='utf-8-sig', newline='')))[:12]:
        if l and l[0].strip().lower().startswith('report date') and len(l) > 1:
            m = re.findall(r'\d{4}-\d{2}-\d{2}', l[1])
            if len(m) == 2: return m[0], m[1]
    return None

def bank_in(data_js):
    t = open(data_js, encoding='utf-8').read()
    return json.loads(t[t.index('{'):t.rindex('}') + 1]).get('bank')

def files_in(inputs):
    out = []
    for p in inputs:
        if os.path.isdir(p): out += sorted(f for ext in ('pdf', 'csv') for f in glob.glob(os.path.join(p, '**', '*.' + ext), recursive=True))
        else: out.append(p)
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('inputs', nargs='+', help='statement PDFs, Deposit Report CSVs, or folders that hold them')
    ap.add_argument('--merge', default=None, help='data.js whose bank figures are kept for the days the new files do not cover')
    ap.add_argument('--out', default='bank.json'); ap.add_argument('--detail', default=None)
    a = ap.parse_args()
    summaries, rows, reports, said = [], [], [], []
    for f in files_in(a.inputs):
        if f.lower().endswith('.pdf'): s, r = parse(f); summaries.append(s); rows.extend(r)
        elif f.lower().endswith('.csv'): reports.append(parse_deposit_report(f)); said.append(report_span(f))
    base = (bank_in(a.merge) if a.merge else None) or dict(months=[], statementTotals={}, cells=[])
    agg = collections.defaultdict(lambda: [0, 0.0])
    def add(month, week, date, cat, source, n, amount):
        k = (month, week, date, cat, source); agg[k][0] += n; agg[k][1] += amount
    # what is already loaded stays, except the days a new statement covers
    covered = lambda d: any(s['start'] <= d <= s['end'] for s in summaries)
    ends = [s['end'] for s in summaries] + [base.get('statementEnd') or max([c['date'] for c in base['cells'] if c['month'] in base['months']] or [''])]
    statement_end = max(ends)
    spans = [sp or (min(r['date'] for r in rep), max(r['date'] for r in rep)) for rep, sp in zip(reports, said) if rep or sp]      # a weekly report replaces only its own days: the earlier weeks stay
    for c in base['cells']:
        if not covered(c['date']) and (c['date'] <= statement_end or not any(x <= c['date'] <= y for x, y in spans)): add(c['month'], c['week'], c['date'], c['cat'], c['source'], c['n'], c['amount'])
    for r in rows: add(r['month'], r['week'], r['date'], r['cat'], r['source'], 1, r['amount'])
    # the weekly report fills the days after the last statement; inside a statement it is only a cross-check
    seen = {}
    for rep in reports:
        for r in rep: seen.setdefault(r['date'], []).append(r)   # a later report replaces the same day of an earlier one
        for d in {r['date'] for r in rep}: seen[d] = [r for r in rep if r['date'] == d]
    extra = [r for d, rs in sorted(seen.items()) if d > statement_end for r in rs]
    for r in extra: add(r['month'], r['week'], r['date'], r['cat'], r['source'], 1, r['amount'])
    for s in summaries:
        inside = [r for d, rs in seen.items() if s['start'] <= d <= s['end'] for r in rs]
        if inside and abs(sum(r['amount'] for r in inside) - s['deposits']) > 0.01:
            print(f'WARNING {s["month"]}: the deposit report has ${sum(r["amount"] for r in inside):,.2f} in the statement period, the statement ${s["deposits"]:,.2f}; the statement is used', file=sys.stderr)
    totals = dict(base.get('statementTotals') or {})
    totals.update({s['month']: dict(deposits=round(s['deposits'], 2), debits=round(s['debits'], 2)) for s in summaries})
    out = dict(
        account='Helixona Inc operating account (F&M Bank)',
        months=sorted(set(base.get('months') or []) | set(s['month'] for s in summaries)),   # months with a statement
        lastDate=max(k[2] for k in agg),
        statementEnd=statement_end,
        statementTotals=totals,
        reportThrough=max([base.get('reportThrough') or ''] + [sp[1] for sp in said if sp] + [statement_end]),      # the last day a weekly report or a statement covers
        categories=[dict(id=i, label=l) for i, l in CATS],
        cells=[dict(month=k[0], week=k[1], date=k[2], cat=k[3], source=k[4], n=v[0], amount=round(v[1], 2)) for k, v in sorted(agg.items())],
    )
    json.dump(out, open(a.out, 'w'), separators=(',', ':'))
    if a.detail: json.dump(dict(summaries=summaries, deposits=rows + extra), open(a.detail, 'w'), indent=0)
    print(f'{len(summaries)} statements (${sum(r["amount"] for r in rows):,.2f} in {len(rows)} deposits), {len(extra)} later deposits from the deposit report (${sum(r["amount"] for r in extra):,.2f}); bank data through {out["lastDate"]} -> {a.out}')

if __name__ == '__main__':
    main()
