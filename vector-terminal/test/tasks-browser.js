'use strict';

// Offline browser smoke test. No providers; the only server is an ephemeral fixture on loopback.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');

async function exercise() {
  const frame = document.createElement('iframe');
  frame.title = 'Isolated dashboard under test';
  frame.width = 1140;
  frame.height = 700;
  document.body.append(frame);
  const checks = [];
  const verify = (ok, label) => {
    if (!ok) throw new Error(label);
    checks.push(label);
  };
  const doc = () => frame.contentDocument;
  const find = selector => doc().querySelector(selector);
  const value = selector => find(selector)?.textContent;
  const click = selector => {
    const control = find(selector);
    if (!control || !control.getClientRects().length) throw new Error('Missing visible control: ' + selector);
    control.click();
  };
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const go = async action => {
    const previous = doc();
    action();
    for (let i = 0; i < 100; i++) {
      if (doc() && doc() !== previous && doc().readyState === 'complete'
          && (doc().location.pathname !== '/tasks.html' || find('#task-content')?.getAttribute('aria-busy') === 'false')) return;
      await pause(50);
    }
    throw new Error('Navigation did not settle');
  };
  const changeScenario = type => fetch('/test-case/' + type, { method: 'POST' });
  const feedCalls = () => fetch('/test-feed-calls', { cache: 'no-store' }).then(r => r.json());
  try {
    await go(() => { frame.src = '/index.html?mode=replay'; });
    verify(value('h1') === 'Trading overview' && !!find('.ticker'), 'existing Overview and quote controls render');
    click('[data-nav="Strategies"]');
    verify(value('h1') === 'Strategy management' && !!find('#stratlist .strategy-card'), 'existing Strategies controls render');
    await pause(120);
    const before = await feedCalls();
    await go(() => click('#tasks-entry'));
    verify(value('h1') === 'Tasks' && !!find('.tasks-readonly'), 'Strategies opens standalone Tasks in the same frame');
    verify(doc().querySelectorAll('.task-row').length === 3, 'all catalog items visible');
    verify(value('[data-task="quote-freshness"] .task-status') === 'No verified measurement', 'quotes show no fabricated measurements');
    verify(value('[data-task="strategy-replay"] .task-status') === 'Not configured', 'replay shows no fabricated execution');
    await go(() => click('#task-filters a[href*="category=news"]'));
    verify(doc().querySelectorAll('.task-row').length === 1, 'News filter isolates News Desk task');
    verify(!!find('.task-row a[href="index.html?mode=replay#news"]'), 'News report links directly to the desk');
    await go(() => click('[data-task="news-desk-verification"] h2 a'));
    verify(value('h1') === 'News Desk verification' && value('.task-card .task-status') === 'Passed', 'News Desk detail displays newest result');
    verify(doc().querySelectorAll('details.task-run').length === 2 && !!find('.task-checks'), 'history and evidence are visible');
    verify(value('.task-checks').includes('<b id="fixture-no-markup">') && !find('#fixture-no-markup'), 'report strings are rendered as text');
    const direct = frame.contentWindow.location.href;
    await go(() => frame.contentWindow.location.reload());
    verify(frame.contentWindow.location.href === direct && value('h1') === 'News Desk verification', 'task deep link survives reload');
    await go(() => click('.task-detail > a'));
    verify(value('h1') === 'Tasks' && doc().querySelectorAll('.task-row').length === 1, 'back to list preserves selected filter');
    await go(() => click('#task-filters a[href*="category=market-data"]'));
    verify(doc().querySelectorAll('.task-row').length === 1 && !!find('[data-task="quote-freshness"]'), 'Market Data filter works');
    await go(() => click('#task-filters a[href*="category=strategy"]'));
    verify(doc().querySelectorAll('.task-row').length === 1 && !!find('[data-task="strategy-replay"]'), 'Strategy filter works');
    for (const [mode, label] of [['missing', 'Not run yet'], ['invalid', 'Invalid report'],
      ['unavailable', 'Reports unavailable'], ['malformed', 'Invalid report'], ['stale', 'Failed']]) {
      await changeScenario(mode);
      await go(() => { frame.src = '/tasks.html?task=news-desk-verification&mode=replay&case=' + mode; });
      verify(value('.task-card .task-status') === label, mode + ' is displayed distinctly');
      if (mode === 'malformed') verify(!find('.task-run'), 'a fifth check exposes no verified evidence');
      if (mode === 'stale') verify(value('.task-card .task-stale') === 'Stale', 'stale flag does not replace failure');
    }
    verify(before > 0 && before === await feedCalls(), 'Tasks and its detail routes made zero new quote or news API requests');
    await go(() => click('#back-dashboard'));
    verify(value('h1') === 'Trading overview' && frame.contentWindow.location.search === '?mode=replay',
      'Back to dashboard preserves replay mode');
    click('[data-nav="Strategies"]');
    verify(!!find('#stratlist .strategy-card'), 'Strategies still works after return');
    await go(() => click('#tasks-entry'));
    await go(() => click('[data-task="news-desk-verification"] h2 a'));
    await go(() => click('.task-card a[href$="#news"]'));
    verify(value('h1') === 'News Desk' && !find('#news-desk').hidden
      && frame.contentWindow.location.search === '?mode=replay', 'Open News Desk from a failed report preserves mode');
    await fetch('/test-result', { method: 'POST', body: JSON.stringify({ checks }) });
  } catch (error) {
    await fetch('/test-result', { method: 'POST', body: JSON.stringify({ checks, error: String(error) }) });
  }
}

async function main() {
  const preview = process.argv[2] === '--preview';
  let scenario = preview ? process.argv[3] ?? 'ready' : 'ready';
  if (!['ready', 'stale', 'missing', 'invalid', 'malformed', 'unavailable'].includes(scenario)) {
    throw new Error('Unknown Tasks fixture: ' + scenario);
  }
  if (!fs.existsSync(path.join(__dirname, '..', 'src', 'generated', 'tasks.js'))) {
    throw new Error('Run npm run build before opening the Tasks fixtures.');
  }
  const edge = process.env.TASKS_BROWSER || path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)',
    'Microsoft', 'Edge', 'Application', 'msedge.exe');
  if (!preview && !fs.existsSync(edge)) throw new Error('Set TASKS_BROWSER to a Chromium browser executable.');
  const files = ['index.html', 'app.js', 'sim.js', 'index-tape.js', 'style.css', 'news.js', 'news.css',
    'tasks.html', 'generated/tasks.js', 'tasks.css'];
  const page = '<!doctype html><title>Offline Tasks browser test</title><body><script>('
    + exercise.toString() + ')();</script>';
  const statuses = ['publisher-filter', 'publisher-link-reload', 'failed-refresh-retention', 'stale-marking'];
  let count = 0, finish;
  const result = new Promise(resolve => { finish = resolve; });
  const json = (res, value) => {
    res.setHeader('content-type', 'application/json');
    res.setHeader('cache-control', 'no-store');
    res.end(JSON.stringify(value));
  };
  const fixtureTime = Date.now();
  const evidence = [
    'Only stories from the selected publisher appeared.',
    'The original article link survived a reload.',
    'The last available headlines remained visible after an offline refresh failed.',
    'The retained headlines showed their age.'
  ];
  const makeRun = (id, hoursAgo, outcome) => ({
    schema_version: 1, task_id: 'news-desk-verification', run_id: id,
    finished_at: new Date(fixtureTime - hoursAgo * 3600000).toISOString(), outcome,
    summary: 'Synthetic report for offline review.',
    checks: statuses.map((id, i) => ({ id, outcome: i === 0 ? outcome : 'passed',
      detail: !preview ? 'Observed fixture: <b id="fixture-no-markup">plain text</b>.'
        : i !== 0 || outcome === 'passed' ? evidence[i]
        : outcome === 'blocked' ? 'The publisher fixture was missing.'
        : 'The publisher filter did not match the expected stories.' }))
  });
  const server = http.createServer((req, res) => {
    const name = new URL(req.url, 'http://127.0.0.1').pathname;
    res.setHeader('Content-Security-Policy', "connect-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'");
    if (preview && name === '/' && req.method === 'GET') {
      res.writeHead(302, { Location: '/tasks.html?mode=replay' });
      return res.end();
    }
    if (!preview && req.method === 'POST' && name.startsWith('/test-case/')) {
      scenario = name.slice('/test-case/'.length);
      return res.end();
    }
    if (!preview && req.method === 'POST' && name === '/test-result') {
      let data = '';
      req.on('data', chunk => { data += chunk; });
      return req.on('end', () => { res.end(); finish(JSON.parse(data)); });
    }
    if (req.method !== 'GET') { res.statusCode = 405; return res.end(); }
    if (name === '/') { res.setHeader('content-type', 'text/html; charset=utf-8'); return res.end(page); }
    if (name === '/test-feed-calls') return json(res, count);
    if (name === '/api/indices' || name === '/api/equities') { count++; return json(res, []); }
    if (name === '/api/news') {
      count++;
      return json(res, { sources: [], articles: [], token: 'fixture' });
    }
    if (name === '/api/tasks/runs') {
      if (scenario === 'unavailable') { res.statusCode = 503; return res.end(); }
      let runs = [];
      if (scenario === 'ready') runs = [makeRun('old', 2, 'blocked'), makeRun('latest', 1, 'passed')];
      if (scenario === 'stale') runs = [makeRun('old-failure', 30, 'failed')];
      if (scenario === 'malformed') {
        const run = makeRun('extra-check', 1, 'passed');
        run.checks.push({ id: 'extra', outcome: 'passed', detail: 'Unexpected evidence.' });
        runs = [run];
      }
      return json(res, { schema_version: 1, state: runs.length ? 'ready' : scenario, runs });
    }
    const file = name.slice(1);
    if (files.includes(file)) {
      const types = { '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript' };
      res.setHeader('content-type', types[path.extname(file)] + '; charset=utf-8');
      return res.end(fs.readFileSync(path.join(__dirname, '..', 'src', file)));
    }
    res.statusCode = 404;
    res.end();
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  if (preview) {
    console.log('Synthetic Tasks preview (' + scenario + ') at http://127.0.0.1:' + server.address().port + '/');
    return;
  }
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'quant-tasks-browser-'));
  const browser = spawn(edge, ['--headless=new', '--disable-background-networking', '--disable-domain-reliability',
    '--disable-component-update', '--disable-sync', '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--window-size=1200,900', '--user-data-dir=' + profile,
    'http://127.0.0.1:' + server.address().port + '/'], { windowsHide: true, stdio: 'ignore' });
  let timer;
  try {
    const receipts = await Promise.race([
      result,
      new Promise((_, reject) => {
        browser.once('error', reject);
        browser.once('exit', code => { if (code !== 0) reject(new Error('Headless browser exited before result: ' + code)); });
        timer = setTimeout(() => reject(new Error('Headless browser did not report within 30 seconds')), 30000);
      })
    ]);
    for (const check of receipts.checks) console.log('PASS ' + check);
    assert.equal(receipts.error, undefined);
    console.log(receipts.checks.length + ' offline browser checks passed.');
  } finally {
    clearTimeout(timer);
    browser.kill();
    server.closeAllConnections();
    server.close();
    // Remove only the unique temporary profile created above, not any user's browser profile.
    if (path.dirname(profile) === path.resolve(os.tmpdir()) && path.basename(profile).startsWith('quant-tasks-browser-')) {
      try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 2, retryDelay: 100 }); } catch {}
    }
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
