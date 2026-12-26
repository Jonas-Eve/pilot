#!/usr/bin/env node
/* Browser test of assets/templates/pilot-dashboard.html.tmpl: renders it (as /pilot-dashboard does), loads it in headless Chromium with a stubbed
 * `window.claude` (an in-memory db holding the documents of scripts/demo_snapshot.py: project, change and run events, wiki, architecture, design, prototypes)
 * and checks the board (where each change and ticket sits, what each card launches), the runs and their buttons, the wiki and
 * architecture tabs, the search, the role, the language switch and the renderer's HTML escaping.
 * Run: node scripts/test_dashboard.js   (needs `playwright` with a Chromium available, and python3) */
const { chromium } = require('playwright');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');

const TEMPLATE = path.resolve(__dirname, '../assets/templates/pilot-dashboard.html.tmpl');
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'pilot-dashboard-'));
const REPO = 'Jonas-Eve/pilot';
const render = (name, file) => {
  const out = fs.readFileSync(TEMPLATE, 'utf8').split('{{PROJECT_NAME}}').join(esc(name)).split('{{REPO}}').join(REPO).split('{{PILOT_VERSION}}').join('1.2.3').split('{{DEPLOYED_AT}}').join('2026-01-02T03:04:05Z');
  if (out.includes('{{')) throw new Error('unrendered placeholder');
  fs.writeFileSync(file, out); return 'file://' + file;
};
const FILE = render('pilot', path.join(TMP, 'page.html'));

// the demo documents, by collection
const DEMO = path.join(TMP, 'demo');
execFileSync('python3', [path.resolve(__dirname, 'demo_snapshot.py'), '--dir', DEMO]);
const load = () => {
  const d = { project: [], events: [], design: [], wiki: [], architecture: [], protos: [], protoHtml: [] };
  for (const f of fs.readdirSync(DEMO)) {
    const x = JSON.parse(fs.readFileSync(path.join(DEMO, f)));
    if (f === 'project.json') d.project.push(x); else if (f === 'design.json') d.design.push(x); else if (f === 'wiki.json') d.wiki.push(x);
    else if (f === 'architecture.json') d.architecture.push(x); else if (f.startsWith('run-') || f.startsWith('change-')) d.events.push(x);
    else if (f.startsWith('protoHtml-')) d.protoHtml.push(x); else if (f.startsWith('proto-')) d.protos.push(x);
  }
  return d;
};
const STUB = (docs) => `
(() => {
  const OPTS = ${JSON.stringify(docs)};
  const data = {}; const listeners = {};
  ['project', 'events', 'design', 'wiki', 'architecture', 'protos', 'protoHtml', 'meta'].forEach((c) => { data[c] = {}; listeners[c] = []; });
  ['project', 'events', 'design', 'wiki', 'architecture', 'protos'].forEach((c) => OPTS[c].forEach((d, k) => { data[c][c[0] + k] = d; }));
  OPTS.protoHtml.forEach((d) => { data.protoHtml[d.n + '-' + d.k] = d; });
  const snap = (c) => ({ docs: Object.entries(data[c]).map(([id, d]) => ({ id, data: () => d, exists: true })) });
  const fire = (c) => listeners[c].forEach((f) => f(snap(c)));
  const sub = (c) => ({ onSnapshot: (next) => { listeners[c].push(next); setTimeout(() => next(snap(c)), 0); return () => {}; } });
  window.__uses = []; window.__push = (c, id, d) => { data[c][id] = d; fire(c); };
  window.claude = { use: async (name) => {
    window.__uses.push(name);
    if (name === 'db') return { collection: (c) => Object.assign(sub(c), { orderBy: () => ({ limit: () => sub(c) }) }),
      doc: (p) => ({ get: async () => { const [c, id] = p.split('/'); const d = (data[c] || {})[id]; return { id, exists: !!d, data: () => d }; } }) };
    return null;
  } };
})();`;

(async () => {
  const browser = await chromium.launch();
  const results = [];
  const check = (name, ok, detail) => { results.push(!!ok); console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '  -> ' + detail)); };
  const open = async (opts = {}, docs = load()) => {
    const page = await browser.newPage({ viewport: { width: 1400, height: 1000 }, deviceScaleFactor: 1 });
    page.setDefaultTimeout(6000);
    page.errors = []; page.on('pageerror', (e) => page.errors.push(String(e)));
    await page.addInitScript(`try{localStorage.setItem('cp.lang',${JSON.stringify(opts.lang || 'fr')});localStorage.setItem('cp.role',${JSON.stringify(opts.role || 'tous')});${opts.me ? `localStorage.setItem('cp.me',${JSON.stringify(opts.me)});` : ''}}catch(e){}`);
    await page.addInitScript(STUB(docs));
    await page.goto(opts.file || FILE + (opts.hash || '')); await page.waitForTimeout(400);
    return page;
  };
  const col = (page, key) => page.$$eval(`[data-col="${key}"] .card:not(.run)`, (cs) => cs.map((c) => c.getAttribute('data-id')));
  const hrefOf = (page, sel) => page.$eval(sel, (a) => decodeURIComponent((a.href.split('?q=')[1] || '').split('&repo=')[0])).catch(() => null);
  const text = (page, sel) => page.textContent(sel);
  // a run is answered on the page of its entry, or on its own when the board has no entry for it
  const go = async (page, id) => { await page.evaluate((i) => { location.hash = '#e/' + encodeURIComponent(i); }, id); await page.waitForTimeout(150); };
  const board = async (page) => { await page.evaluate(() => { location.hash = '#travail'; }); await page.waitForTimeout(150); };
  // a build is launched through a confirmation: open it from the card's button, read the link it prefills (after choosing a gate, if asked), close it
  const launch = async (page, sel, gate) => { await page.click(sel + ' [data-act="launch-build"]'); if (gate !== undefined) await page.selectOption('.dlg select[data-gate]', gate); const c = await hrefOf(page, '[data-act="confirm-build"]'); await page.click('[data-act="cancel-build"]'); return c; };

  // ---- the board ----
  let page = await open();
  check('title and heading carry the project name', (await page.title()) === 'Cockpit pilot' && /Cockpit pilot/.test(await text(page, 'h1')), await page.title());
  const bad = await open({ me: 'john smith' });
  check('a login that is not a GitHub login is not added to the launched commands', (await bad.$$eval('a.btn[href^="https://claude.ai/code/new"]', (as) => as.map((a) => decodeURIComponent(a.href)))).every((h) => h.indexOf('--who') < 0));
  await bad.close();
  check('only the database capability is requested', JSON.stringify(await page.evaluate(() => window.__uses)) === '["db"]');
  check('footer: version, deployment date, one resync link', (await text(page, '#version')) === 'Cockpit PILOT · v1.2.3 · déployé le 2026-01-02T03:04:05Z' && (await page.$$('#sync a')).length === 1);
  check('À concevoir: an approved change without a plan', JSON.stringify(await col(page, 'plan')) === JSON.stringify(['CHG-004']), JSON.stringify(await col(page, 'plan')));
  check('Conception: a change whose plan phase runs', JSON.stringify(await col(page, 'design')) === JSON.stringify(['CHG-003']), JSON.stringify(await col(page, 'design')));
  const bands = await page.$$eval('.board .band', (bs) => bs.map((b) => b.style.gridColumn));
  check('design and build are two bands: design holds its two columns, build its four', bands[0] === '1 / span 2' && bands[1] === '3 / span 4', JSON.stringify(bands));
  check('Prêt: a change with a plan nobody took', JSON.stringify(await col(page, 'ready')) === JSON.stringify(['CHG-005','CHG-010']), JSON.stringify(await col(page, 'ready')));
  check('En cours: tickets claimed or merged, the rest open', JSON.stringify(await col(page, 'in_progress')) === JSON.stringify(['CHG-001','CHG-008']), JSON.stringify(await col(page, 'in_progress')));
  check('En relecture: every ticket merged', JSON.stringify(await col(page, 'in_review')) === JSON.stringify(['CHG-002']), JSON.stringify(await col(page, 'in_review')));
  check('Bloqué: a change that waits for another open change', JSON.stringify(await col(page, 'blocked')) === JSON.stringify(['CHG-006','CHG-009']), JSON.stringify(await col(page, 'blocked')));
  check('À recetter: the capabilities with a requirement not verified yet', JSON.stringify((await col(page, 'accept')).sort()) === JSON.stringify(['equipment-tracking', 'help-relay', 'journey-planning']), JSON.stringify(await col(page, 'accept')));
  check('a verified capability is not a card of the board but is in the strip', (await page.$$('[data-id="profile"]')).length === 0 && /Recettés \(1\)/.test(await text(page, '.done-fold')));
  check('the verified capabilities are folded in a strip, one click opens it', (await page.$$('.done-fold.shut')).length === 1 && (await (async () => { await page.click('.done-fold .sh'); await page.waitForTimeout(100); return (await page.$$('.done-fold [data-id="profile"]')).length === 1; })()));
  check('change card: tickets merged out of total, its targets and the requirements it touches', /1\/6 tickets fusionnés/.test(await text(page, '[data-id="CHG-001"]')) && /3 exigences/.test(await text(page, '[data-id="CHG-001"]')) && (await page.$$('[data-id="CHG-001"] a.chip[href="#e/journey-planning"]')).length === 1);
  check('a blocked change says which change it waits for', /attend CHG-001/.test(await text(page, '[data-id="CHG-006"]')));
  check('an in-progress change lists its tickets with their state', (await page.$$('[data-id="CHG-001"] ul[data-tickets] li')).length === 6);

  // ---- what a card launches ----
  check('a change to design launches /pilot-tech, never /pilot-build', /claude/.test(await page.$eval('[data-id="CHG-004"]', (e) => e.innerHTML)) && !(await page.$('[data-id="CHG-004"] [data-act="launch-build"]')) && decodeURIComponent(await page.$eval('[data-id="CHG-004"] a[href*="claude"]', (a) => a.href)).includes('/pilot-tech CHG-004'));
  check('a change with a plan builds its open tickets and offers only always, smart, never', (await (async () => { await page.click('[data-id="CHG-005"] [data-act="launch-build"]'); const o = await page.$$eval('.dlg select[data-gate] option', (os) => os.map((x) => x.value)); const n = (await page.$$('.dlg ul[data-tickets] li')).length; await page.click('[data-act="cancel-build"]'); return JSON.stringify(o) === JSON.stringify(['', 'always', 'smart', 'never']) && n === 2; })()));
  check('a build confirmation carries the chosen gate', (await launch(page, '[data-id="CHG-005"]', 'never')) === '/pilot-build CHG-005 --gate never');
  check('a capability to verify launches /pilot-accept', (await hrefOf(page, '[data-id="journey-planning"] a.btn')) === '/pilot-accept journey-planning');
  check('every launch opens claude.ai/code/new for the repository, in a new tab', (await page.$$eval('a.btn[href^="https://claude.ai/code/new"]', (as) => as.length > 0 && as.every((a) => a.target === '_blank'))));
  check('tally: to plan, ready, blocked, to verify, waiting for a human', /2\s*à concevoir/.test(await text(page, '.tally')) && /2\s*prêts/.test(await text(page, '.tally')) && /2\s*bloqués/.test(await text(page, '.tally')) && /3\s*à recetter/.test(await text(page, '.tally')) && /18\s*attendent un humain/.test(await text(page, '.tally')), await text(page, '.tally'));

  await page.goto(FILE + '#aide/workflows'); await page.waitForTimeout(150);
  check('the workflows help says a change’s statuses, not a ticket’s', /à concevoir → prêt à construire/.test(await text(page, 'table')), await text(page, 'table'));
  await page.goto(FILE); await page.waitForTimeout(400);

  // ---- links, detail view and breadcrumb ----
  check('a card’s id and title link to its detail', (await page.$eval('[data-id="CHG-001"] a.ent', (a) => a.getAttribute('href'))) === '#e/CHG-001');
  await page.click('[data-id="CHG-001"] a.ent'); await page.waitForTimeout(150);
  check('a change’s detail: crumbs Work > change, its capability, requirements and tickets as links', JSON.stringify(await page.$$eval('.crumbs a, .crumbs [aria-current]', (n) => n.map((x) => x.textContent))) === JSON.stringify(['Travail', 'CHG-001']) && (await page.$$('.detail .rel a.chip[href="#e/journey-planning"]')).length === 4 && (await page.$$('.detail .sec a.ent[href="#e/CHG-001%2FTCK-02"]')).length === 1);
  const content = await text(page, '.detail');
  check('a change’s detail says its need, each requirement with what happens to it, its decisions and its tickets’ titles', /Besoin/.test(content) && /le voyageur en a besoin/.test(content) && /ajoutée|modifiée/.test(content) && /The system SHALL/.test(content) && /Décisions techniques/.test(content) && /Cache court/.test(content) && /Calcul d'itinéraire sans escalier/.test(content), content.slice(0, 600));
  check('an open ticket behind an unmerged one says what it waits for, not ready', /attend CHG-001\/TCK-02/.test(content), content.slice(-600));
  await page.click('.detail .sec a.ent[href="#e/CHG-001%2FTCK-02"]'); await page.waitForTimeout(150);
  check('a ticket’s breadcrumb goes down from its change, with what it depends on', JSON.stringify(await page.$$eval('.crumbs a, .crumbs [aria-current]', (n) => n.map((x) => x.textContent))) === JSON.stringify(['Travail', 'CHG-001', 'CHG-001/TCK-02']) && (await page.$$('.detail .rel a.chip[href="#e/CHG-001%2FTCK-01"]')).length === 1);
  await page.goto(FILE + '#e/CHG-001'); await page.waitForTimeout(150);
  check('a change’s detail shows the workflow in progress: the timeline of each run on it, its current step marked', /Workflow en cours/.test(await text(page, '.detail')) && (await page.$$('.detail .run-tl .tl li.cur')).length >= 1);
  check('a requirement chip opens its capability', (await page.$$('.detail .rel a.chip[href="#e/journey-planning"]')).length >= 1);
  await page.goto(FILE + '#e/CHG-004'); await page.waitForTimeout(150);
  check('a capability no entry carries yet is plain text with its reason, never a dead link', (await page.$$('.detail .rel a.chip[href^="#e/pdf-export"]')).length === 0 && (await page.$$('.detail .rel span.chip[title]')).length >= 1);
  await page.goto(FILE + '#e/journey-planning'); await page.waitForTimeout(150);
  check('a capability’s detail lists its requirements and the open changes that touch it', (await page.$$('.detail .sec li')).length === 3 && (await page.$$('.detail .rel a.chip[href="#e/CHG-001"]')).length === 1 && /Wiki/.test(await text(page, '.crumbs')));
  check('the detail replaces the board and the tabs have no current one', (await page.$$('.board')).length === 0);
  await page.goto(FILE + '#e/NOPE-1'); await page.waitForTimeout(150);
  check('an unknown id says so, with a way back', /introuvable/.test(await text(page, '.detail')));
  await page.goto(FILE + '#wiki'); await page.waitForTimeout(150);
  check('a wiki row whose run is under way keeps the run’s buttons', (await page.$$('[data-entry="equipment-tracking"] [data-act="resume"]')).length === 1);
  await page.goto(FILE + '#architecture/tous'); await page.waitForTimeout(150);
  check('the architecture rows link to their entries and show guidelines and runbooks', (await page.$$('[data-entry="offline-maps"] a.ent')).length === 2 && (await page.$$('[data-entry="silent-feed"]')).length === 1);
  await page.goto(FILE + '#e/offline-maps'); await page.waitForTimeout(150);
  check('a guideline’s detail sits under the Architecture crumb with its sections', /Architecture/.test(await text(page, '.crumbs')) && (await page.$$('.detail .sec')).length === 2);
  await page.goto(FILE + '#travail'); await page.waitForTimeout(150);

  // ---- apps: a chip on the cards and a filter ----

  // ---- the runs: the work tab is the board alone ----
  check('the work tab is the board: no list of runs, builds or decisions beside it', (await page.$$('.board')).length === 1 && (await page.$$('#view .row, #view [data-decide], #view [data-build]')).length === 0);
  const loose = await page.$$eval('.board .card.run', (r) => r.map((x) => x.getAttribute('data-run')));
  check('a run no entry stands for has its own card, none finished and none of a build’s tickets', loose.indexOf('proto/itineraire') > -1 && loose.indexOf('proto/relais') < 0 && !loose.some((r) => /^(build|ticket)\/CHG-001/.test(r)), JSON.stringify(loose));
  check('a waiting run’s card leads to where it is answered', (await page.$eval('[data-id="CHG-002"] [data-act="reply-here"]', (a) => a.getAttribute('href'))) === '#e/CHG-002' && (await page.$eval('[data-run="need/a1b2c3d4"] [data-act="reply-here"]', (a) => a.getAttribute('href'))) === '#e/need%2Fa1b2c3d4');
  check('in a column, what waits for a human comes first, run cards included', await page.$$eval('.board .col[data-col]', (cols) => cols.every((c) => { const f = [...c.querySelectorAll('.card')].map((x) => x.classList.contains('flag')); return f.indexOf(false) < 0 || f.lastIndexOf(true) < f.indexOf(false); })));
  await page.click('button.tog:has-text("Changes")');
  check('a type filter hides the run cards', (await page.$$('.board .card.run')).length === 0 && (await page.$$('.board .card')).length > 0);
  await page.click('button.tog:has-text("Changes")');
  await page.click('button.tog:has-text("Changes")');
  check('the “wait for a human” count follows the type filter', (await page.$eval('[data-tile="human"] strong', (e) => +e.textContent)) < 18);
  await page.click('button.tog:has-text("Changes")');
  await go(page, 'proto/gone');
  check('the page of a run that is over says so', /n’est plus en cours/.test(await text(page, '.detail')));
  await go(page, 'CHG-001');
  const one = await text(page, '[data-build="CHG-001"]');
  check('a change’s page holds its build: its tickets with progress n/m, the waiting one answerable', /1\/6 tickets/.test(one) && (await page.$$('[data-build="CHG-001"] [data-ticket]')).length === 6 && (await page.$$('[data-build="CHG-001"] [data-ticket="CHG-001/TCK-05"][data-state="waiting"] [data-act="answer-ticket"]')).length === 1 && (await page.$$('[data-decide="ticket/CHG-001/TCK-05"]')).length === 1, one);
  check('the build’s own buttons are not repeated under the workflow list', (await page.$$('.run-tl[data-run="build/CHG-001"] .acts')).length === 0);
  check('a ticket line has no session button', (await page.$$('[data-ticket] [data-act="open-session"]')).length === 0);
  await go(page, 'proto/itineraire');
  check('the page of a run under way shows its steps, the current one marked', (await page.$$('.detail [data-run="proto/itineraire"] .tl li[aria-current="step"]')).length === 1);
  await board(page);
  check('the identity banner sits above the board', await page.evaluate(() => { const b = document.querySelectorAll('[data-banner="identity"]'); return b.length === 1 && !!(b[0].compareDocumentPosition(document.querySelector('.board')) & 4); }));

  check('a run waiting for a human flags its card and the tally', await page.$eval('[data-id="CHG-002"]', (c) => c.classList.contains('g-human')) && /18\s*attendent un humain/.test(await text(page, '.tally')), await text(page, '.tally'));
  check('no identity: a banner asks for one and every session counts as someone else’s (no "Ouvrir la session")', /Indiquez votre identifiant/.test(await text(page, '#view')) && (await page.$$('[data-run] [data-act="open-session"]')).length === 0);
  check('no identity: the “Mes runs” filter is disabled', await page.$eval('[data-mine]', (b) => b.disabled));
  await page.close();
  page = await open({ me: 'alice' });
  await go(page, 'CHG-001');
  check('the viewer’s own run: "Ouvrir la session" and "Reprendre"', (await page.$$('[data-build="CHG-001"] [data-act="open-session"]')).length === 1 && (await page.$$('[data-build="CHG-001"] [data-act="resume"]')).length === 1);
  await go(page, 'CHG-002');
  check('a plan to validate says what each ticket touches', (await text(page, '[data-decide="build/CHG-002"]')).indexOf('TCK-01: api (src/**, tests/**)') > -1, await text(page, '[data-decide="build/CHG-002"]'));
  check('someone else’s run: "Reprendre" alone', (await page.$$('[data-decide="build/CHG-002"] [data-act="open-session"]')).length === 0 && (await page.$$('[data-decide="build/CHG-002"] [data-act="resume"]')).length === 1);
  await board(page);
  check('“Mes runs” is off at first and not kept', (await page.$eval('[data-mine]', (b) => !b.disabled && b.getAttribute('aria-pressed'))) === 'false');
  await page.click('[data-mine]');
  check('“Mes runs” keeps the cards and the runs of the viewer’s own sessions only', (await page.$$('[data-id="CHG-001"]')).length === 1 && (await page.$$('[data-id="CHG-002"]')).length === 0 && (await page.$$('[data-run="need/4d5e6f70"]')).length === 1 && (await page.$$('[data-run="need/a1b2c3d4"]')).length === 0);
  await page.fill('#meInput', '');
  check('emptying the identity lifts “Mes runs” and shows the board again', (await page.$eval('[data-mine]', (b) => b.disabled)) && (await page.$$('[data-id="CHG-002"]')).length === 1);
  await page.fill('#meInput', 'alice'); await page.click('[data-mine]'); await page.click('[data-mine]');
  check('a second click lifts the filter', (await page.$$('[data-id="CHG-002"]')).length === 1 && (await page.$$('[data-run="need/a1b2c3d4"]')).length === 1);
  await go(page, 'equipment-tracking');
  check('a CI run offers "Voir le run" and "Reprendre"', (await page.$$('[data-run="accept/equipment-tracking"] [data-act="view-ci"]')).length === 1 && (await page.$$('[data-run="accept/equipment-tracking"] [data-act="resume"]')).length === 1 && (await page.$$('[data-run="accept/equipment-tracking-human"] [data-act="resume"]')).length === 1);
  await go(page, 'CHG-002');
  await page.click('[data-decide="build/CHG-002"] [data-act="resume"]');
  check('resuming asks a confirmation, then launches /pilot-build --resume on the ticket', (await page.$$('.dlg')).length === 1 && (await hrefOf(page, '[data-act="confirm-resume"]')) === '/pilot-build --resume CHG-002 --who alice');
  await page.click('[data-act="cancel-resume"]');
  await go(page, 'need/a1b2c3d4');
  check('a run without target resumes by its run id', await (async () => { await page.click('[data-decide="need/a1b2c3d4"] [data-act="resume"]'); const c = await hrefOf(page, '[data-act="confirm-resume"]'); await page.click('[data-act="cancel-resume"]'); return c === '/pilot-need --resume need/a1b2c3d4 --who alice'; })());
  check('an escalation or a discussion offers resuming in a session, no reply', (await page.$$('[data-decide="need/a1b2c3d4"] [data-reply]')).length === 0 && (await page.$$('[data-decide="need/a1b2c3d4"] [data-act="resume"]')).length === 1);
  await go(page, 'CHG-001');
  check('an escalation says why, no reply', (await page.$$('[data-decide="ticket/CHG-001/TCK-05"] [data-reply]')).length === 0 && /tests-failing/.test(await text(page, '[data-decide="ticket/CHG-001/TCK-05"]')));
  await page.click('[data-decide="ticket/CHG-001/TCK-05"] button:has-text("Workflow")');
  check('the steps of a run’s workflow, the current one marked', (await page.$$('[data-decide="ticket/CHG-001/TCK-05"] .tl li')).length > 5 && (await page.$$('[data-decide="ticket/CHG-001/TCK-05"] .tl li.cur')).length === 1);
  // ---- the decisions: cards answered here, resumed in a session ----
  await go(page, 'CHG-003');
  check('a question card states the problem, its replies and no recommendation', /parcours/.test(await text(page, '[data-decide="tech/CHG-003"]')) && !/recommandé/.test(await text(page, '[data-decide="tech/CHG-003"]')) && (await page.$$('[data-decide="tech/CHG-003"] input[type=radio]')).length === 3);
  check('a decision card names the branch where its work is parked', /pilot-run\/tech\/CHG-003/.test(await text(page, '[data-decide="tech/CHG-003"]')));
  check('the reply button waits for a choice', await page.$eval('[data-reply="tech/CHG-003"]', (b) => b.disabled));
  await page.check('[data-decide="tech/CHG-003"] [data-choice="yes"]');
  check('a chosen option enables it', !(await page.$eval('[data-reply="tech/CHG-003"]', (b) => b.disabled)));
  await page.click('[data-reply="tech/CHG-003"]');
  check('it asks a confirmation, then prefills /pilot-tech --resume with --reply (step, wait_id, choice)', (await hrefOf(page, '[data-act="confirm-resume"]')) === `/pilot-tech --resume CHG-003 --reply '{"step":"ask-write","wait_id":"4","choice":"yes","text":""}' --who alice`, await hrefOf(page, '[data-act="confirm-resume"]'));
  await page.click('[data-act="cancel-resume"]');
  await go(page, 'CHG-002');
  await page.check('[data-decide="build/CHG-002"] [data-choice="reject:modification"]');
  check('a gate choice that needs a remark keeps the button disabled until one is typed', await page.$eval('[data-reply="build/CHG-002"]', (b) => b.disabled));
  await page.fill('[data-remark="build/CHG-002"]', "l'e2e manque");
  check('a typed remark enables it', !(await page.$eval('[data-reply="build/CHG-002"]', (b) => b.disabled)));
  await page.click('[data-reply="build/CHG-002"]');
  check('the gate reply carries the choice and the remark, a quote escaped for the shell', (await hrefOf(page, '[data-act="confirm-resume"]')) === `/pilot-build --resume CHG-002 --reply '{"step":"final-gate","wait_id":"5","choice":"reject:modification","text":"l'\\''e2e manque"}' --who alice`, await hrefOf(page, '[data-act="confirm-resume"]'));
  await page.click('[data-act="cancel-resume"]');
  check('a gate lists what the run changed, each file linking to its branch', await page.evaluate(() => { const l = [...document.querySelectorAll('[data-decide="build/CHG-002"] .changes a')]; return l.length === 3 && /Changements · 14/.test(document.querySelector('[data-decide="build/CHG-002"] .changes summary').textContent) && l[0].href === 'https://github.com/Jonas-Eve/pilot/blob/pilot-run/build/CHG-002/src/places.py' && /… \+11/.test(document.querySelector('[data-decide="build/CHG-002"] .changes').textContent); }));
  check('a gate’s buttons follow the cockpit language (French here) and explain themselves; the value sent stays the workflow’s result', await page.evaluate(() => { const d = document.querySelector('[data-decide="build/CHG-002"]'); const lab = (v) => d.querySelector('[data-choice="' + v + '"]').closest('label').textContent; return /^\s*Valider/.test(lab('ok')) && /^\s*Demander une modification/.test(lab('reject:modification')) && /^\s*Demander un autre avis/.test(lab('reject:review')) && /Le développeur reprend le code/.test(lab('reject:modification')) && [...d.querySelectorAll('.dopt strong')].every((x) => !['validate', 'modification', 'review', 'substance', 'wording', 'execution'].includes(x.textContent)); }));
  check('a gate shows its dossier', /Le CLI affiche au plus N lieux/.test(await text(page, '[data-decide="build/CHG-002"]')));
  check('a gate says why a human decides', /Pourquoi une validation humaine/.test(await text(page, '[data-decide="build/CHG-002"]')) && /BY judgment/.test(await text(page, '[data-decide="build/CHG-002"]')));
  check('a gate lists the technical adjustments of its build', /Ajustements techniques/.test(await text(page, '[data-decide="build/CHG-002"]')) && /pagination côté serveur/.test(await text(page, '[data-decide="build/CHG-002"]')));
  check('a gate shows the exact document to validate', /À valider \(texte exact\)/.test(await text(page, '[data-decide="build/CHG-002"]')) && /changes\/CHG-002\/change\.md/.test(await text(page, '[data-decide="build/CHG-002"]')) && /Limiter le nombre de lieux/.test(await text(page, '[data-decide="build/CHG-002"]')));
  await go(page, 'tech/77aa');
  check('a gate without a card cannot be answered here', (await page.$$('[data-decide="tech/77aa"] [data-reply]')).length === 0 && (await page.$$('[data-decide="tech/77aa"] [data-act="resume"]')).length === 1);
  await go(page, 'CHG-001');
  await page.evaluate(() => window.__push('events', 'live1', { kind: 'run', run: 'ticket/CHG-001/TCK-02', workflow: 'ticket', target: ['CHG-001/TCK-02'], step: 'end', state: 'done', loops: {}, action: 'end', at: new Date(Date.now() + 5000).toISOString() }));
  await page.waitForTimeout(200);
  check('a live "done" event marks the ticket done in its build', (await page.$$('[data-ticket="CHG-001/TCK-02"][data-state="done"]')).length === 1);
  await board(page);
  await page.evaluate(() => window.__push('events', 'live-ip', { kind: 'run', run: 'ticket/CHG-005/TCK-01', workflow: 'ticket', target: ['CHG-005/TCK-01'], step: 'implement', state: 'running', loops: {}, action: 'advance:ok', at: new Date(Date.now() + 6000).toISOString() }));
  await page.waitForTimeout(200);
  check('a ready ticket with a running run is in progress, not ready, and no longer launchable', (await col(page, 'in_progress')).indexOf('CHG-005') > -1 && (await col(page, 'ready')).indexOf('CHG-005') < 0 && (await page.$$('[data-id="CHG-005"] [data-act="launch-build"]')).length === 0);
  await page.evaluate(() => window.__push('events', 'live-ip', { kind: 'run', run: 'ticket/CHG-005/TCK-01', workflow: 'ticket', target: ['CHG-005/TCK-01'], step: 'implement', state: 'waiting', reason: 'deps', loops: {}, action: 'park', at: new Date(Date.now() + 7000).toISOString() }));
  await page.waitForTimeout(200);
  check('a ticket whose run waits on a condition stays ready', (await col(page, 'ready')).indexOf('CHG-005') > -1);
  await page.evaluate(() => window.__push('events', 'live-ip', { kind: 'run', run: 'ticket/CHG-005/TCK-01', workflow: 'ticket', target: ['CHG-005/TCK-01'], step: 'end', state: 'done', loops: {}, action: 'end', at: new Date(Date.now() + 8000).toISOString() }));
  const gateCard = { kind: 'gate', step: 'final-gate', title: 'Final gate', choices: [{ result: 'ok', label: 'validate', note: false }, { result: 'reject:modification', label: 'modification', to: 'implement', note: true }] };
  const at = (ms) => new Date(Date.now() + ms).toISOString();
  await go(page, 'CHG-002');
  await page.evaluate(([a, b, c]) => {
    window.__push('events', 'live2', { kind: 'run', run: 'build/CHG-002', workflow: 'build', target: ['CHG-002'], step: 'final-gate', state: 'waiting-human', loops: {}, action: 'advance:ok', wait_id: '8', awaiting: { kind: 'gate', step: 'final-gate' }, card: a, at: b });
    window.__push('events', 'live3', { kind: 'run', run: 'build/CHG-004', workflow: 'build', target: ['CHG-004'], step: 'ask', state: 'waiting-human', loops: {}, action: 'advance:blocked', wait_id: '3', question: 'Garder la limite ?', card: { kind: 'yes-no', point: 'Garder la limite ?', options: [{ label: 'yes', effect: 'simple', cost: 'rigide' }, { label: 'no', effect: 'souple', cost: 'complexe' }] }, at: c });
  }, [gateCard, at(6000), at(7000)]);
  await page.waitForTimeout(250);
  check('a live event moves the run on: the draft of the earlier wait is dropped', (await page.inputValue('[data-remark="build/CHG-002"]')) === '' && (await page.$$('[data-decide="build/CHG-002"] input:checked')).length === 0);
  await page.check('[data-decide="build/CHG-002"] [data-choice="ok"]'); await page.click('[data-reply="build/CHG-002"]');
  check('a gate known from a live event (wait_id at the top) is answered with that wait_id', (await hrefOf(page, '[data-act="confirm-resume"]')) === `/pilot-build --resume CHG-002 --reply '{"step":"final-gate","wait_id":"8","choice":"ok","text":""}' --who alice`, await hrefOf(page, '[data-act="confirm-resume"]'));
  await page.click('[data-act="cancel-resume"]');
  await go(page, 'CHG-004');
  check('a question known from a live event (no awaiting) is a card to decide, not an escalation', (await page.$$('[data-decide="build/CHG-004"][data-kind="question"]')).length === 1);
  check('a yes-no card is worded in the page language', /Oui/.test(await text(page, '[data-decide="build/CHG-004"]')) && /Non/.test(await text(page, '[data-decide="build/CHG-004"]')));
  await page.check('[data-decide="build/CHG-004"] [data-choice="no"]'); await page.click('[data-reply="build/CHG-004"]');
  check('its reply carries the yes-no label', (await hrefOf(page, '[data-act="confirm-resume"]')) === `/pilot-build --resume CHG-004 --reply '{"step":"ask","wait_id":"3","choice":"no","text":""}' --who alice`, await hrefOf(page, '[data-act="confirm-resume"]'));
  await page.click('[data-act="cancel-resume"]');
  await page.evaluate((b) => window.__push('events', 'live4', { kind: 'run', run: 'build/CHG-004', workflow: 'build', target: ['CHG-004'], step: 'ask', state: 'waiting-human', loops: {}, action: 'advance:blocked', question: 'Sans identifiant', at: b }), at(8000));
  await page.waitForTimeout(250);
  check('a question without wait_id cannot be answered here: a note and the resume button', (await page.$$('[data-decide="build/CHG-004"] [data-reply]')).length === 0 && (await page.$$('[data-decide="build/CHG-004"] [data-noreply]')).length === 1 && (await page.$$('[data-decide="build/CHG-004"] [data-act="resume"]')).length === 1);
  await page.evaluate((b) => window.__push('events', 'live-gap', { kind: 'run', run: 'proto/gapdemo', workflow: 'proto', step: 'gap', state: 'waiting-human', loops: {}, action: 'advance:ok', wait_id: '1', awaiting: { kind: 'gate', step: 'gap' }, card: { kind: 'gate', step: 'gap', title: 'Gap with the design system', choices: [{ result: 'ok', label: 'create', note: false }], gap: ['Puce de filtre absente'] }, at: b }), at(7000));
  await go(page, 'proto/gapdemo');
  check('the gap gate names the missing elements and offers to create them', /Puce de filtre absente/.test(await text(page, '[data-decide="proto/gapdemo"]')) && /Créer les éléments/.test(await text(page, '[data-decide="proto/gapdemo"]')));
  const bob = { kind: 'web', who: 'bob', url: null, started: at(0) };
  await page.evaluate(([a, b, s, c]) => {
    window.__push('events', 'fix-tech', { kind: 'run', run: 'tech/CHG-005', workflow: 'tech', target: ['CHG-005'], step: 'gate', state: 'waiting-human', loops: {}, action: 'advance:ok', wait_id: '1', at: a });
    window.__push('events', 'fix-fail', { kind: 'run', run: 'ticket/CHG-001/TCK-03', workflow: 'ticket', target: ['CHG-001/TCK-03'], step: 'end', state: 'done', result: 'failed', loops: {}, action: 'end', at: b });
    window.__push('events', 'fix-bob', { kind: 'run', run: 'ticket/CHG-001/TCK-06', workflow: 'ticket', target: ['CHG-001/TCK-06'], step: 'ask', state: 'waiting-human', loops: {}, action: 'advance:blocked', wait_id: '1', question: 'x ?', session: s, at: c });
  }, [at(9000), at(9100), bob, at(9200)]);
  await board(page);
  check('a change a tech run works on is in design, whatever its plan', (await col(page, 'design')).indexOf('CHG-005') > -1 && (await col(page, 'ready')).indexOf('CHG-005') < 0);
  await go(page, 'CHG-001');
  check('an abandoned ticket is shown failed, not done', (await page.$$('[data-ticket="CHG-001/TCK-03"][data-state="failed"]')).length === 1);
  check('no page errors', page.errors.length === 0, page.errors.join('|'));
  await page.close();

  // ---- roles, search, language ----
  page = await open({ role: 'produit' });
  check('product role: the À planifier and À recetter stages are wide, the build stage is a narrow strip', (await page.$$('.band.shut')).length === 1 && /réalisation/i.test(await page.$eval('.band.shut', (b) => b.textContent)));
  check('product role: no architecture tab, a wiki and a design tab', !(await page.$('nav.tabs a[href="#architecture"]')) && !!(await page.$('nav.tabs a[href="#wiki"]')) && !!(await page.$('nav.tabs a[href="#design"]')));
  await page.fill('#searchText', 'ascenseur');
  const found = await page.$$eval('.card:not(.run)', (cs) => cs.map((c) => c.getAttribute('data-id')));
  check('search filters the cards on id, title and description', found.length > 0 && found.every((id) => ['CHG-005', 'equipment-tracking'].indexOf(id) > -1), JSON.stringify(found));
  await page.close();
  page = await open({ lang: 'en' });
  check('English: the stages, the counts and the buttons are translated', /To design/.test(await text(page, '.board')) && /to design/.test(await text(page, '.tally')) && /Resume|Answer/.test(await text(page, '#view')) && !/Reprendre|À planifier/.test(await text(page, '.board')), (await text(page, '.board')).slice(0, 200));
  await go(page, 'CHG-002');
  check('English: a gate’s buttons are translated too', await page.evaluate(() => { const d = document.querySelector('[data-decide="build/CHG-002"]'); const lab = (v) => d.querySelector('[data-choice="' + v + '"]').closest('label').textContent; return /^\s*Validate/.test(lab('ok')) && /^\s*Request a change/.test(lab('reject:modification')) && /^\s*Ask another opinion/.test(lab('reject:review')); }));
  await page.close();

  // ---- the tabs ----
  page = await open({ hash: '#wiki' });
  check('Wiki: the vision, the personas and every capability are listed', !!(await page.$('[data-entry="VISION"]')) && !!(await page.$('[data-entry="personas"]')) && (await page.$$('[data-entry="journey-planning"], [data-entry="equipment-tracking"], [data-entry="profile"], [data-entry="help-relay"]')).length === 4);
  check('Wiki: an entry is changed through a new need, never retired from here', (await hrefOf(page, '[data-entry="journey-planning"] a.btn:has-text("Modifier")')) === '/pilot-need "Modifier journey-planning : ' && (await page.$$('[data-entry="journey-planning"] a.btn:has-text("Retirer")')).length === 0);
  check('Wiki: the vision cannot be retired', (await page.$$('[data-entry="VISION"] a.btn:has-text("Retirer")')).length === 0);
  check('Wiki: a capability shows its verified requirements', /2\/2/.test(await text(page, '[data-entry="profile"]')) && /0\/3/.test(await text(page, '[data-entry="journey-planning"]')));
  await page.click('nav.sub >> text=Personas'); await page.waitForTimeout(150);
  check('Wiki: a sub-tab keeps one kind', (await page.$$('[data-entry]')).length === 1);
  await page.close();
  page = await open({ hash: '#architecture' });
  check('Architecture: overview, guidelines, component and runbook', (await page.$$('[data-entry]')).length === 5);
  check('Architecture: the tab counts what it lists', (await page.$eval('#tabs a[href="#architecture"]', (a) => a.textContent)) === 'Architecture (5)');
  check('Architecture: a runbook is labelled by its kind', /runbook/.test(await text(page, '[data-entry="silent-feed"]')));
  check('Architecture: a guideline is edited or retired through the technical design, the overview only edited', (await hrefOf(page, '[data-entry="offline-maps"] a.btn:has-text("Modifier")')) === '/pilot-tech --edit offline-maps ' && (await hrefOf(page, '[data-entry="offline-maps"] a.btn:has-text("Retirer")')) === '/pilot-tech --remove offline-maps' && (await page.$$('[data-entry="OVERVIEW"] a.btn:has-text("Retirer")')).length === 0);
  check('Architecture: the design system is not listed, it has its own tab', !(await page.$('[data-entry="design-system"]')));
  { const docs = load(); docs.design = []; const d = await open({ hash: '#design' }, docs);
    check('Design: with no charter document, the entry itself is there to open and edit', (await hrefOf(d, '[data-entry="design-system"] a.btn:has-text("Modifier")')) === '/pilot-proto --edit design-system '); await d.close(); }
  { const docs = load(); docs.design = []; docs.project[0].modules.design = false; const d = await open({}, docs); await d.click('#tabs a[href="#design"]'); await d.waitForTimeout(400);
    check('Design: the module off, the file there is still shown', !!(await d.$('[data-entry="design-system"]'))); await d.close(); }
  await page.close();
  page = await open({ hash: '#prototypes' });
  check('Prototypes: in progress and finished, a prototype is its run’s name', /itineraire/.test(await text(page, '#view')) && (await hrefOf(page, '[data-run="proto/itineraire"] [data-act="resume"]').catch(() => null)) !== undefined);
  await page.click('nav.sub >> text=Terminés'); await page.waitForTimeout(150);
  check('Prototypes: a finished one offers the need, a rejected one does not', (await hrefOf(page, 'a.btn:has-text("Lancer le besoin")')) === '/pilot-need --proto proto/relais');
  await page.close();
  page = await open({ hash: '#design' });
  check('Design: the document of the project is shown', /Charte|Couleurs/.test(await text(page, 'body')));
  await page.close();
  page = await open({ hash: '#aide' });
  const help = await text(page, '#view');
  check('Help: principles, and the language switch', /Principes/.test(await text(page, '#subtabs')) && !!(await page.$('#langSeg')));
  await page.click('nav.sub >> text=Workflows'); await page.waitForTimeout(150);
  const wf = await text(page, '#view');
  check('Help: the workflows and no removed one', ['/pilot-need', '/pilot-build', '/pilot-accept', '/pilot-proto', '/pilot-tech'].every((c) => wf.includes(c)) && !/pilot-ticket|pilot-plan|express|report|functional-frame|user-flow/.test(wf));
  await page.close();

  // ---- no data, escaping ----
  page = await open({}, { project: [], events: [], design: [], wiki: [], architecture: [], protos: [], protoHtml: [] });
  check('no data: a banner with the command that makes some', /Aucune donnée pour Jonas-Eve\/pilot/.test(await text(page, '#banner')) && (await hrefOf(page, '#banner a.btn')) === '/pilot-dashboard --refresh');
  await page.close();
  const evil = load(); evil.wiki[0].entries.push({ id: 'evil-cap', type: 'CAPABILITY', title: '<img src=x onerror="window.__xss=1">', description: '<script>window.__xss=1</script>', path: 'wiki/evil-cap.md', sections: {} });
  page = await open({}, evil);
  check('an entry’s title and description are text, never markup', (await page.evaluate(() => window.__xss)) === undefined && !!(await page.$('[data-id="evil-cap"]')) && (await page.$$('[data-id="evil-cap"] img')).length === 0);
  await page.close(); page = await open();
  // a counter above the board is a filter: one click keeps what it counts, a second click lifts it
  const planCount = await page.$eval('[data-tile="plan"] strong', (e) => +e.textContent);
  check('the counters are buttons', (await page.$$('button.tile')).length === 6);
  await page.click('[data-tile="plan"]');
  const afterPlan = await page.$$eval('.board .card:not(.run)', (cs) => cs.length);
  check('a counter keeps only what it counts', afterPlan === planCount && (await page.$eval('[data-tile="plan"]', (e) => e.getAttribute('aria-pressed'))) === 'true', afterPlan + ' vs ' + planCount);
  check('a counter keeps its own count while on', (await page.$eval('[data-tile="plan"] strong', (e) => +e.textContent)) === planCount);
  await page.click('[data-tile="plan"]');
  check('a second click lifts the filter', (await page.$$eval('.board .card', (cs) => cs.length)) > afterPlan);
  check('a change with open tickets offers to build them all, with their count', (await page.$eval('[data-id="CHG-005"] [data-act="launch-build"]', (a) => a.textContent)) === 'Construire (2)' && (await launch(page, '[data-id="CHG-005"]')) === '/pilot-build CHG-005');
  check('a change with nothing left to build offers no build', (await page.$$('[data-id="CHG-002"] [data-act="launch-build"]')).length === 0);
  check('no gate menu above the board', (await page.$$('.board ~ .gatepick, .list > .gatepick')).length === 0);
  await page.click('[data-id="CHG-005"] [data-act="launch-build"]');
  check('the confirmation lists the tickets the build opens and shows the project gate mode', (await page.$$('.dlg [data-tickets] li')).length === 2 && /projet : intelligente/.test(await text(page, '.dlg .gatepick')));
  check('the gate select offers the project mode and the three modes', JSON.stringify(await page.$$eval('.dlg select[data-gate] option', (os) => os.map((o) => o.value))) === JSON.stringify(['', 'always', 'smart', 'never']));
  await page.selectOption('.dlg select[data-gate]', 'never');
  check('the chosen gate rides with the command, shown and linked', (await hrefOf(page, '[data-act="confirm-build"]')) === '/pilot-build CHG-005 --gate never' && /--gate never/.test(await text(page, '.dlg .cmd')));
  check('a dialog taller than the screen scrolls: its buttons stay reachable', await page.evaluate(() => { const d = document.querySelector('.dlg'); for (let i = 0; i < 30; i++) d.querySelector('[data-tickets]').appendChild(document.createElement('li')).textContent = 'TICKET-X' + i; const c = getComputedStyle(d); return c.overflowY === 'auto' && d.getBoundingClientRect().height <= innerHeight; }));
  await page.click('[data-act="cancel-build"]');
  check('a build carries the chosen gate as well', (await launch(page, '[data-id="CHG-005"]', 'smart')) === '/pilot-build CHG-005 --gate smart');
  check('without a choice the command carries no gate: the dialog starts on the project mode', (await launch(page, '[data-id="CHG-005"]')) === '/pilot-build CHG-005');
  await page.evaluate(() => { location.hash = '#e/CHG-005'; }); await page.waitForSelector('.detail [data-act="launch-build"]');
  check('the detail page launches the build through the same confirmation', (await launch(page, '.detail', 'always')) === '/pilot-build CHG-005 --gate always');
  await page.evaluate(() => { location.hash = '#travail'; }); await page.reload(); await page.waitForSelector('.board');
  await page.click('[data-tile="human"]');
  const humCards = await page.$$eval('.board .card', (cs) => cs.map((c) => c.classList.contains('g-human')));
  check('"attendent un humain" keeps only the cards a human is awaited on', humCards.length > 0 && humCards.every(Boolean), JSON.stringify(humCards));
  const lock = (events) => page.evaluate((evs) => {
    const board = document.querySelector('.board'), card = board.querySelector('.card') || board;
    const fire = (type, touches) => card.dispatchEvent(new TouchEvent(type, { bubbles: true, touches: touches.map(([x, y]) => new Touch({ identifier: 1, target: card, clientX: x, clientY: y })) }));
    const seen = [];
    evs.forEach(([type, ...pts]) => { fire(type, pts); seen.push(board.style.overflowX + '/' + board.style.overflowY); });
    return seen;
  }, events);
  check('a horizontal touch locks the vertical scroll until it ends', JSON.stringify(await lock([['touchstart', [10, 10]], ['touchmove', [40, 12]], ['touchend']])) === JSON.stringify(['/', '/hidden', '/']));
  check('a vertical touch locks the horizontal scroll until it ends', JSON.stringify(await lock([['touchstart', [10, 10]], ['touchmove', [12, 50]], ['touchend']])) === JSON.stringify(['/', 'hidden/', '/']));
  check('a two-finger touch locks nothing', JSON.stringify(await lock([['touchstart', [10, 10], [20, 20]], ['touchmove', [40, 12]], ['touchend']])) === JSON.stringify(['/', '/', '/']));
  await page.close();

  const base = load(), all = base.wiki[0], n = all.entries.length, k = Math.floor(n / 2);
  const mk = (rows, part, parts, at) => Object.assign({}, all, { entries: rows, part, parts, at: at || all.at });
  const wikiTab = async (docs) => { const pg = await open({}, Object.assign({}, base, { wiki: docs })); const t = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).filter((x) => /^Wiki/.test(x))[0] || ''); await pg.close(); return t; };
  check('a wiki snapshot in two parts shows all its entries', (await wikiTab([mk(all.entries.slice(k), 2, 2), mk(all.entries.slice(0, k), 1, 2)])) === `Wiki (${n})`, await wikiTab([mk(all.entries.slice(k), 2, 2), mk(all.entries.slice(0, k), 1, 2)]));
  check('a missing part shows no wiki until it arrives', !/\(/.test(await wikiTab([mk(all.entries.slice(0, k), 1, 2)])));
  check('a stale part of an earlier snapshot is ignored', (await wikiTab([mk(all.entries.slice(0, k), 1, 2), mk(all.entries.slice(k), 2, 2), mk([{ id: 'cap-777', type: 'CAPABILITY', title: 'old', path: 'x' }], 3, 3, '2000-01-01T00:00:00Z')])) === `Wiki (${n})`);
  check('a single document without part still shows', (await wikiTab([all])) === `Wiki (${n})`);

  // the entries changed since the last sync are documents of their own (id + entry, or deleted), laid over the snapshot: the latest of an id wins, a removed one disappears
  const ed = (id, at, extra) => Object.assign({ kind: 'wiki-entry', repo: all.repo, id, at }, extra);
  const row = (id, title) => ({ id, type: 'CAPABILITY', title, description: '', path: `wiki/${id}.md`, sections: {} });
  const wikiPage = async (docs, text) => { const pg = await open({}, Object.assign({}, base, { wiki: docs })); const label = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).filter((x) => /^Wiki/.test(x))[0] || ''); let found = null;
    if (text) { await pg.click('#tabs a:has-text("Wiki")'); await pg.waitForTimeout(300); found = (await pg.textContent('body')).includes(text); } await pg.close(); return { label, found }; };
  const LATER = '2999-01-01T00:00:00Z', OLDER = '2000-01-01T00:00:00Z', fid = all.entries.find((e) => e.type === 'CAPABILITY').id;
  check('entry documents alone show their entries', (await wikiPage([ed('cap-901', LATER, { entry: row('cap-901', 'Un') }), ed('cap-902', LATER, { entry: row('cap-902', 'Deux') })])).label === 'Wiki (2)');
  check('an entry document is added to the snapshot', (await wikiPage([all, ed('cap-901', LATER, { entry: row('cap-901', 'Nouvelle entree') })], 'Nouvelle entree')).label === `Wiki (${n + 1})`);
  check('an entry document replaces the same id of the snapshot', (await wikiPage([all, ed(fid, LATER, { entry: row(fid, 'Titre remplace') })], 'Titre remplace')).found === true);
  check('a deleted document removes the entry', (await wikiPage([all, ed(fid, LATER, { deleted: true })])).label === `Wiki (${n - 1})`);
  check('the latest document of an id wins', (await wikiPage([all, ed(fid, LATER, { deleted: true }), ed(fid, '2999-06-01T00:00:00Z', { entry: row(fid, 'Revenue') })], 'Revenue')).label === `Wiki (${n})`);
  check('a document older than the snapshot is ignored', (await wikiPage([all, ed(fid, OLDER, { deleted: true })])).label === `Wiki (${n})`);
  check('an entry document of another repository is ignored', (await wikiPage([all, ed('cap-903', LATER, { repo: 'someone/else', entry: row('cap-903', 'x') })])).label === `Wiki (${n})`);

  const archDoc = base.architecture[0];
  const archTabs = async (docs, text) => { const pg = await open({}, Object.assign({}, base, { architecture: docs })); const label = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).filter((x) => /^Architecture/.test(x))[0] || ''); let found = null;
    if (text) { await pg.click('#tabs a:has-text("Architecture")'); await pg.waitForTimeout(300); found = (await pg.textContent('body')).includes(text); } await pg.close(); return { label, found }; };
  const ad = (id, at, extra) => Object.assign({ kind: 'architecture-entry', repo: archDoc.repo, id, at }, extra);
  check('an architecture entry document appears in the Architecture tab', (await archTabs([archDoc, ad('g-901', '2999-01-01T00:00:00Z', { entry: { id: 'g-901', type: 'GUIDELINE', title: 'Decision synchronisee', description: '', path: 'architecture/guidelines/g-901.md', sections: {} } })], 'Decision synchronisee')).found === true);
  const withApps = async (map) => { const pg = await open({}, Object.assign({}, base, { architecture: [Object.assign({}, archDoc, { apps: {} }), ad('OVERVIEW', '2999-01-01T00:00:00Z', { entry: { id: 'OVERVIEW', type: 'OVERVIEW', title: 'Overview', description: '', status: '', path: 'OVERVIEW.md', sections: {}, app_map: map } })] })); const n = (await pg.$$('.tog.app')).length; await pg.close(); return n; };
  check('the apps of the overview entry document give the app filters', (await withApps({ alpha: 'apps/alpha', beta: 'apps/beta' })) === 2 && (await withApps({ alpha: 'apps/alpha' })) === 0);

  // the snapshots published as files beside the page: the page fetches data/<kind>-<n>.json, the newer of file and database wins
  const FILES = { 'wiki-1.json': mk(all.entries.slice(0, k), 1, 2, '2999-01-01T00:00:00Z'), 'wiki-2.json': mk(all.entries.slice(k), 2, 2, '2999-01-01T00:00:00Z') };
  const withFiles = async (files, docs) => {
    const pg = await browser.newPage({ viewport: { width: 1400, height: 1000 } }); pg.errors = [];
    await pg.addInitScript(`(() => { const FILES = ${JSON.stringify(files)}, real = window.fetch; window.fetch = (u, o) => { const f = FILES[String(u).split('/').pop()]; return String(u).startsWith('data/') ? Promise.resolve(f ? new Response(JSON.stringify(f)) : new Response('', { status: 404 })) : real(u, o); }; })();`);
    await pg.addInitScript(`try{localStorage.setItem('cp.lang','fr');localStorage.setItem('cp.role','tous');}catch(e){}`);
    await pg.addInitScript(STUB(docs));
    await pg.goto(FILE); await pg.waitForTimeout(500);
    const t = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).filter((x) => /^Wiki/.test(x))[0] || ''); await pg.close(); return t;
  };
  { // the changes are the latest event rows: an older event is ignored, the latest gives the ticket states and keeps the last `touched`, one for a new change adds it, `gone` removes it
    const docs = load(), row = JSON.parse(JSON.stringify(docs.events.find((e) => e.kind === 'change' && e.change.id === 'CHG-005').change)), n = row.tickets.length;
    const pg = await browser.newPage({ viewport: { width: 1400, height: 1000 } }); pg.errors = []; pg.on('pageerror', (e) => pg.errors.push(String(e)));
    await pg.addInitScript(`try{localStorage.setItem('cp.lang','fr');localStorage.setItem('cp.role','tous');}catch(e){}`);
    await pg.addInitScript(STUB(docs)); await pg.goto(FILE); await pg.waitForTimeout(500);
    const progress = () => pg.$$eval('[data-id="CHG-005"]', (c) => c.length ? c[0].textContent.match(/(\d+)\/(\d+) tickets/) : null);
    const before = await progress(), chipBefore = /exigence/i.test(await pg.textContent('[data-id="CHG-005"]'));
    const ev = (change, ms) => ({ kind: 'run', run: 'ticket/CHG-005/TCK-01', workflow: 'ticket', target: ['CHG-005/TCK-01'], step: 'end', state: 'done', loops: {}, action: 'end', at: new Date(Date.now() + ms).toISOString(), change });
    const merged = (k) => { const r = Object.assign({}, row, { tickets: row.tickets.map((t, i) => Object.assign({}, t, { state: i < k ? 'merged' : t.state })) }); delete r.touched; return r; };
    await pg.evaluate((e) => window.__push('events', 'chg0', e), ev(merged(1), -86400000)); await pg.waitForTimeout(250);
    check('an event older than the latest one of the change is ignored', JSON.stringify(await progress()) === JSON.stringify(before));
    await pg.evaluate(([a, b]) => { window.__push('events', 'chg1', a); window.__push('events', 'chg2', b); }, [ev(merged(1), 5000), ev(merged(2), 6000)]); await pg.waitForTimeout(250);
    const after = await progress();
    check('the latest event of a change gives its ticket states', before && after && Number(after[1]) === Number(before[1]) + 2 && Number(after[2]) === n, JSON.stringify([before && before[0], after && after[0]]));
    check('a row without `touched` keeps the last one seen', chipBefore && /exigence/i.test(await pg.textContent('[data-id="CHG-005"]')));
    await pg.evaluate((e) => window.__push('events', 'chg3', e), ev({ id: 'CHG-099', kind: 'technical', status: 'approved', title: 'New by an event', targets: [], has_plan: true, tickets: [{ id: 'TCK-01', t: 'x', kind: 'code', depends_on: [], state: 'open' }] }, 7000)); await pg.waitForTimeout(250);
    check('a change no earlier event had is added by an event', (await pg.$$('[data-id="CHG-099"]')).length === 1);
    await pg.evaluate((e) => window.__push('events', 'chg5', e), ev({ id: 'CHG-098', kind: 'functional', status: 'approved', title: 'Stale design', targets: [], has_plan: true, stale: true, tickets: [] }, 8000)); await pg.waitForTimeout(250);
    check('a change whose design is stale is to design again, not to build', (await pg.$$('[data-id="CHG-098"]')).length === 1 && !(await pg.$('[data-id="CHG-098"] [data-act="launch-build"]')) && /pilot-tech/.test(decodeURIComponent(await pg.$eval('[data-id="CHG-098"]', (e) => e.innerHTML))));
    await pg.evaluate((e) => window.__push('events', 'chg4', e), ev({ id: 'CHG-005', gone: true }, 9000)); await pg.waitForTimeout(250);
    check('a change reported gone leaves the board', (await pg.$$('[data-id="CHG-005"]')).length === 0 && pg.errors.length === 0, JSON.stringify(pg.errors));
    await pg.close();
  }
  const noWiki = Object.assign({}, base, { wiki: [] });
  check('a wiki published as files beside the page shows all its entries', (await withFiles(FILES, noWiki)) === `Wiki (${n})`);
  check('a file part missing shows no wiki', !/\(/.test(await withFiles({ 'wiki-1.json': FILES['wiki-1.json'] }, noWiki)));
  check('the database document wins over an older file', (await withFiles({ 'wiki-1.json': mk(all.entries.slice(0, 2), 1, 1, '2000-01-01T00:00:00Z') }, base)) === `Wiki (${n})`);

  { // the page reads the database only; a run with no event for a week is inactive: listed apart, not in progress, not a decision
    const docs = load(), old = new Date(Date.now() - 10 * 86400000).toISOString();
    docs.events.forEach((e) => { e.at = old; }); docs.project[0].at = old;
    const pg = await browser.newPage({ viewport: { width: 1400, height: 1000 } }); pg.errors = []; pg.on('pageerror', (e) => pg.errors.push(String(e)));
    await pg.addInitScript(`try{localStorage.setItem('cp.lang','fr');localStorage.setItem('cp.role','tous');}catch(e){}`);
    await pg.addInitScript(STUB(docs)); await pg.goto(FILE); await pg.waitForTimeout(900);
    const t = await pg.textContent('#sync'), off = await pg.$$eval('.board .card.run', (c) => c.map((x) => /inactif/.test(x.textContent))), flagged = (await pg.$$('.board .card.flag')).length;
    await pg.close();
    check('old events show their age, no warning about a branch, and their runs are inactive', /mis à jour/.test(t) && !/branche|branch/i.test(t) && pg.errors.length === 0 && off.length > 0 && off.every(Boolean) && flagged === 0, JSON.stringify([t, off, flagged, pg.errors]));
  }
  { // a waiting run keeps its question once inactive; a run on a verified capability has a card while that card is folded away
    const docs = load(), old = new Date(Date.now() - 10 * 86400000).toISOString();
    docs.events.forEach((e) => { if (e.run === 'need/a1b2c3d4') { e.lastAt = old; } });
    docs.events.push({ kind: 'run', run: 'accept/profile', workflow: 'accept', target: ['profile'], step: 'gate', state: 'waiting-human', loops: {}, action: 'advance:ok', wait_id: '1', question: 'Rejouer ?', at: new Date().toISOString() });
    const pg = await open({}, docs);
    check('a run on a verified capability has its own card', (await pg.$$('.board .card.run[data-run="accept/profile"]')).length === 1);
    await go(pg, 'need/a1b2c3d4');
    check('an inactive run’s page keeps what it asked, with no answer controls', (await pg.$$('.detail [data-wait]')).length === 1 && (await pg.$$('.detail [data-decide]')).length === 0 && /inactif/.test(await text(pg, '.detail')));
    check('an inactive run holds its entry: resumed from its card, not started again', (await (async () => {
      await board(pg); docs.events.push({ kind: 'run', run: 'tech/CHG-004', workflow: 'tech', target: ['CHG-004'], step: 'write', state: 'running', loops: {}, action: 'advance:ok', at: old });
      const p2 = await open({}, docs); const n = [(await p2.$$('[data-id="CHG-004"] [data-act="resume"]')).length, (await p2.$$('[data-id="CHG-004"] a[href*="pilot-tech%20CHG"]')).length]; await p2.close(); return JSON.stringify(n); })()) === '[1,0]');
    docs.events.push({ kind: 'run', run: 'accept/journey-planning', workflow: 'accept', target: ['journey-planning'], step: 'play', state: 'running', loops: {}, action: 'advance:ok', at: old });
    const p3 = await open({ hash: '#wiki' }, docs);
    check('a wiki row held by an inactive run says so', /run inactif/.test(await text(p3, '[data-entry="journey-planning"]')));
    await p3.close();
    await pg.close();
  }
  { // a `sync` event sorts with the newest ones but the run keeps its own last activity: a week-old run stays inactive; a full window of events says so
    const docs = load(), old = new Date(Date.now() - 10 * 86400000).toISOString();
    docs.events.forEach((e) => { if (e.kind === 'run' && e.state !== 'done') { e.lastAt = old; e.action = 'sync'; } });
    const pg = await open({}, docs); const off = await pg.$$eval('.board .card.run', (c) => c.map((x) => /inactif/.test(x.textContent))), flagged = (await pg.$$('.board .card.flag')).length; await pg.close();
    check('a synced run keeps its own last activity: inactive, not a decision', off.length > 0 && off.every(Boolean) && flagged === 0, JSON.stringify([off, flagged]));
    const full = load(); for (let i = 0; i < 1000; i++) full.events.push({ kind: 'run', run: 'proto/filler-' + i, workflow: 'proto', step: 'end', state: 'done', loops: {}, action: 'end', at: new Date(Date.now() - 60000 - i).toISOString() });
    const pf = await open({}, full); const banner = await text(pf, '#banner'); await pf.close();
    check('a full window of events shows a banner that says how to purge', /Trop d’événements/.test(banner) && /pilot-dashboard --refresh/.test(banner), banner);
  }
  { // without a project document the page still shows the changes and runs, every tab on
    const docs = load(); docs.project = [];
    const pg = await open({}, docs); const label = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).join('|')); const cards = (await pg.$$('[data-id="CHG-005"]')).length; await pg.close();
    check('no project document: the changes show and every tab is on', cards === 1 && /Wiki/.test(label) && /Design/.test(label), label);
  }
  const arch = base.architecture[0], am = (rows, part, parts, at, extra) => Object.assign({}, arch, { entries: rows, part, parts, at: at || arch.at }, extra || {});
  const archTab = async (files, docs) => { const pg = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
    await pg.addInitScript(`(() => { const FILES = ${JSON.stringify(files)}, real = window.fetch; window.fetch = (u, o) => { const f = FILES[String(u).split('/').pop()]; return String(u).startsWith('data/') ? Promise.resolve(f ? new Response(JSON.stringify(f)) : new Response('', { status: 404 })) : real(u, o); }; })();`);
    await pg.addInitScript(STUB(docs)); await pg.goto(FILE); await pg.waitForTimeout(500);
    const t = await pg.$$eval('#tabs a', (b) => b.map((x) => x.textContent).filter((x) => /^Architecture/.test(x))[0] || ''); await pg.close(); return t; };
  const noArch = Object.assign({}, base, { architecture: [] }), na = arch.entries.filter((e) => e.type !== 'DESIGN').length, ka = Math.floor(arch.entries.length / 2), LATE = '2999-01-01T00:00:00Z';
  check('an architecture published as files beside the page shows all its entries', (await archTab({ 'architecture-1.json': am(arch.entries.slice(0, ka), 1, 2, LATE), 'architecture-2.json': am(arch.entries.slice(ka), 2, 2, LATE) }, noArch)) === `Architecture (${na})`);
  check('parts of different snapshots are not mixed', !/\(/.test(await archTab({ 'architecture-1.json': am(arch.entries.slice(0, ka), 1, 2, LATE), 'architecture-2.json': am(arch.entries.slice(ka), 2, 2, '2998-01-01T00:00:00Z') }, noArch)));
  check('a file of another repository is ignored', !/\(/.test(await archTab({ 'architecture-1.json': am(arch.entries, 1, 1, LATE, { repo: 'someone/else' }) }, noArch)));

  await browser.close();
  const failed = results.filter((x) => !x).length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})();
