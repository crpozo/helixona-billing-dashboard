// Download the eCW eBO reports the dashboard uses, as CSV, through eBO's report service.
// usage: node fetch.js <outDir> [only]      (credentials: ECW_BOT_USER / ECW_BOT_PASSWORD; nothing personal is printed)
const fs = require('fs');
const path = require('path');
const out = process.argv[2] || 'out';
const only = process.argv[3];
const today = new Date().toLocaleDateString('en-CA', { timeZone: 'America/Los_Angeles' });
const year = today.slice(0, 4);
const multi = (k, vs) => vs.map((v) => [k, v]);
const dates = (a, b) => [['Filter Date Type', 'Custom Date'], ['BeginDate', a], ['EndDate', b], ['X', '0']];
const FROM = process.env.ECW_FROM || '2021-01-01';
const groups = (gs, n) => gs.concat(Array(n - gs.length).fill('None')).map((g, i) => ['g' + (i + 1), g]).concat(Array.from({ length: Math.min(n, 5) }, (_, i) => ['sub_total_' + (i + 1), 'No']));
const VISIT_BASE = [...multi('locked', ['Locked', 'Unlocked']), ...multi('billable', ['Yes', 'No']), ...multi('done', ['Done', ' ']), ['enctype', '1']];
const REPORTS = {
  claims: { id: 'iCA3BFA55AF6248F4867C0D816CD4C2B2', range: [FROM, today], params: [['filter_charges', 'Service Date'], ['tran_type', 'Unassociated'],
    ...groups(['Facility', 'Visit Status', 'Patient Name', 'Payer Name'], 4).filter(([k]) => k !== 'sub_total_4'), ['facts_type', 'Claim Level'], ...multi('facts_date', ['Service Date', 'Claim Date']),
    ...multi('facts_fin', ['Billed Charge', 'Payer Charge', 'Self Charge', 'Payments', 'Payer Payment', 'Patient Payment', 'Contractual Adjustment', 'Payer Withheld', 'Writeoff Adjustment', 'Refund', 'Change']),
    ...multi('add_columns', ['Current Claim Status', 'Claim Status Group', 'Visit Type', 'Facility', 'Facility POS', 'Appointment / Servicing Provider', 'Rendering Provider', 'Resource Provider', 'Claim No', 'Claim Voided']),
    ...multi('info_patient', ['Patient Name', 'Patient Acct No'])] },
  aging: { id: 'i8714C0325C3D46D89F02C5550818DA0E', params: [['UseDate', 'No'], ['FilterClaimsBy', 'Claim Date'], ...dates('2000-01-01', today), ['aging_date', 'Claim Date'], ['Collection Status', 'All'], ['balance_type', 'All Balances'], ['Ins Type', 'All'],
    ...groups(['Facility', 'Patient Name', 'Visit Type', 'Visit Status'], 4).filter(([k]) => k !== 'sub_total_4'),
    ...multi('facts', ['0 - 30 Days', '31 - 60 Days', '61 - 90 Days', '91 - 120 Days', '121 - 150 Days', '151 - 180 Days', '> 180 Days', '181 - 210 Days', '211 - 240 Days', '241 - 270 Days', '271 - 300 Days', '301 - 330 Days', '331 - 360 Days', '> 360 Days', 'Claims Not Submitted'])] },
  denials: { id: 'i29B521667343490DAFAAC98F2044DF0C', range: [FROM, today], params: [['filter_charges', 'Service Date'], ['tran_type', 'Unassociated'],
    ...groups(['Facility', 'Patient Name', 'Payer Name', 'Visit Status'], 4).filter(([k]) => k !== 'sub_total_4'), ['facts', 'Denial Amount'], ['facts_type', 'Summary'],
    ...multi('Code', ['CAS Code', 'Remark Code']), ...multi('MEP', ['Manual Posting', 'ERA Posting']), ['IncludeVoidedClaims', 'Yes']] },
  visits: { id: 'i18E382EF36654DE48AA464B53585EC33', range: [FROM, today], params: [...VISIT_BASE,
    ...multi('count', ['Visit Count', 'Patient Count', 'Office Visits', 'Out of Office Visits', 'Recurring Visits (Visits requiring follow-up)', 'Locked Visits', 'Unlocked Visits', 'Marked Done Visits']),
    ...groups(['Facility', 'Visit Status', 'Visit Type', 'Patient Name'], 6)] },
  visits_daily: { id: 'i18E382EF36654DE48AA464B53585EC33', range: [process.env.ECW_DAILY_FROM || year + '-01-01', today], params: [...VISIT_BASE,
    ...multi('count', ['Visit Count', 'Locked Visits', 'Unlocked Visits']), ...groups(['Appointment Date', 'Visit Status', 'Visit Type', 'Patient Name'], 6)] },
};
const day = (d, n) => { const x = new Date(d + 'T00:00:00Z'); x.setUTCDate(x.getUTCDate() + n); return x.toISOString().slice(0, 10); };
const span = (a, b) => Math.round((new Date(b + 'T00:00:00Z') - new Date(a + 'T00:00:00Z')) / 864e5);
// eBO's gateway drops a request that takes more than a few minutes, so a long period is asked for in pieces and a piece that fails is halved
const pieces = (a, b, days) => { const out = []; for (let s = a; s <= b; s = day(s, days)) out.push([s, day(s, days - 1) < b ? day(s, days - 1) : b]); return out; };
require('./ebo.js').session(async ({ p, log }) => {
  fs.mkdirSync(out, { recursive: true });
  const ask = async (r, params) => {
    const qs = 'fmt=CSV&v=3&async=OFF&' + params.map(([k, v]) => 'p_' + encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&');
    for (let attempt = 0; attempt < 2; attempt++) {
      const x = await p.evaluate(async (u) => {
        const c = new AbortController(); const t = setTimeout(() => c.abort(), 210000);
        try {
          const q = await fetch(u, { credentials: 'include', signal: c.signal });
          const text = await q.text();
          return { s: q.status, ct: q.headers.get('content-type'), text };
        } catch (e) { return { s: 0, err: String(e).slice(0, 80) }; } finally { clearTimeout(t); }
      }, '/bi/v1/disp/rds/reportData/report/' + r.id + '?' + qs);
      if (x.s === 200 && /text\/plain/.test(x.ct || '')) return x.text;
      if (x.s === 0) return null;                    // too slow: the caller halves the period
      console.log('  refused', x.s, x.ct, (x.text || '').replace(/\s+/g, ' ').slice(0, 900));
    }
    return null;
  };
  const result = {};
  for (const [name, r] of Object.entries(REPORTS)) {
    if (only && only !== name) continue;
    const t0 = Date.now(); let header = null; const lines = []; let failed = false, n = 0;
    const todo = r.range ? pieces(r.range[0], r.range[1], Number(process.env.ECW_PIECE_DAYS || 92)) : [null];
    while (todo.length && !failed) {
      const pc = todo.shift();
      const text = await ask(r, pc ? [...dates(pc[0], pc[1]), ...r.params] : r.params);
      if (text === null) {
        if (pc && span(pc[0], pc[1]) >= 2) { const mid = day(pc[0], Math.floor(span(pc[0], pc[1]) / 2)); todo.unshift([pc[0], mid], [day(mid, 1), pc[1]]); console.log(name, 'halving', pc.join('..')); }
        else failed = true;
        continue;
      }
      const ls = text.replace(/^﻿/, '').split(/\r?\n/).filter((l) => l.length);
      if (!header) header = ls[0];
      if (ls[0] !== header) { console.log(name, 'header changed in', pc); failed = true; break; }
      for (const l of ls.slice(1)) lines.push(l);
      n++; if (pc) console.log(name, pc.join('..'), ls.length - 1, 'rows', Math.round((Date.now() - t0) / 1000) + 's');
    }
    if (failed || !header) { result[name] = 'FAILED'; console.log(name, 'FAILED'); continue; }
    fs.writeFileSync(path.join(out, name + '.csv'), header + '\n' + lines.join('\n') + '\n');
    result[name] = { rows: lines.length, pieces: n, seconds: Math.round((Date.now() - t0) / 1000), from: r.range ? r.range[0] : null, to: r.range ? r.range[1] : null };
    console.log(name, JSON.stringify(result[name]));
  }
  result.asOf = today;
  fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(result, null, 1));
  console.log(JSON.stringify(result));
});
