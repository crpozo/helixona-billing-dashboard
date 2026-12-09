// eBO (Cognos) session: sign in on the eBO host directly. Credentials come from the environment and are never printed.
const { chromium } = require('playwright');
const EBO = process.env.ECW_EBO_URL;   // the practice's eBO address; kept out of this public repository
if (!EBO || !process.env.ECW_BOT_USER || !process.env.ECW_BOT_PASSWORD) { console.error('Set ECW_EBO_URL, ECW_BOT_USER and ECW_BOT_PASSWORD.'); process.exit(2); }
exports.EBO = EBO;
exports.session = async (fn) => {
  const b = await chromium.launch({ channel: 'chromium' });
  const ctx = await b.newContext({
    viewport: { width: 1600, height: 950 }, acceptDownloads: true,
    userAgent: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  });
  const log = [];
  // this network rejects some requests at random with a 400 before they reach eCW: ask again
  await ctx.route('**/*', async (route) => {
    const rq = route.request();
    if (!/ecwcloud\.com/.test(rq.url())) return route.continue();
    for (let i = 0; i < 8; i++) {
      try {
        const r = await route.fetch({ timeout: 900000 });
        if (r.status() !== 400) return route.fulfill({ response: r });
      } catch (e) { /* retry */ }
      await new Promise((z) => setTimeout(z, 150 * (i + 1)));
    }
    log.push('GAVEUP ' + rq.url().split('?')[0].slice(-60));
    return route.continue().catch(() => {});
  });
  const p = await ctx.newPage();
  p.on('dialog', (d) => { log.push('DIALOG ' + d.message().slice(0, 120)); d.accept().catch(() => {}); });
  ctx.on('page', (q) => log.push('NEWPAGE ' + q.url().slice(0, 100)));
  try {
    await p.goto(EBO, { waitUntil: 'load', timeout: 120000 });
    await p.waitForTimeout(5000);
    const info = await p.evaluate(() => [...document.querySelectorAll('input,button')].filter((e) => e.offsetParent).map((e) => e.tagName + ':' + e.type + ':' + e.id + ':' + e.name));
    log.push('FIELDS ' + info.join(' '));
    const u = await p.$('input[type=text]:visible, input:not([type]):visible');
    const pw = await p.$('input[type=password]:visible');
    await u.fill(process.env.ECW_BOT_USER);
    await pw.fill(process.env.ECW_BOT_PASSWORD);
    await pw.press('Enter');
    await p.waitForTimeout(25000);
    await fn({ p, ctx, log });
  } catch (e) {
    console.log('ERR', String(e).slice(0, 400));
    await p.screenshot({ path: 'err.png' }).catch(() => {});
  } finally {
    await b.close();
  }
};
